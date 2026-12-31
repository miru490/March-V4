"""Local opt-in scalar experiments. Immutable topology + NET40 residual readout snapshots.
No input discovery outside the two explicitly supplied bounded coordinates.
"""
import json,time,uuid,math
from march4 import controls
from march4.store import canonical,digest,Denied,Unavailable
from net_mesh import Mesh
from net_updater import Residual,method
NAMES=('net',)
OPS=('net_create','net_limits','net_train','net_enable','net_edit','net_select','net_discard','net_feedback')
KINDS=()
TOOLS=('predict',)
UPDATERS=('ordinary','rms')
DEFAULTS=dict(feedback_seconds=600,max_nodes=6,max_edits=4)
# Keep complete graph snapshots and their readout inspectable in a single
# ordinary frame. These are technical bounds, independent of actor choices.
RANGES=dict(feedback_seconds=(1,31536000),max_nodes=(2,24),max_edits=(1,16))
NODE_CAP=RANGES['max_nodes'][1]
def install_preferences(c):
    c.execute("""create table if not exists net_preferences11(
        actor text primary key references net11(actor),feedback_seconds integer not null,
        max_nodes integer not null,max_edits integer not null,origin text not null)""")
def checked_preferences(values):
    for key,value in values.items():
        lo,hi=RANGES[key]
        if type(value) is not int or not lo<=value<=hi:raise ValueError('network preference out of range')
    return values
def preferences(c,a):
    # Older snapshots have no preference table or row. Reads must not alter them.
    if c.execute("select 1 from sqlite_master where type='table' and name='net_preferences11'").fetchone():
        row=c.execute("select feedback_seconds,max_nodes,max_edits from net_preferences11 where actor=?",(a,)).fetchone()
        if row:return checked_preferences(dict(row))
    return DEFAULTS.copy()
def set_preferences(c,t,x):
    limits=preferences(c,t['actor'])
    limits.update({k:x[k] for k in RANGES if k in x})
    checked_preferences(limits)
    install_preferences(c)
    c.execute("""insert into net_preferences11(actor,feedback_seconds,max_nodes,max_edits,origin)
        values(?,?,?,?,?) on conflict(actor) do update set
        feedback_seconds=excluded.feedback_seconds,max_nodes=excluded.max_nodes,
        max_edits=excluded.max_edits,origin=excluded.origin""",
        (t['actor'],limits['feedback_seconds'],limits['max_nodes'],limits['max_edits'],t['op']))
def install(c):
    c.execute('''create table net11(actor text primary key,network text unique,enabled integer,learning integer,
        active integer,epoch integer,created integer)''')
    c.execute('''create table net_versions11(actor text,version integer,network text,parent integer,reason text,action text,
        state text,sha text,origin text,discarded integer,primary key(actor,version))''')
    c.execute('''create table predictions11(seq integer primary key,id text unique,actor text,network text,version integer,
        epoch integer,train integer,permitted integer,issued integer,expires integer,origin text,request text unique,source text,
        inputs text,hidden text,base real,value real,signature text)''')
    c.execute('''create table feedback11(prediction text primary key,actor text,answer integer,basis text,origin text unique,
        old_version integer,new_version integer,old_sha text,new_sha text,applied integer)''')
    c.execute('create index predictions_by_actor11 on predictions11(actor,seq)')
    install_preferences(c)
