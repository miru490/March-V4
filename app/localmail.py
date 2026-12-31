"""Trusted local letter channel. Only accepted receipts become readable, never inferred replies."""
import json,time,uuid,re,sqlite3
import letterguard
MAX_REPLY_BYTES=6144
from contextlib import closing
from march4 import events
from march4.store import Denied,Conflict,write,open_existing,digest
def install(db):
    with write(db):
        db.execute("CREATE TABLE opening04(singleton INTEGER PRIMARY KEY CHECK(singleton=1),material TEXT UNIQUE NOT NULL REFERENCES mat_items,visitor TEXT NOT NULL)")
        db.execute('CREATE TABLE desk_peer(id TEXT PRIMARY KEY,live INTEGER NOT NULL)')
        db.execute('CREATE TABLE desk_in(delivery TEXT PRIMARY KEY,event TEXT UNIQUE NOT NULL,peer TEXT NOT NULL REFERENCES desk_peer,actor TEXT NOT NULL REFERENCES host_actor CHECK(actor=char(65)),body TEXT NOT NULL,arrived INTEGER NOT NULL,allowed INTEGER NOT NULL,ack TEXT)')
        db.execute('CREATE TABLE desk_out(delivery TEXT PRIMARY KEY REFERENCES desk_in,actor TEXT NOT NULL CHECK(actor=char(65)),peer TEXT NOT NULL,body TEXT NOT NULL,op TEXT UNIQUE NOT NULL,request TEXT UNIQUE NOT NULL,seen INTEGER)')
        db.execute('''CREATE TRIGGER desk_revoked AFTER UPDATE OF granted ON host_actor WHEN NEW.granted=0
                      BEGIN UPDATE desk_in SET allowed=0 WHERE actor=NEW.actor; END''')
def bind(folder):
    peer=uuid.uuid4().hex
    with closing(open_existing(folder/'working.db')) as db,write(db):
        if db.execute('select count(1) from desk_peer').fetchone()[0]:raise Conflict('already bound')
        db.execute('insert into desk_peer values(?,1)',(peer,))
    with (folder/'visitor.id').open('x',encoding='ascii') as f:f.write(peer)
def visitor(db,d):
    key=(d/'visitor.id').read_text(encoding='ascii')
    if not db.execute('select 1 from desk_peer where id=? and live=1',(key,)).fetchone():raise Denied('no local binding')
    return key
def valid_text(s):
    return (isinstance(s,str) and 1<=len(s)<=2000 and len(s.encode())<=6000 and bool(s.strip())
            and all(c.isprintable() or c in '\n\t\u3000' for c in s) and letterguard.sendable(s))
def post(d,a,text,event=None,allow=True):
    if a!='A':raise Denied('visitor channel disabled')
    if not valid_text(text):raise ValueError('请使用 1 至 2000 字、6000 UTF-8 字节以内的文字，不含链接、路径或凭据。')
    event=event or uuid.uuid4().hex
    from archive05 import mutable,invalidate
    from authority import audit
    mutable(d)
    with closing(open_existing(d/'working.db')) as db,write(db):
        peer=visitor(db,d)
        if not json.loads(db.execute("select settings from life").fetchone()[0])['chat']:raise Denied('chat processing disabled')
        prev=db.execute('select * from desk_in where event=?',(event,)).fetchone()
        if prev:
            if (prev['actor'],prev['body'],prev['peer'])!=(a,text,peer):raise Conflict('id collision')
            return prev['delivery']
        now=int(time.time())
        key=events.receive(db,event,text,recipient=a,received_at=now)
        db.execute('insert into desk_in values(?,?,?,?,?,?,?,NULL)',(key,event,peer,a,text,now,int(allow)))
        audit(db,'inbox','A',key,{'event':event,'interrupt':events.Events(db,a).interrupt_allowed(key)})
        invalidate(d)
        return key
