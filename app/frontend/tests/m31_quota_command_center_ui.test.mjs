import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/quota-command-center.js', import.meta.url), 'utf8');
const CENTER = '/api/quota-center';
const KNOWLEDGE = '/api/quota-knowledge';
const XSS = '<img src=x onerror="alert(1)">&\'';
const PATH = 'dossier/a & 探索?#.md';
const IDS = ['minimax_5h', 'codex_weekly', 'antigravity_gemini', 'antigravity_other'];
const charter = {
  allowed_project_ids: ['archived'], allow_codebase_audit: true, allow_four_part_backfill: true,
  allow_frontier_exploration: true, exploration_ratio_pct: 30, redlines: [XSS], custom_focus: '',
};
const task = {
  id: 'task/a?', tier: 'main', title: XSS, assigned_pool: 'auto', resolved_pool: 'codex_weekly', status: 'queued', priority: 'P0',
};
const proposal = {
  id: 'proposal/a?', title: '新方向', source_pool: 'antigravity_gemini', summary: XSS, min_verification_cost: '2h',
  expected_gain: '减少重复实验', evidence_paths: [XSS], status: 'pending',
};
const finding = {
  severity: 'P1', file_path: 'core/source.py', issue: XSS, impact: '结果可能缺失', fix: '保留数据', regression_test: '校验输出',
};

function snapshot() {
  return {
    status: 'ok',
    pools: IDS.map((id, index) => ({
      id, name: ['MiniMax Code', 'Codex', 'Antigravity Gemini', 'Antigravity Non-Gemini'][index],
      priority_label: 'P' + Math.min(index, 2), cycle_label: index === 0 ? '5 小时滚动窗口' : '7 天',
      role_description: XSS, role_label: '研究', mode: 'reserve', user_reserve_pct: 10, grant_budget_pct: 90,
      auto_flush_before_reset_min: 45, notes: XSS, effective_used_pct: [100, 0, null, null][index],
      effective_remaining_pct: [0, 100, null, null][index], background_allowed_pct: [0, 90, null, null][index],
      live: index === 0 ? {available: true, running: false, phase: 'WAITING_FOR_RESET', seconds_to_reset: 3660,
        next_reset_at: '2099-12-03T00:44:32+08:00', lifetime_total_tokens: 678269191, window_total_tokens: 113422832,
        cache_hit_rate_pct: 93.5} : index === 1 ? {available: true} : {calls_7d: 12, tokens_7d: 800},
    })),
    allocation_plan: [{pool_id: 'antigravity_gemini', available_bg_pct: 90, queued_tasks_count: 3, action: '优先消耗', reason: XSS}],
    projects: [{id: 'p1', title: XSS, status: 'active'}, {id: 'archived', title: '旧项目', status: 'archived'}],
    charter: structuredClone(charter), tasks: [{...task}], proposals: [{...proposal}],
    knowledge_summary: {indexed: true, total_docs: 8983, by_track: {ultra_dossier: 6903, [XSS]: 2},
      deduplicated_audit_findings: 1, by_severity: {P0: 0, P1: 1, P2: 0, P3: 0}},
  };
}

class Dialog extends Element {
  showModal() { this.open = true; }
  close() { this.open = false; }
}

class TestElement extends Element {
  focus() {
    let root = this;
    while (root.parentNode) root = root.parentNode;
    root.activeElement = this;
  }
  get isConnected() { return this.tag === 'document' || this.parentNode?.tag === 'document'; }
}

const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const success = {status: 'ok'};
const RUBRIC = CENTER + '/paper-rubric';
const rubricPayload = {
  enabled: true, preset_id: 'balanced_research', min_ingest_score: 6.5,
  fallback_on_llm_error: true, batch_size: 10, model: 'minimax/MiniMax-M3.1-Flash',
  grade_thresholds: {S: 8.5, A: 7, B: 5.5},
  dimensions: [
    {key: 'relevance', label: '课题契合度', weight: 0.4, criteria: '贴合课题'},
    {key: 'novelty', label: '方法创新性', weight: 0.25, criteria: '新方法'},
    {key: 'reusability', label: '可复用与启发价值', weight: 0.2, criteria: '可复用'},
    {key: 'rigor', label: '实验与证据扎实度', weight: 0.15, criteria: '证据充分'},
  ],
  prompt_template: '{{papers_json}}', custom_instructions: '',
};
const rubricResponse = {
  ...success,
  rubric: {...rubricPayload, version: 1, updated_at: '2026-12-03'},
  presets: [
    {id: 'balanced_research', label: '均衡科研（默认）'},
    {id: 'method_hunter', label: '追新方法 / 找 Idea'},
  ],
  rendered_preview: '初始预览',
};
const deferred = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
};

function harness({embedded = false, reply, hostRejects = false} = {}) {
  const document = new TestElement('document');
  document.head = document.appendChild(new Element('head'));
  document.body = document.appendChild(new Element('body'));
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new TestElement(tag);
  document.getElementById = id => document.querySelector('#' + id);
  const trigger = document.appendChild(new TestElement('button'));
  trigger.focus();
  const window = {};
  const requests = [];
  const copies = [];
  const crossLinks = [];
  const overview = snapshot();
  let lifecycle;
  let mounted;
  window.navigator = {clipboard: {async writeText(text) { copies.push(text); }}};
  window.TokenEfficiencyPanel = {open() { crossLinks.push('efficiency'); }};
  window.BudgetRelayUI = {openStudio() { crossLinks.push('relay'); }};
  if (embedded) window.StudioHost = {
    canEmbed: () => true,
    mount(node, options) {
      if (hostRejects) return false;
      mounted = document.body.appendChild(node);
      lifecycle = options;
      return true;
    },
    closeStudio(id) {
      assert.equal(id, 'quota-command');
      lifecycle.onClose();
    },
    resume(id) {
      assert.equal(id, 'quota-command');
      mounted.hidden = false;
      return lifecycle.onResume();
    },
  };
  vm.runInContext(source, ensureUtilInContext({
    window, document, AbortController, URLSearchParams,
    fetch(url, init) {
      assert.equal(init.credentials, 'same-origin');
      assert.equal(init.cache, 'no-store');
      if (init.body) assert.equal(init.headers['Content-Type'], 'application/json');
      const call = {url, method: init.method, signal: init.signal, body: init.body && JSON.parse(init.body)};
      requests.push(call);
      const mock = reply?.(call, overview);
      if (mock) return mock;
      if (url === RUBRIC && call.method === 'GET') return response(rubricResponse);
      return response(url === CENTER + '/overview' ? overview : success);
    },
  }));
  const modal = () => document.getElementById('quota-command-modal');
  const find = id => document.getElementById('qcc-' + id);
  const byData = (key, value, root = modal()) => {
    const name = 'qcc' + key.replace(/(^|-)(\w)/g, (_, __, char) => char.toUpperCase());
    const node = root.querySelectorAll('[data-qcc-' + key + ']').find(el => el.dataset[name] === value);
    assert.ok(node, key + ' ' + value);
    return node;
  };
  const action = (name, root) => byData('action', name, root);
  const form = name => byData('form', name);
  const field = (root, name) => {
    const node = root.querySelectorAll('input,select,textarea').find(el => el.name === name);
    assert.ok(node, name);
    return node;
  };
  const suspend = () => {
    mounted.hidden = true;
    lifecycle.onSuspend();
  };
  const assertRequest = (method, url, body) => {
    const call = requests.findLast(item => item.method === method && item.url === url);
    assert.ok(call, method + ' ' + url);
    assert.deepEqual(call.body, body);
    return call;
  };
  return {ui: window.QuotaCommandCenter, modal, find, byData, action, form, field, assertRequest,
    window, copies, crossLinks, requests, overview, document, trigger, suspend, host: window.StudioHost, lifecycle: () => lifecycle};
}

