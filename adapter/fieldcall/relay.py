"""Opt-in short-lived phone transport. The only HTTP upstream is a private phone-only app."""

import asyncio, os, time, json, re, ipaddress, logging, base64, hashlib, hmac, secrets
from pathlib import Path
from aiohttp import web

# Pinned ED25519 SHA256:pG6qrBxubYfWa1Zadu/V0NUgjEDiBds/7e2xzte/QNM
# https://localhost.run/docs/security
HOST_KEY = (
    "localhost.run ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILVqOuSMnyeGDVO1lG6EaG5In/dXABCchhmHKkuRU2s9"
)
STUN = "stun:stun.cloudflare.com:3478"
PHONE_NONCE = web.ResponseKey("fieldNonce", str)


# aioice exposes host discovery as a module function. Serialise the two gathers
# so desktop→Codex and phone→desktop cannot leak one another's interface.
GATHER = asyncio.Lock()


def media_address(bind, plc):
    """Keep the HTTP server on loopback; gather ICE only on the business uplink."""
    if not ipaddress.ip_address(bind).is_loopback:
        return bind
    from .codex_live import uplink
    import psutil

    address = uplink()
    for entries in psutil.net_if_addrs().values():
        for nic in entries:
            if nic.address != address or not nic.netmask:
                continue
            subnet = ipaddress.ip_network(f"{address}/{nic.netmask}", strict=False)
            if plc and ipaddress.ip_address(plc) in subnet:
                return None
            return address
    return None


async def relay_ips(servers):
    """Allow relay candidates only from the configured managed TURN server."""
    hosts = set()
    for server in servers:
        url = server["urls"]
        if not url.startswith(("turn:", "turns:")):
            continue
        hostname = url.split(":")[1]
        try:
            rows = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(hostname, None), 2)
            hosts.update(row[4][0] for row in rows if ipaddress.ip_address(row[4][0]).is_global)
        except (OSError, TimeoutError):
            pass
    return hosts


def public_peer(req):
    # Never send ICE probes to IPs supplied by a browser. Only use a global
    # address identified by the trusted final relay, and otherwise rely on WSS.
    raw = req.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
    try:
        ip = ipaddress.ip_address(raw)
        if ip.is_global and not ip.is_multicast:
            return str(ip)
    except ValueError:
        pass
    return ""


def ice_config():
    """Optional coturn REST shared secret stays on this host. Each call gets short-lived credentials."""
    urls = [{"urls": STUN}]
    url = os.environ.get("FREEFALL_TURN_URL", "")
    secret = os.environ.get("FREEFALL_TURN_SECRET", "")
    if url and secret:
        if not re.fullmatch(r"turns?:[a-zA-Z0-9.-]+:\d{1,5}(?:\?transport=(?:tcp|udp))?", url):
            raise ValueError("Invalid TURN endpoint")
        user = f"{int(time.time()) + 3600}:field"
        password = base64.b64encode(
            hmac.new(secret.encode(), user.encode(), hashlib.sha1).digest()
        ).decode()
        urls.append(dict(urls=url, username=user, credential=password))
    return urls


