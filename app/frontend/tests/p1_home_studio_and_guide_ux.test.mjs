import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createContext, runInContext } from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');

function sandbox() {
  const document = new Element('document');
  class BrowserElement extends Element {
    get innerHTML() { return super.innerHTML; }
    set innerHTML(html) {
      super.innerHTML = html;
      for (const child of walk(this)) Object.setPrototypeOf(child, BrowserElement.prototype);
    }
    get firstChild() { return this.children[0] ?? null; }
    get parentElement() { return this.parentNode === document ? null : this.parentNode; }
    get isConnected() { return document.contains(this); }
    getAttribute(name) { return this[name] ?? null; }
    removeAttribute(name) {
      if (name === 'open') this.open = false;
      else delete this[name];
    }
    contains(node) { return this === node || walk(this).includes(node); }
    focus() { document.activeElement = this; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    matches(selector) {
      const base = selector.replace(/\[[^\]]+\]/g, '');
      if (base.startsWith('.') && !this.className.split(/\s+/).includes(base.slice(1))) return false;
      if (base.startsWith('#') && this.id !== base.slice(1)) return false;
      if (/^[a-z]/.test(base) && this.tag !== base) return false;
      return [...selector.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, name, expected]) => {
        const value = name.startsWith('data-')
          ? this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())]
          : this[name];
        return expected === undefined ? value !== undefined && value !== false : value === expected;
      });
    }
    querySelectorAll(selector) {
      const parts = selector.split(',').map(part => part.trim());
      return walk(this).filter(node => parts.some(part => node.matches(part)));
    }
    closest(selector) {
      for (let node = this; node instanceof BrowserElement; node = node.parentNode) {
        if (node.matches(selector)) return node;
      }
      return null;
    }
  }
  document.contains = node => walk(document).includes(node);
  document.createElement = tag => new BrowserElement(tag);
  document.getElementById = id => walk(document).find(node => node.id === id) ?? null;
  document.querySelectorAll = BrowserElement.prototype.querySelectorAll;
  document.readyState = 'loading';
  document.documentElement = document.appendChild(document.createElement('html'));
  document.head = document.documentElement.appendChild(document.createElement('head'));
  document.body = document.documentElement.appendChild(document.createElement('body'));

  const requests = [];
  const responses = new Map([
    ['/api/quota-center/overview', { pools: [] }],
    ['/api/cli-agents/status', { agents: [] }],
  ]);
  const context = createContext({
    document, AbortController, URL,
    addEventListener: document.addEventListener.bind(document),
    getComputedStyle: () => ({ display: 'block', visibility: 'visible' }),
    // 请求超时和工作台轮询由本用例之外的测试覆盖。
    setTimeout: () => 1, clearTimeout() {},
    setInterval: () => 1, clearInterval() {},
    async fetch(url, { method = 'GET' } = {}) {
      requests.push({ url, method });
      const body = responses.get(url);
      return { ok: body !== undefined, status: body === undefined ? 503 : 200,
        json: async () => structuredClone(body ?? { detail: '服务暂不可用' }) };
    },
  });
  context.window = context;
  ensureUtilInContext(context);
  function add(id, tag = 'div') {
    const node = document.createElement(tag);
    node.id = id;
    return document.body.appendChild(node);
  }
  function load(...modules) {
    for (const module of modules) {
      const filename = '../js/' + module + '.js';
      runInContext(read(filename), context, { filename });
    }
  }
  return { context, document, add, load, requests, responses };
}

function required(root, selector) {
  const node = root.querySelector(selector);
  assert.ok(node, '缺少元素 ' + selector);
  return node;
}

const section = (items = [], status = 'ok') => ({ status, items });
const pending = (hex, title) => ({
  id: hex.repeat(32), title, task_status: 'pending', due_at: 1700000000,
});
const waitingTask = pending('a', '确认实验方案');
const runningTask = pending('b', '检查实验日志');

