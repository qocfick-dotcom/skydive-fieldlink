"""One Windows desktop plan at a time. A paired phone can only request cancellation."""
import hashlib
from pathlib import Path
import re
import win32api
import win32event
import win32gui
import win32process
import pywintypes


def channel(project):
    identity = str(Path(project).resolve()).casefold() if project else "unbound"
    return "Local\\Freefall-R5-stop-" + hashlib.sha256(identity.encode()).hexdigest()


def stop_request(text):
    return bool(re.fullmatch(r"(?:请)?(?:停止电脑操作|停止电脑接管|取消电脑接管|停止接管|取消接管|电脑停止操作)[。！!，,]?",
                             re.sub(r"\s+", "", text)))


def cancel_project(project):
    if not project:
        return False
    try:
        event = win32event.OpenEvent(2, False, channel(project))  # EVENT_MODIFY_STATE
    except pywintypes.error:
        return False
    try:
        win32event.SetEvent(event)
        return True
    finally:
        event.Close()


class Lease:
    """No action authority is granted by the event. It only ever revokes input."""
    def __init__(self, project, pid=None):
        self.pid = pid
        self.project = project
        self.lock = self.event = None

    def __enter__(self):
        self.lock = win32event.CreateEvent(None, True, False, "Local\\Freefall-R5-navigation")
        if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            self.lock.Close()
            raise ValueError("another desktop plan is running")
        try:
            self.event = win32event.CreateEvent(None, True, False, channel(self.project))
            if win32api.GetLastError() == 183:
                raise ValueError("previous stop channel still active")
            self.input_at = win32api.GetLastInputInfo()
            return self
        except BaseException:
            self.__exit__()
            raise

    def check(self):
        if win32event.WaitForSingleObject(self.event, 0) != win32event.WAIT_TIMEOUT:
            raise ValueError("stop requested")
        tick = win32api.GetLastInputInfo()
        if tick != self.input_at:
            # Other apps may be used while an explicitly PID-bound app is
            # navigating in the background. For unbound windows stop globally.
            if self.pid:
                fg = win32gui.GetForegroundWindow()
                hover = win32gui.WindowFromPoint(win32api.GetCursorPos())
                if fg and hover and all(win32process.GetWindowThreadProcessId(h)[1] != self.pid for h in (fg,hover)):
                    self.input_at = tick
                    return
            raise ValueError("user input")

    def __exit__(self, *_):
        if self.event is not None:
            self.event.Close()
        self.lock.Close()
