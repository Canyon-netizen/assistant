import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
Element.prototype.dispatchEvent = () => {};

const response = (data, status = 200) => ({ok: status < 400, status, json: async () => data});
const settle = () => new Promise(resolve => setImmediate(resolve));
const endpoints = {
  projects: '/api/research-projects',
  presets: id => `/api/research-projects/${encodeURIComponent(id)}/playbook-presets`,
  catalog: '/api/academic-plugins/catalog',
};
const workflows = {
  scoop: 'scoop_and_abc_design',
  preregister: 'preregister_experiment_gate',
  metrics: 'metric_freeze_and_human_eval',
  handoff: 'workspace_handoff_pack',
};
const PID = 'a'.repeat(32), OTHER = 'b'.repeat(32);

function harness(html = '', fetch = async url => { throw new Error(url); }) {
  const document = new Element('document');
  document.innerHTML = `<body>${html}</body>`;
  document.body = document.querySelector('body');
  document.createElement = tag => {
    const node = new Element(tag);
    node.append = (...children) => children.forEach(child => node.appendChild(child));
    return node;
  };
  document.getElementById = id => walk(document).find(node => node.id === id) || null;
  const calls = [];
  const window = {addEventListener() {}};
  const context = ensureUtilInContext(vm.createContext({
    document, window, AbortController, Event, console, setTimeout, clearTimeout,
    fetch: (url, init) => {
      calls.push({url, method: init?.method || 'GET'});
      return fetch(url, init);
    },
  }));
  const load = (...names) => names.forEach(name =>
    vm.runInContext(readFileSync(new URL(`../js/${name}.js`, import.meta.url), 'utf8'), context, {filename: name}));
  return {window, document, load, calls, el: document.getElementById};
}

test('工作流识别标签与兼容名称，并区分人工步骤与普通盲评', () => {
  const h = harness();
  h.load('workflow-client');
  const {hasHumanGate, isPersonalPlaybook} = h.window.WorkflowClient;
  assert.equal(hasHumanGate({steps: [null, {type: 'human'}]}), true);
  assert.equal(hasHumanGate({has_human_gate: true}), true);
  assert.equal(hasHumanGate({name: workflows.scoop}), true);
  assert.equal(hasHumanGate({name: workflows.preregister}), true);
  assert.equal(hasHumanGate({name: workflows.metrics, steps: [{type: 'skill'}]}), false);
  assert.equal(hasHumanGate(null), false);
  assert.equal(isPersonalPlaybook({tags: ['研究', '个人范式']}), true);
  for (const name of Object.values(workflows)) assert.equal(isPersonalPlaybook({name}), true);
  assert.equal(isPersonalPlaybook({tags: ['研究']}), false);
});

test('打开模板时展开并预填参数，保留换行与类型，派发输入事件，允许关闭提示', async () => {
  const templates = [
    {name: 'ordinary', steps: [{type: 'human'}]},
    {name: workflows.preregister, params: [
      {name: 'idea_title'}, {name: 'method_summary'}, {name: 'seeds', type: 'integer', default: 3},
      {name: 'flag', type: 'boolean', default: true},
    ]},
  ];
  const h = harness('<input id="wf-search"><div id="wf-list"></div>', async url => {
    if (url.startsWith('/api/workflows/runs?')) return response({status: 'ok', runs: []});
    assert.equal(url, '/api/workflows');
    return response({templates});
  });
  h.load('workflow-client');
  await h.document.emit('DOMContentLoaded');
  const api = h.window.WorkflowClient;
  const notices = [];
  h.window.ResearchShell = {toast: message => notices.push(message)};
  h.window.Chat = {setActivity(name) {
    assert.equal(name, 'workflows');
    h.document.body.dataset.activeView = name;
    return api.refresh();
  }};
  await api.refresh();
  const card = name => h.el('wf-list').querySelector(`.wf-card[data-name="${name}"]`);
  assert.equal(h.el('wf-list').querySelector('.wf-card').dataset.name, workflows.preregister);
  assert.match(h.el('wf-list').querySelector('.wf-playbook-section-title').textContent, /我的科研范式工作流/);
  for (const name of ['ordinary', workflows.preregister]) {
    assert.match(card(name).querySelector('.wf-gate-badge').textContent, /含人工拍板/);
  }
  await api.switchView('history');
  h.el('wf-search').value = 'ordinary';

  const events = [];
  const previousDispatch = Element.prototype.dispatchEvent;
  Element.prototype.dispatchEvent = function (event) {
    events.push({name: this.dataset.pname, type: event.type, bubbles: event.bubbles});
  };
  try {
    const count = h.calls.length;
    assert.equal(await api.openWithParams(workflows.preregister, {
      idea_title: '固定预算', method_summary: '目标一\n目标二', seeds: 0, flag: false, missing: '忽略',
    }, {projectTitle: '<研究课题>'}), true);
    assert.equal(h.calls.length - count, 1);
  } finally {
    Element.prototype.dispatchEvent = previousDispatch;
  }
  const opened = card(workflows.preregister);
  assert.match(opened.className, /expanded/);
  assert.equal(h.el('wf-search').value, '');
  assert.deepEqual(opened.querySelectorAll('.wf-param-input').map(node => node.value),
    ['固定预算', '目标一\n目标二', '0', 'false']);
  assert.equal(opened.querySelector('textarea').dataset.pname, 'method_summary');
  assert.deepEqual(events, ['idea_title', 'method_summary', 'seeds', 'flag'].map(name => ({name, type: 'input', bubbles: true})));
  assert.match(opened.querySelector('.wf-prefill-banner').textContent, /从课题「<研究课题>」自动预填/);
  await opened.querySelector('[data-wf-prefill-dismiss]').emit('click');
  assert.equal(opened.querySelector('.wf-prefill-banner'), null);
  await api.refresh();
  assert.equal(card(workflows.preregister).querySelector('textarea').value, '目标一\n目标二');
  assert.equal(card(workflows.preregister).querySelector('.wf-prefill-banner'), null);
  assert.equal(await api.openWithParams('missing'), false);
  assert.match(notices.at(-1), /找不到.*工作流模板/);
  assert.ok(h.calls.every(call => call.method === 'GET'));
});

