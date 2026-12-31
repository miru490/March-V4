"""Finite, actor-authorized reactions for march/2. No code or text evaluation.

Only a new watch job can reach the effect handler. A test call or a predicate
evaluation returns a value; neither is a request to run a sequence of effects.
"""
import json
from . import agenda, rules, provenance
from .store import Conflict, Denied, Unavailable, canonical, digest, write
from .events import Events
from .materials import Materials

FIELDS = {
    "commission": {"name", "quota", "source", "spec", "steps", "topic", "version"},
    "revoke": {"name"},
}
OPS = {
    "publish": {"topic", "version", "description", "audience"},
    "withdraw": {"topic", "version"},
    "emit": {"topic", "version"},
    "note": {"title", "from"},
    "plan": {"note", "delay"},
    "derive": {"prefix", "field", "from", "emit", "takeover", "steps"},
}
PUBLIC = frozenset(("publish", "emit", "withdraw"))


def describe():
    return {"help": {"lookup": "work"}, "read": {"lookup": "work", "name": "<program>"},
            "steps": "publish withdraw emit note plan derive"}


def help_text():
    return {
        "source": "own-source families cannot meter foreign records via watch or predicate. Effects stay on the commissioned subscription.",
        "read": {"lookup": "work", "name": "<program>"},
        "commission": "new name on an unbound subscription, spec as rule, 1..4 steps on MATCH. quota 1..128 shared. Each evaluation and each child costs one.",
        "steps": {k: sorted(v) for k, v in OPS.items()},
        "note": "from: text field of event. plan: note step index (0-based), delay seconds from local execution.",
        "derive": "child matches field == event[from]. takeover true: replace this watch on future events, up to two derivations per path. Second derivation must take over with nonempty terminal steps. false: empty steps. prefix up to 48 characters.",
        "public": "only from own topic, no private context or self target. emit sends {signal:spec.emit} on own existing topic.",
        "lifetime": "pause_rule does not revoke children. revoke on root is permanent. work.last reports committed effects.",
    }


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS work_contract(
        actor TEXT NOT NULL, name TEXT NOT NULL, source TEXT NOT NULL,
        topic TEXT NOT NULL, version INTEGER NOT NULL, steps TEXT NOT NULL,
        checksum TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(actor,name),
        FOREIGN KEY(actor,name) REFERENCES rule_program(owner,name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_receipt(
        seq INTEGER PRIMARY KEY, actor TEXT NOT NULL, name TEXT NOT NULL,
        request TEXT NOT NULL UNIQUE, status TEXT NOT NULL, effects TEXT NOT NULL,
        FOREIGN KEY(actor,name) REFERENCES work_contract(actor,name))""")
    db.execute("""CREATE INDEX IF NOT EXISTS work_latest ON work_receipt(actor,name,seq)""")
    # A later model re-grant is not fresh consent for old queued effects.
    db.execute("""CREATE TRIGGER IF NOT EXISTS work_lost_access
        AFTER UPDATE OF granted ON host_actor WHEN OLD.granted<>NEW.granted
        BEGIN
          UPDATE watch_task SET result='{"status":"DENIED","emitted":[],"missing":[]}'
          WHERE reader=NEW.actor AND result IS NULL AND EXISTS(
             SELECT 1 FROM work_contract WHERE actor=NEW.actor AND name=watch_task.program);
        END""")


def _require(ok):
    if not ok:
        raise ValueError("invalid work contract")


def _version(x):
    _require(type(x) is int and 1 <= x < 2**63)


def _steps(items, *, depth=0):
    _require(type(items) is list and (0 if depth else 1) <= len(items) <= 4)
    derived = False
    for i, action in enumerate(items):
        _require(type(action) is dict)
        op = action.get("op")
        _require(type(op) is str and op in OPS and set(action) == OPS[op] | {"op"})
        if op in PUBLIC:
            _require(type(action["topic"]) is str and bool(action["topic"].strip()))
            _version(action["version"])
            if op == "publish":
                rules._label(action["description"])
                audience = action["audience"]
                _require(type(audience) is list and 1 <= len(audience) <= 16)
                for peer in audience:
                    rules._label(peer)
                _require(len(set(audience)) == len(audience))
        elif op == "note":
            rules._label(action["title"])
            rules._label(action["from"])
        elif op == "plan":
            note = action["note"]
            _require(type(note) is int and 0 <= note < i and items[note]["op"] == "note")
            _require(type(action["delay"]) is int and 1 <= action["delay"] <= agenda.MAX_TIME)
        elif op == "derive":
            _require(depth < 2 and not derived)
            derived = True
            for key in ("prefix", "from", "field", "emit"):
                rules._label(action[key])
            _require(len(action["prefix"]) <= 48 and type(action["takeover"]) is bool)
            _steps(action["steps"], depth=depth+1)
            if depth:
                _require(action["takeover"] and action["steps"])
            _require(action["takeover"] or not action["steps"])


def validate(a):
    _require(set(a) == FIELDS[a["op"]] | {"op"})
    rules._label(a["name"])
    if a["op"] == "revoke":
        return
    for key in ("source","topic"):
        _require(type(a[key]) is str and bool(a[key].strip()))
    _version(a["version"])
    rules._spec(a["spec"])
    _require(type(a["quota"]) is int and 1 <= a["quota"] <= 128)
    _steps(a["steps"])
    _require(len(canonical(a["steps"]).encode()) <= 4096)


def _all(items):
    for item in items:
        yield item
        if item["op"] == "derive":
            yield from _all(item["steps"])


def public(action):
    return action["op"] == "commission" and any(x["op"] in PUBLIC for x in _all(action["steps"]))


def contract(db, actor, name):
    return db.execute("SELECT * FROM work_contract WHERE actor=? AND name=?", (actor,name)).fetchone()


def _signature(actor, name, source, topic, version, steps, spec):
    return digest([actor,name,source,topic,version,steps,spec])


def _store(db, actor, name, route, steps):
    source, topic, version = route["source"], route["topic"], route["version"]
    spec = rules.Rules(db,actor).source(name,1)
    sig = _signature(actor,name,source,topic,version,steps,spec)
    db.execute("""INSERT INTO work_contract(actor,name,source,topic,version,steps,checksum)
                  VALUES(?,?,?,?,?,?,?)""", (actor,name,source,topic,version,canonical(steps),sig))


def _validated(db, actor, row):
    steps = json.loads(row["steps"])
    spec = rules.Rules(db,actor).source(row["name"],1)
    if row["checksum"] != _signature(actor,row["name"],row["source"],row["topic"],
                                     row["version"],steps,spec):
        raise Unavailable("work definition changed")
    return steps


def _bound(db, row):
    return db.execute("""SELECT 1 FROM watch_route WHERE reader=? AND owner=? AND topic=?
            AND version=? AND program=?""", (row["actor"],row["source"],row["topic"],
                                               row["version"],row["name"])).fetchone() is not None


def _allowed_output(db, actor, route, step):
    if route["source"] != actor or route["topic"] == step["topic"]:
        raise Denied("no forwarding or self loop")
    if step["op"] == "publish":
        for peer in step["audience"]:
            if peer == actor or not db.execute("SELECT 1 FROM host_actor WHERE actor=?", (peer,)).fetchone():
                raise Denied("invalid public recipient")


def apply(db, actor, a):
    """Only called for authenticated native decisions, inside their savepoint."""
    from .watch import Watches
    validate(a)
    tools = rules.Rules(db,actor)
    name = a["name"]
    if a["op"] == "revoke":
        if not contract(db,actor,name) or tools._program(name)["parent"] is not None:
            raise Denied("expected an owned commission root")
        db.execute("UPDATE work_contract SET revoked=1 WHERE actor=? AND name=?", (actor,name))
        tools.revoke(name)
        # Previously held work must be able to settle as denied without any time sample.
        db.execute("""DELETE FROM hr_hold WHERE delivery IN
            (SELECT w.delivery FROM watch_task w JOIN rule_program p
                        ON w.reader=p.owner AND w.program=p.name
             WHERE w.reader=? AND p.root=?)""",(actor,name))
        # Do not silently restore a revoked route on resume. Retain queued
        # jobs for an explicit denied outcome at their dispatch boundary.
        return
    if db.execute("SELECT 1 FROM watch_route WHERE reader=? AND owner=? AND topic=?",
                  (actor,a["source"],a["topic"])).fetchone():
        raise Conflict("release existing watch first")
    for step in _all(a["steps"]):
        if step["op"] in PUBLIC:
            _allowed_output(db,actor,a,step)
    delegate=any(s["op"]=="derive" for s in a["steps"])
    version=tools.register(name,a["spec"],quota=a["quota"],can_delegate=delegate)
    if version!=1:
        raise Conflict("fresh name required")
    tools.activate(name,1)
    _store(db,actor,name,a,a["steps"])
    if actor != a["source"]:
        _private(db,actor,"rule",name)
    Watches(db,actor).bind(a["source"],a["topic"],a["version"],name)


def read(db, actor, name):
    row=contract(db,actor,name)
    if not row:
        raise Unavailable("no such work")
    tools=rules.Rules(db,actor)
    p=tools._program(name)
    root=tools._program(p["root"])
    enabled=tools._authorized(p)
    last=db.execute("""SELECT status,effects FROM work_receipt WHERE actor=? AND name=?
                       ORDER BY seq DESC LIMIT 1""",(actor,name)).fetchone()
    watching = _bound(db,row) if row["steps"] != "[]" else bool(db.execute(
        "SELECT 1 FROM watch_route WHERE reader=? AND program=?", (actor,name)).fetchone())
    return dict(name=name,root=p["root"],parent=p["parent"],version=p["version"],
                enabled=bool(enabled and p["active"] and root["quota"]>root["used"]),watching=watching,
                active=bool(p["active"]), authorized=tools._authorized(p,ignore_pause=True),
                family_paused=tools.held(p["root"]), revoked=bool(contract(db,actor,p["root"])["revoked"]),
                source=row["source"],topic=row["topic"],topic_version=row["version"],
                steps=_validated(db,actor,row) if enabled else [],
                **tools.policy(p["root"]),
                time_holds=[dict(q) for q in db.execute("""SELECT h.delivery,h.reason FROM hr_hold h
                            JOIN watch_task w ON h.delivery=w.delivery
                            WHERE w.reader=? AND w.program=? ORDER BY w.rowid LIMIT 16""",(actor,name))],
                last=dict(status=last["status"],effects=json.loads(last["effects"])) if last else None)


def _private(db,actor,kind,key):
    db.execute("INSERT OR IGNORE INTO private_origin VALUES(?,?,?)",(actor,kind,key))


def _derive(db, actor, row, step, data, token):
    tools=rules.Rules(db,actor)
    name=step["prefix"]+"-"+token[:24]
    # Only a scalar enters a typed equality rule. No input can supply
    # actions, permissions, parent identity, audience, code or quota.
    spec={"field":step["field"],"equals":data[step["from"]],"emit":step["emit"]}
    delegate = any(s["op"] == "derive" for s in step["steps"])
    version=tools.register(name,spec,parent=row["name"],can_delegate=delegate)
    tools.activate(name,version)
    _store(db,actor,name,row,step["steps"])
    if row["source"]!=actor or provenance.marked(db,actor,"rule",row["name"]):
        _private(db,actor,"rule",name)
    if step["takeover"]:
        # A single CAS. Existing queued rows stay pinned to their old name;
        # only future inserts will obtain this child. Keep subscription and permit.
        changed=db.execute("""UPDATE watch_route SET program=? WHERE reader=? AND owner=?
                       AND topic=? AND version=? AND program=?""",
                    (name,actor,row["source"],row["topic"],row["version"],row["name"]))
        if changed.rowcount!=1:
            raise Conflict("producer no longer bound")
    return dict(name=name,version=version,takeover=step["takeover"])


def _public_effect(db, actor, row, step, label, token, now):
    _allowed_output(db,actor,row,step)
    if provenance.marked(db,actor,"rule",row["name"]):
        raise Denied("private rule")
    area=Events(db,actor)
    topic,v=step["topic"],step["version"]
    if step["op"]=="publish":
        area.publish(topic,v,step["description"],audience=step["audience"])
    else:
        if not db.execute("""SELECT 1 FROM evt_topics WHERE owner=? AND topic=?
                   AND version=? AND description IS NOT NULL""",(actor,topic,v)).fetchone():
            raise Unavailable("offer changed")
        if step["op"]=="withdraw":
            area.retract(topic)
        else:
            if db.execute("SELECT 1 FROM evt_edges WHERE reader=? AND owner=? AND topic=?",
                           (actor,actor,topic)).fetchone():
                raise Denied("public output cannot feed own watch")
            area.emit(topic,v,"work-"+token,{"signal":label},received_at=now)
    return dict(topic=topic,version=v)


def _commit(db,actor,row,steps,source,job,now,*,enqueue_time=None):
    data=json.loads(source["payload"])
    results=[]
    for i,step in enumerate(steps):
        op=step["op"]
        token=digest([job,i])
        if op=="derive":
            result=_derive(db,actor,row,step,data,token)
        elif op=="note":
            body=data[step["from"]]
            if type(body) is not str:
                raise ValueError("not a text field")
            key=f"{len(actor)}:{actor}:work-{token}"
            Materials(db,actor).create(key,step["title"],body,source="work")
            _private(db,actor,"note",key)
            result=dict(key=key)
        elif op=="plan":
            if type(now) is not int:
                raise Denied("trusted clock required")
            key="work-"+token
            ref=results[step["note"]]["key"]
            at=now+step["delay"]
            if agenda.add_plan(db,actor,key,ref,at,now).rowcount != 1:
                raise Conflict("agenda key collision")
            result=dict(key=key,at=at)
        else:
            label=rules.Rules(db,actor).source(row["name"],1)["emit"]
            # An explicit local tick still controls the simulation. Otherwise
            # sample a host clock only for delivery. Plans still need a tick.
            stamp = now
            if op == "emit" and stamp is None and enqueue_time is not None:
                stamp = enqueue_time()
            result=_public_effect(db,actor,row,step,label,token,stamp)
        results.append(dict(op=op,**result))
    return results


def finish(db, actor, task, outcome, now, *, enqueue_time=None):
    """Execute once after watch evaluation, before the dispatch transaction ends."""
    row=contract(db,actor,task["program"])
    if not row:
        return
    job=digest(["watch",task["delivery"]])
    if db.execute("SELECT 1 FROM work_receipt WHERE request=?", (job,)).fetchone():
        return
    status=outcome["status"]
    effects=[]
    if status=="MATCH" and row["steps"] != "[]":
        try:
            with write(db):
                tools=rules.Rules(db,actor)
                current=tools._program(row["name"])
                source=db.execute("""SELECT payload FROM evt_pending WHERE reader=? AND id=?
                     AND owner=? AND topic=? AND version=?""",
                     (actor,task["delivery"],row["source"],row["topic"],row["version"])).fetchone()
                if (not source or not _bound(db,row) or not tools._authorized(current)
                        or not current["active"] or current["epoch"]!=task["epoch"]
                        or task["version"]!=1):
                    raise Denied("stale basis")
                steps=_validated(db,actor,row)
                effects=_commit(db,actor,row,steps,source,job,now,enqueue_time=enqueue_time)
            status="APPLIED"
        except (Conflict, Denied, Unavailable, ValueError, KeyError, TypeError, OverflowError):
            status="REJECTED"
            effects=[]
    db.execute("""INSERT INTO work_receipt(actor,name,request,status,effects)
                  VALUES(?,?,?,?,?)""",(actor,row["name"],job,status,canonical(effects)))
