import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const graphSource = readFileSync(new URL('../js/workflow-graph.js', import.meta.url), 'utf8');
const clientSource = readFileSync(new URL('../js/workflow-client.js', import.meta.url), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const specs = {
  name: 'research_review',
  params: {topic: {type:'string', default:'evidence'}},
  steps: [
    {id:'d', type:'human', prompt:'复核证据', depends_on:['b','c']},
    {id:'b', type:'prompt', prompt:'整理证据', depends_on:['a']},
    {id:'c', type:'skill', skill:'citation_check', params:{text:'文献', limit:3}, depends_on:['a']},
    {id:'a', skill:'arxiv_search', params:{query:'${topic}'}},
  ],
};
const chain = {
  steps: ['a', 'b', 'c', 'd', 'e'].map((id, index, ids) => ({
    id, type: 'prompt', prompt: '整理证据', depends_on: index ? [ids[index - 1]] : [],
  })),
};

function harness(fetch = async url => { throw new Error('意外请求 ' + url); }) {
  const document = new Element('document');
  document.body = document.appendChild(new Element('body'));
  document.body.innerHTML = '<aside id="view-workflows"><div class="wf-toolbar"></div><input id="wf-search"><div id="wf-list"></div></aside>';
  document.getElementById = id => walk(document).find(node => node.id === id);
  document.createElement = tag => new Element(tag);
  document.createElementNS = (_, tag) => new Element(tag);
  const window = {};
  const context = ensureUtilInContext(vm.createContext({document, window, console, setTimeout, clearTimeout, fetch}));
  vm.runInContext(graphSource, context);
  return {document, window, loadClient: () => vm.runInContext(clientSource, context)};
}

function canvas(spec = specs, viewportSize) {
  const {document, window} = harness();
  const host = document.body.appendChild(new Element('section'));
  if (viewportSize) {
    const querySelector = host.querySelector.bind(host);
    host.querySelector = selector => {
      const node = querySelector(selector);
      if (selector === '.wf-graph-viewport') node.rect = {left: 0, top: 0, ...viewportSize};
      return node;
    };
  }
  const editor = new window.WorkflowGraph.Editor(host, spec);
  const node = id => host.querySelectorAll('.wf-graph-node').find(card => card.dataset.nodeId === id);
  const {inspector} = editor;
  const field = key => inspector.querySelectorAll('[data-wf-vfield]').find(input => input.dataset.wfVfield === key);
  return {document, host, editor, model:editor.model, inspector, node, field,
    json:() => inspector.querySelector('textarea'),
    select:id => node(id).querySelector('.wf-graph-node-head').emit('click')};
}

async function change(field, value, event = 'change') {
  field.value = value;
  await field.emit(event);
}

test('窄画布以可读缩放显示首个节点和可编辑属性', async () => {
  const {editor, model, node, field, inspector} = canvas(chain, {width: 420, height: 520});
  const {scale, tx, ty} = editor.view;
  const first = model.positions.get('a');
  assert.ok(scale >= 0.72);
  assert.equal(tx + first.x * scale, 28);
  const top = ty + first.y * scale;
  assert.ok(top >= 24 && top + 124 * scale <= 520);
  assert.ok(tx + (first.x + 224) * scale <= 420);
  assert.equal(editor.selected, 'a');
  assert.match(node('a').className, /\bselected\b/);
  assert.equal(field('id').value, 'a');
  assert.ok(inspector.querySelector('[data-wf-add-upstream]'));
  assert.ok(inspector.querySelector('[data-wf-add-downstream]'));
  assert.equal(inspector.querySelector('[data-wf-disconnect-down]').dataset.wfDisconnectDown, 'b');
  await change(field('prompt'), '核对证据', 'input');
  assert.equal(model.step('a').prompt, '核对证据');
});

test('隐藏、过小或无法测量的视口在打开与适应画布时使用安全变换', async () => {
  for (const [width, height] of [[0, 0], [79, 520], [420, 79], [NaN, 520], [420, Infinity]]) {
    const {editor, host} = canvas(chain, {width, height});
    const assertFallback = () => {
      const {scale, tx, ty} = editor.view;
      assert.deepEqual({scale, tx, ty}, {scale: 0.85, tx: 28, ty: 36});
      assert.equal(editor.world.style.transform, 'translate(28px, 36px) scale(0.85)');
      assert.equal(host.querySelector('.wf-graph-scale').textContent, '85%');
    };
    assertFallback();
    editor.view.pan(20, 30);
    await host.querySelectorAll('[data-wf-zoom]').find(button => button.dataset.wfZoom === 'fit').emit('click');
    assertFallback();
  }
});

test('适应画布将窄视口中的五步链完整居中', async () => {
  const {editor, host, model} = canvas(chain, {width: 420, height: 520});
  const initialScale = editor.view.scale;
  await host.querySelectorAll('[data-wf-zoom]').find(button => button.dataset.wfZoom === 'fit').emit('click');
  const {scale, tx, ty} = editor.view;
  assert.ok(scale < initialScale);
  const first = model.positions.get('a'), last = model.positions.get('e');
  assert.ok(Math.abs(tx + first.x * scale - 30) < 1e-9);
  assert.ok(Math.abs(tx + (last.x + 224) * scale - 390) < 1e-9);
  assert.ok(Math.abs(ty + (first.y + 62) * scale - 260) < 1e-9);
});

test('自动排布按精确拓扑深度分层，居中对齐菱形 DAG 并适应视口', async () => {
  const {model, editor, host} = canvas();
  const expected = {a:{x:60,y:135}, b:{x:360,y:60}, c:{x:360,y:210}, d:{x:660,y:135}};
  model.move('a', 212, 405);
  model.move('c', 212, 405);
  assert.deepEqual(plain(Object.fromEntries(model.autoLayout())), expected);
  assert.deepEqual(plain(model.export().editor.layout), expected);
  assert.equal(model.positions.get('c').y - model.positions.get('b').y, 150);
  model.move('d', 4440, 3020);
  editor.view.fit([...model.positions.values()]);
  const previousScale = editor.view.scale;
  await host.querySelector('[data-wf-auto-layout]').emit('click');
  assert.deepEqual(plain(model.export().editor.layout), expected);
  assert.ok(editor.view.scale > previousScale);
});

test('独立组件各占一条纵向区带，拖成相交连线后断线按钮沿曲线错开', async () => {
  const h = canvas({steps:[
    {id:'b2', depends_on:['a2']}, {id:'a1'}, {id:'b1', depends_on:['a1']}, {id:'a2'},
  ]});
  h.editor.anchor = (id, port) => {
    const {x,y} = h.model.positions.get(id);
    return {x:x + (port === 'out' ? 224 : 0), y:y + 62};
  };
  const handlePositions = () => h.host.querySelectorAll('[data-wf-edge-remove]').map(button =>
    ({x:parseFloat(button.style.left), y:parseFloat(button.style.top)}));
  await h.host.querySelector('[data-wf-auto-layout]').emit('click');
  const y = id => h.model.positions.get(id).y;
  assert.equal(y('a1'), y('b1'));
  assert.equal(y('a2'), y('b2'));
  assert.ok(Math.abs(y('a1') - y('a2')) > 124);
  assert.deepEqual(handlePositions().map(point => point.y), [y('a2') + 62, y('a1') + 62]);

  h.model.move('a1', 60, 60);
  h.model.move('b1', 360, 210, false);
  h.model.move('a2', 60, 210, false);
  h.model.move('b2', 360, 60);
  h.editor.redraw();
  const [midpoint, shifted] = handlePositions();
  assert.deepEqual(midpoint, {x:322, y:197});
  // 第二条曲线向下。验证偏移仍在曲线上，且按钮之间至少相隔 24px。
  const t = .38, weight = t*t*(3-2*t);
  assert.ok(Math.abs(shifted.y - (122 + 150*weight)) < 1e-9);
  assert.ok(Math.hypot(shifted.x-midpoint.x, shifted.y-midpoint.y) >= 24);
});

test('批量应用草稿时，后续语法或依赖错误不会提交先前的重命名', async () => {
  const h = canvas();
  const spec = h.model.spec, positions = h.model.positions, version = h.model.version;
  const before = plain(h.model.export());
  await h.select('a');
  h.editor.setPending('a');
  const rename = JSON.stringify({...h.model.step('a'), id:'search'});
  h.json().value = rename;
  await h.select('b');
  const invalidSyntax = '{尚未完成';
  const invalidDependency = JSON.stringify({...h.model.step('b'), depends_on:['absent']});
  const field = h.json();
  for (const [draft, error] of [[invalidSyntax, /高级 JSON 存在语法错误/], [invalidDependency, /依赖须存在/]]) {
    field.value = draft;
    assert.throws(() => h.editor.flushDrafts(), error);
    assert.equal(h.model.spec, spec);
    assert.equal(h.model.positions, positions);
    assert.equal(h.model.version, version);
    assert.deepEqual(plain(h.model.export()), before);
    assert.equal(h.editor.pending, 'a');
    assert.equal(h.editor.selected, 'b');
    assert.equal(h.editor.drafts.get('a'), rename);
    assert.equal(h.editor.drafts.get('b'), draft);
    assert.equal(h.json(), field);
    assert.equal(field.value, draft);
  }
  field.value = JSON.stringify({...h.model.step('b'), prompt:'复核 ${steps.a.result}'});
  h.editor.flushDrafts();
  assert.deepEqual(plain(h.model.step('b').depends_on), ['search']);
  assert.equal(h.model.step('b').prompt, '复核 ${steps.search.result}');
  assert.equal(h.editor.pending, 'search');
  assert.equal(h.editor.drafts.size, 0);
});

test('提示词在输入时同步，变量按光标插入，JSON 草稿保持可编辑且居 DOM 首位', async () => {
  const h = canvas();
  await h.select('b');
  const json = h.json(), prompt = h.field('prompt');
  assert.equal(json, h.inspector.querySelector('[data-wf-json-editor]'));
  assert.equal(json['aria-label'], '节点属性 JSON');
  assert.equal(h.inspector.querySelector('.wf-graph-advanced-json').open, false);
  assert.equal(h.inspector.querySelectorAll('textarea')[1], prompt);
  await change(prompt, '读完证据再总结', 'input');
  assert.equal(h.field('prompt'), prompt, '输入期间保留同一控件和光标');
  assert.equal(JSON.parse(json.value).prompt, '读完证据再总结');
  prompt.selectionStart = prompt.selectionEnd = 2;
  const chip = binding => h.inspector.querySelectorAll('[data-wf-insert-var]').find(button => button.dataset.wfInsertVar === binding);
  await chip('${steps.a.result}').emit('click');
  const withUpstream = '读完${steps.a.result}证据再总结';
  assert.equal(h.model.step('b').prompt, withUpstream);
  prompt.selectionStart = prompt.selectionEnd = prompt.value.length;
  await chip('${topic}').emit('click');
  assert.equal(JSON.parse(json.value).prompt, withUpstream + '${topic}');

  json.value = '{还在编辑';
  await change(prompt, '不会覆盖草稿', 'input');
  assert.equal(json.value, '{还在编辑');
  assert.equal(h.model.step('b').prompt, withUpstream + '${topic}');
  assert.throws(() => h.editor.flushDrafts(), {name:'SyntaxError'});
  json.value = JSON.stringify({...h.model.step('b'), prompt:'从源码应用'});
  await h.inspector.querySelector('[data-wf-graph-action]').emit('click');
  assert.equal(h.field('prompt').value, '从源码应用');
});

test('变量从已校验的 JSON 草稿插入，语法错误和已移除的变量都会拦截', async () => {
  const h = canvas();
  await h.select('b');
  const chip = binding => h.inspector.querySelectorAll('[data-wf-insert-var]').find(button => button.dataset.wfInsertVar === binding);
  const message = () => h.host.querySelector('.wf-graph-message').textContent;
  const upstream = '${steps.a.result}';
  h.json().value = JSON.stringify({...h.model.step('b'), prompt:'来自 JSON 的提示词'});
  await chip(upstream).emit('click');
  assert.equal(h.field('prompt').value, '来自 JSON 的提示词' + upstream);

  const before = plain(h.model.step('b'));
  const invalid = h.json().value = '{尚未完成';
  await chip(upstream).emit('click');
  assert.equal(h.json().value, invalid);
  assert.deepEqual(plain(h.model.step('b')), before);
  assert.match(message(), /节点 b 的高级 JSON 存在语法错误/);

  h.json().value = JSON.stringify({...before, prompt:'改用工作流参数', depends_on:[]});
  await chip(upstream).emit('click');
  assert.equal(h.model.step('b').prompt, '改用工作流参数');
  assert.deepEqual(plain(h.model.step('b').depends_on), []);
  assert.equal(chip(upstream), undefined);
  assert.match(message(), /变量已不可用/);

  h.json().value = JSON.stringify({...h.model.step('b'), prompt:'保留源码的新内容', depends_on:['absent']});
  const invalidGraph = h.json().value;
  await change(h.field('label'), '画布名称', 'input');
  assert.equal(h.json().value, invalidGraph);
  assert.equal(h.model.step('b').label, undefined);
  assert.match(message(), /依赖须存在/);
  h.json().value = JSON.stringify({...h.model.step('b'), prompt:'保留源码的新内容'});
  await change(h.field('label'), '画布名称', 'input');
  assert.equal(h.field('prompt').value, '保留源码的新内容');
  assert.equal(h.field('label').value, '画布名称');
});

test('基础字段、审批超时和代理指令写入实际节点，重命名同时更新下游', async () => {
  const h = canvas();
  await h.select('d');
  await change(h.field('label'), '实验验收', 'input');
  await change(h.field('approval_timeout_seconds'), '65');
  assert.equal(h.model.step('d').label, '实验验收');
  assert.equal(JSON.parse(h.json().value).approval_timeout_seconds, 65);
  await change(h.field('type'), 'agent');
  await change(h.field('agent'), 'reviewer');
  await change(h.field('task'), '检查统计证据');
  const task = h.field('task');
  await h.inspector.querySelector('[data-wf-insert-var]').emit('click');
  assert.equal(task.value, '检查统计证据${steps.b.result}');
  assert.equal(h.model.step('d').agent, 'reviewer');
  assert.equal(h.model.step('d').approval_timeout_seconds, undefined);
  await h.select('b');
  await change(h.field('id'), 'summary');
  assert.deepEqual(plain(h.model.step('d').depends_on), ['summary','c']);
  assert.equal(h.model.step('d').task, '检查统计证据${steps.summary.result}');
  assert.equal(h.node('summary').querySelector('.wf-graph-node-flow').textContent, '入 1 · 出 1');
});

test('上游和下游列表筛掉环路，自带断开按钮，也可以在画布中断线', async () => {
  const h = canvas();
  await h.select('b');
  const find = selector => h.inspector.querySelector(selector);
  const upstream = () => find('[data-wf-add-upstream]'), downstream = () => find('[data-wf-add-downstream]');
  assert.deepEqual(upstream().children.map(option => option.value), ['', 'c']);
  assert.deepEqual(downstream().children.map(option => option.value), ['', 'c']);
  await change(upstream(), 'c');
  assert.deepEqual(plain(h.model.step('b').depends_on), ['a','c']);
  await h.inspector.querySelectorAll('[data-wf-disconnect]').find(button => button.dataset.wfDisconnect === 'c').emit('click');
  assert.deepEqual(JSON.parse(h.json().value).depends_on, ['a']);
  await change(downstream(), 'c');
  assert.deepEqual(plain(h.model.step('c').depends_on), ['a','b']);
  await change(upstream(), 'd');
  assert.match(h.host.querySelector('.wf-graph-message').textContent, /环/);
  assert.deepEqual(plain(h.model.step('b').depends_on), ['a']);
  await h.inspector.querySelectorAll('[data-wf-disconnect-down]').find(button => button.dataset.wfDisconnectDown === 'c').emit('click');
  assert.deepEqual(plain(h.model.step('c').depends_on), ['a']);
  const handle = h.host.querySelectorAll('[data-wf-edge-remove]').find(button => button.dataset.wfEdgeRemove === 'b->d');
  assert.equal(handle.title, '点击断开连线 b → d');
  await handle.emit('click');
  assert.deepEqual(plain(h.model.step('d').depends_on), ['c']);
});

test('断线同时检查目标和传递下游的引用，保留备用依赖路径时允许断线', async () => {
  const h = canvas({steps:[
    {id:'root'}, {id:'a', depends_on:['root']}, {id:'b', depends_on:['a']},
    {id:'c', type:'prompt', prompt:'${steps.a.result}', depends_on:['b']},
  ]});
  const disconnect = () => h.host.querySelectorAll('[data-wf-edge-remove]')
    .find(button => button.dataset.wfEdgeRemove === 'a->b').emit('click');
  const message = () => h.host.querySelector('.wf-graph-message').textContent;
  const refused = (node, step) => `无法断开 a → b：下游节点 ${node} 仍引用了 \${steps.${step}.*}，请先修改引用或保留其他依赖路径`;
  await disconnect();
  assert.equal(message(), refused('c', 'a'));
  assert.deepEqual(plain(h.model.step('b').depends_on), ['a']);

  await h.select('c');
  await change(h.field('prompt'), '${steps.root.result}', 'input');
  await disconnect();
  assert.equal(message(), refused('c', 'root'));
  assert.deepEqual(plain(h.model.step('b').depends_on), ['a']);
  h.editor.connect('root', 'c');
  await h.select('b');
  const baseline = h.json().value;
  h.json().value = JSON.stringify({...h.model.step('b'), prompt:'${steps.root.result}'});
  await disconnect();
  assert.equal(message(), refused('b', 'root'));
  h.json().value = baseline;
  await disconnect();
  assert.deepEqual(plain(h.model.step('b').depends_on), []);
  assert.deepEqual(plain(h.model.step('c').depends_on), ['b','root']);
});

test('目标节点当前或已缓存的 JSON 草稿有语法错误时，断线会保留连线和草稿', async () => {
  const h = canvas();
  const disconnect = () => h.host.querySelectorAll('[data-wf-edge-remove]')
    .find(button => button.dataset.wfEdgeRemove === 'b->d').emit('click');
  const original = h.model.version;
  await h.select('d');
  const draft = h.json().value.slice(0, -1);
  h.json().value = draft;
  await disconnect();
  assert.equal(h.json().value, draft);
  assert.equal(h.model.version, original);
  const error = '节点 d 的高级 JSON 存在语法错误，请先修复后再断开连线';
  assert.equal(h.host.querySelector('.wf-graph-message').textContent, error);

  await h.select('a');
  await disconnect();
  assert.equal(h.editor.drafts.get('d'), draft);
  assert.deepEqual(plain(h.model.step('d').depends_on), ['b','c']);
  assert.equal(h.host.querySelector('.wf-graph-message').textContent, error);

  await h.select('d');
  h.json().value = draft + '}';
  await disconnect();
  h.editor.flushDrafts();
  assert.deepEqual(plain(h.model.step('d').depends_on), ['c']);
  assert.deepEqual(JSON.parse(h.json().value).depends_on, ['c']);
});

test('技能参数支持直接改值、绑定两种输入和新增有类型的参数', async () => {
  const h = canvas();
  await h.select('c');
  const find = (selector, key, attribute) => h.inspector.querySelectorAll(selector).find(input => input.dataset[attribute] === key);
  const input = key => find('[data-wf-param-key]', key, 'wfParamKey');
  const binding = key => find('[data-wf-param-binding]', key, 'wfParamBinding');
  await change(input('limit'), '9');
  assert.equal(h.model.step('c').params.limit, 9);
  assert.deepEqual(binding('text').children.map(option => option.value), ['', '${steps.a.result}', '${topic}']);
  await change(binding('text'), '${steps.a.result}');
  assert.equal(input('text').value, '${steps.a.result}');
  assert.equal(JSON.parse(h.json().value).params.text, '${steps.a.result}');
  await change(binding('text'), '${topic}');
  assert.equal(h.model.step('c').params.text, '${topic}');
  h.inspector.querySelector('[data-wf-param-name]').value = 'enabled';
  h.inspector.querySelector('[data-wf-param-value]').value = 'false';
  await h.inspector.querySelector('[data-wf-param-add]').emit('click');
  assert.equal(JSON.parse(h.json().value).params.enabled, false);
  await find('[data-wf-param-remove]', 'enabled', 'wfParamRemove').emit('click');
  assert.equal(h.model.step('c').params.enabled, undefined);
});

test('参数在输入时同步，提交保持原端口、SVG 路径与断线按钮可点', async () => {
  const h = canvas();
  await h.select('c');
  const input = h.inspector.querySelectorAll('[data-wf-param-key]').find(field => field.dataset.wfParamKey === 'limit');
  const port = h.node('c').querySelector('.out');
  const path = h.editor.svg.querySelector('.dependency');
  const edge = () => h.host.querySelectorAll('[data-wf-edge-remove]').find(button => button.dataset.wfEdgeRemove === 'a->c');
  const handle = edge();
  await change(input, '1e', 'input');
  await change(input, '1e2', 'input');
  assert.equal(h.model.step('c').params.limit, 100);
  assert.equal(JSON.parse(h.json().value).params.limit, 100);
  await input.emit('change');
  assert.match(h.node('c').querySelector('.wf-graph-node-body').textContent, /limit=100/);
  assert.equal(h.node('c').querySelector('.out'), port);
  assert.equal(h.editor.svg.querySelector('.dependency'), path);
  assert.equal(edge(), handle);
  await port.emit('click');
  assert.equal(h.editor.pending, 'c');
  await handle.emit('click');
  assert.deepEqual(plain(h.model.step('c').depends_on), []);
});

test('卡片预览可拖动，轻点只选中，端口拖出预览并只高亮有效目标', async () => {
  const h = canvas();
  const point = (x, y) => ({clientX:x, clientY:y, pointerId:1, altKey:true});
  const original = plain(h.model.positions.get('b'));
  const body = h.node('b').querySelector('.wf-graph-node-body');
  await body.emit('pointerdown', point(100, 100));
  await h.editor.vp.emit('pointermove', point(102, 101));
  await h.editor.vp.emit('pointerup', point(102, 101));
  assert.equal(h.editor.selected, 'b');
  assert.deepEqual(plain(h.model.positions.get('b')), original);
  await body.emit('pointerdown', point(100, 100));
  await h.editor.vp.emit('pointermove', point(130, 120));
  await h.editor.vp.emit('pointerup', point(130, 120));
  assert.ok(Math.abs(h.model.positions.get('b').x - original.x - 30/h.editor.view.scale) < 1e-9);

  await h.node('b').querySelector('.out').emit('pointerdown', point(100, 100));
  assert.match(h.node('c').querySelector('.in').className, /is-target/);
  assert.doesNotMatch(h.node('a').querySelector('.in').className, /is-target/);
  assert.doesNotMatch(h.node('d').querySelector('.in').className, /is-target/);
  await h.editor.vp.emit('pointermove', point(180, 120));
  assert.ok(h.host.querySelector('.preview'));
  h.document.elementFromPoint = () => h.node('c').querySelector('.in');
  await h.editor.vp.emit('pointerup', point(180, 120));
  assert.deepEqual(plain(h.model.step('c').depends_on), ['a','b']);
  assert.equal(h.host.querySelector('.preview'), null);
});

async function client(respond = () => undefined) {
  const templates = [
    {name:'research_review', source:'custom', editable:true, params:[], steps:specs.steps},
    {name:'preregister_experiment_gate', source:'builtin', editable:false, params:[], steps:specs.steps},
    {name:'standard', source:'builtin', params:[], steps:specs.steps},
  ];
  const def = '/api/workflows/definitions/';
  const calls = [];
  const starts = name => 'name: ' + name + '\n';
  const ok = data => ({ok:true, json:async () => data});
  let rejectSave = false;
  const {document, window, loadClient} = harness(async (url, options = {}) => {
    const method = options.method || 'GET', body = options.body ? JSON.parse(options.body) : null;
    calls.push({url, method, body});
    const override = await respond({url, method, body});
    if (override) return override;
    if (url === '/api/workflows') return ok({templates});
    if (url === def + 'canvas') {
      const name = body.yaml.startsWith('{') ? JSON.parse(body.yaml).name : body.yaml.match(/^name: (.+)$/m)[1];
      return ok({spec:body.spec || {...specs, name}, yaml:body.spec ? JSON.stringify(body.spec) : body.yaml});
    }
    const name = url.slice(def.length);
    if (url.startsWith(def) && method === 'GET') {
      return ok({definition:{editable:name === specs.name, revision:'original', yaml:starts(name) + 'steps: []\n'}});
    }
    if (url.startsWith(def) && method === 'PUT') {
      return rejectSave ? {ok:false, status:409, json:async () => ({detail:'已存在同名定义'})}
        : ok({definition:{name, revision:'saved'}});
    }
    throw new Error('意外请求 ' + url);
  });
  loadClient();
  await document.emit('DOMContentLoaded');
  return {api:window.WorkflowClient, calls, document, window, def, failSaving() { rejectSave = true; },
    field:id => document.getElementById('wf-definition-' + id)};
}

test('工作流入口直接落在画布，内置卡片复制，工具栏从科研起始稿打开', async () => {
  const h = await client();
  await h.api.refresh();
  const cards = h.document.querySelectorAll('.wf-card');
  assert.equal(cards.length, 3);
  for (const card of cards) {
    const button = card.querySelector('[data-wf-open-canvas]');
    assert.equal(button.textContent, '🎨 画布编排');
    assert.equal(button.dataset.wfOpenCanvas, card.dataset.name);
  }
  assert.equal(await h.api.openInCanvas(specs.name), true);
  assert.equal(h.field('canvas').hidden, false);
  assert.equal(h.field('yaml').hidden, true);
  assert.equal(h.field('name').value, specs.name);
  const builtin = cards.find(card => card.dataset.name === 'preregister_experiment_gate');
  await builtin.querySelector('[data-wf-open-canvas]').emit('click');
  assert.equal(h.field('name').value, 'preregister_experiment_gate_copy');
  assert.match(h.calls.at(-1).body.yaml, /^name: preregister_experiment_gate_copy/);
  assert.equal(h.field('canvas').hidden, false);
  assert.doesNotMatch(builtin.className, /expanded/);
  const toolbar = h.document.querySelector('[data-wf-new-canvas]');
  assert.equal(toolbar.textContent, '🎨 打开交互画布');
  await toolbar.emit('click');
  assert.equal(h.field('canvas').hidden, false);
  assert.equal(h.field('yaml').hidden, true);
  assert.match(h.calls.at(-1).body.yaml, /skill: arxiv_search[\s\S]*\$\{steps.search.result\}/);
});

test('从 YAML 和画布打开定义共用一次丢弃确认，干净编辑器直接打开', async () => {
  const h = await client();
  const confirmations = [];
  let discard = false;
  h.window.confirm = message => { confirmations.push(message); return discard; };
  h.api.newDraft();
  const name = h.field('name'), originalName = name.value;
  await change(name, 'temporary_name', 'input');
  await change(name, originalName, 'input');
  assert.equal(await h.api.openInCanvas(specs.name), true);
  assert.equal(confirmations.length, 0);

  const canvas = h.field('canvas');
  await canvas.querySelector('.wf-graph-node-head').emit('click');
  const draft = canvas.querySelector('textarea');
  draft.value = '{未完成的高级 JSON';
  const requests = h.calls.length;
  assert.equal(await h.api.openDefinition('standard', true), false);
  assert.equal(h.calls.length, requests);
  assert.equal(canvas.querySelector('textarea'), draft);
  assert.equal(draft.value, '{未完成的高级 JSON');

  discard = true;
  assert.equal(await h.api.openInCanvas('standard', true), true);
  assert.equal(h.field('name').value, 'standard_copy');
  assert.deepEqual(confirmations, Array(2).fill('当前编辑器有未保存的修改，是否打开另一个工作流？'));
});

test('保存并去运行沿用修订版本，刷新并展开卡片，失败仍停在画布', async () => {
  const h = await client();
  await h.api.openInCanvas(specs.name);
  h.failSaving();
  await h.field('save-run').emit('click');
  assert.equal(h.field('panel').hidden, false);
  assert.match(h.field('status').textContent, /未保存.*已存在同名定义/);
  assert.equal(h.field('save-run').disabled, false);

  const success = await client();
  await success.api.openInCanvas(specs.name);
  const scrolls = [];
  const scroll = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = function () { scrolls.push(this.dataset.name); };
  try {
    await success.field('save-run').emit('click');
  } finally {
    Element.prototype.scrollIntoView = scroll;
  }
  assert.equal(success.field('panel').hidden, true);
  assert.deepEqual(scrolls, [specs.name]);
  const saved = success.document.querySelector('.wf-card.expanded');
  assert.equal(saved.dataset.name, specs.name);
  assert.ok(saved.querySelector('.wf-execute-btn'));
  const requests = success.calls.slice(-3);
  assert.deepEqual(requests.map(call => [call.url, call.method]), [
    [success.def + 'canvas', 'POST'], [success.def + specs.name, 'PUT'], ['/api/workflows', 'GET'],
  ]);
  assert.equal(requests[1].body.revision, 'original');
  assert.ok(success.calls.every(call => !call.url.endsWith('/run')));
});

test('保存并去运行在转换、PUT、刷新和打开卡片期间持续锁定属性面板', async () => {
  function checkpoint() {
    let reached, release;
    const entered = new Promise(resolve => { reached = resolve; });
    const gate = new Promise(resolve => { release = resolve; });
    return {entered, release, wait() { reached(); return gate; }};
  }
  const converting = checkpoint(), saving = checkpoint(), refreshing = checkpoint();
  const h = await client(async ({url, method, body}) => {
    if (url.endsWith('/canvas') && body.spec) await converting.wait();
    if (method === 'PUT') await saving.wait();
    if (url === '/api/workflows') await refreshing.wait();
  });
  await h.api.openInCanvas(specs.name);
  const canvas = h.field('canvas');
  await canvas.querySelectorAll('.wf-graph-node').find(node => node.dataset.nodeId === 'a').querySelector('.wf-graph-node-head').emit('click');
  const inspector = canvas.querySelector('.wf-graph-inspector');
  await change(inspector.querySelector('[data-wf-param-key]'), '刚输入的查询', 'input');
  const json = inspector.querySelector('textarea');
  json.value = JSON.stringify({...JSON.parse(json.value), label:'手工 JSON 名称'});
  const assertLocked = () => {
    assert.equal(canvas.inert, true);
    assert.ok(inspector.querySelectorAll('input,select,textarea,button').every(field => field.disabled));
    assert.equal(h.field('save-run').disabled, true);
  };
  const scroll = Element.prototype.scrollIntoView;
  let opened = false;
  Element.prototype.scrollIntoView = function () { assertLocked(); opened = true; };
  try {
    const run = h.field('save-run').emit('click');
    for (const phase of [converting, saving, refreshing]) {
      await phase.entered;
      assertLocked();
      assert.equal(h.field('panel').hidden, false);
      phase.release();
    }
    await run;
  } finally {
    Element.prototype.scrollIntoView = scroll;
    converting.release(); saving.release(); refreshing.release();
  }
  const saved = JSON.parse(h.calls.find(call => call.method === 'PUT').body.yaml).steps.find(step => step.id === 'a');
  assert.equal(saved.params.query, '刚输入的查询');
  assert.equal(saved.label, '手工 JSON 名称');
  assert.equal(opened, true);
  assert.equal(canvas.inert, false);
  assert.equal(inspector.querySelector('[data-wf-param-key]').disabled, false);
  assert.equal(inspector.querySelector('[data-wf-add-upstream]').disabled, true);
});

test('保存成功但刷新失败或列表缺少目标卡片时，保留画布和可重试提示', async t => {
  const failures = {
    '网络失败': () => { throw new Error('网络不可用'); },
    'HTTP 失败': () => ({ok:false, status:503, json:async () => ({templates:[{name:specs.name}]})}),
    '缺少目标卡片': () => ({ok:true, json:async () => ({templates:[]})}),
  };
  for (const [failure, respond] of Object.entries(failures)) await t.test(failure, async () => {
    const h = await client(({url}) => url === '/api/workflows' ? respond() : undefined);
    await h.api.openInCanvas(specs.name);
    const canvas = h.field('canvas');
    await canvas.querySelector('.wf-graph-node-head').emit('click');
    await h.field('save-run').emit('click');
    assert.equal(h.calls.filter(call => call.method === 'PUT').length, 1);
    assert.equal(h.field('panel').hidden, false);
    assert.equal(canvas.hidden, false);
    assert.equal(h.field('status').textContent, '工作流已保存，但刷新列表失败，可重试打开卡片');
    assert.equal(h.field('save-run').disabled, false);
    assert.equal(canvas.querySelector('textarea').disabled, false);
  });
});
