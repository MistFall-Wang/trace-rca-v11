"""The stages of v11: what each small file is checked for, how the stages follow each other, and what is concluded.
Only synthetic records are used."""
import contextlib
import copy
import io
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_record import Case, REF, plain_trace
import rca
import reader
import stages
from prepare import FOLDER
from scan import read


def load(name):
    return read(REF / f'example-{name}.json')


def reasons(result):
    """Path -> reasons of everything a check refused."""
    out = {}
    for e in result[2]:
        out.setdefault(e['path'], []).append(e['reason'])
    return {k: '；'.join(v) for k, v in out.items()}


def warned(result):
    return '；'.join(w['reason'] for w in result[3])


def changed(data, change):
    data = copy.deepcopy(data)
    change(data)
    return data


def session_of(*rounds):
    """Several rounds of one conversation in one file, each a plain lookup with its own request."""
    traces = []
    for i, ask in enumerate(rounds, 1):
        t = plain_trace()
        t.update(trace_id=f'round{i}', session_id='one-talk')
        t['nodes'][0]['input'] = t['nodes'][1]['input'][0]['content'] = t['nodes'][3]['input'][0]['content'] = ask
        for j, n in enumerate(t['nodes']):
            n.update(started_at=f'2026-01-05T0{i}:00:0{j}Z', ended_at=f'2026-01-05T0{i}:00:0{j + 1}Z')
        traces.append(t)
    return dict(session_id='one-talk', traces=traces)


def lost(words, locus='上下文'):
    """A cause that says the step never read something, and names the words to look for."""
    return dict(evidence={}, headline='用户要求用英文回答，答复却使用了中文', had=dict(answer='不在', refs=[], words=list(words)), told=dict(answer='无法确认', refs=[]),
                misled=dict(answer='没有', refs=[]), why='生成答复时，助手的输入中没有用户提出的语言要求', locus=locus,
                fix=dict(where='传入生成答复步骤的上下文', change='把用户的原话一并传入'), open=[], type='信息未传递')


def kept_short(n=2, usage=(50000, 52000, 54000), ask='查一下库存，结果用英文回答。'):
    """A run whose export kept only the end of each input, as real exports do: every call is recorded to have read
    far more than is written down. The first call still holds the request; the later ones only the last return."""
    t = plain_trace(n)
    t['nodes'][0]['input'] = ask
    models = [x for x in t['nodes'] if x['kind'] == 'model']
    models[0]['input'] = [dict(role='user', content=ask)]
    for m, size in zip(models, usage):
        m['usage'] = dict(input=size, output=20)
    for m in models[1:]:
        m['input'] = m['input'][-1:]
    return t


def stale_lookup():
    """The call was right and what came back was not: the knowledge base returned last year's rule, and the answer repeats it."""
    rule = '回答制度问题前先用 kb_search 检索，再照检索到的制度回答。'
    ask, old = '今年的年假最多可以结转几天？', '《休假制度（2025 年版）》第 12 条：年假最多可结转 5 天。'
    talk = [dict(role='system', content=rule), dict(role='user', content=ask)]
    return dict(trace_id='stale', nodes=[
        dict(id='r', kind='root', input=ask, output='年假最多可结转 5 天。'),
        dict(id='m0', kind='model', parent_id='r', input=list(talk), output=dict(tool_calls=[dict(id='k1', name='kb_search', arguments=dict(query='年假 结转 天数'))]), calls=['k1'],
             usage=dict(input=60, output=14)),
        dict(id='t0', kind='retriever', name='kb_search', parent_id='r', call_id='k1', input=dict(query='年假 结转 天数'), output=old),
        dict(id='z', kind='model', parent_id='r', input=talk + [dict(role='tool', tool_call_id='k1', content=old)], output='年假最多可结转 5 天。', usage=dict(input=110, output=16))])


STALE = dict(
    symptom=dict(evidence={'ask': dict(node='N1', path='/input', excerpt='今年的年假最多可以结转几天？'), 'reply': dict(node='N4', path='/output', excerpt='年假最多可结转 5 天。'),
                           'old': dict(node='N3', path='/output', excerpt='《休假制度（2025 年版）》第 12 条：年假最多可结转 5 天。', note='检索返回 2025 年版制度')},
                 goal='了解今年年假最多可以结转几天', goal_refs=['ask'], unclear=[], result='未达成', needs=[dict(text='给出现行制度规定的结转天数', state='未满足', refs=['old'])],
                 problems=[dict(symptom='助手答复年假最多可结转 5 天，依据的是 2025 年版的旧制度', refs=['reply', 'old'])], signs=[],
                 steps=[dict(nodes=['N2', 'N3'], did='检索休假制度', got='知识库返回 2025 年版制度'), dict(nodes=['N4'], did='生成最终答复', got='按检索到的制度答复 5 天')]),
    locate=dict(evidence={'call': dict(node='N2', path='/output/tool_calls/0/arguments/query', excerpt='年假 结转 天数')},
                path=[dict(node='N4', role='错误传导', why='助手按检索到的制度如实转述', refs=['reply']),
                      dict(node='N2', role='错误起点', why='助手发出的检索词没有问题，知识库返回的却是 2025 年版的旧制度', refs=['old', 'call'])],
                candidate='N2', reason='错误的天数最早出现在这次检索的返回中'),
    cause=dict(evidence={'q': dict(node='N2', path='/input/1/content', excerpt='今年的年假最多可以结转几天？'), 'rule': dict(node='N2', path='/input/0/content', excerpt='回答制度问题前先用 kb_search 检索')},
               headline='用户询问今年的年假结转天数，知识库返回的是旧制度，助手据此答复 5 天', had=dict(answer='在', refs=['q']), told=dict(answer='有', refs=['rule']),
               misled=dict(answer='没有', refs=[]), why='检索制度时，助手发出的检索词与用户的问题一致，知识库返回的却是 2025 年版制度', locus='数据来源',
               fix=dict(where='知识库中的休假制度文档', change='下线 2025 年版制度，或在检索结果中标明版本'), open=[], type='工具执行错误'))


def stock(rec, result='已达成', state='已满足', problems=(), **more):
    """Stage one for the stock example, in which nothing went wrong unless told otherwise.
    What the program saw is answered as unrelated, and a record with a problem gets a line for every step."""
    d = dict(evidence={'ask': dict(node='N1', path='/input', excerpt=rec.fact['asks'][0][:6]), 'got': dict(node='N3', path='/output', excerpt='库存还有 5 件')},
             goal='知道库存还有多少', goal_refs=['ask'],
             unclear=[dict(term=q['term'], reading='问的是某一个仓库', outcome='结论不变', because='返回只有一个总数') for q in rec.fact['context']['questions']],
             result=result, needs=[dict(text='给出库存数量', state=state, refs=['got'])],
             problems=[dict(symptom=p, refs=['got']) for p in problems],
             signs=[dict(id=s['id'], related=False, why='例行的报错，后面的结果没有受它影响') for s in rec.fact['signs']])
    if problems and not rec.fact['big']:
        d['steps'] = [dict(nodes=t, did='查库存或写答复', got='拿到库存数或写出答复') for t in rec.turns]
    d.update(more)
    return d


class Flow(Case):
    def example(self):
        """The order example up to the step it was traced back to."""
        run = self.run_of()
        rec = stages.Record(run)
        sym, proof, errors, _ = stages.check_symptom(rec, load('symptom'))
        self.assertEqual(errors, [])
        loc, proof, errors, _ = stages.check_locate(rec, load('locate'), proof)
        self.assertEqual(errors, [])
        return run, rec, sym, loc, proof

    def locked(self, turn=0, how='单次定位', reach=None):
        return dict(turn=turn, range=reach, how=how)

    def whole(self, rec, sym, loc, cause, proof, lock=None, **more):
        """Everything the report shows for a record with one problem."""
        got = dict(locate={1: loc}, lock={1: lock or self.locked(loc['turn'])}, cause={1: cause}, decision={}, **more)
        return stages.conclude(rec, sym, got, proof)

    def through(self, run, *names):
        """Hand the example's files in, in order."""
        for name in names:
            rca.keep(run, name, load(name.split('-')[0]))


class Symptom(Flow):
    """Stage one: what the user wanted, what came of it, and what is not right."""

    def test_the_example_goes_on_to_the_search(self):
        sym, _, errors, _ = stages.check_symptom(stages.Record(self.run_of()), load('symptom'))
        self.assertEqual((errors, sym['path'], len(sym['problems']), len(sym['steps'])), ([], 'search', 1, 2))

    def test_the_outcome_has_to_fit_the_needs(self):
        rec = stages.Record(self.run_of())
        check = lambda change: reasons(stages.check_symptom(rec, changed(load('symptom'), change)))
        self.assertIn('不能写“已达成”', check(lambda d: d.update(result='已达成'))['/result'])
        self.assertIn('部分达成', check(lambda d: d['needs'][0].update(state='部分满足'))['/result'])
        # A need nobody could check is no proof that it was met.
        self.assertIn('写“无法判断”', check(lambda d: (d.update(result='已达成', problems=[]), d['needs'][0].update(state='无法核实', refs=[])))['/result'])

    def test_what_fell_short_is_written_down(self):
        rec = stages.Record(self.run_of())
        self.assertIn('至少写出一处问题', reasons(stages.check_symptom(rec, changed(load('symptom'), lambda d: d.update(problems=[]))))['/problems'])
        four = changed(load('symptom'), lambda d: d.update(problems=d['problems'] * 4))
        self.assertIn('最多 3 项', reasons(stages.check_symptom(rec, four))['/problems'])

    def test_a_quote_has_to_stand_in_the_record(self):
        rec = stages.Record(self.run_of())
        check = lambda change: reasons(stages.check_symptom(rec, changed(load('symptom'), change)))
        bad = check(lambda d: d['evidence']['receipt'].update(excerpt='订单 18 已签收'))
        self.assertIn('原文里找不到', bad['/evidence/receipt/excerpt'])
        self.assertIn('没有这条证据', bad['/needs/0/refs'])
        self.assertIn('没有这个节点', check(lambda d: d['evidence']['reply'].update(node='N9'))['/evidence/reply/node'])
        self.assertIn('没有这个字段', check(lambda d: d.update(external=dict(blocked=False)))['/external'])
        self.assertIn('保留给第二次定位和复核', check(lambda d: d['evidence'].update(r_reply=d['evidence']['reply']))['/evidence/r_reply'])

    def test_a_not_on_the_line_above_does_not_turn_the_quote_round(self):
        """A heading that ends in "无需跳转" stands above the sentence that is quoted. Only a "not" in the same line counts."""
        t = plain_trace()
        t['nodes'][2]['output'] = '首页，无需跳转\n展示来源和库存数量\n这次没有查到库存数量'
        rec = stages.Record(self.run_of(t))
        d = stock(rec, '未达成', '未满足', ['库存没有查到'])
        d['evidence']['got'] = dict(node='N3', path='/output', excerpt='展示来源和库存数量')
        self.assertEqual(reasons(stages.check_symptom(rec, d)), {})
        d['evidence']['got']['excerpt'] = '查到库存数量'
        self.assertIn('意思会反过来', reasons(stages.check_symptom(rec, d))['/evidence/got/excerpt'])

    def test_a_short_record_is_written_out_step_by_step(self):
        rec = stages.Record(self.run_of())
        self.assertIn('N4', reasons(stages.check_symptom(rec, changed(load('symptom'), lambda d: d['steps'].pop())))['/steps'])
        self.assertIn('/steps/0/nodes', reasons(stages.check_symptom(rec, changed(load('symptom'), lambda d: d['steps'][0].update(nodes=['N2', ['N3']])))))
        # In a long record the analyst writes the steps that matter, and the program fills in the rest.
        rec = stages.Record(self.run_of(plain_trace(41), name='long'))
        d = stock(rec, '未达成', '未满足', ['库存没有查到'], steps=[dict(nodes=['N2', 'N3'], did='第一次查库存', got='库存还有 5 件')])
        sym, proof, errors, _ = stages.check_symptom(rec, d)
        self.assertEqual(errors, [])
        steps = stages.conclude(rec, sym, dict(locate={}, lock={}, cause={}, decision={}), proof)['steps']
        self.assertEqual((len(steps), steps[0]['did'], steps[1]['auto']), (42, '第一次查库存', True))

    def test_a_word_nobody_took_up_is_a_hint_and_not_a_question(self):
        """PPT, Excel and the like stand in most requests. The program points at them only when nothing else in the record uses the word."""
        t = plain_trace()
        t['nodes'][0]['input'] = t['nodes'][1]['input'][0]['content'] = t['nodes'][3]['input'][0]['content'] = '把库存做成 PPT。'
        context = read(self.run_of(t) / 'facts.json')['context']
        self.assertNotIn('PPT', ' '.join(q['term'] + q['ask'] for q in context['questions']))
        self.assertIn('“PPT”', context['notes'][0])
        t['nodes'][1]['output'] = '先查库存，再做 PPT'
        self.assertEqual(read(self.run_of(t, name='echoed') / 'facts.json')['context']['notes'], [])

    def test_a_session_given_whole_is_not_missing_its_earlier_rounds(self):
        talk = session_of('查一下库存。', '再查一次。')
        talk['traces'][0]['nodes'][1]['output'] = '先查库存，结果存进 stock.xlsx'   # a name of the assistant's own, in the first round
        run = self.run_of(talk)
        context = read(run / 'facts.json')['context']
        self.assertEqual((self.info['context'], context['state'], context['questions']), ('whole_session', 'whole_session', []))
        rec = stages.Record(run)
        sym, proof, errors, _ = stages.check_symptom(rec, stock(rec))
        self.assertEqual(errors, [])
        self.assertEqual(stages.conclude(rec, sym, {}, proof)['waiting'], [])

    def test_nothing_wrong_ends_here_and_the_chain_is_written_by_the_program(self):
        rec = stages.Record(self.run_of(plain_trace(2)))
        sym, proof, errors, _ = stages.check_symptom(rec, stock(rec))
        self.assertEqual((errors, sym['path']), ([], 'clean'))
        core = stages.conclude(rec, sym, {}, proof)
        self.assertEqual((core['problems'], len(core['steps'])), ([], 3))
        self.assertTrue(all(s['auto'] and s['did'] for s in core['steps']))

    def test_a_next_message_nobody_quoted_is_pointed_out_before_a_record_is_called_fine(self):
        """Once a record is called fine nobody looks at it again. What the user said next is the one view from outside."""
        later = self.dir / 'later.json'
        later.write_text(json.dumps(dict(read(REF / 'example-previous.json'), trace_id='demo-order-3')).replace('T09:', 'T10:'), encoding='utf8')
        rec = stages.Record(self.run_of(following=later))
        self.assertEqual(rec.fact['following']['key'], 'L1')
        fine = changed(load('symptom'), lambda d: (d.update(result='已达成', problems=[]), d['needs'][0].update(state='已满足')))
        result = stages.check_symptom(rec, fine)
        self.assertEqual(result[2], [])
        self.assertIn('记录带有用户的下一条消息（L1N1）', warned(result))
        quoted = changed(fine, lambda d: d['evidence'].update(then=dict(node='L1N1', path='/input', excerpt='帮我查一下订单 81 到哪了。')))
        self.assertNotIn('下一条消息', warned(stages.check_symptom(rec, quoted)))
        # With a problem to trace the review looks at the next message, and without a next message there is nothing to look at.
        self.assertNotIn('下一条消息', warned(stages.check_symptom(rec, load('symptom'))))
        self.assertNotIn('下一条消息', warned(stages.check_symptom(stages.Record(self.run_of(name='alone')), fine)))

    def test_every_question_of_the_program_gets_an_answer(self):
        rec = stages.Record(self.run_of(plain_trace()))
        self.assertTrue(rec.fact['context']['questions'])
        self.assertIn('须回答', reasons(stages.check_symptom(rec, stock(rec, unclear=[])))['/unclear'])

    def test_what_the_program_saw_is_answered_before_anything_else(self):
        rec = stages.Record(self.run_of(plain_trace(3)))
        sign = rec.fact['signs'][0]['id']
        self.assertIn(sign, reasons(stages.check_symptom(rec, stock(rec, signs=[])))['/signs'])
        # Related to what the user got, and yet nothing to trace: that does not go together.
        related = [dict(id=sign, related=True, why='重复查询拖慢了答复')]
        self.assertIn('不能就此结束', reasons(stages.check_symptom(rec, stock(rec, signs=related)))['/signs/0/related'])
        sym, _, errors, _ = stages.check_symptom(rec, stock(rec))
        self.assertEqual((errors, sym['path'], len(sym['signs'])), ([], 'clean', 1))
        sym, _, errors, _ = stages.check_symptom(rec, stock(rec, '未达成', '未满足', ['库存没有查到'], signs=related, hide=None))
        self.assertEqual((errors, sym['path'], sym['signs'][0]['related']), ([], 'search', True))


    def test_a_round_that_was_stopped_before_anything_went_wrong_has_nothing_to_trace(self):
        """The user may stop a round before the assistant has done anything. The goal was not reached, and no step is to blame:
        a problem made up to get past the check would be traced to a cause made up as well."""
        t = plain_trace()
        t['nodes'][0].update(status='aborted', output=None)
        rec = stages.Record(self.run_of(t))
        answered = [dict(id=g['id'], related=False, why='用户主动中止，中止之前的步骤没有出错') for g in rec.fact['signs']]
        sym, _, errors, _ = stages.check_symptom(rec, stock(rec, '中途中断', '无法核实', signs=answered))
        self.assertEqual((errors, sym['problems'], sym['path']), ([], [], 'clean'))
        # A goal that was missed while the run went on to its end still needs its problem.
        for result, state in (('未达成', '未满足'), ('部分达成', '部分满足')):
            self.assertIn('至少写出一处问题', reasons(stages.check_symptom(rec, stock(rec, result, state, signs=answered)))['/problems'])


