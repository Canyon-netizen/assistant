import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import './helpers/mini-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = file => readFileSync(new URL(file, import.meta.url), 'utf8');
const script = read('../js/im-bot-settings.js');
const api = '/api/im-bot';
const flush = () => new Promise(resolve => setImmediate(resolve));
const response = (data, ok = true) => ({ ok, json: async () => data });
const config = {
  channels: {
    feishu: { enabled: true, app_id: 'cli_test', app_secret: '***', verification_token: '***' },
    telegram: { enabled: true, push_human_gates: true, allowed_senders: ['42', 'team,ops'], bot_username: 'ResearchBot', bot_token: '***' },
    wecom: { enabled: false, bridge_token: '***' },
  },
};
const initial = {
  feishu: { state: 'stopped', active: false },
  telegram: { state: 'stopped', active: false },
  wecom: { state: 'webhook_only', guidance: '/api/im-bot/webhook/wecom' },
};

function harness(fetcher, { pushControls = false, watchVisibility = false } = {}) {
  const host = MiniDom.mkEl({ id: 'im-bot-settings-root' });
  host.isConnected = true;
  const panel = MiniDom.mkEl({ id: 'tab-im-bot' });
  const modal = MiniDom.mkEl({ id: 'settings-modal' });
  const { document, byId } = MiniDom.makeDocument([host, panel, ...(watchVisibility ? [modal] : [])]);
  if (watchVisibility) {
    modal.classList.add('open');
    panel.classList.add('active');
  }
  const calls = [];
  const listeners = {};
  const timers = new Map();
  const observers = new Set();
  let timerId = 0;
  const attributes = (node, values) => {
    for (const [name, value] of Object.entries(values)) node.setAttribute(name, value);
    return node;
  };
  const append = (parent, values, dataset = {}) =>
    parent.appendChild(attributes(MiniDom.mkEl({ dataset }), values));
  for (const name of ['state', 'hint', 'count']) {
    for (const [id, fields] of Object.entries({
      feishu: ['app_id', 'app_secret', 'verification_token'],
      telegram: ['bot_username', 'bot_token', 'webhook_secret'],
      wecom: ['bridge_token'],
    })) {
      let card = host.querySelector(`[data-channel="${id}"]`);
      if (!card) {
        card = append(host, { 'data-channel': id }, { channel: id });
        const form = append(card, { 'data-im-config': '' });
        if (pushControls) {
          fields.push('push_gpu_alerts');
          if (id !== 'wecom') fields.push('alert_chat_id');
        }
        for (const field of [...fields, 'enabled', 'push_human_gates', 'allowed_senders']) {
          append(form, { name: field }).closest = selector => selector === '[data-im-config]' ? form : null;
        }
        if (id !== 'wecom') {
          for (const action of pushControls ? ['start', 'stop', 'test-push'] : ['start', 'stop']) {
            const button = append(card, { 'data-im-action': action }, { imAction: action });
            button.closest = selector => selector === '[data-channel]' ? card : button;
          }
        }
      }
      if (name !== 'count' || id !== 'wecom') append(card, { [`data-im-${name}`]: '' });
    }
  }
  for (const action of ['save', 'refresh']) {
    const button = append(host, { 'data-im-action': action }, { imAction: action });
    button.closest = () => button;
  }
  for (const name of ['events', 'feedback', 'refresh-feedback', 'sim-feedback', 'result', 'reply-label', 'reply']) {
    append(host, { [`data-im-${name}`]: '' });
  }
  const form = append(host, { 'data-im-simulator': '' });
  form.closest = () => form;
  const simInputs = append(form, { 'data-im-sim-inputs': '' });
  append(simInputs, { 'data-im-send': '' });
  const preset = append(simInputs, { 'data-im-action': 'preset' }, { imAction: 'preset', command: '/approve demo_run' });
  preset.closest = () => preset;
  for (const [name, value] of Object.entries({ channel: 'feishu', sender_id: 'local-preview', text: '/status' })) {
    append(simInputs, { name }).value = value;
  }
  const queryHost = host.querySelector.bind(host);
  host.querySelector = selector => selector === '[data-im-simulator] [name="text"]'
    ? form.querySelector('[name="text"]') : queryHost(selector);
  host.closest = () => ({ closest: () => host });
  document.addEventListener = (type, fn) => { (listeners[type] ??= []).push(fn); };
  const window = {
    document, AbortController, queueMicrotask,
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe() { observers.add(this); }
      disconnect() { observers.delete(this); }
    },
    setTimeout(callback, delay) { const id = ++timerId; timers.set(id, { callback, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) {
      assert.equal(options.cache, 'no-store');
      calls.push({ url, ...options });
      return fetcher(url, options);
    },
  };
  window.window = window;
  vm.runInContext(script, ensureUtilInContext(window));
  const emit = (handlers, target, fields = {}) => handlers.forEach(handler => handler({ target, preventDefault() {}, ...fields }));
  return {
    ui: window.IMBotSettings, calls, host, form, byId,
    tab() { emit(listeners.click, { closest: selector => selector === '.settings-tabs [data-tab="im-bot"]' }); },
    leave(method) {
      if (method === 'tab') emit(listeners.click, {
        closest: selector => selector === '.settings-tabs [data-tab]' ? {dataset: {tab: 'llm'}} : null,
      });
      if (method === 'close') emit(listeners.click, {
        closest: selector => selector === '#settings-modal [onclick*="closeSettings("]',
      });
      if (method === 'escape') emit(listeners.keydown, modal, {key: 'Escape'});
      if (method === 'hidden') {
        panel.classList.remove('active');
        for (const observer of observers) observer.callback();
        panel.classList.add('active');
      }
    },
    search() {
      byId['tab-im-bot'].classList.add('active');
      emit(listeners.input, { id: 'settings-search' });
    },
    node(name) { return host.querySelector(`[data-im-${name}]`); },
    card(id) { return host.querySelector(`[data-channel="${id}"]`); },
    input(id, name) { return this.card(id).querySelector(`[name="${name}"]`); },
    action(name, id) {
      const target = name === 'preset'
        ? preset
        : (id ? this.card(id) : host).querySelector(`[data-im-action="${name}"]`);
      emit(host._evts.click, target);
    },
    edit(input, value) { input.value = value; emit(host._evts.input, input); },
    submit() { emit(host._evts.submit, form); },
    async tick() {
      const [id, timer] = [...timers].find(([, entry]) => entry.delay === 4000);
      timers.delete(id);
      await timer.callback();
    },
  };
}

const readResponse = (path, { state = initial, configuration = config, events = [] } = {}) => {
  if (path === '/config') return response(configuration);
  if (path === '/connectors/status') return response({ status: 'ok', connectors: state });
  if (path === '/events') return response({ events });
  assert.fail(`意外路径 ${path}`);
};

test('设置标签、可搜索面板和延迟脚本按要求装配，交付文件使用 LF', () => {
  const settings = read('../components/settings.html');
  const settingsCss = read('../css/settings.css');
  assert.match(settings, /data-tab="im-bot">IM 机器人<\/button>\s*<button class="tab" data-tab="shortcuts"/);
  assert.match(settings, /class="settings-pane tab-panel" id="tab-im-bot">\s*<div id="im-bot-settings-root">/);
  assert.match(settingsCss, /--focus-ring/);
  assert.match(read('../index.html'), /code-workbench\.js" defer><\/script>\s*<script src="\/static\/js\/im-bot-settings\.js" defer><\/script>/);
  for (const name of ['../components/settings.html', '../css/settings.css', '../index.html', '../js/im-bot-settings.js', './m13_im_bot_settings.test.mjs']) {
    assert.ok(!readFileSync(new URL(name, import.meta.url)).includes(0x0d), name);
  }
});

test('从设置页点击后并行读取三类数据，显示已配置密码和脱敏事件', async () => {
  const payload = '<img src=x onerror="alert(1)">';
  const h = harness(url => readResponse(url.slice(api.length), {
    events: [{ timestamp: 1234, channel: 'telegram', direction: 'inbound', status: payload }],
  }));
  assert.deepEqual(Object.keys(h.ui), ['load', 'mount', 'render']);
  assert.equal(h.calls.length, 0);
  h.tab();
  assert.deepEqual(h.calls.map(call => call.url), ['/config', '/connectors/status', '/events'].map(path => api + path));
  assert.ok(h.calls.every(call => call.signal === h.calls[0].signal));
  await flush();
  assert.match(h.host.innerHTML, /飞书免公网 IP 长连接/);
  assert.match(h.host.innerHTML, /禁止个人微信逆向 Hook/);
  assert.match(h.host.innerHTML, /type="password" name="bot_token"/);
  assert.match(h.host.innerHTML, /type="password" name="app_secret"/);
  assert.match(h.host.innerHTML, /type="password" name="bridge_token"/);
  const token = h.input('telegram', 'bot_token');
  assert.equal(token.value, '');
  assert.equal(token.placeholder, '已配置（留空保持不变）');
  assert.equal(h.input('telegram', 'bot_username').value, 'ResearchBot');
  assert.match(h.node('events').innerHTML, /Telegram[\s\S]*接收[\s\S]*&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
  assert.ok(!h.node('events').innerHTML.includes(payload));
});

test('搜索首次打开 IM 设置，旧请求响应无法覆盖较新的配置', async () => {
  const held = [];
  const h = harness(url => {
    if (held.length < 3) return new Promise(resolve => held.push({ url, resolve }));
    return readResponse(url.slice(api.length), { configuration: {
      channels: { ...config.channels, telegram: { ...config.channels.telegram, bot_username: 'NewBot' } },
    } });
  });
  h.search();
  await flush();
  assert.equal(h.calls.length, 3);
  await h.ui.load();
  assert.ok(h.calls.slice(0, 3).every(call => call.signal.aborted));
  assert.equal(h.input('telegram', 'bot_username').value, 'NewBot');
  for (const { url, resolve } of held) resolve(readResponse(url.slice(api.length)));
  await flush();
  assert.equal(h.input('telegram', 'bot_username').value, 'NewBot');
});

test('用设置搜索重算实际挂载的卡片，组合查询保持飞书命中', async () => {
  const h = harness(url => readResponse(url.slice(api.length)));
  const content = MiniDom.mkEl({ cls: 'settings-content' });
  const panel = h.byId['tab-im-bot'];
  panel.classList.add('tab-panel');
  const settings = read('../components/settings.html');
  const placeholder = settings.match(/id="im-bot-settings-root">\s*<p([^>]*)>([^<]+)/);
  assert.ok(placeholder);
  const makeUnit = (attributes, textContent) => {
    const { 'data-keywords': keywords, 'data-channel': channel } = MiniDom.attrsOf(attributes);
    const unit = MiniDom.mkEl({ dataset: { keywords, channel } });
    unit.textContent = textContent;
    return unit;
  };
  let units = [makeUnit(placeholder[1], placeholder[2])];
  panel.querySelectorAll = selector => selector.includes('.setting-row') ? units : [];
  content.appendChild(panel);
  content.querySelector = () => panel.classList.contains('active') ? panel : null;
  const { document } = MiniDom.makeDocument([content, panel]);
  const window = { document, console };
  window.window = window;
  vm.runInContext(read('../js/settings-search.js'), ensureUtilInContext(window));
  window.applySettingsSearch('IM 机器人 App Secret');
  assert.ok(panel.classList.contains('active'));
  assert.notEqual(panel.getAttribute('data-search-hidden'), 'true');
  assert.ok(!panel.style.display);
  assert.ok(units[0].classList.contains('search-hit'));
  await h.ui.load();
  units = [...h.host.innerHTML.matchAll(/<section([^>]*data-channel="[^"]+"[^>]*)>([\s\S]*?)<\/section>/g)]
    .map(([, attributes, text]) => makeUnit(attributes, text.replace(/<[^>]+>/g, ' ')));
  window.applySettingsSearch('IM 机器人 App Secret');
  assert.ok(panel.classList.contains('active'));
  assert.notEqual(panel.getAttribute('data-search-hidden'), 'true');
  assert.ok(!panel.style.display);
  assert.deepEqual(units.filter(unit => unit.classList.contains('search-hit')).map(unit => unit.dataset.channel), ['feishu']);
});

test('保存时保留空白或掩码密钥，刷新不重置草稿，在途写入防双提交', async () => {
  let finish;
  const h = harness((url, options) => options.method === 'PUT'
    ? new Promise(resolve => { finish = resolve; })
    : readResponse(url.slice(api.length)));
  await h.ui.load();
  assert.match(h.host.innerHTML, /<textarea name="allowed_senders"[^>]*placeholder="每行一个发送者 ID"/);
  assert.equal(h.input('telegram', 'allowed_senders').value, '42\nteam,ops');
  h.edit(h.input('telegram', 'bot_username'), 'DraftBot');
  h.edit(h.input('telegram', 'allowed_senders'), ' 42\r\n team,ops\n\n研究，运维 ');
  h.edit(h.input('telegram', 'bot_token'), '***');
  h.edit(h.input('feishu', 'app_secret'), 'replacement');
  h.action('refresh');
  await flush();
  assert.equal(h.input('telegram', 'bot_username').value, 'DraftBot');
  h.action('save');
  h.action('save');
  const writes = h.calls.filter(call => call.method === 'PUT');
  assert.equal(writes.length, 1);
  const { channels } = JSON.parse(writes[0].body);
  assert.deepEqual(channels.telegram, {
    enabled: true, push_human_gates: true, allowed_senders: ['42', 'team,ops', '研究，运维'], bot_username: 'DraftBot',
  });
  assert.equal(channels.feishu.app_secret, 'replacement');
  assert.ok(!Object.hasOwn(channels.wecom, 'bridge_token'));
  finish(response(config));
  await flush();
  assert.equal(h.node('feedback').textContent, 'IM 配置已保存。');
  assert.equal(h.input('feishu', 'app_secret').value, '');
});

test('处理启动、停止、SDK 缺失和自动状态更新，并展示模拟回复脚注', async () => {
  let state = initial;
  let events = [];
  const injection = '<svg onload=alert(1)>';
  const footer = 'ResearchAssistant · Ollama · qwen3';
  const h = harness((url, options) => {
    const path = url.slice(api.length);
    if (path === '/connectors/telegram/start') {
      state = { ...state, telegram: { state: 'running', active: true } };
      return response({ connector: state.telegram });
    }
    if (path === '/connectors/telegram/stop') {
      state = { ...state, telegram: initial.telegram };
      return response({ connector: state.telegram });
    }
    if (path === '/connectors/feishu/start') {
      state = { ...state, feishu: { state: 'sdk_missing', active: false, last_error: 'pip install lark-oapi' } };
      return response({ connector: state.feishu });
    }
    if (path === '/test-command') {
      assert.deepEqual(JSON.parse(options.body), { channel: 'feishu', sender_id: 'local-preview', text: '/approve demo_run' });
      events = [{ channel: 'feishu', direction: 'outbound', status: 'preview', simulated: true }];
      return response({ text: injection, footer });
    }
    return readResponse(path, { state, events });
  });
  await h.ui.load();
  assert.match(h.node('events').innerHTML, /暂无 IM 事件/);
  h.action('start', 'telegram');
  await flush();
  assert.equal(h.card('telegram').querySelector('[data-im-state]').textContent, '运行中');
  assert.equal(h.card('telegram').querySelector('[data-im-action="start"]').disabled, true);
  h.action('stop', 'telegram');
  await flush();
  assert.equal(h.card('telegram').querySelector('[data-im-state]').textContent, '已停止');
  h.action('start', 'feishu');
  await flush();
  assert.equal(h.card('feishu').querySelector('[data-im-state]').textContent, '缺少 SDK');
  assert.equal(h.card('feishu').querySelector('[data-im-hint]').textContent, 'pip install lark-oapi');
  h.action('preset');
  h.submit();
  await flush();
  assert.equal(h.node('reply').textContent, `${injection}\n\n${footer}`);
  assert.equal(h.node('reply-label').textContent, 'feishu · /approve demo_run');
  assert.equal(h.node('reply').innerHTML, '');
  assert.match(h.node('events').innerHTML, /回复 · 模拟[\s\S]*preview/);
  state = { ...state, telegram: { state: 'error', last_error: injection } };
  await h.tick();
  assert.equal(h.card('telegram').querySelector('[data-im-state]').textContent, '连接异常');
  assert.equal(h.card('telegram').querySelector('[data-im-hint]').textContent, injection);
});

test('模拟请求在途时锁住整组输入，返回后始终标注原提交频道和指令', async () => {
  let reply;
  const h = harness((url, options) => url === api + '/test-command'
    ? new Promise(resolve => { reply = resolve; })
    : readResponse(url.slice(api.length)));
  await h.ui.load();
  const fields = h.host.innerHTML.match(/<fieldset data-im-sim-inputs>([\s\S]*?)<\/fieldset>/)?.[1];
  assert.ok(fields);
  for (const marker of ['name="channel"', 'name="sender_id"', 'name="text"', 'data-im-action="preset"', 'data-im-send']) {
    assert.ok(fields.includes(marker), marker);
  }

  const channel = h.form.querySelector('[name="channel"]');
  const sender = h.form.querySelector('[name="sender_id"]');
  const command = h.form.querySelector('[name="text"]');
  channel.value = 'wecom';
  sender.value = 'sender,ops';
  command.value = '/ask  <b>原指令</b>\n下一行';
  const submitted = { channel: channel.value, sender_id: sender.value, text: command.value };
  h.submit();
  assert.equal(h.node('sim-inputs').disabled, true);
  assert.equal(h.node('result').hidden, true);
  h.action('preset');
  assert.equal(command.value, submitted.text);
  h.submit();
  const posts = h.calls.filter(call => call.url === api + '/test-command');
  assert.equal(posts.length, 1);
  assert.deepEqual(JSON.parse(posts[0].body), submitted);
  reply(response({ text: '回复', footer: 'ResearchAssistant · Ollama · qwen3' }));
  await flush();
  assert.equal(h.node('sim-inputs').disabled, false);
  assert.equal(h.node('result').hidden, false);
  h.action('preset');
  channel.value = 'telegram';
  assert.equal(command.value, '/approve demo_run');
  assert.equal(h.node('reply-label').textContent, `wecom · ${submitted.text}`);
  assert.equal(h.node('reply-label').innerHTML, '');
});

test('GPU 推送设置可读写，测试按钮锁定在途请求并显示送达或诊断', async () => {
  let finish;
  const saved = {
    channels: {
      ...config.channels,
      feishu: { ...config.channels.feishu, push_gpu_alerts: false, alert_chat_id: 'oc_saved' },
      telegram: { ...config.channels.telegram, alert_chat_id: '-100200' },
    },
  };
  const h = harness((url, options) => {
    const path = url.slice(api.length);
    if (path === '/push-test') return new Promise(resolve => { finish = resolve; });
    if (options.method === 'PUT') return response(JSON.parse(options.body));
    return readResponse(path, { configuration: saved });
  }, { pushControls: true });
  await h.ui.load();
  assert.match(h.host.innerHTML, /name="push_gpu_alerts"/);
  assert.match(h.host.innerHTML, /name="alert_chat_id"/);
  assert.match(h.host.innerHTML, /📤 发送测试推送/);
  assert.match(h.host.innerHTML, /im\.message\.receive_v1.*\s*→ 开通 <code>im:message:send_as_bot/);
  assert.match(h.host.innerHTML, /data-command="\/gpu"/);
  assert.equal(h.input('feishu', 'push_gpu_alerts').checked, false);
  assert.equal(h.input('telegram', 'push_gpu_alerts').checked, true);
  assert.equal(h.input('feishu', 'alert_chat_id').value, 'oc_saved');
  assert.equal(h.input('telegram', 'alert_chat_id').value, '-100200');

  h.input('feishu', 'push_gpu_alerts').checked = true;
  h.edit(h.input('feishu', 'alert_chat_id'), ' ou_new ');
  h.action('test-push', 'feishu');
  assert.match(h.node('feedback').textContent, /先保存/);
  assert.ok(h.calls.every(call => call.url !== api + '/push-test'));
  h.action('save');
  await flush();
  const write = h.calls.find(call => call.method === 'PUT');
  const { channels } = JSON.parse(write.body);
  assert.equal(channels.feishu.push_gpu_alerts, true);
  assert.equal(channels.feishu.alert_chat_id, 'ou_new');
  assert.equal(channels.telegram.alert_chat_id, '-100200');
  assert.ok(!Object.hasOwn(channels.wecom, 'alert_chat_id'));

  h.action('test-push', 'feishu');
  h.action('test-push', 'telegram');
  const pushes = () => h.calls.filter(call => call.url === api + '/push-test');
  assert.equal(pushes().length, 1);
  assert.equal(pushes()[0].method, 'POST');
  assert.deepEqual(JSON.parse(pushes()[0].body), { channel: 'feishu' });
  assert.equal(h.card('telegram').querySelector('[data-im-action="test-push"]').disabled, true);
  finish(response({ status: 'ok', sent: 2, failed: 0 }));
  await flush();
  assert.match(h.node('feedback').textContent, /已送达 2 个/);
  assert.equal(h.card('telegram').querySelector('[data-im-action="test-push"]').disabled, false);

  h.action('test-push', 'telegram');
  assert.deepEqual(JSON.parse(pushes()[1].body), { channel: 'telegram' });
  finish(response({ status: 'failed', sent: 0, failed: 1, detail: '请填写有效的 Telegram 会话 ID。' }));
  await flush();
  assert.equal(h.node('feedback').textContent, '请填写有效的 Telegram 会话 ID。');
});

for (const method of ['tab', 'close', 'escape', 'hidden']) {
  test(`离开 IM 设置（${method}）会取消等待且迟到回执不能覆盖新请求`, async () => {
    const pending = [];
    const h = harness(url => {
      if (url === api + '/push-test') return new Promise(resolve => pending.push(resolve));
      return readResponse(url.slice(api.length));
    }, {pushControls: true, watchVisibility: true});
    await h.ui.load();
    const lastPush = () => h.calls.filter(call => call.url === api + '/push-test').at(-1);
    const button = h.card('feishu').querySelector('[data-im-action="test-push"]');

    h.action('test-push', 'feishu');
    const first = lastPush();
    assert.ok(button.disabled && !first.signal.aborted);
    h.leave(method);
    assert.ok(first.signal.aborted && !button.disabled);
    assert.equal(h.node('feedback').textContent, '已停止等待测试推送回执（如请求已发出无法撤回，请以手机实收为准）');

    h.action('test-push', 'feishu');
    pending[0](response({status: 'ok', sent: 12}));
    await flush();
    assert.ok(button.disabled && !lastPush().signal.aborted);
    assert.equal(h.node('feedback').textContent, '处理中…');
    pending[1](response({status: 'ok', sent: 1}));
    await flush();
    assert.match(h.node('feedback').textContent, /已送达 1 个接收人/);
    assert.equal(button.disabled, false);
  });
}
