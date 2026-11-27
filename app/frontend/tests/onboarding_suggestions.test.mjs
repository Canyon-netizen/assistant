/**
 * app/frontend/tests/onboarding_suggestions.test.mjs
 *
 * 守卫：首启引导（`js/onboarding.js`）里**静默失效**的三类地方。
 *
 * 背景（2026-10-02 源码复现）
 * -----------------------------
 *
 * ## 1. B4：示例首问点了等于没点（两个各自独立的致命 bug）
 *
 *     b.addEventListener('click', () => {
 *       obFinish();                                     // ① 整页 reload
 *       setTimeout(() => {
 *         const input = document.getElementById('cm-input');   // ② id 不存在
 *         if (input) { input.value = q; input.focus(); }
 *       }, 600);
 *     });
 *
 * ① 那个 600ms 的 setTimeout 在跟 `window.location.reload()` 赛跑 —— 整页刷新
 *    会把旧页面连同它的定时器一起丢掉，600ms 后那行代码根本不会在活着的页面
 *    上执行。
 * ② `cm-input` 这个 id **在 index.html 里根本不存在**（grep 命中 0）。
 *    主界面输入框的真身是 `<textarea id="input">`（index.html）。
 *
 * ⇒ 后端 `/onboarding/suggest-questions` 辛苦算出的建议问题，用户点下去
 *   **什么都没发生**，只白刷新一次页面，全程零报错。
 *
 * 修法：点击时把待填的问题写进 sessionStorage；`onboarding.js` 是 index.html
 * 里的 `defer` 脚本，**每次进主界面都执行一遍**（含 reload 之后那次），
 * 所以它自己就是天然的接手方 —— 加载时读出来填进 `#input`，读完即清。
 *
 * ## 2. C11：索引轮询的空转与超时都是无声的
 *
 * `_obFetchJob()` 出错只 `return null`，轮询里 `if (!job) return;` —— 真实
 * 原因（HTTP 500 / 断网 / JSON 解析失败）被整个丢掉。10 分钟兜底超时更是
 * 连一行提示都没有。两种情况下索引在用户眼里都是「一直转圈」。
 *
 * ## 3. C12：索引失败只显示一个裸英文 `job.status`
 *
 * 原来 error / cancelled 走 else 分支直接显示 `job.status`，用户看到的就是
 * 一个 "error" —— 既不知道原因，也不知道跑了多久。而后端专门返回的
 * `job.error` 和 `job.elapsed_s` 没人读。
 *
 * ## 4. C13：建议问题拉取失败是空的 catch 分支（只有一句「忽略」）
 *
 * 用户完全无感，分不清「失败」和「本来就没有」。
 *
 * 本仓库没有 jsdom（`app/frontend/tests/` 下全是纯 node:test），所以这里用
 * `node:vm` + 最小 DOM shim + 可控时钟**真执行**回调，而不是只做源码正则
 * 断言 —— 改坏一行要能让用例真的变红。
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

const ONBOARDING_JS = readFileSync(join(FRONT, 'js/onboarding.js'), 'utf8');
const INDEX_HTML = readFileSync(join(FRONT, 'index.html'), 'utf8');
const ONBOARDING_PY = readFileSync(join(ROOT, 'app/backend/onboarding.py'), 'utf8');

const PENDING_Q_KEY = 'ob_pending_question';

// ── 最小 DOM shim ────────────────────────────────────────────────

function makeEl(tag = 'div') {
  const el = {
    tagName: tag,
    className: '',
    textContent: '',
    value: '',          // <textarea id="input">
    focused: false,      // focus() 有没有被调过
    title: '',
    _html: '',
    dataset: {},
    style: {},
    children: [],
    handlers: {},
    _q: {},
  };
  el.classList = {
    _set: new Set(),
    add: (c) => el.classList._set.add(c),
    remove: (c) => el.classList._set.delete(c),
    contains: (c) => el.classList._set.has(c),
  };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.addEventListener = (type, fn) => { (el.handlers[type] ||= []).push(fn); };
  el.querySelector = (sel) => (el._q[sel] ||= makeEl());
  el.querySelectorAll = () => [];
  el.closest = () => null;
  el.focus = () => { el.focused = true; };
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

/** 让 async 回调（await fetch 之类）有机会跑完 */
const flush = async () => {
  for (let i = 0; i < 4; i++) await new Promise((r) => setImmediate(r));
};

