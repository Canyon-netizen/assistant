import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const script = name => readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8');
const PID = 'a'.repeat(32);
const OTHER = 'b'.repeat(32);
const BASE = '/api/research-projects/' + PID;
const CHECKS = BASE + '/submission-checks';
const REBUTTALS = BASE + '/rebuttals';
const ITEM = REBUTTALS + '/round-1/items/point%2F1';

const check = {
  id: 'check-1', project_id: PID, title: '自查第一版', venue: 'NeurIPS 2026', mode: 'deterministic',
  score_summary: {pass: 1, warn: 1, fail: 1},
  checklist: [
    {key: 'ablation', label: '消融', status: 'pass', detail: '已提供消融说明'},
    {key: 'seed', label: '随机种子', status: 'warn', detail: '核对重复次数'},
    {key: 'ethics', label: '伦理声明', status: 'fail', detail: '缺少声明'}
  ],
  degradation_note: '当前模型不可用，已完成规则自查。',
  markdown: '# 投稿自查\n\n- 消融通过', created_at: '2026-11-29'
};
const point = {
  id: 'point/1', reviewer: 'R1', severity: 'major', category: 'experiment', concern: '需要比较固定预算下的性能。',
  needs_experiment: true, suggested_experiment: '补五个随机种子的对照。', response_draft: '我们将补充对照。',
  evidence_note: '', status: 'todo', linked_task_id: null
};
const otherPoint = {
  ...point, id: 'point-2', reviewer: 'R2', severity: 'minor', category: 'related_work',
  concern: '请补充相关工作。', needs_experiment: false, suggested_experiment: '', status: 'done'
};
const rebuttal = {
  id: 'round-1', project_id: PID, title: '第一轮', venue: 'ICLR 2027', mode: 'llm',
  reviewer_comments: 'R1: 需要比较。', manuscript_summary: '核心方法', new_evidence: '',
  items: [point, otherPoint], markdown: '# 第一轮逐条回复', created_at: '2026-11-29', updated_at: '2026-11-29'
};
const project = id => ({id, title: '科研项目', objective: '比较方法', stage: 'rebuttal', revision: 1, status: 'active', tasks: []});
const response = (data, ok = true) => ({ok, json: async () => structuredClone(data)});
const success = data => response({status: 'ok', ...data});
const settle = () => new Promise(resolve => setImmediate(resolve));

function harness(handle = () => {}) {
  const doc = new Element('document');
  doc.getElementById = id => doc.querySelector('#' + id);
  const calls = [], copied = [];
  const window = {};
  const context = ensureUtilInContext(vm.createContext({
    window, document: doc, AbortController, setTimeout, clearTimeout,
    navigator: {clipboard: {writeText: async text => copied.push(text)}},
    fetch: async (url, {method = 'GET', body} = {}) => {
      const call = {url, method, body: body ? JSON.parse(body) : undefined};
      calls.push(call);
      const result = await handle(call);
      if (result) return result;
      if (url.endsWith('/submission-checks') || url.endsWith('/rebuttals')) return success({items: []});
      throw new Error('Unexpected request ' + method + ' ' + url);
    }
  }));
  vm.runInContext(script('submission-rebuttal'), context);
  let host;
  function mount(id = PID, refresh) {
    host?.remove();
    host = new Element('section');
    host.id = 'rp-submission';
    doc.appendChild(host);
    return window.ProjectSubmissionRebuttal.mount(host, project(id), refresh);
  }
  const findAction = (action, root) => root.querySelectorAll('[data-sr-action]').find(node => node.dataset.srAction === action);
  return {
    doc, context, window, mount, calls, copied, findAction,
    get host() {return host;},
    field: id => host.querySelector('#sr-' + id),
    panel: key => host.querySelector('#sr-panel-' + key),
    toggle: key => host.querySelector('#sr-toggle-' + key).emit('click'),
    card: (id = point.id) => host.querySelectorAll('[data-sr-item]').find(node => node.dataset.srItem === id)
  };
}

function edit(card, name) {
  return card.querySelectorAll('[data-sr-edit]').find(field => field.dataset.srEdit === name);
}

