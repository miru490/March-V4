"""Owner-selected native controls. These operations deliberately have no legacy or automatic dispatch."""
import json
from . import methods, rules
from .materials import Materials
from .events import Events
from .store import Denied, Unavailable, canonical

FIELDS = {
    "next_scope":{"purpose"},
    "share": {"key","peer","version"},
    "limit_share": {"key","peer","version"},
    "unshare": {"key","peer"},
    "keep_copy": {"key","version","local"},
    "describe_topic": {"topic","version","description"},
    "open_process": {"peer","scope","until"},
    "close_process": {"peer"},
    "limit_process": {"peer","until"},
    "pause_family": {"name"},
    "resume_family": {"name"},
}
PUBLIC = frozenset({"share","describe_topic","open_process"})
CLOSE = frozenset({"unshare","limit_share","close_process","limit_process","pause_family"})
OPTIONS = {"history","follow","copy"}
QUERIES = ("prior_exchange","methods","people","sharing","address")
def help_for(name):
    if name=="prior_exchange":
        return {"lookup":"prior_exchange","delivery":"current read letter id","scope":"last visible reply and its letter, same visitor only"}
    if name=="address":
        return dict(lookup="address",source="exact source",topic="exact topic",version="positive integer",purpose="subscription and current frame room for a simple named plan")
    if name=="methods":
        return methods.describe()
    if name=="people":
        return dict(lookup="people", own="your entry and previous local outcomes",
          scope="pending_result only. Never an online, receipt, sender, or body grant.",
          permit={"op":"open_process","peer":"<linked actor>","scope":"pending_result","until":"future Unix second, exclusive"},
          shorten={"op":"limit_process","peer":"<actor>","until":"earlier absolute deadline"},
          revoke={"op":"close_process","peer":"<actor>"}, read="process shows only currently authorized facts")
    return dict(lookup="sharing", key="authorized material key, omit for help",
       share={"op":"share","key":"<owned>","peer":"<linked actor>","version":"positive integer"},
       optional="history: through selected version, follow: from selected version onward, copy: independent private copy. All three default false.",
       rights="No implicit edit, forwarding, automatic copy or training. Omitted read version chooses the latest authorized revision.",
       retain={"op":"keep_copy","key":"<shared>","version":"positive integer","local":"new personal name"},
       narrow="limit_share accepts only a subset of the existing scope, with the same fields as share",
       revoke={"op":"unshare","key":"<owned>","peer":"<actor>"},
       publication="describe_topic(topic,version,description) keeps subscriptions, queue, progress and audience. A higher publication version resets them.")

def validate(a):
    op=a["op"]
    extras=set(a)-FIELDS[op]-{"op"}
    if not FIELDS[op]<=set(a) or (extras and (op not in ("share","limit_share") or not extras<=OPTIONS)):
        raise ValueError("unexpected authority fields")
    for key in FIELDS[op]:
        value=a[key]
        if key in ("version","until"):
            if type(value) is not int or not 1<=value<2**63:
                raise ValueError("positive integer required")
        elif type(value) is not str or not value.strip():
            raise ValueError("expected nonempty name")
    for key in extras:
        if type(a[key]) is not bool:
            raise ValueError("boolean required")
    if op=="open_process" and (a["scope"]!="pending_result" or a["until"]>253402300799):
        raise ValueError("invalid time or scope")
    if "name" in a:
        rules._label(a["name"])

def query(q):
    n=q["lookup"]
    fields=set(q)-{"lookup"}
    if n=="address" and fields=={"source","topic","version"}:
        if (all(type(q[k]) is str and q[k].strip()for k in ("source","topic"))
                and type(q["version"])is int and 0<q["version"]<2**63):
            return
        raise ValueError("exact nonempty addresses and a source version required")
    if n=="prior_exchange" and fields=={"delivery"}:
        from .inbox import address
        if address(q["delivery"]):return
    if n=="people" and not fields:
        return
    if n=="sharing" and (not fields or (fields=={"key"} and type(q["key"])is str and q["key"].strip())):
        return
    if n=="methods" and fields<=({"limit","name","older_than"} if "name"in q else {"limit","after"}):
        if type(q.get("limit",16))is not int or not 1<=q.get("limit",16)<=32:
            raise ValueError("invalid page size")
        for col in fields-{"limit"}:
            rules._label(q[col])
        return
    raise ValueError("invalid query")

def known(db,who,other):
    return bool(db.execute("SELECT 1 FROM hr_links WHERE reader=? AND source=?", (who,other)).fetchone())

def sample_time(host, turn):
    """Use the issued time and a supplied local clock, refusing backward samples."""
    now=turn["sent"]
    if host._explicit_clock:
        try:
            stamp=host._enqueue_time()
        except Exception:
            return None
        if stamp<now:
            return None
        now=stamp
    return now

def open_at(host,turn):
    # Timed grants that have elapsed cannot become live on clock rollback.
    now=sample_time(host,turn)
    if now is None:
        return None
    db=host.db
    person=turn["actor"]
    # Retire a directed grant at its first observed expiry, even if a
    # subsequent trusted replay presents an earlier civil time.
    db.execute("DELETE FROM hr_process WHERE (reader=? OR source=?) AND until<=?",
               (person,person,now))
    return now

