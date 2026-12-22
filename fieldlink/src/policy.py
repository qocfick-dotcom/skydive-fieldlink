"""Decisions are scoped to a single native MCP call and a verified QQ C2C lease."""
import asyncio, json, re, ipaddress
import hashlib
from pathlib import Path
from common import ms, scrub, keyhash
from channel import eligible, sent_at

ENGINEERING={'superplc','inoplc','superebpro'}
PREVIEW={'superplc_change_transaction','superplc_vci_prepare_edit','superplc_vci_push','superplc_vci_push_workspace_all'}
DIRECT={
 'superplc':set('superplc_'+k for k in (
    'download_preview upload_preview hmi_transfer_preview hmi_transfer_capabilities online_fingerprint '
    's7_probe s7_read s7_read_many s7_resolve s7_poll s7_write_preview '
    'opcua_read opcua_read_many opcua_browse opcua_resolve opcua_write_preview '
    'vci_dirty_files vci_compare_workspace hw_catalog_search read_hmi xref unused_tags').split()),
 'inoplc':set('inoplc_'+k for k in (
    'get_application_state get_device_info get_device_parameters project_tree read_pou read_dut read_gvl '
    'read_pou_actions list_tasks list_libraries list_device_repository status inspect_device read_variable').split()),
 'superebpro':set('ebpro_'+k for k in (
    'doctor capabilities list_projects project_inspect tag_lookup binding_audit').split()),
 'freefall':set('freefall_elements freefall_observe freefall_wait_change freefall_wait_for freefall_tasks freefall_io_poll freefall_scene freefall_bind_editor freefall_disconnect freefall_switch freefall_field_guide'.split()),
}
READ_VOICE={'superplc_status','superplc_online_status','superplc_online_configuration','superplc_project_tree',
            'superplc_read_block','superplc_read_tag_table','superplc_service_health','superplc_s7_status'}
TITLES={'online_connect':'工程上线','online_disconnect':'工程离线','download_apply':'正式下载到 PLC',
        'upload_apply':'正式上传','change_transaction':'工程变更事务','compile':'正式编译',
        'vci_push':'写回工程','vci_push_workspace_all':'批量写回','s7_write_apply':'写入 S7 运行值',
        'opcua_write_apply':'写入 OPC UA 运行值','hmi_transfer_apply':'传输到 HMI'}
def canonical(x):
    return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)

def classify(p,inflight,root,mandatory,probe=None):
    server=p.get('serverName')
    meta=p.get('_meta') or {}
    if not isinstance(meta,dict) or meta.get('codex_approval_kind')!='mcp_tool_call':return 'local',None,None
    name=meta.get('tool_name'); args=meta.get('tool_params')
    if not isinstance(name,str) or not isinstance(args,dict):return 'block',None,None
    active=[i for i,(s,t,a) in inflight.items() if s==server and t==name and canonical(a)==canonical(args)]
    if len(active)!=1:return 'block',None,None
    if server not in ENGINEERING:return 'local',name,args
    if server=='superplc' and (server,name) not in mandatory and name=='superplc_s7_connect' and probe:
        if (set(args)<=set(('address','rack','slot','tcp_port','write_allowlist')) and not args.get('write_allowlist')
            and 0<=ms()-probe['at']<90000 and all(k in args and args[k]==probe.get(k) for k in ('address','rack','slot'))
            and args.get('tcp_port',102)==probe.get('tcp_port')==102):return 'read_session',name,args
    if server=='superplc' and (server,name) not in mandatory and name in PREVIEW and args.get('dry_run') is True and not args.get('confirmation'):
        path=Path(args.get('local_path') or '')
        if path.is_absolute() and path.resolve().is_relative_to(root.resolve()) and path.is_dir():return 'preview',name,args
    return 'qq',name,args

