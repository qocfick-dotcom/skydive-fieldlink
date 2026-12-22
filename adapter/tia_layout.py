"""Named WinForms panes and MSAA cells, resolved only inside one verified TIA project."""
import ctypes
import re
import win32gui as gui
import win32process as proc

CELL = re.compile(r'IndentLevel=(\d{1,3});Text=([^\r\n]{0,400})')
HIDDEN = 0x8000 | 0x10000 | 0x20000000 | 1  # invisible, offscreen, protected, unavailable


def one(items, label):
    items = list(items)
    if len(items)!=1:
        raise ValueError(f'{label}: expected one match, found {len(items)}')
    return items[0]


def layout(h,pid):
    parts = {}
    def child(c, _):
        if not gui.IsWindowVisible(c) or proc.GetWindowThreadProcessId(c)[1] != pid:
            return
        box = gui.GetWindowRect(c)
        if box[2] > box[0] and box[3] > box[1]:
            parts[c] = (gui.GetParent(c),gui.GetWindowText(c),box,gui.GetClassName(c))
    gui.EnumChildWindows(h,child,None)
    return parts


def pane(parts, suffix):
    return one((c for c,(_,title,_,_) in parts.items() if title.endswith(suffix)),suffix)


def under(parts,parent):
    return [c for c in parts if gui.IsChild(parent,c)]


def init_accessibility():
    global IA
    from comtypes.client import GetModule
    IA=GetModule('oleacc.dll').IAccessible


def acc(c):
    obj=ctypes.POINTER(IA)()
    # Request the control's own OBJID_CLIENT. Avoid a blocking fallback to a
    # generic proxy for grids which do not publish a native UIA provider.
    result=ctypes.c_ssize_t()
    if not ctypes.windll.user32.SendMessageTimeoutW(
            ctypes.c_void_p(c),0x003D,0,-4,2,900,ctypes.byref(result)) or not result.value:
        raise ValueError('Control unavailable or busy')
    hr=ctypes.windll.oleacc.ObjectFromLresult(
        result,ctypes.byref(IA._iid_),0,ctypes.byref(obj))
    if hr or not obj:
        raise ValueError('No accessible object')
    return obj


def children(o):
    from comtypes.automation import VARIANT
    n=o.accChildCount
    if n<0 or n>256:raise ValueError('Unbounded accessible collection')
    if not n:return []
    items=(VARIANT*n)()
    got=ctypes.c_long()
    if ctypes.windll.oleacc.AccessibleChildren(o,0,n,items,ctypes.byref(got)) or got.value!=n:
        raise ValueError('Incomplete collection')
    return [v.value.QueryInterface(IA) for v in items if not isinstance(v.value,int)]


def named(parts,parent,name):
    matches=[]
    for c in under(parts,parent):
        box=parts[c][2]
        if box[2]-box[0]<42:continue
        if name=='ProjectNavigationTree' and not any(
                v[0]==c and v[2]==box for v in parts.values()):continue
        if name=='WindowSwitcher' and box[2]-box[0]<150:continue
        o=acc(c)
        if o.accName[0]==name:
            matches.append((c,o))
    return one(matches,name)


def switcher(parts):
    return named(parts,pane(parts,'.StatusBarView'),'WindowSwitcher')


def tabs(parts,project,plc):
    w,o=switcher(parts)
    result=[]
    for ch in children(o):
        name=ch.accName[0] or ''
        path=name.split('\\')
        if len(path)>=4 and path[:2]==[project,plc] and 'ProgramBlocks' in path[2]:
            state=ch.accState[0]
            result.append(dict(path=path[3:],selected=bool(state&2),enabled=not state&HIDDEN,
                               rect=ch.accLocation(0),hwnd=w))
    return result


