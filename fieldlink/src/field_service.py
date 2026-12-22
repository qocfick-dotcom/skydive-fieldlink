"""One session per panel. Both transports use this inventory, executor, lease and evidence."""
import asyncio,json,re,uuid,time
from pathlib import Path
from common import ms,scrub
import metrics,hashlib
from native import Halt
from change_policy import verify_selection
from object_index import unquoted
from editor_catalog import View,project,safe,folder_ok,block_header,header_text,stamp
from object_index import describe,RELATIONS
from project_memory import address,build
from field_agent import FieldAgent
from skydive_executor import Skydive
from table_route import EditorRun
from block_read import BlockRead
from plc_link import KINDS
from dataclasses import replace

def catalog(root,cfg,previous=()):
    existing={v.source:v for v in previous if v.source}
    folder=project(root,cfg).parent/'Vci'/cfg['plc']
    rows=[View('project','博途项目工作区','@project'),View('network','设备和网络','@network')]
    if not folder.is_relative_to(root) or folder.resolve()!=folder:raise Halt('工程目录变化。')
    for kind,sub in [('table',cfg['folder']),('block','程序块')]:
        base=folder/sub
        if not base.is_dir() or base.resolve()!=base:continue
        files=base.glob('*.xml') if kind=='table' else base.rglob('*')
        for p in sorted(files):
            if p.suffix.lower() not in ('.scl','.xml') or not re.fullmatch(r'[\w .\-]{1,96}',p.stem):continue
            op=re.match(r'(?i)^(OP\d+)(?=\D|$)',p.stem)
            if op and op[1].casefold()!=cfg['station'].casefold():continue
            parts=p.relative_to(base).parts[:-1]
            if not folder_ok(parts) or not safe(p,root):continue
            fingerprint=stamp(p)
            old=existing.get(p)
            if old and old.stamp==fingerprint and old.title==p.stem and old.folders==parts:
                rows.append(old)
                continue
            label=p.stem;terms=()
            if kind=='block':
                raw=header_text(p,p.stat().st_size)
                b=block_header(p,raw)
                if not b:continue
                label+=f' [{b}]'
                terms=describe(raw,p.suffix.lower())
            if stamp(p)!=fingerprint:raise Halt('导出工程正在变化，请稍后核实。')
            rows.append(View(kind,p.stem,label,parts,p,terms=terms,stamp=fingerprint))
    return rows

class IndexMiss(Halt):
    """No unique catalog row. No tool action has been sent."""

def find(rows,target,text='',station=None):
    """Resolve literal identifiers within a bound station. Never infer an action from wording."""
    key=target.casefold().strip()
    numbers={v.upper() for v in re.findall(r'(?i)(?<![a-z0-9])(?:FC|FB|DB|OB)\d{1,6}(?!\d)',text)}
    matches=[v for v in rows if key in (v.title.casefold(),address(v).casefold(),v.target.casefold())
             or (v.kind=='block' and re.fullmatch(r'(?:fc|fb|db|ob)\d{1,6}',key) and v.target.lower().endswith(' ['+key+']'))]
    if len(matches)!=1:raise IndexMiss('未匹配唯一对象。请说明所在目录或完整名称。')
    v=matches[0]
    if text and v.kind=='block':verify_selection(unquoted(text),[v.title],rows,station)
    if v.kind=='block':
        from dataclasses import replace
        supplied=re.fullmatch(r'(?:fc|fb|db|ob)\d{1,6}',key) or (key==v.target.casefold() and re.search(r'\d\]$',key))
        if numbers and (len(numbers)!=1 or not v.target.endswith(' ['+next(iter(numbers))+']')):
            raise Halt('指定编号与工程声明不一致，未派发。')
        if supplied or numbers:v=replace(v,explicit_code=True)
    elif numbers:raise Halt('所选界面与指定块号不符。')
    return v

