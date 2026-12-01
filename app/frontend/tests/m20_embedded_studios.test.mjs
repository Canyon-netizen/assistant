import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const html = read('index.html');
const sources = ['chat', 'proactive-client', 'research-shell', 'command-palette', 'copilot-drawer', 'studio-host',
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
].map(([id, title, api, rootId, closeId, ...prompts], i) => ({
  id, title, api, rootId, closeId, prompts, navId: i < 4 ? 'nav-studio-' + id : '',
}));

const manuscriptPath = '/api/paper-studio/manuscripts';
const manuscript = {id: 'paper-1', title: 'Paper', revision: 1, sections: {abstract: 'Original'}, bibtex: ''};
const runningJob = {job_id: 'job-1', agent: 'codex_cli', status: 'running', task: '验证任务'};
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

function harness({embedded = true, answer = () => undefined, withActivity = true} = {}) {
  const stylable = node => {
    node.style.setProperty = (name, value) => { node.style[name] = value; };
    node.style.removeProperty = name => { delete node.style[name]; };
    node.style.getPropertyValue = name => node.style[name] || '';
    node.style.getPropertyPriority = () => '';
    return node;
  };
  const nav = studios.filter(s => s.navId).map(s =>
    html.match(new RegExp('<button[^>]*id="' + s.navId + '"[^>]*>'))[0] + '</button>').join('');
  const document = new Element('document');
  document.innerHTML = `<head></head><body><nav id="activity">
    <button id="act-home" class="activity-btn" data-activity="home">今天</button>
    <button id="act-chat" class="activity-btn" data-activity="chat">科研对话</button>${nav}
    </nav><main id="main"><header id="tabbar">
    <button id="shell-nav-toggle" aria-expanded="false"></button><div class="shell-breadcrumb"><strong id="shell-page-title"></strong></div>
    <div class="tabbar-spacer"></div><button id="btn-new"></button></header>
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

  const calls = [], streams = [], timeouts = new Map(), intervals = new Map();
  const window = new Element('window');
  document.parentNode = window;
  window.navigator = {platform: 'MacIntel', userAgent: 'Macintosh'};
  window.getComputedStyle = node => node.tag === 'dialog' && !node.open ? {display: 'none'} : node.style;
  window.confirm = () => { throw new Error('切换工作台不应阻塞导航'); };
  window.EventSource = class {
    constructor(url) { this.url = url; streams.push(this); }
    addEventListener() {}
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
      calls.push({url, signal: options.signal});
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
  for (const [name, source] of sources) {
    if (!withActivity && name === 'chat') continue;
    vm.runInContext(source, context, {filename: name + '.js'});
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
  return {window, document, el, drawer, open, key, click, calls, timeouts, intervals, streams};
}

function mounted(h, studio) {
  const {rootId, id, title, navId} = studio;
  const root = h.el(rootId);
  const host = h.el('view-studio');
  assert.ok(root, rootId);
  assert.equal(root.tag, 'section');
  assert.deepEqual(host.children, [root]);
  assert.equal(host.classList.contains('hidden'), false);
  assert.equal(root.classList.contains('ra-studio-embedded'), true);
  assert.equal(root.dataset.studioEmbedded, 'true');
  assert.equal(root.dataset.studioId, id);
  assert.equal(root.hasAttribute('open'), false);
  assert.equal(root.hasAttribute('aria-modal'), false);
  assert.equal(root.getAttribute('role'), 'region');
  assert.equal(h.el('shell-page-title').textContent, title);
  assert.equal(h.document.body.dataset.activeView, 'studio:' + id);
  assert.deepEqual({...h.window.StudioHost.current()}, {id, title, navId});
  assert.equal(h.window.StudioHost.isMounted(root), true);
  assert.deepEqual(h.document.querySelectorAll('.activity-btn.active').map(button => button.id), navId ? [navId] : []);
  assert.deepEqual(h.document.querySelectorAll('[aria-current="page"]').map(button => button.id), navId ? [navId] : []);
  return root;
}

function restored(h, view) {
  assert.equal(h.document.body.dataset.activeView, view);
  assert.equal(h.el('view-studio').classList.contains('hidden'), true);
  assert.equal(h.el('view-studio').children.length, 0);
  assert.equal(h.window.StudioHost.current(), null);
  assert.deepEqual(h.document.querySelectorAll('.shell-studio-btn.active'), []);
}

test('入口页在 main 内声明工作台面板并按顺序加载宿主', () => {
  const main = html.match(/<main id="main">([\s\S]*?)<\/main>/)?.[1];
  assert.match(main, /<section id="view-studio" class="view-panel hidden" data-view-panel="studio" aria-label="专业工作台"><\/section>/);
  assert.match(html, /copilot-drawer\.js" defer><\/script>\s*<script src="\/static\/js\/studio-host\.js" defer><\/script>\s*<script src="\/static\/js\/code-workbench\.js" defer>/);
});

for (const studio of studios) {
  test(studio.title + '嵌入主画布，快捷键、重复打开和关闭均可用', async () => {
    const h = harness();
    h.document.body.classList.add('shell-nav-open');
    h.el('shell-nav-toggle').setAttribute('aria-expanded', 'true');
    await h.open(studio);
    const root = mounted(h, studio);
    assert.equal(h.el('view-home').classList.contains('hidden'), true);
    assert.equal(h.document.body.classList.contains('shell-nav-open'), false);
    assert.equal(h.el('shell-nav-toggle').getAttribute('aria-expanded'), 'false');

    await h.open(studio);
    assert.equal(mounted(h, studio), root);
    await root.emit('click', {clientX: -1, clientY: -1});
    h.key(root, 'Escape');
    assert.equal(mounted(h, studio), root);

    h.key(root, 'l', {metaKey: true});
    assert.equal(h.drawer.isOpen(), true);
    assert.equal(h.el('messages').parentNode.id, 'copilot-chat-slot');
    assert.equal(h.el('messages').classList.contains('hidden'), false);
    assert.equal(h.el('copilot-context-badge').textContent, '当前视图：' + studio.title);
    assert.deepEqual(h.el('copilot-quick-prompts').children.map(button => button.textContent), studio.prompts);
    h.key(h.el('input'), 'k', {metaKey: true});
    assert.equal(h.window.CommandPalette.isOpen(), true);
    assert.equal(h.drawer.isOpen(), true);
    assert.equal(mounted(h, studio), root);
    h.key(h.document.activeElement, 'Escape');
    assert.equal(h.window.CommandPalette.isOpen(), false);

    await h.click(studio.closeId);
    restored(h, 'home');
    assert.equal(h.el('view-home').classList.contains('hidden'), false);
    assert.equal(root.isConnected, false);
  });
}

test('工作台依次切换时取消旧请求、轮询和 SSE，副驾驶同步更新', async () => {
  let finishNodes;
  const nodes = new Promise(resolve => { finishNodes = resolve; });
  const h = harness({answer(path) {
    if (path === '/api/gpu-cluster/nodes') return nodes;
    if (path === '/api/cli-agents/jobs') return {status: 'ok', jobs: [runningJob], active_count: 1};
  }});
  const [gpu, paper, , code, superagent] = studios;
  const pending = h.open(gpu, {initialTab: 'logs'});
  const gpuRoot = mounted(h, gpu);
  assert.equal(h.el('gpu-tab-logs').getAttribute('aria-selected'), 'true');
  h.open(gpu, {initialTab: 'preflight'});
  assert.equal(h.el('gpu-tab-preflight').getAttribute('aria-selected'), 'true');
  assert.equal(mounted(h, gpu), gpuRoot);
  const nodeRequest = h.calls.find(call => call.url === '/api/gpu-cluster/nodes');
  assert.equal(nodeRequest.signal.aborted, false);
  h.drawer.open();

  await h.open(paper);
  const paperRoot = mounted(h, paper);
  assert.equal(nodeRequest.signal.aborted, true);
  assert.equal(h.el(gpu.rootId), null);
  assert.equal(h.window.GpuClusterPanel.isOpen(), false);
  assert.equal(h.el('copilot-context-badge').textContent, '当前视图：论文精修');
  finishNodes({nodes: []});
  await pending;
  assert.equal(gpuRoot.isConnected, false);

  await h.open(superagent);
  assert.equal(h.window.PaperStudio.isOpen(), false);
  assert.equal(paperRoot.isConnected, false);
  assert.equal(h.window.SuperAgentConsole.getState().open, true);
  assert.deepEqual([...h.intervals.values()].map(timer => timer.delay), [5000]);
  mounted(h, superagent);

  await h.open(code);
  mounted(h, code);
  assert.equal(h.el(superagent.rootId), null);
  assert.equal(h.window.SuperAgentConsole.getState().open, false);
  assert.equal(h.intervals.size, 0);
  const job = h.el('cw-jobs').querySelector('[data-cw-job="job-1"]');
  assert.ok(job, '代码工作台嵌入时仍应渲染已加载的任务');
  await job.emit('click');
  assert.equal(h.streams.length, 1);
  assert.equal(Boolean(h.streams[0].closed), false);

  h.window.setActivity('chat');
  restored(h, 'chat');
  assert.equal(h.streams[0].closed, true);
  assert.equal([...h.timeouts.values()].some(timer => timer.delay === 2500), false);
  assert.equal(h.window.CodeWorkbench.isOpen(), false);
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(h.document.querySelectorAll('#ra-studio-host-styles').length, 1);
});

test('导航去首页立即清理领域工作台的请求，关闭按钮可返回聊天和主动面板', async () => {
  let resolvePresets;
  const presets = new Promise(resolve => { resolvePresets = resolve; });
  const h = harness({answer: path => path === '/api/harness/presets' ? presets : undefined});
  h.window.setActivity('chat');
  const pending = h.open(studios[6]);
  assert.equal(h.window.WorkspaceHarness.getState().studioOpen, true);
  const request = h.calls.find(call => call.url === '/api/harness/presets');
  h.window.setActivity('home');
  restored(h, 'home');
  assert.equal(request.signal.aborted, true);
  assert.equal(h.window.WorkspaceHarness.getState().studioOpen, false);
  resolvePresets({presets: []});
  await pending;

  h.window.setActivity('chat');
  await h.open(studios[1]);
  await h.click(studios[1].closeId);
  restored(h, 'chat');
  assert.equal(h.el('composer').classList.contains('hidden'), false);

  for (const [view, tab] of [['discovery', 'papers'], ['reports', 'daily'], ['tasks', 'tasks']]) {
    h.window.ResearchShell.open(view);
    await h.open(studios[7]);
    await h.click(studios[7].closeId);
    restored(h, view);
    assert.equal(h.el('view-proactive').classList.contains('hidden'), false);
    assert.equal(h.window.ProactiveClient.activeTab, tab);
  }
});

test('论文导出使用原生子模态，Escape 只关预览', async () => {
  const h = harness();
  h.open(studios[1]);
  await settle();
  const paper = mounted(h, studios[1]);
  await h.click('ps-export');
  const preview = h.el('ps-export-modal');
  assert.equal(paper.contains(preview), true);
  assert.equal(preview.tag, 'dialog');
  assert.equal(preview.shown, 1);
  assert.equal(preview.open, true);
  h.key(h.el('ps-export-close'), 'k', {metaKey: true});
  assert.equal(h.window.CommandPalette.isOpen(), false);
  h.key(h.el('ps-export-close'), 'Escape');
  assert.equal(preview.open, false);
  assert.equal(mounted(h, studios[1]), paper);
});

test('论文配图的 LaTeX 回填恢复原章节和未保存的文字', async () => {
  const figureApi = '/api/paper-studio/figures';
  const snippet = '\\includegraphics{figure.pdf}';
  const h = harness({answer(path) {
    if (path === figureApi + '/advise') return {
      profile: {row_count: 2, column_count: 2, columns: {x: {value_kind: 'number'}, y: {value_kind: 'number'}}},
      recommended_columns: {x_col: 'x', y_col: 'y'}, recommended_chart: 'line_band',
    };
    if (path === figureApi + '/render') return {
      svg: '<svg xmlns="http://www.w3.org/2000/svg"></svg>', latex_snippet: snippet, figure_id: 'sample',
      download_urls: Object.fromEntries(['pdf', 'svg', 'py'].map(ext => [ext, figureApi + '/sample.' + ext])),
    };
  }});
  h.open(studios[1]);
  await settle();
  const editor = h.el('ps-editor');
  editor.value = 'My unsaved abstract';
  await editor.emit('input');
  await h.click('ps-open-figure-studio');
  mounted(h, studios[2]);
  assert.equal(h.window.PaperStudio.isOpen(), false);
  h.el('pfs-data').value = 'x,y\n1,2\n2,4';
  await h.click('pfs-advise');
  await h.click('pfs-render');
  assert.equal(h.el('pfs-latex').value, snippet);
  await h.click('pfs-insert');
  await settle();
  mounted(h, studios[1]);
  assert.equal(h.el('ps-editor').value, 'My unsaved abstract\n\n' + snippet);
  assert.equal(h.el('ps-save').disabled, false);
});

test('领域工作台在主画布中预览，离开后清理临时外观', async () => {
  const h = harness();
  await h.open(studios[6]);
  const root = mounted(h, studios[6]);
  const version = {version_id: 'preview', title: '领域模板',
    spec: {visual: {copilot_default_open: true}, nav_overrides: []}};
  assert.equal(h.window.WorkspaceHarness.previewVersionData(version), true);
  assert.equal(h.drawer.isOpen(), true);
  assert.equal(mounted(h, studios[6]), root);
  assert.equal(h.el('wh-cockpit').parentNode.id, 'wh-studio-preview');
  assert.equal(root.hasAttribute('open'), false);
  assert.equal(h.window.WorkspaceHarness.cancelPreview(), true);
  assert.equal(h.el('wh-preview-banner'), null);
  assert.equal(h.drawer.isOpen(), false);
  assert.equal(mounted(h, studios[6]), root);

  h.window.WorkspaceHarness.previewVersionData(version);
  h.window.setActivity('home');
  restored(h, 'home');
  assert.equal(h.window.WorkspaceHarness.getState().isPreviewing, false);
  assert.equal(h.el('wh-preview-banner'), null);
});

test('没有 Chat 路由或 replaceChildren 的夹具也能嵌入并恢复', async () => {
  const h = harness({withActivity: false});
  h.el('view-studio').replaceChildren = undefined;
  h.el('view-studio').appendChild(h.document.createElement('p'));
  await h.open(studios[0]);
  mounted(h, studios[0]);
  assert.equal(h.el('view-home').classList.contains('hidden'), true);
  h.window.StudioHost.closeActive();
  restored(h, 'home');
  assert.equal(h.window.GpuClusterPanel.isOpen(), false);
  assert.equal(h.el('shell-page-title').textContent, '今天');
});

test('缺少主画布时所有工作台仍调用原生 showModal', async () => {
  const h = harness({embedded: false});
  assert.equal(h.window.StudioHost.canEmbed(), false);
  for (const studio of studios) {
    await h.open(studio);
    const root = h.el(studio.rootId);
    assert.ok(root, studio.rootId);
    assert.equal(root.tag, 'dialog');
    assert.equal(root.shown, 1);
    assert.equal(root.open, true);
    assert.equal(root.parentNode, h.document.body);
    assert.equal(h.window.StudioHost.current(), null);
    await h.click(studio.closeId);
    assert.equal(root.isConnected, false);
  }
  assert.equal(h.el('ra-studio-host-styles'), null);
});
