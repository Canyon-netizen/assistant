import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/proactive-client.js', import.meta.url), 'utf8');
const matrixSource = readFileSync(new URL('../js/paper-matrix.js', import.meta.url), 'utf8');
const workflowSource = readFileSync(new URL('../js/workflow-client.js', import.meta.url), 'utf8');
const API = '/api/proactive';
const DAY = '2026-11-25';
const TASK = 'b'.repeat(32);
const TASK_URL = API + '/task-reminders?include_completed=true';
const EVENTS = [
  { type: 'chat', ref: 'session-a', title: '讨论实验设计', text: '讨论实验设计 · 用户 2 条 / 助手 1 条消息' },
  { type: 'task_created', ref: TASK, title: '补做消融实验', text: '创建任务：补做消融实验' },
  { type: 'task_completed', ref: TASK, title: '补做消融实验', text: '完成任务：补做消融实验' },
  { type: 'task_deleted', ref: 'removed', title: '旧任务', text: '删除任务：旧任务' },
  { type: 'workflow_ok', ref: 'run-a', title: 'paper_deep_read', text: '执行完成：精读工作流' },
  { type: 'workflow_failed', ref: 'run-b', title: 'paper.deep_read-1', text: '执行失败：旧工作流' },
  { type: 'search', text: '归档的检索记录' },
].map(event => ({ ...event, date: DAY, ts: 1795593600 }));

function report(kind, fields = {}) {
  const weekly = kind === 'weekly';
  const date = weekly ? '2026-11-23' : DAY;
  return {
    kind, status: 'ok', module_status: 'ok', date, period_start: date,
    ...(weekly ? { week_start: date, period_end: '2026-11-29' } : { period_end: date }),
    summary: '已记录对话 1 个、完成任务 1 个',
    scope: '本地对话、任务历史和科研运行',
    total_items: EVENTS.length, days: 1,
    metrics: { conversations: 1, user_messages: 2, assistant_messages: 1, tasks_completed: 1 },
    by_type: Object.fromEntries(EVENTS.map(event => [event.type, 1])),
    items: EVENTS.map(event => event.type + ': ' + event.text), events: EVENTS,
    ...fields,
  };
}

const response = (data, status = 200) => ({
  ok: status >= 200 && status < 300, status,
  json: async () => structuredClone(data), text: async () => JSON.stringify(data),
});

function deferred() {
  let resolve;
  const promise = new Promise(complete => { resolve = complete; });
  return { promise, resolve };
}

