/** C-071-2：执行真实报告客户端，验证日期入口、归档与诚实的部分结果。 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/proactive-client.js', import.meta.url), 'utf8');
const BASE = '/api/proactive';
const REPORT = { status: 'ok', module_status: 'ok', date: '2026-10-09',
  id: 'daily:2026-10-09', summary: '1 个对话、2 条消息',
  scope: '保留的对话消息与已记录的任务变更', items: ['chat: 真实科研对话'], warnings: [] };
const response = (data, status = 200) => ({ ok: status < 400, status,
  json: async () => structuredClone(data), text: async () => JSON.stringify(data) });
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };

function harness(handler) {
  const els = { 'proactive-list': { innerHTML: '', querySelectorAll: () => [] },
    'proactive-items': { innerHTML: '' } };
  const listeners = new Map(), calls = [], toasts = [];
  const Chat = { toast: (msg, kind) => toasts.push({ msg, kind }) };
  const context = ensureUtilInContext(vm.createContext({ console, window: { Chat, setInterval() {} }, Chat,
    alert() {}, document: { hidden: true,
      getElementById: id => els[id],
      addEventListener: (name, fn) => {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(fn);
      } },
    fetch: async (url, opts = {}) => { calls.push({ url, opts }); return handler(url, opts); } }));
  vm.runInContext(source, context);
  for (const fn of listeners.get('DOMContentLoaded') || []) fn();
  const changeDate = (kind, value, history = false) => {
    for (const fn of listeners.get('change') || []) fn({ target: { value,
      dataset: history ? { reportHistory: kind } : { reportKind: kind } } });
  };
  return { api: context.window.ProactiveClient, els, calls, toasts, changeDate, window: context.window,
    clickRun: id => { for (const fn of listeners.get('click') || []) fn({ preventDefault() {},
      target: { closest: selector => selector === '[data-report-run]' ? { dataset: { reportRun: id } } : null } }); } };
}

function normal(url) {
  if (url.startsWith(BASE + '/reports?')) return response({ status: 'ok', reports: [
    { ...REPORT, date: '2026-10-08', finalized: true, summary: '昨日归档' }] });
  if (url.startsWith(BASE + '/daily-report')) return response(REPORT);
  throw new Error('没有测试响应：' + url);
}

test('真实日报显示统计范围、日期入口、已存报告和下载链接', async () => {
  const h = harness(normal);
  await h.api.switchTab('daily');
  const html = h.els['proactive-items'].innerHTML;
  assert.match(html, /真实科研对话/);
  assert.match(html, /统计范围：保留的对话消息/);
  assert.match(html, /data-report-kind="daily"/);
  assert.match(html, /昨日归档/);
  assert.match(html, /daily%3A2026-10-09\/download/);
});

test('从日期与归档选择器查看历史，真正把日期传给后端', async () => {
  const h = harness(normal);
  await h.api.switchTab('daily');
  h.changeDate('daily', '2026-10-01');
  await settle();
  assert.ok(h.calls.some(c => c.url === BASE + '/daily-report?date=2026-10-01'));
  h.changeDate('daily', '2026-10-08', true);
  await settle();
  assert.ok(h.calls.some(c => c.url === BASE + '/daily-report?date=2026-10-08'));
});

test('旧后端发降级样例时也不展示活动或假零', async () => {
  const h = harness(() => response({ status: 'degraded', items: ['chat: 对话 8 轮'], degraded_reason: '对话库读取失败' }));
  await h.api.switchTab('daily');
  const html = h.els['proactive-items'].innerHTML;
  assert.match(html, /日报不可用/);
  assert.match(html, /对话库读取失败/);
  assert.doesNotMatch(html, /对话 8 轮|暂无/);
});

test('部分来源可读时显示真实活动和缺口，空的部分结果不称无活动', async () => {
  let items = REPORT.items;
  const h = harness(url => url.startsWith(BASE + '/reports?') ? normal(url)
    : response({ ...REPORT, status: 'partial', items, warnings: ['任务历史从今天开始'] }));
  await h.api.switchTab('daily');
  assert.match(h.els['proactive-items'].innerHTML, /真实科研对话/);
  assert.match(h.els['proactive-items'].innerHTML, /统计不完整.*任务历史从今天开始/);
  items = [];
  await h.api.refresh();
  assert.match(h.els['proactive-items'].innerHTML, /可读记录中暂无活动，来源不完整/);
  assert.doesNotMatch(h.els['proactive-items'].innerHTML, /当日暂无已记录活动/);
});

test('HTTP 失败、缺少状态、错误结构都不能当成正常空日报', async () => {
  for (const data of [response({ detail: 'disk error' }, 503), response({ items: [] }), response({ status: 'ok' })]) {
    const h = harness(() => data);
    await h.api.switchTab('daily');
    assert.match(h.els['proactive-items'].innerHTML, /失败|不可用/);
    assert.doesNotMatch(h.els['proactive-items'].innerHTML, /当日暂无/);
  }
});

test('报告内容转义用户标题，归档加载失败仍保留已生成结果', async () => {
  const h = harness(url => url.startsWith(BASE + '/reports?')
    ? response({ detail: '历史索引读取失败' }, 503)
    : response({ ...REPORT, items: ['chat: <img src=x onerror=alert(1)>'] }));
  await h.api.switchTab('daily');
  const html = h.els['proactive-items'].innerHTML;
  assert.match(html, /&lt;img/);
  assert.doesNotMatch(html, /<img src/);
  assert.match(html, /历史报告加载失败.*历史索引读取失败/);
});

test('真实周报显示独立的完成任务数和上一完整周比较', async () => {
  const h = harness(url => url.startsWith(BASE + '/reports?') ? response({ status: 'ok', reports: [] })
    : response({ ...REPORT, kind: 'weekly', id: 'weekly:2026-09-28', week_start: '2026-09-28',
      summary: '完成 1 个任务', total_items: 2, days: 1, by_type: { task_completed: 2 },
      metrics: { tasks_completed: 1 }, comparison: { status: 'ok', period_start: '2026-09-21',
        delta: { user_messages: 3, tasks_completed: 1 } } }));
  await h.api.switchTab('weekly');
  const html = h.els['proactive-items'].innerHTML;
  assert.match(html, /完成操作/);
  assert.match(html, /完成 1 个任务/);
  assert.match(html, /与 2026-09-21 起的上一完整周相比/);
});

test('写入失败不弹成功；部分报告保存用 warning 而非全绿', async () => {
  for (const status of ['fail', 'partial']) {
    const h = harness((url, opts) => opts.method === 'POST'
      ? (status === 'fail' ? response({ detail: '报告磁盘不可写' }, 503) : response({ ...REPORT, status: 'partial' }))
      : normal(url));
    await h.api.regenerateDaily();
    assert.ok(!h.toasts.some(t => t.kind === 'ok'));
    assert.ok(h.toasts.some(t => t.kind === (status === 'fail' ? 'err' : 'warn')));
  }
});

test('科研运行报告有真实记录入口，点击只打开历史详情', async () => {
  const opened = [];
  const h = harness(url => url.startsWith(BASE + '/reports?') ? response({ status: 'ok', reports: [] })
    : response({ ...REPORT, items: ['workflow_partial: 科研运行部分完成'], events: [{ ref: 'saved-run', ts: 123 }] }));
  h.window.WorkflowClient = { openRun: id => opened.push(id) };
  await h.api.switchTab('daily');
  assert.match(h.els['proactive-items'].innerHTML, /data-report-run="saved-run"/);
  h.clickRun('saved-run');
  assert.deepEqual(opened, ['saved-run']);
  assert.equal(h.calls.some(call => call.opts.method === 'POST'), false);
});

test('工作流面板没有加载时给出可行入口', () => {
  const h = harness(normal);
  h.clickRun('saved-run');
  assert.match(h.toasts[0].msg, /从侧栏打开工作流/);
});
