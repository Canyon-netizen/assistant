/**
 * app/frontend/tests/health_and_report_status.test.mjs
 *
 * 守卫：健康检查与主动报告**不许把「没查成」显示成「一切正常」**。
 *
 * 背景（2026-10-02 读码确认 + 后端契约复核）
 * ----------------------------------------
 * 三处恒假判断 / 假成功：
 *
 * 1) B2 `js/health.js` 的 `showHealthBadge`:
 *        if (data.status === 'ok') { ... '✓ 环境正常' }
 *    而 `GET /api/health`（app/backend/server.py:218）返回的是
 *        {"checks": [...], "summary": checker.summary()}
 *    **根本没有顶层 status 键** ⇒ 判据恒为 false ⇒ 徽章无论环境如何
 *    都显示「⚠ 有问题」。这是「恒假」而不是「假成功」，但同样让人
 *    不再相信这个徽章。
 *
 * 2) C8 `js/health.js` 的两处 `fetch('/api/health')` 都不查 `resp.ok`：
 *    后端 500 时 `data.checks` 是 undefined，旧代码 `data.checks || []`
 *    把它变成「0 项检查」→ 要么回退到 full-check 再洗一次，要么
 *    渲染成空白。**把故障伪装成健康**，是这三处里方向最坏的一处。
 *
 * 3) C5 `js/proactive-client.js` 的 `regenerateDaily` 不查 `resp.ok`、
 *    也不查 `data.status`：后端 `agents.proactive` 导入失败时
 *    `POST /api/proactive/daily-report/generate` 返回
 *        {"status": "degraded", "module_status": "degraded",
 *         "appended_events": 0, ...}   ← proactive_api.py:282-288
 *    旧代码照样弹「✅ 日报已生成(追加 0 个事件)」—— 零个事件也报成功。
 *
 * ## 最关键的一条：健康检查的失败方向不能反
 *
 * 判据不只是「多查一个字段」，而是**任何拿不到证据的路径都不能落到
 * 「正常」上**。所以本文件对 `checkHealth` 额外钉了三条：
 *   · 后端 5xx → 容器显示「检查失败」+ 后端给的原因，不是空白
 *   · 200 但响应体不是约定形状（checks 缺失）→ 报失败，不当成「0 项检查」
 *   · 两条路都空 → 显式报失败，不渲染成空白（空白会被读成「一切正常」）
 *
 * ## B3（周报假数据）刻意不在本文件里断言
 *
 * `_fallback_weekly()`（proactive_api.py:202）返回 total_items=16 /
 * days=4 / by_type 一整套写死数字，而 `loadWeekly` 不读 status。
 * 「降级时显示不可用 / 隐藏面板 / 打标保留」是**产品决定**，正在等拍板。
 * ⇒ 本文件**既不钉住现状、也不钉住任何一种修法**：那样只会让先落地的人
 * 被后来者的合法改动打红。`loadWeekly` 里已加注释说明这个边界。
 *
 * 运行: node app/frontend/tests/health_and_report_status.test.mjs
 * 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');
let HEALTH_JS, PROACTIVE_JS;
try {
  HEALTH_JS = read('js/health.js');
  PROACTIVE_JS = read('js/proactive-client.js');
} catch (e) {
  console.error('加载不了被测文件:', e.message);
  process.exit(2);
}
const SERVER_PY = readFileSync(join(ROOT, 'app/backend/server.py'), 'utf8');
const HEALTH_PY = readFileSync(join(ROOT, 'app/backend/health.py'), 'utf8');
const C8_STUBS = readFileSync(join(ROOT, 'app/backend/proactive_api.py'), 'utf8');

// ============================================================
// 桩：只提供被测代码真正用到的 API，逻辑一律是被测文件自己的
// ============================================================

function jsonResp(body, { status = 200, ok } = {}) {
  const text = JSON.stringify(body);
  return {
    ok: ok !== undefined ? ok : (status >= 200 && status < 300),
    status,
    statusText: '',
    json: async () => JSON.parse(text),
    text: async () => text,
  };
}

/** 按路径分发响应；没造到的路径直接抛，避免「漏造桩」被误记成产品 bug */
function makeFetch(routes) {
  const calls = [];
  const f = async (url, opts) => {
    const key = String(url).split('?')[0];
    calls.push({ url: key, opts });
    const r = routes[key];
    if (r === undefined) throw new Error(`测试没给 ${key} 造响应`);
    return typeof r === 'function' ? r(opts) : r;
  };
  f.calls = calls;
  return f;
}

