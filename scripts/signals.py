"""Signals the program can establish by itself, beyond error texts:
the same call made again and again, places where the context a model read became much shorter,
and places where a return, a call or the final output did not reach the next part of the run as it was.
Each signal that can be typed without judgement carries its type."""
import re

LONG_CALLS = 40        # more model calls than this is a long record, and no stretch of it is longer than this
SHRINK = 0.6           # an input below this share of the one before counts as shortened
BACK = 0.8             # the call after a short one reads this share of the earlier one again: the short one was a side call
TYPE = dict(link='编造事实', repeat='低效计划')   # an abnormal status is one of the four system types; which one takes a look at the record
MAIN = 'main:main'


def repeats(raw, key, flat):
    """The same tool with the same arguments, three times or more."""
    seen = {}
    for x in raw['nodes']:
        if x['kind'] not in ('tool', 'retriever', 'skill'):
            continue
        args = re.sub(r'\s+', '', flat(x.get('input')))
        if args:
            seen.setdefault((str(x.get('operation') or x.get('name') or ''), args), []).append(x['id'])
    out = []
    for (name, args), ids in seen.items():
        if len(ids) >= 3:
            out.append(dict(kind='repeat', what=f'同一调用重复 {len(ids)} 次：{name} {args[:60]}',
                            nodes=[key[i] for i in ids], quiet=[]))
    return out


def handoffs(fact):
    """Places where what one part of the run produced did not reach the next part as it was: a tool return the next
    model call did not get, or got changed; a call that has no return on record; a final output that is not what the
    last model call wrote. The model and the tool may each have done right; the fault is then in what carries their words."""
    out = []

    def add(what, brief, nodes):
        nodes = list(dict.fromkeys(n for n in nodes if n))
        if nodes:
            out.append(dict(kind='handoff', what=what + (f'，涉及 {len(nodes)} 条记录' if len(nodes) > 1 else ''), brief=brief, nodes=nodes, quiet=[]))

    sent = fact['delivery']
    add('工具返回未出现在后续模型调用的输入记录中', '返回未传入模型', [k for k, v in sent.items() if v['state'] == 'absent'])
    add('传入后续模型调用的内容与工具返回不一致', '传入内容与返回不一致', [k for k, v in sent.items() if v['state'] == 'different'])
    add('模型发起的工具调用没有对应的返回记录', '调用无返回记录', fact['unanswered'])
    add('交付给用户的最终输出与最后一次模型输出不一致', '最终输出与模型输出不一致', [e['last'] for e in fact['endings'] if e['state'] == 'different'])
    return out


def talks(raw):
    """The conversation each model call belongs to. A sub-agent has one of its own, so it is compared only with
    itself. The rounds of a session given whole go on in the same main conversation.

    Many frameworks put every model call into a span of its own: a node of a graph, a link of a chain. Such a
    wrapper holds a single model call and is no conversation; the call belongs to whatever the wrapper stands in.
    Taken for a conversation, each call would be compared with nothing, and a shortened context would go unseen."""
    by = {x['id']: x for x in raw['nodes']}
    inside = {}        # model calls below each record, at any depth
    for x in raw['nodes']:
        if x['kind'] == 'model':
            parent, seen = x.get('parent_id'), set()
            while parent in by and parent not in seen:
                seen.add(parent)
                inside[parent] = inside.get(parent, 0) + 1
                parent = by[parent].get('parent_id')
    out = {}
    for x in raw['nodes']:
        if x['kind'] == 'model':
            parent, seen = x.get('parent_id'), set()
            while parent in by and parent not in seen and by[parent]['kind'] in ('state', 'other') and inside.get(parent) == 1:
                seen.add(parent)
                parent = by[parent].get('parent_id')
            lane = re.sub(r'^\d+::', '', str(x.get('lane', 'main')))
            out[x['id']] = 'main:' + lane if (by[parent]['kind'] if parent in by else 'root') == 'root' else 'sub:' + str(parent)
    return out


