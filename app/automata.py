"""Service-side bounded progress of native watch tasks. No model, scheduling or publishing."""
import json,time,os
from march4.store import write,canonical,digest,Denied,Unavailable
from march4 import observations
NAMES=('automation',)
OPS=()
KINDS=('incoming',)
def install(c):
    c.execute("""create table run11(seq integer primary key, reader text, delivery text unique, program text,
        version integer, epoch integer, result text, applied integer, payload_digest text, rule_digest text,
        job text, pid integer, finished real)""")
    c.execute('create index mine_run11 on run11(reader,seq)')
def validate(q):
    from personal import exact,integer
    exact(q,'lookup','before')
    if 'before' in q:integer(q['before'],1)
def helpitem():
    return dict(lookup='automation',example=dict(tool='trial',spec=dict(expr=dict(field='color',op='eq',value='blue'),emit='相符'),payload=dict(color='blue')),
       use='rule 以 name、spec 新建并启用新版。试算成功也可选择不用。要在自己的新主题判断颜色，可查 self 取得自己的技术地址，依次 publish → subscribe → rule → watch。提供的原始字段见 capabilities。自动判断不外发，不设闹钟。')
def discover(c,t):
    return {'automation':'查询版本、收件判断和例子。普通规则可随时停用，不会授予外发或唤醒权。'}
def validate_batch(c,t,config,out):return None
def eventref(c,a,delivery):
    r=c.execute("select id,reader,owner,topic,version,event_id,payload from evt_readable where reader=? and id=? and owner<>''",(a,delivery)).fetchone()
    if r:return ['incoming',delivery,r['version'],digest(list(r))]
def ref_ok(c,a,kind,k,v,token):return eventref(c,a,k)==[kind,k,v,token]
def references(c,t,n,v):
    return [q for entry in v.get('items',[]) if entry.get('delivery') and (q:=eventref(c,t['actor'],entry['delivery']))]
def read(h,t,q):
    from march4.rules import Rules
    c=h.db;a=t['actor'];items=[]
    for x in c.execute("select * from run11 where reader=? and seq<? order by seq desc limit 9",(a,q.get('before',2**63-1))):
        key=x['delivery']
        r=c.execute("select owner,topic,version,event_id from evt_readable where id=? and reader=?",(key,a)).fetchone()
        if not r:items.append(dict(index=x['seq'],status='SOURCE_REMOVED'));continue
        y=json.loads(x['result'])
        items.append(dict(index=x['seq'],program=x['program'],version=x['version'],delivery=key,source=dict(r),
            evaluated=bool(x['applied']),current=observations.current(c,a,key),status=y['status'],
            emitted=y.get('emitted',[]),when=x['finished']))
    return dict(items=items[:8],before=items[7]['index'] if len(items)>8 else None,
        pending=c.execute("select count(*) from watch_task w join evt_pending p on p.id=w.delivery where w.reader=? and w.result is null",(a,)).fetchone()[0],
        example={'tool':'trial','spec':{'expr':{'field':'color','op':'eq','value':'blue'},'emit':'相符'},'payload':{'color':'blue'}},
        guide='试算 trial 可不安装。结束动作 rule(name,spec) 会新建版本并启用。登记须在未混读材料、信件或私域的轮次，可自选 next_scope，purpose=bench。可先查 self 了解自己的地址。',
        manual='lookup rule 加 key=名字查版本，rule_source 加 name,version 查定义。tool run 加 name,version,payload 执行。activate_rule(name,version) 切回。pause_rule(name) 停用。',
        bind='可在干净轮次 publish(topic,version,description,audience) 新主题。subscribe(source,topic,version,interrupt=false) 再 watch(source,topic,version,name)。emit(topic,version,event_id,payload) 只供已订阅者。unwatch(source,topic,version) 解除。改版后重新确认绑定。',
        effect='只处理获准新件。命中只生成私人判断，没有附带发信、提醒或行动。未办与未命中分列。current=false 表示不能沿用为当前判断。已撤权只显示状态。')
def eligible(c,actor,row):
    return bool(c.execute("""select 1 from hr_queue q
      join evt_pending p on p.id=q.delivery join hr_binding b on b.reader=p.reader and b.owner=p.owner and b.topic=p.topic
      join rule_program r on r.owner=b.reader and r.name=b.name join hr_ordinary o on o.owner=r.owner and o.root=r.root
      where b.current=1 and q.generation=b.generation and b.source_version=p.version and p.reader=? and p.owner<>''
      and p.id=? and b.name=? and b.version=? and b.epoch=? and r.active=1 and r.version=b.version and r.epoch=b.epoch""",
      (actor,row['delivery'],row['program'],row['version'],row['epoch'])).fetchone())
def commit_run(c,reader,row,outcome):
    import authority
    d=row['delivery']
    receipt=c.execute('select checksum from rule_artifact where owner=? and name=? and version=?',(reader,row['program'],row['version'])).fetchone()
    job=digest(['watch',d]);actual=c.execute('select * from rule_job where owner=? and id=?',(reader,job)).fetchone()
    used=outcome['status'] in ('MATCH','NO_MATCH','INPUT_MISSING','INCONCLUSIVE')
    if used:
        if not actual or (actual['name'],actual['version'],actual['epoch'])!=(row['program'],row['version'],row['epoch']) or actual['status']!=outcome['status']:raise Denied()
    c.execute("""insert into run11(reader,delivery,program,version,epoch,result,applied,payload_digest,rule_digest,job,pid,finished)
              values(?,?,?,?,?,?,?,?,?,?,?,?)""",(reader,d,row['program'],row['version'],row['epoch'],canonical(outcome),int(used),
              digest(json.loads(row['payload'])),receipt[0] if receipt else None,job if actual else None,os.getpid(),time.time()))
    authority.audit(c,'local_rule',reader,d,dict(status=outcome['status'],version=row['version'],applied=used,pid=os.getpid()))
def progress(loop):
    # A single serial writer owns the service. Interleave with ordinary dispatch, at most one task per person per tick.
    c=loop.c
    if not c.execute("select 1 from watch_task where result is null limit 1").fetchone():return
    tick=time.monotonic()
    if tick<getattr(loop,'next_pass',0):return
    loop.next_pass=tick+.2
    with write(c):
        if not c.execute('select 1 from life where paused=0 and stopped=0').fetchone():return
        if c.execute("select 1 from watch_task w join evt_pending p on p.id=w.delivery where w.result is null limit 1").fetchone():
            loop.h.local_step(now=loop.now())
