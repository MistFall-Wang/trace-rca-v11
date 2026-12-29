"""Local export adaptation. Preserve the full available observable fields before analysis."""
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
import hashlib
import json
from scan import require, ident

def decoded(value):
    if isinstance(value,str) and value.strip().startswith(('[','{')):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value

def timestamp(value):
    """Milliseconds. Seconds are told by their size, a time without a zone is read in this machine's zone, and a zero date is no time."""
    if isinstance(value,bool):return None
    if isinstance(value,str) and value.strip().replace('.','',1).isdigit():value=float(value)
    if isinstance(value,(int,float)):
        return int(value*1000) if 1e9<=value<1e11 else int(value) if value>0 else None
    if value:
        try:
            t=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            if t.year>1970:return int(t.timestamp()*1000)
        except (ValueError,OverflowError,OSError):
            pass
    return None

def iso(value):
    """The same moment in writing, or the value as it was when it is no time at all."""
    ms=timestamp(value)
    if ms is None:return '' if str(value or '').startswith('0001-01-01') else value
    return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat() if isinstance(value,(int,float)) and ms>1e11 else value

def order_key(x):
    t=x.get('started_ms')
    rank={'root':0,'user':1,'agent':2,'model':2,'tool':3,'retriever':3,'skill':3}.get(x['kind'],2)
    return (t is None,t if t is not None else 0,rank,x.get('sourceOrder',0))

def list_of_messages(v):
    v=decoded(v)
    if isinstance(v,dict):
        v=v.get('messages',v.get('history'))
    if not isinstance(v,list):
        return []
    return [m for m in v if isinstance(m,dict) and 'role' in m]

def call_records(v):
    v=decoded(v)
    if isinstance(v,list):
        return [c for m in v for c in call_records(m)]
    if not isinstance(v,dict):return []
    if v.get('type') in ('function_call','tool_use','tool_call') and (v.get('id') or v.get('call_id')):
        return [v]
    calls=v.get('tool_calls',v.get('toolCalls'))
    if isinstance(calls,list):return [c for c in calls if isinstance(c,dict)]
    for k in ('message','choices','additional_kwargs','output','content'):
        if k in v and isinstance(v[k],(dict,list)):
            found=call_records(v[k])
            if found:return found
    return []

def observed(row,pos):
    tid=row.get('traceId')
    k=str(row.get('type','')).upper()
    kind={'GENERATION':'model','LLM':'model','TOOL':'tool','RETRIEVER':'retriever',
          'AGENT':'agent','SKILL':'skill','SPAN':'other','CHAIN':'state','EVENT':'other'}.get(k,'other')
    if row.get('isRootObservation') and kind in ('agent','other','state'):kind='root'
    meta=decoded(row.get('metadata')) or {}
    if not isinstance(meta,dict):meta={}
    status=row.get('status')
    if meta.get('codex.aborted') in ('true',True):status='aborted'
    if not status and row.get('level')=='ERROR':status='error'
    node=dict(id=row.get('id'),parent_id=row.get('parentObservationId'),trace_id=tid,
              kind=kind,sourceOrder=pos,name=row.get('name') or k,source_type=k,
              status=status or 'unknown',level=row.get('level'),model=row.get('model'),
              time=row.get('startTime') or '',started_at=row.get('startTime'),ended_at=row.get('endTime'),
              started_ms=timestamp(row.get('startTime')),ended_ms=timestamp(row.get('endTime')),
              usage=row.get('usageDetails'),cost=row.get('totalCost'),status_message=row.get('statusMessage'),
              lane=row.get('lane') or meta.get('lane') or 'main',root_observation=bool(row.get('isRootObservation')))
    if node['usage'] is None and row.get('totalUsage') is not None:node['usage']={'total':row['totalUsage']}
    for key in ('input','output','error','context'):
        if key in row:node[key]=decoded(row[key])
    if status=='error' and row.get('statusMessage'):node['error']=row['statusMessage']
    if kind in ('model','agent','root'):
        node['calls']=[c.get('call_id') or c.get('id') for c in call_records(node.get('output')) if ident(c.get('call_id') or c.get('id'))]
    if kind in ('tool','skill','retriever'):
        value=next((v for v in [row.get('toolCallId'),meta.get('codex.call_id'),meta.get('tool_call_id'),
              meta.get('toolCallId'),meta.get('call_id')] if ident(v)),None)
        if value:node['call_id']=value
        node['operation']=meta.get('codex.tool_name') or node['name']
    return node

