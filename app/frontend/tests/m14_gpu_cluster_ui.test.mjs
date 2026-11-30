import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

const source = readFileSync(new URL('../js/gpu-cluster.js', import.meta.url), 'utf8');
const API = '/api/gpu-cluster';
const XSS = '<img src=x onerror="alert(1)">';
const UUID = 'GPU-00f90021-a8da-2428-6658-000000000001';
const OTHER_UUID = 'GPU-00f90021-a8da-2428-6658-000000000002';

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
const log = (fields = {}) => ({
  status: 'ok', series: [{name: 'loss', points: [{step: 1, value: 0.6}, {step: 9, value: 0.2}],
    latest: 0.2, min: 0.2, max: 0.6}], alerts: [], line_count: 2, tail_excerpt: '', ...fields,
});
const reply = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const portable = data => JSON.parse(JSON.stringify(data));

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
  Element.prototype.focus = function () {
    let root = this;
    while (root.parentNode) root = root.parentNode;
    root.activeElement = this;
  };
  Object.defineProperty(Element.prototype, 'isConnected', {
    configurable: true,
    get() { return this.tag === 'document' || this.parentNode?.isConnected === true; },
  });
  const timers = new Map(), calls = [], clipboard = [];
  const window = {navigator: {clipboard: {writeText: async text => { clipboard.push(text); }}}};
  vm.runInNewContext(source, {
    AbortController, document, window,
    fetch: (url, init) => {
      const path = url.slice(API.length);
      assert.equal(url, API + path);
      assert.equal(init.credentials, 'same-origin');
      assert.equal(init.cache, 'no-store');
      const call = {path, method: init.method, body: init.body && JSON.parse(init.body), signal: init.signal};
      calls.push(call);
      return answer(call);
    },
    setTimeout: (fn, delay) => {
      const timer = Symbol();
      timers.set(timer, {fn, delay});
      return timer;
    },
    clearTimeout: key => timers.delete(key),
  });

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
  return {panel, trigger, document, dialog, find, action, calls, timers, clipboard, change, input, checkbox};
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

test('现查从服务端绘制卡态并复制 UUID，体检按勾选与表单生成可复制 verdict', async () => {
  const launch = `export CUDA_VISIBLE_DEVICES="${UUID}"\nnohup setsid python train.py > /home/zhourui/train.log 2>&1 < /dev/null &`;
  const {panel, find, action, calls, clipboard, checkbox, input, change} = harness(call => {
    if (call.path === '/nodes') return reply({nodes: [node('zju-46', {default_log_path: '/home/zhourui/train.log'})]});
    if (call.path.endsWith('/probe')) return reply(snapshot([
      gpu({name: XSS}), gpu({index: 1, uuid: OTHER_UUID, memory_used_mib: 7000, utilization_gpu: 0}),
    ], [{gpu_uuid: OTHER_UUID, pid: 91}]));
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
  assert.equal(find('probe-output').querySelector('img'), null);
  assert.match(find('probe-output').textContent, /RTX PRO 6000/);
  assert.match(find('probe-output').textContent, /1 张空闲/);
  assert.match(find('probe-output').textContent, /占显存 0% 利用率封号告警.*91/s);
  assert.equal(find('probe-output').querySelector('progress').value, '400');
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
