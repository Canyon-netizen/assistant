import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const page = read('index.html');
const shell = read('js/research-shell.js');
const css = read('css/research-shell.css');
const availability = {
  provider: 'ollama', model: 'qwen', base_url: 'http://localhost:11434', configured: true,
};
const unverified = {
  ...availability, available: false, reachable: null,
  runtime: {...availability, reachable: null, status: 'unknown', evidence: 'directory', reason: '只读到模型目录'},
};
function generated(success) {
  return {
    ...availability, available: success, reachable: success,
    runtime: {...availability, reachable: success, status: success ? 'ok' : 'error',
      evidence: 'generation', reason: success ? '收到生成回复' : '连接失败',
      checked_at: 1700000000, age_seconds: 2, ttl_seconds: 90},
  };
}
const library = {status: 'ok', db_exists: true, degraded: false, papers: 2, chunks: 8, embedded: 8,
  index_legs: {
    body: {state: 'ok', rows: 8}, meta: {state: 'ok', rows: 2},
    vector: {state: 'ok', rows: 8, configured: 'bge-m3', models: ['bge-m3']},
  }};
const statuses = {
  '/api/home/today': Object.fromEntries(['must_read', 'waiting', 'in_progress'].map(key => [key, {status: 'ok', items: []}])),
  '/api/chat/status': unverified,
  '/api/papers/stats': library,
  '/api/research-projects': {status: 'ok', projects: []},
  '/api/proactive/task-reminders': {status: 'ok', tasks: []},
  '/api/research-artifacts?limit=4': {status: 'ok', items: []},
  '/api/workflows/runs?limit=4&offset=0': {status: 'ok', runs: []},
};

function createPage(markup) {
  const document = new Element('document');
  document.innerHTML = '<body>' + markup + '</body>';
  document.body = document.querySelector('body');
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const context = ensureUtilInContext(vm.createContext({document, console, AbortController, Event, addEventListener() {}}));
  context.window = context;
  const load = name => vm.runInContext(read('js/' + name + '.js'), context, {filename: name + '.js'});
  return {document, context, el: document.getElementById, load};
}

function homeHarness(overrides = {}) {
  const h = createPage('<div id="research-home"></div>');
  const responses = {...statuses, ...overrides};
  const requests = [], timers = new Map();
  Object.assign(h.context, {
    Chat: {setActivity() {}},
    ProjectArtifacts: {validate: data => data},
    setTimeout(fn, delay) {
      const token = {};
      timers.set(token, {fn, delay});
      return token;
    },
    clearTimeout: token => timers.delete(token),
    async fetch(url, init) {
      requests.push([url, init.method || 'GET']);
      assert.ok(Object.hasOwn(responses, url), url);
      const data = responses[url];
      return {ok: !data.detail, json: async () => structuredClone(data)};
    },
  });
  h.load('research-shell');
  const refresh = h.context.ResearchShell.refresh;
  const drawer = () => h.el('shell-capabilities').querySelector('.shell-cap-drawer');
  return {...h, responses, requests, refresh, drawer,
    async start() {
      await h.document.emit('DOMContentLoaded');
      await refresh();
    },
    async toggle() {
      const details = drawer();
      await details.querySelector('.shell-cap-title').emit('click');
      // DOM 装置没有浏览器的 summary 点击默认行为。
      details.open = !details.open;
    },
    expire() {
      const timer = [...timers.values()].find(t => t.delay === 88000);
      assert.ok(timer, '生成观测应登记到期回调');
      timer.fn();
    },
  };
}

function readSummary(drawer) {
  const summary = drawer.querySelector('.shell-cap-summary');
  assert.equal(summary.tag, 'summary');
  assert.equal(drawer.children[0], summary);
  const pills = summary.querySelectorAll('.shell-cap-pill').map(pill => [pill.textContent, pill.dataset.state]);
  const cards = drawer.querySelector('.shell-capabilities-grid').querySelectorAll('.shell-capability');
  assert.equal(cards.length, 3);
  assert.ok(cards.every(card => card.tag === 'article'));
  assert.deepEqual(pills, cards.map(card => {
    const status = card.querySelector('.shell-cap-state');
    return [card.querySelector('h3').textContent + ' · ' + status.textContent, status.dataset.state];
  }));
  return {summary, pills};
}