async function home({ today = {}, tasks = [], projects = [], runs = [] } = {}) {
  const h = sandbox();
  const { context, document, responses } = h;
  const host = h.add('research-home');
  const actions = [];
  let initialRefresh;
  context.Chat = {
    setActivity(view) {
      actions.push(['view', view]);
      if (view === 'home') initialRefresh = context.ResearchShell.refresh();
    },
    toast(message) { assert.fail(message); },
  };
  context.PaperFeedback = { mount() {} };
  responses.set('/api/home/today', {
    must_read: section(), waiting: section(), in_progress: section(), ...today,
  });
  responses.set('/api/chat/status', {
    provider: '', model: '', configured: false, reachable: false, available: false,
    runtime: { provider: '', model: '', configured: false, reachable: false,
      status: 'unconfigured', evidence: 'none', reason: '尚未配置' },
  });
  responses.set('/api/papers/stats', {
    status: 'ok', db_exists: false, degraded: false, papers: 0, chunks: 0, embedded: 0,
    index_legs: { body: { state: 'missing', rows: 0 }, meta: { state: 'missing', rows: 0 },
      vector: { state: 'none', rows: 0, configured: '', models: [] } },
  });
  responses.set('/api/research-projects', { status: 'ok', projects });
  responses.set('/api/proactive/task-reminders', { status: 'ok', tasks });
  responses.set('/api/workflows/runs?limit=4&offset=0', { status: 'ok', runs });
  responses.set('/api/research-artifacts?limit=4', {
    status: 'ok', items: [], next_cursor: null, project: null,
    scope: 'registered_terminal_artifacts_current_files', notice: '',
  });
  h.load('paper-card', 'project-artifacts', 'research-shell');
  await document.emit('DOMContentLoaded');
  context.Chat.setActivity('home');
  assert.ok(initialRefresh);
  await initialRefresh;
  return { ...h, host, actions };
}

const taskCard = host => required(host, '[data-home-card="tasks"]');
const taskTitles = card => card.querySelectorAll('.shell-task-row').map(row => required(row, 'strong').textContent);

for (const [column, item] of [
  ['waiting', { title: waitingTask.title }],
  ['in_progress', { task_id: waitingTask.id, title: '实验方案等待复核' }],
]) {
  test(`首页从 ${column} 折叠一项任务并保留其余任务`, async () => {
    const { host } = await home({ today: { [column]: section([item]) }, tasks: [waitingTask, runningTask] });
    assert.match(required(host, `[data-today-section="${column}"]`).textContent, new RegExp(item.title));
    const card = taskCard(host);
    assert.deepEqual(taskTitles(card), [runningTask.title]);
    assert.match(required(card, '.shell-card-foot').textContent, /已折叠 1 项今日重点中展示的任务/);
  });

  test(`首页 ${column} 不可用时保留任务`, async () => {
    const { host } = await home({ today: { [column]: section([item], 'unavailable') }, tasks: [waitingTask] });
    assert.deepEqual(taskTitles(taskCard(host)), [waitingTask.title]);
  });
}

test('首页全部任务已展示时只显示紧凑提示，聚合失败后恢复任务列表', async () => {
  const { host, context, responses } = await home({
    today: {
      waiting: section([{ title: waitingTask.title }]),
      in_progress: section([{ task_id: runningTask.id, title: '运行状态' }]),
    },
    tasks: [waitingTask, runningTask],
  });
  assert.deepEqual(taskTitles(taskCard(host)), []);
  assert.equal(required(taskCard(host), '.shell-tasks-covered').textContent, '以上任务均已在今日重点中展示');
  responses.delete('/api/home/today');
  await context.ResearchShell.refresh();
  assert.deepEqual(taskTitles(taskCard(host)), [waitingTask.title, runningTask.title]);
});

const quickstart = host => required(host, '.shell-quickstart-fold');
test('首页冷启动默认折叠三步指南', async () => {
  const { host } = await home();
  assert.equal(quickstart(host).tag, 'details');
  assert.equal(quickstart(host).open, false);
});

for (const [name, activity] of [
  ['活跃课题', { projects: [{ id: 'c'.repeat(32), title: '课题', objective: '目标', stage: 'literature', status: 'active' }] }],
  ['保存的运行', { runs: [{ run_id: 'run-1', name: '实验', status: 'ok', steps: [] }] }],
]) {
  test(`首页有${name}时默认折叠指南并记住手动选择`, async () => {
    const { host, context } = await home(activity);
    assert.equal(quickstart(host).open, false);
    for (const open of [true, false]) {
      const details = quickstart(host);
      const summary = required(details, '.shell-quickstart-summary');
      assert.equal(summary.tag, 'summary');
      assert.equal(summary.textContent, '查看三步研究指南');
      await summary.emit('click');
      // 共享 DOM 助手不执行 summary 的浏览器默认动作。
      details.open = !details.open;
      assert.equal(details.open, open);
      await context.ResearchShell.refresh();
      assert.equal(quickstart(host).open, open);
    }
  });
}

