/**
 * app/frontend/tests/workflow_status.test.mjs
 *
 * 被测对象：`app/frontend/js/workflow-client.js` 的**收尾汇总文案**
 *        —— ok / partial / failed 三种整体状态分别怎么显示，
 *        以及步骤「自动验收」没过时怎么显示。
 *
 * ## 本文件 2026-10-03 改过一次装置
 * 原来它用**同构函数复刻**了收尾那段逻辑（`render()` 复写一遍三元链），
 * 于是**真实代码改了它不会红** —— 测的是副本。
 * 现在 `runSummaryText` 已抽成导出的纯函数，本文件用 `node:vm` +
 * 最小 shim **真执行** `workflow-client.js`，直接喂真实输入看真实输出。
 * 同一个毛病本项目在 `papers.js::importDoneText` 上治过一次。
 *
 * ## 为什么要钉验收（`step.accept`）
 * 引擎的语义是：**验收未通过的步骤 `status` 仍是 `ok`** ——
 * 它确实跑完了，只是没达标。而「执行失败」是「没跑成」，
 * 两者排查方向整个反过来。
 *
 * ⇒ 照 `status` 数步数，收尾就会写「⚠️ 部分完成 · 5 步成功」，
 * 而那 5 步里有 1 步**没过验收**。那正是本项目反复在治的病：
 * 把「跑完了」说成「成功了」。
 *
 * 运行: node app/frontend/tests/workflow_status.test.mjs
 * 退出码：0 = 全过；1 = 有用例失败
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC_PATH = join(HERE, '..', 'js', 'workflow-client.js');
const SRC = readFileSync(SRC_PATH, 'utf8');
const CSS = readFileSync(join(HERE, '..', 'css', 'cursor.css'), 'utf8');

/** 最小 shim：够 workflow-client.js 整个 IIFE 定义完函数即可（不驱动交互）。 */
function loadClient() {
  const noop = () => {};
  const el = () => ({
    style: {}, dataset: {},
    classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
    children: [], innerHTML: '', textContent: '', value: '', hidden: false,
    appendChild: noop, removeChild: noop, addEventListener: noop,
    removeEventListener: noop, setAttribute: noop, getAttribute: () => null,
    remove: noop, closest: () => null, querySelector: () => null,
    querySelectorAll: () => [], focus: noop, scrollIntoView: noop,
  });
  const document = {
    getElementById: el,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: el,
    body: el(),
    addEventListener: noop,
    readyState: 'complete',
  };
  const win = { document, fetch: noop, setTimeout: noop, clearTimeout: noop,
                console, location: { protocol: 'http:' } };
  win.window = win;
  const ctx = vm.createContext(win);
  vm.runInContext(SRC, ctx, { filename: 'workflow-client.js' });
  assert.ok(win.WorkflowClient, '没有 window.WorkflowClient 导出');
  return win.WorkflowClient;
}

const C = loadClient();

/** 调**真实**的收尾函数。 */
function render(steps, finalStatus, elapsed = 1234) {
  return C.runSummaryText(steps, { status: finalStatus, elapsed_ms: elapsed });
}

// ═════════════ ① 装置本身（防止又退回复刻）═════════════

test('必须导出 runSummaryText（判据不许再靠复刻）', () => {
  assert.equal(typeof C.runSummaryText, 'function',
    '收尾纯函数没导出 —— 判据就会退回复刻副本那份');
});