function mkEl() {
  return { innerHTML: '', textContent: '', className: '', title: '', querySelectorAll: () => [] };
}

/** escapeHtml 在真实页面里由 chat.js 提供，这里给一份等价实现（被测文件不自带） */
function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

/** 真代码执行：把 health.js 原样丢进工厂，取出它自己声明的函数 */
function loadHealth(routes) {
  const els = { 'health-results': mkEl(), 'health-badge': mkEl() };
  const document = { getElementById: (id) => els[id] || null };
  const fetch = makeFetch(routes);
  const factory = new Function('document', 'fetch', 'escapeHtml',
    `${HEALTH_JS}\n;return { checkHealth, showHealthBadge, healthVerdict };`);
  const api = factory(document, fetch, escapeHtml);
  return { ...api, els, fetch };
}

/** 真代码执行：proactive-client.js 是 IIFE，结果挂在 window.ProactiveClient 上 */
function loadProactive(routes) {
  const listEl = mkEl();
  const itemsEl = mkEl();
  const els = { 'proactive-list': listEl, 'proactive-items': itemsEl };
  const document = {
    getElementById: (id) => els[id] || null,
    addEventListener() {},
  };
  const toasts = [];
  const fetch = makeFetch(routes);
  const { escapeHtml: utilEscapeHtml, notifyToast } = getUtilExports();
  const win = {
    console, document, fetch,
    Chat: { toast: (msg, kind) => toasts.push({ msg: String(msg), kind }) },
    alert: (m) => toasts.push({ msg: String(m), kind: 'alert' }),
  };
  new Function('window', 'document', 'fetch', 'alert', 'Chat', 'escapeHtml', 'notifyToast', PROACTIVE_JS)
    (win, document, fetch, win.alert, win.Chat, utilEscapeHtml, (msg, opts) => {
      if (opts?.prefer === 'chat' && win.Chat?.toast) return win.Chat.toast(msg, opts.type);
      return notifyToast(msg, opts);
    });
  return { api: win.ProactiveClient, toasts, els, fetch };
}

const settle = () => new Promise((r) => setImmediate(r));

const clsHas = (el, c) => String(el.className || '').split(/\s+/).includes(c);

// 一次健康检查的真实响应（run_all_sync 的 4 项 + summary）
const OK_HEALTH = {
  checks: [
    { name: 'Python 版本', status: 'ok', message: '3.11' },
    { name: '依赖包', status: 'ok', message: '全部就绪' },
    { name: 'Ollama 安装', status: 'ok', message: '已安装' },
    { name: '磁盘空间', status: 'ok', message: '120GB 可用' },
  ],
  summary: { total: 4, ok: 4, warnings: 0, errors: 0, healthy: true, issues: [] },
};
const withSummary = (checks, summary) => ({ checks, summary });

// ============================================================
// 1. B2：徽章判据读的是真实存在的字段
// ============================================================

test('B2 全 ok 的环境显示「✓ 环境正常」（旧代码恒显示「⚠ 有问题」）', async () => {
  const { showHealthBadge, els } = loadHealth({ '/api/health': jsonResp(OK_HEALTH) });
  await showHealthBadge();
  assert.equal(els['health-badge'].textContent, '✓ 环境正常');
  assert.ok(clsHas(els['health-badge'], 'ok'), '应当是 ok 样式');
});

