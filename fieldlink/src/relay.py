"""Local operator lease. One owner, one active request, no replay."""
import asyncio, contextlib, time, re
import tempfile
import transfers
import hmi,phone
from policy import QQGate
import win32file, win32con
from common import ROOT,HOME,Path,json,ms,state,keyhash,save,os,scrub,code
from native import Native,Halt
from monitor_plan import request
from history import History
from channel import QQ,eligible,sent_at

def lock(path):
    return win32file.CreateFile(str(path),win32con.GENERIC_WRITE,0,None,win32con.OPEN_ALWAYS,win32con.FILE_ATTRIBUTE_NORMAL,None)

def projects():
    paths=json.loads((HOME/'projects.json').read_text('utf-8-sig'))
    return [p for s in paths if (p:=Path(s)).is_absolute() and p.is_dir() and p.resolve()==p and not ROOT.parent.is_relative_to(p) and not p.is_relative_to(ROOT.parent) and not HOME.is_relative_to(p) and not p.is_relative_to(HOME)]

summary=phone.summary

def lease():
    if not (HOME/'qq.bound').is_file():raise Halt('请先在电脑运行 configure.py 绑定 QQ')
    try:return lock(HOME/'service.lock')
    except Exception:raise Halt('当前 QQ 由其他接收进程 占用，未连接')

