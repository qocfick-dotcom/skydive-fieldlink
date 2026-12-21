"""Source boundaries, validity and call transition checks for the R4 station reader."""
import asyncio
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fieldcall_suite import fixture, frame
from fieldcall.station import snapshot
from fieldcall.signals import Signals
from fieldcall.qwen_live import QwenLive
from io_watch import now_ms


class Samples(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = fixture(Path(folder.name))
        self.sig = Signals(self.p,lambda _:None)

    def test_edges_missing_and_resumed(self):
        now = now_ms()
        for offset, bit in [(-800,0),(-700,1),(-500,0)]:
            self.sig.image(frame(now + offset,bit),False)
        data=snapshot(self.p,self.sig)
        self.assertEqual(data["events"][0]["duration"],200)
        self.assertEqual(data["values"],{"I10.2":0})
        self.assertEqual(data["steps"][0]["reason"],"等待供料")
        self.assertEqual(data["alarms"][0]["text"],"示例超时")
        self.sig.image(frame(now-400,io={}),False)
        self.assertEqual(snapshot(self.p,self.sig)["values"],{})
        self.sig.image(frame(now-300,1),False)
        self.assertEqual(len(self.sig.recent),2)
        self.sig.image(frame(now-200,0),False)
        self.assertIsNone(snapshot(self.p,self.sig)["events"][0]["duration"])

    def test_verified_sparse_image_preserves_falling_edges(self):
        now = now_ms()
        for offset, bits in [(-600,{}),(-400,{"I10.2":1}),(-200,{})]:
            self.sig.image(frame(now+offset,io=bits),False,complete_sparse=True)
        current=snapshot(self.p,self.sig)
        self.assertEqual(current["events"][0]["duration"],200)
        self.assertEqual(current["values"]["I10.2"],0)
        self.sig.image(frame(now,io={},quality="bad"),False,complete_sparse=True)
        self.assertFalse(snapshot(self.p,self.sig)["values"])

    def test_conflict_and_stale(self):
        now=now_ms()
        self.sig.image(frame(now-200,1),False)
        self.sig.last_diag={"at":now-200,"lines":["ok"]}
        self.p.conflicts.add("I10.2")
        self.assertEqual(snapshot(self.p,self.sig)["values"],{})
        self.p.conflicts.clear()
        with patch("fieldcall.station.now_ms",return_value=now+30000):
            view=snapshot(self.p,self.sig)
            self.assertIsNone(view["diagnostic"])
            self.assertIsNone(view["alarms"])
            self.assertFalse(view["values"] or view["steps"] or view["ready"])
        self.assertIsNone(snapshot(self.p,None)["sampled"])

    def test_switching_to_simulation_never_pairs_live_edges(self):
        t=now_ms()
        self.sig.image(frame(t-300,1),False)
        self.sig.image(frame(t-100,0,source="sim"),True)
        view=snapshot(self.p,self.sig)
        self.assertEqual(view["source"],"sim")
        self.assertEqual(view["events"],[])


class Reconnect(unittest.IsolatedAsyncioTestCase):
    def test_gateway_voice_without_station_is_not_ready(self):
        server = dict(key="freefall", enabled=True, tools=0)
        health = dict(frontendMcp=dict(initialized=True,ok=True,servers=[server]))
        with self.assertRaises(RuntimeError):
            QwenLive.check_tools(health)
        server["tools"] = 2
        QwenLive.check_tools(health)
        health["frontendMcp"]["ok"] = False
        with self.assertRaises(RuntimeError):
            QwenLive.check_tools(health)

    async def test_field_audio_reconnect(self):
        q=QwenLive(SimpleNamespace(ended=False),{})
        q.ready=True
        q.ws=object()
        q.send=AsyncMock()
        async with q.media_lock:
            job=asyncio.create_task(q.send_audio(bytes(640),16000))
            await asyncio.sleep(0)
            q.ws=object()
        await job
        q.send.assert_not_awaited()
        self.assertIsNone(q.audio_ws)
