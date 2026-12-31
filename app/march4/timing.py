"""Actor-local timing observations, in the same whole-second clock as dispatch.
No text, decisions, material keys or external outcome is retained here.
"""
from . import wire

MAX=253402300799

def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS session_timing(
        request_id TEXT PRIMARY KEY REFERENCES model_request(request_id),
        issued INTEGER NOT NULL, received INTEGER)""")

def sample(host):
    # Optional accounting must not turn a clock fault into a lost paid response.
    try:
        return host._enqueue_time()
    except Exception:
        return None

def worst_pace():
    return {"last_local_commit":dict(started=MAX,received=MAX,frames=MAX),
            "recent_frame_s":[MAX]*4,"external_result":"unknown"}

def attach(host,turn,now,view,payload,limit):
    if turn["actor"] not in host._timing_for or now is None:
        return payload
    start=turn["sent"] if turn["sent"] is not None else now
    if now<start:return payload
    db=host.db
    last=db.execute("""SELECT max(coalesce(c.received,c.issued))
            FROM session_timing c JOIN model_request r USING(request_id)
            WHERE r.turn=?""",(turn["op"],)).fetchone()[0]
    if last is not None and last>now:return payload
    clock={"started":start,"now":now,"elapsed_s":now-start}
    updated=wire.encode(dict(view,timing=clock))
    if len(updated)>limit:return payload
    view["timing"]=clock
    # Bound the size before looking up any actor-specific history. All delivered
    # history, including absence, uses the private provenance of the session.
    worst=worst_pace()
    if len(wire.encode(dict(view,pace=worst)))>limit:return updated
    actor=turn["actor"]
    latest=db.execute("""SELECT t.sent,c.received,r.step
        FROM host_turn t LEFT JOIN model_request r ON r.turn=t.op AND r.state='applied'
        LEFT JOIN session_timing c ON c.request_id=r.request_id
        WHERE t.actor=? AND t.phase='applied'
        AND t.op<>? ORDER BY t.revision DESC LIMIT 1""",(actor,turn["op"])).fetchone()
    commit=None
    if latest and latest[1] is not None and latest[0]<=latest[1]<=now:
        commit=dict(started=latest[0],received=latest[1],frames=latest[2])
    times=db.execute("""SELECT c.received-c.issued FROM host_turn t
        JOIN model_request r ON r.turn=t.op JOIN session_timing c USING(request_id)
        JOIN session_call s USING(request_id) JOIN fee_ops f ON f.op=r.fee_op
        WHERE t.actor=? AND r.state IN ('continue','applied') AND c.received<=?
        AND c.received>=c.issued AND s.fault IS NULL AND f.state='settled'
        ORDER BY t.revision DESC,r.step DESC LIMIT 4""",(actor,now))
    view["pace"]=dict(last_local_commit=commit,recent_frame_s=[v[0] for v in times],
                      external_result="unknown")
    return wire.encode(view)

def issued(db,key,view):
    if "timing" in view:
        db.execute("INSERT INTO session_timing(request_id,issued) VALUES(?,?)",
                   (key,view["timing"]["now"]))

def received(host,turn,key):
    if turn["actor"] not in host._timing_for:return
    now=sample(host)
    if now is not None:
        host.db.execute("""UPDATE session_timing SET received=?
            WHERE request_id=? AND received IS NULL AND issued<=?""",(now,key,now))
