/* 在工作台旁停靠同一套科研对话节点。 */
(function () {
  'use strict';

  const WIDTH_KEY = 'ra_copilot_width_v1';
  const MIN_WIDTH = 320;
  const MAX_WIDTH = 580;
  const DEFAULT_WIDTH = 400;
  const WORKSPACE_MIN_WIDTH = 420;
  const RESIZER_WIDTH = 4;
  const DEFAULT_TOP = 52;
  const CHAT_IDS = ['designer-banner', 'messages', 'composer'];
  const PROJECT_VIEWS = new Set([
    'projects', 'reading', 'ideas', 'workflows', 'reports', 'studio:code', 'studio:paper', 'studio:figure',
  ]);
  const LABELS = new Map(Object.entries({
    home: '今天', projects: '课题与关注方向', discovery: '每日发现',
    reading: '阅读', papers: '论文库与笔记', files: '文件索引',
    ideas: '构思', workflows: '研究执行', reports: '汇报',
    tasks: '代办与面板', history: '对话历史', skills: '技能工具',
    proactive: '代办与面板', chat: '科研对话',
    studio: '专业工作台', 'studio:gpu': '服务器 GPU', 'studio:paper': '论文精修',
    'studio:figure': '论文配图', 'studio:code': '代码工作台', 'studio:superagent': 'SuperAgent 总控',
    'studio:multi-option': '多方案对比', 'studio:workspace-harness': '领域自进化',
    'studio:token-efficiency': 'Token 效率分析',
  }));
  const PROACTIVE_VIEWS = new Map([
    ['papers', 'discovery'], ['daily', 'reports'], ['weekly', 'reports'],
    ['tasks', 'tasks'], ['projects', 'projects'],
  ]);
  const PAPER_PROMPTS = ['总结当前筛选论文空白', '对比这些论文方法差异'];
  const DEFAULT_PROMPTS = ['梳理当前页面下一步', '帮我检索相关最新论文'];
  const PROMPTS = new Map(Object.entries({
    workflows: ['检查当前工作流漏洞', '推荐补充人工拍板节点'],
    papers: PAPER_PROMPTS,
    reading: PAPER_PROMPTS,
    reports: ['把本期汇报提炼为组会 3 条结论', '列出本期进展、风险和下周重点'],
    projects: ['基于课题目标规划下周实验', '梳理当前课题待验证的假设'],
    ideas: ['梳理当前构思的关键假设', '为这个想法提出可验证的实验'],
    studio: DEFAULT_PROMPTS,
    'studio:gpu': ['检查当前 GPU 占卡与防封号状态', '生成合规的多卡训练启动命令'],
    'studio:paper': ['从审稿人视角挑出当前段落硬伤', '帮我润色这段摘要并精简篇幅'],
    'studio:figure': ['为当前实验数据推荐最合适图型', '核查图表色盲安全与期刊排版规范'],
    'studio:code': ['审查当前代码 Diff 的潜在风险', '为这次改动补充关键单元测试'],
    'studio:superagent': ['把科研目标拆成并行 Worker 任务', '帮我复核待审批收件箱里的风险项'],
    'studio:multi-option': ['对比候选方案的核心取舍与风险', '融合各方案优点生成执行清单'],
    'studio:workspace-harness': ['从导入论文提炼本领域审稿红线', '推荐适合当前课题的界面模板'],
    'studio:token-efficiency': ['定位当前最耗 Token 的环节', '如何把缓存命中率保持在 95% 以上'],
  }));

  const el = id => document.getElementById(id);
  let toggleButton, dock, resizer, chatSlot, badge, prompts, shellObserver, layoutObserver;
  let placements = [];
  let activeView, renderedView;
  let width = DEFAULT_WIDTH;
  let preferredWidth = DEFAULT_WIDTH;
  let drag;

  function contextForView(view) {
    return {
      label: LABELS.get(view) || '科研助手',
      prompts: [...(PROMPTS.get(view) || DEFAULT_PROMPTS)],
    };
  }

  function clampWidth(value, maxWidth = MAX_WIDTH) {
    const pixels = value == null || value === '' ? DEFAULT_WIDTH : Number(value);
    const limit = Number.isFinite(maxWidth) ? Math.min(maxWidth, MAX_WIDTH) : MAX_WIDTH;
    return Math.max(MIN_WIDTH, Math.min(Number.isNaN(pixels) ? DEFAULT_WIDTH : pixels, limit));
  }

  function setWidth(value, persist = false) {
    const main = dock.parentNode;
    const mainWidth = main.getBoundingClientRect().width;
    const maxWidth = mainWidth > 0 ? clampWidth(mainWidth - WORKSPACE_MIN_WIDTH - RESIZER_WIDTH) : MAX_WIDTH;
    width = clampWidth(value, maxWidth);
    main.style.setProperty('--copilot-width', width + 'px');
    resizer.setAttribute('aria-valuemax', maxWidth);
    resizer.setAttribute('aria-valuenow', width);
    if (persist) {
      preferredWidth = width;
      try { window.localStorage.setItem(WIDTH_KEY, String(width)); }
      catch (_) { /* 存储不可用时继续使用本次宽度。 */ }
    }
  }

  function resizeDock() {
    if (!isOpen()) return;
    setWidth(drag ? width : preferredWidth);
    const tabbar = el('tabbar');
    const bottom = tabbar?.getBoundingClientRect().bottom;
    const top = tabbar ? (Number.isFinite(bottom) && bottom > 0 ? bottom : DEFAULT_TOP) : 0;
    dock.style.setProperty('--copilot-top', top + 'px');
  }

  function finishDrag(event) {
    if (!drag || (event && event.pointerId !== drag.id)) return;
    const {id, moved} = drag;
    drag = null;
    resizer.classList.remove('is-dragging');
    if (moved) setWidth(width, true);
    if (resizer.hasPointerCapture(id)) resizer.releasePointerCapture(id);
  }

  function bindResize() {
    resizer.addEventListener('pointerdown', event => {
      if (event.button !== 0 || drag || !isOpen()) return;
      drag = {id: event.pointerId, startX: event.clientX, startWidth: width};
      resizer.setPointerCapture(event.pointerId);
      resizer.classList.add('is-dragging');
      resizer.focus();
      event.preventDefault();
    });
    resizer.addEventListener('pointermove', event => {
      if (drag?.id !== event.pointerId) return;
      drag.moved = true;
      setWidth(drag.startWidth + drag.startX - event.clientX);
    });
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
      resizer.addEventListener(type, finishDrag);
    }
    resizer.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      setWidth(width + (event.key === 'ArrowLeft' ? 20 : -20), true);
    });
  }

  function button(text, action) {
    const node = document.createElement('button');
    node.type = 'button';
    node.textContent = text;
    node.addEventListener('click', action);
    return node;
  }

  function fillPrompt(prompt) {
    const input = el('input');
    if (!input) return;
    const newline = input.value && !input.value.endsWith('\n') ? '\n' : '';
    input.value += newline + prompt;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }

  function renderContext(view) {
    if (view === 'proactive') view = PROACTIVE_VIEWS.get(window.ProactiveClient?.activeTab) || view;
    const context = contextForView(view);
    const project = PROJECT_VIEWS.has(view) ? window.ProjectContext?.getActiveProject?.() : null;
    badge.textContent = project?.title ? project.title + ' · ' + context.label : '当前视图：' + context.label;
    if (view === renderedView) return;
    renderedView = view;
    prompts.replaceChildren(...context.prompts.map(prompt => button(prompt, () => fillPrompt(prompt))));
  }

  function fullScreenChat() {
    close();
    window.setActivity?.('chat');
    el('input')?.focus();
  }

  function isVisible(node) {
    for (let ancestor = node; ancestor; ancestor = ancestor.parentElement) {
      if (ancestor.hidden || ancestor.classList.contains('hidden')) return false;
      const {display, visibility} = window.getComputedStyle(ancestor);
      if (display === 'none' || visibility === 'hidden' || visibility === 'collapse') return false;
    }
    return true;
  }

  function isComposing(event) {
    return event.isComposing || event.keyCode === 229;
  }

  function bindEscape() {
    const innerEscapes = new WeakSet();
    const composerPopovers = [
      ['config-panel', 'config-pill', () => window.Chat?.toggleConfigPanel?.(false)],
      ['ctx-pop', 'token-counter', () => window.Chat?.closeContextPopover?.()],
    ];
    dock.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || isComposing(event)) return;
      // 在捕获阶段记下弹层状态，避免内层处理并关闭后，同一次 Escape 又关掉抽屉。
      const popovers = dock.querySelectorAll('[role="dialog"], dialog[open], details[open], #papers-cmd');
      if ([...popovers].some(isVisible)) innerEscapes.add(event);
    }, true);
    dock.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || isComposing(event) || !isOpen()) return;
      if (event.defaultPrevented) {
        event.stopPropagation();
        return;
      }
      if (innerEscapes.has(event)) {
        const popover = composerPopovers.find(([id]) => {
          const node = el(id);
          return node && dock.contains(node) && isVisible(node);
        });
        if (popover) {
          const [, trigger, dismiss] = popover;
          dismiss();
          el(trigger)?.focus();
        } else {
          const palette = el('papers-cmd');
          if (document.activeElement === el('input') || !palette || !dock.contains(palette) || !isVisible(palette)) return;
          window.Papers?.closePalette?.();
          palette.style.display = 'none';
        }
      } else {
        close();
        focusToggle();
      }
      event.preventDefault();
      event.stopPropagation();
    });
  }

  function createDock(main) {
    dock = document.createElement('aside');
    dock.id = 'copilot-dock-shell';
    dock.hidden = true;
    dock.setAttribute('role', 'complementary');
    dock.setAttribute('aria-label', 'AI 副驾驶');

    const header = document.createElement('header');
    header.className = 'copilot-header';
    const title = document.createElement('strong');
    title.textContent = 'AI 副驾驶';
    badge = document.createElement('span');
    badge.id = 'copilot-context-badge';
    badge.setAttribute('aria-live', 'polite');
    title.appendChild(badge);

    const actions = document.createElement('div');
    actions.className = 'copilot-actions';
    const full = button('⤢ 全屏对话', fullScreenChat);
    const newChat = button('＋', () => window.createNewSession?.());
    newChat.setAttribute('aria-label', '新建对话');
    newChat.title = '新建对话';
    const dismiss = button('✕', () => { close(); focusToggle(); });
    dismiss.setAttribute('aria-label', '关闭副驾驶');
    dismiss.title = '关闭副驾驶';
    actions.append(full, newChat, dismiss);
    header.append(title, actions);

    prompts = document.createElement('div');
    prompts.id = 'copilot-quick-prompts';
    chatSlot = document.createElement('div');
    chatSlot.id = 'copilot-chat-slot';
    dock.append(header, prompts, chatSlot);

    resizer = document.createElement('div');
    resizer.id = 'copilot-resizer';
    resizer.hidden = true;
    resizer.tabIndex = 0;
    resizer.setAttribute('role', 'separator');
    resizer.setAttribute('aria-orientation', 'vertical');
    resizer.setAttribute('aria-label', '调整 AI 副驾驶宽度');
    resizer.setAttribute('aria-controls', dock.id);
    resizer.setAttribute('aria-valuemin', MIN_WIDTH);
    main.append(resizer, dock);

    try { preferredWidth = clampWidth(window.localStorage.getItem(WIDTH_KEY)); }
    catch (_) { /* 存储不可用时使用默认宽度。 */ }
    bindResize();
    bindEscape();
  }

  function isOpen() {
    return !!dock && !dock.hidden;
  }

  function showChat(visible) {
    for (const id of ['messages', 'composer']) el(id)?.classList.toggle('hidden', !visible);
  }

  function open() {
    if (isOpen() || !mount()) return;
    activeView = document.body.dataset.activeView || window.Chat?.currentView || activeView || 'chat';
    if (activeView === 'chat') {
      el('input')?.focus();
      return;
    }
    const main = el('main');
    const nodes = CHAT_IDS.map(el);
    if (!main || nodes.some(node => !node?.parentNode)) return;
    if (window.WorkspaceOverview?.getState?.().open) window.WorkspaceOverview.setOpen(false);
    if (!dock) createDock(main);
    placements = nodes.map(node => {
      const anchor = document.createComment(node.id + ' 原位');
      node.parentNode.insertBefore(anchor, node);
      chatSlot.appendChild(node);
      return {node, anchor};
    });
    dock.hidden = resizer.hidden = false;
    document.body.classList.add('copilot-docked');
    resizeDock();
    layoutObserver?.observe(main);
    const tabbar = el('tabbar');
    if (tabbar) layoutObserver?.observe(tabbar);
    toggleButton.setAttribute('aria-pressed', 'true');
    showChat(true);
    renderContext(activeView);
    shellObserver?.observe(document.body, {attributes: true, attributeFilter: ['data-active-view']});
  }

  function close() {
    if (!isOpen()) return;
    const restoreFocus = dock.contains(document.activeElement) || document.activeElement === resizer;
    finishDrag();
    shellObserver?.disconnect();
    layoutObserver?.disconnect();
    for (const {node, anchor} of placements) anchor.replaceWith(node);
    placements = [];
    dock.hidden = resizer.hidden = true;
    document.body.classList.remove('copilot-docked');
    toggleButton.setAttribute('aria-pressed', 'false');
    showChat(activeView === 'chat');
    if (restoreFocus) focusToggle();
  }

  function focusToggle() {
    const closedMenu = toggleButton?.closest?.('#workspace-more:not([open])');
    (closedMenu ? el('workspace-more-toggle') : toggleButton)?.focus();
  }
  function toggle() {
    if (isOpen()) close();
    else open();
  }

  function onActivity(event) {
    activeView = event.detail?.name;
    if (activeView === 'studio') {
      const studio = window.StudioHost?.current?.();
      if (studio?.id) activeView = 'studio:' + studio.id;
    }
    if (!isOpen()) return;
    if (activeView === 'chat') {
      close();
      return;
    }
    // setActivity 已经隐藏了聊天区和输入区，切换工作台时同步恢复。
    showChat(true);
    renderContext(activeView);
  }

  function mount() {
    if (toggleButton) return true;
    const tabbar = el('tabbar');
    const main = el('main');
    const moreTools = el('workspace-more-tools');
    if (!tabbar && !main) return false;
    const platform = window.navigator?.platform || window.navigator?.userAgent || '';
    const isMac = /mac|iphone|ipad|ipod/i.test(platform);

    const styles = document.createElement('style');
    styles.id = 'ra-copilot-styles';
    styles.textContent = STYLES;
    document.head.appendChild(styles);

    toggleButton = button('', toggle);
    toggleButton.id = 'shell-copilot-toggle';
    if (!moreTools) toggleButton.className = tabbar ? 'shell-button' : 'shell-corner-btn shell-corner-btn--right';
    toggleButton.setAttribute('aria-pressed', 'false');
    toggleButton.setAttribute('aria-controls', 'copilot-dock-shell');
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('viewBox', '0 0 20 20');
    icon.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(icon.namespaceURI, 'path');
    path.setAttribute('d', tabbar ? 'M3 4h14v12H3z M12 4v12 M7.5 7.5v5 M5 10h5' : 'M3 4h14v12H3z M12 4v12');
    icon.appendChild(path);
    if (moreTools) {
      toggleButton.textContent = 'AI 副驾驶';
      moreTools.appendChild(toggleButton);
    } else if (tabbar) {
      const shortcut = document.createElement('kbd');
      shortcut.textContent = isMac ? '⌘L' : 'Ctrl L';
      toggleButton.append(icon, '副驾驶', shortcut);
      const newButton = el('btn-new');
      tabbar.insertBefore(toggleButton, newButton?.parentNode === tabbar ? newButton : null);
    } else {
      const panel = document.createElementNS(icon.namespaceURI, 'path');
      panel.setAttribute('d', 'M12 16V4h5z');
      panel.setAttribute('fill', 'currentColor');
      icon.appendChild(panel);
      toggleButton.title = '副驾驶 (⌘L)';
      toggleButton.setAttribute('aria-label', '副驾驶');
      toggleButton.appendChild(icon);
      main.appendChild(toggleButton);
    }

    toggleButton.setAttribute('aria-keyshortcuts', isMac ? 'Meta+L Meta+Shift+L' : 'Control+L Control+Shift+L');
    document.addEventListener('keydown', event => {
      const modifier = isMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;
      if (event.defaultPrevented || isComposing(event) || event.altKey || !modifier ||
          event.key.toLowerCase() !== 'l') return;
      const modals = document.querySelectorAll('dialog[open], .mp-bg.open, [aria-modal="true"]');
      if ([...modals].some(isVisible)) return;
      event.preventDefault();
      if (event.repeat) return;
      toggle();
      if (isOpen()) el('input')?.focus();
    });
    window.addEventListener('activity-changed', onActivity);
    window.addEventListener('resize', resizeDock);
    window.addEventListener('ra:project-changed', () => {
      if (isOpen()) renderContext(document.body.dataset.activeView || activeView);
    });
    if (typeof ResizeObserver === 'function') layoutObserver = new ResizeObserver(resizeDock);
    // 主动面板内部的日报、周报和提醒共用一个 activity，切换时只更新外壳的视图名。
    if (typeof MutationObserver === 'function') {
      shellObserver = new MutationObserver(() => {
        if (isOpen()) renderContext(document.body.dataset.activeView || activeView);
      });
    }
    return true;
  }

  const STYLES = `
    #shell-copilot-toggle {
      --button-bg: transparent;
      --button-shadow: none;
      flex: none;
      gap: 6px;
      padding-inline: 8px;
      border-radius: 999px;
      color: var(--fg-dim);
    }
    #shell-copilot-toggle:hover { background: var(--bg-hover); }
    #main > #shell-copilot-toggle.shell-corner-btn--right {
      position: absolute;
      z-index: 2;
      inset-block-start: 8px;
      inset-inline: auto 8px;
      display: grid;
      place-items: center;
      width: 28px;
      height: 28px;
      padding: 0;
      border: 0;
      border-radius: 6px;
      background: transparent;
      box-shadow: none;
    }
    #main:has(> #workspace-header) > #shell-copilot-toggle.shell-corner-btn--right {
      inset-block-start: calc((40px - 1px - 28px) / 2);
      inset-inline: auto 14px;
    }
    #main > #shell-copilot-toggle.shell-corner-btn--right:hover { background: var(--bg-hover); }
    body.copilot-docked #main > #shell-copilot-toggle.shell-corner-btn--right { display: none; }
    #shell-copilot-toggle[aria-pressed="true"] {
      background: var(--accent-soft);
      border-color: var(--border);
      color: var(--fg-strong);
    }
    #shell-copilot-toggle svg {
      width: 17px;
      height: 17px;
      fill: none;
      stroke: currentColor;
      stroke-width: 1.4;
      stroke-linejoin: round;
      stroke-linecap: round;
    }
    #main:has(> #workspace-header) > #shell-copilot-toggle.shell-corner-btn--right svg {
      width: 16px;
      height: 16px;
      stroke-width: 1.5;
    }
    #shell-copilot-toggle svg [fill="currentColor"] { stroke: none; }
    #shell-copilot-toggle kbd { color: var(--fg-faint); font: inherit; font-size: 11px; }
    #copilot-dock-shell[hidden], #copilot-resizer[hidden] { display: none; }
    body.copilot-docked #main {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 4px var(--copilot-width, 400px);
      grid-template-rows: minmax(0, 1fr);
    }
    body.copilot-docked #main:has(> #tabbar) { grid-template-rows: auto minmax(0, 1fr); }
    body.copilot-docked #main > #tabbar { grid-area: 1 / 1 / 2 / -1; }
    body.copilot-docked #main > [data-view-panel] {
      grid-area: 2 / 1;
      min-width: 0;
      min-height: 0;
    }
    #copilot-resizer {
      grid-area: 2 / 2;
      cursor: col-resize;
      touch-action: none;
      background: var(--bg);
    }
    #copilot-resizer:hover, #copilot-resizer:focus-visible, #copilot-resizer.is-dragging {
      background: var(--border-strong);
    }
    #copilot-resizer:focus-visible {
      outline: 2px solid var(--focus-ring, var(--accent));
      outline-offset: -1px;
    }
    #copilot-dock-shell {
      grid-area: 2 / 3;
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 0;
      border-left: 1px solid var(--border);
      background: var(--bg-elevated);
    }
    body.copilot-docked #main:not(:has(> #tabbar)) > [data-view-panel]:not(.hidden) { grid-area: 1 / 1; }
    body.copilot-docked #main:not(:has(> #tabbar)) > #copilot-resizer { grid-area: 1 / 2; }
    body.copilot-docked #main:not(:has(> #tabbar)) > #copilot-dock-shell { grid-area: 1 / 3; }
    #copilot-dock-shell .copilot-header {
      display: flex;
      flex: none;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 9px 10px 9px 12px;
      border-bottom: 1px solid var(--border);
    }
    #copilot-dock-shell .copilot-header strong {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 4px 8px;
      min-width: 0;
      font-size: 13px;
      color: var(--fg-strong);
    }
    #copilot-context-badge {
      padding: 2px 6px;
      border-radius: 999px;
      background: var(--bg-hover);
      color: var(--fg-dim);
      font-size: 11px;
      font-weight: 500;
    }
    #copilot-dock-shell .copilot-actions { display: flex; flex: none; gap: 2px; }
    #copilot-dock-shell :is(.copilot-actions, #copilot-quick-prompts) button {
      background: transparent;
      border: 1px solid transparent;
      box-shadow: none;
      color: var(--fg-dim);
      font: inherit;
      font-size: 12px;
    }
    #copilot-dock-shell .copilot-actions button {
      min-width: 26px;
      min-height: 26px;
      padding: 2px 4px;
      border-radius: var(--radius-sm);
      white-space: nowrap;
    }
    #copilot-quick-prompts {
      display: flex;
      flex: none;
      flex-wrap: wrap;
      gap: 5px;
      padding: 8px 10px 0;
    }
    #copilot-dock-shell #copilot-quick-prompts button {
      padding: 4px 8px;
      border-color: var(--border);
      border-radius: 999px;
    }
    #copilot-dock-shell :is(.copilot-actions, #copilot-quick-prompts) button:hover {
      background: var(--bg-hover);
      color: var(--fg-strong);
    }
    #copilot-chat-slot { display: flex; flex: 1; flex-direction: column; min-height: 0; }
    #copilot-chat-slot #messages { min-height: 0; padding: 14px 10px 12px; }
    #copilot-chat-slot #designer-banner { width: calc(100% - 20px); margin-top: 8px; }
    body.copilot-docked #copilot-chat-slot #designer-banner:not(.hidden) { display: flex !important; }
    #copilot-chat-slot #composer { flex: none; padding: 6px 10px 10px; background: transparent; }
    #copilot-chat-slot .composer-wrap { display: flex; border-radius: 12px; }
    #copilot-chat-slot #input { padding: 10px 12px 6px; min-height: 42px; }
    #copilot-chat-slot .composer-toolbar { padding: 2px 8px 0; }
    #copilot-chat-slot .composer-footer { padding: 4px 8px 6px; }
    #copilot-chat-slot #ctx-pop { right: -34px; max-width: min(280px, calc(94vw - 32px)); }
    #copilot-chat-slot .suggestion-chips { grid-template-columns: minmax(0, 1fr); }
    #copilot-chat-slot .message-container { overflow-wrap: anywhere; }

    @media (max-width: 980px) {
      body.copilot-docked #main { display: flex; }
      #copilot-resizer { display: none; }
      #copilot-dock-shell {
        position: fixed;
        top: var(--copilot-top, 52px);
        right: 0;
        bottom: 0;
        width: min(420px, 94vw);
        z-index: 180;
        box-shadow: -10px 0 32px #0003;
      }
      #copilot-dock-shell:not([hidden]) { animation: ra-copilot-slide-in 160ms ease-out; }
    }
    @media (max-width: 600px) {
      #shell-copilot-toggle kbd { display: none; }
      #tabbar .shell-breadcrumb { min-width: 0; overflow: hidden; }
      #tabbar .shell-breadcrumb strong { overflow: hidden; text-overflow: ellipsis; }
    }
    @media (prefers-reduced-motion: reduce) {
      #copilot-dock-shell:not([hidden]) { animation: none; }
    }
    @keyframes ra-copilot-slide-in {
      from { transform: translateX(100%); }
      to { transform: translateX(0); }
    }
  `;

  window.CopilotDrawer = {open, close, toggle, isOpen, mount, contextForView, clampWidth};
  window.RAShellRegistry?.registerTopbarItem?.({
    id: 'copilot-toggle',
    elementId: 'shell-copilot-toggle',
    title: 'AI 副驾驶',
    slot: 'actions',
    order: 80,
    mount,
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once: true});
  else mount();
})();
