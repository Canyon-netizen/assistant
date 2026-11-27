#!/usr/bin/env node
// app/frontend/tests/cite_leg_and_scope_honesty.test.mjs
//
// 被测对象：论文阅读链路上三处**口径**错配（2026-10-03，子 agent 报、逐条复现）
//
// ① `chat.js` 引用弹窗：`source` 原样渲染成「检索：+ 英文枚举」，
//    且 `chunks` 被说成一次检索。
//      · `source` 真实取值（`indexer/search.py:2007-2035` + `:2202`）：
//        vector / fts / meta / ref / no_leg / **chunks**
//      · `chunks` 来自 `paper_overview()`（`:2202`），
//        那个函数是 `SELECT … FROM chunks WHERE paper_id = ? ORDER BY seq`
//        —— **全程没有 query 参数**。
//      · `srcs` 是 `"+".join(srcs)`，所以要按 `+` 拆。
//    ⚠ **同一个函数**紧接着给 `match` 建了 `SOURCE_MATCH_LABEL` 中文表
//      —— 一半翻译一半不译，这几条是当年补 `match` 时漏掉的。
//
// ② `papers.js` 引用卡的 `≈` 提示：「这篇里没有写你的整个查询串」。
//    后端 `search.py:1442` 判 relaxed 的查询带 `chunk_id=?`
//    —— 验的是**被引用的这一段**，不是整篇。块级事实说成篇级断言。
//
// ③ `papers.js` 截断提示：「全文共 N 字符」，而 `total_chars` 是
//    **后端换完节之后**算的（`library.py:1801` `_pick_section` 先换节，
//    `:1803/:1809` 才算 `truncated` 与 `total_chars`）。
//    真库**现在就有**触发样本：2608.14877v1 的小节 `...` 276,976 字
//    > MAX_FULLTEXT_CHARS=200,000。
//
// ## 判据守的是「口径」，不是文案
// 每条都断言「该说的层级/范围说了」+「不该露的英文枚举没露」，
// 措辞怎么改都不会失效。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

/** 从 `function <name>(` 起按大括号配平切出完整源码（跳过字符串/模板里的括号）。 */
function cutFn(src, marker) {
  const start = src.indexOf(marker);
  assert.ok(start >= 0, '找不到 ' + marker);
  let i = src.indexOf('{', start), depth = 0, inStr = null;
  for (let j = i; j < src.length; j++) {
    const c = src[j];
    if (inStr) {
      if (c === '\\') { j++; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return src.slice(start, j + 1); }
  }
  throw new Error(marker + ' 大括号没配平');
}

// ── ② ≈ 提示：块级 vs 篇级 ───────────────────────────────────

function relaxedTitle() {
  const m = PAPERS_JS.match(/var relaxedHtml = relaxed[\s\S]{0,600}?: '';/);
  assert.ok(m, '没找到 relaxedHtml 的赋值');
  return m[0];
}

test('≈ 提示不得拿「被引这一段」的事实断言整篇', () => {
  const src = relaxedTitle();
  // 后端只验了被引的那一块（search.py:1442 带 chunk_id=?）
  assert.ok(/这一段|引用的.{0,6}段/.test(src),
    '提示没有把范围限定在「引用的这一段」：' + src);
  assert.ok(!/这篇里没有/.test(src),
    '把块级事实说成篇级断言（论文别的段落可能有）：' + src);
});

// ── ③ 截断提示：本节 vs 全文 ─────────────────────────────────

function truncNoteText(p) {
  const FN = cutFn(PAPERS_JS, 'function truncNote(');
  const isSectionView = new Function('return ' +
    cutFn(PAPERS_JS, 'function isSectionView('))();
  const fn = new Function('isSectionView', 'return ' + FN);
  return fn(isSectionView)(p, false);
}

test('看整篇时「全文共 N」是对的（不得把 ③ 修过头）', () => {
  const out = truncNoteText({ chars: 100, total_chars: 500, section: '' });
  assert.ok(/全文共 500/.test(out), '整篇时口径说错了：' + out);
});

test('看单节时必须说「本节」而不是「全文」', () => {
  // 真库实测样本：2608.14877v1 的小节 `...` 276,976 字 > 200,000
  const out = truncNoteText({
    chars: 200000, total_chars: 276976, section: '...',
  });
  assert.ok(/本节共 276976/.test(out),
    '单节视图下仍写「全文共」—— 那是节长：' + out);
  assert.ok(!/全文共/.test(out), out);
});

test('合并多节时也算「本节」', () => {
  const out = truncNoteText({
    chars: 200000, total_chars: 276976, section: '',
    matched_sections: ['A', 'B'],
  });
  assert.ok(/本节共 276976/.test(out), '合并多节仍被说成「全文」：' + out);
});

// ── ④ 全文内查找的范围措辞：同一套口径，且不许两处各写各的 ──────────
//
// 2026-10-04 修的缺陷就在这里，而**本文件原来只守 ③**（truncNote）。
// `ftScopeLabel` 无条件写「全文共 N 字」，而 `total` 在节视图下是**节长**。
// 真库实测：173 个小节 / 154 篇论文超过 FT_CHUNK_CHARS(40000)，
// 约 1/5 的论文可命中；最大一节 276,976 字。
//
// ⚠ 两处口径必须**共用 `isSectionView`**：它们同屏出现，
//   一个说「本节共」另一个说「全文共」时用户会以为界面自相矛盾。

test('④ 全文内查找的措辞与截断提示共用 isSectionView（不许漂移）', () => {
  const truncSrc = cutFn(PAPERS_JS, 'function truncNote(');
  const ftSrc = cutFn(PAPERS_JS, 'function ftScopeLabel(');
  for (const [name, src] of [['truncNote', truncSrc], ['ftScopeLabel', ftSrc]]) {
    // 「本节 / 全文」这两个词必须**来自 scope 判断**，不是字面写死
    assert.ok(!/['"`]\s*全文共\s*['"`]/.test(src) && !/['"`]\s*本节共\s*['"`]/.test(src),
      `${name} 把「本节共 / 全文共」写死了 —— 必须走 isSectionView(p)`);
  }
});

test('④ 节视图下全文内查找必须说「本节共」', () => {
  const isSectionView = new Function('return ' +
    cutFn(PAPERS_JS, 'function isSectionView('))();
  const fn = new Function('isSectionView', 'return ' +
    cutFn(PAPERS_JS, 'function ftScopeLabel('))(isSectionView);
  const out = fn('只搜了这一节', 40000, 172439, 'section');
  assert.ok(/本节共 172439/.test(out), '节视图下仍写「全文共」：' + out);
  assert.ok(!/全文共/.test(out), out);
});

test('④ 整篇视图下必须仍然是「全文共」（不得把 ③/④ 一起改过头）', () => {
  const fn = new Function('return ' + cutFn(PAPERS_JS, 'function ftScopeLabel('))();
  const out = fn('', 40000, 1144589, 'full');
  assert.ok(/全文共 1144589/.test(out), '整篇时口径说错了：' + out);
});
