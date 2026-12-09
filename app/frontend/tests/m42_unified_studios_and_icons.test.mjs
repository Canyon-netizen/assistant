import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');
const INDEX_HTML = read('../index.html');
const DESIGN_CSS = read('../css/design-polish.css');
const ICON_JS = read('../js/icon-system.js');
const CATALOG_JS = read('../js/module-catalog.js');
const ASSET_JS = read('../js/asset-studio.js');
const VECTOR_JS = read('../js/vector-diagram.js');
const MIGRATION_JS = read('../js/migration-hub.js');
const HARNESS_JS = read('../js/harness-editor.js');

// 轻量 DOM 装置（兼容 textContent / dataset / style.setProperty / dialog / classList）
class MiniNode {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.tag = tag.toLowerCase();
    this.children = [];
    this.parentNode = null;
    this.attrs = new Map();
    this.dataset = {};
    this._text = '';
    this._innerHTML = '';
    this.id = '';
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.open = false;
    this.type = '';
    this.tabIndex = 0;
    this.events = new Map();
    const styles = new Map();
    this.style = {
      setProperty: (k, v, p = '') => styles.set(k, [String(v), String(p || '')]),
      getPropertyValue: k => (styles.has(k) ? styles.get(k)[0] : ''),
      getPropertyPriority: k => (styles.has(k) ? styles.get(k)[1] : ''),
      removeProperty: k => styles.delete(k),
      set order(v) { styles.set('order', [String(v), '']); },
      get order() { return styles.has('order') ? styles.get('order')[0] : ''; },
      cssText: '',
    };
    this.classList = {
      add: (...cs) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        cs.forEach(c => set.add(c));
        this.className = [...set].join(' ');
      },
      remove: (...cs) => {
        const set = new Set(this.className.split(/\s+/).filter(Boolean));
        cs.forEach(c => set.delete(c));
        this.className = [...set].join(' ');
      },
      toggle: (c, force) => {
        const has = this.className.split(/\s+/).filter(Boolean).includes(c);
        const on = force === undefined ? !has : Boolean(force);
        if (on) this.classList.add(c);
        else this.classList.remove(c);
        return on;
      },
      contains: c => this.className.split(/\s+/).filter(Boolean).includes(c),
    };
  }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur._isDocRoot) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  get options() {
    return this.children.filter(c => c.tag === 'option');
  }
  set textContent(v) {
    this.children.forEach(c => { c.parentNode = null; });
    this.children = [];
    this._innerHTML = '';
    this._text = String(v ?? '');
  }
  get textContent() {
    return this._text + this.children.map(c => c.textContent).join('');
  }
  set innerHTML(v) {
    this._innerHTML = String(v ?? '');
    this._text = '';
    this.children = [];
  }
  get innerHTML() {
    return this._innerHTML || this.textContent;
  }
  setAttribute(k, v) {
    const str = String(v);
    this.attrs.set(k, str);
    if (k === 'id') this.id = str;
    else if (k === 'class') this.className = str;
    else if (k === 'value') this.value = str;
    else if (k.startsWith('data-')) {
      const prop = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      this.dataset[prop] = str;
    }
  }
  getAttribute(k) {
    if (k === 'id') return this.id || null;
    if (k === 'class') return this.className || null;
    if (k.startsWith('data-')) {
      const prop = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      return Object.hasOwn(this.dataset, prop) ? this.dataset[prop] : null;
    }
    return this.attrs.has(k) ? this.attrs.get(k) : null;
  }
  removeAttribute(k) {
    this.attrs.delete(k);
    if (k.startsWith('data-')) {
      const prop = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      delete this.dataset[prop];
    }
  }
  appendChild(child) {
    child.remove();
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  prepend(child) {
    child.remove();
    child.parentNode = this;
    this.children.unshift(child);
    return child;
  }
  insertBefore(child, ref) {
    if (!ref) return this.appendChild(child);
    child.remove();
    const idx = this.children.indexOf(ref);
    child.parentNode = this;
    this.children.splice(idx < 0 ? this.children.length : idx, 0, child);
    return child;
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter(c => c !== this);
      this.parentNode = null;
    }
  }
  replaceChildren(...nodes) {
    this.children.forEach(c => { c.parentNode = null; });
    this.children = [];
    this._text = '';
    this._innerHTML = '';
    nodes.forEach(n => this.appendChild(n));
  }
  addEventListener(type, fn) {
    if (!this.events.has(type)) this.events.set(type, []);
    this.events.get(type).push(fn);
  }
  removeEventListener(type, fn) {
    if (!this.events.has(type)) return;
    this.events.set(type, this.events.get(type).filter(f => f !== fn));
  }
  async trigger(type, event = {}) {
    const ev = { target: this, preventDefault() {}, stopPropagation() {}, ...event };
    for (const fn of [...(this.events.get(type) || [])]) {
      await fn(ev);
    }
  }
  focus() {}
  select() {}
  setCustomValidity() {}
  reportValidity() {}
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  getBoundingClientRect() { return { left: 10, top: 10, width: 120, height: 32 }; }
  _walk() {
    return [this, ...this.children.flatMap(c => c._walk())];
  }
  _matchesSimple(sel) {
    const s = sel.trim();
    if (!s) return false;
    if (s.startsWith('#')) return this.id === s.slice(1);
    if (s.startsWith('.')) return this.classList.contains(s.slice(1));
    const attrEq = s.match(/^\[([a-zA-Z0-9_-]+)="?([^"\]]+)"?\]$/);
    if (attrEq) return this.getAttribute(attrEq[1]) === attrEq[2];
    const attrHas = s.match(/^\[([a-zA-Z0-9_-]+)\]$/);
    if (attrHas) return this.getAttribute(attrHas[1]) !== null;
    return this.tag === s.toLowerCase();
  }
  querySelectorAll(selector) {
    const parts = selector.split(',').map(p => p.trim()).filter(Boolean);
    const descendants = this.children.flatMap(c => c._walk());
    return descendants.filter(node => parts.some(part => {
      const tokens = part.split(/\s+/);
      if (tokens.length === 1) return node._matchesSimple(tokens[0]);
      if (!node._matchesSimple(tokens.at(-1))) return false;
      let cur = node.parentNode;
      for (let i = tokens.length - 2; i >= 0; i--) {
        let found = false;
        while (cur) {
          if (cur._matchesSimple(tokens[i])) { found = true; cur = cur.parentNode; break; }
          cur = cur.parentNode;
        }
        if (!found) return false;
      }
      return true;
    }));
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  closest(selector) {
    let cur = this;
    while (cur) {
      if (cur._matchesSimple(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
}

function makeEnv(fetchImpl) {
  const documentElement = new MiniNode('html');
  documentElement._isDocRoot = true;
  const head = new MiniNode('head');
  const body = new MiniNode('body');
  documentElement.appendChild(head);
  documentElement.appendChild(body);
  const docEvents = new Map();
  const document = {
    readyState: 'complete',
    documentElement,
    head,
    body,
    createElement: tag => new MiniNode(tag),
    getElementById: id => documentElement._walk().find(n => n.id === id) || null,
    querySelector: sel => documentElement.querySelector(sel),
    querySelectorAll: sel => documentElement.querySelectorAll(sel),
    addEventListener: (t, fn) => {
      if (!docEvents.has(t)) docEvents.set(t, []);
      docEvents.get(t).push(fn);
    },
    removeEventListener: (t, fn) => {
      if (docEvents.has(t)) docEvents.set(t, docEvents.get(t).filter(f => f !== fn));
    },
  };
  const studios = [];
  const commands = [];
  const window = {
    document,
    RAShellRegistry: {
      registerStudio: s => studios.push(s),
      registerCommand: c => commands.push(c),
    },
  };
  const ctx = {
    window,
    document,
    fetch: fetchImpl,
    AbortController,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    URL,
    Blob,
    MutationObserver: class { observe() {} disconnect() {} },
    navigator: {},
    console,
    Date,
    Math,
    JSON,
    Object,
    Array,
    Map,
    Set,
    Promise,
    Error,
    Number,
    String,
    Boolean,
    RegExp,
    encodeURIComponent,
  };
  vm.runInContext(ICON_JS, ensureUtilInContext(ctx));
  return { ctx, window, document, body, studios, commands };
}

const okJson = (data, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  async json() { return structuredClone(data); },
});

const settle = () => new Promise(r => setTimeout(r, 15));

test('icon-system.js 提供 6 大领域与核心操作 24x24 几何 SVG，且 index.html 主控件零原始 emoji', () => {
  const { window } = makeEnv();
  const requiredIcons = [
    'cpu-exchange', 'messages-square', 'blocks', 'book-open', 'sliders', 'shield-check',
    'layout-edit', 'refresh', 'x', 'sparkles', 'paperclip', 'send',
  ];
  for (const name of requiredIcons) {
    assert.equal(window.RAIcons.has(name), true, `缺少图标 ${name}`);
    const markup = window.RAIcons.svg(name, { size: 16 });
    assert.match(markup, /viewBox="0 0 24 24"/);
    assert.match(markup, /aria-hidden="true"/);
  }
  const labeled = window.RAIcons.svg('sliders', { label: 'Harness <"x">' });
  assert.match(labeled, /role="img" aria-label="Harness &lt;&quot;x&quot;&gt;"/);

  // index.html 接入验证
  assert.match(INDEX_HTML, /<link rel="stylesheet" href="\/static\/css\/design-polish\.css">/);
  for (const script of ['icon-system.js', 'module-catalog.js', 'vector-diagram.js', 'asset-studio.js', 'migration-hub.js', 'harness-editor.js']) {
    assert.match(INDEX_HTML, new RegExp(`<script src="/static/js/${script}" defer></script>`));
  }
  assert.match(INDEX_HTML, /id="workspace-live-edit-btn"/);
  assert.match(INDEX_HTML, /id="workspace-harness-btn"/);

  // 主界面关键区域清除原始 emoji（忽略 HTML 注释与 title 属性文本，只校验可见渲染内容）
  const stripCommentsAndTitles = s => {
    let out = String(s);
    let prev;
    do {
      prev = out;
      out = out.replace(/<!--[\s\S]*?-->/g, '');
    } while (out !== prev);
    return out.replace(/\btitle="[^"]*"/g, '');
  };
  const stats = stripCommentsAndTitles(INDEX_HTML.match(/<div class="empty-stats">[\s\S]*?<\/div>\s*<\/div>/)?.[0] || '');
  assert.doesNotMatch(stats, /[💬📅📑⚡]/u);
  const composerLeft = stripCommentsAndTitles(INDEX_HTML.match(/<div class="composer-toolbar">[\s\S]*?<\/div>\s*<span class="spacer">/)?.[0] || '');
  assert.doesNotMatch(composerLeft, /[📎⚡🔀🌐🏅]/u);
  assert.match(DESIGN_CSS, /@layer overrides\s*\{/);
});

test('HarnessEditor: DSH 纯状态预览取消不污染业务 DOM，UI 补丁物理隔离，执行权限 409 必须审批', async () => {
  const calls = [];
  let publishAttempts = 0;
  const activePayload = {
    status: 'ok',
    active: {
      version_id: 'v-1',
      version_num: 1,
      workspace: {
        overview_position: 'right',
        radius_scale: 'default',
        font_scale: 1,
        visual: { density: 'comfortable', sidebar_width_px: 244, grid_columns: 2, accent_color: '' },
        nav_overrides: [],
        toolbar_items: [],
        widgets: [],
      },
      execution: {
        identity_prompt: 'base',
        tool_instructions: 'tools',
        write_tool_rules: 'readonly',
        custom_rules: [],
        preferred_executor: 'auto',
        executor_fallback_chain: ['direct_llm'],
        require_isolation_level: 'in_process_tools',
        max_steps: 6,
        max_tool_output_chars: 4000,
        tool_policies: {
          read_file: { enabled: true, allow_write: false, require_approval: false, max_output_chars: 4000, timeout_s: 30 },
        },
        hooks: [],
      },
    },
    schema_meta: {
      isolation_levels: ['none', 'cli_flags', 'in_process_tools', 'os_sandbox'],
      allowed_hook_actions: ['append_reminder', 'redact_patterns'],
      widget_types: ['cli_task_board', 'asset_quick_dock', 'custom_markdown'],
    },
  };

  const { ctx, window, document, body, studios, commands } = makeEnv(async (url, opts = {}) => {
    const bodyObj = opts.body ? JSON.parse(opts.body) : undefined;
    calls.push({ url, method: opts.method || 'GET', body: bodyObj });
    if (url === '/api/unified-harness/active') return okJson(activePayload);
    if (url === '/api/unified-harness/workspace/patch') {
      assert.equal('execution' in bodyObj, false, 'UI 补丁请求严禁携带 execution');
      const next = structuredClone(activePayload.active);
      next.version_num = 2;
      next.workspace = bodyObj.workspace_patch;
      return okJson({ status: 'ok', version: next });
    }
    if (url === '/api/unified-harness/publish') {
      publishAttempts += 1;
      if (!bodyObj.approval_token) {
        return okJson({
          status: 'approval_required',
          detail: '检测到权限扩大，需要审批令牌',
          challenge: {
            approval_token: 'tok-once-999',
            expires_at: '2026-12-05T00:00:00Z',
            escalations: [{ field: 'tool_policies.read_file.allow_write', severity: 'high', before: false, after: true }],
          },
        }, 409);
      }
      assert.equal(bodyObj.approval_token, 'tok-once-999');
      const next = structuredClone(activePayload.active);
      next.version_num = 3;
      next.execution = bodyObj.execution;
      return okJson({ status: 'ok', version: next });
    }
    return okJson({ status: 'ok', versions: [] });
  });

  // 构造主壳最小 DOM（含运行中的对话消息区）
  const header = document.createElement('header'); header.id = 'workspace-header';
  const actions = document.createElement('div'); actions.className = 'workspace-header-actions';
  const liveBtn = document.createElement('button'); liveBtn.id = 'workspace-live-edit-btn';
  const harnessBtn = document.createElement('button'); harnessBtn.id = 'workspace-harness-btn';
  actions.appendChild(liveBtn); actions.appendChild(harnessBtn); header.appendChild(actions);
  const messages = document.createElement('div'); messages.id = 'messages';
  const existingMsg = document.createElement('p'); existingMsg.id = 'msg-1'; existingMsg.textContent = '旧对话消息';
  messages.appendChild(existingMsg);
  const home = document.createElement('div'); home.id = 'research-home';
  body.appendChild(header); body.appendChild(messages); body.appendChild(home);

  vm.runInContext(HARNESS_JS, ensureUtilInContext(ctx));
  await settle();

  assert.equal(studios.some(s => s.id === 'harness-editor'), true);
  assert.equal(commands.some(c => c.id === 'live-ui-edit'), true);
  // 已有静态入口按钮时不得重复注入
  assert.equal(document.getElementById('uh-live-entry'), null);

  // 1) DSH 实时预览 -> 预览期间业务 DOM 新增消息 -> 取消预览必须完整恢复布局且保留业务消息
  const draft = structuredClone(activePayload.active.workspace);
  draft.overview_position = 'left';
  draft.visual.density = 'compact';
  draft.visual.sidebar_width_px = 200;
  window.HarnessEditor.previewWorkspace(draft);
  assert.equal(document.documentElement.dataset.uhOverview, 'left');
  assert.equal(document.documentElement.dataset.uhDensity, 'compact');
  assert.equal(document.documentElement.style.getPropertyValue('--cursor-sidebar-width'), '200px');

  const liveMsg = document.createElement('p'); liveMsg.id = 'msg-live'; liveMsg.textContent = '预览期间流式新消息';
  messages.appendChild(liveMsg);

  window.HarnessEditor.cancelPreview();
  assert.equal(document.documentElement.dataset.uhOverview, 'right');
  assert.equal(document.documentElement.dataset.uhDensity, 'comfortable');
  assert.equal(document.getElementById('msg-live')?.textContent, '预览期间流式新消息');

  // 2) UI 补丁发布走独立 /workspace/patch 端点
  await window.HarnessEditor.applyWorkspaceDraft(draft);
  assert.equal(calls.some(c => c.url === '/api/unified-harness/workspace/patch'), true);

  // 2.5) 工作台强调色预设点击同步回显输入框，执行规则差异预览发送完整 execution（准确反映删除工具策略）
  await window.HarnessEditor.openStudio('workspace');
  const wsStudio = document.getElementById('harness-editor');
  const accentBtn = wsStudio.querySelectorAll('button').find(b => b.textContent === '#087d86');
  assert.ok(accentBtn);
  await accentBtn.trigger('click');
  const accentField = wsStudio.querySelectorAll('input').find(i => i.value === '#087d86');
  assert.ok(accentField, '点击强调色预设按钮应同步更新上方色值输入框');
  window.HarnessEditor.closeStudio();

  // 3) 执行规则权限扩大 -> 409 弹窗 -> 确认后携带 approval_token 二次提交
  await window.HarnessEditor.openStudio('execution');
  const studio = document.getElementById('harness-editor');
  const previewBtn = studio.querySelectorAll('button').find(b => b.textContent === '差异预览');
  assert.ok(previewBtn);
  await previewBtn.trigger('click');
  await settle();
  const prevCall = calls.find(c => c.url === '/api/unified-harness/preview');
  assert.ok(prevCall && prevCall.body && 'execution' in prevCall.body, '差异预览应提交完整 execution 对象以准确反映删除项');
  const publishBtn = studio.querySelectorAll('button').find(b => b.textContent === '发布执行规则');
  assert.ok(publishBtn);
  const clickPromise = publishBtn.trigger('click');
  await settle();
  const dialogs = body.querySelectorAll('dialog');
  const approveDlg = dialogs.find(d => d !== studio);
  assert.ok(approveDlg, 'HTTP 409 必须弹出审批确认对话框');
  assert.match(approveDlg.textContent, /tool_policies\.read_file\.allow_write/);
  const confirmBtn = approveDlg.querySelectorAll('button').find(b => b.textContent === '确认批准权限扩大');
  await confirmBtn.trigger('click');
  await clickPromise;
  assert.equal(publishAttempts, 2);
});

test('AssetStudio: 展示全量技能诚实状态、三态授权确认与任务提取预选', async () => {
  const requests = [];
  const sampleAsset = {
    asset_id: 'skill-demo',
    kind: 'skill',
    name: 'Demo Skill',
    description: '用于验证三态授权',
    version: 1,
    source_format: 'skill_md',
    content_sha256: 'abcdef1234567890',
    lifecycle_state: 'published',
    enabled: false,
    authorized: false,
    permissions: { network: true, filesystem_write: false },
  };
  let failSkills = false;

  const { ctx, window, document, body } = makeEnv(async (url, opts = {}) => {
    const bodyObj = opts.body ? JSON.parse(opts.body) : undefined;
    requests.push({ url, method: opts.method || 'GET', body: bodyObj });
    if (url === '/api/assets/list') return okJson({ status: 'ok', assets: [sampleAsset] });
    if (url === '/api/skills/list?details=true') {
      if (failSkills) return okJson({ detail: 'registry offline' }, 503);
      return okJson({ status: 'ok', skills: [
        {name: 'arxiv_search', category: 'research', description: '检索预印本'},
        {name: 'json_format', category: 'data', description: '格式化结构化数据'},
      ] });
    }
    if (url === '/api/assets/skill/skill-demo/activation') {
      assert.equal(bodyObj.authorized, true);
      assert.equal(bodyObj.confirm_authorization, true);
      sampleAsset.authorized = true;
      return okJson({ status: 'ok', asset: sampleAsset });
    }
    if (url.startsWith('/api/execution/tasks')) {
      return okJson({ status: 'ok', tasks: [{ task_id: 'task-xyz', goal: '迁移测试任务' }] });
    }
    if (url.startsWith('/api/chat/sessions')) {
      return okJson({ status: 'ok', sessions: [] });
    }
    return okJson({ status: 'ok' });
  });

  const viewSkills = document.createElement('aside'); viewSkills.id = 'view-skills';
  const skillsList = document.createElement('div'); skillsList.id = 'skills-list';
  viewSkills.appendChild(skillsList);
  const viewWf = document.createElement('aside'); viewWf.id = 'view-workflows';
  const wfToolbar = document.createElement('div'); wfToolbar.className = 'wf-toolbar';
  viewWf.appendChild(wfToolbar);
  body.appendChild(viewSkills); body.appendChild(viewWf);

  vm.runInContext(ASSET_JS, ensureUtilInContext(ctx));
  await settle();

  const host = document.getElementById('ra-asset-studio-host');
  assert.ok(host, '应在 #view-skills 自动挂载 AssetStudio');
  assert.ok(document.getElementById('wf-asset-import-btn'), '应在工作流工具栏注入导入/提取入口');
  assert.match(host.textContent, /arxiv_search/);
  assert.match(host.textContent, /检索预印本/);
  assert.match(host.textContent, /内置技能/);
  assert.ok(host.querySelectorAll('.as-skill-group').every(group => !group.open));
  assert.equal(host.querySelectorAll('[role="tab"]').length, 4);
  assert.match(host.textContent, /未授权/);

  // 触发授权确认门禁：未勾选前确认按钮禁用，勾选后提交 confirm_authorization=true
  const authBtn = host.querySelectorAll('button').find(b => b.textContent === '授权');
  assert.ok(authBtn);
  await authBtn.trigger('click');
  const confirmBtn = host.querySelectorAll('button').find(b => b.textContent === '确认授权');
  const checkbox = host.querySelectorAll('input').find(i => i.getAttribute('type') === 'checkbox');
  assert.ok(confirmBtn && checkbox);
  assert.equal(confirmBtn.disabled, true);
  checkbox.checked = true;
  await checkbox.trigger('change');
  assert.equal(confirmBtn.disabled, false);
  await confirmBtn.trigger('click');
  await settle();
  assert.equal(requests.some(r => r.url === '/api/assets/skill/skill-demo/activation'), true);

  const category = host.querySelectorAll('select').find(el => el.options.some(option => option.value === 'research'));
  category.value = 'research';
  await category.trigger('change');
  assert.match(host.textContent, /arxiv_search/);
  assert.ok(host.querySelector('.as-skill-group').open);
  assert.doesNotMatch(host.textContent, /json_format/);
  const search = host.querySelectorAll('input').find(el => el.type === 'search');
  search.value = '预印本';
  await search.trigger('input');
  await window.AssetStudio.refresh();
  assert.equal(host.querySelectorAll('input').find(el => el.type === 'search').value, '预印本');
  assert.match(host.textContent, /arxiv_search/);

  // 当 /api/skills/list 失败时诚实显示状态未知
  failSkills = true;
  await window.AssetStudio.refresh();
  assert.match(host.textContent, /状态未知 · 读取失败/);

  // 打开提取 Tab 并预选指定 taskId
  window.AssetStudio.open({ tab: 'extract', taskId: 'task-xyz' });
  await settle();
  const selects = body.querySelectorAll('select');
  assert.equal(selects.some(s => s.value === 'task-xyz'), true);
});

test('能力中心：流程图导出、内置资料入口和本机模型筛选', async () => {
  const requested = [];
  const {ctx, window, document} = makeEnv(async url => {
    requested.push(url);
    if (url === '/api/llm/models/local') return okJson({models:['qwen3:8b', 'gemma3:12b']});
    return okJson({assets:[], skills:[]});
  });
  let destination;
  window.Chat = {setActivity: activity => { destination = activity; }};
  vm.runInContext(VECTOR_JS, ensureUtilInContext(ctx));
  vm.runInContext(ASSET_JS, ensureUtilInContext(ctx));
  const panel = window.AssetStudio.open({tab:'tools'});
  const steps = panel.querySelector('textarea');
  steps.closest('details').open = true;
  steps.value = '样本 → 分析\n样本 → 复核';
  await steps.trigger('input');
  await panel.querySelectorAll('button').find(el => el.textContent === '生成流程图').trigger('click');
  const download = panel.querySelector('a');
  assert.equal(download.getAttribute('download'), 'nexus-flowchart.svg');
  const exportUrl = decodeURIComponent(download.getAttribute('href'));
  assert.match(exportUrl, /^data:image\/svg\+xml;charset=utf-8,<svg /);
  assert.equal([...exportUrl.matchAll(/class="diagram-edge"/g)].length, 2);
  assert.match(exportUrl, />样本<\/tspan>/);
  assert.match(exportUrl, />分析<\/tspan>/);
  assert.match(exportUrl, />复核<\/tspan>/);
  steps.value = '新步骤';
  await steps.trigger('input');
  assert.equal(panel.querySelector('a'), null);

  await panel.querySelector('#as-tab-data').trigger('click');
  await panel.querySelectorAll('button').find(el => el.textContent === '打开文件索引').trigger('click');
  assert.equal(destination, 'files');
  assert.ok(!requested.some(url => url.startsWith('/api/llm/')));

  await panel.querySelector('#as-tab-models').trigger('click');
  await settle();
  assert.ok(requested.includes('/api/llm/models/local'));
  const search = panel.querySelector('input');
  search.value = 'gemma';
  await search.trigger('input');
  assert.match(panel.textContent, /gemma3:12b/);
  assert.doesNotMatch(panel.textContent, /qwen3:8b/);
  assert.ok(document.getElementById('as-tabpanel'));
});

test('流程图导出：步骤列表、标签转义和错误输入', () => {
  const {ctx, window} = makeEnv(async () => okJson({}));
  vm.runInContext(VECTOR_JS, ensureUtilInContext(ctx));
  const input = '步骤一\r\nA["标签"] < B\r\n步骤三';
  const horizontal = window.VectorDiagram.render(input, 'LR');
  const vertical = window.VectorDiagram.render(input, 'TD');
  assert.notEqual(horizontal.match(/viewBox="([^"]+)/)[1], vertical.match(/viewBox="([^"]+)/)[1]);
  assert.match(horizontal, />A\["标签"\] &lt; B<\/tspan>/);
  assert.equal([...horizontal.matchAll(/class="diagram-edge"/g)].length, 2);
  assert.doesNotMatch(window.VectorDiagram.render('<script>ok</script>', 'TD'), /<script>/);
  assert.throws(() => window.VectorDiagram.render('样本 →', 'TD'), /箭头两侧/);
  assert.throws(() => window.VectorDiagram.render('   ', 'TD'), /输入流程步骤/);
  assert.throws(() => window.VectorDiagram.render('步骤一→步骤二→步骤一', 'TD'), /流程包含循环/);
});

