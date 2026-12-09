#!/usr/bin/env node
// app/frontend/tests/papers_stats_delivery.test.mjs
//
// 被测对象：**投递路径** —— `loadStats()` 拿到响应之后，库统计有没有真的
// 落到 `#papers-stats` 里。
//
// 为什么单独开一个文件（这是本项目反复踩的那一族的第 N 次）
//   app/frontend/tests/papers_index_legs.test.mjs 验的是**纯函数**
//   `renderStatsLineHtml(手工喂的 stats)`，也就是只验「算得对不对」。
//   整条链路 `loadStats() → _lib.stats → paintLibrary() → setHtml(#papers-stats)`
//   —— 「算完的有没有送到 DOM」—— 一条判据都没有。
//
//   真机实测（2026-10-03）：`/api/papers/stats` 打了 9 次全是 200，
//   面板上却是「库统计：—」。用户看到的是「库里没数据」，
//   而真实原因是那条响应**压根没落到 DOM 里**。
//   上一轮加的「⚠ 标题/摘要索引未建 + 可照抄的重建命令」也因此一次都没出现过。
//
// 装置：用 node:vm **真执行 papers.js**（不是抄一份逻辑），
//   喂一个真库画像的 stats 响应，然后断言 `#papers-stats` 的 innerHTML。
//   简易 DOM：innerHTML 被赋值时把里面的 id="…" 注册进表，
//   `querySelector('#id')` 从表里取 —— papers.js 正是靠 `sub()`→querySelector
//   找子节点的，这个程度够用，不引入 jsdom 依赖。
//
// ⚠ 本文件配一条**负控**（见下）：把 stats 换成形状不完整的响应，
//   断言它**必须**落回「库统计：—」。没有这条负控，一个「无论喂什么都
//   判绿」的装置会把上面那个 bug 守成绿的。
//
// 运行：node app/frontend/tests/papers_stats_delivery.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

/** 真库画像：curl /api/papers/stats 的真实响应（837 篇 / 51958 块 / 0 向量 / 标题腿 stale） */
const REAL_STATS = {
  status: 'ok', degraded: false, degraded_reason: null,
  papers: 837, chunks: 51958, embedded: 0, with_fulltext: 833,
  sources: { arxiv: 832, biorxiv: 2, manual: 3 },
  year_range: [2023, 2026],
  db_exists: true, db_size_bytes: 210075648,
  db_path: '/Users/x/papers.db',
  index_legs: { body: { state: 'ok', rows: 51958 }, meta: { state: 'stale', rows: 0 } },
};

// ── 简易 DOM ────────────────────────────────────────────────────

