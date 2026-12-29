"""Facts the program can establish without judgement: turns, pairing, delivery, what a call really read, warning signs."""
import json
import re
from collections import Counter,defaultdict
from datetime import datetime
from urllib.parse import unquote
from intake import decoded
from wording import QUESTION_REPLY,last_request,user_words

CALLERS=('model','agent','root')
PRIVATE_NOTE='[已隐藏内部推理]'
LONG=6000
WORKERS=('tool','retriever','skill')
ABNORMAL=('error','timeout','aborted')
SAID=re.compile(r'沿用[^，。\n]{0,24}|前面(?:的|说|提)[^，。\n]{0,16}|上一轮|上次|刚才[^，。\n]{0,12}|之前(?:的|说|提)[^，。\n]{0,16}|如前所述|as before|earlier you|previously')
OPENING=re.compile(r'^[\s，。、“"]*(那|这个|它|他|她|是不是|继续|再|还有|按(?:照)?你|你刚|刚才|上面|前面)')
BACK=re.compile(r'你(?:刚才|上面|之前|前面)[^，。\n]{0,10}|(?:上面|刚才|之前)的[^，。\n]{0,8}|继续')
WORD=re.compile(r'[A-Za-z][A-Za-z0-9+._-]{2,}(?: [A-Z][A-Za-z0-9+._-]*)*')
URL=re.compile(r'https?://[^\s)\]>"\'\u2e80-\u9fff\uff00-\uffef]+')
KEYS=set('''ctrl control shift alt option opt command cmd tab esc escape enter return space delete mac macos ios windows linux android
http https www com org net html css json yaml xml pdf csv url uri api sdk cli ssh tcp udp dns ip ipv4 ipv6 cpu gpu ram ssd usb wifi sql gb mb kb tb
git github python node npm docker readme code file files the and for with you your this that what how why can not yes app web chat pro plus free ok id ai'''.split())
FAILED=re.compile(r'^(?:[\w./~:()\[\] -]{1,60}: ?)?(?:error\b[^\n]{3,}|fatal\b[^\n]{3,}|connection (?:closed|refused|reset|timed out)[^\n]*|failed to [^\n]{3,}|could not [^\n]{3,}|permission denied[^\n]*|operation not permitted[^\n]*|no matches found[^\n]*|internal error[^\n]*)$|^[^\n]{0,120}(?:no such file or directory|command not found)\s*(?:\(os error \d+\))?\s*$',re.I|re.M)
# Ways a tool says that it failed, beyond the shell. The first group is safe to look for in long returns as well.
BROKEN=re.compile(r'^(?:Error: \S[^\n]*|npm ERR![^\n]*|FAILED \S[^\n]*|--- FAIL: [^\n]*|panic: [^\n]*|Exception in thread [^\n]*|E +\w*(?:Error|Exception)\b[^\n]*|=+ [^\n]*\b\d+ (?:failed|error)[^\n]*=+|[^\n]{0,80}: error [A-Z]{2,4}\d+: [^\n]*|curl: \(\d+\)[^\n]*|(?:AssertionError|错误|异常|报错)\s*[:：][^\n]*|HTTP(?:/[\d.]+)? [45]\d\d[^\n]*|[^\n]{0,80}\b(?:a password is required|must be run as root)[^\n]*)$|"?\bis_?error"?\s*:\s*true|"?\b(?:success|ok)"?\s*:\s*false',re.I|re.M)
SOFT=re.compile(r'^[^\n，。]{0,16}(?:失败|出错|超时|被拒绝|无权限|没有权限|权限不足|未授权(?:访问)?|系统繁忙)(?:[，。！!：:；]|$)[^\n]*|[^\n，。]{0,12}错误码\s*[:：]?\s*-?\d+[^\n]*|^(?:4\d\d|5\d\d) (?:Bad Request|Unauthorized|Forbidden|Not Found|Too Many Requests|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)[^\n]*|^[^\n]{0,60}(?:access denied|timeout exceeded|request timed out)[^\n]*|"?\b(?:exit_?code|return_?code|exit_status)"?\s*:\s*-?[1-9]\d*|"?\bcode"?\s*:\s*-\d+|^(?:Exit code|exit status|Process exited with code):? [1-9]\d*[^\n]*$|\b(?:status|status_code|code)"?\s*[:=]\s*[45]\d\d\b[^\n]*',re.I|re.M)
SHELL=re.compile(r'^(?:zsh|bash|sh|rg|ls|cat|grep|sed|awk|find|cd|cp|mv|rm|git|npm|npx|node|python3?|pip3?|curl|ssh|scp|make|docker)(?:[:\s\[][^\n:]{0,80})?: [^\n]*(?:no such file or directory|not found|no matches found|permission denied|not permitted|refused|closed|timed out|cannot|failed)[^\n]*$',re.I|re.M)

