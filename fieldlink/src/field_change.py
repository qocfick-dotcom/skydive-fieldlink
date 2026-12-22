"""Bound offline edit. The model proposes literal changes, never a path, tool or token."""
import asyncio,contextlib,hashlib,json,os,re,sys,tempfile,tomllib,time
from pathlib import Path
import yaml,psutil
from common import ms,save,keyhash,scrub
from native import Halt
from policy import Review
from editor_catalog import project,safe
from change_policy import intent
from evidence import body
from skydive_executor import identity,healthy,signature

PREP='superplc_vci_prepare_edit'
TX='superplc_change_transaction'
SYNC={PREP,TX}
def enabled(config):
    try:
        srv=tomllib.loads(config.read_text('utf-8-sig'))['mcp_servers']['superplc']
        return bool(srv and srv.get('enabled',True) and all(
            srv.get('tools',{}).get(t,{}).get('approval_mode',srv.get('default_tools_approval_mode')) in (None,'approve')
            and t not in srv.get('disabled_tools',[]) and t in srv.get('enabled_tools',SYNC) for t in SYNC))
    except (KeyError,ValueError,TypeError,OSError):return False

def digest(data):return hashlib.sha256(data).hexdigest()

def require(test,reason):
    if not test:raise Halt(reason)

def mapping(root,cfg):
    ap=project(root,cfg)
    options=[]
    for y in (root/'project').glob('vci*.yaml'):
        if not safe(y,root):continue
        d=yaml.safe_load(y.read_text('utf-8-sig')) or {}
        if d.get('plc_name')!=cfg['plc']:continue
        folder=Path(d.get('local_path') or '')
        if (folder!=ap.parent/'Vci' or folder.resolve()!=folder or not folder.is_dir()
                or root/str(d.get('workspace_dir',''))!=folder
                or d.get('template_ap20') and root/d['template_ap20']!=ap):continue
        name=d.get('workspace_name')
        if isinstance(name,str) and name.strip():options.append((name,folder,digest(y.read_bytes())))
    require(len(options)==1,'未找到唯一对应的 VCI 工作区，未写回。')
    return options[0]

def decode(data):
    # TIA exports BOM-marked UTF-8 as well as legacy GB18030. Decode for
    # inspection only. The original bytes remain the conflict/rollback guard.
    if data.startswith(b'\xef\xbb\xbf'):
        try:text=data.decode('utf-8-sig')
        except UnicodeError:raise Halt('带 BOM 的 UTF-8 源文件损坏。')
        require(not any(c in text for c in ('\x00','\ufffd','\ufeff','锟斤拷')) and
                text.encode('utf-8-sig')==data,'UTF-8 源文件无法无损回读。')
        return text
    require(not data.startswith((b'\xff\xfe',b'\xfe\xff')),'请先核实源文件编码。')
    try:text=data.decode('gb18030')
    except UnicodeError:raise Halt('当前源文件不是可验证的 GB18030。')
    require(not any(x in text for x in ('\x00','\ufffd','锟斤拷')) and text.encode('gb18030')==data,'文件编码异常。')
    try:utf=data.decode('utf8')
    except UnicodeError:utf=None
    require(utf is None or utf==text,'源文件编码有歧义，未改动。')
    return text

