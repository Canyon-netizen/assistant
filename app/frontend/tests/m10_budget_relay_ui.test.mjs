import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
process.env.TZ = 'Asia/Shanghai';

const source = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const API = '/api/runtime';
const XSS = '<img src=x onerror="alert(1)">';
const initialChain = [
  {provider: 'minimax_code', model: XSS}, {provider: 'claude_code', model: 'sonnet'},
];
const initialQuota = {
  provider: 'minimax_code', label: 'MiniMax', cycle_total_tokens: 1000000, used_tokens: 200000,
  remaining_tokens: 800000, reset_at_iso: '2030-11-30T23:00:00+08:00', reset_due: false,
};
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const clone = data => JSON.parse(JSON.stringify(data));
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

// 扩充共用 DOM 装置所缺的原生表单选择器、焦点和 dialog。
function matches(node, selector) {
  const tag = selector.match(/^[a-z][a-z0-9-]*/)?.[0];
  if (tag && node.tag !== tag) return false;
  if (selector.startsWith('#')) return node.id === selector.slice(1);
  if (selector.startsWith('.')) return node.className.split(' ').includes(selector.slice(1));
  return [...selector.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, key, value]) => {
    const attr = key.startsWith('data-') ?
      node.dataset[key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] : node[key];
    return value === undefined ? attr !== undefined : attr === value;
  });
}
Element.prototype.querySelectorAll = function (selector) {
  return walk(this).filter(node => selector.split(',').some(part => matches(node, part.trim())));
};
Element.prototype.closest = function (selector) {
  for (let node = this; node; node = node.parentNode) if (matches(node, selector)) return node;
  return null;
};
Element.prototype.contains = function (node) { return this === node || walk(this).includes(node); };
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.removeAttribute = function (key) { delete this[key]; };
Element.prototype.showModal = function () { this.open = true; };
Element.prototype.close = function () { this.open = false; };
Object.defineProperties(Element.prototype, {
  firstChild: {get() { return this.children[0] ?? null; }},
  nextSibling: {get() {
    const siblings = this.parentNode?.children;
    return siblings?.[siblings.indexOf(this) + 1] ?? null;
  }},
  isConnected: {get() { return this.tag === 'document' || this.parentNode?.isConnected === true; }},
});
Element.prototype.insertBefore = function (node, before) {
  if (!before) return this.appendChild(node);
  node.remove();
  this.children.splice(this.children.indexOf(before), 0, node);
  node.parentNode = this;
  return node;
};

function harness(answer = async () => response({provider_chain: [], provider_quotas: []}), withHub = false) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><header id="tabbar"><span class="shell-breadcrumb"></span>' +
    (withHub ? '' : '<button id="shell-runtime-pill"></button>') + '<button id="act-chat"></button></header></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.documentElement = {clientWidth: 1200};
  document.readyState = 'loading';
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const calls = [], timeouts = new Map(), intervals = new Map();
  const window = {addEventListener() {}};
  const context = ensureUtilInContext(vm.createContext({
    window, document, AbortController,
    setTimeout: (fn, delay) => { const key = Symbol(); timeouts.set(key, {fn, delay}); return key; },
    clearTimeout: key => timeouts.delete(key),
    setInterval: (fn, delay) => { const key = Symbol(); intervals.set(key, {fn, delay}); return key; },
    clearInterval: key => intervals.delete(key),
    fetch: async (url, init = {}) => {
      const call = {url, method: init.method ?? 'GET', body: init.body ? JSON.parse(init.body) : null, signal: init.signal};
      calls.push(call);
      if (url === '/api/cli-agents/status') return response({agents: []});
      if (url === '/api/chat/status') return response({provider: 'minimax_code', model: 'minimax'});
      return answer(call);
    },
  }));
  if (withHub) vm.runInContext(source('js/agent-hub.js'), context);
  vm.runInContext(source('js/budget-relay.js'), context);
  const ui = window.BudgetRelayUI;
  const find = selector => document.querySelector(selector);
  const action = name => find('[data-br-action="' + name + '"]');
  const form = name => find('#br-' + name);
  const input = (formName, key) => form(formName).querySelector('[name="' + key + '"]');
  const submit = name => form(name).emit('submit');
  const enter = async (formName, key, value) => {
    const node = input(formName, key);
    node.value = value;
    await node.emit('input');
  };
  const preview = async () => {
    const entry = [...timeouts.values()].find(timer => timer.delay === 260);
    if (entry) await entry.fn();
  };
  return {document, window, ui, calls, timeouts, intervals, find, action, input, submit, enter, preview};
}

