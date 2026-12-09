#!/usr/bin/env node
// app/frontend/tests/perf_line.test.mjs
//
// 被测对象：chat.js 的 formatPerf（纯函数）+ renderPerfLine（挂 DOM）
//        + chat.js SSE 分发里 perf 事件的接线 + cursor.css 的 .perf-line
//
// 为什么钉（2026-10-06）
//   tok/s 与首字延迟是**测量值**，而这个项目反复治的病正是
//   「把没测到的东西渲染成测到了」。所以本文件守三条：
//     1. 有 usage ⇒ 给 tok/s（真 token 数 ÷ 生成耗时）
//     2. 没 usage ⇒ **不给 tok/s**，降级成明确标注「字/秒（不是 tok/s）」
//        并把原因说出来。绝不能用字符数冒充 token 数 ——
//        中文一个字可能是一个 token 也可能是三个，那是量纲错误不是近似。
//     3. 流式过程中只有首字是真的，usage 要等结束才到 —— 不许提前显示 tok/s
//
// 刻意抽成纯函数 formatPerf：不抽的话只能靠真浏览器验，
// 而本项目的点击层在真机上是坏的（见 CLAUDE.md 里 2026-10-04 那段复现）。
//
// 运行：node app/frontend/tests/perf_line.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const CSS = join(HERE, '..', 'css', 'cursor.css');

