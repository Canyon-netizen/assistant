#!/usr/bin/env node
// app/frontend/tests/named_section_banner.test.mjs
//
// 被测对象：「按小节名定位到标准结构那一节」在 chat.js 里的那一支横幅
//
// 后端（2026-10-04）新增 `scoped_named_section`：用户问「这篇论文用了什么方法」
// 而正文检索 0 命中时，系统会在**这一篇里**找一个字面叫 Method/Approach 的小节，
// 取那一节的内容，并在 status 上标这个键 + 一句 `reason`。
//
// ⚠⚠ 这个文件要守的是**投递**，不是计算：
//   `reason` 在 `retrieve_sources_detailed` 里算得好好的，
//   而前端少一个 `if` 的话，那句话用户永远看不到 ——
//   状态里明明有东西、界面上什么都不说。
//   那是本项目吃了多次的「验了载荷 ≠ 验了投递」。
//
// ⚠⚠ 判据**先剥注释**再找语句。不剥的话，在注释里写一句
//   `if (payload.scoped_named_section)` 就能让判据变绿，
//   而产品里那个分支根本不存在。这不是假想：本仓的
//   test_paper_scope_qa.py docstring 就记着「grep 会匹配到注释」。
//
// 运行：node app/frontend/tests/named_section_banner.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const RAW = readFileSync(CHAT_JS, 'utf8');

/** 剥掉 // 与 /* *\/ 注释，只留真正在执行的语句。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const CODE = stripComments(RAW);

test('前置自证：剥注释逻辑本身可用', () => {
  // 守卫自己也要有牙齿：拿一条**确定**在注释里的字符串做对照。
  assert.ok(RAW.includes('scoped_named_section') === true,
    '源文件里根本没有 scoped_named_section —— 判据问错了对象');
  assert.ok(stripComments('// scoped_named_section\nlet a = 1;')
    .includes('scoped_named_section') === false,
    '剥注释没生效 —— 判据会拿注释当接线');
});

test('横幅分支真的存在（不是注释）', () => {
  assert.match(CODE, /if\s*\(\s*payload\.scoped_named_section\s*\)/,
    'chat.js 里没有 payload.scoped_named_section 那一支 —— '
    + '后端算好的 reason 用户永远看不到');
});

test('横幅必须显示后端给的 reason', () => {
  // ⚠ 不许前端自己拼「已定位到方法那一节」——
  // 那是把后端口径复制一份，迟早与后端漂移。
  const branch = CODE.slice(CODE.indexOf('payload.scoped_named_section'));
  assert.match(branch.slice(0, 900), /payload\.reason/,
    '横幅没有读 payload.reason —— 前端在自造说法');
});

test('横幅不得进告警色', () => {
  // 库一切正常（这一节就在库里），说成「坏了」是谎报。
  // 与 scoped_overview 同纪律：那里刻意不加 broken。
  const i = CODE.indexOf('if (payload.scoped_named_section)');
  const branch = CODE.slice(i, i + 900);
  assert.ok(branch.includes("className = 'web-search-skip'"),
    '横幅的 className 不是 web-search-skip');
  assert.ok(!/className\s*=\s*'[^']*broken/.test(branch),
    '横幅进了 local-status-broken 告警色 —— 库里一切正常，不该说成故障');
});

test('必须给出退回去的出路', () => {
  // 系统替用户做了一个定位判断。不给「不想看这一节」的出口，
  // 用户就只能靠猜「✕ 取消小节」指的是哪一层。
  const i = CODE.indexOf('if (payload.scoped_named_section)');
  const branch = CODE.slice(i, i + 900);
  assert.match(branch, /payload\.hint/,
    '横幅没有渲染 hint —— 用户看不到怎么换一种问法');
});

test('这一支不得挂在告警色那一支的 else 上', () => {
  // 逻辑上：它和 scoped_overview 互斥，顺序无关。
  // 但如果有人把新键写进 `if (payload.diffuse)` 的 else，
  // 它就变成「有弥散命中时才说」——实测里 diffuse 常常不触发，
  // 于是那句话大部分时候不出现，而状态里一直有。
  const i = CODE.indexOf('if (payload.scoped_named_section)');
  const before = CODE.slice(Math.max(0, i - 200), i);
  assert.ok(!/else\s*\{\s*$/.test(before.replace(/\s+$/, '')),
    '新分支挂在一个 else 里 —— 多数情况下不会触发');
});
