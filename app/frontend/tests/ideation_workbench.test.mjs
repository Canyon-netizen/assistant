import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = readFileSync(new URL('../js/ideation-workbench.js', import.meta.url), 'utf8');
const css = readFileSync(new URL('../css/ideation-workbench.css', import.meta.url), 'utf8');
const projectsPath = '/api/research-projects';
const matrixPath = '/api/papers/compare-matrix';
const discovery = '/api/discovery';
const ideas = discovery + '/idea-validations';
const seeds = discovery + '/seed-expansions';
const ideaSubmit = discovery + '/idea-validate';
const ideaJobs = ideaSubmit + '/jobs';
const activeJobs = ideaJobs + '?active_only=true';
const seedSubmit = discovery + '/seed-expand';
const date = '2026-11-25T10:15:00+00:00';
const project = {id: 'p/1 & 条件', title: '序列建模 <img>', objective: '对比长期预测；'.repeat(45), status: 'active', revision: 1};
const other = {id: 'p2', title: '第二课题', objective: '探索数据效率', status: 'active', revision: 2};
const projectList = {status: 'ok', projects: [{id: 'old', title: '归档课题', status: 'archived'}, project, other]};
const point = '【判断】长视野规划缺少受控比较 <img>';
const latestMatrix = {matrix_id: 'matrix/2', project_id: project.id, title: '世界模型矩阵', synthesis: [point],
  synthesis_status: 'ok', synthesis_note: '综合判断仍需人工核对。', created_at: date};
const evidence = {title: 'Token World Models', source_url: 'https://example.org/world?lang=zh&v=2'};
const scores = Object.fromEntries(['novelty', 'technical_soundness', 'data_and_baselines', 'compute_and_engineering']
  .map(key => [key, {score: 3, score_type: '红队评估', reason: '证据需复核', evidence: [evidence]}]));
const pivot = {title: '只做短程生成', description: '限制计划长度并比较误差累积。', benefit: '便于控制变量。'};
const savedIdea = {
  validation_id: 'idea/old', title: 'coding world model', verdict: 'pivot', verdict_summary: '先跑小规模对照。',
  verdict_evidence: [evidence], queries: ['hierarchical world model', 'code planning'],
  closest_prior_art: [{...evidence, overlap_level: 'high', overlap_basis: '训练目标相似', evidence_quote: 'evidence excerpt',
    what_already_done: '预测状态序列', delta_from_idea: '没有受控长程对比'}],
  hidden_assumptions: [{assumption: '动作可识别', red_team_challenge: '动作标签可能失真', evidence_clue: '检查标签一致性', evidence: [evidence]}],
  feasibility_audit: scores, kill_test: {goal: '长程规划能否提高成功率', dataset_subset: '100 个样本', baseline: '无检索',
    duration_estimate: '2 小时', pass_criterion: '提高 5%', kill_criterion: '提升低于 1%', minimal_steps: ['划分样本', '运行固定基线']},
  pivot_variants: [pivot], markdown: '# coding world model', degradation_note: '当前仅使用摘要。',
  source_warnings: ['arXiv 本轮超时。'],
};
const newIdea = {...savedIdea, validation_id: 'idea-new', title: '新实验', verdict: 'go', verdict_summary: '可投入小规模实验'};
const oldIdea = {...savedIdea, validation_id: 'idea-earlier', title: '较早的审计', verdict: 'stop'};
const ideaItem = report => ({validation_id: report.validation_id, created_at: date, title: report.title,
  verdict: report.verdict, mode: 'llm', prior_art_count: report.closest_prior_art.length});
const savedSeed = {
  expansion_id: 'seed/old', title: 'Seed Paper', landscape_summary: '已有工作聚焦单步预测。',
  landscape_evidence: [evidence],
  related_papers: [{...evidence, evidence_id: 'E1', relations: ['reference'], relevance_score: 92,
    relevance_reasons: ['方法可比'], in_library: true},
  {title: 'Second Work', evidence_id: 'E2', relation: 'keyword', relevance_score: 65}],
  research_gaps: [{gap: '缺少跨任务误差分析', rationale: '多数研究只报单数据集。', evidence: [evidence]}],
  candidate_directions: ['跨任务对照', '基线复现'].map(title => ({
    title, description: '比较不同数据集', why_now: '基准已发布', entry_hypothesis: '误差与任务长度相关',
    key_baselines: [evidence], suggested_datasets: ['Bench A'],
  })),
  ingestion: {skipped: [{arxiv_id: '2601.12345', reason: '全文暂不可用'}]}, markdown: '# Seed Paper',
};
const seedItem = report => ({expansion_id: report.expansion_id, created_at: date, title: report.title,
  mode: 'fallback', related_count: report.related_papers.length});
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const tick = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
};
const pathFor = (path, id) => path + '/' + encodeURIComponent(id);

