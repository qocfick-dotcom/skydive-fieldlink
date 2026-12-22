"""Follow-up questions on generated pictures. No gateway, model or hardware."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import common
import evidence
import media_check
import native
import relay
import transfers
from test_fieldlink import image


class Captured(Exception):
    pass


class PhotoContext(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for module in (relay, evidence, transfers, media_check):
            self.enterContext(patch.object(module, "HOME", self.root))
        self.enterContext(patch.object(media_check, "SAMPLES", self.root / "samples"))
        self.incoming = image("blue")
        self.alarm = image("red")
        self.enterContext(patch.object(media_check, "fetch", AsyncMock(return_value=self.incoming)))
        self.calls = []
        calls = self.calls

        class Offline(native.Native):
            async def start(self, old=None):
                if old or not self.limited:
                    raise AssertionError("unexpected development context")
                self.thread = "isolated"

            async def request(self, method, args, **kwargs):
                if method != "turn/start":
                    raise AssertionError(method)
                items = args["input"]
                paths = [Path(i["path"]) for i in items if i["type"] == "localImage"]
                calls.append((self.documents_only, items[0]["text"], paths,
                              [p.read_bytes() for p in paths]))
                raise Captured()

            async def work(self, text):
                try:
                    return await super().work(text)
                except Captured:
                    return "演练结果"

            async def close(self):
                pass

            async def interrupt(self):
                pass

        self.qq = NS(owner="me", online=True, fatal=False,
                     telemetry={"last_heartbeat": common.ms(), "drops": 0},
                     deliver=AsyncMock(return_value={"text": "ack"}))
        self.r = relay.Relay(self.root, lambda *a: None, Offline)
        self.r.qq = self.qq
        self.r.since, self.r.until = common.ms()-5000, common.ms()+120000
        self.r.local_grant()
        self.photo = NS(content_type="image/png", filename="sample.png", voice_wav_url="",
                        resolved_url="https://unit.qq.com/example", size=len(self.incoming))

    async def send(self, text="", attachment=None):
        msg = NS(user_id="me", chat_id="me", chat_scope="c2c",
                 message_id=f"test-{self.r.count}", timestamp=common.ms(),
                 attachments=[attachment] if attachment else [], content=text)
        await self.r.handle(self.qq, msg, common.ms())
        self.assertIsNotNone(self.r.job)
        await self.r.job
        await asyncio.sleep(0)
        return json.loads(next(self.root.glob(f"task-*-{self.r.last_id}.json")).read_text("utf8"))

    async def voice(self, question):
        audio = NS(content_type="audio/silk", filename="demo.silk",
                   voice_wav_url="unused", asr_refer_text=question)
        return await self.send(attachment=audio)

    async def test_photo_then_voice_and_text(self):
        receipt = await self.send(attachment=self.photo)
        self.assertFalse(self.calls)
        r = await self.voice("帮我看一下刚才发的照片，传感器灯亮了吗？")
        self.assertEqual(r["state"], "complete")
        self.assertEqual(r["photo_received"], receipt["received"])
        self.assertEqual(r["input_kind"], "voice")
        self.assertTrue(self.calls[0][0])
        self.assertIn("传感器灯", self.calls[0][1])
        self.assertEqual(self.calls[0][3], [self.incoming])
        self.assertFalse(self.calls[0][2][0].exists())
        await self.send("看下这张照片，气缸伸出了吗？")
        self.assertEqual(self.calls[1][3], [self.incoming])
        await self.voice("当前工程是什么")
        self.assertEqual(self.calls[2][3], [])
        await self.voice("根据刚才的照片修改程序并下载")
        self.assertEqual(len(self.calls), 3)

    async def test_joint_analysis_separates_capture_times(self):
        at = common.ms()-65000
        self.r.last_alarm = relay.HmiFrame(at, self.alarm, "实时报警页", verified_live=True)
        await self.send(attachment=self.photo)
        r = await self.voice("结合我刚发的照片和上次报警截图，为什么还不走？")
        self.assertEqual(r["alarm_captured"], at)
        self.assertNotEqual(r["alarm_captured"], r["photo_received"])
        self.assertEqual(self.calls[0][3], [self.incoming, self.alarm])
        self.assertIn("不能代表当前状态", self.calls[0][1])
        self.assertIn("历史报警截图", self.qq.deliver.call_args.args[1])
        self.assertFalse(any(p.exists() for p in self.calls[0][2]))
        self.assertIsNone(self.r.native)

    async def test_no_mixing_or_inventing_live_values(self):
        await self.send(attachment=self.photo)
        self.r.last_alarm = relay.HmiFrame(common.ms(), self.alarm, "离线报警页")
        for t in ("结合刚发的照片和上次报警截图分析", "结合刚发的图片和当前报警截图分析"):
            self.assertEqual((await self.send(t))["state"], "stopped")
        self.assertFalse(self.calls)

    async def test_selection_isolates_prior_media(self):
        await self.send(attachment=self.photo)
        self.r.last_alarm = relay.HmiFrame(common.ms(), self.alarm, "实时报警页", verified_live=True)
        catalog = NS(confirm=AsyncMock(return_value=({"title":"other"}, "turn")))
        await self.r.select(catalog, "other")
        self.assertIsNone(self.r.last_attachment)
        self.assertIsNone(self.r.last_alarm)
        self.assertEqual((await self.voice("看刚发的照片，哪里异常？"))["state"], "stopped")
        self.assertFalse(self.calls)

    async def test_opt_out_and_existing_single_picture(self):
        await self.send(attachment=self.photo)
        await self.voice("刚发的照片不要分析了")
        self.assertFalse(self.calls)
        await self.send("分析附件 灯亮了吗？")
        self.assertEqual(self.calls[0][3], [self.incoming])
        self.assertTrue(await self.r.new())
        self.assertIsNone(self.r.last_attachment)

    def test_ordinary_requests_do_not_select_photo(self):
        for s in ("不要看上一张图", "查看图纸", "检查程序里的图片导出逻辑", "刚才的图纸画错了", "发张截图给我"):
            self.assertFalse(transfers.photo_reference(s), s)
