#!/usr/bin/env node
// app/frontend/tests/papers_debts.test.mjs
//
// 被测对象：**界面四件事的第 ④ 件 —— 「这库里还有什么问题」（欠账盘点）**。
//
// ## 这条判据为什么存在
// ⚠ 面板上原有的统计行给的是**规模**（多少篇 / 多少块 / 库多大）——
//   而**欠账**是另一件事：不是「有多少」，是「**哪里不完整**」。
// ⚖ 真库 6.1 GB 实测，四笔账都实打实存在：
//     引用未核实 3,752 篇 · 碎块 54,703 块 · 向量缺口 129,253 块 / 10,593 篇 ·
//     空间 6.1 GB（**全文索引 2.1 GB 比正文块 1.5 GB 还大**）
// ⚖ 而这四笔以前**只有跑脚本的人知道** ⇒ 界面看起来一切正常。
//
// ## 夹具是**从真后端抓下来的**，不是手写
// ⚠ 手写夹具会把「后端字段名 ↔ 前端读法」那道缝**重新缝上**
//   （上一轮 `papers_hit_e2e` 就是这么抓到「后端给 refs_only 缺失 vs 0」的）。
// ⛔ 抓取脚本：`.runtime/capture_debts.py`（走真路由 + 真库）
//   ① papers_debts_real.json  —— 真库，四笔账都量得到
//   ② papers_debts_noemb.json —— 故意没有 embeddings 表的小库
//                                  ⇒ 向量缺口是 `state:"missing"` + `None`（量不到）
//   ③ papers_debts_nodb.json  —— 库文件不存在 ⇒ `debts: null` + degraded
//
// ## 三条不许（前端侧的硬约束）
// 1. ⛔ **「量不到」不许渲染成 0** —— 后端给 `null` 就写「量不到」。
//    （没有向量腿 ≠ 有向量腿但没有缺口 —— 这两件事完全不同）
// 2. ⛔ **在途不许渲染成「一切正常」** —— 请求还在路上就写「正在盘点」。
// 3. ⛔ **口径不许前端自己编** —— `what` / `basis` / `remedy` 都是后端给的，
//    原样显示；前端**不**自己算百分比、不自己重新归类空间。
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑（这是刻意的约束）
// 本机沙箱里**没有 node**（`node`/`npm`/`npx` 都不存在）⇒ `make test-frontend`
// 在本机跑不了；但 macOS 自带 JavaScriptCore（`osascript -l JavaScript`）。
// ⇒ 断言**只有这一份**，node 跑法与 JXA 跑法共用它：
//   · node：直接 `node app/frontend/tests/papers_debts.test.mjs`（CI 走这条）
//   · JXA：`.runtime/jxa_papers_debts.js` 剥掉 import 行、注入
//     `loadPapersExports` / `readFileSync` / `process` 三个装置后执行同一份代码
// ⛔ 因此本文件**不许**用 `import.meta`（JXA 解析即语法错）、
//   **不许**用 `export`、**不许**用顶层 `await`；import 必须是**单行**。
//   `tests/repo_hygiene/test_frontend_e2e_is_runnable.py` 盯着这三条。
//
// ## 路径口径
// 路径相对**仓库根目录**（`make test-frontend` 在根目录跑）。
// ⚖ `FIXTURE_DIR` 可改（变异台用它把夹具换到临时目录）⇒ 夹具**不能**被就地改坏。

import { readFileSync } from 'node:fs';
import { loadPapersExports } from './_load_papers.mjs';

const FIXTURE_DIR = (typeof process !== 'undefined' && process && process.env && process.env.FIXTURE_DIR)
  ? String(process.env.FIXTURE_DIR)
  : 'app/frontend/tests/fixtures';

const P = loadPapersExports();

let passed = 0;
const failures = [];

function ok(name, cond, extra) {
  if (cond) {
    passed += 1;
    console.log('  ✅ ' + name);
    return true;
  }
  const line = name + (extra ? ('　→ ' + extra) : '');
  failures.push(line);
  console.log('  ⛔ ' + line);
  return false;
}

