#!/usr/bin/env node
// app/frontend/tests/reasoning_tiers.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的「推理档位」一节
//        （6 档 default/low/medium/high/xhigh/max 的解析、显示与**联动**）
//
// 为什么要这个文件：2026-09-30 浏览器实测抓到一个假象级 bug ——
// 把三档分段按钮换成 <select> 之后，DOMContentLoaded 里挂的仍是旧按钮组的
// click 监听，**select 自己一个监听都没有**。于是 dataset.touched 永远是
// undefined，getReasoningMode() 每次都回落到设置默认值。
// 症状极具迷惑性：下拉里明明选了「中」、界面也显示「推理 中」，
// 但录下来的 LLM 请求体用的是 max 档参数（32768 / effort=max）。
// —— 视觉变了、实际没变。Electron FilePanel 那会儿又一直超时，
//    所以这条用可重复的自动化测试钉死，而不是靠手点。
//
// 运行：node app/frontend/tests/reasoning_tiers.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const SETTINGS_HTML = join(HERE, '..', 'components', 'settings.html');
const SETTINGS_JS = join(HERE, '..', 'js', 'settings.js');

let SRC, HTML, SHTML, SSRC;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  HTML = readFileSync(INDEX_HTML, 'utf8');
  SHTML = readFileSync(SETTINGS_HTML, 'utf8');
  SSRC = readFileSync(SETTINGS_JS, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

// ── mini DOM：只实现这段代码真正用到的那几个成员 ──────────────────
function makeSelect(id) {
  const listeners = {};
  return {
    id,
    value: '',
    title: '',
    dataset: {},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    // 模拟用户改下拉：先改 value，再派发 change（与浏览器一致）
    userSelect(v) {
      this.value = v;
      (listeners.change || []).forEach((fn) => fn({ target: this }));
    },
    _hasChangeListener() { return (listeners.change || []).length > 0; },
  };
}

/** 从真实源码里切出档位那一节，注入 mini DOM 后原样执行 */
function loadTierFns() {
  const start = SRC.indexOf('const REASONING_MODES');
  const endMark = 'function setReasoningMode(mode) {';
  const end = SRC.indexOf(endMark, start);
  assert.ok(start > 0 && end > start, '在 chat.js 里找不到推理档位那一节');

  // setReasoningMode 的函数体要一并切出来
  let i = SRC.indexOf('{', SRC.indexOf('}', end));
  let depth = 0, fnEnd = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { fnEnd = i + 1; break; } }
  }
  const block = SRC.slice(start, fnEnd);

  const doc = { els: {} };
  const window = { fetch: () => Promise.reject(new Error('测试里不发请求')) };
  const factory = new Function(
    'window', 'document', 'escapeHtml', `${block}
     return { REASONING_MODES, REASONING_TITLES, getReasoningMode,
              syncReasoningSeg, setReasoningMode };`);
  return factory(window, doc, (s) => String(s));
}

/** 切出 DOMContentLoaded 里给档位下拉挂监听的那几行（真实接线代码） */
function wiringSnippet() {
  const start = SRC.indexOf("const _effSel = document.getElementById('reasoning-select')");
  assert.ok(start > 0, '在 chat.js 里找不到 _effSel 接线代码');
  // ⚠ 必须匹配**独立成行**的那次调用：监听器内部也有一个
  //   `Chat.syncReasoningSeg();`，按字面量找会截在闭合括号之前，切出语法错误。
  const tail = '\n  Chat.syncReasoningSeg();';
  const end = SRC.indexOf(tail, start);
  assert.ok(end > start, '接线代码没有以独立的 Chat.syncReasoningSeg() 收尾');
  return SRC.slice(start, end + tail.length);
}

function withSelect(fn, { configDefault = null, wire = true } = {}) {
  const sel = makeSelect('reasoning-select');
  const doc = {
    els: { 'reasoning-select': sel },
    getElementById(id) { return this.els[id] || null; },
    // 配置面板的「点空白处关闭」挂在 document 上，真实浏览器有这三个成员
    addEventListener() {},
    contains() { return false; },
  };
  // 私有变量 _reasoningDefault 是"没点过时"的真值来源。
  // 想模拟「设置里默认是 X」，唯一忠实的办法是让 fetch 返回 X ——
  // 直接给 sel.value 赋值不会被认，因为 syncReasoningSeg 会用缓存覆盖它。
  // 传 configDefault = null 表示"配置里没这一项"（老配置场景）。
  const fetchStub = () => Promise.resolve({
    json: () => Promise.resolve(
      configDefault == null ? {} : { reasoning_mode: configDefault }),
  });

  const start = SRC.indexOf('const REASONING_MODES');
  const endMark = 'function setReasoningMode(mode) {';
  const end = SRC.indexOf(endMark, start);
  let i = SRC.indexOf('{', SRC.indexOf('}', end));
  let depth = 0, fnEnd = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { fnEnd = i + 1; break; } }
  }
  const tierBlock = SRC.slice(start, fnEnd);

  const Chat = {};
  // ⚠ 接线代码里调的是 `Chat.syncReasoningSeg()`，而它在 chat.js 里靠
  //   return {...} 挂到 Chat 上。这里在接线片段**之前**手动挂好，
  //   否则执行到那一行会抛 "not a function"，把整个用例带崩。
  const bootstrap = 'Chat.syncReasoningSeg = syncReasoningSeg;\n' +
                    'Chat.setReasoningMode = setReasoningMode;';
  const f = new Function('window', 'document', 'el', 'escapeHtml', 'fetch', 'Chat',
    `${tierBlock}
     ${bootstrap}
     ${wire ? wiringSnippet() : ''}
     return { REASONING_MODES, REASONING_TITLES, getReasoningMode,
              syncReasoningSeg, setReasoningMode, _Chat: Chat };`);
  const api = f({ fetch: fetchStub }, doc, (id) => doc.getElementById(id), (s) => String(s), fetchStub, Chat);

  fn(api, sel, doc, configDefault);
}

