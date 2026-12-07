import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const source = read('js/subagent-squad-studio.js');
const api = '/api/subagents';
const unsafe = '<img src=x onerror="alert(1)">&\'';
const analyst = {agent_id: 'a/1', name: unsafe, role: '统计', provider: 'antigravity_cli', model: 'gemini-pro', execution_mode: 'chat'};
const reviewer = {agent_id: 'a2', name: '审稿员', role: '复核', provider: 'codex_cli', model: 'codex-local'};
const team = {name: '证据复核', description: unsafe, coordination_mode: 'roundtable_debate',
  member_agent_ids: ['a/1', 'a2'], leader_agent_id: 'a2', max_rounds: 2};
const run = {run_id: 'run/1?', kind: 'squad', target_name: team.name, task: '核对实验结论', status: 'running', started_at: '2026-12-02'};
const contribution = {
  seq: 1, round_no: 1, phase: 'analysis', speaker_type: 'agent', speaker_agent_id: 'a/1', speaker_name: unsafe,
  speaker_role: '统计', recipient_name: '审稿员', provider: 'antigravity_cli', model: 'gemini-pro',
  elapsed_ms: 1200, usage: {total_tokens: 210}, content: '独立输出 ' + unsafe, thinking: unsafe,
};
const review = {...contribution, seq: 2, round_no: 2, phase: 'peer_review', speaker_name: '审稿员',
  speaker_role: '复核', recipient_name: unsafe, content: '第二轮点评', thinking: ''};
const synthesis = {...review, seq: 3, round_no: 3, phase: 'synthesis', content: '小队共识'};
const detail = {
  run: {...run, status: 'completed', final_output: '综合结论 ' + unsafe},
  messages: [synthesis, contribution, review],
  by_agent: [
    {agent_id: 'a/1', speaker_name: unsafe, speaker_role: '统计', model: 'gemini-pro', messages: [contribution]},
    {agent_id: 'a2', speaker_name: '审稿员', speaker_role: '复核', model: 'codex-local', messages: [review]},
  ],
};

