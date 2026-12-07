import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const cliAgents = [
  {provider: 'pi_cli', label: 'Pi Agent', model_names: ['pi-model']},
  {provider: 'hermes_cli', label: 'Hermes Agent', model_names: ['hermes-model']},
];
const unsafe = '<img src=x onerror="alert(1)">';
const reply = data => ({ok: true, json: async () => data});

test('设置、引导、聊天和各工作台包含 Pi 与 Hermes', () => {
  for (const path of [
    'components/settings.html', 'components/onboarding.html', 'js/settings.js', 'js/onboarding.js',
    'js/chat.js', 'js/agent-hub.js', 'js/code-workbench.js', 'js/multi-option.js', 'js/budget-relay.js',
  ]) {
    const source = read(path);
    for (const {provider} of cliAgents) assert.ok(source.includes(provider), path + ' ' + provider);
  }
});

test('设置页可选中 Pi 和 Hermes 并点选发现模型', async () => {
  const document = new Element('document');
  const markup = read('components/settings.html');
  document.innerHTML = markup.slice(markup.indexOf('<div class="settings-bg"')).replace(/<!--[^]*?-->/g, '');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  document.readyState = 'loading';
  const queryAll = document.querySelectorAll.bind(document);
  document.querySelectorAll = selector => {
    const [parent, child] = selector.split(' ');
    return child ? queryAll(child).filter(node => node.parentElement?.closest(parent)) : queryAll(selector);
  };
  for (const node of walk(document)) {
    if (node.tag === 'select') node.options = node.children;
    node.removeAttribute = key => { delete node[key]; };
    node.classList.contains = name => node.className.split(/\s+/).includes(name);
    node.classList.toggle = (name, force) => node.classList[force ? 'add' : 'remove'](name);
    const closest = node.closest.bind(node);
    node.closest = selector => {
      const [parent, child] = selector.split(' ');
      if (!child) return closest(selector);
      const match = closest(child);
      return match?.parentElement?.closest(parent) ? match : null;
    };
  }
  const calls = [];
  const context = ensureUtilInContext(vm.createContext({document, console, setTimeout, clearTimeout, AbortController,
    async fetch(url) {
      calls.push(url);
      if (url === '/settings') return reply({settings: {provider: 'ollama'}});
      if (url === '/api/llm/status') return reply({provider: 'ollama'});
      if (url === '/api/cli-agents/status') return reply({agents: cliAgents});
      assert.fail('意外请求 ' + url);
    },
  }));
  context.window = context;
  for (const script of ['llm-runtime', 'settings']) vm.runInContext(read('js/' + script + '.js'), context);
  const el = document.getElementById;
  el('tab-general').classList.remove('active');
  el('tab-llm').classList.add('active');
  context.initLLMProvider();
  context.openSettings();
  await new Promise(resolve => setImmediate(resolve));
  for (const {provider, model_names: [model]} of cliAgents) {
    const button = el('settings-provider-picker').querySelectorAll('[data-provider]')
      .find(node => node.dataset.provider === provider);
    await button.emit('click');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(button['aria-checked'], 'true');
    assert.equal(el('settings-cli-model-picker').hidden, false);
    const input = el('settings-cli-model');
    for (const row of [el('settings-cli-title'), el('settings-cli-note'), input.parentElement, el('settings-status-cli')]) {
      assert.equal(row.classList.contains('llm-hidden'), false);
    }
    const chips = el('settings-cli-model-chips').children;
    assert.deepEqual(chips.map(chip => chip.textContent), [model]);
    await chips[0].emit('click');
    assert.equal(input.value, model);
    assert.equal(chips[0]['aria-pressed'], 'true');
  }
  assert.equal(calls.filter(url => url === '/api/cli-agents/status').length, 2);
});

test('聊天切换器显示 Pi 与 Hermes 的管理入口并保存所选模型', async () => {
  const source = read('js/chat.js');
  const start = source.indexOf('const REASONING_MODES');
  const end = source.indexOf('function setReasoningMode(mode)', start);
  assert.ok(start >= 0 && end > start);
  for (const {provider, label, model_names: [model]} of cliAgents) {
    const document = new Element('document');
    document.innerHTML = '<div id="config-panel"><div id="config-model-list"></div><p id="config-note"></p></div>';
    const el = id => document.querySelector('#' + id);
    const calls = [];
    const fetch = async (url, init) => {
      calls.push({url, method: init?.method, body: init?.body && JSON.parse(init.body)});
      if (url === '/api/settings/llm') return reply({provider});
      if (url === '/api/cli-agents/status') return reply({agents: cliAgents});
      if (url === '/settings') return reply({applied: 2});
      assert.fail('意外请求 ' + url);
    };
    const {renderConfigPanel, onConfigPanelClick} = vm.runInContext(source.slice(start, end)
      + '\n({renderConfigPanel, onConfigPanelClick})', ensureUtilInContext({document, el, fetch, window: {fetch}, escapeHtml: String}));
    await renderConfigPanel();
    const host = el('config-model-list');
    assert.equal(host.querySelector('[data-act]').querySelector('span').textContent, '管理 ' + label + '…');
    const [chip] = host.querySelectorAll('[data-model]');
    assert.equal(chip.dataset.model, model);
    await onConfigPanelClick({target: chip});
    assert.deepEqual(calls.at(-1), {url: '/settings', method: 'POST', body: {provider, llm_model: model}});
  }
});

