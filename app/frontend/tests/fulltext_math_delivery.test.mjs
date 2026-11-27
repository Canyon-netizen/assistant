#!/usr/bin/env node
// app/frontend/tests/fulltext_math_delivery.test.mjs
//
// 被测对象：**论文库「看全文」面板真的把公式交给 KaTeX 了吗。**
//
// ## 为什么 md_katex_math.test.mjs 不够
// 那份验的是 `md()` 本身（真 chat.js 切出来的 + KaTeX 桩），证的是
// 「`md()` 调了 KaTeX、displayMode 分对了」。
// **它完全没验投递** —— 面板拿到的是不是这个 `md()`。
//
// 而投递面上一度存在一个**看起来成立、实际不成立**的接缝：
// `papers.js::resolveMd()` 按 `PAPERS_MD` → `Chat.md` → `window.md`
// 三个名字找渲染器，三者都拿不到时回落成 `<pre>` 纯文本 +「渲染器未就绪」。
// 如果哪天 chat.js 不再导出 `md`，那份判据**照样全绿**，
// 而界面上整篇论文的公式一个都不画。
//
// ## 这里怎么不重蹈
// ① 走**真投递**：`Papers.openPaper()` → `onPanelClick([data-act=fulltext])`
//    → 读 `#papers-detail` 里**真实渲染出来的 HTML**；
// ② 按 **chat.js 的真实接线方式**挂 `win.md` 与 `win.Chat.md`
//    （`chat.js:4227` 的 `md,` + `:4240` 的 `window.md = Chat.md;`）
//    —— 故意**不挂** `win.PAPERS_MD`（那是测试专用钩子，绕过去就测不到接缝了）；
// ③ 带一条**负控**：不挂渲染器时必须出现「渲染器未就绪」。
//    没有这条，正控的绿可能来自「面板压根没渲染任何东西」。
//
// 运行：node app/frontend/tests/fulltext_math_delivery.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';
// ⚠ `loadMd` 的**再导出点**在 md_escaped_star_truth.test.mjs，不在
//   md_render.test.mjs（那边只是定义，没有 export）。从错的地方导会直接
//   `SyntaxError: does not provide an export named 'loadMd'`。
// ⚠ 该模块导出的 `loadMd` **直接返回那个 md 函数本身**，不是 `{md}`。
//   `md_render.test.mjs` 里的同名局部函数才是 `{md, scanned, …}` ——
//   两者形状不同，从错的那个取会拿到 undefined，而 undefined 挂上去之后
//   `resolveMd()` 判 `typeof !== 'function'` 走回落，判据全红而**产品没坏**。
// ⚠ 而且 `md` 这个导出**本身就是那个函数**（`String(md)` 是它的源码），
//   不是工厂 —— 写成 `realMd()` 会真的去渲染一次并返回 HTML 字符串。
import { md as realMd } from './md_escaped_star_truth.test.mjs';

const PID = '2607.23792v2';

// ── 真载荷形态：这些串是 2607.23792v2 LaTeX 源转换产物的**原文**，不是编的 ──
const DISPLAY_MATH =
  'r^i_t = \\alpha \\cdot \\bar{v}^i_t - \\beta \\cdot \\sigma^2(v^i_t) - \\gamma \\cdot \\text{collision}_t';
const INLINE_MATH = '\\bar{v}';
const FULLTEXT = [
  '# Introduction',
  '',
  'Stop-and-go waves were first described by Lighthill and Whitham [1] in 1955.',
  'The reward is defined as ' + INLINE_MATH + ' weighted by ' + '$w_{i}$' + '.',
  '',
  '$$',
  DISPLAY_MATH,
  '$$',
  '',
  '| Metric | MARL | MARL + GNN |',
  '|---|---|---|',
  '| Reward Reduction (%) | 3 | 28 |',
  '',
  '## References',
  '',
  '[1] Lighthill, Michael James, and Gerald Beresford Whitham. On kinematic waves II.',
].join('\n');

function makeFulltext() {
  return {
    status: 'ok', paper_id: PID, section: '', text: FULLTEXT,
    chars: FULLTEXT.length, total_chars: FULLTEXT.length,
    truncated: false,
    // ⚠⚠ `sections` 是**字符串数组**，不是对象数组。
    //   真 API 实测：`GET /api/papers/{id}/fulltext` 的 `sections` 是
    //   `['（前言）', 'Introduction', …]`；写成 `[{title:…}]` 会让
    //   `String(x)` 得到 `"[object Object]"` —— 界面上真的会出现一个
    //   叫 `[object Object]` 的小节按钮（第一版夹具就造出了这个）。
    sections: ['Introduction', 'References'],
  };
}