class PublicPhone:
    def __init__(self, host):
        self.host = host
        self.runner = None
        self.proc = None
        self.origin = ""
        self.status = "未开启"
        self.task = None
        self.pending = 0
        self.lock = asyncio.Lock()

    @property
    def active(self):
        return bool(self.task and not self.task.done())

    async def enable(self):
        async with self.lock:
            if self.active:
                return
            self.status = "正在建立公网连接"
            from .gateway import headers, WEB

            app = web.Application(middlewares=[headers])

            async def mobile(req):
                if not self.origin or req.host != self.origin[8:]:
                    raise web.HTTPNotFound()
                if self.pending >= 8:
                    raise web.HTTPTooManyRequests()
                self.pending += 1
                try:
                    return await self.host.pair_phone(req, wide=True)
                finally:
                    self.pending -= 1

            # One compressed document avoids additional high-latency TLS requests.
            html = (WEB / "phone.html").read_text("utf8")
            html = html.replace(
                '<link rel="stylesheet" href="/phone.css">',
                '<link rel="icon" href="data:,"><style nonce="__NONCE__">'
                + (WEB / "phone.css").read_text("utf8")
                + "</style>",
            )
            for file in ("secure.js", "voice.js", "phone.js"):
                html = html.replace(
                    f'<script src="/{file}"></script>',
                    '<script nonce="__NONCE__">' + (WEB / file).read_text("utf8") + "</script>",
                )

            async def index(req):
                if not self.origin or req.host != self.origin[8:]:
                    raise web.HTTPNotFound()
                nonce = secrets.token_urlsafe(20)
                res = web.Response(text=html.replace("__NONCE__", nonce), content_type="text/html")
                res[PHONE_NONCE] = nonce
                # The entire mobile page is inline. Its WebSocket uses a separate
                # connection, so an idle document socket need not outlive the call.
                res.force_close()
                res.enable_compression()
                return res

            app.router.add_get("/", index)
            app.router.add_get("/call", mobile)
            self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", 0).start()
            self.task = asyncio.create_task(self.maintain(self.runner.addresses[0][1]))

    def change(self, origin):
        if origin != self.origin:
            self.origin = origin
            self.host.render_remote()

    async def maintain(self, port):
        keyfile = self.host.folder / "relay.host"
        keyfile.write_text(HOST_KEY + "\n", encoding="ascii")
        path = str(Path(os.environ["WINDIR"]) / "System32/OpenSSH/ssh.exe")
        # No user SSH configuration, private keys, agent or shell. Only the phone listener above.
        args = [
            path,
            "-T",
            "-F",
            "none",
            "-o",
            f'UserKnownHostsFile="{keyfile.as_posix()}"',
            "-o",
            "HostKeyAlgorithms=ssh-ed25519",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityFile=none",
            "-o",
            "IdentityAgent=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=20",
            "-o",
            "ServerAliveCountMax=2",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
            "--",
            "--output",
            "json",
        ]
        fails = 0
        while fails < 3 and not self.host.done.is_set():
            try:
                self.proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    creationflags=0x08000000,
                )
                since = time.monotonic()
                while True:
                    if self.origin:
                        line = await self.proc.stdout.readline()
                    else:
                        line = await asyncio.wait_for(
                            self.proc.stdout.readline(), max(0.1, 35 - (time.monotonic() - since))
                        )
                    if not line:
                        break
                    if not line.lstrip().startswith(b"{"):
                        continue
                    item = json.loads(line)
                    if item.get("type") != "run.localhost.tunnel.registered":
                        continue
                    name = item["data"]["address"].lower()
                    if not re.fullmatch(
                        r"[a-z0-9-]{6,64}\.(?:app\.)?(?:lhr\.life|lhr\.rocks|lhr\.fun|localhost\.run)",
                        name,
                    ):
                        raise ValueError("unexpected relay hostname")
                    self.change("https://" + name)
                    self.status = "4G / 5G 入口已开启"
                    fails = 0
            except (OSError, ValueError, KeyError, TimeoutError) as err:
                logging.warning("phone transport: %s", type(err).__name__)
            finally:
                self.change("")
                if self.proc and self.proc.returncode is None:
                    try:
                        self.proc.terminate()
                    except ProcessLookupError:
                        pass
                    await self.proc.wait()
                self.proc = None
            fails += 1
            self.status = "正在恢复公网连接"
            if fails < 3:
                await asyncio.sleep(fails * 4)
        self.status = "公网入口未连接，检查业务网后重新开启"
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    async def close(self):
        async with self.lock:
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
                self.task = None
            self.change("")
            if self.runner:
                await self.runner.cleanup()
                self.runner = None
            self.status = "未开启"
