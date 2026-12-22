"""Windows offline suite. Synthetic images, no gateway, CLI, browser or PLC."""
import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import channel
import common
import hmi
import phone
import relay
import transfers


def image(color):
    f = io.BytesIO()
    Image.new("RGB", (32, 18), color).save(f, "PNG")
    return f.getvalue()


class Offline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.request = "截图发给我"
        self.draft, self.final = self.root / "draft.png", self.root / "final (1).png"
        self.draft.write_bytes(image("grey"))
        self.final.write_bytes(image("blue"))
        self.viewed = [p.as_uri() for p in (self.draft, self.final)]
        self.msg = NS(user_id="me", chat_id="me", chat_scope="c2c", message_id="local-test",
                      timestamp=common.ms(), attachments=[], content="离线主页截图")

    def select(self, response):
        return transfers.requested_image(self.request, response, self.root, common.ms()-20000, self.viewed)

    def test_final_over_drafts(self):
        self.assertEqual(self.select("![demo]("+self.final.as_uri()+")"), self.final)
        self.assertIsNone(self.select(""))
        self.assertIsNone(self.select("![demo](https://invalid.example/demo.png)"))
        self.assertIsNone(self.select("![demo](missing.png)"))
        self.assertFalse(transfers.wants_image("不要截图发给我"))

    def test_stale_final_aborts(self):
        os.utime(self.final, (1_700_000_000, 1_700_000_000))
        self.assertIsNone(self.select("![demo]("+self.final.as_posix()+")"))

    def test_text_and_ownership(self):
        self.assertTrue(channel.eligible(self.msg, "me"))
        self.assertFalse(channel.eligible(self.msg, "other"))
        self.msg.chat_scope = "group"
        self.assertFalse(channel.eligible(self.msg, "me"))
        text = phone.plain("**结果**\n![截图]("+self.final.as_posix()+")")
        self.assertEqual(text.strip(), "结果")

    def test_readonly_source(self):
        target = dict(host="192.0.2.5", rack=0, slot=1, port=102)
        spec = dict(target=target)
        link = dict(target, state="online", reads=3, lastOkAt=common.ms(), writesEnabled=False)
        self.assertTrue(hmi.check_link(link, spec, "s7-readonly"))
        for changes in (dict(host="wrong"), dict(writesEnabled=True), dict(lastOkAt=common.ms()-3000)):
            with self.assertRaises(hmi.Unavailable):
                hmi.check_link(dict(link, **changes), spec, "s7-readonly")
        self.assertFalse(hmi.intent("不要HMI报警页截图"))
        self.assertIsNone(hmi.offline_intent("离线主页截图并复位"))

    async def test_bound_preview_and_delivery(self):
        api = NS(upload_c2c_file=AsyncMock(return_value={"file_info":"test"}),
                 post_c2c_message=AsyncMock(return_value={"id":"ack"}))
        qq = NS(owner="me", online=True, fatal=False, api=api,
                telemetry={"last_heartbeat":common.ms(),"drops":0},
                deliver=AsyncMock(return_value={"text":"ok"}))
        desk = relay.Relay(self.root, lambda *a: None)
        desk.qq = qq
        desk.since = common.ms()-3000
        desk.until = common.ms()+60000
        self.msg.timestamp = common.ms()
        data = self.final.read_bytes()

        async def preview(root, live, show, record, target):
            self.assertTrue(live())
            self.assertEqual(target, "home")
            record["captured"] = common.ms()
            record["capture_stage"] = "verified"
            return data

        # Stand in for the model's validated tool selection, never start a real client.
        with (patch.object(relay, "HOME", self.root), patch.object(hmi, "capture_offline", preview),
              patch.object(hmi, "station", return_value="Demo"),
              patch.object(hmi, "bound", return_value=True),
              patch.object(desk.field, "station", return_value={"station":"Demo"}),
              patch.object(desk.field.agent, "invoke", AsyncMock(return_value=(
                  "fieldlink_hmi", {"station":"Demo", "page":"home"}))),
              patch.object(desk.field.agent, "settle", AsyncMock())):
            await desk.handle(qq, self.msg, common.ms())
            self.assertIsNone(desk.job)
            desk.local_grant()
            self.msg.message_id = "authorized"
            self.msg.timestamp = common.ms()
            await desk.handle(qq, self.msg, common.ms())
            await desk.job
            await asyncio.sleep(0)
            await desk.handle(qq, self.msg, common.ms())
            api.upload_c2c_file.assert_awaited_once()
            api.post_c2c_message.assert_awaited_once()
            self.assertEqual(base64.b64decode(api.upload_c2c_file.call_args.args[1].file_data), data)
            record = json.loads(next(self.root.glob("task-*.json")).read_text("utf8"))
            self.assertEqual(record["image_delivery"], "acknowledged")
            self.assertEqual(record["delivery"], "acknowledged")
            self.assertEqual(record["kind"], "hmi_offline")
