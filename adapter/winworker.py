"""One read-only Windows-MCP UIA worker. No shell, input or screen capture."""
import json,sys,time,os,ctypes,re
os.environ['ANONYMIZED_TELEMETRY']='false'
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
from windows_mcp import uia
import win32gui,win32process
def keyboard(req,h,pid):
    # Read just the active control in the requested main editor, never its value.
    def owns():
        return win32gui.GetForegroundWindow()==h and win32process.GetWindowThreadProcessId(h)[1]==pid
    if not owns():return dict(focused=False,reason='not_foreground')
    e=uia.GetFocusedControl()
    if not e or e.ProcessId!=pid or not e.HasKeyboardFocus:
        return dict(focused=False,reason='unknown')
    root=e.GetTopLevelControl()
    if not root or root.NativeWindowHandle!=h or not owns():
        return dict(focused=False,reason='different_window')
    if e.IsPassword or e.IsOffscreen:return dict(focused=False,reason='protected_or_hidden')
    info=dict(role=str(e.ControlTypeName)[:52],name=str(e.Name or '')[:160],
              automationId=str(e.AutomationId or '')[:100],enabled=bool(e.IsEnabled))
    if not e.HasKeyboardFocus or not owns():return dict(focused=False,reason='changed')
    return dict(focused=True,control=info)

def search(req):
    start=time.perf_counter()
    pid,handles=req['pid'],req['handles']
    queries=[x.casefold() for x in req.get('queries',[req['query']])]
    if req.get('keyboard'):
        try:return keyboard(req,handles[0],pid)
        except Exception as e:return dict(focused=False,reason='uia_unavailable',issue=type(e).__name__)
    if not handles:return {'ready':True}
    if req.get("tree_focus") or req.get("menu_focus"):queries=["focus-only"]
    if not 1<=len(queries)<=32 or not all(queries):raise ValueError('Missing search labels')
    props=(30002,30003,30005,30010,30011,30019,30022)
    # WinForms TIA identifies custom tree cells by a GUID. The visible row
    # label and its indent live in a formatted string on this pane alone.
    tree=(len(handles)==1 and win32gui.GetWindowText(handles[0]).endswith('.ProjectNavigatorViewFrame'))
    if tree:props=(*props,30045,30008)
    elif req.get('menu_focus'):props=(*props,30008)
    current=[]
    cache=uia.CacheRequest()
    cache.TreeScope=7
    for n in props:cache.AddProperty(n)
    hits=[[] for _ in queries]
    examined=0
    for h in handles:
        if win32process.GetWindowThreadProcessId(h)[1]!=pid:raise ValueError('Window changed')
        root=uia.ControlFromHandle(h)
        if not root:raise ValueError('Control unavailable')
        # One transaction. Outside the TIA tree only names and flags are requested.
        stack=[root.BuildUpdatedCache(cache).Element]
        while stack and examined<6500:
            e=stack.pop()
            examined+=1
            prop=e.GetCachedPropertyValue
            if prop(30002)!=pid or prop(30019) not in (0,False):continue
            name=str(prop(30005) or '').strip()
            aid=str(prop(30011) or '').strip()
            if not prop(30022):
                if req.get('menu_focus') and prop(30003)==50011 and prop(30008) in (True,1):
                    current.append(dict(name=name[-240:],role='MenuItem',enabled=bool(prop(30010))))
                if tree and prop(30003)==50004:
                    cell=re.fullmatch(r'IndentLevel=(\d{1,3});Text=([^\r\n]{1,400})',str(prop(30045) or ''))
                    if cell:
                        name=cell[2]
                        if prop(30008) in (True,1):
                            current.append(dict(name=name,role='TreeItem',enabled=bool(prop(30010)),indent=int(cell[1])))
                n,a=name.casefold(),aid.casefold()
                for index,query in enumerate(queries):
                    if query in n or query in a:
                        hits[index].append(dict(name=name[:180],automationId=aid[:120],type=prop(30003),enabled=bool(prop(30010))))
            children=e.GetCachedChildren()
            if children:
                for i in reversed(range(min(children.Length,6500-examined))):stack.append(children.GetElement(i))
    if req.get('menu_focus'):
        if examined<6500 and len(current)==1:
            return dict(focused=True,control=current[0],method='HasKeyboardFocus')
        return dict(focused=False,reason='no_unique_focused_menu_item')
    if req.get('tree_focus'):
        if tree and examined<6500 and len(current)==1:
            return dict(focused=True,control=current[0],method='HasKeyboardFocus')
        return dict(focused=False,reason='no_unique_focused_tree_row')
    groups=[dict(controls=group[:25],matches=len(group),truncated=examined>=6500 or len(group)>25) for group in hits]
    return dict(**(dict(groups=groups) if 'queries' in req else groups[0]),examined=examined,
                worker_ms=round((time.perf_counter()-start)*1000,1))
for line in sys.stdin:
    try: result=search(json.loads(line))
    except Exception as e:result={'failure':(type(e).__name__+': '+str(e))[:170]}
    print(json.dumps(result,ensure_ascii=True),flush=True)