test('嵌入 StudioHost，展示四池的真实用量与待校准状态，并转义动态文本和属性', async () => {
  const h = harness({embedded: true});
  await h.ui.open({initialTab: 'pools'});
  assert.equal(h.lifecycle().id, 'quota-command');
  assert.equal(h.lifecycle().title, '配额调度总控');
  assert.equal(h.modal().tag, 'section');
  assert.equal(h.ui.getState().open, true);
  assert.equal(h.ui.getState().tab, 'pools');
  assert.equal(h.ui.getState().overview.pools.length, 4);
  assert.equal(h.ui.getState().lastDispatch, null);
  assert.deepEqual(h.modal().querySelectorAll('[data-qcc-pool]').map(card => card.dataset.qccPool), IDS);
  const mini = h.byData('pool', IDS[0]);
  assert.match(mini.textContent, /WAITING_FOR_RESET|93.5%/);
  assert.match(mini.textContent, /113,422,832 Token/);
  assert.match(mini.textContent, /2099-12-03.*小时/);
  assert.equal(mini.querySelector('progress').value, '100');
  const codex = h.byData('pool', IDS[1]);
  assert.match(codex.textContent, /已用 0%/);
  assert.equal(codex.querySelector('progress').value, '0');
  for (const id of IDS.slice(2)) {
    const card = h.byData('pool', id);
    assert.match(card.textContent, /待校准/);
    assert.match(card.textContent, /近 7 天 12 次调用 · 800 Token/);
    assert.doesNotMatch(card.textContent, /已用 0%/);
    assert.equal(card.querySelector('progress'), null);
  }
  assert.match(h.modal().textContent, /678,269,191.*93.5%/);
  assert.match(h.modal().textContent, /8,983/);
  assert.equal(h.modal().querySelector('img'), null);
  assert.ok(h.modal().textContent.includes(XSS));
  assert.equal(h.field(mini, 'notes').value, XSS);
  assert.equal(h.find('pending').textContent, '1');
  for (const variable of ['bg', 'bg-elevated', 'bg-input', 'bg-hover', 'fg', 'fg-strong', 'fg-dim',
    'border', 'border-strong', 'accent', 'success', 'warning', 'error']) {
    assert.ok(h.find('styles').textContent.includes('var(--' + variable + ')'));
  }
  await h.action('efficiency').emit('click');
  await h.action('relay').emit('click');
  assert.deepEqual(h.crossLinks, ['efficiency', 'relay']);
  await h.action('close').emit('click');
  assert.equal(h.modal(), null);
  assert.equal(h.ui.getState().open, false);
});

test('无宿主或挂载被拒绝时打开原生对话框，支持初始标签、取消和恢复焦点', async () => {
  for (const options of [{}, {embedded: true, hostRejects: true}]) {
    const h = harness(options);
    await h.ui.open({trigger: h.trigger, initialTab: 'proposals'});
    assert.equal(h.modal().tag, 'dialog');
    assert.equal(h.modal().open, true);
    assert.equal(h.find('tab-proposals')['aria-selected'], 'true');
    assert.match(h.modal().textContent, /新方向/);
    assert.equal(h.modal().querySelector('img'), null);
    await h.modal().emit('cancel');
    assert.equal(h.modal(), null);
    assert.equal(h.document.activeElement, h.trigger);
    await h.ui.open();
    assert.equal(h.document.querySelectorAll('style').length, 1);
    h.ui.close();
  }
});

test('保存池策略发送完整 PUT，保留零值并支持 Antigravity 手动校准', async () => {
  const h = harness();
  await h.ui.open();
  const pool = h.byData('pool', IDS[3]);
  const form = pool.querySelector('form');
  h.field(form, 'mode').value = 'granted';
  h.field(form, 'user_reserve_pct').value = '0';
  h.field(form, 'grant_budget_pct').value = '65.5';
  h.field(form, 'grant_tokens').value = '5000';
  h.field(form, 'manual_used_pct').value = '0';
  h.field(form, 'manual_reset_at').value = '2026-12-03T12:00:00+08:00';
  const save = h.byData('save-pool', IDS[3]);
  await form.emit('submit', {submitter: save});
  h.assertRequest('PUT', CENTER + '/pools/' + IDS[3], {
    mode: 'granted', user_reserve_pct: 0, grant_budget_pct: 65.5, grant_tokens: 5000,
    auto_flush_before_reset_min: 45, manual_used_pct: 0, manual_reset_at: '2026-12-03T12:00:00+08:00', notes: XSS,
  });
  await h.byData('pool', IDS[0]).querySelector('form').emit('submit');
  h.assertRequest('PUT', CENTER + '/pools/' + IDS[0], {
    mode: 'reserve', user_reserve_pct: 10, grant_budget_pct: 90, grant_tokens: null,
    auto_flush_before_reset_min: 45, manual_used_pct: null, manual_reset_at: null, notes: XSS,
  });
  assert.match(h.find('status').textContent, /保存配额策略成功/);
});

test('清仓立即打开调度抽屉，按层级显示任务、复制 /goal 指令并恢复保护态', async () => {
  const pending = deferred();
  const dispatch = {
    pool_id: IDS[2], tier1_count: 1, tier2_count: 1,
    selected_tasks: [{tier: 'explore', title: '探索任务'}, {tier: 'main', title: '主线任务'}],
    dispatch_command: null, antigravity_prompt: '范围验证\n' + XSS,
  };
  const h = harness({reply(call, data) {
    if (call.url.endsWith('/flush')) {
      data.pools[2].mode = 'flush';
      return pending.promise;
    }
    if (call.url.endsWith('/restore')) data.pools[2].mode = 'reserve';
  }});
  await h.ui.open();
  const flushing = h.byData('flush', IDS[2]).emit('click');
  assert.equal(h.find('dispatch').hidden, false);
  assert.match(h.find('dispatch').textContent, /正在生成/);
  h.assertRequest('POST', CENTER + '/pools/' + IDS[2] + '/flush', {note: '', auto_start_minimax: false});
  pending.resolve(response({...success, dispatch_plan: dispatch}));
  await flushing;
  assert.deepEqual(h.ui.getState().lastDispatch, dispatch);
  const drawer = h.find('dispatch');
  assert.match(drawer.textContent, /Tier-1 1 项 · Tier-2 1 项/);
  assert.ok(drawer.textContent.indexOf('主线任务') < drawer.textContent.indexOf('探索任务'));
  const prompt = '/goal ' + dispatch.antigravity_prompt;
  assert.equal(drawer.querySelector('pre').textContent, prompt);
  assert.equal(drawer.querySelector('img'), null);
  await h.action('copy-dispatch').emit('click');
  assert.deepEqual(h.copies, [prompt]);
  assert.match(h.byData('pool', IDS[2]).textContent, /FLUSH 清仓中/);
  await h.byData('restore', IDS[2]).emit('click');
  h.assertRequest('POST', CENTER + '/pools/' + IDS[2] + '/restore');
  h.byData('flush', IDS[2]);
});

test('MiniMax 启停使用 12 路 max_yield，MiniMax 清仓保留 CLI 和守护进程提示', async () => {
  const command = 'python minimax_quota_daemon.py run <args>';
  const h = harness({reply(call, data) {
    if (call.url.endsWith('/control')) data.pools[0].live.running = call.body.action === 'start';
    if (call.url.endsWith('/flush')) return response({...success,
      dispatch_plan: {pool_id: IDS[0], dispatch_command: command, selected_tasks: [], tier1_count: 0, tier2_count: 0},
      minimax_action: {status: 'blocked', message: '范围限制阻止守护进程启动。'},
    });
  }});
  await h.ui.open();
  for (const action of ['start', 'stop']) {
    await h.byData('minimax', action).emit('click');
    h.assertRequest('POST', CENTER + '/minimax/control', {action, cache_mode: 'max_yield', workers: 12, effort: 'low'});
  }
  await h.byData('flush', IDS[0]).emit('click');
  h.assertRequest('POST', CENTER + '/pools/' + IDS[0] + '/flush', {note: '', auto_start_minimax: true});
  assert.equal(h.find('dispatch').querySelector('pre').textContent, command);
  assert.match(h.find('status').textContent, /清仓已授权.*范围限制/);
});

test('MiniMax 展示夜间专窗和最近入库，并在知识库打开报告', async () => {
  const reportPath = 'nightly_ingests/2026-12-03_ingest_report.md';
  const docUrl = KNOWLEDGE + '/doc?path=nightly_ingests%2F2026-12-03_ingest_report.md';
  const h = harness({reply(call) {
    if (call.url === docUrl) {
      return response({indexed: true, document: {rel_path: reportPath, title: '入库报告', body: '已入库 40 篇'}});
    }
  }});
  Object.assign(h.overview.pools[0].live, {
    nightly_ingest_enabled: true, nightly_ingest_window: '19:00–23:59', nightly_ingest_max_papers: 24,
    nightly_ingest: {last_ingest_date: '2026-12-03', ingested_count: 40, fulltext_count: 40, report_path: ' ' + reportPath + ' '},
  });
  await h.ui.open();
  const card = h.byData('pool', IDS[0]);
  assert.ok(card.textContent.includes('夜间新论文专窗：19:00–23:59（每晚最多 24 篇）'));
  assert.ok(card.textContent.includes('最近入库 2026-12-03 · 新增 40 篇（全文 40 篇）'));
  assert.equal(h.action('nightly-ingest', card).textContent, '📥 立即拉取新论文');
  const report = h.action('open-doc', card);
  assert.equal(report.textContent, '📄 查看入库报告');
  await report.emit('click');
  assert.equal(h.ui.getState().tab, 'knowledge');
  h.assertRequest('GET', KNOWLEDGE + '/audit-findings?limit=50');
  h.assertRequest('GET', docUrl);
  assert.equal(h.find('reader').querySelector('pre').textContent, '已入库 40 篇');
});