def card(server,name,args,root,binding):
    label=TITLES.get(name.removeprefix(server+'_'),'工程工具')
    parts=[label+'  ·  '+root.name]
    if binding:parts.append(Path(binding['path']).name+' · '+binding['plc']+' · PID '+str(binding['pid']))
    # Include scope, values and CPU transitions, never credentials or tool confirmation strings.
    hidden=re.compile(r'(?i)pass(word|phrase)?|secret|credential|token|authorization|private.?key|cookie|confirmation|certificat')
    def safe(obj):
        if isinstance(obj,dict):return {k:safe(v) for k,v in obj.items() if not hidden.search(k)}
        if isinstance(obj,list):return [safe(v) for v in obj]
        if isinstance(obj,str) and ('\n' in obj or len(obj)>220):return '[长内容省略]'
        return obj
    fields={'address':'目标地址','rack':'机架','slot':'槽位','compile':'编译','backup':'备份','stop_before':'下载前停机',
            'start_after':'下载后启动','download_scope':'下载范围','pc_interface_name':'电脑网卡','workspace_name':'工作区',
            'relative_paths':'变更文件','local_path':'工作区路径','target_interface_name':'目标接口','mode_name':'通信方式',
            'pc_interface_number':'接口编号','subnet_name':'子网','auto_detect':'自动检测','dry_run':'仅预演','use_transaction':'使用事务'}
    def describe(v):
        if isinstance(v,bool):return '是' if v else '否'
        if isinstance(v,str):return v.replace('\r',' ').replace('\n',' ')
        if isinstance(v,list) and all(isinstance(i,str) for i in v):return '\n'+'\n'.join('  · '+i for i in v)
        return canonical(v)
    detail='\n'.join(fields.get(k,k)+'　'+scrub(describe(v)) for k,v in safe(args).items())
    if len(detail)>850:raise ValueError('approval_scope_too_large')
    if detail:parts.extend(['',detail])
    if label=='工程工具':parts.append(name)
    if name=='superplc_download_apply':parts.append('请核实下载范围、CPU 停启选项和现场条件。')
    return '\n'.join(parts)

def download_intent(text,args,cfg,root):
    """Only an independently selected, complete, affirmative user command can provide scope."""
    from editor_catalog import project
    if args.get('reference')!=text or args.get('station')!=cfg['station']:return None
    scope=args.get('scope')
    address=args.get('address','')
    try:ip=ipaddress.IPv4Address(address)
    except ValueError:return None
    if ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_reserved:return None
    scopes={'software':r'(?:全部|完整|全量|整个|整套)(?:软件|程序)',
            'software_changes':r'(?:程序变更|软件变更|软件更改|增量程序|程序变化部分|程序变更部分)'}
    if scope not in scopes:return None
    # Consume the complete sentence, never a keyword inside a quote or a condition.
    unit=re.escape(cfg['station'])
    target=re.escape(address)
    program=rf'{unit}(?:的)?(?:PLC)?{scopes[scope]}'
    command=rf'(?:直接下载{program}|(?:将|把)?{program}直接下载)(?:到|至)(?:目标)?(?:PLC)?{target}'
    sentence=re.sub(r'[ \t]','',text)
    if not re.fullmatch(r'(?:请)?'+command+r'(?:[，,]?(?:本次)?无需确认)?[。！!]?',sentence,re.I):return None
    p=project(root,cfg)
    return dict(path=str(p),plc=cfg['plc'],scope=scope,address=address,request=keyhash(text))

