"""Single-shot, direct HTTPS. Only the separately spawned live worker reads a secret."""
import sys,os,json,time,ctypes,subprocess,hashlib,sqlite3
from pathlib import Path
APP=Path(__file__).resolve().parent
sys.path.insert(0,str(APP))
from channels import validate,encode,fingerprint,ConfirmedUnsent
from release import EDITION, check_profile, live_registry
if not __debug__:
    raise RuntimeError('This adapter requires Python without optimization.')

targets={'GPT':('api.openai.com','/v1/responses','MARCH_OPEN_GPT_KEY'),'DS':('api.deepseek.com','/chat/completions','MARCH_OPEN_DS_KEY')}
def configured(p):
    api=ctypes.windll.kernel32.GetEnvironmentVariableW
    api.argtypes=(ctypes.c_wchar_p,ctypes.c_void_p,ctypes.c_ulong);api.restype=ctypes.c_ulong
    return bool(api(targets[p][2],None,0))
PROOF_EXIT=42
def _claim(attempt,d,tag,data):
    """Lock this request before validation, once bound to the pending local row."""
    import re
    assert re.fullmatch(r'[0-9a-f]{32}',tag)
    path=d/'attempts'/tag
    path.parent.mkdir(exist_ok=True)
    record=encode(dict(state='unsent',tag=tag,sha=fingerprint(data)))
    with path.open('xb') as f:
        f.write(b'1');f.flush();os.fsync(f.fileno())
    attempt.update(path=path,record=record,post_started=False)
def _seal_unsent(attempt):
    # A failed or duplicate claim, a crash and any exception after the POST
    # boundary are ambiguous. None is a receipt that releases money.
    if not attempt or attempt.get('post_started') is not False:return None
    path=attempt['path']
    with path.open('r+b') as f:
        if f.read()!=b'1':return None
        f.seek(0);f.write(attempt['record']);f.truncate();f.flush();os.fsync(f.fileno())
    return attempt['record']
def confirmed(d,tag,data,packet):
    import re
    if not re.fullmatch(r'[0-9a-f]{32}',tag):return False
    try:
        proof=encode(dict(state='unsent',tag=tag,sha=fingerprint(data)))
        return packet==proof and (d/'attempts'/tag).read_bytes()==proof
    except OSError:return False
