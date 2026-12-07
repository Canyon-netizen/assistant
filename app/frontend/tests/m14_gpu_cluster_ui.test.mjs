import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/gpu-cluster.js', import.meta.url), 'utf8');
const API = '/api/gpu-cluster';
const XSS = '<img src=x onerror="alert(1)">';
const UUID = 'GPU-00f90021-a8da-2428-6658-000000000001';
const OTHER_UUID = 'GPU-00f90021-a8da-2428-6658-000000000002';
const THIRD_UUID = 'GPU-00f90021-a8da-2428-6658-000000000003';
const FOURTH_UUID = 'GPU-00f90021-a8da-2428-6658-000000000004';

const node = (alias, fields = {}) => ({
  alias, label: '', banned: false, ban_reason: '', notes: '', default_log_path: '', role_hint: '', ...fields,
});
const gpu = (fields = {}) => ({
  index: 0, uuid: UUID, name: 'NVIDIA RTX PRO 6000', memory_total_mib: 49152,
  memory_used_mib: 400, memory_free_mib: 48752, utilization_gpu: 0, temperature_gpu: 42,
  is_fast: true, is_blackwell: true, ...fields,
});
const snapshot = (gpus = [gpu()], apps = []) => ({
  status: 'ok', gpus, apps, half_quota_limit: 1, free_gpus: gpus.filter(card => card.memory_used_mib < 500),
});
const hostMetrics = (fields = {}) => ({
  memory: {used_mib: 43520, total_mib: 98304, used_percent: 44.3, swap_used_mib: 1024, swap_total_mib: 4096},
  cpu: {cores: 64, load_1m: 8.2, load_5m: 5.5, load_15m: 4.01},
  disks: [{mount: '/', used_gib: 90, total_gib: 100, avail_gib: 10, used_percent: 90, high_usage: true}],
  ...fields,
});
const overviewProbe = (alias, fields = {}) => ({
  ...snapshot(), node_alias: alias, current_uid: 1001, owner_complete: true, unknown_owner_pids: [],
  own_gpu_uuids: [], own_pids: [], zero_util_alerts: [], ...fields,
});
const log = (fields = {}) => ({
  status: 'ok', series: [{name: 'loss', points: [{step: 1, value: 0.6}, {step: 9, value: 0.2}],
    latest: 0.2, min: 0.2, max: 0.6}], alerts: [], line_count: 2, tail_excerpt: '', ...fields,
});
const reply = (data, status = 200, headers = {}) => ({
  ok: status < 400, status, headers: new Headers({ETag: '"nodes"', ...headers}), json: async () => structuredClone(data),
});
const portable = data => JSON.parse(JSON.stringify(data));
const discovery = (candidates = [], fields = {}) => ({
  status: 'ok', config_exists: true, source_summary: '~/.ssh/config', filtered_git_count: 0, candidates, ...fields,
});
const candidate = (alias, fields = {}) => ({
  alias, already_saved: false, saved_banned: false, matches_banned_target: false, banned_match_alias: '', ...fields,
});

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

class Dialog extends Element {
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function harness(answer) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body><button id="trigger">打开</button></body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.createElement = tag => tag === 'dialog' ? new Dialog(tag) : new Element(tag);
  document.getElementById = id => document.querySelector('#' + id);
  document.focusEvents = [];
  Element.prototype.focus = function () {
    let root = this;
    while (root.parentNode) root = root.parentNode;
    root.activeElement = this;
    root.focusEvents?.push({id: this.id, disabled: this.disabled});
  };
  Object.defineProperty(Element.prototype, 'isConnected', {
    configurable: true,
    get() { return this.tag === 'document' || this.parentNode?.isConnected === true; },
  });
  const timers = new Map(), calls = [], clipboard = [];
  const window = {navigator: {clipboard: {writeText: async text => { clipboard.push(text); }}}};
  vm.runInContext(source, ensureUtilInContext({
    AbortController, document, window,
    fetch: (url, init) => {
      const path = url.slice(API.length);
      assert.equal(url, API + path);
      assert.equal(init.credentials, 'same-origin');
      assert.equal(init.cache, 'no-store');
      const call = {path, method: init.method, body: init.body && JSON.parse(init.body),
        signal: init.signal, headers: init.headers};
      calls.push(call);
      return answer(call);
    },
    setTimeout: (fn, delay) => {
      const timer = Symbol();
      timers.set(timer, {fn, delay});
      return timer;
    },
    clearTimeout: key => timers.delete(key),
  }));

  const panel = window.GpuClusterPanel;
  const trigger = document.querySelector('#trigger');
  const dialog = () => document.querySelector('#ra-gpu-cluster-modal');
  const find = name => document.querySelector('#gpu-' + name);
  const action = (name, index = 0) => walk(dialog()).filter(el => el.dataset.action === name)[index];
  const change = (id, value) => {
    find(id).value = value;
    return find(id).emit('change');
  };
  const input = (id, value) => {
    find(id).value = value;
    return find(id).emit('input');
  };
  const checkbox = (element, checked = true) => {
    element.checked = checked;
    return element.emit('change');
  };
  return {panel, trigger, document, dialog, find, action, calls, timers, clipboard, change, input, checkbox, window};
}

test('本地空转判断保留阈值边界，SVG 处理稀疏步数、单点和极值并转义名称', () => {
  const {panel} = harness(() => {});
  const gpus = [
    gpu({uuid: OTHER_UUID, memory_used_mib: 4096}),
    gpu({memory_used_mib: 4097, utilization_gpu: 9}),
    gpu({memory_used_mib: 16000, utilization_gpu: 10}),
    gpu({memory_used_mib: 16000, utilization_gpu: null}),
  ];
  const alerts = panel.evaluateLocalAlerts(gpus, [
    {gpu_uuid: UUID.toLowerCase(), pid: 91}, {gpu_uuid: UUID, pid: 31}, {gpu_uuid: UUID, pid: 91},
  ]);
  assert.equal(alerts.length, 1);
  assert.deepEqual(portable(alerts[0].pids), [31, 91]);
  assert.equal(alerts[0].code, 'ZERO_UTIL_BAN_RISK');
  assert.equal(alerts[0].severity, 'critical');
  assert.match(alerts[0].remediation, /自己的空转任务/);

  const chart = panel.renderSparklineSvg({name: XSS, points: [
    {step: 0, value: -1.7e308}, {step: 10, value: 0}, {step: 100, value: 1.7e308},
    {step: NaN, value: 2}, {step: 300, value: Infinity},
  ]});
  assert.match(chart, /<svg[^>]+role="img"/);
  assert.match(chart, /points="6\.00,52\.00 28\.80,29\.00 234\.00,6\.00"/);
  assert.match(chart, /&lt;img src=x onerror=&quot;alert\(1\)&quot;&gt;/);
  assert.doesNotMatch(chart, /<img|NaN|Infinity/);
  assert.match(panel.renderSparklineSvg({name: 'loss', points: [{step: 1, value: 2}]}), /<circle/);
  assert.equal(panel.renderSparklineSvg({name: 'loss', points: []}), '');
});

test('节点表单可保存与隔离，封禁前后均拒绝从界面发起探测', async () => {
  const {panel, document, find, action, calls, input, checkbox} = harness(call => {
    if (call.method === 'GET') return reply({status: 'ok', nodes: []});
    assert.equal(call.method, 'PUT');
    return reply({status: 'ok', nodes: call.body.nodes});
  });
  await panel.open();
  assert.equal(document.getElementById('ra-gpu-styles').id, 'ra-gpu-styles');
  assert.match(document.getElementById('ra-gpu-styles').textContent, /--focus-ring/);
  assert.equal(find('node-form').hidden, true);
  await action('add').emit('click');
  await input('alias', 'zju;echo');
  await find('node-form').emit('submit');
  assert.equal(calls.length, 1);
  assert.match(find('node-note').textContent, /SSH 别名/);
  await input('alias', 'zju-46');
  await input('label', XSS);
  await checkbox(find('banned'));
  await input('ban_reason', '管理员要求隔离');
  assert.equal(find('probe').disabled, true);
  await find('node-form').emit('submit');
  assert.deepEqual(calls[1].body.nodes, [node('zju-46', {label: XSS, banned: true, ban_reason: '管理员要求隔离'})]);
  assert.equal(calls[1].headers['If-Match'], '"nodes"');
  assert.equal(find('node-list').querySelector('img'), null);
  assert.match(find('node-list').textContent, /封禁/);
  assert.equal(find('lockout').hidden, false);
  await find('probe').emit('click');
  assert.equal(calls.length, 2);
  await checkbox(find('banned'), false);
  assert.equal(find('probe').disabled, true);
  await find('node-form').emit('submit');
  assert.equal(find('probe').disabled, false);
  assert.equal(find('lockout').hidden, true);
  panel.close();
});