class Relay:
    def __init__(self,root,display,client=Native):
        self.root=root
        self.display=display
        self.client=client
        self.qq=None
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
        self.last_alarm=None
        self.last_attachment=None
    def local_grant(self):
        if self.ending or self.job or self.paused or self.authorized or not self.healthy():return
        self.grant_at=ms()
        self.authorized=True
        self.show('stage','项目开发已授权 · 等待消息')
        self.show('log','本班授权已生效 · '+self.root.name+' · PLC 专项操作通过绑定 QQ 确认')
    def show(self,k,s):
        if k=='stage':self.stage=s
        self.display(k,s)
    def status(self,phase):
        q=self.qq
        state('service',phase,version='0.4.2',profile='workspace-write',authorized=self.authorized,grant_at=self.grant_at,pid=os.getpid(),project=self.root.name,online=bool(q and q.online),
            busy=bool(self.job),paused=self.paused,stage=self.stage,received=self.count,until=self.until,
            last=self.last_id,heartbeat=q.telemetry.get('last_heartbeat',0) if q else 0,
            drops=q.telemetry.get('drops',0) if q else 0,thread=keyhash(self.thread)[:12] if self.thread else None)
    def progress(self):
        seconds=int(time.monotonic()-self.started) if self.job else 0
        state='等待电脑端核实' if self.paused else self.stage
        session=self.title or ('对话 '+self.thread[-6:] if self.thread else '新对话')
        return (self.root.name+('  ·  本班已授权' if self.authorized else '  ·  等待电脑授权')+'\n'+session+
                '\n\n'+state+('  ·  '+str(seconds)+' 秒' if self.job else '')+
                '\n剩余 '+str(self.limit-self.count)+' 条'+('  ·  任务 '+self.last_id if self.last_id else ''))
    def restore(self):
        if not self.saved.exists():return
        data=json.loads(self.saved.read_text('utf8'))
        if data['root']!=str(self.root) or data['owner']!=keyhash(self.qq.owner):raise Halt('历史会话归属不符，请新建对话')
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
            await self.reset_client()
            if not self.healthy():raise Halt('连接变化，请核实')
            save(self.saved,dict(root=str(self.root),thread=sid,owner=keyhash(self.qq.owner),
                title=item['title'],last_turn=turn))
            self.thread=sid;self.title=item['title'];self.last_turn=turn
            self.last_alarm=None
            self.last='';self.offset=0;self.revision+=1
            self.show('session',sid)
            self.show('log','已选择 '+self.title+' · 如原对话被占用，将从已完成轮次创建手机分支')
            self.show('stage','等待消息')
        finally:self.changing=False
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
        self.native=self.client(self.root,self.show)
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
            self.last_turn=self.native.last_turn
            self.title='手机分支 · '+self.thread[-6:]
            self.show('session',self.thread)
            self.show('log','原对话由另一客户端占用，已接续最后一轮完成的上下文。后续消息使用独立手机分支。')
        self.remember()
    async def new(self):
        if self.job or self.paused:return False
        await self.reset_client()
        self.saved.unlink(missing_ok=True)
        self.last_attachment=None
        self.last_alarm=None
        self.thread=None;self.last='';self.offset=0;self.title='';self.last_turn=None;self.revision+=1
        self.show('session','')
        self.show('stage','已新建，等待消息')
        return True
    async def local_reset(self,verified=False):
        async with self.control:
            if self.ending or self.job:return
            if verified:await self.release()
            else:await self.new()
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
        if self.ending or q is not self.qq or not q.online or q.fatal or not eligible(e,q.owner):return
        sent=sent_at(e.timestamp)
        if not (self.since<=recv<self.until and sent//1000>=self.since//1000 and -3000<=recv-sent<=90000):return
        seen=HOME/'seen';seen.mkdir(exist_ok=True)
        token=keyhash(q.owner,e.message_id)
        try:(seen/token).touch(exist_ok=False)
        except FileExistsError:return
        revision=self.revision;changing=self.changing
        async with self.control:
            if self.ending:return
            try:
                if (revision!=self.revision or changing) and e.content.strip() not in ('停止接收','停止','停止任务'):
                    await self.reply(e,'正在切换对话，本条未执行。请先发送「当前位置」核实。');return
                await self.route(e,recv,token)
            except Exception as ex:
                self.show('warn','指令或回执异常 · '+code(ex)+'，请核实')
    async def route(self,e,recv,token):
        text='' if e.attachments else (e.content or '').strip()
        if text=='停止接收':
            self.ending=True;self.cancel()
            return
        if text in ('进度','后台状态','当前位置','当前对话','权限状态'):
            await self.reply(e,self.progress());return
        if text in ('停止','停止任务'):
            active=self.cancel()
            await self.reply(e,'已请求中断，请核实执行结果。' if active else '没有执行中的任务。');return
        if not self.authorized or recv<self.grant_at or sent_at(e.timestamp)//1000<self.grant_at//1000:
            await self.reply(e,'请先在电脑端授权本班。本条未执行，不会自动重发。');return
        if await self.gate.consume(e,recv):return
        if text in ('功能','帮助','使用说明'):
            await self.reply(e,'Skydive FieldLink R7  ·  '+self.root.name+'\n\nHMI 画面\n实时查询　HMI 报警页截图\n离线预览　离线主页截图  /  离线报警页截图\n发「原图」查看本班上次采集的原始画面。\n\n对话与进度\n对话列表  /  进入对话 1  /  新对话\n进度  /  详情  /  继续显示  /  停止\n\n文件与语音\n共享文件  /  分析附件  /  发文件 相对路径\n确认测试  /  停止接收')
            return
        if text in ('详情','继续显示'):
            if text=='详情':self.offset=0
            part=self.last[self.offset:self.offset+1200]
            end=self.offset+len(part)
            await self.reply(e,(part or '本次没有更多内容。')+('\n发送「继续显示」查看下一段。' if end<len(self.last) else ''))
            self.offset=end;return
        if self.paused:
            await self.reply(e,'上次任务待核实，未派发。请在电脑面板处理。');return
        if self.job:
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
            await self.reply(e,'请发送 1 到 6000 字的文字。');return
        if self.count>=self.limit:
            await self.reply(e,'本次接收已达配额，请在电脑重新开启。');return
        if not self.healthy():return
        self.count+=1;self.started=time.monotonic();self.last_id=token[:8]
        self.stage='确认收到消息'
        self.last='';self.offset=0
        self.job=asyncio.create_task(self.one(e,text,recv))
        self.job.add_done_callback(self.done)
    def healthy(self):
        q=self.qq
        return (not self.ending and ms()<self.until and q.online and not q.fatal and q.telemetry['drops']==self.drops and
                ms()-max(self.since,q.telemetry.get('last_heartbeat',0))<125000)
    def cancel(self):
        if not self.job or self.job.done():return False
        if not self.job.cancelling():self.job.cancel()
        return True
    def done(self,job):
        if self.job is job:self.job=None
        self.touch=time.monotonic()
        if not job.cancelled() and job.exception():self.hold('执行记录异常')
        self.show('stage','等待核实' if self.paused else '等待消息')
    async def alarm(self,e,text,record,save_step,history,offline=None):
        record['kind']='hmi_original' if history else 'hmi_offline' if offline else 'hmi_alarm'
        record['image_delivery']='not_sent'
        save_step('capturing')
        image=None
        if history:
            if self.last_alarm and (text!='上次报警截图' or '报警' in self.last_alarm[2]):
                at,image,label=self.last_alarm
                record.update(captured=at,original_label=label)
                body='HMI  ·  历史原图（'+label+'）\n采集于 '+phone.stamp(at)+'，非当前画面。'
            else:body='本班还没有符合要求的 HMI 原图。'
            self.last=body
        else:
            try:
                if offline:
                    image=await hmi.capture_offline(self.root,self.gate.live,self.show,record,offline)
                    label='离线主页' if offline=='home' else '离线报警页'
                    self.last_alarm=(record['captured'],image,label)
                    body='HMI  ·  '+label+'\n仅供查看布局，未连接 PLC。'
                    body+='\n'+('画面数值无效。' if offline=='home' else '无法据此判断现场有无报警。')
                    self.last=body
                else:
                    raw,v,image=await hmi.capture(self.root,self.gate.live,self.show,record)
                    if '原图' in text:image=raw;record['layout']='original'
                    self.last_alarm=(v['at'],raw,'实时报警页')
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
                if self.last_alarm:body+='\n可发「原图」查看 '+phone.stamp(self.last_alarm[0])+' 的历史画面（'+self.last_alarm[2]+'）。'
                self.last=body
                self.show('warn',code(exc)+' · '+scrub(str(exc))[:180])
        self.show('answer',self.last)
        record['execution']='complete' if image else 'unverified'
        save_step('delivering')
        if not self.gate.live():raise Halt('授权或连接已失效')
        if image:
            self.show('stage','发送 HMI 截图')
            record['image_delivery']='unknown'
            save_step('delivering')
            try:
                record['outbound']=await asyncio.wait_for(transfers.send_png(self.qq,e,2,image,self.gate.live),35)
                record['image_delivery']='acknowledged'
                if not history and not offline and record.get('layout')=='card':body+='\n发「原图」可单独查看完整画面。'
            except Exception as exc:
                record['media_error']=code(exc)
                body+='\n\n图片投递未核实，未自动重发。可发「原图」取回本次画面。'
            save_step('delivering')
        record['ack']=await self.reply(e,body,3 if image else 2)
        record['delivery']='acknowledged'
        save_step('partial' if record.get('media_error') else record['execution'])
        self.show('ack','QQ 图片及文字已确认' if record.get('outbound') else 'QQ 文字已确认')
    async def one(self,e,text,recv):
        record=dict(id=self.last_id,project=self.root.name,received=recv)
        self.gate.begin(e)
        history=not e.attachments and text in ('原图','上次原图','上次截图','上次报警截图')
        offline=hmi.offline_intent(text) if not e.attachments else None
        alarm=not e.attachments and (history or offline or hmi.intent(text))
        special=bool(e.attachments) or transfers.special(text) or text=='确认测试'
        temp=None
        path=HOME/('task-'+str(recv)+'-'+self.last_id+'.json')
        phase='received'
        def save_step(name):
            nonlocal phase
            phase=name;record.update(state=name,elapsed_ms=ms()-recv)
            save(path,record)
        try:
            self.show('user',scrub(text) if text else '收到语音或附件')
            self.show('stage','确认收到消息')
            save_step('received')
            if e.attachments or text not in ('收发测试','多媒体测试','素材测试'):
                notice=('正在读取 HMI 报警页…' if not history else '正在核对上次截图…') if alarm else self.root.name+'  ·  已收到，正在处理'
                if offline:notice='正在生成 HMI 离线预览…'
                record['receipt']=await self.reply(e,notice)
            if alarm:
                await self.alarm(e,text,record,save_step,history,offline)
                return
            image=None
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
                    answer,text,image=await transfers.prepare(self,e,text,record,Path(temp.name))
                if not self.gate.live():raise Halt('本班授权或连接已失效')
                if answer is not None:
                    self.last=scrub(answer);self.offset=0
                    self.show('answer',self.last)
                    record['ack']=await self.reply(e,summary(self.last),self.gate.sequence)
                    record['delivery']='acknowledged'
                    save_step('complete' if 'samples' not in record or sum(bool(v.get('confirmed')) for v in record['samples'].values())==4 else 'partial')
                    return
            save_step('starting')
            async with asyncio.timeout(1200):
                previous=self.thread
                await self.ready(text,special,special and record.get('kind')!='voice')
                self.native.image=image
                if previous and previous!=self.thread and getattr(self.native,'forked_from',None):
                    record['branch']={'reason':'active_writer','source':keyhash(previous)[:12],'thread':keyhash(self.thread)[:12]}
                if not self.healthy():raise Halt('接收状态改变')
                save(self.issue,dict(id=self.last_id,project=self.root.name,at=ms(),reason='执行结果待核实'))
                save_step('working')
                result=await self.native.work(text)
                if not special:
                    self.last_turn=getattr(self.native,'last_turn',None)
                    self.remember()
            raw_result=result
            result=scrub(result)
            if record.get('kind')=='voice':result='语音识别 · '+scrub(text)[:110]+'\n'+result
            self.last=phone.plain(result);self.offset=0
            self.show('answer',result)
            record['tools']=self.native.calls
            record['approvals']=getattr(self.native,'prompts',[])
            proof=getattr(self.native,'proof',None)
            record['navigation']=proof.steps if proof else []
            failed=any(s!='completed' for _,s in self.native.calls)
            outcome='partial' if failed else 'complete'
            if proof and proof.wants and not proof.monitor:outcome='unverified'
            if proof and proof.monitor:record['monitor_verified']=True
            if proof and proof.blocked:outcome='stopped'
            record['execution']=outcome
            save_step('delivering')
            self.show('stage','返回 QQ')
            if not self.healthy():raise Halt('连接已改变，结果保留在电脑端')
            event=self.gate.event;seq=self.gate.sequence
            media=None
            if not special and transfers.wants_image(text):
                media='missing'
            if media and outcome in ('partial','complete'):
                photo=transfers.requested_image(text,raw_result,self.root,recv,getattr(self.native,'viewed',[]),record)
                if photo:
                    media='unknown'
                    record['image_delivery']=media
                    save_step('delivering')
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
            record['ack']=await self.reply(event,body,seq)
            record['delivery']='acknowledged'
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
            if self.native and phase!='media' and not alarm:
                record['approvals']=getattr(self.native,'prompts',[])
                if hasattr(self.native,'proof'):record['navigation']=self.native.proof.steps
            if phase=='delivering':record['delivery']='unknown'
            if phase in ('working','delivering','complete') and not alarm:self.hold(why)
            else:self.show('warn',why+' · 本条未提交执行')
            if self.native and not alarm:await self.native.interrupt()
            if phase in ('starting','working','media') and self.healthy():
                with contextlib.suppress(Exception):
                    await self.reply(self.gate.event,why+('，请在电脑端核实。' if self.paused else '，本条未完成。')+' 不会自动重发。',self.gate.sequence)
            save_step('stopped')
            if not alarm:await self.reset_client()
        finally:
            if special and self.native and self.native.limited:await self.reset_client()
            if temp:temp.cleanup()
            self.gate.event=None
    async def run(self):
        handle=lease()
        try:
            self.show('stage','连接本人 QQ')
            self.qq=QQ(self.handle)
            await asyncio.wait_for(self.qq.open(),45)
            self.since=ms();self.until=self.since+28800000
            self.drops=self.qq.telemetry['drops']
            try:self.restore()
            except Halt as exc:self.show('warn',str(exc))
            self.show('online',str(self.until))
            self.show('stage','等待核实' if self.paused else '请在电脑端授权本班')
            if self.paused:self.show('warn','发现上次未决记录，需要在电脑端核实')
            while self.healthy():
                self.status('running' if self.job else 'listening')
                if not self.job and self.native and time.monotonic()-self.touch>1800 and not self.control.locked():
                    async with self.control:
                        if not self.job:await self.reset_client()
                await asyncio.sleep(.7)
            if not self.ending:self.show('warn','班次到期或 QQ 连接中断，停止接收')
        finally:
            self.ending=True
            self.authorized=False
            try:
                if self.job:
                    self.cancel()
                    await asyncio.gather(self.job,return_exceptions=True)
                await self.reset_client()
                if self.qq:await self.qq.close()
            finally:
                handle.Close()
                self.status('closed')
