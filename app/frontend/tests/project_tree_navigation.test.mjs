import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { setImmediate } from 'node:timers/promises';
import { createContext, runInContext } from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

const source = readFileSync(new URL('../js/project-context.js', import.meta.url), 'utf8');
const FIRST = 'a'.repeat(32);
const SECOND = 'b'.repeat(32);
const ARCHIVED = 'c'.repeat(32);
const ACTIVE_KEY = 'ra_active_project_v1';
const EXPANDED_KEY = 'ra_expanded_projects_v1';
const ENDPOINT = '/api/research-projects?include_archived=true';
const EVENT = 'ra:project-changed';
const title = '<img src=x> “实验” & "计划"';
const activeProjects = [
  { id: FIRST, title, stage: 'literature', status: 'active' },
  { id: SECOND, title: '课题二', stage: 'idea_review', status: 'active' },
];
const archive = { id: ARCHIVED, title: '历史课题', stage: 'submission', status: 'archived' };

function harness({ storage = new Map(), projects = activeProjects, early = false, clock = {}, dialog = false } = {}) {
  const document = new Element('document');
  const windowEvents = new Element('window');
  class TestElement extends Element {
    constructor(tag) {
      super(tag);
      this.classList.contains = name => this.className.split(/\s+/).includes(name);
    }
    get innerHTML() { return super.innerHTML; }
    set innerHTML(value) {
      super.innerHTML = value;
      for (const node of walk(this)) Object.setPrototypeOf(node, TestElement.prototype);
    }
    get tagName() { return this.tag.toUpperCase(); }
    contains(node) { return this === node || walk(this).includes(node); }
    getAttribute(name) { return this[name] ?? null; }
    focus() { document.activeElement = this; }
  }
  document.readyState = 'loading';
  document.getElementById = id => document.querySelector('#' + id);
  if (dialog) document.createElement = tag => {
    const element = new TestElement(tag);
    if (tag === 'dialog') {
      element.showModal = () => { element.open = true; };
      element.close = () => { element.open = false; };
    }
    return element;
  };
  document.body = document.appendChild(new TestElement('body'));
  const tree = new TestElement();
  tree.id = 'sidebar-projects-tree';
  tree.setAttribute('role', 'tree');
  const toggle = document.body.appendChild(new TestElement('button'));
  toggle.id = 'shell-nav-toggle';
  if (!early) document.body.appendChild(tree);

  const requests = [];
  const calls = [];
  const changes = [];
  const response = {
    projects,
    ok: true,
    wait: null,
    createError: '',
  };
  class CustomEvent {
    constructor(type, { detail }) {
      this.type = type;
      this.detail = detail;
    }
  }
  const context = createContext({
    document, CustomEvent, AbortController, setTimeout, clearTimeout, crypto: { randomUUID },
    ...clock,
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
    addEventListener: windowEvents.addEventListener.bind(windowEvents),
    dispatchEvent(event) {
      for (const listener of windowEvents.events[event.type] || []) listener(event);
    },
    async fetch(url, options) {
      requests.push({ url, ...options });
      if (dialog && url === '/api/research-projects/workspace-defaults') {
        return { ok: true, json: async () => ({
          status: 'ok', default_root: '/home/user/NexusWorkspaces',
          suggested_dirs: [{ name: '最近项目', path: '/work/recent' }],
        }) };
      }
      if (dialog && url === '/api/research-projects/pick-folder') {
        return { ok: true, json: async () => ({ status: 'ok', path: '/work/chosen/', name: 'chosen' }) };
      }
      if (dialog && url === '/api/research-projects' && options.method === 'POST') {
        if (response.createError) return { ok: false, status: 422, json: async () => ({ detail: response.createError }) };
        const { request_id, title, workspace_dir, objective, stage } = JSON.parse(options.body);
        const project = { id: request_id, title, workspace_dir, objective, stage, status: 'active' };
        response.projects = [...response.projects, project];
        return { ok: true, json: async () => ({ status: 'ok', project }) };
      }
      if (response.wait) await response.wait;
      return { ok: response.ok, json: async () => ({ projects: response.projects }) };
    },
    ProjectWorkbench: { open: (...args) => calls.push(['projects', ...args]) },
    ResearchShell: {
      open: view => calls.push(['shell', view]),
      toast: (...args) => { if (dialog) calls.push(['toast', ...args]); },
    },
    ReadingWorkbench: { selectProject: id => calls.push(['reading', id]) },
    IdeationWorkbench: { selectProject: id => calls.push(['ideas', id]) },
    CodeWorkbench: { open: options => calls.push(['code', { ...options }]) },
    PaperStudio: { open: options => calls.push(['paper', { ...options }]) },
    ProactiveClient: { openTab: (tab, options) => calls.push(['proactive', tab, { ...options }]) },
    Chat: { setActivity: view => calls.push(['chat', view]) },
  });
  context.window = context;
  context.addEventListener(EVENT, event => changes.push(event.detail));
  runInContext(source, context, { filename: 'project-context.js' });
  const api = context.ProjectContext;
  const nodes = () => tree.querySelectorAll('.shell-project-node');
  const node = id => nodes().find(item => item.dataset.projectId === id);
  const action = name => tree.querySelectorAll('[data-pc-action]').find(item => item.dataset.pcAction === name);
  const current = () => tree.querySelectorAll('.shell-phase-btn')
    .filter(button => button.getAttribute('aria-current') === 'page');
  return {
    api, context, document, tree, toggle, storage, requests, calls, changes, response, nodes, node, action, current,
    async ready() {
      if (early) {
        document.body.appendChild(tree);
        document.readyState = 'interactive';
        await document.emit('DOMContentLoaded');
      }
      await api.init();
    },
    activity(name) { context.dispatchEvent(new CustomEvent('activity-changed', { detail: { name } })); },
  };
}

