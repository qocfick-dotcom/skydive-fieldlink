"""Trace privacy, single delivery and live row readback without desktop input."""
import asyncio,sys,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from types import SimpleNamespace as NS
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'src'),str(root.parent/'adapter')]
import httpx,metrics,qq_timing as qq,tia_worker as w

class Network(unittest.IsolatedAsyncioTestCase):
    async def test_separate_reply_stages(self):
        async def request(req):
            trace=req.extensions['trace']
            await trace('connection.connect_tcp.started',{})
            await trace('connection.connect_tcp.complete',{})
            await trace('http11.receive_response_headers.started',{})
            await asyncio.sleep(.003)
            await trace('http11.receive_response_headers.complete',{})
            return httpx.Response(200,json={'id':'sensitive'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(request),
                event_hooks={'request':[qq.on_request],'response':[qq.on_response]}) as c:
            async def one(phase):
                rec={}
                with qq.measure(rec,phase):
                    await c.post('https://example.invalid/test',json={'message':'private'})
                out=metrics.compact(rec)['qq_http']
                self.assertEqual(list(out),[phase])
                self.assertTrue(out[phase]['new_connection'])
                self.assertTrue(out[phase]['complete'])
                self.assertEqual(out[phase]['status'],200)
                self.assertIn('response_ms',out[phase])
                self.assertNotIn('private',str(out))
                self.assertNotIn('sensitive',str(out))
            await asyncio.gather(one('result'),one('receipt'))
    async def test_dont_retry_ambiguous_response(self):
        n=0
        async def fail(req):
            nonlocal n
            n+=1
            raise httpx.ReadTimeout('timeout')
        r={}
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail),event_hooks={'request':[qq.on_request]}) as c:
            with self.assertRaises(httpx.ReadTimeout),qq.measure(r,'result'):
                await c.post('https://example.invalid/test')
        self.assertEqual(n,1)
        self.assertFalse(r['qq_http']['result']['complete'])
        self.assertIsNone(qq._current.get())
    def test_real_time_splits(self):
        r=metrics.compact(dict(opened_ms=13747,verified_ms=16138,result_ms=16142,result_ack_ms=27342))
        self.assertEqual([r[k] for k in ['editor_check_ms','to_reply_ms','qq_reply_ms','after_open_ms']],[2391,4,11200,13595])

class BlockCheck(unittest.TestCase):
    def setUp(self):
        n=self.n=w.Navigator.__new__(w.Navigator)
        n.path='site.ap20';n.plc='PLC';n.project='site';n.h=1;n.ident=(1,2);n.scope='test'
        n.guard=Mock();n.active=Mock(return_value=['Folder','Example']);n.input_at=7
        path=('site','PLC','程序块','Folder','Example [FC10]')
        n.rows=[(i,path[:i]) for i in range(1,6)]
        self.o=NS(accValue={i:'IndentLevel='+str(i)+';Text='+p[-1] for i,p in n.rows})
        self.o.accValue[0]='rows=5'
        n.remember_open(12,self.o,path)
        n.confirmation=(time.monotonic()+4,n.opened)
        for p in (patch.object(w.L,'grid',return_value=(12,self.o)),
                  patch.object(w,'win32api',NS(GetLastInputInfo=lambda:7)),
                  patch.object(w,'gui',NS(GetForegroundWindow=lambda:1,IsIconic=lambda h:False))):
            p.start();self.addCleanup(p.stop)
    def read(self):
        return self.n.confirm_open({},dict(view='project',foreground=True))
    def test_live_ancestors_and_tab(self):
        self.assertEqual(self.read()['block_paths'],[['Folder','Example [FC10]']])
        self.o.accValue[4]='IndentLevel=4;Text=Other'
        self.assertIsNone(self.read())
    def test_changed_number(self):
        self.o.accValue[5]='IndentLevel=5;Text=Example [FC11]'
        self.assertIsNone(self.read())
    def test_wrong_editor(self):
        self.n.active.return_value=['Folder','Different']
        self.assertIsNone(self.read())
    def test_expired(self):
        self.n.confirmation=(time.monotonic()-1,self.n.opened)
        self.assertIsNone(self.read())
    def test_input(self):
        self.n.input_at=3
        with self.assertRaisesRegex(ValueError,'User input'):self.read()
