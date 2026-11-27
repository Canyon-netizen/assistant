/**
 * app/frontend/tests/fetch_timeout.test.mjs
 *   —— 共享超时 `fetchWithTimeout` + designer 两处接线
 *
 * ## 为什么要有它
 *
 * 2026-10-07 实测：`/api/design/vote` 的**墙钟是 39.8 秒**（n=3，本机真打），
 * 而 `designer-client.js` 的两个 fetch 都**没有超时** ⇒ 后端不回时
 * Promise 永远挂着、spinner 永远转着 ⇒ **「还在跑」与「后端死了」
 * 在界面上是同一个形状**。用户没法判断该不该等、该不该重试；
 * 盲目重试会让两次生成叠在一起。
 *
 * ## 三条边界
 *
 *  ① **超时 ≠ 失败。** `abort()` 只让前端不再等，后端那个请求照样跑完、
 *     照样可能落库。说成「失败」会让用户立刻重试。
 *  ② **超时要单独成为一个标志位**，而不是塞进 error 字符串里 ——
 *     否则调用方只能靠 `includes('超时')` 这种字符串匹配，
 *     改一次文案就断一次（判据自己踩过：把文案钉进断言的判据，
 *     改写时会失效）。
 *  ③ **`util.js` 的头注释写着「唯一实现，必须最先加载」。**
 *     本文件顺带钉住它对超时这件事**也**真的是唯一实现 ——
 *     否则「唯一实现」只是一句会在下一次改动时悄悄失效的注释。
 *
 * 运行: node app/frontend/tests/fetch_timeout.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {harness as designerHarness, result as designResult} from './helpers/designer-harness.mjs';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const JS = path.join(HERE, '..', 'js');
const UTIL = fs.readFileSync(path.join(JS, 'util.js'), 'utf8');
const DESIGNER = fs.readFileSync(path.join(JS, 'designer-client.js'), 'utf8');

function stripComments(src) {
  let out = '', inStr = null, esc = false, inLine = false, inBlock = false;
  for (let i = 0; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (inLine) { if (c === '\n') { inLine = false; out += c; } continue; }
    if (inBlock) {
      if (c === '*' && n === '/') { inBlock = false; i++; }
      else if (c === '\n') out += '\n';
      continue;
    }
    if (inStr) {
      out += c;
      if (esc) esc = false; else if (c === '\\') esc = true;
      else if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') { inStr = c; out += c; continue; }
    if (c === '/' && n === '/') { inLine = true; i++; continue; }
    if (c === '/' && n === '*') { inBlock = true; i++; continue; }
    out += c;
  }
  return out;
}
const UTIL_BARE = stripComments(UTIL);
const DESIGNER_BARE = stripComments(DESIGNER);

// ───────────────────── 真的把 util.js 跑起来 ─────────────────────

function loadUtil(fetchImpl) {
  const ctx = {
    fetch: fetchImpl,
    AbortController, setTimeout, clearTimeout, console,
    document: { documentElement: {} }, getComputedStyle: () => ({ getPropertyValue: () => '' }),
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(UTIL + '\n;globalThis.__p = { fetchWithTimeout };', ctx);
  return ctx.__p;
}

test('正常路径：拿到信封且超时标志为 false', async () => {
  const { fetchWithTimeout } = loadUtil(async () => ({
    ok: true, status: 200, json: async () => ({ status: 'ok', proposals: [1, 2] }),
  }));
  const r = await fetchWithTimeout('/api/design/vote', {});
  assert.equal(r.ok, true);
  assert.equal(r.timedOut, false);
  assert.deepEqual(r.data.proposals, [1, 2]);
});

test('⚠ 超时必须被单独标出来（timedOut=true），不是塞进 error 字符串', async () => {
  const { fetchWithTimeout } = loadUtil(async () => {
    const e = new Error('The operation was aborted');
    e.name = 'AbortError';
    throw e;
  });
  const r = await fetchWithTimeout('/api/design/vote', {}, 10);
  assert.equal(r.ok, false);
  assert.equal(r.timedOut, true,
    '超时没有被标成 timedOut ⇒ 调用方只能靠字符串匹配判断，'
    + '而改一次文案就会断一次');
  assert.match(r.error, /等\s*着\s*\d+|还没回/, r.error);
});

test('网络失败与超时必须能区分开', async () => {
  const { fetchWithTimeout } = loadUtil(async () => { throw new Error('Failed to fetch'); });
  const r = await fetchWithTimeout('/api/design/vote', {}, 5000);
  assert.equal(r.timedOut, false, '网络失败被误标成超时 ⇒ 用户会以为后端还在算');
  assert.match(r.error, /连不上后端/, r.error);
});

test('网关返回 HTML 错误页时必须说「不是合法 JSON」而不是崩', async () => {
  const { fetchWithTimeout } = loadUtil(async () => ({
    ok: true, status: 200, json: async () => { throw new Error('Unexpected token <'); },
  }));
  const r = await fetchWithTimeout('/api/design/vote', {});
  assert.equal(r.ok, false);
  assert.match(r.error, /不是合法 JSON/);
});

test('HTTP 4xx/5xx 要带上真实状态码与原因', async () => {
  const { fetchWithTimeout } = loadUtil(async () => ({
    ok: false, status: 503, json: async () => ({ error: '模型服务不可用' }),
  }));
  const r = await fetchWithTimeout('/api/design/vote', {});
  assert.equal(r.ok, false);
  assert.equal(r.httpStatus, 503);
  assert.match(r.error, /模型服务不可用/);
});

test('abort 用的 signal 必须真的挂到 init 上（不然超时形同虚设）', async () => {
  let got = null;
  const { fetchWithTimeout } = loadUtil(async (_u, init) => {
    got = init;
    return { ok: true, status: 200, json: async () => ({}) };
  });
  await fetchWithTimeout('/x', { method: 'POST', timeout: 123 }, 999);
  assert.ok(got && got.signal,
    'signal 没挂上去 ⇒ setTimeout 调 abort 也不会真的中断');
  assert.equal(got.method, 'POST');
  assert.equal(got.timeout, undefined,
    '把 timeout 原样传给了 fetch —— 它不是 fetch 的选项，会被忽略');
});

// ───────────────────── designer 的接线 ─────────────────────

// C-041-3 增加历史/详情两个 GET；按实际操作验证，去掉只认两个调用点的结构断言。
test('designer 的四种请求均走共享有界超时', async () => {
  assert.ok(!/\bfetch\s*\(/.test(DESIGNER_BARE));
  const h=await designerHarness(async req=>({ok:true,data:req.url.includes('/history')?{status:'ok',runs:[],next_cursor:null}:designResult()}));
  await h.designer.run('超时接线验证');await h.designer.loadHistory();await h.designer.openRun('a'.repeat(32));
  const select=h.messages.querySelector('.dc-rating');select.value='3';await select.emit('change');
  assert.deepEqual(h.requests.map(r=>r.budget),[180000,20000,20000,20000]);
});

test('生成超时不能冒充失败，指向可读取的历史', async () => {
  const h=await designerHarness(async()=>({ok:false,timedOut:true}));await h.designer.run('请求');
  assert.match(h.messages.textContent,/后端可能仍在生成/);assert.match(h.messages.textContent,/设计历史/);
  assert.doesNotMatch(h.messages.textContent,/生成失败/);
});

test('反馈超时是未确认保存，不报伪成功，也不毁掉候选', async () => {
  const h=await designerHarness(async()=>({ok:false,timedOut:true}));h.designer._renderProposals(designResult());
  const select=h.messages.querySelector('.dc-rating');select.value='3';await select.emit('change');
  assert.match(h.messages.textContent,/未确认保存/);assert.match(h.messages.textContent,/只有实际生成/);
  assert.equal(select.value,'0');assert.ok(h.toasts.every(x=>!x[0].includes('已保存')));
});

test('超时预算要比实测耗时高一个量级（别再写「最多 8 秒」那种承诺）', () => {
  // 实测 n=3 墙钟 39.8 秒。
  const m = DESIGNER_BARE.match(/fetchWithTimeout\([\s\S]{0,400}?,\s*(\d{4,})\s*\)/);
  assert.ok(m, '投票调用没有显式预算');
  const ms = Number(m[1]);
  assert.ok(ms >= 120000,
    `投票超时只有 ${ms}ms，比实测 39.8 秒只多 ${(ms / 39800).toFixed(1)} 倍 `
    + '⇒ 慢一点的机器上会误报超时，用户重试 ⇒ 两次生成叠在一起');
});

// ───────────────────── 「唯一实现」这句话本身 ─────────────────────

test('util.js 声明自己是「唯一实现」，那超时就别再有第二份', () => {
  assert.match(UTIL, /唯一实现，必须最先加载/,
    'util.js 不再声明「唯一实现」—— 那条约定已经作废了吗？');
  const 别处 = fs.readdirSync(JS)
    .filter((f) => f.endsWith('.js') && f !== 'util.js')
    .filter((f) => /async\s+function\s+\w*[tT]imeout|new AbortController\(\)/.test(
      fs.readFileSync(path.join(JS, f), 'utf8')))
    .map((f) => f);
  // 这些是**各页面自己的**超时（挂载、查询、刷新），不是共享的 HTTP 超时，
  // 语义不同、不算违反「唯一实现」。这里只钉住：designer 不许自己造一份。
  assert.ok(!别处.includes('designer-client.js'),
    'designer-client.js 又自己造了一份超时 —— util.js 说自己是唯一实现');
});