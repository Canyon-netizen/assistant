/**
 * app/frontend/tests/close_detail_back.test.mjs
 *
 * 守卫：从引用点进论文后点「返回列表」，**不能**显示「后端响应看不懂」。
 *
 * 背景（2026-10-03 源码逐层复现）
 * -----------------------------------------
 * 完整死路链路，每一环都在活代码里：
 *
 *  1. chat.js 的 `openCite`（papers.js:2294 由 renderSources 的委托调起）
 *     → `global.setActivity('papers')` + `openPaper(cid)`
 *  2. `setActivity` 走 chat.js:2893 那个顶层函数，它把单参数形式兼容成
 *     `Chat.setActivity('papers')`。这一步是对的，不是 bug。
 *  3. `Chat.setActivity`（chat.js:1840）把 `[data-view-panel="papers"]` 显示出来，
 *     然后 `const loader = VIEW_LOADERS[name]` —— 而 VIEW_LOADERS
 *     （chat.js:1832-1838）只有 history / skills / files / workflows / proactive，
 *     **没有 papers 键** ⇒ `loader` 是 undefined ⇒ 这一整段被跳过。
 *     ⇒ 面板显示出来了，但**列表一个字节都没加载**。
 *  4. `openPaper(cid)` 自己单独去 GET /api/papers/{id}，**这一步是成功的**。
 *  5. 用户读完点「返回列表」→ `closeDetail()`。原来它只调 `paintLibrary()`，
 *     而 `_lib.listData` 还是初始值 `null`（papers.js:1203）。
 *  6. `emptyStateKind(null, _lib)`（papers.js:1372）第一行就
 *     `if (!data || typeof data !== 'object') return 'unknown';`
 *  7. `'unknown'` 的文案（papers.js:1442）是
 *     「❓ 后端响应看不懂 / 没有 papers 字段。」
 *
 * ⇒ 用户上一秒才成功从后端取到那篇论文，下一秒被告知后端响应看不懂。
 *   而且这不是「猜错」：`unknown` 分支的注释自陈是**故意**留的出口
 *   （"这时候判成「库里没论文」就是在编"），它本身是对的；
 *   错的是 closeDetail 没去把数据取回来。
 *
 * ## 实测反证：后端没病
 * 父会话对真库实测 `GET /api/papers?limit=1` → total=837，响应正常。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const PAPERS_JS = readFileSync(join(FRONT, 'js/papers.js'), 'utf8');
const CHAT_JS = readFileSync(join(FRONT, 'js/chat.js'), 'utf8');

/** 取 `function closeDetail() {` 的源码，补回收尾括号 */
function sliceFunction(src, sig) {
  const i = src.indexOf(sig);
  assert.ok(i > 0, `找不到 ${sig}`);
  const j = src.indexOf('\n  }\n', i);
  assert.ok(j > i, `${sig} 没找到结尾`);
  return src.slice(i, j) + '\n  }';
}

const CLOSE_DETAIL_SRC = sliceFunction(PAPERS_JS, 'function closeDetail() {');

// ── 1. 根因：setActivity 的 VIEW_LOADERS 没有 papers ────────────

test('VIEW_LOADERS 里确实没有 papers —— 这就是列表从没被加载的原因', () => {
  const i = CHAT_JS.indexOf('const VIEW_LOADERS = {');
  assert.ok(i > 0, '找不到 VIEW_LOADERS');
  const j = CHAT_JS.indexOf('};', i);
  const block = CHAT_JS.slice(i, j);
  assert.ok(
    !/\bpapers\s*:/.test(block),
    'VIEW_LOADERS 里若已加了 papers，本测试的根因描述就过期了，要回来改判据',
  );
});

