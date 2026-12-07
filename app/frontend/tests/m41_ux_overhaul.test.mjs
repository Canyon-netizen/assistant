import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { setImmediate } from 'node:timers/promises';
import { Element, walk } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const read = rel => readFileSync(new URL(`../${rel}`, import.meta.url), 'utf8');
const chatSource = read('js/chat.js');
const overviewSource = read('js/workspace-overview.js');
const shellSource = read('js/research-shell.js');
const projectsSource = read('js/research-projects.js');
const indexHtml = read('index.html');

function upgradeDom(root) {
  for (const node of [root, ...walk(root)]) {
    if (typeof node.classList.contains !== 'function') {
      node.classList.contains = name => String(node.className || '').split(/\s+/).includes(name);
    }
    if (typeof node.getAttribute !== 'function') {
      node.getAttribute = name => node[name] ?? null;
    }
    if (typeof node.contains !== 'function') {
      node.contains = target => node === target || walk(node).includes(target);
    }
  }
  return root;
}

test('主区全量历史管理支持筛选、分页、置顶、批量归类/两步删除、可视化自动归类预览与空会话清理', async () => {
  const doc = new Element('document');
  doc.innerHTML = `<html><body>
    <main id="main">
      <div id="messages" data-view-panel="chat"></div>
      <div id="composer"><textarea id="input"></textarea></div>
      <aside id="view-history" data-view-panel="history" class="hidden">
        <span id="history-total-badge"></span>
        <button id="history-auto-classify-btn"></button>
        <button id="history-cleanup-empty-btn"></button>
        <button id="chat-history-collapse-btn"></button>
        <input id="history-filter" value="" />
        <select id="history-project-filter"></select>
        <div id="history-classify-preview" hidden></div>
        <div id="history-cleanup-confirm" hidden></div>
        <div id="history-batch-bar" hidden></div>
        <div id="history-list"></div>
        <div id="history-pagination" hidden></div>
      </aside>
      <button id="chat-history-expand-btn"></button>
    </main>
  </body></html>`;
  upgradeDom(doc);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.body = doc.querySelector('body');

  const requests = [];
  const toasts = [];
  let refreshedConversations = 0;
  const page1 = [
    { id: 's1', title: '置顶讨论', pinned: true, pinned_at: 200, project_id: 'a'.repeat(32), message_count: 6, updated_at: new Date().toISOString() },
    { id: 's2', title: '独立对话A', pinned: false, project_id: '', message_count: 2, updated_at: new Date().toISOString() },
  ];
  const page2 = [
    { id: 's3', title: '较早记录', pinned: false, project_id: '', message_count: 4, updated_at: '2025-01-01T00:00:00Z' },
  ];

  const start = chatSource.indexOf('  let _historySessions =');
  const end = chatSource.indexOf('\n  /**\n   * 导出会话', start);
  const win = {
    ProjectContext: {
      getProjects: () => [{ id: 'a'.repeat(32), title: '世界模型', pinned: true, status: 'active' }],
      getActiveProjects: () => [{ id: 'a'.repeat(32), title: '世界模型', pinned: true, status: 'active' }],
    },
    WorkspaceOverview: {
      refreshConversations: async () => { refreshedConversations += 1; },
    },
  };
  const activeCalls = [];
  const ctx = vm.createContext({
    Date, Map, Set, Array, Number, Boolean, String, JSON, encodeURIComponent,
    setTimeout, clearTimeout,
    window: win,
    currentSessionId: 's1',
    el: id => doc.getElementById(id),
    escapeHtml: v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    formatTime: v => String(v || ''),
    toast: (msg, tone) => toasts.push([msg, tone]),
    renderMessages: () => {},
    setActivity: async name => { activeCalls.push(name); await vm.runInContext('loadHistoryPanel({ reset: true })', ctx); },
    fetch: async (url, opts = {}) => {
      requests.push({ url, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
      if (url.startsWith('/api/chat/sessions?')) {
        const isSecond = url.includes('offset=2');
        return {
          ok: true,
          json: async () => ({
            sessions: isSecond ? page2 : page1,
            total: 3,
            offset: isSecond ? 2 : 0,
            limit: 40,
            has_more: !isSecond,
            empty_count: 2,
          }),
        };
      }
      if (url.endsWith('/pin')) return { ok: true, json: async () => ({ status: 'ok', pinned: true }) };
      if (url === '/api/chat/sessions/batch-assign') return { ok: true, json: async () => ({ status: 'ok', updated_count: 2 }) };
      if (url === '/api/chat/sessions/batch-delete') return { ok: true, json: async () => ({ status: 'ok', deleted_count: 1 }) };
      if (url === '/api/chat/sessions/auto-classify') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            classified: [
              { session_id: 's2', title: '独立对话A', project_id: 'a'.repeat(32), project_title: '世界模型' },
              { session_id: 's3', title: '较早记录', project_id: 'a'.repeat(32), project_title: '世界模型' },
            ],
          }),
        };
      }
      if (url === '/api/chat/sessions/cleanup-empty') {
        const body = JSON.parse(opts.body);
        return {
          ok: true,
          json: async () => (body.dry_run
            ? { status: 'ok', dry_run: true, empty_count: 2, sessions: [{ id: 'e1' }, { id: 'e2' }] }
            : { status: 'ok', dry_run: false, deleted_count: 2 }),
        };
      }
      throw new Error('Unexpected fetch: ' + url);
    },
  });
  vm.runInContext(chatSource.slice(start, end), ctx);

  // 1) 打开全量历史管理（带项目过滤）
  await vm.runInContext(`openHistoryManager({ projectId: '${'a'.repeat(32)}' })`, ctx);
  assert.deepEqual(activeCalls, ['history']);
  assert.ok(requests[0].url.includes(`project_id=${'a'.repeat(32)}`));
  assert.equal(doc.getElementById('history-total-badge').textContent, '共 3 条');
  assert.equal(doc.getElementById('history-cleanup-empty-btn').textContent, '🧹 清理空会话 (2)');
  assert.match(doc.getElementById('history-list').innerHTML, /📌 已置顶/);
  assert.match(doc.getElementById('history-list').innerHTML, /世界模型/);
  assert.equal(doc.getElementById('history-pagination').hidden, false);

  // 2) 分页加载更多
  await vm.runInContext('loadMoreHistory()', ctx);
  assert.ok(requests.some(r => r.url.includes('offset=2')));
  assert.match(doc.getElementById('history-list').innerHTML, /较早记录/);
  assert.equal(doc.getElementById('history-pagination').hidden, true);

  // 3) 会话置顶
  await vm.runInContext("toggleHistoryPin('s2', true)", ctx);
  const pinReq = requests.find(r => r.url === '/api/chat/sessions/s2/pin');
  assert.equal(pinReq.method, 'PATCH');
  assert.deepEqual(pinReq.body, { pinned: true });
  assert.ok(refreshedConversations >= 1);

  // 4) 多选批量归类 + 两步确认批量删除（第一步绝不直接发 DELETE）
  vm.runInContext("toggleHistorySelect('s2')", ctx);
  assert.equal(doc.getElementById('history-batch-bar').hidden, false);
  await vm.runInContext('batchDeleteHistory(false)', ctx);
  assert.equal(requests.some(r => r.url === '/api/chat/sessions/batch-delete'), false);
  assert.match(doc.getElementById('history-batch-bar').innerHTML, /确认删除 1 条/);
  await vm.runInContext('batchDeleteHistory(true)', ctx);
  const delReq = requests.find(r => r.url === '/api/chat/sessions/batch-delete');
  assert.deepEqual(delReq.body, { session_ids: ['s2'] });

  // 5) 可视化自动归类预览：先 dry_run，取消勾选第二条后仅对第一条执行 batch-assign
  await vm.runInContext('previewAutoClassifyInHistory()', ctx);
  const preview = doc.getElementById('history-classify-preview');
  assert.equal(preview.hidden, false);
  upgradeDom(preview);
  const boxes = preview.querySelectorAll('input');
  assert.equal(boxes.length, 2);
  boxes[0].checked = true;
  boxes[1].checked = false;
  await vm.runInContext('applyAutoClassifySelection()', ctx);
  const assignReq = requests.find(r => r.url === '/api/chat/sessions/batch-assign');
  assert.deepEqual(assignReq.body, { assignments: [{ session_id: 's2', project_id: 'a'.repeat(32) }] });
  assert.equal(preview.hidden, true);

  // 6) 清理空白会话：先 dry_run 预览并保护当前会话 s1，再确认清理
  await vm.runInContext('previewCleanupEmpty()', ctx);
  const cleanPanel = doc.getElementById('history-cleanup-confirm');
  assert.equal(cleanPanel.hidden, false);
  assert.match(cleanPanel.innerHTML, /确认清理 \(2\)/);
  await vm.runInContext('confirmCleanupEmpty()', ctx);
  const cleanReqs = requests.filter(r => r.url === '/api/chat/sessions/cleanup-empty');
  assert.equal(cleanReqs.length, 2);
  assert.deepEqual(cleanReqs[0].body, { dry_run: true, exclude_ids: ['s1'] });
  assert.deepEqual(cleanReqs[1].body, { dry_run: false, exclude_ids: ['s1'] });
});

