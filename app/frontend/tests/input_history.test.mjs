#!/usr/bin/env node
// app/frontend/tests/input_history.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的「输入历史（↑/↓）」一节
//        （_pushInputHistory / _onHistoryKey / _resetInputHistory）
//
// 背景：用户问「为啥没有办法通过输入向上键调出上次输入的内容」。
// 查证结论是**从来没写过**，不是坏了：#input 上原本只有两个 keydown
//   （index.html 的 Enter→sendMessage、papers.js 的斜杠补全），
//   9 个默认快捷键里也没有一个用 Up/Down。
//
// 守的三个真坑（每一条都对应一个静默失效的失效方式）：
//
//   1. **与斜杠补全抢 ↑↓。** papers.js 在模块顶层绑 #input 的 keydown，
//      且 swallow() 只 stopPropagation、**不** stopImmediatePropagation
//      —— 同节点上后注册的监听器照样会跑。chat.js 加载更早（index.html
//      第 7 行 vs 第 16 行），但 chat.js 的接线在 DOMContentLoaded 里，
//      所以实际是 papers.js 先跑、我们后跑。**必须自己判 _paletteOpen()**。
//
//   2. **中文输入法组字中。** isComposing / keyCode 229 时上下键是选候选词，
//      抢来翻历史会把正在打的字冲掉。
//
//   3. **多行文本。** 光标在中间时上下键必须归光标，不能翻历史 ——
//      用户写了个两行草稿，光标在第二行，按 ↑ 期望回到第一行而不是丢掉草稿。
//
// 运行：node app/frontend/tests/input_history.test.mjs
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

/** 造一个 textarea 替身：value / 光标 / 事件派发都要真的能用。 */
function makeTextarea(initial = '') {
  const listeners = {};
  const ta = {
    id: 'input',
    value: initial,
    selectionStart: initial.length,
    selectionEnd: initial.length,
    style: { height: '' },
    addEventListener(t, fn) { (listeners[t] ||= []).push(fn); },
    dispatchEvent(ev) {
      (listeners[ev.type] || []).forEach((fn) => fn(ev));
      return true;
    },
    _fire(t, ev) { (listeners[t] || []).forEach((fn) => fn(ev)); },
    _count(t) { return (listeners[t] || []).length; },
    /** 把光标放到第 line 行（1 起）行首 */
    _caretToLine(line) {
      const idx = ta.value.split('\n').slice(0, line - 1).join('\n').length;
      ta.selectionStart = idx + (line > 1 ? 1 : 0);
      ta.selectionEnd = ta.selectionStart;
    },
  };
  return ta;
}

class FakeEvent {
  constructor(type, opts = {}) { this.type = type; Object.assign(this, opts); }
}

function mkKey(key, extra = {}) {
  return {
    type: 'keydown', key,
    isComposing: false, keyCode: 0,
    altKey: false, ctrlKey: false, metaKey: false, shiftKey: false,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    ...extra,
  };
}

/** 切出「输入历史」整段：常量区 → _onHistoryKey 结束（sendMessage 之前） */
function block() {
  const start = SRC.indexOf('const INPUT_HISTORY_MAX');
  assert.ok(start > 0, '找不到 INPUT_HISTORY_MAX');
  const end = SRC.indexOf('async function sendMessage(', start);
  assert.ok(end > start, '找不到 sendMessage 作为区间终点');
  // 确认关键函数都在切取区间内（少一个就是"函数没定义"的 ReferenceError）
  for (const name of ['_resetInputHistory', '_pushInputHistory', '_paletteOpen', '_onHistoryKey']) {
    const i = SRC.indexOf(`function ${name}`, start);
    assert.ok(i > start && i < end, `${name} 不在切取区间内`);
  }
  return SRC.slice(start, end);
}

