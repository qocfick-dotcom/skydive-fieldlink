"""Exercise the real C2C parser and relay with an isolated fake transport."""
import asyncio,json,sys,tempfile,time,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import channel,relay,fieldlink_mcp,metrics
from common import ms,keyhash

class Control(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home=Path(d.name)/'R7'
        self.home.mkdir()
        for p in (patch.object(relay,'HOME',self.home),patch.object(fieldlink_mcp,'HOME',self.home),
                  patch.object(relay,'R7',self.home.parent/'Lab'),patch.object(channel,'state')):
            p.start();self.addCleanup(p.stop)
        self.r=r=relay.Relay(self.home,lambda *_:None)
        self.q=q=r.qq=channel.QQ.__new__(channel.QQ)
        q.telemetry=dict(received=0,accepted=0,drops=0)
        q.owner='owner-A'
        q.api=NS(post_c2c_message=AsyncMock(return_value={'id':'private-post-id'}))
        q.handler=r.handle
        q.online=True;q.fatal=False
        r.authorized=True;r.grant_at=ms()-3000
        r.since=ms()-150000;r.until=ms()+360000
        r.running=True;r.last_id='42a5c000';r.count=8
        r.started=time.monotonic()
        self.event=dict(id='private-message-id',author={'user_openid':q.owner},content='状态',timestamp=ms()//1000)
    async def send(self,**overrides):
        await self.q.accept('C2C_MESSAGE_CREATE',dict(self.event,**overrides))
    def trace(self):
        return fieldlink_mcp.fieldlink_trace(keyhash(self.q.owner,self.event['id'])[:8])
    async def test_status_during_job(self):
        self.r.job=asyncio.current_task()
        self.r.gate.event=prior=object()
        await self.send()
        self.assertEqual(self.r.last_id,'42a5c000')
        self.assertEqual(self.r.count,8)
        self.assertIs(self.r.gate.event,prior)
        self.assertIs(self.r.job,asyncio.current_task())
        self.assertIsNone(self.r.last_metrics)
        item=self.trace()
        self.assertEqual(item['kind'],'qq_status')
        self.assertEqual(item['state'],'complete')
        self.assertEqual(item['delivery'],'acknowledged')
        self.assertEqual(item['confirmations'],0)
        self.assertTrue(item['qq_http']['result']['complete'])
        self.assertIn('result_ack_ms',item)
        self.assertIn('sent_to_receive_ms',item)
        self.assertNotIn('qq_original',item)
        self.assertEqual(fieldlink_mcp.fieldlink_trace(item['id'],True)['qq_original']['text'],'状态')
        self.assertEqual(self.q.telemetry['acknowledged'],1)
        self.assertEqual(self.r.qq_events[0]['delivery'],'acknowledged')
        self.assertIn(item['id'],self.q.api.post_c2c_message.await_args.args[1].content)
        self.assertEqual(metrics.recent(self.home)[0]['id'],item['id'])
        log=next(self.home.glob('task-*.json')).read_text('utf8')+json.dumps(self.r.qq_events)
        for s in ['状态','owner-A','private-post-id','private-message-id']:self.assertNotIn(s,log)
    async def test_duplicate_never_reposts(self):
        await self.send()
        await self.send()
        self.q.api.post_c2c_message.assert_awaited_once()
        self.assertEqual(self.r.qq_events[0]['route'],'duplicate')
        self.assertEqual(self.trace()['state'],'complete')
    async def test_failure_not_success(self):
        self.q.api.post_c2c_message.return_value={}
        await self.send()
        self.assertEqual(self.trace()['delivery'],'unknown')
        self.assertEqual(self.trace()['failed_stage'],'delivering')
        self.assertEqual(self.q.telemetry['unconfirmed'],1)
        self.assertNotIn('result_ack_ms',self.trace())
        self.q.api.post_c2c_message.assert_awaited_once()
    async def test_no_authorization_needed_for_status(self):
        self.r.authorized=False
        await self.send()
        self.assertFalse(self.trace()['authorized_at_receipt'])
        self.assertEqual(self.trace()['delivery'],'acknowledged')
        self.assertFalse(self.r.authorized)
    async def test_rejected_before_task(self):
        await self.send(timestamp=ms()-105000)
        await self.send(timestamp=ms()-180000)
        await self.send(timestamp=ms()+8000)
        self.assertEqual([e['route'] for e in self.r.qq_events],['clock_ahead','outside_session','expired'])
        self.q.api.post_c2c_message.assert_not_awaited()
        self.assertFalse(metrics.recent(self.home))
    async def test_filtered_and_malformed(self):
        await self.send(author={'user_openid':'other'})
        await self.send(author={})
        self.assertEqual(self.q.telemetry['filtered'],1)
        self.assertEqual(self.q.telemetry['malformed'],1)
        self.assertEqual(self.q.telemetry['accepted'],0)
        self.assertEqual(self.r.qq_events,[])
        self.q.api.post_c2c_message.assert_not_awaited()
    async def test_receipt_and_approval_are_separate(self):
        await self.send(content='确认 DEADBEEF')
        self.assertEqual(self.r.qq_events[0]['route'],'approval_control')
        self.assertFalse(metrics.recent(self.home))
        await self.send(content='最近耗时',id='latency')
        self.assertEqual(metrics.recent(self.home)[0]['kind'],'qq_latency')
        self.assertEqual(self.r.count,8)
        self.assertNotIn('DEADBEEF',json.dumps(self.r.qq_events))
    async def test_audit_cannot_block_reply(self):
        with patch.object(relay,'save',side_effect=OSError()):
            await self.send()
        self.q.api.post_c2c_message.assert_awaited_once()
        self.assertEqual(self.r.qq_events[0]['delivery'],'acknowledged')
    async def test_bounded_route_history(self):
        for i in range(22):await self.send(id=str(i),timestamp=ms()-170000)
        self.assertEqual(len(self.r.qq_events),16)
        self.assertEqual(self.q.telemetry['accepted'],22)
        self.assertEqual(channel.snapshot(self.q.telemetry)['tasks'],0)
