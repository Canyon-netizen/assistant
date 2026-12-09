import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './workflow-dom.mjs';

const read = path => readFileSync(new URL('../../' + path, import.meta.url), 'utf8');
const html = read('index.html');
const sources = ['util', 'shell-registry', 'chat', 'proactive-client', 'research-shell', 'command-palette', 'copilot-drawer', 'studio-host',
  'code-workbench', 'gpu-cluster', 'paper-studio', 'paper-figure-studio', 'token-efficiency', 'multi-option',
  'workspace-harness', 'superagent-console'].map(name => [name, read('js/' + name + '.js')]);

const studios = [
  ['gpu', '服务器 GPU', 'GpuClusterPanel', 'ra-gpu-cluster-modal', 'gpu-close', '检查当前 GPU 占卡与防封号状态', '生成合规的多卡训练启动命令'],
  ['paper', '论文精修', 'PaperStudio', 'ra-paper-studio-modal', 'ps-close', '从审稿人视角挑出当前段落硬伤', '帮我润色这段摘要并精简篇幅'],
  ['figure', '论文配图', 'PaperFigureStudio', 'ra-paper-figure-studio', 'pfs-close', '为当前实验数据推荐最合适图型', '核查图表色盲安全与期刊排版规范'],
  ['code', '代码工作台', 'CodeWorkbench', 'ra-code-workbench', 'cw-close', '审查当前代码 Diff 的潜在风险', '为这次改动补充关键单元测试'],
  ['superagent', 'SuperAgent 总控', 'SuperAgentConsole', 'superagent-modal', 'sa-close', '把科研目标拆成并行 Worker 任务', '帮我复核待审批收件箱里的风险项'],
  ['multi-option', '多方案对比', 'MultiOptionStudio', 'multi-option-modal', 'mo-close', '对比候选方案的核心取舍与风险', '融合各方案优点生成执行清单'],
  ['workspace-harness', '领域自进化', 'WorkspaceHarness', 'workspace-harness-modal', 'wh-studio-close', '从导入论文提炼本领域审稿红线', '推荐适合当前课题的界面模板'],
  ['token-efficiency', 'Token 效率分析', 'TokenEfficiencyPanel', 'token-efficiency-modal', 'te-close', '定位当前最耗 Token 的环节', '如何把缓存命中率保持在 95% 以上'],
].map(([id, title, api, rootId, closeId, ...prompts]) => ({
  id, title, api, rootId, closeId, prompts,
  navId: {gpu: 'nav-studio-gpu', superagent: 'nav-studio-control'}[id] ?? '',
}));

const manuscriptPath = '/api/paper-studio/manuscripts';
const manuscript = {id: 'paper-1', title: 'Paper', revision: 1, sections: {abstract: 'Original'}, bibtex: ''};
const settle = () => new Promise(resolve => setImmediate(resolve));

class ShellEvent {
  constructor(type, options = {}) { Object.assign(this, options, {type}); }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
  stopImmediatePropagation() { this.stopped = this.immediate = true; }
}

