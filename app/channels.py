"""Separate codecs. This module cannot dispatch."""
import json,hashlib,re,datetime
from release import GPT_MODEL as G, DS_MODEL as D
class ConfirmedUnsent(Exception):
    """The owning connector process durably closed its pre-POST attempt."""
def encode(d):return json.dumps(d,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':')).encode()
def fingerprint(b):return hashlib.sha256(b).hexdigest()
def dsbody(question,maximum=1024,*,model=D):
    return encode(dict(model=model,messages=[dict(role='user',content=question)],stream=False,thinking=dict(type='disabled'),max_tokens=maximum))
def validate(provider,b,*,model=None):
    if model is None:model=G if provider=='GPT' else D
    x=json.loads(b)
    if provider=='GPT':
        assert set(x)=={'model','input','stream','store','reasoning','max_output_tokens'}
        assert x['model']==model and x['store'] is False and x['stream'] is False and set(x['reasoning'])=={'effort'} and x['reasoning']['effort'] in ('low','medium','high','xhigh','max') and type(x['max_output_tokens']) is int and 256<=x['max_output_tokens']<=2048
        m=x['input']
        assert 2<=len(m)<=64 and [y['role'] for y in m]==['system']+['user','assistant']*(len(m)//2-1)+['user']
        assert all(set(y)=={'role','content'} and type(y['content'])==str for y in m)
    else:
        assert provider=='DS' and type(x['max_tokens']) is int and 128<=x['max_tokens']<=1024 and b==dsbody(x['messages'][0]['content'],x['max_tokens'],model=model) and 0<len(x['messages'][0]['content'].encode())<=1200
    assert __debug__ and encode(x)==b
def parse(provider,raw,http,maximum=None,*,model=None):
    """A conclusively metered terminal response may contain no usable action."""
    def fail(msg):return dict(state=msg,http=http)
    if http!=200:return fail({401:'auth',403:'forbidden',402:'credit',429:'rate'}.get(http,'http_error'))
    try:
        def unique(pairs):
            d=dict(pairs)
            if len(d)!=len(pairs):raise ValueError()
            return d
        def reject_constant(_):raise ValueError()
        x=json.loads(raw,object_pairs_hook=unique,parse_constant=reject_constant)
        if model is None:model=G if provider=='GPT' else D
        if provider not in ('GPT','DS') or x['model']!=model:return fail('wrong_model')
        if not isinstance(x['id'],str) or not x['id'].strip() or x.get('error') is not None:return fail('service_error')
        u=x['usage'];why=None;text=None
        high=2048 if provider=='GPT' else 1024
        if maximum is None:maximum=high
        if type(maximum)!=int or not 0<maximum<=high:return fail('usage')
        if provider=='GPT':
            if not re.fullmatch('resp_[A-Za-z0-9_-]+',x['id']):return fail('response_id')
            if type(x['output'])!=list:return fail('ambiguous')
            m=[q for q in x['output'] if q['type']!='reasoning']
            if x.get('status')=='incomplete':
                reason=x['incomplete_details']['reason']
                if reason not in ('max_output_tokens','content_filter'):return fail('incomplete')
                if len(m)>1 or any(q['type']!='message' or q['role']!='assistant' or
                    q.get('status','incomplete') not in ('completed','incomplete') or type(q['content'])!=list for q in m):
                    return fail('ambiguous')
                why=reason
            elif x.get('status')=='completed' and x.get('incomplete_details') is None:
                if len(m)!=1 or m[0]['type']!='message' or m[0]['role']!='assistant' or m[0].get('status','completed')!='completed':return fail('ambiguous')
                c=m[0]['content']
                if type(c)!=list or len(c)!=1:return fail('refusal_or_multiple')
                if c[0]['type']=='output_text':text=c[0]['text']
                elif c[0]['type']=='refusal' and isinstance(c[0].get('refusal'),str) and c[0]['refusal'].strip():why='refusal'
                else:return fail('refusal_or_multiple')
            else:return fail('incomplete')
            i,o=u['input_tokens'],u['output_tokens']
            detail=u.get('input_tokens_details',{})
            cached=detail.get('cached_tokens',0)
            writes=detail.get('cache_write_tokens',detail.get('cache_creation_tokens',0))
            if 'cache_creation_tokens' in detail and writes!=detail['cache_creation_tokens']:return fail('usage')
        else:
            choices=x['choices']
            if type(choices)!=list or len(choices)!=1 or choices[0].get('index',0)!=0:return fail('ambiguous')
            c=choices[0];msg=c['message']
            if msg['role']!='assistant' or msg.get('tool_calls') or msg.get('function_call'):return fail('incomplete')
            if c['finish_reason'] in ('length','content_filter'):why=c['finish_reason']
            elif c['finish_reason']=='stop':
                if msg.get('refusal'):
                    if msg.get('content') or not isinstance(msg['refusal'],str):return fail('ambiguous')
                    why='refusal'
                else:text=msg['content']
            else:return fail('incomplete')
            i,o=u['prompt_tokens'],u['completion_tokens']
            cached=u.get('prompt_cache_hit_tokens',u.get('prompt_tokens_details',{}).get('cached_tokens',0))
            if u.get('prompt_cache_miss_tokens',i-cached)!=i-cached:return fail('usage')
            writes=0
        if not all(type(y)==int and y>=0 for y in [i,o,cached,writes,u['total_tokens']]) or i<1 or o<1 or cached+writes>i or i+o!=u['total_tokens'] or o>maximum:return fail('usage')
        data=dict(state='no_decision' if why else 'ok',http=200,model=x['model'],id_hash=fingerprint(x['id'].encode()),input=i,output=o,cache=cached,write=writes)
        if provider=='GPT':
            data['tier']=x.get('service_tier') if x.get('service_tier') in ('default','auto','priority','flex') else 'unknown'
        if why:
            data['reason']=why
            return data
        if not isinstance(text,str) or not text.strip():return fail('empty')
        if re.search(r'(?i)(?:sk-[a-z0-9_-]{12,}|bearer\s+|api[_-]?key)',text):return fail('private_pattern')
        return dict(data,answer=text,answer_sha=fingerprint(text.encode()))
    except (TypeError,ValueError,KeyError,IndexError,UnicodeError,AttributeError,RecursionError):return fail('malformed')
def prices(provider,v,stamp):
    if v.get('state')!='ok':return {'paid':None}
    i,o,k,w=(v[x] for x in ('input','output','cache','write'))
    if provider=='GPT':
        return dict(usd_est=(8*(i-k-w)+.4*k+10*w+40*o)/1e6,paid=None,assumed='Standard short 30m')
    t=datetime.datetime.fromtimestamp(stamp,datetime.UTC)
    peak=t.weekday()<5 and (1<=t.hour<4 or 6<=t.hour<10)
    factor=1 if peak else .5
    return dict(cny_est=factor*(2*(i-k)+.04*k+8*o)/1e6,usd_alternative=factor*(.30*(i-k)+.006*k+1.2*o)/1e6,paid=None,assumed='peak ceiling' if peak else 'off-peak')
