#!/usr/bin/env node
// app/frontend/tests/proactive_papers_seam.test.mjs
//
// 被测对象：**③「今天新来了什么」的状态契约** —— 真后端载荷 → 真前端文案。
//
// ## 这条判据钉的是什么
// ⚠ 界面四件事第 ③ 件最容易骗人的地方是**空态**：
//   「**没扫过**」与「**扫过但没有新论文**」在界面上都是「没有论文」，
//   混了就是**假绿灯** —— 用户以为「我订的方向今天没更新」，
//   真相是「**系统从来没跑过**」。
//   ⇒ 本文件要求：这两种情况**必须**是两种文案，
//   而且**只有**「扫过但没新论文」那一种可以出现「已扫过，没有新论文」。
//
// ## 载荷从哪来
// ⚖ 夹具是**真后端函数 `daily_papers.alerts_payload()` 的产出**（⛔ 不是手写）：
//   `tests/app/backend/test_proactive_papers_status_contract.py` 既生成它们，
//   又**重新生成一遍并逐条比对** ⇒ 后端一改，夹具当场红 ⇒ 缝不会悄悄烂掉。
//   后端把 6 种存量 status（ok / no_new / error / paused / no_subscription /
//   stopped）压成 4 种顶层 status（never_scanned / ok / degraded / error）。
//
// ## 为什么本文件是**同步**的
// ⚠⚠ JXA（`osascript -l JavaScript`）**无法**把异步判据判红：
//   · `exit` 未定义；回调里抛错 ⇒ 退出码仍是 0（实测）
//   · NSRunLoop 自旋**不会**抽干 JSC 的微任务（实测 `done=false`）
// ⇒ 判据必须**同步**跑完，失败才能变成**非零退出码**。
//   所以这里调用的是**导出的纯函数** `ProactiveClient.papersEmptyHtml`
//   （`proactive-client.js` 里它不读 DOM、不发请求）——
//   与 `papers.js` 导出 `allNotesHtml` 是同一个做法。
// ⚖ **异步那条路**（真面板渲染成 DOM）由 `proactive_papers_truth.test.mjs`
//   在 CI 的 node 上覆盖；本文件补的是「**载荷 → 文案**」这道缝。
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑
// ⛔ 不许 `import.meta` / `export` / 顶层 `await`；import 必须是**单行**。
//   `tests/repo_hygiene/test_frontend_e2e_is_runnable.py` 盯着这三条。
//
// ## 路径口径
// 相对**仓库根目录**（`make test-frontend` 在根目录跑）。
// ⚖ `RA_FRONT_ROOT` 可改（变异台用它把源码换到临时目录）。

import { readFileSync } from 'node:fs';
import './helpers/mini-dom.mjs';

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
const P_CLIENT = FRONT_ROOT + '/app/frontend/js/proactive-client.js';
const FIXDIR = FRONT_ROOT + '/app/frontend/tests/fixtures';

function readText(p) { return String(readFileSync(p, 'utf8')); }
function readJson(p) { return JSON.parse(readText(p)); }
function plain(html) { return String(html || '').replace(/<[^>]*>/g, ''); }

// ============================================================
// 装置：把真 proactive-client.js 装进一个假全局
// ============================================================

/**
 * ⚠ `proactive-client.js` 是 IIFE，**不接参数** ⇒ 它读的是**全局** `window` /
 *   `document` ⇒ 装置必须先把全局换掉。
 * ⚠ 装载期它只做 `document.addEventListener('DOMContentLoaded', …)`（注册点击委托）
 *   ⇒ 装置的 `addEventListener` 是空实现 ⇒ 不会自动跑任何东西。
 */
function loadClient() {
  const doc = MiniDom.makeDocument([]).document;
  const win = {
    document: doc,
    console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
    fetch() { return new Promise(function () { /* 不联网 */ }); },
    setTimeout() { return 0; }, clearTimeout() {},
    setInterval() { return 0; }, clearInterval() {},
    requestAnimationFrame() { return 0; }, cancelAnimationFrame() {},
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    navigator: { userAgent: 'node', language: 'zh-CN' },
    location: { href: 'http://127.0.0.1/' },
    addEventListener() {}, removeEventListener() {},
    matchMedia() { return { matches: false, addEventListener() {} }; },
    dispatchEvent() { return true; },
  };
  win.window = win;
  win.self = win;
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.fetch = win.fetch;
  globalThis.setTimeout = win.setTimeout;
  globalThis.clearTimeout = win.clearTimeout;
  globalThis.setInterval = win.setInterval;
  globalThis.clearInterval = win.clearInterval;
  globalThis.CustomEvent = class {
    constructor(type, init) { this.type = String(type); this.detail = (init && init.detail) || null; }
  };
  (0, eval)(readText(P_UTIL));
  (0, eval)(readText(P_CLIENT));
  if (!win.ProactiveClient) throw new Error('proactive-client.js 没有挂出 window.ProactiveClient');
  return { win, src: readText(P_CLIENT) };
}

// ============================================================
// 断言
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

const loaded = loadClient();
const PC = loaded.win.ProactiveClient;

