(function () {
  'use strict';

  const PHASES = Object.freeze([
    { id: 'overview', label: '概览与计划', short: '概览', view: 'projects' },
    { id: 'reading', label: '资料与精读', short: '精读', view: 'reading' },
    { id: 'ideas', label: '构思与推演', short: '构思', view: 'ideas' },
    { id: 'experiments', label: '代码与执行', short: '执行', view: 'studio:code' },
    { id: 'writing', label: '创作与交付', short: '创作', view: 'studio:paper' },
    { id: 'reports', label: '汇报与演示', short: '汇报', view: 'reports' },
  ].map(phase => Object.freeze(phase)));
  const STAGES = {
    literature: '调研', idea: '构思', idea_review: '评审', design: '设计',
    experiment: '实验', writing: '写作', submission: '投稿',
    paper_review: '审稿', rebuttal: 'Rebuttal', framing: '立项',
  };
  const STORAGE_KEY = 'ra_active_project_v1';
  const EXPANDED_KEY = 'ra_expanded_projects_v1';
  const ENDPOINT = '/api/research-projects?include_archived=true';
  const PROJECT_API = '/api/research-projects';
  const subscribers = new Set();
  const boundTrees = new WeakSet();
  const escapeHtml = value => value.replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const validId = id => typeof id === 'string' && id.length === 32 && /^[0-9a-f]+$/i.test(id);
  const validProject = project => project && validId(project.id) &&
    typeof project.title === 'string' && typeof project.stage === 'string' &&
    (project.status === 'active' || project.status === 'archived');

  function readStorage(key) {
    try { return window.localStorage.getItem(key); } catch (_) { return null; }
  }

  function writeStorage(key, value) {
    try { window.localStorage.setItem(key, value); } catch (_) { /* 本次会话仍可使用。 */ }
  }

  function readExpanded() {
    try {
      const ids = JSON.parse(readStorage(EXPANDED_KEY));
      if (Array.isArray(ids)) return new Set(ids.filter(validId));
    } catch (_) { /* 损坏的记录使用默认展开状态。 */ }
    return null;
  }

  const storedId = readStorage(STORAGE_KEY);
  const storedExpanded = readExpanded();
  let activeProjectId = validId(storedId) ? storedId : '';
  let expanded = storedExpanded || new Set();
  let userToggledExpand = Boolean(storedExpanded);
  let activePhase = 'overview';
  let highlightedPhase = activePhase;
  let projects = [];
  let sessions = [], activeSessionId = null;
  function setSessions(list, currentSessionId) {
    sessions = Array.isArray(list) ? list.filter(Boolean) : [];
    activeSessionId = currentSessionId ?? null;
    if (!userToggledExpand) {
      for (const row of sessions) {
        if (row.project_id && !row.archived && validId(row.project_id)) {
          expanded.add(row.project_id);
        }
      }
    }
    render();
  }
  function relative(value) {
    const stamp = typeof value === "number" ? value * (value < 1e12 ? 1000 : 1) : Date.parse(value);
    const m = Math.max(0, Math.floor((Date.now() - stamp) / 60000));
    return !Number.isFinite(m) || m < 1 ? "刚刚" : m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m/60)}h` : `${Math.floor(m/1440)}d`;
  }
  let initialized = false;
  let loaded = false;
  let failed = false;
  let pending = null;
  let newProjectModal = null;

  const getProjects = () => projects.slice();
  const getActiveProjects = () => projects.filter(project => project.status === 'active');
  const getArchivedProjects = () => projects.filter(project => project.status === 'archived');
  const getActiveProject = () => projects.find(project => project.id === activeProjectId);

  function persistExpanded() {
    writeStorage(EXPANDED_KEY, JSON.stringify([...expanded]));
  }

  function projectSessions(projectId) {
    return sessions
      .filter(row => row.project_id === projectId && !row.archived)
      .sort((a, b) => {
        const pinDiff = (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0);
        if (pinDiff) return pinDiff;
        if (a.pinned && b.pinned) {
          const pt = String(b.pinned_at || '').localeCompare(String(a.pinned_at || ''));
          if (pt) return pt;
        }
        return new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0);
      });
  }

  function projectNode(project) {
    const { id, stage } = project;
    const pinned = Boolean(project.pinned);
    const title = escapeHtml(project.title);
    const tooltip = typeof project.workspace_dir === 'string' && project.workspace_dir
      ? escapeHtml(`${project.title} — ${project.workspace_dir}`) : title;
    const isExpanded = expanded.has(id);
    const isActive = id === activeProjectId;
    const stageLabel = Object.prototype.hasOwnProperty.call(STAGES, stage) ? STAGES[stage] : stage;
    const rows = projectSessions(id);
    const visibleLimit = 6;
    const folderIcon = '<svg class="shell-folder-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6.5A2.5 2.5 0 0 1 5.5 4H10l2 2h6.5A2.5 2.5 0 0 1 21 8.5v9A2.5 2.5 0 0 1 18.5 20h-13A2.5 2.5 0 0 1 3 17.5z"/></svg>';
    const conversations = rows.slice(0, visibleLimit).map(row => {
      const sid = escapeHtml(String(row.id));
      const isPinned = Boolean(row.pinned);
      return `<div class="shell-conversation shell-project-conv${row.id === activeSessionId ? ' is-active' : ''}${isPinned ? ' is-pinned' : ''}"><button type="button" data-pc-action="open-session" data-session-id="${sid}" data-project-id="${id}">${isPinned ? '<span class="shell-pin-mark" aria-hidden="true">📌</span>' : ''}<span>${escapeHtml(String(row.title || '新对话'))}</span><time>${relative(row.updated_at || row.created_at)}</time></button><div class="shell-conv-actions"><button type="button" class="shell-conversation-pin${isPinned ? ' is-pinned' : ''}" data-pc-action="pin-session" data-session-id="${sid}" data-pinned="${isPinned}" title="${isPinned ? '取消置顶对话' : '置顶对话'}" aria-label="${isPinned ? '取消置顶对话' : '置顶对话'}">📌</button><button type="button" class="shell-conversation-archive" data-pc-action="archive-session" data-session-id="${sid}" title="归档对话" aria-label="归档对话">📦</button><button type="button" class="shell-conversation-assign" data-pc-action="move-session" data-session-id="${sid}" data-project-id="${id}" title="调整归属项目 / 移出项目" aria-label="调整归属项目 / 移出项目">↗</button><button type="button" class="shell-conversation-delete" data-pc-action="delete-session" data-session-id="${sid}" aria-label="删除对话">×</button></div></div>`;
    }).join('') + (rows.length > visibleLimit ? `<button type="button" class="shell-project-more" data-pc-action="project-history" data-project-id="${id}">查看本项目全部 ${rows.length} 条 →</button>` : '') || `<button type="button" class="shell-project-empty-chat" data-pc-action="new-chat" data-project-id="${id}">＋ 在此项目下开始对话</button>`;
    return `<div class="shell-project-node${pinned ? ' is-pinned' : ''}" role="none" data-project-id="${id}" data-expanded="${isExpanded}" data-active-project="${isActive}" data-pinned="${pinned}">
      <div class="shell-project-row-head" role="none">
        <button type="button" class="shell-project-caret" data-pc-action="toggle" data-project-id="${id}" aria-label="${isExpanded ? '折叠' : '展开'}项目：${title}" aria-controls="pc-conversations-${id}" aria-expanded="${isExpanded}">${isExpanded ? '▾' : '▸'}</button>
        <button type="button" class="shell-project-trigger" role="treeitem" data-pc-action="select" data-project-id="${id}" aria-expanded="${isExpanded}" aria-selected="${isActive}" aria-owns="pc-conversations-${id}" title="${tooltip}" style="min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis">
          ${folderIcon}${pinned ? '<span class="shell-pin-mark" aria-hidden="true" title="已置顶">📌</span>' : ''}<span class="shell-project-name">${title}</span><span class="shell-stage-pill">${escapeHtml(stageLabel)}</span>
        </button>
        <div class="shell-project-row-actions"><button type="button" class="shell-project-inline-btn shell-project-pin-btn${pinned ? ' is-pinned' : ''}" data-pc-action="toggle-pin" data-project-id="${id}" aria-pressed="${pinned}" title="${pinned ? '取消置顶项目' : '置顶项目'}" aria-label="${pinned ? '取消置顶项目' : '置顶项目'}">📌</button><button type="button" class="shell-project-inline-btn" data-pc-action="new-chat" data-project-id="${id}" title="在该项目下新建对话" aria-label="在该项目下新建对话">+</button><button type="button" class="shell-project-inline-btn" data-pc-action="open-workbench" data-project-id="${id}" title="打开项目概览与计划" aria-label="打开项目概览与计划">⋯</button></div>
      </div>
      <div class="shell-project-conversations" id="pc-conversations-${id}" role="group"${isExpanded ? '' : ' hidden'}>${conversations}</div>
    </div>`;
  }

  function render() {
    const tree = document.getElementById('sidebar-projects-tree');
    if (!tree) return;
    if (!boundTrees.has(tree)) {
      tree.addEventListener('click', onClick);
      tree.addEventListener('keydown', onKeyDown);
      boundTrees.add(tree);
    }
    const focused = document.activeElement;
    const focusedAction = tree.contains(focused) ? focused.dataset : null;
    const archiveOpen = tree.querySelector('.shell-archived-projects')?.open;
    const active = getActiveProjects();
    const archived = getArchivedProjects();
    const nodes = active.map(projectNode).join('');
    const list = active.length
      ? (tree.getAttribute('role') === 'tree' ? nodes : `<div role="tree" aria-label="项目">${nodes}</div>`)
      : loaded ? `<div class="shell-project-empty"><p>尚未创建项目</p>
        <button type="button" data-pc-action="new-project">＋ 创建首个项目</button></div>` : '';
    const archive = archived.length ? `<details class="shell-archived-projects"${archiveOpen ? ' open' : ''}>
      <summary>已归档项目 (${archived.length})</summary>
      ${archived.map(project => `<div class="shell-archived-row"><button type="button" data-pc-action="archived" data-project-id="${project.id}">${escapeHtml(project.title)}</button><button type="button" data-pc-action="restore-project" data-project-id="${project.id}" title="恢复项目">↶</button><button type="button" data-pc-action="delete-project" data-project-id="${project.id}" title="永久删除已归档项目" aria-label="永久删除：${escapeHtml(project.title)}">×</button></div>`).join('')}
    </details>` : '';
    const status = failed
      ? '<button type="button" data-pc-action="retry">项目加载失败 · 重试</button>'
      : !loaded ? '<p role="status">正在读取项目…</p>' : '';
    tree.innerHTML = status + list + archive;

    // 有项目才显示「我的项目」词条，零项目时自动隐藏区块标题避免常驻空位
    const noProjects = loaded && !failed && active.length === 0 && archived.length === 0;
    const projHead = document.getElementById('act-projects')?.closest?.('.shell-nav-section-head');
    for (const node of [projHead, tree]) {
      if (node?.classList?.add && node?.classList?.remove) {
        if (noProjects) node.classList.add('is-section-empty');
        else node.classList.remove('is-section-empty');
      }
    }

    if (focusedAction?.pcAction) {
      Array.from(tree.querySelectorAll('[data-pc-action]')).find(button =>
        button.dataset.pcAction === focusedAction.pcAction &&
        button.dataset.projectId === focusedAction.projectId &&
        button.dataset.phase === focusedAction.phase)?.focus();
    } else if (focusedAction && focused.tagName === 'SUMMARY') {
      tree.querySelector('summary')?.focus();
    }
  }

  function notify(previousId) {
    const detail = {
      projectId: activeProjectId, project: getActiveProject(), previousId, phase: activePhase,
    };
    window.dispatchEvent(new CustomEvent('ra:project-changed', { detail }));
    for (const listener of [...subscribers]) {
      try { listener(detail); } catch (error) {
        window.console?.warn('项目上下文订阅回调失败', error);
      }
    }
  }

  function setActive(projectId, { phase, silent, expand = true } = {}) {
    if (projectId !== '' && !validId(projectId)) return;
    const previousId = activeProjectId;
    const previousPhase = activePhase;
    activeProjectId = projectId;
    if (PHASES.some(item => item.id === phase)) {
      activePhase = phase;
      highlightedPhase = phase;
    }
    writeStorage(STORAGE_KEY, projectId);
    if (expand && getActiveProject()?.status === 'active' && !expanded.has(projectId)) {
      if (expanded.size <= 1) expanded.clear();
      expanded.add(projectId);
      persistExpanded();
    }
    render();
    if (!silent && (activeProjectId !== previousId || activePhase !== previousPhase)) notify(previousId);
  }

  async function loadProjects() {
    let timeout;
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    try {
      const deadline = new Promise((_, reject) => {
        timeout = setTimeout(() => {
          controller?.abort();
          reject(new Error('项目列表请求超时'));
        }, 8000);
      });
      const request = async () => {
        const response = await fetch(ENDPOINT, controller ? { signal: controller.signal } : {});
        if (!response.ok) throw new Error('项目列表请求失败');
        const result = await response.json();
        if (!Array.isArray(result?.projects)) throw new Error('项目列表格式无效');
        return result.projects.filter(validProject).map(project => Object.freeze({ ...project }));
      };
      projects = await Promise.race([deadline, request()]);
      loaded = true;
      failed = false;
    } catch (_) {
      failed = true;
      render();
      return;
    } finally {
      clearTimeout(timeout);
    }

    if (!getActiveProject()) {
      setActive(getActiveProjects()[0]?.id || '', {expand:false});
    } else {
      render();
    }
    if (typeof CustomEvent === "function") window.dispatchEvent(new CustomEvent("ra:projects-updated", {detail:{}}));
  }

  function refresh() {
    if (!pending) pending = loadProjects().finally(() => { pending = null; });
    return pending;
  }

  function toggleExpand(projectId) {
    if (!getActiveProjects().some(project => project.id === projectId)) return;
    userToggledExpand = true;
    if (!expanded.delete(projectId)) expanded.add(projectId);
    persistExpanded();
    render();
  }

  function syncActiveHighlight(viewName) {
    let view = viewName ?? document.body?.dataset.activeView;
    if (view === 'proactive' && ['meeting', 'daily', 'weekly'].includes(window.ProactiveClient?.activeTab)) {
      view = 'reports';
    }
    const phase = PHASES.find(item => item.view === view)?.id || '';
    if (highlightedPhase !== phase) {
      highlightedPhase = phase;
      render();
    }
  }

  function closeDrawer() {
    if (!document.body?.classList.contains('shell-nav-open')) return;
    document.body.classList.remove('shell-nav-open');
    document.getElementById('shell-nav-toggle')?.setAttribute('aria-expanded', 'false');
  }

  function openResearchView(view) {
    if (typeof window.ResearchShell?.open !== 'function') return window.Chat?.setActivity?.(view);
    const opened = window.ResearchShell.open(view);
    // ResearchShell.open 在成功切换时也可能返回 undefined。
    return opened || (document.body?.dataset.activeView !== view && window.Chat?.setActivity?.(view));
  }

  async function openPhase(projectId, phase = 'overview') {
    if (!validId(projectId) || !PHASES.some(item => item.id === phase)) return;
    setActive(projectId, { phase, expand: true });
    const context = { projectId, projectTitle: getActiveProject()?.title || '' };
    try {
      switch (phase) {
        case 'overview':
          if (window.ProjectWorkbench?.open) return await window.ProjectWorkbench.open(projectId);
          return await window.Chat?.setActivity?.('projects');
        case 'reading':
          await openResearchView('reading');
          return await window.ReadingWorkbench?.selectProject?.(projectId);
        case 'ideas':
          await openResearchView('ideas');
          return await window.IdeationWorkbench?.selectProject?.(projectId);
        case 'experiments':
          if (window.CodeWorkbench?.open) return await window.CodeWorkbench.open(context);
          return await window.Chat?.setActivity?.('workflows');
        case 'writing':
          return await window.PaperStudio?.open?.(context);
        case 'reports':
          if (window.ProactiveClient?.openTab) return await window.ProactiveClient.openTab('meeting', { projectId });
          return await window.ResearchShell?.open?.('reports');
      }
    } catch (error) {
      window.ResearchShell?.toast?.('打开项目阶段失败：' + error.message, 'warn');
    } finally {
      closeDrawer();
    }
  }

  async function workspaceRequest(path, method = 'GET', payload) {
    const response = await fetch(PROJECT_API + path, {
      method,
      ...(payload && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result || result.status === 'error') {
      throw new Error(typeof result?.detail === 'string' ? result.detail : `请求失败（HTTP ${response.status}）`);
    }
    return result;
  }

  function mountNewProjectModal(options) {
    if (newProjectModal) return newProjectModal;
    if (typeof document.createElement !== 'function' || typeof document.body?.appendChild !== 'function') return null;
    const modal = document.createElement('dialog');
    if (typeof modal?.querySelector !== 'function') return null;
    const opener = document.activeElement;
    const openFolderMode = options.mode === 'open';
    modal.id = 'ra-new-project-modal';
    modal.setAttribute('aria-labelledby', 'pc-modal-title');
    modal.innerHTML = `
      <header><h2 id="pc-modal-title">${openFolderMode ? '打开本地文件夹' : '新建 / 打开项目'}</h2><button type="button" id="pc-modal-close" aria-label="关闭">×</button></header>
      <form id="pc-project-form">
        <label for="pc-project-dir">工作区文件夹</label>
        <div class="pc-dir-combo">
          <div class="pc-modal-path pc-dir-input-row">
            <div class="pc-dir-field">
              <input id="pc-project-dir" required spellcheck="false" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="pc-dir-menu" placeholder="输入路径、点击展开历史目录或点右侧浏览…">
              <button type="button" id="pc-dir-toggle" class="pc-dir-toggle" aria-label="展开历史工作区列表" aria-expanded="false" aria-controls="pc-dir-menu" title="历史与推荐工作区">▾</button>
            </div>
            <button type="button" id="pc-pick-dir-btn">📁 浏览…</button>
          </div>
          <div id="pc-dir-menu" class="pc-dir-menu" role="listbox" aria-label="历史与推荐工作区" hidden></div>
        </div>
        <label for="pc-project-title">项目名称</label>
        <input id="pc-project-title" required maxlength="120" placeholder="选目录后自动填入，或先填名称自动生成路径">
        <label class="pc-modal-check"><input type="checkbox" id="pc-create-folder" checked> 若文件夹不存在，自动在本地创建</label>
        <details class="pc-modal-advanced"><summary>补充项目说明与阶段（可选）</summary>
          <label for="pc-project-objective">项目说明</label>
          <textarea id="pc-project-objective" maxlength="3000" rows="3"></textarea>
          <label for="pc-project-stage">项目阶段</label>
          <select id="pc-project-stage">${['literature', 'idea', 'idea_review', 'experiment', 'writing', 'paper_review', 'rebuttal', 'framing']
            .map(id => `<option value="${id}">${STAGES[id]}</option>`).join('')}</select>
        </details>
        <footer><button type="submit" id="pc-project-submit">创建项目</button></footer>
      </form>
      <p id="pc-modal-status" role="status"></p>`;
    const el = id => modal.querySelector('#pc-' + id);
    if (!el('project-title')) return null;
    const status = el('modal-status');
    const dirInput = el('project-dir');
    const titleInput = el('project-title');
    const dirMenu = el('dir-menu');
    const dirToggle = el('dir-toggle');
    const createFolderBox = el('create-folder');
    const submitBtn = el('project-submit');
    let defaultRoot = '';
    let suggestedDirs = [];
    let manualPath = false;
    let manualTitle = false;
    let menuOpen = false;
    let activeOptionIdx = -1;
    let submitting = false;
    let retry;

    function syncSubmitLabel() {
      submitBtn.textContent = createFolderBox.checked ? '创建项目' : '打开工作区';
    }

    function updatePathFromTitle() {
      const name = titleInput.value.trim().replace(/[<>:"/\\|?*\x00-\x1f]/g, '-').replace(/[. ]+$/, '');
      if (!manualPath) {
        dirInput.value = name && defaultRoot
          ? defaultRoot.replace(/[/\\]+$/, '') + (defaultRoot.includes('\\') && !defaultRoot.includes('/') ? '\\' : '/') + name
          : '';
      }
    }

    function updateTitleFromPath() {
      const dir = dirInput.value.trim().replace(/[/\\]+$/, '');
      if (!manualTitle) titleInput.value = (dir.split(/[/\\]/).pop() || '').slice(0, 120);
    }

    function filteredDirs(query = '') {
      const needle = String(query || '').trim().toLowerCase();
      if (!needle) return suggestedDirs;
      return suggestedDirs.filter(item =>
        item.name.toLowerCase().includes(needle) || item.path.toLowerCase().includes(needle));
    }

    function setMenuOpen(open) {
      menuOpen = Boolean(open) && suggestedDirs.length > 0;
      dirMenu.hidden = !menuOpen;
      dirInput.setAttribute('aria-expanded', String(menuOpen));
      dirToggle.setAttribute('aria-expanded', String(menuOpen));
      if (!menuOpen) activeOptionIdx = -1;
    }

    function renderDirMenu(query = '') {
      const rows = filteredDirs(query);
      if (!rows.length) {
        dirMenu.innerHTML = '<div class="pc-dir-empty">无匹配的历史目录，可直接输入路径或点击「浏览…」</div>';
        activeOptionIdx = -1;
        return;
      }
      if (activeOptionIdx >= rows.length) activeOptionIdx = rows.length - 1;
      dirMenu.innerHTML = rows.map((entry, idx) => `
        <button type="button" role="option" class="pc-dir-option${idx === activeOptionIdx ? ' is-active' : ''}"
                aria-selected="${idx === activeOptionIdx}" data-dir-path="${escapeHtml(entry.path)}" title="${escapeHtml(entry.path)}">
          <strong>${escapeHtml(entry.name)}</strong>
          <small>${escapeHtml(entry.path)}</small>
        </button>`).join('');
    }

    function chooseExistingDir(dir) {
      dirInput.value = dir;
      manualPath = true;
      manualTitle = false;
      createFolderBox.checked = false;
      syncSubmitLabel();
      updateTitleFromPath();
      setMenuOpen(false);
      status.textContent = '';
    }

    function close() {
      if (newProjectModal !== modal) return;
      newProjectModal = null;
      document.removeEventListener?.('click', onDocClick);
      if (modal.open) modal.close?.();
      modal.remove();
      opener?.focus?.();
    }

    const onDocClick = event => {
      if (!menuOpen) return;
      const combo = modal.querySelector('.pc-dir-combo');
      if (combo && !combo.contains(event.target)) setMenuOpen(false);
    };

    async function pick(button) {
      button.disabled = true;
      status.textContent = '';
      setMenuOpen(false);
      try {
        const result = await workspaceRequest('/pick-folder', 'POST');
        const dir = result.path ?? result.workspace_dir;
        if (newProjectModal === modal && !submitting && typeof dir === 'string' && dir) {
          chooseExistingDir(dir);
        }
      } catch (error) {
        status.textContent = '选择文件夹失败：' + error.message;
      } finally {
        button.disabled = false;
      }
    }

    async function submit(event) {
      event.preventDefault();
      if (submitting) return;
      setMenuOpen(false);
      const payload = {
        title: titleInput.value.trim(),
        workspace_dir: dirInput.value.trim(),
        create_folder: Boolean(createFolderBox.checked),
        objective: el('project-objective').value.trim(),
        stage: el('project-stage').value || 'literature',
      };
      if (!payload.title || !payload.workspace_dir) {
        status.textContent = '请填写项目名称和工作区路径。';
        return;
      }
      submitting = true;
      submitBtn.disabled = true;
      el('modal-close').disabled = true;
      status.textContent = '正在保存项目…';
      let project;
      try {
        const opensExisting = openFolderMode && !payload.create_folder;
        const endpoint = opensExisting ? '/open-folder' : '';
        const key = JSON.stringify([endpoint, payload]);
        if (retry?.key !== key) retry = { key, id: crypto.randomUUID().replaceAll('-', '') };
        const result = await workspaceRequest(endpoint, 'POST', { request_id: retry.id, ...payload });
        const reopened = opensExisting && result.project?.reopened === true;
        if (!validProject(result.project) || (!reopened && result.project.id !== retry.id) || result.project.status !== 'active') {
          throw new Error('服务没有确认本次项目的保存');
        }
        project = result.project;
      } catch (error) {
        status.textContent = '保存项目失败：' + error.message;
        return;
      } finally {
        submitting = false;
        submitBtn.disabled = false;
        el('modal-close').disabled = false;
      }
      if (typeof project.workspace_dir === 'string' && project.workspace_dir) {
        writeStorage('ra_project_workdir_' + project.id, project.workspace_dir);
      }
      close();
      await refresh();
      if (!projects.some(item => item.id === project.id)) projects.push(Object.freeze({ ...project }));
      if (openFolderMode) return await enterProjectChat(project.id);
      setActive(project.id, { phase: 'overview', expand: true });
      if (document.body.dataset.activeView === 'projects' && window.ProjectWorkbench?.open) {
        try { return await window.ProjectWorkbench.open(project.id); }
        catch (error) { window.ResearchShell?.toast?.('打开项目失败：' + error.message, 'warn'); }
      }
      window.ResearchShell?.toast?.(`已创建项目「${project.title}」${project.workspace_dir ? ' · ' + project.workspace_dir : ''}`, 'success');
    }

    el('project-form').addEventListener('submit', submit);
    el('modal-close').addEventListener('click', close);
    modal.addEventListener('cancel', event => {
      event.preventDefault();
      if (menuOpen) { setMenuOpen(false); return; }
      if (!submitting) close();
    });
    titleInput.addEventListener('input', () => {
      manualTitle = Boolean(titleInput.value.trim());
      updatePathFromTitle();
    });
    dirInput.addEventListener('input', () => {
      manualPath = Boolean(dirInput.value.trim());
      updateTitleFromPath();
      if (suggestedDirs.length) {
        renderDirMenu(dirInput.value);
        setMenuOpen(true);
      }
    });
    dirInput.addEventListener('focus', () => {
      if (suggestedDirs.length && !dirInput.value.trim()) {
        renderDirMenu('');
        setMenuOpen(true);
      }
    });
    dirInput.addEventListener('keydown', event => {
      if (!suggestedDirs.length) return;
      const rows = filteredDirs(dirInput.value);
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        if (!menuOpen) { renderDirMenu(dirInput.value); setMenuOpen(true); }
        if (rows.length) {
          activeOptionIdx = (activeOptionIdx + 1) % rows.length;
          renderDirMenu(dirInput.value);
        }
      } else if (event.key === 'ArrowUp' && menuOpen && rows.length) {
        event.preventDefault();
        activeOptionIdx = activeOptionIdx <= 0 ? rows.length - 1 : activeOptionIdx - 1;
        renderDirMenu(dirInput.value);
      } else if (event.key === 'Enter' && menuOpen && activeOptionIdx >= 0 && rows[activeOptionIdx]) {
        event.preventDefault();
        chooseExistingDir(rows[activeOptionIdx].path);
      } else if (event.key === 'Escape' && menuOpen) {
        event.preventDefault();
        setMenuOpen(false);
      }
    });
    dirToggle.addEventListener('click', event => {
      event.stopPropagation();
      if (!suggestedDirs.length) return;
      if (menuOpen) setMenuOpen(false);
      else { renderDirMenu(''); setMenuOpen(true); dirInput.focus(); }
    });
    dirMenu.addEventListener('click', event => {
      const opt = event.target.closest('[data-dir-path]');
      if (!opt) return;
      chooseExistingDir(opt.dataset.dirPath);
    });
    createFolderBox.addEventListener('change', syncSubmitLabel);
    el('pick-dir-btn').addEventListener('click', event => pick(event.target));
    document.addEventListener?.('click', onDocClick);
    try {
      document.body.appendChild(modal);
      if (typeof modal.showModal === 'function') modal.showModal();
      else modal.setAttribute('open', '');
    } catch (_) {
      document.removeEventListener?.('click', onDocClick);
      modal.remove();
      return null;
    }
    newProjectModal = modal;
    if (openFolderMode) {
      createFolderBox.checked = false;
      syncSubmitLabel();
      dirInput.focus();
    } else {
      createFolderBox.checked = true;
      syncSubmitLabel();
      titleInput.focus();
    }
    workspaceRequest('/workspace-defaults').then(result => {
      if (newProjectModal !== modal) return;
      if (!defaultRoot && typeof result.default_root === 'string') {
        defaultRoot = result.default_root;
        updatePathFromTitle();
      }
      suggestedDirs = (Array.isArray(result.suggested_dirs) ? result.suggested_dirs : [])
        .map(entry => {
          const path = typeof entry === 'string' ? entry : entry?.path;
          if (typeof path !== 'string' || !path) return null;
          const name = typeof entry?.name === 'string' && entry.name.trim()
            ? entry.name.trim()
            : (path.replace(/[/\\]+$/, '').split(/[/\\]/).pop() || path);
          return { name, path };
        })
        .filter(Boolean);
      dirToggle.hidden = suggestedDirs.length === 0;
      if (suggestedDirs.length) renderDirMenu(dirInput.value);
    }).catch(() => { dirToggle.hidden = true; });
    return modal;
  }

  async function openNewProject(options = {}) {
    try {
      const modal = mountNewProjectModal(options);
      if (modal) return modal;
      if (window.ProjectWorkbench?.open) return await window.ProjectWorkbench.open();
      return await window.Chat?.setActivity?.('projects');
    } catch (error) {
      window.ResearchShell?.toast?.('打开项目表单失败：' + error.message, 'warn');
    } finally {
      closeDrawer();
    }
  }

  async function startProjectChat(projectId) {
    const project = getActiveProjects().find(p => p.id === projectId);
    if (!project) return;
    setActive(projectId, { expand: true });
    try {
      if (window.ProjectChat?.prepare && !window.Chat?.isStreaming) {
        window.ProjectChat.prepare(project);
        closeDrawer();
        return;
      }
      if (window.ProjectChat?.start) await window.ProjectChat.start(project);
      else {
        const response = await fetch('/api/chat/sessions', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({project_id:project.id, request_id:crypto.randomUUID().replaceAll('-', '')})});
        const data = await response.json();
        if (!response.ok || !data.session?.id) throw Error(data.detail || '服务未确认新对话');
        await window.Chat?.loadSession?.(data.session.id);
      }
      window.setActivity?.('chat');
      await window.WorkspaceOverview?.refreshConversations?.();
      closeDrawer();
    } catch (error) { window.ResearchShell?.toast?.('新建项目对话失败：' + error.message, 'warn'); }
  }
  async function enterProjectChat(projectId) {
    const project = getActiveProjects().find(p => p.id === projectId);
    if (!project) return;
    setActive(projectId, { expand: true });
    const rows = projectSessions(projectId);
    if (rows.length && window.Chat?.loadSession) {
      window.ProjectChat?.clearPending?.();
      window.setActivity?.('chat');
      closeDrawer();
      return window.Chat.loadSession(rows[0].id);
    }
    if (window.ProjectChat?.prepare) {
      window.ProjectChat.prepare(project);
      closeDrawer();
      return;
    }
    return openPhase(projectId);
  }
  async function togglePinProject(projectId) {
    const project = getActiveProjects().find(p => p.id === projectId);
    if (!project) return;
    const nextPinned = !project.pinned;
    try {
      await workspaceRequest('/' + projectId, 'PATCH', { revision: project.revision, pinned: nextPinned });
      await refresh();
      await window.ProjectWorkbench?.refreshList?.();
      window.ResearchShell?.toast?.(nextPinned ? `已置顶项目「${project.title}」` : `已取消置顶「${project.title}」`, 'success');
    } catch (error) {
      window.ResearchShell?.toast?.('更新置顶状态失败：' + error.message, 'warn');
    }
  }
  async function togglePinSession(sessionId, pinned) {
    try {
      const response = await fetch('/api/chat/sessions/' + encodeURIComponent(sessionId) + '/pin', {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pinned: Boolean(pinned) }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      await window.WorkspaceOverview?.refreshConversations?.();
      window.ResearchShell?.toast?.(pinned ? '已置顶对话' : '已取消置顶对话', 'success');
    } catch (error) {
      window.ResearchShell?.toast?.('置顶对话失败：' + error.message, 'warn');
    }
  }
  async function restoreArchivedProject(projectId) {
    const project = getArchivedProjects().find(p => p.id === projectId);
    if (!project) return;
    try {
      await workspaceRequest('/' + projectId, 'PATCH', {revision:project.revision, status:'active'});
      await refresh(); await window.WorkspaceOverview?.refreshConversations?.();
      window.ResearchShell?.toast?.('已恢复项目');
    } catch (error) { window.ResearchShell?.toast?.('恢复项目失败：' + error.message, 'warn'); }
  }
  async function deleteArchivedProject(projectId) {
    const project = getArchivedProjects().find(p => p.id === projectId);
    if (!project || !window.confirm?.('确定永久删除已归档项目「' + project.title + '」吗？关联对话正文会保留在「对话」中。')) return;
    try {
      await workspaceRequest('/' + projectId + (Number.isSafeInteger(project.revision) ? '?revision=' + project.revision : ''), 'DELETE');
      await refresh(); await window.WorkspaceOverview?.refreshConversations?.();
      await window.ProjectWorkbench?.refreshList?.();
      window.ResearchShell?.toast?.('已永久删除归档项目');
    } catch (error) { window.ResearchShell?.toast?.('删除项目失败：' + error.message, 'warn'); }
  }

  function onClick(event) {
    const target = event.target.closest('[data-pc-action]');
    if (!target) return;
    const { pcAction, projectId, phase } = target.dataset;
    switch (pcAction) {
      case 'toggle-pin': return togglePinProject(projectId);
      case 'pin-session': return togglePinSession(target.dataset.sessionId, target.dataset.pinned !== 'true');
      case 'archive-session': return window.WorkspaceOverview?.archiveSession?.(target.dataset.sessionId, true);
      case 'new-chat': return startProjectChat(projectId);
      case 'open-workbench': return openPhase(projectId);
      case 'restore-project': return restoreArchivedProject(projectId);
      case 'delete-project': return deleteArchivedProject(projectId);
      case 'history': return window.Chat?.openHistoryManager ? window.Chat.openHistoryManager() : window.setActivity?.('history');
      case 'project-history': return window.Chat?.openHistoryManager ? window.Chat.openHistoryManager({ projectId }) : window.setActivity?.('history');
      case 'open-session':
        window.ProjectChat?.clearPending?.();
        setActive(projectId, {silent:false, expand:true});
        window.setActivity?.('chat'); closeDrawer();
        return window.Chat?.loadSession?.(target.dataset.sessionId);
      case 'move-session': return window.WorkspaceOverview?.openAssignPicker?.(target.dataset.sessionId, projectId, target);
      case 'delete-session': return window.Chat?.deleteSession?.(target.dataset.sessionId);
      case 'toggle': return toggleExpand(projectId);
      case 'select': return enterProjectChat(projectId);
      // 兼容工作台的 data-pc-action="phase" 调用入口。
      case 'phase': return openPhase(projectId, phase);
      case 'archived': return openPhase(projectId);
      case 'new-project': return openNewProject();
      case 'retry': return refresh();
    }
  }

  function onKeyDown(event) {
    const trigger = event.target.closest('.shell-project-trigger');
    if (!trigger) return;
    const { projectId } = trigger.dataset;
    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        event.preventDefault();
        const triggers = Array.from(event.currentTarget.querySelectorAll('.shell-project-trigger'));
        triggers[triggers.indexOf(trigger) + (event.key === 'ArrowDown' ? 1 : -1)]?.focus();
        break;
      }
      case 'ArrowRight':
      case 'ArrowLeft':
        event.preventDefault();
        if (expanded.has(projectId) !== (event.key === 'ArrowRight')) toggleExpand(projectId);
        break;
    }
  }

  function init() {
    if (initialized) return pending;
    initialized = true;
    const view = document.body?.dataset.activeView;
    if (view) syncActiveHighlight(view);
    window.addEventListener('activity-changed', event => syncActiveHighlight(event.detail?.name));
    window.addEventListener('ra:sessions-updated', event => setSessions(event.detail?.sessions || [], event.detail?.sessionId));
    window.addEventListener('ra:session-changed', event => { activeSessionId = event.detail?.sessionId ?? null; render(); });
    render();
    return refresh();
  }

  window.ProjectContext = Object.freeze({
    setSessions, startProjectChat, enterProjectChat, togglePinProject, togglePinSession, restoreArchivedProject, deleteArchivedProject,
    init, refresh, getProjects, getActiveProjects, getArchivedProjects, getActiveProject,
    getActiveId: () => activeProjectId,
    getActivePhase: () => activePhase,
    setActive, openPhase, openNewProject, toggleExpand, syncActiveHighlight,
    subscribe(listener) {
      if (typeof listener !== 'function') return () => {};
      subscribers.add(listener);
      return () => { subscribers.delete(listener); };
    },
    PHASES,
  });

  if (document.readyState === 'loading' && !document.getElementById('sidebar-projects-tree')) {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
