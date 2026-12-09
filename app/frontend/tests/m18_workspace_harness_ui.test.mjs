import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const API = '/api/harness';
const XSS = '<script>alert(1)</script><img src=x onerror="alert(2)">';
const source = readFileSync(new URL('../js/workspace-harness.js', import.meta.url), 'utf8');
const index = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const factoryNav = index.match(/<aside id="activity"[\s\S]*?<\/aside>/)[0]
  .replace(/<([a-z]+)([^<>]*?)\/>/g, '<$1$2></$1>');
const factoryOverview = index.match(/<aside id="workspace-overview"[\s\S]*?<\/aside>/)[0].replace(/<([a-z]+)([^<>]*?)\/>/g, '<$1$2></$1>');
const factoryEmpty = index.match(/<div class="empty-state" id="empty-state">[\s\S]*?\n {8}<\/div>/)[0];
const factoryInput = index.match(/<textarea\s+id="input"[\s\S]*?<\/textarea>/)[0];

// 为共享 DOM 装置补上混合文本子节点、样式优先级和原生对话框操作。
const originalSetAttribute = Element.prototype.setAttribute;
class TextNode extends Element {
  constructor(value) {
    super('#text');
    this.nodeType = 3;
    this.textContent = value;
  }
}
Object.defineProperties(Element.prototype, {
  tagName: {get() { return this.tag.toUpperCase(); }},
  childNodes: {get() {
    if (this._text) {
      const text = new TextNode(this._text);
      text.parentNode = this;
      this.children.unshift(text);
      this._text = '';
    }
    return this.children;
  }},
  firstChild: {get() { return this.childNodes[0] || null; }},
  isConnected: {get() { return this.tag === 'document' || !!this.parentNode?.isConnected; }},
});
Element.prototype.insertBefore = function (child, reference) {
  child.remove();
  const i = reference === null ? this.children.length : this.children.indexOf(reference);
  assert.ok(i >= 0, '插入锚点属于目标父节点');
  this.children.splice(i, 0, child);
  child.parentNode = this;
  return child;
};
Element.prototype.contains = function (node) {
  for (let current = node; current; current = current.parentNode) {
    if (current === this) return true;
  }
  return false;
};
Element.prototype.replaceChildren = function (...children) {
  for (const child of [...this.children]) child.remove();
  this._text = '';
  for (const child of children) this.appendChild(child);
};
Element.prototype.setAttribute = function (name, value) {
  (this.attributes ??= new Map()).set(name, String(value));
  originalSetAttribute.call(this, name, String(value));
  if (name === 'open') this.open = true;
};
Element.prototype.getAttribute = function (name) {
  if (name === 'hidden' || name === 'open') return this[name] ? this.attributes?.get(name) ?? '' : null;
  if (name === 'style') return Object.keys(this.style).length ? 'style' : this.attributes?.get(name) ?? null;
  return this.attributes?.get(name) ?? null;
};
Element.prototype.hasAttribute = function (name) { return this.getAttribute(name) !== null; };
Element.prototype.removeAttribute = function (name) {
  this.attributes?.delete(name);
  if (name === 'hidden' || name === 'open') this[name] = false;
};
Element.prototype.focus = function () {
  let root = this;
  while (root.parentNode) root = root.parentNode;
  root.activeElement = this;
};
Element.prototype.showModal = function () { this.open = true; this.modal = true; };
Element.prototype.show = function () { this.open = true; this.modal = false; };
Element.prototype.close = function () { this.open = false; this.modal = false; };
Element.prototype.dispatchEvent = function (event) { void this.emit(event.type, {bubbles: event.bubbles}); };

function cssom(element) {
  const priorities = new Map();
  Object.defineProperties(element.style, {
    getPropertyValue: {value: name => element.style[name] ?? ''},
    getPropertyPriority: {value: name => priorities.get(name) ?? ''},
    setProperty: {value(name, value, priority = '') {
      if (value === '') {
        delete element.style[name];
        priorities.delete(name);
      } else {
        element.style[name] = String(value);
        priorities.set(name, priority);
      }
    }},
  });
}

