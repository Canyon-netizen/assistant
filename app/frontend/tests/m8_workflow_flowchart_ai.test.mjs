import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const sources = ['workflow-graph', 'workflow-client'].map(name =>
  fs.readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8'));
const plain = value => JSON.parse(JSON.stringify(value));
const response = data => ({ok: true, json: async () => data});
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}
const spec = {name: 'research_review', steps: [
  {id: 'search', skill: 'arxiv_search', params: {query: 'evaluation'}},
  {id: 'review', type: 'prompt', prompt: '核对证据', depends_on: ['search']},
  {id: 'approve', type: 'human', prompt: '确认路线', depends_on: ['review']},
]};

async function harness(responder, window = {}) {
  const document = new Element('document');
  document.head = document.appendChild(new Element('head'));
  document.body = document.appendChild(new Element('body'));
  document.body.innerHTML = `<aside id="view-workflows"><div class="wf-toolbar"><button id="existing-new">＋ 新建工作流</button></div><div id="wf-list"></div></aside>`;
  document.getElementById = id => walk(document).find(node => node.id === id);
  document.createElement = tag => new Element(tag);
  document.createElementNS = (_, tag) => new Element(tag);
  const calls = [];
  const context = ensureUtilInContext(vm.createContext({
    window, document, console, Date, Math, CSS: {escape: x => x},
    setInterval: () => 1, clearInterval() {}, clearTimeout() {},
    setTimeout(fn) { queueMicrotask(fn); return 1; },
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      calls.push({url, method: options.method || 'GET', body});
      if (responder) {
        const data = await responder(url, body);
        if (data) return response(data);
      }
      if (url.endsWith('/canvas')) return response({spec: body.spec || spec, yaml: body.spec ? JSON.stringify(body.spec) : body.yaml});
      if (url === '/api/workflows') return response({templates: [spec]});
      throw new Error('意外请求 ' + url);
    },
  }));
  for (const source of sources) vm.runInContext(source, context);
  await document.emit('DOMContentLoaded');
  const {WorkflowClient: api, WorkflowGraph: graph} = context.window;
  return {api, graph, document, calls, el: document.getElementById,
    pick: selector => document.querySelector(selector)};
}

test('流程图按依赖排列并行节点，渲染节点类型、状态、耗时并转义不可信文本', async () => {
  const {api} = await harness();
  const malicious = '"><img src=x onerror=alert(1)>';
  const steps = [
    {id: 'broadcast', type: 'bridge', depends_on: ['approval']},
    {id: 'approval', type: 'human', depends_on: ['summary']},
    {id: 'verify', type: 'agent', depends_on: ['summary']},
    {id: 'summary', type: 'prompt', depends_on: [malicious, 'other']},
    {id: malicious, label: '<script>hello</script>', skill: '<b>plugin</b>'},
    {id: 'other', skill: 'metric_freeze'},
    {id: 'skipped', type: 'prompt', depends_on: ['approval']},
  ];
  const live = [
    {id: malicious, status: 'ok', elapsed_ms: 1200},
    {id: 'other', status: 'ok', accept: 'failed'},
    {id: 'summary', status: 'failed'},
    {id: 'verify', status: 'running'},
    {id: 'approval', status: 'waiting'},
    {id: 'skipped', status: 'skipped'},
  ];
  const html = api.renderFlowchartStripHtml(steps, live);
  for (const marker of ['🧪 插件', '✨ AI 推理', '🛑 人工拍板', '🤖 代理', '📤 投递',
    'is-pending', 'is-running', 'is-waiting', 'is-ok', 'is-warn', 'is-failed', 'is-skipped',
    '→', '1.2 秒', '&lt;b&gt;plugin&lt;/b&gt;', '&lt;script&gt;hello&lt;/script&gt;', '&quot;&gt;&lt;img']) {
    assert.ok(html.includes(marker), marker);
  }
  assert.doesNotMatch(html, /<(?:img|script|b)>?/);
  const dom = new Element();
  dom.innerHTML = html;
  assert.deepEqual(dom.querySelectorAll('.wf-flowchart-layer').map(layer =>
    layer.querySelectorAll('.wf-flowchart-node').map(node => node.dataset.step)),
  [[malicious, 'other'], ['summary'], ['approval', 'verify'], ['broadcast', 'skipped']]);
});