test('MigrationHub: 真实加载适配器、零 CLI 就绪状态与六大领域架构健康单一真源', async () => {
  const { ctx, window, document, studios } = makeEnv(async url => {
    if (url.startsWith('/api/execution/adapters')) {
      return okJson({
        status: 'ok',
        zero_cli_capable: true,
        custom_presets: [{ executor_id: 'custom:gemini', label: 'Gemini CLI', cli_binary: 'gemini', cli_args: [] }],
        adapters: [
          {
            executor_id: 'direct_llm',
            label: 'Direct LLM (Zero-CLI)',
            description: '无需任何本地 CLI，直接通过 HTTP LLM API 与进程内沙箱工具闭环执行',
            kind: 'api',
            supports_write: true,
            supports_tools: true,
            isolation: { fs_boundary: 'workdir_sandbox', network_boundary: 'restricted', process_boundary: 'in_process', enforcement: 'in_process_tools' },
            non_transferable_state: [],
            probe: { available: true, installed: true, reason: 'HTTP LLM ready', checked_at: '2026-12-04T23:55:00Z' },
          },
        ],
      });
    }
    if (url.startsWith('/api/execution/tasks')) {
      return okJson({
        status: 'ok',
        tasks: [{ task_id: 't-1', goal: '完成实验分析', current_executor: 'direct_llm', status: 'paused', lease_generation: 1, workdir: '/tmp/ws', updated_at: '2026-12-04T23:55:00Z' }],
      });
    }
    if (url === '/api/architecture/domains') {
      return okJson({
        status: 'ok',
        domains: [{ id: 'execution', label: '执行与迁移', icon_name: 'cpu-exchange', description: '零 CLI 与跨 CLI', health: 'healthy', registered_count: 5, module_count: 5, failed_count: 0 }],
        modules: [{ module_id: 'task_migration', domain: 'execution', route_count: 10, capabilities: ['migration'] }],
        fault_domains: {},
      });
    }
    return okJson({ status: 'ok' });
  });

  vm.runInContext(MIGRATION_JS, ensureUtilInContext(ctx));
  await settle();
  assert.equal(studios.some(s => s.id === 'migration-hub'), true);

  try {
    window.MigrationHub.open({ tab: 'adapters' });
    await settle();
    const hub = document.getElementById('migration-hub');
    assert.ok(hub);
    assert.match(hub.innerHTML, /Direct LLM/);
    assert.match(hub.innerHTML, /in_process_tools/);
    assert.match(hub.innerHTML, /零 CLI 能力已注册/);

    window.MigrationHub.open({ tab: 'architecture' });
    await settle();
    assert.match(hub.innerHTML, /执行与迁移/);
    assert.match(hub.innerHTML, /viewBox="0 0 24 24"/);
  } finally {
    window.MigrationHub?.close?.();
  }
});

