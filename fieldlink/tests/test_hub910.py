import sys,unittest,tempfile,asyncio
from pathlib import Path
from unittest.mock import patch,AsyncMock,Mock
from types import SimpleNamespace as Box
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import relay,field_agent,skydive_host,window_service as ui
from common import ms
from native import Halt
from execution import Run

class Hub(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        p=patch.object(relay,'HOME',root);p.start();self.addCleanup(p.stop)
        r=self.r=relay.Relay(root,lambda *_:None)
        r.hub='local'
        r.running=True
        r.since=ms();r.until=r.since+100000
        r.qq=Box(online=False,fatal=False,telemetry={'ready':ms(),'drops':1})
        self.f=r.field
        self.rec=dict(source='codex',id='12345678',received=ms(),field_service=self.f.sid,catalog_version=0)
    async def test_real_host_loop_transport_cycle(self):
        # Fault injection in a temporary receiver. No real account, panel or engineering session.
        r=self.r
        r.authorized=True
        r.qq=Box(online=True,fatal=False,telemetry=dict(ready=ms(),drops=0),close=AsyncMock())
        r.listen_qq=AsyncMock()
        r.restore=Mock()
        r.status=Mock()
        r.endpoint=Box(start=Mock(),close=AsyncMock())
        sid=r.field.sid
        with patch.object(relay,'R7',r.root):
            task=asyncio.create_task(r.run())
            try:
                await asyncio.sleep(.03)
                r.qq.online=False
                r.qq.telemetry['drops']=1
                await asyncio.sleep(.55)
                self.assertFalse(task.done())
                self.assertEqual(r.drops,1)
                self.assertFalse(r.qq_live())
                self.assertTrue(r.gate.live())
                r.qq.online=True
                r.qq.telemetry['ready']=ms()
                self.assertTrue(r.qq_live())
                self.assertEqual(sid,r.field.sid)
                r.endpoint.start.assert_called_once()
            finally:
                r.ending=True
                await asyncio.wait_for(task,3)
            r.endpoint.close.assert_awaited_once()
            self.assertFalse(r.authorized)
    def test_local_survives_drop(self):
        self.assertTrue(self.r.healthy())
        self.assertFalse(self.r.qq_live())
        self.r.mobile_job=True
        self.assertFalse(self.r.healthy())
        self.r.qq.online=True
        self.assertFalse(self.r.healthy())
        self.r.drops=1
        self.assertTrue(self.r.healthy())
        self.r.until=ms()-100
        self.assertFalse(self.r.healthy())
    async def test_stale_panel_cannot_grant(self):
        s=skydive_host.snapshot(self.r)
        self.r.local_grant=Mock()
        await skydive_host.control(self.r,dict(s,sid='old',command='grant'))
        self.r.local_grant.assert_not_called()
        await skydive_host.control(self.r,dict(s,command='grant'))
        self.r.local_grant.assert_called_once()
    async def test_detached_host_state(self):
        self.r.authorized=True
        snap=skydive_host.snapshot(self.r)
        self.r.qq.online=True
        self.r.drops=1
        self.assertFalse(snap['online'])
        current=skydive_host.snapshot(self.r)
        self.assertTrue(current['online'])
        self.assertEqual(snap['sid'],current['sid'])
        self.assertTrue(self.r.gate.live())
    def test_generic_app(self):
        ui.check_scope('viewer-b','read viewer-b.exe',{})
        with self.assertRaises(Halt):ui.check_scope('viewer-b','read viewer-b-backup.exe',{})
        with self.assertRaises(Halt):ui.check_scope('viewer-b','read viewer-b.exe',dict(app_scope=['viewer-a']))
        for app in ['qq','cmd','siemens.automation.portal','pythonw','inoproshop','easybuilder pro','..\\application']:
            with self.assertRaises(Halt):ui.profile(app)
    def test_no_generic_submit(self):
        item=ui.norm(dict(app='viewer-a',role='button',name='Submit',op='press',expect='Done'))
        with self.assertRaises(Halt):ui.make_step(item,'t'*32,True,'Submit')
    def test_step_cannot_launder_authority(self):
        run=Run(self.f,self.rec,'read')
        run.start('fieldlink_step',{},1)
        for name in ('fieldlink_prepare','fieldlink_develop','fieldlink_hmi','fieldlink_show'):
            with self.assertRaises(Halt):run.start(name,{},2)
    def test_duplicate_without_progress(self):
        run=Run(self.f,self.rec,'read')
        run.guard('fieldlink_step',dict(a='1'))
        with self.assertRaises(Halt):run.guard('fieldlink_step',dict(a='1'))
        self.rec['desktop_actions']=['verified']
        run.guard('fieldlink_step',dict(a='1'))
    async def test_no_empty_success(self):
        self.r.authorized=True
        with self.assertRaises(Halt):await self.f.fulfill('codex','fieldlink_finish',dict(targets='-',station='-',outcome='verified'),self.rec,None,'')
    async def test_negative_observation_then_new_evidence(self):
        self.r.authorized=True
        rows=[dict(app='charmap',op='read',condition='visible',verified_by='observed',
              control=dict(name='A',role='checkbox',state='off',enabled=True))]
        self.r.skydive.windows.ordered=AsyncMock(side_effect=[ui.MissingEvidence('missing'),rows])
        a=await self.f.read('fieldlink_step',dict(steps=[1]),self.rec,'')
        self.assertFalse(a['input_sent'])
        await self.f.read('fieldlink_step',dict(steps=[2]),self.rec,'')
        answer,state=await self.f.fulfill('codex','fieldlink_finish',dict(targets='-',station='-',outcome='verified'),self.rec,None,'')
        self.assertEqual(state,'complete')
        self.assertIn('已关闭',answer)
        self.assertEqual(self.f.context_links()[0]['app'],'charmap')
        self.f.catalog_version+=1
        self.assertEqual(self.f.context_links(),[])
    async def test_uncertain_is_terminal(self):
        self.r.authorized=True
        self.r.skydive.windows.ordered=AsyncMock(side_effect=Halt('uncertain'))
        with self.assertRaises(Halt):await self.f.read('fieldlink_step',dict(steps=[1]),self.rec,'')
        self.assertFalse(self.f.notes)
    def test_step_has_no_terminal_fields(self):
        name,args=field_agent.checked(dict(tool='fieldlink_step',arguments=dict(steps=[dict(app='demo-b',name='Ready',role='Text',op='read')])))
        self.assertEqual(args['steps'][0]['role'],'text')
