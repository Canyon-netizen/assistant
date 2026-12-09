import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {Element, walk} from './helpers/workflow-dom.mjs';
import {harness as studioHarness, settle} from './helpers/studio-shell.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const modules = [
  'group-meeting', 'proactive-client', 'project-papers', 'latex-audit',
  'paper-studio', 'research-discovery', 'reading-workbench', 'ideation-workbench',
  'code-workbench', 'gpu-cluster', 'paper-figure-studio', 'submission-rebuttal',
];
const script = name => new URL(`../js/${name}.js`, import.meta.url);
const projectsPath = '/api/research-projects';
const project = {id: 'proj-1', title: '序列预测', status: 'active', revision: 1};
const second = {id: 'proj-2', title: '数据效率', status: 'active', revision: 1};
const projects = [{id: 'archived', title: '已归档', status: 'archived'}, project, second];
const projectPath = projectsPath + '/' + project.id;
const paper = {id: 'p1', title: 'Sequence Prediction', abstract: 'A controlled comparison.'};
const plain = value => JSON.parse(JSON.stringify(value));

// 补齐 DOM 装置中动态 select、文本节点与 closest 的选择器列表。
Object.defineProperty(Element.prototype, 'options', {get() { return this.children; }});
Element.prototype.closest = function (selector) {
  const choices = selector.split(',').map(part => part.trim());
  for (let node = this; node; node = node.parentNode) {
    if (choices.some(choice => node.matches(choice))) return node;
  }
  return null;
};

function page(markup, answer, existing) {
  const document = existing?.document ?? new Element('document');
  if (!existing) {
    document.innerHTML = '<head></head><body>' + markup + '</body>';
    document.head = document.querySelector('head');
    document.body = document.querySelector('body');
    document.hidden = true;
    document.readyState = 'loading';
    document.getElementById = id => document.querySelector('#' + id);
    document.createElement = tag => new Element(tag);
  }
  document.createTextNode = text => Object.assign(document.createElement('#text'), {textContent: text});
  const window = existing?.window ?? new Element('window');
  window.setInterval ??= () => {};
  const calls = [];
  const context = ensureUtilInContext(vm.createContext({
    window, document, URL, AbortController, console, setTimeout, clearTimeout,
    async fetch(url, {method = 'GET', body} = {}) {
      const call = {url, method, body: body === undefined ? undefined : JSON.parse(body)};
      calls.push(call);
      const data = await answer(call);
      if (data === undefined) throw Error('未提供测试响应 ' + method + ' ' + url);
      return {ok: true, status: 200, json: async () => structuredClone(data)};
    },
  }));
  const load = (...names) => {
    for (const name of names) {
      vm.runInContext(readFileSync(script(name), 'utf8'), context, {filename: name + '.js'});
    }
  };
  return {document, window, calls, load, el: document.getElementById};
}

function find(root, selector) {
  const control = root.querySelector(selector);
  assert.ok(control, selector);
  return control;
}

function labeled(root, label, tag = 'button') {
  const control = root.querySelectorAll(tag).find(node => node.textContent.trim() === label);
  assert.ok(control, label);
  return control;
}

function observe(api, key) {
  const calls = [];
  const original = api[key];
  api[key] = function (...args) {
    calls.push(args);
    return original.apply(this, args);
  };
  return calls;
}

const packetPath = '/api/group-meeting/packet';
const pptxPath = '/api/group-meeting/pptx';
const historyUrls = id => [packetPath + 's', pptxPath].map(path => path + '?project_id=' + id + '&limit=20');

function meetingAnswer({url, method, body}) {
  if (url === projectsPath) return {projects};
  const [path, query] = url.split('?');
  const id = new URLSearchParams(query).get('project_id');
  const created_at = '2026-11-28T10:30:00Z';
  if (path === packetPath + 's' && id) {
    return {items: [{packet_id: 'packet-' + id, project_id: id, paper_ids: [], title: '历史汇报 ' + id, created_at}]};
  }
  if (path === pptxPath && id) {
    return {items: [{deck_id: 'deck-' + id, project_id: id, title: '历史幻灯片 ' + id, slide_count: 1, revision: 1, created_at}]};
  }
  if (method === 'POST' && url === packetPath) {
    return {
      packet_id: 'new-packet', project_id: body.project_id, title: '本次汇报 ' + body.project_id,
      papers: [], time_plan: {total_minutes: 10},
      verification_scope: {window: '所选论文', sources: [], gaps: [], paper_count: 0},
    };
  }
  if (method === 'POST' && url === pptxPath + '/generate') {
    return {deck: {
      deck_id: 'new-deck', project_id: body.project_id, title: '本次幻灯片 ' + body.project_id,
      output_path: '/output/meeting.pptx', revision: 1, slide_count: 1, slides_summary: [], deck_plan: {},
      qa_report: {passed: true, overlaps: [], out_of_bounds: [], dense_slides: [], leftover_placeholders: []},
    }};
  }
}

