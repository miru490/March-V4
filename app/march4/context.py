"""Explicit actor views for march/2. Never replay another principal's transcript."""

from dataclasses import asdict
from release import GPT_MODEL
import json

from . import agenda, comparison, conditions, directory, expressions, inbox, instruments, observations, segments, work
from .choices import ACTION_FIELDS
from . import query_help, controls
from .store import Denied, Unavailable
from .wire import CONTEXT, PROTOCOL, QUERIES


def _history(db, actor, limit):
    # Completed, actor-local working facts only. No foreign model input, raw
    # replies, fee evidence, article text or tokens that could resume a call.
    rows = db.execute(
        """SELECT t.cause,t.sent,t.phase,t.cost,c.mode AS choice,c.due,
           (SELECT count(*) FROM model_request r WHERE r.turn=t.op) AS requests,
           s.tools,s.actions FROM host_turn t JOIN session_turn s ON s.turn=t.op
           LEFT JOIN host_change c ON c.actor=t.actor AND c.origin=t.op
           WHERE t.actor=? AND t.phase!='unknown' ORDER BY t.rowid DESC LIMIT ?""",
        (actor, limit),
    )
    import authority
    history=[]
    for row in rows:
        actions=[]
        for x in json.loads(row['actions'] or '[]'):
            if x.get('op')=='note' and not authority.objvalid(db,actor,x['key']):
                x={'op':'restricted'}
            actions.append(x)
        history.append(dict(row,actions=actions))
    return history


