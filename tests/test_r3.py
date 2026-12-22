"""R3 desktop readback contracts. The fake session never touches a real app."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from codex_freefall import WindowsBridge, receipt, typed_change


def fields(*values, truncated=False):
    controls = {i: dict(role="field", title="Name", value=v, x=11, y=20, w=80, h=24)
                for i, v in enumerate(values, 1)}
    return SimpleNamespace(elements=controls, truncated=truncated)


class Readback(IsolatedAsyncioTestCase):
    def test_exact_delta(self):
        self.assertTrue(typed_change(fields("AB"), fields("A复位B"), "复位"))
        for after in (fields("AB"), fields("A复B"), fields("A复位复位B"),
                      fields("A复位B", truncated=True), fields("A复位B", "other")):
            self.assertFalse(typed_change(fields("AB"), after, "复位"))
        changed = fields("A复位B")
        changed.elements[1]["x"] += 5
        self.assertFalse(typed_change(fields("AB"), changed, "复位"))

    def test_timeout_is_uncertain(self):
        self.assertEqual(receipt(["action (denied: type_unverified)"], "background"), "unknown")

    async def test_raw_text_no_replay(self):
        import hashlib
        for delivered in (False, True):
            bridge = WindowsBridge()
            before = fields("")
            before.table = "t1"
            frame = SimpleNamespace(seq=1, jpeg=b"fixture", width=200, height=100)
            newer = SimpleNamespace(seq=2)
            session = SimpleNamespace(ring=SimpleNamespace(seq=1),
                                      call=AsyncMock(return_value=["type (ok)"]))
            desktop = SimpleNamespace(app="fixture", mode="background", session=session, binding=None,
                         check_binding=Mock(), current=AsyncMock(side_effect=[
                             (frame, before), (newer, fields("复位" if delivered else "")), TimeoutError()]))
            bridge.desktop = desktop
            bridge.active = lambda: desktop
            bridge.ticket = ("ticket", "t1", hashlib.sha256(frame.jpeg).digest(), 1, None)
            from unittest.mock import patch
            bridge.focus_stamp = ("fixture", 1)
            with patch("desktop_targets.keyboard_stamp", return_value=bridge.focus_stamp):
                result = await bridge.execute("fixture", "ticket", 'type "复位"')
            self.assertEqual(result["verified"], delivered)
            self.assertEqual(result["outcome"], "acknowledged" if delivered else "unknown")
            self.assertIsNone(bridge.ticket)
            session.call.assert_awaited_once()
