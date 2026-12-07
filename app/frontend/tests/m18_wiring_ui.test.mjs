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
      calls.push(url);
      return {ok: true, json: async () => ({
        '/api/cli-agents/status': {agents: []},
        '/api/harness/active': {status: 'ok', is_factory: true, active: null},
        '/api/harness/presets': {status: 'ok', presets: []},
      })[url] || {}};
    },
  }));
  for (const name of ['agent-hub', 'command-palette', 'workspace-harness']) {
    const filename = 'js/' + name + '.js';
    vm.runInContext(read(filename), context, {filename});
  }
  return {document, window, calls};
}

test('入口页紧随多方案脚本以 defer 加载 Harness，静态页面与组件不占用工作室 ID', () => {
  const html = read('index.html');
  assert.match(html, /<script src="\/static\/js\/multi-option\.js" defer><\/script>\s*<script src="\/static\/js\/workspace-harness\.js" defer><\/script>/);
  assert.equal([...html.matchAll(/src="\/static\/js\/workspace-harness\.js"/g)].length, 1);

  const reservedId = /\bid=["'](?:wh-[^"']+|workspace-harness-modal)["']/;
  assert.doesNotMatch(html, reservedId);
  for (const file of readdirSync(new URL('../components/', import.meta.url))) {
    if (file.endsWith('.html')) assert.doesNotMatch(read('components/' + file), reservedId, file);
  }
});

test('顶栏浮层按钮打开领域自进化工作室', async () => {
  const {document, window, calls} = harness();
  await document.emit('DOMContentLoaded');
  const pill = document.getElementById('shell-runtime-pill');
  await pill.emit('click');
  const popover = document.getElementById('agent-hub-runtime-popover');
  const button = popover.querySelectorAll('[data-ah-open]').find(node => node.dataset.ahOpen === 'workspace-harness');
  assert.ok(button);
  assert.equal(button.textContent, '🧬 领域自进化与界面 Harness');
  assert.equal(button['aria-haspopup'], 'dialog');
  await button.emit('click');
  assert.equal(popover.hidden, true);
  assert.equal(window.WorkspaceHarness.getState().studioOpen, true);
  assert.ok(calls.includes('/api/harness/presets'));

  const dialog = document.getElementById('workspace-harness-modal');
  const ids = [dialog, ...walk(dialog)].map(node => node.id).filter(Boolean);
  assert.equal(new Set(ids).size, ids.length);
});

test('⌘K 搜索 jh 后点击结果打开领域自进化工作室', async () => {
  const {document, window} = harness();
  await window.emit('keydown', {key: 'k', metaKey: true, stopImmediatePropagation() {}});
  const input = document.querySelector('.ra-cmdk-input');
  assert.ok(input);
  input.value = 'jh';
  await input.emit('input');
  const title = '打开领域自进化与界面重构工作室';
  const row = document.querySelectorAll('.ra-cmdk-row')
    .find(node => node.querySelector('.ra-cmdk-title').textContent === title);
  assert.ok(row, title);
  await row.emit('click');
  assert.equal(window.CommandPalette.isOpen(), false);
  assert.equal(window.WorkspaceHarness.getState().studioOpen, true);
});
