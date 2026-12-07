/**
 * app/frontend/tests/papers_import_and_mode.test.mjs
 *
 * 守卫两件事（都是用户 2026-10-03 拍板的）：
 *
 *  A. 论文库页有**常驻**的「导入 PDF」入口
 *     之前整个界面没有任何导入入口：唯一能填论文目录的输入框
 *     `#ob-papers-folder` 在首启引导里，而 `openOnboarding()` 的唯一触发条件是
 *     「库里 0 篇」（js/assembler.js:229 `if (!total) openOnboarding()`）。
 *     库里一旦有论文那个入口就永远不出现 ⇒ 只能开终端跑 scripts/papers/ingest_dpr.py，
 *     而后端其实早就有 POST /onboarding/index + GET /onboarding/index-progress。
 *
 *  B. 统计行如实显示**检索模式**
 *     后端 `/api/papers/stats` 的 `embedded` 字段算了没人读（审计 A5），
 *     真实库 embedded=0 / chunks=51958 ⇒ 纯 BM25 关键词，
 *     而界面上完全看不出。用户因此以为「库里没有那篇论文」。
 *
 * ## 契约（**2026-10-02 父会话起真后端 curl 实测**，非读码推断）
 *
 * 用 `ASSISTANT_DATA_DIR=.cache/verify_data APP_PORT=7899` 起了一个隔离实例
 * （真库 memory_store/papers.db 全程只读，md5 35dcceda… 未变），
 * 灌 3 篇 PyMuPDF 造的英文 PDF 跑完整条链，逐条记录：
 *
 *   导入前 GET  /api/papers/stats →
 *        {degraded:true, db_exists:false, papers:0, chunks:0, embedded:0,
 *         db_path:".../.cache/verify_data/papers.db"}
 *   POST /onboarding/index {folder:<3 篇 PDF 的目录>} → HTTP 200
 *        {"status":"ok","total":3}
 *   GET  /onboarding/index-progress → HTTP 200
 *        {"status":"done","total":3,"done":3,"errors":0,
 *         "current":"...pdf","error":null,"elapsed_s":0}
 *        ⚠️ 终态是 **"done"** 不是 "ok" ⇒ 前端必须认 done/ok/success 三种。
 *        elapsed_s=0 是对的：3 篇小 PDF 索引不到 1 秒。
 *   导入后 GET  /api/papers/stats → {papers:3, chunks:9, embedded:0,
 *        with_fulltext:0, db_exists:true}  ⇒ 统计行的「关键词检索」据此显示
 *
 * 三条**失败**路径，全部实测：
 *   {folder:"/nope/does/not/exist"} → HTTP **200** {"status":"error",
 *        "error":"文件夹不存在: /nope/does/not/exist"}
 *   {folder:<空目录>}              → HTTP **200** {"status":"error",
 *        "error":"这个文件夹里没有 PDF"}
 *   POST /onboarding/index-cancel（无作业在跑）→ HTTP **200**
 *        {"status":"error","error":"没有在跑的任务"}
 *
 * ⚠️ 四条全返 200，失败信号只在 body.status ⇒ 判据必须看 body，
 *    **不能只看 resp.ok**。这也验证了 papers.js 里 `d.status !== 'ok'`
 *    的判断方式是对的（不是读码推断）。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const PAPERS_JS = readFileSync(join(FRONT, 'js/papers.js'), 'utf8');
const PAPERS_CSS = readFileSync(join(FRONT, 'css/papers.css'), 'utf8');
// ⚠️ HERE = app/frontend/tests，要上溯**三层**才到项目根（tests→frontend→app→root）。
//    只上溯两层会拼成 app/app/backend/… 然后 ENOENT（本文件第一版就写错了）。
const ONBOARDING_PY = readFileSync(join(HERE, '..', '..', '..', 'app/backend/onboarding.py'), 'utf8');

// ══ A. 常驻导入入口 ═══════════════════════════════════════════════

// ⚠️ 判据必须**落在 shellHtml() 的函数体里**，不能只判全文有那个字符串。
//    toggleImportPanel 里的 querySelector('[data-act="import-toggle"]')
//    也含同一串 —— 按钮被删光它照样绿（本测试第一版就栽在这）。
function shellHtmlBody() {
  const i = PAPERS_JS.indexOf('function shellHtml');
  assert.ok(i > 0, '找不到 shellHtml');
  const j = PAPERS_JS.indexOf('function mountShell', i);
  assert.ok(j > i, 'shellHtml 没找到结尾');
  return PAPERS_JS.slice(i, j);
}

test('工具栏有常驻的「导入 PDF」按钮（不依赖库里是否为空）', () => {
  const shell = shellHtmlBody();
  assert.ok(/data-act="import-toggle"/.test(shell),
    'shellHtml() 里应有 data-act="import-toggle" 的按钮');
  assert.ok(shell.indexOf('导入 PDF</button>') > 0,
    '按钮上要有「导入 PDF」文案');
});

test('导入区有路径输入框 / 开始 / 取消三个控件', () => {
  for (const [id, act] of [
    ['papers-import-folder', 'import-start'],
    [null, 'import-cancel'],
  ]) {
    if (id) {
      assert.ok(new RegExp(`id="${id}"`).test(PAPERS_JS), `缺少输入框 #${id}`);
    }
    assert.ok(new RegExp(`data-act="${act}"`).test(PAPERS_JS), `缺少 data-act="${act}"`);
  }
  assert.ok(/id="papers-import"/.test(PAPERS_JS), '缺少导入区容器 #papers-import');
});

test('导入区默认隐藏，点按钮才展开', () => {
  // 容器带 hidden，且展开状态由 importOpen 控制
  assert.ok(/id="papers-import"[^>]*hidden/.test(PAPERS_JS) ||
            /hidden[^>]*id="papers-import"/.test(PAPERS_JS),
    '导入区默认应带 hidden');
  assert.ok(/e\.box\.hidden = !_lib\.importOpen/.test(PAPERS_JS),
    '显隐应由 _lib.importOpen 驱动');
});

test('三个 data-act 都接了处理器（定义了没人调 = 死按钮）', () => {
  for (const act of ['import-toggle', 'import-start', 'import-cancel']) {
    assert.ok(
      new RegExp(`a === '${act}'`).test(PAPERS_JS),
      `onPanelClick 里没有分派 data-act="${act}"`,
    );
  }
  for (const fn of ['toggleImportPanel', 'startImport', 'cancelImport']) {
    assert.ok(new RegExp(`function ${fn}\\b`).test(PAPERS_JS), `缺少 ${fn}()`);
    assert.ok(new RegExp(`\\b${fn}\\(\\);`).test(PAPERS_JS), `${fn} 定义了但没人调用`);
  }
});

test('启动索引用 POST，且带 folder 请求体', () => {
  assert.ok(/method:\s*'POST'/.test(PAPERS_JS), '索引启动必须是 POST');
  assert.ok(/'\/onboarding\/index'/.test(PAPERS_JS), '应调 POST /onboarding/index');
  assert.ok(/JSON\.stringify\(\{\s*folder:/.test(PAPERS_JS),
    '请求体必须含 folder 字段');
});

test('⚠️ fetchJson 能透传 opts —— 原来只接一个参数，POST 会被静默降级成 GET', () => {
  const m = /function fetchJson\(([^)]*)\)/.exec(PAPERS_JS);
  assert.ok(m, '找不到 fetchJson 定义');
  const args = m[1];
  assert.ok(/opts/.test(args),
    'fetchJson 必须接收 opts 并透传给 fetch —— 只接 url 的话，'
    + '调用方的 {method:"POST"} 会被静默丢掉，POST 变 GET（这是本测试要防的回归）');

  // ⚠ 2026-10-03：这里原来第二条断言是**字面量** /fetch\(url,\s*opts\)/。
  //   它现在不成立，而且**它本来就不该继续成立** ——
  //   fetchJson 为了给每个请求挂 abort signal（真机上有些 fetch 服务器回了 200
  //   也不 settle，见 571fbcd / 63303f3），必须先把 opts **复制**一份：
  //   就地往调用方传进来的对象上塞 signal 是副作用，会污染调用方复用的配置对象。
  //   复制之后进 fetch 的那个变量名自然不再是 `opts`。
  //
  //   所以按这个用例的**本意**（「调用方给的东西不许在半路被丢掉」）重写，
  //   而不是把字面量放宽成 `/fetch\(url,\s*\w+\)/` —— 那等于什么也没守。
  //   新的两条比原来更强：
  //     ① 进 fetch 的是**从 opts 拷出来的**变量（逐键 hasOwnProperty 拷贝
  //        或 Object.assign），不是写死的字面量，也不是就地改；
  //     ② 那个变量真的在 fetch 的第二个参数位上。
  //   运行时那一面（opts 到 fetch 之间一个字段都没丢）由
  //   papers_stats_delivery.test.mjs 的「opts 必须原样透传」**真执行**兜着。
  const body = PAPERS_JS.slice(m.index, m.index + 2000);
  const copies = [
    /Object\.assign\(\s*\{\s*\}\s*,\s*opts\s*\)/,
    /for\s*\(\s*var\s+\w+\s+in\s+opts\s*\)[\s\S]{0,240}?hasOwnProperty\.call\(\s*opts\s*,/,
  ];
  assert.ok(copies.some((re) => re.test(body)),
    'fetchJson 必须把 opts 复制一份再用 —— 不复制就没法挂 signal，'
    + '而就地改会污染调用方复用的对象');
  const copyVar = /Object\.assign\(\s*\{\s*\}\s*,\s*opts\s*\)/.test(body)
    ? (/var\s+(\w+)\s*=\s*Object\.assign\(\s*\{\s*\}\s*,\s*opts\s*\)/.exec(body) || [])[1]
    : (/var\s+(\w+)\s*=\s*\{\s*\};[\s\S]{0,240}?in\s+opts\s*\)/.exec(body) || [])[1];
  assert.ok(copyVar, '看不出拷贝出来的变量叫什么');
  assert.ok(new RegExp('fetch\\(\\s*url\\s*,\\s*' + copyVar + '\\s*\\)').test(body),
    'fetch 的第二个参数位上不是那个拷贝出来的变量（' + copyVar + '）—— '
    + '调用方的 {method:"POST", body:…} 会在半路被丢掉');
});

test('⚠️ 进度轮询刻意绕开 fetchJson —— 它的 status==="error" 抛错会吞掉真实原因', () => {
  const i = PAPERS_JS.indexOf('function watchImport');
  assert.ok(i > 0, '找不到 watchImport');
  const j = PAPERS_JS.indexOf('function stopImportWatch', i);
  const body = PAPERS_JS.slice(i, j);
  assert.ok(!/fetchJson\('\/onboarding\/index-progress'\)/.test(body),
    '进度轮询不能走 fetchJson：作业失败时 status 恰恰是 "error"，'
    + 'fetchJson 会先 throw，用户只能看到「读不到索引进度」，真实原因被吞掉');
  assert.ok(/fetch\('\/onboarding\/index-progress'\)/.test(body),
    '进度轮询应直接用 fetch');
  assert.ok(/r\.ok/.test(body), '仍必须检查 HTTP 状态');
});

test('索引失败时显示后端的 job.error，不显示裸 status', () => {
  assert.ok(/j\.error/.test(PAPERS_JS), '应读后端 job.error 字段');
  assert.ok(/后端未提供失败原因/.test(PAPERS_JS),
    '后端没给原因时要如实说「后端未提供失败原因」，不能编');
  assert.ok(/索引失败/.test(PAPERS_JS), '应给出「索引失败」字样而不是裸 error');
});

test('轮询失败只说「读不到进度」，不谎报索引失败', () => {
  // ⚠️ 必须断言**赋值语句**而不是那几个字：解释这个坑的注释里
  //    原话就写着「用户只会看到『读不到索引进度』」，只判字面量它恒真。
  assert.ok(/importStatus = '读不到索引进度/.test(PAPERS_JS),
    '轮询本身失败 ≠ 索引失败，要分开说（且必须真的这么赋值，不只是注释里提到）');
});

test('不认识的作业状态不猜它是成功还是失败', () => {
  assert.ok(/索引状态：/.test(PAPERS_JS), '未知状态应如实显示状态原值');
});

test('壳重建后导入区状态要重新渲染', () => {
  const i = PAPERS_JS.indexOf('function mountShell');
  const body = PAPERS_JS.slice(i, i + 500);
  assert.ok(/paintImport\(\)/.test(body),
    'mountShell 整块重建 innerHTML 后必须重画导入区，否则重开面板输入框被清空');
});

test('intro 里不再说「本面板只读」', () => {
  assert.ok(!/本面板只读/.test(PAPERS_JS),
    '加了导入入口后，「数据源写路径在 ingest_dpr.py，本面板只读」这句已经说假话了');
});

test('面板不再只把 ingest_dpr.py 当唯一导入途径', () => {
  // 允许脚本仍被提及（排障时有���），但必须同时指向界面入口
  const i = PAPERS_JS.indexOf('papers-intro');
  const seg = PAPERS_JS.slice(i, i + 1200);
  assert.ok(/导入 PDF/.test(seg), 'intro 应指向界面上的导入入口');
});

// ══ B. 检索模式如实标注 ═════════════════════════════════════════

test('统计行显示检索模式（embedded 之前算了没人读）', () => {
  assert.ok(/papers-stats-mode/.test(PAPERS_JS), '统计行应有检索模式标注');
  assert.ok(/typeof stats\.embedded/.test(PAPERS_JS),
    '必须按 embedded 的实际类型分三种情况，不能一律显示「关键词检索」');
});

test('embedded=0 → 显示「关键词检索」并说清限制', () => {
  assert.ok(/关键词检索/.test(PAPERS_JS), 'embedded 为 0 时应显示「关键词检索」');
  assert.ok(/title="[^"]*BM25/.test(PAPERS_JS),
    '悬停提示应说明这是 BM25 关键词、且同义/概念检索不行');
});

test('embedded>0 → 向量条数必须说出来，但不得宣称「混合检索」', () => {
  // ⚠⚠ 2026-10-03 重写。这条原来断言：
  //     `modeTxt = '<span class="papers-stats-mode">🔍 混合检索`
  //   也就是**要求**出现「混合检索」三个字。
  //
  //   用例名的意图（「好消息也要说」）是对的：库里明明有向量，
  //   界面不该把它藏起来。**但原来的实现守的是缺陷** ——
  //   `app/backend/library.py:601-626` 的 `_query_papers` 在有查询时
  //   只发 `chunks_fts MATCH ?`，整个 `library.py` 里 `embeddings`
  //   只出现在 1375/1376 那个 `SELECT COUNT(*)`。
  //   当时默认模式不走向量；如今显式语义排序已接通，库存仍不能宣称一次
  //     没有发生的检索（与 `indexer/search.py:2001-2006` 同病，
  //     那边早已按 `if vector_hits` 修过，面板这条从来没修）。
  //
  //   ⇒ 按**本意**重写：好消息（向量条数）仍然必须说出来，
  //     谎报（检索方式）去掉。
  //     ⚠ 实际渲染由 `papers_panel_label_honesty.test.mjs` 用 node
  //       真执行 `renderStatsLineHtml` 验；本条只守源码形态。
  assert.ok(/modeTxt = '<span class="papers-stats-mode" title=/.test(PAPERS_JS),
    '有向量时 modeTxt 仍应是带 title 的 span（要能悬停说清限制）');
  assert.ok(/esc\(String\(stats\.embedded\)\)/.test(PAPERS_JS),
    '向量条数必须出现在统计行里 —— 好消息不能藏');
  assert.ok(/本面板不走向量腿/.test(PAPERS_JS),
    '必须说清默认关键词模式不用向量腿，库存不代表本次检索成功');
  assert.ok(/stats\.embedded === 0/.test(PAPERS_JS),
    '必须显式区分 embedded 为 0 与非 0');

  // ⚠ 否定式断言**不能扫全文**：`/🔍 混合检索/.test(PAPERS_JS)` 会命中
  //   **注释里**的那句「宣称「混合检索」是谎报」—— 文本匹配分不清
  //   代码与提及（本项目栽过同族：`agents` 接线守卫把注释里的符号名
  //   当成调用点）。⇒ 只扫 `modeTxt = ` 到下一个 `;` 这一段赋值。
  const m = PAPERS_JS.match(/modeTxt = '<span class="papers-stats-mode" title=[\s\S]*?;/);
  assert.ok(m, '没找到带 title 的 modeTxt 赋值');
  assert.ok(!/混合/.test(m[0]),
    '这个 modeTxt 赋值里不得出现「混合」：' + m[0].slice(0, 120));
});

test('embedded 缺失 → 显示未知，不猜', () => {
  assert.ok(/检索 —/.test(PAPERS_JS),
    '后端没给 embedded 时应显示「检索 —」，不能默认当成「关键词检索」');
});

test('检索模式有 CSS（警告态在三套主题下都可读）', () => {
  const rule = PAPERS_CSS.slice(
    PAPERS_CSS.indexOf('.papers-stats-mode {'),
    PAPERS_CSS.indexOf('}', PAPERS_CSS.indexOf('.papers-stats-mode {')),
  );
  assert.ok(/cursor:\s*help/.test(rule), '应提示可悬停看原因');
  assert.ok(/border-bottom/.test(rule), '应有下划线类视觉线索');
  // 三套主题：深色默认 / light / system+浅色 —— 少一套就在某个主题下看不见
  //
  // ⚠️ 必须把范围切到 .papers-stats-mode 那一段。papers.css 里
  //    `prefers-color-scheme: light` 块有好几处（:148 等），
  //    全文判它是否存在，那一段被删了照样绿（本测试第一版就栽在这）。
  const i = PAPERS_CSS.indexOf('.papers-stats-mode {');
  assert.ok(i > 0, '找不到 .papers-stats-mode 规则');
  const seg = PAPERS_CSS.slice(i, i + 900);
  assert.ok(/:root\[data-theme="light"\] \.papers-stats-mode\.warn/.test(seg),
    '浅色主题下要有单独取值');
  assert.ok(/prefers-color-scheme: light[\s\S]*?\.papers-stats-mode\.warn/.test(seg),
    'system 跟随 + 浅色时也要单独取值（--pa-warn 那个坑：变量在别的作用域有值时兜底不触发）');
});

// ══ C. 后端契约前提 ═════════════════════════════════════════════

test('后端确实提供这三个索引端点', () => {
  for (const route of ['/onboarding/index"', '/onboarding/index-progress', '/onboarding/index-cancel']) {
    assert.ok(ONBOARDING_PY.includes(route), `后端缺路由 ${route}`);
  }
});

test('/onboarding/index 接收 folder 字段', () => {
  assert.ok(/class ImportBody/.test(ONBOARDING_PY));
  assert.ok(/folder:\s*str\s*=\s*""/.test(ONBOARDING_PY),
    'ImportBody 应含 folder 字段');
});

test('start_index 的失败分支是 status=error（所以前端必须看 body）', () => {
  assert.ok(/return \{"status": "error"/.test(ONBOARDING_PY),
    'start_index 失败时返回 status=error 而不是抛 HTTP 异常');
});

// ══ D. 失败文案不叠词（**行为判据**：真跑生产函数） ═══════════════
//
// 为什么不能用源码文本断言：`assert.ok(!src.includes("failText('取消索引'"))`
// 会被**我自己写的注释**里同一串字满足 —— 断言测的是散文不是代码。
// 本项目已经吃过这个亏（健康徽章那轮：has(SRC,"checkHealth('health-results')")
// 被注释里的同一行满足）。所以这里把真的 cancelImport() 抽出来跑，
// 断言**用户实际会看到的那串字**。
//
// 缺陷本体：cancelImport 的 catch 写成
//     _lib.importStatus = '取消失败：' + failText('取消索引', err);
// 而 failText(what, e) 自己就返回 `what + '失败：' + msg`
// ⇒ 实测拼出「取消失败：取消索引失败：没有在跑的任务」。
// 那句「没有在跑的任务」是父会话对真后端 curl 实测到的原文
//（POST /onboarding/index-cancel → HTTP 200 {"status":"error","error":"没有在跑的任务"}）。

/** 抽一个具名函数声明的源码（按下一个顶层函数名切边界）。 */
function sliceFn(name, nextName) {
  const i = PAPERS_JS.indexOf(`function ${name}(`);
  assert.ok(i > 0, `找不到 ${name}`);
  const j = PAPERS_JS.indexOf(`function ${nextName}(`, i);
  assert.ok(j > i, `${name} 没找到结尾（下一个 ${nextName} 之前应结束）`);
  return PAPERS_JS.slice(i, j);
}

