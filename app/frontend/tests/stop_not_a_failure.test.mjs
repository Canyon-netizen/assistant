#!/usr/bin/env node
/**
 * app/frontend/tests/stop_not_a_failure.test.mjs
 *
 * 被测对象：`app/frontend/js/chat.js` 的「用户主动停止」这条路径
 *           —— 点 ■ 停止之后，界面说的是「已停止」还是「请求失败」？
 *
 * ## 缺陷（2026-10-04 实测）
 *
 * `stopMessage()` 调 `abortController.abort()`，`fetch` 随后带
 * `DOMException{name:'AbortError'}` 拒绝，而 `sendMessage` 的 catch
 * **不区分它**：
 *
 *   ① `contentEl.innerHTML = '⚠ 请求失败: …'` —— **整个覆写**
 *      ⇒ 已经流出来的那半截答案**被删掉**。用户已经拿到手的东西，
 *        界面替他收了回去。**这是丢数据，不是难看。**
 *   ② 弹红色 toast「✕ 发送失败」—— 下一步提示指向「重试」
 *   ③ 而 `stopMessage` 刚在同一条气泡上写了「⏹ 已停止 · HH:MM」
 *
 * ⇒ 同一屏两个互相矛盾的结论。
 * ⇒ **零故障即可触发**：流式输出中点一下 ■ 就必现。
 *
 * ## 为什么这类断言必须真执行
 *
 * 「catch 里有没有判 AbortError」用源码正则是**守不住**的：
 * 删掉整个 else 分支、或者把 `isUserAbort(e)` 换成 `true`，
 * 邻近的字符串匹配照样通过。⇒ 这里**切出真 catch 块**执行。
 *
 * 装置沿用同目录 `web_search_warning_attached.test.mjs` 的
 * `cutFn` + 自由变量注入（chat.js 的模块级变量必须作形参注入，
 *  否则 ReferenceError —— 那表现为「所有用例一起红」，是装置失配）。
 *
 * 运行：node app/frontend/tests/stop_not_a_failure.test.mjs
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `找不到 ${sig}`);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, `${sig} 括号不配平`);
  return SRC.slice(start, end);
}

const ABORT_FN = cutFn('function isUserAbort');
const TEXT_FN = cutFn('function abortedText');

// ═════════════ 纯判定 ═════════════

test('★ 浏览器 fetch 的 AbortError 必须被认成「用户主动停止」', () => {
  const isUserAbort = new Function(ABORT_FN + '\nreturn isUserAbort;')();
  assert.equal(isUserAbort({ name: 'AbortError' }), true);
  // Node 与部分环境用 DOMException
  assert.equal(isUserAbort(new DOMException('The user aborted a request.', 'AbortError')), true);
  // 老常量的写法
  assert.equal(isUserAbort({ code: 20 }), true);
});

test('★ 真故障绝不能被判成「用户主动停止」', () => {
  const isUserAbort = new Function(ABORT_FN + '\nreturn isUserAbort;')();
  for (const [label, e] of [
    ['TypeError', new TypeError('Failed to fetch')],
    ['网络错误', new TypeError('Load failed')],
    ['代理层 ECONNABORTED 文本', { message: 'socket hang up: ECONNABORTED' }],
    ['含 abort 字样的普通错误', { message: 'connection aborted by peer' }],
    ['空', null],
    ['字符串', 'AbortError'],
  ]) {
    assert.equal(isUserAbort(e), false,
      `${label} 被判成「用户主动停止」了 —— 那等于把故障藏起来`);
  }
});

test('★ 判据不许靠 message 子串（那句里有 abort 的网络错误必须判红）', () => {
  const isUserAbort = new Function(ABORT_FN + '\nreturn isUserAbort;')();
  assert.equal(isUserAbort({ message: 'The operation was aborted' }),
    false,
    '只认 message 里的 abort ⇒ 网络错误会被伪装成「用户取消」');
});

test('★ 已停止的文案只有一个来源，且不是红字口径', () => {
  const abortedText = new Function(TEXT_FN + '\nreturn abortedText;')();
  assert.equal(abortedText(), '⏹ 已停止');
  assert.doesNotMatch(abortedText(), /失败|错误|error/i,
    '「已停止」文案里带着「失败」字样 —— 两个含义混在一个串里');
});

// ═════════════ ★ 真正的那条：catch 不许删掉已流出的正文 ═════════════
//
// 上面四条守住「判定」与「文案」；这一条守住**后果** ——
// 只判对了但照样覆写正文，那仍然是丢数据。

/** 从 sendMessage 里切出 catch 块，装成可调用的函数。 */
function runCatch(err) {
  // catch 块以 `} catch (e) {` 开头、到对应的 `} finally {` 结束
  const i = SRC.indexOf('} catch (e) {', SRC.indexOf('async function sendMessage'));
  assert.ok(i > 0, '找不到 sendMessage 的 catch 块');
  const j = SRC.indexOf('} finally {', i);
  assert.ok(j > i, '找不到 catch 块的 finally 边界');
  // ⚠ 切到 `} finally {` 之前停手 ⇒ 切出来的是 `{ ...` —— **缺收尾的 `}`**。
  //   第一版直接当函数体用，报的是 "Unexpected token ')'"，
  //   症状完全不像「少了一个括号」，像是装置坏了。
  const body = SRC.slice(i + '} catch (e) '.length, j) + '}';
  // 包成函数体；`e` 是参数
  const make = new Function(
    'e', 'isUserAbort', 'currentAiMsg', 'escapeHtml', 'toast', 'console', 'fullText', 'md',
    body);
  // currentAiMsg 的替身：要能记下 .message-content 被覆写成什么
  const contentEl = { innerHTML: '这是模型已经流出来的半截答案…' };
  const aiMsg = {
    innerHTML: '',
    classList: { _c: new Set(['thinking']), remove(c) { this._c.delete(c); },
                 add(c) { this._c.add(c); }, contains(c) { return this._c.has(c); } },
    querySelector(sel) { return sel === '.message-content' ? contentEl : null; },
  };
  const toasts = [];
  const esc = s => String(s == null ? '' : s);
  make(err, ABORT, aiMsg, esc,
    (msg, kind) => toasts.push({ msg, kind }), console, '', esc);
  return { contentEl, aiMsg, toasts };
}

