"""A call observes one source. Never acknowledge alarms or write the controller."""

import asyncio
from collections import deque
import json
from io_watch import Watch, read_http, now_ms
from websockets.asyncio.client import connect


class Signals:
    def __init__(self, p, emit, source="hmi"):
        self.p = p
        self.emit = emit
        self.source = source
        self.values = {}
        self.frame = {}
        self.recent = deque(maxlen=160)
        self.at = 0
        self.state = "等待数据"
        self.last_diag = None
        self.watch = []
        keys = list(p.labels)
        for off in range(0, len(keys), 256):
            labels = {k: p.labels[k] for k in keys[off : off + 256]}
            self.watch.append(Watch(labels, source, p.station, 3600, {}))
        self.ready = False
        self.excluded = set()
        self.wid = None

    def status(self, code):
        if self.state != code:
            self.state = code
            self.emit({"type": "source", "state": code, "ready": self.ready})

    def gap(self, reason):
        if self.ready:
            self.recent.clear()
            self.values = {}
            self.at = 0
            self.frame = {}
            for w in self.watch:
                w.gap(reason)
        self.ready = False
        self.status(reason)

    def fresh(self):
        if self.ready and abs(now_ms() - self.at) > 2500:
            self.gap("采样中断")
        return self.ready

    def image(self, frame, sim, *, complete_sparse=False):
        if frame.get("source") != ("sim" if sim else "s7") or (
            not sim and frame.get("link", {}).get("host") != self.p.host
        ):
            self.gap("数据源不匹配")
            return
        t = int(frame.get("at") or 0)
        if (
            frame.get("quality") != "good"
            or abs(now_ms() - t) > 2500
            or not isinstance(frame.get("io"), dict)
        ):
            self.gap("HMI 模拟源无数据" if sim else "PLC 离线或读数无效")
            return
        if self.ready and self.frame.get("source") != frame.get("source"):
            self.gap("数据源已切换")
        if self.at == t:
            return
        if self.at and not 0 < t - self.at <= 1500:
            self.gap("数据不连续")
        ev = []
        for w in self.watch:
            cursor = w.seq
            for k in w.keys:
                # The verified /plc protocol is a complete sparse image (only 1 bits).
                # No other path may infer 0 from an absent address.
                if k in self.p.conflicts or (k not in frame["io"] and not complete_sparse):
                    if k in w.last:
                        w.gap("missing_value", k)
                    continue
                w.sample(k, t, frame["io"].get(k, 0))
            for e in reversed(w.events):
                if e["seq"] <= cursor:
                    break
                if e["kind"] == "edge":
                    ev.append(e)
        self.frame = frame
        self.at = t
        self.values = {k: x for w in self.watch for k, (_, x) in w.last.items()}
        self.ready = True
        self.status("HMI 模拟" if sim else "PLC 实时")
        self.emit_edges(ev)

    def emit_edges(self, events):
        if events:
            self.recent.extend(events)
            self.emit(
                {"type": "edges", "events": events[:40], "count": len(events), "received": now_ms()}
            )

    def publish(self, batch):
        # The existing SuperPLC owner forwards a bounded poll result, never its credentials.
        if self.source != "superplc":
            raise ValueError("未选择 SuperPLC 数据源")
        if (
            not isinstance(batch, dict)
            or not batch.get("watch_id")
            or not isinstance(batch.get("events"), list)
        ):
            raise ValueError("SuperPLC 事件格式无效")
        if self.wid is not None and self.wid != batch["watch_id"]:
            self.gap("监视源切换")
            self.last_diag = None
        self.wid = batch["watch_id"]
        ev = []
        for w in self.watch:
            cursor = w.seq
            w.record(batch)
            data = w.read(cursor, 500)
            if data["dropped"] or any(e["kind"] == "gap" for e in data["events"]):
                self.gap("SuperPLC 采样缺口")
                for watcher in self.watch:
                    watcher.gap("gap")
                return
            ev.extend(
                e for e in data["events"] if e["kind"] == "edge" and abs(now_ms() - e["at_ms"]) <= 2500
            )
        self.at = now_ms()
        self.values = {
            k: x for w in self.watch for k, (ts, x) in w.last.items() if abs(self.at - ts) <= 2500
        }
        self.ready = True
        self.status("SuperPLC 变化订阅")
        self.emit_edges(ev)

    async def follow(self):
        if self.source == "superplc":
            while True:
                await asyncio.sleep(0.4)
                self.fresh()
                self.values = {
                    k: x
                    for w in self.watch
                    for k, (ts, x) in w.last.items()
                    if abs(now_ms() - ts) <= 2500
                }
        p = self.p
        if not p.port or not p.app:
            self.gap("仅工程资料")
            return
        while True:
            try:
                h = await asyncio.to_thread(read_http, p.port, "/api/health")
                sim = h.get("mode") in ("simulation", "sim") and h.get("liveDriver") is False
                if h.get("app") != p.app or (h.get("scope") and h.get("scope") != p.station):
                    self.gap("HMI 工位不匹配")
                    return
                if not sim and (not p.host or (h.get("plc") or {}).get("host") != p.host):
                    self.gap("PLC 地址不匹配")
                    return
                if not sim and not h.get("liveDriver"):
                    self.gap("HMI 断线准备")
                    await asyncio.sleep(4)
                    continue
                cfg = await asyncio.to_thread(read_http, p.port, "/api/hmi-config")
                valid, duplicate = {}, set()
                for row in cfg["io"]:
                    k = row["address"]
                    if k in valid:
                        duplicate.add(k)
                    valid[k] = row.get("symbol")
                allowed = {
                    k
                    for k in p.rows
                    if k in valid and k not in duplicate and valid[k] == p.rows[k].get("symbol")
                    and k not in p.conflicts
                }
                self.excluded = set(p.rows) - allowed
                if self.excluded:
                    self.emit(
                        dict(
                            type="warn",
                            message=f"HMI 与工程有 {len(self.excluded)} 个点不符，已排除其实时值",
                        )
                    )
                if not allowed:
                    self.gap("HMI 点表与工程不一致")
                    return
                keys = sorted(allowed)
                self.watch = [
                    Watch({k: p.labels[k] for k in keys[i : i + 256]}, "hmi", p.station, 3600, {})
                    for i in range(0, len(keys), 256)
                ]
                url = f"127.0.0.1:{p.port}"
                async with connect(
                    "ws://" + url + "/plc",
                    origin="http://" + url,
                    proxy=None,
                    open_timeout=3,
                    close_timeout=0.4,
                ) as ws:
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 3))
                        if msg.get("type") == "image":
                            self.image(msg["image"], sim, complete_sparse=True)
            except Exception:
                self.gap("HMI 未连接")
                await asyncio.sleep(2)
