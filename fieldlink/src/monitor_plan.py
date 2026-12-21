"""Derive the scope from the new phone message, never from historical tool calls."""
import re,json,os
from pathlib import Path

def request(text,root):
    t=re.sub(r'\s+','',text).lower()
    if not re.search(r'监视|监控|monitor',t):return None
    if re.search(r'不|别|停止|关闭|取消|无需|禁用|勿|没|仅查|只查|查询|检查|分析|排查|为什么|如何|是否|怎么|有没有|状态|[吗么？?]|失败|修复|记录|日志|原因|如果|假如|暂缓|只打开|只读|disable|stop|off\b',t):return None
    if not re.search(r'(?:打开|开启|启动|启用|开始).{0,64}(?:监控|监视)|(?:并且?|然后|进行|帮我|请|开)(?:程序)?(?:监控|监视)|^(?:监控|监视)(?:fc|fb|ob|op)\d|^(?:fc|fb|ob)\d+(?:程序)?(?:监控|监视)$|(?:start|enable)monitor',t):return None
    blocks=set(re.findall(r'(?:fc|fb|ob|db)\d+',t.upper(),re.I))
    stations=set(re.findall(r'op\d+',t.upper(),re.I))
    if len(blocks)>1 or len(stations)>1 or any(k.startswith('DB') for k in blocks):return None
    code=next(iter(blocks),'')
    station=next(iter(stations),'')
    targets=Path(os.environ['LOCALAPPDATA'])/'Freefall-FieldLink'/'monitor_targets.json'
    for entry in (json.loads(targets.read_text('utf-8-sig')) if targets.is_file() else []):
        if entry['workspace']!=Path(root).name or (station and station!=entry['station']):continue
        if (code and entry['label'].endswith('['+code+']')) or (
            not code and station and any(a.lower() in t for a in entry['aliases'])):
            return dict(code=entry['label'].rsplit('[',1)[1][:-1],**entry)
    return dict(code=code,station=station)

def plan_steps(steps,scope):
    """Return a new effective plan. Never synthesize input for inspect or folder-only calls."""
    if not scope or not steps:return steps
    target=steps[-1]
    if target.get('op') not in ('open','tab','monitor'):return steps
    label=target['target']
    if scope.get('code') and not label.endswith('['+scope['code']+']'):raise ValueError('Monitoring block number mismatch')
    if scope.get('label') and label!=scope['label']:raise ValueError('Monitoring block label mismatch')
    if target['op']=='monitor':
        if any(s['op'] in ('tab','open') and s['target']!=label for s in steps):raise ValueError('Monitoring block mismatch')
        return steps
    if any(s['op'] not in ('project','expand','select') for s in steps[:-1]):raise ValueError('Ambiguous monitoring plan')
    if not scope.get('code'):return steps
    return [*steps,dict(op='monitor',target=label)]