test('加载顺序保持文件索引依赖，预算脚本紧接 Agent Hub', () => {
  const html = source('index.html');
  assert.match(html, /\/static\/js\/agent-hub\.js" defer><\/script>\s*<script src="\/static\/js\/budget-relay\.js" defer>/);
  assert.match(html, /\/static\/js\/files-index\.js" defer><\/script>\s*<script src="\/static\/js\/research-shell\.js" defer>/);
});

test('预算载荷按模式清理旧字段并严格校验上限、比例和截止时间', () => {
  const {buildPolicyPayload} = harness().ui;
  const standard = {mode: 'standard', role: 'orchestrator', max_tokens_total: null, max_quota_ratio: null,
    deadline_iso: null, landing_reserve_ratio: 0.1, max_stagnant_rounds: 2};
  assert.deepEqual(clone(buildPolicyPayload({max_tokens_total: '2000', deadline_iso: '过期值'})), standard);
  assert.deepEqual(clone(buildPolicyPayload({mode: 'capped', max_tokens_total: '50000', max_quota_ratio: '0.25'})),
    {...standard, mode: 'capped', max_tokens_total: 50000, max_quota_ratio: 0.25});
  assert.deepEqual(clone(buildPolicyPayload({mode: 'deadline_explore', role: 'sut', max_tokens_total: '50000',
    deadline_iso: '2030-11-30T23:00:00+08:00', landing_reserve_ratio: 0, max_stagnant_rounds: '4'})),
  {...standard, role: 'sut', mode: 'deadline_explore', deadline_iso: '2030-11-30T15:00:00.000Z',
    landing_reserve_ratio: 0, max_stagnant_rounds: 4});
  for (const invalid of ['', '0', '2.5', 'Infinity', '9007199254740992']) {
    assert.throws(() => buildPolicyPayload({mode: 'capped', max_tokens_total: invalid}), /Token 上限/);
  }
  for (const invalid of [0, 0.009, 1.01, NaN]) {
    assert.throws(() => buildPolicyPayload({mode: 'capped', max_quota_ratio: invalid}), /额度比例/);
  }
  for (const invalid of ['2030-02-30T08:00:00Z', '2030-11-30', '2030-11-30T24:00:00Z']) {
    assert.throws(() => buildPolicyPayload({mode: 'deadline_explore', deadline_iso: invalid}), /探索截止时间/);
  }
});

test('限时预设按本地时间构造，顶栏摘要反映已保存模式和 SUT 锁定', () => {
  const {deadlinePreset, formatBudgetBadge} = harness().ui;
  const now = new Date(2030, 11, 31, 13, 27, 5);
  assert.equal(Date.parse(deadlinePreset('2h', now)) - +now, 7200000);
  assert.equal(Date.parse(deadlinePreset('6h', now)) - +now, 21600000);
  assert.equal(deadlinePreset('tonight', now), new Date(2030, 11, 31, 23).toISOString());
  assert.equal(deadlinePreset('tomorrow', now), new Date(2031, 0, 1, 8).toISOString());
  assert.equal(formatBudgetBadge({}), '⚡ 预算·接力');
  assert.equal(formatBudgetBadge({active_budget_policy: {mode: 'capped', max_tokens_total: 50000}}), '🎯 限额 50k');
  assert.equal(formatBudgetBadge({active_budget_policy: {mode: 'capped', max_quota_ratio: 0.25}}), '🎯 限额 25%');
  assert.equal(formatBudgetBadge({active_budget_policy: {mode: 'deadline_explore', deadline_iso: deadlinePreset('tonight', now)}}),
    '🚀 探索至 23:00');
  assert.equal(formatBudgetBadge({active_budget_policy: {mode: 'capped', role: 'sut'}}), '🔒 SUT 锁定');
});

test('额度快照区分四种健康状态，接力写入保留顺序与真实额度字段', () => {
  const {providerHealth, buildRelayPayload} = harness().ui;
  const status = {provider_quotas: [initialQuota], health: {
    minimax_code: {quota_state: 'available', circuit_open: false},
    claude_code: {quota_state: 'exhausted', circuit_open: false},
    codex_cli: {quota_state: 'available', circuit_open: true},
  }};
  const now = Date.parse('2030-11-30T00:00:00Z');
  assert.equal(providerHealth(status, 'minimax_code', now).text, '可用');
  assert.equal(providerHealth(status, 'minimax_code', now).detail, '剩余 800,000 Token');
  assert.equal(providerHealth(status, 'claude_code', now).text, '额度耗尽');
  assert.equal(providerHealth(status, 'codex_cli', now).text, '熔断冷却中');
  assert.equal(providerHealth(status, 'ollama', now).text, '未知');
  assert.equal(providerHealth(status, 'minimax_code', Date.parse('2030-12-01T00:00:00Z')).text, '未知');
  assert.deepEqual(clone(buildRelayPayload(initialChain, [initialQuota])), {
    provider_chain: initialChain, provider_quotas: [{
      provider: 'minimax_code', label: 'MiniMax', cycle_total_tokens: 1000000, used_tokens: 200000,
      reset_at_iso: initialQuota.reset_at_iso,
    }],
  });
  assert.throws(() => buildRelayPayload([initialChain[0], {...initialChain[0], provider: ' MINIMAX_CODE '}], []), /须唯一/);
  assert.throws(() => buildRelayPayload([], [{...initialQuota, used_tokens: '-1'}]), /已用 Token/);
});

test('两个真实入口打开同一原生弹窗，按 Escape 后恢复各自的焦点', async () => {
  const h = harness(async ({url}) => url.endsWith('/budget/policy') ? response({}, 404) : response({}), true);
  const pill = h.ui.mountTopbar();
  assert.equal(h.ui.mountTopbar(), pill);
  const runtime = h.find('#shell-runtime-pill');
  assert.equal(runtime.nextSibling, pill);
  h.find('#act-chat').focus();
  await pill.emit('click');
  const dialog = h.find('#budget-relay-studio');
  assert.equal(dialog.role, 'dialog');
  assert.equal(dialog['aria-modal'], 'true');
  assert.equal(h.document.activeElement, h.action('close'));
  assert.equal(h.find('[data-br-audit]').textContent.trim(), '当前后端未提供接力审计记录');
  assert.match(h.find('[data-br-policy-notice]').textContent, /当前后端未提供预算策略读取接口/);
  await dialog.emit('cancel');
  assert.equal(h.find('#budget-relay-studio'), null);
  assert.equal(h.document.activeElement, pill);
  assert.equal(h.intervals.size, 0);

  await runtime.emit('click');
  const entry = h.find('[data-ah-open="budget-relay"]');
  assert.match(entry.textContent, /预算与自动接力/);
  await entry.emit('click');
  assert.ok(h.find('#budget-relay-studio')?.open);
  assert.ok(h.find('#agent-hub-runtime-popover').hidden);
  await h.action('close').emit('click');
  assert.equal(h.document.activeElement, runtime);
});

test('空池模板只填本地提供方，排序、移除和写入由用户触发', async () => {
  let current = {provider_chain: [], provider_quotas: [], active_budget_policy: {mode: 'standard'}};
  const h = harness(async call => {
    if (call.url.endsWith('/relay-policy')) {
      current = {...current, ...call.body};
      return response(call.body);
    }
    return response(current);
  });
  await h.ui.openStudio();
  const chain = () => h.find('[data-br-rows="chain"]');
  const quotas = () => h.find('[data-br-rows="quota"]');
  const rows = section => section().querySelectorAll('[data-br-row]');
  const rowField = (row, key) => row.querySelector('[name="' + key + '"]');
  assert.match(chain().textContent, /接力链为空/);
  assert.match(quotas().textContent, /额度池为空/);
  await h.action('starter-chain').emit('click');
  assert.equal(rows(chain).length, 3);
  await rows(chain)[1].querySelector('[data-br-row-action="up"]').emit('click');
  assert.equal(rowField(rows(chain)[0], 'provider').value, 'claude_code');
  await rows(chain)[2].querySelector('[data-br-row-action="remove"]').emit('click');
  assert.equal(rows(chain).length, 2);
  await h.action('starter-quota').emit('click');
  assert.deepEqual(rows(quotas).map(row => rowField(row, 'provider').value), ['claude_code', 'minimax_code']);
  assert.equal(rowField(rows(quotas)[0], 'cycle_total_tokens').value, '');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  await h.submit('relay');
  assert.match(h.find('[data-br-save="relay"]').textContent, /周期总额/);
  for (const row of rows(quotas)) {
    rowField(row, 'cycle_total_tokens').value = '1000000';
    rowField(row, 'used_tokens').value = '0';
  }
  await h.submit('relay');
  const write = h.calls.find(call => call.method === 'PUT');
  assert.equal(write.url, API + '/relay-policy');
  assert.deepEqual(write.body.provider_chain.map(row => row.provider), ['claude_code', 'minimax_code']);
  assert.equal(write.body.provider_quotas[0].cycle_total_tokens, 1000000);
  assert.equal(write.body.provider_quotas[0].used_tokens, 0);
  assert.match(h.find('[data-br-save="relay"]').textContent, /已保存/);
});

test('预设和使用量实时 POST 评估，处理嵌套结果、过时请求与网络错误', async () => {
  const first = deferred();
  let evalCount = 0;
  const h = harness(async call => {
    if (!call.url.endsWith('/evaluate')) return response({
      provider_chain: initialChain, provider_quotas: [initialQuota], active_budget_policy: {mode: 'standard'},
    });
    evalCount++;
    if (evalCount === 1) return first.promise;
    if (evalCount === 3) throw new TypeError('Failed to fetch');
    return response({stage: 'LANDING', controls: {thinking: false, max_tokens: 731}, effective_cap: 50000, reason: XSS});
  });
  await h.ui.openStudio();
  assert.ok(h.find('[data-br-mode="capped"]').hidden);
  const old = h.preview();
  await settle();
  await h.enter('policy', 'mode', 'capped');
  assert.equal(h.find('[data-br-mode="capped"]').hidden, false);
  await h.find('[data-br-cap="50000"]').emit('click');
  await h.enter('preview', 'spent_tokens', '43000');
  await h.preview();
  const calls = h.calls.filter(call => call.url.endsWith('/evaluate'));
  assert.equal(calls[0].signal.aborted, true);
  assert.deepEqual(calls[1].body, {
    policy: {...clone(h.ui.buildPolicyPayload()), mode: 'capped', max_tokens_total: 50000},
    provider_kind: 'minimax_code', spent_tokens: 43000, provider_remaining_tokens: null, elapsed_s: 0, stagnant_rounds: 0,
  });
  first.resolve(response({stage: 'NORMAL', thinking: true, max_tokens: 100, effective_budget: null}));
  await old;
  const output = h.find('[data-br-evaluation]');
  assert.equal(h.find('[data-br-stage="LANDING"]')['aria-current'], 'step');
  assert.match(output.textContent, /强制关闭/);
  assert.match(output.textContent, /731/);
  assert.equal(output.querySelector('img'), null);
  assert.ok(output.textContent.includes(XSS));
  assert.equal(h.find('[data-br-rows="chain"]').querySelector('img'), null);

  await h.enter('preview', 'spent_tokens', '49000');
  await h.preview();
  assert.match(output.textContent, /无法连接本地服务/);
  assert.equal(output.dataset.error, 'true');
  assert.equal(h.find('[data-br-stage="LANDING"]')['aria-current'], undefined);
  assert.equal(h.ui.normalizeEvaluation({stage: 'EXPLORE', thinking: true, max_tokens: 2, effective_budget: 4}).stage, 'NORMAL');
});

test('预算写入防重复，关闭重开等待 PUT 回执，最新状态更新顶栏', async () => {
  const pending = deferred();
  let policy = {mode: 'standard', role: 'orchestrator'};
  const h = harness(async call => {
    if (call.method === 'PUT') {
      await pending.promise;
      policy = call.body;
      return response({status: 'ok', active_budget_policy: policy});
    }
    return response({active_budget_policy: policy});
  });
  const pill = h.ui.mountTopbar();
  await h.ui.openStudio();
  await h.enter('policy', 'role', 'sut');
  const write = h.submit('policy');
  await settle();
  assert.equal(h.find('#br-policy').querySelector('button[type="submit"]').disabled, true);
  await h.submit('policy');
  await h.action('close').emit('click');
  const next = h.ui.openStudio();
  await settle();
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls[1].url, API + '/budget/policy');
  assert.equal(h.calls[1].method, 'PUT');
  assert.equal(h.calls[1].signal.aborted, false);
  pending.resolve();
  await Promise.all([write, next]);
  assert.equal(pill.textContent, '🔒 SUT 锁定');
  assert.equal(h.input('policy', 'role').value, 'sut');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 1);
});

