#!/usr/bin/env node
// app/frontend/tests/web_search_skip.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 renderWebSearchSkipped
//        + index.html 里提示行/关闭态的 CSS
//
// 为什么钉：2026-10-01 用户要求「联网开关保持默认关闭，但要更好找」。
// 光调样式不够 —— 真正的毛病是**用户发完消息才发现这次没联网**，
// 而那时答案已经生成、回不去了。所以后端加了 web_search_skipped 事件，
// 前端必须把它画出来，且必须能一键开启。
//
// 刻意**真渲染 + 真点按钮**，不做源码断言：源码能证明"写得像"，
// 证明不了"走到了"。历史上就因为只看代码漏掉过断链。
//
// 运行：node app/frontend/tests/web_search_skip.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const CHAT_BLOCKS_CSS = join(HERE, '..', 'css', 'chat-blocks.css');

let SRC, HTML, BLOCK_CSS;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  HTML = readFileSync(INDEX_HTML, 'utf8');
  BLOCK_CSS = readFileSync(CHAT_BLOCKS_CSS, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return SRC.slice(start, end);
}

const SKIP_FN = cutFn('function renderWebSearchSkipped');

/**
 * 真渲染。
 *
 * currentAiMsg 是 chat.js 里的模块级变量，切出来的函数会以自由变量引用它，
 * 所以必须作为形参注入（否则 ReferenceError，表现为「所有用例一起红」）。
 * 同样要注入 escapeHtml / document / syncWebSearchToggle / toast —— 注入清单
 * 必须与函数实际引用的名字一致。
 */
function setup() {
  const make = new Function(
    'escapeHtml', 'document', 'currentAiMsg', 'syncWebSearchToggle', 'toast',
    'return ' + SKIP_FN);
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  const clickHandlers = [];
  const host = { appended: [], appendChild(c) { this.appended.push(c); } };

  // 一个能被 querySelector('.web-search-skip-btn') 命中的元素
  const btn = {
    addEventListener(ev, fn) { if (ev === 'click') clickHandlers.push(fn); },
  };
  const box = {
    innerHTML: '', className: '',
    querySelector(sel) { return sel === '.web-search-skip-btn' ? btn : null; },
  };

  const toggle = { checked: false, dataset: {}, title: '' };
  let syncCount = 0;
  let toastArgs = null;
  const documentStub = {
    createElement: () => box,
    getElementById: (id) => (id === 'web-search-toggle' ? toggle : null),
  };
  const fn = make(escaped, documentStub, host, () => { syncCount++; },
    (...a) => { toastArgs = a; });
  return { fn, host, btn, clickHandlers, toggle,
    get syncCount() { return syncCount; },
    get toastArgs() { return toastArgs; } };
}

// ────────── 渲染 ──────────

test('本次没联网这件事必须显示出来', () => {
  const { fn, host } = setup();
  fn({ reasons: ['开关未开启'], hint: '需要最新资料时可以开启联网' });
  assert.equal(host.appended.length, 1, '提示行根本没被插进气泡');
  assert.ok(/本次未联网/.test(host.appended[0].innerHTML));
  assert.ok(/开关未开启/.test(host.appended[0].innerHTML), '跳过原因没显示');
});

test('多个原因都要列出来', () => {
  const { fn, host } = setup();
  fn({ reasons: ['开关未开启', '工作流内已完成检索'] });
  const html = host.appended[0].innerHTML;
  assert.ok(/开关未开启/.test(html) && /工作流内已完成检索/.test(html));
});

test('reasons 为空时不画', () => {
  const { fn, host } = setup();
  fn({ reasons: [] });
  assert.equal(host.appended.length, 0, '空 reasons 还画一行是纯噪声');
});

test('没有 currentAiMsg 时安静返回', () => {
  const make = new Function('escapeHtml', 'document', 'currentAiMsg',
    'syncWebSearchToggle', 'toast', 'return ' + SKIP_FN);
  const escaped = s => String(s == null ? '' : s);
  const boom = { createElement() { throw new Error('不该走到这里'); },
                 getElementById() { return null; } };
  // currentAiMsg 为 null：不能抛
  const fn = make(escaped, boom, null, () => {}, () => {});
  fn({ reasons: ['开关未开启'] });   // 不抛即通过
});

// ────────── 转义 ──────────

test('原因文本必须转义', () => {
  const { fn, host } = setup();
  fn({ reasons: ['<img src=x onerror=alert(1)>'] });
  const html = host.appended[0].innerHTML;
  assert.ok(!html.includes('<img'), 'reasons 来自后端拼接，不能裸进 innerHTML');
  assert.ok(html.includes('&lt;img'));
});