test('手动拉取新论文显示启动、已运行和不可用反馈', async () => {
  const url = CENTER + '/nightly-ingest/run';
  const started = {status: 'ok', action: 'start', pid: 12345, max_new_papers: 24};
  for (const [result, message, level] of [
    [{...started, already_running: false, log_path: 'ingest.log'}, '已启动新论文拉取（PID 12345，上限 24 篇）。', 'success'],
    [{...started, already_running: false, engine: 'in_process_nightly_ingest', log_path: 'ingest.log', message: '已在内置引擎启动新论文拉取（上限 24 篇）。'}, '已在内置引擎启动新论文拉取（上限 24 篇）。', 'success'],
    [{...started, already_running: true, message: '新论文拉取已在后台运行中（PID 12345）。'}, '新论文拉取已在后台运行中（PID 12345）。', 'success'],
    [{status: 'unavailable', action: 'start'}, '当前环境不支持该操作。', 'error'],
  ]) {
    const h = harness({reply(call, data) {
      if (call.url !== url) return;
      data.pools[0].live.nightly_ingest_running = result.status === 'ok';
      return response(result);
    }});
    await h.ui.open();
    await h.action('nightly-ingest').emit('click');
    h.assertRequest('POST', url, {force: true});
    assert.equal(h.find('status').textContent, message);
    assert.equal(h.find('status').dataset.level, level);
    const control = h.action('nightly-ingest');
    assert.equal(control.disabled, result.status === 'ok');
    if (control.disabled) assert.equal(control.textContent, '⏳ 新论文拉取中');
  }
});

test('保存边界宪章，创建两级任务，导入审计并更新和删除队列条目', async () => {
  const h = harness({reply(call, data) {
    if (call.url === CENTER + '/tasks/' + encodeURIComponent(task.id)) {
      if (call.method === 'PATCH') Object.assign(data.tasks[0], call.body);
      if (call.method === 'DELETE') data.tasks = [];
    }
  }});
  await h.ui.open({initialTab: 'tasks'});
  const scope = h.form('charter');
  const enabled = h.field(scope, 'nightly_ingest_enabled');
  const window = h.field(scope, 'nightly_ingest_window');
  const maxPapers = h.field(scope, 'nightly_ingest_max_papers');
  const offPeakOnly = h.field(scope, 'minimax_off_peak_only');
  const activeHours = h.field(scope, 'minimax_active_hours');
  assert.equal(enabled.checked, true);
  assert.equal(window.value, '19-23');
  assert.equal(maxPapers.value, '24');
  assert.equal(offPeakOnly.checked, true);
  assert.equal(activeHours.value, '23-19');
  enabled.checked = false;
  window.value = '20-22';
  maxPapers.value = '36';
  offPeakOnly.checked = false;
  activeHours.value = '22-7';
  h.field(scope, 'allowed_project_ids').checked = true;
  h.field(scope, 'allow_codebase_audit').checked = false;
  h.field(scope, 'exploration_ratio_pct').value = '42';
  h.field(scope, 'redlines').value = '先验证\n\n 第二条 ';
  h.field(scope, 'custom_focus').value = '做对照实验';
  await scope.emit('submit');
  h.assertRequest('PUT', CENTER + '/charter', {
    ...charter, allowed_project_ids: ['archived', 'p1'], allow_codebase_audit: false,
    allow_ultra_dossiers: false,
    allow_iterative_research: true,
    allow_trending_web_radar: true,
    nightly_ingest_enabled: false, nightly_ingest_window: '20-22', nightly_ingest_max_papers: 36,
    minimax_off_peak_only: false, minimax_active_hours: '22-7',
    exploration_ratio_pct: 42, redlines: ['先验证', '第二条'], custom_focus: '做对照实验',
  });
  for (const tier of ['main', 'explore']) {
    const form = h.form('task');
    const payload = {title: '实验 ' + tier, tier, description: '运行对照', project_id: 'p1',
      assigned_pool: IDS[1], priority: 'P0', budget_tokens: tier === 'main' ? 6000 : null};
    for (const [name, value] of Object.entries(payload)) h.field(form, name).value = value == null ? '' : String(value);
    await form.emit('submit');
    h.assertRequest('POST', CENTER + '/tasks', payload);
  }
  await h.action('import-audit').emit('click');
  h.assertRequest('POST', CENTER + '/tasks/import-audit-top', {limit: 5, severities: ['P0', 'P1']});
  const taskUrl = CENTER + '/tasks/' + encodeURIComponent(task.id);
  for (const status of ['running', 'done']) {
    const card = h.byData('task', task.id);
    await h.byData('task-status', status, card).emit('click');
    h.assertRequest('PATCH', taskUrl, {status});
  }
  assert.match(h.byData('task', task.id).textContent, /已完成.*Codex/);
  await h.action('delete-task').emit('click');
  h.assertRequest('DELETE', taskUrl);
  assert.equal(h.modal().querySelectorAll('[data-qcc-task]').length, 0);
});

test('创建提案并将采纳的提案转为主线，刷新待决策徽章', async () => {
  const h = harness({reply(call, data) {
    if (call.method === 'PATCH') Object.assign(data.proposals[0], {status: call.body.status, promoted_task_id: 'qt_promoted'});
  }});
  await h.ui.open({initialTab: 'proposals'});
  const form = h.form('proposal');
  const payload = {title: '验证方案', source_pool: IDS[2], project_id: 'p1',
    summary: XSS, min_verification_cost: '30 min', expected_gain: '得到基线'};
  for (const [name, value] of Object.entries(payload)) h.field(form, name).value = value;
  await form.emit('submit');
  h.assertRequest('POST', CENTER + '/proposals', payload);
  const card = h.byData('proposal', proposal.id);
  h.field(card, 'decision_note').value = '排入主线';
  await h.byData('decision', 'accepted', card).emit('click');
  h.assertRequest('PATCH', CENTER + '/proposals/' + encodeURIComponent(proposal.id), {
    status: 'accepted', decision_note: '排入主线', promote_to_task: true,
  });
  assert.match(h.byData('proposal', proposal.id).textContent, /已采纳.*qt_promoted/);
  assert.equal(h.find('pending').hidden, true);
});

test('知识库按真实响应字段搜索、预览、筛选审计、转 Codex 任务和增量同步', async () => {
  const h = harness({reply(call) {
    if (call.url.startsWith(KNOWLEDGE + '/audit-findings')) return response({indexed: true, findings: [finding]});
    if (call.url.startsWith(KNOWLEDGE + '/search')) {
      return response({indexed: true, results: [{rel_path: PATH, track: 'ultra_dossier', title: XSS, snippet: XSS}]});
    }
    if (call.url.startsWith(KNOWLEDGE + '/doc')) {
      return response({indexed: true, document: {rel_path: PATH, title: XSS, body: '第一行\n' + XSS}});
    }
  }});
  await h.ui.open({initialTab: 'knowledge'});
  h.assertRequest('GET', KNOWLEDGE + '/audit-findings?limit=50');
  assert.match(h.find('audit').textContent, /P1/);
  assert.match(h.find('audit').textContent, /core\/source.py/);
  const severity = h.field(h.modal(), 'severity');
  severity.value = 'P1';
  await severity.emit('change');
  h.assertRequest('GET', KNOWLEDGE + '/audit-findings?severity=P1&limit=50');

  const form = h.form('search');
  h.field(form, 'q').value = '配额 & cache';
  h.field(form, 'track').value = 'ultra_dossier';
  await form.emit('submit');
  const searchUrl = KNOWLEDGE + '/search?' + new URLSearchParams({q: '配额 & cache', track: 'ultra_dossier', limit: 20});
  h.assertRequest('GET', searchUrl);
  await h.action('preview').emit('click');
  h.assertRequest('GET', KNOWLEDGE + '/doc?' + new URLSearchParams({path: PATH}));
  assert.equal(h.find('reader').querySelector('pre').textContent, '第一行\n' + XSS);
  assert.equal(h.modal().querySelector('img'), null);

  await h.action('audit-task').emit('click');
  h.assertRequest('POST', CENTER + '/tasks', {
    tier: 'main', assigned_pool: IDS[1], priority: 'P1', project_id: '', budget_tokens: null,
    title: '修复审计发现 · ' + XSS, description: [finding.file_path, XSS, finding.impact, finding.fix, finding.regression_test].join('\n'),
  });
  await h.action('sync').emit('click');
  h.assertRequest('POST', KNOWLEDGE + '/sync');
  assert.equal(h.requests.filter(call => call.url === searchUrl).length, 2);
  assert.match(h.find('status').textContent, /同步知识索引成功/);
  assert.equal(h.field(form, 'track').value, 'ultra_dossier');
});

