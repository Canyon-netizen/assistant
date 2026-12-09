import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import './helpers/mini-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const script = readFileSync(new URL('../js/im-bot-settings.js', import.meta.url), 'utf8');
const api = '/api/im-bot';
const flush = () => new Promise(resolve => setImmediate(resolve));
const response = (data, ok = true) => ({ ok, json: async () => data });
const stopped = { supported: true, installed: false, running: false };
const running = { supported: true, installed: true, running: true };
const payload = '<img src=x onerror="alert(1)">';

// 用生产模板构建 MiniDom 子树，验证控件属性、作用范围和事件委托。
function mountMarkup(host) {
  Object.defineProperty(host, 'innerHTML', {
    set(html) {
      host.children.length = 0;
      const stack = [host];
      for (const [, closing, tag, attributes] of html.matchAll(/<(\/?)([\w-]+)([^>]*)>/g)) {
        if (closing) {
          stack.pop();
          continue;
        }
        const attrs = MiniDom.attrsOf(attributes);
        for (const [, name] of attributes.replace(/="[^"]*"/g, '=""')
          .matchAll(/\s(data-[\w-]+|checked|disabled|hidden)(?=\s|$)/g)) {
          attrs[name] = '';
        }
        const datasets = Object.entries(attrs).filter(([name]) => name.startsWith('data-'));
        const dataset = Object.fromEntries(datasets.map(([name, value]) => [
          name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()), value,
        ]));
        const node = MiniDom.mkEl({ attrs, dataset, cls: attrs.class });
        for (const name of ['checked', 'disabled', 'hidden']) node[name] = node.hasAttribute(name);
        node.toggleAttribute = (name, present) => present ? node.setAttribute(name, '') : node.removeAttribute(name);
        const parent = stack.at(-1);
        node.closest = selector => MiniDom.matches(node, selector) ? node : parent.closest(selector);
        parent.appendChild(node);
        if (tag !== 'input' && tag !== 'img') stack.push(node);
      }
    },
  });
}

function harness({ service, onPost } = {}) {
  const host = MiniDom.mkEl({ id: 'im-bot-settings-root' });
  host.isConnected = true;
  mountMarkup(host);
  const { document } = MiniDom.makeDocument([host]);
  const calls = [];
  const state = {
    service,
    config: { channels: { feishu: { app_id: 'cli_test' } } },
    connectors: { feishu: { state: 'running' } },
    events: [],
  };
  const window = {
    document, AbortController,
    setTimeout() { return 1; },
    clearTimeout() {},
    fetch(url, options) {
      calls.push({ url, method: options.method, body: options.body });
      const path = url.slice(api.length);
      if (options.method === 'PUT' && path === '/config') {
        state.config = JSON.parse(options.body);
        return response(state.config);
      }
      if (options.method === 'POST' && onPost) return onPost(path, state);
      if (path === '/config') return response(state.config);
      if (path === '/connectors/status') {
        return response({ connectors: state.connectors, background_service: state.service });
      }
      if (path === '/events') return response({ events: state.events });
      assert.fail(`意外请求 ${options.method} ${url}`);
    },
  };
  window.window = window;
  vm.runInContext(script, ensureUtilInContext(window));
  const query = selector => host.querySelector(selector);
  const action = name => query(`[data-im-action="${name}"]`);
  const emit = (type, target) => host._evts[type].forEach(listener => listener({ target }));
  return {
    ui: window.IMBotSettings, calls, state, query, action,
    click(name) { emit('click', action(name)); },
    uncheck(input) {
      input.checked = false;
      emit('input', input);
    },
  };
}

test('挂载后台常驻卡片和飞书补收控件，公开接口保持兼容', () => {
  const h = harness();
  const host = h.ui.mount();
  assert.deepEqual(Object.keys(h.ui), ['load', 'mount', 'render']);
  assert.deepEqual(h.calls, []);
  const bg = h.query('[data-im-bg-card]');
  const feishu = h.query('[data-channel="feishu"]');
  const telegram = h.query('[data-channel="telegram"]');
  const wecom = h.query('[data-channel="wecom"]');
  assert.ok(host.children.indexOf(bg) < host.children.indexOf(feishu));
  assert.ok(bg.classList.contains('setting-row'));
  assert.equal(bg.getAttribute('data-keywords'), 'IM 机器人 后台 常驻 开机 自启 离线 补收');
  for (const name of ['bg-enable', 'bg-disable']) {
    assert.ok(bg.querySelector(`[data-im-action="${name}"]`).disabled);
  }
  assert.ok(bg.querySelector('[data-im-bg-feedback]').hidden);
  const checkbox = '[name="catchup_missed_messages"]';
  const catchup = '[data-im-action="catchup"]';
  assert.ok(feishu.querySelector('[data-im-config]').querySelector(checkbox).checked);
  assert.ok(feishu.querySelector(catchup).disabled);
  for (const card of [telegram, wecom]) {
    assert.equal(card.querySelector(checkbox), null);
    assert.equal(card.querySelector(catchup), null);
  }
});

