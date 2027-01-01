"""Local authorization, native read proofs and durable continuation slots. No transport here."""
from march4.store import write,Denied,canonical,digest
import json,time,uuid
TOOL='consult_deepseek'
RESULT_BYTES=14500
def install(db,mode):
    with write(db):
        for stmt in [
            'CREATE TABLE scoped04(actor TEXT, rev INTEGER, origin TEXT, purpose TEXT, PRIMARY KEY(actor,rev))',
            'CREATE TABLE isolated04(op TEXT PRIMARY KEY,purpose TEXT)',
            'CREATE TABLE links04(op TEXT PRIMARY KEY, delivery TEXT, earlier TEXT, peer TEXT, proof TEXT)',
            'CREATE TABLE consent04(material TEXT,actor TEXT,gpt INTEGER,PRIMARY KEY(material,actor))',
            'CREATE TABLE reads04(req TEXT PRIMARY KEY,actor TEXT,material TEXT,version INTEGER)',
            "CREATE TRIGGER block_B BEFORE INSERT ON evt_queue WHEN NEW.owner='' AND NEW.reader<>'A' BEGIN SELECT RAISE(ABORT,'no B private mail'); END",
            'CREATE TABLE gate(actor TEXT PRIMARY KEY, enabled INTEGER, epoch INTEGER)',
            'CREATE TABLE env04(route TEXT,paused INTEGER,stopped INTEGER)',
            'CREATE TABLE inputs04(req TEXT PRIMARY KEY,actor TEXT,op TEXT,kind TEXT,ref TEXT,signature TEXT)',
            'CREATE TABLE consult(req TEXT PRIMARY KEY,actor TEXT,op TEXT,question TEXT,epoch INTEGER,nextfee TEXT UNIQUE,status TEXT,body TEXT,external_id TEXT)',
            'CREATE TABLE rights04(key TEXT PRIMARY KEY, gpt INTEGER, deepseek INTEGER)',
            'CREATE TABLE local_seen04(delivery TEXT PRIMARY KEY,peer TEXT,actor TEXT,op TEXT,revision INTEGER,answer_hash TEXT)',
            "CREATE TRIGGER deny_off AFTER UPDATE OF granted ON host_actor WHEN NEW.granted=0 BEGIN UPDATE gate SET enabled=0,epoch=epoch+1 WHERE actor=NEW.actor; END"]:
            db.execute(stmt)
        db.execute('insert into env04 values(?,0,0)',(mode,))
        db.executemany('insert into gate values(?,1,1)',[(a,) for a in 'AB'])
def env(db):return db.execute('select * from env04').fetchone()
def right(db,a):return db.execute('select * from gate where actor=?',(a,)).fetchone()
def setright(db,a,allow):
    with write(db):db.execute('update gate set enabled=?,epoch=epoch+1 where actor=? and enabled<>?',(int(allow),a,int(allow)))
def describe(db,a):
    return dict(tool=TOOL,question='仅问题本身，1 至 1200 UTF-8 字节。只用来源明确的干净轮次。',enabled=bool(right(db,a)['enabled']),
        destination='独立计费的 DeepSeek 兼容服务。答复交本人 GPT，按普通资料处理。' if env(db)['route']=='live' else '仅本地模拟 DeepSeek，0 外发。答复仅交本人的本地 GPT 替身。',
        cost='使用 1 工具位，需留一帧和模拟供应。可不使用，不转发任何个人材料。')
