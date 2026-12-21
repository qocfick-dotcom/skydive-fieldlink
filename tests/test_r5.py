"""No external app or account. Input tests use synthetic controls and a fake receipt."""
import asyncio
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"adapter"))
from PIL import Image
from freefall.capture.gate import encode_jpeg
from freefall.types import Frame
from scene import Scene, analyze, region
from takeover_guard import Lease, cancel_project, stop_request
from takeover import Step, run, unique, check_scope
from app_switch import Window
from codex_freefall import WindowsBridge


def control(name="Properties", **options):
    return {"title":name, "role":"button", "x":1,"y":2,"w":40,"h":20, **options}


def table(*items, token="t", partial=False):
    return NS(elements=dict(enumerate(items,1)), truncated=partial, table=token)


def frame(i, edit=False):
    im = Image.new("RGB", (240,140), "white")
    if edit:
        im.paste("black",(40,30,52,40))
    return Frame(encode_jpeg(im),240,140,0,seq=i,meta={"meta_received":True})


def named_step():
    return Step(op="press",target="Properties",expect="Details",timeout_ms=150)


class Conditions(unittest.TestCase):
    def test_refuse_partial_dialog_disabled_ambiguous_and_obscured(self):
        for t in [table(control(),partial=True),table(control(layer="dialog")),table(control(enabled=False)),
                  table(control(),control()),table(control(),control("Menu",layer="menu"))]:
            with self.assertRaises(ValueError):
                unique(t,"Properties",for_action=True)

    def test_never_substitute_names_or_password(self):
        self.assertIsNone(unique(table(control("Properties 2")),"Properties"))
        with self.assertRaises(ValueError):
            unique(table(control(role="securefield")),"Properties")

    def test_reject_commands_and_empty_proof(self):
        for item in [dict(op="press",target="Delete"),dict(op="type",target="Field",text="a\nb"),
                     dict(op="read",target="x",click=True),dict(op="context",target="x",role="button")]:
            with self.assertRaises(ValueError):
                Step(**item)

    def test_navigation_vocabulary_and_engineering(self):
        owner=NS(app="EXCEL",binding=None,panel=None,mode="background")
        check_scope(owner,[named_step()])
        for label in ("删除","Download","强制","编译","Send","Press me"):
            with self.assertRaises(ValueError):
                check_scope(owner,[Step(op="press",target=label,expect="X")])
        owner.app="Siemens.Automation.Portal"
        with self.assertRaises(ValueError):
            check_scope(owner,[named_step()])
        owner.binding=("tia",Path("example.ap20"),(100,20))
        with self.assertRaises(ValueError):
            check_scope(owner,[Step(op="type",target="Name",text="127")])
        owner.mode="dry-run"
        with self.assertRaises(ValueError):
            check_scope(owner,[named_step()])

    def test_exact_window_identity(self):
        w=Window("excel",100,202,1.5,"X.xlsx","XLMAIN")
        for changed in [None, Window("excel",100,202,2.5,"X.xlsx","XLMAIN"),
                        Window("excel",100,202,1.5,"Y.xlsx","XLMAIN")]:
            with patch("app_switch.inspect",return_value=changed),self.assertRaises(ValueError):
                w.check()

    def test_explicit_stop_only(self):
        self.assertTrue(stop_request("请停止电脑接管！"))
        for t in ("停止按钮在哪里", "不要停止电脑接管", "取消监视","打断播报"):
            self.assertFalse(stop_request(t))

    def test_one_writer_and_scoped_stop(self):
        project=Path("training/alpha.ap20")
        with Lease(project) as lease:
            with self.assertRaises(ValueError):
                with Lease(Path("training/beta.ap20")):
                    self.fail()
            self.assertFalse(cancel_project(Path("training/beta.ap20")))
            self.assertTrue(cancel_project(project))
            with self.assertRaisesRegex(ValueError,"stop requested"):
                lease.check()
        self.assertFalse(cancel_project(project))

    def test_interruption(self):
        with patch("takeover_guard.win32api.GetLastInputInfo",side_effect=[1,2]):
            with Lease(None) as lease,self.assertRaisesRegex(ValueError,"user input"):
                lease.check()

    def test_visual_delta_and_bounds(self):
        a,b=frame(1),frame(2,True)
        self.assertIsNone(analyze(a,a))
        x,y,r,t=analyze(a,b)
        self.assertTrue(x<=40<52<=r and y<=30<40<=t and r<90)
        with self.assertRaises(ValueError):
            region(b,[-1,1,4,5])


