"""Private adapters are installed with Skydive. No public Lab or Freefall service is required."""
import json,tomllib,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
CONFIG=Path.home()/'.codex/config.toml'
ADAPTERS=json.loads((ROOT/'adapters.json').read_text('utf8'))

ADAPTERS['freefall'].update(command=str(Path(sys.executable).with_name('python.exe')),
    args=['-I','-B','-X','utf8',str(ROOT.parent/'adapter/codex_freefall.py')],cwd=str(ROOT.parent/'adapter'))

def servers():
    settings=tomllib.loads(CONFIG.read_text('utf-8-sig'))['mcp_servers']
    unified=settings.get('skydive')
    if unified is not None:
        if not unified.get('enabled',True):raise PermissionError('Skydive 已停用')
        if any(settings.get(k,{}).get('enabled',False) for k in ADAPTERS):
            raise PermissionError('检测到重复启用的桌面入口')
        settings['freefall']=ADAPTERS['freefall']
    return settings

def route(dedicated:bool,locatable:bool,visual:bool,blocked:bool=False):
    if any(type(x)!=bool for x in (dedicated,locatable,visual,blocked)):
        raise ValueError('请选择有效路线')
    key='stop' if blocked else 'dedicated_mcp' if dedicated else 'freefall' if locatable else 'skydive' if visual else 'stop'
    return dict(route=key,verify={'stop':'reconcile_prior_state','dedicated_mcp':'independent_source',
                'freefall':'fresh_window_or_editor_observation','skydive':'correlated_receipt_and_independent_source'}[key])
