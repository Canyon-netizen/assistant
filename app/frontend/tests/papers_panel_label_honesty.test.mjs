#!/usr/bin/env node
// app/frontend/tests/papers_panel_label_honesty.test.mjs
//
// 被测对象：论文库面板自己那两行字 —— **统计行的检索模式** 与 **侧栏提示的篇数**。
//
// ## 两条缺陷（2026-10-03 复现，均在真库口径下核对过行号）
//
// ① `renderStatsLineHtml`：`stats.embedded > 0` 时写「🔍 混合检索（向量 N）」。
//    两处都假：
//      · `stats.embedded` 来自 `app/backend/library.py:1375`
//        `SELECT COUNT(*) FROM embeddings` —— **库存计数**，
//        与「检索有没有走向量腿」无关；
//      · 这个面板的搜索框**永远不走向量**：`library.py:601-626`
//        `_query_papers` 在 has_q 时只发 `chunks_fts MATCH ?`。
//        整个 `library.py` 里 `embeddings` 只出现在 1375/1376 那个计数。
//    ⇒ 表在 schema 里，一旦建好向量索引就会开始宣称「混合检索」，
//      而同一屏 `papers.js:3269` 的介绍句写着「BM25 全文检索」—— 自相矛盾。
//    ⚠ 与 `indexer/search.py:2001-2006` 同病，那边早已按 `if vector_hits` 修过。
//
// ② `setPanelHint`：无条件写「库 N 篇」，而 `_lib.total` 来自
//    `GET /api/papers` 的 `d.total`（`papers.js:3622`），那条 `total_sql`
//    带**全部筛选条件**（`library.py:619-620/625`）—— 是**本次命中数**。
//    真库量级：未筛选 837，搜「注意力机制」后这里变成「库 38 篇」。
//    而同一面板统计行写的是真库存 `stats.papers` = 837 ⇒ 同屏两个数打架。
//
// ## 为什么用「切出来 eval」而不是 node:vm 跑整个 papers.js
// `renderStatsLineHtml` 依赖 `esc/fmtBytes/indexLegsHtml/statCount`，
// `setPanelHint` 依赖 `document.querySelector` 与模块级 `_lib`。
// 两者都能用极小的参数表喂进去 ⇒ 装置越小越不会「因为缺件而恒绿」，
// 断言落点也更明确（直接就是那两行字）。
//
// ⚠ 抽取函数用「按大括号配平」而不是正则切到下一个 `}`：本项目栽过
//   「函数体里有对象字面量 / 模板串里的 `}`」导致切出半个函数。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

