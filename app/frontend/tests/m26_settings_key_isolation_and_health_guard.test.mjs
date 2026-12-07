import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settingsMarkup = read('components/settings.html');
const settingsPanel = settingsMarkup.slice(settingsMarkup.indexOf('<div class="settings-bg"'));
const openAIUrl = 'https://api.openai.com/v1';
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const flush = () => new Promise(resolve => setImmediate(resolve));

const queryAll = Element.prototype.querySelectorAll;
const closest = Element.prototype.closest;
const descendantSelector = /^([.#][\w-]+) ([.#][\w-]+)$/;
Element.prototype.querySelectorAll = function (selector) {
  const match = descendantSelector.exec(selector);
  if (!match) return queryAll.call(this, selector);
  return queryAll.call(this, match[2]).filter(node => node.parentElement?.closest(match[1]));
};
Element.prototype.closest = function (selector) {
  const match = descendantSelector.exec(selector);
  if (!match) return closest.call(this, selector);
  const node = closest.call(this, match[2]);
  return node?.parentElement?.closest(match[1]) ? node : null;
};
Element.prototype.insertBefore = function (node, before) {
  assert.equal(before.parentNode, this);
  node.remove();
  node.parentNode = this;
  this.children.splice(this.children.indexOf(before), 0, node);
};
Element.prototype.removeAttribute = function (key) { delete this[key]; };
Object.defineProperties(Element.prototype, {
  firstChild: { get() { return this.children[0] || null; } },
  options: { get() { return this.children; } },
});

function boot(markup, scripts, env) {
  const document = new Element('document');
  document.innerHTML = '<html><body>' + markup + '</body></html>';
  document.documentElement = document.querySelector('html');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  for (const node of walk(document)) {
    node.classList.contains = name => node.className.split(/\s+/).includes(name);
    node.classList.toggle = (name, force = !node.classList.contains(name)) => {
      node.classList[force ? 'add' : 'remove'](name);
      return force;
    };
  }
  const ctx = ensureUtilInContext(vm.createContext({
    document, console, URL, localStorage: { setItem() {} },
    addEventListener() {}, setTimeout() {}, clearTimeout() {}, ...env,
  }));
  ctx.window = ctx;
  for (const path of ['js/util.js', 'js/llm-runtime.js', ...scripts]) vm.runInContext(read(path), ctx);
  return { ctx, document, el: document.getElementById };
}

async function settings({ savedKey = '', baseUrl = openAIUrl + '/', rejectedSave } = {}) {
  const calls = [], alerts = [], toasts = [];
  const stored = { provider: 'openai', llm_base_url: baseUrl, llm_model: 'gpt-fixture', llm_api_key: savedKey };
  const h = boot(settingsPanel, ['js/settings.js'], {
    alert: text => alerts.push(text),
    async fetch(url, options = {}) {
      const method = options.method || 'GET';
      const body = options.body && JSON.parse(options.body);
      calls.push({ url, method, body });
      if (url === '/settings' && method === 'POST') {
        if (rejectedSave) return rejectedSave;
        Object.assign(stored, body);
        return response({ applied: 5 });
      }
      if (url === '/settings') return response({ settings: { ...stored, llm_api_key: stored.llm_api_key ? '***' : '' } });
      if (url === '/api/llm/test') return response({ status: 'ok', chat_path: { status: 'ok' } });
      if (url.startsWith('/api/llm/status')) return response({ configured_provider: stored.provider, model: stored.llm_model });
      return response({}, 404);
    },
  });
  h.ctx.showToast = text => toasts.push(text);
  const find = (attr, key, value) => h.document.querySelectorAll('[data-' + attr + ']')
    .find(node => node.dataset[key] === value);
  await h.ctx.loadSettingsToUI();
  return {
    ...h, toasts, alerts,
    async edit(id, value) {
      const field = h.el('settings-llm-' + id);
      field.value = value;
      await field.emit('input');
    },
    preset: id => find('api-preset', 'apiPreset', id).emit('click'),
    provider: id => find('provider', 'provider', id).emit('click'),
    save: h.ctx.saveSettings,
    async testCurrent() {
      await find('llm-action', 'llmAction', 'test-current').emit('click');
      await flush();
    },
    posts: url => calls.filter(call => call.method === 'POST' && call.url === url).map(call => call.body),
  };
}

function assertSourceWarning(h, provider) {
  const state = h.el('settings-llm-key-state');
  assert.match(state.textContent, /已切换服务来源，原 API Key 不会沿用/);
  assert.equal(state.classList.contains('is-warn'), true);
  assert.equal(h.el('settings-llm-key-clear').classList.contains('llm-hidden'), true);
  const missing = '已切换服务来源，请填写新服务的 API Key（不会沿用原密钥）';
  assert.deepEqual(Array.from(h.ctx.llmMissingFields(provider)), [missing]);
  assert.ok(h.el('settings-provider-hint').textContent.includes(missing));
}

for (const [name, provider, changeSource] of [
  ['DeepSeek 预设', 'openai', h => h.preset('deepseek')],
  ['Anthropic 提供方', 'anthropic', h => h.provider('anthropic')],
  ['手改 Base URL', 'openai', h => h.edit('url', 'https://other.example/v1')],
]) {
  test(`切换至${name}时立即清空未保存的 OpenAI Key，并拦住测试和保存`, async () => {
    const h = await settings();
    await h.edit('key', 'sk-unsaved-fixture');
    assert.equal(h.el('settings-llm-key').value, 'sk-unsaved-fixture');
    assert.deepEqual(Array.from(h.ctx.llmMissingFields('openai')), []);

    await changeSource(h);
    assert.equal(h.el('settings-llm-key').value, '');
    const missing = Array.from(h.ctx.llmMissingFields(provider));
    assert.equal(missing.length, 1);
    assert.match(missing[0], /请填写 API Key/);
    await h.save();
    assert.match(h.toasts.at(-1), /请填写 API Key/);
    await h.testCurrent();
    assert.match(h.el('settings-test-result').textContent, /请先填写 API Key/);
    assert.deepEqual(h.posts('/settings'), []);
    assert.deepEqual(h.posts('/api/llm/test'), []);
  });
}

test('首次后填 URL 时保留未保存 Key，只有后续来源变更才清空', async () => {
  const h = await settings({ baseUrl: '' });
  await h.edit('key', 'sk-first-url-fixture');
  await h.edit('url', openAIUrl + '/');
  assert.equal(h.el('settings-llm-key').value, 'sk-first-url-fixture');
  assert.deepEqual(Array.from(h.ctx.llmMissingFields('openai')), []);
  await h.edit('url', '  ' + openAIUrl + '///  ');
  await h.preset('openai_official');
  assert.equal(h.el('settings-llm-key').value, 'sk-first-url-fixture');
  await h.testCurrent();
  assert.equal(h.posts('/api/llm/test')[0].api_key, 'sk-first-url-fixture');

  await h.edit('url', 'https://other.example/v1');
  assert.equal(h.el('settings-llm-key').value, '');
});

for (const [name, changeSource] of [
  ['预设', h => h.preset('openai_official')],
  ['提供方', h => h.provider('anthropic')],
]) {
  test(`Base URL 留空时切换${name}也清空未保存 Key`, async () => {
    const h = await settings({ baseUrl: '' });
    await h.edit('key', 'sk-no-url-fixture');
    await changeSource(h);
    assert.equal(h.el('settings-llm-key').value, '');
  });
}

for (const [preset, provider] of [['deepseek', 'openai'], ['anthropic', 'anthropic'], ['openrouter', 'openai']]) {
  test(`刚保存的 OpenAI Key 无法跨来源用于 ${preset} 预设`, async () => {
    const h = await settings();
    await h.edit('key', 'sk-openai-fixture');
    await h.save();
    assert.equal(h.posts('/settings')[0].llm_api_key, 'sk-openai-fixture');
    assert.equal(h.el('settings-llm-key').value, '');
    assert.equal(h.ctx.isSavedLLMKeyReusable(), true);

    await h.preset(preset);
    assertSourceWarning(h, provider);
    await h.save();
    assert.equal(h.posts('/settings').length, 1);
    assert.match(h.toasts.at(-1), /请填写新服务的 API Key/);

    await h.testCurrent();
    assert.deepEqual(h.posts('/api/llm/test'), []);
    const result = h.el('settings-test-result');
    assert.equal(result.hidden, false);
    assert.equal(result.className, 'llm-status warn');
    assert.match(result.textContent, /请先填写新服务的 API Key/);

    await h.edit('key', 'sk-new-service-fixture');
    assert.equal(h.el('settings-llm-key-state').classList.contains('is-warn'), false);
    await h.testCurrent();
    assert.equal(h.posts('/api/llm/test')[0].api_key, 'sk-new-service-fixture');
    await h.save();
    assert.equal(h.posts('/settings')[1].llm_api_key, 'sk-new-service-fixture');
    assert.equal(h.ctx.isSavedLLMKeyReusable(), true);
  });
}

test('手改 URL 即时隔离旧 Key，改回原地址后可留空改模型及测试', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture' });
  assert.equal(h.el('settings-llm-key').value, '');
  await h.edit('url', 'https://other.example/v1');
  assertSourceWarning(h, 'openai');
  await h.save();
  await h.testCurrent();
  assert.deepEqual(h.posts('/settings'), []);
  assert.deepEqual(h.posts('/api/llm/test'), []);

  await h.edit('url', '  ' + openAIUrl + '///  ');
  assert.match(h.el('settings-llm-key-state').textContent, /^已配置/);
  assert.equal(h.el('settings-llm-key-clear').classList.contains('llm-hidden'), false);
  assert.deepEqual(Array.from(h.ctx.llmMissingFields('openai')), []);
  await h.edit('model', 'gpt-another');
  await h.save();
  const [payload] = h.posts('/settings');
  assert.equal(payload.llm_model, 'gpt-another');
  assert.equal(Object.hasOwn(payload, 'llm_api_key'), false);
  await h.testCurrent();
  assert.equal(h.posts('/api/llm/test')[0].api_key, '__SAVED__');
});

test('提供方变更会隔离同一 URL 的密钥，回到原预设可取消待清除', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture' });
  await h.provider('anthropic');
  assert.equal(h.el('settings-llm-url').value, openAIUrl + '/');
  assertSourceWarning(h, 'anthropic');
  await h.preset('openai_official');
  await h.el('settings-llm-key-clear').emit('click');
  assert.match(h.el('settings-llm-key-state').textContent, /将在保存后清除/);
  await h.testCurrent();
  assert.deepEqual(h.posts('/api/llm/test'), []);
  await h.preset('openai_official');
  assert.equal(h.ctx.isSavedLLMKeyReusable(), true);
  assert.equal(h.el('settings-llm-key-clear').classList.contains('llm-hidden'), false);
});

