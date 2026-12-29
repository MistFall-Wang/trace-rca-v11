"""Trace RCA v11. Find the step where a run went wrong and say why, one small stage at a time.
The program restores the record, keeps the stages in order and checks facts. The judgement is the analyst's.
Everything stays on this machine. The report contains redacted transcript text."""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from scan import read, require
from observable import build_display, hiding, veil
from prepare import FOLDER, digest, index, opening_of, prepare, save
import facts
import reader
import stages

SEALED = ('raw.json', 'previous.json', 'names.json', 'index.json')
OPEN = ('facts.json', 'display.json', 'earlier.json', 'later.json', 'node-map.json')
SKILL = Path(__file__).resolve().parents[1]
CMD = 'python3 -B scripts/rca.py'


class Refused(ValueError):
    def __init__(self, errors, note='', stage=''):
        self.errors, self.note, self.stage = errors, note, stage      # stage: the stored stage that no longer passes
        super().__init__(f'有 {len(errors)} 处需要修改')


# The record must stay what prepare wrote ---------------------------------------------
def seal(run):
    out = {FOLDER + '/' + n: digest(read(run / FOLDER / n)) for n in SEALED}
    out.update({n: digest(read(run / n)) for n in OPEN})
    return out


def intact(run, rebuild=False):
    """The working files must be the ones prepare wrote. Before a report is made they are derived again from the record."""
    changed = '原始记录在 prepare 之后发生了变化，或程序已更新。请换一个新目录重新 prepare'
    require(read(run / FOLDER / 'seal.json') == seal(run), changed)
    if rebuild:
        raw, known = read(run / FOLDER / 'raw.json'), read(run / FOLDER / 'previous.json')
        idx = index(raw)
        was = read(run / 'facts.json')
        fact = facts.build(veil(raw), idx, [dict(p, raw=veil(p['raw'])) for p in known], was['context']['reason'] or None, read(run / 'later.json'))
        fact['context'].update({k: was['context'][k] for k in ('searched', 'left', 'unproven')})
        same = lambda a, b: digest(json.loads(json.dumps(a, ensure_ascii=False))) == digest(b)
        require(same(idx, read(run / FOLDER / 'index.json')) and same(fact, read(run / 'facts.json')) and same(build_display(raw, idx), read(run / 'display.json'))
                and same([opening_of(p['raw'], p['key']) for p in known], read(run / 'earlier.json')), changed)


# Stored stages -----------------------------------------------------------------------
def stored(run, name):
    path = run / FOLDER / f'stage-{name}.json'
    return read(path) if path.exists() else None


def built_on(run, name, data=None):
    """The stages that rest on this one. They are dropped when it is handed in again, and left out when it is checked."""
    have = [p.name[6:-5] for p in (run / FOLDER).glob('stage-*.json')]
    if name == 'symptom':
        # The same problems as before: what was traced from them still stands.
        was = stored(run, 'symptom')
        told = lambda d: [p.get('symptom') for p in d.get('problems') or [] if isinstance(p, dict)] if isinstance(d, dict) else None
        return [] if was is not None and data is not None and told(was) == told(data) else [n for n in have if n != 'symptom']
    k = name.split('-')[-1]
    if name.startswith('locate-'):
        return [f'decision-{k}', f'cause-{k}', 'review']
    if name.startswith('decision-'):
        return [f'cause-{k}', 'review']
    if name == 'second':
        return [n for n in have if n.startswith(('decision-', 'cause-'))] + ['review']
    return ['review'] if name.startswith('cause-') else []


def keep(run, name, data):
    """Store a stage that passed. Whatever was built on the old version of it is dropped."""
    for later in built_on(run, name, data):
        (run / FOLDER / f'stage-{later}.json').unlink(missing_ok=True)
        (run / f'{later}.draft.json').unlink(missing_ok=True)   # its draft was made for the old state
    (run / FOLDER / 'final.json').unlink(missing_ok=True)
    write(run / FOLDER / f'stage-{name}.json', data)


