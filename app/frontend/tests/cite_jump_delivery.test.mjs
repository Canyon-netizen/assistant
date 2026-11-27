#!/usr/bin/env node
// app/frontend/tests/cite_jump_delivery.test.mjs
//
// 被测对象：**引用跳转的投递** —— 用户在回答里点一个 `[n]`、再点
// 「打开论文全文」，论文详情里**真的**是引用所在的那一节吗？
//
// 为什么已经有 cite_jump_section.test.mjs 还要这个
//   那一份是**源码形态**（把函数体切出来做正则），它证明的是
//   「section 在代码里被一路传下去」：弹窗存了、openPaper 收了、
//   loadFulltext(jump) 调了、读完清了。
//   —— 但它**从没验过渲染结果**。载荷在代码里传对了，投递到界面上没有，
//   正是本项目 2026-10-03 一天之内在状态栏、在论文库统计上各栽一次的同一族。
//
// 背景有多严重（那份判据自己的实测）
//   真库 10 个查询 × top4，35 条可定位引用：
//     落在第 1 个小节 0/35、中位序号 13、最大 43。
//   也就是修复前**没有一条**引用跳对位置 —— 用户点完看到的是论文开头。
//   既然「跳对小节」是论文阅读的主交互之一，它必须有**真执行**的守卫。
//
// 装置：`_load_papers_dom.mjs`（node:vm 真执行 papers.js + 可观察的简易 DOM）
//
// 运行：node app/frontend/tests/cite_jump_delivery.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';

const PID = '2608.06161v1';
const PID2 = '2608.06257v1';
const SECTION = '3.2 Our Contributions';

/** 各小节给**不同**的正文 —— 否则「跳到哪一节」根本验不出来 */
function fulltextFor(u) {
  const m = /section=([^&]*)/.exec(u);
  const sec = m ? decodeURIComponent(m[1]) : '';
  // ⚠ paper_id 必须从 URL 的**路径**解析。
  //   第一版按小节名去猜，于是「第二篇 + 自己的小节」这一组返回了上一篇的 id，
  //   loadFulltext 的第二层校验（paper_id 对不上就丢弃）把它正确地丢了 ——
  //   **是我的桩错了，不是产品错了**。那层校验正是负控 5 要守的东西。
  const id = decodeURIComponent(u.split('/api/papers/')[1].split('/')[0]);
  return {
    status: 'ok',
    paper_id: id,
    section: sec,
    text: sec
      ? `【${sec}】这一节的正文标记 SECTION_MARK_${sec.replace(/\W+/g, '_')}`
      : '【整篇】全文首段标记 WHOLE_PAPER_MARK',
  };
}

function routes() {
  return [
    [/\/api\/papers\/stats/, { status: 'ok', papers: 1, chunks: 1, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, fulltextFor],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, { status: 'ok', notes: [] }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [], total: 0, facets: null }],
    [/\/api\/papers\/[^/?]+$/, (u) => ({
      status: 'ok', id: decodeURIComponent(u.split('/api/papers/')[1]), title: '一篇论文',
    })],
  ];
}

function harness() {
  return loadPapersDom(routes(), { timeScale: 4 });
}

// ── 核心：引用的那一节必须真的被取、真的被渲染 ──────────────────

test('★ openPaper(id, section) 请求的就是引用那一节', async () => {
  const h = harness();
  await h.Papers.openPaper(PID, SECTION);
  await settle();
  const ft = h.calls.filter((u) => /\/fulltext/.test(u));
  assert.ok(ft.length > 0, '根本没去取全文');
  assert.ok(ft[0].includes('section='),
    '请求里没有 ?section= —— 用户点完还是停在论文开头：' + ft[0]);
  assert.ok(decodeURIComponent(ft[0]).includes(SECTION),
    '请求带的小节不是引用那一节：' + ft[0]);
});

test('★ 渲染出来的必须是引用那一节的正文（而不是整篇开头）', async () => {
  const h = harness();
  await h.Papers.openPaper(PID, SECTION);
  await settle();
  const html = h.html('papers-detail');
  assert.ok(html, '详情区是空的 —— 取回来的正文没画上去');
  assert.ok(html.includes(SECTION),
    '渲染结果里没有引用那一节的内容：' + html.slice(0, 300));
  assert.ok(!html.includes('WHOLE_PAPER_MARK'),
    '渲染的是**整篇**（没带小节）—— 等于又回到了「点完看到论文开头」：' +
    html.slice(0, 300));
});