test('过期的状态读取不覆盖新弹窗，刷新健康数据保留草稿并显示 422 和 503', async () => {
  const pending = deferred();
  let count = 0;
  const h = harness(async call => {
    if (call.method === 'PUT') return response({detail: [{loc: ['body', 'provider_chain'], msg: XSS}]}, 422);
    count++;
    if (count === 1) return pending.promise;
    if (count === 4) return response({detail: '额度池不可读取'}, 503);
    return response({active_budget_policy: {mode: 'standard'}, provider_chain: initialChain, provider_quotas: [initialQuota],
      health: {minimax_code: {quota_state: count === 2 ? 'available' : 'exhausted'}}});
  });
  const old = h.ui.openStudio();
  await h.action('close').emit('click');
  await h.ui.openStudio();
  pending.resolve(response({active_budget_policy: {mode: 'standard', role: 'sut'}}));
  await old;
  assert.equal(h.calls[0].signal.aborted, true);
  await h.enter('policy', 'mode', 'capped');
  await h.find('[data-br-percent="25"]').emit('click');
  await h.action('refresh').emit('click');
  assert.equal(h.input('policy', 'mode').value, 'capped');
  assert.equal(h.input('policy', 'quota_percent').value, '25');
  assert.match(h.find('[data-br-rows="chain"]').textContent, /额度耗尽/);
  await h.submit('relay');
  const notice = h.find('[data-br-save="relay"]');
  assert.match(notice.textContent, /422.*provider_chain/);
  assert.ok(notice.textContent.includes(XSS));
  assert.equal(notice.querySelector('img'), null);
  await h.action('refresh').emit('click');
  assert.match(h.find('[data-br-status]').textContent, /503.*额度池不可读取/);
});