function boot({ paletteOpen = false } = {}) {
  const ta = makeTextarea();
  const els = { input: ta };
  const doc = { getElementById: (id) => els[id] || null };
  const el = (id) => doc.getElementById(id);

  const win = { Papers: { state: { open: paletteOpen } } };

  const f = new Function('window', 'document', 'Event', 'el',
    `${block()}
     return { _onHistoryKey, _pushInputHistory, _resetInputHistory,
              isProgrammaticInput: () => _suppressNavReset,
              resetHistoryNav: () => { _historyIdx = -1; },
              get history() { return _inputHistory.slice(); },
              get idx() { return _historyIdx; },
              get draft() { return _historyDraft; } };`);

  const api = f(win, doc, FakeEvent, el);

  // 复现 DOMContentLoaded 里的接线：#input 上挂 keydown（→ onHistoryKey）
  // 和 input（手工编辑后重置导航，但放过我们自己程序化填值的那次）。
  // 少了这段，下面所有 press() 都会静默无效 —— 监听器压根没挂。
  ta.addEventListener('keydown', (e) => api._onHistoryKey(e));
  ta.addEventListener('input', () => {
    if (api.isProgrammaticInput()) return;
    api.resetHistoryNav();
  });

  return { api, ta, win };
}

/** 发一个 keydown 给 #input 上的历史监听器 */
function press(h, key, extra) {
  const ev = mkKey(key, extra);
  h.ta._fire('keydown', ev);
  return ev;
}

// ============================================================
// 1. 接线存在性
// ============================================================

