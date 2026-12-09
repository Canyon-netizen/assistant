import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/command-palette.js', import.meta.url), 'utf8');
const PROJECTS = '/api/research-projects';
const papersUrl = query => '/api/papers?q=' + encodeURIComponent(query) + '&limit=5';
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const XSS = '<img src=x onerror="alert(1)">&\'';
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

// 沿用共用 DOM 装置，补齐原生 dialog、焦点和插入顺序。
Object.defineProperties(Element.prototype, {
  nextSibling: {get() {
    const children = this.parentNode?.children;
    return children?.[children.indexOf(this) + 1] ?? null;
  }},
  isConnected: {get() { return this.tag === 'document' || Boolean(this.parentNode?.isConnected); }},
});
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.getAttribute = function (name) { return this[name] ?? null; };
Element.prototype.removeAttribute = function (name) { delete this[name]; };
Element.prototype.matches = function (selector) {
  assert.equal(selector, '.hidden');
  return this.className.split(/\s+/).includes('hidden');
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.click = function () { return this.emit('click'); };
Element.prototype.scrollIntoView = function (options) { this.scrollOptions = options; };

const topbar = '<header id="tabbar"><span class="shell-breadcrumb">个人工作区</span>' +
  '<span class="tabbar-spacer"></span><button id="act-chat">科研对话</button></header>';
const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)';
const pc = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)';

function harness({html = topbar, userAgent = mac, readyState = 'loading', answer, apis = {}} = {}) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><textarea id="input"></textarea>' +
    '<input id="ordinary-search" type="search">' + html + '</body>';
  const queryAll = document.querySelectorAll.bind(document);
  document.querySelectorAll = selector => selector.split(',').flatMap(part => {
    const query = part.trim();
    if (query === 'dialog[open]') return queryAll('dialog').filter(node => node.open);
    if (query === '.mp-bg.open') return queryAll('.mp-bg').filter(node => node.className.split(' ').includes('open'));
    if (query === '[aria-modal="true"]') return queryAll('div, section, dialog, article').filter(node => node['aria-modal'] === 'true');
    return queryAll(query);
  });
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.activeElement = document.body;
  document.readyState = readyState;
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);

  const actions = [], calls = [], timers = new Map();
  const record = name => (...args) => actions.push([name, ...args]);
  let now = 0;
  const windowEvents = new Map();
  const window = {
    navigator: {userAgent},
    addEventListener(type, callback, capture) {
      if (type === 'keydown') assert.equal(capture, true);
      windowEvents.set(type, callback);
    },
    getComputedStyle(node) {
      let ancestor = node;
      while (ancestor && !ancestor.style.visibility) ancestor = ancestor.parentElement;
      return {...node.style, visibility: ancestor?.style.visibility || 'visible'};
    },
    setActivity: record('activity'),
    ResearchShell: {open: record('research'), toast: record('toast')},
    Papers: {
      openPanel: record('papers-panel'), openPaper: record('paper'), toggleNotesView: record('notes'),
    },
    ProjectWorkbench: {open: record('project')},
    openMonitor: record('monitor'),
    openSettings: record('settings'),
    createNewSession: record('new-session'),
    CopilotDrawer: {toggle: record('copilot')},
    AgentHub: {openStudio: record('agent-studio'), openAnalytics: record('analytics')},
    BudgetRelayUI: {openStudio: record('budget-relay')},
    CodeWorkbench: {open: record('code-workbench')},
    GpuClusterPanel: {open: record('gpu-cluster')},
    PaperStudio: {open: record('paper-studio')},
    PaperFigureStudio: {open: record('paper-figure')},
    TokenEfficiencyPanel: {open: record('token-efficiency')},
    MultiOptionStudio: {open: record('multi-option')},
    WorkspaceHarness: {openStudio: record('workspace-harness')},
    SuperAgentConsole: {open: record('superagent')},
    Appearance: {openStudio: record('appearance'), applyAppearance: record('apply-appearance')},
    cycleTheme: record('theme'),
    ...apis,
  };
  const context = ensureUtilInContext(vm.createContext({
    window, document, AbortController, Date: {now: () => now},
    setTimeout(callback, delay) {
      const id = Symbol();
      timers.set(id, {callback, at: now + delay});
      return id;
    },
    clearTimeout: id => timers.delete(id),
    fetch(url, {signal}) {
      calls.push({url, signal});
      if (answer) return answer(url, signal);
      return response(url === PROJECTS ? {projects: []} : {papers: []});
    },
  }));
  vm.runInContext(source, context, {filename: 'command-palette.js'});
  const palette = window.CommandPalette;
  const el = document.getElementById;
  const input = () => document.querySelector('.ra-cmdk-input');
  const rows = () => document.querySelectorAll('.ra-cmdk-row');
  const active = () => el(input().getAttribute('aria-activedescendant'));
  const titles = () => document.querySelectorAll('.ra-cmdk-title').map(node => node.textContent);
  const status = () => document.querySelector('.ra-cmdk-status').textContent;

  async function advance(ms) {
    const end = now + ms;
    for (;;) {
      const next = [...timers.entries()].sort(([, a], [, b]) => a.at - b.at)[0];
      if (!next || next[1].at > end) break;
      const [id, timer] = next;
      timers.delete(id);
      now = timer.at;
      timer.callback();
      await settle();
    }
    now = end;
  }

  async function key(key, mods = {}) {
    let stopped = false, prevented = false;
    const target = document.activeElement;
    const event = {
      key, target, ...mods,
      preventDefault() { prevented = true; },
      stopImmediatePropagation() { stopped = true; },
    };
    windowEvents.get('keydown')(event);
    if (!stopped) await target.emit('keydown', event);
    return prevented;
  }

  async function type(value, extras = {}) {
    input().value = value;
    await input().emit('input', extras);
  }

  const pointer = (type, pointerId = 1) => windowEvents.get(type)({type, pointerId});
  return {document, window, palette, el, actions, calls, timers, input, rows, active, titles, status, advance, key, type, pointer};
}

