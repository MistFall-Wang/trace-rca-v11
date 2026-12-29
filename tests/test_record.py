"""The record layer: restoring a trace, the facts the program finds, reading, and masking.
Only synthetic records are used."""
import copy
import json
import random
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import facts,rca,reader,wording
from observable import clean
from prepare import FOLDER,prepare,save
from scan import read

REF=ROOT/'references'

class Case(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.dir=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)

    def run_of(self,trace=None,name='run',**extra):
        """Prepare a trace. The order example is used when none is given."""
        if trace is None:src=REF/'example-trace.json';extra.setdefault('previous',[REF/'example-previous.json'])
        else:src=self.dir/(name+'.json');src.write_text(json.dumps(trace,ensure_ascii=False),encoding='utf8')
        run=self.dir/name;self.info=prepare(src,run,**extra);save(run/FOLDER/'seal.json',rca.seal(run))
        return run

def plain_trace(n=1,**root):
    """One lookup per call, all results delivered, then a truthful answer."""
    nodes=[dict(dict(id='r',kind='root',input='查一下库存。',output='库存是 5。'),**root)];talk=[dict(role='user',content='查一下库存。')]
    for i in range(n):
        c=f'c{i}'
        nodes+=[dict(id=f'm{i}',kind='model',parent_id='r',input=list(talk),output='现在去查询库存',calls=[c]),dict(id=f't{i}',kind='tool',name='stock',parent_id='r',call_id=c,input={'sku':'A'},output='库存还有 5 件')]
        talk.append(dict(role='tool',tool_call_id=c,content='库存还有 5 件'))
    nodes.append(dict(id='z',kind='model',parent_id='r',input=list(talk),output=nodes[0]['output']))
    return dict(trace_id='plain',nodes=nodes)

class Reading(Case):
    def test_folder_search_picks_the_latest_earlier_turn_of_the_same_session(self):
        folder=self.dir/'exports';folder.mkdir();base=read(REF/'example-previous.json')
        for name,tid,sid,hour in (('older','o1','demo-session','07'),('near','o2','demo-session','08'),('late','o3','demo-session','11'),('other','o4','someone-else','08')):
            t=json.loads(json.dumps(base).replace('T09:','T'+hour+':'));t.update(trace_id=tid,session_id=sid);(folder/(name+'.json')).write_text(json.dumps(t),encoding='utf8')
        (folder/'broken.json').write_text('{',encoding='utf8')
        self.run_of(previous=[folder]);self.assertEqual(self.info['previous'],['o2'])

    def test_wrong_session_or_later_turn_is_refused(self):
        p=self.dir/'p.json';t=read(REF/'example-previous.json');t['session_id']='another';p.write_text(json.dumps(t),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'同一会话'):self.run_of(previous=[p])
        p.write_text(json.dumps(read(REF/'example-previous.json')).replace('T09:','T10:'),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'必须早于这次'):self.run_of(previous=[p],name='b')

class Following(Case):
    def test_an_earlier_trace_cannot_be_the_next_one(self):
        with self.assertRaisesRegex(ValueError,'必须晚于'):self.run_of(following=REF/'example-previous.json')

class Page(Case):
    def test_secrets_stay_out(self):
        t=plain_trace();t['nodes'][2]['output']='库存还有 5 件\napi_key: abcd1234efgh\nDB_PASS=qwerty9876\npostgres://bob:pa55word@db/x\n联系 someone@example.com，目录 /Users/alice/work/a.txt，属主 alice staff'
        run=self.run_of(t);shown=(run/'display.json').read_text(encoding='utf8')
        for s in ('abcd1234efgh','qwerty9876','pa55word','someone@example.com','alice'):self.assertNotIn(s,shown)

