import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/superagent-console.js', import.meta.url), 'utf8');
const API = '/api/superagent';
const XSS = `<script>alert(1)</script><img src=x onerror="alert(2)">&'`;
const ESCAPED = '&lt;script&gt;alert(1)&lt;/script&gt;&lt;img src=x onerror=&quot;alert(2)&quot;&gt;&amp;&#39;';
const TS = '2026-12-01T09:30:00+08:00';
const json = (data, status = 200) => ({ok: status < 400, status, json: async () => data});

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

class Dialog extends Element {
  showModal() { this.open = true; }
  close() { this.open = false; }
  getBoundingClientRect() { return {left: 20, top: 20, right: 900, bottom: 700}; }
}

Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.getAttribute = function (key) { return this[key] ?? null; };
Element.prototype.setSelectionRange = function (start, end) {
  this.selectionStart = start;
  this.selectionEnd = end;
};
Object.defineProperty(Element.prototype, 'isConnected', {
  configurable: true,
  get() { return this.tag === 'document' || this.parentNode?.isConnected === true; },
});

// 保留写入时的原始 HTML。共享 DOM 装置的 getter 仅返回解码后的文本。
const html = new WeakMap();
const innerHTML = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
Object.defineProperty(Element.prototype, 'innerHTML', {
  ...innerHTML,
  set(value) {
    html.set(this, value);
    innerHTML.set.call(this, value);
  },
});

function task(id, extra = {}) {
  return {
    task_id: id, thread_id: 'thread-' + id, title: '推理加速论文调研', kind: 'literature_review',
    brief: '汇总近一年论文', status: 'running', needs_write: false, requires_approval: false,
    provider: 'ollama', model_name: 'qwen3.6:27b', workspace_path: '/tmp/' + id, workspace_mode: 'git_worktree',
    workspace_reclaimed: false, attempt: 1, progress_pct: 35, current_step: '核对引文',
    result_summary: '三篇论文已核对', result_markdown: '## 文献清单\n论文一', diff_text: '+ 引用条目',
    tokens_used: 1250, error_message: '', created_at: TS, ...extra,
  };
}

function approval(id, taskId, extra = {}) {
  return {
    approval_id: id, task_id: taskId, thread_id: 'thread-' + taskId, title: '实验结果写入', risk_level: 'high',
    reason: '申请写入工作区', summary: '拟更新基线指标', diff_preview: '+ baseline = 0.81',
    artifacts: [{path: 'metrics.txt', content: '基线指标 0.81'}], tokens_used: 720,
    status: 'pending', decision_note: '', created_at: TS, ...extra,
  };
}

