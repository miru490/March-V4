"""Native, actor-scoped inbox operations for march/2.

The directory is a view, never evidence of a complete read. A withdrawn entry
invalidates the old decision. Only a new opportunity may make a new decision.
"""
import json
import re
from uuid import uuid4

from . import arrival, predicate_jobs
from .events import Events
from .store import Denied, Unavailable, canonical

PAGE_LIMIT = 64
CURSORS = 64
TITLE_CHARS = 96
PART_CHARS = 2048
RECOVERY = "inbox-recheck:"
STALE = "inbox_changed"
FIELDS = {name: {"delivery"} for name in ("ack_read", "ack_letter", "mark_parts")}
CLEAN_READS = ("self", "status", "budget", "inbox", "capabilities")
CLEAN_WRITES = ("note", *FIELDS)


FIELDS["local_reply"]={"delivery","body"}

def install(db):
    """Upgrade explicit version-1/2 copies. Never renumber retained deliveries."""
    db.execute(arrival.SCHEMA)
    db.execute("""CREATE INDEX IF NOT EXISTS evt_wake_candidates
                  ON evt_queue(reader,seq) WHERE permit IS NOT NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS inbox_order(
        pos INTEGER PRIMARY KEY AUTOINCREMENT, reader TEXT NOT NULL,
        delivery TEXT NOT NULL UNIQUE REFERENCES evt_queue(id) ON DELETE CASCADE)""")
    db.execute("CREATE INDEX IF NOT EXISTS inbox_reader ON inbox_order(reader,pos)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS inbox_add AFTER INSERT ON evt_queue BEGIN
        INSERT INTO inbox_order(reader,delivery) VALUES(NEW.reader,NEW.id); END""")
    db.execute("""INSERT INTO inbox_order(reader,delivery)
        SELECT reader,id FROM evt_queue q WHERE NOT EXISTS
        (SELECT 1 FROM inbox_order WHERE delivery=q.id) ORDER BY seq""")
    db.execute("""CREATE TABLE IF NOT EXISTS inbox_cursor(
        serial INTEGER PRIMARY KEY, reader TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
        pos INTEGER NOT NULL, ceiling INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS inbox_recent ON inbox_cursor(reader,serial)")
    db.execute("""CREATE TABLE IF NOT EXISTS inbox_parts(
        reader TEXT NOT NULL, delivery TEXT NOT NULL REFERENCES evt_queue(id) ON DELETE CASCADE,
        piece INTEGER NOT NULL, PRIMARY KEY(reader,delivery,piece))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS inbox_revoke AFTER UPDATE OF granted ON host_actor
        WHEN NEW.granted=0 BEGIN
        DELETE FROM inbox_cursor WHERE reader=NEW.actor;
        DELETE FROM inbox_parts WHERE reader=NEW.actor;
        END""")


def address(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{32}", value) is not None


def selector(query):
    if query.get("lookup") != "inbox" or len(query) == 1:
        return None
    if set(query) <= {"lookup", "directory", "cursor", "visitor_only"} and ("visitor_only" not in query or query["visitor_only"] is True):
        limit = query.get("directory")
        if type(limit) is int and 1 <= limit <= PAGE_LIMIT:
            if "cursor" not in query or address(query["cursor"]):
                return "directory"
    if (set(query) == {"lookup", "delivery", "arrival"} and query["arrival"] is True
            and address(query["delivery"])):
        return "arrival"
    if (set(query) == {"lookup", "delivery", "progress"} and query["progress"] is True
            and address(query["delivery"])):
        return "progress"
    if set(query) <= {"lookup", "delivery", "part"} and address(query.get("delivery")):
        if "part" not in query:
            return "body"
        if type(query["part"]) is int and 0 <= query["part"] < 2**31:
            return "part"
    raise ValueError("invalid inbox selector")


def describe():
    return {
        "arrival": arrival.HELP,
        "delivery": {"lookup": "inbox", "delivery": "<id>"},
        "part": "optional 0-based JSON text slice beside delivery",
        "directory": {"lookup": "inbox", "directory": 12},
        "directory_next": {"lookup": "inbox", "directory": 12, "cursor": "<last row.next>"},
        "directory_fields": f"directory is an integer 1..{PAGE_LIMIT}. Optional cursor from last row.next, recent {CURSORS} only. Sender title may be missing, wrong or cut.",
        "progress": "delivery id + progress:true returns marked count, first_missing (0-based or null), parts and ack. No read proof",
        "notice": "id only, ack names the allowed action after reading. Null means a protected job",
        "resume": "interrupt only, keep the previous clock or wait. Wait replaces a planned clock",
        "mark_parts": "retain numbers of pieces delivered this turn",
        "ack_read": "unwatched topic after addressed read or all parts including a current part",
        "ack_letter": "direct letter under the same read proof, never a topic",
        "on_change": "stale private writes fail, one fresh inbox opportunity may follow",
    }


def acknowledgment(db, actor, key, *, interrupt=False):
    """Return a scoped action hint without reading title, source ID or body.

    The hint is never authority. Re-check it on both sides of a compound commit.
    """
    row = db.execute(
        """SELECT (p.owner='') AS letter, p.may_interrupt,
                  EXISTS(SELECT 1 FROM watch_task w
                         WHERE w.delivery=p.id AND w.reader=p.reader) AS protected
           FROM evt_readable p WHERE p.reader=? AND p.id=?""",
        (actor, key),
    ).fetchone()
    if not row or (interrupt and not row["may_interrupt"]):
        raise Unavailable("delivery unavailable")
    if row["protected"] or predicate_jobs.pending(db, actor, key):
        return None
    return "ack_letter" if row["letter"] else "ack_read"


def notice(db, turn):
    key = turn["delivery"]
    return {"id": key, "notice": True,
            "ack": acknowledgment(db, turn["actor"], key, interrupt=True)}


def finish_notice(db, turn):
    """Spend one wake-up permission only on successful terminal commit.

    The edge retains its grant for future deliveries. The same message stays
    accessible until explicitly acknowledged, withdrawn or superseded.
    """
    if not db.in_transaction or not turn["delivery"]:
        raise Denied()
    db.execute("UPDATE evt_queue SET permit=NULL WHERE reader=? AND id=?",
               (turn["actor"], turn["delivery"]))


def _directory(db, actor, query, cap):
    from .wire import encode

    visiting=bool(query.get("visitor_only"))
    if visiting and actor!="A":raise Unavailable()
    if "cursor" in query:
        row = db.execute(
            "SELECT pos,ceiling FROM inbox_cursor WHERE reader=? AND token=?",
            (actor, query["cursor"]),
        ).fetchone()
        if not row:
            raise Unavailable()
        start, ceiling = row
    else:
        start = 0
        ceiling = db.execute(
            "SELECT COALESCE(MAX(pos),0) FROM inbox_order WHERE reader=?", (actor,)
        ).fetchone()[0]
    # Recheck live permissions. Stable high water, no OFFSET and no reliance on
    # the reusable evt_queue.seq. Fetch at most one extra ID, not N bodies.
    entries = db.execute(
        """SELECT x.pos,p.id,p.retained FROM inbox_order x JOIN evt_readable p
           ON p.id=x.delivery AND p.reader=x.reader
           WHERE x.reader=? AND x.pos>? AND x.pos<=? AND (?=0 OR (p.owner='' AND p.topic='letter')) ORDER BY x.pos LIMIT ?""",
        (actor, start, ceiling, int(visiting), query["directory"] + 1),
    ).fetchall()
    if not entries:
        return []
    rows = []
    token = uuid4().hex
    events = Events(db, actor)
    for entry in entries[:query["directory"]]:
        payload = events.read(entry["id"])["payload"]
        title = payload.get("title") if isinstance(payload, dict) else None
        if not isinstance(title, str):
            title = ""
        rows.append({"id": entry["id"], "title": title[:TITLE_CHARS], "cut": len(title) > TITLE_CHARS})
        if entry["retained"]:
            rows[-1]["retained"]=True
    while rows:
        more = len(rows) < len(entries)
        if more:
            rows[-1]["next"] = token
        if len(encode({"observation": {"lookup": "inbox", "result": rows}})) <= cap:
            break
        rows.pop()
    if not rows:
        raise Unavailable("one row does not fit")
    if more:
        db.execute(
            "INSERT INTO inbox_cursor(reader,token,pos,ceiling) VALUES(?,?,?,?)",
            (actor, token, entries[len(rows)-1]["pos"], ceiling),
        )
        db.execute(
            """DELETE FROM inbox_cursor WHERE reader=? AND serial NOT IN
               (SELECT serial FROM inbox_cursor WHERE reader=? ORDER BY serial DESC LIMIT ?)""",
            (actor, actor, CURSORS),
        )
    return rows


def read(db, actor, query, cap, *, sent=None):
    kind = selector(query)
    if kind == "arrival":
        return arrival.read(db,actor,query["delivery"],sent)
    if kind == "directory":
        return _directory(db, actor, query, cap)
    msg = Events(db, actor).read(query["delivery"])
    if kind == "body":
        return [msg]
    raw = canonical(msg["payload"])
    count = (len(raw) + PART_CHARS - 1) // PART_CHARS
    if kind == "progress":
        # Return a bounded bookmark even for many, sparse, out-of-order reads.
        marked = first_missing = 0
        for (piece,) in db.execute(
            "SELECT piece FROM inbox_parts WHERE reader=? AND delivery=? ORDER BY piece",
            (actor, msg["id"]),
        ):
            if piece == first_missing:
                first_missing += 1
            marked += 1
        return [{"id": msg["id"], "parts": count, "marked": marked,
                 "first_missing": first_missing if first_missing < count else None,
                 "ack": acknowledgment(db, actor, msg["id"])}]
    index = query["part"]
    if index >= count:
        raise Unavailable()
    return [{"id": msg["id"], "part": index, "parts": count,
             "fragment": raw[index*PART_CHARS:(index+1)*PART_CHARS]}]


def _issued(db, turn):
    # The call bearing the query gets 'read' and the exact IDs only after
    # session._next actually built and issued the response within the byte cap.
    for query, pin in db.execute(
        """SELECT r.query,c.pin FROM model_request r JOIN session_call c USING(request_id)
           WHERE r.turn=? AND c.observed='read' AND c.pin IS NOT NULL""",
        (turn["op"],),
    ):
        q = json.loads(query)
        refs = json.loads(pin)
        if selector(q) and isinstance(refs, dict) and refs.get("messages"):
            yield q, refs["messages"]


def lost_delivery(db, turn):
    return any(
        not db.execute("SELECT 1 FROM evt_readable WHERE reader=? AND id=?",
                       (turn["actor"], key)).fetchone()
        for _, messages in _issued(db, turn) for key in messages
    )


def _proof(db, turn):
    complete, parts = set(), {}
    for query, messages in _issued(db, turn):
        key = query.get("delivery")
        if not key or messages != [key]:
            continue
        kind = selector(query)
        if kind == "part":
            parts.setdefault(key, set()).add(query["part"])
        elif kind == "body":
            complete.add(key)
    for key, current in parts.items():
        prior = {r[0] for r in db.execute(
            "SELECT piece FROM inbox_parts WHERE reader=? AND delivery=?", (turn["actor"], key)
        )}
        raw = canonical(Events(db, turn["actor"]).read(key)["payload"])
        count = (len(raw) + PART_CHARS - 1) // PART_CHARS
        covered = current | prior
        if len(covered) == count and all(0 <= i < count for i in covered):
            complete.add(key)
    return complete, parts


def commit(host, turn, output):
    """Run inside the caller's savepoint. Failures undo both workspace writes and receipts."""
    db, actor = host.db, turn["actor"]
    actions = output.get("actions", [])
    confirmations = [a for a in actions if a["op"] in ("ack_read", "ack_letter")]
    acks = [a["delivery"] for a in confirmations]
    marks = [a["delivery"] for a in actions if a["op"] == "mark_parts"]
    clean = recovering(db, turn)
    replies = [a for a in actions if a["op"]=="local_reply"]
    if replies:
        if actor!="A":raise Denied("no visitor channel")
        if clean or len(replies)!=1 or acks!=[replies[0]["delivery"]] or confirmations[0]["op"]!="ack_letter":
            raise Denied("one addressed letter required")
    if not clean and not acks and not marks:
        return host._commit_choice(turn, output)
    if not db.in_transaction or len(set(acks + marks)) != len(acks + marks):
        raise Denied()
    complete, parts = _proof(db, turn)
    if not set(acks) <= complete or not set(marks) <= set(parts):
        raise Denied()
    if clean:
        if any(a["op"] not in CLEAN_WRITES for a in actions):
            raise Denied()
        if ("my_space" in output or any(a["op"] == "note" for a in actions)) and not complete:
            raise Denied("read a currently visible body before writing in a recheck")
    events = Events(db, actor)

    def validate_batch():
        for action in confirmations:
            key = action["delivery"]
            if key != turn["delivery"] and events.interrupt_allowed(key):
                raise Denied("other pending wake-up")
            if acknowledgment(db, actor, key) != action["op"]:
                raise Denied("wrong channel or protected job")
        for key in marks:
            # Progress is non-destructive. It is valid for letters and watched
            # topics too, provided this particular delivery is still visible.
            acknowledgment(db, actor, key)

    validate_batch()
    if replies:
        from localmail import accept_reply
        accept_reply(db,turn,replies[0])
    ordinary = [a for a in actions if a["op"] not in FIELDS]
    host._commit_choice(turn, dict(output, actions=ordinary))
    # An ordinary action may retract an offer in this same transaction.
    validate_batch()
    for key in marks:
        db.executemany("INSERT OR IGNORE INTO inbox_parts(reader,delivery,piece) VALUES(?,?,?)",
                       ((actor, key, i) for i in parts[key]))
    for key in acks:
        events.ack(key)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_in'").fetchone():
            db.execute("UPDATE desk_in SET ack=? WHERE delivery=? AND actor=?", (turn["op"],key,actor))


def _recheck_plan(db, turn):
    # Changing authorization is not a new personal plan.
    change = db.execute(
        """SELECT origin,revision FROM host_change WHERE actor=? AND revision<=?
           AND origin!='grant changed' ORDER BY revision DESC LIMIT 1""",
        (turn["actor"], turn["revision"]),
    ).fetchone()
    return change if change and change["origin"].startswith(RECOVERY) else None


def failed_recheck(db, actor):
    """An invalid or late retry still needs an explicit replan after regrant."""
    plan = _recheck_plan(db, actor)
    if plan is None or plan["revision"] >= actor["revision"]:
        return None
    return db.execute(
        """SELECT t.* FROM host_turn t JOIN host_turn source ON source.op=?
           WHERE t.actor=? AND source.actor=t.actor AND t.revision>=? AND t.revision<?
             AND (t.phase='invalid' OR (t.phase='late' AND t.sent IS NOT NULL))
             AND t.delivery IS source.delivery AND t.cause=source.cause
           ORDER BY t.revision DESC LIMIT 1""",
        (plan["origin"][len(RECOVERY):], actor["actor"], plan["revision"], actor["revision"]),
    ).fetchone()


def recheck_source(db, turn, now=None):
    change = _recheck_plan(db, turn)
    if change is None:
        return None
    prior = db.execute(
        "SELECT op,delivery,cause,sent FROM host_turn WHERE op=? AND actor=? AND phase='invalid' AND reason=?",
        (change["origin"][len(RECOVERY):], turn["actor"], STALE),
    ).fetchone()
    if prior is not None and prior["cause"] in ("agenda", "rest"):
        if "op" in turn.keys():
            return prior if turn["cause"] == prior["cause"] else None
        if now is not None and turn["mode"] == "at" and turn["due"] <= now:
            return None
    if not prior or prior["delivery"] is None:
        return prior
    # A recheck for an interrupt belongs exclusively to the same live grant.
    # Never inherit it on a replacement message or on a previously scheduled clock.
    if "op" in turn.keys():
        return prior if turn["delivery"] == prior["delivery"] else None
    if now is not None and turn["mode"] == "at" and turn["due"] <= now:
        return None
    return prior if Events(db, turn["actor"]).interrupt_allowed(prior["delivery"]) else None


def recovering(db, turn, now=None):
    return recheck_source(db, turn, now) is not None


def offer_recheck(host, turn):
    """Preserve the failed receipt, cost, old personal area and due clock.
    Never invoke a model or reserve funds here. Only one recheck per failure chain.
    """
    if turn["cause"] not in ("first", "clock", "event", "agenda", "rest"):
        return
    if recovering(host.db, turn):
        return
    actor = host._actor(turn["actor"])
    if actor["revision"] == turn["revision"] and actor["granted"]:
        host._advance(actor, RECOVERY + turn["op"], actor["mode"], actor["due"])
