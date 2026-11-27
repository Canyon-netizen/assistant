#!/usr/bin/env node
// app/frontend/tests/ultra_button.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 ⚡ Ultra 快捷按钮
//        （toggleUltra / syncUltraBtn 及其 DOMContentLoaded 接线）
//
// 背景：用户指出「你现在没有给 ultra 按钮啊」。查下来功能其实在
// （max 档 + 工作流自动路由），是三档时代改 6 档下拉时把这个视觉入口弄丢了 ——
// 最高档被叫成「推理 最高」，既没有 ⚡ 也没有 Ultra 字样。
//
// 这个按钮**不是第七个档位**，而是「一键切到 max 档」的快捷方式：
// 状态真源始终是 #reasoning-select 的 value，按钮是它的第二个视图。
// 于是最容易出的两类错都在这里：
//   ① 点了不生效（监听器漏挂 / 漏 Chat. 前缀）
//   ② 点了生效、随后又被设置默认值悄悄冲掉（dataset.touched 没置位）
// 两者症状都是"点了没反应"，只能靠自动化钉死。
//
// 运行：node app/frontend/tests/ultra_button.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const CURSOR_CSS = join(HERE, '..', 'css', 'cursor.css');

let SRC, HTML, CSS;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  HTML = readFileSync(INDEX_HTML, 'utf8');
  CSS = readFileSync(CURSOR_CSS, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

// ── mini DOM ──────────────────────────────────────────────────
function makeSelect(id) {
  const listeners = {};
  return {
    id,
    value: '',
    title: '',
    dataset: {},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    userSelect(v) {
      this.value = v;
      (listeners.change || []).forEach((fn) => fn({ target: this }));
    },
    _clickHandlers() { return listeners.click || []; },
  };
}

function makeBtn(id) {
  const listeners = {};
  return {
    id,
    dataset: { on: '0' },
    attrs: {},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    setAttribute(k, v) { this.attrs[k] = v; },
    userClick() {
      // 真实点击事件对象带 preventDefault；少了它 handler 第一行就抛
      const ev = { target: this, preventDefault() {} };
      (listeners.click || []).forEach((fn) => fn(ev));
    },
    _hasClickListener() { return (listeners.click || []).length > 0; },
  };
}

/** 从真实源码切出「档位 + Ultra」整段，含 setReasoningMode 的函数体 */
function tierBlock() {
  const start = SRC.indexOf('const REASONING_MODES');
  const endMark = 'function setReasoningMode(mode) {';
  const end = SRC.indexOf(endMark, start);
  assert.ok(start > 0 && end > start, '在 chat.js 里找不到推理档位那一节');
  let i = SRC.indexOf('{', SRC.indexOf('}', end));
  let depth = 0, fnEnd = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { fnEnd = i + 1; break; } }
  }
  return SRC.slice(start, fnEnd);
}

/**
 * 切出 DOMContentLoaded 里档位下拉 + Ultra 按钮的**真实**接线代码。
 *
 * ⚠ 必须**从 _effSel 起**：Ultra 按钮要验证"下拉手动改档位后按钮自动熄灭"，
 *   那条路径走的是下拉的 change 监听器 → setReasoningMode → syncReasoningSeg
 *   → syncUltraBtn。只切 Ultra 那一段的话这条监听器不存在，
 *   用例会误报成产品 bug。
 */
function wiringSnippet() {
  const start = SRC.indexOf("const _effSel = document.getElementById('reasoning-select')");
  assert.ok(start > 0, '在 chat.js 里找不到 _effSel 接线代码');
  const tail = '\n  Chat.syncUltraBtn();';
  const end = SRC.indexOf(tail, start);
  assert.ok(end > start, '接线代码没有以独立的 Chat.syncUltraBtn() 收尾');
  return SRC.slice(start, end + tail.length);
}

/**
 * 装好 mini DOM 并执行真实源码。
 * @param configDefault 设置里配置的默认档（模拟 /api/settings/llm 的返回）
 */
