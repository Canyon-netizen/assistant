/**
 * app/frontend/tests/model_manager_save_verified.test.mjs
 *
 * 守卫：模型管理器（`js/model-manager.js`）的「用它对话 / 取消 / 续传」
 *       **必须确认后端真的做了**，才允许报成功。
 *
 * 背景（2026-10-02 源码复现 + 后端源码复核）
 * -----------------------------------------
 * 三个按钮原来都是 `await fetch(...)` 之后**无条件**弹成功：
 *
 *     // 用它对话
 *     // BUGFIX: 不要硬编码 provider，让后端按实际值决定   ← 注释
 *     body: JSON.stringify({ provider: 'openai', ... }),   ← 紧挨着的下一行
 *     showToast(`已切换到 ${t.model}`, { type: 'success' });
 *
 *     // 取消
 *     await fetch(`/api/llm/pulls/${t.id}/cancel`, { method: 'POST' });
 *     showToast('已取消下载', { type: 'info' });
 *
 *     // 续传
 *     await fetch(`/api/llm/pulls/${t.id}/resume`, { method: 'POST' });
 *     showToast('已重新开始（自动续传已下载部分）', { type: 'info' });
 *
 * 三处都是「假成功」，且**失败信号恰恰在响应体里**：
 *
 * ## 1. 注释与代码自相矛盾的硬编码 provider
 * 模型管理器下的全是 ollama 模型（installer.py 的拉取/删除/测速都走 ollama），
 * 写成 `provider:'openai'` 之后 `build_llm_client` 选错通道，
 * 后续 `/api/llm/status` 必然报「无可用通道」——用户点完「用它对话」
 * 看到绿色 toast，聊天必失败。
 *
 * ## 2. 端点全部「永远 200」，失败只体现在响应体
 * - `POST /settings`  → 失败信号是 `applied`（实际写入的键数，0 ⇒ 一个键都没写进去）
 * - `POST /api/llm/pulls/{id}/cancel` → 失败信号是 `{"status":"error","error":...}`
 * - `POST /api/llm/pulls/{id}/resume` → 同上
 *
 * ⇒ **只查 `resp.ok` 抓不到任何失败**（这三个端点失败时 HTTP 都是 200）。
 *    `applied` 缺失/非数字时要收敛成 null 继续走；写成 `data.applied === 0`
 *    会把 `undefined` 当成 0，把没回该字段的老后端误报成失败。
 *
 * ## 3. 取消失败是可以复现的，不是理论问题
 * `cancel_pull` 在没有在跑的任务时返回 `{"status":"error",
 * "error":"任务已结束，无法取消"}`（`app/backend/installer.py:322-338`），
 * 而任务卡是 2 秒轮询的 —— **并发点两次就现形**：第二次弹「已取消」，
 * 却什么都没取消。
 *
 * ## 4. 失败时不能关面板
 * 「用它对话」成功后要关设置面板。失败时关掉 = 把用户刚选好的模型一起冲掉。
 *
 * 本仓库没有 jsdom 依赖（`app/frontend/tests/` 下 21 个 .mjs 全是纯
 * `node:test`），所以这里用 `node:vm` + 一个最小 DOM shim 真正**执行**
 * model-manager.js 的按钮回调，而不是只做源码正则断言 ——
 * 改坏一行要能让用例真的变红。
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const MM_JS = readFileSync(join(FRONT, 'js/model-manager.js'), 'utf8');
const INSTALLER_PY = readFileSync(join(ROOT, 'app/backend/installer.py'), 'utf8');
const SERVER_PY = readFileSync(join(ROOT, 'app/backend/server.py'), 'utf8');

// ── 最小 DOM shim ────────────────────────────────────────────────
//
// 只覆盖 mmBuildTaskCard 用到的那几个 API；不需要真解析 innerHTML，
// querySelector 按选择器返回预先造好的元素即可。

function makeEl(tag = 'div') {
  const el = {
    tagName: tag,
    className: '',
    textContent: '',
    title: '',
    _html: '',
    dataset: {},
    style: {},
    scrollTop: 0,
    scrollHeight: 0,
    children: [],
    handlers: {},
    _q: {},
  };
  el.classList = {
    _set: new Set(),
    add: (c) => el.classList._set.add(c),
    remove: (c) => el.classList._set.delete(c),
    contains: (c) => el.classList._set.has(c),
    toggle: (c) => (el.classList._set.has(c)
      ? el.classList._set.delete(c)
      : el.classList._set.add(c)),
  };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.addEventListener = (type, fn) => { (el.handlers[type] ||= []).push(fn); };
  el.querySelector = (sel) => (el._q[sel] ||= makeEl());
  el.click = async () => {
    for (const fn of el.handlers.click || []) await fn({ target: el });
  };
  Object.defineProperty(el, 'innerHTML', {
    get: () => el._html,
    set: (v) => {
      el._html = String(v);
      el.children = [];           // 重写 innerHTML 会清空已挂的子节点
    },
  });
  return el;
}

/**
 * 载入 model-manager.js 并返回它暴露出来的顶层符号。
 *
 * @param {object} opts
 * @param {(url:string, init:object)=>object} opts.fetchImpl 假的 fetch
 * @param {string} [opts.llmProvider] 注入 settings.js 的模块级 `let _llmProvider`；
 *        传 undefined 表示「settings.js 压根没加载」这个降级场景
 * @param {boolean} [opts.defineProvider=true] 是否把 _llmProvider 放进全局
 */
