"""Explicit integration test using the signed-in Codex, synthetic audio/video and an isolated workspace.

No real mic, PLC, external relay or existing thread. This test uses account usage.
"""

import argparse
import asyncio
import base64
import hashlib
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapter"))
sys.path.insert(0, str(ROOT / "tests"))
from fieldcall.codex_app import AppServer, WriterBusy
from fieldcall.gateway import Gateway, tls
from fieldcall.media import say
from fieldcall_suite import fixture, ports

# Both sources exist only in the isolated browser context. Do not use a real device.
SOURCES = r"""
window.RTCPeerConnection=undefined;
navigator.mediaDevices.getUserMedia=async options=>{
  if(options.video) {
    const canvas=document.createElement("canvas");canvas.width=640;canvas.height=360;
    const ctx=canvas.getContext("2d");
    const draw=()=>{
      ctx.fillStyle="#365ee7";ctx.fillRect(0,0,640,360);
      ctx.fillStyle="#ffdc00";ctx.beginPath();ctx.arc(320,180,118,0,Math.PI*2);ctx.fill();
    };
    draw();setInterval(draw,180);return canvas.captureStream(6);
  }
  const ac=new AudioContext(); await ac.resume();
  const speaker=ac.createMediaStreamDestination();
  window.injectVoice=b64=>{
    const bytes=Uint8Array.from(atob(b64),c=>c.charCodeAt(0));
    const pcm=new Int16Array(bytes.buffer);
    const buf=ac.createBuffer(1,pcm.length,16000);
    buf.copyToChannel(Float32Array.from(pcm,v=>v/32768),0);
    const play=ac.createBufferSource();play.buffer=buf;play.connect(speaker);play.start();
  };
  return speaker.stream;
};
"""


async def until(test, wait=20):
    async with asyncio.timeout(wait):
        while not test():
            await asyncio.sleep(0.08)


async def sample_thread(app):
    a = await app.request(
        "thread/start",
        {
            "ephemeral": True,
            "cwd": str(app.root),
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "developerInstructions": "仅测试音视频。只描述图片颜色和形状。禁止使用工具、网络、文件及操作设备。",
        },
    )
    assert a["thread"]["ephemeral"]
    app.thread = a["thread"]["id"]


async def busy_thread(app):
    raise WriterBusy("simulated desktop writer")


