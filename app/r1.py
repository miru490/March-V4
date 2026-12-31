"""Local admission and durable financial evidence. Neither status nor an old session is an authorization."""
import json,time,math
from march4.store import write,canonical,digest,Denied
import authority as au
class Price(Exception):
    def __init__(self,a,k,n,cap,need):
        super().__init__('PRICE_LIMIT')
        self.a=a;self.k=k;self.n=n;self.cap=cap;self.need=need
def required(b,p,raw):
    data=json.loads(raw)
    maximum=data['max_output_tokens' if p=='GPT' else 'max_tokens']
    return ceiling(b,len(raw),maximum)
def ceiling(b,size,maximum):
    from decimal import Decimal,ROUND_CEILING
    rate=Decimal(str(max(b['price_in'],b['price_write'],b['price_cache'])))
    total=rate*(size+1024)+Decimal(str(b['price_out']))*maximum
    return int(total.to_integral_value(rounding=ROUND_CEILING))
def capacity(c,a,p,turn=None):
    import resources
    return resources.usage(c,p,a,time.time(),return_to=turn)['remaining']
def admit(h,k):
    loop=h.release_loop
    from engine import meta
    w=meta(h.db,k)
    try:raw=loop.compose(w)
    except ValueError:return
    b=au.settings(h.db)['GPT'];limit=capacity(h.db,w['actor'],'GPT',w['turn'])
    need=required(b,'GPT',raw)
    if need>limit:raise Price(w['actor'],k,w['step'],limit,need)
def park(loop,e):
    c=loop.c
    with write(c):
        # Admission raised inside the issuance savepoint. No wire, request, charge or tool effect survived.
        if c.execute('select 1 from model_request where request_id=?',(e.k,)).fetchone():raise RuntimeError('partial local issue')
        for row in c.execute("select op from host_turn where actor=? and phase='reserved'",(e.a,)).fetchall():loop.h._cancel(row[0],'PRICE_LIMIT')
        c.execute("insert or replace into prehold values(?,?,?,?,?,(select revision from manage where id=1))",(e.a,e.n,e.k,e.cap,e.need))
        why='未交出 · 本帧需 %.6f，现限 %.6f，等待可用金额或换期'%(e.need/1e6,e.cap/1e6)
        c.execute('insert or replace into denied05 values(?,?,?)',(e.a,why,time.time()))
        au.audit(c,'preflight_hold',e.a,e.k,dict(code='PRICE_LIMIT',step=e.n,spent=0,delivered=False,need=e.need,cap=e.cap))
def park_existing(loop,w,raw):
    # A price change after issuance is not a failed model choice. Preserve the same unsent native request.
    c=loop.c;a=w['actor'];k=w['req']
    with write(c):
        assert not c.execute("select 1 from calls05 where req=? and stage not in ('held','blocked') and provider='GPT'",(k,)).fetchone()
        req=c.execute('select * from model_request where request_id=?',(k,)).fetchone()
        c.execute("update fee_ops set state='released' where op=? and state='sent'",(req['fee_op'],))
        c.execute("update calls05 set stage='blocked',hold=0 where req=? and stage='held'",(k,))
        b=au.settings(c)['GPT'];n=required(b,'GPT',raw);v=capacity(c,a,'GPT',w['turn'])
        c.execute('insert or replace into prehold values(?,?,?,?,?,(select revision from manage))',(a,w['step'],k,v,n))
        c.execute('insert or replace into denied05 values(?,?,?)',(a,'本地尚未交出，请核对最新预算',time.time()))
        au.audit(c,'preflight_hold',a,k,dict(code='PRICE_LIMIT',step=w['step'],spent=0,delivered=False,need=n,cap=v))
