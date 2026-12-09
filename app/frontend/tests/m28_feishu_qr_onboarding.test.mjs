import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import './helpers/mini-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = file => readFileSync(new URL(file, import.meta.url), 'utf8');
const script = read('../js/im-bot-settings.js');
const api = '/api/im-bot';
const qrPath = '/feishu/qr-setup';
const flush = () => new Promise(resolve => setImmediate(resolve));
const response = data => ({ ok: true, json: async () => data });
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
const initialQr = {
  status: 'pending',
  session_id: 'session /1',
  user_code: 'M6NN-727Y',
  verification_uri_complete: 'https://open.feishu.cn/page/launcher?user_code=M6NN-727Y',
  qr_svg_data_uri: 'data:image/svg+xml;base64,PHN2Zy8+',
  message: '请使用手机飞书扫码并确认',
};
const completed = {
  status: 'completed', app_id: 'cli_created', open_id: 'ou_owner', whitelist_added: true,
  message: '飞书机器人已自动创建并启动长连接',
};
const pollPath = qrPath + '/poll/' + encodeURIComponent(initialQr.session_id);

function element(attributes = {}, parent) {
  const dataset = Object.fromEntries(Object.entries(attributes).filter(([name]) => name.startsWith('data-'))
    .map(([name, value]) => [name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()), value]));
  const node = MiniDom.mkEl({ id: attributes.id, cls: attributes.class, attrs: attributes, dataset });
  for (const name of ['hidden', 'disabled']) {
    Object.defineProperty(node, name, {
      get() { return this.hasAttribute(name); },
      set(present) { this.toggleAttribute(name, present); },
    });
  }
  node.toggleAttribute = (name, present) => present ? node.setAttribute(name, '') : node.removeAttribute(name);
  node.replaceChildren = text => { node.textContent = String(text); };
  node.closest = selector => selector.split(/(?=\.)/).every(part => MiniDom.matches(node, part))
    ? node : parent?.closest(selector);
  parent?.appendChild(node);
  return node;
}

// 从生产模板生成节点，属性、父子关系和委托点击随模板一起接受验证。
function mountMarkup(host) {
  let markup = '';
  Object.defineProperty(host, 'innerHTML', {
    get: () => markup,
    set(html) {
      markup = html;
      host.children.length = 0;
      const stack = [host];
      for (const [, closing, tag, attributes] of html.matchAll(/<(\/?)([\w-]+)([^>]*)>/g)) {
        if (closing) {
          stack.pop();
          continue;
        }
        const values = MiniDom.attrsOf(attributes);
        for (const [, name] of attributes.replace(/="[^"]*"/g, '=""').matchAll(/\s(data-[\w-]+|hidden|disabled)(?=\s|$)/g)) {
          values[name] = '';
        }
        const node = element(values, stack.at(-1));
        if (!['img', 'input'].includes(tag)) stack.push(node);
      }
    },
  });
}

