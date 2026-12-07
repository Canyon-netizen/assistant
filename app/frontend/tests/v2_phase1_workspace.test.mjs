import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { Element } from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const readJs = name => readFileSync(new URL('../js/' + name + '.js', import.meta.url), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function createDocument() {
  const doc = new Element('document');
  doc.readyState = 'complete';
  doc.body = new Element('body');
  doc.body.dataset.activeView = 'chat';
  doc.appendChild(doc.body);
  doc.getElementById = id => doc.querySelector('#' + id);
  doc.createElement = tag => new Element(tag);
  const docListeners = {};
  doc.addEventListener = (type, fn) => { (docListeners[type] ||= []).push(fn); };
  doc.dispatchEvent = evt => { for (const fn of docListeners[evt.type] || []) fn(evt); };
  return doc;
}

function buildShellDom(doc) {
  const main = new Element('main'); main.id = 'main';
  const header = new Element('header'); header.id = 'workspace-header';
  const liveBtn = new Element('button'); liveBtn.id = 'workspace-live-edit-btn';
  const harnessBtn = new Element('button'); harnessBtn.id = 'workspace-harness-btn';
  header.appendChild(liveBtn); header.appendChild(harnessBtn);
  main.appendChild(header);

  const composer = new Element('div'); composer.id = 'composer';
  const wrap = new Element('div'); wrap.className = 'composer-wrap';
  const input = new Element('textarea'); input.id = 'input';
  const footer = new Element('div'); footer.className = 'composer-footer';
  const footerLeft = new Element('div'); footerLeft.className = 'left';
  footer.appendChild(footerLeft);
  wrap.appendChild(input); wrap.appendChild(footer);
  composer.appendChild(wrap);
  main.appendChild(composer);

  const aside = new Element('aside'); aside.id = 'activity';
  const actAuto = new Element('button'); actAuto.id = 'act-automations';
  const actSkills = new Element('button'); actSkills.id = 'act-skills';
  const actBrainstorm = new Element('button'); actBrainstorm.id = 'v2-nav-brainstorm';
  const scroll = new Element('div'); scroll.className = 'shell-sidebar-scroll';
  aside.appendChild(actAuto); aside.appendChild(actSkills); aside.appendChild(actBrainstorm); aside.appendChild(scroll);

  const overview = new Element('aside'); overview.id = 'workspace-overview';
  const woHead = new Element('div'); woHead.className = 'wo-header';
  const woLegacy = new Element('section'); woLegacy.className = 'wo-section';
  const woReading = new Element('button'); woReading.setAttribute('data-wo-nav', 'reading');
  const woGpu = new Element('button'); woGpu.id = 'nav-studio-gpu';
  const woCtrl = new Element('button'); woCtrl.id = 'nav-studio-control';
  woLegacy.appendChild(woReading); woLegacy.appendChild(woGpu); woLegacy.appendChild(woCtrl);
  const woFooter = new Element('div'); woFooter.className = 'wo-footer-links';
  overview.appendChild(woHead); overview.appendChild(woLegacy); overview.appendChild(woFooter);

  const modal = new Element('div'); modal.id = 'settings-modal';
  const tabs = new Element('div'); tabs.className = 'settings-tabs';
  const genTab = new Element('button'); genTab.className = 'tab active'; genTab.dataset.tab = 'general';
  const aboutTab = new Element('button'); aboutTab.className = 'tab'; aboutTab.dataset.tab = 'about';
  tabs.appendChild(genTab); tabs.appendChild(aboutTab);
  const content = new Element('div'); content.className = 'settings-content';
  modal.appendChild(tabs); modal.appendChild(content);

  doc.body.appendChild(aside);
  doc.body.appendChild(main);
  doc.body.appendChild(overview);
  doc.body.appendChild(modal);
  return { main, header, liveBtn, harnessBtn, actAuto, actSkills, actBrainstorm, woGpu, woCtrl, woLegacy, modal, input, wrap };
}

test('FeatureModules 默认隐藏传统工作台与顶栏高阶按钮，热开关实时切换并持久化', async () => {
  const doc = createDocument();
  const nodes = buildShellDom(doc);
  const calls = [];
  const storage = new Map();
  const listeners = {};
  const win = {
    document: doc,
    console,
    CustomEvent: class { constructor(type, opt = {}) { this.type = type; this.detail = opt.detail; } },
    addEventListener: (t, fn) => { (listeners[t] ||= []).push(fn); },
    dispatchEvent: evt => { for (const fn of listeners[evt.type] || []) fn(evt); },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)) },
    ResearchShell: { toast() {} },
    fetch: async (url, opt = {}) => {
      calls.push({ url, method: opt.method || 'GET', body: opt.body ? JSON.parse(opt.body) : undefined });
      if (url === '/api/feature-modules' && (opt.method || 'GET') === 'GET') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            states: {
              brainstorm_mindmap: true,
              quota_automation: false,
              paper_writing: false,
              code_workflows: false,
              gpu_cluster: false,
              advanced_agents: false,
              developer_harness: false,
            },
          }),
        };
      }
      if (url === '/api/feature-modules' && opt.method === 'PUT') {
        const body = JSON.parse(opt.body);
        return { ok: true, json: async () => ({ status: 'ok', states: { brainstorm_mindmap: true, ...body.modules } }) };
      }
      return { ok: true, json: async () => ({ status: 'ok' }) };
    },
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext(win));
  vm.runInContext(readJs('feature-modules'), ctx);
  await flush();

  const hasHidden = el => String(el.className || '').split(/\s+/).includes('fm-module-hidden');
  // 定时任务常驻在更多菜单，思维风暴在全局导航。
  assert.ok(hasHidden(nodes.liveBtn));
  assert.ok(hasHidden(nodes.harnessBtn));
  assert.ok(hasHidden(nodes.woGpu));
  assert.equal(hasHidden(nodes.actAuto), false, '定时任务入口应默认可见');
  assert.equal(hasHidden(nodes.woLegacy), true);
  assert.equal(hasHidden(nodes.actBrainstorm), false);
  assert.ok(
    nodes.modal.querySelectorAll('[data-tab]').some(n => n.dataset.tab === 'modules'),
    '设置页应挂载功能模块 Tab',
  );

  // 开启 developer_harness 后，顶栏按钮立即恢复显示并 PUT 后端
  await win.FeatureModules.setModule('developer_harness', true);
  assert.equal(hasHidden(nodes.liveBtn), false);
  assert.equal(hasHidden(nodes.harnessBtn), false);
  assert.equal(hasHidden(nodes.woLegacy), false);
  assert.ok(calls.some(c => c.url === '/api/feature-modules' && c.method === 'PUT' && c.body.modules.developer_harness === true));
});

