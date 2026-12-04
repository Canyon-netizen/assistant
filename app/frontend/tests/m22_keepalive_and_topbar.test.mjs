import assert from 'node:assert/strict';
import test from 'node:test';
import {harness, settle} from './helpers/studio-shell.mjs';

const overviewPath = '/api/superagent/overview';
const approvalsPath = '/api/superagent/approvals';
const timer = (h, delay) => [...h.intervals.values()].find(entry => entry.delay === delay);
const current = h => h.window.StudioHost.current()?.id;
const action = (root, prefix, name) => root.querySelector('[data-' + prefix + '-action="' + name + '"]');
const tabFor = (h, panel) => h.el('studio-keepalive-bar').querySelector('[aria-controls="' + panel + '"]');
const closeFor = tab => tab.parentNode.querySelector('.ra-studio-tab-close');

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

test('在论文精修、总控和今天之间往返保留输入节点，暂停并恢复总控轮询', async () => {
  const late = deferred();
  let block = false;
  const approval = {approval_id: 'a1', status: 'pending', title: '审阅结果'};
  const h = harness({answer(path) {
    if (path === overviewPath) return block ? late.promise : {status: 'ok', pending_approval_count: 1};
    if (path === approvalsPath) return {status: 'ok', approvals: [approval]};
  }});
  const {PaperStudio, SuperAgentConsole, StudioHost} = h.window;
  assert.equal(h.el('studio-keepalive-bar'), null);
  PaperStudio.open();
  await settle();
  const paper = h.el('ps-editor');
  paper.value = '  未保存的摘要\n第二段  ';
  await paper.emit('input');
  await SuperAgentConsole.open({initialTab: 'approvals'});
  assert.equal(PaperStudio.isOpen(), false);
  assert.equal(StudioHost.isKept('paper'), true);
  const dispatch = h.el('sa-dispatch-input');
  dispatch.value = '  待派发的科研目标\n  ';
  const thread = h.el('sa-thread-input');
  thread.value = '未发送的追问';
  const note = h.el('sa-approval-list').querySelector('[data-sa-note="a1"]');
  note.value = '待补充的审批批注';
  await note.emit('input');

  block = true;
  const initialPoll = timer(h, 5000);
  initialPoll.callback();
  const read = h.calls.filter(call => call.url === overviewPath).at(-1);
  assert.equal(read.signal.aborted, false);
  h.window.setActivity('home');
  assert.equal(h.document.body.dataset.activeView, 'home');
  assert.equal(SuperAgentConsole.getState().open, false);
  assert.equal(StudioHost.isKept('superagent'), true);
  assert.equal(h.el('superagent-modal').hidden, true);
  assert.equal(read.signal.aborted, true);
  assert.equal(timer(h, 5000), undefined);
  const requests = h.calls.length;
  initialPoll.callback();
  assert.equal(h.calls.length, requests);
  block = false;
  late.resolve({status: 'ok', pending_approval_count: 99});
  await settle();
  assert.equal(SuperAgentConsole.getState().overview.pending_approval_count, 1);

  PaperStudio.open();
  assert.equal(h.el('ps-editor'), paper);
  assert.equal(paper.value, '  未保存的摘要\n第二段  ');
  await SuperAgentConsole.open();
  assert.equal(h.el('sa-dispatch-input'), dispatch);
  assert.equal(dispatch.value, '  待派发的科研目标\n  ');
  assert.equal(h.el('sa-thread-input'), thread);
  assert.equal(thread.value, '未发送的追问');
  assert.equal(h.el('sa-approval-list').querySelector('[data-sa-note="a1"]'), note);
  assert.equal(note.value, '待补充的审批批注');
  assert.equal(SuperAgentConsole.getState().tab, 'approvals');
  assert.equal(SuperAgentConsole.getState().open, true);
  assert.ok(timer(h, 5000));
  assert.notEqual(timer(h, 5000), initialPoll);
  const priorReads = h.calls.filter(call => call.url === overviewPath).length;
  timer(h, 5000).callback();
  await settle();
  assert.equal(h.calls.filter(call => call.url === overviewPath).length, priorReads + 1);
});

