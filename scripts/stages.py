"""Check each stage's small file against the record and put the stages together.

Only facts are checked here: that a quote is in the record, that a named step exists, that the way back goes
backwards, that what is said to be in a step's input can have been there. Whether the reasoning is right,
whether a sentence is well put and whether a label fits are not things a program can tell, so nothing here tries to.
What the program is certain of it refuses; what it only infers it points out, and the report shows both sides."""
import json
import re
from pathlib import Path
from scan import read
from prepare import FOLDER
from facts import flat, squeeze, filled, tidy, WORKERS, ABNORMAL, status, spoken
from reader import table, FIELDS, cut, occurrences
import quotes
import wording

BASE = Path(__file__).resolve().parents[1]
RESULT = ('已达成', '部分达成', '未达成', '中途中断', '无法判断')
NEED = ('已满足', '部分满足', '未满足', '无法核实')
OUTCOME = ('结论不变', '结论会变', '已排除')
ROLES = ('错误起点', '本可拦截', '错误传导', '正常')
TIERS = ('根因已定位', '仅定位到步骤', '仅定位到区间', '未能定位')
BETWEEN = '流程缺少校验'
VERDICT = ('成立', '起点应更早', '理由不成立', '证据不足')
MANY = 3      # problems traced in one record
LOCI = ('指令', '工具', '上下文', '数据来源', '流程', '模型', '外部环境', '无法判定')
HAD = ('在', '不在', '无法确认')
TOLD = ('有', '没有', '含糊或冲突', '无法确认')
MISLED = ('有', '没有', '无法确认')
INCOMPLETE = ('missing', 'withheld', 'partial', 'omitted', 'rebuilt')
FILES = {
    'symptom': 'evidence goal goal_refs unclear result needs problems signs steps hide',
    'locate': 'evidence path candidate range reason',
    'second': 'evidence finds',
    'decision': 'evidence step range why refs rejected',
    'cause': 'evidence headline had told misled why guess locus fix guard chain open missing type type_note',
    'review': 'evidence verdicts missed',
}
ROWS = {
    'evidence/*': 'node path excerpt note', 'unclear/*': 'term ask reading outcome because', 'needs/*': 'text state refs',
    'problems/*': 'symptom refs', 'steps/*': 'nodes did got', 'path/*': 'node role why refs', 'signs/*': 'id what related why',
    'finds/*': 'problem candidate range reason refs', 'rejected/*': 'node why refs', 'had': 'answer refs words',
    'told': 'answer refs', 'misled': 'answer what refs', 'fix': 'where change', 'guard': 'node change',
    'chain/*': 'node should did', 'verdicts/*': 'problem what verdict earlier why refs', 'missed/*': 'what refs',
}


MODULES = ('记忆', '反思', '规划', '行动', '系统', '上下文', '其他')   # the groups of the type list, in the order of the page


def types():
    """The type list as the reference page gives it: name, identifier, module, how to recognise it.
    A type stands in the table under the heading of its module; tables under any other heading are not types."""
    out, module = {}, ''
    for line in (BASE / 'references/02-types.md').read_text(encoding='utf8').splitlines():
        if line.startswith('#'):
            first = (line.lstrip('#').split() or [''])[0]
            module = first if line.startswith('### ') and first in MODULES else ''
        elif module and line.startswith('| `'):
            cells = [c.strip() for c in line.strip('|').split('|')]
            out[cells[1]] = dict(id=cells[0].strip('`'), name=cells[1], how=cells[2], module=module)
    return out