def shortened(raw, inputs, key, flat, before=None):
    """Model calls that read much less than the call before them in the same conversation.
    Compaction, a cleared history and a dropped attachment all look like this; the record cannot tell which.

    Token counts decide wherever the record has them. Many exports keep only the end of a long input, so the
    recorded text grows and shrinks while the context itself did not change; the text is compared only when
    there is no count. A short call between two long ones is a side call (a title, a check, a summary) and no cut.
    `before` is the last call of the round before this record, when that round was given."""
    talk, place, rows = talks(raw), {}, {}
    for i, x in enumerate(raw['nodes']):
        if x['kind'] == 'model':
            place[x['id']] = i
            size = len(flat(x.get('input'))) if x.get('input') not in (None, '', [], {}) else 0
            rows.setdefault(talk[x['id']], []).append(dict(id=x['id'], read=inputs.get(x['id'], {}).get('read') or 0, size=size))
    out = []
    for name, calls in rows.items():
        base = before if name == MAIN else None
        for i, now in enumerate(calls):
            if base:
                counted = bool(base['read'] and now['read'])
                a, b = (base['read'], now['read']) if counted else (base['size'], now['size'])
                if a > (4000 if counted else 8000) and 0 < b < a * SHRINK:
                    after = calls[i + 1] if i + 1 < len(calls) else None
                    again = after and (after['read'] if counted else after['size'])
                    if again and again > a * BACK:
                        continue          # the next call is compared with the long one before this side call
                    unit = ' 个 token' if counted else ' 字'
                    than = key[base['id']] if base['id'] else '上一轮最后一次调用'
                    out.append(dict(id=now['id'], by='tokens' if counted else 'text',
                                    what=f'{key[now["id"]]} 的输入长度较上一次模型调用（{than}）显著下降（约 {a:,}{unit} → 约 {b:,}{unit}），早期上下文可能已被压缩或截断'
                                         + ('' if counted else '。记录中没有 token 用量数据，此处按导出保留的文字量比较；如导出仅保留了部分输入，该比较并不准确')))
            base = now
    return sorted(out, key=lambda c: place[c['id']])


def segments(fact, raw, cuts):
    """Stretches of the run: a new one at each round, at each place where the context was shortened,
    and whenever a stretch has reached forty model calls."""
    trace_of = {fact['keys'][x['id']]: x.get('source_trace_id') for x in raw['nodes']}
    out, now = [], None
    for turn in fact['turns']:
        head = turn[0]
        new_round = now is not None and trace_of.get(head) != trace_of.get(now['from'])
        full = now is not None and now['calls'] >= LONG_CALLS
        if now is None or new_round or head in cuts or full:
            now = {'from': head, 'to': turn[-1], 'calls': 0,
                   'why': '开头' if now is None else '新一轮' if new_round else '上下文缩短之后' if head in cuts else f'上一段满 {LONG_CALLS} 步'}
            out.append(now)
        now['to'] = turn[-1]
        now['calls'] += 1
    return out


def extend(fact, raw, inputs, key, flat, before=None):
    """Add the extra signals and what follows from them to the facts of a run."""
    cuts = shortened(raw, inputs, key, flat, before)
    extra = repeats(raw, key, flat) + [dict(kind='compact', what=c['what'], nodes=[key[c['id']]], quiet=[], by=c['by']) for c in cuts] + handoffs(fact)
    for i, s in enumerate(extra, len(fact['signs']) + 1):
        s['id'] = 's' + str(i)
    fact['signs'] = fact['signs'] + extra
    for s in fact['signs']:
        s['type'] = TYPE.get(s['kind'], '')
    fact['cuts'] = [key[c['id']] for c in cuts]
    fact['talk'] = {key[k]: t for k, t in talks(raw).items()}
    fact['segments'] = segments(fact, raw, set(fact['cuts']))
    # The length of a record is counted in model calls, as the method and the report say it. A short record with
    # long returns is read whole by one analyst like any other.
    fact['big'] = len(fact['models']) > LONG_CALLS
    return fact