function loadMM({ fetchImpl, llmProvider = 'ollama', defineProvider = true } = {}) {
  const toasts = [];
  const settingsModal = makeEl('div');
  const mmEls = {};   // mm-* 节点的懒造表
  settingsModal.classList.add('open', 'show');
  let closeSettingsCalls = 0;
  const requests = [];

  const ctx = {
    console: { warn() {}, error() {} },
    setTimeout, clearTimeout,
    showToast: (msg, o) => { toasts.push({ msg, type: (o || {}).type }); },
    closeSettings: () => { closeSettingsCalls++; },
    _mmEsc: (s) => String(s),
    _mmSize: () => '0 B',
    fetch: async (url, init) => {
      requests.push({ url, init });
      return fetchImpl(url, init);
    },
    document: {
      readyState: 'loading',            // 避免 mmInit() 在装载期就跑
      addEventListener() {},
      createElement: (tag) => makeEl(tag),
      getElementById: (id) => {
        if (id === 'settings-modal') return settingsModal;
        // ollama 状态那四个节点（2026-10-03 加的「探测失败」判据要用）
        if (id.startsWith('mm-')) return (mmEls[id] ||= makeEl());
        return null;
      },
    },
  };
  if (defineProvider) ctx._llmProvider = llmProvider;

  vm.createContext(ctx);
  vm.runInContext(MM_JS, ctx, { filename: 'js/model-manager.js' });
  return { ctx, toasts, settingsModal, mmEls, requests, closeSettingsCalls: () => closeSettingsCalls };
}

/** 造一个 fetch 替身：按 url 关键字返回 {ok, status, body} */
function fakeFetch(routes) {
  return async (url) => {
    for (const [needle, r] of Object.entries(routes)) {
      if (String(url).includes(needle)) {
        return {
          ok: r.ok !== undefined ? r.ok : true,
          status: r.status !== undefined ? r.status : 200,
          json: async () => { if (r.invalidJson) throw new SyntaxError('bad json'); return r.body; },
        };
      }
    }
    // 日志轮询之类的旁路请求
    return { ok: true, status: 200, json: async () => ({ task: { log: [] } }) };
  };
}

/** 渲染一张任务卡，foot 里是那三个操作按钮 */
async function footOf(mm, task) {
  const cardEl = await mm.ctx.mmBuildTaskCard(task);
  return cardEl._q['.mm-task-foot'];
}

/** 在 foot 里按按钮文案取按钮 */
function btn(foot, text) {
  const b = foot.children.find((x) => x.textContent === text);
  assert.ok(b, `foot 上没有「${text}」按钮：${foot.children.map((c) => c.textContent).join('/')}`);
  return b;
}

// ── 1. 用它对话：provider 不能硬编码 ───────────────────────────────

test('用它对话：payload 的 provider 跟着设置面板走，不硬编码 openai', async () => {
  for (const provider of ['ollama', 'openai', 'anthropic']) {
    const mm = loadMM({ llmProvider: provider, fetchImpl: fakeFetch({ '/settings': { body: { applied: 2 } } }) });
    const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
    await btn(foot, '用它对话').click();

    const post = mm.requests.find((r) => r.url === '/settings');
    const body = JSON.parse(post.init.body);
    assert.equal(body.provider, provider,
      `选中的 provider 是 ${provider}，payload 却写成了 ${body.provider}`);
  }
});

