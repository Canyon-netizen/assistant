/**
 * app/frontend/tests/papers_pull_binding_truth.test.mjs
 *
 * 守卫：「今天新来了什么」那个面板，**说的是不是当前这个库**。
 *
 * ## 缺陷（2026-10-21 实测）
 * -----------------------
 * 拉取状态文件 `arxiv_pull_state.json` 是**共享**的：
 * 夜间任务、面板、试跑都写它 ⇒ 一次对着**别的库**的运行
 * 会把生产面板的「上次拉取」覆盖掉。
 *
 * ⚠⚠ 实测那一次更狠：**状态记的路径与当前路径逐字相同**
 *   （`/Users/zr/assistant/memory_store/papers.db`），
 *   而那个库**已经被搬走**（`memory_store/` 里只剩状态文件）
 *   ⇒ 只比路径会**判绿**
 *   ⇒ ⇒ 「入库 59 篇」说的那 59 篇，现在不在任何库里。
 *
 * ⇒ 所以后端给的是**四档判决**（`core/pull_state.binding`）：
 *   `ok` / `other_db`（另一个库）/ `missing_db`（指向的库现在不存在）/
 *   `unknown_db`（没说是哪个库）。
 *
 * ## 本文件钉的两件事
 *
 * 1. 判决不是 `ok` 时，**必须说出来**（⛔ 静默隐藏 = 「没查到就说没有」）
 * 2. **「不知道」不许说成「另一个」** —— 「另一个库」是一个关于事实的断言
 *
 * ## 本文件怎么验
 * `pullSummaryText` 是**纯函数**（不碰 DOM），用 `node:vm` **真执行**
 * `papers.js`（装置见 `_load_papers.mjs`），直接喂真实输入看真实输出 ——
 * 不对源码做正则匹配。
 *
 * 运行: node --test app/frontend/tests/papers_pull_binding_truth.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();
assert.ok(P && typeof P.pullSummaryText === 'function',
  'papers.js 必须导出 pullSummaryText（判据要落在可执行代码上）');

/** 后端给的一条「上次拉取」记录（四档判决都带上） */
function rec(binding, extra = {}) {
  return Object.assign({
    status: 'done',
    ingested: 59,
    errors: 0,
    with_fulltext: 0,
    abstract_only: 59,
    finished_at: 1768003600,
    db: '/Users/zr/assistant/memory_store/papers.db',
    db_matches: true,
    db_binding: Object.assign({ verdict: 'ok', same: true, exists: true }, binding),
  }, extra);
}

test('判决是 ok 时不许多嘴', () => {
  const t = P.pullSummaryText(rec({}), '');
  assert.ok(!/⚠/.test(t), '正常情形不该出现警告：' + t);
  assert.ok(/入库 59 篇/.test(t), t);
});

test('另一个库必须说出来', () => {
  const t = P.pullSummaryText(rec({
    verdict: 'other_db', same: false, exists: true,
    reason: '这条记录说的是另一个库（/other/papers.db）⇒ 它说的不是当前这个库的入库',
  }), '');
  assert.ok(/另一个库/.test(t), '没说出「另一个库」：' + t);
  assert.ok(/⚠/.test(t), '必须带警示：' + t);
});

test('指向的库现在不存在必须说出来', () => {
  const t = P.pullSummaryText(rec({
    verdict: 'missing_db', same: true, exists: false,
    reason: '这条记录指向的库现在不存在（/x/papers.db）⇒ 那次入库的论文无法在当前库里核实',
  }), '');
  assert.ok(/不存在/.test(t), '没说出「那个库不在了」：' + t);
  assert.ok(/⚠/.test(t), '必须带警示：' + t);
});

test('没说是哪个库必须说出来，且不许说成「另一个库」', () => {
  const t = P.pullSummaryText(rec({
    verdict: 'unknown_db', same: null, exists: null,
    reason: '状态里没记是哪个库 ⇒ 那次入库在当前库里无法核实',
  }, { db_matches: null }), '');
  assert.ok(/没记/.test(t), '没说出「没记是哪个库」：' + t);
  assert.ok(!/另一个库/.test(t), '「不知道」不许说成「另一个库」：' + t);
});

test('全文/摘要拆分照旧照实说', () => {
  const t = P.pullSummaryText(rec({}), '');
  assert.ok(/全文 0 篇/.test(t), t);
  assert.ok(/仅摘要 59 篇/.test(t), t);
});

test('后端没给全文篇数时不许编一个数出来', () => {
  const r = rec({});
  delete r.with_fulltext;
  delete r.abstract_only;
  const t = P.pullSummaryText(r, '');
  assert.ok(/后端未报告全文篇数/.test(t), t);
});

test('那次入库不在这个库里必须说出来', () => {
  // ⚖ 路径对得上**也不代表**那次入库还在库里
  //   （实测：记录说的就是当前这个库，而库里一篇都没有）
  const t = P.pullSummaryText(rec({}, {
    content_check: {
      verdict: 'contradiction', claimed: 59, actual: 0,
      reason: 'state 说入库 59 篇，但当前这个库里**一篇都没有** ⇒ 那次入库的论文不在这个库里',
    },
  }), '');
  assert.ok(/不在这个库里/.test(t), '没说出「那次入库不在这个库里」：' + t);
  assert.ok(/⚠/.test(t), '必须带警示：' + t);
});

test('内容核对说一致时不许多嘴', () => {
  const t = P.pullSummaryText(rec({}, {
    content_check: { verdict: 'consistent', claimed: 59, actual: 18962 },
  }), '');
  assert.ok(!/不在这个库里/.test(t), t);
});