EXIT=re.compile(r'"?(?:exit_?code|return_?code|exit_status|Exit code|exit status|Process exited with code)\b',re.I)

def status(node):
    value=str(node.get('status','unknown')).lower()
    if value in ('timeout','timed_out'):return 'timeout'
    if value in ('aborted','cancelled','canceled','interrupted'):return 'aborted'
    if node.get('error') or value in ('error','failed','failure'):return 'error'
    if value in ('ok','done','success','completed'):return 'ok'
    return 'unknown'

def flat(value):
    """Readable text of a recorded value. Nested JSON strings and text parts are opened."""
    if value is None:return ''
    if isinstance(value,str):
        if value.strip()[:1] in ('[','{'):
            try:inner=json.loads(value)
            except (ValueError,RecursionError):return value
            if isinstance(inner,(list,dict)):return flat(inner)
        return value
    if isinstance(value,list):return '\n'.join(flat(v) for v in value)
    if isinstance(value,dict):
        if 'text' in value and value.get('type') in ('text','input_text','output_text',None):return flat(value['text'])
        return '\n'.join(str(k)+': '+(flat(v) if isinstance(v,(str,list,dict)) else json.dumps(v)) for k,v in value.items())
    return json.dumps(value,ensure_ascii=False)

def squeeze(text):
    return re.sub(r'\s+','',text)

def filled(value):
    """Is there anything in it? An empty string or an empty object is no answer."""
    return value not in (None,'',[],{}) and bool(flat(value).strip())

CALLED=('tool_use','tool_call','function_call','reasoning','thinking')

def body(value,strict=False):
    """The words inside whatever a framework wrapped around them. Strict gives nothing for an object without words."""
    value=decoded(value)
    if isinstance(value,str):return value
    if isinstance(value,dict):
        for k in ('content','text'):
            if k in value:return body(value[k],strict)
        if isinstance(value.get('messages'),list) and value['messages']:return body(value['messages'],strict)
        if isinstance(value.get('choices'),list) and value['choices'] and isinstance(value['choices'][0],dict):return body(value['choices'][0].get('message',value['choices'][0]),strict)
        if len(value)==1 and next(iter(value)) in ('output','answer','result','response','message'):return body(next(iter(value.values())),strict)
        return '' if strict or 'role' in value else flat(value)
    if isinstance(value,list):
        talk=[m for m in value if isinstance(m,dict) and m.get('role')]
        if talk and len(talk)==len(value):return body({k:v for k,v in talk[-1].items() if k!='role'} if talk[-1]['role']=='assistant' or len(talk)==1 else {},True)
        return '\n'.join(t for t in (body(p.get('content',p),strict) if isinstance(p,dict) and p.get('type')=='message' else flat(p) for p in value if p!=PRIVATE_NOTE and not (isinstance(p,dict) and p.get('type') in CALLED)) if t)
    return '' if value is None else flat(value)

def spoken(node):
    """Visible words of a model or agent, without its tool arguments."""
    return body(node.get('output'),True).replace(PRIVATE_NOTE,'')

def alike(a,b):
    """The same text, whatever envelope either copy came in."""
    return squeeze(flat(a))==squeeze(flat(b)) or bool(squeeze(body(a))) and squeeze(body(a))==squeeze(body(b))

def messages(value):
    value=decoded(value)
    if isinstance(value,dict):value=value.get('messages',value.get('history',value.get('input')))
    return [m for m in value if isinstance(m,dict)] if isinstance(value,list) else []

def tool_results(value):
    """Tool results found in a recorded model request, whatever the provider's message shape."""
    for m in messages(value):
        if m.get('role')=='tool' or m.get('type')=='function_call_output':
            yield m.get('tool_call_id') or m.get('call_id'),m.get('content',m.get('output'))
        body=decoded(m.get('content'))
        for part in body if isinstance(body,list) else []:
            if isinstance(part,dict) and part.get('type')=='tool_result':
                yield part.get('tool_use_id'),part.get('content')

