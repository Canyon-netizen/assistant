/**
 * app/frontend/tests/papers_honest_empty_and_counts.test.mjs
 *
 * 两处「把『不知道』说成『没有』」的修复判据（2026-10-03）
 *
 * ## ① 摘录面板：读取失败时不许顺带渲染「你一条都没有」
 *
 * `renderExcerptPanel` 原来对 `excerptsLoading` / `excerptsError`
 * 都只是 `h += ...`，**没有提前返回**，读完继续往下拼
 * `excerptListHtml(o.excerpts, {})`。而 `o.excerpts` 在读取失败时
 * 一直是 `null`（`catch` 只设 `excerptsError`），进 `excerptListHtml`
 * 就是 `rows = []` ⇒ 空态。于是用户同一屏上同时看到：
 *
 *     ⚠ 读取摘录：<真实原因>          ← 诚实的那半
 *     还没有摘录。读到关键段落时…       ← 谎报「你一条都没有」
 *
 * 这不是「少了个错误提示」（提示本来就有），是**两个互相矛盾的结论并列**。
 * 对用户意味着完全不同的下一步：重试 vs 去记一条。
 * 同族：`/api/chat/status` 与 `monitor.health()` 曾在同一份 JSON 里
 * 一个说 LLM 可用一个说 ollama 没装；摘录面板是它的界面版本。
 *
 * ## ② 统计行：字段缺失渲染成「—」，不是 0
 *
 * 原来写的是 `stats.chunks || 0` / `stats.with_fulltext || 0`。
 * 而**同一个函数**里 `embedded` 缺失 → `检索 —`、`sources` 缺失 → `—`、
 * `year_range` 缺失 → `—`，唯独这两个回落成 0。
 * 关键在于这不是假想状态：`renderStatsLineHtml` 开头就在防
 * 「响应不是预期形状」（`degraded` 与 `typeof stats.papers !== 'number'`），
 * 字段缺失是这条路上**设计上会发生**的。
 *
 * ⚠ 但「缺失 → —」不等于「0 → —」：真的 0 块必须显示 0。
 * 这两件事长得不一样，本文件两组用例分别钉住。
 *
 * 运行: node app/frontend/tests/papers_honest_empty_and_counts.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports, PAPERS_JS } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_CODE = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8')
  .replace(/^[ \t]*\/\/[^\n]*/gm, '');   // 查代码形态前先剥注释

const P = loadPapersExports();

/** 一个「打开了一篇论文全文」的摘录面板状态。 */
function lib(over) {
  return Object.assign({
    detailId: 'p1', excerpts: [], excerptsLoading: false, excerptsError: '',
    excerptDraft: '', excerptSaving: false, excerptSaved: '', ftName: '2. Method',
  }, over || {});
}

/** 只把 `stats` 形状里我们关心的字段补齐，其余按后端真形状给。 */
function stats(over) {
  return Object.assign({
    papers: 837, chunks: 51958, with_fulltext: 833, embedded: 0,
    sources: { dpr: 837 }, year_range: [2018, 2023], db_size_bytes: 41943040,
  }, over || {});
}

// ═════════════ 装置 ═════════════

test('判据要落在真执行的代码上，两个函数都得导出', () => {
  assert.equal(typeof P.renderExcerptPanel, 'function', 'renderExcerptPanel 没导出');
  assert.equal(typeof P.renderStatsLineHtml, 'function', 'renderStatsLineHtml 没导出');
});

// ═════════════ ① 摘录面板 ═════════════

test('读取失败：渲染错误横幅，但**不许**再渲染「你一条都没有」', () => {
  const html = P.renderExcerptPanel(lib({ excerpts: null, excerptsError: '读取摘录：网络错误' }));
  assert.match(html, /excerpt-error/, '错误横幅不见了 —— 提示本来就有，别改丢');
  assert.doesNotMatch(html, /还没有摘录/,
    '读取失败时渲染空态，是在断言「你一条都没有」：' + html);
});

test('读取中：同样不许渲染空态', () => {
  const html = P.renderExcerptPanel(lib({ excerpts: null, excerptsLoading: true }));
  assert.match(html, /excerpt-loading/);
  assert.doesNotMatch(html, /还没有摘录/);
});

test('读取失败时计数显示「—」而不是 0 条', () => {
  const html = P.renderExcerptPanel(lib({ excerpts: null, excerptsError: '炸了' }));
  assert.match(html, /—<\/span>|— 条/, html);
  assert.doesNotMatch(html, /0 条/, '读不到就显示 0 条 = 断言「你一条都没有」：' + html);
});

test('读取失败时仍要保留写入路径（这是本次修复的刻意边界）', () => {
  /* 为什么单独钉：修法可以是「有错就整个面板 return 掉」，
     那样两条空态断言照样绿 —— 但读列表失败时用户就连记新摘录都不行了，
     而写入根本不依赖读取结果。守卫要防的是「顺手把功能一起删了」。 */
  const html = P.renderExcerptPanel(lib({ excerpts: null, excerptsError: '炸了' }));
  assert.match(html, /data-excerpt-input/, '读失败时输入框没了');
  assert.match(html, /data-act="excerpt-save"/, '读失败时保存按钮没了');
});

test('成功读到空数组：空态**必须照常渲染**（别把修复做成「永远不显示空态」）', () => {
  const html = P.renderExcerptPanel(lib({ excerpts: [] }));
  assert.match(html, /还没有摘录/,
    '真的没有摘录时反而不给空态，用户会以为面板坏了');
});

