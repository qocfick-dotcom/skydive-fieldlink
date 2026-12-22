"""Bounded HMI alarm capture and isolated standby previews. No desktop or device input."""
import asyncio, contextlib, datetime as dt, hashlib, json, os, re, html, base64
from pathlib import Path
import httpx, psutil, ipaddress
from common import HOME,ms
from transfers import validate_image

class Unavailable(Exception):pass

# Only a browser process may survive a request. No retained cookies, pages,
# HMI connections, screen data or PLC sessions.
class Renderer:
    def __init__(self):
        self.driver=self.browser=None
        self.lock=asyncio.Lock()
    async def get(self):
        async with self.lock:
            if self.browser and self.browser.is_connected():return self.browser
            from playwright.async_api import async_playwright
            if self.driver is None:self.driver=await async_playwright().start()
            self.browser=await self.driver.chromium.launch(channel='msedge',headless=True,
                args=['--disable-background-networking'],timeout=12000)
            return self.browser
    async def close(self):
        async with self.lock:
            if self.browser:
                with contextlib.suppress(Exception):await self.browser.close()
            if self.driver:
                with contextlib.suppress(Exception):await self.driver.stop()
            self.driver=self.browser=None

renderer=None

@contextlib.contextmanager
def exclusive():
    import win32con,win32file
    try:
        handle=win32file.CreateFile(str(HOME/'hmi.lock'),win32con.GENERIC_WRITE,0,None,
                win32con.OPEN_ALWAYS,win32con.FILE_ATTRIBUTE_NORMAL,None)
    except Exception as exc:
        raise Unavailable('HMI 采集通道忙或锁不可用。本条未执行。') from exc
    try:yield
    finally:handle.Close()

def station():
    spec=json.loads((HOME/'hmi.json').read_text('utf-8-sig'))
    return spec['scope']

def bound(root):
    try:
        settings(root)
        return True
    except (OSError,ValueError,KeyError,TypeError,Unavailable):return False

def intent(text):
    s=re.sub(r'[\s，,。！!]+','',text).lower()
    return s in ('hmi报警页截图','hmi实时报警页截图','截图当前hmi报警页面给我')

def offline_intent(text):
    s=re.sub(r'[\s，,。！!]+','',text).lower().removeprefix('hmi')
    return {'离线主页截图':'home','离线报警页截图':'alarms'}.get(s)

def settings(root):
    path=HOME/'hmi.json'
    if not path.is_file():raise Unavailable('本机未配置 HMI 适配器，无法核实画面。')
    spec=json.loads(path.read_text('utf-8-sig'))
    folder=Path(spec['folder'])
    if (root!=Path(spec['root']) or not folder.is_absolute() or not folder.is_relative_to(root)
            or folder.resolve()!=folder or not folder.is_dir()
            or not all(spec.get(k) for k in ('app','scope','version'))
            or set(spec['target'])!={'host','port','rack','slot'}):
        raise Unavailable('本地 HMI 配置与所选项目不匹配。')
    return folder,spec

def listener(port):
    matches={c.pid for c in psutil.net_connections(kind='tcp4') if c.status=='LISTEN'
             and c.laddr.port==port and c.laddr.ip=='127.0.0.1'}
    if not matches:return None
    if len(matches)!=1 or not next(iter(matches)):raise Unavailable('无法核实本机 HMI 服务。')
    return next(iter(matches))

def owner(port,folder,pid=None):
    found=listener(port)
    if not found:return None
    p=psutil.Process(found)
    if (pid is not None and pid!=found) or p.name().lower()!='node.exe' or Path(p.cwd())!=folder:
        raise Unavailable('HMI 端口由其他程序占用，未操作已有服务。')
    return found

@contextlib.asynccontextmanager
async def running(folder,spec,live,record,*,standby=False):
    record['capture_stage']='service'
    # Only observe operator-started local services. Never spawn a driver from chat.
    port=spec.get('standby_port' if standby else 'readonly_port')
    if not isinstance(port,int) or not 1024<=port<=65535:raise Unavailable('未配置对应的本机服务端口。')
    if not live():raise Unavailable('授权已结束。')
    pid=owner(port,folder)
    if not pid:raise Unavailable('本机 HMI 服务未就绪。')
    record['service']='existing_standby' if standby else 'existing_readonly'
    yield port,pid

