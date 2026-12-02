#!/usr/bin/env node
/**
 * app/frontend/tests/chat_sec_chips.test.mjs
 *
 * 被测对象：`chat.js` 的 `appendSectionChips` ——
 *           降级时那份小节清单**是不是真的可点**，以及点了之后
 *           设作用域时**带的标题对不对**。
 *
 * ## 为什么必须执行，不能只读源码
 *
 * 这个改动**第一版有个真 bug 而源码读起来完全正常**：
 * 挂完 chip 之后写了 `box.innerHTML += '尾巴'`，
 * 而 `+=` 是「读出整段 innerHTML 再重新赋值」——
 * 它会把 `appendChild` 刚挂上去的 chip **全部冲掉**。
 * 尾巴照样显示、代码一眼看不出问题，**只有真去点一下才会发现 chip 不见了**。
 *
 * ⇒ 判据必须：造一个**真的记录子节点的假 DOM**，
 *   真调用，看挂上去几个、有没有 click 监听、点了传出什么参数。
 *   只匹配源码文本的判据对上面这个 bug **完全无感**。
 *
 * ## 装置自证：假 DOM 必须真的能观测「appendChild 之后被冲掉」
 *
 * 假 DOM 的 `innerHTML` setter **每次都清空子节点数组**——
 * 这正是浏览器 `innerHTML =` 的语义。
 * ⇒ 假 DOM 若没实现这一点，本判据就**测不出上面那个 bug**，
 *   装置就成了摆设。所以这里有一条专门的用例钉住它。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');
const HTML = readFileSync(join(HERE, '..', 'index.html'), 'utf8');
const CSS = readFileSync(join(HERE, '..', 'css', 'chat-blocks.css'), 'utf8');

const SIG = 'function appendSectionChips';

/**
 * ⚠⚠ 朴素的「逐字符数花括号」会被**注释里的花括号**带偏：
 *   本函数的 JSDoc 写着 `@param {HTMLElement} box`，
 *   而函数体里也真有模板串 `` `…${name}…` ``。
 * ⇒ 这里先写一个**跳过注释与字符串字面量**的扫描器，
 *   返回函数的完整源码（原样，不删注释 —— 删了反而看不出
 *   「注释在说谎」这类问题）。
 */
function scanFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `chat.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start);
  assert.ok(i > 0, `${sig} 后面没有 {`);
  const bodyStart = i;
  let depth = 0, state = 'code', quote = '';
  for (; i < SRC.length; i++) {
    const c = SRC[i], n = SRC[i + 1];
    if (state === 'line') { if (c === '\n') state = 'code'; continue; }
    if (state === 'block') { if (c === '*' && n === '/') { state = 'code'; i++; } continue; }
    if (state === 'str') {
      if (c === '\\') { i++; continue; }
      if (c === quote) state = 'code';
      continue;
    }
    // code
    if (c === '/' && n === '/') { state = 'line'; i++; continue; }
    if (c === '/' && n === '*') { state = 'block'; i++; continue; }
    if (c === '"' || c === "'" || c === '`') { state = 'str'; quote = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return SRC.slice(start, i + 1); }
  }
  throw new Error(`${sig} 的花括号没配平（起点 ${bodyStart}）`);
}

function compile(sig) {
  const body = scanFn(sig);
  try {
    // 依赖：`document`（造元素）。刻意**不**依赖 `setPaperScope`，
    // 因为测试一律显式传第 5 个参数（spy），默认值那条分支另有一条用例覆盖。
    return new Function('document', 'setPaperScope', 'return ' + body);
  } catch (e) {
    throw new Error(`切出的 ${sig} 语法不合法：${e.message}\n` + body.slice(0, 300));
  }
}

// ── 假 DOM ─────────────────────────────────────────────────────
/**
 * 关键语义：`innerHTML` 的 setter **清空子节点**。
 * 浏览器就是这么做的，而本判据的**主要目标**就是抓
 * 「appendChild 之后又 `innerHTML +=`」这一类 bug ——
 * 假 DOM 若不做这件事，判据就抓不到它。
 */
