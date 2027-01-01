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

DEFAULT_THREAD = 'main'


def _enabled(db):
    """Old archives are readable without a migration, even from a read-only copy."""
    n = db.execute("""SELECT count(*) FROM main.sqlite_master WHERE type='table'
                      AND name IN ('desk_thread','desk_thread_message')""").fetchone()[0]
    if n == 1:
        raise Denied('对话记录不完整，请核查档案')
    return n == 2


def _install_threads(db):
    # Only create/rename calls this, under the same BEGIN IMMEDIATE as that action.
    # Map existing delivery IDs. No old message, privilege or receipt is rewritten.
    if _enabled(db):
        return
    db.execute("""CREATE TABLE desk_thread (
        peer TEXT NOT NULL REFERENCES desk_peer(id),
        actor TEXT NOT NULL REFERENCES host_actor(actor) CHECK(actor='A'),
        id TEXT NOT NULL,
        title TEXT,
        touched INTEGER NOT NULL,
        PRIMARY KEY (peer,actor,id)
    )""")
    db.execute("""CREATE TABLE desk_thread_message (
        delivery TEXT PRIMARY KEY NOT NULL REFERENCES desk_in(delivery),
        peer TEXT NOT NULL,
        actor TEXT NOT NULL CHECK(actor='A'),
        thread TEXT NOT NULL,
        FOREIGN KEY (peer,actor,thread) REFERENCES desk_thread(peer,actor,id)
    )""")
    db.execute("CREATE INDEX thread_messages ON desk_thread_message(peer,actor,thread)")
    db.execute("""INSERT INTO desk_thread(peer,actor,id,title,touched)
                  SELECT id,'A','main','三月',0 FROM desk_peer""")
    db.execute("""INSERT INTO desk_thread_message(delivery,peer,actor,thread)
                  SELECT delivery,peer,actor,'main' FROM desk_in""")
    # A posted message cannot be moved to a different conversation.
    for op in ('UPDATE','DELETE'):
        db.execute(f"""CREATE TRIGGER lock_thread_{op} BEFORE {op} ON desk_thread_message
                       BEGIN SELECT RAISE(ABORT,'immutable thread membership'); END""")


def _mail(db):
    """Logical inbox with a thread column, valid for both archive generations."""
    if not _enabled(db):
        return "(SELECT i.rowid AS pos,i.*, 'main' AS thread FROM desk_in i)"
    return """(SELECT i.rowid AS pos,i.*,m.thread FROM desk_in i
               JOIN desk_thread_message m USING(delivery,peer,actor)
               JOIN desk_thread t ON t.peer=m.peer AND t.actor=m.actor AND t.id=m.thread)"""


def _require_thread(db, peer, thread):
    if not isinstance(thread, str) or (thread != DEFAULT_THREAD and not re.fullmatch('[0-9a-f]{32}', thread)):
        raise Denied('对话不可用')
    if not _enabled(db):
        if thread == DEFAULT_THREAD:
            return
    elif db.execute("SELECT 1 FROM desk_thread WHERE peer=? AND actor='A' AND id=?", (peer,thread)).fetchone():
        return
    raise Denied('对话不可用')


def thread_for(db, delivery):
    if not isinstance(delivery, str):
        return None
    row = db.execute(f"""SELECT i.peer,i.thread FROM {_mail(db)} i
        JOIN desk_peer p ON p.id=i.peer AND p.live=1
        WHERE i.actor='A' AND i.delivery=?""", (delivery,)).fetchone()
    return tuple(row) if row else None


def same_thread(db, delivery1, delivery2):
    first = thread_for(db, delivery1)
    return first is not None and first == thread_for(db, delivery2)