test('挂起与关闭中止在途读写，恢复重新读取当前页且丢弃迟到响应', async () => {
  const oldOverview = deferred();
  const oldAudit = deferred();
  const newSearch = deferred();
  const pendingSync = deferred();
  let overviews = 0;
  let audits = 0;
  const h = harness({embedded: true, reply(call, data) {
    if (call.url === CENTER + '/overview') {
      if (++overviews === 1) return oldOverview.promise;
      data.pools[0].name = '恢复后的池';
    }
    if (call.url.startsWith(KNOWLEDGE + '/audit-findings')) {
      return ++audits === 1 ? oldAudit.promise : response({indexed: true, findings: [finding]});
    }
    if (call.url.startsWith(KNOWLEDGE + '/search')) return newSearch.promise;
    if (call.url === KNOWLEDGE + '/sync') return pendingSync.promise;
  }});
  const opening = h.ui.open({initialTab: 'knowledge'});
  const syncing = h.action('sync').emit('click');
  assert.equal(h.requests.length, 4);
  h.suspend();
  assert.ok(h.requests.every(call => call.signal.aborted));
  assert.equal(h.ui.getState().open, true);
  await h.host.resume('quota-command');
  assert.equal(h.ui.getState().overview.pools[0].name, '恢复后的池');
  oldOverview.resolve(response(snapshot()));
  oldAudit.resolve(response({indexed: true, findings: []}));
  pendingSync.resolve(response(success));
  await Promise.all([opening, syncing]);
  assert.equal(overviews, 2, '恢复只重新提交读取请求');
  assert.equal(h.requests.filter(call => call.method === 'POST').length, 1);
  assert.equal(h.ui.getState().overview.pools[0].name, '恢复后的池');
  assert.match(h.find('audit').textContent, /P1/);

  const search = h.form('search');
  h.field(search, 'q').value = 'cache';
  const searching = search.emit('submit');
  const pending = h.assertRequest('GET', KNOWLEDGE + '/search?q=cache&limit=20');
  h.ui.close();
  assert.equal(pending.signal.aborted, true);
  newSearch.resolve(response({results: [{rel_path: PATH, title: '迟到的结果'}]}));
  await searching;
  assert.equal(h.modal(), null);
  assert.equal(h.ui.getState().overview, null);
});

test('本地服务错误公开显示，刷新重试保留上次快照，未建立索引有独立状态', async () => {
  let attempts = 0;
  const h = harness({reply(call) {
    if (call.url === CENTER + '/overview' && ++attempts % 2 === 1) return response({}, 503);
    if (call.url.startsWith(KNOWLEDGE + '/audit-findings')) return response({indexed: false, findings: []});
    if (call.url === KNOWLEDGE + '/sync') return response({status: 'unavailable'});
  }});
  await h.ui.open();
  assert.match(h.find('status').textContent, /读取配额总览失败.*HTTP 503/);
  assert.equal(h.ui.getState().overview, null);
  await h.ui.refresh();
  assert.equal(h.find('status').hidden, true);
  const snapshot = h.ui.getState().overview;
  await h.ui.refresh();
  assert.equal(h.ui.getState().overview, snapshot);
  assert.match(h.find('status').textContent, /HTTP 503/);
  await h.byData('tab', 'knowledge').emit('click');
  assert.match(h.find('audit').textContent, /索引尚未建立/);
  await h.action('sync').emit('click');
  assert.match(h.find('status').textContent, /同步知识索引失败/);
  assert.equal(h.find('status').dataset.level, 'error');
});

test('两个交付文件使用 LF 行尾', () => {
  assert.doesNotMatch(source, /\r/);
  assert.doesNotMatch(readFileSync(new URL(import.meta.url), 'utf8'), /\r/);
});

const SCHEDULES = '/api/scheduled-tasks';
const preset = {
  id: 'daily_report', label: '每日 08:30 生成科研日报', name: '每日科研日报',
  schedule_kind: 'daily', time_of_day: '08:30', weekdays: [], interval_minutes: 300,
  window_hours: '19-23', action_kind: 'generate_report', action_params: {report_kind: 'daily'}, notes: '',
};
const scheduledJob = {
  id: 'sj_test', name: '晚间论文拉取', enabled: true, action_kind: 'nightly_paper_ingest',
  schedule_summary: '每天 20:00', action_label: '拉取新论文入库', run_count: 1,
  next_run_at: '2026-12-03T20:00:00+08:00',
};
const scheduledRun = {
  job_name: scheduledJob.name, started_at: '2026-12-03T13:40:00+08:00',
  trigger: 'manual', status: 'unavailable', duration_ms: 42, summary: '论文拉取暂不可用',
};

function scheduleHarness() {
  const jobs = [{...scheduledJob}];
  const runs = [{...scheduledRun}];
  return harness({reply({method, url, body}) {
    if (url === SCHEDULES && method === 'GET') return response({...success, jobs, runs, presets: [preset]});
    if (url === SCHEDULES && method === 'POST') {
      const job = {...scheduledJob, ...body, id: 'sj_added_' + jobs.length};
      jobs.push(job);
      return response({...success, job});
    }
    const jobUrl = SCHEDULES + '/' + scheduledJob.id;
    if (url === jobUrl + '/run' && method === 'POST') {
      runs.unshift({...scheduledRun, summary: '本次拉取暂不可用'});
      return response({...success, job: jobs[0], run: runs[0]});
    }
    if (url === jobUrl && method === 'PATCH') {
      Object.assign(jobs[0], body);
      return response({...success, job: jobs[0]});
    }
    if (url === jobUrl && method === 'DELETE') {
      jobs.shift();
      return response({...success, deleted_id: scheduledJob.id});
    }
  }});
}

test('定时任务按需读取，展示模板、任务和最近执行记录', async () => {
  const h = scheduleHarness();
  await h.ui.open();
  assert.equal(h.requests.some(call => call.url === SCHEDULES), false);
  await h.byData('tab', 'schedules').emit('click');
  h.assertRequest('GET', SCHEDULES);
  assert.equal(h.find('schedules-badge').textContent, '1');
  const job = h.byData('schedule', scheduledJob.id).textContent;
  assert.match(job, /晚间论文拉取/);
  assert.match(job, /每天 20:00/);
  assert.equal(h.byData('preset', preset.id).textContent, preset.label);
  const history = h.find('panel').querySelector('tbody').textContent;
  for (const text of ['2026-12-03 13:40', '手动', '42 ms', scheduledRun.summary]) assert.ok(history.includes(text));
});

test('新增每日入队和每周报告时仅提交所选周期和动作的字段', async () => {
  const h = scheduleHarness();
  await h.ui.open({initialTab: 'schedules'});
  h.assertRequest('GET', SCHEDULES);
  let form = h.form('schedule');
  const set = (name, value) => {
    const node = h.field(form, name);
    node.value = value;
    return node;
  };
  set('name', '每日入队');
  await set('action_kind', 'enqueue_quota_task').emit('change');
  set('task_title', '  核查引用  ');
  set('task_pool', 'codex_weekly');
  set('task_project_id', 'p1');
  await set('action_kind', 'generate_report').emit('change');
  assert.equal(h.byData('act-group', 'enqueue_quota_task').hidden, true);
  await set('action_kind', 'enqueue_quota_task').emit('change');
  assert.equal(h.field(form, 'task_title').value, '  核查引用  ');
  await form.emit('submit');
  h.assertRequest('POST', SCHEDULES, {
    name: '每日入队', enabled: true, schedule_kind: 'daily', time_of_day: '20:00',
    action_kind: 'enqueue_quota_task', notes: '',
    action_params: {task_title: '核查引用', tier: 'main', assigned_pool: 'codex_weekly', project_id: 'p1',
      priority: 'P1', task_description: '', skip_if_open_duplicate: true},
  });
  form = h.form('schedule');
  set('name', '每周报告');
  await set('schedule_kind', 'weekly').emit('change');
  assert.equal(h.byData('sched-group', 'weekdays').hidden, false);
  await set('action_kind', 'generate_report').emit('change');
  set('report_kind', 'weekly');
  await form.emit('submit');
  h.assertRequest('POST', SCHEDULES, {
    name: '每周报告', enabled: true, schedule_kind: 'weekly', time_of_day: '20:00', weekdays: [4],
    action_kind: 'generate_report', notes: '', action_params: {report_kind: 'weekly'},
  });
  assert.match(h.find('panel').textContent, /每周报告/);
});

