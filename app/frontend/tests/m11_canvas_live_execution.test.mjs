import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const clientSource = readFileSync(new URL('../js/workflow-client.js', import.meta.url), 'utf8');
const graphSource = readFileSync(new URL('../js/workflow-graph.js', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../css/cursor.css', import.meta.url), 'utf8');
const API = '/api/workflows';
const definitions = API + '/definitions/';
const runs = API + '/runs';
const name = 'review';
const other = 'other_review';
const steps = [
  {id:'evidence', type:'prompt', prompt:'整理证据'},
  {id:'gate', type:'human', prompt:'核对证据', depends_on:['evidence']},
  {id:'write', type:'prompt', prompt:'撰写报告', depends_on:['gate']},
  {id:'index', type:'prompt', prompt:'生成索引', depends_on:['write']},
  {id:'quality', type:'prompt', prompt:'复核质量', depends_on:['evidence']},
];
const response = (data, status = 200) => ({ok:status < 400, status, json:async () => data});
const settle = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

async function harness({spec = {}, templates, respond, builtin = false} = {}) {
  const document = new Element('document');
  document.body = document.appendChild(new Element('body'));
  document.body.innerHTML = '<aside id="view-workflows"><div class="wf-toolbar"><input id="wf-search"></div><div id="wf-list"></div></aside>';
  const el = document.getElementById = id => walk(document).find(node => node.id === id);
  const create = tag => new Element(tag);
  document.createElement = create;
  document.createElementNS = (_, tag) => create(tag);
  Element.prototype.dispatchEvent = function (event) { void this.emit(event.type); };
  Element.prototype.contains = function (node) { return this === node || walk(this).includes(node); };
  const calls = [], timers = new Map(), activity = new Element();
  const window = {confirm:() => true, addEventListener:(type,fn) => activity.addEventListener(type,fn)};
  const listings = templates || [name, other].map(item => ({
    name:item, source:builtin ? 'builtin' : 'custom', editable:!builtin, steps,
  }));
  const context = ensureUtilInContext(vm.createContext({
    window, document, console, Event, AbortController, CSS:{escape:value => value},
    setTimeout(fn, ms) { const key = Symbol(); timers.set(key,{fn,ms}); return key; },
    clearTimeout(key) { timers.delete(key); },
    async fetch(url, options = {}) {
      const call = {url, method:options.method || 'GET', signal:options.signal, body:options.body && JSON.parse(options.body)};
      calls.push(call);
      const override = await respond?.(call);
      if (override) return override;
      if (url === API) return response({templates:listings});
      if (url === definitions + 'canvas') {
        const parsed = call.body.yaml.startsWith('{') ? JSON.parse(call.body.yaml) : {name:call.body.yaml.match(/^name: (.+)$/m)?.[1],steps,...spec};
        return response({status:'ok',spec:call.body.spec || parsed,yaml:call.body.spec ? JSON.stringify(call.body.spec) : call.body.yaml});
      }
      if (url.startsWith(definitions)) {
        const name = url.slice(definitions.length);
        if (call.method === 'PUT') return response({definition:{name,revision:'saved'}});
        return response({definition:{name,editable:!builtin,revision:'original',yaml:'name: '+name+'\nsteps: []\n'}});
      }
      if (url.startsWith(runs + '?')) return response({status:'ok',runs:[],names:[],total:0});
      throw new Error('意外请求 ' + url);
    },
  }));
  vm.runInContext(graphSource,context);
  vm.runInContext(clientSource,context);
  await document.emit('DOMContentLoaded');
  const api = window.WorkflowClient;
  const field = id => el('wf-definition-'+id);
  const node = id => field('canvas').querySelectorAll('.wf-graph-node').find(node => node.dataset.nodeId === id);
  const pendingPolls = () => [...timers].filter(([,timer]) => timer.ms === 800);
  return {
    api, activity, calls, document, el, field, node, pendingPolls,
    inspector:() => field('canvas').querySelector('.wf-graph-inspector'),
    start:async () => {
      if (field('run-now').disabled) await settle();
      await field('run-now').emit('click');
      await settle();
    },
    async tick() {
      const [next] = pendingPolls();
      assert.ok(next,'应有下一次状态轮询');
      timers.delete(next[0]); next[1].fn();
      await settle();
    },
  };
}

function snapshot(runId, status, data = {}) {
  return response({name,run_id:runId,status,elapsed_ms:1250,steps:[],...data});
}

function accepted(runId, workflow = name) {
  return response({status:'accepted',run_id:runId,name:workflow});
}

test('未保存的画布先转换并保存，表单预填项目与默认参数，确认后运行保存版本', async () => {
  const saving = deferred(), started = deferred();
  const h = await harness({
    spec:{params:{topic:{type:'string',required:true,default:'默认主题'}, rounds:{type:'int',default:3},
      locked:{type:'bool',default:false}, paths:{type:'list',default:['paper,rev.pdf']}, notes:{type:'string'}}},
    respond(call) {
      if (call.method === 'PUT') { started.resolve(); return saving.promise; }
      if (call.url === API + '/' + name + '/run') return accepted('m11-params');
      if (call.url === runs + '/m11-params') return snapshot('m11-params','ok');
    },
  });
  await h.api.openWithParams(name,{topic:'项目的 001 号主题'}, {projectId:'p-1'});
  await h.api.openInCanvas(name);
  const raw = h.inspector().querySelector('textarea');
  const edit = JSON.parse(raw.value); edit.prompt = '待保存的草稿';
  raw.value = JSON.stringify(edit);
  const opening = h.start();
  await started.promise;
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,0);
  const save = h.calls.find(call => call.method === 'PUT');
  assert.equal(save.body.revision,'original');
  assert.equal(JSON.parse(save.body.yaml).steps[0].prompt,'待保存的草稿');
  saving.resolve(response({definition:{name,revision:'new'}}));
  await opening;
  assert.equal(h.el('wf-canvas-run-bar').open,true);
  assert.equal(h.el('wf-canvas-interactive-human').checked,true);
  const input = key => h.el('wf-canvas-run-bar').querySelectorAll('.wf-param-input').find(field => field.dataset.pname === key);
  assert.equal(input('topic').value,'项目的 001 号主题');
  assert.equal(input('rounds').value,'3');
  input('topic').value = '';
  await h.el('wf-canvas-run-confirm').emit('click');
  assert.match(h.field('status').textContent,/topic.*必填/);
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,0);
  input('topic').value = '001 初稿';
  const interactive = h.el('wf-canvas-interactive-human');
  interactive.checked = false;
  await interactive.emit('change');
  await h.el('wf-canvas-run-confirm').emit('click');
  await settle();
  const post = h.calls.find(call => call.url.endsWith('/run'));
  assert.deepEqual(post.body.params,{topic:'001 初稿',rounds:3,locked:false,paths:['paper,rev.pdf']});
  assert.equal(post.body.async,true);
  assert.equal(post.body.interactive_human,false);
  assert.equal(h.field('panel').hidden,false);
  assert.equal(h.field('canvas').hidden,false);
  assert.equal(h.calls.filter(call => call.method === 'PUT').length,1);
});