test('演练请求覆盖 402、429、上下文和 SUT，展示服务端 Markdown 和轨迹', async () => {
  const h = harness(async call => {
    if (!call.url.endsWith('/simulate')) return response({provider_chain: initialChain, active_budget_policy: {mode: 'standard'}});
    const sut = call.body.role === 'sut';
    return response({
      ok: !sut, simulated: true, paused_for_sut_integrity: sut,
      active_provider: sut ? 'minimax_code' : 'claude_code', active_model: sut ? XSS : 'sonnet',
      attempts: [{...initialChain[0], handoff_packet: null}, ...(sut ? [] : [
        {...initialChain[1], handoff_packet: {markdown: '# 模型接力\n\n**目标**\n' + XSS}},
      ])],
      handoff_events: sut ? [] : [{from_provider: 'minimax_code', to_provider: 'claude_code', reason: 'quota_exhausted'}],
    });
  });
  await h.ui.openStudio();
  await h.enter('simulate', 'goal', XSS);
  await h.enter('simulate', 'exact_next_action', '检查实验日志');
  for (const [fault, code, role] of [['quota', 402, 'orchestrator'], ['rate', 429, 'orchestrator'],
    ['context', null, 'orchestrator'], ['sut', 402, 'sut']]) {
    await h.enter('simulate', 'fault', fault);
    await h.submit('simulate');
    const call = h.calls.at(-1);
    assert.equal(call.url, API + '/relay/simulate');
    assert.equal(call.method, 'POST');
    assert.equal(call.body.status_code, code);
    assert.equal(call.body.role, role);
    assert.equal(call.body.fail_provider, 'minimax_code');
    assert.equal(call.body.handoff_context.goal, XSS);
    assert.equal(call.body.handoff_context.exact_next_action, '检查实验日志');
    if (fault === 'context') assert.match(call.body.error_text, /上下文超长/);
    const result = h.find('[data-br-result]');
    assert.equal(result.hidden, false);
    assert.equal(result.querySelector('img'), null);
    assert.match(result.textContent, /尝试轨迹/);
    assert.match(result.textContent, role === 'sut' ? /SUT 已暂停，模型保持锁定/ : /接力包 · Markdown/);
    if (role !== 'sut') {
      assert.equal(result.querySelector('.br-markdown').querySelector('h4').textContent, '模型接力');
      assert.ok(result.querySelector('.br-markdown').textContent.includes(XSS));
    }
  }
  assert.ok(h.calls.every(call => call.method !== 'PUT'));
});

