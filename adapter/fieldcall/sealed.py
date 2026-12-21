"""Application-layer protection for the relay path. The QR fragment never goes into HTTP."""

import asyncio
import base64
import json
import secrets
from aiohttp import WSMsgType
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CONTEXT = b"Freefall-FieldCall/1"


class Cipher:
    def __init__(self, secret, salt, server):
        block = HKDF(algorithm=SHA256(), length=64, salt=salt, info=CONTEXT).derive(
            secret.encode("ascii")
        )
        forward, backward = AESGCM(block[:32]), AESGCM(block[32:])
        self.tx, self.rx = (backward, forward) if server else (forward, backward)
        self.nwrite = self.nread = 0

    def encode(self, raw):
        self.nwrite += 1
        return self.tx.encrypt(self.nwrite.to_bytes(12, "big"), raw, CONTEXT)

    def decode(self, packet):
        self.nread += 1
        return self.rx.decrypt(self.nread.to_bytes(12, "big"), packet, CONTEXT)


class RelaySocket:
    wide = True

    def __init__(self, ws, addr):
        self.ws = ws
        self.peer_ip = addr
        self.lock = asyncio.Lock()

    @property
    def closed(self):
        return self.ws.closed

    async def unlock(self, pair, resume):
        salt = secrets.token_bytes(32)
        await self.ws.send_json(dict(type="challenge", salt=base64.b64encode(salt).decode()))
        msg = await self.ws.receive(timeout=14)
        if msg.type != WSMsgType.BINARY or len(msg.data) > 120 or len(msg.data) < 18:
            raise ValueError("invalid response")
        renewing = msg.data[0] == 1
        secret = resume if renewing else pair
        if not secret:
            raise ValueError("expired")
        self.cipher = Cipher(secret, salt, True)
        if self.cipher.decode(msg.data[1:]) != b"field-call":
            raise ValueError("invalid proof")
        return {"resume" if renewing else "pair": secret}

    async def send_json(self, d):
        data = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()
        async with self.lock:
            await self.ws.send_bytes(self.cipher.encode(data))

    async def close(self):
        await self.ws.close()

    def decrypt(self, msg):
        if msg.type != WSMsgType.BINARY:
            raise ValueError("expected ciphertext")
        plain = self.cipher.decode(msg.data)
        if plain[:1] == b"{":
            return json.loads(plain.decode())
        if plain[:1] not in (b"A", b"V", b"P", b"O", b"U"):
            raise ValueError("invalid frame")
        return plain