def revoke(d,key):
    from archive05 import mutable,invalidate
    mutable(d)
    with closing(open_existing(d/'working.db')) as db,write(db):
        if db.execute('update desk_in set allowed=0 where delivery=? and peer=? and allowed<>0',(key,visitor(db,d))).rowcount:
            invalidate(d)
def free(s):
    return (isinstance(s,str) and 0<len(s.encode())<=MAX_REPLY_BYTES and bool(s.strip())
            and all(c.isprintable() or c in '\n\t\u3000' for c in s) and letterguard.sendable(s))
def accept_reply(db,t,a):
    # Called inside the native inbox savepoint, after full proof and before ack removal.
    k=a['delivery'];actor=t['actor']
    if actor!='A' or not db.in_transaction:raise Denied()
    r=db.execute("""SELECT i.* FROM desk_in i JOIN desk_peer p ON p.id=i.peer AND p.live=1
      JOIN host_actor h ON h.actor=i.actor AND h.granted=1 JOIN evt_readable q ON q.id=i.delivery AND q.reader=i.actor
      WHERE i.delivery=? AND i.actor=? AND i.ack IS NULL AND i.allowed=1 AND q.owner='' AND q.topic='letter'
      AND q.event_id=i.event""",(k,actor)).fetchone()
    import capsule
    if not r or not valid_text(r['body']) or not free(a['body']) or not capsule.compatible(db,t,k):raise Denied('no disclosure')
    earlier=db.execute('select * from links04 where op=?',(t['op'],)).fetchone()
    if earlier and (earlier['delivery']!=k or not prior_valid(db,earlier)):raise Denied('previous letter revoked')
    obj=events.Events(db,actor).read(k)
    if obj['payload']!={'text':r['body']}:raise Denied()
    # Reply is limited to a single full native letter. No other sources in this turn.
    reads=[json.loads(x[0]) for x in db.execute('select query from model_request where turn=? and query is not null order by step',(t['op'],))]
    if not any(q=={'lookup':'inbox','delivery':k} for q in reads):raise Denied('requires selected full original')
    req=db.execute("select request_id from model_request where turn=? and state='unknown'",(t['op'],)).fetchone()
    if not req or db.execute('select 1 from desk_out where delivery=?',(k,)).fetchone():raise Denied()
    db.execute('insert into desk_out values(?,?,?,?,?,?,NULL)',(k,actor,r['peer'],a['body'],t['op'],req[0]))
    db.execute('insert into local_seen04 values(?,?,?,?,?,?)',(k,r['peer'],actor,t['op'],t['revision'],digest(a['body'])))
def _thread(db,a,peer,with_status):
    # The chat page receives only a public delivery state, never internal
    # material, decisions, identifiers or a private reason for not replying.
    status=""",case
      when o.seen is not null then '已签收'
      when i.allowed=0 or (select json_extract(settings,'$.chat') from life)<>1 then '此信未获处理许可'
      when i.ack is not null then '已签收，尚无回信'
      when exists(select 1 from host_turn t join calls05 k on k.turn=t.op
        where t.actor=i.actor and t.delivery=i.delivery and t.phase='unknown' and k.stage='unknown')
        then '已入箱，回执待核对，请勿重复发送'
      when exists(select 1 from host_turn t where t.actor=i.actor and t.delivery=i.delivery
        and t.phase in ('unknown','reserved')) then '已入箱，处理尚未结束'
      when exists(select 1 from host_turn t where t.actor=i.actor and t.delivery=i.delivery
        and t.phase in ('invalid','late')) then '已入箱，上次处理未完成，尚未签收'
      else '已入箱，尚未签收' end as progress""" if with_status else ''
    data=db.execute("""SELECT i.body AS text,i.arrived AS at,i.ack IS NOT NULL AS signed,o.body AS reply,o.seen AS delivered"""
         +status+""" FROM desk_in i LEFT JOIN desk_out o ON o.delivery=i.delivery AND o.actor=i.actor AND o.peer=i.peer AND o.seen IS NOT NULL
         WHERE i.actor=? AND i.peer=? ORDER BY i.rowid""",(a,peer))
    return [dict(x) for x in data]