function harness(overrides = {}) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><button id="trigger">打开</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const trigger = document.getElementById('trigger');
  trigger.focus();

  const state = {
    tasks: [task('a'), task('b', {title: '补充复现实验', status: 'waiting_approval', workspace_mode: 'sandbox_dir'})],
    approvals: [approval('first', 'b')], messages: {}, logs: [], sweeps: 0,
    dispatchDecision: 'dispatched', dispatchReply: '已拆分科研目标。',
    ...overrides,
  };
  const requests = [];
  const timers = new Map();
  const cleared = [];
  const window = {};
  let timerId = 0;
  let intercept;

  function respond({method, path, body}) {
    const url = new URL(path, 'https://example.test');
    const segments = url.pathname.split('/').slice(1).map(decodeURIComponent);
    const [resource, id, action] = segments;
    const {tasks, approvals, logs} = state;
    const pending = approvals.filter(item => item.status === 'pending');
    if (method === 'GET' && resource === 'overview') return json({status: 'ok',
      counts: {running: tasks.filter(item => item.status === 'running').length, total: tasks.length},
      pending_approvals: pending.length, active_threads: tasks.length,
      watchdog: {running: true, sweeps: state.sweeps, last_sweep_at: state.sweeps ? TS : null, recent_actions: logs},
    });
    if (method === 'GET' && resource === 'tasks' && !id) {
      assert.equal(url.searchParams.get('limit'), '50');
      const filter = url.searchParams.get('status');
      return json({status: 'ok', tasks: tasks.filter(item => !filter || item.status === filter)});
    }
    if (method === 'GET' && resource === 'approvals') {
      return json({status: 'ok', approvals: url.searchParams.get('status') === 'pending' ? pending : approvals});
    }
    if (method === 'GET' && resource === 'tasks') return json({status: 'ok', task: tasks.find(item => item.task_id === id),
      messages: state.messages[id] || [], approvals: approvals.filter(item => item.task_id === id), watchdog_events: [],
    });
    if (method === 'POST' && resource === 'dispatch') {
      const created = state.dispatchDecision === 'dispatched' ? [
        task('new-1', {title: '代码审计', status: 'queued'}),
        task('new-2', {title: 'Rebuttal 大纲', status: 'queued'}),
      ] : [];
      tasks.unshift(...created);
      return json({status: 'ok', decision: state.dispatchDecision, reply_text: state.dispatchReply, tasks: created});
    }
    if (method === 'POST' && resource === 'approvals' && action === 'decide') {
      const item = approvals.find(row => row.approval_id === id);
      item.status = {approve: 'approved', reject: 'rejected', request_revision: 'revision_requested'}[body.decision];
      item.decision_note = body.note;
      const affected = tasks.find(row => row.task_id === item.task_id);
      if (affected) affected.status = {approve: 'completed', reject: 'cancelled', request_revision: 'running'}[body.decision];
      return json({status: 'ok', approval: item, task: affected});
    }
    if (method === 'POST' && resource === 'tasks' && action === 'cancel') {
      const affected = tasks.find(item => item.task_id === id);
      affected.status = 'cancelled';
      return json({status: 'ok', task: affected});
    }
    if (method === 'POST' && resource === 'threads' && action === 'message') {
      const affected = tasks.find(item => item.thread_id === id);
      const messages = state.messages[affected.task_id] ||= [];
      const message = {msg_id: 'message-' + messages.length, role: 'user', content: body.text, ts: TS};
      messages.push(message);
      return json({status: 'ok', task: affected, message});
    }
    if (method === 'GET' && resource === 'watchdog' && id === 'status') {
      return json({status: 'ok', running: true, sweeps: state.sweeps, last_sweep_at: state.sweeps ? TS : null, logs});
    }
    if (method === 'POST' && resource === 'watchdog' && id === 'sweep') {
      const action = {ts: TS, action: 'switch_model', task_id: 'a', detail: '切换到备用模型并恢复运行'};
      ++state.sweeps;
      logs.unshift(action);
      return json({status: 'ok', swept: 2, actions: [action]});
    }
    assert.fail(`意外请求 ${method} ${path}`);
  }

  vm.runInContext(source, ensureUtilInContext({
    window, document, AbortController,
    fetch(url, init) {
      assert.ok(url.startsWith(API));
      assert.equal(init.credentials, 'same-origin');
      assert.equal(init.cache, 'no-store');
      if (init.method === 'POST') assert.equal(init.headers['Content-Type'], 'application/json');
      const entry = {path: url.slice(API.length), method: init.method, signal: init.signal,
        body: init.body ? JSON.parse(init.body) : undefined};
      requests.push(entry);
      const handled = intercept?.(entry);
      if (handled) return handled;
      // 序列化快照模拟实际 JSON 响应，避免 mock 写入改变历史响应。
      const response = respond(entry);
      return response.json().then(data => json(JSON.parse(JSON.stringify(data)), response.status));
    },
    setInterval(fn, milliseconds) { timers.set(++timerId, {fn, milliseconds}); return timerId; },
    clearInterval(id) { cleared.push(id); timers.delete(id); },
  }));

  const modal = () => document.getElementById('superagent-modal');
  const find = id => document.getElementById('sa-' + id);
  const controls = action => modal().querySelectorAll('[data-sa-action]').filter(el => el.dataset.saAction === action);
  const control = (action, value) => controls(action).find(el => value === undefined || el.dataset.saValue === value);
  const card = id => find('approval-list').querySelectorAll('[data-sa-approval]').find(el => el.dataset.saApproval === id);
  const decide = (id, decision) => card(id).querySelectorAll('[data-sa-decision]').find(el => el.dataset.saDecision === decision);
  const post = path => requests.filter(row => row.method === 'POST' && row.path === path);
  // 共用 DOM 装置不执行按钮的表单默认动作，显式触发表单的 submit。
  const submit = name => {
    const form = find(name + '-form');
    assert.equal(form.querySelector('button')?.isConnected, true);
    return form.emit('submit');
  };
  return {panel: window.SuperAgentConsole, modal, find, controls, control, card, decide, post, submit, requests,
    state, document, trigger, timers, cleared, intercept: handler => { intercept = handler; }};
}

