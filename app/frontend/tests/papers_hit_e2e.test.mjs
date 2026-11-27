#!/usr/bin/env node
// app/frontend/tests/papers_hit_e2e.test.mjs
//
// 被测对象：**「后端真响应」到「前端真渲染」之间那道缝**。
//
// ## 这条判据为什么存在
// ⚠ 上一轮「命中块」功能做完之后，**没有任何一条判据**把两端接在一起：
//   · 后端侧（`tests/app/backend/test_papers_hit_blocks.py`）验的是
//     **后端自己吐出来的 JSON 形状**；
//   · 前端侧（`papers_hit_blocks.test.mjs`）验的是
//     **前端函数对手写夹具的渲染**；
//   ⇒ 两边**各自都对**，中间那道缝（字段名对不上、类型变了、多一个少一个键）
//     **没人守**。手写夹具尤其危险：它会把缝重新缝上。
//
// ## 这里的做法
// ⚖ 夹具是**从真后端抓下来的**（`.runtime/capture_real_papers.py`），
//   ⛔ 不是手写的 ⇒ 缝里的问题会真的暴露。
// ⚖ 判据直接把真响应当作 `lib.listData` 喂给**真渲染函数**
//   （`Papers.renderPaperItemHtml` / `Papers.renderHitInfoHtml`）。
//
// ## 两条夹具各覆盖一段
//   · `papers_hit_real.json`      —— 'reinforcement learning'：3 篇全是**正文**命中
//   · `papers_hit_real_math.json` —— 'softmax attention equation'：2 篇**公式区**命中
//     （公式区命中**不能直接引用**，前端必须说清并给出就近正文 —— 这条路
//       上一轮只有手写夹具覆盖过，没有走过真响应）
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑（这是刻意的约束）
// 本机沙箱里**没有 node**（`node`/`npm`/`npx` 都不存在）⇒ `make test-frontend`
// 在本机跑不了；但 macOS 自带 JavaScriptCore（`osascript -l JavaScript`）。
// ⇒ 断言**只有这一份**，node 跑法与 JXA 跑法共用它：
//   · node：直接 `node app/frontend/tests/papers_hit_e2e.test.mjs`（CI 走这条）
//   · JXA：`.runtime/jxa_papers_hit_e2e.js` 剥掉 import 行、注入
//     `loadPapersExports` / `readFileSync` / `process` 三个装置后执行同一份代码
// ⛔ 因此本文件**不许**用 `import.meta`（JXA 解析即语法错）、
//   **不许**用 `export`、**不许**用顶层 `await`；import 必须是**单行**。
//   `tests/repo_hygiene/test_frontend_e2e_is_runnable.py` 盯着这三条。
//
// ## 路径口径
// 路径相对**仓库根目录**（`make test-frontend` 在根目录跑）。
// 本机手动跑：`cd <仓库根> && node app/frontend/tests/papers_hit_e2e.test.mjs`
// ⚖ `FIXTURE_DIR` 可改（变异台用它把夹具换到临时目录）⇒ 夹具**不能**被就地改坏。

import { readFileSync } from 'node:fs';
import { loadPapersExports } from './_load_papers.mjs';

const FIXTURE_DIR = (typeof process !== 'undefined' && process && process.env && process.env.FIXTURE_DIR)
  ? String(process.env.FIXTURE_DIR)
  : 'app/frontend/tests/fixtures';

const FIXTURES = [
  { path: FIXTURE_DIR + '/papers_hit_real.json', label: '真库·正文命中' },
  { path: FIXTURE_DIR + '/papers_hit_real_math.json', label: '真库·公式区命中' },
];

/** 后端 `core/chunk_quality.py` 的 KIND_* → 前端 `hitKindLabel()` 的中文标签。 */
const KIND_LABEL = {
  body: '正文',
  math: '公式区',
  heading: '标题碎片',
  debris: '残片',
  reference: '参考文献',
  empty: '空块',
};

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

function plain(h) {
  return String(h || '').replace(/<[^>]*>/g, '');
}

/** 篇数可能带千分位（`researchNum` 渲染成 2,124）⇒ 两种写法都要认。 */
function numVariants(n) {
  const s = String(n);
  return [s, s.replace(/(\d)(?=(\d{3})+$)/g, '$1,')];
}

function loadFixture(fx) {
  const raw = readFileSync(fx.path, 'utf8');
  return JSON.parse(raw);
}