function assertHistory(root, id) {
  for (const [kind, prefix] of [['packets', 'packet-'], ['pptx', 'deck-']]) {
    const history = find(root, `[data-gm-history="${kind}"]`);
    assert.deepEqual(history.options.map(option => option.value), ['', prefix + id]);
  }
}

test('组会课题选择器过滤归档，切换历史并恢复已生成的汇报', async () => {
  const h = page('<div id="host"></div>', meetingAnswer);
  const root = h.el('host');
  h.load('group-meeting');
  await h.window.GroupMeeting.mount(root, null, [], {showProjectPicker: true});
  await settle();

  const picker = find(root, '[data-gm-project-picker]');
  assert.equal(picker.tag, 'select');
  assert.equal(picker.disabled, false);
  assert.deepEqual(picker.options.map(option => [option.value, option.textContent]),
    [[project.id, project.title], [second.id, second.title]]);
  assert.equal(picker.value, project.id);
  assert.deepEqual(h.calls.map(({method, url}) => [method, url]),
    [projectsPath, ...historyUrls(project.id)].map(url => ['GET', url]));
  assertHistory(root, project.id);

  await labeled(root, '生成组会汇报包').emit('click');
  find(root, '[aria-label="本机 PPTX 模板路径"]').value = '/templates/lab.pptx';
  await labeled(root, '按模板生成 PPT').emit('click');
  await settle();
  const writes = h.calls.filter(call => call.method === 'POST');
  assert.deepEqual(writes.map(({url, body}) => [url, body.project_id, body.limit]),
    [[packetPath, project.id, 8], [pptxPath + '/generate', project.id, 8]]);
  assert.equal(writes[1].body.template_path, '/templates/lab.pptx');
  assert.match(root.textContent, /本次汇报 proj-1/);
  assert.equal(labeled(root, '下载 .pptx', 'a').href, pptxPath + '/new-deck/download');

  for (const next of [second, project]) {
    const previousCount = h.calls.length;
    picker.value = next.id;
    await picker.emit('change');
    await settle();
    assert.deepEqual(h.calls.slice(previousCount).map(({method, url}) => [method, url]),
      historyUrls(next.id).map(url => ['GET', url]));
    assertHistory(root, next.id);
    assert.equal(root.textContent.includes('本次汇报 proj-1'), next === project);
    assert.equal(root.textContent.includes('本次幻灯片 proj-1'), next === project);
    assert.equal(root.querySelectorAll('[data-gm-project-picker]').length, 1);
    assert.equal(root.querySelectorAll('[data-gm-history]').length, 2);
  }
});

test('组会直接挂载保持兼容，带课题的选择器传递勾选论文', async () => {
  const h = page('<div id="direct"></div><div id="picker"></div>', meetingAnswer);
  h.load('group-meeting');
  const {GroupMeeting} = h.window;
  GroupMeeting.mount(h.el('direct'), project.id, ['p1']);
  await settle();
  assert.equal(h.el('direct').querySelector('[data-gm-project-picker]'), null);
  assert.deepEqual(h.calls.map(call => call.url), historyUrls(project.id));

  const root = h.el('picker');
  await GroupMeeting.mount(root, second.id, ['p1', 'p2'], {showProjectPicker: true});
  assert.equal(find(root, '[data-gm-project-picker]').value, second.id);
  await labeled(root, '生成组会汇报包').emit('click');
  const post = h.calls.find(call => call.method === 'POST' && call.url === packetPath);
  assert.deepEqual(post.body.paper_ids, ['p1', 'p2']);
  assert.equal(post.body.project_id, second.id);
});