test('B2 徽章不再读 data.status（那个键后端压根没有）', () => {
  const body = HEALTH_JS.slice(
    HEALTH_JS.indexOf('async function showHealthBadge('),
    HEALTH_JS.indexOf('\n}\n', HEALTH_JS.indexOf('async function showHealthBadge(')));
  assert.ok(!/data\.status/.test(body),
    'showHealthBadge 又开始读 data.status 了 —— 那是恒假判据');
  assert.match(body, /healthVerdict\(/, '应当走 healthVerdict 从 summary/checks 推导');
});

test('B2 只有 warning 时不得显示成「环境正常」', async () => {
  const { showHealthBadge, els } = loadHealth({
    '/api/health': jsonResp(withSummary(
      [{ name: 'Ollama 安装', status: 'warning', message: '未检测到 ollama' }],
      { total: 1, ok: 0, warnings: 1, errors: 0, healthy: true, issues: ['Ollama 安装'] },
    )),
  });
  await showHealthBadge();
  assert.notEqual(els['health-badge'].textContent, '✓ 环境正常');
  assert.ok(clsHas(els['health-badge'], 'warn'), 'warning 应当落在 warn 样式');
});

test('B2 有 error 时徽章是 error 样式（不是 warn）', async () => {
  const { showHealthBadge, els } = loadHealth({
    '/api/health': jsonResp(withSummary(
      [{ name: '依赖包', status: 'error', message: '缺 3 个包' }],
      { total: 1, ok: 0, warnings: 0, errors: 1, healthy: false, issues: ['依赖包'] },
    )),
  });
  await showHealthBadge();
  assert.ok(clsHas(els['health-badge'], 'error'), 'error 必须与 warning 区分开');
  assert.match(els['health-badge'].textContent, /1/, '徽章应当说清有 1 项失败');
});

test('B2 summary 缺失（老后端）时从 checks 推导，不当成全绿', async () => {
  const { showHealthBadge, els } = loadHealth({
    '/api/health': jsonResp({ checks: [{ name: '磁盘空间', status: 'error', message: '不足 1GB' }] }),
  });
  await showHealthBadge();
  assert.ok(clsHas(els['health-badge'], 'error'),
    '没有 summary 时应当照样数出 checks 里的 error');
});

test('B2 判不出结论时不得显示「✓ 环境正常」', async () => {
  // 既没有 summary 也没有 checks：不知道，不等于健康
  const { showHealthBadge, els } = loadHealth({ '/api/health': jsonResp({}) });
  await showHealthBadge();
  assert.notEqual(els['health-badge'].textContent, '✓ 环境正常');
  assert.ok(clsHas(els['health-badge'], 'error'), '「不知道」应当显式显示，不能是绿的');
});

// ============================================================
// 2. C8：两处 fetch 都必须查 resp.ok，且失败要透出后端原因
// ============================================================

test('C8 /api/health 返回 500 时徽章显示失败，不是「⚠ 有问题」也不是正常', async () => {
  const { showHealthBadge, els } = loadHealth({
    '/api/health': jsonResp({ detail: 'HealthChecker 抛异常' }, { status: 500 }),
  });
  await showHealthBadge();
  const b = els['health-badge'];
  assert.notEqual(b.textContent, '✓ 环境正常', '500 绝不能显示成环境正常');
  assert.notEqual(b.textContent, '⚠ 有问题', '500 不是「有问题」，是「没查成」');
  assert.ok(clsHas(b, 'error'), '应当是 error 样式');
});

test('C8 失败提示透出后端返回的真实原因', async () => {
  const { showHealthBadge, els } = loadHealth({
    '/api/health': jsonResp({ detail: 'HealthChecker 抛异常' }, { status: 500 }),
  });
  await showHealthBadge();
  assert.match(els['health-badge'].title, /HealthChecker 抛异常/,
    '失败提示必须带上后端给的原因，不能自己编一套文案');
});

test('C8 checkHealth 遇到 500：显示「检查失败」而不是空白', async () => {
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ detail: 'HealthChecker 抛异常' }, { status: 500 }),
  });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  assert.match(html, /检查失败/, '应当显式显示检查失败');
  assert.match(html, /HealthChecker 抛异常/, '应当带上后端给的原因');
  assert.ok(!/正在检查环境/.test(html), '失败后不能停在 loading 态');
});

test('C8 后端 500 时不会用 full-check 的结果把面板洗成正常', async () => {
  // 关键不变量（钉的是**结果**，不是实现手段）：/api/health 挂了的时候，
  // 面板里绝不能出现 /setup/full-check 那份「python 正常」的数据。
  // 挡住它的可以是 resp.ok 检查、也可以是形状闸 —— 本用例不关心是哪个，
  // 只关心用户没被另一个端点的成功洗成「一切正常」。
  // ⚠ 这条曾经**空过**：第一版只断言「没调 /setup/full-check」，
  //   而把 resp.ok 检查和空结果闸**一起**拆掉后，它照样绿 ——
  //   因为 `results.map` 抛 TypeError 先进了 catch，压根没走到回退。
  //   改成断言「面板里不出现 full-check 的内容」之后才有牙。
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ detail: 'boom' }, { status: 500 }),
    '/setup/full-check': jsonResp({ python: { status: 'ok', message: 'FULLCHECK_OK' } }),
  });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  assert.ok(!/FULLCHECK_OK/.test(html),
    `主端点 500，界面却显示了回退端点的检查结果: ${html}`);
  assert.match(html, /检查失败/, '主端点挂掉时必须显式显示检查失败');
});