async def run(folder, pw, bridge=False, lan=""):
    ip = lan or "127.0.0.1"
    keys = folder if ip == "127.0.0.1" else folder / "lan" / ip
    keys.mkdir(exist_ok=True, parents=True)
    tls(keys, ip)
    leaf = x509.load_pem_x509_certificate((keys / "server.pem").read_bytes())
    public = leaf.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    pin = base64.b64encode(hashlib.sha256(public).digest()).decode()
    browser = await pw.chromium.launch(
        channel="msedge",
        headless=True,
        args=[
            "--use-fake-ui-for-media-stream",
            "--mute-audio",
            "--no-proxy-server",
            "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            "--ignore-certificate-errors-spki-list=" + pin,
        ],
    )
    cfg = SimpleNamespace(
        state=folder,
        registry=folder / "session.json",
        hours=1,
        open=False,
        bind=ip,
        port=ports(),
        panel=ports(),
        source="superplc",
        provider="",
        codex_thread=str(uuid4()),
    )
    while cfg.panel in (cfg.port, cfg.port + 1):
        cfg.panel = ports()
    g = Gateway(cfg, fixture(folder))

    async def skip(*args):
        pass

    async def relay(port):
        ssl, _ = tls(folder, g.ip)
        local = ports()
        await web.TCPSite(g.public.runner, g.ip, local, ssl_context=ssl).start()
        g.public.change(f"https://127.0.0.1:{local}")
        await asyncio.Event().wait()

    g.prepare = skip
    g.public.maintain = relay
    errors = []
    c = None
    try:
        with patch.object(AppServer, "identify", skip):
            await g.start()
        if not lan:
            await g.public.enable()
            await until(lambda: g.remote_url)
        panel = await browser.new_page(viewport={"width": 1365, "height": 844})
        await panel.goto(g.panel)
        await panel.wait_for_selector("#codexConfig")
        assert not await panel.locator("#qKey").is_visible()
        phone = await browser.new_page(
            viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
        )
        phone.on("pageerror", lambda err: errors.append(str(err)))
        await phone.add_init_script(
            SOURCES.replace("window.RTCPeerConnection=undefined;", "") if lan else SOURCES
        )
        await phone.goto(g.url if lan else g.remote_url)
        await phone.wait_for_selector("#voice:enabled", timeout=6000)
        assert await phone.locator("#cloud").is_checked()
        assert await phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
        start = time.monotonic()
        owner = hashlib.sha256((g.local + "/" + g.codex_thread).encode()).hexdigest()
        if bridge:
            await g.conversation.handle(dict(op="wait", owner=owner))
        await phone.click("#voice")
        await until(lambda: g.call and g.call.cloud, 75)
        c = g.call
        assert not c.camera_on and not c.previews
        if lan:
            await until(lambda: c.mode == "rtc" and c.rtt_ms is not None, 9)
            assert not g.public.active and not c.compact_voice
        else:
            assert c.compact_voice
        print(
            "PASS encrypted mobile client · Codex WebRTC · voice only %.1fs"
            % (time.monotonic() - start),
            flush=True,
        )
        await phone.click("#camera")
        await until(lambda: c.backend.camera.frames >= 2)
        buf = await asyncio.to_thread(say, "请仔细分析摄像头里的图形，简短告诉我形状和两种颜色。")
        await phone.evaluate("b=>window.injectVoice(b)", base64.b64encode(buf).decode())
        if bridge:
            await until(lambda: c.link.linked(c))
            await phone.click("#more")
            await phone.wait_for_selector("#lineState")
            await phone.click("#dismiss")
            await phone.click("#messages")
            assert await phone.locator("#message").is_visible()
            await phone.click("#dismiss")
            assert await phone.locator("nav svg").count() == 5
            msg = await g.conversation.handle(dict(op="wait", owner=owner, seconds=24))
            assert msg.get("jpeg") and msg.get("text") and msg["kind"] == "codex-live", list(msg)
            assert c.backend.bridge and c.backend.app.thread != g.codex_thread
            await g.conversation.handle(
                dict(op="reply", owner=owner, id=msg["id"], text="看到了蓝底和黄色圆形。")
            )
            await until(lambda: c.live_bytes > 0 if lan else c.played_ms > 0 and c.voice_played)
            await until(
                lambda: any(
                    r["role"] == "assistant" and "黄" in r["text"] and "蓝" in r["text"]
                    for r in c.backend.transcripts
                ),
                30,
            )
            if lan:
                await phone.wait_for_function(
                    "async()=>{for(const s of (await rtc.getStats()).values()) if(s.type==='inbound-rtp'&&s.kind==='audio'&&s.totalAudioEnergy>0)return true;return false}",
                    timeout=10000,
                )
                assert c.mode == "rtc"
                await phone.click("#camera")
                await until(lambda: not c.camera_on and c.photo is None)
            else:
                await until(lambda: c.played_ms >= c.live_bytes / 48 - 2, 15)
            assert c.voice_sent == 0
            assert c.decode_errors == 0 and c.voice_bytes < c.live_bytes / 5
            assert c.backend.replies == 1 and c.reads == 1 and c.backend.photo_count == 1
            print(
                "PASS busy desktop, live handoff, photo and return",
                c.metrics(),
                c.backend.transcripts,
                flush=True,
            )
            await phone.click("#hang")
            await until(lambda: g.call is None and c.backend.app.proc.returncode is not None)
            assert not errors, errors
            return
        await until(lambda: c.backend.photo_count, 40)
        await until(
            lambda: any(
                x.get("title") == "电脑端 Codex"
                and "黄" in x.get("voice", "")
                and "蓝" in x.get("voice", "")
                and "圆" in x.get("voice", "")
                for x in c.log
            ),
            40,
        )
        await until(
            lambda: any(
                r.get("role") == "assistant" and "黄" in r["text"] for r in c.backend.transcripts
            ),
            30,
        )
        await until(lambda: c.live_bytes > 0 and (c.voice_played or lan), 10)
        assert c.backend.photo_count == 1 and c.reads == 1
        print(
            "PASS synthetic voice + video, visual answer, agent handoff, audio return",
            c.metrics(),
            flush=True,
        )
        await phone.click("#camera")
        await until(lambda: not c.camera_on)
        assert c.backend.camera.current is None
        await phone.click("#hang")
        await until(lambda: g.call is None and c.backend.app.proc.returncode is not None)
        assert not errors, errors
        print("PASS camera off, hangup, CLI exited", flush=True)
    except Exception:
        if g.call:
            print(
                "synthetic test",
                g.call.metrics(),
                [
                    (m["type"], m.get("text") or m.get("message") or m.get("voice", "")[:150])
                    for m in g.call.log
                ][-6:],
                errors,
            )
        raise
    finally:
        # Let Chromium close its idle HTTPS sockets while the test server
        # is still alive. Shutting both ends together causes Winsock 10054.
        await browser.close()
        await asyncio.sleep(0.35)
        if g.call:
            await g.call.ws.close()
        await g.public.close()
        for r in reversed(g.runs):
            await r.cleanup()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--live", action="store_true", help="Use local ChatGPT subscription for a synthetic test"
    )
    parser.add_argument(
        "--bridge", action="store_true", help="Simulate an occupied desktop conversation"
    )
    parser.add_argument(
        "--lan",
        metavar="IP",
        default="",
        help="Use local peer media on this computer's selected Wi-Fi address",
    )
    opt = parser.parse_args()
    if not opt.live:
        parser.error("Pass --live to use your current Codex login.")
    async with async_playwright() as pw:
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(AppServer, "resume", busy_thread if opt.bridge else sample_thread),
        ):
            await run(Path(td), pw, opt.bridge, opt.lan)


if __name__ == "__main__":
    asyncio.run(main())