test('首页能力默认收起，三个胶囊复用详细卡片的真实文案和状态', async () => {
  const h = homeHarness();
  await h.start();
  const section = h.el('shell-capabilities');
  assert.deepEqual([section.tag, section.className, section['aria-label']], ['section', 'shell-capabilities', '当前能力']);
  const drawer = h.drawer();
  assert.equal(drawer.tag, 'details');
  assert.equal(drawer.open, false);
  const {summary, pills} = readSummary(drawer);
  assert.equal(summary.querySelector('.shell-cap-title').textContent, '系统能力');
  assert.equal(summary.querySelector('.shell-cap-expand').textContent, '展开详情');
  assert.equal(summary.querySelector('.shell-cap-collapse').textContent, '收起详情');
  assert.deepEqual(pills, [
    ['回答生成 · 尚未验证生成', 'unknown'],
    ['关键词检索 · 索引数量一致', 'observed'],
    ['语义检索 · 实际检索尚待验证', 'unknown'],
  ]);
  assert.doesNotMatch(summary.textContent, /已就绪|可用/);
  assert.deepEqual(h.requests, Object.keys(statuses).map(url => [url, 'GET']));
});

test('任一能力警告或任一状态读取失败时默认展开', async () => {
  const stale = structuredClone(library);
  stale.index_legs.meta.state = 'stale';
  const mismatch = structuredClone(library);
  Object.assign(mismatch.index_legs.vector, {state: 'mismatch', models: ['old-model']});
  for (const [url, data, index, expected] of [
    ['/api/chat/status', generated(false), 0, '回答生成 · 最近生成失败'],
    ['/api/papers/stats', stale, 1, '关键词检索 · 索引需检查'],
    ['/api/papers/stats', mismatch, 2, '语义检索 · 嵌入模型不匹配'],
    ['/api/chat/status', {detail: '模型读取失败'}, 0, '回答生成 · 状态未读到'],
    ['/api/papers/stats', {detail: '索引读取失败'}, 2, '语义检索 · 状态未读到'],
  ]) {
    const h = homeHarness({[url]: data});
    await h.start();
    assert.equal(h.drawer().open, true, expected);
    assert.deepEqual(readSummary(h.drawer()).pills[index], [expected, 'warning']);
  }
});

test('手动展开和收起都覆盖刷新及生成观测到期的自动状态', async () => {
  for (const choice of [undefined, true, false]) {
    const modelUrl = '/api/chat/status';
    const h = homeHarness({[modelUrl]: generated(choice === true)});
    await h.start();
    const drawer = h.drawer();
    if (choice !== undefined) await h.toggle();
    assert.equal(drawer.open, choice ?? true);
    h.expire();
    assert.equal(h.drawer().open, choice ?? false);
    assert.deepEqual(readSummary(h.drawer()).pills[0], ['回答生成 · 尚未验证生成', 'unknown']);
    assert.equal(h.requests.length, 7);
    h.responses[modelUrl] = choice === true ? unverified : generated(false);
    const refreshing = h.refresh();
    assert.equal(h.drawer().open, choice ?? false);
    await refreshing;
    assert.equal(h.drawer().open, choice ?? true);
    assert.equal(h.requests.length, 14);
  }
});

test('异步 toggle 区分自动绘制和外部操作，并保留重绘前尚未派发的变化', async () => {
  const modelUrl = '/api/chat/status';
  const h = homeHarness({[modelUrl]: generated(false)});
  await h.start();
  const drawer = h.drawer();
  assert.equal(drawer.open, true);
  await drawer.emit('toggle', {oldState: 'closed', newState: 'open'});
  h.expire();
  assert.equal(drawer.open, false, '自动展开不能记作用户选择');
  await drawer.emit('toggle', {oldState: 'open', newState: 'closed'});

  drawer.open = true;
  await drawer.emit('toggle', {oldState: 'closed', newState: 'open'});
  h.responses[modelUrl] = unverified;
  await h.refresh();
  assert.equal(drawer.open, true);

  drawer.open = false;
  h.responses[modelUrl] = generated(false);
  await h.refresh();
  await drawer.emit('toggle', {oldState: 'open', newState: 'closed'});
  assert.equal(drawer.open, false, '即使重绘早于 toggle 派发，也保留外部收起');
});

