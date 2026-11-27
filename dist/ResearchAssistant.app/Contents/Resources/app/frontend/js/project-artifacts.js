/* 已登记产物单独呈现；当前文件可用性、执行与人工验收不互相替代。 */
(function(){
  'use strict';
  const RUN={ok:'执行完成',partial:'部分完成',failed:'执行失败',interrupted:'运行中断'};
  const STEP={pending:'步骤待执行',running:'步骤执行中',ok:'步骤执行完成',failed:'步骤执行失败',skipped:'步骤被跳过'};
  const FILE={available:'文件可用',empty:'空文件',missing:'文件缺失',unavailable:'不可读取'};
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const id=x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x);
  let host=null,project=null,serial=0;
  const cache=new Map();
  function validate(data, expected=null){
    if(data?.status!=='ok'||data.scope!=='registered_terminal_artifacts_current_files'||typeof data.notice!=='string'
      ||!Array.isArray(data.items)||data.items.length>20||!(data.next_cursor===null||(typeof data.next_cursor==='string'&&data.next_cursor.length<=1024)))throw new Error('产物目录无法判读');
    if(expected ? data.project?.id!==expected.id||data.project?.revision!==expected.revision : data.project!==null)throw new Error('产物目录与当前课题不一致');
    const keys=new Set();
    for(const a of data.items){
      const key=[a?.run_id,a?.step_id,a?.kind].join('|');
      if(!a||!/^[A-Za-z0-9_.-]{1,160}$/.test(a.run_id)||typeof a.workflow!=='string'||!RUN[a.run_status]
        ||typeof a.step_id!=='string'||!a.step_id||!['output_path','bundle_path'].includes(a.kind)
        ||!STEP[a.step_status]||typeof a.path!=='string'||!a.path||typeof a.filename!=='string'||!Number.isFinite(a.started_ts)
        ||!(a.task_id===null||(id(a.task_id)&&typeof a.task_title==='string'))||!FILE[a.file?.state]
        ||typeof a.file.reason!=='string'||!['none','recorded','unavailable'].includes(a.review?.state)
        ||typeof a.review?.reason!=='string'||keys.has(key))throw new Error('产物来源、文件或验收状态无法判读');
      if(a.review.state==='recorded'&&(!a.review.summary||typeof a.review.summary.label!=='string'||typeof a.review.summary.run_id!=='string'))throw new Error('人工验收记录无法判读');
      keys.add(key);
    }
    return data;
  }
  function cards(items,compact=false){
    return items.map(a=>{
      const reviewed=a.review.state==='recorded';
      const review=reviewed?(a.review.summary.run_id===a.run_id?a.review.summary.label:'其它运行有人工验收记录；此运行未据此确认'):
        a.review.state==='unavailable'?a.review.reason:'尚无人工科研验收记录';
      const at=new Date(a.started_ts*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
      const acceptance=a.accept==='failed'?' · 步骤未通过机器验收':a.accept==='passed'?' · 步骤机器验收通过':a.accept_declared===true?' · 已声明机器验收，结果未确认':' · 步骤未声明机器验收';
      return `<article class="${compact?'shell-artifact-row':'project-artifact-card'}"><div class="pro-title">${esc(a.filename)} · ${a.kind==='bundle_path'?'报告与材料包':'正文产物'}</div>
        <p class="pro-desc">${esc(a.task_title||'未关联任务')} · ${esc(a.workflow)} · ${esc(at)}</p>
        <p class="pro-desc">${esc(RUN[a.run_status]+' · '+STEP[a.step_status]+acceptance)} · ${esc(FILE[a.file.state])}${a.file.reason?'：'+esc(a.file.reason):''}</p>
        <p class="pro-desc">${esc(review)}${reviewed?'；当前文件未按该验收重验':''}</p>
        <div class="pro-actions"><button type="button" class="pro-ack-btn" data-artifact-run="${esc(a.run_id)}">查看原运行</button>
        ${a.file.state==='available'?`<a href="/api/workflows/output/download?path=${encodeURIComponent(a.path)}" download>下载核对</a>`:''}
        ${a.task_id&&a.review.state!=='unavailable'?`<button type="button" class="pro-ack-btn" data-task-review="${esc(a.task_id)}">核对科研验收</button>`:''}</div></article>`;
    }).join('');
  }
  async function action(event){
    const button=event.target.closest('[data-artifact-run]');if(!button)return false;
    try{await window.WorkflowClient.openRun(button.dataset.artifactRun);}catch(e){window.Chat?.toast?.('原运行未打开：'+e.message);}return true;
  }
  function current(){return project&&cache.get(project.id);}
  function paint(){
    if(!host||document.getElementById('rp-artifacts')!==host)return;
    const s=current();if(!s)return;
    host.innerHTML=`<h3>研究成果与产物</h3><p class="pro-desc">查看课题任务所有终态运行的已登记产物；后续失败保留旧报告。文件可用不代表科研验收通过。</p>
      <div class="pro-actions"><button type="button" data-artifacts-action="refresh"${s.busy?' disabled':''}>重新读取产物</button></div>
      <p class="pro-desc" role="status">${esc(s.message)}</p>${cards(s.items)}
      ${s.known&&!s.items.length?'<p class="pro-desc">该课题尚无已登记的终态产物。</p>':''}
      ${s.next?`<button type="button" class="pro-ack-btn" data-artifacts-action="more"${s.busy?' disabled':''}>加载较早产物</button>`:''}`;
  }
  async function read(more=false){
    const p=project,s=current();if(!s||s.busy)return;
    const token=++serial,cursor=more?s.next:null;s.token=token;s.busy=true;s.message='正在读取已登记产物…';
    if(!more){s.items=[];s.known=false;s.next=null;}paint();
    const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),8000);s.ctl=ctl;
    try{
      const url='/api/research-artifacts?project_id='+p.id+'&limit=12'+(cursor?'&cursor='+encodeURIComponent(cursor):'');
      const r=await fetch(url,{signal:ctl.signal}),data=await r.json();
      if(!r.ok)throw new Error(typeof data.detail==='string'?data.detail:'产物目录未读取');
      validate(data,p);
      if(token!==serial||project?.id!==p.id||project?.revision!==p.revision)return;
      const old=new Set(s.items.map(a=>[a.run_id,a.step_id,a.kind].join('|')));
      if(data.items.some(a=>old.has([a.run_id,a.step_id,a.kind].join('|'))))throw new Error('分页重复，目录可能变化；请重新读取');
      s.items.push(...data.items);s.next=data.next_cursor;s.known=true;s.message=data.notice;
    }catch(e){if(token===serial)s.message='产物读取未完成：'+e.message;}
    finally{clearTimeout(timer);if(s.token===token){s.busy=false;s.ctl=null;}if(token===serial)paint();}
  }
  function mount(container,p){
    if(!container)return;
    host=container;
    if(project?.id!==p.id||project?.revision!==p.revision){const old=current();if(old){old.ctl?.abort();old.busy=false;old.token=++serial;}else serial++;}
    project={id:p.id,revision:p.revision};
    let s=cache.get(p.id);
    if(!s||s.revision!==p.revision){s={revision:p.revision,items:[],next:null,known:false,busy:false,message:''};cache.set(p.id,s);}
    if(!container.dataset.artifactsBound){
      container.dataset.artifactsBound='1';container.addEventListener('click',event=>{
        if(event.target.closest('[data-artifact-run]'))return action(event);
        const target=event.target.closest('[data-artifacts-action]');if(target)return read(target.dataset.artifactsAction==='more');
      });
    }
    paint();if(!s.known&&!s.busy)read();
  }
  window.ProjectArtifacts={mount,validate,cards,action};
})();
