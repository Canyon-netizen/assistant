import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settingsMarkup = read('components/settings.html');
const cliStatus = '/api/cli-agents/status';
const agy = 'antigravity_cli';
const model = 'gemini-4-hydrogen';
const xss = '<img src=x onerror=bad()>';
const reply = data => ({ ok: true, json: async () => data });
const models = (...model_names) => reply({ agents: [{ provider: agy, model_names }] });
const flush = () => new Promise(resolve => setImmediate(resolve));

function dom(markup) {
  const document = new Element('document');
  document.innerHTML = markup.replace(/<!--[^]*?-->/g, '');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  document.readyState = 'loading';
  const queryAll = document.querySelectorAll.bind(document);
  document.querySelectorAll = selector => {
    const descendant = /^(\.[\w-]+) (\.[\w-]+)$/.exec(selector);
    if (!descendant) return queryAll(selector);
    const [, parent, child] = descendant;
    return queryAll(child).filter(node => node.parentElement?.closest(parent));
  };
  for (const node of walk(document)) {
    if (node.tag === 'select') node.options = node.children;
    node.removeAttribute = key => { delete node[key]; };
    node.classList.contains = name => node.className.trim().split(/\s+/).includes(name);
    node.classList.toggle = (name, force = !node.classList.contains(name)) => {
      node.classList[force ? 'add' : 'remove'](name);
      return force;
    };
    const closest = node.closest.bind(node);
    node.closest = selector => {
      const [parent, child] = selector.split(' ');
      if (!child) return closest(selector);
      const match = closest(child);
      return match?.parentElement?.closest(parent) ? match : null;
    };
  }
  return document;
}

const settingsDom = () => dom(settingsMarkup.slice(settingsMarkup.indexOf('<div class="settings-bg"')));

test('设置页的 Antigravity 分段按钮、四个 CLI 区域及模型组位于 LLM 面板内', () => {
  const document = settingsDom();
  const el = document.getElementById;
  const tab = el('tab-llm');
  const picker = el('settings-cli-model-picker');
  const chips = el('settings-cli-model-chips');
  const row = el('settings-cli-model').parentElement;
  const segs = el('settings-provider-picker').querySelectorAll('[data-provider]');
  const button = segs.find(node => node.dataset.provider === agy);
  assert.equal(button.tag, 'button');
  assert.equal(button.role, 'radio');
  assert.equal(button.textContent, 'Antigravity CLI');
  assert.equal(segs[segs.indexOf(button) - 1].dataset.provider, 'codex_cli');
  for (const field of [el('settings-cli-title'), el('settings-cli-note'), row, el('settings-status-cli')]) {
    assert.equal(field.closest('#tab-llm'), tab);
    assert.deepEqual(field.dataset.llmProvider.split(','), ['claude_code', 'minimax_code', 'codex_cli', agy, 'pi_cli', 'hermes_cli']);
  }
  assert.match(row.dataset.keywords, /antigravity agy/);
  assert.equal(picker.parentElement, row);
  assert.equal(picker.hidden, true);
  assert.equal(chips.parentElement, picker);
  assert.equal(chips.role, 'group');
  assert.ok(el(chips['aria-labelledby']));
  assert.equal(el('settings-web-search-result').closest('#tab-web-search'), el('tab-web-search'));
  for (const id of ['tab-general', 'tab-web-search', 'tab-models', 'tab-im-bot', 'tab-shortcuts', 'tab-about']) {
    assert.equal(el(id).parentElement, tab.parentElement);
  }
});

async function settings(cliFetch, initialProvider = 'ollama') {
  const document = settingsDom();
  const calls = [];
  const ctx = vm.createContext({ document, console, setTimeout, clearTimeout, AbortController,
    async fetch(url) {
      calls.push(url);
      if (url === '/settings') return reply({ settings: { provider: initialProvider } });
      if (url === '/api/llm/status') return reply({ provider: initialProvider });
      if (url === cliStatus) return cliFetch();
      if (url === '/api/auth/openai/status') return reply({ status: 'ok', signed_in: false });
      assert.fail('意外请求 ' + url);
    },
  });
  ctx.window = ctx;
  vm.runInContext(read('js/llm-runtime.js'), ctx);
  vm.runInContext(read('js/settings.js'), ctx);
  const el = document.getElementById;
  el('tab-general').classList.remove('active');
  el('tab-llm').classList.add('active');
  ctx.initLLMProvider();
  ctx.openSettings();
  await flush();
  return {
    ctx, el, calls,
    picker: el('settings-cli-model-picker'),
    chips: el('settings-cli-model-chips'),
    input: el('settings-cli-model'),
    async select(provider) {
      const button = el('settings-provider-picker').querySelectorAll('[data-provider]')
        .find(node => node.dataset.provider === provider);
      await button.emit('click');
      await flush();
      assert.equal(button['aria-checked'], 'true');
    },
  };
}

