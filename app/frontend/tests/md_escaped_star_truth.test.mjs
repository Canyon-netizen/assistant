/**
 * app/frontend/tests/md_escaped_star_truth.test.mjs
 *
 * 守卫：**`md()` 不许把「字面星号」当成斜体定界符。**
 *
 * ## 现场（2026-10-06，用户截图）
 *
 * 论文库「看全文」整篇斜体，连 `Abstract` / `1. Introduction` 小节标题都是斜的。
 * 根因不在抽取件，在这条替换（`chat.js`，逐字如下 —— 这里**不能**原样贴进
 * 块注释：正则里那对 `\*` … `\*` 的第二个星号加斜杠会把注释提前闭合）：
 *
 *     星号 + ( [^星号]+ ) + 星号   →   <em>…</em>     （成对替换，无转义概念）
 *
 * 抽取件里的星号**不是**斜体标记，是 PDF 的脚注星与公式里的乘号：
 *
 *     Saugat Adhikari1*   Ashok Prasad Neupane1*   *Equal contribution
 *     reward = … + (alignment * 2.0) …      3D-FRONT* denotes …
 *
 * 真库实测那一篇有 **11 个**字面星号：成对替换把两两配掉，
 * 剩最后一个把**从它到全文末尾**全部吞进 `<em>`。
 * 越靠后的星号吃得越多 —— 于是「Abstract 之后的整篇」全斜。
 *
 * ## 为什么不能只靠后端
 *
 * 后端 `core/papertext.py::_escape_literal_stars` 把字面星号标成 `\*`，
 * 但**上面那条正则看不见反斜杠** —— 对它来说 `\*` 里的 `*` 就是普通星号，
 * 照样配对。所以渲染器必须**认这个转义**，否则后端标了也白标。
 *
 * ## 三条判据
 *
 * ① 字面星号不产生任何 `<em>`；
 * ② 真正的 `*斜体*` 仍然渲染成 `<em>`（不能为了躲星号把斜体功能也关了）；
 * ③ 占位符不能漏出到界面上（`\u0000` / 反斜杠都不许出现）。
 *
 * ## 判据怎么做到「真跑」而不是「对源码做正则」
 *
 * 用 `node:vm` 把 `chat.js` 里 `md()` 真正需要的三个片段切出来跑：
 * `escapeHtml` 与 `md()` 本体。不复制实现（副本测不出真代码的回归）。
 */

import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const SRC = readFileSync(path.join(ROOT, 'app/frontend/js/chat.js'), 'utf8');

/**
 * 从真源码里切出 `escapeHtml` 与 `md()`，不重写实现。
 *
 * ⚠ 切函数**不能**用「数花括号」的朴素写法：`md()` 的 JSDoc 与注释里
 * 到处是花括号与正则量词（`{3,}`），会把配平数偏。
 *
 * ⚠⚠ 而且光跳注释与字符串**还不够** —— `escapeHtml` 的函数体里就有一个
 * 带引号字符的正则：`/[&<>"']/g`。朴素扫描器会把正则里那个引号当成
 * 字符串开头，从此状态机跑偏、`escapeHtml` 的花括号永远配不平
 * （实测第一版就死在这儿）。⇒ 必须额外识别**正则字面量**：
 *   `/` 前一个非空白字符属于 `( , = : [ ! & | ? { } ; + - * % < > ~ ^`
 *   或已在行首时，这个 `/` 开头的不是除号而是正则。
 */