test('日报、周报与汇报导航打开组会标签并传递课题上下文', async () => {
  const h = page('<div id="proactive-list"></div>', call => {
    if (/^\/api\/proactive\/(daily|weekly)-report/.test(call.url)) {
      return {status: 'ok', module_status: 'ok', date: '2026-11-28', week_start: '2026-11-23',
        days: 1, total_items: 0, items: [], by_type: {}, metrics: {}};
    }
    if (call.url.startsWith('/api/proactive/reports?')) return {status: 'ok', reports: []};
    return meetingAnswer(call);
  });
  const routes = [], activities = [];
  h.window.ResearchShell = {location: name => routes.push(name)};
  h.window.Chat = {setActivity(name) {
    activities.push(name);
    return h.window.ProactiveClient.refresh();
  }};
  h.load('group-meeting', 'proactive-client');
  const mounts = observe(h.window.GroupMeeting, 'mount');
  const api = h.window.ProactiveClient;
  await h.document.emit('DOMContentLoaded');
  await api.refresh();

  const tab = name => find(h.el('proactive-list'), `[data-proactive-tab="${name}"]`);
  function assertMeeting(projectId = null, selected = []) {
    assert.equal(api.activeTab, 'meeting');
    assert.equal(routes.at(-1), 'reports');
    const [host, id, ids, options] = mounts.at(-1);
    assert.equal(host, h.el('pro-group-meeting-host'));
    assert.equal(id, projectId);
    assert.deepEqual(plain(ids), selected);
    assert.deepEqual(plain(options), {showProjectPicker: true});
    assert.equal(find(host, '[data-gm-project-picker]').value, projectId ?? project.id);
  }

  assert.equal(tab('daily').textContent, '📅 日报');
  assert.equal(tab('weekly').textContent, '📊 周报');
  assert.equal(tab('meeting').textContent, '🎤 组会汇报与 PPT');
  await tab('meeting').emit('click');
  assertMeeting();
  assert.deepEqual(routes.splice(0), ['reports']);
  await api.switchTab('meeting');
  assertMeeting();
  assert.deepEqual(routes.splice(0), ['reports']);

  for (const kind of ['daily', 'weekly']) {
    await api.switchTab(kind);
    routes.length = 0;
    const bar = find(h.el('proactive-items'), '.pro-report-actions');
    await find(bar, '[data-proactive-switch="meeting"]').emit('click');
    await settle();
    assertMeeting();
    assert.deepEqual(routes.splice(0), ['reports']);
  }

  await api.openReports('meeting', {projectId: second.id, selectedPaperIds: ['p1', 'p2']});
  assert.deepEqual(activities, ['proactive']);
  assertMeeting(second.id, ['p1', 'p2']);
  assert.deepEqual(routes, ['reports']);
});

test('课题文献卡优先进入精读，汇报交接只带当前勾选且可打开的在架论文', async () => {
  const shelfProject = {...project, id: 'a'.repeat(32)};
  const item = (id, fields = {}) => ({
    project_id: shelfProject.id, paper_id: id, title_at_add: id,
    note: '', reading_status: 'unread', state: 'active', paper_state: 'available', ...fields,
  });
  const items = [item('p1'), item('changed', {paper_state: 'changed'}), item('unchecked'),
    item('lost'), item('removed')];
  const h = page('<div id="rp-papers"></div>', ({url}) => {
    if (url === `${projectsPath}/${shelfProject.id}/papers?include_removed=true`) {
      return {status: 'ok', shelf: {project_id: shelfProject.id, project_status: 'active',
        library_state: 'ok', revision: 1, items}};
    }
  });
  const navigation = [], reports = [];
  Object.assign(h.window, {
    ResearchShell: {open: name => navigation.push(['shell', name])},
    ReadingWorkbench: {openPaper: id => navigation.push(['read', id])},
    Papers: {
      openPanel: () => navigation.push(['library']),
      openPaper: id => navigation.push(['detail', id]),
    },
    ProactiveClient: {openReports: (...args) => reports.push(args)},
  });
  h.load('project-papers');
  const root = h.el('rp-papers');
  await h.window.ProjectPapers.mount(root, shelfProject);
  const action = name => find(root, `[data-pp-action="${name}"]`);
  const card = find(root, '.pp-item');
  const read = find(card, '[data-pp-action="read"]');
  const detail = find(card, '[data-pp-action="open"]');
  assert.equal(read.textContent, '📖 精读');
  assert.equal(detail.textContent, '论文库详情');
  assert.ok(walk(card).indexOf(read) < walk(card).indexOf(detail));
  await read.emit('click');
  await detail.emit('click');
  assert.deepEqual(navigation, [['shell', 'reading'], ['read', 'p1'], ['library'], ['detail', 'p1']]);

  for (const id of ['p1', 'changed', 'unchecked', 'lost', 'removed', 'unchecked']) {
    const input = find(root, `[data-pp-select="${id}"]`);
    input.checked = !input.checked;
    await input.emit('change');
  }
  // 在重新读取文献架后，先前勾选的两篇分别失去论文库记录和在架状态。
  items[3].paper_state = 'missing';
  items[4].state = 'removed';
  await action('removed').emit('click');
  assert.equal(find(root, '[data-pp-select="lost"]').disabled, true);
  assert.equal(root.querySelector('[data-pp-select="removed"]'), null);
  const bridge = action('open-meeting-reports');
  assert.equal(bridge.textContent, '去汇报台生成组会 PPT →');
  await bridge.emit('click');
  assert.deepEqual(plain(reports), [['meeting', {projectId: shelfProject.id, selectedPaperIds: ['p1', 'changed']}]]);
});

const auditPath = '/api/latex/citation-audit';
const auditFields = (root, tag = 'textarea') =>
  root.querySelectorAll('fieldset').map(group => find(group, tag));

