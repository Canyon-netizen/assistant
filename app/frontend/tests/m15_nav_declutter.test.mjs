import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const html = read('../index.html');
const sidebar = html.match(/<aside id="activity"[^>]*>[\s\S]*?<\/aside>/)[0];
const API = '/api/gpu-cluster';
const GET_NODES = ['GET', API + '/nodes'];
const node = (alias, banned = false) => ({alias, banned, label: '', ban_reason: '', notes: '', default_log_path: '', role_hint: ''});
const reply = (data, ok = true) => ({ok, headers: new Headers({ETag: '"nodes"'}), json: async () => structuredClone(data)});
const settle = () => new Promise(resolve => setImmediate(resolve));
const button = (id, source = sidebar) => source.match(new RegExp(`<button\\b[^>]*id="${id}"[^>]*>[\\s\\S]*?</button>`))?.[0];
const expandSvg = source => source.replace(/<(rect|path|circle)([^>]+)\/>/g, '<$1$2></$1>');

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

function overviewReply(results, warned = []) {
  return reply({nodes: results.map(([alias, status]) => ({node_alias: alias, status, owner_complete: true,
    free_gpus: [], gpus: [], own_gpu_uuids: [], own_pids: [], zero_util_alerts: []})),
  summary: {all_registered_nodes_probed: true, owner_complete: true, banned_nodes: 0,
    zero_util_alerts: warned.map(node_alias => ({node_alias, message: '空转'}))}});
}

Object.defineProperties(Element.prototype, {
  firstChild: {get() { return this.children[0] ?? null; }},
  nextSibling: {get() {
    const siblings = this.parentNode?.children;
    return siblings?.[siblings.indexOf(this) + 1] ?? null;
  }},
  isConnected: {get() { return this.tag === 'document' || !!this.parentNode?.isConnected; }},
});
Element.prototype.insertBefore = function (child, before) {
  if (!before) return this.appendChild(child);
  assert.equal(before.parentNode, this);
  child.remove();
  this.children.splice(this.children.indexOf(before), 0, child);
  child.parentNode = this;
  return child;
};
Element.prototype.contains = function (child) { return child === this || walk(this).includes(child); };
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };

function harness({nodes = [], answer, hasTopbar = true, readyState = 'loading', scripts = ['gpu-cluster']} = {}) {
  const document = new Element('document');
  const gpu = expandSvg(button('nav-studio-gpu'));
  const topbar = '<header id="tabbar"><span class="shell-breadcrumb">今天</span>' +
    '<span class="tabbar-spacer"></span><button id="act-chat">科研对话</button></header>';
  document.innerHTML = `<head></head><body>${gpu}${hasTopbar ? topbar : ''}</body>`;
  const find = id => document.querySelector('#' + id);
  document.readyState = readyState;
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.documentElement = {clientWidth: 900};
  document.getElementById = find;
  document.createElement = tag => new Element(tag);
  const window = {addEventListener() {}, navigator: {userAgent: 'Macintosh'}};
  const calls = [];
  const fetch = async (url, init = {}) => {
    const method = init.method ?? 'GET';
    calls.push([method, url]);
    if (answer) return answer(url, method, init.body && JSON.parse(init.body), init);
    if (url === API + '/nodes' && method === 'GET') return reply({nodes});
    if (url === '/api/cli-agents/status') return reply({agents: []});
    if (url === '/api/chat/status') return reply({model: '本地模型'});
    if (url === '/api/runtime/budget/status') return reply({});
    throw new Error(`意外请求 ${method} ${url}`);
  };
  const context = vm.createContext({window, document, fetch, AbortController, setTimeout, clearTimeout});
  for (const name of scripts) vm.runInContext(read(`../js/${name}.js`), context);
  const gpuPill = () => find('shell-gpu-pill');
  const badges = () => [gpuPill().querySelector('.shell-gpu-badge'), find('nav-gpu-badge')];
  const sideEntry = find('nav-studio-gpu');
  const openSideEntry = vm.runInContext(`(function () { return ${sideEntry.onclick}; })`, context);
  sideEntry.addEventListener('click', openSideEntry.bind(sideEntry));
  const tab = name => find('gpu-tab-' + name);
  return {document, window, find, calls, gpuPill, badges, sideEntry, tab, panel: window.GpuClusterPanel,
    ready: () => document.emit('DOMContentLoaded')};
}

