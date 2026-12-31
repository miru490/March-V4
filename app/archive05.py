"""Profile binding, versions and stopped, verified recovery. No automatic profile on open."""
from bridge import *
from contextlib import closing
from march4.store import open_db,open_existing,write,Denied,Conflict,digest
from march4 import archive
import capsule as cap, authority as au,localmail
from release import live_registry, check_profile, demo_home
def require(v,s):
    if not v:raise ValueError(s)
def atom(p,x):
    f=p.with_name('.'+uuid.uuid4().hex)
    put(f,x)
    for _ in range(12):
        try:os.replace(f,p);return
        except PermissionError:time.sleep(.02)
    raise OSError('本地记录暂时不可写')
def registry(test=None):
    return Path(test).resolve()/'registry' if test else live_registry()
def defaults(synthetic=False):
    return dict(chat=synthetic,background=synthetic,accepted=synthetic,cycle='day',utc=8,funding='shared',units=None,letter=[],tools=[],catalog={'A':[],'B':[]},prices_confirmed=synthetic,
        GPT=dict(currency='USD',capA=0.,capB=0.,limit=0 if not synthetic else 2000,split=50,rpm=60,concurrency=1,upper=0,price_in=8.,price_out=40.,price_cache=.4,price_write=10.),
        DS=dict(currency='CNY',limit=0 if not synthetic else 100,split=50,rpm=20,concurrency=1,upper=0,price_in=2.,price_out=8.,price_cache=.04,price_write=2.))
def validate(s):
    import math
    if s.get('funding')!='shared':
        require(type(s['units'])==int and 1<=s['units']<=1000000,'旧档计量设置不兼容')
    require(s['accepted'] and s['prices_confirmed'],'须确认允许的范围与费用上限')
    require(s['cycle'] in ('day','month') and -12<=s['utc']<=14,'请核对周期和时区')
    require(type(s['background'])==bool and type(s['chat'])==bool,'请明确选择关窗与私聊范围')
    for p in ['GPT','DS']:
        b=s[p]
        require(b['currency'] in (['USD'] if p=='GPT' else ['CNY','USD']),'币种无效')
        require(0<b['split']<100 and 1<=b['rpm']<=600 and b['concurrency']==1,'份额、频率或并发无效')
        for k in ['limit','upper','price_in','price_out','price_write','price_cache']:
            require(math.isfinite(b[k]) and 0<=b[k]<=1000000,'金额超出范围')
        if p=='GPT' or s['tools']:
            require(b['price_in']>0 and b['price_out']>0 and b['limit']>0,'启用的服务须有明确可核的总额和计价')
            if s.get('funding')=='shared':
                require(b['upper']==0 and not b.get('capA') and not b.get('capB'),'本版按实际组包自动预留，无须指定单笔金额')
                continue
            floor=b['price_out']*(2048 if p=='GPT' else 1024)/1e6
            require(b['upper']>=floor,f'{p} 仅输出至少需 {floor:.6f} {b["currency"]}。请核对单价及每笔上界，另留输入余量。')
            for individual in ('capA','capB'):
                limit=b.get(individual,0.)
                require(math.isfinite(limit) and (limit==0 or floor<=limit<=b['upper']),f'{p} 个人单次限额不足。仅输出至少需 {floor:.6f}，个人限制不能超过全局单笔上界。')
            require(b['limit']*min(b['split'],100-b['split'])/100>=b['upper'],'两人份额须各能覆盖单次预留')
def readlife(c):
    v=dict(c.execute('select * from life').fetchone());v['settings']=json.loads(v['settings']);return v
def pending(c):
    import resources
    return allrows(c,"select id,provider,actor,req,stage,hold from calls05 where stage in ('sent','unknown','answered','held') or hold>0 order by rowid")+resources.return_reservations(c)