async function harness(handler = () => undefined, { withWorkflow = false } = {}) {
  const document = new Element('document');
  document.hidden = true;
  document.body = new Element('body');
  document.body.append = node => document.body.appendChild(node);
  document.appendChild(document.body);
  const root = new Element();
  root.id = 'proactive-list';
  document.body.appendChild(root);
  const input = new Element('textarea');
  input.id = 'input';
  document.body.appendChild(input);
  document.getElementById = id => walk(document).find(node => node.id === id) || null;
  document.createElement = tag => new Element(tag);
  const calls = [], toasts = [], routes = [], copied = [], timers = [];
  const Chat = { toast: (text, kind) => toasts.push({ text, kind }) };
  const window = {
    Chat,
    setInterval() {},
    setActivity: name => routes.push(['view', name]),
    loadSession: id => { routes.push(['session', id]); return true; },
    WorkflowClient: {
      openRun: id => routes.push(['run', id]),
      openInCanvas: (name, copy) => routes.push(['canvas', name, copy]),
      prepareTask: task => routes.push(['task workflow', task.id]),
    },
  };
  const navigator = { clipboard: { writeText: async text => { copied.push(text); } } };
  let inputEvents = 0;
  input.focus = () => { document.activeElement = input; };
  input.dispatchEvent = event => { if (event.type === 'input' && event.bubbles) inputEvents++; };
  const context = ensureUtilInContext(vm.createContext({
    document, window, navigator, Event, console,
    setTimeout: callback => timers.push(callback),
    fetch: async (url, options) => {
      calls.push({ url, options });
      const supplied = await handler(url, options);
      if (supplied) return supplied;
      if (url.startsWith(API + '/reports?')) return response({ status: 'ok', reports: [] });
      if (url.startsWith(API + '/daily-report')) return response(report('daily'));
      if (url.startsWith(API + '/weekly-report')) return response(report('weekly'));
      if (url === TASK_URL) {
        return response({ status: 'ok', tasks: [
          { id: 'other', title: '另一项任务', status: 'pending', due_at: 1795593600 },
          { id: TASK, title: '补做消融实验', status: 'completed', due_at: 1795593600 },
        ] });
      }
      throw new Error('未提供测试响应：' + url);
    },
  }));
  vm.runInContext(matrixSource, context);
  vm.runInContext(source, context);
  if (withWorkflow) {
    const list = new Element();
    list.id = 'wf-list';
    document.body.appendChild(list);
    Chat.setActivity = name => {
      window.setActivity(name);
      return window.WorkflowClient.refresh();
    };
    vm.runInContext(workflowSource, context);
  }
  await document.emit('DOMContentLoaded');
  const all = selector => document.querySelectorAll(selector);
  const one = selector => document.querySelector(selector);
  const cards = () => all('.pro-daily-item');
  const click = async selector => {
    const button = one(selector);
    assert.ok(button, '找不到操作入口 ' + selector);
    await button.emit('click');
  };
  return { api: window.ProactiveClient, document, window, navigator, input, calls, toasts,
    routes, copied, timers, all, one, cards, click, inputEvents: () => inputEvents };
}

for (const kind of ['daily', 'weekly']) {
  test(`${kind} 渲染真实事件入口，删除任务与非法画布名称没有失效按钮`, async () => {
    const h = await harness();
    await h.api.switchTab(kind);
    assert.equal(h.cards().length, EVENTS.length);
    assert.equal(h.one('[data-report-session]').dataset.reportSession, 'session-a');
    assert.equal(h.one('[data-report-session]').textContent, '💬 打开对话');
    assert.equal(h.one('[data-report-task]').dataset.reportTask, TASK);
    assert.equal(h.one('[data-report-task-wf]').textContent, '▶ 配置工作流');
    const removed = h.cards().find(card => card.textContent.includes('删除任务：旧任务'));
    assert.ok(removed);
    assert.equal(removed.querySelector('[data-report-task]'), null);
    assert.equal(removed.querySelector('[data-report-task-wf]'), null);
    assert.equal(removed.querySelector('[data-report-title]'), null);
    assert.equal(h.one('[data-report-run]').dataset.reportRun, 'run-a');
    assert.equal(h.one('[data-report-run]').textContent, '查看科研运行');
    assert.deepEqual(h.all('[data-report-workflow-canvas]').map(b => b.dataset.reportWorkflowCanvas), ['paper_deep_read']);
    const dotted = h.cards().find(card => card.textContent.includes('执行失败：旧工作流'));
    assert.ok(dotted.querySelector('[data-report-run]'));
    assert.equal(dotted.querySelector('[data-report-workflow-canvas]'), null);
    assert.equal(h.all('[data-report-jump-day]').length, kind === 'weekly' ? EVENTS.length : 0);
    if (kind === 'weekly') assert.equal(removed.querySelector('[data-report-jump-day]').textContent, '📅 ' + DAY);
    assert.equal(h.one('[data-report-ai-summary]').dataset.reportAiSummary, kind);
    assert.equal(h.one('[data-report-copy-md]').dataset.reportCopyMd, kind);
  });
}

