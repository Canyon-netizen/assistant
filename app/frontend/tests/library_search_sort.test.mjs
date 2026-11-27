/**
 * app/frontend/tests/library_search_sort.test.mjs
 *
 * 论文库搜索框：有查询时按**相关性**排，没查询时按时间排。
 *
 * ## 实测（2026-10-03，真库 837 篇）
 *
 * 同样搜 `steering vector`（437 篇命中）：
 *
 *     sort=date       前 4：iARCS(3D 场景生成) / Online Security /
 *                          Neural ODE —— **没有一条**讲 steering vector
 *     sort=relevance  前 4：Harnessing the Latent Space: From Steering
 *                          Vectors… / Inverted Detection and Control in
 *                          Steering Vectors / On the Limits of Steering Vectors
 *
 * 搜 `检索增强生成` 同理：date 给的是 multi-agent 论文，
 * relevance 给的是 "RING: Retrieval-Internalized Generation" /
 * "GRASP: …Agentic RAG"。
 *
 * 搜索框**能用**（返回 437 条），但排序让它看起来像坏了 ——
 * 而用户不会怀疑排序，只会觉得这个库搜不准。
 *
 * 本文件第 38 行的契约早就写着「有 q 默认按 bm25 相关性」：
 * 契约是对的、代码是错的，**文档与实现分家**。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

function code(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

/**
 * 把切出来的具名函数变成可调用的表达式。
 *
 * ⚠ 第一版写的是 `new Function(..., 'return ' + fn)`，而 fn 是
 *   `function listQuery(state){…}` —— `'return function listQuery(…){…}'`
 *   返回的是**函数本身**不是调用结果，于是断言拿到的全是 `null`。
 *   必须写成 `(fn)(args)` 才真的调用。
 *   下面 assertCall 专门钉住这个：拿到的东西不是字符串就当场报，
 *   而不是让一串断言以"值不对"的样子误导人。
 */
function makeCall(src, names) {
  return new Function(...names, 'return (' + src + ')(_lib)');
}
function assertCall(v, what) {
  assert.equal(typeof v, 'string', what + '：没真正调用函数，拿到的是 ' + typeof v);
}

/** 跑真实的 effectiveSort。 */
const effSrc = cutFn(SRC, 'function effectiveSort(');
const effFn = makeCall(effSrc, ['_lib']);
const eff = (state) => effFn(state);

/** 从 listQuery 的 query 串里读出 sort= 的值。 */
const lqSrc = cutFn(SRC, 'function listQuery(');
const effRaw = new Function('_lib', 'return (' + effSrc + ')(_lib)');
// ⚠ 2026-10-03：`listQuery` 的筛选部分已抽成 `addFilterParams(parts, s)`
//   （与 `bibQuery` 共用一份清单，杜绝「两边各抄一遍、有一处先漂」）。
//   于是这个「切出来单独 eval」的手法**多了一个同级依赖**：只切 listQuery
//   会得到 `addFilterParams is not defined`。
//   正解是把依赖也**真切出来**注入，而不是塞个空壳桩 —— 塞桩会让这个文件
//   在 addFilterParams 坏掉时照样全绿，而它本来就在管 query 串的拼装。
const afSrc = cutFn(SRC, 'function addFilterParams(');
const dimsMatch = SRC.match(/var FILTER_DIMS = (\[[^\]]*\]);/);
assert.ok(dimsMatch, '找不到 FILTER_DIMS 清单（papers.js 结构变了？）');
const FILTER_DIMS = new Function('return ' + dimsMatch[1])();
assert.ok(FILTER_DIMS.length >= 8, 'FILTER_DIMS 维度太少：' + JSON.stringify(FILTER_DIMS));
const afRaw = new Function('parts', 's', 'qsAdd', 'FILTER_DIMS',
  'return (' + afSrc + ')(parts, s, qsAdd, FILTER_DIMS)');
const lqFn = makeCall(lqSrc, ['_lib', 'qsAdd', 'effectiveSort', 'addFilterParams']);

function sortSentBy(state) {
  const parts = [];
  const qsAdd = (arr, k, v) => {
    if (v === '' || v == null) return;
    arr.push(encodeURIComponent(k) + '=' + encodeURIComponent(String(v)));
  };
  const addFilterParams = (p, s) => afRaw(p, s, qsAdd, FILTER_DIMS);
  const q = lqFn(state, qsAdd, effRaw, addFilterParams);
  assertCall(q, 'listQuery');
  const m = /(?:^|&)sort=([^&]*)/.exec(q);
  return m ? decodeURIComponent(m[1]) : null;
}

