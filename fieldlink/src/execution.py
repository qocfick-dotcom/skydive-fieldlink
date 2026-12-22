"""A single tool loop for QQ and Codex. Object resolution has no authority to dispatch."""
import json,secrets
from common import ms
from native import Halt
from change_policy import ScopeMismatch

def source_pages(payload,limit=32000):
    """The budget sizes one transport message only. No source is dropped."""
    def size(obj):
        return len(json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode('utf8'))
    if size(payload)<=limit:return [payload]
    meta={k:v for k,v in payload.items() if k!='blocks'}
    pages=[]
    if size(meta)>limit//2:
        relations=meta.pop('offline_relations',{})
        for name,edges in relations.items():
            for relation,refs in edges.items():
                for i in range(0,len(refs),20):
                    pages.append(dict(offline_relations={name:{relation:refs[i:i+20]}},blocks=[]))
    page=dict(meta,blocks=[])
    used=size(page)
    for block in payload['blocks']:
        key='source' if 'source' in block else 'content'
        text=block[key]
        head={k:v for k,v in block.items() if k!=key}
        part=1;position=0
        while position<len(text) or not position:
            if used+size(head)+128>=limit and (page['blocks'] or len(page)>1):
                pages.append(page);page=dict(blocks=[]);used=size(page)
            space=limit-used-size(head)-64
            # At least one complete Unicode character, also for oversized lines.
            stop=min(len(text),position+max(1,space))
            if size(text[position:stop])>space:
                lo=position+1;hi=stop
                while lo<hi:
                    mid=(lo+hi+1)//2
                    if size(text[position:mid])<=space:lo=mid
                    else:hi=mid-1
                stop=lo
            if stop<len(text):
                boundary=text.rfind(chr(10),position,stop)
                if boundary>=position:stop=boundary+1
            entry=dict(head,**{key:text[position:stop]})
            if part>1 or stop<len(text):entry['part']=part
            page['blocks'].append(entry);used+=size(entry)+2
            position=stop;part+=1
            if position==len(text):break
            pages.append(page);page=dict(blocks=[]);used=size(page)
    if page['blocks'] or len(page)>1:pages.append(page)
    return pages

def expand_exact_edits(args):
    """Decode one shared literal only for the explicit, already bound target set."""
    edits=args['edits']
    if not any(e['block']=='=' for e in edits):return edits
    names=args['targets'].split(',')
    if (len(edits)!=1 or args.get('limit')=='diagnose'
            or len(set(names))!=len(names) or not all(n.strip() for n in names)
            or (args.get('limit')=='one' and len(names)!=1)):
        raise Halt('共享差异需要原文逐个明确列出程序，未提交变更。')
    return [dict(edits[0],block=n) for n in names]

