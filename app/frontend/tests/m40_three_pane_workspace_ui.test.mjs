import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const html = read('../index.html');
const fragment = (tag, id) => html.match(new RegExp(`<${tag} id="${id}"[^>]*>[\\s\\S]*?</${tag}>`))[0];
const settle = () => new Promise(resolve => setImmediate(resolve));
const NOW = Date.parse('2026-12-04T12:00:00Z');
const sessions = [0, 5, 120, 4320].map((minutes, i) => ({id: 's' + i,
  title: i ? '研究 ' + i : '<img src=x onerror=alert(1)>', updated_at: new Date(NOW - minutes * 60000).toISOString()}));
const defaults = {
  '/api/chat/sessions?limit=100': {sessions},
  '/api/daily-todos': {today_todos: [{title: '阅读论文'}, {title: '已完成', status: 'done'}]},
  '/api/superagent/overview': {pending_approval_count: 3},
  '/api/superagent/approvals?status=pending&limit=2': {approvals: [{title: '审批实验'}]},
  '/api/scheduled-tasks': {jobs: [{name: '每日简报', enabled: true, cron: '0 9 * * *'}, {name: '停用任务', enabled: false}]},
};
export function harness({width = 1200, stored, fail, activeProjects = [], sessionRows = sessions, writeResult, confirm = true} = {}) {
  const document = new Element('document');
  document.innerHTML = `<body>${fragment('aside', 'activity')}${fragment('main', 'main')}${fragment('aside', 'workspace-overview')}</body>`.replace(/<svg\b[\s\S]*?<\/svg>/g, '');
  document.body = document.querySelector('body');
  document.readyState = 'loading';
  const el = document.getElementById = id => document.querySelector('#' + id);
  document.body.classList.toggle = (name, force) => document.body.classList[force ? 'add' : 'remove'](name);
  Element.prototype.getAttribute = function (name) { return this[name] ?? null; };
  const events = new Map(), storage = new Map(stored === undefined ? [['ra_overview_open_v1', 'true']] : [['ra_overview_open_v2', stored]]);
  const calls = [], requests = [];
  let project;
  class FixedDate extends Date { static now() { return NOW; } }
  const window = {document, innerWidth: width, Date: FixedDate, AbortController,
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
    addEventListener: (type, fn) => events.set(type, [...events.get(type) || [], fn]),
    confirm: () => confirm,
    ProjectContext: {getActiveProject: () => project, getActiveProjects: () => activeProjects, setSessions: () => {}},
    Chat: {loadSession: id => calls.push(['load', id]), deleteSession: id => calls.push(['delete', id])},
    setActivity: view => calls.push(['view', view]),
    SuperAgentConsole: {open: () => calls.push(['approvals'])},
    QuotaCommandCenter: {open: options => calls.push(['schedules', {...options}])},
    fetch: async (url, options = {}) => {
      if (options.method) { requests.push({url, ...options}); return {ok:true,json:async()=>writeResult || {classified_count:1,assignments:[{session_title:'旧讨论',project_title:'项目'}]}}; }
      requests.push(url);
      assert.ok(Object.hasOwn(defaults, url), url);
      return {ok: url !== fail, status: url === fail ? 500 : 200, json: async () => structuredClone(url.includes('/chat/sessions?') ? {sessions:sessionRows} : defaults[url])};
    },
  };
  window.window = window;
  vm.runInContext(read('../js/workspace-overview.js'), ensureUtilInContext(window));
  window.WorkspaceOverview.init();
  return {api: window.WorkspaceOverview, document, el, calls, requests, storage,
    project(value) { project = value; },
    emit(type, detail) { for (const fn of events.get(type) || []) fn({detail}); },
  };
}