function scanFn(sig) {
  const start = SRC.indexOf(sig);
  if (start < 0) throw new Error(`chat.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start);
  if (i < 0) throw new Error(`${sig} 后面没有 {`);
  let depth = 0, state = 'code', quote = '';
  const opensRegex = c => '(,=:[!&|?{};+-*%<>~^'.includes(c);
  for (; i < SRC.length; i++) {
    const c = SRC[i], n = SRC[i + 1];
    if (state === 'line') { if (c === '\n') state = 'code'; continue; }
    if (state === 'block') { if (c === '*' && n === '/') { state = 'code'; i++; } continue; }
    if (state === 'regex') {
      if (c === '\\') { i++; continue; }
      if (c === '/') { state = 'code'; }
      continue;
    }
    if (state === 'str') {
      if (c === '\\') { i++; continue; }
      if (c === quote) state = 'code';
      continue;
    }
    if (c === '/' && n === '/') { state = 'line'; i++; continue; }
    if (c === '/' && n === '*') { state = 'block'; i++; continue; }
    if (c === '"' || c === "'" || c === '`') { state = 'str'; quote = c; continue; }
    if (c === '/' && (i === 0 || opensRegex(prevNonSpace(SRC, i)))) { state = 'regex'; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return SRC.slice(start, i + 1); }
  }
  throw new Error(`${sig} 的花括号没配平`);
}

function prevNonSpace(src, i) {
  for (let j = i - 1; j >= 0; j--) {
    const c = src[j];
    if (c !== ' ' && c !== '\t' && c !== '\n') return c;
  }
  return '';
}

function loadMd() {
  const { escapeHtml } = getUtilExports();
  const md = scanFn('function md(text, opts)');
  // md() 依赖的辅助闭包。**逐个从真源码切**，不手写副本 ——
  // 少切一个就是 `X is not defined`（第一版漏了 `_isTableRow` / `_isSepRow`）。
  // 依赖清单从 `md()` 与 `_renderTables` / `_renderLists` 的调用里读出来的。
  const HELPERS = [
    '_splitRow', '_isSepRow', '_isTableRow', '_alignOf', '_alignStyle',
    '_renderTables', '_renderLists', '_safeUrl',
  ];
  const helpers = HELPERS.map(sig => scanFn('function ' + sig)).join('\n');
  // ⚠ 模块级**正则常量**也要切：`_renderTables` 走到表格判断时会用
  //   `_SEP_CELL_RE`，而它不是函数。第一版 loader 只切函数，
  //   于是载荷里一出现 markdown 表格就 `ReferenceError` ——
  //   装置在真载荷上炸掉，而不是给出结论。
  const consts = (SRC.match(/^ {2}const _[A-Z_]+ = .*;$/gm) || []).join('\n');
  const src = `${consts}\n${helpers}\n${md}\nreturn md;`;
  try {
    return new Function('escapeHtml', src)(escapeHtml);
  } catch (e) {
    throw new Error(`切出的 escapeHtml/md 跑不起来：${e.message}`);
  }
}

const md = loadMd();
// 导出给端到端脚本用（「真后端载荷 → 真 md() → 看渲染结果」那一段），
// 免得那里再抄一份 md() —— 副本测不出真代码的回归。
export { loadMd, md };
let failed = 0;
function check(name, cond, detail) {
  if (cond) { console.log(`  ok   ${name}`); return; }
  failed++;
  console.log(`  FAIL ${name}${detail ? `\n       ${detail}` : ''}`);
}

// ── ① 字面星号不许产生斜体 ──────────────────────────────────────────
{
  // 逐行照抄真库的抽取件片段（`3D-FRONT* denotes` / `alignment * 2.0` / 脚注星）
  const raw = [
    'Saugat Adhikari1\\*',
    'Ashok Prasad Neupane1\\*',
    '\\*Equal contribution',
    'reward = (dist - 3.0) + (alignment \\* 2.0) if visibility else -2.0',
    'Here, 3D-FRONT\\* denotes the subset of 3D-FRONT scenes.',
    'Abstract',
    'Synthetic 3D scene generation is increasingly used as a data source.',
  ].join('\n\n');
  const out = md(raw, {});
  check('字面星号一个都不产生 <em>', !out.includes('<em>'), out.slice(0, 200));
  check('脚注星还原成星号', out.includes('Adhikari1*'), out.slice(0, 200));
  check('公式里的乘号还原成星号', out.includes('(alignment * 2.0)'), out.slice(0, 240));
  check('占位符/反斜杠不许漏到界面上', !out.includes('\\') && !out.includes('\u0000'),
    JSON.stringify(out.slice(0, 200)));
}

// ── ② 真斜体必须还在 ───────────────────────────────────────────────
{
  const out = md('这是 *真斜体*，后面还有 normal text。', {});
  check('真斜体仍渲染成 <em>', out.includes('<em>真斜体</em>'), out);
  check('真粗体仍渲染成 <strong>', md('**粗**', {}).includes('<strong>粗</strong>'));
  // 转义与强调混在一段里也必须各归各位
  const mixed = md('Adhikari1\\* and *italic* here.', {});
  check('转义星号与真斜体共存时各归各位',
    mixed.includes('Adhikari1*') && mixed.includes('<em>italic</em>'), mixed);
}

// ── ③ 未转义的裸星号仍按老规矩配对（不静默改语义）─────────────────
{
  const out = md('a * b * c', {});
  check('未转义的成对星号照旧变斜体（老行为不变）', out.includes('<em>'), out);
}

// ⚠⚠ **退出码必须跟着判据走**。
//   这份判据是手写的 check()（不是 node:test 的 assert），第一版只在末尾
//   打印 `FAIL` 却照样 `process.exit(0)` —— 于是变异台跑出来是「绿色」，
//   而屏幕上明明写着 FAIL。判据不能变红 = 它压根没在测那件事。
//   变异台实测：把 `md()` 的转义识别改成不认，星号立刻跨块配对出 `<em>`
//   （`Saugat Adhikari1\<em>…Ashok Prasad Neupane1\</em>` = 用户看到的整篇斜体），
//   而判据当时是绿的。
process.exitCode = failed ? 1 : 0;
if (failed) console.log(`\n${failed} 条判红`);
