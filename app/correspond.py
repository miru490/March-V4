"""Opt-in local, addressed short exchanges. No mail from or to a visitor, no alarm."""
import time,json,uuid
from march4.store import digest,canonical,Denied,Unavailable
from march4 import controls
import letterguard
NAMES=('contacts','direct')
OPS=('receive_direct','send_direct','answer_direct','decline_direct','withdraw_direct')
KINDS=('port','short','process_view')
MAX_BODY_BYTES=6144
def install(c):
    c.execute("""create table ports11(actor text primary key,identity text,port text unique,edition integer,until integer,active integer)""")
    c.execute("""create table direct11(id text primary key,author text,recipient text,principal text,target text,
        outgoing text,incoming text,edition integer,purpose text,body text,original text unique,posted integer,until integer,
        state text,origin text unique)""")
    c.execute("""create table contact_log11(seq integer primary key,who text,stage text,ref text,op text,frame text,
        logical integer,wall real,proof text,unique(who,stage,ref,op,frame))""")
    c.execute('create index by_recipient11 on direct11(recipient,posted)')
    c.execute('create table direct_floor11(one integer primary key,second integer)')
    c.execute('insert into direct_floor11 values(1,0)')
def number(c):
    return c.execute('select second from direct_floor11 where one=1').fetchone()[0]
def tick(c,n):
    if n>number(c) and (c.execute('select 1 from ports11 where active=1 and until>? limit 1',(number(c),)).fetchone() or c.execute('select 1 from hr_process where until>? limit 1',(number(c),)).fetchone()):
        c.execute('update direct_floor11 set second=max(second,?) where one=1',(n,))
def when(c):
    v=number(c)
    # Test clocks cannot leak into connected dispatch.
    if c.execute('select mode from life').fetchone()[0]!='synthetic':v=max(v,int(time.time()))
    return v
def stamp(h,t):
    from personal import require
    n=controls.sample_time(h,t)
    require(n is not None and n>=number(h.db),'clock rollback')
    h.db.execute('update direct_floor11 set second=max(second,?) where one=1',(n,))
    return n
def log(c,t,stage,ref,frame='',proof=None):
    c.execute("insert or ignore into contact_log11(who,stage,ref,op,frame,logical,wall,proof) values(?,?,?,?,?,?,?,?)",
        (t['actor'],stage,ref,t['op'],frame,number(c),time.time(),canonical(proof or {})))
def guide():
    return dict(lookup='contacts',purpose='short',opening={'op':'receive_direct','enabled':True,'until':'自行指定未来 Unix 整秒，可随时撤销'},
        send={'op':'send_direct','target':'对方 identity','port':'其当期 port','purpose':'short','body':f'本人拟写，最多 {MAX_BODY_BYTES} UTF-8 字节，受本帧总容量约束'},
        read='先查 direct 目录，再按 id 取一件。仅同轮读过原文后可 answer_direct，字段同 send_direct 加 original=原件 id。每件限回原人一次，可继续答复新回信。加 sent=true 可查本人已发送的有效原件。无需回复。',
        exit='可选 decline_direct 加 id、withdraw_direct 加 id，或 receive_direct 只带 enabled=false。换许可会使旧件与旧引用失效。',
        boundary='双方都开放才可发。仅限短句，随时可撤，双方各自时钟，不触发提醒。只有不含其他资料的当轮能发。个人区不为空可在 at 时选择 next_scope 的 contact。')
def discover(c,t):return dict(contacts='查看内部定向短句的对象与许可。可不接收。',direct='只在已有机会中按号取件，未读不能以原号回复。')
def validate(q):
    from personal import exact,integer,uid
    if q['lookup']=='contacts':exact(q,'lookup');return
    exact(q,'lookup','id before sent')
    if 'id' in q:uid(q['id']);exact(q,'lookup id','sent')
    if 'before' in q:integer(q['before'],1)
    if 'sent' in q and q['sent'] is not True:raise ValueError('sent')
def validate_action(x):
    from personal import exact,integer,uid,enabled,word
    k=x['op']
    if k=='receive_direct':
        if enabled(x.get('enabled')):
            exact(x,'op enabled until');integer(x['until'],1,253402300799)
        else:exact(x,'op enabled')
    elif k in ('withdraw_direct','decline_direct'):exact(x,'op id');uid(x['id'])
    else:
        exact(x,'op target port purpose body'+(' original' if k=='answer_direct' else ''))
        uid(x['target']);uid(x['port']);word(x['body'],MAX_BODY_BYTES);letterguard.precheck(x['body'])
        if k=='answer_direct':uid(x['original'])
        if x['purpose']!='short':raise ValueError('no forwarding')
def ident(c,a):
    row=c.execute('select identifier from boot05 join host_actor using(actor) where actor=? and granted=1',(a,)).fetchone()
    return row[0] if row else None
