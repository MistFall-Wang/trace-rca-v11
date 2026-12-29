"""Find a quoted passage in the record and tell who said it."""
import json
import re
from intake import decoded
from facts import flat,squeeze,WORKERS
from reader import leaves

NEGATION=re.compile(r"(?:(?:尚未|没有?|未能?|不(?:能|会|要|该|是|再|曾|必|可)?|无法|并非|并未|从未|勿|没必要|用不着|(?:^|(?<=[\s，。；！？、“\x22'（(先请可千万你您就也都又还并而且]))别|\b(?:never|not|cannot|no|without)|n't)\s*(?:再|曾|经|被|直接|完全|真的|yet|been|be)?|(?:不需要|不用|无需|不想|禁止|拒绝|不允许|不准|不得|不同意|取消|停止|避免|严禁|切勿)[^，。！？；,.!?;\n]{0,4})\s*$",re.I)
QUOTES=re.compile(r'“([^“”]{6,})”|「([^「」]{6,})」|『([^『』]{6,})』|"([^"\n]{6,})"|‘([^‘’]{6,})’')

def value_at(node,path):
    if node is None or not path.startswith('/'):raise ValueError('字段路径要以 / 开头')
    value=node
    for k in path[1:].split('/'):
        k=k.replace('~1','/').replace('~0','~')
        if isinstance(value,list) and k.isdigit() and int(k)<len(value):value=value[int(k)]
        elif isinstance(value,dict) and k in value:value=value[k]
        else:raise ValueError('字段不存在 '+path)
    return value

def located(value,excerpt):
    """The passage as shown to the analyst and the few characters before it, or None. Only white space and JSON escaping may differ."""
    text=flat(value)
    at=text.find(excerpt)
    if at<0:
        loose=re.search(r'\s+'.join(re.escape(p) for p in excerpt.split()),text)
        if loose:at,excerpt=loose.start(),loose[0]
    if at>=0:return excerpt,text[max(0,at-10):at]
    form=excerpt
    for _ in range(3):
        for _,t in leaves(value,''):
            if form in t:return excerpt,t[max(0,t.find(form)-10):t.find(form)]
        form=json.dumps(form,ensure_ascii=False)[1:-1]
    return None

def speaker(node,path,text=''):
    """Who said the passage: the last message role met on the way to it."""
    role,value=None,node
    if path.split('/')[1] in ('error','status_message'):return 'tool'
    if isinstance(node.get(path.split('/')[1]),str):value=dict(node,**{path.split('/')[1]:decoded(node[path.split('/')[1]])})
    returned=lambda v:isinstance(v,dict) and v.get('type') in ('tool_result','function_call_output')
    for k in path[1:].split('/'):
        k=k.replace('~1','/').replace('~0','~')
        try:value=value[int(k)] if isinstance(value,list) else value[k]
        except (KeyError,IndexError,ValueError,TypeError):break
        if returned(value):return 'tool'
        if isinstance(value,dict) and value.get('role'):role=value['role']
    # A provider may wrap tool results in a message of the user. The words in them are the tool's.
    inside=lambda v:v.get('content') if isinstance(v,dict) and isinstance(v.get('content'),list) else v if isinstance(v,list) else []
    def voice(m):
        rows=[p for p in inside(m) if returned(p)]
        return 'tool' if rows and (not text or any(squeeze(text) in squeeze(flat(p.get('content',p.get('output')))) for p in rows)) else m.get('role')
    if role:return 'tool' if role=='user' and voice(value if isinstance(value,dict) else dict(role=role,content=value))=='tool' else role
    field=path.split('/')[1]
    talk=value if isinstance(value,list) else value.get('messages') if isinstance(value,dict) else None
    if text and isinstance(talk,list) and any(isinstance(m,dict) and m.get('role') for m in talk):
        held={voice(m) for m in talk if isinstance(m,dict) and m.get('role') and squeeze(text) in squeeze(flat(m.get('content',m)))}
        return held.pop() if len(held)==1 else 'mixed'
    if field in ('selection','clarification') or node['kind']=='user':return 'user'
    if field=='usage':return 'record'
    if node['kind']=='root':return 'user' if field=='input' else 'assistant'
    if node['kind'] in ('model','agent') and field=='output':return 'assistant'
    if node['kind'] in WORKERS and field=='input':return 'call'
    return 'tool' if node['kind'] in WORKERS+('state',) else None

def whole_line(text,quote):
    """A short passage may stand alone when it is a line or a sentence of its own."""
    return bool(re.search(r'(?:^|[\n。！？；!?;：:，,])\s*'+re.escape(quote)+r'\s*(?:$|[\n。！？；!?;，,])',text))

def in_order(parts,text):
    at=0
    for p in parts:
        at=text.find(p,at)
        if at<0:return False
        at+=len(p)
    return True
