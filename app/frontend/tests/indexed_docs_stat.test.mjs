/**
 * app/frontend/tests/indexed_docs_stat.test.mjs
 *
 * 守卫：空态页「已索引文档」这个数字必须是**论文库里的真实篇数**。
 *
 * 背景（2026-10-03 源码复现 + 4 个真后端实测）
 * -------------------------------------------
 * `app/frontend/js/chat.js` 的 `loadWorkspaceStats()` 原来这么填这个格子：
 *
 *     const resp = await fetch('/api/memory/stats');
 *     const longFacts = (data.long && data.long.facts) || 0;
 *     const midNotes  = (data.mid  && data.mid.notes ) || 0;
 *     _setStat('stat-docs', _fmtCount(longFacts + midNotes));
 *
 * 而 `app/frontend/index.html:485` 上那个格子的标签写的是「已索引文档」。
 *
 * ⇒ 字段名对得上，语义完全对不上：算的是**记忆条数**，显示的是**论文篇数**。
 *
 * 真后端实测（同一台机器上 4 个 uvicorn 实例）：
 *     /api/memory/stats  → long.facts + mid.notes = 6
 *     /api/papers/stats  → papers = 837 / chunks = 51958
 *
 * ⇒ 侧栏写「已索引文档 6」，库里其实有 837 篇论文，**差 139 倍**。
 *   而这恰好是研究者提问之前会先瞄一眼、用来判断「我的库到底灌进去没有」的数字。
 *
 * ## 这个测试为什么用「抽出真源码来跑」而不是静态匹配
 *
 * 抄一份逻辑到测试里，等于测的是抄件不是产品（改坏了产品测试照样绿）。
 * 所以这里把 chat.js 里**那段真实源码文本**抽出来，用 `new Function` 注入
 * 依赖后在受控作用域里执行：fetch / el / _setStat / console 都是桩，
 * 但被测的那段 try/catch 一个字都是产品里的原文。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const CHAT_JS = readFileSync(join(FRONT, 'js/chat.js'), 'utf8');
const INDEX_HTML = readFileSync(join(FRONT, 'index.html'), 'utf8');
const LIBRARY_PY = readFileSync(join(ROOT, 'app/backend/library.py'), 'utf8');

/** 从 `sig` 起到下一个顶层 `\n  }` 为止的函数体（chat.js 缩进 2 空格） */
function sliceBetween(src, startMarker, endMarker) {
  const i = src.indexOf(startMarker);
  assert.ok(i > 0, `找不到起点标记：${startMarker}`);
  const j = src.indexOf(endMarker, i);
  assert.ok(j > i, `找不到终点标记：${endMarker}`);
  return src.slice(i, j);
}

// 被测的那段：注释块 + 完整的 try/catch
//
// ⚠ 结束标记从 `'    // 3) 常用 skill 数'` 改成 `'    // 3)'`
//   （2026-10-04）。原因是**注释文本当结构锚点**太脆：
//   本笔把第 3 段从「常用 skill 数」改成「可调用 skill 数」
//   （标签也从「常用」改成「可调用」，因为那个「常用」是假的），
//   而中文词一改，`indexOf(endMarker, i)` 就返回 -1
//   ⇒ `assert.ok(j > i)` 当场判红，而**报出来的样子像产品坏了**。
//
//   ⇒ 锚点改用**序号**（`// 3)`）：注释正文可以随便改，序号是它自己的身份。
//   ⚠ 同族（另一个仓库里踩过）：`slice(src.indexOf('function renderEditTool'))`
//     当锚点，删掉那个函数后 `indexOf` 返回 -1、`slice(a, -1)` **合法执行**，
//     守卫不会红、只会悄悄改变它检查的范围。
//   ⇒ 判据的锚点应当是**结构**或**稳定身份**，不是会被人改的说明文字。
const DOCS_BLOCK = sliceBetween(
  CHAT_JS,
  '    // 2) 已索引文档',
  '    // 3)',
);


// 真实实现的 _fmtCount（也从 chat.js 里抽，不另写一份）
//
// ⚠️ 结束标记是 '\n  }\n'，它**命中的是函数自己的收尾大括号**，
//    所以 sliceBetween 停在那里等于把 '}' 排除在外，拼出来的函数少一个花括号
//    → new Function 报 "Unexpected token ')'"。
//    本测试第一版就栽在这里。补回收尾括号。
const FMT_COUNT_SRC = sliceBetween(CHAT_JS, '  function _fmtCount(n) {', '\n  }\n') + '\n  }';

/** 真跑被测源码：给一份 fetch 响应，返回 stat-docs 最后被设成什么 */
async function runDocsBlock(response) {
  const calls = [];
  const fetchStub = async (url) => {
    calls.push(url);
    if (response.throwOnFetch) throw new Error('network down');
    return {
      ok: response.ok !== false,
      status: response.status || 200,
      json: async () => response.body,
    };
  };
  const elStub = () => ({ textContent: '' });
  const setStat = (id, val) => calls.push({ stat: id, value: val });
  const quietConsole = { warn() {}, log() {}, error() {} };

  // 被测源码里用到 fetch / _fmtCount / _setStat / el / console，
  // el 是给 _setStat 用的（_setStat 内部调 el(id)），一并注进去。
  //
  // 两个坑，都是本测试自己踩的，不是产品的问题：
  //  1) 那段源码里有 await，必须用 AsyncFunction 构造器 —— new Function 造的是
  //     普通函数，会报 "await is only valid in async functions"。
  //  2) **不要**把源码拼进模板字符串再传进去：被测代码的注释里只要出现反引号
  //     或 ${ }，模板字符串就提前结束，报 "Unexpected token ')'"。
  //     直接把源码当普通实参传，绕开全部转义。
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const fn = new AsyncFunction(
    'fetch', '_fmtCount', '_setStat', 'el', 'console',
    DOCS_BLOCK,
  );
  const fmtCount = new Function('return ' + FMT_COUNT_SRC.replace(/^\s*function/, 'function'))();

  await fn(fetchStub, fmtCount, setStat, elStub, quietConsole);

  const statCall = calls.filter((c) => c && typeof c === 'object').pop();
  return { urls: calls.filter((c) => typeof c === 'string'), value: statCall ? statCall.value : undefined };
}