test('SSH 导入入口先告知范围，只有授权按钮才读取配置', async () => {
  const {panel, find, action, calls} = harness(call => {
    if (call.path === '/nodes') return reply({status: 'ok', nodes: []});
    assert.equal(call.path, '/ssh-config/discover');
    assert.equal(call.method, 'POST');
    return reply(discovery([], {config_exists: false}));
  });
  await panel.open();
  assert.deepEqual(calls.map(call => call.path), ['/nodes']);
  assert.equal(find('ssh-import-panel').hidden, true);
  assert.match(find('empty').textContent, /手动添加.*授权.*~\/\.ssh\/config/);
  await action('ssh-import').emit('click');
  assert.equal(find('ssh-import-panel').hidden, false);
  assert.equal(find('ssh-review').hidden, true);
  for (const text of ['只读解析', '~/.ssh/config', 'Include', '不读取私钥', '不发起任何 SSH 网络连接', '保留已有节点']) {
    assert.ok(find('ssh-consent').textContent.includes(text), text);
  }
  assert.equal(calls.length, 1);
  await action('ssh-cancel').emit('click');
  assert.equal(find('ssh-import-panel').hidden, true);
  assert.equal(calls.length, 1);
  await action('ssh-import').emit('click');
  await action('ssh-authorize').emit('click');
  assert.deepEqual(calls[1].body, {consent: true, include_git_hosts: false});
  assert.equal(find('ssh-review').hidden, false);
  assert.match(find('ssh-summary').textContent, /本机没有/);
  assert.equal(find('ssh-save').disabled, true);
  panel.close();
});

test('SSH 候选可筛选、勾选和预标隔离，按发现顺序保存且不探测', async () => {
  const existing = [
    node('saved', {label: '既有显示名', banned: true, ban_reason: '既有原因', notes: '既有备注', role_hint: '训练'}),
    node('known', {notes: '普通节点'}),
  ];
  const candidates = [
    candidate('new-fast', {hostname: XSS, user: XSS, port: XSS, proxy_jump: XSS}),
    candidate('SAVED', {already_saved: true, saved_banned: true, matches_banned_target: true}),
    candidate('locked', {hostname: 'shared.example.test', matches_banned_target: true, banned_match_alias: XSS}),
    candidate('known', {already_saved: true}),
    candidate('later', {user: 'keyword'}),
    candidate(XSS, {already_saved: true}),
  ];
  const savedReply = deferred();
  const {panel, find, action, calls, input, checkbox} = harness(call => {
    if (call.path === '/nodes' && call.method === 'GET') {
      return reply({status: 'ok', nodes: existing}, 200, {ETag: '"loaded"'});
    }
    if (call.path === '/ssh-config/discover') {
      return call.body.include_git_hosts
        ? reply(discovery([...candidates, candidate('github.com', {is_git_host: true})]))
        : reply(discovery(candidates, {filtered_git_count: 1}));
    }
    assert.equal(call.path, '/nodes');
    assert.equal(call.method, 'PUT');
    return savedReply.promise;
  });
  await panel.open();
  await action('ssh-import').emit('click');
  await action('ssh-authorize').emit('click');
  assert.match(find('ssh-summary').textContent, /发现 6 个候选节点.*过滤 1 个 Git 域名/);
  const list = find('ssh-candidates');
  assert.equal(list.querySelector('img'), null);
  assert.ok(list.textContent.includes(XSS + '@' + XSS + ':' + XSS));
  assert.ok(list.textContent.includes('与已封禁节点 ' + XSS + ' 同主机，导入即锁死'));
  assert.equal(list.querySelectorAll('strong').at(-1).textContent, XSS);
  const choice = (index, kind) => list.querySelectorAll('input')
    .find(field => Number(field.dataset.index) === index && field.dataset.sshChoice === kind);
  assert.equal(choice(1, 'import').disabled, true);
  assert.equal(choice(1, 'isolation').checked, true);
  assert.equal(choice(3, 'import').disabled, true);
  assert.match(list.textContent, /已登记/);
  assert.equal(choice(2, 'isolation').checked, true);
  assert.equal(choice(2, 'isolation').disabled, true);
  await checkbox(choice(2, 'isolation'), false);
  assert.equal(choice(2, 'isolation').checked, true);
  assert.equal(find('ssh-save').disabled, true);
  await input('ssh-filter', 'KEYWORD');
  assert.deepEqual(list.querySelectorAll('strong').map(entry => entry.textContent), ['later']);
  await action('ssh-select-all').emit('click');
  assert.equal(choice(4, 'import').checked, true);
  await action('ssh-clear').emit('click');
  assert.equal(find('ssh-save').disabled, true);
  await input('ssh-filter', 'shared.example');
  assert.deepEqual(list.querySelectorAll('strong').map(entry => entry.textContent), ['locked']);
  await checkbox(choice(2, 'import'));
  await input('ssh-filter', '');
  await checkbox(choice(0, 'import'));
  await checkbox(choice(0, 'isolation'));
  await checkbox(find('ssh-git'));
  assert.deepEqual(calls.at(-1).body, {consent: true, include_git_hosts: true});
  assert.match(list.textContent, /github\.com/);
  await checkbox(find('ssh-git'), false);
  assert.doesNotMatch(list.textContent, /github\.com/);
  await action('ssh-reread').emit('click');
  assert.deepEqual(calls.at(-1).body, {consent: true, include_git_hosts: false});
  assert.equal(choice(0, 'isolation').checked, true);
  assert.match(find('ssh-save').textContent, /2 台/);
  const saving = action('ssh-save').emit('click');
  assert.equal(find('ssh-import').disabled, true);
  assert.match(find('ssh-import').title, /正在保存节点/);
  const save = calls.at(-1);
  assert.equal(save.headers['If-Match'], '"loaded"');
  assert.deepEqual(save.body.nodes, [
    ...existing,
    node('new-fast', {banned: true, ban_reason: '导入时由用户预标封禁隔离'}),
    node('locked', {banned: true, ban_reason: `与已封禁节点 ${XSS} 同主机`}),
  ]);
  savedReply.resolve(reply({status: 'ok', nodes: save.body.nodes}, 200, {ETag: '"saved"'}));
  await saving;
  assert.equal(find('ssh-import-panel').hidden, true);
  assert.equal(find('ssh-import').disabled, false);
  assert.equal(find('alias').value, 'new-fast');
  assert.equal(find('banned').checked, true);
  assert.equal(find('probe').disabled, true);
  assert.equal(calls.filter(call => call.path.endsWith('/probe')).length, 0);
  panel.close();
});

test('SSH 导入阻止未保存草稿，取消或关闭时中止读取并清除状态', async () => {
  const pending = [];
  const {panel, find, action, calls, input} = harness(call => {
    if (call.path === '/nodes') return reply({status: 'ok', nodes: call.body?.nodes ?? [node('saved')]});
    assert.equal(call.path, '/ssh-config/discover');
    const request = deferred();
    pending.push(request);
    return request.promise;
  });
  await panel.open();
  await input('notes', '未保存的备注');
  assert.equal(find('ssh-import').disabled, true);
  assert.match(find('ssh-import').title, /先保存当前节点更改/);
  await action('ssh-import').emit('click');
  assert.equal(find('ssh-import-panel').hidden, true);
  assert.equal(calls.length, 1);
  await find('node-form').emit('submit');
  await action('ssh-import').emit('click');
  const cancelled = action('ssh-authorize').emit('click');
  const cancelledSignal = calls.at(-1).signal;
  await action('ssh-cancel').emit('click');
  assert.equal(cancelledSignal.aborted, true);
  await action('ssh-import').emit('click');
  pending[0].resolve(reply(discovery([candidate('stale')])));
  await cancelled;
  assert.equal(find('ssh-review').hidden, true);
  assert.equal(find('ssh-summary').textContent, '');
  const closed = action('ssh-authorize').emit('click');
  const closedSignal = calls.at(-1).signal;
  panel.close();
  assert.equal(closedSignal.aborted, true);
  pending[1].resolve(reply(discovery([candidate('stale-after-close')])));
  await closed;
  await panel.open();
  assert.equal(find('ssh-import-panel').hidden, true);
  assert.equal(calls.filter(call => call.path === '/ssh-config/discover').length, 2);
  panel.close();
});

test('SSH 导入保存遇到另一窗口更新时保留选择并在重新读取后重新发现', async () => {
  const updated = node('saved', {banned: true, notes: '外部更新'});
  let readCount = 0;
  const {panel, find, action, calls, checkbox} = harness(call => {
    if (call.path === '/ssh-config/discover') return reply(discovery([candidate('fresh')]));
    if (call.method === 'GET') {
      readCount += 1;
      return reply({status: 'ok', nodes: [readCount === 1 ? node('saved') : updated]}, 200, {ETag: `"${readCount}"`});
    }
    assert.equal(call.headers['If-Match'], '"1"');
    return reply({detail: '节点列表已更新，请重新读取后再导入。'}, 412);
  });
  await panel.open();
  await action('ssh-import').emit('click');
  await action('ssh-authorize').emit('click');
  await checkbox(find('ssh-candidates').querySelector('input'));
  await action('ssh-save').emit('click');
  assert.equal(find('ssh-import-panel').hidden, false);
  assert.equal(find('ssh-save').disabled, true);
  assert.equal(find('reload').hidden, false);
  assert.equal(find('ssh-candidates').querySelector('input').checked, true);
  assert.deepEqual(calls.map(call => call.method), ['GET', 'POST', 'PUT']);
  await action('reload').emit('click');
  assert.equal(find('notes').value, '外部更新');
  assert.equal(find('banned').checked, true);
  assert.match(find('node-note').textContent, /重新读取 SSH 候选/);
  assert.deepEqual(calls.map(call => call.method), ['GET', 'POST', 'PUT', 'GET']);
  assert.equal(find('ssh-save').disabled, true);
  await action('ssh-reread').emit('click');
  assert.equal(find('ssh-save').disabled, false);
  assert.equal(find('ssh-candidates').querySelector('input').checked, true);
  panel.close();
});