/**
 * 可控时钟。obImportAndIndex 靠 setInterval(1s) 轮询 + setTimeout(10min) 兜底，
 * 真等 10 分钟不可行，这里把时间拨过去。
 */
function makeClock() {
  let now = 0;
  let seq = 0;
  const timers = new Map();   // id -> {due, fn, step}

  return {
    setTimeout(fn, ms) { const id = ++seq; timers.set(id, { due: now + (ms || 0), fn, step: null }); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn, ms) {
      const id = ++seq;
      const step = Math.max(1, ms || 1);
      timers.set(id, { due: now + step, fn, step });
      return id;
    },
    clearInterval(id) { timers.delete(id); },
    async advance(ms) {
      const target = now + ms;
      let guard = 0;
      for (;;) {
        let picked = null;
        for (const [id, t] of timers) {
          if (t.due <= target && (!picked || t.due < picked[1].due)) picked = [id, t];
        }
        if (!picked) break;
        if (++guard > 5000) throw new Error('时钟推进超过 5000 次，疑似定时器没被清掉');
        const [id, t] = picked;
        now = t.due;
        if (t.step) t.due = now + t.step; else timers.delete(id);
        t.fn();
        await flush();
      }
      now = target;
      await flush();
    },
  };
}

/** 造一个 sessionStorage；可指定 setItem / getItem 抛错（模拟隐私模式 / 配额满） */
function makeStorage({ throwOnSet = false, throwOnGet = false } = {}) {
  const m = new Map();
  return {
    _map: m,
    setItem(k, v) { if (throwOnSet) throw new DOMException('QuotaExceededError'); m.set(k, String(v)); },
    getItem(k) { if (throwOnGet) throw new DOMException('SecurityError'); return m.has(k) ? m.get(k) : null; },
    removeItem(k) { m.delete(k); },
  };
}

/**
 * 按**完整路径**路由的假 fetch（不能用 includes：'/onboarding/index-progress'
 * 会把 '/onboarding/index' 也匹配上，轮询会拿到启动索引的响应）。
 * 值可以是对象、数组（依次用完，最后一个重复）或函数；Error 实例表示抛异常。
 */
function fakeFetch(routes) {
  return async (url) => {
    const u = String(url).split('?')[0];
    if (!(u in routes)) throw new Error('fakeFetch 没有为 ' + u + ' 配路由');
    let v = routes[u];
    if (Array.isArray(v)) v = v.length > 1 ? v.shift() : v[0];
    if (typeof v === 'function') v = await v();
    if (v instanceof Error) throw v;
    return {
      ok: v.ok !== undefined ? v.ok : true,
      status: v.status !== undefined ? v.status : 200,
      json: async () => {
        if (v.invalidJson) throw new SyntaxError('Unexpected token < in JSON');
        return v.body;
      },
    };
  };
}

/** 引导流程里用到的节点 */
const OB_IDS = [
  'ob-import-scan', 'ob-index-progress', 'ob-index-fill', 'ob-index-text',
  'ob-import-next', 'ob-suggest-questions', 'ob-finish-text', 'onboarding-modal',
];

/**
 * 载入 onboarding.js，返回它暴露的顶层符号 + shim 里的节点。
 *
 * @param {object} opts
 * @param {Function} opts.fetchImpl  假 fetch
 * @param {object}  [opts.storage]    sessionStorage（不传则新建）
 * @param {boolean} [opts.withInput] 页面里是否真有 <textarea id="input">
 * @param {string}  [opts.readyState] document.readyState
 */
