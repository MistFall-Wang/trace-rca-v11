"""Create a separately reviewable, deduplicated transcript of observable fields."""
import json
import re
import hashlib
from collections import Counter,defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from intake import list_of_messages
from scan import SECRET

PRIVATE=re.compile(r'(?i)^(?:reasoning(?:[_.](?:content|text|details|summary|encrypted))?|thinking|thoughts?|antThinking|analysis|encrypted_content|chain_of_thought|scratchpad|internal_chat_message_metadata_passthrough|hidden_states?|reasoningText|redacted_thinking)$')
HIDDEN=re.compile(r'(?i)(?:authorization|secret|password|passwd|^pwd$|口令|passphrase|cookie|credential|^auth$|^bearer$|(?:access|refresh|id|auth)[_-]?token|token[_-]?value|api[_-]?key|access[_-]?key|private[_-]?key|session[_-]?token|client[_-]?key|^token$|^headers$|密码|密钥)')
# A value that begins with a Chinese character is a sentence about passwords, not a password.
_WORDS='\u2e80-\u9fff\uff00-\uffef'
_KEYS=r'(?:[a-z0-9_-]{0,40}(?:password|passwd|passphrase|passcode|secret|(?<!tik)token(?!\\*["\']?[ \t]*[:：=][ \t]*[\d,.]+(?![\w-]))|cookie|(?:api|access|secret)[_ -]?key|authorization|credential)|pwd|[\u4e00-\u9fff]{0,12}(?:密码|密钥|口令))'
_START=r'(?:^|(?<=[\s;|&$(`"\']))'
# In an address the parameters are often the very input that went wrong (an order number, a search), so they stay.
# Only what is a credential by its name, or looks like one, is hidden.
_SECRET_KEY=re.compile(r'(?i)token|secret|passw|apikey|api_key|signature|credential|(?:^|[_.-])(?:key|sig|auth|session|sessionid|sid|otp|ticket|pwd|jwt|cookie)(?:$|[_.-])|^code$')
_RANDOM=re.compile(r'(?=[^&]*\d)(?=[^&]*[A-Za-z])[A-Za-z0-9_.~%+/=-]{32,}')

def _query(query):
    out=[]
    for pair in query.split('&'):
        k,eq,v=pair.partition('=')
        out.append(k+eq+('（已隐藏）' if eq and v and (_SECRET_KEY.search(k) or _RANDOM.fullmatch(v)) else v))
    return '&'.join(out)

