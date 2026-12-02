import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const guideSource = read('../js/quick-guide.js');
const paletteSource = read('../js/command-palette.js');
const html = read('../index.html');
const fragment = (tag, id) => html.match(new RegExp(`<${tag} id="${id}"[^>]*>[\\s\\S]*?<\/${tag}>`))[0];
const stripIcons = markup => markup.replace(/<svg\b[\s\S]*?<\/svg>/g, '');
const sidebar = stripIcons(fragment('aside', 'activity'));
const topbar = stripIcons(fragment('header', 'tabbar')).replace('<button class="activity-btn shell-top-action" id="act-chat"',
  '<button id="shell-gpu-pill"></button><button id="shell-superagent-pill"></button>' +
  '<button id="shell-runtime-pill"></button><button id="shell-budget-pill"></button>' +
  '<button class="activity-btn shell-top-action" id="act-chat"');
const emptyState = html.match(/<div class="empty-state" id="empty-state">[\s\S]*?\n {8}<\/div>/)[0];
const views = ['projects', 'reading', 'ideas', 'papers', 'files', 'workflows', 'proactive', 'skills'];
const storageKey = 'ra_guide_dismissed_v1';

function matches(node, selector) {
  const parts = selector.split(/\s+/);
  let part = parts.pop();
  for (const [attribute, name, value] of part.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
    const actual = node.getAttribute(name);
    if (actual === null || (value !== undefined && actual !== value)) return false;
    part = part.replace(attribute, '');
  }
  const tag = part.match(/^[\w-]+/)?.[0];
  const id = part.match(/#([\w-]+)/)?.[1];
  const classes = [...part.matchAll(/\.([\w-]+)/g)];
  if ((tag && node.tag !== tag) || (id && node.id !== id) ||
      classes.some(([, name]) => !hasClass(node, name))) return false;
  return !parts.length || Boolean(node.parentElement?.closest(parts.join(' ')));
}

// 补齐共用 DOM 装置中本模块使用的复合选择器、原生焦点和节点属性。
const hasClass = (node, name) => node.className.split(/\s+/).includes(name);
const setAttribute = Element.prototype.setAttribute;
Element.prototype.setAttribute = function (name, value) {
  if (name === 'open' || name === 'hidden') this[name] = true;
  else setAttribute.call(this, name, value);
};
Object.defineProperties(Element.prototype, {
  firstChild: {get() { return this.children[0] ?? null; }},
  nextSibling: {get() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }},
  isConnected: {get() { return this.tag === 'document' || Boolean(this.parentNode?.isConnected); }},
  tabIndex: {
    get() { return this._tabIndex ?? (this.tag === 'button' ? 0 : -1); },
    set(value) { this._tabIndex = value; },
  },
});
Element.prototype.matches = function (selector) {
  return selector.split(',').some(part => matches(this, part.trim()));
};
Element.prototype.querySelectorAll = function (selector) { return walk(this).filter(node => node.matches(selector)); };
Element.prototype.closest = function (selector) {
  return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null;
};
Element.prototype.contains = function (node) { return node === this || walk(this).includes(node); };
Element.prototype.getAttribute = function (name) {
  if (name === 'open' || name === 'hidden') return this[name] === true ? '' : null;
  if (name === 'tabindex') return this._tabIndex === undefined ? null : String(this._tabIndex);
  if (name.startsWith('data-')) {
    const key = name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    return this.dataset[key] ?? null;
  }
  return this[name] ?? null;
};
Element.prototype.removeAttribute = function (name) {
  if (name === 'open' || name === 'hidden') this[name] = false;
  else delete this[name];
};
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  const index = this.children.indexOf(before);
  assert.ok(index >= 0);
  node.parentNode = this;
  this.children.splice(index, 0, node);
  return node;
};
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.click = function () { return this.emit('click'); };
Element.prototype.dispatchEvent = function (event) { return this.emit(event.type, {bubbles: event.bubbles}); };
Element.prototype.setSelectionRange = function (start, end) {
  this.selectionStart = start;
  this.selectionEnd = end;
};

