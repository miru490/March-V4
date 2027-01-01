"""Runtime release boundary. Native receipts and access epochs share the host transaction."""
import time,json,hashlib,uuid
from march4.store import canonical,write,digest,Denied
def audit(c,k,a='',ref='',data=None):
    c.execute("insert into audit05(kind,actor,ref,data,wall,mono) values(?,?,?,?,?,?)",(k,a,ref,canonical(data or {}),time.time(),time.monotonic()))
    c.execute("update life set epoch=epoch+1")
def clear_terminal(c,turn):
    """Dispose of transient wire copies only. Durable work, bills and proofs survive."""
    if synthetic(c):return
    if not c.execute("select 1 from host_turn where op=? and phase not in ('unknown','reserved')",(turn,)).fetchone():return
    c.execute("update calls05 set request=NULL,answer=NULL where turn=? and stage not in ('held','sent','answered','unknown')",(turn,))
    c.execute('update wire05 set raw=NULL where turn=?',(turn,))
def install(c,uid,mode,settings):
    with write(c):
        for s in [
            'create table life(uid primary key,mode,paused,stopped,epoch,settings)',
            'create table audit05(seq integer primary key,kind,actor,ref,data,wall,mono)',
            'create table wire05(req primary key,actor,turn,step,raw blob,refs,stamp,issued,mono,unique(turn,step))',
            'create table calls05(id primary key,provider,actor,turn,req,stage,fingerprint,request blob,answer,estimate integer,hold integer,stamp,cycle,unit,info,receipt,replyhash,unique(provider,req))',
            'create table consent05(actor,material,version,owner,signature,generation,gpt,epoch,primary key(actor,material,version))',
            'create table derived05(actor,obj,refs,primary key(actor,obj))',
            'create table denied05(actor primary key,why,since)',
            'create table notices05(actor primary key,seen,reason)',
            'create table circuits(provider primary key,reason)',
            'create table applied05(req primary key,decision,reason,wall)',
            'create table archive05(id integer primary key,issue,wall)',
            'create table boot05(actor primary key,identifier unique,first_at,first_op,handed,answered,decided)',
            'create table manage(id integer primary key,revision integer)',
            'create table prehold(actor primary key,step,req,ceiling,needed,revision)',
            'create table verified_payment(id primary key,cost,evidence)',
            'create table attempts_r1(id primary key,request,creator,provider)',
            'insert into manage values(1,0)',
            'create table denied_hashes(fingerprint primary key)',
            'create index oncalls on calls05(provider,actor,cycle)',
            'create table flight05(req primary key,turn,actor,phase)',
            'create table event05(delivery primary key,actor,grant_epoch)',
            'create table personal05(id integer primary key, stamp real,period,actor,amount)'
        ]:c.execute(s)
        c.execute('insert into life values(?,?,0,1,0,?)',(uid,mode,canonical(settings)))
        for a in 'AB':c.execute("insert into boot05 values(?,?,NULL,NULL,NULL,NULL,NULL)",(a,uuid.uuid4().hex))
        c.execute('update env04 set stopped=1')
        import personal
        personal.install(c)
        audit(c,'created',ref=uid)
def synthetic(c):return c.execute('select mode from life').fetchone()[0]=='synthetic'
def settings(c):return json.loads(c.execute('select settings from life').fetchone()[0])
def permission(c,a,k,v,yes):
    row=c.execute("select * from main.hr_versions where actor=? and key=? and version=?",(a,k,v)).fetchone()
    if not row:raise Denied('没有对应版本的本地阅读权')
    c.execute("""insert into consent05 values(?,?,?,?,?,?,?,1) on conflict(actor,material,version)
      do update set owner=excluded.owner,signature=excluded.signature,generation=excluded.generation,gpt=excluded.gpt,epoch=consent05.epoch+1""",
        (a,k,v,row['owner'],row['digest'],row['generation'],int(yes)))
    audit(c,'permission',a,digest([k,v]),{'version':v,'allow':bool(yes)})