test('立即显示骨架，初始化只拉取一次，校验项目并默认展开首个活跃项目', async () => {
  const h = harness({ projects: [
    { ...activeProjects[0], id: FIRST + '\n' },
    { ...activeProjects[0], id: 'z'.repeat(32) },
    { ...activeProjects[0], title: 0 },
    { ...activeProjects[0], stage: null },
    { ...activeProjects[0], status: 'unknown' },
    ...activeProjects, archive,
  ] });
  assert.match(h.tree.textContent, /正在读取项目…/);
  await Promise.all([h.ready(), h.api.refresh()]);
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].url, ENDPOINT);
  assert.ok(h.requests[0].signal instanceof AbortSignal);
  assert.deepEqual(Array.from(h.api.getProjects(), project => project.id), [FIRST, SECOND, ARCHIVED]);
  assert.deepEqual(Array.from(h.api.getActiveProjects(), project => project.id), [FIRST, SECOND]);
  assert.equal(h.api.getArchivedProjects()[0].id, ARCHIVED);
  h.api.getProjects().pop();
  assert.equal(h.api.getProjects().length, 3);
  assert.equal(h.api.getActiveId(), FIRST);
  assert.equal(h.storage.get(ACTIVE_KEY), FIRST);
  assert.equal(h.node(FIRST).dataset.activeProject, 'true');
  assert.equal(h.node(FIRST).dataset.expanded, 'true');
  assert.equal(h.node(SECOND).dataset.expanded, 'false');
  assert.equal(h.node(FIRST).querySelector('.shell-stage-pill').textContent, '调研');
  assert.equal(h.node(SECOND).querySelector('.shell-stage-pill').textContent, '评审');
  assert.equal(h.node(FIRST).querySelector('.shell-project-trigger').title, title);
  assert.equal(h.tree.querySelector('img'), null);
  assert.equal(h.current()[0].dataset.phase, 'overview');
  assert.ok(Object.isFrozen(h.api.PHASES));
  assert.ok(Object.isFrozen(h.api.PHASES[0]));
});

test('等待 DOMContentLoaded 并恢复上次选择，已删除项目回退到首个活跃项目', async () => {
  const h = harness({ early: true, storage: new Map([[ACTIVE_KEY, SECOND]]) });
  assert.equal(h.requests.length, 0);
  await h.ready();
  assert.equal(h.api.getActiveId(), SECOND);
  assert.equal(h.node(SECOND).dataset.expanded, 'true');
  h.response.projects = [activeProjects[0], archive];
  await h.api.refresh();
  assert.equal(h.api.getActiveId(), FIRST);
  assert.deepEqual(h.changes.map(detail => [detail.previousId, detail.projectId]), [[SECOND, FIRST]]);
});

