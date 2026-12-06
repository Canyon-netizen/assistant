import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const chatSource = read('js/chat.js');
const page = read('index.html');
const start = page.indexOf('<div id="composer">');
assert.ok(start > 0);
const markup = page.slice(start, page.indexOf('</main>', start)).replace(/<!--[\s\S]*?-->/g, '');
const controls = ['btn-attach', 'btn-mention', 'btn-mode-designer', 'btn-multi-option', 'ccf-only-toggle', 'btn-ultra'];

Element.prototype.contains = function (node) { return node === this || walk(this).includes(node); };
Element.prototype.hasAttribute = function (name) { return this[name] !== undefined && this[name] !== false; };
Element.prototype.removeAttribute = function (name) { this[name] = name === 'hidden' ? false : undefined; };
Element.prototype.removeChild = function (node) { node.remove(); };
Element.prototype.append = function (...children) { children.forEach(child => this.appendChild(child)); };
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};
Element.prototype.before = function (node) { this.parentNode.insertBefore(node, this); };
Object.defineProperty(Element.prototype, 'firstChild', {get() { return this.children[0] || null; }});

function createHarness() {
  const document = new Element('document');
  document.innerHTML = `<body><div id="outside"></div>${markup}</body>`;
  document.body = document.querySelector('body');
  const el = id => document.querySelector('#' + id);
  const calls = [];
  const observations = [];
  function reflectState(node) {
    if (node.tag === 'details') node.open = !!node.open;
    node.classList.contains = name => node.className.trim().split(/\s+/).includes(name);
    node.classList.toggle = (name, force = !node.classList.contains(name)) => {
      node.classList[force ? 'add' : 'remove'](name);
      return force;
    };
    const watch = (target, attribute, callback) => {
      let previous = target[attribute];
      Object.defineProperty(target, attribute, {get: () => previous, set(value) {
        if (value === previous) return;
        previous = value;
        for (const {root, options, listener} of observations) {
          if (options.attributeFilter.includes(callback) && (root === node || (options.subtree && root.contains(node)))) {
            queueMicrotask(listener);
          }
        }
      }});
    };
    watch(node, 'className', 'class');
    watch(node.dataset, 'on', 'data-on');
    return node;
  }
  walk(document).forEach(reflectState);
  document.createElement = tag => reflectState(new Element(tag));
  document.getElementById = el;
  class MutationObserver {
    constructor(listener) { this.listener = listener; }
    observe(root, options) { observations.push({root, options, listener: this.listener}); }
  }

  const context = vm.createContext({
    document, MutationObserver, AbortController, Event, setTimeout, clearTimeout, setInterval() {}, console,
    addEventListener() {},
    fetch: async url => {
      calls.push(url);
      const data = url === '/api/academic-plugins/catalog'
        ? {status: 'ok', groups: [{title: '文献', plugins: [{label: '引用核查', example_cmd: '/citation_check 示例'}]}]}
        : {provider: 'anthropic', web_search_enabled: false};
      return {ok: true, json: async () => data};
    },
  });
  context.window = context;
  function dispatch(target, type, extras = {}) {
    if (target.disabled && type === 'click') return;
    const path = [];
    for (let node = target; node; node = node.parentNode) path.push(node);
    const event = {target, defaultPrevented: false, stopped: false, ...extras,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }};
    const pending = [];
    for (const node of [...path].reverse()) {
      for (const listener of node.events['capture:' + type] || []) pending.push(listener(event));
      if (event.stopped) return Promise.all(pending);
    }
    for (const node of path) {
      if (node === target && type === 'click' && node.onclick) {
        pending.push(typeof node.onclick === 'string' ? vm.runInContext(node.onclick, context) : node.onclick(event));
      }
      for (const listener of node.events[type] || []) pending.push(listener(event));
      if (event.stopped) break;
    }
    return Promise.all(pending);
  }
  Element.prototype.addEventListener = function (type, listener, capture) {
    (this.events[(capture === true ? 'capture:' : '') + type] ||= []).push(listener);
  };
  Element.prototype.dispatchEvent = function (event) { return dispatch(this, event.type); };
  Element.prototype.click = function () { return dispatch(this, 'click'); };
  Element.prototype.focus = function () {
    const before = document.activeElement;
    if (before === this) return;
    document.activeElement = this;
    if (before) dispatch(before, 'focusout', {relatedTarget: this});
  };

  // 通过同一个回复宿主执行真实渲染函数。
  const renderHooks = 'setAssistantHost: host => { currentAiMsg = host; },\n    ';
  const source = chatSource.replace('renderWorkflowRouting, renderWorkflowResult, renderWorkflowHold,',
    renderHooks + 'renderWorkflowRouting, renderWorkflowResult, renderWorkflowHold,');
  vm.runInContext(read('js/util.js'), context, {filename: 'util.js'});
  vm.runInContext(source, context, {filename: 'chat.js'});
  vm.runInContext(read('js/designer-client.js'), context, {filename: 'designer-client.js'});
  vm.runInContext(read('js/research-shell.js'), context, {filename: 'research-shell.js'});
  for (const fn of ['loadSessions', 'refreshHealth', 'loadWorkspaceStats', 'setActivity']) context.Chat[fn] = () => {};
  context.showToast = () => {};
  return {document, el, calls, context, dispatch, boot: () => dispatch(document, 'DOMContentLoaded')};
}