test('无必填参数时立即启动原始内置模板，使用元数据默认值', async () => {
  const h = await harness({
    builtin:true, spec:{steps:[{id:'evidence',skill:'arxiv_search'}]},
    templates:[{name,params:[{name:'arxiv_id',type:'string',default:'0704.0001'}]}],
    respond(call) {
      if (call.url === API + '/' + name + '/run') return accepted('m11-builtin');
      if (call.url === runs + '/m11-builtin') return snapshot('m11-builtin','ok');
    },
  });
  await h.api.refresh();
  assert.equal(h.field('name').value,name+'_copy');
  assert.equal(h.el('wf-canvas-run-bar').hidden,false);
  assert.equal(h.el('wf-canvas-run-bar').open,false);
  await h.start();
  const request = h.calls.find(call => call.url.endsWith('/run'));
  assert.equal(request.url,API + '/' + name + '/run');
  assert.deepEqual(request.body.params,{arxiv_id:'0704.0001'});
  assert.equal(request.body.interactive_human,false);
  assert.ok(h.calls.every(call => call.method !== 'PUT'));
});

test('草稿语法、后端校验及保存冲突均阻止运行旧版', async () => {
  let failure = 'convert';
  const h = await harness({respond(call) {
    if (call.url === definitions + 'canvas' && call.body.spec && failure === 'convert') return response({detail:'定义校验失败'},422);
    if (call.method === 'PUT') return response({detail:'保存版本冲突'},409);
  }});
  await h.api.openInCanvas(name);
  const draft = h.inspector().querySelector('textarea');
  draft.value = '{编辑中';
  await h.start();
  assert.equal(draft.value,'{编辑中');
  assert.match(h.field('status').textContent,/JSON.*语法错误/);
  draft.value = JSON.stringify({...steps[0],prompt:'新编辑'});
  await h.start();
  assert.match(h.field('status').textContent,/定义校验失败/);
  assert.equal(h.calls.filter(call => call.method === 'PUT').length,0);
  failure = 'save';
  await h.start();
  assert.match(h.field('status').textContent,/保存版本冲突/);
  assert.ok(h.calls.every(call => !call.url.endsWith('/run')));
  assert.equal(h.field('run-now').disabled,false);
});

