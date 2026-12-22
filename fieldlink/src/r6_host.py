"""Compatibility entry. Expose R9 plus one inspect-only entry. The navigation tool retains its own approval."""
import sys,asyncio,json,os,time,re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from monitor_plan import plan_steps
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'adapter'))
from codex_freefall import server, bridge
import win32api,win32gui,winread

def scope():
    if len(sys.argv) not in (3,4) or sys.argv[1]!='--scope' or not re.fullmatch('[0-9a-f]{32}',sys.argv[2]):
        raise ValueError('No local navigation grant')
    return Path(os.environ['LOCALAPPDATA'])/'Freefall-FieldLink'/('scope-'+sys.argv[2]+'.json')

def authorize(project,pid,plc,monitor=False):
    try:v=json.loads(scope().read_text('utf8'))
    except (OSError,ValueError):raise ValueError('No fresh SuperPLC readback for this turn')
    if (not 0<=time.time_ns()//1000000-v['at']<90000 or time.time_ns()//1000000>=v['until']
        or v['pid']!=pid or not Path(project).is_absolute() or Path(project)!=Path(v['path'])
        or Path(project).resolve()!=Path(v['path']) or not Path(project).is_file()
        or (plc is not None and plc!=v['plc']) or v['state'] not in ('Offline','Online')):
        raise ValueError('Project, PLC, PID or lease changed')
    if monitor and (v['state']!='Online' or not v['monitor']):
        raise ValueError('Monitoring needs Online state and explicit current request')
    target=v.get('target') or {}
    if (target.get('plc') and (target['plc']!=v['plc'] or Path(project).name!=target['project'])) or (
        target.get('station') and not re.search(r'(?<![a-z0-9])'+re.escape(target['station'])+r'(?![a-z0-9])',v['plc'],re.I)):
        raise ValueError('Monitoring project or station mismatch')
    return v

def route(project,pid,plc,steps):
    from tia_navigation import Jump
    v=authorize(project,pid,plc)
    if any(s.op=='network' for s in steps) and (v['state']!='Offline' or v.get('monitor')):
        raise ValueError('Network view requires a verified offline project')
    raw=[s.model_dump() for s in steps]
    return [Jump.model_validate(s) for s in plan_steps(raw,v.get('target'))]

async def prepare(project,pid,plc,monitor=False):
    v=authorize(project,pid,plc,monitor)
    tick=win32api.GetLastInputInfo()
    # Wait only for existing input to settle. Any new input cancels this plan.
    for _ in range(31):
        if win32api.GetLastInputInfo()!=tick:raise ValueError('user input')
        if (win32api.GetTickCount()-tick)&0xffffffff>=2000:break
        await asyncio.sleep(.08)
    else:raise ValueError('operator input')
    if authorize(project,pid,plc,monitor)!=v:raise ValueError('Binding changed')
    return tick

if '--scope' in sys.argv:
    bridge.lite_prepare=prepare
    bridge.lite_scope=scope()
    bridge.lite_route=route
    winread.lite_prepare=prepare

@server.tool()
async def freefall_tia_inspect(project_path:str,pid:int,plc:str)->dict:
    """Read the visible tree and active block after an independent project, PID and PLC check. No steps, foreground change or input."""
    if bridge.desktop is not None:
        raise ValueError('Existing private session in use')
    return await bridge.tia_navigate(project_path,pid,plc,[],mode='inspect',foreground=False)

# Generic desktop plans belong to the shared service. No secondary model writer.
for _name in ('freefall_find','freefall_state','freefall_action','freefall_execute','freefall_wait','freefall_verify'):
    server.remove_tool(_name)
if '--monitor' in sys.argv or '--readonly' in sys.argv:
    for tool in asyncio.run(server.list_tools()):
        if tool.name not in ('freefall_tia_inspect','freefall_tia_navigate','freefall_status'):
            server.remove_tool(tool.name)

if __name__=='__main__':
    server.run()