function makeHarness(statsResponse, opts) {
  const o = opts || {};
  // timeScale：把 papers.js 内部的 setTimeout 延迟整体压缩，
  // 于是 8s 的上限在测试里只花 8/scale 毫秒。
  // ⚠ 上限**本身**由另一条源码形态判据钉住下限；这里只压缩时间，不放宽语义。
  const scale = o.timeScale || 1;
  const registry = new Map();
  const calls = [];
  const optLog = [];

  function makeEl(tag) {
    const el = {
      tagName: tag || 'div',
      _html: '', _text: '',
      style: {}, dataset: {},
      children: [], childNodes: [],
      classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      appendChild(c) { this.children.push(c); return c; },
      removeChild() {}, addEventListener() {}, removeEventListener() {},
      setAttribute() {}, getAttribute: () => null, remove() {},
      closest: () => null, focus() {}, scrollIntoView() {},
      getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0, right: 0, bottom: 0 }),
      querySelectorAll: () => [],
      querySelector(sel) {
        if (sel && sel[0] === '#') return registry.get(sel.slice(1)) || null;
        return null;
      },
    };
    Object.defineProperty(el, 'innerHTML', {
      get() { return el._html; },
      set(v) {
        el._html = String(v);
        // papers.js 整块写 innerHTML 之后靠 querySelector('#id') 找子节点
        const re = /id="([^"]+)"/g;
        let m;
        while ((m = re.exec(el._html))) {
          if (!registry.has(m[1])) registry.set(m[1], makeEl('span'));
        }
      },
    });
    Object.defineProperty(el, 'textContent', {
      get() { return el._text; },
      set(v) { el._text = String(v); },
    });
    return el;
  }

  function getEl(id) {
    if (!registry.has(id)) registry.set(id, makeEl('span'));
    return registry.get(id);
  }

  // 页面自带的静态节点
  for (const id of ['papers-list', 'papers-cmd', 'papers-cmd-list', 'input']) getEl(id);

  const doc = {
    readyState: 'complete',
    body: makeEl('body'),
    documentElement: makeEl('html'),
    getElementById: (id) => getEl(id),
    querySelector: (sel) => (sel && sel[0] === '#' ? getEl(sel.slice(1)) : makeEl('div')),
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: (t) => makeEl(t),
    createTextNode: () => ({}),
  };

  const win = {
    document: doc,
    location: { hash: '', href: 'http://x/', search: '' },
    addEventListener() {}, removeEventListener() {},
    fetch(url, fopts) {
      calls.push(String(url));
      optLog.push(fopts || {});
      let data = {};
      // ⚠ 时序是这套判据的**一半**，不是装饰。
      //   paintLibrary() 会被多方调用（loadStats / loadLibrary / 搜索…），
      //   谁的 promise 后落地谁负责重画一遍 #papers-stats。
      //   若 stats 与列表**同时**落地，那即使 loadStats 自己不重绘，
      //   loadLibrary 的那次重绘也会顺手把它画上 ——
      //   变异 M1（删掉 loadStats 里的 paintLibrary）就抓不到。
      //   真机上的形态恰恰是「stats 慢、列表先完成」：列表那次重绘发生在
      //   stats 到达**之前**，之后再没人重绘 ⇒ 停在「库统计：读取中…」。
      //   所以这里必须复现那个次序，否则判据守的是一个它看不见的失败。
      let delay = 5;
      if (/\/api\/papers\/stats/.test(url)) {
        if (o.hangStats) {
          // 复现真机那个形态：服务器回了 200，浏览器那边的 promise 却不 settle。
          // 必须**遵守 AbortSignal 契约**（真 fetch 被 abort 会 reject），
          // 否则超时分支永远进不去 —— 装置不忠实于平台会把好代码判成坏的。
          return new Promise((_res, rej) => {
            if (fopts && fopts.signal) {
              fopts.signal.addEventListener('abort', () => {
                const e = new Error('The operation was aborted.');
                e.name = 'AbortError';
                rej(e);
              });
            }
          });
        }
        data = statsResponse;
        delay = 60;
      } else if (/\/api\/papers\?/.test(url)) {
        data = { status: 'ok', papers: [], total: 0, facets: null };
      } else if (/\/api\/skills\/list/.test(url)) {
        data = { status: 'ok', skills: [] };
      } else if (/\/api\/memory\/notes/.test(url)) {
        data = { status: 'ok', notes: [] };
      }
      const resp = {
        ok: true, status: 200,
        json: () => Promise.resolve(data),
        text: () => Promise.resolve(JSON.stringify(data)),
      };
      return new Promise((res) => win.setTimeout(() => res(resp), delay));
    },
    // 压缩后的 setTimeout：让 8s 的上限在测试里只花几毫秒
    setTimeout: (fn, ms) => setTimeout(fn, (ms || 0) / scale),
    clearTimeout, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0,
    // ⚠ 必须给。papers.js 的 fetchJson 里有
    //   `var ctrl = (typeof AbortController === 'function') ? new AbortController() : null;`
    //   装置里不提供它 ⇒ 那一支为 null ⇒ signal 根本不会挂上去，
    //   于是「超时兜底有没有接上」这个用例会在**装置缺件**的前提下判红。
    //   （这已经是本轮第三次「装置不忠实于平台 / 缺件」把好代码判成坏的。）
    AbortController,
    localStorage: { getItem: () => null, setItem() {} },
    history: { replaceState() {} }, scrollTo() {}, getComputedStyle: () => ({}),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    Event: function () {}, CustomEvent: function () {}, KeyboardEvent: function () {},
  };
  win.window = win; win.self = win; win.globalThis = win;
  vm.runInContext(PAPERS_JS, ensureUtilInContext(vm.createContext(win)), { filename: 'papers.js' });
  return { win, calls, optLog, statsHtml: () => getEl('papers-stats').innerHTML };
}

/** 跑一遍 renderPapersPanel，等异步的 loadStats/loadLibrary/loadSkills 落定 */
async function drive(statsResponse) {
  const h = makeHarness(statsResponse);
  assert.ok(h.win.Papers, 'papers.js 没有挂出 window.Papers —— 装置失效');
  h.win.Papers.renderPapersPanel();
  await new Promise((r) => setTimeout(r, 300));
  return h;
}

// ── 投递：真的送到了吗 ──────────────────────────────────────────