function harness(custom = () => null, timers = {setTimeout, clearTimeout}) {
  const doc = new Element('document');
  doc.innerHTML = '<div id="view-ideas"><div id="ideation-workbench"></div></div>';
  doc.getElementById = id => doc.querySelector('#' + id);
  const host = doc.getElementById('ideation-workbench');
  const calls = [], missing = [], designer = [], navigation = [], opened = [], sessions = [], copies = [];
  const listeners = new Map();
  const window = {
    Designer: {setMode: (...args) => designer.push(args)},
    Chat: {setActivity: name => navigation.push(name)},
    ProjectWorkbench: {open: id => opened.push(id)},
    ProjectChat: {start: project => sessions.push(project.id)},
    PaperMatrix: {copyText: content => copies.push(content)},
    addEventListener: (type, handler) => listeners.set(type, handler),
    removeEventListener: type => listeners.delete(type),
  };
  const fetch = async (url, options = {}) => {
    const call = {url, method: options.method || 'GET', body: options.body && JSON.parse(options.body)};
    calls.push(call);
    const override = await custom(call, options.signal);
    if (override) return override;
    if (url === ideaJobs || url === activeJobs) return response({detail: 'Not Found'}, 404);
    if (url === projectsPath) return response(projectList);
    if (url === matrixPath + '?project_id=' + encodeURIComponent(project.id)) {
      return response({items: [latestMatrix, {matrix_id: 'matrix-1', created_at: '2026-11-01'}]});
    }
    if (url === matrixPath + '?project_id=' + encodeURIComponent(other.id)) return response({items: []});
    if (url === pathFor(matrixPath, latestMatrix.matrix_id)) return response(latestMatrix);
    if (url === ideas + '?limit=20') return response({items: [ideaItem(savedIdea), ideaItem(oldIdea)]});
    if (url === pathFor(ideas, savedIdea.validation_id)) return response(savedIdea);
    if (url === pathFor(ideas, oldIdea.validation_id)) return response(oldIdea);
    if (url === seeds + '?limit=20') return response({items: [seedItem(savedSeed)]});
    if (url === pathFor(seeds, savedSeed.expansion_id)) return response(savedSeed);
    missing.push(url);
    throw new Error('未提供响应 ' + url);
  };
  vm.runInContext(source, ensureUtilInContext({window, document: doc, fetch, URL, AbortController, ...timers}));
  const api = window.IdeationWorkbench;
  const el = name => doc.getElementById('iw-' + name);
  const start = api.refresh();
  for (const node of [el('idea-input'), ...host.querySelectorAll('[data-iw-tab]')]) {
    node.focus = () => { doc.activeElement = node; };
  }
  el('idea-input').setSelectionRange = () => {};
  for (const name of ['idea-form', 'seed-form']) {
    const form = el(name);
    form.removeAttribute = key => { delete form[key]; };
  }
  const buttons = (root, action) => root.querySelectorAll('[data-iw-action]').filter(node => node.dataset.iwAction === action);
  return {api, start, missing, el, host, doc, window, listeners, calls, designer, navigation, opened, sessions, copies, buttons};
}

test('读取活跃课题与最新矩阵，矩阵空白起草 Idea，且重复挂载保留草稿', async () => {
  const h = harness();
  await h.start;
  const select = h.el('project-select');
  assert.equal(select.value, project.id);
  assert.deepEqual(select.querySelectorAll('option').map(option => option.textContent), ['不绑定课题', project.title, other.title]);
  const objective = h.el('objective').querySelector('details');
  assert.equal(objective.open, false);
  assert.match(objective.querySelector('summary').textContent, /展开全文/);
  assert.match(objective.querySelector('.iw-objective-preview').textContent, /对比长期预测.*…$/);
  assert.equal(objective.querySelector('p').textContent, project.objective);
  assert.ok(h.calls.some(call => call.url === matrixPath + '?project_id=' + encodeURIComponent(project.id)));
  assert.ok(h.calls.some(call => call.url === pathFor(matrixPath, latestMatrix.matrix_id)));
  assert.ok(h.calls.every(call => call.url !== pathFor(matrixPath, 'matrix-1')));
  const matrix = h.el('matrix');
  assert.ok(matrix.textContent.includes(point));
  assert.match(matrix.textContent, /世界模型矩阵.*综合判断与研究空白/s);
  assert.equal(matrix.querySelector('img'), null);
  await h.el('tab-seed').emit('click');
  const draft = h.buttons(matrix, 'matrix-draft')[0];
  assert.equal(draft.textContent, '基于此空白起草 Idea →');
  await draft.emit('click');
  const input = h.el('idea-input');
  assert.equal(h.doc.activeElement, input);
  assert.ok(input.value.includes(point));
  assert.match(input.value, /世界模型矩阵.*我想检验的假设/s);
  assert.equal(h.el('panel-redteam').hidden, false);
  assert.equal(h.el('panel-seed').hidden, true);
  h.api.mount(h.host);
  await h.api.refresh(h.host);
  assert.equal(h.el('idea-input'), input);
  assert.ok(input.value.includes(point));
  select.value = other.id;
  await select.emit('change');
  assert.match(matrix.textContent, /该课题还没有对比矩阵/);
  await h.buttons(matrix, 'matrix-library')[0].emit('click');
  assert.deepEqual(h.opened, [other.id]);
  select.value = '';
  await select.emit('change');
  await h.api.refresh(h.host);
  assert.equal(select.value, '');
  assert.equal(matrix.textContent, '');
  assert.deepEqual(h.missing, []);
});