test('C8 checkHealth 正常时把检查项都渲染出来', async () => {
  const { checkHealth, els } = loadHealth({ '/api/health': jsonResp(OK_HEALTH) });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  for (const name of ['Python 版本', '依赖包', 'Ollama 安装', '磁盘空间']) {
    assert.match(html, new RegExp(name), `少了检查项 ${name}`);
  }
  assert.ok(!/检查失败/.test(html), '正常响应不该显示失败');
});

test('C8 checks 为空时仍可回退到 /setup/full-check（保住原有能力）', async () => {
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ checks: [], summary: { total: 0, ok: 0, warnings: 0, errors: 0, healthy: true, issues: [] } }),
    '/setup/full-check': jsonResp({ python: { status: 'ok', message: '3.11' } }),
  });
  await checkHealth();
  assert.match(els['health-results'].innerHTML, /python/);
  assert.ok(!/检查失败/.test(els['health-results'].innerHTML));
});

test('C8 回退端点自己也失败时，显示失败而不是空白', async () => {
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ checks: [] }),
    '/setup/full-check': jsonResp({ detail: 'full-check 也挂了' }, { status: 500 }),
  });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  assert.match(html, /检查失败/, '两条路都失败时必须显式报错');
  assert.match(html, /full-check 也挂了/, '应当带上后端给的原因');
  assert.notEqual(html.trim(), '', '不能渲染成空白 —— 空白会被读成「一切正常」');
});

test('C8 200 但 checks 字段缺失（契约变了）时报错，不当成「0 项检查」', async () => {
  // 旧代码 `data.checks || []` 会把「契约被改」洗成「0 项」，然后回退洗成正常
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ unexpected: true }),
    '/setup/full-check': jsonResp({ python: { status: 'ok', message: '3.11' } }),
  });
  await checkHealth();
  assert.match(els['health-results'].innerHTML, /检查失败/,
    '响应体不符合契约时应当报失败，而不是回退到别处把故障洗掉');
});

test('C8 两条路都空时显示失败，不渲染成空白', async () => {
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ checks: [] }),
    '/setup/full-check': jsonResp({}),
  });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  assert.match(html, /检查失败/, '一项都没拿到时不能什么都不显示');
  assert.notEqual(html.trim(), '');
});

test('C8 认不出的 status 不再被画成绿对勾', async () => {
  // 旧代码 `r.status || 'ok'`：状态字段缺失/拼错 → ✓
  const { checkHealth, els } = loadHealth({
    '/api/health': jsonResp({ checks: [{ name: '某项检查', message: '没有 status 字段' }] }),
  });
  await checkHealth();
  const html = els['health-results'].innerHTML;
  assert.ok(!/class="health-item ok"/.test(html),
    'status 缺失的项被当成 ok 渲染了 —— 这正是「把故障伪装成健康」');
  assert.match(html, /\?/, '认不出来的状态应当显示 ? 而不是 ✓');
});

// ============================================================
// 3. C5：日报「生成」不许在降级时报成功
// ============================================================

test('C5 后端真 ok 时仍然报成功（别把正常路径也堵了）', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': jsonResp({
      status: 'ok', date: '2026-10-02', items: ['chat: 2 轮'], appended_events: 1,
    }),
    '/api/proactive/daily-report': jsonResp({ status: 'ok', date: '2026-10-02', items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  const okToast = toasts.find((t) => t.kind === 'ok');
  assert.ok(okToast, `应当有一条成功 toast，实际: ${JSON.stringify(toasts)}`);
  assert.match(okToast.msg, /日报已生成/);
});

