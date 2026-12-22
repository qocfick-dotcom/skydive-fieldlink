"""The resident agent can report metrics without rerunning engineering actions."""
import sys,unittest
from types import SimpleNamespace as NS
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import metrics,field_agent
from field_service import FieldService

class History(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid='e'*32
        self.h=metrics.TaskHistory(self.sid,'P')
        self.m=dict(id='abcd1234',project='P',source='qq',field_service=self.sid,
                    result_ms=930,result_ack_ms=1000,delivery='acknowledged',state='complete')

    def test_isolation(self):
        for delta in (dict(field_service='c'*32),dict(project='Q'),dict(source='codex'),
                      dict(delivery='unknown'),dict(state='starting'),dict(kind='task_trace'),
                      dict(field_tool='fieldlink_trace')):
            self.h.remember(dict(self.m,**delta))
        self.assertEqual(self.h.summary('qq'),[])
        self.h.remember(dict(self.m,source='codex',delivery='local',answer='private',request='private'))
        self.assertIsNone(self.h.get('qq','latest'))
        self.assertEqual(self.h.get('codex','latest')['id'],'abcd1234')
        self.assertNotIn('private',str(self.h.rows))

    def test_limit(self):
        for i in range(8):self.h.remember(dict(self.m,id=str(i).zfill(8)))
        self.assertEqual(len(self.h.summary('qq')),6)
        self.assertIsNone(self.h.get('qq','00000001'))
        self.assertEqual(self.h.get('qq','latest')['id'],'00000007')

    def test_net(self):
        a=dict(tool='superplc_change_transaction',via='qq',at=100,wait_ms=40)
        t=dict(tool=a['tool'],at=80,elapsed_ms=100)
        m=metrics.compact(dict(self.m,approvals=[a,dict(a,at=120,wait_ms=45)],
            tools=[a['tool'],a['tool']],tool_times=[dict(t,at=1,elapsed_ms=60),t]))
        self.assertEqual(m['approval_wait_ms'],65)
        self.assertEqual(m['excluding_approval_ms'],935)
        self.assertEqual([r['excluding_approval_ms'] for r in m['tool_breakdown']],[60,35])
        self.assertNotIn('excluding_approval_ms',metrics.compact(dict(self.m,approvals=[dict(a,wait_ms=None)])))

    async def test_terminal(self):
        self.h.remember(metrics.compact(self.m))
        svc=NS(history=self.h,check=lambda sid:self.assertEqual(sid,self.sid))
        tool,args=field_agent.checked(dict(tool='fieldlink_trace',arguments=dict(task_id='latest',reply_to='-')))
        record=dict(field_service=self.sid,source='qq')
        result,state=await FieldService.fulfill(svc,'qq',tool,args,record,None,'')
        self.assertEqual(state,'complete')
        self.assertIn('abcd1234',result)
        self.assertIn('0.07 秒',result)
        self.assertEqual(record['kind'],'task_trace')
        self.h.remember(dict(self.m,**record,id='12345678'))
        self.assertEqual(self.h.get('qq','latest')['id'],'abcd1234')
        _,state=await FieldService.fulfill(svc,'qq',tool,dict(task_id='12345678'),record,None,'')
        self.assertEqual(state,'unverified')
    def test_block_milestones(self):
        m=dict(self.m,kind='block_analysis',turn_started_ms=100,first_call_ms=400,read_complete_ms=710)
        self.h.remember(metrics.compact(m))
        text=metrics.trace_reply(self.h.get('qq','latest'))
        self.assertIn('等待模型调用工具  0.30 秒',text)
        self.assertIn('回读后至生成结果  0.22 秒',text)
    def test_exact_match_shown_first(self):
        from field_service import format_lookup
        row=dict(name='EX_DB',code='DB9',observed_at=1234567890,address='',language='',group_path='')
        rows=[row,dict(row,name='EX',code='FC9')]
        text=format_lookup(dict(items=rows,station='OP',query='ex',total=2))
        self.assertTrue(text.splitlines()[1].startswith('EX  FC9'))
        self.assertEqual(rows[0]['name'],'EX_DB')