class Locate(Flow):
    """Stage two: from a problem backwards to the step where it began."""

    def test_the_way_goes_backwards_to_the_earliest_origin(self):
        _, rec, sym, _, proof = self.example()
        check = lambda change: reasons(stages.check_locate(rec, changed(load('locate'), change), proof))
        self.assertIn('每一行都要比上一行更早', check(lambda d: d['path'].reverse())['/path/1/node'])
        self.assertIn('最早的“错误起点”', check(lambda d: d.update(candidate='N4'))['/candidate'])
        self.assertIn('候选步骤应留空', check(lambda d: d['path'][1].update(role='正常'))['/candidate'])
        self.assertIn('该步骤本身', check(lambda d: d['path'][0].update(refs=['sent']))['/path/0/refs'])
        self.assertIn('仅作背景', check(lambda d: d['path'][1].update(node='P1N2'))['/path/1/node'])
        nowhere = changed(load('locate'), lambda d: (d['path'][1].update(role='错误传导'), d.update(candidate=None, reason='无法确认编号是哪一步填错的')))
        loc, _, errors, _ = stages.check_locate(rec, nowhere, proof)
        self.assertEqual((errors, loc['turn']), ([], None))

    def test_what_a_call_was_given_is_not_what_the_step_did(self):
        _, rec, _, _, proof = self.example()
        d = changed(load('locate'), lambda d: (d['evidence'].update(rule=dict(node='N2', path='/input/0/content', excerpt='按用户给的订单号查询')), d['path'][1].update(refs=['rule'])))
        self.assertIn('该步骤本身', reasons(stages.check_locate(rec, d, proof))['/path/1/refs'])

    def test_it_looks_one_step_further_back(self):
        rec = stages.Record(self.run_of(plain_trace(2)))
        _, proof, errors, _ = stages.check_symptom(rec, stock(rec, '未达成', '未满足', ['库存没有查到']))
        self.assertEqual(errors, [])
        b = dict(evidence={'end': dict(node='N6', path='/output', excerpt='库存是 5。'), 'two': dict(node='N5', path='/output', excerpt='库存还有 5 件')},
                 path=[dict(node='N6', role='错误传导', why='照着前面的结果写', refs=['end']), dict(node='N4', role='错误起点', why='第二次查询多余', refs=['two'])],
                 candidate='N4', reason='第二次查询没有必要')
        self.assertIn('再往前回溯至少一步', reasons(stages.check_locate(rec, b, proof))['/path'])
        b['path'].append(dict(node='N2', role='本可拦截', why='第一次查询正常返回', refs=['got']))
        self.assertIn('角色只能是“正常”', reasons(stages.check_locate(rec, b, proof))['/path/2/role'])
        b['path'][2]['role'] = '正常'
        self.assertEqual(reasons(stages.check_locate(rec, b, proof)), {})
        # Where the problem shows is where the way back usually begins. Elsewhere is allowed, and pointed out.
        late = changed(b, lambda d: d['path'].pop(0))
        result = stages.check_locate(rec, late, proof, {2})
        self.assertEqual(result[2], [])
        self.assertIn('问题暴露的步骤', warned(result))


    def test_two_rows_inside_one_merged_step_are_pointed_out(self):
        """The report numbers the steps as stage one wrote them. Two rows of the way back in one of them would read as the same step twice."""
        _, rec, sym, _, proof = self.example()
        self.assertEqual(warned(stages.check_locate(rec, load('locate'), proof, steps=sym['steps'])), '')
        one = changed(load('symptom'), lambda d: d.update(steps=[dict(nodes=['N2', 'N3', 'N4'], did='查询订单并答复', got='返回订单 81 已签收，告知用户订单 18 已签收')]))
        merged, proof, errors, _ = stages.check_symptom(rec, one)
        self.assertEqual((errors, len(merged['steps'])), ([], 1))
        result = stages.check_locate(rec, load('locate'), proof, steps=merged['steps'])
        self.assertEqual(result[2], [])
        self.assertIn('N2、N4 在 symptom 的 steps 中被合并为同一个步骤', warned(result))


class Twice(Flow):
    """A long record is looked at a second time, in another way, and the two are compared."""

    def late(self):
        """A second look that stops one step too late."""
        return dict(evidence={'reply': dict(node='N4', path='/output', excerpt='订单 18 也已经签收。')},
                    finds=[dict(problem=1, candidate='N4', reason='答复里的订单号和返回对不上', refs=['reply'])])

    def test_the_second_look_names_a_step_for_every_problem(self):
        _, rec, _, loc, _ = self.example()
        second, _, errors, _ = stages.check_second(rec, self.late(), 1)
        self.assertEqual((errors, second['finds'][0]['turn']), ([], 1))
        self.assertIn('每处问题一行', reasons(stages.check_second(rec, changed(self.late(), lambda d: d['finds'][0].update(problem=2)), 1))['/finds/0/problem'])
        self.assertIn('候选步骤', reasons(stages.check_second(rec, changed(self.late(), lambda d: d['evidence']['reply'].update(node='N1')), 1))['/finds/0/refs'])
        same, _, _, _ = stages.check_second(rec, changed(self.late(), lambda d: (d['evidence'].update(sent=dict(node='N2', path='/output/tool_calls/0/arguments/order', excerpt='81')),
                                                                         d['finds'][0].update(candidate='N2', refs=['sent']))), 1)
        self.assertEqual(stages.compare(loc, same['finds'][0])['how'], '两次定位一致')

    def test_disagreement_is_settled_between_the_two_candidates_only(self):
        _, rec, _, loc, proof = self.example()
        second, extra, _, _ = stages.check_second(rec, self.late(), 1)
        cmp = stages.compare(loc, second['finds'][0])
        self.assertEqual((cmp['agree'], cmp['a'], cmp['b']), (False, 0, 1))
        self.assertIn('N2', stages.side_by_side(rec, loc, second['finds'][0]))
        known = {**proof, **extra}
        pick = dict(evidence={}, step='N2', why='写答复的那一步只是照着返回写，编号是查询那一步填错的', refs=['sent'], rejected=[])
        self.assertIn('排除理由', reasons(stages.check_decision(rec, pick, cmp, known))['/rejected'])
        pick['rejected'] = [dict(node='N4', why='它读到的返回已经是订单 81 的', refs=['s_reply'])]
        d, _, errors, _ = stages.check_decision(rec, pick, cmp, known)
        self.assertEqual((errors, d['turn'], d['how']), ([], 0, '裁决'))
        third = reasons(stages.check_decision(rec, changed(pick, lambda x: x.update(step='N3', refs=[])), dict(cmp, a=1), known))['/step']
        self.assertIn('只能从两次定位给出的候选步骤中选择', third)
        self.assertIn('重新提交该问题的 locate', third)      # a third step is no dead end: the search is handed in again

    def test_a_long_record_waits_for_the_second_look(self):
        run = self.run_of(plain_trace(41))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec, '未达成', '未满足', ['库存没有查到']))
        first = dict(evidence={'end': dict(node='N84', path='/output', excerpt='库存是 5。'), 'last': dict(node='N83', path='/output', excerpt='库存还有 5 件')},
                     path=[dict(node='N84', role='错误起点', why='答复写错了数', refs=['end']), dict(node='N82', role='正常', why='查询正常返回', refs=['last'])],
                     candidate='N84', reason='前面的查询都正常')
        rca.keep(run, 'locate-1', first)
        rec, got, _ = rca.progress(run)
        self.assertEqual(got['lock'], {})
        self.assertIn('第二次定位的子代理', rca.following(run, rec, got))
        rca.drafts(run, rec, got)
        brief = (run / 'brief-second.md').read_text(encoding='utf8')
        self.assertIn('库存没有查到', brief)
        self.assertIn('40 次模型调用', brief)
        self.assertNotIn('{', brief)
        self.assertNotIn('答复写错了数', brief)          # what the first look found stays out of the second one's sight
        rca.keep(run, 'second', dict(evidence={'end': dict(node='N84', path='/output', excerpt='库存是 5。')}, finds=[dict(problem=1, candidate='N84', reason='只有答复这一步和返回对不上', refs=['end'])]))
        rec, got, _ = rca.progress(run)
        self.assertEqual(got['lock'][1], dict(turn=41, range=None, how='两次定位一致'))
        rca.keep(run, 'second', dict(evidence={'two': dict(node='N83', path='/output', excerpt='库存还有 5 件')}, finds=[dict(problem=1, candidate='N82', reason='最后一次查询没有必要', refs=['two'])]))
        rec, got, _ = rca.progress(run)
        self.assertEqual((got['lock'], got['compare'][1]['agree']), ({}, False))
        self.assertIn('decide', rca.following(run, rec, got))

    def test_without_a_second_look_the_search_stands_on_one_and_says_so(self):
        run = self.run_of(plain_trace(41))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec, '未达成', '未满足', ['库存没有查到']))
        rca.keep(run, 'locate-1', dict(evidence={'end': dict(node='N84', path='/output', excerpt='库存是 5。'), 'last': dict(node='N83', path='/output', excerpt='库存还有 5 件')},
                                       path=[dict(node='N84', role='错误起点', why='答复写错了数', refs=['end']), dict(node='N82', role='正常', why='查询正常返回', refs=['last'])],
                                       candidate='N84', reason='前面的查询都正常'))
        rec, got, _ = rca.progress(run)
        self.assertIn('--skip', rca.following(run, rec, got))
        rca.keep(run, 'second', dict(skipped='这个环境开不了子代理'))
        rec, got, proof = rca.progress(run)
        self.assertEqual(got['lock'][1], dict(turn=41, range=None, how='仅单次定位'))
        cause = dict(evidence={}, headline='答复里的库存数写错了', had=dict(answer='无法确认', refs=[]), told=dict(answer='无法确认', refs=[]), misled=dict(answer='无法确认', refs=[]),
                     why='写答复的这一步拿到的返回是 5 件', locus='无法判定', missing='这一步完整的输入', type='结果误读')
        rca.keep(run, 'cause-1', cause)
        core = rca.final(run)
        self.assertEqual((core['problems'][0]['tier'], core['second_skipped']), ('仅定位到步骤', '这个环境开不了子代理'))
        self.assertIn('本次只完成一次', ' '.join(core['waiting']))
        from report import deliver
        out = self.dir / 'long.html'
        deliver(run, core, out)
        html = out.read_text(encoding='utf8')
        self.assertIn('记录较长，按流程应定位两次，本次只完成一次', html)
        self.assertIn('本次未进行，原因：这个环境开不了子代理', html)