MASKS=[
    (r'(?is)<(analysis|think|thinking|thoughts?|antThinking|reasoning|scratchpad)\b[^>]*>.*?(?:</\1>|$)','[已隐藏内部推理]'),
    # Some models only close the tag: everything before it was thinking.
    (r'(?is)\A.*(?<![`"\'])</(?:think|thinking|thoughts?|antThinking)>(?=\s*(?:\n|\Z))','[已隐藏内部推理]'),
    (r'(?im)^((?:set-)?cookie\s*[:：])\s*[!-~].*$',r'\1 [已隐藏]'),
    (r'(?s)-----BEGIN [^-]{0,40}PRIVATE KEY-----.*?-----END [^-]{0,40}PRIVATE KEY-----','[已隐藏私钥]'),
    (r'(?i)\bauthorization\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?[^\s"\',;]{4,}','[已隐藏认证]'),
    # In a sentence these are ordinary words, so what follows has to look like a token.
    (r'(?i)\b(?:authorization\s+)?(?:bearer|basic)\s*[:=]?\s+(?=[a-z0-9_.~+/=-]*\d|[a-z0-9_.~+/=-]{20,}|(?-i:(?:[A-Za-z+/=]*[a-z][A-Z]){2}))[a-z0-9_.~+/=-]{8,}','[已隐藏认证]'),
    # Addresses first: the rule after this one would take everything behind a token= to the end of the address.
    (r'(?i)\b((?:https?|wss?|s3|gs|ftp)://[^?\s<>"\')\]'+_WORDS+r']{1,1000})\?([^\s<>"\')\]'+_WORDS+r']+)', lambda m: m[1]+'?'+_query(m[2])),
    # A quoted value ends at its closing quote. An unquoted one may hold a brace, as long as text follows it at once.
    (r"""(?i)(?:^|(?<=[\s"'\{,;，。；*_`|（(/]))\\*["']?"""+_KEYS+r"""\\*["']?[*_`]{0,3}[ \t]*(?:[:：](?![ \t*_`]*["""+_WORDS+r"""])[ \t]*[*_`]{0,3}[ \t]*(?:\n[ \t]*(?![-#*>|\d]))?(?:"[^"\n]*"|'[^'\n]*'|(?:[^\n,;}，。；]|\}(?=[A-Za-z0-9]))+)|=(?![ \t]*["""+_WORDS+r"""])[ \t]*(?:"[^"\n]*"|'[^'\n]*'|(?:[^\s,;}，。；]|\}(?=[A-Za-z0-9]))+))""",' [已隐藏敏感赋值]'),
    # The same, said in a sentence, in a table or on two lines.
    (r'(?i)((?:密码|口令|passcode|passphrase|password|api key)[^\n:：，。,;]{0,12}?(?:是|为|改成了?|设为|设成|换成|就是|is\b)\s*[:：]?\s*["“\'`]?)(?=[!-~]*\d)[!-~]{6,}',r'\1[已隐藏]'),
    (r'(?i)((?:密码|口令)[（(][^）)\n]{0,20}[）)]\s*[:：]\s*)[!-~]{4,}',r'\1[已隐藏]'),
    (r'(?i)((?:密码|口令|\bpassword)[ \t]+)(?=[!-~]*\d)(?=[!-~]*[a-z])[!-~]{6,}',r'\1[已隐藏]'),
    (r'(?im)^([ \t]*(?:密码|口令|password)[ \t]*\n[ \t]*)(?=[!-~]*\d)(?=[!-~]*[a-z])[!-~]{6,}[ \t]*$',r'\1[已隐藏]'),
    (r'(?i)(\|[ \t]*[*`]{0,2}(?:密码|口令|password|passwd|passphrase|token|secret|api[ _-]?key)[*`]{0,2}[ \t]*\|[ \t]*)(?=[!-~]*\d)[!-~]{4,}(?=[ \t]*\|)',r'\1[已隐藏]'),
    (r'(?i)(<(password|passwd|passphrase|secret|token)>)[^<\n]+(?=</\2>)',r'\1[已隐藏]'),
    # Passwords given to a command.
    (r'(?i)('+_START+r'(?:curl|wget|xh)\b(?:(?!&&)[^\n;|]|\\\n){0,400}?[ \t\n](?:-[a-z]{0,4}u|--user|--proxy-user)[= ]?[ \t]*["\']?[^\s:"\'\\]{1,80}):(?!\d+(?:\s|$))[^\s"\'\\]+',r'\1:[已隐藏]'),
    (r'('+_START+r'(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n|;&]{0,200}?\s-p)(["\']?)(?!ort\b|\d+:\d+)[^\s"\']+\2',r'\1[已隐藏]'),
    (r'('+_START+r'(?:(?:docker|podman)\s+login|mongo(?:sh|dump|restore)?)\b[^\n|;&]{0,200}?\s-p)\s+["\']?[^\s"\']+["\']?',r'\1 [已隐藏]'),
    (r'('+_START+r'redis-cli\b[^\n|;&]{0,200}?\s-a)\s+["\']?[^\s"\']+["\']?',r'\1 [已隐藏]'),
    (r'(\bsshpass\s+-p)\s*(["\']?)[^\s"\']+\2',r'\1 [已隐藏]'),
    (r'(\becho\s+(?:-n\s+)?)["\']?[^\s|"\']+["\']?(?=\s*\|\s*(?:sudo\s+-S\b|[^\n|]{0,120}--password-stdin))',r'\1[已隐藏]'),
    (r'(?i)(\baws_secret_access_key)\s+[!-~]{16,}',r'\1 [已隐藏]'),
    (r'(\s-pass(?:in|out)?\s+pass:)\S+',r'\1[已隐藏]'),
    (r'(?i)\b([a-z][a-z0-9+.-]{0,20})://[^\s/:"\'<>]{1,200}:[^\s/"\'<>]{1,200}@',r'\1://[已隐藏凭证]@'),
    (r'(?i)(--(?:password|passwd|token|secret|api-key))[= ][^\s"\']+',r'\1 [已隐藏]'),
    (r'\b([A-Z0-9_]{0,60}(?:_KEY|_PASS|_PWD|_PASSWD|_PASSWORD|_SECRET|_TOKEN))\s*=\s*(?!/)[^\s"\'$]+',r'\1=[已隐藏]'),
    # An address ends where a sentence goes on after it.
    (r'(?i)\b(https?://[^#\s<>"\')\]'+_WORDS+r']{1,1000})#[^\s<>"\')\]'+_WORDS+r']{0,500}(?:token|key|secret|code|password)=[^\s<>"\')\]'+_WORDS+r']+', r'\1#[参数已隐藏]'),
    (r'(?i)(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){0,5}\.[a-z]{2,}\b','[邮箱]'),
    (r'/Users/(?!Shared/)[^/\s]+/','~/'),
    (r'(?<![\w.])/home/[^/\s]+/','~/'),
    (r'(?<![\w.])/Users/(?!Shared\b)[^/\s"\'`<>|;,:)\]}，。；：）]+(?=$|[\s"\'`<>|;,:)\]}，。；：）])','~'),
    (r'(?i)\b[a-z]:\\+Users\\+(?!Public\b)[^\\\s"\'<>|]+','~'),
    # Eleven digits may as well be an order number or a size, so a telephone needs its name or its country code.
    (r'(?i)((?:手机|电话|联系方式|微信|短信|phone|mobile|\btel|cell)[^\d\n]{0,8}(?:\+?86[- ]?)?)1[3-9]\d(?:[- ]?\d{4}){2}(?!\d)',r'\1[手机号]'),
    (r'(?<![\w.])\+86[- ]?1[3-9]\d(?:[- ]?\d{4}){2}(?!\d)','[手机号]'),
    (r'(?i)((?:身份证|证件号?|identity|id card)[^\dA-Za-z\n]{0,8})[1-9]\d{5} ?(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]) ?\d{3}[\dXx](?!\d)',r'\1[证件号]'),
    (r'(?i)data:[^,;\s]{1,100};base64,[a-z\d/+\s=]{48,}','[二进制内容省略]'),
    (r'(?i)\b(?:sk-[a-z\d_-]{10,}|sk_(?:live|test)_\w{10,}|gh[pousr]_[a-z0-9_-]{10,}|github_pat_[a-z0-9_-]{10,}|glpat-[\w-]{15,}|hf_[a-z0-9]{20,}|npm_[a-z0-9]{20,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)\b','[凭证]')]