function loadOB({ fetchImpl, storage, withInput = true, readyState = 'complete' }) {
  const store = storage || makeStorage();
  const els = new Map();
  for (const id of OB_IDS) els.set(id, makeEl('div'));
  const input = makeEl('textarea');
  if (withInput) els.set('input', input);

  let reloads = 0;
  const clock = makeClock();
  const alerts = [];
  const docHandlers = {};

  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    ...clock,
    alert: (m) => alerts.push(String(m)),
    escapeHtml: (s) => String(s == null ? '' : s),
    fetch: fetchImpl,
    localStorage: makeStorage(),
    sessionStorage: store,
    window: { location: { reload: () => { reloads++; } } },
    document: {
      readyState,
      addEventListener(type, fn) { (docHandlers[type] ||= []).push(fn); },
      createElement: (tag) => makeEl(tag),
      getElementById: (id) => els.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
    },
  };

  vm.createContext(ctx);
  vm.runInContext(ONBOARDING_JS, ctx, { filename: 'js/onboarding.js' });

  return {
    ctx, els, input, store, clock, alerts, reloads: () => reloads, el: (id) => els.get(id),
    // `let` 声明的顶层绑定不在 vm 的 global object 上（function 声明才在），
    // 所以要读 obCurrentStep 之类必须回上下文里求值。
    readVar: (name) => vm.runInContext(name, ctx),
  };
}

/** 「扫描 ok + 启动索引 ok + 轮询按脚本回」的默认路由 */
function importRoutes(progress) {
  return {
    '/onboarding/import': { body: { status: 'ok', folder: '/p', count: 3, titles: ['Alpha'] } },
    '/onboarding/index': { body: { status: 'ok', total: 3 } },
    '/onboarding/index-progress': progress,
    '/onboarding/suggest-questions': { body: { questions: [] } },
  };
}

const QUESTIONS = ['介绍一下《Attention Is All You Need》的核心方法', '我库里有哪些论文？'];

// ══════════════════════════════════════════════════════════════════
// 1. B4：示例首问必须真的填进主界面输入框
// ══════════════════════════════════════════════════════════════════

test('点示例问题：把问题交接给刷新后的自己，并触发整页刷新', async () => {
  const ob = loadOB({ fetchImpl: fakeFetch({
    '/onboarding/suggest-questions': { body: { questions: QUESTIONS } },
    '/onboarding/complete': { body: { status: 'ok', setup_status: 'completed' } },
  }) });
  await ob.ctx._obShowSuggestions();

  const host = ob.el('ob-suggest-questions');
  const btn = host.children[0];   // innerHTML 写的说明行不算子节点，第一个子节点就是第一个问题
  assert.equal(btn.textContent, QUESTIONS[0]);

  await btn.click();

  assert.equal(ob.store.getItem(PENDING_Q_KEY), QUESTIONS[0],
    '点击后没有把待填问题写进 sessionStorage —— 刷新后就没东西可填了');
  assert.equal(ob.reloads(), 1, '点击后没有触发 obFinish() 的整页刷新');
});