const quotaRows = h => h.find('[data-br-rows="quota"]').querySelectorAll('[data-br-row]');
const quotaField = (row, name) => row.querySelector('[name="' + name + '"]');
async function editQuota(row, name, value) {
  const input = quotaField(row, name);
  input.value = value;
  await input.emit('input');
}

test('重绘额度行保留本地重置草稿，PUT 原样保留紧凑 ISO，显式清空写入 null', async () => {
  const reset = '20301130T230000+0800';
  let state = {
    active_budget_policy: {mode: 'standard'},
    provider_quotas: [
      {...initialQuota, reset_at_iso: reset},
      {...initialQuota, provider: 'claude_code', reset_at_iso: reset},
      {...initialQuota, provider: 'codex_cli', reset_at_iso: reset},
    ],
  };
  const h = harness(async call => {
    if (call.url.endsWith('/evaluate')) return response({stage: 'NORMAL'});
    if (call.method === 'PUT') {
      state = {...state, ...call.body};
      return response(call.body);
    }
    return response(state);
  });
  await h.ui.openStudio();
  assert.equal(quotaField(quotaRows(h)[0], 'reset_at_local').value, '2030-11-30T23:00');
  await editQuota(quotaRows(h)[0], 'reset_at_local', '2030-12-01T07:30');
  await editQuota(quotaRows(h)[2], 'reset_at_local', '');
  await h.action('add-quota').emit('click');
  await quotaRows(h)[3].querySelector('[data-br-row-action="remove"]').emit('click');
  assert.deepEqual(quotaRows(h).map(row => quotaField(row, 'reset_at_local').value),
    ['2030-12-01T07:30', '2030-11-30T23:00', '']);
  await h.submit('relay');
  const write = h.calls.find(call => call.method === 'PUT');
  assert.deepEqual(write.body.provider_quotas.map(row => row.reset_at_iso), [
    '2030-12-01T07:30:00+08:00', reset, null,
  ]);
});