test('启动时把唯一的搜索按钮插在面包屑后，缺少顶栏时安静退出', async () => {
  const absent = harness({html: ''});
  await absent.document.emit('DOMContentLoaded');
  assert.equal(absent.palette.mountTrigger(), null);
  assert.equal(absent.el('ra-cmdk-styles'), null);

  const h = harness();
  assert.equal(h.el('shell-cmdk-trigger'), null);
  await h.document.emit('DOMContentLoaded');
  const trigger = h.el('shell-cmdk-trigger');
  assert.equal(h.document.querySelector('.shell-breadcrumb').nextSibling, trigger);
  assert.equal(trigger.nextSibling, h.document.querySelector('.tabbar-spacer'));
  assert.equal(h.palette.mountTrigger(), trigger);
  assert.equal(h.document.querySelectorAll('#shell-cmdk-trigger').length, 1);
  assert.equal(h.document.querySelectorAll('#ra-cmdk-styles').length, 1);
  assert.equal(trigger.querySelector('kbd').textContent, '⌘K');
  assert.match(trigger.textContent, /搜索或命令…/);
  trigger.focus();
  await trigger.emit('click');
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(h.document.activeElement, h.input());
  await h.el('ra-cmdk-dialog').emit('click');
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(h.document.activeElement, trigger);
});

for (const [name, userAgent, modifier, display, origin] of [
  ['macOS', mac, 'metaKey', '⌘K', 'input'],
  ['Windows', pc, 'ctrlKey', 'Ctrl K', 'ordinary-search'],
]) {
  test(name + ' 快捷键抢在应用旧快捷键前处理，切换和 Escape 都恢复焦点', async () => {
    const h = harness({userAgent, readyState: 'complete'});
    const previous = h.el(origin);
    let appKeys = 0;
    h.document.addEventListener('keydown', () => { ++appKeys; });
    previous.focus();
    assert.equal(h.el('shell-cmdk-trigger').querySelector('kbd').textContent, display);
    assert.equal(await h.key('K', {[modifier]: true}), true);
    assert.equal(h.palette.isOpen(), true);
    assert.equal(h.document.activeElement, h.input());
    await h.key('k', {[modifier]: true, repeat: true});
    assert.equal(h.palette.isOpen(), true);
    assert.equal(await h.key('k', {[modifier]: true}), true);
    assert.equal(h.palette.isOpen(), false);
    assert.equal(h.document.activeElement, previous);
    await h.key('k', {[modifier]: true});
    assert.equal(await h.key('Escape'), true);
    assert.equal(h.palette.isOpen(), false);
    assert.equal(h.document.activeElement, previous);
    assert.equal(appKeys, 0);
  });
}

