// app/frontend/js/settings-search.js (A-029-1)
// 设置面板搜索：跨 Tab 过滤设置项 + 命中自动跳转 Tab + 命中高亮
//
// 用法：settings.html 引入本文件即可（脚本自初始化，无需手动调用）。
// 依赖 DOM：#settings-search（搜索框）、.settings-content > .tab-panel（各 Tab 面板）。
// 降级：DOM 缺失 / MutationObserver 不可用时静默返回，绝不影响设置面板的其他功能。

(function () {
  'use strict';

  // 防重复引入（组装层可能再次 <script> 引入同一文件）
  if (window.__settingsSearchLoaded) return;
  window.__settingsSearchLoaded = true;

  // ── 常量 ──
  const MODAL_ID = 'settings-modal';
  const INPUT_ID = 'settings-search';
  const BAR_ID = 'settings-search-bar';
  const CLEAR_ID = 'settings-search-clear';
  const EMPTY_ID = 'settings-search-empty';
  const HIT_CLASS = 'search-hit';
  const DIM_CLASS = 'search-dim';
  const QUERY_CLASS = 'has-query';
  const VISIBLE_CLASS = 'is-visible';
  const SEARCH_HIDDEN_ATTR = 'data-search-hidden';
  const FALLBACK_STYLE_ID = 'settings-search-fallback-style';

  // 可搜索单元：覆盖 通用 / LLM / 联网检索 / 本地模型与向量 / 个人记忆 / IM 机器人 / 快捷键 / 关于
  // .setting-row          —— settings.html 内联的设置行
  // .sg-*                 —— 通用设置组件（settings-general.html）
  // .sl-*                 —— LLM 设置组件（settings-llm.html）
  // .mm-*                 —— 本地模型与向量管理（model-manager.html）
  // .personal-memory-card —— 个人记忆卡片（personal-memory.html）
  // .im-card              —— IM 机器人频道卡（im-bot-settings.js）
  // #tab-web-search .form-group —— 联网检索表单项
  // .shortcut-table tbody tr / .sc-table tbody tr / .about-info —— 快捷键表、关于页
  const UNIT_SELECTOR = [
    '.setting-row',
    '.sg-group',
    '.sg-checkbox-row',
    '.sl-group',
    '.sl-slider-row',
    '.shortcut-table tbody tr',
    '.sc-table tbody tr',
    '.mm-status-card',
    '.mm-model-item',
    '.mm-embed-row',
    '.personal-memory-card',
    '.im-card',
    '#tab-web-search .form-group',
    '.about-info',
  ].join(',');

  // 组件自带样式缺失时的兜底样式（全部限定在 #settings-modal 作用域内）
  const FALLBACK_CSS = [
    '#settings-modal [data-search-hidden="true"] { display: none !important; }',
    '#settings-modal .settings-search { display: flex; align-items: center; gap: 8px; padding: 10px 20px; border-bottom: 1px solid var(--border, #2a3038); flex-shrink: 0; }',
    '#settings-modal .settings-search .search-icon { font-size: 13px; color: var(--fg-dim, #9aa0a6); line-height: 1; }',
    '#settings-modal .settings-search input[type="text"] { flex: 1; background: var(--bg-input, #232830); border: 1px solid var(--border, #2a3038); color: var(--fg, #e8eaed); padding: 8px 12px; border-radius: 6px; font-size: 13px; font-family: inherit; }',
    '#settings-modal .settings-search input[type="text"]:focus { outline: none; border-color: var(--accent, #4a9eff); }',
    '#settings-modal .settings-search .search-clear { display: none; background: transparent; border: none; color: var(--fg-dim, #9aa0a6); cursor: pointer; font-size: 16px; line-height: 1; padding: 4px 6px; border-radius: 4px; }',
    '#settings-modal .settings-search .search-clear:hover { color: var(--fg, #e8eaed); }',
    '#settings-modal .settings-search.has-query .search-clear { display: block; }',
    '#settings-modal .search-hit { outline: 1px solid var(--accent, #4a9eff); outline-offset: 2px; border-radius: 6px; animation: searchHitFlash 0.9s ease-out 2; }',
    '@keyframes searchHitFlash { 0% { background: var(--accent-soft, rgba(74,158,255,0.25)); } 100% { background: transparent; } }',
    '#settings-modal .settings-search-empty { display: none; text-align: center; padding: 40px 20px; color: var(--fg-dim, #9aa0a6); font-size: 13px; }',
    '#settings-modal .settings-search-empty.is-visible { display: block; }',
    '#settings-modal .settings-search-empty .empty-title { font-size: 14px; color: var(--fg, #e8eaed); margin-bottom: 6px; }',
    '#settings-modal .settings-tabs .tab.search-dim { opacity: 0.45; }',
  ].join('\n');

  let prevActivePanelId = null;  // 进入搜索前的 active 面板，清空搜索时恢复
  let forcedPanelId = null;      // 搜索中手动点 Tab 时的强制目标面板
  let applying = false;          // 正在应用过滤（防止 MutationObserver 自触发）
  let bound = false;             // 事件是否已绑定（幂等）
  let modalBound = false;        // 面板开关观察器是否已挂
  let observer = null;           // 监听面板内容变化（组件延迟注入时重算命中）
  const autoOpenedDetails = new Set(); // 记录搜索自动展开的 <details>，清空时恢复折叠

  // ── 作用域限定：全部 DOM 查询限定在 #settings-modal 内 ──

  function getModal() {
    return typeof document.getElementById === 'function' ? document.getElementById(MODAL_ID) : null;
  }

  function getScope() {
    return getModal() || document;
  }

  function queryScoped(selector) {
    const scope = getScope();
    return scope && typeof scope.querySelector === 'function' ? scope.querySelector(selector) : null;
  }

  function queryScopedAll(selector) {
    const scope = getScope();
    return scope && typeof scope.querySelectorAll === 'function'
      ? Array.prototype.slice.call(scope.querySelectorAll(selector))
      : [];
  }

  function getByIdScoped(id) {
    const modal = getModal();
    if (modal && typeof modal.querySelector === 'function') {
      return modal.querySelector('#' + id);
    }
    return typeof document.getElementById === 'function' ? document.getElementById(id) : null;
  }

  function getSettingsTabs() {
    const tabBar = queryScoped('.settings-tabs');
    if (tabBar && typeof tabBar.querySelectorAll === 'function') {
      return Array.prototype.slice.call(tabBar.querySelectorAll('.tab'));
    }
    return queryScopedAll('.settings-tabs .tab');
  }

  function isInsideModal(node) {
    const modal = getModal();
    if (!modal) return true;
    if (!node) return false;
    if (typeof modal.contains === 'function') return modal.contains(node);
    if (typeof node.closest === 'function') return !!node.closest('#' + MODAL_ID);
    let cur = node;
    while (cur) {
      if (cur === modal || cur.id === MODAL_ID) return true;
      cur = cur.parentNode || cur.parentElement;
    }
    return false;
  }

  function setSearchHidden(el, hidden) {
    if (!el) return;
    if (hidden) {
      if (typeof el.setAttribute === 'function') el.setAttribute(SEARCH_HIDDEN_ATTR, 'true');
      else if (el.dataset) el.dataset.searchHidden = 'true';
    } else {
      if (typeof el.removeAttribute === 'function') el.removeAttribute(SEARCH_HIDDEN_ATTR);
      else if (el.dataset) delete el.dataset.searchHidden;
    }
  }

  // ── 文本匹配 ──

  /** 取单元的可搜索文本：可见文本 + 输入框 placeholder/value + 输入框 id/name + data-keywords */
  function unitText(unit) {
    let text = unit.textContent || '';
    unit.querySelectorAll('input, select, textarea').forEach((el) => {
      if (el.placeholder) text += ' ' + el.placeholder;
      if (typeof el.value === 'string' && el.value) text += ' ' + el.value;
      if (el.id) text += ' ' + el.id;
      if (el.name) text += ' ' + el.name;
      if (el.tagName === 'SELECT' && el.selectedOptions && el.selectedOptions[0]) {
        text += ' ' + el.selectedOptions[0].textContent;
      }
    });
    if (unit.dataset && unit.dataset.keywords) text += ' ' + unit.dataset.keywords;
    return text;
  }

  /** 多关键词 AND 匹配（不区分大小写） */
  function matchesTerms(text, terms) {
    const hay = String(text || '').toLowerCase();
    return terms.every((t) => hay.indexOf(t) !== -1);
  }

  /** 收集面板内的可搜索单元，排除嵌套在其它单元里的（如 sl-group 内的 slider-row） */
  function collectUnits(root) {
    if (!root || !root.querySelectorAll) return [];
    return Array.prototype.slice.call(root.querySelectorAll(UNIT_SELECTOR)).filter((unit) => {
      const parent = unit.parentElement;
      return !(parent && parent.closest && parent.closest(UNIT_SELECTOR));
    });
  }

  // ── 显隐 / 高亮 ──

  function setUnitState(unit, matched) {
    // 改用 data-search-hidden 属性控制搜索过滤，绝不覆盖行内样式
    setSearchHidden(unit, !matched);
    unit.classList.toggle(HIT_CLASS, !!matched);
    if (matched) expandEnclosingDetails(unit);
  }

  /** 若命中项被 <details> 折叠包裹，则自动展开并记录以便清空搜索时还原 */
  function expandEnclosingDetails(unit) {
    let cur = unit && unit.parentElement;
    while (cur) {
      const tag = String(cur.tagName || cur.tag || '').toLowerCase();
      if (tag === 'details' && !cur.open) {
        cur.open = true;
        autoOpenedDetails.add(cur);
      }
      cur = cur.parentElement;
    }
  }

  /** 折叠此前由搜索自动展开的 <details>（不动用户手动展开的） */
  function restoreAutoOpenedDetails() {
    autoOpenedDetails.forEach((details) => {
      details.open = false;
    });
    autoOpenedDetails.clear();
  }

  function clearTabHints() {
    getSettingsTabs().forEach((tab) => {
      tab.classList.remove(DIM_CLASS);
    });
  }

  function updateTabHints(panelHits) {
    const hitByPanelId = new Map(panelHits.map((p) => [p.panel.id, p.hits]));
    getSettingsTabs().forEach((tab) => {
      const hits = hitByPanelId.get('tab-' + tab.dataset.tab) || 0;
      tab.classList.toggle(DIM_CLASS, hits === 0); // 无命中的 Tab 变暗，提示搜索已覆盖全部 Tab
    });
  }

  // ── Tab 切换 ──

  function activatePanel(panel) {
    if (!panel) return;
    const scope = (panel.closest && (panel.closest('#' + MODAL_ID) || panel.closest('.settings-modal'))) || getScope();
    const tabKey = (panel.id || '').replace(/^tab-/, '');
    if (scope && typeof scope.querySelectorAll === 'function') {
      scope.querySelectorAll('.tab-panel').forEach((p) => {
        p.classList.toggle('active', p === panel);
      });
    }
    getSettingsTabs().forEach((t) => {
      t.classList.toggle('active', t.dataset.tab === tabKey);
    });
    if (typeof window !== 'undefined' && typeof window.syncSettingsFooter === 'function') {
      window.syncSettingsFooter();
    }
  }

  function rememberActivePanel() {
    if (prevActivePanelId) return;
    const content = queryScoped('.settings-content');
    if (!content) return;
    const panels = Array.prototype.slice.call(content.querySelectorAll('.tab-panel'));
    const active = panels.filter((p) => p.classList && p.classList.contains('active'))[0] ||
      (typeof content.querySelector === 'function' ? content.querySelector('.tab-panel.active') : null);
    if (active && active.id) prevActivePanelId = active.id;
  }

  function restoreActivePanel() {
    if (!prevActivePanelId) return;
    const panel = getByIdScoped(prevActivePanelId);
    if (panel) activatePanel(panel);
    prevActivePanelId = null;
  }

  // ── 空状态提示 ──

  function ensureEmptyState(content) {
    let el = getByIdScoped(EMPTY_ID);
    if (!el) {
      el = document.createElement('div');
      el.className = 'settings-search-empty';
      el.id = EMPTY_ID;
      content.appendChild(el);
    }
    return el;
  }

  /** 文案用 textContent 写入（天然转义，防 XSS）；未变化时不重建 DOM，避免观察器抖动 */
  function setEmptyMessage(el, query) {
    const q = query ? String(query).slice(0, 60) : '';
    const msg = q ? '没有找到与「' + q + '」相关的设置项' : '';
    if (el.dataset.msg === msg) return;
    el.dataset.msg = msg;
    el.textContent = '';

    const title = document.createElement('div');
    title.className = 'empty-title';
    title.textContent = '无匹配设置';
    el.appendChild(title);

    if (msg) {
      const hint = document.createElement('div');
      hint.className = 'empty-hint';
      hint.textContent = msg;
      el.appendChild(hint);
    }
  }

  // ── 核心：应用过滤 ──

  function applySearch(query) {
    const content = queryScoped('.settings-content');
    if (!content) return;

    const raw = query == null ? '' : String(query);
    const terms = raw.toLowerCase().trim().split(/\s+/).filter(Boolean);
    const bar = getByIdScoped(BAR_ID);

    applying = true;
    try {
      if (bar) bar.classList.toggle(QUERY_CLASS, terms.length > 0);

      // 空查询：完全还原
      if (terms.length === 0) {
        resetState();
        return;
      }

      rememberActivePanel();
      restoreAutoOpenedDetails();
      const emptyEl = ensureEmptyState(content);
      const panels = Array.prototype.slice.call(content.querySelectorAll('.tab-panel'));
      const panelHits = [];

      // 遍历所有 Tab 面板（不只当前 Tab）
      panels.forEach((panel) => {
        let hits = 0;
        collectUnits(panel).forEach((unit) => {
          const ok = matchesTerms(unitText(unit), terms);
          setUnitState(unit, ok);
          if (ok) hits++;
        });
        panelHits.push({ panel: panel, hits: hits });
      });

      const total = panelHits.reduce((n, p) => n + p.hits, 0);

      if (total === 0) {
        panels.forEach((p) => {
          p.classList.remove('active');
          setSearchHidden(p, true);
        });
        setEmptyMessage(emptyEl, raw.trim());
        setSearchHidden(emptyEl, false);
        emptyEl.classList.add(VISIBLE_CLASS);
      } else {
        // 目标面板：搜索中手动点过 Tab 则优先；否则沿用当前 Tab（若其有命中），再否则第一个有命中的 Tab
        let target = null;
        if (forcedPanelId) {
          const forced = panelHits.filter((p) => p.panel.id === forcedPanelId && p.hits > 0)[0];
          if (forced) target = forced.panel;
        }
        forcedPanelId = null;
        if (!target) {
          const current = panels.filter((p) => p.classList && p.classList.contains('active'))[0] ||
            (typeof content.querySelector === 'function' ? content.querySelector('.tab-panel.active') : null);
          const currentHasHit = panelHits.some((p) => p.panel === current && p.hits > 0);
          target = currentHasHit ? current : panelHits.filter((p) => p.hits > 0)[0].panel;
        }

        activatePanel(target); // 自动切到命中项所在 Tab
        panelHits.forEach((p) => { setSearchHidden(p.panel, p.panel !== target); });
        emptyEl.classList.remove(VISIBLE_CLASS);
        setSearchHidden(emptyEl, true);
        scrollToFirstHit(target);
      }

      updateTabHints(panelHits);
    } finally {
      applying = false;
    }
  }

  function scrollToFirstHit(panel) {
    const unit = collectUnits(panel).filter((u) => u.classList.contains(HIT_CLASS))[0];
    if (!unit) return;
    try {
      unit.scrollIntoView({ block: 'nearest' }); // 老内核不支持参数时忽略
    } catch (e) { /* 忽略 */ }
  }

  /** 还原到搜索前的状态（显示 / 高亮 / Tab / 空状态） */
  function resetState() {
    const content = queryScoped('.settings-content');
    if (content) {
      collectUnits(content).forEach((unit) => {
        unit.classList.remove(HIT_CLASS);
        setSearchHidden(unit, false);
      });
      content.querySelectorAll('.tab-panel').forEach((p) => { setSearchHidden(p, false); });
    }

    const emptyEl = getByIdScoped(EMPTY_ID);
    if (emptyEl) {
      emptyEl.classList.remove(VISIBLE_CLASS);
      setSearchHidden(emptyEl, true);
      emptyEl.textContent = '';
      emptyEl.dataset.msg = '';
    }

    clearTabHints();
    restoreAutoOpenedDetails();
    restoreActivePanel();

    const bar = getByIdScoped(BAR_ID);
    if (bar) bar.classList.remove(QUERY_CLASS);
  }

  function clearSettingsSearch() {
    const input = getByIdScoped(INPUT_ID);
    if (input) input.value = '';
    resetState();
  }

  // ── 样式兜底 ──

  function searchStylesPresent() {
    const host = getModal() || document.body;
    if (!host) return true;
    try {
      const probe = document.createElement('div');
      probe.className = 'settings-search';
      probe.style.position = 'absolute';
      probe.style.left = '-9999px';
      host.appendChild(probe);
      const present = getComputedStyle(probe).display === 'flex';
      probe.remove();
      return present;
    } catch (e) {
      return true; // 探测失败就不注入，避免样式重复
    }
  }

  function injectFallbackStyles() {
    if (document.getElementById(FALLBACK_STYLE_ID)) return;
    if (searchStylesPresent()) return;
    if (!document.head) return;
    const style = document.createElement('style');
    style.id = FALLBACK_STYLE_ID;
    style.textContent = FALLBACK_CSS;
    document.head.appendChild(style);
  }

  // ── 事件绑定（全部委托到 document，并校验目标位于 #settings-modal 内） ──

  function bindSearchEvents() {
    if (bound) return;
    bound = true;

    // 实时过滤
    document.addEventListener('input', (e) => {
      const t = e.target;
      if (!t || t.id !== INPUT_ID || !isInsideModal(t)) return;
      applySearch(t.value);
    });

    // Esc：清空并失焦（capture 阶段 + 阻断传播，避免同一次按键又触发「Esc 关闭弹窗」）
    document.addEventListener('keydown', (e) => {
      const t = e.target;
      if (!t || t.id !== INPUT_ID || e.key !== 'Escape' || !isInsideModal(t)) return;
      e.stopPropagation();
      clearSettingsSearch();
      if (t.blur) t.blur();
    }, true);

    // 清空按钮
    document.addEventListener('click', (e) => {
      const btn = e.target && e.target.closest ? e.target.closest('#' + CLEAR_ID) : null;
      if (!btn || !isInsideModal(btn)) return;
      e.preventDefault();
      clearSettingsSearch();
      const input = getByIdScoped(INPUT_ID);
      if (input) input.focus();
    });

    // 搜索状态下点 Tab：强制切到该 Tab 并重算
    document.addEventListener('click', (e) => {
      const tab = e.target && e.target.closest ? e.target.closest('.settings-tabs .tab') : null;
      if (!tab || !tab.dataset.tab || !isInsideModal(tab)) return;
      const input = getByIdScoped(INPUT_ID);
      if (!input || !input.value.trim()) return;
      forcedPanelId = 'tab-' + tab.dataset.tab;
      applySearch(input.value);
    });
  }

  /** 设置面板每次打开时重置搜索（避免残留过滤状态） */
  function bindModalObserver() {
    if (modalBound || typeof MutationObserver === 'undefined') return;
    const modal = getModal();
    if (!modal) return;
    modalBound = true;
    let wasOpen = modal.classList.contains('open');
    new MutationObserver(() => {
      const isOpen = modal.classList.contains('open');
      if (isOpen && !wasOpen) {
        const input = getByIdScoped(INPUT_ID);
        if (input) input.value = '';
        resetState();
        observeContent();
      }
      wasOpen = isOpen;
    }).observe(modal, { attributes: true, attributeFilter: ['class'] });
  }

  /** 面板内容被动态注入（如 settings-general / settings-llm 组件）时，用当前关键词重算命中 */
  function observeContent() {
    if (typeof MutationObserver === 'undefined') return;
    const content = queryScoped('.settings-content');
    if (!content) return;
    if (observer && observer._target === content) return; // 已观察同一节点
    if (observer) observer.disconnect();
    observer = new MutationObserver(() => {
      if (applying) return;
      const input = getByIdScoped(INPUT_ID);
      if (!input || !input.value.trim()) return;
      applySearch(input.value);
    });
    observer._target = content;
    observer.observe(content, { childList: true, subtree: true });
  }

  /** 组装层延迟注入设置面板时的兜底：面板一出现就补做初始化 */
  function watchForPanel() {
    if (queryScoped('.settings-content')) return;
    if (typeof MutationObserver === 'undefined' || !document.body) return;
    const mo = new MutationObserver(() => {
      if (!queryScoped('.settings-content')) return;
      mo.disconnect();
      boot();
    });
    mo.observe(document.body, { childList: true, subtree: true });
  }

  // ── 初始化 ──

  function initSettingsSearch() {
    injectFallbackStyles();
    bindSearchEvents();
    bindModalObserver();
    observeContent();
    watchForPanel();
    const input = getByIdScoped(INPUT_ID);
    if (input && input.value) applySearch(input.value); // 重新挂载后延续已有关键词
  }

  // 对外暴露（供组装层或其它模块调用）
  window.initSettingsSearch = initSettingsSearch;
  window.applySettingsSearch = applySearch;
  window.resetSettingsSearch = resetState;
  window.clearSettingsSearch = clearSettingsSearch;

  function boot() {
    try {
      initSettingsSearch();
    } catch (e) {
      console.warn('[settings-search] 初始化失败（设置面板仍可正常使用）:', e && e.message);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
