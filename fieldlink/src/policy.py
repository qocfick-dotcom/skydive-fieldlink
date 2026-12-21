"""Decisions are scoped to a single native MCP call and a verified QQ C2C lease."""
import asyncio, json, re, secrets, hmac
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
    'read_pou_actions list_tasks list_libraries list_device_repository').split()),
 'freefall':set('freefall_elements freefall_observe freefall_wait_change freefall_wait_for freefall_tasks freefall_io_poll freefall_scene freefall_bind_editor freefall_disconnect freefall_switch'.split()),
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
        if isinstance(obj,str) and ('\n' in obj or len(obj)>220):return '[长内容省略，摘要 '+keyhash(obj)[:10]+']'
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
    parts.append(server+' / '+name)
    if name=='superplc_download_apply':parts.append('请核实下载范围、CPU 停启选项和现场条件。')
    return '\n'.join(parts)

class Review:
    """One-use evidence, private to this native session. Never write preview credentials to disk."""
    def __init__(self,root):
        self.root=root;self.plans={}
        self.begin()
    def begin(self):
        self.identity=None;self.online=None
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
        return keyhash(str(folder),args.get('workspace_name',''),canonical(digests),canonical(args.get('compile')))
    def observe(self,item,result,binding,success):
        name=item.get('tool');args=item.get('arguments') or {}
        if not success:
            self.begin();self.plans.clear();return
        if name=='superplc_status':
            self.identity=binding;self.online=None
            return
        if not self.identity:return
        if name=='superplc_online_status':
            self.online=result.get('online_state') if result.get('plc_name')==self.identity['plc'] else None
        elif name=='superplc_change_transaction' and args.get('dry_run') is True:
            self.plans.pop(name,None)
            if result.get('status')=='dry_run_ok' and result.get('dry_run') is True:
                sig=self.fingerprint(args,result.get('relative_paths'))
                if sig:self.plans[name]=(self.key(),sig)
        elif name in ('superplc_download_preview','superplc_upload_preview'):
            apply=name.removesuffix('preview')+'apply'
            self.plans.pop(apply,None)
            if result.get('plc_name')==self.identity['plc'] and result.get('target')==args.get('address') and args.get('address'):
                self.plans[apply]=(self.key(),dict(args))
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
            return self.online=='Offline' and previous[1]==self.fingerprint(args,args.get('relative_paths'))
        return all(args.get(k)==v for k,v in previous[1].items() if k not in ('confirmation','preview_token'))

class QQGate:
    def __init__(self,relay):
        self.r=relay
        self.pending=None
        self.event=None
        self.sequence=2
    def begin(self,event):
        self.event=event; self.sequence=2
    def live(self):
        return self.r.authorized and not self.r.paused and self.r.healthy() and not self.r.ending and not (self.r.job and self.r.job.cancelling())
    async def ask(self,description,fingerprint):
        if self.pending or not self.live() or not self.event:return False
        key=secrets.token_hex(4).upper()
        task=self.r.last_id
        text='专项确认  ·  '+task+'\n'+description+'\n请求摘要 '+fingerprint[:10]+'\n\n90 秒内回复一行，仅本次有效\n确认 '+key+'\n拒绝 '+key
        self.r.show('stage','等待 QQ 专项确认 · 90 秒')
        await self.r.reply(self.event,text,self.sequence)
        self.sequence+=1
        now=ms()
        future=asyncio.get_running_loop().create_future()
        self.pending=(key,task,now,min(self.r.until,now+90000),future)
        try:
            try:accepted=await asyncio.wait_for(future,90)
            except TimeoutError:return False
            return accepted and self.live() and task==self.r.last_id and ms()<self.pending[3]
        finally:self.pending=None
    async def consume(self,e,recv):
        if e.attachments or not eligible(e,self.r.qq.owner):return False
        text=(e.content or '').strip()
        m=re.fullmatch(r'(确认|拒绝|取消)\s*([A-Fa-f0-9]{8})',text)
        if not m and not (self.pending and text in ('确认','同意','取消','拒绝')):return False
        if self.pending and self.live():
            key,task,start,end,future=self.pending
            if (m and task==self.r.last_id and not future.done() and start<=recv<end and ms()<end
                and start//1000<=sent_at(e.timestamp)//1000 and hmac.compare_digest(m[2].upper(),key)):
                self.event=e;self.sequence=1
                future.set_result(m[1]=='确认')
                return True
            if text in ('取消','拒绝') and not future.done():
                self.event=e;self.sequence=1
                future.set_result(False);return True
        await self.r.reply(e,'确认码缺失、失效或不匹配。此消息未批准操作。')
        return True
