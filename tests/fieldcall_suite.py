"""Offline Field Call acceptance. No plant, mic, cloud, API key or browser."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
import socket
import ssl

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapter"))
from field_bridge import exchange
from fieldcall.project import Project
from fieldcall.dialogue import Dialog
from fieldcall.signals import Signals
from fieldcall.gateway import Gateway
from fieldcall.media import Segmenter
from io_watch import now_ms


def fixture(folder):
    project = folder / "Training_OP12.ap20"
    project.touch()
    cfg = folder / "08_hmi" / "OP12" / "config"
    cfg.mkdir(parents=True)

    def make(k, data):
        (cfg / ("op12-" + k + ".json")).write_text(json.dumps(data), "utf8")

    make(
        "io",
        dict(
            rows=[
                dict(address="I10.2", symbol="iReset", comment="复位按钮", area="I"),
                dict(address="Q15.0", symbol="oCoil", comment="工位阀01", area="Q"),
            ]
        ),
    )
    make("alarms", dict(alarms=[dict(key="1.1.2", text="示例超时")]))
    make("steps", dict(blockCodes={"7": "等待供料"}))
    blocks = folder / "Vci" / "PLC_OP12" / "程序块"
    blocks.mkdir(parents=True)
    (blocks / "Read.scl").write_text('x := "iReset";', "utf8")
    return Project(project, host="192.0.2.15")


def frame(t, v=0, **kw):
    d = dict(
        at=t,
        source="s7",
        quality="good",
        link={"host": "192.0.2.15"},
        io={"I10.2": v},
        alarms=["1.1.2"],
        seq={"U1": {"StepNo": 20, "BlockCode": 7}},
    )
    return {**d, **kw}


class Field(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = fixture(Path(tmp.name))
        self.log = []
        self.s = Signals(self.p, self.log.append)
        self.d = Dialog(self.p, self.s)

    def test_station_and_language(self):
        self.assertEqual(self.p.plc, "PLC_OP12")
        self.assertIn("I10.2", self.d.answer("查一下腹胃按鈕")["voice"])
        self.assertIn("Read.scl", str(self.d.answer("对应的程序呢")))
        self.assertIn("Q15.0", self.d.answer("Q一五点零")["voice"])
        self.assertIn("只读", self.d.answer("强制复位按钮")["voice"])

    def test_edges_and_gaps(self):
        t = now_ms() - 550
        for dt, v in [(0, 0), (100, 1), (300, 0)]:
            self.s.image(frame(t + dt, v), False)
        self.assertEqual(len(self.s.recent), 2)
        self.assertIn("复位", self.d.answer("刚才按了什么")["voice"])
        self.assertIn("示例超时", self.d.answer("当前报警")["voice"])
        self.assertIn("等待供料", str(self.d.answer("停在哪一步")))
        self.s.image(frame(t + 500, 1, quality="bad"), False)
        self.assertFalse(self.s.recent)
        self.assertFalse(self.s.values)
        self.assertNotIn("示例超时", str(self.d.answer("故障")))

    def test_wrong_target_and_stale(self):
        for x in [
            frame(now_ms() - 3000),
            frame(now_ms(), link={"host": "192.0.2.16"}),
            frame(now_ms(), source="sim"),
        ]:
            self.s.image(x, False)
            self.assertFalse(self.s.ready)
        self.assertFalse(self.s.values)

    def test_photo_hints(self):
        ans = self.d.inspect(dict(words=["I10.2", "Q355"], category="端子排"))
        self.assertIn("复位", str(ans))
        self.assertIn("超出", str(ans))
        self.assertIn("易混", str(self.d.inspect(dict(words=["110.2"], category="传感器"))))

    def test_vad_interrupt(self):
        seg = Segmenter()
        import numpy as np

        # A constant sample is a DC offset. Exercise the speech band instead.
        tone = (5000 * np.sin(2 * np.pi * 650 * np.arange(320) / 16000)).astype(np.int16)
        result = [seg.push(tone.tobytes())[0] for i in range(15)]
        result.extend(seg.push(bytes(640))[0] for i in range(28))
        self.assertEqual([x for x in result if x], ["start", "end"])

    def test_superplc_gap(self):
        s = Signals(self.p, self.log.append, "superplc")

        def push(v, n):
            s.publish(
                dict(
                    watch_id="A",
                    events=[
                        dict(
                            sequence=n,
                            quality="Good",
                            value=v,
                            address_key="I:10.2:BOOL",
                            timestamp=datetime.now(timezone.utc).isoformat(),
                        )
                    ],
                )
            )

        push(0, 1)
        push(1, 2)
        self.assertEqual(len(s.recent), 1)
        push(0, 5)
        self.assertFalse(s.recent)


def ports():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Pairing(unittest.IsolatedAsyncioTestCase):
    async def test_lan_and_local_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            cfg = SimpleNamespace(
                state=folder,
                registry=folder / "session.json",
                hours=1,
                open=False,
                bind="127.0.0.1",
                port=ports(),
                panel=ports(),
                source="superplc",
                provider="",
            )
            while cfg.panel in (cfg.port, cfg.port + 1):
                cfg.panel = ports()
            g = Gateway(cfg, fixture(folder))

            async def skip():
                return

            g.prepare = skip
            await g.start()
            ctx = ssl.create_default_context()
            from cryptography import x509
            from cryptography.hazmat.primitives import serialization

            ctx.load_verify_locations(
                cadata=x509.load_der_x509_certificate((folder / "Freefall.cer").read_bytes())
                .public_bytes(serialization.Encoding.PEM)
                .decode()
            )
            try:
                async with aiohttp.ClientSession() as http:

                    async def pair(**auth):
                        ws = await http.ws_connect(g.origin + "/call", origin=g.origin, ssl=ctx)
                        await ws.send_json(auth)
                        msg = await ws.receive_json(timeout=3)
                        return ws, msg

                    async def wait_type(ws, kind):
                        while True:
                            data = await ws.receive_json(timeout=3)
                            if data["type"] == kind:
                                return data

                    self.assertEqual((await http.get(g.base + "/info")).status, 403)
                    self.assertEqual((await http.get(g.origin + "/info", ssl=ctx)).status, 404)
                    owner = {"X-Field": g.local}
                    station = {"X-Station": g.station.key}
                    unauthorized = {"X-Field": g.station.key}
                    self.assertEqual((await http.get(g.origin+"/station",ssl=ctx)).status,404)
                    self.assertEqual((await http.get(g.origin+"/station/state",ssl=ctx,headers=station)).status,404)
                    self.assertEqual((await http.get(g.base+"/station/state")).status,403)
                    self.assertEqual((await http.get(g.base+"/station/state",headers={**station,"Host":"invalid"})).status,403)
                    self.assertEqual((await http.get(g.base+"/info",headers=unauthorized)).status,403)
                    for action in ("stop","rotate","feed","dialog","station-share"):
                        self.assertEqual((await http.post(g.base+"/"+action,headers=unauthorized)).status,403)
                    self.assertFalse(g.done.is_set())
                    self.assertEqual((await http.post(g.base+"/station/state",headers=station)).status,405)
                    index = await http.get(g.base+"/station/index",headers=station)
                    self.assertEqual(index.headers["Cache-Control"],"no-store")
                    info = await index.text()
                    for forbidden in (g.local,g.pair,g.station.key,g.project.host,str(folder),"x :="):
                        self.assertNotIn(forbidden,info)
                    self.assertIn("Read.scl", info)
                    old = g.pair
                    ws, hello = await pair(pair=old)
                    self.assertEqual(hello["type"], "paired")
                    await ws.send_json(dict(type="start"))
                    await wait_type(ws, "hello")
                    other, msg = await pair(pair=old)
                    self.assertEqual(msg["type"], "denied")
                    await other.close()
                    status = await asyncio.to_thread(exchange, None, cfg.registry)
                    self.assertTrue(status["connected"])
                    self.assertNotIn("dashboard", status)
                    evidence = dict(
                        project=str(g.project.file),
                        host=g.project.host,
                        plc=g.project.plc,
                        diagnostic=["示例槽位"],
                        at=now_ms(),
                    )
                    await asyncio.to_thread(exchange, evidence, cfg.registry)
                    async def state():
                        result = await http.get(g.base+"/station/state",headers=station)
                        self.assertEqual(result.status,200)
                        return await result.json()
                    self.assertEqual((await state())["diagnostic"]["lines"], ["示例槽位"])
                    self.assertEqual((await state())["camera"], "off")
                    c = g.call
                    await c.message({"type": "cameraOn"})
                    await c.image(b"\xff\xd8test")
                    photo = g.base+"/station/photo"
                    self.assertEqual((await http.get(photo,headers=station)).status,404)
                    self.assertEqual((await http.post(g.base+"/station-share",headers=owner)).status,200)
                    await c.image(b"\xff\xd8new")
                    self.assertEqual((await state())["camera"], "live")
                    self.assertEqual(await (await http.get(photo,headers=station)).read(),b"\xff\xd8new")
                    await c.message({"type":"cameraOff"})
                    self.assertFalse(c.station_share)
                    self.assertEqual((await http.get(photo,headers=station)).status,404)
                    self.assertNotIn("vision", await state())
                    await ws.send_json(dict(type="ask", text="诊断"))
                    self.assertIn("示例槽位", str(await wait_type(ws, "answer")))
                    with self.assertRaises(ValueError):
                        await asyncio.to_thread(exchange, dict(evidence, plc="OTHER"), cfg.registry)
                    await ws.close()
                    await asyncio.sleep(0.1)
                    ws, res = await pair(resume=hello["resume"])
                    self.assertEqual(res["type"], "paired")
                    self.assertNotEqual(res["resume"], hello["resume"])
                    await ws.send_json(dict(type="bye"))
                    await ws.close()
                    await asyncio.sleep(0.1)
                    self.assertTrue(g.pair and g.pair != old)
            finally:
                for runner in g.runs:
                    await runner.cleanup()
                await asyncio.gather(*g.jobs)


if __name__ == "__main__":
    unittest.main()
