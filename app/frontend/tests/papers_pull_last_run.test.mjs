/**
 * app/frontend/tests/papers_pull_last_run.test.mjs
 *
 * 守卫：**「今天新来了什么」那个面板跨重启不许说「还没有拉取过」**。
 *
 * 缺陷（2026-10-21）
 * ------------------
 * 后端 `JOB` 是模块级单例、拉取状态只在**进程内存**里
 * ⇒ 应用一重启，`GET /api/arxiv/pull/status` 就回到 `status:"idle"`，
 * 而 `pullDoneText` 对 `idle` **一律**说「还没有拉取过」。
 * ⇒ 明明昨天入库了 20 篇，重启后界面说「从来没有拉取过」。
 *
 * ⚠ 同一个面板的**扫描结果**是读磁盘的（重启后照样在）
 *   ⇒ 一个面板里两个状态源，后者重启后变成谎话。
 *
 * ## 本文件钉的三件事
 *
 * 1. `idle` + 有上次记录 ⇒ **不说**「还没有拉取过」，要说上次拉了什么
 * 2. `idle` + 真的没有记录 ⇒ 才可以说「还没有拉取过」
 * 3. `idle` + 记录读不出来 ⇒ **也不许**说「还没有拉取过」
 *    （「读不到」与「没有」是两件事）
 *
 * ## 本文件怎么验
 * `pullDoneText` 是**纯函数**（不碰 DOM、不读 `_lib`），
 * 用 `node:vm` + 最小 shim **真执行** `papers.js`（装置见 `_load_papers.mjs`），
 * 直接喂真实输入看真实输出 —— 不对源码做正则匹配。
 *
 * 运行: node app/frontend/tests/papers_pull_last_run.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports, PAPERS_JS } from './_load_papers.mjs';

const P = loadPapersExports();
assert.ok(P && typeof P.pullDoneText === 'function',
  'papers.js 必须导出 pullDoneText（判据要落在可执行代码上）');

/** 一次真实跑完的拉取（后端落盘的那份记录长这样） */
const LAST_RUN = {
  status: 'done',
  subscription: 'steering',
  done: 3,
  ingested: 20,
  errors: 0,
  with_fulltext: 2,
  abstract_only: 18,
  started_at: 1768000000,
  finished_at: 1768003600,
};

// ═══════════════ 一、有上次记录时，不许说「还没有拉取过」 ═══════════════

test('重启后有上次拉取记录时，不许说「还没有拉取过」', () => {
  const t = P.pullDoneText({ status: 'idle', ingested: 0, last_run: LAST_RUN });
  assert.ok(!/还没有拉取过/.test(t),
    '明明拉过，重启后却说「还没有拉取过」：' + t);
  assert.ok(/上次/.test(t), '要说清这是「上次」那一次：' + t);
});

test('重启后要报出上次的实数（入库 / 全文 / 仅摘要）', () => {
  const t = P.pullDoneText({ status: 'idle', ingested: 0, last_run: LAST_RUN });
  // ⚠ 断言**确切短语**而不是裸数字：日期「2026-10-21」里就有「20」，
  //   裸数字断言会被日期蒙混过关（这类「看起来对」的断言本仓栽过）。
  assert.ok(t.includes('入库 20 篇'), '没报上次的入库数：' + t);
  assert.ok(t.includes('全文 2 篇'), '没报上次的全文篇数：' + t);
  assert.ok(t.includes('仅摘要 18 篇'), '没报上次的仅摘要篇数：' + t);
  // ⚠ 与 `papers_pull_truth.test.mjs` 同一族：
  //   「入库 N 篇」≠「N 篇有全文」⇒ 两个数必须都在，且摘要那个不能被吞。
  assert.ok(/仅摘要/.test(t), '「仅摘要」这个词必须出现：' + t);
});

test('能确定是面板自己拉的就标出来', () => {
  const t = P.pullDoneText({
    status: 'idle', ingested: 0,
    last_run: Object.assign({}, LAST_RUN, { source: 'gui' }),
  });
  assert.ok(/面板/.test(t), '没标出是面板自己拉的：' + t);
});

test('负控：来源不明时不猜是谁拉的', () => {
  const t = P.pullDoneText({ status: 'idle', ingested: 0, last_run: LAST_RUN });
  assert.ok(!/面板/.test(t), '来源不明却说是面板拉的（那是编事实）：' + t);
});

test('重启后要报出上次拉取的时间', () => {
  const t = P.pullDoneText({ status: 'idle', ingested: 0, last_run: LAST_RUN });
  assert.ok(/\d{4}-\d{2}-\d{2}/.test(t),
    '没报上次的日期（用户没法判断这是多久以前的）：' + t);
});

