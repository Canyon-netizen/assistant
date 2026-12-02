// A-016-2：执行完整向导脚本，验证保存、重启判定与当前表单测试的实际调用。
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';

const source = readFileSync(new URL('../js/onboarding.js', import.meta.url), 'utf8');
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };

function element(value = '') {
  const classes = new Set(), events = {};
  return { value, textContent: '', innerHTML: '', style: {}, dataset: {}, hidden: false, children: [],
    classList: { add: (...v) => v.forEach(x => classes.add(x)), remove: (...v) => v.forEach(x => classes.delete(x)),
      contains: v => classes.has(v), toggle: (v, on) => on ? classes.add(v) : classes.delete(v) },
    appendChild(child) { this.children.push(child); },
    querySelector(selector) { return selector === '.ollama-error-hint' ? this.children.find(c => c.className === 'ollama-error-hint') || null : null; },
    addEventListener(event, handler) { (events[event] ||= []).push(handler); },
    fire(event) { for (const handler of events[event] || []) handler({ target: this }); } };
}

function harness(handler = async () => reply({ settings: { provider: 'ollama' } })) {
  const ids = Object.fromEntries(['onboarding-modal', 'ob-inline-feedback', 'ob-ollama-url', 'ob-ollama-model', 'ob-api-url', 'ob-api-model',
    'ob-api-key', 'ob-ollama-config', 'ob-openai-config', 'ob-connection-result', 'ob-finish-text'].map(id => [id, element()]));
  ids['ob-inline-feedback'].hidden = true;
  ids['ob-ollama-url'].value = 'http://localhost:11434';
  const radios = [element('ollama'), element('openai')]; radios[0].checked = true;
  const options = radios.map(r => ({ ...element(), querySelector: () => r }));
  const requests = [], alerts = [], toasts = [], timers = new Map(); let reloads = 0, sequence = 0;
  const context = vm.createContext({ console, WeakSet, AbortController,
    document: { readyState: 'loading', getElementById: id => ids[id] || null, createElement: () => element(),
      querySelector: q => q.includes(':checked') ? radios.find(r => r.checked) : null,
      querySelectorAll: q => q === 'input[name="llm-source"]' ? radios : q === '.llm-source-option' ? options : [], addEventListener() {} },
    window: { location: { reload() { reloads++; } } }, sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout(fn) { const id = ++sequence; timers.set(id, fn); return id; }, clearTimeout(id) { timers.delete(id); },
    alert: text => alerts.push(text), showToast: text => toasts.push(text),
    escapeHtml: text => String(text).replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    fetch: async (url, options = {}) => { requests.push({ url, ...options }); return handler(url, options); } });
  vm.runInContext(source, context);
  return { context, ids, requests, alerts, toasts, timers, reloads: () => reloads,
    call: (fn, ...args) => context[fn](...args), select(provider) { radios.forEach(r => { r.checked = r.value === provider; }); } };
}

test('云端和本地保存显式 provider，保存回执必须与填写一致', async () => {
  const h = harness(async (url, options) => { const body = JSON.parse(options.body); return reply({ status: 'ok', applied: Object.keys(body).length,
    settings: { ...body, ...(body.llm_api_key ? { llm_api_key: '***' } : {}) } }); });
  h.select('openai'); h.ids['ob-api-url'].value = 'http://example.test/v1/'; h.ids['ob-api-model'].value = 'cloud-model'; h.ids['ob-api-key'].value = 'test-key';
  assert.equal(await h.call('obSaveConfig'), true);
  assert.equal(JSON.parse(h.requests[0].body).provider, 'openai');
  h.select('ollama'); h.ids['ob-ollama-model'].value = 'local-model';
  assert.equal(await h.call('obSaveConfig'), true);
  assert.deepEqual(JSON.parse(h.requests[1].body), { provider: 'ollama', ollama_model: 'local-model', llm_base_url: 'http://localhost:11434', llm_model: 'local-model' });
});

