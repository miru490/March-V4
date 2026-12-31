"""Narrow data-only interface from a test decision to the actor's own workspace."""

from __future__ import annotations

from .events import Events
from .materials import Materials
from .rules import Rules
from .store import Denied, canonical
from .watch import Watches

ACTION_FIELDS = {
    "note": {"key", "title", "body"},
    "publish": {"topic", "version", "description", "audience"},
    "subscribe": {"source", "topic", "version", "interrupt"},
    "emit": {"topic", "version", "event_id", "payload"},
    "withdraw": {"topic"},
    "rule": {"name", "spec"},
    "watch": {"source", "topic", "version", "name"},
    "pause_rule": {"name"},
    "activate_rule": {"name", "version"},
    "unwatch": {"source", "topic", "version"},
    "letter_interrupt": {"enabled"},
}


def action_fields(action):
    """All old required fields stay unchanged. Only the publisher opts in."""
    op = action.get("op")
    fields = ACTION_FIELDS.get(op)
    if op == "publish" and "share_emission" in action:
        return fields | {"share_emission"}
    return fields


def apply_actions(db, actor: str, actions: list, *, enqueue_time=None):
    """Called only inside a host savepoint. No caller-supplied principal or SQL."""
    if type(actions) is not list or len(actions) > 8 or len(canonical(actions).encode()) > 16384:
        raise ValueError("oversized action list")
    tools = Rules(db, actor)
    area = Events(db, actor)
    for a in actions:
        if not isinstance(a, dict):
            raise ValueError("action must be an object")
        op = a.get("op")
        if op not in ACTION_FIELDS or set(a) != action_fields(a) | {"op"}:
            raise ValueError("unrecognized operation or fields")
        # These two operations bind the address directly in SQL. Reject
        # malformed model data here, without suppressing storage failures.
        if op in ("withdraw", "watch", "unwatch"):
            if type(a["topic"]) is not str or not a["topic"].strip():
                raise ValueError("invalid topic")
        if op in ("watch", "unwatch"):
            if type(a["source"]) is not str or not a["source"].strip():
                raise ValueError("invalid source")
            if type(a["version"]) is not int or not 1 <= a["version"] < 2**63:
                raise ValueError("invalid version")
        if op == "note":
            if not isinstance(a["key"], str) or not a["key"].strip():
                raise ValueError("missing local key")
            Materials(db, actor).create(f"{len(actor)}:{actor}:{a['key']}", a["title"], a["body"])
        elif op == "publish":
            audience = a["audience"]
            if type(audience) is not list or any(
                type(peer) is not str
                or not db.execute("SELECT 1 FROM host_actor WHERE actor=?", (peer,)).fetchone()
                for peer in audience
            ):
                raise Denied("audience unavailable")
            area.publish(a["topic"], a["version"], a["description"], audience=audience,
                         share_emission=a.get("share_emission", False))
        elif op == "subscribe":
            area.subscribe(a["source"], a["topic"], a["version"], interrupt=a["interrupt"])
        elif op == "emit":
            area.emit(a["topic"], a["version"], a["event_id"], a["payload"],
                      received_at=enqueue_time() if enqueue_time is not None else None)
        elif op == "withdraw":
            area.retract(a["topic"])
        elif op == "rule":
            version = tools.register(a["name"], a["spec"], ordinary=True)
            tools.activate(a["name"], version)
        elif op == "watch":
            Watches(db, actor).bind(a["source"], a["topic"], a["version"], a["name"])
        elif op == "unwatch":
            if not db.execute(
                """SELECT 1 FROM watch_route
                   WHERE reader=? AND owner=? AND topic=? AND version=?""",
                (actor, a["source"], a["topic"], a["version"]),
            ).fetchone():
                raise Denied("no current binding")
            Watches(db, actor).unbind(a["source"], a["topic"])
        elif op == "activate_rule":
            tools.activate(a["name"], a["version"])
        elif op == "pause_rule":
            tools.pause(a["name"])
        elif op == "letter_interrupt":
            area.set_letters_interrupt(a["enabled"])
