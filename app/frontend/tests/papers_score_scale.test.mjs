/**
 * app/frontend/tests/papers_score_scale.test.mjs
 *
 * 守卫：`score` 徽章**必须把量纲说出来**（2026-10-06 真库实测）
 *
 * ## 背景
 * 真库 786 篇里 `score` 全部非空，但**量纲要分两种**：
 *
 *     0-1 分制  354 篇（DPR 知识卡的评测分）
 *     1-10 分制 430 篇
 *     恰好 1.0  2 篇 → 判不出档（后端给 `unknown`）
 *
 * 界面原来把两档**统一渲染成「评分 N」** ⇒ 同一列里 `0.8` 与 `9.0` 并排，
 * 而「9 比 0.8 高」这个直觉是**错的** —— 分制不同，数值根本不可比。
 *
 * ## 本文件钉三件事
 * ① `scoreLabel(score, scale)` 三态各自的说法
 * ② **判不出量纲时不许编分母、更不许默认按 0-1 渲染**（最关键的一条）
 * ③ 列表与详情**两处**渲染都取自这个纯函数（不许一处改了另一处没改）
 *
 * ## ② 为什么是本文件的核心
 * 「缺 `score_scale`」有两种修法：
 *     (a) 按 0-1 渲染（`相关度 0.8`）—— 界面上看着完整
 *     (b) 不加分母（`评分 0.8`）—— 界面上看着**不完整**
 * (a) 更好看，但它**编了一个量纲**：那个 1.0 在十分制里是最差分，
 * 渲染成「相关度 1.0」就是把最差说成完美。
 *
 * ⚠ 老后端（没有 `score_scale` 键）走的就是这条路 ——
 *   `d.score_scale` 读到 `undefined`，若函数里写 `scale === 'ratio'` 之外的
 *   兜底去猜一个，等于把「不知道」渲染成「可以」。
 *
 * 运行: node app/frontend/tests/papers_score_scale.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports, PAPERS_JS } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

const P = loadPapersExports();
const scoreLabel = P.scoreLabel;

/** 剥掉整行注释 —— 判据查「代码形态」时必须先剥，
 *  否则 docstring 里逐字引用旧写法会让这条判据恒红。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/[^\n]*/gm, '');
}
const PAPERS_CODE = stripComments(PAPERS_JS);

/** 这个标签有没有**声称**一个量纲？ */
function claimsScale(s) {
  return /相关度|\/\s*10/.test(String(s));
}

// ═════════════ 装置 ═════════════

test('scoreLabel 必须导出（判据不许退回切内联源码）', () => {
  assert.equal(typeof scoreLabel, 'function',
    'scoreLabel 没导出 —— 判据会退化成对两处渲染做正则匹配，那是守不住的');
  assert.match(PAPERS_JS, /scoreLabel:\s*scoreLabel/);
});

// ═════════════ ① 三态各自的说法 ═════════════

test('0-1 分制 → 「相关度 N」，且不得带十分制的分母', () => {
  const s = scoreLabel(0.8, 'ratio');
  assert.match(s, /相关度/);
  assert.match(s, /0\.8/);
  assert.ok(!/\/\s*10/.test(s), '0-1 分制渲染出了 / 10 分母：' + s);
});

test('1-10 分制 → 「评分 N / 10」，分母必须说出来', () => {
  const s = scoreLabel(9, 'ten');
  assert.match(s, /评分/);
  assert.match(s, /9/);
  assert.match(s, /\/\s*10/, '十分制不带分母 = 用户无从判断它是几分制：' + s);
});

test('unknown → 只说「评分 N」，**不加任何分母**', () => {
  /* 真库那两篇边界样本的形状（后端给 unknown）。 */
  const s = scoreLabel(1.0, 'unknown');
  assert.equal(s, '评分 1');
  assert.ok(!/\/\s*10/.test(s), '判不出量纲却给了 / 10 分母：' + s);
  assert.ok(!/相关度/.test(s), '判不出量纲却按 0-1 渲染：' + s);
});

// ═════════════ ② 判不出量纲时不许编（核心负控） ═════════════

