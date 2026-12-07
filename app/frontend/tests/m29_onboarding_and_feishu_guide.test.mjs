import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const component = read('components/onboarding.html');
const qrApi = '/api/im-bot/feishu/qr-setup';
const qrImage = 'data:image/svg+xml;base64,PHN2Zy8+';
const officialLink = 'https://open.feishu.cn/page/device?user_code=ABCD';
const startReply = {
  status: 'pending', session_id: 'scan-1', interval: 3, user_code: 'ABCD',
  qr_svg_data_uri: qrImage, verification_uri_complete: officialLink,
};
const completed = {
  status: 'completed', app_id: 'cli_created', open_id: 'ou_researcher',
  whitelist_added: true, connector: {state: 'running'},
};
const reply = (data, ok = true) => ({ok, status: ok ? 200 : 404, json: async () => data});
const settle = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve;
  const promise = new Promise(next => { resolve = next; });
  return {promise, resolve};
};

const baseQuery = Element.prototype.querySelectorAll;
const baseSetAttribute = Element.prototype.setAttribute;
Element.prototype.setAttribute = function (name, value) {
  if (['hidden', 'disabled', 'open'].includes(name)) this[name] = true;
  else baseSetAttribute.call(this, name, value);
};
Object.defineProperty(Element.prototype, 'classList', {
  get() {
    const contains = name => this.className.split(/\s+/).includes(name);
    const add = (...names) => { this.className = [...new Set([...this.className.split(/\s+/).filter(Boolean), ...names])].join(' '); };
    const remove = (...names) => { this.className = this.className.split(/\s+/).filter(name => !names.includes(name)).join(' '); };
    return {contains, add, remove, toggle: (name, active = !contains(name)) => (active ? add : remove)(name)};
  },
  set() {},
});
Element.prototype.querySelectorAll = function (selector) {
  if (selector === 'input[name="llm-source"]' || selector === 'input[name="llm-source"]:checked') {
    return walk(this).filter(node => node.tag === 'input' && node.name === 'llm-source'
      && (!selector.endsWith(':checked') || node.checked));
  }
  const step = selector.match(/^\.ob-step\[data-ob-step="([1-4])"\]$/)?.[1];
  if (step) return baseQuery.call(this, '.ob-step').filter(node => node.dataset.obStep === step);
  if (selector.startsWith('.settings-tabs [data-tab=')) {
    const tab = selector.match(/"([^"]+)"/)[1];
    return baseQuery.call(this, '.settings-tabs').flatMap(node => baseQuery.call(node, '[data-tab]'))
      .filter(node => node.dataset.tab === tab);
  }
  return baseQuery.call(this, selector);
};
Element.prototype.removeAttribute = function (name) {
  if (['hidden', 'disabled', 'open'].includes(name)) this[name] = false;
  else delete this[name];
};
Element.prototype.toggleAttribute = function (name, enabled) {
  if (enabled) this[name] = true;
  else this.removeAttribute(name);
};
Element.prototype.focus = function () {};
Element.prototype.click = function () { return this.emit('click'); };

function makePage(markup, routes = {}) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body>' + markup + '</body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  document.readyState = 'loading';
  const requests = [], timers = new Map(), copied = [];
  let nextTimer = 0, reloads = 0;
  const context = ensureUtilInContext(vm.createContext({
    document, console, URL, AbortController,
    navigator: {userAgent: 'Macintosh', clipboard: {writeText: async value => copied.push(value)}},
    location: {reload: () => reloads++},
    addEventListener() {},
    setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, {fn, delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    async fetch(url, options = {}) {
      requests.push({url, ...options});
      const route = routes[url];
      return typeof route === 'function' ? route(options) : reply(route ?? {}, url in routes);
    },
  }));
  context.window = context;
  return {
    document, context, el: document.getElementById, requests, timers, copied, reloads: () => reloads,
    load(name) { vm.runInContext(read('js/' + name + '.js'), context, {filename: name + '.js'}); },
    async click(node) {
      assert.ok(node, '按钮应存在');
      if (node.onclick && !node.disabled) {
        // 执行真实标记的内联处理器，不在测试中复制交互接线。
        await vm.runInContext('(function () {return ' + node.onclick + ';})', context).call(node);
      }
      await node.emit('click');
      await settle();
    },
    async runTimer(delay) {
      const timersWithDelay = [...timers].filter(([, timer]) => timer.delay === delay);
      assert.equal(timersWithDelay.length, 1, '应只登记一次该间隔的轮询');
      const [id, timer] = timersWithDelay[0];
      timers.delete(id);
      const result = timer.fn();
      await settle();
      return {result};
    },
  };
}