test('引用核查自动填入手稿，刷新时清除本地路径并提交最新粘贴内容', async () => {
  const h = page('<div id="audit"></div>', ({url}) => {
    if (url === auditPath) return {
      title: '引用报告', summary: {citations: 0, cited_keys: 0, bib_entries: 0},
      verification_scope: {chunks_per_citation: 3, inputs: {gaps: []}},
      references: [], uncited_bib_keys: [], citations: [],
    };
  });
  h.load('latex-audit');
  const root = h.el('audit');
  const original = {tex: '\\section{Method}\nOriginal', bib: '@article{old}'};
  let source = original;
  h.window.LatexAudit.mount(root, {getSource: () => source});
  const fields = auditFields(root);
  assert.deepEqual(fields.map(field => field.value), [original.tex, original.bib]);
  const paths = auditFields(root, 'input');
  assert.equal(paths.length, 2);
  paths[0].value = '/draft/main.tex';
  paths[1].value = '/draft/refs.bib';
  source = {tex: '\\section{Method}\nUpdated', bib: '@article{new}'};
  const fill = find(root, '[data-audit-action="fill-source"]');
  assert.equal(fill.textContent, '📥 从当前手稿填入');
  await fill.emit('click');
  assert.deepEqual(fields.map(field => field.value), [source.tex, source.bib]);
  assert.deepEqual(paths.map(field => field.value), ['', '']);
  await find(root, 'form').emit('submit');
  assert.deepEqual(h.calls.map(({url, method, body}) => [url, method, body]), [
    [auditPath, 'POST', {use_llm: true, tex_content: source.tex, bib_content: source.bib}],
  ]);
  assert.match(root.textContent, /核查报告已保存/);
});

const manuscriptsPath = '/api/paper-studio/manuscripts';
const manuscript = {
  id: 'paper-1', project_id: project.id, title: 'Sequence Prediction', revision: 1,
  sections: {abstract: 'Stored abstract', method: 'Stored method', rebuttal: 'Stored rebuttal'},
  bibtex: '@article{stored}',
};

function manuscriptAnswer(path) {
  if (path === manuscriptsPath) return {manuscripts: [manuscript]};
  if (path === manuscriptsPath + '/' + manuscript.id) return {manuscript};
  if (path === projectsPath) return {projects};
}

test('论文精修的引用核查读取实时手稿，顶部按钮打开当前课题的投稿区', async () => {
  const h = studioHarness({answer: manuscriptAnswer});
  const extra = page('', () => undefined, h);
  extra.load('latex-audit');
  const mounts = observe(h.window.LatexAudit, 'mount');
  const submissions = [];
  h.window.ProjectWorkbench = {openSection: (...args) => submissions.push(args)};
  h.window.PaperStudio.open({projectId: project.id});
  await settle();
  const tab = h.el('ps-tab-citation-audit'), panel = h.el('ps-panel-citation-audit');
  assert.equal(tab.textContent, '🔎 引用核查');
  assert.equal(tab.getAttribute('aria-controls'), panel.id);
  assert.equal(panel.hidden, true);
  const mountsBeforeSwitch = mounts.length;
  await tab.emit('click');
  assert.equal(mounts.length, mountsBeforeSwitch + 1);
  assert.equal(panel.hidden, false);
  assert.equal(tab.getAttribute('aria-selected'), 'true');
  const [host, options] = mounts.at(-1);
  assert.equal(host, find(panel, '#ps-latex-audit-host'));
  const storedSource = {
    tex: '\\section{Abstract}\nStored abstract\n\n\\section{Method}\nStored method\n\n\\section{Rebuttal}\nStored rebuttal',
    bib: manuscript.bibtex,
  };
  assert.deepEqual(plain(options.getSource()), storedSource);
  assert.deepEqual(auditFields(host).map(field => field.value), [storedSource.tex, storedSource.bib]);
  const editor = h.el('ps-editor'), bib = h.el('ps-bib-editor');
  editor.value = 'Live abstract';
  bib.value = '@article{live}';
  await editor.emit('input');
  await bib.emit('input');
  await find(host, '[data-audit-action="fill-source"]').emit('click');
  assert.deepEqual(auditFields(host).map(field => field.value), [
    '\\section{Abstract}\nLive abstract\n\n\\section{Method}\nStored method\n\n\\section{Rebuttal}\nStored rebuttal',
    '@article{live}',
  ]);
  const submission = h.el('ps-open-submission');
  assert.equal(submission.textContent, '🛡️ 投稿与 Rebuttal');
  await submission.emit('click');
  assert.deepEqual(submissions, [[project.id, 'submission']]);
});