def patch(inputs,edits,comments=False):
    require(isinstance(edits,list) and bool(edits),'补丁条数无效。')
    changes={name:[] for name in inputs}
    originals={n:decode(b) for n,b in inputs.items()}
    for e in edits:
        require(isinstance(e,dict) and set(e)=={'block','old','new'} and all(isinstance(t,str) for t in e.values()),'补丁格式无效。')
        name,old,new=e['block'],e['old'],e['new']
        require(name in inputs and old.strip() and old!=new,'目标或替换范围无效。')
        text=originals[name]
        nl='\r\n' if '\r\n' in text else '\n'
        old,new=[s.replace('\r\n','\n').replace('\n',nl) for s in (old,new)]
        if comments and old=='@body_end':
            ends=list(re.finditer(r'(?mi)^[ \t]*END_(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK)[ \t]*(?=\r?$)',text))
            require(len(ends)==1 and not text[ends[0].end():].strip() and
                    re.fullmatch(r'[ \t]*//[^\r\n]{1,180}',new) and new.strip().isprintable()
                    and new.strip()[2:].strip() and not any(t in new for t in ('(*','*)','\ufffd','\ufeff')),
                    '未核实唯一程序结束行或新增注释内容。')
            pos=ends[0].start()
            changes[name].append((pos,pos,'\t'+new.strip()+nl))
            continue
        require(text.count(old)==1 and not any(c in new for c in ('\x00','\ufffd','锟斤拷','\ufeff')),'原文不是唯一匹配或编码异常，未替换。')
        pos=text.index(old)
        if comments:
            require('\n' not in old+new and '\r' not in old+new and not text[text.rfind('\n',0,pos)+1:pos].strip()
                and (pos+len(old)==len(text) or text[pos+len(old)] in '\r\n')
                and old.lstrip().startswith('//') and new.lstrip().startswith('//'),'本次仅允许替换整行注释。')
        changes[name].append((pos,pos+len(old),new))
    output={}
    for name,items in changes.items():
        require(items,'修改未覆盖约定范围。')
        text=originals[name]
        pieces=[];end=0
        for start,stop,new in sorted(items):
            require(start>=end,'修改范围重叠。')
            pieces.extend((text[end:start],new));end=stop
        pieces.append(text[end:])
        text=''.join(pieces)
        # Only changed SCL files enter the platform's mandatory GB18030 gate.
        original=originals[name]
        try:raw=text.encode('gb18030')
        except UnicodeError:raise Halt('修改内容无法无损转换为工作区编码。')
        require(text!=original and raw!=inputs[name] and decode(raw)==text and text.splitlines()[0]==original.splitlines()[0],
                '未形成有效差异或块声明被改动。')
        output[name]=raw
    return output

def check_plan(report,paths,workspace):
    require(report.get('status')=='dry_run_ok' and report.get('dry_run') is True
             and report.get('workspace_name')==workspace and report.get('relative_paths')==paths
             and report.get('required_confirmation'),'预演不完整，未正式执行。')
    rows=report.get('plan_items') or []
    require(len(paths)==len(rows) and all(r.get('status')=='would_push' for r in rows)
        and {Path(r['path'].lstrip('\\/')) for r in rows}=={Path(p.lstrip('\\/')) for p in paths},'预演实际范围或冲突状态不符。')

def final_ok(r,paths,workspace):
    cmp=r.get('post_compare') or {}
    comp=r.get('compile') or {}
    return (r.get('status')=='applied' and r.get('dry_run') is False
        and r.get('workspace_name')==workspace and r.get('relative_paths')==paths
        and comp.get('error_count')==0 and cmp.get('verified') is True and cmp.get('not_equal')==[]
        and cmp.get('checked')==len(paths) and (r.get('save') or {}).get('ok') is True)

async def verify_files(root,ws,plc,paths):
    cfg=yaml.safe_load((root/'project/project.yaml').read_text('utf-8-sig'))
    platform=Path(cfg['platform']['root'])
    check=platform/'tools/verify_vci_ready.py'
    require(platform.is_absolute() and root.is_relative_to(platform) and safe(check,platform)
            and not (ws/'PLC').exists() and all((ws/p.lstrip('\\/')).resolve().is_relative_to(ws/plc) for p in paths),
            '校验器或目标工作区不匹配。')
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'project/vci.yaml'
        p.parent.mkdir()
        p.write_text('workspace_dir: '+str(ws)+'\nplc_name: '+plc+'\n',encoding='utf8')
        proc=await asyncio.create_subprocess_exec(sys.executable,'-B','-X','utf8',str(check),
            '--project-root',tmp,'--paths',*paths,cwd=platform,stdout=-1,stderr=-1,creationflags=0x08000000)
        try:stdout,stderr=await asyncio.wait_for(proc.communicate(),20)
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):proc.kill()
                await proc.wait()
        stdout=stdout.decode('utf8','replace')
        require(proc.returncode==0 and 'OK: ready for vci_push' in stdout and
            f'Scanned {len(paths)} SCL, 0 XML [incremental ({len(paths)} file(s))] under {ws/plc}/' in stdout,
            '校验未通过或实际扫描范围不符，未推送。')

