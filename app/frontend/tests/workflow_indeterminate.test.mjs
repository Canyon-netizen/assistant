/**
 * app/frontend/tests/workflow_indeterminate.test.mjs
 *
 * 被测对象：`app/frontend/js/workflow-client.js` 的**等待期进度**
 *        —— `indeterminateText` / `fmtElapsed` 两个纯函数，
 *        以及「假进度那一段必须已经不在了」。
 *
 * ## 缺陷（2026-10-07 实测）
 *
 * 旧代码：
 *
 *     // Mock 进度:engine 是同步阻塞跑(几 ms),前端用 setTimeout
 *     const fakeSteps = [
 *       { p: 10, msg: '🚀 工作流启动: ' + name },
 *       { p: 25, msg: '🔍 解析模板 + 参数...' },
 *       { p: 45, msg: '⚙️ 执行步骤中...' },
 *     ];
 *     for (const f of fakeSteps) {
 *       await new Promise(r => setTimeout(r, 220));
 *       _setProgress(bar, text, f.p, f.msg);
 *     }
 *     // ↑ 这之后才 fetch
 *
 * **注释里「几 ms」的前提今天不成立**（同一份回复里的实测）：
 *     repro_bench 默认配置（dry_run） 27.1s，其中 27064ms 全在 report 步
 *     benchmark 真跑一格（20 道题）  ≈ 600s（单格 10 分钟）
 *
 * ⇒ 旧代码做的是：**先把进度推到 45% 停住，然后在同一个 45% 上
 *   干等几十分钟，期间零反馈**。界面上写着「执行步骤中」，
 *   而**那一刻请求还没发出去**。
 *
 * 与本项目治过的「一格没跑却显示 100%」是同一族的谎，
 * 只是发生在**时间轴**上而不是状态上。
 *
 * ## 为什么不能直接接 SSE
 *
 * 后端**没有**可轮询的中间状态：`run_id` 在请求时就生成了
 * （`workflows_api.py:311`），但整个响应要等 run 结束才到；
 * `memory_store/workflow_runs/<run>/` 里只落**产出**，无实时状态文件。
 * ⇒ 真拿到进度要先给后端加状态通道，那是另一笔。
 * 这里只做到**不再撒谎**：不确定态 + 真实已用时。
 *
 * 运行: node app/frontend/tests/workflow_indeterminate.test.mjs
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
const CSS_PATH = join(HERE, '..', 'css', 'cursor.css');
const SRC = readFileSync(SRC_PATH, 'utf8');
const CSS = readFileSync(CSS_PATH, 'utf8');

/** 最小 shim（与 workflow_status.test.mjs 同一套，不驱动交互）。 */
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
                setInterval: noop, clearInterval: noop,
                console, location: { protocol: 'http:' }, Date };
  win.window = win;
  const ctx = vm.createContext(win);
  vm.runInContext(SRC, ctx, { filename: 'workflow-client.js' });
  assert.ok(win.WorkflowClient, '没有 window.WorkflowClient 导出');
  return win.WorkflowClient;
}

const C = loadClient();

// ═════════════ ① 装置自证（防止又退回复刻）═════════════

test('必须导出 indeterminateText 与 fmtElapsed（判据不许靠复刻）', () => {
  assert.equal(typeof C.indeterminateText, 'function',
    '不确定态文案没导出 —— 判据就会退回复刻副本那份');
  assert.equal(typeof C.fmtElapsed, 'function',
    '耗时格式化没导出 —— 同上');
});

// ═════════════ ② 文案里不许有百分号（核心断言）═════════════

test('等待期文案不许出现任何百分号', () => {
  // ⚠ 这一条是本文件的核心。前端**不知道**后端跑到哪了 ——
  //   旧代码的「45%」是写死的，与真实进度毫无关系。
  for (const ms of [0, 999, 1000, 59_000, 60_000, 3_600_000]) {
    const t = C.indeterminateText('repro_bench', ms);
    assert.ok(!/%/.test(t),
      `文案里出现了百分号：${JSON.stringify(t)}（用了 ${ms}ms）`);
    assert.ok(!/\d+\s*%/.test(t),
      `文案里出现了「数字+%」：${JSON.stringify(t)}`);
  }
});