function harness(onQr, { writeText, openExternal } = {}) {
  const modal = element({ id: 'settings-modal', class: 'open' });
  const pane = element({ id: 'tab-im-bot', class: 'tab-panel active' }, modal);
  const host = element({ id: 'im-bot-settings-root' }, pane);
  host.isConnected = true;
  mountMarkup(host);

  const { document } = MiniDom.makeDocument([modal, pane, host]);
  const listeners = new Map();
  const listen = (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]);
  const emit = (type, target, fields = {}) => {
    for (const listener of listeners.get(type) || []) listener({ target, ...fields });
  };
  document.addEventListener = listen;
  const observers = new Set();
  const mutations = () => [...observers].forEach(observer => observer.callback());
  const timers = new Map();
  let lastTimer = 0;
  let liveTimer;
  const calls = [];
  const clipboard = [];
  let config = { channels: { feishu: { app_id: 'cli_initial' } } };
  let connectors = { feishu: { state: 'stopped' } };
  const window = {
    document, URL, AbortController, queueMicrotask, addEventListener: listen,
    navigator: { clipboard: { writeText: writeText || (async url => { clipboard.push(url); }) } },
    pywebview: openExternal && { api: { open_external: openExternal } },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe() { observers.add(this); }
      disconnect() { observers.delete(this); }
    },
    setTimeout(callback, delay) {
      timers.set(++lastTimer, { callback, delay });
      return lastTimer;
    },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) {
      assert.equal(options.cache, 'no-store');
      const path = url.slice(api.length);
      calls.push({ path, ...options });
      if (path === '/config') return Promise.resolve(config).then(response);
      if (path === '/connectors/status') return response({ connectors });
      if (path === '/events') return response({ events: [] });
      return onQr(path, options);
    },
  };
  window.window = window;
  vm.runInContext(script, ensureUtilInContext(window));

  const ui = window.IMBotSettings;
  const node = name => host.querySelector(`[data-feishu-qr-${name}]`);
  const button = name => host.querySelector(`[data-im-action="feishu-qr-${name}"]`);
  const field = name => host.querySelector('[data-channel="feishu"]').querySelector(`[name="${name}"]`);
  const qrTimers = () => [...timers].filter(([id]) => id !== liveTimer);
  return {
    ui, host, node, button, field, calls, observers, clipboard,
    configure(configuration, state) { config = configuration; connectors = state; },
    async load() {
      ui.mount();
      liveTimer = lastTimer;
      await ui.load();
    },
    click(name) {
      let prevented = false;
      const event = { target: button(name), preventDefault() { prevented = true; } };
      for (const handler of host._evts.click) handler(event);
      return prevented;
    },
    edit(name, value) {
      const target = field(name);
      target.value = value;
      for (const handler of host._evts.input) handler({ target });
    },
    delays: () => qrTimers().map(([, timer]) => timer.delay),
    async tick(delay) {
      const match = qrTimers().find(([, timer]) => timer.delay === delay);
      assert.ok(match, `缺少 ${delay}ms 定时器`);
      const [id, timer] = match;
      timers.delete(id);
      await timer.callback();
    },
    async reopen() {
      modal.classList.add('open');
      const timer = timers.get(liveTimer);
      timers.delete(liveTimer);
      await timer.callback();
      liveTimer = lastTimer;
    },
    leave(method) {
      if (method === '切 Tab') emit('click', { closest: selector => selector === '.settings-tabs [data-tab]' });
      if (method === '点击关闭') {
        emit('click', { closest: selector => selector === '#settings-modal [onclick*="closeSettings("]' });
      }
      if (method === '程序关闭') {
        modal.classList.remove('open');
        mutations();
      }
      if (method === '搜索隐藏 Tab') {
        pane.style.display = 'none';
        mutations();
      }
      if (method === 'Escape') emit('keydown', modal, { key: 'Escape', defaultPrevented: true });
      if (method === '页面隐藏') {
        document.hidden = true;
        emit('visibilitychange', document);
      }
      if (method === '离开页面') emit('pagehide', window);
      if (method === '重新挂载') ui.mount();
    },
  };
}

