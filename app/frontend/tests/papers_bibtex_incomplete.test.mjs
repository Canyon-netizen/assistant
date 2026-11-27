/**
 * app/frontend/tests/papers_bibtex_incomplete.test.mjs
 *
 * 守卫：BibTeX 导出里有**残条目**（缺作者/年份）时，界面那行字必须说出来。
 *
 * ## 起因（2026-10-04 实测，真实库 837 篇，只读副本）
 *
 * `GET /api/papers/export.bib` 把 3 条记录导成：
 *
 *     @misc{anon0000dense,
 *       title = {{Dense Passage Retrieval for Open-Domain Question Answering}},
 *     }
 *
 * 没有 `author`、没有 `year`，类型退化成 `@misc`。BibTeX **不编造**字段
 * 本身是对的（后端有守卫钉着「缺 year 就不写 year 字段」），
 * 要治的是**静默交付**：
 *
 *   · 粘进 LaTeX ⇒ 参考文献里那三条渲染成 `[?]`
 *   · 拖进 Zotero / EndNote ⇒ 那三条显示成 Anonymous
 *   · 而 837 条的 .bib 是一堵墙，**用户看不出是哪 3 条**
 *
 * ## 为什么界面**和** .bib 里都要说（两个时刻）
 *
 *   下载**之前**  → 界面这行 `exportHeadText`（本文件）
 *   打开文件**之后** → .bib 顶部的 `%%` 说明块（后端，见
 *                     `app/backend/export.py::build_incomplete_notice`）
 *
 * 用户点了导出之后，界面上那行字就**不在他视线里**了。
 * 缺一个就有一处静默 —— 两个数由后端**同一个 gaps 列表**生成。
 *
 * ## 与列表里那个徽章是同一件事的两条路
 *
 * 列表侧已有「⚠️ 无法引用」徽章，但它**只活在列表这一条路**。
 * 同一个缺陷在导出这条路完全静默 ⇒「载荷正确 ≠ 投递发生」的第 N 次。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = join(HERE, '..', 'js', 'papers.js');
const LIBRARY_PY = join(HERE, '..', '..', 'backend', 'library.py');

const raw = readFileSync(PAPERS, 'utf8');
const libPy = readFileSync(LIBRARY_PY, 'utf8');

/** 去掉块注释与行注释 —— 判据必须落在**可执行代码**上，匹配注释等于没测。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(raw);

/** 从 `name` 处切出完整的 `{ ... }`（花括号配平），含定义头。 */
function fnBody(src, name) {
  const i = src.indexOf(name);
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  if (open < 0) return '';
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(i, j);
}

/** 抽产品里那个 exportHeadText 纯函数，并真的调一次。 */
function exportHeadText(payload) {
  const src = fnBody(code, 'function exportHeadText(');
  assert.ok(src, 'papers.js 里没有 exportHeadText');
  // ⚠ `src` 是 `function exportHeadText(payload) {...}`，放进 `return (...)`
  //   拿到的是**函数本身**。末尾必须 `(...)(payload)` 真的调一次。
  return new Function('payload', 'return (' + src + ')(payload);')(payload || {});
}

// ── 1. 断点本体：渲染 ───────────────────────────────────────────

test('残条目时导出说明必须说出条数', () => {
  const head = exportHeadText({ count: 837, total: 837, incomplete: 3 });
  assert.match(head, /3 条/, `没说条数，用户不知道要处理几条：${head}`);
  assert.match(head, /缺作者或年份/, `没说缺的是什么：${head}`);
});

test('必须说出后果 —— 粘进稿子里会变成什么样', () => {
  const head = exportHeadText({ count: 837, total: 837, incomplete: 3 });
  assert.match(head, /\[\?\]|Anonymous/,
    `只说「缺字段」不说后果，用户不知道该不该在意：${head}`);
});

test('导出路径真的在调 exportHeadText（抽出来了却没接上 = 白抽）', () => {
  assert.match(code, /function\s+exportHeadText\s*\(/,
    'exportHeadText 没了 —— 导出那段的措辞义务又变回不可测');
  const fn = fnBody(code, 'async function exportBibtex(');
  assert.match(fn, /exportHeadText\(\s*payload\s*\)/,
    'exportBibtex 没有调 exportHeadText');
});

// ── 2. 负控：不该说的时候一个字都不多说 ──────────────────────────
//    判据要写两半：只写「该显示的显示了」，「不该显示的也显示」照样绿。

test('全都完整时不多说一个字', () => {
  const head = exportHeadText({ count: 5, total: 5, incomplete: 0 });
  assert.strictEqual(head, '5 篇', `不该带任何残条目措辞，实际：${head}`);
});

test('旧后端不返回该字段时不多说（incomplete 缺失 / null / 字符串）', () => {
  for (const over of [{}, { incomplete: null }, { incomplete: undefined },
                      { incomplete: '0' }]) {
    const head = exportHeadText(Object.assign({ count: 5, total: 5 }, over));
    assert.doesNotMatch(head, /缺作者或年份/,
      `incomplete=${JSON.stringify(over.incomplete)} 时不该显示提示，实际：${head}`);
  }
});

// ── 3. 四条说明互不吞掉 ────────────────────────────────────────

test('截断 + 桥接 + OR + 残条目，四条说明同时在', () => {
  const head = exportHeadText({
    count: 20, total: 837, truncated: true,
    zh_bridge: '扩散模型', match: 'or', incomplete: 3,
  });
  assert.match(head, /超出上限/, '截断说明被吞了');
  assert.match(head, /已按英文检索/, '桥接说明被吞了');
  assert.match(head, /每个词分别命中/, 'OR 说明被吞了');
  assert.match(head, /3 条/, '残条目说明被吞了');
});

// ── 4. 后端契约：界面说的那个数真的存在 ────────────────────────

test('后端确实下发 incomplete（不是前端凭空加的枚举）', () => {
  const fn = libPy.slice(libPy.indexOf('def export_papers_bibtex'));
  assert.match(fn, /["']incomplete["']\s*:\s*len\(gaps\)/,
    '后端不再下发 incomplete，前端这条提示会永远不触发');
});

test('后端把同一个 gaps 列表同时用于 .bib 说明块与响应字段', () => {
  const fn = libPy.slice(libPy.indexOf('def export_papers_bibtex'));
  assert.match(fn, /build_incomplete_notice\(gaps/,
    '说明块不是从同一个 gaps 生成的 ⇒ 两处可能各说各话');
  assert.match(fn, /gaps\.append\(/,
    'gaps 列表没有被填过 —— incomplete 恒为 0，说明块恒为空');
});

// ── 判据自检 ───────────────────────────────────────────────────

test('判据自检：exportHeadText 抽到了非空源码', () => {
  const src = fnBody(code, 'function exportHeadText(');
  assert.ok(src.length > 20 && src.includes('{'), 'exportHeadText 没抽到源码（判据会恒绿）');
});
