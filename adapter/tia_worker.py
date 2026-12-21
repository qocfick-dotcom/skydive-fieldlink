"""Isolated Freefall TIA navigation. No arbitrary actions, screen coordinates or keystrokes in the API."""
import ctypes
from _ctypes import COMError
import json
from pathlib import Path
import re
import sys
import time

if __name__=='__main__':
    sys.coinit_flags=0  # COM calls remain isolated from the MCP event loop
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

import win32api
import win32con as wc
import win32event
import win32gui as gui
import win32process
from takeover_guard import channel
import tia_layout as L
from tia_navigation import BLOCK, Jump
from winread import verify, window_focus


def send(**info):
    print(json.dumps(info,ensure_ascii=True),flush=True)


def center(rect):
    x,y,w,h=rect
    if w<6 or h<6:raise ValueError('Clipped UI element')
    return x+w//2,y+h//2


STATUS='Application.ProgramStatus_ICO_PE_TbMonitor'
FROM_LINE='IECPL.SCLEditor.ProgramStatusFromCurrentLine_ICO_IECPL_TbMonitorfromhere'
EDIT=('IECPL.BlockEditorFrame.MultilineComment.Comment_ICO_PE_ScriptingTbComment',
      'Application.TextEditor.AutoIndent_ICO_PE_ScriptingTbSelectionFormat')

def scl_state(states):
    # V20 WinForms reports a push button, not a UIA Toggle. A plain unpressed
    # button alone is insufficient evidence that monitoring is off.
    status=states[STATUS]
    if status & (L.HIDDEN|32):return None
    if status & 16:return True
    if status & 8:return None  # transient pressed state during invocation
    if any(k not in states or states[k] & (L.HIDDEN & ~1) for k in (FROM_LINE,*EDIT)):return None
    from_line=not (states[FROM_LINE]&1)
    editing=[not (states[k]&1) for k in EDIT]
    if from_line and not any(editing):return True
    if not from_line and all(editing):return False
    return None


def scl_toolbar(parts):
    # Limit the search to direct toolbar strips inside the active SCL code page.
    # Scanning the entire UIA tree repeatedly can take longer than the worker deadline.
    parent=L.pane(parts,'.SCLEditor.CodePageHierarchy')
    candidates=[]
    for h,(container,title,box,cls) in parts.items():
        if container not in parts or parts[container][0]!=parent or title or parts[container][1]:continue
        if box[2]-box[0]<80 or box[3]-box[1]>150 or not gui.IsWindowEnabled(h):continue
        obj=L.acc(h)
        if obj.accRole[0]!=22 or obj.accName[0]!='MainToolbar1':continue
        controls={}
        for child in L.children(obj):
            name=child.accName[0]
            if name in (STATUS,FROM_LINE,*EDIT):
                if name in controls:raise ValueError('Ambiguous SCL monitoring switch')
                controls[name]=child
        if STATUS in controls:candidates.append((h,controls))
    return L.one(candidates,'SCL monitoring switch')


