#!/usr/bin/env node
// app/frontend/tests/papers_hit_blocks.test.mjs
//
// 被测对象：**面板检索有没有把「搜到了哪一段」说清楚**。
//
// ## 这个功能解决什么
// ⚠ 2026-10-19 实测（真库 6.5 GB / 1,091,452 块 / 18,886 篇）：
//   面板 FTS 腿「每篇的最佳命中块」里
//     TEXT 76.4% · **REFERENCE 22.1%** · MATHMARK 0.7% · HEADING 0.7%
//   ⇒ **每 5 篇里就有 1 篇，界面把一条参考文献条目当「命中」端给用户**。
// ⚠ 而面板原来只给**篇级**的 `MIN(f.rank)`：用户看到「搜到了这篇」，
//   看不到「**是哪一段**命中、在哪一节、为什么是这个名次」。
//
// ## 钉住的八条
// 1. 类别标签与「能不能直接引用」必须分开说（正文 / 公式区 / 标题碎片 / 参考文献）。
// 2. 出处要写清**小节名 + 第几段**。
// 3. 分数要给 BM25 原值**并解释怎么看它**（负数、越负越靠前）。
// 4. 「为什么」这一行要同时给出：**档位 + 命中词 + 这篇命中了几块**。
// 5. 命中词要**高亮**出来，而且**不能把 HTML 注入进去**。
// 6. 摘录要**以命中点为中心**（从头截会把命中点切掉 ⇒ 白显示）。
// 7. 非正文的命中要**如实说「不能直接引用」**，并给出**就近的可读正文**；
//    ⛔ 那段**不许带分数**（分数是命中块自己的，挂到别的段头上就是骗人）。
// 8. 面板顶部要报「有多少篇只在参考文献里命中、已被排除」——
//    不说，用户会以为系统吞了结果。
//
// ⚠ 与后端判据配套：`tests/app/backend/test_papers_hit_blocks.py`
//   （前端这道门会被直连 API 绕过去 ⇒ 两边都要有）
//
// 运行：node app/frontend/tests/papers_hit_blocks.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();

/** 后端 `_hit_payloads` 给的那份结构（正文命中）。 */
const BODY_HIT = {
  kind: 'body',
  text: 'We study multi agent systems for long horizon planning tasks and report '
      + 'the full evaluation protocol used in every experiment of this paper.',
  truncated: false,
  section: '3. Method',
  seq: 11,
  rank: -5.6233,
  terms: ['multi', 'agent'],
  n_hits: 3,
  context: null,
};

/** 最佳命中落在公式区（不可直接引用）⇒ 必须另给就近正文。 */
const MATH_HIT = {
  kind: 'math',
  text: 'multi agent objective derivation multi agent objective end',
  truncated: false,
  section: '2. Method',
  seq: 7,
  rank: -3.8912,
  terms: ['multi agent'],
  n_hits: 2,
  context: {
    text: 'The multi agent objective used in our experiments is stated explicitly '
        + 'below together with the notation that we follow in the rest of the paper.',
    section: '1. Introduction',
    seq: 6,
  },
};

test('⓪ 导出面上有这十个函数', () => {
  const need = ['hitKindLabel', 'hitKindReadable', 'hitModeLabel', 'hitWhereText',
                'hitScoreText', 'hitWhyText', 'hitHighlightHtml', 'hitExcerpt',
                'renderHitHtml', 'renderHitInfoHtml'];
  const missing = need.filter((n) => typeof P[n] !== 'function');
  assert.equal(missing.length, 0, '缺：' + missing.join('、'));
});

test('① 类别标签与「能不能直接引用」分开', () => {
  assert.equal(P.hitKindLabel('body'), '正文');
  assert.equal(P.hitKindLabel('math'), '公式区');
  // ⚠⚠ 2026-10-22 第三十二轮（D16）：老的 `short` 一档**拆成两档**
  //   ⇒ 「整块就是一行标题」= heading（标签不变）
  //   ⇒ 「太短但不是一行标题」= debris（老标签在这儿是**错的**）
  assert.equal(P.hitKindLabel('heading'), '标题碎片');
  assert.equal(P.hitKindLabel('debris'), '残片');
  assert.equal(P.hitKindLabel('reference'), '参考文献');
  // ⚠⚠ **旧档名必须掉进「未标注」** ⇒ 后端若还在吐 `short`，界面会露出
  //   一块没有分类的命中 ⇒ 这里的断言就是抓那个的
  assert.equal(P.hitKindLabel('short'), '未标注');
  // ⚠ 只有正文能直接引用
  assert.equal(P.hitKindReadable('body'), true);
  assert.equal(P.hitKindReadable('math'), false);
  assert.equal(P.hitKindReadable('heading'), false);
  assert.equal(P.hitKindReadable('debris'), false);
  assert.equal(P.hitKindReadable('reference'), false);
});

test('② 出处写清小节名与第几段', () => {
  assert.match(P.hitWhereText(BODY_HIT), /3\. Method/);
  // ⚠ seq 是从 0 开始的 ⇒ 界面上的「第几段」要 +1
  assert.match(P.hitWhereText(BODY_HIT), /第 12 段/);
  assert.match(P.hitWhereText({ section: '', seq: 0 }), /未标注小节/);
});

