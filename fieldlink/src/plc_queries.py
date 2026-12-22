"""Match the SuperPLC 3 engineering read subset to existing local read permissions.
The caller first verifies the exact inflight request, thread, turn and active lease.
"""
import re
from pathlib import Path
import tomllib
from common import ms

TOOLS={'superplc_'+k for k in ('session','resolve','inspect','batch','submit','job')}
def profile(path=None):
    path=path or Path.home()/'.codex/config.toml'
    cfg=tomllib.loads(path.read_text('utf-8-sig'))['mcp_servers'].get('superplc',{})
    if not cfg.get('enabled',True):return set()
    def permitted(tool):
        policy=cfg.get('tools',{}).get(tool,{}).get('approval_mode',cfg.get('default_tools_approval_mode'))
        return (policy in (None,'approve') and tool not in cfg.get('disabled_tools',()) and
                tool in cfg.get('enabled_tools',(tool,)))
    return {k for k in TOOLS|{'superplc_'+op for op in ('project_tree','status','online_status','read_block','xref','read_tag_table')} if permitted(k)}

def read_request(tool,args,allowed,events):
    # No generic forwarding. Only explicitly understood queries and this turn's accepted jobs.
    def allowed_tool(key):return 'superplc_'+key in allowed
    def step(name,a):
        if not isinstance(name,str) or name not in allowed or not isinstance(a,dict):return False
        if name=='superplc_online_status':return not a
        if name=='superplc_resolve':
            kinds=a.get('kinds',['block','type','tag_table'])
            return (set(a)<={'query','kinds','limit','offset','refresh'} and allowed_tool('project_tree')
                    and isinstance(kinds,list) and bool(kinds)
                    and all(x in ('block','type','tag_table','tag','device') for x in kinds)
                    and ('tag' not in kinds or allowed_tool('read_tag_table')))
        if name=='superplc_inspect':
            include=a.get('include',['source','metadata'])
            return (set(a)<={'names','include','limit','offset'} and allowed_tool('read_block')
                    and isinstance(a.get('names'),list) and 1<=len(a['names'])<=32
                    and all(isinstance(n,str) and n.strip() for n in a['names'])
                    and isinstance(include,list) and bool(include)
                    and all(k in ('source','metadata','references') for k in include)
                    and ('references' not in include or allowed_tool('xref')))
        return False
    def batch(name,a):
        if name!='superplc_batch':return step(name,a)
        return (name in allowed and isinstance(a,dict) and set(a)=={'steps'} and isinstance(a['steps'],list)
                and 1<=len(a['steps'])<=16 and all(
                    isinstance(v,dict) and set(v)<={'tool','arguments'} and step(v.get('tool'),v.get('arguments',{}))
                    for v in a['steps']))
    if tool not in TOOLS or tool not in allowed or not isinstance(args,dict):return False
    if tool=='superplc_session':return not args and allowed_tool('status')
    if tool=='superplc_job':
        eid=args.get('event_id')
        return (set(args)<={'event_id','wait_ms'} and isinstance(eid,str)
                and eid in events and re.fullmatch('evt_[0-9a-f]{32}',eid) is not None)
    if tool=='superplc_submit':
        return (set(args)<={'tool','arguments','priority'} and args.get('priority','interactive') in ('background','interactive')
                and batch(args.get('tool'),args.get('arguments',{})))
    return batch(tool,args)

def scoped(native,name,args):
    if name not in TOOLS or native.limited or native.documents_only or ('superplc',name) in native.mandatory:return False
    ctx=native.field_context or {}
    version=getattr(native,'read_version',None) or (ctx.get('plc') or {}).get('plc_version','')
    # session is itself the initial binding check. It cannot depend on a prior identity.
    if name=='superplc_session':
        return native.gate.live() and read_request(name,args,profile(),native.query_jobs)
    if not str(version).startswith('3.'):return False
    identity=native.review.identity
    if (not identity or not 0<=ms()-identity['at']<90000 or not native.gate.live() or
        not any(s['plc']==identity['plc'] and s['project']==Path(identity['path']).stem for s in ctx.get('stations',()))):
        return False
    path=Path.home()/'.codex/config.toml'
    if path.stat().st_mtime_ns!=getattr(native,"config_time",None):return False
    return read_request(name,args,profile(path),native.query_jobs)
