/* 专业工作台共用的主画布、标签与保活生命周期。 */
(() => {
  'use strict';

  const el = id => document.getElementById(id);
  const canEmbed = () => Boolean(el('view-studio'));
  const GROUP_ORDER = ['core', 'agents', 'quota'];
  const GROUP_LABELS = {core: '核心工作台', agents: '智能体与多方案', quota: '配额与效率'};
  const kept = new Map();
  const order = [];
  let active = null;
  let previousView = 'home';
  let mounting = false;
  let closing = false;
  let switcherEventsBound = false;
  let registryBound = false;

  function installStyles() {
    // 宿主样式已外置至 app/frontend/css/studio-host.css，此处仅保留轻量空节点以兼容既有挂载校验。
    if (!document.head || el('ra-studio-host-styles')) return;
    const style = document.createElement('style');
    style.id = 'ra-studio-host-styles';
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

  function keptIdFor(studio) {
    if (!studio) return '';
    if (studio.id && kept.has(studio.id)) return studio.id;
    if (studio.studioId && kept.has(studio.studioId)) return studio.studioId;
    if (studio.popoverId && kept.has(studio.popoverId)) return studio.popoverId;
    return '';
  }

  function listAvailable() {
    const registered = typeof window.RAShellRegistry?.listStudios === 'function'
      ? window.RAShellRegistry.listStudios()
      : [];
    const seen = new Set();
    const items = [];
    for (const studio of registered) {
      if (!studio?.id || seen.has(studio.id)) continue;
      if (typeof studio.available === 'function' && !studio.available()) continue;
      seen.add(studio.id);
      const mountedId = keptIdFor(studio);
      items.push(Object.freeze({
        id: studio.id,
        studioId: studio.studioId || studio.id,
        title: studio.title || studio.id,
        navId: studio.navId || '',
        popoverId: studio.popoverId || studio.id,
        popoverLabel: studio.popoverLabel || studio.title || studio.id,
        popoverGroup: studio.popoverGroup || 'agents',
        order: studio.order ?? null,
        open: typeof studio.open === 'function' ? studio.open : null,
        kept: Boolean(mountedId),
        active: Boolean(mountedId && active?.id === mountedId),
      }));
    }
    return Object.freeze(items);
  }

  function closeSwitcherMenu(restoreFocus = false) {
    const menu = el('studio-switcher-menu');
    const trigger = el('studio-switcher-btn');
    if (menu) menu.hidden = true;
    trigger?.setAttribute('aria-expanded', 'false');
    if (restoreFocus) trigger?.focus();
  }

  function openStudioFromSwitcher(studio) {
    closeSwitcherMenu();
    const mountedId = keptIdFor(studio);
    if (mountedId && active?.id === mountedId) {
      focusActiveTab();
      return true;
    }
    if (mountedId && resume(mountedId)) return true;
    if (typeof studio?.open === 'function') {
      studio.open();
      return true;
    }
    return false;
  }

  function renderSwitcherMenu() {
    const menu = el('studio-switcher-menu');
    if (!menu) return;
    menu.textContent = '';
    const available = listAvailable();
    const items = available.length ? available : listKept().map(entry => ({
      id: entry.id,
      studioId: entry.id,
      title: entry.title,
      popoverLabel: entry.title,
      popoverGroup: 'core',
      kept: true,
      active: entry.active,
      open: null,
    }));
    if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'ra-studio-switcher-empty';
      empty.textContent = '暂无可用专业工作台';
      menu.appendChild(empty);
      return;
    }
    const groups = new Map();
    for (const studio of items) {
      const group = studio.popoverGroup || 'agents';
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(studio);
    }
    const orderedKeys = [
      ...GROUP_ORDER.filter(key => groups.has(key)),
      ...[...groups.keys()].filter(key => !GROUP_ORDER.includes(key)),
    ];
    for (const key of orderedKeys) {
      if (orderedKeys.length > 1) {
        const heading = document.createElement('div');
        heading.className = 'ra-studio-switcher-group';
        heading.setAttribute('role', 'presentation');
        heading.textContent = GROUP_LABELS[key] || key;
        menu.appendChild(heading);
      }
      for (const studio of groups.get(key)) {
        const option = document.createElement('button');
        option.type = 'button';
        option.className = 'ra-studio-switcher-item';
        option.setAttribute('role', 'menuitem');
        option.dataset.studioSwitchId = studio.id;
        option.dataset.active = String(studio.active);
        option.dataset.kept = String(studio.kept);
        const label = document.createElement('span');
        label.textContent = studio.popoverLabel || studio.title;
        option.appendChild(label);
        if (studio.active || studio.kept) {
          const badge = document.createElement('span');
          badge.className = 'ra-studio-switcher-state';
          badge.textContent = studio.active ? '当前' : '已打开';
          option.appendChild(badge);
        }
        option.addEventListener('click', () => openStudioFromSwitcher(studio));
        menu.appendChild(option);
      }
    }
  }

  function openSwitcherMenu(focusFirst = false) {
    const menu = el('studio-switcher-menu');
    const trigger = el('studio-switcher-btn');
    if (!menu || !trigger) return;
    renderSwitcherMenu();
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    if (focusFirst) menu.querySelector('[role="menuitem"]')?.focus();
  }

  function toggleSwitcherMenu() {
    const menu = el('studio-switcher-menu');
    if (!menu) return;
    if (menu.hidden) openSwitcherMenu(false);
    else closeSwitcherMenu();
  }

  function bindSwitcherEvents() {
    if (!registryBound && typeof window.RAShellRegistry?.onChange === 'function') {
      registryBound = true;
      window.RAShellRegistry.onChange(event => {
        if (event?.kind === 'studio' && el('studio-switcher-menu') && !el('studio-switcher-menu').hidden) {
          renderSwitcherMenu();
        }
      });
    }
    if (switcherEventsBound) return;
    switcherEventsBound = true;
    document.addEventListener?.('click', event => {
      const wrap = el('studio-switcher-wrap');
      const menu = el('studio-switcher-menu');
      if (!menu || menu.hidden) return;
      if (wrap && event?.target && wrap.contains?.(event.target)) return;
      closeSwitcherMenu();
    });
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

    const back = document.createElement('button');
    back.type = 'button';
    back.id = 'studio-back-btn';
    back.className = 'ra-studio-back-btn';
    back.textContent = '← 返回';
    back.setAttribute('aria-label', '返回上一页面');
    back.addEventListener('click', () => returnToPrevious());

    const tabsSlot = document.createElement('div');
    tabsSlot.id = 'studio-keepalive-tabs';
    tabsSlot.className = 'ra-studio-tabs';
    tabsSlot.setAttribute('role', 'presentation');

    const switcherWrap = document.createElement('div');
    switcherWrap.id = 'studio-switcher-wrap';
    switcherWrap.className = 'ra-studio-switcher';
    switcherWrap.setAttribute('role', 'presentation');

    const switcherBtn = document.createElement('button');
    switcherBtn.type = 'button';
    switcherBtn.id = 'studio-switcher-btn';
    switcherBtn.className = 'ra-studio-switcher-btn';
    switcherBtn.textContent = '+ 切换工作台 ▾';
    switcherBtn.setAttribute('aria-haspopup', 'menu');
    switcherBtn.setAttribute('aria-expanded', 'false');
    switcherBtn.setAttribute('aria-controls', 'studio-switcher-menu');
    switcherBtn.addEventListener('click', () => toggleSwitcherMenu());
    switcherBtn.addEventListener('keydown', event => {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        openSwitcherMenu(true);
      } else if (event.key === 'Escape' && !switcherMenu.hidden) {
        event.preventDefault();
        event.stopPropagation?.();
        closeSwitcherMenu(true);
      }
    });

    const switcherMenu = document.createElement('div');
    switcherMenu.id = 'studio-switcher-menu';
    switcherMenu.className = 'ra-studio-switcher-menu';
    switcherMenu.setAttribute('role', 'menu');
    switcherMenu.setAttribute('aria-label', '切换专业工作台');
    switcherMenu.hidden = true;
    switcherMenu.addEventListener('keydown', event => {
      const menuItems = [...switcherMenu.querySelectorAll('[role="menuitem"]')];
      const idx = menuItems.indexOf(document.activeElement);
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation?.();
        closeSwitcherMenu(true);
      } else if (event.key === 'ArrowDown' && menuItems.length) {
        event.preventDefault();
        menuItems[(idx + 1) % menuItems.length].focus();
      } else if (event.key === 'ArrowUp' && menuItems.length) {
        event.preventDefault();
        menuItems[(idx - 1 + menuItems.length) % menuItems.length].focus();
      } else if (event.key === 'Home' && menuItems.length) {
        event.preventDefault();
        menuItems[0].focus();
      } else if (event.key === 'End' && menuItems.length) {
        event.preventDefault();
        menuItems[menuItems.length - 1].focus();
      }
    });

    switcherWrap.appendChild(switcherBtn);
    switcherWrap.appendChild(switcherMenu);
    bar.appendChild(back);
    bar.appendChild(tabsSlot);
    bar.appendChild(switcherWrap);
    bindSwitcherEvents();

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
    const tabsSlot = el('studio-keepalive-tabs') || bar;
    bar.classList?.toggle?.('is-single-studio', kept.size === 1);
    bar.hidden = kept.size === 0;
    if (bar.hidden) closeSwitcherMenu();
    for (const entry of kept.values()) {
      if (!entry.tab) entry.tab = tabsSlot.appendChild(makeTab(entry));
      const selected = String(active === entry);
      entry.tab.setAttribute('aria-selected', selected);
      const button = entry.tab.firstChild;
      button.setAttribute('aria-selected', selected);
      button.tabIndex = active === entry ? 0 : -1;
    }
    const menu = el('studio-switcher-menu');
    if (menu && !menu.hidden) renderSwitcherMenu();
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
    const view = id ? 'studio:' + id : 'studio';
    if (document.body) document.body.dataset.activeView = view;
    const pageTitle = el('shell-page-title');
    if (pageTitle) pageTitle.textContent = title || '专业工作台';
    document.querySelectorAll('.activity-btn, [data-activity], .shell-studio-btn').forEach(clearNav);
    const navButton = (navId && el(navId)) || [...document.querySelectorAll('[data-studio-view]')]
      .find(button => button.dataset.studioView === id);
    navButton?.classList.add('active');
    navButton?.setAttribute('aria-current', 'page');
    if (document.body?.classList?.contains?.('shell-nav-open')) window.ResearchShell?.toggleSidebar?.();
    else {
      document.body?.classList?.remove?.('shell-nav-open');
      el('shell-nav-toggle')?.setAttribute('aria-expanded', 'false');
    }
    window.ProjectContext?.syncActiveHighlight?.(view);
    renderTabs();
  }

  function reveal(element) {
    element.hidden = false;
    delete element.dataset.studioSuspended;
  }

  function mount(element, options = {}) {
    const id = options.id ?? '';
    const registered = id
      ? (window.RAShellRegistry?.getStudio?.(id)
        || (typeof window.RAShellRegistry?.listStudios === 'function'
          ? window.RAShellRegistry.listStudios().find(studio => studio.studioId === id)
          : null))
      : null;
    const title = options.title || registered?.title || '专业工作台';
    const navId = options.navId !== undefined ? options.navId : (registered?.navId || '');
    const {onClose, onSuspend, onResume} = options;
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

  function navigateBack() {
    const target = previousView || 'home';
    if (['discovery', 'reports', 'tasks'].includes(target) && window.ResearchShell?.open) {
      window.ResearchShell.open(target);
    } else if (window.setActivity) window.setActivity(target);
    else if (window.Chat?.setActivity) window.Chat.setActivity(target);
    else fallbackView(target);
  }

  function restorePrevious() {
    for (const id of [...order]) {
      if (resume(id)) return;
    }
    navigateBack();
  }

  function returnToPrevious() {
    closeSwitcherMenu();
    if (active) suspendActive();
    navigateBack();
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
    closeSwitcherMenu();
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

  window.StudioHost = {
    canEmbed, mount, unmount, resume, isMounted, isKept, listKept, listAvailable,
    current, closeActive, closeStudio, suspendActive, returnToPrevious,
  };
  window.addEventListener('activity-changed', event => {
    const name = event.detail?.name;
    if (!mounting && name && name !== 'studio' && active) suspendActive();
  });
})();