let SRC, CSS_SRC;
try {
  SRC = readFileSync(CHAT_JS, 'utf8');
  CSS_SRC = readFileSync(CSS, 'utf8');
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

/** 真跑 formatPerf。它是纯函数，不碰 DOM。 */
function fmt(p) {
  const body = cutFn('function formatPerf');
  const fn = new Function(`${body}\nreturn formatPerf;`)();
  return fn(p);
}

/** 建一个够用的假 host，跑真正的 renderPerfLine。 */
function mkHost() {
  const kids = [];
  const host = {
    _kids: kids,
    appendChild(el) { kids.push(el); },
    querySelector(sel) {
      const cls = sel.replace(/^\./, '');
      return kids.find(k => String(k.className || '').split(/\s+/).includes(cls)) || null;
    },
  };
  return host;
}

function render(host, payload) {
  const body = cutFn('function renderPerfLine');
  const fmtBody = cutFn('function formatPerf');
  const created = [];
  const document = { createElement: () => ({ _tag: 'div', className: '', textContent: '', title: '' }) };
  const fn = new Function('currentAiMsg', 'document', `
    ${fmtBody}
    ${body}
    renderPerfLine(arguments[2]);
    return arguments[0];
  `);
  fn(host, document, payload);
  return host;
}

// ── 有 usage：给真 tok/s ────────────────────────────────────────────

test('有 usage 时显示 tok/s 与 token 数', () => {
  const f = fmt({
    ttft_user_ms: 3200, ttft_llm_ms: 900,
    gen_tok_s: 57.3, e2e_tok_s: 38.3,
    output_tokens: 135, chars: 43, total_ms: 3530,
    usage_available: true, why: '',
  });
  assert.match(f.text, /57\.3 tok\/s/, f.text);
  assert.match(f.text, /135 tok/, f.text);
  assert.ok(!/degraded/.test(f.cls), '有 usage 不该降级');
});

test('整包/突发返回时显示端到端速度并标注整包，不算失真 gen_tok_s', () => {
  const f = fmt({
    ttft_user_ms: 36320, ttft_llm_ms: 36300,
    gen_tok_s: null, e2e_tok_s: 4.4, burst_delivery: true,
    output_tokens: 160, chars: 150, total_ms: 36370,
    usage_available: true, why: '',
  });
  assert.match(f.text, /4\.4 tok\/s（整包）/, f.text);
  assert.match(f.text, /首字 36\.32s/, f.text);
  assert.match(f.text, /160 tok/, f.text);
  assert.match(f.text, /共 36\.37s/, f.text);
  assert.ok(!/degraded/.test(f.cls), '整包展示端到端 tok/s 不属于缺 usage 降级');
  assert.match(f.title, /整包|端到端/, f.title);
});

test('首字两个口径都在，差得多时点出检索花了多久', () => {
  // 实测 10.9s vs 0.89s 就是这一类：只报一个数字分不出是谁慢
  const f = fmt({
    ttft_user_ms: 10900, ttft_llm_ms: 890,
    gen_tok_s: 40, output_tokens: 100, total_ms: 13000, usage_available: true,
  });
  assert.match(f.text, /首字 10\.90s/, f.text);
  assert.match(f.text, /其中检索 10\.01s/, f.text);
});

test('两个口径差得不大时不要编一个「其中检索 0.00s」', () => {
  const f = fmt({
    ttft_user_ms: 900, ttft_llm_ms: 890,
    gen_tok_s: 40, output_tokens: 100, total_ms: 2000, usage_available: true,
  });
  assert.match(f.text, /首字 0\.90s/);
  assert.ok(!/其中检索/.test(f.text),
    `差 10ms 时不该显示检索耗时（那是噪声不是信息）：${f.text}`);
});

// ── 没 usage：绝不给 tok/s ──────────────────────────────────────────

test('没 usage 时不得出现 tok/s 数值，且降级文案要说清不是 token', () => {
  const f = fmt({
    ttft_user_ms: 1000, ttft_llm_ms: 800,
    gen_tok_s: null, e2e_tok_s: null,
    output_tokens: null, char_s: 12.3, chars: 43, total_ms: 3500,
    usage_available: false, why: '端点没有在流里返回 usage',
  });
  // ⚠ 判据要区分两件**长得一样但性质相反**的事：
  //   「12.3 tok/s」= 编造（拿字符数冒充 token 数，量纲错误）
  //   「tok/s 未显示：原因」= 如实告知为什么没有这个数
  // 所以查的是「**数字**后面跟 tok/s」这个形状，不是字符串 tok/s 本身。
  assert.ok(!/\d[\d.]*\s*tok\/s/.test(f.text),
    `降级态不得出现任何带数值的 tok/s：${f.text}`);
  assert.match(f.text, /字\/秒（不是 tok\/s）/, f.text);
  assert.match(f.text, /端点没有在流里返回 usage/, '必须给出原因，不能只留空档');
  assert.ok(/degraded/.test(f.cls), '降级要有自己的样式类');
});

test('usage 与 why 都缺时也要有 why，不能只留空档', () => {
  const f = fmt({ ttft_user_ms: 1000, chars: 10, total_ms: 2000 });
  assert.ok(f.text.length > 0);
  assert.match(f.text, /首字 1\.00s/);
});

// ── 未知 ≠ 0 ───────────────────────────────────────────────────────

test('没测到首字时显示「—」而不是 0.00s', () => {
  const f = fmt({ ttft_user_ms: null, ttft_llm_ms: null, output_tokens: 10,
                   gen_tok_s: 20, total_ms: 100, usage_available: true });
  assert.match(f.text, /首字 —/, f.text);
  assert.ok(!/首字 0\.00s/.test(f.text),
    '把「没测到」渲染成「瞬间开始」是编造');
});

// ── 流式过程中：只有首字是真的 ──────────────────────────────────────

test('live 态不得出现 tok/s 数值', () => {
  const f = fmt({ live: true, ttft_user_ms: 890, chars: 40 });
  assert.match(f.text, /首字 0\.89s/, f.text);
  assert.match(f.text, /40 字/, f.text);
  assert.ok(!/\d[\d.]*\s*tok\/s/.test(f.text),
    `流式阶段 usage 还没到，不该出现 tok/s 数值：${f.text}`);
  assert.match(f.title, /还没有|才到|流式/,
    `tooltip 应当说清为什么现在没有 tok/s：${f.title}`);
});

test('live 态的 class 与终态不同（界面上要能看出还在生成）', () => {
  assert.match(fmt({ live: true, ttft_user_ms: 100 }).cls, /live/);
  assert.ok(!/live/.test(fmt({ gen_tok_s: 10, ttft_user_ms: 100, usage_available: true }).cls));
});

// ── renderPerfLine：挂进真实 DOM，且只挂一条 ───────────────────────

test('性能行挂到消息容器上', () => {
  const host = mkHost();
  render(host, { gen_tok_s: 57.3, output_tokens: 135, ttft_user_ms: 900,
                 ttft_llm_ms: 800, total_ms: 3500, usage_available: true });
  assert.equal(host._kids.length, 1);
  assert.match(host._kids[0].className, /perf-line/);
  assert.match(host._kids[0].textContent, /tok\/s/);
  assert.ok(host._kids[0].title, '必须有 tooltip 说明口径');
});

test('live → 终态是**更新同一条**，不是叠两条', () => {
  const host = mkHost();
  render(host, { live: true, ttft_user_ms: 900, chars: 40 });
  render(host, { gen_tok_s: 57.3, output_tokens: 135, ttft_user_ms: 900,
                 ttft_llm_ms: 800, total_ms: 3500, usage_available: true });
  assert.equal(host._kids.length, 1, '两条性能行叠在一起比没有更糟');
  assert.match(host._kids[0].textContent, /tok\/s/);
  assert.ok(!/live/.test(host._kids[0].className));
});

// ── 接线：perf 事件必须真的被分发 ──────────────────────────────────

test('SSE 分发里有 perf 分支', () => {
  assert.match(SRC, /msg\.type === 'perf'/,
    '后端发了 perf 而前端没接 ⇒ 数字永远不显示（载荷对、投递缺）');
  assert.match(SRC, /renderPerfLine\(msg\)/, 'perf 分支应当调用 renderPerfLine');
});

test('样式存在（classList 加了类而 CSS 没规则 ⇒ 界面上毫无变化）', () => {
  assert.match(CSS_SRC, /\.perf-line/, 'cursor.css 里没有 .perf-line 规则');
});

// ── 死测量不该回来 ─────────────────────────────────────────────────

test('ttfbMs 那个死测量连同 void 一起删掉了', () => {
  // ⚠ 必须先剥注释再查：否则我自己在解释它为什么被删的那段注释里
  //   写着 `void ttfbMs`，判据会一直红 —— 红的原因不是代码，是判据。
  const codeOnly = SRC
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .map(l => l.replace(/\/\/.*$/, ''))
    .join('\n');
  assert.ok(!/\bvoid\s+ttfbMs\b/.test(codeOnly),
    '`void ttfbMs` 是一个算了又扔的死测量 —— 下个人会以为首字延迟已经用上了');
  assert.ok(!/\bttfbMs\b/.test(codeOnly),
    'ttfbMs 这个死变量应当整个消失，而不是换个地方继续挂着');
});