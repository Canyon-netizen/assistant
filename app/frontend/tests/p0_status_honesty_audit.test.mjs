import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const source = name => readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8');
const json = (data, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => data});
const timing = {checked_at: 1700000000, age_seconds: 2, ttl_seconds: 90};

// 共用 DOM 装置会解码文本，另保留原始 HTML 以核对转义。
const writtenHTML = new WeakMap();
const innerHTML = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
Object.defineProperty(Element.prototype, 'innerHTML', {
  ...innerHTML,
  set(value) {
    writtenHTML.set(this, value);
    innerHTML.set.call(this, value);
  },
});

function browser(markup, fetch = url => assert.fail('意外请求 ' + url)) {
  const document = new Element('document');
  document.innerHTML = '<head></head><body>' + markup + '</body>';
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.readyState = 'loading';
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => new Element(tag);
  const window = {addEventListener() {}};
  const context = ensureUtilInContext(vm.createContext({
    window, document, fetch, AbortController, URLSearchParams, console,
    setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
  }));
  return {
    document, window,
    run: (name, code = source(name)) => vm.runInContext(code, context, {filename: name + '.js'}),
  };
}

const busyDetail = '队列满 <b>正在等待</b>';
const busyRemedy = '稍后 <i>重试</i>';
const offlineDetail = '连接失败 <b>未监听</b>';
const offlineRemedy = '启动 <i>嵌入服务</i>';
const libraryCases = [
  {state: 'busy', label: '嵌入服务繁忙', backend_detail: busyDetail, remedy: busyRemedy,
    escaped: ['队列满 &lt;b&gt;正在等待&lt;/b&gt;', '稍后 &lt;i&gt;重试&lt;/i&gt;']},
  {state: 'unreachable', label: '嵌入服务不可达', backend_detail: offlineDetail, remedy: offlineRemedy,
    escaped: ['连接失败 &lt;b&gt;未监听&lt;/b&gt;', '启动 &lt;i&gt;嵌入服务&lt;/i&gt;']},
  {state: 'ok', label: '库存与后端就绪 · 待首次检索验证'},
  {state: 'partial', label: '部分覆盖（覆盖 75%） · 待首次检索验证', covered_pct: 75},
];

for (const {state, label, escaped, ...details} of libraryCases) {
  test('科研首页向量能力 · ' + state, async () => {
    const section = {status: 'ok', items: []};
    const model = {
      provider: 'ollama', model: 'qwen3:8b', configured: true, reachable: null,
      reason: '生成未验证', evidence: 'directory', status: 'unknown',
    };
    const vector = {state, backend_state: escaped ? state : 'ok',
      rows: state === 'partial' ? 75 : 100, configured: 'bge-m3', models: ['bge-m3'], ...details};
    const responses = {
      '/api/home/today': {must_read: section, waiting: section, in_progress: section},
      '/api/chat/status': {...model, available: false, runtime: model},
      '/api/papers/stats': {status: 'ok', db_exists: true, degraded: false, papers: 5, chunks: 100,
        embedded: vector.rows, index_legs: {body: {state: 'ok', rows: 100}, meta: {state: 'ok', rows: 5}, vector}},
      '/api/research-projects': {status: 'ok', projects: []},
      '/api/proactive/task-reminders': {status: 'ok', tasks: []},
      '/api/research-artifacts?limit=4': {status: 'ok', project: null, scope: 'registered_terminal_artifacts_current_files',
        notice: '核对产物', items: [], next_cursor: null},
      '/api/workflows/runs?limit=4&offset=0': {status: 'ok', runs: []},
    };
    const page = browser('<main id="research-home"></main>', async url => {
      assert.ok(Object.hasOwn(responses, url), url);
      return json(responses[url]);
    });
    page.run('project-artifacts');
    page.run('research-shell');
    await assert.doesNotReject(() => page.window.ResearchShell.refresh());

    const drawer = page.document.querySelector('.shell-cap-drawer');
    const grid = drawer.querySelector('.shell-capabilities-grid');
    const card = title => grid.querySelectorAll('.shell-capability')
      .find(node => node.querySelector('h3').textContent === title);
    const keyword = card('关键词检索').querySelector('.shell-cap-state');
    assert.equal(keyword.textContent, '索引数量一致');
    assert.equal(keyword.dataset.state, 'observed');

    const semantic = card('语义检索');
    const status = semantic.querySelector('.shell-cap-state');
    assert.equal(status.textContent, label);
    assert.equal(status.dataset.state, escaped ? 'warning' : 'unknown');
    const detail = semantic.querySelector('p').textContent;
    if (escaped) {
      assert.equal(drawer.open, true);
      assert.ok(detail.includes(details.backend_detail), detail);
      assert.ok(detail.includes(details.remedy), detail);
      for (const text of escaped) assert.ok(writtenHTML.get(grid).includes(text), text);
      assert.equal(semantic.querySelector('b, i'), null);
    } else {
      assert.match(detail, /查询后查看本次状态/);
    }
  });
}