test('自动打开最新审计，展示三层内容、完整证伪实验和调整方案', async () => {
  const h = harness();
  await h.start;
  const history = h.el('idea-history');
  const latest = h.buttons(history, 'history')[0];
  assert.match(latest.textContent, /coding world model.*🟡 先验证或调整.*1 篇先行工作/s);
  assert.match(latest.textContent, /2026/);
  assert.equal(latest['aria-current'], 'true');
  const result = h.el('idea-result');
  assert.match(result.textContent, /🟡 先验证或调整.*先跑小规模对照.*当前仅使用摘要.*arXiv 本轮超时/s);
  assert.match(result.textContent, /hierarchical world model/);
  assert.match(result.querySelector('table').textContent, /论文重叠度已有工作与 Idea 的差异.*Token World Models.*训练目标相似.*预测状态序列.*没有受控长程对比/s);
  assert.match(result.textContent, /动作可识别.*动作标签可能失真.*检查标签一致性/s);
  assert.match(result.textContent, /新颖性.*3\/5.*技术可靠性.*数据与基线.*算力与工程/s);
  assert.match(result.textContent, /Kill-Test.*验证目标.*数据子集.*100 个样本.*对照基线.*预计用时.*通过条件.*终止条件.*最小步骤.*运行固定基线/s);
  assert.match(result.textContent, /可试的调整方案.*只做短程生成/s);
  assert.equal(h.buttons(result, 'build').length, 0);
  await h.buttons(result, 'pivot')[0].emit('click');
  assert.equal(h.el('idea-input').value, pivot.title + '\n\n' + pivot.description);
  assert.equal(h.doc.activeElement, h.el('idea-input'));
  await h.buttons(result, 'copy')[0].emit('click');
  assert.deepEqual(h.copies, [savedIdea.markdown]);
  await h.buttons(history, 'history')[1].emit('click');
  assert.match(result.textContent, /🔴 建议止损.*较早的审计/s);
  assert.equal(latest['aria-current'], 'false');
});

test('提交 Idea 使用真实请求字段，保存后刷新历史并可将 go 报告转为课题', async () => {
  const pending = deferred();
  let submitted = false;
  const buildPath = pathFor(ideas, newIdea.validation_id) + '/build-project';
  const h = harness(({url}) => {
    if (url === ideaSubmit) {
      submitted = true;
      return pending.promise;
    }
    if (url === ideas + '?limit=20' && submitted) return response({items: [ideaItem(newIdea), ideaItem(savedIdea)]});
    if (url === buildPath) return response({project, direction_status: 'draft', added_papers: ['p'], skipped_papers: [], warnings: []});
    return null;
  });
  await h.start;
  const form = h.el('idea-form');
  const submit = h.el('idea-submit');
  assert.equal(h.el('idea-online').checked, true);
  assert.equal(h.el('idea-llm').checked, true);
  for (const [name, text] of Object.entries({input: ' 新实验假设 ', venue: ' NeurIPS 2027 ', compute: ' 8xA100 ', constraints: ' 无额外标注 '})) {
    h.el('idea-' + name).value = text;
  }
  h.el('idea-online').checked = false;
  const run = form.emit('submit');
  await tick();
  assert.equal(submit.disabled, true);
  assert.match(h.el('idea-status').textContent, /正在检索并分析/);
  await form.emit('submit');
  assert.deepEqual(h.calls.filter(call => call.url === ideaSubmit), [{
    url: ideaSubmit, method: 'POST', body: {idea: '新实验假设', target_venue: 'NeurIPS 2027', compute_budget: '8xA100',
      constraints: '无额外标注', online_search: false, use_llm: true},
  }]);
  pending.resolve(response(newIdea));
  await run;
  assert.equal(submit.disabled, false);
  assert.match(h.el('idea-status').textContent, /报告已保存/);
  const result = h.el('idea-result');
  assert.match(result.textContent, /🟢 可以立项.*新实验.*可投入小规模实验/s);
  assert.match(h.el('idea-history').textContent, /新实验.*🟢 可以立项/s);
  assert.equal(h.calls.filter(call => call.url === ideas + '?limit=20').length, 2);
  h.el('idea-ingest-missing').checked = false;
  await h.buttons(result, 'build')[0].emit('click');
  assert.deepEqual(h.calls.find(call => call.url === buildPath),
    {url: buildPath, method: 'POST', body: {auto_ingest_missing: false}});
  assert.match(result.textContent, /已建立课题.*已挂架 1 篇/s);
});

test('Idea 审计携带显式选中的课题，切回不绑定后省略课题号', async () => {
  const h = harness(({url}) => url === ideaSubmit ? response(newIdea) : null);
  await h.start;
  const select = h.el('project-select');
  select.value = other.id;
  await select.emit('change');
  h.el('idea-input').value = '验证课题文献架的机制';
  await h.el('idea-form').emit('submit');
  select.value = '';
  await select.emit('change');
  await h.el('idea-form').emit('submit');
  const [bound, unbound] = h.calls.filter(call => call.url === ideaSubmit);
  assert.equal(bound.body.project_id, other.id);
  assert.equal(Object.hasOwn(unbound.body, 'project_id'), false);
});

