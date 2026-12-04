import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const settingsHtml = fs.readFileSync(path.join(__dirname, '../components/settings.html'), 'utf8');
const settingsJs = fs.readFileSync(path.join(__dirname, '../js/settings.js'), 'utf8');

function makeNode(id, extras = {}) {
  const attrs = new Map();
  const node = {
    id,
    value: '',
    checked: false,
    disabled: false,
    hidden: false,
    textContent: '',
    dataset: {},
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k) ?? null; },
    closest(selector) {
      if (selector.split(',').some(part => part.trim() === '#' + id)) return node;
      return null;
    },
    ...extras,
  };
  return node;
}

function createHarness(fetchImpl) {
  const nodes = {
    'settings-server-port': makeNode('settings-server-port', { value: '7860' }),
    'settings-auto-free-port': makeNode('settings-auto-free-port', { checked: false }),
    'settings-current-port': makeNode('settings-current-port'),
    'settings-server-port-status': makeNode('settings-server-port-status'),
    'btn-save-server-port': makeNode('btn-save-server-port'),
    'btn-find-free-port': makeNode('btn-find-free-port'),
  };
  const listeners = new Map();
  const alerts = [];
  const toasts = [];

  const document = {
    readyState: 'complete',
    documentElement: { getAttribute: () => 'system', setAttribute: () => {} },
    getElementById: (id) => nodes[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
  };

  const ctx = {
    document,
    window: { location: { port: '7860' } },
    fetch: fetchImpl,
    showToast: (m) => toasts.push(m),
    alert: (m) => alerts.push(m),
    console,
    setTimeout,
    clearTimeout,
    URL,
    encodeURIComponent,
  };
  ctx.window.document = document;
  vm.createContext(ctx);
  vm.runInContext(settingsJs, ctx, { filename: 'settings.js' });

  const emit = (type, event) => {
    for (const fn of listeners.get(type) || []) fn(event);
  };

  return { ctx, nodes, emit, alerts, toasts };
}

test('设置页通用 Tab 包含本地服务端口自定义与查找空闲端口控件', () => {
  assert.match(settingsHtml, /id="settings-server-port"/);
  assert.match(settingsHtml, /id="btn-save-server-port"[^>]*>保存端口</);
  assert.match(settingsHtml, /id="btn-find-free-port"[^>]*>查找空闲端口</);
  assert.match(settingsHtml, /id="settings-auto-free-port"/);
  assert.match(settingsHtml, /id="settings-current-port"/);
  assert.match(settingsHtml, /id="settings-server-port-status"/);
  assert.match(settingsHtml, /data-keywords="[^"]*空闲端口[^"]*"/);
});

test('加载设置回填已保存端口、当前运行端口与自动找空闲端口开关', async () => {
  const h = createHarness(async (url) => {
    assert.equal(url, '/settings');
    return {
      ok: true,
      status: 200,
      json: async () => ({
        status: 'ok',
        settings: { server_port: 8090, auto_find_free_port: true },
      }),
    };
  });
  await h.ctx.loadSettingsToUI();
  assert.equal(h.nodes['settings-server-port'].value, '8090');
  assert.equal(h.nodes['settings-auto-free-port'].checked, true);
  assert.equal(h.nodes['settings-current-port'].textContent, '7860');
});

test('查找空闲端口与保存端口全程内联反馈、零 alert()', async () => {
  const calls = [];
  const h = createHarness(async (url, opts) => {
    calls.push({ url, method: opts?.method || 'GET', body: opts?.body ? JSON.parse(opts.body) : null });
    if (url.startsWith('/api/settings/server-port/free')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ status: 'ok', port: 7861, preferred: 7860, preferred_available: false }),
      };
    }
    if (url === '/api/settings/general/server_port') {
      return {
        ok: true,
        status: 200,
        json: async () => ({ status: 'ok', value: JSON.parse(opts.body).value, changed: true }),
      };
    }
    throw new Error('unexpected url: ' + url);
  });

  // 1) 点击查找空闲端口
  const picked = await h.ctx.findFreeServerPort();
  assert.equal(picked, 7861);
  assert.equal(h.nodes['settings-server-port'].value, '7861');
  assert.equal(h.nodes['settings-server-port-status'].dataset.state, 'ok');
  assert.match(h.nodes['settings-server-port-status'].textContent, /7861/);

  // 2) 非法输入拦在前端并内联报错
  h.nodes['settings-server-port'].value = '99999';
  assert.equal(await h.ctx.saveServerPortSetting(), false);
  assert.equal(h.nodes['settings-server-port-status'].dataset.state, 'error');
  assert.equal(h.alerts.length, 0);

  // 3) 合法端口落盘
  h.nodes['settings-server-port'].value = '7861';
  assert.equal(await h.ctx.saveServerPortSetting(), true);
  assert.equal(calls.at(-1).url, '/api/settings/general/server_port');
  assert.deepEqual(calls.at(-1).body, { value: 7861 });
  assert.equal(h.nodes['settings-server-port-status'].dataset.state, 'ok');
  assert.match(h.nodes['settings-server-port-status'].textContent, /重启应用后生效/);
  assert.equal(h.alerts.length, 0);
});

test('自动寻找空闲端口开关支持实时保存与失败回滚', async () => {
  let shouldFail = false;
  const h = createHarness(async (url, opts) => {
    assert.equal(url, '/api/settings/general/auto_find_free_port');
    if (shouldFail) {
      return { ok: false, status: 500, json: async () => ({ status: 'error', error: '磁盘不可写' }) };
    }
    return { ok: true, status: 200, json: async () => ({ status: 'ok', value: JSON.parse(opts.body).value, changed: true }) };
  });

  h.nodes['settings-auto-free-port'].checked = true;
  h.emit('change', { target: h.nodes['settings-auto-free-port'] });
  await new Promise(r => setTimeout(r, 10));
  assert.equal(h.nodes['settings-auto-free-port'].checked, true);
  assert.equal(h.nodes['settings-server-port-status'].dataset.state, 'ok');

  shouldFail = true;
  h.nodes['settings-auto-free-port'].checked = false;
  h.emit('change', { target: h.nodes['settings-auto-free-port'] });
  await new Promise(r => setTimeout(r, 10));
  assert.equal(h.nodes['settings-auto-free-port'].checked, true);
  assert.equal(h.nodes['settings-server-port-status'].dataset.state, 'error');
});
