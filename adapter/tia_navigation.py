"""One writer for bounded TIA navigation, independent of whole-window AX snapshots."""
import asyncio
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BLOCK = re.compile(r'([^\\\[\]\r\n]{1,125}) \[((?:OB|FB|FC|DB)\d{1,6})\]')
IDENT = re.compile(r'[\w\u4e00-\u9fff][\w .\-]{0,125}')


class Jump(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal['project','portal','select','expand','open','tab','member','follow','monitor']
    target: str = Field(default='', max_length=150)
    member: str = Field(default='', max_length=126)
    access: Literal['read','write','either'] = 'either'
    line: int = Field(default=0, ge=0, le=100000)

    @model_validator(mode='after')
    def valid(self):
        if any(x and (x != x.strip() or not x.isprintable()) for x in (self.target,self.member)):
            raise ValueError('Use exact, printable names')
        if bool(self.target) != (self.op not in ('project','portal')):
            raise ValueError('Expected exact target for this operation')
        if self.op in ('open','tab','member','follow','monitor'):
            block = BLOCK.fullmatch(self.target)
            if self.op=='monitor' and block and block[2].startswith('DB'):raise ValueError('Program block required')
            if not block or (self.op=='member' and not block[2].startswith('DB')):
                raise ValueError('Specify the full block label with its number')
        if bool(self.member) != (self.op in ('member','follow')) or (self.member and not IDENT.fullmatch(self.member)):
            raise ValueError('Specify one exact DB member for member/follow')
        if self.op!='follow' and (self.access!='either' or self.line):
            raise ValueError('Only follow accepts access and line')
        return self


def register(server,bridge):
    from winread import verify, guard, env, python, cli
    from takeover_guard import Lease
    import win32gui as gui

    child=None

    async def close_worker(force=False):
        nonlocal child
        p,child=child,None
        if p and p.returncode is None:
            if not force:
                p.stdin.close()
                try:
                    await asyncio.wait_for(p.wait(),1.2)
                    return
                except TimeoutError:pass
            if p.returncode is None:
                try:p.kill()
                except ProcessLookupError:pass
            await p.wait()

    bridge.close_tia_worker=close_worker

    @server.tool()
    async def freefall_tia_navigate(project_path:str, pid:int, plc:str, steps:list[Jump],
             mode:Literal['inspect','navigate']='inspect', foreground:bool=False)->dict:
        """Preferred TIA private UI path after SuperPLC has verified absolute file, PID and PLC.
        inspect with [] lists the tree and current block. navigate executes up to 12 authorized
        view changes, no edits. foreground=true to bring the editor forward. project/portal
        switch views, expand/select take a visible full label. open double-clicks 'Main [OB1]'.
        tab activates an open block. member takes a DB target and member name, opens cross references.
        follow takes the same member and destination 'Map [FC1]', optional reference access
        read/write (filter only), optional expected SCL line. Every step verifies UI state.
        FieldLink: only after fresh superplc_status and superplc_online_status. Set foreground=true for navigation.
        Final op monitor enables the exact already-open program block's monitoring only when already Online,
        explicitly requested and locally authorized. For a bound monitoring request open/tab automatically
        includes the monitor step. Read steps[-1].monitoring, never bind or screenshot afterwards.
        Never connects online. Stop on failure. Never resend uncertain input."""
        return await navigate(project_path,pid,plc,steps,mode,foreground)

    async def navigate(project_path,pid,plc,steps,mode='inspect',foreground=False,*,brief=False,progress=None):
        nonlocal child
        if steps and mode=='navigate' and hasattr(bridge,'lite_route'):
            steps=bridge.lite_route(project_path,pid,plc,steps)
        monitor=any(s.op=='monitor' for s in steps)
        prepare=getattr(bridge,'lite_prepare',None)
        if monitor and (not prepare or steps[-1].op!='monitor' or any(s.op=='monitor' for s in steps[:-1])):
            raise ValueError('One locally authorized final monitor step required')
        started=time.monotonic()
        if not IDENT.fullmatch(plc) or pid<=0 or len(steps)>12:
            raise ValueError('Need verified PLC, PID and at most 12 steps')
        if (mode=='inspect' and (steps or foreground)) or (mode=='navigate' and not steps):
            raise ValueError('Use inspect with [] or navigate with a nonempty plan')
        if not python.is_absolute() or not python.is_file():
            raise ValueError('Install requirements-uia.txt or set FF_UIA_PYTHON')
        if bridge.plan or bridge.local or bridge.lock.locked() or guard.locked():
            raise ValueError('Editor busy')
        async with guard, bridge.lock:
            if steps and prepare:foreground=True
            ident=verify('tia',project_path,pid,allow_iconic=foreground or not steps)
            if not steps and gui.IsIconic(ident[0]):
                return dict(status='completed',verified=True,pid=pid,plc=plc,steps=[],input_attempted=False,
                            minimized=True,foreground=False,view='minimized',next_step='Use foreground=true with the verified navigation plan.')
            if bridge.desktop:
                binding=bridge.desktop.binding
                if not binding or binding[0]!='tia' or binding[2]!=ident:
                    raise ValueError('Release the previous private session first')
                await bridge.close()
            attempt=False
            done=[]
            pending=None
            focus_ms=0
            stage='bind'
            settled=False
            monitor_detail=None
            try:
                tick=None
                if steps and prepare:
                    stage='preflight'
                    tick=await prepare(project_path,pid,plc,monitor)
                    foreground=True
                async with asyncio.timeout(42 if steps else 12):
                    with Lease(project_path,pid) as lease:
                        bridge.tia_lease=lease
                        if tick is not None and tick!=lease.input_at:raise ValueError('user input')
                        lease.check()
                        if foreground and (gui.IsIconic(ident[0]) or gui.GetForegroundWindow()!=ident[0]):
                            stage='foreground'
                            attempt=True
                            await cli(['ui','focus','-w',str(ident[0])])
                            until=time.monotonic()+2
                            while (gui.IsIconic(ident[0]) or gui.GetForegroundWindow()!=ident[0]) and time.monotonic()<until:
                                lease.check()
                                await asyncio.sleep(.03)
                            focus_ms=round(1000*(time.monotonic()-started))
                        if verify('tia',project_path,pid)!=ident or (
                                steps and gui.GetForegroundWindow()!=ident[0]):
                            raise ValueError('Verified TIA window must be in front')
                        lease.check()
                        stage='worker'
                        if child is None or child.returncode is not None:
                            child=await asyncio.create_subprocess_exec(
                                str(python),'-I','-B','-X','utf8',str(Path(__file__).with_name('tia_worker.py')),
                                stdin=-1,stdout=-1,stderr=subprocess.DEVNULL,env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW)
                        payload=dict(ident=ident,project=project_path,plc=plc,
                                     steps=[s.model_dump() for s in steps],input_at=lease.input_at,brief=brief)
                        if steps and prepare:payload['scope']=str(bridge.lite_scope)
                        child.stdin.write(json.dumps(payload).encode()+b'\n')
                        await child.stdin.drain()
                        while True:
                            raw=await asyncio.wait_for(child.stdout.readline(),10)
                            if not raw:raise RuntimeError('TIA worker stopped before verification')
                            event=json.loads(raw)
                            if 'stage' in event:
                                stage=event['stage']
                            elif 'begin' in event:
                                attempt=True
                                pending=event['begin']
                            elif 'step' in event:
                                pending=None
                                done.append(event['step'])
                                if progress:progress(done.copy())
                            else:
                                settled=True
                                if event.get('error'):
                                    monitor_detail=event.get('monitor_detail')
                                    raise ValueError(event['error'])
                                if len(done)!=len(steps) or verify('tia',project_path,pid)!=ident:
                                    raise ValueError('Binding changed or unfinished plan')
                                return dict(status='completed',verified=True,input_attempted=attempt,
                                            steps=done,focus_ms=focus_ms,**event,
                                            elapsed_ms=round(1000*(time.monotonic()-started),1))
            except (OSError,RuntimeError,ValueError,TimeoutError) as exc:
                return dict(status='stopped',verified=False,stage=stage,issue=str(exc)[:180] or type(exc).__name__,
                            input_attempted=attempt,pending=pending,steps=done,focus_ms=focus_ms,monitor_detail=monitor_detail,
                            elapsed_ms=round(1000*(time.monotonic()-started),1),
                            next_step='Inspect current state. Do not repeat.')
            finally:
                bridge.tia_lease=None
                if not settled:await close_worker(force=True)

    bridge.tia_navigate=navigate