test('响应送到了 #papers-stats（而不是停在占位符上）', async () => {
  const h = await drive(REAL_STATS);
  assert.ok(h.calls.some((u) => /\/api\/papers\/stats/.test(u)),
    '装置没让 loadStats 真的发请求 —— 判据打偏了');
  const html = h.statsHtml();
  assert.ok(html, '#papers-stats 是空的');
  assert.doesNotMatch(html, /库统计：—/,
    '停在「库统计：—」占位符上 —— 响应算出来了却没落到 DOM：' + html);
  assert.ok(/837/.test(html), '论文数没进去：' + html);
});

test('⚠ 标题腿警示与重建命令必须真的出现在 DOM 里', async () => {
  // ⚠ 2026-10-03 重写：**锚点失效，意图一个字没动**。
  //
  //   旧断言：`assert.ok(/标题\/摘要索引未建/.test(html))`
  //
  // 两处病：
  //
  //   ① 锚在**会变的措辞**上。夹具 `REAL_STATS.index_legs.meta` 是
  //      `{state:'stale', rows:0}`，而 stale 在同一轮被正确渲染成
  //      「⚠ 标题/摘要索引与库对不上」⇒ 旧断言要的是 **missing** 的文案。
  //      同一个病在 `papers_index_legs.test.mjs` 的 stale 那条上已经犯过一次
  //      （守卫在假结论上绿灯），这里是它的孪生。
  //
  //   ② 它其实在守「文案恰好是『未建』」，而不是用例名说的
  //      「**警示与命令真的送到了 DOM**」。投递断没断，它测不出来。
  //
  // ⚠ ②比①更要命，因为**它当前是绿的**：stale 渲染出「与库对不上」之后，
  //   这条断言并没有抓住任何东西 —— 除非有人恰好把措辞改回去。
  //
  // 按本意重写，锚点换成**本质**：
  //   「有一个警示元素，它说的是标题/摘要这条腿」——
  //   措辞怎么变都不影响（missing / stale 都成立）。
  //
  // ⚠⚠ 断言①**不能**只写 `/class="papers-stats-mode warn"/`：
  //   `embedded:0` 那条「🔍 关键词检索」用的是**同一个 class**
  //   （`papers.js:1724` 与腿警示 `:1813/:1835` 完全一致）
  //   ⇒ 那样写的话「标题腿压根没投递」它照样绿。
  //   必须把「说的是哪条腿」一起断：腿警示的 `title` 里带 `title` 属性，
  //   而那个名字来自 spec（`LEG_META.name` / `impact`），**不随状态变**。
  const h = await drive(REAL_STATS);
  const html = h.statsHtml();

  // 夹具前提：这条用例守的是「stale 也要投递」。
  // 钉住它，免得将来有人把夹具改成 ok，让断言①③靠「压根没警示」的方式通过。
  assert.strictEqual(REAL_STATS.index_legs.meta.state, 'stale',
    '夹具前提变了：这条用例守的是 stale 态下的投递');

  // ① 标题腿的警示真的进了 DOM，且说的是这条腿（不是 embedded 那条 warn）
  assert.match(html,
    /class="papers-stats-mode warn"[^>]*title="[^"]*标题\/摘要索引/,
    '标题腿的警示没送到用户面前：' + html);
  // ② 可照抄的重建命令同样进了 DOM
  assert.match(html, /python3 -m scripts\.papers\.rebuild_meta_fts/,
    '可照抄的重建命令没送到用户面前：' + html);
  // ③ 加强：警告状态下不许停在占位符上（①③ 绿了但一行没渲染出来也算投递失败）
  assert.doesNotMatch(html, /库统计：—/, html);
});

test('⚠ 正文腿坏掉时它的警示也必须真的送到 DOM 里', async () => {
  // 2026-10-03 新增。这轮把 `indexLegsHtml` 从「只读 meta」改成「两条腿都渲染」，
  // 但那是在**纯函数**层面验的（`papers_index_legs.test.mjs`）。
  // ⇒ 纯函数返回了字符串 ≠ 用户看得见。这里补投递侧。
  //
  // 用 `embedded: 0` 制造一个**同 class** 的干扰警示
  // （「🔍 关键词检索」也是 `papers-stats-mode warn`），
  // 正是 ① 那个陷阱的正面：正文腿没投递时，页面上仍然有一个 warn 元素。
  const stats = Object.assign({}, REAL_STATS, {
    embedded: 0,
    index_legs: { body: { state: 'missing', rows: 0 }, meta: { state: 'ok', rows: 837 } },
  });
  const h = await drive(stats);
  const html = h.statsHtml();
  assert.match(html,
    /class="papers-stats-mode warn"[^>]*title="[^"]*全文索引/,
    '正文腿的警示没送到 DOM（而页面上还有 embedded 那条同 class 的 warn'
    + ' ⇒ 只查「有没有 warn」会漏）：' + html);
  // 标题腿这次是 ok ⇒ 不许顺带报它
  assert.doesNotMatch(html, /标题\/摘要索引/,
    '标题腿是 ok 却也报了警示：' + html);
});