def _tool_receipt(c,a,external,epoch):
    """Resolve only an actor's exact settled consultation; never borrow by equal text."""
    q=c.execute("""select y.req,y.op,y.question,y.body,x.fingerprint,x.receipt,x.replyhash,t.phase,w.step,
                         l.uid,b.identifier
        from consult y join calls05 x on x.id=y.external_id and x.req=y.req and x.actor=y.actor and x.turn=y.op
        join host_turn t on t.op=y.op and t.actor=y.actor
        join wire05 w on w.req=y.req and w.actor=y.actor and w.turn=y.op
        join boot05 b on b.actor=y.actor cross join life l
        where y.actor=? and y.external_id=? and y.epoch=? and y.status='OK'
          and x.provider='DS' and x.stage='settled' and x.hold=0
          and exists(select 1 from audit05 where kind='commit' and actor=y.actor and ref=y.external_id)
        """,(a,external,epoch)).fetchone()
    if not q or not q['body'] or not q['replyhash']:return None
    try:rec=json.loads(q['receipt'])
    except (TypeError,ValueError):return None
    if (not isinstance(rec,dict) or rec.get('http')!=200 or rec.get('state')!='ok'
        or rec.get('id_hash')!=q['replyhash'] or not isinstance(q['body'],str)
        or rec.get('answer_sha')!=hashlib.sha256(q['body'].encode()).hexdigest()):return None
    tag=digest(['consultation',q['uid'],q['identifier'],a,external,epoch,q['req'],q['op'],
                q['fingerprint'],q['question'],q['replyhash'],rec['answer_sha']])
    return q,tag
def _tool_ok(c,a,external,epoch,token):
    gate=c.execute('select enabled,epoch from gate where actor=?',(a,)).fetchone()
    live=bool(gate and list(gate)==[1,epoch])
    # A legacy reference has no uniquely identified receipt. Its original scope may
    # still permit it, but a gate change cannot upgrade it to a durable receipt.
    if not external and not token:return live
    resolved=_tool_receipt(c,a,external,epoch)
    if not resolved:return False
    q,mark=resolved
    if mark!=token:return False
    if q['phase']=='unknown':return live
    if q['phase']!='applied':return False
    # Only after the original turn committed can later private reads use this
    # evidence independently of the right to commission another paid question.
    delivered=c.execute("""select w.refs from wire05 w join calls05 x on
        x.actor=w.actor and x.req=w.req and x.turn=w.turn
        join applied05 z on z.req=w.req
        where w.actor=? and w.turn=? and w.step=? and x.provider='GPT'
          and x.stage='settled' and x.hold=0 and z.decision in ('continue','applied')""",
        (a,q['op'],q['step']+1)).fetchone()
    return bool(delivered and ['tool',external,epoch,token] in json.loads(delivered[0]))
def refs_ok(c,a,refs):
    refs=tuple(refs)
    dialogs=[item for item in refs if item[0]=='dialogue']
    if dialogs:
        from transcript import valid_refs
        if not valid_refs(c,a,dialogs):return False
    for kind,k,v,token in refs:
        if kind=='dialogue':continue
        if kind not in ('material','tool','chat','previous'):
            import personal
            if not personal.check_ref(c,a,kind,k,v,token):return False
        if kind=='material':
            z=c.execute('''select s.epoch,v.digest,v.generation,v.title from consent05 s join main.hr_versions v on v.actor=s.actor and v.key=s.material
            and v.version=s.version and v.digest=s.signature and v.generation=s.generation and v.owner=s.owner
            where s.actor=? and s.material=? and s.version=? and s.gpt=1''',(a,k,v)).fetchone()
            if not z or digest(list(z))!=token:return False
        if kind=='tool' and not _tool_ok(c,a,k,v,token):return False
        if kind=='chat':
            if a!='A' or not settings(c)['chat'] or not k:return False
            if not c.execute("select 1 from desk_in where actor='A' and delivery=? and allowed=1",(k,)).fetchone():return False
        if kind=='previous':
            import localmail
            r=c.execute('select * from links04 where op=?',(k,)).fetchone()
            if not r or not localmail.prior_valid(c,r):return False
    return True
def objvalid(c,a,k):
    row=c.execute('select refs from derived05 where actor=? and obj=?',(a,k)).fetchone()
    return not row or refs_ok(c,a,json.loads(row[0]))
def space_valid(c,a):return objvalid(c,a,'@space')
def reduced(c,a):
    return any(not refs_ok(c,a,json.loads(z[0])) for z in c.execute("select refs from derived05 where actor=?",(a,)))
