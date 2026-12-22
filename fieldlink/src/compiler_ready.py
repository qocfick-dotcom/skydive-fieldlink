"""Explicit operator action via the configured SuperPLC MCP, never a model tool."""
import argparse,asyncio,json,time,tomllib
from pathlib import Path

def check(condition,message):
    if not condition:raise RuntimeError(message)

def scope_ok(health,scope):
    broker=health.get('service',{})
    op=health.get('active_operation',{})
    target=broker.get('target') or {}
    return (health.get('status')=='healthy' and op.get('active') is False and op.get('queued')==0
            and not broker.get('recovery_required') and not target.get('hmi')
            and all(scope[k]==broker.get(k) for k in ('generation','instance'))
            and all(scope[k]==target.get(k) for k in ('pid','project','plc')))

async def prepare(scope):
    from mcp import ClientSession,StdioServerParameters
    from mcp.client.stdio import stdio_client
    cfg=tomllib.loads((Path.home()/'.codex/config.toml').read_text('utf-8-sig'))['mcp_servers']['superplc']
    check(cfg.get('enabled',True) and Path(cfg['command']).is_absolute()
          and cfg.get('args')==['-m','src.mcp_main','--stdio'],'Unsupported SuperPLC configuration')
    server=StdioServerParameters(command=cfg['command'],args=cfg['args'],cwd=cfg['cwd'])
    async with stdio_client(server) as (rx,tx), ClientSession(rx,tx) as session:
        await session.initialize()
        tools={t.name:t for t in (await session.list_tools()).tools}
        check('warmup_for' in tools['superplc_compile'].inputSchema['properties'],'Upgrade SuperPLC first')
        async def call(tool,**arguments):
            name='superplc_'+tool
            mode=cfg.get('tools',{}).get(name,{}).get('approval_mode',cfg.get('default_tools_approval_mode'))
            check(mode in (None,'approve') and name in cfg.get('enabled_tools',[name])
                  and name not in cfg.get('disabled_tools',[]),'Tool not authorized')
            result=await session.call_tool(name,arguments)
            payload=result.structuredContent or json.loads(result.content[0].text)
            check(not result.isError and payload.get('ok') is True,name+' failed, inspect original event')
            return payload
        check(scope_ok(await call('service_health'),scope),'Scope is stale or busy')
        c=(await call('session'))['data']['connection']
        check(c['selected_pid']==scope['pid'] and c['plc_connected'] and c['project_path']==scope['project']
              and c['plc_name']==scope['plc'] and not c['hmi_connected'],'Expected a unique PLC session')
        for name in ('s7_status','opcua_status'):
            t=(await call(name))['data']['result']
            check(t['connected'] is False and not t.get('connecting') and not t.get('subscriptions')
                  and not t.get('watches'),'Runtime connection in use')
        state=(await call('online_status'))['data']['result']
        check(state.get('online_state')=='Offline' and state.get('plc_name')==scope['plc'],'Offline required')
        check(scope_ok(await call('service_health'),scope),'Scope changed during preparation')
        start=time.monotonic()
        receipt=await call('compile',warmup_for=scope)
        info=receipt['data']['result']
        check(info.get('warmup') is True and info.get('project_saved') is False
              and info.get('error_count')==0 and info.get('status')=='passed','Check original preparation event')
        return dict(event_id=receipt['event_id'],elapsed_ms=round((time.monotonic()-start)*1000),
                    **{k:info[k] for k in ('state','compiler_ms','error_count','warning_count','project_saved')})

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('instance','generation','pid','project','plc'):
        parser.add_argument('--'+name,type=int if name in ('generation','pid') else str,required=True)
    parser.add_argument('--prepare-offline',action='store_true',required=True)
    args=vars(parser.parse_args())
    args.pop('prepare_offline')
    print(json.dumps(asyncio.run(prepare(args))))
