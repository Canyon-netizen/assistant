import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const index = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const sidebar = index.match(/<aside id="activity"[^>]*>[\s\S]*?<\/aside>/)?.[0] || '';

const overview = index.match(/<aside id="workspace-overview"[^>]*>[\s\S]*?<\/aside>/)[0];
// 补齐共享 DOM 桩缺少的浏览器 API。布局尺寸由测试注入。
const classes = node => node.className.split(/\s+/);
Element.prototype.contains = function (node) {
  for (let current = node; current; current = current.parentNode) {
    if (current === this) return true;
  }
  return false;
};
Element.prototype.insertBefore = function (node, before) {
  node.remove();
  const index = before === null ? this.children.length : this.children.indexOf(before);
  assert.ok(index >= 0);
  this.children.splice(index, 0, node);
  node.parentNode = this;
};
Element.prototype.append = function (...nodes) {
  nodes.forEach(node => this.appendChild(node));
};
Element.prototype.replaceChildren = function (...nodes) {
  this.textContent = '';
  this.append(...nodes);
};
Element.prototype.getAttribute = function (name) { return this[name] ?? null; };
Element.prototype.removeAttribute = function (name) { delete this[name]; };
Element.prototype.focus = function () {};

function withBrowserState(node) {
  node.classList.contains = name => classes(node).includes(name);
  node.classList.toggle = (name, force = !node.classList.contains(name)) => {
    node.classList[force ? 'add' : 'remove'](name);
    return force;
  };
  node.style.setProperty = (name, value) => { node.style[name] = value; };
  return node;
}

function harness() {
  const document = new Element('document');
  document.innerHTML = `<html><head></head><body>${sidebar.replace(/<svg\b[\s\S]*?<\/svg>/g, '')}
    ${overview.replace(/<svg\b[\s\S]*?<\/svg>/g, '')}<main id="main">
      <button id="shell-nav-toggle"></button>
      <section id="view-home" data-view-panel="home"></section>
      <div id="designer-banner"></div>
      <div id="messages" data-view-panel="chat" class="hidden"></div>
      <div id="composer"><textarea id="input"></textarea></div>
      <aside id="view-history" data-view-panel="history" class="hidden">
        <button id="chat-history-collapse-btn"></button><div id="history-list"></div>
      </aside>
      <button id="chat-history-expand-btn"></button>
    </main></body></html>`;
  document.querySelectorAll('[data-view-panel]').forEach(withBrowserState);
  document.querySelectorAll('.activity-btn').forEach(withBrowserState);
  const el = document.getElementById = id => document.querySelector('#' + id);
  document.head = document.querySelector('head');
  document.body = withBrowserState(document.querySelector('body'));
  document.body.dataset.activeView = 'home';
  document.documentElement = document.querySelector('html');
  document.readyState = 'loading';
  document.createElement = tag => withBrowserState(new Element(tag));
  document.createElementNS = (_, tag) => document.createElement(tag);
  document.createComment = () => new Element('#comment');
  const query = document.querySelectorAll.bind(document);
  document.querySelectorAll = selector => {
    const view = selector.match(/^\[data-view-panel="([^"]+)"\]$/);
    return view ? query('[data-view-panel]').filter(node => node.dataset.viewPanel === view[1]) : query(selector);
  };
  withBrowserState(el('main'));
  withBrowserState(el('composer'));

  const handlers = new Element('window');
  const storage = new Map([['ra_chat_history_open_v1', 'false']]);
  const context = ensureUtilInContext(vm.createContext({
    document, console, AbortController, setTimeout, clearTimeout,
    setInterval: () => 1, clearInterval() {},
    navigator: {userAgent: 'Macintosh', platform: 'MacIntel'},
    innerWidth: 1200, innerHeight: 800,
    matchMedia: () => ({matches: false}),
    addEventListener: handlers.addEventListener.bind(handlers),
    dispatchEvent(event) {
      for (const handler of handlers.events[event.type] || []) handler(event);
    },
    CustomEvent: class {
      constructor(type, {detail}) { Object.assign(this, {type, detail}); }
    },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
    fetch: async () => ({ok: true, json: async () => ({sessions: []})}),
  }));
  context.window = context;
  const load = name => vm.runInContext(
    readFileSync(new URL(`../js/${name}.js`, import.meta.url), 'utf8'), context, {filename: name + '.js'});
  return {document, el, context, load};
}

