#!/usr/bin/env node
// app/frontend/tests/ccf_badge.test.mjs
//
// 被测对象：chat.js 的 ccfBadgeText / ccfBadgeHtml / ccfFilterLine
//        + renderWebSearchBlock 里徽章与过滤说明的接线
//        + index.html 的 🏅 开关与 .ccf-badge 样式
//
// 为什么钉（2026-10-06）
//   CCF A 徽章是**给一篇论文定性**。这个项目反复治的病是
//   「界面把没有依据的东西说成有依据」。这里守三条：
//     1. 依据来自 arXiv 上作者自述的 comment ⇒ **只能说「已录用」**，
//        写成「发表于」就是把录用说成发表。
//     2. 识别不出（ccf 为空）⇒ **不给任何标签**，更不能标成「非 A 类」
//        —— 识别不出只说明没有依据。
//     3. 「10 条里只剩 2 条」必须说出来，否则用户以为只搜到 2 篇。
//
// 刻意抽成纯函数：不抽就只能靠真浏览器验，而本项目的点击层在真机上是坏的
// （见 CLAUDE.md 里 2026-10-04 那段复现）。
//
// 运行：node app/frontend/tests/ccf_badge.test.mjs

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

/** 极简 escapeHtml，与 chat.js 同契约（只用来验「徽章里的文本被转义了」）。 */
function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function badgeText(ccf) {
  const fn = new Function(
    `${cutFn('function ccfBadgeText')}\nreturn ccfBadgeText;`)();
  return fn(ccf);
}

function badgeHtml(ccf) {
  // ccfBadgeHtml 内部调 ccfBadgeText ⇒ 两个都得注入，
  // 只注入一个的话测的是「函数没定义」，不是被测行为。
  const fn = new Function('escapeHtml',
    `${cutFn('function ccfBadgeText')}\n` +
    `${cutFn('function ccfBadgeHtml')}\nreturn ccfBadgeHtml;`)(escapeHtml);
  return fn(ccf);
}

function filterLine(payload) {
  const fn = new Function(
    `${cutFn('function ccfFilterLine')}\nreturn ccfFilterLine;`)();
  return fn(payload);
}

// ── 有依据：给徽章 ────────────────────────────────────────────────

test('登记在案：A 类会议与期刊都要打徽章', () => {
  assert.equal(
    badgeText({ venue: 'CVPR', kind: '会议', from_field: 'source', confidence: '记录在案' }),
    'CCF A 类会议 · CVPR');
  assert.equal(
    badgeText({ venue: 'TPAMI', kind: '期刊', from_field: 'source', confidence: '记录在案' }),
    'CCF A 类期刊 · TPAMI');
});

test('comment 依据必须说清是作者自述已录用，不得写成发表于', () => {
  const t = badgeText({
    venue: 'NeurIPS', kind: '会议',
    from_field: 'comment', confidence: '作者自述',
  });
  assert.match(t, /作者自述已录用/);
  // 这条是硬约定：arXiv comment 里写的是「已录用」，见刊是之后的事
  assert.ok(!t.includes('发表于'), '把「已录用」写成了「发表于」：' + t);
  assert.ok(t.includes('NeurIPS'));
});

// ── 没依据：不给标签 ──────────────────────────────────────────────

test('识别不出时不给任何标签', () => {
  assert.equal(badgeText(null), '');
  assert.equal(badgeText(undefined), '');
  assert.equal(badgeText({}), '');
  // 有 from_field 但没有 venue —— 半截数据不该渲染出半个标签
  assert.equal(badgeText({ from_field: 'comment' }), '');
});

test('识别不出时绝不标成「非 A 类」', () => {
  const t = badgeText(null) + filterLine({ ccf_filtered_out: 3 });
  assert.ok(!t.includes('非 A'), '把「没依据」渲染成了「确定不是 A」：' + t);
});

// ── 徽章 HTML 必须转义，且区分两档样式 ────────────────────────────

