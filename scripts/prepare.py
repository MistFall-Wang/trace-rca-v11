"""Restore the record, attach what was said before and right after it, and write a private working folder.
No network, and nothing inside a trace is ever executed."""
import hashlib
import json
from pathlib import Path
from scan import scan,read,require,ident
from intake import ingest
from observable import account_names,build_display,clean,hiding,veil
import facts

FOLDER='.agent-insight'
MAX_FILE=80*1024*1024

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def save(path,data):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf8') as out:
        json.dump(data,out,ensure_ascii=False,indent=2,allow_nan=False)

def as_text(v):
    return v if isinstance(v,str) else json.dumps(v,ensure_ascii=False) if v is not None else ''

def began(raw):
    return min((n['started_ms'] for n in raw['nodes'] if n.get('started_ms') is not None),default=None)

def index(raw):
    idx=scan(raw)
    for i,x in enumerate(raw['nodes'],1):
        idx['nodes'][x['id']].update(order=i,status=facts.status(x),lane=str(x.get('lane','main')),
            span=x['span_id'],sourceTrace=x['source_trace_id'],level=x.get('level'))
    return idx

def own_ids(raw):
    return {s['trace_id'] for s in raw.get('segments') or [raw]}

def single(path,raw,late):
    """One named file. It has to be another trace of the same session, on the right side of this one."""
    item=ingest(read(path),path);sid=item.get('session_id');name='用户的下一句话' if late else '前文'
    require(item['scope_kind']=='trace' and item['trace_id'] not in own_ids(raw),name+'必须来自另一条单独的 Trace')
    require(not sid or not raw.get('session_id') or sid==raw['session_id'],name+'和这次不属于同一会话')
    a,b=began(raw),began(item)
    require(a is None or b is None or (b>a if late else b<a),name+('必须晚于' if late else '必须早于')+'这次')
    return item

def neighbours(folder,raw):
    """The latest trace before and the earliest after this one, and what else the folder held."""
    start=began(raw);before=after=None;left=dict(其他会话=[],同一会话但隔得更远=[],读不出来=[]);far='同一会话但隔得更远'
    if not ident(raw.get('session_id')):return None,None,{}
    for f in sorted(folder.glob('*.json')):
        if f.stat().st_size>MAX_FILE:left['读不出来'].append(f.name);continue
        try:item=ingest(read(f),f)
        except (ValueError,KeyError,TypeError,AttributeError,IndexError,RecursionError,OverflowError):left['读不出来'].append(f.name);continue
        when=began(item)
        if item['scope_kind']!='trace' or item['trace_id'] in own_ids(raw):continue
        if item.get('session_id')!=raw['session_id']:left['其他会话'].append(f.name);continue
        if when is None or start is None:left['读不出来'].append(f.name);continue
        item['file']=f.name
        if when<start:
            if before is None or when>began(before):before,item=item,before
        elif after is None or when<began(after):after,item=item,after
        if item is not None:left[far].append(item['file'])
    for item in (before,after):
        if item is not None:item.pop('file',None)
    return before,after,{k:v for k,v in left.items() if v}

def shown_nodes(view):
    """Redacted nodes in reading order. Quotes, reading and the page all use this copy."""
    pick=lambda r:[view['pool'][n] for n in r['array']] if 'array' in r else view['pool'][r['one']]
    out=[]
    for p in view['spans']:
        extra=pick(p['extra']) or {}
        out.append(dict(extra,kind=p['kind'],name=p['name'],time=p['time'],input=pick(p['input']),output=pick(p['output']),usage=p['usage'],calls=p['calls'],call=p['call'],flags=p['flags']))
    return out

def opening_of(item,key,late=False):
    """The redacted neighbour. Of a later trace only the user's first message is kept."""
    view=build_display(item,index(item));nodes=shown_nodes(view)
    first=next((n for n in nodes if n['kind'] in ('root','user') and n['input']),nodes[0]);p=view['profiles'][0]
    if late:return dict(key=key,trace=item['trace_id'],start=p['start'],ask=facts.asked_words(dict(nodes=[dict(first,kind='root')]),True))
    end=facts.endings(veil(item))[-1]['answer'];where={x['id']:i for i,x in enumerate(item['nodes'])}
    return dict(key=key,trace=item['trace_id'],start=p['start'],end=p['end'],ask=facts.asked_words(dict(nodes=nodes),True) or first['input'],answer=nodes[where[end]]['output'] if end else first['output'],nodes=nodes)