test('读取拓文历史、打开报告、转送研究空白并按勾选论文建课题', async () => {
  const buildPath = pathFor(seeds, savedSeed.expansion_id) + '/build-project';
  const h = harness(({url}) => url === buildPath
    ? response({project: other, direction_status: 'active', added_papers: ['p'], warnings: ['反馈暂缺']})
    : null);
  await h.start;
  await h.el('tab-seed').emit('click');
  const history = h.el('seed-history');
  assert.match(history.textContent, /Seed Paper.*2 篇相关论文/s);
  await h.buttons(history, 'history')[0].emit('click');
  assert.equal(h.calls.filter(call => call.url === pathFor(seeds, savedSeed.expansion_id)).length, 2);
  const result = h.el('seed-result');
  assert.match(result.textContent, /已有工作聚焦单步预测.*Token World Models.*缺少跨任务误差分析.*候选研究方向/s);
  result.querySelectorAll('[data-iw-paper]')[0].checked = false;
  h.el('seed-ingest-missing').checked = true;
  h.el('seed-activate').checked = true;
  const build = h.buttons(result, 'build')[1];
  await build.emit('click');
  assert.deepEqual(h.calls.find(call => call.url === buildPath), {url: buildPath, method: 'POST',
    body: {direction_index: 1, paper_ids: ['E2'], auto_ingest_missing: true, activate_direction: true}});
  assert.equal(build.disabled, true);
  const statuses = result.querySelectorAll('[data-iw-build-status]');
  assert.equal(statuses[0].textContent, '');
  assert.match(statuses[1].textContent, /已建立课题.*方向已激活.*反馈暂缺/s);
  await h.buttons(result, 'copy')[0].emit('click');
  assert.deepEqual(h.copies, [savedSeed.markdown]);
  const transfer = h.buttons(result, 'seed-draft')[0];
  assert.equal(transfer.textContent, '把此空白送去红队验证 →');
  await transfer.emit('click');
  assert.match(h.el('idea-input').value, /Seed Paper.*缺少跨任务误差分析/);
  assert.equal(h.el('panel-redteam').hidden, false);
  assert.equal(h.el('tab-redteam')['aria-selected'], 'true');
  assert.equal(h.el('panel-seed').hidden, true);
  assert.equal(h.doc.activeElement, h.el('idea-input'));
});

test('拓文提交只发送所选种子键，并且仅在入库时请求正文', async () => {
  const h = harness(({url}) => url === seedSubmit ? response(savedSeed) : null);
  await h.start;
  const form = h.el('seed-form');
  const ingest = h.el('seed-ingest');
  const fulltext = h.el('seed-fulltext');
  assert.equal(fulltext.disabled, true);
  ingest.checked = true;
  await ingest.emit('change');
  assert.equal(fulltext.disabled, false);
  fulltext.checked = true;
  h.el('seed-kind').value = 'paper_id';
  h.el('seed-input').value = ' local-paper ';
  h.el('seed-llm').checked = false;
  await form.emit('submit');
  ingest.checked = false;
  await ingest.emit('change');
  await form.emit('submit');
  assert.deepEqual(h.calls.filter(call => call.url === seedSubmit).map(call => call.body), [
    {paper_id: 'local-paper', auto_ingest: true, fetch_fulltext: true, use_llm: false},
    {paper_id: 'local-paper', auto_ingest: false, fetch_fulltext: false, use_llm: false},
  ]);
  assert.equal(h.calls.filter(call => call.url === seeds + '?limit=20').length, 3);
  assert.match(h.el('seed-result').textContent, /缺少跨任务误差分析/);
});

test('Designer 显示课题背景、启动模式并提供新建课题会话入口', async () => {
  const h = harness();
  await h.start;
  await h.el('tab-redteam').emit('keydown', {key: 'End'});
  const panel = h.el('panel-designer');
  assert.equal(panel.hidden, false);
  assert.equal(h.doc.activeElement, h.el('tab-designer'));
  assert.match(panel.textContent, /架构、实验计划和消融设计.*个人评分.*序列建模.*研究目标/s);
  assert.equal(panel.querySelector('img'), null);
  await h.buttons(panel, 'designer')[0].emit('click');
  assert.equal(h.designer[0][0], true);
  assert.equal(h.designer[0][1].projectId, project.id);
  assert.deepEqual(h.navigation, ['chat']);
  await h.buttons(panel, 'project-chat')[0].emit('click');
  assert.deepEqual(h.sessions, [project.id]);
  const select = h.el('project-select');
  select.value = '';
  await select.emit('change');
  assert.equal(h.buttons(panel, 'project-chat').length, 0);
  await h.buttons(panel, 'designer')[0].emit('click');
  assert.deepEqual(h.designer.at(-1), [true]);
});

test('转义证据和先行工作，屏蔽危险协议与含凭据链接', async () => {
  const unsafe = [
    {title: '<img src=x onerror=alert(1)>', url: 'javascript:alert(1)'},
    {title: 'Data paper', source_url: 'data:text/html,unsafe'},
    {title: 'Credential paper', source_url: 'https://alice:secret@example.org/paper'},
    {title: 'Relative paper', source_url: '/local'},
  ];
  const h = harness(({url}) => url === pathFor(ideas, savedIdea.validation_id)
    ? response({...savedIdea, verdict_summary: '<script>bad()</script>', verdict_evidence: [...unsafe, evidence],
      closest_prior_art: [...unsafe, ...savedIdea.closest_prior_art]})
    : null);
  await h.start;
  const result = h.el('idea-result');
  assert.equal(result.querySelector('img'), null);
  assert.equal(result.querySelector('script'), null);
  assert.match(result.textContent, /<img src=x onerror=alert\(1\)>.*Data paper.*Credential paper.*Relative paper/s);
  const links = result.querySelectorAll('a');
  assert.ok(links.length >= 2);
  for (const link of links) {
    assert.equal(link.href, evidence.source_url);
    assert.equal(link.target, '_blank');
    assert.equal(link.rel, 'noopener noreferrer');
  }
});

