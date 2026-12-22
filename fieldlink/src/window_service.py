"""Desktop branch of the project executor. No independent listener, model or write lease."""
from adapters import servers as adapter_servers
import asyncio, json, re, tomllib, uuid
from pathlib import Path
from common import ROOT,ms,scrub,keyhash
from native import Halt

APPS=json.loads((ROOT/'windows.json').read_text('utf8'))
OPS=('read','verify','wait','press','type','scroll')
MUTATING={'press','type','scroll'}
TESTS=('visible','enabled','disabled','absent','on','off','mixed','value')
CAPS=('find','state','execute','action','wait','verify')

def driver():
    # Import only on grant. The intent model never has a raw desktop endpoint.
    from codex_freefall import WindowsBridge, RELEASE
    from desktop_runtime import Runtime
    class BoundRuntime(Runtime):
        guard=None
        def check(self):
            if self.guard:self.guard()
            super().check()
    if RELEASE!='9.0.0':raise Halt('本机桌面版本不匹配')
    bridge=WindowsBridge()
    bridge.r9=BoundRuntime(bridge)
    return bridge.r9

def check_policy(names):
    config=adapter_servers()['freefall']
    if not config.get('enabled',True):raise Halt('Freefall 已禁用')
    for name in names:
        tool='freefall_'+name
        mode=config.get('tools',{}).get(tool,{}).get('approval_mode',config.get('default_tools_approval_mode'))
        if (mode in ('prompt','writes') or tool in config.get('disabled_tools',[]) or
                ('enabled_tools' in config and tool not in config['enabled_tools'])):
            raise Halt('当前工具权限不包含 '+tool)

# Unlisted programs can provide UI evidence and non-destructive navigation.
# Higher privileges come exclusively from the local capability profile.
ROLES=('button','combobox','document','checkbox','field','list','listitem','menuitem','radio',
       'row','table','tab','text','tree','treeitem','link','cell','slider','pane','group','statusbar')
PROTECTED={'qq','wechat','weixin','codex','python','pythonw','cmd','powershell','pwsh','windowsterminal',
           'conhost','explorer','regedit','taskmgr','credentialuibroker','consent','logonui','securityhealthsystray',
           'chrome','msedge','firefox','iexplore','siemens.automation.portal','inoproshop','easybuilder pro',
           'keepass','keepassxc','1password','bitwarden','mstsc','runas','mmc','control','rundll32','systemsettings'}
def profile(app):
    if app in APPS:return APPS[app]
    if (not re.fullmatch(r'[\w][\w. ()+-]{0,123}',app) or app in PROTECTED
        or app.endswith((' ','.','.exe')) or app.startswith(('siemens.','plcsim','schneider.'))):
        raise Halt('该窗口须走专用接口或不允许远程访问')
    return dict(label=app,roles=ROLES,navigation=['tab'],scroll=True)
def check_scope(app,text,rec):
    profile(app)
    if app not in APPS and not re.search(r'(?<![\w.-])'+re.escape(app)+r'(?:\.exe)?(?![\w.-])',text,re.I):
        raise Halt('通用窗口需要原请求中给出准确的进程名')
    if rec.get('app_scope') is not None and app not in rec['app_scope']:raise Halt('窗口不属于本次明确范围')

def norm(item):
    if not isinstance(item,dict) or set(item)-{'app','title','op','role','name','id','layer','expect','value','after_role','dialog'}:
        raise Halt('桌面计划字段无效')
    if any(not isinstance(x,str) or not x.isprintable() or len(x)>220 for x in item.values()):
        raise Halt('需要单行控件名及属性')
    app=item.get('app','').casefold().removesuffix('.exe')
    spec=profile(app)
    op=item.get('op')
    role=item.get('role','').casefold()
    if op not in OPS or role not in spec['roles'] or not item.get('name','').strip():
        raise Halt('请核实软件、控件名、角色或操作')
    result=dict(item,app=app,role=role)
    if 'after_role' in result:result['after_role']=result['after_role'].casefold()
    return result

