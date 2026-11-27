#!/usr/bin/env node
// app/frontend/tests/papers_vector_gap_states.test.mjs
//
// 被测对象：**欠账面板「向量缺口」那一行怎么说话**（`vectorGapText`）。
//
// ## 这一份钉什么
//
// ⚖ 2026-10-22 真库实测（第十八,962 篇 · 1,091,555 块 · 962,199 个向量）：
//
// | 档 | 篇数 | 后果 |
// |---|---:|---|
// | `none`（一条向量都没有） | **329** | 概念级检索**完全召不回**这篇 |
// | `partial`（缺一部分） | **10,267** | 只召不回那几块，其余能召 |
// | `ok`（块块有） | 8,366 | 无缺口 |
// | `empty`（没有正文块） | 0 | 无从谈向量（⛔ 不是「缺向量」） |
//
// ⇒ 旧文案只有一句「129,356 块 / 10,596 篇」⇒ **那 329 篇被这个总数掩盖了**
// ⇒ ⇒ 那一行必须**分档报**，而且**先说最要紧的**（完全召不回的那档在前）。
//
// ## 钉住的六条
// ① 导出面上有 `vectorGapText`（判据能真执行它 ⇒ 界面到得了）
// ② **「量不到」不许渲染成 0**（`blocks == null` ⇒ 一句「量不到」）
// ③ 有数时文案必须带**分母**（共 N 块 / N 篇）⇒ 用户知道占比
// ④ 三档**都要出现**，且**按后果排序**（none → partial → ok）
// ⑤ **零篇的那一档不占地方**（`none: 0` 不出现）—— 但**不是**把它藏起来：
//    「量不到」那一档永远显示
// ⑥ **老后端没有 `states` 字段** ⇒ 文案退回老样子（向后兼容，不许崩）
//
// ⚠ 与后端判据配套：`tests/app/backend/test_vector_gap_states.py`
//   （前端这道门会被直连 API 绕过去 ⇒ 两边都要有）
//
// 运行：node app/frontend/tests/papers_vector_gap_states.test.mjs
// ⚖ 本机没有 node ⇒ 同一组事实由 `.runtime/jxa_vector_gap_states.js`（JXA）断言。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();

/** 真库形状（2026-10-22 实测）。 */
const REAL = {
  label: '向量缺口',
  state: 'ok',
  blocks: 129356,
  papers: 10596,
  states: { ok: 8366, partial: 10267, none: 329, empty: 0 },
  of_blocks: 1091555,
  of_papers: 18962,
};

test('① 导出面上有 vectorGapText', () => {
  assert.equal(typeof P.vectorGapText, 'function');
});

test('② 量不到就写「量不到」，不许写成 0', () => {
  assert.equal(P.vectorGapText({ state: 'missing', blocks: null, papers: null }), '量不到');
  // ⚠ 老后端连字段都没有 ⇒ 同样不许编一个数出来
  assert.equal(P.vectorGapText({}), '量不到');
  assert.equal(P.vectorGapText(null), '量不到');
});

test('③ 有数时必须带分母', () => {
  const t = P.vectorGapText(REAL);
  assert.match(t, /129,356/);
  assert.match(t, /10,596/);
  assert.match(t, /1,091,555/);
  assert.match(t, /18,962/);
});

test('④ 三档都要出现，且按后果排序：完全召不回 → 缺一部分 → 向量齐', () => {
  const t = P.vectorGapText(REAL);
  const iNone = t.indexOf('一条向量都没有');
  const iPartial = t.indexOf('缺一部分');
  const iOk = t.indexOf('向量齐');
  assert.ok(iNone >= 0, t);
  assert.ok(iPartial >= 0, t);
  assert.ok(iOk >= 0, t);
  assert.ok(iNone < iPartial && iPartial < iOk, t);
  // ⚖ 数字要跟着档位走（329 / 10,267 / 8,366）
  assert.match(t, /一条向量都没有 329 篇/);
  assert.match(t, /缺一部分 10,267 篇/);
  assert.match(t, /向量齐 8,366 篇/);
  // ⚖⚠ **每档必须把「后果」说出来**（与 `papers_debts.test.mjs` 对齐）：
  //   光有档名，用户还是不知道该慌到什么程度
  assert.match(t, /整篇召不回/);
  assert.match(t, /只召不回/);
});

test('⑤ 零篇的那一档不占地方', () => {
  const t = P.vectorGapText({ ...REAL, states: { ok: 1, partial: 0, none: 0, empty: 0 } });
  assert.ok(!t.includes('一条向量都没有'), t);
  assert.ok(!t.includes('缺一部分'), t);
  assert.ok(t.includes('向量齐 1 篇'), t);
});

test('⑥ 老后端没有 states 字段 ⇒ 文案退回老样子（不崩、不编数）', () => {
  const t = P.vectorGapText({ label: '向量缺口', state: 'ok', blocks: 10, papers: 2,
                              of_blocks: 100, of_papers: 20 });
  assert.match(t, /10 块 \/ 2 篇/);
  assert.match(t, /100 块 \/ 20 篇/);
  assert.ok(!t.includes('一条向量都没有'), t);
});

// ── D31：毛缺口与「真正的欠账」必须分开说（2026-10-22）─────────────
//
// ⚠⚠ 回填完成后，毛缺口里**全是**「按策略不补」的参考文献段
// ⇒ ⇒ 面板只报毛缺口 ⇒ 用户看到「还差十万多块」⇒ 而它**永远补不上**
// ⇒ ⇒ **假红灯** ⇒ ⇒ 界面必须把两档分开说。

test('能还的欠账与按策略不补的要分开说', () => {
  const t = P.vectorGapText({ state: 'ok', blocks: 108652, papers: 10584,
    of_blocks: 1091555, of_papers: 19963,
    fillable_blocks: 0, fillable_papers: 0,
    unfillable_blocks: 108652, unfillable_papers: 10584 });
  assert.match(t, /真正该补而没补 0 块 \/ 0 篇/);
  assert.match(t, /另有 108,652 块/);
  assert.match(t, /按策略不补，不是欠账/);
});

test('老后端没有两档字段时不许编数也不许崩', () => {
  const t = P.vectorGapText({ state: 'ok', blocks: 10, papers: 2,
    of_blocks: 100, of_papers: 20 });
  assert.match(t, /10 块 \/ 2 篇/);
  assert.ok(!/真正该补而没补/.test(t), t);
  assert.ok(!/按策略不补/.test(t), t);
});

test('零缺口时不追加欠账拆分（没有要解释的东西）', () => {
  const t = P.vectorGapText({ state: 'ok', blocks: 0, papers: 0,
    of_blocks: 100, of_papers: 20,
    fillable_blocks: 0, fillable_papers: 0,
    unfillable_blocks: 0, unfillable_papers: 0 });
  assert.ok(!/真正该补而没补/.test(t), t);
});