test('旧窗口手动保存收到 412 时保留草稿，重新读取并合并后不会覆盖已导入节点和封禁', async () => {
  let revision = 1;
  let persisted = [node('existing', {label: '节点'})];
  const answer = call => {
    if (call.path === '/ssh-config/discover') return reply(discovery([candidate('imported')]));
    assert.equal(call.path, '/nodes');
    if (call.method === 'PUT') {
      if (call.headers['If-Match'] !== `"${revision}"`) return reply({detail: '版本过期'}, 412);
      persisted = call.body.nodes;
      revision += 1;
    }
    return reply({status: 'ok', nodes: persisted}, 200, {ETag: `"${revision}"`});
  };
  const a = harness(answer);
  const b = harness(answer);
  await a.panel.open();
  await b.panel.open();
  await b.input('notes', '窗口 B 的未保存备注');
  await a.action('ssh-import').emit('click');
  await a.action('ssh-authorize').emit('click');
  const checks = a.find('ssh-candidates').querySelectorAll('input');
  await a.checkbox(checks[0]);
  await a.checkbox(checks[1]);
  await a.action('ssh-save').emit('click');
  const imported = node('imported', {banned: true, ban_reason: '导入时由用户预标封禁隔离'});
  assert.deepEqual(persisted[1], imported);

  await b.find('node-form').emit('submit');
  assert.deepEqual(b.calls.map(call => call.method), ['GET', 'PUT']);
  assert.equal(b.calls[1].headers['If-Match'], '"1"');
  assert.equal(b.find('notes').value, '窗口 B 的未保存备注');
  assert.match(b.find('node-note').textContent, /其他窗口更新.*重新读取/);
  assert.equal(b.find('reload').hidden, false);
  assert.equal(b.find('save').disabled, true);
  assert.deepEqual(persisted[1], imported);

  await b.action('reload').emit('click');
  assert.equal(b.find('notes').value, '窗口 B 的未保存备注');
  assert.match(b.find('node-note').textContent, /核对合并后的草稿/);
  assert.equal(b.find('save').disabled, false);
  await b.find('node-form').emit('submit');
  assert.equal(b.calls.at(-1).headers['If-Match'], '"2"');
  assert.deepEqual(persisted, [node('existing', {label: '节点', notes: '窗口 B 的未保存备注'}), imported]);
  a.panel.close();
  b.panel.close();
});

test('并发更改同一备注时保留待手工合并的草稿，删除最后一台也发送 If-Match', async () => {
  let revision = 1;
  let persisted = [node('existing', {notes: '原备注'})];
  const {panel, find, action, calls, input} = harness(call => {
    if (call.method === 'PUT') {
      if (call.headers['If-Match'] !== `"${revision}"`) return reply({detail: '版本过期'}, 412);
      persisted = call.body.nodes;
      revision += 1;
    }
    return reply({status: 'ok', nodes: persisted}, 200, {ETag: `"${revision}"`});
  });
  await panel.open();
  await input('notes', '没有保存的备注');
  persisted = [node('existing', {notes: '另一窗口的新备注'})];
  revision += 1;
  await find('node-form').emit('submit');
  assert.equal(find('notes').value, '没有保存的备注');
  await action('reload').emit('click');
  assert.equal(find('notes').value, '另一窗口的新备注');
  assert.equal(find('node-draft').hidden, false);
  assert.match(find('node-draft-text').textContent, /没有保存的备注/);
  assert.match(find('node-note').textContent, /手工合并/);
  await action('remove').emit('click');
  await action('save-empty').emit('click');
  assert.equal(calls.at(-1).headers['If-Match'], '"2"');
  assert.deepEqual(calls.at(-1).body, {nodes: []});
  panel.close();
});

test('Git 候选隐藏时排除在计数和提交之外，恢复显示后保留勾选和预标隔离', async () => {
  const hiddenReply = deferred();
  let discoveryCount = 0;
  const {panel, find, action, checkbox, calls} = harness(call => {
    if (call.path === '/ssh-config/discover') {
      discoveryCount += 1;
      if (discoveryCount === 3) return hiddenReply.promise;
      const entries = [candidate('local')];
      if (call.body.include_git_hosts) entries.push(candidate('github.com', {is_git_host: true}));
      return reply(discovery(entries, {filtered_git_count: call.body.include_git_hosts ? 0 : 1}));
    }
    return reply({status: 'ok', nodes: call.body?.nodes ?? []});
  });
  await panel.open();
  await action('ssh-import').emit('click');
  await action('ssh-authorize').emit('click');
  await checkbox(find('ssh-git'));
  const list = find('ssh-candidates');
  let checkboxes = list.querySelectorAll('input');
  await checkbox(checkboxes[0]);
  await checkbox(checkboxes[2]);
  await checkbox(checkboxes[3]);
  assert.match(find('ssh-save').textContent, /2 台/);
  const hidden = checkbox(find('ssh-git'), false);
  assert.match(find('ssh-save').textContent, /1 台/);
  assert.doesNotMatch(list.textContent, /github\.com/);
  hiddenReply.resolve(reply(discovery([candidate('local')], {filtered_git_count: 1})));
  await hidden;
  await checkbox(find('ssh-git'));
  checkboxes = list.querySelectorAll('input');
  assert.equal(checkboxes[2].checked, true);
  assert.equal(checkboxes[3].checked, true);
  assert.match(find('ssh-save').textContent, /2 台/);
  await checkbox(find('ssh-git'), false);
  await action('ssh-save').emit('click');
  assert.deepEqual(calls.at(-1).body.nodes, [node('local')]);
  panel.close();
});

test('发现请求恢复控件后移动焦点，截断与不确定目标有提醒且不会自动隔离', async () => {
  const {panel, document, find, action, checkbox, calls} = harness(call => {
    if (call.path === '/ssh-config/discover') {
      return reply(discovery([candidate('uncertain', {
        target_uncertain: true, matches_banned_target: true, banned_match_alias: 'old',
      })], {partial: true, truncated: true}));
    }
    return reply({status: 'ok', nodes: call.body?.nodes ?? []});
  });
  await panel.open();
  await action('ssh-import').emit('click');
  await action('ssh-authorize').emit('click');
  assert.deepEqual(document.focusEvents.at(-1), {id: 'gpu-ssh-filter', disabled: false});
  assert.match(find('ssh-summary').textContent, /配置项较多，已按上限截断部分候选/);
  assert.match(find('ssh-summary').textContent, /无法按 UTF-8 解码/);
  assert.match(find('ssh-candidates').textContent, /请手动核对封禁状态/);
  await action('ssh-reread').emit('click');
  assert.deepEqual(document.focusEvents.at(-1), {id: 'gpu-ssh-reread', disabled: false});
  await checkbox(find('ssh-git'));
  assert.deepEqual(document.focusEvents.at(-1), {id: 'gpu-ssh-git', disabled: false});
  const [select, isolate] = find('ssh-candidates').querySelectorAll('input');
  assert.equal(isolate.checked, false);
  assert.equal(isolate.disabled, false);
  await checkbox(select);
  await action('ssh-save').emit('click');
  assert.deepEqual(calls.at(-1).body.nodes, [node('uncertain')]);
  panel.close();
});

