"""Versioned SuperPLC read transport. Only fixed plans, never a forwarded user RPC."""
import asyncio,re,tomllib
from pathlib import Path
from common import ms,scrub
from native import Halt
from evidence import body

TOOLS={f'superplc_{k}' for k in ('session','resolve','inspect','batch','submit','job')}
KINDS={'block','tag_table','type','tag','device','screen','hmi_tag'}
EVENT=re.compile(r'evt_[0-9a-f]{32}')

def enabled(config):
    srv=tomllib.loads(config.read_text('utf-8-sig'))['mcp_servers'].get('superplc',{})
    return srv.get('enabled',True) and all(
        name not in srv.get('disabled_tools',()) and name in srv.get('enabled_tools',(name,)) and
        srv.get('tools',{}).get(name,{}).get('approval_mode',srv.get('default_tools_approval_mode')) in (None,'approve')
        for name in TOOLS)

def check_target(data,identity,epoch):
    t=data.get('target') or {}
    if (type(epoch) is not int or data.get('generation')!=epoch or
        (t.get('pid'),t.get('project'),t.get('plc'))!=identity[2:5]):
        raise Halt('工程目标或代次已改变，已丢弃本次结果。')

def step(tool,**args):
    return dict(tool='superplc_'+tool,arguments=args)

def unpack(row,plan,ident,epoch):
    check_target(row,ident,epoch)
    items=row.get('items')
    if not isinstance(items,list) or len(items)!=len(plan):
        raise Halt('批量回读不完整，未采用部分结果。')
    results=[]
    for requested,actual in zip(plan,items):
        reply=actual.get('result') or {}
        data=reply.get('data') or {}
        if (actual.get('tool')!=requested['tool'] or reply.get('ok') is not True
                or reply.get('action')!=requested['tool'][9:]):
            raise Halt('工程批量回读步骤不符。')
        if requested['tool'] in ('superplc_resolve','superplc_inspect'):
            check_target(data,ident,epoch)
        results.append(data)
    return results

def block_type(item):
    kind=str(item.get('type','')).upper().removeprefix('PLC')
    if kind in ('GLOBALDB','INSTANCEDB'):kind='DB'
    if kind not in ('FC','FB','DB','OB'):raise Halt('未能核实程序块类型。')
    number=str(item.get('number',''))
    if not re.fullmatch('[0-9]{1,6}',number):raise Halt('未能核实程序块编号。')
    return kind+number

def verified_metadata(data,views):
    rows=data.get('items',[])
    if len(rows)!=len(views):raise Halt('程序块数量不符。')
    result=[]
    for view,item in zip(views,rows,strict=True):
        code=block_type(item)
        expected=view.target.rsplit(' [',1)[-1].rstrip(']')
        if (item.get('name')!=view.title or 'source' in item or
            re.sub('[0-9]+$','',expected)!=re.sub('[0-9]+$','',code) or
            (view.explicit_code or expected[-1:].isdigit()) and expected!=code):
            raise Halt('程序块元数据与绑定不符。')
        result.append(dict(name=view.title,code=code,language=scrub(str(item.get('language','')))[:32]))
    return result

def verified_blocks(data,views):
    rows=data.get('items',[])
    if len(rows)!=len(views):raise Halt('返回程序块数量不符。')
    results=[]
    for v,item in zip(views,rows):
        text=item.get('source')
        label=block_type(item)
        expected=v.target.rsplit(' [',1)[-1].rstrip(']')
        if (item.get('name')!=v.title or not isinstance(text,str) or item.get('length')!=len(text)
                or item.get('truncated') is not False or item.get('offset')!=0
                or re.sub('[0-9]+$','',expected)!=re.sub('[0-9]+$','',label)
                or ((v.explicit_code or expected[-1:].isdigit()) and label!=expected)):
            raise Halt('程序名、编号、类型或源码完整性不符，未据此分析。')
        lines=text.splitlines()
        if (len(lines)<6 or lines[0]!='// SuperPLC block export: '+v.title
                or lines[1] not in ('// kind: SCL_SOURCE','// kind: STL_SOURCE','// kind: SIMATIC_ML_XML')
                or lines[3]!='// number: '+str(item['number']) or lines[4]!='// type: '+item['type']):
            raise Halt('源码超出范围或导出标识不符，请缩小查询。')
        results.append(dict(name=v.title,code=label,content=scrub(text.strip())))
    return results

def fixed_request(name,args,pending):
    # Authority stays in the typed planner. Never forward a generic MCP operation.
    if name=='superplc_session':return not args
    if name=='superplc_job':
        return bool(pending and args==dict(event_id=pending,wait_ms=900))
    if name!='superplc_submit' or pending:return False
    if (set(args)!={'tool','priority','arguments'} or args['tool']!='superplc_batch'
            or args['priority'] not in ('interactive','background')):return False
    a=args['arguments']
    if not isinstance(a,dict) or set(a)!={'steps'} or not isinstance(a['steps'],list) or not 1<=len(a['steps'])<=6:return False
    for s in a['steps']:
        if not isinstance(s,dict) or set(s)!={'tool','arguments'} or not isinstance(s['arguments'],dict):return False
        kw=s['arguments']
        if s['tool']=='superplc_online_status':
            if kw:return False
        elif s['tool']=='superplc_resolve':
            if (set(kw)!={'query','kinds','limit'} or kw['limit'] not in (1,24) or
                not isinstance(kw['query'],str) or len(kw['query'])>100 or
                not any(kw['kinds']==[kind] for kind in KINDS)):return False
        elif s['tool']=='superplc_inspect':
            if (set(kw) not in ({'names','include','limit'},{'names','include','limit','offset'}) or kw['include'] not in (['metadata','source'],['metadata'])
                    or kw['limit']!=42000 or not isinstance(kw['names'],list) or not 1<=len(kw['names'])<=32
                    or type(kw.get('offset',0)) is not int or kw.get('offset',0)<0 or
                    not all(isinstance(x,str) and x.strip() for x in kw['names'])):return False
        else:return False
    return True

