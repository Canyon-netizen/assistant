#!/usr/bin/env node
// app/frontend/tests/papers_vector_badge.test.mjs
//
// 被测对象：**卡片上「还缺向量」那一档**（界面四件事第 ① 件的最后一档）。
//
// ## 这条判据为什么存在
// ⚠ 卡片一直标着「有全文 / 仅片段 / 仅卡片」（`fulltextBadge`），
// ⚠ 而**「这篇还缺向量」这一档是空的** ⇒ 用户看不出哪篇召不回。
//
// ⚖ 为什么值得标（2026-10-20 真库 6.10 GB 实测，全库逐篇量出来的）：
//     ok（块块有向量）      8,366 篇  44.1%
//     partial（部分块缺）  10,267 篇  54.2%
//     none（一条向量都没有）  326 篇   1.7%
//     ⇒ **10,593 / 18,959 篇（55.9%）有一块以上的正文召不回**
//     ⇒ 块级：1,091,452 块里 129,253 块没有向量（11.8%）
// ⚖ 而这四件事以前**只有跑脚本的人知道** ⇒ 卡片看起来一切正常。
//
// ## 三条不许（前端侧）
// 1. ⛔ **老后端没给 `vector` 字段时不许显示徽章** ——
//    「字段缺失」≠「有向量」⇒ 显示一个「有向量」就是编了一个结论。
// 2. ⛔ **「量不到」不许渲染成「有向量」，也不许渲染成 0**。
// 3. ⚖ **状态与口径都是后端给的**（`state` / `what`）⇒ 前端不自己数块。
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑（这是刻意的约束）
// 本机沙箱里**没有 node** ⇒ 断言**只有这一份**，node 与 JXA 共用：
//   · node：`node app/frontend/tests/papers_vector_badge.test.mjs`（CI 走这条）
//   · JXA：`.runtime/jxa_papers_vector_badge.js`（装置，不含断言）
// ⛔ 不许用 `import.meta` / `export` / 顶层 `await`；import 必须是**单行**。
//
// ## 夹具是**从真后端抓的**（`.runtime/capture_vector_list.py` 走真路由 + 真库）
// ⚠ 手写夹具会把「后端字段名 ↔ 前端读法」那道缝重新缝上。

import { readFileSync } from 'node:fs';
import { loadPapersExports } from './_load_papers.mjs';

const FIXTURE_DIR = (typeof process !== 'undefined' && process && process.env && process.env.FIXTURE_DIR)
  ? String(process.env.FIXTURE_DIR)
  : 'app/frontend/tests/fixtures';

const P = loadPapersExports();

let passed = 0;
const failures = [];

function ok(name, cond, extra) {
  if (cond) {
    passed += 1;
    console.log('  ✅ ' + name);
    return true;
  }
  const line = name + (extra ? ('　→ ' + extra) : '');
  failures.push(line);
  console.log('  ⛔ ' + line);
  return false;
}

function loadFixture(name) {
  return JSON.parse(readFileSync(FIXTURE_DIR + '/' + name, 'utf8'));
}

/** 去掉标签，便于断言纯文本。 */
function plain(html) {
  return String(html).replace(/<[^>]*>/g, ' ').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
}

const REAL = loadFixture('papers_list_vector_real.json').body;
const REAL_PAPERS = REAL.papers || [];

// ══════════════════════════════════════════════════════════════
// 一、真后端那一份：字段形状与说法
// ══════════════════════════════════════════════════════════════
console.log('=== 一、真后端响应（真库一页 20 篇）===');
ok('真响应里有论文', REAL_PAPERS.length > 0, '篇数=' + REAL_PAPERS.length);
ok('每篇都带 vector 字段', REAL_PAPERS.every(function (p) {
  return p.vector && typeof p.vector === 'object' && p.vector.state;
}), '第一篇=' + JSON.stringify((REAL_PAPERS[0] || {}).vector));

const p0 = REAL_PAPERS[0] || {};
const v0 = p0.vector || {};
ok('vector 带状态与口径（前端不自己编）',
  !!v0.state && !!v0.what, JSON.stringify(v0));
ok('vector 带三个数（块 / 有向量 / 缺）',
  typeof v0.chunks === 'number' && typeof v0.vectors === 'number'
  && typeof v0.missing === 'number', JSON.stringify(v0));
ok('三个数自洽（缺 = 块 − 有向量）',
  v0.missing === (v0.chunks - v0.vectors), JSON.stringify(v0));

// 真实夹具里这一页的状态（全缺向量）
const realStates = {};
REAL_PAPERS.forEach(function (p) {
  const s = String((p.vector || {}).state || '');
  realStates[s] = (realStates[s] || 0) + 1;
});
console.log('  ℹ 这一页的状态分布：' + JSON.stringify(realStates));
ok('真响应里出现的状态前端都认得',
  Object.keys(realStates).every(function (s) { return !!P.vectorBadgeText({ state: s }); }),
  'states=' + Object.keys(realStates).join('/'));

