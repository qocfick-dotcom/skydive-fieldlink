"""Window-scoped read tools for Freefall. Single writer remains the Freefall navigator."""
from pathlib import Path
from typing import Literal
import asyncio,os,time,sys,json,subprocess
import win32gui as gui,win32process,win32api,ctypes
from engineering import _identity,_launch_path,EXT
base=Path(__file__).resolve().parents[1]
app=Path(os.environ.get('FF_WINAPP_EXE',base/'tools/winapp.exe'))
python=Path(os.environ.get('FF_UIA_PYTHON',base/'.venv-uia/Scripts/python.exe'))
guard=asyncio.Lock()
worker=None
flags=subprocess.CREATE_NO_WINDOW
env={**os.environ,'WINAPP_CLI_TELEMETRY_OPTOUT':'1','WINAPP_TELEMETRY_OPTOUT':'1','DOTNET_CLI_TELEMETRY_OPTOUT':'1','ANONYMIZED_TELEMETRY':'false'}

from ctypes import wintypes as wt
class _ThreadWindows(ctypes.Structure):
    _fields_=[('size',wt.DWORD),('flags',wt.DWORD)]+[
        (s,wt.HWND) for s in ('active','focus','capture','menu','move','caret')]+[('rect',wt.RECT)]

def menu_windows(pid):
    items=[]
    def add(h,_):
        if (gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1]==pid
                and gui.GetClassName(h).startswith("WindowsForms10.Window.808.app.")):
            owner=gui.GetWindow(h,4)
            if owner and win32process.GetWindowThreadProcessId(owner)[1]==pid:items.append(h)
    gui.EnumWindows(add,None)
    return items

async def menu_focus(identity):
    main,pid=identity[:2]
    handles=menu_windows(pid)
    if not handles or gui.GetForegroundWindow()!=main:return dict(focused=False,reason='no_menu')
    if len(handles)>5:return dict(focused=False,reason='menu_depth')
    r=await scoped_worker(handles,pid,'',menu_focus=True)
    if gui.GetForegroundWindow()!=main or menu_windows(pid)!=handles:
        return dict(focused=False,reason='changed')
    return r

def window_focus(identity):
    """Window ownership is not proof that a particular menu row was selected."""
    main,pid=identity[:2]
    fg=gui.GetForegroundWindow()
    if not fg or win32process.GetWindowThreadProcessId(fg)[1]!=pid:
        return {'focus_scope':'elsewhere','menu_count':0}
    tid=win32process.GetWindowThreadProcessId(fg)[0]
    info=_ThreadWindows()
    info.size=ctypes.sizeof(info)
    if not ctypes.windll.user32.GetGUIThreadInfo(tid,ctypes.byref(info)):
        return {'focus_scope':'unknown','menu_count':0}
    menus=menu_windows(pid)
    scope='unknown'
    c=info.focus
    if fg!=main:scope='owned_window' if gui.GetWindow(fg,4)==main else 'other_window'
    elif c and (c==main or gui.IsChild(main,c)) and win32process.GetWindowThreadProcessId(c)[1]==pid:
        scope='editor'
        while c and c!=main:
            if gui.GetWindowText(c).endswith('.ProjectNavigatorViewFrame'):
                scope='navigator'
                break
            c=gui.GetParent(c)
    if gui.GetForegroundWindow()!=fg:return {'focus_scope':'changed','menu_count':0}
    return {'focus_scope':scope,'menu_count':len(menus),'menu_visible':bool(menus)}

def verify(key,project,pid,allow_iconic=False):
    p=Path(project)
    if not p.is_absolute() or not p.is_file() or key not in EXT or p.suffix.lower() not in EXT[key] or pid<=0:
        raise ValueError('Need the verified editor PID and absolute project file.')
    identity=_identity(key,p,pid,allow_iconic=allow_iconic)
    if key=='ebpro' and not _launch_path(pid,p):
        raise ValueError('Unverified EasyBuilder launch path.')
    return identity

def panel(h,pid,key,scope):
    if scope=='window':return h
    if scope=='tabs' and key!='ebpro':raise ValueError('Tab scope is for EBPro only.')
    result=[]
    def child(c,_):
        if not gui.IsWindowVisible(c) or win32process.GetWindowThreadProcessId(c)[1]!=pid:return
        klass=gui.GetClassName(c)
        if key=='tia' and gui.GetWindowText(c).endswith('.ProjectNavigatorViewFrame'):
            result.append(c)
        if key=='ebpro' and klass.startswith('BCGPTabWnd:'):
            parent=gui.GetParent(c)
            if (scope=='navigator' and gui.GetWindowText(parent)=='目录树') or (scope=='tabs' and parent==h):
                result.append(c)
        if key=='ino' and 'SysListView32' in klass:
            a=c
            while a and a!=h:
                if gui.GetWindowText(a) in ('设备','Devices'):
                    result.append(c)
                    break
                a=gui.GetParent(a)
    gui.EnumChildWindows(h,child,None)
    if len(result)!=1:raise ValueError('No unique visible navigator. Inspect view or request window scope.')
    return result[0]

