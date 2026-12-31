"""Paged access to visible originals. Cursors locate a page, never grant access."""

import codecs
import hashlib
import hmac
import re
from secrets import token_bytes

from .materials import Materials
from .store import Unavailable, canonical, digest, write

SCHEMA = """
CREATE TABLE IF NOT EXISTS mat_cursor_seed (
    id INTEGER PRIMARY KEY CHECK(id=1),
    seed BLOB NOT NULL CHECK(length(seed)=32)
)
"""
MAX_ITEMS = 16
MAX_CHARS = 2048
_UNAVAILABLE = "material unavailable"


def _check_key(key):
    if type(key) is not str or not key.strip() or len(key.encode()) > 1024:
        raise ValueError("invalid material key")


def validate(query):
    if type(query) is not dict:
        raise ValueError("expected a material query")
    if query.get("lookup") == "catalog":
        maximum = MAX_ITEMS
        if set(query) - {"lookup", "after", "limit", "scope"} or query.get(
            "scope", "visible"
        ) not in ("visible", "indexed"):
            raise ValueError("invalid catalog fields")
        if "after" in query:
            _check_key(query["after"])
    elif query.get("lookup") == "segment":
        maximum = MAX_CHARS
        if set(query) - {"lookup", "key", "version", "cursor", "limit"}:
            raise ValueError("invalid segment fields")
        _check_key(query.get("key"))
        version = query.get("version", 1)
        if type(version) is not int or not 1 <= version < 2**63:
            raise ValueError("invalid revision")
        if "cursor" in query:
            # 8-byte code point offset, 32-byte reference digest, 32-byte MAC, in hex.
            token = query["cursor"]
            if type(token) is not str or not re.fullmatch("[0-9a-f]{144}", token):
                raise ValueError("invalid cursor format")
    else:
        raise ValueError("unknown material query")
    limit = query.get("limit", 1)
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError("invalid page size")


def _grant_epoch(db, actor):
    # Personal scheduling can span pages. Only actual grant changes fence a
    # cursor kept in my_space for a later heartbeat.
    row = db.execute(
        """SELECT coalesce((SELECT max(revision) FROM host_change
                           WHERE actor=h.actor AND origin='grant changed'),0)
           FROM host_actor h WHERE actor=? AND granted=1 AND mode<>'pause'""",
        (actor,),
    ).fetchone()
    if not row:
        raise Unavailable(_UNAVAILABLE)
    return row[0]


def _row(db, actor, key, version):
    row = db.execute(
        """SELECT revision_id,key,version,digest,title,author,owner,source,generation
           FROM hr_versions AS a
           WHERE a.actor=? AND a.key=? AND a.version=COALESCE(?,
                 (SELECT max(v.version) FROM hr_versions v WHERE v.key=a.key AND v.actor=a.actor))""",
        (actor, key, version),
    ).fetchone()
    if not row:
        raise Unavailable(_UNAVAILABLE)
    return row


def _reference(db, actor, row, latest):
    return {
        "actor": actor,
        "grant_epoch": _grant_epoch(db, actor),
        "key": row["key"],
        "latest": latest,
        "version": row["version"],
        "digest": row["digest"],
        "generation": row["generation"],
    }


def _sign(db, ref, payload):
    # One random seed per working database. No growing cache of cursors or text.
    stored = db.execute("SELECT seed FROM mat_cursor_seed WHERE id=1").fetchone()
    if stored:
        seed = stored[0]
    else:
        seed = token_bytes(32)
        db.execute("INSERT INTO mat_cursor_seed VALUES(1,?)", (seed,))
    fixed = None if ref["latest"] else ref["version"]
    message = canonical([ref["actor"], ref["key"], fixed, payload]).encode()
    return hmac.digest(seed, message, "sha256").hex()


def _locate(db, actor, query):
    row = _row(db, actor, query["key"], query.get("version"))
    ref = _reference(db, actor, row, "version" not in query)
    cursor = query.get("cursor")
    if cursor is None:
        return row, ref, 0
    # Authenticate the principal, key and selection mode before disclosing staleness.
    if not hmac.compare_digest(cursor[80:], _sign(db, ref, cursor[:80])):
        raise Unavailable(_UNAVAILABLE)
    if cursor[16:80] != digest(ref):
        return row, None, None
    return row, ref, int(cursor[:16], 16)


def _verified_slice(db, row, offset, limit):
    """Check the original JSON-string digest without keeping the whole text in memory."""
    decode = codecs.getincrementaldecoder("utf-8")()
    checksum = hashlib.sha256(b'"')
    position = 0
    parts = []
    with db.blobopen("mat_revisions", "body", row["revision_id"], readonly=True) as body:
        while chunk := body.read(16384):
            try:
                text = decode.decode(chunk, final=body.tell() == len(body))
            except UnicodeDecodeError:
                raise Unavailable(_UNAVAILABLE) from None
            # Canonical JSON escapes individual code points independently.
            checksum.update(canonical(text)[1:-1].encode())
            end = position + len(text)
            if offset < end and position < offset + limit:
                parts.append(text[max(0, offset - position) : offset + limit - position])
            position = end
    checksum.update(b'"')
    if checksum.hexdigest() != row["digest"]:
        raise Unavailable(_UNAVAILABLE)
    return "".join(parts), position


def _metadata(row):
    return {k: row[k] for k in ("key", "version", "digest", "owner", "author", "source", "title")}


def read(db, actor, query):
    validate(query)
    with write(db):
        if query["lookup"] == "catalog":
            _grant_epoch(db, actor)
            limit = query.get("limit", 8)
            area = Materials(db, actor)
            if query.get("scope") == "indexed":
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mat_catalog'"
                ).fetchone():
                    raise Unavailable("personal index unavailable")
                listing = area.catalog
            else:
                listing = area.originals
            rows = listing(after=query.get("after"), limit=limit + 1)
            return {
                "status": "OK",
                "items": [_metadata(row) for row in rows[:limit]],
                "next": rows[limit - 1]["key"] if len(rows) > limit else None,
            }
        row, ref, offset = _locate(db, actor, query)
        if ref is None:
            return {"status": "STALE"}
        text, length = _verified_slice(db, row, offset, query.get("limit", 512))
        following = offset + len(text)
        cursor = None
        if following < length:
            payload = f"{following:016x}" + digest(ref)
            cursor = payload + _sign(db, ref, payload)
        return {
            "status": "OK",
            **_metadata(row),
            "offset": offset,
            "text": text,
            "next": cursor,
        }


def pin(db, actor, query):
    """Capture the exact basis of a successful read in the same dispatch transaction."""
    if query.get("lookup") != "segment":
        return None
    validate(query)
    with write(db):
        try:
            return _locate(db, actor, query)[1]
        except Unavailable:
            return None


def valid(db, actor, pin):
    """Recheck before an effect. Caller binds the principal and owns the transaction."""
    if (
        type(pin) is not dict
        or pin.get("actor") != actor
        or type(pin.get("key")) is not str
        or type(pin.get("latest")) is not bool
        or type(pin.get("version")) is not int
        or not 1 <= pin["version"] < 2**63
    ):
        return False
    with write(db):
        try:
            row = _row(db, actor, pin["key"], None if pin["latest"] else pin["version"])
            if _reference(db, actor, row, pin["latest"]) != pin:
                return False
            _verified_slice(db, row, 0, 0)
            return True
        except Unavailable:
            return False
