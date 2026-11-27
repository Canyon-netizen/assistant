/**
 * app/frontend/tests/papers_uncitable_badge.test.mjs
 *
 * 「无法引用」徽章：只有标题的记录必须**在列表里就看得出引用不了**。
 *
 * # 缺陷来源（2026-10-04 真机实测）
 *
 * 后端起在**当前源码**上、指向论文库副本（837 篇）时量到的：
 * 用户库里混着 3 条**测试夹具**（同一秒入库，meta 里
 * `stale_pdf_path` 指向 `/tmp/test_papers/`）：
 *
 *   Attention Is All You Need              1 块  摘要 0 字  年份 null
 *   Denoising Diffusion Probabilistic...   1 块  摘要 0 字  年份 null
 *   Dense Passage Retrieval for Open QA    1 块  摘要 0 字  年份 null
 *
 * 三条都**不是**「⚠️ 无正文」那一类（它们有块 ⇒ 那个徽章不亮），
 * 所以列表里看着完全正常：标题是真的，徽章是「仅片段」。
 *
 * 而实测一次真实提问「Transformer 的注意力机制为什么用点积？
 * 论文里怎么说的？」，返回的出处里就有「Attention Is All You Need」
 * 这条桩 —— 读者无从判断它是谁写的、哪一年、什么期刊。
 *
 * ⇒ 与「无正文」是**两个方向**的问题，必须分开：
 *     无正文   = 有元数据，但检索不到内容
 *     无法引用 = 有内容，但说不出这是什么文献
 *
 * 判据只认后端 `_summary` 已有的三个事实（authors / year / abstract），
 * 不新增字段、不在前端猜。
 *
 * 跑法：node app/frontend/tests/papers_uncitable_badge.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert';

import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();
assert.ok(P && typeof P.renderPaperItemHtml === 'function',
  'papers.js 必须能跑出 renderPaperItemHtml（判据要落在真执行上）');

// 真库里那三条夹具的**真实形状**（量自 /api/papers/{id}，不是编的）
const STUB = {
  id: 'b38f3c06358fef23',
  title: 'Attention Is All You Need',
  readable: true, fulltext_kind: 'chunks', chunk_count: 1,
  has_fulltext: false, source: 'manual',
  year: null, authors: [], abstract: '',
};

const render = (o) => P.renderPaperItemHtml(o, 0);

// ─────────────── 正向：必须标出来 ───────────────

test('无作者+无年份+无摘要 ⇒ 必须标「无法引用」', () => {
  const html = render(STUB);
  assert.ok(html.includes('无法引用'),
    '只有标题的记录在列表里必须看得出引用不了：' + html);
});

test('徽章要说清后果与出路', () => {
  const html = render(STUB);
  assert.ok(/title="[^"]*引用它时读者无从判断出处/.test(html),
    '要说清后果（读者判断不了出处）：' + html);
  // 指向**确实存在**的出路。本项目前端**故意没有**删除按钮
  // （papers.js:2970 明写原因：无鉴权、不可逆、无二次确认），
  // 所以不能说「点右上角删掉」——那是把人指到不存在的控件。
  assert.ok(/DELETE \/api\/papers\/\{id\}/.test(html),
    '出路必须是真的（这个项目没有删除按钮）：' + html);
});

// ─────────────── 反向：不该误伤 ───────────────

test('有作者 / 有年份 / 有摘要 任一 ⇒ 不许出现「无法引用」', () => {
  const cases = [
    ['有作者', { ...STUB, authors: ['Ashish Vaswani'] }],
    ['有年份', { ...STUB, year: 2017 }],
    ['有摘要', { ...STUB, abstract: 'The dominant sequence...' }],
    ['三者都有', { ...STUB, authors: ['A'], year: 2017, abstract: 'x' }],
  ];
  for (const [label, o] of cases) {
    const html = render(o);
    assert.ok(!html.includes('无法引用'),
      label + ' 的记录不该被标成无法引用：' + html);
  }
});

test('与「⚠️ 无正文」是两个方向，不许互相吞掉', () => {
  // 只有元数据、没内容 ⇒ 「无正文」，不是「无法引用」
  const noBody = render({
    ...STUB, authors: ['A'], year: 2020, abstract: 'x',
    readable: false, chunk_count: 0, fulltext_kind: 'none',
  });
  assert.ok(noBody.includes('无正文'), '0 块仍应标「无正文」：' + noBody);
  assert.ok(!noBody.includes('无法引用'),
    '有元数据就不是「无法引用」：' + noBody);

  // 反过来：那条夹具是「无法引用」，**不是**「无正文」
  assert.ok(!render(STUB).includes('无正文'),
    '1 块的记录不该被标成「无正文」，那是另一个问题');
});

test('老后端整组没给这三个键时不要满屏黄标', () => {
  // `readable` 有过同样的先例：老 .app 的摘要里没有它，
  // `!undefined` 为 true ⇒ 满屏论文都被标成「无正文」。
  // 「键不存在」是**不知道**，不是「没有」—— 不知道时不许判红。
  //
  // ⚠ 这一条第一版是**碰巧过的**：夹具里带着 `year: 2020`，
  // 所以它是靠年份才没亮标，根本没走到「键不存在」这条路。
  // 现在把年份也去掉，让它真的走那条路。
  const legacyRec = {
    title: 'Legacy Record', readable: true, chunk_count: 12,
    has_fulltext: false, source: 'arxiv',
  };
  // 自检走**输入对象**（第一版写成对渲染后的 HTML 用 `in`，
  // 而 `in` 用在字符串上会抛 TypeError —— 量错了对象）
  assert.ok(!('authors' in legacyRec) && !('year' in legacyRec)
            && !('abstract' in legacyRec),
            '夹具自检：这三个键确实都不存在');
  const html = render(legacyRec);
  assert.ok(!html.includes('无法引用'),
    '老后端没给作者/年份/摘要时不该全库亮黄标：' + html);
});
