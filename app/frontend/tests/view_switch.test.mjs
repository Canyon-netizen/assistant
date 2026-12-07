#!/usr/bin/env node
// app/frontend/tests/view_switch.test.mjs
//
// 被测对象:**「点 📚 文献库 → 论文库面板真的切过去并渲染」这条整链**。
//   段 0  真 index.html 的结构事实（面板 / 活动栏按钮 / onclick 接线）
//   段 1  真 chat.js 的 setActivity() —— 摘 hidden / 藏其它面板 / 挪 active / 派事件
//   段 2  真 papers.js 的 Papers.openPanel() —— 走**真点击链**，不是直接调 setActivity
//
// ## 为什么需要它（它是「接线判据」之上的**行为层**）
// ⚠ `tests/repo_hygiene/test_view_switch_wiring.py` 验的是**接线**（源码里写没写
//   `Papers.openPanel()`、切视图与渲染的先后）。那是**静态文本匹配**：
//   它能防「被人改坏」，但**不能证明真代码跑起来是对的**。
// ⚠⚠ 上一轮「点侧边栏文献库 → 面板切不过去」那件事最后查出来是**工具假象**
//   （内置浏览器同时开着多个指向同一 URL 的标签页，click 与 query 落在不同标签页）。
//   ⇒ 结论是「**点了一下界面没变**不是缺陷证据」⇒ 必须有**可复现的**行为判据，
//   否则下一次分不清「产品坏了」还是「我观测错了」。
//   本文件就是那把尺子：**不依赖浏览器、不依赖 node**。
//
// ## DOM 从**真 index.html** 解析出来（不是手搭）
// ⚠⚠ 旧版本（2026-07-11）手搭了一份 DOM，注释写着「按 index.html 的真实结构搭一份」，
//   但里面写的是 `view-papers`，**真 HTML 里是 `papers-panel`**（id 都不一样）。
//   ⇒ 手搭的夹具会把「真页面结构对不上」这条缝重新缝上
//   （`papers_hit_e2e.test.mjs` 的文件头就写着这个坑：「手写夹具尤其危险」）。
//   现在改成**解析真 index.html** ⇒ 结构变了，本文件跟着变。
//
// ## 桩的边界（哪些是假，哪些是真的）
//   真的：index.html 的结构、chat.js 的全部逻辑、papers.js 的全部逻辑、调用顺序
//   假的：DOM API（classList 语义按 W3C 建模）、fetch（不联网）、CSS
// ⛔ 本文件测不到「CSS 真的把它显示出来了」—— 那一层只能真浏览器点。
//   但「hidden 被摘掉 / 别的面板被藏上 / 面板内容真的渲染了」是**行为层**，
//   它是「点了有反应」这件事的必要条件，也是上一轮缺的那一环。
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑（这是刻意的约束）
// 本机沙箱里**没有 node**（`node`/`npm`/`npx` 都不存在）⇒ `make test-frontend`
// 在本机跑不了；但 macOS 自带 JavaScriptCore（`osascript -l JavaScript`）。
// ⇒ 断言**只有这一份**，node 跑法与 JXA 跑法共用它：
//   · node：直接 `node app/frontend/tests/view_switch.test.mjs`（CI 走这条）
//   · JXA：`.runtime/jxa_view_switch.js` 剥掉 import 行、注入 `readFileSync` /
//     `process` 两个装置后执行同一份代码
// ⛔ 因此本文件**不许**用 `import.meta`（JXA 解析即语法错）、**不许**用 `export`、
//   **不许**用顶层 `await`；import 必须是**单行**。
//   `tests/repo_hygiene/test_frontend_e2e_is_runnable.py` 盯着这几条。
//
// ## 路径口径
// 路径相对**仓库根目录**（`make test-frontend` 在根目录跑）。
// ⚖ `RA_FRONT_ROOT` 可改（变异台用它把前端源码换到临时目录）⇒ 真文件不会被就地改坏。
//
// 运行:
//   node app/frontend/tests/view_switch.test.mjs
// 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。