class Record:
    """A prepared run: redacted records by short key, the model calls in order, and what the program found."""

    def __init__(self, run):
        self.run = Path(run)
        self.nodes, self.fact = table(self.run)
        self.raw = read(self.run / FOLDER / 'raw.json')
        idx = read(self.run / FOLDER / 'index.json')
        keys = self.fact['keys']
        self.now = {k: n for k, n in self.nodes.items() if k.startswith('N')}
        self.base = {keys[n['id']]: n for n in self.raw['nodes']}
        self.turns = self.fact['turns']
        self.turn = {k: i for i, t in enumerate(self.turns) for k in t}
        shown = ' '.join(flat(n.get(f)) for n in self.now.values() for f in ('input', 'output')
                         if n['kind'] not in ('model', 'agent') or f == 'output')
        self.codes = wording.codes_of(idx['nodes'], keys, shown) | {k.casefold() for k in self.nodes if not k.startswith('N')}
        self.has_user = any(a.strip() for a in self.fact['asks'])
        # Calls without a token count: across them a shortened context could not be seen.
        self.blind = [h for h in self.fact['models'] if not self.fact['inputs'].get(h, {}).get('read')]

    def head(self, t):
        return self.turns[t][0]

    def input_state(self, t):
        """How much of what this step read was recorded. A tool or a retrieval that stands as a step of its own
        read its arguments and nothing else: they are there, hidden, or not recorded."""
        head = self.head(t)
        if head in self.fact['inputs']:
            return self.fact['inputs'][head]['state']
        if 'input' in self.base.get(head, {}).get('withheld', {}):
            return 'withheld'
        return 'none' if filled(self.now[head].get('input')) else 'missing'

    def reads(self, t, word):
        """Is this word inside what step t is recorded to have read?"""
        return squeeze(word).casefold() in squeeze(flat(self.now[self.head(t)].get('input'))).casefold()

    def before(self, key, field, t):
        """Did this field of this record exist before step t made its choice?"""
        if key.startswith('P'):
            return True
        if key.startswith('L'):
            return False
        if key in self.turn:
            return self.turn[key] < t
        # A task record or a message of the user is no step. What went into it was there from its place in the
        # record on. What came out of a task, its final answer, was there only for the rounds after it.
        head = self.head(t)
        place = lambda k: int(k[1:])
        earlier_round = self.base[key].get('source_trace_id') != self.base[head].get('source_trace_id')
        return place(key) < place(head) and (field == 'input' or self.now[key]['kind'] == 'user' or earlier_round)

    # What a step had read when the export kept only part of its input ---------------------
    # A conversation only grows: what came into it stays in front of every later call, until the context is
    # shortened. So a passage that entered earlier and was not cut away since was still being read, whether
    # or not the export kept that part of the input. Token counts show where a context was shortened.
    def whole(self, t):
        """Nothing in the record says that part of this step's input was left out."""
        return self.input_state(t) not in INCOMPLETE

    def sure(self, t):
        """The record itself shows the input is all there: its token count fits what was kept, or the step is a tool
        whose arguments are all it read. Without a count nobody can tell, so nothing is refused or vouched for on it."""
        return self.input_state(t) in ('full', 'none')

    def talk(self, k):
        """The conversation a record belongs to. Tasks, user messages and earlier rounds are the main one."""
        head = self.head(self.turn[k]) if k in self.turn else None
        return self.fact.get('talk', {}).get(head, 'main:main')

    def spot(self, k):
        """The step at which a record's content was there: its own step, or the last step before it. -1 is before all."""
        if k in self.turn:
            return self.turn[k]
        if not k.startswith('N'):
            return -1
        return max((i for i, t in enumerate(self.turns) if int(t[0][1:]) < int(k[1:])), default=-1)

    def cut_after(self, a, t):
        """The first call after step a, up to step t, at which this conversation's context was shortened."""
        mine = self.talk(self.head(t))
        return next((c for c in self.fact.get('cuts', []) if c in self.turn and a < self.turn[c] <= t and self.talk(c) == mine), None)

    def counted(self, a, t):
        """Do all calls of this conversation after step a, up to step t, carry a token count? Without one a cut can go unseen."""
        mine = self.talk(self.head(t))
        return not any(a < self.turn[h] <= t and self.talk(h) == mine for h in self.blind)

    def reached(self, k, field):
        """Did what this field holds go on into the conversation? A return the next call got only in part, or not at all, did not."""
        return not (field in ('output', 'error') and self.fact['delivery'].get(k, {}).get('state') in ('absent', 'partial', 'different', 'id_only'))

    def kept(self, k, field, t):
        """Was what entered the conversation at this record still in front of step t, whose input the export did not keep whole?
        'carried', 'cut', 'later' (it came after the step), or 'unknown'. With it the record that decides."""
        if not self.before(k, field, t):
            return 'later', k
        if self.talk(k) != self.talk(self.head(t)) or not self.reached(k, field):
            return 'unknown', k
        a = self.spot(k)
        cut = self.cut_after(a, t)
        return ('cut', cut) if cut else ('carried', k) if self.counted(a, t) else ('unknown', k)

    def view(self, t, text, found=None):
        """What the record lets say about a passage and step t.
        seen: it stands in the input recorded for the step.     absent: that input is whole and does not hold it.
        unsure: the recorded input does not hold it, and without a token count nobody can tell whether that input is whole.
        carried, cut, unknown: the input is not whole; see kept(). never: nothing recorded before the step holds it.
        `found` is where the passage stands, when the caller has looked that up already."""
        if self.reads(t, text):
            return dict(state='seen', earlier=True)
        found = found or occurrences(self.nodes, self.fact, text)
        places = [(k, f) for k, f in found['places'] if self.before(k, f, t)]
        heads = [h for h in found['inputs'] if self.turn[h] < t and self.fact['inputs'].get(h, {}).get('state') != 'rebuilt']
        late = next((k for k, f in found['places'] if not self.before(k, f, t)), None)
        earlier = bool(places or heads)
        if self.whole(t):
            return dict(state='absent' if self.sure(t) else 'unsure', earlier=earlier, late=late)
        if not earlier:
            # What a model reads comes out of the conversation. The arguments of a call are new text, so for a tool
            # that stands as a step of its own "nowhere before" says nothing about what it was given.
            return dict(state='never' if self.now[self.head(t)]['kind'] in ('model', 'agent') else 'unknown', earlier=False, late=late)
        # It may have stood in several places. One that carried it to this step is enough; failing that, one that was cut.
        ways = [(self.kept(k, f, t), k) for k, f in places] + [(self.kept_from_call(h, t), h) for h in heads]
        for want in ('carried', 'cut', 'unknown'):
            hit = [((state, at), k) for (state, at), k in ways if state == want]
            if hit:
                (state, at), k = max(hit, key=lambda x: self.spot(x[1]))
                return dict(state=state, earlier=True, at=k, cut=at if state == 'cut' else None)

    def kept_from_call(self, h, t):
        """The same for a passage an earlier model call is recorded to have read."""
        if self.talk(h) != self.talk(self.head(t)):
            return 'unknown', h
        cut = self.cut_after(self.turn[h], t)
        return ('cut', cut) if cut else ('carried', h) if self.counted(self.turn[h], t) else ('unknown', h)

    def answer(self):
        ends = self.fact['endings']
        key = ends[-1]['answer'] if ends else None
        return flat(self.now[key].get('output')).strip() if key else ''

    def failure(self, t):
        """What the program itself saw go wrong at step t. 'status': one of its records is marked failed, timed out
        or aborted. 'text': the status is fine and only the words of a return look like an error, which a help page
        quoting an error message does as well. None: neither."""
        keys = self.turns[t]
        if any(status(self.base.get(k, {})) in ABNORMAL for k in keys):
            return 'status'
        if any(s['kind'] == 'report' and set(keys) & set(s['nodes']) for s in self.fact['signs']):
            return 'text'
        return None


