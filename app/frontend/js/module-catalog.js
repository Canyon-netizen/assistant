/* 前端统一领域目录与实时 DOM 导航/工具栏发现器（单一真源，不修改 RAShellRegistry 冻结契约）。 */
(() => {
  'use strict';
  if (typeof window.RAModuleCatalog !== 'undefined') return;

  const FALLBACK_NAV = Object.freeze([
    'act-home', 'act-discovery', 'act-papers', 'act-chat', 'act-projects',
    'nav-studio-gpu', 'nav-studio-control', 'btn-monitor-side', 'act-skills',
  ]);
  const FALLBACK_TOOLS = Object.freeze([
    'btn-attach', 'btn-mention', 'btn-mode-designer', 'btn-multi-option',
    'web-search-toggle', 'ccf-only-toggle', 'btn-ultra',
  ]);

  const state = {
    domains: [],
    modules: [],
    faultDomains: {},
    allowedNavIds: [...FALLBACK_NAV],
    allowedToolbarIds: [...FALLBACK_TOOLS],
    loaded: false,
    error: '',
    updatedAt: '',
  };
  const listeners = new Set();
  let inflight = null;

  function emit() {
    const snapshot = getState();
    for (const fn of [...listeners]) {
      try { fn(snapshot); } catch { /* 监听异常隔离 */ }
    }
  }

  function getNavItems() {
    const allowedSet = new Set(state.allowedNavIds);
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') {
      return state.allowedNavIds.map(id => ({ id, label: id, zone: 'sidebar' }));
    }
    const found = [];
    const seen = new Set();
    const selectors = [
      ['sidebar', '#activity .activity-btn, #activity [data-activity]'],
      ['overview', '#workspace-overview .activity-btn'],
    ];
    for (const [zone, sel] of selectors) {
      for (const el of document.querySelectorAll(sel)) {
        const id = el.id;
        // 严格与后端允许保存的导航集合取交集，避免前端暴露无法保存的 DOM 节点
        if (!id || seen.has(id) || !allowedSet.has(id)) continue;
        seen.add(id);
        const span = typeof el.querySelector === 'function' ? el.querySelector('span') : null;
        const label = (span?.textContent || el.textContent || el.getAttribute?.('aria-label') || id).trim();
        found.push({ id, label, zone });
      }
    }
    return found.length ? found : state.allowedNavIds.map(id => ({ id, label: id, zone: 'sidebar' }));
  }

  function getNavIds() {
    return getNavItems().map(item => item.id);
  }

  function getToolbarIds() {
    const allowedSet = new Set(state.allowedToolbarIds);
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') {
      return [...state.allowedToolbarIds];
    }
    const found = [];
    const seen = new Set();
    for (const el of document.querySelectorAll('#composer .composer-toolbar .left button')) {
      if (el.id && !seen.has(el.id) && allowedSet.has(el.id)) {
        seen.add(el.id);
        found.push(el.id);
      }
    }
    return found.length ? found : [...state.allowedToolbarIds];
  }

  async function refresh() {
    if (inflight) return inflight;
    if (typeof fetch !== 'function') return getState();
    inflight = (async () => {
      try {
        const [domResp, harnessResp] = await Promise.allSettled([
          fetch('/api/architecture/domains', { credentials: 'same-origin' }),
          fetch('/api/unified-harness/active', { credentials: 'same-origin' }),
        ]);
        if (domResp.status === 'fulfilled') {
          const data = await domResp.value.json();
          if (!domResp.value.ok) throw new Error(data?.detail || `HTTP ${domResp.value.status}`);
          state.domains = Array.isArray(data.domains) ? data.domains : [];
          state.modules = Array.isArray(data.modules) ? data.modules : [];
          state.faultDomains = (data.fault_domains && typeof data.fault_domains === 'object') ? data.fault_domains : {};
          state.loaded = true;
          state.error = '';
          state.updatedAt = new Date().toISOString();
        } else {
          throw domResp.reason;
        }
        if (harnessResp.status === 'fulfilled' && harnessResp.value.ok) {
          const hData = await harnessResp.value.json();
          const meta = hData?.schema_meta || {};
          if (Array.isArray(meta.allowed_nav_ids) && meta.allowed_nav_ids.length) {
            state.allowedNavIds = [...meta.allowed_nav_ids];
          }
          if (Array.isArray(meta.allowed_toolbar_ids) && meta.allowed_toolbar_ids.length) {
            state.allowedToolbarIds = [...meta.allowed_toolbar_ids];
          }
        }
      } catch (err) {
        state.error = err?.message || '读取领域目录失败';
      } finally {
        inflight = null;
        emit();
      }
      return getState();
    })();
    return inflight;
  }

  function getDomains() {
    return JSON.parse(JSON.stringify(state.domains));
  }

  function getModules(domainId = '') {
    const list = domainId ? state.modules.filter(m => m.domain === domainId) : state.modules;
    return JSON.parse(JSON.stringify(list));
  }

  function subscribeCatalog(fn) {
    if (typeof fn !== 'function') return () => {};
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function getState() {
    return JSON.parse(JSON.stringify({
      ...state,
      navIds: getNavIds(),
      toolbarIds: getToolbarIds(),
    }));
  }

  window.RAModuleCatalog = Object.freeze({
    refresh,
    getDomains,
    getModules,
    getNavIds,
    getNavItems,
    getToolbarIds,
    onChange: subscribeCatalog,
    getState,
  });

  if (typeof document !== 'undefined') {
    const boot = () => { void refresh(); };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
    else boot();
  }
})();
