#!/usr/bin/env node
// app/frontend/tests/citation_leg_label.test.mjs
//
// 被测对象：app/frontend/js/chat.js 里 `SRC_LEG` 这张**检索腿标签表**
//
// ## 缺陷（2026-10-07 真库端到端复现）
//
// 引用气泡的「出处」那行渲染 `src.source`（检索腿）时用 `SRC_LEG` 翻译。
// 表里有 vector / fts / meta / ref / no_leg / chunks，**没有 `meta_abstract`**，
// 兜底又写成 `'未知的检索腿 ' + lg` —— 于是露内部枚举值。
//
// 实测 `retrieve_sources_detailed('graph neural network counterfactual
// explanation')` 的真实返回：一轮 8 条来源里 **5 条** `source=meta_abstract`，
// 且**分数最高、排第一的那条**也是它。真库里仅摘要的论文占绝大多数。
// ⇒ 这是**主力来源类型**在界面上露枚举值，不是边角情况。
//
// 这与 `match` 那张表踩过的坑**完全同形**：
// `source_match_label.test.mjs` 记录了 `diffuse` / `overview` /
// `references_section` 三个取值都曾经落进兜底露英文。
// ⇒ 但那张表有判据，`SRC_LEG` **一条判据都没有** ——
//   「`match` 修过了」不等于「同一函数里的另一张表也修过了」。
//
// ## 本文件钉三件事
//
// 1. `indexer/search.py` **实际产出**的每一个 `source` 取值都必须有中文标签
//    —— 直接扫后端源码里的字面量，不抄一份清单进测试。
//    两边各抄一份就会分家，这正是本用例要防的。
// 2. 渲染结果里不许出现原始枚举值（中文界面不露内部字段名）。
// 3. `meta` 与 `meta_abstract` 的标签**必须不同** ——
//    它们给用户的承诺不同：前者那篇还有全文可读，后者只能引摘要。
//
// 运行：node app/frontend/tests/citation_leg_label.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const SEARCH_PY = join(HERE, '..', '..', '..', 'indexer', 'search.py');
const SRC = readFileSync(CHAT_JS, 'utf8');
const PY = readFileSync(SEARCH_PY, 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return SRC.slice(start, end);
}

/**
 * 从 `indexer/search.py` 源码里扫出**实际产出**的 `source` 取值。
 *
 * ⚠ 两种产出形态都要认：
 *   · `"source": "meta_abstract"`   —— 单条来源的字段（meta_only 分支）
 *   · `srcs.append("fts")`          —— 融合后的腿名列表
 * 第二种是 `search.py:3038` 那段 `srcs` 拼装，最后用 `"+".join(srcs)`
 * 交给 `chat.js` 按 `+` 拆开渲染。
 */
function backendSourceValues() {
  const out = new Set();
  for (const m of PY.matchAll(/"source"\s*:\s*"([a-z_]+)"/g)) out.add(m[1]);
  for (const m of PY.matchAll(/srcs\.append\("([a-z_]+)"\)/g)) out.add(m[1]);
  return [...out].sort();
}

/** 从 chat.js 切出真实的 SRC_LEG 表，而不是在测试里重抄一份。 */
function loadSrcLeg() {
  const fn = cutFn('function _showCitPopover');
  const m = fn.match(/var SRC_LEG\s*=\s*(\{[\s\S]*?\n\s*\});/);
  assert.ok(m, 'chat.js 的 _showCitPopover 里找不到 SRC_LEG');
  return new Function('return ' + m[1])();
}

const SRC_LEG = loadSrcLeg();
const BACKEND_LEGS = backendSourceValues();

// ── 装置：从 chat.js 里切出真实的 _showCitPopover 并 eval ──
// 与 source_match_label.test.mjs 同源（那里为了 match 表建的），
// 这里复用它对「怎么切函数、缺同级标识符会 ReferenceError」的处置。
const FN = cutFn('function _showCitPopover');
const MATCH_TABLE = new Function(
  'return ' + SRC.match(/const SOURCE_MATCH_LABEL\s*=\s*(\{[\s\S]*?\n\s*\});/)[1])();
const scoreMetaFn = new Function('return ' + cutFn('function scoreMeta('))();