test('打开自动拉取三份快照并轮询，关闭清理定时器并丢弃之前的响应', async () => {
  const h = harness();
  assert.deepEqual(Object.keys(h.panel), ['open', 'close', 'refresh', 'dispatchGoal', 'decideApproval',
    'sendThreadFollowUp', 'runWatchdogSweep', 'getState', 'mountTopbar', 'refreshTopbarBadge']);
  const opening = h.panel.open();
  assert.equal(h.panel.open(), opening);
  await opening;
  assert.deepEqual(h.requests.map(row => row.path), ['/overview', '/tasks?status=&limit=50', '/approvals?status=pending']);
  assert.equal(h.modal().open, true);
  assert.equal(h.find('pending-approvals').textContent, '1');
  assert.equal(h.find('running-count').textContent, '1');
  assert.equal(h.find('router-status').textContent, '总控服务可达 · 路由配置未声明');
  assert.match(h.find('task-list').textContent, /推理加速论文调研[\s\S]*git_worktree[\s\S]*ollama \/ qwen3.6:27b[\s\S]*1,250 Token[\s\S]*核对引文/);
  assert.match(h.find('task-list').textContent, /sandbox_dir/);
  assert.equal(h.find('tab-router')['aria-selected'], 'true');
  const [timer] = h.timers.values();
  assert.equal(h.timers.size, 1);
  assert.equal(timer.milliseconds, 5000);
  timer.fn();
  assert.equal(h.requests.length, 6);
  await new Promise(setImmediate);

  const late = deferred();
  h.intercept(row => row.path === '/overview' ? late.promise : null);
  const pending = h.panel.refresh();
  const detachedBadge = h.find('pending-approvals');
  const slowerRequest = h.requests.findLast(row => row.path === '/overview');
  await h.modal().emit('keydown', {key: 'Escape'});
  assert.equal(h.modal(), null);
  assert.equal(h.timers.size, 0);
  assert.deepEqual(h.cleared, [1]);
  assert.equal(slowerRequest.signal.aborted, true);
  assert.equal(h.document.activeElement, h.trigger);
  assert.equal(h.panel.getState().open, false);
  timer.fn();
  assert.equal(h.requests.length, 9);

  h.intercept(null);
  await h.panel.open();
  late.resolve(json({status: 'ok', pending_approvals: 99}));
  await pending;
  assert.equal(detachedBadge.textContent, '1');
  assert.equal(h.find('pending-approvals').textContent, '1');
  assert.equal(h.document.querySelectorAll('style').length, 1);
  await h.modal().emit('click', {clientX: 110, clientY: 110});
  assert.ok(h.modal());
  await h.modal().emit('click', {clientX: 0, clientY: 0});
  assert.equal(h.modal(), null);
  assert.deepEqual(h.cleared, [1, 2]);
});

