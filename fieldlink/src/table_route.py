"""Plan, dispatch and independently verify one offline editor operation."""
from pathlib import Path
import os,re,psutil
from common import ms,save
from native import Halt
from evidence import body,Evidence
from skydive_executor import TOOLS,READ,identity,healthy,status_args
from editor_catalog import target
ACTION={'superplc_connect','superplc_open_project','freefall_tia_navigate'}
LABEL={'freefall_lab_route':'Skydive 核对执行路径','superplc_service_health':'复核工程会话','superplc_status':'核对博途工程、PID 和 PLC','superplc_scan_processes':'查找已开工程',
       'superplc_connect':'关联已打开的博途工程','superplc_open_project':'打开本地工程，等待博途就绪',
       'superplc_online_status':'核对离线状态','freefall_tia_navigate':'打开并核实变量表',
       'freefall_tia_inspect':'回读当前编辑器','superplc_read_block':'批量读取已绑定工程的程序块'}

def choose(scan,p,plc):
    rows=scan.get('processes')
    if not isinstance(rows,list) or scan.get('count')!=len(rows):raise Halt('博途进程清单不完整。')
    if not rows:
        # The MCP may report [] when discovery fails. Never open a second instance on that basis.
        import win32ts
        processes=win32ts.WTSEnumerateProcesses()
        if not processes or not any(x[1]==os.getpid() for x in processes):
            raise Halt('进程清单不可用，未新开工程。')
        if any((x[2] or '').casefold()=='siemens.automation.portal.exe' for x in processes):
            raise Halt('已有博途进程未能匹配，本次没有另开工程。')
        return 'superplc_open_project',dict(project_path=str(p),target_plc_name=plc,mode='open',with_ui=True)
    # TIA V20 window captions can omit .ap20. Accept only the exact absolute
    # stem with a unique local project file, then check the API path and PID.
    titles={p}
    if [x for x in p.parent.glob(p.stem+'.ap*') if re.fullmatch(r'\.ap\d{2}',x.suffix,re.I)]==[p]:
        titles.add(p.with_suffix(''))
    hits=[r['pid'] for r in rows if type(r.get('pid')) is int and r['pid']>0 and r.get('has_window_title')
          and Path(str(r.get('project') or '').strip()) in titles]
    if len(hits)!=1:raise Halt('无法唯一核对已开工程的完整路径，未切换或新开。')
    return 'superplc_connect',dict(target_pid=hits[0],target_plc_name=plc)


def network_reply(title,plc,summary):
    header=title+'已打开 · 离线'
    missing=header+'\n已核实网络视图，设备清单未能交叉核实。'
    if not isinstance(summary,dict):return missing
    names=summary.get('devices');nets=summary.get('subnets')
    for values in (names,nets):
        if (not isinstance(values,list) or len(values)>256 or
            any(not isinstance(v,str) or not re.fullmatch(r'[\w ./()+\-]{1,80}',v) for v in values)
            or len(values)!=len(set(values))):return missing
    if plc not in names:return missing
    cpu=summary.get('cpu')
    model='  ·  '+cpu if isinstance(cpu,str) and re.fullmatch(r'[\w ./()+\-]{1,45}',cpu) else ''
    lines=[header,f'组态中有 {len(names)} 台设备，{len(nets)} 个子网。',plc+model]
    if nets:lines.append('子网  '+'、'.join(nets[:3])[:96])
    other=[v for v in names if v!=plc]
    if other:
        lines.append('')
        for i in range(0,min(8,len(other)),2):
            lines.append('  ·  '.join(other[i:i+2]))
        if len(other)>8:lines.append(f'另有 {len(other)-8} 台设备')
    return '\n'.join(lines)