// ══════════════════════════════════════════════════════════════
// 二、五态各自的说法
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 二、五态 ===');
const cases = [
  ['ok', '有向量'],
  ['partial', '部分缺向量'],
  ['none', '缺向量'],
  ['empty', '无正文块'],
  ['missing', '量不到'],
];
cases.forEach(function (c) {
  const text = P.vectorBadgeText({ state: c[0], chunks: 10, vectors: 5, missing: 5, what: 'x' });
  ok('state=' + c[0] + ' ⇒ 说「' + c[1] + '」',
    text.indexOf(c[1]) !== -1 && text.length > 0, 'text=' + text);
});
ok('「量不到」不许说成「有向量」',
  P.vectorBadgeText({ state: 'missing' }).indexOf('有向量') === -1,
  P.vectorBadgeText({ state: 'missing' }));
ok('「量不到」不许说成 0',
  P.vectorBadgeText({ state: 'missing' }).indexOf('0') === -1,
  P.vectorBadgeText({ state: 'missing' }));

// ══════════════════════════════════════════════════════════════
// 三、老后端（没有 vector 字段）⇒ **不显示徽章**
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 三、字段缺失 ⇒ 不许显示徽章 ===');
ok('没有 vector 字段 ⇒ 文案为空',
  P.vectorBadgeText(undefined) === '' && P.vectorBadgeText(null) === '');
ok('没有 vector 字段 ⇒ 不输出任何 HTML',
  P.vectorBadgeHtml({ id: 'x' }) === '', P.vectorBadgeHtml({ id: 'x' }));
ok('vector 不是对象 ⇒ 不输出任何 HTML',
  P.vectorBadgeHtml({ vector: 'nope' }) === '', P.vectorBadgeHtml({ vector: 'nope' }));
ok('vector 为空对象 ⇒ 不输出任何 HTML（状态都没有）',
  P.vectorBadgeHtml({ vector: {} }) === '', P.vectorBadgeHtml({ vector: {} }));

// ══════════════════════════════════════════════════════════════
// 四、警示 vs 安静
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 四、警示档 ===');
ok('ok ⇒ 安静徽章（不带 papers-badge-warn）',
  P.vectorBadgeHtml({ vector: { state: 'ok', what: 'x' } }).indexOf('papers-badge-warn') === -1,
  P.vectorBadgeHtml({ vector: { state: 'ok', what: 'x' } }));
['partial', 'none', 'missing'].forEach(function (s) {
  ok(s + ' ⇒ 警示徽章（带 papers-badge-warn）',
    P.vectorBadgeHtml({ vector: { state: s, what: 'x' } }).indexOf('papers-badge-warn') !== -1,
    P.vectorBadgeHtml({ vector: { state: s, what: 'x' } }));
});

// ══════════════════════════════════════════════════════════════
// 五、口径原样显示（前端不自己算）
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 五、口径原样显示 ===');
const what = '这篇 57 块里有 12 块没有向量，这 12 块概念级检索召不回（聊天那条路）';
const html = P.vectorBadgeHtml({ vector: { state: 'partial', chunks: 57, vectors: 45, missing: 12, what: what } });
ok('后端给的 what 原样进 tooltip',
  html.indexOf(escAttr(what)) !== -1, html.slice(0, 200));
ok('数字一个都不重算（57 / 45 / 12 由后端给，前端不再算一遍）',
  html.indexOf('57') !== -1 && html.indexOf('12') !== -1, html.slice(0, 200));

// ══════════════════════════════════════════════════════════════
// 六、卡片上确实挂了这一档
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 六、卡片接线 ===');
const card = P.renderPaperItemHtml(p0, 0, { listData: { papers: REAL_PAPERS } });
const ctext = plain(card);
ok('卡片上有「缺向量」那一档',
  ctext.indexOf('缺向量') !== -1, ctext.slice(0, 240));
ok('卡片上仍有「有全文/仅片段/仅卡片」那一档（两档并存，不是替换）',
  /有全文|仅片段|仅卡片/.test(ctext), ctext.slice(0, 240));
const cardNo = P.renderPaperItemHtml({ id: 'x', title: 'T' }, 0, { listData: { papers: [] } });
ok('没有 vector 字段的卡片不出现任何向量徽章',
  plain(cardNo).indexOf('缺向量') === -1 && plain(cardNo).indexOf('有向量') === -1,
  plain(cardNo).slice(0, 240));

console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  throw new Error('papers_vector_badge: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');

// HTML 属性转义的最小实现（只用来构造期望值，不是被测对象）
function escAttr(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}