test('会话按钮和标题均打开对应会话，支持 Chat 上的加载入口', async () => {
  const h = await harness();
  await h.api.switchTab('daily');
  await h.click('[data-report-session]');
  assert.deepEqual(h.routes, [['view', 'chat'], ['session', 'session-a']]);
  h.window.Chat.loadSession = h.window.loadSession;
  delete h.window.loadSession;
  await h.click('[data-report-title]');
  assert.deepEqual(h.routes.slice(2), [['view', 'chat'], ['session', 'session-a']]);
  delete h.window.Chat.loadSession;
  await h.click('[data-report-session]');
  assert.match(h.toasts.at(-1).text, /聊天历史/);
  h.window.loadSession = () => false;
  await h.click('[data-report-session]');
  assert.match(h.toasts.at(-1).text, /无法打开该对话/);
});

test('非法会话 ID 不提供入口，伪造的点击也不会切换页面或加载会话', async () => {
  const refs = ['../secret', 'folder/id', 'a?b', 'a#b', '..', 'a b', 'a\n', 'a'.repeat(129)];
  const events = refs.map(ref => ({ type: 'chat', ref, text: '会话 ' + ref, date: DAY }));
  const h = await harness(url => url.startsWith(API + '/daily-report')
    ? response(report('daily', { events, items: [] })) : undefined);
  await h.api.switchTab('daily');
  assert.equal(h.cards().length, refs.length);
  assert.equal(h.one('[data-report-session]'), null);
  assert.equal(h.one('[data-report-title]'), null);

  const forged = new Element('button');
  forged.dataset.reportAction = '';
  forged.dataset.reportSession = '../secret';
  h.cards()[0].appendChild(forged);
  await forged.emit('click');
  assert.deepEqual(h.routes, []);
});

test('定位任务会展开已完成项、聚焦并滚动到正确任务，只短暂突出目标卡片', async () => {
  const h = await harness();
  await h.api.switchTab('daily');
  const scrolls = [];
  const originalScroll = Element.prototype.scrollIntoView;
  const originalFocus = Element.prototype.focus;
  Element.prototype.scrollIntoView = function (options) { scrolls.push([this.dataset.taskCardId, options.behavior, options.block]); };
  Element.prototype.focus = function () { h.document.activeElement = this; };
  try {
    await h.click('[data-report-task]');
  } finally {
    Element.prototype.scrollIntoView = originalScroll;
    if (originalFocus) Element.prototype.focus = originalFocus;
    else delete Element.prototype.focus;
  }
  assert.equal(h.api.activeTab, 'tasks');
  assert.ok(h.calls.some(call => call.url === API + '/task-reminders?include_completed=true'));
  assert.equal(h.one('#pro-task-show-completed').checked, true);
  assert.deepEqual(h.all('.pro-item-flash').map(card => card.dataset.taskCardId), [TASK]);
  assert.deepEqual(scrolls, [[TASK, 'smooth', 'center']]);
  assert.equal(h.document.activeElement.dataset.taskCardId, TASK);
  h.timers.at(-1)();
  assert.equal(h.one('.pro-item-flash'), null);
});

test('任务工作流复用任务页入口，任务归档后给出提示', async () => {
  let archived = false;
  const h = await harness(url => archived && url.startsWith(API + '/task-reminders?')
    ? response({ status: 'ok', tasks: [] }) : undefined);
  await h.api.switchTab('daily');
  await h.click('[data-report-task-wf]');
  assert.deepEqual(h.routes, [['task workflow', TASK]]);
  archived = true;
  await h.api.switchTab('weekly');
  await h.click('[data-report-task]');
  assert.match(h.toasts.at(-1).text, /已删除或归档/);
});