// 学科模板会保留真实的文本子节点、属性和内联样式，供恢复默认布局使用。
const originalSetAttribute = Element.prototype.setAttribute;
Object.defineProperties(Element.prototype, {
  tagName: {get() { return this.tag.toUpperCase(); }},
  childNodes: {get() {
    if (this.tag !== '#text' && this._text) {
      const text = new Element('#text');
      text.nodeType = 3;
      text.textContent = this._text;
      text.parentNode = this;
      this.children.unshift(text);
      this._text = '';
    }
    return this.children;
  }},
});
Element.prototype.setAttribute = function (name, value) {
  (this.attributes ??= new Map()).set(name, String(value));
  originalSetAttribute.call(this, name, String(value));
};
Element.prototype.getAttribute = function (name) {
  if (name === 'hidden') return this.hidden ? '' : null;
  if (name === 'style' && Object.keys(this.style).length) return 'style';
  return this.attributes?.get(name) ?? null;
};
Element.prototype.hasAttribute = function (name) { return this.getAttribute(name) !== null; };
Element.prototype.removeAttribute = function (name) {
  this.attributes?.delete(name);
  if (name === 'hidden') this.hidden = false;
};
Element.prototype.replaceChildren = function (...children) {
  this.textContent = '';
  for (const child of children) this.appendChild(child);
};

function workspaceHarness() {
  const document = new Element('document');
  document.innerHTML = `<html><head></head><body>${expandSvg(sidebar)}</body></html>`;
  document.readyState = 'loading';
  document.documentElement = document.querySelector('html');
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.createElement = tag => new Element(tag);
  document.createTextNode = text => Object.assign(new Element('#text'), {nodeType: 3, textContent: text});
  const find = document.getElementById = id => document.querySelector('#' + id);
  const nav = find('activity');
  for (const entry of nav.querySelectorAll('button')) {
    Object.defineProperties(entry.style, {
      getPropertyValue: {value: name => entry.style[name] ?? ''},
      getPropertyPriority: {value: name => entry.style[name + 'Priority'] ?? ''},
      setProperty: {value(name, value, priority = '') {
        if (value === '') {
          delete entry.style[name];
          delete entry.style[name + 'Priority'];
        } else {
          entry.style[name] = String(value);
          entry.style[name + 'Priority'] = priority;
        }
      }},
    });
  }
  const window = {};
  vm.runInNewContext(read('../js/workspace-harness.js'), {window, document});
  const api = window.WorkspaceHarness;
  const apply = nav_overrides => assert.equal(api.applyVersionData({version_id: 'template', spec: {nav_overrides}}), true);
  return {nav, find, apply, restore: api.restoreFactory};
}

function cssProperty(css, selector, property) {
  const rule = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].find(([, name]) => name.trim() === selector);
  return rule?.[2].match(new RegExp(`(?:^|;)\\s*${property}:\\s*([^;]+)`))?.[1].trim();
}

async function addGpuNode(h, alias) {
  const modal = h.find('ra-gpu-cluster-modal');
  await modal.querySelectorAll('[data-action]').find(el => el.dataset.action === 'add').emit('click');
  h.find('gpu-alias').value = alias;
  await h.find('gpu-alias').emit('input');
}

