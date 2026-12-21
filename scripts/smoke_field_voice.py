"""Optional Windows acceptance with real Qwen Audio Agent and Edge.
Upstream model, camera, voice, tunnel and PLC input are simulated on loopback.
"""

import asyncio
import base64
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fieldcall_suite import fixture, ports
from field_bridge import exchange
from fieldcall.gateway import Gateway, tls
from fieldcall.qwen_live import runtime


async def until(test, wait=12):
    async with asyncio.timeout(wait):
        while not test():
            await asyncio.sleep(0.04)


class Provider:
    def __init__(self):
        self.up = self.down = self.images = 0
        self.tools = set()
        self.items = []
        self.ws = None
        self.model = self.prompt = ""

    async def on_connect(self, request):
        self.model = request.query.get("model")
        ws = self.ws = web.WebSocketResponse()
        await ws.prepare(request)
        session = {"id": "test", "modalities": ["audio", "text"]}
        await ws.send_json(dict(type="session.created", session=session))
        async for msg in ws:
            d = msg.json()
            t = d["type"]
            if t == "session.update":
                self.prompt = d["session"].get("instructions") or self.prompt
                self.tools.update(
                    x.get("function", x).get("name") for x in d["session"].get("tools", [])
                )
                await ws.send_json(dict(type="session.updated", session=session))
            elif t == "input_audio_buffer.append":
                self.up += len(base64.b64decode(d["audio"]))
            elif t == "input_image_buffer.append":
                self.images += 1
            elif t == "conversation.item.create":
                self.items.append(d["item"])
                await ws.send_json(dict(type="conversation.item.created", item=d["item"]))
            elif t == "response.create":
                self.down += 1
                rid = "answer_" + str(self.down)
                await ws.send_json({"type": "response.created", "response": {"id": rid}})
                for _ in range(5):
                    await ws.send_json(
                        {
                            "type": "response.audio.delta",
                            "response_id": rid,
                            "delta": base64.b64encode(b"\1\0" * 2400).decode(),
                        }
                    )
                await ws.send_json(
                    {
                        "type": "response.audio_transcript.done",
                        "response_id": rid,
                        "transcript": "语音链路测试",
                    }
                )
                await ws.send_json({"type": "response.audio.done", "response_id": rid})
                await ws.send_json(
                    {"type": "response.done", "response": {"id": rid, "status": "completed"}}
                )
        return ws

    async def ask(self, i, tool, args):
        out = self.ws.send_json
        name = str(i)
        rid = "request_" + name
        await out(
            dict(
                type="input_audio_buffer.speech_started",
                item_id="input_" + name,
                audio_start_ms=i * 2000,
            )
        )
        await out(
            dict(
                type="input_audio_buffer.speech_stopped",
                item_id="input_" + name,
                audio_end_ms=i * 2000 + 1800,
            )
        )
        await out(
            dict(
                type="conversation.item.input_audio_transcription.completed",
                item_id="input_" + name,
                transcript="查 I10.2",
            )
        )
        await out(dict(type="response.created", response={"id": rid}))
        await out(
            dict(
                type="response.function_call_arguments.done",
                name=tool,
                arguments=json.dumps(args),
                call_id="call_" + name,
                response_id=rid,
                item_id="fn_" + name,
                output_index=0,
            )
        )
        await out(dict(type="response.done", response={"id": rid, "status": "completed"}))


