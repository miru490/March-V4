import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from engine import *
import subprocess
def launch(d):
    info=mutable(d)
    c=readlife_from(d)
    if c['stopped'] or c['paused']:raise ValueError('已停止或暂停。仅明确继续才可派发')
    if busy(d):return
    return _spawn(d,'serve')
def _spawn(d,command):
    exe=Path(sys.executable).with_name('pythonw.exe')
    global last_service
    last_service=subprocess.Popen([str(exe),'-I','-B','-S','-X','utf8',str(D/'desk.py'),command,str(d)],cwd=D,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
    return last_service
def _admin(c):
    return c.execute("select coalesce(max(seq),0) from audit05 where kind in ('pause','resume','stop')").fetchone()[0]
def _owned(c,pid):
    rec=c.execute("""select kind,json_extract(data,'$.pid') as pid,seq from audit05
        where kind in ('service_open','service_end') order by seq desc limit 1""").fetchone()
    return rec[2] if rec and rec[0]=='service_open' and rec[1]==pid else 0
def _start_signal(c):
    # Opening a process never authorizes dispatch. Wait for the parent transaction.
    started=_owned(c,os.getpid())
    if not started:return False
    until=time.monotonic()+15
    while time.monotonic()<until:
        if _admin(c)>started:
            with write(c):
                if not active(c) or _admin(c)<=started:return False
                au.audit(c,'service_ready',data={'pid':os.getpid(),'opened':started})
                return True
        time.sleep(.03)
    return False
def _wait_for(d,proc,ready=False,*,after=0):
    until=time.monotonic()+10
    with closing(open_existing(d/'working.db',readonly=True)) as c:
        while time.monotonic()<until and proc.poll() is None:
            opened=_owned(c,proc.pid)
            if opened>after and busy(d) and (not ready or c.execute("""select 1 from audit05 where seq>? and kind='service_ready'
                and json_extract(data,'$.pid')=? and json_extract(data,'$.opened')=?""",(opened,proc.pid,opened)).fetchone()):
                return opened
            time.sleep(.04)
    raise ValueError('没有确认后台启动，请核对运行状态。未自动重试。')
def readlife_from(d):
    with closing(open_existing(d/'working.db',readonly=True)) as c:return readlife(c)
def service(d,tx=None,*,handshake=False):
    info=mutable(d)
    if info['mode']=='synthetic':
        if tx is None:
            from demo_adapter import Offline
            tx=Offline()
    elif info['mode']=='live':
        from connector import Direct
        require(tx is None,'正式档案禁止替身')
        tx=Direct(d)
    else:
        raise ValueError('无法识别的档案模式')
    with Loop(d,tx) as loop:
        c=loop.c
        if handshake and not _start_signal(c):return 0
        while True:
            flag=readlife(c)
            if flag['stopped']:break
            if flag['paused']:
                time.sleep(.25);continue
            if not archive_step(d,c):continue
            import automata
            automata.progress(loop)
            if not loop.pump():time.sleep(.20)
    return 0
def panel(d):
    with closing(open_existing(d/'working.db',readonly=True)) as c:
        c.execute('begin')
        l=readlife(c);now=int(time.time());people=[]
        for a in 'AB':
            row=dict(c.execute('select actor,mode,due,revision from host_actor where actor=?',(a,)).fetchone())
            from march4 import agenda
            row['next']=agenda.next_time(c,a)
            row['last']=c.execute("select req from applied05 join wire05 using(req) where actor=? and decision='applied' order by wall desc limit 1",(a,)).fetchone()
            if row['last']:row['last']=row['last'][0]
            v=c.execute("select why from denied05 where actor=?",(a,)).fetchone()
            row['reason']=v[0] if v else None
            t=c.execute("select phase,reason from host_turn where actor=? order by rowid desc limit 1",(a,)).fetchone()
            if t and t[0]=='invalid':
                why={'provider_rejected':'服务拒绝，无有效回答。检查原号和占用','source_withheld':'未交出，授权或输入有变','invalid_choice':'操作未生效，同批预约与写入均已撤回','transport_expired':'未交出，时限已过','restricted_or_stale_basis':'资料已受限，操作未提交','invalid_output':'回答格式不符，没有提交','clean_context_required':'本轮有受限来源，未提交','not_connected':'该功能尚未接通，同批操作未提交'}
                why.update(reply_context_blocked='回信来源不兼容，本轮未提交，可在新的独立机会处理',
                    provider_no_decision='服务已返回可核计量，但没有可执行回答，未提交动作',
                    local_unsent='连接器确认尚未提交，核对通道后再继续')
                row['reason']=why.get(t[1],t[1] or '无效决定')
                if not row['due'] and not row['next']:row['reason']+='，无原约'
            if c.execute("select count(*) from calls05 where stage in ('sent','unknown') and actor=?",(a,)).fetchone()[0]:row['reason']='在途或未决'
            if c.execute("select 1 from host_turn where phase='unknown' and actor=?",(a,)).fetchone() and not row['reason']:row['reason']='轮次待续'
            boot=c.execute('select first_at,first_op,handed,answered,decided from boot05 where actor=?',(a,)).fetchone()
            row['first']=boot[0]
            row['steps']=['已决定','已收可用答复','已交出','已签发','待签发'][next((i for i,x in enumerate([boot[4],boot[3],boot[2],boot[1],True]) if x),4)]
            if c.execute('select 1 from prehold where actor=?',(a,)).fetchone():row['steps']='尚未交出'
            if row['mode']=='first' and not row['first'] and not row['reason']:row['reason']='尚未首次到场'
            row['tool']=bool(cap.right(c,a)['enabled'])
            people.append(row)
        return dict(active=busy(d),paused=l['paused'],stopped=l['stopped'],id=l['uid'],people=people,
            usage={p:[usage(c,p,a,now) for a in ('','A','B')] for p in ('GPT','DS')},pending=pending(c),circuits=allrows(c,"select * from circuits"),
            units=__import__('march4.ledger',fromlist=['Ledger']).Ledger(c).summary(),archive=archive.status(c),
            archive_log=allrows(c,'select * from archive05 order by id desc limit 1'))
def resume(d,*,guard=None,local_corrections=True,api_revision=None):
    info=mutable(d)
    with exclusive(d/'start.lock'):
        if info['mode']=='live':
            import api_settings
            api=api_settings.snapshot()
            require(api_revision is None or api_revision==api['revision'],'API 配置已更改，请重新核对接收方。')
            require(api['GPT']['source']!='none','请先在「模型与 API 配置」中设置 GPT 密钥。没有派发。')
        with closing(open_existing(d/'working.db',readonly=True)) as c:
            c.execute('begin')
            v=readlife(c);prior=_admin(c)
            before=c.execute('select coalesce(max(seq),0) from audit05').fetchone()[0]
        running=busy(d)
        require(not (running and v['stopped']),'原后台正在停止，请等到显示已停止再继续')
        proc=None if running else _spawn(d,'serve-ready')
        if proc:_wait_for(d,proc,after=before)
        def admitted(c,l):
            require(_admin(c)==prior and (v['paused'],v['stopped'])==(l['paused'],l['stopped']),'启停状态已更改，请核对')
            require(busy(d) and (not proc or (proc.poll() is None and _owned(c,proc.pid))),'后台已退出，请核对')
            if info['mode']=='live':
                require(api_settings.snapshot()['revision']==api['revision'],'API 配置已更改，未允许派发。')
            if guard is not None:guard(c,l)
        control(d,'resume',True,guard=admitted,local_corrections=local_corrections)
        if proc:
            try:_wait_for(d,proc,True,after=before)
            except BaseException:
                def failed(c,l):
                    latest=c.execute("select json_extract(data,'$.pid') from audit05 where kind='service_open' order by seq desc limit 1").fetchone()
                    require(latest and latest[0]==proc.pid and active(c),'启停状态已更改')
                control(d,'stop',guard=failed)
                raise
        return proc
def reset_provider(d,provider):
    require(provider in ('GPT','DS'),'请选择具体通道')
    mutable(d)
    with exclusive(d/'service.lock'),closing(open_existing(d/'working.db')) as c,write(c):
        require(readlife(c)['stopped'],'请先安全停止')
        require(not c.execute("select 1 from calls05 where provider=? and stage in ('unknown','sent','answered','held')",(provider,)).fetchone(),
                '此通道仍有在途或结果不明的原号，请先核对')
        if not c.execute('delete from circuits where provider=?',(provider,)).rowcount:return False
        au.audit(c,'channel_checked',ref=provider)
        invalidate(d)
        return True
def recheck(d):
    from archive05 import _evidence,_file_set
    mutable(d)
    with exclusive(d/'service.lock'),closing(open_existing(d/'working.db')) as c:
        require(readlife(c)['stopped'],'请先安全停止')
        stat=archive.status(c)
        if stat['latest']==stat['through'] and (d/'history.db').is_file():
            try:
                with write(c):_evidence(d,c,_file_set(d))
                issue=c.execute("select issue from archive05 order by id desc limit 1").fetchone()
                if not issue or issue[0]=='OK':return True
            except (ValueError,sqlite3.Error,OSError):
                pass
        invalidate(d)
        if not archive_step(d,c,verify=True):return False
        with write(c):_evidence(d,c,_file_set(d))
        return True
if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1] not in ('serve','serve-ready'):raise SystemExit(2)
    d=Path(sys.argv[2]).resolve()
    try:service(d,handshake=sys.argv[1]=='serve-ready')
    except BaseException as exc:
        if busy(d):raise SystemExit(23)
        try:
            control(d,'pause')
            log(d/'trouble.jsonl',error=type(exc).__name__)
        finally:raise SystemExit(3)