test('其他原生对话框、模态面板或配色工作室开启时保留原焦点', async () => {
  for (const modal of [
    '<dialog open></dialog>', '<div class="mp-bg open"></div>', '<section id="appearance-studio"></section>',
    '<div><section class="pa-dialog" aria-modal="true"></section></div>',
  ]) {
    const h = harness({html: topbar + modal, readyState: 'complete'});
    const previous = h.el('input');
    previous.focus();
    assert.equal(await h.key('k', {metaKey: true}), true);
    assert.equal(h.palette.isOpen(), false);
    assert.equal(h.document.activeElement, previous);
    await h.el('shell-cmdk-trigger').emit('click');
    assert.equal(h.palette.isOpen(), false);
  }
});

test('隐藏的自定义模态及其隐藏子树允许打开命令面板', async () => {
  const modal = '<article aria-modal="true"></article>';
  for (const hidden of ['hidden', 'class="hidden"', 'style="display:none"', 'style="visibility:hidden"', 'style="opacity:0"']) {
    for (const html of [`<div ${hidden}>${modal}</div>`, `<article ${hidden} aria-modal="true"></article>`]) {
      const h = harness({html: topbar + html});
      await h.key('k', {metaKey: true});
      assert.ok(h.palette.isOpen(), html);
      await h.key('Escape');
      await h.key('k', {metaKey: true});
      assert.ok(h.palette.isOpen());
    }
  }
});

test('输入法使用 Escape 取消候选，普通 Escape 关闭面板并恢复焦点', async () => {
  const h = harness();
  const previous = h.el('input');
  previous.focus();
  h.palette.open();
  const search = h.input();
  assert.equal(await h.key('Escape', {isComposing: true}), false);
  assert.equal(await h.key('Escape', {keyCode: 229}), false);
  assert.ok(h.palette.isOpen());
  assert.equal(h.document.activeElement, search);
  assert.equal(await h.key('Escape'), true);
  assert.equal(h.document.activeElement, previous);
});

test('面板拦截后台组合键，保留搜索框的原生编辑快捷键', async () => {
  for (const [userAgent, mods] of [[mac, {metaKey: true}], [pc, {ctrlKey: true}]]) {
    const h = harness({userAgent});
    const previous = h.el('input');
    const appKeys = [];
    h.document.addEventListener('keydown', event => appKeys.push(event.key));
    previous.focus();
    h.palette.open();
    for (const key of ['1', '5', '9', 'n', 'L', 'Enter', 'f', ',']) assert.equal(await h.key(key, mods), true, key);
    for (const key of ['a', 'c', 'v', 'ArrowLeft']) assert.equal(await h.key(key, mods), false, key);
    assert.deepEqual(appKeys, []);
    assert.equal(h.document.activeElement, h.input());
    await h.key('Escape');
    assert.equal(h.document.activeElement, previous);
    await h.key('1', mods);
    assert.deepEqual(appKeys, ['1']);
  }
});