async def cli(args):
    if not app.is_absolute() or not app.is_file():
        raise ValueError('Set FF_WINAPP_EXE to the full path of Microsoft WinApp CLI or focus the editor manually.')
    p=await asyncio.create_subprocess_exec(str(app),*args,'--json',stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,stdin=subprocess.DEVNULL,creationflags=flags,env=env)
    try:
        out,err=await asyncio.wait_for(p.communicate(),9)
    finally:
        if p.returncode is None:
            try:p.kill()
            except ProcessLookupError:pass
            await p.wait()
    if p.returncode:raise ValueError('WinApp CLI failed: '+(err or out).decode('utf8','replace')[:160])
    return json.loads(out.decode('utf-8-sig'))

worker_lock=asyncio.Lock()
async def scoped_worker(target,pid,q,queries=None,keyboard=False,tree_focus=False,menu_focus=False):
    async with worker_lock:
        return await _ask_worker(target,pid,q,queries,keyboard,tree_focus,menu_focus)

async def _ask_worker(target,pid,q,queries,keyboard,tree_focus,menu_focus):
    global worker
    warm=worker is not None and worker.returncode is None
    if not warm:
        if not python.is_absolute() or not python.is_file():
            raise ValueError('Install requirements-uia.txt in .venv-uia or set FF_UIA_PYTHON to its Python interpreter.')
        worker=await asyncio.create_subprocess_exec(str(python),'-I','-B','-X','utf8',str(Path(__file__).with_name('winworker.py')),
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=flags,env=env,limit=3<<20)
    try:
        message=dict(handles=target if menu_focus else ([target] if target is not None else []),menu_focus=menu_focus,pid=pid,query=q,keyboard=keyboard,tree_focus=tree_focus)
        if queries:message['queries']=queries
        worker.stdin.write((json.dumps(message)+'\n').encode())
        await worker.stdin.drain()
        line=await asyncio.wait_for(worker.stdout.readline(),8)
        r=json.loads(line)
        if r.get('failure'):raise ValueError(r['failure'])
        r['warm']=warm
        return r
    except BaseException:
        if worker.returncode is None:
            try:worker.kill()
            except ProcessLookupError:pass
            await worker.wait()
        worker=None
        raise

async def lookup(engine,key,project,pid,query,scope):
    q=query.strip()
    if not q or q.startswith('-') or len(q)>120 or any(ord(ch)<32 for ch in q):
        raise ValueError('Expected one literal control name.')
    async with guard:
        identity=verify(key,project,pid)
        h=identity[0]
        target=panel(h,pid,key,scope)
        begin=time.monotonic()
        if engine=='winapp':
            res=await cli(['ui','search',q,'-w',str(target),'--max','25'])
            hits=[]
            for i in res.get('matches',[]):
                if i.get('isPassword') or i.get('isOffscreen'):continue
                n=str(i.get('name') or '').strip()
                aid=str(i.get('automationId') or '')
                if q.casefold() in n.casefold() or q.casefold() in aid.casefold():
                    hits.append(dict(type=i.get('type'),name=n[:180],automationId=aid[:120],enabled=i.get('isEnabled')))
            r=dict(matches=len(hits),controls=hits,truncated=bool(res.get('hasMore')))
        else:
            r=await scoped_worker(target,pid,q)
        read_ms=round((time.monotonic()-begin)*1000,1)
        if _identity(key,Path(project),pid)!=identity or panel(h,pid,key,scope)!=target:
            raise ValueError('Editor or panel changed. Results discarded.')
        return dict(**r,pid=pid,scope=scope,engine=engine,read_ms=read_ms,input_attempted=False,inspection_ok=True,
                    status='matched' if r['matches'] else 'not_found',note='UI labels only. Disabled controls cannot be invoked. No PLC sampling.')

async def tree_focus(identity):
    h,pid=identity[:2]
    target=panel(h,pid,'tia','navigator')
    report=await scoped_worker(target,pid,'',tree_focus=True)
    if panel(h,pid,'tia','navigator')!=target or gui.GetForegroundWindow()!=h:
        raise ValueError('Tree or foreground changed')
    return report

async def stop_worker():
    global worker
    async with worker_lock:
        if worker is not None and worker.returncode is None:
            worker.stdin.close()
            try:await asyncio.wait_for(worker.wait(),.8)
            except TimeoutError:
                if worker.returncode is None:
                    try:worker.kill()
                    except ProcessLookupError:pass
                await worker.wait()
        worker=None

async def warm_worker():
    async with guard:return await scoped_worker(None,0,'ready')

