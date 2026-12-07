import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { Element, walk } from './helpers/workflow-dom.mjs';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settingsHtml = read('components/settings.html');
const settingsJs = read('js/settings.js');
const settingsSearchJs = read('js/settings-search.js');
const onboardingHtml = read('components/onboarding.html');
const onboardingJs = read('js/onboarding.js');

const stripNonMarkup = html => html
  .replace(/<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi, '')
  .replace(/<!--[\s\S]*?-->/g, '');
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const flush = async () => {
  for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve));
};

function hasClass(el, name) {
  return String(el?.className || '').split(/\s+/).includes(name);
}

function matchSimple(node, token) {
  if (!node || !token) return false;
  let rest = token;
  let tag = '';
  const tagMatch = /^([a-z][\w-]*)/i.exec(rest);
  if (tagMatch) {
    tag = tagMatch[1].toLowerCase();
    rest = rest.slice(tag.length);
  }
  if (tag && node.tag !== tag) return false;
  const idMatch = /#([\w-]+)/.exec(rest);
  if (idMatch && node.id !== idMatch[1]) return false;
  for (const [, cls] of rest.matchAll(/\.([\w-]+)/g)) {
    if (!hasClass(node, cls)) return false;
  }
  for (const [, attr, value] of rest.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
    if (attr.startsWith('data-')) {
      const camel = attr.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (value !== undefined ? node.dataset?.[camel] !== value : !(camel in (node.dataset || {}))) return false;
    } else if (value !== undefined ? node[attr] !== value : !(attr in node)) {
      return false;
    }
  }
  if (rest.includes(':checked') && !node.checked) return false;
  return true;
}

function matchSingleSelector(element, selector) {
  const parts = selector.trim().split(/\s+/);
  if (!parts.length) return false;
  if (!matchSimple(element, parts.pop())) return false;
  let parent = element.parentElement;
  while (parts.length) {
    const part = parts.pop();
    while (parent && !matchSimple(parent, part)) parent = parent.parentElement;
    if (!parent) return false;
    parent = parent.parentElement;
  }
  return true;
}

function matchesSelectorList(element, list) {
  return list.split(',').some(sel => matchSingleSelector(element, sel));
}

function adaptNode(node) {
  node.querySelectorAll = selector => walk(node).filter(item => item !== node && matchesSelectorList(item, selector));
  node.querySelector = selector => node.querySelectorAll(selector)[0] || null;
  node.closest = selector => {
    for (let cur = node; cur; cur = cur.parentElement) {
      if (matchesSelectorList(cur, selector)) return cur;
    }
    return null;
  };
  node.contains = target => target === node || walk(node).includes(target);
  node.classList.contains = name => hasClass(node, name);
  node.classList.toggle = (name, force = !hasClass(node, name)) => {
    node.classList[force ? 'add' : 'remove'](name);
    return force;
  };
  const baseSetAttr = node.setAttribute.bind(node);
  node.setAttribute = (name, value) => {
    if (['hidden', 'disabled', 'open'].includes(name)) node[name] = true;
    else baseSetAttr(name, value);
  };
  node.getAttribute = name => {
    if (name.startsWith('data-')) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      return node.dataset[camel] ?? null;
    }
    return node[name] ?? null;
  };
  node.removeAttribute = name => {
    if (['hidden', 'disabled', 'open'].includes(name)) node[name] = false;
    else if (name.startsWith('data-')) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      delete node.dataset[camel];
    } else {
      delete node[name];
    }
  };
  node.toggleAttribute = (name, force) => {
    const on = force === undefined ? !node[name] : !!force;
    if (on) node.setAttribute(name, '');
    else node.removeAttribute(name);
    return on;
  };
  node.focus = () => {};
  node.blur = () => {};
  if (node.tag === 'select') {
    Object.defineProperty(node, 'options', { get: () => node.children, configurable: true });
    Object.defineProperty(node, 'selectedOptions', {
      get: () => node.children.filter(opt => opt.value === node.value),
      configurable: true,
    });
  }
  return node;
}

function makeDoc(markup) {
  const document = adaptNode(new Element('document'));
  document.innerHTML = '<head></head><body>' + stripNonMarkup(markup) + '</body>';
  walk(document).forEach(adaptNode);
  document.documentElement = document;
  document.head = document.querySelector('head');
  document.body = document.querySelector('body');
  document.getElementById = id => document.querySelector('#' + id);
  document.createElement = tag => adaptNode(new Element(tag));
  document.readyState = 'complete';
  return document;
}