for (const loadOrder of ['absent', 'before mount', 'after mount']) {
  test(`发现页构思入口与旧表单兼容（${loadOrder}）`, async () => {
    const h = page('<div id="research-discovery-workbench"></div>', ({url}) => {
      if (url === '/api/discovery/seed-expand') return {title: 'Seed report', related_papers: [], candidate_directions: []};
      if (url === '/api/discovery/idea-validate') return {
        title: 'Idea report', verdict: 'pivot', queries: [], closest_prior_art: [], pivot_variants: [],
        kill_test: {minimal_steps: []},
        feasibility_audit: Object.fromEntries(['novelty', 'technical_soundness', 'data_and_baselines',
          'compute_and_engineering'].map(key => [key, {score_type: '规则', score: 3, reason: '待核对'}])),
      };
    });
    const routes = [];
    h.window.ResearchShell = {open: name => routes.push(name)};
    if (loadOrder === 'before mount') h.load('ideation-workbench');
    h.load('research-discovery');
    const root = h.el('research-discovery-workbench');
    if (loadOrder !== 'before mount') {
      assert.equal(root.querySelector('[data-discovery-banner]'), null);
      for (const kind of ['seed', 'idea']) {
        assert.equal(h.el(`discovery-${kind}-form`).parentNode.parentNode, root);
      }
    }
    if (loadOrder === 'absent') return;

    const forms = ['seed', 'idea'].map(kind => h.el(`discovery-${kind}-form`));
    if (loadOrder === 'after mount') {
      const sync = observe(h.window.ResearchDiscovery, 'syncCompactMode');
      h.load('ideation-workbench');
      assert.equal(sync.length, 1);
    }
    assert.ok(root.querySelector('[data-discovery-banner]'));
    await h.document.emit('DOMContentLoaded');
    assert.equal(root.querySelectorAll('[data-discovery-banner]').length, 1);
    const banner = find(root, '[data-discovery-banner="true"]');
    const link = find(banner, '[data-discovery-action="open-ideation"]');
    assert.equal(link.textContent, '前往构思 →');
    await link.emit('click');
    assert.deepEqual(routes, ['ideas']);
    const legacy = find(root, 'details[data-discovery-legacy="true"]');
    assert.equal(legacy.open, false);
    assert.deepEqual(legacy.querySelectorAll('form'), forms);

    h.el('discovery-seed-input').value = '2611.12345';
    h.el('discovery-idea-input').value = 'Compare sample efficiency';
    for (const form of forms) await form.emit('submit');
    assert.deepEqual(h.calls.map(({method, url}) => [method, url]), [
      ['POST', '/api/discovery/seed-expand'], ['POST', '/api/discovery/idea-validate'],
    ]);
    assert.equal(h.calls[0].body.arxiv_id, '2611.12345');
    assert.equal(h.calls[1].body.idea, 'Compare sample efficiency');
    assert.match(h.el('discovery-seed-status').textContent, /分析完成/);
    assert.match(h.el('discovery-idea-status').textContent, /分析完成/);
  });
}

test('精读无选中论文时可切换三种视图，详情可将当前论文与课题交给构思', async () => {
  const h = page('<div id="reading-workbench"></div><div id="view-ideas"><div id="ideation-workbench"></div></div>',
    ({url}) => {
      if (url === projectsPath) return {status: 'ok', projects};
      if (url === '/api/papers?limit=40') return {status: 'ok', papers: []};
      if (url === projectPath + '/papers') return {status: 'ok', shelf: {project_id: project.id, revision: 1, project_status: 'active', items: []}};
      if (url === '/api/papers/p1') return {status: 'ok', paper};
      if (url === '/api/papers/p1/digest') return {status: 'ok', record: null};
      if (url === '/api/paper-notes/p1') return {status: 'ok', notes: []};
      if (url.startsWith('/api/papers/compare-matrix?') || url.startsWith('/api/discovery/')) return {items: []};
    });
  const navigation = [];
  h.window.ResearchShell = {open: name => navigation.push(['shell', name])};
  h.window.Papers = {openPanel: () => navigation.push(['library'])};
  h.window.setActivity = name => navigation.push(['activity', name]);
  h.load('reading-workbench', 'ideation-workbench');
  const {ReadingWorkbench, IdeationWorkbench} = h.window;
  const seedCalls = observe(IdeationWorkbench, 'openSeed');
  const root = h.el('reading-workbench');

  await ReadingWorkbench.mount(root);
  assert.equal(root.querySelector('[data-rw-action="ideate-seed"]'), null);
  const switches = root.querySelectorAll('[data-rw-action="switch-view"]');
  assert.deepEqual(switches.map(control => control.dataset.rwValue), ['reading', 'papers', 'files']);
  for (const control of switches) await control.emit('click');
  assert.deepEqual(navigation, [['shell', 'reading'], ['library'], ['activity', 'files']]);

  await IdeationWorkbench.refresh();
  await ReadingWorkbench.openPaper(paper.id);
  const seed = find(root, '[data-rw-action="ideate-seed"]');
  assert.equal(seed.textContent, '🌱 以此文拓文');
  await seed.emit('click');
  assert.deepEqual(plain(seedCalls), [[paper.id, {title: paper.title, projectId: project.id}]]);
  assert.deepEqual(navigation.at(-1), ['shell', 'ideas']);
  assert.equal(h.el('iw-panel-seed').hidden, false);
  assert.equal(h.el('iw-panel-redteam').hidden, true);
  assert.equal(h.el('iw-tab-seed').getAttribute('aria-selected'), 'true');
  assert.equal(h.el('iw-seed-kind').value, 'paper_id');
  assert.equal(h.el('iw-seed-input').value, paper.id);
  assert.match(h.el('iw-seed-status').textContent, /Sequence Prediction/);

  assert.equal(IdeationWorkbench.openSeed('2611.12345', {kind: 'arxiv_id', projectId: second.id}), true);
  assert.equal(h.el('iw-seed-kind').value, 'arxiv_id');
  assert.equal(h.el('iw-seed-input').value, '2611.12345');
  assert.equal(h.el('iw-project-select').value, second.id);
});