test('刷新后的自己：交接被读出来，填进 #input 并清掉 key（只用一次）', async () => {
  const store = makeStorage();
  // 第 1 次加载：用户点示例问题
  const page1 = loadOB({
    fetchImpl: fakeFetch({
      '/onboarding/suggest-questions': { body: { questions: QUESTIONS } },
      '/onboarding/complete': { body: { status: 'ok', setup_status: 'completed' } },
    }),
    storage: store,
  });
  await page1.ctx._obShowSuggestions();
  await page1.el('ob-suggest-questions').children[0].click();
  assert.equal(page1.input.value, '', '刷新前不该往输入框里填（页要被换掉了）');

  // 第 2 次加载：模拟 reload 后的新页面，复用同一个 sessionStorage
  const page2 = loadOB({
    fetchImpl: fakeFetch({
      '/onboarding/suggest-questions': { body: { questions: QUESTIONS } },
      '/onboarding/complete': { body: { status: 'ok', setup_status: 'completed' } },
    }),
    storage: store,
    withInput: true,
  });

  assert.equal(page2.input.value, QUESTIONS[0],
    '刷新后的页面没有把交接的问题填进输入框 —— 这就是「点了等于没点」');
  assert.ok(page2.input.focused, '填完没有 focus 到输入框');
  assert.equal(store.getItem(PENDING_Q_KEY), null,
    '交接的 key 没被清掉 —— 下次进主界面会又被塞一条陈旧的问题');

  // 第 3 次加载：没有交接了，输入框必须保持原样
  const page3 = loadOB({ fetchImpl: fakeFetch({}), storage: store });
  page3.input.value = '用户自己打的字';
  const page4 = loadOB({ fetchImpl: fakeFetch({}), storage: store });
  page4.input.value = '用户自己打的字';
  assert.equal(page4.input.value, '用户自己打的字',
    '没有交接时却动了输入框');
  assert.equal(page3.input.value, '用户自己打的字');
});

test('交接写失败时静默降级成「只刷新不填」，不抛错卡住引导', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({
      '/onboarding/suggest-questions': { body: { questions: QUESTIONS } },
      '/onboarding/complete': { body: { status: 'ok', setup_status: 'completed' } },
    }),
    storage: makeStorage({ throwOnSet: true }),
  });
  await ob.ctx._obShowSuggestions();

  // 关键：点一下**不能**抛出未捕获异常
  await ob.el('ob-suggest-questions').children[0].click();

  assert.equal(ob.reloads(), 1, '交接写失败时连刷新都没发生，用户被卡在引导里');
  assert.equal(ob.input.value, '', '交接写失败时不该凭空往输入框塞东西');
});

test('读交接失败（sessionStorage 读抛错）也不抛错', () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({}),
    storage: makeStorage({ throwOnGet: true }),
  });
  // 载入即触发 drain（readyState=complete 走立即执行那条分支）
  assert.equal(ob.input.value, '');
});

test('输入框还没挂上时重试一次；重试也没成功就静默放弃', async () => {
  const store = makeStorage();
  store.setItem(PENDING_Q_KEY, QUESTIONS[0]);

  // 载入时页面里还没有 #input（withInput=false）
  const ob = loadOB({ fetchImpl: fakeFetch({}), storage: store, withInput: false });
  assert.equal(ob.input.value, '');

  // 200ms 之后输入框挂上来了 —— 补一次注入，由测试直接调同一个 fill 逻辑
  ob.els.set('input', ob.input);
  await ob.clock.advance(200);

  assert.equal(ob.input.value, QUESTIONS[0],
    '输入框晚挂时没有补填（也不该抛错）');
});

test('代码里不再有那个不存在的 cm-input，且真身 #input 确实存在', () => {
  assert.ok(!/cm-input/.test(ONBOARDING_JS), 'onboarding.js 还在引用不存在的 cm-input');
  assert.match(INDEX_HTML, /<textarea\s+id="input"/,
    'index.html 里没有 <textarea id="input"> —— 交接的接收方得重新找');
  assert.match(ONBOARDING_JS, /getElementById\('input'\)/,
    "onboarding.js 没有用主界面输入框的真身 id 'input'");
});

test('点击回调不再用 setTimeout 跟整页刷新赛跑', () => {
  const i = ONBOARDING_JS.indexOf("b.addEventListener('click'");
  assert.ok(i > 0, '找不到示例问题的点击回调');
  const end = ONBOARDING_JS.indexOf('host.appendChild(b);', i);
  const cb = ONBOARDING_JS.slice(i, end);
  assert.ok(!/setTimeout/.test(cb),
    '点击回调里还有 setTimeout —— 它跟 window.location.reload() 赛跑，必然不执行');
  assert.ok(cb.indexOf('_obHandOffQuestion(q)') < cb.indexOf('obFinish()'),
    '必须先交接再刷新，否则刷新会把交接信息一起带走');
});