test('标签支持点击和方向键，后台关闭保持当前页，主动关闭按最近使用顺序恢复', async () => {
  const h = harness();
  const {StudioHost, PaperStudio, SuperAgentConsole, MultiOptionStudio, TokenEfficiencyPanel} = h.window;
  h.window.setActivity('chat');
  PaperStudio.open();
  await SuperAgentConsole.open();
  MultiOptionStudio.open();
  await TokenEfficiencyPanel.open();
  const bar = h.el('studio-keepalive-bar');
  const paper = tabFor(h, 'ra-paper-studio-modal');
  const agent = tabFor(h, 'superagent-modal');
  const multi = tabFor(h, 'multi-option-modal');
  const token = tabFor(h, 'token-efficiency-modal');
  assert.equal(bar.hidden, false);
  assert.equal(bar.getAttribute('role'), 'tablist');
  assert.deepEqual(bar.querySelectorAll('[role="tab"]'), [paper, agent, multi, token]);
  assert.equal(closeFor(agent).getAttribute('aria-label'), '关闭 SuperAgent 总控');
  assert.equal(token.getAttribute('aria-selected'), 'true');
  assert.equal(token.tabIndex, 0);
  assert.equal(multi.tabIndex, -1);
  await agent.emit('click');
  assert.equal(current(h), 'superagent');
  assert.equal(token.getAttribute('aria-selected'), 'false');
  h.key(agent, 'ArrowLeft');
  assert.equal(current(h), 'paper');
  assert.equal(h.document.activeElement, paper);
  assert.equal(StudioHost.listKept().find(entry => entry.active).id, 'paper');

  const multiRoot = h.el('multi-option-modal');
  await closeFor(multi).emit('click');
  assert.equal(current(h), 'paper');
  assert.equal(multiRoot.isConnected, false);
  assert.equal(StudioHost.isKept('multi-option'), false);
  await closeFor(paper).emit('click');
  assert.equal(current(h), 'superagent');
  assert.equal(agent.getAttribute('aria-selected'), 'true');
  assert.equal(h.el('ra-paper-studio-modal'), null);
  await h.click('sa-close');
  assert.equal(current(h), 'token-efficiency');
  await closeFor(token).emit('click');
  assert.equal(StudioHost.current(), null);
  assert.equal(StudioHost.listKept().length, 0);
  assert.equal(h.document.body.dataset.activeView, 'chat');
  assert.equal(bar.hidden, true);
  assert.equal(h.el('studio-canvas-stack').children.length, 0);
});

test('侧栏总控在待审时直达审批，审批后立即刷新徽标，正常打开时显示路由', async () => {
  const stale = deferred();
  let pending = 2, running = 3, holdPoll = false;
  const approvals = [
    {approval_id: 'a1', status: 'pending', title: '审批一'},
    {approval_id: 'a2', status: 'pending', title: '审批二'},
  ];
  const h = harness({autoSidebarBadges: true, answer(path, opts) {
    if (path === overviewPath) return holdPoll ? stale.promise : {status: 'ok',
      pending_approval_count: pending, running_count: running};
    if (path === approvalsPath) return {status: 'ok', approvals: approvals.filter(row => row.status === 'pending')};
    if (path === approvalsPath + '/a1/decide') {
      assert.equal(JSON.parse(opts.body).decision, 'approve');
      --pending;
      approvals[0].status = 'approved';
      return {status: 'ok', approval: approvals[0]};
    }
  }});
  const {SuperAgentConsole} = h.window;
  await settle();
  const pill = h.el('nav-studio-control');
  const badge = h.el('nav-sa-badge');
  assert.equal(h.el('tabbar'), null);
  assert.equal(h.el('nav-studio-gpu').nextSibling, pill);
  assert.equal(SuperAgentConsole.mountTopbar(), pill);
  assert.equal(h.calls.filter(call => call.url === overviewPath).length, 1);
  assert.equal(badge.hidden, false);
  assert.equal(badge.dataset.alert, 'true');
  assert.equal(badge.textContent, '待审 2');
  assert.equal(pill.dataset.pending, '2');
  h.clickNav(pill.id);
  await settle();
  assert.equal(SuperAgentConsole.getState().tab, 'approvals');
  assert.equal(h.el('sa-panel-approvals').hidden, false);

  holdPoll = true;
  timer(h, 30000).callback();
  holdPoll = false;
  const card = h.el('sa-approval-list').querySelector('[data-sa-approval="a1"]');
  await card.querySelector('[data-sa-decision="approve"]').emit('click');
  assert.equal(badge.textContent, '待审 1');
  stale.resolve({status: 'ok', pending_approval_count: 2, running_count: 3});
  await settle();
  assert.equal(badge.textContent, '待审 1');

  pending = 0;
  await SuperAgentConsole.refreshTopbarBadge();
  assert.equal(badge.hidden, true);
  assert.equal(badge.textContent, '');
  assert.equal(badge.dataset.alert, 'false');
  assert.equal(pill.dataset.pending, '0');
  SuperAgentConsole.close();
  h.clickNav(pill.id);
  await settle();
  assert.equal(SuperAgentConsole.getState().tab, 'router');
  assert.equal(h.el('sa-panel-router').hidden, false);
  running = 0;
  await SuperAgentConsole.refreshTopbarBadge();
  assert.equal(badge.hidden, true);
  assert.equal(badge.textContent, '');

  const reads = h.calls.length;
  const poll = timer(h, 30000);
  h.document.visibilityState = 'hidden';
  await h.document.emit('visibilitychange');
  assert.equal(timer(h, 30000), undefined);
  poll.callback();
  assert.equal(h.calls.length, reads);
  h.document.visibilityState = 'visible';
  await h.document.emit('visibilitychange');
  assert.equal(h.calls.length, reads + 1);
  pill.remove();
  timer(h, 30000).callback();
  assert.equal(timer(h, 30000), undefined);
  assert.equal(h.calls.length, reads + 1);
});