function harness({native = true, userAgent = 'Macintosh; Mac OS X', storage = new Map(), palette = false, onboarding = true} = {}) {
  const document = new Element('document');
  const panels = views.map(view => `<section class="view-panel" data-view-panel="${view}">
    <div class="shell-content"><h1>${view}</h1></div></section>`).join('');
  document.innerHTML = `<head></head><body>${sidebar}<main id="main">${topbar}${panels}
    <div id="messages">${emptyState}</div>
    <textarea id="input"></textarea><input id="search"><select id="select"></select>
    <div contenteditable="true"><span id="editable-child">草稿</span></div>
    <button id="ag-composer-plus"></button></main>
    <div class="settings-tabs"><button data-tab="llm">LLM</button></div>
    ${onboarding ? '<div id="onboarding-modal" class="onboarding-bg"></div>' : ''}</body>`;
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.activeElement = document.body;
  document.readyState = 'loading';
  document.createElement = tag => {
    const node = new Element(tag);
    if (tag === 'dialog' && native) {
      node.showModal = () => { node.open = true; };
      node.close = () => { node.open = false; };
    }
    return node;
  };
  const el = document.getElementById = id => document.querySelector('#' + id);
  el('activity').rect = {right: 220};
  const events = new Map();
  const observed = new Map();
  const calls = [];
  const dialog = () => el('ra-quick-guide-dialog');
  const record = name => (...args) => {
    assert.ok(!dialog()?.open, '任务跳转前应关闭指南');
    assert.ok(!window.CommandPalette?.isOpen(), '执行命令前应关闭面板');
    calls.push([name, ...args]);
  };
  const window = {
    navigator: {userAgent},
    innerWidth: 1200,
    innerHeight: 900,
    getComputedStyle: node => node.style,
    addEventListener(type, callback) {
      if (!events.has(type)) events.set(type, []);
      events.get(type).push(callback);
    },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    Chat: {currentView: 'chat'},
    openOnboarding: record('onboarding'),
    openSettings: record('settings'),
    setActivity: record('activity'),
    ResearchShell: {open: record('research'), toast: record('toast')},
    Papers: {openPanel: record('papers')},
    PaperStudio: {open: record('paper-studio')},
    PaperFigureStudio: {open: record('paper-figure')},
    GpuClusterPanel: {open: record('gpu')},
    CodeWorkbench: {open: record('code')},
    insertMention: record('mention'),
  };
  const context = vm.createContext({
    window, document, Event,
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(node, options) { observed.set(node, {callback: this.callback, options}); }
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
  });
  if (palette) vm.runInContext(paletteSource, context, {filename: 'command-palette.js'});
  vm.runInContext(guideSource, context, {filename: 'quick-guide.js'});
  async function key(value, options = {}) {
    let stopped = false;
    const event = {
      key: value, target: document.activeElement, ...options,
      preventDefault() { this.defaultPrevented = true; },
      stopImmediatePropagation() { stopped = true; },
    };
    for (const handler of events.get('keydown')) {
      handler(event);
      if (stopped) break;
    }
    if (!stopped) await event.target.emit('keydown', event);
    return event.defaultPrevented;
  }
  function activity(name) {
    window.Chat.currentView = name;
    for (const handler of events.get('activity-changed')) handler({detail: {name}});
  }
  return {document, el, window, guide: window.QuickGuide, calls, dialog, activity, key, observed};
}

const byText = (root, text) => root.querySelectorAll('button').find(button => button.textContent === text);
const tabButtons = h => h.dialog().querySelectorAll('[role="tab"]');
const viewPanel = (h, view) => h.document.querySelector(`[data-view-panel="${view}"]`);
const start = h => h.document.emit('DOMContentLoaded');

test('顶栏只在新建对话之后追加一次指南，原兄弟顺序完整保留', async () => {
  const h = harness();
  const bar = h.el('tabbar');
  const before = [...bar.children];
  assert.equal(before.at(-1), h.el('btn-new'));
  await start(h);
  const trigger = h.el('shell-guide-trigger');
  assert.equal(trigger.textContent, '? 指南');
  assert.equal(trigger.getAttribute('aria-haspopup'), 'dialog');
  assert.equal(h.guide.mountTopbar(), trigger);
  assert.deepEqual(bar.children, [...before, trigger]);
  assert.equal(h.document.querySelectorAll('#ra-guide-styles').length, 1);
});

