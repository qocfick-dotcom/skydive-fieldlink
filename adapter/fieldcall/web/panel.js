'use strict';
const $=id=>document.getElementById(id), key=location.hash.slice(1)||sessionStorage.panel;
if(key)sessionStorage.panel=key;
const voiceSetup=new URLSearchParams(location.search).has('voice');history.replaceState(null,'','/');
let last='',active=true,wide=null,adapterKey='',lanBusy=false;
async function switchLan(ip=''){
  if(lanBusy)return;
  lanBusy=true;
  $('netMessage').textContent='正在识别业务网卡…';
  $('nics').disabled=$('detect').disabled=$('lan').disabled=$('wide').disabled=true;
  try{
    const r=await fetch('/lan',{method:'POST',headers:{'X-Field':key,'Content-Type':'application/json'},body:JSON.stringify({ip})});
    if(!r.ok)throw Error(await r.text());
    $('netMessage').textContent='';wide=false;last='';adapterKey='';$('qr').hidden=true;
  }catch(e){$('netMessage').textContent=e.message.slice(0,120)}
  finally{lanBusy=false;$('nics').disabled=$('detect').disabled=$('lan').disabled=$('wide').disabled=false}
}
$('nics').onchange=()=>switchLan($('nics').value);
$('detect').onclick=()=>switchLan();