test('侧栏科研流程分组、四个工作台入口及工具栏保留既有导航契约', () => {
  assert.match(sidebar, /<div class="shell-nav-label">产品<\/div>\s*<div class="shell-nav-sublabel">文献与知识<\/div>\s*<button[^>]*id="act-projects"/);
  assert.match(sidebar, /<div class="shell-nav-sublabel">构思与执行<\/div>\s*<button[^>]*id="act-ideas"/);
  assert.equal([...sidebar.matchAll(/class="activity-btn shell-product"/g)].length, 9);
  const studios = sidebar.slice(sidebar.indexOf('id="act-tasks"'), sidebar.indexOf('class="activity-spacer"'));
  assert.match(studios, /class="shell-nav-label shell-nav-label--studios">专业工作台/);
  assert.deepEqual([...studios.matchAll(/class="activity-btn shell-studio-btn" id="([^"]+)"/g)].map(m => m[1]),
    ['nav-studio-gpu', 'nav-studio-paper', 'nav-studio-figure', 'nav-studio-code']);
  for (const [id, panel] of [['gpu', 'GpuClusterPanel'], ['paper', 'PaperStudio'], ['figure', 'PaperFigureStudio'], ['code', 'CodeWorkbench']]) {
    const markup = button('nav-studio-' + id, studios);
    assert.ok(markup.includes(`data-studio-view="${id}"`));
    assert.ok(!markup.includes('aria-haspopup="dialog"'));
    const open = markup.match(/onclick="([^"]+)"/)[1];
    const trigger = {};
    const calls = [];
    const window = {[panel]: {open: options => calls.push({...options})}};
    vm.runInNewContext(`(function () { ${open}; }).call(trigger)`, {window, trigger});
    assert.deepEqual(calls, [id === 'gpu' ? {trigger, initialTab: 'auto'} : {trigger}]);
  }
  const dock = sidebar.match(/<div class="shell-utility-dock" role="group" aria-label="工具">[\s\S]*?<\/div>/)[0];
  assert.ok(sidebar.indexOf(dock) > sidebar.indexOf('class="activity-spacer"'));
  assert.ok(sidebar.indexOf(dock) < sidebar.indexOf('class="shell-account"'));
  assert.deepEqual([...dock.matchAll(/id="([^"]+)"[^>]*title="([^"]+)"[^>]*aria-label="\2"/g)].map(m => m[1]),
    ['btn-monitor-side', 'act-skills', 'btn-theme', 'btn-settings']);
  const css = read('../css/cursor-overhaul.css');
  assert.match(css, /#activity \.shell-product small\s*{\s*display:\s*none/);
  assert.match(css, /\.shell-utility-dock\s*{[^}]*grid-template-columns:\s*repeat\(4, 1fr\)/);
});

test('副驾驶与新建对话同一视觉顺序，沿用 DOM 的键盘顺序', () => {
  const css = read('../css/cursor-overhaul.css');
  const orderedRules = [...css.matchAll(/([^{}]+)\{[^{}]*\border:\s*(\d+)[^{}]*\}/g)];
  const order = id => orderedRules.filter(([, selector]) => new RegExp(`#${id}\\b`).test(selector)).at(-1)?.[2];
  assert.notEqual(order('btn-new'), undefined);
  assert.equal(order('shell-copilot-toggle'), order('btn-new'));
  assert.equal(order('act-history'), order('btn-new'));
});