test('刷新更新未编辑额度和接力链，追加新额度，保留本地编辑并提示冲突', async () => {
  const makeQuota = (provider, used_tokens, extra = {}) => ({...initialQuota, provider, used_tokens, ...extra});
  let state = {
    active_budget_policy: {mode: 'standard'}, provider_chain: initialChain,
    provider_quotas: [makeQuota('minimax_code', 10), makeQuota('claude_code', 20), makeQuota('ollama', 30)],
  };
  const h = harness(async () => response(state));
  await h.ui.openStudio();
  await editQuota(quotaRows(h)[0], 'used_tokens', '19');
  await quotaRows(h)[2].querySelector('[data-br-row-action="remove"]').emit('click');
  const updated = {cycle_total_tokens: 2000000, reset_at_iso: '20301201T080000+0800'};
  const serverChain = [...initialChain].reverse();
  state = {...state, provider_chain: serverChain, provider_quotas: [
    makeQuota('minimax_code', 11), makeQuota('claude_code', 22, updated), makeQuota('ollama', 30), makeQuota('codex_cli', 33),
  ]};
  await h.action('refresh').emit('click');
  assert.deepEqual(quotaRows(h).map(row => quotaField(row, 'provider').value), ['minimax_code', 'claude_code', 'codex_cli']);
  assert.deepEqual(quotaRows(h).map(row => quotaField(row, 'used_tokens').value), ['19', '22', '33']);
  assert.equal(quotaField(quotaRows(h)[1], 'cycle_total_tokens').value, String(updated.cycle_total_tokens));
  assert.equal(quotaField(quotaRows(h)[1], 'reset_at_local').value, '2030-12-01T08:00');
  assert.match(h.find('[data-br-relay-conflict]').textContent, /minimax_code.*已保留本地草稿/);
  const chain = () => h.find('[data-br-rows="chain"]').querySelectorAll('[data-br-row]');
  assert.deepEqual(chain().map(row => quotaField(row, 'provider').value), ['claude_code', 'minimax_code']);
  await chain()[1].querySelector('[data-br-row-action="up"]').emit('click');
  state = {...state, provider_chain: [...serverChain, {provider: 'codex_cli', model: 'codex'}]};
  await h.action('refresh').emit('click');
  assert.deepEqual(chain().map(row => quotaField(row, 'provider').value), ['minimax_code', 'claude_code']);
  assert.match(h.find('[data-br-relay-conflict]').textContent, /接力顺序/);
});

