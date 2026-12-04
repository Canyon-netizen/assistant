/* 对话导航与工作区概览；各数据源独立降级。 */
(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const state = {open:false, activity:'home', sessionId:null, title:'新对话', sessions:[]};
  let initialized = false, overviewRequest, conversationRequest;
  const key = 'ra_overview_open_v1';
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
    const names = {home:'今天',projects:'我的项目',history:'历史对话',reading:'文献与精读',papers:'知识库',skills:'技能与插件',files:'本地文件',discovery:'每日发现',ideas:'构思',studio:'工作台',workflows:'工作流',proactive:'主动助手'};
    if (el('workspace-breadcrumb')) el('workspace-breadcrumb').textContent = `${project?.name || project?.title || '科研工作区'} / ${state.activity === 'chat' ? state.title : names[state.activity] || '工作区'}`;
  }
  async function refreshConversations() {
    conversationRequest?.abort();
    const controller = conversationRequest = new AbortController();
    try {
      const data = await read('/api/chat/sessions?limit=30', controller.signal);
      if (controller.signal.aborted) return;
      state.sessions = Array.isArray(data) ? data : data.sessions || [];
      const current = state.sessions.find(row => row.id === state.sessionId);
      if (current) state.title = current.title || '新对话';
      const host = el('sidebar-conversations-list');
      if (!host) return;
      host.innerHTML = state.sessions.slice(0,15).map(row => `<div role="listitem" class="shell-conversation${row.id === state.sessionId ? ' is-active' : ''}"><button type="button" data-sid="${escapeHtml(row.id)}" ${row.id === state.sessionId ? 'aria-current="true"' : ''} title="${escapeHtml(row.title)}"><span>${escapeHtml(row.title || '新对话')}</span><time>${relative(row.updated_at || row.created_at)}</time></button><button type="button" class="shell-conversation-delete" data-sid="${escapeHtml(row.id)}" data-delete="true" aria-label="删除对话">×</button></div>`).join('') + '<button type="button" data-history="true" class="wo-item">查看全部历史</button>';
      updateBreadcrumb();
    } catch (error) {
      if (error.name !== 'AbortError' && el('sidebar-conversations-list')) el('sidebar-conversations-list').textContent = '暂时无法读取对话';
    }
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
    state.activity = document.body.dataset.activeView || 'home';
    el('sidebar-conversations-list')?.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.dataset.history) return window.setActivity?.('history');
      const id = button.dataset.sid;
      if (!id) return;
      if (button.dataset.delete) { event.stopPropagation(); window.Chat?.deleteSession?.(id); }
      else window.Chat?.loadSession?.(id);
    });
    el('workspace-overview')?.addEventListener('click', event => {
      const action = event.target.closest('[data-overview-action]')?.dataset.overviewAction;
      if (action === 'home') window.setActivity?.('home');
      if (action === 'approvals') window.SuperAgentConsole?.open?.();
      if (action === 'schedules') window.QuotaCommandCenter?.open?.({initialTab:'schedules'});
    });
    window.addEventListener('activity-changed', event => { state.activity = event.detail?.name || 'home'; updateBreadcrumb(); });
    window.addEventListener('ra:project-changed', updateBreadcrumb);
    window.addEventListener('ra:session-changed', event => { state.sessionId = event.detail?.sessionId ?? null; state.title = event.detail?.title || (state.sessionId ? state.title : '新对话'); updateBreadcrumb(); refreshConversations(); });
    updateBreadcrumb(); refreshConversations(); refresh();
  }
  window.WorkspaceOverview = {init,refresh,refreshConversations,toggle,setOpen,updateBreadcrumb,getState:() => ({...state,sessions:[...state.sessions]})};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',init,{once:true}); else init();
})();
