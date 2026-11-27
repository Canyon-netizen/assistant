/**
 * app/frontend/tests/facets_more_button.test.mjs
 *
 * 守卫：论文库筛选里的「全部 N 个 ▾ / 收起 ▴」按钮必须真的能展开。
 *
 * 背景（2026-10-03 源码复现 + 真库实测）
 * -----------------------------------------
 * `app/frontend/js/papers.js` 的 onPanelClick() 里：
 *
 *     if (a === 'facets-more' || a === 'facets-less') {
 *       var fdim = btn.getAttribute('data-dim') || 'category';
 *
 * 而 **`btn` 在 papers.js 全文里从未被声明过**：
 *   - 其余 18 处出现都是 HTML 字符串里的 `<button class="papers-btn">`，
 *     或者是 CSS 类名 `"papers-btn"` —— 都不是标识符
 *   - IIFE 内没有 `var btn` / `let btn` / `const btn` / `function btn`
 *   - 同文件同 handler 里其它分支用的都是 `act`（= `t.closest('[data-act]')`）
 *
 * ⇒ 点一下必然抛 `ReferenceError: btn is not defined`，按钮静默没反应。
 *
 * ## 触发条件在真实库上恒成立（不是理论隐患）
 *
 * papers.js:1147  `var FACET_TOP_N = 10;`
 * papers.js:1576  `var collapsible = (dim === 'category' || dims[d].from === 'cats');`
 * papers.js:1577  `if (collapsible && !isExpanded(dim) && keys.length > FACET_TOP_N)`
 *
 * 父会话对真库实测 `GET /api/papers?limit=1`：
 *
 *     facets 维度: ['category', 'cats', 'source', 'year']
 *     category: 66 个取值     ← 66 > 10
 *     total: 837
 *
 * ⇒ 那个按钮在你自己的论文库里**必然被渲染出来**，而且必然点得炸。
 *
 * ## 正确的元素是 `act`
 *
 * papers.js:1592-1598 渲染时给了 `data-act="facets-more|facets-less"`
 * 加上 `data-dim="<维度>"`；papers.js:2502 `var act = t.closest('[data-act]')`。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const PAPERS_JS = readFileSync(join(FRONT, 'js/papers.js'), 'utf8');

// ── 1. 目标元素必须是 act ──────────────────────────────────────
//
// ⚠️ 这里刻意**不做**「全文还有几处 btn」这种计数判据：papers.js 里有正则字面量
//    （如 .replace(/[&<>"']/g, ...)），朴素的「剥掉引号内容」会把正则里的引号当成
//    字符串起点，从那里一路吞到文件末尾，得到一个巨型假文本，计数恒为 1。
//    本文件第一版就栽在这里 —— 那是仪器坏了，不是产品坏了。
// 真正能抓 bug 的是下面的**行为判据**：把分支源码真跑一遍，若引用了未声明的
// 标识符，Node 一定抛 ReferenceError。

test('facets 分支取 data-dim 的那一行就是修复后的形态', () => {
  assert.ok(
    /var fdim = act\.getAttribute\('data-dim'\) \|\| 'category';/.test(PAPERS_JS),
    "应是 `var fdim = act.getAttribute('data-dim') || 'category';`" +
    '（原来写的是未声明的 btn）',
  );
});

test('真跑该分支不抛 ReferenceError（原 bug 会在这里炸）', () => {
  // 若代码退回 btn.getAttribute(...)，这里必然抛
  // ReferenceError: btn is not defined —— 这就是这条判据的牙齿。
  const { painted } = runBranch({ dataDim: 'category' });
  assert.strictEqual(painted, 1, '分支应正常跑完并刷新列表，而不是抛异常');
});

test('papers.js 确实声明了 act（修复后的目标元素）', () => {
  assert.ok(/var act = t\.closest\('\[data-act\]'\)/.test(PAPERS_JS),
    'onPanelClick 里应该有 `var act = t.closest(\'[data-act]\')`');
});

// ── 2. facets-more/less 分支取的是 act ─────────────────────────

test('facets-more/less 分支用 act 取 data-dim', () => {
  // ⚠️ 必须从 `if (a === 'facets-more'` 起头：若从 `a === 'facets-more'` 起头，
  //    等于把 if ( 的左括号切在外面，拼出来的片段语法不完整（Unexpected token ')'）。
  const i = PAPERS_JS.indexOf("if (a === 'facets-more' || a === 'facets-less')");
  assert.ok(i > 0, '找不到 facets-more/less 分支');
  const j = PAPERS_JS.indexOf('return;', i);
  assert.ok(j > i, '分支没找到结尾');
  const branch = PAPERS_JS.slice(i, j);

  // 这里只断言「取到了 act」，不反过来断言「分支里没有 btn」——
  // 解释这个 bug 的注释本身就写着 btn，做反向断言需要先剥注释，
  // 而 papers.js 里的正则字面量会让朴素的剥字符串整个失效。
  // 「btn 是不是真的炸了」交给上面的行为判据（真跑一遍会抛 ReferenceError）。
  assert.ok(
    /var fdim = act\.getAttribute\('data-dim'\)/.test(branch),
    'fdim 必须从 act 上取',
  );
});

test('fdim 有兜底默认值，data-dim 缺失时不会回落到未声明变量', () => {
  const m = /var fdim = act\.getAttribute\('data-dim'\) \|\| 'category';/
    .exec(PAPERS_JS);
  assert.ok(m, "fdim 应写成 `act.getAttribute('data-dim') || 'category'`");
});

// ── 3. 渲染侧：按钮确实带 data-dim / data-act ──────────────────

test('渲染出的按钮带 data-act 与 data-dim（否则 act 取不到维度）', () => {
  assert.ok(/data-act="facets-more" data-dim="/.test(PAPERS_JS),
    '展开按钮应渲染成 data-act="facets-more" data-dim="<维度>"');
  assert.ok(/data-act="facets-less" data-dim="/.test(PAPERS_JS),
    '收起按钮应渲染成 data-act="facets-less" data-dim="<维度>"');
});

test('阈值常量仍是 10（判据的触发前提，改了就该同步改这里）', () => {
  assert.ok(/var FACET_TOP_N = 10;/.test(PAPERS_JS),
    'FACET_TOP_N 变了，本测试里「66 > 10 所以按钮必然渲染」的前提要重新核');
});

// ── 4. 行为：真跑那个分支 ──────────────────────────────────────
//
// 抽出 facets-more/less 分支的源码，注入桩依赖后执行，验证：
//   - data-dim 存在 → 用它，且切到展开态
//   - data-dim 缺失 → 回落到 'category'
//   - showAllCategories 之前不存在 → 先建好再建（不是炸掉）

function runBranch({ dataDim }) {
  const i = PAPERS_JS.indexOf("if (a === 'facets-more' || a === 'facets-less')");
  const j = PAPERS_JS.indexOf('return;', i);
  const branch = PAPERS_JS.slice(i, j);
  // ⚠️ 必须自己补一个 '}'：new Function 生成的包装函数自带一个收尾 '}'，
  //   那个 '}' 会被这里的 if 花括号吃掉，于是函数体不闭合 → Unexpected token ')'。
  //   （本文件前几版全栽在这一处，表现是「单行 if 也编译不过」。）
  const body = branch + '\nreturn;\n}';

  const _lib = {};
  let painted = 0;
  const act = {
    getAttribute: (k) => (k === 'data-dim' ? dataDim : null),
  };
  const fn = new Function(
    'a', 'act', '_lib', 'paintLibrary',
    body,
  );
  fn('facets-more', act, _lib, () => { painted += 1; });
  return { _lib, painted };
}

test('点「全部 N 个 ▾」→ 用 data-dim 展开，并刷新列表', () => {
  const { _lib, painted } = runBranch({ dataDim: 'category' });
  assert.strictEqual(_lib.showAllCategories.category, true,
    '点击后该维度应切到展开态');
  assert.strictEqual(painted, 1, '应刷新一次列表');
});

test('data-dim 缺失 → 回落到 category，不抛异常', () => {
  const { _lib, painted } = runBranch({ dataDim: null });
  assert.strictEqual(_lib.showAllCategories.category, true);
  assert.strictEqual(painted, 1);
});

test('维度是 task 时不会误改 category', () => {
  const { _lib } = runBranch({ dataDim: 'task' });
  assert.strictEqual(_lib.showAllCategories.task, true, 'task 应被展开');
  assert.strictEqual(_lib.showAllCategories.category, false,
    '不该顺手把 category 也展开');
});
