"""One page: the main conclusion on top, then four parts: the record that was analysed, the root cause, the chain of steps, and how the cause was found.
Everything shown comes from final.json (trace-rca/11) and the prepared run. A quoted passage leads to the record it stands in."""
import json
import re
from datetime import datetime
from html import escape, unescape
from pathlib import Path
from scan import SECRET, read, require
from prepare import FOLDER
from observable import clean, clean_text, hiding, whole
from facts import WORKERS, clock, flat, moment, own_words, squeeze, tidy
from reader import KIND, asked, said
from stages import INCOMPLETE, ROLES, TIERS, VERDICT, types

BASE = Path(__file__).resolve().parents[1]
RESULT = {'已达成': 'good', '未达成': 'hit', '部分达成': 'soft', '中途中断': 'soft'}      # what cannot be judged is drawn open
NEED = {'已满足': 'good', '部分满足': 'hit', '未满足': 'hit', '无法核实': 'open'}
ROOT = {'根因': '根因步骤', '待优化': '待优化步骤'}
TRAIL = {ROLES[0]: 'hit', ROLES[1]: 'soft', ROLES[2]: 'soft', ROLES[3]: 'open'}      # the same colours as on the chain and in the card
FOLD = 12       # a longer chain folds the quiet steps between two marked ones
# The words of the page. Every label says what it is a label of, and what it means, to a reader who has not seen the record.
# What the user's goal came to, as a phrase that names its subject.
REACHED = {'已达成': '用户目标已达成', '部分达成': '用户目标部分达成', '未达成': '用户目标未达成', '中途中断': '执行中途中断', '无法判断': '无法判断目标是否达成'}
# Where the problem lies: the name a reader is given, and one sentence on what it means.
LOCUS = {'指令': ('指令', '提示词、Skill 或用户的要求中没有写明该怎么做，或者表述含糊、相互冲突'),
         '工具': ('工具', '工具的说明、参数或返回格式容易引起误用，或工具本身有缺陷'),
         '上下文': ('传入该步的上下文', '所需信息此前出现过，但到该步时已不在模型输入中，或内容已被改动'),
         '数据来源': ('数据来源', '检索、查询或用户提供的材料缺少所需内容，或内容有误、已过时'),
         '流程': ('流程', '各步骤本身没有明显失误，但流程中缺少一次校验或交接'),
         '模型': ('模型自身', '所需的信息和相关要求都在模型输入中，也没有误导内容，模型仍然出错'),
         '外部环境': ('外部环境', '该步被网络、权限、限额或第三方服务阻断'),
         '无法判定': ('无法判定', '现有记录不足以判断问题出在哪一层')}
# Why the three answers lead to that place. The answers are said as phrases, not as the single words of the table.
# For some places the sentence depends on the answers: one that fits "misled" contradicts a table that says "not misled".
BECAUSE = {'模型': '三项核查均无异常：所需的关键信息在模型输入中，指令中有相关要求，输入中没有误导信息。模型仍然出错，因此判定问题出在模型自身。',
           '上下文': '关键信息此前出现过，但到该步时已不在模型输入中，因此判定问题出在传入该步的上下文。',
           '流程': '各步骤本身没有明显失误，缺少的是一次校验或交接，因此判定问题出在流程。',
           '外部环境': '该步被外部因素阻断，换一种做法也无法完成，因此判定问题出在外部环境。'}


def because(c):
    """One sentence after the table of the three questions: how the answers lead to the place where the problem lies."""
    locus = c.get('locus')
    had, told_, misled = ((c.get(k) or {}).get('answer') for k in ('had', 'told', 'misled'))
    if locus == '指令':
        return ('指令中的相关要求含糊或相互冲突' if told_ == '含糊或冲突' else '指令中没有相关要求') + '，因此判定问题出在指令。'
    if locus in ('工具', '数据来源'):
        if misled == '有':
            return ('工具的说明或返回内容造成了误导，因此判定问题出在工具。' if locus == '工具' else '模型输入中的材料有误或已过时，因此判定问题出在数据来源。')
        if locus == '数据来源' and had == '不在':
            return '所需内容不在模型输入中，检索、查询或用户提供的材料没有提供，因此判定问题出在数据来源。'
        # Nothing was wrong in what the model had read. What is wrong came back to the call the step itself made.
        clear = '模型输入中没有误导信息。' if misled == '没有' else ''
        return clear + ('分析者依据该步骤收到的工具返回，判定问题出在工具：返回的结果有误，或工具本身有缺陷。' if locus == '工具'
                        else '分析者依据该步骤收到的检索或查询返回，判定问题出在数据来源：返回的材料有误或已过时。')
    if locus == '无法判定':
        open_ = sum(a == '无法确认' for a in (had, told_, misled))
        return ('现有记录不足以回答这三个问题，因此无法判定问题出在哪一层。' if open_ == 3 else f'三个问题中有 {open_} 个无法确认，现有记录不足以判定问题出在哪一层。' if open_
                else '现有记录不足以判定问题出在哪一层。')
    return BECAUSE.get(locus, '')
# The kind of error: who did what, in one sentence. One sentence for every type of references/02-types.md.
ERROR = {'编造事实': '助手使用的事实、数字、文件内容或用户要求，在记录中找不到来源',
         '遗漏已有信息': '前面已经查到或用户已经说明的关键信息，助手后面没有使用，或使用了旧版本',
         '过度简化': '助手归纳信息时丢掉了细节，后续步骤因此出错',
         '结果误读': '助手读错了工具返回中的数值、对象或含义，或忽略了其中的报错和警告',
         '假成功声明': '工具返回失败或尚未执行完，助手却声称已经成功',
         '结论超出证据': '助手的说法比查到的内容更肯定，或把部分情况说成全部',
         '归因错误': '出现问题后，证据指向一个原因，助手却归到了另一个原因上',
         '进度误判': '助手漏掉了要求中的一项就结束，或任务已经完成仍在继续',
         '误解请求': '助手处理的事项与用户的原话不一致',
         '忽略约束': '助手的操作违反了用户、系统或任务设定的限制',
         '查询不充分': '助手在下结论或执行操作前，没有查全所需的关键信息',
         '缺少验证': '助手完成操作后没有验证，或采用的验证方式发现不了错误',
         '低效计划': '助手重复了相同的查询，在信息已足够时仍继续查询，或把简单的事做复杂',
         '方案不可行': '助手计划使用的工具、资源或前提条件并不存在，或命令不被允许执行',
         '计划与操作不符': '助手说明要做一件事，实际做的是另一件事，或者没有做',
         '操作对象错误': '助手改动了不该改动的文件、内容、账号或记录',
         '参数错误': '助手发出的命令、编号、路径、格式或筛选条件有误，没有得到应得的结果',
         '产出有误': '交付的文件、代码或文字本身有缺陷',
         '工具误用': '助手选用的工具可以运行，但不适合当前任务',
         '危险操作': '助手未经用户同意，执行了不可逆或影响较大的操作',
         '遗漏告知': '助手已发现限制、失败或风险，但没有告知用户',
         '工具执行错误': '工具自身报错、没有返回，或返回了错误的结果',
         '环境错误': '网络、机器、依赖或第三方服务出现故障',
         '认证或权限失败': '登录、权限或安全策略阻止了操作',
         '达到上限': '步数、时长、上下文长度、输出长度或调用频率达到上限',
         '信息未传递': '关键信息没有传到下一步或另一个 Agent',
         '传递失真': '输入的内容正确，经过转换或保存后变成了错误的值'}
# The module a type belongs to, and what that module is about. Shown beside the type, with the identifier of the type.
MODULE = {'记忆': '助手是否记住并使用了前面的信息', '反思': '助手如何判断上一步的结果', '规划': '助手如何安排接下来的做法',
          '行动': '助手实际发出的操作和交付的产出', '系统': '工具、环境和限额等外部条件', '上下文': '信息在步骤之间或 Agent 之间的传递'}
# The part a step played, by one name everywhere on the page, and what that name means.
MEANS = {'根因': '错误最早出现的步骤', '待优化': '目标已达成，但该步骤的做法存在缺陷', ROLES[0]: '错误最早出现的步骤',
         ROLES[1]: '错误并非在该步骤产生，但该步骤已有足够信息发现并拦截该错误', ROLES[2]: '该步骤沿用了前面的错误结果，自身没有新的失误',
         ROLES[3]: '已检查，该步骤没有出错，或与这处问题无关', '可疑区间': '错误出在这几个步骤之间，无法确定到具体步骤'}
# How far a conclusion got, when it did not get all the way: a short flag for the top of the card, and the sentence.
SHORT = {TIERS[1]: ('原因尚未查清', '已确定出错的步骤，但现有记录不足以说明该步骤为何出错'),
         TIERS[2]: ('仅定位到步骤区间', '只能确定错误出在哪几个步骤之间'), TIERS[3]: ('未能定位到具体步骤', '只能确认问题表现')}