function makeClock() {
  let now = 0;
  let seq = 0;
  const timers = new Map();
  return {
    setTimeout(fn, ms) {
      const id = ++seq;
      timers.set(id, { due: now + (ms || 0), fn, step: null });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn, ms) {
      const id = ++seq;
      const step = Math.max(1, ms || 1);
      timers.set(id, { due: now + step, fn, step });
      return id;
    },
    clearInterval(id) { timers.delete(id); },
    async advance(ms) {
      const target = now + ms;
      let guard = 0;
      for (;;) {
        let next = null;
        for (const [id, entry] of timers) {
          if (entry.due <= target && (!next || entry.due < next[1].due)) next = [id, entry];
        }
        if (!next) break;
        if (++guard > 5000) throw new Error('定时器超过 5000 次未清理');
        const [id, entry] = next;
        now = entry.due;
        if (entry.step) entry.due = now + entry.step;
        else timers.delete(id);
        entry.fn();
        await flush();
      }
      now = target;
      await flush();
    },
  };
}

function bootSettings({ storedSettings = {}, routes = {}, withSearch = true } = {}) {
  const document = makeDoc(settingsHtml);
  const alerts = [];
  const confirms = [];
  const toasts = [];
  const calls = [];
  let reloads = 0;
  const stored = {
    provider: 'ollama',
    ollama_model: 'qwen3:8b',
    web_search_enabled: true,
    web_search_provider: 'auto',
    ...storedSettings,
  };
  const ctx = vm.createContext({
    document,
    console: { log() {}, warn() {}, error() {} },
    URL,
    AbortController,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { reload: () => reloads++ },
    getComputedStyle: () => ({ display: 'flex' }),
    setTimeout,
    clearTimeout,
    alert: msg => alerts.push(String(msg)),
    confirm: msg => { confirms.push(String(msg)); return true; },
    showToast: msg => toasts.push(String(msg)),
    async fetch(url, options = {}) {
      const method = options.method || 'GET';
      const body = options.body ? JSON.parse(options.body) : undefined;
      calls.push({ url, method, body });
      if (routes[url]) {
        const handler = routes[url];
        return typeof handler === 'function' ? handler(options, body) : handler;
      }
      if (url === '/settings' && method === 'POST') {
        Object.assign(stored, body);
        return reply({ applied: Object.keys(body).length, settings: stored });
      }
      if (url === '/settings') return reply({ settings: stored });
      if (url.startsWith('/api/llm/status')) return reply({ configured_provider: stored.provider, model: stored.ollama_model || stored.llm_model });
      if (url === '/api/settings/reset') return reply({ status: 'ok' });
      return reply({}, 404);
    },
  });
  ctx.window = ctx;
  vm.runInContext(read('js/llm-runtime.js'), ctx);
  vm.runInContext(settingsJs, ctx);
  if (withSearch) vm.runInContext(settingsSearchJs, ctx);
  const el = id => document.getElementById(id);
  const tabBtn = name => document.querySelectorAll('.settings-tabs .tab').find(t => t.dataset.tab === name);
  return {
    ctx, document, el, tabBtn, alerts, confirms, toasts, calls, stored,
    reloads: () => reloads,
    async open() {
      ctx.openSettings();
      await flush();
    },
    async clickTab(name) {
      const btn = tabBtn(name);
      assert.ok(btn, `找不到 Tab ${name}`);
      await btn.emit('click');
      await flush();
    },
  };
}

