/**
 * app/frontend/tests/paper_figures_ui.test.mjs
 *
 * 论文详情页的插图。
 *
 * ## 起因
 *
 * 详情页原来常驻一句：
 *   「插图 N 张在后端给的本地目录里（如 /Users/…/fig-001.webp），
 *     本应用没有静态挂载它们，所以这里不画图。」
 *
 * 真库实测（2026-10-03）：**826/837 篇有图**，中位 6 张/篇、最多 106 张、
 * 共 7570 张，100% 在磁盘上。后端那句「没有静态挂载路由」是**那时**的事实；
 * 现在有了 `GET /api/papers/{id}/figures` 与 `…/figures/{name}`，
 * 继续显示「不画图」就是把已经有的东西说成没有。
 *
 * ## 三条界面上的诚实性义务
 *
 * 1. **绝对路径不进 DOM**。详情接口给的是用户主机的目录结构，
 *    漏到页面上等于泄露。
 * 2. **过大/已丢的图要占位显示**。静默只显示"能出的那几张"，
 *    用户会以为这篇论文本来就只有这几张图。
 * 3. **加载失败要说出来**。原来那句"不画图"是永远不变的静态文案，
 *    用户看到它会以为图本来就不显示，而不会想到是请求失败了。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');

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

function code(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

// 跑真实的 renderFigureStrip：给它一个最小的 esc。
const stripFn = new Function(
  'esc',
  'return ' + cutFn(SRC, 'function renderFigureStrip(')
);
function renderStrip(items) {
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  return stripFn(esc)({ figs: items });
}

// ── 1. 能出的图真的渲染成 <img> ──────────────────────────────────

test('★ 能出的图渲染成 img，且用的是后端给的 url', () => {
  const html = renderStrip([
    { name: 'fig-001.webp', url: '/api/papers/p1/figures/fig-001.webp',
      bytes: 62708, missing: false, oversized: false },
  ]);
  assert.ok(/<img/.test(html), '没有渲染出 img：' + html);
  assert.ok(/src="\/api\/papers\/p1\/figures\/fig-001\.webp"/.test(html), html);
  assert.ok(/alt="fig-001\.webp"/.test(html), '没有 alt（读屏与加载失败时都该有）');
});

test('点击缩略图能在新标签打开原图', () => {
  const html = renderStrip([
    { name: 'fig-001.webp', url: '/api/papers/p1/figures/fig-001.webp',
      bytes: 1, missing: false, oversized: false },
  ]);
  assert.ok(/<a[^>]+target="_blank"/.test(html), '缩略图不能点开原图：' + html);
  assert.ok(/rel="noopener"/.test(html), '新标签必须带 rel=noopener：' + html);
});

// ── 2. 绝对路径不进 DOM ───────────────────────────────────────────

test('★ 插图区域里不出现本地绝对路径', () => {
  // 详情接口的 figures 字段是**本地绝对路径**（用户主机目录结构）。
  // 显示走 /api/papers/{id}/figures 拿到的 url，绝对路径只用来数"几张"。
  const html = renderStrip([
    { name: 'fig-001.webp', url: '/api/papers/p1/figures/fig-001.webp',
      bytes: 1, missing: false, oversized: false, path: '/Users/someone/secret/x.webp' },
  ]);
  assert.ok(!/\/Users\//.test(html), '本地绝对路径漏到界面上了：' + html);
});

test('详情渲染里也不直接把 figures 的路径打出来', () => {
  const fn = code(cutFn(SRC, 'function renderDetailHtml('));
  assert.ok(!/esc\(String\(figs\[0\]\)\)/.test(fn),
    '还在把本地绝对路径渲染出来 —— 那是用户主机的目录结构');
});

// ── 3. 过大 / 已丢的图要占位显示 ─────────────────────────────────

test('★ 过大和已丢的图都要占位，不能静默少掉', () => {
  const html = renderStrip([
    { name: 'fig-002.webp', url: null, bytes: 37748736,
      missing: false, oversized: true },
    { name: 'fig-003.webp', url: null, bytes: null, missing: true, oversized: false },
  ]);
  assert.ok(/过大/.test(html), '超大图没有占位说明：' + html);
  assert.ok(/找不到/.test(html), '已丢的图没有占位说明：' + html);
  assert.ok(!/<img/.test(html), '不能出的图不该渲染成 img（会去请求然后 413）');
});

test('占位上写得出多大', () => {
  const html = renderStrip([
    { name: 'fig-002.webp', url: null, bytes: 37748736,
      missing: false, oversized: true },
  ]);
  assert.ok(/36\s*MB|MB/.test(html) || /\d{4,}/.test(html),
    '没告诉用户这张图多大：' + html);
});

// ── 4. 加载失败 / 空态要说人话 ───────────────────────────────────

test('★ 加载失败时显示的是错误而不是"本来就没有"', () => {
  // 原来那句「本应用没有静态挂载它们，所以这里不画图」是**静态文案**，
  // 请求失败时它也在 —— 用户会以为图本来就不显示。
  const fn = code(cutFn(SRC, 'function renderDetailHtml('));
  assert.ok(!/本应用没有静态挂载/.test(fn),
    '那句静态文案还在 —— 请求失败时它也会显示');
  assert.ok(/figsError/.test(fn), '没有渲染 figsError');
  assert.ok(/figsLoading/.test(fn), '没有渲染加载中状态');
});

test('图清单为空时有一句可读的话', () => {
  const fn = cutFn(SRC, 'function renderFigureStrip(');
  assert.ok(/没有可显示的插图/.test(fn),
    '空清单没有兜底文案，界面上会是空白');
});

// ── 5. 懒加载与状态生命周期 ─────────────────────────────────────

test('★ 第一次点才去请求（详情页不该一打开就带 106 张图）', () => {
  const fn = code(cutFn(SRC, 'function onPanelClick('));
  const at = fn.indexOf("figures-toggle");
  assert.ok(at > 0, '没有 figures-toggle 分支');
  const seg = fn.slice(at, at + 400);
  assert.ok(/loadFigures\(\)/.test(seg), '点开没有去拉清单：' + seg);
});

test('再点是收起而不是重复请求', () => {
  const fn = code(cutFn(SRC, 'function onPanelClick('));
  const at = fn.indexOf("figures-toggle");
  const seg = fn.slice(at, at + 400);
  assert.ok(/figsOpen/.test(seg), '没有收起分支');
});

test('★ 切篇时清掉插图状态', () => {
  // 不清的话：B 的详情页里显示 A 的图（url 来自 /api/papers/{A}/figures）。
  for (const fnName of ['function openPaper(', 'function closeDetail(']) {
    const fn = code(cutFn(SRC, fnName));
    assert.ok(/_lib\.figs = null/.test(fn),
      fnName + ' 没清 figs —— 上一篇的图会挂在下一篇上');
  }
});

test('图 url 里的 paper_id 做了转义', () => {
  const fn = cutFn(SRC, 'function figureListUrl(');
  assert.ok(/paperUrl\(/.test(fn),
    'figureListUrl 没有复用 paperUrl —— id 里的 DOI 含斜杠，不转义会打错路由');
});

// ── 6. 端点与后端契约 ────────────────────────────────────────────

test('请求的是新加的出图端点', () => {
  const fn = cutFn(SRC, 'function figureListUrl(');
  assert.ok(/\/figures/.test(fn), fn);
});

test('★ 旧的"不画图"文案确实已经不在产物面上了', () => {
  const fn = code(cutFn(SRC, 'function renderDetailHtml('));
  assert.ok(/data-act="figures-toggle"/.test(fn),
    '详情页没有插图入口 —— 后端能出图而界面上点不到');
});
