"""Passive, session-local bit recorder. No PLC connection, no output commands."""
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
import asyncio,json,time,re,uuid,os,http.client
from websockets.asyncio.client import connect

def now_ms():
    return int(time.time()*1000)

def read_http(port,endpoint):
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
    try:
        conn.request('GET',endpoint)
        res=conn.getresponse()
        if res.status!=200:raise ValueError('Local HMI unavailable')
        return json.loads(res.read(2**21))
    finally:conn.close()

def point(s):
    m=re.fullmatch(r'%?([IQ]):?(\d{1,5}\.[0-7])(?::BOOL)?',str(s).strip().upper())
    if not m:raise ValueError('Use physical BOOL addresses such as I10.2 or Q350.0')
    return ''.join(m.groups())

class Watch:
    def __init__(self,labels,source,tag,seconds,active):
        self.keys={point(k):str(v)[:80] for k,v in labels.items()}
        if not 1<=len(self.keys)<=256 or len(self.keys)!=len(labels):raise ValueError('Expected 1-256 unique points')
        if not 1<=seconds<=3600 or not tag.strip():raise ValueError('Supply source label and 1-3600 seconds')
        self.active={point(k):v for k,v in active.items()}
        if self.active.keys()-self.keys.keys() or any(v not in (0,1) for v in self.active.values()):raise ValueError('Invalid polarity')
        self.id=uuid.uuid4().hex
        self.seq=self.samples=self.last_seen=self.dropped=0
        self.end=time.monotonic()+seconds
        self.source,self.label=source,tag
        self.last,self.starts,self.updated={},{},{}
        self.events=deque(maxlen=4096)
        self.status='waiting'
        self.watch_id=self.input_seq=None
        self.task=None
        self.recorded=False
        self.last_edge={}

    def emit(self,kind,**fields):
        self.seq+=1
        self.events.append(dict(seq=self.seq,kind=kind,**fields))

    def gap(self,reason,k=None):
        if k:
            self.last_edge.pop(k,None)
            self.last.pop(k,None);self.starts.pop(k,None);self.updated.pop(k,None)
        else:
            self.last_edge.clear()
            self.last.clear();self.starts.clear();self.updated.clear()
        self.emit('gap',reason=reason,point=k)
        self.status='gap'

    def sample(self,k,t,x):
        if type(x) not in (int,bool) or x not in (0,1) or t<=0:
            self.gap('bad_value',k);return
        prev=self.last.get(k)
        if prev and t<prev[0]:
            self.gap('time_reversed',k);prev=None
        self.last[k]=(t,int(x))
        self.updated[k]=self.last_seen=now_ms()
        self.samples+=1
        self.status='ready' if len(self.last)==len(self.keys) else 'partial'
        if prev is None:self.emit('baseline',point=k,name=self.keys[k],at_ms=t,value=int(x))
        elif x!=prev[1]:
            event=dict(point=k,name=self.keys[k],at_ms=t,old=prev[1],value=int(x))
            if k in self.last_edge and t>self.last_edge[k]:
                event['held_ms']=t-self.last_edge[k]
            self.last_edge[k]=t
            if k in self.active:
                if x==self.active[k]:self.starts[k]=t
                elif k in self.starts:event['pulse_ms']=t-self.starts.pop(k)
            self.emit('edge',**event)

    def record(self,batch):
        if not isinstance(batch,dict):raise ValueError('Invalid record')
        wid=batch.get('watch_id',self.watch_id)
        if wid!=self.watch_id:
            if self.watch_id is not None:self.gap('new_watch')
            self.watch_id=wid;self.input_seq=None;self.dropped=0
        if batch.get('gap') and 'events' in batch:self.gap('source_gap')
        items=batch.get('events',[batch])
        if not isinstance(items,list) or any(not isinstance(x,dict) for x in items):raise ValueError('Invalid sample list')
        if batch.get('dropped_events',0)>self.dropped and not any(
                self.input_seq is not None and r.get('sequence')==self.input_seq+1 for r in items):
            self.gap('source_overflow')
        self.dropped=batch.get('dropped_events',self.dropped)
        for r in items:
            n=r.get('sequence')
            if n is not None:
                if self.input_seq is not None:
                    if n<=self.input_seq:continue
                    if n!=self.input_seq+1:self.gap('sequence_gap')
                self.input_seq=n
            if r.get('gap'):
                self.gap('source_gap')
                continue
            if str(r.get('data_type','BOOL')).upper()!='BOOL':continue
            try:k=point(r.get('address_key') or r.get('point'))
            except ValueError:continue
            if k not in self.keys:continue
            if str(r.get('quality','')).lower()!='good' or r.get('ok') is False:
                self.gap('bad_quality',k);continue
            ts=datetime.fromisoformat(r['timestamp'].replace('Z','+00:00'))
            if ts.tzinfo is None:raise ValueError('Timestamp needs UTC offset')
            self.sample(k,round(ts.timestamp()*1000),r.get('value'))

    async def tail(self,file,history):
        # Follow complete lines only. Rotation and truncation break edge pairing.
        with file.open('rb') as f:
            f.seek(0,0 if history else 2);self.recorded=history
            if f.tell():
                f.seek(-1,2); skip=f.read(1)!=b'\n'
            else:skip=False
            while True:
                pos=f.tell()
                if file.stat().st_size<pos or not os.path.samestat(file.stat(),os.fstat(f.fileno())):
                    self.gap('rotated');return
                line=f.readline(1_048_577)
                if len(line)>1_048_576:raise ValueError('Record too long')
                if not line.endswith(b'\n'):
                    f.seek(pos);await asyncio.sleep(.025);continue
                if skip:skip=False;continue
                if line.strip():
                    try:self.record(json.loads(line.decode('utf-8-sig')))
                    except (KeyError,ValueError,TypeError,OverflowError,AttributeError):self.gap('invalid_record')
                await asyncio.sleep(0)

    async def hmi(self,port,app,host,sim):
        if not 1<=port<=65535 or not app:raise ValueError('Check port and app id')
        h=await asyncio.to_thread(read_http,port,'/api/health')
        if h.get('app')!=app:raise ValueError('HMI identity mismatch')
        if sim:
            if h.get('liveDriver') is not False or h.get('mode') not in ('simulation','sim'):raise ValueError('Simulation required')
        elif not h.get('liveDriver') or not host or h.get('plc',{}).get('host')!=host:
            raise ValueError('Actual driver target differs')
        cfg=await asyncio.to_thread(read_http,port,'/api/hmi-config')
        if not self.keys.keys()<={r['address'] for r in cfg['io']}:raise ValueError('Unknown HMI point')
        # Compatible local HMI protocol: full image, sparse true bits. No outbound application messages.
        url='127.0.0.1:'+str(port)
        async with connect('ws://'+url+'/plc',origin='http://'+url,proxy=None,open_timeout=3,close_timeout=.35) as ws:
            prev=0
            while True:
                msg=json.loads(await asyncio.wait_for(ws.recv(),3))
                if msg.get('type')!='image':continue
                image=msg['image'];t=int(image.get('at') or 0)
                if image.get('source')!=('sim' if sim else 's7') or (not sim and image.get('link',{}).get('host')!=host):
                    raise ValueError('Data source changed')
                if image.get('quality')!='good' or not isinstance(image.get('io'),dict) or abs(now_ms()-t)>2500:
                    if self.status!='gap':self.gap('bad_or_stale_frame')
                    continue
                if t==prev:continue
                if prev and (t<prev or t-prev>1500):self.gap('discontinuous_time')
                prev=t
                for k in self.keys:self.sample(k,t,image['io'].get(k,0))

    async def run(self,coro):
        try:
            async with asyncio.timeout(max(0,self.end-time.monotonic())):await coro
            self.status='ended'
        except asyncio.CancelledError:self.status='stopped'
        except TimeoutError:
            if time.monotonic()<self.end:self.gap('no_data');self.status='failed'
            else:self.status='expired'
        except Exception as e:
            self.gap(type(e).__name__+(': '+str(e)[:90] if isinstance(e,ValueError) else ''))
            self.status='failed'

    def read(self,after,limit=100):
        if after<0 or after>self.seq:raise ValueError('Invalid event cursor')
        first=self.events[0]['seq'] if self.events else self.seq+1
        data=[e for e in self.events if e['seq']>after][:max(1,min(500,limit))]
        t=now_ms()
        return dict(watch_id=self.id,source=self.source,label=self.label,status=self.status,
            includes_history=self.recorded,events=data,dropped=max(0,first-after-1),
            next_after=data[-1]['seq'] if data else after,total_samples=self.samples,
            last_received_ms_ago=t-self.last_seen if self.last_seen else None,
            stale_points=[k for k in self.keys if k not in self.updated or t-self.updated[k]>2500],
            last_observed={k:{'value':v,'at_ms':ts} for k,(ts,v) in self.last.items()})