test('实时节点、连线和 M10 遥测随快照更新，保留编辑中的 JSON 与 Markdown 文本预览', async () => {
  const output = deferred();
  const path = '/runs/a&b/<result>.md';
  const runId = 'm11-lights';
  let polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted(runId);
    if (call.url === runs + '/' + runId) {
      polls++;
      if (polls === 1) return snapshot(runId,'running',{steps:[{id:'evidence',status:'running'}]});
      if (polls === 2) return snapshot(runId,'running',{
        steps:[{id:'evidence',status:'ok',accept:'passed',elapsed_ms:245,output_path:path},
          {id:'gate',status:'running'},{id:'write',status:'unverified',warning:'引用待复核'}],
        budget_state:{stage:'NORMAL',spent_tokens:1200},relay_events:[{to_provider:'claude_code'}],
      });
      if (polls === 3) return snapshot(runId,'partial',{steps:[
        {id:'evidence',status:'ok',accept:'passed',elapsed_ms:245,output_path:path},
        {id:'gate',status:'ok',accept:'not_declared'}, {id:'write',status:'failed',error:'<img src=x>'},
        {id:'index',status:'skipped'}, {id:'quality',status:'ok',accept:'unverified'},
      ]});
      throw new Error('终态后仍在轮询');
    }
    if (call.url === API + '/output?path=' + encodeURIComponent(path)) return output.promise;
  }});
  await h.api.openInCanvas(name);
  await h.start();
  assert.equal(h.calls.find(call => call.url.endsWith('/run')).body.interactive_human,true);
  const evidence = h.node('evidence'), raw = h.inspector().querySelector('textarea');
  assert.equal(evidence.dataset.runState,'running');
  assert.equal(h.node('gate').dataset.runState,'pending');
  assert.equal(h.el('wf-canvas-run-telemetry').hidden,true);
  assert.match(h.el('wf-canvas-run-elapsed').textContent,/耗时/);
  assert.equal(h.el('wf-canvas-run-stop').hidden,false);
  raw.value = '{正在编辑';
  await h.tick();
  assert.equal(h.node('evidence'),evidence);
  assert.equal(h.inspector().querySelector('textarea'),raw);
  assert.equal(raw.value,'{正在编辑');
  assert.match(evidence.querySelector('.wf-graph-run-badge').textContent,/✅ 245 ms/);
  assert.equal(h.node('write').dataset.runState,'warn');
  assert.ok(h.field('canvas').querySelector('.edge-active'));
  assert.match(h.el('wf-canvas-run-telemetry').textContent,/预算 NORMAL · 1\.2k tok.*已接力 → claude_code/);
  const preview = h.inspector().querySelector('[data-wf-canvas-output]').emit('click');
  assert.match(h.inspector().querySelector('.wf-graph-live-output').textContent,/正在读取/);
  await h.tick();
  assert.equal(h.pendingPolls().length,0);
  assert.equal(h.node('gate').dataset.runState,'warn');
  assert.equal(h.node('write').dataset.runState,'failed');
  assert.equal(h.node('index').dataset.runState,'skipped');
  assert.equal(h.node('quality').dataset.runState,'warn');
  assert.ok(h.field('canvas').querySelector('.edge-done'));
  assert.equal(h.el('wf-canvas-run-telemetry').hidden,true);
  assert.equal(h.el('wf-canvas-run-stop').hidden,true);
  assert.match(h.el('wf-canvas-run-summary').textContent,/部分完成.*未声明验收.*验收待核实/);
  output.resolve(response({status:'ok',content:'# 证据\n<img src=x onerror=alert(1)>'}));
  await preview;
  assert.match(h.inspector().querySelector('.wf-graph-live-output').textContent,/<img src=x onerror=alert\(1\)>/);
  assert.equal(h.inspector().querySelector('img'),null);
  await h.node('write').querySelector('.wf-graph-node-head').emit('click');
  assert.match(h.inspector().querySelector('.wf-graph-live-reason').textContent,/<img src=x>/);
  assert.equal(h.inspector().querySelector('img'),null);
  assert.equal(h.inspector().querySelector('textarea').dataset.wfJsonEditor,'');
  await h.el('wf-canvas-run-clear').emit('click');
  assert.equal(h.el('wf-canvas-run-status').hidden,true);
  assert.equal(h.node('gate').dataset.runState,'');
  assert.equal(h.field('canvas').querySelector('.edge-done'),null);
  assert.match(styles,/prefers-reduced-motion: no-preference[^}]+\.run-running/s);
});