test('既有的检索模式披露不许被这次链路挤掉', async () => {
  const h = await drive(REAL_STATS);
  assert.ok(/关键词检索/.test(h.statsHtml()),
    'embedded=0 这条事实披露在投递链路上丢了：' + h.statsHtml());
});

// ── 在途不许被说成「没有数据」 ──────────────────────────────────

test('请求还在路上时，这一行不许显示成「库里没数据」', async () => {
  // 这一条与上面三条是同一件事的两面：投递要成（上面），在途要诚实（这里）。
  // 触发形态是真实发生过的：真机上那个 stats 的 fetch 服务器回了 200 也不 settle，
  // 于是在途状态成了**永久**状态，用户一直看着一个像「空库」的界面。
  const h = makeHarness(REAL_STATS);
  h.win.Papers.renderPapersPanel();
  // 同步取一次：mountShell/paintLibrary 已跑完，而 stats 的响应还没到（延迟 60ms）
  const during = h.statsHtml();
  assert.doesNotMatch(during, /库统计：—/,
    '请求还在路上就显示「库统计：—」—— 那读起来是「库里没数据」，' +
    '把「还没测」说成了「没有」：' + during);
  assert.match(during, /读取中/,
    '在途状态没有说人话，用户只能对着一个破折号猜：' + during);
  await new Promise((r) => setTimeout(r, 300));
  assert.match(h.statsHtml(), /837/, '在途说清楚了，但落地之后又没画上：' + h.statsHtml());
});

// ── 请求挂住时必须变成「可说的失败」，不是永远转下去 ────────────

test('stats 的响应永远不来时，这一行必须说「失败」而不是永远「读取中」', async () => {
  // 复现真机那个形态：服务器回了 200，浏览器那边的 promise 却不 settle。
  // 没有上限时 loadStats() 永远不 resolve ⇒ 这一行永远停在「读取中…」，
  // 而页面上没有任何报错 —— 静默的等待和卡死在界面上长得一模一样。
  // timeScale=200 把 8s 的上限压到 40ms，语义不变、测试不拖时间。
  const h = makeHarness(REAL_STATS, { hangStats: true, timeScale: 200 });
  h.win.Papers.renderPapersPanel();
  await new Promise((r) => setTimeout(r, 400));
  const html = h.statsHtml();
  assert.match(html, /统计接口失败/,
    '请求挂住后界面没说失败，用户只能对着一个永远转下去的状态：' + html);
  assert.match(html, /超时/,
    '失败原因没说是超时 —— 用户不知道该等还是该重试：' + html);
  assert.doesNotMatch(html, /读取中/,
    '已经判失败了却还写着「读取中」：' + html);
});

test('超时不得被误报成 HTTP 错误或空响应', async () => {
  const h = makeHarness(REAL_STATS, { hangStats: true, timeScale: 200 });
  h.win.Papers.renderPapersPanel();
  await new Promise((r) => setTimeout(r, 400));
  const html = h.statsHtml();
  // 端点压根没回过东西，说成「HTTP 200」或「没有数据」都是编的
  assert.doesNotMatch(html, /HTTP \d+/, '把一次超时说成了 HTTP 状态：' + html);
  assert.doesNotMatch(html, /库统计：—/, '把一次超时说成了「库里没数据」：' + html);
  assert.doesNotMatch(html, /论文库降级/, '把一次超时说成了「库降级」：' + html);
});

