import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = name => readFileSync(new URL(`../js/${name}.js`, import.meta.url), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const XSS = '<img src=x onerror="alert(1)">';
const JOBS = '/api/cli-agents/jobs';
const LIST = JOBS + '?limit=20';
const FIRST = JOBS + '/first';
const running = {job_id: 'first', agent: 'codex_cli', status: 'running', task: '检查实验'};
const capacity = '并发 Agent 任务已达上限（最多同时运行 2 个），请等待当前任务完成或取消后再试';
const providers = [
  {provider: 'codex_cli', installed: true, default_model: 'gpt-5'},
  {provider: 'claude_code', installed: true, default_model: 'sonnet'},
  {provider: 'minimax_code', installed: false, default_model: 'MiniMax-M3.1-Flash'},
];
const cliStatus = active => ({status: 'ok', active_provider: active, using_cli_agent: providers.some(a => a.provider === active),
  agents: providers.map(agent => ({...agent, active: agent.provider === active}))});

Object.defineProperties(Element.prototype, {
  firstChild: {get() { return this.children[0] ?? null; }},
  nextSibling: {get() {
    const siblings = this.parentNode?.children;
    return siblings?.[siblings.indexOf(this) + 1] ?? null;
  }},
  isConnected: {get() { return this.tag === 'document' || !!this.parentNode?.isConnected; }},
});
Element.prototype.insertBefore = function (node, before) {
  if (node === before) return node;
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};
Element.prototype.contains = function (node) { return node === this || walk(this).includes(node); };
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };

function harness(html = '', answer = async url => { throw new Error(url); }) {
  const document = new Element('document');
  document.innerHTML = `<head></head><body>${html}</body>`;
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.documentElement = {clientWidth: 1200};
  document.readyState = 'loading';
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const calls = [], intervals = new Map(), timers = new Map(), toasts = [], storage = new Map();
  const window = {
    addEventListener() {},
    ResearchShell: {toast: (...message) => toasts.push(message)},
    localStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
  };
  const context = ensureUtilInContext(vm.createContext({
    window, document, console, AbortController,
    setTimeout: (fn, delay) => { const id = Symbol(); timers.set(id, {fn, delay}); return id; },
    clearTimeout: id => timers.delete(id),
    setInterval: (fn, delay) => { const id = Symbol(); intervals.set(id, {fn, delay}); return id; },
    clearInterval: id => intervals.delete(id),
    fetch: (url, init = {}) => {
      const call = {url, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null, signal: init.signal};
      calls.push(call);
      return answer(url, call);
    },
  }));
  const load = name => vm.runInContext(source(name), context, {filename: name + '.js'});
  load('agent-hub');
  return {document, window, hub: window.AgentHub, el: document.getElementById, calls, intervals, timers, toasts, storage, load};
}

test('运行胶囊明确区分软件和模型并保留真实观测状态', () => {
  const {formatRuntimeBadge} = harness().hub;
  for (const [provider, software] of [
    ['minimax_code', 'MiniMax Code (mcode CLI)'], ['claude_code', 'Claude Code (claude CLI)'],
    ['codex_cli', 'Codex CLI'], ['ollama', '本机 Ollama'], ['llama_cpp', '本机 llama.cpp'],
    ['anthropic', 'Anthropic API'], ['openai', 'OpenAI 兼容 API'], ['custom', 'custom'],
  ]) {
    const badge = formatRuntimeBadge({
      provider, model: 'research-model', available: true,
      runtime: {
        provider, model: 'research-model', status: 'ok', reachable: true,
        evidence: 'generation', checked_at: 1700000000, age_seconds: 2, ttl_seconds: 90,
      },
    });
    assert.equal(badge.software, software);
    assert.equal(badge.model, 'research-model');
    assert.equal(badge.shortLabel, software + ' · research-model');
    assert.ok(badge.healthy);
    assert.match(badge.tooltip, /research-model/);
    assert.equal(formatRuntimeBadge({provider, model: 'research-model', available: true}).healthy, false);
    assert.equal(formatRuntimeBadge({
      provider, model: 'research-model', available: true,
      runtime: {provider, model: 'research-model', status: 'ok', reachable: true, evidence: 'directory'},
    }).healthy, false);
  }
  assert.equal(formatRuntimeBadge().software, '未配置引擎');
  assert.equal(formatRuntimeBadge({provider: 'unknown'}).model, '模型未确认');
  assert.equal(formatRuntimeBadge({provider: 'unknown'}).degraded, true);
  assert.equal(formatRuntimeBadge({provider: 'ollama', model: 'qwen', runtime: {reachable: null}, available: false}).healthy, false);
  assert.equal(formatRuntimeBadge({provider: 'ollama', model: 'qwen', available: false}).degraded, true);
  assert.equal(formatRuntimeBadge({provider: 'ollama', model: 'qwen'}, cliStatus('codex_cli')).model, 'gpt-5');
  assert.equal(formatRuntimeBadge({provider: 'codex_cli', model: 'custom-model'}, cliStatus('codex_cli')).model, 'custom-model');
});