/** 用真的 failText + 真的 cancelImport，喂一个假 fetchJson。 */
function runCancel(fakeFetchJson) {
  const src = sliceFn('cancelImport', 'watchImport')
    + sliceFn('failText', 'applyListData')
    + '\nreturn cancelImport;';
  const _lib = { importStatus: '', importError: false, importRunning: true };
  // new Function 的函数体是**声明**不是返回值，所以必须自己 return 再在外面调用
  const cancelImport = new Function(
    '_lib', 'fetchJson', 'paintImport', src)(_lib, fakeFetchJson, () => {});
  return { cancelImport, _lib };
}

/** 等一个已 resolve 的 promise 链走完（这里是同步 reject，走 0 个微任务轮次）。 */
const flush = () => new Promise((r) => setTimeout(r, 0));

test('取消失败：后端原文出现一次，不是叠词', async () => {
  // 后端真返回（实测）：HTTP 200 {"status":"error","error":"没有在跑的任务"}
  const { cancelImport, _lib } = runCancel(
    () => Promise.resolve({ status: 'error', error: '没有在跑的任务' }));
  cancelImport();
  await flush();
  assert.strictEqual(_lib.importStatus, '取消失败：没有在跑的任务',
    `拼出了叠词或丢了原因：${_lib.importStatus}`);
  assert.ok(!/失败：.*失败：/.test(_lib.importStatus),
    `一个文案里出现两次「失败：」＝ failText 被套了两层：${_lib.importStatus}`);
  assert.strictEqual(_lib.importError, true, '取消失败应标红');
});