test('今日必读可一键精读，工作台缺失时礼貌提示，点击不新增请求', async () => {
  const paperId = '1706.03762v1';
  const { host, context, actions, requests, document } = await home({
    today: { must_read: section([{ id: 'arxiv:' + paperId, title: '今日必读论文', why: '相关研究' }]) },
  });
  const card = required(host, '.shell-today-paper-actions');
  const readButton = required(card, '[data-home-action="read-paper"]');
  assert.equal(readButton.textContent, '精读');
  assert.equal(required(card, '[data-home-action="paper"]').textContent, '在库里打开');
  assert.equal(requests.length, 7);
  assert.ok(requests.every(({ method }) => method === 'GET'));

  context.ReadingWorkbench = { openPaper: id => actions.push(['paper', id]) };
  await readButton.emit('click');
  assert.equal(document.body.dataset.activeView, 'reading');
  assert.deepEqual(actions, [['view', 'chat'], ['view', 'home'], ['view', 'reading'], ['paper', paperId]]);
  assert.equal(requests.length, 7);

  delete context.ReadingWorkbench;
  await readButton.emit('click');
  const toast = required(document, '#shell-toast');
  assert.equal(toast.getAttribute('aria-live'), 'polite');
  assert.match(toast.textContent, /阅读工作台暂未就绪.*论文库/);
  assert.equal(actions.length, 4);
  assert.equal(requests.length, 7);
});

const studios = [
  ['code-workbench', 'code'],
  ['gpu-cluster', 'gpu'],
  ['paper-studio', 'paper'],
  ['paper-figure-studio', 'figure'],
  ['token-efficiency', 'token-efficiency'],
  ['multi-option', 'multi-option'],
  ['workspace-harness', 'workspace-harness'],
  ['superagent-console', 'superagent'],
  ['quota-command-center', 'quota-command'],
  ['subagent-squad-studio', 'subagent-squads'],
];
const studioIds = studios.map(([, id]) => id).sort();

function studioSandbox() {
  const h = sandbox();
  h.add('view-studio');
  h.document.body.dataset.activeView = 'reading';
  h.load('shell-registry', 'studio-host', ...studios.map(([module]) => module));
  return h;
}

test('工作台目录包含全部十项，且目录及条目均冻结', () => {
  const { context } = studioSandbox();
  const available = context.StudioHost.listAvailable();
  assert.ok(Array.isArray(available) && Object.isFrozen(available));
  assert.ok(available.every(Object.isFrozen));
  assert.deepEqual(Array.from(available, item => item.id).sort(), studioIds);

  const squad = context.RAShellRegistry.getStudio('subagent-squads');
  assert.ok(squad);
  assert.equal(squad.id, 'subagent-squads');
  assert.equal(squad.popoverGroup, 'agents');
  assert.equal(squad.title, '子智能体与小队');

  const standalone = sandbox();
  assert.doesNotThrow(() => standalone.load('subagent-squad-studio'));
  assert.equal(typeof standalone.context.SubagentSquadStudio.open, 'function');
  assert.equal(standalone.context.RAShellRegistry, undefined);
});