def make_step(item,token,allow,text):
    """Accept typed UI goals. Never accept raw command lines, pixels, receipts or process IDs."""
    from desktop_contract import Step
    app,op,role=item['app'],item['op'],item['role']
    spec=profile(app)
    if op in MUTATING and not allow:raise Halt('本次任务仅允许读取界面')
    control=dict(name=item['name'],role=role)
    for source,key in [('id','automation_id'),('dialog','dialog'),('layer','layer')]:
        if item.get(source):control[key]=item[source]
    value=item.get('value','')
    expected=item.get('expect','')
    goal=None
    if op in ('verify','wait','press','scroll'):
        if expected in TESTS:
            goal=dict(control=control,test=expected)
            if expected=='value':goal['value']=value
        elif expected:
            goal=dict(control=dict(name=expected,role=item.get('after_role','')))
        else:raise Halt('必须明确操作后的验收条件')
    if op=='press':
        if role not in spec.get('navigation',[]):raise Halt('该控件未开放导航')
        if role=='checkbox' and expected not in ('on','off'):raise Halt('开关需指定目标状态')
        if role=='menuitem':
            if control.get('layer','main')!='main':raise Halt('只允许顶层菜单导航')
            control['layer']='main'
    if op=='scroll' and (not spec.get('scroll') or not re.fullmatch(r'-?[1-9]\d?',value) or expected in TESTS):
        raise Halt('滚动需要声明步长和新的可见控件')
    if op=='type' and (role not in spec.get('entry',[]) or not value or value not in text):
        raise Halt('输入只允许原请求中明确给出的文字及授权空白字段')
    if op in ('read','type') and expected or op=='read' and value:raise Halt('读取或输入不能夹带其他条件')
    try:
        return Step(target=token,op=op,control=control if op not in ('wait','verify') else None,
                    text=value if op=='type' else '',wheel=int(value) if op=='scroll' else 0,
                    expect=goal,skip_if_satisfied=op in MUTATING)
    except ValueError:raise Halt('目标属性、输入内容或操作条件不完整') from None

def view(e):
    """Only UI metadata and discrete states leave the process by default."""
    keys=('name','role','automation_id','enabled','layer','state')
    if e.get('role')=='checkbox':keys+=('dialog',)
    data={k:scrub(v)[:160] if isinstance(v,str) else v for k,v in e.items() if k in keys}
    if e.get('role')=='combobox' and e.get('value'):data['value']=scrub(e['value'])[:90]
    return data

def checked_evidence(res,steps,windows):
    if not isinstance(res,dict) or res.get('status')!='completed' or res.get('verified') is not True:
        raise Halt('桌面计划未完整通过核验')
    if len(res.get('steps',[]))!=len(steps) or res.get('pending_index') is not None:
        raise Halt('桌面步骤回执不完整')
    out=[]
    for i,(step,ev) in enumerate(zip(steps,res['steps'])):
        w=windows[step.target]
        state=ev.get('verification')
        if (ev.get('index')!=i or ev.get('op')!=step.op or ev.get('target')!=step.target or ev.get('pid')!=w['pid']
                or state not in (('already_satisfied','ui_verified') if step.writes else ('observed',))
                or type(ev.get('after_seq')) is not int or type(ev.get('before_seq')) is not int
                or ev['after_seq']<ev['before_seq'] or state=='ui_verified' and ev['after_seq']==ev['before_seq']):
            raise Halt('窗口或步骤回读不匹配')
        goal=step.goal()
        obj=ev.get('observed')
        ctl=goal.control
        if ev.get('condition')!=goal.test:raise Halt('验收属性不符')
        if goal.test=='absent':
            if obj is not None:raise Halt('仍可见目标')
            data=dict(name=ctl.name,absent=True)
        else:
            if not isinstance(obj,dict):raise Halt('没有控件回读')
            for k,v in [('role',ctl.role),('name',ctl.name),('automation_id',ctl.automation_id),('layer',ctl.layer),('dialog',ctl.dialog)]:
                if v and obj.get(k)!=v:raise Halt('回读对象不一致')
            if (goal.test in ('on','off','mixed') and obj.get('state')!=goal.test
                or goal.test in ('enabled','disabled') and obj.get('enabled') is not (goal.test=='enabled')
                or goal.test=='value' and obj.get('value')!=goal.value):
                raise Halt('实际属性不符合验收条件')
            data=view(obj)
        out.append(dict(app=w['app'],op=step.op,verified_by=state,condition=goal.test,control=data,
                        at=ev['sampled_at_ms'],step_ms=ev['ms']))
    return out

def render(rows):
    lines=[]
    for row in rows:
        obj=row['control']
        state={'on':'已开启','off':'已关闭','mixed':'部分选中'}.get(obj.get('state'))
        status=state or obj.get('value') or ('不可见' if obj.get('absent') else
                   '值已回读' if row['condition']=='value' else '可用' if obj.get('enabled') else '不可用')
        action={'observed':'','already_satisfied':' · 原已满足','ui_verified':' · 已回读'}[row['verified_by']]
        lines.append(f"{profile(row['app'])['label']} · {obj['name']}  {status}{action}")
    return '\n'.join(lines)