test('只在飞书卡片展示扫码入口，核对设置页结构与默认隐藏样式', async () => {
  const h = harness(() => assert.fail('尚未发起扫码'));
  h.ui.mount();
  assert.deepEqual(Object.keys(h.ui), ['load', 'mount', 'render']);
  assert.ok(h.button('start').disabled);
  const feishu = h.host.querySelector('[data-channel="feishu"]');
  assert.match(h.host.innerHTML, /扫码一键配置飞书机器人[\s\S]+?<fieldset data-im-config/);
  assert.ok(feishu.querySelector('[data-feishu-qr-panel]').hidden);
  assert.ok(h.node('panel').querySelector('[data-im-action="feishu-qr-cancel"]'));
  assert.equal(h.node('img').getAttribute('width'), '180');
  assert.equal(h.node('img').getAttribute('height'), '180');
  assert.equal(h.node('status').getAttribute('role'), 'status');
  assert.equal(h.host.querySelectorAll('[data-im-action="feishu-qr-start"]').length, 1);
  const settings = read('../components/settings.html');
  const settingsCss = read('../css/settings.css');
  assert.match(settings, /data-tab="im-bot">IM 机器人<\/button>\s*<button class="tab" data-tab="shortcuts"/);
  assert.match(settings, /class="settings-pane tab-panel" id="tab-im-bot">\s*<div id="im-bot-settings-root">/);
  assert.match(settingsCss, /--focus-ring/);
  assert.match(settingsCss, /\.im-qr-panel\[hidden\]\s*\{\s*display:\s*none\s*!important\s*;/);
  assert.match(settingsCss, /\.im-qr-frame\s*\{[^}]*background:\s*#fff;/);
  for (const source of [settings, settingsCss, script, read('./m28_feishu_qr_onboarding.test.mjs')]) assert.ok(!source.includes('\r'));
});

test('加载后发起扫码，展示并复制官方授权链接，在途禁止重复发起', async () => {
  const start = deferred();
  const h = harness(() => start.promise);
  await h.load();
  assert.equal(h.button('start').disabled, false);
  h.click('start');
  h.click('start');
  const requests = h.calls.filter(call => call.path.startsWith(qrPath));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].path, qrPath + '/start');
  assert.equal(requests[0].method, 'POST');
  assert.deepEqual(JSON.parse(requests[0].body), { brand: 'feishu', auto_start: true });
  assert.equal(h.button('start').disabled, true);
  assert.equal(h.node('panel').hidden, true);

  start.resolve(response(initialQr));
  await flush();
  assert.equal(h.node('panel').hidden, false);
  assert.equal(h.node('img').getAttribute('src'), initialQr.qr_svg_data_uri);
  assert.equal(h.node('code').textContent, initialQr.user_code);
  assert.equal(h.node('link').getAttribute('href'), initialQr.verification_uri_complete);
  assert.equal(h.node('link').getAttribute('target'), '_blank');
  assert.equal(h.node('link').getAttribute('rel'), 'noopener noreferrer');
  assert.equal(h.click('open'), false);
  assert.equal(h.node('status').textContent, initialQr.message);
  assert.deepEqual(h.delays(), [5000]);
  h.click('copy');
  await flush();
  assert.deepEqual(h.clipboard, [initialQr.verification_uri_complete]);
  assert.equal(h.node('link-status').textContent, '已复制授权链接。');
});

test('桌面端把官方授权链接交给系统浏览器，桥接失败时提示复制', async () => {
  const opened = [];
  const h = harness(() => response(initialQr), {
    openExternal: async url => {
      opened.push(url);
      return { ok: opened.length === 1 };
    },
  });
  await h.load();
  h.click('start');
  await flush();
  assert.equal(h.click('open'), true);
  await flush();
  assert.deepEqual(opened, [initialQr.verification_uri_complete]);
  assert.equal(h.node('link-status').hidden, true);
  assert.equal(h.click('open'), true);
  await flush();
  assert.equal(h.node('link-status').hidden, false);
  assert.match(h.node('link-status').textContent, /无法打开系统浏览器.*复制授权链接/);
});

test('仅接受列出的官方 HTTPS 域名，拒绝非 SVG data URI', async () => {
  for (const hostname of ['open.feishu.cn', 'accounts.feishu.cn', 'open.larksuite.com', 'accounts.larksuite.com', 'open.larkoffice.com']) {
    const url = `https://${hostname}/verify?user_code=C`;
    const h = harness(() => response({ ...initialQr, verification_uri_complete: url }));
    await h.load();
    h.click('start');
    await flush();
    assert.equal(h.node('link').getAttribute('href'), url);
  }

  const invalid = [
    ...['http://open.feishu.cn/verify', 'javascript:alert(1)', '//open.feishu.cn/verify',
      'https://evil.test/verify', 'https://open.feishu.cn.evil.test/verify',
      'https://open.feishu.cn@evil.test/verify', 'https://evil.test@open.feishu.cn/verify',
      'https:////open.feishu.cn/verify'].map(verification_uri_complete => ({ verification_uri_complete })),
    { qr_svg_data_uri: 'https://open.feishu.cn/qr.svg' },
    { qr_svg_data_uri: 'data:text/html;base64,PHN2Zy8+' },
  ];
  for (const patch of invalid) {
    const h = harness(() => response({ ...initialQr, ...patch }));
    await h.load();
    h.click('start');
    await flush();
    assert.equal(h.node('panel').hidden, true, JSON.stringify(patch));
    assert.equal(h.node('img').getAttribute('src'), null);
    assert.equal(h.node('link').getAttribute('href'), null);
    assert.match(h.node('status').textContent, /授权链接或二维码无效/);
    assert.equal(h.button('start').disabled, false);
    assert.deepEqual(h.delays(), []);
  }
});