test('**缺 scale 键**（老后端）不许默认按 0-1 渲染', () => {
  /* 这是本文件最关键的一条。
     `d.score_scale` 读到 `undefined` —— 那不是「是 0-1 分制」，
     而是「后端没说」。若这里 fallback 成 `相关度 N`，就是在编量纲。 */
  for (const missing of [undefined, null, '']) {
    const s = scoreLabel(1.0, missing);
    assert.ok(!/相关度/.test(s),
      '缺 scale 时默认按 0-1 渲染了（' + String(missing) + '）：' + s);
    assert.ok(!/\/\s*10/.test(s),
      '缺 scale 时编了十分制分母（' + String(missing) + '）：' + s);
  }
});

test('缺 scale 时输出与 unknown 档**完全一致**（不许有第三种说法）', () => {
  assert.equal(scoreLabel(1.0, undefined), scoreLabel(1.0, 'unknown'));
  assert.equal(scoreLabel(7, undefined), scoreLabel(7, 'unknown'));
});

test('未知 scale 值不许被当成已知档', () => {
  /* 后端将来加第四档时，老前端会读到它 —— 那时必须说「不知道」，
     而不是落到 ratio/ten 任一支。 */
  for (const s of ['hundred', 'RATIO', 'percent', 'ten ', 0, 1, true]) {
    const label = scoreLabel(1.0, s);
    assert.ok(!claimsScale(label),
      '未知 scale ' + JSON.stringify(s) + ' 被当成已知档了：' + label);
  }
});

test('后端说了算：前端不自己重算量纲', () => {
  /* `scoreLabel(0.8, 'ten')` 要照实渲染成十分制 —— 前端拿到什么档就说什么，
     自己按幅度重判一遍就是**第二套判档规则**，与后端分家的那天就会分家。 */
  assert.match(scoreLabel(0.8, 'ten'), /\/\s*10/);
  assert.match(scoreLabel(9, 'ratio'), /相关度/);
});

// ═════════════ ③ 值不许被悄悄丢掉 ═════════════

test('分数必须出现在文案里（不许丢掉数字只留标签）', () => {
  assert.match(scoreLabel(0.8, 'ratio'), /0\.8/);
  assert.match(scoreLabel(9, 'ten'), /9/);
  assert.match(scoreLabel(0.016393, 'ratio'), /0\.016393/);
});

test('没有分数就不该出现任何这一行', () => {
  /* ⚠ `[]` / `false` 也在列里：它们经 `Number()` 会变成 0，
     渲染成「相关度 0」= **把「不知道」渲染成「0 分」**。 */
  for (const v of [null, undefined, '', 'abc', NaN, {}, [], false, true]) {
    assert.equal(scoreLabel(v, 'ratio'), '', 'score=' + String(v) + ' 时不该有文案');
    assert.equal(scoreLabel(v, 'ten'), '');
  }
});

test('缺/坏不许崩（老后端、老缓存、坏 JSON 都会走到这里）', () => {
  for (const args of [[], [null, null], [undefined, undefined], [0, 'ratio']]) {
    assert.equal(typeof scoreLabel(...args), 'string');
  }
});

// ═════════════ ④ 两处渲染都取自这个纯函数 ═════════════