test('负控：上次那轮一篇都没入库时，不许编出「入库 0 篇」', () => {
  const t = P.pullDoneText({
    status: 'idle', ingested: 0,
    last_run: { status: 'done', ingested: 0, errors: 0, finished_at: 1768003600 },
  });
  assert.ok(!/还没有拉取过/.test(t), t);
  assert.ok(!/入库 0 篇/.test(t), '0 篇不该报「入库 0 篇」：' + t);
  assert.ok(/没有新论文/.test(t), '该说「上次没有新论文入库」：' + t);
});

test('负控：上次失败时要报出失败，不许说成拉完了', () => {
  const t = P.pullDoneText({
    status: 'idle', ingested: 0,
    last_run: {
      status: 'error', ingested: 0, errors: 3,
      error: '检索全线失败', finished_at: 1768003600,
    },
  });
  assert.ok(/失败/.test(t), t);
  assert.ok(t.includes('检索全线失败'), '后端给的原因被吞了：' + t);
});

// ═══════════════ 二、真的没拉过，才可以说「还没有拉取过」 ═══════════════

test('真的没有记录时，才可以说「还没有拉取过」', () => {
  const t = P.pullDoneText({ status: 'idle', ingested: 0 });
  assert.ok(/还没有拉取过/.test(t), t);
});

test('负控：last_run_state=missing 时也还是「还没有拉取过」', () => {
  const t = P.pullDoneText({
    status: 'idle', ingested: 0, last_run: null, last_run_state: 'missing',
  });
  assert.ok(/还没有拉取过/.test(t), t);
});

// ═══════════════ 三、读不出来 ≠ 没有 ═══════════════

test('记录读不出来时，不许说「还没有拉取过」', () => {
  const t = P.pullDoneText({
    status: 'idle', ingested: 0, last_run: null,
    last_run_state: 'unreadable', last_run_error: '记录文件损坏',
  });
  assert.ok(!/还没有拉取过/.test(t),
    '读不出来被说成「从来没有拉取过」：' + t);
  assert.ok(/读不出来/.test(t), '要说清是「读不出来」：' + t);
  assert.ok(t.includes('记录文件损坏'), '后端给的原因被吞了：' + t);
});

// ═══════════════ 四、正在跑的时候不受影响 ═══════════════

test('正在拉取时，界面仍说「拉取中」而不是去报上次', () => {
  const t = P.pullDoneText({
    status: 'running', done: 2, ingested: 0, current: '正在检索 arXiv…',
    last_run: LAST_RUN,
  });
  assert.ok(/拉取中/.test(t), t);
  assert.ok(!/入库 20 篇/.test(t), '运行中就把上次的数字报成这次的：' + t);
});

// ═══════════════ 五、面板得真的去读，否则上面那套到不了屏幕上 ═══════════════

/** 剥掉行注释与块注释（与既有判据同一把尺子）。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}

test('打开拉取面板必须去读一次真实状态', () => {
  // ⚠⚠ 这一条比前面所有条都关键：**上一条链路全对也没用**，
  //   如果面板打开时不去读状态，用户看到的还是那行写死的静态文案。
  //   而原来的 `watchPull()` **只在点了「开始拉取」之后**才会跑
  //   ⇒ 那行「还没有拉取过」**永远是假的**。
  const start = PAPERS_JS.indexOf('function togglePullPanel');
  assert.ok(start > 0, '找不到 togglePullPanel');
  const end = PAPERS_JS.indexOf('\n  function ', start + 10);
  const seg = stripComments(PAPERS_JS.slice(start, end > start ? end : start + 1600));
  assert.ok(/refreshPullStatus\(\)/.test(seg),
    '打开面板时没有去读真实状态（那行文案就永远是假的）：\n' + seg);
});

test('读状态的那一步用裸 fetch（fetchJson 会把失败原因提前丢掉）', () => {
  const start = PAPERS_JS.indexOf('function refreshPullStatus');
  assert.ok(start > 0, '找不到 refreshPullStatus');
  const end = PAPERS_JS.indexOf('\n  function ', start + 10);
  const seg = stripComments(PAPERS_JS.slice(start, end > start ? end : start + 2000));
  assert.ok(seg.includes("fetch('/api/arxiv/pull/status')"),
    'refreshPullStatus 应直接用 fetch');
  assert.ok(!seg.includes('fetchJson'),
    'refreshPullStatus 不该走 fetchJson（失败原因会在读到之前被丢掉）');
});

test('静态文案不许预判历史（还没读状态就下「还没有拉取过」的结论）', () => {
  // ⚠ 静态 HTML 是**还没读过任何状态**就渲染出来的东西 ⇒
  //   它不能替历史下结论。历史由真状态来报（`pullDoneText`）。
  const i = PAPERS_JS.indexOf('id="papers-pull-status"');
  assert.ok(i > 0, '找不到拉取状态那一行');
  const seg = PAPERS_JS.slice(i, i + 400);
  assert.ok(!/还没有拉取过/.test(seg),
    '静态文案预判了历史（面板打开后会被真状态覆盖，但那一瞬是假的）：\n' + seg);
});