def write_if(path,old,new):
    require(path.is_file() and path.resolve()==path and path.read_bytes()==old,'文件基线已变化，未覆盖。')
    fd,temp=tempfile.mkstemp(dir=path.parent,prefix='.fieldlink-',suffix='.tmp')
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(new);f.flush();os.fsync(f.fileno())
        require(path.resolve()==path and path.read_bytes()==old,'文件已被其他任务更改。')
        os.replace(temp,path)
    finally:
        with contextlib.suppress(FileNotFoundError):os.unlink(temp)

class Change:
    def __init__(self,field,record,text,args):
        self.f=field
        self.r=field.r
        self.e=field.executor
        self.record=record
        self.sid=record['field_service']
        self.text=text
        self.req=self.r.gate.event
        self.bound=(self.r.grant_at,self.r.revision,self.r.last_id,self.sid)
        self.cfg=field.station(args['station'])
        self.station=self.cfg['station']
        self.ap=project(field.root,self.cfg)
        self.ws,self.folder,self.map_digest=mapping(field.root,self.cfg)
        self.names=[n.strip() for n in args['targets'].split(',')]
        self.used=False
        self.journal=False
        self.sent=False
        self.approved=False
        self.sealed=None
        self.files={}
        self.audit=record.setdefault('approvals',[])
        require(record['source']=='qq' and not field.followup and not self.req.attachments and
                self.req.content.strip()==text and record['id']==self.r.last_id
                and all(n['tool'] in ('fieldlink_search','fieldlink_object') for n in field.notes)
                and record['catalog_version']==field.catalog_version and self.sid==field.sid
                and args['authority'] in ('ask','direct') and args['scope'] in ('comment','scl')
                and all(self.names) and len(set(self.names))==len(self.names),'修改必须由本次本人 QQ 文字单独发起。')
        record.update(stop_code='scope_binding',kind='scl_sync',scope_count=len(self.names))
        self.comments=args['scope']=='comment'
        self.single=args.get('limit','one')=='one'
        self.diagnose=args.get('limit')=='diagnose'
        self.append=args.get('anchor','literal')=='end'
        self.free_comment=args.get('wording','given')=='compose'
        require(args.get('limit','one') in ('one','multiple','diagnose') and args.get('anchor','literal') in ('literal','end')
                and (not self.diagnose or not self.comments and not self.append)
                and args.get('wording','given') in ('given','compose') and (not self.append or self.comments),
                '变更约束无效。')
        self.direct=intent(text,self.station,self.names,args['authority'],rows=field.index[self.station],
            reference=args.get('reference'),comments=self.comments,
            sole=len(field.index)==1 and len(getattr(self.e,'configs',[self.cfg]))==1)
        if args.get('require_named_targets') and args.get('reference') is not None:
            intent(text,self.station,self.names,args['authority'],rows=field.index[self.station],
                reference=None,comments=self.comments,sole=len(field.index)==1 and len(getattr(self.e,'configs',[self.cfg]))==1)
        record.update(resolution='catalog',consent_basis='explicit_request' if self.direct else 'confirm_before_sync',
                      proposed_authority=args['authority'])
        self.request_hash=keyhash(text,record['id'],self.sid)
        record.update(stop_code='file_binding',coverage='diagnose' if self.diagnose else 'exact')
        for n in self.names:
            rows=[v for v in field.index[self.station] if v.kind=='block' and v.title==n]
            require(len(rows)==1 and rows[0].source and rows[0].source.suffix.lower()=='.scl'
                    and safe(rows[0].source,self.folder/self.cfg['plc']/'程序块'),'未找到唯一绑定的现有 SCL 对象。')
            self.files[n]=rows[0].source
            if getattr(rows[0],'stamp',None):
                from editor_catalog import stamp
                require(stamp(self.files[n])==rows[0].stamp,'目录快照已经变化，请核对目标。')
        self.paths=['\\'+str(p.relative_to(self.folder)) for p in self.files.values()]
        self.dependencies={}
        self.base={n:p.read_bytes() for n,p in self.files.items()}
        record.update(scope_bytes=sum(map(len,self.base.values())),stop_code='source_encoding')
        self.sources={n:decode(b).replace('\r\n','\n') for n,b in self.base.items()}
        record['bom_count']=sum(b.startswith(b'\xef\xbb\xbf') for b in self.base.values())
        self.tx_args=dict(workspace_name=self.ws,local_path=str(self.folder),relative_paths=self.paths)
        self.record.update(kind='scl_sync',dispatch_path='engineering',scope_count=len(self.names),
            consent='requested' if self.direct else 'review',baseline=digest(b''.join(self.base.values()))[:16])
        record.pop('stop_code',None)
        self.state('binding')
    def state(self,name):
        self.record['change_stage']=name
        self.record.setdefault('milestones',{})[name]=max(0,ms()-self.record['received'])
    def check(self):
        require((self.r.grant_at,self.r.revision,self.r.last_id,self.f.sid)==self.bound and self.r.gate.live()
            and not self.r.changing and self.e.valid() and self.record['id']==self.bound[2]
            and self.req.content.strip()==self.text and self.record['catalog_version']==self.f.catalog_version,
            '班次、任务、工程或人工操作状态已变化。')
        if not self.journal:require(not self.r.issue.exists(),'已有未决任务。')
        else:
            issue=json.loads(self.r.issue.read_text('utf8'))
            require(issue.get('nonce')==self.nonce and issue.get('id')==self.record['id'],'操作归属已变化。')
    def unchanged(self,expected):
        self.check()
        require(mapping(self.f.root,self.cfg)==(self.ws,self.folder,self.map_digest)
            and all(safe(p,self.folder) and p.read_bytes()==expected[n] for n,p in self.files.items())
            and all(safe(p,self.folder) and digest(p.read_bytes())==fingerprint for p,fingerprint in self.dependencies.items()),
            '工程映射或文件内容变化，未继续。')
    def guarded_transaction(self,output):
        # Match the broker's preview digest without a separate remote preview.
        # Bind the ordered relative paths, exact bytes and the live TIA epoch.
        ident=self.ident
        selected=[(p,digest(output[n])) for p,n in zip(self.paths,self.names)]
        proof=digest(json.dumps([self.ws,str(self.folder),True,True,False,selected]).encode())
        target=dict(instance=ident[0],generation=ident[6],pid=ident[2],project=ident[3],plc=ident[4])
        return dict(self.tx_args,compile=True,dry_run=False,force=False,use_transaction=True,
                    backup=False,auto_detect=False,expected_digest=proof,expected_target=target)

    async def call(self,tool,args,timeout=35):
        self.check()
        started=ms();status='failed'
        try:
            if tool in SYNC:
                client=self.e.client
                require(tool in client.fixed_tools['superplc'] and ('superplc',tool) not in client.mandatory,
                        '本机对该接口另有限制，未执行。')
                apply=tool==TX and args.get('dry_run') is False
                if apply:
                    require(self.approved and self.journal and not self.sent and (
                            json.dumps(args,sort_keys=True)==self.sealed if self.sealed else self.review.matches(TX,args)),'授权或预演范围已变化。')
                    self.sent=True
                    self.state('applying')
                    self.r.persist_plc_event(self.record)
                else:
                    require(args.get('dry_run') is True and 'confirmation' not in args,'只允许当前范围内的预演。')
                data=await client.request('mcpServer/tool/call',dict(threadId=client.thread,
                          server='superplc',tool=tool,arguments=args),timeout=timeout)
            else:
                require(tool in ('superplc_online_status','superplc_service_health','superplc_status'),'无效核实请求。')
                data=await self.e.raw('superplc',tool,args,timeout)
            x=body(dict(result=data))
            if tool==TX and re.fullmatch(r'evt_[0-9a-f]{32}',str(x.get('event_id'))):
                self.record['change_event' if self.sent else 'preview_event']=x['event_id']
                self.r.persist_plc_event(self.record)
            self.check()
            require(x.get('ok') is True and not data.get('isError'),'SuperPLC 未确认执行结果。')
            if tool=='superplc_service_health':result=healthy(x)
            else:
                result=x['data']
                if tool in SYNC:require(result.get('tool')==tool,'回执工具不匹配。')
                if tool in SYNC:
                    details=result.get('result') or {}
                    if tool==TX and not args.get('dry_run'):
                        measured=details.get('phase_ms') or {}
                        self.record['mapping_reused']=details.get('mapping_reused') is True
                        compiler=(details.get('compile') or {}).get('compiler_ms') or {}
                        self.record['compiler_ms']={k:compiler[k] for k in ('resolve','native','diagnostics','save')
                            if type(compiler.get(k)) is int and compiler[k]>=0}
                        self.record['transaction_ms']={key:measured[key] for key in
                            ('preflight','compare_plan','backup','push','access','dispose','compile','verify','save','synchronize','readback')
                            if type(measured.get(key)) is int and measured[key]>=0}
                        self.record['push_times']=[{key:item[key] for key in ('preflight_ms','synchronize_ms','readback_ms')
                            if type(item.get(key)) is int} for item in details.get('push_items',[]) if isinstance(item,dict)]
                    phases={'baseline':details} if tool==PREP else (
                        {'preview':details.get('plan_summary')} if args.get('dry_run') else
                        {'plan':details.get('plan_summary'),'push':details.get('push'),'compare':details.get('post_compare')})
                    for phase,item in phases.items():
                        if item and item.get('selection') in ('enumerated','indexed_find') and type(item.get('lookup_ms')) is int:
                            self.record.setdefault('vci_lookup',{})[phase]=dict(mode=item['selection'],ms=item['lookup_ms'])
            status='completed'
            return result
        finally:
            self.record.setdefault('tools',[]).append([tool,status])
            self.record.setdefault('tool_times',[]).append(dict(tool=tool,at=started,elapsed_ms=max(0,ms()-started)))
    async def confirm_target(self):
        self.check()
        ident=identity(await self.call('superplc_service_health',{}))
        require(ident==self.ident and Path(ident[3])==self.ap and ident[4]==self.cfg['plc']
                and psutil.Process(ident[2]).create_time()==self.birth,'目标进程、工程代次或会话已变化。')
        conn=(await self.call('superplc_status',dict(include_tree_preview=False)))['connection']
        require(conn.get('plc_connected') is True and conn.get('selected_pid')==ident[2] and
                Path(conn.get('project_path',''))==self.ap and conn.get('selected_plc_name')==conn.get('plc_name')==ident[4],'项目绑定不符。')
        online=(await self.call('superplc_online_status',{}))['result']
        require(online.get('online_state')=='Offline' and online.get('plc_name')==ident[4],'未核实工程离线，已停止。')
        return dict(path=str(self.ap),plc=ident[4],pid=ident[2],at=ms())
    async def verify_mappings(self,paths):
        result=(await self.call(PREP,dict(self.tx_args,relative_paths=paths,dry_run=True),max(35,10+len(paths)*2)))['result']
        files=result.get('files') or []
        require(result.get('dry_run') is True and result.get('status')=='ready' and len(files)==len(paths)
            and not result.get('unmapped_block_names') and not result.get('paths_without_mapping')
            and all(i.get('verdict')=='ready' and i.get('detail')=='project_and_workspace_are_equal' for i in files)
            and {Path(i['file']) for i in files}=={self.folder/p.lstrip('\\/') for p in paths},
            'VCI 有差异、未映射或不完整，未覆盖。')

    async def verify_dependencies(self):
        if not self.dependencies:return
        paths=['\\'+str(p.relative_to(self.folder)) for p in self.dependencies]
        for start in range(0,len(paths),100):
            await self.verify_mappings(paths[start:start+100])

    async def begin(self,propose=None):
        self.r.show('stage','批量回读目标与修改基线')
        # Source is the byte-locked VCI snapshot, verified against every live
        # mapping below. Avoid a duplicate source export through inspect.
        data=await self.f.read_programs(dict(targets=','.join(self.names),station=self.station),self.record,self.text,metadata_only=True)
        self.record.update(kind='scl_sync',dispatch_path='engineering',baseline_reused=bool(self.record.get('context_reused')))
        require(data.get('state')=='Offline' and [b['name'] for b in data['blocks']]==self.names,'未核实全部离线目标。')
        ctx=self.e.context
        self.ident=ctx['identity'];self.birth=ctx['birth']
        self.e.cancel_followup()
        await self.e.acquire(self.record)
        ok=False
        try:
            self.unchanged(self.base)
            await self.confirm_target()
            # Only the already scoped, immutable inputs enter the isolated model.
            # No patch may be consumed before the live VCI comparison succeeds.
            payload=dict(station=self.station,scope='comment' if self.comments else 'scl',coverage=self.record['coverage'],
                offline_relations=data.get('offline_relations',{}),
                blocks=[dict(name=n,code=b['code'],source=self.sources[n]) for n,b in zip(self.names,data['blocks'])])
            if propose:
                await propose(payload)
                self.check()
            # A single MCP request accepts 100 paths. Every chunk must match
            # the same locked inputs before a patch can be accepted.
            for start in range(0,len(self.paths),100):
                paths=self.paths[start:start+100]
                await self.verify_mappings(paths)
            self.unchanged(self.base)
            self.state('baseline_ready')
            ok=True
            return payload
        finally:await self.e.release(ok)
    def result_text(self,edits,summary):
        detail=scrub(summary).strip()
        if self.comments and len(edits)==1:
            detail=('末尾新增注释' if self.append else '注释已改为')+'\n'+scrub(edits[0]['new'].strip()[2:].strip())[:180]
        elif re.search(r'同步|写回|推送|回比|编译|下载|耗时|用时|确认|保存|VCI|博途|工作区',detail,re.I):
            detail='完成 %d 处修改'%len(edits)
        outcome='博途修改完成'
        if self.diagnose:
            outcome+=' · 检查 %d 个块，修改 %d 个块，共 %d 处'%(len(self.files),len(self.names),len(edits))
        return self.station+' · '+', '.join(self.names)+'\n'+outcome+'\n'+detail[:220]
    async def commit(self,edits,summary):
        require(not self.used and not self.sent and (not self.single or len(edits)==1),'修改轮次或预期范围不匹配。')
        self.used=True
        self.unchanged(self.base)
        require(self.req is self.r.gate.event and self.record['change_stage']=='baseline_ready','本次原始消息与任务不符。')
        touched={e['block'] for e in edits}
        require(touched and touched<=set(self.names),'差异超出核实范围。')
        if self.diagnose:
            require(self.record.get('proposal')=='baseline' and self.record.get('pages_sent',0)==self.record.get('source_pages',1),
                    '诊断依据尚未完整交付。')
            # Retain every read dependency in unchanged(), but send only
            # the actual edit set through validation, preview and commit.
            self.names=[n for n in self.names if n in touched]
            self.paths=['\\'+str(self.files[n].relative_to(self.folder)) for n in self.names]
            self.tx_args=dict(self.tx_args,relative_paths=self.paths)
        edits_by_name=patch({n:self.base[n] for n in self.names},edits,self.comments)
        output={**self.base,**edits_by_name}
        self.record.update(write_count=len(self.names),write_targets=self.names)
        if self.comments:
            for item in edits:
                old,new=item['old'].strip(),item['new'].strip()
                require((old=='@body_end')==self.append,'注释插入位置和本条要求不符。')
                specified=re.findall(r'[“「"]\s*(//[^\r\n”」"]+)[”」"]',self.text)
                if self.append and len(specified)==1:
                    require(new==specified[0].strip(),'注释与指定内容不符，未写入。')
                if new.removeprefix('//').strip() not in self.text and not (self.append and self.free_comment):
                    self.direct=False
                if self.single:
                    require(len(edits)==1 and (self.append or old.lstrip().startswith('//')),'注释超出单行范围。')
            labels=re.findall(r'//[^“”「」"\r\n]+(?=[”」"])',self.text)
            if len(labels)==2 and self.single:
                require([edits[0][key].strip() for key in ('old','new')]==[x.strip() for x in labels],
                    '实际修改与指定的原注释或新注释不同。')
        changes=digest(b''.join(output.values()))[:16]
        self.record.update(change_digest=changes,edit_count=len(edits))
        self.state('patch_ready')
        await self.e.acquire(self.record)
        done=False
        modified=[]
        try:
            self.unchanged(self.base)
            await self.confirm_target()
            self.unchanged(self.base)
            self.nonce=os.urandom(12).hex()
            save(self.r.issue,dict(id=self.record['id'],nonce=self.nonce,project=self.f.root.name,at=ms(),reason='离线变更待核实'))
            self.journal=True
            self.r.show('stage','核验修改范围、编码和结构')
            for n in self.names:
                write_if(self.files[n],self.base[n],output[n])
                modified.append(n)
            await verify_files(self.f.root,self.folder,self.cfg['plc'],self.paths)
            self.unchanged(output)
            self.state('validated')
            self.record['local_result_ms']=self.record['milestones']['validated']
            self.record['consent_basis']='explicit_request' if self.direct else 'confirm_before_sync'
            self.r.persist_plc_event(self.record)

            single=self.direct and getattr(getattr(self.e,'plc',None),'version',None)=='3.1.1'
            self.record['transaction_mode']='bound_batch' if single else 'reviewed'
            if single:
                actual=self.guarded_transaction(output)
                self.sealed=json.dumps(actual,sort_keys=True)
            else:
                self.r.show('stage','SuperPLC · 事务预演')
                plan=dict(self.tx_args,dry_run=True,compile=True,backup=True,use_transaction=True,force=False,auto_detect=False)
                binding=await self.confirm_target()
                plan_result=(await self.call(TX,plan,max(90,30+len(self.paths)*3)))['result']
                check_plan(plan_result,self.paths,self.ws)
                self.unchanged(output)
                self.review=Review(self.f.root)
                self.review.observe(dict(tool='superplc_status'),{},binding,True)
                self.review.observe(dict(tool=TX,arguments=plan),plan_result,binding,True)
                actual=dict(plan,dry_run=False,confirmation=plan_result['required_confirmation'])
                self.state('preview_ok')
            token=keyhash(self.request_hash,self.map_digest,str(self.ident),self.record['baseline'],changes,str(self.paths))
            self.record['scope_id']=token[:16]
            start=ms()
            audit=dict(tool=TX,server='superplc',at=start,via='task_scope' if self.direct else 'qq',decision='denied')
            self.audit.append(audit)
            try:
                if not self.direct:
                    desc=f'{self.station} · 离线同步、编译和保存\n'+', '.join(self.names)+'\n'+summary[:190]
                    if not await self.r.gate.ask(desc,token):raise Halt('专项确认未通过。')
                self.check()
                audit['decision']='accepted'
            finally:audit['wait_ms']=ms()-start
            self.record['consent']=audit['via']
            self.unchanged(output)
            if not single:
                binding=await self.confirm_target()
                self.review.observe(dict(tool='superplc_status'),{},binding,True)
                self.review.observe(dict(tool='superplc_online_status'),dict(online_state='Offline',plc_name=binding['plc']),binding,True)
            self.unchanged(output)
            await self.verify_dependencies()
            self.unchanged(output)
            self.approved=True
            self.r.show('stage','SuperPLC · 写回、编译、保存与回比')
            result=(await self.call(TX,actual,max(240,60+len(self.paths)*20)))['result']
            self.state('returned')
            status=result.get('status')
            if status in ('applied','changed_unverified','rolled_back','applied_compile_failed','applied_save_failed','partial'):
                self.record['change_status']=status
            if single:
                require(result.get('digest')==actual['expected_digest'] and result.get('changed')==len(self.paths)
                        and (result.get('transaction') or {}).get('committed') is True,
                        '事务内容、提交状态或覆盖范围尚未核实，请核对原事件。')
            require(final_ok(result,self.paths,self.ws),'事务未完整成功，已停止。请核实编译、保存和回比结果。')
            self.unchanged(output)
            self.state('verified')
            self.record.update(verified_ms=self.record['milestones']['verified'],sync_verified=True,mobile_result='tia',context_reused=self.record['baseline_reused'])
            self.r.issue.unlink()
            self.journal=False
            done=True
            self.f.seq+=1
            self.record['context_revision']=self.f.seq
            self.f.last_change=dict(at=ms(),revision=self.f.seq,station=self.station,targets=self.names,
                baseline=self.record['baseline'],digest=changes,verified=True)
            self.f.last_batch=None
            self.f.built=0
            if hasattr(self.f,'invalidate_catalog'):self.f.invalidate_catalog()
            return self.result_text(edits,summary)
        finally:
            self.approved=False
            if self.journal and not self.sent:
                try:
                    for n in reversed(modified):write_if(self.files[n],output[n],self.base[n])
                    self.r.issue.unlink()
                    self.journal=False
                    self.record['local_restored']=True
                except Exception:self.record['local_restored']=False
            if self.journal:self.r.hold('变更结果待核实，请查原任务，禁止重发。')
            self.e.invalidate()
            await self.e.release(done)
