"""Bound serial SuperPLC reads. No editor input, attach, source cache or write scope."""
from pathlib import Path
from dataclasses import replace
import re
from plc_link import step,verified_blocks,KINDS,block_type
from editor_catalog import project,View
import time
import psutil
from common import ms,scrub
from editor_catalog import target
from evidence import Evidence
from native import Halt
from skydive_executor import identity,healthy
from table_route import EditorRun

def sources(data,names):
    artifact=data.get('artifact') or {}
    text=artifact.get('preview')
    if (data.get('target')!=names or artifact.get('kind')!='block_read'
            or (artifact.get('meta') or {}).get('target')!=names
            or not isinstance(text,str) or artifact.get('length')!=len(text)):
        raise Halt('程序块内容不完整或与请求不符，未据此分析。请缩小读取范围。')
    pieces=text.split('\n\n// ----- NEXT BLOCK -----\n\n')
    if len(pieces)!=len(names):raise Halt('返回程序块数量不一致，已停止。')
    results=[]
    for name,piece in zip(names,pieces):
        lines=piece.strip().splitlines()
        if (len(lines)<5 or lines[0]!='// SuperPLC block export: '+name
                or lines[1] not in ('// kind: SCL_SOURCE','// kind: STL_SOURCE','// kind: SIMATIC_ML_XML')):
            raise Halt('未核实程序块名称或格式，未生成分析。')
        results.append(dict(name=name,content=scrub(piece.strip())))
    return results

def batches(values,width):
    # These are the public MCP transport sizes, not a limit on the request.
    for i in range(0,len(values),width):yield values[i:i+width]

def merge_source(first,page):
    for key in ('name','type','number','length','modified_date','compile_date','language'):
        if first.get(key)!=page.get(key):raise Halt('分段回读期间程序身份或版本发生变化。')
    previous=first.get('source')
    part=page.get('source')
    if (not isinstance(previous,str) or not isinstance(part,str) or not part
            or page.get('offset')!=len(previous) or type(first.get('length')) is not int
            or len(previous)+len(part)>first['length']):
        raise Halt('源码分页不连续，未采信截断内容。')
    first['source']=previous+part
    first['truncated']=page.get('truncated')