def fault_reason(error):
    for pattern,reason in ((r'超时|ETIMEDOUT','通信超时'),(r'EHOSTUNREACH|ENETUNREACH','网络不可达'),
                           (r'ECONNREFUSED','连接被拒绝'),(r'ECONNRESET|连接已关闭|连接断开','连接中断')):
        if re.search(pattern,str(error),re.I):return reason
    return '通信故障'

def local_link_down(host):
    # Report a local symptom only after a failed read. An alternate route might work.
    try:
        target=ipaddress.ip_address(host)
        stats=psutil.net_if_stats()
        matches=[stats.get(name) for name,addrs in psutil.net_if_addrs().items() for a in addrs
                 if a.family==socket.AF_INET and a.netmask and a.netmask!='0.0.0.0'
                 and target in ipaddress.ip_network((a.address,a.netmask),strict=False)]
        return bool(matches) and all(s is not None and not s.isup for s in matches)
    except (ValueError,OSError,psutil.Error):return False

def check_link(link,spec,mode):
    if (not isinstance(link,dict) or any(link.get(k)!=v for k,v in spec['target'].items())
        or link.get('writesEnabled') is not (mode=='s7') or link.get('standby')):
        raise Unavailable('数据源与 HMI 工位配置不一致。')
    if link.get('error'):raise Unavailable('HMI 报告'+fault_reason(link['error'])+'，未取得有效读数。')
    if link.get('state')!='online' or not link.get('lastOkAt') or not link.get('reads'):return False
    if not 0<=ms()-link['lastOkAt']<=1000:raise Unavailable('HMI 数据已过期，无法确认当前报警。')
    return True

async def source(client,spec,record):
    x=(await client.get('/api/health')).raise_for_status().json()
    if x.get('app')!=spec['app'] or x.get('scope')!=spec['scope'] or x.get('version')!=spec['version']:
        raise Unavailable('当前 HMI 版本或工位未通过核对。')
    mode=x.get('mode')
    record['mode']=mode if mode in ('s7-readonly','s7-standby','s7','simulation') else 'unknown'
    plc=x.get('plc')
    if isinstance(plc,dict):
        record['link']={k:plc[k] for k in ('reads','errors','lastOkAt') if isinstance(plc.get(k),int)}
        if plc.get('state') in ('connecting','online','offline'):record['link']['state']=plc['state']
        if plc.get('error'):record['link']['fault']=fault_reason(plc['error'])
    return x

async def health(client,spec,temporary,live,record,baseline=None):
    for _ in range(45 if temporary and baseline is None else 12):
        if not live():raise Unavailable('授权已结束。')
        x=await source(client,spec,record)
        mode=x.get('mode')
        if mode not in ('s7-readonly','s7') or not x.get('liveDriver') or (temporary and mode!='s7-readonly'):
            raise Unavailable('当前 HMI 处于待机或模拟模式，未切换现场数据源。')
        plc=x.get('plc')
        try:ready=check_link(plc,spec,mode)
        except Unavailable as exc:
            if (isinstance(plc,dict) and plc.get('error') and plc.get('host')==spec['target']['host']
                    and local_link_down(spec['target']['host'])):
                record['local_link']='down'
                raise Unavailable(str(exc)+'\n电脑上与 PLC 同网段的网卡已断开，请检查网线或交换机。') from exc
            raise
        if ready:
            if baseline is None:return mode,plc
            if plc['errors']!=baseline['errors'] or plc['since']!=baseline['since']:
                raise Unavailable('采集过程中通信状态发生变化。')
            if plc['reads']>baseline['reads'] and plc['lastOkAt']>baseline['lastOkAt']:return mode,plc
        await asyncio.sleep(.12)
    raise Unavailable('未收到连续更新的 PLC 数据，无法确认当前报警。')

# Only read the active alarm tab. The HMI's own classification separates sequencer stops.
READ_PAGE="""() => {
 if (typeof img==='undefined'||!img||page!=='alarms'||alarmTab!=='now'||stale()||
     !document.querySelector('.nav [data-go="alarms"].active')||
     !document.querySelector('[data-atab="now"].on')||document.querySelector('#screen.stale')) return null;
 const alarms=activeAlarms(), stops=stopEntries();
 const rows=[...document.querySelectorAll('.atab tbody tr[data-alarm]')];
 const keys=[...alarms,...stops].map(a=>a.key).sort();
 if (JSON.stringify(keys)!==JSON.stringify(rows.map(r=>r.dataset.alarm).sort()))return null;
 if (!keys.length && !document.querySelector('.empty')) return null;
 return {source:img.source,quality:img.quality,link:img.link,at:img.at,mode:cfg.driverMode,
   keys,hard:alarms.filter(a=>a.lv<=2).length,soft:alarms.filter(a=>a.lv===3).length,
   stops:stops.length,first:rows.filter(r=>!r.dataset.alarm.startsWith('BC.')).slice(0,3)
     .map(r=>[r.cells[1].innerText,r.cells[2].firstChild.textContent])};
}"""

