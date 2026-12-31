"""Personal reminders for march/2. A wake is never evidence a task was done.

Only the host can issue an opportunity. Its actor and dispatch time are
authoritative for visibility, future dates, and the batch of due reminders.
"""
from . import activity, conditions
from .store import Conflict, Denied, Unavailable

MAX_TIME = 253402300799
FIELDS = {
    "plan": {"key", "ref", "at"},
    "set_condition": {"key", "version", "when", "at"},
    "reschedule": {"key", "version", "at"},
    "revise_plan": {"key", "version", "ref"},
    "close_plan": {"key", "version", "outcome"},
}
SCOPES = ("open", "pending", "due", "closed", "all", "ready")
DUE = "state='open' AND notified=0 AND at IS NOT NULL"


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agenda_item (
        actor TEXT NOT NULL REFERENCES host_actor(actor), key TEXT NOT NULL,
        ref TEXT NOT NULL, at INTEGER, version INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','done','drop')),
        notified INTEGER NOT NULL DEFAULT 0 CHECK(notified IN (0,1)),
        PRIMARY KEY(actor,key))""")
    db.execute(f"CREATE INDEX IF NOT EXISTS agenda_due ON agenda_item(actor,at) WHERE {DUE}")
    db.execute("""CREATE TABLE IF NOT EXISTS agenda_wake(
        op TEXT PRIMARY KEY REFERENCES host_turn(op),
        cutoff INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0))""")
    db.execute("""CREATE TABLE IF NOT EXISTS agenda_rest(
        actor TEXT PRIMARY KEY REFERENCES host_actor(actor), until INTEGER NOT NULL)""")
    conditions.install(db)
    activity.install(db)


def describe():
    return {
        "lookup": "agenda + key for private ref, or scope (open default), limit 1..32, after: last next",
        "recent": activity.HELP,
        "scope": "open, pending (due and unnotified), due (including notified), closed, all",
        "key": "unique per actor, up to 128 UTF-8 bytes. ref: free text up to 1024 bytes",
        "at": "future Unix second or null for no reminder. Edits require current version",
        "close_plan": "outcome done or drop. Closing is a personal declaration",
        "edit": "One change per key. Only ordinary absolute dates. No condition orders.",
        "wake": "one due count. Terminal success silences that batch only. Items stay open",
        "wait": "clear main clock, keep independent reminders. resume preserves interrupted clock",
        "sleep": "sleep until future at. A later primary clock can be resumed at rest end. pause: no automatic wake",
    }


def _text(value, limit):
    return type(value) is str and value.strip() and len(value.encode("utf-8")) <= limit


def validate_query(q):
    if "key" in q:
        if "recent" in q and (type(q["recent"]) is not int or not 1 <= q["recent"] <= 12):
            raise ValueError("invalid recent count")
        if set(q) - {"lookup", "key", "recent"} or not _text(q["key"], 128):
            raise ValueError("invalid agenda address")
        return
    limit = q.get("limit", 16)
    if (set(q) - {"lookup", "scope", "limit", "after"} or
            q.get("scope", "open") not in SCOPES or type(limit) is not int or not 1 <= limit <= 32
            or ("after" in q and not _text(q["after"], 128))):
        raise ValueError("invalid agenda page")


def validate_action(a):
    fields = FIELDS[a["op"]] | {"op"}
    if a["op"] == "plan" and "when" in a:
        fields.add("when")
    if a["op"] == "set_condition" and "ref" in a:
        fields.add("ref")
    if "when" in a and a["when"] is not None:
        conditions.validate(a["when"])
    if set(a) != fields or not _text(a["key"], 128):
        raise ValueError("invalid agenda action")
    if "version" in a and (type(a["version"]) is not int or not 1 <= a["version"] < 2**63 - 1):
        raise ValueError("invalid version")
    if "ref" in a and not _text(a["ref"], 1024):
        raise ValueError("invalid reference")
    if "at" in a and a["at"] is not None and (type(a["at"]) is not int or not 0 <= a["at"] <= MAX_TIME):
        raise ValueError("invalid reminder time")
    if "outcome" in a and a["outcome"] not in ("done", "drop"):
        raise ValueError("invalid outcome")


def next_time(db, actor):
    return db.execute(f"SELECT min(at) FROM agenda_item WHERE actor=? AND {DUE}", (actor,)).fetchone()[0]


def sleep_until(db, actor):
    row = db.execute("SELECT until FROM agenda_rest WHERE actor=?", (actor,)).fetchone()
    return row[0] if row else None


def set_rest(db, actor, until=None):
    db.execute("DELETE FROM agenda_rest WHERE actor=?", (actor,))
    if until is not None:
        db.execute("INSERT INTO agenda_rest VALUES(?,?)", (actor, until))


def batch(db, t, now, prior):
    """A clean inbox retry must not accidentally silence new reminders."""
    if t["cause"] not in ("clock", "agenda", "rest"):
        return None
    if prior is not None:
        # A retry can acknowledge the old hint again, never a later batch.
        row = db.execute("SELECT cutoff FROM agenda_wake WHERE op=?", (prior["op"],)).fetchone()
        if row is None:
            return None
        now = min(now, row["cutoff"])
    count = db.execute(f"SELECT count(*) FROM agenda_item WHERE actor=? AND {DUE} AND at<=?",
                       (t["actor"], now)).fetchone()[0]
    return (now, count) if count else None


def _view(row):
    return dict(row, notified=bool(row["notified"]))


def read(db, turn, q, cap, visible=None):
    """Directory omits refs. Pagination uses a local key, never another actor's cursor."""
    from .wire import encode
    actor = turn["actor"]
    if "key" in q:
        row = db.execute("""SELECT key,ref,at,version,state,notified FROM agenda_item
                            WHERE actor=? AND key=?""", (actor, q["key"])).fetchone()
        if not row:
            raise Unavailable()
        detail = dict(_view(row), **conditions.detail(db, turn, q["key"]))
        if "recent" in q:
            detail["recent"] = activity.read(db, turn, q["key"], q["recent"])
        return detail
    scope, size = q.get("scope", "open"), q.get("limit", 16)
    condition = {"ready": "key IN (SELECT key FROM condition_hit WHERE op=?)",
                 "all": "1", "open": "state='open'", "closed": "state!='open'",
                 "pending": DUE+" AND at<=?", "due": "state='open' AND at<=?"}[scope]
    args = [actor, q.get("after", "")]
    if scope == "ready":
        args.append(turn["op"])
    if scope in ("pending", "due"):
        args.append(turn["sent"])
    stream = db.execute(f"""SELECT key,at,version,state,notified FROM agenda_item
                         WHERE actor=? AND key>? AND {condition} ORDER BY key""", tuple(args))
    rows=[]
    for row in stream:
        if visible is None or visible(row["key"]):rows.append(row)
        if len(rows)>size:break
    items = [_view(row) for row in rows[:size]]
    while True:
        if rows and not items:
            raise Unavailable("one row does not fit")
        page = {"items": items, "next": items[-1]["key"] if len(rows) > len(items) else None}
        if not items or len(encode({"observation": {"lookup": "agenda", "result": page}})) <= cap:
            return page
        items.pop()