def wrapped(data,rows):
    """A single trace as the detail API returns it keeps the request and the answer beside the observations."""
    top=dict(data.get('trace') if isinstance(data.get('trace'),dict) else {},**{k:data[k] for k in ('id','sessionId','input','output','timestamp') if data.get(k) is not None})
    return top if top.get('id') in (None,next((r.get('traceId') for r in rows),None)) else {}

def from_observations(data):
    pages=data if isinstance(data,list) else data.get('pages',[data])
    if pages and all(isinstance(x,dict) and 'traceId' in x for x in pages):
        pages=[{'data':pages}]
    rows=[]
    for page in pages:
        block=page.get('data',page.get('observations'))
        require(isinstance(block,list),'需要 Langfuse observations 数组或 pages')
        rows.extend(block)
    require(rows,'没有记录')
    t={r.get('traceId') for r in rows}
    require(len(t)==1 and ident(next(iter(t))),'一次导入只允许同一 Trace；Session 请按 traces 列表传入')
    top=wrapped(data,rows) if isinstance(data,dict) else {}
    s={r.get('sessionId') for r in rows+[top] if r.get('sessionId')}
    require(len(s)<=1,'同一 Trace 出现冲突的 Session ID')
    nodes=[observed(x,j) for j,x in enumerate(rows,1)]
    if not any(n['root_observation'] for n in nodes):
        candidates=[n for n in nodes if not n.get('parent_id')]
        if len(candidates)==1:
            candidates[0]['root_observation']=True
            if candidates[0]['kind'] in ('agent','state','other'):candidates[0]['kind']='root'
    if top.get('input') is not None or top.get('output') is not None:
        root=next((n for n in nodes if n['kind']=='root' or n['root_observation']),None)
        if root is None:
            starts=[n['started_ms'] for n in nodes if n['started_ms'] is not None];known={n['id'] for n in nodes}
            root=dict(id='trace-'+next(iter(t)),parent_id=None,trace_id=next(iter(t)),kind='root',sourceOrder=0,name='trace',source_type='TRACE',status='unknown',level=None,model=None,
                      time='',started_at=None,ended_at=None,started_ms=min(starts,default=None),ended_ms=max([n['ended_ms'] for n in nodes if n['ended_ms'] is not None],default=None),
                      usage=None,cost=None,status_message=None,lane='main',root_observation=True,calls=[])
            for n in nodes:
                if n['parent_id'] not in known:n['parent_id']=root['id']
            nodes.insert(0,root)
        for k in ('input','output'):
            if root.get(k) is None and top.get(k) is not None:root[k]=decoded(top[k])
    # Many clients record a tool as a plain span. One that has both sides and nothing below it is treated as a tool.
    parents={n.get('parent_id') for n in nodes}
    for n in nodes:
        if n['kind']=='other' and n['source_type']=='SPAN' and n['id'] not in parents and n.get('input') is not None and (n.get('output') is not None or n.get('error')):n.update(kind='tool',plain_span=True,operation=n['name'])
    if all(n['started_ms'] is not None for n in nodes):
        nodes.sort(key=order_key)
    roles=Counter()
    for n in nodes:
        letter={'tool':'T','model':'G','root':'R','agent':'A','user':'U'}.get(n['kind'],'S')
        roles[letter]+=1
        n['alias']=letter+str(roles[letter]).zfill(2)
    source=dict(provider='Langfuse · 本地导出',pageCount=len(pages),
                cursorOpen=bool((pages[-1].get('meta') or {}).get('cursor')),received=len(rows))
    count=pages[-1].get('meta') or {}
    if isinstance(count.get('totalPages'),int) and isinstance(count.get('page'),int) and count['totalPages']>count['page']:source['cursorOpen']=True
    if isinstance(count.get('totalItems'),int) and count['totalItems']!=len(rows):source['expected']=count['totalItems']
    if isinstance(data,dict) and data.get('session_id'):s.add(data['session_id'])
    require(len(s)<=1,'导出和封装提供的会话 ID 冲突')
    out=dict(trace_id=next(iter(t)),session_id=next(iter(s),None),source=source,nodes=nodes)
    if isinstance(data,dict):
        for key in ('task','task_id','final_result','artifacts','framework','failure','evaluation'):
            if key in data:out[key]=data[key]
        for key in ('expected','exported_at','note'):
            if key in data.get('source',{}):out['source'][key]=data['source'][key]
    return out

