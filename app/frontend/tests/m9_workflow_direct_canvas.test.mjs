import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const graphSource = readFileSync(new URL('../js/workflow-graph.js', import.meta.url), 'utf8');
const clientSource = readFileSync(new URL('../js/workflow-client.js', import.meta.url), 'utf8');
const definitions = '/api/workflows/definitions/';
const preregister = 'preregister_experiment_gate';
const scoop = 'scoop_and_abc_design';
const custom = 'my_review';
const builtin = 'paper_deep_read';
const steps = [{id:'search', skill:'arxiv_search'}, {id:'review', type:'prompt', prompt:'核对证据', depends_on:['search']}];
const templates = [builtin, custom, scoop, preregister, 'metric_freeze_and_human_eval', 'workspace_handoff_pack'].map(name => ({
  name, source:name === custom ? 'custom' : 'builtin', editable:name === custom, steps,
  params:[{name:'arxiv_id', type:'string', default:'1706.03762'}],
}));
const response = (data, status = 200) => ({ok:status < 400, status, json:async () => data});
Element.prototype.dispatchEvent = function (event) { void this.emit(event.type); };

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

async function harness({withGraph = true, respond, confirm, timers = {setTimeout, clearTimeout}} = {}) {
  const document = new Element('document');
  document.body = document.appendChild(new Element('body'));
  document.body.innerHTML = '<aside id="view-workflows"><div class="wf-toolbar"><input id="wf-search"></div><div id="wf-list"></div></aside>';
  const el = document.getElementById = id => walk(document).find(node => node.id === id);
  document.createElement = tag => new Element(tag);
  document.createElementNS = (_, tag) => new Element(tag);
  const activity = new Element(), window = {confirm, addEventListener:(type, handler) => activity.addEventListener(type, handler)};
  const calls = [];
  const context = ensureUtilInContext(vm.createContext({
    window, document, console, Event, AbortController, ...timers,
    async fetch(url, options = {}) {
      const method = options.method || 'GET', body = options.body ? JSON.parse(options.body) : null;
      calls.push({url, method, body, signal:options.signal});
      const override = await respond?.(url, method, body);
      if (override) return override;
      if (url === '/api/workflows') return response({templates});
      if (url === definitions + 'canvas') {
        const name = body.yaml.match(/^name: (.+)$/m)[1];
        return response({spec:{name, steps}, yaml:body.spec ? JSON.stringify(body.spec) : body.yaml});
      }
      if (url.startsWith(definitions)) {
        const name = url.slice(definitions.length);
        if (method === 'PUT') return response({definition:{name, revision:'saved'}});
        return response({definition:{editable:name === custom, revision:'original', yaml:'name: ' + name + '\nsteps: []\n'}});
      }
      if (url.startsWith('/api/workflows/runs?')) return response({status:'ok', runs:[], names:[], total:0});
      if (url === '/api/workflows/runs/saved') return response({name:custom, status:'ok', steps:[]});
      throw new Error('意外请求 ' + url);
    },
  }));
  if (withGraph) vm.runInContext(graphSource, context);
  vm.runInContext(clientSource, context);
  await document.emit('DOMContentLoaded');
  const api = window.WorkflowClient;
  const field = name => el('wf-definition-' + name);
  const tab = view => document.querySelectorAll('[data-wf-view]').find(button => button.dataset.wfView === view);
  return {api, el, field, tab, calls, activity, document,
    card:name => el('wf-list').querySelector(`.wf-card[data-name="${name}"]`),
    active:() => document.querySelector('.active')?.dataset.wfView,
    select:() => el('wf-canvas-template-select'),
  };
}

test('进入研究执行直接显示内联画布，优先打开预注册范式', async () => {
  const h = await harness();
  await h.api.refresh();
  assert.equal(h.active(), 'canvas');
  assert.deepEqual(['canvas', 'templates', 'history'].map(view => h.tab(view).textContent),
    ['🎨 交互画布', '📋 模板与运行', '📜 运行历史']);
  assert.equal(h.field('panel').parentNode, h.el('view-workflows'));
  assert.equal(h.field('panel').hidden, false);
  assert.equal(h.field('canvas').hidden, false);
  assert.equal(h.field('yaml').hidden, true);
  assert.equal(h.el('wf-template-content').hidden, true);
  assert.equal(h.field('name').value, preregister + '_copy');
  assert.equal(h.select().value, preregister);
  assert.ok(h.field('canvas').querySelector('.wf-graph-viewport'));
  assert.equal(h.field('canvas').querySelectorAll('.wf-graph-node').length, 2);
  assert.deepEqual(h.el('wf-canvas-switcher').querySelectorAll('[data-wf-author]').map(button => button.textContent),
    ['✨ AI 生成工作流', '🧪 从任务提炼工作流']);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/workflows', definitions + preregister, definitions + 'canvas']);
});

