#!/usr/bin/env node
/**
 * app/frontend/tests/web_search_warning_attached.test.mjs
 *
 * 被测对象：`app/frontend/js/chat.js` 的 `renderWebSearchWarning(payload)`
 *           —— 联网搜索失败时，那个提示**真的进 DOM 了吗**？
 *
 * ## 缺陷（2026-10-04 实测）
 *
 * 这个函数建了 `box`、设了 `innerHTML`（含失败原因与修复指引），
 * 然后**直接结束，从来没进过 DOM**。
 * 对照同族的两个函数：
 *   · `renderWebSearchBlock`   :1644 → `host.insertBefore(box, host.firstChild)`
 *   · `renderWebSearchSkipped` :1412 → `host.appendChild(box)`
 *
 * ⇒ **联网搜索失败在界面上一个字都不显示**：用户不知道搜失败了，
 *   也不知道缺哪个 Key，答案却照常生成。
 *   检索腿掉了而界面一片正常 —— 本项目反复治的那族失效。
 *
 * ## 为什么既有判据没抓到
 *
 * `web_search_started.test.mjs:73` 的负控是：
 *     assert.ok(branchOf('web_search_warning').length > 0);
 * 它断的是**分发分支存在**，而那个分支确实调了这个函数。
 * ⇒ **断的是投递，判据查的是分发。** 两者隔着一个 `host.appendChild`。
 *
 * 本文件补的是**真执行**：切出真函数、喂真载荷、断言 `host` 里真有东西。
 *
 * 装置沿用同目录 `web_search_skip.test.mjs` 的 `cutFn` + 自由变量注入
 * （`chat.js` 的模块级变量必须作形参注入，否则 ReferenceError，
 *  表现为「所有用例一起红」——那是装置失配，长得像产品坏了）。
 *
 * 运行：node app/frontend/tests/web_search_warning_attached.test.mjs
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

const WARN_FN = cutFn('function renderWebSearchWarning');

function setup() {
  const make = new Function(
    'escapeHtml', 'document', 'currentAiMsg', 'return ' + WARN_FN);
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  // host 同时记 appendChild 与 insertBefore ——
  // ⚠ 只实现 appendChild 的话，若产品用的是 insertBefore，判据会误报
  //   「没挂上去」。**装置要覆盖产品实际用的那一个**，也要能报出「用了别的」。
  const host = {
    firstChild: { tag: 'FIRST' },
    insertedBefore: [],
    appended: [],
    appendChild(c) { this.appended.push(c); return c; },
    insertBefore(c, ref) { this.insertedBefore.push({ node: c, ref }); return c; },
    get attached() { return this.appended.length + this.insertedBefore.length; },
    get first() {
      return this.appended[0] || (this.insertedBefore[0] && this.insertedBefore[0].node) || null;
    },
  };

  const box = { innerHTML: '', className: '' };
  const documentStub = { createElement: () => box };
  const fn = make(escaped, documentStub, host);
  return { fn, host, box, documentStub };
}

const PAYLOAD = {
  error: 'arXiv 超时（8s）',
  hint: '请检查网络或改用关键词检索',
};

// ══ ★ 主判据：提示必须真的挂进气泡 ══

test('★ 联网搜索失败的提示必须真的进 DOM', () => {
  const { fn, host } = setup();
  fn(PAYLOAD);
  assert.ok(host.attached > 0,
    '提示建好了、内��容也设好了，却**从来没进过 DOM** —— '
    + '联网搜索失败在界面上一个字都不显示');
});

test('★ 进 DOM 的是这个盒子，且挂在气泡顶部', () => {
  const { fn, host, box } = setup();
  fn(PAYLOAD);
  assert.equal(host.first, box, '挂上去的不是新建的那个盒子');
  // 位置对齐同族 renderWebSearchBlock（`insertBefore(..., firstChild)`）：
  // 搜索相关内容一律在顶部，模型正文随后到达时排在它下面。
  //
  // ⚠ 这一条**必须是硬断言**。第一版我写成
  //   `if (host.insertedBefore.length) { ... }`
  //   于是变异「insertBefore 换成 appendChild」整条全绿 ——
  //   而用例名叫「挂在气泡顶部」。**测试名不副实比没有测试更糟**：
  //   它宣称守住了位置，实际谁都能过。
  assert.equal(host.appended.length, 0,
    '挂到了气泡**末尾** —— 那样模型正文会排在提示上方，'
    + '而用户读的第一眼应该是「这次搜索没成功」');
  assert.equal(host.insertedBefore.length, 1, '没有插到气泡顶部');
  assert.equal(host.insertedBefore[0].ref, host.firstChild,
    '插入位置不是 firstChild');
  assert.equal(host.insertedBefore[0].node, box, '插上去的不是新建的那个盒子');
});

test('★ 失败原因与修复指引都要显示（只说「失败了」等于让用户自己猜）', () => {
  const { fn, host } = setup();
  fn(PAYLOAD);
  const html = host.first.innerHTML;
  assert.match(html, /联网搜索未成功/, html);
  assert.match(html, /arXiv 超时/, `真实失败原因没显示：${html}`);
  assert.match(html, /检查网络|改用关键词检索/, `修复指引没显示：${html}`);
});

test('★ 提示块要带 warn 样式（与搜索结果块区分得开）', () => {
  const { fn, host, box } = setup();
  fn(PAYLOAD);
  assert.match(box.className, /warn/, `className = "${box.className}"`);
});

// ══ 负控 ══

test('负控·没有当前助手气泡时不画（不往空气里插节点）', () => {
  const make = new Function(
    'escapeHtml', 'document', 'currentAiMsg',
    'return ' + WARN_FN);
  const escaped = s => String(s);
  let created = 0;
  const doc = { createElement: () => { created += 1; return { innerHTML: '', className: '' }; } };
  const host = { appendChild() { throw new Error('不该挂到空 host'); },
                 insertBefore() { throw new Error('不该挂到空 host'); } };
  make(escaped, doc, null, host);
  assert.equal(created, 0, 'currentAiMsg 为 null 时仍然建了元素');
});

test('负控·hint 缺失时不该编一个修复指引出来', () => {
  const { fn, host } = setup();
  fn({ error: '炸了' });
  const html = host.first.innerHTML;
  assert.match(html, /炸了/);
  assert.doesNotMatch(html, /web-search-hint/,
    '后端没给 hint，界面自己编了一个 —— 那是替系统编动作');
});

test('负控·error 缺失时也要画出来（不能因为没消息就整个不显示）', () => {
  const { fn, host } = setup();
  fn({});
  assert.ok(host.attached > 0, '载荷是空对象就整个不画 —— 失败会静默');
  assert.match(host.first.innerHTML, /未知原因/, '没给 error 时应有兜底文案');
});

test('负控·导出面必须含本函数（判据不许退回源码正则）', () => {
  // 切出来的函数能真跑，但**导出**才是「判据碰得到它」的前提。
  // 本函数原先没被导出，`web_search_started.test.mjs` 只能查分发分支。
  //
  // ⚠ chat.js 的导出面是 `const Chat = (() => { … return { … }; })()`
  //   （不是 `window.X = {…}`）—— 我第一版按后者写正则，匹配不到任何东西，
  //   报的是「找不到导出对象」而不是「没导出」。装置失配长得像产品坏了。
  const ri = SRC.indexOf('\n  return {');
  assert.ok(ri > 0, '找不到 Chat IIFE 的 return 导出面');
  const tail = SRC.slice(ri);
  assert.match(tail, /^\s*renderWebSearchWarning\s*[,\n}]/m,
    'renderWebSearchWarning 没被导出 —— 判据只能退回源码正则那种守不住的形态');
});