test('三栏静态结构、分层 CSS 与标准断点契约', () => {
  const main = fragment('main', 'main');
  for (const id of ['workspace-header', 'workspace-breadcrumb', 'workspace-issue-btn', 'workspace-overview-toggle']) assert.ok(main.includes(`id="${id}"`));
  assert.match(main, /id="act-autoresearch"[^>]*onclick="window\.QuotaCommandCenter\?\.open\?\.\(\{initialTab:'harvester'\}\)"/);
  assert.match(main, /id="act-feature-modules"[^>]*onclick="window\.FeatureModules\?\.openSettingsPanel\?\.\(\)"/);
  assert.ok(fragment('aside', 'activity'));
  assert.ok(fragment('aside', 'workspace-overview'));
  assert.doesNotMatch(html, /\bid="tabbar"/);
  assert.match(html, /<script src="\/static\/js\/workspace-overview\.js" defer><\/script>/);
  // 按花括号栈检查每个规则的祖先，避免只看文件开头的 @layer。
  const css = read('../css/research-shell.css').replace(/\/\*[\s\S]*?\*\//g, '');
  const stack = [];
  for (const token of css.matchAll(/([^{}]*)\{|}/g)) {
    if (token[0] === '}') { assert.ok(stack.length); stack.pop(); continue; }
    const prelude = token[1].trim();
    assert.ok(prelude.startsWith('@layer') || stack.some(rule => rule.startsWith('@layer')), prelude);
    if (prelude.startsWith('@media')) {
      const dimensions = [...prelude.matchAll(/(?:width|height)[^\d]*(\d+)px/g)];
      for (const [, size] of dimensions) assert.ok(['420', '460', '640', '768', '1024'].includes(size), prelude);
      assert.ok(dimensions.length || /prefers-reduced-motion/.test(prelude), prelude);
    }
    stack.push(prelude);
  }
  assert.equal(stack.length, 0);
});

test('最近对话加载、时间、转义及委托操作', async () => {
  const h = harness(); await settle();
  const host = h.el('sidebar-conversations-list');
  const descriptor = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
  let rendered;
  Object.defineProperty(host, 'innerHTML', {set(value) { rendered = value; descriptor.set.call(this, value); }, get() { return descriptor.get.call(this); }});
  await h.api.refreshConversations();
  assert.ok(rendered.includes('&lt;img src=x onerror=alert(1)&gt;'));
  assert.doesNotMatch(rendered, /<img\b/);
  assert.ok(h.requests.includes('/api/chat/sessions?limit=100'));
  assert.deepEqual(host.querySelectorAll('time').map(node => node.textContent), ['刚刚', '5m', '2h', '3d']);
  assert.equal(host.querySelector('img'), null);
  assert.ok(host.textContent.includes(sessions[0].title));
  assert.ok(host.textContent.includes('研究 1'));
  await host.querySelectorAll('[data-sid]')[0].querySelector('span').emit('click');
  await host.querySelectorAll('[data-delete]')[0].emit('click');
  assert.equal(host.querySelector('[data-history]'), null, '侧栏对话区不再常驻「查看全部历史」按钮');
  h.api.openArchivedConversations();
  assert.deepEqual(h.calls, [['view', 'chat'], ['load', 's0'], ['delete', 's0'], ['view', 'history']]);
});

test('最近对话接口失败时显示降级提示', async () => {
  const h = harness({fail: '/api/chat/sessions?limit=100'}); await settle();
  await assert.doesNotReject(h.api.refreshConversations());
  assert.equal(h.el('sidebar-conversations-list').textContent, '暂时无法读取对话');
});

test('面包屑随视图、项目和会话事件更新', async () => {
  const h = harness(); await settle();
  const text = () => h.el('workspace-breadcrumb').textContent;
  assert.equal(text(), '新对话');
  h.emit('activity-changed', {name: 'papers'});
  assert.equal(text(), '知识库');
  h.project({name: '量子课题'}); h.emit('ra:project-changed');
  assert.equal(text(), '知识库');
  h.emit('activity-changed', {name: 'reading'});
  assert.equal(text(), '量子课题 / 文献与精读');
  h.emit('activity-changed', {name: 'chat'});
  h.emit('ra:session-changed', {sessionId: 'new', title: '推导讨论'});
  assert.equal(text(), '推导讨论');
  await settle();
  h.project(null); h.emit('ra:project-changed');
  assert.equal(text(), '推导讨论');
  h.emit('ra:session-changed', {});
  assert.equal(text(), '新对话');
  h.api.updateBreadcrumb();
  assert.equal(text(), '新对话');
  await settle();
});

for (const [width, stored, initial] of [[1200, undefined, false], [1023, undefined, false], [1024, undefined, false], [1200, 'false', false], [800, 'true', true]]) {
  test(`Overview 折叠同步与持久化 width=${width} stored=${stored}`, async () => {
    const h = harness({width, stored}); await settle();
    const check = open => {
      assert.equal(h.api.getState().open, open);
      assert.equal(h.document.body.className.split(' ').includes('overview-collapsed'), !open);
      assert.equal(h.el('workspace-overview').hidden, !open);
      assert.equal(h.el('workspace-overview-toggle').getAttribute('aria-expanded'), String(open));
      assert.equal(h.storage.get('ra_overview_open_v2'), String(open));
    };
    check(initial); h.api.toggle(); check(!initial);
    h.api.setOpen(initial); check(initial);
    h.api.toggle(false); check(false);
    h.api.setOpen(false); check(false);
    const restored = harness({width, stored: h.storage.get('ra_overview_open_v2')});
    await settle(); assert.equal(restored.api.getState().open, false);
  });
}

test('工作区收起时只读对话，打开后加载三组状态并可跳转', async () => {
  const h = harness(); await settle();
  assert.deepEqual(h.requests, ['/api/chat/sessions?limit=100']);
  h.api.openDiagnostics();
  await settle();
  assert.equal(h.el('workspace-diagnostics').open, true);
  for (const url of Object.keys(defaults)) assert.ok(h.requests.includes(url), url);
  assert.equal(h.el('overview-todos-count').textContent, '4');
  assert.equal(h.el('overview-bg-count').textContent, '1');
  assert.match(h.el('overview-todos-list').textContent, /阅读论文.*审批实验/);
  assert.doesNotMatch(h.el('overview-todos-list').textContent, /已完成/);
  assert.match(h.el('overview-bg-list').textContent, /每日简报.*0 9/);
  assert.doesNotMatch(h.el('overview-bg-list').textContent, /停用任务/);
  for (const action of ['home', 'approvals', 'schedules']) {
    const button = h.el('workspace-overview').querySelectorAll('[data-overview-action]').find(node => node.dataset.overviewAction === action);
    assert.ok(button, action); await button.querySelector('span').emit('click');
  }
  assert.deepEqual(h.calls, [['view', 'home'], ['approvals'], ['schedules', {initialTab: 'schedules'}]]);
});

test('审批接口故障时待办与后台任务仍独立可用', async () => {
  const h = harness({fail: '/api/superagent/overview'}); await settle();
  await assert.doesNotReject(h.api.refresh());
  assert.equal(h.el('overview-todos-count').textContent, '1');
  assert.match(h.el('overview-todos-list').textContent, /阅读论文.*部分事项暂时无法读取/);
  assert.doesNotMatch(h.el('overview-todos-list').textContent, /审批实验/);
  assert.equal(h.el('overview-bg-count').textContent, '1');
  assert.match(h.el('overview-bg-list').textContent, /每日简报/);
  assert.doesNotMatch(h.el('overview-bg-list').textContent, /无法读取/);
});

test('顶栏避免重复入口，副驾驶收纳在更多操作', () => {
  const shellCss = read('../css/research-shell.css');
  const copilotJs = read('../js/copilot-drawer.js');

  assert.match(
    shellCss,
    /#main:not\(:has\(> #workspace-header\)\):has\(> #view-history\.hidden\) > #chat-history-expand-btn/,
  );
  assert.match(
    shellCss,
    /#main:has\(> #workspace-header\) > #chat-history-expand-btn\s*\{\s*display:\s*none;\s*\}/,
  );
  assert.match(
    shellCss,
    /\.workspace-more:not\(\[open\]\) > \.workspace-more-actions\s*\{\s*display:\s*none;/,
  );
  assert.match(
    shellCss,
    /#main:has\(> #workspace-header\) > #shell-nav-toggle\s*\{[^}]*inset-block-start:\s*calc\(\(40px - 1px - 28px\) \/ 2\);/,
  );
  assert.match(
    copilotJs,
    /const moreTools = el\('workspace-more-tools'\)[\s\S]*moreTools\.appendChild\(toggleButton\)/,
  );
  assert.match(
    copilotJs,
    /closedMenu \? el\('workspace-more-toggle'\) : toggleButton/,
  );
});