function harness() {
  return loadPapersDom([
    [/\/api\/papers\/stats/, { status: 'ok', papers: 1, chunks: 27, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, makeFulltext],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, { status: 'ok', notes: [] }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [], total: 0, facets: null }],
    [/\/api\/papers\/[^/?]+$/, { status: 'ok', id: PID,
      title: 'GNN-based Multi-Agent Control of Traffic Shockwaves',
      url: 'http://x/a.pdf', has_fulltext: true }],
  ], { timeScale: 4 });
}

/**
 * 记录型 KaTeX 桩。**必须同时挂两处** —— 这是本目录第 4 次「装置不忠实于平台」：
 *
 * · `md()` 由 `loadMd()` 用 `new Function` 装载，跑在 **Node realm** 里，
 *   它内部判的是 `window.katex` ⇒ 看到的是 **Node 的 `globalThis.window`**；
 * · `papers.js` 跑在 `node:vm` 上下文里，它内部的 `global`（IIFE 形参）
 *   绑定的是装置的 **`h.win`** ⇒ `resolveMd()` 找的是 **`h.win.md`**。
 *
 * 真浏览器里这两者是同一个 `window`，装置把它们劈成了两个。
 * 只挂 Node 那侧 ⇒ 面板回落成纯文本；只挂 win 那侧 ⇒ `md()` 判 KaTeX 不可用，
 * 公式落成 `<code class="md-math-raw">`。两种失败都**不像产品坏了**。
 */