function loadFixture(name) {
  return JSON.parse(readFileSync(FIXTURE_DIR + '/' + name, 'utf8'));
}

/** 去掉标签，便于断言纯文本。 */
function plain(html) {
  return String(html).replace(/<[^>]*>/g, ' ').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
}

function has(hay, needle) {
  return plain(hay).indexOf(needle) !== -1;
}

const REAL = loadFixture('papers_debts_real.json').body;
const NOEMB = loadFixture('papers_debts_noemb.json').body;
const NODB = loadFixture('papers_debts_nodb.json').body;

// ══════════════════════════════════════════════════════════════
// 一、真库那笔账：四笔都在，数字精确，口径原样
// ══════════════════════════════════════════════════════════════
console.log('=== 一、真库欠账（6.1 GB / 18,959 篇 / 1,091,452 块）===');
const html = P.renderDebtsHtml({ debts: REAL, debtsError: '' });
const txt = plain(html);

ok('有标题「库里还有什么问题」', has(html, '库里还有什么问题'), txt.slice(0, 200));
ok('四笔账的标签都在',
  has(html, '引用未核实') && has(html, '正文残缺')
  && has(html, '向量缺口') && has(html, '空间占用'), txt.slice(0, 260));
ok('四笔账的顺序是 引用未核实 → 正文残缺 → 向量缺口 → 空间占用',
  txt.indexOf('引用未核实') < txt.indexOf('正文残缺')
  && txt.indexOf('正文残缺') < txt.indexOf('向量缺口')
  && txt.indexOf('向量缺口') < txt.indexOf('空间占用'), txt.slice(0, 260));

// ⚠⚠ 断言必须**按行**取文本，不能对整块 HTML 做 `indexOf`：
//   「空块 0」里的 "0" 会在整块 HTML 里到处有 ⇒ `has(html, '0')` **恒真**，
//   那是一条没有牙齿的断言（绿灯骗人）。
//   ⇒ 下面先把每一行 `.papers-debt` 单独切出来，再逐行断言。
//   ⚠ 切之前先去掉 title 属性 —— 它是口径的**第二份**显示，
//   留着会让「这行出现了某个词」变得含混。
function rowTexts(h) {
  const body = String(h).replace(/ title="[^"]*"/g, '');
  const parts = body.split('<div class="papers-debt"');
  const out = [];
  for (let i = 1; i < parts.length; i++) out.push(plain(parts[i]));
  return out;
}

const rows = rowTexts(html);
ok('欠账区拆出四行（一行一笔账）', rows.length === 4, '行数=' + rows.length);
const rCit = rows[0] || '';
const rBody = rows[1] || '';
const rVec = rows[2] || '';
const rSpace = rows[3] || '';

// ⚠ 数字用**后端真值**当期望（不是手抄的期望值）⇒ 口径改了断言会跟着改。
//   （用 `P.researchNum` —— 就是前端自己那个千分位函数，保证两边格式一致；
//     researchNum 本身另有判据 `papers_research_rank.test.mjs` 盯着。）
// ⚖ 这里的契约是「**前端显示的数 = 后端给的数**」；
//   「后端那个数本身对不对」由后端判据对着夹具库逐个核对
//   （`tests/app/backend/test_papers_debts.py`）⇒ 两边不重复背同一个真相。
const cit = REAL.debts.citations_unverified;
const body = REAL.debts.body_incomplete;
const vec = REAL.debts.vector_gap;
ok('引用未核实那行：篇数与总数都对',
  rCit.indexOf(P.researchNum(cit.papers)) !== -1
  && rCit.indexOf(P.researchNum(cit.of_papers)) !== -1,
  'papers=' + cit.papers + ' of=' + cit.of_papers + ' row=' + rCit.slice(0, 160));
ok('正文残缺那行：碎块 / 空块 / 无小节名 / 总块数都对',
  rBody.indexOf('碎块 ' + P.researchNum(body.short_blocks)) !== -1
  && rBody.indexOf('空块 ' + P.researchNum(body.empty_blocks)) !== -1
  && rBody.indexOf('无小节名 ' + P.researchNum(body.no_section_blocks)) !== -1
  && rBody.indexOf('共 ' + P.researchNum(body.of_blocks)) !== -1,
  'body=' + body.short_blocks + '/' + body.empty_blocks + '/' + body.no_section_blocks
  + ' of=' + body.of_blocks + ' row=' + rBody.slice(0, 200));
