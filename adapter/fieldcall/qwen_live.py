"""Qwen Audio Agent 2.2, GCP 7. One short-lived local Gateway per consenting phone."""

import asyncio, base64, json, os, secrets, re, socket, sys, tempfile, time
from pathlib import Path
from io import BytesIO
from PIL import Image
from freefall.live.qwen import MAX_JPEG_BYTES, _fit_jpeg, _fits_screen
import aiohttp
from aiohttp import web
from freefall.live.base import LiveEvent
from .dialogue import normalize

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "local" / "fieldcall" / "qwen" / "node_modules"
NODE = INSTALL / "node-win-x64" / "bin" / "node.exe"
PKG = INSTALL / "qwen-audio-agent"
SCRIPT = ROOT / "scripts" / "field_engine.py"
TITLE = "千问实时语音 · 工程只读"


def config(key, workspace, region="cn-beijing"):
    key = key.strip()
    workspace = workspace.strip()
    if not re.fullmatch(r"[a-zA-Z0-9._-]{12,256}", key):
        raise ValueError("请填写百炼 API Key")
    if region not in ("cn-beijing", "ap-southeast-1"):
        raise ValueError("请选择服务地域")
    if workspace:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", workspace):
            raise ValueError("请填业务空间 ID，无需输入网址")
        model = "qwen3.8-omni-flash-realtime"
        host = f"{workspace}.{region}.maas.aliyuncs.com"
    else:
        model = "qwen3.5-omni-plus-realtime"
        host = "dashscope.aliyuncs.com" if region == "cn-beijing" else "dashscope-intl.aliyuncs.com"
    return {
        "QWEN_AUDIO_REALTIME_API_KEY": key,
        "QWEN_AUDIO_REALTIME_MODEL": model,
        "QWEN_AUDIO_REALTIME_URL": f"wss://{host}/api-ws/v1/realtime",
    }


def runtime():
    if not (PKG / "server/src/index.mjs").exists():
        raise RuntimeError("请安装现场实时语音组件")
    if NODE.is_file():
        return NODE
    raise RuntimeError("实时语音运行环境尚未就绪")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StationTools:
    """Per-call capability. The agent cannot pick a host, open projects or request writes."""

    def __init__(self, call):
        self.call = call
        self.token = secrets.token_hex(24)
        self.runner = None

    async def start(self):
        app = web.Application(client_max_size=24000)
        app.router.add_post("/read", self.read)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        return {"FF_QUERY_PORT": str(self.runner.addresses[0][1]), "FF_QUERY_TOKEN": self.token}

    async def read(self, request):
        c = self.call
        if c.ended or not secrets.compare_digest(
            request.headers.get("Authorization", "").encode(), ("Bearer " + self.token).encode()
        ):
            raise web.HTTPForbidden()
        body = await request.json()
        q = normalize(str(body.get("query", ""))[:1800])
        if not q:
            raise web.HTTPBadRequest()
        s = c.sig
        p = c.host.project
        s.fresh()
        reply = c.dialog.answer(q)
        result = {
            "project": p.label,
            "source": s.state,
            "valid": s.ready,
            "summary": reply["voice"],
            "details": reply.get("items", [])[:10],
        }
        if body.get("detail"):
            keys = p.points(q)
            result["references"] = {
                k: p.evidence(k, s.values if s.ready and k not in s.excluded else {}) for k in keys[:5]
            }
        c.reads += 1
        c.emit(dict(type="working", text="工程查阅完成 · " + reply["title"]))
        return web.json_response(result)

    async def close(self):
        if self.runner:
            await self.runner.cleanup()


