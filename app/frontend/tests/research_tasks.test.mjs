/** C-074-2：运行真实客户端，验证表单、任务状态与提醒交付，不替产品处理 HTTP 错误。 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(fileURLToPath(new URL('../js/proactive-client.js', import.meta.url)), 'utf8');
const chatSource = readFileSync(fileURLToPath(new URL('../js/chat.js', import.meta.url)), 'utf8');
const BASE = '/api/proactive/task-reminders';
const TASK = { id: 'task-1', title: '精读论文', due_at: 1800003600, status: 'pending',
  task_status: 'pending', remind_before_minutes: 60, revision: 1,
  notification_stage: 'upcoming', reminded: false };
const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(r => setImmediate(r)); };

function response(data, status = 200) {
  return { ok: status >= 200 && status < 300, status,
    json: async () => structuredClone(data), text: async () => JSON.stringify(data) };
}

function harness(handler, { realChat = false } = {}) {
  const els = new Map(), listeners = new Map(), calls = [], toasts = [], timers = [];
  const decode = s => s.replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
  class Element {
    constructor(id, owner = null) {
      this.id = id; this.owner = owner; this.value = ''; this.disabled = false;
      this.children = []; this.style = {}; this.classList = { add() {}, remove() {}, toggle() {} };
    }
    set innerHTML(html) {
      this.html = html;
      // 替换子树时注销旧 id，getElementById 不能捞到已移出的表单。
      for (const [id, el] of els) {
        for (let p = el.owner; p; p = p.owner) {
          if (p === this) { els.delete(id); break; }
        }
      }
      for (const match of html.matchAll(/<([a-z]+)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
        const el = new Element(match[3], this);
        el.value = decode(match[2].match(/\bvalue="([^"]*)"/)?.[1] || '');
        el.checked = /\bchecked\b/.test(match[2]);
        if (match[1] === 'select') {
          const options = html.slice(match.index + match[0].length).split('</select>')[0];
          el.value = options.match(/<option\s+value="([^"]+)"\s+selected/)?.[1]
            || options.match(/<option\s+value="([^"]+)"/)?.[1] || '';
        }
        els.set(el.id, el);
      }
    }
    get innerHTML() { return this.html || ''; }
    querySelectorAll() { return []; }
    querySelector() { return null; }
    addEventListener() {}
    appendChild(child) {
      child.owner = this;
      this.children.push(child);
      if (child.id) els.set(child.id, child);
      return child;
    }
    focus() { this.focused = true; }
  }
  els.set('proactive-list', new Element('proactive-list'));
  const document = {
    hidden: false,
    getElementById: id => els.get(id) || null,
    querySelector: () => null, querySelectorAll: () => [],
    createElement: () => new Element(''), body: new Element('body'),
    addEventListener: (name, fn) => {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
  };
  const window = {
    Chat: { toast: (msg, kind) => toasts.push({ msg, kind }) },
    setInterval: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    addEventListener() {}, removeEventListener() {},
  };
  const fetch = async (url, options = {}) => {
    calls.push({ url, options });
    return handler(url, options);
  };
  const context = ensureUtilInContext(vm.createContext({ window, document, fetch, console, Date,
    setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    navigator: { userAgent: 'test', language: 'zh-CN' },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} }, alert() {} }));
  if (realChat) vm.runInContext(chatSource, context);
  else context.Chat = window.Chat;
  vm.runInContext(source, context);
  const fire = (name, event = {}) => (listeners.get(name) || []).forEach(fn => fn(event));
  return { api: window.ProactiveClient, els, toasts, calls, timers, document, fire, window };
}

function normalHandler(url, options = {}) {
  if (url === BASE + '?include_completed=true') return response({ status: 'ok', tasks: [TASK] });
  if (url === BASE + '/due') return response({ status: 'ok', tasks: [] });
  if (url === BASE && options.method === 'POST') {
    return response({ status: 'ok', task: { ...TASK, ...JSON.parse(options.body) } }, 201);
  }
  if (url.endsWith('/ack')) return response({ status: 'ok', acknowledged: true });
  if (options.method === 'PATCH') {
    const body = JSON.parse(options.body);
    return response({ status: 'ok', task: { ...TASK, ...body, task_status: body.status || TASK.task_status } });
  }
  if (options.method === 'DELETE') return response({ status: 'ok', deleted: true });
  throw new Error(`未提供测试响应：${url}`);
}

test('任务页有真实创建入口和运行范围说明；显示截止时间，确认与完成分开', async () => {
  const h = harness(normalHandler);
  await h.api.switchTab('tasks');
  assert.ok(h.els.get('pro-task-form'));
  assert.match(h.els.get('proactive-items').innerHTML, /应用打开时每分钟检查提醒/);
  const html = h.els.get('pro-task-list').innerHTML;
  assert.match(html, /精读论文/);
  assert.match(html, /data-task-action="complete"/);
  assert.match(html, /data-task-action="ack"/);
  assert.doesNotMatch(html, /reviewer|NeurIPS 2024/);
});

test('提交表单投递用户文本和带时区日期，成功后清空表单', async () => {
  const h = harness(normalHandler);
  await h.api.switchTab('tasks');
  h.fire('DOMContentLoaded');
  await settle();
  h.els.get('pro-task-title').value = '  复现实验  ';
  h.els.get('pro-task-due').value = '2026-10-20T09:30';
  h.els.get('pro-task-lead').value = '30';
  let prevented = false;
  h.fire('submit', { target: h.els.get('pro-task-form'), preventDefault() { prevented = true; } });
  await settle();
  const request = h.calls.find(c => c.url === BASE && c.options.method === 'POST');
  assert.equal(prevented, true);
  assert.ok(request, '真人提交表单的事件没有投递到 API');
  const body = JSON.parse(request.options.body);
  assert.equal(body.title, '复现实验');
  assert.equal(body.due_at, new Date('2026-10-20T09:30').toISOString());
  assert.equal(body.remind_before_minutes, 30);
  assert.equal(h.els.get('pro-task-title').value, '');
  assert.ok(h.toasts.some(t => /任务已保存/.test(t.msg)));
});

test('保存失败保留用户填写内容并显示真实原因，不弹成功', async () => {
  const h = harness((url, opts) => url === BASE && opts.method === 'POST'
    ? response({ detail: '任务存储不可用：disk full' }, 503) : normalHandler(url, opts));
  await h.api.switchTab('tasks');
  h.els.get('pro-task-title').value = '不能丢的任务';
  h.els.get('pro-task-due').value = '2026-10-20T09:30';
  await h.api.saveTask();
  assert.equal(h.els.get('pro-task-title').value, '不能丢的任务');
  assert.match(h.els.get('pro-task-error').textContent, /disk full/);
  assert.equal(h.els.get('pro-task-save').disabled, false);
  assert.ok(!h.toasts.some(t => /任务已保存/.test(t.msg)));
});

test('列表 HTTP 失败或降级不伪装成「暂无待办」', async () => {
  for (const payload of [response({ detail: 'database locked' }, 503),
    response({ status: 'degraded', tasks: [], reason: '读取失败' }), response({ status: 'ok' })]) {
    const h = harness(() => payload);
    await h.api.switchTab('tasks');
    assert.match(h.els.get('pro-task-list').innerHTML, /不可用/);
    assert.doesNotMatch(h.els.get('pro-task-list').innerHTML, /暂无待办任务/);
  }
});

test('空库有可执行下一步，任务标题转义后渲染', async () => {
  const empty = harness(() => response({ status: 'ok', tasks: [] }));
  await empty.api.switchTab('tasks');
  assert.match(empty.els.get('pro-task-list').innerHTML, /上方添加/);
  const h = harness(() => response({ status: 'ok', tasks: [{ ...TASK, title: '<script>danger</script>' }] }));
  await h.api.switchTab('tasks');
  assert.match(h.els.get('pro-task-list').innerHTML, /&lt;script&gt;/);
  assert.doesNotMatch(h.els.get('pro-task-list').innerHTML, /<script>/);
});

test('编辑通过 PATCH 保存；确认提醒携带截止时间与版本，不发送 completed', async () => {
  const h = harness(normalHandler);
  await h.api.switchTab('tasks');
  await h.api.taskAction('edit', TASK.id);
  assert.equal(h.els.get('pro-task-title').value, TASK.title);
  assert.equal(h.els.get('pro-task-title').focused, true);
  h.els.get('pro-task-title').value = '新增实验对比';
  await h.api.saveTask();
  const patch = h.calls.find(c => c.options.method === 'PATCH');
  assert.equal(patch.url, BASE + '/' + TASK.id);
  assert.equal(JSON.parse(patch.options.body).title, '新增实验对比');
  await h.api.taskAction('ack', TASK.id);
  const ack = h.calls.find(c => c.url.endsWith('/ack'));
  assert.deepEqual(JSON.parse(ack.options.body), { stage: 'upcoming', due_at: TASK.due_at,
    remind_before_minutes: 60, revision: 1 });
  assert.match(h.toasts.at(-1).msg, /仍待完成/);
});

test('委托点击完成任务，显示已完成可重新打开，删除使用 DELETE', async () => {
  const done = { ...TASK, status: 'completed', task_status: 'completed', notification_stage: null };
  const h = harness((url, opts) => url.includes('include_completed')
    ? response({ status: 'ok', tasks: [TASK, { ...done, id: 'done-1' }] }) : normalHandler(url, opts));
  await h.api.switchTab('tasks');
  h.fire('DOMContentLoaded');
  await settle();
  const button = { dataset: { taskAction: 'complete', tid: TASK.id } };
  h.fire('click', { target: { closest: selector => selector === '[data-task-action]' ? button : null }, preventDefault() {} });
  await settle();
  assert.ok(h.calls.some(c => c.options.method === 'PATCH' && JSON.parse(c.options.body).status === 'completed'));
  assert.doesNotMatch(h.els.get('pro-task-list').innerHTML, /data-tid="done-1"/);
  h.els.get('pro-task-show-completed').checked = true;
  h.fire('change', { target: h.els.get('pro-task-show-completed') });
  assert.match(h.els.get('pro-task-list').innerHTML, /重新打开/);
  await h.api.taskAction('delete', TASK.id);
  assert.ok(h.calls.some(c => c.url === BASE + '/' + TASK.id && c.options.method === 'DELETE'));
});

test('HTTP 200 缺少完成证明时不报告完成', async () => {
  const h = harness((url, opts) => opts.method === 'PATCH'
    ? response({ status: 'ok' }) : normalHandler(url, opts));
  await h.api.switchTab('tasks');
  await h.api.taskAction('complete', TASK.id);
  assert.match(h.toasts.at(-1).msg, /后端未确认任务状态/);
  assert.ok(!h.toasts.some(t => /任务已完成/.test(t.msg)));
});

test('启动与每分钟检查确实接线；同阶段不重复 toast，到期后再次提醒', async () => {
  let stage = 'upcoming';
  const h = harness((url, opts) => url.endsWith('/due')
    ? response({ status: 'ok', tasks: [{ ...TASK, notification_stage: stage }] }) : normalHandler(url, opts));
  h.fire('DOMContentLoaded');
  await settle();
  assert.equal(h.timers.length, 1);
  assert.equal(h.timers[0].ms, 60000);
  await h.timers[0].fn();
  assert.equal(h.toasts.filter(t => t.msg.startsWith('⏰')).length, 1);
  stage = 'overdue';
  await h.timers[0].fn();
  assert.equal(h.toasts.filter(t => t.msg.startsWith('⏰')).length, 2);
  assert.match(h.toasts.at(-1).msg, /任务已到期/);
});

test('确认写入失败会重试确认，不重复提醒，也不静默吞掉其他任务', async () => {
  let failed = true;
  const h = harness((url, opts) => {
    if (url.endsWith('/due')) return response({ status: 'ok', tasks: [TASK, { ...TASK, id: 'task-2' }] });
    if (url.endsWith('/ack') && failed) { failed = false; return response({ detail: 'disk full' }, 503); }
    return normalHandler(url, opts);
  });
  await h.api.checkReminders();
  await h.api.checkReminders();
  assert.equal(h.toasts.filter(t => t.msg.startsWith('⏰')).length, 2);
  assert.equal(h.calls.filter(c => c.url.endsWith('/ack')).length, 4);
});

test('真实 Chat 与任务模块组合后，到期提示进入可见 DOM 再确认投递', async () => {
  const h = harness((url, opts) => url.endsWith('/due')
    ? response({ status: 'ok', tasks: [TASK] }) : normalHandler(url, opts), { realChat: true });
  await h.api.checkReminders();
  const host = h.els.get('toast-host');
  assert.ok(host, '主产品没有导出 Chat.toast；替它造一个函数的桩会把这个缺陷藏起来');
  assert.match(host.children[0].textContent, /任务即将到期：精读论文/);
  assert.ok(h.calls.some(c => c.url.endsWith('/ack')));
});

test('重新打开同一截止时间任务的新版本仍提醒；后台和无 toast UI 不确认投递', async () => {
  let revision = 1;
  const h = harness((url, opts) => url.endsWith('/due')
    ? response({ status: 'ok', tasks: [{ ...TASK, revision }] }) : normalHandler(url, opts));
  h.document.hidden = true;
  await h.api.checkReminders();
  assert.equal(h.calls.length, 0);
  h.document.hidden = false;
  await h.api.checkReminders();
  revision = 2;
  await h.api.checkReminders();
  assert.equal(h.toasts.filter(t => t.msg.startsWith('⏰')).length, 2);
  h.window.Chat = null;
  revision = 3;
  const previousAcks = h.calls.filter(c => c.url.endsWith('/ack')).length;
  await h.api.checkReminders();
  assert.equal(h.calls.filter(c => c.url.endsWith('/ack')).length, previousAcks);
});

test('恢复到前台会补查，轮询请求尚未完成时不发重叠请求', async () => {
  let resolveDue;
  const h = harness((url, opts) => url.endsWith('/due')
    ? new Promise(resolve => { resolveDue = resolve; }) : normalHandler(url, opts));
  h.fire('DOMContentLoaded');
  await h.api.checkReminders();
  assert.equal(h.calls.length, 1);
  resolveDue(response({ status: 'ok', tasks: [] }));
  await settle();
  h.fire('visibilitychange');
  assert.equal(h.calls.length, 2);
  resolveDue(response({ status: 'ok', tasks: [] }));
  await settle();
});