def apply(host,turn,a):
    validate(a)
    actor=turn["actor"]
    peer=a.get("peer")
    db=host.db
    op=a["op"]
    if op=="next_scope":
        if a["purpose"] not in ("consult","reply","bench","contact") or (a["purpose"]=="reply" and actor!="A"):raise Denied()
        db.execute("insert into scoped04 values(?,?,?,?)",(actor,turn["revision"]+1,turn["op"],a["purpose"]))
        return
    if op in ("share","open_process") and not known(db,actor,peer):
        raise Denied("unknown recipient")
    if op in ("share","limit_share"):
        opts={k:a[k] for k in OPTIONS if k in a}
        Materials(db,actor).grant(a["key"],peer,version=a["version"],narrow=op=="limit_share",**opts)
    elif op=="unshare":
        Materials(db,actor).revoke(a["key"],peer)
    elif op=="keep_copy":
        Materials(db,actor).keep(a["key"],a["version"],a["local"])
    elif op=="describe_topic":
        Events(db,actor).describe(a["topic"],a["version"],a["description"])
    elif op=="open_process":
        now=open_at(host,turn)
        if (now is None or now>=a["until"] or not known(db,peer,actor)
                or not host._actor(peer)["granted"]):
            raise Denied("requires a live, mutually discoverable relationship")
        db.execute("""INSERT INTO hr_process VALUES(?,?,?,?) ON CONFLICT(reader,source)
                   DO UPDATE SET start=excluded.start,until=excluded.until""",(peer,actor,now,a["until"]))
    elif op=="limit_process":
        # May never add a recipient, extend an interval, or re-open an expired grant.
        now=open_at(host,turn)
        if now is None or now>=a["until"] or not db.execute("""UPDATE hr_process SET until=?
               WHERE reader=? AND source=? AND start<=? AND until>?""",
               (a["until"],peer,actor,now,a["until"])).rowcount:
            raise Denied("no active grant to shorten")
    elif op=="close_process":
        db.execute("DELETE FROM hr_process WHERE source=? AND reader=?",(actor,peer))
    elif op in ("pause_family","resume_family"):
        methods.group(db,actor,a["name"],op=="pause_family")
    else:
        raise Denied()

def read(host, turn, q):
    actor=turn["actor"]
    name=q["lookup"]
    db=host.db
    if name=="prior_exchange":
        from localmail import prior_exchange
        return prior_exchange(db,turn,q["delivery"])
    if name=="address":
        from . import wire
        from .session import settings
        edge={k:q[k]for k in ("source","topic","version")}
        row=db.execute("""SELECT e.merge_mode FROM evt_edges e JOIN evt_topics t
                 USING(owner,topic,version) WHERE e.reader=? AND e.owner=? AND e.topic=?
                 AND e.version=? AND t.description IS NOT NULL""",
                (actor,edge["source"],edge["topic"],edge["version"])).fetchone()
        condition={"all":[{"kind":"topic",**edge}]}
        sample={"mode":"wait","actions":[{"op":"plan","key":"x","ref":"x","at":None,"when":condition}]}
        budget=json.loads(settings(db,turn["op"])["limits"])["output_bytes"]
        encoded=canonical(sample).encode()
        try:
            wire.decode(encoded,budget)
            fits=True
        except ValueError:
            fits=False
        return dict(authorized_now=row is not None, subscribed=bool(row and row[0]is not None),
            name_bytes={k:len(edge[k].encode())for k in ("source","topic")},
            sample_plan_bytes=len(encoded),sample_fits=fits,output_bytes=budget,
            note="Illustrative single topic wait with key/ref x. Subscription and a new eligible event are separate. No wake guaranteed.")
    if name=="methods":
        return methods.read(db,actor,q)
    if name=="people":
        now=open_at(host,turn)
        links=[dict(id=r[0],relation="known") for r in db.execute(
           "SELECT source FROM hr_links WHERE reader=? ORDER BY source",(actor,))]
        given=[dict(peer=r[0],scope="pending_result",until=r[1],effective=bool(
             now is not None and r[2]<=now<r[1])) for r in db.execute(
            "SELECT reader,until,start FROM hr_process WHERE source=? ORDER BY reader",(actor,))]
        own=[dict(row) for row in db.execute("""SELECT cause,sent,phase FROM host_turn
            WHERE actor=? AND op<>? AND phase IN ('applied','invalid','late')
            ORDER BY rowid DESC LIMIT 4""",(actor,turn["op"]))]
        return dict(actor=actor,entry=host._actor(actor)["entry"],own=own,
                    relations=links,open_to=given,help=help_for(name))
    if "key" not in q:
        return help_for("sharing")
    key=q["key"]
    source=Materials(db,actor)._access(key)
    if source is None:
        raise Unavailable()
    if source["owner"]==actor:
        grants=[dict(t)for t in db.execute("""SELECT s.actor AS peer,s.first_version,s.last_version,
            s.can_copy,g.edit,g.generation FROM hr_scope s JOIN mat_grants g USING(actor,key)
            WHERE s.key=? AND g.edit IS NOT NULL ORDER BY peer""",(key,))]
        return dict(key=key,owner=actor,grants=grants)
    g=db.execute("""SELECT first_version,last_version,can_copy FROM hr_scope WHERE actor=? AND key=?""",
                 (actor,key)).fetchone()
    if not g:
        raise Unavailable()
    return dict(key=key,owner=source["owner"],edit=bool(source["edit"]),**dict(g))
