"""Private channel and explicitly opened topics. Bind identities in the trusted host.

An empty source is reserved for direct channel input. A topic publishes metadata
only. A receiver independently opts in to delivery, merging and interruption.
"""

from __future__ import annotations

import json
import sqlite3
from uuid import uuid4

from . import arrival
from .store import Conflict, Denied, Unavailable, canonical, digest, write


EMISSION_SCHEMA = """
-- Opt-in at publication only. No payload, identity of a reader, count or time.
CREATE TABLE IF NOT EXISTS evt_emission (
    owner TEXT NOT NULL, topic TEXT NOT NULL, version INTEGER NOT NULL,
    emitted INTEGER NOT NULL DEFAULT 0 CHECK(emitted IN (0,1)),
    PRIMARY KEY(owner,topic),
    FOREIGN KEY(owner,topic) REFERENCES evt_topics(owner,topic) ON DELETE CASCADE
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS evt_topics (
    owner TEXT NOT NULL, topic TEXT NOT NULL, version INTEGER NOT NULL,
    description TEXT, latest INTEGER NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY (owner, topic)
);
""" + EMISSION_SCHEMA + """
-- One access row per visible edge. NULL merge_mode means discoverable only.
CREATE TABLE IF NOT EXISTS evt_edges (
    owner TEXT NOT NULL, topic TEXT NOT NULL, reader TEXT NOT NULL,
    version INTEGER NOT NULL, merge_mode INTEGER, permit TEXT,
    PRIMARY KEY (owner, topic, reader)
);
CREATE INDEX IF NOT EXISTS evt_by_reader ON evt_edges(reader);
CREATE TABLE IF NOT EXISTS evt_seen (
    owner TEXT NOT NULL, event_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    letter_id TEXT, PRIMARY KEY (owner, event_id)
);
CREATE TABLE IF NOT EXISTS evt_queue (
    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, reader TEXT NOT NULL,
    owner TEXT NOT NULL, topic TEXT NOT NULL, version INTEGER NOT NULL,
    event_id TEXT NOT NULL, payload TEXT NOT NULL, permit TEXT,
    FOREIGN KEY (owner, topic, reader)
        REFERENCES evt_edges(owner, topic, reader) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS evt_pending_by_reader ON evt_queue(reader, seq);
CREATE INDEX IF NOT EXISTS evt_pending_by_topic ON evt_queue(owner, topic, reader);
"""

_DELIVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS evt_kept (
    delivery TEXT PRIMARY KEY REFERENCES evt_queue(id) ON DELETE CASCADE
);
CREATE VIEW IF NOT EXISTS evt_pending AS
    SELECT q.*, q.permit IS NOT NULL AND q.permit=e.permit AS may_interrupt
    FROM evt_queue q
    JOIN evt_edges e USING(owner, topic, reader, version)
    LEFT JOIN evt_topics t USING(owner, topic, version)
    WHERE e.merge_mode IS NOT NULL AND (q.owner='' OR t.description IS NOT NULL)
      AND NOT EXISTS(SELECT 1 FROM evt_kept k WHERE k.delivery=q.id);
CREATE VIEW IF NOT EXISTS evt_readable AS
    SELECT p.*,0 AS retained FROM evt_pending p
    UNION ALL
    SELECT q.*,0 AS may_interrupt,1 AS retained FROM evt_queue q
    JOIN evt_kept k ON k.delivery=q.id
    JOIN evt_edges e USING(owner,topic,reader,version)
    JOIN evt_topics t USING(owner,topic,version)
    WHERE q.owner!='' AND t.description IS NOT NULL;
