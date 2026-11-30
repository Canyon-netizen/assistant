/* 计划草稿与真实任务分开显示；确认只建项，工作流另行核对执行。 */
(function () {
  'use strict';
  const STATES={generating:'模型正在起草',draft:'待核对草稿',approved:'已确认创建任务',failed:'起草失败',cancelled:'已停止接收',interrupted:'生成已中断'};
  const WF={manual:'手工行动',paper_deep_read:'论文精读',repro_bench:'复现与基准',experiment_report:'实验报告',literature_map:'文献地图',method_contrast:'方法比较',citation_audit:'引用核查',paper_ingest:'论文入库',daily_paper_digest:'论文摘要',research_proposal:'科研方案与意见'};
  const LABELS={title:'行动名称',instructions:'执行说明',output:'预期产物',acceptance:'验收要求'};
  const LIMITS={title:300,instructions:1200,output:400,acceptance:600};
  const stores=new Map();let host=null,project=null,onChange=null,epoch=0,timer=null;
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const id=value=>typeof value==='string'&&/^[a-f0-9]{32}$/.test(value);
  const blank=()=>({rationale:'',steps:[{title:'',instructions:'',output:'',acceptance:'',workflow:'manual'}]});
  const live=()=>host&&document.getElementById('rp-plans')===host;
  const state=()=>stores.get(project.id);
  const url=(pid,rid='')=>'/api/research-projects/'+pid+'/plans'+(rid?'/'+rid:'');
  function validMaterial(value,pid){try{window.ProjectPapers.proof(value,pid);return true;}catch{return false;}}
  function validContent(c){return c&&typeof c.rationale==='string'&&Array.isArray(c.steps)&&c.steps.length>=1&&c.steps.length<=7&&c.steps.every(s=>s&&Object.keys(LABELS).every(k=>typeof s[k]==='string')&&WF[s.workflow]);}
  function valid(p,pid,rid){return p&&id(p.id)&&(!rid||p.id===rid)&&p.project_id===pid&&STATES[p.state]&&Number.isSafeInteger(p.revision)&&p.revision>0
    &&p.project?.id===pid&&typeof p.project.objective==='string'&&typeof p.project.title==='string'&&Number.isSafeInteger(p.project.revision)
    &&(!Object.hasOwn(p.project,'literature')||validMaterial(p.project.literature,pid))
    &&Number.isSafeInteger(p.project_revision)&&typeof p.stale==='boolean'&&['active','archived'].includes(p.project_status)
    &&(p.body===null||validContent(p.body))&&(!['draft','approved'].includes(p.state)||validContent(p.body))
    &&Array.isArray(p.task_ids)&&p.task_ids.every(id)&&Array.isArray(p.tasks)&&p.tasks.length===p.task_ids.length
    &&p.tasks.every((t,i)=>t.task_id===p.task_ids[i]&&['available','missing','unavailable'].includes(t.state)
      &&(t.state!=='available'||(t.task?.id===t.task_id&&t.task.plan_status==='available'&&t.task.plan_context?.plan_id===p.id)));}
  async function request(endpoint,method='GET',body){
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),8000);
    try{const r=await fetch(endpoint,{method,signal:controller.signal,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await r.json();if(!r.ok||data.status!=='ok'){const error=new Error(typeof data.detail==='string'?data.detail:'服务没有确认操作');error.status=r.status;throw error;}return data;
    }finally{clearTimeout(timeout);}
  }
  function remember(){
    if(!live())return;
    const s=state();
    for(const node of host.querySelectorAll('[data-plan-field]')){
      const key=node.dataset.plan, field=node.dataset.planField,number=node.dataset.step;
      const d=s.drafts.get(key);if(!d)continue;
      if(field==='due')d.due=node.value;
      else if(field==='rationale')d.content.rationale=node.value;
      else if(d.content.steps[Number(number)])d.content.steps[Number(number)][field]=node.value;
    }
  }
  function editor(key,d,disabled){
    const field=(name,value,n)=>`<label>${LABELS[name]}<textarea data-plan="${esc(key)}" data-plan-field="${name}" data-step="${n}" maxlength="${LIMITS[name]}" rows="${name==='title'?1:2}" style="width:100%"${disabled?' disabled':''}>${esc(value)}</textarea></label>`;
    return `<label>计划依据、假设与局限<textarea data-plan="${esc(key)}" data-plan-field="rationale" maxlength="1200" rows="2" style="width:100%"${disabled?' disabled':''}>${esc(d.content.rationale)}</textarea></label>
      ${d.content.steps.map((step,n)=>`<fieldset><legend>行动 ${n+1}</legend>${Object.keys(LABELS).map(k=>field(k,step[k],n)).join('')}
      <label>工作流建议<select data-plan="${esc(key)}" data-plan-field="workflow" data-step="${n}"${disabled?' disabled':''}>${Object.entries(WF).map(([k,v])=>`<option value="${k}"${k===step.workflow?' selected':''}>${v}</option>`).join('')}</select></label>
      ${!disabled&&d.content.steps.length>1?`<button type="button" data-plan-action="remove" data-plan="${esc(key)}" data-step="${n}">移除这一步</button>`:''}</fieldset>`).join('')}
      ${!disabled&&d.content.steps.length<7?`<button type="button" data-plan-action="add" data-plan="${esc(key)}">＋ 添加行动</button>`:''}`;
  }
  function taskCard(item,number){
    const t=item.task,run=item.latest_run;
    const good=run&&run.task_context?.id===item.task_id&&/^[A-Za-z0-9_.-]{1,160}$/.test(run.run_id||'')&&Array.isArray(run.steps);
    const summary=good?window.WorkflowClient?.runSummaryText?.(run.steps,run)?.summary||run.status:item.run_state==='unavailable'?'运行账本不可用':'尚未关联实际运行';
    const taskState=item.state==='missing'?'原任务已删除':item.state==='unavailable'?'任务来源不可用':({pending:'待办',in_progress:'进行中',completed:'用户标记完成'}[t?.task_status]||'任务状态无法判读');
    return `<article class="pro-item"><strong>行动 ${number+1} · ${esc(t?.title||'原任务')}</strong><p>${esc(taskState)} · ${esc(summary)}</p>${item.reason?`<p>${esc(item.reason)}</p>`:''}
      <div class="pro-actions">${item.state==='available'?`<button type="button" data-plan-action="prepare" data-tid="${esc(item.task_id)}">核对材料并配置工作流</button><button type="button" data-task-review="${esc(item.task_id)}">验收科研证据</button>`:''}
      ${good?`<button type="button" data-plan-action="run" data-run="${esc(run.run_id)}">打开实际运行与产物</button>`:''}</div></article>`;
  }
  function intelligenceBadges(origin){
    const sources=origin?.intelligence_sources;
    if(!Array.isArray(sources))return '';
    return sources.map(source=>{
      const label=source?.kind==='compare_matrix'?'对比矩阵':source?.kind==='idea_validation'?'红队验证':'';
      return label?` <small class="pro-desc" title="${esc(source.id)}">已参考：${label}${source.title?`「${esc(source.title)}」`:''}</small>`:'';
    }).join('');
  }
  function paint(){
    if(!live())return;const s=state(),archived=project.status==='archived',disabled=archived||s.busy;
    host.innerHTML=`<h3>课题行动计划</h3><p class="pro-desc">模型可起草，你也可离线手工编写。核对每步产物与验收要求后确认创建任务；计划不会自动执行或声明科研完成。目标及课题已有的对比矩阵和红队验证摘要会发给当前模型，云端模型也会收到。</p>
      <p>当前已保存目标 · 版本 ${project.revision}：${esc(project.objective)}</p>
      ${s.nextMaterial?`${window.ProjectPapers.materialHTML(s.nextMaterial,project.id,'下一份计划所选材料')}<p>下一份计划使用上述固定摘要/备注/所选原文快照；模型起草会发送给当前模型，云端模型也会收到。</p><button type="button" data-plan-action="clear-material"${disabled||s.create?' disabled':''}>下一份计划不带文献材料</button>`:''}
      <div class="pro-actions"><button type="button" data-plan-action="model"${disabled||s.create?' disabled':''}>模型起草计划</button><button type="button" data-plan-action="manual"${disabled||s.create?' disabled':''}>手工编写计划</button><button type="button" data-plan-action="refresh"${s.busy?' disabled':''}>重新读取计划</button></div>
      <p role="status">${esc(s.message)}</p>
      ${s.create?`<p>创建请求尚未确认；保留原内容与请求号。</p><button type="button" data-plan-action="retry-create"${s.busy?' disabled':''}>重试同一创建请求</button><button type="button" data-plan-action="receipt"${s.busy?' disabled':''}>查询创建回执</button>`:''}
      ${s.drafts.has('new')?`<article class="pro-item"><h4>手工计划草稿</h4>${editor('new',s.drafts.get('new'),!!disabled||!!s.create)}<button type="button" data-plan-action="create-manual"${disabled||s.create?' disabled':''}>保存手工计划</button></article>`:''}
      ${s.known&&!s.plans.length?'<p>尚未保存行动计划。</p>':''}
      ${s.plans.map(p=>{
        const editable=!['approved','generating'].includes(p.state);
        if(editable&&!s.drafts.has(p.id))s.drafts.set(p.id,{content:structuredClone(p.body||blank()),revision:p.revision,due:''});
        const d=s.drafts.get(p.id),approval=s.approvals.get(p.id);
        return `<article class="pro-item"><h4>${STATES[p.state]} · 计划版本 ${p.revision}</h4>
          <p>课题目标版本 ${p.project.revision}：${esc(p.project.objective)}</p>
          ${p.project.literature?window.ProjectPapers.materialHTML(p.project.literature,project.id):''}
          ${p.origin?.mode==='model'?`<p>起草模型：${esc(p.origin.provider)} / ${esc(p.origin.model)}${p.origin.edited?' · 经用户编辑':''}${intelligenceBadges(p.origin)}</p>`:'<p>手工编写</p>'}
          ${p.reason?`<p>${esc(p.reason)}</p>`:''}${p.stale&&p.state!=='approved'?'<p>课题已变化。请核对最新目标，重新保存这份计划后再确认建项。</p>':''}
          ${p.state==='generating'?`<button type="button" data-plan-action="stop" data-plan="${p.id}"${s.busy?' disabled':''}>停止接收模型计划</button><p>已发出的模型请求可能仍在收尾。</p>`:''}
          ${editable?`${editor(p.id,d,!!disabled||!!approval)}<div class="pro-actions"><button type="button" data-plan-action="save" data-plan="${p.id}"${disabled||approval?' disabled':''}>核对当前目标并保存计划</button><button type="button" data-plan-action="reload-draft" data-plan="${p.id}"${s.busy||approval?' disabled':''}>放弃本地修改，载入已保存计划</button></div>
          <label>本批任务截止时间<input type="datetime-local" data-plan="${p.id}" data-plan-field="due" value="${esc(d.due)}"${disabled||approval?' disabled':''}></label><p>创建后可分别调整截止时间。保存计划修改后再确认；工作流稍后配置执行。</p>
          <button type="button" data-plan-action="approve" data-plan="${p.id}"${disabled||p.state!=='draft'||p.stale?' disabled':''}>${approval?'重试同一确认请求':p.body?'确认创建 '+p.body.steps.length+' 个科研任务':'先保存计划，再确认创建任务'}</button>`:''}
          ${p.state==='approved'?`<p>任务已保存；下面状态来自任务和运行账本。用户完成标记不代表科研验收通过。</p><details><summary>批准时行动与验收要求</summary>${p.body.steps.map((step,n)=>`<p><strong>${n+1}. ${esc(step.title)}</strong></p><p>说明：${esc(step.instructions)}</p><p>产物：${esc(step.output)}</p><p>验收：${esc(step.acceptance)}</p>`).join('')}</details>${p.tasks.map(taskCard).join('')}`:''}</article>`;
      }).join('')}`;
  }
  function poll(){clearTimeout(timer);if(live()&&state().plans.some(p=>p.state==='generating'))timer=setTimeout(()=>load(true),1000);}
  async function load(quiet=false){
    if(!live())return;const pid=project.id,token=epoch,s=state();remember();
    try{const result=await request(url(pid));if(token!==epoch||!live())return;
      if(!Array.isArray(result.plans)||result.plans.some(p=>!valid(p,pid)))throw new Error('计划列表或课题回执无法判读');
      s.plans=result.plans;s.known=true;if(!quiet)s.message='已读取保存的行动计划与真实任务。';paint();
    }catch(error){if(token===epoch&&live()){s.message='计划读取失败：'+error.message+'；保留本地草稿，未把失败当作空计划。';paint();}}
    finally{if(token===epoch)poll();}
  }
  async function mutate(rid,operation,{create=false,approve=false,save=false}={}){
    const pid=project.id,s=state(),token=epoch;if(s.busy)return;s.busy=true;s.message='正在确认保存…';paint();
    try{const result=await operation();if(!valid(result.plan,pid,rid))throw new Error('服务没有确认本次计划的身份或任务来源');
      const p=result.plan;s.plans=s.plans.filter(x=>x.id!==rid);s.plans.unshift(p);s.known=true;
      if(create){s.create=null;s.drafts.delete('new');s.nextMaterial=null;}if(approve)s.approvals.delete(rid);if(save)s.drafts.delete(rid);
      s.message=approve?'已确认创建真实科研任务；请另行核对材料与工作流参数。':'已确认保存。';
      if(approve&&token===epoch)await onChange?.();
    }catch(error){
      if([409,422].includes(error.status)){if(create)s.create=null;if(approve)s.approvals.delete(rid);}
      s.message='操作未确认：'+error.message+'。原草稿与未确认请求保留，不能按完成处理。';
    }finally{s.busy=false;if(token===epoch&&live()){paint();poll();}}
  }
  async function action(event){
    const button=event.target.closest('[data-plan-action]');if(!button||!live())return;event.stopPropagation();remember();
    const s=state(),a=button.dataset.planAction,key=button.dataset.plan,p=s.plans.find(x=>x.id===key),d=s.drafts.get(key);
    if(s.busy)return;
    if(a==='refresh')return load();
    if(a==='clear-material'){if(!s.create){s.nextMaterial=null;return paint();}return;}
    if(a==='manual'){s.drafts.set('new',{content:blank(),due:''});return paint();}
    if(a==='add'&&d&&d.content.steps.length<7){d.content.steps.push(blank().steps[0]);return paint();}
    if(a==='remove'&&d&&d.content.steps.length>1){d.content.steps.splice(Number(button.dataset.step),1);return paint();}
    if(a==='reload-draft'&&p){s.drafts.delete(key);return paint();}
    if(a==='model'||a==='create-manual'){
      if(s.nextMaterial&&s.nextMaterial.packet.project_revision!==project.revision){s.message='课题版本已变化，请重新预览材料，或选择不带文献材料。';return paint();}
      const body={request_id:crypto.randomUUID().replaceAll('-',''),project_revision:project.revision,mode:a==='model'?'model':'manual'};
      if(a==='create-manual')body.content=structuredClone(s.drafts.get('new').content);
      if(s.nextMaterial)body.literature=window.ProjectPapers.proof(s.nextMaterial,project.id);
      s.create=body;return mutate(body.request_id,()=>request(url(project.id),'POST',body),{create:true});
    }
    if((a==='receipt'||a==='retry-create')&&s.create){const body=s.create;return mutate(body.request_id,()=>request(a==='receipt'?url(project.id,body.request_id):url(project.id),a==='receipt'?'GET':'POST',a==='receipt'?null:body),{create:true});}
    if(a==='stop'&&p)return mutate(key,()=>request(url(project.id,key)+'/stop','POST',{revision:p.revision}));
    if(a==='save'&&p&&d)return mutate(key,()=>request(url(project.id,key),'PATCH',{revision:d.revision,project_revision:project.revision,content:structuredClone(d.content)}),{save:true});
    if(a==='approve'&&p&&d){
      if(!s.approvals.has(key)){
        if(JSON.stringify(d.content)!==JSON.stringify(p.body)){s.message='请先保存本地计划修改，再确认创建任务。';return paint();}
        const due=new Date(d.due).getTime()/1000;if(!Number.isFinite(due)||due<=0){s.message='请选择本批任务的截止时间。';return paint();}
        s.approvals.set(key,{revision:p.revision,project_revision:p.project_revision,due_at:due});
      }
      const body=s.approvals.get(key);return mutate(key,()=>request(url(project.id,key)+'/approve','POST',body),{approve:true});
    }
    try{
      if(a==='prepare'){const item=s.plans.flatMap(x=>x.tasks).find(x=>x.task_id===button.dataset.tid);if(item?.state==='available')await window.WorkflowClient.prepareTask(item.task);}
      if(a==='run')await window.WorkflowClient.openRun(button.dataset.run);
    }catch(error){s.message='打开实际工作流失败：'+error.message;paint();}
  }
  function mount(container,p,changed){
    remember();clearTimeout(timer);
    if(host){host.removeEventListener('click',action);host.removeEventListener('input',remember);host.removeEventListener('change',remember);}
    epoch++;host=container;project=p;onChange=changed;
    if(!stores.has(p.id))stores.set(p.id,{plans:[],drafts:new Map(),approvals:new Map(),create:null,busy:false,message:'正在读取计划…',known:false,nextMaterial:null});
    host.addEventListener('click',action);host.addEventListener('input',remember);host.addEventListener('change',remember);
    paint();return load();
  }
  function useLiterature(pid,material) {
    if(!live()||project.id!==pid)throw Error('请先打开所选材料对应的课题计划。');
    if(project.status!=='active')throw Error('归档课题请先恢复，再选择文献材料。');
    const s=state(),checked=window.ProjectPapers.proof(material,pid);
    if(s.busy||s.create)throw Error('上一份计划请求尚未确认，请先查询回执或重试原请求。');
    if(checked.project_revision!==project.revision)throw Error('课题版本已变化，请重读项目并重新预览材料。');
    remember();s.nextMaterial=structuredClone(material);s.message='下一份计划将使用已确认材料；尚未发起模型请求。';paint();
  }
  function currentLiterature(pid) {
    // 只把用户已经确认、准备用于下一份计划的材料交给方案生成；
    // 返回副本，调用方改不动计划区状态。没有则为 null（不编造背景）。
    const s=stores.get(pid);
    return s && s.nextMaterial ? structuredClone(s.nextMaterial) : null;
  }
  window.ProjectPlans={mount,remember,useLiterature,currentLiterature};
})();