test('页面移除顶栏并保留侧栏、知识库与对话历史入口', () => {
  assert.doesNotMatch(index, /<[^>]+\bid=["']tabbar["']/);
  assert.match(sidebar, /<button[^>]*\bid="act-papers"[^>]*\bonclick="Papers\.openPanel\(\)"/);
  for (const id of ['sidebar-collapse-btn', 'sidebar-search-slot', 'sidebar-projects-tree',
    'sidebar-conversations-list', 'sidebar-utility-dock']) {
    assert.ok(sidebar.includes(`id="${id}"`), id);
  }
  for (const id of ['shell-nav-toggle', 'chat-history-collapse-btn', 'chat-history-expand-btn']) {
    assert.ok(index.includes(`id="${id}"`), id);
  }
  assert.ok(overview.includes('id="sidebar-runtime-slot"'));
  assert.ok(index.includes('id="workspace-header"'));
  assert.match(index, /<nav\b[^>]*class="kb-subtabs"/);
});

test('搜索、运行状态与指南挂载到真实侧栏槽位，运行菜单向上展开', async () => {
  const {context, el, load} = harness();
  for (const name of ['command-palette', 'agent-hub', 'quick-guide']) load(name);
  assert.equal(context.CommandPalette.mountTrigger().parentNode, el('sidebar-search-slot'));
  assert.equal(context.QuickGuide.mountTopbar().parentNode, el('sidebar-utility-dock'));

  const pill = context.AgentHub.mountTopbar();
  assert.equal(pill.parentNode, el('sidebar-runtime-slot'));
  pill.rect = {left: 20, top: 620, bottom: 650};
  const menu = el('agent-hub-runtime-popover');
  Object.assign(menu, {offsetWidth: 280, offsetHeight: 200});
  assert.equal(menu.hidden, true);
  await pill.emit('click');
  assert.equal(menu.hidden, false);
  assert.equal(pill.getAttribute('aria-expanded'), 'true');
  assert.equal(menu.style.top, '412px');
});

test('副驾驶从主区右上角打开并占据无顶栏网格的唯一一行', async () => {
  const {document, context, el, load} = harness();
  load('copilot-drawer');
  context.CopilotDrawer.mount();
  const toggle = el('shell-copilot-toggle');
  assert.equal(toggle.parentNode, el('main'));
  assert.ok(toggle.classList.contains('shell-corner-btn--right'));
  assert.equal(toggle.querySelectorAll('path').at(-1).getAttribute('fill'), 'currentColor');

  await toggle.emit('click');
  assert.ok(document.body.classList.contains('copilot-docked'));
  assert.equal(el('copilot-dock-shell').parentNode, el('main'));
  assert.equal(el('copilot-dock-shell').hidden, false);
  assert.equal(el('messages').parentNode, el('copilot-chat-slot'));
  const css = el('ra-copilot-styles').textContent;
  assert.match(css, /#main > #shell-copilot-toggle\.shell-corner-btn--right\s*\{[^}]*inset-block-start:\s*8px;[^}]*inset-inline:\s*auto 8px;/);
  assert.match(css, /body\.copilot-docked #main\s*\{[^}]*display:\s*grid;[^}]*grid-template-rows:\s*minmax\(0, 1fr\);/);
  assert.match(css, /#main:not\(:has\(> #tabbar\)\) > #copilot-dock-shell\s*\{\s*grid-area:\s*1 \/ 3;/);
});

test('折叠侧栏同步两个按钮的 aria-expanded，⌘\\ 可重新展开', async () => {
  const {document, context, el, load} = harness();
  context.Chat = {setActivity() {}};
  load('research-shell');
  await document.emit('DOMContentLoaded');
  const assertSidebar = collapsed => {
    assert.equal(document.body.classList.contains('shell-sidebar-collapsed'), collapsed);
    assert.equal(el('sidebar-collapse-btn').getAttribute('aria-expanded'), String(!collapsed));
    assert.equal(el('shell-nav-toggle').getAttribute('aria-expanded'), String(!collapsed));
  };
  assertSidebar(false);
  context.ResearchShell.toggleSidebar();
  assertSidebar(true);

  let handled = false;
  await document.emit('keydown', {key: '\\', metaKey: true, preventDefault() { handled = true; }});
  assert.equal(handled, true);
  assertSidebar(false);
});

test('history 请求在主区全宽展示历史管理，隐藏消息区与输入框，切回今天时隐藏历史', async () => {
  const {context, el, load} = harness();
  load('chat');
  const views = [];
  context.addEventListener('activity-changed', event => views.push(event.detail.name));
  assert.equal(context.Chat.isHistoryPaneOpen(), false);
  await context.Chat.setActivity('history');
  assert.deepEqual(views, ['history']);
  assert.equal(el('messages').classList.contains('hidden'), true);
  assert.equal(el('composer').classList.contains('hidden'), true);
  assert.equal(el('view-history').classList.contains('hidden'), false);
  assert.equal(el('chat-history-collapse-btn').getAttribute('aria-expanded'), 'true');

  await context.Chat.setActivity('home');
  assert.deepEqual(views, ['history', 'home']);
  assert.equal(el('view-home').classList.contains('hidden'), false);
  assert.ok(el('view-history').classList.contains('hidden'));
  assert.equal(el('chat-history-expand-btn').getAttribute('aria-expanded'), 'false');
});
