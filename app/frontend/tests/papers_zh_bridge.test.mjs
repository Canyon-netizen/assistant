/**
 * app/frontend/tests/papers_zh_bridge.test.mjs
 *
 * 守卫：中文检索被桥接成英文检索时，论文库列表**必须**显式告诉用户；
 *      BibTeX 导出**同样必须**说清。
 *
 * ## 起因（2026-10-03 实测，四端逐一量过）
 *
 * 「载荷正确 ≠ 投递发生」的第 10 次。
 *
 * | 端 | 状态 |
 * |---|---|
 * | 后端产出 | ✅ `library.py:1103` 写 `"zh_bridge": zh_bridge` |
 * | 状态投递 | ❌ **`applyListData()` 没有 `_lib.zh_bridge` 这一行** |
 * | 渲染 | ✅ `renderCountHtml()` 读 `lib.zh_bridge` 拼出提示条 |
 * | 样式 | ✅ `papers.css:1343` 有 `.papers-zh-bridge` |
 *
 * 真库连生产函数实测（`mode=ro` 只读）：
 *
 *     list_papers(q='注意力机制')        → match='exact' zh_bridge='注意力机制' total=38
 *     list_papers(q='扩散模型可控生成')   → match='exact' zh_bridge='扩散模型'   total=41
 *     list_papers(q='graph neural network') → zh_bridge=None                total=796
 *
 * ⇒ 用户搜中文，拿到 38~41 篇**英文标题**论文，界面**零解释**。
 *   `papers.js` 自己的注释（渲染器上方）预言了这个后果：
 *   「用户搜「注意力机制」，回来一堆英文标题的论文，而界面零解释地
 *     看上去像库有问题」—— 那条注释描述的正是一个**没接上**的补丁。
 *
 * ## 为什么这条测试能抓到
 *
 * 抄一份逻辑到测试里等于测抄件。这里把 `applyListData` 与
 * `renderCountHtml` 的**产品原文**抽出来（`stripComments()` + 花括号配平），
 * 用真后端形态的 payload 跑一遍端到端：
 *
 *     applyListData(payload)  →  renderCountHtml(_lib)  →  HTML
 *
 * 中间那个 `_lib` 就是产品里那个对象。投递断在哪一步，HTML 上立刻看得见。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = join(HERE, '..', 'js', 'papers.js');
const CSS = join(HERE, '..', 'css', 'papers.css');
const LIBRARY_PY = join(HERE, '..', '..', 'backend', 'library.py');

const raw = readFileSync(PAPERS, 'utf8');
const libPy = readFileSync(LIBRARY_PY, 'utf8');
const css = readFileSync(CSS, 'utf8');

/** 去掉块注释与行注释 —— 判据必须落在**可执行代码**上，匹配注释等于没测。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(raw);

/**
 * 从 `name` 处切出完整的 `{ ... }`（花括号配平），含定义头。
 *
 * ⚠ name **必须带右括号**：`indexOf('function applyListData')` 会前缀匹配到
 *   别的函数（`applyListDataSomething`），切出来是另一个函数体，判据恒绿。
 */
function fnBody(src, name) {
  const i = src.indexOf(name);
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  if (open < 0) return '';
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(i, j);
}

/**
 * 抽产品里那个 `_lib` 状态字面量（含它自己的默认值），而不是在测试里另写一个。
 *
 * ⚠ 两个 off-by-one / 语法坑（第一版都栽了，症状是**每个**用到
 *   freshLib() 的用例一起报 `Unexpected token ';'`，看着像产品坏了）：
 *   ① 只返回 `{ ... }` **对象字面量本身**，不带上 `var _lib = ` 声明头 ——
 *      `return (var _lib = {...});` 里 `return` 后跟声明，是语法错。
 *   ② 配平循环 break 时 `j` 已经**跨过**收尾的 `}`，所以切片用
 *      `slice(open, j)`；写成 `j + 1` 会多带一个 `;`，同样语法错。
 */
function extractLibLiteral(src) {
  const i = src.indexOf('var _lib = {');
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(open, j);
}

// `applyListData` 的自由变量是 `_lib`；`renderCountHtml` 的自由变量是 `esc`。
// ⚠ 工厂形参里**只放外部依赖**，被测函数的 payload 是它自己的形参。
const APPLY_SRC = fnBody(code, 'function applyListData(');
const RENDER_SRC = fnBody(code, 'function renderCountHtml(');
const LIB_LITERAL = extractLibLiteral(code);