function boot({ configDefault = null, wire = true } = {}) {
  const sel = makeSelect('reasoning-select');
  const btn = makeBtn('btn-ultra');
  const doc = {
    els: { 'reasoning-select': sel, 'btn-ultra': btn },
    getElementById(id) { return this.els[id] || null; },
    // 配置面板的「点空白处关闭」也挂在 document 上，真实浏览器有这三个成员
    addEventListener() {},
    contains() { return false; },
  };
  const fetchStub = () => Promise.resolve({
    json: () => Promise.resolve(
      configDefault == null ? {} : { reasoning_mode: configDefault }),
  });

  const Chat = {};
  // 接线代码调的是 `Chat.toggleUltra()`，这里先手工挂好，否则会抛 not a function
  const bootstrap =
    'Chat.syncReasoningSeg = syncReasoningSeg;\n' +
    'Chat.setReasoningMode = setReasoningMode;\n' +
    'Chat.toggleUltra = toggleUltra;\n' +
    'Chat.syncUltraBtn = syncUltraBtn;';

  const f = new Function('window', 'document', 'el', 'escapeHtml', 'fetch', 'Chat',
    `${tierBlock()}
     ${bootstrap}
     ${wire ? wiringSnippet() : ''}
     return { getReasoningMode, syncReasoningSeg, setReasoningMode,
              toggleUltra, syncUltraBtn, _Chat: Chat };`);
  const api = f({ fetch: fetchStub }, doc, (id) => doc.getElementById(id), (s) => String(s), fetchStub, Chat);
  return { api, sel, btn, doc };
}

// ============================================================
// 1. 按钮存在，且样式区分得开
// ============================================================
test('index.html 里有 #btn-ultra，文案含 Ultra', () => {
  const m = HTML.match(/<button[^>]*id="btn-ultra"[\s\S]*?<\/button>/);
  assert.ok(m, 'index.html 里找不到 #btn-ultra');
  assert.match(m[0], /Ultra/, '按钮文案里没有 Ultra');
  assert.match(m[0], /⚡/, '按钮没有 ⚡ 图标');
  assert.match(m[0], /composer-btn--ultra/, '按钮没有挂 composer-btn--ultra 类');
});

test('CSS 里有 .composer-btn--ultra 的开启态', () => {
  assert.match(CSS, /\.composer-btn--ultra\[data-on="1"\]/,
    '缺少 data-on="1" 的高亮样式');
});

// ============================================================
// 2. 点击生效（接线没漏）
// ============================================================
test('接线代码给按钮挂了 click 监听', () => {
  const { btn } = boot();
  assert.ok(btn._hasClickListener(), 'btn-ultra 没有 click 监听');
});

test('点一下切到 max 档', () => {
  const { btn, sel, api } = boot({ configDefault: 'default' });
  sel.value = 'default';
  btn.userClick();
  assert.equal(sel.value, 'max');
  assert.equal(api.getReasoningMode(), 'max');
});

test('已经是 max 时再点回到 default（toggle 语义）', () => {
  const { btn, sel, api } = boot({ configDefault: 'max' });
  sel.value = 'max';
  btn.userClick();
  assert.equal(sel.value, 'default');
  assert.equal(api.getReasoningMode(), 'default');
});

// ============================================================
// 3. 不会被设置默认值悄悄冲掉（本文件最要紧的一条）
// ============================================================
test('点击后置 touched=1：设置默认值迟到不会把 Ultra 冲掉', () => {
  const { btn, sel } = boot({ configDefault: 'default' });
  sel.value = 'default';
  btn.userClick();
  assert.equal(sel.value, 'max');
  // 模拟 settings 请求稍晚返回后触发的同步
  // —— 若没置 touched，syncReasoningSeg 会认为"用户没改过"而写回 default
  assert.equal(sel.dataset.touched, '1',
    '点击 Ultra 没置 dataset.touched，settings 迟到会把它冲回默认档');
});

// ============================================================
// 4. 按钮高亮跟随下拉（双向同步）
// ============================================================
test('syncUltraBtn 按当前档位点亮/熄灭', () => {
  const { api, btn, sel } = boot();
  sel.value = 'max';
  api.syncUltraBtn();
  assert.equal(btn.dataset.on, '1');

  sel.value = 'high';
  api.syncUltraBtn();
  assert.equal(btn.dataset.on, '0');
});

test('下拉手动改档位后 Ultra 按钮自动熄灭', () => {
  const { btn, sel } = boot({ configDefault: 'max' });
  sel.value = 'max';
  // 走真实接线：syncReasoningSeg 末尾会调 syncUltraBtn
  sel.userSelect('medium');
  assert.equal(sel.value, 'medium');
  assert.equal(btn.dataset.on, '0', '下拉从 max 改到 medium，Ultra 按钮还亮着');
});

test('从下拉选到 max 时 Ultra 按钮自动点亮', () => {
  const { btn, sel } = boot({ configDefault: 'default' });
  sel.value = 'default';
  sel.userSelect('max');
  assert.equal(btn.dataset.on, '1', '下拉选到 max，Ultra 按钮没亮');
});

test('按钮带 aria-pressed，读屏也能知道开没开', () => {
  const { api, btn, sel } = boot();
  sel.value = 'max';
  api.syncUltraBtn();
  assert.equal(btn.attrs['aria-pressed'], 'true');
});