def classify(view):
    if 'heartbeat' in view:
        if view['heartbeat'].get('my_space')!={} or set(view)-{'heartbeat','orientation','event','space_view'} or view.get('space_view','empty')!='empty':return 'private',None
        if 'event' in view:return 'letter',view['event'].get('id')
        return 'plain',None
    o=view.get('observation',{});v=o.get('result')
    if not v:return 'private',None
    if o.get('lookup')=='chat_list' and v.get('kind')=='threads':
        return 'threads',canonical([item['id'] for item in v['items']])
    if o.get('lookup') in ('chat_read','chat_find') and v.get('kind')=='messages':
        return 'conversation',v['thread']
    if o.get('lookup')=='prior_exchange':return 'letter',v.get('delivery')
    if o.get('lookup')=='budget':return 'plain',None
    if o.get('lookup')=='self':return 'identity',None
    if o.get('lookup')=='capabilities' and v.get('programs')==[]:return 'plain',None
    if o.get('lookup')=='inbox' and isinstance(v,list) and len(v)==1:
        entry=v[0]
        if entry.get('owner')=='' and entry.get('topic')=='letter':return 'letter',entry.get('id')
        if set(entry)<=set(('id','title','cut')) and entry.get('title')=='':return 'letter',entry.get('id')
    return 'private',None
def _visitor(db,actor,k):
    if actor!='A':return None
    row=db.execute("""select i.peer from desk_in i join evt_readable e on e.id=i.delivery and e.reader=i.actor
        and e.event_id=i.event join desk_peer p on p.id=i.peer and p.live=1
        where i.delivery=? and i.actor='A' and i.allowed=1 and i.ack is null and e.owner='' and e.topic='letter'
        and (select json_extract(settings,'$.chat') from life)=1""",(k,)).fetchone()
    return row[0] if row else None

def _directory_peer(db,t,items):
    # Only opaque visitor IDs from one live peer. No mixed inbox data or previews.
    from march4.inbox import address,PAGE_LIMIT
    if not items or len(items)>PAGE_LIMIT:return None
    peer=None
    for i,x in enumerate(items):
        if not isinstance(x,dict) or set(x) not in ({'id','title','cut'},{'id','title','cut','next'}):return None
        if x['title']!='' or x['cut'] is not False or not address(x['id']):return None
        if 'next' in x and (i!=len(items)-1 or not address(x['next'])):return None
        who=_visitor(db,t['actor'],x['id'])
        if not who or (peer and who!=peer):return None
        peer=who
    return peer

def _empty_prior(db,t,req):
    # Only an exact no-content result following a proved read of the same current letter.
    from march4.inbox import _proof
    prev=db.execute("""select p.query from model_request r join model_request p
        on p.turn=r.turn and p.step=r.step-1 join session_call s on s.request_id=p.request_id
        where r.request_id=? and r.turn=? and p.state='continue' and s.observed='unavailable'""",
        (req,t['op'])).fetchone()
    if not prev:return None
    q=json.loads(prev[0]);k=q.get('delivery')
    if not k or q!={'lookup':'prior_exchange','delivery':k} or not _visitor(db,t['actor'],k):return None
    if t['delivery'] and t['delivery']!=k:return None
    return k if k in _proof(db,t)[0] else None

def issued(db,t,req,view):
    kind,ref=classify(view)
    listing=view.get('observation',{})
    if listing.get('lookup')=='inbox' and isinstance(listing.get('result'),list):
        items=listing['result']
        if items and all(isinstance(item,dict) and 'payload' not in item for item in items):
            peer=_directory_peer(db,t,items)
            kind,ref=('index',peer) if peer else ('private',None)
    if set(view)=={'observation'} and listing=={'lookup':'prior_exchange','error':'unavailable'}:
        delivery=_empty_prior(db,t,req)
        if delivery:kind,ref='letter',delivery
    current=db.execute('select projection from host_actor where actor=?',(t['actor'],)).fetchone()
    purpose=active(db,t)
    if purpose and view.get('scope')==purpose and set(view)=={'scope','heartbeat'} and view['heartbeat']['my_space']=={}:kind='plain'
    if not purpose and current[0] is not None:kind='private'
    o=view.get('observation',{})
    if o.get('lookup')=='segment' and o.get('result',{}).get('status')=='OK':
        item=o['result']
        db.execute('insert into reads04 values(?,?,?,?)',(req,t['actor'],item['key'],item['version']))
    db.execute('insert into inputs04 values(?,?,?,?,?,?)',(req,t['actor'],t['op'],kind,ref,digest(dict(protocol='march/2',view=view))))
