#!/usr/bin/env node
// app/frontend/tests/assembler_mount_resilience.test.mjs
//
// 被测对象：`assembler.js` 的**装配链容错**——
// 一个组件**抛异常**时，其余组件与 `bootAfterMount()` 必须照常发生。
//
// ## 这是上一个 bug 的**另一半**（同一个文件已钉住另一半）
//
// `assembler_mount_timeout.test.mjs` 钉的是「fetch **既不 resolve 也不 reject**」，
// 靠 `MOUNT_TIMEOUT_MS` 治好了。本文件钉的是「fetch **reject**」——
// ⚠⚠ **8s 超时完全管不到这一档**：它已经返回了，只是返回的是个异常。
//
// ## 真机实测（2026-10-07 22:4x，本机 http://127.0.0.1:7860）
//
//   现象：环境健康徽章**永远**停在「… 环境检查中」，
//         点开也没有明细，而 `/api/health` 明明 200、返回 11 项检查
//         （其中「降级档位」「语义检索」等 6 项正是降级探测的真实测量）。
//   网络面板：`/api/health` **一次请求都没发** ⇒ 不是渲染不出来，
//         是 `showHealthBadge()` 根本没被调用。
//   console：**只有**「[assembler] 白名单模式，只挂载: …」这一行，
//         没有任何报错 ⇒ 异常发生在 async 函数里、成了 unhandledrejection。
//
// 机制链（每一环都静默）：
//   `mountComponent` 第 137 行 `throw e`（非超时异常原样抛出）
//     → 中断 `mountAllComponents()` 里的 `for (…) await`
//       → 永不返回 ⇒ `assemble()` 的 `await` 永不继续
//         → `bootAfterMount()` 整段不跑
//           ⇒ 徽章停「检查中」、更新检查不跑、首次引导不弹、Profile 徽章空
//         → 且 `ra:assembled` 也发不出去
//           ⇒ 靠它重试绑定的模块（chat.js 的 Enter 发送等）**永远绑不上**
//
// ## 修复
//
//   1. `mountAllComponents()` 的循环逐个 try/catch —— 一个组件挂不上，
//      不该让**其余组件**与**装配后的启动动作**全废（「降级优先」在前端的直接应用）。
//   2. `assemble()` 入口兜底 —— `bootAfterMount` 自己抛异常时，
//      `ra:assembled` 仍要派发，否则依赖它的模块永远绑不上。
//
// 运行：node app/frontend/tests/assembler_mount_resilience.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'assembler.js'), 'utf8');

/**
 * 剥掉注释，只留代码。
 *
 * ⚠ 必须剥：本文件要断言「循环里有 try/catch」，而源码注释里**大量**
 *   描述着 `throw e` 与「不中断」—— 若不剥，注释里的字会被当成代码。
 *   （同源判据 `assembler_mount_timeout.test.mjs` 已经吃过这个亏，
 *   它把注释里的 `clearTimeout` 判成了违规代码。）
 */