def inspect(d):
    d=Path(d).resolve()
    require((d/'working.db').is_file() and (d/'profile.json').is_file(),'档案不完整，保留原件')
    info=rd(d/'profile.json')
    check_profile(info)
    with closing(sqlite3.connect((d/'working.db').as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row;v=readlife(c)
        require(info['uid']==v['uid'] and info['mode']==v['mode'],'身份绑定不符')
        require(c.execute('select count(*) from boot05').fetchone()[0]==2,'缺少个人绑定')
        return dict(uid=v['uid'],mode=v['mode'],path=str(d),epoch=v['epoch'],paused=v['paused'],pending=len(pending(c)),backup=info['backup'])
def mutable(d):
    info=rd(d/'profile.json')
    check_profile(info)
    require(Path(info['home']).resolve()==d.resolve(),'副本仅供只读核查')
    home=Path(info['registry'])
    require(info['release']==RUN,'旧版本只读，请先核对版本与停派见证')
    require(info.get('identity')==('formal' if info['mode']=='live' else 'synthetic'),'身份类型不明')
    with closing(sqlite3.connect((d/'working.db').resolve().as_uri()+'?mode=ro',uri=True)) as checkdb:
        row=checkdb.execute('select l.uid,l.mode,e.edition,l.epoch from life l,edition11 e').fetchone()
        require(row and row[:3]==(info['uid'],info['mode'],CFG['extension']),'库版本或档案号不一致')
        require(row[3]>=rd(home/'binding.json').get('high',0),'旧备份不可接管')
    require((info['mode']=='live')==(home==registry()),'登记空间不匹配')
    require(rd(home/'binding.json')['uid']==info['uid'] and rd(home/'current.json')['uid']==info['uid'] and
            Path(rd(home/'current.json')['path']).resolve()==d.resolve(),'请从原登记位置核对并找回')
    require(not (d/'RECOVERY').exists(),'恢复未完成，请先核对')
    return info
def find(base):
    try:
        ptr=rd(base/'current.json')
        d=Path(ptr['path']);mutable(d);inspect(d);return d
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):return None
def reconnect(base,d):
    d=Path(d).resolve();status=inspect(d)
    require((status['mode']=='live')==(base.resolve()==registry().resolve()),'登记空间不匹配')
    prior=rd(base/'binding.json')
    require(status['uid']==prior['uid'] and str(d)==prior['path'] and Path(rd(d/'profile.json')['registry'])==base,'不能改绑旧档或另一身份')
    require(status['epoch']>=prior.get('high',0),'早期快照不可接管')
    atom(base/'current.json',prior)
    return d
def config(d):
    with closing(open_existing(d/'working.db',readonly=True)) as c:
        return _form(c)
def _form(c):
    r=c.execute('select l.settings,m.revision from life l,manage m where m.id=1').fetchone()
    return dict(json.loads(r[0]),_revision=r[1])
def fresh(c,revision):
    require(revision is not None and c.execute('update manage set revision=revision+1 where id=1 and revision=?',(revision,)).rowcount==1,'另一窗口已更新，请刷新后核对。未提交的信件草稿保留。')

def letter(c):
    return c.execute('''select r.key,r.version,r.body from opening04 o join mat_revisions r on r.key=o.material
        order by r.version desc limit 1''').fetchone()
def publish(c,peer,body,who):
    letterguard.precheck(body)
    require(isinstance(body,str) and body.strip() and len(body)<=6000 and len(body.encode())<=18000,'初始信须为 1 至 6000 字且不超过 18000 字节')
    require(set(who)<=set('AB'),'接收人错误')
    dept=Materials(c,'来信人');prior=letter(c)
    if not prior:
        k='opening-'+uuid.uuid4().hex
        ver=dept.create(k,'写给三月的信',body,'初始信')
        c.execute('insert into opening04 values(1,?,?)',(k,peer))
    else:
        k=prior[0]
        require(prior[2]!=body,'正文未变，更改权限请用授权页')
        ver=dept.revise(k,prior[1],body)
        for a in 'AB':dept.revoke(k,a)
    for a in 'AB':
        dept.grant(k,a,version=ver)
        au.permission(c,a,k,ver,a in who)
    au.audit(c,'publish_letter',ref=digest([k,ver]),data={'version':ver,'gpt':who})
    return ver
def replace_letter(d,text,allowed,*,expected):
    mutable(d)
    with closing(open_existing(d/'working.db')) as c,write(c):
        fresh(c,expected)
        v=publish(c,localmail.visitor(c,d),text,allowed)
        s=au.settings(c);s['letter']=list(allowed)
        c.execute('update life set settings=?',(canonical(s),))
        invalidate(d)
        return v
def canonical(o):return enc(o).decode()
def phase(name,base):pass
def activate(base,d,backup,s,*,mode,confirmed,body='',order=('A','B'),transport=None):
    validate(s)
    letterguard.precheck(body)
    require(mode in ('synthetic','live') and confirmed==('启用正式生活' if mode=='live' else '合成验收'),'尚未确认')
    for value,label in [(d,'生活档案'),(backup,'独立备份')]:
        require(str(value).strip() and Path(value).is_absolute(),f'请在「开始」页为「{label}」选择保存位置或填入完整路径。')
    require(not body or (body.strip() and len(body)<=6000 and len(body.encode())<=18000),'请核对草稿')
    require(s.get('funding')=='shared','请使用新版预算设置')
    base=base.resolve();d=Path(d).resolve();backup=Path(backup).resolve()
    require((mode=='live')==(base==registry().resolve()),'登记空间不符')
    require(d!=backup and not d.is_relative_to(backup) and not backup.is_relative_to(d) and all(not x.is_relative_to(D.parent) for x in (d,backup)),'档案和备份请分开存放，并位于程序外')
    require(transport is None,'错误传输')
    base.mkdir(parents=True,exist_ok=True)
    with exclusive(base/'identity.lock'):
        require(not any((base/k).exists() for k in ['binding.json','current.json','creating.json']),'已有档案或未完成的准备，请先找回')
        require(not d.exists() and set(order)==set('AB') and len(order)==2,'目标目录须未使用')
        ident=dict(uid=uuid.uuid4().hex,path=str(d),mode=mode,high=0)
        backup.mkdir(parents=True,exist_ok=True)
        recipe=dict(release=RUN,uid=ident['uid'],settings=s,root=str(base),backup=str(backup),ident=ident,body=body,order=order,transport=transport,visitor=uuid.uuid4().hex)
        atom(base/'creating.json',dict(recipe=recipe,checksum=digest(recipe)))
        phase('intent',base)
        return _continue(base,mode)
def continue_creation(base,expected_mode):
    with exclusive(base/'identity.lock'):
        return _continue(base,expected_mode)
def _continue(base,mode):
    target=base/'creating.json'
    item=rd(target);plan=item['recipe']
    require(digest(plan)==item['checksum'] and Path(plan['root'])==base and plan['ident']['mode']==mode and
        (mode=='live')==(base==registry().resolve()) and mode in ('live','synthetic') and plan.get('release')==RUN and plan.get('transport') is None,'准备内容不一致，请保留原件')
    d=Path(plan['ident']['path']);s=plan['settings'];validate(s);letterguard.precheck(plan['body'])
    uid=plan['uid'];ident=plan['ident'];require(uid==ident['uid'] and not (base/'current.json').exists(),'身份不确定')
    if d.exists():
        require((d/'creating.id').exists() and (d/'creating.id').read_text()==item['checksum'],'目标归属不明，拒绝接管')
    else:
        d.mkdir(parents=True);put(d/'creating.id',item['checksum'].encode())
    with Host(d/'working.db') as host:
        c=host.db
        with write(c):
            if not c.execute("select 1 from sqlite_master where name='life'").fetchone():
                require(not c.execute('select 1 from host_actor').fetchone(),'未认领的注册记录')
                host.found(units=None if s.get('funding')=='shared' else s['units'],order=tuple(plan['order']))
                cap.install(c,mode);localmail.install(c);au.install(c,uid,mode,s)
                materials=Materials(c,'窗台')
                for obj in PAGES:
                    k=obj['key'];v=materials.create(k,obj['title'],obj['text'],'设计说明' if k.startswith('s-') else '合成观察')
                    for a in 'AB':
                        materials.grant(k,a,version=v);au.permission(c,a,k,v,k in s['catalog'][a])
                for a in 'AB':cap.setright(c,a,a in s['tools'])
                denied=rd(D/'never.json')
                require(type(denied) is list and all(type(k) is str and re.fullmatch('[0-9a-f]{64}',k) for k in denied),'请求指纹清单无效')
                c.executemany('insert or ignore into denied_hashes values(?)',[(k,) for k in denied])
                c.execute('insert into desk_peer values(?,1)',(plan['visitor'],))
                # The fixed demo subscribes before the first visitor can post.
                # Never grant an interrupt on behalf of a live profile.
                if mode=='synthetic' and base==registry(demo_home()):
                    from march4.events import Events
                    Events(c,'A').set_letters_interrupt(True)
                if plan['body']:publish(c,plan['visitor'],plan['body'],s['letter'])
            life=readlife(c)
            require(life['uid']==uid and life['mode']==mode and life['stopped'] and life['settings']==s and
                c.execute('select count(*) from boot05').fetchone()[0]==2 and not c.execute('select 1 from host_turn').fetchone() and
                list(c.execute('select id from desk_peer'))[0][0]==plan['visitor'],'档案证据冲突，保持停派')
            ll=letter(c)
            require((not plan['body'] and not ll) or (ll and ll[1]==1 and ll[2]==plan['body']),'初始信版本不一致')
    phase('created',base)
    profile=dict(uid=uid,mode=mode,backup=plan['backup'],home=str(d),registry=str(base),release=RUN,
        identity='formal' if mode=='live' else 'synthetic',transport=plan['transport'] or ('live' if mode=='live' else 'offline'))
    for k,v in [('visitor.id',plan['visitor'].encode()),('profile.json',enc(profile))]:
        if not (d/k).exists():put(d/k,v)
        require((d/k).read_bytes()==v,'建档冲突')
    if (base/'binding.json').exists():require(rd(base/'binding.json')==ident,'登记冲突')
    else:atom(base/'binding.json',ident)
    phase('bound',base)
    atom(base/'current.json',ident)
    atom(target,dict(complete=uid))
    os.replace(target,base/'creation-receipt.json')
    return d
def creation_status(base):
    if (base/'current.json').is_file() and (base/'binding.json').is_file():return '已绑定'
    if (base/'creating.json').exists():return '准备未完成'
    if (base/'binding.json').exists() or (base/'current.json').exists():return '请找回原档'
    return '尚未启用'
def update(d,s):
    mutable(d);validate(s)
    with closing(open_existing(d/'working.db')) as c,write(c):
        revision=s.get('_revision')
        s={k:v for k,v in s.items() if k!='_revision'}
        old=au.settings(c)
        if old==s:
            require(revision==_form(c)['_revision'],'另一窗口已更新，请刷新后核对。未提交的信件草稿保留。')
            return
        fresh(c,revision)
        if old['chat'] and not s['chat']:
            c.execute("update evt_queue set permit=NULL where owner='' and reader='A'")
            c.execute("update desk_in set allowed=0 where actor='A'")
        require(old.get('funding')==s.get('funding'),'不能改变账本类型')
        if old['GPT']!=s['GPT'] or old['cycle']!=s['cycle'] or old['utc']!=s['utc']:
            c.execute('delete from prehold')
        require(s.get('units')==old.get('units'),'不能重置原账')
        if (s['cycle'],s['utc'],s['DS']['currency'])!=(old['cycle'],old['utc'],old['DS']['currency']) and c.execute('select 1 from calls05 limit 1').fetchone():
            require(readlife(c)['stopped'] and not pending(c),'先安全停止，并核清未决后再切换周期')
            import resources
            last=c.execute("select max(stamp) from calls05 where stage<>'blocked'").fetchone()[0]
            chosen=c.execute("select max(posted) from budget_policy").fetchone()[0]
            last=max(last or 0,chosen or 0)
            stamp=time.time()
            require(all(resources._cycle(plan,last)[0]!=resources._cycle(plan,stamp)[0] for plan in (old,s)),
                '当前账期已有支出或个人安排。请到新旧账期均已结束、且尚未使用的时点再改，以免重复增加额度。')
        c.execute('update life set settings=?',(canonical(s),))
        for a in 'AB':
            cap.setright(c,a,a in s['tools'])
            for k in set(old['catalog'][a])^set(s['catalog'][a]):
                au.permission(c,a,k,1,k in s['catalog'][a])
            ll=letter(c)
            if ll and (a in old['letter'])!=(a in s['letter']):au.permission(c,a,ll[0],ll[1],a in s['letter'])
        au.audit(c,'settings')
        invalidate(d)
def control(d,action,explicit=False,*,guard=None,local_corrections=True):
    mutable(d)
    with closing(open_existing(d/'working.db')) as c,write(c):
        v=readlife(c)
        if guard is not None:guard(c,v)
        if action in ('stop','pause') and v['paused'] and v['stopped'] and not busy(d):return
        if action=='resume':
            require(explicit,'需要明确继续')
            require(guard is not None or not v['stopped'] or not busy(d),'后台尚未停止，请稍后再继续')
            # Undo only the local lock on an existing opportunity, on explicit resumption.
            # No actor clock is written here. Old requests remain on file, never replayed.
            for x in c.execute('''select t.actor,t.op,r.request_id from host_turn t join host_actor a on a.actor=t.actor and a.revision=t.revision
                join model_request r on r.turn=t.op and r.step=1 join fee_ops f on f.op=r.fee_op
                where ? and t.phase='invalid' and t.reason in ('source_withheld','transport_expired') and a.mode<>'pause'
                and f.state='settled' and f.actual=0 and f.evidence='withheld-'||r.request_id
                and r.state='invalid' and r.response_hash='withheld-'||r.request_id
                and not exists(select 1 from model_request n where n.turn=t.op and n.step>1)
                and not exists(select 1 from calls05 v where v.turn=t.op and (v.stage<>'blocked' or v.hold or v.receipt is not null))
                and not exists(select 1 from audit05 z join calls05 b on b.id=z.ref where z.kind='handoff' and b.turn=t.op)
                and exists(select 1 from audit05 z where z.kind='withheld' and z.ref=r.request_id)''',(int(local_corrections),)).fetchall():
                c.execute("update host_turn set phase='cancelled' where op=?",(x['op'],))
                c.execute("update boot05 set first_op=null where actor=? and first_op=? and first_at is null and handed is null",(x['actor'],x['op']))
                au.audit(c,'local_correction',x['actor'],x['request_id'],dict(original=x['op'],handed=False))
            c.execute('update life set paused=0,stopped=0')
            c.execute('update env04 set paused=0,stopped=0')
        elif action=='pause':
            c.execute('update life set paused=1');c.execute('update env04 set paused=1')
        elif action=='stop':
            c.execute('update life set stopped=1,paused=1');c.execute('update env04 set stopped=1,paused=1')
        else:raise ValueError(action)
        au.audit(c,action,data=dict(explicit=explicit))
        invalidate(d)
def busy(d):
    if not (d/'service.lock').is_file():return False
    try:
        with exclusive(d/'service.lock'):return False
    except OSError:return True
_REQUIRED={'working.db','visitor.id','profile.json'}
_RECORDS=_REQUIRED|{'history.db'}
def _file_set(d):
    names=set()
    for k in sorted(_REQUIRED|{'history.db'}):
        path=d/k
        if k in _REQUIRED or path.exists():
            require(path.is_file() and not path.is_symlink(),f'快照缺少或无法核对 {k}，请保留原件')
            names.add(k)
        if k.endswith('.db'):
            require(not any((d/(k+ext)).exists() for ext in ('-journal','-wal')),'库有未完成的写入，请先核查')
    return names
def _evidence(d,c,names):
    v=readlife(c);info=rd(d/'profile.json')
    require(v['stopped'] and v['paused'],'请先安全停止并等服务退出')
    require(v['mode']==info['mode'] and v['uid']==info['uid'] and info['release']==RUN and
        info['identity']==('formal' if v['mode']=='live' else 'synthetic') and
        info['transport']=={'live':'live','synthetic':'offline'}[v['mode']],'身份、传输或版本不符')
    require(c.execute('select edition from edition11').fetchone()[0]==CFG['extension'] and
        c.execute("select count(distinct identifier) from boot05 b join host_actor a on a.actor=b.actor where b.actor in ('A','B')").fetchone()[0]==2,
        '两人绑定或版本不完整')
    require(c.execute('pragma integrity_check').fetchone()[0]=='ok' and not c.execute('pragma foreign_key_check').fetchone(),'工作库完整性检查失败')
    key=(d/'visitor.id').read_text(encoding='ascii')
    require(c.execute('select 1 from desk_peer where id=?',(key,)).fetchone() and
            not c.execute('select 1 from opening04 where visitor<>?',(key,)).fetchone(),'visitor.id 与原档不符')
    stat=archive.status(c);ack=stat['through'];latest=stat['latest']
    require(0<=ack<=latest and not c.execute('select 1 from hist_pending where seq<=? or seq>?',(ack,latest)).fetchone(),'待归档序号不符')
    require(ack==0 or 'history.db' in names,'缺少已确认的 history.db，保留上一份快照')
    gaps=0
    if 'history.db' in names:
        with closing(dbread(d/'history.db')) as h:
            require(h.execute('pragma application_id').fetchone()[0]==archive._APPLICATION and
                h.execute('pragma user_version').fetchone()[0]==1 and h.execute('pragma integrity_check').fetchone()[0]=='ok' and
                h.execute('select source from origin').fetchone()[0]==c.execute('select source from hist_cursor').fetchone()[0],
                'history.db 类型、来源或完整性不符')
            end,items,gaps=h.execute("""select coalesce(max(last_seq),0),coalesce(sum(item_count),0),
                coalesce(sum(case when kind='gap' then item_count else 0 end),0) from history""").fetchone()
            require(ack==end==items and not h.execute("""select 1 from
                (select first_seq,lag(last_seq,1,0) over(order by first_seq) as prev from history)
                where first_seq<>prev+1 limit 1""").fetchone(),'history.db 序号不连续，请先核查归档')
    require(gaps+latest-ack-stat['pending']==stat['dropped'],'history.db 与缺口计数不符')
    return dict(uid=v['uid'],epoch=v['epoch'],pending=pending(c),archive=stat)
def _verify_copy(d,rec):
    names=_file_set(d)
    require(type(rec.get('files')) is dict and names==set(rec['files']) and _REQUIRED<=names<=_RECORDS,'快照文件清单不完整')
    require(all(fp(d/k)==rec['files'][k] for k in names),'快照文件校验失败')
    with closing(dbread(d/'working.db')) as c:
        require(dict(_evidence(d,c,names),files=rec['files'])==rec,'快照身份、进度或未决记录不符')
    return names
def _stage(src,dest,rec,label):
    # A partial copy never has a final name or replaces a prior checkpoint.
    import tempfile
    require(not dest.exists(),'恢复位置必须新建')
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix='.march-copy-') as safe:
        tmp=Path(safe)/'copy'
        tmp.mkdir()
        for name in rec['files']:
            require(name in _RECORDS,'快照文件不符')
            with (src/name).open('rb') as a,(tmp/name).open('xb') as b:
                shutil.copyfileobj(a,b)
                b.flush();os.fsync(b.fileno())
        _verify_copy(tmp,rec)
        put(tmp/label,rec)
        tmp.rename(dest)
