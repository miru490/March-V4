"""The ordinary personal surface. Called inside the same march/2 transactions.
No knowledge of developer paths, secrets, hosts on the internet or the archive file.
"""
import json,re,uuid,time,math
from march4.store import canonical,digest,Denied,Unavailable,Conflict

from release import EDITION, GPT_MODEL
import automata
import correspond
import papers
import tinygraph
import resources,tempo,dialogue
EXTENSIONS=(automata,correspond,papers,tinygraph,resources,tempo,dialogue)
PRIVATE_QUERIES={'shelf','records','desk_help'}
NAMES=tuple(sorted(PRIVATE_QUERIES))+tuple(k for ext in EXTENSIONS for k in ext.NAMES)
OPS={k:ext for ext in EXTENSIONS for k in ext.OPS}
BLOCKED={'commission','share','keep_copy','limit_share','set_condition'}
def install(c):
    c.execute("create table edition11 (one integer primary key check(one=1), edition text, born real)")
    c.execute("insert into edition11 values(1,?,?)",(EDITION,time.time()))
    c.execute("create table receipts11 (seq integer primary key,actor text,origin text,topic text,id text,ver integer,action text,outcome text,wall real,basis text)")
    c.execute("create index mine11 on receipts11(actor,seq)")
    for ext in EXTENSIONS:ext.install(c)

def integer(x,lo=0,hi=2**53):
    if type(x) is not int or not lo<=x<=hi:raise ValueError('range')
    return x
def word(x,cap=64):
    if type(x) is not str or not x.strip() or len(x.encode())>cap:raise ValueError('text')
    return x
def uid(x):
    if type(x) is not str or not re.fullmatch('[0-9a-f]{32}',x):raise ValueError('identifier')
    return x
def enabled(x):
    if type(x) is not bool:raise ValueError('boolean')
    return x
def exact(x,required,optional=''):
    r=set(required.split())
    if not r<=x.keys() or set(x)-r-set(optional.split()):raise ValueError('unexpected fields')
def require(ok,reason='unavailable'):
    if not ok:raise Denied(reason)
def proof(c,t):
    r=c.execute("select refs from wire05 where turn=? order by step desc limit 1",(t['op'],)).fetchone()
    return json.loads(r[0]) if r else []
def observations(c,t):
    # Only inputs from this precise opportunity, delivered, matched and answered, current data checked separately.
    for row in c.execute("""select w.raw,w.step,w.req from wire05 w join calls05 x on x.req=w.req and x.actor=w.actor and x.turn=w.turn
        where w.turn=? and w.actor=? and x.provider='GPT' and x.stage in ('settled','answered') and w.raw is not null order by w.step""",(t['op'],t['actor'])):
        yield json.loads(row['raw'])['view']
def safe_context(c,t,allowed):
    seen=False
    for v in observations(c,t):
        seen=True
        if 'heartbeat' in v:
            if v['heartbeat']['my_space'] or set(v)-{'heartbeat','orientation','space_view','scope'}:return False
            if v.get('space_view','empty')!='empty':return False
        else:
            ob=v.get('observation',{})
            if ob.get('lookup')=='budget' and 'result' in ob:continue
            if 'result' not in ob or ob.get('lookup',ob.get('tool')) not in allowed:return False
            if ob.get('lookup')=='capabilities' and ob['result'].get('programs'):return False
            if ob.get('lookup')=='automation' and (ob['result'].get('items') or ob['result'].get('pending')):return False
    return seen
def receipt(c,t,kind,ident,version,action,outcome='done',refs=None):
    c.execute("insert into receipts11(actor,origin,topic,id,ver,action,outcome,wall,basis) values(?,?,?,?,?,?,?,?,?)",
        (t['actor'],t['op'],kind,ident,version,action,outcome,time.time(),canonical(proof(c,t) if refs is None else refs)))
def ok(c,a,refs):
    import authority
    return authority.refs_ok(c,a,refs)
def validate(q):
    name=q['lookup']
    if name=='desk_help':exact(q,'lookup')
    elif name=='records':
        exact(q,'lookup','before')
        if 'before' in q:integer(q['before'],1)
    elif name=='shelf':
        exact(q,'lookup','card after')
        if 'card' in q:
            uid(q['card']);exact(q,'lookup card')
        if 'after' in q:integer(q['after'])
    else:
        for ext in EXTENSIONS:
            if name in ext.NAMES:return ext.validate(q)
        raise ValueError('unknown lookup')
