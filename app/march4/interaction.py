"""Trusted offline adapter. Model callables receive a fresh data view only.

A received lookup is an intent, never permission to replay a model request.
Commit the intent and its charge before claiming the next request. No callback
runs under the host's write lock. Only lookup arguments survive between calls.
"""

from __future__ import annotations

import json
from uuid import uuid4

from . import archive
from .store import Conflict, Denied, Unavailable, canonical, digest, write

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_request (
    request_id TEXT PRIMARY KEY NOT NULL,
    turn TEXT NOT NULL REFERENCES host_turn(op),
    step INTEGER NOT NULL CHECK(step > 0),
    step_limit INTEGER NOT NULL CHECK(step_limit >= step),
    fee_op TEXT UNIQUE NOT NULL REFERENCES fee_ops(op),
    state TEXT NOT NULL CHECK(state IN ('unknown','continue','applied','invalid','late')),
    input_hash TEXT NOT NULL,
    response_hash TEXT,
    query TEXT,
    UNIQUE(turn,step),
    CHECK((state='unknown') = (response_hash IS NULL)),
    CHECK((state='continue') = (query IS NOT NULL))
)
"""


def check_limit(limit):
    if type(limit) is not int or not 1 <= limit < 2**63:
        raise ValueError("expected a positive finite request count")


def lookup_intent(output):
    """A query and a final choice are disjoint. No pass-through kwargs."""
    if type(output) is not dict or "lookup" not in output:
        return None
    name = output["lookup"]
    fields = set(output) - {"lookup"}
    if name in ("inbox", "discover", "process", "results", "repair"):
        valid = not fields
    elif name in ("material", "rule"):
        key = output.get("key")
        valid = type(key) is str and bool(key.strip())
        if name == "rule":
            valid = valid and len(key) <= 128
        if name == "material" and fields == {"key", "version"}:
            version = output["version"]
            valid = valid and type(version) is int and 1 <= version < 2**63
        else:
            valid = valid and fields == {"key"}
    else:
        valid = False
    if not valid or len(canonical(output).encode()) > 8192:
        raise ValueError("invalid lookup")
    return output


def latest(db, turn):
    return db.execute(
        "SELECT * FROM model_request WHERE turn=? ORDER BY step DESC LIMIT 1", (turn,)
    ).fetchone()


def _request(db, request_id):
    row = db.execute("SELECT * FROM model_request WHERE request_id=?", (request_id,)).fetchone()
    if not row:
        raise Unavailable("unknown model request")
    return row


def issue(db, turn, actor, step, limit, fee_op, view):
    """Called in the same transaction as the ledger dispatch, including step one."""
    request_id = uuid4().hex
    db.execute(
        """INSERT INTO model_request(request_id,turn,step,step_limit,fee_op,state,input_hash)
           VALUES(?,?,?,?,?,'unknown',?)""",
        (request_id, turn, step, limit, fee_op, digest(view)),
    )
    archive.record(db, "model_dispatch", {"turn": turn, "request": request_id, "step": step})
    return {"turn": turn, "actor": actor, "request_id": request_id, "view": view}


def record_response(db, request, phase, fingerprint, units, query=None):
    db.execute(
        "UPDATE model_request SET state=?,response_hash=?,query=? WHERE request_id=?",
        (phase, fingerprint, canonical(query) if query else None, request["request_id"]),
    )
    archive.record(
        db,
        "model_receipt",
        {"turn": request["turn"], "request": request["request_id"], "phase": phase, "units": units},
    )


class Interaction:
    """One model request costs one simulated unit. Local lookups cost zero.

    The caller supplies separate actor-bound policies. Only the trusted caller
    sees request IDs, selects a callable, or reconciles a missing receipt.
    """

    def __init__(self, host, max_steps=4):
        check_limit(max_steps)
        self.host = host
        self.max_steps = max_steps

    def start(self, now, *, actors=None):
        return self.host.next_packet(now, max_steps=self.max_steps, actors=actors)

    def receive(self, request_id, output):
        request = _request(self.host.db, request_id)
        return self.host.finish(
            request["turn"],
            output,
            request_id=request_id,
            actual=1,
            evidence="offline-" + request_id,
        )

    def advance(self, request_id):
        """Claim a *new* request from a committed lookup. Never resend an old one."""
        host = self.host
        if host.db.in_transaction:
            raise Conflict("dispatch requires its own transaction")
        with write(host.db):
            previous = _request(host.db, request_id)
            if host.db.execute(
                "SELECT 1 FROM session_call WHERE request_id=?", (request_id,)
            ).fetchone():
                raise Conflict("resume through the original model protocol")
            turn = host._turn(previous["turn"])
            if (
                turn["phase"] != "unknown"
                or previous["state"] != "continue"
                or latest(host.db, turn["op"])["request_id"] != request_id
            ):
                return None
            if not host._current(turn):
                host._close_continuation(turn)
                return None
            fee_op = uuid4().hex
            if not host._service() or not host.ledger.reserve(fee_op, turn["actor"], 1):
                return None
            query = json.loads(previous["query"])
            try:
                result = host.lookup(turn["op"], **_lookup_args(query))
                observation = {**query, "result": result}
            except (Unavailable, Denied):
                observation = {**query, "error": "unavailable"}
            host.ledger.dispatch(fee_op)
            return issue(
                host.db,
                turn["op"],
                turn["actor"],
                previous["step"] + 1,
                previous["step_limit"],
                fee_op,
                {"observation": observation},
            )

    def run(self, now, models):
        """Drive one eligible opportunity. A raised model error leaves the charge unknown."""
        models = dict(models)
        if not all(callable(model) for model in models.values()):
            raise ValueError("expected one callable per configured actor")
        packet = self.start(now, actors=models.keys())
        if packet is None:
            return None
        actor, turn = packet["actor"], packet["turn"]
        model = models[actor]
        while packet:
            output = model(packet["view"])
            phase = self.receive(packet["request_id"], output)
            if phase != "continue":
                break
            packet = self.advance(packet["request_id"])
        row = self.host._turn(turn)
        if row["phase"] == "unknown" and phase == "continue":
            reason = self.host.status(actor, now)["status"]
        else:
            phase, reason = row["phase"], row["reason"]
        return {"turn": turn, "actor": actor, "phase": phase, "reason": reason}


def _lookup_args(query):
    return {"query": query["lookup"], "key": query.get("key"), "version": query.get("version")}
