"""Exercise both sides of an opt-in conversation, independent of real Codex or microphones."""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from fieldcall.codex_link import Conversation


class Session(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mobile = SimpleNamespace(
            camera_on=False,
            photo=None,
            photo_at=0,
            external=False,
            ended=False,
            ws=SimpleNamespace(closed=False),
            sig=SimpleNamespace(state="离线"),
            serial=1,
            emit=Mock(),
            respond=AsyncMock(),
        )
        self.host = SimpleNamespace(call=self.mobile)
        self.h = Conversation(self.host)
        self.owner = "a" * 64

    async def cmd(self, op, **kw):
        return await self.h.handle(dict(op=op, owner=self.owner, **kw))

    async def test_no_sharing_until_consent(self):
        c = self.mobile
        self.assertFalse(self.h.submit(c, "未接听", "voice"))
        await self.cmd("wait")
        self.h.select(c, "wrong")
        self.assertFalse(self.h.submit(c, "未同意", "voice"))
        with self.assertRaises(web.HTTPConflict):
            await self.h.handle(dict(op="wait", owner="b" * 64))
        self.h.select(c, self.h.ticket)
        self.assertTrue(self.h.submit(c, "你好", "voice"))
        v = await self.cmd("wait")
        self.assertEqual(v["text"], "你好")
        self.assertFalse(v["jpeg"])
        with self.assertRaises(web.HTTPConflict):
            await self.cmd("reply", id="wrong", text="你好")
        await self.cmd("reply", id=v["id"], text="你好")
        with self.assertRaises(web.HTTPConflict):
            await self.cmd("reply", id=v["id"], text="你好")
        c.respond.assert_awaited_once()
        self.assertEqual(c.respond.call_args.args[0]["voice"], "你好")

    async def test_live_desktop_question_and_reply(self):
        c = self.mobile
        c.codex = c.cloud = c.external = True
        c.backend = SimpleNamespace(bridge=True, desktop_result=AsyncMock())
        self.assertFalse(self.h.connect_live(c))
        await self.cmd("wait")
        self.assertTrue(self.h.linked(c))
        self.h.submit(c, "画面内容", "codex-live", b"sample")
        msg = await self.cmd("wait")
        self.assertEqual(msg["jpeg"], "c2FtcGxl")
        await self.cmd("reply", id=msg["id"], text="收到")
        c.backend.desktop_result.assert_awaited_once_with("收到")
        c.respond.assert_not_awaited()
        await self.cmd("leave")
        self.assertFalse(self.h.linked(c))
        self.assertFalse(self.h.submit(c, "旧问题", "codex-live"))

    async def test_frame_and_end(self):
        c = self.mobile
        await self.cmd("wait")
        c.camera_on = True
        c.photo = b"old"
        c.photo_at = time.monotonic()
        self.h.select(c, self.h.ticket)
        self.assertFalse((await self.cmd("frame"))["jpeg"])
        c.photo = b"new"
        c.photo_at = time.monotonic() + 0.001
        future = asyncio.create_task(self.cmd("wait", seconds=2))
        await asyncio.sleep(0.01)
        self.h.submit(c, "看看", "text")
        item = await future
        self.assertEqual(item["jpeg"], "bmV3")
        c.camera_on = False
        self.assertFalse((await self.cmd("frame"))["jpeg"])
        self.h.leave(c)
        self.assertEqual(self.h.queue, [])
        with self.assertRaises(web.HTTPConflict):
            await self.cmd("reply", id=item["id"], text="已挂断")
        c.respond.assert_not_awaited()

    async def test_expired_or_other_session(self):
        c = self.mobile
        await self.cmd("wait")
        old = self.h.ticket
        self.h.select(c, old)
        self.h.submit(c, "旧问题", "voice")
        self.h.until = 0
        self.assertFalse(self.h.linked(c))
        self.assertFalse(self.h.queue)
        await self.cmd("wait")
        self.h.select(c, old)
        self.assertFalse(self.h.linked(c))
        await self.cmd("leave")
        self.assertFalse(self.h.ticket)