def _title(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or any(
            not ch.isprintable() and ch != '\u3000' for ch in value):
        raise ValueError('请输入 1 到 80 个字的单行对话名称。')
    return value.strip()


def _touch(db, peer, thread, suggested=None):
    db.execute("""UPDATE desk_thread SET
        touched=(SELECT max(touched)+1 FROM desk_thread WHERE peer=? AND actor='A'),
        title=coalesce(title,?) WHERE peer=? AND actor='A' AND id=?""", (peer,suggested,peer,thread))


def create_thread(d, title=None):
    """Create only a local conversation label. No wake, mail or model request."""
    from archive05 import mutable,invalidate
    from authority import audit
    if title is not None:
        title = _title(title)
    mutable(d)
    thread = uuid.uuid4().hex
    with closing(open_existing(d/'working.db')) as db, write(db):
        peer = visitor(db,d)
        _install_threads(db)
        db.execute("INSERT INTO desk_thread VALUES(?,'A',?,?,0)", (peer,thread,title))
        _touch(db,peer,thread)
        audit(db,'thread_created',ref=thread)
        invalidate(d)
    return thread


def rename_thread(d, thread, title):
    from archive05 import mutable,invalidate
    from authority import audit
    title = _title(title)
    mutable(d)
    with closing(open_existing(d/'working.db')) as db, write(db):
        peer = visitor(db,d)
        _require_thread(db,peer,thread)
        if not _enabled(db) and title == '三月':
            return
        _install_threads(db)
        if db.execute("""UPDATE desk_thread SET title=?
                         WHERE peer=? AND actor='A' AND id=? AND title IS NOT ?""",
                      (title,peer,thread,title)).rowcount:
            audit(db,'thread_renamed',ref=thread)
            invalidate(d)


def _unseen(db,peer,thread):
    from transcript import _messages,_pending_threads
    if thread not in _pending_threads(db,peer):return
    for kind,target,ok in _messages(db,peer,thread,for_user=True)[2]:
        if kind=='reply':
            yield thread,target,ok


def timeline(d,a,*,thread=DEFAULT_THREAD):
    from transcript import timeline as read
    return read(d,a,thread=thread)


def threads(d):
    """Visitor-local overview. Never expose a reply or spend its first display receipt."""
    from archive05 import mutable
    mutable(d)
    with closing(open_existing(d/'working.db',readonly=True)) as db:
        db.execute('BEGIN')
        peer = visitor(db,d)
        if _enabled(db):
            rows = [dict(r) for r in db.execute("""SELECT t.id, coalesce(t.title,'新对话') AS title,
                (SELECT count(*) FROM desk_thread_message m JOIN desk_in i USING(delivery,peer,actor)
                 WHERE m.peer=t.peer AND m.actor=t.actor AND m.thread=t.id) AS count, 0 AS unread
                FROM desk_thread t WHERE t.peer=? AND t.actor='A'
                ORDER BY t.touched DESC,t.rowid DESC""", (peer,))]
        else:
            count = db.execute("SELECT count(*) FROM desk_in WHERE actor='A' AND peer=?", (peer,)).fetchone()[0]
            rows = [dict(id=DEFAULT_THREAD,title='三月',count=count,unread=0)]
        by_id = {r['id']:r for r in rows}
        if DEFAULT_THREAD not in by_id:
            raise Denied('主对话缺失')
        from transcript import mailbox_stats
        mailbox_stats(db,peer,by_id)
        return rows

def valid_text(s):
    return (isinstance(s,str) and 1<=len(s)<=2000 and len(s.encode())<=6000 and bool(s.strip())
            and all(c.isprintable() or c in '\n\t\u3000' for c in s) and letterguard.sendable(s))
def post(d,a,text,event=None,allow=True,*,thread=DEFAULT_THREAD):
    if a!='A':raise Denied('visitor channel disabled')
    if not valid_text(text):raise ValueError('请使用 1 至 2000 字、6000 UTF-8 字节以内的文字，不含链接、路径或凭据。')
    event=event or uuid.uuid4().hex
    from archive05 import mutable,invalidate
    from authority import audit
    mutable(d)
    with closing(open_existing(d/'working.db')) as db,write(db):
        peer=visitor(db,d)
        _require_thread(db,peer,thread)
        if not json.loads(db.execute("select settings from life").fetchone()[0])['chat']:raise Denied('chat processing disabled')
        prev=db.execute('select * from desk_in where event=?',(event,)).fetchone()
        if prev:
            if (prev['actor'],prev['body'],prev['peer'])!=(a,text,peer) or thread_for(db,prev['delivery'])!=(peer,thread):raise Conflict('id collision')
            return prev['delivery']
        now=int(time.time())
        key=events.receive(db,event,text,recipient=a,received_at=now)
        db.execute('insert into desk_in values(?,?,?,?,?,?,?,NULL)',(key,event,peer,a,text,now,int(allow)))
        if _enabled(db):
            db.execute("INSERT INTO desk_thread_message VALUES(?,?,?,?)",(key,peer,a,thread))
            _touch(db,peer,thread,' '.join(text.split())[:20].strip())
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
    scope=thread_for(db,k)
    if not scope or scope[0]!=r['peer']:raise Denied()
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
    if _enabled(db):_touch(db,r['peer'],scope[1])
def _thread(db,a,peer,with_status,thread,*,internal=False):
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
    key="i.delivery AS _key,a.seq AS _received,b.seq AS _committed,coalesce(b.wall,z.wall) AS _issued," if internal else ""
    times="""LEFT JOIN audit05 a ON a.kind='inbox' AND a.actor='A' AND a.ref=i.delivery
             LEFT JOIN calls05 x ON x.req=o.request AND x.actor='A' AND x.turn=o.op AND x.provider='GPT'
             LEFT JOIN audit05 b ON b.kind='commit' AND b.actor='A' AND b.ref=x.id
             LEFT JOIN applied05 z ON z.req=o.request""" if internal else ""
    data=db.execute(f"""SELECT {key} i.body AS text,i.arrived AS at,i.ack IS NOT NULL AS signed,o.body AS reply,o.seen AS delivered"""
         +status+f""" FROM {_mail(db)} i LEFT JOIN desk_out o ON o.delivery=i.delivery AND o.actor=i.actor AND o.peer=i.peer AND o.seen IS NOT NULL
         {times} WHERE i.actor=? AND i.peer=? AND i.thread=? ORDER BY i.pos""",(a,peer,thread))
    return [dict(x) for x in data]

def chat(d,a,*,with_status=False,thread=DEFAULT_THREAD):
    """Read or mark visible only the currently selected visitor conversation."""
    from archive05 import mutable
    mutable(d)
    if a!='A':raise Denied()
    with closing(open_existing(d/'working.db',readonly=True)) as db:
        db.execute('BEGIN')
        peer=visitor(db,d)
        _require_thread(db,peer,thread)
        if next(_unseen(db,peer,thread),None) is None:
            return _thread(db,a,peer,with_status,thread)
    from archive05 import invalidate
    with closing(open_existing(d/'working.db')) as db,write(db):
        if visitor(db,d)!=peer:raise Denied()
        _require_thread(db,peer,thread)
        before=db.total_changes
        now=int(time.time())
        # The exclusive write transaction rechecks proof and thread membership.
        for _,target,valid in list(_unseen(db,peer,thread)):
            if valid:
                db.execute("""UPDATE desk_out SET seen=? WHERE delivery=? AND peer=?
                              AND actor='A' AND seen IS NULL""",(now,target,peer))
            else:
                db.execute("""UPDATE desk_in SET allowed=0 WHERE delivery=? AND peer=?
                              AND actor='A' AND allowed<>0""",(target,peer))
        result=_thread(db,a,peer,with_status,thread)
        if db.total_changes!=before:
            invalidate(d)
        return result


def _prior_id(db,delivery,peer):
    # Walk only the selected peer and thread. Never skip a revoked, unanswered
    # or not-yet-displayed entry to expose an older exchange.
    row=db.execute(f"""WITH inbox AS (SELECT delivery,pos,thread FROM {_mail(db)}
                                      WHERE actor='A' AND peer=?)
                       SELECT prev.delivery FROM inbox cur JOIN inbox prev
                           ON prev.thread=cur.thread AND prev.pos<cur.pos
                       WHERE cur.delivery=? ORDER BY prev.pos DESC LIMIT 1""",(peer,delivery)).fetchone()
    return row[0] if row else None


def _previous_raw(db,id,peer):
    return db.execute("""SELECT i.body AS prior,o.body AS reply FROM desk_in i JOIN desk_out o ON i.delivery=o.delivery AND i.peer=o.peer
      JOIN desk_peer p ON p.id=i.peer AND p.live=1 WHERE (SELECT json_extract(settings,'$.chat') FROM life)=1 AND i.allowed=1 AND i.actor='A' AND o.actor='A' AND i.peer=? AND i.delivery=? AND o.seen IS NOT NULL""",(peer,id)).fetchone()


def _previous(db,id,peer):
    # A direct reply can itself depend on earlier authorized history. Even
    # after visitor display, losing that source must prevent future model use.
    prev=_previous_raw(db,id,peer)
    if not prev:return None
    binding=thread_for(db,id)
    if not binding or binding[0]!=peer:return None
    from transcript import _messages
    refs=_messages(db,peer,binding[1])[1]
    return prev if 'reply-'+id in refs else None


def _raw_link_valid(db,b):
    # The forward-only verifier already requires the prior reply to be valid.
    # Do not recursively walk a chain of earlier history from this helper.
    if _prior_id(db,b['delivery'],b['peer']) != b['earlier']:return False
    prev=_previous_raw(db,b['earlier'],b['peer'])
    return bool(prev and digest(dict(prev))==b['proof'])


def prior_valid(db,b):
    if _prior_id(db,b['delivery'],b['peer']) != b['earlier']:return False
    prev=_previous(db,b['earlier'],b['peer'])
    return bool(prev and digest(dict(prev))==b['proof'])
def prior_exchange(db,turn,k):
    from march4.inbox import _proof
    from march4.store import Unavailable
    if turn['actor']!='A' or k not in _proof(db,turn)[0]:raise Unavailable()
    mail=db.execute("select peer from desk_in where delivery=? and actor='A' and allowed=1 and ack is null",(k,)).fetchone()
    if not mail:raise Unavailable()
    earlier=_prior_id(db,k,mail['peer'])
    if not earlier:raise Unavailable()
    prev=_previous(db,earlier,mail['peer'])
    if not prev:raise Unavailable()
    proof=(turn['op'],k,earlier,mail['peer'],digest(dict(prev)))
    db.execute('insert or ignore into links04 values(?,?,?,?,?)',proof)
    binding=db.execute("select * from links04 where op=?",(turn['op'],)).fetchone()
    if not binding or tuple(binding)!=proof:raise Unavailable()
    return dict(delivery=k,**dict(prev))
