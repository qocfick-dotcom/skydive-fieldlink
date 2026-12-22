"""One-shot local transport in R9's existing user-only directory. No TCP listener."""
import asyncio,contextlib,json,os,re,time,uuid
from pathlib import Path
from common import HOME,ms,save,code

def message(p,limit):
    s=p.stat(follow_symlinks=False)
    if s.st_size>limit or getattr(s,'st_file_attributes',0)&1024 or not p.is_file():
        raise ValueError('无效的现场服务记录')
    return json.loads(p.read_text('utf8'))

async def call(session,method,args,*,home=HOME,deadline=195):
    sid=session['field_service']
    if not re.fullmatch('[0-9a-f]{32}',sid) or not session.get('authorized') or session.get('paused'):
        raise ValueError('需要本班已授权的现场服务')
    rid=uuid.uuid4().hex
    stem='field-'+sid+'-'+rid
    pending=home/(stem+'.in')
    reply=home/(stem+'.out')
    issued=ms()
    save(pending,dict(service=sid,request=rid,project=session['project'],grant=session['grant_at'],
                      at=issued,method=method,args=args))
    try:
        async with asyncio.timeout(deadline):
            while not reply.exists():
                if ms()-issued>4500 and pending.exists():
                    try:pending.unlink()
                    except FileNotFoundError:pass
                    else:raise ValueError('现场服务未接收，未派发。')
                await asyncio.sleep(.035)
            data=message(reply,32*1024*1024)
            if data.get('request')!=rid or data.get('service')!=sid:raise ValueError('回执不匹配，请核实。')
            if data.get('error'):raise ValueError(data['error'])
            return data['result']
    except TimeoutError:
        raise ValueError('现场结果待核实。请查任务 '+rid[:8]+'，禁止重发。') from None
    finally:
        for f in (pending,reply):
            with contextlib.suppress(OSError):f.unlink()

class Endpoint:
    def __init__(self,relay,home=HOME):
        self.r=relay
        self.home=home
        self.seen=set()
        self.listener=None
        self.replies=set()
    def start(self):
        self.listener=asyncio.create_task(self.listen())
    async def close(self):
        if self.listener:
            self.listener.cancel()
            await asyncio.gather(self.listener,return_exceptions=True)
        if self.replies:await asyncio.gather(*list(self.replies),return_exceptions=True)
    async def listen(self):
        while True:
            r=self.r
            if r.authorized:
                sid=r.field.sid
                for p in self.home.glob('field-'+sid+'-*.in'):
                    rid=p.stem.rsplit('-',1)[-1]
                    if not re.fullmatch('[0-9a-f]{32}',rid):continue
                    # Claim once. A stopped session has a different namespace and cannot replay files.
                    claim=p.with_suffix('.claim')
                    try:os.rename(p,claim)
                    except OSError:continue
                    t=asyncio.create_task(self.handle(claim,sid,rid))
                    self.replies.add(t);t.add_done_callback(self.replies.discard)
            await asyncio.sleep(.05)
    async def handle(self,claim,sid,rid):
        r=self.r;result=dict(service=sid,request=rid)
        try:
            req=message(claim,32*1024*1024)
            async with r.control:
                if (sid!=r.field.sid or req['service']!=sid or req['request']!=rid or rid in self.seen
                        or req['project']!=r.root.name or req['grant']!=r.grant_at or not 0<=ms()-req['at']<4000):
                    raise ValueError('现场会话不符、过期或重复请求，未派发。')
                self.seen.add(rid)
                if r.job or r.changing or r.paused or not r.gate.live() or r.issue.exists():
                    raise ValueError('现场服务忙、暂停或未授权，本次没有排队或执行。')
                method=req['method'];args=req['args']
                if not isinstance(args,dict) or not all(type(v)==str and v and v.isprintable() and (k=='targets' or len(v)<=(65536 if k=='plan_json' else 420)) for k,v in args.items()):
                    raise ValueError('参数不完整。')
                fields={'skydive_surface':{'operation','plan_json'},'fieldlink_goal':{'text','apps'},'fieldlink_desktop':{'text','plan_json','input'},'context':set(),'search':{'station','query'},'object':{'station','target'},'fieldlink_observe':{'station'},
                        'fieldlink_show':{'station','target'},'fieldlink_hmi':{'station','page'},'fieldlink_request':{'text'},'fieldlink_lookup':{'station','kind','query'},'fieldlink_blocks':{'station','targets'}}
                if method=='fieldlink_desktop' and args.get('input') not in ('yes','no'):raise ValueError('缺少操作范围')
                if method=='fieldlink_show' and 'position' in args:
                    if args['position'] not in ('keep','start','end'):raise ValueError('代码位置无效。')
                    fields[method].add('position')
                if method not in fields or set(args)!=fields[method]:raise ValueError('不支持的现场接口。')
                if method in ('context','search','object'):
                    await r.field.refresh()
                    r.field.check(sid)
                    if method=='object':result['result']=dict(r.field.info(**args,source='codex'),service_id=sid)
                    elif method=='context':result['result']=r.field.scene()
                    else:result['result']=dict(objects=r.field.search(**args),service_id=sid,catalog_version=r.field.catalog_version)
                    return
                if r.count>=r.limit:raise ValueError('本班任务额度已满。')
                r.count+=1;r.started=time.monotonic();r.last_id=rid[:8]
                r.show('stage','Codex · 现场服务')
                job=r.job=asyncio.create_task(r.external(sid,rid,req['at'],method,args))
                job.add_done_callback(r.done)
            payload=await job
            if 'stopped' in payload:result['error']=payload['stopped']
            else:result['result']=payload
        except asyncio.CancelledError:result['error']='已停止，请核实任务 '+rid[:8]+'，不重发。'
        except Exception as exc:result['error']=str(exc)[:185] if isinstance(exc,ValueError) else '请求未完成，请核实 '+rid[:8]+' · '+code(exc)
        finally:
            with contextlib.suppress(OSError):claim.unlink()
            with contextlib.suppress(OSError):save(claim.with_suffix('.out'),result)