test('DOMContentLoaded 里给 #input 绑了 keydown 和 input', () => {
  assert.match(SRC, /getElementById\('input'\)[\s\S]{0,400}addEventListener\('keydown'/,
    '没找到 #input 的 keydown 接线');
  assert.match(SRC, /_histInput\.addEventListener\('keydown'[^\n]*onHistoryKey/,
    'keydown 没有走到 onHistoryKey');
  assert.match(SRC, /_histInput\.addEventListener\('input'/,
    '没找到 input 监听（用来把手工编辑后重置导航）');
});

test('三个口都挂在 Chat 命名空间上（接线用的是 Chat. 前缀）', () => {
  assert.match(SRC, /onHistoryKey:\s*_onHistoryKey/, 'Chat.onHistoryKey 没导出');
  assert.match(SRC, /isProgrammaticInput:\s*\(\)\s*=>\s*_suppressNavReset/, 'Chat.isProgrammaticInput 没导出');
  assert.match(SRC, /resetHistoryNav:\s*\(\)\s*=>\s*\{\s*_historyIdx\s*=\s*-1/, 'Chat.resetHistoryNav 没导出');
});

test('sendMessage 发送前把原文存进历史', () => {
  const i = SRC.indexOf('async function sendMessage(');
  const seg = SRC.slice(i, i + 900);
  assert.match(seg, /_pushInputHistory\(raw\)/, 'sendMessage 没有记录输入历史');
  // 存的是 raw（用户原文），不能是拼了附件提示行的 text
  assert.ok(!/_pushInputHistory\(text\)/.test(seg), '存错了：应存 raw 而不是拼了附件行的 text');
});

test('切会话会清空历史（范围限定为本会话）', () => {
  const li = SRC.indexOf('async function loadSession(id) {');
  const ls = SRC.slice(li, li + 400);
  assert.match(ls, /_resetInputHistory\(true\)/, 'loadSession 没有清空历史');
  const cs = SRC.match(/^  async function createNewSession\(\) \{\n([\s\S]*?)^  \}/m)?.[1];
  assert.match(cs ?? '', /\} else \{\s*(?:\/\/[^\n]*\n\s*)*_resetInputHistory\(true\)/,
    'createNewSession 的 else 分支没清空（loadSession 分支会顺带清，但 else 不经过它）');
});

// ============================================================
// 2. push 语义
// ============================================================

test('push 存的是用户原文，末尾最新', () => {
  const h = boot();
  h.api._pushInputHistory('第一条');
  h.api._pushInputHistory('第二条');
  assert.deepEqual(h.api.history, ['第一条', '第二条']);
});

test('连着发同一条不记两遍', () => {
  const h = boot();
  h.api._pushInputHistory('重复');
  h.api._pushInputHistory('重复');
  assert.deepEqual(h.api.history, ['重复'], '重复内容被记了两次');
});

test('空串不入历史', () => {
  const h = boot();
  h.api._pushInputHistory('');
  h.api._pushInputHistory('x');
  h.api._pushInputHistory('y');
  assert.deepEqual(h.api.history, ['x', 'y']);
});

test('超过上限后丢最老的', () => {
  const h = boot();
  for (let i = 0; i < 150; i++) h.api._pushInputHistory(`第${i}条`);
  assert.equal(h.api.history.length, 100, `上限应是 100，实际 ${h.api.history.length}`);
  assert.equal(h.api.history[0], '第50条', '丢的应该是最老的 50 条');
  assert.equal(h.api.history[99], '第149条', '最新一条必须是最后一条');
});

test('push 会把导航状态复位（发完一条就回到"不在历史里"）', () => {
  const h = boot();
  h.api._pushInputHistory('a');
  h.api._pushInputHistory('b');
  press(h, 'ArrowUp');
  // history 有 2 条，第一次 ↑ 落在最后一条 → idx = 2-1 = 1
  assert.equal(h.api.idx, 1, '应已进历史，且落在最新一条');
  h.api._pushInputHistory('c');
  assert.equal(h.api.idx, -1, 'push 后应复位为 -1');
});

// ============================================================
// 3. ↑ 调出 / ↓ 回退 —— 主路径
// ============================================================

test('↑ 调出最近一条', () => {
  const h = boot();
  h.api._pushInputHistory('第一问');
  h.api._pushInputHistory('第二问');
  const ev = press(h, 'ArrowUp');
  assert.equal(h.ta.value, '第二问', `应调出最近一条，实际 "${h.ta.value}"`);
  assert.ok(ev.defaultPrevented, '应 preventDefault（否则光标会跳走）');
});

test('连按 ↑ 逐条往回', () => {
  const h = boot();
  ['A', 'B', 'C'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'C');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'B');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'A');
});

test('在最早一条按 ↑ 停住，不越界', () => {
  const h = boot();
  ['A', 'B'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'A');
  const ev = press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'A', '不应越界');
  assert.ok(ev.defaultPrevented, '已经在历史里，↑ 应继续 preventDefault');
});

test('↑ 然后 ↓ 能走回去', () => {
  const h = boot();
  ['A', 'B', 'C'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'B');
  press(h, 'ArrowDown');
  assert.equal(h.ta.value, 'C');
});

test('★ 草稿保留：↑ 之前的输入内容，↓ 到底后原样还回', () => {
  const h = boot();
  h.api._pushInputHistory('旧问题1');
  h.api._pushInputHistory('旧问题2');
  h.ta.value = '我正在写一半的草稿';
  h.ta.selectionStart = h.ta.selectionEnd = 9;
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, '旧问题2', '应先调出历史');
  press(h, 'ArrowDown');
  assert.equal(h.ta.value, '我正在写一半的草稿', '↓ 到底应恢复草稿，而不是变空');
});

test('草稿只有一份：中途多次 ↑↓ 不覆盖它', () => {
  const h = boot();
  ['A', 'B', 'C'].forEach((s) => h.api._pushInputHistory(s));
  h.ta.value = '草稿';
  press(h, 'ArrowUp');   // → C，存草稿
  press(h, 'ArrowUp');   // → B
  press(h, 'ArrowDown'); // → C
  press(h, 'ArrowDown'); // → -1，草稿
  assert.equal(h.ta.value, '草稿', '草稿必须还在');
});

test('不在历史里时按 ↓ 什么都不做（交回光标）', () => {
  const h = boot();
  h.api._pushInputHistory('A');
  h.ta.value = '新内容';
  const ev = press(h, 'ArrowDown');
  assert.equal(h.ta.value, '新内容');
  assert.ok(!ev.defaultPrevented, '不在历史里时不该抢 ↓ 的默认行为');
});

