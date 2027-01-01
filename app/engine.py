"""Release dispatcher, one atomic work ledger. Only the transport differs."""
from archive05 import *
from channels import dsbody,validate as valid_body,parse,ConfirmedUnsent
from march4 import session
from release import GPT_MODEL, DS_MODEL
import math,r1
def meta(c,k):return c.execute('select * from wire05 where req=?',(k,)).fetchone()
def record(c,k,p):return c.execute('select * from calls05 where req=? and provider=?',(k,p)).fetchone()
def millis():return time.time_ns()//1000000
def period(cfg,t):
    return datetime.datetime.fromtimestamp(t+cfg['utc']*3600,datetime.UTC).strftime('%Y-%m' if cfg['cycle']=='month' else '%Y-%m-%d')
import resources,tempo
usage=resources.usage
def enough(c,p,a,t,need=1,*,return_to=None):
    b=au.settings(c)[p]
    if c.execute('select 1 from circuits where provider=?',(p,)).fetchone():return '通道异常，等待核对'
    u=usage(c,p,a,t,return_to=return_to)
    if not u['enabled']:return '通道未开放'
    if usage(c,p,'',t,return_to=return_to)['remaining']<need:return '本期总额不足，待可用金额变化'
    if u['remaining']<need:return '本人本期可用不足，保留原约'
    last=c.execute("select max(stamp) from calls05 where provider=? and stage not in ('held','blocked')",(p,)).fetchone()[0]
    if last and t-last<60/b['rpm']:return '等待频率窗口'
    return None
def note(c,a,reason):
    old=c.execute('select why from denied05 where actor=?',(a,)).fetchone()
    if reason and (not old or old[0]!=reason):c.execute('insert or replace into denied05 values(?,?,?)',(a,reason,time.time()))
    if not reason and old:c.execute('delete from denied05 where actor=?',(a,))
def active(c):
    row=c.execute('select paused,stopped from life').fetchone()
    return not row[0] and not row[1]
def estimate(b,z):
    from decimal import Decimal,ROUND_CEILING
    value=sum(Decimal(str(b['price_'+k]))*v for k,v in
       [('in',z['input']-z['cache']-z['write']),('cache',z['cache']),('write',z['write']),('out',z['output'])])
    return int(value.to_integral_value(rounding=ROUND_CEILING))
def archive_step(d,c,verify=False):
    try:
        s=archive.status(c)
        if verify or s['latest']!=s['through'] or not (d/'history.db').is_file():s=archive.drain(c,d/'history.db')
        # The archive has already persisted a gap interval. Preserve it and warn, do not
        # infer a new outage forever from a historical cumulative number.
        if s['dropped']:
            if s['latest']!=s['through'] or s['pending']:raise ValueError('归档尚未追平')
            last=c.execute("select max(cast(json_extract(data,'$.dropped') as integer)) from audit05 where kind='archive_gap'").fetchone()[0]
            if (last or 0)<s['dropped']:
                with write(c):au.audit(c,'archive_gap',data={'dropped':s['dropped'],'through':s['through']})
        prior=c.execute('select issue from archive05 order by id desc limit 1').fetchone()
        if prior and prior[0]!='OK':
            with write(c):
                c.execute('insert into archive05(issue,wall) values(?,?)',('OK',time.time()))
                au.audit(c,'archive_repaired')
        return True
    except Exception as err:
        with write(c):
            c.execute('insert into archive05(issue,wall) values(?,?)',(type(err).__name__,time.time()))
            c.execute('update life set paused=1');c.execute('update env04 set paused=1')
            au.audit(c,'pause',data={'reason':'归档异常'})
        return False