def compatible(db,t,letter=None):
    rows=list(db.execute('''select r.input_hash,i.signature,i.actor,i.kind,i.ref,r.step from model_request r
      left join inputs04 i on i.req=r.request_id and i.op=r.turn where r.turn=? order by r.step''',(t['op'],)))
    if not rows or any(x[0]!=x[1] or x[2]!=t['actor'] or x[5]!=k+1 for k,x in enumerate(rows)):return False
    if letter is not None:
        import localmail
        peer=_visitor(db,t['actor'],letter)
        scope=localmail.thread_for(db,letter)
        if not scope or scope[0]!=peer:return False
        topic=scope[1]
        return bool(peer and any(x[3]=='letter' for x in rows) and all(
            x[3] in ('plain','identity') or (x[3]=='index' and x[4]==peer)
            or (x[3]=='threads' and topic in json.loads(x[4]))
            or (x[3]=='conversation' and x[4]==topic)
            or (x[3]=='letter' and x[4]==letter) for x in rows))
    return all(x[3]=='plain' for x in rows)
def reply_hint(db,t):
    if t['actor']!='A':return ''
    seen=list(db.execute("select kind,ref from inputs04 where op=? order by rowid",(t['op'],)))
    if not any(k=='letter' for k,_ in seen):return ''
    if any(k=='private' for k,_ in seen) or len({ref for k,ref in seen if k=='letter'})>1:
        return '　本轮已混入其他来源，不能提交访客回信。可不回，或自行约 at 并附 next_scope 的 reply 另轮单独处理。'
    return '　可按原号读信，也可用 chat_read 查看同一对话获准的历史。混读其他私人材料后本轮不能回信。'
def query_ok(o):
    import letterguard
    return letterguard.sendable(o.get('question')) and set(o)=={'tool','question'} and type(o['question'])==str and bool(o['question'].strip()) and len(o['question'].encode())<=1200
def admissible(h,t,r,s,epoch,*,receiving=False):
    db=h.db
    e=env(db);a=t['actor'];cfg=json.loads(s['limits'])
    if not h._current(t) or not h._service() or e['stopped'] or e['paused']:return 'PAUSED'
    gate=right(db,a)
    if not gate['enabled'] or gate['epoch']!=epoch:return 'DISABLED'
    if s['tools']>=cfg['tools']:return 'LIMITED'
    if r['step']>=cfg['steps'] or t['cost']>=cfg['units'] or int(time.time()*1000)+(0 if receiving else 1000)>=s['deadline']:return 'NO_RETURN'
    if (s['restricted'] and active(db,t)!='consult') or not compatible(db,t):return 'SOURCE_DENIED'
    if cfg['input_bytes']<16384:return 'CAPACITY'
    return 'OK'
def ensure(h,key):
    """Commit a separate, reusable 1-unit reservation before transport; no custody transfer here."""
    db=h.db
    with write(db):
        r=db.execute('select * from model_request where request_id=?',(key,)).fetchone()
        if not r or r['state']!='continue':raise Denied()
        q=json.loads(r['query'])
        if q.get('tool')!=TOOL or not query_ok(q):raise Denied()
        t=h._turn(r['turn']);a=t['actor']
        s=db.execute('select * from session_turn where turn=?',(t['op'],)).fetchone()
        if db.execute('select 1 from consult where req=?',(key,)).fetchone():raise Denied('already handled')
        g=right(db,a)['epoch']
        why=admissible(h,t,r,s,g)
        fee=None
        if why=='OK':
            fee=uuid.uuid4().hex
            if not h.ledger.reserve(fee,a,1):why='NO_RETURN';fee=None
        db.execute('insert into consult values(?,?,?,?,?,?,?,NULL,NULL)',(key,a,t['op'],q['question'],g,fee,'reserved' if why=='OK' else why))
        return why