ok('向量缺口那行：块数 / 篇数 / 两个总数都对',
  rVec.indexOf(P.researchNum(vec.blocks) + ' 块') !== -1
  && rVec.indexOf(P.researchNum(vec.papers) + ' 篇') !== -1
  && rVec.indexOf('共 ' + P.researchNum(vec.of_blocks) + ' 块 / '
    + P.researchNum(vec.of_papers) + ' 篇') !== -1,
  'vec=' + vec.blocks + '/' + vec.papers + ' row=' + rVec.slice(0, 200));

// ⚖⚖ **分档后果必须分开说**（2026-10-22 加）：
//   「329 篇一条向量都没有」（**整篇完全召不回**）与「10,267 篇缺一部分」
//   （只召不回那一部分）**后果完全不同** ⇒ 混成一句总数就是把它们藏起来了。
//   ⚖ 期望值**从后端载荷取**（`vec.states`）⇒ 前端不许自己算档位。
//   ⚖ 文案格式 = 「<档名> <N> 篇」（档名在前、数字在后 ⇒ 与
//     `vectorGapText` 的排版一致 ⇒ 同一行不会两遍数字）。
ok('向量缺口那行：分档的篇数与后端给的逐个对上',
  vec.states && vec.states.none
    ? rVec.indexOf('一条向量都没有 ' + P.researchNum(vec.states.none) + ' 篇') !== -1
      && rVec.indexOf('整篇召不回') !== -1
    : true,
  'states=' + JSON.stringify(vec.states) + ' row=' + rVec.slice(0, 240));
ok('向量缺口那行：缺一部分的那档也说了（只召不回那一部分）',
  vec.states && vec.states.partial
    ? rVec.indexOf('缺一部分 ' + P.researchNum(vec.states.partial) + ' 篇') !== -1
      && rVec.indexOf('只召不回') !== -1
    : true,
  'states=' + JSON.stringify(vec.states) + ' row=' + rVec.slice(0, 240));
ok('向量缺口那行：分档篇数加起来等于「有缺口的篇数」',
  vec.states && vec.states.none && vec.states.partial
    ? (vec.states.none + vec.states.partial) === vec.papers
    : true,
  'states=' + JSON.stringify(vec.states) + ' papers=' + vec.papers);

// 口径：后端给的 what / basis 必须**原样**出现在界面上
// ⚠ 挑不含 < > & " ' 的子串来断言 ⇒ 断言里不需要第二份 esc 实现。
const realDebts = REAL.debts;
ok('引用未核实的「这是什么」原样显示',
  has(html, '既没有 DOI 也没有官方链接'), txt.slice(0, 400));
ok('正文残缺的口径原样显示（粗口径 + 与空块互斥）',
  has(html, '粗口径') && has(html, '与空块互斥'), txt.slice(0, 420));
ok('向量缺口的口径原样显示（LEFT JOIN 那句）',
  has(html, 'chunks LEFT JOIN embeddings ON chunk_id'), txt.slice(0, 460));
ok('补救命令原样显示（可直接复制）',
  has(html, 'python3 -m scripts.papers.backfill_embeddings'), txt.slice(0, 500));

// 空间：分组**用后端给的**（前端不自己归类）
const groupLabels = (realDebts.space.groups || []).map(function (g) { return String(g.label); });
ok('空间分组标签全部来自后端',
  groupLabels.every(function (l) { return has(html, l); }),
  'groups=' + groupLabels.join('/') + ' txt=' + txt.slice(0, 300));