for (const result of [reply({ detail: '磁盘不可写' }, 503), reply({ applied: 0 }), reply({ status: 'ok', applied: 4 }),
  reply({ status: 'ok', applied: 4, settings: { provider: 'openai', llm_model: '别的模型' } })]) {
  test('不完整或失败的配置回执阻止前进且保留输入 ' + JSON.stringify(result.status), async () => {
    const h = harness(async () => result); h.select('openai');
    h.ids['ob-api-url'].value = 'http://example.test/v1'; h.ids['ob-api-model'].value = 'draft'; h.ids['ob-api-key'].value = 'draft-key';
    vm.runInContext('obCurrentStep = 2', h.context);
    await h.call('obNextStep');
    assert.equal(vm.runInContext('obCurrentStep', h.context), 2);
    assert.equal(h.ids['ob-api-model'].value, 'draft'); assert.equal(h.ids['ob-api-key'].value, 'draft-key');
    assert.deepEqual(h.alerts, []);
    assert.equal(h.ids['ob-inline-feedback'].hidden, false);
    assert.match(h.ids['ob-inline-feedback'].textContent, /未能确认/);
  });
}

for (const [fn, outcome] of [['obSkip', 'skipped'], ['obFinish', 'completed']]) {
  test(fn + '等待持久化确认才关闭；失败保留当前页面', async () => {
    const gate = deferred(), h = harness(() => gate.promise); h.ids['onboarding-modal'].classList.add('open');
    const pending = h.call(fn);
    assert.equal(h.ids['onboarding-modal'].classList.contains('open'), true);
    gate.resolve(reply({ status: 'ok', setup_status: outcome })); await pending;
    assert.equal(h.ids['onboarding-modal'].classList.contains('open'), false);
    assert.equal(h.reloads(), fn === 'obFinish' ? 1 : 0);
    assert.equal(JSON.parse(h.requests[0].body).outcome, outcome);
    const failed = harness(async () => reply({ detail: '不可写' }, 503)); failed.ids['onboarding-modal'].classList.add('open');
    await failed.call(fn); assert.equal(failed.ids['onboarding-modal'].classList.contains('open'), true);
    assert.equal(failed.reloads(), 0);
    assert.deepEqual(failed.alerts, []);
    assert.equal(failed.ids['ob-inline-feedback'].hidden, false);
    assert.match(failed.ids['ob-inline-feedback'].textContent, /状态未保存/);
  });
}

test('已跳过的空库不自动重开，新用户自动打开，状态未知明确提示', async () => {
  for (const status of ['skipped', 'completed', 'legacy', 'unavailable', 'new']) {
    const h = harness(async url => url === '/onboarding/status' ? reply({ setup: { status, should_open: status === 'new', reason: '状态不可读' } }) : reply({ settings: { provider: 'ollama' } }));
    await h.call('maybeOpenOnboarding');
    assert.equal(h.ids['onboarding-modal'].classList.contains('open'), status === 'new');
    assert.deepEqual(h.alerts, []);
    assert.equal(h.toasts.length, status === 'unavailable' ? 1 : 0);
  }
});

test('重开载入已存设置，不回显密钥；仅同服务可以留空沿用', async () => {
  const h = harness(async url => reply({ settings: { provider: 'openai', llm_base_url: 'http://saved.test/v1', llm_model: 'saved-model', llm_api_key: '***' } }));
  await h.call('openOnboarding'); assert.equal(h.ids['ob-api-model'].value, 'saved-model'); assert.equal(h.ids['ob-api-key'].value, '');
  assert.equal(h.call('_obCanReuseKey', 'openai', 'http://saved.test/v1'), true);
  assert.equal(h.call('_obCanReuseKey', 'openai', 'http://new.test/v1'), false);
});

test('载入慢响应不覆盖刚填的模型或密钥', async () => {
  const gate = deferred(), h = harness(() => gate.promise), pending = h.call('openOnboarding');
  h.select('openai'); h.ids['ob-api-model'].value = '刚填'; h.ids['ob-api-key'].value = 'new-key';
  gate.resolve(reply({ settings: { provider: 'openai', llm_model: '旧值', llm_api_key: '***' } })); await pending;
  assert.equal(h.ids['ob-api-model'].value, '刚填'); assert.equal(h.ids['ob-api-key'].value, 'new-key');
});