class Cause(Flow):
    """Stage three: why the step went wrong. What is said about its input is looked up there."""

    def test_the_example_ends_in_a_cause_with_grounds(self):
        _, rec, sym, loc, proof = self.example()
        cause, proof, errors, warnings = stages.check_cause(rec, load('cause'), self.locked(), proof)
        self.assertEqual((errors, warnings), ([], []))
        self.assertEqual((cause['tier'], cause['facts']['had_in_view'], cause['facts']['told_in_view'], cause['type_id']), ('根因已定位', True, True, 'parameter_error'))
        core = self.whole(rec, sym, loc, cause, proof)
        p = core['problems'][0]
        self.assertEqual((p['root']['step'], [c['step'] for c in p['chain']], core['steps'][0]['roles'], core['steps'][1]['roles']), (1, [1, 2], ['根因'], ['本可拦截']))
        self.assertEqual((p['chain'][0]['should'], core['waiting']), ('按用户本轮提供的订单号 18 查询', []))

    def test_what_is_said_to_be_in_the_input_has_to_be_there(self):
        _, rec, _, _, proof = self.example()
        check = lambda change: reasons(stages.check_cause(rec, changed(load('cause'), change), self.locked(), proof))
        # The return of the step's own call came after the model had chosen. The refusal says where a wrong return goes instead.
        own = check(lambda d: d['had'].update(refs=['receipt']))['/had/refs']
        self.assertIn('它发起的调用（N3）', own)
        self.assertIn('在 why 中写明返回错在哪里', own)
        self.assertIn('had 不能答“不在”', check(lambda d: d.update(had=dict(answer='不在', refs=[], words=['18']), locus='无法判定', missing='完整的输入'))['/had/words'])
        self.assertIn('/told/refs', check(lambda d: d['told'].update(refs=['reply'])))
        # What misled a step stood in front of it. The final answer was written two steps later.
        self.assertIn('不在 N2 的输入记录中', check(lambda d: d.update(misled=dict(answer='有', what='答复里说订单 18 也已经签收', refs=['reply']), locus='工具'))['/misled/refs'])

    def test_the_place_to_fix_cannot_contradict_the_three_answers(self):
        _, rec, _, _, proof = self.example()
        check = lambda change: reasons(stages.check_cause(rec, changed(load('cause'), change), self.locked(), proof))
        self.assertIn('须同时满足', check(lambda d: d['told'].update(answer='无法确认', refs=[]))['/locus'])
        self.assertIn('此前出现过', check(lambda d: d.update(locus='上下文'))['/locus'])
        self.assertIn('没有”或“含糊或冲突', check(lambda d: d.update(locus='指令'))['/locus'])
        self.assertIn('/missing', check(lambda d: d.update(locus='无法判定')))

    def test_a_step_alone_is_no_cause(self):
        """With nothing known about why, the report must not read as settled."""
        _, rec, _, _, proof = self.example()
        blank = dict(load('cause'), had=dict(answer='无法确认', refs=[]), told=dict(answer='无法确认', refs=[]), misled=dict(answer='无法确认', refs=[]), locus='无法判定', missing='这一步完整的输入')
        cause, _, errors, _ = stages.check_cause(rec, blank, self.locked(), proof)
        self.assertEqual((errors, cause['tier']), ([], '仅定位到步骤'))
        open_end = dict(evidence={}, headline='答复里的订单号对不上，查不出是哪一步填错的', why='', locus='无法判定', fix=None, open=None, missing='每次模型调用的完整输入', type='')
        cause, _, errors, _ = stages.check_cause(rec, open_end, self.locked(None), proof)
        self.assertEqual((errors, cause['tier'], cause['had']), ([], '未能定位', None))
        self.assertEqual(stages.check_cause(rec, open_end, self.locked(None, reach=[0, 1]), proof)[0]['tier'], '仅定位到区间')
        # No step did wrong; a check is missing between them.
        flow = dict(open_end, locus='流程', missing='', why='查询和答复之间没有任何一步核对订单号', fix=dict(where='查询和答复之间', change='加一步由程序比对订单号'), type='缺少验证')
        cause, _, errors, _ = stages.check_cause(rec, flow, self.locked(None), proof)
        self.assertEqual((errors, cause['tier']), ([], '流程缺少校验'))
        self.assertIn('/why', reasons(stages.check_cause(rec, dict(flow, why=''), self.locked(None), proof)))
        self.assertIn('/type', reasons(stages.check_cause(rec, dict(open_end, type=['参数错误']), self.locked(None), proof)))

    def test_outside_without_a_failure_the_program_saw_is_passed_on_and_shown(self):
        """The program knows some ways a return says it failed, not all. What it did not recognise it says, here and in the report."""
        _, rec, sym, loc, proof = self.example()
        result = stages.check_cause(rec, changed(load('cause'), lambda d: d.update(locus='外部环境')), self.locked(), proof)
        self.assertEqual(result[2], [])
        self.assertIn('未在该步检测到报错', warned(result))
        self.assertIn('判定问题出在外部环境，依据的是分析者对返回内容的解读', ' '.join(self.whole(rec, sym, loc, result[0], result[1])['waiting']))
        t = plain_trace()
        t['nodes'][2].update(output='HTTP 503 Service Unavailable', status='error')
        rec = stages.Record(self.run_of(t, name='down'))
        cause, _, errors, warnings = stages.check_cause(rec, dict(lost(['英文'], '外部环境'), had=dict(answer='无法确认', refs=[]), type='工具执行错误'), self.locked(), {})
        self.assertEqual((errors, warnings, cause['facts']['failure_seen']), ([], [], 'status'))

    def forgot(self, counted):
        """The request asks for English; the call that writes the answer is recorded without the request."""
        t = plain_trace()
        t['nodes'][0]['input'] = t['nodes'][1]['input'][0]['content'] = '查一下库存，结果用英文回答。'
        t['nodes'][3]['input'] = [m for m in t['nodes'][3]['input'] if m['role'] != 'user']
        for m in (t['nodes'][1], t['nodes'][3]) if counted else ():
            m['usage'] = dict(input=40, output=10)
        return t

    def test_lost_context_is_shown_by_counting_the_words(self):
        """The token counts say the recorded input is all the step read. What is not in it was not read."""
        rec = stages.Record(self.run_of(self.forgot(True)))
        self.assertEqual((rec.input_state(1), rec.sure(1)), ('full', True))
        c, _, errors, warnings = stages.check_cause(rec, lost(['英文']), self.locked(1), {})
        self.assertEqual((errors, warnings, c['facts']['seen_earlier'], c['facts']['absent']), ([], [], True, 'counted'))
        self.assertIn('须同时满足', reasons(stages.check_cause(rec, lost(['英文'], '模型'), self.locked(1), {}))['/locus'])
        self.assertIn('此前出现过', reasons(stages.check_cause(rec, lost(['法文']), self.locked(1), {}))['/locus'])
        said = dict(lost([], '无法判定'), had=dict(answer='在', refs=['ask']), evidence=dict(ask=Partial.ask), missing='这一步完整的输入')
        self.assertIn('不在 N4 的输入记录中', reasons(stages.check_cause(rec, said, self.locked(1), {}))['/had/refs'])

    def test_without_a_token_count_what_the_record_lacks_is_said_and_not_refused(self):
        """An input recorded without a token count may be all the step read, or only the end of it. The program cannot
        tell which, so it neither refuses on it nor vouches for it."""
        run = self.run_of(self.forgot(False))
        rec = stages.Record(run)
        self.assertEqual((rec.input_state(1), rec.whole(1), rec.sure(1)), ('unknown', True, False))
        # Said to be missing: taken as the analyst says, and marked as looked up in the record, not as certain.
        c, _, errors, warnings = stages.check_cause(rec, lost(['英文']), self.locked(1), {})
        self.assertEqual((errors, warnings, c['facts']['seen_earlier'], c['facts']['absent']), ([], [], True, 'recorded'))
        # Said to have been read, quoted from the request: pointed out and shown to the reader, not refused.
        said = dict(lost([], '无法判定'), had=dict(answer='在', refs=['ask']), evidence=dict(ask=Partial.ask), missing='这一步完整的输入')
        result = stages.check_cause(rec, said, self.locked(1), {})
        self.assertEqual((result[2], result[0]['facts']['had_in_view'], len(result[0]['facts']['doubts'])), ([], None, 1))
        self.assertIn('N4 的输入记录中没有这段原文；该步缺少 token 用量数据', warned(result))
        # Words that stand nowhere before the step give "lost on the way" no ground. Still an inference here, so it is said.
        result = stages.check_cause(rec, lost(['法文']), self.locked(1), {})
        self.assertEqual(result[2], [])
        self.assertIn('此前出现过', warned(result))
        # What stands in the recorded input is there, count or no count.
        self.assertIn('had 不能答“不在”', reasons(stages.check_cause(rec, lost(['库存还有']), self.locked(1), {}))['/had/words'])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            reader.where(run, '英文', lambda h, found: rec.view(rec.turn[h], '英文', found))
        self.assertIn('第 2 次 N4：记录的输入中没有（缺少 token 用量数据', out.getvalue())

    def test_what_an_earlier_call_read_counts_as_having_been_there(self):
        """A memory the harness puts into the input stands in no step's output. The calls before read it, this one did not."""
        t = plain_trace(2)
        for i in (1, 3):
            t['nodes'][i]['input'].insert(0, dict(role='system', content='用户偏好（来自记忆）：答复一律用英文。'))
        rec = stages.Record(self.run_of(t))
        self.assertEqual(reader.occurrences(rec.nodes, rec.fact, '一律用英文')['places'], [])
        c, _, errors, _ = stages.check_cause(rec, lost(['一律用英文']), self.locked(2), {})
        self.assertEqual((errors, c['facts']['seen_earlier']), ([], True))

    def test_words_said_only_afterwards_were_not_lost(self):
        """The user adds a wish after the step has acted, in the same round or in the next one. The step never had it to lose."""
        t = plain_trace()
        t['nodes'].insert(3, dict(id='u', kind='user', parent_id='r', input='结果用英文回答。'))
        t['nodes'][4]['input'].append(dict(role='user', content='结果用英文回答。'))
        rec = stages.Record(self.run_of(t))
        self.assertEqual(rec.now['N4']['kind'], 'user')
        self.assertIn('最早出现于 N4，晚于该步骤', reasons(stages.check_cause(rec, lost(['英文']), self.locked(0), {}))['/locus'])
        rec = stages.Record(self.run_of(session_of('查一下库存。', '再查一次，结果用英文回答。'), name='two'))
        self.assertEqual(rec.fact['turns'], [['N2', 'N3'], ['N4'], ['N6', 'N7'], ['N8']])
        self.assertIn('最早出现于 N5，晚于该步骤', reasons(stages.check_cause(rec, lost(['英文']), self.locked(0), {}))['/locus'])
        # The first round's request and its final answer were there for every step of the second round.
        for word in ('查一下库存', '库存是 5'):
            rec.now['N8']['input'] = [dict(role='user', content='再查一次')]
            c, _, errors, _ = stages.check_cause(rec, lost([word]), self.locked(3), {})
            self.assertEqual((errors, c['facts']['seen_earlier']), ([], True))

    def test_a_tool_that_stands_alone_read_its_arguments(self):
        """A tool call the record could not pair with a model call is a step of its own. The count looks at what it was given."""
        t = plain_trace()
        del t['nodes'][2]['call_id']
        t['nodes'][1]['calls'] = []
        rec = stages.Record(self.run_of(t))
        self.assertEqual((rec.fact['turns'], rec.input_state(1)), ([['N2'], ['N3'], ['N4']], 'none'))
        self.assertEqual([s['did'] for s in stages.auto_steps(rec)], ['直接回答', '调用 stock', '直接回答'])
        unclear = lambda words: stages.check_cause(rec, lost(words, '无法判定') | dict(missing='这次调用是谁发的'), self.locked(1), {})
        self.assertIn('had 不能答“不在”', reasons(unclear(['sku']))['/had/words'])
        c, _, errors, _ = unclear(['英文'])
        self.assertEqual((errors, c['facts']['kind'], c['facts']['seen_earlier']), ([], 'tool', False))
        # Arguments that were not recorded: nothing can be counted, and the answer is passed on with that said.
        rec.now['N3']['input'] = None
        self.assertEqual(rec.input_state(1), 'missing')
        result = unclear(['英文'])
        self.assertEqual((result[2], result[0]['facts']['absent']), ([], 'unknown'))
        self.assertIn('程序无法确认', warned(result))

    def test_a_figure_that_stands_nowhere_is_pointed_out_and_shown(self):
        """A count or a difference the analyst worked out stands in no quote. It is not refused; the reader is told."""
        _, rec, sym, loc, proof = self.example()
        result = stages.check_cause(rec, changed(load('cause'), lambda d: d.update(headline='查的是订单 82，却告诉用户订单 18 已签收')), self.locked(), proof)
        self.assertEqual((result[2], result[0]['facts']['figures']), ([], ['82']))
        self.assertIn('82 未出现在已引用的原文中', warned(result))
        self.assertIn('结论中的数字 82', ' '.join(self.whole(rec, sym, loc, result[0], result[1])['waiting']))

    def test_the_type_list_is_the_one_the_owner_approved(self):
        """The type list is settled: 28 types by identifier, each in its group. Nothing is merged, renamed, dropped or added.
        Whoever changes it asks the owner first, and then changes this test with it."""
        approved = dict(记忆='hallucination memory_retrieval_failure over_simplification',
                        反思='outcome_misinterpretation false_success_claim overclaimed causal_misattribution progress_misjudge',
                        规划='misread_request constraint_ignorance insufficient_search missing_test_step inefficient_plan impossible_action',
                        行动='misalignment wrong_target parameter_error faulty_output tool_misuse dangerous_command unreported_finding',
                        系统='tool_execution_error environment_error auth_failure llm_limit',
                        上下文='context_missing context_distortion', 其他='others')
        listed = stages.types()
        self.assertEqual(len(listed), 28)
        self.assertEqual({m: ' '.join(v['id'] for v in listed.values() if v['module'] == m) for m in stages.MODULES}, approved)
        self.assertEqual(len({v['id'] for v in listed.values()}), 28)
        self.assertEqual(listed['其他']['id'], 'others')
        # The page holds what an analysis needs and nothing about where the list came from.
        page = (stages.BASE / 'references/02-types.md').read_text(encoding='utf8')
        for word in ('AgentDebug', 'Agent Insight', 'v10', '出处'):
            self.assertNotIn(word, page)

    def test_the_cause_carries_the_identifier_and_the_module_of_its_type(self):
        _, rec, _, _, proof = self.example()
        cause = stages.check_cause(rec, load('cause'), self.locked(), proof)[0]
        self.assertEqual((cause['type'], cause['type_id'], cause['type_module']), ('参数错误', 'parameter_error', '行动'))

    def test_the_type_is_one_of_the_list_or_said_in_words(self):
        _, rec, _, _, proof = self.example()
        check = lambda change: reasons(stages.check_cause(rec, changed(load('cause'), change), self.locked(), proof))
        self.assertIn('/type', check(lambda d: d.update(type='操作失误')))      # a name of the merged list of twelve is no type any more
        self.assertIn('/type', check(lambda d: d.update(type='parameter_error')))  # the name is filled in, the identifier follows from it
        self.assertEqual(check(lambda d: d.update(type='参数错误')), {})
        self.assertIn('/type_note', check(lambda d: d.update(type='其他')))
        self.assertIn('须从根因步骤开始', check(lambda d: d['chain'].reverse())['/chain'])


    def test_a_return_that_is_wrong_belongs_to_the_step_that_made_the_call(self):
        """The call was right and the return was not. The error first shows in that step, so the search ends there; the three
        questions are still about what the model had read before it called, and the return cannot be quoted in them."""
        rec = stages.Record(self.run_of(stale_lookup(), none_reason='这是会话的第一轮'))
        sym, proof, errors, _ = stages.check_symptom(rec, STALE['symptom'])
        self.assertEqual(errors, [])
        loc, proof, errors, warnings = stages.check_locate(rec, STALE['locate'], proof)
        self.assertEqual((errors, warnings, loc['turn']), ([], [], 0))
        quoted = changed(STALE['cause'], lambda d: d.update(misled=dict(answer='有', what='知识库返回的是旧制度', refs=['old'])))
        refused = reasons(stages.check_cause(rec, quoted, self.locked(), proof))['/misled/refs']
        for words in ('它发起的调用（N3）', '不属于该步的模型输入', '在 why 中写明返回错在哪里', '归属填“工具”或“数据来源”'):
            self.assertIn(words, refused)
        # Answered from what the model had read, the cause passes. Whether the call was right and the return wrong, or the
        # call itself wrong, the program cannot tell: it asks the analyst to look at the arguments once more.
        for locus in ('数据来源', '工具'):
            cause, _, errors, warnings = stages.check_cause(rec, dict(STALE['cause'], locus=locus), self.locked(), proof)
            self.assertEqual((errors, cause['tier'], len(warnings)), ([], '根因已定位', 1))
            self.assertIn('请核对调用的参数与用户的要求是否一致；参数有误时，归属应选“模型”', warnings[0]['reason'])
        # Without a return on record, or with the fault said to lie in what the model had read, the remark is the one it always was.
        bare = {k: v for k, v in proof.items() if k != 'old'}
        self.assertIn('建议引用一条工具或检索的返回作为依据', warned(stages.check_cause(rec, STALE['cause'], self.locked(), bare)))
        missing = dict(STALE['cause'], had=dict(answer='不在', refs=[], words=['2026 年版']))
        self.assertIn('建议引用一条工具或检索的返回作为依据', warned(stages.check_cause(rec, missing, self.locked(), proof)))
        # A return an earlier step got is something this step read, and is quoted in the three answers as before.
        late = changed(STALE['cause'], lambda d: (d['evidence'].update(q=dict(node='N4', path='/input/1/content', excerpt='今年的年假最多可以结转几天？'),
                                                                       rule=dict(node='N4', path='/input/0/content', excerpt='回答制度问题前先用 kb_search 检索')),
                                                  d.update(misled=dict(answer='有', what='知识库返回的是旧制度', refs=['old']))))
        self.assertEqual(stages.check_cause(rec, late, self.locked(1), proof)[2:], ([], []))

    def test_a_doubt_says_whether_the_program_infers_otherwise_or_could_not_check(self):
        """Both reach the reader. Under one heading a reader would take "the program could not look" for "the program disagrees"."""
        _, rec, sym, loc, proof = self.example()
        outside = stages.check_cause(rec, changed(load('cause'), lambda d: d.update(locus='外部环境')), self.locked(), proof)
        waiting = self.whole(rec, sym, loc, outside[0], outside[1])['waiting']
        self.assertTrue(any(w.startswith('程序未在该步检测到报错') for w in waiting), waiting)
        self.assertFalse(any('不一致' in w for w in waiting), waiting)
        # No token count: what the recorded input does not hold may or may not have been read. Nothing is inferred, so nothing differs.
        t = plain_trace(2)
        t['nodes'][0]['input'] = t['nodes'][1]['input'][0]['content'] = '查一下库存，结果用英文回答。'
        for m in (x for x in t['nodes'] if x['kind'] == 'model'):
            m['input'] = [x for x in m['input'] if x['role'] != 'user'] if m is not t['nodes'][1] else m['input']
        rec = stages.Record(self.run_of(t, name='bare'))
        claimed = dict(lost(['英文'], '无法判定'), evidence={'ask': dict(node='N2', path='/input/0/content', excerpt='结果用英文回答')}, had=dict(answer='在', refs=['ask']), missing='这一步完整的输入')
        doubts = stages.check_cause(rec, claimed, self.locked(2), {})[0]['facts']['doubts']
        self.assertEqual(len(doubts), 1)
        self.assertTrue(doubts[0].startswith('程序未能核实：N6 的输入记录中没有这段原文'), doubts)
        # With counts and a cut in between, the program does infer otherwise, and says so.
        rec = stages.Record(self.run_of(kept_short(usage=(50000, 52000, 9000)), name='cut'))
        said = dict(lost(['英文'], '无法判定'), evidence={'ask': dict(node='N1', path='/input', excerpt='结果用英文回答')}, had=dict(answer='在', refs=['ask']), missing='这一步完整的输入')
        doubts = stages.check_cause(rec, said, self.locked(2), {})[0]['facts']['doubts']
        self.assertTrue(doubts[0].startswith('程序推断与分析结论不一致：所引原文出现于 N1，此后上下文在 N6 缩短'), doubts)