test('打开设置即加载已保存的 Antigravity CLI，模型按钮安全显示文本并同步覆写', async () => {
  const h = await settings(() => models('agy (本地默认)', ' ' + model + ' ', model, '', null, xss), agy);
  assert.equal(h.calls.filter(url => url === cliStatus).length, 1);
  for (const field of [h.el('settings-cli-title'), h.el('settings-cli-note'),
    h.input.parentElement, h.el('settings-status-cli')]) {
    assert.equal(field.classList.contains('llm-hidden'), false);
  }
  assert.match(h.el('settings-cli-title').textContent, /Antigravity CLI（本机 agy）/);
  assert.equal(h.picker.hidden, false);
  assert.deepEqual(h.chips.children.map(button => button.textContent), [model, xss]);
  assert.equal(h.chips.querySelector('img'), null);
  const [first, second] = h.chips.children;
  assert.equal(second.type, 'button');
  assert.equal(second['aria-pressed'], 'false');
  await second.emit('click');
  assert.equal(h.input.value, xss);
  assert.equal(second['aria-pressed'], 'true');
  h.input.value = ' ' + model + ' ';
  await h.input.emit('input');
  assert.equal(first['aria-pressed'], 'true');
  assert.equal(second['aria-pressed'], 'false');
  assert.equal(h.calls.filter(url => url === cliStatus).length, 1);

  for (const provider of ['ollama', 'codex_cli']) {
    await h.select(agy);
    assert.equal(h.picker.hidden, false);
    await h.select(provider);
    assert.equal(h.picker.hidden, true);
    assert.equal(h.chips.children.length, 0);
  }
  assert.ok(h.calls.includes('/api/auth/openai/status'));
});

test('切换 CLI 时忽略乱序响应，默认占位模型与网络错误仍可手动覆写', async () => {
  const pending = [];
  const h = await settings(() => new Promise((resolve, reject) => pending.push({ resolve, reject })));
  assert.equal(pending.length, 0);
  await h.select(agy);
  await h.select('minimax_code');
  assert.equal(pending.length, 2);
  pending[1].resolve(reply({ agents: [
    { provider: 'minimax_code', model_names: ['MiniMax-M3.1'] },
    { provider: agy, model_names: ['agy (本地默认)'] },
  ] }));
  await flush();
  assert.deepEqual(h.chips.children.map(button => button.textContent), ['MiniMax-M3.1']);
  pending[0].resolve(reply({ agents: [
    { provider: 'minimax_code', model_names: ['过期 MiniMax'] },
    { provider: agy, model_names: ['过期 Antigravity'] },
  ] }));
  await flush();
  assert.deepEqual(h.chips.children.map(button => button.textContent), ['MiniMax-M3.1']);

  await h.select(agy);
  assert.equal(pending.length, 3);
  assert.equal(h.picker.hidden, true);
  pending[2].reject(new Error('连接失败'));
  await flush();
  assert.equal(h.picker.hidden, true);
  assert.equal(h.chips.children.length, 0);
  assert.equal(h.input.parentElement.classList.contains('llm-hidden'), false);

  await h.select('ollama');
  await h.select(agy);
  await h.select('ollama');
  pending[3].resolve(models('离开后返回的模型'));
  await flush();
  await h.select(agy);
  assert.equal(h.picker.hidden, true);
  pending[4].resolve(models(model));
  await flush();
  assert.equal(h.picker.hidden, false);
  assert.deepEqual(h.chips.children.map(button => button.textContent), [model]);
});