function wizard(overrides) {
  const h = makePage(component, {
    '/settings': {settings: {
      provider: 'openai', llm_base_url: 'https://api.openai.com/v1', llm_model: 'saved', llm_api_key: '***',
    }},
    '/api/papers?limit=1': {total: 17},
    '/api/im-bot/config': {channels: {feishu: {}}},
    '/api/im-bot/connectors/status': {connectors: {feishu: {state: 'stopped'}}},
    [qrApi + '/start']: startReply,
    [qrApi + '/cancel']: {status: 'cancelled'},
    '/onboarding/complete': {status: 'ok', setup_status: 'completed'},
    ...overrides,
  });
  h.load('settings');
  h.load('onboarding');
  return {
    ...h,
    step: number => h.click(h.document.querySelectorAll('.ob-step-dot')[number - 1]),
    startQr: () => h.click(h.el('ob-feishu-qr-start')),
    status: () => h.el('ob-feishu-status').textContent,
    findButton: label => h.document.querySelectorAll('button').find(node => node.textContent === label),
  };
}

test('今天页头打开使用指南，指南可启动首次配置和 IM 机器人设置', async () => {
  const h = makePage(`<div id="research-home"></div><div id="onboarding-modal"></div>
    <div class="settings-tabs"><button data-tab="im-bot">IM 机器人</button></div>`);
  const calls = [];
  Object.assign(h.context, {
    Chat: {setActivity() {}},
    openOnboarding: () => calls.push('onboarding'),
    openSettings: () => calls.push('settings'),
  });
  h.document.querySelector('.settings-tabs [data-tab="im-bot"]').addEventListener('click', () => calls.push('im-bot'));
  h.load('research-shell');
  h.load('quick-guide');
  await h.document.emit('DOMContentLoaded');
  await h.context.ResearchShell.refresh();
  const actions = h.el('research-home').querySelector('.shell-head-actions').querySelectorAll('[data-home-action]');
  const homeButton = name => actions.find(node => node.dataset.homeAction === name);
  assert.equal(homeButton('onboarding'), undefined);
  assert.equal(homeButton('quick-guide').textContent, '使用指南');
  await h.click(homeButton('quick-guide'));
  assert.equal(h.context.QuickGuide.isOpen(), true);
  const buttons = () => h.el('ra-guide-panel-0').querySelector('.ra-guide-task-card').querySelectorAll('button');
  assert.deepEqual(buttons().map(node => node.textContent),
    ['运行首次配置向导', '打开模型设置', '文件索引', '飞书扫码一键配置']);
  await h.click(buttons()[0]);
  assert.equal(h.context.QuickGuide.isOpen(), false);
  assert.deepEqual(calls, ['onboarding']);
  h.el('onboarding-modal').remove();
  await h.click(homeButton('quick-guide'));
  await h.click(buttons()[0]);
  assert.match(h.el('shell-toast').textContent, /打开模型设置/);
  assert.deepEqual(calls, ['onboarding']);
  await h.click(homeButton('quick-guide'));
  await h.click(buttons()[3]);
  assert.equal(h.context.QuickGuide.isOpen(), false);
  assert.deepEqual(calls, ['onboarding', 'settings', 'im-bot']);
});