test('课题预填隔离通用和其他课题的草稿及记录授权，每次预填重新初始化', async () => {
  const name = workflows.preregister;
  const templates = [{name, params: [
    {name: 'idea_title'}, {name: 'method_summary'}, {name: 'seeds', type: 'integer', default: 3},
  ]}];
  const h = harness('<div id="wf-list"></div>', async () => response({templates}));
  h.load('workflow-client');
  await h.document.emit('DOMContentLoaded');
  const api = h.window.WorkflowClient;
  const card = () => h.el('wf-list').querySelector('.wf-card');
  const fields = () => card().querySelectorAll('.wf-param-input');
  const consent = () => card().querySelector('.wf-capture-values');
  const edit = (method, seeds) => {
    fields()[1].value = method;
    fields()[2].value = seeds;
    consent().checked = true;
  };

  await api.openWithParams(name, {idea_title: '通用标题'});
  edit('通用草稿', '9');
  await api.openWithParams(name, {idea_title: '甲课题'}, {projectId: PID});
  assert.deepEqual(fields().map(node => node.value), ['甲课题', '', '3']);
  assert.equal(consent().checked, false);

  edit('甲课题草稿', '7');
  await card().querySelector('[data-wf-prefill-dismiss]').emit('click');
  await api.refresh();
  assert.deepEqual(fields().map(node => node.value), ['甲课题', '甲课题草稿', '7']);
  assert.equal(consent().checked, true);
  assert.equal(card().querySelector('.wf-prefill-banner'), null);

  await api.openWithParams(name, {idea_title: '乙课题'}, {projectId: OTHER});
  assert.deepEqual(fields().map(node => node.value), ['乙课题', '', '3']);
  assert.equal(consent().checked, false);
  edit('乙课题草稿', '8');
  await api.openWithParams(name, {idea_title: '乙课题新预填'}, {projectId: OTHER});
  assert.deepEqual(fields().map(node => node.value), ['乙课题新预填', '', '3']);
  assert.equal(consent().checked, false);

  await api.openWithParams(name);
  assert.deepEqual(fields().map(node => node.value), ['通用标题', '通用草稿', '9']);
  assert.equal(consent().checked, true);
});

for (const outcome of ['success', 'error']) {
  test(`旧工作流列表请求（${outcome}）不会覆盖新打开的课题卡片`, async () => {
    const name = workflows.preregister;
    let completeOld;
    const old = new Promise(resolve => { completeOld = resolve; });
    let requests = 0;
    const h = harness('<div id="wf-list"></div>', async () => {
      if (++requests === 1) {
        await old;
        if (outcome === 'error') throw new Error('旧请求失败');
        return response({templates: [{name: 'old_template'}]});
      }
      return response({templates: [{name, params: [{name: 'idea_title'}]}]});
    });
    h.load('workflow-client');
    const api = h.window.WorkflowClient;
    const pending = api.refresh();
    assert.equal(await api.openWithParams(name, {idea_title: '新课题'}, {projectId: PID}), true);
    const card = h.el('wf-list').querySelector('.wf-card');
    completeOld();
    await pending;
    assert.equal(h.el('wf-list').querySelector('.wf-card'), card);
    assert.equal(card.querySelector('.wf-param-input').value, '新课题');
  });
}