test('Composer 加载 Antigravity 的模型清单并通过设置接口保存所选模型', async () => {
  const src = read('js/chat.js');
  const start = src.indexOf('const REASONING_MODES');
  const end = src.indexOf('function setReasoningMode(mode) {', start);
  assert.ok(start >= 0 && end > start);
  const document = dom('<div id="config-panel"><div id="config-model-list"></div><p id="config-note"></p></div>');
  const el = document.getElementById;
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url, ...init });
    if (url === '/api/settings/llm') return reply({ provider: agy });
    if (url === cliStatus) return reply({ agents: [
      { provider: 'minimax_code', model_names: ['MiniMax-M3.1'] },
      { provider: agy, default_model: model, model_names: [model, 'claude-sonnet-5-5'] },
    ] });
    if (url === '/settings') return reply({ applied: 2 });
    assert.fail('意外请求 ' + url);
  };
  const escapeHtml = value => value.replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const api = new Function('window', 'document', 'el', 'escapeHtml', 'fetch', 'openSettings',
    src.slice(start, end) + '\nreturn {renderConfigPanel, onConfigPanelClick};')(
    { fetch }, document, el, escapeHtml, fetch, () => assert.fail('选模型应直接保存'),
  );
  await api.renderConfigPanel();
  const list = el('config-model-list');
  assert.deepEqual(calls.map(call => call.url), ['/api/settings/llm', cliStatus]);
  assert.equal(list.children[0]['aria-label'], 'Antigravity CLI模型');
  assert.equal(list.children[1].dataset.act, 'open-settings');
  assert.match(list.children[1].textContent, /管理 Antigravity CLI…/);
  assert.match(el('config-note').textContent, /Antigravity CLI/);
  const buttons = list.querySelectorAll('[data-model]');
  assert.deepEqual(buttons.map(button => button.dataset.model), [model, 'claude-sonnet-5-5']);
  assert.equal(buttons[0]['aria-checked'], 'true');
  assert.equal(buttons[1].dataset.provider, agy);
  await api.onConfigPanelClick({ target: buttons[1].querySelector('span') });
  assert.equal(calls.at(-1).url, '/settings');
  assert.equal(calls.at(-1).method, 'POST');
  assert.deepEqual(JSON.parse(calls.at(-1).body), { provider: agy, llm_model: 'claude-sonnet-5-5' });
  assert.equal(el('config-panel').hidden, true);
});

test('向导可检测并自动选择 agy，Claude 和 Codex 保持原优先级', async () => {
  const markup = read('components/onboarding.html').match(/<select id="ob-cli-provider"[^>]*>[^]*?<\/select>/)[0];
  const document = dom(markup + '<p id="ob-cli-status-hint"></p>');
  const select = document.getElementById('ob-cli-provider');
  const agyOption = select.options.find(option => option.value === agy);
  assert.deepEqual(select.options.map(option => option.value), ['minimax_code', 'claude_code', 'codex_cli', agy, 'pi_cli', 'hermes_cli']);
  assert.equal(agyOption.textContent, 'Antigravity CLI（agy）');
  let installed;
  const context = vm.createContext({ document, window: {},
    async fetch(url) {
      assert.equal(url, cliStatus);
      return reply({ status: 'ok', agents: installed.map(provider => ({
        provider, installed: true, binary: provider === agy ? '/test/bin/agy' : '',
      })) });
    },
  });
  vm.runInContext(read('js/onboarding.js'), context);
  for (const [providers, expected] of [
    [[agy], agy],
    [[agy, 'codex_cli'], 'codex_cli'],
    [[agy, 'codex_cli', 'claude_code'], 'claude_code'],
    [['codex_cli', 'claude_code'], 'claude_code'],
  ]) {
    installed = providers;
    select.value = 'minimax_code';
    await context.obLoadCliAgents();
    assert.equal(select.value, expected);
    if (expected === agy) {
      assert.match(document.getElementById('ob-cli-status-hint').textContent, /已安装.*\/test\/bin\/agy/);
      assert.match(agyOption.label, /已安装/);
    }
  }
});

test('Hub 和各工作台的提供方映射包含 Antigravity 标签', () => {
  function mapping(file, name, end) {
    const src = read('js/' + file);
    const start = src.indexOf('const ' + name + ' =');
    const stop = src.indexOf(end, start);
    assert.ok(start >= 0 && stop > start);
    return vm.runInNewContext(src.slice(start, stop + end.length) + '\n' + name);
  }
  assert.equal(mapping('agent-hub.js', 'SOFTWARE', '};')[agy], 'Antigravity CLI (agy)');
  assert.equal(mapping('agent-hub.js', 'AGENTS', '};')[agy], 'Antigravity CLI');
  assert.equal(mapping('code-workbench.js', 'PROVIDERS', ']);').get(agy), 'Antigravity CLI');
  assert.equal(mapping('multi-option.js', 'PROVIDERS', '};')[agy], 'Antigravity CLI');
  assert.equal(mapping('budget-relay.js', 'PROVIDER_NAMES', '};')[agy], 'Antigravity');
});
