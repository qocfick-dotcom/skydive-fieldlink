'use strict';
const $=id=>document.getElementById(id), set=(id,s)=>{const el=$(id);(el.querySelector(':scope > span')||el).textContent=s};
const mobile=location.hash.startsWith('#FC1.')||location.hostname.endsWith('.lhr.life')||sessionStorage.wide==='1';
const startCode=location.hash.slice(mobile?5:1);
if(mobile){
 sessionStorage.wide='1';
 set('guide','4G / 5G 跨网通话 · 业务数据加密。请保持浏览器在前台。');
 set('mode','跨网 · 电脑处理');
}
let ice=[],codec=null,waitFrame=false,lastVoice=0,lastPreview=0;
let lineTicket='',linked=false,liveConnected=false,desktopBridge=false,engineName='';
function line(d){
  if(!d.dialog)return;
  const prev=linked,changed=lineTicket!==d.dialog.ticket;
  lineTicket=d.dialog.ticket;linked=d.dialog.linked;
  if(changed)$('viaDialog').checked=false;
  $('joinDialog').hidden=!lineTicket||engineName.startsWith('Codex');
  $('linkDialog').hidden=!lineTicket||cloud;
  $('linkDialog').classList.toggle('on',linked);
  set('linkDialog',linked?'退出问答':'转写问答');
  set('lineState',cloud?(liveConnected?'实时语音已接通':'正在接通实时语音'):linked?'Codex 转写问答已连接':'本机问答');
  set('lineHint',cloud?(liveConnected?'可连续说话，随时打断':'请等接通提示音，再开始说话'):linked?(d.dialog.pending?'等待回答 · '+d.dialog.pending+' 条':'发文字或转写，开相机时随问题附图'):lineTicket?'接入后转写、文字及所选画面进入当前对话':'等待电脑端接听');
  if(cloud&&liveConnected&&desktopBridge){
    set('lineState',linked?'实时语音 · 原对话已接听':'实时语音 · 原对话未接听');
    set('lineHint',linked?(d.dialog.pending?'电脑正在处理 '+d.dialog.pending+' 条':'工程问题和画面交给电脑上的原对话'):'工程查询需要在原对话中说“接听手机”');
    return;
  }
  if(prev&&!linked&&!lineTicket)warn('Codex 已停止接听，已回到本机问答');
  if(!prev&&linked){warn('');status('已接入，请说话')}
}
$('linkDialog').onclick=()=>send({type:'dialog',ticket:linked?'':lineTicket});
$('viaDialog').onchange=()=>{if($('viaDialog').checked)$('cloud').checked=false};
$('cloud').onchange=()=>{if($('cloud').checked)$('viaDialog').checked=false};
history.replaceState(null,'','/');
let ws,rtc,dc,ctx,proc,source,output,oscBuffer,stream=new MediaStream();
let busyPair=startCode,active=false,closed=false,sourceReady=false,ready=false;
let muted=false,voiceEvents=true,camera='environment',since=0,engine={},lastSpeak=0;let wake=null;
let conn='ws',retry=0,camTimer,rtcTimeout,cloud=false,anim=0,seq=0,lag=0,offset=0;
const cleanups=new Set();
const send=d=>{
  if(ws?.readyState!==1)return;
  if(mobile)return ws.relay.send(d);
  ws.send(d instanceof Blob?d:JSON.stringify(d));
};
const warn=s=>{
  $('warning').hidden=!s;set('warning',s);set('chatNotice',s);
  if(!active&&s)set('guide',s);
};
function sendingReady(){
  const ok=ready&&(!cloud||liveConnected);
  set('chatNotice',!ready?'重新连接中…':ok?$('warning').textContent:'接通后即可发送');
  return ok;
}
const status=s=>{
  set('state',s);
  $('stage').classList.toggle('speaking',/听…|正在回答|播报中|正在播报/.test(s));
};
function sheet(kind){
  const chat=kind==='chat';
  $('shade').hidden=!kind;
  $('chat').hidden=!chat;
  $('extras').hidden=kind!=='extras';
  $('stage').inert=$('room').querySelector('.footer').inert=!!kind;
  if(!kind){$('message').blur();return}
  set('sheetTitle',chat?'消息':'更多');
  if(chat){$('messages').classList.remove('new');sendingReady()}
  $('dismiss').focus({preventScroll:true});
}
$('messages').onclick=()=>sheet('chat');
$('more').onclick=()=>sheet('extras');
$('dismiss').onclick=()=>sheet();
$('shade').onclick=e=>{if(e.target===$('shade'))sheet()};
document.addEventListener('keydown',e=>{if(e.key==='Escape')sheet()});
function endScreen(){
  sheet();$('link').classList.remove('up');
  for(const k of ['choices','joinDialog','cloudRow'])$(k).hidden=true;
  set('project','');set('guide','');
}
const tracks=k=>stream.getTracks().filter(x=>x.kind===k&&x.readyState==='live');
const pcmTurns=new Map();
function receipt(rid,state){send({type:'playback',state,rid})}
function finishPCM(id){
  const turn=pcmTurns.get(id);
  if(!turn||turn.nodes||!turn.done)return;
  pcmTurns.delete(id);receipt(id,'end');status(muted?'已静音':'请继续说');
}
function interrupt(){
  for(const id of pcmTurns.keys())receipt(id,'interrupted');
  pcmTurns.clear();
  ++seq;prevFull=false;pendingAudio=null;
  for(const n of cleanups){try{n.stop()}catch{}}
  cleanups.clear();
  window.speechSynthesis?.cancel();
  if(ctx)anim=ctx.currentTime;
}
function speak(s){
  if(!window.speechSynthesis){warn('请直接阅读回答，当前浏览器无法播报');send({type:'playback',state:'error'});return}
  const u=new SpeechSynthesisUtterance(s);
  u.lang='zh-CN';u.rate=1.15;
  u.onstart=()=>send({type:'playback',state:'start'});
  u.onend=()=>send({type:'playback',state:'end'});
  u.onerror=e=>{if(!['interrupted','canceled'].includes(e.error)){
    send({type:'playback',state:'error'});warn('浏览器未能播报，请点重听');
  }};
  speechSynthesis.speak(u);
}
const spokenReplies=new Map();
let pendingAudio=null,audioQueue=Promise.resolve();
let prevFull=false,playPad=.32,protect=true,quietUntil=0;
function protectMic(){
  if(!protect||!liveConnected||!mobile||!engineName.startsWith('Codex')||conn!=='ws')return false;
  const now=performance.now();
  if(cleanups.size)quietUntil=now+320;
  return now<quietUntil;
}
function sendStart(){
  const compact=cloud&&mobile&&engineName.startsWith('Codex')&&ctx?.decodeAudioData&&document.createElement('audio').canPlayType('audio/mpeg');
  send({type:'start',cloud,codec:compact?'mp3':'pcm',protect});
}
function liveMP3(d){
  const sock=ws,turn=seq,ac=ctx;
  if(!ac||!active)return;
  const valid=()=>turn===seq&&sock===ws&&active&&ac===ctx;
  const report=(state,played=0,gap=0)=>{if(valid())send({type:'playback',codec:'mp3',state,at:d.at,segment:d.segment,played,gap})};
  audioQueue=audioQueue.then(async()=>{
    if(!valid())return;
    if(ac.state!=='running')await ac.resume().catch(()=>{});
    const bytes=Uint8Array.from(atob(d.data),c=>c.charCodeAt(0));
    const decoded=await ac.decodeAudioData(bytes.buffer);
    if(!valid())return;
    // Most engines trim encoder delay using the LAME header. Account for those that do not.
    const want=d.samples/24000,extra=decoded.duration-want;
    // Some Web Audio builds leave the 529-sample decoder delay, others return exact length.
    const offset=extra>=.045?Math.min(extra,1105/24000):Math.abs(extra-529/24000)<.001?Math.max(0,extra):0;
    const duration=Math.min(want,decoded.duration-offset);
    if(!Number.isFinite(duration)||duration<=0)throw Error('invalid audio');
    const now=ac.currentTime;
    const gap=prevFull?Math.min(60000,Math.max(0,Math.round((now-anim)*1000))):0;
    if(gap>35)playPad=Math.min(.85,playPad+.12);
    const start=anim>=now+.004?anim:now+playPad;
    const node=ac.createBufferSource();node.buffer=decoded;node.connect(ac.destination);
    node.onended=()=>{
      cleanups.delete(node);
      if(!valid())return;
      report('end',Math.round(duration*1000),gap);
      if(!cleanups.size)status(muted?'已静音':'请继续说');
    };
    if(!cleanups.size){status(protect?'播报中 · 点打断可插话':'正在回答 · 可以打断');report('start')}
    node.start(start,offset,duration);cleanups.add(node);
    anim=start+duration;prevFull=want>=7.999;
  }).catch(()=>{if(valid()){report('error');warn('音频解码失败，已改用原始音频')}});
}
function voiceClip(d){
  const turn=seq,sock=ws;
  const report=state=>{if(active&&sock===ws)send({type:'playback',state})};
  report('received');
  spokenReplies.set(d.line,d);
  if(spokenReplies.size>4)spokenReplies.delete(spokenReplies.keys().next().value);
  audioQueue=audioQueue.then(async()=>{
    if(turn!==seq||!active||sock!==ws)return;
    if(!ctx){report('error');speak(d.line);return}
    if(ctx.state!=='running'){
      ctx.resume().catch(()=>{});
      await new Promise(resolve=>setTimeout(resolve,200));
    }
    if(turn!==seq||!active||sock!==ws)return;
    if(ctx.state!=='running'){
      pendingAudio=d;report('blocked');warn('请轻点屏幕开启声音');return;
    }
    const bytes=Uint8Array.from(atob(d.data),x=>x.charCodeAt(0));
    const decoded=await ctx.decodeAudioData(bytes.buffer);
    if(turn!==seq||!active||sock!==ws)return;
    const node=ctx.createBufferSource();node.buffer=decoded;node.connect(ctx.destination);
    node.onended=()=>{
      cleanups.delete(node);
      if(turn!==seq){report('interrupted');return}
      report('end');
      if(!cleanups.size)status(muted?'已静音':'请继续说');
    };
    anim=Math.max(anim,ctx.currentTime);
    node.start(anim);cleanups.add(node);
    anim+=decoded.duration;
    report('start');status('正在播报');
  }).catch(()=>{if(turn===seq&&active&&sock===ws){report('error');speak(d.line)}});
}
function beep(up){
  if(!ctx)return;
  const o=ctx.createOscillator(),g=ctx.createGain();
  o.frequency.value=up?930:590;
  g.gain.value=.055;g.gain.exponentialRampToValueAtTime(.0001,ctx.currentTime+.085);
  o.connect(g);g.connect(ctx.destination);o.start();o.stop(ctx.currentTime+.09);
}
function playPCM(d){
  if(!ctx){receipt(d.rid,'error');return}
  const a=Uint8Array.from(atob(d.data),x=>x.charCodeAt(0)),i=new Int16Array(a.buffer);
  const b=ctx.createBuffer(1,i.length,d.hz),out=b.getChannelData(0);
  for(let t=0;t<i.length;t++)out[t]=i[t]/32768;
  const n=ctx.createBufferSource();
  n.buffer=b;n.connect(ctx.destination);
  if(ctx.state!=='running'){ctx.resume().catch(()=>{});warn('请轻点屏幕恢复通话声音')}
  const rid=d.rid||'';
  let turn=pcmTurns.get(rid);
  if(!turn){
    turn={nodes:0,done:!rid};pcmTurns.set(rid,turn);
    const begin=()=>{
      if(pcmTurns.get(rid)!==turn||ctx.state!=='running')return;
      receipt(rid,'start');status('正在回答 · 可以打断');
    };
    if(ctx.state==='running')begin();else ctx.addEventListener('statechange',begin,{once:true});
  }
  turn.nodes++;
  const pad=(mobile&&liveConnected&&engineName.startsWith('Codex')&&!cleanups.size) ? 0.12 : 0;
  anim=Math.max(anim,ctx.currentTime+pad);
  n.start(anim);anim+=b.duration;cleanups.add(n);
  n.onended=()=>{
    cleanups.delete(n);
    if(pcmTurns.get(rid)===turn){turn.nodes--;finishPCM(rid)}
  };
}
function endPCM(id){const t=pcmTurns.get(id);if(t){t.done=true;finishPCM(id)}}
function insert(title,voice,items=[],label='现场助手',kind=''){
  $('intro')?.remove();
  const el=document.createElement('article');el.className=label==='你'?'user':kind;
  if($('chat').hidden)$('messages').classList.add('new');
  function add(tag,s){const node=document.createElement(tag);node.textContent=s;el.append(node)}
  add('small',label);add('h3',title);
  if(voice)add('p',voice);
  if((mobile||title==='电脑端 Codex')&&voice&&kind!=='edge'){
    const sayAgain=document.createElement('button');
    sayAgain.textContent='重听';sayAgain.onclick=()=>{interrupt();const d=spokenReplies.get(voice);if(d)voiceClip(d);else speak(voice)};
    el.append(sayAgain);
  }
  for(const s of items)add('p',s);
  $('answers').prepend(el);
  if(!$('chat').hidden)$('answers').scrollTop=0;
  while($('answers').children.length>14)$('answers').lastChild.remove();
}
function eventCard(d){
  const ev=d.events,sim=d.type==='demo';
  const first=ev.find(x=>x.point.startsWith('I'))||ev[0];
  if(!first)return;
  if(voiceEvents&&(sim||first.point.startsWith('I'))){
    beep(first.value);
    if(!sim&&!liveConnected&&Date.now()-lastSpeak>950){
      lastSpeak=Date.now();speak(first.name+'，'+first.value);
    }
  }
  const ms=Math.round(Date.now()+offset-d.received);
  insert(first.name+'　'+first.old+' → '+first.value,first.point+(d.count>1?'　共 '+d.count+' 个变化':''),
    ev.filter(x=>x!==first).slice(0,3).map(x=>x.point+' '+x.name+' '+x.old+' → '+x.value),
    sim?'模拟演示 · 与现场隔离':((d.source||'输入变化')+' · '+new Date().toLocaleTimeString()+(lag&&ms>=0?' · 传输约 '+ms+' ms':'')),'edge');
}
function update(d){
  engine=d.engine||engine;
  if('state'in d)set('source',d.state);
  if('ready'in d)$('source').classList.toggle('good',d.ready);
  let note='语音'+(engine.speech?'就绪':'加载中')+' · 视觉'+(engine.vision?'就绪':'加载中');
  if(engine.failed?.length)note+=' · 未就绪 '+engine.failed.join(' / ');
  if(d.excluded)note+=' · '+d.excluded+' 个点表差异已隔离';
  set('details',note+' · '+(engine.pdf||''));
}
async function message(d){
  if(closed)return;
  line(d);
  switch(d.type){
    case 'paired':
      ice=d.ice||[];retry=0;busyPair='';sessionStorage.rejoin=d.resume;ready=true;set('project',(d.project||'').split(' · ')[0]);set('roomProject',d.project);
      $('link').classList.add('up');set('link',mobile?'4G / 5G':'局域网');update(d);
      engineName=d.provider||'';
      $('cloudRow').hidden=!engineName;set('provider',engineName);
      set('title','现场助手');set('guide','');
      if(engineName.startsWith('Codex')){
        $('guard').hidden=!mobile;
        set('mode','Codex · 当前对话');
        set('title','Codex');set('provider','Codex 实时语音');
        set('explain','开启后，语音、视频和消息将发送至 Codex');
        if(!active)$('cloud').checked=true;
        $('viaDialog').checked=false;$('joinDialog').hidden=true;
      }else if(engineName.includes('千问')){
        set('title','千问');set('explain','开启后，通话内容会发送至百炼，按账号计费');
      }
      for(const k of ['join','voice','text'])$(k).disabled=false;
      if(!navigator.mediaDevices?.getUserMedia){
        $('join').disabled=$('voice').disabled=true;
        set('guide','浏览器没有开放音视频权限。请用系统浏览器核对证书，或选择「发消息」。');
      }
      if(active){sendingReady();sendStart();send({type:'mute',value:muted});redraw();connectRTC()}
      break;
    case 'denied':
      closed=true;closeMedia();$('room').hidden=true;$('welcome').hidden=false;
      endScreen();set('link','未连接');set('title','请重新扫码');set('explain','请从电脑通话台获取新二维码。');
      for(const k of ['join','voice','text'])$(k).disabled=true;
      break;
    case 'hello':update(d);status(cloud?'连接语音中':'已连接');break;
    case 'source':case 'tick':update(d);break;
    case 'previewAck': waitFrame=false;break;
    case 'engine':
      liveConnected=d.name!=='本机处理';cloud=liveConnected;desktopBridge=!!d.bridge;
      set('who',liveConnected?$('title').textContent:'现场助手');
      set('mode',desktopBridge?'Codex · 实时音视频':d.name);status(cloud?'请说话':'已切回本机');line({dialog:d.dialog||{linked:false,ticket:lineTicket}});
      if(liveConnected){if(tracks('audio').length)warn('');beep(true)}
      sendingReady();
      break;
    case 'answerSDP':
      if(rtc&&rtc.signalingState==='have-local-offer')await rtc.setRemoteDescription({type:'answer',sdp:d.sdp});break;
    case 'fallback':fallback();break;
    case 'input':if(linked||liveConnected||!$('chat').hidden){
      insert(d.text,'',[],'你');
      const fix=document.createElement('button');fix.textContent='更正';
      fix.onclick=()=>{$('message').value=d.text;$('message').focus()};
      $('answers').firstElementChild.append(fix);
    }status('正在处理…');break;
    case 'working':set('lineHint',d.text);status(d.text.length>18?'正在处理…':d.text);break;
    case 'subtitle':status(d.role==='user'?'正在听…':'正在回答');break;
    case 'listening':status('正在听…');break;
    case 'idle':status('请继续说');break;
    case 'warn':
      if(/HMI|点表差异/.test(d.message))set('diagnosis',d.message);
      else warn(d.message);
      break;
    case 'answer':status(muted?'已静音':'请继续说');insert(d.title,d.voice,d.items,d.query||d.source||'现场助手');break;
    case 'demo':case 'edges':eventCard(d);break;
    case 'desktopStop':status(d.sent?'已请求停止，须核对电脑状态':'当前工程无接管任务');break;
    case 'interrupt':interrupt();break;
    case 'liveMP3':liveMP3(d);break;
    case 'pcm':playPCM(d);break;
    case 'pcmEnd':endPCM(d.rid);break;
    case 'voiceClip':voiceClip(d);break;
    case 'tts':speak(d.line);break;
    case 'capture':snap();break;
    case 'pong':
      lag=Date.now()-d.at;offset=d.time+lag/2-Date.now();
      if(!mobile&&conn==='ws'){set('link','局域网');send({type:'linkStats',ms:lag})}
      break;
  }
}
function openSocket(){
  if(closed)return;
  const sock=ws=new WebSocket('wss://'+location.host+'/call');
  if(mobile){
    if(!busyPair&&!sessionStorage.rejoin){sock.close();message({type:'denied'});return}
    sock.relay=new RelayLink(sock,busyPair||sessionStorage.rejoin,!busyPair);
    sock.onmessage=e=>sock.relay.receive(e,d=>sock===ws?message(d):null);
  }else{
    sock.onopen=()=>send({pair:busyPair,resume:busyPair?'':sessionStorage.rejoin});
    sock.onmessage=e=>message(JSON.parse(e.data)).catch(()=>warn('画面或语音暂未就绪'));
  }
  sock.onclose=()=>{
    if(closed||ws!==sock)return;
    ready=false;liveConnected=false;shutdownRTC();interrupt();sendingReady();
    linked=false;set('lineState','重新连接中');set('lineHint','恢复连接后可重新开启转写问答');$('linkDialog').hidden=true;
    $('link').classList.remove('up');set('link','重新连接中');
    for(const k of ['join','voice','text'])$(k).disabled=true;set('source','信号已中断');$('source').classList.remove('good');status('暂停收发');
    if(++retry<15)setTimeout(openSocket,Math.min(5000,500*retry));
    else{closed=true;closeMedia();$('room').hidden=true;$('welcome').hidden=false;endScreen();set('link','连接中断');set('title','请重新扫码');set('explain','麦克风和相机已关闭')}
  };
}
function stopBackup(){
  clearInterval(camTimer);waitFrame=false;
  codec?.close();codec=null;
  if(source){source.disconnect();source=null}
  if(proc){proc.onaudioprocess=null;proc.disconnect();proc=null}
}
function shutdownRTC(){
  clearTimeout(rtcTimeout);stopBackup();
  if(rtc){const p=rtc;rtc=null;p.close()}
  dc=null;conn='ws';
}
function fallback(){
  shutdownRTC();send({type:'ws'});backup();
}
function backup(){
  set('link',mobile?'4G/5G · 加密中继':'局域网 · WSS');
  if(mobile)codec=new MobileVoice(data=>{lastVoice=Date.now();send(data)});
  if(tracks('audio').length&&ctx){
    source=ctx.createMediaStreamSource(stream);
    proc=ctx.createScriptProcessor(mobile?2048:1024,1,1);
    proc.onaudioprocess=e=>{
      if(!ready||muted||ws.bufferedAmount>320000||protectMic()){
        if(codec&&!codec.paused){codec.reset();codec.paused=true}
        return;
      }
      if(codec)codec.paused=false;
      const input=e.inputBuffer.getChannelData(0),step=e.inputBuffer.sampleRate/16000;
      const pcm=new Int16Array(Math.floor(input.length/step));
      for(let i=0;i<pcm.length;i++)pcm[i]=Math.round(Math.max(-1,Math.min(1,input[Math.floor(i*step)]))*32767);
      if(mobile)codec?.feed(pcm);else send(new Blob(['A',pcm]));
    };
    source.connect(proc);proc.connect(ctx.destination);
  }
  camTimer=setInterval(()=>{
    if(!ready||!tracks('video').length||ws.bufferedAmount>60000)return;
    const now=Date.now(),age=now-lastPreview;
    const streaming=cloud&&engineName.startsWith('Codex');
    if(mobile&&((waitFrame&&age<3500)||(!streaming&&now-lastVoice<900&&age<2250)))return;
    if($('video').videoWidth&&$('video').readyState>=2){
      waitFrame=mobile;lastPreview=now;picture($('video'),'V',mobile?(streaming?640:linked?512:256):864);
    }
  },cloud&&engineName.startsWith('Codex')?(mobile?300:160):mobile?750:470);
}
async function connectRTC(){
  if(!stream.getTracks().length||!window.RTCPeerConnection){fallback();return}
  try{
    if(mobile||cloud)backup();
    const pc=rtc=new RTCPeerConnection({iceServers:ice});
    dc=pc.createDataChannel('events');
    dc.onmessage=e=>{
      if(pc!==rtc)return;
      if(!mobile&&typeof e.data==='string'&&e.data.startsWith('rtt:')){
        const ms=Math.max(0,Math.round(performance.now()-Number(e.data.slice(4))));
        if(Number.isFinite(ms)){
          set('link','局域网直连');
          send({type:'linkStats',ms});
        }
        return;
      }
      message(JSON.parse(e.data));
    };
    for(const track of stream.getTracks())pc.addTrack(track,stream);
    if(!tracks('audio').length)pc.addTransceiver('audio',{direction:'recvonly'});
    if(!mobile&&!tracks('video').length)pc.addTransceiver('video',{direction:'sendonly'});
    pc.ontrack=e=>{if(e.track.kind==='audio'){
      $('sound').srcObject=new MediaStream([e.track]);
      $('sound').play().catch(()=>warn('请点屏幕开启扬声器'));
    }};
    pc.onconnectionstatechange=()=>{
      if(pc!==rtc)return;
      if(pc.connectionState==='connected'){
        clearTimeout(rtcTimeout);stopBackup();conn='rtc';send({type:'rtc'});set('link',mobile?'WebRTC 已连通':'局域网直连');
        status(cloud&&!liveConnected?'正在接通实时语音':'请继续说');
      }else if(['failed','disconnected'].includes(pc.connectionState))fallback();
    };
    rtcTimeout=setTimeout(()=>{if(pc===rtc&&conn!=='rtc'){send({type:'iceFailure',reason:'timeout'});fallback()}},mobile?22000:6500);
    await pc.setLocalDescription(await pc.createOffer());
    if(pc.iceGatheringState!=='complete')await new Promise(resolve=>{
      pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==='complete')resolve()};
      setTimeout(resolve,mobile?3700:1100);
    });
    if(pc===rtc){
      const sdp=pc.localDescription.sdp;
      // Without a verified peer the phone initiates ICE. Never send LAN
      // addresses in mobile signalling, including related addresses.
      const offer=mobile?sdp.split('\r\n').filter(x=>!x.startsWith('a=candidate:')||/ typ (srflx|relay)( |$)/.test(x)).map(x=>x.startsWith('a=candidate:')?x.split(' ').slice(0,8).join(' '):x.startsWith('c=IN IP')?'c=IN IP4 0.0.0.0':x).join('\r\n'):sdp;
      send({type:'offer',sdp:offer});
    }
  }catch{fallback()}
}
function picture(img,type,size){
  const w=img.videoWidth||img.width,h=img.videoHeight||img.height;
  if(!w||!h||type==='V'&&!tracks('video').length)return;
  if(mobile&&type==='P')size=1120;
  const c=document.createElement('canvas'),k=Math.min(1,size/Math.max(w,h));
  c.width=Math.round(k*w);c.height=Math.round(k*h);
  c.getContext('2d').drawImage(img,0,0,c.width,c.height);
  const socket=ws;
  c.toBlob(b=>{if(b&&ready&&ws===socket&&(type==='P'||tracks('video').length))send(new Blob([type,b]));else if(type==='V')waitFrame=false},'image/jpeg',type==='P'?(mobile?.76:.92):(mobile?.41:.7));
}
function snap(){
  if(!tracks('video').length||!$('video').videoWidth){warn('请打开相机或从消息发送照片');return}
  picture($('video'),'P',1680);status('正在取图…');
}
function redraw(){
  const video=!!tracks('video').length;
  waitFrame=false;lastPreview=0;
  $('stage').classList.toggle('audioOnly',!video);
  $('noVideo').hidden=video;
  const silent=muted||!tracks('audio').length;
  $('mic').classList.toggle('lit',silent);
  $('mic').setAttribute('aria-pressed',String(silent));
  $('camera').setAttribute('aria-pressed',String(video));
  $('turn').hidden=!video;
  $('video').srcObject=video?new MediaStream(tracks('video')):null;
  send({type:video?'cameraOn':'cameraOff'});set('camera',video?'关相机':'开相机');set('mic',tracks('audio').length&&!muted?'静音':'开麦');
}
async function cameraOn(){
  const cap=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:camera},width:{ideal:1280},height:{ideal:720},frameRate:{ideal:12,max:18}}});
  const video=cap.getVideoTracks()[0];stream.addTrack(video);
  const sender=rtc?.getTransceivers().find(t=>t.receiver.track.kind==='video')?.sender;
  if(sender)await sender.replaceTrack(video);else if(active&&rtc)fallback();
}
async function cameraToggle(turn){
  if(tracks('video').length){
    for(const t of tracks('video')){t.stop();stream.removeTrack(t)}
    if(!turn){const sender=rtc?.getSenders().find(x=>x.track?.kind==='video');if(sender)await sender.replaceTrack(null).catch(()=>{});redraw();return}
    send({type:'cameraOff'});
    camera=camera==='environment'?'user':'environment';
  }
  try{await cameraOn()}catch{warn('相机未授权，可从消息发送照片')}
  redraw();
}
async function join(mode){
  if(active||!ready)return;
  for(const k of ['join','voice','text'])$(k).disabled=true;
  try{
    ctx=new (window.AudioContext||window.webkitAudioContext)();await ctx.resume();
    const warm=ctx.createBufferSource();warm.buffer=ctx.createBuffer(1,1,ctx.sampleRate);warm.connect(ctx.destination);warm.start();
  }catch{}
  if(mode!=='text'){
    try{stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}})}
    catch{warn('麦克风未授权，仍可输入文字')}
  }
  if(mode==='join')try{await cameraOn()}catch{warn('相机未授权，仍可拍照或语音')}
  if(closed||!ready){closeMedia();return}
  active=true;since=Date.now();$('room').hidden=false;$('welcome').hidden=true;
  cloud=$('cloud').checked&&!$('cloudRow').hidden;
  set('who',cloud?$('title').textContent:($('viaDialog').checked?'Codex':'现场助手'));
  if(mode==='text')sheet('chat');
  sendStart();
  if(!cloud&&$('viaDialog').checked&&lineTicket)send({type:'dialog',ticket:lineTicket});
  redraw();connectRTC();
  navigator.wakeLock?.request('screen').then(r=>wake=r).catch(()=>{});
}
function closeMedia(){
  active=false;wake?.release();interrupt();spokenReplies.clear();shutdownRTC();
  for(const t of stream.getTracks())t.stop();
  $('video').srcObject=null;$('sound').srcObject=null;
  ctx?.close().catch(()=>{});
}
for(const k of ['join','voice','text'])$(k).onclick=()=>join(k);
$('mic').onclick=async()=>{
  if(!tracks('audio').length){
    try{
      const mic=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
      stream.addTrack(mic.getAudioTracks()[0]);fallback();muted=false;
    }catch{warn('请允许麦克风权限');return}
  }else muted=!muted;
  if(muted)codec?.reset();
  for(const a of tracks('audio'))a.enabled=!muted;
  send({type:'mute',value:muted});redraw();status(muted?'已静音':'请继续说');
};
$('camera').onclick=()=>cameraToggle(false);
$('turn').onclick=()=>cameraToggle(true);
$('snap').onclick=snap;
$('photo').onclick=()=>{if(sendingReady())$('file').click()};
$('file').onchange=async e=>{
  const f=e.target.files[0];if(!f)return;
  const url=URL.createObjectURL(f),i=new Image();i.src=url;
  try{await i.decode();picture(i,'P',1680)}finally{URL.revokeObjectURL(url);e.target.value=''}
};
$('guard').onclick=()=>{protect=!protect;send({type:'protect',value:protect});quietUntil=0;$('guard').classList.toggle('on',protect);set('guard','防误打断 '+(protect?'开':'关'));status(protect?'播报时暂停收音，点打断播报可插话':'可直接说话打断')};
$('stopDesktop').onclick=()=>{sheet();send({type:'desktopStop'});status('正在请求停止电脑接管')};
$('break').onclick=()=>{sheet();interrupt();quietUntil=0;send({type:'interrupt'});status('播报已打断，请说话')};
$('events').onclick=()=>{voiceEvents=!voiceEvents;$('events').classList.toggle('on',voiceEvents);set('events','对点播报 '+(voiceEvents?'开':'关'))};
$('demo').onclick=()=>{sheet('chat');send({type:'demo'})};
function ask(q){
  if(!q.trim()||!sendingReady())return false;
  interrupt();
  if(cloud)insert(q.trim(),'',[],'你');
  send({type:'ask',text:q.trim()});
  return true;
}
$('form').onsubmit=e=>{e.preventDefault();if(ask($('message').value))$('message').value=''};
document.querySelectorAll('.chips button').forEach(b=>b.onclick=()=>{sheet('chat');if(!ask(b.textContent))$('message').value=b.textContent});
$('hang').onclick=()=>{
  closed=true;sessionStorage.removeItem('rejoin');
  // Stop capture immediately. Give the station time to consume the encrypted
  // bye, rotate the code, and finish the WebSocket closing handshake first.
  const ending=ws;
  send({type:'bye'});ready=false;closeMedia();
  setTimeout(()=>{if(ending?.readyState===1)ending.close(1000)},4000);
  $('room').hidden=true;$('welcome').hidden=false;
  endScreen();$('answers').replaceChildren();set('link','已结束');set('source','已断开');set('title','通话已结束');set('explain','麦克风和相机已关闭。下次请扫电脑上的新配对码。');
  for(const k of ['join','voice','text'])$(k).hidden=true;
};
window.addEventListener('pagehide',()=>{closed=true;closeMedia();ws?.close()});
document.addEventListener('pointerdown',()=>{
  if(ctx&&ctx.state!=='running')ctx.resume().catch(()=>{});
  if(pendingAudio){const msg=pendingAudio;pendingAudio=null;warn('');voiceClip(msg)}
  if($('sound').srcObject&&$('sound').paused)$('sound').play().catch(()=>{});
});
setInterval(()=>{
  if(!active)return;
  const t=Math.floor((Date.now()-since)/1000);
  set('time',String(Math.floor(t/60)).padStart(2,'0')+':'+String(t%60).padStart(2,'0'));
  if(ready&&!mobile&&conn==='rtc'&&dc?.readyState==='open')dc.send('rtt:'+performance.now().toFixed(2));
  if(ready&&t%4===0)send({type:'ping',at:Date.now()});
},1000);
openSocket();