test('面包屑诚实区分独立对话、绑定项目对话与待发送项目空态对话', async () => {
  const doc = new Element('document');
  doc.innerHTML = `<html><body>
    <span id="workspace-breadcrumb"></span>
    <div id="sidebar-conversations-list"></div>
    <aside id="workspace-overview"></aside>
  </body></html>`;
  upgradeDom(doc);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.body = doc.querySelector('body');
  const winEvents = new Element('window');
  let pendingProject = null;
  const pid = 'a'.repeat(32);

  const ctx = vm.createContext({
    document: doc,
    CustomEvent: class { constructor(type, { detail }) { this.type = type; this.detail = detail; } },
    AbortController, setTimeout, clearTimeout,
    innerWidth: 1280,
    localStorage: { getItem: () => null, setItem() {} },
    addEventListener: winEvents.addEventListener.bind(winEvents),
    dispatchEvent: evt => { for (const fn of winEvents.events[evt.type] || []) fn(evt); },
    ProjectContext: {
      getActiveProject: () => ({ id: pid, title: '世界模型' }),
      getProjects: () => [{ id: pid, title: '世界模型', status: 'active' }],
      getActiveProjects: () => [{ id: pid, title: '世界模型', status: 'active' }],
      setSessions() {},
    },
    ProjectChat: { getPendingProject: () => pendingProject },
    fetch: async () => ({
      ok: true,
      json: async () => ({
        sessions: [
          { id: 'free-1', title: '飞书科研对话', project_id: '', updated_at: new Date().toISOString() },
          { id: 'proj-1', title: '实验消融讨论', project_id: pid, updated_at: new Date().toISOString() },
        ],
        total: 2,
      }),
    }),
  });
  ctx.window = ctx;
  ensureUtilInContext(ctx);
  vm.runInContext(overviewSource, ctx);
  await ctx.WorkspaceOverview.refreshConversations();

  // 打开独立对话：不再假装前缀「世界模型」
  ctx.dispatchEvent(new ctx.CustomEvent('activity-changed', { detail: { name: 'chat' } }));
  ctx.dispatchEvent(new ctx.CustomEvent('ra:session-changed', { detail: { sessionId: 'free-1', title: '飞书科研对话' } }));
  assert.equal(doc.getElementById('workspace-breadcrumb').textContent, '飞书科研对话');

  // 打开项目对话：显示真实所属项目
  ctx.dispatchEvent(new ctx.CustomEvent('ra:session-changed', { detail: { sessionId: 'proj-1', title: '实验消融讨论' } }));
  assert.equal(doc.getElementById('workspace-breadcrumb').textContent, '世界模型 / 实验消融讨论');

  // 点项目进入尚未发首条消息的空态对话：显示「<项目名> / 新对话」
  pendingProject = { id: pid, title: '世界模型' };
  ctx.dispatchEvent(new ctx.CustomEvent('ra:session-changed', { detail: { sessionId: null, title: '新对话' } }));
  assert.equal(doc.getElementById('workspace-breadcrumb').textContent, '世界模型 / 新对话');
});