test('列表与详情两处分数徽章都必须走 scoreLabel', () => {
  const sites = PAPERS_CODE.match(/scoreLabel\(/g) || [];
  /* 减掉**定义**那一处。导出那行是 `scoreLabel: scoreLabel`，
     后面没有 `(`，本来就不在这个正则的命中里 ——
     第一版这里多减了 1，判据自己算错而报成「少了一处调用」。 */
  const callSites = sites.length - 1;
  assert.equal(callSites, 2,
    '期望列表 1 处 + 详情 1 处，实得 ' + callSites + ' 处调用：'
    + '少一处说明那处改回了自己的写法，多一处说明又新加了一处');
});

test('代码里不许再有「无条件拼评分」的旧写法', () => {
  /* 只查代码（剥过注释）。docstring 里逐字引用着旧写法是正常的。 */
  assert.ok(!/\?\s*'评分\s*'\s*\+/.test(PAPERS_CODE),
    '还有一处自己拼「评分」的写法 —— 那一处不知道量纲');
});

test('分数徽章的悬浮说明必须点明「跨档不可比」', () => {
  /* 徽章本身已经把两档区分开了，但这句是给「为什么两档长得不一样」的答案。
     少了它，用户只会以为同一个东西换了格式。 */
  const i = PAPERS_JS.indexOf('papers-badge-score');
  assert.ok(i > 0, '找不到分数徽章');
  const seg = PAPERS_JS.slice(Math.max(0, i - 700), i + 400);
  assert.match(seg, /不可|比较|量表/,
    '分数徽章没有说明两档为何不同');
});
// ═════════════ ⑤ 摘要腿的分数**不许**渲染成裸数字（2026-10-06） ═════════════
//
// 实测（补完 PMLR 6546 篇摘要后，查询「margin-based generalization bound
// voting classifiers」）：
//
//     #1  2608.15530v1  score=0.0164  src=fts            match=diffuse
//     ...
//     #13 pmlr:larsen26a score=0.0167 src=meta_abstract  match=abstract_only
//
// ⚠⚠⚠ `pmlr:larsen26a` 的分数**全场最高**（0.0167），却排在 0.0137 的
// 下面第 12 位 —— 因为 meta 腿是 `top = top + extra` **追加**在融合结果
// 之后的，**不按分数重排**。
//
// 而 `score` = 1/(60+i) 落在 0.0167→0.0139，RRF 融合分恰好也落在
// 0.013–0.017 ⇒ **两套不同量纲看起来像一套**。徽章上印「评分 0.0167」
// 就是在说谎：用户以为它在头部，实际沉在末尾。

test('meta_rank 那条必须说「第几位」，不许印裸小数', () => {
  const s = scoreLabel(0.0167, undefined, 'meta_rank', 1);
  assert.match(s, /第\s*1\s*位/, '没有说名次：' + s);
  // ⚠ 核心：那个跨量纲的小数**不许**出现在文案里
  assert.ok(!/0\.0167/.test(s), '把跨量纲的裸分数印出来了：' + s);
  assert.ok(!/^评分\s/.test(s), '还在用「评分 N」的说法：' + s);
});

test('meta_rank 读不到时**宁可不说**，也不印裸分数', () => {
  // ⚠ 名次也拿不到 ⇒ 显示一个 0.0167 比不显示更糟
  for (const bad of [null, undefined, 0, NaN, '']) {
    const s = scoreLabel(0.0167, undefined, 'meta_rank', bad);
    assert.equal(s, '', '名次=' + String(bad) + ' 时仍输出了：' + s);
  }
});

test('非 meta_rank 那条的老行为一个字都不能变', () => {
  assert.equal(scoreLabel(0.8, 'ratio'), '相关度 0.8');
  assert.equal(scoreLabel(9, 'ten'), '评分 9 / 10');
  assert.equal(scoreLabel(1.0, undefined), '评分 1');
  assert.equal(scoreLabel(1.0, 'unknown'), '评分 1');
});

test('两处调用都必须把 score_basis 与 meta_rank 传进去', () => {
  // ⚠ 传了 basis 却漏了 rank ⇒ 徽章会**整条空掉**（比显示错数字更糟）
  // ⚠ `[^)]*` 只截到 `scoreLabel(` 处，**抓不到前面的 `function` 关键字**
  //   ⇒ 拿不到就直接**减掉定义那一处**（与本文件 ④ 同一口径）
  const calls = PAPERS_CODE.match(/scoreLabel\([^)]*\)/g) || [];
  assert.ok(calls.length >= 1, '一条调用都没抓到');
  const body = calls.slice(1);        // 去掉定义
  assert.equal(body.length, 2, '期望 2 处调用，实得 ' + body.length);
  for (const c of body) {
    assert.match(c, /score_basis/, '没传 score_basis：' + c);
    assert.match(c, /meta_rank/, '没传 meta_rank：' + c);
  }
});
