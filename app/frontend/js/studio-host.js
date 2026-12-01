/* 专业工作台共用的主画布与关闭生命周期。 */
(() => {
  'use strict';

  const el = id => document.getElementById(id);
  const canEmbed = () => Boolean(el('view-studio'));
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
      #view-studio > .ra-studio-embedded {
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

  function mount(element, {id, title, navId = '', onClose} = {}) {
    const host = el('view-studio');
    if (!host || closing) return false;
    const view = document.body?.dataset.activeView || window.Chat?.currentView || 'home';
    if (view !== 'studio' && !view.startsWith('studio:')) previousView = view;
    if (active && active.element !== element) closeActive({switching: true});

    installStyles();
    element.classList.add('ra-studio-embedded');
    element.dataset.studioEmbedded = 'true';
    element.dataset.studioId = id || '';
    element.removeAttribute('aria-modal');
    element.removeAttribute('open');
    if (!element.getAttribute('role')) element.setAttribute('role', 'region');
    if (typeof host.replaceChildren === 'function') host.replaceChildren(element);
    else {
      for (const child of Array.from(host.children)) child.remove();
      host.appendChild(element);
    }
    active = {element, id, title, navId, onClose};

    mounting = true;
    try {
      if (window.Chat?.setActivity) window.Chat.setActivity('studio');
      else if (window.setActivity) window.setActivity('studio');
      else fallbackView('studio');
    } finally {
      mounting = false;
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
    return true;
  }

  function unmount(element, {restoreView = true} = {}) {
    element?.remove?.();
    if (!active || active.element !== element) return;
    if (active.navId) clearNav(el(active.navId));
    active = null;
    if (!restoreView) return;

    const target = previousView || 'home';
    if (['discovery', 'reports', 'tasks'].includes(target) && window.ResearchShell?.open) {
      window.ResearchShell.open(target);
    } else if (window.setActivity) window.setActivity(target);
    else if (window.Chat?.setActivity) window.Chat.setActivity(target);
    else fallbackView(target);
  }

  function closeActive({switching = false} = {}) {
    if (!active || closing) return;
    const prev = active;
    closing = true;
    try {
      prev.onClose?.({switching});
    } finally {
      closing = false;
      if (active === prev) unmount(prev.element, {restoreView: !switching});
    }
  }

  function isMounted(element) {
    return Boolean(element && active?.element === element && element.isConnected);
  }

  function current() {
    if (!active) return null;
    const {id, title, navId} = active;
    return {id, title, navId};
  }

  window.StudioHost = {canEmbed, mount, unmount, isMounted, current, closeActive};
  window.addEventListener('activity-changed', event => {
    if (mounting || event.detail?.name === 'studio') return;
    if (isMounted(active?.element)) closeActive({switching: true});
  });
})();