""" + arrival.SCHEMA
SCHEMA += _DELIVERY_SCHEMA


def upgrade_delivery_views(db):
    """Called only on the explicit upgrade path, in the schema transaction."""
    db.execute("DROP VIEW IF EXISTS evt_pending")
    sql = ""
    for line in _DELIVERY_SCHEMA.splitlines(keepends=True):
        sql += line
        if sqlite3.complete_statement(sql):
            db.execute(sql)
            sql = ""
    if sql.strip():
        raise ValueError("incomplete queue schema")


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a non-empty string is required")
    return value


def _version(value: int) -> int:
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValueError("invalid topic version")
    return value


def _flag(value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError("a boolean is required")
    return value


def _permit(old: str | None, enabled: bool) -> str | None:
    # Each fresh grant gets a new identity, even after a brief revocation.
    return (old or uuid4().hex) if _flag(enabled) else None


def _seen(db, owner, event_id, fingerprint):
    row = db.execute(
        "SELECT fingerprint,letter_id FROM evt_seen WHERE owner=? AND event_id=?",
        (owner, _name(event_id)),
    ).fetchone()
    if row and row["fingerprint"] != fingerprint:
        raise Conflict("event id reused for different content")
    return row


def _letter_edge(db, recipient):
    if recipient!="A":raise Denied("no daily channel")
    db.execute(
        "INSERT OR IGNORE INTO evt_edges VALUES ('','letter',?,1,0,NULL)", (_name(recipient),)
    )


def receive(db: sqlite3.Connection, event_id: str, text: str, recipient: str = "A", *, received_at=None) -> str:
    """Trusted channel entry. A retry returns the initial id, even after consumption."""
    if recipient!='A':raise Denied('visitor route is A only')
    arrival.validate(received_at)
    if not isinstance(text, str):
        raise ValueError("letter must be text")
    fingerprint = digest([_name(recipient), text])
    with write(db):
        seen = _seen(db, "", event_id, fingerprint)
        if seen:
            return seen["letter_id"]
        _letter_edge(db, recipient)
        key = uuid4().hex
        db.execute("INSERT INTO evt_seen VALUES ('',?,?,?)", (event_id, fingerprint, key))
        db.execute(
            """
            INSERT INTO evt_queue(id,reader,owner,topic,version,event_id,payload,permit)
            SELECT ?,reader,owner,topic,version,?,?,permit FROM evt_edges
            WHERE owner='' AND topic='letter' AND reader=?
        """,
            (key, event_id, canonical({"text": text}), recipient),
        )
        arrival.record(db,key,received_at)
        return key


class Events:
    def __init__(self, db: sqlite3.Connection, actor: str):
        self.db = db
        self.actor = _name(actor)

    def publish(self, topic, version, description, *, audience, latest=False, share_emission=False):
        """Replace a whole offer. Changes, including audience changes, require a new version."""
        _name(topic)
        _version(version)
        _name(description)
        _flag(latest)
        _flag(share_emission)
        if isinstance(audience, str):
            raise ValueError("use a list of reader identities")
        readers = sorted({_name(reader) for reader in audience})
        # Preserve pre-existing publication fingerprints for unshared versions.
        fingerprint = digest([description, readers, latest] + ([True] if share_emission else []))
        with write(self.db):
            old = self.db.execute(
                "SELECT * FROM evt_topics WHERE owner=? AND topic=?", (self.actor, topic)
            ).fetchone()
            if old and version <= old["version"]:
                if (
                    version == old["version"]
                    and old["description"] is not None
                    and old["fingerprint"] == fingerprint
                ):
                    return
                raise Conflict("publication requires a newer version")
            self._close(topic)
            self.db.execute(
                "INSERT INTO evt_topics VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(owner,topic) DO UPDATE SET version=excluded.version,"
                "description=excluded.description, latest=excluded.latest,"
                "fingerprint=excluded.fingerprint",
                (self.actor, topic, version, description, latest, fingerprint),
            )
            if share_emission:
                self.db.execute("INSERT INTO evt_emission(owner,topic,version) VALUES(?,?,?)",
                                (self.actor, topic, version))
            self.db.executemany(
                "INSERT INTO evt_edges VALUES (?,?,?,?,NULL,NULL)",
                ((self.actor, topic, r, version) for r in readers),
            )

    def describe(self, topic, version, description):
        """Change only the description of one currently owned publication."""
        topic, version, description = _name(topic), _version(version), _name(description)
        with write(self.db):
            args = (self.actor,topic,version)
            previous = self.db.execute("""SELECT latest FROM evt_topics WHERE owner=? AND topic=?
                     AND version=? AND description IS NOT NULL""",args).fetchone()
            if not previous:
                raise Unavailable("no current publication")
            audience = [row[0] for row in self.db.execute("""SELECT reader FROM evt_edges
                        WHERE owner=? AND topic=? AND version=? ORDER BY reader""",args)]
            detail = bool(self.db.execute("SELECT 1 FROM evt_emission WHERE owner=? AND topic=? AND version=?",args).fetchone())
            mark = digest([description,audience,bool(previous[0])] + ([True] if detail else []))
            self.db.execute("""UPDATE evt_topics SET description=?,fingerprint=?
                       WHERE owner=? AND topic=? AND version=?""",(description,mark,*args))

    def _close(self, topic):
        self.db.execute("DELETE FROM evt_emission WHERE owner=? AND topic=?", (self.actor, topic))
        # Cascade removes pending payloads; fingerprints still suppress redelivery.
        self.db.execute("DELETE FROM evt_edges WHERE owner=? AND topic=?", (self.actor, topic))

    def retract(self, topic):
        with write(self.db):
            self._close(topic)
            self.db.execute(
                "UPDATE evt_topics SET description=NULL WHERE owner=? AND topic=?",
                (self.actor, topic),
            )

    # The older discovery contract exposes only the offer, unchanged after opt-in.
    # Subscription state is available in the march/2 directory.
    def discover(self) -> list[dict]:
        rows = self.db.execute(
            """
            SELECT t.* FROM evt_topics t JOIN evt_edges e USING(owner,topic,version)
            WHERE e.reader=? AND t.description IS NOT NULL ORDER BY t.owner,t.topic
        """,
            (self.actor,),
        )
        return [
            dict(
                owner=r["owner"],
                topic=r["topic"],
                version=r["version"],
                description=r["description"],
                latest=bool(r["latest"]),
            )
            for r in rows
        ]

    def subscribe(self, owner, topic, version, *, interrupt=False, latest=None):
        """Opt in to future deliveries. Only topics declared mergeable may coalesce."""
        edge = (_name(owner), _name(topic), self.actor)
        with write(self.db):
            row = self.db.execute(
                """
                SELECT t.latest,e.permit FROM evt_topics t JOIN evt_edges e USING(owner,topic,version)
                WHERE t.owner=? AND t.topic=? AND e.reader=? AND t.version=?
                  AND t.description IS NOT NULL
            """,
                (*edge, _version(version)),
            ).fetchone()
            if not row:
                raise Unavailable("topic unavailable")
            merge = row["latest"] if latest is None else _flag(latest)
            if merge and not row["latest"]:
                raise Denied("this topic requires individual delivery")
            self.db.execute(
                "UPDATE evt_edges SET merge_mode=?, permit=? "
                "WHERE owner=? AND topic=? AND reader=?",
                (merge, _permit(row["permit"], interrupt), *edge),
            )

    def stop_receiving(self, owner, topic, version):
        """Retain only a read reference. No saved payload outside the live grant."""
        edge=(_name(owner),_name(topic),self.actor,_version(version))
        with write(self.db):
            if not self.db.execute("""SELECT 1 FROM evt_edges WHERE owner=? AND topic=?
                     AND reader=? AND version=? AND merge_mode IS NOT NULL""",edge).fetchone():
                raise Denied("no matching subscription")
            rows="SELECT id FROM evt_queue WHERE owner=? AND topic=? AND reader=? AND version=?"
            self.db.execute("INSERT OR IGNORE INTO evt_kept(delivery) "+rows,edge)
            self.db.execute("UPDATE evt_queue SET permit=NULL WHERE id IN ("+rows+")",edge)
            # Retire both completed and pending jobs. A later subscription starts fresh.
            for table in ("watch_task","predicate_job"):
                self.db.execute("DELETE FROM "+table+" WHERE delivery IN ("+rows+")",edge)
            self.db.execute("""UPDATE evt_edges SET merge_mode=NULL,permit=NULL
                    WHERE owner=? AND topic=? AND reader=? AND version=?""",edge)

    def unsubscribe(self, owner, topic):
        edge = (_name(owner), _name(topic), self.actor)
        with write(self.db):
            self.db.execute("DELETE FROM evt_queue WHERE owner=? AND topic=? AND reader=?", edge)
            self.db.execute(
                "UPDATE evt_edges SET merge_mode=NULL,permit=NULL "
                "WHERE owner=? AND topic=? AND reader=?",
                edge,
            )

    def _interrupt(self, owner, topic, allowed):
        edge = (owner, topic, self.actor)
        row = self.db.execute(
            "SELECT permit FROM evt_edges WHERE owner=? AND topic=? "
            "AND reader=? AND merge_mode IS NOT NULL",
            edge,
        ).fetchone()
        if not row:
            raise Unavailable("subscription unavailable")
        self.db.execute(
            "UPDATE evt_edges SET permit=? WHERE owner=? AND topic=? AND reader=?",
            (_permit(row["permit"], allowed), *edge),
        )

    def set_interrupt(self, owner, topic, allowed):
        with write(self.db):
            self._interrupt(_name(owner), _name(topic), allowed)

    def set_letters_interrupt(self, allowed):
        with write(self.db):
            _letter_edge(self.db, self.actor)
            self._interrupt("", "letter", allowed)

    def emit(self, topic, version, event_id, payload, *, received_at=None):
        """Record delivery once per source id, even when there are no subscribers."""
        arrival.validate(received_at)
        source = (self.actor, _name(topic), _version(version))
        fingerprint = digest([topic, version, payload])
        with write(self.db):
            if _seen(self.db, self.actor, event_id, fingerprint):
                return
            if not self.db.execute(
                "SELECT 1 FROM evt_topics WHERE owner=? AND topic=? "
                "AND version=? AND description IS NOT NULL",
                source,
            ).fetchone():
                raise Unavailable("topic unavailable")
            self.db.execute(
                "INSERT INTO evt_seen VALUES (?,?,?,NULL)", (self.actor, event_id, fingerprint)
            )
            # Updated atomically with event deduplication and delivery, even with no subscribers.
            self.db.execute("UPDATE evt_emission SET emitted=1 WHERE owner=? AND topic=? AND version=? AND emitted=0",
                            source)
            rows = self.db.execute(
                "SELECT * FROM evt_edges WHERE owner=? AND topic=? "
                "AND version=? AND merge_mode IS NOT NULL",
                source,
            )
            body = canonical(payload)
            for row in rows:
                if row["merge_mode"]:
                    self.db.execute(
                        """DELETE FROM evt_queue WHERE owner=? AND topic=? AND reader=?
                           AND NOT EXISTS(SELECT 1 FROM evt_kept k WHERE k.delivery=evt_queue.id)""",
                        (self.actor, topic, row["reader"]),
                    )
                key = uuid4().hex
                self.db.execute(
                    """
                    INSERT INTO evt_queue(id,reader,owner,topic,version,event_id,payload,permit)
                    VALUES (?,?,?,?,?,?,?,?)
                """,
                    (key, row["reader"], *source, event_id, body, row["permit"]),
                )
                arrival.record(self.db,key,received_at)

    @staticmethod
    def _delivery(row):
        return dict(
            id=row["id"],
            owner=row["owner"],
            topic=row["topic"],
            version=row["version"],
            event_id=row["event_id"],
            payload=json.loads(row["payload"]),
            **({"retained":True} if "retained" in row.keys() and row["retained"] else {}),
        )

    def inbox(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM evt_readable WHERE reader=? ORDER BY seq", (self.actor,)
        )
        return [self._delivery(r) for r in rows]

    def read(self, delivery_id: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM evt_readable WHERE reader=? AND id=?", (self.actor, delivery_id)
        ).fetchone()
        if not row:
            raise Unavailable("delivery unavailable")
        return self._delivery(row)

    def next_interrupt(self) -> str | None:
        row = self.db.execute(
            "SELECT id FROM evt_pending WHERE reader=? AND permit IS NOT NULL AND may_interrupt ORDER BY seq LIMIT 1",
            (self.actor,),
        ).fetchone()
        return row["id"] if row else None

    def interrupt_allowed(self, delivery_id: str) -> bool:
        """Recheck under the same write transaction as the dispatch decision."""
        return bool(
            self.db.execute(
                "SELECT 1 FROM evt_pending WHERE reader=? AND id=? AND may_interrupt",
                (self.actor, delivery_id),
            ).fetchone()
        )

    def ack(self, delivery_id: str):
        with write(self.db):
            self.db.execute(
                "DELETE FROM evt_queue WHERE reader=? AND id=?", (self.actor, delivery_id)
            )