test('任务定位等待后发刷新渲染，抢先返回的任务请求不会消费定位', async () => {
  const initial = deferred();
  const latest = deferred();
  let requests = 0;
  const h = await harness(url => url === TASK_URL ? [initial, latest][requests++].promise : undefined);
  await h.api.switchTab('daily');
  const jump = h.click('[data-report-task]');
  const refresh = h.api.taskAction('refresh');
  assert.equal(requests, 2);

  initial.resolve(response({ status: 'ok', tasks: [] }));
  await jump;
  assert.equal(h.one('.pro-item-flash'), null);
  assert.deepEqual(h.toasts, []);
  latest.resolve(response({ status: 'ok', tasks: [{ id: TASK, title: '新读取的任务', status: 'completed' }] }));
  await refresh;
  assert.equal(h.one('#pro-task-show-completed').checked, true);
  assert.equal(h.one('.pro-item-flash').dataset.taskCardId, TASK);
  assert.match(h.one('.pro-item-flash').textContent, /新读取的任务/);
});

test('离开任务页会取消尚未完成的定位，重新进入不会聚焦旧目标', async () => {
  const initial = deferred();
  let requests = 0;
  const h = await harness(url => url === TASK_URL && requests++ === 0 ? initial.promise : undefined);
  await h.api.switchTab('daily');
  const jump = h.click('[data-report-task]');
  await h.api.switchTab('weekly');
  await h.api.switchTab('tasks');
  initial.resolve(response({ status: 'ok', tasks: [] }));
  await jump;

  assert.equal(h.one('#pro-task-show-completed').checked, false);
  assert.equal(h.one('.pro-item-flash'), null);
  assert.deepEqual(h.toasts, []);
});

test('运行入口只打开历史，画布打开副本，日期打开对应日报', async () => {
  const h = await harness();
  await h.api.switchTab('weekly');
  await h.click('[data-report-run]');
  await h.click('[data-report-workflow-canvas]');
  assert.deepEqual(h.routes, [['run', 'run-a'], ['canvas', 'paper_deep_read', true]]);
  await h.click('[data-report-jump-day]');
  assert.equal(h.api.activeTab, 'daily');
  assert.ok(h.calls.some(call => call.url === API + '/daily-report?date=' + DAY));
  assert.equal(h.one('[data-report-kind]').value, DAY);
  assert.equal(h.one('[data-report-jump-day]'), null);
  assert.equal(h.calls.some(call => call.options?.method === 'POST'), false);
});

test('实际工作流历史中，先点运行 A 后点运行 B，较晚的 A 历史响应不能覆盖 B', async () => {
  const firstHistory = deferred();
  const history = response({ status: 'ok', runs: [], total: 0 });
  let delayHistory = true;
  const h = await harness(url => {
    if (url === '/api/workflows') return response({ templates: [] });
    if (url.startsWith('/api/workflows/runs?')) return delayHistory ? firstHistory.promise : history;
    if (url.startsWith('/api/workflows/runs/')) {
      const name = url.endsWith('/run-b') ? '运行 B' : '运行 A';
      return response({ status: 'running', name, steps: [] });
    }
  }, { withWorkflow: true });
  await h.api.switchTab('daily');
  const [a, b] = h.all('[data-report-run]');
  const first = a.emit('click');
  delayHistory = false;
  await b.emit('click');
  assert.match(h.one('#wf-history-detail').textContent, /运行 B/);

  firstHistory.resolve(history);
  await first;
  assert.match(h.one('#wf-history-detail').textContent, /运行 B/);
  assert.deepEqual(h.calls.filter(call => call.url.startsWith('/api/workflows/runs/')).map(call => call.url),
    ['/api/workflows/runs/run-b']);
});

test('画布点击使尚未打开详情的运行跳转失效', async () => {
  const history = deferred();
  const h = await harness();
  h.window.WorkflowClient.switchView = () => history.promise;
  h.window.WorkflowClient.viewRun = id => h.routes.push(['detail', id]);
  await h.api.switchTab('weekly');
  const run = h.click('[data-report-run]');
  await h.click('[data-report-workflow-canvas]');
  history.resolve();
  await run;
  assert.deepEqual(h.routes, [['canvas', 'paper_deep_read', true]]);
});