test('保存额度立即中止旧评估，状态刷新完成前即可展示基于新额度的结果', async () => {
  const stale = deferred();
  const statusRefresh = deferred();
  let wrote = false;
  let evaluations = 0;
  const state = {active_budget_policy: {mode: 'standard'}, provider_chain: initialChain, provider_quotas: [initialQuota]};
  const h = harness(async call => {
    if (call.method === 'PUT') {
      wrote = true;
      return response(call.body);
    }
    if (call.url.endsWith('/evaluate')) {
      return ++evaluations === 1 ? stale.promise :
        response({stage: 'HARD_STOP', thinking: false, max_tokens: 0, effective_budget: 0});
    }
    return wrote ? statusRefresh.promise : response(state);
  });
  await h.ui.openStudio();
  await editQuota(quotaRows(h)[0], 'used_tokens', String(initialQuota.cycle_total_tokens));
  const old = h.preview();
  await settle();
  const saving = h.submit('relay');
  await settle();
  const requests = h.calls.filter(call => call.url.endsWith('/evaluate'));
  assert.equal(requests.length, 2);
  assert.equal(requests[0].signal.aborted, true);
  assert.equal(requests[1].body.provider_remaining_tokens, null);
  assert.equal(h.find('[data-br-stage="HARD_STOP"]')['aria-current'], 'step');
  stale.resolve(response({stage: 'NORMAL', thinking: true, max_tokens: 500}));
  await old;
  assert.equal(h.find('[data-br-stage="HARD_STOP"]')['aria-current'], 'step');
  assert.equal(h.find('[data-br-stage="NORMAL"]')['aria-current'], undefined);
  statusRefresh.resolve(response({...state, provider_quotas: []}));
  await saving;
});