class MissingEvidence(Halt):pass

class Windows:
    def __init__(self,skydive):
        self.sk=skydive
        self.engine=None
        self.warm=None
        self.id=''
        self.uses=0
        self.last=None
        self.busy=False
        self.error=None
        self.claim=None
        self.discovery=None
    def prepare(self):
        if not self.engine and not self.warm and self.sk.live():
            self.warm=asyncio.create_task(self.start())
    async def start(self):
        try:
            self.engine=await asyncio.to_thread(driver)
            self.id=uuid.uuid4().hex[:12]
            self.error=None
        except Exception as exc:self.error=type(exc).__name__
    def status(self):
        return dict(desktop_executor=self.id,desktop_jobs=self.uses,desktop_version='9.0.0',
                    desktop_state='busy' if self.busy else 'ready' if self.engine else 'failed' if self.error else 'starting' if self.warm else 'idle')
    async def close(self):
        if self.warm:await asyncio.gather(self.warm,return_exceptions=True)
        if self.engine:
            self.engine.stop()
            if hasattr(self.engine,'close_ocr'):await self.engine.close_ocr()
        self.__init__(self.sk)
    def check(self,stamp):
        if self.claim:
            r=self.sk.r
            ok=(self.sk.root==r.root and not r.changing and r.gate.live() and not r.paused and r.owns_desktop(self.claim))
        else:ok=self.sk.live()
        if not ok or self.sk.stamp()!=stamp:raise Halt('班次、工程或权限已变化')
    async def ordered(self,field,rec,items,text,inspect=False):
        if self.busy or self.sk.busy:raise Halt('现场执行器正在工作，不排队')
        field.check(rec['field_service'])
        if not items or not isinstance(items,list):raise Halt('缺少窗口目标')
        stamp=self.sk.stamp()
        self.check(stamp)
        self.busy=True
        begin=ms()
        was_ready=bool(self.engine)
        try:
            self.prepare()
            if self.warm:await asyncio.shield(self.warm)
            self.check(stamp)
            if not self.engine:raise Halt('Freefall R9 尚未就绪')
            self.uses+=1
            rec.update(desktop_executor=self.id,desktop_job=self.uses,desktop_reused=was_ready,
                       dispatch_path='skydive',kind='desktop',desktop_ready_ms=ms()-begin,
                       executor_id=self.sk.sid)
            rec.setdefault('context_before',field.seq)
            raw=[dict(app=app) for app in items] if inspect else [norm(x) for x in items]
            names=list(dict.fromkeys(x['app'] for x in raw))
            for name in names:check_scope(name,text,rec)
            write=any(x.get('op') in MUTATING for x in raw)
            if write and (field.notes and any(x['tool']=='fieldlink_survey' for x in field.notes)
                          or field.change or rec.get('reply_to') or not rec.get('desktop_input')):
                raise Halt('本次没有桌面输入授权，未执行')
            check_policy(['find','state'] if inspect else ['find','execute'])
            if field.receipt:await field.receipt.wait()
            self.check(stamp)
            rt=self.engine
            windows=rt.targets.find(names)['windows']
            for w in windows:w['app']=w['app'].casefold().removesuffix('.exe')
            rec['desktop_find_ms']=ms()-begin-rec['desktop_ready_ms']
            rec['desktop_apps']=list(dict.fromkeys(rec.get('desktop_apps',[])+names))
            if inspect:
                # Never silently substitute a new document after model-assisted discovery.
                if not self.discovery or self.discovery[0]!=rec['id']:
                    self.discovery=(rec['id'],{})
                known=self.discovery[1]
                for app in names:
                    current={rt.targets.get(w['target']).window for w in windows if w['app']==app and w['target']}
                    if app in known and current!=known[app]:raise Halt('窗口在读取期间发生变化')
                    known[app]=current
                def one(w,data):
                    if data.get('pid',w['pid'])!=w['pid']:raise Halt('观察窗口不匹配')
                    self.check(stamp)
                    return dict(app=w['app'],title=scrub(w['title']),at=data['sampled_at_ms'],partial=data['truncated'],
                                controls=[view(e) for e in data['controls'] if e['role'] in profile(w['app'])['roles'] and e['role']!='text'])
                available=[w for w in windows if w['target']]
                keys=[w['target'] for w in available]
                self.check(stamp)
                rt.guard=lambda:self.check(stamp)
                try:
                    snapshots=await rt.states(keys) if hasattr(rt,'states') else [await rt.state(key,150,None,None) for key in keys]
                finally:rt.guard=None
                seen=[one(w,data) for w,data in zip(available,snapshots,strict=True)]
                return dict(windows=seen,absent=[n for n in names if not any(w['app']==n for w in windows)])
            selected={}
            steps=[]
            for item in raw:
                hits=[w for w in windows if w['app']==item['app'] and (not item.get('title') or item['title']==w['title'])]
                if len(hits)!=1 or not hits[0]['target']:raise Halt('未唯一定位 '+profile(item['app'])['label']+' 窗口，未操作')
                w=hits[0]
                if self.discovery and self.discovery[0]==rec['id']:
                    known=self.discovery[1].get(item['app'])
                    if known is not None and rt.targets.get(w['target']).window not in known:
                        raise Halt('窗口已经变化，未执行输入')
                selected[w['target']]=w
                steps.append(make_step(item,w['target'],bool(rec.get('desktop_input')),text))
            fingerprint=keyhash(json.dumps(raw,sort_keys=True,ensure_ascii=False))
            for row in steps:
                if not row.writes:continue
                action=keyhash(json.dumps(row.model_dump(exclude={'target','expect'}),sort_keys=True),
                               str(selected[row.target]['pid']))
                sent=rec.setdefault('desktop_actions',[])
                if action in sent:raise Halt('重复输入已拦截，请核实原结果')
                sent.append(action)
            rid=keyhash(rec['field_service'],rec['source'],rec['id'],str(rec['received']),fingerprint)
            rec['desktop_request']=rid
            rec['desktop_count']=rec.get('desktop_count',0)+len(steps)
            rec.setdefault('dispatch_ms',ms()-rec['received'])
            self.check(stamp)
            if write:
                self.claim=field.r.hold_desktop(rec)
            try:
                rt.guard=lambda:self.check(stamp)
                result=await self.guarded(rt,steps,write,rid,stamp)
                rec['desktop_status']=result.get('status')
                rec['desktop_prepared_ms']=round(result.get('prepare_ms',0))
                rec['desktop_native_ms']=rec.get('desktop_native_ms',0)+round(result.get('elapsed_ms',0))
                rec['desktop_done']=rec.get('desktop_done',0)+len(result.get('steps',[]))
                rec['desktop_attempted']=rec.get('desktop_attempted',False) or result.get('input_attempted') is True
                if result.get('status')!='completed':
                    if write and result.get('input_attempted') is False and result.get('status') in ('blocked','stopped'):
                        field.r.clear_desktop(rec)
                    if not write and result.get('status')=='stopped' and result.get('input_attempted') is False and result.get('issue')=='Expected UI condition not observed':
                        raise MissingEvidence('未观察到预期条件')
                    why='已检测到键鼠接管' if result.get('issue')=='user input' else '请核实窗口和目标控件'
                    raise Halt(f"桌面已停止，已核实 {rec['desktop_done']}/{rec['desktop_count']} 步。{why}。")
                rows=checked_evidence(result,steps,selected)
                self.check(stamp)
                if write:field.r.clear_desktop(rec)
            except BaseException:
                if write and field.r.issue.exists():
                    field.r.paused=True
                    field.r.show('warn','桌面执行中断，请在电脑核实原任务。')
                raise
            finally:
                rt.guard=None
                self.claim=None
            field.check(rec['field_service'])
            field.seq+=1
            rec.update(context_revision=field.seq,verified_ms=ms()-rec['received'],route='freefall')
            self.last=dict(at=ms(),revision=field.seq,source=rec['source'],apps=names,
                           goals=[dict(app=x['app'],role=x['role'],name=x['name']) for x in raw])
            return rows
        finally:
            rec['desktop_ms']=rec.get('desktop_ms',0)+ms()-begin
            self.busy=False
            # Discovery remains bound to this request across adaptive rounds.

    async def guarded(self,runtime,steps,write,rid,stamp):
        operation=asyncio.create_task(runtime.run(steps,'background' if write else 'dry-run',rid if write else '',45000))
        try:
            while not operation.done():
                self.check(stamp)
                await asyncio.wait([operation],timeout=.08)
            return operation.result()
        finally:
            if not operation.done():
                runtime.stop()
                operation.cancel()
                await asyncio.gather(operation,return_exceptions=True)