for (const [gateState, approve] of [['pending',true],['waiting',false]]) {
  test(`从节点与属性面板阻止拍板双提交，并立即读取${approve ? '批准' : '拒绝'}后的状态`, async () => {
    const approval = deferred(), stalePoll = deferred();
    const runId = 'm11-gate-' + gateState;
    let polls = 0;
    const h = await harness({respond(call) {
      if (call.url.endsWith('/run')) return accepted(runId);
      if (call.url === runs + '/' + runId + '/approval') return approval.promise;
      if (call.url === runs + '/' + runId) {
        if (++polls === 1) return snapshot(runId,'running',{steps:[{id:'evidence',status:'running'}]});
        if (polls === 2) return snapshot(runId,'running',{steps:[
          {id:'evidence',status:'ok',accept:'passed'}, {id:'gate',status:'running'},
        ],approval:{step_id:'gate',request_id:'req-1',state:gateState,preview:{state:'recorded',value:{text:'<script>证据</script>'}}}});
        if (polls === 3) return stalePoll.promise;
        return snapshot(runId,approve ? 'running' : 'partial',{steps:[
          {id:'evidence',status:'ok',accept:'passed'},
          {id:'gate',status:approve ? 'ok' : 'failed',accept:approve ? 'passed' : null},
          {id:'write',status:approve ? 'running' : 'skipped'},
        ]});
      }
    }});
    await h.api.openInCanvas(name);
    await h.start();
    h.inspector().querySelector('textarea').value = '{运行开始之后的草稿';
    await h.tick();
    const card = h.node('gate');
    assert.match(card.className,/run-waiting/);
    assert.match(h.node('evidence').className,/selected/);
    assert.equal(h.inspector().querySelector('textarea').value,'{运行开始之后的草稿');
    await card.querySelector('.wf-graph-node-head').emit('click');
    const cardButtons = card.querySelectorAll('[data-wf-canvas-decision]');
    const inspectorButtons = h.inspector().querySelectorAll('[data-wf-canvas-decision]');
    assert.match(card.className,/selected.*run-waiting|run-waiting.*selected/);
    assert.equal(h.inspector().querySelector('textarea').dataset.wfJsonEditor,'');
    assert.equal(cardButtons[0].parentNode.hidden,false);
    assert.equal(inspectorButtons[0].parentNode.hidden,false);
    assert.match(h.inspector().querySelector('.wf-graph-live-evidence').textContent,/<script>/);
    assert.equal(h.inspector().querySelector('script'),null);
    const deciding = (approve ? cardButtons[0] : inspectorButtons[1]).emit('click');
    assert.ok([...cardButtons,...inspectorButtons].every(button => button.disabled));
    await cardButtons[1].emit('click');
    await inspectorButtons[0].emit('click');
    const posts = h.calls.filter(call => call.url.endsWith('/approval'));
    assert.equal(posts.length,1);
    assert.deepEqual(posts[0].body,{step_id:'gate',request_id:'req-1',approved:approve});
    await h.tick();
    const stale = h.calls.filter(call => call.url === runs + '/' + runId).at(-1);
    approval.resolve(response({status:'decision_received',run_id:runId,decision:{
      step_id:'gate',request_id:'req-1',state:approve ? 'approved' : 'rejected',
    }}));
    await deciding;
    assert.equal(stale.signal.aborted,true);
    stalePoll.resolve(snapshot(runId,'running',{steps:[{id:'gate',status:'running'}],
      approval:{step_id:'gate',request_id:'req-1',state:gateState}}));
    await settle();
    assert.equal(polls,4);
    assert.match(h.el('wf-canvas-run-note').textContent,approve ? /批准已接收/ : /拒绝已接收/);
    assert.match(h.inspector().querySelector('.wf-graph-live-decision').textContent,/已接收/);
    assert.equal(h.node('write').dataset.runState,approve ? 'running' : 'skipped');
    assert.equal(h.pendingPolls().length,approve ? 1 : 0);
    await h.node('evidence').querySelector('.wf-graph-node-head').emit('click');
    assert.equal(h.inspector().querySelector('textarea').value,'{运行开始之后的草稿');
  });
}

test('读不到人工证据时只允许拒绝，停止请求立即刷新并清理终态轮询', async () => {
  const runId = 'm11-stop';
  const failure = deferred();
  let polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted(runId);
    if (call.url === runs + '/' + runId + '/stop') return response({status:'stop_requested',message:'已登记停止'});
    if (call.url === runs + '/' + runId) {
      if (++polls === 1) return snapshot(runId,'running',{steps:[
        {id:'evidence',status:'ok',accept:'passed',output_path:'/runs/evidence.md'},
      ],approval:{step_id:'gate',request_id:'req-1',state:'waiting',preview:{state:'unavailable',reason:'预览暂不可用'}}});
      return snapshot(runId,'interrupted',{stop_reason:'user'});
    }
    if (call.url.startsWith(API + '/output?')) return failure.promise;
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const [approve,reject] = h.node('gate').querySelectorAll('[data-wf-canvas-decision]');
  assert.equal(approve.disabled,true);
  assert.equal(reject.disabled,false);
  await h.node('evidence').querySelector('.wf-graph-node-head').emit('click');
  const preview = h.inspector().querySelector('[data-wf-canvas-output]').emit('click');
  failure.resolve(response({status:'error',error:'文件无法读取'}));
  await preview;
  assert.match(h.inspector().querySelector('.wf-graph-live-output').textContent,/文件无法读取/);
  await h.el('wf-canvas-run-stop').emit('click');
  await settle();
  assert.deepEqual(h.calls.filter(call => call.url.endsWith('/stop')).map(call => call.method),['POST']);
  assert.match(h.el('wf-canvas-run-summary').textContent,/已按请求停止/);
  assert.equal(h.pendingPolls().length,0);
});

