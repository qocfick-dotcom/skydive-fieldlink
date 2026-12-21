'use strict';
(() => {
  let state=null, slot=0, waiting=false, digest='', lastPoint, age=0;
  const status={ready:'等待交接', handoff:'请在 20 秒内切到目标博途', releasing:'等待操作方放手', settling:'已切到博途，请停止输入', running:'Freefall 正在导航', watching:'只读观察中',completed:'已核对落点',stopped:'已停止',incomplete:'未能核对全部步骤'};
  function draw(){
    if (!state)return;
    const r=state.result, steps=r.steps, plan=state.plans[slot], busy=['watching','handoff','releasing','settling','running'].includes(r.status);
    const pt=rows?.get(selected);
    const available=current && performance.now()-age<3000;
    put('pick',pt?[pt.point,pt.name,pt.symbol].join('　'):'未选中');
    const lock=waiting||busy||!available;
    $('execute').disabled=lock||!plan||state.blocked;
    $('observe').disabled=lock||!plan;
    $('cancel').disabled=!busy;
    $('ask').disabled=lock||!!state.pending||!pt||current.excluded.includes(selected);
    $('heading').textContent=index.station+' 工控协作';
    put('ttl',Math.ceil(state.remaining/60)+' 分钟后失效');
    put('reply',state.pending?'等待 Codex 取件 · '+state.pending.point+'　'+state.pending.symbol:
      state.answer?'Codex · '+state.answer.point+'　'+state.answer.text:'选中下方点位提交分析，等待 Codex 查询程序引用。');
    const key=JSON.stringify([slot,lock,r,state.blocked,selected,state.token]);
    if(key===digest)return;
    digest=key;
    $('routeMenu').replaceChildren(...state.plans.map((p,i)=>{
      const b=node('button',p.label+(p.point?' · '+p.point:''));
      b.disabled=lock; b.setAttribute('aria-pressed',String(i===slot));
      b.onclick=()=>{slot=i;draw()};
      return b;
    }));
    const nodes=(plan?.steps||[]).map((s,i)=>{
      const label=({tab:'返回 ',member:'选择 ',open:'打开 ',follow:'引用 → '})[s.op]+(s.op==='member'?s.member:s.target)+(s.line?' L'+s.line:'');
      return node('span',(i+1)+'  '+label,r.label===plan.label&&i<steps.length?'done':'');
    });
    $('road').replaceChildren(...(nodes.length?nodes:[node('p','本次会话仅查询，未发布导航路线。')]));
    put('outcome',(status[r.status]||'需核对')+(r.label?' · '+steps.length+'/'+(r.total||state.plans.find(p=>p.label===r.label)?.steps.length):''));
    put('duration',r.wall_ms!=null?(r.wall_ms/1000).toFixed(2)+' s':'');
    put('hint',state.blocked?'导航已锁定，请核对终态。'+(r.issue||''):
      r.issue|| (r.label?r.label+(r.origin==='external'?' · 外部操作，仅记录观测到的顺序':' · 已验证步骤'):'只读计时用于观察外部操作，无法识别操作者身份。'));
    $('evidence').replaceChildren(...steps.map((s,i)=>{
      const li=node('li');li.append(node('b',String(i+1).padStart(2,'0')),
        node('span',[s.block||s.db||s.editor?.at(-1),s.member,s.line?'第 '+s.line+' 行':''].filter(Boolean).join(' · ')),
        node('span',(s.ms??s.at_ms)+' ms','right mono'));return li;
    }));
    $('evidence').scrollTop=$('evidence').scrollHeight;
    put('history',state.history.slice(-3).map(h=>h.label+' '+h.steps.length+'/'+h.total+' · '+h.wall_ms+' ms').join('　/　'));
  }
  async function send(op) {
    if(!state||waiting&&op!=='stop')return;
    waiting=true;draw();
    const payload=op==='stop'?{op}:op==='ask'?{op,token:state.token,point:selected}:{op,token:state.token,slot};
    try{
      const r=await fetch('/desk/action',{method:'POST',headers:{'Content-Type':'application/json','X-Station':key},
        body:JSON.stringify(payload),cache:'no-store',credentials:'omit',signal:AbortSignal.timeout(4000)});
      if(!r.ok)throw Error();
    }catch{put('hint','请求未确认，请先核对执行记录。')}
    finally{waiting=false}
  }
  for(const [id,op] of [['execute','run'],['observe','observe'],['cancel','stop'],['ask','ask']])$(id).onclick=()=>send(op);
  async function refresh(){
    try{
      state=await data('desk');age=performance.now();
      if(lastPoint!==selected){
        lastPoint=selected;
        const i=state.plans.findIndex(x=>x.point===selected);
        if(i>=0&&!['watching','handoff','releasing','settling','running'].includes(state.result.status))slot=i;
      }
      if(index)draw();
    }catch{
      state=null;digest='';
      for(const id of ['execute','observe','ask'])$(id).disabled=true;
      put('outcome','工作台失去连接');put('hint','请核实工程窗口和会话。');
    }
    setTimeout(refresh,document.hidden?1700:450);
  }
  refresh();
})();