class Check:
    """One stage file. Every problem is collected with the path of the field to fix."""

    def __init__(self, rec, data, stage, known=None, prefix=''):
        self.rec, self.stage, self.prefix = rec, stage, prefix
        self.d = data if isinstance(data, dict) else {}
        self.errors, self.warnings = [], []
        self.proof = dict(known or {})
        if not isinstance(data, dict):
            self.no('', '需要 JSON 对象')
        self.strangers()
        self.evidence()

    # Collecting problems ---------------------------------------------------
    def no(self, path, reason):
        self.errors.append(dict(path=path or '/', reason=reason))

    def warn(self, path, reason):
        self.warnings.append(dict(path=path or '/', reason=reason))

    def strangers(self):
        """A misspelt field would otherwise be ignored in silence."""
        top = set(FILES[self.stage].split())
        for k in self.d:
            if k not in top:
                self.no('/' + str(k), '没有这个字段，可用：' + '、'.join(sorted(top)))
        for shape, names in ROWS.items():
            key, many = shape.split('/')[0], shape.endswith('/*')
            value = self.d.get(key)
            rows = value.values() if many and isinstance(value, dict) else value if many and isinstance(value, list) else [value]
            for i, row in enumerate(rows):
                for k in (row if isinstance(row, dict) else {}):
                    if k not in names.split():
                        self.no(f'/{key}/{i if many else ""}'.rstrip('/') + '/' + str(k), '没有这个字段，可用：' + '、'.join(names.split()))

    # Small readers ---------------------------------------------------------
    def say(self, row, key, limit, path, optional=False):
        """A sentence a reader will see: there, one line, short enough, and without internal labels."""
        v = row.get(key) if isinstance(row, dict) else None
        if optional and v in (None, ''):
            return ''
        why = wording.fault(v, limit, self.rec.codes)
        if why:
            self.no(path + '/' + key, why)
            return ''
        return v.strip()

    def one(self, row, key, options, path):
        v = row.get(key) if isinstance(row, dict) else None
        if isinstance(v, str) and v in options:
            return v
        self.no(path + '/' + key, '可选值：' + '、'.join(options))

    def obj(self, key):
        v = self.d.get(key)
        if isinstance(v, dict):
            return v
        self.no('/' + key, '需要对象')
        return {}

    def rows(self, key, low=0, high=None):
        v = self.d.get(key)
        v = [] if v is None else v
        if not isinstance(v, list):
            self.no('/' + key, '需要数组')
            return []
        if len(v) < low:
            self.no('/' + key, f'至少 {low} 项')
        if high and len(v) > high:
            self.no('/' + key, f'最多 {high} 项')
        out = []
        for i, x in enumerate(v):
            if isinstance(x, dict):
                out.append((x, f'/{key}/{i}'))
            else:
                self.no(f'/{key}/{i}', '需要对象')
        return out

    def step(self, value, path):
        """A step of this run, given by one of its records. The answer is the number of the model call."""
        if isinstance(value, str) and value in self.rec.turn:
            return self.rec.turn[value]
        if isinstance(value, str) and value.startswith(('P', 'L')):
            self.no(path, '前序对话和用户的下一条消息仅作背景，不能作为出错步骤')
        elif isinstance(value, str) and value in self.rec.now:
            self.no(path, value + ' 是任务或用户输入，须指向执行过程中的步骤')
        else:
            self.no(path, '节点不存在，请填写形如 "N7" 的单个节点')

    def span(self, value, path):
        """A stretch of steps, as two records: where it starts and where it ends."""
        if value in (None, [], ''):
            return None
        if not isinstance(value, list) or len(value) != 2:
            self.no(path, '请填写两个节点：["N10","N14"]')
            return None
        a, b = self.step(value[0], path), self.step(value[1], path)
        if a is None or b is None:
            return None
        if a > b:
            self.no(path, '先写较早的步骤，再写较晚的步骤')
            return None
        return [a, b]

    # Evidence --------------------------------------------------------------
    def evidence(self):
        """Every quote has to stand in the record as the read command shows it."""
        items = self.d.get('evidence')
        items = {} if items is None else items
        if not isinstance(items, dict):
            self.no('/evidence', '需要按编号索引的对象')
            return
        for name, e in items.items():
            path = '/evidence/' + str(name)
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,39}', str(name)):
                self.no(path, '证据编号用字母开头的短名，只含字母、数字和下划线')
                continue
            if not self.prefix and re.match(r'[sr]_', str(name)):
                # The second look and the review store their quotes under these prefixes; a name of the analyst's own would be overwritten.
                self.no(path, '证据编号不要以 s_ 或 r_ 开头，这两个前缀保留给第二次定位和复核登记的证据')
                continue
            if not isinstance(e, dict):
                self.no(path, '需要对象')
                continue
            key = e.get('node') if isinstance(e.get('node'), str) else ''
            node = self.rec.nodes.get(key)
            if node is None:
                self.no(path + '/node', '没有这个节点')
                continue
            where = e.get('path') if isinstance(e.get('path'), str) else ''
            field = (re.match(r'/([^/]+)', where) or [None, None])[1]
            if field not in FIELDS:
                self.no(path + '/path', '写成 /output 或 /input 这样的字段路径，只能取：' + '、'.join(FIELDS))
                continue
            note = e.get('note', '')
            if note and wording.fault(note, 30, self.rec.codes):
                self.no(path + '/note', wording.fault(note, 30, self.rec.codes))
            hidden = field in self.rec.base.get(key, {}).get('withheld', {})
            try:
                value = quotes.value_at(node, where)
            except ValueError as err:
                self.no(path + '/path', str(err) + '。这个节点有：' + '、'.join('/' + f for f in FIELDS if node.get(f) not in (None, '', [], {})))
                continue
            quote = e.get('excerpt')
            if hidden:
                if quote not in (None, ''):
                    self.no(path + '/excerpt', '这段内容已屏蔽，摘录留空，只写 note')
                    continue
                text, who = '（原文已屏蔽）', quotes.speaker(node, where)
            else:
                if value is None:
                    self.no(path + '/path', '该字段没有记录')
                    continue
                if not isinstance(quote, str) or not quote.strip() or len(quote) > 400:
                    self.no(path + '/excerpt', '逐字摘录，最多 400 字')
                    continue
                got = quotes.located(value, quote.strip())
                if got is None:
                    self.no(path + '/excerpt', '原文里找不到这段话，按 read 显示的文字逐字摘录')
                    continue
                text, before = got
                who = quotes.speaker(node, where, text)
                short = len(quote.strip()) < 6 and squeeze(quote) != squeeze(flat(value)) and not quotes.whole_line(flat(value), quote.strip())
                if short and not (who == 'user' and len(quote.strip()) > 1):
                    self.no(path + '/excerpt', '摘录太短，至少 6 个字；短句要整句摘，短字段要整个摘')
                    continue
                # A "not" on the line above, in a heading or another message, does not turn this sentence round.
                before = before.rsplit('\n', 1)[-1]
                if quotes.NEGATION.search(before):
                    self.no(path + '/excerpt', '前面还有“' + quotes.NEGATION.search(before)[0].strip() + '”没摘进来，意思会反过来')
                    continue
            if who == 'mixed':
                self.no(path + '/path', '这句话在多条消息中出现，请把路径写到具体的那一条，例如 /input/3/content')
                continue
            name = self.prefix + name
            if name in self.proof and (self.proof[name]['node'], self.proof[name]['text']) != (key, text):
                self.no(path, '该编号已在前面的阶段使用，请换一个名称')
                continue
            self.proof[name] = dict(id=name, node=key, path=where, field=field, text=text, who=who,
                                    note=note.strip() if isinstance(note, str) else '', hidden=hidden,
                                    past=key.startswith('P'), later=key.startswith('L'))

    def refs(self, row, key, path, low=1):
        """Evidence the sentence rests on, by the names given in this file or in an earlier stage."""
        v = row.get(key) if isinstance(row, dict) else None
        v = [] if v is None else v
        if not isinstance(v, list) or not all(isinstance(e, str) for e in v):
            self.no(path + '/' + key, '需要证据编号数组')
            return []
        good = []
        for e in v:
            name = e if e in self.proof else self.prefix + e
            if name in self.proof:
                good.append(name)
            else:
                self.no(path + '/' + key, '没有这条证据 ' + e[:40])
        if len(v) < low:
            self.no(path + '/' + key, f'至少引用 {low} 条证据')
        return good

    def own(self, names, t):
        """Is one of these quotes from that step itself: what it said, the call it sent, or what came back?
        What a model call was given to read is not something the step did."""
        head = self.rec.head(t)
        given = lambda p: p['node'] == head and p['field'] == 'input' and self.rec.now[head]['kind'] in ('model', 'agent')
        return any(self.rec.turn.get(self.proof[e]['node']) == t and not given(self.proof[e]) for e in names)

    def in_view(self, names, t):
        """Had step t read one of these passages? True: it stands in the input recorded for the step. 'carried': the
        export kept only part of that input; the passage entered the conversation earlier and nothing was cut since.
        Otherwise None, with the reason and its kind: 'absent', 'later', 'own' and 'hidden' are certain, 'cut' and
        'unknown' are what the program infers from the order of the conversation and the token counts."""
        rec, head, why, kind = self.rec, self.rec.head(t), '', ''
        for e in names:
            p = self.proof[e]
            if p['hidden']:
                why, kind = why or '该内容已屏蔽，程序无法核对其是否可见', kind or 'hidden'
                continue
            # A few characters can stand anywhere by chance, so a short quote has to be taken from that input itself.
            if p['node'] == head and p['field'] == 'input' or len(squeeze(p['text'])) >= 6 and rec.reads(t, p['text']):
                return True, '', ''
            if rec.turn.get(p['node']) == t and rec.now[head]['kind'] in ('model', 'agent'):
                # What the step itself wrote, sent or got back came after the model had made its choice. An analyst who
                # quotes it here has usually found that the return is what is wrong, and needs to be told where that goes.
                why, kind = why or ('所引原文来自该步骤自己的输出或它发起的调用（' + p['node'] + '），在模型做出决定之后才出现，不属于该步的模型输入。'
                                    '三项核查问的是模型发出调用之前读到了什么：返回本身有误时，照调用之前的输入回答，在 why 中写明返回错在哪里，归属填“工具”或“数据来源”'), kind or 'own'
                continue
            if rec.sure(t):
                why, kind = why or '所引原文不在 ' + head + ' 的输入记录中，该步当时未读到', kind or 'absent'
                continue
            state, at = rec.kept(p['node'], p['field'], t)
            if state == 'carried':
                return 'carried', '', ''
            # An input recorded without a token count may be whole or not. What it does not hold is said, and not refused.
            unknown = (head + ' 的输入记录中没有这段原文；该步缺少 token 用量数据，无法判断其输入记录是否完整' if rec.whole(t)
                       else head + ' 的输入记录不完整，无法确认 ' + p['node'] + ' 中的这段原文是否传入该步')
            why = why or {'later': '所引原文位于 ' + p['node'] + '，晚于该步骤，当时不可见',
                          'cut': '所引原文出现于 ' + p['node'] + '，此后上下文在 ' + str(at) + ' 缩短，到该步时未必仍可见',
                          'unknown': unknown}[state]
            kind = kind or state
        return None, why, kind

    def done(self, clean):
        return (None if self.errors else clean), self.proof, self.errors, self.warnings


