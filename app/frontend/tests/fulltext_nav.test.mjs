#!/usr/bin/env node
// app/frontend/tests/fulltext_nav.test.mjs
//
// 守卫：全文视图里那排**小节导航**不能把 813 个按钮全铺出来。
//
// 缺陷（2026-10-02 父会话对真库 837 篇实测）
// --------------------------------------------
// `app/frontend/js/papers.js` 的 `renderServerSections()` 把后端返回的
// `sections` 无条件 map 成按钮：
//
//     '<div class="papers-ft-nav">' + '<button …>整篇</button>' +
//       names.map(每个小节一个 button).join('') + '</div>'
//
// 真库规模：全库 15734 个小节按钮，>20 节的论文 300 篇，>50 节的 21 篇，
// 最多的 `2608.00133v1` 有 **813** 个（其实是一整本书的目录级标题：
// `Who this book is for` / `How the book is organized` …）。
// CSS（papers.css）当时只有 `display:flex; flex-wrap:wrap`，没有折叠。
// ⇒ 813 个按钮把正文顶到几屏之后。
//
// 修法：照抄同一文件 facets 侧栏已有的「前 N 个 + 全部 N 个 ▾ / 收起 ▴」
// 模式（papers.js 的 `FACET_TOP_N` + `data-act="facets-more|facets-less"`），
// 展开/收起只改 `_lib.ftNavAll` 再重画，**不重发 `?section=`**。
//
// ## 为什么判据落在真跑上，而不是源码文本匹配
//
// 本项目吃过这个亏：一条 `assert.ok(SRC.includes("checkHealth('health-results')"))`
// 被**注释里同一行字**满足 —— 断言测的是散文不是代码。
// 所以这里把 `renderServerSections` 从 papers.js 里**切出来真跑**
// （`new Function` + 注入 `mdBlock` / `esc` / `FT_CHUNK_CHARS`），
// 测的是真实实现的输出 HTML。改坏实现 ⇒ 这里立刻红。
//
// 运行：node --test app/frontend/tests/fulltext_nav.test.mjs
//      node app/frontend/tests/fulltext_nav.test.mjs

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const PAPERS_SRC = readFileSync(PAPERS_JS, 'utf8');

/**
 * 加载 papers.js **整个文件**并取 window.Papers 导出面。
 * papers.js 是 IIFE，无顶层 DOM 副作用（DOM 操作都在 boot() 里，由
 * document.addEventListener 触发），传 document=undefined 即跳过 boot()。
 * 做法与 app/frontend/tests/papers_ui.test.mjs 相同（那个文件已验证可行）。
 * 用途：测**跨函数的接线**（opts 透传），那种判据没法靠切片段得到。
 */
