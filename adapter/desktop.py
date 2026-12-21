import asyncio, json, sys, subprocess, secrets, time, os
from pathlib import Path
from contextlib import suppress
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from freefall.config import load_config
from freefall.server import Session
from scene import Scene
ROOT=Path(sys.executable).parents[2]

class Desktop:
    def __init__(self,app,mode,seconds):
        self.app,self.mode,self.seconds=app,mode,seconds
        self.token=secrets.token_urlsafe(24)
        self.ready=asyncio.Event()
        self.frame_changed=asyncio.Event()
        self.expired=asyncio.Event()
        self.proc=self.listener=self.peer=self.session=None
        self.error=''
        self.started=time.monotonic()
        self.verified=False
        self.scene=Scene()
        self.binding=self.panel=self.window=None

    def check_binding(self):
        if self.window:
            self.window.check()
        if self.binding:
            from engineering import _identity
            key,path,identity=self.binding
            if _identity(key,path,identity[1],allow_modal=True)!=identity:
                raise ValueError('Editor binding changed. Inspect the engineering session.')

    def focus_info(self):
        from freefall.server.dispatch import SessionBrain
        from types import SimpleNamespace
        # Reuse Freefall's focus freshness and command serial checks.
        s=self.session
        el=SessionBrain.client_focus(SimpleNamespace(executor=SimpleNamespace(s=s))) if s else None
        if self.binding and el:
            import win32gui,win32process
            h=win32gui.GetForegroundWindow()
            if not h or win32process.GetWindowThreadProcessId(h)[1]!=self.binding[2][1]:el=None
        if not el or el.get('role')=='securefield':el=None
        details={}
        if self.binding:
            from winread import window_focus
            details=window_focus(self.binding[2])
            if details.get('menu_visible') and el and el.get('role')!='menuitem':el=None
        return dict(**details,focus=({k:el[k] for k in ('role','title') if k in el} if el else None),
                    focus_age_ms=round(1000*(time.monotonic()-s.state_t)) if el else None,
                    editor_pid=self.binding[2][1] if self.binding else None)

    async def client(self,ws):
        if self.peer is not None or ws.request.path!='/v1/session':
            await ws.close(1008)
            return
        self.peer=ws
        try:
            first=json.loads(await asyncio.wait_for(ws.recv(),5))
            d=first['data']
            if (first['type']!='session.create' or d.get('target_app')!=self.app or
                d.get('platform')!='windows' or d.get('mode')!=self.mode or
                set(d['modes'])-{'dry-run',self.mode} or d.get('confirmations') is False):
                raise ValueError('Unexpected Windows session')
            cfg=load_config(overrides={'decider':'local','provider':'ollama:local','stt':'off','log_sessions':False})
            from freefall.config import _is_loopback
            from urllib.parse import urlsplit
            if not _is_loopback(urlsplit(cfg.base_url('ollama')).hostname):
                raise ValueError('Private editor sessions require a loopback-only provider')
            # The private bridge executes direct commands only. No provider calls.
            if (cfg.decider,cfg.provider,cfg.stt)!=('local','ollama:local','off'):raise ValueError('Expected local-only bridge')
            s=self.session=Session(cfg,ws)
            await s.create(d)
            async for msg in ws:
                if isinstance(msg,str):
                    obj=json.loads(msg)
                    if obj['type']=='input.text.append':
                        if self.verified or not secrets.compare_digest(obj['data']['text'],self.token):
                            raise ValueError('Session mismatch')
                        self.verified=True
                        self.ready.set()
                        continue
                    if obj['type'] not in ('media.frame.meta','ax.elements','ax.result','client.state','computer.command.results','computer.input.nack','confirm.reply'):
                        raise ValueError('Unexpected event '+obj['type'])
                await s.receive(msg)
                if isinstance(msg,str) and obj["type"]=="media.frame.meta":
                    frame=s.ring.newest()
                    if frame and frame.seq==obj["data"]["seq"]:
                        self.scene.offer(frame)
                if not isinstance(msg,str) or obj["type"] in ('ax.elements','client.state'):
                    self.frame_changed.set()
        except ConnectionClosed:
            pass
        except Exception as exc:
            self.error=type(exc).__name__+': '+str(exc)[:250]
        finally:
            self.expired.set()
            self.frame_changed.set()
            self.ready.set()
            if self.session:
                await self.session.close()
                self.session=None

    async def start(self,editor_tabs=False,editor_pid=None,editor_panel=None,*,terminal=False):
        self.listener=await serve(self.client,'127.0.0.1',0,origins=[None],max_size=8<<20,close_timeout=1)
        port=self.listener.sockets[0].getsockname()[1]
        client=Path(__file__).resolve().parent/'freefall-enhanced.exe'
        if not client.is_file():
            raise FileNotFoundError('Private client unavailable. No screen fallback.')
        env=os.environ.copy()
        env['FF_MANAGED_LOOPBACK']='1'
        env.pop('FF_TIA_PROJECT',None)
        env.pop('FF_TIA_HWND',None)
        if self.binding and self.binding[0]=='tia':
            self.check_binding()
            env['FF_TIA_PROJECT']=str(self.binding[1])
            env['FF_TIA_HWND']=str(self.binding[2][0])
        env.pop('FF_ENGINEERING_PID',None)
        env.pop('FF_WINDOW_HWND',None)
        if self.window:
            self.window.check()
            if not self.binding or self.binding[0]!='tia':
                env['FF_WINDOW_HWND']=str(self.window.hwnd)
        env.pop('FF_ENGINEERING_PANEL',None)
        if editor_panel is not None:env['FF_ENGINEERING_PANEL']=str(editor_panel)
        if editor_pid is not None:env['FF_ENGINEERING_PID']=str(editor_pid)
        # Only the manually started fixture is allowed to use the console.
        if terminal and (self.app!='freefall-fixture' or self.mode!='dry-run' or not sys.stdin.isatty()):
            raise ValueError('Run first_use.py in an interactive Windows terminal')
        self.proc=await asyncio.create_subprocess_exec(str(client),
            '--brain',f'ws://127.0.0.1:{port}/v1/session','--private',self.app,
            '--mode',self.mode,'--seconds',str(self.seconds),'--text',self.token,
            stdin=None if terminal else subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=None if terminal else subprocess.PIPE,
            env={**env,'FF_EB_TAB_SCOPE':'1' if editor_tabs and self.app.casefold()=='easybuilder pro' else '0'},
            creationflags=0 if terminal else subprocess.CREATE_NO_WINDOW)
        deadline=time.monotonic()+(90 if terminal else 10)
        while time.monotonic()<deadline:
            if self.proc.returncode is not None:
                if terminal:raise ValueError('Client exited. Check the native consent prompt.')
                err=(await self.proc.stderr.read()).decode(errors='replace').replace(self.token,'[session]').strip().splitlines()
                raise ValueError(self.error or (err[-1] if err else 'client exit '+str(self.proc.returncode)))
            if self.expired.is_set():
                if terminal:raise ValueError(self.error or 'Client disconnected')
                try:
                    err=(await asyncio.wait_for(self.proc.stderr.read(),.8)).decode('utf8','replace').replace(self.token,'[session]').strip()
                except asyncio.TimeoutError:err=''
                raise ValueError(self.error or err[-600:] or 'client disconnected')
            if self.ready.is_set():
                self.listener.close(close_connections=False)
                await self.current()
                return
            try:
                await asyncio.wait_for(self.ready.wait(),.1)
            except asyncio.TimeoutError:
                pass
        raise TimeoutError('Windows client startup timed out')

    async def current(self,after=0):
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            self.frame_changed.clear()
            if self.expired.is_set() or self.proc.returncode is not None:
                raise ValueError(self.error or 'Windows session ended. Reconnect explicitly.')
            s=self.session
            if s is None: raise ValueError('Session ended')
            f=s.ring.newest()
            t=s.elements.latest
            if (f and f.seq>after and s.clock.now()-f.t<2.5 and t is not None and
                    t.frame_seq==f.seq and t.fits(f.width,f.height)):
                return f,t
            # Wake on a matching frame/table pair. Poll only for exit or a missed notification.
            try:
                await asyncio.wait_for(self.frame_changed.wait(),min(.1,max(.001,deadline-time.monotonic())))
            except asyncio.TimeoutError:
                pass
        raise ValueError('No fresh private frame and UI Automation table. Check window visibility.')

    async def close(self):
        self.expired.set()
        self.frame_changed.set()
        self.ready.set()
        if self.peer:
            with suppress(Exception):
                await self.peer.close()
        if self.proc and self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.proc.wait(),2)
            except TimeoutError:
                with suppress(ProcessLookupError): self.proc.terminate()
                await self.proc.wait()
        if self.listener:
            self.listener.close()
            await self.listener.wait_closed()
        await self.scene.close()