function bootOnboarding({ routes = {}, clock = null } = {}) {
  const document = makeDoc(onboardingHtml);
  const alerts = [];
  const toasts = [];
  const calls = [];
  let reloads = 0;
  const timers = clock || makeClock();
  const ctx = vm.createContext({
    document,
    console: { log() {}, warn() {}, error() {} },
    URL,
    AbortController,
    WeakSet,
    ...timers,
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    navigator: { clipboard: { writeText: async () => {} } },
    location: { reload: () => reloads++ },
    alert: msg => alerts.push(String(msg)),
    showToast: msg => toasts.push(String(msg)),
    escapeHtml: s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
    async fetch(url, options = {}) {
      const method = options.method || 'GET';
      const body = options.body ? JSON.parse(options.body) : undefined;
      calls.push({ url, method, body });
      const baseUrl = String(url).split('?')[0];
      const route = (url in routes ? routes[url] : routes[baseUrl]);
      if (typeof route === 'function') return route(options, body);
      if (route !== undefined) return Array.isArray(route) ? (route.length > 1 ? route.shift() : route[0]) : route;
      if (url === '/settings') return reply({ settings: { provider: 'ollama', ollama_model: '' } });
      if (url === '/onboarding/models') return reply({ status: 'ok', models: [{ name: 'qwen3:8b', size: 4e9 }] });
      if (url === '/onboarding/validate-config') return reply({ ok: true, issues: [] });
      if (url === '/api/papers') return reply({ total: 0 });
      if (url === '/api/im-bot/config') return reply({ channels: { feishu: {} } });
      if (url === '/api/im-bot/connectors/status') return reply({ connectors: { feishu: { state: 'stopped' } } });
      if (url === '/onboarding/suggest-questions') return reply({ questions: [] });
      if (url === '/onboarding/complete') return reply({ status: 'ok', setup_status: body?.outcome || 'completed' });
      return reply({}, 404);
    },
  });
  ctx.window = ctx;
  vm.runInContext(onboardingJs, ctx);
  const el = id => document.getElementById(id);
  return {
    ctx, document, el, alerts, toasts, calls, clock: timers,
    reloads: () => reloads,
    readVar: name => vm.runInContext(name, ctx),
  };
}

// ══════════════════════════════════════════════════════════════════════════
// 1. 设置页结构重构：独立「联网检索」Tab、模型标签改名、高级参数折叠、快捷键表修正、零 alert()
// ══════════════════════════════════════════════════════════════════════════