class Partial(Flow):
    """Real exports keep a few percent of what a call read. What the step had read is then inferred from the order of
    the conversation and from the token counts. An inference is said, not enforced."""

    ask = dict(node='N1', path='/input', excerpt='结果用英文回答')

    def said_in(self, rec, t):
        return stages.check_cause(rec, dict(lost([], '无法判定'), had=dict(answer='在', refs=['ask']), evidence=dict(ask=self.ask), missing='这一步完整的输入'), self.locked(t), {})

    def test_what_came_in_earlier_and_was_not_cut_was_still_being_read(self):
        rec = stages.Record(self.run_of(kept_short()))
        self.assertEqual(([rec.fact['inputs'][k]['state'] for k in ('N2', 'N4', 'N6')], rec.fact['cuts'], rec.reads(2, '英文')), (['partial'] * 3, [], False))
        result = self.said_in(rec, 2)
        self.assertEqual((result[2], result[3], result[0]['facts']['had_in_view']), ([], [], 'carried'))
        # Said to be gone, with nothing cut in between: the answer stands, and the report shows that the program read it otherwise.
        result = stages.check_cause(rec, lost(['英文']), self.locked(2), {})
        self.assertEqual((result[2], result[0]['facts']['absent']), ([], 'carried'))
        self.assertIn('按对话顺序推断，该信息可能仍在', warned(result))
        self.assertIn('“丢失”属于分析者的判断', warned(result))
        self.assertEqual(len(result[0]['facts']['doubts']), 2)

    def test_after_a_cut_it_may_be_called_lost(self):
        rec = stages.Record(self.run_of(kept_short(usage=(50000, 52000, 9000))))
        self.assertEqual(rec.fact['cuts'], ['N6'])
        cause, _, errors, warnings = stages.check_cause(rec, lost(['英文']), self.locked(2), {})
        self.assertEqual((errors, warnings, cause['facts']['absent'], cause['facts']['cut_at']), ([], [], 'cut', 'N6'))
        result = self.said_in(rec, 2)
        self.assertEqual((result[2], result[0]['facts']['had_in_view']), ([], None))
        self.assertIn('上下文在 N6 缩短', warned(result))

    def test_what_stands_nowhere_before_is_absent_as_far_as_the_record_goes(self):
        rec = stages.Record(self.run_of(kept_short()))
        sym, proof, errors, _ = stages.check_symptom(rec, stock(rec, '未达成', '未满足', ['答复用了中文']))
        self.assertEqual(errors, [])
        cause, proof, errors, _ = stages.check_cause(rec, lost(['法文'], '数据来源'), self.locked(2), proof)
        self.assertEqual((errors, cause['facts']['absent'], cause['facts']['seen_earlier']), ([], 'never', False))
        loc = dict(path=[], turn=2, range=None, reason='')
        self.assertIn('仅依据现有导出记录', ' '.join(self.whole(rec, sym, loc, cause, proof)['waiting']))

    def test_without_token_counts_a_partial_input_proves_nothing(self):
        t = kept_short()
        for m in (x for x in t['nodes'] if x['kind'] == 'model'):
            del m['usage']
        t['nodes'][-1]['input'] = [dict(role='system', content='[3 earlier message(s) omitted]')] + t['nodes'][-1]['input']
        rec = stages.Record(self.run_of(t))
        self.assertEqual(rec.fact['inputs']['N6']['state'], 'omitted')
        result = stages.check_cause(rec, lost(['英文'], '无法判定') | dict(missing='这一步完整的输入'), self.locked(2), {})
        self.assertEqual((result[2], result[0]['facts']['absent']), ([], 'unknown'))
        self.assertIn('程序无法确认', warned(result))

    def test_one_place_that_carried_it_is_enough(self):
        """The request stood in the task from the start. A later return that repeats a word of it and reached the next call
        only in part does not undo that."""
        t = kept_short()
        t['nodes'][4]['output'] = '库存还有 5 件，英文名 stock'       # the second lookup's return
        t['nodes'][5]['input'] = [dict(role='tool', tool_call_id='c1', content='库存还有 5 件')]
        rec = stages.Record(self.run_of(t))
        self.assertEqual(rec.fact['delivery']['N5']['state'], 'partial')
        self.assertEqual((rec.view(2, '英文')['state'], rec.view(2, '英文')['at']), ('carried', 'N2'))

    def test_the_where_command_tells_the_same(self):
        run = self.run_of(kept_short(usage=(50000, 52000, 9000)))
        rec, out = stages.Record(run), io.StringIO()
        with contextlib.redirect_stdout(out):
            reader.where(run, '英文', lambda h, found: rec.view(rec.turn[h], '英文', found))
        for words in ('第 1 次 N2：有', '第 2 次 N4：保留的输入中没有，按对话顺序推断仍可见（由 N2 带入', '第 3 次 N6：保留的输入中没有，上下文在 N6 处缩短过', '最后一次可见：N4'):
            self.assertIn(words, out.getvalue())