test('矩阵、审计历史、报告与提交的错误独立显示，其余入口继续运行', async () => {
  const h = harness(({url}) => {
    if (url.startsWith(matrixPath)) return response({detail: '<img> 矩阵存储离线'}, 503);
    if (url === ideas + '?limit=20') return response({detail: '审计历史离线'}, 503);
    if (url === pathFor(seeds, savedSeed.expansion_id)) return response({detail: '拓文报告不可用'}, 503);
    if (url === ideaSubmit) return response({detail: '模型不可用'}, 503);
    return null;
  });
  await h.start;
  assert.match(h.el('matrix').textContent, /对比矩阵读取失败。<img> 矩阵存储离线/);
  assert.equal(h.el('matrix').querySelector('img'), null);
  assert.match(h.el('idea-history-status').textContent, /历史记录读取失败。审计历史离线/);
  assert.match(h.el('seed-history').textContent, /Seed Paper/);
  assert.match(h.el('seed-status').textContent, /保存的报告读取失败。拓文报告不可用/);
  h.el('idea-input').value = '可以尝试提交';
  await h.el('idea-form').emit('submit');
  assert.match(h.el('idea-status').textContent, /分析失败。模型不可用/);
  assert.equal(h.el('idea-submit').disabled, false);
  await h.el('tab-designer').emit('click');
  await h.buttons(h.el('panel-designer'), 'designer')[0].emit('click');
  assert.equal(h.designer[0][0], true);
});

test('较早的矩阵与审计明细响应无法覆盖最新选择', async () => {
  const delayedMatrix = deferred(), delayedIdea = deferred();
  const h = harness(({url}) => {
    if (url === pathFor(matrixPath, latestMatrix.matrix_id)) return delayedMatrix.promise;
    if (url === pathFor(ideas, savedIdea.validation_id)) return delayedIdea.promise;
    return null;
  });
  await tick();
  assert.ok(h.calls.some(call => call.url === pathFor(matrixPath, latestMatrix.matrix_id)));
  assert.ok(h.calls.some(call => call.url === pathFor(ideas, savedIdea.validation_id)));
  const select = h.el('project-select');
  select.value = other.id;
  await select.emit('change');
  await h.buttons(h.el('idea-history'), 'history')[1].emit('click');
  delayedMatrix.resolve(response(latestMatrix));
  delayedIdea.resolve(response(savedIdea));
  await h.start;
  assert.match(h.el('matrix').textContent, /该课题还没有对比矩阵/);
  assert.doesNotMatch(h.el('matrix').textContent, /世界模型矩阵/);
  assert.match(h.el('idea-result').textContent, /较早的审计/);
  assert.doesNotMatch(h.el('idea-result').textContent, /coding world model/);
});

test('初次读取课题失败时历史仍可用，刷新可恢复且保留草稿', async () => {
  let projectLoads = 0;
  const h = harness(({url}) => url === projectsPath && ++projectLoads === 1
    ? response({detail: '课题存储离线'}, 503)
    : null);
  await h.start;
  assert.match(h.el('project-status').textContent, /活跃课题读取失败。课题存储离线/);
  assert.match(h.el('idea-result').textContent, /coding world model/);
  assert.match(h.el('seed-result').textContent, /Seed Paper/);
  h.el('idea-input').value = '保留这个草稿';
  await h.api.refresh();
  assert.equal(h.el('project-status').textContent, '');
  assert.equal(h.el('project-select').value, project.id);
  assert.match(h.el('matrix').textContent, /世界模型矩阵/);
  assert.equal(h.el('idea-input').value, '保留这个草稿');
});

test('提交完成时刷新历史，保留提交后手动切换的审计明细', async () => {
  const pending = deferred();
  let saved = false;
  const h = harness(({url}) => {
    if (url === ideaSubmit) return pending.promise;
    if (url === ideas + '?limit=20' && saved) {
      return response({items: [ideaItem(newIdea), ideaItem(savedIdea), ideaItem(oldIdea)]});
    }
    return null;
  });
  await h.start;
  h.el('idea-input').value = '新实验假设';
  const run = h.el('idea-form').emit('submit');
  await tick();
  await h.buttons(h.el('idea-history'), 'history')[1].emit('click');
  saved = true;
  pending.resolve(response(newIdea));
  await run;
  assert.match(h.el('idea-result').textContent, /较早的审计/);
  assert.doesNotMatch(h.el('idea-result').textContent, /可投入小规模实验/);
  assert.match(h.el('idea-history').textContent, /新实验/);
  assert.equal(h.buttons(h.el('idea-history'), 'history')[2]['aria-current'], 'true');
});

