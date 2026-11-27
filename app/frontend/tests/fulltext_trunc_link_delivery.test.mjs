#!/usr/bin/env node
// app/frontend/tests/fulltext_trunc_link_delivery.test.mjs
//
// 被测对象：**截断提示与原文链接是否同源** —— 界面上同时出现这两句话时，
// 它们说的是不是同一件事？
//
// 为什么已经有 fulltext_head_and_trunc_truth.test.mjs 还要这个
//   那一份直接调 `truncNote(p, true/false)` —— **布尔由测试手传**。
//   它证明的是「措辞本身在给定答案下是对的」，完全没验
//   `hasFulltextLink(o)` 那个 `o.url` 是**怎么来的**。
//   于是把 `url` 写成恒为 `''`、提示恒走「没有原文链接」分支，
//   那份判据照样全绿（实测：修好与写死空串，59 个文件里 0 条能区分）。
//
// 缺陷当天是什么样（真执行实测，论文 url="http://x/a.pdf"）
//   同一屏上：
//     「打开原文 ↗」链接              **在**（renderDetail 2340 用 `d.url` 渲染）
//     截断提示：「这篇没有原文链接，界面上读不到剩下的部分 ——
//               可在论文库里删掉它，改用文本版 PDF 重新导入。」
//   ⇒ 一边把链接摆在用户面前，一边叫他**删掉论文重新导入**。
//   两句话单独看都成立，合起来是错的，而且导向的是破坏性操作。
//
//   根因：`renderFulltextHtml` 的 opts 里 `url` 来自
//   `String((o.detail && o.detail.url) || '')`，而 `o` 是 paintLibrary
//   构造的 opts，**从来没有 `detail` 键**（详情是位置参数 `d`）
//   ⇒ `o.detail` 恒 undefined ⇒ `url` 恒 `''`。
//
// 这是「载荷/请求都对，投递断在最后一米」那族的**第五处**，但更隐蔽：
//   前四处是**没投递**，这一处是**投递了一个恒为假的值** ——
//   界面上两句话都在、内容都合法，合起来是矛盾的。
//
// 装置：`_load_papers_dom.mjs`（node:vm 真执行 papers.js + 可观察的简易 DOM）
//
// 运行：node app/frontend/tests/fulltext_trunc_link_delivery.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';

const PID = '2608.08158v1';
const URL = 'http://x/a.pdf';

/** 被后端 200k 上限截断的全文 —— 真库里就有 16 篇这种 */
function makeFulltext(truncated, sections) {
  return function (u) {
    const id = decodeURIComponent(u.split('/api/papers/')[1].split('/')[0]);
    return {
      status: 'ok', paper_id: id, section: '',
      text: '前半篇正文', chars: 200000, total_chars: 228448,
      // ⚠ 这个开关必须由用例控制：第一版把它写死成 true，
      // 于是「没截断时不该有提示」那条负控**在装置上就没造出那个情形** ——
      // 报错指向了产品，其实是我自己的装置恒返回了被截断的全文。
      truncated: !!truncated,
      // ⚠⚠ 2026-10-04 补：真实载荷**带 sections**（真库 2607.01525v1 = 122 个）。
      //   没有它，提示会走「上面也没有可展开的小节」那一支，而那句话里
      //   **也含「小节」二字** ⇒ `html.includes('小节')` 会为**错的原因**通过。
      //   ⇒ 断言必须钉在「那支**真的被走到**」上。
      sections: sections || [],
    };
  };
}

function harness(paperUrl, truncated = true, sections = null) {
  return loadPapersDom([
    [/\/api\/papers\/stats/, { status: 'ok', papers: 1, chunks: 1, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, makeFulltext(truncated, sections)],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, { status: 'ok', notes: [] }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [], total: 0, facets: null }],
    [/\/api\/papers\/[^/?]+$/, { status: 'ok', id: PID, title: '一篇超长论文',
                                  url: paperUrl, has_fulltext: true }],
  ], { timeScale: 4 });
}

/** 打开论文并点开全文，让截断提示真的渲染出来 */
async function openTruncated(paperUrl, opts = {}) {
  const h = harness(paperUrl, opts.truncated, opts.sections);
  await h.Papers.openPaper(PID);
  await settle();
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'fulltext' : null) };
  h.Papers.onPanelClick({
    target: { closest: (sel) => (sel === '[data-act]' ? fakeAct : null) },
  });
  await settle();
  return h.html('papers-detail');
}

// ══════════════════════════════════════════════════════════════════

test('有原文链接时，截断提示必须把人引向那个链接', async () => {
  const html = await openTruncated(URL);
  assert.match(html, /papers-ft-trunc/, '截断提示压根没渲染（先确认前提成立）');
  // ⚠ 这两条要一起断言。**只断措辞是漏的**：
  //   第一版只查措辞，于是「url 非空但链接没渲染出来」这个形态下
  //   界面照样说「要读完整全文请打开上面的原文链接」——
  //   而上面根本没有那个控件。用户按提示去找，什么都没有。
  //   「叫用户去点一个不存在的控件」和「叫用户去删掉论文」是同一族。
  assert.match(html, /打开原文/,
    '论文有 url，界面上却没有「打开原文」控件，提示却让用户去点它');
  assert.ok(html.includes('原文链接'),
    '有原文链接却没说「请打开原文链接」');
  assert.ok(!html.includes('没有原文链接'),
    '★ 论文有 url，提示却说「这篇没有原文链接」');
  assert.ok(!html.includes('删掉它'),
    '★ 界面上摆着链接，却叫用户删掉论文重新导入 —— 破坏性且自相矛盾');
});

