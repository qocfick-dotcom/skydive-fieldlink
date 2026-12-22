"""Synthetic read, preview and permission fixtures. No live accounts or controller writes."""
import sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import native,plc_queries,metrics
from common import ms

class Approvals(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        n=self.n=native.Native(self.root,lambda *_:None)
        n.gate=NS(live=lambda:True,ask=AsyncMock(return_value=True))
        n.grant=ms()+60000;n.thread='fixture';n.turn='one';n.write=AsyncMock()
        self.b=dict(pid=7,plc='PLC',path=str(self.root/'project.ap20'),at=ms())
        n.review.identity=self.b
        n.field_context=dict(plc=dict(plc_version='3.0.0'),stations=[dict(plc='PLC',project='project')])
        self.tools=plc_queries.TOOLS|{'superplc_project_tree','superplc_read_block','superplc_online_status'}
        allowed=patch.object(plc_queries,'profile',return_value=self.tools)
        allowed.start();self.addCleanup(allowed.stop)
    async def approval(self,tool,args):
        n=self.n
        n.inflight={'item':('superplc',tool,args)}
        await n.approve(dict(id=4,method='mcpServer/elicitation/request',params=dict(
            serverName='superplc',threadId=n.thread,turnId=n.turn,mode='form',message='tool',
            _meta=dict(codex_approval_kind='mcp_tool_call',tool_name=tool,tool_params=args))))
    def preview(self):
        self.name='superplc_change_transaction'
        self.a=dict(workspace_name='test',local_path=str(self.root),relative_paths=['f.scl'],compile=True,backup=True)
        (self.root/'f.scl').write_text('fixture')
        self.n.review.observe(dict(tool=self.name,arguments=dict(self.a,dry_run=True)),
            dict(status='dry_run_ok',dry_run=True,required_confirmation='FIXTURE',relative_paths=['f.scl']),self.b,True)
        self.n.review.observe(dict(tool='superplc_status'),{},self.b,True)
        self.n.review.observe(dict(tool='superplc_online_status'),dict(plc_name='PLC',online_state='Offline'),self.b,True)
    async def test_resolution_does_not_prompt(self):
        await self.approval('superplc_resolve',dict(query='Example',kinds=['block']))
        self.n.gate.ask.assert_not_awaited()
        self.assertEqual(self.n.prompts[0]['via'],'read_session')
    async def test_batch_after_executor_reset(self):
        self.n.field_context['plc']['plc_version']=None
        self.n.read_version='3.0.0'
        await self.approval('superplc_batch',dict(steps=[dict(tool='superplc_online_status'),
             dict(tool='superplc_inspect',arguments=dict(names=['Example']))]))
        self.n.gate.ask.assert_not_awaited()
        self.assertEqual(self.n.prompts[0]['via'],'read_session')
    async def test_local_requirement_retained(self):
        self.n.mandatory.add(('superplc','superplc_resolve'))
        await self.approval('superplc_resolve',dict(query='Example'))
        self.n.gate.ask.assert_awaited_once()
    async def test_read_batch_only(self):
        check=plc_queries.read_request
        steps=[dict(tool='superplc_inspect',arguments=dict(names=['Example']))]
        req=dict(tool='superplc_batch',arguments=dict(steps=steps))
        self.assertTrue(check('superplc_submit',req,self.tools,set()))
        self.assertFalse(check('superplc_submit',req,self.tools-{'superplc_read_block'},set()))
        steps.append(dict(tool='superplc_change_transaction'))
        self.assertFalse(check('superplc_submit',req,self.tools,set()))
        eid='evt_'+'4'*32
        self.assertFalse(check('superplc_job',dict(event_id=eid),self.tools,set()))
        self.assertTrue(check('superplc_job',dict(event_id=eid),self.tools,{eid}))
    async def test_missing_required_field_stops_before_qq(self):
        self.preview()
        with self.assertRaises(native.Halt):
            await self.approval(self.name,dict(self.a,dry_run=False))
        self.n.gate.ask.assert_not_awaited()
        self.assertEqual(self.n.prompts[0]['via'],'preview_mismatch')
    async def test_single_confirmation(self):
        self.preview()
        a=dict(self.a,dry_run=False,confirmation='FIXTURE')
        self.assertFalse(self.n.review.matches(self.name,dict(a,backup=False)))
        self.assertFalse(self.n.review.matches(self.name,dict(a,confirmation='other')))
        await self.approval(self.name,a)
        self.n.gate.ask.assert_awaited_once()
        self.assertFalse(self.n.review.matches(self.name,a))
        self.assertNotIn('FIXTURE',str(self.n.prompts))
    async def test_file_change_rejected(self):
        self.preview()
        (self.root/'f.scl').write_text('changed')
        self.assertFalse(self.n.review.matches(self.name,dict(self.a,dry_run=False,confirmation='FIXTURE')))
    async def test_no_preview_carry(self):
        self.preview()
        self.n.review.begin()
        self.assertFalse(self.n.review.plans)
    def test_approval_overlap(self):
        r=dict(result_ack_ms=161032,dispatch_path='codex',
            tool_times=[dict(tool='superplc_resolve',at=100,elapsed_ms=12538),
                        dict(tool='superplc_change_transaction',at=20000,elapsed_ms=17760)],
            approvals=[dict(tool='superplc_resolve',via='qq',at=103,wait_ms=11374),
                       dict(tool='superplc_change_transaction',via='qq',at=20001,wait_ms=14267)])
        m=metrics.compact(r)
        self.assertEqual(m['excluding_approval_ms'],135391)
        self.assertEqual([v['excluding_approval_ms'] for v in m['tool_breakdown']],[1164,3493])
        self.assertIn('135.39',metrics.receipt(dict(r,result_ms=159867)))