test('构思优先跳过较新的预览矩阵，一键草案使用研究目标和深度矩阵首条空白', async () => {
  const preview = {matrix_id: 'preview', title: '仅预览', mode: 'extractive_preview', has_synthesis: false};
  const h = harness(({url}) => {
    if (url === matrixPath + '?project_id=' + encodeURIComponent(project.id)) {
      return response({items: [preview, {...latestMatrix, has_synthesis: true, synthesis_count: 1}]});
    }
    if (url === ideaSubmit) return response(newIdea);
    return null;
  });
  await h.start;
  assert.match(h.el('matrix').textContent, /已优先载入最近一份深度对比矩阵（跳过较新的纯预览矩阵）/);
  assert.ok(h.el('matrix').textContent.includes(point));
  assert.ok(h.calls.every(call => call.url !== pathFor(matrixPath, preview.matrix_id)));
  await h.buttons(h.el('idea-form'), 'autofill-idea')[0].emit('click');
  assert.ok(h.el('idea-input').value.includes(project.objective));
  assert.ok(h.el('idea-input').value.includes(point));
  assert.match(h.el('idea-draft-status').textContent, /可编辑后提交/);
  await h.el('idea-form').emit('submit');
  assert.equal(h.calls.find(call => call.url === ideaJobs).body.project_id, project.id);
});

test('矩阵桥接跨课题预填多条洞察，并在提交时保留来源课题', async () => {
  const h = harness(({url}) => url === ideaSubmit ? response(newIdea) : null);
  await h.start;
  await h.el('tab-seed').emit('click');
  const matrix = {project_id: other.id, title: '另一课题的矩阵', synthesis: ['待验证空白', '需要补齐的证据']};
  assert.equal(h.api.draftFromMatrix(other.id, matrix), true);
  assert.equal(h.el('project-select').value, other.id);
  assert.deepEqual(h.navigation, ['ideas']);
  assert.equal(h.el('panel-redteam').hidden, false);
  assert.match(h.el('idea-input').value, /另一课题的矩阵.*待验证空白.*需要补齐的证据/s);
  await h.el('idea-form').emit('submit');
  assert.equal(h.calls.find(call => call.url === ideaJobs).body.project_id, other.id);
});

test('归档矩阵在活跃课题加载前后均保留洞察并以不绑定模式提交', async () => {
  for (const alreadyLoaded of [true, false]) {
    const projects = deferred();
    const h = harness(({url}) => {
      if (url === projectsPath) return projects.promise;
      if (url === ideaSubmit) return response(newIdea);
      return null;
    });
    if (alreadyLoaded) {
      projects.resolve(response(projectList));
      await h.start;
      assert.equal(h.el('project-select').value, project.id);
    }
    const matrix = {project_id: 'old', title: '归档矩阵', synthesis: ['留存洞察']};
    assert.equal(h.api.draftFromMatrix('old', matrix), true);
    if (!alreadyLoaded) {
      assert.match(h.el('idea-draft-status').textContent, /正在核对来源课题/);
      projects.resolve(response(projectList));
      await h.start;
    }
    assert.equal(h.el('project-select').value, '');
    assert.equal(h.el('idea-draft-status').textContent, '来源课题已归档，当前草案将以非绑定课题模式起草');
    assert.match(h.el('idea-input').value, /归档矩阵.*留存洞察/s);
    assert.ok(h.calls.every(call => call.url !== matrixPath + '?project_id=old'));
    await h.el('idea-form').emit('submit');
    assert.equal(Object.hasOwn(h.calls.find(call => call.url === ideaJobs).body, 'project_id'), false);
  }
});

function jobClock() {
  const pending = new Map();
  return {
    timers: {
      setTimeout(callback, delay) {
        const id = Symbol();
        pending.set(id, {callback, delay});
        return id;
      },
      clearTimeout(id) { pending.delete(id); },
    },
    count: delay => [...pending.values()].filter(timer => timer.delay === delay).length,
    fire(delay) {
      const matches = [...pending].filter(([, timer]) => timer.delay === delay);
      assert.equal(matches.length, 1);
      const [[id, {callback}]] = matches;
      pending.delete(id);
      return callback();
    },
  };
}

const ideaJob = {job_id: 'job-1', status: 'running', project_id: null, stage: 'queued',
  stage_label: '已排队，准备启动红队审计…', progress: 5, elapsed_s: 0};
const jobPath = pathFor(ideaJobs, ideaJob.job_id);
const stage = (name, progress, elapsed_s) => response({...ideaJob, stage: name, stage_label: '正在审计…', progress, elapsed_s});

for (const timeout of [true, false]) {
  test(`任务创建${timeout ? '超时' : '连接中断'}后先查询活动任务，确认后台已启动则继续轮询`, async () => {
    const clock = jobClock();
    const recovery = deferred();
    let postSignal, activeReads = 0;
    const h = harness(({url}, signal) => {
      if (url === activeJobs) return ++activeReads === 1 ? response({items: []}) : recovery.promise;
      if (url === ideaJobs) {
        postSignal = signal;
        if (!timeout) throw new TypeError('网络连接中断');
        return new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('已中止'))));
      }
      if (url === jobPath) return stage('red_team', 75, 22);
      return null;
    }, clock.timers);
    await h.start;
    h.el('idea-input').value = '创建回执可能丢失';
    const submitted = h.el('idea-form').emit('submit');
    if (timeout) {
      assert.equal(clock.count(15000), 1);
      clock.fire(15000);
      assert.equal(postSignal.aborted, true);
    }
    await tick();
    assert.equal(activeReads, 2);
    assert.equal(h.el('idea-submit').disabled, true);
    await h.el('idea-form').emit('submit');
    recovery.resolve(response({items: [
      {...ideaJob, job_id: 'unrelated', project_id: other.id},
      {...ideaJob, stage: 'search', progress: 45},
    ]}));
    await submitted;
    assert.equal(h.calls.filter(call => call.url === ideaJobs).length, 1);
    assert.ok(h.calls.every(call => call.url !== ideaSubmit));
    assert.equal(h.el('idea-submit').disabled, true);
    assert.equal(h.el('idea-progress').hidden, false);
    assert.equal(h.el('idea-progress-bar').value, 45);
    await clock.fire(1500);
    assert.equal(h.el('idea-progress-bar').value, 75);
    h.api.unmount(h.host);
    assert.equal(clock.count(1500) + clock.count(15000), 0);
  });
}