test('画布繁忙时只打开最后排队的工作流副本', async () => {
  const names = ['paper_a', 'paper_b', 'paper_c'];
  const events = names.map(title => ({ type: 'workflow_ok', ref: title, title, text: title, date: DAY }));
  const h = await harness(url => url.startsWith(API + '/daily-report')
    ? response(report('daily', { events, items: [] })) : undefined);
  const first = deferred();
  h.window.WorkflowClient.openInCanvas = async (name, copy) => {
    if (name === names[0]) await first.promise;
    h.routes.push(['canvas', name, copy]);
  };
  await h.api.switchTab('daily');
  const clicks = h.all('[data-report-workflow-canvas]').map(button => button.emit('click'));
  first.resolve();
  await Promise.all(clicks);
  assert.deepEqual(h.routes, [['canvas', names[0], true], ['canvas', names[2], true]]);
});

test('周报卡片按精确事件类型筛选，再点一次或点重置恢复全部', async () => {
  const h = await harness();
  await h.api.switchTab('weekly');
  const stat = h.all('[data-report-filter]').find(b => b.dataset.reportFilter === 'task_completed');
  const reset = h.one('[data-report-reset-filter]');
  assert.equal(stat.tag, 'button');
  assert.equal(stat['aria-pressed'], 'false');
  assert.equal(reset.hidden, true);
  const requests = h.calls.length;
  await stat.querySelector('.pro-stat-label').emit('click');
  assert.equal(stat['aria-pressed'], 'true');
  assert.equal(reset.hidden, false);
  assert.equal(reset.textContent, '当前筛选：完成操作（点此恢复全部）');
  assert.equal(h.cards().length, 1);
  assert.match(h.cards()[0].textContent, /完成任务：补做消融实验/);
  await stat.emit('click');
  assert.equal(stat['aria-pressed'], 'false');
  assert.equal(reset.hidden, true);
  assert.equal(h.cards().length, EVENTS.length);
  await stat.emit('click');
  await reset.emit('click');
  assert.equal(h.cards().length, EVENTS.length);
  assert.equal(h.calls.length, requests);
});

test('日报分组计数和筛选涵盖所有任务与运行状态，全部也包含归档类型', async () => {
  const h = await harness();
  await h.api.switchTab('daily');
  const filters = h.all('[data-report-group-filter]');
  assert.deepEqual(filters.map(b => b.textContent), ['全部 (7)', '💬 对话 (1)', '📋 任务 (3)', '⚙️ 科研运行 (2)']);
  for (const [index, count, title] of [[1, 1, '讨论实验设计'], [2, 3, '删除任务：旧任务'],
    [3, 2, '执行失败：旧工作流'], [0, 7, '归档的检索记录']]) {
    await filters[index].emit('click');
    assert.equal(h.cards().length, count);
    assert.ok(h.cards().some(card => card.textContent.includes(title)));
    assert.deepEqual(filters.map(b => b['aria-pressed']), filters.map((_, i) => String(i === index)));
  }
  assert.deepEqual(Array.from(h.api.filterReportEvents(EVENTS, 'task'), event => event.type),
    ['task_created', 'task_completed', 'task_deleted']);
  assert.deepEqual(Array.from(h.api.filterReportEvents(EVENTS, 'workflow_failed'), event => event.ref), ['run-b']);
});