test('切换模板取消正在读取的状态与产物，迟到响应不会覆盖共享节点 ID 的新画布', async () => {
  const latePoll = deferred(), lateOutput = deferred();
  const runId = 'm11-old';
  let polls = 0;
  const h = await harness({respond(call) {
    if (call.url === API + '/' + name + '/run') return accepted(runId);
    if (call.url === runs + '/' + runId) {
      if (++polls > 1) return latePoll.promise;
      return snapshot(runId,'running',{steps:[{id:'evidence',status:'ok',accept:'passed',output_path:'/runs/evidence.md'}]});
    }
    if (call.url.startsWith(API + '/output?')) return lateOutput.promise;
    if (call.url === API + '/' + other + '/run') return accepted('m11-other',other);
    if (call.url === runs + '/m11-other') return snapshot('m11-other','running',{name:other,steps:[{id:'evidence',status:'running'}]});
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const output = h.inspector().querySelector('[data-wf-canvas-output]').emit('click');
  await h.tick();
  const old = h.calls.filter(call => call.url === runs + '/' + runId).at(-1);
  const artifact = h.calls.find(call => call.url.startsWith(API + '/output?'));
  await h.api.openInCanvas(other);
  assert.equal(old.signal.aborted,true);
  assert.equal(artifact.signal.aborted,true);
  await h.start();
  latePoll.resolve(snapshot(runId,'failed',{steps:[{id:'evidence',status:'failed',error:'旧运行错误'}]}));
  lateOutput.resolve(response({status:'ok',content:'上一张画布的产物'}));
  await output;
  await settle();
  assert.equal(h.field('name').value,other);
  assert.equal(h.node('evidence').dataset.runState,'running');
  assert.doesNotMatch(h.inspector().textContent,/旧运行错误|上一张画布的产物/);
  assert.equal(h.pendingPolls().length,1);
  await h.field('close').emit('click');
  assert.equal(h.pendingPolls().length,0);
  assert.equal(h.el('wf-canvas-run-status').hidden,true);
});

test('新运行与离开工作区取消旧预览和未返回的启动请求', async () => {
  const lateOutput = deferred(), lateStart = deferred();
  let starts = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return ++starts === 1 ? accepted('m11-finished') : lateStart.promise;
    if (call.url === runs + '/m11-finished') return snapshot('m11-finished','ok',{steps:[
      {id:'evidence',status:'ok',accept:'passed',output_path:'/runs/evidence.md'},
    ]});
    if (call.url.startsWith(API + '/output?')) return lateOutput.promise;
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const preview = h.inspector().querySelector('[data-wf-canvas-output]').emit('click');
  const restart = h.start();
  assert.equal(h.calls.find(call => call.url.startsWith(API + '/output?')).signal.aborted,true);
  const request = h.calls.filter(call => call.url.endsWith('/run')).at(-1);
  await h.activity.emit('activity-changed',{detail:{name:'home'}});
  assert.equal(request.signal.aborted,true);
  lateStart.resolve(accepted('m11-too-late'));
  lateOutput.resolve(response({status:'ok',content:'过期预览'}));
  await Promise.all([restart,preview]);
  assert.equal(h.el('wf-canvas-run-status').hidden,true);
  assert.ok(h.calls.every(call => call.url !== runs + '/m11-too-late'));
  assert.equal(h.pendingPolls().length,0);
});

test('打开画布只恢复同名活动运行，历史详情可在画布中打开指定运行', async () => {
  const h = await harness({respond(call) {
    if (call.url.startsWith(runs + '?') && call.url.includes('status=running'))
      return response({runs:[{name:other,status:'running',run_id:'m11-stray'},{name,status:'running',run_id:'m11-resumed'}]});
    if (call.url === runs + '/m11-resumed') return snapshot('m11-resumed','running',{steps:[{id:'gate',status:'running'}]});
    if (call.url === runs + '/m11-history') return snapshot('m11-history','ok',{name:other,steps:[{id:'evidence',status:'ok',accept:'passed'}]});
  }});
  await h.api.openInCanvas(name);
  await settle();
  assert.equal(h.node('gate').dataset.runState,'running');
  assert.equal(h.pendingPolls().length,1);
  assert.ok(h.calls.every(call => call.url !== runs + '/m11-stray'));
  await h.api.viewRun('m11-history');
  assert.equal(h.pendingPolls().length,0);
  const detail = h.el('wf-history-detail');
  const canvas = detail.querySelectorAll('button').find(button => button.textContent === '🎨 画布编排');
  await canvas.emit('click');
  await settle();
  assert.equal(h.field('name').value,other);
  assert.equal(h.node('evidence').dataset.runState,'ok');
  assert.equal(h.node('gate').dataset.runState,'pending');
  assert.equal(h.calls.filter(call => call.url === runs + '/m11-history').length,2);
  assert.equal(h.pendingPolls().length,0);
});

const visualField = (h,key) => h.inspector().querySelectorAll('[data-wf-vfield]').find(field => field.dataset.wfVfield === key);
const decisions = host => host.querySelectorAll('[data-wf-canvas-decision]');
const waiting = (runId, preview = {state:'recorded',value:{source:'实验记录'}}) =>
  snapshot(runId,'running',{steps:[{id:'gate',status:'running'}],
    approval:{step_id:'gate',request_id:'gate-request',state:'waiting',preview}});

test('无效节点 ID 与超时草稿保留原输入，阻止原地运行，撤销或更正后恢复', async () => {
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted('m11-fixed');
    if (call.url === runs + '/m11-fixed') return snapshot('m11-fixed','ok');
  }});
  await h.api.openInCanvas(name);
  let id = visualField(h,'id');
  id.value = 'gate';
  await id.emit('change');
  assert.equal(id.value,'gate');
  assert.equal(id['aria-invalid'],'true');
  assert.ok(h.node('evidence'));
  await h.node('gate').querySelector('.wf-graph-node-head').emit('click');
  const timeout = visualField(h,'approval_timeout_seconds');
  timeout.value = '86401';
  await timeout.emit('change');
  assert.equal(timeout.value,'86401');
  await h.start();
  assert.match(h.field('status').textContent,/节点 evidence.*待修正.*重复/);
  assert.ok(h.calls.every(call => call.method !== 'PUT' && !call.url.endsWith('/run')));
  await h.node('evidence').querySelector('.wf-graph-node-head').emit('click');
  id = visualField(h,'id');
  assert.equal(id.value,'gate');
  assert.equal(id['aria-invalid'],'true');
  id.value = 'evidence';
  await id.emit('input');
  assert.equal(id['aria-invalid'],'false');
  await h.start();
  assert.match(h.field('status').textContent,/节点 gate.*超时秒数/);
  await h.node('gate').querySelector('.wf-graph-node-head').emit('click');
  visualField(h,'approval_timeout_seconds').value = '65';
  await visualField(h,'approval_timeout_seconds').emit('change');
  await h.start();
  const save = h.calls.find(call => call.method === 'PUT');
  assert.equal(JSON.parse(save.body.yaml).steps.find(step => step.id === 'gate').approval_timeout_seconds,65);
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,1);
});