test('徽章文本被转义', () => {
  const h = badgeHtml({ venue: '<img src=x>', kind: '会议', from_field: 'source' });
  assert.ok(!h.includes('<img'), 'venue 原文被塞进 innerHTML 了：' + h);
  assert.ok(h.includes('&lt;img'));
});

test('登记在案与作者自述用不同的样式类', () => {
  const a = badgeHtml({ venue: 'CVPR', kind: '会议', from_field: 'source' });
  const b = badgeHtml({ venue: 'NeurIPS', kind: '会议', from_field: 'comment' });
  assert.match(a, /class="ccf-badge"/);
  assert.match(b, /ccf-badge selfreported/);
  // 两档必须在 CSS 里真的不同（虚线 vs 实线），否则徽章形同虚设
  assert.ok(HTML.includes('/static/css/chat-blocks.css'), 'index.html 未挂载 chat-blocks.css');
  const css = BLOCK_CSS.slice(BLOCK_CSS.indexOf('.ccf-badge {'));
  assert.match(css.slice(0, 1200), /\.ccf-badge\.selfreported[\s\S]*border-style:\s*dashed/);
});

test('没有徽章时不留空标签', () => {
  assert.equal(badgeHtml(null), '');
});

// ── 过滤说明 ──────────────────────────────────────────────────────

test('过滤掉几条就必须说几条，并解释「识别不出≠不是 A 类」', () => {
  const line = filterLine({
    ccf_filtered_out: 8,
    ccf_note: 'CCF 判定依据：arXiv 上作者自述的 comment',
  });
  assert.match(line, /8/);
  assert.match(line, /识别不出不等于不是 A 类|识别不出/);
  assert.match(line, /作者自述/);
});

test('一条没丢时不编过滤说明', () => {
  assert.equal(filterLine({ ccf_filtered_out: 0 }), '');
  assert.equal(filterLine({}), '');
  assert.equal(filterLine(null), '');
});

// ── 接线：结果块真的把徽章与说明渲染出去了 ─────────────────────────

test('结果块接上了徽章与过滤说明', () => {
  const body = cutFn('function renderWebSearchBlock');
  assert.match(body, /ccfBadgeHtml\(r\.ccf\)/, '每条结果没渲染徽章');
  assert.match(body, /ccfFilterLine\(payload\)/, '过滤说明没接上');
  assert.match(body, /web-search-ccfnote/, '说明没有落到 DOM 上');
  // 「N 条」必须把被过滤的数量也带出来
  assert.match(body, /未识别出 CCF A 类/);
});

// ── 开关 ──────────────────────────────────────────────────────────

test('composer 里有只看 CCF A 的开关', () => {
  assert.match(HTML, /id="ccf-only-toggle"/);
  assert.match(HTML, /onclick="toggleCcfOnly\(\)"/);
  // 出厂必须关：默认过滤会把「识别不出」的一大批无声丢掉
  const m = HTML.match(/id="ccf-only-toggle"[\s\S]{0,200}?data-on="(\d)"/);
  assert.ok(m, 'ccf-only-toggle 上没有 data-on');
  assert.equal(m[1], '0', '出厂默认开着「只看 A 类」');
});

test('开关状态随请求下发，且是真布尔', () => {
  assert.match(SRC, /body\.ccf_only\s*=\s*ccfOnlyEnabled\(\)/);
  // 后端只认真布尔；发字符串 "false" 会被当成开了
  const fn = new Function('document',
    `${cutFn('function ccfOnlyEnabled')}\nreturn ccfOnlyEnabled;`)(
    { getElementById: () => null });
  assert.equal(typeof fn(), 'boolean');
});

test('联网开关变化时同步 A 开关的说明', () => {
  assert.match(SRC, /syncWebSearchToggle\(\);[\s\S]{0,120}?syncCcfToggle\(\)/,
    '联网开关切换后没有同步 syncCcfToggle（title 会停在过期状态）');
});