class Actions(unittest.IsolatedAsyncioTestCase):
    async def test_latest_only_scene(self):
        s=Scene()
        try:
            s.offer(frame(1))
            self.assertEqual((await s.read(0,1)).seq,1)
            s.offer(frame(2))
            s.offer(frame(3,True))
            self.assertEqual((await s.read(1,1)).seq,3)
            self.assertEqual(s.dropped,1)
            with self.assertRaises(TimeoutError):
                await s.read(3,.05)
        finally:
            await s.close()

    def setup_bridge(self, before, after, ack="acknowledged"):
        bridge=WindowsBridge()
        owner=NS(app="fixture",mode="background",binding=None,window=None,panel=None)
        bridge.desktop=owner
        bridge.active=lambda:owner
        bridge.snapshot=AsyncMock(return_value=dict(snapshot="next"))
        bridge.ticket=("original","t")
        bridge.execute=AsyncMock(return_value={"outcome":ack})
        async def current(seq):
            await asyncio.sleep(.001)
            return (frame(1),before) if not bridge.execute.await_count else (frame(2),after)
        owner.current=current
        return bridge

    async def attempt(self, bridge, reason="missing_capability", token="original",steps=None):
        with patch("takeover.Lease",return_value=nullcontext(Mock())):
            return await run(bridge,AsyncMock(),"fixture",token,reason,steps or [named_step()])

    async def test_block_refused_unknown_and_timeout(self):
        for r in ("denied","unknown","timeout","error"):
            b=self.setup_bridge(table(control()),table(control("Details")))
            result=await self.attempt(b,r)
            self.assertEqual(result["status"],"blocked")
            b.execute.assert_not_called()

    async def test_stale_snapshot(self):
        b=self.setup_bridge(table(control()),table(control("Details")))
        r=await self.attempt(b,token="bad")
        self.assertFalse(r["input_attempted"])
        b.execute.assert_not_called()

    async def test_no_repeat_on_unknown(self):
        for ack in ("unknown","denied"):
            b=self.setup_bridge(table(control()),table(control("Details")),ack)
            result=await self.attempt(b,steps=[named_step(),named_step()])
            self.assertFalse(result["verified"])
            self.assertIsNone(b.plan)
            b.execute.assert_awaited_once()

    async def test_new_postcondition_required(self):
        b=self.setup_bridge(table(control(),control("Details")),table(control("Details")))
        self.assertFalse((await self.attempt(b))["verified"])
        b.execute.assert_not_called()

    async def test_wait_without_replaying_input(self):
        b=self.setup_bridge(table(control()),table(control()))
        self.assertFalse((await self.attempt(b))["verified"])
        b.execute.assert_awaited_once()

    async def test_postcondition_and_read(self):
        b=self.setup_bridge(table(control()),table(control("Details")))
        result=await self.attempt(b,steps=[named_step(),Step(op="read",target="Details")])
        self.assertTrue(result["verified"],result)
        self.assertEqual(result["steps"][-1]["name"],"Details")
        b.execute.assert_awaited_once()

    async def test_preflight_all_steps(self):
        b=self.setup_bridge(table(control()),table(control("Details")))
        result=await self.attempt(b,steps=[named_step(),Step(op="press",target="Download",expect="X")])
        self.assertFalse(result["input_attempted"])
        b.execute.assert_not_called()