test('预填保留对象和数组的 JSON 结构并将空值写为空字符串', async () => {
  const name = workflows.metrics;
  const templates = [{name, params: [
    {name: 'options', type: 'object'}, {name: 'methods', type: 'array'},
    {name: 'nullable', default: '原值'}, {name: 'optional', default: '原值'},
  ]}];
  const h = harness('<div id="wf-list"></div>', async () => response({templates}));
  h.load('workflow-client');
  const options = {nested: {limits: [1, false]}};
  const methods = ['Ours', 'Baseline'];
  assert.equal(await h.window.WorkflowClient.openWithParams(name, {
    options, methods, nullable: null, optional: undefined,
  }, {projectId: PID}), true);
  const fields = h.el('wf-list').querySelectorAll('.wf-param-input');
  assert.deepEqual(fields.map(node => node.value), [JSON.stringify(options), JSON.stringify(methods), '', '']);
});

test('矩阵历史截短长标题并保留数量、深度分析和原文预览标记', () => {
  const h = harness();
  h.load('paper-matrix');
  const {formatMatrixOptionLabel} = h.window.PaperMatrix;
  const item = {title: '论'.repeat(60), created_at: '2026-11-30T10:00:00Z', paper_ids: ['a', 'b']};
  const deep = formatMatrixOptionLabel({...item, has_synthesis: true, synthesis_count: 5});
  const timestamp = new Date(item.created_at).toLocaleString();
  assert.equal(deep.split(' · ')[0], '论'.repeat(26) + '…');
  assert.ok(deep.length <= 27 + timestamp.length + ' ·  · 2 篇 · 深度分析(5条洞察)'.length);
  assert.ok(deep.includes(timestamp));
  assert.match(deep, / · 2 篇 · 深度分析\(5条洞察\)$/);
  assert.match(formatMatrixOptionLabel({...item, mode: 'extractive_preview'}), / · 仅预览$/);
});

test('学术插件填充空输入，保留文字草稿和已经存在的命令', () => {
  const h = harness();
  h.load('chat');
  const {applyAcademicPluginCommand, mountAcademicPlugins} = h.window.Chat;
  const example = '/arxiv_search retrieval augmented generation';
  assert.equal(applyAcademicPluginCommand(' ', example), example);
  assert.equal(applyAcademicPluginCommand('我的研究问题  ', example), '/arxiv_search 我的研究问题  ');
  assert.equal(applyAcademicPluginCommand('  /citation_check 原稿', example), '  /citation_check 原稿');
  assert.equal(applyAcademicPluginCommand('第一行\n第二行', example), '第一行\n第二行');
  for (const draft of ['\n第一行', '第一行\n', '\r\n第一行', ' \n ']) {
    assert.equal(applyAcademicPluginCommand(draft, example), draft);
  }
  assert.equal(applyAcademicPluginCommand('草稿', '无效示例'), '草稿');
  assert.doesNotThrow(() => mountAcademicPlugins());
  assert.equal(h.calls.length, 0);
});

