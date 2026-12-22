"""Short-lived project binding from THIS turn's native SuperPLC responses, and verified outcomes."""
import json,re,time,uuid,os
from pathlib import Path
from common import HOME,save,ms,scrub
from monitor_plan import request,plan_steps

NAV={'freefall_tia_navigate','winapp_focus_editor'}
INSPECT='freefall_tia_inspect'

def invalid_jump(reason):
    # The R6 Pydantic wrapper rejects the entire call before entering the
    # navigator. Do not infer absence of input from generic validation text.
    return bool(re.match(r'\AError executing tool freefall_tia_navigate: 1 validation error for freefall_tia_navigateArguments\r?\nsteps\.\d+\r?\n\s+Value error, Specify the full block label with its number \[type=value_error',str(reason)))
def body(item):
    r=item.get('result') or {}
    if r.get('isError'):return {}
    v=r.get('structuredContent')
    if not isinstance(v,dict):
        try:v=json.loads(r['content'][0]['text'])
        except (ValueError,TypeError,IndexError,KeyError):return {}
    if not isinstance(v,dict):return {}
    return v['result'] if set(v)=={'result'} and isinstance(v['result'],dict) else v

class Evidence:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.token=uuid.uuid4().hex
        self.path=HOME/('scope-'+self.token+'.json')
        self.reset('',0)
    def revoke(self):
        self.path.unlink(missing_ok=True)
        self.binding=None
    def reset(self,text,deadline):
        self.revoke()
        self.steps=[];self.blocked=False;self.unknown=False;self.monitor=False
        self.deadline=deadline
        self.target=request(text,self.root)
        self.wants=self.target is not None
        self.monitored=''
    def observe(self,item):
        name=item.get('tool');server=item.get('server')
        x=body(item);status=item.get('status','unknown')
        ok=status=='completed' and not (item.get('result') or {}).get('isError')
        if server=='superplc':
            if not ok or x.get('ok') is not True:
                self.revoke()
                return 'failed'
            data=x.get('data') or {}
            if name in ('superplc_status','superplc_session'):
                self.revoke()
                c=data.get('connection') or {}
                p=Path(c.get('project_path') or '')
                if (p.is_absolute() and p.is_file() and p.resolve()==p and p.is_relative_to(self.root)
                    and c.get('plc_connected') and c.get('plc_name') and c.get('selected_plc_name')==c['plc_name']
                    and type(c.get('selected_pid'))==int and c['selected_pid']>0):
                    self.binding=dict(path=str(p),pid=c['selected_pid'],plc=c['plc_name'],at=ms())
            elif name=='superplc_online_status':
                v=data.get('result') or {};b=self.binding
                if (b and not self.blocked and not self.monitor and v.get('plc_name')==b['plc'] and v.get('online_state') in ('Online','Offline')
                    and 0<=ms()-b['at']<90000 and ms()<self.deadline):
                    save(self.path,dict(**b,state=v['online_state'],until=min(self.deadline,b['at']+90000),
                          monitor=self.wants,target=self.target,owner=os.getpid()))
                else:self.revoke()
            elif (name=='superplc_hw_list' and isinstance(item.get('arguments'),dict)
                  and set(item['arguments'])<={'full','include_device_items','include_subnets'}
                  and all(type(v) is bool for v in item['arguments'].values())):
                # A plain inventory read cannot retarget TIA. Never renew the original deadline.
                pass
            elif name not in ('superplc_read_block','superplc_project_tree','superplc_online_configuration'):
                self.revoke()
        if server!='freefall' or name not in NAV|{INSPECT}:
            if x.get('verified') is False or x.get('ok') is False or x.get('status') in ('failed','stopped','error','unverified'):return 'unverified'
            return status if ok else 'failed'
        args=item.get('arguments') or {}
        steps=args.get('steps') or []
        actual=x.get('steps') or []
        try:steps=plan_steps(steps,self.target)
        except (ValueError,KeyError):ok=False
        focus=name=='winapp_focus_editor'
        ok=ok and x.get('verified') is True and x.get('status')==('foreground' if focus else 'completed')
        ok=ok and x.get('pid')==args.get('pid') and (focus or x.get('plc')==args.get('plc'))
        if not focus:
            ok=ok and len(steps)==len(actual) and all(u.get('op')==v.get('op') for u,v in zip(steps,actual))
        if steps and steps[-1].get('op')=='tag_table':
            ok=bool(ok and actual[-1].get('table')==steps[-1]['target'] and
                    actual[-1].get('verified_by')=='active_table_path' and
                    actual[-1].get('editor',[])[-1:]==[steps[-1]['target']])
        if steps and steps[-1].get('op')=='network':
            ok=bool(ok and [v.get('op') for v in steps]==['project','network']
                    and steps[-1].get('target')=='设备和网络' and actual[-1].get('verified_by')=='network_editor')
        if steps and steps[-1].get('op')=='monitor':
            ok=bool(ok and self.wants and actual[-1].get('monitoring') is True and actual[-1].get('block')==steps[-1].get('target')
                    and actual[-1].get('verified_by') in ('active_block_and_two_toggle_reads','active_block_and_two_scl_reads'))
            if ok:
                self.monitor=True;self.monitored=actual[-1]['block'];self.revoke()
        error=item.get('error') or {}
        reason=x.get('issue') or (error.get('message') if isinstance(error,dict) else str(error))
        if not ok and not reason:
            content=(item.get('result') or {}).get('content') or []
            if content and content[0].get('text','').startswith('Error executing tool '):reason=content[0]['text']
        if (not ok and name=='freefall_tia_navigate' and not x and not actual and
                invalid_jump(reason) and steps and steps[-1].get('op')=='open'):
            x=dict(input_attempted=False,stage='argument_check')
            reason='参数校验未通过，程序块需要完整编号，变量表应使用专用导航。本次导航未执行'
        if (not ok and name=='freefall_tia_navigate' and not x and not actual and steps
                and (item.get('result') or {}).get('isError') is True
                and reason=='Error executing tool freefall_tia_navigate: No fresh SuperPLC readback for this turn'):
            # r6_host.route rejected the call before acquiring the input lease.
            x=dict(input_attempted=False,stage='binding_check')
            reason='本轮工程核验已失效，没有发送桌面输入'
        missing_table=(not ok and name=='freefall_tia_navigate' and x.get('stage')=='tag_table'
                       and x.get('status')=='stopped' and x.get('pending') is None
                       and str(reason)=='ValueError: Tag table absent before input'
                       and len(steps)==len(actual)+1 and steps[-1].get('op')=='tag_table'
                       and all(step.get('op')==done.get('op') and step.get('op') in ('project','expand')
                               for step,done in zip(steps,actual)))
        info=dict(tool=name,verified=bool(ok),completed=len(actual),requested=len(steps),
                  plan=[s.get('op') for s in steps],block=next((s['block'] for s in reversed(actual) if s.get('block')),None),
                  verified_by=actual[-1].get('verified_by') if actual else None,
                  stage=x.get('stage'),input_attempted=x.get('input_attempted'),pending=x.get('pending'),
                  issue=scrub(str(reason or ''))[:180],monitoring=self.monitor)
        self.steps.append(info)
        if ok and steps and steps[-1].get('op')=='network':
            info['method']=actual[-1].get('method')
        if missing_table:info['table_not_clicked']=True
        if steps and steps[-1].get('op')=='tag_table' and ok:
            info['table']=steps[-1]['target']
            info['method']=actual[-1].get('method')
        if steps and steps[-1].get('op')=='monitor':
            info['monitor_detail']=x.get('monitor_detail') or (actual[-1].get('after') if actual else None)
            info['changed']=actual[-1].get('changed') if ok else None
        if not ok:
            self.blocked=True;self.revoke()
            self.unknown|=bool(name in NAV and not missing_table and (x.get('pending') is not None or x.get('input_attempted') is not False
                or re.search('user input|operator input|stop requested',str(reason),re.I)))
            return 'stopped' if x.get('status')=='stopped' else 'unverified'
        return status
    def finish(self,answer):
        if self.blocked:
            bad=next(s for s in self.steps if not s['verified'])
            reason=bad['issue'] or '未收到完整回读'
            if bad.get('table_not_clicked'):reason='项目树未找到指定变量表，没有点击表名'
            if 'user input' in reason.lower() or 'operator input' in reason.lower():reason='检测到人工输入'
            if 'foreground' in reason.lower() or 'in front' in reason.lower():reason='博途窗口不在前台'
            if 'Monitoring needs Online' in reason:reason='仅在已在线且本轮明确要求时才能启动监视'
            if 'fresh SuperPLC' in reason:reason='缺少本轮工程绑定与在线状态回读'
            if 'Monitoring on/off' in reason or 'monitoring switch' in reason:reason='无法唯一识别监视开关或读取状态'
            if 'Unverified program monitoring' in reason:reason='已请求开启监视，但未连续两次读到已开启状态'
            opened=('已打开 '+bad['block']+'。') if bad.get('block') and bad.get('stage')=='monitor' else ''
            return opened+'桌面操作已停止，'+reason+'。本次调用核实了 '+str(bad['completed'])+'/'+str(bad['requested'])+' 步。'+('程序监视未确认。' if self.wants and not self.monitor else '')+'不会自动重试。'
        if self.wants and not self.monitor:
            return '尚未核实程序监视开启。'+('\n\n'+answer if not self.steps else '打开程序块不能证明监视已启动。')
        if self.monitor:
            return '已核实 '+self.monitored+' 的程序监视已开启。未据此判断实时数据质量。\n\n'+answer
        return answer