test('Router 示例与多任务派发，四类决策和 Worker 筛选、取消', async () => {
  const h = harness({tasks: [task('a'), task('failed', {title: '出错 Worker', status: 'failed'}),
    task('attention', {title: '等待人工处理 Worker', status: 'needs_attention'})]});
  await h.panel.open({project_id: 'project-a', thread_id: 'entry-thread'});
  assert.equal(h.find('auto-split').checked, true);
  assert.equal(h.controls('example').length, 3);
  await h.control('example', '0').emit('click');
  const goal = h.find('dispatch-input').value;
  assert.match(goal, /论文.*审计.*Rebuttal/);
  await h.submit('dispatch');
  assert.deepEqual(h.post('/dispatch')[0].body,
    {text: goal, channel: 'web_ui', thread_id: 'entry-thread', project_id: 'project-a', auto_split: true});
  assert.match(h.find('dispatch-feedback').textContent, /派发 2 个并行 Worker[\s\S]*已拆分科研目标/);
  assert.match(h.find('task-list').textContent, /代码审计[\s\S]*Rebuttal 大纲/);

  for (const [decision, label] of [['direct_reply', 'Router 直答'], ['thread_routed', '已发送到现有 Worker 线程'],
    ['ignored_noise', 'Router 已忽略这条消息']]) {
    h.state.dispatchDecision = decision;
    h.state.dispatchReply = 'Router 消息';
    h.find('auto-split').checked = false;
    await h.panel.dispatchGoal('测试决策');
    assert.equal(h.post('/dispatch').at(-1).body.auto_split, false);
    assert.equal(h.find('dispatch-feedback').textContent, label + '\nRouter 消息');
  }
  await h.control('task-filter', 'attention').emit('click');
  assert.match(h.find('task-list').textContent, /出错 Worker[\s\S]*等待人工处理 Worker/);
  assert.doesNotMatch(h.find('task-list').textContent, /代码审计/);
  await h.control('task-filter', '').emit('click');
  await h.control('cancel-task', 'new-1').emit('click');
  assert.deepEqual(h.post('/tasks/new-1/cancel')[0].body, {});
  assert.match(h.find('task-list').textContent, /已取消[\s\S]*代码审计/);
  assert.equal(h.control('cancel-task', 'new-1'), undefined);
});

test('收件箱集中审批，空批注拦截、打回原 Worker、拒绝和历史切换', async () => {
  const h = harness({approvals: [approval('first', 'a'), approval('rev', 'b', {risk_level: 'medium'}),
    approval('reject', 'c', {risk_level: 'low'})]});
  await h.panel.open();
  await h.find('pending-approvals').emit('click');
  assert.equal(h.find('tab-approvals')['aria-selected'], 'true');
  assert.match(h.card('first').textContent, /高风险[\s\S]*720 Token[\s\S]*拟更新基线指标/);
  assert.equal(h.card('first').querySelectorAll('details').length, 2);
  await h.decide('first', 'approve').emit('click');
  assert.deepEqual(h.post('/approvals/first/decide')[0].body, {decision: 'approve', note: ''});
  assert.equal(h.card('first'), undefined);
  assert.equal(h.find('pending-approvals').textContent, '2');

  const note = h.card('rev').querySelector('textarea');
  note.value = '   ';
  await h.decide('rev', 'request_revision').emit('click');
  assert.equal(h.post('/approvals/rev/decide').length, 0);
  assert.match(h.find('approval-feedback').textContent, /填写修改意见/);
  assert.equal(h.document.activeElement, note);
  note.value = '  补上基线误差条  ';
  note.setSelectionRange(3, 6);
  await note.emit('input');
  h.card('rev').querySelector('details').open = true;
  h.state.approvals[1].summary = '更新后的审批摘要';
  await h.panel.refresh();
  const refreshed = h.card('rev').querySelector('textarea');
  assert.equal(refreshed.value, note.value);
  assert.equal(h.document.activeElement, refreshed);
  assert.equal(refreshed.selectionStart, 3);
  assert.equal(h.card('rev').querySelector('details').open, true);
  await h.decide('rev', 'request_revision').emit('click');
  assert.deepEqual(h.post('/approvals/rev/decide')[0].body, {decision: 'request_revision', note: '补上基线误差条'});
  assert.equal(h.card('rev'), undefined);
  assert.match(h.find('approval-feedback').textContent, /送回原 Worker/);

  await h.decide('reject', 'reject').emit('click');
  assert.deepEqual(h.post('/approvals/reject/decide')[0].body, {decision: 'reject', note: ''});
  assert.match(h.find('approval-list').textContent, /暂无待审批/);
  assert.equal(h.find('pending-approvals').textContent, '0');
  await h.control('approval-filter', '').emit('click');
  assert.match(h.card('rev').textContent, /已打回[\s\S]*补上基线误差条/);
  assert.equal(h.decide('first', 'approve'), undefined);
  await h.find('pending-approvals').emit('click');
  assert.equal(h.control('approval-filter', 'pending')['aria-pressed'], 'true');
  assert.equal(h.card('first'), undefined);
});