test('工作台切换器分组展示十个入口，可打开和恢复工作台，返回时保活', async () => {
  const { context, document } = studioSandbox();
  const host = context.StudioHost;
  await context.QuotaCommandCenter.open();
  const quota = required(document, '#quota-command-modal');
  const bar = required(document, '#studio-keepalive-bar');
  const back = required(bar, '#studio-back-btn');
  const tabs = required(bar, '#studio-keepalive-tabs');
  const trigger = required(bar, '#studio-switcher-btn');
  const menu = required(bar, '#studio-switcher-menu');
  const tabLabels = () => bar.querySelectorAll('[role="tab"]').map(tab => tab.textContent);
  const item = id => required(menu, `[role="menuitem"][data-studio-switch-id="${id}"]`);
  assert.deepEqual(bar.children, [back, tabs, trigger.parentElement]);
  assert.equal(menu.parentElement, trigger.parentElement);
  assert.equal(back.textContent, '← 返回');
  assert.equal(trigger.textContent, '+ 切换工作台 ▾');
  assert.equal(menu.getAttribute('role'), 'menu');
  assert.deepEqual(tabLabels(), ['配额调度总控']);
  assert.equal(menu.hidden, true);

  await trigger.emit('click');
  assert.equal(menu.hidden, false);
  assert.equal(trigger.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(menu.querySelectorAll('[role="menuitem"]').map(node => node.dataset.studioSwitchId).sort(), studioIds);
  assert.deepEqual(menu.querySelectorAll('.ra-studio-switcher-group').map(node => node.textContent),
    ['核心工作台', '智能体与多方案', '配额与效率']);
  const available = host.listAvailable();
  let group;
  const groupIds = new Map([
    ['核心工作台', 'core'], ['智能体与多方案', 'agents'], ['配额与效率', 'quota'],
  ]);
  for (const node of menu.children) {
    if (node.matches('.ra-studio-switcher-group')) group = groupIds.get(node.textContent);
    else {
      const studio = available.find(entry => entry.id === node.dataset.studioSwitchId);
      assert.ok(studio);
      assert.equal(studio.popoverGroup, group, studio.id);
    }
  }
  assert.equal(required(item('quota-command'), '.ra-studio-switcher-state').textContent, '当前');
  assert.deepEqual(tabLabels(), ['配额调度总控']);

  await item('subagent-squads').emit('click');
  assert.equal(menu.hidden, true);
  assert.equal(host.current()?.id, 'subagents');
  await context.SubagentSquadStudio.open(); // 等待点击已发起的初始化请求完成。
  assert.deepEqual(tabLabels(), ['配额调度总控', '子智能体与小队']);

  await trigger.emit('click');
  assert.equal(required(item('quota-command'), '.ra-studio-switcher-state').textContent, '已打开');
  const current = item('subagent-squads');
  assert.equal(required(current, '.ra-studio-switcher-state').textContent, '当前');
  current.focus();
  await current.emit('keydown', { key: 'Escape' });
  assert.equal(menu.hidden, true);
  assert.equal(trigger.getAttribute('aria-expanded'), 'false');
  assert.equal(document.activeElement, trigger);

  await trigger.emit('click');
  assert.equal(menu.hidden, false);
  await document.body.emit('click');
  assert.equal(menu.hidden, true);

  await trigger.emit('click');
  await item('quota-command').emit('click');
  assert.equal(menu.hidden, true);
  assert.equal(host.current()?.id, 'quota-command');
  assert.equal(host.isMounted(quota), true);

  await back.emit('click');
  assert.equal(document.body.dataset.activeView, 'reading');
  assert.equal(host.current(), null);
  assert.equal(quota.hidden, true);
  assert.equal(host.listKept().find(entry => entry.id === 'quota-command')?.active, false);
});

test('配额中心套件栏可直达 Token 效率和预算接力', async () => {
  const { context, document, load } = sandbox();
  const opened = [];
  context.TokenEfficiencyPanel = { open: () => opened.push('efficiency') };
  context.BudgetRelayUI = { openStudio: () => opened.push('relay') };
  load('quota-command-center');
  await context.QuotaCommandCenter.open();
  const suite = required(document, '.qcc-suite-bar');
  assert.equal(required(suite, '.qcc-suite-current').textContent, '⚡ 4 池配额调度总控');
  for (const [action, label] of [
    ['efficiency', '📊 Token 效率分析'],
    ['relay', '🔁 接力与预算策略'],
  ]) {
    const button = required(suite, `[data-qcc-action="${action}"]`);
    assert.equal(button.textContent, label);
    await button.emit('click');
  }
  assert.deepEqual(opened, ['efficiency', 'relay']);
});

test('预算接力的配额与效率入口先关闭接力对话框', async () => {
  const { context, document, add, load } = sandbox();
  const trigger = add('shell-budget-pill', 'button');
  const opened = [];
  let dialog;
  const record = destination => ({ trigger: anchor }) => {
    assert.equal(dialog.open, false);
    assert.equal(dialog.isConnected, false);
    assert.equal(anchor, trigger);
    opened.push(destination);
  };
  context.QuotaCommandCenter = { open: record('quota') };
  context.TokenEfficiencyPanel = { open: record('efficiency') };
  load('budget-relay');
  for (const [action, label] of [
    ['open-quota-center', '⚡ 进入 4 池配额调度总控'],
    ['open-token-efficiency', '📊 Token 效率分析'],
  ]) {
    await context.BudgetRelayUI.openStudio(trigger);
    dialog = required(document, '#budget-relay-studio');
    assert.equal(dialog.open, true);
    const callout = required(dialog, '.br-quota-callout');
    const button = required(callout, `[data-br-action="${action}"]`);
    assert.equal(button.textContent, label);
    if (action === 'open-quota-center') assert.ok(button.matches('.br-primary'));
    await button.emit('click');
  }
  assert.deepEqual(opened, ['quota', 'efficiency']);
});

test('使用指南说明工作台、组会 PPT 和文献切换，并能直达两个工作台', async () => {
  const { context, document, load } = sandbox();
  load('quick-guide');
  context.QuickGuide.open(undefined, 1);
  const dialog = required(document, '#ra-quick-guide-dialog');
  assert.equal(dialog.open, true);
  const mapTab = required(dialog, '#ra-guide-tab-1');
  assert.equal(mapTab.textContent, '分清每个入口');
  assert.equal(mapTab.getAttribute('aria-selected'), 'true');
  const mapPanel = required(dialog, '#ra-guide-panel-1');
  assert.equal(mapPanel.hidden, false);
  const definitions = new Map(mapPanel.querySelectorAll('dt').map(term => {
    const siblings = term.parentElement.children;
    return [term.textContent, siblings[siblings.indexOf(term) + 1].textContent];
  }));
  assert.ok(definitions.has('⚡ 多模型配额调度总控 (QuotaCommandCenter)'));
  assert.ok(definitions.has('👥 子智能体与小队 (SubagentSquadStudio)'));
  assert.match(definitions.get('汇报'), /组会 PPT/);
  assert.match(definitions.get('阅读'), /文献与精读.*一键切换精读\/论文库\/索引/);

  const taskTab = required(dialog, '#ra-guide-tab-0');
  const taskPanel = required(dialog, '#ra-guide-panel-0');
  const opened = [];
  for (const [name, label] of [
    ['SubagentSquadStudio', '子智能体与小队'],
    ['QuotaCommandCenter', '配额调度总控'],
  ]) {
    context[name] = { open() {
      assert.equal(dialog.open, false);
      opened.push(name);
    } };
    assert.equal(taskTab.textContent, '我想做什么');
    await taskTab.emit('click');
    assert.equal(taskPanel.hidden, false);
    const shortcut = taskPanel.querySelectorAll('button').find(button => button.textContent === label);
    assert.ok(shortcut, label);
    await shortcut.emit('click');
    assert.equal(dialog.open, false);
    if (name === 'SubagentSquadStudio') context.QuickGuide.open();
  }
  assert.deepEqual(opened, ['SubagentSquadStudio', 'QuotaCommandCenter']);
});

function cssRule(css, selector) {
  const rule = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .find(([, selectors]) => selectors.split(',').some(item => item.trim() === selector));
  assert.ok(rule, '缺少 CSS 规则 ' + selector);
  return rule[2];
}

test('无顶栏工作台为两侧按钮预留空间，并保留切换菜单层级与首页样式', () => {
  const html = read('../index.html');
  const cursor = read('../css/cursor-overhaul.css').replace(/\/\*[\s\S]*?\*\//g, '');
  const shell = read('../css/research-shell.css');
  assert.doesNotMatch(html, /<[^>]+\bid="tabbar"/);
  assert.match(html, /<main id="main">\s*<button[^>]*id="shell-nav-toggle"[\s\S]*?<section id="view-studio"[^>]*data-view-panel="studio"/);
  assert.match(cssRule(cursor, '#studio-keepalive-bar'),
    /padding-inline-start:\s*max\(10px, calc\(8px \+ var\(--shell-corner-offset, 0px\)\)\)/);
  assert.match(cssRule(cursor, 'body:not(.copilot-docked) #main:has(> .shell-corner-btn--right) #studio-keepalive-bar'),
    /padding-inline-end:\s*42px/);
  assert.match(cssRule(cursor, '.ra-studio-switcher-menu'), /max-width:\s*min\(300px, calc\(100vw - 24px\)\)/);
  assert.match(cssRule(cursor, '#studio-keepalive-bar'), /(?:^|;)\s*overflow:\s*visible\s*;/);
  assert.match(cssRule(cursor, '.ra-studio-switcher-menu'), /(?:^|;)\s*z-index:\s*var\(--z-dropdown\)\s*;/);
  for (const selector of ['.shell-quickstart-fold', '.shell-tasks-covered', '.shell-today-paper-actions', '.br-quota-callout']) {
    cssRule(shell, selector);
  }
  assert.doesNotMatch(read('../css/cursor-overhaul.css'), /!important/i);
});

test('本波涉及的源文件与测试使用 LF 并以换行结尾', () => {
  for (const filename of [
    '../css/cursor-overhaul.css', '../css/research-shell.css',
    '../js/research-shell.js', '../js/studio-host.js', '../js/subagent-squad-studio.js',
    '../js/quota-command-center.js', '../js/budget-relay.js', '../js/quick-guide.js',
    './p1_home_studio_and_guide_ux.test.mjs',
  ]) {
    const source = read(filename);
    assert.ok(!source.includes('\r') && source.endsWith('\n'), filename);
  }
});