test('构思从真实 Kill-Test 报告提取目标、基线和步骤交给代码工作台', async () => {
  const report = {
    validation_id: 'idea-1', project_id: second.id, title: '数据效率审计', verdict: 'pivot',
    kill_test: {goal: '测量样本效率', baseline: '固定预算基线', minimal_steps: ['划分样本', '比较误差']},
  };
  const h = studioHarness();
  h.document.body.insertAdjacentHTML('beforeend', '<div id="ideation-workbench"></div>');
  const extra = page('', ({url}) => {
    if (url === projectsPath) return {status: 'ok', projects};
    if (url === '/api/discovery/idea-validations?limit=20') return {items: [report]};
    if (url === '/api/discovery/idea-validations/idea-1') return report;
    if (url === '/api/discovery/seed-expansions?limit=20' ||
        url.startsWith('/api/papers/compare-matrix?')) return {items: []};
  }, h);
  extra.load('ideation-workbench');
  const opens = observe(h.window.CodeWorkbench, 'open');
  await h.window.IdeationWorkbench.refresh();
  const button = find(h.el('iw-idea-result'), '[data-iw-action="kill-test-code"]');
  assert.equal(button.textContent, '🖥️ 转代码工作台执行最小验证');
  await button.emit('click');
  await settle();
  assert.equal(opens.length, 1);
  const [{trigger, projectId, projectTitle, initialPrompt}] = opens[0];
  assert.equal(trigger, button);
  assert.equal(projectId, second.id);
  assert.equal(projectTitle, second.title);
  assert.match(initialPrompt, /测量样本效率/);
  assert.match(initialPrompt, /固定预算基线/);
  assert.match(initialPrompt, /1\. 划分样本\n2\. 比较误差/);
  assert.equal(h.el('cw-task').value, initialPrompt);
  assert.equal(h.el('cw-project').textContent, second.title);
});

const codeContext = (target, workdir, prompt) => ({
  projectId: target.id, projectTitle: target.title, defaultWorkdir: workdir, initialPrompt: prompt,
});

for (const embedded of [false, true]) {
  test(`代码工作台填入首次与后续上下文并带当前课题打开 GPU（embedded=${embedded}）`, async () => {
    const h = studioHarness({embedded});
    const {CodeWorkbench, GpuClusterPanel, StudioHost} = h.window;
    const initial = codeContext(project, '/work/first', 'Run the baseline');
    const updated = codeContext(second, '/work/second', 'Compare two seeds');
    await CodeWorkbench.open(initial);
    const task = h.el('cw-task');
    function assertContext(context) {
      assert.equal(h.el('cw-task'), task);
      assert.equal(task.value, context.initialPrompt);
      assert.equal(h.el('cw-workdir').value, context.defaultWorkdir);
      assert.equal(h.el('cw-project').textContent, context.projectTitle);
      assert.ok(h.calls.some(({url}) => url === '/api/cli-agents/jobs?project_id=' + context.projectId + '&limit=20'));
    }
    assertContext(initial);
    await CodeWorkbench.open(updated);
    assertContext(updated);
    if (embedded) {
      h.window.setActivity('home');
      assert.equal(StudioHost.isKept('code'), true);
      assert.equal(CodeWorkbench.isOpen(), false);
      const resumed = codeContext({...second, id: 'proj-resumed'}, '/work/resumed', 'Resume the comparison');
      await CodeWorkbench.open(resumed);
      assert.equal(StudioHost.current().id, 'code');
      assertContext(resumed);
    }

    const gpuOpens = observe(GpuClusterPanel, 'open');
    const button = h.el('cw-open-gpu');
    assert.equal(button.textContent, '⚡ 打开服务器 GPU');
    await button.emit('click');
    await settle();
    assert.equal(gpuOpens.length, 1);
    const [{trigger, initialTab, projectId}] = gpuOpens[0];
    assert.equal(trigger, button);
    assert.equal(initialTab, 'auto');
    assert.equal(projectId, embedded ? 'proj-resumed' : second.id);
    assert.equal(GpuClusterPanel.isOpen(), true);
  });
}