// ── 1. 语义：读的是论文数，不是记忆条数 ──────────────────────────

test('stat-docs 读 /api/papers/stats，不读 /api/memory/stats', async () => {
  const { urls } = await runDocsBlock({ body: { status: 'ok', degraded: false, db_exists: true, papers: 837 } });
  assert.deepStrictEqual(urls, ['/api/papers/stats'],
    '「已索引文档」必须来自论文库端点');
});

test('不再出现 long.facts + mid.notes 的近似算法', async () => {
  // 这段是旧实现的核心：把记忆条数当成论文数
  assert.ok(!/data\.long\s*&&\s*data\.long\.facts/.test(DOCS_BLOCK),
    'stat-docs 不应再读 memory 的 long.facts');
  assert.ok(!/data\.mid\s*&&\s*data\.mid\.notes/.test(DOCS_BLOCK),
    'stat-docs 不应再读 memory 的 mid.notes');
});

test('真后端实测的 837 篇会如实显示 837', async () => {
  const { value } = await runDocsBlock({
    body: { status: 'ok', degraded: false, degraded_reason: null, db_exists: true, papers: 837, chunks: 51958 },
  });
  assert.strictEqual(value, '837',
    '真实库存 837 篇论文时，标签「已索引文档」必须显示 837');
});

// ── 2. 两种「0」必须分开 ────────────────────────────────────────

test('库真的空（degraded 且库不在磁盘上）→ 显示 0', async () => {
  // 真后端实测形态：端口 7861 那个实例就是这个样子
  const { value } = await runDocsBlock({
    body: { status: 'ok', degraded: true, degraded_reason: '库文件不存在', db_exists: false, papers: 0 },
  });
  assert.strictEqual(value, '0', '还没导入论文就是 0 篇，不该显示破折号');
});

test('库在磁盘上但读不出来（degraded + db_exists）→ 显示 —，不能谎报 0', async () => {
  // 这是本次修复特意分开的一支：报「0 篇」在库坏掉时是在骗人，
  // 用户会以为导入没生效，去反复导入一篇已经有的论文。
  const { value } = await runDocsBlock({
    body: { status: 'ok', degraded: true, degraded_reason: '数据库文件损坏', db_exists: true, papers: 0 },
  });
  assert.strictEqual(value, '—', '库坏了要显示未知，不是 0 篇');
});

// ── 3. 失败方向不能是「静默显示 0」 ──────────────────────────────

test('HTTP 500 → 显示 —', async () => {
  const { value } = await runDocsBlock({ ok: false, status: 500, body: { papers: 0 } });
  assert.strictEqual(value, '—', '后端挂了不能显示 0 篇');
});

test('后端报 status != ok → 显示 —', async () => {
  const { value } = await runDocsBlock({ body: { status: 'error', papers: 123 } });
  assert.strictEqual(value, '—', 'status 非 ok 时不能显示那个 papers');
});

test('网络异常 → 显示 —（而不是 0）', async () => {
  const { value } = await runDocsBlock({ throwOnFetch: true });
  assert.strictEqual(value, '—');
});

test('papers 缺失 / 非数字 → 显示 —（不能兜底成 0）', async () => {
  for (const bad of [undefined, null, 'abc', {}, NaN]) {
    const { value } = await runDocsBlock({ body: { status: 'ok', degraded: false, db_exists: true, papers: bad } });
    assert.strictEqual(value, '—', `papers=${String(bad)} 时应显示 —`);
  }
});

// ── 4. 标签与端点契约的后端侧事实 ───────────────────────────────

test('index.html 上那个格子的标签确实是「已索引文档」', async () => {
  assert.ok(/id="stat-docs"/.test(INDEX_HTML), 'index.html 找不到 stat-docs 节点');
  assert.ok(/已索引文档/.test(INDEX_HTML), 'index.html 上「已索引文档」标签不见了');
});

test('/api/papers/stats 注册在贪婪路由之前，不会被 paper_id="stats" 吃掉', async () => {
  // library.py 的注释自陈过这个坑：晚注册就会被 /api/papers/{paper_id} 抢先匹配。
  //
  // ⚠️ 判据必须匹配**注册语句**，不能只搜路由字符串：
  // 本测试第一版写的是 indexOf('/api/papers/{paper_id}')，命中的是文件开头
  // docstring 里对路由表的**罗列**，位置比真正的注册早得多，
  // 于是「注册顺序」这条判据恒为假 —— 那是仪器坏了，不是产品坏了。
  const exact = LIBRARY_PY.indexOf('app.get("/api/papers/stats")(stats)');
  const greedy = LIBRARY_PY.indexOf('@app.get("/api/papers/{paper_id');
  assert.ok(exact > 0, '没找到 /api/papers/stats 的注册语句');
  assert.ok(greedy > 0, '没找到贪婪路由注册 @app.get("/api/papers/{paper_id:path}")');
  assert.ok(exact < greedy,
    'stats 路由注册晚于贪婪路由，会被 paper_id="stats" 吃掉');
});