test('收尾那段必须真的调用纯函数而不是自己再写一遍', () => {
  const tail = SRC.slice(SRC.indexOf('// 收尾'), SRC.indexOf('function _setProgress'));
  assert.match(tail, /runSummaryText\(/,
    '收尾那段没调纯函数 —— 两份现实又分家了');
});

// ═════════════ ② 三态（原有判据，改成真执行）═════════════

test('源码里必须显式处理 partial（不能只有 ok / 非 ok 两分）', () => {
  const tail = SRC.slice(SRC.indexOf('// 收尾'), SRC.indexOf('function _setProgress'));
  assert.match(tail, /isPartial|runSummaryText/, '收尾那段没有处理 partial');
  assert.match(tail, /partial/, 'partial 完全没有被识别');
});

test('partial 不能被显示成失败', () => {
  const r = render([{ status: 'ok' }, { status: 'skipped' }], 'partial');
  assert.equal(r.cls, 'warn', 'partial 应该是 warn，不该是 err');
  assert.match(r.summary, /部分完成/);
  assert.doesNotMatch(r.summary, /❌ 失败/);
  assert.doesNotMatch(r.summary, /0 步出错/);
});

test('partial 要说清"已完成的仍有效"，别让用户以为白跑了', () => {
  const r = render([{ status: 'ok' }, { status: 'skipped' }], 'partial');
  assert.match(r.logMsg, /仍然有效/);
  assert.match(r.summary, /1 步成功/);
  assert.match(r.summary, /1 步跳过/);
});

test('ok 仍是绿色全完成', () => {
  const r = render([{ status: 'ok' }, { status: 'ok' }], 'ok');
  assert.equal(r.cls, 'ok');
  assert.equal(r.pct, 100);
  assert.match(r.summary, /✅ 完成 · 2 步/);
});

test('failed 仍是红色，且报失败步数', () => {
  const r = render([{ status: 'ok' }, { status: 'failed' }], 'failed');
  assert.equal(r.cls, 'err');
  assert.match(r.summary, /❌ 失败 · 1 步出错/);
});

test('partial 同时含失败与跳过时，三类步数都要报出来', () => {
  const r = render([{ status: 'ok' }, { status: 'failed' }, { status: 'skipped' }],
                   'partial');
  assert.match(r.summary, /1 步成功/);
  assert.match(r.summary, /1 步失败/);
  assert.match(r.summary, /1 步跳过/);
});

test('CSS 有 wf-progress-text.warn 变体', () => {
  assert.match(CSS, /\.wf-progress-text\.warn/,
    '汇总行用了 warn 类但没有对应样式，partial 会显示成默认色');
});

// ═════════════ ③ 验收：核心 ═════════════

test('验收未通过的步骤不许被算成"成功"', () => {
  /** 这一条是本文件的核心。

   * 引擎语义：验收未通过时 `status` 仍是 `ok`（跑完了，只是没达标）。
   * 照 status 数 ⇒ 「5 步成功」里有一步没过验收 = 把「跑完了」说成
   * 「成功了」，正是本项目在治的病。 */
  const r = render([
    { status: 'ok', accept: 'passed' },
    { status: 'ok', accept: 'failed', accept_detail: 'file_min_bytes：只有 3 字节' },
  ], 'partial');
  assert.equal(r.okCount, 2, 'okCount 是「跑完的步数」，按定义就该是 2');
  assert.equal(r.verifiedCount, 1, '「成功」必须是跑完**且**达标');
  assert.equal(r.accFailCount, 1);
  assert.match(r.summary, /1 步成功/);
  assert.doesNotMatch(r.summary, /2 步成功/);
});

test('收尾必须点名哪几步没通过验收', () => {
  const r = render([
    { id: 'a', status: 'ok', accept: 'passed' },
    { id: 'b', status: 'ok', accept: 'failed' },
    { id: 'c', status: 'ok', accept: 'failed' },
  ], 'partial');
  assert.match(r.summary, /2 步未通过验收/);
  assert.deepEqual(r.accFailIds.sort(), ['b', 'c']);
  // 逐行看得见还不够：用户往往只读最后这句汇总
  assert.match(r.logMsg, /没通过验收/);
});

test('验收失败不许和"有警告"重复计两次', () => {
  /** 引擎给验收失败也挂了 warning（让只读旧字段的调用方也能看见），
   *  所以 warnCount 若不排除它，收尾会同时写「1 步未通过验收 / 1 步有警告」
   *  —— 同一件事报两遍，用户会以为是两步出了问题。 */
  const r = render([
    { status: 'ok', accept: 'failed', warning: '验收未通过（步骤跑完了，但没达标）：…' },
  ], 'partial');
  assert.equal(r.accFailCount, 1);
  assert.equal(r.warnCount, 0, '验收失败被重复算成警告了');
  assert.doesNotMatch(r.summary, /有警告/);
});

test('真的 warning（非验收）仍要照常报出来', () => {
  const r = render([
    { status: 'ok', accept: 'passed' },
    { status: 'ok', accept: 'passed', warning: '产出被 max_tokens 砍成残篇' },
  ], 'partial');
  assert.equal(r.warnCount, 1);
  assert.match(r.summary, /1 步有警告/);
});

test('未声明验收必须报出来——沉默不等于通过', () => {
  // ⚠ 数据要照**后端真实契约**给 `accept`：`summary()` 里恒有这个键
  //   （跑成功时是 passed/failed/not_declared，跑挂或跳过时是 null）。
  //   我第一版造了个 `{ status: 'ok' }`（没有 accept 键）并断言它算
  //   「未声明」—— 那不是后端会发出来的数据，判据测的是不存在的形状。
  const r = render([
    { id: 'a', status: 'ok', accept: 'passed' },
    { id: 'b', status: 'ok', accept: 'not_declared' },
    { id: 'c', status: 'ok', accept: 'not_declared' },
  ], 'partial');
  assert.equal(r.accNoneCount, 2);
  assert.match(r.summary, /2 步未声明验收/);
  // 没声明的不能算"未通过"，但它确实跑完了
  assert.equal(r.accFailCount, 0);
  assert.equal(r.verifiedCount, 3, '没声明验收的步骤确实跑完了');
});

test('accept 为 null（跑挂/跳过的步骤）不许被算成未声明验收', () => {
  // 后端对 failed / skipped 的步骤发 `accept: null` —— 那是「没验过」，
  // 不是「声明了却没验」。混进 not_declared 会让汇总数字虚高。
  const r = render([
    { id: 'a', status: 'ok', accept: 'passed' },
    { id: 'b', status: 'failed', accept: null },
  ], 'partial');
  assert.equal(r.accNoneCount, 0, '跑挂的步骤不该出现在「未声明验收」里');
  assert.equal(r.accFailCount, 0);
  assert.doesNotMatch(r.summary, /未声明验收/);
});

test('ok 分支也要报验收——不许假设后端永远对', () => {
  /** 后端现在把验收失败算成 partial，理论上 ok 的 run 不该有验收失败。
   *  但**前端不能假设后端永远对** —— 假设一破，前端就成了那个把
   *  故障渲染成肯定结论的地方。 */
  const r = render([{ status: 'ok', accept: 'failed' }], 'ok');
  assert.match(r.summary, /1 步未通过验收/);
  assert.match(r.logMsg, /未通过验收/);
});

test('验收不通过时整条 run 仍走 warn 不走 err', () => {
  // 验收不过 ≠ 执行失败：前者「跑成了但不达标」，后者「没跑成」
  const r = render([{ status: 'ok', accept: 'failed' }], 'partial');
  assert.equal(r.cls, 'warn');
  assert.doesNotMatch(r.summary, /❌ 失败/);
});

test('空 steps 与缺 result 都不许崩', () => {
  assert.doesNotThrow(() => render([], 'ok'));
  assert.doesNotThrow(() => C.runSummaryText());
  assert.doesNotThrow(() => C.runSummaryText(null, null));
  assert.equal(C.runSummaryText().cls, 'err', '缺状态时不能默默当成功');
});

// ═════════════ ④ 步骤行：状态标不许自相矛盾 ═════════════
//
// ⚠ 2026-10-03 换了装置：这两条原来也是**源码正则**（靠 `stepLineBlock()`
//   切片出内联在 `setTimeout` 里的那段文本再 `assert.match`）。
//   正则守不住的具体形态：把 `warned` 从三元里删掉、但把
//   `const warned = !!s.warning;` 留在原地 —— 邻近匹配照样通过。
//   **邻近 ≠ 连线。**（切片器本身还踩过两次坑：结束锚点从文件头找导致
//   `slice(start > end)` 返回空串；锚点太近切掉了正要测的内容。）
//
//   现在 `stepLineBlock(s)` 已抽成导出的纯函数，直接**喂输入看输出**：
//   上面那两种变异都会立刻变红，因为输出里根本不会出现该有的东西。

test('必须导出 stepLineBlock（判据不许再退回正则）', () => {
  assert.equal(typeof C.stepLineBlock, 'function',
    '步骤行纯函数没导出 —— 判据会退回切片源码 + 正则那种守不住的形态');
});

test('步骤行渲染那段必须真的调用纯函数而不是自己再写一遍', () => {
  const tail = SRC.slice(SRC.indexOf('const blk = stepLineBlock(s);'),
                         SRC.indexOf('s.output_path'));
  assert.match(tail, /stepLineBlock\(s\)/,
    '步骤行那段没调纯函数 —— 两份现实又分家了');
});

test('验收未通过的步骤行必须改状态标', () => {
  /** 只靠 warning 那一行的话，界面上是「[OK] viz ⚠ 验收未通过…」——
   *  **状态标说成功、旁边说没达标**。状态标本身必须带出这个事实。 */
  const r = C.stepLineBlock({
    id: 'viz', status: 'ok', accept: 'failed',
    warning: '验收未通过（步骤跑完了，但没达标）：output_min_chars',
    accept_detail: 'output_min_chars：输出 120 字符 < 要求 400',
  });
  assert.match(r.text, /未通过验收/,
    '步骤行的状态标没带「未通过验收」：' + r.text);
  assert.match(r.text, /\[OK·未通过验收\]/,
    '状态标与验收结论自相矛盾：' + r.text);
  // 验收没过 = 跑完了但没达标 ⇒ 样式不能是绿的
  assert.notEqual(r.cls, 'ok',
    '验收未通过仍被画成绿色 ok：' + r.text);
});

test('步骤行必须把验收失败原因打出来', () => {
  const r = C.stepLineBlock({
    id: 'viz', status: 'ok', accept: 'failed',
    accept_detail: 'file_min_bytes：/tmp/x.png 只有 28 字节 < 要求 1000',
  });
  assert.match(r.text, /只有 28 字节/,
    '只说「没通过验收」不说差多少，等于让用户自己去猜：' + r.text);
});

test('有警告的步骤必须用 warn 样式而不是绿', () => {
  /* 这条是正则**守不住**的那条：删掉三元里的 `warned ||`，
     只留 `const warned = !!s.warning;` —— 旧判据全绿，真执行判红。 */
  const r = C.stepLineBlock({
    id: 'report', status: 'ok', accept: 'passed',
    warning: '模板变量未解析：steps.truth.result',
  });
  assert.equal(r.cls, 'warn',
    '带警告的 ok 步骤被画成绿色：' + r.text);
  assert.match(r.text, /模板变量未解析/,
    '警告没出现在用户看的那一行：' + r.text);
});

test('干净的 ok 步骤不许被误降级成 warn', () => {
  /* 反向钉：不能为了修「谎报绿色」把真成功也染黄。 */
  const r = C.stepLineBlock({ id: 'search', status: 'ok', accept: 'passed' });
  assert.equal(r.cls, 'ok', '干净的 ok 被降级成 warn：' + r.text);
  assert.doesNotMatch(r.text, /未通过验收|验收：/,
    '没失败的步骤不该出现验收措辞：' + r.text);
});

test('验收未通过**且没有 warning** 时也不许是绿灯', () => {
  /* 变异 M1 专用：引擎在验收失败时通常会**同时**挂一条 warning，
     于是 `warned` 成立、cls 恰好是 warn —— 让人以为样式已经处理过验收。
     真正要守的是「不依赖后端那次巧合」：warning 一旦丢失，界面不能退回绿色。
     只喂 `accept` 不喂 `warning` 才能逼出这条依赖。 */
  const r = C.stepLineBlock({ id: 'viz', status: 'ok', accept: 'failed' });
  assert.notEqual(r.cls, 'ok',
    '验收未通过 + 无 warning 被画成绿色：' + r.text);
  assert.equal(r.cls, 'warn',
    '验收未通过 + 无 warning 应当是 warn：' + r.text);
});

test('失败的步骤必须用 err 样式且带出原因', () => {
  const r = C.stepLineBlock({
    id: 'index', status: 'failed', error: '索引失败：3 个 PDF 全部没建出索引',
  });
  assert.equal(r.cls, 'err', '失败步骤没画成 err：' + r.text);
  assert.match(r.text, /全部没建出索引/, '失败原因没打出来：' + r.text);
});

test('缺字段的步骤不许崩（纯函数必须兜住）', () => {
  const r = C.stepLineBlock(undefined);
  assert.equal(typeof r.text, 'string');
  assert.equal(typeof r.cls, 'string');
  const r2 = C.stepLineBlock({});
  assert.match(r2.text, /\[UNKNOWN\]/, 'status 缺失时没落到 unknown：' + r2.text);
});

// ═════════════ ⑥ 「没验过」不许渲染成「✅ 完成」（2026-10-03）═════
//
// 缺陷：`accNoneNote` 原来**只在 isPartial 分支用**。于是
// `status==='ok'` 且有 `accept==='not_declared'` 的步骤时，
// 界面是绿条 + 「✅ 完成 · N 步」+ 日志「🎉 工作流完成」——
// **一个字都不提没验过**。
//
// 这不是假想：实测 7 个模板里 **`citation_audit`（5 步）和
// `paper_ingest`（1 步）零 `accept:` 声明**，跑完就是纯绿的「已验证通过」。
// 后端 `result.acceptance.{declared,passed,not_declared}` 早就给了
// （`engine.py` 的 docstring 明写「沉默不等于通过」），前端一次都没读。
//
// 下面用的形状是**真模板的真形状**（步骤 id 取自 citation_audit.yaml）。

/** citation_audit.yaml 的 5 步，零 accept 声明。 */
const AUDIT_STEPS = ['fetch_refs', 'check_citations', 'cross_check', 'write_report', 'export']
  .map((id) => ({ id, status: 'ok', accept: 'not_declared' }));

test('零验收声明的模板跑完，不许只显示「✅ 完成」', () => {
  const r = render(AUDIT_STEPS, 'ok');
  assert.match(r.summary, /未声明验收/,
    'summary 一个字都不提没验过：' + r.summary);
  assert.match(r.summary, /5 步未声明验收/, '条数要如实报：' + r.summary);
  assert.match(r.logMsg, /没有声明验收条件/, r.logMsg);
});

test('「没声明验收」与「未通过验收」必须说成两件不同的事', () => {
  /* 引擎把它们分成两个计数器就是为了不让「没验过」混进「验过没过」。
     ⚠ 朴素的 `/验收/ 出现过就算过` 是错的 —— 诚实的否定句里也有它。 */
  const notDecl = render(AUDIT_STEPS, 'ok');
  const failed = render([{ id: 'x', status: 'ok', accept: 'failed' }], 'ok');
  assert.match(notDecl.summary, /未声明验收/);
  assert.doesNotMatch(notDecl.summary, /未通过验收/,
    '没验过 ≠ 验过没过：' + notDecl.summary);
  assert.match(failed.summary, /未通过验收/);
  assert.doesNotMatch(failed.summary, /未声明验收/, failed.summary);
});

test('全部声明且全部通过时，不许平白多一句「未声明验收」', () => {
  const r = render([
    { id: 'a', status: 'ok', accept: 'passed' },
    { id: 'b', status: 'ok', accept: 'passed' },
  ], 'ok');
  assert.doesNotMatch(r.summary, /未声明验收/, '零未声明时也报，是把话说糊了：' + r.summary);
  assert.equal(r.accNoneCount, 0);
});

test('没有 accept 字段（旧后端）也按「未声明」算，不许静默变绿', () => {
  const r = render([{ id: 'a', status: 'ok' }], 'ok');
  assert.equal(r.accNoneCount, 1, 'accept 缺失的步骤不该被算成「验过了」');
  assert.match(r.summary, /未声明验收/, r.summary);
});

// ═════════════ ⑦ 错误信封不许被吞（2026-10-03）═════
//
// 后端三类错误（`workflows_api.py`）返回 `{status, error, run_id}`，
// **没有 `result` 键**。原来 `result = data.result || {}` ⇒ `{}`
// ⇒ `steps=[]` ⇒ `finalStatus='unknown'` ⇒ 落进 else 分支显示：
//     ❌ 失败 · 0 步出错        ← 自相矛盾
//     ⛔ 工作流失败 · 详见日志   ← 空头支票：日志里什么都没有
// 真实原因（模板不存在 / engine 不可用）**一次都没被渲染过**。

const EN = 'runErrorEnvelope';
test('runErrorEnvelope 必须导出（内联的话判据只能去正则匹配源码）', () => {
  assert.equal(typeof C[EN], 'function', EN + ' 没导出');
});

test('模板不存在：必须把真实原因显示出来', () => {
  const e = C[EN]({ status: 'error', error: "workflow 'x' not found", run_id: 'r1' });
  assert.ok(e, '错误信封被返回成 null —— 就会被吞进「0 步出错」');
  assert.match(e.text, /workflow 'x' not found/, e.text);
  assert.doesNotMatch(e.text, /0 步出错/, '那正是自相矛盾的那句：' + e.text);
  assert.doesNotMatch(e.log, /详见日志/, '「详见日志」是空头支票：' + e.log);
  assert.equal(e.cls, 'err');
});

test('engine 不可用：是「降级」，不是「失败 · 0 步出错」', () => {
  const e = C[EN]({ status: 'degraded', error: 'engine 不可用', run_id: 'r2' });
  assert.match(e.text, /降级/, e.text);
  assert.equal(e.cls, 'warn', '降级不该报成失败 —— 排查方向整个不同');
  assert.match(e.log, /没有跑起来/, e.log);
});

test('成功信封（含 degraded 对象）必须返回 null，不许误判成错误', () => {
  assert.equal(C[EN]({
    status: 'ok', run_status: 'ok', run_id: 'r3', workflow: 'w',
    result: { status: 'ok', steps: [], elapsed_ms: 5 },
    degraded: { llm: true, registry: false },
  }), null, '成功信封里那个 degraded 对象被当成了错误');
});

test('缺 result 的降级信封不会被当成功（判别式是 error 键，不是 status）', () => {
  assert.ok(C[EN]({ status: 'degraded', error: 'engine 不可用' }));
});

// ═════ ⑤ 步骤行：「未声明验收」不许和「验收通过」长得一样 ═════
//
// ⚠⚠ 2026-10-04 实测出的假绿灯（node:vm 真执行 `stepLineBlock`，
//   同一个 id 下逐字比较）：
//
//       accept: 'passed'        →  "✅ [OK] S"              cls=ok
//       accept: 'not_declared'  →  "✅ [OK] S"              cls=ok   ← 完全相同
//       accept 字段整个缺失      →  "✅ [OK] S"              cls=ok   ← 完全相同
//
//   而 `runSummaryText` **早就**披露了（「N 步未声明验收」），
//   引擎 `workflows/engine.py` 也早就把 `not_declared` 与 `passed` 分开
//   —— 只有步骤行这一层漏了。
//   ⇒ 汇总说「1 步未声明验收」、步骤行却显示成绿的「✅ [OK]」
//     **上下两层自相矛盾**，而步骤行才是用户逐条扫的那一层。
//
// ⚠ 第一版探针拿 `report`(passed) 和 `index`(not_declared) 两个不同 id 比，
//   text 里 id 不同所以「不相等」⇒ **掩盖了问题**。
//   正确做法是**同 id** 比较。

const SID = 'S';
const ref = C.stepLineBlock({ id: SID, status: 'ok', accept: 'passed' });

test('★ 步骤行：未声明验收不许渲染成与「通过」相同的绿灯', () => {
  for (const [label, step] of [
    ["accept='not_declared'", { id: SID, status: 'ok', accept: 'not_declared' }],
    ['accept 字段整个缺失', { id: SID, status: 'ok' }],
  ]) {
    const r = C.stepLineBlock(step);
    assert.notEqual(r.text, ref.text,
      `${label}：步骤行与「验收通过」**逐字相同** —— ${r.text}`);
    assert.equal(r.cls, 'warn',
      `${label}：cls 仍是 '${r.cls}'（绿）—— 界面显示成通过了`);
    assert.match(r.text, /未声明验收/,
      `${label}：状态标没带出「没验过」这个事实：${r.text}`);
  }
});

test('★ 步骤行与汇总对「未声明」的口径必须一致（不能一个说 2 步一个标 1 步）', () => {
  const steps = [
    { id: 'a', status: 'ok', accept: 'passed' },
    { id: 'b', status: 'ok', accept: 'not_declared' },
    { id: 'c', status: 'ok' },                       // 字段整个缺失
  ];
  const sum = C.runSummaryText(steps, { status: 'ok', elapsed_ms: 10 });
  const m = /(\d+) 步未声明验收/.exec(sum.summary || '');
  assert.ok(m, `汇总没报「未声明验收」条数：${sum.summary}`);
  assert.equal(Number(m[1]), 2,
    `汇总说 ${m[1]} 步未声明验收，而 b/c 两步的步骤行也标了未声明 —— 数字必须一致`);
  const marked = steps.filter((s) => C.stepLineBlock(s).accNone).length;
  assert.equal(marked, 2, '步骤行标出来的条数与汇总不一致');
});

test('负控·验收**通过**的步骤仍然是干净的绿灯（别一起改掉）', () => {
  assert.equal(ref.cls, 'ok', '通过不该被改成 warn');
  assert.doesNotMatch(ref.text, /未声明|未通过/, ref.text);
  assert.equal(C.stepLineBlock({ id: SID, status: 'ok', accept: 'passed' }).accNone, false);
});

test('负控·failed / skipped 的步骤不算「未声明」（没轮到处验 ≠ 没写验收）', () => {
  // 后端对 failed / skipped 发 `accept: null`。
  // 放宽成「不是 passed 就都算未声明」会让「未声明验收」的数字虚高
  // —— `runSummaryText` 的 `accNoneCount` 特意带了 `&& s.status === 'ok'`，
  //   步骤行必须跟它同口径。
  for (const st of ['failed', 'skipped']) {
    const r = C.stepLineBlock({ id: SID, status: st, accept: null });
    assert.equal(r.accNone, false, `${st} 被算成「未声明验收」了`);
  }
  assert.equal(C.stepLineBlock({ id: SID, status: 'failed', accept: null }).cls, 'err');
  assert.equal(C.stepLineBlock({ id: SID, status: 'skipped', accept: null }).cls, 'warn');
});

test('负控·验收未通过的原有行为不许变', () => {
  const r = C.stepLineBlock({ id: SID, status: 'ok', accept: 'failed' });
  assert.equal(r.cls, 'warn');
  assert.match(r.text, /未通过验收/);
  assert.equal(r.accNone, false, '未通过 ≠ 未声明，两码事');
});