test('文案必须明说「进度未知」，而不是让人以为它在推进', () => {
  const t = C.indeterminateText('repro_bench', 5000);
  assert.match(t, /进度未知/, t);
  assert.match(t, /已用/, t);
});

test('文案必须带上工作流名（用户在跑哪一条要看得见）', () => {
  const t = C.indeterminateText('repro_bench', 1000);
  assert.ok(t.includes('repro_bench'), t);
});

// ═════════════ ③ 耗时格式化：两端 + 边界 ══════════════

test('耗时少于 1 分钟报秒', () => {
  assert.equal(C.fmtElapsed(0), '0 秒', C.fmtElapsed(0));
  assert.equal(C.fmtElapsed(999), '0 秒', C.fmtElapsed(999));
  assert.equal(C.fmtElapsed(1000), '1 秒', C.fmtElapsed(1000));
  assert.equal(C.fmtElapsed(59_000), '59 秒', C.fmtElapsed(59_000));
});

test('耗时超过 1 分钟报分+秒（别只报「1 分钟」，那会失去分辨率）', () => {
  assert.equal(C.fmtElapsed(60_000), '1 分 0 秒', C.fmtElapsed(60_000));
  assert.equal(C.fmtElapsed(90_000), '1 分 30 秒', C.fmtElapsed(90_000));
  assert.equal(C.fmtElapsed(3_600_000), '60 分 0 秒', C.fmtElapsed(3_600_000));
});

// ═════════════ ④ 旧假进度必须已经不在源码里 ══════════════

test('源码里不许再有 fakeSteps（那段是本文件要治的缺陷本体）', () => {
  assert.ok(!/fakeSteps/.test(SRC),
    'fakeSteps 又回来了 —— 假进度那三行写死的百分比还在');
  assert.ok(!/Mock 进度/.test(SRC),
    '「Mock 进度」注释还在，说明那段代码可能也没删');
});

test('旧的三条假进度文案不许复活', () => {
  for (const 假 of ['🚀 工作流启动:', '🔍 解析模板 + 参数', '⚙️ 执行步骤中']) {
    assert.ok(!SRC.includes(假),
      `假进度文案复活了：${假}`);
  }
});