test('主题语义色、关闭按钮、四步导航、五个兼容预设及扫码卡片挂载在向导内', () => {
  const h = wizard();
  assert.doesNotMatch(component, /#(?:1a1f26|0f1419|232830)/i);
  assert.match(component, /background: var\(--bg-surface, var\(--bg-elevated, #ffffff\)\)/);
  assert.match(component, /width: 620px;\s+max-width: calc\(100vw - 32px\)/);
  const close = h.document.querySelector('.ob-close');
  assert.equal(close['aria-label'], '关闭配置向导');
  assert.equal(close.onclick, 'closeOnboarding()');
  const tabs = h.document.querySelectorAll('.ob-step-dot');
  assert.deepEqual(tabs.map(node => node.textContent), [
    '1 · 选择模型', '2 · 验证连接', '3 · 导入论文', '4 · 飞书互联与完成',
  ]);
  assert.deepEqual(tabs.map(node => node.onclick), [1, 2, 3, 4].map(step => `obGoToStep(${step})`));
  assert.deepEqual(h.el('ob-api-presets').querySelectorAll('button').map(node => node.textContent),
    ['OpenAI', 'DeepSeek', 'MiniMax', 'Gemini', 'OpenRouter']);
  const finish = h.document.querySelectorAll('.ob-step')[3];
  for (const id of ['ob-finish-text', 'ob-suggest-questions', 'ob-feishu-card']) assert.ok(finish.querySelector('#' + id));
  assert.equal(h.el('ob-feishu-qr-img').width, '160');
  assert.equal(h.el('ob-feishu-qr-img').height, '160');
  for (const file of ['components/onboarding.html', 'js/onboarding.js', 'js/research-shell.js',
    'js/quick-guide.js', 'js/im-bot-settings.js', 'css/research-shell.css']) assert.ok(!read(file).includes('\r'), file);
});

test('模型预设复用设置的推荐值，撤销连接验证并隔离跨来源密钥', async () => {
  const h = wizard({
    '/api/llm/presets': {status: 'ok', presets: [
      {id: 'deepseek', provider: 'openai', base_url: 'https://api.deepseek.com', model: '推荐测试模型'},
    ]},
  });
  await h.context.openOnboarding();
  await h.step(2);
  assert.equal(h.document.querySelectorAll('.ob-step-dot')[1]['aria-current'], 'step');
  const key = h.el('ob-api-key');
  const url = h.el('ob-api-url');
  h.el('ob-connection-result').textContent = '已验证旧连接';
  key.value = 'openai-draft';
  await key.emit('input');
  await h.click(h.findButton('DeepSeek'));
  assert.equal(url.value, 'https://api.deepseek.com');
  assert.equal(h.el('ob-api-model').value, '推荐测试模型');
  assert.equal(key.value, '');
  assert.equal(key.placeholder, '填写 API Key');
  assert.match(h.el('ob-connection-result').textContent, /请重新测试/);
  key.value = 'deepseek-draft';
  await key.emit('input');
  await h.click(h.findButton('DeepSeek'));
  assert.equal(key.value, 'deepseek-draft');
  url.value = 'https://api.openai.com/v1';
  await url.emit('input');
  assert.equal(key.value, '');
  assert.equal(key.placeholder, '已保存；同一服务留空沿用');
  await h.step(3);
  assert.equal(h.el('ob-library-summary').hidden, false);
  assert.match(h.el('ob-library-summary').textContent, /已有 17 篇论文/);
});

test('完成页读取已配置的飞书长连接，关闭向导不改写首次配置状态', async () => {
  const h = wizard({
    '/api/im-bot/config': {channels: {feishu: {app_id: 'cli_existing'}}},
    '/api/im-bot/connectors/status': {connectors: {feishu: {state: 'running'}}},
  });
  await h.context.openOnboarding();
  await h.step(4);
  assert.match(h.el('ob-finish-text').textContent, /模型可用性请以连接测试为准/);
  assert.equal(h.status(), '✅ 已连接飞书机器人（App ID: cli_existing）');
  assert.equal(h.el('ob-feishu-status').dataset.state, 'success');
  assert.equal(h.el('ob-feishu-qr-start').textContent, '重新扫码更换');
  assert.ok(h.el('ob-feishu-qr-start').classList.contains('ob-btn-secondary'));
  await h.click(h.document.querySelector('.ob-close'));
  assert.equal(h.el('onboarding-modal').className.includes('open'), false);
  assert.equal(h.requests.some(request => request.url === '/onboarding/complete'), false);
});

test('直跳连接页后载入已保存的 Codex 配置，显示 ChatGPT 账号登录路径', async () => {
  const savedConfig = deferred();
  const h = wizard({
    '/settings': () => savedConfig.promise,
    '/onboarding/models?url=http%3A%2F%2Flocalhost%3A11434': {status: 'ok', models: []},
    '/api/cli-agents/status': {status: 'ok', agents: [{provider: 'codex_cli', installed: true}]},
  });
  const opening = h.context.openOnboarding();
  await h.step(2);
  savedConfig.resolve(reply({settings: {provider: 'codex_cli'}}));
  await opening;
  await settle();
  assert.equal(h.el('ob-cli-config').style.display, 'block');
  assert.equal(h.el('ob-cli-provider').value, 'codex_cli');
  assert.equal(h.el('ob-codex-account-hint').hidden, false);
  assert.match(h.el('ob-codex-account-hint').textContent, /ChatGPT.*OpenAI 账号登录/);
  assert.match(h.el('ob-cli-status-hint').textContent, /已安装/);
});

test('旧后端没有飞书路由时，完成页和完成按钮仍可用', async () => {
  const unavailable = () => reply({}, false);
  const h = wizard({
    '/api/im-bot/config': unavailable, '/api/im-bot/connectors/status': unavailable,
  });
  await h.context.openOnboarding();
  await h.step(4);
  assert.equal(h.status(), '');
  await h.click(h.findButton('完成'));
  assert.equal(h.reloads(), 1);
});

test('扫飞书二维码、复制官方链接，按服务端间隔等待并展示授权摘要', async () => {
  let polls = 0;
  const h = wizard({[qrApi + '/poll/scan-1']: () => reply(++polls === 1
    ? {status: 'pending', interval: 7, message: '等待确认'}
    : completed)});
  await h.context.openOnboarding();
  await h.step(4);
  assert.equal(h.el('ob-feishu-qr-start').textContent, '📱 扫码一键配置飞书机器人');
  await h.startQr();
  const start = h.requests.find(request => request.url === qrApi + '/start');
  assert.equal(start.method, 'POST');
  assert.deepEqual(JSON.parse(start.body), {brand: 'feishu', auto_start: true});
  assert.equal(h.el('ob-feishu-qr-panel').hidden, false);
  assert.equal(h.el('ob-feishu-qr-img').src, qrImage);
  assert.equal(h.el('ob-feishu-qr-code').textContent, 'ABCD');
  assert.equal(h.el('ob-feishu-qr-link').href, officialLink);
  await h.click(h.findButton('复制链接'));
  assert.deepEqual(h.copied, [officialLink]);

  await h.runTimer(3000);
  assert.match(h.status(), /等待确认/);
  await h.runTimer(7000);
  assert.match(h.status(), /App ID: cli_created.*Open ID: ou_researcher（已加入白名单）.*长连接：运行中/);
  assert.equal(h.el('ob-feishu-status').dataset.state, 'success');
  assert.equal(h.el('ob-feishu-qr-panel').hidden, true);
  assert.equal(h.el('ob-feishu-qr-img').src, undefined);
  assert.equal(h.el('ob-feishu-qr-link').href, undefined);
  assert.equal(h.timers.size, 0);
});

for (const [label, end] of [
  ['跳离第 4 步', h => h.step(3)],
  ['关闭向导', h => h.click(h.document.querySelector('.ob-close'))],
  ['取消扫码', h => h.click(h.findButton('取消扫码'))],
  ['按 Escape', h => h.document.emit('keydown', {key: 'Escape'})],
  ['隐藏页面', h => { h.document.hidden = true; return h.document.emit('visibilitychange'); }],
  ['点击完成', h => h.click(h.findButton('完成'))],
]) {
  test(label + '立即中止在途轮询并丢弃迟到完成回包', async () => {
    const response = deferred();
    const outcome = deferred();
    const h = wizard({
      [qrApi + '/poll/scan-1']: () => response.promise,
      '/onboarding/complete': () => outcome.promise,
    });
    await h.context.openOnboarding();
    await h.step(4);
    await h.startQr();
    const {result: poll} = await h.runTimer(3000);
    const request = h.requests.find(item => item.url === qrApi + '/poll/scan-1');
    assert.equal(request.signal.aborted, false);
    const ending = end(h);
    await settle();
    assert.equal(request.signal.aborted, true);
    assert.equal(h.timers.size, 0);
    outcome.resolve(reply({status: 'ok', setup_status: 'completed'}));
    await ending;
    assert.equal(h.el('ob-feishu-qr-panel').hidden, true);
    assert.equal(h.el('ob-feishu-qr-link').href, undefined);
    response.resolve(reply(completed));
    await poll;
    assert.doesNotMatch(h.status(), /cli_created|ou_researcher/);
    assert.equal(h.timers.size, 0);
    const cancel = h.requests.find(item => item.url === qrApi + '/cancel');
    if (label === '取消扫码') {
      assert.equal(cancel.method, 'POST');
      assert.deepEqual(JSON.parse(cancel.body), {session_id: 'scan-1'});
    } else {
      assert.equal(cancel, undefined);
    }
    assert.equal(h.reloads(), label === '点击完成' ? 1 : 0);
  });
}

test('离开第 4 步清除等待中的定时器，晚到的二维码也不会显示', async () => {
  const nextStart = deferred();
  let starts = 0;
  const h = wizard({[qrApi + '/start']: () => ++starts === 1 ? reply(startReply) : nextStart.promise});
  await h.context.openOnboarding();
  await h.step(4);
  await h.startQr();
  assert.equal(h.timers.size, 1);
  await h.step(3);
  assert.equal(h.timers.size, 0);
  await h.step(4);

  const start = h.startQr();
  await settle();
  const request = h.requests.filter(item => item.url === qrApi + '/start').at(-1);
  await h.step(3);
  assert.equal(request.signal.aborted, true);
  nextStart.resolve(reply(startReply));
  await start;
  assert.equal(h.el('ob-feishu-qr-panel').hidden, true);
  assert.equal(h.timers.size, 0);
});

for (const payload of [
  {verification_uri_complete: 'https://open.feishu.cn.evil.example/authorize'},
  {verification_uri_complete: 'http://open.feishu.cn/authorize'},
  {qr_svg_data_uri: 'data:text/html;base64,PGgxPg=='},
]) {
  test('拒绝非官方 HTTPS 授权链接或非 SVG 二维码', async () => {
    const h = wizard({[qrApi + '/start']: {...startReply, ...payload}});
    await h.context.openOnboarding();
    await h.step(4);
    await h.startQr();
    assert.match(h.status(), /链接或二维码无效/);
    assert.equal(h.el('ob-feishu-qr-panel').hidden, true);
    assert.equal(h.el('ob-feishu-qr-img').src, undefined);
    assert.equal(h.el('ob-feishu-qr-link').href, undefined);
    assert.equal(h.timers.size, 0);
  });
}