test('现查展示主机资源与逐卡进程归属，保留 UUID 操作和严格体检请求', async () => {
  const launch = `export CUDA_VISIBLE_DEVICES="${UUID}"\nnohup setsid python train.py > /home/zhourui/train.log 2>&1 < /dev/null &`;
  const apps = [
    {gpu_uuid: OTHER_UUID, pid: 91, process_name: 'python', used_memory_mib: 7000},
    {gpu_uuid: THIRD_UUID.toLowerCase(), pid: 92, process_name: XSS, used_memory_mib: 43008},
    {gpu_uuid: FOURTH_UUID, pid: 93, process_name: '/home/alice/private_project/.venv/bin/python3.11', used_memory_mib: 4096},
  ];
  const metrics = hostMetrics();
  metrics.memory = {...metrics.memory, used_mib: 92160, used_percent: 93.8, high_usage: true};
  metrics.cpu = {...metrics.cpu, cores: 8, high_load: true};
  metrics.disks[0] = {...metrics.disks[0], used_gib: 90.2845, total_gib: 99.6, avail_gib: 9.3155};
  metrics.disks.push({mount: `/${XSS}`, used_gib: 25, total_gib: 100, avail_gib: 75, used_percent: 25});
  const {panel, find, action, calls, clipboard, checkbox, input, change} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('zju-46', {default_log_path: '/home/zhourui/train.log'})]});
    if (call.path.endsWith('/probe')) return reply({...snapshot([
      gpu({name: XSS}), gpu({index: 1, uuid: OTHER_UUID, memory_used_mib: 7000}),
      gpu({index: 2, uuid: THIRD_UUID, memory_used_mib: 43008, memory_total_mib: 98304,
        utilization_gpu: 75, temperature_gpu: 67, is_fast: false}),
      gpu({index: 3, uuid: FOURTH_UUID, memory_used_mib: 4096, utilization_gpu: 15}),
    ], apps.map((app, index) => ({...app, owner_user: [null, XSS, 'me'][index], is_own: index === 2}))),
    host_metrics: metrics, unknown_owner_pids: [91]});
    if (call.body.cluster_active_fast_gpus === 8) return reply({
      allowed: false, launch_command: XSS, violations: [{code: 'CLUSTER_FAST_CAP_EXCEEDED', severity: 'block', message: XSS}],
    });
    return reply({
      allowed: true, launch_command: launch, violations: [{code: 'EVAL_ON_FAST_GPU', severity: 'warn', message: XSS}],
    });
  });

  await panel.open();
  await action('probe').emit('click');
  assert.equal(calls[1].path, '/nodes/zju-46/probe');
  const output = find('probe-output');
  assert.equal(output.querySelector('img'), null);
  assert.match(output.textContent, /1 张空闲/);
  assert.match(output.textContent, /占显存 0% 利用率封号告警.*91/s);
  const host = output.querySelector('section');
  assert.equal(host['aria-label'], '主机资源');
  assert.match(host.textContent, /内存.*90\.0 \/ 96\.0 GiB \(93\.8%\) · 高占用.*Swap 1\.0 \/ 4\.0 GiB/s);
  assert.match(host.textContent, /CPU 负载.*8\.2 \/ 8 核 · 高负载.*1m 8\.2 · 5m 5\.5 · 15m 4\.01/s);
  assert.match(host.textContent, /硬盘.*90\.3 \/ 99\.6 GiB \(剩余 9\.3 GiB · 90%\) · 高占用/s);
  assert.equal(host.querySelectorAll('code')[1].textContent, `/${XSS}`);
  assert.deepEqual(host.querySelectorAll('progress').map(bar => [bar['aria-label'], bar.value]), [
    ['内存占用', '92160'], ['/ 硬盘占用', '90'], [`/${XSS} 硬盘占用`, '25'],
  ]);
  assert.equal(host.querySelectorAll('.gpu-progress-high').length, 2);
  const [free, idle, peer, own] = output.querySelectorAll('article');
  assert.match(free.textContent, /空闲.*当前无计算进程/s);
  assert.equal(free.querySelector('progress').value, '400');
  assert.match(idle.textContent, /🚨 空转告警.*PID 91/s);
  assert.match(peer.textContent, /GPU 2.*Slow.*他人占用.*显存 42\.0 \/ 96\.0 GiB \(44%\).*利用率 75%.*温度 67 °C/s);
  assert.equal(peer.querySelector('.gpu-processes').querySelector('strong').textContent, `他人(${XSS})`);
  assert.ok(peer.querySelector('.gpu-processes').textContent.includes(XSS));
  assert.match(peer.querySelector('.gpu-processes').textContent, /PID 92.*43008 MiB/s);
  assert.deepEqual(peer.querySelectorAll('progress').map(bar => bar.value), ['43008', '75']);
  assert.match(own.textContent, /我的任务/);
  assert.equal(own.querySelector('.gpu-processes').querySelector('strong').textContent, '[我]');
  assert.match(own.textContent, /PID 93 · python3\.11/);
  assert.doesNotMatch(output.textContent, /\/home\/alice|private_project/);
  await action('copy-uuid').emit('click');
  assert.deepEqual(clipboard, [UUID]);
  await checkbox(find('probe-output').querySelector('[data-gpu-index]'));
  await find('tab-preflight').emit('click');
  assert.equal(find('panel-preflight').hidden, false);
  assert.equal(find('check').disabled, false);
  await change('task', 'eval');
  await input('command', 'python train.py');
  await input('own-pids', '12， 34');
  await input('vram', '512');
  await find('preflight-form').emit('submit');
  assert.deepEqual(calls.at(-1).body.selected_uuids, [UUID]);
  assert.deepEqual(calls.at(-1).body.apps, apps);
  assert.deepEqual(calls.at(-1).body.my_pids, [12, 34]);
  assert.equal(calls.at(-1).body.log_path, '/home/zhourui/train.log');
  assert.equal(calls.at(-1).body.requested_vram_mib, 512);
  assert.equal(calls.at(-1).body.task_type, 'eval');
  assert.match(find('verdict').textContent, /PASS.*EVAL_ON_FAST_GPU/s);
  assert.equal(find('verdict').querySelector('img'), null);
  assert.equal(find('verdict').querySelector('pre').textContent, launch);
  await action('copy-launch').emit('click');
  assert.deepEqual(clipboard, [UUID, launch]);
  await input('fast-count', '8');
  assert.equal(find('verdict').textContent, '');
  await find('preflight-form').emit('submit');
  assert.match(find('verdict').textContent, /BLOCK.*CLUSTER_FAST_CAP_EXCEEDED/s);
  assert.equal(action('copy-launch'), undefined);
  panel.close();
});

test('多节点总览只探查已勾选的可用节点，显示跨节点告警并用现成卡态回填体检', async () => {
  const alert = {node_alias: 'train', gpu_uuid: UUID, pids: [41, 42], message: `${UUID} · PID 41, 42 ${XSS}`};
  const slow = gpu({index: 1, uuid: OTHER_UUID, name: 'A6000', is_fast: false});
  const apps = [41, 42].map(pid => ({gpu_uuid: UUID, pid, process_name: 'train.py', used_memory_mib: 3500,
    owner_user: 'me', is_own: true}));
  const otherCard = gpu({uuid: THIRD_UUID, memory_used_mib: 7000, utilization_gpu: 50, temperature_gpu: 64});
  const results = [
    overviewProbe('train', {...snapshot([gpu({memory_used_mib: 7000}), slow], apps),
      host_metrics: hostMetrics(), own_gpu_uuids: [UUID.toLowerCase()], own_pids: [41, 42], zero_util_alerts: [alert]}),
    overviewProbe('eval', {...snapshot([otherCard], [
      {gpu_uuid: THIRD_UUID, pid: 12, owner_user: 'me', is_own: true, process_name: 'C:\\private_project\\eval.py', used_memory_mib: 5000},
      {gpu_uuid: THIRD_UUID, pid: 13, owner_user: XSS, is_own: false, process_name: 'python', used_memory_mib: 2000},
    ]), current_user: null, host_metrics: hostMetrics({
      memory: {used_mib: 30720, total_mib: 65536, used_percent: 46.9},
      cpu: {load_1m: 40, cores: 32, high_load: true},
      disks: [{mount: `/${XSS}`, used_percent: 97, avail_gib: 3.0155, high_usage: true}],
    }),
      own_gpu_uuids: [otherCard.uuid.toLowerCase()], own_pids: [12]}),
  ];
  const {panel, find, action, calls, checkbox, input, document} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train'), node('eval', {label: XSS}),
      node('locked', {banned: true})]});
    if (call.path === '/cluster-overview') return reply({status: 'ok', nodes: results, summary: {
      probed_nodes: 2, failed_nodes: 0, banned_nodes: 0, free_gpus: 1, total_gpus: 3,
      free_fast_gpus: 0, total_fast_gpus: 2, own_fast_gpus_total: 2, cluster_fast_cap: 8,
      own_fast_remaining: 6, own_fast_over_cap: false, other_nodes_fast_count_by_alias: {train: 1, eval: 1},
      zero_util_alerts: [alert], owner_complete: true, all_registered_nodes_probed: true,
    }});
    assert.equal(call.path, '/preflight');
    return reply({allowed: true, launch_command: '', violations: []});
  });

  await panel.open();
  await input('fast-count', '6');
  await find('tab-logs').emit('keydown', {key: 'ArrowRight'});
  assert.equal(document.activeElement, find('tab-overview'));
  assert.equal(find('panel-overview').hidden, false);
  assert.equal(find('tab-overview')['aria-selected'], 'true');
  const choices = find('overview-choices');
  const [train, evalNode, locked] = choices.querySelectorAll('[data-overview-index]');
  assert.equal(choices.querySelector('img'), null);
  assert.match(locked.parentNode.textContent, /封禁隔离/);
  assert.equal(locked.disabled, true);
  assert.equal(find('overview-probe').disabled, true);
  await checkbox(evalNode);
  assert.equal(find('overview-probe').disabled, false);
  await action('overview-clear').emit('click');
  assert.equal(evalNode.checked, false);
  assert.equal(find('overview-probe').disabled, true);
  await action('overview-select-all').emit('click');
  assert.ok([train, evalNode].every(input => input.checked));
  assert.equal(locked.checked, false);
  assert.equal(calls.length, 1);
  await action('overview-probe').emit('click');
  assert.equal(calls[1].method, 'POST');
  assert.equal(calls[1].path, '/cluster-overview');
  assert.deepEqual(calls[1].body, {aliases: ['train', 'eval']});
  const alerts = find('overview-alerts');
  assert.equal(alerts.hidden, false);
  assert.equal(alerts.role, 'alert');
  assert.equal(alerts.querySelector('img'), null);
  assert.match(alerts.querySelector('h3').textContent, /跨节点空转封号告警/);
  assert.equal(alerts.querySelector('strong').textContent, 'train');
  assert.match(alerts.querySelector('p').textContent, new RegExp(`${UUID} · PID 41, 42`));
  const output = find('overview-output');
  assert.equal(output.querySelector('img'), null);
  assert.match(output.textContent, /已探查 2 台 · 失败 0 台/);
  assert.match(output.textContent, /集群空闲卡 \/ 总卡\s*1 \/ 3\s*Fast GPU 0 \/ 2/);
  assert.match(output.textContent, /我已占 Fast GPU\s*2 \/ 8\s*剩余 6 张/);
  assert.match(output.textContent, /半数上限 1 张.*我的占卡 1 张 · 我的 PID 41, 42.*空转告警 1 条/s);
  const [twoCardNode, oneCardNode] = output.querySelectorAll('article');
  assert.match(oneCardNode.textContent, /空闲 \/ 总卡 0 \/ 1 张\s*· 半数上限 1 张/);
  const trainHost = twoCardNode.querySelector('.gpu-host-strip');
  assert.match(trainHost.textContent, /内存.*42\.5 \/ 96\.0 GiB \(44\.3%\).*CPU 负载.*8\.2 \/ 64 核.*硬盘.*90% \(剩 10\.0 GiB\)/s);
  assert.equal(trainHost.querySelector('code').textContent, '/');
  const evalHost = oneCardNode.querySelector('.gpu-host-strip');
  assert.match(evalHost.textContent, /内存.*30\.0 \/ 64\.0 GiB \(46\.9%\).*CPU 负载.*40 \/ 32 核 · 高负载.*硬盘.*97% \(剩 3\.0 GiB\) · 高占用/s);
  assert.equal(evalHost.querySelector('code').textContent, `/${XSS}`);
  assert.equal(evalHost.querySelectorAll('.gpu-danger').length, 2);
  const trainCards = twoCardNode.querySelectorAll('.gpu-overview-gpu');
  assert.equal(trainCards.length, 2);
  assert.match(trainCards[0].textContent, /GPU 0.*RTX PRO 6000.*Fast.*🚨 空转告警.*6\.8 \/ 48\.0 GiB.*利用率 0%.*42 °C/s);
  assert.deepEqual(trainCards[0].querySelector('.gpu-processes').querySelectorAll('strong').map(el => el.textContent), ['[我]', '[我]']);
  assert.match(trainCards[1].textContent, /GPU 1.*A6000.*Slow.*空闲.*0\.4 \/ 48\.0 GiB.*利用率 0%.*42 °C/s);
  const evalCards = oneCardNode.querySelectorAll('.gpu-overview-gpu');
  assert.equal(evalCards.length, 1);
  assert.match(evalCards[0].textContent, /GPU 0.*RTX PRO 6000.*Fast.*我的任务.*6\.8 \/ 48\.0 GiB.*利用率 50%.*64 °C/s);
  assert.deepEqual(evalCards[0].querySelectorAll('progress').map(bar => bar.value), ['7000', '50']);
  assert.deepEqual(evalCards[0].querySelector('.gpu-processes').querySelectorAll('strong').map(el => el.textContent), ['[我]', `他人(${XSS})`]);
  assert.match(evalCards[0].textContent, /PID 12 · eval\.py/);
  assert.doesNotMatch(evalCards[0].textContent, /private_project/);
  assert.equal(find('overview-note').textContent, '批量探查完成。');

  await action('overview-open-node').emit('click');
  assert.equal(find('panel-nodes').hidden, false);
  assert.equal(calls.length, 2);
  assert.equal(find('alias').value, 'train');
  assert.equal(find('fast-count').value, '1');
  assert.equal(find('preflight-overview-note').textContent, '');
  assert.equal(find('own-pids').value, '41, 42');
  assert.match(find('probe-note').textContent, /已自动填入其他节点 Fast GPU 占用：1 张，本节点我的 PID：41, 42/);
  assert.match(find('probe-output').textContent, /2 张 GPU · 1 张空闲/);
  await checkbox(find('probe-output').querySelectorAll('[data-gpu-index]')[1]);
  await find('tab-preflight').emit('click');
  await input('command', 'python train.py');
  await input('launch-path', '/home/me/run.log');
  await find('preflight-form').emit('submit');
  assert.equal(calls[2].body.node_alias, 'train');
  assert.equal(calls[2].body.cluster_active_fast_gpus, 1);
  assert.deepEqual(calls[2].body.my_pids, [41, 42]);
  assert.deepEqual(calls[2].body.selected_uuids, [OTHER_UUID]);
  await find('tab-nodes').emit('click');
  await action('select-node', 1).emit('click');
  assert.equal(find('fast-count').value, '6');
  assert.equal(find('own-pids').value, '');
  panel.close();
});