test('用它对话：不再出现 provider: "openai" 硬编码', () => {
  // 剥掉注释再断言：注释里**提到** provider:"openai" 是正当的
  //（那正是这条 bug 的由来），只有代码里真写死才算数
  const code = MM_JS
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^\s*\/\/.*$/gm, '');
  assert.ok(!/provider:\s*['"]openai['"]/.test(code),
    'model-manager.js 的代码里仍有硬编码的 provider:"openai"');
  assert.match(code, /\{\s*provider\s*,|provider:\s*provider/,
    'payload 的 provider 没接上动态取值');
  // 原来注释说「不要硬编码」而下一行就硬编码了，这条矛盾一并钉住
  assert.ok(MM_JS.indexOf('不要硬编码') < 0,
    '旧的「BUGFIX: 不要硬编码 provider」注释还在（代码已不硬编码，注释该删）');
});

test('settings.js 没加载时降级成 ollama 而不是 ReferenceError', async () => {
  const mm = loadMM({ defineProvider: false, fetchImpl: fakeFetch({ '/settings': { body: { applied: 1 } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();
  const body = JSON.parse(mm.requests.find((r) => r.url === '/settings').init.body);
  assert.equal(body.provider, 'ollama');
});

// ── 2. 用它对话：applied 判据 ────────────────────────────────────

test('用它对话：applied=0 时报失败（后端一个键都没写进去）', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { body: { settings: {}, applied: 0 } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();

  assert.ok(!mm.toasts.some((t) => t.type === 'success'),
    `applied=0 却弹了成功：${JSON.stringify(mm.toasts)}`);
  const err = mm.toasts.find((t) => t.type === 'error');
  assert.ok(err, '没有弹失败提示');
  assert.match(err.msg, /applied=0|没有生效/,
    '失败提示没说明配置实际未生效：' + err.msg);
});

test('用它对话：HTTP 非 2xx 时报失败', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { ok: false, status: 500, body: { detail: 'boom' } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();
  assert.ok(!mm.toasts.some((t) => t.type === 'success'), 'HTTP 500 却弹了成功');
});

test('用它对话：applied 缺失不当成 0（老后端不能被误报成失败）', async () => {
  for (const body of [{ settings: { llm_model: 'qwen3:8b' } }, { applied: null }, { applied: '2' }]) {
    const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { body } }) });
    const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
    await btn(foot, '用它对话').click();
    const ok = mm.toasts.find((t) => t.type === 'success');
    assert.ok(ok, `applied=${JSON.stringify(body.applied)} 被误报成失败：${JSON.stringify(mm.toasts)}`);
    // 拿不到的数字不许出现在文案里
    assert.ok(!/\d+\s*项/.test(ok.msg), 'applied 不可知却报出了写入项数：' + ok.msg);
  }
});

test('用它对话：applied>0 才报成功，成功提示带上真实写入项数', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { body: { applied: 2 } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();
  const ok = mm.toasts.find((t) => t.type === 'success');
  assert.ok(ok, '没有成功提示');
  assert.match(ok.msg, /qwen3:8b/);
  assert.match(ok.msg, /2\s*项/, '成功提示没带上实际写入项数：' + ok.msg);
});

// ── 3. 失败时不关面板 ────────────────────────────────────────────

test('用它对话失败时不关设置面板（用户的输入不能被冲掉）', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { body: { applied: 0 } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();

  assert.equal(mm.closeSettingsCalls(), 0, '失败时仍然调了 closeSettings');
  assert.ok(mm.settingsModal.classList.contains('open'),
    '失败时仍然把设置面板关掉了');
});

test('用它对话成功时才关面板', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/settings': { body: { applied: 2 } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'success' });
  await btn(foot, '用它对话').click();
  assert.equal(mm.closeSettingsCalls(), 1, '成功后没有关面板');
  assert.ok(!mm.settingsModal.classList.contains('open'), '成功后 modal 的 open 类还在');
});

// ── 4. 取消：不能无条件报成功 ────────────────────────────────────

test('取消：后端返回 status:error 时报失败并透出后端的真实原因', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({
    '/cancel': { body: { status: 'error', error: '任务已结束，无法取消' } },
  }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'running' });
  await btn(foot, '取消').click();

  assert.ok(!mm.toasts.some((t) => /已取消下载/.test(t.msg)),
    `后端拒绝了却弹了「已取消下载」：${JSON.stringify(mm.toasts)}`);
  const err = mm.toasts.find((t) => t.type === 'error');
  assert.ok(err, '没有弹失败提示');
  assert.match(err.msg, /任务已结束，无法取消/,
    '失败提示没有透出后端的真实原因：' + err.msg);
});

