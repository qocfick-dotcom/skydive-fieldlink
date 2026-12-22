"""Skydive R10. One public MCP with on-demand desktop and vision adapters."""
import sys,os,asyncio,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from adapters import ROOT,ADAPTERS,route
from fieldlink_mcp import app,session,shared,readonly,ensure,ToolAnnotations
from typing import Any

CAPS=json.loads((ROOT/'capabilities.json').read_text('utf8'))
READ=frozenset(t for spec in ADAPTERS.values() for t,v in spec.get('tools',{}).items()
               if v.get('approval_mode')=='approve')
SURFACE=frozenset('freefall_'+k for k in ('find','state','execute','action','wait','verify'))
LAB=frozenset(n for n in CAPS if n.startswith('freefall_lab_'))
SERIAL=asyncio.Lock()

def endpoint(name):
    if name in READ:return 'skydive_read'
    if name in LAB:return 'skydive_visual'
    return 'skydive_windows'

def validate(name,args,entry):
    if name not in CAPS or endpoint(name)!=entry:raise ValueError('请查 skydive_catalog 并使用对应入口')
    spec=ADAPTERS['freefall_lab' if name in LAB else 'freefall']
    if not spec.get('enabled',True) or name in spec.get('disabled_tools',[]) or name not in spec.get('enabled_tools',CAPS):
        raise PermissionError('此能力未启用')
    from jsonschema import Draft202012Validator
    schema=CAPS[name]['inputSchema']
    if not isinstance(args,dict) or set(args)-set(schema['properties']) or not Draft202012Validator(schema).is_valid(args):
        raise ValueError('参数不满足原工具签名，未派发。请查 skydive_catalog')

def lab():
    raw=os.environ.get('SKYDIVE_VISUAL_ROUTER','')
    path=Path(raw)
    if not raw or not path.is_absolute() or path.resolve()!=path:
        raise ValueError('未配置外部视觉组件。可使用本地 skydive_see。')
    if path.name!='router.py' or not path.is_file():raise ValueError('独立视觉模块未安装')
    if 'router' not in sys.modules:
        sys.path.insert(0,str(path.parent))
    import router
    if Path(router.__file__).resolve()!=path.resolve():raise ValueError('视觉模块不匹配')
    return router

def local():
    os.environ.setdefault('FREEFALL_DECIDER','local')
    if str(ROOT.parent/'adapter') not in sys.path:sys.path.insert(0,str(ROOT.parent/'adapter'))
    import codex_freefall as ff
    return ff

async def surface(name,args,sid):
    if not sid:raise ValueError('先取 fieldlink_context，传入当前 service_id')
    return await shared('skydive_surface',sid,operation=name.removeprefix('freefall_'),
        plan_json=json.dumps(args,ensure_ascii=True,separators=(',',':')))

async def invoke(entry,name,args,sid=''):
    validate(name,args,entry)
    if name=='freefall_lab_route':return route(**args)
    if SERIAL.locked():raise ValueError('已有桌面任务，未派发')
    async with SERIAL:
        if name in LAB:
            adapter=lab()
            f=adapter.functions[name.removeprefix('freefall_lab_')]
            if name=='freefall_lab_visual':
                from_context=session()
                if from_context and (from_context['busy'] or from_context['paused']):raise ValueError('现场忙或已暂停')
                sys.path.insert(0,str(ROOT.parent/'adapter'))
                from takeover_guard import Lease
                with Lease(None):
                    return await asyncio.to_thread(f,**args)
            return await asyncio.to_thread(f,**args)
        live=session()
        if name in SURFACE and (live or sid):
            return await surface(name,args,sid)
        if live and (live['busy'] or live['paused']) and name not in READ|{'freefall_stop','freefall_disconnect','freefall_io_stop'}:
            raise ValueError('共享执行器忙或已暂停，未操作')
        # Compatibility sessions have client-local private handles. Never switch after a failure.
        result=await local().server.call_tool(name,args)
        return result[0] if isinstance(result,tuple) else result

@app.tool(annotations=readonly('按需查看原工具签名'))
def skydive_catalog(name:str='')->dict[str,Any]:
    """不执行。空参列出 Windows、视觉与兼容能力，给完整名称取原参数、约束和对应入口。工程查询优先 fieldlink_*。"""
    if not name:return {k:endpoint(k) for k in CAPS}
    if name not in CAPS:raise ValueError('未注册的能力')
    return dict(entry=endpoint(name),name=name,**CAPS[name])

@app.tool(annotations=readonly('原有只读观察与路由'),structured_output=False)
async def skydive_read(name:str,arguments:dict[str,Any]):
    """仅原已授权的只读能力，如 freefall_apps、freefall_lab_route、freefall_lab_session_status。通过 skydive_catalog 取得完整签名。"""
    return await invoke('skydive_read',name,arguments)

@app.tool(annotations=ToolAnnotations(title='Windows 操作与回读',readOnlyHint=False,idempotentHint=False),structured_output=False)
async def skydive_windows(name:str,arguments:dict[str,Any],service_id:str=''):
    """常驻服务用 fieldlink_context 的 service_id。freefall_find 找目标，freefall_state 看控件，freefall_execute 按序验收，freefall_verify 查回执。其他兼容工具先查 skydive_catalog。保持单执行者，禁止重复不明输入。"""
    return await invoke('skydive_windows',name,arguments,service_id)

@app.tool(annotations=ToolAnnotations(title='视觉会话和回执',readOnlyHint=False,idempotentHint=False,openWorldHint=True),structured_output=False)
async def skydive_visual(name:str,arguments:dict[str,Any]):
    """外部视觉仅限经同意共享的非敏感目标且专用接口、本地能力不足时使用。Windows 授权本人确认。查 skydive_catalog 获取签名。receipt_only 未验收，未知禁止重试。"""
    return await invoke('skydive_visual',name,arguments)

@app.tool(annotations=readonly('本机窗口区域文字核对'))
async def skydive_see(service_id:str,target:str,rect:list[int],expected:str='')->dict[str,Any]:
    """仅本机私有 OCR，不共享。用 freefall_find 的窗口令牌和窗口像素 [左,上,右,下]。expected 仅填独立已知文字，部分匹配不代表目标完成。观察不得用于授权或直接点击。"""
    if not target or len(rect)!=4 or not 0<=rect[0]<rect[2] or not 0<=rect[1]<rect[3]:raise ValueError('请选择目标区域')
    data=await surface('freefall_state',dict(target=target,limit=1,ocr=rect),service_id)
    visual=data['visual']
    lines=visual['ocr']
    return dict(task_id=data['task_id'],metrics=data['metrics'],sampled_at_ms=data['sampled_at_ms'],
                pid=data['pid'],visual=visual,local_only=True,actionable=False,
                observed=any(r['text'].strip()==expected.strip() for r in lines) if expected.strip() else None)

if __name__=='__main__':
    ensure()
    app.run(transport='stdio')