test('点击和 ? 打开三个指南章节，方向键循环，Esc 和遮罩恢复焦点', async () => {
  const h = harness();
  await start(h);
  const trigger = h.el('shell-guide-trigger');
  await trigger.click();
  assert.equal(h.dialog().open, true);
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  const title = h.el('ra-quick-guide-title');
  const subtitle = title.nextSibling;
  assert.equal(title.textContent, '使用指南与功能地图');
  assert.equal(subtitle.tag, 'p');
  assert.equal(subtitle.className, 'ra-guide-subtitle');
  assert.equal(subtitle.textContent, '按想做的事一键直达，或随时按 ? 呼出');
  assert.equal(h.dialog().getAttribute('aria-describedby'), subtitle.id);
  const tabs = tabButtons(h);
  assert.deepEqual(tabs.map(tab => tab.textContent), ['我想做什么', '分清每个入口', '快捷键与对话技巧']);
  const selected = index => {
    assert.equal(h.document.activeElement, tabs[index]);
    for (const [i, tab] of tabs.entries()) {
      const active = i === index;
      assert.equal(tab.getAttribute('aria-selected'), String(active));
      assert.equal(tab.tabIndex, active ? 0 : -1);
      assert.equal(h.el(tab.getAttribute('aria-controls')).hidden, !active);
    }
  };
  selected(0);
  await h.key('ArrowLeft');
  selected(2);
  assert.deepEqual(h.el('ra-guide-panel-2').querySelectorAll('kbd').map(k => k.textContent),
    ['⌘K', '⌘N', '⌘L', '⌘⇧D', '?', '/', '@', 'Esc']);
  assert.ok(h.el('ra-guide-panel-2').querySelectorAll('dd').some(
    node => node.textContent === '在输入框插入 @ 标记（调技能请直接输入 /）。'));
  assert.match(h.el('ra-guide-panel-2').textContent, /方案生成.*多方案对比.*只看 CCF A 类.*Ultra 深度推理/);
  await h.key('ArrowRight');
  selected(0);
  await tabs[1].click();
  selected(1);
  assert.match(h.el('ra-guide-panel-1').textContent, /每日发现.*论文库与笔记.*阅读.*文件索引/);
  assert.match(h.el('ra-guide-panel-1').textContent, /科研对话.*AI 副驾驶.*构思.*研究执行/);
  assert.match(h.el('ra-guide-panel-1').textContent, /GPU.*SuperAgent.*运行状态.*预算/);
  await h.dialog().querySelector('.ra-guide-card').click();
  assert.equal(h.dialog().open, true);
  await h.key('Escape', {isComposing: true});
  assert.equal(h.dialog().open, true);
  assert.equal(await h.key('Escape'), true);
  assert.equal(h.dialog().open, false);
  assert.equal(h.document.activeElement, trigger);
  h.el('act-chat').focus();
  assert.equal(await h.key('?', {shiftKey: true}), true);
  assert.equal(h.dialog().open, true);
  await h.dialog().click();
  assert.equal(h.dialog().open, false);
  assert.equal(h.document.activeElement, h.el('act-chat'));
});

test('四张任务卡的所有按钮先关闭指南再走现有 API', async () => {
  const h = harness();
  await start(h);
  h.guide.open();
  assert.deepEqual(h.dialog().querySelectorAll('.ra-guide-task-card h3').map(title => title.textContent),
    ['配置模型与导入论文', '找论文与精读核查', '立课题构思与跑实验', '写论文画配图与看 GPU']);
  h.document.querySelector('.settings-tabs [data-tab="llm"]').addEventListener('click', () => h.calls.push(['llm-tab']));
  const expected = [
    ['运行首次配置向导', ['onboarding']], ['打开模型设置', ['settings'], ['llm-tab']], ['文件索引', ['activity', 'files']],
    ['每日发现', ['research', 'discovery']], ['论文库与笔记', ['papers']], ['阅读工作台', ['research', 'reading']],
    ['课题与关注方向', ['activity', 'projects']], ['构思工作台', ['research', 'ideas']],
    ['研究执行', ['activity', 'workflows']], ['代码工作台', ['code']],
    ['论文精修', ['paper-studio']], ['论文配图', ['paper-figure']], ['服务器 GPU', ['gpu']],
  ];
  for (const [label, ...calls] of expected) {
    const before = h.calls.length;
    h.guide.open();
    await byText(h.el('ra-guide-panel-0'), label).click();
    assert.equal(h.dialog().open, false);
    assert.deepEqual(h.calls.slice(before), calls);
  }
});

test('组件未挂载时隐藏向导命令，指南入口提示用户手动配置', async () => {
  const h = harness({palette: true, onboarding: false});
  await start(h);
  const hasCommand = () => h.window.CommandPalette.filterCommands('向导').some(command => command.id === 'rerun-onboarding');
  assert.equal(hasCommand(), false);
  h.guide.open();
  await byText(h.el('ra-guide-panel-0'), '运行首次配置向导').click();
  const notice = ['toast', '首次配置向导尚未就绪，可先点击打开模型设置手动配置'];
  assert.deepEqual(h.calls, [notice]);
  assert.equal(h.guide.isOpen(), false);

  const modal = h.document.createElement('div');
  modal.id = 'onboarding-modal';
  h.document.body.appendChild(modal);
  assert.equal(hasCommand(), true);
  delete h.window.openOnboarding;
  assert.equal(hasCommand(), false);
  h.guide.open();
  await byText(h.el('ra-guide-panel-0'), '运行首次配置向导').click();
  assert.deepEqual(h.calls, [notice, notice]);
});