def guide():
    return dict(create={'op':'net_create'},read={'lookup':'net'},choose={'lookup':'net','version':'所列版本'},
        use={'tool':'predict','version':'先查 net 得到版本号','values':{'x':0.4,'y':-0.2}},
        meaning='x、y 是你明确提供的两个无量纲数，范围 -1 至 1，可自行约定含义。输出是二元数值试算，无预设任务或建议。工具只在本机运行，主模型可以看到返回。',
        access='可完全不用。只能用独立数字，不接材料、信件、私人区、暗库或另一人的记录。个人区有内容时可用 next_scope 的 bench 自选时点。只保留本人试算与读回，禁止展示给他人或转发。',
        switches='结束动作 net_train 或 net_enable，字段 enabled 为布尔值。停用同时停学，重新启用默认停学。已保存参数和旧版本不会因此消失，已有备份仍留存。每批至多一项网络操作。',
        label='先显式开 net_train，再试算。只在本人核实独立观察值时可提交 net_feedback，prediction 填实际试算 id，label 为整数 0 或 1，basis 填 observed。缺答、采纳或模型输出不是标签。仅当时有效的当前版可学，须在原票 expires 前交回，成功后另存新版本。',
        limits=dict(action={'op':'net_limits',**DEFAULTS},ranges=RANGES,
          meaning='建网时可选，已有网络用 net_limits 单独调整。可只改其中一项。feedback_seconds 只影响以后发出的预测。max_nodes 和 max_edits 分别限制今后每次编辑的节点数和改动数。旧版本可读、可退回，训练开关不变。'),
        edit={'op':'net_edit','base':'查看过的版本号','changes':[{'op':'split','node':'节点号'},{'op':'edge','node':'节点号','column':'x','open':False,'value':0}],'updater':'rms'},
        options='可用 split、prune 及 edge。开边需设 value，关边为 0。updater 可选 ordinary 动量或 rms 平方梯度。net_edit 另存副本，默认重置读出层。仅换更新器且 changes=[] 时可明确加 keep_weights=true 复制同构权重，不继承动量、计数或学习许可。原版不动。',
        selection='net_select 和 net_discard 加 version，先查看目标版。可选择保存的旧版或放弃非当前副本，切换后须重新同意训练。使用 next_before 作为 before 继续查版本。查 ticket 可重看本人单笔试算。')
def discover(c,t):
    return dict(net='本机可选小网。先查 net，可不用、创建、查看参数、试算、反馈、改图、换件或停用。期限和编辑容量可自选。不会自动学习。')
def validate(q):
    from personal import uid,integer,exact
    exact(q,'lookup','version before ticket')
    if len(q)>2:raise ValueError('selector')
    if 'ticket' in q:uid(q['ticket'])
    for k in ('before','version'):
        if k in q:integer(q[k],1)
def vector(values):
    if type(values) is not dict or set(values)!={'x','y'}:raise ValueError('two coordinates required')
    v=[values[s] for s in ('x','y')]
    if not all(type(x) in (float,int) and math.isfinite(x) and abs(x)<=1 for x in v):raise ValueError('input range')
    return v
def validate_predict(q):
    from personal import integer,exact
    exact(q,'tool values version');integer(q['version'],1);vector(q['values'])
def validate_action(x):
    from personal import integer,exact,uid,enabled,word
    k=x['op']
    if k in ('net_create','net_limits'):
        exact(x,'op',' '.join(RANGES))
        if k=='net_limits' and len(x)==1:raise ValueError('choose a preference')
        checked_preferences({key:x[key] for key in RANGES if key in x})
    elif k in ('net_train','net_enable'):exact(x,'op enabled');enabled(x['enabled'])
    elif k in ('net_select','net_discard'):exact(x,'op version');integer(x['version'],1)
    elif k=='net_feedback':
        exact(x,'op prediction label basis');uid(x['prediction']);integer(x['label'],0,1)
        if x['basis']!='observed':raise ValueError('independent observed result required')
    elif k=='net_edit':
        exact(x,'op base changes','updater keep_weights');integer(x['base'],1)
        if 'updater' in x:word(x['updater'])
        if 'keep_weights' in x:enabled(x['keep_weights'])
        if type(x['changes'])!=list or len(x['changes'])>RANGES['max_edits'][1]:raise ValueError('capacity')
        for act in x['changes']:
            if type(act)!=dict:raise ValueError('data only')
            if act.get('op') in ('split','prune'):exact(act,'op node')
            elif act.get('op')=='edge':
                exact(act,'op node column open value');enabled(act['open'])
                if act['column'] not in ('x','y') or type(act['value']) not in (int,float) or abs(act['value'])>3:raise ValueError('edge')
            else:raise ValueError('invalid change')
            integer(act['node'])
def slot(c,a):
    return c.execute('select * from net11 where actor=?',(a,)).fetchone()
def doc(c,a,v):
    return c.execute('select * from net_versions11 where actor=? and version=? and discarded=0',(a,v)).fetchone()
def columns(mesh):return ['h'+str(i) for i in mesh.ids]
def state(m,r,comp):
    return dict(graph=m.state(),readout=r.state(),updater=comp)
