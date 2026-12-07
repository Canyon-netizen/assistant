/* 首页读取科研对象；博客全文抓取与向量化由用户发起。 */
(function () {
  'use strict';
  const STAGES = {literature:'文献调研',idea:'形成想法',idea_review:'想法评审',design:'实验设计',experiment:'实验与复现',writing:'论文写作',submission:'论文投稿',paper_review:'论文审稿',rebuttal:'审稿回复 (Rebuttal)',framing:'课题构思'};
  const TASKS = {pending:'待办',in_progress:'进行中',completed:'用户标记完成'};
  const RUNS = {pending:'等待执行',running:'执行中',ok:'执行完成',partial:'部分完成',failed:'执行失败',interrupted:'运行中断'};
  const PAGES = {home:'今天',projects:'我的项目',papers:'知识库 · 文档与笔记',proactive:'代办与面板',workflows:'研究执行',chat:'对话',history:'对话历史',skills:'技能库',files:'知识库 · 本地索引',discovery:'每日发现',reading:'资料与精读',ideas:'构思与推演',reports:'汇报',tasks:'代办与面板',studio:'专业工作台'};
  const SIDEBAR_KEY = 'ra_sidebar_collapsed_v1';
  const narrowSidebar = window.matchMedia?.('(max-width: 768px)');
  let sidebarCollapsed = false;
  try { sidebarCollapsed = localStorage.getItem(SIDEBAR_KEY) === 'true'; } catch {}
  const STAGE_NEXT = {
    literature:'先圈定一处需要补查的文献空白',
    idea:'先挑出一条可以证伪的核心假说',
    idea_review:'先用红队质疑梳理一个两天内可完成的验证',
    design:'先写清实验假设、主指标和对照条件',
    experiment:'先排出消融实验和同预算对照的优先级',
    writing:'先补齐关键主张与图表之间的证据链',
    submission:'先核对投稿材料和可复现实验记录',
    paper_review:'先从审稿视角检查最薄弱的一条证据',
    rebuttal:'先整理最影响结论的审稿意见和补证据顺序',
    framing:'先写清一个可验证的问题和研究边界'
  };
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const id = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
  const BLOG_INGEST_LABEL = '＋ 抓取全文并建向量';
  const BLOG_INGEST_PENDING = '正在抓取并建向量…';
  const blogIngests = new Map();
  const syncedCapabilityDrawerOpen = new WeakMap();
  let serial = 0, state = {}, observationTimer, toastTimer;
  let capabilityDrawerChoice, quickstartChoice;
  const el = name => document.getElementById(name);
  const button = (action, label, extra='') => `<button type="button" class="shell-button ${(extra.match(/class="([^"]*)"/)||[])[1]||''}" data-home-action="${action}" ${extra.replace(/class="[^"]*"/,'')}>${label}</button>`;
  const hint = text => `<p class="shell-empty">${esc(text)}</p>`;
  function toast(message, tone='info') {
    if(!document.body)return;
    let node=el('shell-toast');
    if(!node){
      node=document.createElement('div');
      node.id='shell-toast';
      node.className='shell-toast';
      node.setAttribute('role','status');
      node.setAttribute('aria-live','polite');
      document.body.appendChild(node);
    }
    clearTimeout(toastTimer);
    node.dataset.tone=['info','success','error'].includes(tone)?tone:'info';
    node.textContent=message;
    node.classList.add('is-visible');
    toastTimer=setTimeout(()=>node.classList.remove('is-visible'),3200);
  }
  function content(key, render, empty) {
    const item=state[key];
    if (!item || item.loading) return hint('正在读取…');
    if (item.error) return `<p class="shell-read-error" role="status">读取未完成：${esc(item.error)}。可重新读取。</p>`;
    return item.rows.length ? render(item.rows) : hint(empty);
  }
  function count(key) {
    const item=state[key];
    return !item || item.loading || item.error ? '—' : String(item.total ?? item.rows.length);
  }
  function date(value) {
    const d=new Date(typeof value === 'number' ? value*1000 : value);
    return Number.isNaN(d.getTime()) ? '时间未知' : d.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  }
  // 读取同一模型的生成观测；目录通、配置完整、库内向量都不能作生成证据。
  function modelData(data) {
    const r=data?.runtime;
    if(!r || typeof data.provider!=='string' || typeof data.model!=='string' ||
      r.provider!==data.provider || r.model!==data.model || r.base_url!==data.base_url ||
      typeof r.configured!=='boolean' || data.configured!==r.configured ||
      ![true,false,null].includes(r.reachable) || data.reachable!==r.reachable ||
      data.available!==(r.reachable===true) || typeof r.reason!=='string' ||
      !['unknown','unconfigured','ok','error'].includes(r.status) ||
      !['none','directory','generation','generation_cancelled','generation_limited'].includes(r.evidence))
      throw new Error('模型观测无法判读');
    if(['ok','error'].includes(r.status) && (r.evidence!=='generation' || !r.configured ||
      !data.model || !data.provider || r.reachable!==(r.status==='ok')))
      throw new Error('缺少当前模型的生成证据');
    if(r.evidence==='generation' && (!['ok','error'].includes(r.status) || !Number.isFinite(r.age_seconds) || r.age_seconds<0 ||
      !Number.isFinite(r.ttl_seconds) || r.ttl_seconds<=0 || r.ttl_seconds>3600 ||
      !Number.isFinite(r.checked_at) || r.checked_at<=0))
      throw new Error('生成观测时间无法判读');
    if((r.status==='unknown' && r.reachable!==null) ||
      (r.status==='unconfigured' && (r.configured || r.reachable!==false)))
      throw new Error('模型状态相互矛盾');
    return {data, expired:r.evidence==='generation' && r.age_seconds>=r.ttl_seconds};
  }
  function libraryData(data) {
    const legs=data?.index_legs;
    if(typeof data.db_exists!=='boolean' || typeof data.degraded!=='boolean' ||
      !['papers','chunks','embedded'].every(k=>Number.isSafeInteger(data[k]) && data[k]>=0) || !legs ||
      !['body','meta'].every(k=>legs[k] && ['ok','missing','stale','unknown'].includes(legs[k].state) && Number.isSafeInteger(legs[k].rows) && legs[k].rows>=0) ||
      !legs.vector || !['ok','partial','none','missing','mismatch','busy','unreachable','unknown'].includes(legs.vector.state) ||
      !Number.isSafeInteger(legs.vector.rows) || legs.vector.rows<0 ||
      typeof legs.vector.configured!=='string' || !Array.isArray(legs.vector.models) ||
      legs.vector.models.some(m=>typeof m!=='string'))throw new Error('论文索引状态无法判读');
    if((!data.db_exists && (data.papers || data.chunks || data.embedded)) ||
      (legs.meta.state==='ok' && legs.meta.rows!==data.papers) ||
      (legs.body.state==='ok' && legs.body.rows!==data.chunks))throw new Error('关键词索引状态相互矛盾');
    if((legs.vector.state==='ok' || legs.vector.state==='partial') && (!legs.vector.configured || legs.vector.rows===0 ||
      !legs.vector.models.includes(legs.vector.configured) || legs.vector.rows>data.embedded))
      throw new Error('向量库存状态相互矛盾');
    return {data};
  }
  function capability(title, status, detail, action, label, tone='unknown') {
    return {title,status,detail,action,label,tone};
  }
  function capabilities() {
    const m=state.model, lib=state.library;
    let model=capability('回答生成','正在读取','读取当前配置与已有生成观测。','model-settings','查看模型设置');
    if(m?.error)model=capability('回答生成','状态未读到',m.error,'model-settings','查看模型设置','warning');
    else if(m?.data) {
      const r=m.data.runtime, name=[m.data.provider,m.data.model].filter(Boolean).join(' · ');
      const fresh=r.evidence==='generation' && !m.expired;
      const status=fresh?(r.status==='ok'?'最近生成成功':'最近生成失败'):r.status==='unconfigured'?'尚未配置':'尚未验证生成';
      const detail=m.expired?'上次生成观测已过期；可重新读取状态。':r.reason;
      model=capability('回答生成',status,`${name?name+'。':''}${detail}${fresh?'；这不代表论文理解已通过评测。':''}`,'model-settings','查看模型设置',fresh?(r.status==='ok'?'observed':'warning'):'unknown');
    }
    let keyword=capability('关键词检索','正在读取','读取本机论文库的索引状态。','papers','打开文献库');
    let semantic=capability('语义检索','正在读取','读取当前嵌入模型对应的向量库存。','papers','去文献库验证');
    if(lib?.error) {
      keyword=capability('关键词检索','状态未读到',lib.error,'papers','打开文献库','warning');
      semantic=capability('语义检索','状态未读到','本次未读到索引状态。','papers','打开文献库','warning');
    } else if(lib?.data) {
      const d=lib.data, v=d.index_legs.vector;
      if(d.degraded) {
        keyword=capability('关键词检索','论文库未读到',d.degraded_reason||'统计读取已降级；不能据此判断库为空。','papers','查看论文库','warning');
        semantic=capability('语义检索','状态未知','论文库未读到，无法判定向量库存。','papers','查看论文库');
      } else if(!d.db_exists || d.papers===0) {
        keyword=capability('关键词检索','尚无论文','先在文献库导入本地论文。','papers','导入论文');
        semantic=capability('语义检索','尚无论文','导入并建立向量后，可验证近义和跨语言检索。','papers','导入论文');
      } else {
        const meta=d.index_legs.meta.state, body=d.index_legs.body.state;
        const good=meta==='ok' && body==='ok';
        keyword=capability('关键词检索',good?'索引数量一致':'索引需检查',`${d.papers.toLocaleString('zh-CN')} 篇论文。${good?'标题/摘要与正文索引数量一致；本次没有执行查询。':'部分索引缺失、数量不一致或未知；查询结果可能不完整。'}`,'papers','检索本地论文',good?'observed':'warning');
        const pct=Number.isFinite(v.covered_pct)?`（覆盖 ${v.covered_pct}%）`:'';
        const backendDetail=typeof v.backend_detail==='string'?v.backend_detail.trim():'';
        const backendNote=backendDetail?` ${backendDetail.replace(/。+$/,'')}。`:'';
        const remedy=typeof v.remedy==='string'?v.remedy.trim():'';
        const vecPrefix=v.configured?`${v.configured} · ${v.rows.toLocaleString('zh-CN')} 条向量${pct}。`:`${v.rows.toLocaleString('zh-CN')} 条向量${pct}。`;
        const detail=v.state==='ok'?`${v.configured} · ${v.rows.toLocaleString('zh-CN')} 条向量。${backendNote}库存匹配当前模型；输入主题并选择语义相关性，查询后查看本次状态。`:
          v.state==='partial'?`${v.configured} · ${v.rows.toLocaleString('zh-CN')} 条向量${pct}。${backendNote}库存匹配当前模型（参考文献段按策略跳过）；输入主题并选择语义相关性，查询后查看本次状态。`:
          v.state==='busy'?[vecPrefix,backendDetail||'嵌入后端响应过慢或繁忙，查询在超时内算不出向量。',remedy?`建议：${remedy}`:''].filter(Boolean).join(' '):
          v.state==='unreachable'?[vecPrefix,backendDetail||'嵌入后端当前不可达，无法计算查询向量。',remedy?`建议：${remedy}`:''].filter(Boolean).join(' '):
          v.state==='mismatch'?`库内模型 ${v.models.join('、')} 与当前 ${v.configured||'未配置模型'} 不匹配。`:
          ['none','missing'].includes(v.state)?'当前模型没有可用向量库存；仍可尝试关键词查询。':'当前向量库存无法判读。';
        const semStatus=v.state==='ok'?(v.backend_state==='ok'?'库存与后端就绪 · 待首次检索验证':'实际检索尚待验证'):
          v.state==='partial'?(v.backend_state==='ok'?`部分覆盖${pct} · 待首次检索验证`:`部分覆盖${pct}`):
          v.state==='busy'?'嵌入服务繁忙':
          v.state==='unreachable'?'嵌入服务不可达':
          v.state==='mismatch'?'嵌入模型不匹配':['none','missing'].includes(v.state)?'尚无匹配向量':'状态未知';
        const semTone=['mismatch','busy','unreachable'].includes(v.state)?'warning':'unknown';
        semantic=capability('语义检索',semStatus,detail,'papers','去文献库验证',semTone);
      }
    }
    return [model,keyword,semantic];
  }
  function paintCapabilities() {
    const drawer=el('shell-capabilities')?.querySelector('.shell-cap-drawer');if(!drawer)return;
    if(!syncedCapabilityDrawerOpen.has(drawer)) {
      drawer.addEventListener('toggle',()=>rememberCapabilityDrawer(drawer));
    } else {
      rememberCapabilityDrawer(drawer);
    }
    const cards=capabilities();
    drawer.querySelector('.shell-cap-pills').innerHTML=cards.map(({title,status,tone})=>
      `<span class="shell-cap-pill" data-state="${tone}">${esc(title)} · ${esc(status)}</span>`
    ).join('');
    drawer.querySelector('.shell-capabilities-grid').innerHTML=cards.map(({title,status,detail,action,label,tone})=>
      `<article class="shell-capability"><div><h3>${esc(title)}</h3><span class="shell-cap-state" data-state="${tone}">${esc(status)}</span></div><p>${esc(detail)}</p>${button(action,label)}</article>`
    ).join('');
    const open=capabilityDrawerChoice ?? Boolean(state.model?.error || state.library?.error || cards.some(card=>card.tone==='warning'));
    syncedCapabilityDrawerOpen.set(drawer,open);
    drawer.open=open;
  }
  function rememberCapabilityDrawer(drawer) {
    // 原生 toggle 异步派发且可能合并。与最近同步的状态比较，重绘前也接住尚未派发的变化。
    if(drawer.open===syncedCapabilityDrawerOpen.get(drawer))return;
    capabilityDrawerChoice=drawer.open;
    syncedCapabilityDrawerOpen.set(drawer,drawer.open);
  }
  // 每栏单独校验，兼容尚未返回博客栏的聚合接口。
  function todayData(data) {
    const keys=['must_read','waiting','in_progress'];
    if(Object.prototype.hasOwnProperty.call(data,'blog_picks'))keys.push('blog_picks');
    if(Object.prototype.hasOwnProperty.call(data,'daily_todos'))keys.push('daily_todos');
    return {sections:Object.fromEntries(keys.map(key=>{
      const section=data[key];
      return [key,section && ['ok','unavailable','not_configured'].includes(section.status) && Array.isArray(section.items)
        && section.items.every(item=>item && typeof item==='object' && !Array.isArray(item))
        ? section : {status:'unavailable',items:[],reason:'这一栏的数据无法判读'}];
    }))};
  }
  let todoBusy=false, todoSettingsOpen=false;
  const todoObjects = value => Array.isArray(value)?value.filter(x=>x && typeof x==='object' && !Array.isArray(x)):[];
  function todayDateLabel() {
    const now=new Date();
    return `${now.getMonth()+1} 月 ${now.getDate()} 日 · 周${'日一二三四五六'[now.getDay()]}`;
  }
  function dailyTodosSection(section) {
    if(state.today?.error || section.status==='unavailable')return `<section class="shell-card shell-today-section shell-daily-todos" data-today-section="daily_todos"><h2>📋 今日待办</h2>${hint('没读到：'+(state.today?.error||section.reason||'这一栏暂不可用'))}${button('refresh','重试')}</section>`;
    const settings=section.settings||{}, items=todoObjects(section.items), briefing=section.latest_briefing;
    const done=t=>t.task_status==='completed'||t.status==='completed';
    const normalize=title=>String(title||'').replace(/\s+/g,'').toLowerCase();
    const pendingTitles=new Set(items.filter(t=>!done(t)).map(t=>normalize(t.title)));
    const recs=todoObjects(section.recommendations).filter(r=>(!r.status||r.status==='pending')&&!pendingTitles.has(normalize(r.title)));
    const doneCount=items.filter(done).length;
    const overdue=t=>!done(t)&&(t.status==='overdue'||(t.due_at&&t.due_at<Date.now()/1000));

    return `<section class="shell-card shell-today-section shell-daily-todos" data-today-section="daily_todos">
      <div class="shell-todo-heading"><h2>📋 今日待办 <span class="shell-todo-progress${items.length&&doneCount===items.length?' is-all-done':''}">${items.length?`已完成 ${doneCount}/${items.length}`:'0 项'}</span></h2><div>${button('todo-generate-briefing','✨ 生成简报')}${button('todo-toggle-settings','⚙ 偏好',`aria-expanded="${todoSettingsOpen}"`)}${button('tasks','全部任务 →')}</div></div>
      <form class="shell-todo-add-form" data-todo-form="add"><input type="text" name="title" maxlength="300" placeholder="添加一条今日待办，按回车保存…" required><input type="time" name="due_time" value="${esc(settings.default_due_time||'18:00')}" aria-label="截止时间"><button type="submit" class="shell-button shell-todo-add-btn">＋ 添加</button></form>
      <div class="shell-todo-list">${items.length?items.map(t=>`<div class="shell-todo-item${done(t)?' is-done':''}">${button('todo-toggle',done(t)?'<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg>':'',`class="shell-todo-check" aria-pressed="${done(t)}" data-task-id="${esc(t.id)}" data-next-status="${done(t)?'pending':'completed'}" aria-label="${done(t)?'重开':'完成'} ${esc(t.title)}"`)}<div><strong>${esc(t.title)}</strong> <span class="shell-todo-time">${esc(t.due_display_local||(t.is_today===false&&t.due_at?date(t.due_at):t.due_time_local||(t.due_at?date(t.due_at):'未设截止时间')))}</span>${overdue(t)?'<span class="shell-todo-overdue">已逾期</span>':!done(t)&&t.is_today===false?'<span class="shell-todo-tag">跨日进行中</span>':''}</div>${button('todo-delete','删除',`class="shell-todo-del" data-task-id="${esc(t.id)}"`)}</div>`).join(''):hint('今天还没有待办事项。你可以在上方自己添加，或从下方采纳简报推荐。')}</div>
      <div class="shell-todo-recs">${recs.length?`<div class="shell-todo-recs-box"><h3>✨ AI 建议补充</h3><span class="shell-todo-recs-sub">点「加入」才会进入上方待办</span>${recs.map(r=>`<div class="shell-todo-rec-item"><div><strong>${esc(r.title)}</strong> <span class="shell-todo-time">${esc(r.suggested_time)}</span><p>${esc(r.reason)}</p></div><div>${button('todo-accept-rec','＋ 加入',`class="shell-todo-accept-btn" data-rec-id="${esc(r.id)}"`)}${button('todo-dismiss-rec','忽略',`class="shell-todo-dismiss-btn" data-rec-id="${esc(r.id)}"`)}</div></div>`).join('')}</div>`:briefing?hint('今日简报推荐已全部处理'):''}</div>
      ${briefing?.markdown?`<details class="shell-todo-briefing-fold"><summary>今日简报 · ${esc(briefing.date)} ${briefing.mode==='llm'?(briefing.relayed&&briefing.provider_label?`<span class="shell-todo-mode is-llm">AI 总结 · ${esc(briefing.provider_label)} 接力</span>`:'<span class="shell-todo-mode is-llm">AI 总结</span>'):briefing.mode==='fallback'?'<span class="shell-todo-mode is-fallback">本地汇总</span>':''}</summary>${briefing.mode==='fallback'&&briefing.fallback_reason?`<p class="shell-todo-fallback">本次模型未返回（${esc(briefing.fallback_reason)}），已用本地课题与任务线索生成汇总</p>`:briefing.mode==='llm'&&briefing.relayed&&briefing.provider_label?`<p class="shell-todo-relay-note">主模型${briefing.primary_provider_label?`（${esc(briefing.primary_provider_label)}）`:''}暂不可用，已自动接力至 ${esc(briefing.provider_label)}${briefing.model?`（${esc(briefing.model)}）`:''} 完成生成</p>`:''}<pre class="shell-todo-briefing-pre">${esc(briefing.markdown)}</pre></details>`:''}
      <div class="shell-todo-settings"${todoSettingsOpen?'':' hidden'}><form data-todo-form="settings">
        <label>默认截止时间<input type="time" name="default_due_time" value="${esc(settings.default_due_time||'18:00')}" required></label>
        <label>默认提前提醒<select name="default_remind_before_minutes">${[0,30,60,1440].map(n=>`<option value="${n}"${n===Number(settings.default_remind_before_minutes??60)?' selected':''}>${n} 分钟</option>`).join('')}</select></label>
        <label>每次简报推荐上限<input type="number" name="max_recommended_tasks" min="1" max="5" value="${esc(settings.max_recommended_tasks||3)}" required></label>
        <label>日常关注重点<input type="text" name="custom_focus" maxlength="500" value="${esc(settings.custom_focus||'')}"></label>
        <label class="shell-todo-checkbox"><input type="checkbox" name="ask_feishu_calendar"${settings.ask_feishu_calendar?' checked':''}>飞书推送简报/待办时询问是否加入飞书日历</label>
        <button type="button" class="shell-button" data-home-action="todo-edit-template">🎨 自定义输出模板</button>
        <p>飞书日历：${settings.feishu_calendar_authorized?'已授权':'未授权（会在飞书端先询问确认）'}</p><button type="submit" class="shell-button">保存设置</button>
      </form></div><p class="shell-todo-status" role="status"></p></section>`;
  }
  // 只替换待办区；paint 的缓存保留论文反馈条。
  function paintTodos() {
    const old=el('research-home')?.querySelector('.shell-daily-todos');
    if(!old)return;
    const box=document.createElement('div');box.innerHTML=dailyTodosSection(state.today.sections.daily_todos);
    old.replaceWith(box.children[0]);
  }
  function todoNotice(message,tone) {
    const node=el('research-home')?.querySelector('.shell-todo-status');
    if(node)node.textContent=message;
    toast(message,tone);
  }
  async function todoWrite(url,method,body,update) {
    if(todoBusy)return;
    todoBusy=true;
    const token=serial;
    const controls=el('research-home').querySelector('.shell-daily-todos')?.querySelectorAll('button')||[];
    controls.forEach(b=>b.disabled=true);
    const generating=url.endsWith('/briefing/generate');
    const generateButton=Array.from(controls).find(b=>b.dataset.homeAction==='todo-generate-briefing');
    if(generating&&generateButton)generateButton.textContent='生成中…';
    try {
      const response=await fetch(url,{method,headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
      const data=await response.json();
      if(!response.ok||data?.status!=='ok')throw new Error(typeof data?.detail==='string'?data.detail:typeof data?.reason==='string'?data.reason:'操作未完成，请重试');
      if(token!==serial)return;
      const previous=state.today.sections.daily_todos;
      let section={...previous};
      if(data.state) {
        section={...section,...data.state,items:todoObjects(data.state.today_todos),recommendations:todoObjects(data.state.pending_recommendations)};
      } else section=update(section,data);
      const oldIds=new Set(todoObjects(previous.items).map(t=>t.id));
      const rows=[...(state.tasks?.rows||[]).filter(t=>!oldIds.has(t.id)),...todoObjects(section.items).filter(t=>t.task_status!=='completed'&&t.status!=='completed').map(t=>({...t,task_status:t.task_status||'pending'}))];
      state.tasks={...state.tasks,rows};
      state.today={...state.today,sections:{...state.today.sections,daily_todos:section}};
      const host=el('shell-today');if(host)host.todayState=state.today;
      const message=generating?(data.summary||'今日简报已更新')
        :url.endsWith('/accept')?(data.accept_status==='already_in_todos'?'该事项已在今日待办中':'已加入今日待办')
        :url.endsWith('/dismiss')?'已忽略该建议'
        :url.endsWith('/settings')?'待办与简报偏好已保存'
        :method==='DELETE'?'已删除该待办'
        :method==='PATCH'?(body.status==='completed'?'已标记为完成':'已恢复为待办'):'已添加到今日待办';
      paintTodos();paint();todoNotice(message,'success');
    } catch(error) {todoNotice(error.message||'操作未完成，请重试','error');}
    finally {todoBusy=false;controls.forEach(b=>b.disabled=false);if(generating&&generateButton)generateButton.textContent='✨ 生成简报';}
  }
  function todoSubmit(event) {
    const form=event.target.closest('[data-todo-form]');if(!form)return;
    event.preventDefault();
    const field=name=>Array.from(form.querySelectorAll('input,select')).find(n=>n.name===name);
    if(form.dataset.todoForm==='add') {
      const title=field('title').value.trim();if(!title)return;
      return todoWrite('/api/daily-todos','POST',{title,due_time:field('due_time').value},s=>s);
    }
    const body={default_due_time:field('default_due_time').value,default_remind_before_minutes:Number(field('default_remind_before_minutes').value),max_recommended_tasks:Number(field('max_recommended_tasks').value),custom_focus:field('custom_focus').value,ask_feishu_calendar:field('ask_feishu_calendar').checked};
    return todoWrite('/api/daily-todos/settings','PATCH',body,(s,d)=>({...s,settings:{...s.settings,...d.settings}}));
  }
  function todoAction(target) {
    const a=target.dataset.homeAction, taskId=target.dataset.taskId, recId=target.dataset.recId;
    if(a==='todo-edit-template') {
      if(window.FormatTemplates?.open) return window.FormatTemplates.open({templateId: 'daily_briefing', trigger: target});
      return toast('模板中心模块尚未加载', 'warn');
    }
    if(a==='todo-toggle-settings') {
      todoSettingsOpen=!todoSettingsOpen;
      target.setAttribute('aria-expanded',String(todoSettingsOpen));
      el('research-home').querySelector('.shell-todo-settings').hidden=!todoSettingsOpen;return;
    }
    if(a==='todo-toggle')return todoWrite('/api/proactive/task-reminders/'+encodeURIComponent(taskId),'PATCH',{status:target.dataset.nextStatus},(s,d)=>({...s,items:s.items.map(t=>t.id===taskId?{...t,...d.task,status:target.dataset.nextStatus,task_status:target.dataset.nextStatus}:t)}));
    if(a==='todo-delete')return todoWrite('/api/proactive/task-reminders/'+encodeURIComponent(taskId),'DELETE',undefined,s=>({...s,items:s.items.filter(t=>t.id!==taskId)}));
    if(a==='todo-accept-rec'||a==='todo-dismiss-rec')return todoWrite('/api/daily-todos/recommendations/'+encodeURIComponent(recId)+(a==='todo-accept-rec'?'/accept':'/dismiss'),'POST',{},s=>s);
    if(a==='todo-generate-briefing')return todoWrite('/api/daily-todos/briefing/generate','POST',{push_im:false},s=>s);
  }
  function todaySection(key,title,render,empty) {
    const today=state.today, section=today?.sections?.[key];
    const reason=key==='blog_picks' && typeof section?.reason!=='string'?'':section?.reason;
    const size=key==='must_read'?'':` <span>${section && section.status!=='unavailable'?section.items.length:'—'}</span>`;
    let body=hint('正在读取…');
    if(today?.error || section?.status==='unavailable') {
      body=`<div class="shell-today-message" role="status">${hint('没读到：'+(today.error||reason||'原因未提供'))}${button('refresh','重试')}</div>`;
    } else if(section) {
      const note=key==='waiting' && section.status==='not_configured'?'还没有配置路由器，这里暂时只显示任务提醒':reason;
      const emptyText=key==='must_read'?empty:reason||empty;
      const showNote=Boolean(note) && (section.items.length>0 || note!==emptyText);
      body=(showNote?`<p class="shell-today-note">${esc(note)}</p>`:'')
        +(key==='must_read' && section.data_date?`<p class="shell-today-note">数据日期 ${esc(section.data_date)}</p>`:'')
        +(section.items.length?render(section.items):hint(emptyText));
      if(!section.items.length && (key==='must_read' || section.status==='ok')) {
        body=`<div class="shell-today-compact">${body}</div>`;
      }
    }
    const browse=key==='must_read'?'去看全部':key==='blog_picks'?'全部博客 →':'';
    return `<section class="shell-card shell-today-section" data-today-section="${key}"><div class="shell-card-head"><h2>${title}${size}</h2>${browse?button('discovery',browse):''}</div>${body}</section>`;
  }
  function blogHttpUrl(value) {
    if(typeof value!=='string')return '';
    try {
      const url=new URL(value);
      return ['http:','https:'].includes(url.protocol)?url.href:'';
    } catch {return '';}
  }
  function blogLibraryActions(paperId) {
    return '<span class="shell-pill">✅ 已在论文库</span>'
      +(paperId?button('paper','在库里打开',`data-paper-id="${esc(paperId)}"`):'');
  }
  function blogCards(items) {
    return `<div class="shell-today-blogs">${items.slice(0,4).map(item=>{
      const field=key=>typeof item[key]==='string'?item[key]:'';
      const url=blogHttpUrl(item.url), ingest=blogIngests.get(url);
      const title=esc(field('title')||'未命名博客');
      const link=url?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${title}</a>`:title;
      const chars=Array.from(field('summary').replace(/\s+/g,' ').trim());
      const summary=chars.length>160?chars.slice(0,160).join('').trimEnd()+'…':chars.join('');
      const source=field('source_name'), published=field('published'), match=field('match_reason');
      let actions='';
      if(item.in_library===true || ingest?.paperId)actions=blogLibraryActions(ingest?.paperId||field('paper_id'));
      else if(url)actions=button('blog-ingest',ingest?.pending?BLOG_INGEST_PENDING:BLOG_INGEST_LABEL,
        `data-blog-url="${esc(url)}" data-blog-source="${esc(source)}" data-project-id="${esc(field('matched_project_id'))}"${ingest?.pending?' disabled':''}`);
      return `<article class="shell-blog-card" data-blog-url="${esc(url)}">
        <div class="shell-blog-meta">${source?`<span class="shell-blog-source">${esc(source)}</span>`:''}${published?`<time>${esc(published)}</time>`:''}</div>
        <h3 class="shell-blog-title">${link}</h3>
        ${match?`<span class="shell-blog-match">${esc(match)}</span>`:''}
        ${summary?`<p class="shell-blog-summary">${esc(summary)}</p>`:''}
        <div class="shell-blog-actions">${actions}</div>
        <p class="shell-blog-status" role="status">${esc(ingest?.message)}</p>
      </article>`;
    }).join('')}</div>`;
  }
  function sinceDate(value) {
    if(typeof value==='string' && /^\d{4}-\d{2}-\d{2}/.test(value))return value.slice(0,10);
    const d=new Date(typeof value==='number'?value*1000:value);
    return Number.isNaN(d.getTime())?'日期未知':d.toLocaleDateString('zh-CN');
  }
  function currentFocusProject() {
    const rows=state.projects?.rows;
    if(!Array.isArray(rows)||!rows.length)return undefined;
    const activeId=window.ProjectContext?.getActiveId?.();
    return (activeId && rows.find(p=>p.id===activeId)) || rows[0];
  }
  function todayCopilot() {
    const project=currentFocusProject();
    const canLaunchPlaybook=project && window.ProjectWorkbench?.fetchPlaybookPresets;
    const sections=state.today?.sections;
    const waiting=sections?.waiting;
    const progress=sections?.in_progress;
    const activeTasks=state.tasks?.rows?.filter(task=>task.task_status==='in_progress').length;
    const waitingText=waiting&&waiting.status!=='unavailable'?`${waiting.items.length} 项在等决定`:'待决定数量暂未读到';
    const progressText=progress?.status==='ok'?`${progress.items.length} 项进行中`:
      activeTasks!==undefined?`已读任务中 ${activeTasks} 项进行中`:'进行中数量暂未读到';
    const canCreate=!project&&Array.isArray(state.projects?.rows);
    let text='正在读取活跃课题。';
    if(project)text=`「${project.title}」处于${STAGES[project.stage]}阶段。今日概况为 ${waitingText}、${progressText}。建议${STAGE_NEXT[project.stage]}。`;
    else if(canCreate)text='可以从一个想解决的问题开始，先创建研究课题。';
    else if(state.projects?.error)text='活跃课题暂未读到，可重新读取后继续。';
    return `<section class="shell-card shell-ai-copilot" data-today-section="ai_copilot">
      <h2>✨ AI 今日科研参谋</h2><p>${esc(text)}</p>
      <div class="shell-ai-actions">
        ${button('copilot-chat','💬 让 AI 梳理当前课题下一步',project?'':'disabled')}
        ${button('copilot-ideation','🛡️ 去构思红队验证')}
        ${button('copilot-project',canCreate?'＋ 创建首个研究课题':'📂 进入当前课题工作台',project||canCreate?'':'disabled')}
        ${canLaunchPlaybook?button('copilot-playbook','🧭 启动当前阶段推荐工作流'):''}
        ${window.AgentHub?.openAnalytics?button('copilot-analytics','📊 用量与模型偏好'):''}
      </div>
    </section>`;
  }
  function paintToday() {
    const host=el('shell-today');if(!host)return;
    if(!el('shell-today-copilot'))host.innerHTML=`
      <div id="shell-today-sections"></div>
      <details class="shell-home-fold"><summary>阅读推荐</summary><div id="shell-today-reading"></div></details>
      <details class="shell-home-fold"><summary>研究建议</summary><div id="shell-today-copilot"></div></details>`;
    const copilot=el('shell-today-copilot');
    if(host.todayState!==state.today || host.projectState!==state.projects || host.activeProjectId!==currentFocusProject()?.id ||
      (state.today?.sections?.in_progress?.status!=='ok' && copilot.taskState!==state.tasks)){
      copilot.innerHTML=todayCopilot();
      copilot.taskState=state.tasks;
      host.activeProjectId=currentFocusProject()?.id;
    }
    // 其他首页请求完成时保留反馈条，避免重复挂载和打断正在操作的菜单。
    if(host.todayState===state.today && host.projectState===state.projects)return;
    host.todayState=state.today;host.projectState=state.projects;
    const columns=el('shell-today-sections');
    columns.innerHTML=(state.today?.sections?.daily_todos?dailyTodosSection(state.today.sections.daily_todos):'')
      +`<div class="shell-home-grid">${todaySection('waiting','在等你决定',items=>items.map(item=>`<button type="button" class="shell-status-card" data-home-action="tasks"><strong>${esc(item.title)}</strong><span>来自：${esc(item.from)}</span><span>要你做什么：${esc(item.ask)}</span>${item.since?`<span>从 ${esc(sinceDate(item.since))} 起</span>`:''}</button>`).join(''),'当前没有待决定事项')}
      ${todaySection('in_progress','进行中',items=>items.map(item=>`<article class="shell-status-card"><strong>${esc(item.title)}</strong><p>在哪：${esc(item.where)}</p><p>状态：${esc(item.state)}</p></article>`).join(''),'当前没有进行中的事项')}</div>`;
    const reading=el('shell-today-reading');
    reading.innerHTML=todaySection('must_read','今日必读',items=>`<div class="shell-today-papers">${items.slice(0,5).map(p=>`<div>${window.PaperCard.html({...p,analysis:p.analysis||{why:p.why}},{compact:true,feedback:true})}${p.id?`<div class="shell-today-paper-actions">${button('read-paper','精读',`data-paper-id="${esc(p.id)}"`)}${button('paper','在库里打开',`data-paper-id="${esc(p.id)}"`)}</div>`:''}</div>`).join('')}</div>`,'今天没有要先看的论文')
      +(state.today?.sections?.blog_picks?todaySection('blog_picks','今日精选博客',blogCards,'今天没有精选博客'):'');
    const projects=(state.projects?.rows||[]).map(({id,title})=>({id,title}));
    reading.querySelectorAll('.pf-host').forEach(node=>window.PaperFeedback.mount(node,{paperId:node.dataset.pfPaper,projects}));
  }
  function coveredTodayTasks() {
    const ids=new Set(), titles=new Set();
    const sections=state.today?.error?null:state.today?.sections;
    for(const key of ['waiting','in_progress']) {
      const sec=sections?.[key];
      if(!sec || sec.status==='unavailable' || !Array.isArray(sec.items))continue;
      for(const item of sec.items) {
        if(typeof item?.task_id==='string' && item.task_id.trim())ids.add(item.task_id.trim());
        if(typeof item?.id==='string' && item.id.trim())ids.add(item.id.trim());
        if(typeof item?.title==='string' && item.title.trim())titles.add(item.title.trim());
      }
    }
    return {ids,titles};
  }
  function filterPendingTasks(rows) {
    const {ids,titles}=coveredTodayTasks();
    const remaining=rows.filter(t=>!(ids.has(t.id) || (typeof t.title==='string' && titles.has(t.title.trim()))));
    return {remaining,covered:rows.length-remaining.length};
  }
  function paint() {
    const host=el('research-home');if(!host)return;
    if(!el('shell-home-saved'))host.innerHTML=`
      <div class="shell-page-head"><div class="shell-today-title"><h1>今天</h1><span class="shell-today-date">${todayDateLabel()}</span></div><div class="shell-head-actions">${button('refresh','刷新')}${button('quick-guide','使用指南','aria-label="使用指南"')}</div></div>
      <div id="shell-today"></div>
      <details class="shell-home-fold">
        <summary>项目进展与运行记录</summary>
        <div id="shell-home-saved"></div>
        <section id="shell-capabilities" class="shell-capabilities" aria-label="当前能力">
          <details class="shell-cap-drawer">
            <summary class="shell-cap-summary">
              <span class="shell-cap-title">系统能力</span>
              <span class="shell-cap-pills"></span>
              <span class="shell-cap-toggle"><span class="shell-cap-expand">展开详情</span><span class="shell-cap-collapse">收起详情</span></span>
            </summary>
            <div class="shell-capabilities-grid"></div>
          </details>
        </section>
      </details>`;
    paintToday();
    paintCapabilities();
    const quickstartOpen=quickstartChoice === true;
    let coveredTasks=0;
    const tasksMarkup=content('tasks',rows=>{
      const {remaining,covered}=filterPendingTasks(rows);
      coveredTasks=covered;
      if(!remaining.length)return '<div class="shell-tasks-covered"><p class="shell-empty">以上任务均已在今日重点中展示</p></div>';
      return remaining.slice(0,3).map(t=>`<button class="shell-task-row" data-home-action="tasks"><span class="shell-task-dot${t.status==='overdue'?' is-overdue':''}"></span><div><strong>${esc(t.title)}</strong><p>${esc(TASKS[t.task_status])} · ${t.status==='overdue'?'已逾期 · ':''}${esc(date(t.due_at))}</p></div></button>`).join('');
    },'当前没有待推进的任务。可从课题计划创建，或手动添加。');
    const tasksFoot=coveredTasks>0 && state.tasks?.rows?.length!==coveredTasks
      ? `已折叠 ${coveredTasks} 项今日重点中展示的任务 · 任务和提醒在本机保存。`
      : '任务和提醒在本机保存。';
    el('shell-home-saved').innerHTML=`
      <details class="shell-quickstart-fold"${quickstartOpen?' open':''}>
        <summary class="shell-quickstart-summary">查看三步研究指南</summary>
        <div class="shell-journey" aria-label="科研入口">
          <div class="shell-journey-head"><h2>三步开始研究</h2><span>按常见科研流程快速进入</span></div>
          <button class="shell-entry" data-home-action="papers"><span class="shell-step">01</span><strong>整理文献</strong><span>检索论文，选出课题的相关研究</span><b>打开文献库 <span aria-hidden="true">↗</span></b></button>
          <button class="shell-entry" data-home-action="design"><span class="shell-step">02</span><strong>形成方案</strong><span>描述问题与约束，生成候选思路</span><b>进入方案生成 <span aria-hidden="true">↗</span></b></button>
          <button class="shell-entry" data-home-action="workflows"><span class="shell-step">03</span><strong>运行与复核</strong><span>选择研究流程，查看运行与证据</span><b>浏览研究流程 <span aria-hidden="true">↗</span></b></button>
        </div>
      </details>
      <div class="shell-home-grid">
        <section class="shell-card"><div class="shell-card-head"><h2>继续课题 <span>${count('projects')}</span></h2>${button('projects','全部课题 →')}</div>
          ${content('projects',rows=>rows.slice(0,3).map(p=>`<button class="shell-project-row" data-home-action="project" data-project-id="${esc(p.id)}"><div><strong>${esc(p.title)}</strong><p>${esc(p.objective.trim() || p.workspace_dir || '未填写说明')}</p></div><span class="shell-pill">${esc(STAGES[p.stage])}</span><span class="shell-row-arrow" aria-hidden="true">→</span></button>`).join(''),'还没有课题。新建一个课题，记录你想解决的问题。')}
          <div class="shell-card-foot">研究阶段由你维护。</div></section>
        <section class="shell-card" data-home-card="tasks"><div class="shell-card-head"><h2>待推进任务 <span>${count('tasks')}</span></h2>${button('tasks','查看任务 →')}</div>
          ${tasksMarkup}
          <div class="shell-card-foot">${tasksFoot}</div></section>
      </div>
      <section class="shell-card"><div class="shell-card-head"><div><h2>最近研究产物</h2><p>已保存的论文、报告与复核产物</p></div></div>${content('artifacts',rows=>window.ProjectArtifacts.cards(rows,true),'还没有登记的研究产物')}</section>
      <section class="shell-card shell-runs"><div class="shell-card-head"><div><h2>最近执行记录</h2><p>查看执行记录与产物，再核对科研证据。</p></div>${button('runs','全部运行 →')}</div>
        ${content('runs',rows=>rows.map(r=>`<button class="shell-run-row" data-home-action="run" data-run-id="${esc(r.run_id)}"><strong>${esc(r.name)}</strong><span class="shell-pill${['failed','interrupted','partial'].includes(r.status)?' shell-pill--warn':''}">${esc(RUNS[r.status])}</span><span>${r.steps.filter(s=>s.output_path).length} 个产物引用</span><time>${esc(date(r.started_at))}</time><span aria-hidden="true">→</span></button>`).join(''),'还没有工作流运行记录，运行后可在这里回看产物（尚无保存的运行）')}
      </section>`;
  }
  async function request(url, envelope=true) {
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),8000);
    try {
      const response=await fetch(url,{signal:controller.signal});const data=await response.json();
      if(!response.ok || !data || typeof data!=='object' || (envelope && data.status!=='ok'))throw new Error(typeof data?.detail==='string'?data.detail:'服务没有返回可判读的数据');
      return data;
    } finally {clearTimeout(timer);}
  }
  async function refresh() {
    const token=++serial;
    clearTimeout(observationTimer);
    state={today:{loading:true},projects:{loading:true},tasks:{loading:true},runs:{loading:true},artifacts:{loading:true},model:{loading:true},library:{loading:true}};paint();
    const sources=[
      ['today','/api/home/today',todayData,false],
      ['model','/api/chat/status',modelData,false],
      ['library','/api/papers/stats',libraryData],
      ['projects','/api/research-projects',data=>{
        if(!Array.isArray(data.projects)||data.projects.some(p=>!p||!id(p.id)||typeof p.title!=='string'||typeof p.objective!=='string'||(p.workspace_dir!==undefined&&typeof p.workspace_dir!=='string')||!Object.hasOwn(STAGES,p.stage)||!['active','archived'].includes(p.status)))throw new Error('课题列表无法判读');
        return {rows:data.projects.filter(p=>p.status==='active')};}],
      ['tasks','/api/proactive/task-reminders',data=>{
        if(!Array.isArray(data.tasks)||data.tasks.some(t=>!t||!id(t.id)||typeof t.title!=='string'||!TASKS[t.task_status]||!Number.isFinite(t.due_at)))throw new Error('任务列表无法判读');
        return {rows:data.tasks.filter(t=>t.task_status!=='completed')};}],
      ['artifacts','/api/research-artifacts?limit=4',data=>({rows:window.ProjectArtifacts.validate(data).items})],
      ['runs','/api/workflows/runs?limit=4&offset=0',data=>{
        if(!Array.isArray(data.runs)||data.runs.some(r=>!r||typeof r.name!=='string'||!/^[A-Za-z0-9_.-]{1,160}$/.test(r.run_id||'')||!RUNS[r.status]||!Array.isArray(r.steps)||r.steps.some(s=>!s||typeof s!=='object')))throw new Error('运行列表无法判读');
        return {rows:data.runs};}],
    ];
    await Promise.all(sources.map(async([key,url,validate,envelope])=>{
      try {
        const data=validate(await request(url,envelope));
        if(token===serial) {
          state[key]=data;
          if(key==='model' && data.data.runtime.evidence==='generation' && !data.expired) {
            const r=data.data.runtime;
            observationTimer=setTimeout(()=>{
              if(token!==serial)return;
              state.model.expired=true;
              paintCapabilities();
              window.AgentHub?.refreshTopbar?.(state);
            },(r.ttl_seconds-r.age_seconds)*1000);
          }
        }
      }
      catch(error){if(token===serial)state[key]={error:error.name==='AbortError'?'等待超过 8 秒':error.message};}
      if(token===serial)paint();
    }));
    if(token===serial)window.AgentHub?.refreshTopbar?.(state);
  }
  function showBlogIngest(url, ingest) {
    blogIngests.set(url,ingest);
    // 刷新期间卡片可能已重建，按地址更新当前卡片的操作区和状态行。
    el('shell-today')?.querySelectorAll('.shell-blog-card').forEach(card=>{
      if(card.dataset.blogUrl!==url)return;
      const actions=card.querySelector('.shell-blog-actions');
      const control=actions.querySelector('button');
      if(ingest.paperId)actions.innerHTML=blogLibraryActions(ingest.paperId);
      else if(control?.dataset.homeAction==='blog-ingest') {
        control.disabled=ingest.pending===true;
        control.textContent=ingest.pending?BLOG_INGEST_PENDING:BLOG_INGEST_LABEL;
      }
      card.querySelector('.shell-blog-status').textContent=ingest.message;
    });
  }
  async function ingestBlog(target) {
    const {blogUrl,blogSource,projectId}=target.dataset;
    const url=blogHttpUrl(blogUrl), previous=blogIngests.get(url);
    if(!url || previous?.pending || previous?.paperId)return;
    showBlogIngest(url,{pending:true,message:BLOG_INGEST_PENDING});
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),90000);
    try {
      const response=await fetch('/api/proactive/blog-ingest',{
        method:'POST',headers:{'Content-Type':'application/json'},signal:controller.signal,
        body:JSON.stringify({url,embed:true,...(blogSource?{source_name:blogSource}:{}),...(projectId?{project_id:projectId}:{})})
      });
      const data=await response.json();
      if(!response.ok || data?.status!=='ok' || typeof data.paper_id!=='string' || !data.paper_id.trim()) {
        const reason=[data?.detail,data?.error,data?.message].find(value=>typeof value==='string' && value);
        throw new Error(reason||'无法确认入库结果');
      }
      const counts=Number.isInteger(data.total_chunks) && Number.isInteger(data.embedded_chunks)
        ? `${data.total_chunks} 块正文 / ${data.embedded_chunks} 条向量`:'';
      const shelf=data.shelf?.status==='ok'?(data.shelf.changed?'已加入课题文献架':'已在课题文献架中'):'';
      const message=[data.result==='duplicate'?'该文章已在论文库中':'已入库',counts,shelf].filter(Boolean).join(' · ');
      showBlogIngest(url,{paperId:data.paper_id,message});
    } catch(error) {
      const reason=controller.signal.aborted?'等待超过 90 秒':error?.message||String(error);
      showBlogIngest(url,{message:'入库失败：'+reason});
    } finally {clearTimeout(timer);}
  }
  async function action(event) {
    const summary=event.target.closest('.shell-cap-summary');
    if(summary) {
      // 在原生点击切换前记下选择，避免异步状态重绘盖掉用户操作。
      capabilityDrawerChoice=!summary.parentElement.open;
      return;
    }
    const quickstartSummary=event.target.closest('.shell-quickstart-summary');
    if(quickstartSummary) {
      quickstartChoice=!quickstartSummary.parentElement.open;
      return;
    }
    if(event.target.closest('[data-artifact-run]'))return window.ProjectArtifacts.action(event);
    const target=event.target.closest('[data-home-action]');if(!target)return;
    if(target.dataset.homeAction.startsWith('todo-'))return todoAction(target);
    try {
      switch(target.dataset.homeAction) {
        case 'refresh':return refresh();
        case 'quick-guide':
          if(typeof window.QuickGuide?.open==='function')return await window.QuickGuide.open();
          return toast('使用指南模块未加载，可按 ⌘K 搜索功能或前往设置。');
        case 'new-project':
          if(typeof window.ProjectContext?.openNewProject==='function')return await window.ProjectContext.openNewProject();
          return await window.ProjectWorkbench?.open?.();
        case 'project':return await window.ProjectWorkbench.open(target.dataset.projectId);
        case 'copilot-chat': {
          const project=currentFocusProject();
          if(!project)return;
          try {return await window.ProjectChat.start(project,null,window.ProjectChat.promptForStage(project.stage));}
          catch(error){return toast('课题会话未打开：'+error.message,'error');}
        }
        case 'copilot-ideation':return open('ideation');
        case 'copilot-project':return await window.ProjectWorkbench.open(currentFocusProject()?.id);
        case 'copilot-analytics':return window.AgentHub?.openAnalytics?.();
        case 'copilot-playbook': {
          const project=currentFocusProject();
          if(!project)return;
          const view=document.body?.dataset.activeView;
          const {presets}=await window.ProjectWorkbench.fetchPlaybookPresets(project);
          if(project!==currentFocusProject() || document.body?.dataset.activeView!==view)return;
          const preset=presets.find(p=>p.recommended);
          if(!preset)return;
          const opened=await window.WorkflowClient.openWithParams(preset.workflow,preset.params,
            {projectId:project.id,projectTitle:project.title,presetTitle:preset.title});
          if(opened!==false && preset.usesLocalParams)toast('已打开工作流 · 使用课题的本地预填信息');
          return;
        }
        case 'projects':return window.Chat.setActivity('projects');
        case 'model-settings':window.openSettings();document.querySelector('.settings-tabs [data-tab="llm"]')?.click();return;
        case 'papers':return window.Papers.openPanel();
        case 'blog-ingest':return await ingestBlog(target);
        case 'read-paper': {
          const paperId=(target.dataset.paperId||'').replace(/^arxiv:/i,'').trim();
          if(!paperId)return;
          if(typeof window.ReadingWorkbench?.openPaper!=='function') {
            return toast('阅读工作台暂未就绪，可先在论文库打开。');
          }
          open('reading');
          return await window.ReadingWorkbench.openPaper(paperId);
        }
        case 'paper':
          window.Chat.setActivity('papers');
          try {
            const paper=await window.Papers.openPaper(target.dataset.paperId.replace(/^arxiv:/i,''));
            if(!paper)window.Chat.toast('这篇还没入库','warn');
          } catch(error){window.Chat.toast('这篇还没入库：'+error.message,'warn');}
          return;
        case 'discovery':return open('discovery');
        case 'tasks':return open('tasks');
        case 'design':return window.Designer.setMode(true);
        case 'runs':window.Chat.setActivity('workflows');return await window.WorkflowClient.switchView('history');
        case 'run':return await window.WorkflowClient.openRun(target.dataset.runId);
        case 'workflows':window.Chat.setActivity('workflows');return await window.WorkflowClient.switchView('templates');
        case 'chat':return window.Chat.setActivity('chat');
      }
    } catch(error){window.Chat?.toast('打开未完成：'+error.message,'warn');}
  }
  function isSidebarCollapsed() {
    return narrowSidebar?.matches
      ? !document.body?.classList?.contains?.('shell-nav-open')
      : sidebarCollapsed;
  }
  function syncSidebar() {
    document.body?.classList?.toggle?.('shell-sidebar-collapsed', sidebarCollapsed);
    const expanded = String(!isSidebarCollapsed());
    el('sidebar-collapse-btn')?.setAttribute('aria-expanded', expanded);
    el('shell-nav-toggle')?.setAttribute('aria-expanded', expanded);
  }
  function toggleSidebar() {
    const opening = isSidebarCollapsed();
    const focusInSidebar = el('activity')?.contains?.(document.activeElement);
    const focusOnToggle = document.activeElement === el('shell-nav-toggle');
    if (narrowSidebar?.matches) {
      if (opening && el('workspace-overview-toggle')?.getAttribute('aria-expanded') === 'true') {
        window.WorkspaceOverview?.setOpen?.(false);
      }
      document.body?.classList?.toggle?.('shell-nav-open', opening);
    } else {
      sidebarCollapsed = !opening;
      try { localStorage.setItem(SIDEBAR_KEY, String(sidebarCollapsed)); } catch {}
    }
    syncSidebar();
    if (opening && focusOnToggle) el('sidebar-collapse-btn')?.focus?.();
    if (!opening && focusInSidebar) el('shell-nav-toggle')?.focus?.();
  }
  function location(name) {
    const studio=name==='studio'?window.StudioHost?.current?.():null;
    const activeView=studio?.id?'studio:'+studio.id:name;
    if(document.body)document.body.dataset.activeView=activeView;
    const title=el('shell-page-title');if(title)title.textContent=studio?.title||PAGES[name]||'Nexus';
    document.querySelectorAll('[data-activity]').forEach(btn=>{
      const selected=!studio&&btn.dataset.activity===(name==='files'?'papers':name);
      btn.classList[selected?'add':'remove']('active');
      if(selected)btn.setAttribute('aria-current','page');else btn.removeAttribute('aria-current');
    });
    document.querySelectorAll('.shell-studio-btn').forEach(btn=>{
      btn.classList.remove('active');
      btn.removeAttribute('aria-current');
    });
    if(studio?.navId){
      const button=el(studio.navId);
      button?.classList.add('active');
      button?.setAttribute('aria-current','page');
    }
    if(document.body) {
      document.body.classList?.remove?.('shell-nav-open');
      if (el('sidebar-collapse-btn')) syncSidebar();
      else el('shell-nav-toggle')?.setAttribute('aria-expanded','false');
    }
    window.ProjectContext?.syncActiveHighlight?.(activeView);
    const proactiveTitle=el('shell-proactive-title');if(proactiveTitle)proactiveTitle.textContent=PAGES[name]||'代办与面板';
  }
  function open(name) {
    if(name==='ideation')name='ideas';
    try {
      if(['home','projects','papers','reading','ideas','files','workflows','chat','history','skills'].includes(name)) {
        window.Chat.setActivity(name);
      } else {
        window.ProactiveClient.openTab({discovery:'papers',reports:'daily',tasks:'tasks'}[name]);
      }
      location(name);
    } catch(error){window.Chat?.toast('打开未完成：'+error.message,'warn');}
  }
  function composerIcon(path) {
    return `<svg class="ag-composer-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`;
  }
  function setupWorkspaceMenu() {
    const menu = el('workspace-more');
    const trigger = el('workspace-more-toggle');
    if (!menu || !trigger) return;
    menu.addEventListener('click', event => {
      if (!event.target.closest?.('#workspace-more-actions button')) return;
      menu.open = false;
      trigger.focus();
    }, true);
    menu.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.isComposing || !menu.open) return;
      event.preventDefault();
      menu.open = false;
      trigger.focus();
    });
    document.addEventListener('click', event => {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    }, true);
    window.addEventListener('activity-changed', () => { menu.open = false; });
  }
  function setupAntigravityComposer() {
    const wrap = el('composer')?.querySelector('.composer-wrap');
    const toolbar = wrap?.querySelector('.composer-toolbar');
    const controls = toolbar?.querySelector('.left');
    const bar = wrap?.querySelector('.composer-footer');
    const web = el('web-search-toggle');
    const config = el('config-pill');
    const configPanel = el('config-panel');
    const send = el('btn-send');
    if (!controls || !bar || !web || !config || !configPanel || !send || el('ag-composer-plus')) return;

    const plus = document.createElement('button');
    plus.type = 'button';
    plus.id = 'ag-composer-plus';
    plus.title = '插入与研究工具';
    plus.setAttribute('aria-label', plus.title);
    plus.setAttribute('aria-haspopup', 'menu');
    plus.setAttribute('aria-expanded', 'false');
    plus.setAttribute('aria-controls', 'ag-plus-menu');
    plus.innerHTML = composerIcon('M12 5v14 M5 12h14') + '<span>工具</span>';

    const menu = document.createElement('div');
    menu.id = 'ag-plus-menu';
    menu.className = 'ag-plus-menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-labelledby', plus.id);
    menu.hidden = true;
    const academic = document.createElement('button');
    academic.type = 'button';
    academic.dataset.agAction = 'academic-plugins';
    academic.setAttribute('aria-controls', 'chat-academic-plugins');
    const localSkills = document.createElement('button');
    localSkills.type = 'button';
    localSkills.dataset.agAction = 'local-skills';
    localSkills.addEventListener('click', () => window.AssetStudio?.open?.({tab:'catalog', filter:'enabled'}));

    const badges = document.createElement('div');
    badges.className = 'ag-active-modes';
    const modes = [];
    const items = [];
    const groups = [
      ['插入与工具', [
        [el('btn-attach'), '附件', '记录本地文件名作为对话参考', 'M9 12l5-5a3 3 0 014 4l-8 8a4 4 0 01-6-6l8-8'],
        [el('btn-mention'), '引用文件或技能', '在输入框插入 @ 标记（调技能请直接输入 /）', 'M16 12a4 4 0 11-8 0 4 4 0 018 0v2a2 2 0 004 0v-2a8 8 0 10-3 6'],
        [academic, '学术插件', '审稿、引用核查、润色等一键指令', 'M9 3h6 M10 3v6l-5 9a2 2 0 002 3h10a2 2 0 002-3l-5-9V3 M8 14h8'],
        [localSkills, '本机技能', '为这轮对话选一个已启用的技能', 'M12 3L4 14h7l-1 7 10-12h-7z'],
      ]],
      ['研究模式', [
        [web, '联网搜索', '发送前检索设置中选择的资料源', 'M21 12a9 9 0 11-18 0 9 9 0 0118 0Z M3 12h18 M12 3a15 15 0 010 18 15 15 0 010-18Z', '联网搜索'],
        [el('btn-mode-designer'), '方案生成', '生成多套候选方案并手动评分对比（⌘⇧D）', 'M12 5H5v14h14v-7 M10 14l1-4 7-7 3 3-7 7-4 1Z', '方案生成'],
        [el('btn-multi-option'), '多方案对比', '生成 2–4 套思路并排比较或融合', 'M4 5h6v14H4z M14 5h6v14h-6z'],
        [el('ccf-only-toggle'), '只看 CCF A 类', '联网查资料时仅保留顶会顶刊', 'M4 6h16l-6 7v5l-4 2v-7L4 6Z', '只看 A'],
        [el('btn-ultra'), 'Ultra 深度推理', '自动编排多步工作流，适合复杂课题', 'M13 3L5 14h6l-1 7 9-11h-7l1-7Z', 'Ultra'],
      ]],
    ];
    for (const [label, entries] of groups) {
      const group = document.createElement('div');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', label);
      group.innerHTML = `<div class="ag-menu-label" aria-hidden="true">${label}</div>`;
      for (const [control, title, desc, path, mode] of entries) {
        if (!control) continue;
        control.classList.add('ag-menu-item');
        control.setAttribute('role', mode ? 'menuitemcheckbox' : 'menuitem');
        control.tabIndex = -1;
        control.innerHTML = composerIcon(path) + `<span class="ag-menu-copy"><span class="ag-menu-title">${title}</span><span class="ag-menu-desc">${desc}</span></span>`;
        group.appendChild(control);
        items.push(control);
        if (mode) {
          const badge = document.createElement('button');
          badge.type = 'button';
          badge.className = 'ag-mode-badge';
          badge.setAttribute('aria-label', `关闭${mode}`);
          badge.innerHTML = `${mode} <span aria-hidden="true">×</span>`;
          badge.addEventListener('click', () => control.click());
          badges.appendChild(badge);
          modes.push({control, badge});
        }
      }
      menu.appendChild(group);
    }
    const caret = document.createElement('span');
    caret.className = 'ag-config-caret';
    caret.setAttribute('aria-hidden', 'true');
    caret.innerHTML = composerIcon('m7 10 5 5 5-5');
    config.appendChild(caret);
    send.textContent = '↑';
    send.setAttribute('aria-label', send.title);

    // 直接移动节点，保留聊天模块已绑定的监听器和状态。
    controls.insertBefore(plus, controls.firstChild);
    controls.append(config, configPanel, menu);
    bar.querySelector('.left').replaceWith(controls);
    window.AgentPermissions?.mountComposerControl?.();
    wrap.insertBefore(badges, bar);
    toolbar.hidden = true;
    bar.classList.add('ag-composer-bar');
    wrap.classList.add('ag-composer');

    function syncModes() {
      for (const {control, badge} of modes) {
        const on = control === web ? Boolean(web.checked) : control.classList.contains('mode-active') || control.dataset.on === '1';
        control.setAttribute('aria-checked', String(on));
        if (!on && document.activeElement === badge) plus.focus();
        badge.hidden = !on;
        if (control === web) badge.title = web.title;
      }
      badges.hidden = modes.every(({badge}) => badge.hidden);
    }
    if (typeof MutationObserver === 'function') {
      new MutationObserver(syncModes).observe(menu, {
        subtree: true, attributes: true, attributeFilter: ['class', 'data-on', 'title'],
      });
    }
    syncModes();

    function setMenuOpen(open) {
      menu.style.maxHeight = '';
      if (open) {
        const tabbarEl = el('tabbar');
        const topBound = tabbarEl ? Math.max(8, tabbarEl.getBoundingClientRect?.().bottom || 56) : 12;
        const anchorTop = wrap.getBoundingClientRect?.().top;
        if (Number.isFinite(anchorTop) && anchorTop > topBound) {
          menu.style.maxHeight = Math.max(140, Math.floor(anchorTop - topBound - 12)) + 'px';
        }
      }
      menu.hidden = !open;
      plus.setAttribute('aria-expanded', String(open));
    }
    function focusMenuItem(key) {
      const enabled = items.filter(item => !item.disabled);
      const index = enabled.indexOf(document.activeElement);
      let next = 0;
      if (key === 'End' || (key === 'ArrowUp' && index <= 0)) next = enabled.length - 1;
      if (key === 'ArrowUp' && index > 0) next = index - 1;
      if (key === 'ArrowDown') next = (index + 1) % enabled.length;
      enabled[next]?.focus();
    }
    plus.addEventListener('click', () => {
      const open = menu.hidden;
      window.Chat?.toggleConfigPanel?.(false);
      setMenuOpen(open);
      if (open) focusMenuItem('Home');
    });
    config.addEventListener('click', () => window.Chat?.closeContextPopover?.(), true);
    plus.addEventListener('keydown', onMenuKey);
    menu.addEventListener('keydown', onMenuKey);
    function onMenuKey(event) {
      if (event.isComposing || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
      if (menu.hidden && !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
      event.preventDefault();
      window.Chat?.toggleConfigPanel?.(false);
      setMenuOpen(true);
      focusMenuItem(event.key);
    }
    menu.addEventListener('focusout', event => {
      if (event.relatedTarget && event.relatedTarget !== plus && !menu.contains(event.relatedTarget)) setMenuOpen(false);
    });
    menu.addEventListener('click', event => {
      const item = event.target.closest('.ag-menu-item');
      if (!item) return;
      // 原按钮的回调可能打开工作台，先让它记录一个可见的焦点返回目标。
      plus.focus();
      setMenuOpen(false);
      const plugins = el('chat-academic-plugins');
      if (!plugins) return;
      plugins.open = item === academic && !plugins.open;
      if (plugins.open) plugins.querySelector('.ag-plugin-close')?.focus();
    }, true);
    document.addEventListener('click', event => {
      if (plus.contains(event.target) || menu.contains(event.target)) return;
      setMenuOpen(false);
      const plugins = el('chat-academic-plugins');
      if (plugins?.open && !plugins.contains(event.target)) plugins.open = false;
    }, true);
    wrap.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return;
      const plugins = el('chat-academic-plugins');
      if (!menu.hidden) setMenuOpen(false);
      else if (plugins?.open) plugins.open = false;
      else return;
      plus.focus();
      event.preventDefault();
      event.stopPropagation();
    });
  }
  window.ResearchShell={refresh,open,location,toast,toggleSidebar,isSidebarCollapsed};
  window.addEventListener('activity-changed',event=>location(event.detail.name));
  window.addEventListener('ra:project-changed',()=>{ if(el('shell-today')) paintToday(); });
  document.addEventListener('DOMContentLoaded',()=>{
    el('research-home')?.addEventListener('click',action);
    el('research-home')?.addEventListener('submit',todoSubmit);
    syncSidebar();
    el('shell-nav-toggle')?.addEventListener('click',toggleSidebar);
    el('sidebar-collapse-btn')?.addEventListener('click',toggleSidebar);
    narrowSidebar?.addEventListener?.('change',()=>{
      document.body.classList.remove('shell-nav-open');
      syncSidebar();
    });
    document.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
          event.key !== '\\' || !(event.metaKey || event.ctrlKey) || event.altKey) return;
      const modals = document.querySelectorAll('dialog[open], [aria-modal="true"], .mp-bg.open, .settings-bg.open, .onboarding-bg.open, .profile-modal-bg.open, #appearance-studio');
      if ([...modals].some(modal => modal.getClientRects().length && window.getComputedStyle(modal).visibility !== 'hidden')) return;
      event.preventDefault();
      if (!event.repeat) toggleSidebar();
    });
    setupWorkspaceMenu();
    setupAntigravityComposer();
    // 配置模块会写入全名；头像只显示首字，完整名称继续在其 title 内。
    const avatar=el('activity-profile');
    if(avatar && typeof MutationObserver==='function') {
      const syncAvatar=()=>{if(avatar.textContent.length>1)avatar.textContent=avatar.textContent.slice(0,1).toUpperCase();};
      new MutationObserver(syncAvatar).observe(avatar,{childList:true,characterData:true,subtree:true});syncAvatar();
    }
    window.Chat.setActivity(window.Chat.currentView || 'chat');
  });
})();
