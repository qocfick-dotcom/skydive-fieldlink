"""An analysis thread that received source must not service another request."""
import asyncio,sys,unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock,patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import field_agent as f

class Rotation(unittest.IsolatedAsyncioTestCase):
    def setup_turn(self,live=True):
        r=NS(root=Path.cwd(),skydive=NS(stamp=lambda:('one',)),gate=NS(live=lambda:live))
        a=f.FieldAgent(r)
        a.stamp=('one',)
        a.client=old=NS(close=AsyncMock(),write=AsyncMock())
        a.pending=(dict(id='last'),old,'end')
        a.source_turn=True
        a.turns=3
        return a,old
    async def test_retire_before_next_task(self):
        a,old=self.setup_turn()
        stopped=asyncio.Event()
        old.close.side_effect=stopped.wait
        client=NS(close=AsyncMock(),connect=AsyncMock(),request=AsyncMock(return_value={
            'sandbox':{'type':'readOnly'},'thread':{'ephemeral':True,'id':'isolated'}}))
        with patch.object(f,'Native',return_value=client),patch.object(f,'can_read_blocks',return_value=False):
            try:
                await asyncio.wait_for(a.settle(dict(execution='complete')),1)
                await a.warm
                self.assertIs(a.client,client)
                self.assertEqual((a.turns,a.pending,a.source_turn),(0,None,False))
                client.connect.assert_awaited_once_with(no_tools=True)
                self.assertEqual(client.request.await_count,1)
                self.assertEqual(client.request.await_args.args[0],'thread/start')
                self.assertTrue(client.request.await_args.args[1]['ephemeral'])
                self.assertIsNone(a.drain)
                self.assertEqual(len(a.retiring),1)
            finally:
                stopped.set()
                await a.close()
        old.close.assert_awaited_once()
        client.close.assert_awaited_once()
    async def test_no_rewarm_after_expiry(self):
        a,old=self.setup_turn(False)
        with patch.object(f,'Native') as native:
            await a.settle({})
            await a.close()
            native.assert_not_called()
        old.close.assert_awaited_once()
    async def test_changed_project(self):
        a,old=self.setup_turn()
        a.stamp=('another',)
        with patch.object(f,'Native') as native:
            await a.settle({})
            await a.close()
            native.assert_not_called()
        old.close.assert_awaited_once()
    def client(self):
        return NS(close=AsyncMock(),connect=AsyncMock(),request=AsyncMock(return_value={
            'sandbox':{'type':'readOnly'},'thread':{'ephemeral':True,'id':'new'}}))
    async def test_prepare_during_analysis(self):
        a,old=self.setup_turn()
        n=self.client()
        with patch.object(f,'Native',return_value=n) as native,patch.object(f,'can_read_blocks',return_value=True):
            a.prepare_next()
            a.prepare_next()
            await a.spare[1]
            self.assertIs(a.client,old)
            self.assertTrue(a.source_turn)
            self.assertEqual(n.request.await_count,1)
            self.assertEqual(n.request.await_args.args[0],'thread/start')
            await a.settle({})
            await a.warm
            self.assertTrue(a.preloaded)
            self.assertIs(a.client,n)
            self.assertIsNone(a.spare)
            self.assertEqual(a.turns,0)
            native.assert_called_once()
            await a.close()
        n.close.assert_awaited_once()
        old.close.assert_awaited_once()
    async def test_revoke_during_warm(self):
        a,old=self.setup_turn()
        n=self.client()
        with patch.object(f,'Native',return_value=n):
            a.prepare_next()
            a.r.gate.live=lambda:False
            await a.settle({})
            await a.close()
        n.close.assert_awaited_once()
        self.assertIsNone(a.spare)
        self.assertIsNone(a.client)
    async def test_no_adoption_after_rebind(self):
        a,_=self.setup_turn()
        n=self.client()
        with patch.object(f,'Native',return_value=n),patch.object(f,'can_read_blocks',return_value=False):
            a.prepare_next()
            await a.spare[1]
            await a.settle({})
            a.r.skydive.stamp=lambda:('other',)
            with self.assertRaises(f.Halt):await a.warm
            self.assertIsNone(a.client)
            self.assertIsNone(a.spare)
            await a.close()
        n.close.assert_awaited_once()
    async def test_warm_failure_isolated(self):
        a,_=self.setup_turn()
        n=self.client()
        n.connect.side_effect=OSError()
        second=self.client()
        with patch.object(f,'Native',side_effect=[n,second]),patch.object(f,'can_read_blocks',return_value=False):
            a.prepare_next()
            await a.settle({})
            await a.warm
            self.assertIs(a.client,second)
            self.assertFalse(a.preloaded)
            self.assertIsNone(a.spare)
            await a.close()
        n.close.assert_awaited_once()
        second.close.assert_awaited_once()