test('学科模板可折叠和重命名工具坞入口，标题与无障碍名称随模板恢复', async () => {
  const h = workspaceHarness();
  const dock = h.nav.querySelector('.shell-utility-dock');
  const entries = [h.find('btn-monitor-side'), h.find('act-skills')];
  assert.ok(entries.every(entry => entry.parentNode === dock));
  function labels() {
    return entries.map(entry => [entry.querySelector('span').textContent,
      entry.getAttribute('title'), entry.getAttribute('aria-label')]);
  }
  const defaults = labels();
  h.apply([{id: 'btn-monitor-side', label: '实验监控', hidden: true}, {id: 'act-skills', label: '实验工具', hidden: true}]);
  assert.deepEqual(labels(), [['实验监控', '实验监控', '实验监控'], ['实验工具', '实验工具', '实验工具']]);
  assert.deepEqual(entries.map(entry => [entry.hidden, entry.style.display]), [[true, 'none'], [true, 'none']]);
  const toggle = h.nav.querySelector('.wh-collapsed-toggle');
  assert.equal(toggle.getAttribute('aria-controls'), 'btn-monitor-side act-skills');
  await toggle.emit('click');
  assert.deepEqual(entries.map(entry => [entry.hidden, entry.style.display]), [[false, undefined], [false, undefined]]);
  await toggle.emit('click');
  assert.ok(entries.every(entry => entry.hidden));
  assert.equal(h.restore(), true);
  assert.ok(entries.every(entry => !entry.hidden && entry.style.display === undefined));
  assert.deepEqual(labels(), defaults);
});

test('学科模板重排产品区时工作台成组跟随，恢复默认后静态小标题按原序显示', () => {
  const h = workspaceHarness();
  const productButtons = [h.find('act-home'), ...h.nav.querySelectorAll('.shell-product')];
  const studios = h.nav.querySelectorAll('.shell-studio-btn');
  const sublabels = h.nav.querySelectorAll('.shell-nav-sublabel');
  const originalOrder = h.nav.children.slice();
  h.apply([{id: 'act-home', order: 100}, {id: 'act-tasks', order: 0}]);
  const runtime = h.find('wh-runtime-style').textContent;
  const order = selector => Number(cssProperty(runtime, '#activity > ' + selector, 'order'));
  const products = productButtons.map(item => Number(item.style.order ?? order('#' + item.id)));
  const primaryTitle = order('.shell-nav-label:not(.shell-nav-label--studios)');
  const studiosTitle = order('.shell-nav-label--studios');
  const studiosButtons = order('.shell-studio-btn');
  assert.equal(Math.max(...products), 100);
  assert.ok(primaryTitle < Math.min(...products));
  assert.equal(cssProperty(runtime, '#activity > .shell-nav-label', 'order'), undefined);
  assert.ok(Math.max(...products) < studiosTitle && studiosTitle < studiosButtons);
  assert.ok(studiosButtons < order('.activity-spacer') && order('.activity-spacer') < order('.shell-utility-dock'));
  assert.ok(order('.shell-utility-dock') < order('.shell-account'));
  assert.equal(cssProperty(runtime, '#activity > .shell-nav-sublabel', 'display'), 'none');
  assert.equal(h.restore(), true);
  assert.equal(h.find('wh-runtime-style'), null);
  assert.deepEqual(h.nav.children, originalOrder);
  assert.ok([...productButtons, ...studios, ...sublabels].every(item => !item.hidden && item.style.order === undefined));
  assert.deepEqual(sublabels.map(item => item.nextSibling.id), ['act-projects', 'act-ideas']);
  assert.deepEqual(h.nav.children.slice(h.nav.children.indexOf(h.nav.querySelector('.shell-nav-label--studios')) + 1,
    h.nav.children.indexOf(h.nav.querySelector('.activity-spacer'))), studios);
});

