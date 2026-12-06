/* Nexus v2.0 Project-First 工作区：
 * 1. 项目内一体化顶部视图切换条（💬 对话 | 🧠 思维风暴 | 📚 文献架 | ⚡ MiniMax 推进 | 📋 目标与任务），零跳转保状态；
 * 2. 右侧栏上下文感知项目检查器（简介、workspace_dir 一键绑定、MiniMax 最新进展摘要）；
 * 3. 零摩擦导入：在项目/输入框直接拖拽 PDF 或粘贴 arXiv URL 一键导入并归属当前项目。
 */
(function () {
  'use strict';

  const STAGES = {
    literature: '调研',
    idea: '构思',
    idea_review: '评审',
    design: '设计',
    experiment: '实验',
    writing: '写作',
    submission: '投稿',
    paper_review: '审稿',
    rebuttal: 'Rebuttal',
    framing: '立项',
  };

  const ARXIV_RE = /(?:https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf|html)\/|arxiv:\s*)(\d{4}\.\d{4,5}(?:v\d+)?)/i;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  let currentTab = 'chat';
  let minimaxSummaryByProject = {};
  let minimaxFetchedAt = 0;
  let pendingArxivId = '';
  let importing = false;

  function hex32() {
    try {
      const id = window.crypto.randomUUID().replace(/-/g, '');
      if (/^[a-f0-9]{32}$/i.test(id)) return id;
    } catch (_) {}
    let out = '';
    for (let i = 0; i < 32; i++) out += Math.floor(Math.random() * 16).toString(16);
    return out;
  }

  function activeProject() {
    return window.ProjectContext?.getActiveProject?.() || null;
  }

  function isBrainstormEnabled() {
    return window.FeatureModules ? window.FeatureModules.isEnabled('brainstorm_mindmap') : true;
  }

  function isQuotaAutomationEnabled() {
    return window.FeatureModules ? window.FeatureModules.isEnabled('quota_automation') : false;
  }

  function detectActiveTabFromView() {
    const view = document.body?.dataset?.activeView || '';
    if (view === 'brainstorm') return 'brainstorm';
    if (view === 'chat') return 'chat';
    if (view === 'reading') return 'papers';
    if (view === 'projects') return currentTab === 'papers' || currentTab === 'minimax' ? currentTab : 'overview';
    return currentTab;
  }

  async function switchProjectTab(tabKey) {
    const project = activeProject();
    if (!project) {
      if (tabKey === 'brainstorm' && window.BrainstormStudio?.open) {
        currentTab = 'brainstorm';
        window.BrainstormStudio.open({ projectId: '' });
        renderProjectBar();
      }
      return;
    }
    currentTab = tabKey;
    renderProjectBar();
    try {
      if (tabKey === 'chat') {
        await window.ProjectContext?.enterProjectChat?.(project.id);
      } else if (tabKey === 'brainstorm') {
        if (window.BrainstormStudio?.open) {
          await window.BrainstormStudio.open({ projectId: project.id, projectTitle: project.title });
        } else {
          window.ResearchShell?.toast?.('思维风暴画布正在加载，请稍候…', 'info');
        }
      } else if (tabKey === 'papers') {
        await window.ProjectWorkbench?.openSection?.(project.id, 'papers');
      } else if (tabKey === 'minimax') {
        await window.ProjectWorkbench?.openSection?.(project.id, 'minimax');
      } else if (tabKey === 'overview') {
        await window.ProjectWorkbench?.openSection?.(project.id, 'overview');
      }
    } catch (err) {
      window.ResearchShell?.toast?.('切换项目视图失败：' + (err?.message || err), 'warn');
    }
    renderProjectBar();
  }

  function ensureProjectBar() {
    const main = document.getElementById('main');
    const header = document.getElementById('workspace-header');
    if (!main || !header || typeof document.createElement !== 'function') return null;
    let bar = document.getElementById('v2-project-bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'v2-project-bar';
      bar.className = 'v2-project-bar';
      bar.setAttribute('aria-label', '项目工作区导航');
      if (header.nextSibling && typeof main.insertBefore === 'function') main.insertBefore(bar, header.nextSibling);
      else main.appendChild(bar);

      bar.addEventListener('click', event => {
        const tabBtn = event.target?.closest?.('[data-v2-tab]');
        if (tabBtn) {
          switchProjectTab(tabBtn.dataset.v2Tab);
          return;
        }
        const actionBtn = event.target?.closest?.('[data-v2-bar-action]');
        if (!actionBtn) return;
        const proj = activeProject();
        const act = actionBtn.dataset.v2BarAction;
        if (act === 'new-chat' && proj) {
          currentTab = 'chat';
          window.ProjectContext?.startProjectChat?.(proj.id);
          renderProjectBar();
        } else if (act === 'quick-import') {
          triggerQuickPdfPicker();
        }
      });
    }
    return bar;
  }

  function renderProjectBar() {
    const bar = ensureProjectBar();
    if (!bar) return;
    const project = activeProject();
    if (!project) {
      bar.hidden = true;
      return;
    }
    const view = document.body?.dataset?.activeView || '';
    const hideOnGlobal = ['papers', 'files', 'skills', 'history'].includes(view);
    bar.hidden = hideOnGlobal;
    if (bar.hidden) return;

    const activeKey = detectActiveTabFromView();
    const brainstormOn = isBrainstormEnabled();
    const automationOn = isQuotaAutomationEnabled();
    const tabs = [
      { key: 'chat', label: '💬 对话' },
      ...(brainstormOn ? [{ key: 'brainstorm', label: '🧠 思维风暴' }] : []),
      { key: 'papers', label: '📚 文献架' },
      ...(automationOn ? [{ key: 'minimax', label: '⚡ 后台推进' }] : []),
      { key: 'overview', label: '📋 目标与任务' },
    ];
    const stageText = STAGES[project.stage] || project.stage || '进行中';
    bar.innerHTML = `
      <div class="v2-project-bar-left">
        <span class="v2-project-dot" aria-hidden="true"></span>
        <span class="v2-project-name" title="${esc(project.title)}">${esc(project.title)}</span>
        <span class="v2-project-stage-tag">${esc(stageText)}</span>
      </div>
      <div class="v2-project-tabs" role="tablist" aria-label="项目内视图切换">
        ${tabs.map(t => `
          <button type="button" role="tab" class="v2-project-tab${activeKey === t.key ? ' is-active' : ''}"
                  data-v2-tab="${t.key}" aria-selected="${activeKey === t.key ? 'true' : 'false'}">${t.label}</button>
        `).join('')}
      </div>
      <div class="v2-project-bar-right">
        <button type="button" class="v2-quick-btn" data-v2-bar-action="new-chat" title="在当前项目内新开对话">＋ 新对话</button>
        <button type="button" class="v2-quick-btn" data-v2-bar-action="quick-import" title="选择 PDF 文件直接导入并归属当前项目">📥 导入 PDF</button>
      </div>
    `;
  }

  function ensureSidebarBrainstormEntry() {
    const scrollHost = document.querySelector('#activity .shell-sidebar-scroll');
    if (!scrollHost || typeof document.createElement !== 'function') return;
    let btn = document.getElementById('v2-nav-brainstorm');
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'v2-nav-brainstorm';
      btn.className = 'activity-btn shell-product';
      btn.dataset.featureModule = 'brainstorm_mindmap';
      btn.title = '跨项目自由思维风暴与交互式思维脑图';
      btn.style.margin = '0 0 6px';
      btn.innerHTML = `<svg class="shell-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="2.5"/><circle cx="5.5" cy="7" r="2"/><circle cx="18.5" cy="7" r="2"/><circle cx="5.5" cy="17" r="2"/><circle cx="18.5" cy="17" r="2"/><path d="M10 10.6 7.2 8.2M14 10.6l2.8-2.4M10 13.4l-2.8 2.4M14 13.4l2.8 2.4"/></svg><span>自由思维风暴</span>`;
      btn.addEventListener('click', () => {
        if (window.BrainstormStudio?.open) {
          window.BrainstormStudio.open({ projectId: '', freeMode: true });
        } else {
          window.ResearchShell?.toast?.('思维风暴模块正在初始化…', 'info');
        }
      });
      if (typeof scrollHost.insertBefore === 'function') scrollHost.insertBefore(btn, scrollHost.firstChild || null);
      else scrollHost.appendChild(btn);
    }
    window.FeatureModules?.apply?.();
  }

  async function refreshMinimaxProgress() {
    const now = Date.now();
    if (now - minimaxFetchedAt < 45000 && Object.keys(minimaxSummaryByProject).length) return;
    minimaxFetchedAt = now;
    try {
      const resp = await fetch('/api/quota-knowledge/project-progress');
      if (!resp.ok) return;
      const data = await resp.json();
      const map = {};
      for (const row of data?.projects || []) {
        if (row?.project_id) map[row.project_id] = row;
      }
      minimaxSummaryByProject = map;
      renderProjectInspector();
    } catch (_) { /* 独立降级，不阻塞工作区 */ }
  }

  async function bindWorkspaceFolder(project) {
    if (!project) return;
    try {
      const pickResp = await fetch('/api/research-projects/pick-folder', { method: 'POST' });
      const pickData = await pickResp.json().catch(() => ({}));
      if (!pickResp.ok || !pickData.path) {
        if (pickData.cancelled) return;
        throw new Error(pickData.detail || '未选择目录');
      }
      const patchResp = await fetch(`/api/research-projects/${encodeURIComponent(project.id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision: project.revision, workspace_dir: pickData.path }),
      });
      const patchData = await patchResp.json().catch(() => ({}));
      if (!patchResp.ok || patchData.status !== 'ok') {
        throw new Error(patchData.detail || `HTTP ${patchResp.status}`);
      }
      await window.ProjectContext?.refresh?.();
      window.AgentPermissions?.mountComposerControl?.();
      window.ResearchShell?.toast?.('已绑定项目本地工作目录', 'success');
    } catch (err) {
      window.ResearchShell?.toast?.('绑定目录失败：' + (err?.message || err), 'warn');
    }
  }

  function ensureProjectInspector() {
    const overview = document.getElementById('workspace-overview');
    if (!overview || typeof document.createElement !== 'function') return null;
    let sec = document.getElementById('wo-project-inspector');
    if (!sec) {
      sec = document.createElement('section');
      sec.id = 'wo-project-inspector';
      sec.className = 'wo-section wo-project-inspector';
      const header = overview.querySelector('.wo-header');
      if (header && header.nextSibling && typeof overview.insertBefore === 'function') overview.insertBefore(sec, header.nextSibling);
      else overview.appendChild(sec);

      sec.addEventListener('click', event => {
        const btn = event.target?.closest?.('[data-inspector-action]');
        if (!btn) return;
        const proj = activeProject();
        const act = btn.dataset.inspectorAction;
        if (act === 'bind-dir' && proj) bindWorkspaceFolder(proj);
        else if (act === 'open-chat') switchProjectTab('chat');
        else if (act === 'open-brainstorm') switchProjectTab('brainstorm');
        else if (act === 'open-minimax') switchProjectTab('minimax');
        else if (act === 'open-permissions') window.AgentPermissions?.openSettingsPanel?.();
        else if (act === 'open-modules') window.FeatureModules?.openSettingsPanel?.();
      });
    }
    return sec;
  }

  function renderProjectInspector() {
    const sec = ensureProjectInspector();
    if (!sec) return;
    const project = activeProject();
    if (!project) {
      sec.innerHTML = `
        <h2>当前项目上下文</h2>
        <div class="wo-inspector-card">
          <p class="wo-inspector-obj">尚未选中活跃课题。可在左侧项目树选择或新建课题，开启项目内直连对话与权限隔离。</p>
          <div class="wo-inspector-actions">
            <button type="button" data-inspector-action="open-permissions">🛡️ 权限设置</button>
            <button type="button" data-inspector-action="open-modules">🧩 功能模块</button>
          </div>
        </div>
      `;
      return;
    }
    const stageText = STAGES[project.stage] || project.stage || '进行中';
    const workdir = String(project.workspace_dir || '').trim();
    const mm = minimaxSummaryByProject[project.id];
    const mmCount = Number(mm?.doc_count || 0);
    const mmLatest = mm?.latest_docs?.[0]?.title || mm?.latest_title || '';
    const permMode = window.AgentPermissions?.getMode?.() || 'smart';
    const permLabel = {
      plan: '📖 只读不改',
      ask: '✋ 每次都问我',
      smart: '🛡️ 自动处理安全的',
      auto: '⚡ 工作区内全自动',
    }[permMode] || '🛡️ 自动处理安全的';
    const showAutomationCard = isQuotaAutomationEnabled() && mmCount > 0;

    sec.innerHTML = `
      <h2>当前项目上下文</h2>
      <div class="wo-inspector-card">
        <div class="wo-inspector-head">
          <strong title="${esc(project.title)}">${esc(project.title)}</strong>
          <span class="v2-project-stage-tag">${esc(stageText)}</span>
        </div>
        ${project.objective ? `<p class="wo-inspector-obj">${esc(project.objective)}</p>` : ''}
        <div class="wo-inspector-workdir">
          <code title="${esc(workdir || '未绑定本地代码目录')}">${workdir ? '📁 ' + esc(workdir) : '📁 未绑定本地代码目录'}</code>
          <button type="button" class="v2-quick-btn" data-inspector-action="bind-dir">${workdir ? '更换' : '绑定'}</button>
        </div>
        <div class="wo-inspector-meta">
          <span>权限：${permLabel}</span>
        </div>
        ${showAutomationCard ? `
          <div class="wo-inspector-minimax">
            <strong>⚡ 后台自动推进：${mmCount} 份产出</strong>
            ${mmLatest ? `<span>最新：${esc(mmLatest)}</span>` : ''}
            <button type="button" class="v2-quick-btn" data-inspector-action="open-minimax">查看推进详情 →</button>
          </div>
        ` : ''}
        <div class="wo-inspector-actions">
          <button type="button" data-inspector-action="open-chat">💬 对话</button>
          ${isBrainstormEnabled() ? '<button type="button" data-inspector-action="open-brainstorm">🧠 脑图风暴</button>' : ''}
          <button type="button" data-inspector-action="open-permissions">🛡️ 权限</button>
        </div>
      </div>
    `;
  }

  // ── 零摩擦导入：拖拽 PDF & 粘贴 arXiv 链接 ──

  async function attachPaperToActiveProject(paperId) {
    const project = activeProject();
    if (!project || !paperId) return false;
    try {
      const resp = await fetch(`/api/research-projects/${encodeURIComponent(project.id)}/papers/changes`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          request_id: hex32(),
          paper_id: paperId,
          action: 'add',
          revision: project.revision,
        }),
      });
      if (resp.ok) {
        await window.ProjectContext?.refresh?.();
        return true;
      }
    } catch (_) {}
    return false;
  }

  async function importPdfFiles(fileList) {
    const files = Array.from(fileList || []).filter(f => f && /\.pdf$/i.test(f.name || ''));
    if (!files.length || importing) return;
    importing = true;
    const project = activeProject();
    let okCount = 0;
    let boundCount = 0;
    try {
      window.ResearchShell?.toast?.(`正在导入 ${files.length} 份 PDF…`, 'info');
      for (const file of files) {
        const resp = await fetch(`/api/papers/import?filename=${encodeURIComponent(file.name)}&embed=true`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/pdf' },
          body: file,
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.status === 'ok' && data.paper_id) {
          okCount += 1;
          if (project && await attachPaperToActiveProject(data.paper_id)) {
            boundCount += 1;
          }
        }
      }
      if (okCount > 0) {
        const suffix = project && boundCount > 0 ? `并已自动加入项目「${project.title}」文献架` : '已入本地论文库';
        window.ResearchShell?.toast?.(`成功导入 ${okCount} 份 PDF，${suffix}`, 'success');
      } else {
        window.ResearchShell?.toast?.('PDF 未能导入（可能已存在或格式异常）', 'warn');
      }
    } catch (err) {
      window.ResearchShell?.toast?.('PDF 导入失败：' + (err?.message || err), 'warn');
    } finally {
      importing = false;
    }
  }

  async function importArxivId(arxivId) {
    if (!arxivId || importing) return;
    importing = true;
    hideImportBanner();
    const project = activeProject();
    try {
      window.ResearchShell?.toast?.(`正在拉取 arXiv:${arxivId}…`, 'info');
      const resp = await fetch('/api/paper-add/commit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          request_id: hex32(),
          source: 'arxiv',
          arxiv_id: arxivId,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== 'ok' || !data.paper_id) {
        throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
      }
      const attached = project ? await attachPaperToActiveProject(data.paper_id) : false;
      const msg = attached
        ? `已导入「${data.title || arxivId}」并加入项目「${project.title}」文献架`
        : `已导入论文「${data.title || arxivId}」`;
      window.ResearchShell?.toast?.(msg, 'success');
    } catch (err) {
      window.ResearchShell?.toast?.('导入 arXiv 失败：' + (err?.message || err), 'warn');
    } finally {
      importing = false;
    }
  }

  function ensureImportBanner() {
    const wrap = document.querySelector('#composer .composer-wrap');
    if (!wrap || typeof document.createElement !== 'function') return null;
    let banner = document.getElementById('v2-import-banner');
    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'v2-import-banner';
      banner.className = 'v2-import-banner';
      banner.hidden = true;
      if (typeof wrap.insertBefore === 'function') wrap.insertBefore(banner, wrap.firstChild || null);
      else wrap.appendChild(banner);
      banner.addEventListener('click', event => {
        const btn = event.target?.closest?.('[data-import-act]');
        if (!btn) return;
        if (btn.dataset.importAct === 'import-arxiv' && pendingArxivId) {
          const targetId = pendingArxivId;
          pendingArxivId = '';
          importArxivId(targetId);
        } else if (btn.dataset.importAct === 'dismiss') {
          pendingArxivId = '';
          hideImportBanner();
        }
      });
    }
    return banner;
  }

  function showArxivBanner(arxivId) {
    const banner = ensureImportBanner();
    if (!banner) return;
    pendingArxivId = arxivId;
    const project = activeProject();
    banner.hidden = false;
    banner.innerHTML = `
      <span>📄 检测到 arXiv 论文 <code>${esc(arxivId)}</code>${project ? ` · 将自动加入「${esc(project.title)}」` : ''}</span>
      <div class="v2-import-banner-actions">
        <button type="button" class="v2-quick-btn" data-import-act="import-arxiv">一键导入</button>
        <button type="button" class="v2-quick-btn" data-import-act="dismiss">忽略</button>
      </div>
    `;
  }

  function hideImportBanner() {
    const banner = document.getElementById('v2-import-banner');
    if (banner) banner.hidden = true;
  }

  function triggerQuickPdfPicker() {
    let picker = document.getElementById('v2-quick-pdf-input');
    if (!picker && typeof document.createElement === 'function') {
      picker = document.createElement('input');
      picker.type = 'file';
      picker.id = 'v2-quick-pdf-input';
      picker.accept = '.pdf,application/pdf';
      picker.multiple = true;
      picker.style.display = 'none';
      picker.addEventListener('change', () => {
        if (picker.files?.length) importPdfFiles(picker.files);
        picker.value = '';
      });
      document.body?.appendChild?.(picker);
    }
    picker?.click?.();
  }

  function bindZeroFrictionImport() {
    const wrap = document.querySelector('#composer .composer-wrap');
    if (wrap && !wrap._v2DropBound) {
      wrap._v2DropBound = true;
      wrap.addEventListener('dragover', event => {
        const types = Array.from(event.dataTransfer?.types || []);
        if (types.includes('Files')) {
          event.preventDefault();
          wrap.classList?.add?.('v2-drop-active');
        }
      });
      wrap.addEventListener('dragleave', () => {
        wrap.classList?.remove?.('v2-drop-active');
      });
      wrap.addEventListener('drop', event => {
        wrap.classList?.remove?.('v2-drop-active');
        const files = event.dataTransfer?.files;
        if (files && files.length) {
          const pdfs = Array.from(files).filter(f => /\.pdf$/i.test(f.name || ''));
          if (pdfs.length) {
            event.preventDefault();
            importPdfFiles(pdfs);
          }
        }
      });
    }

    const input = document.getElementById('input');
    if (input && !input._v2PasteBound) {
      input._v2PasteBound = true;
      input.addEventListener('paste', event => {
        const text = event.clipboardData?.getData?.('text') || '';
        const match = text.match(ARXIV_RE);
        if (match && match[1]) {
          showArxivBanner(match[1]);
        }
      });
    }
  }

  function refreshAll() {
    renderProjectBar();
    renderProjectInspector();
    ensureSidebarBrainstormEntry();
    bindZeroFrictionImport();
  }

  function init() {
    refreshAll();
    refreshMinimaxProgress();
    window.addEventListener('ra:project-changed', () => {
      refreshAll();
      refreshMinimaxProgress();
    });
    window.addEventListener('ra:projects-updated', () => refreshAll());
    window.addEventListener('activity-changed', () => renderProjectBar());
    window.addEventListener('ra:feature-modules-changed', () => refreshAll());
    window.addEventListener('ra:permission-mode-changed', () => renderProjectInspector());
    document.addEventListener('ra:assembled', () => refreshAll());
  }

  window.ProjectWorkspaceV2 = Object.freeze({
    init,
    refreshAll,
    switchProjectTab,
    renderProjectBar,
    renderProjectInspector,
    importPdfFiles,
    importArxivId,
    detectArxivId: text => String(text || '').match(ARXIV_RE)?.[1] || '',
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