for (const fx of FIXTURES) {
  const label = fx.label;
  console.log('=== ' + label + '（' + fx.path + '）===');

  let data;
  try {
    data = loadFixture(fx);
  } catch (e) {
    ok(label + '｜夹具读得到', false, String(e && e.message ? e.message : e)
      + '（请在仓库根目录运行）');
    continue;
  }

  const hs = data.hit_summary || {};

  // ── 一、后端契约：真响应必须带的字段 ──
  ok(label + '｜响应带 hit_summary 与档位', !!(hs && hs.mode), 'hit_summary=' + JSON.stringify(hs));
  ok(label + '｜档位是已知取值',
    ['exact', 'or', 'relaxed'].indexOf(String(hs.mode)) !== -1, 'mode=' + JSON.stringify(hs.mode));
  ok(label + '｜顶层 match 与 hit_summary.mode 一致',
    String(data.match) === String(hs.mode), 'match=' + data.match + ' mode=' + hs.mode);
  ok(label + '｜后端恒带 refs_only（数字）', typeof hs.refs_only === 'number',
    'refs_only=' + JSON.stringify(hs.refs_only));
  ok(label + '｜后端恒带 body_filter 标记', hs.body_filter === 'on',
    'body_filter=' + JSON.stringify(hs.body_filter));

  const papers = (data.papers || []).filter((p) => p && p.hit);
  ok(label + '｜至少有一篇带命中块', papers.length > 0, '共 ' + (data.papers || []).length + ' 篇');

  for (const p of papers) {
    const h = p.hit;
    const tag = label + '｜' + String(p.id).slice(0, 28);
    const card = P.renderPaperItemHtml(p, 0, { listData: data });
    const txt = plain(card);

    // ① 命中块本身的字段（后端契约）
    ok(tag + '｜hit 带 kind', typeof h.kind === 'string' && h.kind !== '', 'kind=' + JSON.stringify(h.kind));
    ok(tag + '｜hit 带 text', typeof h.text === 'string' && h.text.length > 0);
    ok(tag + '｜hit 带 section（字符串）', typeof h.section === 'string', 'section=' + JSON.stringify(h.section));
    ok(tag + '｜hit 带 seq（数字）', typeof h.seq === 'number', 'seq=' + JSON.stringify(h.seq));
    ok(tag + '｜hit 带 rank（数字）', typeof h.rank === 'number', 'rank=' + JSON.stringify(h.rank));
    ok(tag + '｜hit 带 terms（字符串数组）',
      Array.isArray(h.terms) && h.terms.every((t) => typeof t === 'string'),
      'terms=' + JSON.stringify(h.terms));
    ok(tag + '｜hit 带 n_hits（数字）', typeof h.n_hits === 'number', 'n_hits=' + JSON.stringify(h.n_hits));

    // ② 渲染：这篇的命中块在卡片上看得见
    ok(tag + '｜渲染出命中块区', /papers-hit/.test(card), 'card 长度=' + card.length);
    const sec = String(h.section || '').trim();
    ok(tag + '｜写出小节出处',
      sec ? txt.indexOf(sec) !== -1 : txt.indexOf('未标注小节') !== -1,
      'section=' + JSON.stringify(h.section));
    ok(tag + '｜写出段号', /第\s*\d+\s*段/.test(txt), txt.slice(0, 160));
    ok(tag + '｜写出 BM25 分数', /BM25\s*-?\d/.test(txt), txt.slice(0, 200));
    ok(tag + '｜写出「为什么」那一行',
      /命中词|精确短语|词级 OR|已放宽|未标注档位/.test(txt), txt.slice(0, 260));
    ok(tag + '｜命中词被 <mark> 高亮', /<mark class="papers-hit-mark">/.test(card),
      'mark 数=' + (card.match(/<mark class="papers-hit-mark">/g) || []).length);
    ok(tag + '｜写出本篇命中块数', /本篇\s*\d+\s*块命中/.test(txt), txt.slice(0, 260));

    // ③ 类别标签（`kind` 改名必须被抓出来的那一条）
    const kindLabel = KIND_LABEL[String(h.kind)];
    ok(tag + '｜写出命中类别标签', !!kindLabel && txt.indexOf(kindLabel) !== -1,
      'kind=' + h.kind + ' 期望标签=' + kindLabel);

    // ④ 非正文命中：必须说清「不能直接引用」，并给出就近正文
    if (h.kind && h.kind !== 'body') {
      ok(tag + '｜非正文命中说清「不能直接引用」', txt.indexOf('不能直接引用') !== -1, txt.slice(0, 320));
      if (h.context) {
        ok(tag + '｜非正文命中给出就近的正文段落', /papers-hit-context/.test(card), 'card 长度=' + card.length);
      }
    }
  }

  // ── 三、面板总览行 ──
  const info = P.renderHitInfoHtml({ listData: data });
  const itxt = plain(info);
  ok(label + '｜总览行非空', itxt.length > 0, 'info=' + itxt.slice(0, 200));
  ok(label + '｜总览写出「只在参考文献里命中」的篇数',
    numVariants(hs.refs_only).some((v) => itxt.indexOf(v) !== -1),
    'refs_only=' + hs.refs_only + ' info=' + itxt.slice(0, 240));
  ok(label + '｜总览写出档位（人话）',
    /精确短语|词级 OR|已放宽/.test(itxt), 'mode=' + hs.mode + ' info=' + itxt.slice(0, 240));

  // ── 四、缺失 ≠ 0：两种态必须分开说（变异台 M10 抓的就是这条）──
  const missing = JSON.parse(JSON.stringify(data));
  delete missing.hit_summary.refs_only;
  const mtxt = plain(P.renderHitInfoHtml({ listData: missing }));
  ok(label + '｜refs_only 缺失时必须显式说「未提供」', mtxt.indexOf('未提供') !== -1, mtxt.slice(0, 240));
  ok(label + '｜refs_only 缺失时不得出现篇数',
    numVariants(hs.refs_only).every((v) => mtxt.indexOf(v) === -1), mtxt.slice(0, 240));

  const zero = JSON.parse(JSON.stringify(data));
  zero.hit_summary.refs_only = 0;
  const ztxt = plain(P.renderHitInfoHtml({ listData: zero }));
  ok(label + '｜refs_only 为 0 时不说「未提供」', ztxt.indexOf('未提供') === -1, ztxt.slice(0, 240));
  ok(label + '｜refs_only 为 0 时不说「另有 0 篇」', ztxt.indexOf('另有 0 篇') === -1, ztxt.slice(0, 240));

  // ── 五、没有命中块 ⇒ 不得冒出来 ──
  const noHit = JSON.parse(JSON.stringify(data));
  for (const p of noHit.papers) delete p.hit;
  const card2 = P.renderPaperItemHtml(noHit.papers[0], 0, { listData: noHit });
  ok(label + '｜没有命中块 ⇒ 卡片不冒命中块区', !/papers-hit/.test(card2), 'card2 长度=' + card2.length);
}

console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  throw new Error('papers_hit_e2e: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');