function version(id = 'ai-1', title = '推理加速工作台', overrides = {}) {
  return {
    version_id: id, version_num: 2, status: 'candidate', source: 'instruction', title, discipline: 'ai_ml',
    summary: '先验证测量协议', created_at: '2026-12-01T08:00:00Z',
    spec: {
      visual: {brand_title: title, brand_subtitle: '模型与推理系统', density: 'compact', sidebar_width_px: 240,
        accent_color: '#4a9eff', grid_columns: 2, default_activity: 'home', copilot_default_open: false},
      nav_overrides: [
        {id: 'act-projects', label: '实验课题', subtitle: '管理消融与复现', order: 0, hidden: false, badge: '核心'},
        {id: 'act-home', label: '研究驾驶舱', subtitle: '今日计划', order: 1, hidden: false},
        {id: 'btn-monitor-side', label: '', subtitle: '', order: 2, hidden: true},
        {id: 'act-chat', order: 0},
        {id: 'act-files', label: '旧文件入口', hidden: true},
        {id: 'btn-settings', label: '非法覆盖', order: 0, hidden: true},
      ],
      widgets: [
        {id: 'w1', type: 'idea_blueprints', title: '实验方案', span: 2, config: {limit: 6}},
        {id: 'w2', type: 'domain_redlines', title: '评测避坑'},
        {id: 'w3', type: 'benchmark_matrix', title: '推理基准'},
        {id: 'w4', type: 'checklist_board', title: '实验自查', config: {items: [
          {id: 'c1', label: '固定模型版本', description: '记录提交号'}, {id: 'c2', label: '记录显卡型号'},
        ]}},
        {id: 'w5', type: 'quick_launch_dock', title: '动作坞',
          config: {items: [{label: '打开论文工作室', action: 'open_paper_studio'}]}},
        {id: 'w6', type: 'workflow_stage_bar', title: '研究流水线',
          config: {stages: [{label: '运行基准', action: 'open_workflows'}]}},
        {id: 'w7', type: 'prompt_shortcuts', title: '提示词',
          config: {items: [{label: '生成步骤', action: 'prefill_chat', prompt: '帮我列出评测步骤'}]}},
      ],
      composer: {empty_title: '今天怎么测推理延迟？', empty_subtitle: '从已有基准开始',
        input_placeholder: '输入推理评测问题', suggestion_chips: ['核对吞吐量定义'],
        quick_chips: [{label: '准备消融', action: 'prefill_chat', prompt: '列出消融实验'}],
        recommended_prompt_profile: 'deep_paper_read'},
      inject_redlines_into_chat: true,
    },
    knowledge: {
      domain_profile: {name: '大模型推理', summary: '以可复现的延迟分析为主',
        subfields: ['注意力优化'], target_venues: ['MLSys']},
      idea_blueprints: [{id: 'b1', title: '动态缓存', hypothesis: '降低尾延迟', novelty_vs_sota: '可调度 KV 缓存',
        kill_test: '吞吐量下降则停止', supporting_paper_ids: ['paper-1'], risk_level: 'medium', status: 'candidate'}],
      domain_redlines: [{id: 'r1', category: 'evaluation', severity: 'high', rule: '禁止混用不同预热口径',
        rationale: '冷启动与稳态分开统计', evidence_count: 3, status: 'draft'}],
      benchmarks: [{name: 'LongBench', metric: 'P99', key_baselines: ['vLLM', 'SGLang'], notes: '限制批大小'}],
    },
    diff_summary: {highlights: ['新增推理基准'], nav_renamed: [{id: 'act-projects', from: '课题', to: '实验课题'}],
      nav_hidden: ['btn-monitor-side'], widgets_added: ['推理基准']},
    ...overrides,
  };
}

const disciplines = ['人工智能', '系统与硬件', '数学与理论', '生物医学', '经济与社会科学'];
function presets() {
  return disciplines.map((name, i) => {
    const row = version('preset-' + i, name);
    return {id: i ? 'preset-' + i : 'ai_ml', name, tagline: '按学科组织研究',
      highlights: ['配置领域基准'], knowledge: row.knowledge, harness: row.spec};
  });
}