def verified(view,spec,mode,baseline):
    if not view or view.get('source')!='s7' or view.get('quality')!='good' or view.get('mode')!=mode:
        raise Unavailable('报警页没有显示有效的实时画面。')
    link=view['link']
    if (not check_link(link,spec,mode) or view['at']!=link['lastOkAt'] or link['reads']<=baseline['reads']
            or link['errors']!=baseline['errors'] or link['since']!=baseline['since']
            or view['hard']+view['soft']+view['stops']!=len(view['keys'])):
        raise Unavailable('画面和数据源未能相互核实。')

async def brief(browser,png,view):
    now=dt.datetime.fromtimestamp(view['at']/1000)
    markup=Path(__file__).with_name('alarm_card.html').read_text('utf8')
    lines=''.join('<div class="row"><b>'+html.escape(unit)+'</b><span>'+html.escape(text)+'</span></div>' for unit,text in view['first'])
    values=dict(HARD=view['hard'],SOFT=view['soft'],WAIT=view['stops'],RED='red' if view['hard'] else '',
                AMBER='amber' if view['soft'] else '',TIME=now.strftime('%H:%M:%S'),DATE=now.strftime('%Y.%m.%d'),
                ROWS=lines,LABEL='只读采集　·　点开看大图',IMAGE=base64.b64encode(png).decode('ascii'))
    markup=re.sub(r'__([A-Z]+)__',lambda m:str(values[m[1]]),markup)
    context=await browser.new_context(viewport={'width':1920,'height':2400},java_script_enabled=False)
    try:return await draw_card(await context.new_page(),markup)
    finally:await context.close()

async def draw_card(report,markup):
    await report.set_content(markup,wait_until='load',timeout=3500)
    if not await report.locator('img').evaluate('el => el.naturalWidth===1920 && el.naturalHeight===1080'):raise ValueError('invalid capture')
    data=await report.locator('#card').screenshot(timeout=3500)
    if len(data)>4194304 or validate_image(data)!='.png':raise ValueError('invalid report')
    return data

@contextlib.asynccontextmanager
async def viewer(origin):
    shared=renderer
    engine=shared or Renderer()
    try:
        browser=await engine.get()
        context=await browser.new_context(viewport={'width':1920,'height':1080},device_scale_factor=1,service_workers='block')
        try:
            page=await context.new_page()
            page.set_default_timeout(6500)
            async def resources(route):
                req=route.request
                if req.method=='GET' and req.url.startswith(origin+'/'):await route.continue_()
                else:await route.abort()
            await page.route('**/*',resources)
            def read_socket(ws):
                ws.on_message(lambda _:None)  # discard all browser-to-HMI frames, including controls
                if ws.url=='ws'+origin[4:]+'/plc':ws.connect_to_server()
            await page.route_web_socket('**/*',read_socket)
            yield browser,page
        finally:await context.close()
    finally:
        if not shared:await engine.close()

async def render(origin,spec,mode,baseline,live):
    async with viewer(origin) as (browser,page):
        await page.goto(origin+'/hmi/#alarms',wait_until='domcontentloaded')
        await page.wait_for_function(READ_PAGE)
        await page.evaluate('() => document.fonts.ready.then(()=>true)')
        if not live():raise Unavailable('授权已结束。')
        before=await page.evaluate(READ_PAGE)
        verified(before,spec,mode,baseline)
        png=await page.screenshot(type='png',timeout=4000)
        after=await page.evaluate(READ_PAGE)
        verified(after,spec,mode,baseline)
        if any(before[k]!=after[k] for k in ('keys','hard','soft','stops','first')) or after['at']<before['at']:
            raise Unavailable('截图时报警列表发生变化，未发送不一致的画面。')
        if len(png)>4194304 or validate_image(png)!='.png':raise Unavailable('图片未通过格式或大小校验。')
        try:report=await brief(browser,png,before)
        except Exception:report=None
        return png,before,report

async def capture(root,live,show,record):
    with exclusive():return await _capture(root,live,show,record)