test('创建失败且活动列表无同课题任务时显示原错误并解锁', async () => {
  let activeReads = 0;
  const h = harness(({url}) => {
    if (url === activeJobs) return response({items: ++activeReads === 1 ? [] : [ideaJob]});
    if (url === ideaJobs) throw new TypeError('网络连接中断');
    return null;
  });
  await h.start;
  await h.el('project-select').emit('change');
  h.el('idea-input').value = '已绑定的课题实验';
  await h.el('idea-form').emit('submit');
  assert.equal(activeReads, 2);
  assert.equal(h.el('idea-submit').disabled, false);
  assert.equal(h.el('idea-progress').hidden, true);
  assert.match(h.el('idea-status').textContent, /网络连接中断/);
});

test('异步红队显示三步与百分比及耗时，取消时清理轮询', async () => {
  const clock = jobClock();
  const stages = [stage('decompose', 15, 2), stage('search', 45, 16.8), stage('red_team', 75, 45), stage('saving', 95, 70)];
  const h = harness(({url}) => {
    if (url === ideaJobs) return response(ideaJob, 202);
    if (url === jobPath) return stages.shift();
    if (url === jobPath + '/cancel') return response({...ideaJob, status: 'cancelled'});
    return null;
  }, clock.timers);
  await h.start;
  h.el('idea-input').value = '异步验证实验';
  await h.el('idea-form').emit('submit');
  const progress = h.el('idea-progress');
  assert.equal(progress.hidden, false);
  assert.equal(progress.querySelectorAll('li').length, 3);
  assert.equal(h.el('idea-progress-bar').value, 5);
  assert.equal(h.el('idea-submit').disabled, true);
  await clock.fire(1500);
  assert.equal(h.el('idea-step-0')['aria-current'], 'step');
  await clock.fire(1500);
  assert.match(h.el('idea-step-0').textContent, /^✓/);
  assert.equal(h.el('idea-step-1')['aria-current'], 'step');
  assert.match(h.el('idea-progress-label').textContent, /45%.*已用时 16 秒/);
  await clock.fire(1500);
  assert.equal(h.el('idea-step-2')['aria-current'], 'step');
  await clock.fire(1500);
  assert.ok(progress.querySelectorAll('li').every(step => step.dataset.state === 'done'));
  assert.equal(h.el('idea-progress-bar').value, 95);
  await h.el('idea-cancel').emit('click');
  assert.ok(h.calls.some(call => call.url === jobPath + '/cancel' && call.method === 'POST'));
  assert.ok(h.calls.every(call => call.url !== ideaSubmit));
  assert.match(h.el('idea-status').textContent, /已取消红队验证/);
  assert.equal(progress.hidden, true);
  assert.equal(h.el('idea-submit').disabled, false);
  assert.equal(clock.count(1500) + clock.count(15000), 0);
});

test('挂载恢复活动任务，切走中止轮询，回到构思后显示完成报告', async () => {
  const clock = jobClock();
  let pollingSignal;
  let polls = 0;
  const h = harness(({url}, signal) => {
    if (url === activeJobs) return response({items: [ideaJob]});
    if (url !== jobPath) return null;
    if (++polls === 1) {
      pollingSignal = signal;
      return new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('已中止'))));
    }
    return response({...ideaJob, status: 'done', validation_id: newIdea.validation_id, report: newIdea});
  }, clock.timers);
  await h.start;
  assert.equal(h.el('idea-progress').hidden, false);
  assert.equal(h.calls.filter(call => call.url === activeJobs).length, 1);
  const poll = clock.fire(1500);
  assert.equal(clock.count(15000), 1);
  h.listeners.get('activity-changed')({detail: {name: 'chat'}});
  assert.equal(pollingSignal.aborted, true);
  assert.equal(clock.count(1500) + clock.count(15000), 0);
  await poll;
  h.listeners.get('activity-changed')({detail: {name: 'ideas'}});
  await clock.fire(1500);
  assert.equal(h.el('idea-progress').hidden, true);
  assert.match(h.el('idea-result').textContent, /可投入小规模实验/);
  assert.match(h.el('idea-status').textContent, /分析完成，报告已保存/);
  h.api.unmount(h.host);
  assert.equal(clock.count(1500) + clock.count(15000), 0);
  assert.equal(h.listeners.has('activity-changed'), false);
});