test('GPU 日志导出转义后的指标 CSV，配图保留目标并支持工作台恢复', async () => {
  const series = [
    {name: 'loss', points: [{step: 1, value: 0.6}, {step: 9, value: 0.2}], latest: 0.2, min: 0.2, max: 0.6},
    {name: 'eval, "held-out"\nscore', points: [{step: 9, value: 0.91}], latest: 0.91, min: 0.91, max: 0.91},
  ];
  const csv = 'step,metric,value\n1,loss,0.6\n9,loss,0.2\n9,"eval, ""held-out""\nscore",0.91';
  let parsed = series;
  const h = studioHarness({answer(path) {
    if (path === '/api/gpu-cluster/logs/parse') return {status: 'ok', series: parsed, alerts: [], line_count: 2};
  }});
  const {GpuClusterPanel, PaperFigureStudio, StudioHost} = h.window;
  const opens = observe(PaperFigureStudio, 'open');
  assert.equal(GpuClusterPanel.seriesToCsv(series), csv);
  assert.equal(GpuClusterPanel.seriesToCsv([]), '');

  await GpuClusterPanel.open({initialTab: 'logs'});
  const form = h.el('gpu-log-form');
  h.el('gpu-log-text').value = 'step=9 loss=0.2';
  await form.emit('submit');
  const request = h.calls.find(({url}) => url === '/api/gpu-cluster/logs/parse');
  assert.equal(request.method, 'POST');
  assert.deepEqual(JSON.parse(request.body), {log_text: 'step=9 loss=0.2'});
  const exportButton = h.el('gpu-export-figure');
  assert.equal(exportButton.textContent, '📊 导出指标到论文配图');
  await exportButton.emit('click');
  assert.equal(opens.length, 1);
  const [{trigger, dataText, goal}] = opens[0];
  assert.equal(trigger, exportButton);
  assert.equal(dataText, csv);
  assert.equal(goal, 'trend_over_steps');
  const data = h.el('pfs-data'), goalField = h.el('pfs-goal');
  assert.equal(data.value, csv);
  assert.equal(goalField.value, 'trend_over_steps');

  await GpuClusterPanel.open({initialTab: 'logs'});
  parsed = [];
  await form.emit('submit');
  assert.equal(h.el('gpu-export-figure'), null);
  assert.match(h.el('gpu-log-output').textContent, /未找到可绘制的指标/);
  assert.equal(StudioHost.isKept('figure'), true);
  assert.equal(PaperFigureStudio.isOpen(), false);

  await h.click('studio-switcher-btn');
  const figureOption = find(h.el('studio-switcher-menu'), '[data-studio-switch-id="figure"]');
  assert.equal(figureOption.dataset.kept, 'true');
  await figureOption.emit('click');
  assert.equal(StudioHost.current().id, 'figure');
  assert.equal(h.el('pfs-data'), data);
  assert.equal(data.value, csv);
  assert.equal(goalField.value, 'trend_over_steps');

  const replacement = 'step,metric,value\n10,loss,0.15';
  goalField.value = 'compare_groups';
  PaperFigureStudio.open({dataText: replacement, goal: 'trend_over_steps'});
  assert.equal(StudioHost.current().id, 'figure');
  assert.equal(h.el('pfs-data'), data);
  assert.equal(data.value, replacement);
  assert.equal(goalField.value, 'trend_over_steps');
  PaperFigureStudio.open({dataText: csv, goal: 'trend_over_steps'});
  assert.equal(data.value, csv);
});

test('独立论文配图工作台重新打开时载入新的数据与目标', () => {
  const h = studioHarness({embedded: false});
  const {PaperFigureStudio} = h.window;
  PaperFigureStudio.open({dataText: 'step,metric,value\n1,loss,1', goal: 'compare_groups'});
  const updated = 'step,metric,value\n2,loss,0.5';
  PaperFigureStudio.open({dataText: updated, goal: 'trend_over_steps'});
  assert.equal(h.el('pfs-data').value, updated);
  assert.equal(h.el('pfs-goal').value, 'trend_over_steps');
});