WITHHOLDABLE=set('input output context error selection clarification status_message operation name title usage model agent'.split())

def normalize_one(data):
    raw=data if isinstance(data,dict) and 'nodes' in data else from_observations(data)
    tid=raw.get('trace_id')
    require(ident(tid) and isinstance(raw.get('nodes'),list) and raw['nodes'],'缺少原始 Trace 身份或节点')
    source=raw.setdefault('source',{})
    require(isinstance(source,dict),'source 必须是对象')
    source.setdefault('provider','已提供的本地记录')
    source['received']=len(raw['nodes'])-any(n.get('source_type')=='TRACE' for n in raw['nodes'] if isinstance(n,dict))
    sids={x.get('session_id') for x in raw['nodes'] if x.get('session_id')}
    if raw.get('session_id'):sids.add(raw['session_id'])
    require(len(sids)<=1,'Session ID 不一致')
    raw['session_id']=next(iter(sids),None)
    if raw['session_id'] is not None:require(ident(raw['session_id']),'session_id 需要字符串')
    for pos,n in enumerate(raw['nodes'],1):
        require(isinstance(n.get('withheld',{}),dict) and all(ident(x) for x in n.get('withheld',{}).values()),'withheld 需要字段和屏蔽理由')
        strange=set(n.get('withheld',{}))-WITHHOLDABLE
        require(not strange,'withheld 里有不认识的字段 '+'、'.join(sorted(map(str,strange)))+'，可用：'+'、'.join(sorted(WITHHOLDABLE)))
        for k in ('name','title','usage','model','agent'):
            if k in n.get('withheld',{}):n[k]=None if k=='usage' else '已屏蔽'
        require(ident(n.get('id')) and n.get('trace_id',tid)==tid,'缺失节点 ID 或混入其他执行')
        if n.get('kind')=='model' and n.get('input') is None and n.get('history_omitted') is None:
            n['input_missing_reason']=n.get('input_missing_reason') or '源端未提供模型输入'
        n['trace_id']=tid
        n['span_id']=n['id']
        n['source_trace_id']=tid
        n['source_parent_id']=n.get('parent_id')
        n['sourceOrder']=n.get('sourceOrder',pos)
        if n.get('kind') in ('tool','skill','retriever') and not n.get('call_id'):
            value=decoded(n.get('output'))
            if isinstance(value,dict) and ident(value.get('tool_call_id')):n['call_id']=value['tool_call_id']
        n['source_call_id']=n.get('call_id')
        if n.get('kind') in ('agent','root','model') and 'calls' not in n:
            n['calls']=[c.get('call_id') or c.get('id') for c in call_records(n.get('output'))
                        if ident(c.get('call_id') or c.get('id'))]
        n['source_calls']=n.get('calls',[])
        n.pop('call_namespace',None)
        require(isinstance(n['source_calls'],list) and all(ident(c) for c in n['source_calls']),'calls 必须为真实调用 ID 数组')
        if not n.get('alias'):n['alias']='N'+str(pos)
        require(ident(n['alias']),'alias 必须是字符串')
        if n.get('time') is None:n['time']=''
        if n.get('started_ms') is not None:require(type(n['started_ms']) in (int,float),'started_ms 必须为数字')
        if n.get('ended_ms') is not None:require(type(n['ended_ms']) in (int,float),'ended_ms 必须为数字')
        for k in ('started_at','ended_at','time'):
            if n.get(k):n[k]=iso(n[k])
        if n.get('started_ms') is None:n['started_ms']=timestamp(n.get('started_at') or n.get('time'))
        if n.get('ended_ms') is None:n['ended_ms']=timestamp(n.get('ended_at'))
        for a,b in (('started_at','started_ms'),('ended_at','ended_ms')):
            if not n.get(a) and n.get(b) and n[b]>1e11:n[a]=datetime.fromtimestamp(n[b]/1000,timezone.utc).isoformat()
        if n.get('started_at') and not n.get('time'):n['time']=n['started_at']
        if 'earlier message(s) omitted' in str(n.get('input','')):n['history_omitted']=True
        if 'warning: truncated output' in str(n.get('output','')).lower():n['truncated']=True
        if n.get('kind')=='model' and isinstance(n.get('input'),list):
            messages=n['input']
            if messages and all(isinstance(m,dict) and not {'content','text','output','tool_calls','arguments','parts'}&set(m) for m in messages):
                n['input']=[{k:m[k] for k in ('role','tool_call_id','markers') if m.get(k)} for m in messages]
                n['input_missing_reason']='导出只保留了消息编号和少量关键词，内容缺失'
                n['ids_only']=True
        require(not n.get('input_recorded') or n.get('input') is not None or ident(n.get('input_missing_reason')),
                '只有 input_recorded 标记时必须说明输入缺失原因，不能计入完整覆盖')
    # A task or agent that returns the whole conversation repeats the calls its models made.
    made={c for n in raw['nodes'] if n.get('kind')=='model' for c in n['source_calls']}
    for n in raw['nodes']:
        if n.get('kind') in ('agent','root'):n['calls']=n['source_calls']=[c for c in n['source_calls'] if c not in made]
    return raw