def grid(parts,kind):
    if kind=='tree':
        return named(parts,pane(parts,'.ProjectNavigatorViewFrame'),'ProjectNavigationTree')
    parent=pane(parts, 'S7DataBlockEditorPageFrameTableA' if kind=='db' else '.XRef.UI.Views.Info.InfoView')
    # Use the Grid control that owns BOTH the body and the header. The body
    # alone exposes a dummy 0:0 accessible object, even for a populated grid.
    found=[]
    for c in under(parts,parent):
        l,t,r,b=parts[c][2]
        if b-t<50 or r-l<200 or not any(v[0]==c for v in parts.values()):continue
        if sum(1 for v in parts.values() if v[0]==c)<3:continue
        o=acc(c)
        if o.accName[0]=='Grid-Control' and o.accValue[0]!='0:0':
            found.append((c,o))
    return one(found,kind+' table')


def shape(o):
    count,cols=map(int,o.accValue[0].split(':'))
    if not (0<count<=10000 and 1<=cols<=80):
        raise ValueError('Unexpected grid dimensions')
    return count,cols+1


def field(o,stride,header):
    return one((i for i in range(2,stride+1) if o.accName[i]=='ColumnHeaderRow0:'+header),header)


def tree_rows(o):
    count,stride=shape(o)
    if count>650:raise ValueError('Collapse unrelated folders to inspect this tree')
    chain={}
    for i in range(1,count+1):
        idx=i*stride+2
        m=CELL.fullmatch(o.accValue[idx] or '')
        if not m:raise ValueError('Incomplete tree hierarchy')
        depth=int(m[1])
        if not depth or (depth!=1 and depth-1 not in chain):
            raise ValueError('Unresolved tree parent')
        chain={k:v for k,v in chain.items() if k<depth}
        chain[depth]=m[2]
        yield idx,tuple(chain.values())


def in_plc(path,project,plc):
    return (len(path)>=2 and path[0]==project and
            (path[1]==plc or path[1].startswith(plc+' [')))


def tree_target(rows,project,plc,target):
    return one(((idx,path) for idx,path in rows if path[-1]==target and
                in_plc(path,project,plc)),target)

TAG_FOLDERS=('PLC 变量','PLC变量','PLC tags','PLC-Variablen')
def tag_name(label):
    # TIA V20 decorates PLC tag tables with their current row count.
    return re.sub(r'[\s\u00a0]*\[[0-9]{1,8}\]\Z','',label)

def tag_target(rows,project,plc,target):
    return one(((idx,path) for idx,path in rows if len(path)>=4 and
                path[2] in TAG_FOLDERS and in_plc(path,project,plc) and
                tag_name(path[-1])==target),target)


NETWORK_CAPTION='Siemens.Simatic.Hwcn.Application:Siemens.Simatic.HwConfiguration.Application.UserInterface.Basics.Common.Resources:EditorCaption'


def network_page(parts):
    editors=[h for h,v in parts.items() if v[1].endswith('.HwConfiguration.Application.MainEditor')]
    pages=[h for h,v in parts.items() if v[1].endswith('.HwConfiguration.Application.NetEditorPage')]
    if len(editors)==len(pages)==1 and gui.IsChild(editors[0],pages[0]):
        return pages[0]


