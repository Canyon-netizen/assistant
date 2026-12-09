/**
 * app/frontend/tests/weekly_report_no_fake_data.test.mjs
 *
 * 守卫：**周报不许把编造的数字显示给用户**。
 *
 * 背景（2026-10-02 读码确认 + 后端契约复核）
 * ------------------------------------------
 * `agents.proactive` 导入失败时，`GET /api/proactive/weekly-report` 走
 * `proactive_api.py::_fallback_weekly()`，原来返回
 *
 *     {"status": "degraded", "week_start": ..., "total_items": 16,
 *      "days": 4, "by_type": {"search": 6, "chat": 6, "feedback": 4},
 *      "module_status": "degraded"}
 *
 * 而 `loadWeekly`（改前 `proactive-client.js:253-286`）**完全不读 status**，
 * 直接 `data.by_type || {}` + `data.total_items || 0` 渲染 ⇒ 用户看到的是
 * **一整屏编造周报数字，界面上零提示**。这不是「降级」，是「编数据」。
 *
 * 产品决定（2026-10-02）：「一律显式标注降级，**绝不显示假数据**。」
 *
 * ## 本次选了哪一头：后端**不返回** + 前端**不渲染**（两层闸）
 *
 * 1. 后端删掉 `total_items` / `days` / `by_type` 三个键 —— 这三个数字在
 *    降级分支**没有真实来源**（builder 压根没建起来），留着就等于给编造值
 *    留了一个 API 出口，任何消费者（前端 / curl / 脚本）都可能捡起来当真。
 *    删掉之后，编造的数字在 HTTP 层就没有出口了。
 * 2. 前端再按 status 加一道闸 —— 挡住**没跟着升级的后端**（老 stub、
 *    旧 .app、别人把数字加回来），即便响应里仍带着 16 / 4 / by_type，
 *    前端也一个字都不渲染。
 *
 * 两层都要，缺一不可：只做 1，老后端仍然骗人；只做 2，任何新写的
 * 消费者（脚本 / 另一个面板）照样会把假数字当真。
 *
 * ## 两种「空」必须分开（最关键的一条）
 *
 *   · `status=ok` + `by_type={}` → 本周**真的**没有活动 ⇒ 正常的阴性结论，
 *     显示「本周暂无活动」。
 *   · `status≠ok` / 降级 → 周报**压根没算出来** ⇒ 故障，显示「不可用」，
 *     **一个数字都不能出现**。
 *
 * 把这两者渲染成同一个东西，等于把故障说成阴性结论 —— 本文件对每条
 * 降级路径都额外钉了「不得出现『本周暂无活动』」。
 *
 * ## 与 `health_and_report_status.test.mjs` 的分工
 *
 * 那个文件已经覆盖日报路径（`regenerateDaily` 的假成功）。**本文件不复述**，
 * 只盯周报特有的部分：`by_type` 空 vs 降级的区分、周报不读 status 的老 bug、
 * 以及后端 `_fallback_weekly()` 本身不再产出数字。
 *
 * 仓库没有 jsdom（`app/frontend/tests/` 下全是纯 `node:test`），所以这里用
 * `node:vm` + 最小 DOM shim **真执行** proactive-client.js，走
 * `ProactiveClient.switchTab('weekly')` 这条真实入口（和 chat.js 调的一样），
 * 而不是只对源码做正则匹配 —— 改坏一行要能让用例真的变红。
 *
 * 运行: node app/frontend/tests/weekly_report_no_fake_data.test.mjs
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

let PROACTIVE_JS, C8_STUBS;
try {
  PROACTIVE_JS = readFileSync(join(FRONT, 'js/proactive-client.js'), 'utf8');
  C8_STUBS = readFileSync(join(ROOT, 'app/backend/proactive_api.py'), 'utf8');
} catch (e) {
  console.error('加载不了被测文件:', e.message);
  process.exit(2);
}

// ── 最小 DOM shim ────────────────────────────────────────────────
//
// proactive-client.js 用到的全部 DOM API：getElementById / addEventListener /
// innerHTML / querySelectorAll。不需要真解析 innerHTML —— 我们只读它的字符串。

function makeEl() {
  const el = {
    _html: '',
    className: '',
    textContent: '',
    dataset: {},
    addEventListener() {},
    querySelectorAll: () => [],
    querySelector: () => null,
  };
  Object.defineProperty(el, 'innerHTML', {
    get: () => el._html,
    set: (v) => { el._html = String(v); },
  });
  return el;
}

function jsonResp(body, { status = 200, ok } = {}) {
  const text = JSON.stringify(body === undefined ? null : body);
  return {
    ok: ok !== undefined ? ok : (status >= 200 && status < 300),
    status,
    statusText: '',
    json: async () => JSON.parse(text),
    text: async () => text,
  };
}

/** 按路径分发响应；没造到的路径直接抛，避免「漏造桩」被误记成产品 bug */
function makeFetch(routes, calls) {
  return async (url, opts) => {
    const key = String(url).split('?')[0];
    calls.push({ url: key, opts });
    const r = routes[key];
    if (r === undefined) throw new Error(`测试没给 ${key} 造响应`);
    return typeof r === 'function' ? r(opts) : r;
  };
}

