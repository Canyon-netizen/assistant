import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const readJs = name => readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function createDoc() {
  const doc = new Element('document');
  doc.body = new Element('body');
  doc.body.dataset.activeView = 'chat';
  doc.appendChild(doc.body);
  const main = new Element('main'); main.id = 'main';
  const composer = new Element('div'); composer.id = 'composer';
  const input = new Element('textarea'); input.id = 'input';
  composer.appendChild(input);
  main.appendChild(composer);
  doc.body.appendChild(main);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.createElement = tag => new Element(tag);
  return { doc, main, composer, input };
}

test('BrainstormStudio 支持思维脑图 ⇄ 大纲列表双视图切换及发散/拍砖/剪枝/一键立项/开对话', async () => {
  const { doc, input } = createDoc();
  const calls = [];
  const toasts = [];
  const listeners = {};
  const storage = new Map();
  let refreshedProjects = 0;

  const sampleMap = {
    id: 'm'.repeat(32),
    title: 'Code World Model 防撞车风暴',
    project_id: 'a'.repeat(32),
    mode: 'project',
    node_count: 2,
    nodes: [
      { id: 'nd_111111111111', parent_id: '', kind: 'root', title: 'Code World Model 防撞车', summary: '差异化路线', paper_ids: [], status: 'active', x: 64, y: 180 },
      { id: 'nd_222222222222', parent_id: 'nd_111111111111', kind: 'idea', title: '反事实执行轨迹对比', summary: '聚焦失败-修复对', paper_ids: ['arxiv:2501.99999'], status: 'active', x: 364, y: 180 },
    ],
  };

  const win = {
    document: doc,
    console,
    Event: class { constructor(type) { this.type = type; } },
    CustomEvent: class { constructor(type, opt = {}) { this.type = type; this.detail = opt.detail; } },
    addEventListener: (t, fn) => { (listeners[t] ||= []).push(fn); },
    dispatchEvent: evt => { for (const fn of listeners[evt.type] || []) fn(evt); },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)) },
    FeatureModules: { isEnabled: () => true },
    ResearchShell: { toast: (m, t) => toasts.push([m, t]) },
    ProjectContext: {
      getActiveProject: () => ({ id: 'a'.repeat(32), title: 'coding world model', status: 'active' }),
      getActiveProjects: () => [{ id: 'a'.repeat(32), title: 'coding world model', status: 'active' }],
      refresh: async () => { refreshedProjects += 1; },
    },
    ProjectChat: { prepare() {} },
    fetch: async (url, opt = {}) => {
      const body = opt.body ? JSON.parse(opt.body) : undefined;
      calls.push({ url, method: opt.method || 'GET', body });
      if (url.startsWith('/api/brainstorm/maps?')) {
        return { ok: true, json: async () => ({ status: 'ok', maps: [sampleMap] }) };
      }
      if (url === `/api/brainstorm/maps/${sampleMap.id}` && (opt.method || 'GET') === 'GET') {
        return { ok: true, json: async () => ({ status: 'ok', map: structuredClone(sampleMap) }) };
      }
      if (url.endsWith('/expand')) {
        const next = structuredClone(sampleMap);
        const added = { id: 'nd_333333333333', parent_id: body.node_id, kind: 'subtopic', title: '跨仓库迁移实验', summary: '测试跨语言泛化', paper_ids: [], status: 'active', x: 664, y: 180 };
        next.nodes.push(added);
        return { ok: true, json: async () => ({ status: 'ok', mode: 'llm', created_nodes: [added], map: next }) };
      }
      if (url.endsWith('/critique')) {
        const next = structuredClone(sampleMap);
        const added = { id: 'nd_444444444444', parent_id: body.node_id, kind: 'critique', title: 'Reviewer #2：算力预算不公', summary: '需要同预算基线', paper_ids: [], status: 'active', x: 664, y: 310 };
        next.nodes.push(added);
        return { ok: true, json: async () => ({ status: 'ok', mode: 'fallback', created_nodes: [added], map: next }) };
      }
      if (url.endsWith('/promote')) {
        const next = structuredClone(sampleMap);
        next.nodes[1].status = 'promoted';
        next.nodes[1].promoted_project_id = 'b'.repeat(32);
        return { ok: true, json: async () => ({ status: 'ok', project: { id: 'b'.repeat(32), title: '反事实执行轨迹对比' }, node: next.nodes[1], map: next }) };
      }
      return { ok: true, json: async () => ({ status: 'ok', map: sampleMap }) };
    },
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext(win));
  vm.runInContext(readJs('brainstorm-canvas'), ctx);

  const opened = await win.BrainstormStudio.open({ projectId: 'a'.repeat(32), projectTitle: 'coding world model' });
  await flush();
  assert.equal(opened, true);
  assert.equal(win.BrainstormStudio.getViewMode(), 'mindmap');

  const panel = doc.getElementById('view-brainstorm');
  assert.ok(panel);
  assert.ok(panel.querySelector('#v2-bs-stage'), '默认应渲染交互式思维脑图画布');
  assert.match(panel.innerHTML, /反事实执行轨迹对比/);

  // 切换到结构化大纲列表视图（共享同一份节点数据）
  win.BrainstormStudio.setViewMode('outline');
  assert.equal(win.BrainstormStudio.getViewMode(), 'outline');
  assert.ok(panel.querySelector('#v2-bs-outline'), '切换后应渲染结构化大纲视图');
  assert.match(panel.innerHTML, /反事实执行轨迹对比/);

  // 执行节点发散、红队拍砖与一键立项
  await win.BrainstormStudio.expandNode('nd_222222222222');
  assert.ok(calls.some(c => c.url.endsWith('/expand') && c.body.node_id === 'nd_222222222222'));
  assert.match(panel.innerHTML, /跨仓库迁移实验/);

  await win.BrainstormStudio.critiqueNode('nd_222222222222');
  assert.ok(calls.some(c => c.url.endsWith('/critique')));

  await win.BrainstormStudio.promoteNode('nd_222222222222');
  assert.ok(calls.some(c => c.url.endsWith('/promote')));
  assert.equal(refreshedProjects, 1);

  // 点击大纲中的「开对话」将节点上下文带入输入框
  const chatBtn = panel.querySelectorAll('button').find(b => b.dataset.bsNodeAct === 'chat' && b.dataset.nodeId === 'nd_222222222222');
  assert.ok(chatBtn);
  chatBtn.emit('click');
  await flush();
  assert.match(input.value, /反事实执行轨迹对比/);
});

test('当功能模块开关关闭 brainstorm_mindmap 时拒绝打开并友好提示', async () => {
  const { doc } = createDoc();
  const toasts = [];
  const win = {
    document: doc,
    console,
    addEventListener() {},
    dispatchEvent() {},
    localStorage: { getItem: () => null, setItem() {} },
    FeatureModules: { isEnabled: id => id !== 'brainstorm_mindmap' },
    ResearchShell: { toast: msg => toasts.push(msg) },
    fetch: async () => ({ ok: true, json: async () => ({ status: 'ok', maps: [] }) }),
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext(win));
  vm.runInContext(readJs('brainstorm-canvas'), ctx);

  const ok = await win.BrainstormStudio.open({ projectId: '' });
  assert.equal(ok, false);
  assert.ok(toasts.some(t => /功能模块/.test(t)));
});
