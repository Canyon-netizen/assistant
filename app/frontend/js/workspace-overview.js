/* 对话导航与工作区概览；各数据源独立降级。 */
(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const state = {open:false, activity:'home', sessionId:null, title:'新对话', sessions:[], convScope:'workspace'};
  let initialized = false, overviewRequest, conversationRequest;
  const key = 'ra_overview_open_v1';
  const scopeKey = 'ra_conv_scope_v1';
  async function read(url, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) throw Error(`HTTP ${response.status}`);
    return response.json();
  }
  function relative(value) {
    const parsed = typeof value === 'number' ? value * (value < 1e12 ? 1000 : 1) : Date.parse(value);
    const minutes = Math.max(0, Math.floor((Date.now() - parsed) / 60000));
    return !Number.isFinite(minutes) || minutes < 1 ? '刚刚' : minutes < 60 ? `${minutes}m` : minutes < 1440 ? `${Math.floor(minutes/60)}h` : `${Math.floor(minutes/1440)}d`;
  }
  function updateBreadcrumb() {
    const project = window.ProjectContext?.getActiveProject?.();
    const names = {home:'今天',projects:'我的项目',history:'全部历史对话',reading:'文献与精读',papers:'知识库',skills:'技能与插件',files:'本地文件',discovery:'每日发现',ideas:'构思',studio:'工作台',workflows:'工作流',proactive:'主动助手'};
    const node = el('workspace-breadcrumb');
    if (!node) return;
    if (state.activity === 'chat') {
      const pending = window.ProjectChat?.getPendingProject?.();
      if (pending?.title) {
        node.textContent = `${pending.title} / 新对话`;
        return;
      }
      const current = state.sessionId ? state.sessions.find(row => row.id === state.sessionId) : null;
      if (current) {
        if (current.project_id) {
          const allProjects = window.ProjectContext?.getProjects?.() || window.ProjectContext?.getActiveProjects?.() || [];
          const bound = allProjects.find(p => p.id === current.project_id);
          node.textContent = `${bound?.title || bound?.name || project?.name || project?.title || '科研工作区'} / ${state.title}`;
        } else {
          node.textContent = `独立对话 / ${state.title}`;
        }
        return;
      }
      node.textContent = `${project?.name || project?.title || '科研工作区'} / ${state.title}`;
      return;
    }
    if (state.activity === 'history') {
      node.textContent = `科研工作区 / ${names.history}`;
      return;
    }
    node.textContent = `${project?.name || project?.title || '科研工作区'} / ${names[state.activity] || '工作区'}`;
  }
  async function refreshConversations() {
    conversationRequest?.abort();
    const controller = conversationRequest = new AbortController();
    try {
      const data = await read('/api/chat/sessions?limit=100', controller.signal);
      if (controller.signal.aborted) return;
      state.sessions = Array.isArray(data) ? data : data.sessions || [];
      const totalCount = typeof data?.total === 'number' ? data.total : state.sessions.length;
      const current = state.sessions.find(row => row.id === state.sessionId);
      if (current) state.title = current.title || '新对话';
      window.ProjectContext?.setSessions?.(state.sessions, state.sessionId);
      if (typeof CustomEvent === 'function') window.dispatchEvent(new CustomEvent('ra:sessions-updated', {detail:{sessions:state.sessions, sessionId:state.sessionId}}));
      const allProjects = window.ProjectContext?.getProjects?.() || window.ProjectContext?.getActiveProjects?.() || [];
      const projectTitles = new Map(allProjects.map(p => [p.id, p.title || p.name || '']));
      const activeProject = window.ProjectContext?.getActiveProject?.();
      const sortRows = list => list.sort((a,b) => {
        const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
        if (pinDiff) return pinDiff;
        if (a.pinned && b.pinned) {
          const pt = String(b.pinned_at || '').localeCompare(String(a.pinned_at || ''));
          if (pt) return pt;
        }
        return new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0);
      });
      const activeList = state.sessions.filter(row => row && !row.archived);
      const archivedList = sortRows(state.sessions.filter(row => row && row.archived));
      const scope = state.convScope || 'workspace';
      let scopedRows = activeList;
      if (scope === 'current' && activeProject?.id) {
        scopedRows = activeList.filter(row => row.project_id === activeProject.id);
      } else if (scope === 'free') {
        scopedRows = activeList.filter(row => !row.project_id);
      }
      const rows = sortRows([...scopedRows]);
      const host = el('sidebar-conversations-list');
      if (!host) return;
      const archivedOpen = Boolean(host.querySelector?.('.shell-archived-convs')?.open);
      const moreLabel = totalCount > 0 ? `查看全部历史（${totalCount}）` : '查看全部历史';
      const scopeTabs = `<div class="shell-conv-scope" role="tablist" aria-label="对话范围">`
        + `<button type="button" class="shell-conv-scope-btn${scope === 'workspace' ? ' is-active' : ''}" data-conv-scope="workspace">工作区</button>`
        + (activeProject?.id ? `<button type="button" class="shell-conv-scope-btn${scope === 'current' ? ' is-active' : ''}" data-conv-scope="current" title="${escapeHtml(activeProject.title || '当前项目')}">当前项目</button>` : '')
        + `<button type="button" class="shell-conv-scope-btn${scope === 'free' ? ' is-active' : ''}" data-conv-scope="free">独立</button>`
        + `</div>`;
      const renderRow = (row, isArchived) => {
        const isPinned = Boolean(row.pinned);
        const projTitle = row.project_id ? (projectTitles.get(row.project_id) || '') : '';
        const tag = projTitle ? `<span class="shell-conv-proj-tag" title="${escapeHtml(projTitle)}">${escapeHtml(projTitle)}</span>` : '';
        return `<div role="listitem" class="shell-conversation${row.id === state.sessionId ? ' is-active' : ''}${isPinned ? ' is-pinned' : ''}${isArchived ? ' is-archived' : ''}"><button type="button" data-sid="${escapeHtml(row.id)}" ${row.id === state.sessionId ? 'aria-current="true"' : ''} title="${escapeHtml(row.title)}">${isPinned && !isArchived ? '<span class="shell-pin-mark" aria-hidden="true">📌</span>' : ''}<span>${escapeHtml(row.title || '新对话')}${tag}</span><time>${relative(row.updated_at || row.created_at)}</time></button>${isArchived ? '' : `<button type="button" class="shell-conversation-pin${isPinned ? ' is-pinned' : ''}" data-pin="true" data-pinned="${isPinned}" data-sid="${escapeHtml(row.id)}" title="${isPinned ? '取消置顶' : '置顶对话'}" aria-label="${isPinned ? '取消置顶' : '置顶对话'}">📌</button>`}<button type="button" class="shell-conversation-archive" data-archive="true" data-archived="${isArchived}" data-sid="${escapeHtml(row.id)}" title="${isArchived ? '取消归档（恢复对话）' : '归档对话'}" aria-label="${isArchived ? '取消归档对话' : '归档对话'}">${isArchived ? '↶' : '📦'}</button>${isArchived ? '' : `<button type="button" class="shell-conversation-assign" data-assign="true" data-sid="${escapeHtml(row.id)}" title="归类到项目" aria-label="归类到项目">↗</button>`}<button type="button" class="shell-conversation-delete" data-sid="${escapeHtml(row.id)}" data-delete="true" aria-label="删除对话">×</button></div>`;
      };
      const emptyText = scope === 'current'
        ? '当前项目暂无活跃对话'
        : scope === 'free'
          ? '暂无独立对话'
          : '当前工作区暂无活跃对话';
      const archivedSection = archivedList.length
        ? `<details class="shell-archived-convs"${archivedOpen ? ' open' : ''}><summary>📦 已归档对话 (${archivedList.length})</summary>${archivedList.slice(0, 12).map(row => renderRow(row, true)).join('')}</details>`
        : '';
      host.innerHTML = scopeTabs
        + (!rows.length ? `<p class="shell-conv-empty">${emptyText}</p>` : '')
        + rows.slice(0, 10).map(row => renderRow(row, false)).join('')
        + archivedSection
        + `<button type="button" data-history="true" class="wo-item">${moreLabel}</button>`;
      updateBreadcrumb();
    } catch (error) {
      if (error.name !== 'AbortError' && el('sidebar-conversations-list')) el('sidebar-conversations-list').textContent = '暂时无法读取对话';
    }
  }
  const toast = message => window.ResearchShell?.toast?.(message);
  async function write(url, method, body) {
    const response = await fetch(url, {method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok || data.status === 'error') throw Error(typeof data.detail === 'string' ? data.detail : `HTTP ${response.status}`);
    return data;
  }
  async function assignSessionToProject(sessionId, projectId) {
    try {
      await write('/api/chat/sessions/' + encodeURIComponent(sessionId) + '/project', 'PATCH', {project_id:projectId || ''});
      await refreshConversations();
      const project = window.ProjectContext?.getActiveProjects?.().find(p => p.id === projectId);
      toast(projectId ? '已归入项目「' + (project?.title || projectId) + '」' : '已移回独立对话');
    } catch (error) { toast('调整对话归属失败：' + error.message); }
  }
  let closePicker;
  function openAssignPicker(sessionId, currentProjectId = '', anchorEl = null) {
    closePicker?.();
    if (typeof document.createElement !== 'function' || !document.body?.appendChild) return;
    const menu = document.createElement('div'), select = document.createElement('select');
    if (!select?.addEventListener || !menu?.appendChild) return;
    menu.className = 'shell-assign-popover';
    select.setAttribute('aria-label', '调整归属项目');
    const choices = [{id:'', title:'移出项目（独立对话）'}, ...(window.ProjectContext?.getActiveProjects?.() || [])];
    for (const project of choices) {
      const option = document.createElement('option'); option.value = project.id; option.textContent = project.title;
      select.appendChild(option);
    }
    select.value = currentProjectId;
    menu.appendChild(select); document.body.appendChild(menu);
    const rect = anchorEl?.getBoundingClientRect?.();
    if (rect) { menu.style.left = Math.max(0, Math.min(rect.left, window.innerWidth - 240)) + 'px'; menu.style.top = Math.max(0, Math.min(rect.bottom, window.innerHeight - 80)) + 'px'; }
    const outside = event => { if (!menu.contains(event.target) && !anchorEl?.contains?.(event.target)) close(); };
    const keydown = event => { if (event.key === 'Escape') close(); };
    function close() { menu.remove(); document.removeEventListener?.('click', outside); document.removeEventListener?.('keydown', keydown); closePicker = null; anchorEl?.focus?.(); }
    closePicker = close;
    select.addEventListener('change', () => { const value = select.value; close(); assignSessionToProject(sessionId, value); });
    document.addEventListener('click', outside); document.addEventListener('keydown', keydown);
    select.focus?.();
  }
  async function pinSession(sessionId, pinned) {
    try {
      await write('/api/chat/sessions/' + encodeURIComponent(sessionId) + '/pin', 'PATCH', {pinned: Boolean(pinned)});
      await refreshConversations();
      toast(pinned ? '已置顶对话' : '已取消置顶');
    } catch (error) { toast('置顶对话失败：' + error.message); }
  }
  async function archiveSession(sessionId, archived) {
    try {
      await write('/api/chat/sessions/' + encodeURIComponent(sessionId) + '/archive', 'PATCH', {archived: Boolean(archived)});
      await refreshConversations();
      toast(archived ? '已归档对话（可在「已归档对话」中随时恢复）' : '已恢复对话到工作区');
    } catch (error) { toast((archived ? '归档' : '恢复') + '对话失败：' + error.message); }
  }
  function setConvScope(scope) {
    if (!['workspace', 'current', 'free'].includes(scope)) return;
    state.convScope = scope;
    try { localStorage.setItem(scopeKey, scope); } catch {}
    refreshConversations();
  }
  let classifying = false;
  async function autoClassifyConversations() {
    if (el('history-classify-preview') && typeof window.Chat?.openHistoryManager === 'function') {
      return window.Chat.openHistoryManager({ autoClassify: true });
    }
    if (classifying) return;
    classifying = true;
    try {
      const preview = await write('/api/chat/sessions/auto-classify', 'POST', {dry_run:true});
      const count = preview.classified_count || 0;
      if (!count) { toast('未发现可自动归类的新对话（可点单条对话的文件夹图标手动指定项目）'); return; }
      const rows = preview.classified || preview.classifications || preview.assignments || preview.results || [];
      const lines = rows.slice(0,8).map(row => `${row.session_title || row.title || row.session_id} → ${row.project_title || row.project_name || row.project_id}`);
      if (!window.confirm?.('将按以下预览归类对话：\n' + lines.join('\n') + (count > 8 ? `\n…等共 ${count} 条` : `\n共 ${count} 条`) + '\n确认执行？')) return;
      const result = await write('/api/chat/sessions/auto-classify', 'POST', {dry_run:false});
      await refreshConversations(); toast(`已自动归类 ${result.classified_count || 0} 条对话到对应项目`);
    } catch (error) { toast('自动归类失败：' + error.message); }
    finally { classifying = false; }
  }
  function setOpen(open) {
    state.open = !!open;
    document.body.classList.toggle('overview-collapsed', !state.open);
    if (el('workspace-overview')) el('workspace-overview').hidden = !state.open;
    el('workspace-overview-toggle')?.setAttribute('aria-expanded', String(state.open));
    try { localStorage.setItem(key, String(state.open)); } catch {}
  }
  function toggle(open) { setOpen(typeof open === 'boolean' ? open : !state.open); }
  function item(title, action, subtitle='') {
    return `<button type="button" class="wo-item" data-overview-action="${action}"><span>${escapeHtml(title)}${subtitle ? `<small>${escapeHtml(subtitle)}</small>` : ''}</span></button>`;
  }
  async function refresh() {
    overviewRequest?.abort();
    const controller = overviewRequest = new AbortController();
    let todos = [], approvals = [], approvalCount = 0, todoError = false, approvalError = false;
    function renderTodos() {
      if (controller.signal.aborted) return;
      if (el('overview-todos-count')) el('overview-todos-count').textContent = String(todos.length + approvalCount);
      if (el('overview-todos-list')) el('overview-todos-list').innerHTML = todos.slice(0,4).map(t => item(t.title,'home')).join('') + approvals.slice(0,2).map(t => item(t.title || t.summary || '待审批事项','approvals')).join('') + (approvalCount && !approvals.length ? item(`${approvalCount} 项待审批`,'approvals') : '') + (todoError || approvalError ? '<p>部分事项暂时无法读取</p>' : !todos.length && !approvalCount ? '<p>暂无待处理事项</p>' : '');
    }
    await Promise.all([
      (async () => { try { const d = await read('/api/daily-todos',controller.signal); todos = (d.today_todos || []).filter(t => !['completed','done','cancelled'].includes(t.task_status || t.status) && !t.completed); } catch { todoError = true; } renderTodos(); })(),
      (async () => { try { const d = await read('/api/superagent/overview',controller.signal); approvalCount = Number(d.pending_approval_count) || 0; if (approvalCount) { const a = await read('/api/superagent/approvals?status=pending&limit=2',controller.signal); approvals = a.approvals || []; } } catch { approvalError = true; } renderTodos(); })(),
      (async () => { try { const d = await read('/api/scheduled-tasks',controller.signal); const jobs = (d.jobs || d.tasks || []).filter(t => t.enabled); if (controller.signal.aborted) return; if (el('overview-bg-count')) el('overview-bg-count').textContent = String(jobs.length); if (el('overview-bg-list')) el('overview-bg-list').innerHTML = jobs.slice(0,4).map(t => item(t.name || t.title || '定时任务','schedules', t.schedule_summary || t.cron || (t.interval_minutes ? `每 ${t.interval_minutes} 分钟` : t.schedule_kind || '定时执行'))).join('') || '<p>暂无已启用定时任务</p>'; } catch { if (!controller.signal.aborted && el('overview-bg-list')) el('overview-bg-list').textContent = '暂时无法读取后台任务'; } })()
    ]);
  }
  function init() {
    if (initialized) return;
    initialized = true;
    let stored; try { stored = localStorage.getItem(key); } catch {}
    setOpen(stored === 'true' || stored === 'false' ? stored === 'true' : window.innerWidth >= 1024);
    try {
      const savedScope = localStorage.getItem(scopeKey);
      if (['workspace', 'current', 'free'].includes(savedScope)) state.convScope = savedScope;
    } catch {}
    state.activity = document.body.dataset.activeView || 'home';
    el('sidebar-conversations-list')?.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.dataset.convScope) return setConvScope(button.dataset.convScope);
      if (button.dataset.history) return window.Chat?.openHistoryManager ? window.Chat.openHistoryManager() : window.setActivity?.('history');
      const id = button.dataset.sid;
      if (!id) return;
      if (button.dataset.pin) { event.stopPropagation(); return pinSession(id, button.dataset.pinned !== 'true'); }
      if (button.dataset.archive) { event.stopPropagation(); return archiveSession(id, button.dataset.archived !== 'true'); }
      if (button.dataset.assign) return openAssignPicker(id, state.sessions.find(s => s.id === id)?.project_id || '', button);
      if (button.dataset.delete) { event.stopPropagation(); window.Chat?.deleteSession?.(id); }
      else { window.ProjectChat?.clearPending?.(); window.setActivity?.('chat'); window.Chat?.loadSession?.(id); }
    });
    el('workspace-overview')?.addEventListener('click', event => {
      const action = event.target.closest('[data-overview-action]')?.dataset.overviewAction;
      if (action === 'home') window.setActivity?.('home');
      if (action === 'approvals') window.SuperAgentConsole?.open?.();
      if (action === 'schedules') window.QuotaCommandCenter?.open?.({initialTab:'schedules'});
    });
    window.addEventListener('activity-changed', event => { state.activity = event.detail?.name || 'home'; updateBreadcrumb(); });
    window.addEventListener('ra:project-changed', () => { updateBreadcrumb(); refreshConversations(); });
    window.addEventListener('ra:projects-updated', refreshConversations);
    window.addEventListener('ra:session-changed', event => { state.sessionId = event.detail?.sessionId ?? null; state.title = event.detail?.title || (state.sessionId ? state.title : '新对话'); updateBreadcrumb(); refreshConversations(); });
    updateBreadcrumb(); refreshConversations(); refresh();
  }
  window.WorkspaceOverview = {assignSessionToProject,pinSession,archiveSession,setConvScope,openAssignPicker,promptAssignSession:openAssignPicker,autoClassifyConversations,init,refresh,refreshConversations,toggle,setOpen,updateBreadcrumb,getState:() => ({...state,sessions:[...state.sessions]})};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',init,{once:true}); else init();
})();