test('C5 后端降级时不弹「✅ 日报已生成」', async () => {
  const { api, toasts } = loadProactive({
    // 逐字照抄 proactive_api.py:282-288 的降级分支返回体
    '/api/proactive/daily-report/generate': jsonResp({
      status: 'degraded',
      date: '2026-10-02',
      summary: 'search=2, chat=1, feedback=1',
      items: ['search: 用户检索 DPR 相关论文 12 次', 'chat: 对话 8 轮', 'feedback: 👍 × 3'],
      module_status: 'degraded',
      regenerated_at: 1758000000.0,
      appended_events: 0,
    }),
    '/api/proactive/daily-report': jsonResp({ status: 'degraded', items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  assert.ok(!toasts.some((t) => t.msg.includes('✅')),
    `降级时仍弹了成功提示: ${JSON.stringify(toasts.map((t) => t.msg))}`);
  assert.ok(!toasts.some((t) => t.kind === 'ok'),
    '降级时不允许用 ok 级别的提示');
});

test('C5 降级提示说清「没有真正生成」并透出后端给的状态', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': jsonResp({
      status: 'degraded', module_status: 'degraded', appended_events: 0, items: [],
    }),
    '/api/proactive/daily-report': jsonResp({ status: 'degraded', items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  const warn = toasts.find((t) => t.kind === 'warn');
  assert.ok(warn, `应当有一条 warn 提示，实际: ${JSON.stringify(toasts.map((t) => t.msg))}`);
  assert.match(warn.msg, /没有\*\*真正生成\*\*|没有真正生成/, '要说清日报并没有真的生成');
  assert.match(warn.msg, /degraded/, '应当透出后端返回的真实 status');
  assert.match(warn.msg, /不显示活动统计/, '失败不能展示活动数字');
});

test('C5 status 缺失时也不报成功（后端没给可判读的状态）', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': jsonResp({ appended_events: 0, items: [] }),
    '/api/proactive/daily-report': jsonResp({ items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  assert.ok(!toasts.some((t) => t.kind === 'ok'),
    `没有 status 就报成功: ${JSON.stringify(toasts.map((t) => t.msg))}`);
  assert.ok(toasts.some((t) => t.kind === 'warn'),
    '应当有一条「无法确认」的提示，而不是静默当成功');
});

test('C5 只有 module_status=degraded 也算降级', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': jsonResp({
      module_status: 'degraded', appended_events: 0, items: [],
    }),
    '/api/proactive/daily-report': jsonResp({ items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  assert.ok(!toasts.some((t) => t.kind === 'ok'),
    'module_status 标了降级却仍报成功');
});

test('C5 HTTP 500 时透出后端给的原因，且不报成功', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': jsonResp({ detail: 'DailyReportBuilder 未初始化' }, { status: 500 }),
    '/api/proactive/daily-report': jsonResp({ status: 'degraded', items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  assert.ok(!toasts.some((t) => t.msg.includes('✅')), '500 仍弹了成功提示');
  const err = toasts.find((t) => t.kind === 'err');
  assert.ok(err, `应当有错误提示，实际: ${JSON.stringify(toasts.map((t) => t.msg))}`);
  assert.match(err.msg, /DailyReportBuilder 未初始化/, '应当带上后端给的原因');
});

test('C5 网络异常时走 catch 报失败，不把结果置空', async () => {
  const { api, toasts } = loadProactive({
    '/api/proactive/daily-report/generate': () => { throw new Error('connection refused'); },
    '/api/proactive/daily-report': jsonResp({ items: [] }),
  });
  await api.regenerateDaily();
  await settle();
  const err = toasts.find((t) => t.kind === 'err');
  assert.ok(err, '网络异常必须报失败');
  assert.match(err.msg, /connection refused/);
  assert.ok(!toasts.some((t) => t.msg.includes('✅')));
});

// ============================================================
// 4. 前提守卫：前端判据依赖的后端契约
//    （后端哪天改了形状，这里会红，提醒重新评估前端判据）
// ============================================================

/** 取某个装饰器到下一个装饰器之间的函数体 */
function routeBody(src, decorator) {
  const i = src.indexOf(decorator);
  assert.ok(i > 0, `找不到 ${decorator}`);
  return src.slice(i, src.indexOf('\n    @app.', i + 10));
}

test('前提: /api/health 返回体里没有顶层 status 键（所以 data.status 恒假）', () => {
  const body = routeBody(SERVER_PY, '@app.get("/api/health")');
  // ⚠⚠ 2026-10-07 **改写这条判据，原断言钉的是字面量**（我的锅）。
  //
  //   原来：`assert.match(body, /return \{"checks": checks, "summary": checker\.summary\(\)\}/)`
  //   —— 那条 `return` 原本**确实**是这么写的，于是判据钉住了**写法**而不是
  //   **契约**。而我上一笔（把降级状态并进 /api/health）为了正确性把
  //   `checks` 换成了 `checker.checks`：
  //
  //       checker.checks = list(checks) + list(extra)
  //       return {"checks": checker.checks, "summary": checker.summary()}
  //
  //   （不改的话，新加的降级项不会被数进 summary.errors，
  //     界面顶上的结论会与逐条显示互相矛盾 —— 那一步是必须的。）
  //
  //   ⇒ **契约一个字都没变**：顶层仍然只有 `checks` + `summary`，
  //     仍然没有 `status`。变的只是那一行怎么写。
  //   ⇒ 判据红的是「写法变了」，不是「契约变了」——
  //     这正是本仓库反复付过学费的一族：**用字面量钉契约**。
  //     守卫若靠正则匹配实现代码，正常的重构就会把它打红，
  //     而人只会去改判据、改久了就不再有人看它。
  //
  // ⇒ 现在按**契约**判，不按写法判：返回体里必须有 checks 与 summary，
  //   且**不能**有顶层 status。后者才是这条判据真正要守的东西
  //   （前端读 data.status 恒假 ⇒ 徽章永远「有问题」）。
  const 返回行 = body.split('\n').filter(l => /^\s*return \{/.test(l));
  assert.ok(返回行.length > 0, '/api/health 路由里没有 return 语句');
  const 返回体 = 返回行[返回行.length - 1];
  assert.match(返回体, /"checks"/,
    '后端 /api/health 不再返回 checks —— 前端整块渲染都靠它');
  assert.match(返回体, /"summary"/,
    '后端 /api/health 不再返回 summary —— 前端顶部的结论就没了');

  // ⚠⚠⚠ 紧跟着又踩了**同一个洞的第二个版本**（2026-10-07 同一分钟内）。
  //   我先写的断言是 `!/"status"\s*:/.test(body)`，扫**整个函数体**。
  //   而我上一笔加的降级项里正好有一行：
  //       extra = [{"name": "降级档位", "status": "unknown", …}]
  //   ⇒ 判红。**但那不是顶层 status 键** —— 它是某一条 check 自己的 status，
  //      而 check 的 status 是这套健康检查**一直都有**的字段
  //      （前端就是靠它渲染 ✅/⚠️/❌/unknown）。
  //   ⇒ 「函数体里出现 `"status":`」与「返回体顶层有 status 键」是两件事。
  //   扫整个函数体会随**任何一条 check 的正常字段**变化而误报。
  // ⇒ 只判 return 那一行，与上面两条同一个依据、同一份证据。
  assert.ok(!/"status"\s*:/.test(返回体),
    '/api/health 返回体出现顶层 status 键了 —— 前端读 data.status 就不只是恒假，'
    + '契约真的变了，需要重新评估');
});

test('前提: HealthChecker.summary() 提供 errors / warnings / healthy', () => {
  const i = HEALTH_PY.indexOf('    def summary(self)');
  assert.ok(i > 0, '找不到 HealthChecker.summary()');
  const body = HEALTH_PY.slice(i, HEALTH_PY.indexOf('\n    def ', i + 10));
  for (const k of ['errors', 'warnings', 'healthy']) {
    assert.match(body, new RegExp(`"${k}"`), `summary() 不再返回 ${k}`);
  }
});

test('前提: C8 入口已接入真实报告路由', () => {
  assert.match(C8_STUBS, /register_report_routes\(app\)/);
  assert.doesNotMatch(C8_STUBS, /_fallback_daily|add_event/);
});

test('LLM 生成未知时环境徽章不能显示全部正常', async () => {
  const {showHealthBadge,els}=loadHealth({'/api/health':jsonResp({
    checks:[{name:'LLM 服务',status:'unknown',message:'生成未验证'}],
    summary:{total:1,ok:0,warnings:0,errors:0,unknown:1,healthy:false}
  })});
  await showHealthBadge();
  assert.equal(els['health-badge'].textContent,'? 1 项未确认');
  assert.ok(!clsHas(els['health-badge'],'ok'));
});