test('默认定义读取缓慢时可立即进入模板并打开另一张画布', async () => {
  const started = deferred(), late = deferred();
  const h = await harness({respond:url => {
    if (url !== definitions + preregister) return;
    started.resolve();
    return late.promise;
  }});
  const startup = h.api.refresh();
  await started.promise;
  const startupRequest = h.calls.at(-1);
  assert.equal(h.field('save').disabled, true);

  const templatesView = h.tab('templates').emit('click');
  assert.equal(h.active(), 'templates');
  assert.equal(startupRequest.signal.aborted, true);
  assert.equal(h.field('save').disabled, false);
  await h.card(custom).querySelector('[data-wf-open-canvas]').emit('click');
  await templatesView;
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('name').value, custom);

  late.resolve(response({definition:{yaml:`name: ${preregister}\nsteps: []\n`}}));
  await startup;
  assert.equal(h.field('yaml').value, `name: ${custom}\nsteps: []\n`);
  assert.equal(h.field('save').disabled, false);
  assert.deepEqual(h.calls.filter(call => call.url === definitions + 'canvas').map(call => call.body.yaml),
    [`name: ${custom}\nsteps: []\n`]);
  assert.equal(h.calls.filter(call => call.url === '/api/workflows').length, 1);
});

test('进入运行历史会取消启动列表，迟到的列表响应不会重开画布', async () => {
  const started = deferred(), late = deferred();
  const h = await harness({respond:url => {
    if (url !== '/api/workflows') return;
    started.resolve();
    return late.promise;
  }});
  const startup = h.api.refresh();
  await started.promise;
  await h.tab('history').emit('click');
  assert.equal(h.calls[0].signal.aborted, true);
  late.resolve(response({templates}));
  await startup;
  assert.equal(h.active(), 'history');
  assert.ok(h.el('wf-history-detail'));
  assert.equal(h.field('panel'), undefined);
  assert.ok(!h.calls.some(call => call.url.startsWith(definitions)));
});

test('启动转换期间仍可从下拉打开另一张画布，旧请求清理不会解除新请求的锁', async () => {
  const started = deferred(), late = deferred(), switching = deferred(), replacement = deferred();
  const customYaml = `name: ${custom}\nsteps: []\n`;
  const h = await harness({respond:(url, _method, body) => {
    if (url !== definitions + 'canvas') return;
    if (body.yaml.startsWith(`name: ${preregister}_copy\n`)) {
      started.resolve();
      return late.promise;
    }
    if (body.yaml === customYaml) {
      switching.resolve();
      return replacement.promise;
    }
  }});
  const startup = h.api.refresh();
  await started.promise;
  const startupRequest = h.calls.at(-1);
  assert.equal(h.el('wf-canvas-switcher').hidden, false);
  assert.equal(h.select().disabled, false);
  h.select().value = custom;
  const opening = h.select().emit('change');
  await switching.promise;
  assert.equal(startupRequest.signal.aborted, true);
  late.resolve(response({spec:{name:preregister + '_copy', steps}}));
  await startup;
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('save').disabled, true);
  assert.equal(h.select().disabled, true);
  replacement.resolve(response({spec:{name:custom, steps}}));
  await opening;
  assert.equal(h.field('name').value, custom);
  assert.equal(h.field('yaml').value, customYaml);
  assert.equal(h.field('save').disabled, false);
  assert.equal(h.select().value, custom);
});