function mkEl(tag) {
  const el = {
    tagName: String(tag || 'div').toUpperCase(),
    children: [],
    attrs: {},
    className: '',
    _text: '',
    listeners: {},
    appendChild(c) { this.children.push(c); return c; },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); },
    click() { (this.listeners.click || []).forEach((f) => f({ target: this })); },
    get textContent() { return this._text; },
    set textContent(v) { this._text = String(v); },
    get innerHTML() { return this._html || ''; },
    set innerHTML(v) { this._html = String(v); this.children.length = 0; },
  };
  return el;
}

const document = {
  createElement: (t) => mkEl(t),
  // ⚠ 被测函数用 `document.getElementById('input')` 找输入框
  // （点完 chip 把焦点送进去）。假 DOM **必须**提供它，
  // 否则那条「焦点送进去了」的行为在夹具里根本无法观测 ——
  // 判据会安静地退化成「没验」。
  getElementById: (id) => (id === 'input' ? composer : null),
};

/** 假输入框：只记 `focus()` 被调了几次、焦点落在它身上没有。 */
const composer = (() => {
  const c = mkEl('textarea');
  c.focusCount = 0;
  c.focused = false;
  c.focus = () => { c.focusCount++; c.focused = true; };
  return c;
})();

function resetComposer() { composer.focusCount = 0; composer.focused = false; }

function run(secs, more, payload) {
  const box = mkEl('div');
  const calls = [];
  resetComposer();
  const fn = compile(SIG)(document, () => {});
  const n = fn(box, secs, more, payload, (...a) => calls.push(a));
  return { box, calls, n, composer };
}

const P = { scoped_paper: 'PID-1', scoped_paper_title: 'Attention Is All You Need' };

test('装置自证：假 DOM 的 innerHTML 会清空子节点（否则本判据抓不到目标 bug）', () => {
  const box = mkEl('div');
  box.appendChild(mkEl('span'));
  assert.equal(box.children.length, 1);
  box.innerHTML += '尾巴';
  assert.equal(box.children.length, 0,
    '假 DOM 没实现 innerHTML 的清空语义 ⇒ 判据对「appendChild 被冲掉」完全无感');
});

test('每个小节都挂成一个 chip，且数量与输入一致', () => {
  const { box, n } = run(['3 Method', '4 Experiments', '5 Conclusion'], '', P);
  const chips = box.children.filter((c) => c.className === 'sec-chip');
  assert.equal(n, 3, `返回值说挂了 ${n} 个`);
  assert.equal(chips.length, 3, `实际挂上 ${chips.length} 个 chip`);
  assert.deepEqual(chips.map((c) => c.textContent),
    ['3 Method', '4 Experiments', '5 Conclusion']);
});

test('chip 挂了 click 监听，点了真的会调设作用域', () => {
  const { box, calls } = run(['3 Method'], '', P);
  const chip = box.children.find((c) => c.className === 'sec-chip');
  assert.ok(chip, '没有 chip');
  assert.equal((chip.listeners.click || []).length, 1, 'chip 上没有 click 监听');
  chip.click();
  assert.equal(calls.length, 1, '点了 chip 但没调设作用域');
  assert.deepEqual(calls[0], ['PID-1', 'Attention Is All You Need', '3 Method']);
});

test('⚠ 核心守卫：挂完 chip 之后不许再 innerHTML += （那个 += 会把 chip 全冲掉）', () => {
  // 这条直接重现第一版那个 bug：被测函数若无条件在末尾做
  // `box.innerHTML = ...`，chip 会被清空而尾巴还在。
  const { box } = run(['3 Method', '5 Conclusion'], '', P);
  const chips = box.children.filter((c) => c.className === 'sec-chip');
  assert.equal(chips.length, 2,
    `挂完只剩 ${chips.length} 个 chip —— 源码末尾很可能有 innerHTML 赋值把它冲掉了`);
  const tail = box.children[box.children.length - 1];
  assert.match(String(tail.textContent || ''), /收窄到那一节/,
    '没有尾巴说明「怎么用」的说明丢了');
});

test('尾巴说清了怎么退回（收窄不是单行道）', () => {
  const { box } = run(['3 Method'], '', P);
  const tail = box.children[box.children.length - 1];
  assert.match(String(tail.textContent || ''), /取消小节/,
    `尾巴没告诉用户怎么退回：${tail && tail.textContent}`);
});