test('直达入口缺少模块时通过聊天提示兜底', async () => {
  const h = harness();
  await start(h);
  delete h.window.ResearchShell;
  delete h.window.setActivity;
  delete h.window.openSettings;
  delete h.window.Papers;
  delete h.window.CodeWorkbench;
  delete h.window.PaperStudio;
  delete h.window.PaperFigureStudio;
  delete h.window.GpuClusterPanel;
  h.window.Chat.toast = (...args) => h.calls.push(['chat-toast', ...args]);
  for (const label of ['打开模型设置', '文件索引', '每日发现', '论文库与笔记', '阅读工作台', '课题与关注方向',
    '构思工作台', '研究执行', '代码工作台', '论文精修', '论文配图', '服务器 GPU']) {
    h.guide.open();
    await byText(h.el('ra-guide-panel-0'), label).click();
    assert.equal(h.guide.isOpen(), false);
    assert.deepEqual(h.calls.pop(), ['chat-toast', `「${label}」模块暂未就绪`, 'warn']);
  }
});

test('在编辑控件、组合键、输入法或其他可见模态中忽略 ?', async () => {
  const h = harness();
  await start(h);
  for (const id of ['input', 'search', 'select', 'editable-child']) {
    h.el(id).focus();
    assert.equal(await h.key('?'), undefined, id);
    assert.equal(h.dialog(), null);
  }
  h.el('act-chat').focus();
  for (const modifier of ['ctrlKey', 'metaKey', 'altKey', 'isComposing', 'repeat']) {
    assert.equal(await h.key('?', {[modifier]: true}), undefined, modifier);
    assert.equal(h.dialog(), null);
  }
  let escapes = 0;
  h.el('act-chat').addEventListener('keydown', event => { if (event.key === 'Escape') escapes++; });
  for (const markup of [
    '<dialog open></dialog>', '<div class="mp-bg open"></div>', '<div class="settings-bg open"></div>',
    '<div class="onboarding-bg open"></div>', '<section aria-modal="true"></section>',
    '<div class="profile-modal-bg open"></div>', '<section id="appearance-studio"></section>',
  ]) {
    const wrapper = new Element();
    wrapper.innerHTML = markup;
    h.document.body.appendChild(wrapper);
    assert.equal(await h.key('?'), undefined, markup);
    assert.equal(h.dialog(), null);
    assert.equal(await h.key('Escape'), undefined, markup);
    wrapper.remove();
  }
  assert.equal(escapes, 7);
  const hidden = new Element();
  hidden.innerHTML = '<div class="hidden"><section aria-modal="true"></section></div>' +
    '<section id="appearance-studio" style="display:none"></section>';
  h.document.body.appendChild(hidden);
  await h.key('?');
  assert.equal(h.dialog().open, true);
});

test('没有 showModal 和 close 时，仍可显示、管理键盘焦点并关闭', async () => {
  const h = harness({native: false, userAgent: 'Windows NT'});
  await start(h);
  await h.el('shell-guide-trigger').click();
  const dialog = h.dialog();
  assert.equal(dialog.open, true);
  assert.equal(dialog.getAttribute('open'), '');
  assert.equal(dialog.getAttribute('aria-modal'), 'true');
  await tabButtons(h)[2].click();
  assert.deepEqual(dialog.querySelectorAll('kbd').map(k => k.textContent).slice(0, 4),
    ['Ctrl K', 'Ctrl N', 'Ctrl L', 'Ctrl Shift+D']);
  const close = dialog.querySelector('.ra-guide-header button');
  const reset = byText(dialog, '恢复全部页面新手提示');
  reset.focus();
  assert.equal(await h.key('Tab'), true);
  assert.equal(h.document.activeElement, close);
  assert.equal(await h.key('Tab', {shiftKey: true}), true);
  assert.equal(h.document.activeElement, reset);
  let cancelled = false;
  await dialog.emit('cancel', {preventDefault() { cancelled = true; }});
  assert.equal(cancelled, true);
  assert.equal(dialog.open, false);
  assert.equal(dialog.getAttribute('open'), null);
  assert.equal(dialog.getAttribute('aria-modal'), null);
  assert.equal(h.document.activeElement, h.el('shell-guide-trigger'));
});