FILTERS=[(re.compile(p),v) for p,v in MASKS]

COMMON=set("""claude codex cursor deploy docker podman www vscode ec2-user azureuser jenkins circleci gitlab gitea shared public admin root user users guest runner
ubuntu debian centos fedora rocky alpine arch kali vagrant app apps node work workspace test home name you me nobody daemon postgres mysql mariadb oracle redis mongo mongodb
elastic elasticsearch kafka zookeeper hadoop hive spark flink airflow jovyan nginx apache tomcat www-data git gradle maven bin sys staff wheel dev data code main demo local build
web api steam minecraft grafana prometheus rabbitmq solr max mark will art orders refunds page pages index static""".split())
_NAMES=ContextVar('account_names',default=())

def account_names(*records):
    """Login names seen in home paths and as file owners. They also turn up alone elsewhere in the record."""
    text=json.dumps(records,ensure_ascii=False)
    found=set(re.findall(r'/Users/([A-Za-z][\w.-]{2,30})(?![\w.-])',text))
    # A web route such as /home/orders is no account. A home folder has something below it.
    found|=set(re.findall(r'(?<![\w.])/home/([A-Za-z][\w.-]{2,30})/',text))
    found|=set(re.findall(r'[A-Za-z]:\\+Users\\+([A-Za-z][\w.-]{2,30})(?![\w.-])',text))
    found|=set(re.findall(r'[-dlbcps][rwxsStT-]{9}[@+.]?\s+\d+\s+([A-Za-z][\w.-]{2,30})\s+[\w.-]+\s+\d',text))
    return tuple(sorted(n for n in found if len(n)>3 and n.casefold() not in COMMON))

def whole(word):
    """Where a word to hide stands. Letters and digits next to it make it another word ("sun" in "sunday"), so that
    is checked on the sides where the word itself begins or ends with one. A Chinese name is hidden wherever it stands,
    also with Latin letters right behind it."""
    edge=lambda c:c.isascii() and c.isalnum()
    return re.compile((r'(?<![A-Za-z0-9])' if edge(word[0]) else '')+re.escape(word)+(r'(?![A-Za-z0-9])' if edge(word[-1]) else ''),re.I)

@contextmanager
def hiding(names,words=()):
    """Mask login names, and any words the analyst asked to keep out of the report."""
    rule=lambda n,sub:(whole(n),sub)
    token=_NAMES.set(tuple([rule(n,'[用户名]') for n in names]+[rule(w,'[已遮住]') for w in words]))
    try:yield
    finally:_NAMES.reset(token)

# Private-use and zero-width marks are not shown by a terminal or a page, so a quote copied from either could never match them.
UNSEEN=re.compile('[\u200b-\u200f\u2060\ufeff\ue000-\uf8ff]')

