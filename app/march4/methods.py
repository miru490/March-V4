"""Observation of ongoing, bound and past local work by its owner, independent of the parent."""
import json
from . import rules, work
from .store import Conflict, Denied, Unavailable, digest

def group(db, actor, name, pause):
    tools = rules.Rules(db, actor)
    program = tools._program(name)
    row = work.contract(db, actor, name)
    if not row or program["parent"] is not None or row["revoked"]:
        raise Denied("requires a non-revoked, owned commission root")
    key = (actor, name)
    if pause:
        change = db.execute("INSERT OR IGNORE INTO hr_pause VALUES(?,?)", key)
    else:
        change = db.execute("DELETE FROM hr_pause WHERE actor=? AND root=?", key)
    if change.rowcount:
        # Delay or replay cannot reinstate work that crossed a group boundary.
        db.execute("UPDATE rule_program SET epoch=epoch+1 WHERE owner=? AND root=?", key)
        db.execute("""UPDATE watch_task SET result='{"status":"STALE","emitted":[],"missing":[]}'
            WHERE reader=? AND result IS NULL AND program IN
            (SELECT name FROM rule_program WHERE owner=? AND root=?)""", (actor,*key))
        db.execute("""UPDATE predicate_job SET status='STALE'
            WHERE reader=? AND status IS NULL AND program IN
            (SELECT name FROM rule_program WHERE owner=? AND root=?)""", (actor,*key))
        db.execute("""DELETE FROM hr_hold WHERE delivery IN
            (SELECT delivery FROM watch_task WHERE reader=? AND result IS NOT NULL)""", (actor,))

def describe():
    return dict(lookup="methods", detail="name optional, after name for inventory, limit 1..32",
        accounting="ordinary: no lifetime debit, remaining=null. finite: stored root grant. No work is a promise to wake.",
        control="pause_rule and activate_rule select one. pause_family and resume_family select a root. revoke is permanent.",
        facts="A route concerns later deliveries. Check individual jobs and existing reminders separately.")

def info(db, actor, name):
    tools = rules.Rules(db,actor)
    p = tools._program(name)
    root = p["root"]
    policy = tools.policy(root)
    auth = tools._authorized(p, ignore_pause=True)
    pause = tools.held(root)
    executable = bool(p["active"] and auth and not pause and policy["remaining"] != 0)
    c = work.contract(db,actor,name)
    parent = work.contract(db,actor,root)
    return dict(name=name, root=root, parent=p["parent"], version=p["version"], activation=p["epoch"],
        active=bool(p["active"]), authorized=auth, family_paused=pause,
        revoked=bool(parent and parent["revoked"]), executable=executable,
        kind="commission" if c else "rule", **policy)

