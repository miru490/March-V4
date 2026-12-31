"""A small mutable tanh graph. It is not coupled to the number or names of optional measurements."""
from net_types import need,exact,nat,number,flag,word,sha,Refusal,wire
import math,copy,random
def sigmoid(x):
    t=math.exp(-abs(x))
    return 1./(1.+t) if x>=0 else t/(1+t)
def risk(p):return int(p>=.5)
def dot(a,b):return sum(x*y for x,y in zip(a,b,strict=True))
def evaluate(x,w):
    return math.tanh(sum(a*b for a,b in zip(x,w))+w[-1])
def cells(x,weights):return [evaluate(x,w) for w in weights]
def opt(lr,mu,decay):
    need(0<number(lr)<=.5 and 0<=number(mu)<.995 and 0<=number(decay)<=.1,"optimizer")
    return [float(x) for x in (lr,mu,decay)]
class Mesh:
    """The final element of each row is the bias. Weights and velocity are individually addressable."""
    def __init__(self,inputs,hidden,seed,rate=.021,momentum=.50,decay=.00025):
        self.columns=list(inputs);d=len(self.columns);h=nat(hidden,False)
        need(0<d<=64 and h<=64,"size")
        rng=random.Random(seed)
        self.ids=list(range(h));self.next=h;self.revision=0;self.count=0;self.params=opt(rate,momentum,decay)
        self.W=[[rng.gauss(0.,.85/math.sqrt(d)) for _ in range(d)]+[rng.gauss(0,.18)] for _ in range(h)]
        self.V=[rng.gauss(0,.5/math.sqrt(h)) for _ in range(h)]+[0.]
        self.M=[[0.]*(d+1) for _ in range(h)];self.N=[0.]*(h+1)
        self.mask=[[True]*d for _ in range(h)]
        self.check()
    def check(self):
        d=len(self.columns);h=len(self.W)
        need(type(self.columns) is list and all(isinstance(t,str) and 1<=len(t)<=180 for t in self.columns)
             and len(set(self.columns))==d and 0<d<=64,"graph inputs")
        need(type(self.ids) is list and len(set(self.ids))==h==len(self.ids) and 1<=h<=64 and h*(d+2)+1<=1536,"size")
        need(all(nat(v)<nat(self.next) for v in self.ids),"ids")
        nat(self.revision);nat(self.count);need(self.params==opt(*self.params),"optimizer")
        need(len(self.V)==len(self.N)==h+1 and len(self.M)==len(self.mask)==h,"state shape")
        for w,m,a in zip(self.W,self.M,self.mask):
            need(len(w)==len(m)==d+1 and len(a)==d and all(type(v) is bool for v in a) and any(a),"isolated cell")
            for j,enabled in enumerate(a):need(enabled or (w[j]==0. and m[j]==0.),"masked value")
        for v in [*self.W,*self.M,self.V,self.N]:
            need(type(v) is list and all(abs(number(f))<=1e6 for f in v),"invalid parameters")
        return self
    @staticmethod
    def from_old(data,columns):
        need(data["schema"]==1 and data["kind"]=="nonlinear" and data["d"]==len(columns) and data["enabled"] and data["learning"],"legacy graph")
        need(all(type(v) is int and v in (0,1) for row in data["mask"] for v in row),"legacy mask")
        t=data["opt"]
        state=dict(columns=list(columns),ids=data["ids"],next=data["next_id"],revision=data["revision"],count=data["updates"],
             W=data["w"],M=data["m"],V=data["v"],N=data["n"],params=opt(t["lr"],t["mu"],t["decay"]),
             mask=[[bool(z) for z in row] for row in data["mask"]])
        return Mesh.restore(state)
    @classmethod
    def restore(cls,d):
        exact(("columns","ids","next","revision","count","params","W","V","M","N","mask"),d,"mesh signature")
        obj=cls.__new__(cls)
        obj.__dict__.update(copy.deepcopy(d))
        return obj.check()
    def state(self):return copy.deepcopy(self.__dict__)
    def architecture(self):
        return dict(inputs=list(self.columns),hidden=list(self.ids),edges=[(idx,key) for idx,bits in zip(self.ids,self.mask)
                     for key,open_ in zip(self.columns,bits) if open_],cold=[name for j,name in enumerate(self.columns) if not any(row[j] for row in self.mask)])
    def parameters(self):return len(self.W)*(len(self.columns)+2)+1
    def edited(self,action,*,expected):
        need(expected==[self.revision,self.count,sha(self.state())],"stale-graph")
        op=action.get("op");out=Mesh.restore(self.state())
        if op=="add":
            exact(("op","columns"),action,"add")
            values=action["columns"]
            need(type(values) is list and 1<=len(values)<=24 and not any(q in out.columns for q in values),"new columns")
            out.columns.extend(values)
            for w,m,a in zip(out.W,out.M,out.mask):
                w[-1:-1]=[0.]*len(values);m[-1:-1]=[0.]*len(values);a.extend([True]*len(values))
        elif op=="remove":
            exact(("op","column"),action,"remove")
            need(action["column"] in out.columns,"missing input")
            i=out.columns.index(action["column"]);out.columns.pop(i)
            for array in (out.W,out.M,out.mask):
                for row in array:row.pop(i)
        elif op in ("split","prune"):
            exact(("op","node"),action,"row")
            node=nat(action["node"]);need(node in out.ids,"missing node")
            i=out.ids.index(node)
            if op=="split":
                out.ids.append(out.next);out.next+=1
                for array in (out.W,out.M,out.mask):array.append(array[i].copy())
                for array in (out.V,out.N):
                    array[i]/=2
                    array.insert(-1,array[i])
            else:
                for array in (out.ids,out.W,out.M,out.mask,out.V,out.N):array.pop(i)
        elif op=="edge":
            exact(("op","node","column","open","value"),action,"edge")
            need(nat(action["node"]) in out.ids and action["column"] in out.columns,"edge location")
            i=out.ids.index(action["node"]);j=out.columns.index(action["column"])
            enabled=flag(action["open"]);v=number(action["value"])
            need(out.mask[i][j]!=enabled and abs(v)<=3 and (enabled or v==0),"edge request")
            out.mask[i][j]=enabled;out.W[i][j]=v;out.M[i][j]=0.
        else:raise Refusal("invalid edit")
        out.revision+=1
        return out.check()
    def ticket(self):return [self.revision,self.count,sha(self.state())]
    def forward(self,x):
        need(len(x)==len(self.columns),"feature shape")
        h=cells(x,self.W)
        raw=sum(a*b for a,b in zip(h,self.V))+self.V[-1]
        return sigmoid(raw),raw,h
    def step(self,x,y):
        need(type(y) is int and y in (0,1),"binary")
        a,b,d=self.params
        p,base,h=self.forward(x)
        e=p-y
        for i,v in enumerate(h):
            gw=e*self.V[i]*(1.-v*v);w=self.W[i];m=self.M[i]
            for j,t in enumerate(x):
                if self.mask[i][j]:
                    m[j]=b*m[j]+(gw*t+d*w[j]);w[j]-=a*m[j]
            m[-1]=b*m[-1]+(gw+d*w[-1]);w[-1]-=a*m[-1]
            self.N[i]=b*self.N[i]+(e*v+d*self.V[i]);self.V[i]-=a*self.N[i]
        self.N[-1]=b*self.N[-1]+(e+d*self.V[-1]);self.V[-1]-=a*self.N[-1]
        self.count+=1
        return p
    def predict(self,x):
        values=[number(t) for t in x]
        need(all(abs(t)<=12 for t in values),"domain")
        return self.forward(values)[0]
    def erase_velocity(self):
        for a in [*self.M,self.N]:a[:]=[0.]*len(a)