test('学术插件栏合并在途请求，重开时以恢复后的目录替换离线命令', async () => {
  let release, requests = 0;
  const pending = new Promise(resolve => { release = resolve; });
  const h = harness('<div class="composer-wrap"><textarea id="input"></textarea></div>', async url => {
    assert.equal(url, endpoints.catalog);
    if (++requests === 1) return pending;
    if (requests === 2) throw Object.assign(new Error('目录读取超时'), {name: 'AbortError'});
    return response({status: 'ok', groups: [{title: '在线目录', plugins: [
      {label: '服务端插件', example_cmd: '/server_tool 示例'},
    ]}]});
  });
  h.load('util', 'chat');
  const input = h.el('input');
  let focused = 0, inputEvents = 0;
  input.before = node => { input.parentElement.appendChild(node); };
  input.focus = () => { focused++; };
  input.dispatchEvent = event => { if (event.type === 'input' && event.bubbles) inputEvents++; };
  const notices = [];
  h.window.ResearchShell = {toast: message => notices.push(message)};
  h.window.Chat.mountAcademicPlugins();
  h.window.Chat.mountAcademicPlugins();
  const bar = h.el('chat-academic-plugins');
  assert.equal(h.document.querySelectorAll('.chat-academic-plugins').length, 1);
  assert.equal(h.calls.length, 0);
  bar.open = true;
  const opening = bar.emit('toggle');
  await bar.emit('toggle');
  assert.deepEqual(h.calls, [{url: endpoints.catalog, method: 'GET'}]);
  release(response({}, 503));
  await opening;
  const chips = bar.querySelectorAll('.chat-plugin-chip');
  assert.equal(chips.length, 8);
  await chips[0].emit('click');
  const example = input.value;
  assert.match(example, /^\/metric_freeze /);
  await chips[1].emit('click');
  assert.equal(input.value, example);
  assert.match(notices[0], /保留当前命令/);
  assert.equal(inputEvents, 1);
  assert.equal(focused, 2);

  const reopen = async () => {
    bar.open = false;
    await bar.emit('toggle');
    bar.open = true;
    await bar.emit('toggle');
  };
  await reopen();
  assert.equal(bar.querySelectorAll('.chat-plugin-chip').length, 8);
  assert.equal(h.calls.length, 2);
  await reopen();
  assert.deepEqual(bar.querySelectorAll('.chat-plugin-chip').map(chip => chip.textContent), ['服务端插件']);
  assert.equal(bar.querySelector('.chat-plugin-note').textContent, '');
  await reopen();
  assert.equal(h.calls.length, 3);
});

const project = (id, overrides = {}) => ({
  id, title: '课题 ' + id[0], objective: '核对实验条件', stage: 'experiment',
  status: 'active', revision: 1, tasks: [], ...overrides,
});
const presets = (id, workflow, params) => ({
  status: 'ok', project_id: id, recommended_workflow: workflow,
  presets: Object.values(workflows).map(name => ({
    workflow: name, title: '服务端预设', params: name === workflow ? params : {project_id: id},
  })),
});
const launches = h => {
  const calls = [];
  h.window.WorkflowClient = {openWithParams: async (...args) => { calls.push(structuredClone(args)); return true; }};
  return calls;
};

test('工作台重新读取同版本的预设，拒绝迟到响应，归档项目仍可打开模板', async () => {
  const projects = [project(PID), project(OTHER, {stage: 'writing', status: 'archived'})];
  let notes = '当前课题证据';
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  const h = harness('<div id="projects-list"></div>', async url => {
    if (url === endpoints.presets(PID)) return slow;
    if (url === endpoints.presets(OTHER)) return response(presets(OTHER, workflows.handoff, {notes}));
    if (url === endpoints.projects + '?include_archived=true') return response({status: 'ok', projects});
    if (url.includes('/task-reminders')) return response({status: 'ok', tasks: []});
    return response({status: 'ok', project: projects.find(p => url === endpoints.projects + '/' + p.id)});
  });
  const opened = launches(h);
  const notices = [];
  h.window.ResearchShell = {toast: message => notices.push(message)};
  h.load('research-projects');
  const root = h.el('projects-list');
  await h.window.ProjectWorkbench.refresh(root);
  assert.equal(h.calls.some(call => call.url.endsWith('playbook-presets')), false);
  const select = id => root.querySelectorAll('[data-rp-action]').find(n => n.dataset.pid === id).emit('click');
  const buttons = () => h.el('rp-playbooks').querySelectorAll('.rp-playbook-btn');

  await select(PID);
  const abandoned = buttons()[0].emit('click');
  await select(OTHER);
  await settle();
  assert.equal(buttons().length, 4);
  assert.equal(buttons().filter(button => button.textContent.includes('🛑')).length, 2);
  assert.ok(buttons().every(button => !button.disabled));
  assert.equal(h.el('rp-playbooks').querySelector('.is-recommended').dataset.workflow, workflows.handoff);
  release(response(presets(PID, workflows.metrics, {notes: '旧课题证据'})));
  await abandoned;
  assert.equal(opened.length, 0);
  assert.equal(h.el('rp-playbooks').querySelector('.is-recommended').dataset.workflow, workflows.handoff);
  await buttons()[3].emit('click');
  assert.deepEqual(opened[0], [workflows.handoff, {notes: '当前课题证据'},
    {projectId: OTHER, projectTitle: projects[1].title, presetTitle: '服务端预设'}]);
  assert.match(notices[0], /已打开/);

  assert.equal(h.calls.filter(call => call.url === endpoints.presets(OTHER)).length, 1);
  notes = '同版本新保存的文献矩阵';
  await h.el('rp-refresh').emit('click');
  await buttons()[3].emit('click');
  assert.equal(opened[1][1].notes, notes);
  assert.equal(h.calls.filter(call => call.url === endpoints.presets(OTHER)).length, 2);
  projects[1] = {...projects[1], revision: 2};
  await h.window.ProjectWorkbench.refresh(root);
  await buttons()[3].emit('click');
  assert.equal(h.calls.filter(call => call.url === endpoints.presets(OTHER)).length, 3);
  assert.ok(h.calls.every(call => call.method === 'GET'));
});