test('总览和单节点折叠他人空转，双徽标只随本人或归属未知的告警更新', async () => {
  const own = {node_alias: 'train', gpu_uuid: UUID, pids: [41], message: '本人空转',
    involves_own: true, owner_unknown: false};
  const unknown = {node_alias: 'train', gpu_uuid: OTHER_UUID, pids: [], message: '归属未知空转',
    involves_own: false, owner_unknown: true};
  const other = {node_alias: 'train', gpu_uuid: THIRD_UUID, pids: [51], message: `他人空转 ${XSS}`,
    involves_own: false, owner_unknown: false};
  let alerts = [own, unknown, other];
  const {panel, find, action, document} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train')]});
    const gpus = alerts.map((alert, index) => gpu({index, uuid: alert.gpu_uuid, memory_used_mib: 7000}));
    const result = overviewProbe('train', {...snapshot(gpus), zero_util_alerts: alerts});
    if (call.path === '/nodes/train/probe') return reply(result);
    assert.equal(call.path, '/cluster-overview');
    return reply({nodes: [result], summary: {
      probed_nodes: 1, failed_nodes: 0, banned_nodes: 0, free_gpus: 0, total_gpus: gpus.length,
      free_fast_gpus: 0, total_fast_gpus: gpus.length, own_fast_gpus_total: Number(alerts.includes(own)),
      cluster_fast_cap: 8, other_nodes_fast_count_by_alias: {train: 0},
      zero_util_alerts: alerts, owner_complete: !alerts.includes(unknown), all_registered_nodes_probed: true,
    }});
  });
  document.body.insertAdjacentHTML('beforeend', `
    <button id="shell-gpu-pill"><span class="shell-gpu-badge"></span></button>
    <button id="nav-studio-gpu"><span id="nav-gpu-badge"></span></button>`);
  const badges = [document.getElementById('shell-gpu-pill').querySelector('.shell-gpu-badge'),
    document.getElementById('nav-gpu-badge')];
  const assertBadges = warning => {
    assert.deepEqual(badges.map(badge => [badge.dataset.alert, badge.textContent]),
      Array.from({length: 2}, () => [String(warning), warning ? '' : '1']));
  };
  const assertOtherDetails = output => {
    const details = output.querySelector('details');
    assert.ok(details.className.includes('gpu-warn'));
    assert.equal(details.open, false);
    assert.match(details.querySelector('summary').textContent, /他人任务空转参考（1 条，点击展开）/);
    assert.ok(details.querySelector('p').textContent.includes(other.message));
    assert.equal(details.querySelector('img'), null);
  };
  await panel.open();
  for (const hasUrgent of [true, false]) {
    alerts = hasUrgent ? [own, unknown, other] : [other];
    await find('tab-overview').emit('click');
    await action('overview-select-all').emit('click');
    await action('overview-probe').emit('click');
    const overviewAlerts = find('overview-alerts');
    assert.deepEqual(overviewAlerts.parentNode.children, [
      find('overview-title').closest('section'), overviewAlerts, find('overview-output'),
    ]);
    assert.equal(overviewAlerts.hidden, false);
    assert.match(overviewAlerts.querySelector('h3').textContent, /跨节点空转封号告警/);
    const urgentAlerts = overviewAlerts.querySelectorAll('.gpu-overview-alert');
    const expectedUrgent = hasUrgent ? [own, unknown] : [];
    assert.equal(urgentAlerts.length, expectedUrgent.length);
    urgentAlerts.forEach((banner, index) => {
      assert.equal(banner.querySelector('strong').textContent, expectedUrgent[index].node_alias);
      assert.ok(banner.textContent.includes(expectedUrgent[index].message));
    });
    assertOtherDetails(overviewAlerts);
    assertBadges(hasUrgent);

    await action('overview-open-node').emit('click');
    await action('probe').emit('click');
    const output = find('probe-output');
    const urgentBanners = output.children.filter(child => child.classList && child.className.includes('gpu-banner gpu-danger'));
    assert.equal(urgentBanners.length, hasUrgent ? 1 : 0);
    if (hasUrgent) {
      assert.match(urgentBanners[0].textContent, /占显存 0% 利用率封号告警/);
      assert.deepEqual(urgentBanners[0].querySelectorAll('p').map(item => item.textContent), [own.message, unknown.message]);
    }
    assertOtherDetails(output);
    assert.match(output.querySelectorAll('article').at(-1).querySelector('.gpu-warn').textContent, /他人任务空转/);
    assertBadges(hasUrgent);
  }
  alerts = [unknown, other];
  await action('probe').emit('click');
  assertBadges(true);
  alerts = [other];
  await action('probe').emit('click');
  assertBadges(false);
  panel.close();
});