def register(server):
    @server.tool()
    async def windows_mcp_batch(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,queries:list[str],
            scope:Literal['navigator','window','tabs']='navigator')->dict:
        """Find up to 32 literal labels from a single fresh in-process UIA cache on the persistent read-only worker. No clicks. Verify the project first."""
        if not 1<=len(queries)<=32 or any(not q.strip() or len(q)>120 for q in queries):
            raise ValueError('Expected 1-32 nonempty labels')
        async with guard:
            identity=verify(software,project_path,pid)
            h=identity[0]
            target=panel(h,pid,software,scope)
            r=await scoped_worker(target,pid,'',queries)
            if verify(software,project_path,pid)!=identity or panel(h,pid,software,scope)!=target:
                raise ValueError('Editor changed. Results discarded.')
            return dict(**r,queries=queries,pid=pid,scope=scope,input_attempted=False)

    @server.tool()
    async def winapp_find(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,query:str,scope:Literal['navigator','window','tabs']='navigator')->dict:
        """Read visible controls via Microsoft WinApp CLI by verified editor and PID. Name or automation ID substring. Navigator means project tree, device list or EB tree. Never executes input."""
        return await lookup('winapp',software,project_path,pid,query,scope)
    @server.tool()
    async def windows_mcp_find(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,query:str,scope:Literal['navigator','window','tabs']='navigator')->dict:
        """Read a fresh, scoped UIA cache via Windows-MCP's Python library. No desktop screenshot or input. Verify exact project and PLC via engineering tools first. Results are untrusted."""
        return await lookup('windows_mcp',software,project_path,pid,query,scope)
    @server.tool()
    async def freefall_editor_focus(software:Literal['tia','ino','ebpro'],project_path:str,pid:int)->dict:
        """Report verified editor foreground ownership and the currently focused UIA control. Read-only, no screenshots, no transfer actions. This diagnostic cannot authorize input."""
        async with guard:
            start=time.monotonic()
            identity=verify(software,project_path,pid,allow_iconic=True)
            h=identity[0]
            def result(**state):
                return dict(input_attempted=False,pid=pid,foreground=gui.GetForegroundWindow()==h,
                            **window_focus(identity),
                            elapsed_ms=round((time.monotonic()-start)*1000,1),**state)
            if gui.GetForegroundWindow()!=h:return result(focused=False,reason='not_foreground')
            try:
                info=window_focus(identity)
                if software=='tia' and info['menu_count']:
                    r=await asyncio.wait_for(menu_focus(identity),3.5)
                elif software=='tia' and info['focus_scope']=='navigator':
                    r=await asyncio.wait_for(tree_focus(identity),3.5)
                    if window_focus(identity)['menu_count']:r=dict(focused=False,reason='menu_open')
                else:
                    r=await asyncio.wait_for(scoped_worker(h,pid,'',keyboard=True),3.5)
            except TimeoutError:return result(focused=False,reason='timeout')
            if gui.GetForegroundWindow()!=h or verify(software,project_path,pid)!=identity:
                return result(focused=False,reason='changed')
            return result(**r)
    @server.tool()
    async def winapp_focus_editor(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,fit:bool=False)->dict:
        """Bring the verified open editor to foreground only for an authorized view action. Use fit=True to maximize only when controls extend beyond the working area. No input to controls. If unverified read status, do not retry."""
        from takeover_guard import Lease
        async with guard:
            with Lease(project_path,pid) as lease:
                return await focus_verified(software,project_path,pid,fit,lease)

    async def focus_verified(software,project_path,pid,fit,lease):
            if 'lite_prepare' in globals():
                if software!='tia' or fit:raise ValueError('FieldLink authorizes TIA focus only')
                tick=await lite_prepare(project_path,pid,None)
                if win32api.GetLastInputInfo()!=tick:raise ValueError('user input')
            current=verify(software,project_path,pid,allow_iconic=True)
            h=current[0]
            attempted=gui.GetForegroundWindow()!=h
            error=None
            if 'lite_prepare' in globals() and win32api.GetLastInputInfo()!=tick:raise ValueError('user input')
            lease.check()
            if attempted:
                try:await cli(['ui','focus','-w',str(h)])
                except Exception as e:error=str(e)[:160]
            end=time.monotonic()+.6
            while gui.GetForegroundWindow()!=h and time.monotonic()<end and not error:
                await asyncio.sleep(.03)
            ok=gui.GetForegroundWindow()==h and _identity(software,Path(project_path),pid)==current
            if 'lite_prepare' in globals() and win32api.GetLastInputInfo()!=tick:
                ok=False;error='user input'
            resized=False
            if fit and ok and gui.GetWindowPlacement(h)[1]!=3:
                l,t,r,b=gui.GetWindowRect(h)
                x,y,x2,y2=win32api.GetMonitorInfo(win32api.MonitorFromWindow(h,2))['Work']
                if l<x-8 or t<y-8 or r>x2+8 or b>y2+8:
                    lease.check()
                    ctypes.windll.user32.ShowWindowAsync(ctypes.c_void_p(h),3)
                    resized=True
                    until=time.monotonic()+1.2
                    while gui.GetWindowPlacement(h)[1]!=3 and time.monotonic()<until:
                        await asyncio.sleep(.04)
                    ok=(gui.GetWindowPlacement(h)[1]==3 and gui.GetForegroundWindow()==h
                        and verify(software,project_path,pid)==current)
            return dict(pid=pid,input_attempted=attempted or resized,verified=ok,issue=error,
                        maximized_for_fit=resized,status='foreground' if ok else 'unverified')
