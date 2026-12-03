import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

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
  vm.runInNewContext(source, {
    window, document, AbortController, URLSearchParams,
    fetch(url, init) {
      assert.equal(init.credentials, 'same-origin');
      assert.equal(init.cache, 'no-store');
      if (init.body) assert.equal(init.headers['Content-Type'], 'application/json');
      const call = {url, method: init.method, signal: init.signal, body: init.body && JSON.parse(init.body)};
      requests.push(call);
      return reply?.(call, overview) ?? response(url === CENTER + '/overview' ? overview : success);
    },
  });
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
    copies, crossLinks, requests, overview, document, trigger, suspend, host: window.StudioHost, lifecycle: () => lifecycle};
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
  assert.equal(enabled.checked, true);
  assert.equal(window.value, '19-23');
  assert.equal(maxPapers.value, '24');
  enabled.checked = false;
  window.value = '20-22';
  maxPapers.value = '36';
  h.field(scope, 'allowed_project_ids').checked = true;
  h.field(scope, 'allow_codebase_audit').checked = false;
  h.field(scope, 'exploration_ratio_pct').value = '42';
  h.field(scope, 'redlines').value = '先验证\n\n 第二条 ';
  h.field(scope, 'custom_focus').value = '做对照实验';
  await scope.emit('submit');
  h.assertRequest('PUT', CENTER + '/charter', {
    ...charter, allowed_project_ids: ['archived', 'p1'], allow_codebase_audit: false,
    nightly_ingest_enabled: false, nightly_ingest_window: '20-22', nightly_ingest_max_papers: 36,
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
  assert.equal(h.requests.length, 3);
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