test('成功读到数据：渲染列表且不带任何错误痕迹', () => {
  const html = P.renderExcerptPanel(lib({ excerpts: [{ text: '核心贡献', paper_exists: true }] }));
  assert.match(html, /核心贡献/);
  assert.match(html, /1 条/);
  assert.doesNotMatch(html, /excerpt-error|excerpt-loading|还没有摘录/);
});

test('判据本身不靠源码正则 —— 三态必须都能靠真执行触发', () => {
  /* 逐一确认装置真的能造出这三种状态：造不出来的话，
     上面几条要么恒红要么恒绿，都是装置的问题不是产品的问题。 */
  const shapes = {
    '读取中': lib({ excerpts: null, excerptsLoading: true }),
    '读取失败': lib({ excerpts: null, excerptsError: '炸了' }),
    '成功空': lib({ excerpts: [] }),
    '成功有': lib({ excerpts: [{ text: 'x', paper_exists: true }] }),
  };
  const seen = new Set();
  for (const [name, o] of Object.entries(shapes)) {
    const html = P.renderExcerptPanel(o);
    if (/excerpt-loading/.test(html)) seen.add('loading');
    if (/excerpt-error/.test(html)) seen.add('error');
    if (/还没有摘录/.test(html)) seen.add('empty');
    if (/<li|核心贡献|x<\/|data-anchor/.test(html) || html.includes('excerpt-list')) seen.add('list');
  }
  assert.deepEqual([...seen].sort(), ['empty', 'error', 'list', 'loading'],
    '装置造不出全部四种形态，上面几条的结论都不可信');
});

// ═════════════ ② 统计行 ═════════════

test('chunks 缺失 → 「— 块」，不是「0 块」', () => {
  const html = P.renderStatsLineHtml(stats({ chunks: undefined }));
  assert.doesNotMatch(html, /0 块/, '缺失渲染成 0 块 = 断言库里没有块：' + html);
  assert.match(html, /— 块/);
});

test('with_fulltext 缺失 → 「— 篇有全文」，不是「0 篇有全文」', () => {
  const html = P.renderStatsLineHtml(stats({ with_fulltext: undefined }));
  assert.doesNotMatch(html, /0 篇有全文/, html);
  assert.match(html, /— 篇有全文/);
});

test('真的 0 块 / 0 篇有全文：必须照实显示 0', () => {
  /* 「缺失 → —」和「0 → —」是两回事。真有 0 块就写 0，
     混淆两者等于把「读不到」也一起吞了。 */
  const html = P.renderStatsLineHtml(stats({ chunks: 0, with_fulltext: 0 }));
  assert.match(html, /0 块/, '真的 0 块被显示成 —：' + html);
  assert.match(html, /0 篇有全文/, '真的 0 篇有全文被显示成 —：' + html);
});

test('缺字段不许泄漏出 undefined / NaN / null 字面量', () => {
  const html = P.renderStatsLineHtml(stats({ chunks: undefined, with_fulltext: null }));
  assert.doesNotMatch(html, /undefined|NaN|块 · null/,
    '缺失字段把内部值漏到界面上了：' + html);
});

test('与同一函数里 embedded 的处理保持一致（缺 → —，0 → 关键词检索）', () => {
  const missing = P.renderStatsLineHtml(stats({ embedded: undefined }));
  assert.match(missing, /检索 —/, 'embedded 缺失的处理变了：' + missing);
  const zero = P.renderStatsLineHtml(stats({ embedded: 0 }));
  assert.match(zero, /关键词检索/);
});

test('字段全部齐全时数字一个都不许丢', () => {
  const html = P.renderStatsLineHtml(stats());
  /* 来源那一项断言的是**显示标签**（`sourceLabel('dpr')` → `DPR`）而不是
     原始键名 —— 键名本就不该出现在界面上。 */
  for (const want of ['837 篇', '51958 块', '833 篇有全文', 'DPR 837', '2018–2023']) {
    assert.ok(html.includes(want), '统计行丢了 ' + want + '：' + html);
  }
});

test('非数字不许被静默强转（字符串 / 布尔都不是「块数」）', () => {
  /* `typeof v === 'number'` 而不是 `v != null && isFinite(v)`：
     后者对 `'51958'` 和 `true` 都会给出「51958」「1」——
     把一个**类型不对**的字段显示成正常计数，正是这个函数在治的那类假绿灯。
     形状异常时宁可显示「—」。 */
  for (const bad of ['51958', true, {}, [], '0']) {
    const html = P.renderStatsLineHtml(stats({ chunks: bad }));
    assert.match(html, /— 块/, JSON.stringify(bad) + ' 被显示成了计数：' + html);
  }
});

test('`|| 0` 这种回落不许再回来（查代码，不查运行值）', () => {
  /* 运行值查不出来 —— 上面几条靠喂 undefined 才触发得到，
     而真实后端正常都带这两个字段 ⇒ 只跑真实数据永远碰不到。
     所以这条是静态守卫，钉住那个具体写法。 */
  assert.doesNotMatch(PAPERS_CODE, /stats\.(chunks|with_fulltext)\s*\|\|\s*0/,
    '统计行又用 `|| 0` 回落了：缺失会再次被渲染成 0');
});