class Facts(Case):
    def test_delivery_is_compared_with_later_requests(self):
        t=plain_trace(2);t['nodes'][3]['input'][1]['content']='库存还有 6 件';t['nodes'][5]['input'].pop(1);run=self.run_of(t);fact=read(run/'facts.json')
        self.assertEqual({k:v['state'] for k,v in fact['delivery'].items()},{'N3':'different','N5':'same'})
        self.assertEqual(fact['last'][0]['missing'],['N3']);self.assertEqual(fact['endings'][0]['state'],'same')

    def test_every_failure_in_one_return_is_listed(self):
        t=plain_trace();t['nodes'][2]['output']='exit_code: 2\nTraceback (most recent call last):\n  File "a.py", line 3\nAssertionError: 少了一组\ngrep: out.md: No such file or directory'
        what=[s['what'] for s in read(self.run_of(t)/'facts.json')['signs'] if s['kind']=='report'];self.assertEqual(what,['脚本报错：“AssertionError: 少了一组”。退出码：2','工具返回包含异常提示：“grep: out.md: No such file or directory”。退出码：2'])

    def test_search_ignores_differences_in_spacing(self):
        import contextlib,io,reader
        t=plain_trace();t['nodes'][2]['output']='Baseline  Performance |\n CPU';run=self.run_of(t)
        with contextlib.redirect_stdout(io.StringIO()) as out:reader.find(run,'baseline performance | cpu')
        self.assertIn('N3 /output',out.getvalue())

    def test_partial_input_is_noticed_from_the_usage(self):
        t=plain_trace();t['nodes'][1]['usage']=dict(input=500,input_cached_tokens=40000,output=10,total=40510);t['nodes'][3]['usage']=dict(input=60,output=10)
        fact=read(self.run_of(t)/'facts.json');self.assertEqual([fact['inputs'][k]['state'] for k in ('N2','N4')],['partial','full']);self.assertEqual(fact['inputs']['N2']['read'],40500)

    def test_exports_that_kept_only_ids(self):
        t=plain_trace();t['nodes'][3]['input']=[dict(role='tool',tool_call_id='c0',markers=['x'])];fact=read(self.run_of(t)/'facts.json')
        self.assertEqual(fact['delivery']['N3']['state'],'id_only');self.assertEqual(fact['inputs']['N4']['state'],'missing')

    def test_one_kind_of_failure_keeps_its_different_wordings(self):
        t=plain_trace(3)
        for i,w in ((2,'by 10.0.0.1 port 22'),(4,'by UNKNOWN port 65535'),(6,'by UNKNOWN port 65535')):t['nodes'][i]['output']='Connection closed '+w
        fact=read(self.run_of(t)/'facts.json');fact['signs']=[s for s in fact['signs'] if s['kind']=='report'];self.assertEqual(len(fact['signs']),1);self.assertIn('10.0.0.1 port 22”（1 条）、“Connection closed by UNKNOWN port 65535”（2 条）',fact['signs'][0]['what'])

    def test_names_inside_longer_words_are_masked(self):
        t=plain_trace();t['nodes'][2]['output']='库存还有 5 件 /Users/walter/x local.agent.walter.3000 walter_dev';self.assertNotIn('walter',(self.run_of(t)/'display.json').read_text(encoding='utf8'))
        for i,out in enumerate(('-rw-r--r--@ 1 hanako  staff   622K Dec 24 06:42 a.htm\nhanako 在线','C:\\Users\\hanako\\a.txt HANAKO')):
            t=plain_trace();t['nodes'][2]['output']='库存还有 5 件 '+out;self.assertNotIn('hanako',(self.run_of(t,name=f'w{i}')/'display.json').read_text(encoding='utf8').casefold())

    def test_other_message_shapes(self):
        for s in ([dict(role='user',content=[dict(type='tool_result',tool_use_id='a',content='x')])],[dict(type='function_call_output',call_id='a',output='x')]):self.assertEqual(list(facts.tool_results(s)),[('a','x')])

    def test_internal_labels_and_product_names(self):
        codes=wording.codes_of({'x1':dict(alias='R01'),'x3':dict(alias='T4'),'0123456789012345':dict(alias='F12')},{'x1':'N8','x3':'N2'},'GCP 的 N2 机型')
        # The export's own numbering is shown to nobody, so R01, T4 and G20 in a sentence are the user's words.
        for s in ('按下 F12 快捷键无响应','部署在 T4 GPU 节点','查询 T1 航站楼','用 e2-medium 机型','N2 比 E2 贵','G20 峰会的报表','T4 显存不够','R01 号机房'):self.assertFalse(wording.mentions_code(s,codes),s)
        for s in ('见 N8','节点 N8','证据 F12','参考 0123456789012345','见 E3'):self.assertTrue(wording.mentions_code(s,codes),s)

