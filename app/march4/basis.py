"""Optional actor-local comparison against real observations.

Only reference metadata is retained. A change hint grants no authority and
does not select a response, restore payloads, or create an opportunity.
"""
import json

from .store import canonical, digest

CAPACITY = 32
FLAGS = ("material_updated", "material_access_changed", "material_unavailable",
         "topic_replaced", "topic_unavailable")


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS basis_state(
        actor TEXT PRIMARY KEY NOT NULL REFERENCES host_actor(actor),
        refs TEXT NOT NULL, issued TEXT, token TEXT
    )""")


def _load(db, actor):
    return db.execute("SELECT * FROM basis_state WHERE actor=?", (actor,)).fetchone()


def _material(db, actor, key):
    row = db.execute("""SELECT a.generation, a.version, a.digest
          FROM hr_versions a WHERE a.actor=? AND a.key=? ORDER BY a.version DESC LIMIT 1""",
                     (actor, key)).fetchone()
    return list(row) if row else None


def _topic(db, actor, owner, topic):
    row = db.execute("""SELECT e.version, e.merge_mode IS NOT NULL
          FROM evt_edges e JOIN evt_topics t USING(owner, topic, version)
          WHERE e.reader=? AND e.owner=? AND e.topic=? AND t.description IS NOT NULL""",
                     (actor, owner, topic)).fetchone()
    return list(row) if row else None


def _status(db, actor, ref):
    name, saved = ref
    if name[0] == "m":
        current = _material(db, actor, name[1])
        if current is None:
            return "material_unavailable", None
        if current[0] != saved[0]:
            return "material_access_changed", current
        if current[1:] != saved[1:]:
            return "material_updated", current
    else:
        current = _topic(db, actor, name[1], name[2])
        if current is None:
            return "topic_unavailable", None
        if current[0] != saved[0]:
            return "topic_replaced", current
        if not current[1]:
            return "topic_unavailable", None
    return None, None


def _changes(db, actor, refs):
    result = []
    for name, saved in refs:
        flag, state = _status(db, actor, (name, saved))
        if flag:
            result.append([name, flag, state])
    return result


def offer(db, actor):
    """No identifiers, private titles, counts, old values or hidden replacements."""
    row = _load(db, actor)
    if not row:
        return None
    flags = dict.fromkeys(FLAGS, False)
    changes = _changes(db, actor, json.loads(row["refs"]))
    for _, flag, _ in changes:
        flags[flag] = True
    return flags, canonical([digest(change) for change in changes])


def issued(db, actor, turn, token):
    # Called in the same durable transaction as the actual payload.
    db.execute("UPDATE basis_state SET issued=?,token=? WHERE actor=?", (turn, token, actor))


def commit(db, turn, actions):
    """Record successful effects only. A failed/late receipt cannot consume hints."""
    actor, op = turn["actor"], turn["op"]
    old = _load(db, actor)
    refs = {}
    if old:
        saved = json.loads(old["refs"])
        refs = {tuple(name): stamp for name, stamp in saved}
        if old["issued"] == op:
            changes = _changes(db, actor, saved)
            # Compare each notice independently. A concurrent amendment to one
            # input must not repeat or erase a different input's change.
            offered = set(json.loads(old["token"]))
            for change in changes:
                if digest(change) in offered:
                    refs.pop(tuple(change[0]), None)

    def touch(name, stamp):
        refs.pop(name, None)
        if stamp is not None:
            refs[name] = stamp

    for row in db.execute("""SELECT c.pin,r.query FROM session_call c
            JOIN model_request r USING(request_id)
            WHERE r.turn=? AND c.observed='OK' AND c.pin IS NOT NULL
            ORDER BY r.step""", (op,)):
        if json.loads(row["query"]).get("lookup") != "segment":
            continue
        pin = json.loads(row["pin"])
        # A fixed historical read cannot overwrite a newer anchor. A catalog
        # page, truncated result or failed query cannot create an anchor.
        now = _material(db, actor, pin["key"])
        if pin["actor"] == actor and now == [pin["generation"], pin["version"], pin["digest"]]:
            touch(("m", pin["key"]), now)
    for action in actions:
        if action["op"] in ("subscribe", "unsubscribe", "stop_receiving"):
            name = ("t", action["source"], action["topic"])
            current = _topic(db, actor, *name[1:])
            touch(name, current if current and current[1] else None)
    if refs:
        db.execute("""INSERT INTO basis_state(actor,refs) VALUES(?,?)
                   ON CONFLICT(actor) DO UPDATE SET refs=excluded.refs,
                   issued=NULL,token=NULL""", (actor, canonical(list(refs.items())[-CAPACITY:])))
    elif old:
        db.execute("DELETE FROM basis_state WHERE actor=?", (actor,))