class Direct:
    mode='live'
    def __init__(self,d):
        self.dir=d
    def exchange(self,p,body,tag,deadline):
        if not __debug__:raise PermissionError()
        proc=subprocess.run([sys.executable,'-I','-B','-S','-X','utf8',str(APP/'connector.py'),'--receipt',str(self.dir),tag],
          input=body,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,timeout=min(125,max(1,(deadline-time.time_ns()//1000000)/1000+1)))
        if proc.returncode==PROOF_EXIT and confirmed(self.dir,tag,body,proc.stdout):
            raise ConfirmedUnsent(proc.stdout)
        if proc.returncode or len(proc.stdout)<4:raise TimeoutError()
        return int(proc.stdout[:3]),proc.stdout[3:]
def reservation(c,row):
    last=c.execute("select data from audit05 where ref=? and kind='reserved' order by seq desc limit 1",(row['id'],)).fetchone()
    assert last
    rec=json.loads(last[0])
    assert rec['generation']==c.execute("select count(*) from audit05 where ref=? and kind='reserved'",(row['id'],)).fetchone()[0]
    assert (rec['req'],rec['provider'],rec['hold'],rec['fingerprint'])==(row['req'],row['provider'],row['hold'],row['fingerprint'])
    return rec
def worker(d,tag,*,attempt=None):
    if not __debug__ or not d.is_absolute() or attempt is None or attempt:
        raise PermissionError()
    import ssl,http.client
    root=live_registry()
    idx=json.loads((root/'current.json').read_bytes())
    prior=json.loads((root/'binding.json').read_bytes())
    if Path(idx['path']).resolve()!=d.resolve() or Path(prior['path']).resolve()!=d.resolve():
        raise PermissionError('unregistered archive')
    profile=json.loads((d/'profile.json').read_bytes())
    check_profile(profile)
    if profile['mode']!='live' or Path(profile['home']).resolve()!=d.resolve() or (d/'RECOVERY').exists():
        raise PermissionError()
    if not (idx['uid']==prior['uid']==profile['uid'] and idx['mode']==prior['mode']=='live'):
        raise PermissionError()
    data=sys.stdin.buffer.read(262145)
    c=sqlite3.connect((d/'working.db').as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
    bound=c.execute("""select 1 from calls05 v,life l,edition11 e
        where l.mode='live' and l.uid=? and l.epoch>=? and e.edition=?
          and v.id=? and v.stage='sent' and v.fingerprint=? and v.request=?
          and exists(select 1 from audit05 z where z.kind='handoff' and z.ref=v.id)""",
        (profile['uid'],prior.get('high',0),EDITION,tag,fingerprint(data),data)).fetchone()
    if not bound:raise PermissionError()
    _claim(attempt,d,tag,data)
    def authorize():
        row=c.execute('''select v.*,l.settings,w.refs from calls05 v join wire05 w on w.req=v.req join life l
          join host_turn t on v.turn=t.op and v.actor=t.actor join host_actor a on t.actor=a.actor
          where l.mode=? and l.uid=? and l.paused=0 and l.stopped=0 and a.granted=1 and t.revision=a.revision and
          v.id=? and v.stage='sent' and t.phase='unknown' ''',(profile['mode'],profile['uid'],tag)).fetchone()
        assert row and row['fingerprint']==fingerprint(data) and row['request']==data and row['hold']>0
        assert json.loads(row['info'])==json.loads(row['settings'])[row['provider']]
        import authority,r1,resources
        plan=json.loads(row['settings'])
        assert r1.required(plan[row['provider']],row['provider'],data)==row['hold']
        hold=reservation(c,row)
        assert hold['deadline']>time.time_ns()//1000000
        assert resources._cycle(plan,time.time())[0]==row['cycle']
        assert authority.refs_ok(c,row['actor'],json.loads(row['refs']))
        assert not c.execute("select 1 from circuits where provider=?",(row['provider'],)).fetchone()
        if row['provider']=='DS':
            assert fingerprint(encode(plan['GPT']))==hold['gpt_plan']
            assert hold['return_hold']>0 and not c.execute("select 1 from circuits where provider='GPT'").fetchone()
            assert resources.usage(c,'GPT',row['actor'],time.time(),return_to=row['turn'])['remaining']>=hold['return_hold']
            assert c.execute("""select 1 from consult q join gate g on q.actor=g.actor and q.epoch=g.epoch and g.enabled=1
              where req=? and q.status='reserved'""",(row['req'],)).fetchone()
        return row
    call=authorize();p=call['provider'];validate(p,data)
    host,path,keyname=targets[p]
    deadline=reservation(c,call)['deadline']
    def seconds():
        n=(deadline-time.time_ns()//1000000)/1000
        if n<.02:raise TimeoutError()
        return min(n,120)
    api=os.environ.get(keyname,'')
    if not api.isascii() or not api or any(z.isspace() for z in api):raise PermissionError()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);ctx.minimum_version=ssl.TLSVersion.TLSv1_2;ctx.load_default_certs()
    assert ctx.verify_mode==ssl.CERT_REQUIRED and ctx.check_hostname and ctx.keylog_filename is None
    client=http.client.HTTPSConnection(host,443,context=ctx,timeout=seconds())
    try:
        client.auto_open=0;client.connect()
        assert client.sock.getpeercert() and client.sock.server_hostname==host
        headers={'Authorization':'Bearer '+api,'Connection':'close','Content-Type':'application/json','Accept-Encoding':'identity'}
        if p=='GPT':headers['X-Client-Request-Id']=tag
        authorize();client.sock.settimeout(seconds())
        # Set the boundary before entering the HTTP library, even if it fails mid-write.
        attempt['post_started']=True
        client.request('POST',path,body=data,headers=headers)
        client.sock.settimeout(seconds());res=client.getresponse()
        raw=res.read(1048577)
        if len(raw)>1048576 or res.length not in (0,None):raise ValueError()
        sys.stdout.buffer.write(str(res.status).encode()+raw)
    finally:
        client.close();c.close()
if __name__=='__main__':
    attempt={}
    try:
        if len(sys.argv)!=4 or sys.argv[1]!='--receipt':raise ValueError()
        worker(Path(sys.argv[2]),sys.argv[3],attempt=attempt)
    except BaseException:
        try:
            proof=_seal_unsent(attempt)
            if proof:
                sys.stdout.buffer.write(proof);sys.stdout.buffer.flush()
                raise SystemExit(PROOF_EXIT)
        except (OSError,ValueError,KeyError):pass
        raise SystemExit(1)
