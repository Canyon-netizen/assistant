/* 对话导航与工作区概览；各数据源独立降级。 */
(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const state = {open:false, activity:'chat', sessionId:null, title:'新对话', sessions:[]};
  let initialized = false, overviewRequest, conversationRequest;
  const key = 'ra_overview_open_v2';
  const widthKey = 'ra_overview_width_v1';
  const DEFAULT_OVERVIEW_WIDTH = 340;
  const MIN_OVERVIEW_WIDTH = 280;
  const MAX_OVERVIEW_WIDTH = 640;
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
    const names = {home:'今天',projects:'我的项目',history:'对话历史',reading:'文献与精读',papers:'知识库',skills:'能力中心',files:'本地文件',discovery:'每日发现',ideas:'构思',studio:'工作台',workflows:'工作流',proactive:'主动助手',brainstorm:'思维风暴'};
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
          const bound = allProjects.find(p => p.id === current.project_id) || (project?.id === current.project_id ? project : null);
          const projectTitle = bound?.title || bound?.name;
          node.textContent = projectTitle ? projectTitle + ' / ' + state.title : state.title;
        } else node.textContent = state.title;
        return;
      }
      node.textContent = state.title;
      return;
    }
    const projectName = project?.name || project?.title;
    const title = names[state.activity] || '工作区';
    node.textContent = projectName && ['reading','ideas','studio','workflows'].includes(state.activity)
      ? `${projectName} / ${title}` : title;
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
      const activeProjects = window.ProjectContext?.getActiveProjects?.() || [];
      const activeIds = new Set(activeProjects.map(p => p.id));
      const allProjects = window.ProjectContext?.getProjects?.() || activeProjects;
      const projectTitles = new Map(allProjects.map(p => [p.id, p.title || p.name || '']));
      const sortRows = list => list.sort((a,b) => {
        const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
        if (pinDiff) return pinDiff;
        if (a.pinned && b.pinned) {
          const pt = String(b.pinned_at || '').localeCompare(String(a.pinned_at || ''));
          if (pt) return pt;
        }
        return new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0);
      });
      // 项目对话只放在上方对应项目下；下方「对话」只在存在未归属项目的独立对话时才展示词条，零空占位噪音
      const rows = sortRows(
        state.sessions.filter(row => row && !row.archived && (!row.project_id || !activeIds.has(row.project_id)))
      );
      const host = el('sidebar-conversations-list');
      if (!host) return;
      const section = host.closest?.('.shell-conversations-section');
      const sectionHead = section?.querySelector?.('.shell-conversations-head');
      const setEmptyClass = (node, empty) => {
        if (!node) return;
        if (node.classList?.add && node.classList?.remove) {
          if (empty) node.classList.add('is-section-empty');
          else node.classList.remove('is-section-empty');
        }
      };
      setEmptyClass(sectionHead, rows.length === 0);
      setEmptyClass(section, rows.length === 0);
      const renderRow = row => {
        const isPinned = Boolean(row.pinned);
        const isAr = row.origin === 'autoresearch' || row.autoresearch;
        const rawTitle = String(row.title || '新对话');
        const cleanTitle = (isAr ? rawTitle.replace(/^\[AutoResearch\]\s*/i, '') : rawTitle) || rawTitle;
        return `<div role="listitem" class="shell-conversation${row.id === state.sessionId ? ' is-active' : ''}${isPinned ? ' is-pinned' : ''}"><button type="button" data-sid="${escapeHtml(row.id)}" ${row.id === state.sessionId ? 'aria-current="true"' : ''} title="${escapeHtml(rawTitle)}">${isPinned ? '<span class="shell-pin-mark" aria-hidden="true">📌</span>' : ''}${isAr ? '<span class="shell-autoresearch-badge" title="AutoResearch 自动研究">AR</span>' : ''}<span>${escapeHtml(cleanTitle)}</span><time>${relative(row.updated_at || row.created_at)}</time></button><div class="shell-conv-actions"><button type="button" class="shell-conversation-pin${isPinned ? ' is-pinned' : ''}" data-pin="true" data-pinned="${isPinned}" data-sid="${escapeHtml(row.id)}" title="${isPinned ? '取消置顶' : '置顶对话'}" aria-label="${isPinned ? '取消置顶' : '置顶对话'}">📌</button><button type="button" class="shell-conversation-archive" data-archive="true" data-archived="false" data-sid="${escapeHtml(row.id)}" title="归档对话" aria-label="归档对话">📦</button><button type="button" class="shell-conversation-assign" data-assign="true" data-sid="${escapeHtml(row.id)}" title="归类到项目" aria-label="归类到项目">↗</button><button type="button" class="shell-conversation-delete" data-sid="${escapeHtml(row.id)}" data-delete="true" aria-label="删除对话">×</button></div></div>`;
      };
      host.innerHTML = rows.slice(0, 6).map(renderRow).join('');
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
  let archiveToastTimer = null;
  function openArchivedConversations() {
    if (typeof window.closeSettings === 'function') window.closeSettings();
    if (window.Chat?.openHistoryManager) {
      return window.Chat.openHistoryManager({ archivedOnly: true });
    }
    return window.setActivity?.('history');
  }
  function hideArchiveToast() {
    if (archiveToastTimer) { clearTimeout(archiveToastTimer); archiveToastTimer = null; }
    const existing = el('v2-archive-toast');
    if (existing) existing.remove?.();
  }
  function showArchiveToast(sessionId) {
    hideArchiveToast();
    if (typeof document.createElement !== 'function' || !document.body?.appendChild) return null;
    const card = document.createElement('div');
    card.id = 'v2-archive-toast';
    card.className = 'v2-archive-toast';
    card.setAttribute('role', 'status');
    card.setAttribute('aria-live', 'polite');
    const iconSvg = '<svg class="v2-archive-inline-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M7 12h10M10 17h4"/></svg>';
    card.innerHTML = `
      <div class="v2-archive-toast-head">
        <strong>对话已归档</strong>
        <button type="button" class="v2-archive-toast-close" data-archive-toast-act="close" aria-label="关闭提示">×</button>
      </div>
      <p class="v2-archive-toast-body">可在侧栏「我的项目」右侧 ${iconSvg} 按钮或「设置 → 通用 → 已归档对话」中随时查看与恢复。</p>
      <div class="v2-archive-toast-actions">
        <button type="button" class="v2-archive-toast-undo" data-archive-toast-act="undo">撤销</button>
        <button type="button" class="v2-archive-toast-view" data-archive-toast-act="view">查看已归档</button>
      </div>
    `;
    card.addEventListener('click', event => {
      const btn = event.target?.closest?.('[data-archive-toast-act]');
      if (!btn) return;
      const act = btn.dataset.archiveToastAct;
      hideArchiveToast();
      if (act === 'undo') archiveSession(sessionId, false);
      else if (act === 'view') openArchivedConversations();
    });
    card.addEventListener('mouseenter', () => {
      if (archiveToastTimer) { clearTimeout(archiveToastTimer); archiveToastTimer = null; }
    });
    card.addEventListener('mouseleave', () => {
      archiveToastTimer = setTimeout(hideArchiveToast, 5000);
    });
    document.body.appendChild(card);
    archiveToastTimer = setTimeout(hideArchiveToast, 8000);
    return card;
  }
  function mountArchivedEntries() {
    if (typeof document.createElement !== 'function') return;
    // 保留设置搜索里的归档入口，主界面入口位于「更多」。
    const tabGeneral = el('tab-general');
    if (tabGeneral && !el('settings-archived-convs-row')) {
      const row = document.createElement('div');
      row.id = 'settings-archived-convs-row';
      row.className = 'setting-row settings-onboarding-row';
      row.dataset.keywords = '归档 对话 历史 恢复 archived conversations history';
      row.innerHTML = `
        <div>
          <strong>已归档对话与全部历史</strong>
          <p>查看已从侧栏隐藏的历史对话，支持搜索与一键恢复</p>
        </div>
        <button type="button" class="shell-button" data-open-archived="true">查看已归档对话</button>
      `;
      row.addEventListener('click', event => {
        if (event.target?.closest?.('[data-open-archived]')) openArchivedConversations();
      });
      tabGeneral.appendChild(row);
    }
  }
  async function archiveSession(sessionId, archived) {
    try {
      await write('/api/chat/sessions/' + encodeURIComponent(sessionId) + '/archive', 'PATCH', {archived: Boolean(archived)});
      await refreshConversations();
      if (archived) {
        showArchiveToast(sessionId);
      } else {
        hideArchiveToast();
        toast('已恢复对话');
      }
    } catch (error) { toast((archived ? '归档' : '恢复') + '对话失败：' + error.message); }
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
    const wasOpen = state.open;
    state.open = !!open;
    document.body.classList.toggle('overview-collapsed', !state.open);
    if (el('workspace-overview')) el('workspace-overview').hidden = !state.open;
    el('workspace-overview-toggle')?.setAttribute('aria-expanded', String(state.open));
    try { localStorage.setItem(key, String(state.open)); } catch {}
    if (state.open && !wasOpen) {
      refresh();
      window.DshInspector?.onDrawerOpen?.();
    }
    if (!state.open) overviewRequest?.abort();
  }
  function toggle(open = !state.open) {
    const overview = el('workspace-overview');
    const focusInPanel = overview?.contains?.(document.activeElement);
    if (open && window.CopilotDrawer?.isOpen?.()) window.CopilotDrawer.close();
    if (open && window.matchMedia?.('(max-width: 768px)')?.matches
        && window.ResearchShell?.isSidebarCollapsed?.() === false) {
      window.ResearchShell.toggleSidebar();
    }
    setOpen(open);
    if (open) overview?.focus?.();
    else if (focusInPanel) el('workspace-overview-toggle')?.focus?.();
  }
  function openDiagnostics() {
    toggle(true);
    window.DshInspector?.setTab?.('overview');
    const diagnostics = el('workspace-diagnostics');
    if (!diagnostics) return;
    diagnostics.open = true;
    diagnostics.querySelector('summary')?.focus?.();
  }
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
  function applyOverviewWidth(width, persist = false) {
    const clamped = Math.max(MIN_OVERVIEW_WIDTH, Math.min(MAX_OVERVIEW_WIDTH, Math.round(Number(width) || DEFAULT_OVERVIEW_WIDTH)));
    document.documentElement?.style?.setProperty?.('--overview-width', `${clamped}px`);
    if (persist) {
      try { localStorage.setItem(widthKey, String(clamped)); } catch {}
    }
    return clamped;
  }
  function setupResizeHandle() {
    const overview = el('workspace-overview');
    if (!overview || typeof document.createElement !== 'function' || typeof overview.querySelector !== 'function') return;
    if (overview.querySelector('.wo-resize-handle')) return;
    const handle = document.createElement('div');
    handle.className = 'wo-resize-handle';
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', 'vertical');
    handle.setAttribute('aria-label', '调整预览栏宽度');
    handle.setAttribute('title', '拖动调整宽度（双击还原）');
    overview.insertBefore ? overview.insertBefore(handle, overview.firstChild || null) : overview.appendChild?.(handle);
    handle.addEventListener?.('dblclick', () => applyOverviewWidth(DEFAULT_OVERVIEW_WIDTH, true));
    handle.addEventListener?.('pointerdown', event => {
      if ((window.innerWidth || 1200) <= 1024) return;
      event.preventDefault?.();
      handle.classList?.add?.('is-resizing');
      const onMove = moveEvent => {
        const nextWidth = (window.innerWidth || 1200) - moveEvent.clientX;
        applyOverviewWidth(nextWidth, false);
      };
      const onUp = upEvent => {
        handle.classList?.remove?.('is-resizing');
        window.removeEventListener?.('pointermove', onMove);
        window.removeEventListener?.('pointerup', onUp);
        const finalWidth = (window.innerWidth || 1200) - upEvent.clientX;
        applyOverviewWidth(finalWidth, true);
      };
      window.addEventListener?.('pointermove', onMove);
      window.addEventListener?.('pointerup', onUp);
    });
  }
  function init() {
    if (initialized) return;
    initialized = true;
    try {
      const savedWidth = Number(localStorage.getItem(widthKey));
      if (savedWidth >= MIN_OVERVIEW_WIDTH && savedWidth <= MAX_OVERVIEW_WIDTH) {
        applyOverviewWidth(savedWidth, false);
      }
    } catch {}
    setupResizeHandle();
    let stored; try { stored = localStorage.getItem(key); } catch {}
    setOpen(stored === 'true');
    state.activity = document.body.dataset.activeView || window.Chat?.currentView || 'chat';
    document.addEventListener?.('keydown', event => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.key !== '.') return;
      if (document.querySelector?.('#settings-modal.open, .settings-bg.open, .onboarding-bg.open, .profile-modal-bg.open')) return;
      event.preventDefault?.();
      toggle();
    });
    el('main')?.addEventListener?.('click', event => {
      if (!state.open || (window.innerWidth || 1200) > 1024) return;
      if (event.target?.closest?.('#workspace-overview-toggle')) return;
      toggle(false);
    });
    el('sidebar-conversations-list')?.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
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
    el('workspace-overview')?.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return;
      event.preventDefault();
      toggle(false);
    });
    window.addEventListener('activity-changed', event => { state.activity = event.detail?.name || 'chat'; updateBreadcrumb(); });
    window.addEventListener('ra:project-changed', () => { updateBreadcrumb(); refreshConversations(); });
    window.addEventListener('ra:projects-updated', refreshConversations);
    window.addEventListener('ra:session-changed', event => { state.sessionId = event.detail?.sessionId ?? null; state.title = event.detail?.title || (state.sessionId ? state.title : '新对话'); updateBreadcrumb(); refreshConversations(); });
    document.addEventListener?.('ra:assembled', () => mountArchivedEntries());
    mountArchivedEntries();
    updateBreadcrumb(); refreshConversations();
  }
  window.WorkspaceOverview = {assignSessionToProject,pinSession,archiveSession,openArchivedConversations,showArchiveToast,hideArchiveToast,openAssignPicker,promptAssignSession:openAssignPicker,autoClassifyConversations,init,refresh,refreshConversations,toggle,setOpen,openDiagnostics,updateBreadcrumb,getState:() => ({...state,sessions:[...state.sessions]})};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',init,{once:true}); else init();
})();
