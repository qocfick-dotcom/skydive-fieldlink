"""A single supervised Skydive lane per authorized desktop session.

The transport, router and R9 worker are persistent. Only an input plan consumes
the prepared binding. No online state, editor snapshot or approval crosses jobs.
"""
import asyncio,contextlib,uuid,tomllib
from pathlib import Path
import psutil
from common import ms,code
from window_service import Windows
from native import Native,Halt
from evidence import body
import plc_link
from editor_catalog import configs

READ={'superplc_status','superplc_scan_processes','superplc_online_status','superplc_read_block'}
TOOLS={'superplc':READ|plc_link.TOOLS|{'superplc_connect','superplc_open_project','superplc_service_health'},
       'freefall':{'freefall_tia_navigate','freefall_tia_inspect'}}
CONFIG=Path.home()/'.codex/config.toml'

def can_read_blocks():
    # Optional: only if this installation explicitly approves the existing tool.
    conf=tomllib.loads(CONFIG.read_text('utf-8-sig'))['mcp_servers'].get('superplc',{})
    name='superplc_read_block'
    mode=conf.get('tools',{}).get(name,{}).get('approval_mode',conf.get('default_tools_approval_mode'))
    return (conf.get('enabled',True) and mode=='approve' and name not in conf.get('disabled_tools',[])
            and name in conf.get('enabled_tools',[name]))

import functools,hashlib

@functools.lru_cache(maxsize=2)
def _digest_config(path,identity):
    return hashlib.sha256(path.read_bytes()).digest()

def signature():
    # A timestamp-only rewrite of config.toml should not evict hot connections.
    st=CONFIG.stat()
    return _digest_config(CONFIG,(st.st_ino,st.st_mtime_ns,st.st_size))

def identity(service):
    t=service.get('target') or {}
    return (service.get('instance'),service.get('pid'),t.get('pid'),t.get('project'),
            t.get('plc'),(service.get('last_change') or {}).get('event_id'),service.get('generation'))

def healthy(x):
    s=x.get('service') or {}
    if (x.get('ok') is not True or x.get('status')!='healthy' or not s.get('instance')
            or s.get('recovery_required') or (x.get('active_operation') or {}).get('active') is not False):
        raise Halt('工程服务忙或有待核实事件。本条未派发。')
    return s

def status_args(snapshot):
    # Negotiate against the running broker, not the files installed on disk.
    opts=snapshot.get('status_options')
    return {'include_tree_preview':False} if isinstance(opts,dict) and opts.get('include_tree_preview') is True else {}