function setPending(on){$('remaining').textContent=on?'请等待跨网配对码生成。':'选择 4G / 5G 可重新开启临时入口。'}
async function request(path,method='GET'){
  const r=await fetch('/'+path,{method,headers:{'X-Field':key}});
  if(!r.ok) throw Error('dashboard');
  return r.json();
}
async function configure(clear){
  const button=$(clear?'qClear':'qApply');
  button.disabled=true;
  try{
    const payload=clear?{clear:true}:{mobile:true,key:$('qKey').value,region:$('qRegion').value,workspace:$('qWorkspace').value};
    const pending=fetch('/qwen',{method:'POST',headers:{'X-Field':key,'Content-Type':'application/json'},body:JSON.stringify(payload)});
    $('qKey').value='';
    const r=await pending;
    if(!r.ok)throw Error(await r.text());
    $('qMsg').textContent=clear?'已移除密钥':'配置已接收。请在手机勾选百炼通话，首次接通时验证密钥。';
    $('qSetup').open=clear;
    if(!clear)wide=true;
    $('qr').hidden=true;last='';
  }catch(e){$('qMsg').textContent=e.message.slice(0,105)}
  finally{button.disabled=false}
}
$('qApply').onclick=()=>configure(false);
$('qClear').onclick=()=>configure(true);
if(voiceSetup)$('qSetup').open=true;
async function poll(){
  if(!active)return;
  try{
    const d=await request('info'+(last?'':'?qr=1'));
    $('station').disabled=!d.stationKey;
    $('station').onclick=()=>window.open('/station#'+d.stationKey,'_blank','noopener,noreferrer');
    const share=$('shareStation');
    share.hidden=!d.media?.camera;
    share.textContent=d.stationShare?'停止向诊断页共享相机':'在诊断页共享相机及识别结果';
    share.onclick=async()=>{
      share.disabled=true;
      try{await request(d.stationShare?'station-hide':'station-share','POST')}
      catch{share.textContent='相机状态已改变，请重试'}
      finally{share.disabled=false}
    };
    $('project').textContent=d.project;
    $('voiceConfig').hidden=!!d.codex;
    $('codexConfig').hidden=!d.codex;
    $('state').textContent=d.connected?'已配对':'等待手机';
    $('status').textContent=d.state;
    $('engine').textContent=['本机语音 '+(d.engine.speech?'可用':'未就绪'),'相机识别 '+(d.engine.vision?'可用':'未就绪'),d.engine.pdf].join('　');
    $('context').textContent=d.points+' 个点　·　'+d.source+'　·　'+(d.linked?(d.codex?'原对话已接听，待答 ':'转写问答已连接，待答 ')+d.pending+' 条':d.listening?'Codex 等待手机接入':d.provider||'本机问答');
    const loopback=d.host==='127.0.0.1';
    if(!lanBusy)wide=d.publicOn;
    const link=wide?d.mobile:loopback?'':d.url;
    const list=d.lanOptions||[],nic=list.find(x=>x.ip===d.host);
    const k=JSON.stringify([list,d.lanAuto,d.host]);
    if(adapterKey!==k&&!lanBusy){
      adapterKey=k;
      const el=$('nics');
      el.replaceChildren(new Option('自动选择 · 优先 USB 网卡',''));
      for(const n of list)el.add(new Option((n.kind==='usb'?'USB':'Wi-Fi')+' · '+n.name+' · '+n.ip,n.ip));
      el.value=d.lanAuto?'':nic?.ip||'';
    }
    $('nicBox').hidden=wide;
    $('qApply').disabled=d.connected;
    $('pairTitle').textContent=wide?'手机扫码接通':'局域网通话码';
    $('wide').classList.toggle('on',wide);
    $('lan').classList.toggle('on',!wide);
    $('endWide').hidden=!d.publicOn;
    $('trust').hidden=wide||loopback||d.connected||!link;
    $('net').textContent=wide?d.publicState:(nic?(nic.kind==='usb'?'USB 网卡':'Wi-Fi')+' · '+nic.name+'　':'局域网 · ')+d.host;
    $('how').textContent=wide?'用系统相机扫码，手机可直接使用移动数据。临时网址会变化，失效时请重扫。':(nic?.kind==='usb'?'手机连接 USB 网卡所在路由器的 Wi-Fi。':'手机与电脑连同一 Wi-Fi。')+'用相机扫上方通话码。';
    $('cert').textContent=d.certUrl;
    $('hash').textContent=d.cert.match(/.{1,4}/g).join(' ');
    if(d.certQr)$('certCode').src='data:image/png;base64,'+d.certQr;
    $('remaining').textContent=d.remaining&&link?'配对码剩余 '+Math.ceil(d.remaining/60)+' 分钟':'等待手机重新连接，也可以换码。';
    if(loopback&&!wide){
      $('net').textContent='仅电脑本机 · 跨网入口未开启';
      $('how').textContent=d.lanError||'选择「重新识别」查找已连接的 USB 网卡或 Wi-Fi，也可以使用 4G / 5G。';
      $('remaining').textContent='';
    }
    $('pair').hidden=d.connected;
    $('live').hidden=!d.connected;
    $('qr').hidden=!link;
    if(wide&&!link&&!d.connected)setPending(d.publicOn);
    if(last!==link){
      last=link;
      const key=wide?'mobileQr':'qr';
      if(last){
        const codes=d[key]?d:await request('info?qr=1');
        $('qr').src='data:image/png;base64,'+codes[key];
        if(!wide&&codes.certQr)$('certCode').src='data:image/png;base64,'+codes.certQr;
      }
    }
    $('preview').hidden=!d.frame;
    if(d.frame)$('preview').src='data:image/jpeg;base64,'+d.frame;else $('preview').removeAttribute('src');
    const m=d.media||{};
    $('linkStats').textContent=d.route==='local'?[
        m.transport==='rtc'?'局域网 WebRTC':'局域网 WSS',
        m.rtt_ms!=null?'手机往返 '+m.rtt_ms+' ms':'',
        m.rtc_setup_ms?'建立连接 '+m.rtc_setup_ms+' ms':'',
        m.video_fps?'接收 '+m.video_fps+' FPS':'',
        m.frame_age_ms!=null?'最近画面 '+m.frame_age_ms+' ms 前':''
      ].filter(Boolean).join('　·　'):'';
    if(d.codex){
      $('cState').textContent=m.live?m.thread_mode==='bridge'?(d.linked?'实时通话 · 原对话接听中':'实时通话 · 原对话未接听'):'实时通话 · 已续接':m.connecting?'正在接通':d.connected?'手机已配对':'等待扫码';
      $('cState').classList.toggle('good',!!m.live);
      $('cNote').textContent='电脑 ChatGPT 登录　·　对话尾号 '+d.codex+'　·　无需 API Key';
      $('cOut').textContent=(m.downlink_s||0).toFixed(1)+'s';
      if(m.transport==='rtc')$('cNote').textContent+='　·　WebRTC 直连';
      else if(m.compact_voice)$('cNote').textContent+='　·　加密中继，整句回放　·　手机已播 '+(m.played_s||0).toFixed(1)+' 秒　·　回执 '+(m.playback_ack_ms/1000).toFixed(1)+' 秒';
      $('cCam').textContent=m.video_up||0;
      $('cOps').textContent=m.queries||0;
      const tools=(m.mcps||[]).map(n=>n==='superplc'?'SuperPLC':'Freefall');
      $('cTools').textContent=m.thread_mode==='bridge'?(d.linked?'原对话已接听，已答 '+m.desktop_replies+' 条':'请回到原对话说“接听手机”，再提工程问题'):(tools.length?'工具已加载　'+tools.join(' · '):m.tools_done?'未取得工程工具清单':m.live?'工具正在加载':'接听后加载本机工程工具')+(m.recent_tools?.length?'　最近调用 '+m.recent_tools.at(-1):'');
    }
    $('qState').textContent=m.live?'已接通':m.connecting?'连接中':d.qwen?'已配置 · 待接通':'未配置';
    $('qClear').hidden=!d.qwen;
    $('qClear').disabled=d.connected;
    $('qState').classList.toggle('good',!!m.live);
    $('qNote').textContent=d.qwen?d.qwen+'　·　已查工程 '+(m.queries||0)+' 次　·　收到模型语音 '+(m.downlink_s||0)+' 秒':'接通后可以连续交谈、打断回答，或让电脑查询当前工程。手机单独选择是否开相机。';
    $('media').textContent=[m.muted?'已静音':'收到音频 '+(m.audio_s||0)+' 秒','转写 '+(m.transcripts||0)+' 句',
       m.camera?'相机已开 · '+m.previews+' 帧':'相机未开启','照片 '+(m.snaps||0)+' 张',
       ({sent:'电脑已发送语音',received:'手机收到语音',start:'手机开始播报',end:'手机播报完毕',error:'手机播报失败',blocked:'请轻点手机开声音',interrupted:'播报已打断'})[m.playback]||''].filter(Boolean).join('　·　');
    $('history').replaceChildren(...d.log.slice(-5).reverse().map(x=>{
      let el=document.createElement('article');
      el.textContent=x.text||x.message||x.state||x.voice||x.events?.map(r=>r.point+' '+r.name+' '+r.value).join('，')||x.title;
      return el;
    }));
    setTimeout(poll,d.connected?(d.route==='local'&&m.camera?160:480):1250);
  }catch{
    $('status').textContent='服务已结束或入口过期';
    $('qr').hidden=true;$('preview').hidden=true;
    setTimeout(poll,3000);
  }
}
$('rotate').onclick=async()=>{await request('rotate','POST');last='';$('qr').hidden=true};
$('wide').onclick=async()=>{wide=true;last='';$('qr').hidden=true;await request('mobile','POST')};
$('lan').onclick=()=>switchLan();
$('endWide').onclick=async()=>{wide=false;last='';$('qr').hidden=true;await request('local','POST')};
$('stop').onclick=async()=>{await request('stop','POST');active=false;document.body.textContent='通话服务已结束'};
poll();