test('下拉切换分类与工作流，拒绝或读失败时保留未保存的节点草稿', async () => {
  const confirmations = [];
  let discard = false, conversionFails = false;
  const h = await harness({
    confirm(message) { confirmations.push(message); return discard; },
    respond:url => conversionFails && url === definitions + 'canvas' ? response({detail:'暂不可读'}, 503) : undefined,
  });
  await h.api.refresh();
  assert.deepEqual(h.select().querySelectorAll('optgroup').map(group => [group.label, group.children.map(option => option.value)]), [
    ['🧭 个人科研范式', [scoop, preregister, 'metric_freeze_and_human_eval', 'workspace_handoff_pack']],
    ['👤 我的自定义工作流', [custom]],
    ['📚 其他内置模板', [builtin]],
  ]);
  await h.field('canvas').querySelector('.wf-graph-node-head').emit('click');
  const draft = h.field('canvas').querySelector('textarea');
  draft.value = '{尚未写完';
  const choose = async name => { h.select().value = name; await h.select().emit('change'); };
  const requestCount = h.calls.length;
  await choose(custom);
  assert.equal(h.calls.length, requestCount);
  assert.equal(h.select().value, preregister);
  assert.equal(h.field('canvas').querySelector('textarea'), draft);

  discard = true;
  conversionFails = true;
  await choose(custom);
  assert.equal(h.select().value, preregister);
  assert.equal(h.select().disabled, false);
  assert.equal(h.field('canvas').querySelector('textarea'), draft);
  assert.equal(draft.value, '{尚未写完');
  assert.match(h.field('status').textContent, /画布未打开.*暂不可读/);

  conversionFails = false;
  await choose(custom);
  assert.equal(h.active(), 'canvas');
  assert.equal(h.select().value, custom);
  assert.equal(h.field('name').value, custom);
  assert.equal(h.field('canvas').hidden, false);
  assert.equal(confirmations.length, 3);
  await choose('');
  assert.equal(h.field('name').value, 'research_workflow');
  assert.match(h.calls.at(-1).body.yaml, /skill: arxiv_search[\s\S]*\$\{steps.search.result\}/);
});

test('下拉切换遇到网络、404 或转换失败时保留工作流名称、YAML 和原画布', async () => {
  let failAt;
  const h = await harness({respond:(url, _method, body) => {
    if (url === definitions + custom) {
      if (failAt === 'network') throw new Error('网络不可用');
      if (failAt === 'missing') return response({detail:'模板不存在'}, 404);
    }
    if (failAt === 'conversion' && url === definitions + 'canvas' && body.yaml.startsWith(`name: ${custom}\n`))
      return response({detail:'暂时无法转换'}, 503);
  }});
  await h.api.refresh();
  const canvas = h.field('canvas'), name = h.field('name').value, yaml = h.field('yaml').value;
  const viewport = canvas.querySelector('.wf-graph-viewport');
  for (const [stage, reason] of [['network', '网络不可用'], ['missing', '模板不存在'], ['conversion', '暂时无法转换']]) {
    failAt = stage;
    h.select().value = custom;
    await h.select().emit('change');
    assert.equal(h.select().value, preregister);
    assert.equal(h.select().disabled, false);
    assert.equal(h.field('name').value, name);
    assert.equal(h.field('yaml').value, yaml);
    assert.equal(canvas.querySelector('.wf-graph-viewport'), viewport);
    assert.equal(canvas.hidden, false);
    assert.equal(canvas.inert, false);
    assert.equal(h.field('status').textContent, '画布未打开：' + reason);
  }
});

test('生成草稿无法转换时保留原文，仍可编辑并保存生成的 YAML', async () => {
  const name = 'generated_review';
  const yaml = `# 保留生成时的注释\nname: ${name}\nsteps: [{id: review, type: prompt, prompt: 核对证据}]\n`;
  const h = await harness({respond:(url, _method, body) => {
    if (url === '/api/workflows/ai-generate') return response({status:'ok', name, yaml});
    if (url === definitions + 'canvas' && body.yaml === yaml) return response({detail:'转换服务不可用'}, 503);
  }});
  await h.api.refresh();
  await h.el('wf-canvas-switcher').querySelector('[data-wf-author]').emit('click');
  h.el('wf-author-text').value = '生成文献复核流程';
  await h.document.querySelector('form').emit('submit');
  assert.equal(h.el('wf-author-text'), undefined);
  assert.equal(h.field('panel').hidden, false);
  assert.equal(h.field('canvas').hidden, true);
  assert.equal(h.field('yaml').hidden, false);
  assert.equal(h.field('yaml').disabled, false);
  assert.equal(h.field('yaml').value, yaml);
  assert.equal(h.field('name').value, name);
  assert.equal(h.field('status').textContent, '画布转换失败，已保留生成的 YAML 源码以便检查与保存');
  await h.api.refresh();
  assert.equal(h.field('panel').hidden, false);
  assert.equal(h.field('yaml').value, yaml);
  const edited = yaml.replace('核对证据', '复核证据');
  h.field('yaml').value = edited;
  await h.field('save').emit('click');
  assert.equal(h.calls.find(call => call.method === 'PUT').url, definitions + name);
  assert.equal(h.calls.find(call => call.method === 'PUT').body.yaml, edited);
});