def network_summary(parts,plc):
    """Cross-check the current network canvas against the visible overview. No Openness rescan."""
    page=network_page(parts)
    if not page:raise ValueError('No active network page')
    _,canvas=named(parts,page,'Net')
    devices={};subnets=[]
    for obj in children(canvas):
        name=obj.accName[0] or ''
        if not name.startswith(('Device_{','SubnetGraph_{')):continue
        kind=name.split('_',1)[0]
        description=obj.accDescription[0] or ''
        if not description.startswith('#AD.HWCN:'+kind+';'):raise ValueError('Ambiguous network object')
        fields=dict(re.findall(r';\s*(\w+)=([^;]+)',description))
        label=fields.get('InstanceName','')
        if not re.fullmatch(r'[\w ./()+\-]{1,80}',label):raise ValueError('Invalid network name')
        if kind=='SubnetGraph':
            subnets.append(label)
        else:
            if label in devices:raise ValueError('Duplicate device')
            devices[label]=fields.get('DisplayedTypeName','')
    if plc not in devices or len(subnets)!=len(set(subnets)):raise ValueError('Unverified network')
    overview=pane(parts,': NetOverviewTable')
    if not gui.IsChild(page,overview):raise ValueError('Wrong network overview')
    host,_=named(parts,overview,'ViewID_Siemens.Simatic.HwConfiguration.NetViewTableId')
    grid=one((acc(h) for h,v in parts.items() if v[0]==host and v[2][3]-v[2][1]>40),'network overview')
    if grid.accName[0]!='Grid-Control':raise ValueError('Unexpected network grid')
    count,stride=shape(grid)
    if count>512:raise ValueError('Network overview too large')
    col=field(grid,stride,'HierarchyLabel')
    labels=[]
    for i in range(1,count+1):
        m=CELL.fullmatch(grid.accValue[i*stride+col] or '')
        if not m:raise ValueError('Incomplete overview')
        if m[1]=='1':labels.append(m[2])
    if len(labels)!=len(devices) or set(labels)!=set(devices) or shape(grid)!=(count,stride):
        raise ValueError('Network diagram and device list disagree')
    return dict(devices=labels,subnets=subnets,cpu=devices[plc])


def member_row(o,member):
    count,stride=shape(o)
    col=field(o,stride,'Name')
    if count>1200:raise ValueError('DB too large for bounded lookup')
    matches=[]
    for r in range(1,count+1):
        i=r*stride+col
        val=o.accValue[i] or ''
        m=CELL.fullmatch(val)
        if m and m[2]==member:
            header=r*stride+1
            if o.accName[header]!=f'{r}:RowHeaderColumn':raise ValueError('Row header changed')
            matches.append((i,header))
    return one(matches,member)


def reference(o,plc,source,member,target,number,access):
    count,stride=shape(o)
    if count>350:raise ValueError('Narrow references in the inspector')
    cols={s:field(o,stride,'Caption_'+s) for s in ('Object','ReferenceLocation','Device','Address','Access')}
    parent=owner=False
    hits=[]
    for n in range(1,count+1):
        base=n*stride
        def value(key):
            return o.accValue[base+cols[key]] or ''
        m=CELL.fullmatch(value('Object'))
        if not m:raise ValueError('Unknown reference hierarchy')
        if m[1]=='1':
            owner=False
            parent=(m[2] in (f'"{source}".{member}',f'{source}.{member}') and value('Device')==plc)
        elif m[1]=='2':
            owner=(parent and m[2]==target and value('Address')=='%'+number and value('Device')==plc)
        elif m[1]=='3' and owner:
            kind={'读取':'read','读':'read','写入':'write','写':'write','Read':'read','Write':'write'}.get(value('Access'))
            link=value('ReferenceLocation')
            if kind and access in ('either',kind) and link.startswith('@'+target+' ') and '▶' in link:
                hits.append((base+cols['ReferenceLocation'],link,kind))
    return one(hits,'cross reference')


def scl_area(parts):
    parent=pane(parts,'.SCLEditorControlViewFrame')
    candidates=[]
    for c in under(parts,parent):
        x,y,r,b=parts[c][2]
        if b-y<100 or r-x<120:continue
        o=acc(c)
        if o.accName[0]=='HostElement':candidates.append((c,o))
    handle,host=one(candidates,'SCL host')
    logic=host.accChild[1].QueryInterface(IA).accChild[1].QueryInterface(IA)
    if logic.accName[0]!='SectionLogicControl':raise ValueError('Unsupported SCL editor')
    area=one((c for c in children(logic) if c.accName[0]=='TextArea'),'code area')
    return handle,host,area

def selection(parts):
    _,_,area=scl_area(parts)
    selected=area.accSelection
    if not selected:return None
    row=selected.QueryInterface(IA)
    m=re.fullmatch(r'SCLLine (\d+)',row.accName[0] or '')
    if not m:return None
    tokens=[x.accValue[0] for x in children(row) if x.accState[0]&2]
    return (int(m[1])+1,tokens)
