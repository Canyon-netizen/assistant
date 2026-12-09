import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const html = read('../index.html');
const overviewJs = read('../js/workspace-overview.js');
const overhaulCss = read('../css/cursor-overhaul.css');
const fragment = (tag, id) => html.match(new RegExp(`<${tag} id="${id}"[^>]*>[\\s\\S]*?</${tag}>`))[0];
const settle = () => new Promise(resolve => setImmediate(resolve));

test('index.html 挂载 dsh-inspector.js，右侧宽度上限扩至 640px 且零 !important', () => {
  assert.match(html, /<script src="\/static\/js\/dsh-inspector\.js" defer><\/script>/);
  assert.match(overviewJs, /MAX_OVERVIEW_WIDTH\s*=\s*640/);
  assert.doesNotMatch(overhaulCss, /!important/);
});

test('DshInspector 启动零请求，默认产物预览并在展开后懒加载、安全渲染 Markdown 与引用到对话', async () => {
  const document = new Element('document');
  document.innerHTML = `<body>${fragment('header', 'workspace-header')}${fragment('aside', 'workspace-overview')}<textarea id="input"></textarea></body>`.replace(/<svg\b[\s\S]*?<\/svg>/g, '');
  document.readyState = 'complete';
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);

  assert.equal(document.getElementById('workspace-overview-toggle').textContent.trim(), '预览');
  assert.equal(document.querySelector('.wo-title').textContent.trim(), '预览');

  const fetchCalls = [];
  const openedCalls = [];
  const inputEl = document.getElementById('input');
  inputEl.value = '已有问题草稿';
  inputEl.dispatchEvent = () => {};
  inputEl.focus = () => {};

  const window = {
    document,
    AbortController,
    URLSearchParams,
    setTimeout,
    clearTimeout,
    Event: class { constructor(type) { this.type = type; } },
    ResearchShell: { open: k => openedCalls.push(['shell', k]), toast: () => {} },
    QuotaCommandCenter: { open: opts => openedCalls.push(['quota', { ...opts }]) },
    fetch: async url => {
      fetchCalls.push(url);
      if (url.startsWith('/api/quota-knowledge/recent')) {
        return {
          ok: true,
          json: async () => ({
            items: [{
              rel_path: 'mega_code_audits/core/01_perf.md',
              track: 'codebase_mega_audit',
              track_label: '代码库深度审计',
              title: '01_perf',
              excerpt: '发现异步阻塞点',
              size_bytes: 1639,
            }],
          }),
        };
      }
      if (url.startsWith('/api/quota-knowledge/doc')) {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            document: {
              rel_path: 'mega_code_audits/core/01_perf.md',
              title: '01_perf',
              body: '# 性能审计\n\n- **问题**：同步锁阻塞 <script>alert(1)</script>\n\n```json\n{"severity":"P1"}\n```',
            },
          }),
        };
      }
      throw new Error('Unexpected fetch: ' + url);
    },
  };
  window.window = window;

  vm.runInContext(read('../js/dsh-inspector.js'), ensureUtilInContext(window));
  const api = window.DshInspector;
  assert.ok(api);

  // 1. 启动时零 fetch，挂载 3 个 tab，默认 deliverables
  assert.equal(fetchCalls.length, 0);
  assert.equal(api.getState().activeTab, 'deliverables');
  assert.equal(document.querySelectorAll('.dsh-inspector-tab').length, 3);

  // 2. 展开预览栏 -> 触发 /api/quota-knowledge/recent
  api.onDrawerOpen();
  await settle();
  assert.equal(fetchCalls.length, 1);
  assert.ok(fetchCalls[0].startsWith('/api/quota-knowledge/recent?limit=30'));
  const rows = document.querySelectorAll('.dsh-deliv-row');
  assert.equal(rows.length, 1);

  // 2b. 可切换到状态与待办
  assert.equal(api.setTab('overview'), true);
  assert.equal(api.getState().activeTab, 'overview');
  assert.equal(api.setTab('deliverables'), true);

  // 3. 打开文档 -> 触发 /api/quota-knowledge/doc，XSS 转义，引用到对话保留草稿
  await api.openDocument('mega_code_audits/core/01_perf.md');
  assert.equal(fetchCalls.length, 2);
  assert.ok(fetchCalls[1].includes('01_perf.md'));
  const bodyNode = document.querySelector('.dsh-doc-body');
  assert.ok(bodyNode);
  assert.equal(bodyNode.querySelectorAll('script').length, 0);
  assert.ok(bodyNode.textContent.includes('同步锁阻塞'));
  assert.ok(bodyNode.querySelector('.dsh-doc-code'));

  const quoteBtn = document.querySelectorAll('[data-dsh-doc-act]').find(b => b.dataset.dshDocAct === 'quote');
  assert.ok(quoteBtn);
  await quoteBtn.emit('click');
  assert.ok(inputEl.value.startsWith('已有问题草稿'));
  assert.ok(inputEl.value.includes('[参考产物: 01_perf]'));

  // 4. 切到工作台 -> 渲染 8 个快捷瓷贴，点击配额与自治直达 harvester
  api.setTab('workbench');
  const tiles = document.querySelectorAll('.dsh-wb-tile');
  assert.equal(tiles.length, 8);
  const quotaTile = tiles.find(t => t.dataset.dshWb === 'quota');
  assert.ok(quotaTile);
  await quotaTile.emit('click');
  assert.deepEqual(openedCalls.at(-1), ['quota', { initialTab: 'harvester' }]);
});