class Skydive:
    def __init__(self,r):
        self.r=r
        self.client=None
        self.task=None
        self.next=self.context=None
        self.busy=False
        self.key=None
        self.sid=''
        self.uses=0
        self.startup_ms=0
        self.preflights=self.preflight_ms=0
        self.followup_timer=None
        self.phase='idle'
        self.error=None
        self.generation=0
        self.plc=plc_link.Link(self)
        self.windows=Windows(self)
        self.root=r.root
        self.configs=tuple(configs(r.root))
    def live(self):
        return (self.root==self.r.root and self.r.gate.live() and
                not self.r.issue.exists() and not self.r.changing)
    def snapshot(self):
        return dict(**self.windows.status(),**self.plc.snapshot(),executor=self.phase,executor_id=self.sid,executor_jobs=self.uses,
                    binding_age_ms=ms()-self.context['at'] if self.context else None,
                    preflight_count=self.preflights,last_preflight_ms=self.preflight_ms,
                    prepared=bool(self.next and 0<=ms()-self.next['at']<55000))
    def stamp(self):
        return (self.r.root,self.r.revision,self.r.grant_at,self.r.until,signature())
    def valid(self):
        n=self.client
        return bool(n and n.proc and n.proc.returncode is None and n.thread and self.key==self.stamp())
    async def raw(self,server,tool,args,timeout=65):
        if tool not in TOOLS[server] or not self.valid() or not self.r.gate.live() or tool not in self.client.fixed_tools[server]:
            raise Halt('执行器或工程会话已变化，本条已停止。')
        if server=='superplc' and tool in plc_link.TOOLS and not plc_link.fixed_request(tool,args,self.plc.pending):
            raise Halt('超出只读工程计划。')
        n=self.client
        data=await n.request('mcpServer/tool/call',dict(threadId=n.thread,server=server,tool=tool,arguments=args),timeout=timeout)
        if not self.valid() or not self.r.gate.live():raise Halt('连接或授权已变化，需核实结果。')
        if tool=='superplc_service_health':self.plc.observe(body(dict(result=data)))
        return data
    async def start(self):
        if not self.live():raise Halt('当前无法启动工程执行器。')
        self.phase='starting'
        begin=ms()
        self.key=self.stamp()
        n=self.client=Native(self.root,self.r.show)
        n.limited=True;n.fixed_tools={k:set(v) for k,v in TOOLS.items()};n.gate=self.r.gate;n.grant=self.r.until
        if not can_read_blocks():n.fixed_tools['superplc'].discard('superplc_read_block')
        # No model turn runs on this transport. raw() never forwards VCI
        # mutations. The only caller is the one-use transaction in Change.
        from field_change import SYNC,enabled
        if can_read_blocks() and plc_link.enabled(CONFIG) and enabled(CONFIG):
            n.fixed_tools['superplc'].update(SYNC)
        if not can_read_blocks() or not plc_link.enabled(CONFIG):
            n.fixed_tools['superplc']-=plc_link.TOOLS
        try:
            await n.start(None)
            if not self.live() or not self.valid():raise Halt('工程执行器启动期间上下文已变化。')
            self.sid=uuid.uuid4().hex[:8]
            self.uses=0
            self.preflights=self.preflight_ms=0
            self.startup_ms=ms()-begin
            self.phase='ready'
        except BaseException:
            await self.drop()
            raise
    async def drop(self):
        self.cancel_followup()
        self.plc.reset()
        n,self.client=self.client,None
        self.next=self.context=None;self.key=None;self.phase='idle';self.sid=''
        if n:
            n.proof.revoke()
            with contextlib.suppress(Exception):await n.close()
    async def close(self):
        task,self.task=self.task,None
        if task:
            if not task.done():task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        await self.drop()
        self.error=None
    def cancel_followup(self):
        if self.followup_timer:
            self.followup_timer.cancel()
            self.followup_timer=None
    def _followup(self,previous,generation):
        # A single opportunity per completed navigation. No idle polling,
        # no auto-attach, and no refresh of a different session or project.
        self.followup_timer=None
        if (self.busy or self.error or self.next is not previous or generation!=self.generation
                or not self.live() or not self.valid() or not getattr(self.r,'running',False)
                or getattr(self.r,'job',None) or not 40000<=ms()-previous['at']<55000
                or self.task and not self.task.done()):return
        self.task=asyncio.create_task(self._prepare(generation,previous=previous))
    def prepare(self,*,after_navigation=False):
        if self.task and self.task.done() and not self.error and not self.busy:self.task=None
        if self.busy or self.task or not self.configs or not self.live():return
        if self.valid() and self.snapshot()['prepared']:return
        self.cancel_followup()
        self.task=asyncio.create_task(self._prepare(self.generation,after_navigation=after_navigation))
    async def _prepare(self,generation,*,after_navigation=False,previous=None):
        # Refresh by acquiring new evidence, never extending the old timestamp.
        try:
            if previous is not None and (not self.valid() or not self.live() or
                    generation!=self.generation or self.next is not previous):return
            if not self.valid():
                await self.drop()
                await self.start()
            n=self.client
            self.next=self.context=None
            n.proof.reset('',self.r.until)
            self.phase='preparing'
            snap=body(dict(result=await self.raw('superplc','superplc_service_health',{})))
            s=healthy(snap)
            if previous is not None and (identity(s)!=previous['identity']
                    or psutil.Process(previous['identity'][2]).create_time()!=previous['birth']):
                raise Halt('预读时工程或进程已变化，未复用。')
            t=s.get('target') or {}
            if generation!=self.generation or not any(Path(str(t.get('project') or ''))==self.root/c['project']
                       and t.get('plc')==c['plc'] for c in self.configs):return
            start=ms()
            self.preflights+=1
            args=status_args(snap)
            result=await self.raw('superplc','superplc_status',args)
            self.preflight_ms=ms()-start
            item=dict(server='superplc',tool='superplc_status',arguments=args,status='completed',result=result)
            state=body(item)
            if n.proof.observe(item)!='completed':raise Halt('预读工程状态失败，需核实。')
            b=n.proof.binding
            service=(state.get('mcp_health') or {}).get('service') or {}
            if (not b or generation!=self.generation or not self.live() or identity(service)!=identity(s)
                    or (b['pid'],b['path'],b['plc'])!=identity(s)[2:5]):return
            self.next=dict(at=b['at'],identity=identity(s),birth=psutil.Process(b['pid']).create_time(),
                           cost=ms()-start,connection=state['data']['connection'],
                           lean=state['data'].get('tree_preview_included') is False)
            self.context=self.next
            if self.plc.version and self.plc.warmed is None and not self.busy and not getattr(self.r,'job',None):
                # Populate the broker's metadata only. No source or live values are prefetched.
                index,=await self.plc.job([plc_link.step('resolve',query='',kinds=['block'],limit=1)],
                                          identity(s),background=True)
                if generation!=self.generation or not self.live():return
                self.plc.count=index.get('total')
                self.plc.warmed=ms()
            if after_navigation and previous is None and self.r.until-ms()>55000:
                self.followup_timer=asyncio.get_running_loop().call_later(
                    43,self._followup,self.next,generation)
        except asyncio.CancelledError:
            await self.drop()
            raise
        except Exception as exc:
            self.error=str(exc) if isinstance(exc,Halt) else code(exc)
            self.r.show('warn','工程执行器预检停止 · '+self.error)
            await self.drop()
        finally:
            if self.client:
                self.phase='ready'
                if self.uses==0:self.r.show('log','Skydive 执行器已就绪 · '+self.sid)
    async def park(self):
        """Drain an in-flight preflight before another engineering client may use the PLC.
        Keep the transport and historical process identity, never a navigation grant.
        """
        self.cancel_followup()
        if self.busy:raise Halt('执行器仍在使用。')
        if self.task:
            await self.task
            self.task=None
        if self.error:
            error,self.error=self.error,None
            raise Halt('工程预检未能通过。'+error)
        self.cancel_followup()
        self.generation+=1
        self.next=None
        if self.client:self.client.proof.revoke()
    def invalidate(self):
        """Do not delay unrelated Codex work behind an idle status read."""
        self.cancel_followup()
        self.generation+=1
        self.next=self.context=None
        self.plc.reset()
        if self.client:self.client.proof.revoke()
    async def refresh_version(self,record):
        """Revalidate between jobs only. Never resume an operation on another epoch."""
        old=self.context
        if not old or type(old['identity'][6]) is not int or not self.live():return
        prior=old['identity']
        snap=body(dict(result=await self.raw('superplc','superplc_service_health',{})))
        new=identity(healthy(snap))
        if new==prior:return
        if (new[:5]!=prior[:5] or type(new[6]) is not int or new[6]<=prior[6]
                or self.plc.pending or 'read_complete_ms' in record or record.get('tools')
                or psutil.Process(new[2]).create_time()!=old['birth']):
            raise Halt('工程、进程或任务中的版本已变化，未沿用旧授权。')
        # An external change completed on the same live binding. Drop the old
        # input scope before requesting a new lightweight proof, never reattach.
        self.cancel_followup()
        self.context=self.next=None
        n=self.client
        n.proof.revoke()
        n.proof.reset('',self.r.until)
        start=ms()
        result=await self.raw('superplc','superplc_status',status_args(snap))
        self.preflights+=1
        self.preflight_ms=ms()-start
        item=dict(server='superplc',tool='superplc_status',arguments={},status='completed',result=result)
        resp=body(item)
        if n.proof.observe(item)!='completed':raise Halt('更新工程版本时未核实绑定。')
        b=n.proof.binding
        s=(resp.get('mcp_health') or {}).get('service') or {}
        if (not b or not self.live() or identity(s)!=new or (b['pid'],b['path'],b['plc'])!=new[2:5]
                or psutil.Process(b['pid']).create_time()!=old['birth']):
            raise Halt('复核时工程绑定再次变化，未提交。')
        self.next=self.context=dict(at=b['at'],identity=new,birth=old['birth'],cost=self.preflight_ms,
            connection=resp['data']['connection'],lean=resp['data'].get('tree_preview_included') is False)
        record.update(previous_generation=prior[6],refreshed_generation=new[6],version_check_ms=ms()-start)
        field=getattr(self.r,'field',None)
        if field:
            field.last_batch=field.last_change=field.last=field.focus=None
            field.built=0
    async def acquire(self,record):
        if self.busy or self.windows.busy:raise Halt('已有桌面任务在执行。')
        self.busy=True
        started=ms()
        try:
            warm=self.valid()
            if self.task:
                await self.task
                self.task=None
            if self.error:
                msg,self.error=self.error,None
                raise Halt('工程预检未通过，本条未执行。'+msg)
            if not self.live():raise Halt('工程接收会话已失效。')
            if not self.valid():
                warm=False
                await self.drop()
                await self.start()
            await self.refresh_version(record)
            n=self.client
            saved=self.next
            if saved:record['preflight_lean']=saved.get('lean',False)
            self.uses+=1
            record.update(executor_id=self.sid,executor_reused=warm,executor_wait_ms=ms()-started,executor_startup_ms=self.startup_ms,
                          executor_job=self.uses,context_reused=False,preflight_count=self.preflights,last_preflight_ms=self.preflight_ms)
            if not saved or not 0<=ms()-saved['at']<55000:
                saved=self.next=None
                n.proof.reset('',self.r.until)
            self.phase='running'
            return n,saved
        except BaseException:
            self.busy=False
            await self.close()
            raise
    async def release(self,success):
        try:
            if self.client and (not self.next or self.client.proof.path.exists()):
                self.next=None
                self.client.proof.revoke()
            if not success or not self.valid():await self.close()
            else:self.phase='ready'
        finally:self.busy=False