def restore(c,a,v):
    row=doc(c,a,v);u=slot(c,a)
    if not row or not u or row['network']!=u['network']:raise Unavailable('no version')
    try:
        packet=json.loads(row['state'])
        if digest([u['network'],v,packet])!=row['sha']:raise ValueError()
        m=Mesh.restore(packet['graph']);r=Residual.restore(packet['readout']);comp=packet['updater']
        if comp not in UPDATERS or r.rule!=method(comp) or r.columns!=columns(m) or m.columns!=['x','y'] or len(m.ids)>NODE_CAP or digest(state(m,r,comp))!=digest(packet):raise ValueError()
        return m,r,comp
    except (KeyError,TypeError,AttributeError,IndexError,OverflowError,RecursionError,ValueError) as ex:raise Unavailable('damaged graph') from ex
def save(c,t,parent,action,m,r,comp):
    from personal import require,receipt
    a=t['actor'];network=slot(c,a)['network']
    v=c.execute("select coalesce(max(version),0)+1 from net_versions11 where actor=?",(a,)).fetchone()[0]
    require(1<=len(m.ids)<=NODE_CAP and all(any(mask) for mask in m.mask))
    packet=state(m,r,comp);mark=digest([network,v,packet])
    c.execute("insert into net_versions11 values(?,?,?,?,?,?,?,?,?,0)",(a,v,network,parent,action['op'],canonical(action),canonical(packet),mark,t['op']))
    restore(c,a,v)
    receipt(c,t,'net',network,v,action['op'],refs=[])
    return v,mark
def valid_input(c,t):
    from personal import safe_context,proof
    return not proof(c,t) and safe_context(c,t,{'net','desk_help','self','status','budget','capabilities','predict'})
def viewed(c,t,ver):
    from personal import observations
    for v in observations(c,t):
        o=v.get('observation',{})
        if o.get('lookup')=='net' and o.get('result',{}).get('selected',{}).get('version')==ver:return True
    return False
def still(c,t,token):
    from personal import observations
    for v in observations(c,t):
        o=v.get('observation',{});x=o.get('result',{})
        if o.get('tool')=='predict' and x.get('id')==token:return True
        if o.get('lookup')=='net' and (x.get('last') or {}).get('id')==token:return True
    return False
def public(r):
    return dict(id=r['id'],version=r['version'],inputs=json.loads(r['inputs']),hidden=json.loads(r['hidden']),base=r['base'],
       value=r['value'],issued=r['issued'],expires=r['expires'],train_at_issue=bool(r['train']),address=r['source'])
def ticket_hash(r):
    return digest([r[k] for k in ('id','actor','network','version','epoch','train','permitted','issued','expires','origin','request','source','inputs','hidden','base','value')])
def fit_view(c,t,value):
    """Bound presentation, never truncate stored weights or mutate the version."""
    from march4.wire import encode
    config=c.execute('select limits from session_turn where turn=?',(t['op'],)).fetchone()
    limit=json.loads(config[0])['input_bytes']
    def fits():
        return len(encode({'observation':{'lookup':'net','result':value}}))<=limit
    if fits():return value
    value['guide']={'lookup':'capabilities','query':'net'}
    while not fits() and len(value['versions'])>1:
        value['versions'].pop()
        value['next_before']=value['versions'][-1]['version']
    if not fits() and 'selected' in value:
        selected=value['selected']
        selected['readout']={k:selected['readout'][k] for k in ('weight','updates','rule')}
        selected['optimizer_details_omitted']=True
    if not fits() and 'selected' in value:
        selected=value['selected']
        for field in ('W','V'):selected.pop(field,None)
        selected['matrix_details_omitted']=True
    return value
