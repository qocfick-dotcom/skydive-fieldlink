"""R4 checks that need only the base adapter environment."""
import asyncio
import ctypes
import sys
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from PIL import Image
from freefall.capture.gate import ChangeGate
from freefall.capture.ring import FrameRing, shows_after
from freefall.live.qwen import QwenOmniBackend
from freefall.server.dispatch import SessionBrain
from freefall.types import Frame


class Capture(unittest.TestCase):
    def test_small_control_and_heartbeat(self):
        gate = ChangeGate()
        img = Image.new("L", (1920, 1080), 0)
        self.assertTrue(gate.check(img, 0)[1])
        img.paste(255, (50, 50, 66, 66))
        self.assertTrue(gate.check(img, 0.1)[1])
        self.assertFalse(gate.check(img, 0.2)[0])
        gate = ChangeGate(threshold=5, heartbeat_s=1)
        for i, expected in enumerate([True, False, False, True]):
            keep, changed, _ = gate.check(Image.new("L", (96,60), 2*i), i)
            self.assertTrue(keep)
            self.assertEqual(changed, expected)

    @unittest.skipUnless(sys.platform == "win32", "Windows monitor enumeration")
    def test_duplicate_display_ids(self):
        from freefall.capture import displays_win as win
        devices = ["Remote", "DISPLAY1", "Virtual1", "DISPLAY2"]
        def info(h, ptr):
            m = ctypes.cast(ptr, ctypes.POINTER(win._MONITORINFOEXW)).contents
            m.szDevice = devices[h-1]
            m.dwFlags = win.MONITORINFOF_PRIMARY if h == 4 else 0
            m.rcMonitor.left = (h-4)*100
            m.rcMonitor.right = m.rcMonitor.left + 100
            m.rcMonitor.bottom = 80
            return True
        def collect(_hdc, _rect, callback, data):
            return all(callback(i,None,None,data) for i in range(1,5))
        fake=NS(EnumDisplayMonitors=collect,GetMonitorInfoW=info)
        with patch.object(win,"user32",fake), patch.object(win,"ensure_dpi_aware"):
            monitors = win.list_displays()
        self.assertTrue(monitors[0].is_main)
        self.assertEqual([m.display_id for m in sorted(monitors,key=lambda m:m.x)], [5,1,3,2])


class Async(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_meta_not_evidence(self):
        ring = FrameRing()
        ring.push(Frame(b"",1,1,9,changed=False,meta={"meta_received":True}))
        f = ring.push(Frame(b"",1,1,10.4,changed=True,meta={"client_ts":1.75}))
        pending=asyncio.create_task(ring.wait_change_after(10, .22, 1.5))
        await asyncio.sleep(.1)
        self.assertFalse(pending.done())
        f.meta.update(captured=1.4,meta_received=True)
        ring.notify()
        self.assertIsNone(await pending)
        g=ring.push(Frame(b"",1,1,10.5,changed=True,meta={"captured":1.6}))
        self.assertIs(await ring.wait_change_after(10, .05, 1.5),g)
        self.assertFalse(shows_after(Frame(b"",1,1,10.5,meta={"client_ts":1.45}),10,1.5))

    async def test_queued_audio_is_not_retargeted(self):
        q = object.__new__(QwenOmniBackend)
        old, new = NS(send=AsyncMock()), NS(send=AsyncMock())
        q._ws=old
        q._lock=asyncio.Lock()
        async with q._lock:
            queued=asyncio.create_task(q.send_audio(bytes(640), 16000))
            await asyncio.sleep(0)
            q._ws=new
        await queued
        old.send.assert_not_awaited()
        new.send.assert_not_awaited()
        self.assertFalse(q._audio_started)
        await q.send_audio(bytes(640),16000)
        new.send.assert_awaited_once()
        self.assertTrue(q._audio_started)

    async def test_refused_insert_requires_fresh_table(self):
        f = NS(seq=2,width=100,height=100)
        s = NS(ring=NS(wait_for=AsyncMock(return_value=f), newest=lambda:f),
               elements=NS(wait_for=AsyncMock(return_value=NS(frame_seq=1,truncated=False))),
               clock=NS(now=lambda:0))
        brain=NS(executor=NS(s=s),_recoveries=0,killswitch=Mock(),feedback=[])
        await SessionBrain._replan_refused_insert(brain, NS(seq=1))
        brain.killswitch.trigger.assert_called_once_with("no fresh element list")
        brain.killswitch.reset_mock()
        s.elements.wait_for.return_value=NS(frame_seq=2,truncated=True)
        await SessionBrain._replan_refused_insert(brain, NS(seq=1))
        brain.killswitch.trigger.assert_called_once_with("no fresh element list")
        brain.killswitch.reset_mock()
        s.elements.wait_for.return_value=NS(frame_seq=2,truncated=False)
        await SessionBrain._replan_refused_insert(brain, NS(seq=1))
        brain.killswitch.trigger.assert_not_called()
        self.assertEqual(brain._recoveries,3)
