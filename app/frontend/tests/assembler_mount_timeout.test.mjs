#!/usr/bin/env node
// app/frontend/tests/assembler_mount_timeout.test.mjs
//
// 被测对象：app/frontend/js/assembler.js 的**装配后启动链**
// （更新检查 / 环境健康徽章 / 首次引导 / Profile 徽章 由 bootAfterMount 驱动）。
//
// 为什么钉（真机实测 + 本文件可独立复现）
//   真机现象：环境健康徽章**永远**停在「… 环境检查中」，
//   点开也没有明细，而 `/api/health` 明明 200、返回 4 项检查。
//   往 assembler.js 里插探针打出来的链条是：
//
//     PROBE_ASM readyState=interactive 直接 assemble()
//     [assembler] 白名单模式，只挂载: onboarding, settings, ...
//     PROBE_ASM mount start onboarding
//     PROBE_ASM mount done  onboarding -> true
//     PROBE_ASM mount start settings
//     PROBE_ASM mount done  settings -> true
//     PROBE_ASM mount start settings-shortcuts
//     <—— 永远没有下一条 done，也没有 unhandledrejection
//
//   根因：`mountAllComponents()` 是**串行**的 `for (…) await mountComponent(…)`，
//   而 `assemble()` 是 `await mountAllComponents(); await bootAfterMount(mounted);`。
//   一次 `fetch` 既不 resolve 也不 reject ⇒ 挂载永不返回 ⇒
//   **bootAfterMount 整段不会发生** ⇒ 健康徽章、引导、更新检查全都不跑，
//   而页面上没有任何报错。
//
//   这不是「慢」，是**静默地永久停住**。和 papers.js 那次
//   「响应算对了却被 gate 丢掉」同族：算对了、投递缺。
//
// 装置说明
//   用 node:vm **真执行 assembler.js**（不是抄一份逻辑），
//   把 fetch 换成永不 resolve 的 Promise，然后断言 mountAll() 仍会返回。
//   装置只需要撑到 fetch 那一行：卡住的 fetch 正好让代码走不到
//   `<template>` 解析，所以不需要真的 HTML 解析器。
//
// 运行：node app/frontend/tests/assembler_mount_timeout.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'assembler.js'), 'utf8');

/** MOUNT_TIMEOUT_MS 的实测值（从源码读，改阈值时这里会跟着对） */
function declaredTimeoutMs() {
  const m = SRC.match(/var\s+MOUNT_TIMEOUT_MS\s*=\s*(\d+)/);
  assert.ok(m, 'assembler.js 里没有 MOUNT_TIMEOUT_MS —— 超时上限不见了');
  return Number(m[1]);
}

/**
 * 剥掉注释，只留代码。
 *
 * ⚠ 为什么必须剥（本文件踩过）：修 `resp.text()` 缺口时，我在源码里加了一段
 *   解释「原来 clearTimeout 写在 fetch 的 finally 里」的注释 —— 而守这条缺口的
 *   判据正是 `doesNotMatch(/clearTimeout/)`。于是**注释里的反例被判成违规代码**，
 *   修好的源码一直判红。与「文档里的否定句被判成违规」是同一个病：
 *   判据必须分得清「代码这么写」和「文字里提到这么写」。
 */
