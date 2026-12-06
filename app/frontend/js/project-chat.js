/* C-074-6：课题绑定来自会话；普通聊天不继承项目工作台当前选择。 */
(function () {
  'use strict';
  const attempts = new Map();
  let busy = false;
  let pendingProject = null;
  let boundProjectId = '';
  const STAGE_PROMPTS = {
    literature:'请基于当前课题目标，列出最该补查的文献空白、可用检索词和筛选标准。',
    idea:'请基于当前课题目标，比较可行的研究假说，选出最值得先验证的一条。',
    idea_review:'请基于当前课题目标与文献空白，红队质疑核心假说并提出 2 天 Kill-Test。',
    experiment:'请基于当前课题目标与最新文献对比，梳理最关键的消融实验与防作弊验证清单。',
    writing:'请基于当前课题目标，梳理论文主张与证据的对应关系，指出最该补齐的图表或证据。',
    paper_review:'请以审稿人视角审视当前课题，按影响排序列出最可能被质疑的证据与主张。',
    rebuttal:'请基于当前课题目标，帮我整理审稿意见的回应优先级和需要补充的证据。',
    framing:'请基于当前课题目标，收敛研究主张，明确可验证的核心问题、范围与非目标。'
  };
  function promptForStage(stage) {
    return Object.hasOwn(STAGE_PROMPTS,stage) ? STAGE_PROMPTS[stage] : '请基于当前课题目标，帮我梳理下一步和需要补齐的证据。';
  }
  function scopeBar() {
    let bar=document.getElementById('project-chat-scope');
    if(!bar){
      const anchor=document.getElementById('paper-scope-bar');
      const composer=anchor?.closest('.composer-wrap');
      if(!composer)return null;
      bar=document.createElement('div');bar.id='project-chat-scope';bar.className='project-chat-scope';
      composer.appendChild(bar);
    }
    return bar;
  }
  function showPendingScope(project) {
    const bar=scopeBar();if(!bar)return;
    bar.textContent='';
    if(!project){bar.hidden=true;return;}
    bar.hidden=false;
    const label=document.createElement('span');
    label.textContent=`首条消息将归入「${project.title || '未命名项目'}」`;
    bar.appendChild(label);
    if(window.ProjectContext?.openPhase){
      const wbBtn=document.createElement('button');wbBtn.type='button';wbBtn.className='paper-scope-clear';wbBtn.textContent='项目概览';
      wbBtn.addEventListener('click',()=>window.ProjectContext.openPhase(project.id,'overview'));
      bar.appendChild(wbBtn);
    }
    const freeBtn=document.createElement('button');freeBtn.type='button';freeBtn.className='paper-scope-clear';freeBtn.textContent='切为独立对话';
    freeBtn.addEventListener('click',()=>{
      if(window.Chat?.isStreaming){window.Chat.toast('请先停止当前生成，再切换独立对话。','error');return;}
      clearPending();
      window.Chat?.createNewSession?.({free:true});
    });
    bar.appendChild(freeBtn);
  }
  function getPendingProject() { return pendingProject; }
  function getProjectId() { return pendingProject?.id || boundProjectId; }
  function clearPending() {
    if(!pendingProject)return;
    pendingProject=null;
    const bar=document.getElementById('project-chat-scope');
    if(bar && !window.Chat?.currentSessionId){bar.textContent='';bar.hidden=true;}
  }
  function prepare(project) {
    if(!project||!/^[a-f0-9]{32}$/.test(project.id)||project.status!=='active')return false;
    pendingProject=project;
    window.Chat?.enterProjectEmptyState?.(project);
    showPendingScope(project);
    window.setActivity?.('chat');
    if(typeof CustomEvent==='function'){
      window.dispatchEvent(new CustomEvent('ra:session-changed',{
        detail:{sessionId:null,title:'新对话',projectId:project.id,projectTitle:project.title},
      }));
    }
    const input=document.getElementById('input');
    input?.focus?.();
    return true;
  }
  async function materializePending() {
    const project=pendingProject;
    if(!project)return null;
    const request_id=crypto.randomUUID().replaceAll('-','');
    const response=await fetch('/api/chat/sessions',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({project_id:project.id,request_id}),
    });
    const data=await response.json();
    if(!response.ok||data.status!=='ok'||!data.session?.id){
      throw Error(typeof data?.detail==='string'?data.detail:'项目对话创建未确认，请重试');
    }
    pendingProject=null;
    showScope(data.session,'ready');
    return data.session;
  }
  function showScope(session, state='ready') {
    const scope=session?.research_project;
    const valid=state==='ready'&&scope&&typeof scope==='object'&&/^[a-f0-9]{32}$/.test(scope.id)&&typeof scope.title_at_bind==='string';
    boundProjectId=valid?scope.id:'';
    const bar=scopeBar();if(!bar)return;
    if(state==='ready'&&(!session||!Object.hasOwn(session,'research_project'))&&pendingProject){
      showPendingScope(pendingProject);
      return;
    }
    if(state==='ready'&&session&&Object.hasOwn(session,'research_project')){
      pendingProject=null;
    }
    bar.textContent='';bar.hidden=state==='ready'&&(!session||!Object.hasOwn(session,'research_project'));
    if(bar.hidden)return;
    if(state!=='ready'){bar.textContent=state==='loading'?'正在确认会话的课题范围…':'会话范围尚未确认，暂不能发送；请重新打开会话。';return;}
    const label=document.createElement('span');label.textContent=valid?'🧭 课题会话：'+scope.title_at_bind+' · 每轮读取最新目标':'课题会话身份无法判读 · 本轮目标可能不可用';bar.appendChild(label);
    if(valid&&scope.literature){
      const note=document.createElement('span');
      try {const p=window.ProjectPapers.proof(scope.literature,scope.id);note.textContent=' · 文献背景 '+p.paper_ids.length+' 篇'+(p.excerpts?.length?' · 原文选段 '+p.excerpts.length+' 个':'')+'（确认时快照，未作全文核查）';}
      catch {note.textContent=' · 文献材料身份无法判读，本轮背景可能不可用';}
      bar.appendChild(note);
    }
    if(valid&&window.ProjectContext?.openPhase){
      const wbBtn=document.createElement('button');wbBtn.type='button';wbBtn.className='paper-scope-clear';wbBtn.textContent='项目概览';
      wbBtn.addEventListener('click',()=>window.ProjectContext.openPhase(scope.id,'overview'));
      bar.appendChild(wbBtn);
    }
    const button=document.createElement('button');button.type='button';button.className='paper-scope-clear';button.textContent='新建普通会话';
    button.addEventListener('click',()=>{
      if(window.Chat.isStreaming){window.Chat.toast('请先停止当前生成，再新建普通会话。','error');return;}
      clearPending();
      window.Chat.createNewSession({free:true});
    });bar.appendChild(button);
  }
  function mountStatus(host,payload) {
    if(!host||!payload||payload.state==='none')return;
    const labels={used:`本轮课题：${payload.title||'未命名'} · 目标版本 ${payload.revision}`,
      archived:'课题已归档 · 本轮未带入目标',missing:'原课题已不存在 · 本轮未带入目标',
      unavailable:'课题背景读取失败 · 本轮未带入目标'};
    if(!labels[payload.state])return;
    let node=host.querySelector('.project-chat-status');
    if(!node){node=document.createElement('div');node.className='project-chat-status';host.appendChild(node);}
    node.dataset.state=payload.state;node.textContent=labels[payload.state];
    if(payload.state==='used'&&payload.literature?.state==='snapshot')node.textContent+=' · 文献材料 '+payload.literature.paper_count+' 篇'+(payload.literature.excerpt_count?' · 原文选段 '+payload.literature.excerpt_count+' 个':'')+'（固定材料快照'+(payload.literature.abstract_truncated?'，含截断摘要':'')+'）';
  }
  async function start(project,material=null,starterPrompt='') {
    if(busy||window.Chat.isStreaming)throw Error('请先完成当前会话操作或停止生成。');
    if(!project||!/^[a-f0-9]{32}$/.test(project.id)||project.status!=='active')throw Error('请先读取并恢复实际课题。');
    const literature=material?window.ProjectPapers.proof(material,project.id):null;
    if(literature&&literature.project_revision!==project.revision)throw Error('课题版本已变化，请重读项目并重新预览材料。');
    const key=project.id+(literature?':'+literature.sha256:'');
    if(!attempts.has(key))attempts.set(key,crypto.randomUUID().replaceAll('-',''));
    const request_id=attempts.get(key);busy=true;
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),8000);
    try {
      const response=await fetch('/api/chat/sessions',{method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({project_id:project.id,request_id,...(literature?{literature}:{})})});
      const data=await response.json();
      if(!response.ok){
        if([404,409,422].includes(response.status))attempts.delete(key);
        throw Error(typeof data.detail==='string'?data.detail:'课题会话创建未确认；可重试同一请求。');
      }
      const saved=data.session;
      if(data.status!=='ok'||saved?.id!==request_id||saved.research_project?.id!==project.id)throw Error('课题会话回执与请求不一致；可重试同一请求。');
      if((!!saved.research_project.literature)!==!!literature||(literature&&saved.research_project.literature.sha256!==literature.sha256))throw Error('课题会话回执的文献材料与原请求不一致。');
      if(window.Chat.isStreaming)throw Error('课题会话已保存；当前生成结束后可重试打开。');
      const loaded=await window.Chat.loadSession(saved.id);
      if(loaded===false)throw Error('课题会话已保存，但读取未确认；可重试打开。');
      attempts.delete(key);
      if(!window.Chat.isStreaming && typeof starterPrompt==='string' && starterPrompt.trim()){
        window.ResearchShell?.open?.('chat');
        const input=document.getElementById('user-input') || document.querySelector('#chat-input, textarea.composer-input')
          || document.getElementById('input');
        if(input && !String(input.value || '').trim()){
          input.value=starterPrompt;
          input.dispatchEvent(new Event('input',{bubbles:true}));
          input.focus();
          window.ResearchShell?.toast?.('已打开课题会话并预填提问，可修改后回车发送','success');
        } else if(input) {
          window.ResearchShell?.toast?.('输入框已有未发送草稿，已保留原内容');
        }
      }
      await window.Chat.loadSessions();
    } finally {clearTimeout(timer);busy=false;}
  }
  window.ProjectChat={start,prepare,clearPending,getPendingProject,getProjectId,materializePending,promptForStage,showScope,mountStatus};
})();