def handed_in(run, name, data):
    """Store a stage that passed, and check again everything that is kept beside it. The analyst's files share one set
    of evidence names, so a kept stage may rest on a passage the old version of this one had registered. When it no
    longer passes, the store is undone: left as it is, every later command would be refused, for a reason that
    lies in another file than the one just handed in."""
    before = {p.name: p.read_bytes() for p in (run / FOLDER).glob('stage-*.json')}
    keep(run, name, data)
    try:
        return progress(run)
    except Refused as err:
        if not err.stage or err.stage == name:
            raise
        for p in (run / FOLDER).glob('stage-*.json'):
            p.unlink()
        for file, content in before.items():
            (run / FOLDER / file).write_bytes(content)
        raise Refused(err.errors, f'本次 {name} 未保存：已提交的 {err.stage} 引用了这份文件中已删除或改动的证据，下面的路径是 {err.stage} 文件中的位置。'
                                  f'请在 {name} 中保留这些证据的编号和摘录；确需删除时，先把它登记到 {err.stage} 自己的 evidence 中并重新提交 {err.stage}', err.stage)


def write(path, data):
    """Whole or not at all. A second reader may hand in while the analyst does."""
    path = Path(path)
    part = path.with_name(f'{path.name}.{os.getpid()}.part')
    part.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf8')
    os.replace(part, path)


def load(path):
    """A stage file. One that cannot be read says which file it was."""
    try:
        return read(path)
    except (ValueError, UnicodeDecodeError) as err:
        raise ValueError(f'{path} 不是合法的 JSON：{str(err)[:200]}')