class Link:
    def __init__(self,executor):
        self.executor=executor
        self.reset()
    def reset(self):
        self.version=None
        self.epoch=None
        self.warmed=None
        self.count=None
        self.pending=None
    def observe(self,snap):
        service=snap.get('service') or {}
        epoch=service.get('generation')
        version=snap.get('server_version','')
        n=self.executor.client
        supported=(isinstance(version,str) and version.startswith('3.') and type(epoch) is int
                   and TOOLS<=set((getattr(n,'fixed_tools',None) or {}).get('superplc',())))
        if self.epoch!=epoch or not supported:
            self.warmed=self.count=None
        self.version=version if supported else None
        self.epoch=epoch if supported else None
    def snapshot(self):
        return dict(plc_version=self.version,plc_generation=self.epoch,plc_index_count=self.count,
                    plc_pending=self.pending,plc_index_at=self.warmed)
    async def call(self,name,args,rec):
        if name not in ('session','submit','job') or not self.version or not self.executor.live():
            raise Halt('工程只读服务不可用。')
        tool='superplc_'+name
        started=ms()
        state='failed'
        try:
            result=await self.executor.raw('superplc',tool,args,10)
            x=body(dict(result=result))
            if not self.executor.live() or x.get('ok') is not True or x.get('action')!=name:
                raise Halt('SuperPLC 未确认'+{'submit':'受理','job':'原任务结果','session':'工程绑定'}[name]+'，没有重发。')
            state='completed'
            return x
        finally:
            if rec is not None:
                rec.setdefault('tools',[]).append([tool,state])
                rec.setdefault('tool_times',[]).append(dict(tool=tool,at=started,elapsed_ms=max(0,ms()-started)))
    async def job(self,plan,ident,rec=None,*,background=False,checkpoint=None):
        if self.pending:raise Halt('原工程请求尚未结束，未提交第二次。')
        epoch=self.epoch
        if self.epoch is None or len(ident)<7 or ident[6]!=epoch:
            raise Halt('工程代次已变化，请重新核实。')
        names=[s['tool'] for s in plan]
        if (not 1<=len(plan)<=9 or any(t not in ('superplc_resolve','superplc_online_status','superplc_inspect')
                                         for t in names)):
            raise Halt('未注册的只读步骤。')
        start=ms()
        payload=dict(tool='superplc_batch',arguments=dict(steps=plan),priority='background' if background else 'interactive')
        response=await self.call('submit',payload,rec)
        eid=response.get('event_id')
        if not EVENT.fullmatch(str(eid)) or response.get('status')!='accepted' or response.get('tool')!='superplc_batch':
            raise Halt('未收到有效任务号，请核实后台，不重发。')
        self.pending=eid
        if rec is not None:
            rec.setdefault('plc_events',[]).append(eid)
            rec.update(plc_version=self.version,plc_event=eid,plc_generation=epoch,plc_steps=rec.get('plc_steps',0)+len(plan),
                       plc_submit_ms=rec.get('plc_submit_ms',0)+ms()-start,plc_polls=rec.get('plc_polls',0),plc_state='pending')
        stage=None
        try:
            if checkpoint:checkpoint()
            async with asyncio.timeout(120):
                while True:
                    j=(await self.call('job',dict(event_id=eid,wait_ms=900),rec))['data']
                    if (j.get('event_id')!=eid or j.get('tool')!='superplc_batch' or j.get('lane')!='tia'
                        or self.epoch!=epoch):raise Halt('原任务或会话不符，已停止。')
                    if rec is not None:
                        rec['plc_polls']+=1
                        rec['plc_state']=j.get('state')
                        if stage!=j.get('stage') and j.get('state') in ('running','queued'):
                            stage=j.get('stage')
                            self.executor.r.show('stage','SuperPLC · '+('等待执行' if j['state']=='queued' else '正在回读工程'))
                    if j.get('state') not in ('running','queued'):break
            if rec is not None:
                rec.update(plc_state=j.get('state'),plc_queue_ms=rec.get('plc_queue_ms',0)+round(j.get('queue_ms') or 0),
                           plc_execution_ms=rec.get('plc_execution_ms',0)+round(j.get('execution_ms') or 0),
                           plc_job_ms=rec.get('plc_job_ms',0)+ms()-start)
            result=j.get('result') or {}
            if (j.get('state')!='succeeded' or result.get('ok') is not True or result.get('action')!='batch'):
                raise Halt('工程读取未完成或原回执已失效。')
            return unpack(result['data'],plan,ident,epoch)
        except (TimeoutError,Halt,TypeError,ValueError,KeyError,AttributeError) as e:
            if rec is not None and rec.get('plc_state') not in ('failed','cancelled'):
                rec['plc_state']='unknown'
            raise Halt('工程请求 '+eid[4:12]+' '+(str(e) if isinstance(e,Halt) else '未获取有效回执。')+' 请查原任务，不重发。') from e
        finally:self.pending=None
