import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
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

function harness({fetch, loadPaperStudio = false} = {}) {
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
    fetch: fetch ?? (async url => {
      return {ok: true, json: async () => url === '/api/cli-agents/status' ? {agents: []} : {}};
    }),
  }));
  const scripts = ['agent-hub', 'command-palette'];
  if (loadPaperStudio) scripts.push('paper-studio');
  for (const name of scripts) {
    const filename = 'js/' + name + '.js';
    vm.runInContext(read(filename), context, {filename});
  }
  // 模拟 defer 脚本在入口脚本之后提供面板 API。
  window.GpuClusterPanel = {open: (...args) => calls.push(['gpu-cluster', ...args])};
  if (!loadPaperStudio) window.PaperStudio = {open: (...args) => calls.push(['paper-studio', ...args])};
  window.PaperFigureStudio = {open: (...args) => calls.push(['paper-figure', ...args])};
  return {document, window, calls};
}

test('入口页在 IM 设置之后连续 defer 加载 GPU、手稿和配图脚本，且没有 CR', () => {
  const html = read('index.html');
  assert.equal(html.includes('\r'), false);
  const lines = html.split('\n').map(line => line.trim());
  const scripts = ['im-bot-settings', 'gpu-cluster', 'paper-studio', 'paper-figure-studio']
    .map(name => `<script src="/static/js/${name}.js" defer></script>`);
  const start = lines.indexOf(scripts[0]);
  assert.notEqual(start, -1);
  assert.deepEqual(lines.slice(start, start + scripts.length), scripts);
});

test('顶栏浮层的 GPU、手稿和配图按钮打开对应面板，并传入焦点还原入口', async () => {
  const {document, calls} = harness();
  await document.emit('DOMContentLoaded');
  const pill = document.getElementById('shell-runtime-pill');
  const popover = document.getElementById('agent-hub-runtime-popover');
  for (const [id, label] of [
    ['gpu-cluster', '🧪 实验室 GPU 与防封号'],
    ['paper-studio', '📝 论文精修与红队工作台'],
    ['paper-figure', '📊 论文配图顾问'],
  ]) {
    await pill.emit('click');
    assert.equal(popover.hidden, false);
    const button = popover.querySelectorAll('[data-ah-open]').find(node => node.dataset.ahOpen === id);
    assert.ok(button, id);
    assert.equal(button.textContent, label);
    assert.equal(button['aria-haspopup'], 'dialog');
    if (id === 'paper-figure') {
      const siblings = button.parentNode.children;
      assert.equal(siblings[siblings.indexOf(button) - 1].dataset.ahOpen, 'paper-studio');
    }
    await button.emit('click');
    assert.equal(popover.hidden, true);
    assert.equal(document.activeElement, pill);
  }
  assert.deepEqual(calls.map(([id]) => id), ['gpu-cluster', 'paper-studio', 'paper-figure']);
  for (const [, options] of calls) assert.equal(options.trigger, pill);
});

test('⌘K 搜索 gpu、论文或配图，点击结果打开对应面板', async () => {
  const {document, window, calls} = harness();
  for (const [query, title] of [
    ['gpu', '打开实验室 GPU 算力与防封号面板'],
    ['论文', '打开论文精修与审稿红队工作台'],
    ['配图', '打开论文配图顾问与出版级出图'],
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
  assert.deepEqual(calls, [['gpu-cluster'], ['paper-studio'], ['paper-figure']]);
});

test('手稿工具栏传入当前章节，将配图 LaTeX 追加到未保存草稿并重新审计', {timeout: 3000}, async () => {
  const api = '/api/paper-studio/manuscripts';
  const manuscript = {
    id: 'ms_figure', title: '实验论文', revision: 1,
    sections: {abstract: '摘要原文', experiments: '实验原文'}, bibtex: '',
  };
  const requests = [];
  let completeAudit;
  const audited = new Promise(resolve => { completeAudit = resolve; });
  const {document, window, calls} = harness({
    loadPaperStudio: true,
    async fetch(url, {method, body}) {
      const payload = body && JSON.parse(body);
      requests.push({url, method, payload});
      let result;
      if (url === '/api/research-projects') result = {projects: []};
      else if (url === api) result = {manuscripts: [manuscript]};
      else if (url === api + '/' + manuscript.id) result = {manuscript};
      else if (url === api + '/' + manuscript.id + '/audit') {
        if (requests.filter(request => request.url === url).length === 2) completeAudit(payload);
        result = {audit: {citations: {missing_occurrences: [], duplicate_keys: [], defined_keys: [], missing_keys: []},
          placeholders: [], numerical_consistency: [], unsupported_claims: []}};
      } else assert.fail('Unexpected request: ' + url);
      return {ok: true, json: async () => result};
    },
  });
  window.PaperStudio.open();
  await new Promise(resolve => setImmediate(resolve));

  const el = id => document.getElementById('ps-' + id);
  const section = id => el('tree').querySelectorAll('[data-section]').find(node => node.dataset.section === id);
  await section('experiments').emit('click');
  const editor = el('editor');
  editor.value += '\n尚未保存的数据说明';
  await editor.emit('input');
  const trigger = el('open-figure-studio');
  assert.equal(trigger.textContent, '📊 论文配图顾问');
  assert.equal(trigger.dataset.action, 'open-figure-studio');
  assert.equal(trigger['aria-haspopup'], 'dialog');
  await trigger.emit('click');
  assert.equal(calls.length, 1);
  const [[panel, options]] = calls;
  assert.equal(panel, 'paper-figure');
  assert.equal(options.trigger, trigger);
  assert.equal(options.manuscriptId, manuscript.id);
  assert.equal(options.section, 'experiments');

  const snippet = String.raw`\begin{figure}\caption{<img src=x onerror="alert(1)">}\end{figure}`;
  const expected = editor.value + '\n\n' + snippet;
  await options.onInsertLatex(snippet);
  assert.equal(editor.value, expected);
  assert.equal(document.querySelector('img'), null);
  assert.equal(el('dirty').textContent, '未保存');
  assert.equal(el('save').disabled, false);
  assert.equal(el('note').textContent, '已插入配图 LaTeX 代码块，记得保存手稿');
  assert.deepEqual(await audited, {
    sections: {...manuscript.sections, experiments: expected}, bibtex: manuscript.bibtex,
  });
  assert.equal(requests.some(({method, url}) => method !== 'GET' && !url.endsWith('/audit')), false);

  await section('bibtex').emit('click');
  assert.throws(() => options.onInsertLatex(snippet), /章节已变更/);
  await trigger.emit('click');
  assert.equal(calls.at(-1)[1].onInsertLatex, undefined);
  assert.equal(editor.value, manuscript.bibtex);
});