function stubKatex(win) {
  const calls = [];
  const prevWin = win.katex;
  const katex = {
    renderToString(tex, opts) {
      calls.push({ tex, displayMode: !!(opts && opts.displayMode) });
      return '<span class="katex" data-tex="' + tex.replace(/"/g, '&quot;') + '">' +
        '<span class="katex-html">' + tex + '</span></span>';
    },
  };
  win.katex = katex;                                  // 给 VM 里的 papers.js
  const hadGlobalWindow = 'window' in globalThis;
  const prevGlobalWindow = globalThis.window;
  globalThis.window = { katex };                      // 给 Node realm 里的 md()
  return {
    calls,
    restore() {
      if (prevWin === undefined) delete win.katex; else win.katex = prevWin;
      if (hadGlobalWindow) globalThis.window = prevGlobalWindow;
      else delete globalThis.window;
    },
  };
}

/**
 * @param {boolean} wireReal 按 chat.js 的真实接线挂 md（win.md + win.Chat.md）
 *                    false 则什么都不挂 —— 负控走这条。
 */
async function openFulltext(wireReal) {
  const h = harness();
  // ⚠ 负控时**不装** KaTeX 桩：装了就等于「有渲染器」，负控就不成立了。
  const k = wireReal ? stubKatex(h.win) : { calls: [], restore() {} };
  if (wireReal) {
    const md = realMd;   // ⚠ 不要加括号：realMd **就是**那个函数
    // ⚠ 刻意**不挂** h.win.PAPERS_MD：那是 papers.js 的测试专用钩子，
    //   挂了它就绕过了真实接缝，这批判据会变成自欺。
    h.win.md = md;                 // ≡ chat.js:4240  window.md = Chat.md;
    h.win.Chat = Object.assign(h.win.Chat || {}, { md });  // ≡ chat.js:4227 的 md,
    if (process.env.FT_MD_DEBUG) {
      console.error('[debug] md=' + typeof md +
        ' win.md=' + typeof h.win.md +
        ' win.Chat.md=' + typeof (h.win.Chat && h.win.Chat.md) +
        ' resolveMd()=' + typeof h.Papers.resolveMd() +
        ' nodeWindow.katex=' + typeof (globalThis.window && globalThis.window.katex));
    }
  }
  try {
    await h.Papers.openPaper(PID);
    await settle();
    h.Papers.onPanelClick({
      target: { closest: (sel) => (sel === '[data-act]'
        ? { getAttribute: (x) => (x === 'data-act' ? 'fulltext' : null) } : null) },
    });
    await settle();
    return { html: h.html('papers-detail'), calls: k.calls };
  } finally { k.restore(); }
}

test('★ 面板把展示公式交给了 KaTeX，且 displayMode=true', async () => {
  const { html, calls } = await openFulltext(true);

  assert.match(html, /papers-detail/, '面板压根没渲染（先确认前提成立）');
  const disp = calls.filter((c) => c.displayMode);
  if (!disp.length) {
    // 诊断：把面板里正文那一段原样打出来，否则只能看到「0 次调用」，
    // 分不清是「md 没被找到」「md 抛异常了」还是「正文里压根没有公式」。
    const i = html.indexOf('papers-ft-body');
    console.error('--- 诊断：面板正文段 ---\n' + html.slice(i, i + 420) +
      '\n--- 含 papers-ft-raw=' + html.includes('papers-ft-raw') +
      ' 含未就绪=' + html.includes('未就绪') +
      ' 含 md-math-raw=' + html.includes('md-math-raw') + ' ---');
  }
  assert.ok(disp.length > 0,
    `面板一次都没把展示公式交给 KaTeX（实测共 ${calls.length} 次调用）。`);
  const hit = disp.find((c) => c.tex.includes('\\alpha'));
  assert.ok(hit, '奖励函数那条没被当作展示公式送出去：' +
    JSON.stringify(disp.map((c) => c.tex.slice(0, 40))));
});

test('★ 面板把行内公式也交给 KaTeX（displayMode=false）', async () => {
  const { calls } = await openFulltext(true);
  const inl = calls.filter((c) => !c.displayMode);
  assert.ok(inl.length > 0, '一条行内公式都没交出去');
  assert.ok(inl.some((c) => c.tex.includes('\\bar{v}') || c.tex.includes('w_')),
    '行内公式内容不对：' + JSON.stringify(inl.map((c) => c.tex)));
});

test('★ 渲染结果真的进了面板 HTML（不是调了但没落地）', async () => {
  const { html } = await openFulltext(true);
  assert.ok(html.includes('class="katex"'),
    'KaTeX 被调了，但面板 HTML 里没有 .katex —— 渲染结果没落地');
  assert.ok(html.includes('katex-html'), 'katex-html 子树缺失');
});

test('表格在面板里渲染成 <table>', async () => {
  const { html } = await openFulltext(true);
  assert.ok(/<table[\s>]/i.test(html),
    'markdown 表格没渲染成 <table>；面板里有裸的 | 竖线吗：' + /\|/.test(html));
});

test('整篇不许被渲染成斜体（*…* 成对误判的老 bug）', async () => {
  const { html } = await openFulltext(true);
  assert.ok(!/<em[\s>]/i.test(html), '面板里出现了 <em>，整篇被渲染成斜体了');
});

test('★ 负控·没有渲染器时必须明说「未就绪」，不许安静显示纯文本', async () => {
  const { html, calls } = await openFulltext(false);
  assert.equal(calls.length, 0, '负控里不该有 KaTeX 调用');
  assert.ok(html.includes('未就绪'),
    '拿不到渲染器时面板没说清楚，读者只会以为论文里本来就没有公式');
  assert.ok(!html.includes('class="katex"'), '负控里不该渲染出 .katex');
});

test('★ 接线判据：只挂 Chat.md 或只挂 window.md 都得能用', async () => {
  // papers.js::resolveMd() 是**三段兜底**（PAPERS_MD → Chat.md → window.md）。
  // 判据只验其中一段的话，另两段被改坏照样绿。
  for (const mode of ['chat', 'window']) {
    const h = harness();
    const md = realMd;   // ⚠ 不要加括号：realMd **就是**那个函数
    if (mode === 'chat') h.win.Chat = Object.assign(h.win.Chat || {}, { md });
    else h.win.md = md;
    const k = stubKatex(h.win);
    try {
      await h.Papers.openPaper(PID);
      await settle();
      h.Papers.onPanelClick({
        target: { closest: (sel) => (sel === '[data-act]'
          ? { getAttribute: (x) => (x === 'data-act' ? 'fulltext' : null) } : null) },
      });
      await settle();
      const html = h.html('papers-detail');
      assert.ok(k.calls.length > 0, `只挂 ${mode}.md 时一次都没交出去`);
      assert.ok(html.includes('class="katex"'), `只挂 ${mode}.md 时面板没落地 .katex`);
    } finally { k.restore(); }
  }
});