test('副驾驶只在有可调用入口时出现，加载后使用实际回调', async () => {
  const h = harness({apis: {CopilotDrawer: undefined}});
  const copilot = commands => commands.some(command => command.id === 'copilot');
  assert.equal(copilot(h.palette.filterCommands('')), false);
  h.window.CopilotDrawer = {toggle: true};
  assert.equal(copilot(h.palette.filterCommands('copilot')), false);
  h.palette.open();
  assert.equal(h.titles().some(title => title.includes('副驾驶')), false);
  h.window.CopilotDrawer.toggle = () => h.actions.push(['loaded-copilot']);
  assert.equal(copilot(h.palette.filterCommands('copilot')), true);
  await h.type('copilot');
  const row = h.rows().find(row => row.textContent.includes('副驾驶'));
  assert.equal(row.querySelector('kbd').textContent, '⌘L');
  await row.emit('click');
  assert.deepEqual(h.actions, [['loaded-copilot']]);
});

test('两路异步更新保留本地与已加载的论文行，指针按住时延后更新', async () => {
  const projects = deferred();
  const papers = deferred();
  const h = harness({answer: url => url === PROJECTS ? projects.promise : papers.promise});
  h.palette.open();
  await h.type('settings');
  await h.advance(160);
  const command = h.active();
  const press = row => row.emit('pointerdown', {pointerId: 1, isPrimary: true});
  await press(command);
  papers.resolve(response({papers: [{id: 'p1', title: 'Settings paper'}]}));
  await settle();
  assert.ok(!h.titles().includes('Settings paper'));
  h.pointer('pointerup', 2);
  await h.advance(0);
  assert.ok(!h.titles().includes('Settings paper'));
  h.pointer('pointercancel');
  await h.advance(0);
  assert.equal(h.active(), command);
  const paper = h.rows().at(-1);
  assert.equal(paper.querySelector('.ra-cmdk-title').textContent, 'Settings paper');

  await press(paper);
  h.pointer('pointerup');
  projects.resolve(response({projects: [{id: 'project', title: 'Settings project'}]}));
  await settle();
  assert.ok(!h.titles().includes('Settings project'));
  await paper.querySelector('.ra-cmdk-title').emit('click');
  assert.deepEqual(h.actions, [['activity', 'papers'], ['paper', 'p1']]);
  await h.advance(0);
  assert.equal(h.palette.isOpen(), false);
});

