import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settingsMarkup = read('components/settings.html');
const settingsScript = read('js/settings.js');
const chatScript = read('js/chat.js');
const AUTH = '/api/auth/openai';
const XSS = '<img src=x onerror=bad()>';
const signedOut = { status: 'ok', installed: true, signed_in: false, models: [] };
const signedIn = { ...signedOut, signed_in: true, auth_type: 'chatgpt', plan_type: 'pro',
  email: XSS, models: ['gpt-6.2-sol', XSS, 'gpt-6.2-sol'] };
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const flush = () => new Promise(resolve => setImmediate(resolve));

const queryAll = Element.prototype.querySelectorAll;
const closest = Element.prototype.closest;
const descendantSelector = /^([.#][\w-]+) ([.#][\w-]+)$/;
Element.prototype.querySelectorAll = function (selector) {
  const descendant = descendantSelector.exec(selector);
  if (descendant) return queryAll.call(this, descendant[2]).filter(node => node.parentElement?.closest(descendant[1]));
  return queryAll.call(this, selector);
};
Element.prototype.closest = function (selector) {
  const descendant = descendantSelector.exec(selector);
  if (!descendant) return closest.call(this, selector);
  const match = closest.call(this, descendant[2]);
  return match?.parentElement?.closest(descendant[1]) ? match : null;
};
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  assert.equal(before.parentNode, this);
  node.remove();
  node.parentNode = this;
  this.children.splice(this.children.indexOf(before), 0, node);
  return node;
};
Element.prototype.removeAttribute = function (key) { delete this[key]; };
Object.defineProperties(Element.prototype, {
  firstChild: { get() { return this.children[0] || null; } },
  options: { get() { return this.children; } },
});

function dom(markup) {
  const document = new Element('document');
  document.innerHTML = '<body>' + markup + '</body>';
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  for (const node of [document, ...walk(document)]) {
    node.classList.contains = name => node.className.trim().split(/\s+/).includes(name);
    node.classList.toggle = (name, force = !node.classList.contains(name)) => {
      node.classList[force ? 'add' : 'remove'](name);
      return force;
    };
  }
  return document;
}

function settings(handler, initialProvider = 'codex_cli') {
  const document = dom(settingsMarkup.slice(settingsMarkup.indexOf('<div class="settings-bg"')));
  const timers = new Map(), calls = [], popups = [], clipboard = [];
  let nextTimer = 0;
  const ctx = vm.createContext({
    document, URL, AbortController, console,
    setTimeout(fn) { const id = ++nextTimer; timers.set(id, fn); return id; },
    clearTimeout: id => timers.delete(id),
    open(...args) { popups.push(args); return null; }, // 模拟弹窗被拦截后保留链接。
    navigator: { clipboard: { writeText: async value => clipboard.push(value) } },
    fetch: async (url, options = {}) => {
      const call = { url, method: options.method || 'GET', body: options.body && JSON.parse(options.body), signal: options.signal };
      calls.push(call);
      if (url === '/settings') return response({ settings: { provider: initialProvider } });
      if (url === '/api/llm/status') return response({ provider: initialProvider });
      return handler(call) ?? response({}, 404);
    },
  });
  ctx.window = ctx;
  vm.runInContext(read('js/llm-runtime.js'), ctx);
  vm.runInContext(settingsScript, ctx);
  const el = document.getElementById;
  const withData = (attribute, prop, value) => document.querySelectorAll(attribute).find(node => node.dataset[prop] === value);
  const auth = action => withData('[data-openai-auth]', 'openaiAuth', action);
  const provider = id => withData('[data-provider]', 'provider', id);
  const tab = id => withData('[data-tab]', 'tab', id);
  return { ctx, document, el, calls, popups, clipboard, timers, auth, provider, tab,
    preset: id => withData('[data-api-preset]', 'apiPreset', id),
    async open() { ctx.openSettings(); await flush(); await tab('llm').emit('click'); await flush(); },
    tick() {
      assert.equal(timers.size, 1);
      const [id, fn] = timers.entries().next().value;
      timers.delete(id);
      return fn();
    },
  };
}

test('浏览器授权保留可点击及可复制链接，完成后刷新状态、选模型并退出', async () => {
  const url = 'https://auth.openai.com/oauth/authorize?state=a%26b';
  let pollCount = 0;
  const h = settings(({ url: path }) => {
    if (path === AUTH + '/status') return response(signedOut);
    if (path === AUTH + '/status?refresh=1') return response(signedIn);
    if (path === AUTH + '/login/start') return response({ status: 'ok', login_id: 'browser/id', type: 'chatgpt', auth_url: url });
    if (path === AUTH + '/login/poll/browser%2Fid') return response({ status: ++pollCount === 1 ? 'pending' : 'completed' });
    if (path === AUTH + '/logout') return response({ status: 'ok', signed_in: false });
  });
  await h.open();
  const authStatus = h.el('settings-openai-auth-status');
  assert.match(authStatus.textContent, /未登录/);
  assert.match(h.provider('codex_cli').textContent, /Codex CLI/);
  assert.match(h.provider('minimax_code').textContent, /mcode CLI/);
  assert.equal(h.el('settings-openai-auth-card').classList.contains('llm-hidden'), false);
  assert.equal(h.el('settings-api-presets').classList.contains('llm-hidden'), true);
  await h.auth('login-browser').emit('click');
  const start = h.calls.find(call => call.url.endsWith('/login/start'));
  assert.equal(start.method, 'POST');
  assert.deepEqual(start.body, { mode: 'browser' });
  assert.deepEqual(h.popups, [[url, '_blank', 'noopener,noreferrer']]);
  const link = h.el('settings-openai-auth-link');
  assert.equal(link.href, url);
  assert.equal(link.textContent, url);
  assert.equal(link.hidden, false);
  assert.match(h.auth('login-device').textContent, /改用设备码登录/);
  assert.equal(h.auth('cancel').hidden, false);
  await h.auth('copy').emit('click');
  assert.deepEqual(h.clipboard, [url]);
  await h.tick();
  assert.equal(h.calls.some(call => call.url.endsWith('?refresh=1')), false);
  await h.tick();
  assert.equal(h.calls.at(-1).url, AUTH + '/status?refresh=1');
  assert.equal(h.timers.size, 0);
  assert.equal(h.el('settings-openai-auth-card').dataset.state, 'signed-in');
  assert.equal(authStatus.textContent, '已通过 ChatGPT Pro 账号登录（' + XSS + '）');
  assert.equal(authStatus.querySelector('img'), null);
  assert.equal(link.href, undefined);
  const modelList = h.el('settings-openai-auth-models');
  assert.deepEqual(modelList.children.map(button => button.textContent), ['gpt-6.2-sol', XSS]);
  assert.equal(modelList.querySelector('img'), null);
  await modelList.children[1].emit('click');
  assert.equal(h.el('settings-cli-model').value, XSS);
  await h.auth('logout').emit('click');
  assert.equal(h.calls.at(-1).url, AUTH + '/logout');
  assert.equal(h.calls.at(-1).method, 'POST');
  assert.match(authStatus.textContent, /未登录/);
  assert.equal(modelList.children.length, 0);
  assert.equal(h.auth('logout').hidden, true);
});

test('拒绝非 HTTPS 授权链接，切换设备码会取消旧请求，设备码及错误以文本显示', async () => {
  const verify = 'https://auth.openai.com/codex/device';
  const h = settings(({ url, body }) => {
    if (url === AUTH + '/status') return response(signedOut);
    if (url === AUTH + '/login/start') return response(body.mode === 'browser'
      ? { status: 'ok', login_id: 'unsafe', auth_url: 'javascript:bad()' }
      : { status: 'ok', login_id: 'device', type: 'chatgptDeviceCode', verification_url: verify, user_code: XSS });
    if (url === AUTH + '/login/cancel') return response({ status: 'cancelled', error: '', account: null });
    if (url === AUTH + '/login/poll/device') return response({ status: 'failed', error: XSS });
  });
  await h.open();
  await h.auth('login-browser').emit('click');
  assert.deepEqual(h.popups, []);
  assert.equal(h.el('settings-openai-auth-link').href, undefined);
  assert.match(h.el('settings-openai-auth-feedback').textContent, /HTTPS/);
  await h.auth('login-device').emit('click');
  assert.deepEqual(h.calls.slice(-2).map(({ url, body }) => [url, body]), [
    [AUTH + '/login/cancel', { login_id: 'unsafe' }],
    [AUTH + '/login/start', { mode: 'device_code' }],
  ]);
  assert.equal(h.el('settings-openai-auth-link').href, verify);
  assert.equal(h.el('settings-openai-auth-code').querySelector('code').textContent, XSS);
  assert.equal(h.el('settings-openai-auth-code').querySelector('img'), null);
  assert.deepEqual(h.popups, []);
  await h.tick();
  assert.equal(h.el('settings-openai-auth-feedback').textContent, XSS);
  assert.equal(h.el('settings-openai-auth-feedback').querySelector('img'), null);
  assert.equal(h.timers.size, 0);
});

test('缺少 Codex 时显示安装引导，刷新可重试；切页、关闭和取消停止轮询', async () => {
  let installed = false, resolvePoll;
  const h = settings(({ url }) => {
    if (url.startsWith(AUTH + '/status')) return response({ ...signedOut, installed, status: installed ? 'ok' : 'unavailable' });
    if (url === AUTH + '/login/start') return response({
      status: 'ok', login_id: 'active', auth_url: 'https://auth.openai.com/login',
    });
    if (url === AUTH + '/login/cancel') return response({ status: 'ok' });
    if (url === AUTH + '/login/poll/active') return new Promise(resolve => { resolvePoll = resolve; });
  });
  await h.open();
  assert.match(h.el('settings-openai-auth-status').textContent, /未安装 Codex/);
  assert.equal(h.auth('login-browser').hidden, true);
  installed = true;
  await h.auth('refresh').emit('click');
  assert.equal(h.calls.at(-1).url, AUTH + '/status?refresh=1');
  await h.auth('login-browser').emit('click');
  const poll = h.tick();
  const inFlight = h.calls.at(-1);
  await h.tab('general').emit('click');
  assert.equal(inFlight.signal.aborted, true);
  const count = h.calls.length;
  resolvePoll(response({ status: 'completed' }));
  await poll;
  assert.equal(h.calls.length, count);
  assert.equal(h.timers.size, 0);
  await h.tab('llm').emit('click');
  assert.equal(h.timers.size, 1);
  h.ctx.closeSettings();
  assert.equal(h.timers.size, 0);
  await h.open();
  assert.equal(h.timers.size, 1);
  await h.auth('cancel').emit('click');
  assert.deepEqual(h.calls.at(-1).body, { login_id: 'active' });
  assert.equal(h.timers.size, 0);
  assert.match(h.el('settings-openai-auth-feedback').textContent, /已取消/);
});

test('切换设备码时若浏览器授权已先完成，刷新账号并保留已完成的登录', async () => {
  const h = settings(({ url }) => {
    if (url === AUTH + '/status') return response(signedOut);
    if (url === AUTH + '/status?refresh=1') return response(signedIn);
    if (url === AUTH + '/login/start') return response({
      status: 'ok', login_id: 'browser', auth_url: 'https://auth.openai.com/login',
    });
    if (url === AUTH + '/login/cancel') return response({ status: 'completed', account: { type: 'chatgpt' } });
  });
  await h.open();
  await h.auth('login-browser').emit('click');
  await h.auth('login-device').emit('click');
  assert.equal(h.calls.filter(call => call.url.endsWith('/login/start')).length, 1);
  assert.equal(h.calls.at(-1).url, AUTH + '/status?refresh=1');
  assert.equal(h.el('settings-openai-auth-card').dataset.state, 'signed-in');
  assert.equal(h.timers.size, 0);
});

test('六个离线 API 预设填入正确协议和字段，切换来源时清空 API Key 并提供认证提示', async () => {
  const h = settings(() => undefined, 'openai');
  await h.open();
  const key = h.el('settings-llm-key');
  const presets = [
    ['openai_official', 'OpenAI API', 'openai', 'https://api.openai.com/v1', 'gpt-5.4-mini'],
    ['deepseek', 'DeepSeek', 'openai', 'https://api.deepseek.com', 'deepseek-flash'],
    ['minimax_api', 'MiniMax API', 'openai', 'https://api.minimax.io/v1', 'MiniMax-M3.1-Flash'],
    ['anthropic', 'Anthropic', 'anthropic', 'https://api.anthropic.com', 'claude-sonnet-5-5'],
    ['gemini_compat', 'Gemini', 'openai', 'https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-4-hydrogen'],
    ['openrouter', 'OpenRouter', 'openai', 'https://openrouter.ai/api/v1', 'openrouter/auto'],
  ];
  for (const [id, label, provider, url, model] of presets) {
    const button = h.preset(id);
    assert.equal(button.textContent, label);
    key.value = '用户为原来源填写的 Key';
    await key.emit('input');
    await button.emit('click');
    assert.equal(h.provider(provider)['aria-checked'], 'true');
    assert.equal(h.el('settings-llm-url').value, url);
    assert.equal(h.el('settings-llm-model').value, model);
    assert.equal(key.value, '');
    assert.deepEqual(h.document.querySelectorAll('[data-api-preset]').filter(b => b['aria-pressed'] === 'true'), [button]);
    assert.ok(h.el('settings-api-preset-note').textContent.includes(label));
    assert.match(h.el('settings-api-preset-note').textContent, /API Key/);
  }
  assert.equal(h.calls.filter(call => call.url === '/api/llm/presets').length, 1);
});

test('服务端可增强预设，拒绝不安全端点且响应到达时不覆写表单', async () => {
  let finishPresets;
  const h = settings(({ url }) => url === '/api/llm/presets'
    ? new Promise(resolve => { finishPresets = resolve; }) : undefined, 'openai');
  await h.open();
  await h.preset('openai_official').emit('click');
  const urlField = h.el('settings-llm-url');
  urlField.value = 'https://example.com/my-config';
  finishPresets(response({ status: 'ok', presets: [
    { id: 'openai_official', label: 'OpenAI', provider: 'openai', base_url: 'https://api.openai.com/v1', model: 'remote-model', auth_note: XSS },
    { id: 'deepseek', provider: 'openai', base_url: 'http://api.deepseek.com', model: 'untrusted' },
  ] }));
  await flush();
  assert.equal(urlField.value, 'https://example.com/my-config');
  await h.preset('openai_official').emit('click');
  assert.equal(h.el('settings-llm-model').value, 'remote-model');
  assert.ok(h.el('settings-api-preset-note').textContent.includes(XSS));
  assert.equal(h.el('settings-api-preset-note').querySelector('img'), null);
  await h.preset('deepseek').emit('click');
  assert.equal(urlField.value, 'https://api.deepseek.com');
});

function chat(fetch = async () => response({}, 404)) {
  const document = dom('<textarea id="input"></textarea><button id="btn-send"></button><div id="messages"></div>');
  const ctx = vm.createContext({
    document, console, fetch, AbortController, TextDecoder, performance,
    addEventListener() {}, setTimeout() {}, clearTimeout() {},
  });
  ctx.window = ctx;
  vm.runInContext(read('js/util.js'), ctx);
  vm.runInContext(chatScript, ctx);
  return { Chat: ctx.Chat, document, el: document.getElementById };
}

const searchStep = { call_id: 'call_1', tool: 'search_local_papers', label: '检索本地论文库', arguments_preview: 'query=' + XSS };

test('工具按调用 ID 更新，保留执行详情并在最后一步完成时自动收起', () => {
  const { Chat } = chat();
  const host = dom('<div id="answer"><span class="status-chip">状态</span><span class="message-content">正文</span></div>').getElementById('answer');
  Chat.renderToolEvent({ ...searchStep, phase: 'start' }, host);
  const trace = host.querySelector('.harness-trace');
  const details = trace.querySelector('details');
  const summary = trace.querySelector('summary');
  assert.equal(host.children[1], trace);
  assert.equal(host.children[2].className, 'message-content');
  assert.match(summary.textContent, /正在调用科研工具 · 检索本地论文库…/);
  const first = trace.querySelector('.harness-trace-step');
  assert.equal(first.dataset.state, 'running');
  details.open = true;
  Chat.renderToolEvent({ ...searchStep, call_id: 'call_2', phase: 'start' }, host);
  Chat.renderToolEvent({ call_id: 'call_1', phase: 'end', ok: true, summary: XSS, duration_ms: 142 }, host);
  assert.equal(details.open, true);
  assert.equal(trace.dataset.state, 'running');
  assert.equal(first.dataset.state, 'ok');
  assert.match(first.textContent, /search_local_papers/);
  assert.match(first.textContent, /142ms/);
  assert.ok(first.textContent.includes('query=' + XSS));
  assert.ok(first.textContent.endsWith(XSS));
  assert.equal(trace.querySelector('img'), null);
  Chat.renderToolEvent({ call_id: 'call_2', phase: 'end', ok: false, summary: '无结果' }, host);
  Chat.renderToolEvent({ ...searchStep, call_id: 'call_2', phase: 'start' }, host);
  assert.equal(host.querySelectorAll('.harness-trace').length, 1);
  assert.deepEqual(trace.querySelectorAll('.harness-trace-step').map(step => step.dataset.state), ['ok', 'error']);
  assert.equal(trace.dataset.state, 'settled');
  assert.equal(details.open, false);
  assert.equal(summary.textContent, '已使用 2 项科研工具 · 检索本地论文库');
});

test('历史回放复用同一折叠轨迹，助手正文和旧消息保持可读', () => {
  const { Chat, el, document } = chat();
  const steps = [
    { ...searchStep, ok: true, summary: '找到 4 篇本地相关论文', duration_ms: 142 },
    { call_id: 'call_2', label: XSS, ok: false, summary: '核验失败', duration_ms: 0 },
  ];
  const target = document.createElement('div');
  Chat.renderToolTrace(steps, target);
  assert.equal(target.querySelector('details').open, false);
  assert.ok(target.querySelector('summary').textContent.endsWith(XSS));
  assert.equal(target.querySelector('img'), null);
  assert.match(target.querySelectorAll('.harness-trace-step')[1].textContent, /0ms/);
  Chat.renderMessages([{ role: 'assistant', content: '旧回复' }, { role: 'assistant', content: '研究结果', tool_trace: steps }]);
  const [old, current] = el('messages').children;
  assert.equal(old.querySelector('.harness-trace'), null);
  assert.equal(current.querySelector('summary').textContent, target.querySelector('summary').textContent);
  assert.equal(current.querySelector('.message-content').textContent, '研究结果');
});

test('真实 SSE 分发在正文到达前展示进行中状态，断流后标明工具结果未确认', async () => {
  const frames = [
    { type: 'start', session_id: 'session' },
    { type: 'tool_event', phase: 'start', ...searchStep },
    { type: 'delta', text: '已收到部分正文' },
  ];
  let readFrames = 0, during;
  const h = chat(async url => {
    if (url !== '/api/chat/stream') return response({}, 404);
    return { ok: true, body: { getReader: () => ({ read: async () => {
      if (readFrames === 2) during = h.el('messages').querySelector('summary')?.textContent;
      if (readFrames === frames.length) return { done: true };
      const bytes = new TextEncoder().encode('data: ' + JSON.stringify(frames[readFrames++]) + '\n\n');
      return { done: false, value: bytes };
    } }) } };
  });
  h.el('input').value = '检索本地论文';
  await h.Chat.sendMessage();
  const host = h.el('messages').querySelector('.assistant');
  assert.equal(during, '正在调用科研工具 · 检索本地论文库…');
  assert.match(host.querySelector('.message-content').textContent, /已收到部分正文/);
  assert.match(host.querySelector('.harness-trace-step').textContent, /结果未确认/);
  assert.equal(host.querySelector('details').open, false);
});

test('四个前端交付文件全部使用 LF', () => {
  for (const path of ['components/settings.html', 'js/settings.js', 'js/chat.js', 'css/cursor-overhaul.css']) {
    assert.doesNotMatch(read(path), /\r/, path);
  }
});