class EditorRun:
    def __init__(self,r,spec,record,save_step):
        self.r=r;self.spec=spec;self.rec=record;self.save_step=save_step
        self.executor=r.skydive
        self.view=spec['view']
        self.label=self.view.title
        self.feedback=None
        self.uncertain=self.journaled=False
        self.observed_steps=[]
        self.status_options=None
        record.update(kind='offline_'+self.view.kind,connection='existing')
        for key in ('tools','tool_times','approvals'):record.setdefault(key,[])
        self.previous=list(record.get('navigation',[]))
        if self.view.kind=='table':record['table']=self.view.target

    async def verify_context(self,pre,p):
        stamp=identity(healthy(await self.call('superplc_service_health')))
        if (stamp!=pre['identity'] or Path(stamp[3])!=p or stamp[4]!=self.spec['plc']
                or psutil.Process(stamp[2]).create_time()!=pre['birth']):
            raise Halt('工程服务、目标或进程已变化，已作废上下文。本条未派发。')
        return dict(project_path=str(p),pid=stamp[2],plc=stamp[4])

    async def read_active(self,p):
        """Use only session identity for observations. Never issue a navigation scope here."""
        ctx=self.executor.context
        if not ctx:return
        ident=await self.verify_context(ctx,p)
        observer=Evidence(self.r.root)
        observer.reset('',0)
        self.proof=observer
        try:
            v=(await self.call('superplc_online_status'))['result']
            self.online=v.get('online_state')
            if self.online not in (('Offline','Online') if self.view.kind=='observe' else ('Offline',)) or v.get('plc_name')!=ident['plc']:
                raise Halt('工程未核实为离线。没有改变连接或执行导航。')
            current=await self.call('freefall_tia_inspect',**ident)
            await self.verify_context(ctx,p)
            self.rec.update(identity_reused=True,context_age_ms=ms()-ctx['at'])
            view=self.view
            if view.kind=='block' and view.live_block(current):view=view.resolve(current)
            if view.matches(current) and self.spec.get('position','keep')=='keep':
                route=await self.call('freefall_lab_route',dedicated=True,locatable=False,visual=False,blocked=False)
                if route.get('route')!='dedicated_mcp':raise Halt('未能确认只读执行路径。')
                self.rec.update(route='dedicated_mcp',context_reused=True,context_mode='verified_read',
                                navigation=observer.steps,verified_ms=max(0,ms()-self.rec['received']))
                if view.kind=='block':self.rec['block_number_changed']=view.target!=self.view.target
                observer.steps[-1].update(method='already_active',verified_by=view.marker)
                return self.reply(view,current,True)
            # Same PID + fully prepared input plan. The navigator still re-locates
            # the target and checks the active editor immediately before acting.
            if self.prepared:self.observation=current
        finally:
            self.observed_steps=observer.steps
            observer.revoke()
            self.proof=self.client.proof

    async def connection(self,p):
        pre=self.prepared
        if pre and not self.executor.snapshot()['prepared']:
            # The binding may expire while the active editor is being read.
            self.observation=self.prepared=self.executor.next=pre=None
        if pre:
            self.executor.next=None
            if not self.observation:await self.verify_context(pre,p)
            if not self.proof.binding or self.proof.binding['at']!=pre['at']:
                raise Halt('工程状态记录不匹配。')
            self.rec.update(context_reused=True,context_mode='prepared',context_age_ms=ms()-pre['at'],preflight_ms=pre['cost'])
            return pre['connection']
        self.rec['context_mode']='fresh'
        return (await self.call('superplc_status'))['connection']

    def check(self):
        if not self.r.gate.live() or self.client.grant!=self.r.until:raise Halt('当前授权或连接已失效。')

    async def call(self,tool,**args):
        self.check()
        if tool=='superplc_status':
            if self.status_options is None:
                healthy(await self.call('superplc_service_health'))
            args=dict(self.status_options or {})
        if tool=='freefall_lab_route':
            from adapters import route
            return route(**args)
        server=next((k for k,v in TOOLS.items() if tool in v),None)
        if not server:raise Halt('超出快捷查询范围。')
        self.r.show('stage',LABEL[tool].replace('变量表',self.label))
        self.rec['current_tool']=tool
        self.save_step('working')
        start=ms()
        status='unknown'
        if tool in ACTION:
            if not self.journaled and self.r.issue.exists():raise Halt('发现未核实记录，未派发操作。')
            save(self.r.issue,dict(id=self.r.last_id,project=self.r.root.name,at=start,reason=self.label+'导航待核实'))
            self.journaled=True
            self.uncertain=True
        try:
            result=await self.executor.raw(server,tool,args,125 if tool=='superplc_open_project' else 65)
            if tool=='superplc_service_health':
                data=body(dict(result=result))
                if not data:raise Halt('执行路由或工程服务无有效回读。')
                if tool=='superplc_service_health':self.status_options=status_args(data)
                status='completed'
                return data
            item=dict(server=server,tool=tool,arguments=args,status='completed',result=result)
            data=body(item)
            if tool=='superplc_status':
                self.rec['status_lean']=(data.get('data') or {}).get('tree_preview_included') is False
            if tool=='freefall_tia_inspect' and data.get('editor_only') is True:self.rec['editor_only']=True
            if tool=='freefall_tia_inspect' and data.get('checked_path') is True:self.rec['checked_path']=True
            if tool=='freefall_tia_inspect' and data.get('read_waits') in (1,2):
                self.rec['read_waits']=self.rec.get('read_waits',0)+data['read_waits']
            status=self.proof.observe(item)
            if tool=='freefall_tia_navigate':
                saved=sum(s.get('reused_row') is True for s in data.get('steps',[]))
                if saved:self.rec['ancestor_reuse']=self.rec.get('ancestor_reuse',0)+saved
                if type(data.get('focus_ms')) is int:
                    self.rec['focus_ms']=self.rec.get('focus_ms',0)+data['focus_ms']
                steps=args.get('steps') or []
                if steps:
                    op=steps[-1].get('op')
                    stage={'expand':'branch','open':'open','viewport':'viewport'}.get(op)
                    if stage:
                        self.rec[stage+'_wall_ms']=max(0,ms()-start)
                        self.rec[stage+'_focus_ms']=data.get('focus_ms',0)
                self.rec.setdefault('navigation_times',[]).extend(dict(op=step['op'],ms=round(step['ms'])) for step in data.get('steps',[])
                    if step.get('op') in ('project','expand','open','tag_table','network','viewport') and type(step.get('ms')) in (int,float))
            if status!='completed':
                last=self.proof.steps[-1] if self.proof.steps else {}
                if (tool=='freefall_tia_navigate' and last.get('tool')==tool and not self.proof.unknown
                        and (last.get('input_attempted') is False or last.get('table_not_clicked'))
                        and not re.search('user input|operator input|stop requested',str(data.get('issue')),re.I)):
                    self.uncertain=False
                if self.proof.blocked:raise Halt(self.proof.finish(''))
                raise Halt(LABEL[tool].replace('变量表',self.label)+'未通过核实。')
            self.check()
            if tool=='freefall_tia_navigate' and any(s.get('op')=='open' for s in data.get('steps',[])):
                self.rec['opened_ms']=max(0,ms()-self.rec['received'])
            if tool=='freefall_tia_navigate':self.uncertain=False
            return data if server=='freefall' else data['data']
        finally:
            self.rec['tools'].append([tool,status])
            self.rec['tool_times'].append(dict(tool=tool,at=start,elapsed_ms=max(0,ms()-start)))
            self.r.show('tool',tool+' · '+status)

    async def navigate(self,p):
        s=self.spec
        plc=s['plc']
        self.observation=None
        answer=await self.read_active(p)
        if answer:return answer
        c=await self.connection(p)
        attached=None
        if c.get('plc_connected') is False:
            if s.get('existing_only'):raise Halt('当前没有匹配的已连接工程，未打开或切换工程。')
            if c.get('project_path') or c.get('selected_pid') or c.get('hmi_connected') or c.get('project_name'):
                raise Halt('现有工程连接状态不明确，未切换。')
            scan=await self.call('superplc_scan_processes')
            op,args=choose(scan,p,plc)
            if target(self.r.root,s)!=p:raise Halt('工程绑定已变。')
            self.rec['connection']='attach' if op=='superplc_connect' else 'open'
            attached=args.get('target_pid')
            await self.call(op,**args)
            await self.call('superplc_status')
        b=self.proof.binding
        if not b or Path(b['path'])!=p or b['plc']!=plc or (attached and b['pid']!=attached):
            raise Halt('当前项目、PLC 或进程不匹配，未切换。')
        self.uncertain=False
        v=(await self.call('superplc_online_status'))['result']
        self.online=v.get('online_state')
        if (self.online not in (('Offline','Online') if self.view.kind=='observe' else ('Offline',)) or v.get('plc_name')!=plc or not self.proof.path.is_file()):
            raise Halt('未核实离线状态，不会自动断开或连接设备。')
        ident=dict(project_path=str(p),pid=b['pid'],plc=plc)
        view=self.view
        # Never carry an earlier observation, UI control or coordinate between jobs.
        current=self.observation or await self.call('freefall_tia_inspect',**ident)
        if view.kind=='block' and view.live_block(current):
            view=view.resolve(current)
        ready=view.matches(current)
        position=s.get('position','keep')
        read_only=ready and position=='keep'
        route=await self.call('freefall_lab_route',dedicated=read_only,locatable=not read_only,visual=False,blocked=False)
        expected='dedicated_mcp' if read_only else 'freefall'
        if route.get('route')!=expected:raise Halt('Skydive 未确认可用执行路径，已停止。')
        self.rec['route']=expected
        if view.kind=='block':
            if not view.live_block(current):
                # Resolve a closed folder without ever submitting an unverified block number.
                if target(self.r.root,s)!=p:raise Halt('工程目标已变化。')
                self.rec.setdefault('dispatch_ms',max(0,ms()-self.rec['received']))
                branch=view.remaining_branch(s,current)
                self.rec['skipped_ancestors']=len(view.branch(s))-len(branch)
                await self.call('freefall_tia_navigate',**ident,steps=branch,mode='navigate',foreground=True)
                current=await self.call('freefall_tia_inspect',**ident)
            view=view.resolve(current)
            self.rec['block_number_changed']=view.target!=self.view.target
            self.label=view.title
            ready=view.matches(current)
        if ready:
            checks=self.observed_steps if current is self.observation else self.proof.steps
            checks[-1].update(method='already_active',verified_by=view.marker)
        else:
            if target(self.r.root,s)!=p:raise Halt('工程目标已变化。')
            self.rec.setdefault('dispatch_ms',max(0,ms()-self.rec['received']))
            steps=view.plan(s)
            if view.kind=='block':steps=steps[-1:]
            await self.call('freefall_tia_navigate',**ident,steps=steps,mode='navigate',foreground=True)
            self.uncertain=True
            current=await self.call('freefall_tia_inspect',**ident)
            if not view.matches(current):raise Halt('当前编辑器与请求不符，已停止。')
            self.uncertain=False
        if position!='keep':
            if view.kind!='block' or position not in ('start','end') or target(self.r.root,s)!=p:
                raise Halt('代码窗口目标已变化。')
            self.rec.setdefault('dispatch_ms',max(0,ms()-self.rec['received']))
            action=dict(op='viewport',target=view.target,position=position)
            result=await self.call('freefall_tia_navigate',**ident,steps=[action],mode='navigate',foreground=True)
            self.uncertain=True
            step=result['steps'][-1]
            if (step.get('verified_by')!='active_scl_line_visible' or step.get('position')!=position
                    or step.get('block')!=view.target or step.get('editor')!=current.get('active')
                    or type(step.get('line')) is not int or step['line']<1):
                raise Halt('无法核实代码区位置，已停止。')
            self.rec['position_ms']=max(0,ms()-self.rec['received'])
            self.rec['position_line']=step['line']
            self.rec['position_verified']=position
            self.uncertain=False
        self.rec['verified_ms']=max(0,ms()-self.rec['received'])
        if not ready and position=='keep':self.proof.steps[-1].update(verified_by=view.marker)
        return self.reply(view,current,ready)

    def reply(self,view,current,ready):
        s=self.spec
        active=current.get('active_table') or current.get('active') or []
        if view.kind=='block':active=current.get('active') or []
        if view.kind=='block':
            self.rec['verified_block']=view.target
        self.feedback=dict(at=ms(),station=s['station'],plc=s['plc'],project=Path(s['project']).stem,
            pid=current.get('pid'),online=self.online,view=current.get('view'),foreground=current.get('foreground') is True,
            active=active if isinstance(active,list) else [],network=current.get('network_active') is True,
            target=view.title,verified_by=view.marker)
        if self.rec.get('position_verified'):
            self.feedback.update(position=self.rec['position_verified'],line=self.rec['position_line'])
        if view.kind=='observe':
            state={'project':'项目视图','portal':'门户视图','minimized':'已最小化'}[current['view']]
            where='前台' if self.feedback['foreground'] else '后台'
            label='设备和网络' if self.feedback['network'] else ' / '.join(self.feedback['active'])
            return s['station']+'  ·  '+state+'（'+where+'）\n'+s['plc']+(' 在线' if self.online=='Online' else ' 离线')+('\n'+label if label else '')
        if view.kind=='project':
            return s['station']+'  ·  博途工作区已在前台\n'+Path(s['project']).stem+'  ·  已核实项目视图，PLC 离线。'
        if view.kind=='network':return network_reply(s['station']+'  ·  设备和网络',s['plc'],current.get('network_summary'))
        position=s.get('position','keep')
        detail=('没有重复点击。' if ready else '')
        if position!='keep':
            label='首行' if position=='start' else '末行'
            detail='\n代码区'+label+'可见  ·  第 '+str(self.rec['position_line'])+' 行'
        return s['station']+'  ·  已打开 '+view.title+'\n工程离线，已回读当前编辑器。'+detail

    async def run(self):
        self.r.show('stage','准备离线查看 · '+self.label)
        self.save_step('starting')
        p=target(self.r.root,self.spec)
        self.client,self.prepared=await self.executor.acquire(self.rec)
        success=False
        try:
            self.proof=self.client.proof
            self.rec['navigation']=self.proof.steps
            self.check()
            result=await self.navigate(p)
            success=True
            return result
        finally:
            if self.observed_steps and self.rec['navigation'] is not self.observed_steps:
                self.rec['navigation']=self.observed_steps+self.rec['navigation']
            if self.previous:self.rec['navigation']=self.previous+self.rec['navigation']
            if self.journaled and not self.uncertain:self.r.issue.unlink(missing_ok=True)
            self.rec['pending_input']=self.uncertain
            if self.rec.get('current_tool'):self.rec['last_tool']=self.rec.pop('current_tool')
            await self.executor.release(success and not self.uncertain)