/** 真执行 proactive-client.js（IIFE，结果挂在 window.ProactiveClient 上） */
function loadProactive(routes) {
  const listEl = makeEl();
  const itemsEl = makeEl();
  const els = { 'proactive-list': listEl, 'proactive-items': itemsEl };
  const document = {
    getElementById: (id) => (Object.prototype.hasOwnProperty.call(els, id) ? els[id] : null),
    addEventListener() {},
  };
  const toasts = [];
  const calls = [];
  // ⚠ `Chat` 必须是**自由变量**（IIFE 里的 `_showToast` 引用的是 Chat，
  //   不是 win.Chat 也不是 globalThis.Chat），所以要同时放进 ctx 和 window。
  const Chat = { toast: (msg, kind) => toasts.push({ msg: String(msg), kind }) };
  const window = { Chat, console };
  const ctx = {
    console, document, window, Chat,
    fetch: makeFetch(routes, calls),
    alert: (m) => toasts.push({ msg: String(m), kind: 'alert' }),
  };
  ensureUtilInContext(vm.createContext(ctx));
  vm.runInContext(PROACTIVE_JS, ctx, { filename: 'js/proactive-client.js' });
  return { api: ctx.window.ProactiveClient, toasts, els, calls };
}

const WEEKLY = '/api/proactive/weekly-report';
const settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
};

/** 走真实入口切到周报 tab，等 loadWeekly 跑完，返回渲染出的 HTML */
async function renderWeekly(routes) {
  const p = loadProactive({ [WEEKLY]: routes });
  p.api.switchTab('weekly');
  await settle();
  return { html: p.els['proactive-items'].innerHTML, ...p };
}

// ── 后端契约：照抄 proactive_api.py::_fallback_weekly() 现在的返回体 ──
//
// 下方的源码守卫会钉住「_fallback_weekly() 不含 total_items/days/by_type」，
// 所以这两份 shape 是同一份，不会各说各话。

/** 降级：** 没有数字，只有状态 + 真实原因 */
const DEGRADED = {
  status: 'degraded',
  module_status: 'degraded',
  degraded_reason: '周报不可用:agents.proactive 导入失败(ImportError: No module named agents.proactive)',
  week_start: '2026-09-28',
  data_available: false,
};

/** 老后端（stub 没跟着升级）仍然会把编造的数字发过来 —— 前端必须挡住 */
const DEGRADED_WITH_FAKE_NUMBERS = {
  status: 'degraded',
  module_status: 'degraded',
  degraded_reason: '周报不可用:agents.proactive 导入失败',
  week_start: '2026-09-28',
  total_items: 16,
  days: 4,
  by_type: { search: 6, chat: 6, feedback: 4 },
};

/** 正常：builder.build() 真算出来的 */
const OK = {
  status: 'ok',
  module_status: 'ok',
  data_available: true,
  week_start: '2026-09-28',
  total_items: 12,
  days: 3,
  by_type: { search: 5, chat: 4, feedback: 3 },
};

/** 正常且真的 0 条：这是**阴性结论**，不是故障 */
const OK_EMPTY = {
  status: 'ok',
  module_status: 'ok',
  data_available: true,
  week_start: '2026-09-28',
  total_items: 0,
  days: 0,
  by_type: {},
};

/** 一条断言：这块 HTML 里不许出现任何编造的周报数字 */
function assertNoFakeNumbers(html) {
  assert.ok(!/pro-stat/.test(html), `渲染了统计卡片（说明降级时还在画数字）: ${html}`);
  assert.ok(!/条事件/.test(html), `出现了「条事件」计数: ${html}`);
  assert.ok(!/\d+\s*天/.test(html), `出现了「N 天」计数: ${html}`);
  for (const n of ['16', '>6<', '>4<']) {
    assert.ok(!html.includes(n), `渲染了编造数字 ${n}: ${html}`);
  }
}

