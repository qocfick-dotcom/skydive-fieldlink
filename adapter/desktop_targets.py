"""Scoped, expiring root-window references. All titles and content are untrusted."""
from dataclasses import dataclass
import ctypes, re, secrets, time
from pathlib import Path
from typing import Optional
import win32gui as gui
import win32process as proc
from app_switch import inspect, PROFILES, Window
from engineering import APPS, _launch_path
from winread import verify, _ThreadWindows

PROFILES_BY_APP={v.casefold():k for k,v in PROFILES.items()}

def keyboard_stamp(d):
    """A raw-key ticket needs a concrete focus HWND in the bound root."""
    root=d.window.hwnd if d.window else d.binding[2][0] if d.binding else None
    if not root:
        return None
    tid,pid=proc.GetWindowThreadProcessId(root)
    info=_ThreadWindows()
    info.size=ctypes.sizeof(info)
    if not ctypes.windll.user32.GetGUIThreadInfo(tid,ctypes.byref(info)) or not info.focus:
        return None
    h=info.focus
    if (proc.GetWindowThreadProcessId(h)[1]!=pid or gui.GetAncestor(h,3)!=root
            or not gui.IsWindowEnabled(h) or not gui.IsWindowVisible(h)):
        return None
    return (root,pid,h,gui.GetClassName(h),gui.GetDlgCtrlID(h),info.active,info.menu)

@dataclass(frozen=True)
class Target:
    window: Window
    expires: float
    binding: Optional[tuple]=None

    def check(self):
        self.window.check()
        if self.window.profile in APPS:
            if not self.binding:
                raise ValueError('Verify and supply the project path and PID in find')
            key,path,identity=self.binding
            if verify(key,path,self.window.pid)!=identity:
                raise ValueError('Changed engineering project')
            if key=='ebpro' and not _launch_path(self.window.pid,path):
                raise ValueError('Unconfirmed engineering document')
        return self

class Targets:
    def __init__(self):
        self.items={}

    def find(self,apps,pid=0,title='',project_path=''):
        """Discovery never captures the desktop or selects the first match."""
        if not apps or pid<0:
            raise ValueError('Specify scoped executable names or profiles')
        wanted={}
        for name in apps:
            if not re.fullmatch(r'[\w][\w. ()+-]{0,124}',name) or name.endswith((' ','.')):
                raise ValueError('Executable basename only')
            app=PROFILES.get(name,name).casefold().removesuffix('.exe')
            wanted[app]=PROFILES_BY_APP.get(app,'exe:'+app)
        now=time.monotonic()
        self.items={k:t for k,t in self.items.items() if t.expires>now}
        if project_path and (not pid or not Path(project_path).is_absolute() or len(wanted)!=1):
            raise ValueError('Supply one engineering app, full path and its verified PID')
        choices=[]
        def collect(h,_):
            if pid and proc.GetWindowThreadProcessId(h)[1]!=pid:
                return
            w=inspect(h,wanted)
            if w and (not title or w.title==title):
                choices.append(w)
        gui.EnumWindows(collect,None)
        out=[]
        for w in choices:
            binding=None
            if project_path:
                if w.profile not in APPS:
                    raise ValueError('Unexpected project binding')
                identity=verify(w.profile,project_path,pid)
                if identity[0]!=w.hwnd:
                    continue
                binding=(w.profile,Path(project_path),identity)
            needs=w.profile in APPS and not binding
            key=None
            if not needs:
                key=secrets.token_hex(16)
                self.items[key]=Target(w,now+120,binding)
            out.append(dict(target=key,app=w.app,title=w.title[:220],pid=w.pid,
                window_class=w.cls,foreground=gui.GetForegroundWindow()==w.hwnd,
                project_required=needs))
        return dict(windows=out,expires_s=120)

    def get(self,key):
        ref=self.items.get(key)
        if ref is None or time.monotonic()>=ref.expires:
            raise ValueError('Expired or unknown target. Use find.')
        return ref.check()