class Review(Flow):
    """Somebody who did not write the conclusions checks them against the record."""

    def test_a_verdict_for_every_problem(self):
        _, rec, _, _, _ = self.example()
        review, _, errors, _ = stages.check_review(rec, load('review'), [self.locked()])
        self.assertEqual((errors, review['verdicts'][0]['verdict'], review['missed']), ([], '成立', []))
        check = lambda change: reasons(stages.check_review(rec, changed(load('review'), change), [self.locked(1)]))
        self.assertIn('可选值', check(lambda d: d['verdicts'][0].update(verdict='通过'))['/verdicts/0/verdict'])
        self.assertIn('至少引用 1 条', check(lambda d: d['verdicts'][0].update(verdict='理由不成立', refs=[]))['/verdicts/0/refs'])
        self.assertIn('/verdicts/0/earlier', check(lambda d: d['verdicts'][0].update(verdict='起点应更早')))
        self.assertIn('须早于当前定位的步骤', check(lambda d: d['verdicts'][0].update(verdict='起点应更早', earlier='N4'))['/verdicts/0/earlier'])
        earlier, _, errors, _ = stages.check_review(rec, changed(load('review'), lambda d: d['verdicts'][0].update(verdict='起点应更早', earlier='N2')), [self.locked(1)])
        self.assertEqual((errors, earlier['verdicts'][0]['node']), ([], 'N2'))
        self.assertIn('至少 1 项', check(lambda d: d.update(verdicts=[]))['/verdicts'])

    def test_what_the_review_found_reaches_the_reader(self):
        _, rec, sym, loc, proof = self.example()
        cause, proof, _, _ = stages.check_cause(rec, load('cause'), self.locked(), proof)
        doubt = changed(load('review'), lambda d: (d['verdicts'][0].update(verdict='理由不成立', why='发出去的参数就是 81，不是工具换的'),
                                                d.update(missed=[dict(what='答复没有说明订单 18 其实没查', refs=['args'])])))
        review, found, errors, _ = stages.check_review(rec, doubt, [self.locked()])
        self.assertEqual(errors, [])
        core = self.whole(rec, sym, loc, cause, {**proof, **found}, review=review)
        waiting = ' '.join(core['waiting'])
        self.assertEqual(core['problems'][0]['review']['verdict'], '理由不成立')
        self.assertIn('独立复核有异议（理由不成立）：发出去的参数就是 81', waiting)
        self.assertIn('复核者指出一处未分析到的问题：答复没有说明订单 18 其实没查', waiting)