class FieldService:
    def __init__(self,relay):
        self.r=relay
        self.root=relay.root
        self.executor=Skydive(relay)
        self.agent=FieldAgent(relay)
        self.sid=uuid.uuid4().hex
        self.history=metrics.TaskHistory(self.sid,self.root.name)
        self.seq=0
        self.last=None
        self.focus=None
        self.index={}
        self.reused=0
        self.knowledge={}
        self.graph={}
        self.notes=[]
        self.links={}
        self.receipt=None
        self.catalog_version=0
        self.last_batch=None
        self.sent_version=None
        self.change=self.last_change=None
        self.built=0
        self.catalog_lock=asyncio.Lock()
        self.loading=None
        self.owner=None
        self.pending=None
        self.followup=None
    def status(self):
        return dict(field_service=self.sid,sync_ready=self.can_sync(),context_revision=self.seq,context_at=self.last['at'] if self.last else 0,
                    field_owner=self.owner,catalog_version=self.catalog_version,objects=sum(map(len,self.index.values())),
                    agent_turns=self.agent.turns,**self.executor.snapshot())
    def prepare(self):
        self.executor.windows.prepare()
        self.executor.prepare()
        if not self.loading or self.loading.done():self.loading=asyncio.create_task(self.refresh())
        self.agent.prepare()
    def invalidate_catalog(self):
        self.built=0
        if not self.loading or self.loading.done():self.loading=asyncio.create_task(self.refresh())
    async def refresh(self):
        if self.index and 0<=ms()-self.built<1500:return
        async with self.catalog_lock:
            if self.index and 0<=ms()-self.built<1500:return
            sid=self.sid
            async def station_catalog(c):
                st=c['station']
                try:rows=await asyncio.to_thread(catalog,self.root,c,self.index.get(st,()))
                except (Halt,ValueError,OSError):rows=[]
                return st,rows,build(st,rows,self.knowledge.get(st))
            results=await asyncio.gather(*(station_catalog(c) for c in self.executor.configs))
            if sid!=self.sid:raise Halt('现场绑定已变化。')
            batch={st:rows for st,rows,k in results}
            self.reused=sum(len(k.nodes) if self.knowledge.get(st) is k else k.reused for st,rows,k in results)
            if self.index!=batch:
                self.focus=None
                self.links.clear()
                self.catalog_version+=1
                self.last_batch=None
                self.knowledge={st:k for st,rows,k in results}
                self.graph={st:k.graph for st,k in self.knowledge.items()}
            self.index=batch;self.built=ms()
    async def close(self):
        if self.loading:
            await asyncio.gather(self.loading,return_exceptions=True)
            self.loading=None
        await self.agent.close()
        await self.executor.windows.close()
        await self.executor.close()
        self.links.clear()
        self.index={};self.knowledge={};self.graph={};self.notes=[];self.built=0;self.last=self.focus=None;self.seq=0
        self.catalog_version=0;self.sent_version=None;self.sent_directory=None;self.reused=0
        self.change=self.last_change=None
        self.pending=self.followup=None
        self.last_batch=None
        self.sid=uuid.uuid4().hex
        self.history=metrics.TaskHistory(self.sid,self.root.name)
    def save_question(self,record,text,question):
        # Only keep an acknowledged, unexecuted clarification, in memory for this lease.
        if (record.get('delivery')!='acknowledged' or record.get('state')!='clarify'
                or not self.r.gate.live() or record.get('field_service')!=self.sid):return
        chain=(self.followup['request']+'\n'+self.followup['question']+'\n' if self.followup else '')+scrub(text)
        if len(chain)>7000:return
        self.pending=dict(id=record['id'],at=ms(),request=chain,question=scrub(question)[:420],
                          service=self.sid,grant=self.r.grant_at,revision=self.r.revision)
    def begin_message(self,record,ordinary):
        self.notes=[]
        self.receipt=asyncio.Event() if ordinary else None
        item,self.pending=self.pending,None
        self.followup=None
        if (not ordinary or not item or item['service']!=self.sid or item['revision']!=self.r.revision
                or item['grant']!=self.r.grant_at or not 0<=ms()-item['at']<180000):return
        self.followup={k:item[k] for k in ('id','at','request','question')}
    def resolve(self,record,reply_to):
        if reply_to=='-':
            self.followup=None
        elif not self.followup or reply_to!=self.followup['id'] or not 0<=ms()-self.followup['at']<180000:
            raise Halt('澄清对象已过期或不匹配，未执行。请重新说明需求。')
        else:record['reply_to']=reply_to
    def handoff(self):
        data=self.scene()
        if self.notes:data['current_evidence']=self.notes
        if self.followup:data['unresolved_question']=self.followup
        return data
    def station(self,station):
        rows=[c for c in self.executor.configs if c['station'].casefold()==station.casefold()]
        if len(rows)!=1:raise Halt('该工位未唯一绑定到当前工程。')
        return rows[0]
    def context_links(self):
        now=ms()
        return [x for x in self.links.values() if x['catalog']==self.catalog_version
                and 0<=now-x['at']<600000 and x['generation']==self.executor.plc.epoch]
    def link_evidence(self,record,rows,station,paths):
        # A link says that objects were checked together, not that they are logically wired.
        for app in dict.fromkeys(row['app'] for row in rows):
            states=[{k:v for k,v in row['control'].items() if k in ('name','role','state','enabled','absent')}
                    for row in rows if row['app']==app]
            self.links[app]=dict(app=app,at=ms(),revision=self.seq,source=record['source'],
                task=record['id'],catalog=self.catalog_version,generation=self.executor.plc.epoch,
                station=station if paths else None,paths=paths,observations=states,scope='prior_task_only')
    def scene(self):
        return dict(service_id=self.sid,project=self.root.name,context_revision=self.seq,plc=self.executor.plc.snapshot(),
                    catalog_version=self.catalog_version,indexed_at=self.built,
                    stations=[dict(station=c['station'],plc=c['plc'],cpu_label=c.get('cpu_label'),project=Path(c['project']).stem)
                              for c in self.executor.configs],
                    cross_app=self.context_links(),last_desktop=self.executor.windows.last,desktop_executor=self.executor.windows.id,last_verified=self.last,last_lookup=self.focus,last_read=self.last_batch,last_change=self.last_change,executor_id=self.executor.sid)
    def search(self,station,query):
        key=self.station(station)['station']
        return self.knowledge[key].browse(query,limit=50)['objects']
    def alternatives(self,args,record,text):
        self.check(record['field_service'])
        if record['catalog_version']!=self.catalog_version:raise Halt('目录已变化，未沿用旧目标。')
        st=self.station(args['station'])['station']
        rows=self.index[st]
        try:find(rows,args['target'])
        except IndexMiss:
            paths=self.search(st,args['target'])[:8]
            hits=self.knowledge[st].context(text)
            return dict(status='index_miss',station=st,paths=paths,matches=hits,
                        next='尚未执行。结合本条目的和目录修正目标。多个可能对象只问差异。')
    def info(self,station,target,source=None):
        key=self.station(station)['station']
        view=find(self.index.get(key,[]),target)
        if not view.source or not safe(view.source,self.root) or stamp(view.source)!=view.stamp:
            raise Halt('当前离线索引未核实此对象，请重新查看工程。')
        path=address(view)
        edges=self.graph.get(key,{}).get(path,{})
        if source:self.focus=dict(at=ms(),station=key,path=path,source=source,catalog_version=self.catalog_version)
        return dict(station=key,path=path,kind=view.kind,label=view.target,export_ms=view.stamp[0]//1000000,
                    catalog_version=self.catalog_version,scope='offline_export_partial',
                    relations={k:v[:40] for k,v in edges.items()},counts={k:len(v) for k,v in edges.items()})
    def report(self,station,target,relation,style='brief',source=None):
        if relation not in ('location',*RELATIONS):raise Halt('未知工程关系。')
        if style not in ('brief','names','paths'):raise Halt('未识别的交付形式。')
        data=self.info(station,target,source)
        import time
        at=time.strftime('%m-%d %H:%M',time.localtime(data['export_ms']/1000))
        values=[data['path']] if relation=='location' else data['relations'].get(relation,[])
        if style!='brief' and values and len(values)<=10:
            return '\n'.join(x.rsplit('/',1)[-1] if style=='names' else x for x in values)
        lines=[data['station']+' · '+data['path']]
        if relation!='location':
            names=dict(calls='直接调用',callers='直接调用它的块',references='直接引用',referenced_by='引用它的块',writes='写入目标',writers='写入它的块')
            hits=data['relations'].get(relation,[])
            lines.append(names[relation]+'  ·  '+str(data['counts'].get(relation,0))+' 项')
            lines.extend(hits[:8])
            if len(hits)>8:lines.append('仅列前 8 项')
        lines.append('离线导出 '+at+' · 仅含索引可识别的直接关系，未查实时状态。')
        return '\n'.join(lines)
    def can_sync(self):
        from field_change import SYNC
        client=self.executor.client
        return bool(client and self.executor.valid() and self.executor.plc.version and not self.followup
            and SYNC<=set((getattr(client,'fixed_tools',None) or {}).get('superplc',())) and self.r.gate.live())
    async def prompt(self,text,initial,source="qq"):
        await self.refresh()
        data=self.handoff()
        if self.last_batch and self.last_batch.get('generation')!=self.executor.plc.epoch:
            self.last_batch=None
            data['last_read']=None
        # Stable project data precedes volatile task state. Only project symbols
        # are projected here, never an action, permissions or a target decision.
        directory={}
        edges={}
        matches={}
        for st,k in self.knowledge.items():
            groups=k.directory
            directory[st]=groups if len(str(groups))<15500 else dict(groups=list(groups),total=len(k.nodes))
            hits=k.context(text)
            if hits:matches[st]=hits
            # Materialize complete outgoing edges for relevant roots only. The
            # whole graph remains available to object/expand in this turn.
            titles={x['path'].split('/')[-1] for x in hits}
            titles.update(n for n in k.links if n.casefold() in text.casefold())
            focus={n:children for n,children in k.links.items() if n in titles}
            if focus:edges[st]=focus
        static=dict(project=data.pop('project'),stations=data.pop('stations'))
        if initial or directory!=getattr(self,'sent_directory',None):
            static.update(directory)
            self.sent_directory=directory
        else:static['catalog']='目录未变，可按需查询。'
        self.sent_version=self.catalog_version
        for key in ('service_id','executor_id','indexed_at','plc','desktop_executor'):
            data.pop(key,None)
        data={k:v for k,v in data.items() if v is not None}
        if 'cross_app' in data:
            # Keep the common path compact. Context never lends a capability.
            data['cross_app']=[{k:v for k,v in item.items() if k not in ('catalog','generation','observations')}
                for item in data['cross_app'] if item['paths'] or item['app'] in text.casefold()]
            if not data['cross_app']:data.pop('cross_app')
        if matches:data['matches']=matches
        if edges:data['direct_calls']=edges
        data.update(desktop_mode='authorized_navigation' if source=='qq' and not self.followup else 'read_only',
            can_sync=bool(source=='qq' and self.can_sync()),
            recent_tasks=self.history.summary(source),request=text)
        return json.dumps({**static,**data},ensure_ascii=False,separators=(',',':'))
    def check(self,expected):
        if self.sid!=expected or not self.r.gate.live() or self.r.changing or self.r.issue.exists():
            raise Halt('授权、工作区或现场状态已变化，未派发。')
    def remember(self,feedback,source):
        self.seq+=1
        self.last=dict(feedback,source=source,revision=self.seq)
    async def read_programs(self,args,record,text,*,metadata_only=False,dependency=False):
        sid=record['field_service']
        self.check(sid)
        if self.owner or not self.receipt or ('read_complete_ms' in record and not dependency):raise Halt('本轮读块未获调度或已经完成。')
        await self.receipt.wait()
        self.check(sid)
        if self.owner or record['catalog_version']!=self.catalog_version:raise Halt('现场或目录已变化。')
        cfg=self.station(args['station'])
        names=[p.strip() for p in args['targets'].split(',')]
        if not names or not all(names):raise Halt('请指定程序块。')
        rows=self.index[cfg['station']]
        views=[]
        for key in names:
            if re.fullmatch(r'(?i)(?:fc|fb|db|ob)\d{1,6}',key):
                # A block number is resolved by the bound broker. VCI can omit or rename it.
                view=View('block',key.upper(),key.upper(),explicit_code=True)
            else:
                try:view=find(rows,key)
                except Halt:
                    if (not re.fullmatch(r'[\w .\-]{1,96}',key) or
                            any(v.title.casefold()==key.casefold() for v in rows)):raise
                    view=View('block',key,key)
                if view.kind!='block' or sum(x.kind=='block' and x.title.casefold()==view.title.casefold() for x in rows)>1:
                    raise Halt('程序块名称不唯一，未读取。')
            views.append(view)
        if len(set(v.title.casefold() for v in views))!=len(views):raise Halt('程序块重复。')
        stations={x.upper() for x in re.findall(r'(?i)OP\d+',text)}
        if stations and stations!={cfg['station'].upper()}:raise Halt('工位与绑定不符。')
        codes={x.upper() for x in re.findall(r'(?i)(?<![a-z0-9])(?:fc|fb|db|ob)\d{1,6}(?!\d)',text)}
        if codes and len(views)!=len(codes):raise Halt('指定编号与请求数量不符，请逐个列出块号。')
        self.owner=record['source']
        try:
            prior_epoch=record.get('plc_generation')
            run=BlockRead(self.r,dict(cfg,view=views[0],existing_only=True),record,lambda *_:None)
            result=await run.read(views,expected_codes=codes,**({'metadata_only':True} if metadata_only else {}))
            self.check(sid)
            if record['catalog_version']!=self.catalog_version:raise Halt('读取期间目录已变化。')
            if dependency:
                if prior_epoch is None or prior_epoch!=self.executor.plc.epoch or prior_epoch!=record.get('plc_generation'):
                    raise Halt('依赖回读期间工程版本已变化。')
                if self.change:
                    record.update(kind='scl_sync',dispatch_path='engineering')
                    if result.get('state')!='Offline':raise Halt('离线状态已变化。')
            self.seq+=1
            record['context_revision']=self.seq
            if metadata_only:
                record['kind']='scl_sync' if 'change_stage' in record else 'engineering_index'
                if 'change_stage' in record:
                    graph=self.graph.get(cfg['station'],{})
                    result['offline_relations']={
                        view.title:{k:v[:6] for k,v in graph.get(address(view),{}).items()
                                    if k in ('callers','calls','writes','writers') and v} for view in views}
                self.focus=dict(at=result['at'],station=cfg['station'],source=record['source'],
                                paths=[address(v) for v in views],kind='block',matches=len(views))
                return result
            previous=self.last_batch if dependency and not self.change else None
            # Do not retain source in chat history, activity records or handoff data.
            self.last_batch=dict(at=result['at'],station=cfg['station'],paths=[address(v) if v.source else v.title for v in views],
                                 source=record['source'],revision=self.seq,generation=self.executor.plc.epoch,
                                 catalog_version=self.catalog_version,
                                 versions=[hashlib.sha256(b.get('content','').encode('utf8')).hexdigest()[:16]
                                           for b in result['blocks']])
            if previous and previous.get('source')==record['source'] and previous.get('revision')==self.seq-1:
                for field in ('paths','versions'):self.last_batch[field]=previous[field]+self.last_batch[field]
            if record.get('field_calls'):
                evidence={}
                for view in views:
                    if not view.source:continue
                    rel=self.graph.get(cfg['station'],{}).get(address(view),{})
                    evidence[view.title]={k:rel[k][:6] for k in ('callers','calls','writers','writes') if rel.get(k)}
                result['offline_relations']=evidence
            return result
        finally:self.owner=None

    async def lookup(self,args,record,text=''):
        sid=record['field_service']
        self.check(sid)
        cfg=self.station(args['station'])
        requested={x.upper() for x in re.findall(r'(?i)OP[0-9]+',text+' '+args['query'])}
        if (self.owner or args['kind'] not in KINDS or (requested and requested!={cfg['station'].upper()})):
            raise Halt('查询对象或工位与工程不符。')
        self.owner=record['source']
        record.setdefault('context_before',self.seq)
        try:
            run=BlockRead(self.r,dict(cfg,view=View('observe','工程索引',''),existing_only=True),record,lambda *_:None)
            result=await run.read([],lookup=(args['kind'],args['query']))
            self.check(sid)
            self.seq+=1
            record['context_revision']=self.seq
            self.focus=dict(station=cfg['station'],source=record['source'],at=result['at'],
                            query=scrub(args['query']),matches=result['total'],kind=args['kind'])
            return result
        finally:self.owner=None

    async def direct_blocks(self,args,record):
        if self.followup or self.receipt:raise Halt('上一轮尚未结束。')
        self.receipt=asyncio.Event()
        self.receipt.set()
        try:
            await self.refresh()
            record.update(context_before=self.seq,catalog_version=self.catalog_version)
            return await self.read_programs(args,record,args['targets'])
        finally:self.receipt=None

    async def read(self,name,args,record,text=''):
        """Serial, evidence-only calls inside an active turn. No recursive IPC."""
        sid=record['field_service']
        self.check(sid)
        if record['catalog_version']!=self.catalog_version:raise Halt('索引版本已变化，请核实目标。')
        if name=='fieldlink_windows':
            apps=[n.strip().casefold().removesuffix('.exe') for n in args['apps'].split(',')]
            result=await self.executor.windows.ordered(self,record,apps,text,True)
        elif name=='fieldlink_step':
            from window_service import MissingEvidence
            try:
                rows=await self.executor.windows.ordered(self,record,args['steps'],text)
                result=dict(status='verified',observed=rows,revision=self.seq)
                record['decision_rounds']=record.get('decision_rounds',0)+1
                record['condition_miss']=False
            except MissingEvidence:
                record['condition_miss']=True
                record['condition_misses']=record.get('condition_misses',0)+1
                result=dict(status='not_observed',input_sent=False,next='先查明实际状态，不能重复该尝试或扩大操作范围')
        elif name=='fieldlink_search':
            st=self.station(args['station'])['station']
            offset=args.get('offset','0')
            if not re.fullmatch('[0-9]{1,7}',offset):raise Halt('目录页码无效。')
            result=self.knowledge[st].browse(args['query'],int(offset))
        elif name=='fieldlink_object':
            try:result=self.info(**args)
            except IndexMiss:result=self.alternatives(args,record,args['target'])
        elif name=='fieldlink_survey':
            if not self.receipt or any(x['tool']==name for x in self.notes):raise Halt('本轮不可重复现场回读。')
            await self.receipt.wait()
            self.check(sid)
            detail=dict(received=record['received'])
            try:
                answer=await self.execute(record['source'],sid,'fieldlink_observe',args,detail,lambda *_:None)
            finally:
                for key in ('tools','tool_times','navigation','approvals'):
                    record.setdefault(key,[]).extend(detail.get(key,[]))
                for key in ('executor_id','executor_job','executor_reused','context_before','context_revision','context_reused'):
                    if key in detail:record[key]=detail[key]
            result=dict(answer=answer,verified=self.last)
        else:raise Halt('不支持该现场查询。')
        self.check(sid)
        self.notes.append(dict(tool=name,result=result))
        return result
    def deliver_report(self,args,record):
        self.check(record['field_service'])
        if record['catalog_version']!=self.catalog_version:raise Halt('索引版本变化，未沿用旧目标。')
        answer=self.report(**args,source=record['source'])
        record.update(dispatch_path='knowledge',kind='offline_index',context_revision=self.seq)
        record.setdefault('context_before',self.seq)
        return answer
    async def project_fields(self,args,record,text):
        """Combine live identity columns and export edges without requesting any source."""
        self.check(record['field_service'])
        if record['catalog_version']!=self.catalog_version:raise Halt('工程目录已更新。')
        fields=list(dict.fromkeys(x.strip() for x in args['relation'].split(',')))
        targets=[x.strip() for x in args['target'].split(',')]
        if (not targets or args['style'] not in ('brief','names','paths') or
                set(fields)-{'number','language','location',*RELATIONS}):raise Halt('工程查询字段有误。')
        rows=[self.info(args['station'],t) for t in targets]
        paths={r['path'] for r in rows}
        if len(paths)!=len(rows):raise Halt('查询对象重复。')
        station=rows[0]['station']
        live=bool({'number','language'}.intersection(fields))
        items=[{} for _ in rows]
        if live:
            data=await self.read_programs(dict(station=station,targets=','.join(r['path'] for r in rows)),
                                          record,text,metadata_only=True)
            items=data['blocks']
            if any(self.info(station,r['path'])!=r for r in rows):raise Halt('回读时目录已变化。')
        else:record.update(dispatch_path='knowledge',kind='offline_index',context_revision=self.seq)
        lines=[];edges=[]
        labels=dict(calls='直接调用',callers='直接被调用于',references='引用',referenced_by='被引用于',writes='写入',writers='被写入于')
        for row,item in zip(rows,items,strict=True):
            path=row['path'];short=path.rsplit('/',1)[-1]
            name=path if 'location' in fields or args['style']=='paths' else short
            if item and item['name']!=short:raise Halt('回读对象与查询目录不符。')
            values=[name]
            if 'number' in fields:values.append(item['code'])
            if 'language' in fields:values.append(item['language'] or '语言未知')
            lines.append('  '.join(values))
            relations=self.graph[station].get(path,{})
            for key in fields:
                if key not in labels:continue
                hits=[h for h in relations.get(key,[]) if len(paths)==1 or h in paths]
                if hits:
                    dest='、'.join(h if args['style']=='paths' else h.rsplit('/',1)[-1] for h in hits[:10])
                    if len(hits)>10:dest+=' 等 '+str(len(hits))+' 项'
                    edges.append(short+' '+labels[key]+' '+dest+'。')
        if set(fields).intersection(RELATIONS):
            lines.append('离线索引 · '+(' '.join(edges) if edges else '未找到可核实的直接关系。'))
        return '\n'.join(lines)
    async def desktop_plan(self,args,record,text):
        from window_service import render
        if self.owner or self.change:raise Halt('当前执行权不可用')
        paths=[]
        self.owner=record['source']
        try:
            if args['targets']!='-':
                for item in args['targets'].split(','):
                    data=self.info(args['station'],item.strip())
                    paths.append(data['path'])
            rows=[row for note in self.notes if note['tool']=='fieldlink_step'
                  for row in note['result'].get('observed',())]
            if args.get('steps'):
                rows.extend(await self.executor.windows.ordered(self,record,args['steps'],text))
            elif not rows or record.get('condition_miss'):
                raise Halt('本轮证据不完整，无法确认完成')
            self.check(record['field_service'])
            self.link_evidence(record,rows,args['station'],paths)
            note=('\n'+args['station']+' · 离线索引\n'+'\n'.join(paths)) if paths else ''
            return render(rows)+note,rows
        finally:self.owner=None
    async def fulfill(self,source,name,args,record,step,text):
        """Shared terminal actions. Caller owns delivery and its existing lease."""
        sid=record['field_service']
        self.check(sid)
        if name in ('fieldlink_desktop','fieldlink_finish'):
            if name=='fieldlink_finish' and args['outcome']!='verified':
                return '已停止，证据不足，无法核实全部目标。','unverified'
            answer,_=await self.desktop_plan(args,record,text)
            return answer,'complete'
        if name=='fieldlink_ask':return args['question'],'clarify'
        if name=='fieldlink_cancel':return '已取消，本条没有执行操作。','cancelled'
        if name=='fieldlink_patch':
            change,self.change=self.change,None
            if (source!='qq' or not change or change.record is not record or change.text!=text or
                    record.get('reply_to') or self.owner):raise Halt('修改任务未匹配本次 QQ 请求。')
            self.owner=source
            try:
                answer=await change.commit(args['edits'],args['summary'])
                return answer,'complete'
            finally:
                self.owner=None
        if name=='fieldlink_trace':
            if source!=record.get('source') or sid!=self.history.service:raise Halt('记录归属已变化。')
            m=self.history.get(source,args['task_id'])
            record.update(dispatch_path='knowledge',kind='task_trace')
            if not m:return '当前会话没有匹配的已结束任务记录。','unverified'
            return metrics.trace_reply(m),'complete'
        if name=='fieldlink_report':
            if ',' in args['target'] or ',' in args['relation'] or args['relation'] in ('number','language'):
                return await self.project_fields(args,record,text),'complete'
            return self.deliver_report(args,record),'complete'
        if name=='fieldlink_lookup':
            result=await self.lookup(args,record,text)
            return format_lookup(result),'complete'
        if name=='fieldlink_conclusion':
            if self.change:
                record.update(kind='diagnosis_only',sync_verified=False)
                return '未写回工程。'+scrub(args['answer']),'unverified'
            if (not self.last_batch or 'read_complete_ms' not in record or record.get('context_revision')!=self.last_batch['revision']
                    or self.last_batch['source']!=source or self.seq!=self.last_batch['revision']):
                raise Halt('本轮没有完整的程序回读结果。')
            stamp=time.strftime('%H:%M:%S',time.localtime(self.last_batch['at']/1000))
            note=''.join('\n'+v['name']+' 实际为 '+v['actual']+'，离线索引为 '+v['exported']+'。' for v in record.get('number_checks',[]))
            return self.last_batch['station']+' · 博途工程只读分析 · '+stamp+'\n'+scrub(args['answer'])+note,'complete'
        if name in ('fieldlink_show','fieldlink_observe'):
            return await self.execute(source,sid,name,args,record,step,text),'complete'
        raise Halt('该目标需要工程会话或专用画面工具。未派发其他操作。')
    async def local_request(self,text,record,step):
        # A local turn must never answer a QQ clarification or borrow its receipt.
        if self.followup or self.receipt:raise Halt('上一轮尚未结束。')
        self.receipt=asyncio.Event()
        self.receipt.set()
        self.notes=[]
        try:
            name,args=await self.agent.invoke(text,self,record)
            answer,state=await self.fulfill('codex',name,args,record,step,text)
            record['execution']=state
            return answer
        finally:
            self.notes=[];self.receipt=None
            await self.agent.settle(record)
    async def capture(self,source,service_id,station,page,record):
        import hmi
        self.check(service_id)
        cfg=self.station(station)
        if self.owner or cfg['station']!=hmi.station() or not hmi.bound(self.root) or page not in ('home','alarms','live'):
            raise Halt('现场忙或画面与本机绑定不符。')
        self.owner=source
        record.update(source=source,field_service=self.sid,field_tool='fieldlink_hmi',context_before=self.seq,dispatch_path='hmi')
        live=lambda:self.sid==service_id and self.r.gate.live() and not self.r.issue.exists()
        try:
            if hmi.renderer is None:hmi.renderer=hmi.Renderer()
            if page=='live':
                raw,values,img=await hmi.capture(self.root,live,self.r.show,record)
            else:
                img=raw=await hmi.capture_offline(self.root,live,self.r.show,record,page)
                values=None
            if not live() or record.get('capture_stage')!='verified':raise Halt('未核实本次画面。')
            self.remember(dict(at=record['captured'],station=station,page=page,verified_by='hmi_capture'),source)
            record.update(context_revision=self.seq)
            return raw,values,img
        finally:self.owner=None
    async def open_views(self,source,sid,args,record,step,text):
        cfg=self.station(args['station'])
        station=cfg['station']
        if record.get('catalog_version',self.catalog_version)!=self.catalog_version:raise Halt('目录版本变化，请重新核对')
        nodes=self.knowledge[station].views(args['target'])
        if not nodes or len(nodes)<2:raise Halt('多目标集合不完整，未操作界面')
        if record.get('object_ids') and record['object_ids']!=[n.identity for n in nodes]:
            raise Halt('目录对象发生变化，未操作界面')
        if args.get('position','keep')!='keep':raise Halt('组合查看不改变各程序的代码位置')
        if text:verify_selection(unquoted(text),[n.view.title for n in nodes],self.index[station],station)
        codes={b.upper() for b in re.findall(r'(?i)(?<![a-z0-9])(?:FC|FB|DB|OB)\d{1,6}(?!\d)',text)}
        if codes and codes!={n.view.target.rsplit(' [',1)[-1].rstrip(']') for n in nodes}:
            raise Halt('指定编号与程序集合不一致，未操作界面')
        for n in nodes:
            if n.view.kind not in ('block','table'):raise Halt('请限定为目录内的程序或表')
            self.info(station,n.path)
        rows=record['view_results']=[]
        record.update(view_count=len(nodes),view_done=0,field_tool='fieldlink_show')
        for i,n in enumerate(nodes):
            self.check(sid)
            self.info(station,n.path)
            self.r.show('stage',f'查看 {i+1}/{len(nodes)} · {n.view.title}')
            begin=ms()
            try:
                await self.execute(source,sid,'fieldlink_show',dict(args,target=n.path),record,step,text)
                active=self.last or {}
                # EditorRun resolves VCI names into numbered TIA labels. The active
                # path is canonical, while the full live label proves the type.
                v=n.view
                label=active.get('target')
                if v.kind=='block' and isinstance(label,str):
                    match=(active.get('active')==[*v.folders,v.target.rsplit(' [',1)[0]]
                           and v.live_block({'block_paths':[[*v.folders,label]]})==label)
                else:match=v.kind=='table' and active.get('active')==[v.target]
                if (not match or active.get('station')!=station or active.get('verified_by')!=v.marker or
                        active.get('online')!='Offline' or active.get('foreground') is not True or
                        active.get('project')!=Path(cfg['project']).stem or active.get('plc')!=cfg['plc'] or
                        not active.get('pid') or active['pid']!=record.setdefault('view_pid',active['pid'])):
                    raise Halt('活动编辑器未通过核实')
            except Halt as exc:
                record['view_failed']=n.view.title
                raise Halt(f'已核实 {len(rows)}/{len(nodes)} 个，停在 {n.view.title}。'+str(exc)) from None
            rows.append(dict(target=label,path=n.path,at=ms(),elapsed_ms=ms()-begin,
                revision=self.seq,via=active['verified_by'],executor=record.get('executor_id'),
                reused=record.get('context_reused',False),mode=record.get('context_mode')))
            record['view_done']=len(rows)
            step('selecting')
        record['kind']='offline_group'
        record['view_verified']=True
        return f"{station} · 已逐个打开并核实 {len(rows)} 个对象\n"+'、'.join(x['target'] for x in rows)+'\n当前显示 '+rows[-1]['target']
    async def execute(self,source,service_id,name,args,record,save_step,text=''):
        self.check(service_id)
        if self.owner:raise Halt('已有现场操作，本条未执行。')
        if name not in ('fieldlink_show','fieldlink_observe'):raise Halt('现场工具不可用。')
        if name=='fieldlink_show' and ',' in args.get('target',''):
            return await self.open_views(source,service_id,args,record,save_step,text)
        self.owner=source
        record.setdefault('context_before',self.seq)
        record.update(source=source,field_service=self.sid,field_tool=name,dispatch_path='skydive')
        run=None
        try:
            cfg=self.station(args['station'])
            if source=='qq' and self.followup:
                text=self.followup['request']+'\n'+text
            requested={v.casefold() for v in re.findall(r'(?i)OP\d+',text)}
            if requested and requested!={cfg['station'].casefold()}:raise Halt('工位与工程绑定不一致，未派发。')
            if name=='fieldlink_observe':
                view=View('observe','当前编辑器','')
            else:
                if 'catalog_version' not in record or ms()-self.built>10000:await self.refresh()
                if record.get('catalog_version',self.catalog_version)!=self.catalog_version:
                    raise Halt('选择后工程内容已变化，未派发原目标。')
                group=record.get('view_count')
                view=find(self.index.get(cfg['station'],[]),args['target'],'' if group else text,cfg['station'])
                if group and view.kind=='block' and re.search(r'(?i)(?<![a-z0-9])(?:FC|FB|DB|OB)\d{1,6}(?!\d)',text):
                    view=replace(view,explicit_code=True)
            record.setdefault('catalog_version',self.catalog_version)
            self.check(service_id)
            # Only an explicit request to display a bound offline editor may use the
            # existing guarded open/attach plan. Observation and MCP calls never do.
            position=args.get('position','keep')
            if position!='keep' and (position not in ('start','end') or view.kind!='block'
                    or not view.source or view.source.suffix.lower()!='.scl' or view.target.split(' [')[-1].startswith('DB')):
                raise Halt('只能定位已绑定的 SCL 程序代码区。本条未操作。')
            spec=dict(cfg,view=view,position=position,existing_only=source!='qq' or name!='fieldlink_show' or not text or bool(self.followup))
            run=EditorRun(self.r,spec,record,save_step)
            async with asyncio.timeout(175):answer=await run.run()
            if self.sid!=service_id or not self.r.gate.live() or not run.feedback:raise Halt('当前回读已失效。')
            self.remember(run.feedback,source)
            if view.source:self.focus=dict(at=ms(),station=cfg['station'],path=address(view),source=source,catalog_version=self.catalog_version)
            record.update(context_revision=self.seq,execution='complete')
            if self.r.running and (not self.executor.context or record.get('dispatch_ms') is not None):
                self.executor.prepare(after_navigation=record.get('dispatch_ms') is not None)
            return answer
        except BaseException:
            if run and run.uncertain:self.r.hold(run.label+'操作待核实')
            if run:
                self.last=None
                self.seq+=1
            raise
        finally:self.owner=None

def format_lookup(result):
    query=str(result.get('query','')).strip().casefold()
    rows=sorted(result['items'],key=lambda r:query not in (r['name'].casefold(),str(r.get('code','')).casefold()))
    caption=result['station']+'  ·  博途工程索引'
    if not rows:return caption+'\n未命中该名称，不代表工程中不存在。'
    lines=[caption+'  ·  '+time.strftime('%H:%M:%S',time.localtime(rows[0]['observed_at']/1000))]
    for item in rows[:6]:
        lines.append('  '.join(filter(None,[item['name'],item.get('code'),item['address'],item['language']])))
        if item['group_path']:lines.append(item['group_path'])
    if result['total']>6:lines.append('共 %d 项，仅列前 6 项。'%result['total'])
    return '\n'.join(lines)