test('打开 Worker 详情，以线程 ID 追问并刷新包含各角色的时间线', async () => {
  const h = harness({tasks: [task('a', {thread_id: 'worker / alpha?1'})], messages: {a: [
    {msg_id: 'w', role: 'worker', content: '已核对引用', ts: TS},
    {msg_id: 'd', role: 'watchdog', content: '已恢复', ts: TS},
    {msg_id: 'p', role: 'approval', content: '已批准', ts: TS},
  ]}});
  await h.panel.open();
  await h.control('enter-thread', 'a').emit('click');
  assert.equal(h.find('tab-thread')['aria-selected'], 'true');
  assert.equal(h.panel.getState().threadId, 'worker / alpha?1');
  assert.equal(h.requests.filter(row => row.path === '/tasks/a').length, 1);
  assert.match(h.find('thread-detail').textContent, /三篇论文已核对[\s\S]*文献清单[\s\S]*引用条目/);
  assert.deepEqual(h.find('thread-detail').querySelectorAll('.sa-message').map(el => el.className.split(' ').at(-1)),
    ['sa-success', 'sa-warning', 'sa-neutral']);
  h.find('thread-input').value = '请列出基线参数';
  await h.submit('thread');
  assert.deepEqual(h.post('/threads/worker%20%2F%20alpha%3F1/message')[0].body, {text: '请列出基线参数'});
  assert.equal(h.requests.filter(row => row.path === '/tasks/a').length, 2);
  assert.equal(h.find('thread-input').value, '');
  const messages = h.find('thread-detail').querySelectorAll('.sa-message');
  assert.equal(messages.length, 4);
  assert.match(messages.at(-1).textContent, /我[\s\S]*请列出基线参数/);
});

test('待审批的线程保留追问草稿并引导到收件箱，避免被服务端自动打回', async () => {
  const h = harness();
  await h.panel.open();
  await h.control('enter-thread', 'b').emit('click');
  assert.equal(h.find('thread-send').disabled, true);
  assert.equal(h.find('thread-approval').hidden, false);
  h.find('thread-input').value = '请说明基线来源';
  await h.panel.sendThreadFollowUp();
  assert.equal(h.post('/threads/thread-b/message').length, 0);
  await h.panel.dispatchGoal('请说明基线来源', {thread_id: 'thread-b'});
  assert.equal(h.post('/dispatch').length, 0);
  await h.find('thread-approval').querySelector('button').emit('click');
  assert.equal(h.panel.getState().tab, 'approvals');
  await h.decide('first', 'approve').emit('click');
  await h.find('tab-thread').emit('click');
  assert.equal(h.find('thread-send').disabled, false);
  assert.equal(h.find('thread-approval').hidden, true);
  assert.equal(h.find('thread-input').value, '请说明基线来源');
});

