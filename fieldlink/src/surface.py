"""Codex adapter for the same supervised desktop runtime that handles QQ plans."""
from common import ms
from native import Halt
from window_service import check_policy

CORE=frozenset('find state wait verify execute action'.split())

def prepare(op,p):
    from desktop_contract import Step
    if op=='action':
        s=Step.model_validate(p['step'])
        if not s.writes:raise ValueError('expected action')
        return [s],s.timeout_ms+12000
    if op=='execute':
        return [Step.model_validate(s) for s in p['steps']],p.get('timeout_ms',30000)
    if op in ('wait','verify'):
        return [Step(op=op,target=p['target'],expect=p['expect'],timeout_ms=p.get('timeout_ms',5000))],p.get('timeout_ms',5000)+12000
    raise ValueError('unknown operation')

async def run_surface(field,rec,op,p):
    lane=field.executor.windows
    if op not in CORE or rec['source']!='codex' or not isinstance(p,dict):raise Halt('仅限本地已授权操作')
    if lane.busy or lane.sk.busy or field.owner or field.change:raise Halt('已有执行者')
    sid=rec['field_service']
    field.check(sid)
    stamp=lane.sk.stamp()
    lane.check(stamp)
    check_policy([op])
    lane.busy=True
    start=ms()
    was_ready=bool(lane.engine)
    rt=None
    try:
        lane.prepare()
        if lane.warm:await lane.warm
        lane.check(stamp)
        rt=lane.engine
        if not rt:raise Halt('桌面执行器未就绪')
        lane.uses+=1
        rec.update(kind='desktop',dispatch_path='skydive',desktop_executor=lane.id,executor_id=lane.sk.sid,
                   desktop_job=lane.uses,desktop_reused=was_ready,context_before=field.seq)
        rt.guard=lambda:lane.check(stamp)
        if op=='find':
            data=rt.targets.find(**p)
        elif op=='state':
            limit=p.get('limit',80)
            if type(limit)!=int or not 1<=limit<=150:raise ValueError('limit')
            rect=p.get('ocr')
            if rect is not None and (len(rect)!=4 or not all(type(n)==int for n in rect)):raise ValueError('rect')
            data=await rt.state(p['target'],limit,p.get('compare',''),rect)
        elif op=='verify' and p.get('request_id'):
            if p.get('target') or p.get('expect'):raise ValueError('receipt only')
            data=dict(receipt=rt.journal.lookup(p['request_id']))
        else:
            steps,timeout=prepare(op,p)
            write=any(s.writes for s in steps)
            rid=p.get('request_id','')
            if write and (not rid or p.get('mode')!='background'):raise Halt('必须指定输入授权和唯一编号')
            if not write and p.get('mode','dry-run')!='dry-run':raise Halt('只读计划模式不符')
            rec.update(desktop_count=len(steps),desktop_request=rid)
            if write:
                if rt.journal.lookup(rid):raise Halt('重复操作，查原编号')
                lane.claim=field.r.hold_desktop(rec)
            data=await rt.run(steps,p.get('mode','dry-run'),rid,timeout)
            lane.check(stamp)
            rec.update(desktop_status=data['status'],desktop_done=len(data.get('steps',[])),
                       desktop_attempted=data.get('input_attempted',False))
            ok=data.get('verified') is True and data['status']=='completed' and rec['desktop_done']==len(steps)
            if write and (ok or data.get('input_attempted') is False and data['status'] in ('blocked','stopped')):
                field.r.clear_desktop(rec)
            if not ok:rec['execution']='stopped'
        lane.check(stamp) if not lane.claim else field.check(sid)
        field.seq+=1
        rec.update(context_revision=field.seq)
        if op in ('state','find') or data.get('verified'):
            rec.update(verified_ms=ms()-start)
            lane.last=dict(at=ms(),revision=field.seq,source='codex',operation=op,
                           apps=[w['app'] for w in data.get('windows',[])],goals=[])
        return data
    finally:
        if lane.claim and field.r.issue.exists():
            field.r.paused=True
            field.r.show('warn','桌面操作待核实，请查原任务')
        if rt:rt.guard=None
        lane.claim=None
        lane.busy=False
        rec['desktop_ms']=ms()-start