def clean_text(value):
    value=UNSEEN.sub('',value)
    for pat,sub in FILTERS:
        value=pat.sub(sub,value)
    for pat,sub in _NAMES.get():
        value=pat.sub(sub,value)
    return SECRET.sub('[凭证]',value)

def clean(value):
    if isinstance(value,str):
        if value.lstrip().startswith(('{','[')):
            try:
                parsed=json.loads(value)
            except (ValueError,RecursionError):
                pass
            else:
                if isinstance(parsed,(dict,list)):
                    return json.dumps(clean(parsed),ensure_ascii=False)
        return clean_text(value)
    if isinstance(value,list):return [clean(x) for x in value]
    if isinstance(value,dict):
        if PRIVATE.fullmatch(str(value.get('type',''))) or str(value.get('role','')).lower() in ('analysis','thinking'):
            return '[已隐藏内部推理]'
        # {"name": "password", "value": "..."} hides its secret behind a harmless key.
        named=any(isinstance(value.get(k),str) and HIDDEN.search(value[k]) for k in ('name','key'))
        result={}
        for key,v in value.items():
            if PRIVATE.fullmatch(key):
                result[key]='[已隐藏内部推理]'
            elif HIDDEN.search(key) or named and key=='value':
                result[key]='[已脱敏]'
            else:result[clean_text(key)]=clean(v)
        return result
    return value

def label_value(v):
    if v is None:return '未记录'
    if v=='' or v==[] or v=={}:return '空值'
    return '有记录'

def source_summary(s):
    return {k:s[k] for k in ('provider','pageCount','cursorOpen','received','expected','exported_at','note') if k in s}

def visible(node,key):
    if key in node.get('withheld',{}):
        return '[已屏蔽] '+node['withheld'][key]
    return node.get(key)

