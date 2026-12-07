/**
 * app/frontend/tests/_load_papers_dom.mjs
 *
 * **共享装置**：在 `node:vm` 里真执行整个 `app/frontend/js/papers.js`，
 * 配一套能观察**渲染结果**的简易 DOM。
 *
 * ## 为什么要有第二个装置（已有 `_load_papers.mjs`）
 * `_load_papers.mjs` 只够 IIFE 把函数定义完，**不驱动任何交互**、不发请求，
 * 拿到的只是纯函数。2026-10-03 那轮补「投递路径」判据时又写了一份能驱动
 * `renderPapersPanel()` 的 DOM shim，抄本的下场就是：shim 少 stub 一个方法 ⇒
 * 那些看着有牙齿的用例其实在测一个残废的模块（这个坑本目录已经栽过 4 次）。
 * 所以抽到这里，`papers_stats_delivery` 与 `cite_jump_delivery` 共用。
 *
 * ## DOM 简化到什么程度（够用，且不假装是浏览器）
 * · `innerHTML` 被赋值时，把里面的 `id="…"` 注册进一张表 ——
 *   papers.js 正是靠 `sub()`→`querySelector('#id')` 找子节点的；
 * · **不做真正的 HTML 解析**：想验证「渲染出了哪段文字」时读
 *   `html(id)`（那段 innerHTML 字符串）即可；
 * · 表格结构、事件、样式一概没有 —— 本装置只回答「请求发了没有、
 *   哪个小节被请求了、渲染出的字符串里有没有那件事」。
 *
 * ## 装置不忠实于平台会把好代码判成坏的（已栽 3 次）
 * 若要模拟「请求挂住」，必须**遵守 AbortSignal 契约**（真 fetch 被 abort 会 reject），
 * 且 vm 上下文里必须给 `AbortController`（papers.js 里是
 * `typeof AbortController === 'function' ? new AbortController() : null`）。
 * 少了任何一样，超时分支永远进不去，报错会指向完全错误的方向。
 */
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { ensureUtilInContext } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
export const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