test('启动后移动原按钮和配置面板，附件、引用、多方案、联网与发送入口仍可操作', async () => {
  const h = createHarness();
  const original = controls.map(id => [id, h.el(id), h.el(id).onclick]);
  const send = h.el('btn-send');
  const actions = [];
  h.context.Chat.sendMessage = () => actions.push('send');
  h.context.MultiOptionStudio = {open: () => actions.push(h.document.activeElement.id)};
  h.el('composer-file-input').addEventListener('click', () => actions.push('file'));
  await h.boot();
  const plus = h.el('ag-composer-plus'), menu = h.el('ag-plus-menu');
  const wrap = h.el('composer').querySelector('.ag-composer');
  const footer = wrap.querySelector('.ag-composer-bar');
  assert.ok(footer.contains(plus));
  assert.equal(plus['aria-haspopup'], 'menu');
  assert.equal(menu.hidden, true);
  assert.deepEqual(footer.querySelector('.left').children.filter(node => !node.hidden).map(node => node.id),
    ['ag-composer-plus', 'config-pill']);
  assert.ok(menu.contains(h.el('web-search-toggle')));
  assert.ok(footer.querySelector('.right').contains(h.el('token-counter')));
  for (const [id, node, onclick] of original) {
    assert.equal(h.el(id), node);
    assert.equal(node.onclick, onclick);
    assert.ok(menu.contains(node));
  }
  for (const id of ['btn-attach', 'btn-mention', 'btn-multi-option']) {
    await plus.click();
    await h.el(id).click();
    assert.equal(menu.hidden, true);
  }
  assert.equal(h.el('input').value, '@');
  await send.click();
  assert.deepEqual(actions, ['file', 'ag-composer-plus', 'send']);
  await plus.click();
  await h.el('web-search-toggle').click();
  assert.equal(h.el('web-search-toggle').ariaPressed, 'true');
  assert.equal(h.el('web-search-toggle')['aria-checked'], 'true');
  assert.ok(h.document.querySelector('.ag-active-modes').children.some(node => !node.hidden && node.textContent.includes('联网搜索')));
  await plus.click();
  await h.el('config-pill').click();
  assert.equal(menu.hidden, true);
  assert.equal(h.el('config-panel').hidden, false);
  await plus.click();
  assert.equal(h.el('config-panel').hidden, true);
});