/** 从 `function <name>(` 起，按大括号配平切出完整源码。 */
function cutFn(marker) {
  const start = PAPERS_JS.indexOf(marker);
  assert.ok(start >= 0, 'papers.js 里找不到 ' + marker);
  let i = PAPERS_JS.indexOf('{', start);
  let depth = 0, inStr = null;
  for (let j = i; j < PAPERS_JS.length; j++) {
    const c = PAPERS_JS[j];
    if (inStr) {
      if (c === '\\') { j++; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return PAPERS_JS.slice(start, j + 1); }
  }
  throw new Error(marker + ' 的大括号没配平');
}

const esc = s => String(s == null ? '' : s);
const fmtBytes = n => String(n) + 'B';
const statCount = n => String(n);
const indexLegsHtml = () => '';

// ── ① 统计行的检索模式 ─────────────────────────────────────────

function modeText(stats) {
  const src = cutFn('function renderStatsLineHtml(');
  const fn = new Function('esc', 'fmtBytes', 'statCount', 'indexLegsHtml',
                          'return ' + src);
  return fn(esc, fmtBytes, statCount, indexLegsHtml)(stats);
}

test('向量库存不得宣称本次混合检索，默认模式为BM25', () => {
  // 模拟「有人把向量索引建起来了」：embedded > 0
  const out = modeText({
    papers: 837, chunks: 51958, embedded: 51958, with_fulltext: 833,
    sources: {}, year_range: [2023, 2026], db_size_bytes: 1,
    index_legs: { body: { state: 'ok', rows: 51958 } },
  });
  assert.ok(!/混合检索/.test(out),
    '宣称了一次没有发生的混合检索（面板只发 chunks_fts MATCH）：' + out);
  assert.ok(!/混合/.test(out), '「混合」二字本身就不该出现：' + out);
  // 负控：它必须真的渲染出了 modeTxt，而不是渲染失败空串
  assert.ok(/关键词检索/.test(out), '统计行压根没渲染出检索模式：' + out);
});

test('有向量时说明默认关键词模式，并指明语义排序需手动选择', () => {
  const out = modeText({
    papers: 837, chunks: 51958, embedded: 51958, with_fulltext: 833,
    sources: {}, year_range: [2023, 2026], db_size_bytes: 1,
    index_legs: { body: { state: 'ok', rows: 51958 } },
  });
  assert.match(out, /默认模式/);
  assert.match(out, /语义相关性需选择排序验证/);
  assert.match(out, /库存计数不代表实际检索成功/);
  assert.ok(/不走向量|不用|未使用/.test(out),
    '只报向量条数不说本面板不用它 ⇒ 读者仍会以为这里在走向量：' + out);
});

test('零向量时仍走原来的诚实分支（不得回退成宣称混合）', () => {
  const out = modeText({
    papers: 837, chunks: 51958, embedded: 0, with_fulltext: 833,
    sources: {}, year_range: [2023, 2026], db_size_bytes: 1,
    index_legs: { body: { state: 'ok', rows: 51958 } },
  });
  assert.ok(!/混合/.test(out), out);
  assert.ok(/关键词检索/.test(out), out);
  // 负控：字段缺失时不得编一个模式出来
  const noField = modeText({ papers: 1, chunks: 1, with_fulltext: 1, sources: {},
                              year_range: [2023, 2026], db_size_bytes: 1,
                              index_legs: { body: { state: 'ok', rows: 1 } } });
  assert.ok(/检索 —/.test(noField),
    'embedded 缺失时编了模式出来（读不到 ≠ 没有）：' + noField);
});

// ── ② 侧栏提示的篇数 ───────────────────────────────────────────

function hintText(lib) {
  const src = cutFn('function setPanelHint(');
  const fn = new Function('document', '_lib', 'return ' + src);
  let captured = null;
  // ⚠ 装置缺件（症状是 `captured === null`，长得完全不像产品问题）：
  //   `setPanelHint` 走的是 `document.getElementById('papers-panel')`
  //   **再** `.querySelector('.panel-hint')` 两层。我第一版只给了
  //   `document.querySelector` ⇒ 第一层就 return，
  //   3 条用例全拿到 null。**「什么都没渲染出来」必须先怀疑装置。**
  const hintEl = { set textContent(v) { captured = v; } };
  const document = {
    getElementById(id) {
      if (id !== 'papers-panel') return null;
      return { querySelector: sel => (sel === '.panel-hint' ? hintEl : null) };
    },
  };
  fn(document, lib)();
  assert.ok(captured !== null, 'setPanelHint 压根没写 textContent —— 装置没接上');
  return captured;
}

const BASE = { q: '', year: '', category: '', source: '',
               task: '', method: '', ptype: '', venue: '', total: 837 };

test('没筛选时「库 N 篇」是对的（不得为了修 ② 把这句也改掉）', () => {
  const out = hintText({ ...BASE, total: 837 });
  assert.ok(/库 837 篇/.test(out), '无筛选时说错了：' + out);
});

test('有搜索词时不得说「库 N 篇」—— 那是本次命中数不是库存', () => {
  const out = hintText({ ...BASE, q: '注意力机制', total: 38 });
  assert.ok(!/^库 38 篇/.test(out),
    '把筛选后的命中数说成库存（真库 837 篇）：' + out);
  assert.ok(/38/.test(out), '数字丢了：' + out);
});

test('只按 facet 筛选（没敲关键词）同样不算库存', () => {
  for (const k of ['year', 'category', 'source', 'task', 'method', 'ptype', 'venue']) {
    const out = hintText({ ...BASE, [k]: '2024', total: 12 });
    assert.ok(!/^库 12 篇/.test(out),
      `按 ${k} 筛选后仍自称「库」：${out}`);
  }
});

test('筛选被清空后必须能回到「库 N 篇」', () => {
  const out = hintText({ ...BASE, q: '', total: 837 });
  assert.ok(/库 837 篇/.test(out), '筛选清空后没恢复：' + out);
  // 负控：q 只含空白（用户删了词但没删空格）也必须算「没筛选」
  const blank = hintText({ ...BASE, q: '   ', total: 837 });
  assert.ok(/库 837 篇/.test(blank), 'q 只剩空白仍算筛选中：' + blank);
});