test('进度请求 15 秒超时，连续五次失败后停轮询，可重试并在销毁时清理定时器', async () => {
  const clock = jobClock();
  let polls = 0;
  const h = harness(({url}, signal) => {
    if (url === activeJobs) return response({items: [ideaJob]});
    if (url !== jobPath) return null;
    const count = ++polls;
    if (count === 1) return new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('已中止'))));
    if (count <= 5) throw new Error('离线');
    return stage('search', 45, 30);
  }, clock.timers);
  await h.start;
  const pending = clock.fire(1500);
  clock.fire(15000);
  await pending;
  assert.match(h.el('idea-status').textContent, /请求超时/);
  for (let i = 0; i < 4; i++) await clock.fire(1500);
  assert.match(h.el('idea-status').textContent, /已暂停轮询/);
  assert.equal(clock.count(1500), 0);
  assert.equal(h.el('idea-retry').hidden, false);
  await h.el('idea-retry').emit('click');
  assert.equal(h.el('idea-progress-bar').value, 45);
  assert.equal(h.el('idea-retry').hidden, true);
  assert.equal(clock.count(1500), 1);
  h.api.unmount(h.host);
  assert.equal(clock.count(1500), 0);
});

test('红队任务业务 404、422 和 429 直接报错，通用 404 和 405 才回退同步', async () => {
  for (const [code, detail, fallback] of [
    [404, '科研项目不存在', false], [422, '项目信息无效', false], [429, '红队审计已满', false],
    [404, 'Not Found', true], [404, null, true], [405, 'Method Not Allowed', true],
  ]) {
    const h = harness(({url}) => {
      if (url === ideaJobs) return response({detail}, code);
      if (url === ideaSubmit) return response(newIdea);
      return null;
    });
    await h.start;
    h.el('idea-input').value = '检查异步接口';
    await h.el('idea-form').emit('submit');
    assert.equal(h.calls.some(call => call.url === ideaSubmit), fallback);
    assert.equal(h.calls.filter(call => call.url === activeJobs).length, 1);
    assert.ok(h.el('idea-status').textContent.includes(fallback ? '分析完成' : detail));
  }
});

test('带红队报告讨论时预填判定、假设与 Kill-Test，按报告绑定进入课题或普通对话', async () => {
  const report = {...savedIdea, project_id: project.id};
  const h = harness(({url}) => url === pathFor(ideas, savedIdea.validation_id) ? response(report) : null);
  await h.start;
  h.doc.insertAdjacentHTML('beforeend', '<textarea id="input"></textarea>');
  const input = h.doc.getElementById('input');
  input.value = '之前的草稿';
  const calls = [];
  h.window.ProjectChat.start = (...args) => calls.push(args);
  await h.buttons(h.el('idea-result'), 'discuss-report')[0].emit('click');
  assert.equal(calls[0][0].id, project.id);
  assert.equal(calls[0][1], null);
  assert.match(calls[0][2], /先跑小规模对照.*动作可识别.*Kill-Test.*提升低于 1%/s);
  assert.equal(input.value, calls[0][2]);
  const pending = deferred();
  const chat = h.window.Chat;
  chat.currentSessionId = '其他课题会话';
  chat.createNewSession = async () => {
    await pending.promise;
    chat.currentSessionId = '新普通会话';
    return chat.currentSessionId;
  };
  await h.buttons(h.el('idea-history'), 'history')[1].emit('click');
  const opened = h.buttons(h.el('idea-result'), 'discuss-report')[0].emit('click');
  assert.equal(input.value, calls[0][2]);
  assert.equal(chat.currentSessionId, '其他课题会话');
  pending.resolve();
  await opened;
  assert.equal(chat.currentSessionId, '新普通会话');
  assert.equal(calls.length, 1);
  assert.match(input.value, /较早的审计.*建议止损.*Kill-Test/s);
});

test('归档报告在流式输出中或普通会话创建失败时保留原输入', async () => {
  const report = {...savedIdea, project_id: 'old'};
  const h = harness(({url}) => url === pathFor(ideas, savedIdea.validation_id) ? response(report) : null);
  await h.start;
  h.doc.insertAdjacentHTML('beforeend', '<textarea id="input">原课题草稿</textarea>');
  const input = h.doc.getElementById('input');
  const host = h.el('idea-result');
  const discuss = h.buttons(host, 'discuss-report')[0];
  const status = host.querySelector('[data-iw-report-status]');
  let projects = 0, created = 0;
  h.window.ProjectChat.start = () => { projects++; };
  const chat = h.window.Chat;
  chat.currentSessionId = '原课题';
  chat.isStreaming = true;
  chat.createNewSession = async () => { created++; };
  await discuss.emit('click');
  assert.match(status.textContent, /请先停止当前生成/);
  assert.equal(created, 0);
  assert.equal(input.value, '原课题草稿');
  chat.isStreaming = false;
  await discuss.emit('click');
  assert.match(status.textContent, /未能确认已打开新普通会话/);
  assert.equal(created, 1);
  assert.equal(input.value, '原课题草稿');
  chat.createNewSession = async () => {
    chat.currentSessionId = '普通会话';
    return chat.currentSessionId;
  };
  await discuss.emit('click');
  assert.equal(projects, 0);
  assert.match(input.value, /先跑小规模对照.*Kill-Test/s);
});

test('CSS 规则括号平衡，三个文件均使用 LF', () => {
  let depth = 0;
  for (const char of css) {
    if (char === '{') depth++;
    if (char === '}') assert.ok(--depth >= 0);
  }
  assert.equal(depth, 0);
  for (const content of [source, css, readFileSync(new URL(import.meta.url), 'utf8')]) {
    assert.equal(content.includes(String.fromCharCode(13)), false);
  }
  assert.match(css, /@media \(max-width: 1024px\)/);
});