test('没有历史时按 ↑ 不抢默认行为', () => {
  const h = boot();
  const ev = press(h, 'ArrowUp');
  assert.ok(!ev.defaultPrevented, '没历史时不该 preventDefault');
});

test('调出历史后光标落在末尾', () => {
  const h = boot();
  h.api._pushInputHistory('一条很长的问题');
  press(h, 'ArrowUp');
  assert.equal(h.ta.selectionStart, h.ta.value.length, '光标应在末尾');
  assert.equal(h.ta.selectionEnd, h.ta.value.length);
});

test('调出历史会派发 input，让输入框高度跟着 resize', () => {
  const h = boot();
  let fired = 0;
  h.ta.addEventListener('input', () => { fired += 1; });
  h.api._pushInputHistory('两行\n历史');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, '两行\n历史', '含换行的历史项也要能调出');
  assert.equal(fired, 1, '应恰好派发一次 input（index.html 的 resize 监听靠它）');
});

// ============================================================
// 4. 坑 1：与斜杠命令补全抢 ↑↓
// ============================================================

test('★ 补全面板打开时 ↑ 不动历史（否则会在 / 列表里一边翻历史一边选技能）', () => {
  const h = boot({ paletteOpen: true });
  h.api._pushInputHistory('历史里的问题');
  h.ta.value = '/';
  const ev = press(h, 'ArrowUp');
  assert.equal(h.ta.value, '/', '补全开着时 ↑ 不该改输入框');
  assert.ok(!ev.defaultPrevented, '补全开着时不该 preventDefault（要留给 papers.js）');
});

test('补全面板关掉后 ↑ 恢复正常', () => {
  const h = boot({ paletteOpen: true });
  h.api._pushInputHistory('历史里的问题');
  h.win.Papers.state.open = false;      // 用户按下 Esc 关掉补全
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, '历史里的问题');
});

test('Papers 命名空间缺失时不炸（防御式降级）', () => {
  const h = boot();
  h.win.Papers = undefined;              // 模拟 papers.js 没加载
  h.api._pushInputHistory('x');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'x', 'Papers 没了也该能翻历史');
});

// ============================================================
// 5. 坑 2：中文输入法组字中
// ============================================================

test('★ IME 组字中（isComposing）不翻历史', () => {
  const h = boot();
  h.api._pushInputHistory('旧问题');
  h.ta.value = '正在拼音';
  const ev = press(h, 'ArrowUp', { isComposing: true });
  assert.equal(h.ta.value, '正在拼音', '组字中不能把正在打的字冲掉');
  assert.ok(!ev.defaultPrevented);
});

test('keyCode 229 也算组字中（Safari/WKWebView 老路径）', () => {
  const h = boot();
  h.api._pushInputHistory('旧问题');
  h.ta.value = '正在拼音';
  const ev = press(h, 'ArrowUp', { keyCode: 229 });
  assert.equal(h.ta.value, '正在拼音');
  assert.ok(!ev.defaultPrevented);
});

// ============================================================
// 6. 坑 3：多行文本光标在中间
// ============================================================

test('★ 多行、光标在第二行时 ↑ 归光标，不动历史', () => {
  const h = boot();
  h.api._pushInputHistory('历史里的问题');
  h.ta.value = '第一行\n第二行';
  h.ta._caretToLine(2);
  const ev = press(h, 'ArrowUp');
  assert.equal(h.ta.value, '第一行\n第二行', '草稿不能被冲掉');
  assert.ok(!ev.defaultPrevented, '光标在中间时不该抢 ↑');
});

test('多行、光标在第一行时 ↑ 翻历史', () => {
  const h = boot();
  h.api._pushInputHistory('历史里的问题');
  h.ta.value = '第一行\n第二行';
  h.ta._caretToLine(1);
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, '历史里的问题');
});