test('运行、暂停、启用、删除与模板添加后更新定时任务界面', async () => {
  const h = scheduleHarness();
  await h.ui.open({initialTab: 'schedules'});
  const url = SCHEDULES + '/' + scheduledJob.id;
  await h.action('run-schedule').emit('click');
  h.assertRequest('POST', url + '/run');
  assert.equal(h.find('status').textContent, '本次拉取暂不可用');
  assert.equal(h.find('status').dataset.level, 'error');
  assert.equal(h.requests.filter(call => call.url === CENTER + '/overview').length, 2);
  await h.action('toggle-schedule').emit('click');
  h.assertRequest('PATCH', url, {enabled: false});
  assert.equal(h.find('schedules-badge').hidden, true);
  assert.match(h.action('toggle-schedule').textContent, /启用/);
  await h.action('toggle-schedule').emit('click');
  h.assertRequest('PATCH', url, {enabled: true});
  assert.equal(h.find('schedules-badge').hidden, false);
  await h.action('delete-schedule').emit('click');
  h.assertRequest('DELETE', url);
  assert.equal(h.find('panel').querySelector('[data-qcc-schedule]'), null);
  await h.byData('preset', preset.id).emit('click');
  const {id, label, ...body} = preset;
  h.assertRequest('POST', SCHEDULES, {...body, enabled: true});
  assert.match(h.byData('schedule', 'sj_added_0').textContent, /每日科研日报/);
});

test('MiniMax 展示夜间打分门槛和低分拦截数，默认页无需读取模版', async () => {
  const h = harness();
  Object.assign(h.overview.pools[0].live, {
    paper_scoring_enabled: true, paper_scoring_min_score: 6.5,
    nightly_ingest: {last_ingest_date: '2026-12-03', ingested_count: 8, fulltext_count: 8, rejected_count: 3},
  });
  await h.ui.open();
  const card = h.byData('pool', IDS[0]);
  assert.match(card.innerHTML, /AI 门槛 ≥ 6\.5 分/);
  assert.match(card.innerHTML, /拦截低分 3 篇/);
  assert.ok(h.requests.every(call => call.url !== RUBRIC));
});

test('打分模版展示四个维度并只提交契约字段', async () => {
  const h = harness({reply(call) {
    if (call.method === 'PUT' && call.url === RUBRIC) {
      return response({...rubricResponse, rubric: {...rubricResponse.rubric, ...call.body}});
    }
  }});
  await h.ui.open({initialTab: 'tasks'});
  h.assertRequest('GET', RUBRIC);
  const form = h.form('rubric');
  assert.match(h.byData('preset', 'balanced_research').className, /qcc-primary/);
  assert.equal(form.querySelectorAll('[data-qcc-dim-row]').length, 4);
  for (const [name, expected] of Object.entries({
    min_ingest_score: '6.5', batch_size: '10', grade_s: '8.5', grade_a: '7', grade_b: '5.5',
  })) assert.equal(h.field(form, name).value, expected);
  assert.match(h.find('rubric-slot').innerHTML, /{{papers_json}}/);
  h.field(form, 'enabled').checked = false;
  h.field(form, 'min_ingest_score').value = '7.5';
  h.field(form, 'dim_label_relevance').value = ' 贴合度 ';
  h.field(form, 'dim_weight_relevance').value = '0.5';
  h.field(form, 'dim_criteria_relevance').value = ' 对照当前课题 ';
  h.field(form, 'prompt_template').value = ' {{papers_json}} ';
  h.field(form, 'custom_instructions').value = ' 重视复现 ';
  const title = h.field(h.form('task'), 'title');
  title.value = '未保存任务';
  await form.emit('submit');
  h.assertRequest('PUT', RUBRIC, {
    ...rubricPayload, enabled: false, min_ingest_score: 7.5,
    dimensions: [{key: 'relevance', label: '贴合度', weight: 0.5, criteria: '对照当前课题'},
      ...rubricPayload.dimensions.slice(1)],
    prompt_template: ' {{papers_json}} ', custom_instructions: '重视复现',
  });
  assert.equal(h.field(h.form('task'), 'title').value, '未保存任务');
});

test('应用预设后预览当前草稿，保留表单与原始文本', async () => {
  const preset = {...rubricPayload, preset_id: 'method_hunter'};
  const h = harness({reply(call) {
    if (call.url === RUBRIC + '/preset') return response({...rubricResponse, rubric: preset, rendered_preview: ''});
    if (call.url === RUBRIC + '/preview') return response({...success, rendered_preview: XSS});
  }});
  await h.ui.open();
  await h.byData('tab', 'tasks').emit('click');
  await h.byData('preset', 'method_hunter').emit('click');
  h.assertRequest('POST', RUBRIC + '/preset', {preset_id: 'method_hunter'});
  assert.match(h.byData('preset', 'method_hunter').className, /qcc-primary/);
  assert.equal(h.find('rubric-preview').textContent, '');
  const form = h.form('rubric');
  h.field(form, 'prompt_template').value = '新草稿 {{papers_json}}';
  await h.action('preview-rubric').emit('click');
  h.assertRequest('POST', RUBRIC + '/preview', {...preset, prompt_template: '新草稿 {{papers_json}}'});
  assert.equal(h.find('rubric-preview').textContent, XSS);
  assert.equal(h.find('rubric-preview').hidden, false);
  assert.equal(h.form('rubric'), form);
  assert.equal(h.field(form, 'prompt_template').value, '新草稿 {{papers_json}}');
});

test('旧后端缺少打分接口时，保留任务草稿且不覆盖保存状态', async () => {
  const pending = deferred();
  const h = harness({reply(call) {
    if (call.url === RUBRIC) return pending.promise;
  }});
  await h.ui.open();
  const loading = h.byData('tab', 'tasks').emit('click');
  await h.form('charter').emit('submit');
  h.field(h.form('task'), 'title').value = '保留草稿';
  pending.resolve(response({}, 404));
  await loading;
  assert.equal(h.field(h.form('task'), 'title').value, '保留草稿');
  assert.equal(h.find('status').textContent, '保存边界宪章成功。');
  assert.match(h.find('rubric-slot').textContent, /暂不可用/);
  assert.equal(h.find('status').textContent, '保存边界宪章成功。');
});

const committeePolicy = {
  aggregation: 'weighted_mean', min_judges_quorum: 1, disagreement_threshold: 2,
  judges: [
    {id: 'minimax_flash', label: 'MiniMax Flash', provider: 'minimax_code', model: 'MiniMax-M3.1-Flash', weight: 1, enabled: true},
    {id: 'codex_judge', label: 'Codex', provider: 'codex_cli', model: '', weight: 1, enabled: false},
    {id: 'agy_gemini', label: 'Gemini', provider: 'antigravity_cli', model: 'gemini', weight: 1, enabled: true},
  ],
};

function committeeHarness() {
  return harness({reply(call) {
    if (call.url === RUBRIC + '/preview') return response({...success, rendered_preview: '评审团预览'});
    if (call.url === RUBRIC) return response({
      ...rubricResponse,
      available_providers: {minimax_code: true, codex_cli: false, antigravity_cli: true},
      rubric: {...rubricResponse.rubric, ...committeePolicy, ...call.body},
    });
  }});
}

test('MiniMax 夜间打分门槛显示评审团模型数', async () => {
  const h = harness();
  Object.assign(h.overview.pools[0].live, {
    paper_scoring_enabled: true, paper_scoring_min_score: 6.5, paper_scoring_judges_count: 2,
  });
  await h.ui.open();
  assert.match(h.byData('pool', IDS[0]).textContent, /AI 门槛 ≥ 6\.5 分（2 模型评审团）/);
});