test('模式胶囊跟随原始状态，同步菜单选中态，并调用原开关取消', async () => {
  const h = createHarness();
  await h.boot();
  const badges = h.document.querySelector('.ag-active-modes');
  assert.equal(badges.hidden, true);
  assert.equal(h.context.Chat.ccfOnlyEnabled(), false);
  for (const id of ['btn-mode-designer', 'btn-ultra', 'ccf-only-toggle']) {
    await h.el('ag-composer-plus').click();
    await h.el(id).click();
  }
  assert.equal(h.context.Designer.active, true);
  assert.equal(h.context.Chat.getReasoningMode(), 'max');
  assert.equal(h.context.Chat.ccfOnlyEnabled(), true);
  assert.equal(badges.hidden, false);
  assert.deepEqual(badges.children.filter(node => !node.hidden).map(node => node.textContent), ['方案生成 ×', '只看 A ×', 'Ultra ×']);
  for (const id of ['btn-mode-designer', 'btn-ultra', 'ccf-only-toggle']) assert.equal(h.el(id)['aria-checked'], 'true');
  for (const badge of badges.children.filter(node => !node.hidden)) await badge.click();
  assert.equal(h.context.Designer.active, false);
  assert.equal(h.context.Chat.getReasoningMode(), 'default');
  assert.equal(h.context.Chat.ccfOnlyEnabled(), false);
  assert.equal(badges.hidden, true);
  h.context.Chat.setReasoningMode('max');
  await Promise.resolve();
  assert.equal(badges.hidden, false);
  assert.equal(badges.children.find(node => !node.hidden)?.textContent, 'Ultra ×');
});

test('菜单可用方向键与 Escape，插件能切换、关闭并插入命令', async () => {
  const h = createHarness();
  await h.boot();
  const {document, el, dispatch} = h;
  const plus = el('ag-composer-plus'), plugins = el('chat-academic-plugins');
  const academic = document.querySelector('[data-ag-action]');
  const menu = el('ag-plus-menu');
  assert.equal(plugins.open, false);
  assert.equal(plugins.parentNode.children.indexOf(plugins) + 1, plugins.parentNode.children.indexOf(el('input')));
  await dispatch(plus, 'keydown', {key: 'ArrowDown'});
  assert.equal(plus['aria-expanded'], 'true');
  assert.equal(document.activeElement, el('btn-attach'));
  await dispatch(document.activeElement, 'keydown', {key: 'ArrowDown'});
  assert.equal(document.activeElement, el('btn-mention'));
  await dispatch(document.activeElement, 'keydown', {key: 'Escape', isComposing: true});
  assert.equal(menu.hidden, false);
  await dispatch(document.activeElement, 'keydown', {key: 'Escape'});
  assert.equal(plus['aria-expanded'], 'false');
  assert.equal(document.activeElement, plus);
  await plus.click();
  await el('outside').click();
  assert.equal(menu.hidden, true);

  const togglePlugins = async () => {
    await plus.click();
    await academic.click();
    assert.equal(menu.hidden, true);
  };
  await togglePlugins();
  assert.equal(plugins.open, true);
  assert.equal(document.activeElement, plugins.querySelector('.ag-plugin-close'));
  await togglePlugins();
  assert.equal(plugins.open, false);
  await togglePlugins();
  await dispatch(document.activeElement, 'keydown', {key: 'Escape'});
  assert.equal(plugins.open, false);
  await togglePlugins();
  await el('outside').click();
  assert.equal(plugins.open, false);
  await togglePlugins();
  await plugins.querySelector('.ag-plugin-close').click();
  assert.equal(plugins.open, false);
  await togglePlugins();
  await dispatch(plugins, 'toggle');
  assert.ok(h.calls.includes('/api/academic-plugins/catalog'));
  await plugins.querySelector('.chat-plugin-chip').click();
  assert.equal(el('input').value, '/citation_check 示例');
  assert.equal(plugins.open, false);
  assert.equal(document.activeElement, el('input'));
});