test('页头指南优先由 QuickGuide 打开，模块缺失时提示搜索或设置', async () => {
  const h = homeHarness();
  await h.start();
  const guide = h.el('research-home').querySelector('.shell-head-actions')
    .querySelectorAll('[data-home-action]').find(button => button.dataset.homeAction === 'quick-guide');
  assert.equal(guide.textContent, '使用指南');
  const opened = [];
  h.context.QuickGuide = {open() { assert.equal(this, h.context.QuickGuide); opened.push('guide'); }};
  h.context.openOnboarding = () => opened.push('onboarding');
  await guide.emit('click');
  assert.deepEqual(opened, ['guide']);
  delete h.context.QuickGuide;
  await guide.emit('click');
  assert.deepEqual(opened, ['guide']);
  assert.equal(h.el('shell-toast').textContent, '使用指南模块未加载，可按 ⌘K 搜索功能或前往设置。');
  assert.equal(h.requests.length, 7);
});

test('三步标题与入口顺序清晰，编号规则能覆盖后加载的隐藏样式', async () => {
  const h = homeHarness();
  await h.start();
  const journey = h.el('research-home').querySelector('.shell-journey');
  const head = journey.children[0];
  assert.equal(head.className, 'shell-journey-head');
  assert.equal(head.querySelector('h2').textContent, '三步开始研究');
  assert.equal(head.querySelector('span').textContent, '按常见科研流程快速进入');
  assert.deepEqual(journey.querySelectorAll('.shell-entry').map(entry => [
    entry.dataset.homeAction, entry.querySelector('.shell-step').textContent,
  ]), [['papers', '01'], ['design', '02'], ['workflows', '03']]);
  assert.ok(h.el('research-home').textContent.indexOf('进行中') < h.el('research-home').textContent.indexOf('运行与复核'));
  assert.match(read('css/cursor-overhaul.css'), /\.shell-step\s*\{\s*display:\s*none/);
  assert.match(css, /\.shell-journey-head\s*\{[^}]*grid-column:\s*1 \/ -1/);
  assert.match(css, /\.shell-journey \.shell-step\s*\{[^}]*display:\s*inline-flex[^}]*border-radius:\s*999px/);
  assert.doesNotMatch(css, /\.shell-journey \.shell-step\s*\{[^}]*!important/);
});

function composerHarness() {
  const start = page.indexOf('<div id="composer">');
  const h = createPage(page.slice(start, page.indexOf('</main>', start)).replace(/<!--[\s\S]*?-->/g, ''));
  const {document, context} = h;
  const observers = [];
  const contains = (root, node) => node === root || walk(root).includes(node);
  const observe = node => {
    node.classList.contains = name => node.className.trim().split(/\s+/).includes(name);
    node.classList.toggle = (name, force = !node.classList.contains(name)) => {
      node.classList[force ? 'add' : 'remove'](name);
      return force;
    };
    for (const [target, key, attribute] of [[node, 'className', 'class'], [node.dataset, 'on', 'data-on']]) {
      let value = target[key];
      Object.defineProperty(target, key, {get: () => value, set(next) {
        if (next === value) return;
        value = next;
        for (const {root, listener, options} of observers) {
          if (contains(root, node) && options.attributeFilter.includes(attribute)) queueMicrotask(listener);
        }
      }});
    }
    return node;
  };
  for (const node of walk(document)) observe(node);
  document.createElement = tag => observe(new Element(tag));
  Object.assign(Element.prototype, {
    contains(node) { return contains(this, node); },
    hasAttribute(name) { return this[name] !== undefined && this[name] !== false; },
    removeAttribute(name) { this[name] = name === 'hidden' ? false : undefined; },
    append(...nodes) { nodes.forEach(node => this.appendChild(node)); },
    insertBefore(node, before) {
      node.remove();
      this.children.splice(this.children.indexOf(before), 0, node);
      node.parentNode = this;
    },
    before(node) { this.parentNode.insertBefore(node, this); },
    focus() { document.activeElement = this; },
    click() { return dispatch(this, 'click'); },
    dispatchEvent(event) { return dispatch(this, event.type); },
    addEventListener(type, fn, capture) {
      (this.events[capture === true ? 'capture:' + type : type] ||= []).push(fn);
    },
  });
  async function dispatch(target, type, extras = {}) {
    const path = [];
    for (let node = target; node; node = node.parentNode) path.push(node);
    const event = {target, ...extras, preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.stopped = true; }};
    const pending = [];
    for (const node of [...path].reverse()) {
      for (const listener of node.events['capture:' + type] || []) pending.push(listener(event));
    }
    for (const node of path) {
      if (type === 'click' && typeof node.onclick === 'string') pending.push(vm.runInContext(node.onclick, context));
      for (const listener of node.events[type] || []) pending.push(listener(event));
      if (event.stopped) break;
    }
    await Promise.all(pending);
    return event;
  }
  Object.assign(context, {setTimeout, clearTimeout, setInterval() {},
    fetch: async () => ({ok: true, json: async () => ({provider: 'anthropic'})}),
    MutationObserver: class {
      constructor(listener) { this.listener = listener; }
      observe(root, options) { observers.push({root, options, listener: this.listener}); }
    },
  });
  for (const name of ['util', 'chat', 'designer-client', 'research-shell']) h.load(name);
  context.showToast = () => {};
  for (const fn of ['loadSessions', 'refreshHealth', 'loadWorkspaceStats', 'setActivity']) context.Chat[fn] = () => {};
  const shortcutStart = page.indexOf('function showShortcutHint(text)');
  const shortcutEnd = page.indexOf('// 注意:setActivity / sendMessage', shortcutStart);
  assert.ok(shortcutStart > 0 && shortcutEnd > shortcutStart);
  vm.runInContext(page.slice(shortcutStart, shortcutEnd), context, {filename: 'index.html:shortcuts'});
  return {...h, dispatch, boot: () => dispatch(document, 'DOMContentLoaded')};
}