def check_slot(h,key,*,receiving=False):
    db=h.db
    row=db.execute('select * from consult where req=?',(key,)).fetchone()
    if not row or row['status']!='reserved':return 'NOT_RESERVED'
    t=h._turn(row['op'])
    req=db.execute('select * from model_request where request_id=?',(key,)).fetchone()
    s=db.execute('select * from session_turn where turn=?',(row['op'],)).fetchone()
    if req['turn']!=row['op'] or req['state']!='continue' or t['actor']!=row['actor'] or json.loads(req['query'])['question']!=row['question'] or h.ledger._op(row['nextfee'])['state']!='held':return 'MISMATCH'
    return admissible(h,t,req,s,row['epoch'],receiving=receiving)
def finish(h,key,status,text=None,external=None):
    with write(h.db):
        state=check_slot(h,key,receiving=True)
        if state=='NOT_RESERVED':raise Denied()
        if state!='OK':status=state;text=None
        if status!='OK':text=None
        h.db.execute("update consult set status=?,body=?,external_id=? where req=? and status='reserved'",(status,text,external,key))
        return status
def return_fee(db,req):
    row=db.execute('select nextfee from consult where req=?',(req,)).fetchone()
    return row[0] if row else None
def observation(h,t,key):
    row=h.db.execute('select * from consult where req=?',(key,)).fetchone()
    if not row or row['actor']!=t['actor'] or row['op']!=t['op']:return dict(status='UNAVAILABLE')
    g=right(h.db,t['actor'])
    if not g['enabled'] or g['epoch']!=row['epoch'] or not h._current(t):return dict(status='DISABLED')
    if row['status']!='OK':return dict(status=row['status'])
    mode=env(h.db)['route']
    return dict(status='OK',source='DeepSeek' if mode=='live' else 'DeepSeek 本地替身',text=row['body'],kind='untrusted_data')

def selected(db,t):
    if t['cause']!='clock':return None
    r=db.execute("select p.purpose from scoped04 p join host_change c on c.origin=p.origin and c.revision=p.rev and c.actor=p.actor where c.mode='at' and p.actor=? and p.rev=?",(t['actor'],t['revision'])).fetchone()
    return r[0] if r else None
def enter(db,t,scope):
    db.execute('insert into isolated04 values(?,?)',(t['op'],scope))
def active(db,t):
    z=db.execute('select purpose from isolated04 where op=?',(t['op'],)).fetchone()
    return z[0] if z else None
def permits(db,t,choice):
    scope=active(db,t)
    acts=choice.get('actions',[])
    if any(a['op']=='next_scope' for a in acts):
        if choice.get('mode')!='at' or sum(a['op']=='next_scope' for a in acts)!=1:return False
    import dialogue
    if (choice.get('lookup') in dialogue.NAMES or any(a['op'] in dialogue.OPS for a in acts)) and not dialogue.available(db,t['actor']):return False
    if t['actor']!='A' and any(a['op'] in ('local_reply','ack_letter','letter_interrupt') for a in acts):return False
    if not scope:return True
    if 'my_space' in choice:return False
    if choice.get('lookup')=='budget':return True
    acts=[x for x in acts if x['op'] not in ('budget_policy','pace')]
    if scope=='contact':
        if 'lookup' in choice:return choice['lookup'] in ('contacts','direct','desk_help')
        if 'tool' in choice:return False
        import correspond
        return all(a['op'] in (*correspond.OPS,'next_scope') for a in acts)
    if scope=='bench':
        if 'tool' in choice:return choice['tool'] in ('run','trial','predict')
        if 'lookup' in choice:return choice['lookup'] in ('desk_help','status','self','capabilities','rule','rule_source','automation','records','net')
        return all(a['op'] in ('rule','activate_rule','pause_rule','pause_family','resume_family','next_scope','unwatch','watch') or a['op'].startswith('net_') for a in acts)
    if 'tool' in choice:return scope=='consult' and choice['tool']==TOOL
    if 'lookup' in choice:
        if choice['lookup']=='capabilities':return bool(choice.get('query'))
        return scope=='reply' and choice['lookup'] in ('inbox','prior_exchange',*dialogue.NAMES)
    allowed={'next_scope'}
    if scope=='reply':allowed.update(('ack_letter','local_reply',*dialogue.OPS))
    return all(a['op'] in allowed for a in acts)