class Review:
    """One-use evidence, private to this native session. Never write preview credentials to disk."""
    def __init__(self,root):
        self.root=root;self.plans={}
        self.begin()
    def begin(self):
        self.identity=None;self.online=None
        self.plans.clear()
        self.transaction_field=None
        self.preview_at=None
    def fingerprint(self,args,paths):
        folder=Path(args.get('local_path') or '')
        if not folder.is_absolute() or not folder.resolve().is_relative_to(self.root) or not paths:return None
        digests=[]
        for part in paths:
            rel=Path(part.lstrip('\\/'))
            if rel.drive or '..' in rel.parts or ':' in str(rel):return None
            p=folder/rel
            if p.resolve()!=p or not p.is_file():return None
            digests.append((str(rel),hashlib.sha256(p.read_bytes()).hexdigest()))
        options={k:args.get(k,d) for k,d in dict(compile=True,backup=True,use_transaction=True,force=False,auto_detect=False).items()}
        return keyhash(str(folder),args.get('workspace_name',''),canonical(digests),canonical(options))
    def observe(self,item,result,binding,success):
        name=item.get('tool');args=item.get('arguments') or {}
        if not success:
            self.begin();self.plans.clear();return
        if name in ('superplc_status','superplc_session'):
            self.identity=binding;self.online=None
            return
        if not self.identity:return
        if name=='superplc_online_status':
            self.online=result.get('online_state') if result.get('plc_name')==self.identity['plc'] else None
        elif name=='superplc_change_transaction' and args.get('dry_run') is True:
            self.plans.pop(name,None)
            self.transaction_field=None
            if result.get('status')=='dry_run_ok' and result.get('dry_run') is True:
                sig=self.fingerprint(args,result.get('relative_paths'))
                required=result.get('required_confirmation')
                if sig and isinstance(required,str) and required:
                    self.plans[name]=(self.key(),sig)
                    self.transaction_field=required
        elif name in ('superplc_download_preview','superplc_upload_preview'):
            apply=name.removesuffix('preview')+'apply'
            self.plans.pop(apply,None)
            if result.get('plc_name')==self.identity['plc'] and result.get('target')==args.get('address') and args.get('address'):
                self.plans[apply]=(self.key(),dict(args))
                if name=='superplc_download_preview':
                    self.preview_at=(ms(),result.get('project_name'),result.get('online_state'))
        elif name in ('superplc_online_connect','superplc_online_disconnect','superplc_connect','superplc_close_project'):
            self.plans.clear();self.begin()
    def key(self):
        if self.identity:return tuple(self.identity[k] for k in ('path','plc','pid'))
    def matches(self,name,args):
        if name not in ('superplc_change_transaction','superplc_download_apply','superplc_upload_apply'):return True
        if name=='superplc_change_transaction' and args.get('dry_run') is True:return True
        previous=self.plans.get(name)
        if not previous or self.key()!=previous[0] or not self.identity:return False
        if name=='superplc_change_transaction':
            return (args.get('dry_run') is False and self.online=='Offline'
                    and bool(self.transaction_field) and args.get('confirmation')==self.transaction_field
                    and previous[1]==self.fingerprint(args,args.get('relative_paths')))
        if name=='superplc_download_apply':
            selection={k:v for k,v in args.items() if k not in ('confirmation','download_scope','stop_before','start_after')}
            return (selection==previous[1] and args.get('confirmation')=='DOWNLOAD_TO_PLC'
                and self.preview_at is not None and 0<=ms()-self.preview_at[0]<90000)
        return all(args.get(k)==v for k,v in previous[1].items() if k not in ('confirmation','preview_token'))

    def direct_download(self,permit,args,original):
        if not permit or permit['request']!=keyhash(original) or not self.matches('superplc_download_apply',args):return False
        b=self.identity
        return (b['path']==permit['path'] and b['plc']==permit['plc'] and 0<=ms()-b['at']<90000
                and self.preview_at[1:]==(Path(permit['path']).stem,'Offline')
                and args.get('address')==permit['address'] and args.get('download_scope')==permit['scope']
                and args.get('stop_before',False) is False and args.get('start_after',False) is False)

class QQGate:
    def __init__(self,relay):
        self.r=relay
        self.pending=None
        self.event=None
        self.sequence=2
        self.download=None
    def begin(self,event):
        self.download=None
        self.event=event; self.sequence=2
    def live(self):
        return self.r.authorized and not self.r.paused and self.r.healthy() and not self.r.ending and not (self.r.job and self.r.job.cancelling())
    async def ask(self,description,fingerprint):
        if self.pending or not self.live() or not self.event:return False
        task=self.r.last_id
        event=self.event
        lease=(self.r.grant_at,self.r.revision,self.r.field.sid)
        text='请核对本次操作\n'+description+'\n\n90 秒内回复「确认」或「拒绝」。'
        self.r.show('stage','等待本次操作确认 · 90 秒')
        await self.r.reply(event,text,self.sequence)
        self.sequence+=1
        now=ms()
        future=asyncio.get_running_loop().create_future()
        self.pending=(fingerprint,task,now,min(self.r.until,now+90000),future,lease,event.message_id)
        try:
            try:accepted=await asyncio.wait_for(future,90)
            except TimeoutError:return False
            return (accepted and self.live() and task==self.r.last_id and ms()<self.pending[3]
                    and lease==(self.r.grant_at,self.r.revision,self.r.field.sid))
        finally:self.pending=None
    async def consume(self,e,recv):
        if e.attachments or not eligible(e,self.r.qq.owner):return False
        text=(e.content or '').strip()
        decision=text in ('确认','拒绝','取消')
        if not decision and not re.fullmatch(r'(?:确认|拒绝|取消)\s*[A-Fa-f0-9]{8}',text):return False
        if decision and self.pending and self.live():
            _,task,start,end,future,lease,origin=self.pending
            sent=sent_at(e.timestamp)
            if (task==self.r.last_id and lease==(self.r.grant_at,self.r.revision,self.r.field.sid)
                and e.message_id!=origin and not future.done() and start<=recv<end and ms()<end
                and start//1000<=sent//1000 and sent<end):
                self.event=e;self.sequence=1
                future.set_result(text=='确认')
                return True
        await self.r.reply(e,'当前没有匹配的待确认操作，本条未执行。')
        return True