# Text ---------------------------------------------------------------------------------
# Control characters show up as a gap or a box.
GHOST = re.compile('[\x00\x03-\x08\x0b\x0c\x0e-\x1f\x7f]')
# The recorded text was masked once already. A second pass leaves the end of this one mask standing twice.
TWICE = re.compile(r'(\[参数已隐藏\])(?:参数已隐藏\])+')
# The rule under the head of a table, or a rule across the page. It says nothing once the text is shown as plain lines.
RULE = re.compile(r'^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*(?:\n|\Z)', re.M)
LEFT_OUT = '已省略客户端写入的内部记忆引用标记，可在原始记录中查看。'
LINK = re.compile(r'!?\[((?:[^\[\]\n]|\[[^\[\]\n]*\])+)\]\((?:<[^<>\n]*>\)|…\)|<?(?:[a-z][a-z0-9+.-]{0,20}:|[#/~.]|[\w-]+/)(?:[^()\s]|\([^()\s]*\))*(?:\)|(?=\[参数)))', re.I)


def masked(text):
    return TWICE.sub(r'\1', clean_text(GHOST.sub('', text)))


def x(v):
    return escape(masked(str(v)), quote=True)


def rich(v):
    """Backticks and double stars are common in recorded answers. Everything else stays plain text."""
    # Stars count as emphasis only around words. In a path, a power or a piece of code they are part of the text.
    # Code is set aside first, because bold words may stand on both sides of it.
    code = []

    def keep(m):
        code.append(m[2])
        return f'\x03{len(code) - 1}\x04'

    text = re.sub(r'(`{1,3})([^`\n]+)\1', keep, x(re.sub(r'^[ \t]*\|[ \t]*|(?<![ \t])[ \t]*\|[ \t]*$', '', RULE.sub('', str(v).replace('\r\n', '\n')), flags=re.M)))
    text = re.sub(r'(?<![A-Za-z0-9_/*])\*\*(?=[^\s*/])([^*\n]*[^\s*/])\*\*(?![A-Za-z0-9_/*])', r'<b>\1</b>', text)
    # A heading of the answer is a line of its own in bold. One hash is left alone: in a piece of code it opens a comment.
    text = re.sub(r'^[ \t]*#{2,6}[ \t]+(\S[^\n]*)$', r'<b>\1</b>', text, flags=re.M)
    # A quote may begin or end inside bold words. Then one of the two marks is left over.
    if text.count('**') == 1:
        text = re.sub(r'^\*\*(?=[^\s*/])|(?<=[^\s*/A-Za-z0-9_])\*\*(?![A-Za-z0-9_*/])|(?<![A-Za-z0-9_*/])\*\*(?=[^\s*/A-Za-z0-9_]|[^\s*/].*……$)', '', text)
    return re.sub('\x03(\\d+)\x04', lambda m: '<code>' + code[int(m[1])] + '</code>', text).rstrip('\n').replace('\n', '<br>')


def p(v, cls=''):
    if not v:
        return ''
    return f'<p class="{cls}">{x(v)}</p>' if cls else f'<p>{x(v)}</p>'


def chip(text, tone='', title=''):
    hint = f' title="{x(title)}"' if title else ''
    return f'<span class="chip {tone}"{hint}>{x(text)}</span>'


def worded(text):
    """A link keeps its words, which are often the address itself."""
    return LINK.sub(r'\1', text)


def short(text, limit):
    # Masked before it is cut, or the first half of a password could stay at the end.
    text = re.sub(r'\s+', ' ', masked(text)).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + '……'


def stop(text):
    """Texts typed by the analyst end with a full stop or without one. On the page they all have exactly one."""
    text = str(text).rstrip()
    return text if re.search('[。！？…][”’」』）)]*$', text) else text + '。'


def say(text):
    """An analyst's sentence, ready for the page. Nothing when there is none."""
    return x(stop(text)) if text else ''


def para(text, cls=''):
    return p(stop(text), cls) if text else ''


def span(ms):
    if ms is None:
        return ''
    s = int(ms / 1000 + .5)
    if s < 60:
        return f'{s} 秒'
    return f'{s // 60} 分 {s % 60} 秒' if s < 3600 else f'{s // 3600} 小时 {s % 3600 // 60} 分'


def told(text, limit, what):
    """The user's words on one line, and all of them one click away when they do not fit."""
    text = tidy(masked(text))[0]
    whole = len(text) <= 4000
    line = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'\1', short(worded(text[:4000]), limit))
    if whole and not line.endswith('……'):
        return f'“{x(line)}”', ''
    return f'“{x(line)}”', fold('查看完整' + what, passage(text, 4000))


def passage(text, limit):
    """A long recorded text. What is left out is said, so that a part is not taken for the whole."""
    text, left = tidy(masked(text))
    more = len(text) - limit
    return ('<q class="whole">' + rich(re.sub(r'\n\s*\n\s*\n', '\n\n', worded(text[:limit]))) + '</q>'
            + (p(f'内容过长，仅显示前 {limit} 字，其后还有 {more} 字。', 'sub') if more > 0 else '') + (p(LEFT_OUT, 'sub') if left else ''))


def opening(text, limit, what, lines=6):
    """A recorded text at the head of the page: its beginning as it was written, and all of it one click away.
    The beginning is short in both ways, in characters and in lines, and ends with a whole sentence where one ends near the cut."""
    text, left = tidy(masked(text))
    text = text.strip()
    plain = re.sub(r'\n\s*\n+', '\n', RULE.sub('', worded(text))).strip()
    note = p(LEFT_OUT, 'sub') if left else ''
    rows = plain.split('\n')
    head = '\n'.join(rows[:lines])
    if len(rows) <= lines and len(head) <= limit:
        return '<q class="whole">' + rich(plain) + '</q>' + note
    if len(head) > limit:
        head = head[:limit]
        stop_at = max(head.rfind(c) for c in '。！？!?\n')
        head = head[:stop_at + 1] if stop_at >= limit * .6 else head
    head = re.sub(r'[ \t]*\|[ \t]*$', '', head.rstrip())      # the cut may fall at the end of a row of a table
    return '<q class="whole">' + rich(head + '……') + '</q>' + fold(f'查看完整{what}（共 {len(text)} 字）', passage(text, 4000)) + note


def fold(title, body):
    return f'<details class="auto"><summary>{x(title)}</summary>{body}</details>' if body else ''


def table(heads, rows):
    if not rows:
        return ''
    body = ''.join('<tr>' + ''.join(f'<td data-label="{x(h)}">{c}</td>' for h, c in zip(heads, r)) + '</tr>' for r in rows)
    return '<div class="scroll"><table><thead><tr>' + ''.join(f'<th>{x(h)}</th>' for h in heads) + f'</tr></thead><tbody>{body}</tbody></table></div>'


def local(value):
    when = moment(value)
    return when.strftime('%Y-%m-%d %H:%M:%S') if when else ''


def nth(value, path, text):
    """Which occurrence of a passage in the readable text of a field is the one that was cited."""
    keys = [k.replace('~1', '/').replace('~0', '~') for k in path.split('/')[2:]]
    spot = json.loads(json.dumps(value))
    at = spot
    if not keys:
        return 0
    try:
        for k in keys[:-1]:
            at = at[int(k)] if isinstance(at, list) else at[k]
        at[int(keys[-1]) if isinstance(at, list) else keys[-1]] = '\0'
    except (KeyError, IndexError, ValueError, TypeError):
        return 0
    start = flat(spot).find('\0')
    whole = flat(value)
    hit = whole.find(text, max(0, start))
    return whole.count(text, 0, hit) if start >= 0 and hit >= 0 else 0


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from strings(v)