class Loop:
    def __init__(self,d,transport,clock=None,probe=None):
        self.d=d;self.lock=exclusive(d/'service.lock')
        self.lock.__enter__()
        try:
            self.profile=mutable(d)
            self.live=self.profile['mode']=='live'
            self.models={'GPT':GPT_MODEL,'DS':DS_MODEL}
            self.routes=None
            require(transport.mode==self.profile['mode'],'档案与传输不匹配')
            if self.live:
                from connector import Direct
                import api_settings
                require(type(transport) is Direct and probe is None and clock is None,'正式传输不可替代')
                self.routes=api_settings.snapshot()
                self.models={p:self.routes[p]['model'] for p in ('GPT','DS')}
            self.tx=transport;self.clock=clock;self.probe=probe
            self.h=Host(d/'working.db',create=False,clock=self.now)
            self.c=c=self.h.db;self.h.release_loop=self
            self.h.active_model=self.models['GPT']
            require(readlife(c)['uid']==self.profile['uid'] and readlife(c)['mode']==self.profile['mode'],'身份不符')
            au.filter_views(c)
            self.s=Session(self.h,Limits(**LIMITS))
            with write(c):
                invalidate(d)
                # A local reservation without handoff can be re-priced on the original number.
                for e in c.execute("select id,actor from calls05 x where stage='held' and not exists(select 1 from audit05 where ref=x.id and kind='handoff')").fetchall():
                    c.execute("update calls05 set stage='blocked',hold=0 where id=?",(e['id'],))
                    au.audit(c,'local_release',e['actor'],e['id'])

                for e in c.execute("select * from calls05 where stage='sent'").fetchall():
                    c.execute("update calls05 set stage='unknown' where id=?",(e['id'],))
                    au.audit(c,'unknown',e['actor'],e['id'])
                import personal
                au.audit(c,'service_open',data=dict(edition=personal.EDITION,protocol=PROTOCOL,limits=LIMITS,files={p.relative_to(D).as_posix():fp(p) for p in D.rglob('*') if p.is_file() and p.suffix in ('.py','.json','.id')},pid=os.getpid(),run=RUN,python=sys.version.split()[0],modules=imports(),config=fp(D/'config.json'),root=str(D),profile=str(d),mode=self.profile['mode']))
        except BaseException:
            self.lock.__exit__(None,None,None);raise
    def __enter__(self):return self
    def __exit__(self,*_):
        try:
            with write(self.c):au.audit(self.c,'service_end',data={'pid':os.getpid()})
            archive_step(self.d,self.c)
        finally:self.h.db.close();self.lock.__exit__(None,None,None)
    def now(self):return int(time.time()) if self.clock is None else self.clock
    def point(self,event,key):
        if self.probe:self.probe(event,self,key)
    def compose(self,w):
        c=self.c;k=w['req'];t=w['turn'];a=w['actor'];n=w['step'];history=[]
        if n>1:
            prev=c.execute("select b.* from calls05 b join wire05 w on w.req=b.req where b.provider='GPT' and w.turn=? and w.step=? and b.stage='settled'",(t,n-1)).fetchone()
            require(prev and prev['actor']==a and sha(prev['request'])==prev['fingerprint'],'旧帧不完整')
            history=json.loads(prev['request'])['input']+[dict(role='assistant',content=prev['answer'])]
        q=au.reminder(self.h,a,self.h._turn(t))
        hint=' 当前机会与提醒 '+canonical(q)+'。材料目录只含本身份获准交给主模型处理的版本。'
        limits=json.loads(c.execute("select limits from session_turn where turn=?",(t,)).fetchone()[0])
        own=tempo.current(c,a)
        options=dict(CFG['options'],model=self.models['GPT'],max_output_tokens=own['gpt_output'],reasoning=dict(effort=own['effort']))
        if n==1:
            hint+=resources.hint(c,a,time.time())
            hint+=f" 本人本轮上限 {limits['turn_ms']//1000} 秒。推理 {own['effort']}，最多输出 {own['gpt_output']} tokens。"
        data,_,_=assemble(self.profile['mode'],limits,history,w['raw'],w['stamp'],n,actor=a,notice=hint,enabled=bool(cap.right(c,a)['enabled']),options=options,reply_hint=cap.reply_hint(c,self.h._turn(t)),chat=bool(au.settings(c)['chat']))
        return data
    def return_cost(self,w):
        """Upper bound for every admissible callback with the original history.

        Tool text may occupy 14499 bytes as one JSON string. The enclosing
        user message escapes each of its already encoded bytes at most twice.
        Use the actual next-step suffix, stamp, options and prior assistant.
        """
        from march4 import wire
        c=self.c;t=w['turn'];a=w['actor'];n=w['step']+1
        prev=c.execute("""select request,answer,fingerprint from calls05 where req=?
            and turn=? and actor=? and provider='GPT' and stage='settled'""",(w['req'],t,a)).fetchone()
        require(prev and prev['answer'] and prev['request'] and sha(prev['request'])==prev['fingerprint'],'缺少原始回接依据')
        history=json.loads(prev['request'])['input']+[dict(role='assistant',content=prev['answer'])]
        limits=json.loads(c.execute('select limits from session_turn where turn=?',(t,)).fetchone()[0])
        own=tempo.current(c,a)
        options=dict(CFG['options'],model=self.models['GPT'],max_output_tokens=own['gpt_output'],reasoning=dict(effort=own['effort']))
        source='DeepSeek 本地替身' if au.synthetic(c) else 'DeepSeek'
        result=dict(status='OK',source=source,kind='untrusted_data',text='')
        raw=wire.encode(dict(observation=dict(tool=cap.TOOL,result=result)))
        packet,_,size=assemble(self.profile['mode'],limits,history,raw,w['stamp'],n,actor=a,options=options)
        extra=cap.RESULT_BYTES-1-len(enc(''))
        length=len(packet)+2*extra
        require(len(raw)+extra<=limits['input_bytes'] and size+extra<=CFG['message_cap']
                and length<=CFG['http_cap'] and len(history)<64,'工具结果可能超出下一帧容量')
        return r1.ceiling(au.settings(c)['GPT'],length,own['gpt_output'])
    def release_return(self,key):
        c=self.c
        held=c.execute("select f.op from consult q join fee_ops f on q.nextfee=f.op where q.req=? and f.state='held'",(key,)).fetchone()
        if held:self.h.ledger.release(held[0])
        c.execute("update consult set status='NOT_AVAILABLE' where req=? and status='reserved'",(key,))
    def blocked(self,key,reason):
        c=self.c;w=meta(c,key);a=w['actor'];op=w['turn']
        # No transport: preserve the original attempt record and release the unsent local unit at zero cost.
        with write(c):
            req=c.execute('select * from model_request where request_id=?',(key,)).fetchone()
            if req['state']=='unknown':
                assert not c.execute("select 1 from calls05 where req=? and provider='GPT' and stage not in ('blocked','held')",(key,)).fetchone()
                c.execute("update fee_ops set state='sent' where op=? and state='released'",(req['fee_op'],))
                self.h.ledger.settle(req['fee_op'],0,'withheld-'+key)
                c.execute("update model_request set state='invalid',response_hash=?,query=NULL where request_id=?",('withheld-'+key,key))
                c.execute("update calls05 set stage='blocked',hold=0 where req=? and provider='GPT' and stage='held'",(key,))
            if req['state']=='continue':self.release_return(key)
            code='transport_expired' if reason=='expired' else 'source_withheld'
            c.execute("update host_turn set phase='invalid',reason=? where op=?",(code,op))
            note(c,a,reason);au.audit(c,'withheld',a,key,{'reason':reason})
            au.clear_terminal(c,op)
        return True
    def next_call(self,k,p,body,deadline):
        c=self.c;w=meta(c,k);a=w['actor'];op=w['turn']
        valid_body(p,body,model=self.models[p])
        route=None
        if self.live:
            import api_settings
            from api_transport import route_id
            route=route_id(self.routes,p)
            current=api_settings.snapshot()
            if route_id(current,p)!=route:
                raise ValueError('本地 API 配置已更改，后台暂停。请安全停止后重新核对。')
            if current[p]['source']=='none':
                with write(c):
                    c.execute('insert or replace into circuits values(?,?)',(p,'缺少凭据'))
                    au.audit(c,'circuit',a,k,{'provider':p,'reason':'缺少凭据'})
                return 'unavailable'
        with write(c):
            if not active(c):return 'paused'
            if not au.legal(self.h,k):return 'denied'
            reserve=0;price_plan=None
            if p=='DS':
                if cap.check_slot(self.h,k)!='OK':return 'denied'
                try:reserve=self.return_cost(w)
                except ValueError:return 'no_room'
                if enough(c,'GPT',a,time.time(),reserve,return_to=op):return 'no_room'
                price_plan=digest(au.settings(c)['GPT'])
            b=au.settings(c)[p]
            bounds=r1.required(b,p,body)
            why=enough(c,p,a,time.time(),bounds,return_to=op)
            if why:
                note(c,a,why)
                return 'limit' if p=='GPT' and r1.capacity(c,a,p,op)<bounds else 'budget'
            sig=sha(body)
            if c.execute('select 1 from denied_hashes where fingerprint=?',(sig,)).fetchone() or c.execute("select 1 from calls05 where fingerprint=? and stage in ('unknown','sent')",(sig,)).fetchone():return 'denied'
            if millis()>=deadline:return 'expired'
            x=record(c,k,p)
            if x:
                require(x['stage'] in ('held','blocked') and x['fingerprint']==sig and x['request']==body and not c.execute("select 1 from audit05 where kind='handoff' and ref=?",(x['id'],)).fetchone(),'请求已交出或发生变化')
                if x['stage']=='blocked':
                    c.execute("update calls05 set hold=?,stage='held',stamp=?,info=?,cycle=? where id=?",(bounds,time.time(),canonical(b),period(au.settings(c),time.time()),x['id']))
                eid=x['id']
            else:
                eid=uuid.uuid4().hex
                c.execute("""insert into calls05 values(?,?,?,?,?,'held',?,?,NULL,0,?,?,?,?,?,NULL,NULL)""",
                    (eid,p,a,op,k,sig,body,bounds,time.time(),period(au.settings(c),time.time()),b['currency'],canonical(b)))
            generation=1+c.execute("select count(*) from audit05 where kind='reserved' and ref=?",(eid,)).fetchone()[0]
            au.audit(c,'reserved',a,eid,dict(req=k,provider=p,deadline=deadline,hold=bounds,fingerprint=sig,generation=generation,return_hold=reserve,gpt_plan=price_plan,route=route))
        self.point('reserved',k)
        with write(c):
            call=record(c,k,p)
            if not active(c):
                c.execute("update calls05 set stage='blocked',hold=0 where id=?",(eid,))
                if p=='GPT':c.execute("update fee_ops set state='released' where state='sent' and op=(select fee_op from model_request where request_id=?)",(k,))
                return 'paused'
            if call['cycle']!=period(au.settings(c),time.time()):
                c.execute("update calls05 set stage='blocked',hold=0 where id=?",(eid,))
                return 'paused'
            if p=='DS' and (digest(au.settings(c)['GPT'])!=price_plan or enough(c,'GPT',a,time.time(),reserve,return_to=op)):
                c.execute("update calls05 set stage='blocked',hold=0 where id=?",(eid,))
                return 'no_room'
            if canonical(au.settings(c)[p])!=call['info'] or not au.legal(self.h,k) or (p=='DS' and cap.check_slot(self.h,k)!='OK') or millis()>=deadline:
                c.execute("update calls05 set stage='blocked',hold=0 where id=?",(eid,))
                return 'denied'
            require(call['stage']=='held' and call['actor']==a and call['fingerprint']==sha(body),'原号已占用')
            c.execute("update calls05 set stage='sent',stamp=? where id=?",(time.time(),eid))
            if p=='GPT':
                c.execute('update boot05 set handed=coalesce(handed,?) where actor=?',(eid,a))
            au.audit(c,'handoff',a,eid,dict(req=k,provider=p,fingerprint=sig))
        self.point('sent',k)
        try:
            http,raw=self.tx.exchange(p,body,eid,deadline)
            result=parse(p,raw,http,json.loads(body)['max_output_tokens' if p=='GPT' else 'max_tokens'],model=self.models[p])
        except ConfirmedUnsent as exc:
            from connector import confirmed
            if len(exc.args)==1 and confirmed(self.d,eid,body,exc.args[0]):
                result=dict(state='unsent',tag=eid,sha=sig)
            else:result=dict(state='unknown',error='invalid_local_proof')
        except Exception as e:result=dict(state='unknown',error=type(e).__name__)
        with write(c):
            metered=result['state'] in ('ok','no_decision')
            if metered and c.execute('select 1 from calls05 where replyhash=?',(result['id_hash'],)).fetchone():
                result={'state':'duplicate-id'};metered=False
            good=result['state']=='ok'
            text=result.pop('answer',None) if good else None
            price=estimate(b,result) if metered else 0
            status='answered' if good else ('no_decision' if metered else 'rejected' if result.get('http') in (401,429,402,403) else 'unknown')
            if result['state']=='unsent':status='unsent'
            if good and p=='GPT':
                c.execute('update boot05 set first_at=coalesce(first_at,?),answered=coalesce(answered,?) where actor=?',(int(time.time()),eid,a))
            if price>bounds or not metered:
                code=result['state'] if not metered else 'overestimate'
                if code=='unsent':
                    if active(c):c.execute('insert or replace into circuits values(?,?)',(p,'本地提交前失败，请核对通道'))
                elif code!='unknown':c.execute('insert or replace into circuits values(?,?)',(p,code))
            c.execute('update calls05 set stage=?,answer=?,estimate=?,hold=?,receipt=?,replyhash=? where id=?',
                    (status,text,price,0 if metered or status=='unsent' else bounds,canonical(result),result.get('id_hash'),eid))
            au.audit(c,'receipt',a,eid,dict(state=status,estimate=price))
        self.point('answered' if p=='GPT' else 'tool_answered',k)
        return status
    def finish_call(self,x):
        c=self.c;k=x['req'];a=x['actor'];t=x['turn'];p=x['provider']
        if p=='GPT':
            result=self.s.receive(k,x['answer'].encode())
        else:
            with write(c):
                deadline=c.execute('select deadline from session_turn where turn=?',(t,)).fetchone()[0]
                ok=millis()<deadline and len(enc(x['answer']))<cap.RESULT_BYTES and au.legal(self.h,k)
                result=cap.finish(self.h,k,'OK' if ok else 'LATE_OR_LIMIT',x['answer'] if ok else None,x['id'])
                c.execute("update calls05 set stage='settled' where id=?",(x['id'],))
                au.audit(c,'commit',a,x['id'],dict(provider=p,decision=result,key=k))
        note(c,a,None)
        self.point('applied' if p=='GPT' else 'tool_ready',k)
        return True
    def progress(self,w):
        c=self.c;k=w['req'];actor=w['actor'];t=w['turn']
        request=c.execute('select * from model_request where request_id=?',(k,)).fetchone()
        g=record(c,k,'GPT')
        if g and g['stage']=='answered':return self.finish_call(g)
        if g and g['stage'] in ('no_decision','unsent'):return r1.complete_without_action(self,w,g)
        if g and g['stage']=='rejected':return r1.known_reject(self,w,g)
        if g and g['stage'] in ('sent','unknown'):return False
        if not active(c):return False
        if request['state']=='continue':
            tool=record(c,k,'DS')
            if tool and tool['stage']=='answered':return self.finish_call(tool)
        if request['state']=='continue' and millis()>=c.execute("select deadline from session_turn where turn=?",(t,)).fetchone()[0]:
            with write(c):
                self.release_return(k)
                c.execute("update host_turn set phase='invalid',reason='turn_limit' where op=? and phase='unknown'",(t,))
                au.audit(c,'bounded_stop',actor,k,dict(reason='turn_limit'))
                au.clear_terminal(c,t)
            return True
        if not au.legal(self.h,k):
            if g and g['stage'] in ('unknown','sent'):return False
            return self.blocked(k,'授权变化，已阻止后续请求')
        if request['state']=='unknown':
            if g and g['stage'] not in ('held','blocked'):return False
            paid=c.execute('select state from fee_ops where op=?',(request['fee_op'],)).fetchone()
            if paid[0]=='released':
                if enough(c,'GPT',actor,time.time(),return_to=t) or self.h.ledger.summary()['blocked']:return False
                with write(c):
                    assert not c.execute("select 1 from calls05 where req=? and stage not in ('blocked','held')",(k,)).fetchone()
                    c.execute("update fee_ops set state='sent' where op=? and state='released'",(request['fee_op'],))
            try:body=self.compose(w) if not g else g['request']
            except ValueError:return self.blocked(k,'输入超限或不适于外发')
            expiry=receipt(self.h,k)['expires']
            state=self.next_call(k,'GPT',body,expiry)
            if state=='answered':return self.finish_call(record(c,k,'GPT'))
            if state=='limit':
                r1.park_existing(self,w,body);return True
            if state in ('no_decision','unsent'):return r1.complete_without_action(self,w,record(c,k,'GPT'))
            if state=='rejected':return r1.known_reject(self,w,record(c,k,'GPT'))
            if state in ('expired','denied'):return self.blocked(k,state)
            return False
        if request['state']!='continue':return False
        q=json.loads(request['query'])
        if q.get('tool')==cap.TOOL:
            if enough(c,'GPT',actor,time.time(),return_to=t)=='等待频率窗口':return False
            z=c.execute('select * from consult where req=?',(k,)).fetchone()
            if not z:
                cap.ensure(self.h,k)
                z=c.execute('select * from consult where req=?',(k,)).fetchone()
            x=record(c,k,'DS')
            if z['status']=='reserved':
                if x and x['stage'] in ('no_decision','unsent'):cap.finish(self.h,k,'NO_ANSWER',None,x['id'])
                elif x and x['stage'] in ('unknown','sent','rejected'):cap.finish(self.h,k,'REFUSED' if x['stage']=='rejected' else 'UNCONFIRMED',None,x['id'])
                else:
                    deadline=c.execute('select deadline from session_turn where turn=?',(t,)).fetchone()[0]
                    stage=self.next_call(k,'DS',dsbody(z['question'],tempo.current(c,actor)['ds_output'],model=self.models['DS']),min(millis()+120000,(deadline+millis())//2))
                    if stage=='answered':return self.finish_call(record(c,k,'DS'))
                    if stage=='paused':return False
                    call=record(c,k,'DS')
                    cap.finish(self.h,k,'NO_RETURN' if stage=='no_room' else 'NO_ANSWER' if stage in ('no_decision','unsent') else 'REFUSED' if stage=='rejected' else 'NOT_AVAILABLE' if stage!='unknown' else 'UNCONFIRMED',None,call['id'] if call else None)
        if enough(c,'GPT',actor,time.time(),return_to=t):
            note(c,actor,enough(c,'GPT',actor,time.time(),return_to=t));return False
        if not active(c):return False
        new=self.s.advance(k)
        return bool(new)
    def pump(self):
        try:return self._pump()
        except r1.Price as e:
            r1.park(self,e);return True
    def _pump(self):
        c=self.c
        import correspond
        if active(c):correspond.tick(c,self.now())
        if not active(c):return False
        waiting=list(c.execute("""select w.* from wire05 w join host_turn t on t.op=w.turn
        where t.phase='unknown' and w.step=(select max(step) from wire05 where turn=w.turn) order by w.issued"""))
        for w in waiting:
            if not r1.ticket(c,w['actor']) and self.progress(w):return True
        if not active(c):return False
        when=self.now()
        ready=[]
        for a in 'AB':
            s=self.h.status(a,when)
            if s['status']=='budget':note(c,a,'本地计量有待核对的记录')
            if s['status']=='ready' and not r1.ticket(c,a):
                why=enough(c,'GPT',a,time.time())
                note(c,a,why)
                if not why:ready.append(a)
        if not ready:return False
        pkt=self.s.start(when,actors=ready)
        if not pkt:return False
        with write(c):au.audit(c,'poll',pkt['actor'],pkt['request_id'],{'now':when,'due':self.h._actor(pkt['actor'])['due'],'pid':os.getpid()})
        return True
    def drain(self):
        for i in range(80):
            if not self.pump():return
        raise RuntimeError('检查本地轮询上界')