import { readFileSync } from 'node:fs';
// ⚠ DOM 桩**只有一份**：`helpers/mini-dom.mjs`（本判据与 `proactive_papers_seam.test.mjs`
//   共用，避免抄成两份各自漂移）。
//   · node：副作用导入（该文件没有 `export` ⇒ JXA 也能解析）
//   · JXA：跑法先 eval 那份文件，再 eval 本文件
import './helpers/mini-dom.mjs';

// ============================================================
// 0. 路径与工具
// ============================================================

function env(k) {
  try {
    if (typeof process !== 'undefined' && process && process.env && process.env[k]) {
      return String(process.env[k]);
    }
  } catch (e) { /* JXA 装置里 process 可能缺 env */ }
  return '';
}

const FRONT_ROOT = env('RA_FRONT_ROOT') || '.';
const P_UTIL = FRONT_ROOT + '/app/frontend/js/util.js';
const P_CHAT = FRONT_ROOT + '/app/frontend/js/chat.js';
const P_PAPERS = FRONT_ROOT + '/app/frontend/js/papers.js';
const P_PROJECT_CONTEXT = FRONT_ROOT + '/app/frontend/js/project-context.js';
const P_HTML = FRONT_ROOT + '/app/frontend/index.html';

function readText(p) {
  return String(readFileSync(p, 'utf8'));
}

/**
 * 按解析结果搭一份假 DOM。
 *
 * ⚠ `dropPanel` 用来做**负控**：把某个视图面板整个抽掉，
 *   看真代码是不是会**兜底**（而不是把界面全藏掉）。
 */
function buildDoc(parsed, opts) {
  opts = opts || {};
  const all = [];
  const reg = (el) => { all.push(el); return el; };

  for (const p of parsed.panels) {
    if (opts.dropPanel && opts.dropPanel === p.name) continue;
    reg(MiniDom.mkEl({ id: p.id, cls: p.cls, attrs: { 'data-view-panel': p.name } }));
  }
  for (const b of parsed.buttons) {
    reg(MiniDom.mkEl({
      id: b.id, cls: b.cls,
      dataset: { activity: b.activity },
      attrs: { onclick: b.onclick },
    }));
  }
  // chat.js / papers.js 直接按 id 找的、**不是** view panel 的那几个
  reg(MiniDom.mkEl({ id: 'composer', cls: 'composer' }));
  reg(MiniDom.mkEl({ id: 'papers-list', cls: 'panel-body' }));
  reg(MiniDom.mkEl({ id: 'input' }));

  const { document, byId } = MiniDom.makeDocument(all);
  return { document, byId, all };
}
// ============================================================
// 3. 假 window（fetch 桩会**记录调用顺序**）
// ============================================================

/**
 * ⛔ **全局定时器统一成空实现**（两个运行时都一样）。
 *
 * ⚠⚠ JXA（JavaScriptCore）**没有全局 setTimeout** ⇒ 真代码里
 *   `toast()` 用的 `setTimeout(...)` 会直接抛
 *   「Can't find variable: setTimeout」⇒ 判据在 JXA 上跑不起来。
 * ⚠ 而 node 有真定时器 ⇒ toast 会在 4 s 后自己消失。
 * ⇒ 两边统一成空实现：判据要的是**确定性**，不是定时器行为。
 *   （真代码里定时器只做「过一会儿把 toast 收走」这一件事。）
 */
globalThis.setTimeout = function () { return 0; };
globalThis.clearTimeout = function () {};
globalThis.setInterval = function () { return 0; };
globalThis.clearInterval = function () {};