test('任务页展示评审团策略、评委配置和提供方状态', async () => {
  const h = committeeHarness();
  await h.ui.open({initialTab: 'tasks'});
  const form = h.form('rubric');
  assert.match(form.textContent, /多模型评审团（消除单模型偏见，并行打分）/);
  assert.equal(form.querySelectorAll('[data-qcc-judge-row]').length, committeePolicy.judges.length);
  assert.match(h.byData('judge-row', 'minimax_flash').textContent, /MiniMax Flash.*minimax_code.*已就绪/s);
  assert.match(h.byData('judge-row', 'codex_judge').textContent, /Codex.*codex_cli.*未安装/s);
  const aggregation = h.field(form, 'aggregation');
  assert.equal(aggregation.value, 'weighted_mean');
  assert.deepEqual([...aggregation.querySelectorAll('option')].map(option => option.value),
    ['weighted_mean', 'median', 'trimmed_mean', 'conservative_min']);
  assert.equal(h.field(form, 'min_judges_quorum').value, '1');
  assert.equal(h.field(form, 'disagreement_threshold').value, '2');
  for (const judge of committeePolicy.judges) {
    assert.equal(h.field(form, 'judge_enabled_' + judge.id).checked, judge.enabled);
    assert.equal(h.field(form, 'judge_model_' + judge.id).value, judge.model);
    assert.equal(h.field(form, 'judge_weight_' + judge.id).value, String(judge.weight));
  }
});

test('打分模版保存和预览提交相同的评审团草稿', async () => {
  const h = committeeHarness();
  await h.ui.open({initialTab: 'tasks'});
  const form = h.form('rubric');
  h.field(form, 'judge_enabled_minimax_flash').checked = false;
  h.field(form, 'judge_enabled_codex_judge').checked = true;
  h.field(form, 'judge_model_codex_judge').value = ' gpt-5 ';
  h.field(form, 'judge_weight_codex_judge').value = '1.5';
  h.field(form, 'aggregation').value = 'median';
  h.field(form, 'min_judges_quorum').value = '2';
  h.field(form, 'disagreement_threshold').value = '1.5';
  const [minimax, codex, gemini] = committeePolicy.judges;
  const expected = {
    ...rubricPayload, aggregation: 'median', min_judges_quorum: 2, disagreement_threshold: 1.5,
    judges: [{...minimax, enabled: false}, {...codex, enabled: true, model: 'gpt-5', weight: 1.5}, gemini],
  };
  await h.action('preview-rubric').emit('click');
  h.assertRequest('POST', RUBRIC + '/preview', expected);
  await form.emit('submit');
  h.assertRequest('PUT', RUBRIC, expected);
});

test('启用打分时取消所有评委会阻止保存', async () => {
  const h = committeeHarness();
  await h.ui.open({initialTab: 'tasks'});
  const form = h.form('rubric');
  for (const {id} of committeePolicy.judges) h.field(form, 'judge_enabled_' + id).checked = false;
  await form.emit('submit');
  assert.equal(h.find('status').textContent, '启用评分时至少需要勾选 1 个评委模型。');
  assert.equal(h.find('status').dataset.level, 'error');
  assert.ok(h.requests.every(call => call.method !== 'PUT' || call.url !== RUBRIC));
});

const HARVEST = CENTER + '/harvester';
function harvestHarness(extra = {}) {
  return harness({reply(call) {
    if (call.url === HARVEST + '/status') return response({status: 'ok',
      profiles: {minimax_code: {name: XSS, transport: 'cli_session', pacing_mode: 'rolling_harvest', work_mode: 'auto', max_units_per_run: 24, enabled: false},
        'custom/a?': {name: 'Custom', transport: 'http_openai', work_mode: 'project_only', enabled: true}},
      states: {minimax_code: {phase: 'IDLE', stats: {cache_hit_rate_pct: 93.2, total_tokens: 120000}, last_error: XSS}},
      stats: {cache_hit_rate_pct: 92.8, total_tokens: 500000, deliverables_written: 12, proposals_created: 2},
      running: ['minimax_code'], graveyard_count: 3, user_active: true,
      runs: [{started_at: '2026-12-04', profile_id: XSS, phase: XSS, stopped_reason: XSS, deliverables: [XSS]}], ...extra});
    if (call.url === HARVEST + '/graveyard') return response({status: 'ok', entries: [{title: XSS, reason: XSS, verdict: XSS}]});
    if (call.url === HARVEST + '/control') return response({status: 'ok', started: true,
      ...(call.body.action === 'preview_plan' ? {plan: {effective_tier: 'main', reason: XSS, packs: [XSS], units: [XSS], pack_sizes: [420000], expected_cache_reuse_units: 5}} : {})});
    if (call.url === '/api/scheduled-tasks' && call.method === 'GET') return response({status: 'ok', jobs: [], runs: []});
  }});
}

test('自治推进按需加载、安全渲染，预览与控制、定时切换和删除请求准确', async () => {
  const h = harvestHarness();
  await h.ui.open();
  assert.equal(h.requests.filter(call => call.url.startsWith(HARVEST)).length, 0);
  await h.byData('tab', 'harvester').emit('click');
  h.assertRequest('GET', HARVEST + '/status', undefined);
  h.assertRequest('GET', HARVEST + '/graveyard', undefined);
  assert.match(h.find('panel').textContent, /92.8%/);
  assert.match(h.find('panel').textContent, /前台活跃·自动让路/);
  assert.equal(h.find('panel').querySelectorAll('img').length, 0);
  assert.ok(h.find('panel').textContent.includes(XSS));
  assert.equal(h.byData('harvester-profile', 'minimax_code').querySelectorAll('[data-qcc-action]').length, 5);
  for (const [button, action] of [['preview', 'preview_plan'], ['run-once', 'run_once'], ['start', 'start'], ['stop', 'stop']]) {
    await h.action('harvester-' + button, h.byData('harvester-profile', 'minimax_code')).emit('click');
    h.assertRequest('POST', HARVEST + '/control', {action, profile_id: 'minimax_code', work_mode: 'auto', max_units: 24, allow_explore: true});
  }
  assert.match(h.find('harvester-preview').textContent, /420000/);
  assert.ok(h.find('harvester-preview').textContent.includes(XSS));
  assert.equal(h.find('harvester-preview').querySelectorAll('img').length, 0);
  await h.action('harvester-toggle', h.byData('harvester-profile', 'minimax_code')).emit('click');
  h.assertRequest('PUT', HARVEST + '/profiles/minimax_code', {enabled: true});
  await h.action('harvester-delete', h.byData('harvester-profile', 'custom/a?')).emit('click');
  h.assertRequest('DELETE', HARVEST + '/profiles/custom%2Fa%3F', undefined);
  await h.action('harvester-clear-graveyard').emit('click');
  h.assertRequest('POST', HARVEST + '/graveyard/clear', {});
  const before = h.requests.filter(call => call.url === HARVEST + '/status').length;
  await h.ui.refresh();
  assert.equal(h.requests.filter(call => call.url === HARVEST + '/status').length, before + 1);
  await h.ui.close();
});

test('API 档案按传输协议白名单提交，环境凭证无明文密钥', async () => {
  const h = harvestHarness();
  await h.ui.open({initialTab: 'harvester'});
  let form = h.form('harvester-profile');
  for (const [name, val] of Object.entries({profile_id: 'anthropic/a?', name: XSS, transport: 'http_anthropic',
    base_url: 'https://example.test', api_key_source: 'env', api_key_env: 'ANTHROPIC_API_KEY', model: 'claude'})) h.field(form, name).value = val;
  await form.emit('submit');
  const body = {name: XSS, transport: 'http_anthropic', model: 'claude', pacing_mode: 'rolling_harvest', work_mode: 'auto', active_hours: '00-23',
    base_url: 'https://example.test', api_key_source: 'env', api_key_env: 'ANTHROPIC_API_KEY', workers: 4, cache_ttl_seconds: 270, max_units_per_run: 24,
    enabled: false, yield_on_user_activity: true, allow_web_paper_search: true, session_mode: 'new_thread', user_reserve_pct: 10, pre_reset_flush_minutes: 45, weekly_flush_buffer_minutes: 60};
  const call = h.assertRequest('PUT', HARVEST + '/profiles/anthropic%2Fa%3F', body);
  assert.equal(Object.hasOwn(call.body, 'api_key'), false);
  assert.equal(Object.hasOwn(call.body, 'cli_provider'), false);
  form = h.form('harvester-profile');
  h.field(form, 'profile_id').value = 'cli';
  h.field(form, 'name').value = 'CLI';
  await form.emit('submit');
  h.assertRequest('PUT', HARVEST + '/profiles/cli', {name: 'CLI', transport: 'cli_session', model: '', pacing_mode: 'rolling_harvest', work_mode: 'auto',
    active_hours: '00-23', cli_provider: 'minimax_code', workers: 4, cache_ttl_seconds: 270, max_units_per_run: 24, enabled: false, yield_on_user_activity: true, allow_web_paper_search: true, session_mode: 'new_thread', user_reserve_pct: 10, pre_reset_flush_minutes: 45, weekly_flush_buffer_minutes: 60});
  await h.ui.close();
});