def cell(o,index,expected,offset=None):
    x,y,w,h=o.accLocation(index)
    point=(x+(offset if offset is not None else w//2),y+h//2)
    if (w<6 or h<6 or not x<=point[0]<x+w or o.accState[index]&L.HIDDEN
            or o.accHitTest(*point)!=index or o.accValue[index]!=expected):
        raise ValueError('Cell hidden, disabled or changed')
    return point


def execute_mouse(child,xy,double):
    # WinForms needs WM_LBUTTONDBLCLK. Two ordinary clicks can start rename.
    point=win32api.MAKELONG(*xy)
    gui.PostMessage(child,wc.WM_MOUSEMOVE,0,point)
    for msg in ([wc.WM_LBUTTONDOWN,wc.WM_LBUTTONDBLCLK] if double else [wc.WM_LBUTTONDOWN]):
        gui.PostMessage(child,msg,wc.MK_LBUTTON,point)
        gui.PostMessage(child,wc.WM_LBUTTONUP,0,point)


def view_control(parts):
    # The portal and project views can share both the HWND and the same title.
    # Resolve the actual navigation button under the portal content pane.
    hits=[]
    for c,(parent,title,box,cls) in parts.items():
        if title or box[2]-box[0]<60 or not 15<=box[3]-box[1]<=140:continue
        top=parent
        while top in parts:
            if 'fileAutomation-FrameApplication-ApplicationFrame.' in parts[top][1]:
                if box[3]==parts[top][2][3] and box[2]==parts[top][2][2]:
                    from windows_mcp import uia
                    o=uia.ControlFromHandle(c)
                    if o.Name=='ContextNavigator.GoToProjectView.Title' and o.IsEnabled and not o.IsOffscreen:
                        x,y,r,b=box
                        hits.append((c,center((x,y,r-x,b-y))))
                break
            top=parts[top][0]
    return L.one(hits,'Project view control')


def view(parts):
    if any(v[1].endswith('.ProjectNavigatorViewFrame') for v in parts.values()):
        return 'project'
    if any('fileAutomation-FrameApplication-ApplicationFrame.' in v[1] for v in parts.values()):
        return 'portal'
    return 'unknown'


class Navigator:
    def __init__(self,req):
        self.ident=tuple(req['ident'])
        self.h,self.pid=self.ident[:2]
        self.path=req['project']
        self.project=Path(self.path).stem
        self.plc=req['plc']
        self.input_at=req['input_at']
        self.event=win32event.OpenEvent(wc.SYNCHRONIZE,False,channel(self.path))
        self.index=0
        self.sw=None
        self.rows=None
        self.brief=req.get("brief",False)
        self.scope=req.get('scope')
        self.deadline=time.monotonic()+(35 if req['steps'] else 10)

    def guard(self,foreground=True):
        if time.monotonic()>self.deadline:raise TimeoutError('Navigation deadline')
        if win32event.WaitForSingleObject(self.event,0)!=win32event.WAIT_TIMEOUT:
            raise ValueError('Stop requested')
        if verify('tia',self.path,self.pid)!=self.ident:
            raise ValueError('Editor identity changed')
        if foreground:
            if gui.GetForegroundWindow()!=self.h or window_focus(self.ident)['menu_count']:
                raise ValueError('Foreground changed or menu open')
            if win32api.GetLastInputInfo()!=self.input_at:
                raise ValueError('User input')
            if any(win32api.GetAsyncKeyState(k)&0x8000 for k in
                   (wc.VK_SHIFT,wc.VK_CONTROL,wc.VK_MENU,wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_ESCAPE)):
                raise ValueError('Operator input in progress')

    def layout(self):
        return L.layout(self.h,self.pid)

    def click(self,pane,point,double=False):
        self.guard()
        child=gui.WindowFromPoint(point)
        if not (child and gui.IsChild(self.h,child) and (child==pane or gui.IsChild(pane,child))
                and win32process.GetWindowThreadProcessId(child)[1]==self.pid
                and gui.IsWindowVisible(child) and gui.IsWindowEnabled(child)
                and not re.search(r'(?i)(edit|combobox|button|scrollbar)',gui.GetClassName(child))):
            raise ValueError('Not an unobscured navigation surface')
        xy=gui.ScreenToClient(child,point)
        l,t,r,b=gui.GetClientRect(child)
        if not (l<=xy[0]<r and t<=xy[1]<b):raise ValueError('Outside target client area')
        if gui.WindowFromPoint(point)!=child:raise ValueError('Control moved')
        send(begin=self.index)
        execute_mouse(child,xy,double)

    def until(self,read,why):
        until=min(self.deadline,time.monotonic()+6)
        while True:
            self.guard()
            try:
                value=read()
            except COMError as exc:
                # RPC_E_SERVERCALL_RETRYLATER is a transient read failure while
                # the editor swaps panes. Never run an input in this loop.
                if exc.hresult!=-2147417846:raise
                value=None
            if value:return value
            if time.monotonic()>=until:raise TimeoutError('Unverified '+why)
            time.sleep(.035)

    def active(self):
        if self.sw is None or not gui.IsChild(self.h,self.sw[0]) or not gui.IsWindowVisible(self.sw[0]):
            self.sw=L.switcher(self.layout())
        s=self.sw[1].accSelection
        if not s or isinstance(s,int):return []
        item=s.QueryInterface(L.IA)
        path=(item.accName[0] or '').split('\\')
        if (len(path)<4 or path[:2]!=[self.project,self.plc] or 'ProgramBlocks' not in path[2]
                or not item.accState[0]&2):
            return []
        return path[3:]

    def inspect(self):
        self.guard(False)
        parts=self.layout()
        result=dict(foreground=gui.GetForegroundWindow()==self.h,pid=self.pid,plc=self.plc,
                    view=view(parts))
        if result['view']=='portal':return result
        if self.brief:
            # A tab check needs no access to the potentially slow text or DB grids.
            try:
                result.update(active=self.active())
                if self.brief in ('open','tab') or not result['active']:
                    self.guard(False)
                    return result
                self._content(parts,result)
                if self.active()!=result['active']:
                    raise ValueError('Editor changed during observation')
            except COMError as exc:
                if exc.hresult!=-2147417846:raise
                raise ValueError('Observation in transition') from exc
            except ValueError as exc:
                if str(exc) not in ('Control unavailable or busy','No accessible object',
                                    'WindowSwitcher: expected one match, found 0',
                                    '.StatusBarView: expected one match, found 0'):raise
                raise ValueError('Observation in transition') from exc
            self.guard(False)
            return result
        return self._full(parts,result)

    def _content(self,parts,result):
        try:
            if self.brief in (True,'follow') and any(v[1].endswith('.SCLEditorControlViewFrame') for v in parts.values()):
                hit=L.selection(parts)
                if hit:result.update(line=hit[0],selected=hit[1][:3])
            elif self.brief in (True,'member') and any(v[1].endswith('S7DataBlockEditorPageFrameTableA') for v in parts.values()):
                _,o=L.grid(parts,'xref')
                stride=L.shape(o)[1]
                root=L.CELL.fullmatch(o.accValue[stride+L.field(o,stride,'Caption_Object')] or '')
                if root and root[1]=='1' and result['active']:
                    db,_,name=root[2].partition('.')
                    if db.strip('"')==result['active'][-1]:
                        _,body=L.grid(parts,'db')
                        i,row=L.member_row(body,name)
                        if body.accState[row]&2:result['member']=name
        except ValueError:
            # The editor tab can be visible while its content is still loading.
            result['content_pending']=True

    def _full(self,parts,result):
        send(stage='tree inspect')
        c,o=L.grid(parts,'tree')
        rows=list(L.tree_rows(o))
        filtered=[(i,p) for i,p in rows if L.in_plc(p,self.project,self.plc)]
        if not filtered:raise ValueError('PLC not found in project tree')
        send(stage='tabs inspect')
        result.update(active=self.active(),tree_size=len(rows),
                      visible=[p[-1] for i,p in filtered if not o.accState[i]&L.HIDDEN][:100])
        if any(v[1].endswith('.SCLEditorControlViewFrame') for v in parts.values()):
            send(stage='SCL inspect')
            selected=L.selection(parts)
            if selected:result.update(line=selected[0],selected=selected[1][:3])
        self.guard(False)
        return result

    def switch_view(self,portal):
        parts=self.layout()
        desired='portal' if portal else 'project'
        old=view(parts)
        if old=='unknown':raise ValueError('Wait for the editor to finish loading')
        if old!=desired:
            if portal:
                from windows_mcp import uia
                root=L.pane(parts,'.StatusBarView')
                w=L.one((c for c in L.under(parts,root) if parts[c][2][2]-parts[c][2][0]>60
                         and uia.ControlFromHandle(c).Name=='ViewSwitcher'),'Portal view')
                x,y,r,b=parts[w][2]
                self.click(w,center((x,y,r-x,b-y)))
            else:
                # Portal navigation is an invokable named WinForms control, not
                # a project tree cell. Its position can overlap the other view.
                from windows_mcp import uia
                w,point=view_control(parts)
                control=uia.ControlFromHandle(w)
                invoke=control.GetInvokePattern()
                if (not invoke or control.Name!='ContextNavigator.GoToProjectView.Title'
                        or control.NativeWindowHandle!=w or gui.WindowFromPoint(point)!=w
                        or not control.IsEnabled or control.IsOffscreen):
                    raise ValueError('Project view is not available')
                self.guard()
                send(begin=self.index)
                invoke.Invoke()
            self.sw=None
            self.rows=None
        self.until(lambda:view(self.layout())==desired,'view')
        # Keep consecutive view switches outside WinForms' double-click interval.
        # The same pixel can be occupied by a different view while TIA finishes
        # disposing its previous control tree.
        if old!=desired:
            end=time.monotonic()+max(.50,ctypes.windll.user32.GetDoubleClickTime()/1000)
            while time.monotonic()<end:
                self.guard()
                time.sleep(.04)
        current=self.layout()
        if view(current)!=desired:raise ValueError('Unstable view transition')
        if portal:
            view_control(current)
        else:
            L.pane(current,'.ProjectNavigatorViewFrame')
        return dict(view=desired,changed=old!=desired)

    def tree(self,target):
        c,o=L.grid(self.layout(),'tree')
        self.rows=list(L.tree_rows(o))
        idx,path=L.tree_target(self.rows,self.project,self.plc,target)
        return c,o,idx,path

    def row(self,step):
        target=step.target
        c,o,idx,path=self.tree(target)
        send(stage='row match')
        expected=f'IndentLevel={len(path)};Text={target}'
        state=o.accState[idx]
        if state&L.HIDDEN:raise ValueError('Tree row is not visible')
        if step.op=='open':
            if len(path)<4 or path[2] not in ('程序块','Program blocks','Programmbausteine'):
                raise ValueError('Not a program block in the target PLC')
            name=BLOCK.fullmatch(target)[1]
            wanted=list(path[3:-1])+[name]
            if self.active()==wanted:
                return dict(block=target,editor=wanted,method='already_active')
        if step.op=='expand' and state&512:return dict(expanded=target,changed=False)
        if step.op=='expand' and not state&1024:raise ValueError('Not a closed folder')
        if step.op=='select' and state&2:return dict(selected=target,changed=False)
        # Hit the icon, never the text's inline editing surface.
        height=o.accLocation(idx)[3]
        offset=round((len(path)+.5 if step.op!='expand' else len(path)-.5)*height)
        point=cell(o,idx,expected,offset)
        self.click(c,point,step.op=='open')
        if step.op=='open':
            self.until(lambda:self.active()==wanted,'active block')
            return dict(block=target,editor=wanted,method='double_click')
        self.rows=None
        flag=512 if step.op=='expand' else 2
        self.until(lambda:o.accValue[idx]==expected and o.accState[idx]&flag,'tree state')
        return dict(row=target,changed=True)

    def block_path(self,target):
        # Reuse labels within this request only. Coordinates and editor
        # identity always come from fresh live controls, never this index.
        if getattr(self,'rows',None) is None:
            _,_,_,path=self.tree(target)
        else:
            _,path=L.tree_target(self.rows,self.project,self.plc,target)
        if len(path)<4 or path[2] not in ('程序块','Program blocks','Programmbausteine'):
            raise ValueError('Not a program block in the target PLC')
        return list(path[3:-1])+[BLOCK.fullmatch(target)[1]]

    def tab(self,step):
        wanted=self.block_path(step.target)
        tab=L.one((t for t in L.tabs(self.layout(),self.project,self.plc)
                   if t['path']==wanted and t['enabled']),'visible editor tab')
        if not tab['selected']:
            self.click(tab['hwnd'],center(tab['rect']))
        self.until(lambda:self.active()==wanted,'active tab')
        return dict(editor=wanted,changed=not tab['selected'])

    def reference_pane(self):
        def has_pane():
            return any(v[1].endswith('.XRef.UI.Views.Info.InfoView') for v in self.layout().values())
        if has_pane():return
        parts=self.layout()
        parent=L.pane(parts,'.InspectorFrame.OutputView.Info')
        tab=L.one((c for c in L.under(parts,parent) if 'SysTabControl32' in parts[c][3]),'info tabs')
        button=L.one((e for e in L.children(L.acc(tab))
                      if e.accName[0]=='Tab_Siemens.Automation.XRef.UI.Views.Info.InfoView'
                      and not e.accState[0]&L.HIDDEN),'reference tab')
        self.click(tab,center(button.accLocation(0)))
        self.until(has_pane,'cross references')

    def member(self,step):
        wanted=self.block_path(step.target)
        if self.active()!=wanted:raise ValueError('Open the indicated DB first')
        self.reference_pane()
        c,o=L.grid(self.layout(),'db')
        idx,row=L.member_row(o,step.member)
        val=o.accValue[idx]
        if self.active()!=wanted or not L.CELL.fullmatch(val) or L.CELL.fullmatch(val)[2]!=step.member:
            raise ValueError('DB changed')
        number=o.accName[row].split(':')[0]
        point=cell(o,row,number)
        if not o.accState[row]&2:
            self.click(c,point)
        def selected():
            if not o.accState[row]&2 or o.accValue[idx]!=val:return False
            try:
                _,grid=L.grid(self.layout(),'xref')
                stride=L.shape(grid)[1]
                col=L.field(grid,stride,'Caption_Object')
                name=grid.accValue[stride+col]
            except ValueError:return False
            m=L.CELL.fullmatch(name or '')
            return m and m[2] in (f'"{wanted[-1]}".{step.member}',f'{wanted[-1]}.{step.member}')
        self.until(selected,'member reference root')
        return dict(db=step.target,member=step.member,verified_by='selected_row_and_xref_root')

    def follow(self,step):
        source=self.active()
        if not source:raise ValueError('No active source block')
        wanted=self.block_path(step.target)
        match=BLOCK.fullmatch(step.target)
        c,o=L.grid(self.layout(),'xref')
        idx,value,kind=L.reference(o,self.plc,source[-1],step.member,match[1],match[2],step.access)
        if self.active()!=source:raise ValueError('Reference source changed')
        point=cell(o,idx,value,offset=round(o.accLocation(idx)[3]*2))
        # A refreshed list can reuse the exact link and rectangle in a different row.
        if L.reference(o,self.plc,source[-1],step.member,match[1],match[2],step.access)!=(idx,value,kind):
            raise ValueError('Reference row changed')
        self.click(c,point)
        self.until(lambda:self.active()==wanted,'target editor')
        def landing():
            parts=self.layout()
            if not any(v[1].endswith('.SCLEditorControlViewFrame') for v in parts.values()):return None
            try:
                selected=L.selection(parts)
            except ValueError:
                return None
            if selected and selected[1]==[step.member] and (not step.line or step.line==selected[0]):
                return selected[0]
        line=self.until(landing,'selected SCL member and line')
        self.until(lambda:self.active()==wanted,'editor after jump')
        return dict(block=step.target,member=step.member,access=kind,line=line,verified_by='editor_and_selection')

    def monitor_control(self):
        parts=self.layout()
        if any(v[1].endswith('.SCLEditor.CodePageHierarchy') for v in parts.values()):
            h,controls=scl_toolbar(parts)
            button=controls[STATUS]
            if button.accRole[0] not in (43,44):raise ValueError('Unknown monitoring switch role')
            states={k:o.accState[0] for k,o in controls.items()}
            state=scl_state(states)
            # Keep the exact accessible object. Never send a shortcut or click a neighbour.
            def enable():
                if state is not False or button.accName[0]!=STATUS or button.accState[0]!=states[STATUS]:
                    raise ValueError('SCL monitoring switch changed')
                button.accDoDefaultAction(0)
            self.monitor_detail=dict(control=STATUS,states={k.split('_ICO_')[0]:v for k,v in states.items()})
            return (h,STATUS),state,enable
        # TIA exposes the Program Status toolbar through Windows UI Automation.
        # Only a named toggle with a readable state may receive an action.
        from windows_mcp import uia
        from windows_mcp.uia.core import CreatePropertyCondition
        from windows_mcp.uia.enums import ControlType,PropertyId,PatternId
        root=uia.ControlFromHandle(self.h)
        bars=root.FindAll(4,CreatePropertyCondition(PropertyId.ControlTypeProperty,ControlType.ToolBarControl))
        hits=[]
        labels={'启用/禁用监视','启用/禁用监控','监视开/关','监视开关','monitoringon/off','monitoron/off','beobachtenein/aus'}
        def label(s):
            return re.sub(r'\s+','',re.split(r'[\r\n\t]|\s*[(（](?:ctrl|shift|f\d)',s or '',flags=re.I)[0]).casefold()
        for bar in bars:
            if bar.ProcessId!=self.pid or bar.IsOffscreen or not bar.IsEnabled:continue
            for ctrl in bar.GetChildren():
                if ctrl.ControlType not in (ControlType.ButtonControl,ControlType.CheckBoxControl):continue
                if label(ctrl.Name) not in labels and label(ctrl.HelpText) not in labels:continue
                if ctrl.ProcessId!=self.pid or not ctrl.IsEnabled or ctrl.IsOffscreen:continue
                hits.append(ctrl)
        ctrl=L.one(hits,'Monitoring on/off toolbar button')
        identity=tuple(ctrl.GetRuntimeId() or [])
        if not identity:raise ValueError('Monitor control identity unavailable')
        toggle=ctrl.GetPattern(PatternId.TogglePattern)
        if toggle:
            state=toggle.ToggleState
            if state not in (0,1):raise ValueError('Unknown monitoring toggle state')
            return identity,bool(state),lambda:toggle.Toggle(0)
        legacy=ctrl.GetLegacyIAccessiblePattern()
        if not legacy or legacy.Role!=44 or legacy.State & (L.HIDDEN|32):
            raise ValueError('No readable monitoring switch')
        return identity,bool(legacy.State & 16),lambda:legacy.DoDefaultAction(0)

    def monitor(self,step):
        if not self.scope:raise ValueError('No active monitoring authorization')
        self.rows=None
        wanted=self.block_path(step.target)
        self.monitor_detail=None
        def check():
            self.guard()
            if not gui.IsWindowEnabled(self.h) or self.active()!=wanted:raise ValueError('Active program block changed')
            s=json.loads(Path(self.scope).read_text('utf8'))
            target=s.get('target') or {}
            if ((target.get('label') and (step.target!=target['label'] or wanted[:-1]!=target['folders']))
                    or (target.get('code') and BLOCK.fullmatch(step.target)[2]!=target['code'])):
                raise ValueError('Monitoring target changed')
            if (not s['monitor'] or s['state']!='Online' or s['pid']!=self.pid or s['plc']!=self.plc
                    or Path(s['path'])!=Path(self.path) or time.time_ns()//1000000>=s['until']):
                raise ValueError('Monitoring authorization expired or changed')
            self.guard()
        check()
        def read_ready():
            check()
            try:sample=self.monitor_control()
            except ValueError as exc:
                if str(exc)=='SCL monitoring switch: expected one match, found 0':return None
                raise
            return sample if sample[1] is not None else None
        ident,on,invoke=self.until(read_ready,'monitoring switch state')
        before=self.monitor_detail
        check()
        if not on:
            # Re-read before input; the command toggles, it is not an idempotent setter.
            again,now,invoke=self.monitor_control()
            if again!=ident or now is not False:raise ValueError('Monitoring switch changed before input')
            check()
            send(begin=self.index)
            invoke()
        count=0
        def active_monitor():
            nonlocal count
            check()
            current,state,_=self.monitor_control()
            if current!=ident:raise ValueError('Monitoring control replaced')
            check()
            count=count+1 if state else 0
            return count>=2
        self.until(active_monitor,'program monitoring')
        return dict(block=step.target,editor=wanted,monitoring=True,changed=not on,
                    before=before,after=self.monitor_detail,
                    verified_by='active_block_and_two_scl_reads' if self.monitor_detail else 'active_block_and_two_toggle_reads')

    def run(self,steps):
        if not steps:return self.inspect()
        self.guard()
        for i,step in enumerate(steps):
            self.index=i
            start=time.monotonic()
            send(stage=step.op)
            self.guard()
            if step.op in ('portal','project'):result=self.switch_view(step.op=='portal')
            elif step.op in ('open','expand','select'):result=self.row(step)
            elif step.op=='tab':result=self.tab(step)
            elif step.op=='member':result=self.member(step)
            elif step.op=='monitor':result=self.monitor(step)
            else:result=self.follow(step)
            self.guard()
            send(step=dict(op=step.op,ms=round((time.monotonic()-start)*1000,1),**result))
        return dict(pid=self.pid,plc=self.plc)


if __name__=='__main__':
    L.init_accessibility()
    for line in sys.stdin:
        nav=None
        try:
            req=json.loads(line)
            steps=[Jump.model_validate(x) for x in req['steps']]
            send(stage='validate')
            nav=Navigator(req)
            try:
                result=nav.run(steps)
            finally:
                nav.event.Close()
            send(**result)
        except Exception as ex:
            send(error=type(ex).__name__+': '+str(ex)[:160],monitor_detail=getattr(nav,'monitor_detail',None))
        finally:nav=None
