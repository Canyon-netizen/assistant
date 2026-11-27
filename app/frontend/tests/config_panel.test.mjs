#!/usr/bin/env node
// app/frontend/tests/config_panel.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的「配置面板」一节
//        （toggleConfigPanel / renderConfigPanel / renderConfigTiers /
//          onConfigPanelClick / syncConfigPill）
//
// 背景：用户指出「这两个部分应该合并」—— 推理档位下拉在工具条左、
// 模型 pill 在最右，视觉上被拉得很开，但两者回答的是同一个问题：
// 「这次对话用什么配置」。合并成一个 pill，点开面板选。
//
// 设计上最关键的一点：**档位真源始终是那个 hidden 的 #reasoning-select**，
// 面板只是它的第二个视图（和 ⚡ Ultra 按钮同一套路）。所以
// getReasoningMode() 一行没改，三个入口（面板 / Ultra 按钮 / hidden select）
// 也不可能失同步。这个文件守的就是这条不变式。
//
// 运行：node app/frontend/tests/config_panel.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');

let SRC, HTML;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  HTML = readFileSync(INDEX_HTML, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

// ── mini DOM ──────────────────────────────────────────────────
function makeSelect() {
  const listeners = {};
  return {
    id: 'reasoning-select',
    value: '', title: '', dataset: {},
    addEventListener(t, fn) { (listeners[t] ||= []).push(fn); },
    _hasChange() { return (listeners.change || []).length > 0; },
  };
}

function makeEl(id, extra = {}) {
  const listeners = {};
  return {
    id, textContent: '', innerHTML: '', hidden: false, dataset: {}, attrs: {},
    contains() { return false; },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(t, fn) { (listeners[t] ||= []).push(fn); },
    ...extra,
  };
}

/** 切出「档位 + Ultra + 配置面板」整段 */
function block() {
  const start = SRC.indexOf('const REASONING_MODES');
  assert.ok(start > 0, '找不到 REASONING_MODES');
  // 一直切到 renderConfigTiers / onConfigPanelClick 之后的 setReasoningMode
  const anchor = 'function setReasoningMode(mode) {';
  const end = SRC.indexOf(anchor, start);
  assert.ok(end > start, '找不到 setReasoningMode 作为区间终点');
  // onConfigPanelClick 定义在 setReasoningMode 之前，但要确认区间覆盖到它
  const idx = SRC.indexOf('function onConfigPanelClick', start);
  assert.ok(idx > start && idx < end, '配置面板函数不在切取区间内');
  let i = SRC.indexOf('{', SRC.indexOf('}', end));
  let depth = 0, fnEnd = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { fnEnd = i + 1; break; } }
  }
  return SRC.slice(start, fnEnd);
}

function boot({ provider = 'anthropic', models = [] } = {}) {
  const sel = makeSelect();
  const els = {
    'reasoning-select': sel,
    'btn-ultra': makeEl('btn-ultra'),
    'config-pill': makeEl('config-pill'),
    'config-panel': makeEl('config-panel'),
    'config-model-list': makeEl('config-model-list'),
    'config-tier-list': makeEl('config-tier-list'),
    'config-pill-model': makeEl('config-pill-model'),
    'config-pill-tier': makeEl('config-pill-tier'),
    'config-note': makeEl('config-note'),
  };
  const doc = { getElementById: (id) => els[id] || null };

  const fetchStub = (url) => {
    if (String(url).includes('/api/llm/models')) {
      return Promise.resolve({ json: () => Promise.resolve({ models }) });
    }
    if (String(url).includes('/api/settings/llm')) {
      return Promise.resolve({ json: () => Promise.resolve({ provider }) });
    }
    return Promise.resolve({ json: () => Promise.resolve({}) });
  };

  const f = new Function('window', 'document', 'el', 'escapeHtml', 'fetch', 'openSettings',
    `${block()}
     return { getReasoningMode, syncReasoningSeg, setReasoningMode,
              toggleConfigPanel, renderConfigPanel, renderConfigTiers,
              onConfigPanelClick, syncConfigPill };`);

  // chat.js 内部统一用 el() 取元素，测试要提供同一个入口
  const el = (id) => doc.getElementById(id);
  let settingsOpened = 0;
  const api = f({ fetch: fetchStub }, doc, el, (s) => String(s), fetchStub,
    () => { settingsOpened += 1; });
  return { api, sel, els, settingsOpened: () => settingsOpened };
}

// ============================================================
// 1. HTML 结构
// ============================================================
test('工具条上有一个 config-pill 和一个 config-panel', () => {
  assert.match(HTML, /id="config-pill"/, '缺 #config-pill');
  assert.match(HTML, /id="config-panel"/, '缺 #config-panel');
});

test('#reasoning-select 仍在 DOM 里（它是档位真源，只能藏不能删）', () => {
  const m = HTML.match(/<select[^>]*id="reasoning-select"[\s\S]*?<\/select>/);
  assert.ok(m, 'index.html 里找不到 #reasoning-select');
  assert.match(m[0], /\bhidden\b/, 'select 没有被隐藏起来');
  const values = [...m[0].matchAll(/value="([^"]+)"/g)].map((x) => x[1]);
  assert.deepEqual(values,
    ['default', 'low', 'medium', 'high', 'xhigh', 'max']);
});

test('旧的 model-pill 已从工具条移除（否则两个入口并存会各说各话）', () => {
  assert.ok(!/id="model-pill"/.test(HTML), '#model-pill 还留在 index.html 里');
});