def register(server,bridge):
    watches={}
    async def stop_all():
        for w in list(watches.values()):
            if not w.task.done():w.task.cancel()
        if watches:await asyncio.gather(*(w.task for w in watches.values()),return_exceptions=True)
        watches.clear()
    bridge.stop_watches=stop_all

    @server.tool()
    async def freefall_io_start(source:Literal['jsonl','hmi_sim','hmi_s7'],label:str,points:dict[str,str],
            active:dict[str,int]|None=None,seconds:int=300,path:str='',history:bool=False,
            port:int=0,app:str='',expected_host:str='')->dict:
        """Start a bounded passive IO recorder. Use explicitly identified local JSONL of timestamped Good BOOL records/SuperPLC poll results or compatible loopback HMI /plc sparse image feeds. Verify engineering identity first. No PLC connection or writes. History only for replay. Poll by watch ID. Never use as a safety signal."""
        for k,w in list(watches.items()):
            if w.task.done() and time.monotonic()>w.end+180:watches.pop(k,None)
        if any(w.label==label and not w.task.done() for w in watches.values()):raise ValueError('Label in use, reuse its watch')
        if len(watches)>=8:raise ValueError('Stop unused watches first')
        w=Watch(points,source,label,seconds,active or {})
        if source=='jsonl':
            p=Path(path)
            if not p.is_absolute() or p.drive.startswith('\\\\') or p.suffix.lower()!='.jsonl' or not p.is_file():
                raise ValueError('Expected local .jsonl')
            p=p.resolve(strict=True)
            if p.drive.startswith('\\\\') or p.suffix.lower()!='.jsonl':raise ValueError('Local files only')
            coro=w.tail(p,history)
        else:coro=w.hmi(port,app,expected_host,source=='hmi_sim')
        watches[w.id]=w;w.task=asyncio.create_task(w.run(coro))
        await asyncio.sleep(.055)
        return w.read(0)

    @server.tool()
    async def freefall_io_poll(watch_id:str,after:int=0,limit:int=100)->dict:
        """Read local baseline/edge/gap events. Pass next_after on the next poll. No new event is not proof of fresh data. Use age and source. Times in ms UTC."""
        return watches[watch_id].read(after,limit)

    @server.tool()
    async def freefall_io_stop(watch_id:str)->dict:
        """Stop only this local passive recorder. Does not touch the producer or any device."""
        w=watches.pop(watch_id);w.task.cancel()
        await asyncio.gather(w.task,return_exceptions=True)
        return dict(stopped=True,total_samples=w.samples,last_sequence=w.seq)