def complete_without_action(loop,w,x):
    """Close a terminal receipt exactly once, without interpreting partial output."""
    from march4 import interaction
    c=loop.c;k=w['req'];a=w['actor'];t=w['turn']
    with write(c):
        current=c.execute("select * from calls05 where id=? and provider='GPT' and actor=? and req=? and turn=?",(x['id'],a,k,t)).fetchone()
        if not current or current['stage'] not in ('no_decision','unsent') or current['hold']:raise Denied()
        req=c.execute('select * from model_request where request_id=? and turn=?',(k,t)).fetchone()
        if req['state']!='unknown':return False
        proof=json.loads(current['receipt'])
        handed=current['stage']=='no_decision'
        if handed:
            if proof.get('state')!='no_decision' or not current['replyhash'] or proof['id_hash']!=current['replyhash']:raise Denied()
        elif proof.get('state')!='unsent' or proof.get('tag')!=current['id'] or proof.get('sha')!=current['fingerprint']:raise Denied()
        why='provider_no_decision' if handed else 'local_unsent'
        receipt=why+'-'+digest([k,current['id'],proof])
        loop.h.ledger.settle(req['fee_op'],int(handed),receipt)
        interaction.record_response(c,req,'invalid',receipt,int(handed))
        c.execute("update host_turn set phase='invalid',reason=?,cost=coalesce(cost,0)+?,response_hash=?,evidence=? where op=?",(why,int(handed),receipt,receipt,t))
        c.execute("insert into applied05 values(?,?,?,?)",(k,'invalid',why,time.time()))
        au.audit(c,why,a,k,dict(external=x['id'],handed=handed,usable=False))
        au.clear_terminal(c,t)
        return True
def known_reject(loop,w,x):
    c=loop.c;a=w['actor'];k=w['req']
    with write(c):
        assert x['stage']=='rejected' and json.loads(x['receipt'])['http'] in (401,429,402,403)
        req=c.execute('select * from model_request where request_id=?',(k,)).fetchone()
        if req['state']!='unknown':return False
        loop.h.ledger.settle(req['fee_op'],1,'refused-'+k)
        c.execute("update model_request set state='invalid',response_hash=? where request_id=?",('refused-'+k,k))
        c.execute("update host_turn set phase='invalid',reason='provider_rejected',cost=coalesce(cost,0)+1 where op=?",(w['turn'],))
        au.audit(c,'provider_rejected',a,k,dict(http=json.loads(x['receipt'])['http'],cost_known=False,usable=False))
        au.clear_terminal(c,w['turn'])
    return True
def reconcile(c,tag,proof):
    # Only independently bound final local accounting proof. Never replays a decision.
    with write(c):
        prev=c.execute('select * from verified_payment where id=?',(tag,)).fetchone()
        if prev:
            if prev['evidence']!=digest(proof):raise Denied()
            return False
        x=c.execute('select * from calls05 where id=?',(tag,)).fetchone()
        if not x or x['stage'] not in ('unknown','rejected') or x['hold']<=0:raise Denied()
        if set(proof)!={'external','cost','actor','fingerprint','unit','provider','receipt'}:raise Denied()
        if not all(proof[k]==x[k] for k in ('actor','fingerprint','provider','unit')) or proof['external']!=tag:raise Denied()
        if not au.synthetic(c) or proof['receipt']!='offline-final-'+tag or type(proof['cost'])!=int or proof['cost']<0:raise Denied()
        c.execute('insert into verified_payment values(?,?,?)',(tag,proof['cost'],digest(proof)))
        c.execute('update calls05 set estimate=?,hold=0 where id=?',(proof['cost'],tag))
        au.audit(c,'accounted',x['actor'],tag,{'cost':proof['cost'],'action':'not_replayed'})
        return True
def ticket(c,a):
    row=c.execute("select step,needed from prehold where actor=?",(a,)).fetchone()
    if not row:return False
    if row['step']>1:
        pending=c.execute("select s.deadline,t.op from host_turn t join session_turn s on t.op=s.turn where t.actor=? and t.phase='unknown'",(a,)).fetchone()
        if pending and pending[0]>time.time()*1000 and capacity(c,a,'GPT',pending[1])<row['needed']:return True
    elif capacity(c,a,'GPT')<row['needed']:return True
    c.execute("delete from prehold where actor=?",(a,))
    return False
