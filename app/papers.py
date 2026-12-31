"""Personal text drafts. Opaque IDs, opt-in adaptation and proof of the exact editable range."""
import json,uuid,time
from march4.store import canonical,digest,Denied,Unavailable
import letterguard
NAMES=('drafts',)
OPS=('draft','edit_draft','draft_adapt','shelve_draft','delete_draft')
KINDS=('draft',)
PAGE=320
def install(c):
    c.execute("""create table drafts11(seq integer primary key,actor text,id text unique,version integer,adapt integer,epoch integer,state text,created integer)""")
    c.execute("""create table pages11(id text,version integer,actor text,title text,body text,signature text,
        source text,source_version integer,basis text,origin text,posted integer,primary key(id,version))""")
    c.execute("create index draft_list11 on drafts11(actor,seq)")
    c.execute("""create table seen_page11(reader text,origin text,frame text primary key,id text,version integer,offset integer,extent integer,signature text)""")
def guide():
    return dict(save={'op':'draft','text':'自己的片段'},optional='可选 title、adapt 布尔值，默认无标题、只存不改。不必命名、归类或约时。目录按新到旧，仅显示中性编号与状态。',
        read={'lookup':'drafts','id':'目录里的 id','version':'数字，可省略取当前版','offset':'从 0 开始，续页用 next'},
        patch={'op':'edit_draft','id':'所读原稿','version':'所读当前版','start':'全文字符位置','erase':'删除字符数','insert':'局部替换文本','as_copy':True},
        rights='同轮先读拟改片段。只改已完整看见的范围，余下由宿主保留。as_copy=false 给本件加版本，true 另存。对自己可见的只读原稿，edit_draft 可另加 allow_once=true 授权这一次本人改作，未授权部分不变。draft_adapt 加 id,version,enabled 可开关。shelve_draft 同样字段可放下、取回。delete_draft 加 id,version 删除本件，旧备份仍可能保留。',
        purpose='仅本人保存与查看。训练、他人展示和转发都未授权。查 records 取办理号。失权来源的旧稿不重放。文字每次至多 6144 字节，受整帧约束。默认每页 320 字，可用 limit 选 1 至 2048。')
def discover(c,t):return dict(drafts='只需结束动作 {"op":"draft","text":"片段"} 即可留无名稿，另加 adapt=true 表示允许自己改作。查 drafts 取回和续做。')
def validate(q):
    from personal import exact,uid,integer
    if 'id' in q:
        exact(q,'lookup id','version offset limit');uid(q['id'])
        if 'version' in q:integer(q['version'],1)
        integer(q.get('offset',0))
        integer(q.get('limit',PAGE),1,2048)
    else:
        exact(q,'lookup','before')
        if 'before' in q:integer(q['before'],1)
def text(x,empty=False,cap=6144):
    if type(x)!=str or len(x.encode())>cap or not (empty or x.strip()):raise ValueError('size')
    letterguard.precheck(x)
def validate_action(x):
    from personal import exact,integer,uid,enabled
    k=x['op']
    if k=='draft':
        exact(x,'op text','title adapt');text(x['text']);enabled(x.get('adapt',False))
        text(x.get('title',''),True,120);return
    if k=='edit_draft':
        exact(x,'op id version start erase insert as_copy','allow_once')
        enabled(x.get('allow_once',False))
        integer(x['start']);integer(x['erase'],0,2048);text(x['insert'],True);enabled(x['as_copy'])
        if not (x['insert'] or x['erase']):raise ValueError('empty edit')
    elif k=='delete_draft':exact(x,'op id version')
    else:exact(x,'op id version enabled');enabled(x['enabled'])
    uid(x['id']);integer(x['version'],1)
def head(c,a,k):
    return c.execute("select * from drafts11 where actor=? and id=? and state<>'deleted'",(a,k)).fetchone()
def find(c,a,k,ver=None):
    h=head(c,a,k)
    if not h:return None
    return c.execute('select * from pages11 where actor=? and id=? and version=?',(a,k,ver or h['version'])).fetchone()
def signature(p):return digest([p['actor'],p['id'],p['version'],p['title'],p['body'],p['basis']])
def ref_ok(c,a,kind,k,v,token):
    h=head(c,a,k)
    p=find(c,a,k,v)
    return bool(p and p['signature']==signature(p) and digest([h['epoch'],p['signature']])==token)
def visible(c,a,p):
    from personal import ok
    return p and p['signature']==signature(p) and ok(c,a,json.loads(p['basis']))
def card(x):
    return dict(id=x['id'],index=x['seq'],version=x['version'],adapt=bool(x['adapt']),state=x['state'],created=x['created'])
def read(h,t,q):
    c=h.db;a=t['actor']
    if 'id' not in q:
        found=[]
        for row in c.execute("select * from drafts11 where actor=? and state<>'deleted' and seq<? order by seq desc",(a,q.get('before',2**63-1))):
            if visible(c,a,find(c,a,row['id'])):found.append(card(row))
            if len(found)>12:break
        return dict(items=found[:12],next=found[11]['index'] if len(found)>12 else None,guide=guide())
    k=q['id'];x=head(c,a,k);p=find(c,a,k,q.get('version'))
    if not visible(c,a,p):raise Unavailable()
    start=q.get('offset',0);total=len(p['body'])
    if start>=total:raise Unavailable()
    end=min(start+q.get('limit',PAGE),total)
    return dict(card(x),version=p['version'],current=x['version'],offset=start,extent=end,next=end if end<total else None,
        complete=start==0 and end==total,total=total,title=p['title'],text=p['body'][start:end],read='仅显示本段。未显示部分由宿主保留。',rights={'retain':True,'adapt':bool(x['adapt']),'train':False,'show_others':False,'forward':False})