async def run(folder, browser):
    runtime()
    provider = Provider()
    app = web.Application()
    app.router.add_get("/", provider.on_connect)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    upstream = f"ws://127.0.0.1:{runner.addresses[0][1]}/"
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

    async def loopback_only(port):
        ssl, _ = tls(g.folder, g.ip)
        local = ports()
        await web.TCPSite(g.public.runner, g.ip, local, ssl_context=ssl).start()
        g.public.change(f"https://127.0.0.1:{local}")
        await asyncio.Event().wait()

    g.public.maintain = loopback_only
    g.prepare = skip
    await g.start()
    errors = []
    ctx = await browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    try:
        panel = await browser.new_page()
        panel.on("pageerror", lambda e: errors.append(str(e)))
        await panel.goto(g.panel.replace("/#", "/?voice=1#"))
        assert await panel.locator("#qKey").is_visible()
        secret = "unit-key-for-local-only"
        await panel.fill("#qKey", secret)
        await panel.fill("#qWorkspace", "ws-sample")
        await panel.click("#qApply")
        await until(lambda: g.remote_url)
        assert await panel.input_value("#qKey") == ""
        assert secret not in cfg.registry.read_text("utf8")
        g.qwen["QWEN_AUDIO_REALTIME_URL"] = upstream
        await ctx.add_init_script("window.RTCPeerConnection=undefined")
        phone = await ctx.new_page()
        phone.on("pageerror", lambda e: errors.append(str(e)))
        await phone.goto(g.remote_url)
        await phone.wait_for_selector("#voice:enabled", timeout=6000)
        assert not await phone.locator("#cloud").is_checked()
        assert await phone.evaluate("document.documentElement.scrollWidth<=innerWidth")
        await phone.check("#cloud")
        start = time.monotonic()
        await phone.click("#voice")
        await until(lambda: g.call and g.call.cloud, 45)
        await until(lambda: provider.up)
        c = g.call
        assert not c.camera_on and not provider.images
        assert provider.model == "qwen3.8-omni-flash-realtime", provider.model
        assert "PLC_OP12" in provider.prompt and "现场视频" in provider.prompt, "missing station prompt"
        assert {
            "mcp__freefall__read_station",
            "mcp__freefall__trace_io",
            "spawn_thinking",
        } <= provider.tools, provider.tools
        print(
            "PASS encrypted phone, mic only, cold start %.1fs" % (time.monotonic() - start), flush=True
        )
        await provider.ask(1, "mcp__freefall__trace_io", dict(query="查I10.2"))
        await until(lambda: c.voice_played)
        output = next(i["output"] for i in provider.items if i.get("call_id") == "call_1")
        assert "Read.scl" in output and "复位" in output and "无实时值" in output, output[:360]
        assert c.live_bytes == 24000
        print("PASS MCP, offline engineering evidence and 24 kHz phone playback", flush=True)
        watch = dict(
            watch_id="demo",
            events=[
                dict(
                    sequence=1,
                    quality="Good",
                    value=True,
                    address_key="I:10.2:BOOL",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                )
            ],
        )
        await asyncio.to_thread(
            exchange,
            dict(project=str(g.project.file), plc=g.project.plc, host=g.project.host, batch=watch),
            cfg.registry,
        )
        assert c.sig.ready
        await provider.ask(2, "mcp__freefall__read_station", dict(query="查I10.2"))
        await until(lambda: provider.down >= 2 and c.playback == "start")
        live = next(i["output"] for i in provider.items if i.get("call_id") == "call_2")
        assert "I10.2" in live and "无实时值" not in live and "1" in live, live[:320]
        n = c.serial
        await provider.ask(3, "spawn_thinking", dict(objective="查I10.2的程序引用"))
        await until(lambda: c.serial > n)
        assert c.voice_played == 1
        print("PASS simulated SuperPLC feed and barge-in before playback ended", flush=True)
        await until(lambda: provider.down >= 3)
        prior = provider.up
        await until(lambda: c.reads >= 3, 16)
        await until(
            lambda: any(
                "Read.scl" in str(i) for i in provider.items if i.get("type") != "function_call_output"
            ),
            12,
        )
        await until(lambda: provider.down >= 4 and c.voice_played >= 3)
        assert provider.up > prior
        print("PASS background ACP result while streaming voice", flush=True)
        await phone.click("#camera")
        await until(lambda: provider.images, 10)
        async with panel.context.expect_page(timeout=6000) as opened:
            await panel.click("#station",timeout=5000)
        station = await opened.value
        station.on("pageerror", lambda e: errors.append(str(e)))
        await station.wait_for_selector("#workspace",timeout=6000)
        assert not await station.locator("#photoBox").is_visible()
        assert not await station.evaluate("!!sessionStorage.panel || !!window.opener || !!location.hash")
        assert secret not in await station.content()
        assert g.local not in await station.content()
        await panel.click("#shareStation",timeout=5000)
        await station.wait_for_selector("#photo",timeout=7000)
        assert await station.locator("#photo").evaluate("img => img.naturalWidth>0")
        await phone.click("#camera")
        await until(lambda: not c.camera_on)
        await station.wait_for_selector("#photoBox",state="hidden",timeout=4000)
        assert not await station.locator("#photo").get_attribute("src")
        await station.close()
        print("PASS isolated diagnostic view, opt-in camera sharing, cleared on stop",flush=True)
        print("PASS optional camera and stop", flush=True)
        from takeover_guard import Lease
        import win32event
        with Lease(g.project.file) as lease:
            await phone.click("#more",timeout=4000)
            await phone.click("#stopDesktop",timeout=4000)
            await until(lambda: win32event.WaitForSingleObject(lease.event, 0)==0)
        print("PASS paired phone stop reaches matching desktop plan", flush=True)
        await phone.click("#hang")
        await until(lambda: g.call is None and c.backend.proc.returncode is not None)
        await until(lambda: not Path(c.backend.tmp.name).exists())
        await phone.wait_for_function("ws.readyState===WebSocket.CLOSED && !active && !ready", timeout=6500)
        await until(lambda: not g.public.pending)
        assert await phone.evaluate("!stream.getTracks().some(t=>t.readyState==='live')")
        await panel.click("#qClear")
        await until(lambda: g.qwen is None)
        assert not errors, errors
        print("PASS hangup, gateway shutdown, key cleared")
    except Exception:
        if g.call:
            print(
                "metrics",
                g.call.metrics(),
                "recent",
                [(x["type"], x.get("message", "")) for x in g.call.log],
                "up/down/image",
                provider.up,
                provider.down,
                provider.images,
                "kinds",
                [i.get("type") for i in provider.items],
                errors,
            )
        raise
    finally:
        if g.call:
            await g.call.ws.close()
        await g.public.close()
        await ctx.close()
        for r in reversed(g.runs):
            await r.cleanup()
        await runner.cleanup()


async def main():
    import hashlib
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser

    with tempfile.TemporaryDirectory() as td:
        folder = Path(td)
        tls(folder, "127.0.0.1")
        leaf = x509.load_pem_x509_certificate((folder / "server.pem").read_bytes())
        key = leaf.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
        spki = base64.b64encode(hashlib.sha256(key).digest()).decode()
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                channel="msedge",
                headless=True,
                args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                    "--autoplay-policy=no-user-gesture-required",
                    "--ignore-certificate-errors-spki-list=" + spki,
                ],
            )
            try:
                await run(folder, browser)
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