class QwenLive:
    max_fps = 1.0

    def __init__(self, call, settings):
        self.call, self.settings = call, settings
        self.client = self.proc = self.tmp = self.ws = None
        self.tools = StationTools(call)
        self.media_lock = asyncio.Lock()
        self.caps = set()
        self.playing = set()
        self.fail = "实时会话不可用，请核对百炼模型权限和连接"
        self.ready = False
        self.audio_ws = None

    def environment(self, root, system, local, port, auth):
        # Do not give the Agent the user's home, shell customizations or other model credentials.
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "PATH",
                "PATHEXT",
                "SYSTEMDRIVE",
                "TEMP",
                "TMP",
                "LANG",
                "NUMBER_OF_PROCESSORS",
            }
        }
        python = Path(sys.executable)
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        env.update(local)
        env.update(self.settings)
        env.update(
            {
                "PORT": str(port),
                "HOST": "127.0.0.1",
                "QWAUDIO_CONFIG_DIR": str(root),
                "QWAUDIO_DATA_DIR": str(root / "data"),
                "QWAUDIO_STATE_DIR": str(root / "state"),
                "QWAUDIO_CACHE_DIR": str(root / "cache"),
                "USERPROFILE": str(root),
                "HOME": str(root),
                "APPDATA": str(root / "AppData/Roaming"),
                "LOCALAPPDATA": str(root / "AppData/Local"),
                "QWEN_AUDIO_GATEWAY_ACCESS_TOKEN": auth,
                "QWEN_AUDIO_LOG_LEVEL": "error",
                "QWEN_AUDIO_REALTIME_PROVIDER": "dashscope",
                "QWEN_AUDIO_FRONTEND_MCP_CONFIG": str(root / "station.json"),
                "AGENT_PROTOCOL": "acp",
                "ACP_LABEL": "Freefall 工程查询",
                "ACP_WORKSPACE": str(root),
                "ACP_COMMAND": str(python),
                "ACP_ARGS": json.dumps(["-IB", "-X", "utf8", str(SCRIPT), "--acp"]),
                "QWEN_AUDIO_AGENT_ACP_FORWARD_ENV": "FF_QUERY_PORT,FF_QUERY_TOKEN",
            }
        )
        transport = dict(
            type="stdio",
            command=str(python),
            args=["-IB", "-X", "utf8", str(SCRIPT), "--mcp"],
            env={k: "$" + "{" + k + "}" for k in local},
        )
        services = {
            "freefall": {
                "enabled": True,
                # Cold Python imports can exceed the gateway's 8s default under load.
                "connectTimeoutMs": 25000,
                "transport": transport,
                "tools": {"read_station": {"enabled": True}, "trace_io": {"enabled": True}},
            }
        }
        (root / "station.json").write_text(json.dumps({"version": 1, "servers": services}), "utf8")
        (root / "ASSISTANT.md").write_text(
            system
            + "\n你是工位现场语音助手。简短中文，可随时打断。用 read_station 查信号、报警、诊断，trace_io 查点表、图纸、程序。较长的工程追查交给后台 Freefall，只能查本工位。没有实时读数就直说。用户打断播报不代表取消工程操作。",
            "utf8",
        )
        return env

    async def connect(self, system, tools=None):
        self.ready = False
        self.audio_ws = None
        self.caps.clear()
        node = runtime()
        auth = secrets.token_urlsafe(32)
        port = free_port()
        self.tmp = tempfile.TemporaryDirectory(prefix="ff-voice-", ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        local = await self.tools.start()
        env = self.environment(root, system, local, port, auth)
        self.proc = await asyncio.create_subprocess_exec(
            str(node),
            "--import",
            (ROOT / "scripts/field-voice/parent.mjs").as_uri(),
            str(PKG / "server/src/index.mjs"),
            cwd=PKG,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        self.client = aiohttp.ClientSession(trust_env=False)
        for _ in range(120):
            if self.proc.returncode is not None:
                self.fail = "本机千问网关未能启动"
                raise RuntimeError(self.fail)
            try:
                self.ws = await self.client.ws_connect(
                    f"http://127.0.0.1:{port}/api/realtime",
                    headers={"Authorization": "Bearer " + auth},
                    heartbeat=18,
                )
                break
            except aiohttp.ClientConnectorError:
                await asyncio.sleep(0.1)
        if not self.ws:
            raise TimeoutError("gateway")
        await self.send(
            "session.hello",
            protocol={"min": "7.0.0", "max": "7.0.0"},
            client={"type": "web", "version": "1.0.0", "instance_id": "ff_" + secrets.token_hex(8)},
            capabilities=[
                "input.audio",
                "input.text",
                "input.image_buffer",
                "session.heartbeat",
                "playback.receipts",
            ],
            locale="zh-CN",
            time_zone="Asia/Shanghai",
            connection={
                "voice_enabled": True,
                "input_enabled": True,
                "output_enabled": True,
                "text_only": False,
            },
        )
        while not self.ready:
            evt = await self.receive()
            if evt.get("type") == "voice.ready":
                if evt.get("inputSampleRate", 16000) != 16000:
                    raise ValueError("sample rate")
                # Voice readiness alone says nothing about the scoped engineering tools.
                self.fail = "千问已连接，工位查询工具未就绪"
                async with self.client.get(
                    f"http://127.0.0.1:{port}/api/health",
                    headers={"Authorization": "Bearer " + auth}, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=4),
                ) as response:
                    response.raise_for_status()
                    self.check_tools(await response.json())
                self.fail = "实时会话不可用，请核对百炼模型权限和连接"
                self.ready = True

    @staticmethod
    def check_tools(health):
        mcp = health.get("frontendMcp", {})
        servers = [s for s in mcp.get("servers", []) if s.get("key") == "freefall"]
        if not (mcp.get("initialized") and mcp.get("ok") and len(servers) == 1
                and servers[0].get("enabled") and servers[0].get("tools") == 2):
            raise RuntimeError("Both read-only station tools are required")

    async def send(self, typ, **data):
        await self.ws.send_json({"type": typ, "event_id": "ff_" + secrets.token_hex(10), **data})

    async def receive(self):
        d = await self.ws.receive_json()
        t = d.get("type")
        if t == "session.ping":
            await self.send("session.pong", request_event_id=d.get("event_id"))
        elif t == "session.ready":
            self.caps = set(d.get("capabilities", []))
        elif t == "error" or (
            t == "voice.connection" and d.get("state") in ("unavailable", "disconnected")
        ):
            desc = str(d).lower()
            if re.search("api.?key|401|403|arrearage|quota|workspace", desc):
                self.fail = "百炼认证或额度异常，请核对密钥、地域和业务空间"
            raise RuntimeError(self.fail)
        return d

    async def send_audio(self, data, rate):
        ws = self.ws
        if not self.ready or not data or ws is None:
            return
        if rate != 16000 or len(data) % 2:
            raise ValueError("Expected 16 kHz PCM16")
        async with self.media_lock:
            if self.ws is not ws or not self.ready or self.call.ended:
                return
            await self.send("input_audio_buffer.append", audio=base64.b64encode(data).decode())
            if self.ws is ws and self.ready:
                self.audio_ws = ws

    async def send_frame(self, frame, note=""):
        ws = self.ws
        epoch = self.call.frame_epoch

        def allowed():
            return (self.ready and ws is not None and self.ws is ws and self.audio_ws is ws
                    and self.call.camera_on and not self.call.ended and epoch == self.call.frame_epoch
                    and "input.image_buffer" in self.caps)

        if not allowed() or not _fits_screen(frame):
            return False
        jpeg = frame.jpeg
        if len(jpeg) > MAX_JPEG_BYTES:
            def compress():
                with Image.open(BytesIO(frame.jpeg)) as image:
                    if image.size != (frame.width, frame.height):
                        return None
                    return _fit_jpeg(image.convert("RGB"))

            try:
                jpeg = await asyncio.to_thread(compress)
            except (ValueError, OSError):
                return False
        async with self.media_lock:
            if not jpeg or not allowed():
                return False
            await self.send(
                "input_image_buffer.append",
                media_type="image/jpeg",
                occurred_at=int(time.time() * 1000),
                image=base64.b64encode(jpeg).decode(),
            )
        return True

    async def receipt(self, rid, state):
        if not isinstance(rid, str) or rid not in self.playing or not self.ready:
            return
        event = {
            "start": "started",
            "end": "ended",
            "interrupted": "cancelled",
            "error": "cancelled",
        }.get(state)
        if event:
            if event != "started":
                self.playing.discard(rid)
            await self.send("playback." + event, responseId=rid)

    async def events(self):
        while self.ready:
            d = await self.receive()
            t = d.get("type")
            if t in ("audio.delta", "response.output_audio.delta"):
                data = base64.b64decode(d.get("audio") or d.get("delta") or "")
                if data:
                    rid = d.get("responseId", "")
                    if rid:
                        self.playing.add(rid)
                    # The receiving browser is the only place that knows when playback ends.
                    self.call.live_bytes += len(data)
                    self.call.emit(
                        dict(type="pcm", data=base64.b64encode(data).decode(), hz=24000, rid=rid)
                    )
            elif t == "audio.done" and d.get("responseId") in self.playing:
                self.call.emit(dict(type="pcmEnd", rid=d["responseId"]))
            elif t in ("playback.clear", "response.interrupted"):
                yield LiveEvent("interrupted")
            elif t == "transcript.final":
                if d.get("role") == "user":
                    yield LiveEvent("transcript_in", text=d.get("content", ""), final=True)
                elif d.get("role") == "assistant":
                    yield LiveEvent("transcript_out", text=d.get("content", ""), final=True)
                    yield LiveEvent("turn_complete")
            elif t in ("task.accepted", "task.running", "task.completed", "task.failed"):
                if t == "task.completed" and d.get("task", {}).get("result"):
                    self.call.emit(
                        dict(
                            type="answer",
                            title="后台工程查询",
                            voice=str(d["task"]["result"])[:900],
                            items=[],
                        )
                    )
                self.call.emit(
                    dict(
                        type="working",
                        text={
                            "task.accepted": "已接收工程查询",
                            "task.running": "正在查工程",
                            "task.completed": "工程查询完成",
                            "task.failed": "工程查询未完成",
                        }[t],
                    )
                )

    async def close(self):
        self.ready = False
        self.audio_ws = None
        if self.ws and not self.ws.closed:
            try:
                await asyncio.wait_for(self.ws.close(), 1)
            except (OSError, TimeoutError):
                pass
        if self.client:
            await self.client.close()
        # Let the gateway finish its in-flight read replies and close its own
        # keep-alive sockets before the station listener disappears.
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 3)
            except TimeoutError:
                if self.proc.returncode is None:
                    self.proc.terminate()
                await self.proc.wait()
        await self.tools.close()
        if self.tmp:
            self.tmp.cleanup()
