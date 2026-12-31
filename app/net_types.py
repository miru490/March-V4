"""Portable subset of NET40 ports. Pure data validation, canonical encoding and checksums."""
from __future__ import annotations
from dataclasses import asdict,dataclass,replace
from hashlib import sha256
import copy,json,math,re,unicodedata
from itertools import combinations
MAX_PORTS=12
MAX_REVISIONS=64
RIGHTS=("read","retain","train","display","forward")
KINDS=("real","integer","flag")
TOKEN=re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,47}\Z")
class Refusal(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)
def need(test,code):
    if not test:raise Refusal(code)
def exact(keys,o,code):
    need(type(o) is dict and o.keys()==set(keys),code)
def number(x):
    need(type(x) in (float,int) and -1e12<=x<=1e12 and math.isfinite(x),"non-finite-or-outsize")
    return float(x)
def nat(n,zero=True):
    need(type(n) is int and int(not zero)<=n<=2**48,"index")
    return n
def flag(x):
    need(type(x) is bool,"boolean")
    return x
def word(s):
    need(isinstance(s,str) and bool(TOKEN.fullmatch(s)),"identifier")
    return s
def wire(x):
    return json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
def sha(x):return sha256(wire(x)).hexdigest()
