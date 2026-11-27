/* 科研验收：机器核对文件身份，人工记录科研判断；固定提交回执可安全重读。 */
(function(){
  'use strict';
  const BASE='/api/proactive/task-reminders/', LABEL={accepted:'人工验收通过',needs_work:'需要修改',insufficient_evidence:'证据不足'};
  const RUN={ok:'执行完成',partial:'部分完成',failed:'失败',interrupted:'中断'};
  const CURRENT={unchanged:'未变化',changed:'已变化',missing:'已不存在',unavailable:'不可读取'};
  const FILE={ready:'可读非空',empty:'空文件',missing:'缺失',oversize:'超出读取上限',unstable:'读取时变化',unavailable:'不可读',unchanged:'内容未变化',changed:'内容已变化'};
  const stores=new Map();let host=null,tid='',epoch=0;
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const id=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
  const live=()=>host&&document.getElementById('task-review-dialog')===host;
  const el=k=>host?.querySelector('[data-review-field="'+k+'"]');
  const state=()=>stores.get(tid);
  const url=(t,suffix='')=>BASE+t+'/reviews'+suffix;
  async function request(path,method='GET',body){
    const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),8000);
    try{const r=await fetch(path,{method,signal:ctl.signal,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});const v=await r.json();
      if(!r.ok||v.status!=='ok'){const e=new Error(typeof v.detail==='string'?v.detail:'服务未确认操作');e.status=r.status;throw e;}return v;
    }finally{clearTimeout(timer);}
  }
  function remember(){
    if(!live())return;const s=state();if(!s||s.submission||!el('notes'))return;
    s.notes=el('notes').value;s.decision=el('decision').value;s.ack=el('ack').checked;s.complete=el('complete').checked;
    if(el('criteria')&&!s.task?.plan_context)s.criteria=el('criteria').value;
    s.keys=Array.from(host.querySelectorAll('[data-review-evidence]')).filter(x=>x.checked).map(x=>x.dataset.reviewEvidence);
  }
  function fileLinks(item){return `<a href="/api/workflows/output/download?path=${encodeURIComponent(item.path)}" download>下载核对</a>`;}
  function paint(){
    if(!live())return;const s=state(),p=s.prepared,disabled=s.busy||!!s.submission;
    const current=s.history?.current;
    const old=s.history?.reviews||[];
    const frozen=s.task?.plan_context;
    host.innerHTML=`<div class="tr-card" role="dialog" aria-modal="true" aria-labelledby="tr-title"><div class="tr-bar"><h2 id="tr-title">科研任务证据验收</h2><button type="button" data-review-action="close">关闭</button></div>
      <p>${esc(s.task?.title||'正在读取任务…')}</p><p>机器只核对来源、运行状态与文件身份。请阅读产物后填写科研判断及依据。</p><p role="status">${esc(s.message)}</p>
      ${frozen?`<details open><summary>批准时目标 · 版本 ${frozen.project_revision}</summary><p>${esc(frozen.objective)}</p><p>执行说明：${esc(frozen.step.instructions)}</p><p>预期产物：${esc(frozen.step.output)}</p></details>`:''}
      ${s.task?`<label>验收要求${frozen?'（批准时快照）':''}<textarea data-review-field="criteria" maxlength="600" rows="3"${frozen?' readonly':''}${disabled?' disabled':''}>${esc(frozen?frozen.step.acceptance:s.criteria)}</textarea></label>
      <label>实际终态运行<select data-review-field="run"${disabled?' disabled':''}><option value="">请选择运行</option>${s.runs.map(r=>`<option value="${esc(r.run_id)}"${r.run_id===s.run?' selected':''}>${esc(r.name)} · ${RUN[r.status]} · ${esc(r.run_id)}</option>`).join('')}</select></label>
      <button type="button" data-review-action="prepare"${disabled||!s.run?' disabled':''}>重新读取并核对证据</button><button type="button" data-review-action="refresh"${disabled?' disabled':''}>重读任务与验收记录</button>
      ${s.next!==null?`<button type="button" data-review-action="more"${disabled?' disabled':''}>加载更多实际运行</button>`:''}`:''}
      ${p?`<section><h3>机器结构检查</h3><p>${esc(p.machine_scope)}</p><p>任务与批准来源一致；运行状态 ${esc(RUN[p.run.status])}。</p>${p.warnings.length?`<ul>${p.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}</ul>`:'<p>结构核对未报告限制。</p>'}
      ${p.evidence.map(e=>`<div class="tr-file"><label><input type="checkbox" data-review-evidence="${esc(e.key)}"${s.keys.includes(e.key)?' checked':''}${disabled?' disabled':''}> ${esc(e.key)} · ${esc(FILE[e.state]||e.state)}</label><p>${esc(e.path)}</p><p>${esc(e.reason)}${e.sha256?' · SHA256 '+esc(e.sha256):''}</p>${e.state==='ready'?fileLinks(e):''}</div>`).join('')||'<p>没有已登记的产物。</p>'}</section>`:''}
      ${s.task?`<h3>人工科研决定</h3><label>决定<select data-review-field="decision"${disabled?' disabled':''}>${Object.entries(LABEL).map(([k,v])=>`<option value="${k}"${s.decision===k?' selected':''}>${v}</option>`).join('')}</select></label>
      <label>判断依据、差距与局限<textarea data-review-field="notes" rows="4" maxlength="2000"${disabled?' disabled':''}>${esc(s.notes)}</textarea></label>
      <label><input type="checkbox" data-review-field="ack"${s.ack?' checked':''}${disabled?' disabled':''}> 我已核对上方失败、警告及机器未通过/未声明验收的局限</label>
      <label><input type="checkbox" data-review-field="complete"${s.complete?' checked':''}${disabled?' disabled':''}> 人工通过后同时将任务标记完成（默认只记录决定）</label>
      <button type="button" data-review-action="submit"${disabled||!p?' disabled':''}>保存人工验收决定</button>`:''}
      ${s.submission?`<p>提交尚未确认，保留原内容与请求号。重新读取回执或重试同一请求。</p><button type="button" data-review-action="receipt"${s.busy?' disabled':''}>重读提交回执</button><button type="button" data-review-action="retry"${s.busy?' disabled':''}>重试原提交</button>`:''}
      <section><h3>历史人工记录</h3>${current?`<p>最新记录的当前核对：任务 ${esc(CURRENT[current.task_state]||'无法判读')} · 运行账本 ${esc(CURRENT[current.run_state]||'无法判读')}${current.newer_run?' · 有其他运行，原决定仅针对下面记录的运行':''}</p><p>${esc(current.run_reason)}</p>${current.evidence.map(e=>`<p>${esc(e.key)} · ${esc(FILE[e.state]||e.state)} · ${esc(e.reason)}</p>`).join('')}`:''}
      ${old.map(r=>`<details><summary>${esc(LABEL[r.decision])} · ${esc(new Date(r.created_at*1000).toLocaleString())} · ${esc(r.run.run_id)}</summary><p>作者：用户 · 历史决定；${r.complete_task?'同时标记任务完成':'仅记录决定'}</p><p>当时标准：${esc(r.criteria)}</p><p>依据：${esc(r.notes)}</p>${r.evidence.map(e=>`<p>${esc(e.key)} · 当时 SHA256 ${esc(e.sha256)}</p>`).join('')}</details>`).join('')||'<p>尚未读取记录，或尚无人工验收记录。</p>'}</section></div>`;
  }
  function validRun(r,t){return r&&r.task_context?.id===t&&RUN[r.status]&&/^[A-Za-z0-9_.-]{1,160}$/.test(r.run_id||'')&&Array.isArray(r.steps);}
  async function load(more=false){
    const t=tid,s=state(),token=epoch;s.busy=true;paint();
    try{
      const data=await request(BASE+t),runs=await request(BASE+t+'/runs?limit=20&offset='+(more?s.next:0));
      if(data.task?.id!==t||runs.task_id!==t||!Array.isArray(runs.runs)||runs.runs.some(r=>r.task_context?.id!==t))throw new Error('任务或运行回执身份不一致');
      s.task=data.task;s.runs=more?s.runs.concat(runs.runs.filter(r=>validRun(r,t))):runs.runs.filter(r=>validRun(r,t));s.next=runs.next_offset;
      if(s.task.plan_status==='unavailable'||s.task.source_status==='unavailable')throw new Error('任务原来源缺失或损坏，不能验收');
      if(!s.run&&s.runs.length)s.run=s.runs[0].run_id;
      if(s.run&&!s.runs.some(r=>r.run_id===s.run)){const r=await request('/api/workflows/runs/'+s.run);if(validRun(r,t))s.runs.unshift(r);else throw new Error('所选运行尚未结束或与此任务不一致');}
      try{const h=await request(url(t));if(h.task_id!==t||!Array.isArray(h.reviews)||h.reviews.some(r=>r.task_id!==t))throw new Error('验收回执身份不一致');s.history=h;s.message='已读取真实任务、终态运行与验收记录。';}
      catch(e){s.history=null;s.message='验收记录读取失败：'+e.message;}
    }catch(e){s.message='读取失败：'+e.message;}
    finally{s.busy=false;if(t===tid&&state()===s&&live()){paint();}}
  }
  async function prepare(){
    remember();const t=tid,s=state(),token=epoch;s.busy=true;s.prepared=null;paint();
    try{const v=await request(url(t,'/prepare'),'POST',{run_id:s.run,criteria:s.task.plan_context?.step.acceptance||s.criteria});const p=v.prepared;
      if(p?.task_id!==t||p.run?.run_id!==s.run||!Array.isArray(p.evidence)||!Array.isArray(p.warnings)||!/^[a-f0-9]{64}$/.test(p.context_digest||''))throw new Error('证据准备回执身份不一致');
      s.prepared=p;s.keys=s.keys.filter(k=>p.evidence.some(e=>e.key===k));s.message='结构核对完成，请阅读产物并填写人工决定。';
    }catch(e){s.message='证据未确认：'+e.message;}finally{s.busy=false;if(t===tid&&state()===s&&live())paint();}
  }
  async function transmit(receipt=false){
    const t=tid,s=state(),body=s.submission,token=epoch;if(!body)return;s.busy=true;paint();
    try{const v=await request(receipt?url(t,'/requests/'+body.request_id):url(t),receipt?'GET':'POST',receipt?null:body),r=v.review;
      if(r?.task_id!==t||r.request_id!==body.request_id||r.run?.run_id!==body.run_id||r.author!=='human'||r.decision!==body.decision)throw new Error('验收保存回执身份不一致');
      s.submission=null;s.prepared=null;s.keys=[];s.complete=false;s.message='人工决定已保存；当前证据状态仍须核对。';
      if (typeof CustomEvent === 'function') window.dispatchEvent?.(new CustomEvent('task-review-saved',{detail:{taskId:t}}));
      if(token===epoch&&t===tid){await load();s.message='人工决定已保存。完成标记与科研证据核对分别记录。';}
    }catch(e){
      if([409,422].includes(e.status)){s.submission=null;s.prepared=null;s.message='本次未保存：'+e.message+'；草稿保留，请重新准备。';}
      else{s.message='提交结果尚未确认：'+e.message+'。请查询回执或重试原提交。';}
    }finally{s.busy=false;if(t===tid&&state()===s&&live())paint();}
  }
  async function action(event){
    const b=event.target.closest('[data-review-action]');if(!b)return;const a=b.dataset.reviewAction;
    if(a==='close'){remember();host.remove();host=null;epoch++;return;}
    const s=state();if(!s||s.busy)return;
    if(a==='receipt'||a==='retry')return transmit(a==='receipt');
    if(s.submission)return;
    if(a==='prepare')return prepare();
    if(a==='refresh'||a==='more'){remember();s.prepared=null;return load(a==='more');}
    if(a==='submit'){
      remember();const p=s.prepared;if(!p)return;
      if(!s.notes.trim()){s.message='请填写判断依据。';return paint();}
      if(s.decision==='accepted'&&(!s.keys.length||s.keys.some(k=>!p.evidence.some(e=>e.key===k&&e.state==='ready')))){s.message='通过须选择可读非空的实际证据。';return paint();}
      if(s.decision==='accepted'&&p.warnings.length&&!s.ack){s.message='请先核对并确认运行局限。';return paint();}
      if(s.complete&&s.decision!=='accepted'){s.message='只有人工通过才能同时完成任务。';return paint();}
      s.submission={request_id:crypto.randomUUID().replaceAll('-',''),review_revision:p.review_revision,task_version:p.task_version,
        run_id:p.run.run_id,criteria:p.criteria,context_digest:p.context_digest,evidence_keys:s.keys.slice(),decision:s.decision,notes:s.notes,
        acknowledge_limits:s.ack,complete_task:s.complete};return transmit();
    }
  }
  async function open(taskId,runId){
    if(!id(taskId))throw new Error('任务号无法判读');remember();if(host)host.remove();epoch++;tid=taskId;
    if(!stores.has(tid))stores.set(tid,{task:null,runs:[],next:null,run:'',criteria:'',notes:'',decision:'insufficient_evidence',ack:false,complete:false,keys:[],prepared:null,submission:null,history:null,busy:false,message:''});
    const s=state();if(!s.submission&&!s.busy){s.prepared=null;if(runId)s.run=runId;}
    host=document.createElement('div');host.id='task-review-dialog';host.className='tr-overlay';document.body.appendChild(host);
    host.addEventListener('click',action);host.addEventListener('input',remember);
    host.addEventListener('change',e=>{remember();if(e.target.dataset.reviewField==='run'){s.run=e.target.value;s.prepared=null;paint();}if(e.target.dataset.reviewField==='criteria'){s.prepared=null;paint();}});
    paint();if(!s.busy)await load();
  }
  // 各真实任务/项目/运行入口共享此对话框，不触发模型或工作流执行。
  document.addEventListener('click',event=>{const b=event.target.closest('[data-task-review]');if(b)return open(b.dataset.taskReview,b.dataset.reviewRun).catch(e=>{console.error(e);});});
  window.TaskReviews={open};
})();
