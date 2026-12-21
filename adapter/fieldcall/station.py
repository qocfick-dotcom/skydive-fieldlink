"""Read-only station view. Register on a loopback application only."""

import asyncio
import hmac
from pathlib import Path
import secrets
import time

from io_watch import now_ms

WEB = Path(__file__).parent / "web"


def line(value, limit=96):
    return " ".join(str(value or "").split())[:limit]


def project_index(p):
    # Never project source code, root paths, communication settings or raw engineering files.
    rows = []
    for k, name in p.labels.items():
        refs = [line(ref.partition("  ")[0]) for ref in p.refs.get(k, [])[:3]]
        rows.append(dict(point=k, name=line(name), symbol=line(p.rows[k].get("symbol")),
                         refs=refs, pages=[line(x) for x in sorted(p.pages.get(k, ()))[:3]]))
    return dict(project=p.file.name, station=p.station, plc=p.plc, rows=rows)


def snapshot(p, sig, *, connected=False, demo=False, pid=None):
    now = now_ms()
    excluded = set(p.conflicts)
    if sig:
        excluded.update(sig.excluded)
    ready = bool(sig and sig.ready and 0 <= now - sig.at <= 2500)
    frame = sig.frame if ready else {}
    source = ("demo" if demo else "project" if not sig else
              "superplc" if sig.source == "superplc" else frame.get("source", "hmi"))
    if source not in ("sim", "s7", "demo", "project", "superplc", "hmi"):
        source, ready, frame = "hmi", False, {}
    values, events = {}, []
    if ready:
        for watch in sig.watch:
            for k, (t, v) in watch.last.items():
                if k in p.labels and k not in excluded and 0 <= now - t <= 2500:
                    values[k] = v
        for e in sorted(sig.recent, key=lambda x: x["at_ms"]):
            k, t = e["point"], e["at_ms"]
            if k not in p.labels or k in excluded or not 0 <= now - t <= 60000:
                continue
            old, value = e["old"], e["value"]
            if old == value or old not in (0, 1) or value not in (0, 1):
                continue
            duration = e.get("held_ms")
            events.append(dict(point=k, at=t, old=old, value=value, duration=duration))
    ids = frame.get("alarms")
    alarms = None
    if isinstance(ids, list):
        alarms = [dict(code=line(str(k)), text=line(p.alarm.get(str(k), {}).get("text") or "无工程注释"))
                  for k in ids]
    steps = []
    seq = frame.get("seq")
    if isinstance(seq, dict):
        for key, row in seq.items():
            if not isinstance(row, dict) or type(row.get("StepNo")) is not int:
                continue
            num, block = row["StepNo"], row.get("BlockCode")
            auto = p.steps.get("units", {}).get(key, {}).get("auto", {})
            text = auto.get("steps", {}).get(str(num), {}).get("text")
            reason = p.steps.get("blockCodes", {}).get(str(block))
            steps.append(dict(unit=line(key), step=num, name=line(text),
                              reason=line(reason or (f"停步码 {block}" if block else ""))))
    diag = sig.last_diag if sig else None
    if diag and 0 <= now - diag["at"] < 30000:
        diag = dict(at=diag["at"], lines=[line(x, 160) for x in diag["lines"][:10]])
    else:
        diag = None
    return dict(now=now, sampled=sig.at if ready else None, source=source, ready=ready,
                state=("离线演示" if demo else "仅工程资料" if not sig else
                       "采样已过期" if sig.ready and not ready else sig.state),
                connected=connected, windowPid=pid, excluded=sorted(excluded),
                values=values, events=events[-80:][::-1], alarms=alarms, steps=steps, diagnostic=diag)


class StationView:
    """GET-only capability, unrelated to the pairing and dashboard credentials."""
    def __init__(self, project, current, *, demo=False):
        self.project, self.current, self.demo = project, current, demo
        self.key = secrets.token_urlsafe(32)
        self.authority = None
        self.window_pid = None
        self.viewed = False
        self.last_seen = time.monotonic()

    async def monitor(self, app):
        watcher = asyncio.create_task(self.windows())
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    def mount(self, app):
        from aiohttp import web
        if not self.demo:
            app.cleanup_ctx.append(self.monitor)
        for filename in ("station.html", "station.css", "station.js"):
            async def asset(req, name=filename):
                return web.FileResponse(WEB / name)
            path = "/station" if filename.endswith("html") else "/" + filename
            app.router.add_get(path, asset)
        app.router.add_get("/station/{kind:index|state|photo}", self.read)

    async def windows(self):
        from .project import discover
        while True:
            if not self.viewed or time.monotonic() - self.last_seen > 8:
                self.window_pid = None
                await asyncio.sleep(1)
                continue
            try:
                self.window_pid = await asyncio.wait_for(
                    asyncio.to_thread(lambda: discover().get(self.project.file)), 2
                )
            except Exception:
                self.window_pid = None
            await asyncio.sleep(5)

    async def read(self, req):
        from aiohttp import web
        remote = req.remote
        key = req.headers.get("X-Station", "")
        if (remote != "127.0.0.1" or req.host != self.authority
                or not key.isascii() or not hmac.compare_digest(key, self.key)):
            raise web.HTTPForbidden()
        self.last_seen = time.monotonic()
        self.viewed = True
        kind = req.match_info["kind"]
        if kind == "index":
            return web.json_response(project_index(self.project))
        sig, call = self.current()
        shared = bool(call and call.camera_on and call.station_share and not call.ended)
        fresh = (shared and call.photo and call.photo_at >= call.station_since
                 and 0 <= time.monotonic() - call.photo_at < 3)
        if kind == "photo":
            if not fresh:
                raise web.HTTPNotFound()
            return web.Response(body=call.photo, content_type="image/jpeg")
        data = snapshot(self.project, sig, connected=bool(call), demo=self.demo, pid=self.window_pid)
        data["camera"] = "live" if fresh else "waiting" if shared else "off"
        if shared and call.station_vision:
            at, result = call.station_vision
            if 0 <= data["now"] - at < 30000:
                data["vision"] = dict(at=at, label=line(result.get("category")),
                                      words=[line(x, 40) for x in result.get("words", [])[:8]])
        return web.json_response(data)
