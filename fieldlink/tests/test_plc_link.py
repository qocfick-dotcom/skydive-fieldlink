"""Read-only planner regression tests. No desktop, QQ or PLC connection."""
import sys,unittest,time
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from plc_link import Link,Halt,step,verified_blocks,fixed_request,enabled,TOOLS
from block_read import metadata,BlockRead
from editor_catalog import View
import metrics
EID='evt_'+'5'*32
SIG=('broker',100,120,'here','PLC',None,3)
PLAN=[step('resolve',query='FC4',kinds=['block'],limit=24)]
def target(**args):return dict(target=dict(pid=120,project='here',plc='PLC'),generation=3,**args)
def index():
    return target(total=1,items=[dict(kind='block',name='Init',type='FC',number=4,observed_at=time.time())])
class Queries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls=[]
        self.rec={}
        self.client=N(fixed_tools={'superplc':TOOLS})
        self.r=N(show=lambda *a:None)
        self.link=Link(self)
        self.link.observe(dict(server_version='3.0.0',service=dict(generation=3)))
        self.rows=[dict(tool='superplc_resolve',result=dict(ok=True,action='resolve',data=index()))]
        self.job=dict(state='succeeded',queue_ms=2,execution_ms=4,result=dict(ok=True,action='batch',data=target(items=self.rows)))
    def live(self):return True
    async def raw(self,server,tool,args,timeout):
        self.calls.append(tool)
        self.assertTrue(fixed_request(tool,args,self.link.pending))
        if tool=='superplc_submit':
            reply=dict(ok=True,action='submit',tool='superplc_batch',event_id=EID,status='accepted')
        else:
            j=dict(tool='superplc_batch',event_id=EID,lane='tia',state='queued',stage='wait')
            if len(self.calls)>2:j.update(self.job)
            reply=dict(ok=True,action='job',data=j)
        return dict(structuredContent=reply)
    async def execute(self):return await self.link.job(PLAN,SIG,self.rec)
    async def test_single_submit(self):
        data,=await self.execute()
        self.assertEqual(self.calls,['superplc_submit','superplc_job','superplc_job'])
        self.assertEqual(metadata(data,'block','FC4')['items'][0]['code'],'FC4')
        d=metrics.compact(self.rec)
        self.assertEqual((d['batch_calls'],d['plc_event'],d['plc_execution_ms'],d['plc_polls']),(1,EID,4,2))
        self.assertNotIn('Init',str(d))
    async def test_no_duplicate_unknown(self):
        self.job['event_id']='evt_'+'6'*32
        with self.assertRaises(Halt):await self.execute()
        self.assertEqual(self.calls.count('superplc_submit'),1)
        self.assertEqual(self.rec['plc_state'],'unknown')
    async def test_partial(self):
        self.rows.clear()
        with self.assertRaises(Halt):await self.execute()
    async def test_old_epoch(self):
        self.rows[0]['result']['data']['generation']=1
        with self.assertRaises(Halt):await self.execute()
    async def test_target_switched(self):
        self.job['result']['data']['target']['pid']=999
        with self.assertRaises(Halt):await self.execute()
    async def test_busy(self):
        self.link.pending=EID
        with self.assertRaises(Halt):await self.execute()
        self.assertFalse(self.calls)
    async def test_resolve_number(self):
        async def verify(ctx,path):return
        views=[View('block','FC4','FC4',explicit_code=True)]
        run=N(rec={},checkpoint=lambda:None,verify_context=verify)
        await BlockRead.resolve_missing(run,views,self.link,dict(identity=SIG),None)
        self.assertEqual(views[0].target,'Init [FC4]')
    def test_stale_metadata(self):
        row=index()
        row['items'][0]['observed_at']-=200
        with self.assertRaises(Halt):metadata(row,'block','FC4')
    def test_no_nested_writes(self):
        for tool in ['download','batch','submit','s7_write','compile']:
            self.assertFalse(fixed_request('superplc_submit',dict(priority='interactive',tool='superplc_batch',
                arguments=dict(steps=[step(tool)])),None))
        self.assertFalse(fixed_request('superplc_job',dict(event_id=EID,wait_ms=900),None))
    def test_restricted(self):
        with patch.object(Path,'read_text',return_value='[mcp_servers.superplc.tools.superplc_submit]\napproval_mode="prompt"'):
            self.assertFalse(enabled(Path()))
        self.link.observe(dict(server_version='2.9',service={'generation':3}))
        self.assertIsNone(self.link.version)
    def test_mismatch(self):
        text='// SuperPLC block export: Init\n// kind: SCL_SOURCE\n// meta\n// number: 4\n// type: FC\nBEGIN'
        row=dict(name='Init',source=text,offset=0,truncated=False,length=len(text),number=4,type='FC')
        for label,change in [('FC5',{}),('DB4',{}),('FC4',dict(truncated=True)),('FC4',dict(length=3))]:
            with self.assertRaises(Halt):verified_blocks(dict(items=[dict(row,**change)]),
                        [View('block','Init','Init ['+label+']',explicit_code=True)])
        self.assertEqual(verified_blocks(dict(items=[row]),[View('block','Init','Init [FC]')])[0]['code'],'FC4')
    async def test_stale_hint_requires_two_matching_proofs(self):
        async def verify(ctx,path):pass
        run=N(rec={},checkpoint=lambda:None,verify_context=verify)
        v=View('block','Init','Init [FC163]',('Auto',),Path('Init.scl'))
        items=[dict(name='Init',type='FC',number=4)]
        async def job(*a,**kw):return [rows]
        rows=index()
        rows['items'][0]['group_path']='程序块/Auto'
        async def check():
            return await BlockRead.reconcile_numbers(run,[v],items,N(job=job),dict(identity=SIG),None)
        self.assertEqual((await check())[0].target,'Init [FC4]')
        self.assertEqual(v.target,'Init [FC163]')
        rows['items'][0]['group_path']='程序块/Other'
        with self.assertRaises(Halt):await check()
        run.rec['change_stage']='binding'
        self.assertEqual((await check())[0],v)