test('展开按钮只切换展开状态并持久化，重载后保留手动折叠', async () => {
  const h = harness();
  await h.ready();
  await h.node(SECOND).querySelector('.shell-project-caret').emit('click');
  assert.equal(h.api.getActiveId(), FIRST);
  assert.equal(h.node(SECOND).querySelector('.shell-project-trigger').getAttribute('aria-expanded'), 'true');
  assert.deepEqual(JSON.parse(h.storage.get(EXPANDED_KEY)), [FIRST, SECOND]);

  await h.node(FIRST).querySelector('.shell-project-caret').emit('click');
  assert.equal(h.node(FIRST).querySelector('.shell-project-phases').hidden, true);
  await h.api.refresh();
  assert.equal(h.node(FIRST).dataset.expanded, 'false');
  const reloaded = harness({ storage: h.storage });
  await reloaded.ready();
  assert.equal(reloaded.node(FIRST).dataset.expanded, 'false');
  assert.equal(reloaded.node(SECOND).dataset.expanded, 'true');

  await reloaded.node(SECOND).querySelector('.shell-project-trigger').emit('click');
  assert.equal(reloaded.api.getActiveId(), SECOND);
  assert.deepEqual(reloaded.calls, [['projects', SECOND]]);
});

test('方向键在项目标题间移动焦点并展开或折叠项目', async () => {
  const h = harness();
  await h.ready();
  const trigger = id => h.node(id).querySelector('.shell-project-trigger');
  const press = (id, key) => trigger(id).emit('keydown', { key, currentTarget: h.tree });
  trigger(FIRST).focus();
  await press(FIRST, 'ArrowDown');
  assert.equal(h.document.activeElement, trigger(SECOND));
  await press(SECOND, 'ArrowRight');
  assert.equal(h.node(SECOND).dataset.expanded, 'true');
  assert.equal(h.document.activeElement, trigger(SECOND));
  await press(SECOND, 'ArrowLeft');
  assert.equal(h.node(SECOND).dataset.expanded, 'false');
  await press(SECOND, 'ArrowUp');
  assert.equal(h.document.activeElement, trigger(FIRST));
  assert.equal(h.api.getActiveId(), FIRST);
});

test('六个阶段按钮导航，传递项目上下文并发布项目或阶段变更', async () => {
  const h = harness();
  await h.ready();
  h.changes.length = 0;
  await h.node(SECOND).querySelector('.shell-project-caret').emit('click');
  const phases = ['overview', 'reading', 'ideas', 'experiments', 'writing', 'reports'];
  const options = { projectId: SECOND, projectTitle: activeProjects[1].title };
  for (const phase of phases) {
    h.document.body.classList.add('shell-nav-open');
    h.toggle.setAttribute('aria-expanded', 'true');
    const button = h.node(SECOND).querySelectorAll('.shell-phase-btn').find(item => item.dataset.phase === phase);
    await button.emit('click');
    assert.equal(h.api.getActiveId(), SECOND);
    assert.equal(h.api.getActivePhase(), phase);
    assert.deepEqual(h.current().map(item => item.dataset.phase), [phase]);
    assert.doesNotMatch(h.document.body.className, /shell-nav-open/);
    assert.equal(h.toggle.getAttribute('aria-expanded'), 'false');
  }
  assert.deepEqual(h.calls, [
    ['projects', SECOND], ['shell', 'reading'], ['reading', SECOND],
    ['shell', 'ideas'], ['ideas', SECOND], ['code', options], ['paper', options],
    ['proactive', 'meeting', { projectId: SECOND }],
  ]);
  assert.deepEqual(h.changes.map(({ projectId, previousId, phase, project }) =>
    [projectId, previousId, phase, project.id]), phases.map((phase, index) =>
    [SECOND, index === 0 ? FIRST : SECOND, phase, SECOND]));
});

test('全局视图清除阶段高亮并保留活跃项目，回到阶段视图恢复对应高亮', async () => {
  const h = harness();
  await h.ready();
  for (const view of ['home', 'papers', 'chat', 'studio:gpu', 'studio:superagent']) {
    h.activity('studio:code');
    assert.equal(h.current()[0].dataset.phase, 'experiments');
    h.activity(view);
    assert.deepEqual(h.current(), []);
    assert.equal(h.node(FIRST).dataset.activeProject, 'true');
    assert.equal(h.api.getActiveId(), FIRST);
  }
  assert.equal(h.changes.length, 1);
});