# Stage one: what the user wanted, what came of it, and what went wrong ---------------
def check_steps(c, rows, whole):
    """The chain: model calls in order, each at most once. A short record is written out in full; in a long one
    the analyst writes the steps that matter and the program fills in the rest."""
    rec, out, covered, last = c.rec, [], {}, -1
    most = 20 if rec.fact['big'] else 5
    for i, (s, p) in enumerate(rows):
        names = s.get('nodes')
        if not isinstance(names, list) or not names:
            c.no(p + '/nodes', '请列出该步骤包含的节点')
            continue
        mine = []
        for n in names:
            if not isinstance(n, str) or n not in rec.turn:
                c.no(p + '/nodes', '节点不存在，或不是执行过程中的步骤：' + str(n)[:20])
            elif rec.turn[n] not in mine:
                mine.append(rec.turn[n])
        for t in mine:
            if t in covered:
                c.no(p + '/nodes', rec.head(t) + ' 已写入前面的步骤')
            covered[t] = i
        if len(mine) > most:
            c.no(p + '/nodes', f'每个步骤最多合并 {most} 次模型调用，请拆分')
        if mine and min(mine) < last:
            c.no(p + '/nodes', '步骤须按发生顺序排列')
        last = max(mine, default=last)
        out.append(dict(turns=sorted(mine), nodes=[n for t in sorted(mine) for n in rec.turns[t]],
                        did=c.say(s, 'did', 60, p), got=c.say(s, 'got', 100, p)))
    left = [rec.head(t) for t in range(len(rec.turns)) if t not in covered]
    if whole and left:
        c.no('/steps', f'还有 {len(left)} 次模型调用未写入：' + '、'.join(left[:12]))
    return out


def check_symptom(rec, data):
    c = Check(rec, data, 'symptom')
    d = c.d
    goal = c.say(d, 'goal', 80, '')
    based = c.refs(d, 'goal_refs', '', 1 if rec.has_user else 0)
    if based and rec.has_user and not any(c.proof[e]['who'] == 'user' for e in based):
        c.no('/goal_refs', '至少引用一条用户原话')
    asked = {q['term']: q for q in rec.fact['context']['questions']}
    unclear = []
    for u, p in c.rows('unclear'):
        term = u.get('term')
        unclear.append(dict(term=term if isinstance(term, str) else '', reading=c.say(u, 'reading', 90, p),
                            outcome=c.one(u, 'outcome', OUTCOME, p), because=c.say(u, 'because', 80, p, optional=True)))
    for term, q in asked.items():
        if term not in {u['term'] for u in unclear}:
            c.no('/unclear', '须回答：' + q['ask'])
    result = c.one(d, 'result', RESULT, '')
    needs = []
    for n, p in c.rows('needs', 1, 8):
        state = c.one(n, 'state', NEED, p)
        needs.append(dict(text=c.say(n, 'text', 90, p), state=state, refs=c.refs(n, 'refs', p, 0 if state == '无法核实' else 1)))
    states = [n['state'] for n in needs]
    if result == '已达成' and any(s in ('未满足', '部分满足') for s in states):
        c.no('/result', '有需求未满足或仅部分满足，result 不能写“已达成”')
    if result == '已达成' and states and all(s == '无法核实' for s in states):
        c.no('/result', '所有需求均无法核实，不能写“已达成”，应写“无法判断”')
    if result == '未达成' and needs and '未满足' not in states:
        c.no('/result', '没有任何需求为“未满足”，与“未达成”不符。仅部分满足应写“部分达成”')
    if result == '部分达成' and needs and all(s == '已满足' for s in states):
        c.no('/result', '所有需求均已满足，应写“已达成”')
    # What went wrong, one entry for each thing the user got that is not right. Each is traced on its own.
    problems = [dict(symptom=c.say(row, 'symptom', 100, p), refs=c.refs(row, 'refs', p)) for row, p in c.rows('problems', 0, MANY)]
    if result in RESULT[1:3] and not problems:
        c.no('/problems', '目标未完全达成时，至少写出一处问题：具体是哪句话、哪个值或哪件事不对')
    if result == '已达成' and not problems and rec.answer() and any(n['kind'] in WORKERS for n in rec.now.values()):
        if not any(c.proof[e]['who'] == 'tool' or c.proof[e]['later'] for n in needs for e in n['refs']):
            c.warn('/needs', '目前只有助手自己的陈述作为依据。如有工具返回能证明目标已达成，请补充一条')
    # Nobody looks again once a record is called fine. What the user said next is the one view from outside.
    after = rec.fact.get('following')
    if result == '已达成' and not problems and after and not any(v['later'] for v in c.proof.values()):
        c.warn('/result', f"记录带有用户的下一条消息（{after['key']}N1）。判定“已达成”之前请核对其中有无不满或返工要求，并把相关原话登记为证据")
    # What the program saw is answered once, here. Without a problem to trace nobody else would look at it.
    want, signs = {s['id']: s for s in rec.fact['signs']}, []
    given = c.rows('signs')
    if want and [s.get('id') for s, _ in given] != list(want):
        c.no('/signs', '程序列出的异常信号须逐条回答，编号和顺序不能改：' + '、'.join(want))
    elif want:
        for s, p in given:
            related = s.get('related')
            if not isinstance(related, bool):
                c.no(p + '/related', '填 true 或 false：该信号是否与用户得到的结果有关')
            elif related and not problems:
                c.no(p + '/related', '该信号与用户得到的结果有关，应将其写成一处问题继续定位，不能就此结束')
            signs.append(dict(id=s['id'], related=related is True, why=c.say(s, 'why', 80, p)))
    steps = []
    if d.get('steps') or problems and not rec.fact['big']:
        steps = check_steps(c, c.rows('steps'), whole=not rec.fact['big'])
    hide = d.get('hide')
    hide = [] if hide is None else hide
    if not isinstance(hide, list) or any(not isinstance(w, str) or not 2 <= len(w.strip()) <= 60 for w in hide):
        c.no('/hide', '填写需要遮盖的词，每个 2 至 60 字')
        hide = []
    return c.done(dict(goal=goal, goal_refs=based, unclear=unclear, result=result, needs=needs, problems=problems,
                       signs=signs, steps=steps, hide=hide, path='search' if problems else 'clean'))