def turns_of(raw,idx):
    """One model output with the calls it made. Anything else that acted stands on its own."""
    order=[x['id'] for x in raw['nodes']]
    place={k:i for i,k in enumerate(order)}
    kind={x['id']:x['kind'] for x in raw['nodes']}
    owner={}
    for k in order:
        links=idx['nodes'][k]['links']
        if kind[k] in WORKERS and len(links)==1 and kind[links[0]] in CALLERS and place[links[0]]<place[k]:
            owner[k]=links[0]
    turns=[];above={x.get('parent_id') for x in raw['nodes']}
    for x in raw['nodes']:
        k=x['id']
        if k in owner or x['kind'] in ('user','system'):continue
        # A wrapper around recorded steps repeats what they hold.
        if x['kind'] in ('agent','state','other') and k in above and k not in owner.values():continue
        mine=[t for t in idx['nodes'][k]['links'] if owner.get(t)==k]
        if x['kind']=='root' and not mine:continue
        if x['kind'] in ('state','other') and not mine and x.get('input') in (None,'',[],{}) and x.get('output') in (None,'',[],{}):continue
        turns.append([k]+sorted(mine,key=place.get))
    return turns,owner

def branch(raw,k,owner):
    """The parent under which the caller of a tool ran. A sub-agent has a conversation of its own."""
    by={x['id']:x for x in raw['nodes']};head=by[owner[k]]
    return head['id'] if head['kind'] in ('root','agent') else head.get('parent_id')

def delivery(raw,owner,inputs):
    """Did each tool result reach the next model request of the same conversation, and was it the same text?"""
    later=[x for x in raw['nodes'] if x['kind'] in CALLERS]
    place={x['id']:i for i,x in enumerate(raw['nodes'])}
    seen=defaultdict(list)
    recorded={}
    for x in later:
        recorded[x['id']]=bool(messages(x.get('input')))
        for call,content in tool_results(x.get('input')):
            if isinstance(call,str):seen[x.get('call_namespace','')+call].append((x['id'],content))
    out={}
    for x in raw['nodes']:
        if x['id'] not in owner:continue
        after=[m for m in later if place[m['id']]>place[x['id']] and m['source_trace_id']==x['source_trace_id']]
        hit=next(((k,c) for k,c in seen.get(x['call_id'],[]) if place[k]>place[x['id']]),None)
        near=[m for m in after if m['kind']=='model' and m.get('parent_id')==branch(raw,x['id'],owner)] or [m for m in after if m['kind']=='model'];first=near[0]['id'] if near else None
        whole=lambda k:recorded.get(k) and inputs.get(k,{}).get('state') in ('full','unknown')
        if hit:
            a,b=squeeze(flat(x.get('output'))),squeeze(flat(hit[1]))
            same='id_only' if hit[1] is None else 'late' if first and place[first]<place[hit[0]] and whole(first) else 'same' if alike(x.get('output'),hit[1]) else 'partial' if a and b and (a in b or b in a or a[:200]==b[:200]) else 'different'
            out[x['id']]=dict(state=same,to=hit[0],**({'missed':first} if same=='late' else {}))
        elif not after:out[x['id']]=dict(state='no_later_model')
        elif not (whole(first) if first else any(recorded[m['id']] for m in after)):out[x['id']]=dict(state='not_recorded')
        else:out[x['id']]=dict(state='absent')
    return out

def endings(raw):
    """Compare each trace's delivered output with its last model reply that made no further call."""
    result=[]
    for seg in raw.get('segments') or [raw]:
        rows=[x for x in raw['nodes'] if x['source_trace_id']==seg['trace_id']]
        root=next((x for x in rows if x['kind']=='root' or x.get('root_observation')),None)
        last=next((x for x in reversed(rows) if x['kind'] in ('model','agent') and x is not root and spoken(x).strip() and not x.get('calls')),None)
        final=root.get('output') if root else None
        given=filled(final)
        if not given:final=seg.get('final_result')
        state='unknown' if not filled(final) or last is None else 'same' if alike(final,last.get('output')) or squeeze(body(final))==squeeze(spoken(last)) else 'different'
        held=root is not None and 'output' in root.get('withheld',{})
        result.append(dict(trace=seg['trace_id'],root=root['id'] if root else None,last=last['id'] if last else None,state=state,
                           answer=root['id'] if root and (given or held) else last['id'] if last else None))
    return result