test('技能参数校验失败时保留非法值并阻止运行，改成有限数值后可保存运行', async () => {
  const h = await harness({spec:{steps:[{id:'convert',skill:'unit_convert',params:{value:1}}]},respond(call) {
    if (call.url.endsWith('/run')) return accepted('m11-skill-param');
    if (call.url === runs + '/m11-skill-param') return snapshot('m11-skill-param','ok');
  }});
  await h.api.openInCanvas(name);
  const parameter = h.inspector().querySelector('[data-wf-param-key]');
  parameter.value = '1e999';
  await parameter.emit('input');
  await parameter.emit('change');
  assert.equal(parameter.value,'1e999');
  assert.equal(parameter['aria-invalid'],'true');
  await h.start();
  assert.match(h.field('status').textContent,/有限数值/);
  assert.ok(h.calls.every(call => !call.url.endsWith('/run')));
  parameter.value = '2';
  await parameter.emit('input');
  assert.equal(parameter['aria-invalid'],'false');
  await h.start();
  const save = h.calls.find(call => call.method === 'PUT');
  assert.equal(JSON.parse(save.body.yaml).steps[0].params.value,2);
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,1);
});

test('恢复活动运行时，从历史查询到首份快照全程锁定两个运行入口', async () => {
  const lookup = deferred(), initial = deferred();
  const runId = 'm11-recovery-lock';
  const h = await harness({respond(call) {
    if (call.url.startsWith(runs + '?') && call.url.includes('status=running')) return lookup.promise;
    if (call.url === runs + '/' + runId) return initial.promise;
  }});
  await h.api.openInCanvas(name);
  const clickWhileRecovering = async () => {
    assert.equal(h.field('run-now').disabled,true);
    assert.equal(h.el('wf-canvas-run-confirm').disabled,true);
    await h.field('run-now').emit('click');
    await h.el('wf-canvas-run-confirm').emit('click');
    assert.ok(h.calls.every(call => !call.url.endsWith('/run')));
  };
  await clickWhileRecovering();
  lookup.resolve(response({runs:[{run_id:runId,name,status:'running'}]}));
  await settle();
  assert.equal(h.calls.filter(call => call.url === runs + '/' + runId).length,1);
  await clickWhileRecovering();
  initial.resolve(waiting(runId));
  await settle();
  assert.equal(h.node('gate').dataset.runState,'waiting');
  assert.equal(h.field('run-now').disabled,true);
});

