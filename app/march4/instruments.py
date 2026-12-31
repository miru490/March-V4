"""Bounded local tools available through the host's model protocol.

Only bounded comparisons of record fields run here. No user callbacks, files, or external
effects. The nested writes join the transaction that grants the next request.
"""

from . import comparison, expressions, rules
from .store import Conflict, Unavailable, canonical, digest, write


def validate(query):
    """Use the same data contract as the installed finite-rule interpreter."""
    if type(query) is not dict:
        raise ValueError("expected a tool request")
    if query.get("tool")=="predict":
        import tinygraph
        return tinygraph.validate_predict(query)
    if query.get("tool") == "consult_deepseek":
        import capsule
        if not capsule.query_ok(query):raise ValueError("invalid consultation")
        return
    if query.get("tool") == "compare":
        return comparison.validate(query)
    if query.get("tool") == "trial" and set(query) == {"tool", "spec", "payload"}:
        rules._spec(query["spec"])
    elif query.get("tool") == "run" and set(query) == {"tool", "name", "version", "payload"}:
        rules._label(query["name"])
        version = query["version"]
        if type(version) is not int or not 1 <= version < 2**63:
            raise ValueError("invalid rule version")
    else:
        raise ValueError("invalid tool request")
    rules._payload(query["payload"])


def _revision(db, actor):
    row = db.execute(
        "SELECT revision FROM host_actor WHERE actor=? AND granted=1 AND mode<>'pause'",
        (actor,),
    ).fetchone()
    return row[0] if row else None


def _entries(db, actor, after):
    """Only the current principal's finite rules. No job IDs, source, or prior hints."""
    if _revision(db, actor) is None:
        return
    tools = rules.Rules(db, actor)
    for (name,) in db.execute(
        "SELECT name FROM rule_program WHERE owner=? AND name>? ORDER BY name", (actor, after)
    ):
        program = tools._program(name)
        family = tools._program(program["root"])
        authorized = tools._authorized(program, ignore_pause=True)
        required = []
        extra = {}
        if authorized and program["version"] is not None:
            try:
                source = tools.source(name, program["version"])
                if "expr" in source:
                    # In an any group not every possible input is mandatory.
                    extra = {"inputs": expressions.inspect(source), "kind": "predicate"}
                else:
                    required = source["required"]
            except (TypeError, ValueError, Unavailable, RecursionError):
                authorized = False
        yield {
            "name": name,
            "version": program["version"],
            "active": bool(program["active"]),
            "authorized": authorized,
            **tools.policy(program["root"]),
            "family_paused": tools.held(program["root"]),
            "required": required,
            **extra,
        }


def catalog(db, actor):
    with write(db):
        return list(_entries(db, actor, ""))


def catalog_page(db, actor, after, input_bytes):
    # Keep the grammar reachable when many definitions use long input names.
    # Leave room for the surrounding capability description and the next cursor.
    with write(db):
        budget = min(8000, input_bytes // 2)
        page = {"programs": []}
        entries = page["programs"]
        for item in _entries(db, actor, after):
            cost = len(canonical(item).encode()) + 1
            if cost > budget and entries:
                page["next"] = {"lookup": "capabilities", "after_program": entries[-1]["name"]}
                break
            if cost > budget:
                # A legacy rule can itself exceed a page. Its address is still useful.
                item = {k: v for k, v in item.items() if k not in ("inputs", "required")}
                item["fields_omitted"] = True
            entries.append(item)
            budget -= cost
        return page


def private_definition(db, actor, query):
    tools = rules.Rules(db, actor)
    try:
        if not tools._authorized(tools._program(query["name"])):
            raise Unavailable()
        spec = tools.source(query["name"], query["version"])
        return {"name": query["name"], "version": query["version"], "spec": spec}
    except (TypeError, ValueError, RecursionError):
        raise Unavailable() from None


def definition_pin(db, actor, query):
    try:
        return digest(private_definition(db, actor, query))
    except Unavailable:
        return None


def pin(db, actor, query):
    """Capture a serializable, host-only binding when the model asks for a tool."""
    validate(query)
    denied = {"status": "DENIED"}
    with write(db):
        revision = _revision(db, actor)
        if revision is None:
            return denied
        bound = {"status": "READY", "revision": revision, "intent": digest([actor, query])}
        if query["tool"] == "compare":
            try:
                return dict(bound, sample=comparison.snapshot(db, actor, query)[0])
            except Unavailable:
                return denied
        if query["tool"] == "trial":
            return bound
        tools = rules.Rules(db, actor)
        try:
            program = tools._program(query["name"])
            if not program["active"] or not tools._authorized(program):
                return denied
        except Unavailable:
            return denied
        if query["version"] != program["version"]:
            return {"status": "STALE"}
        row = db.execute(
            "SELECT checksum FROM rule_artifact WHERE owner=? AND name=? AND version=?",
            (actor, query["name"], query["version"]),
        ).fetchone()
        return dict(bound, epoch=program["epoch"], checksum=row[0] if row else None)


def _status(db, actor, query, saved):
    current = pin(db, actor, query)
    if type(saved) is not dict or "DENIED" in (saved.get("status"), current["status"]):
        return "DENIED"
    if current["status"] != "READY" or current != saved:
        return "STALE"
    return "READY"


def valid(db, actor, query, pin):
    """Recheck an already returned observation before committing a dependent action."""
    with write(db):
        if _status(db, actor, query, pin) != "READY":
            return False
        if query["tool"] in ("trial", "compare"):
            return True
        try:
            rules.Rules(db, actor).source(query["name"], query["version"])
        except (TypeError, ValueError, Unavailable, RecursionError):
            return False
        return True


def execute(db, actor, query, pin, request_id):
    """One accepted run uses the family's real quota, with a host-assigned job key."""
    with write(db):
        if query["tool"] == "compare":
            if not pin or pin.get("status") != "READY" or _revision(db, actor) != pin["revision"]:
                return {"status": "DENIED"}
            try:
                return comparison.evaluate(db, actor, query, pin["sample"])
            except Unavailable:
                return {"status": "STALE"}
        status = _status(db, actor, query, pin)
        if status != "READY":
            return {"status": status, "missing": [], "emitted": []}
        tools = rules.Rules(db, actor)
        if query["tool"] == "trial":
            return tools.trial(query["spec"], query["payload"])
        job = digest(["interactive-rule", rules._label(request_id)])
        # The underlying queue fingerprints name and payload, not the activation.
        # An old key must not return a cached hint from a different activation.
        previous = db.execute(
            "SELECT epoch,version FROM rule_job WHERE owner=? AND id=?", (actor, job)
        ).fetchone()
        if previous and tuple(previous) != (pin["epoch"], query["version"]):
            raise Conflict("job belongs to another activation")
        if previous and not valid(db, actor, query, pin):
            return {"status": "FAILED", "missing": [], "emitted": []}
        result = tools.run(query["name"], query["payload"], request_id=job)
        return {key: result[key] for key in ("status", "missing", "emitted")}
