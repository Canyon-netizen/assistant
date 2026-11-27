#!/usr/bin/env node
// app/frontend/tests/panel_open.test.mjs
//
// 被测对象:**活动栏 → 论文库面板这条接线**（两段）。
//   段 1（HTML）:index.html 里 #act-papers 的 onclick 是不是 `Papers.openPanel()`
//   段 2（JS） :papers.js 的 openPanel() 是不是用 'papers' 调了 setActivity
//
// 为什么单独一个文件（这是个真漏洞，不是洁癖）：
//   **三个 harness 全都把 setActivity 换成了空函数**——
//     .runtime/e2e_papers_live.mjs:65   setActivity() {}
//     app/frontend/tests/papers_ui.test.mjs:609    setActivity() {}
//     app/frontend/tests/skills_panel.test.mjs:780 setActivity() {}
//   setActivity 正是决定「面板显不显示」的那个函数（chat.js:1799-1801 摘 hidden）。
//   替身是空函数 ⇒ 列表照样渲染、接口照样打、断言照样全绿，
//   而「点了 📚 面板到底显不显示」从头到尾没人验过。
//   替身还顺手掩盖了另一件事：openPanel() 里那行 setActivity 被删掉时，
//   数据链路一点变化都没有，测试不可能发现。
//
// 这里**不重写 chat.js 的 setActivity 逻辑**（重写就是"测复刻"，测的是我的实现
// 不是它的实现）。这里只钉 papers.js 的契约：它必须请求切到 'papers' 这个视图。
// 真正「显不显示」那一层由 chat.js 负责，由浏览器点出来验（见本文件末尾的说明）。
//
// 运行:
//   node app/frontend/tests/panel_open.test.mjs
// 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const INDEX_HTML = join(HERE, '..', 'index.html');

let PAPERS_SRC, INDEX_SRC;
try {
  PAPERS_SRC = readFileSync(PAPERS_JS, 'utf8');
  INDEX_SRC = readFileSync(INDEX_HTML, 'utf8');
} catch (e) {
  console.error('加载不了被测文件:', e.message);
  process.exit(2);
}

// ============================================================
// 1. 加载 papers.js（与 papers_ui.test.mjs 同一种加载法：原样跑，拿 window.Papers）
// ============================================================

/**
 * @param {object} opts
 *   withSetActivity - 注入 window.setActivity 吗（不注入 = 模拟它不存在）
 *   withDocument    - 传 undefined 则跳过 boot()，只测纯函数那一半
 * @returns {{Papers: object, win: object, activityCalls: string[], fetches: string[]}}
 */
function loadPapers({ withSetActivity = true, withDocument = undefined } = {}) {
  const activityCalls = [];
  const fetches = [];
  const win = {
    console,
    // 只**记录**调用，不模拟"视图有没有显示"——显示那一层不是 papers.js 的责任。
    fetch(url) {
      fetches.push(String(url));
      // 假响应：够 papers.js 走完错误分支即可，这里不联网。
      return Promise.resolve({
        ok: false, status: 503,
        text: () => Promise.resolve(''),
        json: () => Promise.resolve({ status: 'error' }),
      });
    },
  };
  if (withSetActivity) {
    win.setActivity = (name) => { activityCalls.push(String(name)); };
  }
  const factory = new Function(
    'window', 'document', 'fetch', 'console',
    `${PAPERS_SRC}\n;return window.Papers;`
  );
  const Papers = factory(win, withDocument, win.fetch, console);
  if (!Papers) throw new Error('papers.js 没有挂出 window.Papers');
  return { Papers, win, activityCalls, fetches };
}

// ============================================================
// 2. 迷你断言框架
// ============================================================

const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });

const clip = (s, n = 220) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length} 字符)` : v;
};
class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
function eq(a, b, why) {
  const sa = JSON.stringify(a), sb = JSON.stringify(b);
  ok(sa === sb, `${why}\n    期望: ${clip(sb)}\n    实际: ${clip(sa)}`);
}
const buttonHtml = (id) => {
  const m = INDEX_SRC.match(new RegExp(`<button[^>]*id="${id}"[^>]*>`, 's'));
  return m ? m[0] : '';
};
const onclickOf = (id) => {
  const m = buttonHtml(id).match(/onclick="([^"]*)"/);
  return m ? m[1] : null;
};

// ============================================================
// 3. 段 1：index.html 的 inline onclick
// ============================================================

test('HTML 接线', '📚 按钮的 onclick 是 Papers.openPanel()', () => {
  eq(onclickOf('act-papers'), 'Papers.openPanel()',
    '#act-papers 的 onclick 必须是 Papers.openPanel()（带命名空间，裸函数名会被 chat.js 的 window.X=X 覆盖）');
});

test('HTML 接线', '没有活动栏按钮用裸 openPanel()（会 ReferenceError）', () => {
  // 裸名在 inline handler 里解析到全局；papers.js 刻意不定义裸全局（它只挂 window.Papers），
  // 所以裸 openPanel() 一点就是 ReferenceError —— 面板永远打不开，而且只在 console 里留一句。
  const bad = [...INDEX_SRC.matchAll(/<button[^>]*onclick="([^"]*)"[^>]*>/g)]
    .map((m) => m[1])
    .filter((code) => /(^|[^.\w])openPanel\s*\(/.test(code));
  eq(bad, [], '这些 onclick 用了裸 openPanel()，点一下必然 ReferenceError');
});

test('HTML 接线', '常规活动栏按钮走 setActivity，任务入口显式选择任务页', () => {
  // 反向护栏：论文库特意绕开了裸名（要 Papers.openPanel），
  // 但**其余按钮**就该继续用全局 setActivity，谁把它们也改成 Papers. 就会在别处出问题。
  for (const id of ['act-home', 'act-projects', 'act-chat', 'act-history', 'act-skills', 'act-files', 'act-workflows']) {
    const code = onclickOf(id);
    ok(code && /setActivity\(/.test(code), `#${id} 的 onclick 丢了 setActivity(…): ${clip(code)}`);
  }
  eq(onclickOf('act-tasks'), "ResearchShell.open('tasks')", '新任务入口须经首页壳打开任务页；生产分发见 sidebar_layout.test.mjs');
  eq(onclickOf('act-proactive'), null, '旧任务与订阅入口已移除，面板仍保留');
});

