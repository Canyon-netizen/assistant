import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const html = read('../index.html');
const shellCss = read('../css/research-shell.css');
const v2Css = read('../css/v2-workspace.css');
const overhaulCss = read('../css/cursor-overhaul.css');

test('右侧工作区默认宽度为 340px、禁止横向溢出并支持拖拽手柄', () => {
  assert.match(shellCss, /:root\s*\{\s*--overview-width:\s*340px;\s*\}/);
  assert.match(shellCss, /#workspace-overview\s*\{[^}]*overflow-x:\s*hidden/);
  assert.match(shellCss, /\.wo-resize-handle\s*\{[^}]*cursor:\s*col-resize/);
});

test('右侧项目检查器卡片与路径栏具备 min-width:0 与双列按钮网格防溢出', () => {
  assert.match(v2Css, /\.wo-inspector-card\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);[^}]*overflow:\s*hidden/);
  assert.match(v2Css, /\.wo-inspector-workdir code\s*\{[^}]*min-width:\s*0;[^}]*text-overflow:\s*ellipsis/);
  assert.match(v2Css, /\.wo-inspector-actions\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(v2Css, /\.wo-inspector-actions button\s*\{[^}]*min-width:\s*0;[^}]*text-overflow:\s*ellipsis/);
});

test('左侧搜索按钮对齐、最近对话无竞争高亮、且零 !important', () => {
  assert.match(overhaulCss, /#sidebar-search-slot #shell-cmdk-trigger\s*\{[^}]*justify-content:\s*flex-start/);
  assert.match(overhaulCss, /#sidebar-search-slot #shell-cmdk-trigger \.ra-cmdk-trigger-label\s*\{[^}]*text-align:\s*left/);
  assert.match(overhaulCss, /#sidebar-search-slot #shell-cmdk-trigger kbd\s*\{[^}]*margin-inline-start:\s*auto/);
  assert.match(overhaulCss, /#activity \.shell-nav-section-head\.shell-conversations-head \.activity-btn:is\(\.active, \[aria-current="page"\]\)\s*\{[^}]*background:\s*transparent/);
  assert.doesNotMatch(overhaulCss, /!important/);
});

test('AutoResearch 会话剥离重复前缀并显示紧凑 AR 徽章，支持 Cmd+. 切换与宽度恢复', async () => {
  const fragment = (tag, id) => html.match(new RegExp(`<${tag} id="${id}"[^>]*>[\\s\\S]*?</${tag}>`))[0];
  const document = new Element('document');
  document.innerHTML = `<body>${fragment('aside', 'activity')}${fragment('main', 'main')}${fragment('aside', 'workspace-overview')}</body>`.replace(/<svg\b[\s\S]*?<\/svg>/g, '');
  document.body = document.querySelector('body');
  document.readyState = 'loading';
  const props = new Map();
  document.documentElement = { style: { setProperty: (k, v) => props.set(k, v) } };
  document.getElementById = id => document.querySelector('#' + id);
  document.body.classList.toggle = (name, force) => document.body.classList[force ? 'add' : 'remove'](name);
  Element.prototype.getAttribute = function (name) { return this[name] ?? null; };

  const docListeners = new Map();
  document.addEventListener = (type, fn) => docListeners.set(type, [...(docListeners.get(type) || []), fn]);

  const storage = new Map([['ra_overview_width_v1', '400']]);
  const window = {
    document,
    innerWidth: 1440,
    Date,
    AbortController,
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v) },
    addEventListener: () => {},
    ProjectContext: { getActiveProject: () => null, getActiveProjects: () => [], setSessions: () => {} },
    Chat: {},
    fetch: async () => ({
      ok: true,
      json: async () => ({
        sessions: [
          { id: 'ar1', title: '[AutoResearch] 课题推进分析', origin: 'autoresearch', updated_at: new Date().toISOString() },
        ],
      }),
    }),
  };
  window.window = window;
  vm.runInContext(read('../js/workspace-overview.js'), ensureUtilInContext(window));
  window.WorkspaceOverview.init();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(props.get('--overview-width'), '400px');
  const list = document.getElementById('sidebar-conversations-list');
  const badge = list.querySelector('.shell-autoresearch-badge');
  assert.ok(badge);
  assert.equal(badge.textContent, 'AR');
  assert.ok(!list.textContent.includes('[AutoResearch]'));
  assert.ok(list.textContent.includes('课题推进分析'));

  assert.equal(window.WorkspaceOverview.getState().open, false);
  for (const fn of docListeners.get('keydown') || []) {
    fn({ metaKey: true, ctrlKey: false, altKey: false, shiftKey: false, key: '.', preventDefault() {} });
  }
  assert.equal(window.WorkspaceOverview.getState().open, true);
});