test('磁盘超时保留卡态和告警，内存未知与实测耗尽分开显示，体检自动带上已识别 PID', async () => {
  const gpus = [gpu({memory_used_mib: 8128}), gpu({index: 1, uuid: OTHER_UUID, memory_used_mib: 0})];
  const apps = [{gpu_uuid: UUID, pid: 1313, owner_user: null, is_own: true, process_name: 'python', used_memory_mib: 8128}];
  const reports = [
    hostMetrics({memory: {total_mib: 98304, used_mib: null, used_percent: null, high_usage: false,
      swap_total_mib: 4096, swap_used_mib: null}, disks: [], disks_unavailable: true}),
    hostMetrics({memory: {total_mib: 98304, used_mib: 98304, used_percent: 100, high_usage: true,
      swap_total_mib: 4096, swap_used_mib: null}, disks: [], disks_unavailable: true}),
    {memory: null, cpu: null, disks: [], disks_unavailable: true},
  ];
  const {panel, find, action, calls, checkbox} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train')]});
    if (call.path === '/nodes/train/probe') return reply({...snapshot(gpus, apps), own_pids: [1313],
      own_gpu_uuids: [UUID.toLowerCase()], host_metrics: reports.shift()});
    assert.equal(call.path, '/preflight');
    return reply({allowed: false, violations: [{code: 'NODE_HALF_QUOTA_EXCEEDED', severity: 'block', message: '最多占用 1 张'}]});
  });
  await panel.open();
  await action('probe').emit('click');
  const output = find('probe-output');
  let host = output.querySelector('section');
  const diskNotice = /硬盘.*探测超时（已保留 GPU \/ 内存 \/ CPU）/s;
  assert.match(host.textContent, diskNotice);
  assert.match(host.textContent, /内存.*未知 \/ 96\.0 GiB.*CPU 负载.*8\.2 \/ 64 核/s);
  assert.doesNotMatch(host.textContent, /100%|高占用|Swap/);
  assert.equal(host.querySelector('progress'), null);
  assert.equal(output.dataset.error, 'false');
  assert.match(output.textContent, /占显存 0% 利用率封号告警.*1313/s);
  await checkbox(output.querySelectorAll('[data-gpu-index]')[1]);
  await find('tab-preflight').emit('click');
  await find('preflight-form').emit('submit');
  assert.deepEqual(calls.at(-1).body.my_pids, [1313]);
  assert.deepEqual(calls.at(-1).body.selected_uuids, [OTHER_UUID]);
  assert.match(find('verdict').textContent, /BLOCK.*NODE_HALF_QUOTA_EXCEEDED/s);

  await find('tab-nodes').emit('click');
  await action('probe').emit('click');
  host = output.querySelector('section');
  assert.match(host.textContent, /内存.*96\.0 \/ 96\.0 GiB \(100%\) · 高占用/s);
  assert.doesNotMatch(host.textContent, /Swap/);
  assert.equal(host.querySelector('.gpu-progress-high').value, '98304');
  await action('probe').emit('click');
  assert.match(output.querySelector('section').textContent, diskNotice);
  assert.equal(output.dataset.error, 'false');
  panel.close();
});

for (const [reason, otherResult] of [
  ['漏选节点', null],
  ['节点探查失败', {node_alias: 'eval', status: 'failed', error: `无法连接 ${XSS}`}],
  ['目标未核实', {node_alias: 'eval', status: 'unverified', error: '目标无法核实'}],
  ['归属未知', overviewProbe('eval', {owner_complete: false, unknown_owner_pids: [83]})],
  ['后端发现节点配置变化', overviewProbe('eval')],
]) {
  test(`总览因${reason}不完整时保留手填配额，并在体检表单提示下界`, async () => {
    const results = [overviewProbe('train'), ...(otherResult ? [otherResult] : [])];
    const failed = results.filter(item => item.status !== 'ok').length;
    const unknownOwner = reason === '归属未知';
    const {panel, find, action, calls, input, checkbox} = harness(call => {
      if (call.path === '/nodes') return reply({nodes: [node('train'), node('eval')]});
      if (call.path === '/cluster-overview') return reply({status: 'ok', nodes: results, summary: {
        probed_nodes: results.length - failed, failed_nodes: reason === '目标未核实' ? 0 : failed, banned_nodes: 0,
        free_gpus: 1, total_gpus: 1, free_fast_gpus: 1, total_fast_gpus: 1,
        own_fast_gpus_total: 0, cluster_fast_cap: 8, own_fast_remaining: 8, own_fast_over_cap: false,
        other_nodes_fast_count_by_alias: {train: 0}, zero_util_alerts: [], owner_complete: !unknownOwner,
        all_registered_nodes_probed: unknownOwner,
      }});
      assert.equal(call.path, '/preflight');
      return reply({allowed: true, launch_command: '', violations: []});
    });

    await panel.open();
    await input('fast-count', '6');
    await find('tab-overview').emit('click');
    if (otherResult) await action('overview-select-all').emit('click');
    else await checkbox(find('overview-choices').querySelector('[data-overview-index]'));
    await action('overview-probe').emit('click');
    assert.deepEqual(calls[1].body.aliases, otherResult ? ['train', 'eval'] : ['train']);
    const output = find('overview-output');
    assert.equal(output.querySelector('img'), null);
    const coverageNote = failed ? '有节点未完成探查，统计仅涵盖成功探查的节点。'
      : unknownOwner ? '部分进程归属未知，我的占用统计为下界。'
        : '仅探查了所选节点，其余已登记节点未纳入全集群汇总。';
    assert.equal(find('overview-note').textContent, '批量探查完成。' + coverageNote);
    if (unknownOwner) assert.match(output.textContent, /进程归属未知 · PID 83/);
    if (failed) assert.match(output.textContent, /探查失败|目标未核实/);
    await action('overview-open-node').emit('click');
    assert.equal(find('fast-count').value, '6');
    await checkbox(find('probe-output').querySelector('[data-gpu-index]'));
    await find('tab-preflight').emit('click');
    const notice = find('preflight-form').querySelector('#gpu-preflight-overview-note');
    assert.equal(find('panel-preflight').hidden, false);
    assert.equal(notice.role, 'status');
    assert.match(notice.textContent, /下界为 0 张.*已保留手填值/);
    await input('command', 'python train.py');
    await input('launch-path', '/home/me/run.log');
    await find('preflight-form').emit('submit');
    assert.equal(calls[2].body.cluster_active_fast_gpus, 6);
    assert.match(notice.textContent, /下界为 0 张/);
    panel.close();
  });
}

test('多节点批量探查在取消、切换标签页或关闭时中止并丢弃过期结果', async () => {
  const canceled = deferred(), navigated = deferred(), closed = deferred();
  const replies = [canceled, navigated, closed];
  const lateResult = {status: 'ok', nodes: [{node_alias: 'train', status: 'failed', error: '延迟响应'}], summary: {
    probed_nodes: 0, failed_nodes: 1, banned_nodes: 0, free_gpus: 0, total_gpus: 0,
    free_fast_gpus: 0, total_fast_gpus: 0, own_fast_gpus_total: 0, cluster_fast_cap: 8,
    own_fast_remaining: 8, own_fast_over_cap: false, other_nodes_fast_count_by_alias: {}, zero_util_alerts: [],
  }};
  const {panel, find, action, calls, document} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train')]});
    assert.equal(call.path, '/cluster-overview');
    return replies.shift().promise;
  });

  await panel.open();
  await find('tab-overview').emit('click');
  await action('overview-select-all').emit('click');
  const pending = action('overview-probe').emit('click');
  assert.equal(find('overview-probe').disabled, true);
  assert.equal(find('overview-cancel').disabled, false);
  await action('overview-cancel').emit('click');
  assert.equal(calls[1].signal.aborted, true);
  assert.equal(document.activeElement, find('overview-probe'));
  assert.match(find('overview-note').textContent, /已取消/);
  const afterCancel = action('overview-probe').emit('click');
  canceled.resolve(reply(lateResult));
  await pending;
  assert.equal(find('overview-output').textContent, '');
  assert.match(find('overview-note').textContent, /正在并发/);
  await find('tab-logs').emit('click');
  assert.equal(calls[2].signal.aborted, true);
  navigated.resolve(reply(lateResult));
  await afterCancel;
  await find('tab-overview').emit('click');
  assert.equal(find('overview-output').textContent, '');
  assert.equal(find('overview-probe').disabled, false);

  const afterNavigation = action('overview-probe').emit('click');
  await action('close').emit('click');
  assert.equal(panel.isOpen(), false);
  assert.equal(calls[3].signal.aborted, true);
  await panel.open();
  await find('tab-overview').emit('click');
  closed.resolve(reply(lateResult));
  await afterNavigation;
  assert.equal(find('overview-output').textContent, '');
  assert.equal(find('overview-probe').disabled, true);
  panel.close();
});

test('Fast GPU 超额时高亮，后端识别出的封禁别名会从探查选择中移除', async () => {
  const cards = Array.from({length: 9}, (_, index) => gpu({index,
    uuid: `GPU-00f90021-a8da-2428-6658-${String(index).padStart(12, '0')}`, memory_used_mib: 600}));
  const owned = cards.map(card => card.uuid.toLowerCase());
  const {panel, find, action} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train'), node('indirect')]});
    assert.deepEqual(call.body.aliases, ['train', 'indirect']);
    return reply({status: 'ok', nodes: [
      {...snapshot(cards), node_alias: 'train', current_user: 'me', own_gpu_uuids: owned, own_pids: [41], zero_util_alerts: []},
      {node_alias: 'indirect', status: 'banned', error: '已封禁'},
    ], summary: {
      probed_nodes: 1, failed_nodes: 0, banned_nodes: 1, free_gpus: 0, total_gpus: 9,
      free_fast_gpus: 0, total_fast_gpus: 9, own_fast_gpus_total: 9, cluster_fast_cap: 8,
      own_fast_remaining: 0, own_fast_over_cap: true, other_nodes_fast_count_by_alias: {train: 0}, zero_util_alerts: [],
    }});
  });
  await panel.open();
  await find('tab-overview').emit('click');
  await action('overview-select-all').emit('click');
  await action('overview-probe').emit('click');
  const capWarning = find('overview-output').querySelector('.gpu-overview-alert');
  assert.equal(capWarning.querySelector('strong').textContent, '9 / 8');
  assert.match(capWarning.querySelector('p').textContent, /剩余 0 张 · 已超上限/);
  const indirect = find('overview-choices').querySelectorAll('[data-overview-index]')[1];
  assert.equal(indirect.disabled, true);
  assert.equal(indirect.checked, false);
  assert.match(indirect.parentNode.textContent, /封禁隔离/);
  panel.close();
});

