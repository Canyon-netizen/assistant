/**
 * app/frontend/tests/_load_papers.mjs
 *
 * **共享装置**：在 `node:vm` 里真执行整个 `app/frontend/js/papers.js`，
 * 拿到它导出的全部纯函数。
 *
 * ## 为什么要抽出来
 * 2026-10-03 之前这个 shim 已经被抄了 4 份
 * （`excerpts_panel` / `papers_empty_state_truth` / `papers_import_truth` /
 *   `papers_index_legs`），彼此只差换行和 `return win` vs `return win.Papers`
 * —— 实测两个变体的 md5 是 `d00a4026…` / `4ea45478…`，`diff` 出来
 * 除这两处外**语义完全相同**。
 *
 * 抄第 5 份的代价不是「多几行」：
 * 判据守的是 papers.js 的**纯函数**，装置一旦各写各的，
 * 就会出现「某个文件的 shim 少 stub 了一个方法 ⇒ 该文件里那些
 * 看着有牙齿的用例其实在测一个残废的模块」。
 * 装置统一之后，shim 变好一次、四个文件的判据一起变强。
 *
 * ## 装置的边界（别把它当集成测试）
 * 这只**够 `papers.js` 的 IIFE 把所有函数定义完**，
 * **不驱动任何交互**、不发任何请求（`fetch` 直接 reject）。
 * 真要验「点一下会怎样」，仍然得在真机上点。
 *
 * 运行: 本文件是装置，不单独跑（`make test-frontend` 只收 `*.test.mjs`）。
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

/**
 * 读哪一份 `papers.js`。
 *
 * ⚖ 2026-10-21 第十九轮加：`PAPERS_JS_PATH` 环境变量
 *   ⇒ 变异台可以把**改坏的那一份**放进这个变量，让同一套判据去跑它
 *   ⇒ ⇒ **一个文件都不碰**（不改源码、不还原）⇒ 并行改同一个仓库的两个会话
 *      不会互相踩（这是 `tests/core/pull_state_mutant_plugin.py` 的同一思路，
 *      只不过那边换的是模块属性，这边换的是文件路径）。
 * ⚖ 不设这个变量时**行为与从前逐字相同**（读 `app/frontend/js/papers.js`）。
 */
const PAPERS_JS_PATH = process.env.PAPERS_JS_PATH || '';
export const PAPERS_JS = readFileSync(
  PAPERS_JS_PATH || join(HERE, '..', 'js', 'papers.js'), 'utf8');

/**
 * 跑一遍 papers.js，返回那个全局 window 上下文。
 * 导出表在 `.Papers` 上。
 */
export function loadPapers() {
  const noop = () => {};
  const el = () => ({
    style: {}, dataset: {},
    classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
    children: [], innerHTML: '', textContent: '', value: '', hidden: false,
    appendChild: noop, removeChild: noop, addEventListener: noop,
    removeEventListener: noop, setAttribute: noop, getAttribute: () => null,
    remove: noop, closest: () => null, querySelector: () => null,
    querySelectorAll: () => [], focus: noop, scrollIntoView: noop,
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0, right: 0, bottom: 0 }),
  });
  const doc = {
    readyState: 'complete', body: el(), documentElement: el(),
    getElementById: () => el(), querySelector: () => el(),
    querySelectorAll: () => [], addEventListener: noop,
    createElement: () => el(), createTextNode: () => ({}),
  };
  const win = {
    document: doc, location: { hash: '', href: 'http://x/', search: '' },
    addEventListener: noop, removeEventListener: noop,
    fetch: () => Promise.reject(new Error('本装置不联网')),
    setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
    requestAnimationFrame: () => 0, localStorage: { getItem: () => null, setItem: noop },
    history: { replaceState: noop }, scrollTo: noop, getComputedStyle: () => ({}),
    matchMedia: () => ({ matches: false, addEventListener: noop }),
    Event: function () {}, CustomEvent: function () {}, KeyboardEvent: function () {},
  };
  win.window = win; win.self = win; win.globalThis = win;
  const ctx = ensureUtilInContext(win);
  vm.runInContext(PAPERS_JS, ctx, { filename: 'papers.js' });
  return win;
}

/** 只要导出表（绝大多数判据要的就是这个）。 */
export function loadPapersExports() {
  const P = loadPapers().Papers;
  if (!P) throw new Error('papers.js 没有挂出 window.Papers —— 判据装置失效');
  return P;
}
