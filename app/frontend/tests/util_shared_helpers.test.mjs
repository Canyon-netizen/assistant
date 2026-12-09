import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { ensureUtilInContext, getUtilExports } from './helpers/load-util.mjs';

test('escapeHtml 转义 5 个 HTML 特殊字符并安全处理 null/undefined', () => {
  const { escapeHtml } = getUtilExports();
  assert.equal(escapeHtml(null), '');
  assert.equal(escapeHtml(undefined), '');
  assert.equal(escapeHtml(42), '42');
  assert.equal(escapeHtml(`<>&"'`), '&lt;&gt;&amp;&quot;&#39;');
});

test('notifyToast 按宿主优先级分发并保留单参数/双参数契约', () => {
  const shellCalls = [];
  const chatCalls = [];
  const sandbox = {
    window: null,
    document: { body: null },
    console,
    setTimeout,
    clearTimeout,
  };
  sandbox.window = sandbox;
  ensureUtilInContext(sandbox);

  sandbox.ResearchShell = { toast: (...args) => shellCalls.push(args) };
  sandbox.Chat = { toast: (...args) => chatCalls.push(args) };

  sandbox.notifyToast('仅消息');
  sandbox.notifyToast('带类型', 'error');
  assert.deepEqual(shellCalls, [['仅消息'], ['带类型', 'error']]);
  assert.equal(chatCalls.length, 0);

  sandbox.notifyToast('偏好对话', { type: 'warn', prefer: 'chat' });
  assert.deepEqual(chatCalls, [['偏好对话', 'warn']]);

  sandbox.ResearchShell = null;
  sandbox.notifyToast('降级告警', { type: 'error' });
  assert.deepEqual(chatCalls[1], ['降级告警', 'warn']);

  sandbox.Chat = null;
  const alerted = [];
  sandbox.alert = msg => alerted.push(msg);
  sandbox.notifyToast('弹窗兜底', { fallbackAlert: true });
  assert.deepEqual(alerted, ['弹窗兜底']);
});

test('notifyToast 在测试 mock window.showToast 时不会覆盖或递归', () => {
  const mocked = [];
  const sandbox = {
    window: null,
    showToast: (...args) => mocked.push(args),
    console,
    setTimeout,
    clearTimeout,
  };
  sandbox.window = sandbox;
  ensureUtilInContext(sandbox);

  sandbox.notifyToast('测试提示', { chatTone: 'warn' });
  assert.deepEqual(mocked, [['测试提示', { chatTone: 'warn' }]]);
});

test('formatRelativeTime 与 formatTimestamp 覆盖各业务格式', () => {
  const { formatRelativeTime, formatTimestamp } = getUtilExports();
  assert.equal(formatRelativeTime(''), '');
  assert.equal(formatRelativeTime(Date.now() - 10_000), '刚刚');
  assert.equal(formatRelativeTime(Date.now() - 5 * 60_000), '5 分钟前');

  assert.equal(formatTimestamp(null, { fallback: '—' }), '—');
  assert.equal(formatTimestamp('2026-12-07', { passthroughString: true }), '2026-12-07');
  assert.equal(formatTimestamp(0, { requirePositive: true }), '');
  const formatted = formatTimestamp(1700000000, { format: 'ymdhm' });
  assert.match(formatted, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
});

test('ensureUtilInContext 挂载 window.RAUtil 并保留测试注入的 fetchWithTimeout', async () => {
  const calls = [];
  const sandbox = {
    window: null,
    fetchWithTimeout: async url => { calls.push(url); return { ok: true }; },
    console,
    setTimeout,
    clearTimeout,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  ensureUtilInContext(sandbox);

  assert.equal(typeof sandbox.RAUtil.escapeHtml, 'function');
  assert.equal(typeof sandbox.RAUtil.notifyToast, 'function');
  const res = await sandbox.fetchWithTimeout('/api/ping');
  assert.deepEqual(res, { ok: true });
  assert.deepEqual(calls, ['/api/ping']);
});
