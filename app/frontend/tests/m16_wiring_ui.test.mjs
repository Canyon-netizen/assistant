import assert from 'node:assert/strict';
import {readdirSync, readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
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
  const context = ensureUtilInContext(vm.createContext({
    window, document, AbortController, setTimeout, clearTimeout,
    async fetch(url) {
      return {ok: true, json: async () => url === '/api/cli-agents/status' ? {agents: []} : {}};
    },
  }));
  for (const name of ['agent-hub', 'command-palette']) {
    const filename = 'js/' + name + '.js';
    vm.runInContext(read(filename), context, {filename});
  }
  // 模拟后续 defer 脚本提供面板 API。
  window.MultiOptionStudio = {open: (...args) => calls.push(['multi-option', ...args])};
  window.TokenEfficiencyPanel = {open: (...args) => calls.push(['token-efficiency', ...args])};
  return {document, window, calls};
}

test('入口页在论文工作台和配图顾问之后连续 defer 加载两个 M16 脚本', () => {
  const lines = read('index.html').split('\n').map(line => line.trim());
  const scripts = ['paper-studio', 'paper-figure-studio', 'token-efficiency', 'multi-option']
    .map(name => `<script src="/static/js/${name}.js" defer></script>`);
  const start = lines.indexOf(scripts[0]);
  assert.notEqual(start, -1);
  assert.deepEqual(lines.slice(start, start + scripts.length), scripts);
});

test('对话工具栏的多方案按钮紧随设计模式，且组件没有重复 ID', () => {
  const html = read('index.html');
  const buttonId = /\bid=["']btn-multi-option["']/g;
  assert.equal([...html.matchAll(buttonId)].length, 1);
  for (const file of readdirSync(new URL('../components/', import.meta.url))) {
    if (file.endsWith('.html')) assert.doesNotMatch(read('components/' + file), buttonId, file);
  }

  const page = new Element('document');
  page.innerHTML = html.slice(html.indexOf('<div id="composer">'));
  const composer = page.querySelector('#composer');
  const buttons = composer.querySelector('.composer-toolbar').querySelector('.left').children;
  const index = buttons.findIndex(button => button.id === 'btn-mode-designer');
  assert.notEqual(index, -1);
  const shortcut = buttons[index + 1];
  assert.equal(shortcut.id, 'btn-multi-option');
  const {window, calls} = harness();
  vm.runInContext(shortcut.onclick, ensureUtilInContext({window}));
  assert.deepEqual(calls, [['multi-option']]);
});

test('顶栏浮层的两个 M16 按钮打开各自面板', async () => {
  const {document, calls} = harness();
  await document.emit('DOMContentLoaded');
  const pill = document.getElementById('shell-runtime-pill');
  const popover = document.getElementById('agent-hub-runtime-popover');
  for (const [id, label] of [
    ['multi-option', '🔀 多方案生成与对比选择'],
    ['token-efficiency', '📈 Token 使用效率分析'],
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
  assert.deepEqual(calls, [['multi-option'], ['token-efficiency']]);
});

test('⌘K 搜索 xl 或 df，点击结果打开对应面板', async () => {
  const {document, window, calls} = harness();
  for (const [query, title] of [
    ['xl', '打开 Token 使用效率分析面板'],
    ['df', '打开多方案生成与对比选择工作台'],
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
  assert.deepEqual(calls, [['token-efficiency'], ['multi-option']]);
});