def read(h,t,q):
    c=h.db;a=t['actor'];u=slot(c,a)
    if not u:return dict(created=False,available=True,learning=False,limits=DEFAULTS.copy(),guide=guide())
    v=q.get('version',u['active'])
    versions=[dict(x) for x in c.execute("select version,parent,reason,discarded from net_versions11 where actor=? and version<? order by version desc limit 13",(a,q.get('before',2**53)))]
    val=dict(created=True,network=u['network'],enabled=bool(u['enabled']),learning=bool(u['learning']),active=u['active'],limits=preferences(c,a),
        versions=versions[:12],next_before=versions[11]['version'] if len(versions)>12 else None,
        trained=c.execute('select count(*) from feedback11 where actor=?',(a,)).fetchone()[0],
        access=dict(read=True,retain=True,train=bool(u['learning']),display='self',forward=False),
        structure='内置两个归一化输入、tanh 节点和 sigmoid 输出。读出层可学。节点号与连边、部件可在副本修改。预测不代替决定。',
        formula='z_i=tanh(W_i·[x,y]+bias_i), base=V·z+b, output=sigmoid(base+readout·z)。每次手动试算占一个工具位。')
    if doc(c,a,v):
        try:
            m,r,comp=restore(c,a,v)
            stored=doc(c,a,v)
            action=json.loads(stored['action'])
            if not isinstance(action,dict):raise Unavailable('invalid version metadata')
            val['selected']=dict(version=v,summary=stored['sha'],layout=m.architecture(),W=m.W,V=m.V,updater=comp,
                parent=stored['parent'],copied_weights=action.get('keep_weights') is True,
                readout=r.state(),meaning='x 和 y 为个人当次提供的两个无量纲数。W 和 V 的最后一个元素为偏置。')
        except (Unavailable,ValueError,TypeError,RecursionError):val['issue']='损坏版本已隔离，可选择其他已核实版本或停用。'
    if 'ticket' in q:
        row=c.execute('select * from predictions11 where actor=? and id=?',(a,q['ticket'])).fetchone()
        if not row:raise Unavailable()
    else:row=c.execute('select * from predictions11 where actor=? order by seq desc limit 1',(a,)).fetchone()
    if row and row['signature']==ticket_hash(row):
        val['last']=public(row)
        past=c.execute("select new_version from feedback11 where prediction=? and actor=?",(row['id'],a)).fetchone()
        val['last']['learned_version']=past[0] if past else None
    val['guide']=guide()
    return fit_view(c,t,val)
def references(c,t,n,v):return []
def pin(c,a,q):
    u=slot(c,a);p=doc(c,a,q['version'])
    return [u['network'],u['epoch'],p['sha']] if u and u['enabled'] and p else []
def predict(h,t,k,q,binding):
    from personal import require
    c=h.db;a=t['actor'];v=q['version'];u=slot(c,a)
    if not valid_input(c,t):return {'status':'SOURCE_DENIED'}
    if not binding or not u or pin(c,a,q)!=binding or not viewed(c,t,v):return {'status':'DISABLED'}
    if c.execute('select 1 from predictions11 where request=?',(k,)).fetchone():return {'status':'ALREADY_RECORDED'}
    try:m,r,comp=restore(c,a,v)
    except Unavailable:return {'status':'DAMAGED'}
    n=controls.sample_time(h,t)
    if n is None:return {'status':'STALE'}
    values=vector(q['values']);_,base,hidden=m.forward(values);value=r.issue(base,hidden)
    require(math.isfinite(value) and 0<value<1)
    row=dict(id=uuid.uuid4().hex,actor=a,network=u['network'],version=v,epoch=u['epoch'],train=int(bool(u['learning'] and u['active']==v)),
        permitted=1,issued=n,expires=n+preferences(c,a)['feedback_seconds'],origin=t['op'],request=k,source=binding[2],inputs=canonical(values),hidden=canonical(hidden),base=base,value=value)
    c.execute("""insert into predictions11(id,actor,network,version,epoch,train,permitted,issued,expires,origin,request,source,inputs,hidden,base,value,signature)
       values(:id,:actor,:network,:version,:epoch,:train,:permitted,:issued,:expires,:origin,:request,:source,:inputs,:hidden,:base,:value,:signature)""",dict(row,signature=ticket_hash(row)))
    return dict(status='CALCULATED',**public(row))
def validate_batch(c,t,config,out):
    batch=[x for x in out.get('actions',[]) if x['op'] in OPS]
    if not batch:return None
    if len(batch)>1:return 'one_network_change'
    x=batch[0];k=x['op'];a=t['actor']
    if k in ('net_enable','net_train') and not x['enabled']:return None
    if not valid_input(c,t):return 'private_input'
    if k=='net_edit':
        if x.get('updater','ordinary') not in UPDATERS:return 'incompatible_component'
        if x.get('keep_weights') and (x['changes'] or 'updater' not in x):return 'incompatible_component'
        if not viewed(c,t,x['base']):return 'unseen_version'
    if k in ('net_select','net_discard') and not viewed(c,t,x['version']):return 'unseen_version'
    if k=='net_feedback':
        u=slot(c,a)
        r=c.execute('select * from predictions11 where actor=? and id=?',(a,x['prediction'])).fetchone()
        if not r or not still(c,t,x['prediction']):return 'no_prediction'
        if c.execute('select 1 from feedback11 where prediction=?',(r['id'],)).fetchone():return 'already_learned'
        if not r['train'] or not u['enabled'] or not u['learning']:return 'learning_disabled'
        if u['active']!=r['version'] or u['network']!=r['network'] or u['epoch']!=r['epoch']:return 'different_version_or_grant'
        if t['sent']>=r['expires']:return 'feedback_expired'
    return None