test('侧栏委托悬停和聚焦读取实时说明，保留原按钮的属性与子节点', async () => {
  const h = harness();
  await start(h);
  const nav = h.el('activity');
  const product = h.el('act-papers');
  const studio = h.el('nav-studio-code');
  const small = product.querySelector('small');
  small.textContent = '<img src=x onerror=alert(1)> 模板自定义说明';
  const settings = h.el('btn-settings');
  settings.setAttribute('aria-label', '学科设置');
  const snapshot = () => nav.querySelectorAll('button').map(node => ({
    title: node.getAttribute('title'), ariaLabel: node.getAttribute('aria-label'), text: node.textContent,
    attributes: node.getAttribute('aria-describedby'), children: [...node.children],
  }));
  const before = snapshot();
  await small.emit('mouseover');
  const tooltip = h.el('ra-nav-tooltip');
  assert.equal(tooltip.hidden, false);
  assert.equal(tooltip.style.left, '228px');
  assert.match(tooltip.textContent, /论文库与笔记.*<img src=x onerror=alert\(1\)> 模板自定义说明/);
  assert.equal(tooltip.querySelector('img'), null);
  await small.emit('mouseout', {relatedTarget: product});
  assert.equal(tooltip.hidden, false);
  await product.emit('mouseout');
  assert.equal(tooltip.hidden, true);
  await studio.emit('focusin');
  assert.equal(tooltip.textContent, studio.getAttribute('title'));
  await studio.emit('focusout');
  assert.equal(tooltip.hidden, true);
  for (const [id, purpose] of [
    ['btn-monitor-side', /服务状态/], ['act-skills', /科研技能/], ['btn-theme', /浅色与深色/], ['btn-settings', /配置模型/],
  ]) {
    const tool = h.el(id);
    await tool.emit('focusin');
    assert.equal(tooltip.hidden, false);
    assert.ok(tooltip.textContent.startsWith(tool.getAttribute('aria-label')));
    assert.match(tooltip.textContent, purpose);
    await tool.emit('focusout');
    assert.equal(tooltip.hidden, true);
  }
  assert.deepEqual(snapshot(), before);
  assert.equal(nav.querySelector('#ra-nav-tooltip'), null);
});

test('外观按钮动态挂载后，悬停和聚焦均展示外观说明', async () => {
  const h = harness();
  await start(h);
  const wrapper = new Element();
  wrapper.innerHTML = '<button id="btn-appearance" title="外观与配色风格"><span>配色风格</span></button>';
  const appearance = wrapper.firstChild;
  h.document.querySelector('.shell-utility-dock').insertBefore(appearance, h.el('btn-settings'));
  await appearance.firstChild.emit('mouseover');
  const tooltip = h.el('ra-nav-tooltip');
  assert.equal(tooltip.hidden, false);
  assert.equal(tooltip.children[0].textContent, '外观与配色风格');
  assert.equal(tooltip.children[1].textContent, '切换主题色系、自定义颜色与按钮风格。');
  assert.equal(appearance.getAttribute('aria-label'), null);
  await appearance.emit('mouseout');
  assert.equal(tooltip.hidden, true);

  appearance.setAttribute('aria-label', '自定义外观');
  await appearance.emit('focusin');
  assert.equal(tooltip.hidden, false);
  assert.equal(tooltip.children[0].textContent, '自定义外观');
  assert.equal(appearance.getAttribute('title'), '外观与配色风格');
  await appearance.emit('focusout');
  assert.equal(tooltip.hidden, true);
});

test('八个页面分别显示提示，关闭按视图持久化，重置后恢复', async () => {
  const storage = new Map();
  const h = harness({storage});
  await start(h);
  for (const view of views) {
    h.activity(view);
    const panel = viewPanel(h, view);
    const strip = panel.querySelector('.ra-view-guide-strip');
    assert.equal(panel.querySelector('.shell-content').firstChild, strip, view);
    assert.match(strip.textContent, /先/);
    assert.ok(byText(strip, '使用指南'));
  }
  h.activity('projects');
  const projects = viewPanel(h, 'projects');
  const strip = projects.querySelector('.ra-view-guide-strip');
  await byText(strip, '使用指南').click();
  assert.equal(h.guide.isOpen(), true);
  assert.equal(h.document.activeElement, tabButtons(h)[1]);
  assert.equal(tabButtons(h)[1].getAttribute('aria-selected'), 'true');
  assert.equal(h.el('ra-guide-panel-1').hidden, false);
  assert.equal(h.el('ra-guide-panel-0').hidden, true);
  h.guide.close();
  assert.equal(h.guide.isOpen(), false);
  assert.equal(h.document.activeElement, byText(strip, '使用指南'));
  await byText(strip, '知道了 ×').click();
  assert.deepEqual(JSON.parse(storage.get(storageKey)), ['projects']);
  h.activity('reading');
  assert.equal(viewPanel(h, 'reading').querySelectorAll('.ra-view-guide-strip').length, 1);
  h.activity('projects');
  assert.equal(projects.querySelector('.ra-view-guide-strip'), null);

  const reopened = harness({storage});
  await start(reopened);
  reopened.activity('projects');
  assert.equal(viewPanel(reopened, 'projects').querySelector('.ra-view-guide-strip'), null);
  reopened.guide.resetDismissed();
  assert.equal(storage.has(storageKey), false);
  assert.ok(viewPanel(reopened, 'projects').querySelector('.ra-view-guide-strip'));

  h.guide.open();
  await tabButtons(h)[2].click();
  await byText(h.dialog(), '恢复全部页面新手提示').click();
  assert.equal(h.dialog().querySelector('[role="status"]').textContent, '已恢复全部页面新手提示');
  assert.ok(projects.querySelector('.ra-view-guide-strip'));
});