// ── 核心行为 ─────────────────────────────────────────────────────

test('★ 有查询且用户没选过排序时，按相关性发', () => {
  assert.equal(sortSentBy({ sort: 'date', q: 'steering vector' }), 'relevance',
    '有查询却按时间排 —— 搜索框看起来像坏了');
});

test('没有查询时按时间（论文库没查询时本来就是在浏览）', () => {
  assert.equal(sortSentBy({ sort: 'date', q: '' }), 'date');
});

test('只有空格的查询不算查询', () => {
  assert.equal(sortSentBy({ sort: 'date', q: '   ' }), 'date',
    '空白 q 被当成查询 ⇒ 没有任何查询依据却按相关性排');
});

// ── 尊重用户显式选择 ─────────────────────────────────────────────

test('★ 用户主动选过「时间」后，即使有查询也按时间', () => {
  assert.equal(sortSentBy({ sort: 'date', sortTouched: true, q: 'steering vector' }),
    'date', '覆盖了用户的显式选择 —— 用户要按时间看就给他时间');
});

test('用户选过「相关性」后，无查询时也照他选的走（后端会退回时间序）', () => {
  assert.equal(eff({ sort: 'relevance', sortTouched: true }), 'relevance');
});

// ── 指示器必须与实际行为一致 ─────────────────────────────────────

test('★ 排序下拉框显示的是**实际生效**的排序', () => {
  // 不这么做：用户没动过排序、打了查询、结果按相关性排，
  // 而下拉框还亮着「时间」—— 界面在说一件不成立的话，
  // 用户会转而去怀疑「相关性排序有问题」。
  const shell = code(cutFn(SRC, 'function shellHtml('));
  assert.ok(/effectiveSort\(_lib\)/.test(shell),
    "下拉框还在比 _lib.sort —— 显示的排序与实际发出去的不是一个");
  assert.ok(!/s\.v === _lib\.sort/.test(shell),
    '下拉框仍在拿 _lib.sort 做 selected 判断');
});

// ── 状态生命周期 ─────────────────────────────────────────────────

test('用户改排序时记下「主动选过」', () => {
  const ch = code(cutFn(SRC, 'function onPanelChange('));
  assert.ok(/_lib\.sortTouched\s*=\s*true/.test(ch),
    '改排序没记 sortTouched —— 下一个字符一敲就又被覆盖回相关性');
});

test('★ 清空筛选时一起清掉 sortTouched', () => {
  // ⚠ 必须**锚到重置块内**再找。第一版写的是全文件
  //   /sortTouched:\s*false/.test(SRC) —— 而状态默认值里也有一处
  //   `sortTouched: false`，所以把**重置里那一处**删掉，断言照样绿。
  //   S7 变异就是这么活下来的。（锚点太宽：命中错的地方，
  //   如果期望值恰好一样就永远查不出来。）
  const at = SRC.indexOf('var fresh = {');
  assert.ok(at > 0, '找不到重置状态的对象');
  const seg = SRC.slice(at, at + 900);
  assert.ok(/sortTouched:\s*false/.test(seg),
    '重置里没有清 sortTouched —— "清空筛选"之后还生效着上次的排序选择');
});

test('状态默认值里有 sortTouched: false', () => {
  // 状态是裸对象字面量，没有 defaultState() 可切 —— 直接在声明它的
  // 那一段里找。（第一版我写的是 cutFn(SRC,'function defaultState(')，
  // 那个函数不存在，判据自己报错 —— 红的理由是判据自己，不是产品。）
  const at = SRC.indexOf('sort: \'date\', limit: 20, page: 0,');
  assert.ok(at > 0, '找不到状态默认值的声明位置');
  const seg = SRC.slice(at, at + 400);
  assert.ok(/sortTouched:\s*false/.test(seg),
    '状态默认值里没有 sortTouched —— effectiveSort 读到 undefined，' +
    '而 undefined 是假值，于是"用户选过"永远判不出来');
});

// ── 文档与实现不许再分家 ─────────────────────────────────────────

test('文件头的契约与实现一致', () => {
  // 这条守的是根因：契约第 38 行写着「有 q 默认按 bm25 相关性」，
  // 而代码发的是 date —— 契约正确、实现错误，于是"照着文档验收"的人
  // 会认为功能已经在了。
  const head = SRC.slice(0, SRC.indexOf('*/'));
  assert.ok(/有 q 默认按 bm25 相关性/.test(head), '契约注释被删了/改写了');
  assert.ok(/function effectiveSort/.test(SRC), '实现里没有 effectiveSort —— 契约不成立');
});