const SRC_CODE = SRC
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .split('\n')
  .map((l) => l.replace(/(^|[^:'"`\\])\/\/.*$/, '$1'))
  .join('\n');

/**
 * 装一个 assembler.js：白名单只留 1 个组件，fetch 由调用方给。
 *
 * @param {object} opts
 * @param {Function} opts.fetch     假 fetch（必须**遵守 AbortSignal 契约**）
 * @param {string[]} [opts.only]    白名单
 * @param {object} [opts.fetchOpts] fetch 收到的第二个参数
 */
function loadAssemblerWith({ fetch: fetchImpl, only = ['settings'] }) {
  const warns = [];
  const logs = [];
  const noop = () => {};
  const el = () => ({
    style: {}, dataset: {}, setAttribute: noop, getAttribute: () => null,
    appendChild: noop, removeChild: noop, querySelector: () => null,
    querySelectorAll: () => [], firstChild: null, children: [],
  });
  const doc = {
    readyState: 'loading',
    body: el(),
    documentElement: el(),
    // mountComponent 的 target 探测：有就返回，组件才会走到 fetch 那一行
    querySelector: () => el(),
    querySelectorAll: () => [],
    getElementById: () => el(),
    addEventListener: noop,
    createElement: () => el(),
  };
  const win = {
    document: doc,
    location: { hash: '', href: 'http://x/' },
    addEventListener: noop, removeEventListener: noop,
    fetch: fetchImpl,
    setTimeout, clearTimeout,
    AbortController,
    Promise, JSON, Array, Object, Error, RegExp, console: {
      log: (m) => logs.push(String(m)),
      warn: (m) => warns.push(String(m)),
      error: (m) => warns.push('ERR ' + String(m)),
    },
  };
  win.window = win; win.self = win; win.globalThis = win;
  // 白名单压到 1 个：判据要快，而白名单越短越不容易被别的组件掩盖
  win.RA_MOUNT_ONLY = only;
  vm.runInContext(SRC, ensureUtilInContext(vm.createContext(win)), { filename: 'assembler.js' });
  return { win, warns, logs };
}

/** 假响应：遵守 signal —— 真 fetch 被 abort() 时 text() 会 reject 一个 AbortError */
function textThatStallsUntilAbort(signal) {
  return () => new Promise((_res, rej) => {
    if (signal) {
      signal.addEventListener('abort', () => {
        const e = new Error('The operation was aborted.');
        e.name = 'AbortError';
        rej(e);
      });
    }
  });
}

/**
 * 装一个 assembler.js：fetch 永远不返回，document 处于 readyState='loading'
 * （这样文件末尾只会注册 DOMContentLoaded 监听、不会自动跑），
 * 白名单压到 1 个组件，把观测窗口缩到最短。
 */
function loadAssemblerWithHangingFetch() {
  return loadAssemblerWith({
    // 永不 resolve、也永不主动 reject —— 复现真机上那次静默停住。
    // ⚠ 但必须**遵守 AbortSignal 契约**：真 fetch 被 abort() 时会 reject 一个
    //   AbortError，一个「无视 signal」的假 fetch 会让超时分支永远进不去 ——
    //   那是装置不忠实于平台，会把好代码判成坏的（本文件第一版就栽在这）。
    fetch: (url, opts) => new Promise((_res, rej) => {
      if (opts && opts.signal) {
        opts.signal.addEventListener('abort', () => {
          const e = new Error('The operation was aborted.');
          e.name = 'AbortError';
          rej(e);
        });
      }
    }),
  });
}

/**
 * 装一个 assembler.js：**响应头已经回来、正文流卡住**。
 *
 * 这一形态和「fetch 本身不返回」是两回事，但对用户是同一个症状：
 * 串行挂载循环停在原地，bootAfterMount 整段不跑，页面上零报错。
 * 原来 assembler.js 的 clearTimeout 写在 fetch 的 finally 里、
 * `resp.text()` 在它之后，于是这一段**没有任何兜底**。
 */
function loadAssemblerWithStalledBody() {
  return loadAssemblerWith({
    fetch: (url, opts) => Promise.resolve({
      ok: true,
      status: 200,
      text: textThatStallsUntilAbort(opts && opts.signal),
    }),
  });
}

test('fetch 永不返回时，mountAll 仍必须在超时后返回（而不是永久停住）', async (t) => {
  const ms = declaredTimeoutMs();
  const { win } = loadAssemblerWithHangingFetch();
  const RA = win.RAAssembler;
  assert.ok(RA && typeof RA.mountAll === 'function',
    'assembler.js 没有挂出 window.RAAssembler —— 装置失效');

  // 装置自己的兜底：不给这个 timeout，变异态会真的挂死而不是判红
  const started = Date.now();
  const mounted = await Promise.race([
    RA.mountAll(),
    new Promise((_, rej) => setTimeout(
      () => rej(new Error(`mountAll 超过 ${ms + 8000}ms 仍未返回 —— 又是静默停住`)),
      ms + 8000)),
  ]).catch((e) => e);

  assert.ok(!(mounted instanceof Error),
    '挂载在超时后没有返回：' + mounted.message);
  assert.ok(Date.now() - started >= Math.floor(ms * 0.8),
    `只花了不到 ${ms}ms 就返回了 —— 那不是超时兜底生效，是这个用例没打在点上`);
  assert.ok(Array.isArray(mounted) && mounted.length === 0,
    '挂不上的组件应当被记成失败（空数组），不是被算成成功：' + JSON.stringify(mounted));
});

test('正文流卡住时（响应头已回），mountAll 仍必须在超时后返回', async () => {
  const ms = declaredTimeoutMs();
  const { win } = loadAssemblerWithStalledBody();
  const RA = win.RAAssembler;
  assert.ok(RA && typeof RA.mountAll === 'function',
    'assembler.js 没有挂出 window.RAAssembler —— 装置失效');

  const started = Date.now();
  const mounted = await Promise.race([
    RA.mountAll(),
    new Promise((_, rej) => setTimeout(
      () => rej(new Error(`mountAll 超过 ${ms + 8000}ms 仍未返回 —— 正文流卡住时又变回静默停住`)),
      ms + 8000)),
  ]).catch((e) => e);

  assert.ok(!(mounted instanceof Error),
    '响应头已回来、正文流卡住时，挂载没有在超时后返回：' + mounted.message);
  assert.ok(Date.now() - started >= Math.floor(ms * 0.8),
    `只花了不到 ${ms}ms 就返回了 —— 那不是超时兜底生效，是这个用例没打在点上`);
  assert.ok(Array.isArray(mounted) && mounted.length === 0,
    '读不完正文的组件应当被记成失败（空数组），不是被算成成功：' + JSON.stringify(mounted));
});

test('正文流卡住也必须 warn（不能一声不吭）', () => {
  const ms = declaredTimeoutMs();
  const { win, warns } = loadAssemblerWithStalledBody();
  return win.RAAssembler.mountAll().then(() => {
    const hit = warns.filter((w) => /加载超时/.test(w));
    assert.ok(hit.length > 0,
      '正文流卡住了却一声不吭 —— 和 fetch 不返回一样会静默停住：' + JSON.stringify(warns));
    assert.ok(hit[0].includes('settings'), '告警里没有组件名：' + hit[0]);
  });
});

test('超时时必须把失败说出来（warn 里带组件名与上限）', () => {
  const ms = declaredTimeoutMs();
  const { win, warns } = loadAssemblerWithHangingFetch();
  // 与上一条同一个装置：跑满一个上限
  return win.RAAssembler.mountAll().then(() => {
    const hit = warns.filter((w) => /加载超时/.test(w));
    assert.ok(hit.length > 0, '超时了却一声不吭 —— 又变回静默停住：' + JSON.stringify(warns));
    assert.ok(hit[0].includes('settings'), '告警里没有组件名：' + hit[0]);
    assert.ok(hit[0].includes(String(ms)), '告警里没有说上限是多少：' + hit[0]);
    assert.ok(/不.{0,4}中断/.test(hit[0]),
      '告警没说清楚「跳过它但不动摇后面的启动动作」：' + hit[0]);
  });
});

test('超时上限不许小到会误伤正常加载', () => {
  const ms = declaredTimeoutMs();
  // 实测本地静态文件的挂载耗时是 16–37ms（真机 console 时间戳）
  assert.ok(ms >= 2000,
    `上限只有 ${ms}ms —— 真实加载只要几十毫秒，但慢盘/冷启动可能上秒，` +
    '太紧会把「慢」误判成「坏」，而那个降级分支会静默跳过组件');
});

test('fetch 必须真的带上 abort signal（光设 setTimeout 不会中断挂起的请求）', () => {
  // 这条是**源码形态**：装置里 fetch 是假的，只能验「signal 真的被传下去了」，
  // 真正「超时会中断」由上面那条真执行的用例兜住。
  const body = SRC_CODE.slice(SRC_CODE.indexOf('async function mountComponent'));
  // ⚠ 锚点用 `await resp.text()`，不要带 `var` —— 源码里把它挪进 try 时
  //   `var` 没了，旧锚点会 indexOf 返 -1，slice(0, -1) 把范围悄悄放大成
  //   「几乎整段」，断言于是**恒真**：判据自己退化了却看不出来。
  const cut = body.indexOf('await resp.text()');
  assert.ok(cut > 0, 'mountComponent 里找不到 await resp.text() —— 锚点失效了');
  const fetchBlock = body.slice(0, cut);
  assert.ok(/signal\s*:\s*ctrl\s*\?\s*ctrl\.signal/.test(fetchBlock),
    'fetch 没带 signal —— setTimeout 只会把 timedOut 置真并 abort，' +
    '而没有 signal 时 fetch 仍然挂着，超时分支永远进不去');
  assert.ok(/AbortController/.test(fetchBlock), '没有用 AbortController');
});

test('读正文的 await 必须在超时窗口内（不能在 clearTimeout 之后）', () => {
  // 结构断言：围住 `await resp.text()` 的那个 try，到 text() 之间
  // **不许出现 clearTimeout**。
  //
  // 原实现把 clearTimeout 放在 fetch 的 finally 里、`resp.text()` 写在它之后，
  // 于是「响应头已回、正文流卡住」这一段完全没有兜底 —— 与「fetch 不返回」
  // 同一种静默停住，页面上一个错都不报。
  // 行为层的证据是上面「正文卡住」那条真执行用例；这条钉住它不会被改回去。
  const body = SRC_CODE.slice(SRC_CODE.indexOf('async function mountComponent'));
  const cut = body.indexOf('await resp.text()');
  assert.ok(cut > 0, 'mountComponent 里找不到 await resp.text()');
  const tryStart = body.lastIndexOf('try {', cut);
  assert.ok(tryStart > 0, 'text() 之前找不到对应的 try —— 锚点失效了');
  const guarded = body.slice(tryStart, cut);
  assert.doesNotMatch(guarded, /clearTimeout/,
    'text() 之前就 clearTimeout 了 —— 正文流卡住时没有任何兜底，' +
    '会退回「静默地永久停住」：健康徽章永远停在「… 环境检查中」');
  assert.ok(guarded.includes('await fetch('),
    'try 里没有 fetch —— 装置锚点找错了 try，判据没打在点上');
});