test('AgentPermissions 渲染 3 档权限胶囊、切换模式并处理内联审批卡片', async () => {
  const doc = createDocument();
  buildShellDom(doc);
  const calls = [];
  const storage = new Map();
  const listeners = {};
  const win = {
    document: doc,
    console,
    CustomEvent: class { constructor(type, opt = {}) { this.type = type; this.detail = opt.detail; } },
    addEventListener: (t, fn) => { (listeners[t] ||= []).push(fn); },
    dispatchEvent: evt => { for (const fn of listeners[evt.type] || []) fn(evt); },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)) },
    ProjectContext: { getActiveProject: () => ({ id: 'a'.repeat(32), title: 'Paper 1', workspace_dir: '/tmp/paper1' }) },
    ResearchShell: { toast() {} },
    fetch: async (url, opt = {}) => {
      calls.push({ url, method: opt.method || 'GET', body: opt.body ? JSON.parse(opt.body) : undefined });
      if (url === '/api/permissions/policy') {
        return {
          ok: true,
          json: async () => ({
            status: 'ok',
            policy: { default_mode: 'smart', enforce_workspace_boundary: true, background_readonly: true, allow_commands: ['pytest'], deny_commands: ['rm -rf'] },
            cli_mappings: {},
            hard_redlines: [],
            recent_audit: [],
          }),
        };
      }
      if (url === '/api/permissions/approve') {
        const body = JSON.parse(opt.body);
        return { ok: true, json: async () => ({ status: 'ok', approval: { approval_id: body.approval_id, status: 'approved', decision: body.decision } }) };
      }
      return { ok: true, json: async () => ({ status: 'ok' }) };
    },
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext(win));
  vm.runInContext(readJs('agent-permissions'), ctx);
  await flush();

  const pill = doc.getElementById('v2-perm-pill');
  assert.ok(pill, '输入框底部应挂载权限胶囊');
  assert.equal(win.AgentPermissions.getMode(), 'smart');
  assert.match(pill.textContent, /权限/);
  assert.match(pill['aria-label'], /自动处理安全的.*paper1/);

  win.AgentPermissions.setMode('ask');
  assert.equal(win.AgentPermissions.getMode(), 'ask');
  assert.match(pill.innerHTML, /每次都问我/);

  win.AgentPermissions.setMode('plan');
  assert.equal(win.AgentPermissions.getMode(), 'plan');
  assert.match(pill.innerHTML, /只读不改/);

  // 渲染内联审批卡片并点击「允许一次」
  const msgHost = new Element('div');
  msgHost.className = 'message';
  const msgContent = new Element('div'); msgContent.className = 'message-content';
  msgHost.appendChild(msgContent);
  doc.body.appendChild(msgHost);

  const card = win.AgentPermissions.mountApprovalCard(msgHost, {
    approval_id: 'apr_test1234',
    tool: 'manage_today_todos',
    label: '管理今日待办',
    reason: '智能审批模式需要确认',
    risk_level: 'medium',
    arguments_preview: '{"action":"add"}',
    status: 'pending',
  });
  assert.ok(card);
  const allowBtn = card.querySelectorAll('button').find(b => b.dataset.decision === 'allow_once');
  assert.ok(allowBtn);
  allowBtn.emit('click');
  await flush();
  assert.ok(calls.some(c => c.url === '/api/permissions/approve' && c.body.approval_id === 'apr_test1234' && c.body.decision === 'allow_once'));
});