test('标签往返保留同一张画布，卡片编排和参数预填打开各自视图', async () => {
  const h = await harness({confirm:() => true});
  await h.api.refresh();
  const canvas = h.field('canvas');
  await canvas.querySelector('[data-wf-add]').emit('click');
  const nodes = canvas.querySelectorAll('.wf-graph-node');

  await h.tab('templates').emit('click');
  assert.equal(h.active(), 'templates');
  assert.equal(h.field('panel').hidden, true);
  assert.equal(h.el('wf-template-content').hidden, false);
  assert.ok(h.card(custom));
  await h.tab('canvas').emit('click');
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('panel').hidden, false);
  assert.equal(nodes.length, 3);
  assert.deepEqual(canvas.querySelectorAll('.wf-graph-node'), nodes);
  assert.equal(h.calls.filter(call => call.url === definitions + 'canvas').length, 1);

  await h.api.switchView('templates');
  await h.card(custom).querySelector('[data-wf-open-canvas]').emit('click');
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('name').value, custom);
  assert.equal(h.el('wf-template-content').hidden, true);

  assert.equal(await h.api.openWithParams(builtin, {arxiv_id:'0704.0001'}), true);
  assert.equal(h.active(), 'templates');
  assert.equal(h.field('panel').hidden, true);
  assert.match(h.card(builtin).className, /expanded/);
  assert.equal(h.card(builtin).querySelector('.wf-param-input').value, '0704.0001');
});

test('关闭编辑后直接展示模板，再次从应用导航进入时恢复草稿', async () => {
  const h = await harness();
  await h.api.refresh();
  await h.field('canvas').querySelector('.wf-graph-node-head').emit('click');
  const draft = h.field('canvas').querySelector('textarea');
  draft.value = '{未完成';
  await h.field('close').emit('click');
  assert.equal(h.active(), 'templates');
  assert.equal(h.field('panel').hidden, true);
  assert.equal(h.el('wf-template-content').hidden, false);
  assert.ok(h.card(preregister));

  await h.activity.emit('activity-changed', {detail:{name:'home'}});
  await h.activity.emit('activity-changed', {detail:{name:'workflows'}});
  await h.api.refresh();
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('canvas').querySelector('textarea'), draft);
  assert.equal(draft.value, '{未完成');
});

test('保存并去运行展开模板，打开运行和查看运行均直接进入历史', async () => {
  const h = await harness();
  await h.api.refresh();
  await h.api.openInCanvas(custom);
  await h.field('save-run').emit('click');
  assert.equal(h.active(), 'templates');
  assert.equal(h.field('panel').hidden, true);
  assert.equal(h.el('wf-template-content').hidden, false);
  assert.ok(h.card(custom).querySelector('.wf-execute-btn'));
  assert.equal(h.calls.find(call => call.method === 'PUT').body.revision, 'original');
  assert.ok(h.calls.every(call => !call.url.endsWith('/run')));

  for (const open of [h.api.openRun, h.api.viewRun]) {
    await h.api.switchView('canvas');
    await open('saved');
    assert.equal(h.active(), 'history');
    assert.equal(h.field('panel').hidden, true);
    assert.match(h.el('wf-history-detail').textContent, /my_review.*执行完成/);
  }
});

test('模板读取失败、缺少模板列表或缺少图模块时仍能使用工作流面板', async t => {
  await t.test('默认定义读取失败，使用科研起始画布', async () => {
    const h = await harness({respond:url => url === definitions + preregister ? response({}, 404) : undefined});
    await h.api.refresh();
    assert.equal(h.active(), 'canvas');
    assert.equal(h.field('name').value, 'research_workflow');
    assert.equal(h.field('canvas').hidden, false);
    assert.equal(h.select().disabled, false);
    await h.api.switchView('templates');
    assert.ok(h.card(preregister));
  });
  await t.test('列表读取失败，仍打开科研起始画布', async () => {
    const h = await harness({respond:url => url === '/api/workflows' ? response({}, 503) : undefined});
    await h.api.refresh();
    assert.equal(h.active(), 'canvas');
    assert.equal(h.field('name').value, 'research_workflow');
    assert.equal(h.field('canvas').hidden, false);
  });
  await t.test('全部定义接口失败，显示可配置的模板', async () => {
    const h = await harness({respond:url => url.startsWith(definitions) ? response({}, 503) : undefined});
    await h.api.refresh();
    assert.equal(h.active(), 'templates');
    assert.equal(h.field('panel').hidden, true);
    assert.equal(h.el('wf-template-content').hidden, false);
    await h.card(custom).querySelector('.wf-run-btn').emit('click');
    assert.ok(h.card(custom).querySelector('.wf-execute-btn'));
  });
  await t.test('未加载图模块时刷新直接显示模板', async () => {
    const h = await harness({withGraph:false});
    await h.api.refresh();
    assert.equal(h.active(), 'templates');
    assert.ok(h.card(custom));
    assert.deepEqual(h.calls.map(call => call.url), ['/api/workflows']);
  });
});