test('单节点现查在 PID 留空时自动回填并保留手动输入', async () => {
  const {panel, find, action, input} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train')]});
    assert.equal(call.path, '/nodes/train/probe');
    return reply({...snapshot(), own_pids: [41, 42]});
  });
  await panel.open();
  await action('probe').emit('click');
  assert.equal(find('own-pids').value, '41, 42');
  assert.match(find('probe-note').textContent, /已自动填入本节点我的 PID：41, 42/);
  assert.equal(find('probe-output').querySelector('section'), null);
  await input('own-pids', '55');
  await action('probe').emit('click');
  assert.equal(find('own-pids').value, '55');
  assert.equal(find('probe-note').textContent, '');
  panel.close();
});

test('更新的单节点现查使旧总览失效，往返节点后仍保留新卡态', async () => {
  const old = overviewProbe('train', {...snapshot([gpu({name: '旧总览 GPU'})]), own_pids: [41]});
  const fresh = overviewProbe('train', {...snapshot([gpu({name: '更新的单节点 GPU', uuid: OTHER_UUID})]), own_pids: [89]});
  let batches = 0;
  const {panel, find, action, calls, input, checkbox} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('train'), node('eval')]});
    if (call.path === '/nodes/train/probe') return reply(fresh);
    assert.equal(call.path, '/cluster-overview');
    return reply({status: 'ok', nodes: [batches++ ? fresh : old, overviewProbe('eval')], summary: {
      probed_nodes: 2, failed_nodes: 0, banned_nodes: 0, free_gpus: 2, total_gpus: 2,
      free_fast_gpus: 2, total_fast_gpus: 2, own_fast_gpus_total: 1, cluster_fast_cap: 8,
      own_fast_remaining: 7, own_fast_over_cap: false, other_nodes_fast_count_by_alias: {train: 1, eval: 0},
      zero_util_alerts: [], owner_complete: true, all_registered_nodes_probed: true,
    }});
  });

  await panel.open();
  await input('fast-count', '6');
  await find('tab-overview').emit('click');
  await action('overview-select-all').emit('click');
  await action('overview-probe').emit('click');
  await action('overview-open-node').emit('click');
  assert.equal(find('fast-count').value, '1');
  assert.match(find('probe-output').textContent, /旧总览 GPU/);
  await action('probe').emit('click');
  assert.equal(find('own-pids').value, '89');
  assert.equal(find('fast-count').value, '6');
  await checkbox(find('probe-output').querySelector('[data-gpu-index]'));

  await find('tab-overview').emit('click');
  assert.match(find('overview-output').textContent, /已有更新的单节点现查/);
  await action('overview-open-node').emit('click');
  assert.equal(find('check').disabled, false);
  assert.match(find('probe-note').textContent, /已保留更新的单节点现查卡态.*重查总览/);
  assert.match(find('preflight-overview-note').textContent, /请重新探查以刷新跨节点汇总/);
  await action('select-node', 1).emit('click');
  await find('tab-overview').emit('click');
  await action('overview-open-node').emit('click');
  assert.match(find('probe-output').textContent, /更新的单节点 GPU/);
  assert.doesNotMatch(find('probe-output').textContent, /旧总览 GPU/);
  assert.equal(find('own-pids').value, '89');
  assert.equal(find('fast-count').value, '6');
  assert.equal(calls.filter(call => call.path === '/nodes/train/probe').length, 1);

  await find('tab-overview').emit('click');
  await action('overview-probe').emit('click');
  assert.doesNotMatch(find('overview-output').textContent, /已有更新的单节点现查/);
  await action('overview-open-node').emit('click');
  assert.equal(find('fast-count').value, '1');
  assert.equal(find('preflight-overview-note').textContent, '');
  panel.close();
});

test('切换节点或更改体检参数会废弃延迟返回的旧响应', async () => {
  const older = deferred(), verdict = deferred();
  const {panel, find, action, input, calls, checkbox} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('zju-46'), node('zju-47')]});
    if (call.path === '/nodes/zju-46/probe') return older.promise;
    if (call.path === '/nodes/zju-47/probe') return reply(snapshot([gpu({name: 'current'}), gpu({name: 'current 2'})]));
    assert.equal(call.path, '/preflight');
    return verdict.promise;
  });
  await panel.open();
  const inFlight = action('probe').emit('click');
  await action('select-node', 1).emit('click');
  assert.equal(calls[1].signal.aborted, true);
  await action('probe').emit('click');
  older.resolve(reply(snapshot([gpu({name: 'stale card'})])));
  await inFlight;
  assert.match(find('probe-output').textContent, /current/);
  assert.doesNotMatch(find('probe-output').textContent, /stale card/);
  await checkbox(find('probe-output').querySelector('[data-gpu-index]'));
  const pendingCheck = find('preflight-form').emit('submit');
  await input('command', 'python next.py');
  assert.equal(calls.at(-1).signal.aborted, true);
  verdict.resolve(reply({allowed: true, launch_command: 'stale command', violations: []}));
  await pendingCheck;
  assert.equal(find('verdict').textContent, '');
  panel.close();
});

test('日志支持粘贴和远端读取，实时刷新只用当前远端表单', async () => {
  const {panel, find, calls, timers, change, input, checkbox} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [
      node('zju-46', {default_log_path: '/home/zhourui/a.log'}),
      node('zju-47', {banned: true}),
    ]});
    assert.equal(call.path, '/logs/parse');
    return reply(log({alerts: ['Traceback', 'CUDA out of memory', XSS], tail_excerpt: XSS}));
  });
  await panel.open();
  await find('tab-logs').emit('click');
  await input('log-text', 'step=30 loss=0.42');
  await find('log-form').emit('submit');
  assert.deepEqual(calls[1].body, {log_text: 'step=30 loss=0.42'});
  assert.match(find('log-output').textContent, /Traceback.*CUDA out of memory/s);
  assert.match(find('log-output').textContent, /最小 0.2.*最大 0.6.*最新 0.2/s);
  assert.equal(find('log-output').querySelector('img'), null);
  assert.equal(find('log-output').querySelector('svg').role, 'img');
  await change('log-source', 'remote');
  assert.equal(find('paste-fields').hidden, true);
  assert.equal(find('remote-fields').hidden, false);
  assert.equal(find('log-node').children[2].disabled, true);
  await change('log-node', 'zju-47');
  await find('log-form').emit('submit');
  assert.equal(calls.length, 2);
  await change('log-node', 'zju-46');
  assert.equal(find('remote-path').value, '/home/zhourui/a.log');
  await input('tail-lines', '420');
  await checkbox(find('log-live'));
  await find('log-form').emit('submit');
  assert.deepEqual(calls.at(-1).body, {node_alias: 'zju-46', remote_path: '/home/zhourui/a.log', tail_lines: 420});
  const [key, timer] = [...timers.entries()][0];
  assert.equal(timer.delay, 10000);
  timers.delete(key);
  await timer.fn();
  assert.equal(calls.length, 4);
  assert.equal(timers.size, 1);
  await find('tab-nodes').emit('click');
  assert.equal(timers.size, 0);
  panel.close();
});

test('切回日志页时自动轮询等候在途请求完成', async () => {
  const pending = deferred();
  let logReads = 0;
  const {panel, find, calls, timers, change, checkbox} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('zju-46', {default_log_path: '/home/zhourui/a.log'})]});
    assert.equal(call.path, '/logs/parse');
    return ++logReads === 2 ? pending.promise : reply(log());
  });
  await panel.open();
  await find('tab-logs').emit('click');
  await change('log-source', 'remote');
  await change('log-node', 'zju-46');
  await checkbox(find('log-live'));
  await find('log-form').emit('submit');

  const [key, timer] = [...timers.entries()][0];
  timers.delete(key);
  const read = timer.fn();
  const inFlight = calls.at(-1);
  assert.equal(logReads, 2);
  assert.ok(find('log-output').querySelector('svg'));
  await find('tab-nodes').emit('click');
  await find('tab-logs').emit('click');
  const queued = [...timers.values()];
  for (const next of queued) await next.fn();
  assert.equal(queued.length, 0);
  assert.equal(logReads, 2);
  assert.equal(inFlight.signal.aborted, false);
  pending.resolve(reply(log()));
  await read;
  assert.equal(timers.size, 1);
  assert.equal([...timers.values()][0].delay, 10000);
  panel.close();
});

test('远端零指标结果支持后勾选与切回日志页恢复轮询', async () => {
  const {panel, find, calls, timers, change, checkbox, input} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('zju-46', {default_log_path: '/home/zhourui/a.log'})]});
    return reply(log({series: [], tail_excerpt: '训练正在初始化'}));
  });
  await panel.open();
  await find('tab-logs').emit('click');
  await change('log-source', 'remote');
  await change('log-node', 'zju-46');
  await find('log-form').emit('submit');
  assert.match(find('log-output').textContent, /未找到可绘制的指标/);
  assert.equal(timers.size, 0);

  await checkbox(find('log-live'));
  assert.equal(timers.size, 1);
  await find('tab-nodes').emit('click');
  assert.equal(timers.size, 0);
  await find('tab-logs').emit('click');
  assert.equal(timers.size, 1);
  const [key, timer] = [...timers.entries()][0];
  timers.delete(key);
  await timer.fn();
  assert.equal(calls.length, 3);
  assert.equal(timers.size, 1);

  await input('remote-path', '/home/zhourui/b.log');
  await find('tab-nodes').emit('click');
  await find('tab-logs').emit('click');
  assert.equal(timers.size, 0);
  panel.close();
});