def port(c,a):
    x=c.execute('select * from ports11 where actor=?',(a,)).fetchone()
    if x and x['active'] and x['until']>when(c) and x['identity']==ident(c,a):return x
def linked(c,a,b):
    return a!=b and bool(ident(c,a) and ident(c,b) and controls.known(c,a,b) and controls.known(c,b,a))
def data(c,key):return c.execute('select rowid as position,* from direct11 where id=?',(key,)).fetchone()
def _valid_item(c,r,a):
    if not r or a not in (r['author'],r['recipient']) or r['state']!='open' or r['purpose']!='short' or r['until']<=when(c):return False
    p=port(c,r['author']);q=port(c,r['recipient'])
    if not (p and q and linked(c,r['author'],r['recipient']) and (p['identity'],q['identity'],p['port'],q['port'],q['edition'])==(r['principal'],r['target'],r['outgoing'],r['incoming'],r['edition'])):return False
    return True
def exists(c,r,a):
    # Parent positions strictly decrease. A withdrawal anywhere in a reply
    # chain invalidates its descendants without recursion or replay.
    while _valid_item(c,r,a):
        if not r['original']:return True
        old=data(c,r['original'])
        if not old or old['position']>=r['position'] or old['recipient']!=r['author'] or old['author']!=r['recipient']:return False
        r=old
    return False
def status(c,a,peer):
    dest=port(c,peer);own=port(c,a)
    return dict(name=peer,identity=ident(c,peer),purpose='short',port=dest['port'] if dest else None,
        edition=dest['edition'] if dest else None,until=dest['until'] if dest else None,can_send=bool(dest and own))
def read(h,t,q):
    c=h.db;a=t['actor'];n=stamp(h,t)
    if q['lookup']=='contacts':
        own=port(c,a)
        peers=[status(c,a,b) for b, in c.execute('select source from hr_links where reader=? order by source',(a,)) if linked(c,a,b)]
        return dict(me=ident(c,a),open_until=own['until'] if own else None,peers=peers,guide=guide())
    if 'id' in q:
        r=data(c,q['id'])
        sent=bool(q.get('sent'))
        if not (exists(c,r,a) and r['author' if sent else 'recipient']==a):raise Unavailable()
        if sent:
            return dict(id=r['id'],sent=True,target=r['target'],purpose=r['purpose'],posted=r['posted'],
                until=r['until'],original=r['original'],text=r['body'],can_answer=False)
        return dict(id=r['id'],sender=r['principal'],port=r['outgoing'],purpose=r['purpose'],received=r['posted'],until=r['until'],
          original=r['original'],text=r['body'],can_answer=not c.execute('select 1 from direct11 where original=?',(r['id'],)).fetchone())
    role='author' if q.get('sent') else 'recipient'
    items=[]
    for r in c.execute('select rowid as position,* from direct11 where '+role+'=? and rowid<? and state=? order by rowid desc',(a,q.get('before',2**63-1),'open')):
        if exists(c,r,a):
            items.append(dict(id=r['id'],index=r['position'],posted=r['posted'],original=r['original']))
            if len(items)>12:break
    return dict(items=items[:12],before=items[11]['index'] if len(items)>12 else None,sent=bool(q.get('sent')),lookup='direct',open='id 取一件原文。sent=true 查已发送目录。')
def token(r):return digest([r['principal'],r['target'],r['incoming'],r['outgoing'],r['purpose'],r['body'],r['until']])
def references(c,t,n,v):
    if n=='contacts':return [['port',z['name'],z['edition'],z['port']] for z in v['peers'] if z['port']]
    ret=[]
    for obj in v.get('items',[v]):
        r=data(c,obj['id'])
        if r:ret.append(['short',r['id'],r['edition'],token(r)])
    return ret
def grant_only(c,t,actions):
    # A narrow technical fact. No text, raw record, process output or general publication.
    from personal import safe_context
    if len(actions)!=1 or actions[0]['op']!='open_process':return False
    x=actions[0]
    if not safe_context(c,t,{'contacts','budget'}) or x['scope']!='pending_result':return False
    if x['until']<=t['sent']:return False
    return linked(c,t['actor'],x['peer']) and bool(c.execute("select 1 from contact_log11 where stage='discover' and who=? and op=? and ref=?",(t['actor'],t['op'],ident(c,x['peer']))).fetchone())
def process_basis(c,a,peer):
    row=c.execute("select start,until from hr_process where reader=? and source=?",(a,peer)).fetchone()
    if row and linked(c,a,peer) and row['start']<=when(c)<row['until']:
        return ['process_view',peer,row['until'],digest([ident(c,a),ident(c,peer),row['start'],row['until']])]