test('插入节点只重接直接下游，保留显式结果绑定，拒绝环并支持不重接', async () => {
  const {graph} = await harness();
  const model = new graph.Model({steps: [
    {id:'root', skill:'arxiv_search'},
    {id:'side', skill:'citation_check'},
    {id:'reader', prompt:'读 ${ steps.root.result }', depends_on:['root','side']},
    {id:'plain', prompt:'请复核', depends_on:['root']},
    {id:'end', type:'human', depends_on:['plain']},
  ]});
  const id = model.insertAfter('root', 'prompt');
  assert.equal(model.spec.steps[1].id, id);
  assert.ok(model.positions.get(id).x > model.positions.get('root').x);
  assert.deepEqual(plain(model.step(id).depends_on), ['root']);
  assert.deepEqual(plain(model.step('reader').depends_on), ['root','side',id]);
  assert.deepEqual(plain(model.step('plain').depends_on), [id]);
  assert.deepEqual(plain(model.step('end').depends_on), ['plain']);
  assert.throws(() => model.connect('end', 'root'), /环/);
  const newLeaf = model.insertAfter('plain', 'skill', false);
  assert.equal(model.step(newLeaf).skill, 'arxiv_search');
  assert.deepEqual(plain(model.step('end').depends_on), ['plain']);
  assert.throws(() => model.insertAfter('missing', 'skill'), /不存在/);
  model.update('root', {...model.step('root'), id:'renamed'});
  assert.equal(model.step('reader').prompt, '读 ${ steps.renamed.result }');
  assert.deepEqual(plain(model.step('reader').depends_on), ['renamed','side',id]);
});

test('极大坐标发生碰撞时仍可插入节点', async () => {
  const {graph} = await harness();
  const position = {x:1e30, y:1e30};
  const model = new graph.Model({
    steps:[{id:'root', prompt:'已存在'}], editor:{layout:{root:position}},
  });
  const id = model.insertAfter('root', 'prompt');
  assert.ok(Math.abs(model.positions.get(id).y - position.y) >= 96);
});

test('真实 Inspector 懒加载插件目录、替换参数并插入所选类型', async () => {
  const h = await harness(url => url.endsWith('/catalog') ? {groups: [{plugins: [
    {name:'custom_academic', label:'<在线插件>', available:true}, {name:'disabled_plugin', available:false},
    {name:'paper_evidence_audit', available:false}, {name:'arxiv_search', available:false},
  ]}]} : null);
  await h.api.openGeneratedDraft(JSON.stringify(spec), spec.name);
  await h.pick('.wf-graph-node-head').emit('click');
  const picker = h.pick('[data-wf-skill-picker]');
  assert.ok(picker.children.some(node => node.value === 'paper_evidence_audit'));
  assert.equal(h.calls.some(call => call.url.endsWith('/catalog')), false);
  await picker.emit('focusin');
  assert.ok(picker.children.some(node => node.value === 'custom_academic' && node.textContent.includes('<在线插件>')));
  assert.equal(picker.children.some(node => node.value === 'disabled_plugin'), false);
  assert.equal(picker.children.some(node => node.value === 'paper_evidence_audit'), false);
  assert.equal(picker.children.some(node => node.value === 'arxiv_search'), false);
  assert.match(picker.children[0].textContent, /当前插件不可用/);
  assert.equal(picker.children[0].disabled, true);
  picker.value = 'metric_freeze';
  await picker.emit('change');
  const inspector = h.pick('.wf-graph-inspector'), property = () => JSON.parse(inspector.querySelector('textarea').value);
  assert.equal(property().skill, 'metric_freeze');
  assert.ok(property().params.primary_metrics);
  assert.equal(property().params.query, undefined);
  inspector.querySelector('[data-wf-insert-type]').value = 'human';
  await inspector.querySelector('[data-wf-insert]').emit('click');
  assert.equal(property().type, 'human');
  assert.deepEqual(property().depends_on, ['search']);
});

