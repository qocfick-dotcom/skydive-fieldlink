'use strict';
const $ = id => document.getElementById(id);
const put = (id, value) => { $(id).textContent = value };
const node = (name, text, cls) => {
  const el = document.createElement(name);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
const key = location.hash.slice(1) || sessionStorage.station;
history.replaceState(null, '', '/station');
if (key) sessionStorage.station = key;
const stamp = ms => {
  const d = new Date(ms);
  return d.toTimeString().slice(0, 8) + '.' + String(d.getMilliseconds()).padStart(3, '0');
};
let index, rows, current, selected, mode='all', page=0, shot, expiry, requestNo=0;
let lastTable='', lastEvents='', lastIndex=0;
const pageSize=10;
const source = {demo:'模拟回放', sim:'HMI 模拟', s7:'HMI · S7', hmi:'本机 HMI', superplc:'SuperPLC 订阅', project:'本地工程'};

async function data(kind, photo=false) {
  const r = await fetch('/station/'+kind, {
    headers:{'X-Station':key}, signal:AbortSignal.timeout(2300), cache:'no-store', credentials:'omit'
  });
  if (!r.ok) throw Error('station unavailable');
  return photo ? r.blob() : r.json();
}

function chart(events) {
  const svg=$('wave');
  svg.replaceChildren();
  const narrow=svg.clientWidth<500;
  svg.setAttribute('viewBox', narrow?'0 0 720 198':'0 0 720 138');
  function draw(name, attrs, text) {
    const x=document.createElementNS(svg.namespaceURI,name);
    for (const [k,v] of Object.entries(attrs)) x.setAttribute(k,v);
    if (text != null) x.textContent=text;
    svg.append(x);
  }
  for (const [level,y] of [[1,34],[0,96]]) {
    draw('text',{x:14,y:y+5},level);
    draw('path',{d:'M38 '+y+'H702',stroke:'#ccdcde','stroke-dasharray':'4 5'});
  }
  const last=events[0];
  $('emptyTrace').hidden=!!last;
  if (!last) {
    put('emptyTrace', current.ready?'最近 60 秒未记录到跳变':'暂无有效采样');
    return;
  }
  const end=last.at, begin=events.at(-1).at;
  const px=t=>begin===end?360:92+535*(t-begin)/(end-begin);
  const py=v=>v?34:96;
  for (const e of events) {
    const x=px(e.at), y=py(e.value);
    const x0=e.duration?px(Math.max(begin,e.at-e.duration)):x;
    draw('path',{d:'M'+x0+' '+py(e.old)+'H'+x+'V'+y, fill:'none',stroke:'#008370','stroke-width':3});
    draw('circle',{cx:x,cy:y,r:5,fill:'#008370',stroke:'white','stroke-width':2});
  }
  if(begin!==end) draw('text',{x:px(begin),y:narrow?155:124,'text-anchor':'middle'},stamp(begin));
  draw('text',{x:px(end),y:narrow?155:124,'text-anchor':'middle'},stamp(end));
  if(last.duration && last.at-last.duration>=begin) {
    const center=(px(last.at-last.duration)+px(last.at))/2;
    draw('text',{x:center,y:narrow?23:19,'text-anchor':'middle',fill:'#006b5f','font-weight':700},last.duration+' ms');
  }
}

function trace() {
  const row=rows.get(selected);
  if (!row) return;
  put('selected',row.point+' · '+row.name);
  const val=current.values[row.point];
  put('bit',val==null?'无当前读数':'当前值  '+val);
  const ev=current.events.filter(e=>e.point===selected);
  chart(ev);
  const last=ev[0], summary=node('p');
  if(last) {
    const msg=last.duration?'前一段'+(last.old?'高':'低')+'电平持续 '+last.duration+' ms':'缺少成对边沿';
    summary.append(node('strong',stamp(last.at)+'　'+last.old+' → '+last.value),'　'+msg);
  } else summary.textContent=row.symbol||'无符号信息';
  const refs=[...row.refs,...row.pages];
  $('traceDetails').replaceChildren(summary,node('p',refs.length?'工程引用　'+refs.join('　·　'):'未找到程序或图纸引用'));
}

function selectPoint(point) {
  selected=point;
  trace();
  for(const el of document.querySelectorAll('[data-point]')) el.classList.toggle('chosen',el.dataset.point===selected);
}

function table() {
  if(!current)return;
  const q=$('search').value.trim().toLowerCase().replace(/^%/,'');
  const changed=new Set(current.events.map(e=>e.point));
  const filtered=index.rows.filter(r=>
    (mode==='all'||mode===r.point[0]||(mode==='changed'&&changed.has(r.point))||
      (mode==='missing'&&current.values[r.point]==null)) &&
    [r.name,r.point,r.symbol].some(x=>x.toLowerCase().includes(q)));
  page=Math.min(page, Math.max(0,Math.ceil(filtered.length/pageSize)-1));
  const start=page*pageSize, visible=filtered.slice(start,start+pageSize);
  put('total',filtered.length+' 个点');
  put('range',filtered.length?'第 '+(start+1)+'–'+(start+visible.length)+' 项，共 '+filtered.length+' 项':'没有符合条件的点位');
  $('prev').disabled=page===0;
  $('next').disabled=start+pageSize>=filtered.length;
  const digest=JSON.stringify(visible.map(r=>[r.point,current.values[r.point],current.excluded.includes(r.point)]));
  if(lastTable===digest)return;
  lastTable=digest;
  $('points').replaceChildren(...visible.map(r=>{
    const tr=node('tr'), td=node('td'), val=node('td');
    tr.dataset.point=r.point;
    tr.classList.toggle('chosen',r.point===selected);
    const value=current.values[r.point], excluded=current.excluded.includes(r.point);
    td.append(node('button',r.point));
    val.append(node('span',excluded?'排除':value??'—',value===1?'lvl on':'lvl'));
    tr.append(td,node('td',r.name),node('td',r.symbol),val);
    tr.onclick=()=>{selectPoint(r.point);$('wave').closest('section').scrollIntoView({block:'nearest'})};
    return tr;
  }));
}
$('search').oninput=()=>{page=0;table()};
$('filters').onclick=e=>{
  if(!e.target.dataset.mode)return;
  mode=e.target.dataset.mode;page=0;
  for (const el of $('filters').children) el.setAttribute('aria-pressed',el.dataset.mode===mode);
  table();
};
$('next').onclick=()=>{page++;table()};
$('prev').onclick=()=>{page--;table()};

function eventList(d) {
  const digest=JSON.stringify([d.ready,d.events]);
  if(lastEvents===digest)return;
  lastEvents=digest;
  const entries=d.events.map(e=>{
    const btn=node('button',null,'event');
    btn.dataset.point=e.point;
    btn.classList.toggle('chosen',selected===e.point);
    btn.append(node('time',stamp(e.at)),node('b',rows.get(e.point)?.name||e.point),
      node('span',e.old+' → '+e.value),node('small', e.point+
        (e.duration?'　'+(e.old?'高':'低')+'电平 '+e.duration+' ms':'')));
    btn.onclick=()=>{selectPoint(e.point);$('wave').closest('section').scrollIntoView({block:'nearest'})};
    return btn;
  });
  $('events').replaceChildren(...(entries.length?entries:[node('p',d.ready?'最近 60 秒没有变化记录':'等待有效的信号数据')]));
}

function clearPhoto() {
  $('photo').hidden=true;
  $('photo').removeAttribute('src');
  if(shot)URL.revokeObjectURL(shot);
  shot=null;
}
function offline() {
  current=null; clearPhoto();
  $('workspace').hidden=true;
  $('notice').hidden=false;
  $('source').className='badge';
  put('source','未连接');put('call','手机状态未知');put('stamp','读数已清空');put('window','未核对工程窗口');
  put('notice','诊断会话不可用或已过期。请从电脑通话台重新打开工位诊断。');
}
function render(d) {
  current=d;
  $('workspace').hidden=document.hidden;
  put('clock',stamp(d.now).slice(0,8));
  put('heading',index.station+($('desk')?' 工控协作':' 工位诊断'));
  put('project',index.project+'　/　'+index.plc);
  put('window',d.windowPid?'工程窗口匹配 · PID '+d.windowPid:d.source==='demo'?'离线训练工程':'未确认匹配的工程窗口');
  put('call',d.connected?'手机已接入':'手机未接入');
  const simulated=['demo','sim'].includes(d.source);
  $('source').className='badge'+(simulated?' sim':d.ready?' ok':'');
  put('source',source[d.source]||'未知来源');
  const timeKind=d.source==='superplc'?'订阅接收':'采样';
  put('stamp',d.ready?timeKind+' '+stamp(d.sampled)+'　·　'+(d.now-d.sampled)+' ms 前':'暂无有效采样');
  const warnings=[];
  if(simulated)warnings.push(d.source==='demo'?'离线演示，以下均为模拟数据，未连接设备。':'当前为 HMI 模拟数据。');
  if(!d.ready)warnings.push(d.state+'，当前值、报警和步序均未知。');
  if(d.excluded.length)warnings.push('映射不一致，已排除 '+d.excluded.length+' 个点。');
  $('notice').hidden=!warnings.length;put('notice',warnings.join(' '));
  const n=Object.keys(d.values).length, last=d.events[0];
  $('valid').replaceChildren(String(n),node('em',' / '+index.rows.length));
  put('quality',d.ready?(n===index.rows.length?'点表完整':(index.rows.length-n)+' 个点暂无有效读数'):d.state);
  put('count',d.ready?(d.events.length===80?'80+':d.events.length):'—');
  put('last',last?last.point+'　'+last.old+' → '+last.value+'　'+stamp(last.at):'无变化记录');
  put('step',d.steps.length?d.steps[0].unit+' · '+d.steps[0].step:'—');
  put('reason',d.steps[0]?.reason||d.steps[0]?.name||'无步序反馈');
  put('alarmCount',d.alarms?.length??'—');
  put('firstAlarm',d.alarms?.[0]?.text||(d.alarms?'当前无报警':'无报警数据'));
  $('fault').classList.toggle('active',!!d.alarms?.length);
  $('alarms').replaceChildren(...(d.alarms?.length?d.alarms.map(a=>node('p',a.code+'　'+a.text,'warning')):
    [node('p',d.alarms?'当前无报警':'报警状态未知')]));
  $('steps').replaceChildren(...(d.steps.length?d.steps.map(x=>node('p',[x.unit+' · 步 '+x.step,x.name,x.reason].filter(Boolean).join('　'))):
    [node('p','当前步序未知')]));
  put('diagTime',d.diagnostic?stamp(d.diagnostic.at):'');
  $('diag').replaceChildren(...(d.diagnostic?.lines||['暂无 30 秒内的工程诊断摘要']).map(s=>node('p',s)));
  $('photoBox').hidden=d.camera==='off';
  put('photoStatus',d.camera==='live'?'手机相机 · 已共享':'等待新画面');
  put('vision',d.vision?[stamp(d.vision.at),d.vision.label,...d.vision.words].join(' · '):'');
  if(d.camera!=='live')clearPhoto();
  if(!rows.has(selected))selected=last?.point||index.rows[0]?.point;
  trace();table();eventList(d);
}

async function poll() {
  const seq=++requestNo, started=performance.now();
  try{
    if(!key)throw Error('no key');
    if(!index||Date.now()-lastIndex>15000) {
      index=await data('index');
      rows=new Map(index.rows.map(row=>[row.point,row]));
      lastIndex=Date.now();
    }
    const d=await data('state');
    if(seq!==requestNo)return;
    const remaining=d.ready?2500-(d.now-d.sampled):3000;
    const ttl=remaining-(performance.now()-started);
    if(ttl<=0)throw Error('expired');
    clearTimeout(expiry);
    expiry=setTimeout(offline,ttl);
    render(d);
    if(d.camera==='live'&&!document.hidden) {
      try {
        const blob=await data('photo',true);
        if(seq===requestNo&&current===d) {
          clearPhoto(); shot=URL.createObjectURL(blob);
          $('photo').src=shot;$('photo').hidden=false;
        }
      } catch {clearPhoto()}
    }
  } catch {if(seq===requestNo)offline()}
  if(seq===requestNo)setTimeout(()=>{if(seq===requestNo)poll()},document.hidden?5000:current?550:2000);
}
document.addEventListener('visibilitychange',()=>{
  if(document.hidden){clearPhoto();$('workspace').hidden=true}
  else poll();
});
poll();
