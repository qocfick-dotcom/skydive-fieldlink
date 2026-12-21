"""Synthetic 16 kHz audio and generated JPEGs, no microphone, camera or remote service."""
import base64
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from fieldcall.media import Segmenter
from fieldcall.qwen_live import QwenLive
from freefall.types import Frame


def tone(hz):
    return (6000 * np.sin(2 * np.pi * hz * np.arange(320) / 16000)).astype(np.int16).tobytes()


class Voice(TestCase):
    def test_rumble_impact_and_weak_pause(self):
        seg = Segmenter()
        for data in [tone(100)] * 60 + [tone(700)] + [bytes(640)] * 5 + [tone(6400)] * 8:
            self.assertEqual(seg.push(data)[0], "")
        seq = [tone(700)] * 8 + [bytes(640)] * 13 + [tone(500)] * 7 + [bytes(640)] * 25
        events = [seg.push(x) for x in seq]
        self.assertEqual([k for k, _ in events if k], ["start", "end"])
        phrase = next(buf for k, buf in events if k == "end")
        self.assertIn(tone(700) * 8, phrase)
        self.assertIn(tone(500) * 7, phrase)

    def test_dc_does_not_interrupt(self):
        seg = Segmenter()
        for _ in range(120):
            self.assertEqual(seg.push(bytes([255, 19]) * 320), ("", None))


class Camera(IsolatedAsyncioTestCase):
    def setUp(self):
        self.call = SimpleNamespace(frame_epoch=0, camera_on=True, ended=False)
        self.q = QwenLive(self.call, {})
        self.q.ready = True
        self.q.caps = {"input.image_buffer"}
        self.q.ws = object()
        self.q.send = AsyncMock()
        self.frame = Frame(b"jpeg", 100, 100, 1)

    async def test_audio_first_even_after_failure_and_reconnect(self):
        q = self.q
        await q.send_audio(b"", 16000)
        self.assertFalse(await q.send_frame(self.frame))
        q.send.side_effect = OSError()
        with self.assertRaises(OSError):
            await q.send_audio(bytes(640), 16000)
        self.assertFalse(await q.send_frame(self.frame))
        q.send.side_effect = None
        await q.send_audio(bytes(640), 16000)
        self.assertTrue(await q.send_frame(self.frame))
        q.ws = object()
        self.assertFalse(await q.send_frame(self.frame))
        self.assertEqual(q.send.await_count, 3)

    async def test_stale_camera_after_compression(self):
        await self.q.send_audio(bytes(640), 16000)

        async def camera_toggled(*args):
            self.call.frame_epoch += 1
            return b"stale"

        with patch("fieldcall.qwen_live.asyncio.to_thread", camera_toggled):
            self.assertFalse(await self.q.send_frame(Frame(bytes(200000), 800, 480, 1)))
        self.q.send.assert_awaited_once()

    async def test_jpeg_preserves_dimensions_and_budget(self):
        q = self.q
        await q.send_audio(bytes(640), 16000)
        rgb = np.random.default_rng(7).integers(0, 256, (480, 800, 3), dtype=np.uint8)
        buf = BytesIO()
        Image.fromarray(rgb).save(buf, format="JPEG", quality=98)
        self.assertGreater(buf.tell(), 192000)
        self.assertTrue(await q.send_frame(Frame(buf.getvalue(), 800, 480, 1)))
        encoded = q.send.await_args.kwargs["image"]
        self.assertLessEqual(len(encoded), 256000)
        with Image.open(BytesIO(base64.b64decode(encoded))) as img:
            self.assertEqual(img.size, (800, 480))
        self.call.camera_on = False
        self.assertFalse(await q.send_frame(self.frame))
        self.call.camera_on = True
        self.assertFalse(await q.send_frame(Frame(b"jpeg", 2000, 1200, 2)))