def symptom_steps(rec, problem, proof):
    """The steps at which a problem shows: where its quotes stand, and the call that wrote the final answer."""
    out = {rec.turn[proof[e]['node']] for e in problem.get('refs', []) if e in proof and proof[e]['node'] in rec.turn}
    last = rec.fact['endings'][-1]['last'] if rec.fact['endings'] else None
    return out | ({rec.turn[last]} if last in rec.turn else set())


# Stage two: from one problem backwards to the step where it began --------------------
def check_locate(rec, data, known, starts=None, steps=()):
    """`steps` are the steps of the chain as stage one wrote them: several model calls may have been put into one."""
    c = Check(rec, data, 'locate', known)
    d = c.d
    path, last, origins, at = [], None, [], {}
    for row, p in c.rows('path', 1, 30):
        t = c.step(row.get('node'), p + '/node')
        role = c.one(row, 'role', ROLES, p)
        why = c.say(row, 'why', 90, p)
        cited = c.refs(row, 'refs', p)
        if t is None:
            continue
        if last is not None and t >= last:
            c.no(p + '/node', '从问题暴露的步骤开始回溯，每一行都要比上一行更早')
        last = t
        if cited and not c.own(cited, t):
            c.no(p + '/refs', '至少一条证据须来自该步骤本身')
        if role == ROLES[0]:
            origins.append(t)
        at[t] = p
        path.append(dict(turn=t, node=rec.head(t), role=role, why=why, refs=cited))
    named = None if d.get('candidate') in (None, '') else c.step(d.get('candidate'), '/candidate')
    first = min(origins) if origins else None
    if origins and named != first:
        c.no('/candidate', '候选步骤应为最早的“错误起点”：' + rec.head(first))
    if not origins and named is not None:
        c.no('/candidate', '没有任何一行的角色是“错误起点”，候选步骤应留空；或修改对应行的角色')
    if first is not None and first > 0 and not any(r['turn'] < first for r in path):
        c.no('/path', '请再往前回溯至少一步并写明排除理由，否则无法说明为什么止步于此')
    for r in path:
        if first is not None and r['turn'] < first and r['role'] in ROLES[1:3]:
            c.no(at[r['turn']] + '/role', '该步骤早于最早的“错误起点”，当时错误尚未出现，既无法拦截也不会传导，角色只能是“正常”。如果它才是真正的起点，请把它改为“错误起点”')
    if starts and path and path[0]['turn'] not in starts:
        c.warn('/path/0/node', '回溯通常从问题暴露的步骤开始（' + '、'.join(rec.head(s) for s in sorted(starts)) + '）。如从其他步骤开始，请在 reason 中说明原因')
    # The report numbers the steps as stage one wrote them. Two rows of the way back inside one merged step would read as the same step twice.
    merged = {}
    for r in path:
        group = next((i for i, s in enumerate(steps) if r['turn'] in s['turns'] and len(s['turns']) > 1), None)
        if group is not None:
            merged.setdefault(group, []).append(r['node'])
    for nodes in merged.values():
        if len(nodes) > 1:
            c.warn('/path', '、'.join(reversed(nodes)) + ' 在 symptom 的 steps 中被合并为同一个步骤，报告的逆向回溯会把这几行显示成同一个步骤编号。'
                   '请把它们拆成各自一行后重新提交 symptom；problems 不变时，已提交的定位和原因仍然保留')
    reach = c.span(d.get('range'), '/range') if first is None else None
    return c.done(dict(path=path, turn=first, range=reach, reason=c.say(d, 'reason', 140, '')))


# A second look at a long record, by someone who does not see where the first one landed ----
def check_second(rec, data, count):
    c = Check(rec, data, 'second', prefix='s_')
    finds = [None] * count
    for row, p in c.rows('finds', count, count):
        k = row.get('problem')
        if type(k) is not int or not 1 <= k <= count or finds[k - 1] is not None:
            c.no(p + '/problem', f'填写 1 至 {count} 的问题序号，每处问题一行')
            continue
        t = None if row.get('candidate') in (None, '') else c.step(row.get('candidate'), p + '/candidate')
        reach = c.span(row.get('range'), p + '/range') if t is None else None
        cited = c.refs(row, 'refs', p, 1 if t is not None else 0)
        if t is not None and cited and not c.own(cited, t):
            c.no(p + '/refs', '至少一条证据须来自候选步骤：其输出、发出的调用或收到的返回')
        finds[k - 1] = dict(turn=t, range=reach, reason=c.say(row, 'reason', 140, p), refs=cited)
    return c.done(dict(finds=finds))


def compare(first, second):
    """Do the two looks name the same step for a problem? If not, the two are laid side by side."""
    ta, tb = first['turn'], second['turn']
    if ta is not None and ta == tb:
        return dict(a=ta, b=tb, agree=True, turn=ta, range=None, how='两次定位一致')
    if ta is None and tb is None:
        return dict(a=ta, b=tb, agree=True, turn=None, range=first['range'] or second['range'], how='两次均未定位')
    return dict(a=ta, b=tb, agree=False, turn=None, range=None, how='裁决')


