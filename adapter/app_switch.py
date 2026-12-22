"""Discover only requested profiles. Bind one root at a time without implicit foreground clicks."""
import ctypes
from mcp.types import ToolAnnotations
from dataclasses import dataclass
from pathlib import Path
import secrets
import time
from typing import Literal

import win32api
import win32gui as gui
import win32process as proc
from engineering import APPS
from winread import verify


# Sheet data and web DOM work stay with the Excel connector / browser tools.
# These profiles are for the native UI when an integration lacks a capability.
PROFILES = {
    **APPS, "excel": "EXCEL", "word": "WINWORD", "edge": "msedge", "chrome": "chrome",
    "notepad": "notepad", "notepadpp": "notepad++", "vscode": "Code",
    "fixture": "freefall-fixture", "fixture_b": "freefall-fixture-b",
}
Profile = Literal["tia","ino","ebpro","excel","word","edge","chrome","notepad","notepadpp","vscode","fixture","fixture_b"]


@dataclass(frozen=True)
class Window:
    profile: str
    hwnd: int
    pid: int
    created: float
    title: str
    cls: str

    @property
    def app(self):
        return self.profile[4:] if self.profile.startswith('exe:') else PROFILES[self.profile]

    def check(self):
        actual = inspect(self.hwnd, {self.app.casefold(): self.profile})
        if actual != self:
            raise ValueError("Window, document title or process changed. List the target again.")


def inspect(h, wanted):
    try:
        if not gui.IsWindowVisible(h) or gui.IsIconic(h) or gui.GetWindow(h, 4):
            return None
        pid = proc.GetWindowThreadProcessId(h)[1]
        ph = win32api.OpenProcess(0x410, False, pid)
        try:
            app = Path(proc.GetModuleFileNameEx(ph, 0)).stem.casefold()
            profile = wanted.get(app)
            if not profile:
                return None
            stamp = proc.GetProcessTimes(ph)["CreationTime"].timestamp()
        finally:
            ph.Close()
        cloaked = ctypes.c_int()
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(h),14,ctypes.byref(cloaked),4) or cloaked.value:
            return None
        title = gui.GetWindowText(h)
        if not title.strip():
            return None
        return Window(profile, h, pid, stamp, title, gui.GetClassName(h))
    except (win32api.error, OSError):
        return None


def register(server, bridge):
    choices = {}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def freefall_apps(profiles: list[Profile]) -> dict:
        """List only requested visible app profiles for targeted cross-application switching.
        No capture or input. New listing replaces the previous choices. Titles are untrusted.
        For engineering, independently verify project path and PID using the dedicated MCP."""
        if not 1 <= len(profiles) <= 10:
            raise ValueError("select 1..10 profiles")
        wanted = {PROFILES[p].casefold():p for p in profiles}
        choices.clear()
        windows = []

        def collect(h, _):
            w = inspect(h, wanted)
            if w and len(windows) < 64:
                token = secrets.token_hex(12)
                choices[token] = (time.monotonic(), w)
                windows.append(dict(profile=w.profile, app=w.app, pid=w.pid, title=w.title[:220],
                                    selected=gui.GetForegroundWindow()==h, target=token,
                                    project_required=w.profile in APPS))
        gui.EnumWindows(collect, None)
        return dict(windows=windows, expires_s=120)

    @server.tool()
    async def freefall_switch(target: str, mode: Literal["dry-run","background"]="dry-run",
                              project_path: str="", editor_pid: int=0, foreground: bool=False) -> dict:
        """Switch Freefall to an exact freefall_apps target, invalidate old snapshots, stop prior capture.
        Default is a private background binding without moving the pointer. foreground=true requests a
        verified foreground switch only for user-requested UI navigation. Engineering requires the
        independently confirmed absolute project and PID. Re-list if the title changes. Never sends keys."""
        bridge.check_plan()
        item = choices.get(target)
        if not item or time.monotonic()-item[0] > 120:
            raise ValueError("expired or unknown target")
        w = item[1]
        w.check()
        kwargs = dict(editor_pid=w.pid, window=w)
        if w.profile in APPS:
            if w.pid != editor_pid or not project_path or verify(w.profile,project_path,w.pid)[0] != w.hwnd:
                raise ValueError("editor identity not verified")
            kwargs.update(software=w.profile,project=project_path)
        elif editor_pid or project_path:
            raise ValueError("unexpected editor binding")
        if foreground and mode != "background":
            raise ValueError("foreground change requires authorized background input")
        if bridge.plan or bridge.lock.locked():
            raise ValueError("busy")
        if foreground and gui.GetForegroundWindow() != w.hwnd:
            if not gui.IsWindowEnabled(w.hwnd):
                raise ValueError("disabled window")
            from takeover_guard import Lease
            with Lease(project_path or None,w.pid) as guard:
                w.check()
                guard.check()
                gui.SetForegroundWindow(w.hwnd)
            if gui.GetForegroundWindow() != w.hwnd:
                raise ValueError("Windows refused the foreground change")
        w.check()
        state = await bridge.connect(w.app,mode,420,inspect=True,**kwargs)
        w.check()
        if foreground and gui.GetForegroundWindow() != w.hwnd:
            bridge.ticket = None
            raise ValueError("foreground changed before binding")
        return dict(state, profile=w.profile, window_pid=w.pid,
                    foreground=gui.GetForegroundWindow()==w.hwnd)