test('零活跃项目时显示创建入口，归档项目默认折叠且可打开', async () => {
  const h = harness({ projects: [archive] });
  await h.ready();
  assert.equal(h.api.getActiveId(), '');
  assert.match(h.tree.textContent, /尚未创建项目/);
  const create = h.action('new-project');
  assert.match(create.textContent, /创建首个项目/);
  await create.emit('click');
  const details = h.tree.querySelector('.shell-archived-projects');
  assert.equal(details.open, false);
  assert.equal(details.querySelector('summary').textContent, '已归档项目 (1)');
  details.open = true;
  await h.action('archived').emit('click');
  assert.equal(h.api.getActiveId(), ARCHIVED);
  assert.equal(h.tree.querySelector('.shell-archived-projects').open, true);
  assert.deepEqual(h.calls, [['projects'], ['projects', ARCHIVED]]);
});

test('请求失败保留旧列表并可重试，也能从首次加载失败恢复', async () => {
  const h = harness({ early: true });
  h.response.ok = false;
  await h.ready();
  assert.equal(h.nodes().length, 0);
  assert.match(h.action('retry').textContent, /项目加载失败 · 重试/);
  h.response.ok = true;
  await h.action('retry').emit('click');
  assert.equal(h.nodes().length, 2);
  assert.equal(h.action('retry'), undefined);

  h.response.projects = null;
  await h.api.refresh();
  assert.equal(h.nodes().length, 2);
  assert.equal(h.api.getActiveId(), FIRST);
  assert.ok(h.action('retry'));
  h.response.projects = [];
  await h.action('retry').emit('click');
  assert.equal(h.api.getActiveId(), '');
  assert.ok(h.action('new-project'));
});

test('8000ms 超时会中止请求，并显示重试入口', async () => {
  let expire;
  let cleared = false;
  // 用永远未返回的响应验证超时本身足以结束刷新。
  const h = harness({ early: true, clock: {
    setTimeout(callback, delay) {
      assert.equal(delay, 8000);
      expire = callback;
      return 1;
    },
    clearTimeout(id) { cleared = id === 1; },
  } });
  h.response.wait = new Promise(() => {});
  const ready = h.ready();
  expire();
  await ready;
  assert.equal(h.requests[0].signal.aborted, true);
  assert.equal(cleared, true);
  assert.ok(h.action('retry'));
});

test('订阅收到变更，静默和重复设置不发布事件，取消订阅后停止回调', async () => {
  const h = harness();
  await h.ready();
  const events = [];
  const unsubscribe = h.api.subscribe(detail => events.push(detail));
  h.api.setActive(SECOND, { silent: true, expand: false });
  assert.equal(h.node(SECOND).dataset.expanded, 'false');
  assert.equal(h.storage.get(ACTIVE_KEY), SECOND);
  h.api.setActive(SECOND, { phase: 'reading' });
  h.api.setActive(SECOND, { phase: 'reading' });
  assert.equal(events.length, 1);
  assert.equal(events[0], h.changes.at(-1));
  assert.equal(events[0].previousId, SECOND);
  unsubscribe();
  h.api.setActive(FIRST);
  assert.equal(events.length, 1);
  assert.equal(h.changes.at(-1).projectId, FIRST);
});

test('可选工作台缺席时使用现有导航入口', async () => {
  const h = harness();
  await h.ready();
  for (const name of ['ProjectWorkbench', 'ReadingWorkbench', 'IdeationWorkbench', 'CodeWorkbench',
    'PaperStudio', 'ProactiveClient', 'ResearchShell']) delete h.context[name];
  for (const phase of ['overview', 'reading', 'ideas', 'experiments', 'writing', 'reports']) {
    await h.api.openPhase(FIRST, phase);
  }
  await h.api.openNewProject();
  assert.deepEqual(h.calls, ['projects', 'reading', 'ideas', 'workflows', 'projects'].map(view => ['chat', view]));
});

