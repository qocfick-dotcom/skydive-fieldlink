"""Local operator lease. One owner, one active request, no replay."""
import asyncio, contextlib, time, re
import tempfile
from typing import NamedTuple
import transfers
import hmi,phone,metrics,qq_timing
from field_service import FieldService
import qq_original
from field_ipc import Endpoint
from policy import QQGate
import win32file, win32con
from common import ROOT,HOME,R7,Path,json,ms,state,keyhash,save,os,scrub,code
from native import Native,Halt
from monitor_plan import request
from history import History
from channel import QQ,eligible,sent_at,snapshot as qq_snapshot,count as qq_count

class HmiFrame(NamedTuple):
    captured: int
    image: bytes
    label: str
    verified_live: bool = False

def lock(path):
    return win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,None,win32con.OPEN_ALWAYS,win32con.FILE_ATTRIBUTE_NORMAL,None)

def projects():
    paths=json.loads((HOME/'projects.json').read_text('utf-8-sig'))
    return [p for s in paths if (p:=Path(s)).is_absolute() and p.is_dir() and p.resolve()==p and p!=ROOT and not ROOT.is_relative_to(p)]

summary=phone.summary

def lease():
    if not (R7/'qq.bound').is_file():raise Halt('尚未配置 QQ 绑定')
    try:return lock(R7/'service.lock')
    except Exception:raise Halt('当前 QQ 已有接收者，未连接')