test('设置页拆分独立「联网检索」Tab、重命名本地模型与向量、折叠高级参数并修正兜底快捷键', () => {
  const doc = makeDoc(settingsHtml);
  const tabs = doc.querySelectorAll('.settings-tabs .tab');
  assert.deepEqual(
    tabs.map(t => [t.dataset.tab, t.textContent]),
    [
      ['general', '通用'],
      ['llm', 'LLM'],
      ['web-search', '联网检索'],
      ['models', '本地模型与向量'],
      ['memory', '个人记忆'],
      ['im-bot', 'IM 机器人'],
      ['shortcuts', '快捷键'],
      ['about', '关于'],
    ],
  );
  // 严格保持 im-bot 在 shortcuts 之前
  assert.equal(tabs.findIndex(t => t.dataset.tab === 'im-bot') + 1, tabs.findIndex(t => t.dataset.tab === 'shortcuts'));

  // 高级参数收进 <details class="settings-advanced"> 且保留全部原 ID
  const llmPanel = doc.getElementById('tab-llm');
  const adv = llmPanel.querySelector('details.settings-advanced');
  assert.ok(adv, '缺少 <details class="settings-advanced">');
  assert.equal(Boolean(adv.open), false);
  assert.equal(adv.querySelector('summary').textContent, '高级上下文与推理参数');
  for (const id of [
    'settings-context-preset', 'settings-context-window', 'settings-reasoning',
    'settings-paper-budget-row', 'settings-paper-budget', 'settings-effort-base',
  ]) {
    assert.ok(adv.querySelector('#' + id), `高级参数缺少 #${id}`);
  }
  assert.ok(llmPanel.querySelector('#settings-llm-quota-card'), '缺少 #settings-llm-quota-card');
  assert.ok(llmPanel.querySelector('#settings-open-quota-center'), '缺少 #settings-open-quota-center');

  // 联网检索全部迁出 #tab-llm 至 #tab-web-search
  const wsPanel = doc.getElementById('tab-web-search');
  assert.ok(wsPanel);
  for (const id of [
    'web-search-title', 'settings-web-search-enabled', 'settings-web-search-provider',
    'settings-web-search-include-blogs', 'settings-web-search-record-external', 'settings-web-search-record-files',
    'settings-web-search-bocha-key', 'settings-web-search-bing-key',
    'settings-web-search-cse-key', 'settings-web-search-cse-cx',
    'settings-web-search-searxng-url', 'settings-web-search-status',
    'settings-web-search-test', 'settings-web-search-test-q', 'settings-web-search-result',
  ]) {
    assert.ok(wsPanel.querySelector('#' + id), `#tab-web-search 缺少 #${id}`);
    assert.equal(llmPanel.querySelector('#' + id), null, `#${id} 不应残留在 #tab-llm`);
  }

  // 兜底快捷键表 Cmd+K → 打开全局命令面板
  const shortcutsText = doc.getElementById('shortcut-list').textContent;
  assert.match(shortcutsText, /打开全局命令面板/);
  assert.doesNotMatch(shortcutsText, /搜索对话/);

  // 内联反馈区存在且带 role="status"
  const fb = doc.getElementById('settings-inline-feedback');
  assert.ok(fb);
  assert.equal(fb.role, 'status');
  assert.equal(fb.hidden, true);

  // 源码级守卫：settings.js 与 onboarding.js 彻底零 alert()，交付文件均使用 LF
  assert.doesNotMatch(settingsJs, /\balert\s*\(/, 'settings.js 仍含原生 alert()');
  assert.doesNotMatch(onboardingJs, /\balert\s*\(/, 'onboarding.js 仍含原生 alert()');
  for (const file of [
    'components/settings.html', 'js/settings.js', 'js/settings-search.js',
    'components/onboarding.html', 'js/onboarding.js',
  ]) {
    assert.doesNotMatch(read(file), /\r/, `${file} 不应包含 CRLF`);
  }
});

// ══════════════════════════════════════════════════════════════════════════
// 2. 联网检索源动态显隐第三方 API Key 表单
// ══════════════════════════════════════════════════════════════════════════

test('切换联网搜索源动态显隐对应 Key/URL 输入框，免 Key 源全隐藏，auto 折叠可选第三方源 Key', async () => {
  const h = bootSettings({ storedSettings: { web_search_provider: 'academic_fusion' } });
  await h.open();
  await h.clickTab('web-search');

  const prov = h.el('settings-web-search-provider');
  const optDetails = h.el('settings-web-search-optional-keys');
  const rowOf = id => h.el(id).closest('[data-ws-provider]');
  const bochaRow = rowOf('settings-web-search-bocha-key');
  const bingRow = rowOf('settings-web-search-bing-key');
  const cseRow = rowOf('settings-web-search-cse-key');
  const searxRow = rowOf('settings-web-search-searxng-url');

  const selectProvider = async value => {
    prov.value = value;
    await prov.emit('change');
    await flush();
  };

  // 免 Key 源：全部隐藏
  for (const keyless of ['academic_fusion', 'arxiv', 'openalex', 'crossref', 'minimax_web', 'duckduckgo']) {
    await selectProvider(keyless);
    assert.equal(optDetails.hidden, true, `${keyless} 应隐藏可选 Key 容器`);
    assert.equal(bochaRow.hidden, true, `${keyless} 应隐藏博查 Key`);
    assert.equal(bingRow.hidden, true, `${keyless} 应隐藏 Bing Key`);
    assert.equal(cseRow.hidden, true, `${keyless} 应隐藏 Google CSE Key`);
    assert.equal(searxRow.hidden, true, `${keyless} 应隐藏 SearXNG URL`);
  }

  // bocha：只显示博查 Key
  await selectProvider('bocha');
  assert.equal(optDetails.hidden, false);
  assert.equal(optDetails.open, true);
  assert.equal(optDetails.dataset.mode, 'single');
  assert.equal(bochaRow.hidden, false);
  assert.equal(bingRow.hidden, true);
  assert.equal(cseRow.hidden, true);
  assert.equal(searxRow.hidden, true);

  // google_cse：只显示 Google Key + CX
  await selectProvider('google_cse');
  assert.equal(optDetails.hidden, false);
  assert.equal(optDetails.open, true);
  assert.equal(bochaRow.hidden, true);
  assert.equal(bingRow.hidden, true);
  assert.equal(cseRow.hidden, false);
  assert.equal(searxRow.hidden, true);

  // searxng：只显示 SearXNG URL
  await selectProvider('searxng');
  assert.equal(optDetails.hidden, false);
  assert.equal(optDetails.open, true);
  assert.equal(bochaRow.hidden, true);
  assert.equal(bingRow.hidden, true);
  assert.equal(cseRow.hidden, true);
  assert.equal(searxRow.hidden, false);

  // auto：折叠展示「可选第三方源 Key」
  await selectProvider('auto');
  assert.equal(optDetails.hidden, false);
  assert.equal(optDetails.dataset.mode, 'auto');
  assert.equal(optDetails.open, false);
  assert.equal(bochaRow.hidden, false);
  assert.equal(cseRow.hidden, false);
  assert.equal(searxRow.hidden, false);
  assert.equal(bingRow.hidden, true);
});

// ══════════════════════════════════════════════════════════════════════════
// 3. 跨 Tab 保存隔离 + 底部按钮显隐 + 零 alert() 内联反馈
// ══════════════════════════════════════════════════════════════════════════

test('即时生效 / 页内独立保存 Tab 隐藏全局保存按钮，仅 LLM 与联网检索展示取消+保存', async () => {
  const h = bootSettings();
  await h.open();

  for (const instantTab of ['general', 'models', 'memory', 'im-bot', 'shortcuts', 'about']) {
    await h.clickTab(instantTab);
    assert.equal(h.el('settings-btn-save').hidden, true, `${instantTab} 不应显示全局保存`);
    assert.equal(h.el('settings-btn-cancel').hidden, true, `${instantTab} 不应显示取消`);
    assert.equal(h.el('settings-btn-close').hidden, false, `${instantTab} 应显示关闭`);
    assert.equal(h.el('settings-footer-note').hidden, false, `${instantTab} 应显示底部辅助说明`);
  }

  for (const formTab of ['llm', 'web-search']) {
    await h.clickTab(formTab);
    assert.equal(h.el('settings-btn-save').hidden, false, `${formTab} 应显示全局保存`);
    assert.equal(h.el('settings-btn-cancel').hidden, false, `${formTab} 应显示取消`);
    assert.equal(h.el('settings-btn-close').hidden, true, `${formTab} 不应重复显示关闭`);
    assert.equal(h.el('settings-footer-note').hidden, true, `${formTab} 应隐藏即时生效说明`);
  }
});

test('在「联网检索」Tab 保存绝不因「LLM」必填项或非法上下文窗口报错，且仅提交联网检索字段', async () => {
  const h = bootSettings({
    storedSettings: { provider: 'openai', llm_base_url: '', llm_model: '', llm_api_key: '' },
  });
  await h.open();
  // 故意把 LLM 留在缺必填项 + 非法上下文窗口状态
  await h.clickTab('llm');
  h.el('settings-context-window').value = '12';
  assert.ok(h.ctx.llmMissingFields('openai').length >= 2);

  // 切到「联网检索」Tab 修改并保存
  await h.clickTab('web-search');
  h.el('settings-web-search-enabled').checked = true;
  h.el('settings-web-search-provider').value = 'bocha';
  await h.el('settings-web-search-provider').emit('change');
  h.el('settings-web-search-bocha-key').value = 'bocha-secret-key';

  await h.ctx.saveSettings();
  const posts = h.calls.filter(c => c.url === '/settings' && c.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.web_search_enabled, true);
  assert.equal(posts[0].body.web_search_include_blogs, true);
  assert.equal(posts[0].body.record_external_sources, true);
  assert.equal(posts[0].body.record_file_context, true);
  assert.equal(posts[0].body.web_search_provider, 'bocha');
  assert.equal(posts[0].body.web_search_bocha_key, 'bocha-secret-key');
  assert.equal('provider' in posts[0].body, false, '联网检索保存不得夹带 LLM provider');
  assert.equal('llm_base_url' in posts[0].body, false, '联网检索保存不得夹带 LLM URL');
  assert.equal(h.el('settings-web-search-bocha-key').value, '', '保存成功后应清空明文 Key 输入框');
  assert.deepEqual(h.alerts, []);
});

test('LLM 保存校验失败与 resetSettings() 均走内联反馈条，全程零 alert()', async () => {
  const h = bootSettings({
    storedSettings: { provider: 'openai', llm_base_url: '', llm_model: '', llm_api_key: '' },
    routes: {
      '/api/settings/reset': reply({ status: 'error', message: '重置权限不足' }, 500),
    },
  });
  await h.open();
  await h.clickTab('llm');
  await h.ctx.saveSettings();
  assert.deepEqual(h.alerts, []);
  assert.equal(h.el('settings-inline-feedback').hidden, false);
  assert.match(h.el('settings-inline-feedback').textContent, /还差必填项/);
  assert.equal(h.el('settings-modal').classList.contains('open'), true);

  await h.ctx.resetSettings();
  assert.deepEqual(h.alerts, []);
  assert.equal(h.el('settings-inline-feedback').hidden, false);
  assert.match(h.el('settings-inline-feedback').textContent, /重置失败：重置权限不足/);
  assert.equal(h.reloads(), 0);
});

// ══════════════════════════════════════════════════════════════════════════
// 4. 设置搜索补盲：ollama / 嵌入 / 新建会话 / 飞书 / 博查 + 自动展开 <details>
// ══════════════════════════════════════════════════════════════════════════

test('设置搜索覆盖模型管理、快捷键、个人记忆、IM 机器人、联网检索，并自动展开/还原 <details>', async () => {
  const h = bootSettings({ storedSettings: { web_search_provider: 'auto' }, withSearch: true });
  // 注入动态挂载子组件 DOM（模拟 model-manager / shortcuts / personal-memory / im-bot）
  h.el('tab-models').innerHTML = `
    <div class="mm-status-card" id="mm-status-card">
      <div class="mm-status-title">检测 Ollama 服务</div>
    </div>
    <div class="mm-embed-row" id="mm-embed-unit">
      <button class="mm-btn">测试嵌入后端</button>
    </div>
    <div class="mm-model-item" id="mm-item-qwen">qwen3:8b</div>
  `;
  h.el('tab-shortcuts').innerHTML = `
    <table class="sc-table">
      <tbody>
        <tr id="sc-row-new"><td>新建会话</td><td>Cmd+N</td></tr>
        <tr id="sc-row-theme"><td>切换主题</td><td>Cmd+Shift+T</td></tr>
      </tbody>
    </table>
  `;
  h.el('tab-memory').innerHTML = `
    <section class="personal-memory-card" id="personal-memory-card" data-keywords="个人 记忆 研究方向">
      <div class="setting-row"><label>研究方向</label></div>
    </section>
  `;
  h.el('im-bot-settings-root').innerHTML = `
    <section class="im-card" data-channel="feishu"><h3>飞书</h3><p>WebSocket 长连接</p></section>
    <section class="im-card" data-channel="telegram"><h3>Telegram</h3></section>
  `;
  walk(h.document).forEach(adaptNode);

  await h.open();
  const isHit = node => node.classList.contains('search-hit');

  // 1) 搜「嵌入」→ 自动切到 #tab-models 命中 .mm-embed-row
  h.ctx.applySettingsSearch('嵌入');
  assert.equal(h.el('tab-models').classList.contains('active'), true);
  assert.equal(isHit(h.el('mm-embed-unit')), true);
  assert.equal(h.el('settings-btn-save').hidden, true);

  // 2) 搜「ollama」→ #tab-models 的 .mm-status-card 命中且 tab 不变暗
  h.ctx.applySettingsSearch('ollama');
  assert.equal(isHit(h.el('mm-status-card')), true);
  assert.equal(h.tabBtn('models').classList.contains('search-dim'), false);

  // 3) 搜「新建会话」→ 自动切到 #tab-shortcuts 命中 .sc-table tbody tr
  h.ctx.applySettingsSearch('新建会话');
  assert.equal(h.el('tab-shortcuts').classList.contains('active'), true);
  assert.equal(isHit(h.el('sc-row-new')), true);
  assert.equal(isHit(h.el('sc-row-theme')), false);

  // 4) 搜「飞书」→ #tab-im-bot 的 .im-card[data-channel="feishu"] 命中且 tab 不变暗；搜「飞书 长连接」直达 #tab-im-bot
  h.ctx.applySettingsSearch('飞书');
  const feishuCard = h.el('im-bot-settings-root').querySelector('[data-channel="feishu"]');
  const tgCard = h.el('im-bot-settings-root').querySelector('[data-channel="telegram"]');
  assert.equal(h.tabBtn('im-bot').classList.contains('search-dim'), false);
  assert.equal(isHit(feishuCard), true);
  assert.equal(isHit(tgCard), false);

  h.ctx.applySettingsSearch('飞书 长连接');
  assert.equal(h.el('tab-im-bot').classList.contains('active'), true);
  assert.equal(isHit(feishuCard), true);
  assert.equal(isHit(tgCard), false);

  // 5) 搜「研究方向」→ 自动切到 #tab-memory 命中 .personal-memory-card
  h.ctx.applySettingsSearch('研究方向');
  assert.equal(h.el('tab-memory').classList.contains('active'), true);
  assert.equal(isHit(h.el('personal-memory-card')), true);

  // 6) 搜「博查」→ 自动切到 #tab-web-search，命中博查表单并自动展开可选 Key <details>，且底部保存按钮亮出
  const optDetails = h.el('settings-web-search-optional-keys');
  assert.equal(optDetails.open, false);
  h.ctx.applySettingsSearch('博查');
  assert.equal(h.el('tab-web-search').classList.contains('active'), true);
  assert.equal(isHit(h.el('settings-web-search-bocha-key').closest('.form-group')), true);
  assert.equal(optDetails.open, true, '命中被折叠的博查项时必须自动展开 <details>');
  assert.equal(h.el('settings-btn-save').hidden, false, '搜索跳到表单 Tab 后应同步显示底部保存按钮');

  // 7) 搜「阶梯基数」→ 自动展开 #settings-llm-advanced，清空后自动还原折叠
  const llmAdv = h.el('settings-llm-advanced');
  assert.ok(!llmAdv.open);
  h.ctx.applySettingsSearch('阶梯基数');
  assert.equal(h.el('tab-llm').classList.contains('active'), true);
  assert.equal(llmAdv.open, true, '命中高级推理参数时必须自动展开 <details>');
  assert.equal(optDetails.open, false, '上一次搜索自动展开的 <details> 应还原折叠');

  h.ctx.clearSettingsSearch();
  assert.equal(llmAdv.open, false, '清空搜索后自动展开的 <details> 应恢复折叠');
  assert.equal(h.el('tab-general').classList.contains('active'), true);
  assert.equal(h.el('settings-btn-save').hidden, true);
});

// ══════════════════════════════════════════════════════════════════════════
// 5. Onboarding 诚实守卫（跳步未保存 + 索引部分失败/超时）与零 alert()
// ══════════════════════════════════════════════════════════════════════════

test('Onboarding 修改第 2 步配置后点步骤条直跳第 4 步，诚实提示未保存且不渲染假「配置已保存」', async () => {
  let saved = { provider: 'openai', llm_base_url: 'https://api.openai.com/v1', llm_model: 'old-model', llm_api_key: '***' };
  const h = bootOnboarding({
    routes: {
      '/settings': () => reply({ settings: saved }),
      '/onboarding/configure': (_opts, body) => {
        saved = { ...body, ...(body.llm_api_key ? { llm_api_key: '***' } : { llm_api_key: '***' }) };
        return reply({ status: 'ok', applied: Object.keys(body).length, settings: saved });
      },
    },
  });
  await h.ctx.openOnboarding();
  await h.ctx.obGoToStep(2);

  // 修改模型名但不点「下一步」保存，直接点顶部步骤条跳到第 4 步
  h.el('ob-api-model').value = 'new-unsaved-model';
  await h.el('ob-api-model').emit('input');
  assert.equal(h.readVar('_obDirty'), true);
  assert.equal(h.readVar('_obSavedInWizard'), false);

  await h.ctx.obGoToStep(4);
  assert.equal(h.el('ob-finish-icon').textContent, '⚠️');
  assert.notEqual(h.el('ob-finish-title').textContent, '配置已保存');
  assert.match(h.el('ob-finish-title').textContent, /尚未保存/);
  assert.equal(h.el('ob-finish-warning').hidden, false);
  assert.match(h.el('ob-finish-warning').textContent, /⚠️ 你的模型配置修改尚未保存，可返回第 2 步保存/);
  assert.equal(h.el('ob-finish-back-step2').hidden, false);

  // 返回第 2 步真正保存后，再进入第 4 步才渲染 🎉 配置已保存
  await h.ctx.obGoToStep(2);
  await h.ctx.obNextStep();
  assert.equal(h.readVar('_obDirty'), false);
  assert.equal(h.readVar('_obSavedInWizard'), true);

  await h.ctx.obGoToStep(4);
  assert.equal(h.el('ob-finish-icon').textContent, '🎉');
  assert.equal(h.el('ob-finish-title').textContent, '配置已保存');
  assert.equal(h.el('ob-finish-warning').hidden, true);

  // 保存后若又回去改了配置且跳过保存，再次进入第 4 步仍必须诚实告警
  await h.ctx.obGoToStep(2);
  h.el('ob-api-model').value = 'edited-again-unsaved';
  await h.el('ob-api-model').emit('input');
  await h.ctx.obGoToStep(4);
  assert.equal(h.el('ob-finish-icon').textContent, '⚠️');
  assert.notEqual(h.el('ob-finish-title').textContent, '配置已保存');
  assert.equal(h.el('ob-finish-warning').hidden, false);
  assert.match(h.el('ob-finish-warning').textContent, /你的模型配置修改尚未保存/);
});

test('Onboarding Step 3 索引部分失败（errors > 0）进入 Step 4：切换 ⚠️ 图标并以高对比警告框独立展示', async () => {
  const clock = makeClock();
  const h = bootOnboarding({
    clock,
    routes: {
      '/settings': reply({ settings: { provider: 'ollama', ollama_model: 'qwen3:8b' } }),
      '/onboarding/configure': (_opts, body) => reply({ status: 'ok', applied: Object.keys(body).length, settings: body }),
      '/onboarding/import': reply({ status: 'ok', folder: '/papers', count: 3, titles: ['Alpha'] }),
      '/onboarding/index': reply({ status: 'ok', total: 3 }),
      '/onboarding/index-progress': reply({
        status: 'done', total: 3, done: 3, indexed: 1, errors: 2, current: '', error: null, elapsed_s: 18,
      }),
    },
  });
  await h.ctx.openOnboarding();
  await h.ctx.obGoToStep(2);
  h.el('ob-ollama-model').value = 'qwen3:8b';
  await h.ctx.obNextStep(); // 保存配置并进入 Step 3

  const p = h.ctx.obImportAndIndex('/papers');
  await flush();
  await clock.advance(1200);
  await p;

  assert.equal(h.readVar('obCurrentStep'), 4);
  assert.equal(h.el('ob-finish-icon').textContent, '⚠️');
  assert.equal(h.el('ob-finish-warning').hidden, false);
  assert.equal(h.el('ob-finish-warning').role, 'alert');
  assert.match(h.el('ob-finish-warning').textContent, /2 篇没能索引进去/);
  assert.match(h.el('ob-finish-warning').textContent, /1\/3 篇可用/);
  assert.doesNotMatch(h.el('ob-finish-text').textContent, /没能索引进去/, '失败详情应独立进警告框，不再默默塞进普通正文末尾');
});

test('Onboarding Step 3 索引超时进入 Step 4：切换 ⚠️ 图标并在警告框展示超时详情', async () => {
  const clock = makeClock();
  const h = bootOnboarding({
    clock,
    routes: {
      '/settings': reply({ settings: { provider: 'ollama', ollama_model: 'qwen3:8b' } }),
      '/onboarding/import': reply({ status: 'ok', folder: '/papers', count: 10, titles: ['Slow'] }),
      '/onboarding/index': reply({ status: 'ok', total: 10 }),
      '/onboarding/index-progress': reply({
        status: 'running', total: 10, done: 2, indexed: 2, errors: 0, current: 'slow.pdf', error: null, elapsed_s: 605,
      }),
    },
  });
  await h.ctx.openOnboarding();
  await h.ctx.obGoToStep(3);
  const p = h.ctx.obImportAndIndex('/papers');
  await flush();
  await clock.advance(600001);
  await p;

  assert.equal(h.readVar('obCurrentStep'), 4);
  assert.equal(h.el('ob-finish-icon').textContent, '⚠️');
  assert.equal(h.el('ob-finish-warning').hidden, false);
  assert.match(h.el('ob-finish-warning').textContent, /⏳/);
  assert.match(h.el('ob-finish-warning').textContent, /停止等待/);
  assert.doesNotMatch(h.el('ob-finish-text').textContent, /停止等待/, '超时警告应落在独立警告框而非普通正文末尾');
});

test('Onboarding obSaveConfig 校验失败与保存异常均走内联提示条，零原生 alert()', async () => {
  const h = bootOnboarding({
    routes: {
      '/settings': reply({ settings: { provider: 'ollama', ollama_model: '' } }),
      '/onboarding/models': reply({ status: 'ok', models: [] }),
      '/onboarding/configure': reply({ detail: '配置文件只读' }, 503),
    },
  });
  await h.ctx.openOnboarding();
  await h.ctx.obGoToStep(2);

  // 1) Ollama 缺模型
  h.el('ob-ollama-model').value = '';
  assert.equal(await h.ctx.obSaveConfig(), false);
  assert.deepEqual(h.alerts, []);
  assert.equal(h.el('ob-inline-feedback').hidden, false);
  assert.equal(h.el('ob-inline-feedback').role, 'alert');
  assert.match(h.el('ob-inline-feedback').textContent, /请选择可用模型/);

  // 2) OpenAI 缺 API Key
  const openaiRadio = h.document.querySelectorAll('input[name="llm-source"]').find(r => r.value === 'openai');
  h.document.querySelectorAll('input[name="llm-source"]').forEach(r => { r.checked = r === openaiRadio; });
  h.el('ob-api-key').value = '';
  assert.equal(await h.ctx.obSaveConfig(), false);
  assert.deepEqual(h.alerts, []);
  assert.equal(h.el('ob-inline-feedback').hidden, false);
  assert.match(h.el('ob-inline-feedback').textContent, /请输入 API Key/);

  // 3) 后端保存报错
  h.el('ob-api-key').value = 'sk-test-key';
  h.el('ob-api-model').value = 'gpt-4o';
  assert.equal(await h.ctx.obSaveConfig(), false);
  assert.deepEqual(h.alerts, []);
  assert.equal(h.el('ob-inline-feedback').hidden, false);
  assert.match(h.el('ob-inline-feedback').textContent, /未能确认配置保存生效.*配置文件只读/);
});
