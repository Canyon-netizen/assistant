#!/usr/bin/env node
// app/frontend/tests/papers_rank_honesty.test.mjs
//
// 被测对象：**「研究相关名次」那一行总览，是不是把话说全了**。
//
// ## 这条判据为什么存在（2026-10-20，第十轮）
//
// ⚖ 用户要的是「能在被打分排序时给出一个**站得住的名次**」。
// ⚖ 真库实测（zju-53，18,962 篇）出来的三个数：
//
//     分值变了的篇数        11 篇（0.058%）
//     名次号变了的篇数      13,822 篇（**90.27%**）
//     位置变了的篇数        12,839 篇（**83.85%**）
//     先后被调换的对数      **44,540 对**
//
// ⚠⚠ **「分数只变 0.06% ⇒ 影响很小」是错的推论** ——
// 因为名次分只有 **32 个不同取值**、最大同分组 **6,137 篇**
// ⇒ **一篇论文改分就能跨过整个同分组** ⇒ 后面所有论文的名次号与位置都平移。
//
// ⇒ 所以界面上**必须**说清两件原本没说的话：
//
// 1. **名次号是累计计数** ⇒ 库里任何一篇的分数变了，
//    它**后面所有**论文的名次号都会平移 ⇒ **名次号不是稳定位置**。
// 2. **同分组内的顺序不由分值决定**（后端 `ORDER BY p.added_at DESC, p.id ASC`）
//    ⇒ 同分就是**分不出先后**，顺序按**入库时间**。
//
// ⚠ 这两句**不是**「名次不可信」⇒ 名次分本身是有依据的（逐项来源就在卡片上），
//   要防的是用户把「第 N 名」当成**永久位置**。
//
// ## ⚠⚠ 本文件必须**同时**能被 node 和 JXA 跑（这是刻意的约束）
// 本机沙箱里**没有 node** ⇒ 但 macOS 自带 JavaScriptCore（`osascript -l JavaScript`）。
// ⇒ 断言**只有这一份**，node 与 JXA 共用它：
//   · node：`node app/frontend/tests/papers_rank_honesty.test.mjs`（CI 走这条）
//   · JXA：`.runtime/jxa_papers_rank_honesty.js`（剥 import + 注入装置后跑同一份）
// ⛔ 因此本文件**不许**用 `import.meta` / `export` / 顶层 `await`；import 必须**单行**。
//   `tests/repo_hygiene/test_frontend_e2e_is_runnable.py` 盯着这三条。

import { loadPapersExports } from './_load_papers.mjs';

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

/** 去掉标签，便于断言纯文本。 */
function plain(html) {
  return String(html).replace(/<[^>]*>/g, ' ').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();
}

/** 真库形状的总览输入（数取自 2026-10-20 的实测收据）。 */
const LIB = {
  listData: {
    research_rank: {
      candidates: 18962, ranked: 15312, unranked: 3650,
      distinct_scores: 32, largest_tie: 6137,
      // ⚖⚠ 2026-10-21（第十九轮）：**轴的名字由后端下发**
      //   （`core.research_rank.BASIS_AXIS` ⇒ `BASIS_AXIS_LABEL[BASIS_AXIS]`）。
      //   ⇒ 这里放的是**后端会给的那个值** ⇒ 前端**不许**自己硬写轴名
      //   ⇒ 换轴时只改后端那一个常量 ⇒ 界面不会再说「0.15×证据档」而算的是正文档。
      basis_axis: 'body', basis_axis_label: '正文档',
    },
    research_focus: ['rl_agents', 'llm_reasoning'],
  },
  sort: 'research', sortTouched: true, q: '',
};

console.log('=== 名次总览：把话说全 ===');
const html = P.renderResearchInfoHtml(LIB);
const txt = plain(html);