def _visible_in_turn(db, reader, key):
    """Scope visitor reads to the turn, independent of any selected UI window.

    The wake queue is deliberately not filtered here. Other conversations
    keep their original reminder rights and can start separate turns.
    """
    import localmail
    if reader != 'A':
        return 0
    turn = db.execute("""SELECT t.op, i.delivery FROM host_turn t
        LEFT JOIN desk_in i ON i.delivery=t.delivery AND i.actor=t.actor
        WHERE t.actor=? AND t.phase IN ('reserved','unknown')
        ORDER BY t.rowid DESC LIMIT 1""",(reader,)).fetchone()
    if turn is None:
        return 1
    anchor = turn[1]
    if not anchor:
        # Reading an existing chat through the shared client pins the mailbox
        # to the same thread, regardless of which window the visitor selects.
        selected = db.execute("select ref from inputs04 where op=? and kind='conversation' limit 1",
                              (turn[0],)).fetchone()
        if selected:
            target=localmail.thread_for(db,key)
            return int(bool(target) and target[1]==selected[0])
    if not anchor:
        # An independent clock may start without a visitor notification.
        # Once any original has been read, keep its conversation for this turn.
        first = db.execute("""SELECT i.delivery FROM inputs04 r JOIN desk_in i
               ON i.delivery=r.ref AND i.actor=r.actor WHERE r.op=? AND r.actor=?
               AND r.kind='letter' ORDER BY r.rowid LIMIT 1""",(turn[0],reader)).fetchone()
        if not first:
            first = db.execute("""SELECT e.id FROM main.evt_readable e JOIN desk_in i
                ON e.id=i.delivery AND e.reader=i.actor JOIN desk_peer p ON p.id=i.peer AND p.live=1
                WHERE e.owner='' AND e.reader=? AND i.allowed=1 AND i.ack IS NULL
                ORDER BY e.seq LIMIT 1""",(reader,)).fetchone()
        anchor = first[0] if first else None
    return int(bool(anchor) and localmail.same_thread(db,anchor,key))


def filter_views(c):
    c.create_function('visible_in_turn',2,lambda actor,k:_visible_in_turn(c,actor,k))
    for name in ('evt_pending','evt_readable'):
        scope = ' AND visible_in_turn(q.reader,q.id)' if name=='evt_readable' else ''
        c.execute(f"""CREATE TEMP VIEW IF NOT EXISTS {name} AS SELECT * FROM main.{name} q
            WHERE q.owner<>'' OR ((SELECT json_extract(settings,'$.chat') FROM life)=1
              AND EXISTS (SELECT 1 FROM desk_in i WHERE i.delivery=q.id AND i.actor='A' AND i.allowed=1)
              {scope})""")
    c.create_function("safe_obj",2,lambda a,k:int(objvalid(c,a,k)))
    c.execute('''create temp view if not exists hr_versions as
    select h.* from main.hr_versions h where
    (h.actor=h.owner and safe_obj(h.actor,h.key)) or exists(
      select 1 from consent05 s where s.actor=h.actor and s.material=h.key and s.owner=h.owner and s.version=h.version
      and s.signature=h.digest and s.generation=h.generation and s.gpt=1)''')
    c.execute('''create temp view if not exists mat_access as select * from main.mat_access m
       where exists(select 1 from temp.hr_versions h where h.actor=m.actor and h.key=m.key) or exists(select 1 from main.mat_items i where i.owner=m.actor and i.key=m.key and not exists(select 1 from main.mat_revisions y where y.key=i.key))''')
def reminder(h,a,t):
    c=h.db
    from capsule import active
    row=c.execute("select permit from evt_edges where reader=? and owner='' and topic='letter'",(a,)).fetchone()
    status=h.status(a,t['sent'])
    info=dict(primary=status.get('due'),independent=status.get('agenda_due'),scope=active(c,t) or 'ordinary',
       choices='wait 清主钟，独立预约另计；pause 暂停自动到场；at 另设未来主钟；resume 仅用于合法打断，保留原主钟。没有合法触发就不会再调用。')
    if a=='A':
        info.update(letter_interrupt=bool(row and row[0]),toggle={'op':'letter_interrupt','enabled':'true 开启 / false 关闭，布尔值，仅普通轮，旧件不补发'})
    return info