def build_display(raw,idx):
    pool=[]
    pos={}
    def intern(value):
        serialized=json.dumps(value,ensure_ascii=False,separators=(',',':'))
        h=hashlib.sha256(serialized.encode()).hexdigest()
        if h not in pos:
            pos[h]=len(pool)
            pool.append(clean(value))
        return pos[h]
    def material(v):
        if isinstance(v,list):return dict(array=[intern(a) for a in v])
        return dict(one=intern(v))
    views=[]
    numbers={k:i for i,k in enumerate(idx['nodes'],1)}
    segments=raw.get('segments') or [raw]
    profiles=[]
    summary=Counter()
    branches=defaultdict(list)
    for row in raw['nodes']:branches[row['source_trace_id']].append(row)
    for seg in segments:
        rows=branches[seg['trace_id']]
        roots=[r for r in rows if r['kind']=='root' or r.get('root_observation')]
        explicit=roots[0] if len(roots)==1 else {}
        original=visible(explicit,'input')
        if explicit.get('kind')=='model' and 'context' in explicit.get('withheld',{}):
            original='[上下文受限，输入同步屏蔽]'
        final=visible(explicit,'output')
        start=[r['started_ms'] for r in rows if isinstance(r.get('started_ms'),(float,int))]
        finish=[r['ended_ms'] for r in rows if isinstance(r.get('ended_ms'),(float,int))]
        duration=max(finish)-min(start) if start and finish else None
        tokens=[r.get('usage') for r in rows if r['kind']=='model']
        totals=[u.get('total',u.get('total_tokens')) for u in tokens if isinstance(u,dict)]
        totals=[v for v in totals if isinstance(v,(int,float)) and not isinstance(v,bool)]
        declared=seg.get('source',{}).get('expected')
        last_model=next((r for r in reversed(rows) if r['kind']=='model' and r.get('output') is not None and not r.get('calls')),None)
        terminal=visible(last_model,'output') if last_model and final is None and seg.get('final_result') is None else None
        profiles.append(dict(lastModel=material(terminal),tid=seg['trace_id'],roots=[r['span_id'] for r in roots],
            start=explicit.get('started_at') or rows[0].get('time'),end=explicit.get('ended_at'),
            duration=duration if duration is not None and duration>=0 else None,
            models=sorted({str(r['model']) for r in rows if r.get('model')}),
            agents=sorted({str(r.get('agent') or r.get('name')) for r in rows if r['kind'] in ('root','agent') and (r.get('agent') or r.get('name'))}),
            user=[numbers[r['id']] for r in rows if r['kind']=='user' or r.get('selection') or r.get('clarification')],
            input=material(original),output=material(final),task=material(None if 'input' in explicit.get('withheld',{}) else seg.get('task')),finalResult=material(None if 'output' in explicit.get('withheld',{}) else seg.get('final_result')),
            startIndex=numbers[rows[0]['id']],size=len(rows),expected=declared,
            modelTokens=sum(totals) if totals else None,tokenCoverage=len(totals),modelCount=len(tokens),
            source=source_summary(seg['source'])))
    for n in raw['nodes']:
        meta=idx['nodes'][n['id']]
        if label_value(n.get('input'))=='有记录':summary['input']+=1
        if label_value(n.get('output'))=='有记录':summary['output']+=1
        raw_in=n.get('input')
        raw_out=n.get('output')
        context=n.get('context')
        messages=list_of_messages(raw_in)
        context_source='源端独立 context 字段'
        if context is None:
            if messages:
                context=messages
                context_source='请求消息，按原顺序'
            elif n['kind']=='model' and raw_in is not None:
                context=raw_in
                context_source='仅模型输入；无可独立确认的消息列表'
            else:context_source='未单独记录；参见父节点和调用方，不能假定模型看到过'
        flags=[]
        for field in ('input','output','context','error','selection','clarification','status_message','operation'):
            if field in n.get('withheld',{}):flags.append(field+' 按规则屏蔽')
        def pack(k,v):
            if k in n.get('withheld',{}):
                return material('[已屏蔽] '+str(n['withheld'][k]))
            return material(v)
        if 'context' in n.get('withheld',{}) and n['kind']=='model':
            # Context often duplicates input; avoid exposing it through the other panel.
            raw_in='[上下文受限，输入同步屏蔽]'
        if 'input' in n.get('withheld',{}) and n.get('context') is None:
            context=None
            context_source='输入已屏蔽，未补造上下文'
        if n.get('input_missing_reason'):flags.append(str(n['input_missing_reason']))
        if n.get('input') is None:flags.append('源输入未提供')
        if n.get('output') is None:flags.append('源输出未提供')
        if n.get('history_omitted') and '历史省略' not in meta['flags']:flags.append('历史省略')
        if label_value(context)=='有记录':summary['context']+=1
        summary['omitted']+=bool(n.get('history_omitted'))
        summary['truncated']+=bool(n.get('truncated'))
        summary['withheld']+=bool(n.get('withheld'))
        summary['unknown']+=meta['status']=='unknown'
        ms=n.get('started_ms');end=n.get('ended_ms')
        delta=end-ms if isinstance(ms,(int,float)) and isinstance(end,(int,float)) and end>=ms else None
        views.append(dict(number=numbers[n['id']],trace=n['source_trace_id'],span=n['span_id'],parent=n['source_parent_id'],
            parentNumber=numbers.get(meta['parent']),name=meta['name'],title=meta['title'],kind=meta['kind'],alias=meta['alias'],
            level=n.get('level'),status=n.get('status'),normalized=meta['status'],call=n.get('source_call_id'),
            calls=n.get('source_calls',[]),pair=[numbers[k] for k in meta['links']],model=n.get('model'),agent=n.get('agent'),
            time=n.get('started_at') or n.get('time'),end=n.get('ended_at'),duration=delta,usage=n.get('usage'),
            sourceOrder=n.get('sourceOrder'),sourceType=n.get('source_type'),lane=meta['lane'],flags=meta['flags']+flags,contextSource=context_source,
            input=pack('input',raw_in),output=pack('output',raw_out),context=pack('context',context),
            extra=material({key:visible(n,key) for key in ('selection','clarification','error','status_message','operation') if n.get(key) is not None})))
    protected=clean(dict(scope=raw['scope_kind'],sid=raw.get('session_id'),source=source_summary(raw['source']),counts=idx['counts'],
                      summary=dict(summary),profiles=profiles,spans=views,digest=raw['import_digest'],
                      paired=idx['paired'],gaps=idx['gaps']))
    protected['pool']=pool
    return protected

TEXTS=('input','output','error','context','selection','clarification','status_message','operation','name','title')

def veil(raw):
    """The record as a reader may see it: withheld fields replaced, private reasoning and secrets masked, identifiers untouched."""
    out=dict(raw,source=clean(raw.get('source') or {}),missing=clean(raw.get('missing') or []),nodes=[])
    for n in raw['nodes']:
        held=set(n.get('withheld',{}));held|={'input'} if 'context' in held and n['kind']=='model' else set()
        out['nodes'].append(dict(n,**{k:None if k in held else clean(n[k]) for k in TEXTS if n.get(k) is not None}))
    return out
