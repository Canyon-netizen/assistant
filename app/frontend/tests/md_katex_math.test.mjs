/* 数学公式渲染判据 —— `md()` + KaTeX。
 *
 * # 这批判据在钉什么（2026-10-06）
 *
 * 用户截图：论文库里 `h(l+1)` / `i` / `= σ` / `X` / `j∈N(i)` … 散成好几段，
 * 奖励函数写成 `rit = a · ¨vit – β · σ2(vit) – v · collision t`。
 *
 * 三层原因，全部实测过：
 *   ① **渲染**：`index.html:17-18` 加载了 katex@0.16.9，但全仓 **0 处调用**。
 *   ② **抽取**：PDF 的二维排版被拍平，而且抽出了错的数学 ——
 *      `σ²`(平方)→`σ2`(sigma 二)、`γ`(伽马)→`v`、`r^i_t`→`rit`。
 *   ③ **根因**：一直在从 PDF 抽。arXiv 的 LaTeX 源里同一批公式是完好的
 *      `r^i_t = \alpha \cdot \bar{v}^i_t - \beta \cdot \sigma^2(v^i_t) …`。
 *
 * 本文件只钉第 ① 层（前端）。第 ③ 层由 `scripts/papers/latex_preprocess.py`
 * 与 pandoc 产出真 `$…$`，见 `latex_to_md_roundtrip` 那条。
 *
 * ## 四条判据
 *
 *   ① 行内/展示公式都交给 KaTeX，且 `displayMode` 分对；
 *   ② `\begin{equation}` 那层包装被剥掉（KaTeX 在数学模式里不认它）；
 *   ③ **KaTeX 不可用时回落成字面量**，内容不许凭空消失
 *      —— 脚本来自 CDN，离线/被墙/CSP 都会让 `window.katex` 为 undefined；
 *   ④ 代码块里的 `$` **不许**被当公式（`` `$ref$` `` 在 shell 里是字面量）。
 *
 * ## 怎么做到「真跑」
 *
 * `loadMd()` 从真 `chat.js` 里切出 `md()` 与它依赖的闭包，用 `new Function`
 * 装载（不复制实现 —— 副本测不出真代码的回归）。KaTeX 用**桩**替代并记录调用，
 * 这样断言的是「`md()` 到底有没有调、传了什么参数」，而不是「KaTeX 画得好不好看」。
 */

import { loadMd } from './md_escaped_star_truth.test.mjs';

let pass = 0, fail = 0;
const ok = (cond, name, extra) => {
  if (cond) { pass++; console.log('  ok  ' + name); }
  else { fail++; console.log('  FAIL ' + name + (extra ? '\n       ' + extra : '')); }
};

const md = loadMd();

/** 装一个记录型 KaTeX 桩；返回 { calls, restore() }。 */
function stubKatex() {
  const calls = [];
  const prev = globalThis.window;
  globalThis.window = {
    katex: {
      renderToString(tex, opts) {
        calls.push({ tex, displayMode: !!(opts && opts.displayMode) });
        return '<span class="k-stub">' + tex + '</span>';
      },
    },
  };
  return { calls, restore() { if (prev === undefined) delete globalThis.window; else globalThis.window = prev; } };
}

/** 把 window 拆掉，模拟「CDN 没加载上」。 */
function noWindow(fn) {
  const prev = globalThis.window;
  delete globalThis.window;
  try { return fn(); }
  finally { if (prev !== undefined) globalThis.window = prev; }
}

// ── ① 行内 / 展示都渲染，displayMode 分对 ────────────────────────────
{
  const k = stubKatex();
  try {
    md('the score is $x^2 + y$ in the box.');
    ok(k.calls.length === 1, '行内公式被摘出来交给 KaTeX', 'calls=' + JSON.stringify(k.calls));
    ok(k.calls[0] && k.calls[0].displayMode === false, '行内公式 displayMode=false',
       'got ' + JSON.stringify(k.calls[0]));

    k.calls.length = 0;
    md('$$\\sum_{i=1}^{n} a_i$$');
    ok(k.calls.length === 1 && k.calls[0].displayMode === true, '展示公式 displayMode=true',
       'calls=' + JSON.stringify(k.calls));
  } finally { k.restore(); }
}