class Records(Case):
    def fact(self,t,name='run',**extra):return read(self.run_of(t,name,**extra)/'facts.json')

    def test_late_and_lost_returns_are_told_apart(self):
        t=plain_trace(3);t['nodes'][3]['input'].pop(1);fact=self.fact(t);self.assertEqual(fact['delivery']['N3']['state'],'late')
        t=plain_trace(2)
        for i in (3,5):t['nodes'][i]['input']=[m for m in t['nodes'][i]['input'] if m.get('tool_call_id')!='c0']
        self.assertEqual(self.fact(t,'b')['delivery']['N3']['state'],'absent')

    def test_times_in_seconds_milliseconds_and_without_a_zone(self):
        base=1767603600
        for name,a,b in (('s',base,base+5),('ms',base*1000,base*1000+5000),('z','2026-01-05T09:00:00','2026-01-05T09:00:05')):
            t=plain_trace();t['nodes'][0].update(started_at=a,ended_at=b);run=self.run_of(t,name);self.assertEqual(read(run/'display.json')['profiles'][0]['duration'],5000,name)

    def test_an_option_written_as_program_text_is_still_found(self):
        ask="tools.ask({'question':'要不要直连？','options':['切换直连','继续使用当前代理']})"
        t=plain_trace(2);t['nodes'][2].update(name='ask',input=ask,output='已回复');t['nodes'][3]['input'][1]['content']='已回复';t['nodes'][5]['input'][1]['content']='已回复';t['nodes'][0]['selection']='切换直连'
        self.assertEqual(self.fact(t)['answers'][0]['asked'],'N3')

    def test_every_exit_code_and_silent_failure_is_reported(self):
        t=plain_trace();t['nodes'][2]['output']='exit_code: 0\nConnection closed by 10.0.0.1 port 22';self.assertIn('退出码：0（仅凭退出码容易误判为成功）',self.fact(t)['signs'][0]['what'])

class FirstScreen(Case):
    def test_passwords_in_commands_and_plain_words(self):
        for t in ('curl -u admin:hunter2xK9 https://h','mysql -uroot -phunter2xK9 db','sshpass -p hunter2xK9 ssh h','密码是 hunter2xK9','wss://h/x?key=hunter2xK9','https://h/x#access_token=hunter2xK9','password:\nhunter2xK9'):self.assertNotIn('hunter2xK9',clean(t),t)
        self.assertNotIn('13800001111',clean('电话 13800001111'));self.assertNotIn('zhangsan',clean('ls /Users/zhangsan'))
        for t in ('Basic validation of input','authorization boundaries','call_dd13800001111b','token:\n\n- "fast','total_tokens: 41420','https://example.com/home/index'):self.assertEqual(clean(t),t)

    def test_the_counts_of_one_failure_add_up(self):
        """The total stands first. Records that failed without a line of their own are counted too, or the parts come out short."""
        t=plain_trace(3);crash='Traceback (most recent call last):\n  File "check.py", line 3, in <module>\n'
        for i,w in ((2,crash+'AssertionError'),(4,crash+"AssertionError: ('process', 770)"),(6,'Script failed')):t['nodes'][i]['output']=w
        sign=next(s for s in read(self.run_of(t)/'facts.json')['signs'] if s['what'].startswith('脚本报错'))
        self.assertEqual(sign['what'],"脚本报错，共 3 条记录：“AssertionError”（1 条）、“AssertionError: ('process', 770)”（1 条），其余 1 条未给出具体报错行")
        self.assertEqual((len(sign['nodes']),sign['brief']),(3,'脚本报错：AssertionError 等'))


