/**
 * app/frontend/tests/cite_jump_section.test.mjs
 *
 * 从引用跳到论文时，要落在**引用所在的那一节**。
 *
 * ## 实测（2026-10-03，真库 10 个真实查询 × top4）
 *
 * 35 条可定位引用的 section 序号（0 = 论文第一个小节）：
 *
 *     落在第 1 个小节     0/35 =  0%
 *     前 3 个             2/35 =  6%
 *     前 5 个            10/35 = 29%
 *     前 10 个           16/35 = 46%
 *     中位序号 13，最大 43
 *
 * 也就是说**没有一条**引用在开头。引用来源本来就带着小节 ——
 * 弹窗里就显示着「（3.2 Our Contributions）」，后端 `get_fulltext(paper_id,
 * section)` 也一直支持按小节取 —— 但跳转这一步只传了 `paper_id`，
 * 把这个信号扔了。用户点完「打开论文全文」看到的是论文开头。
 *
 * 这属于本项目反复出现的那一类：**载荷正确、投递位置把它丢了**。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');
const CHAT = readFileSync(join(HERE, '..', 'js/chat.js'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

/** 剥掉注释，只留可执行代码 —— 否则判据会命中解释这件事的那几行。 */
function code(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

// ── 1. 弹窗把小节存下来 ──────────────────────────────────────────

test('★ 引用弹窗把小节存到按钮上（这是唯一能把它送到正确位置的机会）', () => {
  const fn = code(cutFn(CHAT, 'function _showCitPopover('));
  assert.ok(/paperSection\s*=/.test(fn),
    '没有把 section 存到按钮上 —— 点「打开论文全文」只知道是哪篇，' +
    '不知道是哪一节');
  assert.ok(/src\.section/.test(fn), '存的不是引用自带的小节名');
});

test('★ 点击时把这一节一起传下去', () => {
  const fn = code(cutFn(CHAT, 'function _ensureCitPopover('));
  const at = fn.indexOf('openPaper(');
  assert.ok(at > 0, '找不到 openPaper 调用');
  const call = fn.slice(at, at + 200);
  assert.ok(/paperSection/.test(call),
    'openPaper 仍然只收到 paper_id —— 引用自带的 section 在这一步被扔了：' +
    call.slice(0, 90));
});

// ── 2. openPaper 落到那一节 ──────────────────────────────────────

test('openPaper 收下 section 并记成待跳转目标', () => {
  const fn = code(cutFn(PAPERS, 'function openPaper('));
  assert.ok(/function openPaper\(\s*id\s*,\s*section\s*\)/.test(fn),
    'openPaper 没接第二个参数');
  assert.ok(/jumpSection\s*=/.test(fn), '没有记下待跳转的小节');
});

test('★ 详情加载完自动取那一节', () => {
  const fn = code(cutFn(PAPERS, 'function openPaper('));
  const at = fn.indexOf('jumpSection');
  const tail = fn.slice(at);
  assert.ok(/loadFulltext\(\s*jump\s*\)/.test(tail),
    '没有按那一节取正文 —— 用户点完还是停在论文开头，等于没改');
});

test('★ 取完就把目标清掉，不能带到下一篇', () => {
  const fn = code(cutFn(PAPERS, 'function openPaper('));
  const read = fn.indexOf('jumpSection ||');
  const clear = fn.indexOf("_lib.jumpSection = ''", read);
  assert.ok(read > 0, '没有读 jumpSection');
  assert.ok(clear > read, '读了却没清 —— 上一条引用的小节会跳到下一篇论文上');
});

test('返回列表时也清掉', () => {
  const fn = code(cutFn(PAPERS, 'function closeDetail('));
  assert.ok(/jumpSection\s*=\s*''/.test(fn),
    'closeDetail 没清 jumpSection —— 小节目标会跨次打开滞留');
});

// ── 3. 没有小节时行为不变 ────────────────────────────────────────

test('没有小节时不自动取全文（从论文库列表点进来行为与以前一致）', () => {
  const fn = code(cutFn(PAPERS, 'function openPaper('));
  const at = fn.indexOf('loadFulltext(jump)');
  assert.ok(at > 0, '找不到自动取全文的分支');
  const seg = fn.slice(Math.max(0, at - 220), at + 40);
  assert.ok(/if\s*\(\s*jump\s*\)/.test(seg),
    '没有用 if (jump) 门控 —— 从列表点进任何论文都会自动拉全文，' +
    '这是对既有行为的一次未经要求的改动');
});

// ── 4. 后端契约：这个端点真的支持按小节取 ───────────────────────

test('★ 前后端用的是同一个取全文入口（带 section 的那个）', () => {
  assert.ok(/function fulltextUrl\([^)]*section/s.test(PAPERS),
    'papers.js 里找不到带 section 的全文 URL 构造函数');
  const fn = code(cutFn(PAPERS, 'function loadFulltext('));
  assert.ok(/fulltextUrl\(\s*pid\s*,\s*want\s*\)/.test(fn),
    'loadFulltext 没有把 section 传给请求 —— 小节参数到不了后端');
});
