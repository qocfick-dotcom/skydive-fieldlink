"""Separate LAN listener, local dashboard, and one expiring phone pairing."""

import asyncio, base64, hashlib, io, ipaddress, json, logging, os, secrets, ssl, time
from pathlib import Path
from datetime import datetime, timedelta, timezone
import qrcode
from aiohttp import web, WSMsgType
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from .call import Call
from .station import StationView
from . import lan
from .codex_link import Conversation
from .relay import PublicPhone, public_peer, ice_config, PHONE_NONCE
from .sealed import RelaySocket
from cryptography.exceptions import InvalidTag
from .media import Speech, Vision
from io_watch import now_ms

WEB = Path(__file__).parent / "web"


def tls(folder, ip):
    keyfile, certfile, ca = [folder / p for p in ("phone.key", "server.pem", "Freefall.cer")]
    addr = ipaddress.ip_address(ip)
    now = datetime.now(timezone.utc)
    if all(p.is_file() for p in (keyfile, certfile, ca)):
        old = x509.load_pem_x509_certificate(certfile.read_bytes())
        if (
            old.not_valid_after_utc - now
        ).days < 1 or addr not in old.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.IPAddress):
            old = None
    else:
        old = None
    if not old:

        def name(s):
            return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, s)])

        def start(subj, issuer, key):
            return (
                x509.CertificateBuilder()
                .subject_name(subj)
                .issuer_name(issuer)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=10))
                .not_valid_after(now + timedelta(days=14))
            )

        # Ephemeral signer. Never write the CA signing key to disk.
        root = ec.generate_private_key(ec.SECP256R1())
        owner = name("Freefall Field " + ip)
        auth = (
            start(owner, owner, root)
            .add_extension(x509.BasicConstraints(True, 0), True)
            .add_extension(
                x509.KeyUsage(False, False, False, False, False, True, True, False, False), True
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(root.public_key()), False)
            .sign(root, hashes.SHA256())
        )
        server = ec.generate_private_key(ec.SECP256R1())
        leaf = (
            start(name(ip), owner, server)
            .add_extension(x509.BasicConstraints(False, None), True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(addr)]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root.public_key()), False)
            .sign(root, hashes.SHA256())
        )
        ca.write_bytes(auth.public_bytes(ser.Encoding.DER))
        keyfile.write_bytes(
            server.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
        )
        certfile.write_bytes(leaf.public_bytes(ser.Encoding.PEM) + auth.public_bytes(ser.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile, keyfile)
    return ctx, hashlib.sha256(ca.read_bytes()).hexdigest().upper()


def qr(data):
    q = qrcode.QRCode(box_size=8, border=4)
    q.add_data(data)
    buf = io.BytesIO()
    q.make_image().save(buf, "PNG")
    return buf.getvalue()


@web.middleware
async def headers(req, handler):
    res = await handler(req)
    if not res.prepared:
        res.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; frame-ancestors 'none'; "
                "script-src 'self'; style-src 'self'; connect-src 'self' wss:; object-src 'none'; base-uri 'none'",
            }
        )
        if res.get(PHONE_NONCE):
            nonce = res[PHONE_NONCE]
            res.headers["Content-Security-Policy"] = (
                "default-src 'none'; img-src 'self' blob: data:; media-src 'self' blob:; "
                f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self' wss://{req.host}; "
                "frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
            )
    return res


def page(file):
    async def handler(req):
        return web.FileResponse(WEB / file)

    return handler


def token():
    return secrets.token_urlsafe(24)


def equal(a, b):
    return bool(a and b and isinstance(a, str) and a.isascii() and secrets.compare_digest(a, b))