def note(run, stage, **what):
    """One line for every stage that was handed in and passed. The report says how often, and whether the answer moved.
    Each command adds a line of its own and nothing is rewritten."""
    out = os.open(run / FOLDER / 'log.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(out, (json.dumps(dict(stage=stage, at=datetime.now().isoformat(timespec='seconds'), **what), ensure_ascii=False) + '\n').encode('utf8'))
    finally:
        os.close(out)


def handed(run):
    path, out = run / FOLDER / 'log.jsonl', []
    for line in path.read_text(encoding='utf8', errors='replace').splitlines() if path.exists() else ():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def passed(result, stage=''):
    """What a check let through. `stage` names a stored stage that is checked again: the paths of its errors are
    paths inside that stage's file, so the refusal has to say which file that is."""
    clean, proof, errors, warnings = result
    if errors:
        raise Refused(errors, f'已存档的 {stage} 未通过核对：它引用的证据已被改动，或存档之后规则、记录发生了变化。请重新提交 {stage}' if stage else '', stage)
    return clean, proof, warnings


def objections(review):
    """What a reviewer did not agree with, and what the reviewer found missing: (number of the problem, verdict, reason) and the list of what was missed."""
    review = review or {}
    return ([(k, v['verdict'], v['why']) for k, v in enumerate(review.get('verdicts') or [], 1) if v and v['verdict'] != stages.VERDICT[0]],
            [m['what'] for m in review.get('missed') or []])


def progress(run, skip=()):
    """Check every stored stage against the record again and return what stands so far.
    `skip` names stages to leave out: the one being handed in again, and what was built on it."""
    rec, got, proof = stages.Record(run), {}, {}
    have = lambda name: None if name in skip else stored(run, name)
    data = have('symptom')
    if data is None:
        return rec, got, proof
    got['symptom'], proof, _ = passed(stages.check_symptom(rec, data), 'symptom')
    sym = got['symptom']
    got.update(locate={}, compare={}, decision={}, lock={}, cause={})
    count, long = len(sym['problems']), bool(rec.fact['big'])
    data = have('second')
    if long and count and data is not None and set(data) == {'skipped'}:
        # Nobody was there to look a second time. The search stands on one look, and the report says so.
        got['second'] = dict(finds=[None] * count, skipped=data['skipped'])
    elif long and count and data is not None:
        got['second'], found, _ = passed(stages.check_second(rec, data, count), 'second')
        proof.update(found)
    for k in range(1, count + 1):
        data = have(f'locate-{k}')
        if data is None:
            continue
        loc, proof, _ = passed(stages.check_locate(rec, data, proof, stages.symptom_steps(rec, sym['problems'][k - 1], proof), sym['steps']), f'locate-{k}')
        got['locate'][k] = loc
        if not long:
            got['lock'][k] = dict(turn=loc['turn'], range=loc['range'], how='单次定位')
        elif got.get('second', {}).get('skipped'):
            got['lock'][k] = dict(turn=loc['turn'], range=loc['range'], how='仅单次定位')
        elif 'second' in got:
            cmp = got['compare'][k] = stages.compare(loc, got['second']['finds'][k - 1])
            data = have(f'decision-{k}')
            if cmp['agree']:
                got['lock'][k] = dict(turn=cmp['turn'], range=cmp['range'], how=cmp['how'])
            elif data is not None:
                got['decision'][k], proof, _ = passed(stages.check_decision(rec, data, cmp, proof), f'decision-{k}')
                got['lock'][k] = {x: got['decision'][k][x] for x in ('turn', 'range', 'how')}
        data = have(f'cause-{k}')
        if data is not None and k in got['lock']:
            got['cause'][k], proof, _ = passed(stages.check_cause(rec, data, got['lock'][k], proof), f'cause-{k}')
    data = have('review')
    if data is not None and count and len(got['cause']) == count:
        got['review'], found, _ = passed(stages.check_review(rec, data, [got['lock'][k] for k in range(1, count + 1)]), 'review')
        proof.update(found)
    return rec, got, proof


def coverage(run, rec):
    """How much of the record was opened with the read command. It shows what was displayed, not what was understood."""
    known = [n for t in rec.turns for n in t]
    seen = reader.read_log(run)
    return dict(total=len(known), full=sum(seen.get(n) in ('full', 'output') for n in known),
                part=[n for n in known if seen.get(n) == 'part'], none=[n for n in known if n not in seen])


def final(run):
    """The finished conclusion, derived again from the record and the stored stages."""
    intact(run, True)
    rec, got, proof = progress(run)
    require('symptom' in got, '尚未提交 symptom')
    sym = got['symptom']
    require(len(got['cause']) == len(sym['problems']), '尚未完成：' + following(run, rec, got))
    core = stages.conclude(rec, sym, got, proof, handed(run))
    core['read'] = coverage(run, rec)
    return core


# What to do next ---------------------------------------------------------------------
def following(run, rec, got):
    """One instruction: the next thing to do. The analyst never has to remember the order."""
    # A full path next to the working folder: a bare name would land in the skill's own folder.
    out = run.parent / (run.name + '-报告.html')
    if 'symptom' not in got:
        return (f'先看用户的提问：{CMD} read "{run}" --ask，再通读全文：{CMD} read "{run}"。然后把 {run}/symptom.draft.json 另存并填写，'
                f'运行 {CMD} symptom "{run}" 文件')
    sym = got['symptom']
    count = len(sym['problems'])
    if not count:
        return f'无需定位，直接生成报告：{CMD} render "{run}" "{out}"'
    which = lambda k: f'问题 {k}：' if count > 1 else ''
    waiting = rec.fact['big'] and 'second' not in got
    lead = (f'本记录属于长记录，需要第二次定位：另开一个子代理，把 {run}/brief-second.md 交给它，由它完成后自行提交。'
            f'无法开子代理时运行 {CMD} second "{run}" --skip "原因"，报告会注明仅完成一次定位。与此同时你继续：') if waiting else ''
    for k in range(1, count + 1):
        if k not in got['locate']:
            return lead + f'{which(k)}从问题暴露的步骤开始逆向回溯。把 {run}/locate-{k}.draft.json 另存并填写，运行 {CMD} locate "{run}" {k} 文件'
    if waiting:
        return (f'你负责的定位已全部提交。等待第二次定位的子代理提交（任务说明在 {run}/brief-second.md），然后运行 {CMD} compare "{run}"。'
                f'无法开子代理时运行 {CMD} second "{run}" --skip "原因"')
    for k in range(1, count + 1):
        if k not in got['lock']:
            return (f'{which(k)}两次定位结果不一致。运行 {CMD} compare "{run}" 查看两个候选步骤的并排对照，把 {run}/decision-{k}.draft.json 另存并填写，'
                    f'运行 {CMD} decide "{run}" {k} 文件')
    for k in range(1, count + 1):
        if k not in got['cause']:
            lock = got['lock'][k]
            if lock['turn'] is None:
                return f'{which(k)}未定位到具体步骤。把 {run}/cause-{k}.draft.json 另存，写明已能确定的内容和缺失的信息，运行 {CMD} cause "{run}" {k} 文件'
            head = rec.head(lock['turn'])
            return (f'{which(k)}根因步骤已定为 {head}，分析原因时不能再改。先查看该步当时的输入：{CMD} read "{run}" --nodes {head} --input --chars 6000。'
                    f'然后把 {run}/cause-{k}.draft.json 另存并填写，运行 {CMD} cause "{run}" {k} 文件')
    if 'review' not in got:
        return (f'结论已齐全。生成报告前先做独立复核：另开一个子代理，把 {run}/brief-review.md 交给它，由它完成后自行提交。'
                f'它提交后运行 {CMD} status "{run}" 查看复核意见，再生成报告：{CMD} render "{run}" "{out}"。无法开子代理时可直接生成报告，报告会注明未经复核')
    against, missed = objections(got['review'])
    if against or missed:
        # The reviewer handed in an opinion, not a pass. The analyst has to look before the report is made.
        said = '；'.join(f'问题 {k}，{verdict}：{why}' for k, verdict, why in against)
        more = '复核者另指出未分析到的问题：' + '；'.join(missed) if missed else ''
        return ('独立复核' + ('有异议。' + said + '。' if against else '未提出异议。') + more + ('。' if more else '')
                + '请先回到记录中核对这些意见。意见成立：重新提交对应问题的 locate 或 cause（遗漏的问题补入 symptom 的 problems），然后再复核一次。'
                + f'不同意：保持原结论，生成报告：{CMD} render "{run}" "{out}"，报告会同时写明双方的说法')
    return f'结论和复核均已完成，生成报告：{CMD} render "{run}" "{out}"'


def filled(name, texts):
    text = (SKILL / 'assets' / name).read_text(encoding='utf8')
    for k, v in texts.items():
        text = text.replace('{' + k + '}', v)
    return text


def drafts(run, rec, got, proof=None):
    """Empty files for the stages that can be worked on now, with everything the program already knows filled in.
    A draft that is already there is left alone: somebody may be filling it in."""
    fact = rec.fact
    draft = lambda name, data: None if (run / name).exists() else (run / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf8')
    asked = [dict(id=s['id'], what=s['what'], related=None, why='') for s in fact['signs']]
    if 'symptom' not in got:
        draft('symptom.draft.json', dict(evidence={}, goal='', goal_refs=[],
              unclear=[dict(term=q['term'], ask=q['ask'], reading='', outcome='', because='') for q in fact['context']['questions']],
              result='', needs=[dict(text='', state='', refs=[])], problems=[dict(symptom='', refs=[])], signs=asked,
              steps=[] if fact['big'] else [dict(nodes=t, did='', got='') for t in rec.turns], hide=[]))
        return
    sym = got['symptom']
    count = len(sym['problems'])
    common = dict(RUN=str(run), SKILL=str(SKILL), CALLS=str(len(fact['models'])), GOAL=sym['goal'],
                  PROBLEMS='\n'.join(f"{k}. {p['symptom']}" for k, p in enumerate(sym['problems'], 1)))
    for k in range(1, count + 1):
        if k not in got['locate']:
            draft(f'locate-{k}.draft.json', dict(evidence={}, path=[dict(node='', role='', why='', refs=[])], candidate=None, reason=''))
        cmp = got['compare'].get(k)
        if cmp and not cmp['agree'] and k not in got['decision']:
            options = [rec.head(t) for t in (cmp['a'], cmp['b']) if t is not None]
            draft(f'decision-{k}.draft.json', dict(evidence={}, step=None, why='', refs=[], rejected=[dict(node=o, why='', refs=[]) for o in options]))
        if k in got['lock'] and k not in got['cause']:
            data = dict(evidence={}, headline='')
            if got['lock'][k]['turn'] is not None:
                data.update(had=dict(answer='', refs=[], words=[]), told=dict(answer='', refs=[]), misled=dict(answer='', what='', refs=[]))
            data.update(why='', guess='', locus='', fix=dict(where='', change=''), chain=[], open=[], missing='', type='', type_note='')
            draft(f'cause-{k}.draft.json', data)
    if count and fact['big'] and 'second' not in got:
        cuts = '、'.join(fact['cuts'])
        (run / 'brief-second.md').write_text(filled('brief-second.md', dict(common,
            SEGMENTS='\n'.join(f"- {s['from']} 到 {s['to']}，{s['calls']} 次模型调用（{s['why']}）" for s in fact['segments']),
            CUTS=f'上下文在以下模型调用处缩短过：{cuts}。缩短之后的第一步需要重点检查：用 `where` 查询用户的关键要求和此前得到的关键结果，'
                 '确认它们在缩短之后是否仍然可见。\n' if cuts else '')), encoding='utf8')
        draft('second.draft.json', dict(evidence={}, finds=[dict(problem=k, candidate=None, reason='', refs=[]) for k in range(1, count + 1)]))
    if count and len(got['cause']) == count and 'review' not in got:
        (run / 'brief-review.md').write_text(filled('brief-review.md', dict(common, RESULT=sym['result'],
            NEXT='已包含，位于 `read` 输出的末尾' if fact['following'] else '本记录未包含',
            CONCLUSIONS='\n\n'.join(told(rec, sym['problems'][k - 1], got, k, proof or {}) for k in range(1, count + 1)))), encoding='utf8')
        draft('review.draft.json', dict(evidence={}, verdicts=[dict(problem=k, what=sym['problems'][k - 1]['symptom'], verdict='', earlier=None, why='', refs=[])
                                                            for k in range(1, count + 1)], missed=[]))


def told(rec, problem, got, k, proof):
    """One conclusion as the reviewer gets it: the claim, the step, and the passages it rests on, with where they stand."""
    lock, c, loc = got['lock'][k], got['cause'][k], got['locate'][k]
    def quote(ids):
        # The same passage is often registered twice, once for the symptom and once on the way back.
        shown, out = set(), ''
        for e in dict.fromkeys(ids):
            v = proof.get(e)
            if v and not v['hidden'] and (v['node'], v['text']) not in shown:
                shown.add((v['node'], v['text']))
                out += f"\n  - `{v['node']} {v['path']}`：{v['text'][:300]}"
        return out
    ids = problem['refs'] + [e for part in ('had', 'told', 'misled') for e in (c.get(part) or {}).get('refs') or []]
    ids += [e for row in loc['path'] if row['turn'] == lock['turn'] for e in row['refs']]
    where = '未定位到具体步骤' if lock['turn'] is None else rec.head(lock['turn'])
    words = '（检索的关键词：' + '、'.join(c['had']['words']) + '）' if c.get('had') and c['had'].get('words') else ''
    # The same questions, and the same words for the answers, as the report shows them.
    had = '' if not c.get('had') else {'在': '有', '不在': '没有'}.get(c['had']['answer'], c['had']['answer'])
    what = '（分析者认为的误导信息：' + c['misled']['what'] + '）' if c.get('misled') and c['misled'].get('what') else ''
    answers = '' if not c.get('had') else (f"\n- 三项核查：模型输入中有无所需的关键信息：{had}{words}；指令中有无相关要求：{c['told']['answer']}；"
                                           f"模型输入中有无误导信息：{c['misled']['answer']}{what}")
    kind = (c['type'] + ('（' + c['type_note'] + '）' if c['type'] == '其他' and c.get('type_note') else '')) if c['type'] else '（未填写）'
    fix = c['fix'] or {}
    return (f"### 问题 {k}\n\n- 问题表现：{problem['symptom']}\n- 根因步骤：{where}\n- 一句话结论：{c['headline']}\n- 原因分析：{c['why'] or '（未填写）'}"
            + (f"\n- 推测原因：{c['guess']}" if c.get('guess') else '') + answers
            + f"\n- 问题归属：{c['locus']}；错误类型：{kind}\n- 改进建议：{fix.get('where', '')}：{fix.get('change', '')}"
            + f"\n- 引用原文：{quote(ids) or '（无）'}")


def report(run, rec, got, warnings=(), proof=None, **more):
    drafts(run, rec, got, proof)
    print(json.dumps(dict(status='ok', **more, warnings=list(warnings), next=following(run, rec, got)), ensure_ascii=False, indent=1))


# Commands ----------------------------------------------------------------------------
def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    def add(name, *names, **extra):
        p = sub.add_parser(name, **extra)
        p.add_argument('run', type=Path)
        for n in names:
            p.add_argument(n)
        return p

    p = sub.add_parser('prepare', help='还原记录')
    p.add_argument('trace', type=Path)
    p.add_argument('run', type=Path)
    p.add_argument('--session', type=Path, metavar='DIR', help='存放同一会话导出文件的目录，自动带上最近的上一轮对话和用户的下一条消息')
    p.add_argument('--previous', action='append', default=[], type=Path, help='直接指定上一轮的文件，可重复')
    p.add_argument('--next', dest='following', type=Path, help='直接指定下一轮的文件，只取用户的第一条消息')
    p.add_argument('--no-previous', metavar='理由', help='确认没有上一轮对话时写明理由')
    p = add('read', help='阅读或搜索原文')
    p.add_argument('--nodes')
    p.add_argument('--find')
    p.add_argument('--last', type=int)
    p.add_argument('--chars', type=int, default=800)
    p.add_argument('--input', action='store_true', help='同时显示模型当时的输入')
    p.add_argument('--field', default='all', choices=('all',) + reader.FIELDS)
    p.add_argument('--ask', action='store_true', help='只看前序对话、用户提问和助手的第一步')
    add('where', 'text', help='一段文字首次出现在哪一步，到哪一步仍在模型输入中')
    add('status', help='当前进度和下一步操作')
    add('symptom', 'file', help='确认问题：用户目标、达成情况、问题表现')
    add('locate', 'problem', 'file', help='定位步骤：一处问题的逆向回溯结果')
    p = add('second', help='长记录的第二次定位，由另一个子代理提交')
    p.add_argument('file', nargs='?')
    p.add_argument('--skip', metavar='理由', help='无法开子代理时写明原因，定位按单次计')
    add('compare', help='长记录：对照两次定位')
    add('decide', 'problem', 'file', help='长记录：两次定位不一致时提交裁决')
    add('cause', 'problem', 'file', help='分析原因：一处问题的原因和改进建议')
    add('review', 'file', help='独立复核，由另一个子代理提交')
    add('render', 'html', help='生成报告')
    add('follow', 'question', help='追问时取回已有结论')
    a = parser.parse_args()
    run = a.run.resolve()
    names = run / FOLDER / 'names.json'
    with hiding(read(names) if a.cmd != 'prepare' and names.is_file() else ()):
        act(a, run)


def uneven(got):
    """The cards of one report should read alike. A chain written out for one problem and left to the program for another is pointed out."""
    wrote = {k: bool(c['chain']) for k, c in got['cause'].items() if got['lock'][k]['turn'] is not None}
    if len(set(wrote.values())) < 2:
        return []
    side = lambda yes: '、'.join(str(k) for k, v in sorted(wrote.items()) if v == yes)
    return [dict(path='/chain', reason=f'问题 {side(True)} 填写了因果链（chain），问题 {side(False)} 未填写。同一份报告中各张卡片的因果链体例应一致，建议各处都填写')]


def which(a, got):
    """The number of the problem a command is about."""
    count = len(got.get('symptom', {}).get('problems', []))
    require(count, '当前没有需要定位的问题：请先提交 symptom，写明问题表现')
    require(a.problem.isdigit() and 1 <= int(a.problem) <= count, f'问题序号须为 1 至 {count}')
    return int(a.problem)


def locks(rec, got):
    return {str(k): None if v['turn'] is None else rec.head(v['turn']) for k, v in got.get('lock', {}).items()}


def act(a, run):
    if a.cmd == 'prepare':
        result = prepare(a.trace, run, a.previous, a.no_previous, a.following, a.session)
        save(run / FOLDER / 'seal.json', seal(run))
        rec = stages.Record(run)
        drafts(run, rec, {})
        print(json.dumps(dict(result, next=following(run, rec, {})), ensure_ascii=False, indent=1))
        return
    intact(run)
    if a.cmd == 'read':
        if a.ask:
            reader.opening(run, max(700, a.chars))
        elif a.find:
            reader.find(run, a.find, a.field)
        else:
            reader.show(run, a.nodes, a.last, a.chars, a.input)
    elif a.cmd == 'where':
        rec = stages.Record(run)
        reader.where(run, a.text, lambda h, found: rec.view(rec.turn[h], a.text, found))
    elif a.cmd == 'status':
        rec, got, proof = progress(run)
        report(run, rec, got, proof=proof, done=[p.name[6:-5] for p in sorted((run / FOLDER).glob('stage-*.json'))], locked=locks(rec, got))
    elif a.cmd == 'symptom':
        data = load(a.file)
        sym, _, warnings = passed(stages.check_symptom(stages.Record(run), data))
        rec, got, proof = handed_in(run, 'symptom', data)
        note(run, 'symptom', result=sym['result'])
        way = (f"共 {len(sym['problems'])} 处问题，{'逐一' if len(sym['problems']) > 1 else '开始'}定位" if sym['problems'] else '无法判断目标是否达成，不再定位' if sym['result'] == '无法判断'
               else '本轮中途中断，中断之前没有需要定位的问题' if sym['result'] == '中途中断' else '没有需要定位的问题')
        report(run, rec, got, warnings, proof, summary=way)
    elif a.cmd == 'locate':
        name = 'locate-' + a.problem
        rec, got, proof = progress(run, [name] + built_on(run, name))
        k = which(a, got)
        data = load(a.file)
        sym = got['symptom']
        found, _, warnings = passed(stages.check_locate(rec, data, proof, stages.symptom_steps(rec, sym['problems'][k - 1], proof), sym['steps']))
        rec, got, proof = handed_in(run, name, data)
        note(run, name, candidate=None if found['turn'] is None else rec.head(found['turn']))
        report(run, rec, got, warnings, proof, candidate=None if found['turn'] is None else rec.head(found['turn']))
    elif a.cmd == 'second':
        rec, got, _ = progress(run, ['second'] + built_on(run, 'second'))
        require(rec.fact['big'] and got.get('symptom', {}).get('problems'), '只有长记录且存在需要定位的问题时，才做第二次定位')
        require(bool(a.file) != bool(a.skip), '提交一个文件，或用 --skip 写明未进行第二次定位的原因，二选一')
        if a.skip:
            require(4 <= len(a.skip.strip()) <= 120, '原因须为 4 至 120 字')
            keep(run, 'second', dict(skipped=a.skip.strip()))
            note(run, 'second', candidate='skipped')
            rec, got, proof = progress(run)
            return report(run, rec, got, proof=proof, locked=locks(rec, got))
        data = load(a.file)
        found, _, warnings = passed(stages.check_second(rec, data, len(got['symptom']['problems'])))
        keep(run, 'second', data)
        note(run, 'second', candidate=[None if f['turn'] is None else rec.head(f['turn']) for f in found['finds']])
        print(json.dumps(dict(status='ok', warnings=warnings, next='已存档。向主代理报告这句话即可结束：第二次定位已提交'), ensure_ascii=False, indent=1))
    elif a.cmd == 'compare':
        rec, got, proof = progress(run)
        if not rec.fact['big']:
            print('本记录不属于长记录，只做一次定位，无需对照。\n')
        else:
            require('second' in got and len(got['locate']) == len(got['symptom']['problems']), '两次定位尚未全部提交：' + following(run, rec, got))
            if got['second'].get('skipped'):
                print('未进行第二次定位：' + got['second']['skipped'] + '。定位结果以你的回溯为准。\n')
            for k, cmp in got['compare'].items():
                print(f"══ 问题 {k}：{got['symptom']['problems'][k - 1]['symptom']}")
                print(('   两次定位一致：' + ('均未定位到具体步骤' if cmp['turn'] is None else rec.head(cmp['turn'])) + '\n') if cmp['agree']
                      else stages.side_by_side(rec, got['locate'][k], got['second']['finds'][k - 1]))
        report(run, rec, got, proof=proof, locked=locks(rec, got))
    elif a.cmd == 'decide':
        name = 'decision-' + a.problem
        rec, got, proof = progress(run, [name] + built_on(run, name))
        k = which(a, got)
        require(k in got['compare'] and not got['compare'][k]['agree'], '该问题无需裁决：' + following(run, rec, got))
        data = load(a.file)
        found, _, warnings = passed(stages.check_decision(rec, data, got['compare'][k], proof))
        rec, got, proof = handed_in(run, name, data)
        note(run, name, candidate=None if found['turn'] is None else rec.head(found['turn']))
        report(run, rec, got, warnings, proof, locked=locks(rec, got))
    elif a.cmd == 'cause':
        name = 'cause-' + a.problem
        rec, got, proof = progress(run, [name] + built_on(run, name))
        k = which(a, got)
        require(k in got['lock'], '该问题的根因步骤尚未确定：' + following(run, rec, got))
        data = load(a.file)
        found, _, warnings = passed(stages.check_cause(rec, data, got['lock'][k], proof))
        rec, got, proof = handed_in(run, name, data)
        note(run, name, result=found['tier'])
        if len(got['cause']) == len(got['symptom']['problems']):
            write(run / FOLDER / 'final.json', final(run))
        report(run, rec, got, warnings + uneven(got), proof, tier=found['tier'])
    elif a.cmd == 'review':
        rec, got, _ = progress(run, ['review'])
        count = len(got.get('symptom', {}).get('problems', []))
        require(count and len(got['cause']) == count, '结论尚未齐全，暂不能复核：' + following(run, rec, got))
        data = load(a.file)
        found, _, warnings = passed(stages.check_review(rec, data, [got['lock'][k] for k in range(1, count + 1)]))
        keep(run, 'review', data)
        note(run, 'review', result=[v['verdict'] for v in found['verdicts']])
        # "Passed" here would be read as the conclusion having passed. What passed is the form of the reviewer's file.
        print(json.dumps(dict(status='ok', warnings=warnings, next='已存档。向主代理报告“复核意见已提交”，并附上每处问题的复核结论和一句理由，即可结束'), ensure_ascii=False, indent=1))
    elif a.cmd == 'render':
        from report import deliver
        core = final(run)
        write(run / FOLDER / 'final.json', core)
        against, missed = objections(core.get('review'))
        notes = deliver(run, core, Path(a.html))
        if against or missed:
            notes.append('独立复核' + ('对' + '、'.join(f'问题 {k}（{verdict}）' for k, verdict, _ in against) + '有异议' if against else '')
                         + ('，并' if against and missed else '') + (f'指出 {len(missed)} 处未分析到的问题' if missed else '')
                         + '。报告已写明双方的说法；如尚未回到记录中核对，请先核对，意见成立时重新提交对应阶段')
        for t in notes:
            print('注意：' + t, file=sys.stderr)
        print(a.html)
    elif a.cmd == 'follow':
        core = final(run)
        cite = lambda ids: [dict(node=core['evidence'][e]['node'], path=core['evidence'][e]['path'], excerpt=core['evidence'][e]['text'][:200]) for e in ids if e in core['evidence']]
        print(json.dumps(dict(question=a.question, goal=core['symptom']['goal'], result=core['symptom']['result'],
              problems=[dict(symptom=p['symptom'], quotes=cite(p['refs']), tier=p['tier'], headline=p['cause']['headline'], root=p['root'] and p['root']['node'],
                             step=p['root'] and p['root']['step'], why=p['cause']['why'], guess=p['cause']['guess'], locus=p['cause']['locus'],
                             fix=p['cause']['fix'], chain=p['chain'], review=p['review'] and p['review']['verdict']) for p in core['problems']],
              open=core['waiting']), ensure_ascii=False, indent=1))


if __name__ == '__main__':
    try:
        main()
    except Refused as err:
        print(json.dumps(dict(status='blocked', reason=str(err), **(dict(note=err.note) if err.note else {}), errors=err.errors), ensure_ascii=False, indent=1), file=sys.stderr)
        sys.exit(2)
    except (ValueError, KeyError, IndexError, AttributeError, OSError, TypeError, OverflowError) as err:
        print(json.dumps(dict(status='blocked', reason=str(err)[:600]), ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