test('_run 必须真的调不确定态，而不是自己再写一遍', () => {
  // 防的是「抽了纯函数但调用点还留在原地写死百分比」——
  // 那和 workflow_status.test.mjs 治过的「复刻品不会随真实代码变红」同族。
  assert.match(SRC, /_startIndeterminate\(/,
    '_run 里没有调用不确定态进度');
  assert.match(SRC, /_stopIndeterminate\(\)/,
    '结束时没有停止不确定态 —— 定时器会泄漏');
});

// ═════════════ ⑤ 定时器必须能被停掉（上一笔 3b36c6c 的同族）══════════════

test('必须同时存在启动器与停止器', () => {
  assert.match(SRC, /_startIndeterminate\(/, '没有启动器');
  // ⚠⚠ 2026-10-07 **这条判据自己有个洞**（变异台 M7 抓出来的）。
  //   原来只数 `_stopIndeterminate` 出现次数 ≥ 3：
  //     定义 1 + catch 1 + 成功返回 1 = 3
  //   ⇒ 删掉「成功返回后」那一处，仍剩 2 处… 但因为判据写的是 `>= 3`，
  //   而删一处后剩 2 处就该红 —— 实测**实得绿**。
  //   真因：`_startIndeterminate` 的定义体里也调了 `_stopIndeterminate()`，
  //   它把计数补回了 3。**「数出现次数」根本区分不出
  //   「定义 / 启动器内部 / catch / 成功返回」这四种身份。**
  // ⇒ 改成按**上下文**分别钉：catch 分支内一处、成功返回处一处。
  const 停点 = SRC.match(/_stopIndeterminate\(\)/g) || [];
  assert.ok(停点.length >= 4,
    `停止器只出现 ${停点.length} 次：定义 + 启动器内部 + catch + 成功返回，至少 4 处`);

  // 成功返回那一处：必须在 `catch {...}` 的闭合括号之后。
  const i = SRC.indexOf('catch (e) {');
  assert.ok(i > 0, '找不到 catch 分支');
  const catchEnd = SRC.indexOf('    _setProgress(bar, text, 100, `❌ 请求失败', i);
  assert.ok(catchEnd > i, '找不到 catch 分支的主体');
  const 成功返回处 = SRC.indexOf('_stopIndeterminate();', catchEnd);
  assert.ok(成功返回处 > 0,
    '⚠ catch 之后没有 _stopIndeterminate() —— fetch 成功返回时定时器不会被停，'
    + '它会继续往已经被收尾覆盖的进度条上写。变异 M7 就是删这一处。');
});

test('停止器必须先清定时器再置 null（幂等且不误清）', () => {
  const 段 = SRC.slice(SRC.indexOf('function _stopIndeterminate'),
                      SRC.indexOf('function _fmtElapsed'));
  assert.match(段, /clearInterval\(_indetTimer\)/,
    '停止器没有清定时器');
  assert.match(段, /_indetTimer\s*=\s*null/,
    '停止器没有把 _indetTimer 置 null ⇒ 重复调用会误清别人的定时器');
});

test('启动器开头必须先停掉上一次的（两个 run 的时间不能叠在一个数字里）', () => {
  const 段 = SRC.slice(SRC.indexOf('function _startIndeterminate'),
                      SRC.indexOf('_indetTimer = setInterval'));
  const 首 = 段.slice(0, 段.indexOf('_indetStart = Date.now()'));
  assert.match(首, /_stopIndeterminate\(\)/,
    '启动器没有先停掉上一次的计时器 —— 连跑两次会串台');
});

// ═════════════ ⑥ CSS：条必须真的在动 ══════════════

test('CSS 必须有不确定态样式且带动画', () => {
  assert.match(CSS, /\.wf-progress-fill--indeterminate/,
    '没有不确定态样式 —— 条会静止，用户以为卡死');
  assert.match(CSS, /animation:\s*wf-indeterminate-slide/,
    '不确定态没有动画');
  assert.match(CSS, /@keyframes\s+wf-indeterminate-slide/,
    '动画名有了但没有 keyframes ⇒ 不动');
});

test('动效必须有 prefers-reduced-motion 降级', () => {
  assert.match(CSS, /@media\s*\(prefers-reduced-motion:\s*reduce\)/,
    '没有动效降级 —— 前庭敏感用户会被这条动着的条影响');
});

test('JS 必须真的加上那个 class（CSS 写了不等于用上了）', () => {
  assert.match(SRC, /classList\.add\(\s*['"]wf-progress-fill--indeterminate/,
    'JS 没有加不确定态 class —— CSS 那一整段是死的');
});

// ═════════════ ⑦ 负控：扫描器自己能不能扫到东西 ══════════════

test('【扫描器自证】断言本身抓得到东西', () => {
  // ⚠⚠ 本仓库反复付过学费的一条：扫到 0 个匹配时判据会**恒绿**。
  //   拿同一组正则去扫一段**故意写坏的**文本，必须报出匹配。
  const 坏源码 = SRC
    + '\nconst fakeSteps=[{p:45,msg:"⚙️ 执行步骤中..."}];'
    + '\n_setProgress(bar,text,45,"45%");';
  assert.ok(/fakeSteps/.test(坏源码), '扫描器自证失败：认不出 fakeSteps');
  assert.ok(/Mock 进度/.test(SRC + '// Mock 进度'), '扫描器自证失败');
  assert.ok(/%/.test(C.indeterminateText('x', 0) + '45%'),
    '扫描器自证失败：认不出百分号');
  // 反向自证：真实的源码里不该有这些
  assert.ok(!/fakeSteps/.test(SRC), '反向自证失败：源码里竟真有 fakeSteps');
});