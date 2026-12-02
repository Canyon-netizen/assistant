#!/usr/bin/env node
// app/frontend/tests/web_search_toggle_truth.test.mjs
//
// 被测对象：chat.js 的 syncWebSearchToggle + index.html 的 .from-settings 样式
//        + settings.html 里「搜索源」那段说明
//
// 为什么钉（2026-10-06 用户实测）：
//   1. 用户问「我没点联网，它为啥自己联网了」——因为这个 ON 有两个来源
//      （用户本次点的 / 设置默认值顶上来），界面上长得一模一样。
//      `touched !== '1'` 时 box.checked 被 _webSearchDefaultCache 直接覆盖，
//      而 title 统一写「已开启」——用户无从判断自己是不是要的。
//   2. 设置面板原文写「中文 query 或非学术问题会自动落到下一个源」。
//      实测 `resolve_order('arxiv') == ['arxiv']` —— 默认配置下**只有一个源**，
//      没有下一个可顺延。这句是假的，照它做判断会被误导。
//
// 刻意**真调用函数 + 查真实 DOM**：只看源码能证明「写得像」，
// 证明不了「走到��」—— 历史上就因为只对源码做正则匹配漏掉过断链
// （见 chat.js 里 renderWebSearchWarning 那段注释）。
//
// 运行：node app/frontend/tests/web_search_toggle_truth.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const INDEX_HTML = join(HERE, '..', 'index.html');
const CHAT_BLOCKS_CSS = join(HERE, '..', 'css', 'chat-blocks.css');
const SETTINGS_HTML = join(HERE, '..', 'components', 'settings.html');

let SRC, INDEX, BLOCK_CSS, SETTINGS;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  INDEX = readFileSync(INDEX_HTML, 'utf8');
  BLOCK_CSS = readFileSync(CHAT_BLOCKS_CSS, 'utf8');
  SETTINGS = readFileSync(SETTINGS_HTML, 'utf8');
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

/** 建一个够用的假 box，跑真正的 syncWebSearchToggle，回报它留下的痕迹。 */
function runToggle({ checked, touched, defCache }) {
  const box = {
    id: 'web-search-toggle',
    checked: !!checked,
    title: '',
    classList: {
      _s: new Set(),
      toggle(c, on) { if (on) this._s.add(c); else this._s.delete(c); },
      contains(c) { return this._s.has(c); },
    },
    dataset: {},
  };
  if (touched) box.dataset.touched = touched;

  const body = cutFn('function syncWebSearchToggle')
    .replace('document.getElementById', 'GETBOX')
    .replace('_webSearchDefaultCache', JSON.stringify(defCache));

  const fn = new Function('GETBOX', 'box', 'document', `
    ${body}
    syncWebSearchToggle();
    return box;
  `);
  return fn(() => box, box, { getElementById: () => box });
}

// ── 第三态：亮着，但不是我点的 ──────────────────────────────────────

test('设置默认值顶上来时，title 必须说清不是用户点的', () => {
  const box = runToggle({ checked: false, touched: null, defCache: true });
  assert.equal(box.checked, true, '前提：默认值确实把它顶亮了');
  assert.match(box.title, /设置/, `title 应当指向设置，实际：${box.title}`);
  assert.match(box.title, /不是你|不是这次/, `title 应当否认是用户点的，实际：${box.title}`);
});

test('设置来源要落在 from-settings 类上（不是只有 title）', () => {
  const box = runToggle({ checked: false, touched: null, defCache: true });
  assert.ok(box.classList.contains('from-settings'),
    '光有 title 不够：加一个可查的类，样式和判据都靠它');
});

test('用户本次点开后，不得再挂着 from-settings', () => {
  // ⚠ touched==='1' 时 syncWebSearchToggle **不会**改写 box.checked
  //   （真实流程：toggleWebSearch 先翻转 checkbox，再调它来刷新样式）。
  //   所以这里必须传 checked:true 去模拟「用户刚点开」；
  //   传 false 会得到 checked 保持 false —— 那是桩建错了，不是代码错了。
  const box = runToggle({ checked: true, touched: '1', defCache: true });
  assert.equal(box.checked, true, '前提：用户点了就是开');
  assert.ok(!box.classList.contains('from-settings'),
    '用户亲手开的就不该再被标成「设置开的」');
  assert.ok(!/不是你|不是这次/.test(box.title),
    `用户自己开的，title 不该说不是他点的：${box.title}`);
});

test('用户本次点关后，也不该挂 from-settings', () => {
  const box = runToggle({ checked: false, touched: '1', defCache: true });
  assert.equal(box.checked, false, 'touched 后以 checkbox 自己的状态为准');
  assert.ok(!box.classList.contains('from-settings'));
  assert.ok(!box.classList.contains('on'));
});

test('关闭态不挂 from-settings', () => {
  const box = runToggle({ checked: false, touched: '1', defCache: false });
  assert.equal(box.checked, false);
  assert.ok(!box.classList.contains('from-settings'));
});

test('出厂默认是关的 ⇒ 关态文案不得说成已经开着', () => {
  const box = runToggle({ checked: false, touched: null, defCache: false });
  assert.equal(box.checked, false);
  assert.match(box.title, /关闭|不联网/);
  assert.ok(!box.classList.contains('on'));
});

// ── from-settings 必须真的有样式，否则那个类等于没加 ────────────────

test('from-settings 有对应样式', () => {
  assert.ok(INDEX.includes('/static/css/chat-blocks.css'), 'index.html 未挂载 chat-blocks.css');
  assert.match(BLOCK_CSS, /#web-search-toggle\.from-settings/,
    'classList 加了 from-settings，但 CSS 里没有对应规则 ⇒ 界面上毫无变化');
});

// ── 设置面板的「搜索源」说明不得承诺不存在的顺延 ────────────────────

test('设置面板不得说「会自动落到下一个源」', () => {
  // 原文：它只覆盖论文，且元数据是英文的 —— 中文 query 或非学术问题会自动落到下一个源。
  assert.ok(!/会自动落到下一个源/.test(SETTINGS),
    '默认 provider=arxiv 时 resolve_order 只有一个源，没有下一个可顺延');
  assert.ok(!/会自动落到下一个源/.test(INDEX),
    'index.html 里的静态 title 也不该承诺顺延');
});

test('设置面板要点明单源不会换源', () => {
  assert.match(SETTINGS, /不会自动换源|只有这一条腿|只有.*一条腿/,
    '必须说清「选具体源 = 只有一条腿」这件事，否则用户默认以为还有后备');
});

test('设置面板要点明默认只覆盖论文', () => {
  assert.match(SETTINGS, /只覆盖论文/,
    '「联网搜索」这个名字卖的东西比 arXiv 能给的多');
});

// ── 静态 title 也不该说谎 ──────────────────────────────────────────

test('开关的静态 title 不得承诺「联网搜索」', () => {
  const m = INDEX.match(/id="web-search-toggle"[\s\S]{0,300}?title="([^"]*)"/);
  assert.ok(m, '找不到开关的 title');
  assert.ok(!/联网搜索：/.test(m[1]),
    `静态 title 仍叫「联网搜索」：${m[1]}`);
  assert.match(m[1], /搜索源|资料/, `静态 title 应指向真实能力：${m[1]}`);
});