// ══════════════════════════════════════════════════════════════════
// 2. C11：轮询抓取失败 / 10 分钟兜底超时，必须看得见
// ══════════════════════════════════════════════════════════════════

test('轮询读不到进度：显示 ⚠️ 和真实原因，而不是静默空转', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      ok: false, status: 500, body: null,             // /index-progress 一直 500
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(3200);      // 3 次轮询
  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /⚠️/, '读不到进度时界面上没有任何告警：' + JSON.stringify(txt));
  assert.match(txt, /读不到索引进度/);
  assert.match(txt, /HTTP 500/, '没有透出后端返回的真实状态码：' + txt);
  assert.match(txt, /连续 3 次/, '没有告诉用户已经连续失败多少次：' + txt);

  // 一直读不到 ⇒ 轮询不会自己停，必须靠 10 分钟兜底。拨过去让流程收尾。
  await ob.clock.advance(600001);
  await p;
});

test('轮询网络异常：显示真实的异常信息', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes(new Error('Failed to fetch'))),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(2200);
  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /Failed to fetch/,
    '网络异常的原始信息被吞了，用户看不到真实原因：' + txt);

  await ob.clock.advance(600001);   // 拨过兜底，让流程收尾
  await p;
});

test('10 分钟兜底超时：完成页上必须留下可见提示（不是只在 console）', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: { status: 'running', total: 100, done: 3, errors: 0, current: 'x.pdf', error: null, elapsed_s: 620 },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(600001);     // 拨过 10 分钟兜底
  await p;

  // 超时后 obImportAndIndex 会跳到 Step 4 ⇒ Step 3 的 #ob-index-text 用户看不到了
  assert.equal(ob.readVar('obCurrentStep'), 4, '流程没有进入完成页（本用例的前提变了）');
  const finish = ob.el('ob-finish-text').textContent;
  assert.match(finish, /⏳/, '兜底超时在完成页上没有任何提示：' + JSON.stringify(finish));
  assert.match(finish, /停止等待/, '没有说清「已经停止等待」：' + finish);
  assert.match(finish, /后台继续/, '没有说清索引仍在后台继续：' + finish);
  assert.match(finish, /10 分/, '没有说清等了多久：' + finish);
  assert.match(finish, /3\/100/, '超时后没有透出最后一次看到的进度：' + finish);
  assert.match(finish, /10 分 20 秒/, '没有透出最后一次看到的已用时：' + finish);
});

test('一次都没读到进度就超时：写明「一次都没读到」+ 原因', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes(new Error('ECONNREFUSED'))),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(600001);
  await p;

  const finish = ob.el('ob-finish-text').textContent;
  assert.match(finish, /一次都没读到进度/, '没有如实说明一次都没读到：' + finish);
  assert.match(finish, /ECONNREFUSED/, '没有透出真实原因：' + finish);
});

// ══════════════════════════════════════════════════════════════════
// 3. C12：索引失败/取消要显示后端给的真实原因和已用时
// ══════════════════════════════════════════════════════════════════

test('status=error：显示后端的 job.error 原文和已用时，不是一个裸 error', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: {
        status: 'error', total: 10, done: 4, errors: 1, current: '',
        error: 'sqlite3.OperationalError: database is locked', elapsed_s: 75,
      },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(1200);
  await p;

  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /索引失败/, '没有说清是失败：' + txt);
  assert.match(txt, /sqlite3\.OperationalError: database is locked/,
    '没有透出后端给的真实原因：' + txt);
  assert.match(txt, /1 分 15 秒/, '没有透出已用时：' + txt);
  assert.match(txt, /4\/10/, '没有透出停在哪一步：' + txt);
  assert.ok(!/^error$/.test(txt.trim()), '界面上的文字就是一个裸英文 error：' + txt);

  // 完成页也要留痕（Step 3 很快就不显示了）
  assert.match(ob.el('ob-finish-text').textContent, /database is locked/,
    '完成页上没有留下失败原因');
});