def add_plan(db, actor, key, ref, at, now):
    """Append one new plan without consuming a human turn's wake batch."""
    if not db.in_transaction:
        raise Denied()
    validate_action({"op":"plan", "key":key, "ref":ref, "at":at})
    if at is not None and at <= now:
        raise ValueError("a reminder must be in the future")
    return db.execute("""INSERT INTO agenda_item(actor,key,ref,at) VALUES(?,?,?,?)
                         ON CONFLICT(actor,key) DO NOTHING""", (actor,key,ref,at))


def apply(db, turn, actions):
    """Called within the same write savepoint as notes, acknowledgments and schedule."""
    if not db.in_transaction:
        raise Denied()
    actor = turn["actor"]
    wake = db.execute("SELECT cutoff,quantity FROM agenda_wake WHERE op=?", (turn["op"],)).fetchone()
    if wake:
        # The dispatch cutoff, not the receipt time, fixes this set. No other
        # actor can edit it. Closing keeps this fact. Moving resets the flag.
        updated = db.execute(f"UPDATE agenda_item SET notified=1 WHERE actor=? AND {DUE} AND at<=?",
                             (actor, wake["cutoff"]))
        if updated.rowcount != wake["quantity"]:
            raise Conflict("agenda changed after dispatch")
    conditions.consume(db, turn)
    keys = set()
    for a in actions:
        validate_action(a)
        key, op = a["key"], a["op"]
        if key in keys:
            raise Conflict("choose one edit per key")
        keys.add(key)
        if a.get("at") is not None and a["at"] <= turn["sent"]:
            raise ValueError("a reminder must be in the future")
        if op == "plan":
            changed = add_plan(db, actor, key, a["ref"], a["at"], turn["sent"])
        else:
            if op in ("reschedule", "set_condition"):
                fields, values = "at=?,notified=0", [a["at"]]
                if op == "set_condition" and "ref" in a:
                    fields += ",ref=?"
                    values.append(a["ref"])
            elif op == "revise_plan":
                fields, values = "ref=?", [a["ref"]]
            else:
                fields, values = "state=?", [a["outcome"]]
            changed = db.execute(f"""UPDATE agenda_item SET {fields},version=version+1
                                   WHERE actor=? AND key=? AND version=? AND state='open'""",
                                 (*values, actor, key, a["version"]))
        if changed.rowcount != 1:
            raise Conflict("missing, duplicate, closed or changed agenda item")
        if op in ("plan", "reschedule", "set_condition"):
            conditions.set_when(db, actor, key, a.get("when"))
        if op in ('plan','revise_plan'):
            import tempo
            tempo.bind_plan(db,turn,a)