def apply(h,t,x):
    from personal import require,receipt
    c=h.db;a=t['actor'];u=slot(c,a);k=x['op']
    if k=='net_create':
        require(not u)
        net=uuid.uuid4().hex
        c.execute("insert into net11 values(?,?,1,0,1,1,?)",(a,net,t['sent']))
        set_preferences(c,t,x)
        m=Mesh(['x','y'],2,int(net[:16],16))
        save(c,t,None,x,m,Residual(columns(m),method('ordinary')),'ordinary')
        return
    require(u)
    if k=='net_limits':
        set_preferences(c,t,x)
    elif k=='net_enable':
        c.execute("update net11 set enabled=?,learning=0,epoch=epoch+1 where actor=? and enabled<>?",(int(x['enabled']),a,int(x['enabled'])))
    elif k=='net_train':
        require(not x['enabled'] or u['enabled'])
        if x['enabled']:restore(c,a,u['active'])
        c.execute("update net11 set learning=?,epoch=epoch+1 where actor=? and learning<>?",(int(x['enabled']),a,int(x['enabled'])))
    elif k=='net_select':
        v=x['version'];restore(c,a,v)
        c.execute("update net11 set active=?,epoch=epoch+1,learning=0 where actor=?",(v,a))
    elif k=='net_discard':
        require(x['version']!=u['active'] and doc(c,a,x['version']))
        c.execute("update net_versions11 set discarded=1 where actor=? and version=?",(a,x['version']))
    elif k=='net_edit':
        require(u['enabled'])
        m,r,comp=restore(c,a,x['base'])
        changed=x.get('updater',comp)
        limits=preferences(c,a)
        require(len(x['changes'])<=limits['max_edits'])
        require(changed in UPDATERS and (x['changes'] or changed!=comp))
        keep=x.get('keep_weights',False)
        require(not keep or (not x['changes'] and changed!=comp and columns(m)==r.columns))
        for act in x['changes']:
            m=m.edited(act,expected=m.ticket())
            require(1<=len(m.ids)<=NODE_CAP)
        require(len(m.ids)<=limits['max_nodes'])
        r=Residual(columns(m),method(changed)) if x['changes'] else r.changed(method(changed),keep=keep)
        save(c,t,x['base'],x,m,r,changed);return
    elif k=='net_feedback':
        q=c.execute('select * from predictions11 where actor=? and id=?',(a,x['prediction'])).fetchone()
        n=controls.sample_time(h,t)
        require(q and u['enabled'] and u['learning'] and q['train'] and q['permitted'] and q['network']==u['network']
            and q['epoch']==u['epoch'] and q['version']==u['active'] and n is not None and q['issued']<=n<q['expires']
            and q['signature']==ticket_hash(q) and q['source']==doc(c,a,q['version'])['sha'])
        require(not c.execute('select 1 from feedback11 where prediction=?',(q['id'],)).fetchone())
        m,r,comp=restore(c,a,q['version'])
        _,base,hidden=m.forward(json.loads(q['inputs']))
        require(json.loads(q['hidden'])==hidden and base==q['base'] and r.issue(base,hidden)==q['value'])
        require(r.feed(base,hidden,q['value'],x['label']))
        v,mark=save(c,t,q['version'],x,m,r,comp)
        c.execute("insert into feedback11 values(?,?,?,?,?,?,?,?,?,?)",(q['id'],a,x['label'],x['basis'],t['op'],q['version'],v,q['source'],mark,n))
        c.execute('update net11 set active=?,epoch=epoch+1 where actor=?',(v,a));return
    else:raise Denied()
    receipt(c,t,'net',u['network'],x.get('version',u['active']),k,refs=[])