function harness(answer = () => { throw Error('后端离线'); }, {home = true} = {}) {
  const document = new Element('document');
  document.innerHTML = `<html><head></head><body>${factoryNav}${factoryOverview}
    <main id="main">${home ? '<section id="view-home"><div id="research-home"><h1>今天</h1></div></section>' : ''}
    <div id="messages">${factoryEmpty}</div>
    <div id="composer"><div class="composer-wrap">${factoryInput}</div></div></main>
    </body></html>`;
  document.documentElement = document.querySelector('html');
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.body.dataset.activeView = 'chat';
  document.readyState = 'loading';
  const el = document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  document.createTextNode = value => new TextNode(value);
  for (const nav of document.querySelectorAll('button')) cssom(nav);
  const calls = [], effects = [], copied = [], observers = [];
  const input = el('input');
  input.value = '未发送的草稿';
  input.addEventListener('input', event => effects.push(['input', event.bubbles]));
  const window = {
    setActivity: view => { effects.push(['view', view]); document.body.dataset.activeView = view; },
    MultiOptionStudio: {open: prompt => effects.push(['multi', prompt])},
    PaperStudio: {open: () => effects.push(['papers-studio'])},
    showToast: (message, options) => effects.push(['toast', message, options.type]),
  };
  vm.runInContext(source, ensureUtilInContext({
    window, document, Event, navigator: {clipboard: {writeText: async value => copied.push(value)}},
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe() { observers.push(this); }
      disconnect() { this.disconnected = true; }
    },
    fetch: async (url, init) => {
      const call = {path: url.slice(API.length), method: init.method, body: init.body && JSON.parse(init.body)};
      assert.ok(url.startsWith(API + '/'));
      calls.push(call);
      const data = await answer(call);
      return {ok: data.status !== 'error', status: data.status === 'error' ? 503 : 200,
        json: async () => structuredClone(data)};
    },
  }));
  const api = window.WorkspaceHarness;
  const wh = id => el('wh-' + id);
  const click = id => wh(id).emit('click');
  const command = (host, name) => host.querySelectorAll('[data-wh-command]').find(node => node.dataset.whCommand === name);
  const action = (host, name) => host.querySelectorAll('[data-wh-action]').find(node => node.dataset.whAction === name);
  return {document, el, wh, click, command, action, api, input, calls, effects, copied,
    mutate: () => [...new Set(observers)].filter(row => !row.disconnected).forEach(row => row.callback())};
}