class BlockRead(EditorRun):
    async def inspect_set(self,link,names,ctx,path,metadata_only):
        include=['metadata'] if metadata_only else ['metadata','source']
        items=[];online=None
        for group in batches(names,32):
            steps=[step('online_status'),step('inspect',names=group,include=include,limit=42000)]
            data=await link.job(steps,ctx['identity'],self.rec,checkpoint=self.checkpoint)
            await self.verify_context(ctx,path)
            self.check()
            state=data[0]['result']
            if online and any(online.get(k)!=state.get(k) for k in ('plc_name','online_state')):
                raise Halt('批次之间工程状态变化。')
            online=state
            rows=data[1]['items']
            if [r.get('name') for r in rows]!=group:raise Halt('批次程序对象与请求不一致。')
            for row in rows:
                while not metadata_only and row.get('truncated') is True:
                    size=len(row.get('source',''))
                    if row.get('offset')!=0 or not size or type(row.get('length')) is not int or size>=row['length']:
                        raise Halt('源码分页起点无效，已停止。')
                    more=await link.job([step('inspect',names=[row['name']],include=include,limit=42000,offset=size)],
                                        ctx['identity'],self.rec,checkpoint=self.checkpoint)
                    await self.verify_context(ctx,path)
                    self.check()
                    if len(more[0]['items'])!=1:raise Halt('源码续页身份不明。')
                    merge_source(row,more[0]['items'][0])
                    self.rec['source_continuations']=self.rec.get('source_continuations',0)+1
            items.extend(rows)
        return [{'result':online},{'items':items}]

    async def reconcile_numbers(self,views,items,link,ctx,path):
        """A VCI NUMBER may be historical. Read-only by name requires two live proofs."""
        if self.rec.get('change_stage') or len(views)!=len(items):return views
        check=[]
        for i,(v,row) in enumerate(zip(views,items)):
            if not v.source or v.explicit_code or row.get('name')!=v.title:continue
            hint=v.target.rsplit(' [',1)[-1].rstrip(']')
            code=block_type(row)
            if re.fullmatch(r'(FC|FB|DB|OB)\d+',hint) and hint!=code and hint.rstrip('0123456789')==code.rstrip('0123456789'):
                check.append((i,v,hint,code))
        if not check:return views
        plan=[step('resolve',kinds=['block'],query=v.title,limit=24) for _,v,_,_ in check]
        groups=[]
        for packet in batches(plan,6):
            groups.extend(await link.job(packet,ctx['identity'],self.rec,checkpoint=self.checkpoint))
            await self.verify_context(ctx,path)
        resolved=list(views)
        for (i,v,hint,code),group in zip(check,groups,strict=True):
            info=metadata(group,'block',v.title)
            rows=[r for r in info['items'] if r['name'].casefold()==v.title.casefold()]
            if (info['total']!=len(info['items']) or len(rows)!=1 or rows[0]['name']!=v.title or
                rows[0]['code']!=code or rows[0]['group_path'].replace('\\','/').split('/')!=['程序块',*v.folders]):
                raise Halt('同名程序的目录或实际编号未能交叉核实。')
            resolved[i]=replace(v,target=v.title+' ['+code+']',explicit_code=True)
            self.rec.setdefault('number_checks',[]).append(dict(name=v.title,exported=hint,actual=code))
        return resolved
    def checkpoint(self):
        update=getattr(self.r,'persist_plc_event',None)
        if update:update(self.rec)
    async def resolve_missing(self,views,link,ctx,path):
        missing=[v for v in views if not v.source]
        if not missing:return
        plan=[step('resolve',kinds=['block'],query=v.title,limit=24) for v in missing]
        result=[]
        for packet in batches(plan,6):
            result.extend(await link.job(packet,ctx['identity'],self.rec,checkpoint=self.checkpoint))
            await self.verify_context(ctx,path)
        for v,group in zip(missing,result):
            rows=metadata(group,'block',v.title)
            col='code' if v.explicit_code else 'name'
            found=[r for r in rows['items'] if r[col].casefold()==v.title.casefold()]
            if len(found)!=1 or rows['total']>len(rows['items']):raise Halt('工程中未定位到唯一程序，请提供完整名称。')
            row=found[0]
            i=views.index(v)
            views[i]=View('block',row['name'],row['name']+' ['+row['code']+']',explicit_code=True)
    async def read(self,views,lookup=None,expected_codes=None,*,metadata_only=False):
        # Reuse the same session identity checks as screen observation. The
        # evidence instance has deadline zero, even if a prepared view exists.
        paths={target(self.r.root,dict(self.spec,view=v)) if v.source else project(self.r.root,self.spec) for v in views} if not lookup else {project(self.r.root,self.spec)}
        if len(paths)!=1:raise Halt('程序不属于同一工程。')
        path=paths.pop()
        names=[v.title for v in views]
        self.rec.update(kind='engineering_index' if lookup else 'block_analysis',block_count=len(names),dispatch_path='skydive')
        self.client,_=await self.executor.acquire(self.rec)
        self.proof=Evidence(self.r.root)
        self.proof.reset('',0)
        success=False
        try:
            self.check()
            ctx=self.executor.context
            if ctx:
                await self.verify_context(ctx,path)
                self.rec.update(context_reused=True,identity_reused=True,context_mode='verified_read',
                                context_age_ms=ms()-ctx['at'])
            else:
                sig=identity(healthy(await self.call('superplc_service_health')))
                if not sig[3] or Path(sig[3])!=path or sig[4]!=self.spec['plc']:
                    raise Halt('当前无匹配工程，未切换或挂接。')
                ctx=dict(identity=sig,birth=psutil.Process(sig[2]).create_time())
                if self.executor.plc.version:
                    session=await self.executor.plc.call('session',{},self.rec)
                    conn=session['data']['connection']
                    if (not conn.get('plc_connected') or conn.get('selected_plc_name')!=sig[4] or
                        (conn.get('selected_pid'),conn.get('project_path'),conn.get('plc_name'))!=sig[2:5]):
                        raise Halt('客户端与当前工程绑定不符。')
                    self.rec['context_mode']='fresh'
                    ctx.update(at=ms())
                    await self.verify_context(ctx,path)
                else:
                    await self.call('superplc_status')
                    b=self.proof.binding
                    if not b or (b['pid'],b['path'],b['plc'])!=sig[2:5]:
                        raise Halt('工程绑定不一致，未读取。')
                    await self.verify_context(ctx,path)
                    self.rec['context_mode']='fresh'
            link=self.executor.plc
            if link.version:
                if lookup:
                    kind,query=lookup
                    if kind not in KINDS or not 1<=len(query)<=100:raise Halt('索引参数无效。')
                    plan=[step('resolve',kinds=[kind],query=query,limit=24)]
                else:
                    await self.resolve_missing(views,link,ctx,path)
                    names=[v.title for v in views]
                    if len(set(names))!=len(names):raise Halt('请求对应同一程序，已停止。')
                self.r.show('stage','SuperPLC 3 · 正在核对工程索引' if lookup else 'SuperPLC 3 · 批量读取程序')
                if lookup:
                    data=await link.job(plan,ctx['identity'],self.rec,checkpoint=self.checkpoint)
                    await self.verify_context(ctx,path)
                    self.check()
                else:data=await self.inspect_set(link,names,ctx,path,metadata_only)
                if lookup:
                    result=metadata(data[0],kind,query)
                    self.rec['plc_matches']=result['total']
                else:
                    online=data[0]['result']
                    if online.get('plc_name')!=self.spec['plc'] or online.get('online_state') not in ('Offline','Online'):
                        raise Halt('实际 PLC 状态未核实。')
                    project(self.r.root,self.spec)
                    for v in views:
                        if v.source:target(self.r.root,dict(self.spec,view=v))
                    self.rec['read_stage']='identity_validation' if metadata_only else 'source_validation'
                    checked=views if expected_codes else await self.reconcile_numbers(
                        views,data[1].get('items',[]),link,ctx,path)
                    self.check()
                    from plc_link import verified_metadata
                    verify=verified_metadata if metadata_only else verified_blocks
                    result=dict(state=online['online_state'],blocks=verify(data[1],checked))
                    if self.rec.get('number_checks'):result['verified_numbers']=self.rec['number_checks']
                    if expected_codes and {x['code'] for x in result['blocks']}!=expected_codes:
                        raise Halt('实际程序编号与请求不符，已丢弃结果。')
                self.rec.pop('read_stage',None)
                self.rec['read_complete_ms']=max(0,ms()-self.rec['received'])
                self.executor.context=ctx
                success=True
                return dict(station=self.spec['station'],plc=self.spec['plc'],at=ms(),**result)
            if metadata_only or lookup or expected_codes or any(v.explicit_code or not v.source for v in views):
                raise Halt('需要已启用的 SuperPLC 3.0 只读接口。未使用旧快照替代。')
            state=(await self.call('superplc_online_status'))['result']
            if state.get('plc_name')!=self.spec['plc'] or state.get('online_state') not in ('Offline','Online'):
                raise Halt('无法核实工程和 PLC，未读取。')
            payload=await self.call('superplc_read_block',target_blocks=names)
            await self.verify_context(ctx,path)
            result=sources(payload,names)
            self.check()
            self.rec['read_complete_ms']=max(0,ms()-self.rec['received'])
            success=True
            return dict(station=self.spec['station'],plc=self.spec['plc'],at=ms(),
                        state=state['online_state'],blocks=result)
        finally:
            self.proof.revoke()
            if self.rec.get('current_tool'):self.rec['last_tool']=self.rec.pop('current_tool')
            await self.executor.release(success)

def metadata(data,kind,query):
    total=data.get('total')
    rows=data.get('items')
    if type(total) is not int or total<0 or not isinstance(rows,list) or len(rows)!=min(total,24):
        raise Halt('工程索引分页不完整。')
    result=[]
    for row in rows:
        name=row.get('name')
        at=row.get('observed_at')
        if (row.get('kind')!=kind or not isinstance(name,str) or not name or not name.isprintable()
            or type(at) not in (int,float) or not -1<=time.time()-at<=37):
            raise Halt('索引内容不符或过期。')
        values={k:scrub(str(row.get(k,'')))[:180] for k in ('name','group_path','address','language','type')}
        if kind=='block':values['code']=block_type(row)
        values['observed_at']=int(at*1000)
        result.append(values)
    return dict(items=result,total=total,kind=kind,query=query)