/** 永不 resolve、但遵守 abort 的 fetch —— 复现「服务器回了 200 也不 settle」 */
function hangingResponse(fopts) {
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

/** 自闭合标签（没有 `</tag>`，整片就是开标签本身） */
const _VOID_TAGS = new Set(['input', 'img', 'br', 'hr', 'meta', 'link',
  'source', 'area', 'base', 'col', 'embed', 'param', 'track', 'wbr']);

/**
 * 从一块 innerHTML 里**截出**某个 id 对应的那一片 markup。
 *
 * ⚖ 2026-10-21（第十九轮）加：装置原来只登记「有这个 id」，
 *   不登记「这个 id 长什么样」⇒ 嵌套 id（`#papers-sort` / `#papers-search`）
 *   读回来永远是空串 ⇒ 那几条判据红着（账本 **D20-③**）。
 *
 * ⚖ **深度计数**：同名标签嵌套时（比如 `<div id="x"><div id="x">`），
 *   只认**第一个配平的**闭合标签 ⇒ 不会把内层的结束标签当外层的。
 * ⚖ 自闭合标签（input/img/…）⇒ 返回开标签本身。
 *
 * @param {string} html 整块字符串
 * @param {string} id   要找的 id
 * @returns {string} 那一片 markup；找不到 ⇒ 空串
 */
export function extractFragment(html, id) {
  const src = String(html == null ? '' : html);
  const openRe = new RegExp('<([a-zA-Z][\\w-]*)([^>]*\\bid="' +
    String(id).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '"[^>]*)>', 'g');
  const m = openRe.exec(src);
  if (!m) return '';
  const tag = m[1].toLowerCase();
  if (_VOID_TAGS.has(tag)) return m[0];

  // ⚖ 从开标签之后开始数同名的开/闭标签，找到**配平**的那个闭合
  const openTag = new RegExp('<' + tag + '(?=[\\s>/])', 'gi');
  const closeTag = new RegExp('</' + tag + '\\s*>', 'gi');
  let depth = 1;
  let pos = m.index + m[0].length;
  const scan = (re) => {
    re.lastIndex = pos;
    const hit = re.exec(src);
    return hit ? { index: hit.index, len: hit[0].length } : null;
  };
  while (depth > 0) {
    const o = scan(openTag);
    const c = scan(closeTag);
    if (!c) return m[0];                 // 没闭合 ⇒ 只给开标签
    if (o && o.index < c.index) {
      depth += 1;
      pos = o.index + o.len;
    } else {
      depth -= 1;
      pos = c.index + c.len;
      if (depth === 0) return src.slice(m.index, pos);
    }
  }
  return m[0];
}

/**
 * @param {object} routes  路由表：数组 [匹配正则, 数据 | 'HANG']
 *                          按顺序匹配第一个命中的；都没命中返回 {}
 * @param {object} [opts]  { timeScale=1 压缩 papers.js 内部 setTimeout 延迟,
 *                            mountShell=true 是否预置页面自带节点 }
 */
export function loadPapersDom(routes, opts) {
  const o = opts || {};
  const scale = o.timeScale || 1;
  const registry = new Map();
  // ⚖⚠ 2026-10-21（第十九轮）：**id → 它那一片 markup**（见 `extractFragment`）
  const fragments = new Map();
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
        const re = /id="([^"]+)"/g;
        let m;
        while ((m = re.exec(el._html))) {
          if (!registry.has(m[1])) registry.set(m[1], makeEl('span'));
          // ⚖⚠⚠ 2026-10-21（第十九轮）：**顺手记下这个 id 的那一片 markup**。
          //
          // ⚖ **为什么**：产品的面板外壳（`mountShell()`）是**一整块 innerHTML**
          //   写进 `#papers-list` 的 ⇒ `#papers-sort` / `#papers-search` 这些
          //   **嵌套 id** 只是那块字符串里的一段 ⇒ 装置原来只登记了「有这个 id」，
          //   登记的元素本身是**空占位** ⇒ ⇒ `html('papers-sort')` 永远返回 `''`
          //   ⇒ ⇒ 于是「渲染出来的下拉框到底有没有 disabled」这种问题，
          //   **装置答不上来** ⇒ 那几条判据红着（账本 **D20-③**）。
          //
          // ⚖ **修法**：把每个 id 在那块字符串里**对应的那一片**截出来存着
          //   ⇒ `html(id)` 在「该 id 自己没有 innerHTML」时回退到它。
          //   ⇒ ⚖ **不改变**已有行为：自带 innerHTML 的容器（`papers-results`
          //     / `papers-detail` / `papers-count`）**仍然走原来那条路**。
          fragments.set(m[1], extractFragment(el._html, m[1]));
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
  if (o.mountShell !== false) {
    for (const id of ['papers-list', 'papers-cmd', 'papers-cmd-list', 'input']) getEl(id);
  }

  const doc = {
    readyState: 'complete',
    body: makeEl('body'),
    documentElement: makeEl('html'),
    getElementById: (id) => getEl(id),
    // ⚠ `[data-x]` 要**真的**按 innerHTML 找，找不到返回 `null`。
    //   真浏览器找不到控件时给的是 `null`，而这里原来对任何非 `#` 选择器
    //   一律返回空 div —— 于是 `focusExcerptInput()` 这类
    //   「找到就 focus、找不到就静默」的产品逻辑**永远走不到 null 分支**，
    //   判据也就验不出「点了没反应」。摘录那个缺陷的用户表现恰恰是
    //   静默无反应，所以这条对 `focusExcerptInput` 是必需的。
    //   只动 `[data-…]` 形式：其余保持原样（返回空 div），
    //   免得改变 papers.js 其它分支拿到的值而波及既有使用者。
    querySelector(sel) {
      if (sel && sel[0] === '#') return getEl(sel.slice(1));
      const attr = sel && /^\[data-([\w-]+)\]$/.exec(sel);
      if (attr) {
        const needle = 'data-' + attr[1];
        for (const [, el] of registry) {
          if (el._html.indexOf(needle) !== -1) return el;
        }
        return null;
      }
      return makeEl('div');
    },
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: (t) => makeEl(t),
    createTextNode: () => ({}),
  };

  const list = routes || [];

  const win = {
    document: doc,
    location: { hash: '', href: 'http://x/', search: '' },
    addEventListener() {}, removeEventListener() {},
    fetch(url, fopts) {
      const u = String(url);
      calls.push(u);
      optLog.push(fopts || {});
      let data = {};
      let delay = 5;
      for (const [re, value] of list) {
        if (re.test(u)) {
          if (value === 'HANG') return hangingResponse(fopts);
          // ⚠ 2026-10-04 补 `'FAIL'`：**失败有三种形态，装置只支持一种**
          //   ① `'HANG'`   —— promise 挂住，走 AbortSignal 超时兜底
          //   ② `'FAIL'`   —— fetch **直接 reject**（网络层失败，最常见）
          //   ③ 非法载荷    —— 200 但 `notes` 不是数组
          //   验「读不到」这条路径时 ① 要等满 FETCH_TIMEOUT_MS
          //   （timeScale 压到 4 也要 2s 真实时间，几十条判据就是一分多钟），
          //   而真实用户遇到的是 ②。⇒ 补上这一种。
          //   ⚠ **加法式**：只认字面量 `'FAIL'`，其余取值行为一字未动，
          //     所以既有使用者（`cite_jump_delivery` 等）不受影响。
          if (value === 'FAIL') {
            return Promise.reject(new Error('probe: 模拟网络失败'));
          }
          // 路由值可以是函数：按 URL（含 query）算出不同的响应 ——
          // 「这一节的内容和那一节不一样」正是引用跳转要验的事
          data = (typeof value === 'function') ? value(u) : value;
          delay = 60;
          break;
        }
      }
      const resp = {
        ok: true, status: 200,
        json: () => Promise.resolve(data),
        text: () => Promise.resolve(JSON.stringify(data)),
      };
      return new Promise((res) => setTimeout(() => res(resp), delay / scale));
    },
    setTimeout: (fn, ms) => setTimeout(fn, (ms || 0) / scale),
    clearTimeout, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0,
    localStorage: { getItem: () => null, setItem() {} },
    history: { replaceState() {} }, scrollTo() {}, getComputedStyle: () => ({}),
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    Event: function () {}, CustomEvent: function () {}, KeyboardEvent: function () {},
    // ⚠ 必须给：papers.js 的超时兜底靠
    //   `typeof AbortController === 'function'`，缺了它那一支恒为 null
    AbortController,
  };
  win.window = win; win.self = win; win.globalThis = win;
  const ctx = ensureUtilInContext(win);
  vm.runInContext(PAPERS_JS, ctx, { filename: 'papers.js' });
  if (!win.Papers) throw new Error('papers.js 没有挂出 window.Papers —— 判据装置失效');

  return {
    win,
    calls,
    optLog,
    Papers: win.Papers,
    // ⚖⚠ 2026-10-21（第十九轮）：**自带 innerHTML 的容器照旧**；
    //   **嵌套 id**（`#papers-sort` 之类）回退到它在那块字符串里的那一片。
    //   ⇒ 修之前 `html('papers-sort')` 永远是 `''` ⇒ 那几条判据红着（D20-③）。
    html: (id) => {
      const el = getEl(id);
      if (el.innerHTML) return el.innerHTML;
      return fragments.get(id) || '';
    },
    text: (id) => getEl(id).textContent,
  };
}

/** 等异步链（loadStats/loadLibrary/loadFulltext/…）落定 */
export function settle(ms) {
  return new Promise((r) => setTimeout(r, ms == null ? 400 : ms));
}
