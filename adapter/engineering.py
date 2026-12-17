"""Project-scoped navigation and inspection over private Freefall frames.

This module only changes the editor view. The engineering MCP owns project
modification, network connections, runtime sampling and transfer confirmation.
"""
import asyncio
import ctypes
import re
import time
from pathlib import Path
import win32api
import win32gui as gui
import win32process as proc
from freefall.commands import element_name, element_role

APPS={'tia':'Siemens.Automation.Portal','ino':'InoProShop','ebpro':'EasyBuilder Pro'}
EXT={'tia':('.ap16','.ap17','.ap18','.ap19','.ap20','.ap21'),
     'ino':('.project',),'ebpro':('.cmtp','.emtp')}
VIEWS={'tia_project': ('tia','row','ContextNavigator.GoToProjectView.Title'),
       'eb_page': ('ebpro','row',None),
       'eb_tree': ('ebpro','tab','目录树'), 'eb_preview':('ebpro','tab','窗口预览')}
GATES={'tia':'SuperPLC status, OnlineProvider, project-side VCI. No runtime inference from UI.',
       'ino':'InoPLC status, one watcher and exact project. Disabled IDE controls are not commands.',
       'ebpro':'SuperEBPro path verification required. Local HMI registers are not PLC samples.'}

def _belongs(key,path,title):
    name=title.casefold()
    if key=='tia':
        base=str(path.with_suffix('')).casefold()
        return name==base or name.endswith('  -  '+base) or name.endswith(' - '+base)
    if key=='ino':
        return name.startswith(str(path).casefold()+' - inoproshop')
    return name.startswith('easybuilder pro ') and (': '+path.name.casefold()+' - [') in name

def _launch_path(pid,path):
    # The BCG title only contains the basename. Corroborate the path using
    # this PID's original launch argument. Do not emit the process command.
    from win32com.client import GetObject
    svc=GetObject(r"winmgmts:\\.\root\cimv2")
    cmd=next((r.CommandLine for r in svc.ExecQuery(
        "SELECT CommandLine FROM Win32_Process WHERE ProcessId="+str(int(pid)))),None)
    if not cmd:return False
    split=ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes=[ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_int)]
    split.restype=ctypes.POINTER(ctypes.c_wchar_p)
    n=ctypes.c_int()
    parts=split(cmd,ctypes.byref(n))
    if not parts:return False
    try:
        candidates=[Path(parts[i]) for i in range(1,n.value)
                    if Path(parts[i]).suffix.lower() in EXT['ebpro']]
        return candidates==[path]
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(parts,ctypes.c_void_p))

def _identity(key,path,expected_pid,allow_iconic=False,allow_modal=False):
    # Match one editor by PID, executable, canonical project title and creation time.
    candidates=set()
    top=[]
    def enum(h,_):
        if not gui.IsWindowVisible(h) or (gui.IsIconic(h) and not allow_iconic):return
        pid=proc.GetWindowThreadProcessId(h)[1]
        if pid!=expected_pid:return
        try:
            ph=win32api.OpenProcess(0x410,False,pid)
            try:
                exe=Path(proc.GetModuleFileNameEx(ph,0))
                if exe.stem.casefold()!=APPS[key].casefold():return
                stamp=proc.GetProcessTimes(ph)['CreationTime'].timestamp()
            finally:ph.Close()
        except win32api.error:
            return
        candidates.add(pid)
        if pid==expected_pid and _belongs(key,path,gui.GetWindowText(h)):
            top.append((h,pid,stamp,str(exe)))
    gui.EnumWindows(enum,None)
    if candidates!={expected_pid} or len(top)!=1:
        raise ValueError('Need the visible editor with matching PID and project title. Inspect project MCP first.')
    h=top[0][0]
    if (not allow_modal and not gui.IsWindowEnabled(h)) or ctypes.windll.user32.IsHungAppWindow(ctypes.c_void_p(h)):
        raise ValueError('Editor busy, disabled or modal. Inspect state without sending more commands.')
    return top[0]

def _pane(h):
    visible=set()
    def collect(child,_):
        if gui.IsWindowVisible(child) and gui.GetClassName(child).startswith('BCGPControlBar:'):
            s=gui.GetWindowText(child)
            if s in ('目录树','地址','窗口预览'):visible.add(s)
    gui.EnumChildWindows(h,collect,None)
    return next(iter(visible)) if len(visible)==1 else None

