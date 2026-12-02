import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const script = read('js/onboarding.js');
const welcome = read('welcome.html');
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const providers = ['minimax_code', 'claude_code', 'codex_cli'];
const labels = ['MiniMax Code', 'Claude Code', 'Codex CLI'];

function detection(installed, directory = '/test/bin') {
  return reply({ status: 'ok', agents: providers.map((provider, index) => ({
    provider, installed: installed.includes(provider),
    binary: installed.includes(provider) ? `${directory}/${provider}` : '',
    message: `检测 ${labels[index]}`,
    suggestion: installed.includes(provider) ? null : `请安装并登录 ${labels[index]}`,
  })).reverse() });
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function element(value = '') {
  const classes = new Set();
  const events = new Map();
  return {
    value, textContent: '', style: {}, dataset: {}, hidden: false,
    classList: {
      add: key => classes.add(key), remove: key => classes.delete(key),
      toggle: (key, on) => on ? classes.add(key) : classes.delete(key),
      contains: key => classes.has(key),
    },
    addEventListener: (name, handler) => events.set(name, handler),
    fire(name) { events.get(name)?.({ target: this }); },
  };
}

function harness(handler) {
  const ids = Object.fromEntries(['onboarding-modal', 'ob-inline-feedback', 'ob-cli-config', 'ob-cli-provider', 'ob-cli-model',
    'ob-cli-status-hint', 'ob-ollama-config', 'ob-openai-config', 'ob-api-key', 'ob-connection-result']
    .map(id => [id, element()]));
  ids['ob-inline-feedback'].hidden = true;
  const select = ids['ob-cli-provider'];
  select.value = 'minimax_code';
  select.options = providers.map((value, i) => ({ value, textContent: labels[i], label: labels[i] }));
  const radios = ['cli', 'ollama', 'openai'].map(element);
  radios[1].checked = true;
  const options = radios.map(radio => ({ ...element(), querySelector: () => radio }));
  const requests = [];
  const alerts = [];
  const context = vm.createContext({
    AbortController, setTimeout, clearTimeout, window: {}, alert: message => alerts.push(message),
    document: {
      readyState: 'loading', addEventListener() {}, getElementById: id => ids[id] || null,
      querySelector: query => query.includes(':checked') ? radios.find(r => r.checked) : null,
      querySelectorAll: query => query === 'input[name="llm-source"]' ? radios : query === '.llm-source-option' ? options : [],
    },
    fetch: async (url, init = {}) => {
      requests.push({ url, ...init });
      return handler(url, init);
    },
  });
  vm.runInContext(script, context);
  return {
    ids, select, requests, alerts, options,
    model: ids['ob-cli-model'], hint: ids['ob-cli-status-hint'], result: ids['ob-connection-result'],
    step: () => vm.runInContext('obCurrentStep', context),
    call: (name, ...args) => context[name](...args),
    source: () => radios.find(radio => radio.checked)?.value,
    choose(source) {
      radios.forEach(radio => { radio.checked = radio.value === source; });
      radios.find(radio => radio.checked).fire('change');
    },
  };
}

test('CLI 向导检测安装状态、测试空模型、保存并重开模型覆写', async () => {
  let saved = { provider: 'ollama' };
  const h = harness(async (url, init) => {
    switch (url) {
      case '/settings': return reply({ settings: saved });
      case '/api/cli-agents/status': return detection(providers);
      case '/api/llm/test': return reply({ status: 'ok', chat_path: { status: 'ok' } });
      case '/onboarding/configure':
        saved = JSON.parse(init.body);
        return reply({ status: 'ok', applied: 2, settings: saved });
      case '/onboarding/validate-config': return reply({ ok: true, issues: [] });
      default: assert.fail(`意外请求 ${url}`);
    }
  });

  await h.call('openOnboarding');
  assert.equal(h.source(), 'ollama');
  h.choose('cli');
  await h.call('obNextStep');
  assert.equal(h.step(), 2);
  assert.equal(h.requests[1].url, '/api/cli-agents/status');
  assert.equal(h.requests[1].method, undefined);
  assert.equal(h.ids['ob-cli-config'].style.display, 'block');
  assert.equal(h.ids['ob-ollama-config'].style.display, 'none');
  assert.equal(h.ids['ob-openai-config'].style.display, 'none');
  assert.equal(h.select.value, 'minimax_code');
  assert.match(h.hint.textContent, /已安装.*\/test\/bin\/minimax_code.*MiniMax Code/);
  assert.ok(h.select.options.every(option => option.label.includes('已安装')));

  h.ids['ob-api-key'].value = '另一个服务的 Key';
  await h.call('obTestConnection');
  assert.equal(h.requests[2].url, '/api/llm/test');
  assert.equal(h.requests[2].method, 'POST');
  assert.deepEqual(JSON.parse(h.requests[2].body), { provider: 'minimax_code', base_url: '', model: '', api_key: '' });
  assert.match(h.result.textContent, /已收到短测试回复/);
  assert.equal(await h.call('obSaveConfig'), true);
  assert.deepEqual(saved, { provider: 'minimax_code', llm_model: '' });

  h.model.value = '  MiniMax-M3.1  ';
  h.model.fire('input');
  assert.match(h.result.textContent, /填写已改变/);
  await h.call('obNextStep');
  assert.equal(h.step(), 3);
  assert.deepEqual(saved, { provider: 'minimax_code', llm_model: 'MiniMax-M3.1' });
  assert.deepEqual(h.requests.slice(-2).map(r => r.url), ['/onboarding/configure', '/onboarding/validate-config']);

  h.call('closeOnboarding');
  h.choose('openai');
  h.select.value = 'codex_cli';
  h.model.value = '';
  await h.call('openOnboarding');
  assert.equal(h.source(), 'cli');
  assert.equal(h.options[0].classList.contains('selected'), true);
  assert.equal(h.select.value, 'minimax_code');
  assert.equal(h.model.value, 'MiniMax-M3.1');
});

test('仅对尚无明确选择且未安装的 CLI 按优先级自动切换', async () => {
  let installed = ['codex_cli', 'claude_code'];
  const h = harness(async url => url === '/settings' ? reply({ settings: { provider: 'ollama' } }) : detection(installed));
  await h.call('openOnboarding');
  h.choose('cli');
  await h.call('obNextStep');
  assert.equal(h.select.value, 'claude_code');
  assert.match(h.select.options[0].label, /未安装/);

  installed = ['codex_cli', 'minimax_code'];
  await h.call('obLoadCliAgents');
  assert.equal(h.select.value, 'minimax_code');
  h.select.value = 'claude_code';
  h.select.fire('change');
  assert.match(h.hint.textContent, /未安装.*请安装并登录 Claude Code/);
  await h.call('obLoadCliAgents');
  assert.equal(h.select.value, 'claude_code');
});

test('迟到的 CLI 检测无法覆盖更新的安装状态和选择', async () => {
  const old = deferred();
  let checks = 0;
  const h = harness(async url => {
    if (url === '/settings') return reply({ settings: { provider: 'ollama' } });
    return ++checks === 1 ? old.promise : detection(['codex_cli'], '/new/bin');
  });
  await h.call('openOnboarding');
  h.choose('cli');
  const pending = h.call('obNextStep');
  assert.equal(h.step(), 2);
  await h.call('obLoadCliAgents');
  old.resolve(detection(['minimax_code'], '/old/bin'));
  await pending;
  assert.equal(h.step(), 2);
  assert.equal(h.select.value, 'codex_cli');
  assert.match(h.hint.textContent, /\/new\/bin\/codex_cli/);
  assert.match(h.select.options[0].label, /未安装/);
});

test('检测失败仍可保存，但空模型也必须出现在持久化回执中', async () => {
  let exactReceipt = false;
  const h = harness(async (url, init) => {
    if (url === '/api/cli-agents/status') return reply({}, 503);
    const body = JSON.parse(init.body);
    return reply({ status: 'ok', applied: 2, settings: exactReceipt ? body : { provider: body.provider } });
  });
  h.choose('cli');
  await h.call('obNextStep');
  assert.match(h.hint.textContent, /检测失败.*HTTP 503.*继续保存/);
  assert.equal(await h.call('obSaveConfig'), false);
  assert.deepEqual(h.alerts, []);
  assert.equal(h.ids['ob-inline-feedback'].hidden, false);
  assert.match(h.ids['ob-inline-feedback'].textContent, /不一致.*llm_model/);
  exactReceipt = true;
  assert.equal(await h.call('obSaveConfig'), true);
});

test('切换 CLI 或修改模型都会撤销测试，迟到结果无法覆盖新测试', async () => {
  const old = deferred();
  let checks = 0;
  const h = harness(async url => {
    if (url === '/settings') return reply({ settings: { provider: 'minimax_code' } });
    return ++checks === 1 ? old.promise : reply({ status: 'error', message: '新的测试失败' });
  });
  await h.call('openOnboarding');
  const pending = h.call('obTestConnection');
  h.select.value = 'claude_code';
  h.select.fire('change');
  assert.match(h.result.textContent, /填写已改变/);
  h.model.value = 'model';
  h.model.fire('input');
  await h.call('obTestConnection');
  old.resolve(reply({ status: 'ok', chat_path: { status: 'ok' } }));
  await pending;
  assert.deepEqual(JSON.parse(h.requests.at(-1).body), { provider: 'claude_code', base_url: '', model: 'model', api_key: '' });
  assert.match(h.result.textContent, /新的测试失败/);
});

test('CLI 表单的 ID 唯一且与主界面兼容，欢迎页保持同源导航', () => {
  const component = read('components/onboarding.html');
  const ids = html => [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
  const componentIds = ids(component);
  assert.equal(new Set(componentIds).size, componentIds.length);
  assert.deepEqual(componentIds.filter(id => ids(read('index.html')).includes(id)), []);
  for (const id of ['ob-cli-config', 'ob-cli-provider', 'ob-cli-model', 'ob-cli-status-hint']) {
    assert.ok(componentIds.includes(id), id);
  }
  assert.match(component, /name="llm-source" value="cli"/);
  assert.match(welcome, /免 Key \/ 灵活接入/);
  assert.match(welcome, /MiniMax Code \/ Claude Code \/ Codex/);
  assert.match(welcome, /fetch\('\/setup\/profile',/);
  assert.match(welcome, /window\.location\.href = '\/'/);
  assert.match(welcome, /fetch\('\/app\/quit'/);
  assert.doesNotMatch(welcome, /file:\/\//);
});

test('欢迎页发送所选身份，HTTP 错误只告警并继续进入主界面', async () => {
  const requests = [];
  const warnings = [];
  const location = { href: '/welcome' };
  const profile = element('industry_ml');
  const option = { ...element(), querySelector: () => profile };
  const context = vm.createContext({
    document: { querySelectorAll: () => [option], addEventListener() {} },
    window: { location }, clearInterval() {}, localStorage: { setItem() {} },
    console: { warn: message => warnings.push(message) },
    fetch: async (url, init) => { requests.push({ url, ...init }); return reply({}, 503); },
  });
  vm.runInContext(welcome.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  option.fire('click');
  await context.finishSetup();
  assert.equal(requests[0].url, '/setup/profile');
  assert.equal(requests[0].method, 'POST');
  assert.deepEqual(JSON.parse(requests[0].body), { profile: 'industry_ml' });
  assert.match(warnings[0], /保存使用身份失败.*HTTP 503/);
  assert.equal(location.href, '/');
});