test('RAModuleCatalog: 投影后端 6 大领域单一真源并严格按后端允许集合过滤 DOM 导航', async () => {
  const { ctx, window, document, body } = makeEnv(async url => {
    if (url === '/api/architecture/domains') {
      return okJson({
        status: 'ok',
        domains: [
          { id: 'execution', label: '执行与迁移', icon_name: 'cpu-exchange', health: 'ok' },
          { id: 'assets', label: '技能与工作流', icon_name: 'blocks', health: 'ok' },
        ],
        modules: [{ name: 'task_migration', domain: 'execution' }],
        fault_domains: {},
      });
    }
    if (url === '/api/unified-harness/active') {
      return okJson({
        status: 'ok',
        schema_meta: {
          allowed_nav_ids: ['act-home', 'act-skills'],
          allowed_toolbar_ids: ['btn-attach', 'btn-ultra'],
        },
      });
    }
    return okJson({ status: 'ok' });
  });
  const activity = document.createElement('aside'); activity.id = 'activity';
  const okNav = document.createElement('button'); okNav.id = 'act-home'; okNav.className = 'activity-btn';
  const okSpan = document.createElement('span'); okSpan.textContent = '今天'; okNav.appendChild(okSpan);
  const badNav = document.createElement('button'); badNav.id = 'act-unsaveable'; badNav.className = 'activity-btn';
  activity.appendChild(okNav); activity.appendChild(badNav);
  body.appendChild(activity);

  vm.runInContext(CATALOG_JS, ensureUtilInContext(ctx));
  await settle();
  assert.equal(window.RAModuleCatalog.getDomains().length, 2);
  assert.deepEqual([...window.RAModuleCatalog.getNavIds()], ['act-home']);
  assert.equal(window.RAModuleCatalog.getModules('execution').length, 1);
});