def chat(d,a,*,with_status=False):
    """Only the visitor's selected thread. No maintenance or actor tables returned."""
    if a!='A':raise Denied()
    from archive05 import mutable
    mutable(d)
    with closing(open_existing(d/'working.db',readonly=True)) as db:
        db.execute('begin')
        peer=visitor(db,d)
        if not db.execute("""select 1 from desk_out o join desk_in i on i.delivery=o.delivery
            where o.seen is null and o.actor=? and o.peer=? and i.allowed=1 and
            (select json_extract(settings,'$.chat') from life)=1 limit 1""",(a,peer)).fetchone():
            return _thread(db,a,peer,with_status)
    with closing(open_existing(d/'working.db')) as db,write(db):
        peer=visitor(db,d)
        before=db.total_changes
        db.create_function('answer_digest',1,digest)
        for item in db.execute("select p.* from links04 p join desk_out o on o.op=p.op where o.seen is null"):
            if not prior_valid(db,item):db.execute('update desk_in set allowed=0 where delivery=? and allowed<>0',(item['delivery'],))
        # First visibility and its durable receipt share this write transaction.
        db.execute("""UPDATE desk_out SET seen=? WHERE actor=? AND peer=? AND seen IS NULL AND EXISTS(
          SELECT 1 FROM desk_in i JOIN host_actor h ON h.actor=i.actor AND h.granted=1
          JOIN host_turn t ON t.op=i.ack AND t.actor=i.actor AND t.phase='applied'
          JOIN model_request m ON m.turn=t.op AND m.state='applied'
          JOIN evt_seen e ON e.owner='' AND e.event_id=i.event AND e.letter_id=i.delivery
          WHERE (SELECT json_extract(settings,'$.chat') FROM life)=1 AND i.allowed=1 AND i.delivery=desk_out.delivery AND i.peer=desk_out.peer AND i.actor=desk_out.actor
          AND i.ack=desk_out.op AND m.request_id=desk_out.request AND EXISTS(SELECT 1 FROM local_seen04 p WHERE p.delivery=i.delivery AND p.actor=i.actor AND p.peer=i.peer AND p.op=t.op AND p.answer_hash=answer_digest(desk_out.body))
          )""",(int(time.time()),a,peer))
        result=_thread(db,a,peer,with_status)
        if db.total_changes!=before:
            from archive05 import mutable,invalidate
            mutable(d)
            invalidate(d)
        return result

def _previous(db,id,peer):
    return db.execute("""SELECT i.body AS prior,o.body AS reply FROM desk_in i JOIN desk_out o ON i.delivery=o.delivery AND i.peer=o.peer
      JOIN desk_peer p ON p.id=i.peer AND p.live=1 WHERE (SELECT json_extract(settings,'$.chat') FROM life)=1 AND i.allowed=1 AND i.actor='A' AND o.actor='A' AND i.peer=? AND i.delivery=? AND o.seen IS NOT NULL""",(peer,id)).fetchone()
def prior_valid(db,b):
    prev=_previous(db,b['earlier'],b['peer'])
    return prev and digest(dict(prev))==b['proof']
def prior_exchange(db,turn,k):
    from march4.inbox import _proof
    from march4.store import Unavailable
    if turn['actor']!='A' or k not in _proof(db,turn)[0]:raise Unavailable()
    mail=db.execute("select rowid,peer from desk_in where delivery=? and actor='A' and allowed=1 and ack is null",(k,)).fetchone()
    if not mail:raise Unavailable()
    p=db.execute("select delivery from desk_in where peer=? and actor='A' and rowid<? order by rowid desc limit 1",(mail['peer'],mail['rowid'])).fetchone()
    if not p:raise Unavailable()
    prev=_previous(db,p[0],mail['peer'])
    if not prev:raise Unavailable()
    db.execute('insert or ignore into links04 values(?,?,?,?,?)',(turn['op'],k,p[0],mail['peer'],digest(dict(prev))))
    return dict(delivery=k,**dict(prev))