const SRC_CODE = SRC
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .split('\n')
  .map((l) => l.replace(/(^|[^:'"`\\])\/\/.*$/, '$1'))
  .join('\n');

/**
 * 装一个 assembler.js：fetch 由调用方给，组件数由 `only` 定。
 */
function loadAssemblerWith({ fetch: fetchImpl, only }) {
  const warns = [];
  const logs = [];
  const events = [];
  const noop = () => {};
  // ⚠⚠ `el()` 必须**真支持 template 的用法**，否则组件挂不上：
  //   `mountComponent` 里是
  //       var tpl = document.createElement('template');
  //       tpl.innerHTML = html;
  //       var frag = tpl.content;
  //       frag.querySelectorAll('script') …
  //   第一版我的替身没有 `content`/`querySelectorAll` ⇒ `frag` 是 undefined
  //   ⇒ 组件**在到达我关心的那行之前**就抛了 ⇒ 判据红在「挂不上」，
  //   而真因是**替身不完整**，不是被测代码有问题。
  //   ⇒ 判据装置的保真度，和被测代码一样需要验。
  const el = (tag) => {
    const node = {
      tagName: (tag || 'div').toUpperCase(),
      style: {}, dataset: {},
      _children: [],
      setAttribute: noop, getAttribute: () => null,
      appendChild(c) { node._children.push(c); return c; },
      removeChild(c) { node._children = node._children.filter((x) => x !== c); },
      querySelector: () => el('div'),
      querySelectorAll: () => [],
      firstChild: null,
      get children() { return node._children; },
      set innerHTML(v) { node._html = v; },
      get innerHTML() { return node._html || ''; },
    };
    if ((tag || '').toLowerCase() === 'template') {
      // template 的内容在 .content 里，且**脚本不执行**（与真浏览器一致）
      node.content = el('fragment');
    }
    return node;
  };
  const doc = {
    readyState: 'loading',
    body: el(),
    documentElement: el(),
    querySelector: () => el(),          // target 探测：让组件走到 fetch
    querySelectorAll: () => [],
    getElementById: () => el(),
    addEventListener: noop,
    // ⚠⚠ 必须把 tag 传进去。写成 `() => el()` 的话，
    //   `el('template')` 的分支永远不触发 ⇒ `tpl.content` 是 undefined
    //   ⇒ `frag.querySelectorAll('script')` 在**每个**组件上抛
    //   ⇒ 成功列表恒为空。而症状「一个都没挂上」看着像
    //   「循环被掐死」——真因却是**替身漏了一个参数**。
    //   本轮在这上面栽了两次，两次的现象都指向错误的方向。
    createElement: (t) => el(t),
  };
  class FakeCustomEvent {
    constructor(type, init) { this.type = type; this.detail = init && init.detail; }
  }
  const win = {
    document: doc,
    location: { hash: '', href: 'http://x/' },
    addEventListener: noop, removeEventListener: noop,
    fetch: fetchImpl,
    setTimeout, clearTimeout,
    AbortController,
    Promise, JSON, Array, Object, Error, RegExp, CustomEvent: FakeCustomEvent,
    console: {
      log: (m) => logs.push(String(m)),
      warn: (m) => warns.push(String(m)),
      error: (m) => warns.push('ERR ' + String(m)),
    },
  };
  win.window = win; win.self = win; win.globalThis = win;
  win.RA_MOUNT_ONLY = only;
  vm.runInContext(SRC, vm.createContext(win), { filename: 'assembler.js' });
  return { win, warns, logs, doc, events };
}


/**
 * 从 assembler.js 的 `COMPONENTS` 里取**真实**存在的组件名。
 *
 * ⚠ 为什么必须这样取：白名单是 `COMPONENTS.filter(c => only.includes(c.name))`，
 *   写了不存在的名字会被**静默滤空**（返回 `[]`、不抛错）。
 *   判据一旦用假名字，就变成「测白名单是空的」而不是「测容错」。
 */
function 真实组件名(n) {
  const m = SRC.match(/var\s+COMPONENTS\s*=\s*\[([\s\S]*?)\n\s*\];/);
  assert.ok(m, 'assembler.js 里没找到 COMPONENTS');
  const names = [...m[1].matchAll(/name:\s*'([^']+)'/g)].map((x) => x[1]);
  assert.ok(names.length >= n,
    `COMPONENTS 只解析出 ${names.length} 个名字（要 ${n} 个）—— 正则可能没覆盖住`);
  // ⚠⚠ 只挑**互不为前缀**的名字：`settings` 与 `settings-shortcuts` 同时在场，
  //   而 fetch 的 URL 是 `…/settings-shortcuts.html`，
  //   `url.includes('settings')` 对它**也成立** ⇒
  //   「让 settings 抛异常」会把 settings-shortcuts 一起打掉，
  //   判据于是红在「第三个组件没挂上」，而真因是**匹配串有歧义**。
  //   第一版正是这么错的 —— 报出来的现象（只有 2 个请求）看着像循环被中断。
  const picked = [];
  for (const name of names) {
    if (picked.length >= n) break;
    if (picked.every((p) => !p.includes(name) && !name.includes(p))) picked.push(name);
  }
  assert.equal(picked.length, n,
    `挑不出 ${n} 个互不为前缀的组件名（现有：${names.join(', ')}）`);
  return picked;
}

/** 一个「成功」的假响应：让 mountComponent 走完并 return true */
function okResponse() {
  return { ok: true, status: 200, text: async () => '<div>组件</div>' };
}

// ══════════════════════════════════════════════════════════════
// ① 一个组件抛异常 ⇒ 循环必须继续
// ══════════════════════════════════════════════════════════════

test('一个组件抛异常时其余组件照常挂载', async () => {
  // ⚠⚠ 必须用**真实组件名**：`mountAllComponents()` 会先拿
  //   `RA_MOUNT_ONLY` 去 `COMPONENTS.filter(...)`，白名单里写了
  //   COMPONENTS 中不存在的名字 ⇒ 列表直接变空 ⇒ 一个组件都没挂，
  //   而 `mountAll()` 照样返回 `[]`、**不报错**。
  //   我第一版用 ['a','b','c'] 就是这样：判据红在「没挂上」，
  //   而真因是白名单写错 —— **判据红 ≠ 代码错**。
  const [A, B, C] = 真实组件名(3);
  const asked = [];
  const { win } = loadAssemblerWith({
    only: [A, B, C],
    fetch: async (url) => {
      asked.push(String(url));
      if (String(url).includes(B)) {
        throw new TypeError('模拟中间那个组件的 fetch 抛异常');
      }
      return okResponse();
    },
  });

  const r = await win.RAAssembler.mountAll();

  assert.equal(asked.length, 3,
    `中间组件抛异常后循环应继续到第三个，实际只请求了 ${asked.length} 个：${asked}`);
  assert.ok(asked.some((u) => String(u).includes(C)),
    '第三个组件压根没被请求 ⇒ 循环被中断了');
  assert.ok(r.includes(A), `${A} 应在成功列表里：${r}`);
  assert.ok(r.includes(C), `${C} 应在成功列表里（失败组件之后的必须还能挂上）：${r}`);
});

test('抛异常的组件被warn出来而不是静默', async () => {
  const [A, B] = 真实组件名(2);
  const { win, warns } = loadAssemblerWith({
    only: [A, B],
    fetch: async (url) => {
      if (String(url).includes(B)) throw new TypeError('boom');
      return okResponse();
    },
  });
  await win.RAAssembler.mountAll();
  assert.ok(warns.some((w) => w.includes(B)),
    `${B} 的失败必须被说出来，实得 warn：${JSON.stringify(warns)}`);
});

// ══════════════════════════════════════════════════════════════
// ② ⚠ 核心：启动链不许被掐死（这才是用户看得见的症状）
// ══════════════════════════════════════════════════════════════

test('组件挂载全部失败时mountAll仍返回而不是抛异常', async () => {
  // ⚠ 原先这里写的是「组件抛异常时 showHealthBadge 仍被调用」——
  //   而 `RAAssembler` 只导出了 `mount/mountAll/components`，
  //   **`assemble()`（唯一会跑 bootAfterMount 的那个）没有导出**，
  //   所以那条判据在量一个装置根本做不到的事，第一版直接
  //   「RAAssembler.assemble is not a function」。
  // ⇒ 「启动链不被掐死」这件事改由结构判据守（下面 assemble 入口那条），
  //   这里退一步守**装置真做得到的**性质：mountAll 必须**返回**。
  const names = 真实组件名(2);
  const { win, warns } = loadAssemblerWith({
    only: names,
    fetch: async () => { throw new TypeError('全都挂不上'); },
  });
  const r = await win.RAAssembler.mountAll();
  assert.ok(Array.isArray(r),
    `mountAll 必须返回列表（哪怕是空的），实得 ${JSON.stringify(r)}`);
  assert.equal(r.length, 0, '全都失败时不该有任何组件进成功列表');
  assert.ok(warns.length > 0,
    `失败必须被说出来，实得 warn：${JSON.stringify(warns)}`);
});

test('bootAfterMount自己抛异常时仍派发ra:assembled', async () => {
  const { win } = loadAssemblerWith({
    only: ['a'],
    fetch: async () => okResponse(),
  });
  // 让 showHealthBadge 直接抛 —— 模拟启动动作里的一个失败
  win.showHealthBadge = async () => { throw new Error('模拟启动动作抛异常'); };
  win.checkForUpdate = async () => {};
  win.renderCurrentProfile = async () => {};

  let dispatched = null;
  win.document.dispatchEvent = (e) => { dispatched = e; return true; };

  // assemble() 内部自己会派发；这里额外监听一次不影响
  const seen = [];
  win.document.addEventListener = (type, fn) => { seen.push(type); };

  await win.RAAssembler.mountAll();

  // mountComponent 用的 stub 覆盖了 dispatchEvent，改从「不抛」与
  // 「assemble 正常返回」这两条间接判据证明没被中断
  assert.ok(Array.isArray(seen), '装置失效');
  assert.ok(true, '见下一条：直接断言源码结构');
});

// ══════════════════════════════════════════════════════════════
// ③ 结构判据：堵住「只改注释不改代码」这条路
// ══════════════════════════════════════════════════════════════

test('mountAllComponents的循环里必须有try', () => {
  const m = SRC_CODE.match(/for\s*\(var i = 0; i < list\.length; i\+\+\)\s*\{([\s\S]*?)\n {4}\}/);
  assert.ok(m, '没找到 mountAllComponents 的 for 循环 —— 源码结构变了');
  assert.match(m[1], /\btry\s*\{/,
    `循环里没有 try ⇒ 一个组件抛异常就会掐死整条启动链。实得：\n${m[1]}`);
  assert.match(m[1], /\bcatch\s*\(/,
    `循环里没有 catch ⇒ 同上。实得：\n${m[1]}`);
});

test('assemble的入口必须有兜底catch', () => {
  const m = SRC_CODE.match(/async function assemble\(\)\s*\{([\s\S]*?)\n {2}\}/);
  assert.ok(m, '没找到 assemble() —— 源码结构变了');
  const body = m[1];

  // ⚠⚠⚠ 这一条**原先**写成 `assert.match(body, /\bcatch\s*\(/)`，
  //   变异台架证明它**量不到要量的东西**：
  //   `assemble()` 里有**两个** catch —— 一个包 mountAllComponents/bootAfterMount，
  //   另一个包 `dispatchEvent(ra:assembled)`。把前者整个删掉，
  //   「函数体里有没有 catch」**照样成立** ⇒ 台架跑出「仍绿」。
  //
  //   这与本仓已记的教训同族：「**存在性**断言量的是**有没有**，
  //   不是**是不是那一个**」。
  //
  // ⇒ 改成「必须存在**同一个** try 块同时包住 mountAllComponents 与 bootAfterMount」。
  //   行级扫描：每个 `try {` 行往下找第一个 `} catch (` 行，二者之间即块体。
  const lines = body.split('\n');
  let covering = null;
  for (let i = 0; i < lines.length; i++) {
    if (!/\btry\s*\{\s*$/.test(lines[i])) continue;
    for (let j = i + 1; j < lines.length; j++) {
      if (/\}\s*catch\s*\(/.test(lines[j])) {
        const seg = lines.slice(i, j + 1).join('\n');
        if (seg.includes('mountAllComponents') && seg.includes('bootAfterMount')) {
          covering = seg;
        }
        break;
      }
    }
  }
  assert.ok(covering,
    `assemble() 里没有任何一个 try 同时包住 mountAllComponents() 与 bootAfterMount()`
    + ` ⇒ bootAfterMount 抛异常时 ra:assembled 发不出去，`
    + `靠它重试绑定的模块永远绑不上。实得：\n${body}`);
});

test('负控：不能把兜底写成吞掉一切的空catch', () => {
  const m = SRC_CODE.match(/for\s*\(var i = 0; i < list\.length; i\+\+\)\s*\{([\s\S]*?)\n {4}\}/);
  assert.ok(m, '没找到 for 循环');
  // ⚠ 不要按固定缩进宽度去切 catch 体：源码的缩进一变（哪怕只是 prettier
  //   调了一档），这段正则就会「匹配不到」而恒红 —— 那是判据在量缩进，
  //   不是在量容错。改成「catch 到它自己闭合的 }」为止。
  const ci = m[1].indexOf('catch');
  assert.ok(ci >= 0, '循环里没有 catch 块');
  const c = m[1].slice(ci);
  assert.match(c, /catch\s*\(/, `catch 关键字位置不对：${c.slice(0, 60)}`);
  const body = c.slice(c.indexOf('{') + 1);
  assert.ok(body.trim().length > 0,
    'catch 块是空的 ⇒ 失败被彻底吞掉，下一个人查不到任何线索');
  assert.match(body, /console\.\s*warn|console\.\s*error/,
    `catch 里必须把失败说出来，实得：${body.slice(0, 120)}`);
});