test('多行、光标在末行时 ↓ 翻历史（往回）', () => {
  const h = boot();
  ['A', 'B'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');                 // → B
  h.ta.value += '\n多了一行';
  h.ta._caretToLine(2);                 // 光标在第二行（= 末行）
  press(h, 'ArrowDown');
  assert.equal(h.api.idx, -1, '末行按 ↓ 应退出历史，值变回草稿');
});

test('多行、光标在第一行时 ↓ 归光标（不是末行）', () => {
  const h = boot();
  ['A', 'B'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');                 // → B，idx = 1
  h.ta.value += '\n多了一行';
  h.ta._caretToLine(1);                 // 光标在第一行，非末行
  const ev = press(h, 'ArrowDown');
  // ↓ 被正确拒绝接管 → idx 仍停在 1（没有前进也没有退出历史）
  assert.equal(h.api.idx, 1, '不在末行时 ↓ 不该移动历史游标');
  assert.equal(h.ta.value, 'B\n多了一行', '内容也不能变');
  assert.ok(!ev.defaultPrevented);
});

// ============================================================
// 7. 修饰键
// ============================================================

test('带 Ctrl / Cmd / Alt 的 ↑↓ 不接管（留给系统和快捷键）', () => {
  for (const mod of ['ctrlKey', 'metaKey', 'altKey']) {
    const h = boot();
    h.api._pushInputHistory('历史');
    h.ta.value = '草稿';
    const ev = press(h, 'ArrowUp', { [mod]: true });
    assert.equal(h.ta.value, '草稿', `${mod}+↑ 不该翻历史`);
    assert.ok(!ev.defaultPrevented, `${mod}+↑ 不该 preventDefault`);
  }
});

// ============================================================
// 8. 手工编辑后重置导航
// ============================================================

test('★ 用户手工改过内容后再按 ↑，从最新一条重新开始并用当前内容当新草稿', () => {
  const h = boot();
  ['A', 'B', 'C'].forEach((s) => h.api._pushInputHistory(s));
  press(h, 'ArrowUp');          // → C
  press(h, 'ArrowUp');          // → B
  // 用户在 B 的基础上改了点东西
  h.ta.value = 'B（改过了）';
  h.ta._fire('input', { type: 'input' });   // 模拟浏览器派发 input
  assert.equal(h.api.idx, -1, '手工编辑后应退出历史导航');
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'C', '应从最新一条重新开始');
  press(h, 'ArrowDown');
  assert.equal(h.ta.value, 'B（改过了）', '新草稿应是被改过的那段');
});

test('程序化填值派发的 input 不会把自己踢出历史', () => {
  const h = boot();
  ['A', 'B'].forEach((s) => h.api._pushInputHistory(s));
  // 复现接线那段：input 监听里如果没判 isProgrammaticInput，
  // _onHistoryKey 末尾自己派发的 input 会把 _historyIdx 打回 -1，
  // 于是第二次 ↑ 又从头开始 —— 永远只能翻到最新一条。
  h.ta.addEventListener('input', () => {
    if (h.api.isProgrammaticInput) return;   // 真实代码走 Chat.isProgrammaticInput()
    h.api.resetHistoryNav();
  });
  press(h, 'ArrowUp');
  assert.equal(h.ta.value, 'B');
  press(h, 'ArrowUp');
  assert.equal(h.api.idx, 0, '程序化填值不该重置导航状态');
  assert.equal(h.ta.value, 'A', '第二次 ↑ 必须能真正往回走');
});

// ============================================================
// 9. 会话切换
// ============================================================

test('切会话后历史清空（不能翻到别的会话去）', () => {
  const h = boot();
  h.api._pushInputHistory('上个会话的问题');
  h.api._resetInputHistory(true);
  assert.deepEqual(h.api.history, []);
  const ev = press(h, 'ArrowUp');
  assert.ok(!ev.defaultPrevented, '清空后 ↑ 不该有任何动作');
});