test('经典浅色和深色主题的选中标记达到 3:1，键盘焦点沿用主题令牌', () => {
  const h = harness({readyState: 'complete'});
  const css = h.el('ra-cmdk-styles').textContent;
  assert.match(css, /#shell-cmdk-trigger:focus-visible\s*\{[^}]*outline: 2px solid var\(--focus-ring, var\(--accent\)\)/);
  assert.match(css, /\.ra-cmdk-search:focus-within\s*\{[^}]*var\(--focus-ring, var\(--accent\)\)/);
  assert.match(css, /\[aria-selected="true"\]\s*\{[^}]*box-shadow: inset 3px 0 0 var\(--focus-ring, var\(--accent\)\)/);
  const theme = readFileSync(new URL('../theme.css', import.meta.url), 'utf8');
  assert.match(theme, /--focus-ring:\s*var\(--accent-ink\)/);
  assert.match(theme, /--accent-ink:\s*var\(--accent\)/);
  for (const mode of ['light', 'dark']) {
    const block = theme.match(new RegExp(`\\[data-theme="${mode}"\\]\\s*\\{([^}]+)\\}`))[1];
    const luminance = token => {
      const gray = Number.parseInt(block.match(new RegExp(`--${token}: #([0-9a-f]{2})`))[1], 16) / 255;
      return gray <= 0.04045 ? gray / 12.92 : ((gray + 0.055) / 1.055) ** 2.4;
    };
    const indicator = luminance('accent');
    // 混色洗底的对比度下界由两个端点中更接近标记色的一个决定。
    for (const surface of ['bg-active', 'accent-soft', 'bg-elevated']) {
      const background = luminance(surface);
      const ratio = (Math.max(indicator, background) + 0.05) / (Math.min(indicator, background) + 0.05);
      assert.ok(ratio >= 3, `${mode} / ${surface}: ${ratio}`);
    }
  }
});

test('默认命令保留清单顺序，匹配中英文、拼音、连续关键词和子序列', () => {
  const {palette} = harness();
  const ids = query => Array.from(palette.filterCommands(query), command => command.id);
  assert.deepEqual(ids('  '), Array.from(palette.COMMANDS, command => command.id));
  assert.equal(ids('')[0], 'home');
  assert.equal(ids('').length, 31);
  assert.equal(ids('系统设置')[0], 'settings');
  assert.equal(ids('读工台')[0], 'reading');
  assert.equal(ids('待办')[0], 'tasks');
  assert.equal(ids('  ＷＯＲＫＦＬＯＷＳ ')[0], 'workflows');
  assert.equal(ids('hst')[0], 'history');
  assert.equal(ids('she zhi')[0], 'settings');
  assert.equal(ids('keti')[0], 'projects');
  assert.equal(ids('token relay')[0], 'budget-relay');
  assert.equal(ids('dm')[0], 'code-workbench');
  assert.equal(ids('xk')[0], 'gpu-cluster');
  assert.equal(ids('lw')[0], 'paper-studio');
  assert.equal(ids('pt')[0], 'paper-figure');
  assert.equal(ids('xl')[0], 'token-efficiency');
  assert.equal(ids('df')[0], 'multi-option');
  assert.equal(ids('jh')[0], 'workspace-harness');
  assert.equal(ids('sa')[0], 'superagent');
  assert.deepEqual(ids('zzzxqq'), []);
});

test('方向键与 Home/End 更新选中项、ARIA 和滚动位置，Enter 关面板再执行命令', async () => {
  const h = harness();
  h.el('input').focus();
  h.palette.open();
  const rows = h.rows();
  const first = rows[0], second = rows[1], last = rows.at(-1);
  assert.equal(h.active(), first);
  await h.key('ArrowUp');
  assert.equal(h.active(), last);
  await h.key('ArrowDown');
  assert.equal(h.active(), first);
  await h.key('ArrowDown');
  assert.equal(h.active(), second);
  assert.equal(first.getAttribute('aria-selected'), 'false');
  assert.equal(second.getAttribute('aria-selected'), 'true');
  assert.equal(second.scrollOptions.block, 'nearest');
  await h.key('End');
  assert.equal(h.active(), last);
  await h.key('Home');
  assert.equal(h.active(), first);
  await h.key('Enter', {isComposing: true});
  assert.equal(h.palette.isOpen(), true);
  assert.deepEqual(h.actions, []);
  h.window.setActivity = name => {
    assert.equal(h.palette.isOpen(), false);
    assert.equal(h.document.activeElement, h.el('input'));
    h.actions.push(['activity', name]);
  };
  await h.key('Enter');
  assert.deepEqual(h.actions, [['activity', 'home']]);
});

test('所有内置命令使用应用的导航、工作室与配色 API', async () => {
  const h = harness();
  const expected = [
    ['activity', 'home'], ['activity', 'projects'], ['research', 'discovery'], ['research', 'reading'],
    ['papers-panel'], ['activity', 'files'], ['research', 'ideas'], ['activity', 'workflows'],
    ['research', 'reports'], ['research', 'tasks'], ['activity', 'chat'], ['activity', 'history'],
    ['activity', 'skills'], ['monitor'], ['settings'], ['new-session'], ['copilot'], ['agent-studio'],
    ['analytics'], ['budget-relay'], ['appearance'], ['theme'], ['apply-appearance', {color_style: 'cursor_default'}],
    ['code-workbench'], ['gpu-cluster'], ['paper-studio'], ['paper-figure'], ['token-efficiency'], ['multi-option'],
    ['workspace-harness'],
    ['superagent'],
  ];
  for (const [index] of h.palette.COMMANDS.entries()) {
    h.palette.open();
    await h.rows()[index].emit('click');
    assert.equal(h.palette.isOpen(), false);
  }
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), expected);

  h.window.Appearance = {openStudio: () => h.actions.push(['studio-fallback'])};
  await h.palette.COMMANDS.find(command => command.id === 'cursor').run();
  assert.deepEqual(h.actions.at(-1), ['studio-fallback']);
});

