// app/frontend/tests/helpers/mini-dom.mjs
//
// 前端判据共用的**最小 DOM 装置**。
//
// ## 为什么是独立的一份
// ⚠⚠ 判据自带 DOM 桩时，最容易出的事就是**抄成两份** ——
//   两份桩会各自漂移，于是「A 判据绿了」不能推出「B 判据的桩也靠谱」。
//   ⇒ DOM 桩**只许有一份**，两个判据都从这里取。
//
// ## 为什么**没有** `export`
// ⚠ 本机**没有 node** ⇒ 前端判据要能被 **JXA**（`osascript -l JavaScript`）跑；
//   而 JXA 解析 `export` 即语法错 ⇒ 这份文件改成**副作用式**：
//   执行它就把自己挂到 `globalThis.MiniDom` 上。
//   · node：判据里 `import './helpers/mini-dom.mjs';`（副作用导入）
//   · JXA：跑法先 eval 这份文件，再 eval 判据
//   ⇒ **两个运行时用的是同一个文件**，没有第二份真相。
//
// ## 桩的边界
//   真的：被测代码的全部逻辑、调用顺序、DOM 元素的 id/class/属性
//   假的：布局与 CSS（`innerHTML` **不解析**成子节点 ⇒ 用 id 直取的地方要预置元素）
// ⚠⚠ **classList 必须按 W3C 建模**（`toggle(t, force)` 的第二参）：
//   真代码里到处是 `classList.toggle('active', 条件)`，
//   桩弱于真 DOM 会让「切走后面板还开着」这类断言**空过**。
//   （这个坑本仓 2026-07 栽过一次：桩里漏了 `[attr]` 这一支选择器。）

/** W3C 语义的 classList。 */
class ClassList {
  constructor(el) { this.el = el; }
  get _set() { return new Set(String(this.el.className || '').split(/\s+/).filter(Boolean)); }
  _write(s) { this.el.className = Array.from(s).join(' '); }
  contains(t) { return this._set.has(t); }
  add(...ts) { const s = this._set; ts.forEach((t) => s.add(t)); this._write(s); }
  remove(...ts) { const s = this._set; ts.forEach((t) => s.delete(t)); this._write(s); }
  /** 第二参是 force：true 必加、false 必删、undefined 切换（W3C 语义） */
  toggle(t, force) {
    const s = this._set;
    const on = force === undefined ? !s.has(t) : !!force;
    if (on) s.add(t); else s.delete(t);
    this._write(s);
    return on;
  }
}

/** 造一个元素桩。 */
function mkEl(spec) {
  spec = spec || {};
  const el = {
    id: spec.id || '',
    dataset: spec.dataset || {},
    className: spec.cls || '',
    _attrs: Object.assign({}, spec.attrs || {}),
    style: {},
    value: '',
    innerHTML: '',
    textContent: '',
    children: [],
    _evts: {},
    get classList() { return new ClassList(this); },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return (k in this._attrs) ? this._attrs[k] : null; },
    hasAttribute(k) { return k in this._attrs; },
    removeAttribute(k) { delete this._attrs[k]; },
    addEventListener(type, fn) { (this._evts[type] = this._evts[type] || []).push(fn); },
    removeEventListener() {},
    appendChild(c) { this.children.push(c); return c; },
    removeChild(c) {
      const i = this.children.indexOf(c);
      if (i >= 0) this.children.splice(i, 1);
      return c;
    },
    remove() {},
    querySelector(sel) { return descendants(this).filter((e) => matches(e, sel))[0] || null; },
    querySelectorAll(sel) { return descendants(this).filter((e) => matches(e, sel)); },
    focus() {}, click() {}, scrollIntoView() {},
    closest() { return null; },
    getBoundingClientRect() { return { top: 0, left: 0, width: 0, height: 0, right: 0, bottom: 0 }; },
  };
  return el;
}

function descendants(el) {
  const out = [];
  (function walk(n) {
    (n.children || []).forEach((c) => { out.push(c); walk(c); });
  })(el);
  return out;
}

/** 选择器只支持本项目真正用到的那几种：`.class` / `#id` / `[attr]` / `[attr="v"]`。 */
function matches(el, sel) {
  sel = String(sel).trim();
  if (sel.charAt(0) === '#') return el.id === sel.slice(1);
  if (sel.charAt(0) === '.') {
    return String(el.className || '').split(/\s+/).includes(sel.slice(1));
  }
  const withVal = sel.match(/^\[([\w:-]+)\s*=\s*"([^"]*)"\]$/);
  if (withVal) return el.getAttribute(withVal[1]) === withVal[2];
  const presence = sel.match(/^\[([\w:-]+)\]$/);
  if (presence) return el.hasAttribute(presence[1]);
  return false;
}

const hasClass = (el, c) => String(el.className || '').split(/\s+/).includes(c);

/** 从一段标签文本里取出属性表。 */
function attrsOf(tagText) {
  const out = {};
  const re = /([\w:-]+)\s*=\s*"([^"]*)"/g;
  let m;
  while ((m = re.exec(tagText))) out[m[1]] = m[2];
  return out;
}

/**
 * 从 HTML 里抽出「视图面板」与「活动栏按钮」。
 *
 * ⚠ 先剥掉 `<script>`/`<style>`/注释 —— 否则脚本里出现的字面量
 *   （比如模板字符串里写着 `<button class="activity-btn">`）会被当成真标签。
 * ⚠ index.html 实测：属性值里**没有** `>` ⇒ 用 `[^>"']|"[^"]*"|'[^']*'` 扫标签是安全的。
 */
function parseHtml(html) {
  const clean = String(html)
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<style[\s\S]*?<\/style>/gi, '')
    .replace(/<!--[\s\S]*?-->/g, '');
  const panels = [];
  const buttons = [];
  const tagRe = /<([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/g;
  let m;
  while ((m = tagRe.exec(clean))) {
    const tag = m[1].toLowerCase();
    const a = attrsOf(m[2]);
    if (a['data-view-panel']) {
      panels.push({ id: a.id || '', name: a['data-view-panel'], cls: a.class || '' });
    }
    if (tag === 'button' && /(^|\s)activity-btn(\s|$)/.test(a.class || '')) {
      buttons.push({
        id: a.id || '',
        activity: a['data-activity'] || '',
        cls: a.class || '',
        onclick: a.onclick || '',
      });
    }
  }
  return { panels, buttons };
}

/**
 * 把一组元素包成一份 `document`。
 *
 * ⚠ `innerHTML` **不解析** ⇒ 靠 innerHTML 生成的子元素**查不到**
 *   ⇒ 需要它们的判据必须**预置**这些元素（见各判据的注释）。
 */
function makeDocument(all) {
  const byId = {};
  for (const el of all) {
    if (el.id && !byId[el.id]) byId[el.id] = el;
  }
  const body = mkEl({ id: 'body' });
  const document = {
    _all: all,
    readyState: 'complete',
    body,
    documentElement: mkEl({ id: 'html' }),
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => all.filter((e) => matches(e, sel))[0] || null,
    querySelectorAll: (sel) => all.filter((e) => matches(e, sel)),
    addEventListener() {},
    removeEventListener() {},
    createElement: (t) => mkEl({ attrs: { tag: t } }),
    createTextNode: (t) => ({ textContent: String(t) }),
  };
  return { document, byId, all };
}

if (typeof globalThis !== 'undefined') {
  globalThis.MiniDom = {
    ClassList, mkEl, descendants, matches, hasClass,
    attrsOf, parseHtml, makeDocument,
  };
}
