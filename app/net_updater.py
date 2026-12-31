"""Explicit learning components. JSON selects a bounded method, never code. Rows arrive in authorization order."""
from net_types import math,need,exact,flag,nat,number,sha,copy
from net_mesh import sigmoid
from dataclasses import dataclass,asdict
@dataclass(frozen=True)
class Teaching:
    family:str="momentum"
    rate:float=.085
    momentum:float=.2
    decay:float=.0008
    filter:str="all"
    revision:int=1
    def __post_init__(self):
        need(self.family in ("momentum","rms","projection"),"learning rule")
        need(self.filter in ("all","uncertain","mistakes"),"sampling rule")
        need(type(self.revision) is int and self.revision==1,"rule edition")
        need(1.e-5<=number(self.rate)<=.45 and 0<=number(self.momentum)<=.9 and 0<=number(self.decay)<=.01,"hyperparameters")
    @classmethod
    def parse(cls,q):
        exact(cls.__annotations__,q,"method fields")
        return cls(**q)
    def signature(self):return sha(asdict(self))
    def definition(self):return asdict(self)
    def allowed(self,issued,y):
        if self.filter=="all":return True
        if self.filter=="mistakes":return (issued>=.5)!=y
        return .25<=issued<=.75 or (issued>=.5)!=y
def method(name):
    if type(name) is dict:return Teaching.parse(name)
    defaults={"ordinary":Teaching("momentum"),"rms":Teaching("rms",.041,.15),
              "conflict":Teaching("projection",.085,.2),"mistakes":Teaching("momentum",filter="mistakes"),
              "uncertain":Teaching("momentum",filter="uncertain")}
    need(type(name) is str and name in defaults,"no component")
    return defaults[name]
class Residual:
    """One or more explicitly named inputs add to a separately forecast logit.
    A missing prerequisite omits that coordinate; no momentum or decay step is taken on a missing coordinate.
    """
    def __init__(self,columns,rule):
        keys=list(columns)
        need(1<=len(keys)<=128 and all(isinstance(v,str) and v for v in keys) and len(set(keys))==len(keys),"ordered coordinates")
        self.columns=keys
        self.rule=rule
        n=len(keys)
        self.weight=[0.]*n;self.velocity=[0.]*n;self.moment=[0.]*n;self.past=[0.]*n
        self.trained=[0]*n;self.updates=0;self.received=0;self.dropped=0
    def state(self):
        return dict(columns=self.columns.copy(),rule=self.rule.definition(),weight=self.weight.copy(),velocity=self.velocity.copy(),
            moment=self.moment.copy(),past=self.past.copy(),trained=self.trained.copy(),updates=self.updates,received=self.received,dropped=self.dropped)
    @classmethod
    def restore(cls,doc):
        exact(("columns","rule","weight","velocity","moment","past","trained","updates","received","dropped"),doc,"state")
        out=cls(doc["columns"],Teaching.parse(doc["rule"]))
        for k in ("weight","velocity","moment","past","trained"):
            seq=doc[k];need(type(seq) is list and len(seq)==len(out.columns),"bad state width")
            v=[nat(x) if k=="trained" else number(x) for x in seq];setattr(out,k,v)
        for k in ("updates","received","dropped"):setattr(out,k,nat(doc[k]))
        need(out.received==out.updates+out.dropped and all(v<=out.updates for v in out.trained) and all(v>=0 for v in out.moment),"counts")
        need(out.rule.family=="rms" or not any(out.moment),"moment state")
        need(out.rule.family=="projection" or not any(out.past),"history state")
        need(sha(doc)==sha(out.state()),"not canonical")
        return out
    def offset(self,values):
        return sum(w*x for w,x in zip(self.weight,values,strict=True) if x is not None)
    def issue(self,base,values):
        return sigmoid(base+self.offset(values))
    def feed(self,base,values,issued,y):
        need(type(y) is int and y in (0,1) and 0<=issued<=1,"training")
        r=self.rule;self.received+=1
        current=[i for i,v in enumerate(values) if v is not None]
        if not current or not r.allowed(issued,y):
            self.dropped+=1
            return False
        error=self.issue(base,values)-y
        grad=[error*values[j]+r.decay*self.weight[j] for j in current]
        if r.family=="projection":
            prior=[self.past[j] for j in current]
            cross=sum(a*b for a,b in zip(grad,prior))
            norm=sum(g*g for g in prior)
            multiplier=.7*min(cross,0)/(1.e-6+norm)
            adjusted=[g-multiplier*b for g,b in zip(grad,prior)]
            for j,g in zip(current,grad):self.past[j]=.75*self.past[j]+.25*g
            grad=adjusted
        for j,g in zip(current,grad):
            if r.family=="rms":
                self.moment[j]=.96*self.moment[j]+.04*g*g
                g/=math.sqrt(.01+self.moment[j])
            self.velocity[j]=r.momentum*self.velocity[j]+g
            self.weight[j]-=r.rate*self.velocity[j]
            self.trained[j]+=1
        self.updates+=1
        return True
    def changed(self,rule,keep=False):
        successor=Residual(self.columns,rule)
        if keep:successor.weight[:]=self.weight
        return successor