def ref_ok(c,a,kind,k,v,proof):
    if kind=='process_view':return process_basis(c,a,k)==[kind,k,v,proof]
    if kind=='port':
        p=port(c,k)
        return bool(p and p['edition']==v and p['port']==proof and linked(c,a,k))
    r=data(c,k)
    return bool(exists(c,r,a) and r['edition']==v and token(r)==proof)
def delivered(c,t,k):
    w=c.execute("select raw from wire05 where req=? and turn=? and actor=?",(k,t['op'],t['actor'])).fetchone()
    if not w or not w[0]:return
    ob=json.loads(w[0])['view'].get('observation',{})
    n=ob.get('lookup');v=ob.get('result')
    if not v:return
    if n=='contacts':
        for z in v['peers']:log(c,t,'discover',z['identity'],k,dict(edition=z['edition'],available=z['can_send']))
    if n=='direct':
        if 'text' in v:log(c,t,'sent_read' if v.get('sent') else 'read',v['id'],k,dict(text_sha=digest(v['text'])))
        elif not v['sent']:
            for r in v['items']:log(c,t,'listed',r['id'],k)
def validate_batch(c,t,config,out):
    from personal import observations,safe_context
    acts=[x for x in out.get('actions',[]) if x['op'] in OPS]
    if not acts:return None
    if len(acts)!=1:return 'ambiguous_recipient'
    x=acts[0]
    if x['op'] not in ('send_direct','answer_direct'):return None
    if not safe_context(c,t,{'contacts','direct','desk_help','capabilities','budget'}):return 'private_input'
    contents=[v['observation']['result'] for v in observations(c,t) if v.get('observation',{}).get('lookup')=='direct' and 'text' in v['observation'].get('result',{})]
    if x['op']=='answer_direct':
        if len(contents)!=1 or contents[0]['id']!=x['original'] or not contents[0]['can_answer']:return 'unread_or_unrelated'
    elif contents:return 'no_forward'
    return None
def apply(h,t,x):
    from personal import require,receipt
    c=h.db;a=t['actor'];n=stamp(h,t);k=x['op']
    if k=='receive_direct':
        old=c.execute('select edition from ports11 where actor=?',(a,)).fetchone()
        version=old[0]+1 if old else 1
        until=x.get('until',n)
        require(not x['enabled'] or n<until)
        key=uuid.uuid4().hex
        c.execute('insert or replace into ports11 values(?,?,?,?,?,?)',(a,ident(c,a),key,version,until,int(x['enabled'])))
        log(c,t,'open' if x['enabled'] else 'close',key,proof=dict(edition=version,until=until))
        receipt(c,t,'port',key,version,k,refs=[]);return
    if k in ('withdraw_direct','decline_direct'):
        r=data(c,x['id'])
        require(r and r['state']=='open' and a==r['author' if k=='withdraw_direct' else 'recipient'])
        require(any(z.get('observation',{}).get('lookup')=='direct' and any(y.get('id')==r['id'] for y in z['observation'].get('result',{}).get('items',[z['observation'].get('result',{})])) for z in __import__('personal').observations(c,t)))
        c.execute('update direct11 set state=? where id=?',(k,r['id']))
        log(c,t,k,r['id']);return
    target=c.execute('select actor from boot05 where identifier=?',(x['target'],)).fetchone()
    require(target and linked(c,a,target[0]))
    b=target[0];p=port(c,a);q=port(c,b)
    require(p and q and q['port']==x['port'] and q['identity']==x['target'])
    # No lifetime counter. One new addressed item per successful turn,
    # uniquely bound to the originating turn and to one parent if replying.
    if k=='send_direct':
        require(c.execute("select 1 from contact_log11 where stage='discover' and who=? and ref=? and op=? and json_extract(proof,'$.edition')=?",(a,x['target'],t['op'],q['edition'])).fetchone())
    else:
        r=data(c,x['original'])
        require(exists(c,r,a) and r['recipient']==a and r['author']==b)
        require(not c.execute("select 1 from direct11 where original=?",(x['original'],)).fetchone())
        require(c.execute("select 1 from contact_log11 where who=? and op=? and stage='read' and ref=? and json_extract(proof,'$.text_sha')=?",(a,t['op'],r['id'],digest(r['body']))).fetchone())
    key=uuid.uuid4().hex
    c.execute("insert into direct11 values(?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?)",
        (key,a,b,p['identity'],q['identity'],p['port'],q['port'],q['edition'],'short',x['body'],x.get('original'),n,min(p['until'],q['until']),t['op']))
    log(c,t,'reply' if x.get('original') else 'send',key,proof=dict(original=x.get('original'),recipient=b))
    require(exists(c,data(c,key),b))
    log(c,t,'readable',key,proof=dict(reader=b))
    receipt(c,t,'sent',key,q['edition'],k,refs=[['short',key,q['edition'],token(data(c,key))]])