test('工具菜单可打开本机技能，点击说明与使用键盘仍调用原控件', async () => {
  const h = composerHarness();
  const {document, context, el, dispatch} = h;
  const entries = [
    ['btn-attach', '附件', '记录本地文件名作为对话参考'],
    ['btn-mention', '引用文件或技能', '在输入框插入 @ 标记（调技能请直接输入 /）'],
    [null, '学术插件', '审稿、引用核查、润色等一键指令'],
    [null, '本机技能', '为这轮对话选一个已启用的技能'],
    ['web-search-toggle', '联网搜索', '发送前检索设置中选择的资料源'],
    ['btn-mode-designer', '方案生成', '生成多套候选方案并手动评分对比（⌘⇧D）'],
    ['btn-multi-option', '多方案对比', '生成 2–4 套思路并排比较或融合'],
    ['ccf-only-toggle', '只看 CCF A 类', '联网查资料时仅保留顶会顶刊'],
    ['btn-ultra', 'Ultra 深度推理', '自动编排多步工作流，适合复杂课题'],
  ];
  const original = entries.map(([id]) => id && [el(id), el(id).onclick, el(id).dataset.on]);
  const actions = [];
  el('composer-file-input').addEventListener('click', () => actions.push('file'));
  context.MultiOptionStudio = {open: () => actions.push('multi')};
  context.AssetStudio = {open: ({tab, filter}) => actions.push(tab + '/' + filter)};
  await h.boot();
  const plus = el('ag-composer-plus'), menu = el('ag-plus-menu');
  const items = menu.querySelectorAll('.ag-menu-item');
  assert.equal(items.length, entries.length);
  const checkboxes = [4, 5, 7, 8];
  for (const [index, [id, title, desc]] of entries.entries()) {
    const item = items[index], copy = item.querySelector('.ag-menu-copy');
    assert.equal(copy.querySelector('.ag-menu-title').textContent, title);
    assert.equal(copy.querySelector('.ag-menu-desc').textContent, desc);
    const checkbox = checkboxes.includes(index);
    assert.equal(item.role, checkbox ? 'menuitemcheckbox' : 'menuitem');
    if (checkbox) assert.equal(item['aria-checked'], 'false');
    if (id) {
      assert.equal(item, original[index][0]);
      assert.equal(item.onclick, original[index][1]);
      assert.equal(item.dataset.on, original[index][2]);
    }
  }
  await dispatch(plus, 'keydown', {key: 'ArrowDown'});
  assert.equal(document.activeElement, items[0]);
  await dispatch(items[0], 'keydown', {key: 'End'});
  assert.equal(document.activeElement, items.at(-1));
  await dispatch(items.at(-1), 'keydown', {key: 'Escape'});
  assert.equal(menu.hidden, true);
  assert.equal(document.activeElement, plus);

  for (const item of items) {
    await plus.click();
    await item.querySelector('.ag-menu-desc').click();
    assert.equal(menu.hidden, true);
    if (item.dataset.agAction === 'academic-plugins') assert.equal(el('chat-academic-plugins').open, true);
  }
  assert.deepEqual(actions, ['file', 'catalog/enabled', 'multi']);
  assert.equal(el('input').value, '@');
  assert.equal(context.Designer.active, true);
  assert.equal(context.Chat.ccfOnlyEnabled(), true);
  assert.equal(context.Chat.getReasoningMode(), 'max');
  const badges = document.querySelector('.ag-active-modes');
  assert.deepEqual(badges.children.filter(badge => !badge.hidden).map(badge => badge.textContent), ['联网搜索 ×', '方案生成 ×', '只看 A ×', 'Ultra ×']);
  for (const index of checkboxes) assert.equal(items[index]['aria-checked'], 'true');
  for (const badge of badges.children.filter(node => !node.hidden).reverse()) await badge.click();
  assert.equal(badges.hidden, true);
  for (const index of checkboxes) assert.equal(items[index]['aria-checked'], 'false');
  const shortcut = await dispatch(el('input'), 'keydown', {metaKey: true, shiftKey: true, key: 'D'});
  assert.equal(shortcut.defaultPrevented, true);
  assert.equal(context.Designer.active, true);
  assert.equal(items[5]['aria-checked'], 'true');
  assert.deepEqual(badges.children.filter(badge => !badge.hidden).map(badge => badge.textContent), ['方案生成 ×']);
});