test('工作台在同版本重试 fallback 响应、请求失败和不完整的预设', async () => {
  const current = project(PID);
  const remote = presets(PID, workflows.preregister, {method_summary: '服务端的新计划'});
  const results = [
    response({...remote, status: 'fallback'}),
    response({}, 503),
    response({...remote, presets: remote.presets.slice(0, 1)}),
    response(remote),
  ];
  const h = harness('<div id="projects-list"></div>', async url => {
    if (url === endpoints.presets(PID)) {
      assert.ok(results.length, '完整预设应复用');
      return results.shift();
    }
    if (url === endpoints.projects + '?include_archived=true') return response({status: 'ok', projects: [current]});
    if (url.includes('/task-reminders')) return response({status: 'ok', tasks: []});
    return response({status: 'ok', project: current});
  });
  const opened = launches(h);
  h.load('research-projects');
  const root = h.el('projects-list');
  await h.window.ProjectWorkbench.refresh(root);
  await root.querySelectorAll('[data-rp-action]').find(node => node.dataset.pid === PID).emit('click');
  await settle();
  const button = () => h.el('rp-playbooks').querySelectorAll('.rp-playbook-btn')
    .find(node => node.dataset.workflow === workflows.preregister);
  assert.match(h.el('rp-playbooks').querySelector('.rp-playbook-note').textContent, /本地预填/);
  await h.el('rp-tab-plans').emit('click');
  await h.el('rp-tab-overview').emit('click');
  assert.equal(h.calls.filter(call => call.url === endpoints.presets(PID)).length, 1);
  await button().emit('click');
  assert.equal(opened[0][1].method_summary, current.objective);
  await button().emit('click');
  assert.equal(opened[1][1].method_summary, current.objective);
  await button().emit('click');
  assert.equal(opened[2][1].method_summary, '服务端的新计划');
  assert.equal(h.el('rp-playbooks').querySelector('.rp-playbook-note'), null);
  await button().emit('click');
  assert.equal(opened[3][1].method_summary, '服务端的新计划');
  assert.equal(h.calls.filter(call => call.url === endpoints.presets(PID)).length, 4);
});

test('Today 按钮准确描述打开的服务端推荐，离线时打开当前阶段的本地推荐', async () => {
  const current = project(PID);
  let offline = false;
  const h = harness('<div id="research-home"></div>', async url => {
    if (url === endpoints.projects) return response({status: 'ok', projects: [current]});
    if (url === endpoints.presets(PID)) {
      return offline ? response({}, 503) : response(presets(PID, workflows.metrics, {title: '指标依据'}));
    }
    return response({}, 503);
  });
  const opened = launches(h);
  h.window.Chat = {setActivity: name => {
    if (name === 'home') return h.window.ResearchShell.refresh();
  }};
  h.load('research-projects', 'research-shell');
  await h.document.emit('DOMContentLoaded');
  await h.window.Chat.setActivity('home');
  await settle();
  const quickButton = () => h.el('research-home').querySelectorAll('[data-home-action]')
    .find(node => node.dataset.homeAction === 'copilot-playbook');
  assert.equal(quickButton().textContent.trim(), '🧭 启动当前阶段推荐工作流');
  assert.equal(h.calls.some(call => call.url === endpoints.presets(PID)), false);
  await quickButton().emit('click');
  assert.deepEqual(opened[0], [workflows.metrics, {title: '指标依据'},
    {projectId: PID, projectTitle: current.title, presetTitle: '服务端预设'}]);
  offline = true;
  await quickButton().emit('click');
  assert.deepEqual(opened[1], [workflows.preregister,
    {project_id: PID, idea_title: current.title, method_summary: current.objective},
    {projectId: PID, projectTitle: current.title, presetTitle: '实验预注册冻结'}]);
  assert.equal(h.calls.filter(call => call.url === endpoints.presets(PID)).length, 2);
  current.stage = 'submission';
  await h.window.ResearchShell.refresh();
  assert.equal(quickButton().textContent.trim(), '🧭 启动当前阶段推荐工作流');
  await quickButton().emit('click');
  assert.equal(opened[2][0], workflows.handoff);
  assert.ok(h.calls.every(call => call.method === 'GET'));
});
