"""Trusted, offline metadata outbox. No actor API or archive-to-host import.

The host supplies selected non-secret fields, never arbitrary model output.
If dropped increases, the operator should pause the affected sources, restore
the destination and drain. Gaps preserve counts, not missing content.
"""

from contextlib import closing
from pathlib import Path

from .store import Conflict, canonical, open_db, write

CAPACITY = 256
MAX_BYTES = 16 * 1024
_APPLICATION = 0x4D344152  # M4AR, distinct from the working host

SCHEMA = """
CREATE TABLE IF NOT EXISTS hist_cursor (
    id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL,
    latest INTEGER NOT NULL, through INTEGER NOT NULL, dropped INTEGER NOT NULL
);
INSERT OR IGNORE INTO hist_cursor VALUES(1,hex(randomblob(16)),0,0,0);
CREATE TABLE IF NOT EXISTS hist_pending (
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def record(db, kind: str, data: dict) -> int:
    """Append to the same transaction that commits the observed change."""
    if not db.in_transaction:
        raise Conflict("archive recording requires the host write transaction")
    if not isinstance(kind, str) or not kind.strip() or len(kind) > 80 or kind == "gap":
        raise ValueError("invalid log type")
    if not isinstance(data, dict):
        raise ValueError("expected structured metadata")
    body = canonical(data)
    db.execute("UPDATE hist_cursor SET latest=latest+1")
    seq = db.execute("SELECT latest FROM hist_cursor").fetchone()[0]
    size = db.execute("SELECT count(*) FROM hist_pending").fetchone()[0]
    if size >= CAPACITY or len(body.encode()) > MAX_BYTES:
        # Missing sequence numbers become explicit gap ranges during export.
        db.execute("UPDATE hist_cursor SET dropped=dropped+1")
    else:
        db.execute("INSERT INTO hist_pending(seq,kind,data) VALUES(?,?,?)", (seq, kind, body))
    return seq


def status(db) -> dict:
    return dict(
        db.execute("""
        SELECT latest, through, dropped, (SELECT count(*) FROM hist_pending) AS pending
        FROM hist_cursor
    """).fetchone()
    )


def _initialize(target, source):
    target.execute(f"PRAGMA application_id={_APPLICATION}")
    target.execute("PRAGMA user_version=1")
    target.execute("CREATE TABLE origin(source TEXT PRIMARY KEY NOT NULL)")
    target.execute("INSERT INTO origin VALUES(?)", (source,))
    target.execute("""CREATE TABLE history (
        first_seq INTEGER PRIMARY KEY, last_seq INTEGER NOT NULL UNIQUE,
        item_count INTEGER NOT NULL CHECK(item_count=last_seq-first_seq+1),
        kind TEXT NOT NULL, data TEXT, created TEXT
    )""")


def _ack(db, latest):
    with write(db):
        db.execute("DELETE FROM hist_pending WHERE seq<=?", (latest,))
        db.execute("UPDATE hist_cursor SET through=max(through,?)", (latest,))


def drain(db, path) -> dict:
    """One admin writer. Destination commit precedes acknowledgment in the host."""
    if db.in_transaction:
        raise Conflict("only committed changes may be archived")
    dest = Path(path).resolve()
    main = db.execute("PRAGMA database_list").fetchone()["file"]
    if (
        not dest.name
        or ":" in dest.name
        or (
            main
            and (
                (dest.exists() and dest.samefile(main))
                or dest in [Path(main + ext) for ext in ("-shm", "-wal", "-journal")]
            )
        )
    ):
        raise Conflict("archive must have an independent file")

    # Only hold the host lock while taking a bounded snapshot. If the archive
    # becomes unavailable no host rows are acknowledged or lost.
    with write(db):
        source, latest, ack = db.execute("SELECT source,latest,through FROM hist_cursor").fetchone()
        batch = db.execute("SELECT * FROM hist_pending ORDER BY seq").fetchall()
    new = not dest.exists()
    if new and ack:
        raise Conflict("expected existing archive")
    copied = gaps = 0
    with closing(open_db(dest, create=new)) as target, write(target):
        app = target.execute("PRAGMA application_id").fetchone()[0]
        version = target.execute("PRAGMA user_version").fetchone()[0]
        if (
            new
            and not app
            and not version
            and not target.execute("SELECT 1 FROM sqlite_master").fetchone()
        ):
            _initialize(target, source)
        elif app != _APPLICATION or version != 1:
            raise Conflict("unexpected archive type")
        if target.execute("SELECT source FROM origin").fetchone()[0] != source:
            raise Conflict("archive belongs to another host")
        cursor = target.execute("SELECT coalesce(max(last_seq),0) FROM history").fetchone()[0]
        if not ack <= cursor <= latest:
            raise Conflict("archive continuity mismatch")
        for row in [*batch, None]:
            seq = row["seq"] if row else latest + 1
            if seq <= cursor:
                continue  # destination committed before a crash in _ack
            if seq > cursor + 1:
                missing = seq - cursor - 1
                target.execute(
                    "INSERT INTO history VALUES(?,?,?,'gap',NULL,NULL)",
                    (cursor + 1, seq - 1, missing),
                )
                gaps += missing
            if row:
                target.execute(
                    "INSERT INTO history VALUES(?,?,1,?,?,?)",
                    (seq, seq, row["kind"], row["data"], row["created"]),
                )
                copied += 1
            cursor = seq
    _ack(db, latest)
    return dict(status(db), copied=copied, gaps=gaps)