test('standard 与 capped 忽略隐藏的错误探索字段，十进制比例以 0.333 发送', async () => {
  const state = {
    provider_chain: initialChain,
    active_budget_policy: {mode: 'deadline_explore', deadline_iso: '2030-11-30T23:00:00+08:00'},
  };
  const h = harness(async call => {
    if (call.method === 'PUT') {
      state.active_budget_policy = call.body;
      return response(call.body);
    }
    if (call.url.endsWith('/evaluate')) return response({stage: 'NORMAL'});
    return response(state);
  });
  await h.ui.openStudio();
  await h.enter('policy', 'reserve_percent', '');
  await h.enter('policy', 'max_stagnant_rounds', '-1');
  await h.submit('policy');
  assert.match(h.find('[data-br-save="policy"]').textContent, /收尾预留比例/);
  await h.enter('policy', 'mode', 'standard');
  await h.submit('policy');
  const standard = h.calls.find(call => call.method === 'PUT').body;
  assert.equal(standard.landing_reserve_ratio, 0.1);
  assert.equal(standard.max_stagnant_rounds, 2);
  await h.enter('policy', 'mode', 'capped');
  await h.enter('policy', 'quota_percent', '33.3');
  await h.preview();
  assert.equal(h.calls.filter(call => call.url.endsWith('/evaluate')).at(-1).body.policy.max_quota_ratio, 0.333);
  await h.submit('policy');
  const capped = h.calls.filter(call => call.method === 'PUT').at(-1).body;
  assert.equal(capped.max_quota_ratio, 0.333);
  assert.equal(capped.landing_reserve_ratio, 0.1);
  assert.equal(capped.max_stagnant_rounds, 2);
  assert.doesNotThrow(() => h.ui.buildPolicyPayload({mode: 'standard', landing_reserve_ratio: '', max_stagnant_rounds: '无效'}));
});

test('区分缺失、空白和有效审计记录，显示旧版预算读取接口提示并在恢复后清除', async () => {
  let state = {relay_audit: null};
  let unsupported = true;
  const h = harness(async call => {
    if (call.url.endsWith('/budget/policy')) {
      return unsupported ? response({}, 404) : response({active_budget_policy: {mode: 'capped', max_tokens_total: 50000}});
    }
    return response(state);
  });
  await h.ui.openStudio();
  assert.match(h.find('[data-br-policy-notice]').textContent, /当前后端未提供预算策略读取接口/);
  assert.equal(h.input('policy', 'mode').value, 'standard');
  assert.match(h.find('[data-br-audit]').textContent, /当前后端未提供接力审计记录/);
  unsupported = false;
  state = {relay_audit: []};
  await h.action('refresh').emit('click');
  assert.equal(h.find('[data-br-policy-notice]').textContent, '');
  assert.match(h.find('[data-br-audit]').textContent, /暂无接力记录/);
  state = {relay_audit: [{from_provider: 'minimax_code', to_provider: 'claude_code', reason: 'quota_exhausted'}]};
  await h.action('refresh').emit('click');
  assert.match(h.find('[data-br-audit]').textContent, /minimax_code → claude_code.*额度耗尽/);
});