// ── 不得串到下一篇 ──────────────────────────────────────────────

test('★ 小节目标不得带进下一篇（第二篇只认它自己的小节）', async () => {
  // 上一条引用的小节滞留到下一条 ⇒ 用户在 B 的页面上看到 A 的那一节，
  // 而界面各处都看不出异常（正文本身是合法的 B 的正文，只是节选错了）。
  const S2 = '4.1 Experimental Setup';
  const h = harness();
  await h.Papers.openPaper(PID, SECTION);
  await settle();
  const before = h.calls.length;
  await h.Papers.openPaper(PID2, S2);
  await settle();
  const ft2 = h.calls.slice(before).filter((u) => /\/fulltext/.test(u));
  assert.ok(ft2.length > 0, '第二篇没去取全文');
  assert.ok(!decodeURIComponent(ft2[0]).includes(SECTION),
    '第二篇的请求里还带着上一篇的小节：' + ft2[0]);
  assert.ok(decodeURIComponent(ft2[0]).includes(S2),
    '第二篇没取自己的小节：' + ft2[0]);
  const html = h.html('papers-detail');
  assert.ok(html.includes(S2.replace(/\W+/g, '_')) || html.includes(S2),
    '渲染的不是第二篇那一节：' + html.slice(0, 300));
});

// ── 负控：装置分得清「带了小节」与「没带小节」 ─────────────────

test('负控：不带小节打开时**不自动拉全文**（列表点进的行为不许被改）', async () => {
  // 这不是「没取到」，是**刻意不取**：papers.js 里那道 `if (jump)` 门控，
  // 另有 cite_jump_section.test.mjs 钉它（「没有小节时不自动取全文」）。
  // 本条钉的是这条设计在**投递层面**也成立：真的一个 fulltext 请求都没发，
  // 界面上也就没有任何一节的内容。
  const h = harness();
  await h.Papers.openPaper(PID);
  await settle();
  const ft = h.calls.filter((u) => /\/fulltext/.test(u));
  assert.equal(ft.length, 0,
    '没有小节却自动去取全文了 —— 这是对既有行为的一次未经要求的改动：' + ft[0]);
  const html = h.html('papers-detail');
  assert.ok(!/SECTION_MARK_|WHOLE_PAPER_MARK/.test(html),
    '还没取全文，界面上就已经有正文了：' + html.slice(0, 300));
});

test('负控：后端返回的 paper_id 对不上时不得渲染（错篇的正文最阴）', async () => {
  // loadFulltext 有第二层校验：`data.paper_id` 与当前详情对不上就丢弃。
  // 那道防线必须有判据，否则删掉它界面上看不出任何异常。
  //
  // ⚠ 必须**带小节**打开：不带小节时后端压根不发全文请求（`if (jump)` 门控，
  //   那是刻意设计，另有 cite_jump_section 钉着），于是这条判据会在
  //   「什么都没发生」的空转状态下假绿 —— 与本文件早先那条负控同一个坑。
  const h = loadPapersDom([
    [/\/api\/papers\/[^/?]+\/fulltext/, { status: 'ok', paper_id: '别人的论文', section: SECTION, text: 'WRONG_PAPER_MARK' }],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, { status: 'ok', notes: [] }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\/stats/, { status: 'ok', papers: 1, chunks: 1, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\?/, { status: 'ok', papers: [], total: 0, facets: null }],
    [/\/api\/papers\/[^/?]+$/, (u) => ({
      status: 'ok', id: decodeURIComponent(u.split('/api/papers/')[1]), title: 't',
    })],
  ], { timeScale: 4 });
  await h.Papers.openPaper(PID, SECTION);
  await settle();
  assert.ok(h.calls.some((u) => /\/fulltext/.test(u)),
    '没发全文请求 —— 这条负控在空转，假绿');
  assert.ok(!h.html('papers-detail').includes('WRONG_PAPER_MARK'),
    '别人的论文正文被渲染进了当前详情页：' + h.html('papers-detail').slice(0, 300));
});