test('挂载读取两个历史，展示自查状态和可编辑的逐条回复', async () => {
  const h = harness(({url}) => success({items: url === CHECKS ? [check, {...check, id: 'older', title: '早期报告'}] : [rebuttal]}));
  await h.mount();
  assert.deepEqual(h.calls.map(({method, url}) => [method, url]), [['GET', CHECKS], ['GET', REBUTTALS]]);
  assert.equal(h.panel('check').hidden, false);
  assert.equal(h.panel('reb').hidden, true);
  assert.match(h.panel('check').textContent, /✅ 通过.*⚠️ 需关注.*❌ 阻断/s);
  assert.match(h.panel('check').textContent, /当前模型不可用/);
  const select = h.panel('check').querySelector('[data-sr-select]');
  assert.equal(select.value, check.id);
  select.value = 'older';
  await select.emit('change');
  assert.equal(h.panel('check').querySelector('h3').textContent, '早期报告');

  await h.toggle('reb');
  assert.equal(h.panel('check').hidden, true);
  assert.equal(h.panel('reb').hidden, false);
  assert.equal(h.host.querySelector('#sr-toggle-reb')['aria-pressed'], 'true');
  assert.match(h.panel('reb').textContent, /共 2 条审稿意见 · 待补实验 1 · 已定稿 1/);
  assert.match(h.card().textContent, /R1.*Major.*需补实验.*补五个随机种子/s);
  assert.match(h.card(otherPoint.id).textContent, /R2.*Minor.*相关工作/s);
  assert.equal(edit(h.card(), 'status').value, 'todo');
  assert.equal(edit(h.card(), 'response_draft').value, point.response_draft);
  assert.ok(h.findAction('create-task', h.card(otherPoint.id)));
});

test('投稿自查发送完整表单，展示模型审稿摘要并复制原始 Markdown', async () => {
  const review = {
    overall_readiness: '需修改后投稿', strengths: ['实验贴近问题'], weaknesses: ['小样本'],
    must_fix: ['补充重复试验'], nice_to_have: ['说明计算预算'], venue_notes: '核对页数'
  };
  const generated = {...check, mode: 'llm', degradation_note: null, llm_review: review};
  const h = harness(({method}) => method === 'POST' ? success({check: generated}) : undefined);
  await h.mount();
  const fields = {title: '投稿草稿', venue: 'NeurIPS 2026', path: '/tmp/article.tex', text: '正文\n第二行', exp: '五个种子'};
  for (const [name, value] of Object.entries(fields)) h.field('check-' + name).value = value;
  assert.equal(h.field('check-llm').checked, true);
  await h.panel('check').querySelector('form').emit('submit');
  assert.deepEqual(h.calls.at(-1), {
    url: CHECKS, method: 'POST',
    body: {title: fields.title, venue: fields.venue, manuscript_path: fields.path, manuscript_text: fields.text, experiment_notes: fields.exp, use_llm: true}
  });
  const report = h.panel('check');
  assert.match(report.textContent, /自查报告已保存/);
  assert.match(report.textContent, /✅ 通过/);
  for (const value of Object.values(review).flat()) assert.ok(report.textContent.includes(value), value);
  const copy = h.findAction('copy', report);
  assert.equal(copy.textContent, '复制 Markdown 自查报告');
  await copy.emit('click');
  assert.deepEqual(h.copied, [generated.markdown]);
  assert.match(report.textContent, /已复制已保存的 Markdown/);
});

test('生成 Rebuttal，逐条保存状态、草稿和证据并复制最新 Markdown', async () => {
  const patch = {status: 'drafted', response_draft: '感谢建议。\n新增结果如下。', evidence_note: '表 3，五个种子'};
  const updated = {...point, ...patch};
  const latest = {...rebuttal, items: [updated, otherPoint], markdown: '# 新版逐条回复'};
  const h = harness(({method}) => {
    if (method === 'POST') return success({rebuttal});
    if (method === 'PATCH') return success({rebuttal: latest, item: updated});
  });
  await h.mount();
  await h.toggle('reb');
  const form = h.panel('reb').querySelector('form');
  assert.equal(h.field('reb-llm').checked, true);
  await form.emit('submit');
  assert.match(h.panel('reb').textContent, /请填写审稿人原始意见/);
  assert.equal(h.calls.length, 2);
  const fields = {title: '审稿回复', venue: 'ICLR 2027', comments: 'R1: 缺少消融。', summary: '基线 90%', evidence: '消融 92%'};
  for (const [name, value] of Object.entries(fields)) h.field('reb-' + name).value = value;
  h.field('reb-llm').checked = false;
  await form.emit('submit');
  assert.deepEqual(h.calls.at(-1), {
    url: REBUTTALS, method: 'POST',
    body: {title: fields.title, venue: fields.venue, reviewer_comments: fields.comments,
      manuscript_summary: fields.summary, new_evidence: fields.evidence, use_llm: false}
  });
  assert.match(h.card().textContent, /需要比较固定预算/);
  for (const [name, value] of Object.entries(patch)) edit(h.card(), name).value = value;
  await h.findAction('save-item', h.card()).emit('click');
  assert.deepEqual(h.calls.at(-1), {url: ITEM, method: 'PATCH', body: patch});
  assert.match(h.card().textContent, /该条修改已保存/);
  for (const [name, value] of Object.entries(patch)) assert.equal(edit(h.card(), name).value, value);
  await h.findAction('copy', h.panel('reb')).emit('click');
  assert.deepEqual(h.copied, [latest.markdown]);
});

