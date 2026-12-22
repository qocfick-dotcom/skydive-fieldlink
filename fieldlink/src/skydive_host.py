"""One per-user field host. A panel is a detachable local peer, never a job executor."""
import asyncio,contextlib,ctypes,json,os,queue,secrets,subprocess,sys,threading,time
from multiprocessing.connection import Client,Listener
from pathlib import Path
import psutil
from common import ROOT,HOME,ms,code
from relay import Relay,Halt,projects,lock

HOST='--skydive-host'
def identity(pid,host):
    p=psutil.Process(pid)
    args=p.cmdline()
    return (p.username().casefold()==psutil.Process().username().casefold()
            and Path(p.exe()).samefile(psutil.Process().exe()) and ((HOST in args)==host)
            and any((Path(p.cwd())/x).resolve()==ROOT/'src/panel.py' for x in args if x.lower().endswith('panel.py')))
def verify(pipe,host,expected=None):
    pid=ctypes.c_ulong()
    api=ctypes.windll.kernel32.GetNamedPipeServerProcessId if host else ctypes.windll.kernel32.GetNamedPipeClientProcessId
    if not api(ctypes.c_void_p(pipe.fileno()),ctypes.byref(pid)) or (expected and expected!=pid.value) or not identity(pid.value,host):
        raise PermissionError('面板进程未核实')
def address(key):
    return r'\\.\pipe\SkydiveField-'+key
def send(c,value):
    c.send_bytes(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())
def receive(c):
    return json.loads(c.recv_bytes(4*1024*1024).decode())
def current():
    try:
        data=json.loads((HOME/'service.json').read_text('utf8'))
        if data.get('hub') and data.get('state') in ('listening','running') and identity(data['pid'],True):return data
    except (OSError,KeyError,ValueError,psutil.Error):pass
def snapshot(r):
    return dict(job=bool(r.job),authorized=r.authorized,paused=r.paused,changing=r.changing,ending=r.ending,
                title=r.title,started=r.started,count=r.count,limit=r.limit,until=r.until,stage=r.stage,
                online=r.qq_live(),sid=r.field.sid,grant=r.grant_at,project=str(r.root),task=r.last_id)
async def control(r,req):
    if req.get('project')!=str(r.root) or req.get('sid')!=r.field.sid or req.get('grant')!=r.grant_at:
        return
    op=req.get('command')
    if op=='stop':
        r.ending=True
        r.cancel()
        return
    if op=='cancel':
        if req.get('task')==r.last_id:r.cancel()
        return
    if r.job or r.ending or r.changing:return
    if op=='grant':r.local_grant()
    elif op=='reset' and not r.paused:await r.local_reset()
    elif op=='resume' and r.paused and req.get('task')==r.last_id:await r.local_reset(verified=True)
    elif op in ('list','more','select') and not r.paused:await r.desktop(op,req.get('selected'))
def serve(r,loop,events):
    # The only channel for a grant is a live, authenticated desktop panel.
    # Messages are JSON. The MCP job endpoint has no operator control verbs.
    with Listener(address(r.hub),family='AF_PIPE') as listener:
        while not r.ending:
            try:
                with listener.accept() as c:
                    verify(c,False)
                    while not r.ending:
                        if c.poll(.12):
                            req=receive(c)
                            if req.get('command')=='detach':break
                            if ms()-3000<=req.get('at',0)<=ms()+100:
                                asyncio.run_coroutine_threadsafe(control(r,req),loop)
                        batch=[]
                        while len(batch)<30:
                            try:batch.append(events.get_nowait())
                            except queue.Empty:break
                        send(c,[snapshot(r),batch])
            except (EOFError,OSError,ValueError,TypeError,AttributeError,psutil.Error):continue

async def host(root):
    lk=lock(HOME/'skydive.lock')
    events=queue.Queue(120)
    def emit(k,v):
        if k in ('online','closed'):return
        if events.full():
            with contextlib.suppress(queue.Empty):events.get_nowait()
        events.put_nowait([k,v])
    try:
        r=Relay(root,emit)
        r.hub=secrets.token_hex(16)
        threading.Thread(target=serve,args=(r,asyncio.get_running_loop(),events),daemon=True).start()
        await r.run()
    finally:lk.Close()

class Peer:
    def __init__(self,root,bus):
        self.root=root
        self.bus=bus
        self.commands=queue.Queue()
        self.state={}
        self.job=self.paused=self.changing=self.ending=self.authorized=False
        self.limit=self.started=self.count=0
        self.title=''
    def command(self,name,selected=None):
        if not self.state:return
        info={k:self.state[k] for k in ('sid','project','grant','task')}
        self.commands.put(dict(info,command=name,selected=selected,at=ms()))
    def run(self):
        entry=current()
        child=None
        if not entry:
            child=subprocess.Popen([sys.executable,'-I','-B','-X','utf8',r'src\panel.py',HOST,str(projects().index(self.root))],
                        creationflags=subprocess.CREATE_NO_WINDOW,cwd=ROOT,stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        end=time.monotonic()+20
        while True:
            entry=current()
            if entry:
                try:c=Client(address(entry['hub']),family='AF_PIPE')
                except OSError:pass
                else:break
            if time.monotonic()>end or child and child.poll() is not None:raise Halt('现场服务启动失败，请核实原接收端')
            time.sleep(.15)
        with c:
            verify(c,True,entry['pid'])
            while True:
                if not self.commands.empty():
                    cmd=self.commands.get_nowait()
                    send(c,cmd)
                    if cmd['command']=='detach':return
                if not c.poll(.5):
                    if not current():return
                    continue
                data,batch=receive(c)
                if data['project']!=str(self.root):raise Halt('当前已有其他工程的现场服务')
                for k in ('job','paused','changing','ending','authorized','title','started','count','limit'):
                    setattr(self,k,data[k])
                first=not self.state
                prev=self.state
                self.state=data
                if first:
                    self.bus.put(('online',data['until']))
                    self.bus.put(('stage',data['stage']))
                if first or prev['online']!=data['online']:self.bus.put(('link',data['online']))
                for item in batch:self.bus.put(item)