function loadPapers() {
  const { escapeHtml, notifyToast } = getUtilExports();
  const P = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${PAPERS_SRC}\n;return window.Papers;`)({}, undefined, undefined, console, escapeHtml, notifyToast);
  assert.ok(P, 'papers.js 没有挂出 window.Papers');
  return P;
}

// ── 把 renderServerSections 从 papers.js 里切出来 ──────────────────
//
// ⚠ 切点必须在 `function` 关键字上，不能是 `renderServerSections` 这个名字：
//   注释里也提到了这个名字，从那里切会得到一个语法不完整的片段。
function cutRenderServerSections() {
  const i = PAPERS_SRC.indexOf('function renderServerSections(');
  assert.ok(i > 0, 'papers.js 里找不到 function renderServerSections(');
  // 下一个顶层函数；用它当右边界，拿到的是**恰好这一个**函数体
  const j = PAPERS_SRC.indexOf('function renderResultsHtml(', i);
  assert.ok(j > i, '找不到 renderServerSections 之后的下一个顶层函数');
  return PAPERS_SRC.slice(i, j);
}

/** 按 `function <name>(` … `function <next>(` 切一段出来。 */
function cutBetween(name, next) {
  const i = PAPERS_SRC.indexOf(`function ${name}(`);
  assert.ok(i > 0, `papers.js 里找不到 function ${name}(`);
  const j = PAPERS_SRC.indexOf(`function ${next}(`, i);
  assert.ok(j > i, `找不到 ${name} 之后的 ${next}`);
  return PAPERS_SRC.slice(i, j);
}

// 与 papers.js 内部同款的转义（papers.js:148 `function esc`）。
// 这里重写一份而不是引用文件里的：切出来的片段只能看到注入进来的符号。
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}
const mdBlock = (text) => '<div class="md">' + String(text == null ? '' : text) + '</div>';
const FT_CHUNK_CHARS = 40000;

// papers.js 里的折叠阈值。判据跟着实现走：这里**从源码读** FACET_TOP_N，
// 而不是把 10 抄死 —— 否则改阈值时这些用例会静默失去意义。
// renderServerSections 复用了它（与 facets 侧栏同一个阈值），所以要注入。
const FACET_TOP_N = Number((/var FACET_TOP_N = (\d+);/.exec(PAPERS_SRC) || [])[1]);
assert.ok(Number.isFinite(FACET_TOP_N), 'papers.js 里读不到 var FACET_TOP_N = <数字>');

// renderServerSections 现在还会记下「本次真正铺在屏幕上的那段」
// （`_lib.ftFindScope`）好让全文内查找按真实范围计数/措辞 —— 见
// fulltext_find.test.mjs。**照实把这两个依赖注入**，别把断言改松：
// 注入的是真实现（从 papers.js 切出来），不是桩。
const _lib = {};
// ⚠ 2026-10-04：ftScopeLabel 新增了对 isSectionView 的**真依赖**（节/全文口径），
//   这里原先没切它 ⇒ ReferenceError。修法是把它切出来一起注入 ——
//   注入的是真实现，不是桩；把产品里那句拿掉就等于退回「一律说全文」。
//
// ⚠ 右边界为什么是 `ftEsc` 而不是 `fulltextHeadLabel`：
//   `renderFulltextHtml` 不只调 isSectionView，还调 `fulltextHeadLabel`。
//   第一版切到 `fulltextHeadLabel` 为止（只拿到 isSectionView 一个）⇒
//   那条真跑 renderFulltextHtml 的判据报 `fulltextHeadLabel is not defined`。
//   ⇒ 这里切**整段** isSectionView…ftEsc（isSectionView / fulltextHeadLabel /
//   hasFulltextLink / truncNote / currentSectionLabel / splitFulltextSections /
//   paperReadable / fulltextBadge 共 8 个）。
//   这 8 个是**自足的**（只互相引用 + 用 JS 内建），不碰任何注入参数名，
//   所以整段切进来不会遮蔽 mdBlock / esc / _lib 等等 ——
//   那个坑（切太宽把 FACET_TOP_N 遮蔽掉）见上面 :470 的注释。
const isSectionViewSrc = cutBetween('isSectionView', 'ftEsc');
const isSectionView = new Function(
  isSectionViewSrc + '\nreturn isSectionView;')();
const ftScopeLabelSrc = isSectionViewSrc
  + cutBetween('ftScopeLabel', 'ftFindStats');
const ftScopeLabel = new Function(ftScopeLabelSrc + '\nreturn ftScopeLabel;')();

// ⚠⚠ 2026-10-07 补 `chunksRebuildNote`：`renderServerSections` 里那句
//   「本文全文由 N 个片段重建 / 重叠已消解」被抽成了共用函数
//   （原来这里和整篇兜底路径各抄一份，抄漏的那份让 `source=chunks`
//   的论文在兜底路径上看不到这条标注）。
//
//   ⇒ 本装置靠**手工维护的依赖注入清单**，每加一个依赖就得同步加一行，
//     忘了就是 10 条 `ReferenceError: chunksRebuildNote is not defined`。
//     本轮就这样撞了一次。
// ⚠ 这里切**真的实现**而不是塞一个返回空串的替身：
//   替身会让「那条标注到底长什么样」变成不在覆盖范围内的事，
//   而本文件下面有用例断言 `render()` 的输出。
// ⚠ 声明必须在下面那次 `new Function` **之前** —— `const` 是 TDZ，
//   写在后面会拿到 `Cannot access before initialization`（本轮撞过一次）。
const chunksRebuildNoteSrc = cutBetween('chunksRebuildNote', 'renderFulltextHtml');
const chunksRebuildNote = new Function(
  'esc', chunksRebuildNoteSrc + '\nreturn chunksRebuildNote;')(esc);

const renderServerSections = new Function(
  'mdBlock', 'esc', 'FT_CHUNK_CHARS', 'FACET_TOP_N', '_lib', 'ftScopeLabel',
  'isSectionView', 'chunksRebuildNote',
  isSectionViewSrc + chunksRebuildNoteSrc + cutRenderServerSections()
  + '\nreturn renderServerSections;',
)(mdBlock, esc, FT_CHUNK_CHARS, FACET_TOP_N, _lib, ftScopeLabel, isSectionView,
  chunksRebuildNote);

// ── 造「本地 markdown 分支」的 renderFulltextHtml ──────────────────
//
// ⚠ 为什么切函数体、而不是走整个模块（`loadPapers()`）：
//   整条路拿到的是 `renderFulltextHtml` 的**服务端**小节分支
//   （`payload.sections` 有值时直接短路），走不到本地 markdown 切分这一支。
//   要点名这一支就得单独切它。
//
// ⚠⚠⚠ 2026-10-07 抽成**唯一一个**构造器。这份 eval 原本在同一个文件里
//   **抄了两份**，而两份的注入清单**已经不同步过一次** —— 2026-10-07 给
//   `renderFulltextHtml` 的兜底分支加了 `chunksRebuildNote(...)` 调用之后，
//   只有我先看到的那份补上了，另一份直接
//   `ReferenceError: chunksRebuildNote is not defined`。
//   与其每加一个依赖就记得改两处（第三处、第四处…），
//   不如只留一个构造器 —— 与 `_load_papers.mjs` 注释里
//   「抄第 N 份 shim 的代价不是多几行」是同一条教训。
//
// ⚠⚠ 依赖清单**仍然是手工维护的**（切出来的片段看不到模块作用域）。
//   少注入一个就是 ReferenceError，**不会**是断言失败 ——
//   本轮一天之内在这个文件上连踩两次（第一处甚至一度整体挂成 0 pass）。
//   改动 papers.js 里被切的这几个函数的依赖时，**必须**回到这里。
function 造RenderFulltextHtml(lib) {
  const body = cutBetween('renderFulltextHtml', 'renderServerSections');
  const src = isSectionViewSrc + cutBetween('ftScopeLabel', 'ftFindStats')
    + chunksRebuildNoteSrc + body + '\nreturn renderFulltextHtml;';
  const fn = new Function('_lib', 'mdBlock', 'esc', 'FT_CHUNK_CHARS',
    'FACET_TOP_N', 'ftScopeLabel', 'isSectionView', 'renderServerSections',
    'chunksRebuildNote', src);
  // renderServerSections 复用上面已经构造好的那一个（内部已带同一份
  // isSectionView / ftScopeLabel 真实现）—— 不再切第二份，避免两份副本。
  return fn(lib, mdBlock, esc, FT_CHUNK_CHARS, FACET_TOP_N, ftScopeLabel,
    isSectionView, renderServerSections, chunksRebuildNote);
}

// ── 测试夹具 ──────────────────────────────────────────────────────

/** 真库里最极端的那一篇：2608.00133v1，813 个小节（目录级标题）。 */
const BOOK_SECTIONS = Array.from({ length: 813 }, (_, i) => `Chapter title number ${i + 1}`);

/** 8 个小节的普通论文（≪ FACET_TOP_N）。 */
const PAPER_SECTIONS = ['（前言）', 'Abstract', '1 Introduction', '2 Related Work',
  '3 Method', '4 Experiments', '5 Results', '6 Conclusion'];

/** 后端 `GET /api/papers/{id}/fulltext` 的返回形状（只保留被测路径用到的键）。 */
function payload(sections, over = {}) {
  return Object.assign({
    status: 'ok',
    paper_id: '2608.00133v1',
    text: '正文内容。',
    chars: 4, total_chars: 4,
    source: 'chunks', source_path: null, chunks: 3,
    overlap_trimmed: true,
    section: null, section_missing: false, truncated: false,
    sections,
  }, over);
}

const render = (sections, opts = {}, over = {}) => renderServerSections(
  payload(sections, over), sections, '<div class="head"></div>', '', opts,
);

// papers.js 里的折叠阈值已在上面（提取器旁）从源码读出并注入。
const countSecButtons = (html) => (html.match(/data-act="ft-sec"/g) || []).length;
const hasMoreBtn = (html) => /data-act="ft-nav-more"/.test(html);
const hasLessBtn = (html) => /data-act="ft-nav-less"/.test(html);

// ── 渲染时记下的查找范围（2026-10-02 新增，配合 fulltext_find.test.mjs）──
//
// 记错的后果不是「功能坏掉」，而是**对用户撒谎**：查找会报出一个
// 屏幕上根本看不到的命中数，措辞也说「搜了全文」。

test('渲染时记下的 scope 就是真正铺在屏幕上的那段', () => {
  _lib.ftFindScope = null;
  const text = 'z'.repeat(50000);                 // 超过 FT_CHUNK_CHARS
  render(BOOK_SECTIONS, { name: '', chunk: 1000 }, { text, chars: 50000, total_chars: 50000 });
  const sc = _lib.ftFindScope;
  assert.ok(sc, 'renderServerSections 必须写 _lib.ftFindScope');
  assert.strictEqual(sc.text, text, '可搜文本应就是这一节的 text');
  assert.strictEqual(sc.rendered, 1000, '已渲染长度应等于 chunk 截断后的长度');
  assert.strictEqual(sc.total, 50000);
  assert.match(sc.label, /已显示的 1000 字/, `措辞要说清只显示了多少：${sc.label}`);
  assert.match(sc.label, /全文共 50000 字/);
});

test('正文比 chunk 短时不提「只搜了…」', () => {
  _lib.ftFindScope = null;
  render(PAPER_SECTIONS, { name: '', chunk: 1e6 });
  assert.strictEqual(_lib.ftFindScope.rendered, _lib.ftFindScope.total);
  assert.strictEqual(_lib.ftFindScope.label, '',
    `全都在屏幕上时不该多嘴：${_lib.ftFindScope.label}`);
});

test('按小节请求时措辞带上「只搜了这一节」', () => {
  _lib.ftFindScope = null;
  render(PAPER_SECTIONS, { name: '3 Method', chunk: 1e6 }, { section: '3 Method' });
  assert.match(_lib.ftFindScope.label, /只搜了这一节/);
});

// ⚠ 2026-10-04 新增。上一条只断言了 label 里有「只搜了这一节」——
//   那是 **sectionNote** 部分（调用点传进来的第一个参数），
//   与「本节共 / 全文共」那个词**无关**。
//   ⇒ 变异台实测：把调用点的 `isSectionView(p) ? 'section' : 'full'`
//     改成恒传 'full'，上一条照样全绿。
//   ⇒ 必须走**渲染调用点**（renderServerSections）本身，断它传出来的 scope。
// 那一节的正文比 chunk 长 ⇒ 才会走「只搜了已显示的…」那一支。
// ⚠ 长度取自真库实测：2608.10812v2 的 `E Full On-Policy Distillation Results`
//   节 172,439 字，屏幕上只铺前 40,000。照抄这组数而不是随手编，
//   是为了让「节长被说成篇长」这个缺陷在夹具里**真的会**发生。
const LONG_SECT = '方法细节。'.repeat(20000);          // 100,000 字
const LONG_OVER = {
  text: LONG_SECT, chars: LONG_SECT.length, total_chars: LONG_SECT.length,
};

test('★ 节视图下渲染调用点必须传出 section（不能恒传 full）', () => {
  _lib.ftFindScope = null;
  render(PAPER_SECTIONS, { name: '3 Method', chunk: 40000 },
    Object.assign({ section: '3 Method' }, LONG_OVER));
  const sc = _lib.ftFindScope;
  // 夹具自证：得真的被截了，否则下面两行断的是「全都在屏幕上」那一支
  assert.ok(sc.rendered < sc.total,
    `夹具没造成截断（rendered=${sc.rendered} total=${sc.total}）`);
  assert.match(sc.label, /本节共/,
    `节视图下渲染调用点没传出 section，口径就错了：${sc.label}`);
  assert.doesNotMatch(sc.label, /全文共/,
    `节视图下说「全文共」是把节长说成篇长：${sc.label}`);
});

test('★ 整篇视图下渲染调用点必须传出 full（不得一起改过头）', () => {
  _lib.ftFindScope = null;
  render(PAPER_SECTIONS, { name: '', chunk: 40000 }, LONG_OVER);
  const sc = _lib.ftFindScope;
  assert.ok(sc.rendered < sc.total, '夹具没造成截断');
  assert.match(sc.label, /全文共/, `整篇视图下口径说错了：${sc.label}`);
});

// ── 折叠：默认只显示前 N 个 ───────────────────────────────────────

test('813 个小节时默认只渲染前 N 个，不是一整面墙', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6 });
  const n = countSecButtons(html);
  assert.ok(FACET_TOP_N > 0 && FACET_TOP_N < 813,
    `FACET_TOP_N 应是个小阈值（读到 ${FACET_TOP_N}）`);
  assert.strictEqual(n, FACET_TOP_N,
    `默认应只渲染前 ${FACET_TOP_N} 个小节按钮，实际 ${n} 个（真库最极端的一篇有 813 个）`);
});

test('折叠状态下第 11 个及以后的小节不出现在 HTML 里', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6 });
  assert.ok(html.includes('Chapter title number 1'), '前 N 个要能点到');
  assert.ok(html.includes(`Chapter title number ${FACET_TOP_N}`), '前 N 个要能点到');
  assert.ok(!html.includes('Chapter title number 700'),
    '折叠时不该把第 700 节的标题也塞进 DOM');
  assert.ok(!html.includes('Chapter title number 813'),
    '折叠时不该把最后一节的标题也塞进 DOM');
});

test('折叠状态下带「全部 N 个 ▾」按钮，N 是小节总数（不是剩下的数量）', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6 });
  assert.ok(hasMoreBtn(html), '必须有展开入口，否则后面 803 个小节永远点不到');
  assert.ok(html.includes(`全部 ${BOOK_SECTIONS.length} 个`),
    '按钮上要写清一共有多少个（应写 813，不是 803）');
});

test('折叠状态下没有「收起」按钮（还没展开，无处可收）', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6 });
  assert.ok(!hasLessBtn(html), '默认态不该出现「收起 ▴」');
});

// ── 展开：全部可点 ────────────────────────────────────────────────

test('展开后 813 个小节全部渲染且全部可点', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6, navAll: true });
  assert.strictEqual(countSecButtons(html), BOOK_SECTIONS.length,
    '展开后应把 813 个小节全部渲染出来');
  // 可点 = 每个按钮都带 data-sec-name（点击分支靠它取名字去请求）
  const withName = (html.match(/data-act="ft-sec" data-sec-name="/g) || []).length;
  assert.strictEqual(withName, BOOK_SECTIONS.length,
    `每个小节按钮都必须带 data-sec-name，否则点不开（实际 ${withName} 个）`);
  assert.ok(html.includes('data-sec-name="Chapter title number 813"'),
    '最后一节也要可点');
  assert.ok(html.includes('data-sec-name="Chapter title number 700"'),
    '中间那节也要可点');
});

test('展开状态下出现「收起 ▴」，且不再有「全部 N 个」', () => {
  const html = render(BOOK_SECTIONS, { name: '', chunk: 1e6, navAll: true });
  assert.ok(hasLessBtn(html), '展开后必须有收起入口，否则用户回不去');
  assert.ok(!hasMoreBtn(html), '展开后不该同时留着「全部 N 个」');
});

// ── 边界：0 个 / 1 个小节 ─────────────────────────────────────────

test('0 个小节时不渲染导航（不画只有一个「整篇」的空导航）', () => {
  const html = render([], { name: '', chunk: 1e6 });
  assert.ok(!html.includes('papers-ft-nav'),
    '没有小节就不该有小节导航（正文照常显示）');
  assert.ok(!html.includes('data-act="ft-all"'), '没有小节就没有「整篇」可回');
  assert.ok(!hasMoreBtn(html) && !hasLessBtn(html), '0 个小节不该有任何折叠按钮');
  assert.ok(html.includes('正文内容。'), '正文不能因此丢');
});

test('1 个小节时不出现「全部 1 个 ▾」这种荒谬按钮', () => {
  const html = render(['（前言）'], { name: '', chunk: 1e6 });
  assert.ok(!hasMoreBtn(html), '只有 1 个小节时不该有展开按钮');
  assert.ok(!hasLessBtn(html), '只有 1 个小节时不该有收起按钮');
  assert.ok(!html.includes('全部 1 个'), '不该出现「全部 1 个」');
  assert.strictEqual(countSecButtons(html), 1, '那 1 个小节仍然要可点');
  assert.ok(html.includes('data-sec-name="（前言）"'), '小节名要带在 data-sec-name 上');
});

test('小节数恰好等于阈值时也不出折叠按钮（没有「更多」可展）', () => {
  const exact = Array.from({ length: FACET_TOP_N }, (_, i) => `S${i + 1}`);
  const html = render(exact, { name: '', chunk: 1e6 });
  assert.strictEqual(countSecButtons(html), FACET_TOP_N, '全部都要渲染出来');
  assert.ok(!hasMoreBtn(html) && !hasLessBtn(html),
    `恰好 ${FACET_TOP_N} 个时没有可展开的剩余，不该出现折叠按钮`);
});

test('小节数比阈值多 1 个时才出现展开按钮（阈值边界）', () => {
  const justOver = Array.from({ length: FACET_TOP_N + 1 }, (_, i) => `S${i + 1}`);
  const html = render(justOver, { name: '', chunk: 1e6 });
  assert.ok(hasMoreBtn(html), `有 ${FACET_TOP_N + 1} 个就该能展开`);
  assert.strictEqual(countSecButtons(html), FACET_TOP_N, '默认仍只显示前 N 个');
  assert.ok(html.includes(`全部 ${justOver.length} 个`), '按钮上的总数要真实');
});

// ── 折叠不能把「当前小节」切没了 ──────────────────────────────────

test('折叠时当前小节若在窗口外，仍要留在导航里并高亮', () => {
  const cur = BOOK_SECTIONS[700];
  const html = render(BOOK_SECTIONS, { name: cur, chunk: 1e6 });
  assert.ok(html.includes(`data-sec-name="${cur}"`),
    '正文在看第 700 节，导航里就必须有这个按钮（否则没有「当前」高亮）');
  const on = /class="papers-ft-sec on" data-act="ft-sec" data-sec-name="Chapter title number 701"/;
  assert.ok(on.test(html), '它要带 on 高亮');
});

test('当前小节在前 N 个里时导航仍是前 N 个（不多塞按钮）', () => {
  const cur = BOOK_SECTIONS[2];
  const html = render(BOOK_SECTIONS, { name: cur, chunk: 1e6 });
  assert.strictEqual(countSecButtons(html), FACET_TOP_N,
    '当前小节本来就在窗口里，不该因此多渲染一个');
  assert.ok(html.includes('data-sec-name="Chapter title number 3"'), '当前小节要可点');
});

// ── 既有行为不能被折叠改坏 ────────────────────────────────────────

test('折叠/展开都不影响「整篇」与当前小节的高亮', () => {
  for (const navAll of [false, true]) {
    const html = render(PAPER_SECTIONS, { name: '3 Method', chunk: 1e6, navAll });
    assert.ok(html.includes('data-act="ft-all"'),
      `navAll=${navAll}：「整篇」必须还在（回到全文的唯一出口）`);
    assert.ok(/class="papers-ft-sec on" data-act="ft-sec" data-sec-name="3 Method"/.test(html),
      `navAll=${navAll}：当前小节要带 on`);
  }
});

test('小节数本来就少（8 个）时行为与折叠无关，全部照旧渲染', () => {
  for (const navAll of [false, true]) {
    const html = render(PAPER_SECTIONS, { name: '1 Introduction', chunk: 1e6, navAll });
    assert.strictEqual(countSecButtons(html), PAPER_SECTIONS.length,
      `navAll=${navAll}：8 个小节全都该在（不该被阈值切）`);
    for (const n of PAPER_SECTIONS) {
      assert.ok(html.includes(`data-sec-name="${n}"`), `navAll=${navAll}：${n} 要可点`);
    }
  }
});

test('小节名照旧 HTML 转义（折叠不能把转义绕过去）', () => {
  const html = render(['<script>alert(1)</script>', '正常小节'], { name: '', chunk: 1e6 });
  assert.ok(!html.includes('<script>alert(1)</script>'), '小节名里的标签不能变成真标签');
  assert.ok(html.includes('&lt;script&gt;'), '要转义成实体');
});

test('sections 不是数组（后端没给 / 给 null）时不炸', () => {
  for (const v of [null, undefined, 'Abstract', {}]) {
    const html = renderServerSections(
      payload(v), v, '<div class="head"></div>', '', { name: '', chunk: 1e6 },
    );
    assert.ok(typeof html === 'string' && html.includes('papers-fulltext'),
      `sections=${JSON.stringify(v)} 时应仍渲染出全文容器`);
  }
});

// ── 折叠状态不重发请求（不重拉全文） ──────────────────────────────

test('展开只改渲染：navAll 切换不碰全文内容（不重发 ?section=）', () => {
  const cur = 'Chapter title number 3';
  const collapsed = render(BOOK_SECTIONS, { name: cur, chunk: 1e6 });
  const expanded = render(BOOK_SECTIONS, { name: cur, chunk: 1e6, navAll: true });
  const bodyOf = (h) => (/<div class="papers-ft-body">([\s\S]*)<\/div>/.exec(h) || [])[1];
  assert.strictEqual(bodyOf(expanded), bodyOf(collapsed),
    '展开/收起只该改导航那排按钮，正文必须一模一样（重发请求就意味着正文可能被换掉）');
  assert.ok(collapsed !== expanded, '导航本身要真的变了');
});

test('展开态的导航带 papers-ft-nav-all（CSS 据此限高滚动）', () => {
  assert.ok(/class="papers-ft-nav papers-ft-nav-all"/.test(
    render(BOOK_SECTIONS, { name: '', chunk: 1e6, navAll: true })),
  '展开态要挂上限高滚动的类，否则 813 个按钮还是会把正文顶下去');
  assert.ok(/class="papers-ft-nav"/.test(
    render(BOOK_SECTIONS, { name: '', chunk: 1e6 })),
  '折叠态是普通 papers-ft-nav（不加限高，10 个按钮本来就放得下）');
});

// ── 切篇 / 点小节的状态接线（跑真实 onPanelClick 分支） ────────────

/**
 * 把 onPanelClick 里的 ft-nav-more/ft-nav-less 分支切出来真跑。
 * 注入的 loadFulltext 会被记录调用次数 —— 展开若重发请求，这里会 >0。
 */
function runNavBranch(action) {
  const i = PAPERS_SRC.indexOf("if (a === 'ft-nav-more' || a === 'ft-nav-less')");
  assert.ok(i > 0, '找不到 ft-nav-more/ft-nav-less 分支');
  const j = PAPERS_SRC.indexOf('return;', i);
  assert.ok(j > i, '分支没找到结尾');
  const branch = PAPERS_SRC.slice(i, j) + '\nreturn;\n}';

  const _lib = { ftNavAll: false };
  const calls = { loadFulltext: 0, paint: 0 };
  const act = { getAttribute: () => null };
  new Function('_lib', 'a', 'act', 'paintLibrary', 'loadFulltext', branch)(
    _lib, action, act,
    () => { calls.paint += 1; },
    () => { calls.loadFulltext += 1; },
  );
  return { _lib, calls };
}

test('点「全部 N 个 ▾」→ 切到展开态并重画，不重新拉全文', () => {
  const { _lib, calls } = runNavBranch('ft-nav-more');
  assert.strictEqual(_lib.ftNavAll, true, '点击后应切到展开态');
  assert.strictEqual(calls.paint, 1, '应重画一次');
  assert.strictEqual(calls.loadFulltext, 0,
    '展开只是让按钮多渲染一些，不能重发 ?section=（813 个小节时用户会连点很多次）');
});

test('点「收起 ▴」→ 切回收起态并重画，不重新拉全文', () => {
  const { _lib, calls } = runNavBranch('ft-nav-less');
  assert.strictEqual(_lib.ftNavAll, false, '点击后应收起');
  assert.strictEqual(calls.paint, 1, '应重画一次');
  assert.strictEqual(calls.loadFulltext, 0, '收起同样不该重新请求');
});

test('点击分支引用的目标元素是 act（不是未声明的 btn）', () => {
  // 真跑一遍就会炸：btn 在 papers.js 里从未声明过 ⇒ ReferenceError。
  // 这里 `act` 是注入的，`btn` 不是 —— 若代码写回 btn.getAttribute，
  // 上面的 runNavBranch 会直接抛，node --test 报红。
  const i = PAPERS_SRC.indexOf("if (a === 'ft-nav-more' || a === 'ft-nav-less')");
  const branch = PAPERS_SRC.slice(i, PAPERS_SRC.indexOf('return;', i));
  assert.ok(!/\bbtn\s*\./.test(branch),
    '分支里不要出现未声明的 btn（那会 ReferenceError: btn is not defined）');
});

// ⚠ 2026-10-04 新增，走 papers.js 导出面上的**真实** renderFulltextHtml。
//
// 为什么必须专门加：调用点 1 在 renderFulltextHtml（本地 markdown 切分分支），
//   调用点 2 在 renderServerSections（服务端 ?section= 分支）。
//   变异台实测：把调用点 1 恒传 'full'，**所有既有判据照样全绿** ——
//   因为没有任何一条真的跑过 renderFulltextHtml 的截断分支并检查口径。
//   ⇒ 「两个调用点都断」这件事，只有各配一条才验得到。
test('★ 本地 markdown 分支的节视图也要说「本节共」（调用点 1）', () => {
  // ⚠ label 存在 `_lib.ftFindScope` 里、**不进 HTML**（第一版我跑去 HTML 里
  //   找，断言的是一个根本不在那儿的东西）。所以这里切函数体并注入 _lib。
  //
  // ⚠ `_lib` 必须由本用例自己持有：下面要看 `_lib.ftFindScope`
  const _lib2 = {};
  const renderFulltextHtml = 造RenderFulltextHtml(_lib2);

  // ⚠⚠ 夹具必须让**本地 markdown 那一支**真的被走到。第一版写成
  //   `payload(['3 Method'], …)` —— 那个 `sections` 非空 ⇒ papers.js:3175
  //   `if (names.length) return renderServerSections(...)` 直接短路，
  //   **测的还是调用点 2**，而且写进的是 :101 那个 `_lib` 不是 `_lib2`
  //   ⇒ 报「renderFulltextHtml 必须写 _lib.ftFindScope」——
  //   一条看起来像产品坏了的错，其实是**夹具没走到被测的代码**。
  //   这正是「先证明判据走在出问题的路径上」那条。
  //
  //   走本地支的三个条件，逐条对齐 papers.js：
  //     ① `p.sections` 空/缺            → papers.js:3172-3175 的短路不成立
  //     ② `p.text` 带 `## ` 标题         → splitFulltextSections 切得出小节
  //     ③ **只切出 1 节**                → `sections.length > 1` 为假，
  //       于是 scope 完全由 `isSectionView(p)` 决定
  //   ③ 是关键：2 节时 `sections.length > 1 || …` 的左半边就短路成 'section'，
  //   那样这条判据分不清「靠 isSectionView 判对」还是「靠左边蒙对」。
  const LONG_MD = '## 3 Method\n' + LONG_SECT;
  renderFulltextHtml(
    payload([], {
      section: '3 Method',                  // ⇒ isSectionView(p) 为真
      text: LONG_MD, chars: LONG_MD.length, total_chars: LONG_MD.length,
    }),
    { name: '3 Method', section: 0, chunk: 40000 });   // opts.section 是**下标**

  const sc = _lib2.ftFindScope;
  assert.ok(sc, 'renderFulltextHtml 必须写 _lib.ftFindScope');
  // 夹具自证：得真的被截了，否则下面断的是「全都在屏幕上」那一支
  assert.ok(sc.rendered < sc.total, `夹具没造成截断：${sc.rendered}/${sc.total}`);
  // 夹具自证：得真的只切出 1 节，否则 scope 是被 `sections.length > 1` 短路的
  assert.doesNotMatch(sc.label, /只搜了这一节/,
    `夹具切出了多节，scope 走不到 isSectionView 那一支：${sc.label}`);
  assert.match(sc.label, /本节共/,
    `本地 markdown 分支的节视图下没说「本节共」：${sc.label}`);
  assert.doesNotMatch(sc.label, /全文共/,
    `本地 markdown 分支把节长说成篇长了：${sc.label}`);
});

// ⚠ 调用点 1 的 scope 是个**或**：
//     sections.length > 1 || isSectionView(p) ? 'section' : 'full'
// 上一条只钉住了右半边。右半边单独够用吗？不够 —— 上面那条夹具是**单节**
// markdown，而真实论文切出来几十节；那种情况下 `p.section` 是空的
// （用户看的是「全文」入口，后端没换节），`isSectionView(p)` 返回 **false**。
// ⇒ 左半边是**独立生效**的那一支：屏幕上只铺了 sections[0]，说「全文共」就是
//   本次要修的那个谎。
//   （第一次写完只测右半边，变异台立刻报出来：把那半边删掉 rc=0 ——
//    即「没人守」。同族：[[判据全绿不等于读者看得见]]）
test('★ 多节 markdown 的「全文」入口也只铺了一节 ⇒ 仍要说「本节共」（调用点 1 左半边）', () => {
  // ⚠ `_lib` 必须由本用例自己持有：下面要看 `_lib.ftFindScope`
  const _lib2 = {};
  const renderFulltextHtml = 造RenderFulltextHtml(_lib2);

  // 两节，且**第一节就超 chunk**。p.section / matched_sections 都不给 ——
  // 这正是「全文」入口的形状：isSectionView(p) 必为 false。
  const MD_TWO = '## 3 Method\n' + LONG_SECT + '\n## 4 Experiments\n' + '实验内容。'.repeat(10);
  renderFulltextHtml(
    payload([], {
      text: MD_TWO, chars: MD_TWO.length, total_chars: MD_TWO.length,
    }),
    { section: 0, chunk: 40000 });

  const sc = _lib2.ftFindScope;
  assert.ok(sc, 'renderFulltextHtml 必须写 _lib.ftFindScope');
  assert.ok(sc.rendered < sc.total, `夹具没造成截断：${sc.rendered}/${sc.total}`);
  // 夹具自证：确实是「多节 + 非节视图」，右半边为假 ⇒ 只可能靠左半边判对
  assert.match(sc.label, /只搜了这一节/,
    `夹具没走到多节那一支（左半边没被考到）：${sc.label}`);
  assert.match(sc.label, /本节共/,
    `多节 markdown 的全文入口把节长说成篇长了：${sc.label}`);
  assert.doesNotMatch(sc.label, /全文共/,
    `多节 markdown 的全文入口把节长说成篇长了：${sc.label}`);
});

test('renderFulltextHtml 把 navAll 透传给 renderServerSections（接线没断）', () => {
  // 走 papers.js 导出面上的**真实** renderFulltextHtml（不是再切一次片段 ——
  // 上一个版本就是这么栽的：切到 renderResultsHtml 为止会把 renderServerSections
  // 本身也切进来，在 new Function 里把注入的参数遮蔽掉，报 FACET_TOP_N 未定义）。
  // 少了这段透传，上面所有折叠判据都白测：切出来的片段会折叠，产品里不会。
  const Papers = loadPapers();
  const collapsed = Papers.renderFulltextHtml(payload(BOOK_SECTIONS), { name: '', chunk: 1e6 });
  const expanded = Papers.renderFulltextHtml(payload(BOOK_SECTIONS), { name: '', chunk: 1e6, navAll: true });
  assert.strictEqual(countSecButtons(collapsed), FACET_TOP_N,
    '透传断了的话 renderFulltextHtml 会忽略 navAll，折叠就不生效');
  assert.strictEqual(countSecButtons(expanded), BOOK_SECTIONS.length,
    'navAll=true 要真的透传到 renderServerSections');
});

test('renderDetailHtml 把 _lib.ftNavAll 经 opts 透传下去', () => {
  // 再往上一级：_lib.ftNavAll → renderDetailHtml 的 opts → renderFulltextHtml。
  // 这段断了的表现是「点开全文后按钮显示『全部 813 个 ▾』，点了没反应」。
  const Papers = loadPapers();
  const detail = { title: 'T', arxiv_id: '2608.00133v1', readable: true };
  const collapsed = Papers.renderDetailHtml(detail, {
    fulltext: payload(BOOK_SECTIONS), ftName: '', ftNavAll: false, chunk: 1e6,
  });
  const expanded = Papers.renderDetailHtml(detail, {
    fulltext: payload(BOOK_SECTIONS), ftName: '', ftNavAll: true, chunk: 1e6,
  });
  assert.strictEqual(countSecButtons(collapsed), FACET_TOP_N, 'ftNavAll=false 应折叠');
  assert.strictEqual(countSecButtons(expanded), BOOK_SECTIONS.length, 'ftNavAll=true 应展开');
});
