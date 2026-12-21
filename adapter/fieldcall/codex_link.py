"""In-memory rendezvous between a participating phone and one waiting desktop turn."""

import asyncio
import base64
import secrets
import time
from aiohttp import web
from .dialogue import card


class Conversation:
    def __init__(self, gateway):
        self.gateway = gateway
        self.owner = self.ticket = ""
        self.until = 0
        self.phone = None
        self.ready = asyncio.Event()
        self.queue = []
        self.since = 0
        self.waiting = False

    def leave(self, phone):
        if self.phone is not phone or phone is None:
            return
        self.phone = None
        self.queue.clear()
        self.ready.set()

    def expire(self):
        if self.owner and time.monotonic() >= self.until:
            self.leave(self.phone)
            self.ticket = self.owner = ""

    def state(self, phone):
        self.expire()
        return {
            "ticket": self.ticket,
            "linked": bool(phone and self.phone is phone),
            "pending": len(self.queue) if phone and self.phone is phone else 0,
        }

    def connect_live(self, phone):
        # The /dialog endpoint validates the listener against the configured thread.
        self.expire()
        if not self.ticket or phone is not self.gateway.call or not getattr(phone, "codex", False):
            return False
        if self.phone is not phone:
            self.phone = phone
            self.since = time.monotonic()
        return True

    def notify(self):
        c = self.gateway.call
        if c and not c.ended:
            if getattr(getattr(c, "backend", None), "bridge", False):
                self.connect_live(c)
            c.emit(dict(type="dialog", dialog=self.state(c)))

    def select(self, phone, ticket):
        self.expire()
        self.leave(phone)
        if ticket and ticket == self.ticket and phone is self.gateway.call and not phone.external:
            self.phone = phone
            self.since = time.monotonic()
        self.notify()

    def linked(self, phone):
        self.expire()
        return self.phone is phone and phone is not None and phone is self.gateway.call

    def frame(self, phone):
        if phone.camera_on and phone.photo_at > self.since and time.monotonic() - phone.photo_at < 4:
            return phone.photo
        return None

    def submit(self, phone, text, kind, photo=None):
        if not self.linked(phone):
            return False
        if len(self.queue) >= 5:
            phone.emit(dict(type="warn", message="还有五条消息在等回复，请稍后再说"))
            return True
        jpeg = photo or self.frame(phone)
        self.queue.append(
            dict(
                id=secrets.token_hex(10),
                text=text[:700],
                kind=kind,
                created=time.monotonic(),
                jpeg=jpeg,
                claimed=False,
            )
        )
        phone.emit(dict(type="working", text="问题和画面已送到电脑" if jpeg else "问题已送到电脑"))
        self.ready.set()
        self.notify()
        return True

    async def handle(self, data):
        self.expire()
        owner = data.get("owner")
        act = data.get("op")
        if (
            not isinstance(owner, str)
            or len(owner) != 64
            or act not in ("wait", "reply", "leave", "frame")
        ):
            raise web.HTTPBadRequest()
        if (self.owner and owner != self.owner) or (not self.owner and act != "wait"):
            raise web.HTTPConflict(text="当前对话未接听或已由其他对话接听")
        if act == "leave":
            self.ready.set()
            self.until = 0
            self.expire()
            self.notify()
            return {"listening": False}
        if act == "wait":
            if self.waiting:
                raise web.HTTPConflict(text="已有接听请求")
            if not self.owner:
                self.owner = owner
                self.ticket = secrets.token_hex(12)
            ticket = self.ticket
            self.waiting = True
            try:
                end = time.monotonic() + min(25, max(0, float(data.get("seconds", 0))))
                self.until = max(self.until, end + 25)
                self.notify()
                while self.ticket == ticket:
                    self.ready.clear()
                    now = time.monotonic()
                    if self.queue and self.linked(self.phone):
                        msg = self.queue[0]
                        if now - msg["created"] > 120:
                            self.queue.pop(0)
                            self.phone.emit(dict(type="warn", message="消息等待超时，请重新提问"))
                            continue
                        msg["claimed"] = True
                        self.until = now + 120
                        self.phone.emit(dict(type="working", text="Codex 已收到，正在回答"))
                        return dict(
                            id=msg["id"],
                            kind=msg["kind"],
                            text=msg["text"],
                            age=round(now - msg["created"], 2),
                            source=self.phone.sig.state,
                            jpeg=base64.b64encode(msg["jpeg"] or b"").decode(),
                        )
                    if now >= end:
                        break
                    try:
                        await asyncio.wait_for(self.ready.wait(), end - now)
                    except TimeoutError:
                        break
                return dict(
                    listening=self.ticket == ticket,
                    paired=bool(self.gateway.call),
                    linked=self.linked(self.phone),
                )
            finally:
                self.waiting = False
        c = self.phone
        if not self.linked(c) or c.ws.closed or c.ended:
            raise web.HTTPConflict(text="手机已断开")
        if act == "frame":
            return {"jpeg": base64.b64encode(self.frame(c) or b"").decode(), "camera": c.camera_on}
        if (
            not self.queue
            or not self.queue[0]["claimed"]
            or self.queue[0]["id"] != data.get("id")
            or time.monotonic() - self.queue[0]["created"] > 120
        ):
            raise web.HTTPConflict(text="问题已失效")
        line = data.get("text")
        if not isinstance(line, str) or not line.strip() or len(line) > 750:
            raise web.HTTPBadRequest(text="请使用 1 到 750 字的简短回答")
        self.queue.pop(0)
        self.until = time.monotonic() + 35
        self.notify()
        if getattr(getattr(c, "backend", None), "bridge", False) and c.cloud:
            await c.backend.desktop_result(line.strip())
        else:
            await c.respond(dict(card("Codex", line.strip()), source="当前调试对话"), c.serial)
        return {"sent": True, "remaining": len(self.queue)}
