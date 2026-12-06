/* Nexus v2.0 可选功能模块开关（Feature Modules）。
 * 默认极简（仅保留项目、对话、知识库与可选思维风暴），14 个传统工作台与高阶工程入口按需热开关，不删 DOM 节点、零破坏性。
 */
(function () {
  'use strict';

  const API = '/api/feature-modules';
  const STORAGE_KEY = 'ra_feature_modules_v1';

  const DEFAULT_SPECS = [
    {
      id: 'brainstorm_mindmap',
      name: '思维风暴与交互式思维脑图',
      category: 'ideation',
      category_label: '灵感与发散',
      description: '在项目内与自由空间开展科研发散，支持大纲列表 ⇄ 交互式思维脑图画布自由切换及一键立项。',
      default_enabled: true,
      controls: ['项目顶栏「思维风暴」视图', '左侧「自由头脑风暴」快捷入口', '脑图节点发散 / 红队拍砖 / 一键立项'],
    },
    {
      id: 'quota_automation',
      name: '多池配额总控与后台自治',
      category: 'automation',
      category_label: '后台自治',
      description: '多池配额调度总控台、后台自动推进视图与夜间新论文自动入库策略（左侧「定时任务」始终默认可见）。',
      default_enabled: false,
      controls: ['项目顶栏可选「后台推进」视图', '多池配额总控与后台调度台'],
    },
    {
      id: 'paper_writing',
      name: '论文精修与投稿工作台',
      category: 'studio',
      category_label: '写作与投稿',
      description: '构思与论文 Studio、论文配图工作室、LaTeX 引用核查及审稿回复工作台。',
      default_enabled: false,
      controls: ['右侧「构思与论文」工作台入口', '项目页「LaTeX 引用核查」折叠面板'],
    },
    {
      id: 'code_workflows',
      name: '代码与工作流编排',
      category: 'studio',
      category_label: '工程与流程',
      description: '可视化研究工作流编排画布、脚本工作台与自动化流水线执行。',
      default_enabled: false,
      controls: ['右侧「代码与工作流」工作台入口'],
    },
    {
      id: 'gpu_cluster',
      name: '算力集群 GPU 监控与调度',
      category: 'infra',
      category_label: '实验基础设施',
      description: '实验室共享 GPU 服务器状态监控、每日加权卡时防封号核算与多卡调度面板。',
      default_enabled: false,
      controls: ['右侧「算力集群 GPU」工作台入口'],
    },
    {
      id: 'advanced_agents',
      name: '高级多 Agent 与技能生态',
      category: 'agents',
      category_label: '多智能体与插件',
      description: 'SuperAgent 控制台、子智能体小队、技能与插件库、每日发现、设计模式与多方案推演。',
      default_enabled: false,
      controls: ['左侧「技能与插件」入口', '右侧「Agent 与配额」「每日发现」入口', '输入框「设计」「多方案」高阶按钮'],
    },
    {
      id: 'developer_harness',
      name: '开发者 Harness 与界面定制',
      category: 'developer',
      category_label: '开发者与高级定制',
      description: '顶栏所见即所得「定制界面 (Live Edit)」、Unified Harness 控制面、跨 CLI 迁移、资产提取与运行监控。',
      default_enabled: false,
      controls: ['顶栏「定制界面」「Harness」按钮', '右侧「跨 CLI 迁移」「技能与工作流」「Harness 控制面」「运行监控」入口'],
    },
  ];

  const MODULE_SELECTORS = Object.freeze({
    brainstorm_mindmap: ['[data-v2-tab="brainstorm"]', '#v2-nav-brainstorm', '[data-feature-module="brainstorm_mindmap"]'],
    quota_automation: ['[data-v2-tab="minimax"]', '[data-feature-module="quota_automation"]'],
    paper_writing: ['[data-wo-nav="paper"]', 'details.p0-audit', '[data-feature-module="paper_writing"]'],
    code_workflows: ['[data-wo-nav="code"]', '[data-feature-module="code_workflows"]'],
    gpu_cluster: ['#nav-studio-gpu', '[data-feature-module="gpu_cluster"]'],
    advanced_agents: [
      '#act-skills',
      '#act-discovery',
      '#nav-studio-control',
      '#btn-mode-designer',
      '#btn-multi-option',
      '[data-feature-module="advanced_agents"]',
    ],
    developer_harness: [
      '#workspace-live-edit-btn',
      '#workspace-harness-btn',
      '[data-wo-nav="migration"]',
      '[data-wo-nav="assets"]',
      '[data-wo-nav="harness"]',
      '#btn-monitor-side',
      '[data-feature-module="developer_harness"]',
    ],
  });

  const STUDIO_MODULES = ['quota_automation', 'paper_writing', 'code_workflows', 'gpu_cluster', 'advanced_agents', 'developer_harness'];

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  let modules = DEFAULT_SPECS.map(spec => ({ ...spec, enabled: Boolean(spec.default_enabled) }));
  let states = Object.fromEntries(modules.map(m => [m.id, m.enabled]));
  let loaded = false;
  let saving = false;

  function readCachedStates() {
    try {
      const raw = JSON.parse(window.localStorage?.getItem(STORAGE_KEY) || 'null');
      if (raw && typeof raw === 'object') {
        const next = { ...states };
        for (const key of Object.keys(next)) {
          if (typeof raw[key] === 'boolean') next[key] = raw[key];
        }
        return next;
      }
    } catch (_) { /* ignore storage errors */ }
    return null;
  }

  function writeCachedStates() {
    try { window.localStorage?.setItem(STORAGE_KEY, JSON.stringify(states)); } catch (_) {}
  }

  function isEnabled(moduleId) {
    return Boolean(states[moduleId]);
  }

  function getStates() {
    return { ...states };
  }

  function getModules() {
    return modules.map(m => ({ ...m, enabled: Boolean(states[m.id]) }));
  }

  function setHidden(el, hidden) {
    if (!el) return;
    if (el.classList && typeof el.classList.add === 'function' && typeof el.classList.remove === 'function') {
      if (hidden) el.classList.add('fm-module-hidden');
      else el.classList.remove('fm-module-hidden');
    } else {
      const cls = String(el.className || '').split(/\s+/).filter(Boolean).filter(c => c !== 'fm-module-hidden');
      if (hidden) cls.push('fm-module-hidden');
      el.className = cls.join(' ');
    }
    if (hidden) el.setAttribute?.('aria-hidden', 'true');
    else el.removeAttribute?.('aria-hidden');
  }

  function apply() {
    // 「定时任务」默认始终保留在左侧主导航中
    setHidden(document.getElementById('act-automations'), false);
    for (const [modId, selectors] of Object.entries(MODULE_SELECTORS)) {
      const enabled = Boolean(states[modId]);
      for (const sel of selectors) {
        const nodes = typeof document.querySelectorAll === 'function' ? document.querySelectorAll(sel) : [];
        for (const node of nodes || []) {
          setHidden(node, !enabled);
        }
      }
    }

    // 右侧栏旧版「工作台与工具」区块：当全部可选工作台关闭时自动折叠隐藏，把空间让给项目上下文检查器
    const overview = document.getElementById('workspace-overview');
    if (overview && typeof overview.querySelector === 'function') {
      const anyStudio = STUDIO_MODULES.some(id => Boolean(states[id]));
      const legacyReading = overview.querySelector('[data-wo-nav="reading"]');
      const legacyFiles = overview.querySelector('[data-wo-nav="files"]');
      const legacySection = legacyReading?.closest?.('.wo-section') || overview.querySelector('.wo-section');
      if (legacySection && legacySection.id !== 'wo-project-inspector') {
        setHidden(legacyReading, !anyStudio);
        setHidden(legacyFiles, !anyStudio);
        setHidden(legacySection, !anyStudio);
      }
      // 左侧「全局导航」中如果有新增的自由思维风暴按钮，已通过 #v2-nav-brainstorm 控制
      let manageLink = overview.querySelector('#wo-manage-modules-btn');
      if (!manageLink && typeof document.createElement === 'function') {
        const footerLinks = overview.querySelector('.wo-footer-links');
        if (footerLinks && typeof footerLinks.insertBefore === 'function') {
          manageLink = document.createElement('button');
          manageLink.type = 'button';
          manageLink.id = 'wo-manage-modules-btn';
          manageLink.className = 'wo-manage-modules-btn';
          manageLink.textContent = '🧩 管理功能模块';
          manageLink.addEventListener('click', () => openSettingsPanel());
          footerLinks.insertBefore(manageLink, footerLinks.firstChild || null);
        }
      }
    }

    if (document.body?.dataset) {
      document.body.dataset.fmReady = 'true';
    }
  }

  function emitChange() {
    writeCachedStates();
    apply();
    renderSettingsPanel();
    if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent('ra:feature-modules-changed', {
        detail: { states: getStates(), modules: getModules() },
      }));
    }
  }

  function hydrateFromSnapshot(data) {
    if (!data || typeof data !== 'object') return;
    if (Array.isArray(data.modules) && data.modules.length) {
      modules = data.modules.map(item => ({
        ...item,
        enabled: Boolean(item.enabled),
      }));
    }
    if (data.states && typeof data.states === 'object') {
      const next = { ...states };
      for (const key of Object.keys(next)) {
        if (typeof data.states[key] === 'boolean') next[key] = data.states[key];
      }
      states = next;
    } else {
      states = Object.fromEntries(modules.map(m => [m.id, Boolean(m.enabled)]));
    }
    loaded = true;
    emitChange();
  }

  async function load() {
    try {
      const resp = await fetch(API);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data?.status === 'ok') hydrateFromSnapshot(data);
    } catch (_) {
      apply();
    }
    return getStates();
  }

  async function setMany(updates) {
    if (!updates || typeof updates !== 'object' || saving) return getStates();
    saving = true;
    const prev = { ...states };
    Object.assign(states, updates);
    emitChange();
    try {
      const resp = await fetch(API, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ modules: updates }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== 'ok') {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      hydrateFromSnapshot(data);
      window.ResearchShell?.toast?.('功能模块配置已保存并立即生效', 'success');
    } catch (err) {
      states = prev;
      emitChange();
      window.ResearchShell?.toast?.('保存功能模块失败：' + (err?.message || err), 'warn');
    } finally {
      saving = false;
    }
    return getStates();
  }

  async function setModule(moduleId, enabled) {
    return setMany({ [moduleId]: Boolean(enabled) });
  }

  async function reset() {
    if (saving) return getStates();
    saving = true;
    try {
      const resp = await fetch(API + '/reset', { method: 'POST' });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== 'ok') throw new Error(data.detail || `HTTP ${resp.status}`);
      hydrateFromSnapshot(data);
      window.ResearchShell?.toast?.('已恢复 Nexus v2.0 极简默认布局', 'success');
    } catch (err) {
      window.ResearchShell?.toast?.('恢复默认模块失败：' + (err?.message || err), 'warn');
    } finally {
      saving = false;
    }
    return getStates();
  }

  function renderSettingsPanel() {
    const panel = document.getElementById('tab-modules');
    if (!panel) return;
    const list = getModules();
    const enabledCount = list.filter(m => m.enabled).length;
    panel.innerHTML = `
      <div class="v2-settings-head">
        <div>
          <h3>可选功能模块（按需开启，零视觉噪音）</h3>
          <p>核心项目工作区、项目内对话与知识库始终保持开启。其余高阶工作台默认收起，随时勾选即可实时显示或隐藏，所有后端数据均完整保留。</p>
        </div>
        <div class="v2-settings-head-actions">
          <span class="v2-pill-count">已启用 ${enabledCount} / ${list.length}</span>
          <button type="button" class="shell-button" data-fm-action="enable-all">全部开启</button>
          <button type="button" class="shell-button" data-fm-action="reset">恢复极简默认</button>
        </div>
      </div>
      <div class="v2-module-grid">
        ${list.map(item => `
          <div class="v2-module-card${item.enabled ? ' is-enabled' : ''}" data-module-card="${esc(item.id)}">
            <div class="v2-module-main">
              <div class="v2-module-title-row">
                <strong>${esc(item.name)}</strong>
                <span class="v2-module-cat">${esc(item.category_label || item.category)}</span>
              </div>
              <p class="v2-module-desc">${esc(item.description)}</p>
              ${Array.isArray(item.controls) && item.controls.length ? `
                <div class="v2-module-controls">控制入口：${item.controls.map(c => `<span>${esc(c)}</span>`).join('')}</div>
              ` : ''}
            </div>
            <label class="ra-switch" title="切换 ${esc(item.name)}">
              <input type="checkbox" data-fm-toggle="${esc(item.id)}" ${item.enabled ? 'checked' : ''} aria-label="启用 ${esc(item.name)}">
              <span class="ra-switch-track" aria-hidden="true"></span>
            </label>
          </div>
        `).join('')}
      </div>
    `;
  }

  function findTab(tabsBar, tabId) {
    return Array.from(tabsBar?.querySelectorAll?.('[data-tab]') || []).find(n => n.dataset?.tab === tabId) || null;
  }

  function activateSettingsTab(modal, tabId) {
    if (!modal) return;
    const tabs = modal.querySelectorAll('.settings-tabs .tab');
    const panels = modal.querySelectorAll('.tab-panel');
    for (const tab of tabs || []) {
      const on = tab.dataset?.tab === tabId;
      if (on) tab.classList?.add?.('active'); else tab.classList?.remove?.('active');
    }
    for (const p of panels || []) {
      const on = p.id === `tab-${tabId}`;
      if (on) p.classList?.add?.('active'); else p.classList?.remove?.('active');
    }
    window.syncSettingsFooter?.();
  }

  function mountSettingsTab() {
    const modal = document.getElementById('settings-modal');
    if (!modal || typeof modal.querySelector !== 'function') return false;
    const tabsBar = modal.querySelector('.settings-tabs');
    const content = modal.querySelector('.settings-content');
    if (!tabsBar || !content) return false;

    if (!findTab(tabsBar, 'modules')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tab';
      btn.dataset.tab = 'modules';
      btn.textContent = '功能模块';
      const aboutTab = findTab(tabsBar, 'about');
      const closeBtn = tabsBar.querySelector('.settings-close-btn');
      if (typeof tabsBar.insertBefore === 'function') {
        tabsBar.insertBefore(btn, aboutTab || closeBtn || null);
      } else {
        tabsBar.appendChild(btn);
      }
      btn.addEventListener('click', () => {
        activateSettingsTab(modal, 'modules');
        renderSettingsPanel();
      });
    }

    let panel = document.getElementById('tab-modules');
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'tab-modules';
      panel.className = 'tab-panel';
      content.appendChild(panel);
      panel.addEventListener('change', event => {
        const input = event.target?.closest?.('[data-fm-toggle]');
        if (!input) return;
        setModule(input.dataset.fmToggle, Boolean(input.checked));
      });
      panel.addEventListener('click', event => {
        const actionBtn = event.target?.closest?.('[data-fm-action]');
        if (!actionBtn) return;
        if (actionBtn.dataset.fmAction === 'reset') {
          reset();
        } else if (actionBtn.dataset.fmAction === 'enable-all') {
          const allOn = Object.fromEntries(modules.map(m => [m.id, true]));
          setMany(allOn);
        }
      });
    }
    renderSettingsPanel();
    return true;
  }

  function openSettingsPanel() {
    mountSettingsTab();
    if (typeof window.openSettings === 'function') {
      window.openSettings('modules');
    }
    const modal = document.getElementById('settings-modal');
    if (modal) activateSettingsTab(modal, 'modules');
    renderSettingsPanel();
  }

  function init() {
    const cached = readCachedStates();
    if (cached) states = cached;
    apply();
    mountSettingsTab();
    document.addEventListener('ra:assembled', () => {
      mountSettingsTab();
      apply();
    });
    load();
  }

  window.FeatureModules = Object.freeze({
    MODULE_SELECTORS,
    load,
    apply,
    isEnabled,
    getStates,
    getModules,
    setModule,
    setMany,
    reset,
    mountSettingsTab,
    renderSettingsPanel,
    openSettingsPanel,
    isLoaded: () => loaded,
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