class Run:
    # All of these calls are reversible catalog queries; they never claim the TIA lane.
    evidence={'fieldlink_search','fieldlink_object'}
    bound={'fieldlink_show','fieldlink_report','fieldlink_prepare','fieldlink_object'}

    def __init__(self,field,record,text):
        self.field=field
        self.r=record
        self.text=text
        self.history=record['field_calls']=[]
        self.version=field.catalog_version
        self.sid=field.sid
        self.seen=set()
        self.pending=None
        self.source=False
        self.pages=[]
        self.staged=[]
        self.loaded=set()
        self.corrections=set()
        self.request_limits=None
        self.station=None
        self.cursor=None

    def evidence_page(self,payload):
        self.station=payload.get('station',self.station)
        k=getattr(self.field,'knowledge',{}).get(self.station)
        if k:
            edges={}
            for b in payload['blocks']:
                n=k.resolve(b['name'])
                if not n:continue
                self.loaded.add(n.path)
                active=k.graph.get(n.path,{})
                if active:edges[n.view.title]={key:values for key,values in active.items() if values}
            if edges:payload=dict(payload,offline_relations=edges)
        self.pages=source_pages(payload)
        self.r['source_pages']=self.r.get('source_pages',0)+len(self.pages)
        self.r.setdefault('pages_sent',0)
        self.r['source_batches']=self.r.get('source_batches',0)+1
        return self.next_page(None)

    def next_page(self,cursor):
        if not self.pages or cursor!=self.cursor:raise Halt('源码页不属于本轮或已交付。')
        payload=self.pages.pop(0)
        self.r['pages_sent']+=1
        if self.r['source_pages']==1:return payload
        self.cursor=secrets.token_hex(6) if self.pages else None
        # Place the cursor at the end: a truncated response cannot authorize a skip.
        return dict(page=self.r['pages_sent'],pages=self.r['source_pages'],**payload,next_cursor=self.cursor)

    def start(self,name,args,at):
        f=self.field
        if f.sid!=self.sid or f.catalog_version!=self.version:
            raise Halt('当前工程已变化，未继续。')
        if self.r.get('app_scope') and name not in self.evidence|{'fieldlink_windows','fieldlink_step','fieldlink_desktop','fieldlink_finish','fieldlink_ask','fieldlink_cancel'}:
            raise Halt('导航范围仅包含指定软件与本地目录')
        if any(x['tool'] in ('fieldlink_windows','fieldlink_step') for x in self.history) and name not in self.evidence|{'fieldlink_windows','fieldlink_step','fieldlink_desktop','fieldlink_finish','fieldlink_ask','fieldlink_cancel','fieldlink_survey'}:
            raise Halt('窗口数据不可用于其他操作，未派发。')
        if self.source!=(name in ('fieldlink_next','fieldlink_expand','fieldlink_stage','fieldlink_patch','fieldlink_conclusion')):
            raise Halt('源码仅供本轮分析或拟定已绑定的变更。')
        if self.source and (name=='fieldlink_next')!=bool(self.pages):
            raise Halt('需要逐页核实本轮源码，未提交变更。')
        if name in ('fieldlink_patch','fieldlink_stage') and (not f.change or f.change.record is not self.r):
            raise Halt('没有本轮修改基线。')
        if name=='fieldlink_prepare' and (self.r.get('source')!='qq' or not f.can_sync()
                or any(i['tool'] not in self.evidence|{name} for i in self.history) or f.change):
            raise Halt('仅可在授权的当前 QQ 文字请求下发起一次离线事务。')
        if self.pending and not self.source and name not in self.evidence|{'fieldlink_cancel','fieldlink_ask'}:
            op,station=self.pending
            if (name,args.get('station'))!=(op,station):
                raise Halt('检索期间动作或工位变化，未派发。')
        self.r.setdefault('first_call_ms',at)
        self.history.append(dict(tool=name,offset_ms=at))
        self.r['lookups']=len(self.seen)
        if name=='fieldlink_ask':self.r['resolution']='ambiguous'

    def bind(self,name,args):
        """Resolve only a caller-selected identity. On a miss, return data to the same turn."""
        desktop=name in ('fieldlink_desktop','fieldlink_finish')
        if desktop:
            if args['targets']=='-':
                if self.pending:raise Halt('原任务的工程目标尚未核实')
                return None
        elif name not in self.bound and name!='fieldlink_blocks':return None
        f=self.field
        station=f.station(args['station'])['station']
        k=f.knowledge[station]
        if name=='fieldlink_show' and hasattr(k,'views'):
            matched=k.views(args['target'])
            if matched:
                self.r['object_ids']=[n.identity for n in matched]
                self.r['resolution']='reviewed' if self.pending else 'catalog'
                args['target']=','.join(n.path for n in matched)
                return None
        if name=='fieldlink_blocks':
            values=[]
            for label in args['targets'].split(','):
                item=k.resolve(label)
                if label.strip().startswith('#') and not item:
                    return dict(status='index_miss',station=station,evidence=k.context(self.text))
                values.append(item.path if item else label.strip())
            args['targets']=','.join(values)
            return None
        preparing=name=='fieldlink_prepare'
        param='targets' if preparing or desktop else 'target'
        multi=desktop or name=='fieldlink_report' and ',' in args[param]
        names=[n.strip() for n in args[param].split(',')] if preparing or multi else [args[param]]
        if any(not n for n in names):raise Halt('请指定明确有效的对象。')
        chosen=[]
        for label in names:
            n=k.resolve(label)
            if not n and not preparing and not multi:
                from field_service import find,IndexMiss
                try:find(f.index[station],label)
                except IndexMiss:pass
                else:continue
            if not n or preparing and not (n.view.kind=='block' and n.view.source and n.view.source.suffix.lower()=='.scl'):
                if name not in self.evidence:self.pending=(name,station)
                self.r['resolution']='review'
                return dict(status='index_miss',station=station,requested=label,
                    evidence=k.context(self.text),**k.browse(label),
                    next='尚未执行。可换检索词、查看关系、继续查目录，或按实际目的给出准确对象。只有仍然无法唯一判断时再询问差异。')
            chosen.append(n)
        if chosen:
            self.r.update(object_ids=[n.identity for n in chosen],resolution='reviewed' if self.pending else 'catalog')
            if preparing:
                if any(len(k.by_name[n.view.title.casefold()])!=1 for n in chosen):
                    raise Halt('同名对象不能唯一绑定写入。')
                args[param]=','.join(n.view.title for n in chosen)
            elif multi:args[param]=','.join(n.path for n in chosen)
            elif args[param].startswith('#'):args[param]=chosen[0].path
        return None

    def guard(self,name,args):
        # Only a verified input can justify observing the same control again.
        epoch=len(self.r.get('desktop_actions',())) if name in ('fieldlink_windows','fieldlink_step') else 0
        key=(name,epoch,json.dumps(args,ensure_ascii=False,sort_keys=True))
        if key in self.seen:
            raise Halt('本轮检索没有新证据，已停止。请补充目标的用途或位置。')
        self.seen.add(key)

    def dependency_nodes(self,args):
        k=self.field.knowledge[self.station]
        origin=k.resolve(args['origin'])
        if not origin or origin.path not in self.loaded:raise Halt('依赖起点不在本轮已读对象内。')
        allowed=k.graph.get(origin.path,{}).get(args['relation'],())
        selected=allowed if args['targets']=='*' else args['targets'].split(',')
        nodes={}
        for label in selected:
            node=k.resolve(label)
            if not node or node.path not in allowed:raise Halt('依赖不属于当前节点的直接关系。')
            if node.path in self.loaded or node.view.kind!='block':continue
            nodes[node.path]=node
        return list(nodes.values())

    async def expand(self,args):
        from editor_catalog import stamp,safe
        from field_change import digest
        nodes=self.dependency_nodes(args)
        if not nodes:return dict(status='no_new_dependencies',next_cursor=None)
        f=self.field
        f.check(self.sid)
        change=f.change
        if change:change.unchanged(change.base)
        for node in nodes:
            v=node.view
            if not v.source or not safe(v.source,f.root) or stamp(v.source)!=v.stamp:
                raise Halt('依赖目录已变化。')
            if change:
                if not v.source.is_relative_to(change.folder):raise Halt('依赖不在同一工作区。')
                change.dependencies[v.source]=digest(v.source.read_bytes())
        data=await f.read_programs(dict(station=self.station,targets=','.join(n.path for n in nodes)),self.r,'',dependency=True)
        f.check(self.sid)
        if change:change.unchanged(change.base)
        if [block['name'] for block in data['blocks']]!=[n.view.title for n in nodes]:
            raise Halt('依赖回读身份不匹配。')
        self.r['dependency_reads']=self.r.get('dependency_reads',0)+1
        self.r['dependency_count']=self.r.get('dependency_count',0)+len(nodes)
        self.loaded.update(n.path for n in nodes)
        return self.evidence_page(dict(data,read_only_dependency=True))

    def stage(self,edits):
        c=self.field.change
        c.unchanged(c.base)
        if not edits or any(e['block'] not in c.names for e in edits):
            raise Halt('暂存差异越过原始对象范围。')
        if c.single and len(self.staged)+len(edits)>1:raise Halt('本次只允许一处差异。')
        self.staged.extend(edits)
        self.r['staged_edits']=len(self.staged)
        return dict(staged=len(self.staged),committed=False)

    async def prepare(self,args,propose):
        """The same baseline, comparison, gate and transaction apply to every patch."""
        from field_change import Change
        limits=tuple(args.get(k) for k in ('station','scope','limit','wording','anchor','authority'))
        if self.request_limits is not None and self.request_limits!=limits:
            raise Halt('修正对象时不得更换操作或授权范围。')
        self.request_limits=limits
        if args.get('reference')=='=':
            # No inferred reference. Change.intent must find every resolved
            # program name outside quotes in the original operator message.
            args.pop('reference')
        grouped=any(x['block']=='=' for x in args['edits'])
        if grouped:args['require_named_targets']=True
        edits=expand_exact_edits(args)
        args.pop('edits')
        self.r['wire_edit_groups']=1 if grouped else len(edits)
        summary=args.pop('summary',None)
        desc=args.pop('receipt')
        if desc not in ('timing','standard'):raise Halt('计时选项无效。')
        self.r['timing_requested']=desc=='timing'
        try:
            self.field.change=c=Change(self.field,self.r,self.text,args)
        except ScopeMismatch as exc:
            if self.source or self.field.change or self.r.get('change_stage') or self.r.get('tools'):
                raise
            station=args['station']
            key=(station,tuple(sorted(args['targets'].split(','))),args.get('reference'),str(exc))
            if key in self.corrections:raise Halt('同一范围冲突未消除，未修改。请核对对象。')
            self.corrections.add(key)
            self.pending=('fieldlink_prepare',station)
            self.r['scope_reviews']=len(self.corrections)
            self.r['stop_code']='scope_review'
            self.history[-1]['outcome']='scope_mismatch'
            return dict(status='scope_mismatch',reason=str(exc),station=station,executed=False,
                requested=exc.expected,selected=exc.selected,
                evidence=self.field.knowledge[station].context(self.text),
                next='尚未执行。根据本条原文和目录核实范围，只修正对象绑定或原文依据。不能改动作、放宽限制或转交其他入口。歧义仍在时只询问差异。')
        self.r['bound_targets']=list(c.names)
        if self.corrections:self.r['resolution']='reviewed'
        # The model may provide a fully specified delta in its first call. Unknown
        # source content still requires a baseline and a source-isolated turn.
        ready=not c.diagnose and bool(edits) and all(e['old']=='@body_end' or e['old'] in self.text for e in edits)
        self.r['proposal']='inline' if ready else 'baseline'
        if ready:
            await c.begin()
            self.history[-1]['elapsed_ms']=ms()-self.r['received']-self.history[-1]['offset_ms']
            if not summary:
                summary='完成 %d 处修改'%len(edits)
                if c.comments and c.append and len({e['new'] for e in edits})==1:
                    summary='末尾新增注释 · '+edits[0]['new'].strip()[:180]
            return dict(edits=edits,summary=summary)
        self.source=True
        await c.begin(propose)