test('Markdown 使用真实期间、指标和明细，对缺失统计保留未知', async () => {
  const { api } = await harness();
  const markdown = api.formatReportMarkdown('weekly', report('weekly'));
  assert.match(markdown, /^# 科研周报 · 2026-11-23 至 2026-11-29/);
  assert.match(markdown, /统计范围：本地对话、任务历史和科研运行/);
  assert.match(markdown, /用户消息：2/);
  assert.match(markdown, /已记录事件：7/);
  assert.match(markdown, /活跃对话日：1/);
  assert.match(markdown, /2026-11-25 · 对话记录 · 讨论实验设计/);
  const partial = api.formatReportMarkdown('daily', {
    status: 'partial', date: DAY, metrics: { conversations: null, tasks_completed: 2 },
    items: [], warnings: ['对话来源不可用'],
  });
  assert.match(partial, /统计不完整/);
  assert.match(partial, /对话来源不可用/);
  assert.match(partial, /完成任务数：2/);
  assert.doesNotMatch(partial, /独立对话：|已记录事件：|暂无已记录活动|：0/);
  const empty = api.formatReportMarkdown('daily', { status: 'ok', items: [] });
  assert.doesNotMatch(empty, /统计指标|\d/);
  const explicitZero = api.formatReportMarkdown('daily', { status: 'ok', total_items: 0, items: [] });
  assert.match(explicitZero, /已记录事件：0/);
  assert.match(explicitZero, /暂无已记录活动/);
});

test('报告标题和引用安全渲染，复制文本不会注入 HTML 或 Markdown 链接', async () => {
  const ref = 'session-a" onclick="bad';
  const text = '<img src=x>\n# 偷换标题 [点击](javascript:bad) `片段`';
  const event = { type: 'chat', ref, text, date: '2026-11-25" onclick="bad' };
  const data = report('weekly', { events: [event], items: ['legacy: 旧数据'] });
  const h = await harness(url => url.startsWith(API + '/weekly-report') ? response(data) : undefined);
  await h.api.switchTab('weekly');
  assert.equal(h.one('[data-report-session]'), null);
  assert.equal(h.one('img'), null);
  assert.equal(h.one('[data-report-jump-day]'), null);
  assert.match(h.cards()[0].textContent, /<img src=x>/);
  const markdown = h.api.formatReportMarkdown('weekly', data);
  assert.match(markdown, /&lt;img src=x&gt; \\# 偷换标题 \\\[点击\\\]\(javascript:bad\)/);
  assert.doesNotMatch(markdown, /<img|\n# 偷换标题|旧数据/);
});

test('Markdown 中的裸网址保留可读文本，同时断开 GFM 自动链接', async () => {
  const { api } = await harness();
  const data = report('daily', {
    warnings: ['来源 www.evil.example/x 暂不可读', '原始地址 HTTP://evil.example/x'],
    events: [{ type: 'chat', title: '标题 https://evil.example/x', date: DAY }],
    items: [],
  });
  const markdown = api.formatReportMarkdown('daily', data);
  assert.doesNotMatch(markdown, /https?:\/\/|www\./i);
  assert.match(markdown, /https\u200b:\/\/evil\.example\/x/);
  assert.match(markdown, /HTTP\u200b:\/\/evil\.example\/x/);
  assert.match(markdown, /www\u200b\.evil\.example\/x/);
});

test('AI 提示词引用实际指标与最近十二条活动，保留用户拒绝替换的草稿', async () => {
  const events = Array.from({ length: 13 }, (_, i) => ({ type: 'chat', text: `真实记录〈${i + 1}〉`, date: DAY }));
  const data = report('daily', { events, items: events.map(event => 'chat: ' + event.text), total_items: events.length });
  const h = await harness(url => url.startsWith(API + '/daily-report') ? response(data) : undefined);
  await h.api.switchTab('daily');
  await h.click('[data-report-ai-summary]');
  assert.deepEqual(h.routes, [['view', 'chat']]);
  assert.equal(h.document.activeElement, h.input);
  assert.equal(h.inputEvents(), 1);
  assert.match(h.input.value, /不得编造统计、活动或研究结论/);
  assert.match(h.input.value, /已记录事件：13/);
  assert.match(h.input.value, /真实记录〈1〉.*真实记录〈12〉/s);
  assert.doesNotMatch(h.input.value, /真实记录〈13〉/);
  assert.equal(h.calls.some(call => call.options?.method === 'POST'), false);
  h.input.value = '正在写的研究问题';
  h.window.confirm = () => false;
  await h.click('[data-report-ai-summary]');
  assert.equal(h.input.value, '正在写的研究问题');
  assert.match(h.toasts.at(-1).text, /保留聊天草稿/);
  h.window.confirm = () => true;
  await h.click('[data-report-ai-summary]');
  assert.match(h.input.value, /真实记录〈12〉/);
});

test('复制整个周报，剪贴板权限失败时通过临时文本框回退并清理', async () => {
  const h = await harness();
  await h.api.switchTab('weekly');
  await h.one('[data-report-filter]').emit('click');
  const expected = h.api.formatReportMarkdown('weekly', report('weekly'));
  await h.click('[data-report-copy-md]');
  assert.deepEqual(h.copied, [expected]);
  assert.equal(h.toasts.at(-1).text, '✅ 已复制 Markdown 汇报');
  h.navigator.clipboard.writeText = async () => { throw new Error('复制权限被拒绝'); };
  const createElement = h.document.createElement;
  let field, selected;
  h.document.createElement = tag => {
    field = createElement(tag);
    field.select = () => { selected = field.value; };
    return field;
  };
  h.document.execCommand = command => {
    assert.equal(command, 'copy');
    h.copied.push(selected);
    return true;
  };
  h.input.focus();
  await h.click('[data-report-copy-md]');
  assert.deepEqual(h.copied, [expected, expected]);
  assert.equal(h.document.activeElement, h.input);
  assert.equal(field.parentNode, null);
  assert.equal(h.toasts.at(-1).text, '✅ 已复制 Markdown 汇报');
  h.document.execCommand = () => false;
  await h.click('[data-report-copy-md]');
  assert.equal(field.parentNode, null);
  assert.equal(h.toasts.at(-1).kind, 'warn');
  assert.match(h.toasts.at(-1).text, /无法写入剪贴板/);
});

test('不可用报告在页面和 Markdown 中均隐藏统计、事件和操作', async () => {
  const unavailable = [
    { status: 'degraded' }, { status: undefined }, { module_status: 'degraded' },
    { status: 'partial', data_available: false },
    { sources: { chat: { state: 'unavailable' }, tasks: { state: 'unavailable' } } },
    { status: 'partial', sources: { chat: { state: 'unavailable' }, tasks: { available: false } } },
  ];
  for (const kind of ['daily', 'weekly']) {
    for (const data of [null, ...unavailable.map(fields => report(kind, fields))]) {
      const h = await harness(url => url.startsWith(API + '/' + kind + '-report') ? response(data) : undefined);
      await h.api.switchTab(kind);
      assert.equal(h.all('[data-report-action]').length, 0);
      assert.equal(h.all('.pro-stat').length, 0);
      assert.equal(h.cards().length, 0);
      assert.doesNotMatch(h.one('#proactive-items').textContent, /讨论实验设计|已记录对话|条事件/);
      assert.match(h.api.formatReportMarkdown(kind, data), /^# 科研[日周]报\n\n报告不可用。\n$/);
    }
  }
});

test('未声明来源或还有可用来源的部分报告保留真实入口', async () => {
  for (const kind of ['daily', 'weekly']) {
    for (const sources of [{}, { chat: { state: 'unavailable' }, tasks: { available: true } }]) {
      const data = report(kind, { status: 'partial', sources, warnings: ['部分来源不可读'] });
      const h = await harness(url => url.startsWith(API + '/' + kind + '-report') ? response(data) : undefined);
      await h.api.switchTab(kind);
      assert.ok(h.one('[data-report-ai-summary]'));
      assert.ok(h.one('[data-report-session]'));
      assert.match(h.one('#proactive-items').textContent, /统计不完整/);
      assert.match(h.api.formatReportMarkdown(kind, data), /讨论实验设计/);
    }
  }
});