test('每日发现、汇报和任务共用主动面板提示与关闭记录', async () => {
  const storage = new Map();
  const h = harness({storage});
  await start(h);
  const panel = viewPanel(h, 'proactive');
  for (const view of ['discovery', 'reports', 'tasks']) {
    h.guide.showViewGuide(view);
    const strip = panel.querySelector('.ra-view-guide-strip');
    assert.match(strip.textContent, /新论文、日报周报和待办提醒/);
    await byText(strip, '知道了 ×').click();
    assert.deepEqual(JSON.parse(storage.get(storageKey)), ['proactive']);
    h.activity(view);
    assert.equal(panel.querySelector('.ra-view-guide-strip'), null);
    h.guide.resetDismissed();
    assert.ok(panel.querySelector('.ra-view-guide-strip'));
    panel.querySelector('.ra-view-guide-strip').remove();
  }
});

test('空态末尾的四个技巧调用真实控件，并在聊天重建后恢复', async () => {
  const h = harness();
  const root = h.el('empty-state');
  const before = [...root.children];
  assert.equal(before.at(-1).className, 'empty-stats');
  await start(h);
  const tips = root.querySelector('.ra-chat-tips');
  assert.deepEqual(root.children, [...before, tips]);
  const input = h.el('input');
  input.addEventListener('input', event => h.calls.push(['input', event.bubbles, input.value]));
  h.el('ag-composer-plus').addEventListener('click', () => h.calls.push(['plus']));
  input.value = ' \n\t ';
  await byText(tips, '/ 调用技能').click();
  assert.equal(input.value, '/');
  assert.equal(h.document.activeElement, input);
  assert.equal(input.selectionStart, 1);
  assert.equal(input.selectionEnd, 1);
  await byText(tips, '@ 插入标记').click();
  await byText(tips, '+ 研究模式').click();
  assert.deepEqual(h.calls, [['input', true, '/'], ['mention'], ['plus']]);
  await byText(tips, '? 使用指南').click();
  assert.equal(h.dialog().open, true);
  h.guide.close();
  assert.equal(h.document.activeElement, byText(tips, '? 使用指南'));

  const examples = root.querySelectorAll('.suggestion-chip').map(chip => chip.textContent);
  const messages = h.el('messages');
  messages.innerHTML = `<div id="empty-state"><div class="suggestion-chips">${examples.map(() =>
    '<button class="suggestion-chip" onclick="useSuggestion(\'旧文案\')">旧文案</button>').join('')}</div>
    <div class="empty-stats"></div></div>`;
  const {callback, options} = h.observed.get(messages);
  assert.equal(options.childList, true);
  assert.equal(options.subtree, undefined);
  callback();
  callback();
  const rebuilt = h.el('empty-state');
  assert.equal(rebuilt.querySelectorAll('.ra-chat-tips').length, 1);
  assert.equal(rebuilt.children.at(-1).className, 'ra-chat-tips');
  assert.deepEqual(rebuilt.querySelectorAll('.suggestion-chip').map(chip => chip.textContent), examples);
  assert.ok(rebuilt.querySelectorAll('.suggestion-chip').every(chip => chip.getAttribute('onclick') === 'useSuggestion(this.textContent)'));
});

test('聊天已有草稿时点击调用技能，保留原文及选区且不派发 input', async () => {
  const h = harness();
  await start(h);
  const skillTip = byText(h.el('empty-state'), '/ 调用技能');
  const input = h.el('input');
  input.addEventListener('input', () => h.calls.push(['input']));
  for (const draft of ['实验草稿', '  第一行\n第二行  \n']) {
    input.value = draft;
    input.setSelectionRange(1, 3);
    skillTip.focus();
    await skillTip.click();
    assert.equal(h.document.activeElement, input);
    assert.equal(input.value, draft);
    assert.equal(input.selectionStart, 1);
    assert.equal(input.selectionEnd, 3);
    assert.deepEqual(h.calls.splice(0), [['toast', '当前输入框已有草稿，清空后输入 / 可按名称搜索技能']]);
  }
});

