import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');

Element.prototype.contains = function (node) { return this === node || walk(this).includes(node); };
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Element.prototype.removeAttribute = function (name) { delete this[name]; };

function harness() {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><header id="tabbar"></header></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.documentElement = {clientWidth: 1200};
  document.readyState = 'loading';
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);

  const calls = [];
  const window = new Element('window');
  window.navigator = {userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'};
  const context = vm.createContext({
    window, document, AbortController, setTimeout, clearTimeout,
    async fetch(url) {
      return {ok: true, json: async () => url === '/api/cli-agents/status' ? {agents: []} : {}};
    },
  });
  for (const name of ['agent-hub', 'command-palette']) {
    const filename = 'js/' + name + '.js';
    vm.runInContext(read(filename), context, {filename});
  }
  // 模拟 defer 脚本在入口脚本之后提供面板 API。
  window.GpuClusterPanel = {open: (...args) => calls.push(['gpu-cluster', ...args])};
  window.PaperStudio = {open: (...args) => calls.push(['paper-studio', ...args])};
  return {document, window, calls};
}

test('入口页在 IM 设置之后连续 defer 加载两个 M14 脚本，且没有 CR', () => {
  const html = read('index.html');
  assert.equal(html.includes('\r'), false);
  const lines = html.split('\n').map(line => line.trim());
  const scripts = ['im-bot-settings', 'gpu-cluster', 'paper-studio']
    .map(name => `<script src="/static/js/${name}.js" defer></script>`);
  const start = lines.indexOf(scripts[0]);
  assert.notEqual(start, -1);
  assert.deepEqual(lines.slice(start, start + scripts.length), scripts);
});

test('顶栏浮层的两个 M14 按钮调用各自面板，并传入焦点还原入口', async () => {
  const {document, calls} = harness();
  await document.emit('DOMContentLoaded');
  const pill = document.getElementById('shell-runtime-pill');
  const popover = document.getElementById('agent-hub-runtime-popover');
  for (const [id, label] of [
    ['gpu-cluster', '🧪 实验室 GPU 与防封号'],
    ['paper-studio', '📝 论文精修与红队工作台'],
  ]) {
    await pill.emit('click');
    assert.equal(popover.hidden, false);
    const button = popover.querySelectorAll('[data-ah-open]').find(node => node.dataset.ahOpen === id);
    assert.ok(button, id);
    assert.equal(button.textContent, label);
    assert.equal(button['aria-haspopup'], 'dialog');
    await button.emit('click');
    assert.equal(popover.hidden, true);
    assert.equal(document.activeElement, pill);
  }
  assert.deepEqual(calls.map(([id]) => id), ['gpu-cluster', 'paper-studio']);
  for (const [, options] of calls) assert.equal(options.trigger, pill);
});

test('⌘K 搜索 gpu 或论文，点击结果打开对应面板', async () => {
  const {document, window, calls} = harness();
  for (const [query, title] of [
    ['gpu', '打开实验室 GPU 算力与防封号面板'],
    ['论文', '打开论文精修与审稿红队工作台'],
  ]) {
    await window.emit('keydown', {key: 'k', metaKey: true, stopImmediatePropagation() {}});
    const input = document.querySelector('.ra-cmdk-input');
    assert.ok(input);
    input.value = query;
    await input.emit('input');
    const row = document.querySelectorAll('.ra-cmdk-row')
      .find(node => node.querySelector('.ra-cmdk-title').textContent === title);
    assert.ok(row, title);
    await row.emit('click');
    assert.equal(window.CommandPalette.isOpen(), false);
  }
  assert.deepEqual(calls, [['gpu-cluster'], ['paper-studio']]);
});
