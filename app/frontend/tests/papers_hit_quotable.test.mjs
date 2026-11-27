#!/usr/bin/env node
// app/frontend/tests/papers_hit_quotable.test.mjs
//
// 被测对象：**面板检索的「能不能直接引用」这句话由谁决定**。
//
// ## 这一份钉什么
//
// ⚠ 2026-10-21 真库实测（6 条查询 × 20 张卡片 = 101 张）：
//   命中块的分类分布 = body 93 · **math 8**（short 0 · reference 0）
//   ⇒ **8 张卡片（7.92%）**的命中块含公式区标记，
//     而界面照着**分类**说「这一段是公式区，**不能直接引用**」。
// ⚖ D14 实测：全库含 C0 控制字符的块 **87,049（7.97%）**，
//   以 `\x00` 开头的 407 块里 **401 块（98.5%）剥掉标记后是正常散文**
//   ⇒ 那 8 段逐条读过：**7 段确实是散文**，1 段是图注文字流
//   ⇒ ⇒ **「不能直接引用」那句话是在骗用户**。
//
// ⚖⇒ **分类是事实，判决是判决**：
//   · 分类（`kind`）= 这一段**是什么**（含公式区标记 ⇒ 标签照实写「公式区」）
//   · 判决（`quotable`）= **剥掉抽取标记后**，正文能不能直接引用
//     （后端给，与聊天腿**同一把尺子**：`core/chunk_quality.py::is_unquotable`）
//
// ## 钉住的六条
// ① 导出面上有 `hitQuotable` / `hitQuotableNote`
// ② 判决为**可引用**的命中 ⇒ **不许**出现「不能直接引用」
// ③ 判决为**不可引用**的命中 ⇒ **必须**出现「不能直接引用」+「就近的正文」
// ④ **老形状**（没有 `quotable` 字段）⇒ 回落到「分类是正文」⇒ 与旧行为一致
// ⑤ 正文命中 ⇒ 一句警告都不许冒
// ⑥ 「分类不是正文但可以引用」⇒ **如实说明**是哪一类，**不许**说成不可引用
//
// ⚠ 与后端判据配套：`tests/app/backend/test_papers_hit_quotable.py`
//   （前端这道门会被直连 API 绕过去 ⇒ 两边都要有）
//
// 运行：node app/frontend/tests/papers_hit_quotable.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();

/** 正文命中（判决字段也在，形状与产品一致）。 */
const BODY_HIT = {
  kind: 'body',
  quotable: true,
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

/** ⚠ 判决说**可引用**、分类说是公式区（真库那 8 张卡片就是这一类）。 */
const QUOTABLE_MATH_HIT = {
  kind: 'math',
  quotable: true,
  text: 'We study the problem of self-improving a coding agent, and we evaluate it '
      + 'on the sparserouting benchmark with five random seeds for every baseline.',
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

/** 判决说**不可引用**（整块就是一行小节标题）。 */
const UNQUOTABLE_HIT = {
  // ⚠⚠ 2026-10-22 第三十二轮（D16）：老的 `short` 拆成两档
  //   ⇒ 整块就是一行小节标题 ⇒ `heading`（前端标签「标题碎片」）
  kind: 'heading',
  quotable: false,
  text: '4.2 Related Work',
  truncated: false,
  section: '1. Introduction',
  seq: 8,
  rank: -2.1,
  terms: ['multi agent'],
  n_hits: 1,
  context: {
    text: 'Multi agent evaluation requires careful bookkeeping of every rollout '
        + 'budget that is spent while the policies are being trained from scratch.',
    section: '1. Introduction',
    seq: 7,
  },
};

/** ⚠ **老形状**：没有 `quotable` 字段（后端升级之前的载荷）。 */
const LEGACY_MATH_HIT = {
  kind: 'math',
  text: 'multi agent objective derivation multi agent objective end',
  truncated: false,
  section: '2. Method',
  seq: 7,
  rank: -3.8912,
  terms: ['multi agent'],
  n_hits: 2,
  context: {
    text: 'The multi agent objective used in our experiments is stated explicitly.',
    section: '1. Introduction',
    seq: 6,
  },
};

test('⓪ 导出面上有判决那两个函数', () => {
  for (const n of ['hitQuotable', 'hitQuotableNote']) {
    assert.equal(typeof P[n], 'function', '缺：' + n);
  }
});

test('① 判决怎么读', () => {
  assert.equal(P.hitQuotable(BODY_HIT), true);
  assert.equal(P.hitQuotable(QUOTABLE_MATH_HIT), true);
  assert.equal(P.hitQuotable(UNQUOTABLE_HIT), false);
  // ⚠ 老形状 ⇒ 回落到「分类是正文」
  assert.equal(P.hitQuotable(LEGACY_MATH_HIT), false);
  assert.equal(P.hitQuotable({ kind: 'body' }), true);
  assert.equal(P.hitQuotable({}), false);
  assert.equal(P.hitQuotable(null), false);
});

test('② 判决说能引用 ⇒ 不许说「不能直接引用」', () => {
  const html = P.renderHitHtml(QUOTABLE_MATH_HIT, 'exact');
  assert.ok(!/不能直接引用/.test(html), html);
  // ⚖ 分类是事实 ⇒ 标签照实写「公式区」
  assert.match(html, /公式区/, html);
  // ⚖ 也要**如实说明**它含公式区标记（不许装作没有这回事）
  const plain = html.replace(/<[^>]*>/g, '');
  assert.match(plain, /含公式区标记/, plain);
  assert.match(plain, /正文可以引用/, plain);
});

test('③ 判决说不可引用 ⇒ 必须说清，并给就近正文', () => {
  const html = P.renderHitHtml(UNQUOTABLE_HIT, 'exact');
  assert.match(html, /不能直接引用/, html);
  assert.match(html, /就近的正文/, html);
  const plain = html.replace(/<[^>]*>/g, '');
  assert.match(plain, /Multi agent evaluation requires careful bookkeeping/, plain);
  // ⚠⚠ 就近正文**不许带分数**
  const ctxStart = html.indexOf('papers-hit-context');
  assert.ok(ctxStart > 0, html);
  assert.ok(!/BM25/.test(html.slice(ctxStart)), html.slice(ctxStart));
});

test('④ 老形状 ⇒ 与旧行为一致（仍然说不能直接引用）', () => {
  const html = P.renderHitHtml(LEGACY_MATH_HIT, 'exact');
  assert.match(html, /不能直接引用/, html);
  assert.match(html, /就近的正文/, html);
});

test('⑤ 正文命中 ⇒ 一句警告都不许冒', () => {
  const html = P.renderHitHtml(BODY_HIT, 'exact');
  assert.ok(!/不能直接引用/.test(html), html);
  assert.ok(!/不是正文分类/.test(html), html);
  assert.match(html, /BM25/, html);
});

test('⑥ 说明文案必须区分「含公式区」与其它分类', () => {
  assert.match(P.hitQuotableNote('math'), /含公式区标记/, P.hitQuotableNote('math'));
  assert.match(P.hitQuotableNote('math'), /可以引用/, P.hitQuotableNote('math'));
  // ⚖ 其它分类 ⇒ 不许拿「公式区标记」的说法糊弄
  assert.ok(!/公式区标记/.test(P.hitQuotableNote('heading')), P.hitQuotableNote('heading'));
  assert.ok(!/公式区标记/.test(P.hitQuotableNote('debris')), P.hitQuotableNote('debris'));
});