class Gateway:
    def __init__(self, args, proj):
        self.args, self.project = args, proj
        self.ip = args.bind
        self.folder = args.state
        self.folder.mkdir(parents=True, exist_ok=True)
        self.origin = f"https://{self.ip}:{args.port}"
        self.base = f"http://127.0.0.1:{args.panel}"
        self.station = StationView(proj, self.station_data)
        self.station.authority = self.base[7:]
        self.local = token()
        self.panel = self.base + "/#" + self.local
        self.opened = time.monotonic()
        self.pair, self.resume = None, None
        self.expires = self.rejoin = 0
        self.call = None
        self.conversation = Conversation(self)
        self.qwen = None
        self.original_provider = args.provider
        self.codex_thread = getattr(args, "codex_thread", "")
        self.codex_lock = asyncio.Lock()
        if self.codex_thread:
            from .codex_live import TITLE

            args.provider = TITLE
        self.speech = self.vision = None
        self.failed = set()
        self.asr_lock = asyncio.Lock()
        self.done = asyncio.Event()
        self.switch = asyncio.Lock()
        self.runs = []
        self.jobs = []
        self.pdf = "索引中"
        self.public = PublicPhone(self)
        self.remote_qr = None
        self.listeners = []
        self.interfaces = []
        self.selected = ""
        self.lan_lock = asyncio.Lock()
        self.lan_enabled = bool(getattr(args, "lan", False))
        self.lan_error = ""
        self.lan_signature = None
        self.network_watch = None
        self.cert_qr = None
        self.remote_url = ""
        self.resume_wide = None

    def station_data(self):
        c = self.call
        return (c.sig, c) if c and c.started and not c.ended else (None, None)

    def rotate(self):
        self.pair = token()
        self.expires = time.monotonic() + 3600
        self.resume = None
        self.url = self.origin + "/#" + self.pair
        self.qr = qr(self.url)
        (self.folder / "phone.png").write_bytes(self.qr)
        self.render_remote()

    def render_remote(self):
        self.remote_url = (
            self.public.origin + "/#FC1." + self.pair if self.public.origin and self.pair else ""
        )
        self.remote_qr = qr(self.remote_url) if self.remote_url else None
        path = self.folder / "mobile.png"
        if self.remote_qr:
            path.write_bytes(self.remote_qr)
        else:
            path.unlink(missing_ok=True)

    def ready(self):
        return {
            "speech": bool(self.speech),
            "vision": bool(self.vision),
            "shape": bool(self.vision and self.vision.clip),
            "pdf": self.pdf,
            "failed": sorted(self.failed),
        }

    async def prepare(self):
        async def load(attr, f, *args):
            try:
                setattr(self, attr, await asyncio.to_thread(f, *args))
            except Exception as ex:
                logging.error("%s initialization %s", attr, type(ex).__name__)
                self.failed.add(attr)

        async def drawings():
            fails = await asyncio.to_thread(self.project.add_pdfs)
            self.pdf = f"{len(self.project.docs)} 页索引" + (f"，{len(fails)} 份失败" if fails else "")

        await asyncio.gather(
            load("speech", Speech, self.args.model), load("vision", Vision, self.args.clip), drawings()
        )

    def check(self, req):
        if req.host != self.base[7:] or not equal(req.headers.get("X-Field"), self.local):
            raise web.HTTPForbidden()

    async def info(self, req):
        self.check(req)
        c = self.call
        if req.query.get("brief") == "1":
            return web.json_response(
                dict(
                    connected=bool(c and c.started),
                    state=c.sig.state if c else "等待扫码",
                    engine=self.ready(),
                    points=len(self.project.rows),
                    source=self.args.source,
                )
            )
        if not c and self.pair and time.monotonic() > self.expires:
            self.rotate()
        if not c and not self.pair and time.monotonic() > self.rejoin:
            self.rotate()
        dialog = self.conversation.state(c)
        data = dict(
            stationKey=self.station.key,
            stationShare=bool(c and c.station_share and c.camera_on),
            qwen=self.qwen["QWEN_AUDIO_REALTIME_MODEL"] if self.qwen else "",
            codex=self.codex_thread[-8:],
            lanOptions=[x.info() for x in self.interfaces],
            lanAuto=self.lan_enabled and not self.selected,
            lanError=self.lan_error,
            listening=bool(dialog["ticket"]),
            linked=dialog["linked"],
            pending=dialog["pending"],
            media=c.metrics() if c else {},
            project=self.project.label,
            host=self.ip,
            points=len(self.project.rows),
            url=self.url if self.pair else "",
            connected=bool(c),
            engine=self.ready(),
            cert=self.fp,
            certUrl=f"http://{self.ip}:{self.args.port + 1}/Freefall.cer",
            state=c.sig.state if c else "等待扫码",
            log=c.log if c else [],
            remaining=max(0, int(self.expires - time.monotonic())),
            source=self.args.source,
            provider=self.args.provider,
        )
        data.update(
            mobile=self.remote_url,
            publicState=self.public.status,
            publicOn=self.public.active,
            route=("mobile" if c and getattr(c.ws, "wide", False) else "local") if c else "",
        )
        if req.query.get("qr") == "1" and self.remote_qr:
            data["mobileQr"] = base64.b64encode(self.remote_qr).decode()
        if req.query.get("qr") == "1" and self.pair:
            data["qr"] = base64.b64encode(self.qr).decode()
            if self.cert_qr:
                data["certQr"] = base64.b64encode(self.cert_qr).decode()
        if c and c.photo and time.monotonic() - c.photo_at < 2:
            data["frame"] = base64.b64encode(c.photo).decode()
        return web.json_response(data)

    async def control(self, req):
        self.check(req)
        act = req.match_info["action"]
        if act in ("station-share", "station-hide"):
            c = self.call
            if not c or not c.started or c.ended or not c.camera_on:
                raise web.HTTPConflict(text="相机未开启")
            c.station_share = act == "station-share"
            c.station_since = time.monotonic()
            c.station_vision = None
        elif act == "stop":
            self.done.set()
        elif act == "lan":
            data = await req.json() if req.can_read_body else {}
            try:
                await self.choose_lan(str(data.get("ip") or ""))
            except (OSError, ValueError) as exc:
                raise web.HTTPConflict(text=str(exc)[:120])
            if not self.call and self.public.active:
                await self.public.close()
                self.rotate()
        elif act == "mobile":
            await self.public.enable()
        elif act == "local":
            if self.call and getattr(self.call.ws, "wide", False):
                self.rotate()
                await self.call.ws.close()
            await self.public.close()
        elif act == "rotate":
            self.rotate()
            if self.call:
                await self.call.ws.close()
        elif act == "qwen":
            if self.codex_thread:
                raise web.HTTPConflict(text="当前是 Codex 实时专用入口")
            from .qwen_live import TITLE, config, runtime

            data = await req.json()
            if self.call:
                raise web.HTTPConflict(text="请在通话结束后切换引擎")
            if data.get("clear") is True:
                self.qwen = None
                self.args.provider = self.original_provider
            else:
                try:
                    runtime()
                    setup = config(
                        data.get("key", ""), data.get("workspace", ""), data.get("region", "cn-beijing")
                    )
                except (RuntimeError, ValueError) as exc:
                    raise web.HTTPBadRequest(text=str(exc))
                self.qwen = setup
                self.args.provider = TITLE
            self.rotate()
            if self.qwen and data.get("mobile") is True:
                await self.public.enable()
        elif act == "dialog":
            data = await req.json()
            if self.codex_thread:
                expected = hashlib.sha256((self.local + "/" + self.codex_thread).encode()).hexdigest()
                if not equal(data.get("owner"), expected):
                    raise web.HTTPConflict(text="只允许绑定的原对话接听")
            if (data.get("project"), data.get("plc"), data.get("host")) != (
                str(self.project.file),
                self.project.plc,
                self.project.host,
            ):
                raise web.HTTPConflict(text="工程不匹配")
            return web.json_response(await self.conversation.handle(data))
        elif act == "feed":
            data = await req.json()
            if (
                data.get("project") != str(self.project.file)
                or data.get("plc") != self.project.plc
                or data.get("host") != self.project.host
                or not self.call
                or not self.call.started
            ):
                raise web.HTTPConflict(text="目标工程、PLC、地址或通话不匹配")
            s = self.call.sig
            if data.get("batch") is not None:
                try:
                    s.publish(data["batch"])
                except (KeyError, ValueError, TypeError):
                    raise web.HTTPBadRequest(text="订阅数据无效或当前使用 HMI")
            if data.get("diagnostic"):
                t = data.get("at", 0)
                if not 0 <= now_ms() - t < 30000:
                    raise web.HTTPConflict(text="诊断快照已过期")
                s.last_diag = dict(at=t, lines=[str(x)[:160] for x in data["diagnostic"][:10]])
        else:
            raise web.HTTPNotFound()
        return web.json_response({"ok": True})

    async def pair_phone(self, req, wide=False):
        origin = self.public.origin if wide else self.origin
        if not origin or req.headers.get("Origin") != origin or req.host != origin[8:]:
            raise web.HTTPForbidden()
        transport = web.WebSocketResponse(max_msg_size=3_000_000, heartbeat=16, compress=False)
        await transport.prepare(req)
        ws = transport
        c = None
        try:
            if wide:
                ws = RelaySocket(transport, public_peer(req))
                try:
                    auth = await ws.unlock(self.pair, self.resume)
                except (InvalidTag, ValueError, TimeoutError):
                    await transport.send_json({"type": "denied"})
                    return transport
            else:
                ws.peer_ip = req.remote
                auth = await asyncio.wait_for(ws.receive_json(), 6)
                if not isinstance(auth, dict):
                    return transport
            async with self.switch:
                first = equal(auth.get("pair"), self.pair) and time.monotonic() < self.expires
                rejoin = (
                    wide == self.resume_wide
                    and equal(auth.get("resume"), self.resume)
                    and (self.call or time.monotonic() < self.rejoin)
                )
                if not (first or rejoin) or (self.call and not rejoin):
                    await ws.send_json({"type": "denied"})
                    return transport
                if self.call:
                    prev = self.call
                    await prev.ws.close()
                    await prev.close()
                self.pair = None
                self.render_remote()
                self.resume_wide = wide
                self.resume = token()
                ws.ice = ice_config() if wide else []
                c = self.call = Call(self, ws)
                await ws.send_json(
                    dict(
                        type="paired",
                        dialog=self.conversation.state(c),
                        ice=ws.ice,
                        resume=self.resume,
                        project=self.project.label,
                        provider=self.args.provider,
                        engine=self.ready(),
                    )
                )
            async for msg in transport:
                if wide:
                    data = ws.decrypt(msg)
                elif msg.type == WSMsgType.TEXT:
                    data = json.loads(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    data = msg.data
                else:
                    break
                if isinstance(data, dict) and data.get("type") == "bye":
                    if self.call is c:
                        self.rotate()
                    break
                if not isinstance(data, (dict, bytes)) or self.call is not c:
                    break
                await c.message(data)
        except (TimeoutError, ValueError, TypeError, ConnectionError, AttributeError, InvalidTag):
            pass
        finally:
            if self.call is c and c:
                self.call = None
                self.rejoin = time.monotonic() + 80
            if c:
                await c.close()
            await ws.close()
        return transport

    @staticmethod
    def routes(app, name):
        app.router.add_get("/", page(name + ".html"))
        app.router.add_get("/favicon.ico", page("icon.svg"))
        app.router.add_get("/" + name + ".js", page(name + ".js"))
        if name == "panel":
            app.router.add_get("/style.css", page("style.css"))

    async def serve(self, app, address, port, ctx=None):
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            await web.TCPSite(runner, address, port, ssl_context=ctx).start()
        except BaseException:
            await runner.cleanup()
            raise
        self.runs.append(runner)
        return runner

    async def listen(self, address):
        subnet = ipaddress.ip_network(lan.local_subnet(address, self.project.host))
        if self.listeners and self.ip == address and self.subnet == subnet:
            return
        state = self.folder if address == "127.0.0.1" else self.folder / "lan" / address
        state.mkdir(parents=True, exist_ok=True)
        ctx, fp = tls(state, address)
        cert_bytes = (state / "Freefall.cer").read_bytes()

        @web.middleware
        async def same_network(req, handler):
            if not req.remote or ipaddress.ip_address(req.remote) not in subnet:
                raise web.HTTPForbidden()
            return await handler(req)

        phone = web.Application(middlewares=[headers, same_network])
        self.routes(phone, "phone")
        phone.router.add_get("/phone.css", page("phone.css"))
        phone.router.add_get("/secure.js", page("secure.js"))
        phone.router.add_get("/voice.js", page("voice.js"))
        phone.router.add_get("/call", self.pair_phone)
        cert = web.Application(middlewares=[headers, same_network])

        async def cert_get(req):
            return web.Response(
                body=cert_bytes,
                content_type="application/x-x509-ca-cert",
                headers={"Content-Disposition": 'attachment; filename="Freefall.cer"'},
            )

        cert.router.add_get("/Freefall.cer", cert_get)
        old = self.listeners
        if address == self.ip and old:
            await self.close_listeners(old)
            self.listeners = []
            old = []
        new = []
        try:
            new.append(await self.serve(phone, address, self.args.port, ctx))
            new.append(await self.serve(cert, address, self.args.port + 1))
        except BaseException:
            await self.close_listeners(new)
            raise
        self.listeners = new
        self.ip = address
        self.subnet = subnet
        self.origin = f"https://{address}:{self.args.port}"
        self.fp = fp
        self.cert_qr = (
            qr(f"http://{address}:{self.args.port + 1}/Freefall.cer") if not subnet.is_loopback else None
        )
        self.rotate()
        await self.close_listeners(old)

    async def close_listeners(self, runners):
        for runner in reversed(runners):
            await runner.cleanup()
            self.runs.remove(runner)

    async def choose_lan(self, selected):
        async with self.lan_lock:
            fresh = await asyncio.to_thread(lan.discover, self.project.host)
            choice = lan.preferred(fresh, selected)
            self.interfaces = fresh
            if selected and not choice:
                raise ValueError("所选地址已不可用，请重新识别。")
            address = choice.ip if choice else "127.0.0.1"
            async with self.switch:
                if self.call and self.ip != address:
                    raise ValueError("正在通话，挂断后再切换网卡。")
                if not self.call:
                    await self.listen(address)
                self.selected = selected
                self.lan_enabled = True
                if not self.network_watch:
                    self.network_watch = asyncio.create_task(self.watch_network())
                    self.jobs.append(self.network_watch)
                self.lan_signature = lan.addresses()
                self.lan_error = (
                    ""
                    if choice
                    else ("有多张可用网卡，请选择" if fresh else "请连接 Wi-Fi 或 USB 网卡后重新识别")
                )

    async def watch_network(self):
        while True:
            await asyncio.sleep(5)
            if not self.lan_enabled or self.call or self.public.active or self.lan_lock.locked():
                continue
            try:
                active = await asyncio.to_thread(lan.addresses)
                if active != self.lan_signature:
                    await self.choose_lan(
                        self.selected if any(a == self.selected for _, a, _ in active) else ""
                    )
            except (OSError, ValueError):
                self.lan_error = "网卡状态发生变化，请重新识别"

    async def start(self):
        if self.codex_thread:
            from .codex_app import AppServer

            probe = AppServer(self.codex_thread, self.project.root)
            try:
                await probe.open()
                await probe.identify()
            finally:
                await probe.close()
        dash = web.Application(middlewares=[headers])
        self.routes(dash, "panel")
        self.station.mount(dash)
        dash.router.add_get("/info", self.info)
        dash.router.add_post("/{action}", self.control)
        await self.serve(dash, "127.0.0.1", self.args.panel)
        if self.lan_enabled:
            await self.choose_lan("")
        else:
            await self.listen(self.ip)
        self.jobs.append(asyncio.create_task(self.prepare()))
        if getattr(self.args, "mobile", False):
            await self.public.enable()
        self.args.registry.parent.mkdir(parents=True, exist_ok=True)
        self.args.registry.write_text(
            json.dumps(
                dict(
                    dashboard=self.panel,
                    codex_thread=self.codex_thread,
                    pid=os.getpid(),
                    project=str(self.project.file),
                    host=self.project.host,
                    plc=self.project.plc,
                )
            ),
            encoding="utf8",
        )
        if self.args.open:
            os.startfile(
                self.panel.replace("/#", "/?voice=1#")
                if getattr(self.args, "voice_setup", False)
                else self.panel
            )

    async def run(self):
        try:
            await self.start()
            try:
                await asyncio.wait_for(self.done.wait(), self.args.hours * 3600)
            except TimeoutError:
                pass
        finally:
            if self.call:
                await self.call.ws.close()
            await self.public.close()
            for run in reversed(self.runs):
                await run.cleanup()
            if self.args.registry.is_file() and self.local in self.args.registry.read_text("utf8"):
                self.args.registry.unlink()
            for job in self.jobs:
                job.cancel()
            await asyncio.gather(*self.jobs, return_exceptions=True)