test('命令面板可搜索并执行指南和首次配置向导的中英文命令', async () => {
  const h = harness({palette: true});
  await start(h);
  const palette = h.window.CommandPalette;
  for (const [query, id] of [
    ['指南', 'quick-guide'], ['help', 'quick-guide'], ['向导', 'rerun-onboarding'], ['onboarding', 'rerun-onboarding'],
  ]) {
    assert.equal(palette.filterCommands(query)[0].id, id);
    palette.open();
    const input = h.document.querySelector('.ra-cmdk-input');
    input.value = query;
    await input.emit('input');
    const command = h.document.querySelectorAll('.ra-cmdk-row').find(row =>
      row.textContent.includes(palette.filterCommands(query)[0].title));
    assert.ok(command);
    await command.click();
    assert.equal(palette.isOpen(), false);
    if (id === 'quick-guide') {
      assert.equal(h.dialog().open, true);
      h.guide.close();
    } else {
      assert.deepEqual(h.calls.at(-1), ['onboarding']);
    }
  }
  assert.equal(h.calls.length, 2);
});

test('设置、向导和档案弹窗拦住 ⌘K，直达命令先关闭设置再打开目标', async () => {
  const h = harness({palette: true});
  await start(h);
  const palette = h.window.CommandPalette;
  const modal = h.document.createElement('div');
  h.document.body.appendChild(modal);
  for (const name of ['settings-bg', 'onboarding-bg', 'profile-modal-bg']) {
    modal.className = name + ' open';
    await h.key('k', {metaKey: true});
    assert.equal(palette.isOpen(), false, name);
  }

  h.window.closeSettings = () => {
    h.calls.push(['close-settings']);
    modal.classList.remove('open');
  };
  const openOnboarding = h.window.openOnboarding;
  h.window.openOnboarding = () => {
    assert.equal(h.document.querySelector('.settings-bg.open'), null);
    return openOnboarding();
  };

  modal.className = 'settings-bg open';
  await palette.COMMANDS.find(command => command.id === 'quick-guide').run();
  assert.deepEqual(h.calls, [['close-settings']]);
  assert.equal(h.guide.isOpen(), true);
  h.guide.close();

  modal.classList.add('open');
  await palette.COMMANDS.find(command => command.id === 'rerun-onboarding').run();
  assert.deepEqual(h.calls, [['close-settings'], ['close-settings'], ['onboarding']]);
});

test('每次打开指南时读取并格式化新建科研对话的生效快捷键', async () => {
  const h = harness();
  await start(h);
  const keys = () => h.el('ra-guide-panel-2').querySelectorAll('kbd');
  h.guide.open(undefined, 2);
  assert.equal(keys()[1].textContent, '⌘N');
  h.guide.close();

  let combo = 'Mod+Shift+N';
  const formatted = [];
  h.window.RAShortcuts = {
    getEffectiveShortcuts: () => [{id: 'another-action', combo: 'Mod+K'},
      ...(combo ? [{id: 'new-session', combo}] : [])],
    formatShortcutText(value) {
      formatted.push(value);
      return value.replace('Mod', '⌘').replace('Shift', '⇧');
    },
  };
  h.guide.open(undefined, 2);
  assert.equal(keys()[1].textContent, '⌘+⇧+N');
  assert.equal(keys()[0].textContent, '⌘K');
  h.guide.close();

  combo = 'Mod+Shift+J';
  h.guide.open(undefined, 2);
  assert.equal(keys()[1].textContent, '⌘+⇧+J');
  h.guide.close();

  combo = null;
  h.guide.open(undefined, 2);
  assert.equal(keys()[1].textContent, '⌘N');
  assert.deepEqual(formatted, ['Mod+Shift+N', 'Mod+Shift+J']);
});