test('hint 也要转义', () => {
  const { fn, host } = setup();
  fn({ reasons: ['开关未开启'], hint: '<b>x</b>' });
  assert.ok(!host.appended[0].innerHTML.includes('<b>'));
});

// ────────── 真点按钮 ──────────

test('点了按钮要真的把联网打开', () => {
  const { fn, host, clickHandlers, toggle } = setup();
  fn({ reasons: ['开关未开启'], hint: '可以开启' });
  assert.equal(clickHandlers.length, 1, '按钮没绑 click，点不动');
  clickHandlers[0]();
  assert.equal(toggle.checked, true, '点了之后开关还是关的');
});

test('必须置 touched=1，否则开关会被打回去', () => {
  // _webSearchEnabled 只在 touched==='1' 时才认显式状态，syncWebSearchToggle
  // 在 touched !== '1' 时用默认值覆盖 checked。只改 checked 不改 touched，
  // 表现就是「点了没反应」—— 这个坑专门留一条用例钉住。
  const { fn, clickHandlers, toggle } = setup();
  fn({ reasons: ['开关未开启'] });
  clickHandlers[0]();
  assert.equal(toggle.dataset.touched, '1');
});

test('点完要同步一次 UI 并给用户一个确认', () => {
  // ⚠ 刻意**不**解构 syncCount / toastArgs：它们是 getter，解构会在
  //   赋值那一刻就求值一次，把值冻在 0，断言永远失败而代码其实是对的。
  //   （本条就是这么红过一次 —— 红的是测试，不是实现。）
  const env = setup();
  env.fn({ reasons: ['开关未开启'] });
  env.clickHandlers[0]();
  assert.ok(env.syncCount >= 1, '没调 syncWebSearchToggle，按钮样式不会更新');
  assert.ok(env.toastArgs && env.toastArgs.length > 0,
    '状态变了但一句话都没有，用户不知道');
});

test('开关 DOM 不存在时点按钮不炸', () => {
  const make = new Function('escapeHtml', 'document', 'currentAiMsg',
    'syncWebSearchToggle', 'toast', 'return ' + SKIP_FN);
  const escaped = s => String(s == null ? '' : s);
  const clickHandlers = [];
  const btn = { addEventListener(e, f) { if (e === 'click') clickHandlers.push(f); } };
  const box = { innerHTML: '', className: '',
                querySelector: () => btn };
  const host = { appendChild() {} };
  const documentStub = { createElement: () => box, getElementById: () => null };
  const fn = make(escaped, documentStub, host, () => {}, () => {});
  fn({ reasons: ['开关未开启'] });
  clickHandlers[0]();   // 不抛即通过
});

// ────────── SSE 接线与 CSS ──────────

test('web_search_skipped 必须在 SSE 分发里单独处理', () => {
  assert.ok(/msg\.type === 'web_search_skipped'/.test(SRC),
    '后端发了事件前端没接，提示永远不会出现');
  const m = SRC.match(/msg\.type === 'web_search_skipped'\)\s*\{[^}]*\}/);
  assert.ok(m && /renderWebSearchSkipped/.test(m[0]),
    'web_search_skipped 分支里必须调 renderWebSearchSkipped');
  // 不能寄生在别的分支里：跳过与否和走没走编排是三件独立的事
  assert.ok(!/web_search_skipped[\s\S]{0,80}workflow_routing/.test(m ? m[0] : ''),
    '不能把跳过事件塞进 workflow_routing 分支');
});

test('提示行与关闭态的 CSS 必须真的存在', () => {
  assert.ok(HTML.includes('/static/css/chat-blocks.css'), 'index.html 未挂载 chat-blocks.css');
  for (const sel of ['.web-search-skip', '.web-search-skip-btn']) {
    assert.ok(BLOCK_CSS.includes(sel), `chat-blocks.css 缺 ${sel} —— 提示行会退化成裸文字`);
  }
  assert.ok(/#web-search-toggle:not\(\.on\)/.test(BLOCK_CSS),
    '关闭态没有任何视觉区分，在一排按钮里根本扫不出来');
});

test('颜色走主题变量，不写死', () => {
  const m = BLOCK_CSS.match(/\.web-search-skip[^{]*\{[^}]*\}/g) || [];
  assert.ok(m.length > 0, '找不到 .web-search-skip 规则');
  const rule = m.join('\n');
  assert.ok(/var\(--/.test(rule), '应走主题变量: %s', rule);
  assert.ok(!/#[0-9a-fA-F]{6}/.test(rule), '不该有硬编码色值: %s', rule);
});