test('pending → slow_down → completed 按服务端间隔轮询，清空草稿并刷新配置、密钥占位和连接', async () => {
  const results = [
    { status: 'pending', interval: 6, message: '等待手机确认创建机器人' },
    { status: 'slow_down', interval: 99 },
    completed,
  ];
  const h = harness(path => {
    if (path === qrPath + '/start') return response({ ...initialQr, interval: 1 });
    assert.equal(path, pollPath);
    return response(results.shift());
  });
  await h.load();
  h.edit('app_id', 'cli_draft');
  h.edit('app_secret', 'unsaved-secret');
  h.click('start');
  await flush();
  assert.deepEqual(h.delays(), [2000]);
  await h.tick(2000);
  assert.equal(h.node('status').textContent, '等待手机确认创建机器人');
  assert.deepEqual(h.delays(), [6000]);
  await h.tick(6000);
  assert.deepEqual(h.delays(), [30000]);
  h.configure({ channels: { feishu: {
    enabled: true, app_id: completed.app_id, app_secret: '***', allowed_senders: [completed.open_id],
  } } }, { feishu: { state: 'running', active: true } });
  const before = h.calls.length;
  await h.tick(30000);

  assert.deepEqual(h.calls.slice(before).map(call => call.path), [pollPath, '/config', '/connectors/status', '/events']);
  assert.ok(h.calls.filter(call => call.path === pollPath).every(call => call.method === 'GET'));
  assert.deepEqual(h.delays(), []);
  assert.equal(h.observers.size, 0);
  assert.equal(h.node('panel').hidden, true);
  assert.equal(h.node('img').getAttribute('src'), null);
  assert.equal(h.node('link').getAttribute('href'), null);
  assert.equal(h.node('status').getAttribute('data-state'), 'success');
  assert.match(h.node('status').textContent, /飞书机器人已自动创建并启动长连接.*App ID：cli_created.*已加入白名单的 Open ID：ou_owner/);
  assert.equal(h.field('app_id').value, 'cli_created');
  assert.equal(h.field('app_secret').value, '');
  assert.equal(h.field('app_secret').placeholder, '已配置（留空保持不变）');
  assert.equal(h.field('allowed_senders').value, 'ou_owner');
  assert.equal(h.host.querySelector('[data-channel="feishu"]').querySelector('[data-im-state]').textContent, '运行中');
  assert.equal(h.button('start').disabled, false);
});

test('完成后刷新期间关闭设置会清理请求，重开后读取已保存的配置', async () => {
  const refresh = deferred();
  const h = harness(path => response(path === pollPath ? completed : initialQr));
  await h.load();
  h.click('start');
  await flush();
  h.configure(refresh.promise, { feishu: { state: 'running', active: true } });
  const ticking = h.tick(5000);
  await flush();
  const configRequest = h.calls.findLast(call => call.path === '/config');
  assert.equal(h.node('status').getAttribute('data-state'), 'success');
  assert.deepEqual(h.delays(), [8000]);
  h.leave('程序关闭');
  assert.ok(configRequest.signal.aborted);
  assert.deepEqual(h.delays(), []);
  assert.equal(h.button('start').disabled, true);
  refresh.resolve({ channels: { feishu: { app_id: 'cli_stale' } } });
  await ticking;
  assert.equal(h.field('app_id').value, 'cli_initial');

  h.configure({ channels: { feishu: { app_id: completed.app_id } } }, { feishu: { state: 'running', active: true } });
  await h.reopen();
  assert.equal(h.field('app_id').value, completed.app_id);
  assert.equal(h.button('start').disabled, false);
});

for (const [status, message] of [
  ['denied', '手机端拒绝了授权。'], ['expired', '授权已过期。'], ['cancelled', '扫码已取消。'],
  ['not_found', '找不到扫码会话。'], ['error', '手机端创建机器人失败。'],
]) {
  test(`终态 ${status} 收起二维码、展示原因并允许重试`, async () => {
    const h = harness(path => response(path === pollPath ? { status, message } : initialQr));
    await h.load();
    h.click('start');
    await flush();
    await h.tick(5000);
    assert.deepEqual(h.delays(), []);
    assert.equal(h.node('panel').hidden, true);
    assert.equal(h.node('status').getAttribute('data-state'), 'error');
    assert.equal(h.node('status').textContent, message);
    assert.equal(h.button('start').disabled, false);
    h.click('start');
    await flush();
    assert.equal(h.node('panel').hidden, false);
  });
}