test('Today 页 AI 今日科研参谋同步侧栏活跃项目并在切换项目时重绘', async () => {
  const doc = new Element('document');
  doc.innerHTML = '<html><body><div id="research-home"></div></body></html>';
  upgradeDom(doc);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.body = doc.querySelector('body');
  const winEvents = new Element('window');
  const p1 = 'a'.repeat(32);
  const p2 = 'b'.repeat(32);
  let activeId = p2;

  const ctx = vm.createContext({
    document: doc,
    CustomEvent: class { constructor(type, { detail }) { this.type = type; this.detail = detail; } },
    AbortController, setTimeout, clearTimeout,
    localStorage: { getItem: () => null, setItem() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener: winEvents.addEventListener.bind(winEvents),
    dispatchEvent: evt => { for (const fn of winEvents.events[evt.type] || []) fn(evt); },
    ProjectContext: { getActiveId: () => activeId },
    fetch: async url => {
      if (url === '/api/today') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            must_read: { status: 'ok', items: [] },
            waiting: { status: 'ok', items: [] },
            in_progress: { status: 'ok', items: [] },
          }),
        };
      }
      if (url === '/api/research-projects') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            projects: [
              { id: p1, title: '世界模型', objective: 'obj1', stage: 'experiment', status: 'active', revision: 1 },
              { id: p2, title: 'FLE 智能体', objective: 'obj2', stage: 'rebuttal', status: 'active', revision: 1 },
            ],
          }),
        };
      }
      return { ok: true, json: async () => ({ status: 'ok', items: [], tasks: [] }) };
    },
  });
  ctx.window = ctx;
  ensureUtilInContext(ctx);
  vm.runInContext(shellSource, ctx);
  await ctx.ResearchShell.refresh();
  await setImmediate();
  assert.match(doc.getElementById('research-home').innerHTML, /FLE 智能体/);

  // 左侧切换到项目 1 → 参谋立即跟随切到「世界模型」
  activeId = p1;
  ctx.dispatchEvent(new ctx.CustomEvent('ra:project-changed', { detail: { projectId: p1 } }));
  assert.match(doc.getElementById('research-home').innerHTML, /世界模型/);
});