// ── ② \begin{equation} 包装必须剥掉 ───────────────────────────────────
{
  const k = stubKatex();
  try {
    md('$$\\begin{equation}\n\\mathcal{M} = \\langle S, A \\rangle\n\\end{equation}$$');
    ok(k.calls.length === 1, '被送去渲染', 'calls=' + JSON.stringify(k.calls));
    const tex = k.calls[0] ? k.calls[0].tex : '';
    ok(tex.indexOf('begin{equation}') < 0 && tex.indexOf('\\langle') >= 0,
       '剥掉 begin/end 且保留 \\langle', 'tex=' + JSON.stringify(tex));
  } finally { k.restore(); }
}

// ── ③ KaTeX 不可用 ⇒ 回落字面量，不许吞内容 ──────────────────────────
{
  const out = noWindow(() => md('see $h_i^{(l+1)} = \\sigma(\\sum_j W h_j)$ here.'));
  ok(out.indexOf('md-math-raw') >= 0, '回落成 md-math-raw', out);
  ok(out.indexOf('h_i^{(l+1)}') >= 0, '公式源码还在（内容没丢）', out);
}

// ── ④ 代码块里的 $ 不当公式 ─────────────────────────────────────────
{
  const k = stubKatex();
  try {
    // ⚠⚠ 夹具里代码块那行必须有**成对**的 `$`。第一版写的是
    //    `echo "$HOME/x"` —— 全行只有一个 `$`，而正则的捕获组是
    //    `[^$\n]+?`（不允许跨行、要求同行闭合），所以它**根本匹配不上**，
    //    护栏有没有都测不出区别。判据绿得毫无意义（变异台当场抓到）。
    md('run it:\n\n```sh\necho "$HOME and $PATH"\n```\n\nbut $a+b$ is math.');
    ok(k.calls.length === 1, '只有真公式被送去渲染', 'calls=' + JSON.stringify(k.calls));
    ok(k.calls[0] && k.calls[0].tex.indexOf('a+b') >= 0, '送出去的是 $a+b$',
       'got ' + JSON.stringify(k.calls[0]));
    ok(k.calls[0] && k.calls[0].tex.indexOf('HOME') < 0, '代码块里成对的 $…$ 没被当公式',
       'got ' + JSON.stringify(k.calls[0]));
  } finally { k.restore(); }
}

// ── ⑤ 既有行为不许回归 ───────────────────────────────────────────────
{
  const k = stubKatex();
  try {
    const out = md('a *real* and **bold** with $x$');
    ok(out.indexOf('<em>real</em>') >= 0, '斜体仍渲染', out);
    ok(out.indexOf('<strong>bold</strong>') >= 0, '粗体仍渲染', out);
    ok(out.indexOf('MATH') < 0 && out.indexOf('\u0000MATH') < 0,
       '占位符没漏到界面上', out);
  } finally { k.restore(); }
}

// ── ⑥ 代码块占位符必须还原（回归守卫）────────────────────────────────
{
  // ⚠ 这条是被变异台逼出来的：给 `md()` 加数学时，patch 脚本多转义了一层，
  //   把**原有**的 CODE 还原正则改成了 `/\\u0000CODE(\\d+)\\u0000/g`
  //   —— 在正则字面量里那是「反斜杠 + u0000」，永远匹配不上。
  //   后果：代码块在界面上显示成字面量 `CODE0`。
  //   而**原有的星号判据全绿** —— 它一条代码块还原用例都没有。
  const out = noWindow(() => md('a\n\n```sh\nls -la\n```\nb'));
  ok(out.indexOf('\u0000CODE') < 0 && out.indexOf('\u0000MATH') < 0,
     'CODE/MATH 占位符没漏到界面上', out);
  ok(out.indexOf('ls -la') >= 0, '代码内容还原出来了', out);
}

console.log(`\n数学判据：${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);