const ABORT = new Function(ABORT_FN + '\nreturn isUserAbort;')();

test('★ 停止之后已经流出的正文**一个字都不能少**', () => {
  const { contentEl } = runCatch({ name: 'AbortError' });
  assert.equal(contentEl.innerHTML, '这是模型已经流出来的半截答案…',
    '正文被覆写了 —— 用户已经拿到手的内容被界面替他收了回去，这是**丢数据**');
});

test('★ 停止之后不许弹「发送失败」', () => {
  const { toasts } = runCatch({ name: 'AbortError' });
  const bad = toasts.filter((t) => t.kind === 'error' || /失败/.test(t.msg));
  assert.equal(bad.length, 0,
    `用户主动停止却弹了错误提示：${JSON.stringify(bad)} —— 下一步提示会指向「重试」`);
});

test('★ 停止之后要停掉 thinking 光标（内容停在那儿，不该还在转）', () => {
  const { aiMsg } = runCatch({ name: 'AbortError' });
  assert.equal(aiMsg.classList.contains('thinking'), false,
    'thinking 类没去掉 —— 正文已经停了却还在闪');
});

// ═════════════ 负控：真故障那一条必须**原样保留** ═════════════

test('负控·真故障仍要覆写正文并弹红色错误（别把一起改没了）', () => {
  const { contentEl, toasts } = runCatch(new TypeError('Failed to fetch'));
  assert.match(contentEl.innerHTML, /请求失败/,
    '真故障不再显示 —— 那是把故障藏起来');
  assert.equal(toasts.length, 1, '真故障没有 toast');
  assert.equal(toasts[0].kind, 'error');
  assert.match(toasts[0].msg, /发送失败/);
});

test('负控·真故障的正文里必须带上真实原因', () => {
  const { contentEl } = runCatch(new TypeError('Failed to fetch'));
  assert.match(contentEl.innerHTML, /Failed to fetch/,
    '只说「请求失败」不说原因 —— 用户没法判断该不该重试');
});

test('负控·真故障也要停掉 thinking 光标', () => {
  const { aiMsg } = runCatch(new TypeError('boom'));
  assert.equal(aiMsg.classList.contains('thinking'), false);
});

test('负控·两个函数必须导出（判据不许退回源码正则）', () => {
  const ri = SRC.indexOf('\n  return {');
  assert.ok(ri > 0, '找不到 Chat IIFE 的导出面');
  const face = SRC.slice(ri);
  // ⚠ 不要求行首 —— 我写成 `isUserAbort, abortedText,` **同一行**，
  //   `^\s*x` 匹配不到。判据不该因为排版而红。
  assert.match(face, /\bisUserAbort\b/, 'isUserAbort 没导出');
  assert.match(face, /\babortedText\b/, 'abortedText 没导出');
  // 文案单一来源
  assert.doesNotMatch(SRC, /'⏹ 已停止 · '/,
    "还有别处硬写「⏹ 已停止 · 」—— 同一个字符串两个来源，改一处忘一处");
});