test('Watchdog 立即巡检刷新状态并显示恢复日志', async () => {
  const h = harness();
  await h.panel.open();
  await h.find('tab-watchdog').emit('click');
  assert.equal(h.requests.filter(row => row.path === '/watchdog/status').length, 1);
  assert.match(h.find('watchdog-status').textContent, /运行中[\s\S]*累计巡检0[\s\S]*暂无巡检记录/);
  await h.find('sweep').emit('click');
  assert.equal(h.post('/watchdog/sweep').length, 1);
  assert.match(h.find('sweep-feedback').textContent, /检查 2 项 · 执行 1 个动作/);
  assert.match(h.find('watchdog-status').textContent, /累计巡检1[\s\S]*switch_model[\s\S]*切换到备用模型并恢复运行/);
  assert.match(h.find('watchdog-status').textContent, /历史告警与恢复日志/);
  assert.equal(h.panel.getState().watchdog.last_sweep_at, TS);
  await h.find('sweep-header').emit('click');
  assert.equal(h.post('/watchdog/sweep').length, 2);
});

test('任务标题、属性、审批产物、Diff 和线程消息均安全显示为文本', async () => {
  const dangerousId = 'id" autofocus="x';
  const h = harness({
    tasks: [task(dangerousId, {title: XSS, result_markdown: XSS, diff_text: XSS}),
      task('review', {status: 'waiting_approval'})],
    approvals: [approval('xss', 'review', {summary: XSS, diff_preview: XSS, artifacts: [XSS]})],
  });
  await h.panel.open();
  assert.ok(html.get(h.find('task-list')).includes(ESCAPED));
  assert.match(html.get(h.find('task-list')), /data-sa-task="id&quot; autofocus=&quot;x"/);
  assert.ok(html.get(h.find('approval-list')).includes(ESCAPED));
  assert.match(h.find('approval-list').textContent, /<script>/);
  await h.control('enter-thread', dangerousId).emit('click');
  assert.equal(h.find('thread-detail').querySelectorAll('pre').length, 2);
  assert.ok(h.find('thread-detail').querySelectorAll('pre').every(el => el.textContent === XSS));
  h.find('thread-input').value = XSS;
  await h.submit('thread');
  assert.equal(h.post('/threads/' + encodeURIComponent('thread-' + dangerousId) + '/message')[0].body.text, XSS);
  assert.equal(h.find('thread-detail').querySelector('.sa-message').querySelector('p').textContent, XSS);
  assert.ok(html.get(h.find('thread-detail')).includes(ESCAPED));
  assert.equal(h.modal().querySelectorAll('img, script').length, 0);
});

test('迟到的轮询和旧线程详情不会覆盖较新的界面', async () => {
  const h = harness();
  await h.panel.open();
  const overview = deferred();
  h.intercept(row => row.path === '/overview' ? overview.promise : null);
  const earlyRefresh = h.panel.refresh();
  const oldRequest = h.requests.findLast(row => row.path === '/overview');
  h.intercept(null);
  h.state.approvals.push(approval('second', 'a'));
  await h.panel.refresh();
  assert.equal(oldRequest.signal.aborted, true);
  overview.resolve(json({status: 'ok', pending_approvals: 99}));
  await earlyRefresh;
  assert.equal(h.find('pending-approvals').textContent, '2');

  const thread = deferred();
  h.intercept(row => row.path === '/tasks/a' ? thread.promise : null);
  const opening = h.control('enter-thread', 'a').emit('click');
  const oldThread = h.requests.findLast(row => row.path === '/tasks/a');
  h.find('thread-input').value = '留给线程 A 的草稿';
  h.find('thread-select').value = 'thread-b';
  await h.find('thread-select').emit('change');
  assert.equal(oldThread.signal.aborted, true);
  thread.resolve(json({status: 'ok', task: task('a', {title: '过期线程 A'})}));
  await opening;
  assert.equal(h.panel.getState().threadId, 'thread-b');
  assert.match(h.find('thread-detail').textContent, /补充复现实验/);
  assert.doesNotMatch(h.find('thread-detail').textContent, /过期线程/);
  assert.equal(h.find('thread-input').value, '');
  h.intercept(null);
  h.find('thread-select').value = 'thread-a';
  await h.find('thread-select').emit('change');
  assert.equal(h.find('thread-input').value, '留给线程 A 的草稿');
});