test('卡片流程图随真实轮询由等待拍板更新到终态，刷新后保留状态', async () => {
  let release, reachedWaiting;
  const waiting = new Promise(resolve => { reachedWaiting = resolve; });
  const finish = new Promise(resolve => { release = resolve; });
  let polls = 0;
  const h = await harness(async url => {
    if (url.endsWith('/run')) return {status:'accepted', run_id:'tracked'};
    if (url.endsWith('/runs/tracked')) {
      if (++polls === 1) return {status:'running', approval:{state:'waiting', step_id:'approve'},
        steps:[{id:'search', status:'ok', elapsed_ms:1200}, {id:'approve', status:'running'}]};
      reachedWaiting();
      return finish;
    }
  });
  await h.api.refresh();
  await h.pick('.wf-card-head').emit('click');
  assert.match(h.pick('.wf-flowchart-strip').textContent, /🛑 人工拍板/);
  const running = h.api.run(spec.name);
  await waiting;
  assert.equal(h.pick('.is-waiting').dataset.step, 'approve');
  assert.match(h.pick('.is-ok').textContent, /1.2 秒/);
  assert.equal(h.pick('.is-pending').dataset.step, 'review');
  await h.api.refresh();
  assert.equal(h.pick('.is-waiting').dataset.step, 'approve');
  release({status:'ok', steps:spec.steps.map(step => ({id:step.id, status:'ok', elapsed_ms:2200}))});
  await running;
  assert.equal(h.document.querySelectorAll('.is-ok').length, 3);
  assert.equal(h.pick('.is-waiting'), null);
});

test('生成入口发送目标和闸门选择，已校验 YAML 立即进入可视画布', async () => {
  const yaml = JSON.stringify(spec);
  const h = await harness(url => url.endsWith('/ai-generate') ?
    {status:'ok', mode:'deterministic_fallback', yaml, name:spec.name, note:'模型未配置，已打开本地草稿。'} : null);
  assert.ok(h.el('existing-new'));
  await h.document.querySelectorAll('[data-wf-author]')[0].emit('click');
  h.el('wf-author-text').value = '核对先行研究';
  h.el('wf-author-gate').checked = false;
  await h.pick('form').emit('submit');
  assert.deepEqual(h.calls.map(call => [call.url, call.body]), [
    ['/api/workflows/ai-generate', {goal:'核对先行研究', include_human_gate:false}],
    ['/api/workflows/definitions/canvas', {yaml}],
  ]);
  assert.equal(h.el('wf-definition-name').value, spec.name);
  assert.equal(h.el('wf-definition-yaml').value, yaml);
  assert.equal(h.el('wf-definition-yaml').hidden, true);
  assert.equal(h.el('wf-definition-canvas').hidden, false);
  assert.equal(h.document.querySelectorAll('.wf-graph-node').length, 3);
  assert.match(h.el('wf-definition-status').textContent, /模型未配置.*尚未保存/);
  assert.equal(h.el('wf-author-text'), undefined);
});

test('提炼优先使用已加载的已结束运行，可同时提交补充轨迹', async () => {
  const yaml = JSON.stringify(spec);
  const h = await harness(url => {
    if (url.includes('/runs?')) return {status:'ok', total:2, runs:[
      {run_id:'finished', name:'历史指标审计', status:'partial'},
      {run_id:'live', name:'进行中的运行', status:'running'},
    ]};
    if (url.endsWith('/ai-distill')) return {status:'ok', mode:'llm', yaml, name:spec.name};
  });
  await h.api.switchView('history');
  await h.document.querySelectorAll('[data-wf-author]')[1].emit('click');
  const select = h.el('wf-author-run');
  assert.deepEqual(select.children.map(node => node.value), ['', 'finished']);
  select.value = 'finished';
  h.el('wf-author-text').value = '记录对照条件';
  await h.pick('form').emit('submit');
  assert.deepEqual(h.calls.map(call => [call.url, call.body]), [
    ['/api/workflows/runs?limit=50&offset=0', null],
    ['/api/workflows/ai-distill', {source_type:'run', run_id:'finished', trace_text:'记录对照条件', include_human_gate:true}],
    ['/api/workflows/definitions/canvas', {yaml}],
  ]);
  assert.equal(h.el('wf-definition-canvas').hidden, false);
});

