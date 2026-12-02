(() => {
  'use strict';

  const TRIGGER_ID = 'shell-guide-trigger';
  const DIALOG_ID = 'ra-quick-guide-dialog';
  const NEW_SESSION_KEY_ID = 'ra-guide-new-session-key';
  const DISMISSED_KEY = 'ra_guide_dismissed_v1';
  const MODALS = 'dialog[open], .mp-bg.open, .settings-bg.open, .onboarding-bg.open, .profile-modal-bg.open, #appearance-studio, [aria-modal="true"]';
  const EDITABLE = 'input, textarea, select, [contenteditable]';
  const NAV_BUTTONS = '.shell-product, .shell-studio-btn, .shell-utility-dock button';
  const el = id => document.getElementById(id);
  const userAgent = window.navigator?.userAgent || '';
  const isMac = /Macintosh|Mac OS X/.test(userAgent) && !/iPhone|iPad|iPod/.test(userAgent);
  const shortcut = key => isMac ? '⌘' + key : 'Ctrl ' + key;

  const TASKS = [
    ['配置模型与导入论文', '连接模型并导入 PDF，也可以扫码绑定手机飞书，在手机上查本地论文。', [
      ['运行首次配置向导', openOnboarding],
      ['打开模型设置', openModelSettings],
      ['文件索引', () => runTask(window, 'setActivity', 'files')],
      ['飞书扫码一键配置', openFeishuBotSettings],
    ]],
    ['找论文与精读核查', '发现新论文、查找已收藏的文献，再到阅读工作台对照原文。', [
      ['每日发现', () => runTask(window.ResearchShell, 'open', 'discovery')],
      ['论文库与笔记', () => runTask(window.Papers, 'openPanel')],
      ['阅读工作台', () => runTask(window.ResearchShell, 'open', 'reading')],
    ]],
    ['立课题构思与跑实验', '把研究问题记进课题，推演假设，再选模板或打开代码工作台。', [
      ['课题与关注方向', () => runTask(window, 'setActivity', 'projects')],
      ['构思工作台', () => runTask(window.ResearchShell, 'open', 'ideas')],
      ['研究执行', () => runTask(window, 'setActivity', 'workflows')],
      ['代码工作台', () => runTask(window.CodeWorkbench, 'open')],
    ]],
    ['写论文画配图与看 GPU', '精简论文、准备投稿图表，或查看实验室 GPU 的可用资源。', [
      ['论文精修', () => runTask(window.PaperStudio, 'open')],
      ['论文配图', () => runTask(window.PaperFigureStudio, 'open')],
      ['服务器 GPU', () => runTask(window.GpuClusterPanel, 'open')],
    ]],
  ];

  const MAP = [
    ['发现、收藏与精读', [
      ['每日发现', '按关注方向看新论文，找到值得加入阅读清单的候选。'],
      ['论文库与笔记', '搜索已入库的文献，管理论文收藏和读书笔记。'],
      ['阅读', '对一篇论文做结构化精读，翻原文、看证据、留摘录。'],
      ['文件索引', '检查哪些本地文件已有全文或向量索引，找出还需要导入的资料。'],
    ]],
    ['讨论、构思与执行', [
      ['科研对话', '全屏提问，整理一段连续的科研讨论。'],
      ['AI 副驾驶', '在当前工作台旁打开对话，边看资料边问。'],
      ['构思', '从文献空白出发，审视研究点子并推演备选方案。'],
      ['研究执行', '选择或搭建工作流，执行研究步骤并查看运行记录。'],
    ]],
    ['顶栏状态胶囊', [
      ['GPU', '看服务器显卡的占用和可用算力。'],
      ['SuperAgent', '看协作任务与需要你拍板的审批。'],
      ['运行状态', '看任务和模型当前的运行状态。'],
      ['预算', '看 Token 预算与模型接力，管理用量。'],
    ]],
  ];

  const SHORTCUTS = [
    [shortcut('K'), '搜索页面、命令、课题或论文。'],
    [shortcut('N'), '新建科研对话。', NEW_SESSION_KEY_ID],
    [shortcut('L'), '打开或收起 AI 副驾驶，在聊天页聚焦输入框。'],
    [shortcut(isMac ? '⇧D' : 'Shift+D'), '开关方案生成模式。'],
    ['?', '在输入框外打开使用指南。'],
    ['/', '在聊天输入框中查找并调用技能。'],
    ['@', '在输入框插入 @ 标记（调技能请直接输入 /）。'],
    ['Esc', '关闭当前弹层，或取消正在生成的回复。'],
  ];

  const MODES = [
    ['方案生成', '研究问题还没拆开时，用它拟定方案和验证步骤。'],
    ['多方案对比', '已有几个候选时，并排看取舍、风险和适用条件。'],
    ['只看 CCF A 类', '检索时需要限定 CCF A 类会议或期刊时开启。'],
    ['Ultra 深度推理', '遇到复杂推导或多步论证时，给模型更多推理空间。'],
  ];

  const VIEW_GUIDES = new Map([
    ['projects', '在这里集中管理研究目标和关注方向。先新建一个课题，写下一条可验证的问题。'],
    ['reading', '在这里精读论文、对照原文并留摘录。先从课题阅读队列选一篇论文。'],
    ['ideas', '在这里审视研究点子和备选方案。先选一个课题，写下想验证的假设。'],
    ['papers', '在这里查找已入库的论文和笔记。先按标题或关键词搜索一篇文献。'],
    ['files', '在这里核对本地全文与向量的索引状态。先用文件名搜索，确认资料是否已入库。'],
    ['workflows', '在这里用工作流运行研究步骤并查看结果。先选一个模板，检查它需要的输入。'],
    ['proactive', '在这里看新论文、日报周报和待办提醒。先选一个标签查看待处理的内容。'],
    ['skills', '在这里查看可用的科研技能。先挑一项，再到聊天输入框用 / 调用。'],
  ]);
  const PROACTIVE_ALIASES = new Set(['discovery', 'reports', 'tasks']);
  const UTILITY_GUIDES = new Map([
    ['btn-monitor-side', '查看服务状态、请求记录和运行指标。'],
    ['act-skills', '浏览可调用的科研技能和对应的 / 命令。'],
    ['btn-theme', '在浅色与深色主题之间切换。'],
    ['btn-appearance', '切换主题色系、自定义颜色与按钮风格。'],
    ['btn-settings', '配置模型、检索、快捷键和界面偏好。'],
  ]);

  // 聊天重建空态时复用静态示例文案，保留学科模板定义的示例。
  const examples = Array.from(el('empty-state')?.querySelectorAll('.suggestion-chip') || [], chip => chip.textContent);
  let dialog, tabs, panels, resetStatus, previousFocus, nativeModal;
  let tooltip, hoveredNav, focusedNav;
  let currentView;
  let dismissed = new Set();
  try {
    const saved = JSON.parse(window.localStorage.getItem(DISMISSED_KEY));
    if (Array.isArray(saved)) dismissed = new Set(saved.filter(view => VIEW_GUIDES.has(view)));
  } catch { /* 存储不可用时仍可在当前会话关闭提示。 */ }

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(text, action) {
    const node = element('button', text, 'ra-guide-button');
    node.type = 'button';
    node.addEventListener('click', () => action(node));
    return node;
  }

  function toast(message) {
    if (typeof window.ResearchShell?.toast === 'function') window.ResearchShell.toast(message);
    else if (typeof window.Chat?.toast === 'function') window.Chat.toast(message, 'warn');
    else window.showToast?.(message);
  }

  function runTask(target, method, ...args) {
    if (typeof target?.[method] !== 'function') throw new Error('模块暂未就绪');
    return target[method](...args);
  }

  function openOnboarding() {
    if (typeof window.openOnboarding !== 'function' || !el('onboarding-modal')) {
      toast('首次配置向导尚未就绪，可先点击打开模型设置手动配置');
      return;
    }
    return window.openOnboarding();
  }

  async function openModelSettings() {
    await runTask(window, 'openSettings');
    document.querySelector('.settings-tabs [data-tab="llm"]')?.click();
  }

  async function openFeishuBotSettings() {
    await runTask(window, 'openSettings');
    const tab = document.querySelector('.settings-tabs [data-tab="im-bot"]');
    if (!tab) throw new Error('IM 机器人设置暂未就绪');
    tab.click();
  }

  function ensureStyles() {
    if (el('ra-guide-styles')) return;
    const style = element('style', STYLES);
    style.id = 'ra-guide-styles';
    document.head.appendChild(style);
  }

  function mountTopbar() {
    const tabbar = el('tabbar');
    if (!tabbar) return null;
    const existing = el(TRIGGER_ID);
    if (existing) return existing;

    ensureStyles();
    const trigger = button('', open);
    trigger.id = TRIGGER_ID;
    trigger.setAttribute('aria-label', '使用指南');
    trigger.setAttribute('aria-keyshortcuts', '?');
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', DIALOG_ID);
    trigger.setAttribute('aria-expanded', String(isOpen()));
    const mark = element('span', '?');
    mark.setAttribute('aria-hidden', 'true');
    trigger.appendChild(mark);
    trigger.appendChild(element('span', ' 指南', 'ra-guide-trigger-label'));
    tabbar.appendChild(trigger);
    return trigger;
  }

  function renderTasks(panel) {
    const grid = element('div', '', 'ra-guide-task-grid');
    for (const [title, description, actions] of TASKS) {
      const card = element('article', '', 'ra-guide-task-card');
      card.appendChild(element('h3', title));
      card.appendChild(element('p', description));
      const links = element('div', '', 'ra-guide-actions');
      for (const [label, run] of actions) {
        links.appendChild(button(label, async () => {
          close();
          try { await run(); }
          catch (error) { toast(`「${label}」${error?.message || '暂时无法打开'}`); }
        }));
      }
      card.appendChild(links);
      grid.appendChild(card);
    }
    panel.appendChild(grid);
  }

  function appendDefinitions(parent, title, entries, keys = false) {
    const section = element('section', '', 'ra-guide-section');
    section.appendChild(element('h3', title));
    const list = element('dl');
    for (const [term, description, keyId] of entries) {
      const label = element('dt', keys ? '' : term);
      if (keys) {
        const key = element('kbd', term);
        if (keyId) key.id = keyId;
        label.appendChild(key);
      }
      list.appendChild(label);
      list.appendChild(element('dd', description));
    }
    section.appendChild(list);
    parent.appendChild(section);
  }

  function renderMap(panel) {
    for (const [title, entries] of MAP) appendDefinitions(panel, title, entries);
  }

  function renderShortcuts(panel) {
    appendDefinitions(panel, '常用快捷键', SHORTCUTS, true);
    appendDefinitions(panel, '输入框 + 菜单里的研究模式', MODES);
    const footer = element('div', '', 'ra-guide-actions');
    resetStatus = element('span');
    resetStatus.setAttribute('role', 'status');
    footer.appendChild(button('恢复全部页面新手提示', () => {
      resetDismissed();
      resetStatus.textContent = '已恢复全部页面新手提示';
    }));
    footer.appendChild(resetStatus);
    panel.appendChild(footer);
  }

  function selectTab(index) {
    tabs.forEach((tab, i) => {
      const selected = index === i;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[i].hidden = !selected;
    });
    tabs[index].focus();
  }

  function createDialog() {
    dialog = element('dialog');
    dialog.id = DIALOG_ID;
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-labelledby', 'ra-quick-guide-title');
    dialog.setAttribute('aria-describedby', 'ra-quick-guide-subtitle');
    const card = element('div', '', 'ra-guide-card');
    const heading = element('header', '', 'ra-guide-header');
    const headingText = element('div');
    const title = element('h2', '使用指南与功能地图');
    title.id = 'ra-quick-guide-title';
    const subtitle = element('p', '按想做的事一键直达，或随时按 ? 呼出', 'ra-guide-subtitle');
    subtitle.id = 'ra-quick-guide-subtitle';
    headingText.appendChild(title);
    headingText.appendChild(subtitle);
    const dismiss = button('×', close);
    dismiss.setAttribute('aria-label', '关闭使用指南');
    heading.appendChild(headingText);
    heading.appendChild(dismiss);
    card.appendChild(heading);

    const tablist = element('div', '', 'ra-guide-tablist');
    tablist.setAttribute('role', 'tablist');
    tablist.setAttribute('aria-label', '指南章节');
    card.appendChild(tablist);
    tabs = [];
    panels = [];
    const sections = [
      ['我想做什么', renderTasks],
      ['分清每个入口', renderMap],
      ['快捷键与对话技巧', renderShortcuts],
    ];
    sections.forEach(([label, render], index) => {
      const tab = button(label, () => selectTab(index));
      const panel = element('div', '', 'ra-guide-tabpanel');
      tab.id = 'ra-guide-tab-' + index;
      panel.id = 'ra-guide-panel-' + index;
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', panel.id);
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', tab.id);
      panel.tabIndex = 0;
      tabs.push(tab);
      panels.push(panel);
      tablist.appendChild(tab);
      render(panel);
      card.appendChild(panel);
    });
    tablist.addEventListener('keydown', event => {
      if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
      const index = tabs.indexOf(event.target);
      if (index < 0) return;
      const direction = {ArrowLeft: -1, ArrowRight: 1}[event.key];
      if (!direction) return;
      event.preventDefault();
      selectTab((index + direction + tabs.length) % tabs.length);
    });
    dialog.appendChild(card);
    dialog.addEventListener('click', event => { if (event.target === dialog) close(); });
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      close();
    });
    dialog.addEventListener('close', () => { if (!dialog.open) restoreFocus(); });
    document.body.appendChild(dialog);
  }

  function isVisible(node) {
    for (; node; node = node.parentElement) {
      if (node.hidden || node.matches('.hidden')) return false;
      const style = window.getComputedStyle(node);
      if (style.display === 'none' || /^(hidden|collapse)$/.test(style.visibility)) return false;
    }
    return true;
  }

  function isOpen() {
    return Boolean(dialog?.open);
  }

  function newSessionShortcut() {
    const shortcuts = window.RAShortcuts;
    if (typeof shortcuts?.getEffectiveShortcuts !== 'function') return shortcut('N');
    const combo = shortcuts.getEffectiveShortcuts().find(item => item.id === 'new-session')?.combo;
    return combo ? (shortcuts.formatShortcutText?.(combo) || combo) : shortcut('N');
  }

  function open(source, tabIndex = 0) {
    if (isOpen() || !document.body ||
        Array.from(document.querySelectorAll(MODALS)).some(isVisible)) return;
    ensureStyles();
    if (!dialog) createDialog();
    el(NEW_SESSION_KEY_ID).textContent = newSessionShortcut();
    if (tooltip) tooltip.hidden = true;
    previousFocus = source || document.activeElement;
    dialog.setAttribute('aria-modal', 'true');
    try { dialog.showModal?.(); }
    catch { /* 旧版 WebView 可以用 open 属性呈现指南。 */ }
    nativeModal = Boolean(dialog.open);
    if (!nativeModal) {
      dialog.open = true;
      dialog.setAttribute('open', '');
    }
    el(TRIGGER_ID)?.setAttribute('aria-expanded', 'true');
    resetStatus.textContent = '';
    selectTab(Number.isInteger(tabIndex) && tabs[tabIndex] ? tabIndex : 0);
  }

  function restoreFocus() {
    dialog.removeAttribute('aria-modal');
    el(TRIGGER_ID)?.setAttribute('aria-expanded', 'false');
    if (!previousFocus) return;
    const target = previousFocus !== document.body && previousFocus.isConnected && isVisible(previousFocus)
      ? previousFocus : el(TRIGGER_ID);
    previousFocus = null;
    target?.focus();
  }

  function close() {
    if (!isOpen()) return;
    dialog.close?.();
    dialog.open = false;
    dialog.removeAttribute('open');
    restoreFocus();
  }

  function trapFallbackTab(event) {
    const stops = Array.from(dialog.querySelectorAll('button, [tabindex]')).filter(node =>
      node.tabIndex >= 0 && !node.closest('[hidden]'));
    const current = stops.indexOf(document.activeElement);
    if (current !== -1 && (event.shiftKey ? current > 0 : current < stops.length - 1)) return;
    event.preventDefault();
    stops[event.shiftKey ? stops.length - 1 : 0]?.focus();
  }

  function onKeyDown(event) {
    if (event.isComposing || event.keyCode === 229) return;
    if (isOpen()) {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
      } else if (event.key === 'Tab' && !nativeModal) {
        trapFallbackTab(event);
      } else if (event.ctrlKey || event.metaKey) {
        event.stopPropagation();
      }
      return;
    }
    if (event.key === 'Escape' && tooltip) tooltip.hidden = true;
    if (event.key !== '?' || event.defaultPrevented || event.repeat || event.ctrlKey ||
        event.metaKey || event.altKey || event.target?.closest?.(EDITABLE) ||
        document.activeElement?.closest?.(EDITABLE)) return;
    open();
    if (isOpen()) event.preventDefault();
  }

  function updateTooltip(nav, anchor) {
    const utility = UTILITY_GUIDES.get(anchor?.id);
    const title = (utility && anchor.getAttribute('aria-label')) || anchor?.getAttribute('title');
    const description = utility || (anchor?.matches('.shell-product')
      ? anchor.querySelector('small')?.textContent : '');
    if (!title && !description) {
      if (tooltip) tooltip.hidden = true;
      return;
    }
    if (isOpen()) return;
    if (!tooltip) {
      tooltip = element('div');
      tooltip.id = 'ra-nav-tooltip';
      tooltip.setAttribute('role', 'tooltip');
      tooltip.appendChild(element('strong'));
      tooltip.appendChild(element('span'));
      document.body.appendChild(tooltip);
    }
    tooltip.children[0].textContent = title || description;
    tooltip.children[1].textContent = title && description ? description : '';
    tooltip.children[1].hidden = !tooltip.children[1].textContent;
    tooltip.hidden = false;
    const rect = tooltip.getBoundingClientRect();
    tooltip.style.left = Math.max(8, Math.min(nav.getBoundingClientRect().right + 8, window.innerWidth - rect.width - 8)) + 'px';
    tooltip.style.top = Math.max(8, Math.min(anchor.getBoundingClientRect().top, window.innerHeight - rect.height - 8)) + 'px';
  }

  function bindNav() {
    const nav = el('activity');
    if (!nav) return;
    const change = (event, isPointer, entering) => {
      const anchor = event.target.closest?.(NAV_BUTTONS);
      if (!anchor || !nav.contains(anchor) || anchor.contains(event.relatedTarget)) return;
      if (isPointer) hoveredNav = entering ? anchor : null;
      else focusedNav = entering ? anchor : null;
      updateTooltip(nav, entering ? anchor : hoveredNav || focusedNav);
    };
    nav.addEventListener('mouseover', event => change(event, true, true));
    nav.addEventListener('mouseout', event => change(event, true, false));
    nav.addEventListener('focusin', event => change(event, false, true));
    nav.addEventListener('focusout', event => change(event, false, false));
    const reposition = () => {
      if (tooltip && !tooltip.hidden) updateTooltip(nav, hoveredNav || focusedNav);
    };
    nav.addEventListener('scroll', reposition);
    window.addEventListener('resize', reposition);
  }

  function showViewGuide(view) {
    if (PROACTIVE_ALIASES.has(view)) view = 'proactive';
    const message = VIEW_GUIDES.get(view);
    if (!message || dismissed.has(view)) return;
    const panel = document.querySelector(`[data-view-panel="${view}"]`);
    const host = panel?.querySelector('.shell-content') || panel;
    if (!host || host.querySelector('.ra-view-guide-strip')) return;
    const strip = element('aside', '', 'ra-view-guide-strip');
    strip.setAttribute('aria-label', '页面新手提示');
    strip.appendChild(element('span', message));
    const actions = element('div', '', 'ra-guide-actions');
    actions.appendChild(button('使用指南', source => open(source, 1)));
    actions.appendChild(button('知道了 ×', () => {
      dismissed.add(view);
      try { window.localStorage.setItem(DISMISSED_KEY, JSON.stringify([...dismissed])); }
      catch { /* 存储不可用时保留会话内的关闭状态。 */ }
      strip.remove();
      el(TRIGGER_ID)?.focus();
    }));
    strip.appendChild(actions);
    host.insertBefore(strip, host.firstChild);
  }

  function resetDismissed() {
    dismissed.clear();
    try { window.localStorage.removeItem(DISMISSED_KEY); }
    catch { /* 存储不可用时已恢复会话内提示。 */ }
    showViewGuide(currentView);
  }

  function mountChatTips() {
    const empty = el('empty-state');
    if (!empty || empty.querySelector('.ra-chat-tips')) return;
    const chips = Array.from(empty.querySelectorAll('.suggestion-chip'));
    if (examples.length === chips.length && chips.every(chip => chip.getAttribute('onclick')?.startsWith("useSuggestion('"))) {
      chips.forEach((chip, index) => {
        chip.textContent = examples[index];
        chip.setAttribute('onclick', 'useSuggestion(this.textContent)');
      });
    }
    const tips = element('div', '', 'ra-chat-tips');
    tips.setAttribute('role', 'group');
    tips.setAttribute('aria-label', '聊天快捷技巧');
    tips.appendChild(button('/ 调用技能', () => {
      const input = el('input');
      if (!input) return;
      if (input.value.trim() !== '') {
        input.focus();
        toast('当前输入框已有草稿，清空后输入 / 可按名称搜索技能');
        return;
      }
      input.value = '/';
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
      input.dispatchEvent(new Event('input', {bubbles: true}));
    }));
    tips.appendChild(button('@ 插入标记', () => window.insertMention?.()));
    tips.appendChild(button('+ 研究模式', () => el('ag-composer-plus')?.click()));
    tips.appendChild(button('? 使用指南', open));
    empty.appendChild(tips);
  }

  function init() {
    ensureStyles();
    mountTopbar();
    bindNav();
    mountChatTips();
    const messages = el('messages');
    // 新对话和历史载入会替换空态根节点。只观察消息区的直接子节点。
    if (messages && typeof MutationObserver === 'function') {
      new MutationObserver(mountChatTips).observe(messages, {childList: true});
    }
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('activity-changed', event => {
      currentView = event.detail?.name;
      if (tooltip) tooltip.hidden = true;
      showViewGuide(currentView);
    });
    currentView = window.Chat?.currentView || document.body.dataset.activeView;
    showViewGuide(currentView);
  }

  const STYLES = `
    #tabbar #shell-guide-trigger {
      order: 9;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 3px;
      flex: none;
      padding-inline: 7px;
      border-radius: 999px;
      font-size: 12px;
    }
    #main #tabbar :is(#shell-gpu-pill, #shell-superagent-pill, #shell-runtime-pill, #shell-budget-pill):not(:hover, [aria-expanded="true"]) {
      background: var(--bg);
      border-color: var(--cursor-hairline);
      box-shadow: none;
      color: var(--fg-dim);
    }
    #tabbar #shell-superagent-pill { order: 4; border-radius: 999px; }
    #tabbar #act-chat { position: relative; margin-inline-start: 7px; }
    #tabbar #act-chat::after {
      content: "";
      position: absolute;
      inset-block: 5px;
      inset-inline-start: -7px;
      border-inline-start: 1px solid var(--border);
      pointer-events: none;
    }
    @media (width > 960px) {
      #main #tabbar { padding-inline: 12px; gap: 4px; }
      #main #tabbar .shell-breadcrumb { flex: 0 0 auto; max-width: 132px; }
      #tabbar #shell-cmdk-trigger { flex: 0 1 132px; min-width: 96px; gap: 5px; padding-inline: 6px; }
      #tabbar #shell-cmdk-trigger .ra-cmdk-trigger-label { font-size: 0; }
      #tabbar #shell-cmdk-trigger .ra-cmdk-trigger-label::after { content: "搜索…" / ""; font-size: 12px; }
      #tabbar #shell-gpu-pill { max-width: 96px; }
      #tabbar #shell-superagent-pill { max-width: 156px; padding-inline: 7px; font-size: 12px; }
      #main #tabbar #shell-runtime-pill,
      body[data-active-view="chat"] #main #tabbar #shell-runtime-pill {
        max-width: min(16vw, 156px);
        flex: 0 2 156px;
      }
      #tabbar #shell-budget-pill { min-width: 88px; max-width: 108px; padding-inline: 7px; font-size: 12px; }
    }
    #activity .shell-utility-dock:has(> :nth-child(5)) { grid-template-columns: repeat(5, 1fr); }

    #ra-quick-guide-dialog {
      position: fixed;
      inset: 0;
      z-index: 900;
      box-sizing: border-box;
      margin: 0;
      padding: 16px;
      width: 100%;
      height: 100%;
      max-width: none;
      max-height: none;
      border: 0;
      border-radius: 0;
      background: color-mix(in srgb, var(--fg-strong) 20%, transparent);
      background: color-mix(in srgb, light-dark(var(--fg-strong), var(--bg)) 30%, transparent);
      box-shadow: none;
      color: var(--fg);
    }
    #ra-quick-guide-dialog:not([open]) { display: none; }
    #ra-quick-guide-dialog[open] { display: grid; place-items: center; }
    #ra-quick-guide-dialog::backdrop { background: transparent; }
    #ra-quick-guide-dialog .ra-guide-card {
      display: flex;
      flex-direction: column;
      width: min(760px, 100%);
      max-height: 100%;
      min-height: 0;
      box-sizing: border-box;
      border: 1px solid var(--border-strong);
      border-radius: 16px;
      background: var(--bg-elevated);
      box-shadow: var(--cursor-modal-shadow);
      overflow: hidden;
    }
    #ra-quick-guide-dialog .ra-guide-header {
      display: flex;
      flex: none;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      padding: 16px 20px 10px;
    }
    #ra-quick-guide-dialog h2 { margin: 0; font-size: 20px; color: var(--fg-strong); }
    #ra-quick-guide-dialog .ra-guide-subtitle { margin: 4px 0 0; color: var(--fg-dim); font-size: 12px; }
    #ra-quick-guide-dialog h3 { margin: 0; font-size: 14px; color: var(--fg-strong); }
    #ra-quick-guide-dialog .ra-guide-header button { font-size: 18px; padding-block: 0; }
    #ra-quick-guide-dialog .ra-guide-tablist {
      display: flex;
      flex: none;
      flex-wrap: wrap;
      gap: 4px;
      margin: 0 20px;
      padding: 3px;
      border-radius: 8px;
      background: var(--bg-input);
    }
    #ra-quick-guide-dialog [role="tab"][aria-selected="true"] {
      background: var(--bg-active);
      color: var(--fg-strong);
      border-color: var(--cursor-hairline);
      font-weight: 600;
    }
    #ra-quick-guide-dialog .ra-guide-tabpanel { overflow-y: auto; padding: 16px 20px 20px; }
    #ra-quick-guide-dialog :is(.ra-guide-task-grid, .ra-guide-task-card) { display: grid; gap: 10px; }
    #ra-quick-guide-dialog .ra-guide-task-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    #ra-quick-guide-dialog .ra-guide-task-card {
      align-content: start;
      padding: 14px;
      border: 1px solid var(--cursor-hairline);
      border-radius: 10px;
      background: var(--bg);
    }
    #ra-quick-guide-dialog .ra-guide-task-card p,
    #ra-quick-guide-dialog dd { margin: 0; color: var(--fg-dim); font-size: 13px; line-height: 1.55; }
    #ra-quick-guide-dialog .ra-guide-section { margin-block-end: 16px; }
    #ra-quick-guide-dialog .ra-guide-section dl {
      display: grid;
      grid-template-columns: auto minmax(0, 1fr);
      align-items: baseline;
      gap: 7px 14px;
      margin: 8px 0 0;
    }
    #ra-quick-guide-dialog dt { font-size: 12px; font-weight: 600; }
    #ra-quick-guide-dialog kbd {
      padding: 1px 5px;
      border: 1px solid var(--border);
      border-radius: 4px;
      background: var(--bg-input);
      font: inherit;
    }
    #ra-quick-guide-dialog [role="status"] { color: var(--fg-dim); font-size: 12px; }
    #ra-quick-guide-dialog .ra-guide-actions, .ra-view-guide-strip .ra-guide-actions, #empty-state .ra-chat-tips {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 5px;
    }
    .ra-guide-button {
      padding: 4px 9px;
      border: 1px solid transparent;
      border-radius: 6px;
      background: transparent;
      box-shadow: none;
      color: var(--fg-dim);
      font: inherit;
      font-size: 12px;
      line-height: 1.5;
      cursor: pointer;
    }
    #ra-quick-guide-dialog .ra-guide-actions button, #empty-state .ra-chat-tips button {
      border-color: var(--cursor-hairline);
    }
    .ra-guide-button:hover {
      background: var(--bg-hover);
      color: var(--fg-strong);
    }
    .ra-guide-button:focus-visible,
    #ra-quick-guide-dialog .ra-guide-tabpanel:focus-visible,
    #empty-state .suggestion-chip:focus-visible {
      outline: 2px solid var(--focus-ring, var(--accent));
      outline-offset: -2px;
    }

    #ra-nav-tooltip {
      position: fixed;
      z-index: 240;
      box-sizing: border-box;
      width: max-content;
      max-width: min(240px, calc(100vw - 16px));
      padding: 8px 11px;
      border: 1px solid var(--border-strong);
      border-radius: 8px;
      background: var(--bg-elevated);
      box-shadow: var(--cursor-modal-shadow);
      color: var(--fg-dim);
      font-size: 12px;
      line-height: 1.45;
      overflow-wrap: anywhere;
      pointer-events: none;
    }
    #ra-nav-tooltip strong { display: block; color: var(--fg-strong); }
    #ra-nav-tooltip span:not([hidden]) { display: block; margin-block-start: 2px; }

    .view-panel .ra-view-guide-strip {
      display: flex;
      flex: none;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 2px 10px;
      margin: 10px 14px 0;
      padding: 4px 8px 4px 10px;
      border: 1px solid var(--cursor-hairline);
      border-radius: 8px;
      background: var(--bg-elevated);
      color: var(--fg-dim);
      font-size: 12px;
      line-height: 1.55;
    }
    .shell-content .ra-view-guide-strip { margin: 0 0 14px; }
    .ra-view-guide-strip .ra-guide-actions { margin-inline-start: auto; }
    .ra-view-guide-strip .ra-guide-actions button:first-child { color: var(--accent-ink); }

    #main > #messages #empty-state .suggestion-chips { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
    #copilot-chat-slot #empty-state .suggestion-chips { grid-template-columns: minmax(0, 1fr); }
    #empty-state .suggestion-chip {
      min-width: 0;
      padding: 10px 12px;
      border: 1px solid var(--cursor-hairline);
      border-radius: 10px;
      background: var(--bg-elevated);
      color: var(--fg);
      font-size: 13px;
      overflow-wrap: anywhere;
    }
    #empty-state .suggestion-chip:hover { background: var(--accent-soft); border-color: var(--border-strong); }
    #empty-state .empty-stats {
      display: flex;
      align-items: center;
      justify-content: center;
      flex-wrap: wrap;
      gap: 4px 18px;
      margin: 12px 0 0;
      padding: 6px 0 0;
      border-top: 1px solid var(--cursor-hairline);
    }
    #empty-state .empty-stats .stat-card {
      display: inline-flex;
      flex-direction: row;
      align-items: baseline;
      gap: 5px;
      min-width: 0;
      padding: 2px 0;
      border: 0;
      background: transparent;
      box-shadow: none;
      transform: none;
    }
    #empty-state .empty-stats .stat-icon { display: none; }
    #empty-state .empty-stats .stat-value {
      margin: 0;
      color: var(--fg);
      font-size: 13px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }
    #empty-state .empty-stats .stat-label { margin: 0; color: var(--fg-dim); font-size: 11px; }
    #empty-state .ra-chat-tips { justify-content: center; margin-block-start: 10px; }
    #empty-state .ra-chat-tips button { border-radius: 999px; }

    @media (max-width: 700px) {
      #tabbar #shell-guide-trigger { min-width: 26px; padding-inline: 4px; }
      #tabbar .ra-guide-trigger-label { display: none; }
      #tabbar #act-chat { margin-inline-start: 3px; }
      #tabbar #act-chat::after { inset-inline-start: -4px; }
      #ra-quick-guide-dialog .ra-guide-task-grid { grid-template-columns: minmax(0, 1fr); }
    }
    @media (max-width: 520px) {
      #main #tabbar { gap: 3px; padding-inline: 6px; }
      #main #tabbar .shell-breadcrumb { display: none; }
      #tabbar #shell-guide-trigger { width: 26px; min-width: 26px; padding-inline: 0; }
      #tabbar #shell-gpu-pill, #tabbar #shell-superagent-pill { padding-inline: 5px; gap: 3px; font-size: 11px; }
      #tabbar #shell-superagent-pill { justify-content: center; }
      #tabbar #shell-superagent-pill > span:first-child {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
      }
      #tabbar #shell-superagent-pill:not(:has(#shell-sa-badge:not([hidden])))::before { content: "SA" / ""; }
    }
    @media (max-width: 440px) {
      #tabbar #shell-gpu-pill, #tabbar #shell-superagent-pill { padding-inline: 4px; }
      #tabbar #shell-gpu-pill > svg { display: none; }
      #tabbar #shell-sa-badge {
        max-width: 54px;
        padding-inline: 3px;
        font-size: 10px;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      #main > #messages #empty-state .suggestion-chips { grid-template-columns: minmax(0, 1fr); }
    }
    @media (max-width: 400px) {
      #main #tabbar { gap: 2px; padding-inline: 4px; }
      #tabbar :is(#shell-nav-toggle, #shell-cmdk-trigger, #act-chat, #act-history,
        #shell-copilot-toggle, #btn-new, #shell-budget-pill) { width: 24px; min-width: 24px; }
      #tabbar #shell-gpu-pill { padding-inline: 3px; gap: 2px; }
      #tabbar #shell-superagent-pill { padding-inline: 3px; }
      #tabbar #shell-guide-trigger { width: 24px; min-width: 24px; }
    }
    @media (prefers-reduced-motion: reduce) {
      #ra-quick-guide-dialog, #ra-quick-guide-dialog .ra-guide-button, #ra-nav-tooltip,
      .ra-view-guide-strip .ra-guide-button, #tabbar #shell-guide-trigger,
      #empty-state :is(.suggestion-chip, .stat-card, .ra-guide-button) {
        animation: none;
        transition: none;
        transform: none;
      }
    }
  `;

  window.QuickGuide = {open, close, isOpen, mountTopbar, showViewGuide, resetDismissed};
  if (document.readyState === 'complete') init();
  else document.addEventListener('DOMContentLoaded', init, {once: true});
})();