test('Token 格式化保留紧凑而稳定的单位', () => {
  const {formatTokenCount} = harness().hub;
  for (const [number, expected] of [[0, '0'], [842, '842'], [1000, '1k'], [12400, '12.4k'], [1850000, '1.85M'], [NaN, '0']]) {
    assert.equal(formatTokenCount(number), expected);
  }
});

test('接力请求校验目标，补充说明保留为 JSON 文本', () => {
  const {buildHandoffPayload, escapeHtml} = harness().hub;
  const job = {agent: 'codex_cli'};
  assert.throws(() => buildHandoffPayload(job, '   '), /请选择接力/);
  assert.throws(() => buildHandoffPayload(job, 'codex_cli'), /不同的接力/);
  assert.equal(buildHandoffPayload(job, 'codex_cli', '', {allowSameAgent: true}).target_agent, 'codex_cli');
  const note = '保留第一行\n' + XSS;
  assert.deepEqual({...buildHandoffPayload(job, ' claude_code ', note)}, {target_agent: 'claude_code', extra_instruction: note});
  assert.equal(escapeHtml(`<>&"'`), '&lt;&gt;&amp;&quot;&#39;');
});

test('缺少顶栏时安静退出，挂载后保留面包屑顺序及模型纯文本', async () => {
  const headless = harness();
  assert.equal(headless.hub.mountTopbar(), null);
  await headless.hub.refreshTopbar();
  assert.equal(headless.calls.length, 0);

  let active = 'codex_cli';
  const h = harness('<header id="tabbar"><span class="shell-breadcrumb"></span><button id="act-chat">聊天</button></header>',
    async (url, call) => {
      if (url === '/api/chat/status') return response({provider: active, model: active === 'codex_cli' ? XSS : 'sonnet'});
      if (url === '/api/cli-agents/status') return response(cliStatus(active));
      if (url === '/api/cli-agents/activate') {
        active = call.body.provider;
        return response({status: 'ok', active_provider: active, model: 'sonnet'});
      }
      throw new Error(url);
    });
  const pill = h.hub.mountTopbar();
  assert.equal(h.hub.mountTopbar(), pill);
  assert.equal(h.document.querySelectorAll('#agent-hub-styles').length, 1);
  const styles = h.el('agent-hub-styles').textContent;
  assert.match(styles, /#tabbar\s*\{[^}]*min-height:58px; height:auto/);
  assert.match(styles, /max-width:min\(260px, 46vw\)/);
  assert.equal(h.el('tabbar').children[1], pill);
  await h.hub.refreshTopbar({model: {data: {provider: 'codex_cli', model: XSS}}});
  assert.equal(h.calls.filter(call => call.url === '/api/chat/status').length, 0);
  assert.match(pill.textContent, /Codex CLI · <img/);
  assert.ok(pill.title.includes(XSS));
  assert.equal(pill.querySelector('img'), null);

  await pill.emit('click');
  const popover = h.el('agent-hub-runtime-popover');
  assert.equal(popover.hidden, false);
  assert.equal(popover.querySelector('img'), null);
  assert.ok(popover.textContent.includes(XSS));
  assert.equal(popover.querySelectorAll('[data-ah-activate]').length, 2);
  const claude = popover.querySelectorAll('[data-ah-activate]').find(node => node.dataset.ahActivate === 'claude_code');
  await claude.emit('click');
  const switched = h.calls.find(call => call.method === 'POST');
  assert.deepEqual(switched.body, {provider: 'claude_code'});
  assert.match(pill.textContent, /Claude Code \(claude CLI\) · sonnet/);
  assert.match(h.toasts[0][0], /已切换至 Claude Code/);
  await h.document.emit('keydown', {key: 'Escape'});
  assert.equal(popover.hidden, true);
  assert.equal(pill['aria-expanded'], 'false');
});

const usage = {
  status: 'ok',
  totals: {calls: 5, total_tokens: 12400, exact_calls: 4, estimated_calls: 1},
  by_agent: [{caller_agent: 'agent_hub:codex_cli', label: 'Codex CLI ' + XSS, calls: 5,
    input_tokens: 8000, output_tokens: 4000, thinking_tokens: 400, total_tokens: 12400}],
  by_model: [
    {software_runtime: 'codex_cli', model_name: XSS, calls: 3, total_tokens: 10000},
    {software_runtime: 'claude_code', model_name: XSS, calls: 1, total_tokens: 2000},
    {software_runtime: 'codex_cli', model_name: 'gpt-5', calls: 1, total_tokens: 400},
  ],
  by_project: [{project_id: 'p1', project_title: XSS, calls: 5, total_tokens: 12400}],
  preferences: {top_model: XSS, top_software: 'codex_cli', summary: '偏好总结 ' + XSS},
};

test('用量 HTML 拆出 Agent Token、计量来源、模型和软件排行，并转义所有名称', () => {
  const h = harness();
  const html = h.hub.renderAnalyticsHtml(usage);
  const box = new Element();
  box.innerHTML = html;
  assert.match(box.textContent, /Codex CLI/);
  assert.match(box.textContent, /Input 8k · Output 4k · Thinking 400/);
  assert.match(box.textContent, /精确计量 \/ 估算（调用）4 \/ 1/);
  assert.match(box.textContent, /偏好总结/);
  assert.match(html, /<td>4<\/td><td>80%<\/td>/);
  assert.match(box.textContent, /各课题累计消耗/);
  assert.ok(!html.includes(XSS));
  assert.ok(box.textContent.includes(XSS));
  assert.equal(box.querySelector('img'), null);
});

test('用量范围与课题过滤发出对应请求，只有确认才清空全部记录', async () => {
  const h = harness('', async url => url.endsWith('/clear') ? response({status: 'ok', deleted: 5}) : response(usage));
  await h.hub.openAnalytics({projectId: 'p1', projectTitle: XSS});
  assert.equal(h.calls[0].url, '/api/analytics/usage?days=30&project_id=p1');
  const dialog = h.el('agent-hub-analytics');
  assert.equal(dialog.querySelector('img'), null);
  const range = dialog.querySelectorAll('[data-ah-days]').find(node => node.dataset.ahDays === '7');
  await range.emit('click');
  assert.equal(h.calls.at(-1).url, '/api/analytics/usage?days=7&project_id=p1');
  const filter = h.el('ah-project-filter');
  filter.checked = false;
  await filter.emit('change');
  assert.equal(h.calls.at(-1).url, '/api/analytics/usage?days=7');
  const clear = h.el('ah-clear-usage');
  h.window.confirm = () => false;
  await clear.emit('click');
  assert.ok(h.calls.every(call => call.method === 'GET'));
  h.window.confirm = message => { assert.match(message, /所有日期和所有课题/); return true; };
  await clear.emit('click');
  assert.equal(h.calls.filter(call => call.method === 'POST' && call.url.endsWith('/clear')).length, 1);
  assert.match(h.el('ah-usage-status').textContent, /记录已清空/);
});

test('课题任务保留目录和只读权限，正确轮询终态、展示回执并派发接力', async () => {
  const list = '/api/cli-agents/jobs';
  const task = {job_id: 'first', agent: 'codex_cli', model: XSS, task: XSS, status: 'running', elapsed_s: 1};
  let jobs = [], rejectDispatch = true, holdList = false;
  const h = harness('', async (url, call) => {
    if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
    if (url === list + '?limit=20&project_id=p1') {
      if (holdList) return new Promise((_, reject) => call.signal.addEventListener('abort', () => reject(new Error('aborted'))));
      return response({status: 'ok', active_count: jobs.filter(job => job.status === 'running').length, jobs});
    }
    if (url === list && call.method === 'POST') {
      if (rejectDispatch) return response({detail: '后台 Agent 任务已满'}, 429);
      jobs = [task];
      return response({status: 'ok', job: task});
    }
    if (url === list + '/first') return response({status: 'ok', job: jobs.find(job => job.job_id === 'first')});
    if (url === list + '/first/handoff') {
      const job = {...task, job_id: 'second', agent: 'claude_code', handoff_from_job_id: 'first'};
      jobs.unshift(job);
      return response({status: 'ok', job});
    }
    if (url === list + '/second/cancel') {
      jobs[0] = {...jobs[0], status: 'cancelled'};
      return response({status: 'ok', job: jobs[0]});
    }
    throw new Error(url);
  });
  await h.hub.openStudio({projectId: 'p1', projectTitle: XSS, defaultWorkdir: '/repo/default'});
  const form = h.el('ah-dispatch');
  const workdir = h.el('ah-workdir');
  assert.equal(workdir.value, '/repo/default');
  workdir.value = '/repo/p1';
  await workdir.emit('input');
  assert.equal(h.storage.get('ra_project_workdir_p1'), '/repo/p1');
  const template = form.querySelector('[data-ah-template]');
  await template.emit('click');
  const prompt = h.el('ah-task').value;
  assert.match(prompt, /独立审查/);
  await form.emit('submit');
  assert.equal(h.el('ah-dispatch-status').textContent, capacity);
  assert.match(h.el('ah-task').value, /独立审查/);
  rejectDispatch = false;
  await form.emit('submit');
  await settle();
  const dispatch = h.calls.find(call => call.url === list);
  assert.deepEqual(dispatch.body, {
    agent: 'codex_cli', task: prompt, project_id: 'p1', workdir: '/repo/p1', allow_write: false,
  });
  assert.equal(h.intervals.size, 1);
  const poll = [...h.intervals.values()][0];
  assert.equal(poll.delay, 2500);
  const dialog = h.el('agent-hub-studio');
  assert.match(dialog.textContent, /运行中/);
  jobs = [{...task, status: 'done', output: XSS, stderr: XSS,
    git_receipt: {is_git_repo: true, branch: 'main', changed_files: [XSS]},
    usage: {total_tokens: 842, source: 'exact_cli_json'}}];
  await poll.fn();
  assert.equal(h.intervals.size, 0);
  const card = dialog.querySelector('.ah-job');
  assert.match(card.textContent, /已完成.*842 Token · 精确计量/s);
  assert.ok(card.querySelector('.ah-files').textContent.includes(XSS));
  const viewer = card.querySelector('details');
  viewer.open = true;
  await viewer.emit('toggle');
  assert.ok(h.calls.some(call => call.url === list + '/first'));
  assert.equal(dialog.querySelector('img'), null);
  assert.ok(viewer.querySelector('pre').textContent.includes(XSS));

  const selector = card.querySelector('select');
  selector.value = 'claude_code';
  await selector.emit('change');
  card.querySelector('[data-ah-instruction]').value = XSS;
  await card.querySelector('[data-ah-handoff]').emit('click');
  await settle();
  const handoff = h.calls.find(call => call.url.endsWith('/first/handoff'));
  assert.deepEqual(handoff.body, {target_agent: 'claude_code', extra_instruction: XSS, allow_write: false});
  const second = dialog.querySelector('.ah-job');
  assert.match(second.textContent, /来源任务 first/);
  await second.querySelector('[data-ah-cancel]').emit('click');
  await settle();
  assert.match(second.textContent, /已取消/);
  assert.equal(h.intervals.size, 0);

  jobs = [{...task, job_id: 'third'}];
  await h.el('ah-refresh-jobs').emit('click');
  await settle();
  const resumedPoll = [...h.intervals.values()][0];
  holdList = true;
  const pending = resumedPoll.fn();
  const read = h.calls.at(-1);
  await dialog.querySelector('[data-ah-close]').emit('click');
  await pending;
  assert.equal(h.el('agent-hub-studio'), null);
  assert.equal(read.signal.aborted, true);
  assert.equal(h.intervals.size, 0);
});

test('迟到的运行中快照不能撤回取消或终态，摘要保留完整详情', async () => {
  const cancelling = {...running, status: 'cancelling'};
  const done = {...running, status: 'done', output: '完整实验输出', stderr: '完整标准错误', thinking: '完整思考记录',
    git_receipt: {is_git_repo: true, branch: 'main', changed_files: ['report.txt', 'data.csv'], diff_stat: '完整变更统计'}};
  const delayedDetail = deferred(), delayedList = deferred();
  let readJob = () => delayedDetail.promise;
  let readList = () => response({active_count: 1, jobs: [running]});
  const h = harness('', async url => {
    if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
    if (url === LIST) return readList();
    if (url === FIRST) return readJob();
    if (url === FIRST + '/cancel') return response({job: cancelling});
    throw new Error(url);
  });
  await h.hub.openStudio();
  const card = h.el('ah-jobs').querySelector('.ah-job');
  const state = card.querySelector('.ah-state');
  const details = card.querySelector('details');
  details.open = true;
  const toggled = details.emit('toggle');
  await card.querySelector('[data-ah-cancel]').emit('click');
  await settle();
  assert.equal(state.textContent, '取消中');

  readJob = () => response({job: cancelling});
  delayedDetail.resolve(response({job: {...running, output: '迟到的运行中详情'}}));
  await toggled;
  await settle();
  assert.equal(state.textContent, '取消中');
  assert.doesNotMatch(details.textContent, /迟到的运行中详情/);

  readList = () => delayedList.promise;
  const pending = [...h.intervals.values()][0].fn();
  readJob = () => response({job: done});
  await details.emit('toggle');
  assert.equal(state.textContent, '已完成');
  delayedList.resolve(response({active_count: 1, jobs: [{...running, output: '', git_receipt: null}]}));
  await pending;
  assert.equal(h.intervals.size, 0);
  assert.equal(state.textContent, '已完成');
  assert.match(details.textContent, /完整实验输出/);
  assert.match(card.querySelector('.ah-files').textContent, /report\.txt.*data\.csv/);

  readList = () => response({active_count: 0, jobs: [{
    ...running, status: 'done', output: '实验', stderr: '', git_receipt: {changed_files: ['report.txt'], diff_stat: '变更'},
  }]});
  await h.el('ah-refresh-jobs').emit('click');
  await settle();
  assert.match(details.textContent, /完整实验输出.*完整思考记录.*完整标准错误.*完整变更统计/s);
  assert.match(card.querySelector('.ah-files').textContent, /report\.txt.*data\.csv/);

  readJob = () => response({job: {...running, output: '', git_receipt: null}});
  await details.emit('toggle');
  assert.equal(state.textContent, '已完成');
  assert.match(details.textContent, /完整实验输出/);
  assert.match(card.querySelector('.ah-files').textContent, /report\.txt.*data\.csv/);
});

for (const [name, newer, older] of [
  ['seq', {seq: 8}, {seq: 7}],
  ['updated_at', {updated_at: '2026-11-30T00:00:02Z'}, {updated_at: '2026-11-30T00:00:01Z'}],
]) {
  test(`同一生命周期阶段拒绝 ${name} 较旧的列表和详情`, async () => {
    const done = {...running, ...newer, status: 'done', output: '最新回执'};
    const stale = {...running, ...older, status: 'failed', output: '过时的结果不应当覆盖当前输出'};
    let listJob = done, detailJob = stale;
    const h = harness('', async url => {
      if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
      if (url === LIST) return response({jobs: [listJob]});
      if (url === FIRST) return response({job: detailJob});
      throw new Error(url);
    });
    await h.hub.openStudio();
    listJob = {...done, [name]: null, output: ''};
    await h.el('ah-refresh-jobs').emit('click');
    await settle();
    listJob = stale;
    await h.el('ah-refresh-jobs').emit('click');
    await settle();
    const card = h.el('ah-jobs').querySelector('.ah-job');
    const details = card.querySelector('details');
    details.open = true;
    await details.emit('toggle');
    assert.equal(card.querySelector('.ah-state').textContent, '已完成');
    assert.match(details.textContent, /最新回执/);
    assert.doesNotMatch(details.textContent, /过时的结果/);
    detailJob = {...done, output: '同版本的完整详情'};
    await details.emit('toggle');
    assert.match(details.textContent, /同版本的完整详情/);
  });
}

test('缺少服务端版本的同阶段响应按请求顺序合并', async () => {
  const delayed = deferred();
  let current = {...running, status: 'done', output: '初始结果'};
  let details = () => delayed.promise;
  const h = harness('', async url => {
    if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
    if (url === LIST) return response({jobs: [current]});
    if (url === FIRST) return details();
    throw new Error(url);
  });
  await h.hub.openStudio();
  const card = h.el('ah-jobs').querySelector('.ah-job');
  const viewer = card.querySelector('details');
  viewer.open = true;
  const toggled = viewer.emit('toggle');
  current = {...current, output: '新版结果'};
  await h.el('ah-refresh-jobs').emit('click');
  await settle();
  details = () => response({job: current});
  delayed.resolve(response({job: {...current, status: 'failed', output: '旧结果'}}));
  await toggled;
  await settle();
  assert.equal(card.querySelector('.ah-state').textContent, '已完成');
  assert.match(viewer.textContent, /新版结果/);
  assert.doesNotMatch(viewer.textContent, /旧结果/);
});

test('关闭和重新打开协同台后，旧 toggle 与派发回执不再更新控件', async () => {
  const delayedDetail = deferred(), delayedDispatch = deferred();
  const done = {...running, status: 'done'};
  const h = harness('', async (url, call) => {
    if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
    if (url.startsWith(LIST)) return response({jobs: [done, {...done, job_id: 'second'}]});
    if (url === FIRST) return delayedDetail.promise;
    if (url === JOBS && call.method === 'POST') return delayedDispatch.promise;
    throw new Error(url);
  });
  await h.hub.openStudio();
  const studio = h.el('agent-hub-studio');
  const [details, queuedToggle] = studio.querySelectorAll('details');
  const form = h.el('ah-dispatch'), task = h.el('ah-task'), submit = h.el('ah-submit');
  const notice = h.el('ah-dispatch-status');
  task.value = '关闭时仍在派发';
  details.open = true;
  const toggled = details.emit('toggle');
  const read = h.calls.at(-1);
  const dispatching = form.emit('submit');
  assert.equal(submit.textContent, '正在派发…');

  studio.close();
  const before = h.calls.length;
  queuedToggle.open = true;
  await queuedToggle.emit('toggle');
  assert.equal(h.calls.length, before);
  await studio.emit('close');
  assert.equal(read.signal.aborted, true);
  await h.hub.openStudio({projectId: 'next'});

  delayedDetail.resolve(response({job: {...done, output: '旧详情'}}));
  delayedDispatch.resolve(response({job: {...running, job_id: 'late'}}));
  await Promise.all([toggled, dispatching]);
  assert.doesNotMatch(details.textContent, /旧详情/);
  assert.equal(task.value, '关闭时仍在派发');
  assert.equal(notice.textContent, '');
  assert.equal(submit.textContent, '正在派发…');
  assert.equal(submit.disabled, true);
  assert.equal(h.el('ah-submit').textContent, '派发任务');
  assert.equal(h.el('ah-jobs').querySelectorAll('.ah-job').length, 2);
  assert.equal(h.intervals.size, 0);
});

test('接力仅对终态开放，409 刷新源任务，429 解释全局并发上限', async () => {
  const conflict = '源任务仍在运行中，请等待结束或先取消后再发起跨 Agent 接力';
  let current = running, handoffs = 0;
  const h = harness('', async url => {
    if (url.endsWith('/status')) return response(cliStatus('codex_cli'));
    if (url === LIST) return response({jobs: [current]});
    if (url === FIRST) return response({job: {...current, output: '刚刷新的源任务输出'}});
    if (url === FIRST + '/handoff') {
      if (++handoffs === 1) {
        current = running;
        return response({detail: conflict}, 409);
      }
      return response({detail: '后台 Agent 任务已满'}, 429);
    }
    throw new Error(url);
  });
  await h.hub.openStudio();
  const card = h.el('ah-jobs').querySelector('.ah-job');
  const handoff = card.querySelector('[data-ah-handoff]');
  const target = card.querySelector('select');
  const notice = card.querySelector('.ah-card-status');
  const poll = [...h.intervals.values()][0].fn;
  for (const status of ['running', 'cancelling']) {
    current = {...running, status};
    await poll();
    assert.equal(handoff.title, '请等待任务结束或先取消后再发起接力');
    assert.ok([handoff, target, card.querySelector('[data-ah-instruction]'), card.querySelector('[data-ah-write]')]
      .every(control => control.disabled));
    await handoff.events.click[0]();
    assert.equal(handoffs, 0);
  }
  current = {...running, status: 'done'};
  await poll();
  target.value = 'claude_code';
  await target.emit('change');
  assert.equal(handoff.disabled, false);
  assert.equal(handoff.title, '');

  await handoff.emit('click');
  assert.deepEqual(h.calls.slice(-2).map(({url, method}) => [url, method]), [
    [FIRST + '/handoff', 'POST'], [FIRST, 'GET'],
  ]);
  assert.equal(notice.textContent, conflict);
  assert.equal(card.querySelector('.ah-state').textContent, '已完成');
  assert.equal(handoff.disabled, true);
  await handoff.events.click[0]();
  assert.equal(handoffs, 1);

  current = {...running, status: 'done'};
  await [...h.intervals.values()][0].fn();
  await settle();
  assert.match(card.querySelector('details').textContent, /刚刷新的源任务输出/);
  assert.equal(handoff.disabled, false);
  await handoff.emit('click');
  assert.equal(notice.textContent, capacity);
  assert.equal(handoffs, 2);
});

test('回答观测到期时顶栏立即撤回健康状态，CLI 探测有独立超时', async () => {
  const cliProbe = deferred();
  let probes = 0;
  const model = {provider: 'ollama', model: 'qwen', base_url: 'http://localhost:11434', configured: true,
    reachable: true, available: true};
  model.runtime = {...model, status: 'ok', evidence: 'generation', reason: '最近生成成功', checked_at: 1700000000,
    age_seconds: 2, ttl_seconds: 90};
  const h = harness('<header id="tabbar"></header><div id="research-home"></div>', async url => {
    if (url === '/api/chat/status') return response(model);
    if (url === '/api/cli-agents/status') return ++probes === 1 ? response(cliStatus('ollama')) : cliProbe.promise;
    return response({status: 'ok'});
  });
  h.load('research-shell');
  await h.window.ResearchShell.refresh();
  await settle();
  const pill = h.el('shell-runtime-pill');
  assert.equal(pill.dataset.health, 'healthy');
  assert.match(pill.title, /最近生成成功/);
  const deadline = [...h.timers.values()].find(timer => timer.delay === 88000);
  assert.ok(deadline);
  deadline.fn();
  assert.equal(pill.dataset.health, 'unknown');
  assert.match(pill.title, /观测已过期/);
  assert.match(h.el('shell-capabilities').textContent, /上次生成观测已过期/);
  assert.ok([...h.timers.values()].some(timer => timer.delay === 20000));
  cliProbe.resolve(response(cliStatus('ollama')));
  await settle();
  assert.equal(pill.dataset.health, 'unknown');
  assert.equal(h.calls.filter(call => call.url === '/api/chat/status').length, 1);
});

test('课题工作台接入当前项目，Today 按钮和壳层状态刷新接到协同台', async () => {
  const id = 'b'.repeat(32), title = '复现实验';
  const project = {id, title, objective: '固定预算', stage: 'experiment', status: 'active', revision: 1, tasks: []};
  const h = harness('<div id="project-host"></div><div id="research-home"></div>', async url => {
    if (url.endsWith('?include_archived=true')) return response({status: 'ok', projects: [project]});
    if (url === '/api/research-projects/' + id) return response({status: 'ok', project});
    if (url === '/api/research-projects') return response({status: 'ok', projects: [project]});
    return response({status: 'ok'});
  });
  const opened = [];
  h.window.AgentHub = {
    openStudio: data => opened.push({...data}),
    openAnalytics: () => opened.push('analytics'),
    refreshTopbar: data => opened.push(data.projects?.rows?.[0]?.id),
  };
  h.window.Chat = {setActivity() {}, toast() {}};
  h.load('research-projects');
  const host = h.el('project-host');
  await h.window.ProjectWorkbench.refresh(host);
  await host.querySelectorAll('[data-rp-action]').find(node => node.dataset.rpAction === 'select').emit('click');
  const entry = host.querySelectorAll('[data-rp-action]').find(node => node.dataset.rpAction === 'agent-hub');
  assert.ok(entry);
  await entry.emit('click');
  assert.deepEqual(opened[0], {projectId: id, projectTitle: title});

  h.load('research-shell');
  await h.document.emit('DOMContentLoaded');
  await h.window.ResearchShell.refresh();
  const analytics = h.el('research-home').querySelectorAll('[data-home-action]').find(node => node.dataset.homeAction === 'copilot-analytics');
  assert.ok(analytics);
  await analytics.emit('click');
  assert.deepEqual(opened, [{projectId: id, projectTitle: title}, id, 'analytics']);
});
