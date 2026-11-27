/**
 * app/frontend/tests/papers_badge_and_score_label.test.mjs
 *
 * 被测对象：两个**新抽出来的纯函数**（2026-10-03）
 *
 *   ① `fulltextBadge(d)`  —— papers.js，「有全文 / 仅片段 / 仅卡片」三态
 *   ② `scoreMeta(src)`    —— chat.js，引用弹窗里的分数标签
 *
 * ## ① 为什么徽章必须三态
 * 徽章原来写的是 `d.has_fulltext ? '有全文' : '仅卡片'`，而**按钮**的门控
 * 用的是 `paperReadable(d)`。两个判据语义不同：
 *   has_fulltext  「有一个 .txt 全文文件」（还要不是抓取残骸）
 *   readable      「有**任何**可读的东西」（.txt，或能从 chunks 重组）
 * ⇒ 同一屏上两个元素互相打架：徽章写「仅卡片」、下面却渲染出「看全文」按钮。
 *
 * 真库实测（父会话，2026-10-03，只读扫 837 篇）：
 *     has_fulltext=True  readable=True  kind=txt     → 833 篇
 *     has_fulltext=False readable=True  kind=chunks  →   4 篇  ← 徽章在撒谎
 * 而这 4 篇里有 **Attention Is All You Need**（`paper_deep_read` 的默认论文）
 * 与 **Dense Passage Retrieval**（`literature_map` 的默认方向）
 * —— 正是新用户最可能打开的那两篇。
 *
 * 讽刺之处：按钮门控那段代码的注释**自己就写着**「库里有全文，界面说没有」
 * ⇒ 2026-10-01 修了**按钮**、漏了**徽章**。同屏两个判据必须同源。
 *
 * ## ② 为什么不能叫「相似度」
 * `src.score` 来自 `chat.py` 透传的 `PaperRetriever` 结果，最终值是
 * **`rrf_fuse(...)` 的名次融合分**（`indexer/search.py`），不是相似度 ——
 * **有没有向量腿都一样**（向量腿内部算了余弦，但在 rrf_fuse 里被覆盖）。
 * 父会话实测：库里 `embedded: 0`（一个向量都没有）时
 *     retrieve('注意力机制', top_k=4) → 0.016393 / 0.016129 / …
 *     source 全是 "fts"
 * 排第一的 0.016393 会被读成「只有 1.6% 相似」—— 而它其实是第一名。
 * 数字没被伪造，**谎报的是这个标签所声称的测量**。
 *
 * ## ③ 本文件第一版 9 条红，**三处全是判据自己的错**，产品一处没错
 * 记在这里是因为这三种失守形态都会再犯：
 *
 *   (a) **切出来的两个函数不在同一作用域** —— `fulltextBadge` 内部调
 *       `paperReadable`，两个 `new Function` 各装一个 ⇒ ReferenceError，
 *       6 条红里 5 条是这个。本文件改成把 `paperReadable` 当参数注入。
 *       只有走不到第二个 `if` 的那条（有 .txt 时提前 return）才会「绿」——
 *       **一个恰好绕过依赖的用例，会把作用域错误伪装成通过**。
 *
 *   (b) **拿「文档里写着旧代码」当「旧代码还在」** —— `fulltextBadge` 的
 *       docstring 里**逐字引用了被替换掉的那句** `d.has_fulltext ? … : …`，
 *       「源码里还有没有旧写法」这条判据因此恒红。判据改成剥掉行注释后再找。
 *       ⇒ 判据查「代码形态」时必须先剥注释，否则改一次注释就假红一次。
 *
 *   (c) **朴素的反向正则不认识诚实的否定句** —— 文案是
 *       「这是名次**不是相似度**」，`!/相似度/` 判它撒谎。
 *       ⇒ 「不得自称 X」不能写成 `!/X/`，得先把「不是 X」这种否定摘掉。
 *       这与判据里不能有「阈值凭记忆写」是同一族：负向断言天然带反向漏洞。
 *
 * 运行: node app/frontend/tests/papers_badge_and_score_label.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');
const CHAT_JS = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

/** 从源码里切出一个函数（含它花括号内的全部内容）。 */
function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '源码里找不到 ' + sig);
  let i = src.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

