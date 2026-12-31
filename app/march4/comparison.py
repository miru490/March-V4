"""Private comparisons on chosen, still-visible deliveries.

A trial is a counterfactual. An actual is the recorded outcome of a predicate
job, not evidence of a wake, correctness or approval. No generic scoring.
"""
import json

from .rules import Rules, _label, _spec
from .store import Unavailable, canonical, digest


def describe():
    return {
        "methods": "1..2 distinct {name,version} (own, may be paused) or {spec} (draft)",
        "deliveries": "1..8 distinct pending inbox id strings, in desired order. Each <=65536 UTF-8 bytes",
        "rows": "delivery + cells in methods order. trial: dry run or UNSUPPORTED. actual: recorded agenda "
                "predicate status for that version, UNSETTLED or NOT_RECORDED (always for drafts)",
        "scope": "private; one tool use, no activation, quota debit, read receipt, judgment or new wake",
    }


def validate(query):
    from .inbox import address
    if set(query) != {"tool", "methods", "deliveries"}:
        raise ValueError("invalid comparison fields")
    items, ids = query["methods"], query["deliveries"]
    if (type(ids) is not list or not 1 <= len(ids) <= 8 or not all(map(address, ids))
            or len(set(ids)) != len(ids)):
        raise ValueError("invalid sample")
    if type(items) is not list or not 1 <= len(items) <= 2:
        raise ValueError("invalid columns")
    for m in items:
        if type(m) is dict and set(m) == {"spec"}:
            _spec(m["spec"])
        elif (type(m) is dict and set(m) == {"name", "version"}
              and type(m["version"]) is int and 1 <= m["version"] < 2**63):
            _label(m["name"])
        else:
            raise ValueError("invalid comparison method")
    if len({canonical(m) for m in items}) != len(items):
        raise ValueError("duplicate column")


def _record(db, actor, key, method, checksum):
    if "spec" in method:
        return None
    row = db.execute(
        """SELECT epoch,checksum,status FROM predicate_job
           WHERE reader=? AND delivery=? AND program=? AND version=?""",
        (actor, key, method["name"], method["version"]),
    ).fetchone()
    if row is None:
        return None
    if row["checksum"] != checksum or row["status"] not in (
        None, "MATCH", "NO_MATCH", "INPUT_MISSING", "INCONCLUSIVE",
        "DENIED", "LIMITED", "FAILED", "STALE",
    ):
        raise Unavailable()
    return [row["epoch"], row["status"]]


def _delivery(db, actor, key):
    row = db.execute(
        """SELECT e.owner,e.topic,e.version,e.event_id,e.payload,x.pos,s.fingerprint,s.letter_id
           FROM evt_pending e JOIN inbox_order x ON x.delivery=e.id AND x.reader=e.reader
           JOIN evt_seen s ON s.owner=e.owner AND s.event_id=e.event_id
           WHERE e.reader=? AND e.id=? AND length(CAST(e.payload AS BLOB))<=65536""",
        (actor, key),
    ).fetchone()
    if row is None:
        raise Unavailable()
    data = json.loads(row["payload"])
    if canonical(data) != row["payload"]:
        raise Unavailable()
    if row["owner"]:
        expected = digest([row["topic"], row["version"], data])
        if row["letter_id"] is not None:
            raise Unavailable()
    else:
        if (row["letter_id"] != key or row["topic"] != "letter" or row["version"] != 1
                or type(data) is not dict or set(data) != {"text"} or type(data["text"]) is not str):
            raise Unavailable()
        expected = digest([actor, data["text"]])
    if expected != row["fingerprint"]:
        raise Unavailable()
    return data, [row["owner"], row["event_id"], row["pos"], expected]


def snapshot(db, actor, query):
    """Bind all rows or none in the caller's transaction. Never retain copies in pins."""
    rules = Rules(db, actor)
    try:
        specs = []
        for method in query["methods"]:
            if "spec" in method:
                spec = method["spec"]
            else:
                if not rules._authorized(rules._program(method["name"])):
                    raise Unavailable()
                spec = rules.source(method["name"], method["version"])
            specs.append(spec)
        checksums = [digest(s) for s in specs]
        rows, refs = [], []
        for key in query["deliveries"]:
            data, source = _delivery(db, actor, key)
            records = [_record(db, actor, key, m, d) for m, d in zip(query["methods"], checksums)]
            rows.append((key, data, records))
            refs.append((key, source, records))
        return digest([actor, query, checksums, refs]), specs, rows
    except (TypeError, ValueError, RecursionError, Unavailable):
        raise Unavailable() from None


def evaluate(db, actor, query, binding):
    rules = Rules(db, actor)
    current, specs, samples = snapshot(db, actor, query)
    if binding != current:
        raise Unavailable()
    rows = []
    for key, data, records in samples:
        cells = []
        for spec, record in zip(specs, records):
            try:
                trial = rules.trial(spec, data)["status"]
            except (TypeError, ValueError, RecursionError):
                trial = "UNSUPPORTED"
            actual = "NOT_RECORDED" if record is None else (record[1] or "UNSETTLED")
            cells.append({"trial": trial, "actual": actual})
        rows.append({"delivery": key, "cells": cells})
    return {"status": "OK", "rows": rows}