test('③ 分数给原值并解释怎么看', () => {
  const t = P.hitScoreText(BODY_HIT);
  assert.match(t, /-5\.62/, t);
  assert.match(t, /越负越靠前/, t);
  // ⚠ 没有分数就说没有，不许编一个
  assert.match(P.hitScoreText({}), /不可用/);
  assert.match(P.hitScoreText({ rank: null }), /不可用/);
});

test('④「为什么」这一行给出档位 + 命中词 + 命中块数', () => {
  const t = P.hitWhyText(BODY_HIT, 'exact');
  assert.match(t, /精确短语/, t);
  assert.match(t, /multi/, t);
  assert.match(t, /agent/, t);
  assert.match(t, /3 块命中/, t);
  // ⚠ 档位不能混：'or' 与 'relaxed' 是两件不同的事
  assert.match(P.hitWhyText(BODY_HIT, 'or'), /词级 OR/, '');
  assert.match(P.hitWhyText(BODY_HIT, 'relaxed'), /放宽/, '');
});

test('⑤ 命中词高亮，且不注入 HTML', () => {
  const html = P.hitHighlightHtml(BODY_HIT.text, BODY_HIT.terms);
  assert.match(html, /<mark class="papers-hit-mark">multi<\/mark>/, html);
  assert.match(html, /<mark class="papers-hit-mark">agent<\/mark>/, html);
  // ⚠ 注入防护：文本里的标签必须被转义
  const evil = P.hitHighlightHtml('<img src=x onerror=alert(1)> multi', ['multi']);
  assert.ok(!/<img/.test(evil), evil);
  assert.match(evil, /&lt;img/, evil);
  // ⚠⚠ **命中词本身**也可能含 HTML 特殊字符（论文正文里就有这些符号）
  // ⚠⇒ 命中词那一段同样不许原样插进 HTML。
  const evilTerm = P.hitHighlightHtml('a <b> c', ['<b>']);
  assert.ok(!/<b>/.test(evilTerm), evilTerm);
  assert.match(evilTerm, /&lt;b&gt;/, evilTerm);
});

test('⑥ 摘录以命中点为中心', () => {
  const long = 'x'.repeat(400) + ' needle ' + 'y'.repeat(400);
  const ex = P.hitExcerpt(long, ['needle'], 120);
  assert.ok(ex.length <= 125, ex.length);
  assert.match(ex, /needle/, ex);
  // ⚠ 从头截会把命中点切掉 ⇒ 摘录必须带命中点
  assert.ok(ex.indexOf('needle') > 0, ex);
});

test('⑦ 非正文的命中：如实说不能直接引用，并给就近正文', () => {
  const html = P.renderHitHtml(MATH_HIT, 'exact');
  assert.match(html, /公式区/, html);
  assert.match(html, /不能直接引用/, html);
  assert.match(html, /就近的正文/, html);
  // ⚠ 剥掉标签再匹配文本：命中词被 <mark> 包着，
  // ⚠ 直接在 HTML 上找连续文本会被标签打断（那不是缺陷，是高亮本身）。
  const plain = html.replace(/<[^>]*>/g, '');
  assert.match(plain, /multi agent objective used in our experiments/, plain);
  // ⚠⚠ 就近正文**不许带分数** —— 分数是命中块自己的
  const ctxStart = html.indexOf('papers-hit-context');
  assert.ok(ctxStart > 0, html);
  const ctx = html.slice(ctxStart);
  assert.ok(!/BM25/.test(ctx), ctx);
});

test('⑦b 正文命中不需要那套警告', () => {
  const html = P.renderHitHtml(BODY_HIT, 'exact');
  assert.match(html, /3\. Method/, html);
  assert.match(html, /第 12 段/, html);
  assert.match(html, /BM25/, html);
  assert.ok(!/不能直接引用/.test(html), html);
});

test('⑧ 顶部总览报出「只在参考文献里命中」的篇数', () => {
  const lib = { listData: { hit_summary: { papers: 15507, refs_only: 1351, mode: 'exact' } } };
  const html = P.renderHitInfoHtml(lib);
  assert.match(html, /正文命中 15,507 篇/, html);
  assert.match(html, /另有 1,351 篇只在参考文献里命中/, html);
  assert.match(html, /已排除/, html);
  // ⚠ 没有命中总览就一个字都不许有
  assert.equal(P.renderHitInfoHtml({ listData: {} }), '');
  assert.equal(P.renderHitInfoHtml({}), '');
});

test('⑨ 卡片上确实渲染了命中块', () => {
  const lib = { listData: { match: 'exact' } };
  const html = P.renderPaperItemHtml(
    { id: 'p1', title: 'T', hit: BODY_HIT }, 0, lib);
  assert.match(html, /papers-hit/, html);
  assert.match(html, /3\. Method/, html);
  assert.match(html, /精确短语/, html);
  // ⚠ 没有命中块时**不许**出现命中块那一段
  const plain = P.renderPaperItemHtml({ id: 'p2', title: 'T' }, 0, lib);
  assert.ok(!/papers-hit-body/.test(plain), plain);
});