test('套用学科工作台，实时调整原导航与对话，并渲染全部驾驶舱组件', async () => {
  const h = harness();
  const projects = h.el('act-projects');
  const chat = h.el('act-chat');
  const svg = chat.querySelector('svg');
  const button = projects.getAttribute('onclick');
  const row = version();
  h.api.applyVersionData(row, {c2: true});
  assert.equal(projects.style.order, '0');
  assert.equal(h.el('act-home').style.order, '1');
  assert.equal(projects.textContent, '实验课题管理消融与复现核心');
  assert.equal(projects.querySelector('small').textContent, '管理消融与复现');
  assert.equal(projects.querySelector('.wh-nav-badge').textContent, '核心');
  assert.equal(projects.getAttribute('onclick'), button);
  assert.ok(svg);
  assert.equal(chat.querySelector('svg'), svg);
  assert.match(h.wh('runtime-style').textContent, /\.shell-nav-global > #act-home \{order:1;/);
  assert.equal(h.el('btn-monitor-side').hidden, true);
  assert.equal(h.el('btn-monitor-side').style.display, 'none');
  assert.equal(h.el('btn-monitor-side').querySelector('span').textContent, '运行监控');
  assert.equal(h.el('btn-settings').hidden, false);
  const toggle = h.el('activity').querySelector('.wh-collapsed-toggle');
  assert.equal(toggle.getAttribute('aria-controls'), 'btn-monitor-side');
  assert.match(toggle.textContent, /已折叠 1 项 · 临时展开/);
  await toggle.emit('click');
  assert.equal(h.el('btn-monitor-side').hidden, false);
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  await toggle.emit('click');
  assert.equal(h.el('btn-monitor-side').hidden, true);
  assert.match(h.document.querySelector('.shell-brand').textContent, /推理加速工作台模型与推理系统/);
  assert.equal(h.el('empty-state').querySelector('h2').textContent, '今天怎么测推理延迟？');
  assert.equal(h.el('empty-state').querySelector('p').textContent, '从已有基准开始');
  assert.equal(h.input.getAttribute('placeholder'), '输入推理评测问题');
  assert.equal(h.input.value, '未发送的草稿');
  assert.equal(h.document.documentElement.dataset.harnessDensity, 'compact');
  assert.match(h.wh('runtime-style').textContent, /--cursor-sidebar-width:240px/);
  assert.match(h.wh('runtime-style').textContent, /--accent:#4a9eff/);
  const cockpit = h.wh('cockpit');
  assert.equal(h.el('research-home').firstChild, cockpit);
  assert.equal(cockpit.querySelectorAll('.wh-widget').length, 7);
  assert.match(cockpit.querySelector('.wh-blueprint').textContent, /降低尾延迟[\s\S]*Kill Test[\s\S]*paper-1/);
  assert.match(cockpit.querySelector('.wh-severity-high').textContent, /3 篇印证论文/);
  assert.match(cockpit.querySelector('table').textContent, /LongBench[\s\S]*P99[\s\S]*vLLM/);
  assert.equal(cockpit.querySelector('progress').value, 1);
  assert.match(cockpit.querySelector('.wh-workflow').textContent, /运行基准/);
  assert.equal(h.el('composer').firstChild, h.wh('composer-bar'));
  assert.match(h.wh('composer-bar').textContent, /大模型推理[\s\S]*对话红线注入 · 开[\s\S]*调整界面/);
  await h.action(h.wh('composer-bar'), 'prefill_chat').emit('click');
  assert.equal(h.input.value, '列出消融实验');
  assert.deepEqual(h.effects.slice(-2), [['view', 'chat'], ['input', true]]);
});

test('恢复出厂精确还原原节点、导航内联样式和输入属性', async () => {
  const h = harness();
  const projects = h.el('act-projects');
  const monitor = h.el('btn-monitor-side');
  const label = projects;
  const labelNodes = [...label.childNodes];
  const brand = h.document.querySelector('.shell-brand');
  const empty = h.el('empty-state');
  const chip = empty.querySelector('.suggestion-chip');
  const subtitle = label.querySelector('small');
  const viewHome = h.el('research-home').querySelector('h1');
  let fired = 0;
  chip.addEventListener('click', () => { fired += 1; });
  projects.style.setProperty('order', '8', 'important');
  monitor.style.setProperty('display', 'inline-flex');
  const originals = [label.textContent, brand.textContent, empty.textContent, h.input.getAttribute('placeholder')];
  h.api.applyVersionData(version());
  h.api.previewVersionData(version('other', '预览工作台'));
  assert.ok(h.wh('preview-banner'));
  assert.equal(h.api.restoreFactory(), true);
  assert.equal(projects.style.order, '8');
  assert.equal(projects.style.getPropertyPriority('order'), 'important');
  assert.equal(monitor.style.display, 'inline-flex');
  assert.equal(monitor.hidden, false);
  assert.equal(label.querySelector('small'), subtitle);
  assert.deepEqual([...label.childNodes], labelNodes);
  assert.deepEqual([label.textContent, brand.textContent, empty.textContent, h.input.getAttribute('placeholder')], originals);
  assert.equal(empty.querySelector('.suggestion-chip'), chip);
  await chip.emit('click');
  assert.equal(fired, 1);
  assert.equal(h.el('research-home').querySelector('h1'), viewHome);
  assert.equal(h.el('activity').querySelector('.wh-collapsed-toggle'), null);
  assert.equal(h.el('activity').querySelector('.wh-nav-badge'), null);
  for (const id of ['runtime-style', 'cockpit', 'composer-bar', 'preview-banner']) assert.equal(h.wh(id), null);
  assert.equal(h.document.documentElement.dataset.harnessDensity, undefined);
  assert.equal(h.api.getState().isFactory, true);
});

test('从模板预览到确认应用，只有确认后才写入预设', async () => {
  const row = version('ai-ml-applied', '人工智能', {status: 'active', source: 'preset'});
  const h = harness(({path}) => path === '/presets' ? {presets: presets()} :
    path === '/presets/ai_ml/apply' ? {status: 'ok', version: row} :
      {status: 'ok', active: row, checklist_states: {c2: true}});
  await h.api.openStudio();
  const cards = h.wh('presets-results').querySelectorAll('.wh-preset-card');
  assert.deepEqual(cards.map(card => card.querySelector('h3').textContent), disciplines);
  assert.match(cards[0].textContent, /配置领域基准/);
  await h.command(cards[0], 'preview-preset').emit('click');
  assert.equal(h.calls.length, 1);
  assert.match(h.wh('preview-banner').textContent, /人工智能/);
  assert.equal(h.el('workspace-harness-modal').open, false);
  await h.click('preview-confirm');
  assert.deepEqual(h.calls[1], {path: '/presets/ai_ml/apply', method: 'POST', body: {}});
  assert.equal(h.api.getState().active.version_id, 'ai-ml-applied');
  assert.equal(h.wh('preview-banner'), null);
});

test('论文库和自然语言生成，预览两张候选卡、确认一张并取消另一张', async () => {
  const distilled = version('papers-v1', '领域蒸馏版', {source: 'papers'});
  const candidates = [version('v1', '紧凑版'), version('v2', '双栏版')];
  const applied = {...candidates[1], status: 'active'};
  const h = harness(({path}) => {
    if (path === '/presets') return {presets: presets()};
    if (path === '/evolve/papers') return {status: 'ok', version: distilled, papers_used: 11};
    if (path === '/evolve/instruction') return {status: 'ok', versions: candidates};
    if (path === '/versions/v2/apply') return {status: 'ok', version: applied};
    if (path === '/active') return {status: 'ok', active: applied, checklist_states: {}};
    throw Error(path);
  });
  h.api.applyVersionData(version('base', '初始界面'));
  await h.api.openStudio();
  await h.click('tab-papers');
  assert.equal(h.wh('max-papers').value, '18');
  h.wh('domain-hint').value = '  推理优化  ';
  h.wh('max-papers').value = '12';
  h.wh('incremental').checked = false;
  await h.wh('papers-form').emit('submit');
  assert.deepEqual(h.calls[1], {path: '/evolve/papers', method: 'POST', body: {
    domain_hint: '推理优化', max_papers: 12, incremental: false, auto_apply: false,
  }});
  const papers = h.wh('papers-results');
  assert.match(papers.textContent, /领域画像[\s\S]*注意力优化[\s\S]*MLSys[\s\S]*动态缓存[\s\S]*禁止混用/);
  assert.match(papers.textContent, /重命名导航[\s\S]*课题 → 实验课题/);
  assert.match(h.wh('studio-status').textContent, /使用 11 篇论文/);
  await h.command(papers, 'preview-version').emit('click');
  assert.match(h.wh('preview-banner').textContent, /领域蒸馏版/);
  await h.click('preview-cancel');
  assert.equal(h.wh('panel-papers').hidden, false);

  await h.click('tab-instruction');
  const examples = h.wh('panel-instruction').querySelectorAll('[data-wh-command]').filter(node => node.dataset.whCommand === 'example');
  assert.equal(examples.length, 3);
  await examples[0].emit('click');
  assert.match(h.wh('instruction').value, /我研究推理加速/);
  h.wh('instruction').value = '加入可复现评测区';
  h.wh('num-options').value = '2';
  await h.wh('instruction-form').emit('submit');
  assert.deepEqual(h.calls[2], {path: '/evolve/instruction', method: 'POST', body: {
    instruction: '加入可复现评测区', num_options: 2, auto_apply: false,
  }});
  const cards = h.wh('instruction-results').querySelectorAll('.wh-version-card');
  assert.equal(cards.length, 2);
  assert.match(cards[1].textContent, /双栏版[\s\S]*新增推理基准/);
  await h.command(cards[1], 'preview-version').emit('click');
  assert.match(h.wh('preview-banner').textContent, /双栏版/);
  assert.match(h.document.querySelector('.shell-brand').textContent, /双栏版/);
  assert.equal(h.api.getState().active.version_id, 'base');
  assert.equal(h.api.getState().preview.version_id, 'v2');
  assert.equal(h.calls.length, 3);
  await h.click('preview-confirm');
  assert.deepEqual(h.calls[3], {path: '/versions/v2/apply', method: 'POST', body: {}});
  assert.equal(h.api.getState().active.version_id, 'v2');
  assert.equal(h.wh('preview-banner'), null);
  await h.api.openStudio();
  await h.command(cards[0], 'preview-version').emit('click');
  assert.match(h.document.querySelector('.shell-brand').textContent, /紧凑版/);
  await h.click('preview-cancel');
  assert.match(h.document.querySelector('.shell-brand').textContent, /双栏版/);
  assert.equal(h.wh('preview-banner'), null);
  assert.equal(h.api.getState().isPreviewing, false);
  assert.equal(h.calls.filter(call => call.path.includes('/apply')).length, 1);
});

test('持久化自查清单、钉选红线与注入开关，并把方案送入多方案工作台', async () => {
  let row = version('active');
  const h = harness(({path, body}) => {
    if (path === '/checklist/c1') return {status: 'ok', item_id: 'c1', checked: body.checked};
    if (path === '/feedback') {
      row = structuredClone(row);
      if (body.item_type === 'redline') row.knowledge.domain_redlines[0].status = body.status;
      else row.spec.inject_redlines_into_chat = body.inject_redlines_into_chat;
      return {status: 'ok', version: row};
    }
    throw Error(path);
  });
  h.api.applyVersionData(row);
  const box = h.wh('cockpit').querySelector('[data-wh-check]');
  box.checked = true;
  await box.emit('change');
  assert.deepEqual(h.calls[0], {path: '/checklist/c1', method: 'POST', body: {checked: true, version_id: 'active'}});
  assert.equal(h.wh('cockpit').querySelector('progress').value, 1);
  assert.equal(h.api.getState().checklistStates.c1, true);
  const pin = h.command(h.wh('cockpit').querySelector('.wh-redline'), 'feedback');
  await pin.emit('click');
  assert.deepEqual(h.calls[1], {path: '/feedback', method: 'POST', body: {
    version_id: 'active', item_type: 'redline', item_id: 'r1', status: 'pinned',
  }});
  assert.equal(h.wh('cockpit').querySelector('.wh-redline').getAttribute('data-status'), 'pinned');
  assert.equal(h.wh('cockpit').querySelector('[data-wh-check]').checked, true);
  await h.command(h.wh('composer-bar'), 'inject').emit('click');
  assert.deepEqual(h.calls[2], {path: '/feedback', method: 'POST', body: {
    version_id: 'active', inject_redlines_into_chat: false,
  }});
  assert.equal(h.command(h.wh('composer-bar'), 'inject').getAttribute('aria-pressed'), 'false');
  await h.action(h.wh('cockpit').querySelector('.wh-blueprint'), 'open_multi_option').emit('click');
  assert.equal(h.effects.at(-1)[0], 'multi');
  assert.match(h.effects.at(-1)[1], /动态缓存[\s\S]*Kill Test：吞吐量下降则停止/);
  await h.action(h.wh('cockpit'), 'open_paper_studio').emit('click');
  assert.deepEqual(h.effects.at(-1), ['papers-studio']);
});

test('历史对比、回滚、导出纯文本 Skill 和持久化恢复出厂', async () => {
  const earlier = version('old', '原实验版', {status: 'archived', source: 'papers', applied_at: '2026-11-30T08:00:00Z'});
  const current = version('current', '当前设计', {status: 'active'});
  const rollback = {...earlier, version_id: 'restored', title: '回滚 · 原实验版', status: 'active', source: 'rollback'};
  const skill = `---\nname: domain-skill\n---\n${XSS}`;
  const h = harness(({path}) => {
    if (path === '/presets') return {presets: presets()};
    if (path === '/versions?limit=30') return {status: 'ok', versions: [current, earlier]};
    if (path === '/export-skill') return {status: 'ok', filename: 'SKILL.md', content: skill};
    if (path === '/rollback') return {status: 'ok', version: rollback};
    if (path === '/reset') return {status: 'ok', is_factory: true};
    if (path === '/active') return {status: 'ok', active: rollback, checklist_states: {c2: true}};
    throw Error(path);
  });
  h.api.applyVersionData(current);
  await h.api.openStudio();
  await h.click('tab-history');
  const history = h.wh('history-results');
  assert.match(history.querySelector('.wh-version-active').textContent, /当前版本/);
  const card = history.querySelectorAll('.wh-version-card')[1];
  assert.match(card.textContent, /v2 · 论文库 · 2026-12-01[\s\S]*与当前界面对比[\s\S]*当前设计/);
  await h.command(h.wh('panel-history'), 'export').emit('click');
  assert.equal(h.wh('export-filename').textContent, 'SKILL.md');
  assert.equal(h.wh('export-content').value, skill);
  assert.equal(h.wh('export').querySelector('script'), null);
  await h.command(h.wh('export'), 'copy').emit('click');
  assert.deepEqual(h.copied, [skill]);
  await h.command(card, 'rollback').emit('click');
  assert.deepEqual(h.calls.find(call => call.path === '/rollback'), {
    path: '/rollback', method: 'POST', body: {version_id: 'old'},
  });
  assert.equal(h.api.getState().active.version_id, 'restored');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.wh('cockpit').querySelector('progress').value, 1);
  await h.command(h.wh('panel-history'), 'reset').emit('click');
  assert.deepEqual(h.calls.find(call => call.path === '/reset'), {path: '/reset', method: 'POST', body: {}});
  assert.equal(h.api.getState().isFactory, true);
  assert.equal(h.wh('cockpit'), null);
});

test('模型文本、属性及预览标题均按文本显示，拦截非法 CSS 与未知动作', async () => {
  const row = version('xss', XSS);
  Object.assign(row.spec.visual, {accent_color: '#fff; } body {display:none}', sidebar_width_px: '240px; color:red'});
  row.spec.composer.empty_title = XSS;
  row.spec.composer.suggestion_chips = [XSS];
  row.spec.composer.quick_chips = [
    {action: 'prefill_chat', label: XSS, prompt: '" autofocus onfocus="alert(9)'},
    {action: 'constructor', label: '非法动作', prompt: XSS},
  ];
  row.spec.nav_overrides[0].label = XSS;
  row.knowledge.domain_profile.name = XSS;
  row.knowledge.idea_blueprints[0].title = XSS;
  row.knowledge.domain_redlines[0].rule = XSS;
  row.spec.widgets[3].config.items[0].id = 'c1" autofocus onfocus="alert(9)';
  const h = harness(({path}) => path === '/presets' ? {presets: presets()} : {status: 'ok', versions: [row]});
  h.api.applyVersionData(row);
  h.api.previewVersionData(row);
  assert.equal(h.el('empty-state').querySelector('h2').textContent, XSS);
  assert.equal(h.wh('cockpit').querySelector('h2').textContent, XSS);
  assert.equal(h.wh('cockpit').querySelector('.wh-blueprint').querySelector('h4').textContent, XSS);
  assert.ok(h.wh('preview-banner').textContent.includes(XSS));
  assert.ok(h.el('act-projects').textContent.includes(XSS));
  assert.doesNotMatch(h.wh('runtime-style').textContent, /--accent:|--cursor-sidebar-width:|display:none\}/);
  assert.equal(h.document.querySelector('script'), null);
  assert.equal(h.document.querySelector('img'), null);
  assert.equal(h.wh('composer-bar').querySelectorAll('[data-wh-action]').length, 1);
  assert.equal(h.api.runAction('constructor', XSS), false);
  const action = h.action(h.wh('composer-bar'), 'prefill_chat');
  assert.equal(action.getAttribute('onfocus'), null);
  await action.emit('click');
  assert.equal(h.input.value, '" autofocus onfocus="alert(9)');
  h.api.cancelPreview();
  await h.api.openStudio();
  await h.click('tab-instruction');
  h.wh('instruction').value = '生成候选';
  await h.wh('instruction-form').emit('submit');
  assert.equal(h.wh('instruction-results').querySelector('h3').textContent, XSS);
  assert.equal(h.document.querySelector('script'), null);
});