test('定时任务支持高缓存配额自治推进参数与默认探索开关', async () => {
  const h = harvestHarness();
  await h.ui.open({initialTab: 'schedules'});
  const form = h.form('schedule');
  h.field(form, 'name').value = '自治定时';
  h.field(form, 'action_kind').value = 'harvest_provider_quota';
  await h.field(form, 'action_kind').emit('change');
  assert.equal(h.field(form, 'harvest_max_units').disabled, false);
  await form.emit('submit');
  h.assertRequest('POST', '/api/scheduled-tasks', {name: '自治定时', enabled: true, schedule_kind: 'daily', action_kind: 'harvest_provider_quota', notes: '', time_of_day: '20:00',
    action_params: {profile_id: 'minimax_code', work_mode: 'auto', max_units: 16, allow_explore: true}});
  await h.ui.close();
});

test('总览展示三课题 MiniMax 推进看板，知识库免关键词直览，新课题提案支持筛选与一键立项', async () => {
  const docPath = 'nightly_ingests/2026-12-05_p1/06_nightly_exec_brief.md';
  const divPath = 'divergent/W28_abcd/08_redteam_tournament.md';
  const h = harness({reply(call, data) {
    if (call.url === CENTER + '/overview') {
      return response({
        ...data,
        proposals: [
          {...data.proposals[0], project_id: 'p1'},
          {id: 'qp_new_topic', title: '跨视角程序化评测新课题', source_pool: IDS[0], project_id: '',
            summary: '新方向摘要', evidence_paths: [divPath], min_verification_cost: '2 天', expected_gain: '新基准', status: 'pending'},
        ],
        project_progress: {
          indexed: true,
          projects: [{
            project_id: 'p1', title: '主线课题', stage: 'experiment',
            papers_total: 71, deep_dive_count: 71, four_part_count: 71,
            mega_dossier_count: 840, nightly_brief_count: 18,
            latest_exec_brief: {rel_path: docPath, title: '夜间执行简报', excerpt: '捕获新竞品需收缩边界'},
            latest_scoop_alert: {rel_path: 'nightly_ingests/2026-12-05_p1/01_scoop_alert.md', title: '抢先预警', excerpt: '核心风险'},
          }],
          divergent: {total_docs: 8, recent: [{rel_path: divPath, title: '新课题红队精选', excerpt: '推荐 3 个新方向'}]},
        },
      });
    }
    if (call.url.startsWith(KNOWLEDGE + '/audit-findings')) return response({indexed: true, findings: []});
    if (call.url.startsWith(KNOWLEDGE + '/recent')) {
      return response({indexed: true, total: 1, items: [{rel_path: docPath, track: 'nightly_ingest', track_label: '夜间新论文简报', title: '夜间执行简报', excerpt: '最新结论'}]});
    }
    if (call.url.startsWith(KNOWLEDGE + '/doc')) {
      return response({indexed: true, document: {rel_path: docPath, title: '夜间执行简报', body: '# 夜间执行简报正文'}});
    }
    if (call.url === '/api/research-projects' && call.method === 'POST') {
      return response({status: 'ok', project: {id: call.body.request_id, title: call.body.title}}, 201);
    }
  }});
  await h.ui.open();
  const progress = h.modal().querySelector('#qcc-project-progress');
  assert.ok(progress);
  assert.match(progress.textContent, /主线课题/);
  assert.match(progress.textContent, /840/);
  assert.match(progress.textContent, /捕获新竞品需收缩边界/);

  await h.action('browse-project', progress).emit('click');
  assert.equal(h.ui.getState().tab, 'knowledge');
  h.assertRequest('GET', KNOWLEDGE + '/recent?limit=30&project_id=p1');
  assert.match(h.find('results').textContent, /夜间新论文简报/);

  await h.byData('tab', 'proposals').emit('click');
  await h.byData('proposal-filter', 'new_topic').emit('click');
  assert.equal(h.modal().querySelectorAll('[data-qcc-proposal]').length, 1);
  const newCard = h.byData('proposal', 'qp_new_topic');
  await h.action('create-project', newCard).emit('click');
  const created = h.requests.find(call => call.url === '/api/research-projects' && call.method === 'POST');
  assert.ok(created);
  assert.equal(created.body.title, '跨视角程序化评测新课题');
  assert.equal(created.body.stage, 'idea');
  await h.ui.close();
});

test('双层限额和 AutoResearch 策略按白名单提交，空值不进入载荷', async () => {
  const h = harvestHarness();
  await h.ui.open({initialTab: 'harvester'});
  const form = h.form('harvester-profile');
  const values = {profile_id: 'dual', name: '双层', pacing_mode: 'dual_window_flush', work_mode: 'new_problem_first',
    max_tokens_per_window: '50000', weekly_max_tokens: '300000', weekly_reset_at: '2026-12-13T00:00:00+08:00',
    weekly_flush_buffer_minutes: '90', user_reserve_pct: '0', pre_reset_flush_minutes: '0', session_mode: 'append_session', target_session_id: 'session/a?'};
  for (const [name, val] of Object.entries(values)) h.field(form, name).value = val;
  h.field(form, 'allow_web_paper_search').checked = false;
  await form.emit('submit');
  h.assertRequest('PUT', HARVEST + '/profiles/dual', {name: '双层', transport: 'cli_session', model: '',
    pacing_mode: 'dual_window_flush', work_mode: 'new_problem_first', active_hours: '00-23', cli_provider: 'minimax_code',
    workers: 4, cache_ttl_seconds: 270, max_units_per_run: 24, enabled: false, yield_on_user_activity: true,
    allow_web_paper_search: false, session_mode: 'append_session', target_session_id: 'session/a?',
    max_tokens_per_window: 50000, weekly_max_tokens: 300000, weekly_reset_at: values.weekly_reset_at,
    weekly_flush_buffer_minutes: 90, user_reserve_pct: 0, pre_reset_flush_minutes: 0});
  await h.ui.close();
});

test('档案安全显示双层限额、防撞线预测并保持按钮契约', async () => {
  const h = harvestHarness({profiles: {minimax_code: {name: '双层', max_tokens_per_window: 50000, weekly_max_tokens: 300000}},
    pacing_preview: {minimax_code: {should_run: true, reason: 'weekly_flush_multi_window', run_token_cap: 40000,
      five_hour_safe_remaining: 41000, weekly_remaining: 160000, weekly_windows_needed: 4, safe_from_5h_trip: true},
      'unused': {reason: XSS}}});
  await h.ui.open({initialTab: 'harvester'});
  const card = h.byData('harvester-profile', 'minimax_code');
  for (const text of ['50000', '300000', '41000', '160000', '预计所需 5h 窗数 4', '不触 5h 限额', '周临期跨窗清仓']) assert.ok(card.textContent.includes(text));
  assert.equal(card.querySelectorAll('[data-qcc-action]').length, 5);
  await h.ui.close();

  const unsafe = harvestHarness({pacing_preview: {minimax_code: {reason: XSS, five_hour_safe_remaining: XSS, weekly_remaining: XSS, weekly_windows_needed: XSS}}});
  await unsafe.ui.open({initialTab: 'harvester'});
  assert.ok(unsafe.byData('harvester-profile', 'minimax_code').textContent.includes(XSS));
  assert.equal(unsafe.find('panel').querySelectorAll('img').length, 0);
  await unsafe.ui.close();
});

test('三要素总结完整、安全且仅显示最近五条', async () => {
  const h = harvestHarness({runs: Array.from({length: 7}, (_, i) => ({profile_id: 'profile-' + i,
    session_title: XSS, started_at: '2026-12-04', session_id: XSS,
    autoresearch_summary: {what: '任务' + XSS, how: '方法' + XSS, result: '结果' + XSS}}))});
  await h.ui.open({initialTab: 'harvester'});
  const panel = h.find('panel');
  for (const label of ['推进的任务 / 问题：任务', '如何推进：方法', '推进结果：结果']) {
    assert.equal(panel.textContent.split(label + XSS).length - 1, 5);
  }
  assert.equal(panel.querySelectorAll('img').length, 0);
  assert.equal(panel.querySelectorAll('[data-qcc-action]').filter(node => node.dataset.qccAction === 'harvester-open-session').length, 12);
  assert.equal(h.action('harvester-open-session').dataset.qccSessionId, XSS);
  await h.ui.close();
});

