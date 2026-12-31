"""Non-network checks, shared by local preparation and dispatch. No echo of sensitive input."""
import json,re
SUSPECT=(
    ('网址',re.compile(r'(?i)(?:https?|ftp)://|www\.[a-z0-9]')),
    ('文件路径',re.compile(r'(?i)(?:[a-z]:[/\\]|\\\\[a-z0-9_.-]+\\|/(?:Users|home|tmp|var|mnt|etc|root|opt)/|file:/)')),
    ('凭据或系统标记',re.compile(r'(?i)(?:api[_-]?key|bearer\s+|sk-[\w-]{12,}|March_V4|Stage08|RUN\.lock|request_id|model_request|fee_op|host_turn|admin_record)')),
)
def local_only(s):
    """Private local draft only. Never use this as clearance for model input."""
    if type(s) is not str:raise ValueError('需要文字')
    for i,line in enumerate(s.splitlines(),1):
        if re.search(r'(?i)(?:api[_-]?key\s*[:=]|bearer\s+\S+|sk-[\w-]{12,})',line):
            raise ValueError(f'第 {i} 行疑似含凭据，请先移除。')
    if any(not ch.isprintable() and ch not in '\n\t\r\u3000' for ch in s):raise ValueError('请去掉不可显示的控制字符')
def precheck(s):
    """Content intended for a model or another recipient needs the outbound check too."""
    local_only(s)
    for i,line in enumerate(s.splitlines(),1):
        for category,pattern in SUSPECT:
            if pattern.search(line):raise ValueError(f'第 {i} 行含{category}，模型请求无法处理。请保留私人原稿，移除这些内容后再提交。')
def sendable(s):
    try:precheck(s)
    except (TypeError,ValueError):return False
    return True
def _unambiguous(pairs):
    result=dict(pairs)
    if len(result)!=len(pairs):raise ValueError('duplicate field')
    return result

def _safe_tree(value):
    # Inspect actual strings, including keys. Never strip or alter the outgoing message.
    if isinstance(value,str):
        return not any(pattern.search(value) for _,pattern in SUSPECT)
    if isinstance(value,dict):
        return all(_safe_tree(k) and _safe_tree(v) for k,v in value.items())
    if isinstance(value,list):
        return all(_safe_tree(v) for v in value)
    return True

def safe_body(data):
    """Check GPT input fields at their original text boundary.

    A user message is an envelope followed by a JSON-encoded march/2 packet.
    A response in the next request is another JSON document. Consecutive
    transport escapes are not part of the underlying file or URL spelling.
    """
    try:
        text=data.decode('utf8')
        outer=json.loads(text,object_pairs_hook=_unambiguous)
        if not isinstance(outer,dict):return False
        messages=outer.pop('input')
        if not _safe_tree(outer) or not isinstance(messages,list) or not messages:return False
        for index,entry in enumerate(messages):
            if not isinstance(entry,dict) or set(entry)!={'role','content'}:return False
            expected='system' if index==0 else 'user' if index%2 else 'assistant'
            s=entry['content']
            if entry['role']!=expected or not isinstance(s,str):return False
            if expected=='system':
                if not _safe_tree(s):return False
                continue
            if expected=='user':
                prefix,sep,s=s.partition('\n')
                if not sep or not _safe_tree(prefix):return False
            obj=json.loads(s,object_pairs_hook=_unambiguous)
            if not isinstance(obj,dict) or not _safe_tree(obj):return False
            if expected=='user' and (obj.get('protocol')!='march/2' or not isinstance(obj.get('view'),dict)):return False
        return len(messages)%2==0
    except (ValueError,TypeError,KeyError,RecursionError,AttributeError):
        return False
