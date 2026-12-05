/* 学科工作台的实时变形与自进化工作室。 */
(() => {
  'use strict';

  const API = '/api/harness';
  const STUDIO_ID = 'workspace-harness';
  const PRODUCT_NAV_IDS = ['act-home', 'act-discovery', 'act-papers', 'act-chat', 'act-projects'];
  const UTILITY_NAV_IDS = ['nav-studio-gpu', 'nav-studio-control', 'btn-monitor-side', 'act-skills'];
  const NAV_IDS = [...PRODUCT_NAV_IDS, ...UTILITY_NAV_IDS];
  const MAX_NAV_ORDER = 100;
  const VIEWS = new Set(['home', 'chat', 'projects', 'reading', 'ideas', 'workflows']);
  const DENSITIES = ['compact', 'comfortable', 'spacious'];
  const TAB_LABELS = [
    ['presets', '🎓 学科模板'], ['papers', '📚 论文库自进化'],
    ['instruction', '✨ 自然语言改界面'], ['history', '🕒 版本历史与 Skill 导出'],
  ];
  const EXAMPLES = [
    ['AI/ML 推理加速', '我研究推理加速。首页用紧凑双栏，先放延迟与吞吐基准，再放消融方案和复现实验流水线。'],
    ['生物医学证据审稿', '我做生物医学证据审稿。首页突出证据分级、研究偏倚与审稿自查，对话提供证据核对快捷词。'],
    ['经济实证因果策略', '我做经济学实证。把数据、识别策略和稳健性检验放进首页，突出平行趋势和安慰剂检验。'],
  ];
  const WIDGET_LABELS = new Map([
    ['idea_blueprints', '方案思路'], ['domain_redlines', '领域避坑红线'], ['benchmark_matrix', '基准表'],
    ['checklist_board', '自查清单'], ['quick_launch_dock', '快捷动作'], ['workflow_stage_bar', '科研流水线'],
    ['prompt_shortcuts', '对话快捷词'],
  ]);
  const SOURCES = new Map([['preset', '学科模板'], ['papers', '论文库'], ['instruction', '自然语言'],
    ['rollback', '历史回滚']]);
  const SEVERITIES = new Map([['high', '高风险'], ['medium', '需留意'], ['info', '参考']]);
  const PRIMARY_COMMANDS = new Set(['confirm', 'apply-preset', 'apply-version']);
  const el = id => document.getElementById(id);
  const list = value => Array.isArray(value) ? value : [];
  const str = value => typeof value === 'string' ? value : '';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const bounded = (value, min, max, fallback) =>
    Number.isInteger(value) && value >= min && value <= max ? value : fallback;
  const segment = value => encodeURIComponent(value);
  const activePath = '/active';
  const versionPath = version => '/versions/' + segment(version.version_id) + '/apply';
  const validVersion = value => value?.spec && typeof value.spec === 'object' && !Array.isArray(value.spec);
  const button = (command, label, index = '', extra = '') =>
    `<button type="button" class="wh-button${PRIMARY_COMMANDS.has(command) ? ' wh-primary' : ''}"
      data-wh-command="${command}" data-wh-index="${index}"${extra}>${escapeHtml(label)}</button>`;
  const muted = message => `<p class="wh-muted">${escapeHtml(message)}</p>`;

  let factory, active = null, preview = null, studio = null, cockpit, observed;
  let epoch = 0, workspaceEpoch = 0, mutationPending = false, bootPending;
  const requestEpochs = new Map();
  let checklistStates = new Map();
  const pendingChecks = new Map();
  const STALE = Symbol('过期响应');

  async function request(channel, path, body, current = () => true, signal) {
    const token = ++epoch;
    requestEpochs.set(channel, token);
    const latest = () => requestEpochs.get(channel) === token && current();
    try {
      const options = {method: 'GET', credentials: 'same-origin', cache: 'no-store'};
      if (signal) options.signal = signal;
      if (body !== undefined) Object.assign(options, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
      });
      const response = await fetch(API + path, options);
      const data = await response.json().catch(() => null);
      if (!latest()) throw STALE;
      if (!response.ok || !data || (data.status !== 'ok' && path !== '/presets')) {
        throw new Error(str(data?.detail) || str(data?.detail?.[0]?.msg) || str(data?.message)
          || `请求失败（HTTP ${response.status}）`);
      }
      return data;
    } catch (error) {
      if (!latest()) throw STALE;
      throw error;
    } finally {
      if (requestEpochs.get(channel) === token) requestEpochs.delete(channel);
    }
  }

  function node(tag, id, parent) {
    const element = document.createElement(tag);
    if (id) element.id = id;
    parent?.appendChild(element);
    return element;
  }

  function notify(message, kind) {
    const status = el('wh-runtime-status');
    if (status) {
      status.textContent = message;
      status.dataset.kind = kind;
    }
    window.showToast?.(message, {type: kind});
  }

  const COMMON_CSS = `
    .wh-row {display:flex; align-items:center; flex-wrap:wrap; gap:6px 9px;}
    .wh-stack {display:grid; gap:10px; align-content:start; min-width:0;}
    .wh-card {
      display:grid; align-content:start; gap:8px; min-width:0; padding:var(--wh-pad,14px);
      border:1px solid var(--border); border-radius:10px; background:var(--bg-elevated);
      overflow-wrap:anywhere;
    }
    .wh-card :is(p,h2,h3,h4,ul,ol,dl,dd), .wh-stack > p {margin:0;}
    .wh-card :is(h3,h4) {color:var(--fg-strong); font-size:14px;}
    .wh-card li + li {margin-top:3px;}
    .wh-card :is(ul,ol) {padding-inline-start:18px;}
    .wh-button {
      max-width:100%; padding:5px 9px; min-height:29px; border:1px solid var(--border);
      border-radius:6px; color:var(--fg); background:var(--bg-input); font:inherit; font-size:12px;
      line-height:1.4; overflow-wrap:anywhere; cursor:pointer; box-shadow:none;
    }
    .wh-button:hover:not(:disabled) {background:var(--bg-hover); border-color:var(--border-strong);}
    .wh-button:focus-visible {outline:2px solid var(--focus-ring,var(--accent)); outline-offset:2px;}
    .wh-button:disabled {opacity:.58; cursor:default;}
    .wh-button.wh-primary {background:var(--fg-strong); color:var(--bg); border-color:var(--fg-strong); font-weight:650;}
    .wh-button.wh-primary:hover:not(:disabled) {background:var(--fg); color:var(--bg);}
    .wh-badge,.wh-nav-badge {
      display:inline-block; padding:1px 6px; border-radius:12px; border:1px solid var(--border);
      color:var(--accent-ink,var(--accent)); background:var(--accent-soft,var(--bg-input)); font-size:11px;
    }
    .wh-muted {font-size:12px; color:var(--fg-dim); overflow-wrap:anywhere;}
    .wh-status:empty {display:none;}
    .wh-status[data-kind="error"],.wh-severity-high .wh-severity {color:var(--error);}
    .wh-card .wh-severity-medium .wh-severity {color:var(--warning);}
    .wh-card .wh-severity-info .wh-severity {color:var(--info,var(--accent));}
    .wh-entries {display:grid; gap:8px;}
    .wh-entry {padding:9px; border:1px solid var(--border); border-radius:7px; display:grid; gap:6px;}
    .wh-entry[data-status="pinned"] {border-inline-start:3px solid var(--accent);}
    .wh-entry[data-status="dismissed"] {border-style:dashed;}
  `;

  const WORKSPACE_CSS = `
    :root[data-harness-density="compact"] {--wh-gap:8px; --wh-pad:9px; --wh-nav-height:30px; --wh-home-block:18px;}
    :root[data-harness-density="comfortable"] {--wh-gap:12px; --wh-pad:14px; --wh-nav-height:38px; --wh-home-block:28px;}
    :root[data-harness-density="spacious"] {--wh-gap:18px; --wh-pad:19px; --wh-nav-height:46px; --wh-home-block:38px;}
    :root[data-harness-density] #activity .activity-btn {height:auto; min-height:var(--wh-nav-height);}
    :root[data-harness-density] #research-home {padding-block:var(--wh-home-block);}
    :root[data-harness-density] #composer .composer-wrap {padding-block:calc(var(--wh-pad) / 2);}
    :root[data-harness-density] #empty-state .suggestion-chips {gap:var(--wh-gap);}
    #activity > .wh-collapsed-toggle {flex:none; order:10003; text-align:start;}
    #activity .activity-btn[hidden], #workspace-overview .activity-btn[hidden] {display:none !important;}
    #activity .wh-nav-badge, #workspace-overview .wh-nav-badge {margin-inline-start:auto; max-width:40%; overflow:hidden; text-overflow:ellipsis;}
    .wh-cockpit {
      margin-block-end:16px; min-width:0; font-size:13px; line-height:1.5;
      color:var(--fg); container-type:inline-size;
    }
    .wh-cockpit .wh-cockpit-head {margin-block-end:var(--wh-gap,12px); border-inline-start:3px solid var(--accent);}
    .wh-cockpit-head h2 {color:var(--fg-strong); font-size:19px; line-height:1.35;}
    .wh-cockpit-grid {
      display:grid; grid-template-columns:repeat(var(--wh-cols,2),minmax(0,1fr)); gap:var(--wh-gap,12px);
    }
    .wh-widget {grid-column:span var(--wh-span,1);}
    .wh-table-wrap {overflow:auto;}
    .wh-table {width:100%; border-collapse:collapse; font-size:12px; text-align:start;}
    .wh-table :is(th,td) {text-align:start; vertical-align:top; padding:6px 8px; border-bottom:1px solid var(--border);}
    .wh-table th {color:var(--fg-strong);}
    .wh-checklist {display:grid; gap:7px;}
    .wh-checklist label {display:flex; gap:7px; align-items:baseline; cursor:pointer;}
    .wh-checklist progress {width:100%; height:7px;}
    .wh-checklist input,.wh-checklist progress {accent-color:var(--accent);}
    .wh-workflow {display:flex; align-items:center; flex-wrap:wrap; gap:7px; list-style:none;}
    .wh-card .wh-workflow {padding-inline-start:0;}
    .wh-workflow li + li {margin-top:0;}
    .wh-workflow li + li::before {content:"→"; margin-inline-end:7px; color:var(--fg-dim);}
    #wh-composer-bar {padding:5px 5px 7px; border-bottom:1px solid var(--border); color:var(--fg);}
    #wh-composer-bar [data-wh-command="studio"] {margin-inline-start:auto;}
    #wh-preview-banner {
      display:flex; align-items:center; flex-wrap:wrap; justify-content:center; gap:7px;
      position:fixed; inset:12px max(10px,calc((100% - 850px) / 2)) auto; z-index:2100;
      padding:8px 12px; border:1px solid var(--accent); border-radius:9px;
      background:var(--bg-elevated); color:var(--fg-strong); box-shadow:0 8px 24px #0004;
      font-size:13px; overflow-wrap:anywhere;
    }
    @container (max-width:730px) {
      .wh-cockpit-grid[data-wh-columns="3"] {grid-template-columns:repeat(2,minmax(0,1fr));}
      .wh-widget[data-wh-span="3"] {grid-column:span 2;}
    }
    @container (max-width:450px) {
      .wh-cockpit-grid[data-wh-columns] {grid-template-columns:minmax(0,1fr);}
      .wh-widget[data-wh-span] {grid-column:1;}
    }
    @media(max-width:610px) {
      .wh-cockpit-grid[data-wh-columns] {grid-template-columns:minmax(0,1fr);}
      .wh-widget[data-wh-span] {grid-column:1;}
    }
  `;

  const STUDIO_CSS = `
    #workspace-harness-modal {
      box-sizing:border-box; width:min(1080px,calc(100vw - 24px)); max-width:none; max-height:90vh;
      margin:auto; padding:0; overflow:hidden; border:1px solid var(--border-strong); border-radius:13px;
      background:var(--bg); color:var(--fg); box-shadow:0 20px 70px #0006; font:14px/1.5 var(--font-ui,system-ui);
    }
    #workspace-harness-modal[open] {display:flex; flex-direction:column;}
    #workspace-harness-modal::backdrop {background:#0007;}
    #workspace-harness-modal [hidden] {display:none !important;}
    .wh-studio-head {justify-content:space-between; padding:13px 18px; background:var(--bg-elevated);}
    .wh-studio-head h2 {font-size:18px; color:var(--fg-strong); margin:0;}
    .wh-tabs {padding:8px 18px; border-block:1px solid var(--border);}
    .wh-tabs button {background:transparent; border-color:transparent;}
    .wh-tabs [aria-selected="true"] {background:var(--bg-active); border-color:var(--border-strong); font-weight:650;}
    .wh-studio-body {padding:14px 18px 18px; overflow:auto; min-height:0;}
    .ra-studio-embedded .wh-studio-body {flex:1;}
    .wh-studio-body :is(input:not([type=checkbox]),textarea,select) {
      max-width:100%; padding:6px 8px; border:1px solid var(--border); border-radius:6px;
      background:var(--bg-input); color:var(--fg); font:inherit; box-sizing:border-box;
    }
    .wh-studio-body textarea {width:100%; min-height:94px; resize:vertical;}
    .wh-field {display:grid; gap:4px;}
    .wh-candidates {
      display:grid; grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr)); align-items:stretch; gap:9px;
    }
    .wh-candidates .wh-card > .wh-row:last-child {align-self:end;}
    .wh-version-active {border-color:var(--accent);}
    .wh-studio-body summary {cursor:pointer; color:var(--fg-strong);}
    .wh-studio-body details > :not(summary) {margin-block-start:6px;}
    #wh-export-content {min-height:170px; font-family:var(--font-mono,monospace);}
    #workspace-harness-modal[data-wh-modeless] {top:85px; margin:0 auto; max-height:calc(100dvh - 100px);}
  `;

  // 保留原节点及普通文本节点的身份，恢复时也保留原来的点击监听器。
  function captureLabel(wrapper) {
    if (!wrapper) return null;
    const children = Array.from(wrapper.childNodes);
    const titleNodes = children.filter(child => child.nodeType === 3);
    const subtitle = wrapper.querySelector('small');
    return {wrapper, children, titleNodes, subtitle, subtitleChildren: Array.from(subtitle?.childNodes || [])};
  }

  function restoreLabel(label) {
    if (!label) return;
    label.wrapper.replaceChildren(...label.children);
    label.subtitle?.replaceChildren(...label.subtitleChildren);
  }

  function setLabel(label, title, subtitle) {
    if (!label) return;
    restoreLabel(label);
    if (typeof title === 'string') {
      const marker = label.titleNodes[0] || label.wrapper.firstChild;
      label.wrapper.insertBefore(document.createTextNode(title), marker);
      for (const original of label.titleNodes) original.remove();
    }
    if (typeof subtitle === 'string') {
      const small = label.subtitle || node('small', '', label.wrapper);
      small.textContent = subtitle;
    }
  }

  function captureEmpty() {
    const root = el('empty-state');
    if (!root) return null;
    const fields = ['h2', 'p', '.suggestion-chips'].map(selector => root.querySelector(selector));
    return {root, fields, children: fields.map(field => Array.from(field?.childNodes || []))};
  }

  function restoreEmpty() {
    const snapshot = factory?.empty;
    if (!snapshot) return;
    snapshot.fields.forEach((field, i) => field?.replaceChildren(...snapshot.children[i]));
  }

  function captureFactorySnapshot() {
    if (factory) return;
    const nav = el('activity');
    const overview = el('workspace-overview');
    const navRoots = [nav, overview].filter(Boolean);
    const inNav = item => item && navRoots.some(root => root.contains(item));
    const brand = document.querySelector('.shell-brand');
    const input = el('input');
    factory = {
      brand: captureLabel(brand?.querySelector('div') || brand),
      nav, overview, navRoots, empty: captureEmpty(), input, placeholder: input?.getAttribute('placeholder'),
      drawer: currentLayout().drawer,
      navItems: NAV_IDS.map(el).filter(inNav).map(item => ({
        item,
        label: captureLabel(Array.from(item.children).find(child => child.tagName === 'SPAN') || item),
        hidden: item.getAttribute('hidden'), ariaLabel: item.getAttribute('aria-label'), title: item.getAttribute('title'),
        order: item.style.getPropertyValue('order'), orderPriority: item.style.getPropertyPriority('order'),
        display: item.style.getPropertyValue('display'), displayPriority: item.style.getPropertyPriority('display'),
        hadStyle: item.hasAttribute('style'),
      })),
    };
  }

  function restoreAttribute(element, key, value) {
    if (!element) return;
    if (value == null) element.removeAttribute(key);
    else element.setAttribute(key, value);
  }

  function restoreNavItem(row) {
    const {item} = row;
    item.style.setProperty('order', row.order, row.orderPriority);
    item.style.setProperty('display', row.display, row.displayPriority);
    if (!row.hadStyle && !item.getAttribute('style')) item.removeAttribute('style');
    restoreAttribute(item, 'hidden', row.hidden);
    restoreAttribute(item, 'title', row.title);
    restoreAttribute(item, 'aria-label', row.ariaLabel);
    item.querySelector('.wh-nav-badge')?.remove();
    restoreLabel(row.label);
  }

  function applyNavigation(overrides) {
    const rows = new Map(list(overrides).filter(row => row && NAV_IDS.includes(row.id)).map(row => [row.id, row]));
    const collapsed = [];
    const inNav = item => factory.navRoots?.some(root => root.contains(item));
    factory.nav?.querySelector('.wh-collapsed-toggle')?.remove();
    for (const snapshot of factory.navItems) {
      if (!inNav(snapshot.item)) continue;
      restoreNavItem(snapshot);
      const {item, label} = snapshot;
      const row = rows.get(item.id);
      if (!row) continue;
      if (bounded(row.order, 0, MAX_NAV_ORDER, null) !== null) item.style.setProperty('order', row.order);
      setLabel(label, str(row.label) || undefined, str(row.subtitle) || undefined);
      if (str(row.label)) {
        item.setAttribute('title', row.label);
        if (snapshot.ariaLabel !== null) item.setAttribute('aria-label', row.label);
      }
      if (str(row.badge)) {
        const badge = node('span', '', item);
        badge.className = 'wh-nav-badge';
        badge.textContent = row.badge;
      }
      if (row.hidden === true) collapsed.push(snapshot);
    }
    if (!collapsed.length || !factory.nav) return;
    const toggle = node('button', '', factory.nav);
    toggle.type = 'button';
    toggle.className = 'wh-button wh-collapsed-toggle';
    toggle.setAttribute('aria-controls', collapsed.map(({item}) => item.id).join(' '));
    let expanded = false;
    function sync() {
      toggle.setAttribute('aria-expanded', String(expanded));
      toggle.textContent = `已折叠 ${collapsed.length} 项 · ${expanded ? '重新折叠' : '临时展开'}`;
      for (const {item, hidden, display, displayPriority} of collapsed) {
        if (expanded) {
          restoreAttribute(item, 'hidden', hidden);
          item.style.setProperty('display', display, displayPriority);
        } else {
          item.hidden = true;
          item.style.setProperty('display', 'none', 'important');
        }
      }
    }
    toggle.addEventListener('click', () => { expanded = !expanded; sync(); });
    sync();
  }

  function applyStyles(visual, overrides) {
    const density = visual.density;
    const root = document.documentElement;
    if (DENSITIES.includes(density)) root.dataset.harnessDensity = density;
    else delete root.dataset.harnessDensity;
    const width = bounded(visual.sidebar_width_px, 180, 320, null);
    const accent = str(visual.accent_color);
    const tokens = [];
    if (width !== null) tokens.push(`--cursor-sidebar-width:${width}px;`);
    if (accent.length === 7 && /^#[0-9a-fA-F]{6}$/.test(accent)) {
      tokens.push(`--accent:${accent} !important;
        --accent-soft:color-mix(in srgb,var(--accent) 13%,var(--bg));
        --accent-ink:color-mix(in srgb,var(--accent) 54%,var(--fg));`);
    }
    const navOrders = new Map(list(overrides)
      .filter(row => NAV_IDS.includes(row?.id) && bounded(row.order, 0, MAX_NAV_ORDER, null) !== null)
      .map(row => [row.id, row.order]));
    // 对话和新建按钮同行，按整行排序。项目树及底部工具保留各自分组。
    const globalIds = PRODUCT_NAV_IDS.filter(id => id !== 'act-projects');
    const navCss = globalIds.some(id => navOrders.has(id)) ? globalIds.map((id, index) => {
      const selector = `#${id}`;
      return `#activity .shell-nav-global > ${selector} {order:${navOrders.get(id) ?? index};}`;
    }).join('') : '';
    const utilityCss = UTILITY_NAV_IDS.some(id => navOrders.has(id)) ? `
      #workspace-overview .wo-section > #nav-studio-control {order:1;}
      #activity .shell-nav-bottom > :is(#sidebar-runtime-slot,#sidebar-utility-dock,.shell-account) {order:${MAX_NAV_ORDER + 1};}
      #activity .shell-utility-dock #act-skills {order:1;}
      #activity .shell-utility-dock :is(#btn-theme,#btn-settings,#shell-guide-trigger) {order:${MAX_NAV_ORDER + 1};}
    ` : '';
    const style = el('wh-runtime-style') || node('style', 'wh-runtime-style', document.head);
    style.textContent = COMMON_CSS + WORKSPACE_CSS + navCss + utilityCss +
      (tokens.length ? `:root:root {${tokens.join('')}}` : '');
  }

  function renderEmpty(composer) {
    if (factory.empty?.root !== el('empty-state')) factory.empty = captureEmpty();
    restoreEmpty();
    const [title, subtitle, chips] = factory.empty?.fields || [];
    if (title && typeof composer.empty_title === 'string') title.textContent = composer.empty_title;
    if (subtitle && typeof composer.empty_subtitle === 'string') subtitle.textContent = composer.empty_subtitle;
    if (chips && Array.isArray(composer.suggestion_chips)) {
      chips.replaceChildren();
      for (const prompt of composer.suggestion_chips.filter(value => str(value))) {
        const chip = node('button', '', chips);
        chip.type = 'button';
        chip.className = 'suggestion-chip';
        chip.textContent = prompt;
        chip.addEventListener('click', () => runAction('prefill_chat', prompt));
      }
    }
  }

  const ACTIONS = new Map([
    ['prefill_chat', prompt => {
      const input = el('input');
      if (!input) return false;
      window.setActivity?.('chat');
      input.value = prompt;
      input.dispatchEvent(new Event('input', {bubbles: true}));
      input.focus();
    }],
    ['open_multi_option', prompt => invoke(window.MultiOptionStudio, 'open', prompt)],
    ['open_paper_studio', () => invoke(window.PaperStudio, 'open')],
    ['open_gpu_cluster', () => invoke(window.GpuClusterPanel, 'open')],
    ['open_token_efficiency', () => invoke(window.TokenEfficiencyPanel, 'open')],
    ['open_reading', () => invoke(window.ResearchShell, 'open', 'reading')],
    ['open_ideas', () => invoke(window.ResearchShell, 'open', 'ideas')],
    ['open_reports', () => invoke(window.ResearchShell, 'open', 'reports')],
    ['open_projects', () => invoke(window, 'setActivity', 'projects')],
    ['open_workflows', () => invoke(window, 'setActivity', 'workflows')],
    ['open_papers', () => invoke(window.Papers, 'openPanel')],
    ['open_harness_studio', () => openStudio()],
  ]);

  function invoke(owner, method, ...args) {
    if (typeof owner?.[method] !== 'function') return false;
    return owner[method](...args);
  }

  function runAction(action, prompt = '') {
    if (!ACTIONS.has(action)) return false;
    try {
      if (action !== 'open_harness_studio' && studioOpen() && !studio.embedded) closeStudio(false);
      const result = ACTIONS.get(action)(str(prompt));
      if (result === false) notify('此入口暂不可用。', 'error');
      return result;
    } catch {
      notify('此入口暂不可用，请稍后重试。', 'error');
      return false;
    }
  }

  function actionButton(item) {
    const action = item?.action || (str(item?.prompt) ? 'prefill_chat' : '');
    if (!ACTIONS.has(action)) return '';
    return `<button type="button" class="wh-button" data-wh-action="${escapeHtml(action)}" title="${escapeHtml(item.description)}"
      data-wh-prompt="${escapeHtml(item.prompt)}">${escapeHtml(item.label || item.title || item.prompt || WIDGET_LABELS.get(action) || action)}</button>`;
  }

  function bindRuntimeActions(host, version) {
    host.addEventListener('click', event => {
      const action = event.target.closest('[data-wh-action]');
      if (action) return runAction(action.dataset.whAction, action.dataset.whPrompt);
      const control = event.target.closest('[data-wh-command]');
      if (!control) return;
      if (control.dataset.whCommand === 'studio') return openStudio();
      if (control.dataset.whCommand === 'inject') {
        return sendFeedback(version, {inject_redlines_into_chat: version.spec.inject_redlines_into_chat !== true}, control);
      }
      if (control.dataset.whCommand === 'feedback') {
        const {whType, whItem, whStatus} = control.dataset;
        return sendFeedback(version, {item_type: whType, item_id: whItem, status: whStatus}, control);
      }
    });
    host.addEventListener('change', event => {
      if ('whCheck' in event.target.dataset) return saveChecklist(version, event.target);
    });
  }

  function domainName(version) {
    return str(version.knowledge?.domain_profile?.name) || str(version.spec?.visual?.brand_title)
      || str(version.discipline) || '科研工作台';
  }

  function injectionSwitch(version) {
    const enabled = version.spec.inject_redlines_into_chat === true;
    const locked = preview || !str(version.version_id);
    return button('inject', '对话红线注入 · ' + (enabled ? '开' : '关'), '',
      ` aria-pressed="${enabled}"${locked ? ' disabled' : ''}`);
  }

  function renderComposer(version) {
    const composer = version.spec.composer || {};
    const host = el('composer');
    el('wh-composer-bar')?.remove();
    renderEmpty(composer);
    restoreAttribute(factory.input, 'placeholder',
      typeof composer.input_placeholder === 'string' ? composer.input_placeholder : factory.placeholder);
    if (!host) return;
    const bar = node('div', 'wh-composer-bar');
    bar.className = 'wh-row';
    bar.setAttribute('aria-label', '领域快捷条');
    bar.innerHTML = `<span class="wh-badge">${escapeHtml(domainName(version))}</span>
      ${injectionSwitch(version)}${list(composer.quick_chips).map(actionButton).join('')}
      ${button('studio', '🧬 调整界面')}`;
    host.insertBefore(bar, host.firstChild);
    bindRuntimeActions(bar, version);
  }

  function field(label, value) {
    return value ? `<p><strong>${label}</strong> ${escapeHtml(value)}</p>` : '';
  }

  function feedbackButton(type, item, status, label, version) {
    if (typeof item.id !== 'string') return '';
    const saved = item.status === status;
    return button('feedback', saved ? (status === 'pinned' ? '已钉选' : '已忽略') : label, '',
      ` data-wh-type="${type}" data-wh-item="${escapeHtml(item.id)}" data-wh-status="${status}"` +
      (preview || !str(version.version_id) || saved ? ' disabled' : ''));
  }

  function renderBlueprints(items, version, interactive) {
    if (!items.length) return muted('暂无方案思路。');
    return `<div class="wh-entries">${items.filter(Boolean).map(item => {
      const prompt = [
        `请评估科研方案《${str(item.title)}》。`,
        item.hypothesis && '假设：' + item.hypothesis,
        item.novelty_vs_sota && '相对 SOTA 创新：' + item.novelty_vs_sota,
        item.kill_test && 'Kill Test：' + item.kill_test,
        list(item.supporting_paper_ids).length && '支撑论文：' + item.supporting_paper_ids.join('、'),
      ].filter(Boolean).join('\n');
      return `<article class="wh-entry wh-blueprint" data-status="${escapeHtml(item.status)}">
        <h4>${escapeHtml(item.title)}</h4>
        ${field('假设', item.hypothesis)}${field('相对 SOTA 创新', item.novelty_vs_sota)}
        ${field('Kill Test', item.kill_test)}${field('风险', SEVERITIES.get(item.risk_level) || (item.risk_level === 'low' ? '低风险' : ''))}
        ${field('支撑论文', list(item.supporting_paper_ids).join('、'))}
        ${interactive ? `<div class="wh-row">
          ${actionButton({action: 'open_multi_option', prompt, label: '🔀 送入多方案对比'})}
          ${actionButton({action: 'prefill_chat', prompt, label: '💬 进对话'})}
          ${feedbackButton('blueprint', item, 'pinned', '📌 钉选', version)}
          ${feedbackButton('blueprint', item, 'dismissed', '✕ 忽略', version)}
        </div>` : ''}
      </article>`;
    }).join('')}</div>`;
  }

  function renderRedlines(items, version, interactive) {
    const rows = items.filter(Boolean).map(item => {
      const severity = SEVERITIES.has(item.severity) ? item.severity : 'info';
      const evidence = Number.isSafeInteger(item.evidence_count) ? item.evidence_count : list(item.supporting_paper_ids).length;
      return `<article class="wh-entry wh-redline wh-severity-${severity}" data-status="${escapeHtml(item.status)}">
        <div class="wh-row"><span class="wh-badge wh-severity">${SEVERITIES.get(severity)}</span>
          <span class="wh-muted">${escapeHtml(item.category)} · ${evidence} 篇印证论文</span></div>
        <h4>${escapeHtml(item.rule)}</h4>${field('理由', item.rationale)}
        ${interactive ? `<div class="wh-row">
          ${feedbackButton('redline', item, 'pinned', '📌 钉选进对话', version)}
          ${feedbackButton('redline', item, 'dismissed', '✕ 忽略', version)}
        </div>` : ''}
      </article>`;
    }).join('');
    return (interactive ? `<div class="wh-row">${injectionSwitch(version)}</div>` : '') +
      (rows ? `<div class="wh-entries">${rows}</div>` : muted('暂无避坑红线。'));
  }

  function renderBenchmarks(items) {
    if (!items.length) return muted('暂无基准数据。');
    return `<div class="wh-table-wrap"><table class="wh-table">
      <thead><tr><th scope="col">数据集</th><th scope="col">指标</th><th scope="col">关键基线</th><th scope="col">备注</th></tr></thead>
      <tbody>${items.filter(Boolean).map(item => `<tr><th scope="row">${escapeHtml(item.name)}</th>
        <td>${escapeHtml(item.metric)}</td><td>${escapeHtml(list(item.key_baselines).join('、'))}</td>
        <td>${escapeHtml(item.notes)}</td></tr>`).join('')}</tbody>
    </table></div>`;
  }

  function checkKey(version, id) {
    return JSON.stringify([version.version_id, id]);
  }

  function renderChecklist(items, version) {
    const rows = items.filter(item => str(item?.id) && str(item.label || item.text || item.title));
    if (!rows.length) return muted('暂无自查项目。');
    return `<div class="wh-checklist">
      <progress aria-label="自查进度" max="${rows.length}" value="0"></progress><span class="wh-muted wh-progress"></span>
      ${rows.map(item => `<label><input type="checkbox" data-wh-check="${escapeHtml(item.id)}"
        ${preview || !str(version.version_id) ? 'disabled' : ''}> <span>${escapeHtml(item.label || item.text || item.title)}
        ${item.description ? `<small class="wh-muted">${escapeHtml(item.description)}</small>` : ''}</span></label>`).join('')}
    </div>`;
  }

  const visibleKnowledge = (value, config) => list(value).slice(0, bounded(config.limit, 1, 12, 6));
  const WIDGETS = new Map([
    ['idea_blueprints', (config, knowledge, version) => renderBlueprints(visibleKnowledge(knowledge.idea_blueprints, config), version, true)],
    ['domain_redlines', (config, knowledge, version) => renderRedlines(visibleKnowledge(knowledge.domain_redlines, config), version, true)],
    ['benchmark_matrix', (config, knowledge) => renderBenchmarks(visibleKnowledge(knowledge.benchmarks, config))],
    ['checklist_board', (config, knowledge, version) => renderChecklist(list(config.items), version)],
    ['quick_launch_dock', config => renderActions(list(config.items))],
    ['workflow_stage_bar', config => renderActions(list(config.stages), true)],
    ['prompt_shortcuts', config => renderActions(list(config.items))],
  ]);

  function renderActions(items, workflow = false) {
    const controls = items.map(item => typeof item === 'string' ?
      actionButton({prompt: item}) : actionButton(item)).filter(Boolean);
    if (!controls.length) return muted('暂无快捷入口。');
    if (workflow) return `<ol class="wh-workflow">${controls.map(control => `<li>${control}</li>`).join('')}</ol>`;
    return `<div class="wh-row">${controls.join('')}</div>`;
  }

  function syncChecklist() {
    if (!cockpit) return;
    const version = preview?.version || active;
    const showSaved = version.version_id && version.version_id === active?.version_id;
    for (const board of cockpit.querySelectorAll('.wh-checklist')) {
      const inputs = Array.from(board.querySelectorAll('[data-wh-check]'));
      for (const input of inputs) {
        const id = input.dataset.whCheck;
        const pending = !preview && pendingChecks.get(checkKey(version, id));
        input.checked = pending ? pending.checked : Boolean(showSaved && checklistStates.get(id) === true);
        input.disabled = Boolean(preview || !str(version.version_id) || pending);
      }
      const done = inputs.filter(input => input.checked).length;
      board.querySelector('progress').value = done;
      board.querySelector('.wh-progress').textContent = `${done} / ${inputs.length} 已完成`;
    }
  }

  function mountCockpit() {
    const inStudio = studio?.embedded && preview?.owner === studio;
    const host = inStudio ? studio.el('studio-preview') : el('research-home') || el('wh-studio-preview');
    if (host && cockpit && host.firstChild !== cockpit) host.insertBefore(cockpit, host.firstChild);
  }

  function renderCockpit(version) {
    cockpit?.remove();
    cockpit = node('section', 'wh-cockpit');
    cockpit.className = 'wh-cockpit';
    cockpit.setAttribute('aria-label', '学科驾驶舱');
    const knowledge = version.knowledge || {};
    const columns = bounded(version.spec.visual?.grid_columns, 1, 3, 2);
    const widgets = list(version.spec.widgets).filter(item => WIDGETS.has(item?.type));
    cockpit.innerHTML = `<div class="wh-card wh-cockpit-head">
      <h2>${escapeHtml(domainName(version))}</h2>
      ${knowledge.domain_profile?.summary ? muted(knowledge.domain_profile.summary) : ''}
      <div id="wh-runtime-status" class="wh-muted wh-status" role="status"></div>
    </div>
    <div class="wh-cockpit-grid" data-wh-columns="${columns}" style="--wh-cols:${columns}">
      ${widgets.map(widget => {
        const span = Math.min(columns, bounded(widget.span, 1, 3, 1));
        return `<section class="wh-card wh-widget" data-wh-span="${span}" style="--wh-span:${span}">
          <h3>${escapeHtml(widget.title || WIDGET_LABELS.get(widget.type))}</h3>
          ${WIDGETS.get(widget.type)(widget.config || {}, knowledge, version)}
        </section>`;
      }).join('')}
    </div>`;
    bindRuntimeActions(cockpit, version);
    mountCockpit();
    syncChecklist();
  }

  function observeApp() {
    if (observed || typeof MutationObserver !== 'function') return;
    observed = new MutationObserver(() => {
      const version = preview?.version || active;
      if (!version) return;
      mountCockpit();
      if ((factory.empty?.root || null) !== el('empty-state')) renderEmpty(version.spec.composer || {});
    });
    for (const host of [el('research-home'), el('messages')]) {
      if (host) observed.observe(host, {childList: true});
    }
  }

  function clearWorkspace() {
    observed?.disconnect();
    observed = null;
    if (factory) {
      restoreLabel(factory.brand);
      for (const row of factory.navItems) restoreNavItem(row);
      factory.nav?.querySelector('.wh-collapsed-toggle')?.remove();
      restoreEmpty();
      restoreAttribute(factory.input, 'placeholder', factory.placeholder);
    }
    cockpit?.remove();
    cockpit = null;
    for (const id of ['wh-runtime-style', 'wh-composer-bar', 'wh-preview-banner']) el(id)?.remove();
    delete document.documentElement.dataset.harnessDensity;
  }

  function renderWorkspace() {
    const version = preview?.version || active;
    if (!version) return clearWorkspace();
    captureFactorySnapshot();
    applyStyles(version.spec.visual || {}, version.spec.nav_overrides);
    const {brand_title, brand_subtitle} = version.spec.visual || {};
    setLabel(factory.brand, brand_title, brand_subtitle);
    applyNavigation(version.spec.nav_overrides);
    renderComposer(version);
    renderCockpit(version);
    observeApp();
  }

  function currentLayout() {
    return {
      view: document.body.dataset.activeView || window.Chat?.currentView,
      drawer: window.CopilotDrawer?.isOpen?.(),
    };
  }

  function goTo(view) {
    if (VIEWS.has(view)) window.setActivity?.(view);
  }

  function setDrawer(open) {
    const drawer = window.CopilotDrawer;
    if (typeof open === 'boolean' && drawer?.isOpen?.() !== open) {
      if (open) drawer?.open?.();
      else drawer?.close?.();
    }
  }

  function restoreLayout(layout) {
    if (!layout) return;
    if (currentLayout().view !== layout.view && layout.view && !layout.view.startsWith('studio:')) {
      if (['discovery', 'reports', 'tasks'].includes(layout.view)) window.ResearchShell?.open?.(layout.view);
      else window.setActivity?.(layout.view);
    }
    setDrawer(layout.drawer);
  }

  function applyPreferredLayout(version) {
    const visual = version.spec.visual || {};
    if (visual.default_activity !== currentLayout().view) goTo(visual.default_activity);
    setDrawer(visual.copilot_default_open);
  }

  function adopt(version, states) {
    ++workspaceEpoch;
    const previous = preview;
    preview = null;
    if (active?.version_id !== version.version_id) checklistStates.clear();
    active = version;
    if (states) checklistStates = new Map(Object.entries(states));
    el('wh-preview-banner')?.remove();
    renderWorkspace();
    if (previous) restoreLayout(previous.layout);
    applyPreferredLayout(version);
    refreshStudioWorkspace();
  }

  function applyVersionData(version, states) {
    if (!validVersion(version) || mutationPending) return false;
    adopt(version, states?.checklist_states ?? states);
    return true;
  }

  function restoreFactory() {
    if (mutationPending) return false;
    clearActive();
    return true;
  }

  function clearActive() {
    ++workspaceEpoch;
    const previous = preview;
    const hadActive = Boolean(active);
    preview = null;
    active = null;
    checklistStates.clear();
    clearWorkspace();
    if (previous) restoreLayout(previous.layout);
    if (hadActive) setDrawer(factory?.drawer);
    refreshStudioWorkspace();
  }

  async function loadActive() {
    const token = workspaceEpoch;
    try {
      const data = await request('boot', activePath, undefined, () => token === workspaceEpoch && !mutationPending);
      if (data.is_factory !== true && data.active !== null && !validVersion(data.active)) return;
      const version = data.is_factory === true ? null : data.active;
      if (preview) {
        active = version;
        checklistStates = new Map(Object.entries(data.checklist_states || {}));
        refreshStudioWorkspace();
      } else if (version) adopt(version, data.checklist_states);
      else clearActive();
    } catch { /* 后端尚未就绪时保留当前工作台。 */ }
  }

  function boot() {
    if (!bootPending && !mutationPending && !preview) {
      bootPending = loadActive().finally(() => { bootPending = null; });
    }
    return bootPending;
  }

  let checklistEpoch = 0;
  async function refreshChecklist(version, token) {
    const revision = checklistEpoch;
    try {
      const data = await request('checklist-state', activePath, undefined,
        () => token === workspaceEpoch && revision === checklistEpoch);
      if (data.active?.version_id === version.version_id && data.checklist_states) {
        checklistStates = new Map(Object.entries(data.checklist_states));
        syncChecklist();
      }
    } catch { /* 已应用的界面仍可用，下次启动时重新读取完成状态。 */ }
  }

  async function saveChecklist(version, input) {
    const id = input.dataset.whCheck;
    const key = checkKey(version, id);
    if (preview || active?.version_id !== version.version_id || !id || !str(version.version_id) || pendingChecks.has(key)) {
      syncChecklist();
      return;
    }
    const entry = {checked: input.checked};
    const body = {checked: entry.checked, version_id: version.version_id};
    ++checklistEpoch;
    pendingChecks.set(key, entry);
    syncChecklist();
    try {
      const data = await request(key, '/checklist/' + segment(id), body);
      if (active?.version_id === version.version_id) checklistStates.set(id, data.checked === true);
    } catch (error) {
      if (error !== STALE && active?.version_id === version.version_id && !preview) {
        notify('保存自查进度失败，已还原勾选。', 'error');
      }
    } finally {
      ++checklistEpoch;
      pendingChecks.delete(key);
      syncChecklist();
    }
  }

  function previewVersionData(version, presetId = '', rollback = false) {
    if (!validVersion(version) || mutationPending) return false;
    const owner = studio?.embedded && studioOpen() ? studio : null;
    preview = {
      version, owner,
      path: str(presetId) ? '/presets/' + segment(presetId) + '/apply' :
        (str(version.version_id) ? (rollback ? '/rollback' : versionPath(version)) : ''),
      body: rollback ? {version_id: version.version_id} : {},
      layout: preview?.layout || currentLayout(),
    };
    renderWorkspace();
    if (!owner && el('research-home') && el('view-home') && currentLayout().view !== 'home') goTo('home');
    setDrawer(version.spec.visual?.copilot_default_open);
    updateStudioPreview();
    renderBanner();
    return true;
  }

  function cancelPreview({suspending = false} = {}) {
    if (!preview || (mutationPending && !suspending)) return false;
    const {layout} = preview;
    preview = null;
    el('wh-preview-banner')?.remove();
    renderWorkspace();
    if (!suspending) restoreLayout(layout);
    else if (currentLayout().view !== 'chat') setDrawer(layout.drawer);
    refreshStudioWorkspace();
    if (studio?.paused) showStudio(studio);
    return true;
  }

  function renderBanner() {
    el('wh-preview-banner')?.remove();
    const banner = node('aside', 'wh-preview-banner', document.body);
    banner.setAttribute('aria-label', '实时预览');
    banner.innerHTML = `<strong role="status">正在预览界面方案《${escapeHtml(preview.version.title || domainName(preview.version))}》</strong>
      ${button('confirm', '✅ 确认应用', '', preview.path ? ' id="wh-preview-confirm"' : ' disabled')}
      ${button('cancel', '↩️ 取消恢复', '', ' id="wh-preview-cancel"')}
      ${button('compare', '返回工作室', '', ' id="wh-preview-studio"')}
      <span id="wh-preview-status" class="wh-muted wh-status" role="status"></span>`;
    banner.addEventListener('click', event => {
      const command = event.target.closest('[data-wh-command]')?.dataset.whCommand;
      if (command === 'confirm' && preview?.path) return applyRemote(preview.path, preview.body, '界面方案已应用。');
      if (command === 'cancel') return cancelPreview();
      if (command === 'compare') return openStudio();
    });
  }

  function setMutationPending(pending) {
    mutationPending = pending;
    for (const root of [studio?.dialog, el('wh-preview-banner'), cockpit, el('wh-composer-bar')]) {
      for (const control of root?.querySelectorAll('[data-wh-mutate]') || []) control.disabled = pending;
    }
    for (const buttonId of ['wh-preview-confirm', 'wh-preview-cancel']) {
      const control = el(buttonId);
      if (control) control.disabled = pending;
    }
  }

  async function applyRemote(path, body, success, reset = false) {
    if (mutationPending) return;
    setMutationPending(true);
    ++workspaceEpoch;
    const owner = studio;
    const bannerStatus = el('wh-preview-status');
    studioStatus(owner, '正在更新界面…');
    if (bannerStatus) bannerStatus.textContent = '正在应用…';
    try {
      const data = await request('mutation', path, body);
      if ((reset && data.is_factory !== true) || (!reset && !validVersion(data.version))) {
        throw new Error('服务返回了无法读取的界面版本。');
      }
      if (reset) clearActive();
      else {
        adopt(data.version, data.checklist_states);
        if (!data.checklist_states) void refreshChecklist(data.version, workspaceEpoch);
      }
      studioStatus(studio, success);
      notify(success, 'success');
      if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
        window.dispatchEvent(new CustomEvent('ra:harness-updated', {
          detail: {source: 'domain_evolution', reset, versionId: data.unified_version_id || data.version?.version_id || ''},
        }));
      }
      if (studioOpen() && !studio.loading.has('history') && studio.tab === 'history') void loadTab(studio, 'history');
      return data;
    } catch (error) {
      const message = `界面更新未完成。 ${error.message || '请稍后重试。'}`;
      studioStatus(owner, message, 'error');
      if (bannerStatus) {
        bannerStatus.textContent = message;
        bannerStatus.dataset.kind = 'error';
      }
      notify(message, 'error');
    } finally {
      setMutationPending(false);
    }
  }

  async function sendFeedback(version, changes, control) {
    if (mutationPending || preview || active?.version_id !== version.version_id || !str(version.version_id)) return;
    setMutationPending(true);
    control.disabled = true;
    try {
      const data = await request('mutation', '/feedback', {version_id: version.version_id, ...changes});
      if (!validVersion(data.version) || data.version.version_id !== version.version_id) {
        throw new Error('服务返回了无法读取的反馈版本。');
      }
      active = data.version;
      renderComposer(active);
      renderCockpit(active);
      notify('领域反馈已保存。', 'success');
    } catch {
      notify('保存领域反馈失败，请稍后重试。', 'error');
    } finally {
      control.disabled = false;
      setMutationPending(false);
    }
  }

  const mutationButton = (command, label, index = '') => button(command, label, index, ' data-wh-mutate');

  const STUDIO_MARKUP = `
    <header class="wh-studio-head wh-row">
      <h2 id="wh-studio-title">自进化工作室</h2>
      ${button('close', '关闭', '', ' id="wh-studio-close"')}
    </header>
    <nav class="wh-row wh-tabs" role="tablist" aria-label="工作室功能">
      ${TAB_LABELS.map(([id, label]) => button('tab', label, id, ` id="wh-tab-${id}" role="tab"
        aria-controls="wh-panel-${id}" aria-selected="false" tabindex="-1"`)).join('')}
    </nav>
    <div class="wh-studio-body wh-stack">
      <p id="wh-studio-status" class="wh-muted wh-status" role="status"></p>
      <div id="wh-studio-preview" hidden></div>
      <section id="wh-panel-presets" role="tabpanel" aria-labelledby="wh-tab-presets" class="wh-stack" hidden>
        <div id="wh-presets-results" class="wh-candidates"></div>
      </section>
      <section id="wh-panel-papers" role="tabpanel" aria-labelledby="wh-tab-papers" class="wh-stack" hidden>
        <form id="wh-papers-form" class="wh-stack">
          <label class="wh-field">细分领域提示
            <input id="wh-domain-hint" placeholder="例如：大模型推理加速与部署" maxlength="600"></label>
          <div class="wh-row">
            <label>论文数量上限 <input id="wh-max-papers" type="number" min="4" max="30" value="18" required></label>
            <label><input id="wh-incremental" type="checkbox" checked> 增量更新</label>
            <button id="wh-generate-papers" type="submit" class="wh-button wh-primary">从论文库生成</button>
          </div>
        </form>
        <div id="wh-papers-results" class="wh-stack"></div>
      </section>
      <section id="wh-panel-instruction" role="tabpanel" aria-labelledby="wh-tab-instruction" class="wh-stack" hidden>
        <form id="wh-instruction-form" class="wh-stack">
          <label class="wh-field">你的研究背景与界面需求
            <textarea id="wh-instruction" rows="4" maxlength="4000" required
              placeholder="描述你的研究方向、日常工作流程和希望优先显示的内容"></textarea></label>
          <div class="wh-row" aria-label="示例提示">
            ${EXAMPLES.map(([label], i) => button('example', label, i)).join('')}
          </div>
          <div class="wh-row">
            <label>生成套数 <select id="wh-num-options">
              <option value="1">1 套</option><option value="2" selected>2 套</option><option value="3">3 套</option>
            </select></label>
            <button id="wh-generate-instruction" type="submit" class="wh-button wh-primary">生成界面方案</button>
          </div>
        </form>
        <div id="wh-instruction-results" class="wh-candidates"></div>
      </section>
      <section id="wh-panel-history" role="tabpanel" aria-labelledby="wh-tab-history" class="wh-stack" hidden>
        <div class="wh-row">
          ${mutationButton('reset', '🔄 一键恢复出厂默认界面')}
          ${button('export', '📄 导出领域 SKILL.md')}
          ${button('reload-history', '刷新历史')}
        </div>
        <div id="wh-export" class="wh-card" hidden>
          <label class="wh-field"><strong id="wh-export-filename">SKILL.md</strong>
            <textarea id="wh-export-content" readonly></textarea></label>
          <div class="wh-row">${button('copy', '复制 Skill 内容')}</div>
        </div>
        <div id="wh-history-results" class="wh-candidates"></div>
      </section>
    </div>`;

  function diffItem(value) {
    if (typeof value === 'string') return value;
    const id = value?.label || value?.title || value?.id || value?.type || value?.nav_id;
    const from = value?.from ?? value?.old_label;
    const to = value?.to ?? value?.new_label;
    if (from != null && to != null) return `${id ? id + ' · ' : ''}${from === '' ? '默认' : from} → ${to === '' ? '默认' : to}`;
    return str(to || id);
  }

  function renderDiff(diff) {
    if (!diff) return '';
    return (diff.notice ? muted(diff.notice) : '') + [
      ['highlights', '变动亮点'], ['nav_renamed', '重命名导航'],
      ['nav_hidden', '折叠导航'], ['nav_shown', '展开导航'], ['nav_reordered', '导航顺序'],
      ['widgets_added', '新增组件'], ['widgets_removed', '移除组件'], ['widgets_updated', '更新组件'],
    ].map(([key, label]) => {
      const items = list(diff[key]).map(diffItem).filter(Boolean);
      return items.length ? `<div><strong>${label}</strong>
        <ul>${items.map(item => `<li>${escapeHtml(item)}</li>`).join('')}</ul></div>` : '';
    }).join('');
  }

  function renderKnowledge(version) {
    const knowledge = version.knowledge || {};
    const profile = knowledge.domain_profile || {};
    return `<div class="wh-stack">
      <h4>领域画像</h4>${field('领域', profile.name)}${field('简介', profile.summary)}
      ${field('细分方向', list(profile.subfields).join('、'))}
      ${field('目标期刊与会议', list(profile.target_venues).join('、'))}
      <details><summary>方案思路（${list(knowledge.idea_blueprints).length}）</summary>
        ${renderBlueprints(list(knowledge.idea_blueprints), version, false)}</details>
      <details><summary>避坑红线（${list(knowledge.domain_redlines).length}）</summary>
        ${renderRedlines(list(knowledge.domain_redlines), version, false)}</details>
    </div>`;
  }

  function comparison(version) {
    const summarize = row => {
      const visual = row.spec?.visual || {};
      return [visual.brand_title, visual.density, visual.sidebar_width_px && `${visual.sidebar_width_px} px`,
        visual.accent_color, ...list(row.spec?.widgets).map(item => item?.title || WIDGET_LABELS.get(item?.type))]
        .filter(Boolean).join(' · ');
    };
    return `<details><summary>与当前界面对比</summary>
      ${field('当前', active ? summarize(active) || active.title : '出厂默认界面')}
      ${field('此版', summarize(version) || version.title)}${renderDiff(version.diff_summary)}
    </details>`;
  }

  function canRollback(version) {
    return version.status === 'archived' && version.applied_at !== null;
  }

  function renderVersionCard(version, index, tab) {
    const history = tab === 'history';
    const versionId = str(version.version_id);
    const current = history && Boolean(versionId && versionId === active?.version_id);
    const rollback = history && canRollback(version);
    const source = SOURCES.get(version.source) || version.source;
    const meta = [history && version.version_num != null && `v${version.version_num}`, source,
      history && (version.created_at || version.updated_at)].filter(Boolean).join(' · ');
    return `<article class="wh-card wh-version-card${current ? ' wh-version-active' : ''}" data-wh-version="${escapeHtml(versionId)}">
      <div class="wh-row"><span class="wh-muted">${escapeHtml(meta)}</span>
        ${history ? `<span class="wh-badge wh-current"${current ? '' : ' hidden'}>当前版本</span>` : ''}</div>
      <h3>${escapeHtml(version.title || domainName(version))}</h3>
      ${version.summary ? muted(version.summary) : ''}
      ${history ? comparison(version) : renderDiff(version.diff_summary)}
      ${tab === 'papers' ? renderKnowledge(version) : ''}
      ${versionId ? `<div class="wh-row">
        ${mutationButton('preview-version', tab === 'papers' ? '👁️ 预览效果' :
          history ? '👁️ 实时预览' : '👁️ 试穿预览', index)}
        ${current ? '' : mutationButton(rollback ? 'rollback' : 'apply-version', rollback ? '↩️ 回滚到此版' :
          tab === 'papers' ? '✅ 确认应用' : '✅ 应用此方案', index)}
      </div>` : ''}
    </article>`;
  }

  function renderPreset(preset, index) {
    return `<article class="wh-card wh-preset-card">
      <h3>${escapeHtml(preset.name || preset.id)}</h3>
      ${preset.tagline ? muted(preset.tagline) : ''}
      ${renderDiff(preset)}
      <div class="wh-row">
        ${validVersion(presetVersion(preset)) ? mutationButton('preview-preset', '👁️ 试穿预览', index) : ''}
        ${mutationButton('apply-preset', '✅ 一键应用', index)}
      </div>
    </article>`;
  }

  function presetVersion(preset) {
    return {title: preset.name, summary: preset.tagline, discipline: preset.id, knowledge: preset.knowledge,
      spec: preset.harness?.spec || preset.harness};
  }

  function studioStatus(owner, message, kind = '') {
    if (!owner || studio !== owner) return;
    const status = owner.el('studio-status');
    status.textContent = message;
    status.dataset.kind = kind;
  }

  function refreshStudioWorkspace() {
    if (!studio) return;
    updateStudioPreview();
    if (!preview && studio.dialog.hasAttribute('data-wh-modeless')) showStudio(studio);
    if (studio.versions.has('history')) renderTab(studio, 'history');
  }

  function renderTab(owner, tab) {
    const host = owner.el(tab + '-results');
    const data = owner.versions.get(tab) || [];
    if (!data.length) {
      host.innerHTML = muted(tab === 'presets' ? '暂无可用的学科模板。' :
        tab === 'history' ? '暂无历史版本。' : '本次未生成界面方案。');
      return;
    }
    host.innerHTML = data.map((row, i) => tab === 'presets' ? renderPreset(row, i) : renderVersionCard(row, i, tab)).join('');
    if (mutationPending) {
      for (const control of host.querySelectorAll('[data-wh-mutate]')) control.disabled = true;
    }
  }

  async function loadTab(owner, tab) {
    const signal = owner.readController?.signal;
    owner.loading.add(tab);
    const host = owner.el(tab + '-results');
    host.setAttribute('aria-busy', 'true');
    if (!owner.versions.has(tab)) host.textContent = '正在读取…';
    try {
      const data = await request(tab, tab === 'presets' ? '/presets' : '/versions?limit=30',
        undefined, () => studio === owner && !signal?.aborted, signal);
      const rows = tab === 'presets' ? list(data.presets).filter(row => str(row?.id)) : list(data.versions).filter(validVersion);
      owner.versions.set(tab, rows);
      renderTab(owner, tab);
    } catch (error) {
      if (error === STALE) return;
      if (!owner.versions.has(tab)) host.innerHTML = muted('读取失败。') +
        button(tab === 'presets' ? 'reload-presets' : 'reload-history', '重试');
      if (owner.tab === tab) studioStatus(owner, '读取失败。 ' + error.message, 'error');
    } finally {
      if (!signal?.aborted) {
        owner.loading.delete(tab);
        host.setAttribute('aria-busy', 'false');
      }
    }
  }

  function selectTab(owner, tab, focus = false) {
    owner.tab = tab;
    for (const [name] of TAB_LABELS) {
      const selected = name === tab;
      const control = owner.el('tab-' + name);
      owner.el('panel-' + name).hidden = !selected;
      control.setAttribute('aria-selected', String(selected));
      control.tabIndex = selected ? 0 : -1;
      if (selected && focus) control.focus();
    }
    studioStatus(owner, owner.messages.get(tab) || '');
    if ((tab === 'history' || (tab === 'presets' && !owner.versions.has(tab))) && !owner.loading.has(tab)) {
      return loadTab(owner, tab);
    }
  }

  async function generate(owner, tab) {
    if (owner.loading.has(tab)) return;
    const papers = tab === 'papers';
    const body = papers ? {
      domain_hint: owner.el('domain-hint').value.trim(),
      max_papers: Number(owner.el('max-papers').value),
      incremental: owner.el('incremental').checked,
      auto_apply: false,
    } : {
      instruction: owner.el('instruction').value.trim(),
      num_options: Number(owner.el('num-options').value),
      auto_apply: false,
    };
    if (papers && bounded(body.max_papers, 4, 30, null) === null) {
      return studioStatus(owner, '论文数量请输入 4–30 之间的整数。', 'error');
    }
    if (!papers && (!body.instruction || bounded(body.num_options, 1, 3, null) === null)) {
      return studioStatus(owner, '请输入界面需求并选择 1–3 套方案。', 'error');
    }
    const control = owner.el('generate-' + tab);
    const host = owner.el(tab + '-results');
    function status(message, kind) {
      owner.messages.set(tab, message);
      if (owner.tab === tab) studioStatus(owner, message, kind);
    }
    owner.loading.add(tab);
    control.disabled = true;
    host.setAttribute('aria-busy', 'true');
    status(papers ? '正在从论文库提炼领域知识…' : '正在生成界面方案…');
    try {
      const data = await request(tab, '/evolve/' + tab, body, () => studio === owner, owner.controller?.signal);
      const versions = (papers ? [data.version] : list(data.versions)).filter(validVersion);
      if (!versions.length) throw new Error('本次没有生成可用版本。');
      owner.versions.set(tab, versions);
      renderTab(owner, tab);
      status(papers ? `已生成候选界面 · 使用 ${data.papers_used ?? '—'} 篇论文` : `已生成 ${versions.length} 套候选界面`);
    } catch (error) {
      if (error !== STALE) status('生成未完成。 ' + error.message, 'error');
    } finally {
      owner.loading.delete(tab);
      control.disabled = false;
      host.setAttribute('aria-busy', 'false');
    }
  }

  async function exportSkill(owner) {
    if (owner.loading.has('export')) return;
    owner.loading.add('export');
    studioStatus(owner, '正在读取领域 Skill…');
    const token = workspaceEpoch;
    const signal = owner.readController?.signal;
    try {
      const data = await request('export', '/export-skill', undefined,
        () => studio === owner && token === workspaceEpoch && !signal?.aborted, signal);
      if (typeof data.content !== 'string') throw new Error('服务返回了无法读取的 Skill。');
      owner.el('export').hidden = false;
      owner.el('export-filename').textContent = str(data.filename) || 'SKILL.md';
      owner.el('export-content').value = data.content;
      studioStatus(owner, '领域 Skill 已就绪。');
    } catch (error) {
      if (error !== STALE) studioStatus(owner, '导出未完成。 ' + error.message, 'error');
    } finally {
      if (!signal?.aborted) owner.loading.delete('export');
    }
  }

  async function copySkill(owner) {
    const content = owner.el('export-content');
    try {
      await navigator.clipboard.writeText(content.value);
      studioStatus(owner, '已复制 Skill 内容。');
    } catch {
      if (studio !== owner) return;
      content.focus();
      content.select();
      studioStatus(owner, '剪贴板不可用，已选中文本，可手动复制。', 'error');
    }
  }

  function updateStudioPreview() {
    if (!studio) return;
    const host = studio.el('studio-preview');
    const inStudio = studio.embedded && preview?.owner === studio;
    host.hidden = !cockpit || (!inStudio && Boolean(el('research-home')));
    mountCockpit();
  }

  function showStudio(owner) {
    if (!owner.embedded) showDialog(owner);
    updateStudioPreview();
    owner.el('tab-' + owner.tab).focus();
  }

  function showDialog(owner) {
    const dialog = owner.dialog;
    const modeless = Boolean(preview && !el('research-home'));
    if (dialog.open && dialog.hasAttribute('data-wh-modeless') !== modeless) {
      owner.paused = true;
      hideDialog(dialog);
    }
    owner.paused = false;
    if (!dialog.open) {
      if (modeless) {
        dialog.setAttribute('data-wh-modeless', '');
        if (typeof dialog.show === 'function') dialog.show();
        else dialog.setAttribute('open', '');
      } else {
        dialog.removeAttribute('data-wh-modeless');
        if (typeof dialog.showModal === 'function') dialog.showModal();
        else dialog.setAttribute('open', '');
      }
    }
  }

  function hideDialog(dialog) {
    if (!dialog.open) return;
    if (typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }

  function studioOpen() {
    return Boolean(studio && (studio.embedded ? window.StudioHost.isMounted(studio.dialog) : studio.dialog.open));
  }

  function closeStudio(opts = {}) {
    if (!studio) return;
    const owner = studio;
    const {dialog, embedded, trigger, controller} = owner;
    studio = null;
    controller?.abort();
    owner.readController?.abort();
    if (preview?.owner === owner) {
      const {layout} = preview;
      preview = null;
      el('wh-preview-banner')?.remove();
      renderWorkspace();
      if (currentLayout().view !== 'chat') setDrawer(layout.drawer);
    }
    if (embedded) window.StudioHost.unmount(dialog, {restoreView: !opts?.switching});
    else {
      hideDialog(dialog);
      dialog.remove();
      if (opts !== false && !opts?.switching && trigger?.isConnected) trigger.focus({preventScroll: true});
    }
    el('wh-studio-style')?.remove();
  }

  function previewFromStudio(owner, version, presetId, rollback) {
    if (!previewVersionData(version, presetId, rollback)) return;
    if (!owner.embedded && el('research-home')) {
      owner.paused = true;
      hideDialog(owner.dialog);
      el('wh-preview-confirm')?.focus();
    } else {
      showStudio(owner);
    }
  }

  function handleStudioClick(owner, event) {
    const control = event.target.closest('[data-wh-command]');
    if (!control) return;
    const {whCommand: command, whIndex: index} = control.dataset;
    if (command === 'close') return closeStudio();
    if (command === 'tab') return selectTab(owner, index, true);
    if (command === 'example') {
      owner.el('instruction').value = EXAMPLES[index][1];
      owner.el('instruction').focus();
      return;
    }
    if (command === 'reload-presets' || command === 'reload-history') {
      const tab = command === 'reload-presets' ? 'presets' : 'history';
      if (!owner.loading.has(tab)) return loadTab(owner, tab);
      return;
    }
    if (command === 'export') return exportSkill(owner);
    if (command === 'copy') return copySkill(owner);
    if (mutationPending) return;
    if (command === 'reset') return applyRemote('/reset', {}, '已恢复出厂默认界面。', true);
    const row = owner.versions.get(owner.tab)?.[index];
    if (!row) return;
    switch (command) {
      case 'preview-preset': return previewFromStudio(owner, presetVersion(row), row.id);
      case 'apply-preset': return applyRemote('/presets/' + segment(row.id) + '/apply', {}, '学科模板已应用。');
      case 'preview-version': return previewFromStudio(owner, row, '', owner.tab === 'history' && canRollback(row));
      case 'apply-version': return applyRemote(versionPath(row), {}, '界面方案已应用。');
      case 'rollback': return applyRemote('/rollback', {version_id: row.version_id}, '已回滚到选定版本。');
    }
  }

  function openStudio(options = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, options)) return studio?.initial;
    if (studio) {
      showStudio(studio);
      return studio.initial;
    }
    node('style', 'wh-studio-style', document.head).textContent = COMMON_CSS + STUDIO_CSS;
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const dialog = node(embedded ? 'section' : 'dialog', 'workspace-harness-modal');
    if (!embedded) dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'wh-studio-title');
    dialog.innerHTML = STUDIO_MARKUP;
    const owner = studio = {
      dialog, embedded, trigger: document.activeElement, tab: 'presets', paused: false, versions: new Map(),
      controller: embedded ? new AbortController() : null,
      readController: embedded ? new AbortController() : null,
      messages: new Map(), loading: new Set(), el: id => dialog.querySelector('#wh-' + id),
    };
    if (!embedded) document.body.appendChild(dialog);
    dialog.addEventListener('click', event => handleStudioClick(owner, event));
    if (!embedded) {
      dialog.addEventListener('cancel', event => { event.preventDefault(); closeStudio(); });
      dialog.addEventListener('close', () => {
        if (studio === owner && !owner.paused && !dialog.open) closeStudio();
      });
    }
    dialog.addEventListener('keydown', event => {
      if (!embedded && event.key === 'Escape' && !event.isComposing) {
        event.preventDefault();
        event.stopPropagation();
        closeStudio();
        return;
      }
      if (event.target.getAttribute('role') !== 'tab') return;
      const index = TAB_LABELS.findIndex(([id]) => id === owner.tab);
      const keys = new Map([['ArrowLeft', (index + 3) % 4], ['ArrowRight', (index + 1) % 4], ['Home', 0], ['End', 3]]);
      if (!keys.has(event.key)) return;
      event.preventDefault();
      return selectTab(owner, TAB_LABELS[keys.get(event.key)][0], true);
    });
    for (const tab of ['papers', 'instruction']) {
      owner.el(tab + '-form').addEventListener('submit', event => { event.preventDefault(); return generate(owner, tab); });
    }
    if (embedded) {
      window.StudioHost.mount(dialog, {
        id: STUDIO_ID, title: '领域自进化', onClose: closeStudio,
        onSuspend() {
          if (preview?.owner === owner) cancelPreview({suspending: true});
          owner.readController.abort();
          for (const tab of ['presets', 'history']) {
            if (!owner.loading.delete(tab)) continue;
            owner.el(tab + '-results').setAttribute('aria-busy', 'false');
            if (!owner.versions.has(tab)) {
              owner.el(tab + '-results').innerHTML = button('reload-' + tab, '重新读取');
            }
          }
          if (owner.loading.delete('export')) studioStatus(owner, '已暂停导出。');
        },
        onResume() {
          if (!owner.readController.signal.aborted) return;
          owner.readController = new AbortController();
          if (['presets', 'history'].includes(owner.tab) && !owner.versions.has(owner.tab)) {
            owner.initial = loadTab(owner, owner.tab);
          }
        },
      });
    }
    owner.initial = selectTab(owner, 'presets');
    showStudio(owner);
    if (mutationPending) setMutationPending(true);
    return owner.initial;
  }

  function getState() {
    return {
      active, preview: preview?.version || null, isPreviewing: Boolean(preview), isFactory: !active,
      checklistStates: Object.fromEntries(checklistStates), studioOpen: studioOpen(),
    };
  }

  window.WorkspaceHarness = {boot, openStudio, closeStudio, applyVersionData, previewVersionData,
    cancelPreview, restoreFactory, runAction, getState};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '领域自进化',
    navId: '',
    popoverId: 'workspace-harness',
    popoverLabel: '🧬 领域自进化与界面 Harness',
    popoverGroup: 'agents',
    commandId: 'workspace-harness',
    commandTitle: '打开领域自进化与界面重构工作室',
    order: 55,
    open: openStudio,
  });

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, {once: true});
  else if (document.readyState) void boot();
})();
