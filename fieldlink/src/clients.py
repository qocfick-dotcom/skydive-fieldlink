"""Only documented read/attach operations and Freefall navigation. No generic remote tool proxy."""
import tomllib,asyncio,contextlib
from common import *
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
def spec(name):
 cfg=tomllib.loads((Path.home()/'.codex/config.toml').read_text(encoding='utf-8-sig'))['mcp_servers'][name]
 if not cfg.get('enabled',True):raise ValueError('mcp_disabled')
 env={k:v for k,v in os.environ.items() if k.upper() in 'USERPROFILE HOMEDRIVE HOMEPATH LOCALAPPDATA APPDATA USERNAME PATH SYSTEMROOT WINDIR TEMP TMP PROGRAMFILES PROGRAMDATA COMSPEC OS PATHEXT SYSTEMDRIVE USERDOMAIN PROGRAMFILES(X86) PROGRAMW6432 PROCESSOR_ARCHITECTURE'.split()}
 if name not in ('excel','freefall'):raise ValueError('material_readers_only')
 if name=='freefall':
  cfg['args']=['-I','-B','-X','utf8',str(ROOT.parent/'adapter'/'codex_freefall.py')]
  cfg['cwd']=str(ROOT.parent/'adapter')
 env.update(cfg.get('env',{}));env['PYTHONDONTWRITEBYTECODE']='1';env['PYTHONUTF8']='1'
 return StdioServerParameters(command=cfg['command'],args=cfg.get('args',[]),cwd=cfg.get('cwd',str(ROOT)),env=env)
@contextlib.asynccontextmanager
async def client(name):
 with open(os.devnull,'w') as err:
  async with stdio_client(spec(name),errlog=err) as pair,ClientSession(*pair) as c:
   await c.initialize()
   yield c
async def tool(c,name,**args):
 if name!='freefall_apps':raise ValueError('material_readers_only')
 r=await c.call_tool(name,args)
 if r.isError:raise RuntimeError('apps')
 result=json.loads(r.content[0].text)
 return result['result'] if isinstance(result,dict) and list(result)==['result'] else result