def action(a):
    OPS[a['op']].validate_action(a)

def helpdesk(c,t,model=GPT_MODEL):
    import authority
    a=t['actor']
    result=dict(model=model,route='禁网合成' if authority.synthetic(c) else '获准输入交给本机配置的主模型服务。store=false 不等于服务商不留存。',
        entry='入口只说明可选做法。拒用时仍可查材料、记事、约时、等待或暂停。',
        access={'catalog':'含获准标题，可能把同轮输出与整页来源关联。segment 用原键、版本。','shelf':'先只列无正文无标题的中性卡号，再用 card 单独看一个标题。只读这一版时仅依赖该项。','records':'查本人办理结果。失权条目只留状态。','repair':'核个人区显示与权限。受限时保留原件，不可整写。已投影可用 project 的 keys=null 回到下一次完整心跳。'},
        visible=dict(external_titles=c.execute("select count(*) from hr_versions where actor=? and owner<>?",(a,a)).fetchone()[0],private_mail='访客会话仅 A' if a=='A' else '无日常访客入口'),
        outbound='可选 DeepSeek 只接独立明确问题。主模型会收到本次获准的工具资料。内部短笺只在指定两人之间，隐私内容不能转发。',
        storage='工作库按人隔离，保留原件、版本、操作、查询、预约和计费。合成离线库留全帧。在线结清整轮后清理临时组包和回答。未完或故障现场可能保留。管理员能接触本机文件。',
        retention='历史归档仅写入精选元数据，队列最多 256。本人和工具无读取入口。归档写入异常会暂停，已登记的历史缺口保留警告。停止后另做快照才有一致备份，旧副本会保留当时内容。删除不承诺擦除已有副本。',
        decisions='结束动作与预约同批。未获 applied 不算写入。wait 不新增时点，pause 暂停。无机会不等于拒绝。按主钟另开一轮时可用 next_scope 限制本轮用途。',
        optional={})
    for ext in EXTENSIONS:result['optional'].update(ext.discover(c,t))
    return result
def library(c,t,q):
    # Enumeration conveys no titles, raw keys, text or hashes. One selected card is separately authorized.
    a=t['actor'];ident=c.execute('select identifier from boot05 where actor=?',(a,)).fetchone()[0]
    data=[]
    for row in c.execute("""select v.key,v.version,v.title,v.owner,s.epoch from hr_versions v join consent05 s
        on s.actor=v.actor and s.material=v.key and s.version=v.version where v.actor=? and v.owner<>? and s.gpt=1
        order by s.rowid""",(a,a)):
        card=digest(['shelf',ident,row['key'],row['version'],row['epoch']])[:32]
        if q.get('card')==card:
            return dict(card=card,key=row['key'],title=row['title'],version=row['version'],next_read='segment')
        data.append(dict(card=card))
    if 'card' in q:raise Unavailable()
    after=q.get('after',0)
    return dict(items=data[after:after+12],next=after+12 if after+12<len(data) else None,
                open_one={'lookup':'shelf','card':'从 items 选一个卡号'},read_by='按返回的 key 和 version 查询 segment。只有所开卡片展示标题。')
def receipts(c,t,q):
    a=t['actor'];rows=[]
    for x in c.execute("""select seq,topic,id,ver,action,outcome,wall,basis from receipts11 where actor=? and seq<? order by seq desc limit 13""",(a,q.get('before',2**63-1))):
        r=dict(x)
        if not ok(c,a,json.loads(r.pop('basis'))):r=dict(seq=r['seq'],outcome='restricted')
        rows.append(r)
    return dict(records=rows[:12],before=rows[11]['seq'] if len(rows)>12 else None,
        batches=[dict(x) for x in c.execute("""select t.phase,t.reason,t.cause,t.sent,c.mode as accepted,c.due
        from host_turn t left join host_change c on c.origin=t.op and t.actor=c.actor
        where t.actor=? and t.op<>? and t.phase in ('invalid','late','applied') order by t.rowid desc limit 8""",(a,t['op']))])
def read(h,t,q):
    n=q['lookup'];c=h.db
    if n=='desk_help':return helpdesk(c,t,getattr(h,'active_model',GPT_MODEL))
    if n=='shelf':return library(c,t,q)
    if n=='records':return receipts(c,t,q)
    for ext in EXTENSIONS:
        if n in ext.NAMES:return ext.read(h,t,q)
    raise Unavailable()
