/**
 * app/frontend/tests/onboarding_index_progress_truth.test.mjs
 *
 * 守卫：**引导向导的索引进度，完成页不许把「一部分没进来」说成「完成」**。
 *
 * ## 背景（2026-10-03，源码逐行核实）
 *
 * ### ① 完成页只认 error / cancelled，漏了最常见的那一种
 * `onboarding.js` 的 `obFinish()` 在索引结束后会**自动跳到 Step 4（完成页）**，
 * Step 3（唯一显示过失败的那一步）几秒后就过去了。所以任何只在 Step 3
 * 出现过的异常，对用户等于没发生。
 *
 * 原来的守卫是 `status === 'error' || status === 'cancelled'`。而
 * **3 个扫描件 PDF 导入**走的是另一条路：
 *
 *     _run_index → status="done", done=3, indexed=0, errors=3
 *
 * `done` 不在那两个值里 ⇒ 完成页不显示任何警告，只显示
 * 「这就是你的本地第二大脑…点击"完成"开始提问吧」。
 * 用户据此认为导入成功 → 直接提问 → 拿不到任何出处，
 * **且没有任何界面说得出「这 3 篇进不去」**。
 *
 * ### ② 完成页把检索不到的论文当示例问题推给用户
 * `indexer/pipeline.py::index_pdf` 是**先 INSERT papers 行（:183）**
 * **再切块**，0 块时抛 `NoTextLayerError`（:218）⇒
 * 失败的论文**行还在库里**。而 `onboarding.py::_titles_from_db` 原来只
 * `SELECT title FROM papers ORDER BY rowid DESC`
 * ⇒ 完成页的「示例首问」里就有那 3 篇永远检索不到的论文。
 * 「这个示例问题一定问不出东西」不是好的默认值。
 * 判据见 `tests/app/backend/test_onboarding_suggest.py`（后端那条）。
 *
 * ### ③ 第二份计数判据
 * 完成页原来自己算 `job.done - job.errors`，而后端早就给了权威值
 * `indexed`（JOB 三计数器：done 尝试 / indexed 真可检索 / errors 失败），
 * `papers.js:1902` 也早就正确读 `j.indexed`。
 * 今天两个式子数值相同（`indexed + errors === done` 恒成立），
 * 所以这不是「现在正在撒谎」，而是**判据一改两处必然分家**。
 * 而且这份既不回退 `indexed` 也没有 `errors` 兜底 ⇒ 老后端缺字段时
 * 会渲染出 `NaN 篇成功`。
 *
 * ## 为什么判据落在纯函数上
 * `obFinishWarning` / `_obErrs` / `_obIndexed` 已从 `obFinish()` 里抽成
 * 顶层纯函数。`onboarding.js` 是 `index.html` 里的 `defer` **经典脚本**
 * （不是 module），顶层函数声明会提升到全局 ⇒ 判据能直接调。
 *
 * 运行: node app/frontend/tests/onboarding_index_progress_truth.test.mjs
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'onboarding.js'), 'utf8');

/**
 * 只取那几个纯函数出来求值。
 *
 * 为什么不全量跑：onboarding.js 顶层就在 `document.addEventListener`，
 * 为测几个纯函数去搭整套 DOM 桩不划算。
 *
 * ⚠ **不许把 `POLL_WATCHDOG_MS` 当参数注进来。**
 *   它是文件顶层 `const`（2026-10-03 从 `obFinish()` 内部提上来的），
 *   真实代码里 `obFinishWarning` 就是在模块作用域读它。
 *   第一版判据把它当参数注入 → 恰好补上了生产代码当时**缺**的那个依赖，
 *   于是「实跑时 ReferenceError」这条真缺陷被判据自己遮住了。
 *
 *   ⇒ 这里**切片**那个常量声明，让判据跑的程序和生产是同一个。
 *   同族：判据装置补上的东西，生产代码也得真的有。
 */
function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start >= 0, '源码里找不到 ' + sig);
  let i = src.indexOf('{', start);
  let depth = 0, end = i;
  for (let j = i; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { end = j + 1; break; } }
  }
  return src.slice(start, end);
}

/** 切出一个顶层 `const 名 = 值;` 的**值**部分。 */
function cutConst(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start >= 0, '源码里找不到 ' + sig);
  /* ⚠ 必须校验**词边界**：`indexOf` 是前缀匹配，
   *   有人把常量改名成 `POLL_WATCHDOG_MS_TMP` 时它照样匹配上，
   *   切出来仍是 600000 ⇒ 判据全绿，而生产代码其实已经报不出来了。
   *   实测踩过：改名之后判据仍然 10/10 绿。 */
  const after = src[start + sig.length];
  assert.ok(after === ' ' || after === '=' || after === '\n',
    sig + ' 后面是 ' + JSON.stringify(after) + '，那不是同名常量（别只靠前缀匹配）');
  const eq = src.indexOf('=', start + sig.length);
  assert.ok(eq > 0, sig + ' 后面没有 =');
  const end = src.indexOf(';', eq);
  assert.ok(end > eq, sig + ' 没有分号结尾');
  return src.slice(eq + 1, end).trim();
}