class Edges(Case):
    def test_more_ways_to_say_that_it_failed(self):
        for i,text in enumerate(('sudo: a password is required',"'pmset' must be run as root",'--- FAIL: TestLookup (0.00s)','panic: runtime error','src/a.ts(3,5): error TS2345: Argument','curl: (7) Failed to connect','404 Not Found','权限不足，无法访问该仓库','{"ok": false}','{"returncode": 1, "stderr": "boom"}')):
            t=plain_trace();t['nodes'][2]['output']=text;self.assertTrue(read(self.run_of(t,f's{i}')/'facts.json')['signs'],text)

    def test_exit_codes_are_counted_by_record(self):
        t=plain_trace(3);t['nodes'][2]['output']='exit_code: 0\noutput: kex_exchange_identification: Connection closed by remote host\nConnection closed by 10.0.0.1 port 22'
        t['nodes'][4]['output']='exit_code: 255\noutput: Connection closed by 10.0.0.1 port 22';t['nodes'][6]['output']='exit_code: 7\noutput: curl: (7) Failed to connect to 10.0.0.1 port 22';fact=[s for s in read(self.run_of(t)/'facts.json')['signs'] if s['kind']=='report']
        self.assertEqual(len(fact),2);self.assertIn('涉及 2 条记录。退出码：0（1 条）、255（1 条）。其中退出码为 0 的记录，仅凭退出码容易误判为成功',fact[0]['what']);self.assertIn('curl: (7) Failed',fact[1]['what'])

    def test_a_crash_names_its_error(self):
        t=plain_trace();t['nodes'][2]['output']='Traceback (most recent call last):\n  File "<string>", line 1, in <module>\njson.decoder.JSONDecodeError: Expecting value: line 1';self.assertEqual(read(self.run_of(t)/'facts.json')['signs'][0]['what'],'脚本报错：“json.decoder.JSONDecodeError: Expecting value: line 1”')

    def test_searching_for_several_words_shows_each(self):
        import contextlib,io,reader
        t=plain_trace();t['nodes'][2]['output']='订单 token '+'普通内容 '*60+'联系人张三';run=self.run_of(t)
        with contextlib.redirect_stdout(io.StringIO()) as out:reader.find(run,'token,张三')
        self.assertIn('联系人张三',out.getvalue())

    def test_masks_neither_leak_nor_eat_the_text(self):
        for t in ('**密码**：Hunter2Pass99','| 密码 | Hunter2Pass99 |','<password>Hunter2Pass99</password>','密码改成了 Hunter2Pass99','curl -X POST \\\n  -u admin:Hunter2Pass99 https://h',"mysql -uroot -p'Hunter2Pass99' shop",'docker login -u x -p Hunter2Pass99 r.io','redis-cli -a Hunter2Pass99 ping','echo Hunter2Pass99 | sudo -S ls','DB_PWD=Hunter2Pass99'):self.assertNotIn('Hunter2Pass99',clean(t),t)
        for t in ('订单 15012345678 和订单 15012345679','hw.memsize: 17179869184','输入 token：12,345 个','密码：至少 8 位，包含字母和数字',"app.get('/home/orders', list)",'docker run -u 1000:1000 --name mysql -p3306:3306 mysql','cp a /Users/Shared/ && ls'):self.assertEqual(clean(t),t)
        self.assertEqual(clean('见 https://a.com/d?id=1，先备份。[说明](https://a.com/d?id=2)会清空数据'),'见 https://a.com/d?id=1，先备份。[说明](https://a.com/d?id=2)会清空数据')
        # The parameters of an address are often the input that went wrong. Only credentials are hidden.
        self.assertEqual(clean('GET https://api.shop.com/orders?order_id=81&page=2'),'GET https://api.shop.com/orders?order_id=81&page=2')
        self.assertEqual(clean('https://x.io/cb?access_token=abcd1234efgh&state=9&code=Zx81'),'https://x.io/cb?access_token=（已隐藏）&state=9&code=（已隐藏）')
        self.assertEqual(clean('https://s3.x.com/f.csv?X-Amz-Signature=0a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d&v=aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6'),'https://s3.x.com/f.csv?X-Amz-Signature=（已隐藏）&v=（已隐藏）')
        self.assertEqual(clean('先沿用旧报价\n</think>\n\n现在去查'),'[已隐藏内部推理]\n\n现在去查');self.assertEqual(clean('写成 `</think>` 就行'),'写成 `</think>` 就行')

    def test_long_records_do_not_slow_the_masks_down(self):
        import time
        for text in ('a.b-'*60000,'data:'*50000,'http://'*40000,'curl x '*30000):
            start=time.time();clean(text);self.assertLess(time.time()-start,3,text[:12])

if __name__=='__main__':
    unittest.main()