test('ProjectWorkspaceV2 渲染项目顶栏切换条、右侧检查器并检测 arXiv 粘贴与 PDF 拖放导入', async () => {
  const doc = createDocument();
  const nodes = buildShellDom(doc);
  const calls = [];
  const switched = [];
  const listeners = {};
  const activeProj = {
    id: '1'.repeat(32),
    title: 'coding world model',
    objective: '探索代码世界模型推理与验证闭环',
    stage: 'experiment',
    revision: 3,
    status: 'active',
    workspace_dir: '/tmp/cwm',
  };
  let chatProjectId = '';
  const win = {
    document: doc,
    console,
    crypto: { randomUUID: () => '12345678-1234-1234-1234-123456789abc' },
    CustomEvent: class { constructor(type, opt = {}) { this.type = type; this.detail = opt.detail; } },
    addEventListener: (t, fn) => { (listeners[t] ||= []).push(fn); },
    dispatchEvent: evt => { for (const fn of listeners[evt.type] || []) fn(evt); },
    ProjectContext: {
      getActiveProject: () => activeProj,
      enterProjectChat: id => switched.push(['chat', id]),
      startProjectChat: id => switched.push(['new-chat', id]),
      refresh: async () => {},
    },
    ProjectChat: { getProjectId: () => chatProjectId },
    ProjectWorkbench: { openSection: (id, sec) => switched.push([sec, id]) },
    FeatureModules: { isEnabled: id => id === 'brainstorm_mindmap', apply() {} },
    AgentPermissions: { getMode: () => 'smart', openSettingsPanel() {} },
    ResearchShell: { toast() {} },
    fetch: async (url, opt = {}) => {
      calls.push({ url, method: opt.method || 'GET' });
      if (url === '/api/quota-knowledge/project-progress') {
        return { ok: true, json: async () => ({ status: 'ok', projects: [{ project_id: activeProj.id, doc_count: 18, latest_docs: [{ title: 'EnterCity 防撞车分析' }] }] }) };
      }
      if (url === '/api/paper-add/commit') {
        return { ok: true, json: async () => ({ status: 'ok', paper_id: 'arxiv:2501.12345', title: 'Demo Paper' }) };
      }
      if (url.includes('/papers/changes')) {
        return { ok: true, json: async () => ({ status: 'ok' }) };
      }
      return { ok: true, json: async () => ({ status: 'ok' }) };
    },
  };
  win.window = win;
  const ctx = ensureUtilInContext(vm.createContext(win));
  vm.runInContext(readJs('project-workspace-v2'), ctx);
  await flush();

  const bar = doc.getElementById('v2-project-bar');
  assert.ok(bar?.hidden, '独立对话没有项目导航条');
  chatProjectId = activeProj.id;
  win.dispatchEvent(new win.CustomEvent('ra:session-changed'));
  assert.ok(bar && !bar.hidden);
  assert.doesNotMatch(bar.innerHTML, /coding world model/, '项目名已在会话标题中显示');
  assert.deepEqual(bar.querySelectorAll('[data-v2-tab]').map(tab => tab.textContent), ['对话', '文献架', '产物与推进', '目标与任务']);

  const inspector = doc.getElementById('wo-project-inspector');
  assert.ok(inspector);
  assert.match(inspector.innerHTML, /\/tmp\/cwm/);
  assert.match(inspector.innerHTML, /自动处理安全的/);

  await win.ProjectWorkspaceV2.switchProjectTab('papers');
  assert.deepEqual(switched[0], ['papers', activeProj.id]);
  await win.ProjectWorkspaceV2.switchProjectTab('minimax');
  assert.deepEqual(switched[1], ['minimax', activeProj.id]);

  assert.equal(win.ProjectWorkspaceV2.detectArxivId('看下这篇 https://arxiv.org/abs/2501.12345v2'), '2501.12345v2');
  await win.ProjectWorkspaceV2.importArxivId('2501.12345');
  assert.ok(calls.some(c => c.url === '/api/paper-add/commit'));
  assert.ok(calls.some(c => c.url.includes(`/api/research-projects/${activeProj.id}/papers/changes`)));
});
