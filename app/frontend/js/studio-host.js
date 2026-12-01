/* 专业工作台共用的主画布、标签与保活生命周期。 */
(() => {
  'use strict';

  const el = id => document.getElementById(id);
  const canEmbed = () => Boolean(el('view-studio'));
  const kept = new Map();
  const order = [];
  let active = null;
  let previousView = 'home';
  let mounting = false;
  let closing = false;

  function installStyles() {
    if (el('ra-studio-host-styles')) return;
    const style = document.createElement('style');
    style.id = 'ra-studio-host-styles';
    style.textContent = `
      #view-studio {
        flex: 1;
        min-height: 0;
        min-width: 0;
        overflow: hidden;
        padding: 0;
        container: studio-canvas / inline-size;
      }
      #view-studio:not(.hidden) {
        display: flex;
        flex-direction: column;
      }
      #studio-keepalive-bar {
        box-sizing: border-box;
        display: flex;
        align-items: center;
        gap: 4px;
        height: 34px;
        padding: 4px 12px;
        border-bottom: 1px solid var(--cursor-hairline, var(--border));
        background: var(--bg-elevated);
        overflow-x: auto;
        flex: none;
      }
      #studio-keepalive-bar[hidden] { display: none !important; }
      .ra-studio-tab {
        display: inline-flex;
        align-items: center;
        flex: none;
        box-sizing: border-box;
        height: 26px;
        border: 1px solid var(--border);
        border-radius: 6px;
        color: var(--fg);
      }
      .ra-studio-tab[aria-selected="true"] {
        background: var(--bg);
        border-color: var(--border-strong);
        color: var(--fg-strong);
        font-weight: 600;
      }
      .ra-studio-tab button {
        height: 100%;
        border: 0;
        border-radius: 5px;
        padding: 0 7px;
        background: transparent;
        color: inherit;
        font: inherit;
        font-size: 12px;
        cursor: pointer;
      }
      .ra-studio-tab .ra-studio-tab-close { font-size: 15px; }
      .ra-studio-tab button:hover { background: var(--bg-hover); }
      .ra-studio-tab button:focus-visible {
        outline: 2px solid var(--focus-ring, var(--accent));
        outline-offset: -2px;
      }
      #studio-canvas-stack {
        flex: 1 1 auto;
        min-height: 0;
        min-width: 0;
        display: flex;
        flex-direction: column;
        overflow: hidden;
      }
      #view-studio > .ra-studio-embedded,
      #studio-canvas-stack > .ra-studio-embedded {
        position: static !important;
        inset: auto !important;
        display: flex !important;
        flex-direction: column !important;
        flex: 1 1 auto !important;
        width: 100% !important;
        max-width: none !important;
        height: 100% !important;
        max-height: none !important;
        margin: 0 !important;
        border: 0 !important;
        border-radius: 0 !important;
        box-shadow: none !important;
        background: var(--bg) !important;
        overflow: hidden !important;
        min-height: 0;
        min-width: 0;
      }
      #view-studio > .ra-studio-embedded[hidden],
      #studio-canvas-stack > .ra-studio-embedded[hidden],
      #studio-canvas-stack > .ra-studio-embedded[data-studio-suspended="true"] {
        display: none !important;
      }
    `;
    document.head.appendChild(style);
  }

  function fallbackView(name) {
    for (const panel of document.querySelectorAll('[data-view-panel]')) {
      panel.classList.toggle('hidden', panel.dataset.viewPanel !== name);
    }
    for (const id of ['messages', 'composer']) el(id)?.classList.toggle('hidden', name !== 'chat');
    if (document.body) document.body.dataset.activeView = name;
    if (typeof CustomEvent === 'function') {
      window.dispatchEvent?.(new CustomEvent('activity-changed', {detail: {name}}));
    }
  }

  function clearNav(button) {
    button?.classList.remove('active');
    button?.removeAttribute('aria-current');
  }

  function rememberView() {
    const view = document.body?.dataset.activeView || window.Chat?.currentView || 'home';
    if (view !== 'studio' && !view.startsWith('studio:')) previousView = view;
  }

  function canvas() {
    const existing = el('studio-canvas-stack');
    if (existing) return existing;
    const host = el('view-studio');
    const bar = document.createElement('nav');
    bar.id = 'studio-keepalive-bar';
    bar.className = 'ra-studio-tabbar';
    bar.setAttribute('role', 'tablist');
    bar.setAttribute('aria-label', '已打开的专业工作台');
    bar.hidden = true;
    const stack = document.createElement('div');
    stack.id = 'studio-canvas-stack';
    stack.className = 'ra-studio-stack';
    host.appendChild(bar);
    host.appendChild(stack);
    return stack;
  }

  function makeTab(entry) {
    const {id, title, element} = entry;
    const pill = document.createElement('div');
    pill.className = 'ra-studio-tab';
    pill.setAttribute('role', 'presentation');
    const tab = document.createElement('button');
    tab.type = 'button';
    tab.className = 'ra-studio-tab-btn';
    tab.setAttribute('role', 'tab');
    if (element.id) tab.setAttribute('aria-controls', element.id);
    tab.textContent = title;
    tab.addEventListener('click', () => resume(id));
    tab.addEventListener('keydown', event => {
      const ids = [...kept.keys()];
      const index = ids.indexOf(id);
      let next;
      switch (event.key) {
        case 'ArrowLeft': next = ids[(index + ids.length - 1) % ids.length]; break;
        case 'ArrowRight': next = ids[(index + 1) % ids.length]; break;
        case 'Home': next = ids[0]; break;
        case 'End': next = ids[ids.length - 1]; break;
        case 'Delete': event.preventDefault(); closeStudio(id); return;
        default: return;
      }
      event.preventDefault();
      if (resume(next)) focusActiveTab();
    });
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'ra-studio-tab-close';
    close.setAttribute('aria-label', '关闭 ' + title);
    close.textContent = '×';
    close.addEventListener('click', () => closeStudio(id));
    pill.appendChild(tab);
    pill.appendChild(close);
    return pill;
  }

  function renderTabs() {
    const bar = el('studio-keepalive-bar');
    if (!bar) return;
    bar.hidden = kept.size === 0;
    for (const entry of kept.values()) {
      if (!entry.tab) entry.tab = bar.appendChild(makeTab(entry));
      const selected = String(active === entry);
      entry.tab.setAttribute('aria-selected', selected);
      const button = entry.tab.firstChild;
      button.setAttribute('aria-selected', selected);
      button.tabIndex = active === entry ? 0 : -1;
    }
  }

  function focusActiveTab() {
    active?.tab?.firstChild.focus();
  }

  function focusAfterClose(restoreView) {
    if (active) focusActiveTab();
    else if (restoreView) document.querySelector('[aria-current="page"]')?.focus();
  }

  function activate(entry) {
    const {id, title, navId} = entry;
    active = entry;
    const index = order.indexOf(id);
    if (index !== -1) order.splice(index, 1);
    order.unshift(id);

    if (document.body?.dataset.activeView !== 'studio:' + id) {
      mounting = true;
      try {
        if (window.Chat?.setActivity) window.Chat.setActivity('studio');
        else if (window.setActivity) window.setActivity('studio');
        else fallbackView('studio');
      } finally {
        mounting = false;
      }
    }
    if (document.body) document.body.dataset.activeView = id ? 'studio:' + id : 'studio';
    const pageTitle = el('shell-page-title');
    if (pageTitle) pageTitle.textContent = title || '专业工作台';
    document.querySelectorAll('.activity-btn, [data-activity], .shell-studio-btn').forEach(clearNav);
    if (navId) {
      el(navId)?.classList.add('active');
      el(navId)?.setAttribute('aria-current', 'page');
    }
    document.body?.classList.remove('shell-nav-open');
    el('shell-nav-toggle')?.setAttribute('aria-expanded', 'false');
    renderTabs();
  }

  function reveal(element) {
    element.hidden = false;
    delete element.dataset.studioSuspended;
  }

  function mount(element, {id = '', title = '专业工作台', navId = '', onClose, onSuspend, onResume} = {}) {
    if (!canEmbed() || closing) return false;
    rememberView();
    if (active && active.element !== element) suspendActive();
    const stale = kept.get(id);
    if (stale && stale.element !== element) closeStudio(id, {switching: true});

    installStyles();
    const stack = canvas();
    element.classList.add('ra-studio-embedded');
    element.dataset.studioEmbedded = 'true';
    element.dataset.studioId = id;
    element.removeAttribute('aria-modal');
    element.removeAttribute('open');
    if (!element.getAttribute('role')) element.setAttribute('role', 'region');
    reveal(element);
    if (element.parentNode !== stack) stack.appendChild(element);
    const entry = {id, title, navId, element, onClose, onSuspend, onResume, tab: kept.get(id)?.tab};
    kept.set(id, entry);
    activate(entry);
    return true;
  }

  function resume(id, options) {
    if (!canEmbed() || !id || !kept.has(id) || closing) return false;
    const entry = kept.get(id);
    if (!entry.element.isConnected) {
      closeStudio(id, {switching: true});
      return false;
    }
    rememberView();
    if (active && active !== entry) suspendActive();
    reveal(entry.element);
    activate(entry);
    entry.onResume?.(options);
    return true;
  }

  function restorePrevious() {
    for (const id of [...order]) {
      if (resume(id)) return;
    }
    const target = previousView || 'home';
    if (['discovery', 'reports', 'tasks'].includes(target) && window.ResearchShell?.open) {
      window.ResearchShell.open(target);
    } else if (window.setActivity) window.setActivity(target);
    else if (window.Chat?.setActivity) window.Chat.setActivity(target);
    else fallbackView(target);
  }

  function unmount(element, {restoreView = true} = {}) {
    const entry = kept.get(element?.dataset.studioId);
    const hadFocus = entry?.tab?.contains(document.activeElement) || element?.contains(document.activeElement);
    element?.remove?.();
    if (!entry || entry.element !== element) return;
    kept.delete(entry.id);
    order.splice(order.indexOf(entry.id), 1);
    entry.tab?.remove();
    const wasActive = active === entry;
    if (wasActive) {
      clearNav(el(entry.navId));
      active = null;
    }
    renderTabs();
    if (wasActive && restoreView && !closing) restorePrevious();
    if (hadFocus && !closing) focusAfterClose(wasActive && restoreView);
  }

  function closeStudio(id, {switching = false} = {}) {
    const entry = kept.get(id);
    if (!entry || closing) return;
    const restoreView = !switching && active === entry;
    const hadFocus = entry.tab?.contains(document.activeElement) || entry.element.contains(document.activeElement);
    closing = true;
    try {
      entry.onClose?.({switching: !restoreView});
    } finally {
      if (kept.get(id) === entry) unmount(entry.element, {restoreView: false});
      closing = false;
      if (restoreView) restorePrevious();
      if (hadFocus) focusAfterClose(restoreView);
    }
  }

  function closeActive(options) {
    if (active) closeStudio(active.id, options);
  }

  function suspendActive() {
    if (!active || closing) return;
    const entry = active;
    if (typeof entry.onSuspend !== 'function') return closeActive({switching: true});
    entry.element.hidden = true;
    entry.element.dataset.studioSuspended = 'true';
    active = null;
    clearNav(el(entry.navId));
    entry.onSuspend();
    renderTabs();
  }

  function isMounted(element) {
    return Boolean(element && active?.element === element && element.isConnected && !element.hidden);
  }

  const isKept = id => Boolean(id && kept.get(id)?.element.isConnected);
  const listKept = () => [...kept.values()].map(({id, title}) => ({id, title, active: active?.id === id}));

  function current() {
    if (!active) return null;
    const {id, title, navId} = active;
    return {id, title, navId};
  }

  window.StudioHost = {canEmbed, mount, unmount, resume, isMounted, isKept, listKept, current, closeActive, closeStudio, suspendActive};
  window.addEventListener('activity-changed', event => {
    const name = event.detail?.name;
    if (!mounting && name && name !== 'studio' && active) suspendActive();
  });
})();