function renderText(srcObj) {
  const nodes = {
    '.cp-num': { textContent: '' },
    '.cp-title': { textContent: '' },
    '.cp-source-text': { textContent: '' },
    '.cp-abstract': { textContent: '' },
    '.cp-meta': { textContent: '' },
    '.cp-open': { hidden: true, dataset: {} },
  };
  const pop = {
    querySelector(sel) { return nodes[sel]; },
    classList: { remove() {}, add() {} },
    style: {},
    getBoundingClientRect() { return { top: 0, bottom: 100, left: 0, width: 10, height: 10 }; },
  };
  const anchor = { __n: 1, getBoundingClientRect() { return { top: 0, bottom: 50, left: 0 }; } };
  const escapeHtml = s => String(s == null ? '' : s);
  const document = { createElement: () => ({ className: '', innerHTML: '', appendChild() {} }) };
  const windowStub = { scrollX: 0, scrollY: 0, innerWidth: 1200, innerHeight: 800 };
  const make = new Function(
    'escapeHtml', 'document', 'window', '_citationSource', '_ensureCitPopover',
    'SOURCE_MATCH_LABEL', 'scoreMeta', 'pdfTablePreview', 'return ' + FN);
  make(escapeHtml, document, windowStub, () => srcObj, () => pop,
       MATCH_TABLE, scoreMetaFn, new Function('return '+cutFn('function pdfTablePreview('))())(anchor, 1);
  return nodes['.cp-source-text'].textContent;
}

// ── 正控：扫描器本身得先证明它扫到了东西 ──
// 扫不出取值的守卫等于没有守卫：它会「全绿」而其实什么都没扫。
test('正控_后端扫描器必须真的扫到取值', () => {
  assert.ok(BACKEND_LEGS.length >= 5,
    '只扫到 ' + BACKEND_LEGS.length + ' 个：' + JSON.stringify(BACKEND_LEGS) +
    ' —— 扫描规则坏了，本文件的其余用例会恒绿');
  for (const must of ['meta_abstract', 'fts', 'chunks']) {
    assert.ok(BACKEND_LEGS.includes(must),
      `扫描没认出后端产出的 ${must}：${JSON.stringify(BACKEND_LEGS)}`);
  }
});

test('后端产出的每一个 source 取值都必须有中文标签', () => {
  const missing = BACKEND_LEGS.filter(k => !SRC_LEG[k]);
  assert.equal(missing.length, 0,
    'SRC_LEG 缺这些取值，界面上会落进兜底露英文：' +
    JSON.stringify(missing) +
    '（后端取值来自 indexer/search.py 的 `"source": "…"` 与 `srcs.append("…")`）');
});

test('每条腿渲染成的中文标签都不得出现原始枚举值', () => {
  for (const leg of BACKEND_LEGS) {
    const label = SRC_LEG[leg];
    assert.ok(/[一-鿿]/.test(label),
      leg + ' 的标签是纯英文：' + label + '（中文界面不能露枚举值）');
    const out = renderText({ paper_id: 'p1', source: leg, match: 'exact' });
    assert.ok(!out.includes(leg) || leg === 'exact',
      leg + ' 的原始枚举值漏到界面上了：' + out);
    assert.ok(!/未知的检索腿/.test(out),
      leg + ' 落进了兜底：' + out);
  }
});

test('meta 与 meta_abstract 的标签必须不同', () => {
  // ⚠ 这两个值只差一个后缀，但给用户的**承诺**不同：
  //   meta          这篇论文有正文块，用户点进去还能读全文
  //   meta_abstract 这篇论文一条正文块都没有，只能引摘要
  // 合成一个标签就抹掉了这个区别，而用户是照着这个决定要不要去读原文的。
  assert.ok(SRC_LEG.meta, '表里没有 meta');
  assert.ok(SRC_LEG.meta_abstract, '表里没有 meta_abstract');
  assert.notEqual(SRC_LEG.meta, SRC_LEG.meta_abstract,
    '两个取值给了同一句标签 —— 「这篇能不能读到全文」这个区别没了');
  assert.ok(/正文/.test(SRC_LEG.meta_abstract),
    'meta_abstract 的标签该说清「没有正文全文」：' + SRC_LEG.meta_abstract);
});

test('兜底不许吐原始枚举值', () => {
  // ⚠ 与 `match` 那条对齐：`SOURCE_MATCH_LABEL[src.match] || '其他命中方式'`
  //   不吐字段名；而 source 的兜底原来吐 —— 同一个函数里两套规矩。
  const out = renderText({ paper_id: 'p1', source: 'brand_new_leg', match: 'exact' });
  assert.ok(!/brand_new_leg/.test(out),
    '未知腿把内部字段名原样漏到界面上了：' + out);
  assert.ok(/未登记/.test(out),
    '未知腿没有兜底文案（不崩 ≠ 有话说）：' + out);
});

test('多腿组合要逐条翻译而不是整串当一个键', () => {
  // `search.py` 用 `"+".join(srcs)` 拼腿名，`chat.js` 按 `+` 拆开逐条翻译。
  const out = renderText({ paper_id: 'p1', source: 'fts+meta_abstract', match: 'exact' });
  assert.ok(/全文关键词/.test(out), out);
  assert.ok(/仅标题\/摘要/.test(out), out);
  assert.ok(!/未登记/.test(out), '组合里有腿没翻译：' + out);
});