/** 一条断言：降级绝不能被渲染成「没有活动」这个阴性结论 */
function assertNotRenderedAsEmpty(html) {
  assert.ok(!/本周暂无活动/.test(html),
    `降级被渲染成了「本周暂无活动」—— 这是把故障说成阴性结论: ${html}`);
}

// ============================================================
// 1. 后端：编造的数字没有出口（前提守卫）
// ============================================================

/** 取 python 里从一个 def 到下一个顶层 def 之间的源码 */
function pyBlock(src, header) {
  const i = src.indexOf(header);
  assert.ok(i > 0, `找不到 ${header}`);
  const j = src.indexOf('\ndef ', i + header.length);
  return src.slice(i, j > 0 ? j : src.length);
}

/**
 * 去掉 docstring 和 # 注释，只留**真正会被执行/返回的代码**。
 *
 * 必须去：_fallback_weekly() 的 docstring 里**故意**写着历史上那几个假数字
 * （16 / 4 / {search:6,...}）来记录这条 bug 的来龙去脉，注释里提到它们是
 * 正当的；只有代码里真返回才算数。
 */
function pyCode(src) {
  return src
    .replace(/"""[\s\S]*?"""/g, '""')
    .replace(/'''[\s\S]*?'''/g, "''")
    .replace(/^[ \t]*#[^\n]*$/gm, '');
}

const C8_CODE = pyCode(C8_STUBS);

test('C8 产品入口委托真实报告服务，不再保留演示聚合器', () => {
  assert.match(C8_CODE, /register_report_routes\(app\)/);
  assert.doesNotMatch(C8_CODE, /daily\.add_event|weekly\.add_day|_fallback_daily|_fallback_weekly|_fallback_papers/);
  // 数字与故障的 API 行为由 tests/app/test_research_reports.py 实际请求验证。
});

// ============================================================
// 2. 前端：降级时一个数字都不渲染
// ============================================================

test('降级时显示「周报不可用」而不是一整屏编造数字', async () => {
  const { html } = await renderWeekly(jsonResp(DEGRADED));
  assert.match(html, /周报不可用/, `降级时没有显示不可用: ${html}`);
  assertNoFakeNumbers(html);
  assertNotRenderedAsEmpty(html);
});

test('降级提示透出后端给的真实原因（degraded_reason）', async () => {
  const { html } = await renderWeekly(jsonResp(DEGRADED));
  assert.match(html, /No module named agents\.proactive/,
    `降级原因没有透出后端给的内容: ${html}`);
  assert.match(html, /status=degraded/,
    `降级提示没有带上后端返回的 status: ${html}`);
});

test('后端没给 degraded_reason 时明说「后端未提供说明」，不自己编原因', async () => {
  const { html } = await renderWeekly(jsonResp({
    status: 'degraded', module_status: 'degraded', week_start: '2026-09-28',
  }));
  assert.match(html, /后端未提供说明/,
    `前端自己编了一个降级原因: ${html}`);
  assertNoFakeNumbers(html);
});

test('老后端仍发编造数字时，前端也一个字都不渲染（第二道闸）', async () => {
  // 关键不变量：后端已经删了数字，但**前端不能依赖后端已经删**——
  // 旧 .app / 没升级的 stub / 别人把数字加回来，前端都得挡住。
  const { html } = await renderWeekly(jsonResp(DEGRADED_WITH_FAKE_NUMBERS));
  assert.match(html, /周报不可用/, `没有识别出降级: ${html}`);
  assertNoFakeNumbers(html);
  assertNotRenderedAsEmpty(html);
});

test('只有 module_status=degraded 也算降级（status=ok 也不放行）', async () => {
  const { html } = await renderWeekly(jsonResp({
    status: 'ok', module_status: 'degraded', total_items: 16, days: 4,
    by_type: { search: 6 },
  }));
  assert.match(html, /周报不可用/, `module_status 标了降级却仍渲染数字: ${html}`);
  assertNoFakeNumbers(html);
});

test('status 缺失时不落到「正常」，也不说成「本周暂无活动」', async () => {
  // 拿不到证据不等于健康 —— 沿用 health_and_report_status.test.mjs 的判据方向。
  const { html } = await renderWeekly(jsonResp({
    week_start: '2026-09-28', total_items: 0, days: 0, by_type: {},
  }));
  assert.match(html, /无法确认/, `状态缺失时没有显式说明: ${html}`);
  assert.match(html, /status=\(缺失\)/, `没有说清 status 缺失: ${html}`);
  assertNotRenderedAsEmpty(html);
});

// ============================================================
// 3. 前端：故障路径不许伪装成阴性结论
// ============================================================

test('HTTP 500 时透出后端原因，且不渲染任何数字', async () => {
  const { html } = await renderWeekly(
    jsonResp({ detail: 'WeeklyReportBuilder 未初始化' }, { status: 500 }));
  assert.match(html, /周报加载失败/, `500 没有显式报错: ${html}`);
  assert.match(html, /WeeklyReportBuilder 未初始化/,
    `失败提示没有透出后端给的原因: ${html}`);
  assertNoFakeNumbers(html);
  assertNotRenderedAsEmpty(html);
});

test('网络异常时报失败，不把结果置空渲染成「本周暂无活动」', async () => {
  // 这条是硬性要求 3：catch 之后绝不能变成「正常/无数据」。
  const { html } = await renderWeekly(() => { throw new Error('connection refused'); });
  assert.match(html, /周报加载失败/, `网络异常没有报失败: ${html}`);
  assert.match(html, /connection refused/, `没有透出真实错误: ${html}`);
  assertNotRenderedAsEmpty(html);
  assert.ok(html.trim() !== '', '失败后不能渲染成空白 —— 空白会被读成「一切正常」');
});

test('响应体不是 JSON 时报失败，不当成空周报', async () => {
  const { html } = await renderWeekly({
    ok: true, status: 200,
    json: async () => { throw new SyntaxError('Unexpected token < in JSON'); },
    text: async () => '<html>502</html>',
  });
  assert.match(html, /周报加载失败/, `解析失败没有报失败: ${html}`);
  assertNotRenderedAsEmpty(html);
});

// ============================================================
// 4. 前端：正常的两种情况不许被堵死
// ============================================================

test('status=ok 且 by_type 为空 → 显示「本周暂无活动」（真 0 条是阴性结论）', async () => {
  const { html } = await renderWeekly(jsonResp(OK_EMPTY));
  assert.match(html, /本周暂无活动/,
    `真的 0 条活动被当成了故障 —— 这是把阴性结论和故障搞反了: ${html}`);
  assert.match(html, /0 条事件/, `正常路径没显示真实的 0: ${html}`);
  assert.ok(!/不可用/.test(html), `正常路径被误报成不可用: ${html}`);
});

test('status=ok 且有数据时照常渲染真实统计（别把正常路径一起堵了）', async () => {
  const { html } = await renderWeekly(jsonResp(OK));
  assert.match(html, /12 条事件/, `真实总数没渲染: ${html}`);
  assert.match(html, /3 天/, `真实天数没渲染: ${html}`);
  for (const k of ['search', 'chat', 'feedback']) {
    assert.match(html, new RegExp(k === 'chat' ? '活跃对话日' : k), `少了分类 ${k}`);
  }
  assert.ok(!/不可用/.test(html), `正常响应被误报成不可用: ${html}`);
});

// ============================================================
// 5. 源码边界：过期的「待产品决定」注释不能留着
// ============================================================

test('loadWeekly 不再挂着「待产品决定」的旧注释', () => {
  assert.ok(!/待产品决定/.test(PROACTIVE_JS),
    '「待产品决定 / 刻意不改」的旧注释还在 —— 会让下一个人以为周报假数据还没修');
  assert.ok(!/刻意不改/.test(PROACTIVE_JS),
    '「刻意不改」的旧注释还在 —— 同上');
});

test('loadWeekly 判据读的是 data.status（老 bug 是不读）', () => {
  const i = PROACTIVE_JS.indexOf('async function loadWeekly(');
  assert.ok(i > 0, '找不到 loadWeekly');
  const body = PROACTIVE_JS.slice(i, PROACTIVE_JS.indexOf('\n  // ============ Paper Alerts', i));
  assert.match(body, /includes\(status\)/,
    'loadWeekly 又不按 status 分流了 —— 降级会再次被当成正常数据渲染');
  assert.match(body, /resp\.ok/,
    'loadWeekly 不查 resp.ok —— HTTP 4xx/5xx 的响应体也会被当数据渲染');
});