test('新建工作区支持自动路径、错误重试、侧栏展开和目录同步', async () => {
  const h = harness({ dialog: true });
  await h.ready();
  h.document.body.dataset.activeView = 'today';
  const modal = await h.api.openNewProject();
  assert.equal(h.document.getElementById('ra-new-project-modal'), modal);
  assert.equal(modal.open, true);
  const el = id => modal.querySelector('#pc-' + id);
  const titleInput = el('create-title');
  assert.equal(h.document.activeElement, titleInput);
  titleInput.value = 'diffusion / fast';
  await titleInput.emit('input');
  await setImmediate();
  assert.equal(el('create-dir').value, '/home/user/NexusWorkspaces/diffusion - fast');
  el('create-dir').value = '/work/custom';
  await el('create-dir').emit('input');
  titleInput.value = 'diffusion-fast';
  await titleInput.emit('input');
  assert.equal(el('create-dir').value, '/work/custom');
  await el('pick-parent-btn').emit('click');
  assert.equal(el('create-dir').value, '/work/chosen/diffusion-fast');

  h.response.createError = '文件夹已存在';
  await el('create-form').emit('submit');
  assert.match(el('modal-status').textContent, /文件夹已存在/);
  assert.equal(titleInput.value, 'diffusion-fast');
  assert.equal(modal.open, true);
  h.response.createError = '';
  await el('create-form').emit('submit');

  const posts = h.requests.filter(r => r.url === '/api/research-projects' && r.method === 'POST');
  assert.equal(posts.length, 2);
  assert.equal(posts[0].body, posts[1].body);
  const body = JSON.parse(posts[1].body);
  const pid = body.request_id;
  assert.match(pid, /^[a-f0-9]{32}$/);
  assert.deepEqual(body, { request_id: pid, title: 'diffusion-fast',
    workspace_dir: '/work/chosen/diffusion-fast', create_folder: true, objective: '', stage: 'literature' });
  assert.equal(h.requests.at(-1).url, ENDPOINT);
  assert.equal(h.document.getElementById('ra-new-project-modal'), null);
  assert.equal(h.api.getActiveId(), pid);
  assert.equal(h.node(pid).dataset.expanded, 'true');
  assert.equal(h.node(pid).dataset.activeProject, 'true');
  assert.equal(h.node(pid).querySelector('.shell-project-trigger').title, 'diffusion-fast — ' + body.workspace_dir);
  assert.equal(h.storage.get('ra_project_workdir_' + pid), body.workspace_dir);
  assert.deepEqual(h.calls, [['toast', '已创建项目「diffusion-fast」 · ' + body.workspace_dir, 'success']]);
});

test('打开已有文件夹支持候选目录与系统选择器，并激活项目工作台', async () => {
  const h = harness({ dialog: true });
  await h.ready();
  h.document.body.dataset.activeView = 'projects';
  const modal = await h.api.openNewProject();
  const el = id => modal.querySelector('#pc-' + id);
  await el('mode-open').emit('click');
  assert.equal(el('mode-open').getAttribute('aria-selected'), 'true');
  assert.equal(el('create-form').hidden, true);
  assert.equal(el('open-form').hidden, false);
  await setImmediate();
  const chip = el('suggested-dirs').querySelector('button');
  assert.equal(chip.textContent, '最近项目');
  await chip.emit('click');
  assert.equal(el('open-dir').value, '/work/recent');
  assert.equal(el('open-title').value, 'recent');
  await el('pick-open-btn').emit('click');
  assert.equal(h.requests.at(-1).url, '/api/research-projects/pick-folder');
  assert.equal(h.requests.at(-1).method, 'POST');
  assert.equal(el('open-dir').value, '/work/chosen/');
  assert.equal(el('open-title').value, 'chosen');
  await el('open-form').emit('submit');
  const body = JSON.parse(h.requests.find(r => r.url === '/api/research-projects' && r.method === 'POST').body);
  assert.deepEqual(body, { request_id: body.request_id, title: 'chosen', workspace_dir: '/work/chosen/',
    create_folder: false, objective: '', stage: 'literature' });
  assert.equal(h.document.getElementById('ra-new-project-modal'), null);
  assert.equal(h.api.getActiveProject().id, body.request_id);
  assert.equal(h.storage.get('ra_project_workdir_' + body.request_id), body.workspace_dir);
  assert.deepEqual(h.calls, [['projects', body.request_id]]);
});