class Node extends Element {
  get nextSibling() {
    const siblings = this.parentNode?.children;
    return siblings?.[siblings.indexOf(this) + 1] ?? null;
  }
  insertBefore(node, next) {
    this.appendChild(node);
    if (next) this.children.splice(this.children.indexOf(next), 0, this.children.pop());
  }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function harness({hostType, reply} = {}) {
  const document = new Node('document');
  document.head = document.appendChild(new Node('head'));
  document.body = document.appendChild(new Node('body'));
  document.createElement = tag => new Node(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const window = {confirm: () => true, navigator: {userAgent: ''}, addEventListener() {}};
  const requests = [];
  const timers = new Map();
  let timerId = 0;
  const overview = {agents: [analyst, reviewer], squads: [], runs: [], providers: []};
  let lifecycle;
  const mount = (node, config) => {
    lifecycle = config;
    document.body.appendChild(node);
    return true;
  };
  if (hostType) {
    const host = window.StudioHost = {
      closeStudio(id) {
        assert.equal(id, 'subagents');
        lifecycle.onClose();
        lifecycle.renderBody().remove();
      },
      resume(id, options) {
        assert.equal(id, 'subagents');
        return lifecycle.onResume(options);
      },
    };
    if (hostType === 'open') host.open = config => mount(config.renderBody(), config);
    else Object.assign(host, {canEmbed: () => true, mount});
  }
  vm.runInContext(source, ensureUtilInContext({
    window, document, AbortController,
    setTimeout(callback, delay) {
      assert.equal(delay, 2000);
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout: id => timers.delete(id),
    async fetch(url, init) {
      assert.equal(init.credentials, 'same-origin');
      const call = {url, method: init.method, body: init.body && JSON.parse(init.body)};
      requests.push(call);
      const standard = {
        [api + '/overview']: overview,
        '/api/cli-agents/status': {agents: [{provider: 'antigravity_cli', installed: true, model_names: ['gemini-pro', unsafe]}]},
        '/api/auth/openai/status': {signed_in: true, models: ['gpt-local']},
      };
      const payload = await reply?.(call, overview) ?? standard[url];
      assert.ok(payload, `未处理的请求 ${init.method} ${url}`);
      return {ok: true, json: async () => structuredClone({status: 'ok', ...payload})};
    },
  }));
  const byData = (key, val, root = document) => {
    const prop = 'ss' + key[0].toUpperCase() + key.slice(1);
    return root.querySelectorAll('[data-ss-' + key + ']').find(node => node.dataset[prop] === val);
  };
  const action = (name, val) => document.querySelectorAll('[data-ss-action]')
    .find(node => node.dataset.ssAction === name && (val === undefined || node.dataset.ssValue === val));
  const field = (form, name) => form.querySelectorAll('input,select,textarea').find(node => node.name === name);
  const find = id => document.getElementById(id);
  const call = (method, endpoint) => {
    const found = requests.findLast(item => item.method === method && item.url === api + endpoint);
    assert.ok(found, method + ' ' + endpoint);
    return found;
  };
  return {window, document, find, ui: window.SubagentSquadStudio, action, field, call, requests, timers,
    form: name => byData('form', name), lifecycle: () => lifecycle};
}

test('在配额脚本后注册小队入口，无顶栏壳层保留两个固定侧栏工作台和 LF', () => {
  const index = read('index.html');
  assert.match(index, /<script src="\/static\/js\/quota-command-center\.js" defer><\/script>\n  <script src="\/static\/js\/subagent-squad-studio\.js" defer><\/script>/);
  assert.doesNotMatch(index, /\bid="tabbar"/);
  const buttons = index.match(/<button[^>]*class="[^"]*\bshell-studio-btn\b[^>]*>/g) || [];
  assert.deepEqual(buttons.map(button => [button.match(/\bid="([^"]+)"/)?.[1],
    button.match(/\bdata-studio-view="([^"]+)"/)?.[1]]), [
    ['nav-studio-gpu', 'gpu'],
    ['nav-studio-control', 'superagent'],
  ]);
  const palette = read('js/command-palette.js');
  const consoleSource = read('js/superagent-console.js');
  let opened = 0;
  const window = {navigator: {userAgent: ''}, addEventListener() {}};
  const document = {getElementById: () => null, querySelector: () => null};
  vm.runInContext(palette, ensureUtilInContext({window, document}));
  assert.equal(window.CommandPalette.filterCommands('subagent squad').length, 0);
  window.SubagentSquadStudio = {open() { opened++; }};
  const [command] = window.CommandPalette.filterCommands('subagent squad');
  assert.equal(command.id, 'subagent-squads');
  command.run();
  assert.equal(opened, 1);
  assert.match(palette, /\['actions', 'subagent-squads'[^\]]*window\.SubagentSquadStudio\?\.open\?\.\(\)/);
  assert.match(consoleSource, /button\('open-agent-hub'.*\n\s*\$\{button\('open-subagent-squads', '👥 子智能体与小队'\)/);
  assert.match(consoleSource, /case 'open-subagent-squads': return window\.SubagentSquadStudio\?\.open\?\.\(\)/);
  for (const path of ['index.html', 'js/command-palette.js', 'js/superagent-console.js', 'js/subagent-squad-studio.js',
    'tests/m33_subagent_squad_studio.test.mjs']) assert.ok(!read(path).includes('\r'), path);
});

test('命令面板打开嵌入工作台，模型芯片可填入，任意手写模型名可创建且显示安全', async () => {
  const h = harness({hostType: 'open', reply(call, overview) {
    if (call.method !== 'POST') return;
    const agent = {...call.body, agent_id: 'new-agent'};
    overview.agents.push(agent);
    return {agent};
  }});
  assert.equal(h.find('shell-subagents-pill'), null);
  vm.runInContext(read('js/command-palette.js'), ensureUtilInContext({window: h.window, document: h.document}));
  const [command] = h.window.CommandPalette.filterCommands('subagent squad');
  assert.equal(command.id, 'subagent-squads');
  await command.run();
  assert.equal(h.lifecycle().id, 'subagents');
  assert.equal(h.lifecycle().title, '子智能体与小队');
  assert.equal(h.find('subagent-squad-modal'), null);
  assert.equal(h.ui.getState().tab, 'agents');
  assert.deepEqual(h.requests.map(item => item.url), [api + '/overview', '/api/cli-agents/status', '/api/auth/openai/status']);
  const form = h.form('agents');
  const provider = h.field(form, 'provider');
  provider.value = 'codex_cli';
  await provider.emit('change');
  assert.ok(h.action('pick-model', 'gpt-local'));
  provider.value = 'antigravity_cli';
  await provider.emit('change');
  assert.equal(h.find('ss-endpoint').hidden, true);
  assert.equal(h.action('pick-model', unsafe).textContent, unsafe);
  await h.action('pick-model', 'gemini-pro').emit('click');
  assert.equal(h.field(form, 'model').value, 'gemini-pro');
  h.field(form, 'model').value = 'any-custom-model';
  h.field(form, 'name').value = unsafe;
  h.field(form, 'role').value = '统计复核';
  h.field(form, 'tags').value = '统计,推理 复核';
  h.field(form, 'system_prompt').value = unsafe;
  await form.emit('submit');
  assert.deepEqual(h.call('POST', '/agents').body, {
    name: unsafe, role: '统计复核', tags: ['统计', '推理', '复核'], system_prompt: unsafe,
    provider: 'antigravity_cli', model: 'any-custom-model', execution_mode: 'chat', reasoning_effort: '',
  });
  assert.match(h.find('ss-main').textContent, /any-custom-model/);
  assert.ok(h.find('ss-main').textContent.includes(unsafe));
  assert.equal(h.document.querySelector('img'), null);
  await h.action('edit-agent', 'new-agent').emit('click');
  assert.equal(h.field(h.form('agents'), 'system_prompt').value, unsafe);
  h.ui.close();
  assert.equal(h.ui.getState().open, false);
});

test('编辑工作区智能体、派发到指定目录并删除', async () => {
  const h = harness({reply(call, overview) {
    const path = api + '/agents/a%2F1';
    if (call.url === path && call.method === 'PUT') {
      const agent = overview.agents[0] = {...analyst, ...call.body};
      return {agent};
    }
    if (call.url === path + '/run') return {run: {...run, kind: 'agent', task: call.body.task}};
    if (call.url === api + '/runs/run%2F1%3F') return {run: {...run, kind: 'agent', status: 'completed'}, messages: [], by_agent: []};
    if (call.url === path && call.method === 'DELETE') {
      overview.agents.shift();
      return {deleted: true};
    }
  }});
  await h.ui.open();
  await h.action('edit-agent', 'a/1').emit('click');
  const form = h.form('agents');
  const provider = h.field(form, 'provider');
  provider.value = 'openai';
  await provider.emit('change');
  assert.equal(h.find('ss-endpoint').hidden, false);
  h.field(form, 'base_url').value = 'https://model.example/v1';
  h.field(form, 'api_key').value = 'test-value';
  h.field(form, 'execution_mode').value = 'workspace_ro';
  await form.emit('submit');
  const settings = h.call('PUT', '/agents/a%2F1').body;
  assert.equal(settings.base_url, 'https://model.example/v1');
  assert.equal(settings.api_key, 'test-value');
  assert.equal(settings.execution_mode, 'workspace_ro');
  const dispatch = h.form('dispatch');
  h.field(dispatch, 'task').value = '统计代码模块';
  h.field(dispatch, 'workdir').value = '/research/实验';
  await dispatch.emit('submit');
  assert.deepEqual(h.call('POST', '/agents/a%2F1/run').body, {task: '统计代码模块', workdir: '/research/实验'});
  assert.equal(h.ui.getState().tab, 'runs');
  await h.action('tab', 'agents').emit('click');
  await h.action('delete-agent', 'a/1').emit('click');
  h.call('DELETE', '/agents/a%2F1');
  assert.equal(h.action('edit-agent', 'a/1'), undefined);
  await h.find('subagent-squad-modal').emit('cancel');
  assert.equal(h.ui.getState().open, false);
});

test('圆桌小队表单、派发、轮询及双视图通过原生对话框工作', async () => {
  let finished = false;
  const h = harness({reply(call, overview) {
    if (call.method === 'POST' && call.url === api + '/squads') {
      const squad = {...call.body, squad_id: 's/1'};
      overview.squads.push(squad);
      return {squad};
    }
    if (call.url === api + '/squads/s%2F1/run') return {run};
    if (call.url === api + '/runs/run%2F1%3F') return finished ? detail : {
      ...detail, run, messages: [contribution], by_agent: [],
    };
  }});
  await h.ui.open({tab: 'squads'});
  assert.equal(h.find('subagent-squad-modal').open, true);
  const form = h.form('squads');
  h.field(form, 'name').value = team.name;
  h.field(form, 'description').value = team.description;
  const mode = h.field(form, 'coordination_mode');
  mode.value = team.coordination_mode;
  await mode.emit('change');
  assert.equal(h.find('ss-rounds').hidden, false);
  for (const member of form.querySelectorAll('[data-ss-member]')) {
    member.checked = true;
    await member.emit('change');
  }
  h.field(form, 'leader_agent_id').value = team.leader_agent_id;
  await form.emit('submit');
  assert.deepEqual(h.call('POST', '/squads').body, team);
  const dispatch = h.form('dispatch');
  h.field(dispatch, 'task').value = run.task;
  await dispatch.emit('submit');
  assert.deepEqual(h.call('POST', '/squads/s%2F1/run').body, {task: run.task, workdir: ''});
  h.call('GET', '/runs/run%2F1%3F');
  assert.equal(h.ui.getState().tab, 'runs');
  assert.equal(h.ui.getState().runId, run.run_id);
  assert.ok(h.action('cancel-run'));
  assert.equal(h.timers.size, 1);
  h.document.querySelector('details').open = true;
  finished = true;
  await h.timers.values().next().value();
  assert.equal(h.timers.size, 0);
  assert.equal(h.action('cancel-run'), undefined);
  assert.equal(h.document.querySelector('details').open, true);
  const transcript = h.find('ss-run-detail').textContent;
  assert.match(transcript, /最终汇总结论.*综合结论/s);
  assert.match(transcript, /第 1 轮 · 独立分析.*独立输出.*第 2 轮 · 互相点评.*第二轮点评.*最终汇总.*小队共识/s);
  assert.ok(transcript.includes('→ 审稿员'));
  assert.ok(transcript.includes('→ ' + unsafe));
  assert.match(transcript, /统计.*gemini-pro.*1200 ms.*210 Token/s);
  assert.equal(h.document.querySelector('img'), null);
  await h.action('view-mode', 'by-agent').emit('click');
  assert.equal(h.ui.getState().view, 'by-agent');
  const grouped = h.find('ss-run-detail').textContent;
  assert.match(grouped, /gemini-pro.*独立输出.*codex-local.*第二轮点评/s);
  await h.action('view-mode', 'transcript').emit('click');
  assert.match(h.find('ss-run-detail').textContent, /小队共识/);
  h.ui.close();
  assert.equal(h.find('subagent-squad-modal'), null);
});

test('顾问展示建议，逐项应用并重新加载智能体和小队', async () => {
  const merge = {name: '综合评估员', role: '评估', provider: 'active', model: 'research-model', system_prompt: '核对数据',
    reasoning_effort: 'high', execution_mode: 'chat', tags: ['评估'], source_agent_ids: ['a/1', 'a2']};
  const h = harness({hostType: 'mount', reply(call, overview) {
    switch (call.url) {
      case api + '/recommend-organization': return {recommendation: {
        source: 'rules', summary: unsafe,
        merge_suggestions: [{...merge, reason: '职责重叠'}],
        squad_suggestions: [{...team, rationale: '相互复核'}],
      }};
      case api + '/apply-merge': {
        const agent = {...merge, agent_id: 'merged'};
        overview.agents = [agent];
        return {agent, archived_ids: merge.source_agent_ids};
      }
      case api + '/apply-squad': {
        const squad = {...team, squad_id: 'new-squad'};
        overview.squads.push(squad);
        return {squad};
      }
    }
  }});
  await h.ui.open({tab: 'advisor'});
  await h.action('recommend').emit('click');
  h.call('POST', '/recommend-organization');
  const result = h.find('ss-main').textContent;
  assert.match(result, /规则启发式.*综合评估员.*职责重叠.*证据复核.*审稿员 · 队长.*相互复核/s);
  assert.ok(result.includes(unsafe));
  assert.equal(h.document.querySelector('img'), null);
  await h.action('apply-squad').emit('click');
  assert.deepEqual(h.call('POST', '/apply-squad').body, team);
  assert.equal(h.action('apply-squad'), undefined);
  assert.equal(h.ui.getState().overview.squads[0].squad_id, 'new-squad');
  await h.action('apply-merge').emit('click');
  assert.deepEqual(h.call('POST', '/apply-merge').body, merge);
  assert.equal(h.action('apply-merge'), undefined);
  assert.equal(h.ui.getState().overview.agents[0].agent_id, 'merged');
  assert.match(h.find('ss-feedback').textContent, /已合并/);
  assert.equal(h.requests.filter(item => item.url === api + '/overview').length, 3);
});

test('发现接口失败仍可打开，宿主挂起与关闭时清除活动运行轮询', async () => {
  const h = harness({hostType: 'mount', reply(call) {
    if (call.url.startsWith('/api/auth/') || call.url.startsWith('/api/cli-agents/')) throw Error('不可用');
    if (call.url === api + '/runs/run%2F1%3F') return {...detail, run};
    if (call.url === api + '/runs/run%2F1%3F/cancel') return {run};
  }});
  await h.ui.open({runId: run.run_id});
  assert.equal(h.ui.getState().tab, 'runs');
  assert.equal(h.timers.size, 1);
  await h.action('cancel-run').emit('click');
  h.call('POST', '/runs/run%2F1%3F/cancel');
  h.lifecycle().onSuspend();
  assert.equal(h.timers.size, 0);
  await h.lifecycle().onResume();
  assert.equal(h.timers.size, 1);
  h.ui.close();
  assert.equal(h.timers.size, 0);
});

test('兼容后端 suggested_* 合并建议字段并格式化数值时间戳', async () => {
  const h = harness({hostType: 'mount', reply(call, overview) {
    if (call.url === api + '/overview') {
      return {...overview, runs: [{...run, started_at: 1796223600.5}]};
    }
    if (call.url === api + '/recommend-organization') {
      return {recommendation: {
        source: 'heuristic',
        summary: '发现可合并子智能体',
        merge_suggestions: [{
          source_agent_ids: ['a/1', 'a2'],
          suggested_name: '文献与审稿一体化',
          suggested_role: '统计 / 复核',
          suggested_system_prompt: '合并后的系统提示词',
          suggested_provider: 'antigravity_cli',
          suggested_model: 'gemini-pro',
          reason: '标签重叠',
        }],
        squad_suggestions: [],
      }};
    }
    if (call.url === api + '/apply-merge') {
      const agent = {...call.body, agent_id: 'ag_merged'};
      overview.agents = [agent];
      return {agent, archived_ids: call.body.source_agent_ids};
    }
  }});
  await h.ui.open({tab: 'advisor'});
  await h.action('recommend').emit('click');
  assert.match(h.find('ss-main').textContent, /文献与审稿一体化.*统计 \/ 复核.*标签重叠/s);
  await h.action('apply-merge').emit('click');
  assert.deepEqual(h.call('POST', '/apply-merge').body, {
    source_agent_ids: ['a/1', 'a2'],
    name: '文献与审稿一体化',
    role: '统计 / 复核',
    system_prompt: '合并后的系统提示词',
    provider: 'antigravity_cli',
    model: 'gemini-pro',
    reasoning_effort: '',
    execution_mode: 'chat',
    tags: [],
  });
  await h.action('tab', 'runs').emit('click');
  const runTime = h.find('ss-run-list').querySelector('time').textContent;
  assert.ok(runTime && !runTime.includes('1796223600'), `expected formatted timestamp, got ${runTime}`);
  h.ui.close();
});