test('GPU 顶栏只挂载一次，首屏只读取登记，保留命令入口和空白的相邻关系', async () => {
  assert.match(html, /id="shell-page-title"[^>]*>[^<]+<\/strong><\/span><span class="tabbar-spacer">/);
  const h = harness({nodes: [node('a'), node('b'), node('c', true)],
    scripts: ['agent-hub', 'budget-relay', 'command-palette', 'gpu-cluster']});
  assert.equal(h.gpuPill(), null);
  await h.ready();
  await settle();
  const gpuCalls = () => h.calls.filter(([, url]) => url.startsWith(API));
  const spacer = h.document.querySelector('.tabbar-spacer');
  assert.equal(h.find('shell-cmdk-trigger').nextSibling, spacer);
  assert.equal(spacer.nextSibling, h.gpuPill());
  assert.equal(h.gpuPill().nextSibling, h.find('shell-runtime-pill'));
  assert.equal(h.find('shell-runtime-pill').nextSibling, h.find('shell-budget-pill'));
  assert.equal(h.find('shell-budget-pill').nextSibling, h.find('act-chat'));
  assert.equal(h.gpuPill()['aria-haspopup'], 'dialog');
  assert.equal(h.panel.mountTopbar(), h.gpuPill());
  assert.deepEqual(gpuCalls(), [GET_NODES]);
  assert.deepEqual(h.badges().map(badge => [badge.hidden, badge.textContent]), [[false, '3'], [false, '3']]);
  await h.gpuPill().emit('click');
  assert.equal(h.tab('overview')['aria-selected'], 'true');
  assert.deepEqual(gpuCalls(), [GET_NODES, GET_NODES]);
  h.panel.close();
  assert.equal(h.document.activeElement?.id, h.gpuPill().id);
});

test('直达 GPU 按可用节点落页，旧调用仍打开节点页并还原焦点', async () => {
  for (const [nodes, tab] of [[[], 'nodes'], [[node('b', true)], 'nodes'], [[node('a')], 'overview']]) {
    const h = harness({nodes, readyState: 'complete'});
    await h.sideEntry.emit('click');
    assert.equal(h.tab(tab)['aria-selected'], 'true');
    assert.deepEqual(h.calls, [GET_NODES, GET_NODES]);
    h.panel.close();
    assert.equal(h.document.activeElement?.id, h.sideEntry.id);
    await h.panel.open(h.sideEntry);
    assert.equal(h.tab('nodes')['aria-selected'], 'true');
    h.panel.close();
    assert.equal(h.document.activeElement?.id, h.sideEntry.id);
  }
  const h = harness({hasTopbar: false, readyState: 'complete'});
  assert.equal(h.panel.mountTopbar(), null);
  assert.deepEqual(h.calls, []);
});

test('保存与实际总览结果同步双徽标，迟到的首屏读取无法覆盖已保存登记', async () => {
  let nodes = [node('a')];
  let finishStartup;
  const startup = new Promise(resolve => { finishStartup = resolve; });
  let first = true;
  let warning = true;
  const h = harness({readyState: 'interactive', answer(url, method, body) {
    if (url === API + '/nodes' && first) { first = false; return startup; }
    if (url === API + '/nodes' && method === 'GET') return reply({nodes});
    if (url === API + '/nodes' && method === 'PUT') { nodes = body.nodes; return reply({nodes}); }
    assert.equal(url, API + '/cluster-overview');
    assert.equal(method, 'POST');
    assert.deepEqual(body.aliases, ['a', 'b']);
    return overviewReply(nodes.map(({alias}) => [alias, 'ok']), warning ? ['a'] : []);
  }});
  await h.gpuPill().emit('click');
  await h.tab('nodes').emit('click');
  await addGpuNode(h, 'b');
  await h.find('gpu-node-form').emit('submit');
  assert.deepEqual(h.calls, [GET_NODES, GET_NODES, ['PUT', API + '/nodes']]);
  finishStartup(reply({nodes: []}));
  await settle();
  assert.deepEqual(h.badges().map(badge => badge.textContent), ['2', '2']);
  await h.tab('overview').emit('click');
  await h.find('gpu-overview-select-all').emit('click');
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.calls.at(-1), ['POST', API + '/cluster-overview']);
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  for (const entry of [h.gpuPill(), h.sideEntry]) assert.match(entry['aria-label'], /已登记 2 个节点.*空转封号告警/);
  h.panel.close();
  await h.sideEntry.emit('click');
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  warning = false;
  await h.find('gpu-overview-select-all').emit('click');
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.badges().map(badge => [badge.dataset.alert, badge.textContent]), [['false', '2'], ['false', '2']]);
  h.panel.close();
});