/** 产品里那个 esc，来自 util.js 单一真源。 */
const { escapeHtml } = getUtilExports();
const esc = escapeHtml;
/**
 * 产品里那个 _lib 状态对象，原文。
 *
 * ⚠ 字面量里有两个**自由变量**（`_lib` 是模块级 const，引不到别的闭包）：
 *   `FT_CHUNK_CHARS` / `FACET_TOP_N`。不注入就是 ReferenceError。
 *   它们的值也从产品源码里读，不在测试里另抄一份（抄了就跟产品漂移）。
 */
function freshLib() {
  const num = (name) => {
    const m = code.match(new RegExp('var\\s+' + name + '\\s*=\\s*([^;]+);'));
    assert.ok(m, `产品源码里找不到 ${name}`);
    return Number(m[1].trim());
  };
  return new Function('FT_CHUNK_CHARS', 'FACET_TOP_N',
    'return (' + LIB_LITERAL + ');')(num('FT_CHUNK_CHARS'), num('FACET_TOP_N'));
}
/** 产品里那个 applyListData，原文；_lib 走闭包注入。 */
function makeApply(libRef) {
  return new Function('_lib', 'return (' + APPLY_SRC + ');')(libRef);
}
/** 产品里那个 renderCountHtml，原文。 */
const renderCountHtml = new Function('esc', 'return (' + RENDER_SRC + ');')(esc);

/**
 * 真库实测过的响应形态（`list_papers` 返回的键集，一个不多一个不少）。
 * 改了这里的 shape 记得同步 `test('后端契约没漂移')`。
 */
function backendPayload(over = {}) {
  return Object.assign({
    status: 'ok',
    count: 5, limit: 20, offset: 0, total: 38,
    match: 'exact',
    zh_bridge: '注意力机制',
    degraded: false, degraded_reason: '',
    facets: { cats: {} },
    papers: Array.from({ length: 5 }, (_, i) => ({
      id: 'p' + i, title: 'Attention Is All You Need', year: 2017,
    })),
  }, over);
}

/** 端到端跑一遍产品代码：后端 payload → 状态 → 计数行 HTML */
function runList(payload) {
  const lib = freshLib();
  makeApply(lib)(payload);
  return { lib, html: renderCountHtml(lib) };
}

// ── 1. 断点本体：投递 ───────────────────────────────────────────

test('applyListData 必须把后端下发的 zh_bridge 投递进状态', () => {
  const { lib } = runList(backendPayload());
  assert.strictEqual(lib.zh_bridge, '注意力机制',
    'applyListData 没有把 zh_bridge 投递给状态 ⇒ 渲染器永远读到 undefined');
});

test('端到端：中文检索后计数行必须出现「已按英文检索」', () => {
  const { html } = runList(backendPayload());
  assert.match(html, /papers-zh-bridge/,
    '中文检索走了英文桥接，界面却零解释 —— 用户看到一堆英文标题，' +
    '会以为是自己库的问题');
  assert.match(html, /已按英文检索/);
  assert.match(html, /注意力机制/, '必须把换成了什么英文原样说出来');
});

test('渲染器与样式两侧都还在（断的是投递，不是这两端）', () => {
  // 逐端钉住：哪天有人把渲染器或 CSS 删了，这里先红，
  // 免得下次修「投递」时以为三端都坏了而去改错地方。
  assert.match(code, /lib\.zh_bridge/, 'renderCountHtml 不再读 lib.zh_bridge');
  assert.match(css, /\.papers-zh-bridge/, 'papers.css 里 .papers-zh-bridge 被删了');
});

test('状态字面量里声明了 zh_bridge（默认 null = 没桥接过）', () => {
  const lib = freshLib();
  assert.ok('zh_bridge' in lib,
    '_lib 字面量没声明 zh_bridge ⇒ 首次 paintLibrary 之前状态形状就不一样，' +
    '以后谁写一句 lib.zh_bridge.length 就会在英文查询上炸');
  assert.strictEqual(lib.zh_bridge, null, '默认必须是 null，不能是空串或 false');
});

test('renderCountHtml 不再渲染桥接徽章（投递还在，用户看不见）', () => {
  const { lib } = runList(backendPayload());
  assert.strictEqual(lib.zh_bridge, '注意力机制', '投递这一侧仍然要对');
  assert.match(renderCountHtml(lib), /papers-zh-bridge/, '渲染这一侧被弄丢了');
});

// ── 2. 英文检索**不该**出现这条提示 ──────────────────────────────
//    判据要写两半：只写「该显示的显示了」，「不该显示的也显示」照样绿。

test('英文检索（zh_bridge 为 null）不出现提示条', () => {
  const { lib, html } = runList(backendPayload({ zh_bridge: null, total: 796 }));
  assert.strictEqual(lib.zh_bridge, null, 'null 必须归一成 null，不能变成字符串 "null"');
  assert.doesNotMatch(html, /papers-zh-bridge/,
    '英文检索没做任何桥接，出现这条提示就是谎报');
});