test('用户取消会中止在途轮询并发送当前会话 ID，丢弃迟到的完成响应', async () => {
  const poll = deferred();
  const h = harness(path => {
    if (path === qrPath + '/start') return response(initialQr);
    if (path === qrPath + '/cancel') return response({ status: 'cancelled' });
    return poll.promise;
  });
  await h.load();
  h.click('start');
  await flush();
  const ticking = h.tick(5000);
  const request = h.calls.at(-1);
  assert.equal(request.path, pollPath);
  assert.equal(request.signal.aborted, false);
  h.click('cancel');
  const cancel = h.calls.at(-1);
  assert.equal(request.signal.aborted, true);
  assert.equal(cancel.path, qrPath + '/cancel');
  assert.equal(cancel.method, 'POST');
  assert.deepEqual(JSON.parse(cancel.body), { session_id: initialQr.session_id });
  assert.deepEqual(h.delays(), []);
  assert.equal(h.node('panel').hidden, true);
  assert.equal(h.button('start').disabled, false);
  poll.resolve(response(completed));
  await ticking;
  assert.equal(h.calls.at(-1), cancel);
  assert.match(h.node('status').textContent, /已停止扫码/);
});

for (const method of ['切 Tab', '点击关闭', '程序关闭', 'Escape', '页面隐藏', '搜索隐藏 Tab', '离开页面', '重新挂载']) {
  test(`${method}后清除扫码定时器、中止在途轮询并丢弃迟到响应`, async () => {
    const poll = deferred();
    const h = harness(path => path === pollPath ? poll.promise : response(initialQr));
    await h.load();
    h.click('start');
    await flush();
    assert.deepEqual(h.delays(), [5000]);
    const ticking = h.tick(5000);
    const request = h.calls.at(-1);
    assert.equal(request.path, pollPath);
    assert.deepEqual(h.delays(), [15000]);
    h.leave(method);
    assert.ok(request.signal.aborted);
    assert.deepEqual(h.delays(), []);
    assert.equal(h.observers.size, 0);
    assert.equal(h.node('panel').hidden, true);
    assert.equal(h.node('status').textContent, '');
    assert.equal(h.button('start').disabled, false);
    poll.resolve(response(completed));
    await ticking;
    assert.equal(h.node('status').textContent, '');
    assert.equal(h.calls.at(-1), request);
  });
}

test('离开时清除等待中的下次轮询，旧的发起响应无法覆盖新会话', async () => {
  const start = deferred();
  let starts = 0;
  const h = harness(path => {
    assert.equal(path, qrPath + '/start');
    return ++starts === 1 ? start.promise : response({ ...initialQr, user_code: 'NEW-CODE' });
  });
  await h.load();
  h.click('start');
  const first = h.calls.at(-1);
  h.leave('切 Tab');
  assert.equal(first.signal.aborted, true);
  assert.deepEqual(h.delays(), []);
  h.click('start');
  await flush();
  start.resolve(response(initialQr));
  await flush();
  assert.equal(h.node('code').textContent, 'NEW-CODE');
  assert.deepEqual(h.delays(), [5000]);
  h.leave('切 Tab');
  assert.deepEqual(h.delays(), []);
  assert.equal(h.node('panel').hidden, true);
});

test('扫码请求超时后可重试，过期回包不恢复二维码', async () => {
  const start = deferred();
  const h = harness(() => start.promise);
  await h.load();
  h.click('start');
  const request = h.calls.at(-1);
  await h.tick(15000);
  assert.ok(request.signal.aborted);
  assert.equal(h.button('start').disabled, false);
  assert.match(h.node('status').textContent, /超时/);
  start.resolve(response(initialQr));
  await flush();
  assert.equal(h.node('panel').hidden, true);
  assert.deepEqual(h.delays(), []);
});

test('剪贴板不可用时保留官方链接并显示替代操作', async () => {
  const h = harness(() => response(initialQr), {
    writeText: async () => { throw new Error('clipboard unavailable'); },
  });
  await h.load();
  h.click('start');
  await flush();
  h.click('copy');
  await flush();
  assert.match(h.node('link-status').textContent, /无法复制.*在浏览器打开授权页/);
  assert.equal(h.node('link').getAttribute('href'), initialQr.verification_uri_complete);
});