test('创建任务只发送空对象，确认后刷新课题并保留未保存编辑', async () => {
  const task = {id: 'linked-task', title: '补充五个种子的实验'};
  const updated = {...point, status: 'running_exp', linked_task_id: task.id};
  const latest = {...rebuttal, items: [updated, otherPoint]};
  const h = harness(({method, url}) => {
    if (url === REBUTTALS) return success({items: [rebuttal]});
    if (method === 'POST') return success({task, rebuttal: latest, item: updated});
  });
  let refreshes = 0;
  await h.mount(PID, async () => {refreshes += 1; await h.mount();});
  await h.toggle('reb');
  const itemDraft = edit(h.card(), 'response_draft');
  itemDraft.value = '\n待核对后提交的回复';
  await itemDraft.emit('input');
  await h.findAction('create-task', h.card()).emit('click');
  assert.deepEqual(h.calls.at(-1), {url: ITEM + '/create-task', method: 'POST', body: {}});
  assert.equal(refreshes, 1);
  assert.match(h.card().textContent, /✅ 已关联课题任务/);
  assert.equal(h.findAction('create-task', h.card()), undefined);
  assert.equal(edit(h.card(), 'status').value, 'running_exp');
  assert.equal(edit(h.card(), 'response_draft').value, itemDraft.value);
});

test('损坏回执可重试，错误和动态文本安全呈现，保留未确认的输入', async () => {
  const unsafe = '</textarea><img src=x onerror=alert(1)>';
  const malformed = {...check, checklist: [null]};
  const safe = {...check, id: '" unsafe', title: unsafe, checklist: [{key: 'x', label: unsafe, detail: unsafe, status: 'warn'}]};
  const unsafeItem = {...point, reviewer: unsafe, concern: unsafe, response_draft: unsafe, evidence_note: unsafe};
  let reads = 0;
  const h = harness(({url, method}) => {
    if (url === CHECKS && method === 'GET') return success({items: [reads++ ? safe : malformed]});
    if (url === CHECKS) return response({detail: unsafe}, false);
    if (url === REBUTTALS) return success({items: [{...rebuttal, items: [unsafeItem]}]});
    if (method === 'PATCH') {
      const incomplete = {...unsafeItem, response_draft: null};
      return success({rebuttal: {...rebuttal, items: [incomplete]}, item: incomplete});
    }
    if (method === 'POST') return success({task: {id: 'fake'}, rebuttal, item: point});
  });
  let refreshes = 0;
  await h.mount(PID, () => {refreshes += 1;});
  assert.match(h.panel('check').textContent, /历史记录读取失败/);
  assert.doesNotMatch(h.panel('check').textContent, /尚无投稿自查报告/);
  await h.findAction('reload', h.panel('check')).emit('click');
  assert.equal(h.panel('check').querySelector('h3').textContent, unsafe);
  assert.equal(h.panel('check').querySelector('[data-sr-select]').value, safe.id);
  h.field('check-text').value = unsafe;
  await h.panel('check').querySelector('form').emit('submit');
  assert.equal(h.panel('check').querySelector('[data-sr-message]').textContent, '生成未确认：' + unsafe);
  await h.toggle('reb');
  assert.ok(h.card().textContent.includes(unsafe));
  assert.equal(edit(h.card(), 'response_draft').value, unsafe);
  assert.equal(edit(h.card(), 'evidence_note').value, unsafe);
  assert.equal(h.host.querySelector('img'), null);
  edit(h.card(), 'response_draft').value = '保存失败后仍保留';
  await h.findAction('save-item', h.card()).emit('click');
  assert.match(h.card().textContent, /修改未确认/);
  assert.equal(edit(h.card(), 'response_draft').value, '保存失败后仍保留');
  await h.findAction('create-task', h.card()).emit('click');
  assert.match(h.card().textContent, /创建任务未确认/);
  assert.doesNotMatch(h.card().textContent, /已关联课题任务/);
  assert.equal(refreshes, 0);
  assert.equal(h.field('check-text').value, unsafe);
});