test('画布启动失败后，交互画布标签重试预注册范式，连续失败仍返回模板', async () => {
  let conversionFails = true;
  const h = await harness({respond:url => conversionFails && url === definitions + 'canvas'
    ? response({detail:'画布服务暂不可用'}, 503) : undefined});
  await h.api.refresh();
  for (let attempt = 1; attempt <= 2; attempt++) {
    assert.equal(h.active(), 'templates');
    assert.equal(h.field('panel').hidden, true);
    assert.equal(h.el('wf-template-content').hidden, false);
    assert.equal(h.el('wf-canvas-retry').hidden, false);
    assert.match(h.el('wf-canvas-retry').textContent, /交互画布.*重试/);
    assert.equal(h.calls.filter(call => call.url === definitions + preregister).length, attempt);
    if (attempt === 2) conversionFails = false;
    await h.tab('canvas').emit('click');
  }
  assert.equal(h.active(), 'canvas');
  assert.equal(h.field('name').value, preregister + '_copy');
  assert.equal(h.field('canvas').hidden, false);
  assert.equal(h.el('wf-canvas-retry').hidden, true);
  assert.equal(h.calls.filter(call => call.url === definitions + preregister).length, 3);
  assert.ok(!h.calls.some(call => call.body?.yaml?.startsWith('name: custom_workflow\n')));
});

test('已有工作流的 YAML 无法重开画布时返回模板并保留原文', async () => {
  let conversionFails = false;
  const h = await harness({respond:(url, _method, body) => conversionFails && url === definitions + 'canvas' && !body.spec
    ? response({detail:'画布服务暂不可用'}, 503) : undefined});
  await h.api.refresh();
  await h.field('source').emit('click');
  const yaml = h.field('yaml').value;
  assert.equal(h.field('yaml').hidden, false);
  conversionFails = true;
  await h.tab('canvas').emit('click');
  assert.equal(h.active(), 'templates');
  assert.equal(h.field('panel').hidden, true);
  assert.equal(h.el('wf-canvas-retry').hidden, false);
  assert.equal(h.field('yaml').value, yaml);
  assert.equal(h.calls.filter(call => call.url === definitions + preregister).length, 1);
});

test('启动列表、定义与画布转换共用覆盖响应体的单请求超时', async t => {
  for (const [url, stage] of [['/api/workflows', 'json'], [definitions + preregister, 'fetch'], [definitions + 'canvas', 'json']]) {
    await t.test(url + ' ' + stage, async () => {
      const pendingTimers = new Set(), started = deferred();
      const stall = () => { started.resolve(); return new Promise(() => {}); };
      let blocked = false;
      const h = await harness({
        timers:{
          setTimeout(fn, ms) { assert.equal(ms, 12000); pendingTimers.add(fn); return fn; },
          clearTimeout(fn) { pendingTimers.delete(fn); },
        },
        respond(requestUrl) {
          if (requestUrl !== url || blocked) return;
          blocked = true;
          if (stage === 'fetch') return stall();
          return {...response({}), json:stall};
        },
      });
      const startup = h.api.refresh();
      await started.promise;
      const request = h.calls.at(-1);
      assert.equal(request.url, url);
      assert.equal(pendingTimers.size, 1);
      const [expire] = pendingTimers;
      expire();
      await startup;
      assert.equal(request.signal.aborted, true);
      assert.equal(pendingTimers.size, 0);
      assert.equal(h.active(), 'canvas');
      assert.equal(h.field('name').value, 'research_workflow');
      assert.equal(h.field('canvas').hidden, false);
      assert.equal(h.field('save').disabled, false);
      assert.equal(h.select().disabled, false);
    });
  }
});