// ⚖⚠ 2026-10-23：**库族实占**必须显示（历史快照同样在占磁盘）
//   ⚖ 原来那一行只显示 `total_bytes`（**主库文件**大小）
//   ⇒ 而同目录下的历史快照（本机真库实测 **26.00 GiB / 11 份**）一个字都没报
//   ⇒ ⇒ 真实占用被**少报 7.06 倍** ⇒ ⇒ 那笔账被藏起来了。
//   ⇒ 目标原话：「空间占用这些欠账要看得见，而不是藏起来」。
// ⚖ 期望值**从后端载荷取**、格式化**用前端自己那个** `fmtBytes`
//   ⇒ 判据里不许再抄一份格式化器（抄一份 = 两份口径必然漂）。
const sp = realDebts.space;
ok('空间那行：显示了「磁盘实占」（不只是主库文件大小）',
  rSpace.indexOf('磁盘实占') !== -1, 'row=' + rSpace.slice(0, 260));
ok('空间那行：实占的数 = 后端给的 footprint_bytes',
  typeof sp.footprint_bytes === 'number'
    && rSpace.indexOf(P.fmtBytes(sp.footprint_bytes)) !== -1,
  'footprint=' + sp.footprint_bytes + ' row=' + rSpace.slice(0, 260));
ok('空间那行：快照份数与可回收量都在（欠账看得见）',
  typeof sp.reclaimable_bytes === 'number' && sp.reclaimable_bytes > 0
    ? rSpace.indexOf('历史快照 ' + P.researchNum((sp.snapshots || []).length) + ' 份') !== -1
      && rSpace.indexOf(P.fmtBytes(sp.reclaimable_bytes)) !== -1
    : true,
  'reclaimable=' + sp.reclaimable_bytes + ' row=' + rSpace.slice(0, 300));
// ⚖⚠ **实占必须大于主库文件大小**（快照在占盘）—— 少了这个数就等于没显示
ok('空间那行：实占 > 主库文件（快照在占盘这件事看得见）',
  typeof sp.footprint_bytes === 'number' && typeof sp.total_bytes === 'number'
    ? sp.footprint_bytes > sp.total_bytes : true,
  'footprint=' + sp.footprint_bytes + ' total=' + sp.total_bytes);

// ⛔ 前端不许自己造百分比：后端只给**计数**，任何 % 都是前端编的。
ok('前端没有自己造百分比（后端只给计数）',
  html.indexOf('%') === -1, txt.slice(0, 200));

// ⚠⚠ title 属性不许**双重转义**（实测踩到）：
//   后端 basis 里有 `length(text) < 40` ⇒ 正确是 `&lt;`，
//   双重转义会变成 `&amp;lt;` ⇒ 浏览器里 tooltip 显示字面量「&lt;」。
ok('title 属性没有双重转义（不出现 &amp;lt;）',
  html.indexOf('&amp;lt;') === -1 && html.indexOf('&amp;amp;') === -1,
  'html 里 &lt; 出现 ' + (html.split('&lt;').length - 1) + ' 次');
ok('title 属性里 < 被转义成 &lt;（tooltip 显示的是真尖括号）',
  html.indexOf('&lt; 40') !== -1, txt.slice(0, 400));

// 算于何时
ok('写出「算于 …」与实测时刻',
  has(html, '算于') && has(html, String(REAL.measured_at).replace('T', ' ').replace('+08:00', '')),
  'measured_at=' + REAL.measured_at + ' txt=' + txt.slice(0, 160));

// ⛔ 库有 18,959 篇、欠账明确存在 ⇒ 界面不许说「一切正常」
ok('真库这一档不许说「一切正常」', txt.indexOf('一切正常') === -1, txt.slice(0, 200));

// ══════════════════════════════════════════════════════════════
// 二、「量不到」不许渲染成 0（无 embeddings 表的那份）
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 二、向量缺口「量不到」时不许渲染成 0===');
const nhtml = P.renderDebtsHtml({ debts: NOEMB, debtsError: '' });
const ntxt = plain(nhtml);
const nrows = rowTexts(nhtml);
ok('欠账区仍是四行', nrows.length === 4, '行数=' + nrows.length);
const nVecRow = nrows[2] || '';
ok('向量缺口那行写「量不到」',
  nVecRow.indexOf('量不到') !== -1, 'row=' + nVecRow.slice(0, 200));