test('我的项目工作台默认同步选中侧栏活跃项目、折叠已归档项目并支持置顶按钮', async () => {
  const doc = new Element('document');
  doc.innerHTML = '<html><body><div id="research-project-workbench"></div></body></html>';
  upgradeDom(doc);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.body = doc.querySelector('body');
  const p1 = 'a'.repeat(32);
  const p2 = 'b'.repeat(32);
  const pArch = 'c'.repeat(32);
  const patches = [];
  let p2Pinned = false;

  const ctx = vm.createContext({
    document: doc,
    AbortController, setTimeout, clearTimeout,
    localStorage: { getItem: () => null, setItem() {} },
    ProjectContext: { getActiveId: () => p2, refresh: async () => {} },
    fetch: async (url, opts = {}) => {
      if (opts.method === 'PATCH' && url === `/api/research-projects/${p2}`) {
        const body = JSON.parse(opts.body);
        patches.push(body);
        p2Pinned = Boolean(body.pinned);
        return { ok: true, json: async () => ({ status: 'ok', project: { id: p2, title: '第二课题', objective: 'obj2', stage: 'rebuttal', status: 'active', revision: 2, pinned: p2Pinned } }) };
      }
      if (url === '/api/research-projects?include_archived=true') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            projects: [
              { id: p1, title: '第一课题', objective: 'obj1', stage: 'experiment', status: 'active', revision: 1, pinned: false },
              { id: p2, title: '第二课题', objective: 'obj2', stage: 'rebuttal', status: 'active', revision: 2, pinned: p2Pinned },
              { id: pArch, title: '__M5_SMOKE_FORK__', objective: '', stage: 'literature', status: 'archived', revision: 1, pinned: false },
            ],
          }),
        };
      }
      if (url === `/api/research-projects/${p2}`) {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            project: { id: p2, title: '第二课题', objective: 'obj2', stage: 'rebuttal', status: 'active', revision: 2, pinned: p2Pinned, tasks: [] },
          }),
        };
      }
      return { ok: true, json: async () => ({ status: 'ok', tasks: [], items: [] }) };
    },
  });
  ctx.window = ctx;
  ensureUtilInContext(ctx);
  vm.runInContext(projectsSource, ctx);
  await ctx.ProjectWorkbench.refresh(doc.getElementById('research-project-workbench'));
  await setImmediate();

  const host = doc.getElementById('research-project-workbench');
  assert.match(host.textContent, /第二课题/);
  const fold = host.querySelector('.rp-archived-fold');
  assert.ok(fold);
  assert.match(fold.textContent, /已归档项目 \(1\)/);
  const pinBtn = host.querySelector('#rp-pin');
  assert.ok(pinBtn);
  assert.match(pinBtn.textContent, /📌 置顶项目/);

  assert.match(indexHtml, /data-new-session-scope="free"[^>]*onclick="createNewSession\(\{free:true\}\)">新建独立对话/);
});