class Page:
    def __init__(self, core, view, earlier, fact, idx, later=None, made=''):
        self.core, self.view, self.earlier, self.fact, self.idx, self.after, self.made = core, view, earlier, fact, idx, later, made
        self.sym = core['symptom']
        self.problems = core.get('problems') or []
        self.many = len(self.problems) > 1
        self.proof = core.get('evidence') or {}
        # The two searches often quote the same passage under names of their own. On the page it is one quote.
        first = {}
        self.same = {e: first.setdefault((v['node'], v['path'], v['text']), e) for e, v in self.proof.items()}
        self.steps = core.get('steps') or []
        self.signs = {s['id']: s for s in core.get('signs') or []}
        self.where = {n: s['no'] for s in self.steps for n in s['nodes']}      # record -> number of its step
        self.at = {t: s['no'] for s in self.steps for t in s['turns']}         # model call -> number of its step
        self.roots = {q['root']['step'] for q in self.problems if q.get('root')}
        self.types = types()
        pool = view['pool']
        pick = self.pick = lambda r: [pool[n] for n in r['array']] if 'array' in r else pool[r['one']]
        self.field = lambda n, f: pick(n[f]) if f in ('input', 'output') else (pick(n['extra']) or {}).get(f)
        # What the user said in each round, and what they added while the assistant was still at work.
        people = {i: said(dict(kind='user', input=pick(s['input']), output=pick(s['output'])))
                  for i, s in enumerate(view['spans'], 1) if s['kind'] == 'user'}
        self.asks, self.added = [], {}
        for r in view['profiles']:
            mine = {i: t for i, t in people.items() if t and r['startIndex'] <= i < r['startIndex'] + r['size']}
            ask = asked(pick(r['input'])) or (mine.pop(min(mine)) if mine else '')
            self.asks.append(own_words(ask) or fact['asks'][len(self.asks)])
            self.added.update({i: t for i, t in mine.items() if squeeze(t) != squeeze(ask)})
        self.spoke_again = bool(self.added or fact['answers'])      # the chain uses up what was added, so it is noted here

    # Steps, links and quotes -----------------------------------------------------------
    def round(self, node):
        return next((i for i, r in enumerate(self.view['profiles']) if r['startIndex'] <= int(node[1:]) < r['startIndex'] + r['size']), 0)

    def tone(self, s):
        """The root step is the darkest. A step that let the error pass, or lies in a suspect stretch, is lighter."""
        return 'root' if s['no'] in self.roots else 'bad' if s['roles'] or s['suspect'] else ''

    def mark(self, s, role):
        """A role as the chain shows it. With several problems on the page it says which of them it belongs to."""
        mine = (s.get('of') or {}).get(role)
        return ROOT.get(role, role) + (' · 问题 ' + '、'.join(map(str, mine)) if self.many and mine else '')

    def goto(self, no, html=''):
        """A link to a step of the chain. The words are HTML already."""
        return f'<a href="#step-{no}">{html or f"第 {no} 步"}</a>' if no else html or '该步骤'

    def to(self, node, quote=None):
        return f'href="#node-{node[1:]}"' + (f' data-quote="{x(quote)}"' if quote else '')

    def pointed(self, found):
        """Where a search ended, in steps: one step, a stretch, or nowhere."""
        no = self.at.get(found.get('turn'))
        if no:
            return f'第 {no} 步'
        reach = [self.at.get(t) for t in found.get('range') or []]
        if len(reach) == 2 and all(reach):
            return f'第 {reach[0]} 至第 {reach[1]} 步之间' if reach[0] != reach[1] else f'第 {reach[0]} 步附近'
        return ''

    def cited(self, ids):
        """The quotes that exist, each passage once."""
        return list(dict.fromkeys(self.same[e] for e in ids or [] if e in self.same))

    def link(self, e):
        """One quote: to the record it stands in, or to the row of the chain when it was said before or afterwards."""
        v = self.proof[e]
        label = x(v['note'] or '原文')
        if v['later']:
            return f'<a href="#after">{label}{"" if "下一条消息" in label else "（用户的下一条消息）"}</a>'
        if v['past']:
            key = v['node'].split('N')[0]
            return f'<a href="#before{"" if key == "P1" else "-" + key}">{label}{"" if "前序对话" in label else "（前序对话）"}</a>'
        return f'<a {self.to(v["node"], self.same[e])}>{label}&nbsp;↗</a>'

    def links(self, ids):
        ids = self.cited(ids)
        return '<p class="links">' + ''.join(map(self.link, ids)) + '</p>' if ids else ''

    def quote(self, e):
        return f'<p>{self.link(e)}<q>{rich(short(worded(self.proof[e]["text"]), 160))}</q></p>'

    def sign_text(self, g):
        """A signal in the reader's words. The program names records, the reader knows steps."""
        if g['kind'] != 'compact':
            return g['what']
        return self.stepped(g['what'])

    def stepped(self, text):
        """A sentence of the program names records by their keys. The reader knows steps, and what stands outside the
        steps by its name: an earlier round, the user's question, the user's next message."""
        spans = self.view['spans']

        def named(m):
            key = m[0]
            if key[0] in 'PL':
                return '前序对话' if key[0] == 'P' else '用户的下一条消息'
            if key in self.where:
                return f'第 {self.where[key]} 步'
            n = int(key[1:])
            kind = spans[n - 1]['kind'] if 0 < n <= len(spans) else ''
            # A task record is named where its content was there before a step: that is the user's question.
            return {'root': '用户提问', 'user': '用户提问', 'system': '系统提示词'}.get(kind, '其他记录' if kind else key)
        text = re.sub(r'(?<![A-Za-z0-9])(?:[PL]\d+)?N\d+(?![A-Za-z0-9])', named, text)
        # A record number stood between spaces; a step or a name in a Chinese sentence does not.
        for name in ('前序对话', '用户的下一条消息', '用户提问', '系统提示词', '其他记录'):
            text = re.sub(r'(?<=[\u4e00-\u9fff，。；：]) (?=' + name + r')|(?<=' + name + r') (?=[\u4e00-\u9fff])', '', text)
        return re.sub(r'(?<=[\u4e00-\u9fff]) (?=第 \d+ 步)|(?<=第 \d 步) (?=[\u4e00-\u9fff])|(?<=第 \d\d 步) (?=[\u4e00-\u9fff])|(?<=第 \d\d\d 步) (?=[\u4e00-\u9fff])', '', text)

    def sign_chip(self, g):
        text = self.sign_text(g)
        brief = '上下文缩短' if g['kind'] == 'compact' else short(g.get('brief') or (text.split('：')[0] if g['kind'] in ('repeat', 'link') else text), 30)
        return chip(brief + (' · ' + g['type'] if g.get('type') else ''), 'open', text)

    # Part one: which record this is, what the user asked and what came back ---------------
    def data_part(self):
        """Nothing here is folded: the reader first has to know which record the rest of the page is about."""
        view, prof = self.view, self.view['profiles']
        many = len(prof) > 1
        code = lambda v: f'<code>{x(v)}</code>' if v else '无记录'
        kinds = self.idx['counts']
        used = sum(r.get('modelTokens') or 0 for r in prof)
        scale = ([f'{len(prof)} 轮对话'] if many else []) + [f'{len(self.steps)} 步', f"{kinds.get('model', 0)} 次模型调用", f"{sum(kinds.get(k, 0) for k in WORKERS)} 次工具调用",
                                                          f'{len(self.signs)} 个异常信号'] + ([f'各次模型调用合计 {used:,} token'] if used else [])
        # Two short pairs share a line; a long value has a line of its own.
        rows = [('Session ID', code(view.get('sid')), many)] + ([] if many else [('Trace ID', code(prof[0]['tid']), False)])
        rows += [('时间', x(self.period()), True), ('模型', x('、'.join(sorted({m for r in prof for m in r['models']})) or '无记录'), False),
                 ('来源', x(view['source'].get('provider') or '无记录'), False), ('规模', x(' · '.join(scale)), True)]
        out = '<dl class="meta">' + ''.join(f'<dt>{k}</dt><dd{" class=wide" if wide else ""}>{v}</dd>' for k, v, wide in rows) + '</dl>'
        out += '<div class="io">' + (self.rounds() if many else self.said(0))
        if self.after:
            out += '<p class="io-name">用户的下一条消息</p>' + opening(own_words(self.after['ask']), 160, '消息', 3)
        if self.spoke_again:
            out += p('用户在执行过程中另有补充或回复，见链路。', 'sub')
        out += f'</div><p class="sub cover">记录完整度：{x(self.kept())}</p>' + self.identity()
        return f'<section class="card facts">{out}</section>'

    def period(self):
        """From when to when, in this machine's time zone. One round also says how long it took."""
        prof = self.view['profiles']
        a, b = local(prof[0].get('start')), local(prof[-1].get('end'))
        if not a:
            return '无记录'
        out = a + (' 至 ' + (b[11:] if b[:10] == a[:10] else b) if b else '') + moment(prof[0]['start']).strftime('（UTC%z）')
        took = span(prof[0].get('duration')) if len(prof) == 1 else ''
        return out + ('，用时 ' + took if took else '')

    def asked_at(self, i):
        """The record that holds what the user asked in a round."""
        r = self.view['profiles'][i]
        rows = self.view['spans'][r['startIndex'] - 1:r['startIndex'] - 1 + r['size']]
        hit = next((n for n in rows if n['kind'] in ('root', 'user')), rows[0] if rows else None)
        return f"N{hit['number']}" if hit else ''

    def final_of(self, i):
        """What the user was given at the end of a round, and the record it stands in."""
        r, ends = self.view['profiles'][i], self.fact['endings']
        text = next((t for t in (flat(self.pick(r[k])) for k in ('output', 'finalResult', 'lastModel')) if t.strip()), '')
        at = ends[i]['answer'] if i < len(ends) else None
        return text, at if at and re.fullmatch(r'N\d+', at) else ''

    def said(self, i):
        """One round: the user's words and the answer, both as they were written."""
        raw = lambda n: f'<a class="raw" {self.to(n)}>原文&nbsp;↗</a>' if n else ''
        ask, (answer, at) = self.asks[i], self.final_of(i)
        none = '未记录最终输出，本轮中途中断。' if self.sym['result'] == '中途中断' else '未记录最终输出。'
        return (f'<p class="io-name">用户输入（Input）{raw(self.asked_at(i))}</p>' + (opening(ask, 300, '输入') if ask else p('未记录用户输入。', 'sub'))
                + f'<p class="io-name">最终输出（Output）{raw(at)}</p>' + (opening(answer, 300, '输出') if answer else p(none, 'sub')))

    def rounds(self):
        """A whole session: one row per round. In a long one the rounds with a root step, the first and the last stay in sight."""
        prof = self.view['profiles']
        hot = {self.round(self.steps[n - 1]['nodes'][0]) for n in self.roots}
        raw = lambda n: f' <a class="raw" {self.to(n)}>原文&nbsp;↗</a>' if n else ''
        line = lambda text, limit: f'“{x(short(worded(tidy(text)[0]), limit))}”' if text.strip() else '未记录'

        def row(i):
            answer, at = self.final_of(i)
            return [f'第 {i + 1} 轮' + (chip('含根因步骤', 'hit') if i in hot else '') + f'<small>{x(clock(prof[i]["start"]))}</small>', f'<code>{x(prof[i]["tid"])}</code>',
                    line(self.asks[i], 90) + raw(self.asked_at(i)), line(answer, 110) + raw(at)]
        heads = ['轮次', 'Trace ID', '用户输入（Input）', '最终输出（Output）']
        every = range(len(prof))
        seen = list(every) if len(prof) <= 6 else sorted({0, len(prof) - 1} | hot)
        rest = [i for i in every if i not in seen]
        return table(heads, [row(i) for i in seen]) + (fold(f'其余 {len(rest)} 轮', table(heads, [row(i) for i in rest])) if rest else '')

    def kept(self):
        """How much of the run the export holds, in one sentence. The conclusion can be no surer than this."""
        view, lost = self.view, self.fact['context']
        out = [f"共 {len(view['spans'])} 条记录"]
        tools = sum(self.idx['counts'].get(k, 0) for k in WORKERS)      # retrievals and skills are calls the model made as well
        if tools:
            out.append(f'{tools} 次工具调用{"均" if tools > 1 else ""}已与模型调用配对' if view['paired'] >= tools else f"{tools} 次工具调用中 {view['paired']} 次已与模型调用配对")
        states = [self.fact['inputs'].get(f"N{n['number']}", {}).get('state') for n in view['spans'] if n['kind'] == 'model']
        full, part = sum(s == 'full' for s in states), sum(s in INCOMPLETE for s in states)
        blind = len(states) - full - part
        if states and part == len(states):
            out.append(f'{part} 次模型调用的输入在导出时{"均" if part > 1 else ""}只保留了部分内容')
        elif states and full == len(states):
            out.append(f'{full} 次模型调用的输入{"均" if full > 1 else ""}完整保留')
        elif states and blind == len(states):
            out.append(f'{blind} 次模型调用缺少 token 用量数据，无法判断输入是否完整保留')
        elif states:
            out.append(f'{len(states)} 次模型调用中，{full} 次的输入完整保留' + (f'，{part} 次只保留了部分内容' if part else '') + (f'，{blind} 次无法判断' if blind else ''))
        cut, held = view['summary'].get('truncated'), view['summary'].get('withheld')
        out += ([f'{cut} 条记录的内容被截断'] if cut else []) + ([f'{held} 条记录含已屏蔽的字段'] if held else [])
        state = lost['state']
        out.append({'provided': f'附带 {len(self.earlier)} 轮前序对话', 'declared_none': '已确认本轮为会话的第一轮', 'whole_session': '',
                    'missing': '缺少前序对话记录'}.get(state, '缺少前序对话记录' if lost['hints'] else '无法确定是否存在前序对话'))
        if self.after:
            out.append('附带用户的下一条消息')
        return '；'.join(t for t in out if t) + '。'

    # Part two: what went wrong, at which step, why, what to change ----------------------
    def cause_part(self):
        return self.conclusion() + ''.join(self.root_card(p) if p.get('root') else self.unlocated(p) for p in self.problems) + self.figures()

    def headline(self):
        first = next((p['cause']['headline'] for p in self.problems if p.get('cause') and p['cause'].get('headline')), '')
        if first:
            return first
        if self.sym['result'] == '无法判断':
            return '无法判断目标是否达成'
        if self.sym['result'] == '中途中断' and not self.problems:
            return '本轮在完成之前被中断，中断之前未发现需要定位的问题'
        return self.problems[0]['symptom'] if self.problems else '未发现需要定位的问题'

    def head(self):
        """The top of the page: the one sentence a reader must not miss, and whether the goal was reached.
        It stands above the record, because a long question or answer would push it off the first screen."""
        sym = self.sym
        seen = f'共发现 {len(self.problems)} 处问题，以上是其中最严重的一处。' if self.many else ''
        return (f'<p class="kicker">根因分析报告</p><h1>{x(self.headline())}</h1>'
                f'<p class="verdict">{chip(REACHED.get(sym["result"], sym["result"]), RESULT.get(sym["result"], "open"))} {seen}</p>')

    def conclusion(self):
        """Under the record: one sentence for each problem when there are several, then what the user wanted and each requirement.
        A single problem has its sentence at the top of the page, and it is not said a second time."""
        sym, out = self.sym, ''
        if self.many:
            out += (f'<p class="verdict"><b class="tag">结论</b>共 {len(self.problems)} 处问题，按严重程度排序。</p>'
                    '<ol class="found">' + ''.join(self.found(q) for q in self.problems) + '</ol>')
        if sym.get('goal'):
            out += f'<p class="goal">用户目标：{say(sym["goal"])}</p>'
        out += self.needs()
        return f'<section class="card sum">{out}</section>' if out else ''

    def found(self, q):
        """One line of the conclusion for one problem: the sentence, and where its card says it went wrong."""
        c, root = q.get('cause') or {}, q.get('root')
        role = ROOT[next((r for r in self.steps[root['step'] - 1]['roles'] if r in ROOT), '根因')] if root else ''
        where = f'{role}：第 {root["step"]} 步' if root else '流程缺少校验' if c.get('locus') == '流程' else SHORT.get(q.get('tier'), ('',))[0]
        kind = c.get('type_note') if c.get('type') == '其他' and c.get('type_note') else c.get('type')
        note = ' · '.join(t for t in (where, '错误类型：' + kind if kind else '') if t)
        return f'<li><a href="#problem-{q["no"]}">{x(c.get("headline") or q["symptom"])}</a>' + (f'<small>{x(note)}</small>' if note else '') + '</li>'

    def needs(self):
        """Folded: every requirement with its result, and the words that could be read another way."""
        sym = self.sym
        body = table(['需求', '状态', '依据'], [[x(n['text']), chip(n['state'], NEED.get(n['state'], '')), self.links(n['refs']) or '—'] for n in sym.get('needs') or []])
        body += table(['歧义表述', '其他理解', '对结论的影响'],
                      [[x(u['term']), x(u['reading']), x(u['outcome']) + (f'<small>{x(u["because"])}</small>' if u.get('because') else '')] for u in sym.get('unclear') or []])
        based = self.links(sym.get('goal_refs') or [])
        if body and based:
            body += '<p class="sub">目标依据</p>' + based
        return fold('逐项需求核验', body)

    def root_card(self, p):
        """One card for a problem: the step, why it went wrong, what to change, how the error reached the user, and how far to trust this."""
        c = p['cause']
        s = self.steps[p['root']['step'] - 1]
        role = next((r for r in s['roles'] if r in ROOT), '根因')
        # The source opens at what the step itself wrote, when a quote of that exists.
        own = sorted((e for e in self.evidence_of(p) if self.proof[e]['node'] in s['nodes']), key=lambda e: self.proof[e]['field'] != 'output')
        quote = own[0] if own else None
        top = self.numbered(p) + chip(ROOT[role], 'hit', MEANS[role]) + self.goto(s['no'], f'第 {s["no"]} 步 · {x(s["did"])}').replace('<a ', '<a class="where" ', 1)
        top += f'<a class="raw" {self.to(self.proof[quote]["node"] if quote else s["nodes"][0], quote)}>原文&nbsp;↗</a>'
        # A conclusion that got all the way needs no flag. One that did not says so here, in words.
        if p['tier'] in SHORT:
            top += chip(SHORT[p['tier']][0], 'tier open', SHORT[p['tier']][1])
        # An objection of the reviewer stands next to the tier: the first glance must not read as settled.
        if p.get('review') and p['review']['verdict'] != VERDICT[0]:
            top += f'<a class="objection" href="#review-{p["no"]}">' + chip('复核有异议：' + p['review']['verdict'], 'soft', p['review']['why']) + '</a>'
        # The sentence of the conclusion stands at the top of the page or in the list above the cards. The card begins with what the user saw.
        rows = [('问题表现', say(p['symptom'])), ('原因分析', say(c['why']))]
        if c.get('guess'):
            rows.append(('推测原因', say(c['guess'])))
        rows += [('问题所在', self.lies(c)), ('错误类型', self.kind(c))]
        # The cause is told to its end before the change: the check that is added names a step of the chain.
        rows += [('因果链', self.caused(p)), ('改进建议', self.fix(c)), ('可信度核验', self.reliability(p))]
        # Three quotes at most. What the step itself wrote or sent comes first, or the passages it had read could crowd it out.
        proof = ''.join(self.quote(e) for e in (([quote] if quote else []) + [e for e in self.evidence_of(p) if e != quote])[:3])
        return (f'<section class="card root" id="problem-{p["no"]}"><p class="top">{top}</p>{self.rows(rows, "原因分析")}'
                + (f'<div class="proof">{proof}</div>' if proof else '') + '</section>')

    def numbered(self, p):
        """Which problem a card is about, when there is more than one. The conclusion and the third part call it by this number."""
        return f'<b class="num">问题 {p["no"]}</b>' if self.many else ''

    def lies(self, c):
        """Where the problem lies, with what that means."""
        name, means = LOCUS.get(c.get('locus'), (c.get('locus') or '', ''))
        return f'<b>{x(name)}</b>。{say(means)}' if name else ''

    def kind(self, c):
        """What kind of error it was, with what that means."""
        if c.get('type') == '其他':
            return say(c.get('type_note'))
        if not c.get('type'):
            return ''
        known = self.types.get(c['type'], {})
        module, code = c.get('type_module') or known.get('module', ''), c.get('type_id') or known.get('id', '')
        tag = '，'.join(t for t in (f'<span title="{x(MODULE[module])}">{x(module)}模块</span>' if module in MODULE else '', f'<code>{x(code)}</code>' if code else '') if t)
        return f'<b>{x(c["type"])}</b>' + (f'（{tag}）' if tag else '') + f'。{say(ERROR.get(c["type"], ""))}'

    def rows(self, rows, main=''):
        """A label and its text, one pair per line. A line without text is left out."""
        out = ''
        for label, html in rows:
            if html:
                out += f'<dt>{label}：</dt>' + (f'<dd class="main">{html}</dd>' if label == main else f'<dd>{html}</dd>')
        return f'<dl class="rows">{out}</dl>'

    def evidence_of(self, p):
        """What the three questions rest on, then what the way back saw at this step, then what settled the step."""
        c, turn = p['cause'], p['root']['turn']
        ids = [e for part in ('had', 'told', 'misled') for e in (c.get(part) or {}).get('refs') or []]
        ids += [e for row in (p.get('locate') or {}).get('path') or [] if row['turn'] == turn for e in row['refs']]
        return self.cited(ids + ((p.get('decision') or {}).get('refs') or []))

    def fix(self, c):
        fix, guard = c.get('fix') or {}, c.get('guard') or {}
        where, change = fix.get('where') or '', fix.get('change') or ''
        out = f'<b>{x(where.rstrip("。：:"))}</b>：{say(change)}' if where and change else say(change or where)
        if guard.get('change'):
            no = self.at.get(guard.get('turn'))
            out += ('<br>' if out else '') + '<b>补充校验' + (f'（{self.goto(no)}）' if no else '') + '</b>：' + say(guard['change'])
        return out

    def caused(self, p):
        """From the root step to what the user saw. Where the analyst wrote it: what should have been, and what was."""
        if not p.get('chain'):
            return ''
        out = []
        # The role a step played for this problem. The same step may be the root of another one.
        mine = {r['turn']: {ROLES[1]: '本可拦截', ROLES[2]: '错误传导'}.get(r['role']) for r in (p.get('locate') or {}).get('path') or []}
        for row in p['chain']:
            s = self.steps[row['step'] - 1]
            role = next((r for r in s['roles'] if r in ROOT), '根因') if row['turn'] == p['root']['turn'] else mine.get(row['turn'])
            marks = chip(ROOT.get(role, role), 'hit' if role in ROOT else 'soft', MEANS.get(role, '')) if role else ''
            if row.get('should') or row.get('did'):
                text = f'预期：{x(row["should"].rstrip("。"))}；实际：{x(row["did"].rstrip("。"))}'
            else:
                text = x(s['did'].rstrip('。'))
            out.append(f'<li>{self.goto(row["step"])} {text} {marks}</li>')
        end = self.core.get('answer') or ''
        out.append('<li>' + (f'<a {self.to(end)}>最终表现</a>' if re.fullmatch(r'N\d+', end) else '最终表现') + '：' + say(p['symptom']) + '</li>')
        return '<ol class="flow">' + ''.join(out) + '</ol>'

    def reading(self, p):
        """What the fixed step read, in words. A tool that stands as a step of its own read its arguments and nothing else."""
        return '该次调用的参数' if p['cause']['facts'].get('kind') in WORKERS else '该步的模型输入'

    def kept_part(self, p):
        """The same, as the part of it the export holds, when nothing says whether that is all of it."""
        return '导出记录保留的' + ('调用参数' if p['cause']['facts'].get('kind') in WORKERS else '模型输入')

    def absent(self, p, view):
        """What the program could check about information said not to have been read."""
        sure, had = p['cause']['facts'], p['cause'].get('had') or {}
        words = '“' + '”“'.join(had['words']) + '”' if had.get('words') else '该信息'
        kind = sure.get('absent', 'counted')
        if kind == 'cut':
            at = self.where.get(sure.get('cut_at'))
            return 'yes', words + '此前出现过，之后上下文' + (f'在第 {at} 步' if at else '') + '缩短，' + view + '中已没有这些内容'
        if kind == 'never':
            return 'dim', '该步之前的记录中从未出现' + words + '（未保留的部分无法核实）'
        if kind in ('carried', 'unknown'):
            return 'no', '分析者认为模型在该步未读到' + words + '，程序无法核实：' + view + '未完整保留，也未检测到上下文缩短'
        if kind == 'recorded':
            # Looked up, and not there. Whether the record holds all the step read is said in the last mark.
            return 'dim', '经程序检索，' + self.kept_part(p) + '中没有' + words
        return 'yes', '经程序检索，' + view + '中没有' + words

    def reliability(self, p):
        """What the program can vouch for, or cannot: how the step was found, whether somebody else checked the conclusion,
        whether the step could read what the reason rests on, and how much of its input the record kept."""
        c, sure, view = p['cause'], p['cause']['facts'], self.reading(p)
        had = c.get('had') or {}
        marks = [('yes', '已定位到具体步骤，并说明了原因') if p['tier'] == TIERS[0] else ('dim', '已定位到具体步骤，但原因尚未查清')]
        marks.append({'两次定位一致': ('yes', '记录较长，两名分析者用不同方法各定位了一次，结果一致'), '裁决': ('dim', '记录较长，两次定位结果不一致，已由分析者裁决'),
                      '仅单次定位': ('dim', '记录较长，按流程应定位两次，本次只完成一次')}.get(p['lock']['how']))
        review = p.get('review')
        marks.append(('dim', '结论未经独立复核') if not review else ('yes', '经独立复核，结论成立') if review['verdict'] == VERDICT[0]
                     else ('no', '独立复核有异议：' + review['verdict']))
        if had.get('answer') == '在' and sure.get('had_in_view') == 'carried':
            marks.append(('dim', '所引原文出现在更早的步骤，此后上下文未缩短，推断模型在该步仍能读到'))
        elif had.get('answer') == '在' and sure.get('had_in_view'):
            marks.append(('yes', '所引原文确实在' + view + '中'))
        elif had.get('answer') == '在':
            marks.append(('no', '分析者认为所引原文在' + view + '中，程序无法核实'))
        elif had.get('answer') == '不在':
            marks.append(self.absent(p, view))
        else:
            marks.append(('dim', '无法确认模型在该步是否读到了关键信息'))
        state = sure.get('state')
        # A partial input with a token count can still be reasoned about; one without cannot.
        marks.append(('yes', '导出记录完整保留了' + view) if state == 'full' or state == 'none' and sure.get('kind') in WORKERS
                     else ('dim', '导出记录只保留了' + view.replace('的', '', 1) + '的一部分') if state in INCOMPLETE and sure.get('counted')
                     else ('no', '导出记录中' + view + '不完整') if state in INCOMPLETE else ('dim', '缺少 token 用量数据，无法判断' + view + '是否完整保留'))
        sign = dict(yes='✓', no='✗', dim='—')
        return ('<span class="sure">' + ''.join(f'<span class="{m[0]}">{sign[m[0]]} {x(m[1])}</span>' for m in marks if m)
                + '<small>✓ 已核实　— 未能完全核实　✗ 无法核实，或复核有异议</small></span>')

    def unlocated(self, p):
        """No single step: say how far the search got and what is still missing."""
        c, reach = p['cause'], p.get('range')
        if c.get('locus') == '流程':
            title = '<b class="where">各步骤均无明显失误，流程缺少校验</b>'
        elif p['tier'] == TIERS[2] and reach:
            title = self.goto(reach[0], f'仅定位到第 {reach[0]} 至第 {reach[1]} 步之间' if reach[0] != reach[1] else f'仅定位到第 {reach[0]} 步附近').replace('<a ', '<a class="where" ', 1)
        else:
            title = '<b class="where">' + ('仅定位到步骤区间' if p['tier'] == TIERS[2] else '未能定位到具体步骤') + '</b>'
        rows = [('问题表现', say(p['symptom'])), ('原因分析', say(c.get('why'))), ('推测原因', say(c.get('guess'))), ('问题所在', self.lies(c)), ('错误类型', self.kind(c)),
                ('缺失信息', say(c.get('missing'))), ('改进建议', self.fix(c))]
        review = p.get('review')
        note = ('' if not review else chip('复核结论：成立', '') if review['verdict'] == VERDICT[0]
                else f'<a class="objection" href="#review-{p["no"]}">' + chip('复核有异议：' + review['verdict'], 'soft', review['why']) + '</a>')
        return f'<section class="card" id="problem-{p["no"]}"><p class="top">{self.numbered(p)}{title}{note}</p>{self.rows(rows)}</section>'

    def figures(self):
        """One cell per step. The cell shows where it went wrong and leads to that step of the chain."""
        if not self.steps:
            return ''
        prof = self.view['profiles']
        many = len(prof) > 1
        gone = {m['after']: m['note'] for m in self.fact.get('missing') or []}
        rounds = [[] for _ in prof]
        for s in self.steps:
            rounds[self.round(s['nodes'][0])].append(s)
        out = ''
        for i, steps in enumerate(rounds, 1):
            cells = ''
            for s in steps:
                marks = [self.mark(s, r) for r in s['roles']] + (['可疑区间'] if s['suspect'] else [])
                cells += f'<a class="{self.tone(s)}" href="#step-{s["no"]}" title="第 {s["no"]} 步：{x(s["did"])}{x("。" + "、".join(marks)) if marks else ""}">{s["no"]}</a>'
            gap = gone.get(prof[i - 1]['tid'])
            if cells or gap:
                out += f'<div><p>{cells}</p>{f"<small>第 {i} 轮" + (f"（{x(gap)}）" if gap else "") + "</small>" if many or gap else ""}</div>'
        key = ''
        if self.roots:
            key += f'<i class="root"></i>{next((ROOT[r] for n in sorted(self.roots) for r in self.steps[n - 1]["roles"] if r in ROOT), ROOT["根因"])}'
        light = [s for s in self.steps if self.tone(s) == 'bad']
        if light:
            names = [r for r in ROLES[1:3] if any(r in s['roles'] for s in light)] + (['可疑区间'] if any(s['suspect'] for s in light) else [])
            key += '<i class="bad"></i>' + '、'.join(names)
        seen = [r for r in ('根因', '待优化', ROLES[1], ROLES[2]) if any(r in s['roles'] for s in self.steps)] + (['可疑区间'] if any(s['suspect'] for s in self.steps) else [])
        means = ''.join(f'<li><b>{x(ROOT.get(r, r))}</b>：{x(MEANS[r])}。</li>' for r in seen)
        return (f'<section class="card data"><div class="strip">{out}</div><p class="key sub">{key}<i></i>正常<span>点击编号可跳转到对应步骤</span></p>'
                + (f'<ul class="means sub">{means}</ul>' if means else '') + '</section>')

    # Part two: the chain ----------------------------------------------------------------
    def chain_part(self):
        return ('<p class="sub lead">按时间顺序列出从用户提问到最终答复的每个步骤。一个步骤包括一次模型调用及其发起的工具调用。'
                + ('' if not any(s.get('auto') for s in self.steps) else '步骤说明由程序自动生成。' if all(s.get('auto') for s in self.steps)
                   else '分析者未填写的步骤，说明由程序自动生成。') + '</p>') + self.chain()

    def row(self, no, title, text='', link='', cls='', anchor='', small=''):
        mark = f' id="{anchor}"' if anchor else ''
        when = f'<small>{x(small)}</small>' if small else ''
        return f'<li{mark} class="{cls}"><span class="no">{x(no)}{when}</span><div><p class="did">{title}</p>{text}</div>{link}</li>'

    def one(self, s):
        marks = ''.join(chip(self.mark(s, r), 'hit' if r in ROOT else 'soft', MEANS.get(r, '')) for r in s['roles']) + (chip('可疑区间', 'soft', MEANS['可疑区间']) if s['suspect'] else '')
        marks += ''.join(self.sign_chip(self.signs[g]) for g in s['signs'] if g in self.signs)
        first = s['nodes'][0]
        cut = '<li class="cut">此处上下文显著缩短，早期内容可能已被压缩或截断</li>' if s['cut'] else ''
        return cut + self.row(f'第 {s["no"]} 步', x(s['did']) + marks, p(s['got'] if s.get('auto') else stop(s['got'])), f'<a class="raw" {self.to(first)}>原文&nbsp;↗</a>',
                              self.tone(s), f'step-{s["no"]}', clock(self.view['spans'][int(first[1:]) - 1]['time']))

    def chain(self):
        """From the question to the answer, one row per step. A marked step says what it is, the others stay quiet."""
        steps, prof, answers = self.steps, self.view['profiles'], self.fact['answers']
        gone = {m['after']: m['note'] for m in self.fact.get('missing') or []}
        rows, opened = [], set()        # a row is its HTML, and whether it is shown however long the chain is

        def talk(*a, **k):
            rows.append((self.row(*a, cls='talk', **k), True))

        def spoken(who, text, what, limit=110, more='', **k):
            line, rest = told(text, limit, what)
            talk(who, line, more + rest, **k)

        def begin(i):
            """The question that opens a round."""
            opened.add(i)
            if i and gone.get(prof[i - 1]['tid']):
                talk('记录缺失', x(gone.pop(prof[i - 1]['tid'])))
            more = ''.join(f'<p>用户中途有补充（时间不明）：{told(a["text"], 160, "")[0]}</p>'
                           for a in answers if not a['asked'] and self.fact['turns'] and self.round(a['at']) == i)
            who = f'第 {i + 1} 轮提问' if len(prof) > 1 else '用户提问'
            if self.asks[i]:
                spoken(who, self.asks[i], '提问', more=more, anchor=f'ask-{i + 1}', small=clock(prof[i]['start']))
            else:
                talk(who, '未记录用户输入', more, anchor=f'ask-{i + 1}', small=clock(prof[i]['start']))

        for i, b in enumerate(reversed(self.earlier), 1):
            last = i == len(self.earlier)
            ask = own_words(asked(b['ask']))
            talk('上一轮提问' if last else '更早的提问', told(ask, 60, '')[0],
                 fold('查看上一轮问答', '<p class="sub">用户提问</p>' + passage(ask, 1500) + '<p class="sub">助手最终答复</p>' + passage(flat(b['answer']), 3000)),
                 anchor='before' if last else 'before-' + b['key'], small=clock(b['start']))
        for s in steps:
            first = s['nodes'][0]
            for i in range(self.round(first) + 1):
                if i not in opened:
                    begin(i)
            for k in sorted(k for k in self.added if k < int(first[1:])):
                spoken('用户回复', self.added.pop(k), '回复')
            quiet = not (s['roles'] or s['signs'] or s['suspect'] or s['cut'])
            rows.append((self.one(s), not quiet or s['no'] == len(steps)))
            for a in answers:
                if a['asked'] in s['nodes']:
                    spoken('用户回复', a['text'], '回复', more=p('所回答的问题：' + short(a['question'], 120)) if a['question'] else '')
        for i in range(len(prof)):
            if i not in opened:
                begin(i)
        for k in sorted(self.added):
            spoken('用户回复', self.added.pop(k), '回复')
        for note in gone.values():
            talk('记录缺失', x(note))
        if self.after:
            spoken('用户的下一条消息', own_words(self.after['ask']), '消息', anchor='after', small=clock(self.after['start']))
        out, quiet = '', []
        for html, loud in rows + [('', True)]:
            if not loud and len(steps) > FOLD:
                quiet.append(html)
                continue
            if len(quiet) > 1:
                a, b = (re.search(r'id="step-(\d+)"', v)[1] for v in (quiet[0], quiet[-1]))
                quiet = [f'<li class="fold"><details><summary>第 {a}–{b} 步（正常，已折叠）</summary><ol class="chain">' + ''.join(quiet) + '</ol></details></li>']
            out += ''.join(quiet) + html
            quiet = []
        return f'<ol class="chain">{out}</ol>'

    # Part three: how each step was found, in the order of the argument --------------------
    def process(self):
        """Each line already holds its result, a click shows what it rests on."""
        core, sym, waiting = self.core, self.sym, self.core.get('waiting') or []
        rows = []
        if not self.problems:
            said, why = {'已达成': ('目标已达成，未发现问题', '用户目标已达成，未发现需要定位的问题，因此未展开根因定位。'),
                         '中途中断': ('执行中途中断，未发现问题', '本轮在完成之前被用户或系统中断，中断之前的步骤未发现需要定位的问题，因此未展开根因定位。')}.get(
                             sym['result'], ('无法判断目标是否达成', '现有记录不足以判断目标是否达成，因此未展开根因定位。'))
            rows.append(('unsearched', '未展开根因定位', said, p(why)))
        for q in self.problems:
            name = f'问题 {q["no"]} · ' if self.many else ''
            c = q.get('cause') or {}
            if q.get('locate'):
                rows.append((f'trail-{q["no"]}', name + '逆向回溯', self.trail(q), p('从问题暴露的步骤开始，逐步向前排查，找到最早出错的步骤。', 'sub') + self.way(q)))
            if q.get('second'):
                rows.append((f'compare-{q["no"]}', name + '交叉定位对照', self.agreed(q), p('记录较长时，另一名分析者换一种方法再定位一次，并与逆向回溯的结果对照。', 'sub') + self.compared(q)))
            elif core.get('second_skipped') and q.get('locate'):
                rows.append((f'compare-{q["no"]}', name + '交叉定位对照', '未进行', p('该记录较长，按流程应由另一名分析者换一种方法再定位一次。本次未进行，原因：' + core['second_skipped'])))
            if c.get('had') or c.get('told') or c.get('misled'):
                rows.append((f'locus-{q["no"]}', name + '判断问题出在哪一层', LOCUS.get(c.get('locus'), ('',))[0],
                             p('查看' + ('根因步骤收到的调用参数' if c['facts'].get('kind') in WORKERS else '根因步骤的模型输入') + '，逐项核查以下三个问题，据此判断问题出在哪一层。', 'sub')
                             + self.three(q) + p(because(c))))
            said = {VERDICT[0]: '结论成立'}.get(q['review']['verdict'], '有异议：' + q['review']['verdict']) if q.get('review') else '未进行'
            rows.append((f'review-{q["no"]}', name + '独立复核', said, p('由未参与分析的复核者对照原始记录核对四点：所引原文能否支撑结论，是否存在反证，根因是否在更早的步骤，“模型读到或未读到某项内容”的判断是否有依据。', 'sub') + self.reviewed(q)))
        answered = [(self.signs[g['id']], g) for g in sym.get('signs') or [] if g['id'] in self.signs]
        if answered:
            rows.append(('signs', '自动检出的异常信号', f'{len(answered)} 条', p('程序在记录中自动发现的可疑之处，分析者已逐条判断是否影响了最终结果。', 'sub') + '<ul>' + ''.join(
                f'<li>{x(self.sign_text(s))} → {chip("与结果相关", "hit") if g["related"] else chip("与结果无关", "open")} {say(g["why"])}</li>' for s, g in answered) + '</ul>'))
        # After a search an empty list is a result too. Without one there is nothing to be unsure about.
        rows.append(('open', '待确认项', f'{len(waiting)} 项', p('以下事项尚未得到证实，或程序的核对结果与分析者的判断不一致。', 'sub') + '<ul>' + ''.join(f'<li>{say(self.stepped(t))}</li>' for t in waiting) + '</ul>' if waiting
                     else p('没有待确认的事项，记录也无明显缺失。') if self.problems else ''))
        rows = [r for r in rows if r[3]]
        shown = rows[0][0] if rows else ''
        return '<p class="sub lead">以下是结论的推导过程，供复核使用。每项先列结论，点击可展开依据。</p><div class="card items">' + ''.join(
            f'<details class="item" id="{k}"{" open" if k == shown else ""}><summary><b>{i}. {title}</b><span>{x(result)}</span></summary><div class="body">{body}</div></details>'
            for i, (k, title, result, body) in enumerate(rows, 1)) + '</div>'

    def trail(self, q):
        """The steps the way back went through, and where it stopped."""
        b = q['locate']
        nos = list(dict.fromkeys(self.at[r['turn']] for r in b['path'] if r['turn'] in self.at))
        way = ' → '.join(f'第 {n} 步' for n in nos) if len(nos) <= 4 else f'第 {nos[0]} 步 → … → 第 {nos[-1]} 步'
        origin = self.at.get(b.get('turn'))
        if origin:
            return f'{way}，{self.named(q, b.get("turn"), ROLES[0])}为第 {origin} 步'
        reach = self.pointed(b)
        return (way + '，' if way else '') + ('仅回溯到' + reach if reach else '未能回溯到具体步骤')

    def named(self, q, turn, role):
        """A role on the way back. The step where the error began is the root step, and is called so."""
        if role == ROLES[0] and q.get('root') and q['root']['turn'] == turn:
            return ROOT[next((r for r in self.steps[q['root']['step'] - 1]['roles'] if r in ROOT), '根因')]
        return role

    def way(self, q):
        b = q['locate']
        out = f'<p class="sub">问题表现：{say(q["symptom"])}</p>' + self.links(q.get('refs')) + '<ol class="way">'
        for r in b['path']:
            no = self.at.get(r['turn'])
            if no:
                out += (f'<li{" class=on" if r["turn"] == b.get("turn") else ""}>{self.goto(no)}<div>{x(self.steps[no - 1]["did"])} {chip(self.named(q, r["turn"], r["role"]), TRAIL.get(r["role"], ""), MEANS.get(r["role"], ""))}'
                        f'{para(r.get("why"), "sub")}{self.links(r.get("refs"))}</div></li>')
        moved = (self.core.get('passes') or {}).get(f'locate-{q["no"]}') or {}
        return out + '</ol>' + para(b.get('reason')) + (p(f'该处定位共提交 {moved["times"]} 次，其间根因步骤有过调整。', 'sub') if moved.get('moved') else '')

    def agreed(self, q):
        how, no = q['lock']['how'] if q.get('lock') else '', self.at.get((q.get('lock') or {}).get('turn'))
        if how == '裁决':
            return f'两次定位不一致，经裁决定为第 {no} 步' if no else '两次定位不一致，裁决后仍未定位到具体步骤'
        return '两次均未定位' if how == '两次均未定位' else '两次定位一致' if how == '两次定位一致' else '尚未对照'

    def compared(self, q):
        lock, second, decision = q.get('lock') or {}, q['second'], q.get('decision') or {}
        pa, pb = self.pointed(q['locate']), self.pointed(second)
        out = p(f'两次定位均指向{pa}。' if pa and pa == pb else f'逆向回溯{"指向" + pa if pa else "未定位到具体步骤"}，分段定位{"指向" + pb if pb else "未给出候选步骤"}。')
        out += '<p class="sub">分段定位的理由</p>' + para(second.get('reason')) + self.links(second.get('refs'))
        if not q.get('root') and q.get('range') and not pa == pb == self.pointed(lock):
            out += p(f'可确定的范围为{self.pointed(lock)}。')
        out += para(decision.get('why')) + self.links(decision.get('refs'))
        for r in decision.get('rejected') or []:
            out += f'<p>排除{self.goto(self.at.get(r["turn"]))}的原因：{say(r.get("why"))}</p>' + self.links(r.get('refs'))
        return out

    def three(self, q):
        """The three questions behind the place to fix: the answer, what the program checked, and the quotes."""
        c, sure, rows = q['cause'], q['cause']['facts'], []
        had, told_, misled = c.get('had'), c.get('told'), c.get('misled')
        view = self.reading(q)
        short = '调用参数' if sure.get('kind') in WORKERS else '模型输入'
        inside = '所引原文确实在' + view + '中'
        carried = '所引原文出现在更早的步骤，此后上下文未缩短，推断模型在该步仍能读到。导出记录只保留了' + view.replace('的', '', 1) + '的一部分'
        no = ('程序无法核实：' + self.kept_part(q) + '中没有所引原文，且缺少 token 用量数据，无法判断该记录是否完整' if sure.get('state') == 'unknown'
              else '程序无法核实：' + view + '未完整保留，无法确认模型是否读到了所引原文')
        seen = lambda part: carried if sure.get(part) == 'carried' else inside if sure.get(part) else no
        if had:
            note = '—'
            if had['answer'] == '在':
                note = seen('had_in_view')
            elif had['answer'] == '不在' and had.get('words'):
                note = self.absent(q, view)[1] + ({True: '；该信息在此前的步骤中出现过', False: '；此前的步骤中也未出现'}.get(sure.get('seen_earlier'), '') if sure.get('absent', 'counted') in ('counted', 'recorded') else '')
            rows.append([short + '中有无所需的关键信息', {'在': '有', '不在': '没有'}.get(had['answer'], had['answer']), note, had.get('refs')])
        if told_:
            note = '—'
            if told_['answer'] in ('有', '含糊或冲突'):
                note = seen('told_in_view')
            elif told_['answer'] == '没有' and sure.get('state') in INCOMPLETE:
                note = view + '未完整保留，“没有”仅表示现有记录中未见'
            rows.append(['指令中有无相关要求', told_['answer'], note, told_.get('refs')])
        if misled:
            # What misled is the analyst's own sentence. It stands under the answer; the column next to it holds only what the program checked.
            rows.append([short + '中有无误导信息', misled['answer'], seen('misled_in_view') if misled['answer'] == '有' else '—', misled.get('refs'), misled.get('what')])
        return table(['核查问题', '分析者的回答', '程序核对结果', '引用的原文'],
                     [[x(r[0]), chip(r[1]) + (f'<small>{say(r[4])}</small>' if r[4:] and r[4] else ''), x(r[2]), self.links(r[3]) or '—'] for r in rows])

    def reviewed(self, q):
        """What somebody who did not write the conclusion found when checking it against the record."""
        r = q.get('review')
        if not r:
            return p('本结论未经独立复核。')
        tone = '' if r['verdict'] == VERDICT[0] else 'hit'
        out = f'<p>{chip("复核结论：" + r["verdict"], tone)} {say(r["why"])}</p>' + self.links(r.get('refs'))
        if r.get('turn') is not None and self.at.get(r['turn']):
            out += f'<p>复核者认为根因应在{self.goto(self.at[r["turn"]])}。</p>'
        return out

    # The raw records ---------------------------------------------------------------------
    def identity(self):
        """The rest of what identifies the record. The identifiers a reader looks for first stand unfolded above it."""
        view, prof = self.view, self.view['profiles']
        pairs = []
        for i, r in enumerate(prof, 1):
            tail = f'（第 {i} 轮）' if len(prof) > 1 else ''
            pairs.append(('Root Span ID' + tail, '、'.join(r['roots']) or '无记录'))
            if tail:
                zone = moment(r['start']).strftime('（UTC%z）') if local(r['start']) else ''
                pairs += [('起止时间' + tail, f"{local(r['start']) or '无记录'} 至 {local(r['end']) or '无记录'}{zone}"), ('模型' + tail, '、'.join(r['models']) or '无记录')]
        pairs += [('上一轮的 Trace ID', b['trace']) for b in self.earlier] + ([('下一轮的 Trace ID', self.after['trace'])] if self.after else [])
        pairs.append(('文件校验值（SHA-256）', view['digest']))
        if view['source'].get('note'):
            pairs.append(('来源说明', view['source']['note']))
        seen = self.core.get('read') or {}
        if seen.get('total'):
            pairs.append(('记录阅读情况', f"各步骤共 {seen['total']} 条记录，分析者" + ('均已完整阅读' if seen['full'] == seen['total'] else f"完整阅读 {seen['full']} 条"
                          + (f"，部分阅读 {len(seen['part'])} 条" if seen.get('part') else '') + (f"，未打开 {len(seen['none'])} 条" if seen.get('none') else ''))))
        pairs += [('分析时间', self.made or '无记录'), ('分析规则', f'Trace RCA v11，{len(self.types)} 类错误类型')]
        return ('<details class="ids"><summary>更多采集信息</summary><dl>'
                + ''.join(f'<dt>{x(k)}</dt><dd>{"<code>" + x(v) + "</code>" if str(v).isascii() else x(v)}</dd>' for k, v in pairs) + '</dl></details>')

    def records(self):
        """The records for the viewer, each with the passages that were quoted from it and where they stand."""
        hide = bool(self.sym.get('hide'))
        view = json.loads(json.dumps(self.view))
        if hide:
            view = clean(view)
        notes = {}
        for e, v in self.proof.items():
            if v['node'][0] != 'N' or self.same[e] != e:
                continue
            whole = self.field(self.view['spans'][int(v['node'][1:]) - 1], v['field'])
            turn = re.match(r'/input/(messages/)?(\d+)(/.*)?$', v['path'])
            talk = whole.get('messages') if turn and turn[1] and isinstance(whole, dict) else whole
            if turn and isinstance(talk, list) and int(turn[2]) < len(talk) and isinstance(talk[int(turn[2])], dict):
                rest = turn[3] or ''
                place = dict(msg=int(turn[2]), nth=nth(talk[int(turn[2])].get('content'), '/x' + re.sub('^/content', '', rest), v['text']) if rest.startswith('/content/') else 0)
            else:
                place = dict(nth=nth(whole, v['path'], v['text']))
            notes.setdefault(v['node'], []).append(dict(place, id=e, field=v['field'], text=clean(v['text']) if hide else v['text'], note=clean(v['note'])))
        for n in view['spans']:
            k = 'N' + str(n['number'])
            step, size = self.where.get(k), self.fact['inputs'].get(k, {})
            n.update(step=step, quotes=notes.get(k, []), signs=[clean(self.sign_text(s)) for s in self.signs.values() if k in s['nodes']],
                     clock=clock(n['time']), when=local(n['time']),
                     label=clean(self.steps[step - 1]['did']) if step and (n['kind'] in ('model', 'agent') or k not in notes) else notes[k][0]['note'] if k in notes else '',
                     size=f"该调用实际输入约 {size['read']:,} 个 token，导出仅保留约 {size['kept']:,} 个" if size.get('read') and size.get('state') != 'full' else '')
        self.shown = list(strings(view))
        return TWICE.sub(r'\1', json.dumps(view, ensure_ascii=False, separators=(',', ':'))).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def build(core, view, earlier, fact, idx, later=None, made=''):
    page = Page(core, view, earlier, fact, idx, later, made)
    parts = dict(TRACE=x(core['trace_id']), TITLE=x(page.headline()) + ' · 根因分析报告', HEAD=page.head(), DATA=page.data_part(), CAUSE=page.cause_part(), CHAIN=page.chain_part(),
                 PROCESS=page.process(), LOG=page.records(), KINDS=''.join(f'<option value="{x(k)}">{KIND[k]}　{n}</option>' for k, n in idx['counts'].items()))
    # Only what comes from the record is searched. The page's own code contains words such as "mark" and "line".
    shown = {k: [unescape(t) for t in re.split(r'<[^>]*>', v) + re.findall(r' title="([^"]*)"', v)] for k, v in parts.items() if k not in ('LOG', 'KINDS')}
    shown['LOG'] = page.shown
    names = dict(TITLE='标题', HEAD='页首结论', DATA='数据概览', CAUSE='根因分析', CHAIN='链路', PROCESS='分析过程', LOG='原始记录')
    glued = []
    for w in core['symptom'].get('hide') or []:
        rule = whole(w)
        left = [k for k, v in shown.items() if any(rule.search(t) for t in v)]
        require(not left, '需遮盖的词“' + w + '”仍出现在：' + '、'.join(names.get(k, k) for k in left) + '。它可能与其他字符相连，请把完整字符串写入 hide')
        # The letter of an escaped line break (the n of \\n) is not part of the word that follows it.
        longer = sorted({m for v in shown.values() for t in v for m in re.findall(r'[A-Za-z0-9]*' + re.escape(w) + r'[A-Za-z0-9]*', re.sub(r'\\[nrt]', ' ', t), re.I)})
        if longer:
            glued.append('“' + w + '”仍作为更长词语的一部分保留：' + '、'.join(longer[:8]) + ('等' if len(longer) > 8 else '') + '。如需遮盖，请把完整词语写入 hide')
    require(not any(SECRET.search(t) for v in shown.values() for t in v), '报告中疑似包含密钥或密码，请检查摘录和说明')
    return re.sub(r'@@([A-Z]+)@@', lambda m: parts[m[1]], (BASE / 'assets/template.html').read_text(encoding='utf8')), glued