def prepare(src,root,previous=(),none_reason=None,following=None,session=None):
    raw=ingest(read(src),src);idx=index(raw);root=Path(root);whole=raw['scope_kind']=='session'
    require(not root.exists(),'工作目录必须是新路径，避免覆盖旧记录')
    require(not (previous and none_reason),'已经提供前文，就不要再声明没有前文')
    require(not (previous and whole),'整段会话已经包含前几轮，不用再给前文')
    if none_reason is not None:require(ident(none_reason),'声明没有前文时要写理由')
    found,searched,left,after=[],[],{},None;blind=session is not None and not ident(raw.get('session_id'))
    for p in list(previous)+([session] if session else []):
        p=Path(p);require(p.exists(),'找不到 '+p.name)
        if p.is_dir():
            before,late,other=neighbours(p,raw);left.update(other)
            if before is None:searched.append(p.name)
            if p==(Path(session) if session else None):after=late
        else:before=single(p,raw,False)
        if before is not None and not whole and none_reason is None and before['trace_id'] not in {f['raw']['trace_id'] for f in found}:found.append(dict(raw=before))
    if following:
        require(Path(following).is_file(),'--next 要给一个文件');after=single(following,raw,True)
    found.sort(key=lambda f:began(f['raw']) or 0,reverse=True)
    for i,f in enumerate(found,1):f['key']='P'+str(i)
    names=account_names(raw,[f['raw'] for f in found],after)
    with hiding(names):
        shown=[opening_of(f['raw'],f['key']) for f in found]
        late=opening_of(after,'L1',True) if after else None
        if late and not late['ask']:late=None
        view=build_display(raw,idx)
        fact=facts.build(veil(raw),idx,[dict(f,raw=veil(f['raw'])) for f in found],none_reason and clean(none_reason),late)
        nodemap=[dict(key=fact['keys'][k],trace=n['sourceTrace'],span=n['span'],kind=n['kind'],title=clean(n['title'])) for k,n in idx['nodes'].items()]
    loose=[f['raw']['trace_id'] for f in found if not f['raw'].get('session_id') or began(f['raw']) is None]
    fact['context'].update(searched=searched,left={k:len(v) for k,v in left.items()},unproven=loose)
    root.mkdir(mode=0o700,parents=True)
    folder=root/FOLDER
    save(folder/'raw.json',raw)
    save(folder/'previous.json',[dict(key=f['key'],raw=f['raw']) for f in found])
    save(folder/'names.json',list(names))
    save(folder/'index.json',idx)
    save(root/'facts.json',fact)
    save(root/'display.json',view)
    save(root/'earlier.json',shown)
    save(root/'later.json',late)
    save(root/'node-map.json',nodemap)
    return dict(trace=idx['trace_id'],nodes=len(idx['nodes']),calls=len(fact['models']),paired=idx['paired'],
                previous=[p['trace'] for p in fact['context']['previous']],context=fact['context']['state'],following=late and late['trace'],notUsed={k:v[:12]+([f'等 {len(v)} 份'] if len(v)>12 else []) for k,v in left.items()},
                **({'session':'这次的记录没有会话编号，没法在目录里自动找上一轮。知道是哪个文件就用 --previous 指定'} if blind else {}),
                hints=fact['context']['hints']+fact['context']['notes'],questions=[q['ask'] for q in fact['context']['questions']],
                signs=[s['id']+' '+s['what'] for s in fact['signs']],long=fact['big'],segments=fact['segments'] if len(fact['segments'])>1 else [],gaps=idx['gaps'],note=fact['note'],masked=['用户名 '+str(len(names))+' 个'] if names else [],
                unproven='指定的上一轮没有会话编号或时间，程序核对不了是不是同一会话' if loose else '')