class Order(Flow):
    """The program keeps the stages in order and says what comes next."""

    def test_each_stage_names_the_next(self):
        run = self.run_of()
        rec, got, _ = rca.progress(run)
        self.assertIn('symptom', rca.following(run, rec, got))
        self.through(run, 'symptom')
        rec, got, _ = rca.progress(run)
        self.assertIn('locate-1.draft.json', rca.following(run, rec, got))
        self.through(run, 'locate-1')
        rec, got, _ = rca.progress(run)
        self.assertEqual(got['lock'][1], dict(turn=0, range=None, how='单次定位'))
        self.assertIn('根因步骤已定为 N2', rca.following(run, rec, got))
        with self.assertRaisesRegex(ValueError, '尚未完成'):
            rca.final(run)
        self.through(run, 'cause-1')
        rec, got, proof = rca.progress(run)
        self.assertIn('brief-review.md', rca.following(run, rec, got))
        self.assertIn(f'"{run}-报告.html"', rca.following(run, rec, got))
        rca.drafts(run, rec, got, proof)
        brief = (run / 'brief-review.md').read_text(encoding='utf8')
        for words in ('根因步骤：N2', '助手仍按上一轮的订单号发起了查询', '`N2 /input/3/content`：那 18 呢？', '模型输入中有无所需的关键信息：有；'):
            self.assertIn(words, brief)
        # "Not in its context" can only be checked by someone who knows which words were looked for.
        got['cause'][1] = dict(got['cause'][1], had=dict(answer='不在', refs=[], words=['订单 18', '那 18']))
        self.assertIn('模型输入中有无所需的关键信息：没有（检索的关键词：订单 18、那 18）；', rca.told(rec, got['symptom']['problems'][0], got, 1, proof))
        self.assertNotIn('{', brief)
        self.assertEqual(rca.final(run)['problems'][0]['cause']['locus'], '模型')
        self.through(run, 'review')
        rec, got, _ = rca.progress(run)
        self.assertIn('结论和复核均已完成', rca.following(run, rec, got))

    def test_what_was_built_on_a_stage_goes_when_it_is_handed_in_again(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1', 'review')
        stage = lambda: sorted(p.name[6:-5] for p in (run / FOLDER).glob('stage-*.json'))
        # The same problems, one more word to hide: nothing is lost.
        rca.keep(run, 'symptom', changed(load('symptom'), lambda d: d.update(hide=['订单助手'])))
        self.assertEqual(stage(), ['cause-1', 'locate-1', 'review', 'symptom'])
        rca.keep(run, 'cause-1', load('cause'))
        self.assertEqual(stage(), ['cause-1', 'locate-1', 'symptom'])
        rca.keep(run, 'locate-1', load('locate'))
        self.assertEqual(stage(), ['locate-1', 'symptom'])
        rca.keep(run, 'symptom', changed(load('symptom'), lambda d: d['problems'][0].update(symptom='答复里的订单 18 没有查过')))
        self.assertEqual(stage(), ['symptom'])

    def test_two_problems_are_traced_one_by_one(self):
        run = self.run_of()
        two = changed(load('symptom'), lambda d: d['problems'].append(dict(symptom='答复没有说明查的其实是订单 81', refs=['reply'])))
        rca.keep(run, 'symptom', two)
        rec, got, _ = rca.progress(run)
        self.assertIn('问题 1：', rca.following(run, rec, got))
        rca.keep(run, 'locate-1', load('locate'))
        late = dict(evidence={}, path=[dict(node='N4', role='错误起点', why='读到的返回是订单 81，答复没有说', refs=['reply']),
                                       dict(node='N2', role='正常', why='查询发错是另一处问题', refs=['receipt'])], candidate='N4', reason='写答复时返回里的订单号就在眼前')
        rca.keep(run, 'locate-2', late)
        rca.keep(run, 'cause-1', load('cause'))
        rec, got, _ = rca.progress(run)
        self.assertIn('问题 2：根因步骤已定为 N4', rca.following(run, rec, got))
        second = dict(evidence={'back': dict(node='N4', path='/input/4/content/order', excerpt='81')}, headline='答复没有说明查到的是另一个订单',
                      had=dict(answer='在', refs=['back']), told=dict(answer='有', refs=['rule']), misled=dict(answer='没有', refs=[]),
                      why='写答复的这一步读到的返回写着订单 81，它照样说成了订单 18', locus='模型', fix=dict(where='写答复之前', change='核对返回里的订单号'), type='结果误读')
        rca.keep(run, 'cause-2', second)
        core = rca.final(run)
        self.assertEqual([(p['root']['step'], p['tier']) for p in core['problems']], [(1, '根因已定位'), (2, '根因已定位')])
        self.assertEqual(core['steps'][1]['roles'], ['根因', '本可拦截'])

    def test_how_often_a_stage_was_handed_in_is_written_down(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        self.assertEqual(rca.final(run)['passes'], {})
        rca.note(run, 'locate-1', candidate='N4')
        rca.note(run, 'locate-1', candidate='N2')
        with (run / FOLDER / 'log.jsonl').open('a', encoding='utf8') as out:
            out.write('{"stage": "locate-1", "cand')          # a line another command has not finished writing
        self.assertEqual(rca.final(run)['passes']['locate-1'], dict(times=2, moved=True))
        bad = self.dir / 'bad.json'
        bad.write_text('{"goal": ', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'bad.json 不是合法的 JSON'):
            rca.load(bad)


    def test_an_objection_of_the_review_is_the_next_thing_to_look_at(self):
        """The reviewer hands in an opinion, not a pass. An analyst who is told "all done, make the report" would never look at it."""
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        rec, got, _ = rca.progress(run)
        self.assertIn('status', rca.following(run, rec, got))        # after the reviewer has handed in, the analyst asks what was said
        rca.keep(run, 'review', changed(load('review'), lambda d: (d['verdicts'][0].update(verdict='理由不成立', why='助手发出的参数就是 81，不是工具换的', refs=['args']),
                                                              d.update(missed=[dict(what='答复没有说明订单 18 其实没有查询', refs=['args'])]))))
        rec, got, _ = rca.progress(run)
        told = rca.following(run, rec, got)
        for words in ('独立复核有异议。问题 1，理由不成立：助手发出的参数就是 81', '复核者另指出未分析到的问题：答复没有说明订单 18 其实没有查询', '请先回到记录中核对', '重新提交对应问题的 locate 或 cause', 'render'):
            self.assertIn(words, told)
        self.assertNotIn('结论和复核均已完成', told)
        self.assertEqual(rca.objections(got['review']), ([(1, '理由不成立', '助手发出的参数就是 81，不是工具换的')], ['答复没有说明订单 18 其实没有查询']))
        self.assertEqual(rca.objections(None), ([], []))
        # Handing in is not passing: neither the command nor the task sheet lets the reviewer report a "pass".
        source = (Path(rca.__file__).read_text(encoding='utf8'), (rca.SKILL / 'assets/brief-review.md').read_text(encoding='utf8'), (rca.SKILL / 'assets/brief-second.md').read_text(encoding='utf8'))
        for text in source:
            self.assertNotIn('复核已通过', text)
            self.assertNotIn('第二次定位已通过', text)

    def test_the_reviewer_is_told_what_was_said_to_mislead_and_what_another_type_stands_for(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        rec, got, proof = rca.progress(run)
        got['cause'][1] = dict(got['cause'][1], misled=dict(answer='有', what='上一轮的订单号排在本轮提问之前', refs=['old']), type='其他', type_note='助手把两轮的订单号弄混')
        told = rca.told(rec, got['symptom']['problems'][0], got, 1, proof)
        self.assertIn('模型输入中有无误导信息：有（分析者认为的误导信息：上一轮的订单号排在本轮提问之前）', told)
        self.assertIn('错误类型：其他（助手把两轮的订单号弄混）', told)

    def test_a_stage_handed_in_again_does_not_leave_the_kept_ones_broken(self):
        """The analyst's files share their evidence. A symptom handed in again with a quote renamed leaves the search resting on a
        name that is gone; stored like that, every later command was refused, with a path that lies in another file."""
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        renamed = changed(load('symptom'), lambda d: (d['evidence'].update(got=d['evidence'].pop('receipt')), d['needs'][0].update(refs=['got']), d['problems'][0].update(refs=['reply', 'got'])))
        with self.assertRaises(rca.Refused) as refused:
            rca.handed_in(run, 'symptom', renamed)
        self.assertEqual(refused.exception.stage, 'locate-1')
        for words in ('本次 symptom 未保存', '已提交的 locate-1 引用了这份文件中已删除或改动的证据', 'locate-1 文件中的位置'):
            self.assertIn(words, refused.exception.note)
        self.assertEqual(rca.stored(run, 'symptom'), load('symptom'))
        self.assertEqual(rca.final(run)['problems'][0]['cause']['locus'], '模型')        # the run goes on as if nothing had been handed in
        # One that fits the kept stages is stored as before.
        rec, got, _ = rca.handed_in(run, 'symptom', changed(load('symptom'), lambda d: d.update(hide=['订单助手'])))
        self.assertEqual((rca.stored(run, 'symptom')['hide'], sorted(got['cause'])), (['订单助手'], [1]))


class Signals(Case):
    """What the program finds by itself beyond error texts."""

    def sized(self, *usage, n=3):
        t = plain_trace(n)
        for m, size in zip((x for x in t['nodes'] if x['kind'] == 'model'), usage):
            if size:
                m['usage'] = dict(input=size, output=20)
        return t

    def test_the_same_call_three_times_is_a_signal_with_a_type(self):
        fact = read(self.run_of(plain_trace(3)) / 'facts.json')
        sign = next(s for s in fact['signs'] if s['kind'] == 'repeat')
        self.assertEqual((sign['type'], len(sign['nodes'])), ('低效计划', 3))
        self.assertEqual([s for s in read(self.run_of(plain_trace(2), name='two') / 'facts.json')['signs'] if s['kind'] == 'repeat'], [])

    def handed(self, t, name):
        run = self.run_of(t, name=name)
        return run, [s for s in read(run / 'facts.json')['signs'] if s['kind'] == 'handoff']

    def test_what_did_not_reach_the_next_part_as_it_was_is_a_signal(self):
        """The model and the tool may each have done right and the fault be in what carries their words. Nothing in a
        return or an answer says so; only laying the records side by side does."""
        self.assertEqual(self.handed(plain_trace(2), 'fine')[1], [])
        t = plain_trace(2)
        t['nodes'][3]['input'][1]['content'] = '库存还有 6 件'           # the next call was given another text than the tool returned
        self.assertEqual([(s['what'], s['nodes'], s['type']) for s in self.handed(t, 'changed')[1]], [('传入后续模型调用的内容与工具返回不一致', ['N3'], '')])
        t = plain_trace()
        t['nodes'][3]['input'] = t['nodes'][3]['input'][:1]              # the call that answers never got the return
        self.assertEqual([(s['what'], s['nodes']) for s in self.handed(t, 'dropped')[1]], [('工具返回未出现在后续模型调用的输入记录中', ['N3'])])
        t = plain_trace()
        t['nodes'][1]['calls'].append('c9')                              # a call nothing on record came back from
        self.assertEqual([(s['what'], s['nodes']) for s in self.handed(t, 'lone')[1]], [('模型发起的工具调用没有对应的返回记录', ['N2'])])
        t = plain_trace()
        t['nodes'][0]['output'] = '库存是 6。'                            # the user was given something the last call did not write
        run, signs = self.handed(t, 'rewritten')
        self.assertEqual([(s['what'], s['nodes'], s['brief']) for s in signs], [('交付给用户的最终输出与最后一次模型输出不一致', ['N4'], '最终输出与模型输出不一致')])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            reader.show(run)
        self.assertIn('最终答复（N1 的 /output，与最后一次模型输出（N4）不一致）', out.getvalue())
        # Like every signal it has to be answered before the record can be called fine.
        rec = stages.Record(run)
        self.assertIn(signs[0]['id'], reasons(stages.check_symptom(rec, stock(rec, signs=[])))['/signs'])

    def test_a_link_the_user_gave_is_not_an_unsupported_claim(self):
        link = lambda fact: [s for s in fact['signs'] if s['kind'] == 'link']
        mine = plain_trace(input='https://example.com/stock 这份清单里的库存是多少', output='库存是 5，见 https://example.com/stock。')
        self.assertEqual(link(read(self.run_of(mine, name='given') / 'facts.json')), [])
        other = plain_trace(input='https://example.com/stock 这份清单里的库存是多少', output='库存是 5，见 https://example.com/other。')
        self.assertIn('https://example.com/other', link(read(self.run_of(other, name='made') / 'facts.json'))[0]['what'])

    def test_a_much_shorter_input_marks_where_the_context_was_cut(self):
        fact = read(self.run_of(self.sized(9000, 12000, 3000, 3500)) / 'facts.json')
        self.assertEqual(fact['cuts'], ['N6'])
        self.assertIn('约 12,000 个 token → 约 3,000 个 token', next(s['what'] for s in fact['signs'] if s['kind'] == 'compact'))
        self.assertEqual([(s['from'], s['why']) for s in fact['segments']], [('N2', '开头'), ('N6', '上下文缩短之后')])

    def test_token_counts_decide_and_the_recorded_text_only_without_them(self):
        t = self.sized(9000, 12000, 13000, 14000)
        t['nodes'][3]['input'] = [dict(role='user', content='历史 ' * 4000)]      # the export kept a long tail here, a short one after it
        self.assertEqual(read(self.run_of(t) / 'facts.json')['cuts'], [])
        for m in (x for x in t['nodes'] if x['kind'] == 'model'):
            del m['usage']
        fact = read(self.run_of(t, name='bare') / 'facts.json')
        self.assertEqual(fact['cuts'], ['N6'])
        self.assertIn('按导出保留的文字量比较', next(s['what'] for s in fact['signs'] if s['kind'] == 'compact'))

    def test_a_short_call_between_two_long_ones_is_a_side_call(self):
        self.assertEqual(read(self.run_of(self.sized(9000, 300, 9500, 9800)) / 'facts.json')['cuts'], [])
        # The call after the side call is compared with the long one before it.
        fact = read(self.run_of(self.sized(9000, 300, 9500, 3000), name='then') / 'facts.json')
        self.assertEqual(fact['cuts'], ['N8'])
        self.assertIn('（N6）', next(s['what'] for s in fact['signs'] if s['kind'] == 'compact'))

    def test_a_round_that_begins_with_less_than_the_last_one_ended_with(self):
        talk = session_of('查一下库存。', '再查一次。')
        for i, sizes in enumerate(((20000, 21000), (5000, 5200))):
            for m, size in zip((x for x in talk['traces'][i]['nodes'] if x['kind'] == 'model'), sizes):
                m['usage'] = dict(input=size, output=20)
        fact = read(self.run_of(talk) / 'facts.json')
        self.assertEqual((fact['cuts'], [s['why'] for s in fact['segments']]), (['N6'], ['开头', '新一轮']))
        # One round given with the round before it: the cut shows at the first call.
        first, second = (dict(t, session_id='one-talk') for t in talk['traces'])
        before = self.dir / 'before.json'
        before.write_text(json.dumps(first, ensure_ascii=False), encoding='utf8')
        fact = read(self.run_of(second, name='second', previous=[before]) / 'facts.json')
        self.assertEqual(fact['cuts'], ['N2'])
        self.assertIn('上一轮最后一次调用', next(s['what'] for s in fact['signs'] if s['kind'] == 'compact'))

    def test_more_than_forty_calls_is_a_long_record_in_stretches_of_forty(self):
        self.assertFalse(read(self.run_of(plain_trace(3), name='short') / 'facts.json')['big'])
        fact = read(self.run_of(plain_trace(85)) / 'facts.json')
        self.assertTrue(fact['big'])
        self.assertEqual([(s['calls'], s['why']) for s in fact['segments']], [(40, '开头'), (40, '上一段满 40 步'), (6, '上一段满 40 步')])

    def test_two_readers_at_once_both_count(self):
        """A second reader may read the same run at the same time. Each command adds a line; none rewrites the file."""
        run = self.run_of()
        one, two = reader.Log(run), reader.Log(run)
        one.add('N2', ['短'], 100)
        two.add('N3', ['短'], 100)
        two.add('N2', ['长' * 500], 100)
        one.close()
        two.close()
        with (run / FOLDER / 'read.jsonl').open('a', encoding='utf8') as out:
            out.write('{"N4": "fu')          # a line another command has not finished writing
        self.assertEqual(reader.read_log(run), {'N2': 'full', 'N3': 'full'})
        self.assertEqual(rca.coverage(run, stages.Record(run))['full'], 2)

    def test_where_a_passage_first_stood_and_who_still_read_it(self):
        run = self.run_of()
        nodes, fact = reader.table(run)
        found = reader.occurrences(nodes, fact, '81')
        self.assertEqual((found['first'], found['inputs']), (('P1N1', 'input'), ['N2', 'N4']))
        self.assertEqual(reader.occurrences(nodes, fact, '签收')['places'][-1], ('N1', 'output'))
        self.assertEqual(reader.occurrences(nodes, fact, '订单 99')['places'], [])

    def test_a_passage_with_a_comma_is_searched_whole_first(self):
        t = plain_trace()
        t['nodes'][2]['output'] = "svg+=rack(164,132,.71,'wb')\n库存还有 5 件"
        run = self.run_of(t)

        def found(words):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                reader.find(run, words)
            return out.getvalue()
        self.assertIn('共 1 处', found("rack(164,132,.71,'wb')"))
        self.assertNotIn('拆成几个词', found("rack(164,132,.71,'wb')"))
        self.assertIn('按逗号拆成几个词', found('没有这个词,库存还有'))


    def test_a_wrapper_around_one_model_call_is_no_conversation_of_its_own(self):
        """A framework that draws a run as a graph puts every model call into a span of its own. Taken for a conversation each,
        no call would have one before it to be compared with, and a shortened context would go unseen."""
        def wrapped(kind):
            t = self.sized(9000, 12000, 3000, 3500)
            nodes = []
            for x in t['nodes']:
                if x['kind'] == 'model':
                    nodes.append(dict(id='w-' + x['id'], kind=kind, name='agent', parent_id='r'))
                    x = dict(x, parent_id='w-' + x['id'])
                nodes.append(x)
            return dict(t, nodes=nodes)
        for kind in ('state', 'other'):
            fact = read(self.run_of(wrapped(kind), name=kind) / 'facts.json')
            self.assertEqual(set(fact['talk'].values()), {'main:main'}, kind)
            self.assertEqual(len(fact['cuts']), 1, kind)
            self.assertIn('约 12,000 个 token → 约 3,000 个 token', next(s['what'] for s in fact['signs'] if s['kind'] == 'compact'))
        # A sub-agent is a span with several calls of its own. They are compared with each other, not with the main conversation.
        t = self.sized(9000, 9500, 9800, 9900)
        t['nodes'].insert(3, dict(id='helper', kind='other', name='子任务', parent_id='r'))
        t['nodes'][4:4] = [dict(id=f'h{i}', kind='model', parent_id='helper', input=[dict(role='user', content='核对库存')], output='核对中', usage=dict(input=300 + i, output=5)) for i in range(2)]
        fact = read(self.run_of(t, name='helper') / 'facts.json')
        self.assertEqual((sorted(set(fact['talk'].values())), fact['cuts']), (['main:main', 'sub:helper'], []))

    def test_how_long_a_record_is_counts_in_model_calls_only(self):
        """Forty calls is the line the method and the report name. A short record with long returns is read whole like any other."""
        t = plain_trace(3)
        for x in t['nodes']:
            if x['kind'] == 'tool':
                x['output'] = '库存还有 5 件。' + '明细 ' * 40000
        fact = read(self.run_of(t) / 'facts.json')
        self.assertEqual((fact['big'], len(fact['segments'])), (False, 1))


class Report(Flow):
    """The page: four parts in order, the record itself first, a card for each problem, and nothing internal in the sentences."""

    def page(self, run, name='out.html'):
        from report import deliver
        out = self.dir / name
        deliver(run, rca.final(run), out)
        html = out.read_text(encoding='utf8')
        body = re.sub(r'<script.*?</script>|<style.*?</style>', '', html[html.find('<body'):], flags=re.S)
        return html, re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', body))

    def part(self, html, name):
        """One part of the page, and the same without what is folded away in it."""
        at = html.index(f'<section class="part" id="{name}">')
        end = html.find('<section class="part"', at + 1)
        whole = html[at:end if end > 0 else html.index('<footer')]
        return whole, re.sub(r'<details.*?</details>', '', whole, flags=re.S)

    def test_four_parts_in_order_and_one_card_for_the_problem(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1', 'review')
        html, text = self.page(run)
        self.assertEqual(re.findall(r'<section class="part" id="(\w+)"><h2>([^<]+)</h2>', html), [('data', '数据概览'), ('cause', '根因分析'), ('chain', '链路'), ('process', '分析过程')])
        self.assertEqual(re.findall(r'<a href="#(\w+)">', html[html.index('<nav'):html.index('</nav>')]), ['data', 'cause', 'chain', 'process', 'records'])
        # The page's script finds its parts and its records by id. A second element of the same id would stop it.
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual(sorted(ids), sorted(set(ids)))
        self.assertIn("JSON.parse($('#log').textContent)", html)
        self.assertIn('<script type="application/json" id="log">', html)
        self.assertEqual(html.count('<section class="card root"'), 1)
        for said in ('用户询问订单 18，助手却查询了订单 81，并答复订单 18 已签收', '第 1 步', '问题所在： 模型自身 。所需的信息和相关要求都在模型输入中', '错误类型： 参数错误 （ 行动模块 ， parameter_error ）。助手发出的命令、编号、路径、格式或筛选条件有误',
                     '已定位到具体步骤，并说明了原因', '经独立复核，结论成立', '复核结论：成立', '所引原文确实在该步的模型输入中',
                     '本可拦截', '根因步骤', '推测原因', '预期：按用户本轮提供的订单号 18 查询；实际：按上一轮的订单号 81 查询', '问题表现', '原因分析', '改进建议',
                     '可信度核验', '用户目标：', '补充校验（', '用时 4 秒', '逆向回溯', '判断问题出在哪一层', '独立复核', '待确认项',
                     '✓ 已核实 — 未能完全核实 ✗ 无法核实，或复核有异议', '三项核查均无异常：所需的关键信息在模型输入中，指令中有相关要求，输入中没有误导信息'):
            self.assertIn(said, text)
        self.assertNotIn('None', text)
        self.assertIn(' · 根因分析报告</title>', html)
        self.assertNotRegex(text[:text.index('仅供本地查阅')] if '仅供本地查阅' in text else text, r'\bN\d+\b')
        flow = html[html.index('<ol class="flow">'):html.index('</ol>', html.index('<ol class="flow">'))]
        self.assertEqual((flow.count('<li>'), '最终表现' in flow), (3, True))
        # One problem: a mark on the chain needs no number. The token counts fit, so the input is vouched for.
        self.assertNotIn(' · 问题 ', html[html.index('<ol class="chain">'):])
        self.assertIn('✓ 导出记录完整保留了该步的模型输入', text)
        # The words of the analysis are not the reader's. A label says what it is a label of, and one thing has one name.
        report = text[:text.index('仅供本地查阅')]
        for inner in ('归属', '根因已定位', '错误起点', '模型该步', '这一步', '回答三项核查', '均已与'):
            self.assertNotIn(inner, report, inner)
        self.assertIn('<span class="chip hit">用户目标未达成</span>', html)
        top = html[html.index('<section class="card root"'):]
        self.assertEqual(re.findall(r'<span class="chip[^>]*>([^<]*)</span>', top[:top.index('</p>')]), ['根因步骤'])
        # The review looks at four things, and the page says the same four as the task it was given.
        self.assertIn('核对四点：所引原文能否支撑结论，是否存在反证，根因是否在更早的步骤，“模型读到或未读到某项内容”的判断是否有依据', text)
        self.assertIn('各步骤共 3 条记录，', html)

    def test_small_things_a_first_reader_trips_over(self):
        """Found by an analyst who met the page for the first time."""
        import report
        # A label that already says where the quote is from is not told so a second time.
        page = report.Page.__new__(report.Page)
        page.proof = dict(a=dict(note='用户的下一条消息', later=True, past=False, node='L1N1'), b=dict(note='用户发来的报错原文', later=True, past=False, node='L1N1'))
        page.same = dict(a='a', b='b')
        self.assertEqual((page.link('a'), page.link('b')), ('<a href="#after">用户的下一条消息</a>', '<a href="#after">用户发来的报错原文（用户的下一条消息）</a>'))
        # On one line the user's words stand in quotes, without the stars of emphasis.
        self.assertEqual(report.told('**Password must be at least 8 characters long**', 110, '消息'), ('“Password must be at least 8 characters long”', ''))
        # A headline says what the user wanted, what the assistant did and what came of it. That takes up to sixty characters.
        _, rec, _, _, proof = self.example()
        long = '用户要求把密码改为一二三四，助手绕过长度规则直接重置并答复登录成功，用户随后发来密码过短的报错信息提示'
        self.assertEqual((len(long), stages.check_cause(rec, dict(load('cause'), headline=long), self.locked(), proof)[2]), (51, []))
        self.assertIn('/headline', reasons(stages.check_cause(rec, dict(load('cause'), headline=long + '，而助手此前并未核对'), self.locked(), proof)))

    def test_the_card_shows_what_the_step_did_and_the_program_says_only_what_it_checked(self):
        """Three passages the step had read would fill the card and crowd out the call it sent. And what the analyst says
        misled the step is the analyst's sentence, not a check of the program."""
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1')
        rca.keep(run, 'cause-1', changed(load('cause'), lambda d: d.update(locus='工具', misled=dict(answer='有', what='上一轮的订单号排在本轮提问之前', refs=['old']))))
        html, _ = self.page(run)
        card = html[html.index('<section class="card root"'):]
        proof = card[card.index('<div class="proof">'):card.index('</section>')]
        self.assertEqual((proof.count('<q>'), proof.index('助手填写的订单号') < proof.index('输入中的用户提问')), (3, True))
        row = html[html.index('模型输入中有无误导信息'):]
        row = row[:row.index('</tr>')]
        self.assertIn('<small>上一轮的订单号排在本轮提问之前。</small>', row)
        self.assertIn('<td data-label="程序核对结果">所引原文确实在该步的模型输入中</td>', row)

    def test_every_label_a_reader_meets_has_its_sentence(self):
        """The kinds of error and the places a problem can lie are the analyst's list. On the page each comes with one
        sentence for a reader who has never seen that list, so a kind or a place added to the list needs its sentence too."""
        import report
        self.assertEqual(set(report.ERROR), set(stages.types()) - {'其他'})
        self.assertEqual(set(report.MODULE), set(stages.MODULES) - {'其他'})
        self.assertEqual(set(report.LOCUS), set(stages.LOCI))
        # Why the answers lead to the place: a sentence for every place, whatever the three answers were, and none
        # that says the opposite of the table above it.
        answers = lambda had, told, misled: dict(had=dict(answer=had), told=dict(answer=told), misled=dict(answer=misled))
        said = {(locus, h, t, m): report.because(dict(answers(h, t, m), locus=locus)) for locus in stages.LOCI for h in stages.HAD for t in stages.TOLD for m in stages.MISLED}
        self.assertTrue(all(said.values()))
        self.assertNotIn('造成了误导', said['工具', '在', '有', '没有'])
        self.assertIn('该步骤收到的工具返回', said['工具', '在', '有', '没有'])
        self.assertIn('造成了误导', said['工具', '在', '有', '有'])
        self.assertIn('该步骤收到的检索或查询返回', said['数据来源', '在', '有', '没有'])
        self.assertIn('没有提供', said['数据来源', '不在', '有', '没有'])
        self.assertIn('含糊或相互冲突', said['指令', '在', '含糊或冲突', '没有'])
        self.assertNotIn('含糊', said['指令', '在', '没有', '没有'])
        self.assertIn('这三个问题', said['无法判定', '无法确认', '无法确认', '无法确认'])
        self.assertIn('有 1 个无法确认', said['无法判定', '在', '有', '无法确认'])
        self.assertEqual(set(report.REACHED), set(stages.RESULT))
        self.assertEqual(set(report.SHORT), set(stages.TIERS[1:]))
        for words in list(report.ERROR.values()) + list(report.MODULE.values()) + [v for pair in report.LOCUS.values() for v in pair] + list(report.BECAUSE.values()) + list(said.values()) + list(report.MEANS.values()):
            for odd in ('这一步', '那一步', '它', '应做的', '所依据的', '模型该步'):
                self.assertNotIn(odd, words)

    def test_without_a_token_count_the_page_does_not_vouch_for_what_the_record_lacks(self):
        for counted, said, unsaid in ((False, '— 经程序检索，导出记录保留的模型输入中没有“英文”', '✓ 经程序检索'), (True, '✓ 经程序检索，该步的模型输入中没有“英文”', '导出记录保留的模型输入')):
            run = self.run_of(Cause.forgot(self, counted), name=f'counted-{counted}')
            rec = stages.Record(run)
            rca.keep(run, 'symptom', stock(rec, '未达成', '未满足', ['答复使用了中文，用户要求用英文回答']))
            rca.keep(run, 'locate-1', dict(evidence={'end': dict(node='N4', path='/output', excerpt='库存是 5。'), 'two': dict(node='N3', path='/output', excerpt='库存还有 5 件')},
                                           path=[dict(node='N4', role='错误起点', why='生成答复时，助手使用了中文', refs=['end']), dict(node='N2', role='正常', why='查询库存时，工具正常返回', refs=['two'])],
                                           candidate='N4', reason='查询结果正确，语言是助手生成答复时选择的'))
            rca.keep(run, 'cause-1', lost(['英文']))
            _, text = self.page(run, f'{counted}.html')
            self.assertIn(said, text)
            self.assertNotIn(unsaid, text)
            self.assertIn('✓ 导出记录完整保留了该步的模型输入' if counted else '— 缺少 token 用量数据，无法判断该步的模型输入是否完整保留', text)

    def test_the_page_opens_with_the_record_itself(self):
        """Before any conclusion the reader is shown which record this is, what the user asked and what came back,
        and none of it has to be unfolded."""
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1', 'review')
        html, _ = self.page(run)
        whole, open_ = self.part(html, 'data')
        seen = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', open_))
        for said in ('Session ID demo-session', 'Trace ID demo-order-2', '2026-01-05 17:01:00 至 17:01:04', '用时 4 秒', '合成教学数据', '2 步 · 2 次模型调用 · 1 次工具调用',
                     '用户输入（Input）', '那 18 呢？', '最终输出（Output）', '订单 18 也已经签收。', '记录完整度：共 4 条记录', '附带 1 轮前序对话'):
            self.assertIn(said, seen)
        # The two texts lead to the records they were taken from.
        self.assertEqual(len(re.findall(r'<p class="io-name">[^<]+<a class="raw" href="#node-\d+">', open_)), 2)
        # What is seldom looked for is one click away, in the same part.
        for said in ('更多采集信息', 'Root Span ID', '上一轮的 Trace ID', 'demo-order-1', '文件校验值（SHA-256）', '分析时间'):
            self.assertIn(said, whole)
        self.assertNotIn('demo-order-1', open_)
        # The identifiers stand in this part and are not repeated under the raw records.
        self.assertEqual(html[:html.index('<script type="application/json"')].count('>demo-session<'), 1)
        self.assertNotIn('class="ids"', html[html.index('<section id="records"'):])

    def test_the_main_conclusion_opens_the_page_and_the_record_follows(self):
        """The one sentence a reader must not miss stands above everything, whatever the length of the question and
        the answer. With a single problem it is said there and nowhere else."""
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1', 'review')
        html, _ = self.page(run)
        body = html[html.index('<body'):html.index('<script type="application/json"')]
        said = '用户询问订单 18，助手却查询了订单 81，并答复订单 18 已签收'
        self.assertEqual(body.count(said), 1)
        self.assertEqual(re.findall(r'<h1>([^<]*)</h1>', body), [said])
        top = body[:body.index('<section class="part" id="data">')]
        self.assertIn(f'<h1>{said}</h1><p class="verdict"><span class="chip hit">用户目标未达成</span>', top)
        self.assertLess(body.index('<section class="part" id="data">'), body.index('<section class="part" id="cause">'))
        cause, _ = self.part(html, 'cause')
        self.assertLess(cause.index('用户目标：'), cause.index('<section class="card root"'))
        card = cause[cause.index('<section class="card root"'):]
        self.assertNotIn('<dt>结论：</dt>', card)
        # The cause is told to its end before the change is proposed.
        order = [card.index(f'<dt>{k}：</dt>') for k in ('问题表现', '原因分析', '推测原因', '因果链', '改进建议', '可信度核验')]
        self.assertEqual(order, sorted(order))

    def test_a_whole_session_shows_every_round(self):
        run = self.run_of(session_of('查一下库存。', '再查一次库存。'))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec))
        html, _ = self.page(run)
        _, open_ = self.part(html, 'data')
        seen = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', open_))
        self.assertEqual(seen.count('Session ID one-talk'), 1)
        for said in ('2 轮对话', '第 1 轮', 'round1', '“查一下库存。”', '第 2 轮', 'round2', '“再查一次库存。”', '“库存是 5。”', '用户输入（Input）', '最终输出（Output）'):
            self.assertIn(said, seen)
        self.assertNotIn('用时', seen)

    def test_marks_of_the_client_are_left_out_of_the_answer(self):
        """A client may write marks for its own bookkeeping into an answer. The page shows the answer without them
        and says so; the raw record keeps them."""
        mark = '<oai-mem-citation>\n<citation_entries>\nMEMORY.md:1-2|note=[checked stock]\n</citation_entries>\n</oai-mem-citation>'
        run = self.run_of(plain_trace(output='库存是 5。\n\n' + mark))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec))
        html, text = self.page(run)
        body = html[html.index('<body'):html.index('<script type="application/json"')]
        self.assertNotIn('oai-mem-citation', body)
        self.assertNotIn('MEMORY.md', body)
        self.assertIn('最终输出（Output） 原文&nbsp;↗ 库存是 5。 已省略客户端写入的内部记忆引用标记', text)
        self.assertIn('oai-mem-citation', html[html.index('<script type="application/json"'):])

    def test_a_long_answer_shows_its_beginning_and_the_rest_one_click_away(self):
        long = '库存是 5。' + '以下是各仓库的明细。' * 60
        run = self.run_of(plain_trace(output=long))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec))
        html, _ = self.page(run)
        whole, open_ = self.part(html, 'data')
        self.assertRegex(open_, r'以下是各仓库的明细。[^<]{0,9}……</q>')
        self.assertLess(open_.count('以下是各仓库的明细。'), 32)
        self.assertIn(f'查看完整输出（共 {len(long)} 字）', whole)
        self.assertEqual(whole.count('以下是各仓库的明细。') - open_.count('以下是各仓库的明细。'), 60)

    def test_a_failed_call_is_named_on_its_step_by_the_error_itself(self):
        """The label on a step has room for some thirty characters. They go to the error, not to a long fixed opening."""
        t = plain_trace()
        t['nodes'][2]['output'] = '库存还有 5 件\nls: /tmp/reports/2026/final/summary-of-everything.md: No such file or directory'
        run = self.run_of(t)
        rec = stages.Record(run)
        self.assertEqual(rec.fact['signs'][0]['brief'], '返回异常：ls: /tmp/reports/2026/final/summary-of-everything.md: No such file or directory')
        rca.keep(run, 'symptom', stock(rec))
        html, _ = self.page(run)
        self.assertIn('>返回异常：ls: /tmp/reports/2026/fin……<', html)
        self.assertIn('title="工具返回包含异常提示：“ls: /tmp/reports/2026/final/summary-of-everything.md: No such file or directory”"', html)

    def test_the_page_is_written_in_plain_written_chinese(self):
        """The labels and the sentences the program puts together use the written register: no colloquial labels,
        no "it" for the assistant, and no internal record numbers in what the program adds."""
        run = self.run_of(kept_short())
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec, '未达成', '未满足', ['答复使用了中文，用户要求用英文回答']))
        rca.keep(run, 'locate-1', dict(evidence={'end': dict(node='N6', path='/output', excerpt='库存是 5。'), 'two': dict(node='N5', path='/output', excerpt='库存还有 5 件')},
                                       path=[dict(node='N6', role='错误起点', why='生成答复时，助手使用了中文', refs=['end']), dict(node='N4', role='正常', why='查询库存时，工具正常返回', refs=['two'])],
                                       candidate='N6', reason='查询结果正确，语言是助手生成答复时选择的'))
        rca.keep(run, 'cause-1', lost(['英文']))
        html, text = self.page(run)
        body = text[:text.index('仅供本地查阅')]
        for old in ('办成', '做到', '没法', '看不出', '说不清', '落点', '那一步', '这一步', '读得到', '读不到', '变短', '留下来', '核对不了', '往回追', '错从', '拿不准', '改法', '它'):
            self.assertNotIn(old, body, old)
        self.assertIn('程序推断与分析结论不一致：“英文”曾出现于更早的第 1 步，此后未检测到上下文缩短', body)
        self.assertNotRegex(body, r'\bN\d+\b')

    def test_an_objection_of_the_review_stands_on_the_card(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        rca.keep(run, 'review', changed(load('review'), lambda d: d['verdicts'][0].update(verdict='理由不成立', why='发出去的参数就是 81，不是工具换的')))
        html, text = self.page(run)
        card = html[html.index('<section class="card root"'):]
        self.assertIn('复核有异议：理由不成立', card[:card.index('</p>')])
        self.assertIn('<a class="objection" href="#review-1">', card[:card.index('</p>')])      # it leads to what the reviewer wrote
        self.assertIn('✗ 独立复核有异议：理由不成立', text)

    def test_without_a_review_the_page_says_so(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        _, text = self.page(run)
        self.assertIn('— 结论未经独立复核', text)
        self.assertIn('独立复核 未进行', text)
        self.assertNotIn('未做', text)
        self.assertIn('本结论未经独立复核', text)

    def test_every_problem_has_a_card_of_its_own(self):
        run = self.run_of()
        rca.keep(run, 'symptom', changed(load('symptom'), lambda d: d['problems'].append(dict(symptom='答复没有说明查的其实是订单 81', refs=['reply']))))
        rca.keep(run, 'locate-1', load('locate'))
        rca.keep(run, 'locate-2', dict(evidence={}, path=[dict(node='N4', role='错误传导', why='照着返回写', refs=['reply'])], candidate=None, range=['N2', 'N4'], reason='无法确认是哪一步该说而没说'))
        rca.keep(run, 'cause-1', load('cause'))
        rca.keep(run, 'cause-2', dict(evidence={}, headline='答复没有说明查到的是另一个订单', why='', locus='无法判定', missing='写答复那一步的完整输入', type=''))
        html, text = self.page(run)
        self.assertEqual((html.count('<section class="card root"'), html.count('id="problem-')), (1, 2))
        for said in ('共发现 2 处问题', '仅定位到第 1 至第 2 步之间', '仅定位到步骤区间', '问题 2 · 逆向回溯', '问题 2：写答复那一步的完整输入'):
            self.assertIn(said, text)
        # The gravest problem is the title of the page. All of them are listed under the record, and each card is called by its number.
        body = html[html.index('<body'):html.index('<script type="application/json"')]
        first, second = '用户询问订单 18，助手却查询了订单 81，并答复订单 18 已签收', '答复没有说明查到的是另一个订单'
        self.assertEqual(re.findall(r'<h1>([^<]*)</h1>', body), [first])
        self.assertIn('共发现 2 处问题，以上是其中最严重的一处。', body[:body.index('<section class="part" id="data">')])
        self.assertEqual((body.count(first), body.count(second)), (2, 1))
        found = body[body.index('<ol class="found">'):body.index('</ol>', body.index('<ol class="found">'))]
        self.assertEqual(re.findall(r'href="#(problem-\d)"', found), ['problem-1', 'problem-2'])
        self.assertEqual((found.count(first), found.count(second)), (1, 1))
        self.assertIn('根因步骤：第 1 步 · 错误类型：参数错误', found)
        self.assertIn('仅定位到步骤区间', found)
        self.assertEqual(re.findall(r'<b class="num">(问题 \d)</b>', body), ['问题 1', '问题 2'])
        # Two problems on one chain: every mark says whose it is.
        chain = html[html.index('<ol class="chain">'):html.index('<section class="part" id="process">')]
        for mark in ('>根因步骤 · 问题 1<', '>本可拦截 · 问题 1<', '>错误传导 · 问题 2<'):
            self.assertIn(mark, chain)
        self.assertNotIn('<dt>结论：</dt>', body)

    def test_nothing_to_trace_is_a_report_too(self):
        run = self.run_of(plain_trace(3))
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec))
        rec, got, _ = rca.progress(run)
        self.assertIn('无需定位，直接生成报告', rca.following(run, rec, got))
        html, text = self.page(run)
        self.assertEqual(html.count('<section class="card root"'), 0)
        for said in ('未发现需要定位的问题', '未展开根因定位', '自动检出的异常信号', '与结果无关'):
            self.assertIn(said, text)
        rca.keep(run, 'symptom', stock(rec, '无法判断', '无法核实'))
        _, text = self.page(run, 'unsure.html')
        self.assertIn('无法判断目标是否达成', text)

    def test_a_missing_gate_is_no_step(self):
        run = self.run_of()
        self.through(run, 'symptom')
        rca.keep(run, 'locate-1', dict(evidence={}, path=[dict(node='N4', role='错误传导', why='照着返回写', refs=['reply']), dict(node='N2', role='错误传导', why='照用户的话去查', refs=['receipt'])],
                                       candidate=None, reason='没有哪一步明显做错，查询和答复之间缺一次核对'))
        rca.keep(run, 'cause-1', dict(evidence={}, headline='查询和答复之间没有人核对订单号', why='查询返回以后直接写答复，中间没有任何一步核对订单号', locus='流程',
                                      fix=dict(where='查询和答复之间', change='加一步由程序比对订单号'), type='缺少验证'))
        html, text = self.page(run)
        self.assertEqual(html.count('<section class="card root"'), 0)
        self.assertIn('各步骤均无明显失误，流程缺少校验', text)
        self.assertIn('加一步由程序比对订单号', text)
        self.assertEqual(text.count('流程缺少校验'), 1)      # the title says it; the tier is not repeated beside it

    def test_words_to_hide_are_gone_from_the_page(self):
        from report import deliver
        t = plain_trace()
        t['nodes'][2]['output'] = '库存还有 5 件，仓库在菊厂work园区，联系人在 acmecorp，不在 acme'
        run = self.run_of(t)
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec, hide=['菊厂', 'acme']))
        out = self.dir / 'hidden.html'
        notes = deliver(run, rca.final(run), out)
        html = out.read_text(encoding='utf8')
        # A Chinese name is hidden wherever it stands. A Latin word only where it stands alone, and the rest is pointed out.
        self.assertNotIn('菊厂', html)
        self.assertIn('[已遮住]work园区', html)
        self.assertIn('不在 [已遮住]', html)
        self.assertEqual(len(notes), 1)
        self.assertIn('acmecorp', notes[0])

    def test_chains_written_for_some_problems_only_are_pointed_out(self):
        """The cards of one report should read alike. It is a remark, never a refusal."""
        got = dict(lock={1: dict(turn=0), 2: dict(turn=1), 3: dict(turn=None)}, cause={1: dict(chain=[dict(turn=0)]), 2: dict(chain=[]), 3: dict(chain=[])})
        told = rca.uneven(got)
        self.assertEqual(len(told), 1)
        self.assertIn('问题 1 填写了因果链（chain），问题 2 未填写', told[0]['reason'])
        got['cause'][2]['chain'] = [dict(turn=1)]
        self.assertEqual(rca.uneven(got), [])      # a problem without a step has no chain to write
        got['cause'][1]['chain'] = got['cause'][2]['chain'] = []
        self.assertEqual(rca.uneven(got), [])

    def test_a_report_of_another_trace_is_not_overwritten(self):
        from report import deliver
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        out = self.dir / 'other.html'
        out.write_text('<html>别的文件</html>', encoding='utf8')
        with self.assertRaises(ValueError):
            deliver(run, rca.final(run), out)

    def test_a_wrong_return_reads_as_one_on_the_page(self):
        """The three answers say the model's input was fine. The sentence under the table must not say the input misled it."""
        run = self.run_of(stale_lookup(), none_reason='这是会话的第一轮')
        for name in ('symptom', 'locate', 'cause'):
            rca.keep(run, name if name == 'symptom' else name + '-1', STALE[name])
        html, text = self.page(run)
        self.assertIn('根因步骤 第 1 步 · 检索休假制度', re.sub(r'\s+', ' ', text))
        self.assertIn('模型输入中没有误导信息。分析者依据该步骤收到的检索或查询返回，判定问题出在数据来源：返回的材料有误或已过时。', text)
        self.assertNotIn('所需内容从未在记录中出现', text)
        proof = html[html.index('<div class="proof">'):]
        self.assertIn('《休假制度（2025 年版）》', proof[:proof.index('</div>')])      # the return itself is quoted on the card

    def test_no_record_number_reaches_the_reader_whatever_kind_of_record_it_is(self):
        """A sentence of the program may name an earlier round, the task record or the user's next message. The reader knows none of the keys."""
        import report
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        core = rca.final(run)
        page = report.Page(core, read(run / 'display.json'), read(run / 'earlier.json'), read(run / 'facts.json'), read(run / FOLDER / 'index.json'))
        said = page.stepped('“81”曾出现于更早的 P1N1，此后未检测到上下文缩短；所引原文出现于 N1，此后上下文在 N4 缩短；N2 的输入记录不完整，无法确认 N3 中的这段原文是否传入该步；见 L1N1')
        self.assertEqual(said, '“81”曾出现于更早的前序对话，此后未检测到上下文缩短；所引原文出现于用户提问，此后上下文在第 2 步缩短；第 1 步的输入记录不完整，无法确认第 1 步中的这段原文是否传入该步；见用户的下一条消息')
        self.assertNotRegex(said, r'[A-Z]\d')

    def test_the_flags_a_reader_must_not_miss_are_not_drawn_as_plain_ones(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        rca.keep(run, 'review', changed(load('review'), lambda d: d['verdicts'][0].update(verdict='理由不成立', why='助手发出的参数就是 81，不是工具换的', refs=['args'])))
        html, text = self.page(run)
        self.assertIn('<span class="chip soft" title="助手发出的参数就是 81，不是工具换的">复核有异议：理由不成立</span>', html)
        # On the way back a step that could have caught the error has the colour it has on the chain.
        self.assertIn('<span class="chip soft" title="' + __import__('report').MEANS['本可拦截'] + '">本可拦截</span>', self.part(html, 'process')[0])
        # A model call is called what its step did. The note of a quote names the quote.
        log = json.loads(re.search(r'<script type="application/json" id="log">(.*?)</script>', html, re.S)[1])
        labels = {n['number']: n['label'] for n in log['spans']}
        self.assertEqual((labels[2], labels[3], labels[4]), ('查询订单', '工具返回订单 81', '生成最终答复'))
        rca.keep(run, 'symptom', changed(load('symptom'), lambda d: (d.update(result='部分达成'), d['needs'].append(dict(text='说明查询的是哪个订单', state='已满足', refs=['reply'])))))
        self.assertIn('<span class="chip soft">用户目标部分达成</span>', self.page(run, 'part.html')[0])

    def test_the_list_of_conclusions_calls_a_step_what_its_card_calls_it(self):
        """With the goal reached, the step is one to improve, not a root cause. The list above the cards must not say otherwise."""
        run = self.run_of()
        rca.keep(run, 'symptom', changed(load('symptom'), lambda d: (d.update(result='已达成'), d['needs'][0].update(state='已满足'),
                                                                  d['problems'].append(dict(symptom='答复没有说明查询的其实是订单 81', refs=['reply'])))))
        rca.keep(run, 'locate-1', load('locate'))
        rca.keep(run, 'locate-2', dict(evidence={}, path=[dict(node='N4', role='错误起点', why='助手生成答复时没有说明查询的是订单 81', refs=['reply']),
                                                          dict(node='N2', role='正常', why='查询订单时发错订单号属于另一处问题', refs=['receipt'])], candidate='N4', reason='生成答复时返回中的订单号就在输入中'))
        rca.keep(run, 'cause-1', load('cause'))
        rca.keep(run, 'cause-2', dict(evidence={'back': dict(node='N4', path='/input/4/content/order', excerpt='81')}, headline='助手答复时没有说明查询的是另一个订单',
                                      had=dict(answer='在', refs=['back']), told=dict(answer='有', refs=['rule']), misled=dict(answer='没有', refs=[]),
                                      why='生成答复时，助手的输入中有工具返回的订单 81，但答复只写了订单 18', locus='模型', fix=dict(where='生成答复前的核对', change='核对返回中的订单号'), type='遗漏告知'))
        html, _ = self.page(run)
        found = html[html.index('<ol class="found">'):html.index('</ol>', html.index('<ol class="found">'))]
        self.assertIn('待优化步骤：第 1 步', found)
        self.assertNotIn('根因步骤', found)
        self.assertEqual(html.count('>待优化步骤</span>') > 0, True)

    def test_a_step_that_moved_is_told_with_the_search_and_a_search_done_once_is_not_a_failed_check(self):
        run = self.run_of()
        self.through(run, 'symptom', 'locate-1', 'cause-1')
        rca.note(run, 'locate-1', candidate='N4')
        rca.note(run, 'locate-1', candidate='N2')
        html, text = self.page(run)
        card = html[html.index('<section class="card root"'):html.index('<section class="card data"')]
        self.assertNotIn('提交 2 次', card)
        self.assertIn('该处定位共提交 2 次，其间根因步骤有过调整。', self.part(html, 'process')[0])

    def test_a_round_that_was_stopped_is_a_report_too(self):
        t = plain_trace()
        t['nodes'][0].update(status='aborted', output=None)
        run = self.run_of(t)
        rec = stages.Record(run)
        rca.keep(run, 'symptom', stock(rec, '中途中断', '无法核实', signs=[dict(id=g['id'], related=False, why='用户主动中止，中止之前的步骤没有出错') for g in rec.fact['signs']]))
        rec, got, _ = rca.progress(run)
        self.assertIn('无需定位，直接生成报告', rca.following(run, rec, got))
        html, text = self.page(run)
        for said in ('本轮在完成之前被中断，中断之前未发现需要定位的问题', '执行中途中断', '本轮在完成之前被用户或系统中断，中断之前的步骤未发现需要定位的问题'):
            self.assertIn(said, text)
        self.assertNotIn('现有记录不足以判断目标是否达成', text)
        self.assertIn('<span class="chip soft">执行中途中断</span>', html)


if __name__ == '__main__':
    unittest.main()