// ============================================================
// 1. 6 档名单
// ============================================================
test('档位名单就是 MiniMax 官方的 6 档', () => {
  const { REASONING_MODES } = loadTierFns();
  assert.deepEqual(REASONING_MODES,
    ['default', 'low', 'medium', 'high', 'xhigh', 'max']);
});

test('index.html 的下拉有且仅有这 6 个 option', () => {
  const m = HTML.match(/<select[^>]*id="reasoning-select"[\s\S]*?<\/select>/);
  assert.ok(m, 'index.html 里找不到 #reasoning-select');
  const values = [...m[0].matchAll(/value="([^"]+)"/g)].map((x) => x[1]);
  assert.deepEqual(values,
    ['default', 'low', 'medium', 'high', 'xhigh', 'max']);
});

// ============================================================
// 2. 旧三档迁移（别让升级把用户的选择弄丢）
// ============================================================
test('旧三档 off/think/ultra 迁移到新档位', () => {
  const api = loadTierFns();
  const cases = [['off', 'default'], ['think', 'high'], ['ultra', 'max']];
  for (const [input, want] of cases) {
    api.setReasoningMode === undefined;   // 仅确认导出
  }
  // 直接测归一逻辑：set 进去再读出来
  withSelect((a, sel) => {
    for (const [input, want] of cases) {
      a.setReasoningMode(input);
      assert.equal(sel.value, want, `${input} 应迁移为 ${want}`);
    }
  });
});

test('非法值一律回落到 default', () => {
  withSelect((a, sel) => {
    for (const v of ['乱写', 'yes', 'xhighh', '', null, undefined]) {
      a.setReasoningMode(v);
      assert.equal(sel.value, 'default', `${JSON.stringify(v)} 应回落到 default`);
    }
  });
});