const chatSource = source('chat');
const chatExports = 'loadHistoryPanel, loadSkillsPanel, loadFilesPanel,';

async function skillsPanel(response) {
  const page = browser('<div id="skills-list"></div>', async url => {
    assert.equal(url, '/api/llm/status');
    return response();
  });
  page.run('llm-runtime');
  // 从原闭包导出异步状态读取函数，保留真实渲染和技能清单。
  assert.ok(chatSource.includes(chatExports));
  page.run('chat', chatSource.replace(chatExports, chatExports + ' loadSkillsPanel_status,'));
  await page.window.Chat.loadSkillsPanel_status();
  const list = page.document.getElementById('skills-list');
  const hint = list.querySelector('.panel-hint');
  assert.ok(hint);
  return {list, hint};
}

const cloud = {provider: 'anthropic', model: 'claude-sonnet'};
const cli = {provider: 'codex_cli', model: 'gpt-5'};
const fresh = {status: 'ok', configured: true, ...cloud, evidence: 'generation',
  ...timing, reason: '最近收到有效回复'};
const chatCases = [
  {name: 'Ollama 目录可达', ollama: {model_names: ['qwen3:8b']}, state: 'unknown',
    runtime: {status: 'unknown', configured: true, provider: 'ollama', model: 'qwen3:8b',
      evidence: 'directory', reason: '目录可达，生成未验证'}, copy: /生成未验证/},
  ...[cloud, cli].flatMap(target => [
    {name: target.provider + ' 最近回复成功', runtime: {...fresh, ...target}, state: 'ok', copy: /✅ 最近回复成功/},
    {name: target.provider + ' 目录可达', runtime: {...fresh, ...target, evidence: 'directory'},
      state: 'unknown', copy: /生成未验证/},
  ]),
  {name: '生成观测到期', runtime: {...fresh, age_seconds: 90}, state: 'unknown', copy: /生成未验证/},
  {name: '未配置', runtime: {...fresh, status: 'unconfigured', configured: false, evidence: 'none'},
    state: 'unconfigured', copy: /设置中配置模型/},
  {name: '最近回复失败', runtime: {...fresh, status: 'error', reason: '生成请求失败'},
    state: 'error', copy: /最近回复失败/},
];

for (const {name, runtime, state, copy, ollama = {}} of chatCases) {
  test('技能面板模型状态 · ' + name, async () => {
    const {hint} = await skillsPanel(() => json({ollama, runtime}));
    assert.equal(hint.dataset.state, state);
    assert.match(hint.textContent, copy);
    assert.ok(hint.textContent.includes(runtime.provider + ' · ' + runtime.model));
    assert.doesNotMatch(hint.textContent, /LLM 就绪|未检测到本地模型/);
    if (state !== 'ok') assert.doesNotMatch(hint.textContent, /✅/);
  });
}