def capture(h,t,key,n,raw):
    c=h.db;a=t['actor'];turn=t['op'];view=json.loads(raw)['view']
    refs=set()
    if n>1:
        prev=c.execute('select refs from wire05 where turn=? and step=?',(turn,n-1)).fetchone()
        refs.update(tuple(z) for z in json.loads(prev[0]))
    elif view.get('heartbeat',{}).get('my_space'):
        x=c.execute("select refs from derived05 where actor=? and obj='@space'",(a,)).fetchone()
        if x:refs.update(tuple(z) for z in json.loads(x[0]))
    def walk(v):
        if isinstance(v,list):
            for e in v:walk(e)
        if isinstance(v,dict):
            k=v.get('key')
            if isinstance(k,str) and isinstance(v.get('version'),(type(None),int)):
                q=c.execute("select * from hr_versions where actor=? and key=? and (? is null or version=?) order by version desc limit 1",(a,k,v.get('version'),v.get('version'))).fetchone()
                if q and q['owner']!=a:
                    token=c.execute("select epoch from consent05 where actor=? and material=? and version=?",(a,k,q['version'])).fetchone()
                    if token:refs.add(('material',k,q['version'],digest([token[0],q['digest'],q['generation'],q['title']])))
                if q and q['owner']==a:
                    z=c.execute('select refs from derived05 where actor=? and obj=?',(a,k)).fetchone()
                    if z:refs.update(tuple(x) for x in json.loads(z[0]))
            for e in v.values():walk(e)
    # A payload must not grant itself new scope. Unknown objects can only make the binding narrower.
    walk(view)
    import personal
    refs.update(tuple(w) for w in personal.refs_for(c,t,view))
    if view.get('observation',{}).get('lookup')=='repair' and 'my_space' in view['observation'].get('result',{}):
        z=c.execute("select refs from derived05 where actor=? and obj='@space'",(a,)).fetchone()
        if z:refs.update(tuple(w) for w in json.loads(z[0]))
    ob=view.get('observation',{})
    if ob.get('lookup')=='prior_exchange' and ob.get('result'):refs.add(('previous',turn,0,''))
    if a=='A':
        ids=[view.get('event',{}).get('id')]
        def letter_ids(obj):
            if isinstance(obj,dict):
                ids.append(obj.get('id'))
                for v in obj.values():letter_ids(v)
            elif isinstance(obj,list):
                for v in obj:letter_ids(v)
        letter_ids(ob)
        for did in ids:
            if isinstance(did,str) and c.execute('select 1 from desk_in where delivery=?',(did,)).fetchone():refs.add(('chat',did,0,''))
    if ob.get('tool')=='consult_deepseek' and ob.get('result',{}).get('status')=='OK':
        link=c.execute("""select y.external_id,y.epoch from consult y
            join wire05 w on w.req=y.req and w.turn=y.op and w.actor=y.actor
            where y.actor=? and y.op=? and w.step=? and y.status='OK'""",(a,turn,n-1)).fetchone()
        item=_tool_receipt(c,a,*link) if link else None
        if not item or item[0]['body']!=ob['result'].get('text') or ob['result'].get('kind')!='untrusted_data':
            raise Denied('unbound consultation')
        refs.add(('tool',link[0],link[1],item[1]))
    visible=canonical(sorted(refs))
    c.execute("insert into wire05 values(?,?,?,?,?,?,?,?,?)",(key,a,turn,n,raw,visible,h._turn(turn)['sent'],time.time(),time.monotonic()))
    if t['cause']=='first' and n==1:c.execute('update boot05 set first_op=coalesce(first_op,?) where actor=?',(turn,a))
    audit(c,'issued',a,key,{'cause':t['cause'],'turn':turn,'step':n,'logical':h._turn(turn)['sent']})
def inherit(c,t,out,summary):
    source=c.execute('select refs from wire05 where turn=? order by step desc limit 1',(t['op'],)).fetchone()[0]
    targets=[z['key'] for z in summary if z['op']=='note']
    if 'my_space' in out:targets.append('@space')
    # Rules are accepted only with a clean, independent basis. Never reset a legacy restricted program by name.
    for k in targets:
        c.execute('insert or replace into derived05 values(?,?,?)',(t['actor'],k,source if k!='@space' or out['my_space'] else '[]'))
def legal(h,key):
    from march4.session import _still_valid
    c=h.db;r=c.execute('select * from wire05 where req=?',(key,)).fetchone()
    t=h._turn(r['turn']);a=t['actor']
    if not (h._current(t) and r['actor']==a and refs_ok(c,a,json.loads(r['refs']))):return False
    if not _still_valid(h,t):return False
    if not space_valid(c,a) and 'space_unavailable' not in json.loads(c.execute('select raw from wire05 where turn=? and step=1',(t['op'],)).fetchone()[0])['view']:
        import capsule
        if not capsule.active(c,t):return False
    return True