test('★ 同一屏上不得同时出现「打开原文」和「没有原文链接」', async () => {
  // 这一条是上面那条的**本质**：两条文案都合法，合在一起才是错的。
  // 写成两条独立断言会漏掉「一个 bug 同时骗过两条」的情况。
  const html = await openTruncated(URL);
  const hasLink = html.includes('打开原文');
  const saysNoLink = html.includes('没有原文链接');
  assert.ok(!(hasLink && saysNoLink),
    `同一屏上既有「打开原文」又有「没有原文链接」：hasLink=${hasLink} ` +
    `saysNoLink=${saysNoLink}`);
});

test('提示与链接必须指向同一个地址（不是各自算各自的）', async () => {
  const html = await openTruncated(URL);
  // 链接渲染在 `if (d.url)`，提示的措辞由 hasFulltextLink(o.url) 决定。
  // 两者同源的前提是：url 非空 ⇒ 链接在 且 措辞说有链接。
  const linkIdx = html.indexOf('打开原文');
  assert.ok(linkIdx !== -1, '论文有 url 却没渲染「打开原文」链接');
  const href = /href="([^"]*)"[^>]*data-ext="1"/.exec(html);
  assert.ok(href, '找不到带 data-ext 的原文链接');
  assert.equal(href[1], URL, '链接指向的地址与论文的 url 不一致');
});

test('负控·论文真的没有原文链接时，提示要说清并指向真实存在的下一步', async () => {
  // 负控：不能为了「总说有链接」而把措辞写成永远乐观。
  //
  // ⚠⚠ 2026-10-04 重写。原来这条是：
  //     assert.ok(html.includes('重新导入'), '没告诉用户接下来能做什么')
  // 它把**一个假动作**钉成了「能做的事」：
  //   「删掉它」→ 论文面板**零 DELETE 调用**，`papers.js` 头部明写
  //     「本文件**故意不给删除按钮**：该端点无鉴权、不可逆、没有二次确认」
  //     ⇒ 叫用户去点一个被刻意去掉的、且**不可逆**的控件
  //   「改用文本版 PDF 重新导入」→ 治不了 200k **字符**上限
  // ⇒ 断言改成：禁止假动作 + 要求指真实存在的小节导航。
  //
  // 夹具给 4 个小节（真库 2607.01525v1 = 122 个），这样走的是
  // 「有小节 ⇒ 指向小节导航」那一支。
  const SECTIONS = ['（前言）', '1 Introduction', '3 Method', 'References'];
  const html = await openTruncated('', { sections: SECTIONS });
  assert.match(html, /papers-ft-trunc/, '截断提示没渲染');
  assert.ok(html.includes('没有原文链接'),
    '论文确实没有 url，提示却说有 —— 那是在骗用户去点一个不存在的链接');
  assert.ok(!html.includes('打开原文'), '没有链接却渲染出了「打开原文」');
  assert.ok(!html.includes('删掉'),
    '★ 提示叫人删掉论文 —— 那个控件全产品不存在且不可逆：' + html);
  assert.ok(!html.includes('重新导入'),
    '★ 提示许诺「改用文本版 PDF 重新导入」能治 200k 字符上限：' + html);
  assert.match(html, /逐节读/,
    '★ 没有链接但有小节时，唯一真实的下一步是小节导航：' + html);
  // ⚠ 这条才是「指**真实存在**的下一步」的落点：
  //   文案说「点上面的小节」，而那排按钮必须**真的渲染在同一屏上**。
  //   只断文案会漏掉「控件压根没渲染」这个形态 ——
  //   而那正是本文件头记的那族（载荷对、投递断在最后一米）。
  for (const name of SECTIONS) {
    assert.ok(html.includes(name),
      `提示叫人点的小节 ${name} 没有渲染在界面上：${html}`);
  }
});

test('负控·没有链接且一个小节都没有：如实说读不到，不许编动作', async () => {
  const html = await openTruncated('', { sections: [] });
  assert.ok(html.includes('没有原文链接'), html);
  assert.ok(/读不到/.test(html),
    '真的一个出口都没有时要如实说：' + html);
  assert.ok(!/逐节读/.test(html),
    '没有小节却叫用户去点小节 —— 又是一个假出口：' + html);
  assert.ok(!html.includes('删掉') && !html.includes('重新导入'),
    '★ 不许编一个不存在的动作来填补这句话：' + html);
});

test('负控·没截断时不该出现截断提示（别无脑常驻）', async () => {
  const h = harness(URL, /* truncated = */ false);
  await h.Papers.openPaper(PID);
  await settle();
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'fulltext' : null) };
  h.Papers.onPanelClick({
    target: { closest: (sel) => (sel === '[data-act]' ? fakeAct : null) },
  });
  await settle();
  assert.match(h.html('papers-detail'), /papers-ft-head/,
    '全文压根没渲染出来，负控的前提不成立');
  assert.ok(!/papers-ft-trunc/.test(h.html('papers-detail')),
    '全文没被截断却渲染出了截断提示');
});