test('跨课题乱序响应不会替换当前报告，同课题重挂保留草稿和所选子面板', async () => {
  let release;
  const delayed = new Promise(resolve => {release = resolve;});
  const h = harness(({url}) => {
    if (url === CHECKS) return delayed;
    if (url.endsWith('/submission-checks')) return success({items: [{...check, project_id: OTHER, title: '另一个课题的报告'}]});
  });
  const first = h.mount();
  const draft = h.field('check-text');
  draft.value = '\n保留的草稿';
  await draft.emit('input');
  h.field('check-llm').checked = false;
  await h.field('check-llm').emit('change');
  await h.toggle('reb');
  await h.mount(OTHER);
  assert.equal(h.field('check-text').value, '');
  assert.equal(h.panel('check').querySelector('h3').textContent, '另一个课题的报告');
  release(success({items: [check]}));
  await first;
  assert.equal(h.panel('check').querySelector('h3').textContent, '另一个课题的报告');

  await h.mount(PID);
  assert.equal(h.field('check-text').value, draft.value);
  assert.equal(h.field('check-llm').checked, false);
  assert.equal(h.panel('reb').hidden, false);
  assert.equal(h.panel('check').querySelector('h3').textContent, check.title);
  assert.equal(h.calls.filter(call => call.url === CHECKS).length, 1);
});

test('课题工作台挂载第六页，子表单独立提交，创建任务后重读科研任务', async () => {
  const task = {id: 'c'.repeat(32), title: '五种子固定预算对照', task_status: 'pending'};
  const link = {task_id: task.id, title_at_link: task.title, state: 'available', task, run_state: 'none'};
  const linked = {...point, linked_task_id: task.id, status: 'running_exp'};
  let tasks = [];
  const h = harness(({url, method}) => {
    if (url.endsWith('?include_archived=true')) return success({projects: [project(PID)]});
    if (url.startsWith('/api/proactive/task-reminders')) return success({tasks: []});
    if (url === BASE && method === 'GET') return success({project: {...project(PID), tasks}});
    if (url === CHECKS && method === 'POST') return success({check});
    if (url === REBUTTALS) return success({items: [rebuttal]});
    if (url === ITEM + '/create-task' && method === 'POST') {
      tasks = [link];
      return success({task, rebuttal: {...rebuttal, items: [linked, otherPoint]}, item: linked});
    }
  });
  const workbench = new Element();
  h.doc.appendChild(workbench);
  vm.runInContext(script('research-projects'), h.context);
  await h.window.ProjectWorkbench.refresh(workbench);
  const projectButton = workbench.querySelectorAll('[data-rp-action]').find(node => node.dataset.pid === PID);
  await projectButton.emit('click');
  await settle();
  const tabs = workbench.querySelectorAll('[data-rp-section-link]');
  assert.deepEqual(tabs.map(node => node.dataset.rpSectionLink), ['overview', 'plans', 'papers', 'tasks', 'artifacts', 'minimax', 'submission']);
  const stage = h.doc.getElementById('rp-stage');
  assert.equal(stage.value, 'rebuttal');
  assert.equal(stage.children[stage.children.findIndex(node => node.value === 'paper_review') + 1].textContent, '审稿回复 (Rebuttal)');
  await tabs.at(-1).emit('click');
  assert.equal(h.doc.getElementById('rp-section-submission')['aria-labelledby'], tabs.at(-1).id);
  const before = h.calls.length;
  await h.doc.getElementById('sr-panel-check').querySelector('form').emit('submit');
  assert.deepEqual(h.calls.slice(before).map(({url, method}) => [url, method]), [[CHECKS, 'POST']]);

  await h.doc.getElementById('sr-toggle-reb').emit('click');
  await h.findAction('create-task', h.doc.getElementById('sr-panel-reb')).emit('click');
  assert.match(h.doc.getElementById('sr-panel-reb').textContent, /✅ 已关联课题任务/);
  assert.equal(h.doc.getElementById('sr-panel-reb').hidden, false);
  await h.doc.getElementById('rp-tab-tasks').emit('click');
  assert.match(h.doc.getElementById('rp-section-tasks').textContent, /五种子固定预算对照/);
  assert.equal(h.doc.getElementById('rp-tab-tasks')['aria-selected'], 'true');
});