test('确认静态接入、语义样式与 LF 换行契约', async () => {
  assert.match(html, /src="\/static\/js\/settings-search\.js" defer><\/script>\s*<script src="\/static\/js\/quick-guide\.js" defer><\/script>\s*<script src="\/static\/js\/app\.js" defer>/);
  assert.match(html, /id="input"\s+placeholder="输入科研问题，或输入 \/ 搜技能 · 点 \+ 切模式"/);
  const h = harness();
  await start(h);
  const css = h.el('ra-guide-styles').textContent;
  assert.match(css, /#tabbar #shell-guide-trigger\s*\{\s*order:\s*9;/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.doesNotMatch(css, /!important/);
  for (const [, selectors, declarations] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const parts = selectors.split(',').map(selector => selector.trim());
    if (parts.some(selector => ['#activity', '#tabbar', '#messages', '#composer'].includes(selector))) {
      assert.doesNotMatch(declarations, /\bdisplay\s*:/);
    }
    if (selectors.includes('.shell-top-action')) {
      assert.doesNotMatch(declarations, /(?:^|;)\s*(?:background[\w-]*|border[\w-]*|box-shadow)\s*:/);
    }
  }
  for (const path of ['../index.html', '../js/quick-guide.js', '../js/command-palette.js', './m26_quick_guide.test.mjs']) {
    assert.ok(!readFileSync(new URL(path, import.meta.url)).includes(0x0d), path);
  }
});

test('桌面顶栏保护搜索和页面名的宽度，窄屏收紧次级胶囊并保留指南入口', async () => {
  const h = harness();
  await start(h);
  const css = h.el('ra-guide-styles').textContent;
  const desktop = css.match(/@media \(width > 960px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)[1];
  assert.match(desktop, /#main #tabbar\s*\{[^}]*padding-inline:\s*12px;[^}]*gap:\s*4px;/);
  assert.match(desktop, /\.shell-breadcrumb\s*\{[^}]*flex:\s*0 0 auto;[^}]*max-width:\s*132px;/);
  assert.match(desktop, /#shell-cmdk-trigger\s*\{[^}]*flex:\s*0 1 132px;[^}]*min-width:\s*96px;/);
  assert.match(desktop, /\.ra-cmdk-trigger-label::after\s*\{[^}]*content:\s*"搜索…"/);
  assert.match(desktop, /#shell-runtime-pill\s*\{[^}]*max-width:\s*min\(16vw, 156px\);/);
  assert.match(desktop, /#shell-budget-pill\s*\{[^}]*max-width:\s*108px;/);

  const mobile = css.match(/@media \(max-width: 520px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)[1];
  assert.match(mobile, /#main #tabbar\s*\{[^}]*gap:\s*3px;[^}]*padding-inline:\s*6px;/);
  assert.match(mobile, /\.shell-breadcrumb\s*\{[^}]*display:\s*none;/);
  assert.match(mobile, /#shell-guide-trigger\s*\{[^}]*width:\s*26px;[^}]*min-width:\s*26px;[^}]*padding-inline:\s*0;/);
  assert.match(mobile, /#shell-gpu-pill, #tabbar #shell-superagent-pill\s*\{[^}]*padding-inline:\s*5px;[^}]*gap:\s*3px;[^}]*font-size:\s*11px;/);
  assert.match(mobile, /#shell-superagent-pill > span:first-child\s*\{[^}]*position:\s*absolute;[^}]*clip-path:\s*inset\(50%\);/);
  assert.match(mobile, /:not\(:has\(#shell-sa-badge:not\(\[hidden\]\)\)\)::before\s*\{[^}]*content:\s*"SA"/);

  const compact = css.match(/@media \(max-width: 440px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)[1];
  assert.match(compact, /#shell-gpu-pill > svg\s*\{[^}]*display:\s*none;/);
  assert.match(compact, /#shell-sa-badge\s*\{[^}]*max-width:\s*54px;[^}]*text-overflow:\s*ellipsis;/);

  const narrow = css.match(/@media \(max-width: 400px\)\s*\{((?:[^{}]|\{[^{}]*\})*)\}/)[1];
  assert.match(narrow, /#main #tabbar\s*\{[^}]*gap:\s*2px;[^}]*padding-inline:\s*4px;/);
  assert.match(narrow, /#tabbar :is\([^)]*#btn-new[^)]*\)\s*\{[^}]*width:\s*24px;[^}]*min-width:\s*24px;/);
  assert.match(narrow, /#shell-gpu-pill\s*\{[^}]*padding-inline:\s*3px;[^}]*gap:\s*2px;/);
  assert.match(narrow, /#shell-superagent-pill\s*\{[^}]*padding-inline:\s*3px;/);
  assert.match(narrow, /#shell-guide-trigger\s*\{[^}]*width:\s*24px;[^}]*min-width:\s*24px;/);
});

test('工具坞在第五个图标挂载后扩为五列', async () => {
  const h = harness();
  await start(h);
  assert.match(h.el('ra-guide-styles').textContent,
    /#activity \.shell-utility-dock:has\(> :nth-child\(5\)\)\s*\{\s*grid-template-columns:\s*repeat\(5, 1fr\);/);
});

test('主消息区使用两列任务卡，副驾驶抽屉在宽屏也显式保持单列', async () => {
  const h = harness();
  await start(h);
  const css = h.el('ra-guide-styles').textContent;
  const gridRules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selector, declarations]) => selector.includes('.suggestion-chips') && declarations.includes('grid-template-columns'))
    .map(([, selector, declarations]) => [selector.trim(), declarations.match(/grid-template-columns:\s*([^;]+);/)[1]]);
  assert.deepEqual(gridRules, [
    ['#main > #messages #empty-state .suggestion-chips', 'repeat(2, minmax(0, 1fr))'],
    ['#copilot-chat-slot #empty-state .suggestion-chips', 'minmax(0, 1fr)'],
    ['#main > #messages #empty-state .suggestion-chips', 'minmax(0, 1fr)'],
  ]);
  assert.ok(css.indexOf('#copilot-chat-slot') < css.indexOf('@media (max-width: 700px)'));
});