test('首页和聊天重建后恢复已应用的驾驶舱与新空态的出厂文本', () => {
  const h = harness();
  h.api.applyVersionData(version());
  const cockpit = h.wh('cockpit');
  h.el('research-home').innerHTML = '<h1>刷新的首页</h1>';
  h.el('messages').innerHTML = '<div id="empty-state"><h2>新会话原始标题</h2><p>新副标题</p></div>';
  h.mutate();
  assert.equal(h.el('research-home').firstChild, cockpit);
  assert.equal(h.el('empty-state').querySelector('h2').textContent, '今天怎么测推理延迟？');
  h.api.restoreFactory();
  assert.equal(h.el('research-home').querySelector('h1').textContent, '刷新的首页');
  assert.equal(h.el('empty-state').querySelector('h2').textContent, '新会话原始标题');
});

test('无首页时在工作室预览区显示驾驶舱，并可从横幅取消', async () => {
  const h = harness(() => ({presets: presets()}), {home: false});
  await h.api.openStudio();
  await h.command(h.wh('presets-results'), 'preview-preset').emit('click');
  assert.equal(h.wh('studio-preview').firstChild, h.wh('cockpit'));
  assert.equal(h.wh('studio-preview').hidden, false);
  assert.equal(h.el('workspace-harness-modal').modal, false);
  await h.click('preview-cancel');
  assert.equal(h.wh('cockpit'), null);
  assert.equal(h.wh('studio-preview').hidden, true);
  assert.equal(h.el('workspace-harness-modal').modal, true);
});