async def _capture(root,live,show,record):
    if not live():raise Unavailable('授权已结束。')
    record.update(capture_stage='project',page='alarms')
    folder,spec=settings(root)
    show('stage','核对 HMI 数据源')
    async with asyncio.timeout(32), running(folder,spec,live,record) as (port,pid):
        origin='http://127.0.0.1:'+str(port)
        async with httpx.AsyncClient(base_url=origin,trust_env=False,follow_redirects=False,timeout=2) as c:
            record['capture_stage']='source'
            mode,a=await health(c,spec,True,live,record)
            record['capture_stage']='render'
            show('stage','核对报警页和实时读数')
            png,v,report=await render(origin,spec,mode,a,live)
            record['capture_stage']='verify'
            current,b=await health(c,spec,False,live,record,v['link'])
            if current!=mode or owner(port,folder,pid)!=pid or not live():raise Unavailable('采集期间服务或授权发生变化。')
            record.update(captured=v['at'],hard=v['hard'],soft=v['soft'],stops=v['stops'],
                          reads=[a['reads'],v['link']['reads'],b['reads']],sha256=hashlib.sha256(png).hexdigest())
    record.update(capture_stage='verified',layout='card' if report else 'original')
    return png,v,report or png

def standby_link(plc,spec):
    if (not isinstance(plc,dict) or any(plc.get(k)!=val for k,val in spec['target'].items())
            or plc.get('standby') is not True or plc.get('autoConnect') is not False
            or plc.get('writesEnabled') is not False or plc.get('state')!='offline'
            or plc.get('lastOkAt')!=0 or plc.get('reads')!=0 or plc.get('error')):
        raise Unavailable('未能核实离线状态，已停止截图。')

STANDBY_PAGE="""target => {
 if (typeof img==='undefined'||!img||img.quality!=='disconnected'||!img.link?.standby||
     cfg.driverMode!=='s7-standby'||page!==target||location.hash!=='#'+target||
     !document.querySelector('#screen.standby .strip.warn')?.innerText.includes('无现场数据')||
     document.querySelector('main.body')?.dataset.page!==target||
     document.querySelector('.nav .active')?.dataset.go!==target) return null;
 if (target==='alarms' && !document.querySelector('[data-atab="now"].on')) return null;
 return img.link;
}"""

async def capture_offline(root,live,show,record,target):
    with exclusive():return await _capture_offline(root,live,show,record,target)

async def _capture_offline(root,live,show,record,target):
    if not live():raise Unavailable('授权已结束。')
    if target not in ('home','alarms'):raise Unavailable('不支持该离线页面。')
    record.update(capture_stage='project',page=target)
    folder,spec=settings(root)
    show('stage','核对 HMI 离线预览')
    async with asyncio.timeout(30),running(folder,spec,live,record,standby=True) as (port,pid):
        origin='http://127.0.0.1:'+str(port)
        async with httpx.AsyncClient(base_url=origin,trust_env=False,follow_redirects=False,timeout=2) as c:
            async def verify():
                if not live() or owner(port,folder,pid)!=pid:raise Unavailable('临时服务或授权已变。')
                x=await source(c,spec,record)
                if x['mode']!='s7-standby' or x.get('liveDriver') is not False:
                    raise Unavailable('未核实待机模式，已停止截图。')
                standby_link(x.get('plc'),spec)
            record['capture_stage']='source'
            await verify()
            async with viewer(origin) as (_,page):
                # The first standby frame redirects #home to settings. Wait for it first.
                record['capture_stage']='standby'
                await page.goto(origin+'/hmi/#settings',wait_until='domcontentloaded')
                await page.wait_for_function(STANDBY_PAGE,arg='settings')
                record['capture_stage']='render'
                await page.evaluate("target => {location.hash='#'+target}",target)
                await page.wait_for_function(STANDBY_PAGE,arg=target)
                await page.evaluate('() => document.fonts.ready.then(()=>true)')
                if not live():raise Unavailable('授权已结束。')
                standby_link(await page.evaluate(STANDBY_PAGE,target),spec)
                at=ms()
                png=await page.screenshot(type='png',timeout=4000)
                record['capture_stage']='verify'
                standby_link(await page.evaluate(STANDBY_PAGE,target),spec)
                await verify()
                if len(png)>4194304 or validate_image(png)!='.png':raise Unavailable('图片格式或大小未通过核验。')
    record.update(capture_stage='verified',captured=at,layout='original',sha256=hashlib.sha256(png).hexdigest())
    return png