// ============================================================
// 2. 面板的档位列表 = 6 档，max 档明确叫 Ultra
// ============================================================
test('档位列表渲染 6 项，且最高档标为 ⚡ Ultra', () => {
  const { api, els } = boot();
  api.renderConfigTiers();
  const html = els['config-tier-list'].innerHTML;
  for (const m of ['default', 'low', 'medium', 'high', 'xhigh', 'max']) {
    assert.ok(html.includes(`data-tier="${m}"`), `档位列表缺 ${m}`);
  }
  assert.ok(html.includes('⚡ Ultra'), '最高档没有标成 ⚡ Ultra');
});

test('档位列表每一项都带输出上限倍率（不然 6 档看着像 6 个等价按钮）', () => {
  const { api, els } = boot();
  api.renderConfigTiers();
  const html = els['config-tier-list'].innerHTML;
  for (const mult of ['用设置值', '×2', '×4', '×6', '×10', '×16']) {
    assert.ok(html.includes(mult), `档位列表缺倍率标记 ${mult}`);
  }
});

test('档位列表勾选状态跟随当前档位', () => {
  const { api, els, sel } = boot();
  sel.value = 'high';
  api.renderConfigTiers();
  assert.ok(els['config-tier-list'].innerHTML.includes('data-tier="high" aria-checked="true"'));
});

// ============================================================
// 3. 面板点档位 → 改的是 hidden select（真源）
// ============================================================
test('面板点档位会写进 #reasoning-select 并置 touched', () => {
  const { api, sel } = boot();
  sel.value = 'default';
  api.onConfigPanelClick({
    target: { closest: () => ({ dataset: { tier: 'xhigh' } }) },
  });
  assert.equal(sel.value, 'xhigh');
  assert.equal(sel.dataset.touched, '1', '没置 touched，settings 迟到会冲掉');
  assert.equal(api.getReasoningMode(), 'xhigh');
});

test('面板点「去设置」会关面板（别把弹层留在屏幕上）', () => {
  const { api, els, settingsOpened } = boot();
  els['config-panel'].hidden = false;
  api.onConfigPanelClick({
    target: { closest: () => ({ dataset: { act: 'open-settings' } }) },
  });
  assert.equal(els['config-panel'].hidden, true);
  assert.equal(settingsOpened(), 1, '没有真的跳去设置');
});

// ============================================================
// 4. pill 上的档位标签
// ============================================================
test('pill 的档位标签跟随当前档位', () => {
  const { api, els, sel } = boot();
  sel.value = 'max';
  api.syncConfigPill();
  assert.equal(els['config-pill-tier'].textContent, '最高');
  assert.equal(els['config-pill-tier'].dataset.level, 'max');

  sel.value = 'default';
  api.syncConfigPill();
  assert.equal(els['config-pill-tier'].textContent, '默认');
  assert.equal(els['config-pill-tier'].dataset.level, 'default');
});

test('syncReasoningSeg 会顺带刷新 pill 标签（否则切档位 pill 不跟着变）', () => {
  const { api, els, sel } = boot();
  sel.value = 'medium';
  api.setReasoningMode('low');
  assert.equal(els['config-pill-tier'].textContent, '低');
});

// ============================================================
// 5. 面板开合
// ============================================================
test('toggleConfigPanel 开合会同步 aria-expanded', () => {
  const { api, els } = boot();
  els['config-panel'].hidden = true;
  api.toggleConfigPanel(true);
  assert.equal(els['config-panel'].hidden, false);
  assert.equal(els['config-pill'].attrs['aria-expanded'], 'true');

  api.toggleConfigPanel(false);
  assert.equal(els['config-panel'].hidden, true);
  assert.equal(els['config-pill'].attrs['aria-expanded'], 'false');
});

// ============================================================
// 6. 不假装能列云端模型 + 如实说明本地模型的档位局限
// ============================================================
test('云端 provider 不画假模型列表，只显示当前模型并指路去设置', async () => {
  const { api, els } = boot({ provider: 'anthropic' });
  await api.renderConfigPanel();
  const html = els['config-model-list'].innerHTML;
  assert.ok(html.includes('data-act="open-settings"'), '云端时没给出「去设置」入口');
  assert.ok(html.includes('当前模型'), '云端时没如实显示当前模型');
});

test('本地 provider 列 /api/llm/models 拿到的模型', async () => {
  const { api, els } = boot({ provider: 'ollama', models: ['qwen3:8b', 'qwen3:14b'] });
  await api.renderConfigPanel();
  const html = els['config-model-list'].innerHTML;
  assert.ok(html.includes('qwen3:8b'), '没列出 qwen3:8b');
  assert.ok(html.includes('qwen3:14b'), '没列出 qwen3:14b');
});

test('本地模型推理支持按端点确认，档位不能认证深度', async () => {
  const { api, els } = boot({ provider: 'ollama', models: ['qwen3:8b'] });
  await api.renderConfigPanel();
  const note = els['config-note'];
  assert.equal(note.dataset.kind, 'warn', '本地模型提示没有标成 warn');
  assert.match(note.textContent, /输出上限/);
  assert.match(note.textContent, /模型和端点支持/);
  assert.match(note.textContent, /不能仅凭档位确认思考深度/);
  assert.doesNotMatch(note.textContent, /本地模型不支持|思考深度不会变/);
});

test('云端时不显示那条本地告警（否则误导）', async () => {
  const { api, els } = boot({ provider: 'anthropic' });
  await api.renderConfigPanel();
  assert.notEqual(els['config-note'].dataset.kind, 'warn');
});