test('修改后恢复原目标也会丢弃等待中的 AI 响应', async () => {
  const pending = deferred(), yaml = JSON.stringify(spec);
  const h = await harness(url => url.endsWith('/ai-generate') ? pending.promise : null);
  await h.document.querySelectorAll('[data-wf-author]')[0].emit('click');
  const field = h.el('wf-author-text'), submit = h.el('wf-author-submit');
  field.value = '原目标';
  const submitted = h.pick('form').emit('submit');
  assert.equal(submit.disabled, true);
  field.value = '新目标';
  await field.emit('input');
  field.value = '原目标';
  await field.emit('input');
  pending.resolve({status:'ok', yaml, name:spec.name});
  await submitted;
  assert.equal(h.el('wf-author-text'), field);
  assert.equal(submit.disabled, false);
  assert.match(h.el('wf-author-status').textContent, /请重新提交/);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/workflows/ai-generate']);
  assert.equal(h.el('wf-definition-yaml'), undefined);
});

test('关闭提炼对话框后，旧响应不会关闭新对话框或打开画布', async () => {
  const pending = deferred();
  const h = await harness(url => {
    if (url.includes('/runs?')) return {status:'ok', runs:[]};
    if (url.endsWith('/ai-distill')) return pending.promise;
  });
  const [generate, distill] = h.document.querySelectorAll('[data-wf-author]');
  await distill.emit('click');
  h.el('wf-author-text').value = '任务记录';
  const submitted = h.pick('form').emit('submit');
  await h.el('wf-author-close').emit('click');
  await generate.emit('click');
  h.el('wf-author-text').value = '新对话框的目标';
  pending.resolve({status:'ok', yaml:JSON.stringify(spec), name:spec.name});
  await submitted;
  assert.equal(h.el('wf-author-text').value, '新对话框的目标');
  assert.equal(h.el('wf-definition-yaml'), undefined);
});

test('拒绝覆盖时保留手工 YAML 草稿，确认后才打开生成结果', async () => {
  const confirmations = [];
  let overwrite = false;
  const yaml = JSON.stringify(spec);
  const h = await harness(url => url.endsWith('/ai-generate') ? {status:'ok', yaml, name:spec.name} : null,
    {confirm(message) { confirmations.push(message); return overwrite; }});
  h.api.newDraft();
  const editor = h.el('wf-definition-yaml');
  editor.value = '# 手工编辑的草稿';
  await editor.emit('input');
  const generate = h.document.querySelectorAll('[data-wf-author]')[0];
  async function submit() {
    await generate.emit('click');
    h.el('wf-author-text').value = '生成候选工作流';
    await h.pick('form').emit('submit');
  }
  await submit();
  assert.equal(editor.value, '# 手工编辑的草稿');
  assert.equal(h.el('wf-definition-name').value, 'custom_workflow');
  assert.equal(h.calls.some(call => call.url.endsWith('/canvas')), false);
  overwrite = true;
  await submit();
  assert.equal(editor.value, yaml);
  assert.deepEqual(confirmations, Array(2).fill('当前编辑器有未保存的修改，是否用新生成的工作流覆盖？'));
});

test('已关闭对话框的近期运行响应无法覆盖新对话框的缓存', async () => {
  const requests = [deferred(), deferred()];
  let loaded = 0;
  const h = await harness(url => url.includes('/runs?') ? requests[loaded++].promise : null);
  const distill = h.document.querySelectorAll('[data-wf-author]')[1];
  const older = distill.emit('click');
  await h.el('wf-author-close').emit('click');
  const newer = distill.emit('click');
  const runs = run_id => ({status:'ok', runs:[{run_id, name:run_id, status:'ok'}]});
  requests[1].resolve(runs('new'));
  await newer;
  requests[0].resolve(runs('old'));
  await older;
  assert.deepEqual(h.el('wf-author-run').children.map(node => node.value), ['', 'new']);
  await h.el('wf-author-close').emit('click');
  await distill.emit('click');
  assert.equal(loaded, 2);
  assert.deepEqual(h.el('wf-author-run').children.map(node => node.value), ['', 'new']);
});

test('对话框仍打开时，较旧的列表响应也不能覆盖刚刷新的运行历史', async () => {
  const pending = deferred();
  const runs = run_id => ({status:'ok', total:1, runs:[{run_id, name:run_id, status:'ok'}]});
  let loaded = 0;
  const h = await harness(url => url.includes('/runs?') ? (++loaded === 1 ? pending.promise : runs('new')) : null);
  const distill = h.document.querySelectorAll('[data-wf-author]')[1];
  const dialog = distill.emit('click');
  await h.api.switchView('history');
  pending.resolve(runs('old'));
  await dialog;
  assert.deepEqual(h.el('wf-author-run').children.map(node => node.value), ['', 'new']);
});