test('迟到的单节点探查无法覆盖同一个节点更新的总览告警', async () => {
  const single = deferred();
  const h = harness({readyState: 'complete', answer(url) {
    if (url === API + '/nodes') return reply({nodes: [node('Node-A')]});
    if (url === API + '/nodes/Node-A/probe') return single.promise;
    assert.equal(url, API + '/cluster-overview');
    return overviewReply([['node-a', 'ok']], ['node-a']);
  }});
  await h.panel.open(h.sideEntry);
  const pending = h.find('gpu-probe').emit('click');
  assert.deepEqual(h.calls.at(-1), ['POST', API + '/nodes/Node-A/probe']);
  await h.tab('overview').emit('click');
  await h.find('gpu-overview-select-all').emit('click');
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.calls.at(-1), ['POST', API + '/cluster-overview']);
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  single.resolve(reply({gpus: [], apps: [], half_quota_limit: 0, free_gpus: [], zero_util_alerts: []}));
  await pending;
  assert.match(h.find('gpu-probe-output').textContent, /0 张 GPU/);
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  h.panel.close();
});

test('关闭 GPU 面板后，已提交的保存继续落盘并同步徽标，焦点和关闭的面板不受回执影响', async () => {
  const write = deferred();
  let nodes = [node('a')];
  let savedNodes, signal;
  const h = harness({readyState: 'complete', answer(url, method, body, init) {
    if (url === API + '/nodes' && method === 'GET') return reply({nodes});
    if (url === API + '/cluster-overview') return overviewReply([['a', 'ok']], ['a']);
    assert.deepEqual([method, url], ['PUT', API + '/nodes']);
    savedNodes = body.nodes;
    signal = init.signal;
    return write.promise;
  }});
  await h.gpuPill().emit('click');
  await h.find('gpu-overview-select-all').emit('click');
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  await h.tab('nodes').emit('click');
  h.find('gpu-banned').checked = true;
  await h.find('gpu-banned').emit('change');
  await addGpuNode(h, 'b');
  const pending = h.find('gpu-node-form').emit('submit');
  assert.deepEqual(savedNodes, [node('a', true), node('b')]);
  const modal = h.find('ra-gpu-cluster-modal');
  h.panel.close();
  assert.equal(signal.aborted, false);
  assert.equal(h.find('ra-gpu-cluster-modal'), null);
  let queries = 0;
  modal.querySelector = () => { queries++; throw new Error('关闭的面板被访问'); };
  h.sideEntry.focus();
  nodes = savedNodes;
  write.resolve(reply({nodes}));
  await pending;
  assert.deepEqual(h.badges().map(badge => [badge.dataset.alert, badge.textContent]), [['false', '2'], ['false', '2']]);
  assert.equal(queries, 0);
  assert.equal(h.document.activeElement?.id, h.sideEntry.id);
});

test('保存尚未完成时重开 GPU 面板，等写入完成后再读取节点', async () => {
  const write = deferred();
  let nodes = [node('a')];
  const h = harness({readyState: 'complete', answer(url, method, body) {
    assert.equal(url, API + '/nodes');
    if (method === 'GET') return reply({nodes});
    assert.equal(method, 'PUT');
    return write.promise.then(() => {
      nodes = body.nodes;
      return reply({nodes});
    });
  }});
  await h.panel.open(h.sideEntry);
  await addGpuNode(h, 'b');
  const pending = h.find('gpu-node-form').emit('submit');
  h.panel.close();
  const reopened = h.gpuPill().emit('click');
  assert.deepEqual(h.calls, [GET_NODES, GET_NODES, ['PUT', API + '/nodes']]);
  write.resolve();
  await Promise.all([pending, reopened]);
  assert.deepEqual(h.calls.at(-1), GET_NODES);
  assert.deepEqual(h.badges().map(badge => badge.textContent), ['2', '2']);
  assert.match(h.find('gpu-overview-choices').textContent, /b/);
  h.panel.close();
});