def snapshot(d):
    info=mutable(d)
    with exclusive(d/'service.lock'),closing(open_existing(d/'working.db')) as c,write(c):
        names=_file_set(d)
        rec=dict(_evidence(d,c,names),files={k:fp(d/k) for k in sorted(names)})
        out=Path(info['backup'])/(time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6])
        _stage(d,out,rec,'snapshot.json')
        root=Path(info['registry']);p=rd(root/'binding.json');p['high']=rec['epoch'];atom(root/'binding.json',p)
        atom(root/'checkpoint.json',dict(uid=rec['uid'],valid=True,hash=fp(out/'snapshot.json'),epoch=rec['epoch']))
        return out
def restore(snap,out):
    rec=rd(snap/'snapshot.json')
    _verify_copy(snap,rec)
    require(Path(rd(snap/'profile.json')['home']).resolve()!=out.resolve(),'原址恢复须核对最后检查点，不能直接恢复到登记位置')
    _stage(snap,out,rec,'restored.json')
    return inspect(out)
def compare(d,out):
    rec=rd(out/'restored.json')
    _verify_copy(out,rec)
    with exclusive(d/'service.lock'),closing(open_existing(d/'working.db')) as c,write(c):
        names=_file_set(d)
        require(_evidence(d,c,names)=={k:v for k,v in rec.items() if k!='files'} and names==set(rec['files'])
            and all(fp(d/k)==rec['files'][k] for k in names),'快照与原档内容不同，拒绝接管')
    return True

def invalidate(d):
    p=Path(rd(d/'profile.json')['registry'])/'checkpoint.json'
    if p.exists() and rd(p).get('valid'):atom(p,{'valid':False})
def recover_latest(base,snap):
    """Restore only to a missing original path, with an exact external witness; never replace current data."""
    with exclusive(base/'identity.lock'):
        witness=rd(base/'checkpoint.json')
        require(witness.get('valid') and witness.get('hash')==fp(snap/'snapshot.json'),'无法证明是最后确认点，只允许恢复到独立副本')
        p=rd(base/'binding.json');d=Path(p['path'])
        require(not d.exists() and p['uid']==witness['uid'],'原目录存在或身份不符，不能覆盖')
        out=d.parent/('找回中-'+uuid.uuid4().hex)
        info=restore(snap,out)
        profile=rd(out/'profile.json')
        require(info['uid']==p['uid'] and info['epoch']==witness['epoch']==p.get('high') and info['paused']
            and Path(profile['home']).resolve()==d.resolve() and Path(profile['registry']).resolve()==base.resolve() and
            profile['mode']==p['mode'],'不是已停止的最新档')
        out.rename(d)
        atom(base/'current.json',p)
        return d