test('只读取三个原有接口，按后台服务状态显示徽章、提示和操作权限', async () => {
  const h = harness();
  const cases = [
    [undefined, '未读取', '', true, true],
    [{ supported: false, message: '此平台不支持' }, '仅 macOS 支持', '', true, true],
    [{ ...stopped, message: '后台服务尚未安装' }, '未开启', 'stopped', false, true],
    [{ ...running, running: false }, '已开启自启', 'running', true, false],
    [running, '后台运行中', 'running', true, false],
    [{ ...running, installed: false }, '后台运行中', 'running', false, false],
  ];
  for (const [service, label, badgeState, enableDisabled, disableDisabled] of cases) {
    h.state.service = service;
    h.calls.length = 0;
    await h.ui.load();
    assert.deepEqual(h.calls.map(({ method, url }) => [method, url]),
      ['/config', '/connectors/status', '/events'].map(path => ['GET', api + path]));
    const badge = h.query('[data-im-bg-state]');
    assert.equal(badge.textContent, label);
    assert.equal(badge.dataset.state, badgeState);
    const hint = h.query('[data-im-bg-hint]');
    assert.equal(hint.textContent, service?.message || '');
    assert.equal(hint.hidden, !service?.message);
    assert.equal(h.action('bg-enable').disabled, enableDisabled);
    assert.equal(h.action('bg-disable').disabled, disableDisabled);
    assert.equal(h.action('catchup').disabled, false);
  }
  h.ui.render({ events: [] });
  assert.equal(h.query('[data-im-bg-state]').textContent, '后台运行中');
});

test('常驻开关提交 POST，处理中锁定操作并以纯文本显示服务消息', async () => {
  let completeEnable;
  const h = harness({
    service: stopped,
    onPost(path) {
      if (path === '/background-service/enable') {
        return new Promise(resolve => {
          completeEnable = () => resolve(response({ service: running, message: payload }));
        });
      }
      assert.equal(path, '/background-service/disable');
      return response({ service: stopped, message: '已关闭开机后台常驻。' });
    },
  });
  await h.ui.load();
  const feedback = h.query('[data-im-bg-feedback]');
  h.click('bg-enable');
  assert.equal(h.action('bg-enable').disabled, true);
  assert.equal(h.action('bg-disable').disabled, true);
  assert.equal(h.action('catchup').disabled, true);
  assert.equal(feedback.textContent, '处理中…');
  h.click('bg-enable');
  completeEnable();
  await flush();
  assert.equal(h.query('[data-im-bg-state]').textContent, '后台运行中');
  assert.equal(h.action('bg-disable').disabled, false);
  assert.equal(feedback.textContent, payload);
  assert.equal(feedback.innerHTML, '');
  assert.equal(feedback.hidden, false);
  h.click('bg-disable');
  await flush();
  assert.equal(h.query('[data-im-bg-state]').textContent, '未开启');
  assert.equal(feedback.textContent, '已关闭开机后台常驻。');
  assert.equal(h.action('bg-enable').disabled, false);
  assert.equal(h.action('bg-disable').disabled, true);
  assert.deepEqual(h.calls.filter(call => call.method === 'POST').map(call => call.url),
    ['/background-service/enable', '/background-service/disable'].map(path => api + path));
});

test('后台服务请求失败后显示纯文本错误并恢复可操作状态', async () => {
  const h = harness({ service: stopped, onPost: () => response({ detail: payload }, false) });
  await h.ui.load();
  h.click('bg-enable');
  await flush();
  const feedback = h.query('[data-im-bg-feedback]');
  assert.equal(feedback.textContent, payload);
  assert.equal(feedback.innerHTML, '');
  assert.equal(h.query('[data-im-bg-state]').textContent, '未开启');
  assert.equal(h.action('bg-enable').disabled, false);
});

test('保存飞书自动补收设置，手动补收显示回复条数、连接统计和审计标签', async () => {
  let replayed = 3;
  const h = harness({
    onPost(path, state) {
      assert.equal(path, '/connectors/feishu/catchup');
      const connector = { state: 'running', last_catchup_at: 0 };
      if (replayed) Object.assign(connector, { last_catchup_count: replayed, last_poll_at: 1234 });
      state.connectors.feishu = connector;
      state.events = [{ channel: 'feishu', direction: 'catchup', status: 'ok' }];
      return response({ connector, replayed });
    },
  });
  await h.ui.load();
  const checkbox = h.query('[name="catchup_missed_messages"]');
  assert.equal(checkbox.checked, true);
  h.uncheck(checkbox);
  h.click('save');
  await flush();
  const save = h.calls.find(call => call.method === 'PUT');
  assert.equal(save.url, api + '/config');
  const { channels } = JSON.parse(save.body);
  assert.equal(channels.feishu.catchup_missed_messages, false);
  assert.ok(!Object.hasOwn(channels.telegram, 'catchup_missed_messages'));
  assert.ok(!Object.hasOwn(channels.wecom, 'catchup_missed_messages'));
  checkbox.checked = true;
  await h.ui.load();
  assert.equal(checkbox.checked, false);

  h.click('catchup');
  await flush();
  assert.equal(h.calls.find(call => call.method === 'POST').url, api + '/connectors/feishu/catchup');
  const count = h.query('[data-channel="feishu"]').querySelector('[data-im-count]');
  const feedback = h.query('[data-im-feedback]');
  assert.equal(feedback.textContent, '已补收并回复 3 条离线消息。');
  assert.match(count.textContent, /最近活动 .+ · 最近补收 3 条$/);
  assert.match(h.query('[data-im-events]').innerHTML, /<td>离线补收<\/td>/);
  replayed = 0;
  h.click('catchup');
  await flush();
  assert.equal(feedback.textContent, '未发现需要补收的离线消息。');
  assert.equal(count.textContent, '最近补收 0 条');
});