test('原生 dialog 有标签、支持键盘标签切换，IME Escape 不关闭且关闭时还原焦点', async () => {
  const delayed = deferred();
  const {panel, dialog, document, trigger, find, calls} = harness(() => delayed.promise);
  trigger.focus();
  const pending = panel.open();
  assert.equal(panel.isOpen(), true);
  assert.equal(dialog().role, 'dialog');
  assert.equal(dialog()['aria-modal'], 'true');
  assert.equal(document.activeElement, find('close'));
  await find('tab-nodes').emit('keydown', {key: 'ArrowRight'});
  assert.equal(find('tab-preflight')['aria-selected'], 'true');
  assert.equal(document.activeElement, find('tab-preflight'));
  await dialog().emit('compositionstart');
  await dialog().emit('keydown', {key: 'Escape', isComposing: true});
  assert.equal(panel.isOpen(), true);
  await dialog().emit('compositionend');
  await dialog().emit('keydown', {key: 'Escape', keyCode: 229});
  assert.equal(panel.isOpen(), true);
  await dialog().emit('keydown', {key: 'Escape'});
  assert.equal(panel.isOpen(), false);
  assert.equal(document.activeElement, trigger);
  assert.equal(calls[0].signal.aborted, true);
  delayed.resolve(reply({nodes: [node('late')]}));
  await pending;
  assert.equal(dialog(), null);
});

test('手机守护随展开按需加载，可保存设置、巡检并跳转 IM 设置', async () => {
  const config = {
    enabled: false, interval_seconds: 60, consecutive_checks: 2, cooldown_seconds: 900,
    notify_recovery: true, include_unknown_owner: true, aliases: ['zju-57'],
  };
  const runtime = {running: false, im_push_ready_channels: ['feishu', 'telegram'], tracked_idle_count: 0};
  const initial = deferred();
  const h = harness(call => {
    if (call.path === '/nodes') return reply({status: 'ok', nodes: [node('zju-57')]});
    if (call.path === '/watchdog/check-now') return reply({
      status: 'ok', runtime: {...runtime, running: true, last_check_at: 123, tracked_idle_count: 1},
      summary: {probed_nodes: 1}, events: [{kind: 'alert'}],
      notifications: [{result: {status: 'ok', sent: 2}}, {result: {status: 'failed', sent: 0}}],
    });
    assert.equal(call.path, '/watchdog');
    if (call.method === 'PUT') return reply({status: 'ok', config: call.body, runtime: {...runtime, running: true}});
    return initial.promise;
  });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  await h.panel.open(h.trigger);
  await h.find('tab-overview').emit('click');
  assert.deepEqual(h.calls.map(call => call.path), ['/nodes']);
  const box = h.find('watchdog-box');
  assert.equal(box.open, false);
  box.open = true;
  await box.emit('toggle');
  assert.deepEqual(h.calls.map(call => [call.method, call.path]), [['GET', '/nodes'], ['GET', '/watchdog']]);
  assert.equal(h.find('watchdog-save').disabled, true);
  initial.resolve(reply({status: 'ok', config, runtime}));
  await flush();
  assert.match(h.find('watchdog-status').textContent, /已停止.*飞书、Telegram/);
  assert.equal(Number(h.find('watchdog-cooldown').value), 15);
  await h.checkbox(h.find('watchdog-enabled'));
  await h.input('watchdog-interval', '31');
  await h.input('watchdog-checks', '3');
  await h.input('watchdog-cooldown', '1.5');
  await h.checkbox(h.find('watchdog-recovery'), false);
  await h.find('watchdog-form').emit('submit');
  await flush();
  const put = h.calls[2];
  assert.equal(put.method, 'PUT');
  assert.equal(put.path, '/watchdog');
  assert.deepEqual(put.body, {
    ...config, enabled: true, interval_seconds: 31, consecutive_checks: 3, cooldown_seconds: 90, notify_recovery: false,
  });
  assert.match(h.find('watchdog-status').textContent, /运行中/);
  assert.match(h.find('watchdog-note').textContent, /设置已保存/);
  await h.action('watchdog-check').emit('click');
  assert.equal(h.calls[3].method, 'POST');
  assert.equal(h.calls[3].path, '/watchdog/check-now');
  assert.deepEqual(h.calls[3].body, {dry_run: false});
  assert.match(h.find('watchdog-note').textContent, /已探查 1 台.*已送达 2 条.*1 条事件发送失败/);
  assert.match(h.find('watchdog-status').textContent, /跟踪中 1 张/);
  assert.equal(h.calls.length, 4);

  const opened = [];
  h.window.openSettings = () => opened.push('settings');
  const query = h.document.querySelector.bind(h.document);
  h.document.querySelector = selector => selector === '.settings-tabs [data-tab="im-bot"]'
    ? {click: () => opened.push('im-bot')} : query(selector);
  await h.action('watchdog-im-settings').emit('click');
  assert.deepEqual(opened, ['settings', 'im-bot']);
});

const watchdogSettings = {
  enabled: false, interval_seconds: 60, consecutive_checks: 2, cooldown_seconds: 900,
  notify_recovery: true, include_unknown_owner: false, aliases: [],
};
const watchdogState = {running: false, im_push_ready_channels: ['feishu'], tracked_idle_count: 0};
const watchdogView = (config = watchdogSettings, runtime = watchdogState) => ({status: 'ok', config, runtime});

test('切换标签、折叠或关闭会取消守护读取和巡检，旧回执不覆盖重开后的状态', async () => {
  const firstLoad = deferred(), foldedCheck = deferred(), closedCheck = deferred();
  const reads = [firstLoad.promise, reply(watchdogView()), reply(watchdogView()), reply(watchdogView())];
  const checks = [foldedCheck.promise, closedCheck.promise];
  const h = harness(call => {
    if (call.path === '/nodes') return reply({status: 'ok', nodes: [node('zju-57')]});
    if (call.path === '/watchdog') return reads.shift();
    if (call.path === '/watchdog/check-now') return checks.shift();
    assert.fail(call.path);
  });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const expand = async () => {
    h.find('watchdog-box').open = true;
    await h.find('watchdog-box').emit('toggle');
    await flush();
  };
  const initiateCheck = () => { void h.action('watchdog-check').emit('click'); };
  await h.panel.open(h.trigger);
  await h.find('tab-overview').emit('click');
  await expand();
  const oldLoad = h.calls.at(-1);
  assert.equal(oldLoad.path, '/watchdog');
  await h.find('tab-nodes').emit('click');
  assert.equal(oldLoad.signal.aborted, true);
  await h.find('tab-overview').emit('click');
  assert.equal(h.calls.at(-1), oldLoad);
  await expand();
  firstLoad.resolve(reply(watchdogView({...watchdogSettings, interval_seconds: 777})));
  await flush();
  assert.equal(Number(h.find('watchdog-interval').value), 60);

  initiateCheck();
  const oldCheck = h.calls.at(-1);
  assert.equal(oldCheck.path, '/watchdog/check-now');
  h.find('watchdog-box').open = false;
  await h.find('watchdog-box').emit('toggle');
  assert.equal(oldCheck.signal.aborted, true);
  await expand();
  foldedCheck.resolve(reply({status: 'ok', runtime: {...watchdogState, tracked_idle_count: 77}}));
  await flush();
  assert.match(h.find('watchdog-status').textContent, /跟踪中 0 张/);
  initiateCheck();
  const beforeClose = h.calls.at(-1);
  await h.action('close').emit('click');
  assert.equal(beforeClose.signal.aborted, true);
  await h.panel.open(h.trigger);
  await h.find('tab-overview').emit('click');
  await expand();
  closedCheck.resolve(reply({status: 'ok', runtime: {...watchdogState, tracked_idle_count: 88}}));
  await flush();
  assert.match(h.find('watchdog-status').textContent, /跟踪中 0 张/);
  assert.equal(h.find('watchdog-check').disabled, false);
});

test('守护保存携带 If-Match，收到 412 后读取另一窗口已停用的配置', async () => {
  const clientConfig = {...watchdogSettings, enabled: true};
  const remoteConfig = {...watchdogSettings, interval_seconds: 75};
  let version = '"first"';
  let config = clientConfig;
  let writes = 0;
  const h = harness(call => {
    if (call.path === '/nodes') return reply({status: 'ok', nodes: [node('zju-57')]});
    assert.equal(call.path, '/watchdog');
    if (call.method === 'GET') return reply(watchdogView(config), 200, {ETag: version});
    assert.equal(call.method, 'PUT');
    writes++;
    if (call.headers['If-Match'] !== version) return reply({detail: '守护配置已在其他窗口更新。'}, 412);
    config = call.body;
    version = '"saved"';
    return reply(watchdogView(config), 200, {ETag: version});
  });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  await h.panel.open(h.trigger);
  await h.find('tab-overview').emit('click');
  h.find('watchdog-box').open = true;
  await h.find('watchdog-box').emit('toggle');
  await flush();
  await h.input('watchdog-interval', '120');
  config = remoteConfig;
  version = '"disabled"';

  await h.find('watchdog-form').emit('submit');
  await flush();
  assert.deepEqual(h.calls.slice(1).map(call => call.method), ['GET', 'PUT', 'GET']);
  assert.equal(h.calls[2].headers['If-Match'], '"first"');
  assert.equal(config, remoteConfig);
  assert.equal(h.find('watchdog-enabled').checked, false);
  assert.equal(Number(h.find('watchdog-interval').value), 75);
  assert.match(h.find('watchdog-note').textContent, /已刷新最新状态，请核对后再保存/);

  await h.input('watchdog-interval', '90');
  await h.find('watchdog-form').emit('submit');
  await flush();
  assert.equal(h.calls.at(-1).headers['If-Match'], '"disabled"');
  assert.equal(writes, 2);
  assert.equal(config.enabled, false);
  assert.equal(config.interval_seconds, 90);
});