/**
 * 剥掉注释，只留代码。
 *
 * 只剥**整行都是注释**的行（本仓的注释都是缩进后 `//` 起头），
 * 不做行内字符串/正则感知 —— 那样引号与转义层会多出一整层出错面，
 * 而本文件只需要分辨「这句是注释还是代码」。
 * 已知保留：`https://…` 这类行内 `//` 不受影响（它们不在行首）。
 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/[^\n]*/gm, '');
}

const PAPERS_CODE = stripComments(PAPERS_JS);
const CHAT_CODE = stripComments(CHAT_JS);

// ⚠️ 必须**同一个作用域**：fulltextBadge 内部依赖 paperReadable（见头注 (a)）
const paperReadable = new Function(
  'return ' + cutFn(PAPERS_JS, 'function paperReadable(')
    + '; return paperReadable;')();
const fulltextBadge = new Function(
  'paperReadable',
  'return ' + cutFn(PAPERS_JS, 'function fulltextBadge(')
    + '; return fulltextBadge;')(paperReadable);
const scoreMeta = new Function(
  'return ' + cutFn(CHAT_JS, 'function scoreMeta(')
    + '; return scoreMeta;')();

/**
 * 这个字符串有没有**声称**相似度？
 *
 * 「不是相似度」是诚实的否定句，不算声称（见头注 (c)）。
 * 而 `'相似度 0.016393（其实是名次不是相似度）'` 剥掉否定句后**还剩**
 * 「相似度 0.016393」⇒ 判为撒谎，正是我们要抓的那种形态。
 */
function claimsSimilarity(s) {
  return /相似度/.test(String(s).split('不是相似度').join(''));
}

// ═════════════ ① 装置：两个纯函数必须真的导出 ═════════════

test('两个纯函数必须从模块导出（判据不许再靠切源码）', () => {
  assert.match(PAPERS_JS, /fulltextBadge:\s*fulltextBadge/,
    'fulltextBadge 没导出 —— 判据会退回「切内联源码 + 正则」那种守不住的形态');
  assert.match(CHAT_JS, /^\s*scoreMeta,\s*$/m, 'scoreMeta 没导出');
});

// ═════════════ ② fulltextBadge：三态 ═════════════

test('有 .txt 全文文件 → 有全文', () => {
  assert.equal(fulltextBadge({ has_fulltext: true, readable: true, fulltext_kind: 'txt' }),
    '有全文');
});

test('没有 txt 但能从 chunks 重组 → 仅片段（不是「仅卡片」）', () => {
  /* 真库里那 4 篇的形状。旧写法在这里输出「仅卡片」，
     而同一个页面的「看全文」按钮却渲染出来了 —— 自相矛盾。 */
  const d = { has_fulltext: false, readable: true, fulltext_kind: 'chunks',
              chunk_count: 2 };
  assert.equal(fulltextBadge(d), '仅片段');
});

test('两处门控必须一致：徽章说能读 ⇒ 按钮也要渲染', () => {
  /* 这条是本次修复的**核心不变量**：同屏两个元素不许说两套话。
     注意 `fulltextBadge` 调的就是 `paperReadable` 本身，
     所以这条同时钉住「徽章不许另起一套判据」。 */
  const cases = [
    { has_fulltext: true, readable: true, fulltext_kind: 'txt', chunk_count: 12 },
    { has_fulltext: false, readable: true, fulltext_kind: 'chunks', chunk_count: 2 },
    { has_fulltext: false, readable: false, fulltext_kind: 'none', chunk_count: 0 },
    // 老后端没有 readable 键：退回 chunk_count 这条独立证据
    { has_fulltext: false, fulltext_kind: 'chunks', chunk_count: 5 },
    { has_fulltext: false, fulltext_kind: 'none', chunk_count: 3 },
  ];
  for (const d of cases) {
    const canRead = paperReadable(d);
    const label = fulltextBadge(d);
    if (canRead) {
      assert.notEqual(label, '仅卡片',
        '能读却标成「仅卡片」，而「看全文」按钮照样会渲染：' + JSON.stringify(d));
    } else {
      assert.equal(label, '仅卡片', JSON.stringify(d));
    }
  }
});