ok('向量缺口那行不许出现「0 块 / 0 篇」（量不到 ≠ 0）',
  nVecRow.indexOf('0 块') === -1 && nVecRow.indexOf('0 篇') === -1,
  'row=' + nVecRow.slice(0, 200));
// ⚠⚠ **量不到 ⇒ 不许报分档**（2026-10-22 加）：
//   「不知道有没有缺口」被写成「0 篇完全召不回」⇒ 那是把**不知道**说成**好**。
ok('向量缺口那行：量不到时不许报任何分档后果',
  nVecRow.indexOf('一条向量都没有') === -1 && nVecRow.indexOf('缺一部分') === -1
  && nVecRow.indexOf('完全召不回') === -1 && nVecRow.indexOf('只召不回') === -1,
  'row=' + nVecRow.slice(0, 240));
ok('其余三笔照常显示（引用未核实 1 / 共 2 篇、碎块 1）',
  (nrows[0] || '').indexOf('1') !== -1 && (nrows[0] || '').indexOf('2') !== -1
  && (nrows[1] || '').indexOf('碎块 1') !== -1,
  'r0=' + (nrows[0] || '').slice(0, 120) + ' r1=' + (nrows[1] || '').slice(0, 120));

// ══════════════════════════════════════════════════════════════
// 三、库读不到（degraded）：说「量不到」，不说「没有欠账」
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 三、库读不到 ⇒ degraded===');
const dhtml = P.renderDebtsHtml({ debts: NODB, debtsError: '' });
const dtxt = plain(dhtml);
ok('degraded 时界面说「算不出来」并给出原因',
  has(dhtml, '算不出来') && has(dhtml, String(NODB.degraded_reason || '')), dtxt.slice(0, 260));
ok('degraded 时不许说「一切正常」',
  dtxt.indexOf('一切正常') === -1, dtxt.slice(0, 260));
ok('degraded 时不许拿 0 冒充账数',
  dtxt.indexOf('0 篇') === -1 && dtxt.indexOf('0 块') === -1, dtxt.slice(0, 260));

// ══════════════════════════════════════════════════════════════
// 四、在途 ≠ 没有欠账
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 四、在途（请求还在路上）===');
const fhtml = P.renderDebtsHtml({ debts: null, debtsError: '' });
const ftxt = plain(fhtml);
ok('在途时写「正在盘点」', has(fhtml, '正在盘点'), ftxt.slice(0, 200));
ok('在途时不许说「一切正常」', ftxt.indexOf('一切正常') === -1, ftxt.slice(0, 200));
ok('在途时不许拿 0 冒充账数',
  ftxt.indexOf('0 篇') === -1 && ftxt.indexOf('0 块') === -1, ftxt.slice(0, 200));

// ══════════════════════════════════════════════════════════════
// 五、失败与畸形响应
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 五、失败 / 畸形 ===');
const ehtml = P.renderDebtsHtml({ debts: null, debtsError: '网络断了' });
ok('取数失败时把原因说出来',
  has(ehtml, '欠账盘点失败') && has(ehtml, '网络断了'), plain(ehtml).slice(0, 200));

const mhtml = P.renderDebtsHtml({ debts: { measured_at: 'x' }, debtsError: '' });
ok('后端没给欠账明细时显示「算不出来」，不是空块',
  has(mhtml, '算不出来') && plain(mhtml).length > 0, plain(mhtml).slice(0, 200));

// ══════════════════════════════════════════════════════════════
// 六、面板接线：欠账区挂在工具条下、列表上
// ══════════════════════════════════════════════════════════════
console.log('');
console.log('=== 六、面板接线 ===');
const shell = P.shellHtml ? P.shellHtml() : '';
ok('面板里有欠账区的挂载点 id=papers-debts',
  shell.indexOf('id="papers-debts"') !== -1, 'shell 长度=' + shell.length);
const si = shell.indexOf('id="papers-debts"');
const li = shell.indexOf('id="papers-list"');
ok('欠账区在列表**上**方（工具条下、列表上）',
  si !== -1 && (li === -1 || si < li), 'debts@' + si + ' list@' + li);

console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  throw new Error('papers_debts: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');