test('取消：status:ok 时才报「已取消下载」', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/cancel': { body: { status: 'ok' } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'running' });
  await btn(foot, '取消').click();
  assert.ok(mm.toasts.some((t) => t.msg === '已取消下载'),
    '成功时反而不报「已取消下载」：' + JSON.stringify(mm.toasts));
});

test('取消：HTTP 非 2xx 时报失败', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/cancel': { ok: false, status: 502, body: {} } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'running' });
  await btn(foot, '取消').click();
  assert.ok(!mm.toasts.some((t) => /已取消下载/.test(t.msg)), 'HTTP 502 却弹了「已取消下载」');
});

// ── 5. 续传：不能无条件报成功 ────────────────────────────────────

test('续传：后端返回 status:error 时报失败并透出后端的真实原因', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({
    '/resume': { body: { status: 'error', error: '任务不存在' } },
  }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'error' });
  await btn(foot, '续传').click();

  assert.ok(!mm.toasts.some((t) => /自动续传/.test(t.msg)),
    `后端拒绝了却弹了「已重新开始」：${JSON.stringify(mm.toasts)}`);
  const err = mm.toasts.find((t) => t.type === 'error');
  assert.ok(err, '没有弹失败提示');
  assert.match(err.msg, /任务不存在/, '失败提示没有透出后端的真实原因：' + err.msg);
});

test('续传：status:ok 时才报「已重新开始」', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/resume': { body: { status: 'ok', task: { id: 't2' } } } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'cancelled' });
  await btn(foot, '续传').click();
  assert.ok(mm.toasts.some((t) => /自动续传/.test(t.msg)),
    '成功时反而不报「已重新开始」：' + JSON.stringify(mm.toasts));
});

test('续传：响应体不是 JSON 时报失败（不拿 HTTP 200 当成功）', async () => {
  const mm = loadMM({ fetchImpl: fakeFetch({ '/resume': { invalidJson: true, body: null } }) });
  const foot = await footOf(mm, { id: 't1', model: 'qwen3:8b', status: 'error' });
  await btn(foot, '续传').click();
  assert.ok(!mm.toasts.some((t) => /自动续传/.test(t.msg)),
    '响应体解析失败却弹了成功：' + JSON.stringify(mm.toasts));
  const err = mm.toasts.find((t) => t.type === 'error');
  assert.ok(err && !/HTTP 200/.test(err.msg),
    '失败原因里不该出现读到的 HTTP 200：' + (err && err.msg));
});

// ── 6. 跨端点：前端判据依赖的后端契约 ─────────────────────────────
//
// 前提段。如果后端哪天真的改成会返回 4xx/5xx，下面「失败信号只在响应体里」
// 这句话就不成立了 —— 守卫要在这里说一声，而不是让人以为多了一道保险。

test('后端 /settings 确实返回 applied', () => {
  assert.match(SERVER_PY, /"applied": applied/,
    '后端 /settings 的返回形状变了 —— 前端判据要重新评估');
});

test('后端 cancel_pull 失败时返回 status:error（所以只看 resp.ok 抓不到）', () => {
  const i = INSTALLER_PY.indexOf('async def cancel_pull(');
  assert.ok(i > 0, '找不到 cancel_pull');
  const body = INSTALLER_PY.slice(i, INSTALLER_PY.indexOf('\n    @app.', i + 10));
  assert.match(body, /"status": "ok" if ok else "error"/,
    'cancel_pull 不再用 status 表达成败 —— 前端那条 status 判据要重写');
  assert.ok(!/HTTPException|raise /.test(body),
    'cancel_pull 里出现了 raise/HTTPException，'
    + '它现在会返回 4xx/5xx，前端「只查 resp.ok 抓不到失败」这句话需要重写');
});

