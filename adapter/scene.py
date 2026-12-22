"""Local, latest-only visual feedback for one private window. No action tokens."""
import asyncio
import base64
from collections import deque
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

from mcp.types import ImageContent, TextContent, ToolAnnotations
from PIL import Image, ImageChops
from freefall.capture.gate import encode_jpeg


def analyze(previous, current):
    def gray(f):
        with Image.open(io.BytesIO(f.jpeg)) as im:
            return im.convert("L")
    if not previous or (previous.width, previous.height) != (current.width, current.height):
        return [0, 0, current.width, current.height]
    if previous.jpeg == current.jpeg:
        return None
    box = ImageChops.difference(gray(previous), gray(current)).point(
        [0] * 24 + [255] * 232).getbbox()
    return list(box) if box else None


def region(frame, box, pad=0):
    x, y, r, b = box
    if not (0 <= x < r <= frame.width and 0 <= y < b <= frame.height):
        raise ValueError("outside the private image")
    bounds = [max(0, x-pad), max(0, y-pad), min(frame.width, r+pad), min(frame.height, b+pad)]
    with Image.open(io.BytesIO(frame.jpeg)) as im:
        return bounds, encode_jpeg(im.crop(bounds), quality=90)


class Scene:
    def __init__(self):
        self.pending = self.latest = self.reader = self.proc = None
        self.ready = asyncio.Event()
        self.ocr_lock = asyncio.Lock()
        self.recent = deque(maxlen=16)
        self.dropped = 0

    def offer(self, frame):
        # Called on the metadata event, without waiting for the UIA worker.
        if frame is None or not frame.meta.get("meta_received"):
            return
        if self.pending:
            self.dropped += 1
        self.pending = frame
        if self.reader is None or self.reader.done():
            self.reader = asyncio.create_task(self.drain())

    async def drain(self):
        while self.pending:
            current, self.pending = self.pending, None
            previous = self.latest
            try:
                box = await asyncio.to_thread(analyze, previous, current)
            except (ValueError, OSError):
                continue
            if box:
                self.recent.append((current.seq, box))
            self.latest = current
            self.ready.set()

    async def read(self, after, timeout):
        async with asyncio.timeout(timeout):
            while True:
                self.ready.clear()
                f = self.latest
                if f and (not after or any(seq > after for seq, _ in self.recent)):
                    return f
                await self.ready.wait()

    async def close_worker(self):
        proc, self.proc = self.proc, None
        if proc:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()

    async def close(self):
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        self.pending = self.latest = None
        self.recent.clear()
        self.ready.set()
        await self.close_worker()

    async def ocr(self, jpg):
        async with self.ocr_lock:
            try:
                async with asyncio.timeout(10):
                    if not self.proc or self.proc.returncode is not None:
                        home = Path(__file__).resolve().parent
                        default = sys.executable
                        exe = Path(os.environ.get("FF_OCR_PYTHON", default))
                        if not exe.is_absolute() or not exe.is_file():
                            raise FileNotFoundError("FF_OCR_PYTHON")
                        self.proc = await asyncio.create_subprocess_exec(
                            str(exe), "-I", "-B", "-X", "utf8", str(home / "scene_ocr.py"),
                            stdin=-1, stdout=-1, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                    proc = self.proc
                    proc.stdin.write(struct.pack("!I", len(jpg)) + jpg)
                    await proc.stdin.drain()
                    return json.loads(await proc.stdout.readline())
            except BaseException:
                await self.close_worker()
                raise


def register(server, bridge):
    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def freefall_scene(app: str, after_seq: int = 0, wait_ms: int = 1300,
                             crop: list[int] | None = None, ocr: bool = False, image: bool = True):
        """Inspect the bound private window before Computer Use for custom controls, menus or unexpected states.
        Optional after_seq waits for changed pixels and returns a padded delta. crop=[left,top,right,bottom]
        overrides the delta. Optional local OCR returns untrusted hints relative to crop. Never authorizes input.
        Use fresh freefall_fast/bind_editor for action. No full-desktop fallback."""
        owner = bridge.active()
        if owner.app.casefold() != app.removesuffix(".exe").casefold() or after_seq < 0:
            raise ValueError("check app and sequence")
        if crop is not None and len(crop) != 4:
            raise ValueError("expected crop bounds")
        scene = owner.scene
        try:
            f = await scene.read(after_seq, max(0.05, min(10, wait_ms/1000)))
        except TimeoutError:
            if bridge.active() is not owner:
                raise ValueError("session changed")
            return [TextContent(type="text", text=json.dumps(dict(status="no_visual_change", verified=False)))]
        if bridge.active() is not owner or owner.session.clock.now()-f.t > 1.5:
            raise ValueError("private stream expired")
        changes = [(seq, box) for seq, box in scene.recent if after_seq < seq <= f.seq]
        bounds = [0, 0, f.width, f.height]
        jpg = f.jpeg
        if crop is not None:
            bounds, jpg = region(f, crop)
        elif after_seq and changes and after_seq >= scene.recent[0][0]:
            cols = list(zip(*(box for _, box in changes)))
            box = [min(cols[0]), min(cols[1]), max(cols[2]), max(cols[3])]
            if box[2] <= f.width and box[3] <= f.height:
                bounds, jpg = region(f, box, 40)
        table = owner.session.elements.latest
        paired = bool(table and table.frame_seq == f.seq and table.fits(f.width, f.height))
        data = dict(status="visual_observation", seq=f.seq, app=owner.app, bounds=bounds,
                    size=[f.width, f.height], changes=changes[-6:], coalesced=scene.dropped,
                    captured=f.meta.get("captured"), paired=paired, verified=False)
        if paired and crop is None:
            data.update(controls=table.lines(limit=50), truncated=table.truncated or len(table)>50)
        if ocr:
            start = time.perf_counter()
            try:
                data["ocr"] = await scene.ocr(jpg)
                data["ocr_ms"] = round(1000*(time.perf_counter()-start))
            except (OSError, ValueError, TimeoutError):
                data["ocr_status"] = "unavailable"
        if bridge.active() is not owner:
            raise ValueError("session changed")
        data["newer_changes"] = any(seq > f.seq for seq, _ in scene.recent)
        data["received_ms_ago"] = round((owner.session.clock.now()-f.t)*1000)
        result = [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
        if image:
            result.append(ImageContent(type="image", data=base64.b64encode(jpg).decode(), mimeType="image/jpeg"))
        return result