def ingest(data,source_path):
    fingerprint=hashlib.sha256(Path(source_path).read_bytes()).hexdigest()
    if not isinstance(data,dict) or 'traces' not in data:
        data=normalize_one(data)
        data.pop('segments',None)
        data['scope_kind']='trace'
        data['import_digest']=fingerprint
        return data
    sid=data.get('session_id')
    require(ident(sid) and isinstance(data['traces'],list) and len(data['traces'])>=2,'Session 需要同一会话至少两条原始 Trace')
    # Only internal keys are namespaced. The report always uses original IDs.
    out=dict(trace_id='session:'+sid,scope_kind='session',session_id=sid,import_digest=fingerprint,
             source=data.get('source',{}),nodes=[],segments=[],artifacts=[])
    lost=data.get('missing') or []
    require(isinstance(lost,list) and all(isinstance(m,dict) and ident(m.get('after')) and ident(m.get('note')) for m in lost),'missing 写成 [{"after":"前一轮的 trace_id","note":"缺了几轮、为什么"}]')
    seen=set()
    for j,record in enumerate(data['traces'],1):
        item=normalize_one(record)
        tid=item['trace_id']
        require(tid not in seen and item['session_id']==sid,'会话来源不符或 Trace 重复')
        seen.add(tid)
        prefix=str(j).zfill(2)+'::'
        out['segments'].append(dict(trace_id=tid,source=item['source'],task=item.get('task'),final_result=item.get('final_result')))
        for n in item['nodes']:
            n['id']=prefix+n['span_id']
            n['trace_id']=out['trace_id']
            n['alias']=prefix+n['alias']
            n['lane']=prefix+str(n.get('lane') or 'main')
            if n.get('parent_id'):n['parent_id']=prefix+n['parent_id']
            if n.get('call_id'):n['call_id']=prefix+n['call_id']
            n['calls']=[prefix+c for c in n['source_calls']]
            n['call_namespace']=prefix
            out['nodes'].append(n)
        for artifact in item.get('artifacts',[]):
            out['artifacts'].append(dict(artifact,id=prefix.replace('::','-')+artifact['id']))
    require(all(m['after'] in seen for m in lost),'missing.after 要写会话里已有的 trace_id')
    out['missing']=[dict(after=m['after'],note=m['note']) for m in lost]
    out['source']['received']=len(out['nodes'])
    out['source'].setdefault('provider','同会话本地记录')
    out['task']=data.get('task') or out['segments'][0].get('task')
    out['final_result']=data.get('final_result') or out['segments'][-1].get('final_result')
    return out