test('输入法提交后防抖并行搜索，按标题与目标找课题，限制结果且转义动态字段', async () => {
  const query = '图 & graph';
  const safeProjectId = '0123456789abcdef0123456789abcdef';
  const safePaperId = 'arxiv:2026.12345';
  const projects = [
    {id: safeProjectId, title: XSS, objective: query + XSS},
    ...Array.from({length: 5}, (_, index) => ({id: 'project' + index, title: '其他课题 ' + index, objective: query})),
    {id: 'no-match', title: '无关', objective: '其他方向'},
  ];
  const papers = [
    {paper_id: safePaperId, title: '论文' + XSS, year: 2026, venue: XSS},
    ...Array.from({length: 5}, (_, index) => ({id: 'paper' + index, title: '论文 ' + index, year: 2025})),
  ];
  const paperResult = deferred();
  const projectResult = deferred();
  const h = harness({
    html: topbar + '<button id="papers-notes-toggle" aria-pressed="true"></button>',
    answer(url) { return url === PROJECTS ? projectResult.promise : paperResult.promise; },
  });
  h.palette.open();
  await h.type('t', {isComposing: true});
  await h.advance(160);
  assert.equal(h.calls.length, 0);
  h.input().value = '图';
  await h.input().emit('compositionend');
  await h.advance(159);
  await h.type('  ' + query + '  ');
  await h.advance(159);
  assert.equal(h.calls.length, 0);
  await h.advance(1);
  assert.deepEqual(h.calls.map(call => call.url), [PROJECTS, papersUrl(query)]);

  paperResult.resolve(response({status: 'ok', papers}));
  await settle();
  assert.equal(h.rows().length, 5);
  assert.equal(h.active().querySelector('.ra-cmdk-title').textContent, '论文' + XSS);
  await h.key('ArrowDown');
  projectResult.resolve(response({status: 'ok', projects}));
  await settle();
  assert.equal(h.rows().length, 9);
  assert.deepEqual(h.titles().slice(0, 4), [XSS, '其他课题 0', '其他课题 1', '其他课题 2']);
  assert.equal(h.active().querySelector('.ra-cmdk-title').textContent, '论文 0');
  assert.equal(h.rows()[0].querySelector('.ra-cmdk-title').getAttribute('title'), XSS);
  assert.equal(h.rows()[0].querySelector('.ra-cmdk-hint').textContent, query + XSS);
  assert.equal(h.rows()[4].querySelector('.ra-cmdk-hint').textContent, '2026 · ' + XSS);
  assert.equal(h.document.querySelector('img'), null);
  assert.deepEqual(h.document.querySelectorAll('.ra-cmdk-group-title').map(node => node.textContent), ['课题', '论文库']);
  assert.equal(h.status(), '');
  await h.key('ArrowUp');
  await h.key('Enter');
  assert.deepEqual(h.actions, [['activity', 'papers'], ['notes'], ['paper', safePaperId]]);

  h.palette.open();
  await h.type(query);
  await h.advance(160);
  await h.rows()[0].querySelector('.ra-cmdk-title').emit('click');
  assert.deepEqual(h.actions.at(-1), ['project', safeProjectId]);
});

test('课题缓存保留 30 秒、只在本次打开时复用，工作台未加载时切回课题页', async () => {
  const h = harness({
    apis: {ProjectWorkbench: undefined},
    answer: url => response(url === PROJECTS
      ? {projects: [{id: 'project1', title: '语音系统', objective: '音频处理'}]}
      : {papers: []}),
  });
  h.palette.open();
  await h.type('语音');
  await h.advance(160);
  await h.type('音频');
  await h.advance(160);
  assert.deepEqual(h.calls.map(call => call.url), [PROJECTS, papersUrl('语音'), papersUrl('音频')]);
  assert.ok(h.titles().includes('语音系统'));
  await h.advance(29840);
  await h.type('处理');
  await h.advance(160);
  assert.equal(h.calls.filter(call => call.url === PROJECTS).length, 2);
  await h.key('Enter');
  assert.deepEqual(h.actions, [['activity', 'projects']]);

  h.palette.open();
  await h.type('语音');
  await h.advance(160);
  assert.equal(h.calls.filter(call => call.url === PROJECTS).length, 3);
});