test('模型列表使用同源代理；空列表和请求失败分别呈现，成功空列表清掉旧错误', async () => {
  let response = reply({ detail: '服务不可达' }, 503);
  const h = harness(async () => response);
  await h.call('obLoadOllamaModels'); assert.match(h.ids['ob-ollama-model'].innerHTML, /无法连接/);
  assert.match(h.ids['ob-ollama-config'].children[0].textContent, /读取失败/);
  response = reply({ status: 'ok', models: [] }); await h.call('obLoadOllamaModels');
  assert.match(h.ids['ob-ollama-model'].innerHTML, /未安装模型/);
  assert.equal(h.ids['ob-ollama-config'].children[0].textContent, '');
  assert.ok(h.requests.every(r => r.url.startsWith('/onboarding/models?url=')));
});

test('模型列表旧地址的迟到响应不能覆盖新地址', async () => {
  const gate = deferred(); let n = 0;
  const h = harness(async () => ++n === 1 ? gate.promise : reply({ status: 'ok', models: [{ name: '新地址模型', size: null }] }));
  const old = h.call('obLoadOllamaModels'); h.ids['ob-ollama-url'].value = 'http://new.test';
  await h.call('obLoadOllamaModels'); gate.resolve(reply({ status: 'ok', models: [{ name: '旧地址模型' }] })); await old;
  assert.match(h.ids['ob-ollama-model'].innerHTML, /新地址模型/); assert.doesNotMatch(h.ids['ob-ollama-model'].innerHTML, /旧地址/);
});

for (const [data, wording] of [[{ status: 'ok' }, /聊天推理尚未验证/], [{ status: 'ok', chat_path: { status: 'error', message: '推理失败' } }, /聊天请求未通过：推理失败/],
  [{ status: 'ok', chat_path: { status: 'ok' } }, /已收到短测试回复；科研回答正确性尚未验证/]]) {
  test('连接测试按真实证据呈现 ' + wording, async () => {
    const h = harness(async () => reply(data)); h.ids['ob-ollama-model'].value = 'draft-model';
    await h.call('obTestConnection');
    assert.match(h.ids['ob-connection-result'].textContent, wording);
    assert.equal(h.requests.length, 1); assert.equal(h.requests[0].url, '/api/llm/test');
    assert.equal(h.timers.size, 0); // 不顺手保存，也不留下超时计时器。
  });
}

test('测试中的来源切换和后续输入均撤销旧验证结果', async () => {
  const first = deferred(); let n = 0;
  const h = harness(async url => url === '/settings' ? reply({ settings: { provider: 'ollama' } }) : ++n === 1 ? first.promise : reply({ status: 'ok' }));
  await h.call('openOnboarding'); h.ids['ob-ollama-model'].value = 'draft';
  const pending = h.call('obTestConnection'); h.select('openai');
  first.resolve(reply({ status: 'ok', chat_path: { status: 'ok' } })); await pending;
  assert.match(h.ids['ob-connection-result'].textContent, /填写已改变/);
  h.select('ollama'); await h.call('obTestConnection');
  h.ids['ob-ollama-model'].fire('input'); assert.match(h.ids['ob-connection-result'].textContent, /填写已改变/);
});

test('迟到的旧连接测试不能覆盖较新的测试结果', async () => {
  const first = deferred(); let n = 0;
  const h = harness(async () => ++n === 1 ? first.promise : reply({ status: 'error', message: '新的失败' }));
  h.ids['ob-ollama-model'].value = 'draft'; const old = h.call('obTestConnection');
  await h.call('obTestConnection'); first.resolve(reply({ status: 'ok' })); await old;
  assert.match(h.ids['ob-connection-result'].textContent, /新的失败/);
});

test('连接请求超时保留填写并显示未知', async () => {
  const h = harness((url, options) => new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })))));
  h.ids['ob-ollama-model'].value = 'draft'; const pending = h.call('obTestConnection');
  for (const fn of h.timers.values()) fn(); await pending;
  assert.match(h.ids['ob-connection-result'].textContent, /状态未知：请求超时/);
  assert.equal(h.ids['ob-ollama-model'].value, 'draft'); assert.equal(h.timers.size, 0);
});
