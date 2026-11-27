#!/usr/bin/env node
// app/frontend/tests/papers_relevance_sort_truth.test.mjs
//
// 被测对象：**「相关性」排序在没有查询词时会不会说假话**。
//
// 缺陷（2026-10-19 真代码路径核对）
//   论文库三档排序里，两档守住规矩，唯独 `relevance` 静默说假话：
//     score     → `_unsupported_sort` 先拦（缺列时 400 + 原因）        ✅
//     interest  → `_Degraded(interest_needs_query)` 如实报错           ✅
//     relevance → 🔴 静默落回 `p.added_at DESC`（= 时间序）            ❌
//
//   而前端**主动把它开给了用户**：「语义相关性」在无查询时被 `disabled`，
//   **「相关性」没有** ⇒ 用户可以在空搜索框下选它，
//   拿到一份时间序结果，**而下拉框仍显示「相关性」**。
//
//   ⚖ 18,886 篇里一篇都排不出「相关性」（没有查询词就没有相关性），
//   ⚖ 但每一次无查询下点「相关性」都会拿到一份**骗人的**列表。
//
// 两层判据
//   ① 纯函数层（listQuery）：请求里**根本不该**出现 `sort=relevance`（无 q 时）
//   ② DOM 层（渲染出来的下拉框）：无查询时「相关性」这一档必须 disabled
//
// ⚠ 与后端判据配套：`tests/app/backend/test_papers_relevance_sort_truth.py`
//   （后端也不许静默降级 —— 直连 API 绕不过前端）
//
// 运行：node app/frontend/tests/papers_relevance_sort_truth.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';

const P = loadPapersExports();

/** 造一个最小 state：只填 listQuery 真正读的那几个字段。 */
function st(o) {
  return Object.assign({
    q: '', year: '', category: '', source: '',
    sort: 'date', sortTouched: false, limit: 20, page: 0,
  }, o || {});
}

// ─────────────────── ① 请求层：无查询时不该发出 sort=relevance ─────────

test('★ 无查询词时请求里不许出现 sort=relevance（那会拿到时间序）', () => {
  // ⚠ 这一条是**修之前会红**的那条：用户主动选过「相关性」，
  //   然后清空搜索框 ⇒ sortTouched 仍为 true ⇒ 原实现照发 sort=relevance。
  const q = P.listQuery(st({ sort: 'relevance', sortTouched: true }));
  assert.ok(!/sort=relevance/.test(q),
    '无查询词却还在发 sort=relevance：' + q);
});

test('★ 无查询词且没选过排序 ⇒ 照旧按时间', () => {
  const q = P.listQuery(st({}));
  assert.ok(/sort=date/.test(q), q);
});

test('负控：有查询词时相关性排序照旧自动选中', () => {
  const q = P.listQuery(st({ q: '多智能体' }));
  assert.ok(/sort=relevance/.test(q), q);
});

test('负控：有查询词且用户主动选过「相关性」⇒ 尊重用户的选择', () => {
  const q = P.listQuery(st({ q: '多智能体', sort: 'relevance', sortTouched: true }));
  assert.ok(/sort=relevance/.test(q), q);
});

test('负控：有查询词且用户主动选过「时间」⇒ 尊重用户的选择（不改成相关性）', () => {
  const q = P.listQuery(st({ q: '多智能体', sort: 'date', sortTouched: true }));
  assert.ok(/sort=date/.test(q), q);
  assert.ok(!/sort=relevance/.test(q), q);
});

// ─────────────────── ② DOM 层：无查询时「相关性」这一档必须 disabled ───

const LIST_OK = {
  status: 'ok', degraded: false, degraded_reason: null,
  papers: [], count: 0, total: 0, offset: 0, limit: 20,
  facets: { year: {}, category: {}, source: {} },
};

async function renderPanel(routes) {
  const h = loadPapersDom(routes, { timeScale: 1 });
  await h.Papers.renderPapersPanel();
  await settle();
  return h;
}

test('★ 没有查询词时「相关性」这一档必须 disabled（不给用户选一个做不到的档）', async () => {
  const h = await renderPanel([[/\/api\/papers/, LIST_OK]]);
  const sel = h.html('papers-sort');
  assert.ok(sel, '排序下拉框没渲染出来');
  // ⚠ 只看「相关性」这一条 option：同一档里「语义相关性」本来就该 disabled，
  //   所以必须按 value 精确取，不能全文搜「disabled」。
  const m = sel.match(/<option value="relevance"[^>]*>/);
  assert.ok(m, '下拉框里没有「相关性」这一档：' + sel);
  assert.ok(/\bdisabled\b/.test(m[0]),
    '「相关性」在无查询时没有被 disabled ⇒ 用户能选到一个后端做不到的档：' + m[0]);
});

test('负控：有查询词时「相关性」必须可选', async () => {
  const h = loadPapersDom([[/\/api\/papers/, LIST_OK]], { timeScale: 1 });
  // ⚖⚠⚖ 2026-10-21（第十九轮）**更正**：原来这里调的是
  //   `h.Papers.listQuery(st({ q: '多智能体' }))`，
  //   注释说「用列表请求的 URL 作为观察点」——
  //   ⛔ **但 `listQuery` 是纯函数**：它**只拼 URL**，**不改面板的内部状态**
  //   ⇒ ⇒ 渲染时 `_lib.q` **仍然是空** ⇒ ⇒ 「相关性」当然 disabled
  //   ⇒ ⇒ **红的是判据自己，不是产品**（产品行为是对的：有 q 就不 disabled）。
  //   ⇒ 改法：用**真的能改状态**的那个入口 —— `setQuery()`（产品导出面上的）。
  //   ⇒ ⚖ 判据的观察点也**改回它自己声明的那个**（渲染出来的下拉框）。
  h.Papers.setQuery('多智能体');
  await settle();
  await h.Papers.renderPapersPanel();
  await settle();
  const sel = h.html('papers-sort');
  const m = sel.match(/<option value="relevance"[^>]*>/);
  assert.ok(m, sel);
  assert.ok(!/\bdisabled\b/.test(m[0]),
    '有查询词时「相关性」被 disabled 了 ⇒ 正常路径被误伤：' + m[0]);
});