test('小节名逐字来自库里所以走 textContent，不能拼进 innerHTML', () => {
  const evil = ['<img src=x onerror=alert(1)>'];
  const { box } = run(evil, '', P);
  const chip = box.children.find((c) => c.className === 'sec-chip');
  assert.equal(chip.textContent, evil[0], 'chip 文字被改写了');
  assert.equal(box.innerHTML, '',
    'innerHTML 被写了 —— 小节名拼进去就是一个存储型 XSS 入口');
});

test('作用域条要显示标题：scoped_paper_title 缺失时退回 id，但不许是空', () => {
  // ⚠ 只调**一次** run：判据第一版调了两次，而两次的 `calls` 是
  //   两个**不同**的数组 —— 第二次点的记录落进了没人读的数组，
  //   症状是「点了却报 calls.length == 0」，看着像被测物坏了。
  const { box, calls } = run(['3 Method'], '', { scoped_paper: 'PID-9' });
  assert.equal(calls.length, 0, '还没点就已经调过设作用域了');
  box.children.find((c) => c.className === 'sec-chip').click();
  assert.equal(calls.length, 1, '点了 chip 但没调设作用域');
  assert.equal(calls[0][0], 'PID-9', '论文 id 传错了');
  assert.equal(calls[0][1], 'PID-9', '没有标题就退回 id，但必须显示点什么');
  assert.ok(String(calls[0][1]).length > 0, '标题是空的 ⇒ 作用域条会形同虚设');
});

test('点完 chip 焦点必须落在输入框上（下一件事就是打字，不该让他再找一次）', () => {
  const { box, composer } = run(['3 Method', '4 Experiments'], '', P);
  const chip = box.children.find((c) => c.className === 'sec-chip');
  assert.equal(composer.focusCount, 0, '还没点就已经抢了焦点');
  chip.click();
  assert.equal(composer.focusCount, 1,
    '点完 chip 焦点没进输入框 ⇒ 用户还得自己再点一次输入框才能打字');
  assert.ok(composer.focused, 'composer.focused 没置位');
});

test('设作用域本身不抢焦点（另外两个调用方的用户不一定要打字）', () => {
  // 负控：`setPaperScope` 是纯状态 setter，焦点该去哪是各调用点的决定。
  // 若哪天有人把聚焦挪进 setPaperScope，这条会红 ——
  // 而那时受害的是「按小节浏览」与「论文库里点开一篇」两条路。
  const src = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');
  const at = src.indexOf('function setPaperScope');
  assert.ok(at > 0, '找不到 setPaperScope');
  const body = src.slice(at, src.indexOf('\n  }', at));
  assert.ok(!/\.focus\(/.test(body),
    'setPaperScope 里出现了 focus() ⇒ 焦点被被调方替调用方定了');
});

test('没列出全部时尾巴说清还差几个', () => {
  const { box } = run(['3 Method'], '（还有 7 个没列出）', P);
  const tail = box.children[box.children.length - 1];
  assert.match(String(tail.textContent || ''), /还有 7 个没列出/);
});

test('CSS 里有 .sec-chip 且键盘可达（focus-visible）', () => {
  assert.match(CSS, /\.sec-chip\s*\{/,
    'index.html 里没有 .sec-chip 样式 ⇒ chip 会渲染成一个裸按钮');
  // ⚠⚠ 这里**必须**要求选择器后面紧跟 `{`，不能只匹配 `.sec-chip:focus-visible`。
  //   变异台 M6 把它改成 `.sec-chip:focus-visible-disabled {` ——
  //   而那是原串的**前缀子串**，于是断言照样通过、变异**没被抓住**。
  //   ⇒ 判据问的是「这条规则存不存在」，不是「这几个字符出现过没有」。
  //     前者是「子串在」，后者是「规则在」，两者不能混。
  assert.match(CSS, /\.sec-chip:focus-visible\s*\{/,
    '没有 .sec-chip:focus-visible 规则 ⇒ 键盘用户看得见 chip 但用不了'
    + '（Tab 到得了、看不出焦点在哪）');
});

test('后端给了 scoped_paper_title（否则前端只能拿 id 顶着当标题）', () => {
  const py = readFileSync(join(HERE, '..', '..', 'backend', 'chat.py'), 'utf8');
  assert.match(py, /status\["scoped_paper_title"\]/,
    'chat.py 里没有 scoped_paper_title ⇒ 前端取不到标题');
});