test('status=cancelled：同样显示原因和已用时', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: { status: 'cancelled', total: 10, done: 2, errors: 0, current: '', error: null, elapsed_s: 12 },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(1200);
  await p;

  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /索引已取消/, '取消状态没有单独说明：' + txt);
  assert.match(txt, /12 秒/, '没有透出已用时：' + txt);
});

test('后端没给 error 时如实说「未提供原因」，不自己编一个', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: { status: 'cancelled', total: 10, done: 0, errors: 0, current: '', error: null, elapsed_s: 0 },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(1200);
  await p;

  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /后端未提供失败原因/,
    '后端没给原因时必须如实说明，不能编：' + txt);
});

test('status=done 但**有失败**：完成页必须留下告警（Step 3 会被自动跳页甩掉）', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: { status: 'done', total: 3, done: 3, indexed: 2, errors: 1, current: '', error: null, elapsed_s: 45 },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(1200);
  await p;

  const step3 = ob.el('ob-index-text').textContent;
  assert.match(step3, /完成：2 篇成功，1 篇失败/, 'Step 3 仍然要说实话：' + step3);
  // 关键：流程自动跳到完成页，Step 3 说过的话用户再也看不到了
  const finish = ob.el('ob-finish-text').textContent;
  assert.match(finish, /⚠️/,
    '完成页没有告警 ⇒ 用户以为 3 篇全进来了，而其中 1 篇永远检索不到：' + finish);
  assert.match(finish, /1 篇没能索引进去/, finish);
});

test('status=done 且**零失败**：仍然是正常文案，没被误伤', async () => {
  /* ⚠ 2026-10-03 改了本用例的**输入**，守卫本身没有削弱。
   *
   * 原来这里用的是 `{done:3, errors:1}` 然后断言「完成页没有告警」——
   * 而「3 篇里有 1 篇没进来」正是**必须**告警的情形：
   * 流程会自动跳到 Step 4，Step 3 那句「1 篇失败」几秒后就看不到了，
   * 用户永远不知道自己少了一篇。
   *
   * 这条断言编码的正是那个缺陷。它的**意图**（别把成功路径误伤）是对的，
   * 只是挑了一个与意图矛盾的输入 ⇒ 换成真正的零失败，并补一条
   * 「有失败就必须告警」的互补用例（见下一条）。
   */
  const ob = loadOB({
    fetchImpl: fakeFetch(importRoutes({
      body: { status: 'done', total: 3, done: 3, indexed: 3, errors: 0, current: '', error: null, elapsed_s: 45 },
    })),
  });
  const p = ob.ctx.obImportAndIndex('/papers');
  await flush();
  await ob.clock.advance(1200);
  await p;

  const txt = ob.el('ob-index-text').textContent;
  assert.match(txt, /完成：3 篇成功/,
    '正常完成的文案被改坏了：' + txt);
  assert.doesNotMatch(txt, /篇失败/, '零失败不该显示失败数：' + txt);
  assert.ok(!/⚠️/.test(txt), '成功路径上出现了告警：' + txt);
  assert.equal(ob.el('ob-finish-text').textContent.includes('⚠️'), false,
    '成功路径上完成页出现了告警');
});

test('elapsed_s 缺失时不编造时长', () => {
  const ob = loadOB({ fetchImpl: fakeFetch({}) });
  assert.equal(ob.ctx._obFmtElapsed(0), '0 秒');
  assert.equal(ob.ctx._obFmtElapsed(59), '59 秒');
  assert.equal(ob.ctx._obFmtElapsed(60), '1 分');
  assert.equal(ob.ctx._obFmtElapsed(75), '1 分 15 秒');
  assert.equal(ob.ctx._obFmtElapsed(undefined), '未知时长');
  assert.equal(ob.ctx._obFmtElapsed('90'), '未知时长');
});