test('切到 llama.cpp 时测试用空 Key，留空保存显式清除旧密钥', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture' });
  await h.provider('llama_cpp');
  await h.edit('url', 'http://localhost:8080/v1');
  await h.edit('model', 'local-model');
  assert.match(h.el('settings-llm-key-state').textContent, /留空保存将清除旧密钥/);
  await h.testCurrent();
  assert.equal(h.posts('/api/llm/test')[0].api_key, '');
  await h.save();
  assert.equal(h.posts('/settings')[0].provider, 'llama_cpp');
  assert.equal(h.posts('/settings')[0].llm_api_key, '');
  assert.equal(h.ctx.isSavedLLMKeyReusable(), false);
  await h.preset('openai_official');
  assert.equal(h.el('settings-llm-key-state').textContent, '未配置 API Key');
});

test('手工输入打码值或复用标记无法绕过新来源的密钥检查', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture' });
  await h.preset('deepseek');
  for (const placeholder of ['***', '__SAVED__']) {
    await h.edit('key', placeholder);
    assertSourceWarning(h, 'openai');
    await h.testCurrent();
    await h.save();
  }
  assert.deepEqual(h.posts('/api/llm/test'), []);
  assert.deepEqual(h.posts('/settings'), []);
});

test('保存失败优先显示后端 detail，原密钥仍绑定原服务', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture', rejectedSave: response({
    detail: '后端拒绝切换服务', error: '普通错误', message: '普通消息',
  }, 400) });
  const chatCalls = [];
  h.ctx.Chat = {
    invalidateConfigState: model => chatCalls.push(model),
    refreshHealth: () => chatCalls.push('refreshHealth'),
  };
  await h.preset('deepseek');
  await h.edit('key', 'sk-rejected-fixture');
  await h.save();
  assert.deepEqual(h.alerts, []);
  const feedback = h.el('settings-inline-feedback');
  assert.equal(feedback.hidden, false);
  assert.match(feedback.textContent, /后端拒绝切换服务/);
  assert.match(h.toasts.at(-1), /后端拒绝切换服务/);
  assert.deepEqual(chatCalls, []);
  assert.equal(h.el('settings-llm-key').value, 'sk-rejected-fixture');
  assert.equal(h.ctx.isSavedLLMKeyReusable(), false);
  await h.preset('openai_official');
  assert.equal(h.ctx.isSavedLLMKeyReusable(), true);
});