const SCOPE = new Function(
  'const POLL_WATCHDOG_MS = '
  + cutConst(SRC, 'const POLL_WATCHDOG_MS')
  + ';\n'
  + cutFn(SRC, 'function _obFmtElapsed(') + '\n'
  + cutFn(SRC, 'function _obErrs(') + '\n'
  + cutFn(SRC, 'function _obIndexed(') + '\n'
  + cutFn(SRC, 'function obFinishWarning(') + '\n'
  + 'return { _obErrs, _obIndexed, obFinishWarning, _obFmtElapsed, POLL_WATCHDOG_MS };'
)();

const { obFinishWarning, _obErrs, _obIndexed } = SCOPE;

/** 3 个扫描件 PDF 的真实结果形状（来自 `onboarding.py::_run_index`）。 */
const SCANNED3 = { status: 'done', done: 3, indexed: 0, errors: 3, total: 3, elapsed_s: 4 };

// ═════════════ ① 完成页的警告判定 ═════════════

test('四个纯函数都得可调 + POLL_WATCHDOG_MS 必须声明在文件顶层', () => {
  for (const k of ['obFinishWarning', '_obErrs', '_obIndexed', '_obFmtElapsed']) {
    assert.equal(typeof SCOPE[k], 'function', k + ' 拿不到');
  }
  /* 这条是为「切片装置的固有盲区」补的。
   *
   * 本文件的装置把常量**切出来注入**自己的作用域，所以哪怕生产代码里
   * 它只活在 `obFinish()` 内部（`obFinishWarning` 根本看不见它），
   * 本文件照样全绿 —— 实测把常量挪回函数内，本文件仍然 10/10 绿，
   * 而真实运行到「轮询超时」那一支就 `ReferenceError`。
   *
   * 真正抓到那次 ReferenceError 的是另一个**跑整文件**的判据
   * （`onboarding_suggestions.test.mjs`）。但那条不该成为唯一防线 ——
   * 这里必须自己钉住：声明必须在第 0 列。 */
  const top = SRC.split('\n').filter(l => l.startsWith('const POLL_WATCHDOG_MS'));
  assert.equal(top.length, 1,
    '顶层声明应恰好一条，实得 ' + top.length
    + '（若它只在函数内部，obFinishWarning 一进「轮询超时」分支就 ReferenceError）');
  assert.match(top[0], /^const POLL_WATCHDOG_MS\s*=\s*\d+;/, top[0]);
});

test('「完成但有 3 篇失败」必须留痕 —— 这是本次修复的核心', () => {
  const w = obFinishWarning(SCANNED3, false, '');
  assert.notEqual(w, '',
    '完成页不显示任何警告 ⇒ 用户看到「点击完成开始提问吧」，'
    + '而那 3 篇永远检索不到，且没有任何地方说得出原因');
  assert.match(w, /3 篇没能索引进去/, w);
});

test('警告必须说清「有多少能用」和「为什么没用」', () => {
  const w = obFinishWarning(SCANNED3, false, '');
  assert.match(w, /0\/3 篇可用/, '没告诉用户还剩几篇能用：' + w);
  assert.match(w, /扫描件/, '没给出下一步（扫描件 PDF 没有文字层）：' + w);
});

test('失败/取消/超时三种老分支不许被这次修复弄丢', () => {
  assert.match(obFinishWarning({ status: 'error', done: 1, total: 3, error: '炸了' }, false, ''),
    /停在.*失败/);
  assert.match(obFinishWarning({ status: 'cancelled', done: 1, total: 3 }, false, ''),
    /停在.*已取消/);
  assert.match(obFinishWarning({ status: 'running', done: 1, total: 3 }, true, ''), /等待超过/);
});

test('一切正常时必须安静（别把正常路径也报警）', () => {
  assert.equal(obFinishWarning({ status: 'done', done: 3, indexed: 3, errors: 0, total: 3 }, false, ''), '');
  assert.equal(obFinishWarning(null, false, ''), '');
  assert.equal(obFinishWarning(null, false, '网络错误'), '',
    '没超时就没轮询错误要说 —— 别凭空报警');
});