def side_by_side(rec, first, second, limit=700):
    """The two candidate steps as text, with what each read, what it did, and what came after."""
    lines = []
    for name, found in (('逆向回溯', first), ('分段定位', second)):
        t = found['turn']
        lines.append(f'══ {name}的候选：' + ('没有给出' if t is None else rec.head(t)) + '。理由：' + found['reason'])
        if t is None:
            continue
        head = rec.now[rec.head(t)]
        size = rec.fact['inputs'].get(rec.head(t), {})
        lines.append('该步输入的末尾：' + cut(flat(head.get('input'))[-limit:], limit) + ('' if size.get('state') in ('full', 'unknown', None) else '（输入记录不完整）'))
        lines.append('模型输出：' + (cut(spoken(head).strip(), limit) or '（无文字输出）'))
        for k in rec.turns[t][1:]:
            n = rec.now[k]
            lines.append(f'调用 {k}：' + cut(flat(n.get('input')), limit // 2) + '\n   返回：' + cut(flat(n.get('output')) or flat(n.get('error')), limit))
        if t + 1 < len(rec.turns):
            after = rec.now[rec.head(t + 1)]
            lines.append('下一步（' + rec.head(t + 1) + '）：' + (cut(spoken(after).strip(), limit // 2) or '直接调用了 ' + '、'.join(rec.turns[t + 1][1:])))
        lines.append('')
    return '\n'.join(lines)


def check_decision(rec, data, cmp, known):
    c = Check(rec, data, 'decision', known)
    d = c.d
    options = {t for t in (cmp['a'], cmp['b']) if t is not None}
    t = None if d.get('step') in (None, '') else c.step(d.get('step'), '/step')
    if t is not None and t not in options:
        c.no('/step', '只能从两次定位给出的候选步骤中选择：' + '、'.join(rec.head(o) for o in sorted(options)) + '。均不成立则留空；'
             '如认为错误起点是另一个步骤，请重新提交该问题的 locate，程序会重新对照')
        t = None
    reach = c.span(d.get('range'), '/range') if t is None else None
    why = c.say(d, 'why', 160, '')
    cited = c.refs(d, 'refs', '', 1 if t is not None else 0)
    if t is not None and cited and not c.own(cited, t):
        c.no('/refs', '至少一条证据须来自所选步骤')
    rejected = []
    for row, p in c.rows('rejected'):
        r = c.step(row.get('node'), p + '/node')
        text = c.say(row, 'why', 110, p)
        seen = c.refs(row, 'refs', p)
        if r is not None and seen and not c.own(seen, r):
            c.no(p + '/refs', '至少一条证据须来自该步骤本身')
        if r is not None:
            rejected.append(dict(turn=r, node=rec.head(r), why=text, refs=seen))
    for o in sorted(options - ({t} if t is not None else set())):
        if o not in {r['turn'] for r in rejected}:
            c.no('/rejected', '未选择 ' + rec.head(o) + '，请补充一行说明排除理由')
    return c.done(dict(turn=t, range=reach, why=why, refs=cited, rejected=rejected, how='裁决'))


# Stage three: why that step went wrong ----------------------------------------------
def check_cause(rec, data, lock, known):
    """What is certain is refused: a passage said to be absent that stands in the recorded input, one said to have
    been read that came later. What the program only infers, from the order of the conversation and the token
    counts, is pointed out and shown to the reader, and the analyst's answer stands."""
    c = Check(rec, data, 'cause', known)
    d = c.d
    t = lock['turn']
    headline = c.say(d, 'headline', 60, '')
    locus = c.one(d, 'locus', LOCI, '')
    facts = dict(state=None if t is None else rec.input_state(t), kind=None if t is None else rec.now[rec.head(t)]['kind'],
                 counted=t is not None and bool(rec.fact['inputs'].get(rec.head(t), {}).get('read')), doubts=[])
    # A doubt is said twice: to the analyst as a warning, and to the reader of the report, there with a word in front
    # that says what kind it is. The program inferring otherwise is one thing; the program having nothing to check with is another.
    DIFFERS, UNCHECKED = '程序推断与分析结论不一致：', '程序未能核实：'
    doubt = lambda path, text, hint='', lead=DIFFERS: (c.warn(path, text + hint), facts['doubts'].append(lead + text))
    had = told = misled = late = None
    if t is not None:
        whole, sure = rec.whole(t), rec.sure(t)

        def seen(part, names, path):
            """Could the step read what is quoted? Certain when the input is known to be whole; otherwise inferred."""
            state, why, kind = c.in_view(names, t)
            facts[part + '_in_view'] = state
            if state:
                return
            if kind == 'own':
                c.no(path, why)
            elif kind in ('absent', 'later', 'hidden'):
                c.no(path, why + '。请改引该步可见的原文，或修改 answer')
            elif whole:
                doubt(path, why, '。程序无法据此断定该步未读到，你的回答照常记录，报告会注明', UNCHECKED)
            else:
                doubt(path, why, '。此为程序根据对话顺序和 token 用量所做的推断，你的回答照常记录，报告会注明' + ('二者不一致' if kind == 'cut' else '程序未能核实'),
                      DIFFERS if kind == 'cut' else UNCHECKED)

        h = c.obj('had')
        had = dict(answer=c.one(h, 'answer', HAD, '/had'), refs=c.refs(h, 'refs', '/had', 1 if h.get('answer') == '在' else 0))
        if had['answer'] == '在' and had['refs']:
            seen('had', had['refs'], '/had/refs')
        if had['answer'] == '不在':
            words = h.get('words')
            if not isinstance(words, list) or not 1 <= len(words) <= 5 or any(not isinstance(w, str) or not 2 <= len(w.strip()) <= 40 for w in words):
                c.no('/had/words', '填写 1 至 5 个可识别该信息的关键词，由程序检索其是否在该步上下文中')
            else:
                views = {w.strip(): rec.view(t, w.strip()) for w in words}
                had['words'] = list(views)
                state = lambda *names: [w for w, v in views.items() if v['state'] in names]
                if state('seen'):
                    c.no('/had/words', '该步输入中包含“' + '”“'.join(state('seen')) + '”，had 不能答“不在”')
                else:
                    facts['seen_earlier'] = any(v['earlier'] for v in views.values())
                    # 'recorded': the recorded input does not hold the words, and no token count says whether that input is whole.
                    facts['absent'] = ('counted' if sure else 'recorded' if whole else 'carried' if state('carried') else 'unknown' if state('unknown')
                                       else 'cut' if state('cut') else 'never')
                    if state('cut'):
                        facts['cut_at'] = views[state('cut')[0]]['cut']
                    if state('carried'):
                        w = state('carried')[0]
                        doubt('/had/words', '“' + w + '”曾出现于更早的 ' + views[w]['at'] + '，此后未检测到上下文缩短。导出只保留了该步的部分输入，按对话顺序推断，该信息可能仍在该步的模型输入中')
                    elif state('unknown'):
                        doubt('/had/answer', rec.head(t) + ' 的输入记录不完整，程序无法确认“' + '”“'.join(state('unknown')) + '”是否传入该步', lead='')
                    # Words that show up only afterwards were not lost on the way: they did not exist yet.
                    late = None if facts['seen_earlier'] else next((v['late'] for v in views.values() if v.get('late')), None)
        tl = c.obj('told')
        told = dict(answer=c.one(tl, 'answer', TOLD, '/told'), refs=c.refs(tl, 'refs', '/told', 1 if tl.get('answer') in ('有', '含糊或冲突') else 0))
        if told['answer'] in ('有', '含糊或冲突') and told['refs']:
            seen('told', told['refs'], '/told/refs')
        if told['answer'] == '没有' and not whole:
            c.warn('/told/answer', '该步输入记录不完整，“没有”仅表示现有记录中未见，报告会如实注明')
        m = c.obj('misled')
        misled = dict(answer=c.one(m, 'answer', MISLED, '/misled'), what=c.say(m, 'what', 100, '/misled', optional=m.get('answer') != '有'),
                      refs=c.refs(m, 'refs', '/misled', 1 if m.get('answer') == '有' else 0))
        if misled['answer'] == '有' and misled['refs']:
            seen('misled', misled['refs'], '/misled/refs')
        # What the three answers rule out. A place to fix cannot contradict them.
        if locus == '上下文' and had['answer'] != '不在':
            c.no('/locus', '归属选“上下文”时，had 须为“不在”：即该信息此前出现过，但到该步时已不在其上下文中')
        elif locus == '上下文' and not facts.get('seen_earlier'):
            # Said to the analyst and, when it is only an inference, to the reader of the report as well: no field names in it.
            text = ('判定问题出在上下文的前提是该信息此前出现过，但所列关键词在该步之前的记录中从未出现（包括更早的步骤、更早的模型输入和前序对话）'
                    + (f'。这些关键词最早出现于 {late}，晚于该步骤，当时该信息尚不存在，不属于丢失' if late else ''))
            c.no('/locus', text) if sure or late else doubt('/locus', text, '。' + ('该步缺少 token 用量数据，无法判断其输入记录是否完整' if whole else '记录不完整') + '，你的回答照常记录')
        elif locus == '上下文' and facts.get('absent') in ('carried', 'unknown'):
            doubt('/locus', '判定问题出在上下文，意味着信息在中途丢失；但程序未检测到该信息出现之后、该步之前有上下文缩短，“丢失”属于分析者的判断',
                  lead=DIFFERS if facts['absent'] == 'carried' else UNCHECKED)
        if locus == '模型' and not (had['answer'] == '在' and told['answer'] == '有' and misled['answer'] == '没有'):
            c.no('/locus', '归属选“模型”须同时满足：关键信息在、指令有、无误导。任一项无法确认时，应选“无法判定”')
        if locus == '指令' and told['answer'] not in ('没有', '含糊或冲突'):
            c.no('/locus', '归属选“指令”时，told 须为“没有”或“含糊或冲突”')
        # A tool or a source at fault shows in a return. One the step had read is quoted in the three answers. One that came
        # back to the step's own call cannot be quoted there: then the three answers find nothing wrong in the input, and
        # either the return was wrong or the call was. Which of the two the program cannot tell, and the place turns on it.
        if locus in ('工具', '数据来源') and not any(c.proof[e]['who'] == 'tool' for e in had['refs'] + misled['refs'] + told['refs']):
            returned = any(v['who'] == 'tool' and rec.turn.get(v['node']) == t for v in c.proof.values())
            if returned and had['answer'] != '不在' and misled['answer'] != '有':
                c.warn('/locus', '三项核查没有发现模型输入的问题，归属选“' + locus + '”意味着：该步骤发出的调用没有错，错的是返回的内容。'
                                 '请核对调用的参数与用户的要求是否一致；参数有误时，归属应选“模型”')
            else:
                c.warn('/locus', '归属选“' + locus + '”时，建议引用一条工具或检索的返回作为依据')
        if locus == '外部环境':
            # The program knows a few ways a return says it failed, not all of them.
            facts['failure_seen'] = rec.failure(t)
            if facts['failure_seen'] is None:
                doubt('/locus', '程序未在该步检测到报错、超时或异常状态；判定问题出在外部环境，依据的是分析者对返回内容的解读', lead='')
    # No step did wrong and a check is missing between them: that is a finding of its own, with a reason and a change.
    between = t is None and locus == '流程'
    why = c.say(d, 'why', 140, '', optional=t is None and not between)
    guess = c.say(d, 'guess', 140, '', optional=True)
    missing = c.say(d, 'missing', 120, '', optional=between or t is not None and locus != '无法判定')
    fx = d.get('fix') or {}
    need_fix = between or t is not None and locus != '无法判定'
    fix = dict(where=c.say(fx, 'where', 40, '/fix', optional=not need_fix), change=c.say(fx, 'change', 110, '/fix', optional=not need_fix)) if isinstance(fx, dict) else {}
    if not isinstance(fx, dict):
        c.no('/fix', '需要对象')
    guard = None
    if d.get('guard'):
        g = c.obj('guard')
        at = c.step(g.get('node'), '/guard/node')
        if at is not None and t is not None and at <= t:
            c.no('/guard/node', '补充校验须放在根因步骤之后')
        guard = dict(turn=at, node=None if at is None else rec.head(at), change=c.say(g, 'change', 110, '/guard'))
    chain = []
    for row, p in c.rows('chain'):
        at = c.step(row.get('node'), p + '/node')
        if at is not None:
            chain.append(dict(turn=at, should=c.say(row, 'should', 70, p), did=c.say(row, 'did', 70, p)))
    if chain and (t is None or chain[0]['turn'] != t or any(x['turn'] >= y['turn'] for x, y in zip(chain, chain[1:]))):
        c.no('/chain', '因果链须从根因步骤开始，按先后顺序每步一行')
    notes = d.get('open')
    notes = [] if notes is None else notes
    if not isinstance(notes, list) or len(notes) > 6:
        c.no('/open', '最多 6 条')
        notes = []
    notes = [c.say(dict(v=v), 'v', 120, f'/open/{i}') for i, v in enumerate(notes)]
    known_types = types()
    kind = c.one(d, 'type', tuple(known_types), '') if t is not None or d.get('type') not in (None, '') else ''
    note = c.say(d, 'type_note', 60, '', optional=kind != '其他')
    facts['figures'] = figures(c, [('/headline', headline), ('/why', why)])
    # How far this got. A step alone is no cause: with nothing known about why, the report must not read as settled.
    blank = t is not None and (locus == '无法判定' or all(x and x['answer'] == '无法确认' for x in (had, told, misled)))
    tier = BETWEEN if between else TIERS[3] if t is None and not lock.get('range') else TIERS[2] if t is None else TIERS[1] if blank else TIERS[0]
    return c.done(dict(headline=headline, tier=tier, had=had, told=told, misled=misled, why=why, guess=guess, locus=locus, fix=fix,
                       guard=guard, chain=chain, open=[n for n in notes if n], missing=missing,
                       type=kind, type_id=known_types.get(kind, {}).get('id', ''), type_module=known_types.get(kind, {}).get('module', ''),
                       type_note=note, facts=facts))


def figures(c, texts):
    """Figures in the conclusion that stand in no quoted passage and not in what the user asked. A count or a
    difference the analyst worked out is honest and stands nowhere, so this is pointed out and shown to the reader,
    not refused."""
    base = ' '.join(v['text'] for v in c.proof.values()).replace(',', '') + ' ' + ' '.join(c.rec.fact['asks'])
    loose = []
    for path, text in texts:
        plain = re.sub(r'第\s*\d+(?:\s*[-–到至、]\s*\d+)*\s*[步轮次条处]', '', text)
        for n in re.findall(r'(?<![A-Za-z\d.])\d[\d,.]*\d', plain):
            if not re.search(r'(?<![\d.])' + re.escape(n.replace(',', '')) + r'(?!\d|\.\d)', base):
                c.warn(path, n + ' 未出现在已引用的原文中。如是原文中的数字，请把所在句子登记为证据；如是自行计算所得，报告会予以注明')
                loose.append(n)
    return list(dict.fromkeys(loose))


# A check of the finished conclusions by someone who did not write them ----------------
def check_review(rec, data, locks):
    """One verdict for each problem: does the quoted record carry the conclusion, and is there an earlier step.
    And what the analysis left out."""
    c = Check(rec, data, 'review', prefix='r_')
    count, out = len(locks), [None] * len(locks)
    for row, p in c.rows('verdicts', count, count):
        k = row.get('problem')
        if type(k) is not int or not 1 <= k <= count or out[k - 1] is not None:
            c.no(p + '/problem', f'填写 1 至 {count} 的问题序号，每处问题一行')
            continue
        verdict = c.one(row, 'verdict', VERDICT, p)
        cited = c.refs(row, 'refs', p, 0 if verdict == VERDICT[0] else 1)
        earlier = None
        if verdict == VERDICT[1]:
            earlier = c.step(row.get('earlier'), p + '/earlier')
            t = locks[k - 1]['turn']
            if earlier is not None and t is not None and earlier >= t:
                c.no(p + '/earlier', '须早于当前定位的步骤')
            if earlier is not None and cited and not c.own(cited, earlier):
                c.no(p + '/refs', '至少一条证据须来自你指出的步骤')
        out[k - 1] = dict(verdict=verdict, why=c.say(row, 'why', 160, p), refs=cited, turn=earlier, node=None if earlier is None else rec.head(earlier))
    missed = [dict(what=c.say(row, 'what', 120, p), refs=c.refs(row, 'refs', p)) for row, p in c.rows('missed', 0, 5)]
    return c.done(dict(verdicts=out, missed=missed))


# Putting it together ----------------------------------------------------------------
def auto_steps(rec, turns=None):
    """A plain chain for the steps nobody wrote up: what was called and the first words that came back."""
    out = []
    for t, nodes in enumerate(rec.turns):
        if turns is not None and t not in turns:
            continue
        head = rec.now[nodes[0]]
        thinks = head['kind'] in ('model', 'agent')
        # A tool or a retrieval that stands as a step of its own is itself the call.
        calls = [str(rec.now[k].get('operation') or rec.now[k].get('name') or k) for k in (nodes[1:] if thinks else nodes[:1])]
        said = spoken(head).strip() if thinks else ''
        back = next((flat(rec.now[k].get('output')) or flat(rec.now[k].get('error')) for k in (nodes[1:] if thinks else nodes[:1])), '')
        out.append(dict(turns=[t], nodes=nodes, did=('调用 ' + '、'.join(calls))[:60] if calls else '直接回答' if said else '无调用，无文字输出',
                        got=re.sub(r'\s+', ' ', tidy(back or said)[0])[:100] or '无可见输出', auto=True))
    return out


def passes(log):
    """How the stages were handed in: how often, and whether the answer moved."""
    out = {}
    for row in log:
        name, value = row.get('stage'), row.get('result', row.get('candidate'))
        if isinstance(name, str):
            at = out.setdefault(name, dict(times=0, values=[]))
            at['times'] += 1
            at['values'].append(json.dumps(value, ensure_ascii=False))
    return {k: dict(times=v['times'], moved=len(set(v['values'])) > 1) for k, v in out.items()}


def conclude(rec, sym, got, proof, log=()):
    """Everything the report shows, derived once. `got` holds what stands of each stage, by problem number."""
    written = [dict(s) for s in sym['steps']]
    covered = {u for s in written for u in s['turns']}
    steps = sorted(written + auto_steps(rec, set(range(len(rec.turns))) - covered), key=lambda s: s['turns'][0])
    at = {u: i for i, s in enumerate(steps) for u in s['turns']}
    failed = sym['result'] in RESULT[1:4]
    many = len(sym['problems']) > 1
    roles, whose, suspect, problems, waiting = {}, {}, set(), [], []      # whose: which problems a step plays a role for
    state = rec.fact['context']['state']
    if state == 'missing' or state == 'no_session' and rec.fact['context']['hints']:
        waiting.append('缺少前序对话记录，对用户意图的理解可能不完整')
    waiting += ['“' + u['term'] + '”如按另一种理解，结论会改变：' + u['reading'] for u in sym['unclear'] if u['outcome'] == '结论会变']
    waiting += [n['text'] + '：无法核实' for n in sym['needs'] if n['state'] == '无法核实']
    review = got.get('review')
    skipped = (got.get('second') or {}).get('skipped')
    if skipped and sym['problems']:
        waiting.append('该记录较长，按流程应定位两次，本次只完成一次：' + skipped)
    on_path = set()
    for k, problem in enumerate(sym['problems'], 1):
        lock, loc, cause = got['lock'].get(k), got['locate'].get(k), got['cause'].get(k)
        t = lock['turn'] if lock else None
        reach = lock.get('range') if lock else None
        name = f'问题 {k}：' if many else ''
        for row in loc['path'] if loc else []:
            on_path.add(row['turn'])
            if row['role'] in ROLES[1:3] and row['turn'] != t and (t is None or row['turn'] > t):
                roles.setdefault(row['turn'], []).append(row['role'])
                whose.setdefault((row['turn'], row['role']), []).append(k)
        if t is not None:
            roles.setdefault(t, []).insert(0, '根因' if failed else '待优化')
            whose.setdefault((t, roles[t][0]), []).append(k)
        if reach:
            suspect |= set(range(reach[0], reach[1] + 1))
        chain = []
        if cause and t is not None:
            rows = cause['chain'] or ([dict(turn=t)] + [dict(turn=r['turn'], note=r['why']) for r in sorted(loc['path'] if loc else [], key=lambda r: r['turn'])
                                                      if r['turn'] > t and r['role'] in ROLES[1:3]])
            chain = [dict(r, step=at[r['turn']] + 1, node=rec.head(r['turn'])) for r in rows]
        verdict = review['verdicts'][k - 1] if review else None
        if cause:
            f = cause['facts']
            waiting += [name + w for w in cause['open'] + ([cause['missing']] if cause['missing'] else [])]
            waiting += [name + w for w in f.get('doubts') or []]
            if f.get('state') in INCOMPLETE:
                waiting.append(name + '导出记录只保留了根因步骤的部分模型输入')
            if f.get('absent') == 'never' and f.get('state') in INCOMPLETE:
                waiting.append(name + '“关键信息不在模型输入中”这一判断仅依据现有导出记录，未保留的部分是否包含该信息无法核实')
            waiting += [name + '结论中的数字 ' + n + ' 未出现在已引用的原文中，可能为分析者计算所得' for n in f.get('figures') or []]
        if verdict and verdict['verdict'] != VERDICT[0]:
            waiting.append(name + '独立复核有异议（' + verdict['verdict'] + '）：' + verdict['why'])
        problems.append(dict(no=k, symptom=problem['symptom'], refs=problem['refs'], locate=loc, lock=lock, cause=cause,
                             second=got['second']['finds'][k - 1] if got.get('second') else None, decision=got['decision'].get(k),
                             root=None if t is None else dict(turn=t, node=rec.head(t), step=at[t] + 1),
                             range=None if not reach else [at[reach[0]] + 1, at[reach[1]] + 1],
                             chain=chain, tier=cause['tier'] if cause else None, review=verdict))
    for s in sym['signs']:
        sign = next(g for g in rec.fact['signs'] if g['id'] == s['id'])
        steps_of = {rec.turn[n] for n in sign['nodes'] if n in rec.turn}
        if s['related'] and steps_of and not steps_of & on_path:
            waiting.append('以下异常信号被判定与结果相关，但所有问题的回溯路径均未经过其所在步骤：' + (sign['what'] if len(sign['what']) <= 60 else sign['what'][:60] + '……'))
    if review:
        waiting += ['复核者指出一处未分析到的问题：' + m['what'] for m in review['missed']]
    for i, s in enumerate(steps):
        s['no'] = i + 1
        s['roles'] = list(dict.fromkeys(r for u in s['turns'] for r in roles.get(u, [])))
        # With several problems on one chain, a mark has to say whose it is.
        s['of'] = {r: sorted({k for u in s['turns'] for k in whose.get((u, r), [])}) for r in s['roles']} if many else {}
        s['suspect'] = any(u in suspect for u in s['turns'])
        s['signs'] = [g['id'] for g in rec.fact['signs'] if set(g['nodes']) & set(s['nodes'])]
        s['cut'] = any(rec.head(u) in rec.fact.get('cuts', []) for u in s['turns'])
    return dict(schema='trace-rca/11.4', trace_id=rec.raw['trace_id'], scope=rec.raw['scope_kind'], sourceDigest=rec.raw['import_digest'],
                symptom=sym, problems=problems, long=bool(rec.fact['big']), second_skipped=skipped or '', review=review, steps=steps,
                waiting=list(dict.fromkeys(w for w in waiting if w)), evidence=proof, signs=rec.fact['signs'],
                answer=rec.fact['endings'][-1]['answer'] if rec.fact['endings'] else None, passes=passes(log))