def _view(key,h,lines):
    if key=='ebpro':return _pane(h)
    if key=='tia':
        if any('ContextNavigator.GoToProjectView.Title' in l for l in lines):return 'portal'
        if any('IndentLevel=' in l for l in lines):return 'project'
    return None

async def await_tia_tree(h,pid,identity,path,timeout=12):
    """A TIA view switch can finish after UIA Invoke has timed out."""
    from winread import panel
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if not gui.IsWindow(h) or proc.GetWindowThreadProcessId(h)[1]!=pid:return False
        if not _belongs('tia',path,gui.GetWindowText(h)):return False
        try:
            if gui.GetWindowText(h).startswith('Siemens ') and _identity('tia',path,pid)==identity:
                panel(h,pid,'tia','navigator')
                return True
        except (ValueError,gui.error):pass
        await asyncio.sleep(.12)
    return False

async def inspect_or_navigate(bridge,key,project_path,pid,operation,query,scope='window'):
    path=Path(project_path)
    if (key not in APPS or pid<=0 or not path.is_absolute() or not path.is_file()
            or path.suffix.lower() not in EXT[key] or len(query)>100):
        raise ValueError('Verify software, PID and absolute project file first.')
    requested=operation!='inspect'
    if requested and (operation not in VIEWS or VIEWS[operation][0]!=key):
        raise ValueError('Only view navigation is available.')
    app=APPS[key]
    identity=_identity(key,path,pid)
    launched=key=='ebpro' and _launch_path(pid,path)
    if key=='ebpro' and requested and not launched:
        raise ValueError('EBPro launch path not corroborated. Only file-name inspection is available.')
    h=identity[0]
    target_panel=None
    if scope!='window':
        if requested:raise ValueError('Scoped searches are read-only.')
        from winread import panel
        target_panel=panel(h,pid,key,scope)
    def check():
        if target_panel and panel(h,pid,key,scope)!=target_panel:raise ValueError('Navigator changed.')
        if _identity(key,path,pid)!=identity:
            raise ValueError('Editor identity changed. Do not repeat input.')
    result={'app':app,'pid':pid,'title':gui.GetWindowText(h),
            'identity_check':('pid + launch path + file name' if launched else 'pid + file name only')
                             if key=='ebpro' else 'pid + path in window title',
            'guidance':GATES[key],'input_attempted':False,'verified':False}
    # Always bind a new private client. Never reuse a session for a prior project.
    await bridge.connect(app,'background' if requested else 'dry-run',120,editor_tabs=key=='ebpro',editor_pid=pid,editor_panel=target_panel,project=project_path,software=key)
    owner=bridge.active()
    async def read():
        async with bridge.lock:
            if bridge.active() is not owner:raise ValueError('Session changed')
            data=await bridge.snapshot(300)
            check()
            return data
    try:
        data=await read()
        lines=data['controls']
        result.update(scope=scope,view=_view(key,h,lines),truncated=data['truncated'],
                      control_scope='visible tab strips only' if key=='ebpro' else 'private editor',
                      frame=data['seq'],observed_at=time.time())
        if not requested:
            matches=[l for l in lines if query.casefold() in l.casefold()]
            result.update(matches=len(matches),controls=matches[:100],more=len(matches)>100,inspection_ok=True)
            return result
        _,role,label=VIEWS[operation]
        page=operation=='eb_page'
        if page:
            match=re.fullmatch(r'([1-4]\d) : ([^\r\n\[\]]{1,80})',query)
            if not match or (result['view']!='目录树' and not any(' tab "'+match[1]+' - '+match[2]+'"' in v for v in lines)):
                raise ValueError('Select a visible business window by its exact tree label, e.g. 16 : 故障诊断')
            label=query
            page_title=match[1]+' - '+match[2]
        def at_goal(view,lines):
            if page:
                return (gui.GetWindowText(h).rstrip(' ]').endswith('['+page_title)
                        and any(' tab "'+page_title+'"' in item for item in lines))
            return view==goal
        goal='project' if key=='tia' else label
        if at_goal(result['view'],lines):
            result.update(outcome='already_visible',verified=True)
            return result
        async with bridge.lock:
            if bridge.active() is not owner or not bridge.ticket or bridge.ticket[0]!=data['snapshot']:
                raise ValueError('Snapshot changed')
            frame,table=await owner.current(bridge.after)
            if table.table!=bridge.ticket[1] or table.truncated:
                raise ValueError('Unstable or incomplete controls')
            if page and any(element_role(e)=='tab' and element_name(e)==page_title for e in table.elements.values()):
                role,label='tab',page_title
            hits=[(i,e) for i,e in table.elements.items() if element_role(e)==role and element_name(e)==label]
            if len(hits)!=1 or hits[0][1].get('disabled') or hits[0][1].get('enabled') is False or any(
                    line.startswith('#'+str(hits[0][0])+' ') and '(disabled)' in line for line in lines):
                raise ValueError('No unique enabled navigation control')
            index,el=hits[0]
            if key=='tia':
                line=f'press #{index}'
            else:
                # BCG tab selection has no working UIA Invoke pattern.
                # Click only a currently named tab inside the private frame.
                if el['w']<4 or el['h']<4:raise ValueError('Invalid tab')
                x=int(el['x']+el['w']/2)
                y=int(el['y']+el['h']/2)
                if not (0<=x<frame.width and 0<=y<frame.height):raise ValueError('Tab out of bounds')
                line=('double' if page and role=='row' else 'click')+f' {x} {y}'
            check()
        if key=='ebpro' and gui.GetForegroundWindow()!=h:
            # A standard physical-size maximized or unscaled window may be in
            # the background yet still expose the control. Otherwise fail closed.
            rect=(ctypes.c_long*4)()
            dwm=ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(h),9,ctypes.byref(rect),ctypes.sizeof(rect))
            left,top,right,bottom=rect
            if dwm!=0 or (right-left,bottom-top)!=(frame.width,frame.height) or proc.GetWindowThreadProcessId(gui.WindowFromPoint((left+x,top+y)))[1]!=pid:
                raise ValueError('Control is covered or unverified. No input sent. Check editor visibility.')
        sent_at=time.monotonic()
        result['input_attempted']=True
        ack=await bridge.execute(app,data['snapshot'],line)
        result['ack_ms']=round(1000*(time.monotonic()-sent_at),1)
        result['outcome']=ack.get('outcome','unknown')
        result['ack']=ack.get('acknowledgement')
        if result['outcome']=='denied':return result
        if key=='tia':
            if await await_tia_tree(h,pid,identity,path):
                result.update(verified=True,view='project',title=gui.GetWindowText(h),observed_at=time.time(),
                            verification='visible project navigator, matching PID, start time and title',
                            post_ms=round(1000*(time.monotonic()-sent_at),1))
            else:
                result['next_step']='Check actual editor view, do not replay.'
            return result
        # A fresh native caption and matching UIA page tab can verify the visible
        # document before the next private image. Never reuse an earlier control list.
        if page:
            from winread import scoped_worker, panel as active_panel
            for _ in range(6):
                await asyncio.sleep(.035)
                if not gui.GetWindowText(h).rstrip(' ]').endswith('['+page_title):continue
                check()
                try:
                    strip=active_panel(h,pid,key,'tabs')
                    live=await scoped_worker(strip,pid,page_title)
                    exact=[r for r in live['controls'] if r['name']==page_title and r['type']==50019]
                    same=strip==active_panel(h,pid,key,'tabs')
                except (ValueError, OSError, asyncio.TimeoutError):
                    break
                check()
                title=gui.GetWindowText(h)
                if same and not live['truncated'] and len(exact)==1 and title.rstrip(' ]').endswith('['+page_title):
                    result.update(verified=True,title=title,observed_at=time.time(),verification='new caption + live Windows-MCP tab',
                                  post_ms=round(1000*(time.monotonic()-sent_at),1))
                    return result
                break
        # UIA can time out even after a view switch. Only read subsequent frames.
        end=time.monotonic()+10
        while time.monotonic()<end:
            await asyncio.sleep(.035)
            data=await read()
            if data['seq']<=result['frame']:continue
            if 'post_ms' not in result:result['post_ms']=round(1000*(time.monotonic()-sent_at),1)
            view=_view(key,h,data['controls'])
            result.update(view=view,title=gui.GetWindowText(h),frame=data['seq'],observed_at=time.time())
            if at_goal(view,data['controls']):
                result['verified']=True
                break
            if result['outcome']!='acknowledged':break
            await asyncio.sleep(.15)
        return result
    except Exception as exc:
        if not result['input_attempted']:raise
        result['check_error']=str(exc)[:230]
        result['next_step']='Read state. Do not resend.'
        return result
    finally:
        async with bridge.lock:
            if bridge.desktop is owner:await bridge.close()