test('后端 resume_pull 失败时返回 status:error', () => {
  const i = INSTALLER_PY.indexOf('async def resume_pull(');
  assert.ok(i > 0, '找不到 resume_pull');
  const body = INSTALLER_PY.slice(i, INSTALLER_PY.indexOf('\n    @app.', i + 10));
  assert.match(body, /\{"status": "error"/,
    'resume_pull 不再用 status 表达成败 —— 前端那条 status 判据要重写');
  assert.ok(!/HTTPException|raise /.test(body),
    'resume_pull 里出现了 raise/HTTPException，前端判据要重写');
});

test('model-manager.js 不再自己编一套失败文案（用后端的 error/message）', () => {
  // 「后端没认任何一项设置」是前端契约层才有的信息，允许自己写；
  // 但「任务不存在 / 任务已结束」必须来自后端响应体，不能自己编。
  assert.ok(!/取消失败：[^'"\n]*任务/.test(MM_JS),
    '取消的失败原因被前端写死了，没读后端的 error/message');
  assert.ok(!/续传失败：[^'"\n]*任务/.test(MM_JS),
    '续传的失败原因被前端写死了，没读后端的 error/message');
  assert.match(MM_JS, /data\.error \|\| data\.message/,
    '没有从响应体取后端的真实原因');
});

// ══════════════════════════════════════════════════════════════
// 探测**失败**不许被渲染成「已安装但未运行」（2026-10-03）
// ══════════════════════════════════════════════════════════════
//
// `app/installer/ollama.py::check_status()` 的 `installed=True, running=False`
// 有**两种**成因，字段上分不开，只能靠 `error`：
//     · daemon 真的没起           → 处方是 `ollama serve`（对的）
//     · `--version` 超时/二进制坏 → 处方完全不是重启（照做只会越错越乱）
//
// 后端早就把 `error` 传出来了（`installer.py:293`），
// 而 `model-manager.js` 原来**从不读它**，一律显示「已安装但未运行」。

/** 跑一次状态渲染，返回面板上真正显示的三行。 */
async function renderOllama(st) {
  const { ctx, mmEls } = loadMM({
    fetchImpl: async (url) => (String(url).includes('/api/llm/ollama/status')
      ? { ok: true, status: 200, json: async () => st }
      : { ok: true, status: 200, json: async () => ({}) }),
  });
  await ctx.mmLoadStatus();
  return {
    dot: mmEls['mm-status-dot']?.className || '',
    title: mmEls['mm-status-title']?.textContent || '',
    sub: mmEls['mm-status-sub']?.textContent || '',
    // ⚠ 2026-10-04 加：指引本身也要能验。
    //   原来这个函数只返回三行，于是「后端下发了 install_hint 但前端
    //   根本不显示它」这件事**没有任何判据看得见** ——
    //   而那正是本笔要治的（前端硬编码了另一份指引）。
    hintHtml: mmEls['mm-install-hint']?.innerHTML || '',
    // ⚠ 桩的 `textContent` 与 `innerHTML` 是**两个独立存储**
    //   （见 `_load_papers_dom.mjs` 的 defineProperty：赋 innerHTML
    //   不会同步 textContent）⇒ 这里**不能**用 textContent 断言。
    //   剥标签即可，判据关心的是「这段文字在不在里面」。
    hintText: (mmEls['mm-install-hint']?.innerHTML || '')
      .replace(/<[^>]*>/g, ''),
    hintShown: mmEls['mm-install-hint']?.style?.display !== 'none',
  };
}

test('探测失败：必须说「探测失败」并给出后端的真实理由', async () => {
  const r = await renderOllama({
    installed: true, running: false, version: null, models: [],
    error: 'ollama --version 失败: Command timed out after 10s',
  });
  assert.match(r.title, /探测失败/, r.title);
  assert.match(r.sub, /timed out/, '后端给的理由要原样带出来：' + r.sub);
  assert.doesNotMatch(r.title, /未运行/, '把「探不了」说成「没跑」：' + r.title);
  assert.doesNotMatch(r.sub, /ollama serve/, '处方会跟着错：' + r.sub);
  assert.match(r.dot, /error/, '探测失败不该是 warn：' + r.dot);
});

test('真·未运行：仍要给 ollama serve 的处方（别把好分支一起治没）', async () => {
  const r = await renderOllama({
    installed: true, running: false, version: null, models: [], error: null,
  });
  assert.match(r.title, /已安装但未运行/, r.title);
  assert.match(r.sub, /ollama serve/, r.sub);
  assert.match(r.dot, /warn/, r.dot);
});

test('运行中：不得被「探测失败」分支抢走', async () => {
  const r = await renderOllama({
    installed: true, running: true, version: '0.5.1', models: ['qwen3'], error: null,
  });
  assert.match(r.title, /运行中/, r.title);
  assert.match(r.sub, /已装 1 个模型/, r.sub);
});

test('未安装：给出安装指引，不许说成「探测失败」', async () => {
  const r = await renderOllama({
    installed: false, running: false, version: null, models: [], error: null,
    install_hint: '去官网下载',
  });
  assert.match(r.title, /未检测到/, r.title);
  assert.doesNotMatch(r.title, /探测失败/, r.title);
  // ⚠ 2026-10-04 加：后端下发了 `install_hint` 就得**显示它**。
  // 原来 `model-manager.js:105` 是整块前端硬编码、从不读这个字段 ——
  // 后果不只是「文案不同步」，是**后端改得再好这个界面也不显示**。
  assert.ok(r.hintShown, '指引区没显示：' + r.title);
  assert.match(r.hintText, /去官网下载/,
    '没显示后端下发的 install_hint（前端另写了一份）：' + r.hintHtml);
});

test('★ 后端 hint 里的换行必须被保留（否则三条装法挤成一坨）', async () => {
  // `app/installer/ollama.py::_install_hint()` 的 macOS 那段是
  // 「三种装法，每条一行」的多行纯文本。HTML 会把 `\n` 折叠成空格，
  // 所以组件里必须有 `white-space: pre-line`（本笔新加的
  // `.mm-hint-pre`）—— 否则用户分不清有几种装法。
  const r = await renderOllama({
    installed: false, running: false, version: null, models: [], error: null,
    install_hint: '三种装法任选一种：\n  1) .pkg 双击安装；\n  2) brew install ollama；\n  3) zip 解压拖进应用程序',
  });
  assert.match(r.hintText, /1\)/, r.hintText);
  assert.match(r.hintText, /2\)/, r.hintText);
  assert.match(r.hintText, /3\)/, r.hintText);
  assert.match(r.hintHtml, /mm-hint-pre/,
    '没加 pre-line 包裹 ⇒ 真实换行会被 HTML 折叠，三条装法挤成一行：'
    + r.hintHtml);
  // ⚠ 2026-10-04 补。变异台 C2 抓到的洞：只断 `mm-hint-pre` 这个 class
  //   **不够** —— 删掉组件里的 `white-space: pre-line` 而留着 class，
  //   class 断言照样绿，而换行仍然被 HTML 折叠。
  //   ⇒ 必须再断「那条 CSS 真的在组件文件里」。
  //   （我在写那条变异时就把这个疑点写进了注释，跑完发现**成立**。）
  const html = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), '..', 'components',
      'model-manager.html'), 'utf8');
  assert.ok(/\.mm-hint-pre\s*\{[^}]*white-space\s*:\s*pre-line/.test(html),
    '组件里没有 .mm-hint-pre { white-space: pre-line } ⇒ 换行会被折叠，'
    + '后端那条多行指引在界面上会挤成一坨');
});

test('后端 hint 必须被转义（它是纯文本，不能直接进 innerHTML）', async () => {
  const r = await renderOllama({
    installed: false, running: false, version: null, models: [], error: null,
    install_hint: '<img src=x onerror=alert(1)>',
  });
  assert.ok(!r.hintHtml.includes('<img src=x'),
    '后端字符串没转义就进了 innerHTML = XSS 面：' + r.hintHtml);
  assert.match(r.hintHtml, /&lt;img/, r.hintHtml);
  assert.doesNotMatch(r.hintHtml, /&amp;lt;/, '转义了两次：' + r.hintHtml);
});

test('后端没给 hint ⇒ 退回前端兜底文案，不许渲染成空白', async () => {
  // 老后端 / 降级响应没有这个字段时，界面不能什么都不显示 ——
  // 那是把「拿不到指引」渲染成「不需要指引」。
  const r = await renderOllama({
    installed: false, running: false, version: null, models: [], error: null,
  });
  assert.ok(r.hintShown, '兜底文案也没显示：' + r.title);
  assert.match(r.hintHtml, /ollama\.com\/download/,
    '既没有后端 hint 也没有前端兜底：' + r.hintHtml);
});