test('查看对话与总结入口关闭弹窗、清理待处理状态并加载对话，兼容旧入口', async () => {
  for (const [index, legacy] of [[0, false], [1, false], [1, true]]) {
    const sid = 'session/a?';
    const h = harvestHarness({runs: [{session_id: sid, autoresearch_summary: {what: '任务', how: '方法', result: '结果'}}]});
    const calls = [];
    h.window.ProjectChat = {clearPending: () => calls.push('clear')};
    h.window.setActivity = value => calls.push(value);
    const load = value => { assert.equal(h.ui.getState().open, false); calls.push(value); };
    if (legacy) h.window.loadSession = load;
    else h.window.Chat = {loadSession: load};
    await h.ui.open({initialTab: 'harvester'});
    const buttons = h.find('panel').querySelectorAll('[data-qcc-action]').filter(node => node.dataset.qccAction === 'harvester-open-session');
    assert.match(buttons[0].textContent, /打开推进对话/);
    assert.match(buttons[1].textContent, /查看对话/);
    await buttons[index].emit('click');
    assert.deepEqual(calls, ['clear', 'chat', sid]);
    assert.equal(h.modal(), null);
  }
});

test('档案表单按连接、双层限额和会话策略动态显隐，并支持载入编辑与本地时间转换', async () => {
  const h = harvestHarness({profiles: {
    minimax_code: {name: 'MiniMax 5h', transport: 'cli_session', cli_provider: 'minimax_code', model: 'minimax/MiniMax-M3.1-Flash',
      pacing_mode: 'dual_window_flush', work_mode: 'new_problem_first', max_tokens_per_window: 100000,
      weekly_max_tokens: 500000, weekly_reset_at: '2026-12-13T18:30:00+08:00', session_mode: 'new_thread'},
    claude_api: {name: 'Claude API', transport: 'http_anthropic', base_url: 'https://api.example.test/v1',
      api_key_source: 'env', api_key_env: 'ANTHROPIC_API_KEY', model: 'claude', pacing_mode: 'dual_window_flush',
      work_mode: 'new_problem_first', session_mode: 'append_session', target_session_id: 'sid_1'},
  }});
  await h.ui.open({initialTab: 'harvester'});
  const form = h.form('harvester-profile');
  const group = name => h.byData('harv-group', name, form);
  assert.equal(group('cli').hidden, false);
  assert.equal(group('http').hidden, true);
  assert.equal(group('weekly').hidden, true);
  assert.equal(group('target_session').hidden, true);

  h.field(form, 'transport').value = 'http_anthropic';
  await h.field(form, 'transport').emit('change');
  assert.equal(group('cli').hidden, true);
  assert.equal(group('http').hidden, false);

  h.field(form, 'pacing_mode').value = 'dual_window_flush';
  await h.field(form, 'pacing_mode').emit('change');
  assert.equal(group('weekly').hidden, false);

  h.field(form, 'session_mode').value = 'append_session';
  await h.field(form, 'session_mode').emit('change');
  assert.equal(group('target_session').hidden, false);

  const picker = h.find('panel').querySelector('[data-qcc-harvester-edit-picker]');
  picker.value = 'minimax_code';
  await picker.emit('change');
  assert.equal(h.field(form, 'profile_id').value, 'minimax_code');
  assert.equal(h.field(form, 'model').value, 'minimax/MiniMax-M3.1-Flash');
  assert.equal(h.field(form, 'weekly_reset_at').value, '2026-12-13T18:30');
  assert.equal(group('cli').hidden, false);
  assert.equal(group('http').hidden, true);
  assert.equal(group('weekly').hidden, false);

  await form.emit('submit');
  const put = h.requests.find(call => call.method === 'PUT' && call.url === HARVEST + '/profiles/minimax_code');
  assert.ok(put);
  assert.match(put.body.weekly_reset_at, /^2026-12-13T18:30:00[+-]\d{2}:\d{2}$/);

  const form2 = h.form('harvester-profile');
  h.field(form2, 'profile_id').value = 'codex_cli';
  h.field(form2, 'name').value = 'Codex CLI';
  h.field(form2, 'cli_provider').value = 'codex_cli';
  h.field(form2, 'model').value = 'gpt-6.2-sol';
  h.field(form2, 'effort').value = 'high';
  h.field(form2, 'pool_id').value = 'codex_weekly';
  await form2.emit('submit');
  const putCodex = h.requests.find(call => call.method === 'PUT' && call.url === HARVEST + '/profiles/codex_cli');
  assert.ok(putCodex);
  assert.equal(putCodex.body.effort, 'high');
  assert.equal(putCodex.body.pool_id, 'codex_weekly');
  await h.ui.close();
});

test('MiniMax 闲时待机状态与 2x 窗口说明正确渲染', async () => {
  const h = harness();
  Object.assign(h.overview.pools[0].live, {
    phase: 'WAITING_OFF_PEAK',
    minimax_off_peak_only: true,
    minimax_active_hours: '23:00–20:00',
    minimax_active_hours_raw: '23-19',
    minimax_in_off_peak: false,
    minimax_in_active_window: false,
    next_active_at: '2026-12-07T23:00:00+08:00',
  });
  await h.ui.open();
  const card = h.byData('pool', IDS[0]);
  assert.ok(card.textContent.includes('🌙 闲时待机'));
  assert.ok(card.textContent.includes('🌙 错峰窗口：23:00–20:00（当前蓄力避峰 · 零探测待机 · 下次恢复 2026-12-07 23:00）'));
  await h.ui.close();

  const daytime = harness();
  Object.assign(daytime.overview.pools[0].live, {
    phase: 'ACTIVE_DRAIN',
    minimax_off_peak_only: true,
    minimax_active_hours: '23:00–20:00',
    minimax_active_hours_raw: '23-19',
    minimax_in_off_peak: false,
    minimax_in_active_window: true,
  });
  await daytime.ui.open();
  assert.ok(daytime.byData('pool', IDS[0]).textContent.includes('当前白天 1× 运行 · 20:00–23:00 自动留给 23:00 2×'));
  await daytime.ui.close();
});

test('设置 LLM 页内嵌额度卡片支持渲染、预设切换与白名单保存错峰策略', async () => {
  const h = harness();
  Object.assign(h.overview.charter, {
    minimax_off_peak_only: true,
    minimax_active_hours: '23-19',
    nightly_ingest_window: '0-4',
    updated_at: '2026-12-07T00:00:00+00:00',
  });
  Object.assign(h.overview.pools[0].live, {
    phase: 'WAITING_FOR_RESET',
    minimax_off_peak_only: true,
    minimax_active_hours: '23:00–20:00',
    minimax_active_hours_raw: '23-19',
    nightly_ingest_window_raw: '0-4',
    minimax_in_off_peak: false,
    minimax_in_active_window: true,
  });
  const slot = new TestElement('div');
  await h.ui.mountSettingsCard(slot);
  assert.ok(slot.textContent.includes('MiniMax Code'));
  assert.ok(slot.textContent.includes('Codex CLI'));
  assert.ok(slot.textContent.includes('23:00–20:00'));

  const presetBtn = slot.querySelectorAll('button').find(b => b.dataset?.qccPresetHours === '23-8');
  await presetBtn.emit('click');
  const findInput = name => slot.querySelectorAll('input').find(i => i.name === name);
  assert.equal(findInput('minimax_active_hours').value, '23-8');
  assert.equal(findInput('nightly_ingest_window').value, '23-8');

  const saveBtn = slot.querySelectorAll('button').find(b => b.dataset?.qccSettingsAction === 'save-schedule');
  await saveBtn.emit('click');
  const putCall = h.requests.find(call => call.method === 'PUT' && call.url === CENTER + '/charter');
  assert.ok(putCall);
  assert.equal(Object.hasOwn(putCall.body, 'updated_at'), false);
  assert.equal(putCall.body.minimax_off_peak_only, true);
  assert.equal(putCall.body.minimax_active_hours, '23-8');
  assert.equal(putCall.body.nightly_ingest_window, '23-8');
});