test('总控和 Token 效率页的工具入口调用对应工作台', async () => {
  const h = harness();
  const calls = [];
  h.window.AgentHub = {
    openStudio: () => calls.push('AgentHub.openStudio'),
    openAnalytics: () => calls.push('AgentHub.openAnalytics'),
  };
  h.window.MultiOptionStudio.open = () => calls.push('MultiOptionStudio.open');
  h.window.BudgetRelayUI = {openStudio: () => calls.push('BudgetRelayUI.openStudio')};

  await h.window.SuperAgentConsole.open();
  const agent = h.el('superagent-modal');
  await action(agent, 'sa', 'open-agent-hub').emit('click');
  await action(agent, 'sa', 'open-multi-option').emit('click');
  await h.window.TokenEfficiencyPanel.open();
  const efficiency = h.el('token-efficiency-modal');
  await action(efficiency, 'te', 'open-budget-relay').emit('click');
  await action(efficiency, 'te', 'open-analytics').emit('click');
  assert.deepEqual(calls, ['AgentHub.openStudio', 'MultiOptionStudio.open', 'BudgetRelayUI.openStudio', 'AgentHub.openAnalytics']);
});

test('暂停 Token 效率读取时保留时间范围和已绘制的指标，恢复后忽略过期响应', async () => {
  const stale = deferred();
  const fresh = deferred();
  const snapshot = summary => ({overview: {calls_total: 1}, efficiency_score: {score: 81, summary}});
  let next = snapshot('当前统计');
  const h = harness({answer(path) {
    if (path === '/api/efficiency/summary') return next;
  }});
  const {TokenEfficiencyPanel, StudioHost} = h.window;
  await TokenEfficiencyPanel.open();
  const range = h.el('token-efficiency-modal').querySelector('[data-te-days="7"]');
  await range.emit('click');
  const chart = h.el('te-content').firstChild;
  assert.match(h.el('te-content').textContent, /当前统计/);

  next = stale.promise;
  const interrupted = TokenEfficiencyPanel.refresh();
  const request = h.calls.at(-1);
  h.window.setActivity('chat');
  assert.equal(request.signal.aborted, true);
  assert.equal(StudioHost.isKept('token-efficiency'), true);
  assert.equal(h.el('te-content').firstChild, chart);
  assert.equal(range.getAttribute('aria-pressed'), 'true');

  next = fresh.promise;
  const resumed = TokenEfficiencyPanel.open();
  assert.match(h.calls.at(-1).url, /days=7$/);
  assert.equal(h.el('te-content').firstChild, chart);
  stale.resolve(snapshot('过期统计'));
  await interrupted;
  assert.match(h.el('te-content').textContent, /当前统计/);
  fresh.resolve(snapshot('更新后的统计'));
  await resumed;
  assert.match(h.el('te-content').textContent, /更新后的统计/);
});

test('切离总控时保留已发出的审批，审批回执只刷新侧栏概览', async () => {
  const receipt = deferred();
  let pending = 1;
  const approval = {approval_id: 'a1', status: 'pending'};
  const h = harness({autoSidebarBadges: true, async answer(path) {
    if (path === overviewPath) return {status: 'ok', pending_approval_count: pending};
    if (path === approvalsPath) return {status: 'ok', approvals: pending ? [approval] : []};
    if (path === approvalsPath + '/a1/decide') {
      await receipt.promise;
      pending = 0;
      return {status: 'ok', approval: {...approval, status: 'approved'}};
    }
  }});
  const {SuperAgentConsole} = h.window;
  await SuperAgentConsole.open({initialTab: 'approvals'});
  assert.equal(h.el('nav-sa-badge').textContent, '待审 1');
  const decision = SuperAgentConsole.decideApproval('a1', 'approve');
  const post = h.calls.at(-1);
  assert.equal(post.method, 'POST');
  h.window.setActivity('home');
  assert.equal(post.signal.aborted, false);
  const previousRequests = h.calls.length;
  receipt.resolve();
  await decision;
  assert.equal(h.document.body.dataset.activeView, 'home');
  assert.equal(h.el('nav-sa-badge').hidden, true);
  assert.deepEqual(h.calls.slice(previousRequests).map(call => call.url), [overviewPath]);
  assert.equal(timer(h, 5000), undefined);
});