console.log('=== 段 0：装置与夹具自证（防空过）===');
ok('proactive-client.js 挂出了 ProactiveClient', !!PC);
ok('ProactiveClient 导出了 papersEmptyHtml（纯函数）', typeof PC.papersEmptyHtml === 'function',
  'typeof = ' + typeof PC.papersEmptyHtml);
ok('papersEmptyHtml 不依赖 DOM（空载荷也能出文案）',
  typeof PC.papersEmptyHtml === 'function' && PC.papersEmptyHtml({}).length > 0);

// 真响应夹具：必须是**真论文**，不是占位
const realFix = readJson(FIXDIR + '/proactive_papers_real.json');
ok('真响应夹具里有论文', Array.isArray(realFix.alerts) && realFix.alerts.length > 0,
  'alerts = ' + (realFix.alerts || []).length);
ok('真响应夹具的每篇都有 id 与标题',
  (realFix.alerts || []).every((a) => a && a.id && a.title),
  JSON.stringify((realFix.alerts || []).map((a) => a && a.id)));
ok('真响应夹具的 reading_status 是 ok', realFix.reading_status === 'ok',
  'reading_status = ' + JSON.stringify(realFix.reading_status));

// 接线：空态渲染器必须**真的被**面板用着（导出了 ≠ 被调用）
const src = loaded.src;
const fnAt = src.indexOf('function _renderPapers');
const callAt = src.indexOf('_papersEmptyHtml(data)', fnAt >= 0 ? fnAt : 0);
ok('_renderPapers 里调的是 _papersEmptyHtml(data)',
  fnAt >= 0 && callAt > fnAt,
  'function _renderPapers @' + fnAt + ' · 调用 @' + callAt);

// ── 段 1：每种状态各自该说什么 ──────────────────────────────
console.log('=== 段 1：七种状态 → 七种文案 ===');
const CASES = [
  {
    file: 'proactive_papers_never_scanned.json', label: '没扫过',
    must: ['还没跑过每日论文扫描'], mustNot: ['已扫过'],
  },
  {
    file: 'proactive_papers_no_new.json', label: '扫过但没新论文',
    must: ['已扫过，没有新论文'], mustNot: ['还没跑过'],
  },
  {
    file: 'proactive_papers_error.json', label: '扫描失败',
    must: ['每日论文扫描失败'], mustNot: ['已扫过'],
  },
  {
    file: 'proactive_papers_paused.json', label: '订阅全暂停',
    must: ['已暂停'], mustNot: ['已扫过'],
  },
  {
    file: 'proactive_papers_no_subscription.json', label: '没有订阅',
    must: ['还没有任何论文订阅'], mustNot: ['已扫过'],
  },
  {
    file: 'proactive_papers_stopped.json', label: '提前停止',
    must: ['已停止'], mustNot: ['已扫过'],
  },
  {
    file: 'proactive_papers_unknown_top.json', label: '前端不认识的状态',
    must: ['不能当作没有新论文'], mustNot: ['已扫过'],
  },
];

const rendered = {};
for (const c of CASES) {
  const data = readJson(FIXDIR + '/' + c.file);
  const text = plain(PC.papersEmptyHtml(data));
  rendered[c.label] = text;
  ok(c.label + '｜说的是该说的', c.must.every((m) => text.indexOf(m) !== -1),
    '期望含 ' + JSON.stringify(c.must) + '　实际：' + text.slice(0, 120));
  ok(c.label + '｜不得说成别的', c.mustNot.every((m) => text.indexOf(m) === -1),
    '不得含 ' + JSON.stringify(c.mustNot) + '　实际：' + text.slice(0, 120));
}

// ── 段 2：跨状态不变量（这才是这条判据的主句）────────────────
console.log('=== 段 2：跨状态不变量 ===');
const claim = '已扫过，没有新论文';
const claimers = Object.keys(rendered).filter((k) => rendered[k].indexOf(claim) !== -1);
ok('「已扫过，没有新论文」只允许出现在「扫过但没新论文」那一种',
  claimers.length === 1 && claimers[0] === '扫过但没新论文',
  '出现于: ' + JSON.stringify(claimers));

const notScanned = Object.keys(rendered).filter((k) => rendered[k].indexOf('还没跑过') !== -1);
ok('「还没跑过」只允许出现在「没扫过」那一种',
  notScanned.length === 1 && notScanned[0] === '没扫过',
  '出现于: ' + JSON.stringify(notScanned));

const labels = Object.keys(rendered);
const dup = [];
for (let i = 0; i < labels.length; i++) {
  for (let j = i + 1; j < labels.length; j++) {
    if (rendered[labels[i]] === rendered[labels[j]]) dup.push(labels[i] + ' ≡ ' + labels[j]);
  }
}
ok('七种状态的文案两两不同（不许把几种情况说成同一句话）', dup.length === 0, JSON.stringify(dup));

ok('「没扫过」与「扫过但没新论文」是两段不同的文案',
  rendered['没扫过'] !== rendered['扫过但没新论文']);

// ============================================================
console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  console.log('');
  console.log('各状态实际文案：');
  for (const k of labels) console.log('   ' + k + '：' + rendered[k]);
  throw new Error('proactive_papers_seam: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');