def read(db,actor,q):
    key = q.get("name")
    if key is None:
        limit = q.get("limit",16)
        names = [r[0] for r in db.execute("""SELECT name FROM rule_program
            WHERE owner=? AND name>? ORDER BY name LIMIT ?""",(actor,q.get("after",""),limit+1))]
        return dict(items=[info(db,actor,k) for k in names[:limit]],
                    next=names[limit-1] if len(names)>limit else None, help=describe())
    out = info(db,actor,key)
    c = work.contract(db,actor,key)
    out["source_scope"] = (dict(source=c["source"],topic=c["topic"],version=c["version"])
                           if c else None)
    out["routes"] = [dict(x) for x in db.execute("""SELECT w.owner AS source,w.topic,w.version,
            w.program AS assigned FROM watch_route w JOIN evt_edges e
            ON w.owner=e.owner AND w.reader=e.reader AND w.topic=e.topic AND w.version=e.version
            WHERE w.reader=? AND w.program=? AND e.merge_mode IS NOT NULL ORDER BY w.owner,w.topic""",
            (actor,key))]
    out["children"] = [r[0] for r in db.execute("""SELECT name FROM rule_program
              WHERE owner=? AND parent=? ORDER BY name""",(actor,key))]
    out["root_release"] = "permanent" if out["revoked"] else None
    out["last"] = work.read(db,actor,key)["last"] if c else None
    out["condition_slots"] = [r[0] for r in db.execute("""SELECT DISTINCT r.key FROM predicate_route r
              JOIN agenda_item i ON i.actor=r.reader AND i.key=r.key
              WHERE r.reader=? AND r.program=? AND i.state='open' AND i.notified=0 ORDER BY r.key""",(actor,key))]
    out["waits"] = [p["key"] for p in db.execute("""SELECT i.key,c.spec FROM agenda_item i
             JOIN condition_plan c USING(actor,key) WHERE i.actor=? AND i.state='open' AND i.notified=0
             ORDER BY i.key""",(actor,)) if any(a.get("program")==key or a.get("name")==key
                                      for a in next(iter(json.loads(p["spec"]).values())))]
    out["wake"] = "requires an actual event, appointment or live matching condition; see agenda"
    limit=q.get("limit",16)
    after=q.get("older_than")
    if after is not None:
        anchor=db.execute("""SELECT e.seq FROM watch_task w JOIN evt_pending e ON w.delivery=e.id
            WHERE w.reader=? AND w.program=? AND e.id=?""",(actor,key,after)).fetchone()
        if not anchor:
            raise Unavailable()
        after=anchor[0]
    # Public identifiers are delivery IDs, never expose another person's queue position.
    rows=db.execute("""SELECT t.*,e.owner,e.topic,e.version AS source_version,e.seq,
        h.reason FROM watch_task t JOIN evt_pending e ON e.id=t.delivery AND t.reader=e.reader
        LEFT JOIN hr_hold h ON h.delivery=t.delivery
        WHERE t.reader=? AND t.program=? AND (? IS NULL OR e.seq<?)
        ORDER BY e.seq DESC LIMIT ?""",(actor,key,after,after,limit+1)).fetchall()
    jobs=[]
    for t in rows[:limit]:
        status=json.loads(t["result"])["status"] if t["result"] else "QUEUED"
        binding=any(r["source"]==t["owner"] and r["topic"]==t["topic"]and r["version"]==t["source_version"]for r in out["routes"])
        committed=db.execute("SELECT status FROM work_receipt WHERE actor=? AND name=? AND request=?",
                    (actor,key,digest(["watch",t["delivery"]]))).fetchone()
        eligible=bool(not t["result"] and binding and out["executable"] and not t["reason"]
                    and out["activation"]==t["epoch"] and out["version"]==t["version"])
        jobs.append(dict(delivery=t["delivery"],source=t["owner"],topic=t["topic"],version=t["version"],
            activation=t["epoch"],status=status,permission_now=eligible,
            needs_time=t["reason"],effect=committed[0] if committed else None))
    out.update(jobs=jobs,more=len(rows)>limit,older_than=jobs[-1]['delivery'] if len(rows)>limit else None,
        queued=db.execute("""SELECT count(*) FROM watch_task t JOIN evt_pending e ON e.id=t.delivery
                       WHERE t.reader=? AND t.program=? AND t.result IS NULL""",(actor,key)).fetchone()[0])
    out["predicate_pending"]=db.execute("""SELECT count(*) FROM predicate_job j
                JOIN evt_pending e ON e.id=j.delivery AND e.reader=j.reader
                WHERE j.reader=? AND j.program=? AND j.status IS NULL""",(actor,key)).fetchone()[0]
    out["predicate_jobs"]=[dict(p) for p in db.execute("""SELECT j.delivery,j.version,j.epoch,j.status,
              e.owner AS source,e.topic FROM predicate_job j JOIN evt_pending e ON e.id=j.delivery
              WHERE j.reader=? AND j.program=? ORDER BY e.seq DESC LIMIT ?""",(actor,key,limit))]
    out["evidence_range"]="Currently retained deliveries only. A disappeared task is not a successful execution."
    out["automatic"]=bool(out["executable"] and out["routes"])
    out["status_source"]="Program and contract state. Per-event eligibility and actual effects are separate."
    out["clock_holds"]=[dict(r)for r in db.execute("""SELECT h.delivery,h.reason FROM hr_hold h
            JOIN watch_task w ON h.delivery=w.delivery WHERE w.reader=? AND w.program=?
            ORDER BY w.rowid LIMIT ?""",(actor,key,limit))]
    out["predicate_more"]=db.execute("""SELECT count(*) FROM predicate_job j
            JOIN evt_pending e ON j.delivery=e.id WHERE j.reader=? AND j.program=?""",(actor,key)).fetchone()[0]>limit
    return out