ok('总览行非空', !!html, '');
ok('说清「名次号是累计计数」', /累计计数/.test(txt), txt.slice(0, 400));
ok('说清「名次号不是稳定位置」', /不是稳定位置/.test(txt), txt.slice(0, 400));
ok('说清「同分之间按入库时间排」', /入库时间/.test(txt), txt.slice(0, 400));
ok('同分组规模写出来（6,137）', /6,?137/.test(txt), txt.slice(0, 400));
ok('同分那一句要带篇数（知道是多大一群）', /6,?137[^。]*篇/.test(txt), txt.slice(0, 400));
// ⚖⚠ 2026-10-21 第十一轮：那一轴**换成正文档**（按块数现算）
//   ⇒ 与卡片徽章同源 ⇒ 口径行必须说的是「正文档」，不是「证据档」。
ok('口径行说清那一轴是「正文档」', /0\.15×正文档/.test(txt), txt.slice(0, 400));
ok('⛔ 口径行不许还说「证据档」', !/0\.15×证据档/.test(txt), txt.slice(0, 400));

console.log('');
console.log('=== 提及信号：必须说清是「提及」不是「标签」 ===');
// ⚖⚠ 没有人工标签的论文走**文本提及**信号（真库 3,650 篇里 388 篇命中）
//   ⇒ 它是**弱信号**（实测严格精确率 82.65%）⇒ 界面上不许冒充「标签命中」。
const 提及卡 = {
  rank: 1234, tied: 1, total: 0.0503, focus_size: 13,
  tag_score: 0.0638, matched_tags: ['rl_agents'],
  tag_source: 'mention', mention_labels: ['rl_agents'], mention_discount: 0.83,
  venue_level: 'official', venue_weight: 1,
  basis: 'fulltext', basis_weight: 1,
};
const 提及行 = plain(P.researchRankSourceText(提及卡));
ok('说清「文本提及」', /文本提及/.test(提及行), 提及行);
ok('说清「无人工标签」', /无人工标签/.test(提及行), 提及行);
ok('说清折算系数（83%）', /83\s*%/.test(提及行), 提及行);
ok('⛔ 不许说成「标签 1/13」', !/标签\s*1\s*\/\s*13/.test(提及行), 提及行);

const 标签卡 = {
  rank: 12, tied: 1, total: 0.3948, focus_size: 13,
  tag_score: 0.0769, matched_tags: ['rl_agents'],
  tag_source: 'label', mention_labels: [], mention_discount: 0.83,
  venue_level: 'official', venue_weight: 1,
  basis: 'fulltext', basis_weight: 1,
};
const 标签行 = plain(P.researchRankSourceText(标签卡));
ok('标签信号照旧说「标签 1/13」', /标签\s*1\s*\/\s*13/.test(标签行), 标签行);
ok('标签信号不许说「文本提及」', !/文本提及/.test(标签行), 标签行);

console.log('');
console.log('=== 没有相关性信号的那篇要说清为什么 ===');
const 无信号行 = plain(P.researchRankSourceText({
  rank: null, tied: 0, total: null, focus_size: 13, tag_score: null,
  matched_tags: [], tag_source: 'none', mention_labels: [],
}));
ok('说清「没有相关性信号」', /没有相关性信号/.test(无信号行), 无信号行);
ok('说清「未参与排名」', /未参与排名/.test(无信号行), 无信号行);
ok('⛔ 不许许诺一个名次', !/第\s*\d+\s*名/.test(无信号行), 无信号行);

console.log('');
console.log('=== 负控 ===');
ok('不是「研究相关名次」那一档 ⇒ 总览行为空',
   P.renderResearchInfoHtml({ listData: { research_rank: { candidates: 1, ranked: 1, unranked: 0 } },
                               sort: 'date', sortTouched: false, q: '' }) === '', '');

// ⚖ 分数组数拿不到时（「量不到」）⇒ 不许断言同分规模
const noScore = P.renderResearchInfoHtml({
  listData: { research_rank: { candidates: 10, ranked: 8, unranked: 2 } },
  sort: 'research', sortTouched: true, q: '',
});
const noScoreTxt = plain(noScore);
ok('没有分值组数 ⇒ 不许说「同分的 N 篇」', !/同分的/.test(noScoreTxt), noScoreTxt.slice(0, 300));
ok('没有分值组数时仍可说「累计计数」（那是竞争排名的性质，与组数无关）',
   /累计计数/.test(noScoreTxt), noScoreTxt.slice(0, 300));

console.log('');
if (failures.length) {
  console.log('⛔ 失败 ' + failures.length + ' 条：');
  for (const f of failures) console.log('   - ' + f);
  throw new Error('papers_rank_honesty: ' + failures.length + ' 条断言失败');
}
console.log('✅ 全部通过（' + passed + ' 条）');