/**
 * fetch 桩返回**永不 settle** 的 Promise。
 *
 * ⚠ 为什么不是 `{ok:false,status:503}`：那样 `.then/.catch` 会跑，
 *   catch 里又会 `paintLibrary()`，可能在 microtask 里抛错 ⇒ node 下变成
 *   unhandled rejection（默认直接崩进程）⇒ 判据跑得"莫名其妙地红"。
 * ⚠ 为什么不是 `{ok:true,json:()=>({})}`：`.then` 里同样会重绘。
 * ⇒ 永不 settle ⇒ 所有异步支路都不执行 ⇒ 行为**完全确定**，
 *   而「渲染真的发生了」由 **DOM 里的 #papers-list.innerHTML** 证明（同步写入）。
 */
function makeFetchStub(events) {
  return function fetchStub(url) {
    events.push('fetch:' + String(url));
    return new Promise(function () { /* 永不 settle */ });
  };
}

/** JSC(node 与 macOS 都有) 与 node 行为一致的自定义事件。 */
function makeCustomEvent() {
  return class CustomEvent {
    constructor(type, init) {
      this.type = String(type);
      this.detail = (init && init.detail) || null;
    }
  };
}

function buildWindow(doc, events) {
  const warns = [];
  const win = {
    document: doc,
    console: {
      log() {}, info() {}, debug() {},
      warn(...a) { warns.push(a.map(String).join(' ')); },
      error(...a) { warns.push(a.map(String).join(' ')); },
    },
    fetch: makeFetchStub(events),
    setTimeout() { return 0; }, clearTimeout() {},
    setInterval() { return 0; }, clearInterval() {},
    requestAnimationFrame() { return 0; }, cancelAnimationFrame() {},
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    navigator: { userAgent: 'node', language: 'zh-CN' },
    location: { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', hash: '' },
    addEventListener() {}, removeEventListener() {},
    matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
    dispatchEvent(ev) {
      events.push('event:' + ev.type + (ev.detail && ev.detail.name ? '/' + ev.detail.name : ''));
      return true;
    },
  };
  win.window = win;
  win.self = win;
  return { win, warns };
}

// ============================================================
// 4. 装载真代码
// ============================================================

/** 装真 chat.js，取回它挂到 window 上的东西。 */
function loadChat(win, doc) {
  const src = readText(P_CHAT);
  const utilSrc = readText(P_UTIL);
  const factory = new Function(
    'window', 'document', 'fetch', 'console', 'navigator', 'localStorage',
    utilSrc + '\n;' + src + '\n;return { setActivity: window.setActivity, Chat: window.Chat };',
  );
  return factory(win, doc, win.fetch, win.console, win.navigator, win.localStorage);
}

/**
 * 装真 papers.js。
 *
 * ⚠ papers.js 是 IIFE：`})(typeof window !== 'undefined' ? window : globalThis);`
 *   ⇒ 只要全局上有 `window`，它就会挂到**我们这个假 window** 上
 *   ⇒ 于是 `Papers.openPanel()` 里的 `global.setActivity('papers')`
 *      调的就是 chat.js 挂出来的那个 —— 这正是要验的那条真链。
 */
function loadPapers(win, doc) {
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.fetch = win.fetch;
  globalThis.CustomEvent = makeCustomEvent();
  const utilSrc = readText(P_UTIL);
  (0, eval)(utilSrc);
  const src = readText(P_PAPERS);
  (0, eval)(src);
  // ⚠ papers.js 的 IIFE 形参叫 `global`，实参是 `window`（**我们这个假 window**）
  //   ⇒ `global.Papers = {...}` 落在**假 window** 上，不是 globalThis 上。
  //   （旧 JXA 跑法把 `globalThis.window = globalThis`，所以它落在 globalThis 上——
  //   那种写法会让 papers.js 与 chat.js **不在同一个 window** ⇒ 真链就断了。）
  return win.Papers || globalThis.Papers;
}

/**
 * 装一整套（chat.js + papers.js），返回可断言的世界。
 *
 * ⚠ `logSetActivity` 包一层 `win.setActivity`：真 papers.js 调的是
 *   `global.setActivity` ⇒ 包装后就能把「切视图」这一步**记进有序日志**，
 *   于是「切视图早于渲染」成为可判的顺序事实（而不是靠猜）。
 */
function bootWorld(parsed, opts) {
  opts = opts || {};
  const events = [];
  const { document, byId, all } = buildDoc(parsed, opts);
  const { win, warns } = buildWindow(document, events);
  const chat = loadChat(win, document);
  const origSetActivity = win.setActivity;
  win.setActivity = function (...args) {
    events.push('setActivity:' + String(args.length > 1 ? args[1] : args[0]));
    return origSetActivity.apply(this, args);
  };
  const papers = loadPapers(win, document);
  return { events, warns, document, byId, all, win, chat, papers };
}

// ============================================================
// 5. 断言
// ============================================================

let passed = 0;
const failures = [];

function ok(name, cond, extra) {
  if (cond) {
    passed += 1;
    console.log('  ✅ ' + name);
    return true;
  }
  const line = name + (extra ? ('　→ ' + extra) : '');
  failures.push(line);
  console.log('  ⛔ ' + line);
  return false;
}

// ── 读真文件 ──
let htmlSrc, chatSrc, papersSrc, projectContextSrc;
try {
  htmlSrc = readText(P_HTML);
  chatSrc = readText(P_CHAT);
  papersSrc = readText(P_PAPERS);
  projectContextSrc = readText(P_PROJECT_CONTEXT);
} catch (e) {
  console.log('⛔ 加载不了被测文件：' + (e && e.message ? e.message : e));
  console.log('   （请在仓库根目录运行；或用 RA_FRONT_ROOT 指到别处）');
  process.exit(2);
}

const parsed = MiniDom.parseHtml(htmlSrc);

// ══ 段 0：解析自证（防空过）══
console.log('=== 段 0：真 index.html 的解析结果（防空过）===');
const panelNames = parsed.panels.map((p) => p.name);
const wantPanels = ['chat', 'history', 'skills', 'files', 'workflows', 'proactive', 'papers', 'home', 'projects', 'reading', 'ideas', 'studio'];
ok('所有视图面板都在',
  wantPanels.every((n) => panelNames.indexOf(n) !== -1),
  '缺: ' + wantPanels.filter((n) => panelNames.indexOf(n) === -1).join(',') + '｜实到: ' + panelNames.join(','));
ok('解析出 ≥ 9 个活动栏按钮', parsed.buttons.length >= 9, '解析到 ' + parsed.buttons.length + ' 个');
const sidebar = htmlSrc.match(/<aside id="activity"[^>]*>[\s\S]*?<\/aside>/)?.[0] || '';
const overview = htmlSrc.match(/<aside id="workspace-overview"[^>]*>[\s\S]*?<\/aside>/)[0];
const overviewButtons = MiniDom.parseHtml(overview).buttons;
const sidebarButtons = MiniDom.parseHtml(sidebar).buttons;
const globalRoutes = [
  ['act-home', "setActivity('home')"],
  ['act-discovery', "ResearchShell.open('discovery')"],
  ['act-papers', 'Papers.openPanel()'],
  ['act-chat', "setActivity('chat')"],
  ['act-skills', "setActivity('skills')"],
];
for (const [id, onclick] of globalRoutes) {
  ok('侧栏全局入口 ' + id, (id === 'act-discovery' ? overviewButtons : sidebarButtons).some(button => button.id === id && button.onclick === onclick));
}
ok('项目区标题打开全部项目', /<button[^>]*id="act-projects"[^>]*onclick="setActivity\('projects'\)"/.test(sidebar));
ok('侧栏保留 GPU 与 Agent 入口', ['nav-studio-gpu', 'nav-studio-control'].every(id =>
  overviewButtons.some(button => button.id === id && button.onclick && button.cls.includes('shell-studio-btn'))));

const knowledgeTabs = [...htmlSrc.matchAll(/<nav class="kb-subtabs"[^>]*>([\s\S]*?)<\/nav>/g)];
ok('知识库两页均可往返文档与笔记、本地索引',
  knowledgeTabs.length === 2 && knowledgeTabs.every(([, tabs]) =>
    tabs.includes('onclick="Papers.openPanel()"') && tabs.includes('onclick="setActivity(\'files\')"')));
ok('对话内可展开和收起历史',
  /id="chat-history-expand-btn"[^>]*onclick="Chat\.toggleHistoryPane\?\.\(true\)"/.test(htmlSrc) &&
  /id="chat-history-collapse-btn"[^>]*onclick="Chat\.toggleHistoryPane\?\.\(\)"/.test(htmlSrc));

ok('项目树容器接入项目阶段点击', sidebar.includes('id="sidebar-projects-tree"') &&
  htmlSrc.includes('js/project-context.js') &&
  projectContextSrc.includes('data-pc-action="phase"') &&
  projectContextSrc.includes("case 'phase': return openPhase(projectId, phase)"));
const phaseRoutes = [
  ['overview', /ProjectWorkbench\.open\(projectId\)/],
  ['reading', /openResearchView\('reading'\)/],
  ['ideas', /openResearchView\('ideas'\)/],
  ['experiments', /CodeWorkbench\.open\(context\)[\s\S]*setActivity\?\.\('workflows'\)/],
  ['writing', /PaperStudio\?\.open\?\.\(context\)/],
  ['reports', /ProactiveClient\.openTab\('meeting', \{ projectId \}\)/],
];
for (const [phase, route] of phaseRoutes) {
  const branch = projectContextSrc.split(`case '${phase}':`)[1]?.split('case ')[0] || '';
  ok('项目树阶段入口 ' + phase, projectContextSrc.includes(`id: '${phase}'`) && route.test(branch));
}

// ══ 段 1：真 index.html 的接线事实 ══
console.log('=== 段 1：真 index.html 的接线事实 ===');
const papersPanels = parsed.panels.filter((p) => p.name === 'papers');
ok('data-view-panel="papers" 恰好一个', papersPanels.length === 1, '找到 ' + papersPanels.length + ' 个');
const papersPanel = papersPanels[0] || { id: '', cls: '' };
ok('论文库面板的 id 是 papers-panel', papersPanel.id === 'papers-panel', 'id=' + JSON.stringify(papersPanel.id));
ok('论文库面板出生带 hidden', MiniDom.hasClass({ className: papersPanel.cls }, 'hidden'), 'class=' + JSON.stringify(papersPanel.cls));
const actPapers = parsed.buttons.filter((b) => b.activity === 'papers');
ok('有一个 data-activity="papers" 的按钮', actPapers.length === 1, '找到 ' + actPapers.length + ' 个');
ok('📚 按钮的 onclick 调 Papers.openPanel()',
  !!actPapers[0] && /Papers\.openPanel\(\)/.test(actPapers[0].onclick),
  'onclick=' + JSON.stringify(actPapers[0] && actPapers[0].onclick));
const chatPanel = parsed.panels.filter((p) => p.name === 'chat')[0] || { id: '', cls: '' };
ok('聊天面板（#messages）出生**不带** hidden',
  !MiniDom.hasClass({ className: chatPanel.cls }, 'hidden'),
  'id=' + chatPanel.id + ' class=' + JSON.stringify(chatPanel.cls));

// ══ 段 2：真 chat.js 的行为 ══
console.log('=== 段 2：真 chat.js 的 setActivity 行为 ===');
const w = bootWorld(parsed, {});
ok('chat.js 挂出了 window.setActivity', typeof w.chat.setActivity === 'function');
ok('chat.js 挂出了 window.Chat', !!w.chat.Chat);

// ══ 段 3：真 papers.js::openPanel 的真链 ══
console.log('=== 段 3：真 papers.js 的 Papers.openPanel（真点击链）===');
ok('papers.js 挂出了 Papers.openPanel', typeof w.papers.openPanel === 'function');

let openErr = null;
try {
  w.papers.openPanel();
} catch (e) {
  openErr = e;
}
ok('Papers.openPanel() 不抛异常', !openErr, openErr ? String(openErr && openErr.stack || openErr) : '');

const papersEl = w.byId['papers-panel'];
ok('点一次之后论文库面板摘掉了 hidden',
  !!papersEl && !MiniDom.hasClass(papersEl, 'hidden'),
  'class=' + JSON.stringify(papersEl && papersEl.className));

const stillVisible = w.all
  .filter((e) => e.getAttribute('data-view-panel') && e.getAttribute('data-view-panel') !== 'papers')
  .filter((e) => !MiniDom.hasClass(e, 'hidden'))
  .map((e) => e.id || e.getAttribute('data-view-panel'));
ok('其它视图面板都被藏起来了', stillVisible.length === 0, '还亮着: ' + stillVisible.join(','));

const actives = w.all
  .filter((e) => MiniDom.hasClass(e, 'activity-btn') && MiniDom.hasClass(e, 'active'))
  .map((e) => e.id);
ok('active 只落在 📚 按钮上', actives.length === 1 && actives[0] === 'act-papers',
  'active 的是: ' + actives.join(','));

const actEvent = w.events.filter((e) => e.indexOf('event:activity-changed') === 0);
ok('派发了 activity-changed 事件且带上 name=papers',
  actEvent.indexOf('event:activity-changed/papers') !== -1,
  '事件: ' + actEvent.join(' | '));

const firstSet = w.events.indexOf('setActivity:papers');
const firstFetch = w.events.findIndex((e) => e.indexOf('fetch:') === 0);
ok('切视图发生在渲染（取数）之前',
  firstSet !== -1 && (firstFetch === -1 || firstSet < firstFetch),
  '事件序列: ' + w.events.slice(0, 6).join(' | '));

const listEl = w.byId['papers-list'];
const listHtml = listEl ? String(listEl.innerHTML || '') : '';
ok('面板内容真的渲染了（#papers-list 非空）',
  !!listEl && listHtml.length > 0,
  'innerHTML 长度=' + listHtml.length);
// 面板里装的是**论文库**（有搜索框）
// ⚠⚠ **这条断言钉的是「面板里**有**论文库」，不是钉「谁装的壳」** ——
//   壳有**三个**装入口：renderPapersPanel 里的 mountShell()、
//   paintLibrary() 的 freshShell 分支、loadLibrary() 首次同步 paintLibrary()。
//   ⇒ 删掉其中任意一个，面板照样有壳 ⇒ 「非空」这条不会红。
//   所以要证明它有牙齿，变异台得改**装壳那一行本身**
//   （`d.panelBody.innerHTML = shellHtml()` ⇒ 改成空串）。
//   这正是变异台在 2026-10-20 抓到的：M9 最初删的是 renderPapersPanel 里
//   那次 mountShell() ⇒ **没红** ⇒ 断言偏弱 ⇒ 改成钉「搜索框在不在」+ 改装壳行。
ok('面板里装的是**论文库**（带搜索框）',
  listHtml.indexOf('id="papers-search"') !== -1,
  listHtml.slice(0, 120));

// ══ 段 4：来回切换 ══
console.log('=== 段 4：来回切换是干净的 ===');
w.events.length = 0;
for (const v of ['history', 'papers', 'chat', 'papers', 'proactive', 'papers']) {
  w.win.setActivity(v);
}
const visible = w.all
  .filter((e) => e.getAttribute('data-view-panel') && e.getAttribute('data-view-panel') !== 'chat')
  .filter((e) => !MiniDom.hasClass(e, 'hidden'))
  .map((e) => e.id);
ok('来回切 6 次后只有论文库可见', visible.length === 1 && visible[0] === 'papers-panel',
  '可见: ' + visible.join(','));
const act2 = w.all.filter((e) => MiniDom.hasClass(e, 'activity-btn') && MiniDom.hasClass(e, 'active')).map((e) => e.id);
ok('来回切 6 次后只有 📚 是 active', act2.length === 1 && act2[0] === 'act-papers', 'active: ' + act2.join(','));

w.win.setActivity('papers');
ok('切到论文库时聊天消息区隐藏', MiniDom.hasClass(w.byId['messages'], 'hidden'),
  'class=' + JSON.stringify(w.byId['messages'] && w.byId['messages'].className));
w.win.setActivity('chat');
ok('切回聊天后消息区重新可见', !MiniDom.hasClass(w.byId['messages'], 'hidden'),
  'class=' + JSON.stringify(w.byId['messages'] && w.byId['messages'].className));
ok('切回聊天后论文库面板藏起来', MiniDom.hasClass(w.byId['papers-panel'], 'hidden'),
  'class=' + JSON.stringify(w.byId['papers-panel'] && w.byId['papers-panel'].className));

// ══ 段 5：未知视图要兜底，不能把界面全藏掉 ══
console.log('=== 段 5：未知视图的兜底 ===');
const w2 = bootWorld(parsed, {});
w2.win.setActivity('papers');
w2.win.setActivity('no-such-view');
ok('退回后论文库面板重新藏起来', MiniDom.hasClass(w2.byId['papers-panel'], 'hidden'),
  'class=' + JSON.stringify(w2.byId['papers-panel'] && w2.byId['papers-panel'].className));
ok('退回后聊天消息区可见', !MiniDom.hasClass(w2.byId['messages'], 'hidden'),
  'class=' + JSON.stringify(w2.byId['messages'] && w2.byId['messages'].className));
ok('退回后聊天输入区可见', !MiniDom.hasClass(w2.byId['composer'], 'hidden'),
  'class=' + JSON.stringify(w2.byId['composer'] && w2.byId['composer'].className));
const toastTexts = [];
(function collect(n) {
  (n.children || []).forEach((c) => { toastTexts.push(String(c.textContent || '')); collect(c); });
})(w2.document.body);
ok('兜底时给用户留了提示（不是静默）',
  toastTexts.some((t) => t.indexOf('不存在') !== -1 || t.indexOf('退回') !== -1),
  'toast: ' + JSON.stringify(toastTexts));

// ══ 段 6：负控 —— 面板不在时，界面不能被全藏掉 ══
console.log('=== 段 6：负控（论文库面板整个不存在时）===');
const w3 = bootWorld(parsed, { dropPanel: 'papers' });
ok('负控前提：假 DOM 里确实没有论文库面板',
  !w3.byId['papers-panel'] && !w3.all.some((e) => e.getAttribute('data-view-panel') === 'papers'));
let openErr3 = null;
try {
  w3.papers.openPanel();
} catch (e) {
  openErr3 = e;
}
ok('负控下 openPanel() 也不抛异常', !openErr3, openErr3 ? String(openErr3) : '');
ok('负控下聊天消息区仍然可见（界面没被全藏掉）',
  !!w3.byId['messages'] && !MiniDom.hasClass(w3.byId['messages'], 'hidden'),
  'class=' + JSON.stringify(w3.byId['messages'] && w3.byId['messages'].className));
const toast3 = [];
(function collect3(n) {
  (n.children || []).forEach((c) => { toast3.push(String(c.textContent || '')); collect3(c); });
})(w3.document.body);
ok('负控下给出了「视图不存在」的提示',
  toast3.some((t) => t.indexOf('不存在') !== -1 || t.indexOf('退回') !== -1),
  'toast: ' + JSON.stringify(toast3));

// ============================================================
console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  throw new Error('view_switch: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');
console.log('');
console.log('注意:本文件测的是 classList 操作与调用顺序是否真的发生。');
console.log('「CSS 真的把它显示出来」node 与 JXA 都测不了，仍需真浏览器点一次。');
