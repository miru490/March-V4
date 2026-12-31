"""One-shot, private wait conditions for agenda items, evaluated inside the host.

No model, user code or tool execution in the predicate path. Every issued
notification has an immutable list of witnesses, separate from later arrivals.
"""
import json

from . import observations, predicate_jobs, segments
from .rules import Rules, _label
from .store import Conflict, Denied, Unavailable, canonical, digest


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS condition_plan(
        actor TEXT NOT NULL, key TEXT NOT NULL, spec TEXT NOT NULL, floor INTEGER NOT NULL,
        PRIMARY KEY(actor,key), FOREIGN KEY(actor,key) REFERENCES agenda_item(actor,key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS condition_hit(
        op TEXT NOT NULL REFERENCES host_turn(op), key TEXT NOT NULL, version INTEGER NOT NULL,
        proof TEXT NOT NULL, PRIMARY KEY(op,key))""")
    predicate_jobs.install(db)


def describe(*, include_remaining=True, include_batch=True):
    info = {
        "plan": "optional when, or set_condition(key,version,when,at). null when clears. reschedule clears when",
        "when": "one all or any list, 1..8 atoms. Trigger once on satisfaction or fallback at, time wins ties",
        "atoms": ["material:key,min_version", "tool:name,version", "topic:source,topic,version",
                  "match:source,topic,version,program",
                  "predicate:source,topic,version,program,rule_version"],
        "signals": "topic/monitor match only on newer visible deliveries. tool means available, not run",
        "read": "agenda scope ready for this notification, then agenda key to inspect when and matched",
    }
    if include_remaining:
        info["atoms"].append("remaining:name,version,at_most")
        info["remaining"] = (
            "Bounded active family only. Ordinary has no lifetime balance. Shared local units <= at_most. "
            "On setup or rearm choose an integer from 0 to current remaining minus 1. "
            "All versions of a rule name use the SAME remaining units. Installing a new "
            "version or reactivating an older one never restores units. At 0 no remaining "
            "condition can be armed. At 1 only at_most=0 is legal. An invalid threshold "
            "rejects the entire decision. Notifications are one-shot and do not reserve units."
        )
    if include_batch:
        info["atoms"].append("batch:source,topic,version,count")
        info["batch"] = (
            "One notification for count (integer 2..8) new, still pending, non-interrupting "
            "deliveries on a subscribed topic since setup or rearm. Earlier backlog does not "
            "count. Matched deliveries are IDs, not read receipts. No timer unless at is set."
        )
    return info


def validate(spec):
    if type(spec) is not dict or set(spec) not in ({"all"}, {"any"}):
        raise ValueError("one condition group expected")
    atoms = next(iter(spec.values()))
    if type(atoms) is not list or not 1 <= len(atoms) <= 8:
        raise ValueError("condition size")
    # Preserve the original non-address budget. Publication addresses may use
    # the remaining action budget, with no truncation or normalization.
    sized=canonical(spec).encode()
    if len(sized)>16384:
        raise ValueError("condition exceeds the full action budget")
    if len(sized)>3072:
        core=0
        for a in atoms:
            if type(a)is dict and a.get("kind")in ("topic","match","batch","predicate"):
                for key in ("source","topic"):
                    v=a.get(key)
                    if type(v)is str:
                        core+=max(0,len(canonical(v).encode())-len(canonical(v[:128]).encode()))
        if len(sized)-core>3072:
            raise ValueError("condition size excluding extended addresses")
    if len({canonical(x) for x in atoms}) != len(atoms):
        raise ValueError("duplicate condition")
    for a in atoms:
        if type(a) is not dict or type(a.get("kind")) is not str:
            raise ValueError("condition type")
        kind = a["kind"]
        expected = {"material": {"key", "min_version"}, "tool": {"name", "version"},
                    "remaining": {"name", "version", "at_most"},
                    "topic": {"source", "topic", "version"},
                    "batch": {"source", "topic", "version", "count"},
                    "match": {"source", "topic", "version", "program"},
                    "predicate": {"source", "topic", "version", "program", "rule_version"}}
        if kind not in expected or set(a) != expected[kind] | {"kind"}:
            raise ValueError("condition fields")
        version = a["min_version"] if kind == "material" else a["version"]
        if type(version) is not int or not 1 <= version < 2**63:
            raise ValueError("condition version")
        if kind == "material":
            segments._check_key(a["key"])
        elif kind in ("tool", "remaining"):
            _label(a["name"])
            if kind == "remaining" and (type(a["at_most"]) is not int or not 0 <= a["at_most"] < 2**63):
                raise ValueError("remaining threshold")
        else:
            for address in (a["source"],a["topic"]):
                if type(address) is not str or not address.strip():
                    raise ValueError("nonempty exact subscription address required")
            if kind == "batch" and (type(a["count"]) is not int or not 2 <= a["count"] <= 8):
                raise ValueError("batch count")
            if kind in ("match", "predicate"):
                _label(a["program"])
            if kind == "predicate" and (type(a["rule_version"]) is not int or not 1 <= a["rule_version"] < 2**63):
                raise ValueError("predicate version")


def set_when(db, actor, key, spec):
    db.execute("DELETE FROM condition_plan WHERE actor=? AND key=?", (actor, key))
    if spec is None:
        return
    validate(spec)
    # inbox_order is monotone across deletion and queue sequence reuse.
    floor = db.execute("SELECT coalesce(max(pos),0) FROM inbox_order WHERE reader=?", (actor,)).fetchone()[0]
    db.execute("INSERT INTO condition_plan VALUES(?,?,?,?)", (actor, key, canonical(spec), floor))
    predicate_jobs.attach(db, actor, key, next(iter(spec.values())))


def _used_in_turn(db, actor, op, root):
    # Finishing a successful tool run is valid even if that run used the last unit.
    count = 0
    for query, status in db.execute("""SELECT r.query,c.observed FROM model_request r
            JOIN session_call c USING(request_id) WHERE r.turn=? AND r.query IS NOT NULL""", (op,)):
        if status in ("MATCH", "NO_MATCH", "INPUT_MISSING", "INCONCLUSIVE"):
            q = json.loads(query)
            if q.get("tool") == "run" and Rules(db, actor)._program(q["name"])["root"] == root:
                count += 1
    return count


def _tool(db, actor, atom, op, saved):
    rules = Rules(db, actor)
    program = rules._program(atom["name"])
    if (not program["active"] or program["version"] != atom["version"]
            or not rules._authorized(program)):
        return None
    family = rules._program(program["root"])
    remaining = rules.policy(program["root"])["remaining"]
    initial = saved["initial"] if saved is not None else remaining
    if remaining is not None and remaining <= 0 and (not op or _used_in_turn(db, actor, op, program["root"]) < initial):
        return None
    return dict(epoch=program["epoch"], initial=initial,
                checksum=digest(rules.source(atom["name"], atom["version"])))


def _remaining(db, actor, atom, saved):
    """A low balance is a valid observation even when the rule can no longer run."""
    rules = Rules(db, actor)
    program = rules._program(atom["name"])
    if (not program["active"] or program["version"] != atom["version"]
            or not rules._authorized(program)):
        return None
    family = rules._program(program["root"])
    left = rules.policy(program["root"])["remaining"]
    if left is None:
        return None
    # Later spending in the same family preserves the original low-water fact.
    # Report the dispatch count. Never accept an increase or a substituted grant.
    observed = left if saved is None else saved["remaining"]
    if not 0 <= left <= observed <= atom["at_most"]:
        return None
    return dict(epoch=program["epoch"], root=program["root"], quota=family["quota"],
                remaining=observed, checksum=digest(rules.source(atom["name"], atom["version"])))


def _batch(db, actor, atom, floor, saved, defer):
    # Only inspect metadata until there are enough candidates. A later arrival
    # cannot substitute for one of the exact witnesses recorded at dispatch.
    # Event notices can be retired on this turn or a later successful choice.
    # Exclude those earlier interruptions so they cannot cause a second wake.
    sql = """SELECT p.id,x.pos,p.event_id,s.fingerprint
             FROM inbox_order x JOIN evt_pending p ON p.id=x.delivery AND p.reader=x.reader
             JOIN evt_seen s ON s.owner=p.owner AND s.event_id=p.event_id
             WHERE x.reader=? AND x.pos>? AND p.owner=? AND p.topic=? AND p.version=?
               AND coalesce(p.may_interrupt,0)=0 AND s.letter_id IS NULL
               AND p.id NOT IN (SELECT delivery FROM host_turn WHERE actor=? AND sent IS NOT NULL
                                 AND phase IN ('applied','invalid') AND cause='event' AND delivery IS NOT NULL)"""
    args = [actor, floor, atom["source"], atom["topic"], atom["version"], actor]
    if saved is not None:
        keys = saved.get("deliveries")
        if type(keys) is not list or len(keys) != atom["count"]:
            return None
        sql += " AND p.id IN (" + ",".join("?" for _ in keys) + ")"
        args.extend(keys)
    rows = db.execute(sql + " ORDER BY x.pos LIMIT ?", (*args, atom["count"])).fetchall()
    if len(rows) != atom["count"] or len({r["event_id"] for r in rows}) != len(rows):
        return None
    fact = dict(deliveries=[r["id"] for r in rows], binding=digest([actor, floor, atom, [tuple(r) for r in rows]]))
    if not defer and not _originals(db, actor, fact):
        return None
    return fact


def _originals(db, actor, fact):
    # Bound the number of originals, not their size. Batch wakeups are also
    # usable for large deliveries that the reader will later open in parts.
    from .inbox import address
    for key in fact["deliveries"]:
        if not address(key):
            return False
        row = db.execute("""SELECT p.topic,p.version,p.payload,s.fingerprint FROM evt_pending p
                 JOIN evt_seen s ON s.owner=p.owner AND s.event_id=p.event_id
                 WHERE p.reader=? AND p.id=?""", (actor,key)).fetchone()
        if row is None:
            return False
        try:
            payload = json.loads(row["payload"])
            if (canonical(payload) != row["payload"]
                    or digest([row["topic"], row["version"], payload]) != row["fingerprint"]):
                return False
        except (TypeError, ValueError, RecursionError):
            return False
    return True


def _signal(db, actor, atom, floor, delivery, exact):
    # A regular message interrupt owns its own wake. Bundling only its own
    # conditions avoids a second wake and never consumes an unrelated permit.
    sql = """SELECT p.id FROM inbox_order x JOIN evt_pending p
             ON p.id=x.delivery AND p.reader=x.reader
             WHERE x.reader=? AND x.pos>? AND p.owner=? AND p.topic=? AND p.version=?
               AND (coalesce(p.may_interrupt,0)=0 OR ? IS NOT NULL)"""
    args = [actor, floor, atom["source"], atom["topic"], atom["version"], delivery]
    if exact is not None:
        sql += " AND p.id=?"
        args.append(exact)
    for (key,) in db.execute(sql + " ORDER BY (p.id=?) DESC,x.pos", (*args, delivery)):
        if atom["kind"] == "topic":
            return dict(delivery=key)
        if atom["kind"] == "predicate":
            fact = predicate_jobs.matched(db, actor, key, atom)
            if fact:
                return fact
            continue
        job = db.execute("""SELECT result,version,epoch FROM watch_task
                            WHERE delivery=? AND reader=? AND program=? AND result IS NOT NULL""",
                         (key, actor, atom["program"])).fetchone()
        if (job and json.loads(job["result"]).get("status") == "MATCH"
                and observations.current(db, actor, key)):
            return dict(delivery=key, epoch=job["epoch"], rule_version=job["version"])
    return None


def _fact(db, actor, atom, floor, delivery, *, op=None, saved=None, defer=False):
    try:
        kind = atom["kind"]
        if kind == "material":
            ref = segments.pin(db, actor, {"lookup": "segment", "key": atom["key"]})
            if ref and ref["version"] >= atom["min_version"] and (defer or segments.valid(db, actor, ref)):
                return ref
            return None
        if kind == "tool":
            return _tool(db, actor, atom, op, saved)
        if kind == "remaining":
            return _remaining(db, actor, atom, saved)
        if kind == "batch":
            return _batch(db, actor, atom, floor, saved, defer)
        return _signal(db, actor, atom, floor, delivery, saved["delivery"] if saved else None)
    except (Unavailable, Denied, ValueError, TypeError, RecursionError):
        return None


def _match(db, actor, spec, floor, delivery, verified):
    mode, atoms = next(iter(spec.items()))
    proof = []
    for index, atom in enumerate(atoms):
        fact = _fact(db, actor, atom, floor, delivery, defer=(mode == "all"))
        if fact is None:
            if mode == "all":
                return None
            continue
        if delivery is not None and mode == "any" and fact.get("delivery") != delivery:
            continue
        proof.append(dict(index=index, fact=fact))
        if mode == "any":
            break
    if delivery is not None and not any(x["fact"].get("delivery") == delivery for x in proof):
        return None
    # A missing tool or message should not force a full material digest on
    # every idle tick. Verify candidates only once the whole group could match.
    if mode == "all":
        for witness in proof:
            kind = atoms[witness["index"]]["kind"]
            if kind in ("material", "batch"):
                pin = witness["fact"]
                key = (kind, canonical(pin))
                if key not in verified:
                    verified[key] = (_originals(db, actor, pin) if kind == "batch"
                                     else segments.valid(db, actor, pin))
                if not verified[key]:
                    return None
    return proof or None


def scan(db, actor, now, delivery=None, *, first=False):
    hits, verified = [], {}
    rows = db.execute("""SELECT c.key,c.spec,c.floor,i.version FROM condition_plan c
        JOIN agenda_item i ON i.actor=c.actor AND i.key=c.key
        WHERE c.actor=? AND i.state='open' AND i.notified=0 AND (i.at IS NULL OR i.at>?)
        ORDER BY c.key""", (actor, now))
    for row in rows:
        proof = _match(db, actor, json.loads(row["spec"]), row["floor"], delivery, verified)
        if proof:
            hits.append((row["key"], row["version"], canonical(proof)))
            if first:
                break
    return hits


def bind(db, op, hits):
    db.executemany("INSERT INTO condition_hit VALUES(?,?,?,?)",
                   ((op, key, version, proof) for key, version, proof in hits))


def current(db, turn):
    """Do not substitute another winner, grant generation or newer delivery."""
    rows = db.execute("""SELECT h.proof,c.floor,c.spec,i.version,i.state,i.notified,h.version AS bound
        FROM condition_hit h LEFT JOIN condition_plan c ON c.actor=? AND c.key=h.key
        LEFT JOIN agenda_item i ON i.actor=c.actor AND i.key=c.key WHERE h.op=?""",
        (turn["actor"], turn["op"]))
    for row in rows:
        if row["state"] != "open" or row["notified"] or row["version"] != row["bound"]:
            return False
        atoms = next(iter(json.loads(row["spec"]).values()))
        for witness in json.loads(row["proof"]):
            expected = witness["fact"]
            check = _fact(db, turn["actor"], atoms[witness["index"]], row["floor"], turn["delivery"],
                          op=turn["op"], saved=expected)
            if check != expected:
                return False
    return True


def consume(db, turn):
    for key, version in db.execute("SELECT key,version FROM condition_hit WHERE op=?", (turn["op"],)):
        change = db.execute("""UPDATE agenda_item SET notified=1 WHERE actor=? AND key=?
                              AND version=? AND state='open' AND notified=0""",
                            (turn["actor"], key, version))
        if change.rowcount != 1:
            raise Conflict("stale condition")


def detail(db, turn, key):
    row = db.execute("""SELECT c.spec,h.proof FROM condition_plan c
             LEFT JOIN condition_hit h ON h.op=? AND h.key=c.key WHERE c.actor=? AND c.key=?""",
             (turn["op"], turn["actor"], key)).fetchone()
    if not row:
        return {}
    result = {"when": json.loads(row["spec"])}
    if row["proof"]:
        # Do not expose host-side grant epochs, hashes or other internal references.
        fields = ("delivery", "deliveries", "version", "remaining")
        result["matched"] = [dict(index=x["index"], **{k: x["fact"][k] for k in fields if k in x["fact"]})
                             for x in json.loads(row["proof"])]
    return result