test('新查询即刻取消旧请求，忽略无视 signal 的迟到响应和关闭后的回包', async () => {
  const lateProjects = deferred(), latePaper = deferred(), afterClose = deferred();
  let projectCalls = 0;
  const h = harness({
    answer(url) {
      if (url === PROJECTS) {
        if (++projectCalls === 1) return lateProjects.promise;
        return response({projects: [{id: 'new-project', title: '第二次课题'}]});
      }
      if (url === papersUrl('第一次')) return latePaper.promise;
      if (url === papersUrl('关闭前')) return afterClose.promise;
      return response({papers: [{id: 'new-paper', title: '第二次论文'}]});
    },
  });
  h.palette.open();
  const defaultTitles = h.titles();
  await h.type('第一次');
  await h.advance(160);
  const firstCalls = h.calls.slice();
  await h.type('第二次');
  assert.ok(firstCalls.every(call => call.signal.aborted));
  await h.advance(160);
  assert.deepEqual(h.titles(), ['第二次课题', '第二次论文']);

  lateProjects.resolve(response({projects: [{id: 'old-project', title: '第一次课题'}]}));
  latePaper.resolve(response({papers: [{id: 'old-paper', title: '第一次论文'}]}));
  await settle();
  assert.deepEqual(h.titles(), ['第二次课题', '第二次论文']);

  await h.type('关闭前');
  await h.advance(160);
  const pendingPaper = h.calls.at(-1);
  assert.equal(pendingPaper.signal.aborted, false);
  await h.key('Escape');
  assert.equal(pendingPaper.signal.aborted, true);
  assert.equal(h.timers.size, 0);
  h.palette.open();
  afterClose.resolve(response({papers: [{id: 'late', title: '关闭前的论文'}]}));
  await settle();
  assert.deepEqual(h.titles(), defaultTitles);
  assert.equal(h.status(), '');
  assert.equal(h.active().querySelector('.ra-cmdk-title').textContent, '今天');
  await h.type('尚未发出');
  h.palette.close();
  const requests = h.calls.length;
  await h.advance(160);
  assert.equal(h.calls.length, requests);
});

test('离线和 HTTP 500 时保留本地命令并在页脚显示来源状态', async () => {
  const h = harness({
    answer(url) {
      if (url === PROJECTS) return Promise.reject(new TypeError('offline'));
      return response({papers: [{id: 'bad', title: '错误响应'}]}, 500);
    },
  });
  h.palette.open();
  await h.type('settings');
  await h.advance(160);
  assert.ok(h.titles().includes('系统设置'));
  assert.ok(!h.titles().includes('错误响应'));
  assert.match(h.status(), /课题/);
  assert.match(h.status(), /论文库/);
  assert.match(h.status(), /暂不可用/);
  await h.key('Enter');
  assert.deepEqual(h.actions, [['settings']]);
});

test('4 秒截止贯穿响应体读取，已完成的另一路结果仍可使用', async () => {
  const body = deferred();
  const h = harness({
    answer: url => url === PROJECTS
      ? response({projects: [{id: 'project', title: '量子实验'}]})
      : {ok: true, json: () => body.promise},
  });
  h.palette.open();
  await h.type('量子');
  await h.advance(160);
  const paper = h.calls.find(call => call.url === papersUrl('量子'));
  assert.deepEqual(h.titles(), ['量子实验']);
  await h.advance(3999);
  assert.equal(paper.signal.aborted, false);
  await h.advance(1);
  assert.equal(paper.signal.aborted, true);
  assert.equal(h.status(), '论文库搜索暂不可用');
  body.resolve({papers: [{id: 'too-late', title: '过期论文'}]});
  await settle();
  assert.deepEqual(h.titles(), ['量子实验']);
  await h.key('Enter');
  assert.deepEqual(h.actions, [['project', 'project']]);
});