for (const [name, response, message] of [
  ['请求异常', () => { throw new Error('<img src=x onerror="alert(1)">'); }, /无法获取模型状态.*以下为内置技能清单/],
  ['HTTP 503', () => json({}, 503), /无法获取模型状态\(HTTP 503\).*以下为内置技能清单/],
]) {
  test('技能面板保留内置清单 · ' + name, async () => {
    const {hint, list} = await skillsPanel(response);
    assert.equal(hint.dataset.state, 'error');
    assert.match(hint.textContent, message);
    assert.doesNotMatch(hint.textContent, /✅/);
    assert.ok(list.querySelector('.skill-item'));
    if (name === '请求异常') {
      assert.match(hint.textContent, /<img src=x onerror="alert\(1\)">/);
      assert.ok(writtenHTML.get(list).includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;'));
      assert.equal(list.querySelector('img'), null);
    }
  });
}

test('技能面板转义 provider、model 和生成失败原因', async () => {
  const runtime = {...fresh, status: 'error', provider: '<b>云通道</b>',
    model: '<i>模型</i>', reason: '"><script>alert(1)</script>'};
  const {hint, list} = await skillsPanel(() => json({ollama: {}, runtime}));
  assert.equal(hint.dataset.state, 'error');
  assert.ok(hint.textContent.includes(runtime.provider + ' · ' + runtime.model));
  assert.ok(hint.title.includes(runtime.reason));
  const html = writtenHTML.get(list);
  assert.ok(html.includes('&lt;b&gt;云通道&lt;/b&gt; · &lt;i&gt;模型&lt;/i&gt;'));
  assert.ok(html.includes('&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;'));
  assert.equal(hint.querySelector('b, i, script'), null);
});

test('聊天状态使用主题定义的错误与警告颜色', () => {
  const code = chatSource.replace(/\/\*[\s\S]*?\*\/|(?<!\S)\/\/[^\r\n]*/g, '');
  assert.doesNotMatch(code, /var\(--red\b|var\(--warn\b/);
  assert.ok(code.includes('var(--error)'));
  assert.ok(code.includes('var(--warning, #f0a020)'));
});

const hasClass = (node, name) => node.className.split(/\s+/).includes(name);

for (const provider of ['claude_code', 'codex_cli', 'minimax_code', 'antigravity_cli']) {
  for (const [status, evidence, expected, saved, directory] of [
    ['unknown', 'directory', 'warn', '生成未验证', '生成尚未验证'],
    ['ok', 'generation', 'ok', '最近回复成功', ''],
    ['error', 'generation', 'error', '最近回复失败', '最近生成失败'],
    ['unconfigured', 'none', 'warn', '未完成配置', '尚未完成配置'],
  ]) {
    test('设置面板 CLI 状态 · ' + provider + ' / ' + status, () => {
      const page = browser('<div id="settings-status-cli"><div class="llm-status-text"></div></div>');
      const node = page.document.getElementById('settings-status-cli');
      node.classList.contains = name => hasClass(node, name);
      const data = {cli: {status: 'ok', message: '/usr/local/bin/claude'},
        runtime: {...fresh, provider, model: 'cli-model', status, evidence, configured: status !== 'unconfigured'}};
      page.run('llm-runtime');
      page.run('settings', source('settings') + '\n;data => { _llmStatusCache = data; renderLLMStatus(); }')(data);
      assert.equal(node.dataset.state, expected);
      assert.equal(node.className, 'llm-status ' + expected);
      assert.ok(node.textContent.includes('已保存配置：' + saved));
      assert.ok(node.textContent.includes('本机 CLI 已安装（/usr/local/bin/claude）'));
      if (directory) assert.ok(node.textContent.includes(directory));
    });
  }
}

for (const inModal of [true, false]) {
  test('设置选项卡切换 · ' + (inModal ? '局限于模态框' : '无模态框时回退到 document'), async () => {
    const tabs = `<nav class="settings-tabs">
      <button id="general-tab" class="tab active" data-tab="general">通用</button>
      <button id="llm-tab" class="tab" data-tab="llm">模型</button>
    </nav>
    <section id="tab-general" class="tab-panel active"></section>
    <section id="tab-llm" class="tab-panel"></section>`;
    const external = `<nav class="settings-tabs"><button id="external-tab" class="tab active">外部</button></nav>
      <section id="external-panel" class="tab-panel active"></section>`;
    const page = browser(inModal ? '<section id="settings-modal">' + tabs + '</section>' + external : tabs);
    const {document} = page;
    const get = id => document.getElementById(id);
    const modal = get('settings-modal');
    assert.equal(Boolean(modal), inModal);
    if (modal) modal.classList.contains = name => hasClass(modal, name);
    const tabSelector = '.settings-tabs .tab';
    // 共用 DOM 装置只支持简单选择器，在本夹具补上后代选择器。
    for (const root of [document, modal].filter(Boolean)) {
      const query = root.querySelectorAll.bind(root);
      root.querySelectorAll = selector => selector === tabSelector
        ? query('.settings-tabs').flatMap(nav => nav.querySelectorAll('.tab'))
        : query(selector);
    }
    const clicked = get('llm-tab');
    const closest = clicked.closest.bind(clicked);
    clicked.closest = selector => selector === tabSelector
      ? (document.querySelectorAll(tabSelector).find(tab => tab === clicked) ?? null)
      : closest(selector);
    const active = id => hasClass(get(id), 'active');
    assert.equal(active('general-tab'), true);
    assert.equal(active('tab-general'), true);
    assert.equal(active('llm-tab'), false);
    assert.equal(active('tab-llm'), false);

    page.run('settings', source('settings') + '\n;initSettingsTabs();');
    await assert.doesNotReject(() => clicked.emit('click'));

    assert.equal(active('llm-tab'), true);
    assert.equal(active('tab-llm'), true);
    assert.equal(active('general-tab'), false);
    assert.equal(active('tab-general'), false);
    if (inModal) {
      assert.equal(active('external-tab'), true);
      assert.equal(active('external-panel'), true);
    }
  });
}

const agentCases = [
  ...['directory', 'none', 'generation_cancelled', 'generation_limited']
    .map(evidence => ({name: evidence, observation: {evidence}})),
  {name: '未声明证据', observation: {}},
  {name: '新鲜生成观测', observation: {evidence: 'generation'}, healthy: true},
  {name: '观测达到 TTL', observation: {evidence: 'generation', age_seconds: 90}},
  {name: '首页已标记过期', observation: {evidence: 'generation'}, expired: true},
  {name: 'TTL 为零', observation: {evidence: 'generation', ttl_seconds: 0}},
  {name: '观测时长为负', observation: {evidence: 'generation', age_seconds: -1}},
  {name: '缺少有效观测时间戳', observation: {evidence: 'generation', checked_at: null}},
];

for (const {name, observation, healthy = false, expired = false} of agentCases) {
  test('Agent Hub 顶栏运行状态 · ' + name, async () => {
    const cliStatus = {status: 'ok', agents: []};
    const page = browser(`<nav id="tabbar"><button id="shell-runtime-pill">
      <span class="ah-runtime-software"></span><span class="ah-runtime-model"></span>
    </button></nav>`, async url => {
      assert.equal(url, '/api/cli-agents/status');
      return json(cliStatus);
    });
    page.run('agent-hub');
    const {AgentHub} = page.window;
    const data = {available: true, runtime: {...cloud, configured: true, reachable: true, status: 'ok',
      available: true, ...timing, age_seconds: 5, ...observation}};
    assert.equal(AgentHub.formatRuntimeBadge(data, cliStatus, expired).healthy, healthy);
    await AgentHub.refreshTopbar({model: {data, expired}});
    const pill = page.document.getElementById('shell-runtime-pill');
    assert.equal(pill.dataset.health, healthy ? 'healthy' : 'unknown');
  });
}

async function mountFiles({paper, vector} = {}) {
  const page = browser('<main id="files-list"></main>', async url => {
    const path = new URL(url, 'https://example.test').pathname;
    if (path === '/api/papers/stats') return json({
      status: 'ok', papers: 5, with_fulltext: 5, chunks: 120,
      index_legs: {vector: {state: 'partial', rows: 90, configured: 'bge-m3', covered_pct: 75, ...vector}},
    });
    assert.equal(path, '/api/papers');
    return json({status: 'ok', total: paper ? 1 : 0, papers: paper ? [paper] : []});
  });
  page.run('files-index');
  const root = page.document.getElementById('files-list');
  await page.window.FilesIndex.mount();
  return root;
}

const fileRows = [
  {name: '正文向量齐全，参考文献跳过',
    vector: {state: 'partial', chunks: 10, vectors: 7, fillable_missing: 0, unfillable_missing: 3,
      semantic_ok: true, what: '正文向量已齐'},
    badge: '有向量', accent: true, notes: [/3 块参考文献按策略跳过（非欠账）/], absent: /待补|部分向量/},
  {name: '正文欠账与参考文献跳过并存',
    vector: {state: 'partial', chunks: 10, vectors: 4, fillable_missing: 4, unfillable_missing: 2, semantic_ok: false},
    badge: '部分向量 · 正文缺 4 块待补', notes: [/2 块参考文献按策略跳过（非欠账）/]},
  {name: '正文尚无向量',
    vector: {state: 'none', chunks: 6, vectors: 0, fillable_missing: 6, unfillable_missing: 0, semantic_ok: false},
    badge: '无向量 · 正文缺 6 块待补'},
  {name: '只有按策略跳过的参考文献',
    vector: {state: 'none', chunks: 5, vectors: 0, fillable_missing: 0, unfillable_missing: 5, semantic_ok: false},
    badge: '参考文献按策略跳过（非欠账）', notes: [/无需回填/], absent: /待补/},
  {name: '向量库存未测量',
    vector: {state: 'missing', chunks: null, vectors: null, fillable_missing: null, unfillable_missing: null, semantic_ok: false},
    badge: '向量状态未知', notes: [/— 块 \/ — 向量/]},
];

for (const {name, vector, badge, accent = false, notes = [], absent} of fileRows) {
  test('文件索引条目 · ' + name, async () => {
    const root = await mountFiles({paper: {id: 'paper-1', title: name, vector}});
    const row = root.querySelector('.fi-row');
    assert.ok(row);
    const status = row.querySelectorAll('.fi-badge').find(node => node.textContent === badge);
    assert.ok(status, '缺少向量徽标：' + badge);
    assert.equal(hasClass(status, 'fi-badge-accent'), accent);
    for (const note of notes) assert.match(row.textContent, note);
    if (absent) assert.doesNotMatch(row.textContent, absent);
  });
}

for (const {name, vector, notes, absent} of [
  {name: '正文欠账单独计数', vector: {fillable_missing: 12, unfillable_missing: 30, semantic_ok: false},
    notes: [/正文待补 12 块/, /30 块参考文献按策略跳过（非欠账）/]},
  {name: '正文已全覆盖', vector: {fillable_missing: 0, unfillable_missing: 30, semantic_ok: true},
    notes: [/正文已全覆盖，30 块参考文献按策略跳过（非欠账）/], absent: /待补/},
  {name: '兼容未提供缺块数的统计', vector: {state: 'partial'},
    notes: [/覆盖 75% · 部分覆盖/, /参考文献段按策略跳过（非欠账）/]},
]) {
  test('文件索引统计 · ' + name, async () => {
    const root = await mountFiles({vector});
    const text = root.querySelector('.fi-stats').textContent;
    for (const note of notes) assert.match(text, note);
    if (absent) assert.doesNotMatch(text, absent);
  });
}

for (const [name, status, router, expected] of [
  ['未配置', 200, {router_configured: false}, '未配置路由器（仅本地任务）'],
  ['未声明', 200, {}, '总控服务可达 · 路由配置未声明'],
  ['已配置', 200, {router_configured: true}, '在线'],
  ['HTTP 503', 503, {}, '连接失败'],
]) {
  test('SuperAgent 路由器状态 · ' + name, async () => {
    const page = browser('', async url => {
      const path = new URL(url, 'https://example.test').pathname;
      if (path === '/api/superagent/overview') {
        return json({status: 'ok', ...router, watchdog: {running: false}}, status);
      }
      if (path === '/api/superagent/tasks') return json({status: 'ok', tasks: []});
      if (path === '/api/superagent/approvals') return json({status: 'ok', approvals: []});
      assert.fail('意外请求 ' + url);
    });
    const create = page.document.createElement;
    page.document.createElement = tag => {
      const node = create(tag);
      if (tag === 'dialog') {
        const query = node.querySelector.bind(node);
        node.querySelector = selector => {
          const child = query(selector);
          if (selector === '#sa-close' && child) child.focus = () => {};
          return child;
        };
      }
      return node;
    };
    page.run('superagent-console');
    await page.window.SuperAgentConsole.open();
    assert.equal(page.document.getElementById('sa-router-status').textContent, expected);
  });
}
