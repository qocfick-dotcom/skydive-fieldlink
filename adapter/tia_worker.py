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
from tia_navigation import BLOCK, Jump, TABLE_VIEW_SECONDS, BLOCK_READ_SECONDS, waiting_for_table_view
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
        self.editor_only=req.get('editor_only') is True
        self.confirmation=None
        self.opened=None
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

    def until(self,read,why,*,end=None):
        until=min(self.deadline,time.monotonic()+6 if end is None else end)
        while True:
            self.guard()
            try:
                value=read()
            except COMError as exc:
                # RPC_E_SERVERCALL_RETRYLATER is a transient read failure while
                # the editor swaps panes. Never run an input in this loop.
                if exc.hresult!=-2147417846:raise
                value=None
            if end is not None and time.monotonic()>=until:
                if why=='active block':raise TimeoutError('已请求打开程序块，未在时限内核实当前编辑器')
                raise TimeoutError('设备和网络编辑器回读超时' if why=='network editor' else '博途项目视图切换超时，未点击变量表或网络节点')
            if value:return value
            if time.monotonic()>=until:raise TimeoutError('Unverified '+why)
            time.sleep(.035)

    def wait_block(self,wanted):
        # Only after the one double-click. Avoid a synchronous MSAA call on
        # an unresponsive UI thread while TIA is building the document.
        send(stage='block_readback')
        def read():
            response=ctypes.c_ssize_t()
            if not ctypes.windll.user32.SendMessageTimeoutW(ctypes.c_void_p(self.h),wc.WM_NULL,
                    0,0,2,110,ctypes.byref(response)):
                return False
            try:return self.active()==wanted
            except ValueError as exc:
                if str(exc) not in ('Control unavailable or busy','No accessible object',
                        'WindowSwitcher: expected one match, found 0','.StatusBarView: expected one match, found 0'):raise
                self.sw=None
                return False
        self.until(read,'active block',end=time.monotonic()+BLOCK_READ_SECONDS)

    def selected_document(self):
        if self.sw is None or not gui.IsChild(self.h,self.sw[0]) or not gui.IsWindowVisible(self.sw[0]):
            self.sw=L.switcher(self.layout())
        s=self.sw[1].accSelection
        if not s or isinstance(s,int):return []
        item=s.QueryInterface(L.IA)
        path=(item.accName[0] or '').split('\\')
        return path if item.accState[0]&2 else []

    def selected_path(self):
        path=self.selected_document()
        if len(path)<4 or path[:2]!=[self.project,self.plc]:
            return []
        return path[2:]

    def active(self):
        path=self.selected_path()
        return path[1:] if path and 'ProgramBlocks' in path[0] else []

    def active_table(self):
        path=self.selected_path()
        if not path:return []
        # The V20 switcher uses a resource ID for the PLC tags folder even
        # when the corresponding tree row is localized as 'PLC 变量'.
        tag_folder='Siemens.Automation.DomainServices:Siemens.Automation.DomainModel.FolderData:$this.ControllerTagsFolder.DefaultInstanceName'
        group=re.sub(r'[\W_]','',path[0]).casefold()
        if not (path[0]==tag_folder or group in ('plc变量','plctags','plcvariablen','tagtables','plctagtables','plctagtable',
                         'plcvariables','plctagtablefolder','plctaggroups','plctagsfolder')
                or re.search(r'plc(?:tags|tagtables)(?:folder|group)?$',group)):return []
        return [*path[1:-1],L.tag_name(path[-1])]

    def network_active(self):
        # V20 uses the same HWCN caption for the hardware and network tabs.
        # Require the visible network page inside that editor, not a selected row.
        if self.selected_document()!=[self.project,L.NETWORK_CAPTION]:return False
        return L.network_page(self.layout()) is not None

    def network(self):
        if self.network_active():
            return dict(method='already_active',verified_by='network_editor')
        c,tree=L.grid(self.layout(),'tree')
        rows=list(L.tree_rows(tree))
        if not any(L.in_plc(p,self.project,self.plc) for _,p in rows):
            raise ValueError('PLC not found in project tree')
        idx=L.one((i for i,p in rows if p==(self.project,'设备和网络')),'project network node')
        height=tree.accLocation(idx)[3]
        point=cell(tree,idx,'IndentLevel=2;Text=设备和网络',round(2.5*height))
        self.click(c,point,True)
        self.sw=None
        self.until(self.network_active,'network editor',end=time.monotonic()+TABLE_VIEW_SECONDS)
        return dict(method='double_click',verified_by='network_editor')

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
        if not self.editor_only:return self._full(parts,result)
        # TIA can be painting the new editor when MSAA first asks for the
        # project tree. Only re-read, within this same inspection and lease.
        limit=min(self.deadline,time.monotonic()+3.5)
        for attempt in range(3):
            try:
                data=self.confirm_open(parts,result) or self._full(parts,dict(result))
                if attempt:data['read_waits']=attempt
                return data
            except (ValueError,COMError) as exc:
                transient=(exc.hresult==-2147417846 if isinstance(exc,COMError) else
                           str(exc) in ('Control unavailable or busy','No accessible object'))
                if not transient or attempt==2 or time.monotonic()>=limit:raise
            time.sleep(.09*(attempt+1))
            self.guard(False)
            if win32api.GetLastInputInfo()!=self.input_at:raise ValueError('User input')
            self.sw=None
            parts=self.layout()
            if view(parts)!=result['view'] or time.monotonic()>=limit:
                raise ValueError('Editor changed or observation expired')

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

    def remember_open(self,c,o,path):
        # Only hints for the next read. No coordinates or COM objects survive this call.
        if not getattr(self,'scope',None) or not self.rows:return
        numbers=[]
        for depth in range(1,len(path)+1):
            ids=[i for i,p in self.rows if p==path[:depth]]
            if len(ids)!=1:return
            numbers.append(ids[0])
        self.opened=(self.ident,self.path,self.plc,c,o.accValue[0],tuple(path),tuple(numbers))

    def confirm_open(self,parts,result):
        # Same worker, next read only. Re-read each live row in the exact chain,
        # then independently verify the complete active-document path.
        hint=getattr(self,'confirmation',None)
        if not hint or result['view']!='project':return
        end,data=hint
        ident,path,plc,grid,stamp,chain,indices=data
        if (time.monotonic()>end or (self.ident,self.path,self.plc)!=(ident,path,plc)
                or len(chain)!=len(indices) or len(chain)<4 or not L.in_plc(chain,self.project,plc)
                or chain[2] not in ('程序块','Program blocks','Programmbausteine')):return
        m=BLOCK.fullmatch(chain[-1])
        if not m:return
        expected=[*chain[3:-1],m[1]]
        c,o=L.grid(parts,'tree')
        if c!=grid or not stamp or o.accValue[0]!=stamp:return
        for depth,(idx,label) in enumerate(zip(indices,chain),1):
            if o.accValue[idx]!=f'IndentLevel={depth};Text={label}':return
        self.sw=None
        if self.active()!=expected or o.accValue[0]!=stamp:return
        self.guard(False)
        if time.monotonic()>end:return
        if win32api.GetLastInputInfo()!=self.input_at:raise ValueError('User input')
        if gui.GetForegroundWindow()!=self.h or gui.IsIconic(self.h):return
        return dict(result,foreground=True,active=expected,active_table=[],network_active=False,
                    block_paths=[list(chain[3:])],editor_only=True,checked_path=True)

    def _full(self,parts,result):
        send(stage='tree inspect')
        c,o=L.grid(parts,'tree')
        rows=list(L.tree_rows(o))
        filtered=[(i,p) for i,p in rows if L.in_plc(p,self.project,self.plc)]
        if not filtered:raise ValueError('PLC not found in project tree')
        send(stage='tabs inspect')
        # The switcher only exposes the symbolic path. Pair it with the actual
        # numbered label from this project's PLC tree, including scrolled rows.
        result['block_paths']=[list(p[3:]) for _,p in filtered if len(p)>=4
                               and p[2] in ('程序块','Program blocks','Programmbausteine')
                               and BLOCK.fullmatch(p[-1])]
        result.update(active=self.active(),active_table=self.active_table(),network_active=self.network_active(),tree_size=len(rows))
        if not self.editor_only:result['visible']=[p[-1] for i,p in filtered if not o.accState[i]&L.HIDDEN][:100]
        else:result['editor_only']=True
        if result['network_active']:
            try:result['network_summary']=L.network_summary(parts,self.plc)
            except (COMError,ValueError,OSError):
                # Hidden, filtered or incomplete overview. Never infer the inventory.
                result['network_summary']=None
            if not self.network_active():raise ValueError('Network editor changed during observation')
        if not self.editor_only and any(v[1].endswith('.SCLEditorControlViewFrame') for v in parts.values()):
            send(stage='SCL inspect')
            selected=L.selection(parts)
            if selected:result.update(line=selected[0],selected=selected[1][:3])
        self.guard(False)
        # Window ownership may change while the tree and editor were being read.
        result['foreground']=gui.GetForegroundWindow()==self.h and not gui.IsIconic(self.h)
        return result

    def switch_view(self,portal,*,table_view=False):
        parts=self.layout()
        view_end=None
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
                if table_view:
                    view_end=time.monotonic()+TABLE_VIEW_SECONDS
                send(begin=self.index)
                invoke.Invoke()
            self.sw=None
            self.rows=None
        self.until(lambda:view(self.layout())==desired,'view',end=view_end)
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

    def tree(self,target,*,table=False):
        c,o=L.grid(self.layout(),'tree')
        self.rows=list(L.tree_rows(o))
        find=L.tag_target if table else L.tree_target
        idx,path=find(self.rows,self.project,self.plc,target)
        return c,o,idx,path

    def offline_view(self):
        self.guard()
        if not self.scope:raise ValueError('No offline navigation scope')
        bound=json.loads(Path(self.scope).read_text('utf8'))
        if (bound['state']!='Offline' or bound.get('monitor') or bound['pid']!=self.pid
                or bound['plc']!=self.plc or Path(bound['path'])!=Path(self.path)
                or time.time_ns()//1000000>=bound['until']):
            raise ValueError('Offline navigation scope changed')

    def visible_row(self,c,o,idx,path):
        """Only move a unique, off-screen row in this verified offline project tree."""
        rows=tuple(self.rows)
        offscreen=0x10000
        if not self.scope or o.accState[idx]&L.HIDDEN!=offscreen:
            raise ValueError('Tree row is not visible')
        valid=self.offline_view
        def middle():
            x,y,r,b=gui.GetWindowRect(c)
            point=(x+(r-x)//3,(y+b)//2)
            cell_id=o.accHitTest(*point)
            if type(cell_id)!=int or cell_id not in positions:raise ValueError('Unverified project tree viewport')
            return positions[cell_id],point
        positions={item:i for i,(item,_) in enumerate(rows)}
        shape=o.accValue[0]
        wanted=positions[idx]
        direction=0
        limit=min(self.deadline,time.monotonic()+6)
        for _ in range(20):
            valid()
            old,point=middle()
            toward=1 if wanted>old else -1
            if direction and direction!=toward:raise ValueError('Project tree moved past target')
            direction=toward
            child=gui.WindowFromPoint(point)
            if (not child or not gui.IsChild(self.h,c) or not (child==c or gui.IsChild(c,child))
                    or win32process.GetWindowThreadProcessId(child)[1]!=self.pid
                    or not gui.IsWindowEnabled(child) or not gui.IsWindowVisible(child)
                    or o.accState[idx]&L.HIDDEN!=offscreen or time.monotonic()>=limit
                    or o.accValue[0]!=shape or o.accValue[idx]!=f'IndentLevel={len(path)};Text={path[-1]}'):
                raise ValueError('Unverified project tree surface')
            # The body owns the vertical scrollbar. Wheel events can depend on
            # cursor/focus in a different pane even while the tree is visible.
            if (not gui.GetWindowLong(child,wc.GWL_STYLE)&wc.WS_VSCROLL
                    or (child!=c and gui.GetParent(child)!=c)
                    or not gui.GetClassName(child).startswith('WindowsForms10.Window.')):
                raise ValueError('Unverified project tree scroll control')
            valid()
            if gui.WindowFromPoint(point)!=child:raise ValueError('Project tree covered')
            send(stage='tree viewport')
            send(begin=self.index)
            # One page at a time. Do not send another input without a measured
            # advance of this same tree and a fresh check of the target.
            action=wc.SB_PAGEUP if direction<0 else wc.SB_PAGEDOWN
            gui.PostMessage(child,wc.WM_VSCROLL,action,0)
            # A sleeping TIA grid can publish the new MSAA viewport late.
            # Re-read the provider only. A pending scroll must never be repeated.
            until=min(limit,time.monotonic()+2.4)
            refresh=time.monotonic()+.32
            while True:
                time.sleep(.035)
                valid()
                if time.monotonic()>=refresh:
                    found,grid=L.grid(self.layout(),'tree')
                    if found!=c or grid.accValue[0]!=shape or grid.accValue[idx]!=f'IndentLevel={len(path)};Text={path[-1]}':
                        raise ValueError('Project tree changed while scrolling')
                    o=grid
                    refresh=time.monotonic()+.45
                new,pos=middle()
                if pos!=point or (new-old)*direction<0:raise ValueError('Unexpected project tree movement')
                if new!=old:break
                if time.monotonic()>=until:raise ValueError('No verified project tree movement')
            if o.accState[idx]&L.HIDDEN==offscreen:continue
            valid()
            found,grid=L.grid(self.layout(),'tree')
            if (found!=c or tuple(L.tree_rows(grid))!=rows or grid.accState[idx]&L.HIDDEN
                    or grid.accValue[idx]!=f'IndentLevel={len(path)};Text={path[-1]}'):
                raise ValueError('Project tree target changed during scroll')
            return grid
        raise ValueError('Project tree viewport limit')

    def expanded_ancestor(self,target):
        # A fresh lookup may already have resolved later ancestors in the
        # same plan. Only skip work for an unchanged, expanded node. Never
        # derive an input or a coordinate from cached rows.
        if not self.rows or not getattr(self,'tree_stamp',None):return False
        matches=[(i,p) for i,p in self.rows if p[-1]==target and L.in_plc(p,self.project,self.plc)]
        if len(matches)!=1:return False
        idx,path=matches[0]
        c,o=L.grid(self.layout(),'tree')
        if (c,o.accValue[0])!=self.tree_stamp:return False
        for depth in range(1,len(path)+1):
            ids=[i for i,p in self.rows if p==path[:depth]]
            if len(ids)!=1:return False
            if o.accValue[ids[0]]!=f'IndentLevel={depth};Text={path[depth-1]}':return False
        state=o.accState[idx]
        return bool(state&512 and state&L.HIDDEN in (0,0x10000))

    def row(self,step):
        target=step.target
        if step.op=='expand' and self.expanded_ancestor(target):
            return dict(expanded=target,changed=False,reused_row=True)
        # Children of a newly expanded folder can appear after the expanded
        # state flag. Poll the tree only, never repeat an input.
        def lookup():
            try:return self.tree(target,table=True) if step.op=='tag_table' else self.tree(target)
            except ValueError as exc:
                if self.index and str(exc)==target+': expected one match, found 0':return None
                raise
        try:c,o,idx,path=self.until(lookup,'tree row')
        except TimeoutError as exc:
            if step.op=='tag_table' and str(exc)=='Unverified tree row':
                raise ValueError('Tag table absent before input') from exc
            raise
        send(stage='row match')
        self.tree_stamp=(c,o.accValue[0]) if step.op=='expand' else None
        expected=f'IndentLevel={len(path)};Text={path[-1]}'
        state=o.accState[idx]
        if state&L.HIDDEN==0x10000 and step.op in ('expand','open','tag_table'):
            if step.op=='expand' and state&512 and o.accValue[idx]==expected:
                return dict(expanded=target,changed=False)
            o=self.visible_row(c,o,idx,path)
            state=o.accState[idx]
        if state&L.HIDDEN:raise ValueError('Tree row is not visible')
        if step.op=='tag_table':
            if len(path)<4 or path[2] not in L.TAG_FOLDERS or L.tag_name(path[-1])!=target:
                raise ValueError('Not a PLC tag table in the target PLC')
            wanted=[*path[3:-1],target]
            if self.active_table()==wanted:
                return dict(table=target,editor=wanted,method='already_active',verified_by='active_table_path')
        if step.op=='open':
            if len(path)<4 or path[2] not in ('程序块','Program blocks','Programmbausteine'):
                raise ValueError('Not a program block in the target PLC')
            name=BLOCK.fullmatch(target)[1]
            self.remember_open(c,o,path)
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
        self.click(c,point,step.op in ('open','tag_table'))
        if step.op=='tag_table':
            self.until(lambda:self.active_table()==wanted,'active PLC tag table')
            return dict(table=target,editor=wanted,method='double_click',verified_by='active_table_path')
        if step.op=='open':
            self.wait_block(wanted)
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

    def viewport(self,step):
        """Move only the verified active SCL viewport. Never move the caret."""
        self.offline_view()
        wanted=self.block_path(step.target)
        if step.position not in ('start','end'):raise ValueError('Invalid viewport')
        def observe():
            self.offline_view()
            if self.active()!=wanted:raise ValueError('Active program changed')
            c,host,area=L.scl_area(self.layout())
            count=area.accChildCount
            if not 0<count<=100000:raise ValueError('Unverified SCL row count')
            index=1 if step.position=='start' else count
            row=area.accChild[index].QueryInterface(L.IA)
            if row.accName[0]!='SCLLine '+str(index-1):raise ValueError('Unverified SCL line')
            _,y,_,height=row.accLocation(0)
            _,top=gui.ClientToScreen(c,(0,0))
            _,_,width,size=gui.GetClientRect(c)
            point=gui.ClientToScreen(c,(width//2,size//2))
            if (not gui.IsChild(self.h,c) or win32process.GetWindowThreadProcessId(c)[1]!=self.pid
                    or not gui.IsWindowVisible(c) or not gui.IsWindowEnabled(c)
                    or gui.WindowFromPoint(point)!=c or not gui.GetClassName(c).startswith('WindowsForms10.Window.')):
                raise ValueError('Unverified SCL surface')
            visible=not row.accState[0]&L.HIDDEN and height>0 and top<=y and y+height<=top+size
            if not visible:
                bars=[v for v in L.children(host) if v.accRole[0]==3 and v.accName[0]=='Vertical' and not v.accState[0]&L.HIDDEN]
                if len(bars)!=1 or not gui.GetWindowLong(c,wc.GWL_STYLE)&wc.WS_VSCROLL:
                    raise ValueError('No verified SCL vertical scrollbar')
            return (c,count,index,point),visible
        origin,visible=observe()
        if not visible:
            self.offline_view()
            if gui.WindowFromPoint(origin[3])!=origin[0] or self.active()!=wanted:
                raise ValueError('SCL control changed')
            self.offline_view()
            send(begin=self.index)
            gui.PostMessage(origin[0],wc.WM_VSCROLL,wc.SB_BOTTOM if step.position=='end' else wc.SB_TOP,0)
        def reached():
            current,seen=observe()
            if current!=origin:raise ValueError('SCL document changed')
            return seen
        self.until(reached,'SCL viewport')
        self.offline_view()
        return dict(block=step.target,editor=wanted,position=step.position,line=origin[2],
                    changed=not visible,verified_by='active_scl_line_visible')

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
            if step.op in ('portal','project'):
                result=self.switch_view(step.op=='portal',table_view=waiting_for_table_view(steps,step.op,i))
            elif step.op in ('open','expand','select','tag_table'):result=self.row(step)
            elif step.op=='network':result=self.network()
            elif step.op=='tab':result=self.tab(step)
            elif step.op=='viewport':result=self.viewport(step)
            elif step.op=='member':result=self.member(step)
            elif step.op=='monitor':result=self.monitor(step)
            else:result=self.follow(step)
            self.guard()
            send(step=dict(op=step.op,ms=round((time.monotonic()-start)*1000,1),**result))
        return dict(pid=self.pid,plc=self.plc)


if __name__=='__main__':
    L.init_accessibility()
    next_check=None
    for line in sys.stdin:
        previous,next_check=next_check,None
        nav=None
        try:
            req=json.loads(line)
            steps=[Jump.model_validate(x) for x in req['steps']]
            send(stage='validate')
            nav=Navigator(req)
            try:
                if not steps and nav.editor_only:nav.confirmation=previous
                result=nav.run(steps)
                if steps and steps[-1].op=='open' and nav.opened:
                    next_check=(time.monotonic()+4,nav.opened)
            finally:
                nav.event.Close()
            send(**result)
        except Exception as ex:
            send(error=type(ex).__name__+': '+str(ex)[:160],monitor_detail=getattr(nav,'monitor_detail',None))
        finally:nav=None