test('收窄后的底栏只用一行，配置面板受输入卡片边界约束', () => {
  const shell = read('css/research-shell.css');
  const visual = read('css/cursor-overhaul.css');
  assert.doesNotMatch(shell, /\.composer-(?:wrap|toolbar|footer)\s*\{[^}]*(?:grid-template-columns|grid-column|flex-wrap:\s*wrap)/);
  assert.match(shell, /\.ag-composer-bar\s*\{[^}]*flex-wrap:\s*nowrap/);
  assert.match(shell, /\.ag-composer-bar > \.left\s*\{[^}]*min-width:\s*0/);
  assert.match(shell, /\.ag-composer-bar > \.right\s*\{[^}]*flex:\s*none/);
  assert.match(shell, /\.ag-composer \.chat-academic-plugins:not\(\[open\]\),\s*\.ag-composer \.chat-plugin-toggle\s*\{\s*display:\s*none/);
  assert.match(shell, /#config-panel, #ctx-pop\)\s*\{[^}]*max-width:\s*calc\(100% - 16px\)/);
  assert.match(visual, /\.wf-route-block\.wf-route-block--quiet,\s*\.web-search-block\.warn\s*\{[^}]*width:\s*fit-content/);
  assert.match(visual, /:has\(> details:not\(\[open\]\)\)\s*\{[^}]*flex:\s*0 1 auto/);
  assert.match(visual, /\.web-search-block\.warn\s*\{[^}]*color-mix\(in srgb, var\(--warning\)/);
});

test('只有无编排且无异常时折叠判断，待确认和异常原因保持直接可见', () => {
  const {document, context: {Chat}} = createHarness();
  const host = document.createElement('div');
  Chat.setAssistantHost(host);
  Chat.renderWorkflowRouting({use_workflow: false, confidence: 0.97, reason: '模型判断不需要编排 <script>'});
  const details = host.querySelector('.wf-route-block--quiet').querySelector('.wf-route-quiet');
  assert.equal(details.open, false);
  assert.equal(details.firstChild.tag, 'summary');
  assert.equal(details.firstChild.textContent, '本次未走工作流编排');
  assert.match(details.querySelector('.wf-route-why').textContent, /模型判断不需要编排 <script> · 置信度 0.97/);
  assert.equal(details.querySelector('script'), null);
  for (const [payload, text] of [
    [{use_workflow: true, name: 'literature_map'}, /已编排工作流.*literature_map/],
    [{awaiting_confirm: true, plan_id: 'p1'}, /工作流待确认.*用这些参数运行/],
    [{hallucinated_name: 'unknown_template'}, /unknown_template/],
    [{hold_error: '超时'}, /确认机制不可用：超时/],
  ]) {
    Chat.renderWorkflowRouting(payload);
    assert.equal(host.children.length, 1);
    assert.equal(host.querySelector('.wf-route-block--quiet'), null);
    assert.equal(host.querySelector('details'), null);
    assert.match(host.textContent, text);
  }
});

test('联网失败仍在回复顶部，错误与提示保留为默认折叠的安全文本', () => {
  const {document, context: {Chat}} = createHarness();
  const host = document.createElement('div');
  const reply = document.createElement('p');
  host.appendChild(reply);
  Chat.setAssistantHost(host);
  Chat.renderWebSearchWarning({error: '源超时 <img src=x>', hint: '检查联网配置'});
  const box = host.firstChild;
  assert.equal(box.className, 'web-search-block warn');
  assert.equal(host.children[1], reply);
  const details = box.querySelector('.web-search-warn-details');
  assert.equal(details.open, false);
  assert.equal(details.firstChild.tag, 'summary');
  assert.match(details.firstChild.textContent, /联网搜索未成功.*查看详情/);
  assert.equal(details.querySelector('.web-search-err').textContent, '源超时 <img src=x>');
  assert.equal(details.querySelector('img'), null);
  assert.match(details.querySelector('.web-search-hint').textContent, /检查联网配置/);
});
