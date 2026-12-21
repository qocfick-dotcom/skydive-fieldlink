"""Synthetic workbench checks. No process selection, Windows input, or controller."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

import httpx
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'adapter'))
from workbench import Desk, Plan, matches

def plan():
    return Plan(label='定位',point='I1.0',steps=[
        dict(op='open',target='Signals [DB1]'),
        dict(op='member',target='Signals [DB1]',member='Reset'),
        dict(op='follow',target='Map [FC1]',member='Reset',access='write',line=7)])

class Workbench(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fg=patch('win32gui.GetForegroundWindow',return_value=11).start()
        self.verify=patch('workbench.verify',return_value=(11,55)).start()
        self.addCleanup(patch.stopall)
        p=SimpleNamespace(file=Path('Example.ap20'),station='OP1',plc='PLC',
                labels={'I1.0':'复位'},rows={'I1.0':{'symbol':'Reset'}},refs={},pages={},conflicts=set())
        self.nav=AsyncMock(return_value=dict(verified=True,steps=[]))
        self.d=Desk(SimpleNamespace(tia_navigate=self.nav),p,55,[plan()])
        self.d.host='127.0.0.1:19731'
        self.url='http://'+self.d.host
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.d.app),base_url=self.url,
                      headers={'X-Station':self.d.key,'Origin':self.url})
        self.addAsyncCleanup(self.client.aclose)
        self.act='/desk/action'

    async def test_web_limits(self):
        for hdr in [{'X-Station':'bad'},{'Host':'localhost'}]:
            self.assertEqual((await self.client.get('/station/desk',headers=hdr)).status_code,403)
        self.assertEqual((await self.client.post(self.act,json={'op':'stop'},headers={'Origin':'https://example.org'})).status_code,403)
        self.assertEqual((await self.client.get('/station/photo')).status_code,404)
        self.assertEqual((await self.client.get('/station/index')).json()['plc'],'PLC')
        self.assertNotIn(self.d.key,(await self.client.get('/station')).text)
        for body in [dict(op='run',slot=-1),dict(op='run',slot=True),dict(op='run',slot=0,x=4),
                     dict(op='ask',point='I1.0',text='external'),dict(op='type')]:
            r=await self.client.post(self.act,json=dict(body,token=self.d.token))
            self.assertEqual(r.status_code,400)
        self.nav.assert_not_awaited()

    async def test_one_time_point(self):
        payload=dict(token=self.d.token,op='ask',point='I1.0')
        self.assertEqual((await self.client.post(self.act,json=payload)).status_code,202)
        self.assertEqual((await self.client.post(self.act,json=payload)).status_code,409)
        with self.assertRaises(ValueError):self.d.reply('wrong','test')
        ticket=self.d.pending['id']
        self.d.reply(ticket,'ok')
        self.assertEqual(self.d.answer['text'],'ok')
        with self.assertRaises(ValueError):self.d.reply(ticket,'again')
        self.nav.assert_not_awaited()

    async def test_cancel_before_dispatch(self):
        with patch('win32api.GetLastInputInfo',return_value=100):
            x=dict(op='run',slot=0,token=self.d.token)
            self.assertEqual((await self.client.post(self.act,json=x)).status_code,202)
            self.assertEqual((await self.client.post(self.act,json=x)).status_code,409)
            await self.client.post(self.act,json={'op':'stop'})
            await self.d.job
            self.assertTrue(self.d.blocked)
            self.nav.assert_not_awaited()
            x['token']=self.d.token
            self.assertEqual((await self.client.post(self.act,json=x)).status_code,409)

    async def test_rebind(self):
        self.verify.return_value=(22,55)
        r=await self.client.post(self.act,json=dict(op='run',slot=0,token=self.d.token))
        self.assertEqual(r.status_code,409)
        self.nav.assert_not_awaited()

    async def test_route_rules(self):
        for steps in [[dict(op='select',target='Any')],[plan().steps[1]],[plan().steps[2]],
                      [dict(op='portal')],[dict(op='open',target='下载')]]:
            with self.assertRaises(ValueError):Plan(label='bad',steps=steps)
        self.d.p.conflicts={'I1.0'}
        with self.assertRaises(ValueError):Desk(self.d.bridge,self.d.p,55,[plan()])

    async def test_external_uses_inspect_only(self):
        a=dict(verified=True,active=['Signals'],foreground=True)
        dest=dict(verified=True,active=['Map'],line=7,selected=['Reset'],foreground=True)
        self.nav.side_effect=[a,dict(a,member='Reset'),dest]
        await self.d.perform(plan(),True)
        self.assertTrue(self.d.result['verified'])
        self.assertTrue(all(c.args[-1]==[] for c in self.nav.await_args_list))
        self.assertEqual([c.kwargs for c in self.nav.await_args_list],
                         [dict(brief=x) for x in ('open','member','follow')])
        for wrong in [dict(line=6),dict(active=['Other']),dict(selected=['Start']),dict(verified=False)]:
            self.assertFalse(matches(plan().steps[-1],dict(dest,**wrong)))

    async def test_external_transitions(self):
        self.fg.side_effect=[88,11,11,11,11,11]
        self.nav.side_effect=[dict(verified=False,issue='ValueError: Observation in transition'),
                              dict(verified=True,active=['Signals'],foreground=True),
                              dict(verified=False,stage='worker',issue='TimeoutError')]
        await self.d.perform(plan(),True)
        self.assertEqual(self.d.result['status'],'stopped')
        self.assertIn('TimeoutError',self.d.result['issue'])
        self.assertEqual(len(self.d.result['steps']),1)
        self.assertEqual(self.nav.await_count,3)
        self.assertTrue(all(c.args[-1]==[] for c in self.nav.await_args_list))

    async def test_observe_background(self):
        self.fg.return_value=90
        job=asyncio.create_task(self.d.perform(plan(),True))
        await asyncio.sleep(.16)
        self.d.halt.set()
        await job
        self.nav.assert_not_awaited()
        self.assertFalse(self.d.result['verified'])

    async def test_handoff_waits_for_editor(self):
        self.fg.side_effect=[88,88]+[11]*45
        with patch('win32api.GetAsyncKeyState',return_value=0),patch('win32api.GetLastInputInfo',return_value=1):
            await self.d.perform(plan(),False)
        self.assertTrue(self.d.result['verified'])
        self.assertGreaterEqual(self.d.result['handoff_ms'],4200)
        self.assertFalse(self.nav.await_args.kwargs['foreground'])
        self.nav.assert_awaited_once()

    async def test_handoff_interrupted(self):
        with patch('win32api.GetAsyncKeyState',return_value=0),patch('win32api.GetLastInputInfo',side_effect=[1,2]):
            await self.d.perform(plan(),False)
        self.assertTrue(self.d.blocked)
        self.assertIn('新输入',self.d.result['issue'])
        self.nav.assert_not_awaited()
