import sys,unittest,asyncio
from pathlib import Path
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import skydive_mcp as m
import adapters,native,surface
from native import Halt
from desktop_runtime import Runtime

class Unified(unittest.IsolatedAsyncioTestCase):
    async def test_public_contract(self):
        names={t.name for t in await m.app.list_tools()}
        self.assertEqual(len(names),20)
        self.assertEqual(len(m.CAPS),57)
        self.assertTrue(set(m.skydive_catalog().values())<=names)
        self.assertEqual(m.endpoint('freefall_lab_session_start'),'skydive_visual')
        self.assertEqual(m.endpoint('freefall_execute'),'skydive_windows')
        for name in m.CAPS:
            self.assertEqual(m.skydive_catalog(name)['inputSchema'],m.CAPS[name]['inputSchema'])
    def test_approved_is_not_a_proxy(self):
        for name,args in [('freefall_lab_session_start',{}),('freefall_execute',{'steps':[]}),('freefall_status',{'hidden':True}),('system',{})]:
            with self.assertRaises(ValueError):m.validate(name,args,'skydive_read')
    def test_dependencies(self):
        with patch.object(Path,'read_text',return_value='[mcp_servers.skydive]\nenabled=true\n'):
            p=native.config('a'*32,limited=True,editor_only=True)['mcp_servers']
        self.assertFalse(p['skydive']['enabled'])
        self.assertIn('command',p['freefall'])
        self.assertNotIn('freefall_lab',p)
    def test_disabled_fails_closed(self):
        for extra in ('enabled=false','enabled=true\n[mcp_servers.freefall]\nenabled=true'):
            with patch.object(Path,'read_text',return_value='[mcp_servers.skydive]\n'+extra):
                with self.assertRaises(PermissionError):adapters.servers()
    def test_route(self):
        for d in (True,False):
            for l in (True,False):
                for v in (True,False):
                    for b in (True,False):
                        self.assertEqual(adapters.route(d,l,v,b)['route'],'stop' if b else 'dedicated_mcp' if d else 'freefall' if l else 'skydive' if v else 'stop')
    async def test_no_fallback(self):
        with patch.object(m,'session',return_value={'paused':True}),patch.object(m,'local') as ff:
            with self.assertRaises(ValueError):await m.skydive_windows('freefall_find',{'apps':['notepad']})
            ff.assert_not_called()
    async def test_no_private_capture_from_model(self):
        with self.assertRaises(Halt):
            await surface.run_surface(NS(executor=NS(windows=None)),{'source':'qq'},'state',{})
    async def test_visual_is_local(self):
        with patch.object(m,'surface',AsyncMock(return_value=dict(task_id='t',metrics={},sampled_at_ms=1,pid=1,visual=dict(ocr=[dict(text='ABC')])))),patch.object(m,'lab') as external:
            self.assertTrue((await m.skydive_see('s','t',[0,0,30,20],'ABC'))['observed'])
            self.assertFalse((await m.skydive_see('s','t',[0,0,30,20],'AB'))['observed'])
            self.assertIsNone((await m.skydive_see('s','t',[0,0,30,20]))['observed'])
            external.assert_not_called()
    async def test_batch_lifetime(self):
        r=Runtime.__new__(Runtime)
        r.host=NS(plan=None,lock=asyncio.Lock(),desktop=None,local=None)
        r.active=r.lease=None
        r.targets=NS(get=lambda k:None)
        live=set()
        async def sample(key,*rest):
            self.assertIsNotNone(r.active)
            live.add(key)
            await asyncio.sleep(.005)
            self.assertEqual(len(live),3)
            return key
        r._snapshot=sample
        self.assertEqual(await r.states(['b','c','a']),['b','c','a'])
        self.assertIsNone(r.active)
        r._snapshot=AsyncMock(side_effect=ValueError('window changed'))
        with self.assertRaises(ExceptionGroup):await r.states(['a','b'])
        self.assertIsNone(r.active)