async function studio(presets) {
  const document = new Element('document');
  document.head = document.appendChild(new Element('head'));
  document.body = document.appendChild(new Element('body'));
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const window = {StudioHost: {open: config => document.body.appendChild(config.renderBody())}};
  const requests = [];
  const agents = [];
  vm.runInContext(read('js/subagent-squad-studio.js'), ensureUtilInContext({window, document, AbortController, clearTimeout,
    async fetch(url, init) {
      const body = init.body && JSON.parse(init.body);
      requests.push({url, method: init.method, body});
      switch (url) {
        case '/api/cli-agents/status': return reply({agents: cliAgents});
        case '/api/auth/openai/status': return reply({signed_in: false});
        case '/api/subagents/overview': return reply({agents, custom_cli_presets: presets});
        case '/api/subagents/probe-custom-cli':
          return reply(body.cli_binary === 'missing'
            ? {found: false, message: unsafe} : {found: true, path: unsafe, version: '1.2.3'});
        case '/api/subagents/agents': {
          const agent = {...body, agent_id: 'new'};
          agents.push(agent);
          return reply({agent});
        }
        default: assert.fail('意外请求 ' + url);
      }
    },
  }));
  await window.SubagentSquadStudio.open();
  const el = document.getElementById;
  const form = () => el('ss-main').querySelector('form');
  const field = name => form().querySelectorAll('input,select,textarea').find(node => node.name === name);
  const action = (key, value) => document.querySelectorAll('[data-ss-action]')
    .find(node => node.dataset.ssAction === key && (value === undefined || node.dataset.ssValue === value));
  async function select(provider) {
    field('provider').value = provider;
    await field('provider').emit('change');
  }
  return {document, el, form, field, action, select, requests};
}

test('子智能体可点选 Pi 和 Hermes 的模型，切到自定义 CLI 时清空模型芯片', async () => {
  const h = await studio();
  assert.equal(h.el('ss-custom-cli').hidden, true);
  for (const {provider, model_names: [model]} of cliAgents) {
    await h.select(provider);
    await h.action('pick-model', model).emit('click');
    assert.equal(h.field('model').value, model);
  }
  await h.select('openai');
  assert.equal(h.el('ss-endpoint').hidden, false);
  await h.select('custom_cli');
  assert.equal(h.el('ss-custom-cli').hidden, false);
  assert.equal(h.el('ss-endpoint').hidden, true);
  assert.equal(h.el('ss-models').children.length, 0);
});