def select(host, turn, query, limits, step):
    """Only invoked at a fresh, authorized dispatch, under the same snapshot."""
    db, actor = host.db, turn["actor"]
    if not host._current(turn):
        raise Denied("expired opportunity")
    row = host._actor(actor)
    name = query["lookup"]
    clean = inbox.recovering(db, turn)
    if clean and name not in inbox.CLEAN_READS:
        raise Unavailable("fresh inbox context")
    import personal,authority,dialogue
    if name in personal.NAMES:return personal.read(host,turn,query)
    if name in ('work','sharing'):raise Unavailable('not offered')
    if name=='repair' and not authority.space_valid(db,actor):return personal.information(db,actor)
    if name in controls.QUERIES:
        return controls.read(host,turn,query)
    if name == "work":
        if "name" not in query:
            return work.help_text()
        return work.read(db, actor, query["name"])
    if name == "rule_source":
        return instruments.private_definition(db, actor, query)
    if name == "agenda":
        import tempo
        return tempo.plan_page(db,turn,query,limits.input_bytes)
    if inbox.selector(query):
        return inbox.read(db, actor, query, limits.input_bytes, sent=turn["sent"])
    if name == "context":
        return {key: select(host, turn, {"lookup": key}, limits, step) for key in query["include"]}
    if name == "self":
        return {
            "system": "三月",
            "actor": actor,
            "model_label": getattr(host,"active_model",GPT_MODEL) if not authority.synthetic(db) else "本地合成传输",
            "entry": row["entry"],
            "protocol": PROTOCOL,
            "offline": authority.synthetic(db),
            "structure": {
                "heartbeat": ["now", "my_space"],
                "projection": "selected" if row["projection"] is not None else "full",
                "history_scope": "actor",
                "originals": ["catalog", "segment"],
                "execution": "finite_rules",
                "accounting": "per_request",
            },
        }
    if name == "capabilities":
        if "query" in query:
            target = query["query"]
            if actor!='A' and target=='prior_exchange':raise Unavailable()
            if target in dialogue.NAMES and not dialogue.available(db,actor):raise Unavailable()
            if clean and target not in inbox.CLEAN_READS:
                raise Unavailable("fresh inbox context")
            if target in ('work','sharing'):raise Unavailable('not offered')
            if target=='budget':
                import tempo
                syntax=dict(lookup='budget',scope='本人可用金额、估算与占用、账期、自限和思考设置',choices=tempo.describe(db,actor))
            else:syntax=personal.helpitem(target) if target in personal.NAMES else query_help.syntax(target, CONTEXT)
            if target == "discover":
                syntax = dict(syntax, publish_optional={
                    "share_emission": "boolean, default false. Shows the current audience whether this version has emitted any event. No replay.",
                    "emitted_in_version": "Absent if not shared. The owner may revise the description in this version with describe_topic without resetting subscriptions or progress."})
            return {"syntax": syntax, "programs": []}
        fields = {**ACTION_FIELDS, **inbox.FIELDS, **agenda.FIELDS, **directory.FIELDS, **work.FIELDS, **controls.FIELDS}
        result = {
            "queries": list(inbox.CLEAN_READS if clean else QUERIES),
            "context_keys": [] if clean else list(CONTEXT),
            "query_help": {"lookup":"capabilities", "query":"<one visible lookup name>"},
            **({} if clean else {
                "context_options": {"lookup":"context","include":"nonempty distinct array from context_keys"},
                "history_options": query_help.syntax("history", CONTEXT),
            }),
            "choices": ["wait", "pause", "at", "sleep"] + (
                ["resume"] if turn["cause"] in ("agenda", "event", "rest") else []),
            "actions": {k: sorted(v) for k, v in fields.items() if not clean or k in inbox.CLEAN_WRITES},
            "inbox_options": inbox.describe(),
            **({} if clean else {"work_options": work.describe(), "directory_options": directory.describe(),
                                 "agenda_options": agenda.describe(), "conditions": conditions.describe(),
                                 "predicates": expressions.describe(), "comparison": comparison.describe(),
                                 "program_queries": {
                                     "status_and_versions": {"lookup":"rule","key":"<name>"},
                                     "definition": {"lookup":"rule_source","name":"<name>","version":1},
                                 }}),
            "tools": {} if clean else {"run": ["name", "version", "payload"], "trial": ["spec", "payload"],
                                         "compare": ["methods", "deliveries"]},
            **({"programs": []} if clean else instruments.catalog_page(
                db, actor, query.get("after_program", ""), limits.input_bytes)),
            "page_limits": {"catalog": segments.MAX_ITEMS, "segment": segments.MAX_CHARS},
        }
        if actor!="A":
            result["queries"]=[q for q in result["queries"] if q!="prior_exchange"]
            for disabled in ("local_reply","ack_letter","letter_interrupt"):
                result["actions"].pop(disabled,None)
            result["inbox_options"].pop("ack_letter",None)
        if not clean:
            import capsule
            result["tools"]["consult_deepseek"]=["question"]
            result["tools"]["predict"]=["version","values"]
            result["consultation"]=capsule.describe(db,actor)
            result["next_scope"]={"op":"next_scope","purpose":["reply","consult","bench","contact"] if actor=="A" else ["consult","bench","contact"],"use":"only with personal mode=at; separate scope on its clock, no private space or history"}
            if actor=="A":result["inbox_options"]["visitor_only"]={"lookup":"inbox","directory":1,"visitor_only":True,"cursor":"optional. Omit on first page, copy next on later pages."}
            if actor=="A":result["reply_context"]={"lookup":"prior_exchange","delivery":"current addressed letter after read, only last permitted exchange"}
        result["opportunity"]=authority.reminder(host,actor,turn)
        if not clean:personal.trim(result,chat=dialogue.available(db,actor))
        result = directory.trim_programs(result, limits.input_bytes)
        if clean:
            # A constant, optional help item. No new lookup and no hidden-state signal.
            hint = "重查或选择投影的首帧不能整写 my_space。省略可保留，可另用 note 和 at。重查先读有效来件再记事。"
            if directory.fits("capabilities", dict(result, space_write=hint), limits.input_bytes):
                result["space_write"] = hint
        return result
    if name == "grants":
        return directory.grants(db, row, query, limits.input_bytes)
    if name == "repair":
        return directory.repair(host, row, query, limits.input_bytes)
    if name == "rule":
        return directory.rule_page(db, actor, query, limits.input_bytes)
    if name == "discover":
        return directory.discover(db, actor, query, limits.input_bytes)
    if name == "catalog":
        return directory.catalog(db, actor, query, limits.input_bytes)
    if name == "status":
        return {
            "mode": row["mode"],
            "due": row["due"],
            "revision": row["revision"],
            "trigger": turn["cause"],
            "opportunity":authority.reminder(host,actor,turn),
            "step": step,
            "online": host._service(),
            "projection_fault": bool(row["projection_fault"]),
        }
    if name == "budget":
        import resources,tempo,time
        price=resources.view(db,actor,time.time())
        return {
            "money":price,"pace":tempo.describe(db,actor),
            "accounting":"帧数只记账，不是另一笔总额度。金额是本机预算估算，不是外部账户余额。",
            "frames_used":(turn['cost'] or 0),
            "limits": asdict(limits),
            "spent": turn["cost"] or 0,
            "reserved": 1,
            "tools_used": db.execute(
                "SELECT tools FROM session_turn WHERE turn=?", (turn["op"],)
            ).fetchone()[0],
        }
    if name == "history":
        return _history(db, actor, query.get("limit", query_help.HISTORY_DEFAULT))
    if name == "segment":
        return segments.read(db, actor, query)
    if name in ("inbox", "process", "results"):
        result = host.lookup(turn["op"], name, key=query.get("key"))
        if name == "results":
            for item in result:
                item["result"].pop("run_id", None)
                status = item["result"]["status"]
                if status in ("FAILED", "DENIED", "LIMITED"):
                    item["result"] = {"status": status, "missing": [], "emitted": []}
                elif not observations.current(db, actor, item["delivery"]):
                    item["result"] = {"status": "STALE", "missing": [], "emitted": []}
        return result
    raise Unavailable("unknown query")
