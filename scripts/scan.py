"""Index a normalized execution scope without copying message bodies."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
import re

SECRET = re.compile(
    r"(?i)\b(?:sk-(?:lf-|ant-|proj-)?[\w-]{12,}|sk_(?:live|test)_\w{10,}|glpat-[\w-]{15,}|pk-lf-[\w-]{10,}|gh[pousr]_[\w-]{15,}|github_pat_\w{15,}|xox[abprs]-[\w-]{10,}|AIza[\w-]{30,}|AKIA[A-Z0-9]{16}|bearer\s+(?=[\w.~-]*\d|[\w.~-]{20,})[\w.~-]{8,})"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b[a-z][a-z0-9+.-]{0,20}://[^\s/:@\"']{1,200}:[^\s/@\"']{3,200}@"
    r"|(?:password|passwd|api[_-]?key|secret|密码)\s*[:=]\s*(?![\u4e00-\u9fff])[^\s\[\]<>\"'\\]{4,}"
    r"|--(?:password|passwd|token|secret|api-key)[= ][^\s\[<\"']{4,}"
    r"|(?-i:\b[A-Z0-9_]*(?:_KEY|_PASS|_SECRET|_TOKEN)\s*=\s*)[^\s\[<\"'$]{6,}")

def read(path):
    def unique(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:
                raise ValueError("JSON 对象包含重复键 "+k)
            obj[k]=v
        return obj
    text=Path(path).read_text(encoding='utf-8-sig')
    data=json.loads(text,object_pairs_hook=unique)
    # A tool that cuts its output by length can leave half of a character behind, which no file can store.
    return mend(data) if re.search(r'\\u[dD][89a-fA-F]',text) else data

def mend(value):
    if isinstance(value,str):return value.encode('utf-16','surrogatepass').decode('utf-16','replace')
    if isinstance(value,list):return [mend(v) for v in value]
    return {mend(k):mend(v) for k,v in value.items()} if isinstance(value,dict) else value

def require(condition, msg):
    if not condition:
        raise ValueError(msg)

def ident(v):
    return isinstance(v,str) and bool(v.strip())

def scan(data):
    tid=data.get('trace_id')
    require(ident(tid),'需要 trace_id')
    source=data.get('nodes')
    require(isinstance(source,list) and source,'需要非空 nodes 数组')
    nodes={}
    requests=defaultdict(list)
    responses=defaultdict(list)
    gaps=[]
    for x in source:
        i=x.get('id')
        require(ident(i) and i not in nodes,'节点 ID 为空或重复 '+str(i))
        require(x.get('trace_id',tid)==tid,'混入其他 Trace '+i)
        kind=x.get('kind')
        require(kind in ['root','model','tool','agent','retriever','other','user','system','skill','state'],'未知 kind '+i)
        parent=x.get('parent_id')
        require(parent is None or ident(parent),'parent_id 无效 '+i)
        n=dict(kind=kind,parent=parent,alias=str(x.get("alias") or ""),time=str(x.get('time','')),name=str(x.get('name') or kind),
               title=str(x.get('title') or x.get('name') or kind),flags=[],links=[])
        nodes[i]=n
        calls=x.get('calls',[])
        require(isinstance(calls,list) and (not calls or kind in ('model','agent','root')) and all(ident(c) for c in calls),'calls 须为非空字符串组成的数组 '+i)
        for c in calls:
            requests[c].append(i)
        call=x.get('call_id')
        if call is not None:
            require(ident(call) and kind in ('tool','skill','retriever'),'call_id 应绑定工具结果 '+i)
            responses[call].append(i)
            n['call']=call
        elif kind=='tool' and not x.get('plain_span'):
            gaps.append(i+' 缺少调用 ID')
        if kind in ('model','root','tool') and (x.get('input') is None or x.get('input')==''):
            n['flags'].append('输入缺失')
        if kind in ('model','root','tool') and (x.get('output') is None or x.get('output')=='' and kind!='tool') and not calls:
            n['flags'].append('结果缺失')
        inp=str(x.get('input',''))
        out=str(x.get('output',''))
        if x.get('history_omitted') or 'earlier message(s) omitted' in inp:
            n['flags'].append('历史省略')
        if x.get('truncated') or 'warning: truncated output' in out.lower():
            n['flags'].append('输出截断')
        if str(x.get('status','')).lower() in ('error','failed','timeout','aborted','cancelled'):
            n['flags'].append('源状态异常')
    aliases=[n['alias'] or 'N'+str(pos) for pos,n in enumerate(nodes.values(),1)]
    require(len(aliases)==len(set(aliases)),'显示编号重复')
    roots=[i for i,n in nodes.items() if not n['parent']]
    if len(roots)!=len(data.get('segments') or [data]):
        gaps.append('顶层节点数量 '+str(len(roots))+'，核对边界')
    for source in (data.get('segments') or [data]):
        meta=source.get('source',{})
        t=source.get('trace_id','')
        trace_nodes=[n for n in data['nodes'] if n.get('source_trace_id',tid)==t]
        roots_in_trace=[n for n in trace_nodes if n['kind']=='root' or n.get('root_observation')]
        if len(roots_in_trace)!=1:gaps.append(t+' 根记录缺失或存在歧义，不能自行拼造任务输入输出')
        elif roots_in_trace[0].get('output') is None:gaps.append(t+' 缺少根输出，应区分末次模型回复与最终交付')
        starts=[n.get('started_ms') for n in trace_nodes if n.get('started_ms') is not None]
        if len(starts)!=len(trace_nodes):gaps.append(t+' 时间信息不全，顺序以输入为准')
        if starts!=sorted(starts):gaps.append(t+' 开始时间存在逆序，需结合调用和回执校对')
        if meta.get('cursorOpen'):gaps.append(t+' 还有后续分页，不能断言已完整采集')
        if meta.get('expected') is not None and meta['expected']!=meta.get('received'):
            gaps.append(t+' 来源声明数量与导入数不一致')
    begins=[min((n['started_ms'] for n in data['nodes'] if n.get('source_trace_id',tid)==s.get('trace_id') and n.get('started_ms') is not None),default=None) for s in data.get('segments') or []]
    begins=[b for b in begins if b is not None]
    if begins!=sorted(begins):gaps.append('各轮的先后和开始时间对不上，核对 traces 的顺序')
    for m in data.get('missing') or []:gaps.append(m['after'][:8]+' 这一轮之后有缺失：'+m['note'])
    checked=set()
    for i,n in nodes.items():
        if n['parent'] and n['parent'] not in nodes:
            gaps.append(i+' 缺少父节点')
        path=set()
        p=i
        while p in nodes and p not in checked:
            require(p not in path,'父子引用成环 '+p)
            path.add(p)
            p=nodes[p]['parent']
        checked.update(path)
    positions={k:j for j,k in enumerate(nodes)}
    paired=0
    for c in sorted(set(requests)|set(responses)):
        a,b=requests[c],responses[c]
        if len(a)==len(b)==1 and positions[a[0]]<positions[b[0]]:
            nodes[a[0]]['links'].append(b[0])
            nodes[b[0]]['links'].append(a[0])
            paired+=1
        else:
            gaps.append('调用未唯一配对 '+', '.join(a+b))

    limited=sum(any(flag in ('历史省略','输出截断','输入缺失','结果缺失') for flag in n['flags']) for n in nodes.values())
    return dict(trace_id=tid,nodes=nodes,paired=paired,gaps=gaps,limited=limited,
                counts=dict(Counter(n['kind'] for n in nodes.values())))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace')
    parser.add_argument('index')
    args=parser.parse_args()
    require(Path(args.index).resolve()!=Path(args.trace).resolve(),'不能覆盖原始 trace')
    result=scan(read(args.trace))
    Path(args.index).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(result['counts'],'唯一匹配',result['paired'],'结构缺口',len(result['gaps']),'内容有限节点',result['limited'])