test('启动回执丢失时用提交的 run_id 恢复正在运行的工作流', async () => {
  const recovered = deferred();
  let runId, polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) {
      runId = call.body.run_id;
      throw new TypeError('连接中断');
    }
    if (runId && call.url === runs + '/' + runId) {
      if (++polls === 1) return recovered.promise;
      return snapshot(runId,'ok');
    }
  }});
  await h.api.openInCanvas(name);
  await h.start();
  assert.match(runId,/^wf-/);
  assert.equal(polls,1);
  assert.equal(h.field('run-now').disabled,true);
  assert.equal(h.el('wf-canvas-run-clear').disabled,true);
  await h.field('run-now').emit('click');
  recovered.resolve(snapshot(runId,'running',{steps:[{id:'evidence',status:'running'}]}));
  await settle();
  assert.equal(h.node('evidence').dataset.runState,'running');
  assert.equal(h.field('run-now').disabled,true);
  await h.tick();
  assert.equal(h.field('run-now').disabled,false);
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,1);
});

test('启动回执不完整且第一次探测失败时继续查询，明确查不到后才允许重试', async () => {
  let submitted, starts = 0, polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) {
      if (++starts > 1) return accepted('m11-retry');
      submitted = call.body.run_id;
      return {ok:true,json:async () => { throw new Error('响应体中断'); }};
    }
    if (submitted && call.url === runs + '/' + submitted) {
      if (++polls === 1) return response({status:'unavailable',reason:'暂时无法读取'});
      return snapshot(submitted,'unknown',{reason:'没有这条运行记录'});
    }
    if (call.url === runs + '/m11-retry') return snapshot('m11-retry','ok');
  }});
  await h.api.openInCanvas(name);
  await h.start();
  assert.equal(h.field('run-now').disabled,true);
  await h.tick();
  assert.match(h.el('wf-canvas-run-summary').textContent,/查不到这条运行/);
  assert.equal(h.field('run-now').disabled,false);
  await h.start();
  assert.equal(starts,2);
  assert.notEqual(h.calls.filter(call => call.url.endsWith('/run')).at(-1).body.run_id,submitted);
});

test('中途切换画布后继续查提交过的运行 ID，忽略前一画布的迟到探测结果', async () => {
  const firstProbe = deferred();
  let runId, polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) {
      runId = call.body.run_id;
      throw new TypeError('启动回执丢失');
    }
    if (runId && call.url === runs + '/' + runId)
      return ++polls === 1 ? firstProbe.promise : snapshot(runId,'running',{steps:[{id:'evidence',status:'running'}]});
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const probe = h.calls.at(-1);
  await h.api.openInCanvas(other);
  assert.equal(probe.signal.aborted,true);
  await h.api.openInCanvas(name);
  await settle();
  firstProbe.resolve(snapshot(runId,'failed',{error:'过期探测'}));
  await settle();
  assert.equal(h.node('evidence').dataset.runState,'running');
  assert.doesNotMatch(h.el('wf-canvas-run-note').textContent,/过期探测/);
  assert.equal(h.field('run-now').disabled,true);
  assert.equal(h.calls.filter(call => call.url.endsWith('/run')).length,1);
});

test('属性获得焦点或有未提交的编辑时只点亮拍板卡，编辑完成后才自动选择', async () => {
  const runId = 'm11-keep-focus';
  let polls = 0;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted(runId);
    if (call.url === runs + '/' + runId) return ++polls === 1 ? snapshot(runId,'running') : waiting(runId);
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const id = visualField(h,'id');
  h.document.activeElement = id;
  await h.tick();
  assert.equal(h.document.activeElement,id);
  assert.equal(visualField(h,'id'),id);
  assert.equal(h.node('gate').dataset.runState,'waiting');
  assert.match(h.el('wf-canvas-run-summary').textContent,/等待人工拍板.*gate/);
  id.value = 'typed_but_uncommitted';
  h.document.activeElement = null;
  await h.tick();
  assert.equal(visualField(h,'id'),id);
  assert.equal(id.value,'typed_but_uncommitted');
  id.value = 'evidence';
  await h.tick();
  assert.match(h.node('gate').className,/\bselected\b/);
});

for (const [label,preview] of [
  ['省略预览',undefined], ['空预览',null], ['预览报告错误',{state:'recorded',value:{},error:'预览损坏'}],
  ['预览标记不可用',{state:'recorded',value:{},unavailable:true}],
  ['预览阻止批准',{state:'recorded',value:{},blocked_reason:'证据尚未通过核对'}],
]) {
  test(label + '时拒绝仍可用，批准禁用并显示证据警告', async () => {
    const runId = 'm11-evidence';
    const h = await harness({respond(call) {
      if (call.url.endsWith('/run')) return accepted(runId);
      if (call.url === runs + '/' + runId) return snapshot(runId,'running',{approval:{
        step_id:'gate',request_id:'gate-request',state:'waiting',...(preview === undefined ? {} : {preview}),
      }});
    }});
    await h.api.openInCanvas(name);
    await h.start();
    for (const host of [h.node('gate'),h.inspector()]) {
      const [approve,reject] = decisions(host);
      assert.equal(approve.disabled,true);
      assert.equal(reject.disabled,false);
      await approve.emit('click');
    }
    const warning = preview == null ? /缺少拍板证据/ : /拍板证据不可用/;
    assert.match(h.inspector().querySelector('.wf-graph-live-evidence').textContent,warning);
    assert.match(h.el('wf-canvas-run-note').textContent,warning);
    assert.ok(h.calls.every(call => !call.url.endsWith('/approval')));
  });
}