test('总览发现其他窗口已删除节点时立即清告警，仅用一次本地读取更新登记数', async () => {
  const refresh = deferred();
  let deleted = false;
  const h = harness({readyState: 'complete', answer(url) {
    if (url === API + '/nodes') return deleted ? refresh.promise : reply({nodes: [node('a'), node('b')]});
    assert.equal(url, API + '/cluster-overview');
    return deleted ? overviewReply([['a', 'unregistered'], ['b', 'ok']])
      : overviewReply([['a', 'ok'], ['b', 'ok']], ['a']);
  }});
  await h.gpuPill().emit('click');
  await h.find('gpu-overview-select-all').emit('click');
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.badges().map(badge => badge.dataset.alert), ['true', 'true']);
  deleted = true;
  await h.find('gpu-overview-probe').emit('click');
  assert.deepEqual(h.calls, [GET_NODES, GET_NODES,
    ['POST', API + '/cluster-overview'], ['POST', API + '/cluster-overview'], GET_NODES]);
  assert.deepEqual(h.badges().map(badge => [badge.dataset.alert, badge.textContent]), [['false', '2'], ['false', '2']]);
  refresh.resolve(reply({nodes: [node('b')]}));
  await settle();
  assert.deepEqual(h.badges().map(badge => badge.textContent), ['1', '1']);
  assert.match(h.find('gpu-overview-output').textContent, /未登记/);
  h.panel.close();
});

test('运行态浮层保留 11 个入口和引擎切换，刷新保留折叠状态与焦点', async () => {
  const h = harness({scripts: ['agent-hub'], answer: async url => reply(url === '/api/cli-agents/status'
    ? {agents: [{provider: 'codex_cli', installed: true}]} : {model: '本地模型'})});
  await h.ready();
  const pill = h.find('shell-runtime-pill');
  const popover = h.find('agent-hub-runtime-popover');
  await pill.emit('click');
  const groups = popover.querySelectorAll('.ah-group');
  assert.deepEqual(groups.map(group => [group.tag, group.children[0].textContent]), [
    ['section', '核心工作台'], ['details', '智能体与多方案'], ['details', '配额与外观'],
  ]);
  const actions = group => group.querySelectorAll('[data-ah-open]').map(item => item.dataset.ahOpen);
  assert.deepEqual(groups.map(actions), [
    ['gpu-cluster', 'paper-studio', 'paper-figure', 'code-workbench'],
    ['studio', 'multi-option', 'workspace-harness', 'superagent'],
    ['budget-relay', 'token-efficiency', 'analytics', 'appearance'],
  ]);
  assert.equal(actions(popover).length, 12);
  assert.equal(popover.querySelectorAll('[data-ah-activate]').length, 1);
  assert.equal(groups[1].open, true);
  assert.equal(groups[2].open, false);
  groups[1].open = false;
  groups[2].open = true;
  const summary = groups[2].children[0];
  summary.focus();
  await h.window.AgentHub.refreshTopbar();
  assert.deepEqual(popover.querySelectorAll('.ah-group').slice(1).map(group => group.open), [false, true]);
  assert.ok(h.document.activeElement === summary);
  let opened = false;
  h.window.Appearance = {openStudio() { opened = true; }};
  await groups[2].querySelectorAll('[data-ah-open]').find(item => item.dataset.ahOpen === 'appearance').emit('click');
  assert.ok(opened);
  assert.ok(popover.hidden);
  assert.equal(h.document.activeElement?.id, pill.id);
});

test('导航相关文件只用 LF，视觉层无高优先级覆盖声明', () => {
  for (const file of ['../index.html', '../css/cursor-overhaul.css', '../js/gpu-cluster.js', '../js/agent-hub.js',
    '../js/workspace-harness.js', './m15_nav_declutter.test.mjs']) {
    assert.doesNotMatch(read(file), /\r/, file);
  }
  assert.doesNotMatch(read('../css/cursor-overhaul.css'), /!important/);
});
