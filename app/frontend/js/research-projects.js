/* 科研目标、任务与运行的实际入口；阶段由用户维护，执行状态读账本。 */
(function () {
  'use strict';
  const API = '/api/research-projects';
  const STAGES = {literature:'文献调研',idea:'形成想法',idea_review:'想法评审',experiment:'实验与复现',writing:'论文写作',paper_review:'论文审稿',rebuttal:'审稿回复 (Rebuttal)',framing:'课题构思'};
  const RUNS = {pending:'等待执行',running:'执行中',ok:'执行完成',partial:'部分完成',failed:'执行失败',interrupted:'运行中断'};
  const TASKS = {pending:'待办',in_progress:'进行中',completed:'用户标记完成'};
  const SECTIONS = {overview:'研究目标',plans:'行动计划',papers:'文献架',tasks:'科研任务',artifacts:'研究成果',minimax:'产物与推进',submission:'投稿与 Rebuttal'};
  let activeSection='overview';
  let host=null, projects=[], selected='', detail=null, choices=[], message='', pending=false, load=0, known=false, explicitNew=false;
  let readInProgress=false;
  let creating={title:'',objective:'',stage:'literature'}, submission=null;
  let creatingDirections='',submissionDirections='';
  let objectiveAiPending=false, objectiveSuggestion=null;
  const drafts=new Map();
  const forkDrafts=new Map();
  const playbookCache=new Map();
  const PLAYBOOKS=[
    {workflow:'scoop_and_abc_design',short_label:'防撞车 + A/B/C',icon:'🛡️',has_human_gate:true},
    {workflow:'preregister_experiment_gate',short_label:'实验预注册冻结',icon:'📋',has_human_gate:true},
    {workflow:'metric_freeze_and_human_eval',short_label:'指标冻结与盲评包',icon:'📏'},
    {workflow:'workspace_handoff_pack',short_label:'生成交接包',icon:'📦'},
  ];
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const el=id=>document.getElementById('rp-'+id);
  const live=()=>host && document.getElementById('research-project-workbench')===host;
  const validId=id=>typeof id==='string'&&/^[a-f0-9]{32}$/.test(id);
  function validProject(p) {
    return p && validId(p.id) && typeof p.title==='string' && typeof p.objective==='string'
      && (p.workspace_dir===undefined || typeof p.workspace_dir==='string')
      && Object.hasOwn(STAGES,p.stage) && ['active','archived'].includes(p.status) && Number.isSafeInteger(p.revision) && p.revision>0;
  }
  function syncWorkspace(p,clear=false) {
    if(typeof p.workspace_dir!=='string'||(!p.workspace_dir&&!clear))return;
    try {window.localStorage.setItem('ra_project_workdir_'+p.id,p.workspace_dir);}
    catch (_) { /* 项目仍可通过服务读取工作区路径。 */ }
  }
  async function request(url,method='GET',body,timeout=8000) {
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
    try {
      const response=await fetch(url,{method,signal:controller.signal,
        ...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await response.json();
      if (!response.ok || data.status!=='ok') {const error=new Error(typeof data.detail==='string'?data.detail:'服务没有确认本次操作');error.status=response.status;throw error;}
      return data;
    } finally {clearTimeout(timer);}
  }
  function recommendedPlaybook(stage) {
    if (['experiment','design','plan'].includes(stage)) return PLAYBOOKS[1];
    if (['evaluation','analysis'].includes(stage)) return PLAYBOOKS[2];
    if (['writing','submission','rebuttal','handoff'].includes(stage)) return PLAYBOOKS[3];
    return PLAYBOOKS[0];
  }
  function localPlaybookPresets(project) {
    const {title,stage,objective,id}=project;
    const recommended=recommendedPlaybook(stage).workflow;
    const context=`当前阶段：${STAGES[stage]||stage}\n研究目标：${objective}`;
    const params={
      scoop_and_abc_design:{idea_title:title,our_idea:objective,search_query:title},
      preregister_experiment_gate:{idea_title:title,method_summary:objective},
      metric_freeze_and_human_eval:{title,challenge_question:`直接用单一代理指标来评价是否足够？\n${context}`},
      workspace_handoff_pack:{project_title:title,notes:context},
    };
    return PLAYBOOKS.map(preset=>({...preset,title:preset.short_label,recommended:preset.workflow===recommended,
      usesLocalParams:true,params:{project_id:id,...params[preset.workflow]}}));
  }
  async function fetchPlaybookPresets(project) {
    const fallback=localPlaybookPresets(project);
    try {
      const data=await request(`${API}/${encodeURIComponent(project.id)}/playbook-presets`);
      if (data.project_id!==project.id || !Array.isArray(data.presets)) return {presets:fallback,degraded:true};
      const remote=new Map(data.presets.filter(p=>p?.params && typeof p.params==='object' && !Array.isArray(p.params))
        .map(p=>[p.workflow,p]));
      const recommended=[data.recommended_workflow,...data.presets.filter(p=>p?.recommended).map(p=>p.workflow)]
        .find(name=>fallback.some(p=>p.workflow===name) && remote.has(name)) || recommendedPlaybook(project.stage).workflow;
      const presets=fallback.map(preset=>{
        const saved=remote.get(preset.workflow);
        return {...preset,title:saved?.title||preset.title,description:saved?.description,
          has_human_gate:preset.has_human_gate||saved?.has_human_gate,recommended:preset.workflow===recommended,
          usesLocalParams:!saved,params:saved?.params||preset.params};
      });
      return {presets,degraded:presets.some(p=>p.usesLocalParams)};
    } catch {
      return {presets:fallback,degraded:true};
    }
  }
  function playbookEntry(project) {
    const cached=playbookCache.get(project.id);
    if (cached?.revision===project.revision) return cached;
    const entry={revision:project.revision,presets:localPlaybookPresets(project)};
    playbookCache.set(project.id,entry);
    entry.ready=fetchPlaybookPresets(project).then(result=>{
      Object.assign(entry,result);
      if (playbookCache.get(project.id)!==entry) return;
      if (result.degraded) playbookCache.delete(project.id);
      if (live() && selected===project.id && detail?.revision===entry.revision) paintPlaybooks(entry);
    });
    return entry;
  }
  function paintPlaybooks(entry) {
    const panel=el('playbooks');
    if (!panel || !detail || readInProgress) return;
    const revision=String(detail.revision);
    if (!entry) {
      if (activeSection!=='overview' || panel.dataset.playbookRevision===revision) return;
      entry=playbookEntry(detail);
    }
    panel.dataset.playbookRevision=revision;
    panel.innerHTML=`<strong>🧭 我的科研范式工作流</strong>
      <div class="shell-ai-actions">${entry.presets.map(preset=>`
        <button type="button" class="shell-button rp-playbook-btn${preset.recommended?' is-recommended':''}"
          data-rp-action="playbook" data-workflow="${esc(preset.workflow)}" title="${esc(preset.description||preset.title)}">
          ${preset.icon} ${esc(preset.short_label)}
          ${preset.has_human_gate?'<span class="rp-playbook-badge" role="img" aria-label="含人工拍板" title="含人工拍板">🛑</span>':''}
          ${preset.recommended?'<span class="rp-playbook-badge">推荐</span>':''}
        </button>`).join('')}
        ${window.AgentHub?.openStudio?'<button type="button" class="shell-button shell-button--quiet" data-rp-action="agent-hub">🤖 多 Agent 协同</button>':''}
      </div>
      ${entry.degraded?'<small class="rp-playbook-note">已使用课题的本地预填信息</small>':''}`;
  }
  async function launchPlaybook(workflow) {
    const project=detail;
    if (!project || readInProgress) return;
    const entry=playbookEntry(project);
    const token=load, view=document.body?.dataset.activeView;
    await entry.ready;
    if (!live() || token!==load || selected!==project.id || detail?.revision!==entry.revision ||
        activeSection!=='overview' || document.body?.dataset.activeView!==view) return;
    const preset=entry.presets.find(p=>p.workflow===workflow);
    if (!preset) return;
    const opened=await window.WorkflowClient.openWithParams(preset.workflow,preset.params,
      {projectId:project.id,projectTitle:project.title,presetTitle:preset.title});
    if (opened!==false) window.ResearchShell?.toast?.(`已打开「${preset.title}」`,'success');
  }
  function draft() {
    if (!selected) return creating;
    if (!detail) return null;
    if (!drafts.has(selected)) drafts.set(selected,{title:detail.title,objective:detail.objective,stage:detail.stage,
      revision:detail.revision,workspace_dir:detail.workspace_dir});
    return drafts.get(selected);
  }
  function remember() {
    const d=draft(); if (!d || !el('title')) return;
    Object.assign(d,{title:el('title').value,objective:el('objective').value,stage:el('stage').value});
    if(el('workspace-dir'))d.workspace_dir=el('workspace-dir').value;
    if(!selected&&el('directions-text'))creatingDirections=el('directions-text').value;
    const fork=forkDrafts.get(selected);
    if(fork?.open&&!fork.request&&el('fork-title')){
      Object.assign(fork,{title:el('fork-title').value,objective:el('fork-objective').value,
        copyPapers:el('fork-papers').checked,copyDirections:el('fork-directions').checked});
    }
  }
  function forkPanel(fork) {
    if(!fork?.open)return '';
    const locked=pending||fork.request?' disabled':'';
    return `<form id="rp-fork-form" class="pro-subscriptions" aria-label="分拆新课题">
      <button id="rp-fork-ai" class="rp-ai-btn" type="button"${locked}>✨ AI 智能建议分拆方案</button>
      <p id="rp-fork-ai-note" class="rp-fork-ai-note" role="status" hidden></p>
      <label for="rp-fork-title">新课题标题</label>
      <input id="rp-fork-title" required maxlength="120" value="${esc(fork.title)}" style="width:100%"${locked}>
      <label for="rp-fork-objective">新课题研究目标</label>
      <textarea id="rp-fork-objective" required maxlength="3000" rows="3" style="width:100%"${locked}>${esc(fork.objective)}</textarea>
      <label><input id="rp-fork-papers" type="checkbox"${fork.copyPapers?' checked':''}${locked}>复制当前课题在架文献及备注</label>
      <label><input id="rp-fork-directions" type="checkbox"${fork.copyDirections?' checked':''}${locked}>复制当前生效关注方向</label>
      <div class="pro-actions"><button id="rp-fork-submit" type="submit"${pending?' disabled':''}>${fork.request&&!pending?'重试同一分拆请求':'确认分拆'}</button>
        <button id="rp-fork-cancel" type="button"${pending?' disabled':''}>取消</button></div>
    </form>`;
  }
  function syncForkAI(fork) {
    const button=el('fork-ai'), note=el('fork-ai-note');
    if(!button||!note||!fork?.open)return;
    button.disabled=pending||!!fork.request||!!fork.suggesting;
    button.textContent=fork.suggesting?'AI 正在分析课题与文献…':'✨ AI 智能建议分拆方案';
    el('fork-submit').disabled=pending||!!fork.suggesting;
    note.textContent=fork.suggestNote||'';
    note.hidden=!note.textContent;
  }
  async function suggestFork() {
    const sourceId=selected, sourceRevision=detail?.revision, fork=forkDrafts.get(sourceId);
    if(pending||detail?.status!=='active'||!fork?.open||fork.suggesting||fork.request)return;
    remember();
    const {title,objective}=fork;
    const isCurrent=()=>live()&&sourceId===selected&&fork===forkDrafts.get(sourceId)&&detail?.status==='active';
    const isCurrentRevision=()=>isCurrent()&&detail?.revision===sourceRevision;
    fork.suggesting=true;fork.suggestNote='';
    syncForkAI(fork);
    try {
      const {suggestion,mode}=await request(API+'/'+sourceId+'/fork-suggest','POST',{},35000);
      if(!isCurrentRevision())return;
      if(!['llm','heuristic'].includes(mode)||
         !['title','objective','rationale'].every(key=>typeof suggestion?.[key]==='string'&&suggestion[key].trim())){
        throw new Error('服务返回的分拆建议无法判读');
      }
      remember();
      const edited=fork.title!==title||fork.objective!==objective;
      if(fork.title===title)fork.title=suggestion.title;
      if(fork.objective===objective)fork.objective=suggestion.objective;
      fork.suggestNote=(mode==='llm'?'由 AI 生成 · ':'规则草案 · ')+suggestion.rationale
        +(edited?' 已保留你在等待期间修改的内容。':'');
      if(el('fork-title')){
        el('fork-title').value=fork.title;
        el('fork-objective').value=fork.objective;
      }
    } catch(error) {
      if(!isCurrentRevision())return;
      const reason=error.name==='AbortError'?'等待超过 35 秒':error.message;
      fork.suggestNote='分拆建议读取失败：'+reason;
    } finally {
      fork.suggesting=false;
      if(isCurrent())syncForkAI(fork);
    }
  }
  async function submitFork() {
    const source=selected,fork=forkDrafts.get(source);
    if(pending||detail?.status!=='active'||!fork?.open||fork.suggesting)return;
    remember();
    if(!fork.title.trim()||!fork.objective.trim()){
      objectiveMessage('请填写新课题标题和研究目标。');
      return;
    }
    pending=true;message='正在分拆课题…';paint();
    try {
      if(!fork.request){
        fork.request={request_id:crypto.randomUUID().replaceAll('-',''),title:fork.title.trim(),
          objective:fork.objective.trim(),copy_all_papers:fork.copyPapers,copy_active_directions:fork.copyDirections};
      }
      const result=await request(API+'/'+source+'/fork','POST',fork.request);
      const p=result.project;
      if(!validProject(p)||p.id!==fork.request.request_id||result.source_project_id!==source
        ||[result.copied_papers,result.copied_directions].some(n=>!Number.isSafeInteger(n)||n<0)){
        throw new Error('服务没有确认这次分拆的课题及复制数量');
      }
      forkDrafts.delete(source);
      syncWorkspace(p);
      selected=p.id;activeSection='overview';detail={...p,tasks:[]};
      await read();
      detail??={...p,tasks:[]};
      if(!projects.some(item=>item.id===p.id))projects=[p,...projects];
      window.ProjectContext?.refresh?.();
      const reloadError=message.includes('读取失败')?'。'+message:'';
      message=`已分拆新课题，复制 ${result.copied_papers} 篇文献与 ${result.copied_directions} 条方向`+reloadError;
    } catch(error) {
      if([409,422].includes(error.status))fork.request=null;
      message='本次分拆未确认：'+error.message;
    } finally {
      pending=false;paint();
    }
  }
  const objectiveKey=()=>selected||'__new__';
  const objectiveLocked=()=>pending||detail?.status==='archived'||(!selected&&!!submission);
  function syncObjectiveAI() {
    if(!live()||!el('objective-ai'))return;
    const button=el('objective-ai'), preview=el('objective-preview');
    const locked=objectiveLocked(), suggestion=objectiveSuggestion;
    button.disabled=locked||objectiveAiPending;
    button.textContent=objectiveAiPending?'正在生成草稿…':'✨ AI 辅助完善研究目标';
    preview.hidden=suggestion?.key!==objectiveKey();
    preview.innerHTML=preview.hidden?'':`
      <div class="rp-ai-preview-head"><strong>AI 完善草稿（未保存，采纳前不会覆盖当前内容）</strong>
        <span>${esc([suggestion.provider,suggestion.model].filter(Boolean).join(' · '))}</span></div>
      ${suggestion.highlights.length?`<ul class="rp-ai-highlights">${suggestion.highlights.map(item=>`<li>${esc(item)}</li>`).join('')}</ul>`:''}
      <div class="rp-ai-objective">${esc(suggestion.objective)}</div>
      <div class="pro-actions"><button type="button" id="rp-objective-apply"${locked?' disabled':''}>采纳写入研究目标</button>
        <button type="button" id="rp-objective-discard">放弃草稿</button></div>`;
  }
  function objectiveMessage(text) {
    message=text;
    if(live()&&el('message'))el('message').textContent=message;
  }
  async function generateObjective() {
    if(objectiveLocked()||objectiveAiPending)return;
    remember();
    const d=draft();
    if(!d)return;
    const title=d.title.trim(), draft_text=d.objective.trim()||title;
    if(!draft_text){
      objectiveMessage('请先输入项目名称或几句初步想法，再使用 AI 辅助完善。');
      return;
    }
    const key=objectiveKey(), isNew=!selected;
    objectiveAiPending=true;
    objectiveMessage('正在生成研究目标草稿…');
    syncObjectiveAI();
    try {
      const {objective,highlights,provider,model}=await request(API+'/objective-draft','POST',
        {draft_text,title,stage:d.stage,project_id:selected||null},150000);
      if(typeof objective!=='string'||!objective.trim()||!Array.isArray(highlights)
        ||highlights.some(item=>typeof item!=='string')||typeof provider!=='string'||typeof model!=='string'){
        throw new Error('服务返回的草稿无法判读');
      }
      if(isNew&&d!==creating)return;
      objectiveSuggestion={key,objective,highlights,provider,model};
      if(key===objectiveKey()&&!pending)objectiveMessage('研究目标草稿已生成，可预览后采纳。');
    } catch(error) {
      if(key===objectiveKey()&&!pending&&(!isNew||d===creating)){
        const reason=error.name==='AbortError'?'等待模型生成超时，请稍后重试。':error.message;
        objectiveMessage('研究目标草稿生成失败：'+reason);
      }
    } finally {
      objectiveAiPending=false;
      syncObjectiveAI();
    }
  }
  function resolveObjective(apply) {
    if(objectiveSuggestion?.key!==objectiveKey()||(apply&&objectiveLocked()))return;
    remember();
    if(apply){
      const d=draft(), input=el('objective');
      if(!d||!input)return;
      d.objective=input.value=objectiveSuggestion.objective;
      objectiveMessage('已写入研究目标输入框，可继续微调后点击保存。');
      input.focus?.();
    }
    objectiveSuggestion=null;
    syncObjectiveAI();
  }
  function taskCard(item) {
    const title=item.task?.title||item.title_at_link;
    const task=item.task;
    let state=item.state==='available'?TASKS[task?.task_status]:item.state==='missing'?'原任务已不存在':'任务读取不可用';
    if (!state) state='任务状态无法判读';
    let runText=item.run_state==='not_checked'?'尚未读取运行':item.run_state==='unavailable'?(item.run_reason||'运行账本不可用'):'没有关联的运行';
    const run=item.latest_run;
    const validRun=item.run_state==='ok'&&run&&RUNS[run.status]&&run.task_context?.id===item.task_id&&Array.isArray(run.steps)&&/^[A-Za-z0-9_.-]{1,160}$/.test(run.run_id||'');
    if (run) runText=validRun?`${run.name} · ${window.WorkflowClient?.runSummaryText ? window.WorkflowClient.runSummaryText(run.steps,run).summary : RUNS[run.status]} · ${run.steps.filter(s=>s.output_path).length} 个产物引用`:'运行回执与任务不一致，不能打开';
    return `<article class="pro-item"><div class="pro-title">${esc(title)}</div><p class="pro-desc">${esc(state)}${task?.status==='overdue'?' · 已逾期':''}</p>
      ${item.reason?`<p class="pro-desc">${esc(item.reason)}</p>`:''}<p class="pro-desc">${esc(runText)}</p>
      <div class="pro-actions">${item.state==='available'?`<button type="button" class="pro-ack-btn" data-rp-action="prepare" data-tid="${esc(item.task_id)}">配置工作流</button><button type="button" class="pro-ack-btn" data-rp-action="runs" data-tid="${esc(item.task_id)}">查看全部运行</button>`:''}
      ${validRun?`<button type="button" class="pro-ack-btn" data-rp-action="run" data-tid="${esc(item.task_id)}">打开最新运行与产物</button>`:''}
      ${item.state==='available'?`<button type="button" class="pro-ack-btn" data-task-review="${esc(item.task_id)}">验收科研证据</button>`:''}
      ${item.state==='available'?`<button type="button" class="pro-ack-btn" data-rp-action="conversation-map" data-tid="${esc(item.task_id)}">对话脑图</button>`:''}
      <button type="button" class="pro-ack-btn" data-rp-action="unlink" data-tid="${esc(item.task_id)}"${pending||detail.status==='archived'?' disabled':''}>移出项目</button></div></article>`;
  }
  function paint() {
    if (!live()) return;
    window.ProjectPlans?.remember();
    window.ProjectPapers?.remember();
    window.ProjectDirections?.unmount();
    const d=draft(),disabled=pending||(!selected&&!!submission),archived=detail?.status==='archived';
    const fork=forkDrafts.get(selected);
    const activeProjects=projects.filter(p=>p.status==='active');
    const archivedProjects=projects.filter(p=>p.status==='archived');
    const pill=p=>`<button type="button" data-rp-action="select" data-pid="${esc(p.id)}" aria-pressed="${p.id===selected}"${pending?' disabled':''}>${p.pinned?'📌 ':''}${esc(p.title)}${p.status==='archived'?'（已归档）':''}${p.id===selected?' · 当前':''}</button>`;
    const focusedTasksHtml = detail ? (detail.tasks?.length
      ? detail.tasks.map(t => {
          const title = t.task?.title || t.title_at_link || '未命名任务';
          const status = t.state === 'available' ? (TASKS[t.task?.task_status] || '待办') : '待确认';
          return `<div class="rp-focused-task"><span>${esc(title)}</span><span class="rp-focused-task-status">${esc(status)}</span></div>`;
        }).join('')
      : '<p class="pro-desc">暂无关联任务 — 可直接让 AI 拆解下一步研究任务。</p>') : '';
    const focusedOverviewHtml = detail ? `
      <div id="rp-focused-overview" class="rp-focused-overview">
        <div class="rp-focused-head">
          <div>
            <h3>研究目标与任务</h3>
            ${detail.workspace_dir ? `<p class="pro-desc">工作目录：<code>${esc(detail.workspace_dir)}</code></p>` : ''}
          </div>
          <div class="pro-actions">
            <button type="button" class="shell-button" data-rp-focused-ai="goals"${disabled ? ' disabled' : ''}>让 AI 梳理目标与任务</button>
            <button type="button" class="v2-quick-btn" data-rp-focused-toggle="advanced">手动编辑</button>
          </div>
        </div>
        <div class="rp-focused-card">
          <div class="rp-focused-label">当前目标</div>
          <p class="rp-focused-objective">${detail.objective ? esc(detail.objective) : '尚未设置研究目标，可直接让 AI 帮你梳理。'}</p>
        </div>
        <div class="rp-focused-card">
          <div class="rp-focused-label">本课题任务（${detail.tasks?.length || 0}）</div>
          <div class="rp-focused-tasks">${focusedTasksHtml}</div>
        </div>
      </div>
    ` : '';
    host.innerHTML=`<div class="rp-workbench-chrome">
      <div class="pro-desc">保存研究目标，安排计划，关联文献与任务。</div>
      <div class="pro-actions"><button type="button" id="rp-new"${pending?' disabled':''}>＋ 新建项目</button><button type="button" id="rp-refresh"${pending?' disabled':''}>重新读取</button></div>
      <div role="status" id="rp-message" class="pro-desc">${esc(message)}</div>
      <div class="pro-actions">${activeProjects.map(pill).join('')||(known&&!archivedProjects.length?'<p>尚未创建科研项目。</p>':known?'':'<p>项目列表尚未确认。</p>')}</div>
      ${archivedProjects.length?`<details class="rp-archived-fold"${archived?' open':''}><summary>已归档项目 (${archivedProjects.length})</summary><div class="pro-actions">${archivedProjects.map(pill).join('')}</div></details>`:''}
      </div>
      ${detail?`<div class="rp-section-tabs" role="tablist" aria-label="课题内容">${Object.entries(SECTIONS).map(([key,label])=>`<button type="button" role="tab" id="rp-tab-${key}" aria-controls="rp-section-${key}" data-rp-section-link="${key}">${label}</button>`).join('')}</div>`:''}
      <section id="rp-section-overview" data-rp-section="overview" role="tabpanel" aria-labelledby="rp-tab-overview">
      ${focusedOverviewHtml}
      ${detail?.status==='active'?`<div class="rp-ai-copilot-bar" role="group" aria-label="AI 课题参谋">
        <strong>✨ AI 课题参谋</strong>
        <div class="shell-ai-actions">
          <button type="button" class="shell-button" id="rp-copilot-chat"${disabled?' disabled':''}>💬 带本课题上下文问 AI</button>
          <button type="button" class="shell-button" id="rp-copilot-ideation"${disabled?' disabled':''}>🛡️ 去构思台做红队审计</button>
          <button type="button" class="shell-button" id="rp-copilot-plans"${disabled?' disabled':''}>📋 结合矩阵起草行动计划</button>
          <button type="button" class="shell-button" id="rp-copilot-minimax"${disabled?' disabled':''}>⚡ 查看 MiniMax 推进</button>
        </div>
      </div>`:''}
      ${detail?'<div id="rp-playbooks" class="rp-playbook-bar" role="group" aria-label="我的科研范式工作流"></div>':''}
      ${d?`<form id="rp-form" class="pro-subscriptions"><label for="rp-title">项目名称</label><input id="rp-title" maxlength="120" value="${esc(d.title)}"${disabled?' disabled':''} style="width:100%">
        <label for="rp-workspace-dir">工作区文件夹</label>
        <div class="pc-modal-path"><input id="rp-workspace-dir" maxlength="1024" spellcheck="false" value="${esc(d.workspace_dir)}"${disabled?' disabled':''}><button type="button" id="rp-pick-workspace"${disabled?' disabled':''}>选择文件夹…</button></div>
        <div class="rp-label-row"><label for="rp-objective">研究目标</label><button type="button" id="rp-objective-ai" class="rp-ai-btn">✨ AI 辅助完善研究目标</button></div>
        <textarea id="rp-objective" maxlength="3000" rows="4" placeholder="可选：简述项目目标与背景（建好后可随时补充）"${disabled?' disabled':''} style="width:100%">${esc(d.objective)}</textarea>
        <div id="rp-objective-preview" class="rp-ai-preview" hidden></div>
        ${!selected?`<details${creatingDirections?' open':''}><summary>让助手起草关注方向（可选）</summary><label for="rp-directions-text">写一段话：你在做什么、关心什么、不想看什么</label><textarea id="rp-directions-text" maxlength="3000" rows="3"${disabled?' disabled':''} style="width:100%">${esc(creatingDirections)}</textarea><p class="pro-desc">助手只起草，你确认之后才生效。</p></details>`:''}
        <label for="rp-stage">当前研究阶段（手动维护）</label><select id="rp-stage"${disabled?' disabled':''}>${Object.entries(STAGES).map(([key,label])=>`<option value="${key}"${key===d.stage?' selected':''}>${label}</option>`).join('')}</select>
        <div class="pro-actions"><button type="submit" id="rp-save"${pending?' disabled':''}>${selected?'保存修改':submission?'重试同一创建请求':'创建项目'}</button>
        ${submission&&!selected?'<button type="button" id="rp-confirm">查询创建回执</button>':''}
        ${selected?`<button type="button" id="rp-cancel"${pending?' disabled':''}>取消修改</button>${!archived?`<button type="button" id="rp-pin"${pending?' disabled':''}>${detail?.pinned?'取消置顶':'📌 置顶项目'}</button>`:''}<button type="button" id="rp-archive"${pending?' disabled':''}>${archived?'恢复项目':'归档项目'}</button>${archived?`<button type="button" id="rp-delete" class="rp-danger-btn"${pending?' disabled':''}>永久删除</button>`:''}`:''}
        ${detail?.status==='active'?`<button type="button" class="pro-ack-btn" id="rp-fork-btn" aria-controls="rp-fork-form" aria-expanded="${!!fork?.open}"${pending?' disabled':''}>分拆新课题</button>`:''}
        </div></form>`:selected?'<p>项目详情不可用，请重新读取；不会用空目标覆盖。</p>':''}
      ${detail?.status==='active'?forkPanel(fork):''}
      ${detail?`<div class="rp-legacy-footer"><div class="pro-actions"><button type="button" id="rp-chat"${pending||archived?' disabled':''}>开始课题会话</button><button type="button" id="rp-design"${pending||archived?' disabled':''}>用课题背景生成方案</button></div>
        <p class="pro-desc">使用已保存的目标创建独立会话，每轮读取最新目标。目标会随请求发送给当前配置的模型；云端模型也会收到。任务仍需单独确认执行。</p></div>
`:''}
      ${detail?'<section id="rp-directions"></section>':''}
      </section>
      ${detail?`        <section id="rp-section-plans" data-rp-section="plans" role="tabpanel" aria-labelledby="rp-tab-plans"><section id="rp-plans"></section></section>
        <section id="rp-section-papers" data-rp-section="papers" role="tabpanel" aria-labelledby="rp-tab-papers"><div class="rp-focused-papers-bar"><h3>本课题文献架</h3><div class="pro-actions"><button type="button" class="shell-button" data-rp-focused-ai="papers">让 AI 整理与检索文献</button><button type="button" class="v2-quick-btn" data-rp-focused-toggle="advanced">高级文献操作</button></div></div><section id="rp-papers"></section></section>
        <section id="rp-section-tasks" data-rp-section="tasks" role="tabpanel" aria-labelledby="rp-tab-tasks">
        <h3>关联的科研任务 · ${detail.tasks.length} 项</h3><p class="pro-desc">可关联已有任务，也可确认行动计划创建任务；执行前仍需核对参数，产物沿运行详情读取。归档保留所有关联。</p>
        <select id="rp-task"${pending||archived?' disabled':''}><option value="">选择已有科研任务</option>${choices.filter(t=>!detail.tasks.some(x=>x.task_id===t.id)).map(t=>`<option value="${esc(t.id)}">${esc(t.title)}</option>`).join('')}</select>
        <button type="button" id="rp-link"${pending||archived||!choices.length?' disabled':''}>关联任务</button>
        <div id="rp-tasks">${detail.tasks.map(taskCard).join('')||'<p>尚未关联任务。可在「任务与订阅」中创建，再回到这里关联。</p>'}</div></section><section id="rp-section-artifacts" data-rp-section="artifacts" role="tabpanel" aria-labelledby="rp-tab-artifacts"><section id="rp-artifacts"></section></section>
        <section id="rp-section-minimax" data-rp-section="minimax" role="tabpanel" aria-labelledby="rp-tab-minimax"><section id="rp-minimax"></section></section>
        <section id="rp-section-submission" data-rp-section="submission" role="tabpanel" aria-labelledby="rp-tab-submission"><section id="rp-submission"></section></section>`:''}`;
    if (detail && window.ProjectPlans) window.ProjectPlans.mount(el('plans'),detail,read);
    if (detail && window.ProjectDirections) window.ProjectDirections.mount(el('directions'),detail);
    if (detail && window.ProjectPapers) window.ProjectPapers.mount(el('papers'),detail,async change=>{
      if (selected!==change.project_id) return;
      if (drafts.get(selected)?.revision===change.previous_revision) drafts.get(selected).revision=change.revision;
      return read();
    });
    if (detail && window.ProjectArtifacts) window.ProjectArtifacts.mount(el('artifacts'),detail);
    if (detail && window.ProjectMinimax) window.ProjectMinimax.mount(el('minimax'),detail);
    if (detail && window.ProjectSubmissionRebuttal) window.ProjectSubmissionRebuttal.mount(el('submission'), detail, read);
    syncSections();
    syncObjectiveAI();
    syncForkAI(fork);
  }
  function syncSections() {
    if (!live()) return;
    host.querySelectorAll('[data-rp-section]').forEach(node=>node.classList[node.dataset.rpSection===activeSection?'remove':'add']('hidden'));
    host.querySelectorAll('[data-rp-section-link]').forEach(node=>{
      const active=node.dataset.rpSectionLink===activeSection;
      node.setAttribute('aria-selected',String(active));node.setAttribute('tabindex',active?'0':'-1');
    });
    paintPlaybooks();
    window.ProjectWorkspaceV2?.renderProjectBar?.();
  }
  async function read() {
    const token=++load;
    playbookCache.delete(selected);
    readInProgress=true;message='正在读取项目与真实任务…';paint();
    try {
      const result=await request(API+'?include_archived=true');
      if (token!==load) return;
      if (!Array.isArray(result.projects)||result.projects.some(p=>!validProject(p))) throw new Error('项目列表无法判读');
      projects=result.projects;known=true;
      projects.forEach(p=>syncWorkspace(p));
      if (!selected && !explicitNew && !creating.title && !creating.objective && !submission) {
        const ctxId = window.ProjectContext?.getActiveId?.();
        if (ctxId && projects.some(p => p.id === ctxId && p.status === 'active')) {
          selected = ctxId;
        }
      }
      if (selected) {
        const result=await request(API+'/'+selected);
        if (token!==load) return;
        if (!validProject(result.project)||result.project.id!==selected||!Array.isArray(result.project.tasks)||result.project.tasks.some(t=>!t||!validId(t.task_id)||typeof t.title_at_link!=='string'||!['available','missing','unavailable'].includes(t.state)||(t.state==='available'&&(!t.task||t.task.id!==t.task_id||!TASKS[t.task.task_status])))) throw new Error('项目详情与请求不一致');
        detail=result.project;
        syncWorkspace(detail);
      } else detail=null;
      try {
        const result=await request('/api/proactive/task-reminders?include_completed=true');
        if (token!==load) return;
        if (!Array.isArray(result.tasks)||result.tasks.some(t=>!validId(t.id)||typeof t.title!=='string')) throw new Error('任务列表无法判读');
        choices=result.tasks;message='已读取本机保存的项目和任务。';
      } catch(error) {if(token!==load)return;choices=[];message='项目已读取，但可关联任务读取失败：'+error.message;}
    } catch(error) {if(token===load){detail=null;choices=[];message='读取失败：'+error.message;}}
    finally {if(token===load){readInProgress=false;paint();}}
  }
  async function mutate(operation,onSuccess,deleting=false) {
    if (pending) return;
    remember();const expected=selected||submission?.request_id;pending=true;message='正在保存，请稍候…';paint();
    try {
      const result=await operation();
      if (!deleting && (!validProject(result.project)||result.project.id!==expected)) throw new Error('服务没有确认本次项目的保存');
      if (!deleting) syncWorkspace(result.project,Boolean(detail?.workspace_dir));
      await onSuccess(result.project);window.ProjectContext?.refresh?.();if(!deleting&&!message.includes('读取失败'))message='保存已确认。';
    } catch(error) {if(!selected&&[409,422].includes(error.status))submission=null;message='本次保存未确认：'+error.message+'。草稿保留；版本冲突时可重新读取并取消修改载入最新内容。';}
    finally {pending=false;paint();}
  }
  async function save() {
    remember();const d=draft();if(!d||pending)return;
    const {workspace_dir,...payload}=d;
    const dir=(workspace_dir??'').trim();
    if(dir||detail?.workspace_dir)payload.workspace_dir=dir;
    if(selected) return mutate(()=>request(API+'/'+selected,'PATCH',payload),p=>{detail={...p,tasks:detail.tasks};drafts.delete(selected);return read();});
    if(!submission){submission={...payload,request_id:crypto.randomUUID().replaceAll('-','')};submissionDirections=creatingDirections;}
    return mutate(()=>request(API,'POST',submission),created);
  }
  async function created(p) {
    const text=submissionDirections;
    syncWorkspace(p);
    if(objectiveSuggestion?.key==='__new__')objectiveSuggestion=null;
    selected=p.id;submission=null;submissionDirections='';creatingDirections='';creating={title:'',objective:'',stage:'literature'};detail={...p,tasks:[]};
    window.ProjectContext?.refresh?.();
    if(text.trim())await window.ProjectDirections?.startDraft(p,text);
    return read();
  }
  async function action(event) {
    const tab=event.target.closest('[data-rp-section-link]');
    if (tab && SECTIONS[tab.dataset.rpSectionLink]) {remember();activeSection=tab.dataset.rpSectionLink;syncSections();return;}
    const target=event.target.closest('[data-rp-action]');const id=event.target.id;
    if(target?.dataset.rpAction==='agent-hub' && detail && !readInProgress) {
      return window.AgentHub?.openStudio?.({projectId:detail.id,projectTitle:detail.title});
    }
    if(target?.dataset.rpAction==='playbook') {
      try {return await launchPlaybook(target.dataset.workflow);}
      catch(error){window.ResearchShell?.toast?.('工作流未打开：'+error.message,'error');return;}
    }
    if(pending)return;
    if(id==='rp-save')return;
    if(id==='rp-pick-workspace'){
      const button=event.target,input=el('workspace-dir'),previous=input.value;
      button.disabled=true;
      try {
        const result=await request(API+'/pick-folder','POST',undefined,305000);
        const dir=result.path??result.workspace_dir;
        if(live()&&el('workspace-dir')===input&&input.value===previous&&typeof dir==='string'&&dir){
          input.value=dir;remember();
        }
      } catch(error) {
        if(live()&&el('workspace-dir')===input)objectiveMessage('选择文件夹失败：'+error.message);
      } finally {button.disabled=false;}
      return;
    }
    if(id==='rp-objective-ai')return generateObjective();
    if(id==='rp-objective-apply'||id==='rp-objective-discard')return resolveObjective(id==='rp-objective-apply');
    if(id==='rp-fork-ai')return suggestFork();
    if(id==='rp-fork-btn'&&detail?.status==='active'){
      remember();
      const suffix=' · 分拆课题';
      const fork=forkDrafts.get(selected)||{title:Array.from(detail.title).slice(0,120-suffix.length).join('')+suffix,
        objective:'',copyPapers:true,copyDirections:true};
      fork.open=true;forkDrafts.set(selected,fork);
      paint();el('fork-title')?.focus?.();return;
    }
    if(id==='rp-fork-cancel'){
      remember();
      const fork=forkDrafts.get(selected);
      if(fork?.request)fork.open=false;
      else forkDrafts.delete(selected);
      paint();el('fork-btn')?.focus?.();return;
    }
    if(id==='rp-refresh'){remember();return read();}
    if(id==='rp-new'){remember();explicitNew=true;activeSection='overview';selected='';detail=null;message='';return paint();}
    if(id==='rp-pin'&&detail&&detail.status==='active'){
      return mutate(()=>request(API+'/'+selected,'PATCH',{revision:detail.revision,pinned:!detail.pinned}),p=>{detail={...p,tasks:detail.tasks};if(drafts.has(selected))drafts.get(selected).revision=p.revision;return read();});
    }
    if(id==='rp-cancel'){drafts.delete(selected);message='已载入最近读取的项目内容。';return paint();}
    if(id==='rp-confirm'&&submission) return mutate(()=>request(API+'/'+submission.request_id),created);
    if(id==='rp-delete'&&detail&&detail.status==='archived') {
      const pid=selected,title=detail.title,revision=detail.revision;
      if(!window.confirm?.('确定永久删除已归档项目「'+title+'」吗？关联对话正文仍会保留。'))return;
      return mutate(()=>request(API+'/'+pid+'?revision='+revision,'DELETE'),async()=>{
        selected='';detail=null;drafts.delete(pid);await read();message='已永久删除归档项目「'+title+'」。';
        await window.ProjectContext?.refresh?.();await window.WorkspaceOverview?.refreshConversations?.();
      },true);
    }
    if(id==='rp-archive'&&detail) return mutate(()=>request(API+'/'+selected,'PATCH',{revision:detail.revision,status:detail.status==='archived'?'active':'archived'}),p=>{detail={...p,tasks:detail.tasks};if(drafts.has(selected))drafts.get(selected).revision=p.revision;return read();});
    if(id==='rp-copilot-ideation')return window.ResearchShell?.open?.('ideation');
    if(id==='rp-copilot-plans'){
      remember();activeSection='plans';syncSections();el('tab-plans')?.focus?.();return;
    }
    if(id==='rp-copilot-minimax'){
      remember();activeSection='minimax';syncSections();el('tab-minimax')?.focus?.();return;
    }
    if((id==='rp-chat'||id==='rp-copilot-chat')&&detail){
      remember();pending=true;message='正在确认课题会话…';paint();
      try{
        if(id==='rp-copilot-chat')await window.ProjectChat.start(detail,null,window.ProjectChat.promptForStage(detail.stage));
        else await window.ProjectChat.start(detail);
        message='课题会话已打开。';
      }
      catch(error){message='课题会话未打开：'+error.message;}
      finally{pending=false;paint();}return;
    }
    if(id==='rp-design'&&detail){
      remember();
      if(!window.Designer || typeof window.Designer.setMode!=='function'){message='方案生成模块未加载。';return paint();}
      const literature=(window.ProjectPlans && typeof window.ProjectPlans.currentLiterature==='function')
        ? window.ProjectPlans.currentLiterature(detail.id) : null;
      window.Designer.setMode(true,{projectId:detail.id,projectTitle:detail.title,literature:literature});
      message='已带课题背景进入方案生成；文献材料只用你已确认的快照。';
      return paint();
    }
    if(id==='rp-link'&&detail) {
      const tid=el('task').value;if(!validId(tid)){message='请先选择实际任务。';return paint();}
      return mutate(()=>request(API+'/'+selected+'/tasks','PUT',{task_id:tid,revision:detail.revision}),p=>{if(drafts.has(selected))drafts.get(selected).revision=p.revision;return read();});
    }
    const focusedToggle = event.target?.closest?.('[data-rp-focused-toggle]');
    if (focusedToggle) {
      document.getElementById('view-projects')?.classList?.toggle?.('is-project-advanced');
      return;
    }
    const focusedAi = event.target?.closest?.('[data-rp-focused-ai]');
    if (focusedAi && detail) {
      const kind = focusedAi.dataset.rpFocusedAi;
      const prompt = kind === 'papers'
        ? `请基于课题「${detail.title}」的当前文献架与研究目标，帮我梳理已有文献空白、推荐值得补入的论文并给出阅读优先级。`
        : `请帮我梳理课题「${detail.title}」的研究目标、关键里程碑和下一步可执行任务清单。`;
      await window.ProjectContext?.enterProjectChat?.(detail.id);
      window.useSuggestion?.(prompt);
      return;
    }
    if(!target)return;
    if(target.dataset.rpAction==='select'){remember();explicitNew=false;activeSection='overview';selected=target.dataset.pid;detail=null;message='';window.ProjectContext?.setActive?.(selected,{phase:'overview',silent:true});return read();}
    const item=detail?.tasks.find(t=>t.task_id===target.dataset.tid);if(!item)return;
    if(target.dataset.rpAction==='conversation-map'&&item.state==='available'){
      return window.ConversationMap?.openTask?.(item.task_id, {projectId:detail.status==='active'?detail.id:''});
    }
    try {
      if(target.dataset.rpAction==='unlink') return mutate(()=>request(API+'/'+selected+'/tasks','DELETE',{task_id:item.task_id,revision:detail.revision}),p=>{if(drafts.has(selected))drafts.get(selected).revision=p.revision;return read();});
      if(target.dataset.rpAction==='prepare') await window.WorkflowClient.prepareTask(item.task);
      if(target.dataset.rpAction==='run') await window.WorkflowClient.openRun(item.latest_run.run_id);
      if(target.dataset.rpAction==='runs'){await window.ProactiveClient.switchTab('tasks');await window.ProactiveClient.taskRunsAction(item.task_id);}
    } catch(error){message='打开失败：'+error.message;paint();}
  }
  async function refresh(container) {
    if(!container)throw new Error('项目工作台挂载位置不存在');
    remember();
    window.ProjectPlans?.remember();
    window.ProjectPapers?.remember();
    window.ProjectDirections?.unmount();
    if (host && host.parentElement !== container) host.remove();
    container.innerHTML='<section id="research-project-workbench"></section>';
    host=document.getElementById('research-project-workbench');
    host.addEventListener('click',event=>action(event));
    host.addEventListener('keydown',event=>{
      const target=event.target.closest('[data-rp-section-link]');
      if (!target || !['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      const keys=Object.keys(SECTIONS),at=keys.indexOf(activeSection);
      activeSection=keys[event.key==='Home'?0:event.key==='End'?keys.length-1:(at+(event.key==='ArrowRight'?1:keys.length-1))%keys.length];
      event.preventDefault();syncSections();
      Array.from(host.querySelectorAll('[data-rp-section-link]')).find(node=>node.dataset.rpSectionLink===activeSection)?.focus?.();
    });
    host.addEventListener('submit',event=>{
      if(event.target.id==='rp-form'){event.preventDefault();return save();}
      if(event.target.id==='rp-fork-form'){event.preventDefault();return submitFork();}
    });
    host.addEventListener('input',remember);host.addEventListener('change',remember);
    return read();
  }
  async function openSection(id, sectionKey) {
    if (pending) throw new Error('课题正在保存，请等待确认后再切换');
    if (id !== undefined && !validId(id)) throw new Error('课题编号无法判读');
    if (!Object.hasOwn(SECTIONS,sectionKey) || (id === undefined && sectionKey!=='overview')) throw new Error('课题子页无法判读');
    remember();
    window.ProjectDirections?.unmount();
    ++load;
    activeSection=sectionKey;selected=id||'';detail=null;message='';
    if(id)window.ProjectContext?.setActive?.(selected,{phase:'overview',silent:true});
    return window.Chat.setActivity('projects');
  }
  const open=id=>openSection(id,'overview');
  window.ProjectWorkbench={refresh,open,openSection,recommendedPlaybook,fetchPlaybookPresets,refreshList:()=>{if(live()){remember();return read();}}};
  window.addEventListener?.('project-directions-confirmed',event=>{
    const change=event.detail;if(!change||selected!==change.project_id||!detail)return;
    detail.revision=change.revision;
    if(drafts.get(selected)?.revision===change.previous_revision)drafts.get(selected).revision=change.revision;
    paintPlaybooks();
    window.ProjectWorkspaceV2?.renderProjectBar?.();
  });
  window.addEventListener?.('task-review-saved',event=>{if(live()&&detail?.tasks.some(t=>t.task_id===event.detail?.taskId))read();});
})();
