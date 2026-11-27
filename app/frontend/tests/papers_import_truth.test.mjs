/**
 * app/frontend/tests/papers_import_truth.test.mjs
 *
 * 守卫：**导入索引的进度与完成提示不许说谎**。
 *
 * 背景（2026-10-03 读码复现）
 * --------------------------
 * `papers.js` 的 `watchImport` 完成分支原来是：
 *
 *     } else if (st === 'ok' || st === 'done' || st === 'success') {
 *       _lib.importError = false;                              // ← 无条件
 *       _lib.importStatus = '✅ 索引完成 ' + pct + … + errs;
 *
 * 而后端 `onboarding._run_index` 的 `done` 是**尝试数**（失败的文件也 +1），
 * `index_pdf` 遇到扫描件（无文本层）时 `return pid, 0`、返回值又被整个忽略。
 * ⇒ 一批全是扫描件的文件夹也会显示「✅ 索引完成（3/3）」，
 *   而那三篇**永远检索不到**，且界面上没有任何地方说得出为什么。
 *
 * 三层都假绿灯：后端把失败当成功数、前端把失败渲染成成功样式、
 * 失败只有 `errors: int`（不知道是哪几个、也不知道为什么）。
 *
 * ## 本文件怎么验
 * `importDoneText` 这次被抽成了**纯函数**（不碰 DOM、不读 _lib），
 * 所以本文件用 `node:vm` + 最小 shim **真执行** `papers.js`（整个 IIFE
 * 在这个 shim 下能跑起来，`global.Papers` 93 个导出都在），
 * 直接喂真实输入看真实输出 —— 而不是对源码做正则匹配。
 * 改坏一行要能让用例真的变红。
 *
 * 另外用 `renderPaperItemHtml`（同样是真执行）钉住列表里的
 * 「⚠️ 无正文」徽章：0 块的论文必须**在列表里就看得出**是死的。
 *
 * 运行: node app/frontend/tests/papers_import_truth.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
// 装置（node:vm + DOM shim）已抽到 _load_papers.mjs，四份抄件合一
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const PAPERS_JS = readFileSync(join(FRONT, 'js', 'papers.js'), 'utf8');

const P = loadPapersExports();
assert.ok(P && typeof P.importDoneText === 'function',
  'papers.js 必须导出 importDoneText（判据要落在可执行代码上）');

// ───────────────────── 完成态：只有 0 失败才 ✅ ─────────────────────

test('0 失败才显示 ✅，且报的是真实入库数', () => {
  const r = P.importDoneText({
    status: 'done', total: 3, done: 3, indexed: 3, errors: 0, elapsed_s: 12,
    failures: [],
  });
  assert.strictEqual(r.error, false, '0 失败不该标红');
  assert.ok(r.text.includes('✅'), r.text);
  assert.ok(r.text.includes('3'), '要说清入库了几篇：' + r.text);
});

test('有失败 ⇒ 不得出现 ✅，且必须出现失败数与文件名', () => {
  const r = P.importDoneText({
    status: 'done', total: 3, done: 3, indexed: 1, errors: 2, elapsed_s: 12,
    failures: [
      { file: 'scanned.pdf', reason: 'PDF 里抽不到任何正文（0 个字符 → 0 块）' },
      { file: 'broken.pdf', reason: 'FileDataError: cannot read' },
    ],
  });
  assert.strictEqual(r.error, true, '有失败必须标红（原来是无条件 importError=false）');
  assert.ok(!r.text.includes('✅'), '有失败时不得出现成功标记：' + r.text);
  assert.ok(r.text.includes('失败 2'), r.text);
  assert.ok(r.text.includes('scanned.pdf'), '失败明细要指名道姓：' + r.text);
  assert.ok(r.text.includes('FileDataError'), '原因要透出来：' + r.text);
  assert.ok(r.text.includes('1'), '要说出真实入库数 1：' + r.text);
});

test('⚠ 全部失败是最容易骗人的一格：成功数必须是 0', () => {
  const r = P.importDoneText({
    status: 'done', total: 2, done: 2, indexed: 0, errors: 2, elapsed_s: 9,
    failures: [
      { file: 'a.pdf', reason: '抽不到正文' },
      { file: 'b.pdf', reason: '抽不到正文' },
    ],
  });
  assert.strictEqual(r.error, true);
  assert.ok(!r.text.includes('✅'), r.text);
  assert.ok(r.text.includes('已入库 0'), r.text);
  assert.ok(r.text.includes('失败 2'), r.text);
});

test('老后端没有 indexed 键时退回 done-errors，但仍然不许 ✅', () => {
  // 判据：兼容老后端 ≠ 回到「有失败也绿」。errors>0 就必须红。
  const r = P.importDoneText({
    status: 'done', total: 4, done: 4, errors: 1, elapsed_s: 3,
  });
  assert.strictEqual(r.error, true, r.text);
  assert.ok(!r.text.includes('✅'), r.text);
  assert.ok(r.text.includes('失败 1'), r.text);
  assert.ok(r.text.includes('3'), '退回值 4-1=3 应当出现在文案里：' + r.text);
});

test('老后端也不给 failures 时，要说「只知道有 N 个没进去」而不是静默', () => {
  const r = P.importDoneText({ status: 'done', total: 2, done: 2, indexed: 1, errors: 1 });
  assert.strictEqual(r.error, true);
  assert.ok(/没给失败明细|只知道/.test(r.text), r.text);
});

test('进度里的 done 是尝试数，文案不能说成完成数', () => {
  const r = P.importDoneText({
    status: 'done', total: 3, done: 3, indexed: 1, errors: 2,
    failures: [{ file: 'x.pdf', reason: 'r' }],
  });
  assert.ok(/已处理 3\/3/.test(r.text), r.text);
});

// ─────────────── 结构：完成分支不许再有强制的绿 ───────────────

test('watchImport 完成分支里不得有无条件 importError = false', () => {
  // 精确取完成分支那一段（从 done 分支到下一个 else if），
  // 而不是全文搜 —— 全文搜会误伤 cancelled 分支（那里 false 是对的）。
  const i = PAPERS_JS.indexOf("st === 'ok' || st === 'done'");
  assert.ok(i > 0, '找不到完成分支（papers.js 结构变了？）');
  const seg = PAPERS_JS.slice(i, i + 600);
  // ⚠ 只认「整行就是这条语句」：**注释里写着它不算**。
  //   第一版用正则全文搜，被 papers.js 里那句解释 bug 的注释直接骗红
  //   —— 判据必须量代码，不能量提到代码的散文。
  const hardCoded = seg.split('\n')
    .map((l) => l.trim())
    .filter((l) => /^_lib\.importError = false;?$/.test(l));
  assert.strictEqual(hardCoded.length, 0,
    '完成分支里又出现了无条件的 importError = false：\n' + seg.slice(0, 400));
  assert.ok(seg.includes('fin.error'), '完成分支应改用 importDoneText 的判定：\n' + seg.slice(0, 400));
});

// ─────────────── 列表里：0 块的论文必须看得出是死的 ───────────────

test('列表项：readable=false 且 0 块 ⇒ 必须标「无正文」', () => {
  const html = P.renderPaperItemHtml({
    title: 'A Scanned Paper', readable: false, fulltext_kind: 'none',
    chunk_count: 0, has_fulltext: false, source: 'manual', year: 2024,
  }, 0);
  assert.ok(html.includes('无正文'), '0 块的论文在列表里必须看得出搜不到：' + html);
  assert.ok(html.includes('检索不到'), '要说清后果：' + html);
});

test('列表项：有块 或 有全文文件 ⇒ 不许出现「无正文」', () => {
  const withChunks = P.renderPaperItemHtml({
    title: 'Has Chunks', readable: true, fulltext_kind: 'chunks',
    chunk_count: 12, has_fulltext: false, source: 'arxiv', year: 2024,
  }, 0);
  assert.ok(!withChunks.includes('无正文'), withChunks);
  const withTxt = P.renderPaperItemHtml({
    title: 'Has Txt', readable: true, fulltext_kind: 'txt',
    chunk_count: 0, has_fulltext: true, source: 'manual', year: 2024,
  }, 0);
  assert.ok(!withTxt.includes('无正文'),
    '有全文文件但 0 块不是「搜不到正文」，不该标无正文：' + withTxt);
});

test('列表项：老后端没有 readable 键时按 chunk_count 判断', () => {
  // `readable` 是后端 2026-10-02 才加的。老 .app 返回的摘要里没有它，
  // 那时 `!undefined` 为 true ⇒ 所有老论文都会被标成「无正文」，
  // 满屏黄标。所以判据要求：有 chunk_count>0 时绝不标。
  const old = P.renderPaperItemHtml({
    title: 'Old Backend', chunk_count: 30, has_fulltext: false, source: 'arxiv',
  }, 0);
  assert.ok(!old.includes('无正文'), '老后端 + 有块 不该标：' + old);
});