// ============================================================
// 4. 段 2：papers.js 的 openPanel 契约
// ============================================================

test('JS 接线', "openPanel() 用 'papers' 调 setActivity", () => {
  const { Papers, activityCalls } = loadPapers();
  Papers.openPanel();
  eq(activityCalls, ['papers'],
    "openPanel() 必须切到 'papers' 视图 —— 这行没了，面板数据照常加载但界面永远停在聊天页");
});

test('JS 接线', 'openPanel() 不会顺手切别的视图', () => {
  const { Papers, activityCalls } = loadPapers();
  Papers.openPanel();
  eq(activityCalls.filter((n) => n !== 'papers'), [],
    'openPanel() 不该额外切视图（多切一次会把刚打开的面板又关掉）');
});

test('JS 接线', 'setActivity 不存在时 openPanel() 不抛（降级而不是崩）', () => {
  // typeof 守卫的意义：装配顺序变了 / chat.js 加载失败时，论文库至少还能用面板本身。
  const { Papers } = loadPapers({ withSetActivity: false });
  let threw = null;
  try { Papers.openPanel(); } catch (e) { threw = e; }
  ok(threw === null, `setActivity 缺失时 openPanel() 抛了: ${threw && threw.message}`);
});

// ⚠ 这里**故意没有**「openPanel() 之后应当发出 /api/papers」这条断言。
//   我第一版写了，跑出来是红的 —— 不是产品坏了，是这条断言的前提不成立：
//   document=undefined 时 dom() 返回空元素表，renderPapersPanel() 在
//   `if (!d.panelBody) return` 处提前 return，压根不会去拉列表。
//   要断言这件事必须先搭一个最小 DOM 桩；而"挂载时会拉列表"已经由
//   .runtime/e2e_papers_live.mjs:93 拿真后端验过了，不缺覆盖。
//   前提错误的断言留着比没有更糟：它会让人以为这里是红的＝产品坏了。

// ============================================================
// 5. 跑
// ============================================================

let failed = 0, passed = 0;
let group = null;
for (const c of cases) {
  if (c.group !== group) { group = c.group; console.log(`\n── ${group} ──`); }
  try { c.run(); passed++; console.log('  ✓ ' + c.name); }
  catch (e) { failed++; console.log('  ✗ ' + c.name + '\n    ' + String(e.message).split('\n').join('\n    ')); }
}
console.log(`\n${passed} 通过, ${failed} 失败`);
console.log('\n注意:本文件只钉"请求切视图"这一段。');
console.log('"面板真的变可见"那一层在 chat.js(1799-1801)里,靠 classList 摘 hidden,');
console.log('需要真浏览器点一次才算数 —— node 的最小 DOM 桩没有 CSS,测不了 visible。');
console.log('');
console.log('⚠ 2026-10-02 附:在**内置(FilePanel)浏览器**里这一层验收做不成,别再试。');
console.log('  在 7871 上点 📚 四次,每次都报 dispatched:true,但:');
console.log('    /api/papers 请求数 6 → 6(一次没多)、console 零报错、面板始终 hidden。');
console.log('  判别用的对照实验:点 #btn-monitor(inline onclick="openMonitor()",');
console.log('  会打 /api/monitor/overview)——请求数 0 → 0,同样什么也没发生。');
console.log('  ⇒ **派发的点击根本没到达页面的 inline handler**,那是验收装置坏了,');
console.log('    不是产品缺陷(两段接线都已由本文件 + view_switch.test.mjs 对着真代码证明)。');
console.log('  同一个浏览器里 query/screenshot 还会 275s 超时、拍到全黑空帧');
console.log('  (用 /health 纯 JSON 页做对照才确认是截图链路而不是页面坏了)。');
console.log('  ⇒ 这一层请在真机(pywebview 窗口)里手动点,别在内置浏览器里反复试。');
process.exit(failed ? 1 : 0);