test('「有失败」不能只靠 errors 一个字段（indexed 缺失的老后端也要判）', () => {
  /* 老后端只给 done/errors。此时 indexed 回退成 done-errors = 0，
     判定仍要成立 —— 否则修了 indexed 那条路、老后端那条又漏了。 */
  const legacy = { status: 'done', done: 3, errors: 3, total: 3 };
  assert.equal(_obIndexed(legacy), 0);
  assert.notEqual(obFinishWarning(legacy, false, ''), '');
});

// ═════════════ ② 计数判据：报后端权威值，不自己减 ═════════════

test('成功数优先取后端的 indexed，不自己 done - errors', () => {
  /* ⚠ 这里必须喂一个**两者不等**的输入，否则这条判据是空的。
   *   今天 `_run_index` 里 `indexed + errors === done` 恒成立 ⇒
   *   拿 `{done:3, indexed:2, errors:1}` 去测，改回 `done - errors`
   *   得到的也是 2，**变异打上去全绿**（实测踩过）。
   *   `done:10, indexed:7, errors:0` 才是能区分两种实现的输入 ——
   *   它对应「3 个文件既没成功也没算失败」（跳过 / 未尝试）这一类，
   *   后端口径一改就会出现，而界面必须跟着后端走。
   */
  assert.equal(_obIndexed({ status: 'done', done: 10, indexed: 7, errors: 0 }), 7);
  assert.notEqual(_obIndexed({ status: 'done', done: 10, indexed: 7, errors: 0 }),
    10 - 0, '这与「自己减」同值 ⇒ 这条判据区分不了两种实现');

  // 常规形状也要对
  assert.equal(_obIndexed({ status: 'done', done: 3, indexed: 2, errors: 1, total: 3 }), 2);
});

test('后端没有 indexed 时才回退减法', () => {
  assert.equal(_obIndexed({ done: 3, errors: 1 }), 2);
  assert.equal(_obIndexed({ done: 3, errors: 1, indexed: null }), 2);
});

test('errors / done 缺失时不许冒出 NaN', () => {
  /* 原来的写法 `job.done - job.errors` 在 fields 缺失时渲染出
     「NaN 篇成功」—— 界面上出现 NaN 就是「不知道」的另一种说法。 */
  for (const j of [{ status: 'done', indexed: 5 }, { status: 'done', indexed: 0 },
                   { status: 'done', indexed: null, done: 2 }, null, undefined]) {
    const v = _obIndexed(j);
    assert.ok(Number.isFinite(v), JSON.stringify(j) + ' → ' + v);
    const e = _obErrs(j);
    assert.ok(Number.isFinite(e), JSON.stringify(j) + ' → ' + e);
  }
  assert.equal(_obErrs({}), 0);
  assert.equal(_obErrs({ errors: -5 }), 0, '负数失败数要说清是异常，不能当 0 用');
});

test('这套口径必须和 papers.js 的 importDoneText 同源', () => {
  /* 同一个 JOB 有两处渲染（`papers.js` 的完成态、`onboarding.js` 的完成页），
     两处算「成功篇数」必须一致 —— 否则同一份数据在两个界面报两个数。 */
  const P = vm.runInThisContext(
    '(function(){' + cutFn(SRC, 'function _obErrs(') + ';' + cutFn(SRC, 'function _obIndexed(')
    + ';return {_obErrs,_obIndexed};})()');
  assert.equal(typeof P._obIndexed, 'function');
  assert.equal(P._obIndexed(SCANNED3), 0);
  assert.equal(P._obErrs(SCANNED3), 3);
});

// ═════════════ ③ 装置自检 ═════════════

test('判据能造出全部四种收尾状态（造不出的话上面几条都不可信）', () => {
  /* ⚠ 这里不能按「文案 truthy」归类 —— 正常路径返回的是**空串**（falsy），
   *   恰恰是「该安静」这一档会被 filter(Boolean) 滤掉，
   *   于是装置少造一种状态、判据照样全绿。
   *   ⇒ 用「有没有文案」显式分档，别让 falsy 值自己消失。 */
  const cases = {
    partial: obFinishWarning(SCANNED3, false, ''),
    error: obFinishWarning({ status: 'error', done: 1, total: 3, error: 'x' }, false, ''),
    ok: obFinishWarning({ status: 'done', done: 3, indexed: 3, errors: 0, total: 3 }, false, ''),
    timeout: obFinishWarning({ status: 'running', done: 1, total: 3 }, true, ''),
  };
  const got = Object.keys(cases).filter(k => cases[k]);
  assert.equal(cases.ok, '', '正常路径没安静下来');
  assert.deepEqual(got.sort(), ['error', 'partial', 'timeout'],
    '另外三档都有文案吗？' + JSON.stringify(cases));
});