test('审批写入成功后，提交前发起的待审批快照无法恢复旧卡片', async () => {
  const h = harness();
  await h.panel.open();
  await h.find('inbox').emit('click');
  const pending = deferred();
  const oldApproval = {...h.state.approvals[0]};
  h.intercept(row => row.path === '/approvals?status=pending' ? pending.promise : null);
  const oldRefresh = h.panel.refresh();
  const stale = h.requests.findLast(row => row.path === '/approvals?status=pending');
  h.intercept(null);
  await h.decide('first', 'approve').emit('click');
  assert.equal(stale.signal.aborted, true);
  pending.resolve(json({status: 'ok', approvals: [oldApproval]}));
  await oldRefresh;
  assert.equal(h.card('first'), undefined);
  assert.equal(h.find('pending-approvals').textContent, '0');
});

test('服务暂不可用时显示错误，保留派单目标并在刷新后恢复', async () => {
  const h = harness();
  h.intercept(row => row.path === '/overview' || row.path === '/dispatch' ? json({detail: '服务暂不可用'}, 503) : null);
  await h.panel.open();
  assert.equal(h.find('router-status').textContent, '连接失败');
  assert.match(h.find('load-feedback').textContent, /服务暂不可用/);
  h.find('dispatch-input').value = '文献调研';
  await h.submit('dispatch');
  assert.equal(h.find('dispatch-input').value, '文献调研');
  assert.match(h.find('dispatch-feedback').textContent, /操作未完成/);
  assert.equal(h.find('dispatch-submit').disabled, false);
  h.intercept(null);
  await h.panel.refresh();
  assert.equal(h.find('router-status').textContent, '总控服务可达 · 路由配置未声明');
  assert.equal(h.find('load-feedback').textContent, '');
});

test('路由器状态按 router_configured 如实区分在线、未配置与未声明', async () => {
  const h = harness();
  h.intercept(({path}) => path === '/overview'
    ? json({status: 'ok', router_configured: false, counts: {running: 0}, pending_approvals: 0})
    : null);
  await h.panel.open();
  assert.equal(h.find('router-status').textContent, '未配置路由器（仅本地任务）');

  h.intercept(({path}) => path === '/overview'
    ? json({status: 'ok', router_configured: true, counts: {running: 0}, pending_approvals: 0})
    : null);
  await h.panel.refresh();
  assert.equal(h.find('router-status').textContent, '在线');

  h.intercept(null);
  await h.panel.refresh();
  assert.equal(h.find('router-status').textContent, '总控服务可达 · 路由配置未声明');
});

test('Track 1 的计数与巡检回执可读取，累计巡检缺失时显示未知值', async () => {
  const h = harness();
  const action = {action: 'auto_recovered', from_provider: 'minimax_code', to_provider: 'ollama'};
  h.intercept(({path}) => {
    if (path === '/overview') return json({status: 'ok', running_count: 3, pending_approval_count: 2});
    if (path === '/watchdog/status') return json({status: 'ok', running: true,
      last_sweep_ts: Date.parse(TS) / 1000, recent_log: [action]});
    if (path === '/watchdog/sweep') return json({status: 'ok', checked: 3, actions: [action]});
    return null;
  });
  await h.panel.open();
  assert.equal(h.find('running-count').textContent, '3');
  assert.equal(h.find('pending-approvals').textContent, '2');
  assert.equal(h.find('watchdog-state').textContent, '运行中');
  await h.find('tab-watchdog').emit('click');
  assert.match(h.find('watchdog-status').textContent, /累计巡检—[\s\S]*自动恢复[\s\S]*minimax_code → ollama/);
  await h.find('sweep').emit('click');
  assert.match(h.find('sweep-feedback').textContent, /检查 3 项 · 执行 1 个动作/);
});