test('setActivity 对缺失 loader 是「跳过」而不是报错（所以全程静默）', () => {
  // loader 缺失时整段被 if (loader) 跳过，没有任何提示 → 这就是零报错的原因
  assert.ok(/const loader = VIEW_LOADERS\[name\];/.test(CHAT_JS));
  assert.ok(/if \(loader\) \{/.test(CHAT_JS),
    'setActivity 应是 `if (loader) {` 跳过缺失的 loader');
});

// ── 2. 修复本体：closeDetail 必须把列表补拉回来 ────────────────

test('closeDetail 在 listData 为 null 时会调 loadLibrary', () => {
  assert.ok(/loadLibrary\(/.test(CLOSE_DETAIL_SRC),
    'closeDetail 必须在列表从未加载过时补拉一次，否则会渲染出「后端响应看不懂」');
  assert.ok(/_lib\.listData\s*===\s*null/.test(CLOSE_DETAIL_SRC),
    '补拉的前提必须是 listData 为 null（列表从未加载过）');
  assert.ok(/paintLibrary\(\);/.test(CLOSE_DETAIL_SRC),
    'closeDetail 仍应调用 paintLibrary()');
});

test('行为：listData 为 null → 补拉一次列表', () => {
  const { loads, paints } = runCloseDetail({ listData: null });
  assert.strictEqual(loads, 1, '列表从未加载过，必须补拉一次');
  assert.ok(paints >= 1, '仍要重绘');
});

test('行为：listData 已有 → 不重复请求（保住筛选条件与滚动位置）', () => {
  const { loads, paints } = runCloseDetail({ listData: { db_exists: true, total: 837 } });
  assert.strictEqual(loads, 0, '已有列表时不该发多余请求');
  assert.ok(paints >= 1, '仍要重绘');
});

test('行为：listData 已有但为空库（{total:0}）也不重复请求', () => {
  // 「空」是合法状态，不是「没加载过」——用 null 判而不是用 falsy 判
  const { loads } = runCloseDetail({ listData: { db_exists: false, total: 0 } });
  assert.strictEqual(loads, 0,
    '空库是真实状态，不该每次返回都重新拉（那会让用户每次点返回都等一次网络）');
});

// ── 3. emptyStateKind 的 unknown 分支本身是对的，别顺手改它 ────

test("'unknown' 分支仍在（防御性出口不能被改成「判成库里没论文」）", () => {
  assert.ok(
    /if \(!data \|\| typeof data !== 'object'\) return 'unknown';/.test(PAPERS_JS),
    "emptyStateKind 对无法识别的响应必须仍判 'unknown'，不能改成编一个「库里没论文」",
  );
});

test("'unknown' 的文案仍是「后端响应看不懂」——本修复不改文案，改的是数据来源", () => {
  assert.ok(/后端响应看不懂/.test(PAPERS_JS),
    '若这条文案已被改掉，说明修法换了路子，判据要重写');
});

// ── 4. 真跑 closeDetail ───────────────────────────────────────

function runCloseDetail({ listData }) {
  const _lib = {
    detail: { id: 'x' }, detailId: 'x', detailError: '', detailLoading: true,
    fulltext: { text: '...' }, fulltextError: '', fulltextLoading: true,
    listData,
  };
  let loads = 0;
  let paints = 0;
  const _detailGate = { invalidate() {} };
  const _ftGate = { invalidate() {} };
  // 2026-10-17：closeDetail 新增论文解读状态清理 ⇒ 多一个需要作废的 gate。
  // 这里补 stub 是**判据跟着产品契约走**，不是把断言放宽。
  const _digestGate = { invalidate() {} };
  const loadLibrary = () => { loads += 1; return Promise.resolve(); };
  const paintLibrary = () => { paints += 1; };

  // ⚠️ 必须把被抽出来的函数**返回**出来再调用。
  //   `new Function(..., src)` 的函数体是一句函数**声明**：它只把 closeDetail
  //   声明进局部作用域，不会自动执行。直接 fn(...) 的话被测函数一次都没跑，
  //   断言「补拉了 1 次」就永远读到 0 —— 而那不是产品的错，是仪器没接线。
  const make = new Function(
    '_lib', '_detailGate', '_ftGate', '_digestGate', 'loadLibrary', 'paintLibrary',
    CLOSE_DETAIL_SRC + '\nreturn closeDetail;',
  );
  const closeDetail = make(_lib, _detailGate, _ftGate, _digestGate, loadLibrary, paintLibrary);
  closeDetail();

  return { _lib, loads, paints };
}
