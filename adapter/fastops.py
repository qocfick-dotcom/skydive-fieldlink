"""Bound Freefall navigation. One input per snapshot, no replay on uncertainty."""
import asyncio,re,time
from pathlib import Path
from typing import Literal
import win32gui as gui, win32process as proc
from engineering import APPS,EXT,_identity
from winread import verify,lookup,panel
from freefall.commands import element_name,element_role

def binding(app,pid=None,project=None,software=None):
    if project or software:
        if not project or not software or not pid or APPS[software].casefold()!=app.casefold():
            raise ValueError('Provide a matching project, software and PID.')
        identity=verify(software,project,pid)
        return software,Path(project),identity
    if app.casefold()!=APPS['tia'].casefold():return None
    # Legacy app-only calls can bind only if one exact visible TIA project exists.
    candidates=[]
    def window(h,_):
        if not gui.IsWindowVisible(h) or gui.IsIconic(h):return
        p=proc.GetWindowThreadProcessId(h)[1]
        if pid is not None and pid!=p:return
        title=re.sub(r'^Siemens\s*-\s*','',gui.GetWindowText(h)).strip()
        if not re.match(r'^[A-Za-z]:[\\/]',title):return
        for ext in EXT['tia']:
            path=Path(title+ext)
            if path.is_file():
                try:identity=_identity('tia',path,p,allow_modal=True)
                except ValueError:continue
                if identity[0]==h:candidates.append(('tia',path,identity))
    gui.EnumWindows(window,None)
    if len(candidates)!=1:raise ValueError('Use freefall_bind_editor with the exact TIA PID and project. No action sent.')
    return candidates[0]

def exact_condition(table,kind,query,role):
    if table.truncated or not table.elements:return False
    matches=[e for e in table.elements.values() if (not role or element_role(e)==role)
             and query==element_name(e).casefold()]
    if kind=='absent':return not matches
    if len(matches)!=1:return False
    e=matches[0]
    return kind=='visible' or (kind=='enabled' and e.get('enabled',True) is True and not e.get('disabled'))