test('菜单排版给副标题和状态点留空间，并受输入框宽度约束', () => {
  assert.match(css, /\.ag-composer \.ag-plus-menu\s*\{[^}]*min-width:\s*min\(268px, calc\(100% - 16px\)\)[^}]*max-width:\s*calc\(100% - 16px\)/);
  assert.match(css, /\.ag-composer \.ag-plus-menu\s*\{[^}]*max-height:\s*min\(410px, 50vh\)[^}]*overflow-y:\s*auto/);
  assert.match(css, /#composer \.ag-composer \.ag-plus-menu \.ag-menu-item\s*\{[^}]*height:\s*auto[^}]*align-items:\s*flex-start/);
  assert.match(css, /\.ag-menu-copy\s*\{[^}]*min-width:\s*0/);
  assert.match(css, /\.ag-menu-desc\s*\{[^}]*font-size:\s*11px/);
  assert.match(css, /\.ag-menu-item\[role="menuitemcheckbox"\]::after\s*\{[^}]*flex:\s*none/);
});

test('加号菜单根据旧顶栏底边或无顶栏留白重新计算限高', async () => {
  const h = composerHarness();
  h.document.body.insertAdjacentHTML('beforeend', '<header id="tabbar"></header>');
  const tabbar = h.el('tabbar'), wrap = h.el('composer').querySelector('.composer-wrap');
  tabbar.rect = {bottom: 64};
  wrap.rect = {top: 286.8};
  await h.boot();
  const plus = h.el('ag-composer-plus'), menu = h.el('ag-plus-menu');
  await plus.click();
  assert.equal(menu.style.maxHeight, '210px');
  await plus.click();
  assert.equal(menu.style.maxHeight, '');

  wrap.rect = {top: 200};
  await h.dispatch(plus, 'keydown', {key: 'ArrowDown'});
  assert.equal(menu.style.maxHeight, '140px');
  await h.dispatch(plus, 'keydown', {key: 'Escape'});
  tabbar.rect = {bottom: 0};
  wrap.rect = {top: 300};
  await plus.click();
  assert.equal(menu.style.maxHeight, '232px');
  await plus.click();
  tabbar.remove();
  await plus.click();
  assert.equal(menu.style.maxHeight, '276px');
  await plus.click();
  wrap.rect = {top: 54};
  await plus.click();
  assert.equal(menu.style.maxHeight, '140px');
  await plus.click();
  wrap.rect = {top: 12};
  await plus.click();
  assert.equal(menu.style.maxHeight, '', '空间无法计算时使用 CSS 回退');
});

test('三个交付文件均使用 LF 换行', () => {
  for (const path of ['js/research-shell.js', 'css/research-shell.css', 'tests/m26_home_and_composer_clarity.test.mjs']) {
    assert.doesNotMatch(read(path), /\r/, path);
    assert.match(read(path), /\n$/, path);
  }
});