test('兼容旧聊天页的刷新接口', async () => {
  const h = await settings({ savedKey: 'sk-stored-fixture' });
  let refreshed = 0;
  h.ctx.Chat = { refreshHealth() { refreshed++; } };
  await h.save();
  assert.equal(refreshed, 1);
});

test('保存回包后保留新填 Key 的来源记录', async () => {
  const h = await settings();
  const saveGate = deferred();
  const fetch = h.ctx.fetch;
  h.ctx.fetch = async (url, options) => {
    if (url === '/settings' && options?.method === 'POST') await saveGate.promise;
    return fetch(url, options);
  };
  await h.edit('key', 'sk-saving-fixture');
  const saving = h.save();
  await h.edit('key', 'sk-new-draft-fixture');
  saveGate.resolve();
  await saving;
  assert.equal(h.el('settings-llm-key').value, 'sk-new-draft-fixture');
  await h.edit('url', 'https://other.example/v1');
  assert.equal(h.el('settings-llm-key').value, '');
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const statusIds = ['status-uptime', 'status-dot', 'status-llm', 'status-provider', 'status-model', 'config-pill-model'];
function observation(model, provider = 'codex_cli', status = 'ok') {
  return { runtime: { model, provider, status, configured: true, evidence: 'generation',
    checked_at: 1700000000, age_seconds: 2, ttl_seconds: 90, reason: '观测 ' + model } };
}

function chat({ withSettings = false } = {}) {
  let uptime = 0, held;
  const stored = { provider: 'codex_cli', llm_model: 'A' };
  const calls = [];
  function sendProbe(url, result) {
    if (held?.url !== url) return result;
    const { phase, entered, release } = held;
    held = undefined;
    function pause() {
      entered.resolve();
      return release.promise;
    }
    return phase === 'fetch' ? pause() : { ...result, json: pause };
  }
  const h = boot('<div id="messages"></div><button id="config-pill"><span id="config-pill-model"></span></button>' +
    '<div id="config-panel" hidden><div id="config-model-list"></div></div>' +
    statusIds.slice(0, -1).map(id => '<div id="' + id + '"></div>').join('') + (withSettings ? settingsPanel : ''),
    withSettings ? ['js/settings.js', 'js/chat.js'] : ['js/chat.js'], {
    alert: message => assert.fail(message),
    async fetch(url, options = {}) {
      calls.push(url);
      if (url === '/api/settings/llm') return response(stored);
      if (url === '/api/auth/openai/status') return response({ signed_in: true, models: ['A', 'B'] });
      if (url === '/settings') {
        if (options.method !== 'POST') return response({ settings: stored });
        Object.assign(stored, JSON.parse(options.body));
        return response({ applied: 2 });
      }
      if (url === '/health') return sendProbe(url, response({ uptime_s: ++uptime }));
      if (url === '/api/llm/status') {
        const model = stored.provider === 'ollama' ? stored.ollama_model : stored.llm_model;
        return sendProbe(url, response(observation(model.trim(), stored.provider)));
      }
      throw new Error('意外请求 ' + url);
    },
  });
  const { Chat } = h.ctx;
  const modelItems = () => h.el('config-model-list').querySelectorAll('[data-model]');
  return {
    ...h, Chat, calls,
    holdNext(url, phase) {
      assert.equal(held, undefined);
      held = { url, phase, release: deferred(), entered: deferred() };
      return { ...held.release, reached: held.entered.promise };
    },
    async switchModel(target) {
      await Chat.toggleConfigPanel(true);
      const item = modelItems().find(node => node.dataset.model === target);
      assert.ok(item);
      await Chat.onConfigPanelClick({ target: item });
    },
    async selectedModel() {
      await Chat.toggleConfigPanel(true);
      return modelItems().find(item => item['aria-checked'] === 'true')?.dataset.model;
    },
    snapshot: () => statusIds.map(id => {
      const node = h.el(id);
      return [node.textContent, node.className, node.title, node.style.color];
    }),
  };
}

function assertHealthyModel(h, model, uptime, provider = 'codex_cli') {
  assert.equal(h.el('status-uptime').textContent, 'uptime: ' + uptime + 's');
  assert.equal(h.el('status-dot').className, 'status-dot is-ok');
  assert.equal(h.el('status-llm').textContent, '最近回复成功');
  assert.equal(h.el('status-provider').textContent, 'provider: ' + provider);
  assert.equal(h.el('status-model').textContent, 'model: ' + model);
  assert.equal(h.el('config-pill-model').textContent, '● ' + model);
}

for (const [provider, input] of [['codex_cli', 'settings-cli-model'], ['ollama', 'settings-ollama-model']]) {
  test(`设置保存 ${provider} 的新模型后立即发起探测，晚到的旧响应无法覆盖 B`, async () => {
    const h = chat({ withSettings: true });
    const toasts = [];
    h.ctx.showToast = message => toasts.push(message);
    await h.ctx.loadSettingsToUI();
    await h.Chat.refreshHealth();
    assertHealthyModel(h, 'A', 1);

    const old = h.holdNext('/api/llm/status', 'json');
    const pending = h.Chat.refreshHealth();
    await old.reached;
    if (provider === 'ollama') {
      const ollama = h.document.querySelectorAll('[data-provider]').find(node => node.dataset.provider === 'ollama');
      await ollama.emit('click');
    }
    h.el(input).value = '  B  ';
    const fresh = h.holdNext('/health', 'fetch');
    const start = h.calls.length;
    await h.ctx.saveSettings();
    assert.match(toasts.at(-1), /设置已保存/);
    assert.equal(h.el('status-model').textContent, 'model: B');
    assert.equal(h.el('config-pill-model').textContent, '● B');
    assert.equal(h.el('config-pill-model').title, 'B');
    assert.deepEqual(h.calls.slice(start), ['/settings', '/api/llm/status', '/health']);
    await fresh.reached;
    fresh.resolve(response({ uptime_s: 3 }));
    await flush();
    assert.deepEqual(h.calls.slice(start), ['/settings', '/api/llm/status', '/health', '/api/llm/status']);
    assertHealthyModel(h, 'B', 3, provider);
    const latest = h.snapshot();

    old.resolve(observation('A'));
    await pending;
    assert.deepEqual(h.snapshot(), latest);
  });
}

for (const [url, phase] of [
  ['/health', 'fetch'], ['/health', 'json'], ['/api/llm/status', 'fetch'], ['/api/llm/status', 'json'],
]) {
  test(`切到 B 后丢弃等待 ${url} ${phase} 的旧成功探测`, async () => {
    const h = chat();
    const old = h.holdNext(url, phase);
    const pending = h.Chat.refreshHealth();
    await old.reached;
    assert.equal(h.el('status-uptime').textContent, '');

    const fresh = h.holdNext('/health', 'fetch');
    await h.switchModel('B');
    await fresh.reached;
    assert.equal(h.el('status-model').textContent, 'model: B');
    assert.equal(h.el('config-pill-model').textContent, '● B');
    fresh.resolve(response({ uptime_s: 2 }));
    await flush();
    assertHealthyModel(h, 'B', 2);
    const latest = h.snapshot();
    const requests = h.calls.length;

    const stale = url === '/health' ? { uptime_s: 1 } : observation('A', 'anthropic', 'error');
    let staleJsonReads = 0;
    old.resolve(phase === 'json' ? stale : { ...response(stale), json: async () => { staleJsonReads++; return stale; } });
    await pending;
    assert.equal(staleJsonReads, 0);
    assert.equal(h.calls.length, requests);
    assert.deepEqual(h.snapshot(), latest);
    assert.equal(await h.selectedModel(), 'B');
  });
}

test('切到 B 后旧探测失败不会改红状态灯或覆盖模型', async () => {
  const h = chat();
  const old = h.holdNext('/api/llm/status', 'fetch');
  const pending = h.Chat.refreshHealth();
  await old.reached;
  await h.switchModel('B');
  await flush();
  assertHealthyModel(h, 'B', 2);
  const latest = h.snapshot();
  old.reject(new Error('旧探测连接中断'));
  await pending;
  assert.deepEqual(h.snapshot(), latest);
});

for (const switches of [['B', 'A'], []]) {
  test(switches.length ? 'A → B → A 后仍丢弃首个 A 的观测' : '配置不变时也只接受最新探测', async () => {
    const h = chat();
    const old = h.holdNext('/api/llm/status', 'json');
    const pending = h.Chat.refreshHealth();
    await old.reached;
    if (switches.length) {
      for (const model of switches) await h.switchModel(model);
      await flush();
    } else {
      await h.Chat.refreshHealth();
    }
    assertHealthyModel(h, 'A', switches.length ? 3 : 2);
    const latest = h.snapshot();
    old.resolve(observation('A', 'anthropic', 'error'));
    await pending;
    assert.deepEqual(h.snapshot(), latest);
    assert.equal(await h.selectedModel(), 'A');
  });
}

test('停止后持久化的工具调用在历史回放中显示结果未确认且没有耗时', () => {
  const { Chat, el } = chat();
  Chat.renderMessages([{ role: 'assistant', content: '部分答复', tool_trace: [{
    call_id: 'call_stop', tool: 'search_local_papers', label: '检索本地论文库',
    arguments_preview: 'query=fixture', ok: null, summary: '对话已停止，结果未确认', duration_ms: null,
  }] }]);
  const row = el('messages').querySelector('.harness-trace-step');
  assert.equal(row.querySelector('.harness-trace-step-status').textContent, '结果未确认');
  assert.match(row.textContent, /对话已停止，结果未确认/);
  assert.doesNotMatch(row.textContent, /0ms|nullms/);
});