def deliver(run, core, path):
    """Write the page. Only an older report of the same trace may be replaced. Returns what the reader of the log should know."""
    require(path.suffix.lower() == '.html', '报告要写成 .html 文件')
    with hiding(read(run / FOLDER / 'names.json'), core['symptom'].get('hide') or []):
        require(not path.exists() or f'<meta name="trace-rca" content="{x(core["trace_id"])}">' in path.read_text(encoding='utf8')[:2000],
                '该路径已存在其他文件，请换一个 .html 路径。只有同一条记录的旧报告可以覆盖')
        html, glued = build(core, read(run / 'display.json'), read(run / 'earlier.json'), read(run / 'facts.json'), read(run / FOLDER / 'index.json'),
                            read(run / 'later.json'), datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    require(re.findall(r'<section class="part" id="(\w+)"', html) == ['data', 'cause', 'chain', 'process'], '四部分不完整或顺序不对')
    require(html.count('<section class="card root"') == sum(bool(q.get('root')) for q in core.get('problems') or []), '根因卡的数量和结论对不上')
    ids = re.findall(r'\bid="([^"]+)"', html)
    twice = sorted({i for i in ids if ids.count(i) > 1})
    require(not twice, '报告中存在重复的锚点：' + '、'.join(twice[:5]))      # the page's script finds its parts by them
    ids = set(ids)
    lost = [t for t in re.findall(r'href="#([^"]+)"', html) if t not in ids and not t.startswith('node-')]
    require(not lost, '报告中存在无效链接：' + '、'.join(lost[:5]))
    path.write_text(html, encoding='utf8')
    return glued