class Relay:
    def __init__(self,root,display,client=Native):
        self.root=root
        self.display=display
        self.client=client
        self.qq=None
        self.hub=None
        self.mobile_job=False
        self.qq_events=[]
        self.native=None
        self.job=None
        self.ending=False
        self.since=0
        self.until=0
        self.count=0
        self.limit=240
        self.stage='等待消息'
        self.last=''
        self.offset=0
        self.last_id=''
        self.started=0
        self.stopped=False
        self.touch=time.monotonic()
        self.issue=HOME/'unresolved.json'
        self.paused=self.issue.is_file()
        self.drops=0
        self.saved=HOME/('thread-'+keyhash(str(root).lower())[:20]+'.json')
        self.thread=None
        self.control=asyncio.Lock()
        self.mobile_history=None;self.shown=0
        self.desktop_history=None
        self.title=''
        self.last_turn=None
        self.revision=0
        self.changing=False
        self.authorized=False
        self.grant_at=0
        self.gate=QQGate(self)
        self.running=False
        self.warm_task=self.warm_view=None
        self.last_metrics=None
        self.last_alarm=None
        self.last_attachment=None
        self.field=FieldService(self)
        self.skydive=self.field.executor
        self.endpoint=Endpoint(self,HOME)
    def local_grant(self):
        if self.ending or self.job or self.paused or self.authorized or not self.healthy():return
        self.grant_at=ms()
        self.authorized=True
        if self.running:
            self.touch=time.monotonic()
            self.field.prepare()
            if self.client is Native:self.warm_task=asyncio.create_task(self.preconnect())
            if hmi.bound(self.root):
                hmi.renderer=hmi.Renderer()
                self.warm_view=asyncio.create_task(self.preload_view())
        self.show('stage','本班已授权 · 等待消息')
        self.show('log','本班授权已生效 · '+self.root.name+' · 普通任务直接执行，专项操作按范围核验')
    async def preload_view(self):
        try:await hmi.renderer.get()
        except Exception as exc:self.show('log','画面预热未就绪 · '+code(exc))
    async def preconnect(self):
        # Initialize the local transport only. No thread creation or turn submission.
        n=Native(self.root,self.show)
        n.grant=self.until;n.gate=self.gate
        try:
            n.config_time=(Path.home()/'.codex/config.toml').stat().st_mtime_ns
            n.warmed=await asyncio.wait_for(n.connect(),15)
            return n
        except (Exception,asyncio.CancelledError) as exc:
            await n.close()
            if not self.ending:self.show('log','Codex 预连接未就绪 · '+code(exc))
            return None
    async def take_preconnect(self,use=False):
        task=self.warm_task
        if not task:return
        self.warm_task=None
        if not use and not task.done():task.cancel()
        try:n=await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():raise
            return
        if not n:return
        if (use and n.proc.returncode is None and self.gate.live() and n.grant==self.until
                and n.config_time==(Path.home()/'.codex/config.toml').stat().st_mtime_ns):
            return n
        await n.close()
    def show(self,k,s):
        if k=='stage':self.stage=s
        self.display(k,s)
    def status(self,phase):
        q=self.qq
        state('service',phase,version='10.0.0',profile='full-development',authorized=self.authorized,grant_at=self.grant_at,pid=os.getpid(),project=self.root.name,online=self.qq_live(),hub=self.hub,hub_online=self.running and not self.ending,
            busy=bool(self.job),paused=self.paused,stage=self.stage,received=self.count,until=self.until,since=self.since,
            project_key=keyhash(str(self.root).lower())[:20],
            active_ms=int((time.monotonic()-self.started)*1000) if self.job else 0,
            last=self.last_id,heartbeat=q.telemetry.get('last_heartbeat',0) if q else 0,
            drops=q.telemetry.get('drops',0) if q else 0,thread=keyhash(self.thread)[:12] if self.thread else None,
            qq_link=qq_snapshot(q.telemetry) if q else {},qq_events=self.qq_events,
            **self.field.status())
    def progress(self):
        if not self.authorized:return 'Skydive R10 10.0.0 已连接 · 请在电脑端授权本班。'
        seconds=int(time.monotonic()-self.started) if self.job else 0
        state='等待电脑端核实' if self.paused else self.stage
        if not self.job and not self.paused:
            ready=self.skydive.snapshot()
            phase={'starting':'启动中','preparing':'预检中','ready':'已就绪','idle':'待命'}.get(ready['executor'],'处理中')
            state+='\nSkydive  ·  '+phase+('  ·  工程已预检' if ready['prepared'] else '')
            desktop={'starting':'预热中','ready':'已就绪','failed':'未就绪','busy':'执行中'}.get(ready['desktop_state'],'待命')
            state+='\nFreefall R9  ·  '+desktop+'  ·  '+str(ready['desktop_jobs'])+' 次调用'
            if ready.get('plc_version'):
                state+='\nSuperPLC '+ready['plc_version']+'  ·  工程代次 '+str(ready['plc_generation'])
        session=self.title or ('对话 '+self.thread[-6:] if self.thread else '新对话')
        return (self.root.name+'  ·  本班已授权\nSkydive R10 10.0.0  ·  '+session+
                '\n\n'+state+('  ·  '+str(seconds)+' 秒' if self.job else '')+
                '\n剩余 '+str(self.limit-self.count)+' 条'+
                (('  ·  执行中 ' if self.job else '  ·  最近任务 ')+self.last_id if self.last_id else ''))
    def restore(self):
        if self.qq is None or not self.saved.exists():return
        try:data=json.loads(self.saved.read_text('utf8'))
        except (OSError,ValueError):raise Halt('历史会话记录损坏，未加载。') from None
        if (not isinstance(data,dict) or data.get('root')!=str(self.root) or
                data.get('owner')!=keyhash(self.qq.owner) or not isinstance(data.get('thread'),str) or
                not data['thread'] or not isinstance(data.get('title',''),str)):
            raise Halt('历史会话归属或内容不符，请新建对话')
        self.thread=data['thread'];self.last_turn=data.get('last_turn')
        self.title=data.get('title','')
        self.show('session',self.thread)
    def remember(self):
        save(self.saved,dict(root=str(self.root),thread=self.thread,owner=keyhash(self.qq.owner),
            title=self.title,last_turn=self.last_turn))
    async def select(self,catalog,sid):
        if not catalog or self.job or self.paused or self.ending or not self.healthy():raise Halt('当前无法切换，请刷新列表')
        self.changing=True
        try:
            item,turn=await catalog.confirm(sid)
            await self.field.close()
            await self.reset_client()
            if not self.healthy():raise Halt('连接变化，请核实')
            save(self.saved,dict(root=str(self.root),thread=sid,owner=keyhash(self.qq.owner),
                title=item['title'],last_turn=turn))
            self.thread=sid;self.title=item['title'];self.last_turn=turn
            self.last_attachment=None
            self.last_alarm=None
            self.last='';self.offset=0;self.revision+=1
            self.show('session',sid)
            self.show('log','已选择 '+self.title+' · 如原对话被占用，将从已完成轮次创建手机分支')
            self.show('stage','等待消息')
        finally:
            self.changing=False
            if self.running and self.gate.live():self.field.prepare()
    async def desktop(self,action,selected=None):
        async with self.control:
            try:
                if self.job or self.paused or self.ending:raise Halt('当前不能切换对话')
                if action=='select':
                    await self.select(self.desktop_history,selected)
                else:
                    if action=='list':self.desktop_history=History(self.root)
                    data=self.desktop_history
                    if data is None:raise Halt('请先刷新列表')
                    await data.load()
                    self.show('choices',(list(data.items),bool(data.cursors)))
            except Exception as e:self.show('warn',str(e) if isinstance(e,Halt) else '读取对话失败 · '+code(e))
            finally:self.show('chooser_done','')
    async def reset_client(self):
        n=self.native;self.native=None
        if n:
            await n.interrupt()
            await n.close()
    async def ready(self,text,limited=False,documents=False):
        target=None if limited else request(text,self.root)
        if not limited and self.native and not self.native.limited and self.native.proc.returncode is None and self.native.monitor_target==target:return
        await self.reset_client()
        self.show('stage','连接 Codex 原生对话')
        self.restore()
        cached=None if limited else await self.take_preconnect(target is None)
        if not self.gate.live():raise Halt('授权或连接已失效')
        self.native=cached or self.client(self.root,self.show)
        self.native.gate=self.gate
        self.native.limited=limited
        self.native.documents_only=documents
        self.native.monitor_target=target
        self.native.grant=self.until if self.authorized else 0
        if limited:
            await self.native.start(None)
            return
        self.native.expected=self.last_turn
        await self.native.start(self.thread)
        self.thread=self.native.thread
        if getattr(self.native,'forked_from',None):
            self.last_attachment=None
            self.last_alarm=None
            self.last_turn=self.native.last_turn
            self.title='手机分支 · '+self.thread[-6:]
            self.show('session',self.thread)
            self.show('log','原对话由另一客户端占用，已接续最后一轮完成的上下文。后续消息使用独立手机分支。')
        self.remember()
    async def new(self):
        if self.job or self.paused:return False
        await self.field.close()
        await self.reset_client()
        self.saved.unlink(missing_ok=True)
        self.last_attachment=None
        self.last_alarm=None
        self.thread=None;self.last='';self.offset=0;self.title='';self.last_turn=None;self.revision+=1
        self.show('session','')
        self.show('stage','已新建，等待消息')
        if self.running and self.gate.live():self.field.prepare()
        return True
    async def local_reset(self,verified=False):
        async with self.control:
            if self.ending or self.job:return
            if verified:await self.release()
            else:await self.new()
    def hold_desktop(self,rec):
        if self.issue.exists() or self.paused or self.last_id!=rec['id']:
            raise Halt('桌面执行权已变化')
        claim=dict(id=self.last_id,at=ms(),project=self.root.name,reason='桌面结果待核实',desktop_request=rec['desktop_request'])
        save(self.issue,claim)
        return claim
    def owns_desktop(self,claim):
        try:return claim==json.loads(self.issue.read_text('utf8')) and claim['id']==self.last_id
        except (ValueError,OSError):return False
    def clear_desktop(self,rec):
        claim=self.skydive.windows.claim
        if not claim or claim['desktop_request']!=rec['desktop_request'] or not self.owns_desktop(claim):
            raise Halt('原任务占用记录已变，请核实桌面')
        self.issue.unlink()
    def hold(self,reason):
        self.paused=True
        save(self.issue,dict(at=ms(),id=self.last_id,project=self.root.name,reason=reason))
        self.show('warn',reason+' · 请在电脑核实，任务不会重发')
    async def release(self):
        if not self.paused or self.job:return
        await self.reset_client()
        self.issue.unlink(missing_ok=True)
        self.paused=False
        await self.new()
    async def reply(self,e,body,seq=1):
        if not self.qq.online or self.qq.fatal or self.qq.telemetry['drops']!=self.drops:
            raise Halt('QQ 连接状态改变')
        r=await asyncio.wait_for(self.qq.deliver(e,body,seq=seq),22)
        if not r.get('text'):raise Halt('QQ 未确认回复')
        return r['text']
    async def handle(self,q,e,recv):
        if q is not self.qq or not eligible(e,q.owner):return
        token=keyhash(q.owner,e.message_id)
        item=dict(id=token[:8],received=recv,route='checking')
        self.qq_events.insert(0,item)
        del self.qq_events[16:]
        if self.ending or not q.online or q.fatal or self.hub and not self.qq_live():
            item['route']='disconnected';return
        try:sent=sent_at(e.timestamp)
        except (ValueError,OverflowError,TypeError,OSError):
            item['route']='invalid_timestamp';return
        item['sent']=sent
        if not self.since<=recv<self.until or sent//1000<max(self.since,q.telemetry.get('ready',0))//1000:
            item['route']='outside_session';return
        if not -3000<=recv-sent<=90000:
            item['route']='clock_ahead' if sent>recv else 'expired';return
        seen=HOME/'seen';seen.mkdir(exist_ok=True)
        if R7!=HOME and (R7/'seen'/token).exists():
            item['route']='other_receiver_seen';return
        try:(seen/token).touch(exist_ok=False)
        except FileExistsError:
            item['route']='duplicate';return
        item['route']='queued'
        revision=self.revision;changing=self.changing
        async with self.control:
            if self.ending:
                item['route']='closing';return
            try:
                if (revision!=self.revision or changing) and e.content.strip() not in ('停止接收','停止','停止任务'):
                    item['route']='switching'
                    await self.reply(e,'正在切换对话，本条未执行。请先发送「当前位置」核实。');return
                item['route']='control'
                await self.route(e,recv,token,item)
            except Exception as ex:
                item['error']=code(ex)
                self.show('warn','指令或回执异常 · '+code(ex)+'，请核实')
    async def control_reply(self,e,recv,token,item,kind,body):
        # Control queries have a trace, but never take the job slot, consume
        # the quota, or replace an engineering task's history/approval state.
        item['route']=kind
        qq_count(self.qq.telemetry,'status_queries')
        rec=dict(id=token[:8],source='qq',kind=kind,received=recv,project=self.root.name,
                 field_service=self.field.sid,state='delivering',execution='complete',
                 delivery='unknown',authorized_at_receipt=bool(self.authorized and recv>=self.grant_at))
        if 'sent' in item:rec['qq_sent_ms']=item['sent']
        qq_original.capture(rec,e.content)
        path=HOME/('task-'+str(recv)+'-'+rec['id']+'.json')
        def persist():
            rec['elapsed_ms']=max(0,ms()-recv)
            try:save(path,rec)
            except OSError:self.show('warn','状态回执日志写入失败 · '+rec['id'])
        persist()
        try:
            await self.result_reply(e,body+'\n查询号 '+rec['id'],1,rec)
            rec['state']='complete'
            self.show('ack','QQ 查询已回执 · '+rec['id']+' · '+str(rec['result_ack_ms'])+' 毫秒')
        except (Exception,asyncio.CancelledError) as ex:
            rec.update(state='stopped',failed_stage='delivering',error=code(ex))
            raise
        finally:
            item['delivery']=rec['delivery']
            if 'result_ack_ms' in rec:item['result_ack_ms']=rec['result_ack_ms']
            persist()
    async def route(self,e,recv,token,item=None):
        if item is None:item={}
        text='' if e.attachments else (e.content or '').strip()
        if text=='停止接收':
            self.ending=True;self.cancel()
            return
        if text.rstrip('？?。') in metrics.STATUS:
            await self.control_reply(e,recv,token,item,'qq_status',self.progress());return
        if text in ('停止','停止任务'):
            self.field.pending=None
            active=self.cancel()
            await self.reply(e,'已请求中断，请核实执行结果。' if active else '没有执行中的任务。');return
        if not self.authorized or recv<self.grant_at or sent_at(e.timestamp)//1000<self.grant_at//1000:
            item['route']='not_authorized'
            await self.reply(e,'请先在电脑端授权本班。本条未执行，不会自动重发。');return
        if await self.gate.consume(e,recv):
            item['route']='approval_control';return
        if text.rstrip('？?。') in metrics.LATENCY:
            await self.control_reply(e,recv,token,item,'qq_latency',metrics.timing(self.last_metrics,recv));return
        if text in ('功能','帮助','使用说明'):
            await self.reply(e,'Skydive R10  ·  '+self.root.name+'\n\n离线调试\n示例 OP10 离线打开输入变量表\n示例 OP10 离线打开输出变量表\n\nHMI 画面\n实时查询　HMI 报警页截图\n离线预览　离线主页截图  /  离线报警页截图\n发「原图」查看本班上次采集的原始画面。\n\n对话与进度\n对话列表  /  进入对话 1  /  新对话\n进度  /  最近耗时  /  详情  /  继续显示  /  停止\n\n文件与语音\n共享文件  /  分析附件  /  发文件 相对路径\n收发测试  /  确认测试  /  停止接收')
            return
        if text in ('详情','继续显示'):
            if text=='详情':self.offset=0
            part=self.last[self.offset:self.offset+1200]
            end=self.offset+len(part)
            await self.reply(e,(part or '本次没有更多内容。')+('\n发送「继续显示」查看下一段。' if end<len(self.last) else ''))
            self.offset=end;return
        if self.paused:
            item['route']='paused'
            await self.reply(e,'上次任务待核实，未派发。请在电脑面板处理。');return
        if self.job:
            item['route']='busy'
            await self.reply(e,'上一条还在处理，本条没有排队或执行。可发「进度」或「停止」。');return
        if text=='新对话':
            await self.new();await self.reply(e,'已切换至新对话 · '+self.root.name);return
        select=re.fullmatch(r'(?:进入|选择|切换)(?:到)?对话\s*(\d{1,5})',text)
        if text in ('对话列表','更多对话','已有对话') or select or text.startswith(('进入对话','选择对话','切换对话')):
            try:
                if select:
                    i=int(select[1])
                    if not self.mobile_history or not 1<=i<=self.shown:raise Halt('请先发送「对话列表」，按显示的编号选择。')
                    await self.select(self.mobile_history,self.mobile_history.items[i-1]['id'])
                    body='已选择 '+self.root.name+' · '+self.title+' · '+self.thread[-6:]+'\n原对话被占用时将接续到手机分支。'
                elif text in ('对话列表','更多对话','已有对话'):
                    if text!='更多对话' or not self.mobile_history:
                        self.mobile_history=History(self.root);self.shown=0
                    body,self.shown=await self.mobile_history.page(self.shown)
                else:body='请按「进入对话 1」格式选择已列出的编号。'
            except Exception as exc:
                body=str(exc) if isinstance(exc,Halt) else '读取对话异常 · '+code(exc)
            await self.reply(e,body);return
        if e.attachments:
            if len(e.attachments)!=1 or not hasattr(e.attachments[0],'content_type'):
                await self.reply(e,'每次请发送一条语音或一份附件。');return
            text=(e.content or '').strip()
        if (not text and not e.attachments) or len(text)>6000:
            item['route']='invalid_content'
            await self.reply(e,'请发送 1 到 6000 字的文字。');return
        if self.count>=self.limit:
            item['route']='quota'
            await self.reply(e,'本次接收已达配额，请在电脑重新开启。');return
        if not self.healthy():
            item['route']='unhealthy';return
        item['route']='task'
        qq_count(self.qq.telemetry,'tasks')
        self.count+=1;self.started=time.monotonic();self.last_id=token[:8]
        self.stage='确认收到消息'
        self.last='';self.offset=0
        self.mobile_job=True
        self.job=asyncio.create_task(self.one(e,text,recv))
        self.job.add_done_callback(self.done)
    def qq_live(self):
        q=self.qq
        return bool(q and q.online and not q.fatal and q.telemetry['drops']==self.drops and
                    ms()-max(self.since,q.telemetry.get('ready',0),q.telemetry.get('last_heartbeat',0))<125000)
    def healthy(self):
        return (not self.ending and ms()<self.until and
                (self.running and self.hub and not self.mobile_job or self.qq_live()))
    def cancel(self):
        if not self.job or self.job.done():return False
        if not self.job.cancelling():self.job.cancel()
        return True
    def done(self,job):
        if self.job is job:
            self.job=None
            self.mobile_job=False
        self.touch=time.monotonic()
        if not job.cancelled() and job.exception():self.hold('执行记录异常')
        last=self.last_metrics or {}
        if (self.running and last.get('id')==self.last_id and last.get('state')=='complete'
                and last.get('dispatch_path') in ('codex','engineering') and self.gate.live()):
            self.skydive.prepare()
        elif (self.running and last.get('id')==self.last_id and last.get('state')=='stopped'
                and last.get('kind') in ('block_analysis','engineering_index') and last.get('plc_state')=='succeeded'
                and not self.skydive.client and not self.skydive.plc.pending and self.gate.live()):
            # A rejected read result is not an instruction to repeat the job.
            self.skydive.prepare()
        self.show('stage','等待核实' if self.paused else '等待消息')
        # Both QQ and IPC register done before the IPC waiter is resumed.
        # Publish the released slot before returning the result to a fast client.
        if self.running and self.since and not self.ending and self.job is None:
            try:self.status('listening')
            except OSError:self.show('warn','任务状态暂未写入，将在下一次心跳刷新。')
    async def alarm(self,e,text,record,save_step,history,offline=None):
        record['kind']='hmi_original' if history else 'hmi_offline' if offline else 'hmi_alarm'
        record['image_delivery']='not_sent'
        save_step('capturing')
        image=None
        if history:
            if self.last_alarm and (text!='上次报警截图' or '报警' in self.last_alarm.label):
                at,image,label,_=self.last_alarm
                record.update(captured=at,original_label=label)
                body='HMI  ·  历史原图（'+label+'）\n采集于 '+phone.stamp(at)+'，非当前画面。'
            else:body='本班还没有符合要求的 HMI 原图。'
            self.last=body
        else:
            try:
                if offline:
                    _,_,image=await self.field.capture('qq',self.field.sid,hmi.station(),offline,record)
                    label='离线主页' if offline=='home' else '离线报警页'
                    self.last_alarm=HmiFrame(record['captured'],image,label)
                    body='HMI  ·  '+label+'\n仅供查看布局，未连接 PLC。'
                    body+='\n'+('画面数值无效。' if offline=='home' else '无法据此判断现场有无报警。')
                    self.last=body
                else:
                    raw,v,image=await self.field.capture('qq',self.field.sid,hmi.station(),'live',record)
                    if '原图' in text:image=raw;record['layout']='original'
                    self.last_alarm=HmiFrame(v['at'],raw,'实时报警页',verified_live=True)
                    self.last=phone.live_info(v)
                    body='HMI  ·  '+time.strftime('%H:%M:%S',time.localtime(v['at']/1000))+' 只读采集\n停机报警 '+str(v['hard'])+' 条　提示 '+str(v['soft'])+' 条'
                    if v['stops']:body+='　停步 '+str(v['stops'])+' 处'
            except Exception as exc:
                image=None
                record['capture_error']=code(exc)
                reason=str(exc) if isinstance(exc,hmi.Unavailable) else ('采集超时，未完成核验。' if isinstance(exc,TimeoutError) else '无法核实页面或通信状态，请检查本机 HMI。')
                record['capture_reason']=reason
                body=('HMI  ·  离线预览失败' if offline else 'HMI  ·  未取得实时画面')+'\n\n'+reason
                if not offline:body+='\n\n只看布局可发「离线报警页截图」。'
                if self.last_alarm:body+='\n可发「原图」查看 '+phone.stamp(self.last_alarm.captured)+' 的历史画面（'+self.last_alarm.label+'）。'
                self.last=body
                self.show('warn',code(exc)+' · '+scrub(str(exc))[:180])
        self.show('answer',self.last)
        record['execution']='complete' if image else 'unverified'
        save_step('delivering')
        if not self.gate.live():raise Halt('授权或连接已失效')
        if image:
            self.show('stage','发送 HMI 截图')
            record['image_delivery']='unknown'
            save_step('delivering','image')
            try:
                record['outbound']=await asyncio.wait_for(transfers.send_png(self.qq,e,2,image,self.gate.live),35)
                record['image_delivery']='acknowledged'
                if not history and not offline and record.get('layout')=='card':body+='\n发「原图」可单独查看完整画面。'
            except Exception as exc:
                record['media_error']=code(exc)
                body+='\n\n图片投递未核实，未自动重发。可发「原图」取回本次画面。'
            save_step('delivering','text')
        await self.result_reply(e,body,3 if image else 2,record)
        save_step('partial' if record.get('media_error') else record['execution'])
        self.show('ack','QQ 图片及文字已确认' if record.get('outbound') else 'QQ 文字已确认')
    async def external(self,sid,rid,recv,method,args):
        # Same job slot as QQ. A Codex request has no QQ event and cannot confirm or send anything.
        import base64
        record=dict(id=rid[:8],project=self.root.name,source='codex',received=recv,
                    field_tool=method,field_service=sid,timing_ms=dict(ipc=max(0,ms()-recv)))
        path=HOME/('task-'+str(recv)+'-'+rid[:8]+'.json')
        def step(state):
            record.update(state=state,elapsed_ms=ms()-recv)
            save(path,record)
        try:
            step('starting')
            if method in ('fieldlink_request','fieldlink_goal'):
                if method=='fieldlink_goal':
                    from window_service import check_scope
                    apps=list(dict.fromkeys(s.strip().casefold().removesuffix('.exe') for s in args['apps'].split(',')))
                    for app in apps:check_scope(app,args['text'],record)
                    record.update(app_scope=apps,desktop_input=True)
                answer=await self.field.local_request(args['text'],record,step)
                result={}
            elif method=='skydive_surface':
                from surface import run_surface
                result=await run_surface(self.field,record,args['operation'],json.loads(args['plan_json']))
                answer='Windows · '+args['operation']+' · '+str(result.get('status','已回读'))
            elif method=='fieldlink_desktop':
                record['desktop_input']=args['input']=='yes'
                goal=dict(steps=json.loads(args['plan_json']),targets='-',station='-')
                answer,rows=await self.field.desktop_plan(goal,record,args['text'])
                result=dict(evidence=rows)
            elif method=='fieldlink_lookup':
                from field_service import format_lookup
                result=await self.field.lookup(args,record)
                answer=format_lookup(result)
            elif method=='fieldlink_blocks':
                result=await self.field.direct_blocks(args,record)
                answer='已核实并读取 %d 个程序块。'%len(result['blocks'])
            elif method=='fieldlink_hmi':
                record['kind']='hmi'
                async with asyncio.timeout(100):
                    raw,v,_=await self.field.capture('codex',sid,args['station'],args['page'],record)
                answer='已核实画面'
                result=dict(image=base64.b64encode(raw).decode('ascii'),captured=record['captured'])
                if v:result['summary']={k:v[k] for k in ('hard','soft','stops')}
            else:
                answer=await self.field.execute('codex',sid,method,args,record,step)
                result={}
            if record.get('timing_requested'):
                answer+='\n收件至本机结果  %.2f 秒'%((ms()-record['received'])/1000)
            record.setdefault('execution','complete')
            record['delivery']='local'
            step(record['execution'])
            self.show('answer','Codex · '+answer)
            summary_metrics=metrics.compact(record)
            self.field.history.remember(summary_metrics)
            return dict(result,task_id=record['id'],answer=scrub(answer),scene=self.field.scene(),metrics=summary_metrics)
        except BaseException as exc:
            record.update(execution='stopped',error=code(exc),failed_stage=record.get('last_tool','starting'))
            step('stopped')
            if isinstance(exc,asyncio.CancelledError):raise
            why=scrub(str(exc)) if isinstance(exc,(Halt,hmi.Unavailable)) else code(exc)
            return dict(stopped=why+' 任务 '+rid[:8]+' 已停止，不重发。')

    def persist_plc_event(self,record):
        # A crash after submit must still leave an event id, without retaining source.
        if record.get('id')!=self.last_id or record.get('field_service')!=self.field.sid:
            raise Halt('原任务归属已变化。')
        path=HOME/('task-'+str(record['received'])+'-'+record['id']+'.json')
        save(path,record)
    async def result_reply(self,e,body,seq,record):
        record['result_ms']=max(0,ms()-record['received'])
        stopped=record.get('timing_requested') and record.get('execution') in ('stopped','unverified')
        if stopped:
            elapsed=metrics.net_ms(record,record['result_ms'])
            body+='\n\n截至停止 '+(metrics.seconds_text(elapsed) if elapsed is not None else '用时未核实')+'  ·  '+record['id']
            self.last=body
            self.show('answer',body)
        elif record.get('kind')=='scl_sync':
            if record.get('execution')=='complete' and record.get('sync_verified') is True:
                body+='\n\n'+metrics.task_line(record)+'  ·  '+record['id']
            self.last=body
            self.show('answer',body)
        elif record.get('task_clock'):
            body+='\n\n'+metrics.task_line(record)+'  ·  '+record['id']
            self.last=body
            self.show('answer',body)
        with qq_timing.measure(record,'result'):
            record['ack']=await self.reply(e,body,seq)
        record['delivery']='acknowledged'
        record['result_ack_ms']=max(record['result_ms'],ms()-record['received'])
        if stopped or not record.get('timing_requested') or record.get('kind')=='scl_sync' or record.get('task_clock'):return
        # The result cannot contain the time of its own acknowledgement. A separate
        # receipt is only sent on request, and failing it never replays the result.
        record['timing_delivery']='unknown'
        info=metrics.receipt(record)
        self.show('log',info)
        try:
            with qq_timing.measure(record,'timing'):
                await self.reply(e,info,seq+1)
        except Exception:
            self.show('warn','主结果已确认，计时回执未核实。不会重发。')
        else:
            record['timing_delivery']='acknowledged'
            record['timing_ack_ms']=ms()-record['received']
    async def field_reply(self,e,answer,record,save_step,outcome):
        self.last=scrub(answer);self.offset=0
        record['task_clock']=bool(outcome=='complete' and record.get('timing_requested'))
        if record.get('kind')!='scl_sync' and not record['task_clock']:self.show('answer',self.last)
        record['execution']=outcome
        # The finished transaction can go to QQ immediately. The tool-only thread
        # is settled in one()'s finally after delivery, including on a lost ACK.
        save_step('delivering')
        try:
            if record.get('kind')=='scl_sync':
                await self.result_reply(self.gate.event,self.last,self.gate.sequence,record)
            else:await self.result_reply(e,self.last,2,record)
            self.show('ack','QQ 文字已确认 · '+self.last_id)
        except (Exception,asyncio.CancelledError) as exc:
            record.update(delivery_error=code(exc))
            record['delivery']='unknown'
            record.setdefault('error',code(exc))
            record.setdefault('failed_stage','delivering')
            self.show('warn','QQ 回执未核实，本次不重发。')
            outcome='stopped'
        save_step(outcome)

    async def one(self,e,text,recv):
        sid=self.field.sid
        record=dict(id=self.last_id,project=self.root.name,received=recv,source='qq',field_service=sid)
        qq_original.capture(record,getattr(e,'content',text))
        if (record.get('qq_original') or {}).get('format')=='unavailable':
            self.show('warn','本机未能加密记录本条 QQ 原文，未写入明文。')
        self.gate.begin(e)
        # Transport commands, explicit media transfers and read-only attachments keep their own policies.
        history=not e.attachments and text in ('原图','上次原图','上次截图','上次报警截图')
        offline=None
        alarm=history
        special=bool(e.attachments) or transfers.special(text) or text=='确认测试'
        self.field.change=None
        self.field.begin_message(record,not special and not history)
        record['desktop_input']=not (special or history or self.field.followup)
        goal=None
        selection=None
        temp=parked=None
        path=HOME/('task-'+str(recv)+'-'+self.last_id+'.json')
        phase='received'
        mark=time.monotonic()
        timing=record['timing_ms']={}
        segment=None
        def save_step(name,part=None):
            nonlocal phase,mark,segment
            now=time.monotonic()
            if segment in metrics.LABELS:
                timing[segment]=timing.get(segment,0)+round((now-mark)*1000)
            mark=now
            segment=part or ('text' if name=='delivering' else name)
            phase=name;record.update(state=name,elapsed_ms=ms()-recv)
            save(path,record)
        try:
            self.show('user',scrub(text) if text else '收到语音或附件')
            self.show('stage','确认收到消息')
            if not special and not history:
                self.field.check(sid)
                selection=asyncio.create_task(self.field.agent.invoke(text,self.field,record))
            record['dispatch_path']='hmi' if history else 'special' if special else 'field' if selection else 'codex'
            save_step('received','receipt')
            if e.attachments or text not in ('收发测试','多媒体测试','素材测试'):
                notice='正在核对上次截图…' if history else self.root.name+'  ·  已收到，正在处理'
                with qq_timing.measure(record,'receipt'):
                    record['receipt']=await self.reply(e,notice)
            if not self.gate.live():raise Halt('授权或连接已失效')
            if selection:
                self.field.receipt.set()
                self.show('stage','FieldLink 正在调用现场工具')
                save_step('selecting')
                try:
                    name,args=await selection
                    self.field.check(sid)
                    if name=='fieldlink_download':
                        from policy import download_intent
                        config=self.field.station(args['station'])
                        if record.get('reply_to') or len(record.get('field_calls',[]))!=1:
                            raise Halt('需要本条独立明确的下载目标')
                        permit=download_intent(text,args,config,self.root)
                        if not permit:raise Halt('未能核实下载授权。请明确当前工位、目标地址与软件范围。')
                        self.gate.download=permit
                        name='fieldlink_develop'
                        args=dict(goal='核实本次指定 PLC 与下载预览，只对匹配目标和范围执行软件装载。不得停启 CPU 或更换范围。完成后核实终态。',visible='-',image='-')
                    if name not in ('fieldlink_hmi','fieldlink_develop'):
                        answer,outcome=await self.field.fulfill('qq',name,args,record,save_step,text)
                        await self.field_reply(e,answer,record,save_step,outcome)
                        if outcome=='clarify':self.field.save_question(record,text,answer)
                        return
                    if name=='fieldlink_hmi':
                        await self.field.agent.settle(dict(execution='handoff'))
                        if args['station']!=hmi.station():raise Halt('未绑定此画面。')
                        page=args['page']
                        if page=='history':history=True
                        elif page in ('home','alarms'):offline=page
                        elif page!='live':raise Halt('未核实要获取的画面。')
                        alarm=True;record['dispatch_path']='hmi'
                    elif name=='fieldlink_develop':
                        await self.field.agent.settle(dict(execution='handoff'))
                        goal=args
                        record.update(context_before=self.field.seq,needs_view=args['visible']!='-',needs_image=args['image']!='-')
                        record['dispatch_path']='codex'
                    else:raise Halt('未注册的现场调用。')
                except Exception as exc:
                    record.update(error=code(exc),failed_stage=record.get('read_stage') or
                        record.get('change_stage') or record.get('stop_code') or record.get('last_tool',phase))
                    why=str(exc) if isinstance(exc,Halt) else ('现场工具超时' if isinstance(exc,TimeoutError) else code(exc))
                    if record.get('stop_code')=='model_first_tool_timeout':
                        why='模型在 18 秒内没有发起工具调用。未操作工程。'
                    if record.get('local_restored') is True:
                        why+='\n已撤销本次本地修改，未提交正式写回。'
                    elif record.get('local_restored') is False:
                        why+='\n本地恢复未核实，请先检查文件。'
                    if record.get('change_stage') in ('applying','returned') and not record.get('sync_verified'):
                        why+='\n写回结果待核实，请先核对原事件。'
                    await self.field_reply(e,why+'\n本条已停止，不会自动重发。',record,save_step,'stopped')
                    return
            if alarm:
                await self.alarm(e,text,record,save_step,history,offline)
                return
            images=()
            if not e.attachments and text=='确认测试':
                save_step('simulation')
                accepted=await self.gate.ask('演练 · '+self.root.name+' · 不调用 PLC、工程或桌面工具。',keyhash(self.last_id,'demo'))
                self.last='确认演练通过。未操作设备。' if accepted else '确认演练已拒绝或过期。未操作设备。'
                record['approved']=accepted
                self.show('answer',self.last)
                record['ack']=await self.reply(self.gate.event,self.last,self.gate.sequence)
                save_step('complete' if accepted else 'stopped')
                return
            if special:
                save_step('media')
                self.show('stage','核验语音或文件')
                temp=tempfile.TemporaryDirectory(dir=HOME)
                async with asyncio.timeout(120):
                    answer,text,images=await transfers.prepare(self,e,text,record,Path(temp.name))
                if not self.gate.live():raise Halt('本班授权或连接已失效')
                if answer is None and record.get('kind')=='voice':
                    words=text.strip().rstrip('。？！?!')
                    if words in metrics.STATUS:answer=self.progress()
                    elif words in metrics.LATENCY:answer=metrics.timing(self.last_metrics,recv)
                    else:
                        offline=hmi.offline_intent(words) if hmi.bound(self.root) else None
                        if offline or hmi.intent(words):
                            alarm=True
                            record['input_kind']='voice'
                            await self.alarm(e,words,record,save_step,False,offline)
                            return
                if answer is not None:
                    self.last=scrub(answer);self.offset=0
                    self.show('answer',self.last)
                    save_step('replying','text')
                    record['ack']=await self.reply(e,summary(self.last),self.gate.sequence)
                    record['delivery']='acknowledged'
                    save_step('complete' if 'samples' not in record or sum(bool(v.get('confirmed')) for v in record['samples'].values())==4 else 'partial')
                    return
            save_step('starting')
            await self.skydive.park()
            async with asyncio.timeout(1200):
                previous=self.thread
                if special and self.native and not self.native.limited and self.native.monitor_target is None:
                    parked,self.native=self.native,None
                await self.ready(text,special,special and record.get('kind')!='voice')
                self.native.images=images or ()
                if previous and previous!=self.thread and getattr(self.native,'forked_from',None):
                    record['branch']={'reason':'active_writer','source':keyhash(previous)[:12],'thread':keyhash(self.thread)[:12]}
                if not self.healthy():raise Halt('接收状态改变')
                save(self.issue,dict(id=self.last_id,project=self.root.name,at=ms(),reason='执行结果待核实'))
                save_step('working')
                self.native.field_context=self.field.handoff() if not special else None
                if self.native.field_context is not None:
                    self.native.field_context['recent_timings_ms']=self.field.history.rows['qq'][:3]
                if goal:self.native.field_context['expected_result']=goal
                try:result=await self.native.work(text)
                finally:self.native.field_context=None
                if not special:
                    self.last_turn=getattr(self.native,'last_turn',None)
                    self.remember()
            raw_result=result
            result=scrub(result)
            if record.get('kind')=='voice':result='语音识别 · '+scrub(text)[:110]+'\n'+result
            if record.get('kind')=='photo_question':
                source='照片收于 '+phone.stamp(record['photo_received'])
                if 'alarm_captured' in record:
                    source+='\n历史报警截图采于 '+phone.stamp(record['alarm_captured'])
                result=source+'\n\n'+result
            record['tools']=record.get('tools',[])+self.native.calls
            record['tool_times']=record.get('tool_times',[])+getattr(self.native,'tool_times',[])
            record['approvals']=getattr(self.native,'prompts',[])
            proof=getattr(self.native,'proof',None)
            record['navigation']=record.get('navigation',[])+(proof.steps if proof else [])
            failed=any(s!='completed' for _,s in self.native.calls)
            outcome='partial' if failed else 'complete'
            if proof and proof.wants and not proof.monitor:outcome='unverified'
            if proof and proof.monitor:record['monitor_verified']=True
            if proof and proof.blocked:outcome='stopped'
            if record.get('needs_view') and outcome=='complete':
                record['view_verified']=bool(getattr(self.native,'visible_verified',False))
                if not record['view_verified']:
                    outcome='unverified'
                    result='未核实目标界面已打开。没有取得对应的前台界面证据。'+('\n请核实电脑当前界面。' if proof and any(s.get('input_attempted') for s in proof.steps) else '')
                elif sid==self.field.sid and self.gate.live():
                    view=getattr(self.native,'view_evidence',None)
                    if view:
                        matches=[c for c in self.skydive.configs if c['plc']==view['plc'] and Path(c['project']).stem==view['project']]
                        if len(matches)==1:
                            self.field.remember(dict(view,station=matches[0]['station']),'qq')
                            record['context_revision']=self.field.seq
            self.last=phone.plain(result);self.offset=0
            self.show('answer',result)
            record['execution']=outcome
            save_step('delivering')
            self.show('stage','返回 QQ')
            if not self.healthy():raise Halt('连接已改变，结果保留在电脑端')
            event=self.gate.event;seq=self.gate.sequence
            media=None
            original=self.field.followup['request'] if self.field.followup else ''
            media_text=text
            if record.get('needs_image') and original:media_text=original+'\n'+text
            if not special and (record.get('needs_image') if goal else transfers.wants_image(text)):
                media='missing'
            if media and outcome in ('partial','complete'):
                photo=transfers.requested_image(media_text,raw_result,self.root,recv,getattr(self.native,'viewed',[]),record)
                if photo:
                    media='unknown'
                    record['image_delivery']=media
                    save_step('delivering','image')
                    try:
                        record['outbound']=await asyncio.wait_for(transfers.send(self.qq,event,seq,photo,self.gate.live),35)
                        media='acknowledged'
                    except Exception as exc:
                        record['media_error']=code(exc)
                    seq+=1
            if media:
                record['image_delivery']=media
                self.last+='\n\n'+{'missing':'没有可核实的本次截图。','unknown':'QQ 图片投递未核实。','acknowledged':'QQ 已确认图片投递。'}[media]
                if media!='acknowledged' and outcome=='complete':outcome='partial'
                save_step('delivering')
            if failed:
                self.last+='\n\n未完成的步骤\n'+'\n'.join('• '+n+'  ·  '+s for n,s in self.native.calls if s!='completed')
            body=phone.answer(result,outcome=='partial',proof and proof.unknown,media)
            if record.get('branch'):body+='\n\n已接续到手机分支 '+self.thread[-6:]
            await self.result_reply(event,body,seq,record)
            save_step(outcome)
            if proof and proof.unknown:self.hold('桌面输入中断或结果未知')
            else:self.issue.unlink(missing_ok=True)
            ack_label={None:'QQ 文字已确认','missing':'仅文字已确认 · 未选出截图','unknown':'文字已确认 · 图片回执未知','acknowledged':'QQ 图片及文字已确认'}
            self.show('ack',ack_label[media]+' · '+self.last_id)
        except (Exception,asyncio.CancelledError) as exc:
            why=str(exc) if isinstance(exc,(Halt,transfers.Invalid)) else ('已请求中断' if isinstance(exc,asyncio.CancelledError) else '超时' if isinstance(exc,TimeoutError) else code(exc))
            record.update(error=code(exc),failed_stage=phase)
            if phase=='starting':
                record['startup_step']=getattr(self.native,'start_stage','restore')
                record['reason']=scrub(why)[:250]
                record['submitted']=False
            if self.native and phase!='media' and not alarm and record.get('kind')!='scl_sync':
                record['approvals']=getattr(self.native,'prompts',[])
                if phase=='working':
                    record['tools']=record.get('tools',[])+getattr(self.native,'calls',[])
                    record['tool_times']=record.get('tool_times',[])+getattr(self.native,'tool_times',[])
                if hasattr(self.native,'proof') and phase=='working':
                    record['navigation']=record.get('navigation',[])+self.native.proof.steps
            if phase=='delivering':record['delivery']='unknown'
            if phase in ('working','delivering','complete') and not alarm:self.hold(why)
            else:self.show('warn',why+' · 本条未提交执行')
            if self.native and not alarm and phase in ('working','starting'):await self.native.interrupt()
            if (phase in ('starting','working','media') or record.get('kind') in ('scl_sync','desktop') and phase=='selecting') and self.healthy():
                with contextlib.suppress(Exception):
                    await self.reply(self.gate.event,why+('，请在电脑端核实。' if self.paused else '，本条未完成。')+' 不会自动重发。',self.gate.sequence)
            save_step('stopped')
            if not alarm:await self.reset_client()
        finally:
            self.field.change=None
            self.field.followup=None
            if selection:
                if not selection.done():selection.cancel()
                await asyncio.gather(selection,return_exceptions=True)
                await self.field.agent.settle(record)
            self.field.notes=[];self.field.receipt=None
            summary_metrics=metrics.compact(record)
            if record.get('kind')!='task_trace':
                self.last_metrics=summary_metrics
                self.field.history.remember(summary_metrics)
            if special and self.native and self.native.limited:await self.reset_client()
            if parked:
                if self.gate.live() and parked.proc.returncode is None and parked.thread==self.thread:
                    self.native=parked
                else:await parked.close()
            if temp:temp.cleanup()
            self.gate.event=None
            self.gate.download=None
    async def listen_qq(self):
        # One transport only. The SDK owns reconnect. No job or approval is replayed.
        if not (R7/'qq.bound').is_file():
            self.show('warn','未绑定 QQ，本机中枢可独立使用');return
        try:
            self.qq=QQ(self.handle)
            # Bind the local owner before restoring their thread, before accepting any events.
            try:self.restore()
            except Halt as exc:self.show('warn',str(exc))
            await self.qq.open()
            self.show('log','QQ 已连接')
        except Exception as exc:
            self.show('warn','QQ 未就绪 · '+code(exc)+'，本机中枢继续工作')
    async def run(self):
        handle=lock(R7/'service.lock') if (R7/'qq.bound').is_file() else None
        transport=None
        try:
            self.since=ms();self.until=self.since+28800000
            self.running=True
            self.endpoint.start()
            self.show('online',str(self.until))
            self.show('stage','等待核实' if self.paused else '请在电脑端授权本班')
            if self.paused:self.show('warn','发现上次未决记录，需要在电脑端核实')
            transport=asyncio.create_task(self.listen_qq())
            while not self.ending and ms()<self.until:
                q=self.qq
                if q and (q.telemetry['drops']!=self.drops or self.mobile_job and not self.qq_live()):
                    if self.mobile_job:self.cancel()
                    if q.telemetry['drops']!=self.drops:
                        self.show('warn','QQ 连接变化，保留中枢和本机任务，不补执行旧消息')
                    self.drops=q.telemetry['drops']
                    self.field.pending=None
                self.status('running' if self.job else 'listening')
                if not self.job and (self.native or self.warm_task) and time.monotonic()-self.touch>1800 and not self.control.locked():
                    async with self.control:
                        if not self.job:
                            await self.take_preconnect()
                            await self.reset_client()
                await asyncio.sleep(.5)
            if not self.ending:self.show('warn','本班已到期，停止接收')
        finally:
            self.ending=True
            self.running=False
            self.authorized=False
            self.status('closing')
            try:
                if self.job:
                    self.cancel()
                    await asyncio.gather(self.job,return_exceptions=True)
                await self.endpoint.close()
                await self.field.close()
                await self.take_preconnect()
                if self.warm_view:await asyncio.gather(self.warm_view,return_exceptions=True)
                if hmi.renderer:
                    await hmi.renderer.close()
                    hmi.renderer=None
                await self.reset_client()
                if transport:
                    transport.cancel()
                    await asyncio.gather(transport,return_exceptions=True)
                if self.qq:await self.qq.close()
            finally:
                if handle:handle.Close()
                self.status('closed')