test('启动离线时保持出厂界面，迟到的启动响应不会覆盖已应用版本', async () => {
  const offline = harness();
  await offline.document.emit('DOMContentLoaded');
  assert.deepEqual(offline.calls, [{path: '/active', method: 'GET', body: undefined}]);
  assert.equal(offline.api.getState().isFactory, true);
  assert.equal(offline.el('workspace-harness-modal'), null);
  assert.deepEqual(offline.effects, []);

  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const h = harness(() => pending);
  const booting = h.document.emit('DOMContentLoaded');
  h.api.applyVersionData(version('new', '刚应用的工作台'));
  resolve({status: 'ok', is_factory: false, active: version('old'), checklist_states: {}});
  await booting;
  assert.equal(h.api.getState().active.version_id, 'new');
  assert.match(h.document.querySelector('.shell-brand').textContent, /刚应用的工作台/);
});

test('关闭工作室后忽略旧生成响应，失败的预览确认保留取消入口', async () => {
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const h = harness(({path}) => {
    if (path === '/presets') return {presets: presets()};
    if (path === '/evolve/instruction') return pending;
    if (path === '/versions/new/apply') return {status: 'error', detail: '测试服务不可用'};
    throw Error(path);
  });
  await h.api.openStudio();
  await h.click('tab-instruction');
  h.wh('instruction').value = '第一轮';
  const running = h.wh('instruction-form').emit('submit');
  h.api.closeStudio();
  await h.api.openStudio();
  await h.click('tab-instruction');
  h.wh('instruction').value = '重新打开';
  resolve({status: 'ok', versions: [version('old')]});
  await running;
  assert.equal(h.wh('instruction').value, '重新打开');
  assert.equal(h.wh('instruction-results').querySelector('.wh-version-card'), null);
  h.api.previewVersionData(version('new'));
  await h.click('preview-confirm');
  assert.match(h.wh('preview-status').textContent, /测试服务不可用/);
  assert.equal(h.wh('preview-cancel').disabled, false);
  await h.click('preview-cancel');
  assert.equal(h.api.getState().isFactory, true);
});