def last_view(raw,owner,ends):
    """Which tool results were still in the request that produced the final answer."""
    out=[]
    for e in ends:
        n=next((x for x in raw['nodes'] if x['id']==e['last']),None)
        mine=[x for x in raw['nodes'] if x['id'] in owner and x['source_trace_id']==e['trace']]
        if n is not None:mine=[x for x in mine if branch(raw,x['id'],owner)==n.get('parent_id')] if any(branch(raw,x['id'],owner)==n.get('parent_id') for x in mine) else mine
        if n is None or not mine:continue
        kept={n.get('call_namespace','')+c for c,_ in tool_results(n.get('input')) if isinstance(c,str)}
        out.append(dict(node=n['id'],total=len(mine),missing=[x['id'] for x in mine if x['call_id'] not in kept] if messages(n.get('input')) else None))
    return out

def later_answers(raw):
    """Replies the export folded into the first input, put back behind the question they answered."""
    def behind(item,trace):
        """The question a reply names. The number has to match as a whole, in the same round."""
        found=[x for x in raw['nodes'] if x.get('source_call_id') and x['source_trace_id']==trace and re.search(r'(?<![A-Za-z0-9_])'+re.escape(x['source_call_id'])+r'(?![A-Za-z0-9_])',item)]
        return max(found,key=lambda x:len(x['source_call_id']))['id'] if found else None
    def offers(value,words):
        value=decoded(value)
        if isinstance(value,str):
            # Some tools record their arguments as program text, so the option stands there in quotes.
            return squeeze(value)==squeeze(words) or len(squeeze(words))>1 and bool(re.search(r'(["\'])\s*'+re.escape(words.strip())+r'\s*\1',value))
        return any(offers(v,words) for v in (value.values() if isinstance(value,dict) else value if isinstance(value,list) else ()))
    out=[]
    for x in raw['nodes']:
        if x['kind'] in ('root','user'):
            for piece in QUESTION_REPLY.findall(flat(x.get('input')) if not isinstance(x.get('input'),str) else x['input']):
                try:rows=json.loads(piece)
                except ValueError:continue
                for row in rows if isinstance(rows,list) else []:
                    if not isinstance(row,dict):continue
                    words=' '.join(user_words(row.get('answer')))
                    asked=behind(str(row.get('questionItemId','')),x['source_trace_id'])
                    if words.strip():out.append(dict(at=x['id'],text=words.strip(),question=str(row.get('question') or '')[:300],asked=asked))
        for field in ('selection','clarification'):
            if x.get(field):
                words=flat(x[field]).strip()
                fits=[n['id'] for n in raw['nodes'] if n['kind'] in WORKERS and n['source_trace_id']==x['source_trace_id'] and words and offers(n.get('input'),words)]
                asked=x['id'] if x['kind'] in WORKERS else fits[0] if len(fits)==1 else None
                out.append(dict(at=x['id'],field=field,text=words,question='',asked=asked))
    return out

def reading_size(node):
    """Tokens a call really read, from the usage record, and a rough count of what the export kept."""
    u=node.get('usage')
    if not isinstance(u,dict):return None,None
    n=lambda *keys:sum(u[k] for k in keys if isinstance(u.get(k),(int,float)) and not isinstance(u.get(k),bool))
    first=lambda *keys:next((u[k] for k in keys if isinstance(u.get(k),(int,float)) and not isinstance(u.get(k),bool)),0)
    total,out=n('total','total_tokens'),first('output','completion_tokens','output_tokens')+n('output_reasoning_tokens')
    read=first('input','input_tokens','prompt_tokens')+n('input_cached_tokens','cache_read_input_tokens','cache_creation_input_tokens') or (total-out if total>out else 0)
    text=flat(node.get('input'))
    wide=len(re.findall(r'[⺀-鿿　-ヿ가-힯]',text))
    return (int(read) or None),int(wide+(len(text)-wide)/3.5)

def input_states(raw,answers):
    """What can be said about the input a model saw at each step."""
    place={x['id']:i for i,x in enumerate(raw['nodes'])}
    out={}
    for x in raw['nodes']:
        if x['kind'] not in ('model','agent'):continue
        read,kept=reading_size(x)
        text=flat(x.get('input'))
        if 'input' in x.get('withheld',{}):state='withheld'
        elif x.get('input') in (None,'',[],{}) or x.get('ids_only'):state='missing'
        elif x.get('history_omitted'):state='omitted'
        elif any(a['asked'] and place[a['asked']]>=place[x['id']] and a['text'] in text for a in answers):state='rebuilt'
        elif read and read>kept*2+200:state='partial'
        elif read:state='full'
        else:state='unknown'
        out[x['id']]=dict(state=state,**({'read':read,'kept':kept} if read else {}),**({'ids':True} if x.get('ids_only') else {}))
    return out