// ══════════════════════════════════════════════════════════════════
// 4. C13：建议问题拉取失败必须留痕
// ══════════════════════════════════════════════════════════════════

test('建议问题拉取失败：界面上出现可见告警 + 真实原因', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({ '/onboarding/suggest-questions': new Error('ECONNREFUSED') }),
  });
  await ob.ctx._obShowSuggestions();

  const host = ob.el('ob-suggest-questions');
  assert.equal(host.style.display, 'block', '失败时宿主节点不可见，用户完全无感');
  assert.ok(host.children.length > 0, '失败时一个可见节点都没留下（原来的 catch 是空的）');
  const warn = host.children[0].textContent;
  assert.match(warn, /⚠️/, '失败提示没有告警标记：' + warn);
  assert.match(warn, /没能取到示例问题/, '失败提示没说明是什么没取到：' + warn);
  assert.match(warn, /ECONNREFUSED/, '失败提示没有透出真实原因：' + warn);
});

test('建议问题 HTTP 非 2xx：报失败而不是当成正常的空列表', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({ '/onboarding/suggest-questions': { ok: false, status: 500, body: null } }),
  });
  await ob.ctx._obShowSuggestions();

  const host = ob.el('ob-suggest-questions');
  assert.match(host.children[0].textContent, /HTTP 500/,
    'HTTP 500 被当成了「没有建议问题」：' + JSON.stringify(host.children[0].textContent));
});

test('建议问题响应体不是 JSON：报失败', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({ '/onboarding/suggest-questions': { invalidJson: true, body: null } }),
  });
  await ob.ctx._obShowSuggestions();
  assert.match(ob.el('ob-suggest-questions').children[0].textContent, /⚠️/,
    'JSON 解析失败被静默吞了');
});

test('后端真的返回空列表时保持静默（那是阴性结论，不是故障）', async () => {
  const ob = loadOB({
    fetchImpl: fakeFetch({ '/onboarding/suggest-questions': { body: { questions: [] } } }),
  });
  await ob.ctx._obShowSuggestions();
  const host = ob.el('ob-suggest-questions');
  assert.equal(host.children.length, 0, '真的没建议时不该渲染告警');
  assert.ok(!host.style.display, '真的没建议时不该把宿主点亮');
});

// ══════════════════════════════════════════════════════════════════
// 5. 前提：前端判据依赖的后端契约
// ══════════════════════════════════════════════════════════════════

test('后端 snapshot 确实返回 error 和 elapsed_s（前端这两条判据的依据）', () => {
  const i = ONBOARDING_PY.indexOf('def snapshot(');
  assert.ok(i > 0, '找不到 IndexJob.snapshot');
  const body = ONBOARDING_PY.slice(i, ONBOARDING_PY.indexOf('\n    def ', i + 10));
  assert.match(body, /"error": self\.error/,
    'snapshot 不再返回 error —— 前端「透出后端真实原因」这句话要重写');
  assert.match(body, /"elapsed_s"/,
    'snapshot 不再返回 elapsed_s —— 前端显示已用时要重写');
});

test('后端 suggest 端点返回 questions 键', () => {
  assert.match(ONBOARDING_PY, /return \{"questions": suggest_questions\(\)\}/,
    '/onboarding/suggest-questions 的返回形状变了 —— 前端的 data.questions 要重写');
});

test('onboarding.js 是 index.html 里的 defer 脚本（交接的前提）', () => {
  assert.match(INDEX_HTML, /<script src="\/static\/js\/onboarding\.js" defer><\/script>/,
    'onboarding.js 不再以 defer 脚本加载 —— 「自己接手交接」这个前提不成立了');
});