test('拍板 POST 跨模板切换保持有效，返回同一运行后锁定决定直到服务端推进', async () => {
  const submitted = deferred();
  const runId = 'm11-cross-canvas-approval';
  let decided = false;
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted(runId);
    if (call.url === runs + '/' + runId + '/approval') return submitted.promise;
    if (call.url === runs + '/' + runId) return decided ? snapshot(runId,'ok') : waiting(runId);
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const deciding = decisions(h.node('gate'))[0].emit('click');
  const approvalPost = h.calls.find(call => call.url.endsWith('/approval'));
  await h.api.openInCanvas(other);
  assert.notEqual(approvalPost.signal?.aborted,true);
  await h.api.openInCanvas(name);
  await settle();
  for (const host of [h.node('gate'),h.inspector()]) {
    const buttons = decisions(host);
    assert.equal(buttons.length,2);
    assert.ok(buttons.every(button => button.disabled));
    await buttons[1].emit('click');
  }
  assert.equal(h.calls.filter(call => call.url.endsWith('/approval')).length,1);
  decided = true;
  submitted.resolve(response({status:'decision_received',run_id:runId,
    decision:{step_id:'gate',request_id:'gate-request',state:'approved'}}));
  await deciding;
  await settle();
  assert.match(h.el('wf-canvas-run-note').textContent,/批准已接收/);
  assert.match(h.el('wf-canvas-run-summary').textContent,/完成/);
});

test('下一份拍板请求可独立提交，上一份迟到的回执不会覆盖较新的决定', async () => {
  const first = deferred();
  const runId = 'm11-multiple-approvals';
  let requestId = 'first';
  const receipt = (id,state) => response({status:'decision_received',run_id:runId,
    decision:{step_id:'gate',request_id:id,state}});
  const h = await harness({respond(call) {
    if (call.url.endsWith('/run')) return accepted(runId);
    if (call.url === runs + '/' + runId) return requestId ? snapshot(runId,'running',{
      approval:{step_id:'gate',request_id:requestId,state:'waiting',preview:{state:'recorded',value:'实验记录'}},
    }) : snapshot(runId,'partial');
    if (call.url.endsWith('/approval')) {
      if (call.body.request_id === 'first') return first.promise;
      requestId = null;
      return receipt('second','rejected');
    }
  }});
  await h.api.openInCanvas(name);
  await h.start();
  const old = decisions(h.node('gate'))[0].emit('click');
  requestId = 'second';
  await h.tick();
  const reject = decisions(h.node('gate'))[1];
  assert.equal(reject.disabled,false);
  await reject.emit('click');
  await settle();
  first.resolve(receipt('first','approved'));
  await old;
  assert.equal(h.calls.filter(call => call.url.endsWith('/approval')).length,2);
  assert.match(h.el('wf-canvas-run-note').textContent,/拒绝已接收/);
});

for (const edit of ['重命名','删除']) {
  test(edit + '草稿中的拍板节点后，状态栏仍可按原步骤 ID 提交决定', async () => {
    const runId = 'm11-orphaned-gate';
    let decided = false;
    const h = await harness({respond(call) {
      if (call.url.endsWith('/run')) return accepted(runId);
      if (call.url === runs + '/' + runId) return decided ? snapshot(runId,'partial') : waiting(runId);
      if (call.url === runs + '/' + runId + '/approval') {
        decided = true;
        return response({status:'decision_received',run_id:runId,
          decision:{step_id:'gate',request_id:'gate-request',state:'rejected'}});
      }
    }});
    await h.api.openInCanvas(name);
    await h.start();
    const fallback = h.el('wf-canvas-approval-fallback');
    assert.equal(fallback.hidden,true);
    if (edit === '重命名') {
      const id = visualField(h,'id');
      id.value = 'changed_gate';
      await id.emit('change');
    } else {
      const remove = h.inspector().querySelectorAll('[data-wf-graph-action]').find(btn => btn.dataset.wfGraphAction === 'remove');
      await remove.emit('click');
    }
    assert.equal(h.node('gate'),undefined);
    assert.equal(fallback.hidden,false);
    assert.equal(fallback.parentNode,h.el('wf-canvas-run-status'));
    assert.match(h.el('wf-canvas-approval-evidence').textContent,/实验记录/);
    const [approve,reject] = decisions(fallback);
    assert.equal(approve.disabled,false);
    assert.equal(reject.disabled,false);
    await reject.emit('click');
    await settle();
    assert.deepEqual(h.calls.find(call => call.url.endsWith('/approval')).body,
      {step_id:'gate',request_id:'gate-request',approved:false});
    assert.equal(fallback.hidden,true);
    assert.match(h.el('wf-canvas-run-note').textContent,/拒绝已接收/);
  });
}