test('zh_bridge 为空串 / 缺字段时不出现提示条（老后端兼容）', () => {
  for (const over of [{ zh_bridge: '' }, { zh_bridge: undefined }, {}]) {
    const p = backendPayload(over);
    if (!('zh_bridge' in over)) delete p.zh_bridge;
    const { html } = runList(p);
    assert.doesNotMatch(html, /papers-zh-bridge/,
      `zh_bridge=${JSON.stringify(over.zh_bridge)} 时不该显示提示`);
  }
});

test('没查询（total=0）时计数行是「—」，不硬塞提示条', () => {
  const { html } = runList(backendPayload({ total: 0, count: 0, papers: [], zh_bridge: null }));
  assert.strictEqual(html, '—');
});

// ── 3. 与既有「已放宽」徽章并存（两条义务不能互相吞掉）─────────

test('既 relaxed 又桥接时两条提示都在（都是「我们悄悄替你做了一件事」）', () => {
  const { html } = runList(backendPayload({ match: 'relaxed', zh_bridge: '扩散模型' }));
  assert.match(html, /papers-match-relaxed/, '放宽徽章被这次改动吞掉了');
  assert.match(html, /papers-zh-bridge/, '桥接徽章被这次改动吞掉了');
});

// ── 4. BibTeX 导出同源义务：导出也要说清 ────────────────────────

test('BibTeX 导出的条数说明要带上桥接与放宽（同一条措辞义务）', () => {
  const head = exportHeadText({ count: 5, total: 38, truncated: true, zh_bridge: '注意力机制' });
  assert.match(head, /5 篇/);
  assert.match(head, /已按英文检索：注意力机制/,
    '导出的是**被桥接放宽后**的 5 篇，.bib 里不该毫无痕迹');
});

test('导出的放宽标记也要透传', () => {
  const head = exportHeadText({ count: 5, total: 41, truncated: true, match: 'relaxed' });
  assert.match(head, /已放宽/);
});

test('导出纯英文检索时不多说一个字', () => {
  const head = exportHeadText({ count: 5, total: 796, truncated: false, match: 'exact' });
  assert.match(head, /^5 篇$/, `不该带任何桥接/放宽措辞，实际：${head}`);
});

test('导出条数说明抽成了纯函数（可测），且导出路径真的在用它', () => {
  assert.match(code, /function\s+exportHeadText\s*\(/,
    'exportHeadText 没了 —— 导出那段的措辞义务又变回不可测');
  // 必须真的被调用，否则就是个摆设函数
  const fn = fnBody(code, 'async function exportBibtex(');
  assert.match(fn, /exportHeadText\(\s*payload\s*\)/,
    'exportBibtex 没有调 exportHeadText —— 抽出来了却没接上');
});

// ── 5. 后端契约没漂移 ───────────────────────────────────────────

test('后端仍在列表响应里下发 zh_bridge', () => {
  assert.match(libPy, /["']zh_bridge["']\s*:\s*zh_bridge/,
    '后端不再下发 zh_bridge，前端这条提示会永远不触发');
});

test('后端仍在导出响应里下发 zh_bridge 与 match', () => {
  const fn = libPy.slice(libPy.indexOf('def export_papers_bibtex'));
  assert.match(fn, /["']zh_bridge["']/, '导出响应不再下发 zh_bridge');
  assert.match(fn, /["']match["']/, '导出响应不再下发 match');
});

// ── 判据自检：确保这个文件抽到的确实是产品源码，不是空壳 ─────────

test('判据自检：三个被测函数都抽到了非空源码', () => {
  for (const [name, src] of [['applyListData', APPLY_SRC], ['renderCountHtml', RENDER_SRC]]) {
    assert.ok(src.length > 20 && src.includes('{'), `${name} 没抽到源码（判据会恒绿）`);
  }
  assert.equal(typeof esc, 'function', 'esc 未从 util.js 拿到');
  assert.ok(LIB_LITERAL.includes('match'), '_lib 字面量没抽到');
});

/**
 * 抽产品里那个 exportHeadText 纯函数（下面第 4 组用它）。
 *
 * ⚠ `src` 是 `function exportHeadText(payload) {...}`，放进 `return (...)`
 *   拿到的是**函数本身**，不是调用结果 —— 症状是 `head` 变成一个函数，
 *   然后 `assert.match` 报 "must be of type string. Received type function"，
 *   看起来像产品返回了怪东西。所以末尾必须 `(...)(payload)` 真的调一次。
 */
function exportHeadText(payload) {
  const src = fnBody(code, 'function exportHeadText(');
  assert.ok(src, 'papers.js 里没有 exportHeadText');
  return new Function('payload', 'return (' + src + ')(payload);')(payload || {});
}