def refs_for(c,t,view):
    ob=view.get('observation',{});v=ob.get('result');n=ob.get('lookup',ob.get('tool'))
    if not v:return []
    sources=[]
    if n=='agenda':sources.extend(tempo.plan_refs(c,t['actor'],v))
    if n in ('process','context'):
        for z in (v if n=='process' else v.get('process',[])):
            ref=correspond.process_basis(c,t['actor'],z.get('source'))
            if ref:sources.append(ref)
    if n in ('inbox','results','context'):
        groups=[v] if n!='context' else [v.get('inbox',[]),v.get('results',[])]
        for group in groups:
            if type(group) is list:
                for x in group:
                    if not isinstance(x,dict):continue
                    ref=automata.eventref(c,t['actor'],x.get('id',x.get('delivery')))
                    if ref:sources.append(ref)
    if n=='records':
        for rec in v.get('records',()):
            if rec.get('outcome')=='restricted':continue
            row=c.execute('select basis from receipts11 where seq=? and actor=?',(rec['seq'],t['actor'])).fetchone()
            if row:sources.extend(json.loads(row[0]))
    for ext in EXTENSIONS:
        if n in ext.NAMES or n in getattr(ext,'TOOLS',()):sources.extend(ext.references(c,t,n,v))
    return sources
def check_ref(c,a,kind,k,v,token):
    for ext in EXTENSIONS:
        if kind in ext.KINDS:return ext.ref_ok(c,a,kind,k,v,token)
    return False
def restrict_legacy(c,t,config,out):
    from march4 import work
    actions=out.get('actions',[])
    import authority
    for x in actions:
        k=x['op']
        if k in BLOCKED or k in work.FIELDS or 'when' in x:return 'not_connected'
        if k=='rule':
            clean=safe_context(c,t,{'self','status','desk_help','capabilities','trial','run','rule','rule_source','automation'})
            # Personal code may be based on the owner's ordinary, independent working material.
            # Charged or grant-derived data cannot flow into the unlabelled rule engine.
            if proof(c,t):return 'clean_context_required'
            if not clean and not tempo.personal_only(c,t):return 'clean_context_required'
    for ext in EXTENSIONS:
        reason=ext.validate_batch(c,t,config,out)
        if reason:return reason
    return None
def apply(h,t,x):
    return OPS[x['op']].apply(h,t,x)
def information(db,actor):
    import authority
    count=db.execute('select count(*) from mat_access where actor=?',(actor,)).fetchone()[0]
    return {'space': '可读' if authority.space_valid(db,actor) else '来源许可有变化，保留旧内容，禁止整写。请从已授权原件另存新笔记，旧来源不随重新授权复活。',
      'visible_count':count,'own_records':{'lookup':'records'},'originals_page':{'lookup':'catalog','limit':16},
      'separate':{'lookup':'shelf'},'full_heartbeat':{'op':'project','keys':None}}
def helpitem(q):
    if q in dialogue.NAMES:return dialogue.guide()
    if q=='net':return tinygraph.guide()
    if q=='drafts':return papers.guide()
    if q=='contacts':return dict(correspond.guide(),process_grant='仅技术状态。在只查 contacts 的干净轮次可单独 open_process，peer 填所见 name，scope=pending_result，until 填未来整秒，可提前关闭。不授权消息内容。')
    if q=='automation':return automata.helpitem()
    return dict(lookup=q,details={'lookup':'desk_help'},usage='先省略其他字段查看可用条目与示例。')
def trim(v,*,chat=False):
    from march4 import work
    for k in ('work_options','conditions','predicates'):v.pop(k,None)
    if 'next_scope' in v:v['next_scope']['use']='only with mode=at, future personal clock, no private space, limited to the chosen purpose'
    for k in (*BLOCKED,*work.FIELDS):v.get('actions',{}).pop(k,None)
    v['queries']=[s for s in v['queries'] if s not in ('work','sharing')]
    if not chat:
        v['queries']=[q for q in v['queries'] if q not in dialogue.NAMES]
    else:
        v['actions'].update(chat_open=['body','title?'],chat_send=['thread','body','reply_to?'])
    v['personal']={'lookup':'desk_help','optional':[q for q in NAMES if chat or q not in dialogue.NAMES],'not_offered':'条件计划、长期委托、跨人作品授权不接单'}
    return v