test('自定义 CLI 支持内置预设、安全探测、参数校验、保存和编辑回填', async () => {
  const h = await studio();
  await h.select('custom_cli');
  const probe = h.action('probe-custom-cli');
  const output = h.el('ss-custom-probe');
  await probe.emit('click');
  assert.match(output.textContent, /请输入命令/);
  assert.equal(h.requests.length, 3);

  await h.action('pick-custom-preset', 'opencode').emit('click');
  assert.deepEqual(['cli_binary', 'cli_args', 'cli_input_mode', 'cli_output_mode'].map(name => h.field(name).value),
    ['opencode', 'run --model {model}', 'stdin', 'text']);
  await probe.emit('click');
  assert.deepEqual(h.requests.at(-1), {url: '/api/subagents/probe-custom-cli', method: 'POST', body: {cli_binary: 'opencode'}});
  assert.equal(output.textContent, '已找到：' + unsafe + '（1.2.3）');
  assert.equal(output.querySelector('img'), null);

  await h.action('pick-custom-preset', 'gemini').emit('click');
  assert.equal(output.textContent, '');
  assert.deepEqual(['cli_binary', 'cli_args', 'cli_input_mode', 'cli_output_mode'].map(name => h.field(name).value),
    ['gemini', '-m {model} -p {prompt}', 'arg', 'text']);
  h.field('cli_binary').value = 'missing';
  await probe.emit('click');
  assert.equal(output.textContent, '未找到：' + unsafe);
  assert.equal(output.querySelector('img'), null);

  h.field('name').value = '本地助手';
  h.field('role').value = '复核';
  h.field('model').value = '自填模型';
  h.field('cli_binary').value = 'gemini --flag';
  await h.form().emit('submit');
  assert.match(h.el('ss-feedback').textContent, /不能包含空白/);
  h.field('cli_binary').value = '<gemini>';
  h.field('cli_args').value = '--message "{prompt}';
  await h.form().emit('submit');
  assert.match(h.el('ss-feedback').textContent, /引号未闭合/);
  assert.ok(!h.requests.some(call => call.url === '/api/subagents/agents'));

  h.field('cli_output_mode').value = 'jsonl';
  h.field('cli_args').value = String.raw`--message "{prompt}" 'two words' "" "a\"b"`;
  await h.form().emit('submit');
  assert.deepEqual(h.requests.find(call => call.url === '/api/subagents/agents'), {
    url: '/api/subagents/agents', method: 'POST',
    body: {
      name: '本地助手', role: '复核', system_prompt: '', provider: 'custom_cli', model: '自填模型',
      reasoning_effort: '', execution_mode: 'chat', tags: [],
      cli_binary: '<gemini>', cli_args: ['--message', '{prompt}', 'two words', '', 'a"b'],
      cli_input_mode: 'arg', cli_output_mode: 'jsonl',
    },
  });
  assert.ok(h.el('ss-main').querySelectorAll('.ss-badge').some(node => node.textContent === '<gemini>'));
  assert.equal(h.document.querySelector('gemini'), null);
  await h.action('edit-agent', 'new').emit('click');
  assert.equal(h.el('ss-custom-cli').hidden, false);
  assert.equal(h.field('cli_args').value, String.raw`--message {prompt} "two words" "" "a\"b"`);
  assert.equal(h.field('cli_output_mode').value, 'jsonl');
});

test('优先使用概览提供的预设，并安全渲染预设标签和编号', async () => {
  const h = await studio([{id: unsafe, label: unsafe, cli_binary: 'local-agent',
    cli_args: ['--prompt', '{prompt}'], cli_input_mode: 'arg', cli_output_mode: 'jsonl'}]);
  await h.select('custom_cli');
  assert.equal(h.action('pick-custom-preset', 'opencode'), undefined);
  const preset = h.action('pick-custom-preset', unsafe);
  assert.equal(preset.textContent, unsafe);
  assert.equal(h.document.querySelector('img'), null);
  await preset.emit('click');
  assert.deepEqual(['cli_binary', 'cli_args', 'cli_input_mode', 'cli_output_mode'].map(name => h.field(name).value),
    ['local-agent', '--prompt {prompt}', 'arg', 'jsonl']);
});

test('兼容后端嵌套 probe 对象返回格式', async () => {
  const document = new Element('document');
  document.head = document.appendChild(new Element('head'));
  document.body = document.appendChild(new Element('body'));
  document.createElement = tag => new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const window = {
    confirm: () => true,
    StudioHost: {open(cfg) { document.body.appendChild(cfg.renderBody()); return true; }, closeStudio() {}},
  };
  vm.runInContext(read('js/subagent-squad-studio.js'), ensureUtilInContext({
    window, document, AbortController, setTimeout, clearTimeout,
    async fetch(url) {
      if (url === '/api/subagents/overview') return reply({status: 'ok', agents: [], squads: [], runs: [], providers: []});
      if (url === '/api/cli-agents/status') return reply({agents: []});
      if (url === '/api/auth/openai/status') return reply({signed_in: false});
      if (url === '/api/subagents/probe-custom-cli') {
        return reply({status: 'ok', probe: {installed: true, binary: 'python3', path: '/usr/bin/python3', version: 'Python 3.12', message: 'ok'}});
      }
      assert.fail('意外请求 ' + url);
    },
  }));
  await window.SubagentSquadStudio.open();
  const form = document.getElementById('ss-main').querySelector('form');
  const field = name => form.querySelectorAll('input,select,textarea').find(n => n.name === name);
  field('provider').value = 'custom_cli';
  await field('provider').emit('change');
  field('cli_binary').value = 'python3';
  const probeBtn = document.querySelectorAll('[data-ss-action]').find(n => n.dataset.ssAction === 'probe-custom-cli');
  await probeBtn.emit('click');
  assert.equal(document.getElementById('ss-custom-probe').textContent, '已找到：/usr/bin/python3（Python 3.12）');
  window.SubagentSquadStudio.close();
});

