#!/usr/bin/env node
// app/frontend/tests/statusbar_llm_honesty.test.mjs
//
// 被测对象：状态栏最左边那一格「LLM 到底通不通」——index.html 的初始文案、
// css/cursor.css 的 .status-dot 默认色、chat.js 的 refreshHealth() 上色逻辑。
//
// 为什么钉（真机实测，不是推测）
//   2026-10-03 在真机上点出来的：`index.html` 把初始状态**写死**成
//   `<span id="status-llm">connected</span>`，而 `.status-dot` 的背景色
//   写死 `var(--success)`（绿），并且**一个状态变体都没有**。
//
//   ⇒ 刷新健康度这件事（`/api/llm/status`）只要还没回来，或者启动链
//     卡住根本没跑到 refreshHealth()，界面上就一直摆着
//     「🟢 connected」。
//     实测那一轮：/api/llm/status 一次都没被调到，这一格仍然是绿色 connected，
//     而 provider / model 两格都是 `-`（初始文本，同样没被填）。
//     **一个从没被测量过的肯定结论**，正好是本项目明令消灭的那一类。
//
//   同一个 footer 里紧挨着的 #health-badge 就是对的：它的初始文案是
//   「… 环境检查中」、.unknown 态是中性灰，注释里明写「未知 ≠ 正常」。
//   两格汇报的是同一批运行时状态，不能一个测了再说、另一个先把结论写死。
//
// ⚠ 三条查源码形态的断言**都必须先剥注释**：
//   本次改动在 index.html / cursor.css / chat.js 三处都写了长注释，
//   注释里逐字出现了 `connected`、`is-ok`、`--success` ——
//   不剥就会自己判自己绿（这是本目录的老坑，web_search_started 同款）。
//
// 运行：node app/frontend/tests/statusbar_llm_honesty.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const INDEX_HTML = readFileSync(join(HERE, '..', 'index.html'), 'utf8');
const CURSOR_CSS = readFileSync(join(HERE, '..', 'css', 'cursor.css'), 'utf8');
const CHAT_JS = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

// 剥 HTML 注释 / 整行 JS 注释 / CSS 整行注释
const HTML_SRC = INDEX_HTML.replace(/<!--[\s\S]*?-->/g, '');
const JS_SRC = CHAT_JS.replace(/^[ \t]*\/\/[^\n]*$/gm, '');
const CSS_SRC = CURSOR_CSS.replace(/^[ \t]*\/\*[\s\S]*?\*\/$/gm, '').replace(/\/\*[\s\S]*?\*\//g, '');

/** #status-llm 这个 span 的初始（HTML 里写死的）文本 */
function initialLlmText() {
  const m = HTML_SRC.match(/<span[^>]*id="status-llm"[^>]*>([\s\S]*?)<\/span>/);
  assert.ok(m, 'index.html 里找不到 #status-llm');
  return m[1].trim();
}

/** .status-dot { ... } 这条规则体（取第一个，即基础规则） */
function baseDotRule() {
  const m = CSS_SRC.match(/\.status-dot\s*\{([^}]*)\}/);
  assert.ok(m, 'cursor.css 里找不到 .status-dot 规则');
  return m[1];
}

// ── 初始文案不许是肯定结论 ───────────────────────────────────────

test('#status-llm 的初始文本不许是「已连接」这类肯定结论', () => {
  const t = initialLlmText();
  assert.notEqual(t, 'connected',
    '初始就写死 connected —— 探测还没跑，界面上已经宣布结论了');
  // 「检测中 / 未知 / —」这类中性态才算数
  assert.ok(t.length > 0, '初始文本是空的，界面上这一格是空的');
  assert.match(t, /检测中|未知|—/,
    '初始文本既不是中性态也不是肯定结论，说不清它代表什么：' + t);
});

test('index.html 里的初始文本不许是任何形式的「connected」', () => {
  // 防止有人把文案改成「已连接」「Connected」之类绕过去
  assert.ok(!/connected|已连接/i.test(initialLlmText()),
    '初始文本仍然是肯定结论：' + initialLlmText());
});

// ── 圆点默认不许是绿的 ───────────────────────────────────────────

test('.status-dot 的默认背景不许是 --success', () => {
  const rule = baseDotRule();
  assert.ok(!/var\(\s*--success\s*\)/.test(rule),
    '默认色就是绿的 —— 探测没回来时用户看到的是「已连接」：\n' + rule);
});

test('.status-dot 必须有 ok / warn / error 三个状态变体', () => {
  for (const s of ['is-ok', 'is-warn', 'is-error']) {
    assert.ok(new RegExp('\\.status-dot\\.' + s + '\\s*\\{').test(CSS_SRC),
      '缺 .status-dot.' + s + ' —— 没有它，refreshHealth 上不了色');
  }
});

// ── refreshHealth 必须真的按探测结果上色 ─────────────────────────

test('refreshHealth 必须拿到 status-dot 并按 active 上色', () => {
  assert.match(JS_SRC, /getElementById\(['"]status-dot['"]\)|el\(['"]status-dot['"]\)/,
    'refreshHealth 从头到尾没碰过 #status-dot —— 新加的三态没人驱动');
  assert.match(JS_SRC, /is-ok/,
    '探测成功时没有上 is-ok');
  assert.match(JS_SRC, /is-warn/,
    '探测不到可用 LLM 时没有上 is-warn');
});

/** refreshHealth() 的函数体（从它自己的声明切出来，别拿全文件的第一个 catch 充数） */
function refreshHealthBody() {
  const i = JS_SRC.indexOf('async function refreshHealth(');
  assert.ok(i >= 0, 'chat.js 里找不到 refreshHealth()');
  const j = JS_SRC.indexOf('\n  }', i);
  assert.ok(j > i, 'refreshHealth() 的函数体切不开（判据装置坏了，不是产品坏了）');
  return JS_SRC.slice(i, j);
}

test('探测请求本身失败时圆点必须是 error 态，不许留在中性灰', () => {
  const body = refreshHealthBody();
  const i = body.indexOf('} catch (e) {');
  assert.ok(i >= 0, 'refreshHealth 里没有 catch 分支');
  const tail = body.slice(i);
  assert.match(tail, /is-error/,
    '探测失败时圆点没变 —— 界面停在「检测中…」和上一次的颜色上，' +
    '用户分不清是没测还是没连上');
});

// ── 不许把中性态又变回肯定态 ───────────────────────────────────

test('provider / model 两格的初始占位符保持 "-"（它们本来就还没被填）', () => {
  const m = HTML_SRC.match(/id="status-provider"[^>]*>([^<]*)</);
  assert.ok(m, '找不到 #status-provider');
  assert.match(m[1], /-\s*$/,
    'provider 初始值不再是占位符：' + m[1]);
});
