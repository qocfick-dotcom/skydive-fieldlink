"""No-network contracts for the shared Codex conversation and camera handoffs."""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from fieldcall.codex_app import AppServer, LiveProblem, WriterBusy
from fieldcall.codex_live import CodexLive


class Audio(unittest.TestCase):
    def test_mobile_response_alignment(self):
        import io

        import av
        import numpy as np
        from fieldcall.media import mobile_audio

        for n in (1920, 11520):
            x = np.rint(np.sin(2 * np.pi * np.arange(n) * 440 / 24000) * 13000).astype("<i2")
            data = mobile_audio(x.tobytes())
            with av.open(io.BytesIO(data)) as mp3:
                y = np.concatenate([z.to_ndarray()[0] for z in mp3.decode(audio=0)])
            self.assertIn(len(y) - n, (0, 529))
            self.assertGreater(np.corrcoef(x, y[-n:])[1, 0], 0.98)
            if n == 11520:
                self.assertLess(len(data), len(x.tobytes()) / 10)


class Binding(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.tid = str(uuid4())
        self.app = AppServer(self.tid, self.root)
        self.info = {"thread": {"id": self.tid, "cwd": str(self.root), "status": {"type": "notLoaded"}}}

    async def test_resume_exact_thread(self):
        self.app.request = AsyncMock(
            side_effect=[self.info, {"data": [{"status": "completed"}]}, self.info]
        )
        await self.app.resume()
        methods = [x.args[0] for x in self.app.request.call_args_list]
        self.assertEqual(methods, ["thread/read", "thread/turns/list", "thread/resume"])
        for req in self.app.request.call_args_list:
            self.assertEqual(req.args[1]["threadId"], self.tid)

    async def test_busy_or_other_root(self):
        for status in ["inProgress", "interrupted"]:
            self.app.request = AsyncMock(
                side_effect=[self.info, {"data": [{"status": status, "startedAt": 10}]}]
            )
            with self.assertRaises(LiveProblem):
                await self.app.resume()
            self.assertEqual(self.app.request.await_count, 2)
        self.info["thread"]["cwd"] = str(self.root.parent)
        self.app.request = AsyncMock(return_value=self.info)
        with self.assertRaises(LiveProblem):
            await self.app.resume()
        self.assertEqual(self.app.request.await_count, 1)

    async def test_busy_desktop_response_and_error_redaction(self):
        for msg, expected in (
            ("thread private-id already has an active writer", WriterBusy),
            ("invalid request private-id", LiveProblem),
        ):
            reader = asyncio.StreamReader()
            self.app.proc = SimpleNamespace(stdout=reader)
            self.app.write = AsyncMock()
            wait = asyncio.create_task(self.app.request("thread/resume", {}))
            await asyncio.sleep(0)
            import json

            reader.feed_data(
                (
                    json.dumps({"id": self.app.sequence, "error": {"code": -32600, "message": msg}})
                    + "\n"
                ).encode()
            )
            reader.feed_eof()
            self.app.closing = True
            await self.app.receive()
            with self.assertRaises(expected) as caught:
                await wait
            self.assertIs(type(caught.exception), expected)
            self.assertNotIn("private-id", str(caught.exception))
            self.assertEqual(self.app.methods, {})

    async def test_media_is_transient(self):
        key = str(uuid4())
        self.app.request = AsyncMock(
            return_value={"thread": {"id": key, "cwd": str(self.root), "ephemeral": True}}
        )
        await self.app.media_only()
        method, data = self.app.request.call_args.args
        self.assertEqual(method, "thread/start")
        self.assertTrue(data["ephemeral"])
        self.assertEqual(data["sandbox"], "read-only")
        self.assertEqual(self.app.thread, key)
        self.assertNotIn(self.tid, str(data))

    async def test_narration_after_handoff(self):
        host = SimpleNamespace(project=SimpleNamespace(root=self.root), codex_thread=self.tid)
        call = SimpleNamespace(host=host, serial=2, ended=False)
        live = CodexLive(call)
        live.tell = AsyncMock()
        line = "复位按钮是 I0.2。"

        async def reply(*args, **kwargs):
            import json

            live.on_data(
                json.dumps({"type": "turn.done", "turn": {"role": "assistant", "transcript": text}})
            )

        live.app.request = AsyncMock(side_effect=reply)
        text = "谢谢，我看到了，我再整理一句话告诉你。"
        await live.narrate(line, 2, 0, timeout=0.02)
        live.tell.assert_awaited_once_with(line)
        text = "好的，复位按钮是 I0.2。"
        await live.narrate(line, 2, 0, timeout=0.02)
        await live.narrate(line, 1, 0, timeout=0.02)
        self.assertEqual(live.app.request.await_count, 2)
        self.assertEqual(live.tell.await_count, 1)

    async def test_assistant_handoff_uses_only_image(self):
        sent = []
        host = SimpleNamespace(
            project=SimpleNamespace(root=self.root, label="Training"), codex_thread=self.tid
        )
        call = SimpleNamespace(
            host=host,
            emit=sent.append,
            camera_on=True,
            photo=b"test-picture",
            photo_at=time.monotonic(),
            reads=0,
            ended=False,
        )
        live = CodexLive(call)
        live.app.request = AsyncMock(return_value={})
        watch = asyncio.create_task(live.watch())
        try:
            events = live.app.events
            live.on_data('{"type":"delegation.created","item":{"target":"client"}}')
            handoff = (
                "thread/realtime/itemAdded",
                {"item": {"type": "handoff_request", "handoff_id": "first"}},
            )
            message = (
                "item/started",
                {"item": {"type": "userMessage", "content": [{"type": "text", "text": "请读铭牌"}]}},
            )
            for event in [
                handoff,
                handoff,
                ("turn/started", {"turn": {"id": "native"}}),
                message,
                message,
            ]:
                await events.put(event)
            await asyncio.sleep(0.04)
            self.assertEqual(call.reads, 1)
            live.app.request.assert_awaited_once()
            method, body = live.app.request.await_args.args
            self.assertEqual(method, "turn/steer")
            self.assertEqual(body["expectedTurnId"], "native")
            self.assertNotIn("请读铭牌", str(body))
            self.assertEqual(body["input"][1]["type"], "image")
            call.camera_on = False
            await live.attach_view("native", call.photo)
            self.assertIsNone(live.latest())
            self.assertEqual(live.app.request.await_count, 1)
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            live.active = None
            await live.close()


if __name__ == "__main__":
    unittest.main()