def warning_signs(raw,previous,ends):
    """Signs that something went wrong, grouped so that one failure met five times is one line."""
    groups,quiet,shown,exits,named=defaultdict(list),defaultdict(list),defaultdict(list),defaultdict(dict),defaultdict(set);sort={}
    returned=unquote(' '.join(flat(x.get('output'))+flat(x.get('input')) for r in [raw]+[p['raw'] for p in previous] for x in r['nodes'] if x['kind'] in WORKERS))
    # A link the user gave is the user's own. Repeating it in the answer claims nothing.
    known=returned+' '+unquote(' '.join(flat(x.get('input')) for r in [raw]+[p['raw'] for p in previous] for x in r['nodes'] if x['kind'] in ('root','user')))
    for x in raw['nodes']:
        if status(x) in ABNORMAL:k='记录状态为 '+str(x.get('status') or status(x));sort[k]='status';groups[k].append(x['id'])
        if x['kind'] not in WORKERS:continue
        text=flat(x.get('output'))+('\n'+flat(x['error']) if filled(x.get('error')) and squeeze(flat(x['error'])) not in squeeze(flat(x.get('output'))) else '');found=[]
        text=re.sub(r'^(?:output|error): (?=\S)','',text,flags=re.M)
        every=re.findall(r'exit_code\\*"?\s*:\s*(-?\d+)',text);codes=[c for c in every if c!='0']
        lines=[m.group(0).strip()[:120] for m in (FAILED if len(text)<LONG else SHELL).finditer(text)]
        if not lines:lines=[m.group(0).strip()[:120] for r in ((BROKEN,SOFT) if len(text)<LONG//4 else (BROKEN,)) for m in r.finditer(text)]
        lines=[l for l in lines if not EXIT.match(l)] or ([] if codes else lines)
        crash=re.search(r'Traceback \(most recent call last\)',text)
        if crash:
            last=next((l.strip() for l in re.findall(r'^([\w.]{0,80}(?:Error|Exception|Interrupt|Exit)\b[^\n]{0,110})$',text[crash.start():],re.M)),'')
            found.append(('脚本报错',last or '脚本报错'))
        elif re.search(r'^\s*Script (?:failed|error)\b[^\n]*',text,re.M):found.append(('脚本报错','脚本报错'))
        for line in dict.fromkeys(lines):
            key=' '.join(re.sub(r'\[[^\]]*\]|[\d.:/~]+|\b(?:UNKNOWN|port|by)\b',' ',re.sub(r'^\w+: ','',line)).split()[:4]).casefold()
            found.append((key,line))
        if codes and not lines and not crash:found.append(('非零退出码 '+'、'.join(dict.fromkeys(codes)),None))
        for key,line in found[:4]:
            key=next((k for k in groups if len(min(k,key,key=len))>=10 and (k.startswith(key) or key.startswith(k))),key)
            if line:shown[key].append(line);exits[key].update({x['id']:c for c in (codes or every)[-1:]})
            if line and line!=key:named[key].add(x['id'])
            if x['id'] not in groups[key]:groups[key].append(x['id'])
            if 'exit_code' in text and not codes and line and key!='脚本报错' and x['id'] not in quiet[key]:quiet[key].append(x['id'])
    for e in ends:
        n=next((x for x in raw['nodes'] if x['id']==(e['last'] or e['root'])),None)
        links=[u for u in dict.fromkeys(URL.findall(flat(n.get('output')) if n else '')) if unquote(u.split('?')[0]).rstrip('/.') not in known]
        if links and returned:k='最终答复引用的链接未在任何查询结果中出现：'+links[0][:90]+(f' 等 {len(links)} 个' if len(links)>1 else '');sort[k]='link';groups[k].append(n['id'])
    out=[]
    for i,(k,v) in enumerate(groups.items(),1):
        lines=[l for l in dict.fromkeys(shown.get(k,[])) if l!=k]
        head=k if k=='脚本报错' else '工具返回包含异常提示'
        each=[shown[k].count(l) for l in lines[:4]];rest=len(v)-len(named.get(k,()))
        if 1<len(lines)<=4 and sum(each)+rest==len(v):
            # The total stands first and the parts add up to it. A reader who adds them up must not come out one short.
            what=f'{head}，共 {len(v)} 条记录：'+'、'.join(f'“{l}”（{n} 条）' for l,n in zip(lines,each))+(f'，其余 {rest} 条未给出具体报错行' if rest else '')
        else:
            what=(head+'：'+'、'.join('“'+l+'”' for l in lines[:4])+('等' if len(lines)>4 else '') if lines else k)+(f'，涉及 {len(v)} 条记录' if len(v)>1 else '')
        # The label on a step of the chain has room for some thirty characters: a short name, then the error itself.
        brief=('脚本报错' if k=='脚本报错' else '返回异常')+'：'+lines[0]+(' 等' if len(lines)>1 else '') if lines else ''
        ends=Counter(exits.get(k,{}).values())
        if ends:what+='。退出码：'+'、'.join(c+(f'（{n} 条）' if len(ends)>1 else '') for c,n in ends.most_common())+('。其中退出码为 0 的记录，仅凭退出码容易误判为成功' if '0' in ends and len(ends)>1 else '（仅凭退出码容易误判为成功）' if '0' in ends else '')
        out.append(dict(id='s'+str(i),kind=sort.get(k,'report'),what=what,nodes=v,quiet=quiet.get(k,[]),**({'brief':brief} if brief else {})))
    return out

def moment(value):
    """A recorded time in this machine's time zone, or None."""
    try:when=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    except ValueError:return None
    try:return when.astimezone()
    except (OverflowError,OSError,ValueError):return None

def clock(value):
    when=moment(value)
    return when.strftime('%H:%M:%S') if when else str(value or '')[:8]

def gap_minutes(raw,start):
    last=max((x['ended_ms'] for x in raw['nodes'] if x.get('ended_ms') is not None),default=None);when=moment(start)
    return round((when.timestamp()*1000-last)/60000) if last and when and when.tzinfo else None

def starters(nodes):
    """The records that hold the assistant's own steps. A wrapper agent only repeats the final answer."""
    return [x for x in nodes if x['kind']=='model'] or [x for x in nodes if x['kind']=='agent']

def first_words(raw):
    return next((spoken(x) for x in starters(raw['nodes']) if spoken(x).strip()),'')

def own_words(text):
    """Some clients put a header about attached files in front of what the user typed."""
    mark=re.search(r'^#{1,3} My request[^\n]*\n',text,re.M)
    return (text[mark.end():] if mark else text).strip()

# Marks a client writes into an answer for its own bookkeeping. The user was never shown them.
CLIENT_MARK=re.compile(r'\s*<(oai-mem-citation)>.*?(?:</\1>|\Z)',re.S)
def tidy(text):
    """A recorded text without the client's bookkeeping marks, and whether any were left out."""
    out,n=CLIENT_MARK.subn('',text)
    return (out.rstrip(),True) if n else (text,False)

def asked_words(raw,whole=False):
    """The first request of a trace, without replies the export folded in later."""
    root=next((x for x in raw['nodes'] if x['kind'] in ('root','user') and filled(x.get('input'))),None) or next((x for x in raw['nodes'] if x['kind']=='user'),None)
    if root is None:
        # Without a task record the first request of a model is the only place that still holds the question.
        first=next((x for x in starters(raw['nodes']) if messages(x.get('input'))),None)
        value=messages(first['input']) if first else None
    else:value=root.get('input') if filled(root.get('input')) else root.get('output')
    value=last_request(decoded(value))[0]
    said=QUESTION_REPLY.sub(' ',value) if isinstance(value,str) else '\n'.join(user_words(value))
    return said.strip() if whole else own_words(said)

def pieces(raw,previous):
    """Rounds whose request looks longer than what the first model call newly read: part of it was probably sent later."""
    rounds=[[x for x in raw['nodes'] if x['source_trace_id']==s['trace_id']] for s in raw.get('segments') or [raw]]
    if previous:rounds.insert(0,previous[0]['raw']['nodes'])
    out=[]
    for before,now in zip(rounds,rounds[1:]):
        last=next((reading_size(x)[0]+((x.get('usage') or {}).get('output') or 0)+((x.get('usage') or {}).get('output_reasoning_tokens') or 0) for x in reversed(before) if x['kind']=='model' and reading_size(x)[0]),None)
        first=next((reading_size(x)[0] for x in now if x['kind']=='model' and reading_size(x)[0]),None);text=asked_words(dict(nodes=now))
        size=len(re.findall(r'[\u2e80-\u9fff]',text))+len(re.sub(r'[\u2e80-\u9fff]','',text))/3.5
        if last and first and text.count('\n') and size>60 and 0<first-last<size*.6:out.append(f'“{text[:12]}……”这段话可能是分几次发的：第一次模型调用只比上一轮多读了约 {first-last} 个 token，整段约 {size:.0f} 个。后面的话可能是中途才说的')
    return out

def context_hints(raw,previous,inputs,first_round=False):
    """Signs of an earlier conversation, and questions the analyst has to answer before judging."""
    asked,first=asked_words(raw),first_words(raw)
    before=' '.join(flat(x.get(f)) for p in previous for x in p['raw']['nodes'] for f in ('input','output'))
    hints,questions,tied,shared,notes=[],[],[],[],[]
    m=OPENING.search(asked) or BACK.search(asked)
    if m:hints.append('用户的提问中有“'+(m[1] if m.re is OPENING else m[0]).strip()+'”，像是接续前文')
    said=[s.strip() for s in dict.fromkeys(SAID.findall(first))][:2]
    if said:hints.append('助手的第一段输出提到“'+'”“'.join(said)+'”')
    root=next((x for x in raw['nodes'] if x['kind']=='root'),None)
    if root and last_request(decoded(root.get('input')))[1]:hints.append('本轮输入中带有更早几轮的对话，本轮提问只取最后一段')
    opener=next(iter(inputs),None)
    if opener and inputs[opener]['state'] in ('partial','rebuilt') and inputs[opener].get('read',0)>inputs[opener].get('kept',0):
        v=inputs[opener];hints.append(f"第一次模型调用实际输入约 {v['read']:,} 个 token，导出仅保留约 {v['kept']:,} 个，此前还有未记录的内容")
    plain=URL.sub(' ',asked)
    returned=' '.join(flat(x.get('output')) for x in raw['nodes'] if x['kind'] in WORKERS).casefold()+before.casefold()
    def names(text):
        """Words that look like names. In a text written in Latin letters most words are plain ones, so more is asked of them."""
        plainly=len(re.findall('[a-zA-Z]',text))>6*len(re.findall('[\u3040-\u9fff\uac00-\ud7af]',text));out=[]
        for m in WORD.finditer(text):
            w=m[0].strip('._-')
            if plainly:
                opens=not text[:m.start()].strip() or re.search(r'[.!?:\n]["“ \t]*$',text[:m.start()].rstrip(' '))
                bits=w.split(' ');w=' '.join(bits[1:]) if opens and len(bits)>1 else w
                if not (re.search(r'[\d_.+-]|[a-z][A-Z]',w) or w[:1].isupper() and not (opens and len(bits)==1)):continue
            if len(w)>2 and w.casefold() not in KEYS:out.append(w[:40].strip())
        return list(dict.fromkeys(out))
    if returned.strip():
        # A word of the user's that nothing else in the record takes up may have been misheard, or passed over.
        # Which of the two, the program cannot tell, so it only points at the word. As a question that had to be
        # answered, every request for a PPT or an Excel file raised one.
        echoed=returned+' '+' '.join([flat(x.get('input')) for x in raw['nodes'] if x['kind'] in WORKERS]+[spoken(x) for x in raw['nodes'] if x['kind'] in ('model','agent')]).casefold()
        odd=[w for w in names(plain) if w.casefold() not in echoed][:2]
        if odd:notes.append('用户提到的“'+'”“'.join(odd)+'”，在助手的输出、调用和工具返回中都没有再出现。可能是听错或写错的词，也可能是助手没有处理')
    if previous:
        ends=' '.join(flat(x.get(f)) for p in previous for x in p['raw']['nodes'] if x['kind']=='root' for f in ('input','output')).casefold()
        tied=[w for w in names(plain+'\n'+URL.sub(' ',first)) if w.casefold() in ends]
        # Numbers and longer Chinese phrases that both rounds use only raise a question: they may be ordinary words.
        shared=[w for w in dict.fromkeys(re.findall(r'(?<![\d.])\d{2,}(?![\d.])',plain+' '+first)) if re.search(r'(?<![\d.])'+w+r'(?![\d.])',ends)][:2]
        seen={ends[i:i+4] for i in range(len(ends)-3)};runs=[]
        for t in re.findall('[\u4e00-\u9fff]{4,}',plain[:400]+' '+first[:200]):
            i=0
            while i<len(t)-3:
                j=i
                while j<len(t)-3 and t[j:j+4] in seen:j+=1
                if j>i:runs.append(t[i:j+3])
                i=max(j,i+1)
        shared+=[r for r in dict.fromkeys(runs) if r in ends][:3]
    else:
        # In a round known to be the first, a name the assistant brings up is its own: a file it makes, a library it picks.
        for w in [] if first_round else [w for w in names(URL.sub(' ',first)) if w.casefold() not in asked.casefold()][:2]:
            questions.append(dict(term=w,ask='助手一开始就提到“'+w+'”，而用户本轮没有提到。可能在前序对话中提到过，也可能在导出时丢失。用户的提问还可以怎样理解？'))
        for s in said[:1]:questions.append(dict(term=s,ask='助手提到“'+s+'”，而本轮提问中没有。用户原本的要求还可能是什么？'))
        # Names in Chinese, or an assistant that acts without a word, cannot be recognised by a pattern.
        if not questions and not first_round and asked.strip():questions.append(dict(term='用户未明确说明的内容',general=True,ask=('缺少前序对话记录。' if raw.get('session_id') else '无法确定是否存在前序对话。')+'助手第一步涉及的对象，用户本轮是否都提到过？没有提到的，可能在前序对话中出现过。用户的提问还可以怎样理解？'))
    return hints+pieces(raw,previous),questions,tied,shared,notes

def build(raw,idx,previous,none_reason,following=None):
    order=[x['id'] for x in raw['nodes']]
    key={k:'N'+str(i) for i,k in enumerate(order,1)}
    turns,owner=turns_of(raw,idx);kind={x['id']:x['kind'] for x in raw['nodes']}
    ends=endings(raw);answers=later_answers(raw);inputs=input_states(raw,answers);sent=delivery(raw,owner,inputs)
    known={x.get('call_id') for x in raw['nodes'] if x['kind'] in WORKERS and x.get('call_id')}
    # A session given whole holds its earlier rounds, so nothing is missing in front of its first one.
    whole=raw.get('scope_kind')=='session'
    hints,questions,tied,shared,notes=context_hints(raw,previous,inputs,bool(none_reason) or whole)
    state='provided' if previous else 'whole_session' if whole else 'declared_none' if none_reason else 'missing' if raw.get('session_id') else 'no_session'
    fact=dict(keys=key,turns=[[key[k] for k in t] for t in turns],
        # Not every turn is a model call: a retrieval or an unpaired tool stands on its own.
        models=[key[t[0]] for t in turns if kind[t[0]] in (('model',) if any(kind[u[0]]=='model' for u in turns) else CALLERS)],unasked=[key[t[0]] for t in turns if kind[t[0]] in WORKERS],
        unanswered=[key[x['id']] for x in raw['nodes'] for c in x.get('calls') or [] if x['kind'] in CALLERS and c not in known],
        long=sum(x['kind'] in WORKERS and len(flat(x.get('output')))>=LONG for x in raw['nodes']),
        asks=[asked_words(dict(nodes=[x for x in raw['nodes'] if x['source_trace_id']==s['trace_id']])) for s in raw.get('segments') or [raw]],
        silent=[key[t[0]] for t in turns if t[0] in inputs and not spoken(next(x for x in raw['nodes'] if x['id']==t[0])).strip()],
        delivery={key[k]:dict(v,**{f:key[v[f]] for f in ('to','missed') if f in v}) for k,v in sent.items()},
        missing=raw.get('missing') or [],
        endings=[dict(e,root=key.get(e['root']),last=key.get(e['last']),answer=key.get(e['answer'])) for e in ends],
        inputs={key[k]:v for k,v in inputs.items()},
        last=[dict(v,node=key[v['node']],missing=v['missing'] and [key[k] for k in v['missing']]) for v in last_view(raw,owner,ends)],
        answers=[dict(a,at=key[a['at']],asked=key.get(a['asked'])) for a in answers],
        signs=[dict(s,nodes=[key[n] for n in s['nodes']],quiet=[key[n] for n in s['quiet']]) for s in warning_signs(raw,previous,ends)],
        note=str(raw.get('source',{}).get('note') or ''),
        following=following and dict(key=following['key'],trace=following['trace'],start=following['start'],wait=gap_minutes(raw,following['start'])),
        context=dict(state=state,reason=none_reason or '',hints=hints,notes=notes,questions=questions,tied=tied,shared=shared,
                     previous=[dict(key=p['key'],trace=p['raw']['trace_id'],nodes=len(p['raw']['nodes'])) for p in previous]))
    import signals
    # The round before this record ended with a call that read so much. A first call here that read far less was cut in between.
    ended=[x for x in previous[0]['raw']['nodes'] if signals.talks(previous[0]['raw']).get(x['id'])==signals.MAIN] if previous else []
    before=dict(id=None,read=reading_size(ended[-1])[0] or 0,size=len(flat(ended[-1].get('input')))) if ended else None
    return signals.extend(fact,raw,inputs,key,flat,before)