test('既没有文件也没有块 → 仅卡片', () => {
  assert.equal(fulltextBadge({ has_fulltext: false, readable: false, chunk_count: 0 }),
    '仅卡片');
});

test('徽章文案不许露内部字段（枚举值/键名）', () => {
  for (const d of [{ has_fulltext: true, readable: true, fulltext_kind: 'txt' },
                   { has_fulltext: false, readable: true, fulltext_kind: 'chunks' },
                   { has_fulltext: false, readable: false }]) {
    const label = fulltextBadge(d);
    assert.ok(!/chunks|fulltext_kind|has_fulltext|true|false/.test(label),
      '徽章漏了内部字段：' + label);
  }
});

test('缺字段/空对象不许崩', () => {
  assert.equal(typeof fulltextBadge(undefined), 'string');
  assert.equal(typeof fulltextBadge(null), 'string');
  assert.equal(typeof fulltextBadge({}), 'string');
});

test('列表与详情两处徽章的文字都必须取自这个纯函数', () => {
  /* 判据查的是**代码**，所以先剥注释 —— docstring 里逐字引用着旧写法（头注 (b)）。 */
  assert.ok(!/has_fulltext\s*\?\s*'[^']*有全文[\s\S]{0,40}?仅卡片/.test(PAPERS_CODE),
    '代码里还有一刀切的旧写法（注释不算）');
  const sites = PAPERS_CODE.match(/esc\(fulltextBadge\(/g) || [];
  assert.equal(sites.length, 2,
    '期望列表 1 处 + 详情 1 处两处徽章，实得 ' + sites.length + ' 处：'
    + '少一处说明那处徽章改回了自己的判据，多一处说明又新加了一处');
});

// ═════════════ ③ scoreMeta：分数标签 ═════════════

test('关键词检索时不得自称「相似度」', () => {
  /* 真库 embedded=0，score=0.016393 是 rrf 名次，排第一。 */
  const s = scoreMeta({ score: 0.016393, source: 'fts' });
  assert.ok(!claimsSimilarity(s), '仍把名次分说成相似度：' + s);
  assert.match(s, /排序分/);
});

test('有向量腿时也不得自称「相似度」', () => {
  /* 向量腿内部确实算了余弦，但那个值在 rrf_fuse 里被名次分覆盖了 ——
     所以「按有没有向量来改标签」本身也是错的。 */
  const s = scoreMeta({ score: 0.0345, source: 'vector+fts' });
  assert.ok(!claimsSimilarity(s), s);
  assert.match(s, /融合排序分/);
});

test('标签必须明说「不是相似度」，不能只靠「排序分」三个字', () => {
  /* 单独一条，因为它是**独立的产品要求**：
     0.016393 会被读成 1.6%。「排序分」能挡住大部分误读，
     但把话说明白才不依赖用户自己脑补 —— 少了这句就是措辞退化，
     不是实现错了，所以失败信息里写清为什么要求它。 */
  for (const src of [{ score: 0.016393, source: 'fts' },
                     { score: 0.0345, source: 'vector+fts' }]) {
    assert.match(scoreMeta(src), /不是相似度/,
      '缺了明说的这句，0.016393 会被读成「只有 1.6% 相似」：' + scoreMeta(src));
  }
});

test('分数必须出现在文案里（不能悄悄丢掉）', () => {
  assert.match(scoreMeta({ score: 0.016393, source: 'fts' }), /0\.016393/);
});

test('没有分数就不该出现任何这一行', () => {
  assert.equal(scoreMeta({ source: 'fts' }), '');
  assert.equal(scoreMeta({ score: null, source: 'fts' }), '');
  assert.equal(scoreMeta({ score: '', source: 'fts' }), '');
  assert.equal(scoreMeta(undefined), '');
  assert.equal(scoreMeta(null), '');
});

test('source 缺失时按「没有向量腿」处理而不是崩', () => {
  const s = scoreMeta({ score: 0.02 });
  assert.ok(s.length > 0, '空文案会让有分数的结果看不出排第几');
  assert.ok(!claimsSimilarity(s), s);
  assert.match(s, /0\.02/);
});

// ═════════════ ④ 摘要腿不许印跨量纲的裸分数（2026-10-06） ═════════════
//
// ⚠⚠⚠ **本文件上一轮（2026-10-03）在这条上给了相反的结论**，本轮推翻。
// 当时的 docstring 写：
//   「`references_section` 不用改：实测它的 score 是 `0.016667 = 1/60`
//     那套名次，是**有效的名次**，照常渲染就是诚实的。」
//
// **那个理由不成立**，三条：
//   ① `1/(60+i)` 是名次的**变换函数**，用户看到的是 `0.0167` 这个小数，
//      **不是名次**；
//   ② 它与 RRF 融合分**并排出现在同一屏**，而 RRF 分恰好也落在 0.013–0.017
//      ⇒ 两套不同量纲看起来像一套；
//   ③ 实测：`pmlr:larsen26a` 分数 0.0167 **全场最高**，却排在 0.0137 的
//      下面第 12 位（meta 腿是 `top = top + extra` 追加的，不重排）。
//      印一个跨量纲的裸数字，就是在说谎。

const META = { score: 0.016667, score_basis: 'meta_rank', meta_rank: 1,
               source: 'meta_abstract', match: 'abstract_only' };

test('meta_rank 那条只说名次，不印裸分数', () => {
  const s = scoreMeta(META);
  assert.match(s, /第\s*1\s*位/, '没有说名次：' + s);
  assert.ok(!/0\.0166/.test(s), '把跨量纲的裸分数印出来了：' + s);
  assert.ok(!/^排序分/.test(s), '还在用「排序分 N」的说法：' + s);
});

test('meta_rank 读不到名次时**宁可不说**', () => {
  for (const bad of [null, undefined, 0, -1, NaN, 'x']) {
    const s = scoreMeta(Object.assign({}, META, { meta_rank: bad }));
    assert.equal(s, '', 'meta_rank=' + String(bad) + ' 时仍输出了：' + s);
  }
});

test('非摘要腿的老行为一个字都不能变', () => {
  assert.match(scoreMeta({ score: 0.02, source: 'fts' }), /0\.02/);
  assert.match(scoreMeta({ score: 0.02, source: 'vector' }), /0\.02/);
  assert.equal(scoreMeta({ score: null, source: 'fts' }), '');
  // ⚠ overview 那条优先级**不变**：它连分数都不是，说的是「不按相关度排」
  assert.match(scoreMeta({ score: 0.0, match: 'overview', source: 'chunks' }),
    /不是按相关度排/);
});

test('scoreMeta 必须给摘要腿单独一条，不许复用「排序分」那句', () => {
  // ⚠ 只看输出不够 —— 有人可能改文案让测试红一次再改回去。
  //   这条钉住**代码里存在一条读 score_basis 的独立分支**。
  assert.match(CHAT_CODE, /score_basis\s*\)\s*===\s*['"]meta_rank['"]/,
    '代码里没有针对 meta_rank 的分支');
  assert.match(CHAT_CODE, /meta_rank/, '代码里根本没读 meta_rank');
  // ⚠ 而且必须**先判名次合法性再拼文案** —— 只判 `!== null` 会让
  //   `meta_rank=0` 渲染成「第 0 位」（第一版真这么写，被判据抓到过）
  assert.match(CHAT_CODE, /r\s*<\s*1/,
    '没有校验名次 ≥ 1：0 不是合法名次');
});