test('opts 必须原样透传（导入 PDF 的 POST 不能被超时改造变成 GET）', () => {
  // ⚠ 一次已经吃过的事故：fetchJson 第一版只接一个参数，
  //   于是 `fetchJson('/onboarding/index', {method:'POST', body:...})`
  //   的第二个参数被静默丢掉，POST 变成 GET。
  //   这次为了让 fetch 带 signal，必须**复制** opts 而不是就地改，
  //   而复制最容易出的错就是「把调用方要的字段丢了」。
  //
  // ⚠⚠ 但**这条只覆盖了事故的一半**，别把它的绿读成「POST 一定发得出去」：
  //   它查的是 `renderPapersPanel()` 触发的 **loadStats 那次 GET**
  //   （无 opts、只需 signal 挂上、方法没被凭空加上），
  //   **根本没走带 opts 的 POST 路径**。真执行那一面在下面那条。
  const h = makeHarness(REAL_STATS);
  h.win.Papers.renderPapersPanel();
  // 走一条会被 fetchJson 带上 opts 的路径：直接用装配好的 Papers 导出不便，
  // 改为检查已经发生的那次请求：opts 里不能被塞进会改变语义的字段
  const statsCall = h.optLog.find((x) => x && x.signal !== undefined) || {};
  assert.ok(statsCall.signal,
    '请求没带上 signal —— 超时兜底等于没接上');
  assert.strictEqual(statsCall.method, undefined,
    '没有调用方要求的方法被凭空加上了');
});

test('导入 PDF 的 POST 必须真的发出去（守住那个已经吃过的事故）', () => {
  // 上一条同名判据的注释里说明了它只查 loadStats 那次 GET。这条走
  // **真正带 opts 的那条路径**：`onPanelClick(import-start)` → startImport()
  // → `fetchJson('/onboarding/index', {method:'POST', body:{folder}})`。
  //
  // 为什么必须是运行时断言：源码形态能证明「有拷贝」「变量在第二个参数位」，
  // 证明不了「拷贝是**逐键完整**的」。把拷贝换成
  // `var o = { cache: opts && opts.cache }` 这种影子，源码形态完全看不出来 ——
  // 而事故形态（method/body 半路丢失 ⇒ POST 变 GET）正是这样发生的。
  const h = makeHarness(REAL_STATS);
  h.win.Papers.renderPapersPanel();
  // 装置的 getElementById 是惰性建桩，所以这个 input 不需要预先存在
  const input = h.win.document.getElementById('papers-import-folder');
  input.value = '/tmp/papers-dir';
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'import-start' : null) };
  h.win.Papers.onPanelClick({
    target: { closest: (sel) => (sel === '[data-act]' ? fakeAct : null) },
  });

  // calls 与 optLog 同序：按下标把 URL 和当时的 opts 对上
  let idx = -1;
  for (let i = 0; i < h.calls.length; i++) {
    if (String(h.calls[i]).indexOf('/onboarding/index') !== -1) { idx = i; break; }
  }
  assert.ok(idx !== -1,
    `点了「开始导入」却没打 /onboarding/index（实际请求：${JSON.stringify(h.calls)}）`);
  assert.strictEqual(h.optLog[idx].method, 'POST',
    '★ 导入请求的 method 不是 POST —— 这就是那个已经吃过的事故：'
    + '调用方给的 {method:"POST"} 在 fetchJson 里被丢了，后端收到的是 GET');
  assert.ok(String(h.optLog[idx].body || '').indexOf('/tmp/papers-dir') !== -1,
    '导入请求的 body 里没有 folder —— 后端拿不到要索引哪个文件夹');
});

test('FETCH_TIMEOUT_MS 不许小到会误伤正常加载', () => {
  // 实测最慢的端点是 /api/papers/stats 0.57s（210MB 库上算两条索引腿），
  // 列表 0.03s、全文分节 0.006s、/onboarding/index 只做目录列举。
  const m = PAPERS_JS.match(/var\s+FETCH_TIMEOUT_MS\s*=\s*(\d+)/);
  assert.ok(m, 'papers.js 里没有 FETCH_TIMEOUT_MS —— 上限不见了');
  const ms = Number(m[1]);
  assert.ok(ms >= 3000,
    `上限只有 ${ms}ms —— 真机实测最慢的端点是 570ms，低于 3s 就有` +
    '把「慢」误判成「坏」的风险，而那个降级分支会静默跳过内容');
});

test('负控：形状不完整的响应必须落回占位符（否则上面的绿是假的）', async () => {
  // 后端没给 papers 字段。papers.js 的规矩是**不编一个 0 出来**，
  // 于是这里理应看到「库统计：—」。
  const h = await drive({ status: 'ok', chunks: 51958 });
  assert.match(h.statsHtml(), /库统计：—/,
    '喂了缺 papers 的响应却仍渲染出统计 —— 这个装置分不清送没送到，' +
    '上面三条判据的绿是假的：' + h.statsHtml());
});

test('负控：后端降级时必须说「降级」而不是「没有数据」', async () => {
  const h = await drive({ status: 'ok', degraded: true, degraded_reason: '库文件打不开' });
  assert.match(h.statsHtml(), /论文库降级/,
    '降级被渲染成了「没有数据」：' + h.statsHtml());
});