for (const embedded of [false, true]) {
  test(`Rebuttal 报告和单条实时草稿写入论文精修并启用保存（embedded=${embedded}）`, async () => {
    const record = {
      id: 'round-1', project_id: project.id, title: '第一轮', markdown: '# 完整回复草稿',
      items: [{id: 'r1', reviewer: 'R1', concern: '请补充基线', status: 'drafted',
        response_draft: '旧回复', evidence_note: '旧证据', needs_experiment: true}],
    };
    let release;
    const detail = new Promise(resolve => { release = resolve; });
    const h = studioHarness({embedded, answer(path) {
      if (path === manuscriptsPath + '/' + manuscript.id) return detail;
      return manuscriptAnswer(path);
    }});
    h.document.body.insertAdjacentHTML('beforeend', '<div id="rp-submission"></div>');
    const extra = page('', ({url, method}) => {
      if (method === 'GET' && url === projectPath + '/submission-checks') return {status: 'ok', items: []};
      if (method === 'GET' && url === projectPath + '/rebuttals') return {status: 'ok', items: [record]};
    }, h);
    extra.load('submission-rebuttal');
    const {ProjectSubmissionRebuttal, PaperStudio, StudioHost} = h.window;
    const opens = observe(PaperStudio, 'open');
    await ProjectSubmissionRebuttal.mount(h.el('rp-submission'), project);
    await h.el('sr-toggle-reb').emit('click');
    const panel = h.el('sr-panel-reb');
    assert.equal(panel.hidden, false);

    function assertHandoff(button, text) {
      const [context] = opens.at(-1);
      assert.equal(context.trigger, button);
      assert.deepEqual(plain({projectId: context.projectId, section: context.section, insertText: context.insertText}),
        {projectId: project.id, section: 'rebuttal', insertText: text});
    }

    const reportButton = find(panel, '[data-sr-action="send-to-studio"]');
    assert.equal(reportButton.textContent, '✉️ 发送到论文精修');
    await reportButton.emit('click');
    assert.equal(opens.length, 1);
    assertHandoff(reportButton, record.markdown);
    assert.equal(h.el('ps-save').disabled, true);
    release({manuscript});
    await settle();

    const editor = h.el('ps-editor');
    function assertDraft(text) {
      assert.equal(h.el('ps-editor'), editor);
      assert.equal(h.el('ps-section-title').textContent, 'Rebuttal');
      assert.equal(editor.value, text);
      assert.equal(h.el('ps-dirty').textContent, '未保存');
      assert.equal(h.el('ps-save').disabled, false);
    }
    const reportDraft = 'Stored rebuttal\n\n' + record.markdown;
    assertDraft(reportDraft);
    assert.deepEqual(h.calls.filter(({url}) => url.split('?')[0] === manuscriptsPath).map(({url}) => url),
      [manuscriptsPath + '?project_id=' + project.id]);

    async function sendItem(response, evidence) {
      const card = find(panel, '[data-sr-item="r1"]');
      // 直接修改表单值，验证发送按钮读取当下 DOM 中尚未保存的内容。
      find(card, '[data-sr-edit="response_draft"]').value = response;
      find(card, '[data-sr-edit="evidence_note"]').value = evidence;
      const button = find(card, '[data-sr-action="send-item-to-studio"]');
      assert.equal(button.textContent, '✉️ 发送该条到论文精修');
      const text = `### R1 — 请补充基线\n\n${response}\n\n新增证据：${evidence}`;
      await button.emit('click');
      assertHandoff(button, text);
      return text;
    }

    await find(h.el('ra-paper-studio-modal'), '[data-section="abstract"]').emit('click');
    assert.equal(h.el('ps-section-title').textContent, 'Abstract');
    const live = await sendItem('已按固定预算补跑。', '三组随机种子统计');
    assert.equal(opens.length, 2);
    const itemDraft = reportDraft + '\n\n' + live;
    assertDraft(itemDraft);

    if (embedded) {
      h.window.setActivity('home');
      assert.equal(PaperStudio.isOpen(), false);
      assert.equal(StudioHost.isKept('paper'), true);
      const resumed = await sendItem('补充表二结果。', '独立复现数据');
      assert.equal(opens.length, 3);
      assert.equal(StudioHost.current().id, 'paper');
      assertDraft(itemDraft + '\n\n' + resumed);
    }
    assert.deepEqual(extra.calls.map(({method, url}) => [method, url]), [
      ['GET', projectPath + '/submission-checks'], ['GET', projectPath + '/rebuttals'],
    ]);
    const manuscriptWrites = h.calls.filter(({method, url}) => method !== 'GET' &&
      [manuscriptsPath, manuscriptsPath + '/' + manuscript.id].includes(url));
    assert.deepEqual(manuscriptWrites, []);
  });
}

test('回归测试和 12 个前端模块使用 LF，测试文件以换行结束', () => {
  const currentFile = new URL(import.meta.url);
  for (const file of [currentFile, ...modules.map(script)]) {
    assert.equal(readFileSync(file).includes(0x0d), false, file.pathname);
  }
  assert.equal(readFileSync(currentFile).at(-1), 0x0a);
});