// ============================================================
// 3. 联动：用户改下拉后，本次请求必须用新档位
//    ← 这就是那个「视觉变了、实际没变」的 bug
// ============================================================
test('DOMContentLoaded 仍要给下拉挂 change（用于刷新视觉提示）', () => {
  const domBlock = SRC.slice(SRC.indexOf("document.addEventListener('DOMContentLoaded'"));
  assert.match(domBlock, /getElementById\(['"]reasoning-select['"]\)/,
    'DOMContentLoaded 里根本没找 #reasoning-select —— 换 select 后忘了挂监听');
  assert.match(domBlock, /_effSel\.addEventListener\(\s*['"]change['"]/,
    'reasoning-select 上挂的不是 change 监听');
});

test('getReasoningMode 直接读下拉的 value，不依赖 change 事件', () => {
  // 2026-09-30 实测：某些 WebView / 自动化环境对原生 <select> 不派发 change。
  // 如果"用户改过"只记在 change 里，就会出现「界面选了中、发出去还是 max」
  // 这种视觉变了实际没变的假象。所以正确性不能挂在那个事件上。
  const fn = SRC.slice(SRC.indexOf('function getReasoningMode'),
                       SRC.indexOf('function _loadReasoningDefault'));
  assert.match(fn, /sel\.value/, 'getReasoningMode 没有读 sel.value');
  assert.doesNotMatch(fn, /dataset\.touched/,
    'getReasoningMode 又退回靠 dataset.touched 判断 —— ' +
    'change 不派发时就会静默用回设置默认值');
});

test('没有残留的旧 #reasoning-seg 监听（换了控件必须换干净）', () => {
  const domBlock = SRC.slice(SRC.indexOf("document.addEventListener('DOMContentLoaded'"));
  assert.doesNotMatch(domBlock, /getElementById\(['"]reasoning-seg['"]\)/,
    '还在监听已经不存在的 #reasoning-seg 按钮组');
  assert.doesNotMatch(HTML, /id="reasoning-seg"/,
    'index.html 里还留着旧的三档按钮组 id');
});

test('改档后 getReasoningMode 返回新值，而不是设置默认值', async () => {
  let api, sel;
  // 设置里的默认档是 high（模拟 config.reasoning_mode = 'high'）
  withSelect((a, s) => { api = a; sel = s; }, { configDefault: 'high' });

  await new Promise((r) => setImmediate(r));   // 等 fetch 回来
  api.syncReasoningSeg();
  assert.equal(api.getReasoningMode(), 'high', '没点过时用设置默认值');

  sel.userSelect('low');                       // 用户改成 low
  assert.equal(sel.dataset.touched, '1', 'change 之后必须标记 touched');
  assert.equal(api.getReasoningMode(), 'low',
    '本次请求应该用 low 档 —— 这条就是「视觉变了、实际没变」那个 bug 的守门');
});

test('没点过时，设置里的旧三档值也会被迁移（off → default）', async () => {
  let api, sel;
  withSelect((a, s) => { api = a; sel = s; }, { configDefault: 'off' });
  await new Promise((r) => setImmediate(r));
  api.syncReasoningSeg();
  assert.equal(api.getReasoningMode(), 'default');
  assert.equal(sel.value, 'default');
});

test('设置默认值同步后不应覆盖用户已选的值', () => {
  withSelect((a, sel) => {
    sel.userSelect('xhigh');
    // 模拟设置 fetch 回来后再次 sync（真实时序：先交互、后拿到配置）
    a.syncReasoningSeg();
    assert.equal(sel.value, 'xhigh');
    assert.equal(a.getReasoningMode(), 'xhigh');
  });
});

test('下拉没填过值时，sync 才用设置默认值', async () => {
  let api, sel;
  withSelect((a, s) => { api = a; sel = s; }, { configDefault: 'medium' });
  await new Promise((r) => setImmediate(r));
  api.syncReasoningSeg();
  assert.equal(sel.value, 'medium');
  assert.equal(api.getReasoningMode(), 'medium');
});

test('sync 会把 data-level 与 title 一起更新（非默认档有视觉提示）', () => {
  withSelect((a, sel) => {
    a.setReasoningMode('max');
    assert.equal(sel.dataset.level, 'max');
    assert.match(sel.title, /最高档/);

    a.setReasoningMode('default');
    assert.equal(sel.dataset.level, 'default');
    assert.match(sel.title, /默认档/);
  });
});

// ============================================================
// 4. 设置面板那份也要同步
// ============================================================
test('设置面板有同一个 6 档下拉 + 阶梯基数输入框', () => {
  assert.match(SHTML, /<select[^>]*id="settings-reasoning"/,
    '设置面板里的档位下拉不见了');
  const m = SHTML.match(/<select[^>]*id="settings-reasoning"[\s\S]*?<\/select>/);
  const values = [...m[0].matchAll(/value="([^"]+)"/g)].map((x) => x[1]);
  assert.deepEqual(values,
    ['default', 'low', 'medium', 'high', 'xhigh', 'max']);
  assert.match(SHTML, /id="settings-effort-base"/,
    '阶梯基数输入框不见了');
  assert.doesNotMatch(SHTML, /ultra_max_tokens|settings-ultra-max-tokens/,
    '还残留着旧的三档 Ultra 字段');
});

test('设置面板的归一逻辑与聊天页一致（含旧档迁移）', () => {
  const start = SSRC.indexOf('const REASONING_MODES');
  const end = SSRC.indexOf('/** 读当前选的档', start);
  assert.ok(start > 0 && end > start, '在 settings.js 里找不到档位归一那段');
  const block = SSRC.slice(start, end);
  const f = new Function(`${block}
    return { normalizeReasoningMode, REASONING_MODES, LEGACY_REASONING };`);
  const { normalizeReasoningMode, REASONING_MODES, LEGACY_REASONING } = f();

  assert.deepEqual(REASONING_MODES,
    ['default', 'low', 'medium', 'high', 'xhigh', 'max']);
  assert.deepEqual(LEGACY_REASONING, { off: 'default', think: 'high', ultra: 'max' });
  assert.equal(normalizeReasoningMode('off'), 'default');
  assert.equal(normalizeReasoningMode('think'), 'high');
  assert.equal(normalizeReasoningMode('ultra'), 'max');
  assert.equal(normalizeReasoningMode('XHIGH'), 'xhigh');
  assert.equal(normalizeReasoningMode('乱填'), 'default');
});

test('阶梯基数封顶 32768（65536 装不进超时，最高档会必然超时）', () => {
  assert.match(SSRC, /Math\.min\(Math\.max\(n, 1024\), 32768\)/,
    'settings.js 里的阶梯基数封顶不是 32768');
});


test('本地推理说明不能把所有模型声称不支持',()=>{
 assert.doesNotMatch(SRC,/本地模型不支持 thinking/);
 assert.match(SRC,/推理控制依赖所选模型和端点支持/);
});