test('取消成功：显示已请求取消，不带任何「失败」字样', async () => {
  const { cancelImport, _lib } = runCancel(() => Promise.resolve({ status: 'ok' }));
  cancelImport();
  await flush();
  assert.ok(!_lib.importStatus.includes('失败'),
    `成功路径不该出现「失败」：${_lib.importStatus}`);
  assert.ok(_lib.importStatus.includes('取消'), `应说明是取消：${_lib.importStatus}`);
});

test('取消失败：后端没给 error 时不编原因', async () => {
  const { cancelImport, _lib } = runCancel(() => Promise.resolve({ status: 'error' }));
  cancelImport();
  await flush();
  // 说「后端没给出失败原因」而不是自己编一句
  assert.ok(_lib.importStatus.includes('后端没给出失败原因'),
    `缺原因时要说出来：${_lib.importStatus}`);
});

test('cancelImport 里不再调用 failText（叠词的源头）', () => {
  const body = sliceFn('cancelImport', 'watchImport');
  // 去掉注释后再判：注释里提到 failText 不算调用
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(!/\bfailText\s*\(/.test(code),
    'cancelImport 又调回 failText 了 ⇒ 文案会叠成「取消失败：取消索引失败：…」');
});

test('watchImport 的轮询失败同样不叠词', () => {
  const body = sliceFn('watchImport', 'fmtBytes');
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(!/\bfailText\s*\(/.test(code),
    'watchImport 又调回 failText 了 ⇒ 会拼成「读不到索引进度：查询进度失败：…」');
});