def register(server,bridge):
    @server.tool()
    async def freefall_bind_editor(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,
            mode:Literal['dry-run','background']='dry-run',seconds:int=420)->dict:
        """Bind the engineering-MCP verified editor by PID, absolute path and process start time. Returns a fresh snapshot. Reuse for continuous private navigation. No input."""
        begin=time.monotonic()
        data=await bridge.connect(APPS[software],mode,seconds,inspect=True,editor_pid=pid,
                    project=project_path,software=software)
        return dict(data,project=Path(project_path).name,local_ms=round(1000*(time.monotonic()-begin)))

    async def wait_match(owner,kind,target,timeout_ms,role='',after=None):
        # No repeat inputs. The next snapshot is produced only after the requested state.
        if kind not in ('change','menu_open','menu_closed') and not target.strip():raise ValueError('Expected a nonempty condition')
        begin=time.monotonic()
        timeout=max(100,min(timeout_ms,30000))/1000
        query=target.casefold()
        outcome='timeout'
        seq=-1
        try:
            async with asyncio.timeout(timeout):
                while True:
                    if bridge.active() is not owner:raise ValueError('Session changed')
                    try:
                        frame,table=await owner.current(max(bridge.after,seq))
                    except ValueError as exc:
                        if 'No fresh private frame' in str(exc):continue
                        raise
                    bridge.check_plan()
                    seq=frame.seq
                    if kind=='focus':
                        e=owner.focus_info()['focus'] or {}
                        ok=(query==e.get('title','').casefold() and (not role or role==e.get('role')))
                    elif kind=='menu_focus':
                        from winread import menu_focus
                        if not owner.binding or owner.binding[0]!='tia':raise ValueError('Expected a TIA editor')
                        r=await menu_focus(owner.binding[2])
                        ok=r.get('focused') and query==r['control']['name'].casefold()
                    elif kind=='tree_focus':
                        from winread import tree_focus,window_focus
                        if not owner.binding or owner.binding[0]!='tia':raise ValueError('Expected a TIA editor')
                        ident=owner.binding[2]
                        info=window_focus(ident)
                        ok=False
                        if info['focus_scope']=='navigator' and not info['menu_count']:
                            r=await tree_focus(ident)
                            ok=r.get('focused') and r['control']['name'].casefold()==query and not window_focus(ident)['menu_count']
                    elif kind=='title':
                        if not owner.binding:raise ValueError('Bind an editor to check its caption')
                        ok=query==gui.GetWindowText(owner.binding[2][0]).casefold()
                    elif kind in ('menu_open','menu_closed'):
                        menu=[e for e in table.elements.values() if element_role(e)=='menuitem']
                        known=owner.focus_info().get('menu_visible') if owner.binding and owner.binding[0]=='tia' else None
                        ok=(bool(menu) and known is not False and any(not query or query==element_name(e).casefold() for e in menu)
                               if kind=='menu_open' else not known and not menu and not table.truncated and bool(table.elements))
                    elif kind=='change':
                        ok=after is not None and table.table!=after
                    else:
                        ok=exact_condition(table,kind,query,role)
                    if ok:
                        # Use this matching frame, never issue a second action to force a change.
                        shot=await bridge.snapshot(150,matched=(frame,table))
                        if kind in ('tree_focus','menu_focus'):shot[kind]=r['control']
                        return dict(shot,verified=True,condition=kind,observed=target,elapsed_ms=round((time.monotonic()-begin)*1000))
                    await asyncio.sleep(.03)
        except TimeoutError:pass
        except (ValueError,OSError) as exc:outcome=str(exc)[:180]
        return dict(verified=False,condition=kind,issue=outcome,seq=seq,
                elapsed_ms=round((time.monotonic()-begin)*1000),next_step='Read state. No replay.')

    @server.tool()
    async def freefall_wait_for(target:str,condition:Literal['visible','enabled','absent','focus','tree_focus','menu_focus','title','change','menu_open','menu_closed']='visible',
            role:str='',timeout_ms:int=3500)->dict:
        """Wait for one unique control (exact name), title, exact focus, TIA tree_focus (row label) or menu_focus (resource id substring), or changed controls in the current private window. Returns fresh controls without acting. No input or retry."""
        async with bridge.lock:
            before=bridge.ticket[1] if bridge.ticket else None
            if condition=='change' and before is None:raise ValueError('Obtain a baseline snapshot first')
            return await wait_match(bridge.active(),condition,target,timeout_ms,role,before)

    @server.tool()
    async def freefall_step(app:str,snapshot:str,line:str,target:str,
            condition:Literal['visible','enabled','absent','focus','tree_focus','menu_focus','title','change','menu_open','menu_closed']='visible',role:str='',timeout_ms:int=8500)->dict:
        """One authorized Freefall input and one condition wait in the same tool call. For a context menu use menu_open/menu_closed and empty target. No macros, no replay. 'verified' applies to the UI condition only. Supply current snapshot, no device/transfer actions."""
        if condition not in ('change','menu_open','menu_closed') and not target.strip():raise ValueError('Supply the expected UI condition first')
        owner=bridge.active()
        if bridge.plan:
            return await perform_step(owner,app,snapshot,line,target,condition,role,timeout_ms)
        from takeover_guard import Lease
        with Lease(owner.binding[1] if owner.binding else None) as lease:
            bridge.plan=(asyncio.current_task(),owner,lease)
            try:
                return await perform_step(owner,app,snapshot,line,target,condition,role,timeout_ms)
            finally:
                bridge.plan=None

    async def perform_step(owner,app,snapshot,line,target,condition,role,timeout_ms):
        if not bridge.ticket or bridge.ticket[0]!=snapshot:raise ValueError('Stale snapshot')
        if condition in ('tree_focus','menu_focus') and (not owner.binding or owner.binding[0]!='tia'):
            raise ValueError('Bind TIA before a TIA-specific step')
        origin=bridge.ticket[1]
        if condition in ('visible','absent','enabled'):
            _,pre=await owner.current(bridge.after)
            if pre.table!=origin or pre.truncated or not pre.elements:
                raise ValueError('Incomplete or stale initial condition')
            if exact_condition(pre,condition,target.casefold(),role):
                return dict(outcome='already_satisfied',verified=False,input_attempted=False,
                            next_step='Condition predates action. No input sent.')
        ack=await bridge.execute(app,snapshot,line)
        if ack.get('outcome')!='acknowledged':return ack
        async with bridge.lock:
            if owner is not bridge.desktop or bridge.ticket is not None:
                return dict(ack,verified=False,next_step='Snapshot superseded. Inspect, do not replay.')
            observed=await wait_match(owner,condition,target,timeout_ms,role,origin)
            if observed.get('verified'):
                ack.pop('next_step',None)
            return {**ack,**observed}

    @server.tool()
    async def freefall_editor_find(software:Literal['tia','ino','ebpro'],project_path:str,pid:int,
          query:str,scope:Literal['navigator','tabs','window']='navigator',
          condition:Literal['visible','enabled','absent']='visible',timeout_ms:int=2000)->dict:
        """Look up a verified editor control on the warm UIA worker. Wait only for the label requested. No image or input. Best for repeated PLC project tree checks."""
        start=time.monotonic()
        limit=max(100,min(30000,timeout_ms))/1000
        first=verify(software,project_path,pid)
        count=0
        try:
            async with asyncio.timeout(limit):
                while True:
                    result=await lookup('windows_mcp',software,project_path,pid,query,scope)
                    count+=1
                    if verify(software,project_path,pid)!=first:raise ValueError('Changed editor')
                    ok=result['matches']>0
                    if condition=='absent':ok=not ok and not result['truncated'] and result['examined']>1
                    elif condition=='enabled':ok=any(e.get('enabled') for e in result['controls'])
                    if ok:return dict(result,verified=True,attempts=count,elapsed_ms=round((time.monotonic()-start)*1000))
                    await asyncio.sleep(.08)
        except TimeoutError:
            return dict(input_attempted=False,verified=False,issue='timeout',attempts=count)

    @server.tool()
    async def freefall_editor_open(software:Literal['tia','ebpro'],project_path:str,pid:int,
            view:Literal['tia_project','eb_tree','eb_preview','eb_page'],query:str='',find:str='')->dict:
        """One verified view switch with optional follow-up search. For TIA open project view and find PLC; for EB open tree, preview or named page. Only foreground as needed by caller. No engineering writes."""
        from engineering import inspect_or_navigate,VIEWS
        from winread import guard
        if VIEWS[view][0]!=software:raise ValueError('View does not match editor type')
        if find and (len(find)>120 or not find.strip()):raise ValueError('Use a literal target')
        start=time.monotonic()
        async with guard:
            ident=verify(software,project_path,pid)
            result=None
            if view=='tia_project':
                try:nav=panel(ident[0],pid,software,'navigator')
                except ValueError:pass
                else:result=dict(verified=True,view='project',outcome='already_visible',input_attempted=False,pid=pid)
            if result is None:
                if gui.GetForegroundWindow()!=ident[0]:
                    return dict(verified=False,input_attempted=False,issue='Focus the verified editor first.')
                result=await inspect_or_navigate(bridge,software,project_path,pid,view,query)
        if result.get('verified') and find:
            try:
                result['found']=await freefall_editor_find(software,project_path,pid,find,
                    'tabs' if view=='eb_page' else 'navigator',timeout_ms=4000)
            except (ValueError,OSError) as exc:result['lookup_issue']=str(exc)[:160]
        result['elapsed_ms']=round((time.monotonic()-start)*1000)
        return result


    @server.tool()
    async def freefall_tia_tree(project_path:str,pid:int,label:str,
              action:Literal['select','context']='select',timeout_ms:int=8500)->dict:
        """Select one visible TIA project tree label or open its context menu and verify. Use the full visible label including CPU suffix. Foreground editor only. No double click, no menu command or transfer. Reuses the bound client. No retry."""
        if not label.strip() or len(label)>200 or any(ord(c)<32 for c in label):
            raise ValueError('Supply the visible label')
        started=time.monotonic()
        app=APPS['tia']
        ident=verify('tia',project_path,pid)
        panel(ident[0],pid,'tia','navigator')
        if gui.GetForegroundWindow()!=ident[0]:raise ValueError('Editor is not in front')
        from winread import window_focus,tree_focus
        state=window_focus(ident)
        if state.get('menu_count'):raise ValueError('Inspect the open menu first. No input sent.')
        if action=='select' and state['focus_scope']=='navigator':
            current=await tree_focus(ident)
            if (current.get('focused') and current['control']['name'].casefold()==label.casefold()
                    and verify('tia',project_path,pid)==ident and not window_focus(ident).get('menu_count')):
                return dict(outcome='already_selected',verified=True,tree_focus=current['control'],
                            input_attempted=False,editor_pid=pid,requested_label=label,
                            total_ms=round((time.monotonic()-started)*1000))
        d=await bridge.connect(app,'background',420,inspect=True,editor_pid=pid,project=project_path,software='tia')
        async with bridge.lock:
            owner=bridge.active()
            if not bridge.ticket or bridge.ticket[0]!=d['snapshot'] or owner.binding[2]!=ident:
                raise ValueError('Changed editor session')
            frame,table=await owner.current(bridge.after)
            if table.truncated or table.table!=bridge.ticket[1] or owner.focus_info().get('menu_visible'):
                raise ValueError('Inspect open menu or changed controls. No input sent.')
            items=[e for e in table.elements.values() if element_role(e)=='field' and
                   re.fullmatch(r'IndentLevel=\d+;Text='+re.escape(label),str(e.get('value') or ''),re.I)]
            if len(items)!=1 or items[0].get('disabled') or not items[0].get('enabled',True):
                return dict(verified=False,input_attempted=False,matches=len(items),issue='Need a unique, enabled visible label')
            e=items[0]
            x=int(e['x']+e['w']/2)
            y=int(e['y']+e['h']/2)
            if not (0<=x<frame.width and 0<=y<frame.height and gui.GetForegroundWindow()==ident[0]):
                raise ValueError('Invalid control position or foreground changed')
        line=f'click {x} {y}'+(' right' if action=='context' else '')
        result=await freefall_step(app,d['snapshot'],line,label if action=='select' else '',
                                   condition='tree_focus' if action=='select' else 'menu_open',timeout_ms=timeout_ms)
        return dict(result,requested_label=label,total_ms=round((time.monotonic()-started)*1000))

    return freefall_tia_tree