test('设置页按扫描结果只显示已安装的本机 CLI，未检测到时推荐安装 Pi Agent', async () => {
  const document = new Element('document');
  const markup = read('components/settings.html');
  document.innerHTML = markup.slice(markup.indexOf('<div class="settings-bg"')).replace(/<!--[^]*?-->/g, '');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  document.readyState = 'loading';
  const queryAll = document.querySelectorAll.bind(document);
  document.querySelectorAll = selector => {
    const [parent, child] = selector.split(' ');
    return child ? queryAll(child).filter(node => node.parentElement?.closest(parent)) : queryAll(selector);
  };
  for (const node of walk(document)) {
    if (node.tag === 'select') node.options = node.children;
    node.removeAttribute = key => { delete node[key]; };
    node.classList.contains = name => node.className.split(/\s+/).includes(name);
    node.classList.toggle = (name, force) => node.classList[force ? 'add' : 'remove'](name);
    const closest = node.closest.bind(node);
    node.closest = selector => {
      const [parent, child] = selector.split(' ');
      if (!child) return closest(selector);
      const match = closest(child);
      return match?.parentElement?.closest(parent) ? match : null;
    };
  }

  const rescanAgents = [
    { provider: 'claude_code', binary: 'claude', installed: false },
    { provider: 'minimax_code', binary: 'mcode', installed: true, model_names: ['minimax/MiniMax-M4'] },
    { provider: 'codex_cli', binary: 'codex', installed: true },
    { provider: 'antigravity_cli', binary: 'agy', installed: true },
    { provider: 'pi_cli', binary: 'pi', installed: false },
    { provider: 'hermes_cli', binary: 'hermes', installed: false },
  ];
  const calls = [];
  const copied = [];
  const ctx = ensureUtilInContext(vm.createContext({
    document, console, setTimeout, clearTimeout, AbortController,
    navigator: { clipboard: { writeText: async value => { copied.push(value); } } },
    async fetch(url) {
      calls.push(url);
      if (url === '/settings') return reply({ settings: { provider: 'ollama' } });
      if (url === '/api/llm/status') {
        return reply({
          provider: 'ollama',
          detected_cli_agents: [
            { provider: 'claude_code', binary: 'claude', installed: false },
            { provider: 'minimax_code', binary: 'mcode', installed: false },
            { provider: 'codex_cli', binary: 'codex', installed: false },
            { provider: 'antigravity_cli', binary: 'agy', installed: false },
            { provider: 'pi_cli', binary: 'pi', installed: false },
            { provider: 'hermes_cli', binary: 'hermes', installed: false },
          ],
        });
      }
      if (url === '/api/cli-agents/status') return reply({ agents: rescanAgents });
      assert.fail('意外请求 ' + url);
    },
  }));
  ctx.window = ctx;
  for (const script of ['llm-runtime', 'settings']) vm.runInContext(read('js/' + script + '.js'), ctx);
  const el = document.getElementById;
  ctx.initLLMProvider();
  ctx.openSettings('llm');
  await new Promise(resolve => setImmediate(resolve));

  const btnOf = p => el('settings-provider-picker').querySelectorAll('[data-provider]')
    .find(n => n.dataset.provider === p);
  assert.equal(el('settings-cli-provider-grid').hidden, true);
  assert.equal(el('settings-cli-scan-empty').hidden, false);
  assert.match(el('settings-cli-scan-empty').textContent, /Pi Agent/);
  assert.match(el('settings-pi-install-cmd').textContent, /@earendil-works\/pi-coding-agent/);
  assert.equal(el('settings-cli-scan-summary').textContent, '未检测到本机 CLI');
  assert.equal(btnOf('minimax_code').hidden, true);
  assert.equal(btnOf('claude_code').hidden, true);

  await el('settings-pi-install-copy').emit('click');
  assert.deepEqual(copied, [el('settings-pi-install-cmd').textContent]);
  assert.equal(el('settings-pi-install-copy').textContent, '已复制');

  await el('settings-cli-rescan').emit('click');
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(calls.includes('/api/cli-agents/status'));
  assert.equal(el('settings-cli-scan-empty').hidden, true);
  assert.equal(el('settings-cli-provider-grid').hidden, false);
  assert.equal(btnOf('minimax_code').hidden, false);
  assert.equal(btnOf('minimax_code').dataset.cliInstalled, 'true');
  assert.equal(btnOf('codex_cli').hidden, false);
  assert.equal(btnOf('antigravity_cli').hidden, false);
  assert.equal(btnOf('claude_code').hidden, true);
  assert.equal(el('settings-cli-scan-summary').textContent, '已检测到 3 个本机 CLI');
});