// 共用工作流测试的 HTML 解析器，补齐外壳用到的节点移动、模态和键盘捕获。
Object.defineProperties(Element.prototype, {
  isConnected: {get() { return this.tag === 'document' || !!this.parentNode?.isConnected; }},
  firstChild: {get() { return this.children[0] ?? null; }},
  childNodes: {get() { return this.children; }},
  nextSibling: {get() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }},
  tagName: {get() { return this.tag.toUpperCase(); }},
  classList: {
    set() {},
    get() {
      const has = name => this.className.split(/\s+/).includes(name);
      const remove = name => { this.className = this.className.split(/\s+/).filter(c => c !== name).join(' '); };
      const add = name => { if (!has(name)) this.className = (this.className + ' ' + name).trim(); };
      return {contains: has, add, remove, toggle: (name, on = !has(name)) => { (on ? add : remove)(name); return on; }};
    },
  },
});
Element.prototype.contains = function (node) { return this === node || walk(this).includes(node); };
Element.prototype.focus = function () {
  for (let node = this; node; node = node.parentNode) {
    if (node.tag === 'document') node.activeElement = this;
  }
};
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};
Element.prototype.append = function (...nodes) {
  for (const node of nodes) {
    if (typeof node === 'string') {
      const text = new Element('#text');
      text.textContent = node;
      this.appendChild(text);
    } else this.appendChild(node);
  }
};
Element.prototype.replaceChildren = function (...nodes) { this.textContent = ''; this.append(...nodes); };
Element.prototype.getAttribute = function (name) {
  if (name === 'open') return this.open ? '' : null;
  if (name === 'class') return this.className;
  if (name.startsWith('data-')) return this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] ?? null;
  return this[name] ?? null;
};
Element.prototype.hasAttribute = function (name) { return this.getAttribute(name) !== null; };
Element.prototype.removeAttribute = function (name) { delete this[name]; };
Element.prototype.matches = function (selector) {
  const tag = selector.match(/^[\w-]+/)?.[0];
  if (tag && tag !== this.tag) return false;
  const id = selector.match(/#([\w-]+)/)?.[1];
  if (id && id !== this.id) return false;
  for (const [, name] of selector.matchAll(/\.([\w-]+)/g)) if (!this.classList.contains(name)) return false;
  for (const [, name, value] of selector.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
    const actual = this.getAttribute(name);
    if (actual === null || (value !== undefined && actual !== value)) return false;
  }
  return true;
};
Element.prototype.querySelectorAll = function (selector) {
  const parts = selector.split(',').map(part => part.trim());
  return walk(this).filter(node => parts.some(part => node.matches(part)));
};
Element.prototype.closest = function (selector) {
  for (let node = this; node; node = node.parentNode) if (node.matches(selector)) return node;
  return null;
};
Element.prototype.showModal = function () {
  assert.equal(this.tag, 'dialog', this.id);
  assert.equal(this.isConnected, true, this.id);
  this.open = true;
  this.shown = (this.shown || 0) + 1;
};
Element.prototype.close = function () {
  assert.equal(this.tag, 'dialog', this.id);
  this.open = false;
};
const addListener = Element.prototype.addEventListener;
Element.prototype.addEventListener = function (type, listener, options) {
  addListener.call(this, options === true ? type + ':capture' : type, listener);
};
Element.prototype.dispatchEvent = function (event) {
  event.target = this;
  const path = [];
  for (let node = this; node; node = node.parentNode) path.push(node);
  const deliver = (nodes, type) => {
    for (const node of nodes) {
      for (const listener of node.events[type] || []) {
        listener(event);
        if (event.immediate) break;
      }
      if (event.stopped) break;
    }
  };
  deliver([...path].reverse(), event.type + ':capture');
  if (!event.stopped) deliver(event.bubbles ? path : [this], event.type);
  return !event.defaultPrevented;
};

function harness({embedded = true, answer = () => undefined, withActivity = true, autoSidebarBadges = false} = {}) {
  const stylable = node => {
    node.style.setProperty = (name, value) => { node.style[name] = value; };
    node.style.removeProperty = name => { delete node.style[name]; };
    node.style.getPropertyValue = name => node.style[name] || '';
    node.style.getPropertyPriority = () => '';
    return node;
  };
  const nav = studios.filter(s => s.navId).map(s => {
    const button = html.match(new RegExp('<button[^>]*id="' + s.navId + '"[^>]*>[\\s\\S]*?</button>'))?.[0] ?? '';
    // 夹具解析器不支持 SVG 的自闭合标签，保留按钮属性和徽标节点。
    return button.replace(/<svg\b[\s\S]*?<\/svg>/g, '');
  }).join('');
  const document = new Element('document');
  document.innerHTML = `<head></head><body><nav id="activity">
    <button id="act-home" class="activity-btn" data-activity="home">今天</button>
    <button id="act-chat" class="activity-btn" data-activity="chat">科研对话</button><button id="btn-new"></button>
    <div id="sidebar-projects-tree" role="tree"></div>
    <div class="shell-nav-bottom">${nav}</div>
    </nav><main id="main">
    <button id="shell-nav-toggle" aria-controls="activity" aria-expanded="false"></button>
    <section id="view-home" class="view-panel" data-view-panel="home"><div id="research-home"></div></section>
    <section id="view-chat" class="view-panel hidden" data-view-panel="chat">
      <div id="designer-banner" class="hidden"></div><div id="messages"></div>
      <div id="composer"><textarea id="input"></textarea></div>
    </section>
    <section id="view-proactive" class="view-panel hidden" data-view-panel="proactive"></section>
    ${embedded ? '<section id="view-studio" class="view-panel hidden" data-view-panel="studio"></section>' : ''}
    </main></body>`;
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.documentElement = {clientWidth: 1200, dataset: {}};
  walk(document).forEach(stylable);
  document.createElement = tag => stylable(new Element(tag));
  document.createElementNS = (_ns, tag) => document.createElement(tag);
  document.createComment = () => new Element('#comment');
  const el = document.getElementById = id => document.querySelector('#' + id);
  document.readyState = 'loading';
  document.visibilityState = 'visible';

  const calls = [], streams = [], timeouts = new Map(), intervals = new Map();
  const window = new Element('window');
  document.parentNode = window;
  window.navigator = {platform: 'MacIntel', userAgent: 'Macintosh'};
  window.getComputedStyle = node => node.tag === 'dialog' && !node.open ? {display: 'none'} : node.style;
  window.confirm = () => { throw new Error('切换工作台不应阻塞导航'); };
  window.EventSource = class {
    constructor(url) { this.url = url; this.handlers = new Map(); streams.push(this); }
    addEventListener(name, handler) { this.handlers.set(name, handler); }
    emit(name, payload) { this.handlers.get(name)?.({data: JSON.stringify(payload)}); }
    close() { this.closed = true; }
  };
  const schedule = registry => (callback, delay) => {
    const id = Symbol();
    registry.set(id, {callback, delay});
    return id;
  };
  const context = vm.createContext({
    window, document, navigator: window.navigator, AbortController, Blob, URL, Event: ShellEvent, CustomEvent: ShellEvent,
    setTimeout: schedule(timeouts), clearTimeout: id => timeouts.delete(id),
    setInterval: schedule(intervals), clearInterval: id => intervals.delete(id),
    async fetch(url, options = {}) {
      calls.push({url, method: options.method || 'GET', signal: options.signal, body: options.body});
      const path = url.split('?')[0];
      const data = await answer(path, options) ?? ({
        '/api/gpu-cluster/nodes': {nodes: []},
        '/api/cli-agents/status': {agents: []},
        '/api/cli-agents/jobs': {status: 'ok', jobs: [], active_count: 0},
        '/api/research-projects': {projects: []},
        '/api/harness/presets': {presets: []},
        '/api/superagent/overview': {status: 'ok'},
        '/api/superagent/tasks': {status: 'ok', tasks: []},
        '/api/superagent/approvals': {status: 'ok', approvals: []},
        [manuscriptPath]: {manuscripts: [manuscript]},
        [manuscriptPath + '/paper-1']: {manuscript},
        [manuscriptPath + '/paper-1/export']: {mode: 'safe', revision: 1, main_tex: '\\section{Abstract}', references_bib: ''},
      })[path] ?? {status: 'ok'};
      return {ok: true, status: 200, headers: {get: () => '"rev"'}, json: async () => structuredClone(data)};
    },
  });
  for (const button of document.querySelectorAll('.shell-studio-btn')) {
    button.onclick = vm.runInContext('(function () {' + button.onclick + '})', context);
    button.addEventListener('click', () => button.onclick());
  }
  for (const [name, source] of sources) {
    if (!withActivity && name === 'chat') continue;
    if (autoSidebarBadges && ['gpu-cluster', 'superagent-console'].includes(name)) document.readyState = 'interactive';
    vm.runInContext(source, context, {filename: name + '.js'});
    document.readyState = 'loading';
  }
  if (withActivity) window.setActivity('home');
  const drawer = window.CopilotDrawer;
  drawer.mount();
  const open = ({api}, options) => {
    const studio = window[api];
    return api === 'WorkspaceHarness' ? studio.openStudio() : studio.open(options);
  };
  const key = (target, key, options) => target.dispatchEvent(new ShellEvent('keydown', {key, bubbles: true, ...options}));
  const click = id => el(id).emit('click');
  const clickNav = id => el(id).dispatchEvent(new ShellEvent('click', {bubbles: true}));
  return {window, document, el, drawer, open, key, click, clickNav, calls, timeouts, intervals, streams};
}

export {harness, html, settle, studios};
