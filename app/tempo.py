"""Personal per-opportunity settings and private scheduling. No ability to raise a service budget."""
from dataclasses import asdict
import json
from march4.store import canonical,Denied,Unavailable

OPS=('pace',)
NAMES=()
KINDS=()
DEFAULT=dict(steps=8,tools=3,seconds=600,gpt_output=2048,ds_output=1024,effort='low')
RANGES=dict(steps=(1,32),tools=(0,12),seconds=(30,1800),gpt_output=(256,2048),ds_output=(128,1024))
EFFORTS=('low','medium','high','xhigh','max')
def install(c):
    c.execute('CREATE TABLE IF NOT EXISTS pace_choice(actor TEXT PRIMARY KEY,options TEXT NOT NULL,origin TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS plan_basis(actor TEXT,key TEXT,refs TEXT,PRIMARY KEY(actor,key))')
def checked(d):
    if set(d)!=set(DEFAULT) or d['effort'] not in EFFORTS:raise ValueError('unknown personal option')
    for k,(lo,hi) in RANGES.items():
        if type(d[k])!=int or not lo<=d[k]<=hi:raise ValueError('outside protocol bounds')
    return d
def current(c,a):
    r=c.execute('select options from pace_choice where actor=?',(a,)).fetchone()
    return checked(json.loads(r[0])) if r else DEFAULT.copy()
def bounds(c,a,base):
    from march4.wire import Limits
    d=current(c,a)
    return Limits(**dict(asdict(base),steps=d['steps'],units=d['steps'],tools=d['tools'],turn_ms=1000*d['seconds']))
def discover(c,t):return {'pace':'查 budget 了解本期原币可用额与本人设置。可在结束时用 pace 调整以后各轮的帧数、工具数、思考时限、输出和推理强度。'}
def describe(c,a):
    return dict(current=current(c,a),ranges=RANGES,effort=EFFORTS,example=dict(op='pace',steps=12,tools=4),
      use='各字段可单独调整，从本人下一次到场起生效。steps 包括结束帧。seconds 为整轮时限。gpt_output 与 ds_output 为最大输出 token。只查预算不影响合法操作，不会自动安排下次到场。')
def validate_action(x):
    if len(x)<2:raise ValueError('empty pace')
    checked({**DEFAULT,**{k:v for k,v in x.items() if k!='op'}})
def validate_batch(c,t,config,out):
    commands=[q for q in out.get('actions',[]) if q['op']=='pace']
    if len(commands)>1:return 'invalid_choice'
def apply(h,t,x):
    import personal
    a=t['actor'];c=h.db;cfg=current(c,a)
    cfg.update({k:v for k,v in x.items() if k!='op'})
    c.execute('insert or replace into pace_choice values(?,?,?)',(a,canonical(checked(cfg)),t['op']))
    personal.receipt(c,t,'pace','self',t['revision'],'pace',refs=[])
def personal_only(c,t):
    from personal import observations
    for view in observations(c,t):
        if 'heartbeat' in view:
            if set(view)-{'heartbeat','orientation','space_view','scope'}:return False
            if view.get('space_view') in ('hidden','partial'):return False
        else:
            ob=view.get('observation',{})
            if ob.get('lookup',ob.get('tool')) not in {'self','status','desk_help','capabilities','trial','run','rule','rule_source','automation','budget'}:return False
            if ob.get('lookup')=='automation' and ob.get('result',{}).get('items'):return False
    return True
def plan_sources(c,a,key):
    r=c.execute('select refs from plan_basis where actor=? and key=?',(a,key)).fetchone()
    return json.loads(r[0]) if r else []
def bind_plan(c,t,action):
    import personal
    a=t['actor'];k=action['key']
    # Neither a renamed plan nor a revision can lose a protected source.
    refs=set(tuple(x) for x in plan_sources(c,a,k)+personal.proof(c,t))
    c.execute('insert or replace into plan_basis values(?,?,?)',(a,k,canonical(sorted(refs))))
def plan_refs(c,a,data):
    refs=[]
    for item in data.get('items',[data]):
        if 'key' in item:refs.extend(plan_sources(c,a,item['key']))
    return refs
def plan_page(c,t,q,limit):
    from march4 import agenda
    import personal
    def allowed(key):return personal.ok(c,t['actor'],plan_sources(c,t['actor'],key))
    if 'key' in q:
        if not allowed(q['key']):raise Unavailable()
        return agenda.read(c,t,q,limit)
    # Filter before pagination. An opaque or withdrawn key cannot escape as a cursor.
    return agenda.read(c,t,q,limit,visible=allowed)
