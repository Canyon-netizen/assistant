import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createContext, runInContext } from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const ids = items => Array.from(items, item => item.id);
const studios = [
  ['code-workbench', 'code', 'code-workbench'],
  ['gpu-cluster', 'gpu', 'gpu-cluster'],
  ['paper-studio', 'paper', 'paper-studio'],
  ['paper-figure-studio', 'figure', 'paper-figure'],
  ['token-efficiency', 'token-efficiency', 'token-efficiency'],
  ['multi-option', 'multi-option', 'multi-option'],
  ['workspace-harness', 'workspace-harness', 'workspace-harness'],
  ['superagent-console', 'superagent', 'superagent'],
  ['quota-command-center', 'quota-command', 'quota-command'],
];
const shellSlotModules = [
  ['agent-hub', 'runtime-pill'],
  ['budget-relay', 'budget-pill'],
  ['copilot-drawer', 'copilot-toggle'],
  ['quick-guide', 'quick-guide'],
  ['gpu-cluster', 'gpu-pill'],
  ['superagent-console', 'superagent-pill'],
];

function sandbox() {
  const document = new Element('document');
  class BrowserElement extends Element {
    get innerHTML() { return super.innerHTML; }
    set innerHTML(html) {
      super.innerHTML = html;
      for (const child of walk(this)) Object.setPrototypeOf(child, BrowserElement.prototype);
    }
    get firstChild() { return this.children[0] ?? null; }
    get isConnected() { return document.contains(this); }
    getAttribute(name) { return this[name] ?? null; }
    removeAttribute(name) { delete this[name]; }
    contains(node) { return this === node || walk(this).includes(node); }
    focus() { document.activeElement = this; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    insertBefore(node, before) {
      if (before == null) return this.appendChild(node);
      node.remove();
      const index = this.children.indexOf(before);
      assert.notEqual(index, -1, 'insertBefore reference must be a child');
      this.children.splice(index, 0, node);
      node.parentNode = this;
      return node;
    }
  }
  document.contains = node => walk(document).includes(node);
  document.createElement = tag => new BrowserElement(tag);
  document.getElementById = id => document.querySelector('#' + id);
  document.readyState = 'loading';
  document.documentElement = document.appendChild(document.createElement('html'));
  document.documentElement.clientWidth = 1024;
  document.head = document.documentElement.appendChild(document.createElement('head'));
  document.body = document.documentElement.appendChild(document.createElement('body'));

  const responses = new Map([
    ['/api/chat/status', {}],
    ['/api/cli-agents/status', { agents: [] }],
    ['/api/quota-center/overview', { pools: [] }],
  ]);
  const context = createContext({
    document, navigator: { userAgent: '' },
    addEventListener: document.addEventListener.bind(document),
    AbortController, setTimeout, clearTimeout,
    async fetch(url) {
      const payload = responses.get(url);
      return { ok: payload !== undefined, status: payload ? 200 : 404, json: async () => payload ?? {} };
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
  return { context, document, add, load };
}

test('index defers the registry ahead of the shell consumers and all studios', () => {
  const html = read('../index.html').replace(/<!--[\s\S]*?-->/g, '');
  const scripts = [...html.matchAll(/<script\b([^>]*)>[\s\S]*?<\/script\s*>/gi)]
    .map(([, attrs]) => {
      const attributes = new Map([...attrs.matchAll(/\s+([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)]
        .map(([, key, double, single, bare]) => [key.toLowerCase(), double ?? single ?? bare]));
      return { src: attributes.get('src'), defer: attributes.has('defer'), async: attributes.has('async') };
    });
  const registry = scripts.filter(script => script.src === '/static/js/shell-registry.js');
  assert.equal(registry.length, 1);
  assert.ok(registry[0].defer && !registry[0].async);
  for (const name of new Set([
    'agent-hub', 'command-palette', 'studio-host',
    ...studios.map(([module]) => module), ...shellSlotModules.map(([module]) => module),
  ])) {
    const index = scripts.findIndex(script => script.src === '/static/js/' + name + '.js');
    assert.ok(index > scripts.indexOf(registry[0]), name + ' must follow shell-registry.js');
  }
});

test('registry exposes a frozen API and rejects invalid ids and listeners', () => {
  const { context, load } = sandbox();
  load('shell-registry');
  const registry = context.RAShellRegistry;
  const methods = [
    'registerView', 'registerStudio', 'registerTopbarItem', 'registerCommand', 'getView', 'getStudio',
    'listViews', 'listStudios', 'listTopbarItems', 'listCommands', 'onChange',
    'registerShellSlot', 'listShellSlots',
  ];
  assert.ok(Object.isFrozen(registry));
  assert.deepEqual(Object.keys(registry).sort(), methods.sort());
  for (const name of methods) assert.equal(typeof registry[name], 'function', name);
  const TypeErrorInContext = runInContext('TypeError', context);
  for (const name of methods.filter(name => name.startsWith('register'))) {
    for (const input of [undefined, {}, { id: '' }, { id: ' \t ' }]) {
      assert.throws(() => registry[name](input), TypeErrorInContext, name);
    }
  }
  for (const listener of [undefined, null, {}]) {
    assert.throws(() => registry.onChange(listener), TypeErrorInContext);
  }
});

test('overwrite preserves tie order and listing filters preserve numeric ordering', () => {
  const { context, load } = sandbox();
  load('shell-registry');
  const registry = context.RAShellRegistry;
  const events = [];
  registry.onChange(event => events.push(event));
  registry.registerStudio({ id: 'first', title: 'Original', order: 10, popoverGroup: 'quota' });
  registry.registerStudio({ id: 'second', order: 10, popoverGroup: 'quota' });
  registry.registerStudio({ id: 'early', order: 2, popoverGroup: 'core' });
  registry.registerStudio({ id: 'unordered' });
  const before = registry.listStudios().length;
  const updated = registry.registerStudio({ id: 'first', title: 'Updated', order: 10, popoverGroup: 'quota' });
  assert.equal(registry.listStudios().length, before);
  assert.equal(updated.title, 'Updated');
  assert.equal(registry.getStudio('first').title, 'Updated');
  const { kind, id, replaced } = events[0];
  assert.deepEqual({ kind, id, replaced }, { kind: 'studio', id: 'first', replaced: false });
  const event = events.at(-1);
  assert.equal(event.id, 'first');
  assert.equal(event.replaced, true);
  assert.equal(event.item.title, 'Updated');
  assert.deepEqual(ids(registry.listStudios()), ['early', 'first', 'second', 'unordered']);
  assert.deepEqual(ids(registry.listStudios({ popoverGroup: 'quota' })), ['first', 'second']);

  registry.registerTopbarItem({ id: 'later', order: 9, slot: 'actions' });
  registry.registerTopbarItem({ id: 'status', order: 1, slot: 'status' });
  registry.registerShellSlot({ id: 'earlier', order: 2, slot: 'actions' });
  assert.deepEqual(ids(registry.listTopbarItems()), ['status', 'earlier', 'later']);
  assert.deepEqual(ids(registry.listTopbarItems({ slot: 'actions' })), ['earlier', 'later']);
  assert.deepEqual(ids(registry.listShellSlots({ slot: 'actions' })), ['earlier', 'later']);
});

test('registry copies entries and isolates listeners, including after unsubscribe', () => {
  const { context, load } = sandbox();
  load('shell-registry');
  const registry = context.RAShellRegistry;
  const observed = [];
  const unsubscribeThrower = registry.onChange(({ item }) => {
    item.title = 'Listener mutation';
    throw new Error('Listener failure');
  });
  const unsubscribe = registry.onChange(({ id, item }) => observed.push([id, item.title]));
  const input = { id: 'view', title: 'Original' };
  const result = registry.registerView(input);
  assert.deepEqual(observed, [['view', 'Original']]);
  assert.equal(result.title, 'Original');
  for (const copy of [input, result, registry.getView('view'), registry.listViews()[0]]) {
    copy.title = 'Changed';
  }
  assert.equal(registry.getView('view').title, 'Original');
  unsubscribe();
  assert.equal(registry.registerCommand({ id: 'after' }).id, 'after');
  assert.deepEqual(ids(registry.listCommands()), ['after']);
  assert.deepEqual(observed, [['view', 'Original']]);
  unsubscribeThrower();
});

test('StudioHost fills mount metadata from the registry and honors explicit overrides', () => {
  const { context, add, load, document } = sandbox();
  load('shell-registry', 'studio-host');
  add('view-studio');
  const registeredNav = add('nav-custom', 'button');
  const explicitNav = add('nav-explicit', 'button');
  registeredNav.className = explicitNav.className = 'activity-btn';
  const section = document.createElement('section');
  const id = 'custom-studio';
  context.RAShellRegistry.registerStudio({ id, title: '自定义工作台', navId: registeredNav.id });

  function assertMount(expectedTitle, nav) {
    assert.deepEqual({ ...context.StudioHost.current() }, { id, title: expectedTitle, navId: nav.id });
    assert.ok(nav.className.split(/\s+/).includes('active'));
    assert.equal(nav.getAttribute('aria-current'), 'page');
  }

  assert.equal(context.StudioHost.mount(section, { id }), true);
  assertMount('自定义工作台', registeredNav);
  assert.equal(section.parentNode.id, 'studio-canvas-stack');
  assert.equal(context.StudioHost.mount(section, { id, title: '显式标题', navId: explicitNav.id }), true);
  assertMount('显式标题', explicitNav);
  assert.ok(!registeredNav.className.split(/\s+/).includes('active'));
  assert.equal(registeredNav.getAttribute('aria-current'), null);
});

test('palette searches and executes built-in and registered actions without duplicate command ids', async () => {
  const { context, load } = sandbox();
  const calls = [];
  context.createNewSession = () => calls.push('new-session');
  context.GpuClusterPanel = { open: () => calls.push('gpu-cluster') };
  context.QuotaCommandCenter = { open: () => calls.push('quota-command') };
  load('shell-registry', 'command-palette');
  const registry = context.RAShellRegistry;
  const palette = context.CommandPalette;
  const initial = palette.filterCommands('').length;
  registry.registerCommand({ id: 'custom-command', title: 'Custom command', keywords: 'registry-command', run: () => calls.push('custom-command') });
  registry.registerStudio({ id: 'custom-studio', title: 'Custom studio', commandKeywords: 'registry-studio', open: () => calls.push('custom-studio') });
  assert.equal(palette.filterCommands('').length, initial + 2);
  for (const commandId of ['gpu-cluster', 'quota-command']) {
    registry.registerStudio({ id: 'duplicate-' + commandId, commandId, open: () => assert.fail('duplicate studio action') });
    assert.equal(ids(palette.filterCommands('')).filter(id => id === commandId).length, 1);
    assert.equal(palette.filterCommands('').length, initial + 2);
  }

  const cases = [
    ['xinjianduihua', 'new-session'], ['registry-command', 'custom-command'],
    ['registry-studio', 'custom-studio'], ['antiban', 'gpu-cluster'], ['quota', 'quota-command'],
  ];
  for (const [query, id] of cases) {
    const command = palette.filterCommands(query).find(item => item.id === id);
    assert.ok(command, 'missing searchable command ' + id);
    await command.run();
  }
  assert.deepEqual(calls, cases.map(([, id]) => id));
});

test('an already open palette renders and runs a command registered late', async () => {
  const { context, document, load } = sandbox();
  load('shell-registry', 'command-palette');
  const palette = context.CommandPalette;
  palette.open();
  const dialog = document.getElementById('ra-cmdk-dialog');
  assert.ok(dialog?.open);
  const findRow = () => dialog.querySelectorAll('.ra-cmdk-row')
    .find(row => row.querySelector('.ra-cmdk-title')?.textContent === 'Late module action');
  assert.equal(findRow(), undefined);

  let ran = 0;
  context.RAShellRegistry.registerCommand({ id: 'late', title: 'Late module action', run: () => ran++ });
  assert.equal(document.getElementById(dialog.id), dialog);
  const row = findRow();
  assert.ok(row, 'registry change must render a row in the existing dialog');
  await row.emit('click');
  assert.equal(ran, 1);
  assert.equal(palette.isOpen(), false);
});

function popoverActions(popover) {
  return popover.querySelectorAll('[data-ah-open]').map(node => node.dataset.ahOpen);
}

test('late quota registration updates the sidebar runtime popover and opens the real quota center', async () => {
  const { context, document, add, load } = sandbox();
  const slot = add('sidebar-runtime-slot');
  load('shell-registry', 'agent-hub');
  const runtime = context.AgentHub.mountTopbar();
  assert.equal(runtime.parentNode, slot);
  const popover = document.getElementById('agent-hub-runtime-popover');
  assert.ok(popover);
  const before = popoverActions(popover);
  assert.ok(before.length);
  assert.ok(!before.includes('quota-command'));
  await runtime.emit('click');
  assert.equal(popover.hidden, false);

  load('quota-command-center');
  assert.equal(context.RAShellRegistry.getStudio('quota-command')?.popoverGroup, 'quota');
  const group = popover.querySelectorAll('[data-ah-group]').find(node => node.dataset.ahGroup === 'quota');
  assert.equal(group?.querySelector('summary')?.textContent, '配额与外观');
  const button = group.querySelectorAll('[data-ah-open]').find(node => node.dataset.ahOpen === 'quota-command');
  assert.equal(button?.textContent, '⚡ 配额调度总控');
  assert.deepEqual(popoverActions(popover).sort(), [...before, 'quota-command'].sort());

  await button.emit('click');
  assert.equal(popover.hidden, true);
  assert.equal(runtime.getAttribute('aria-expanded'), 'false');
  assert.equal(context.QuotaCommandCenter.getState().open, true);
  assert.ok(context.QuotaCommandCenter.getState().overview, 'overview fetched successfully');
  assert.ok(document.getElementById('quota-command-modal')?.open);
  context.QuotaCommandCenter.close();
});

test('all studio and shell slot modules register into a shared shell without duplicate actions', () => {
  const { context, document, add, load } = sandbox();
  add('sidebar-runtime-slot');
  load('shell-registry', 'agent-hub', 'command-palette', 'studio-host');
  context.AgentHub.mountTopbar();
  const registry = context.RAShellRegistry;
  const popover = document.getElementById('agent-hub-runtime-popover');
  const initialActions = popoverActions(popover);
  for (const [module, id, action] of studios) {
    load(module);
    const studio = registry.getStudio(id);
    assert.equal(studio?.popoverId, action, module);
    assert.equal(studio.commandId, action, module);
    assert.equal(typeof studio.open, 'function', module);
  }
  for (const [module, id] of shellSlotModules) {
    if (module !== 'agent-hub' && !studios.some(([name]) => name === module)) load(module);
    assert.ok(ids(registry.listShellSlots()).includes(id), module);
  }
  assert.deepEqual(ids(registry.listStudios()).sort(), studios.map(([, id]) => id).sort());
  assert.deepEqual(ids(registry.listShellSlots()).sort(), shellSlotModules.map(([, id]) => id).sort());

  const expectedActions = new Set([...initialActions, ...studios.map(([, , action]) => action)]);
  assert.deepEqual(popoverActions(popover).sort(), [...expectedActions].sort());
  const commands = ids(context.CommandPalette.filterCommands(''));
  assert.equal(commands.length, new Set(commands).size);
  for (const [, , action] of studios) assert.ok(commands.includes(action), action);
  for (const command of ['copilot', 'quick-guide', 'budget-relay', 'agent-studio']) {
    assert.ok(commands.includes(command), command);
  }
});

test('quota center and StudioHost load and open a studio without the registry', async () => {
  const { context, document, add, load } = sandbox();
  add('view-studio');
  load('quota-command-center', 'studio-host');
  assert.equal(context.RAShellRegistry, undefined);
  await context.QuotaCommandCenter.open();
  const studio = document.getElementById('quota-command-modal');
  assert.ok(studio);
  assert.equal(context.StudioHost.isMounted(studio), true);
  assert.equal(context.StudioHost.current().title, '配额调度总控');
  assert.ok(context.QuotaCommandCenter.getState().overview, 'overview fetched successfully');
  context.QuotaCommandCenter.close();
  assert.equal(context.QuotaCommandCenter.getState().open, false);
});

test('shell registry suite uses LF with a trailing newline', () => {
  const source = read('./p1_shell_registry.test.mjs');
  assert.doesNotMatch(source, /\r/);
  assert.ok(source.endsWith('\n'));
});
