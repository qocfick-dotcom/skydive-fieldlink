"""Network-free Field Call mobile tests. No public relay, assets or model keys."""

import os, unittest, sys, json, base64, secrets, tempfile
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from aiohttp import ClientSession
from cryptography.exceptions import InvalidTag

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fieldcall_suite import fixture, ports
from fieldcall.gateway import Gateway
from fieldcall.sealed import Cipher
from fieldcall.relay import public_peer, ice_config, media_address
from fieldcall.voice import narrow


class Channel(unittest.TestCase):
    def test_directions_salt_and_integrity(self):
        secret = secrets.token_urlsafe(24)
        salt = os.urandom(32)
        phone, pc = Cipher(secret, salt, False), Cipher(secret, salt, True)
        data = phone.encode(b"hello")
        self.assertEqual(pc.decode(data), b"hello")
        self.assertEqual(phone.decode(pc.encode(b"ok")), b"ok")
        for bad in (
            pc,
            Cipher(secret, os.urandom(32), True),
            Cipher("other", salt, True),
            Cipher(secret, salt, False),
        ):
            with self.assertRaises(InvalidTag):
                bad.decode(data)
        with self.assertRaises(InvalidTag):
            Cipher(secret, salt, True).decode(data[:-1] + bytes([data[-1] ^ 1]))

    def test_ice_privacy(self):
        for addr in ["127.0.0.1", "192.168.22.20", "::1", "169.254.1.1", "junk", "8.8.8.8, 10.1.1.2"]:
            self.assertFalse(public_peer(SimpleNamespace(headers={"X-Forwarded-For": addr})))
        with patch.dict(
            os.environ,
            {
                "FREEFALL_TURN_URL": "turns:example.org:443?transport=tcp",
                "FREEFALL_TURN_SECRET": "fixture-123",
            },
        ):
            ice = ice_config()
            self.assertEqual(len(ice), 2)
            self.assertNotIn("fixture-123", str(ice))

    def test_business_interface_for_mobile(self):
        address = "192.168.33.2"
        card = SimpleNamespace(address=address, netmask="255.255.255.0")
        with patch("fieldcall.codex_live.uplink",return_value=address), patch("psutil.net_if_addrs",return_value={"WLAN":[card]}):
            self.assertEqual(media_address("127.0.0.1","10.77.81.25"),address)
            self.assertIsNone(media_address("127.0.0.1","192.168.33.5"))
            self.assertEqual(media_address("192.168.87.1","10.77.81.25"),"192.168.87.1")

    def test_voice_fallback(self):
        self.assertEqual(narrow(b"\x80" * 800), bytes(3200))


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_phone_initiated_ice(self):
        """No forwarded peer address, authenticated inbound ICE on loopback only."""
        import aiortc
        import asyncio

        a, b = [aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=[])) for _ in range(2)]
        try:
            up = asyncio.Event()
            channel = a.createDataChannel("events")

            @channel.on("open")
            def sent():
                channel.send("hello")

            @b.on("datachannel")
            def take(ch):
                @ch.on("message")
                def got(x):
                    if x == "hello":
                        up.set()

            with patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]):
                await a.setLocalDescription(await a.createOffer())
                sdp = "\r\n".join(
                    x for x in a.localDescription.sdp.split("\r\n")
                    if not x.startswith(("a=candidate:", "a=end-of-candidates"))
                )
                await b.setRemoteDescription(aiortc.RTCSessionDescription(sdp=sdp, type="offer"))
                await b.setLocalDescription(await b.createAnswer())
                await a.setRemoteDescription(b.localDescription)
            await asyncio.wait_for(up.wait(), 6)
            self.assertEqual(b.iceConnectionState, "completed")
        finally:
            await asyncio.gather(a.close(), b.close())

    async def test_remote(self):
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
                source="hmi",
                provider="",
            )
            g = Gateway(cfg, fixture(folder))
            g.rotate()

            async def dry(port):
                g.public.change("https://test.app.lhr.life")

            g.public.maintain = dry
            await g.public.enable()
            await g.public.task
            ip, port = g.public.runner.addresses[0]
            base = f"http://{ip}:{port}"
            headers = {"Host": g.public.origin[8:], "Origin": g.public.origin}
            try:
                async with ClientSession() as client:
                    async with client.get(base, headers=headers) as resp:
                        self.assertEqual(resp.status, 200)
                        doc = await resp.text()
                        self.assertIn("class RelayLink", doc)
                        self.assertIn("class MobileVoice", doc)
                        self.assertNotIn(g.project.plc, doc)
                        self.assertNotIn(g.pair, doc)
                        self.assertNotIn("__NONCE__", doc)
                        self.assertIn("nonce-", resp.headers["Content-Security-Policy"])
                    for path in (
                        "/panel.js",
                        "/info",
                        "/stop",
                        "/feed",
                        "/dialog",
                        "/Freefall.cer",
                        "/mobile",
                    ):
                        async with client.get(base + path, headers=headers) as resp:
                            self.assertEqual(resp.status, 404)

                    async def connect(key):
                        ws = await client.ws_connect(base + "/call", headers=headers)
                        challenge = await ws.receive_json(timeout=3)
                        cipher = Cipher(key, base64.b64decode(challenge["salt"]), False)
                        await ws.send_bytes(b"\0" + cipher.encode(b"field-call"))
                        return ws, cipher

                    key = g.pair
                    ws, cipher = await connect("wrong")
                    self.assertEqual((await ws.receive_json(timeout=2))["type"], "denied")
                    await ws.close()
                    self.assertEqual(g.pair, key)
                    ws, cipher = await connect(key)
                    reply = json.loads(cipher.decode(await ws.receive_bytes(timeout=3)))
                    self.assertEqual(reply["project"], g.project.label)
                    self.assertFalse(g.remote_url)
                    await ws.send_bytes(cipher.encode(b'{"type":"start"}'))
                    msg = json.loads(cipher.decode(await ws.receive_bytes(timeout=2)))
                    self.assertIn(msg["type"], ("hello", "source"))
                    await ws.send_bytes(cipher.encode(b'{"type":"bye"}'))
                    async for _ in ws:
                        pass
                    self.assertTrue(g.remote_url)
                    self.assertNotEqual(key, g.pair)
            finally:
                await g.public.close()
                self.assertFalse(g.remote_url)


if __name__ == "__main__":
    unittest.main()