def references(c,t,n,v):
    if 'text' not in v:return []
    x=head(c,t['actor'],v['id']);p=find(c,t['actor'],v['id'],v['version'])
    return json.loads(p['basis'])+[['draft',v['id'],v['version'],digest([x['epoch'],p['signature']])]]
def delivered(c,t,k):
    raw=c.execute("select raw from wire05 where req=? and turn=? and actor=?",(k,t['op'],t['actor'])).fetchone()
    if not raw or not raw[0]:return
    ob=json.loads(raw[0])['view'].get('observation',{})
    view=ob.get('result',{})
    if ob.get('lookup')=='drafts' and 'text' in view:
        c.execute('insert or ignore into seen_page11 values(?,?,?,?,?,?,?,?)',(t['actor'],t['op'],k,view['id'],view['version'],view['offset'],view['extent'],digest(view['text'])))
def validate_batch(c,t,config,out):
    from personal import proof
    actions=out.get('actions',[])
    ids=[x['id'] for x in actions if x['op'] in OPS and 'id' in x]
    if len(set(ids))!=len(ids):return 'conflicting_edits'
    writes=[x for x in actions if x['op'] in ('draft','edit_draft','note','rule','plan','revise_plan')]
    # An explicit whole-space clear carries no new content. The host still
    # requires a complete heartbeat for this operation.
    # A private note or appointment retains the complete source restrictions;
    # neither publishes or mutates the selected draft.
    writes=[x for x in writes if x['op'] not in ('note','plan','revise_plan')]
    if out.get('my_space') or writes:
        for tag,k,ver,token in proof(c,t):
            if tag!='draft':continue
            x=head(c,t['actor'],k)
            if not x:return 'adapt_denied'
            if x['adapt']:continue
            # This is an owner-only, one-edit choice. It cannot turn on future
            # rights, cover a second document, or authorize another output.
            if out.get('my_space') or len(writes)!=1:return 'adapt_denied'
            patch=writes[0]
            if (patch['op']!='edit_draft' or patch['id']!=k or patch['version']!=ver
                    or patch.get('allow_once') is not True):return 'adapt_denied'
    return None
def save(c,t,k,ver,title,body,source,sv,refs):
    from personal import require
    # Retain an explicit resource bound on this immutable revision, without
    # limiting the number of revisions or counting unrelated directory entries.
    require(body.strip() and len(body.encode())<=1048576 and len(canonical(refs).encode())<=262144,'draft limit')
    letterguard.precheck(body)
    data=dict(actor=t['actor'],id=k,version=ver,title=title,body=body,basis=canonical(refs))
    c.execute('insert into pages11 values(?,?,?,?,?,?,?,?,?,?,?)',(k,ver,t['actor'],title,body,signature(data),source,sv,data['basis'],t['op'],t['sent']))
def fresh(c,t,title,body,adapt,source,sv,refs):
    k=uuid.uuid4().hex
    c.execute("insert into drafts11(actor,id,version,adapt,epoch,state,created) values(?,?,1,?,1,'open',?)",(t['actor'],k,int(adapt),t['sent']))
    save(c,t,k,1,title,body,source,sv,refs)
    return k
def apply(h,t,x):
    from personal import proof,require,receipt,observations
    c=h.db;a=t['actor'];refs=proof(c,t);action=x['op']
    if action=='draft':
        k=fresh(c,t,x.get('title',''),x['text'],x.get('adapt',False),None,None,refs)
        receipt(c,t,'draft',k,1,action,refs=refs);return
    k=x['id'];ver=x['version'];headrow=head(c,a,k);p=find(c,a,k,ver)
    require(headrow and headrow['version']==ver and visible(c,a,p),'stale draft')
    seen=False
    for view in observations(c,t):
        ob=view.get('observation',{})
        if ob.get('lookup')=='drafts' and 'result' in ob:
            data=ob['result']
            seen|=any(z['id']==k and z['version']==ver for z in data.get('items',[data]))
    require(seen,'select from current directory')
    if action=='edit_draft':
        lo=x['start'];hi=lo+x['erase']
        require((headrow['adapt'] or x.get('allow_once') is True) and headrow['state']=='open','not editable')
        proofrow=c.execute("select * from seen_page11 where origin=? and reader=? and id=? and version=? and offset<=? and extent>=? limit 1",(t['op'],a,k,ver,lo,hi)).fetchone()
        require(proofrow and hi<=len(p['body']) and proofrow['signature']==digest(p['body'][proofrow['offset']:proofrow['extent']]),'unseen part')
        body=p['body'][:lo]+x['insert']+p['body'][hi:]
        if x['as_copy']:
            k=fresh(c,t,p['title'],body,False,k,ver,refs);ver=1
        else:
            # Keep inherited material and transfer references, never create a self-reference.
            refs=[r for r in refs if not (r[0]=='draft' and r[1]==k)]
            save(c,t,k,ver+1,p['title'],body,k,ver,refs)
            require(c.execute('update drafts11 set version=version+1 where id=? and actor=? and version=?',(k,a,ver)).rowcount==1)
            ver+=1
    elif action=='draft_adapt':
        c.execute("update drafts11 set adapt=?,epoch=epoch+case when adapt=1 then 1 else 0 end where actor=? and id=? and adapt<>?",(int(x['enabled']),a,k,int(x['enabled'])))
    elif action=='shelve_draft':
        c.execute('update drafts11 set state=? where actor=? and id=?',('shelved' if x['enabled'] else 'open',a,k))
    elif action=='delete_draft':
        c.execute("update drafts11 set state='deleted',adapt=0,epoch=epoch+1 where actor=? and id=?",(a,k))
    else:raise Denied()
    receipt(c,t,'draft',k,ver,action,refs=refs)
