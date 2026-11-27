#!/usr/bin/env node
// app/frontend/tests/papers_panel_truth_states.test.mjs
//
// 被测对象：**面板①「库里有什么」的三种状态**（facets 侧栏 + 统计行）。
//
// ## 这一份钉什么
//
// ⚠⚠ 2026-10-21 第十九轮，**浏览器级实测**（真语料副本 18,962 篇）抓到两处假话：
//
// ① **「后端没返回 facets」是一句假指控**
//    面板**首帧**（列表请求还在路上）时，侧栏写的是
//    「筛选维度不可用（**后端没返回 facets**）」⇒ 把「**还没回来**」
//    说成「**后端没给**」。
//    ⚖ 实测：后端 **0.5 s** 后就把 year/source/task/method/ptype/venue/
//    body_grade/added **八组**全送回来了 ⇒ 面板第一眼就在冤枉后端。
//    ⇒ 「没有 facets」是**三件**事，必须说三句不同的话：
//       · 还在路上  → 「正在读取…」
//       · 读失败了  → 「读不出来：<原因>」
//       · 回来了但没有 → 「后端没返回 facets」（**只有这一种**配得上这句指控）
//
// ② **统计行与卡片徽章撞口径**
//    · `with_fulltext` 数的是**本机磁盘上的 .txt 全文文件**；
//    · 徽章「读了正文 / 只有摘要」数的是**库里有多少块**（`body_grade_of`，≥4 块）。
//    ⚖ 实测（副本 18,962 篇）：徽章说「读了正文」**15,963** 篇，
//      统计行却说「**0** 篇有全文」⇒ **同一块屏幕上自相矛盾**
//      （两句话各自都真，读者只会记住打架的那一对）。
//    ⇒ 改法：正文这件事改用**与徽章同源**的 `body_grades`；
//      `with_fulltext` 保留但**改名成「全文文件」**并写清它是什么。
//    ⚖⚠ 顺带一条实测事实：**没有 .txt 也能读全文** ——
//      `/api/papers/{id}/fulltext` 会从 chunks 重建（副本实测 1,922 字符真正文）
//      ⇒ 「全文文件 0 篇」**不等于**「读不到全文」。
//
// ## 跑法
//
//   node --test app/frontend/tests/papers_panel_truth_states.test.mjs
//
// ⚖ 变异台：`tests/app/test_papers_panel_truth_mutants.py`
//   （把产品改坏 ⇒ 本文件必须**当场变红**）

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();

/** 统计行用的载荷（真语料副本实测出来的形状）。 */
function stats(over) {
  return Object.assign({
    status: 'ok', degraded: false, degraded_reason: null,
    papers: 18962, chunks: 1091555, embedded: 962199, with_fulltext: 0,
    body_grades: { body: 15963, abstract_only: 2999, none: 0 },
    sources: { arxiv: 3749, official_proceedings: 15207 },
    year_range: [2023, 2026], db_exists: true, db_size_bytes: 4962500608,
    index_legs: { body: { state: 'ok', rows: 1091555 } },
  }, over || {});
}

/** facets 侧栏要画的那份（真语料副本实测的形状）。 */
function facets() {
  return {
    year: { 2023: 1, 2024: 3, 2025: 12, 2026: 18946 },
    source: { arxiv: 3749, biorxiv: 2, manual: 4, official_proceedings: 15207 },
    category: { rl_agents: 1293, llm_reasoning: 2718 },
    cats: {
      venue: { ICML: 6874, CVPR: 4380 },
      ptype: { benchmark_eval: 4221, empirical_study: 1664 },
      task: { llm_reasoning: 2718 },
      method: { rl_algorithms: 1238 },
    },
    body_grade: { body: 15963, abstract_only: 2999, none: 0 },
    added: { '2026-10-07': 17908 },
  };
}

// ═══════════════ ① facets 侧栏的三种「没有」 ═══════════════

test('facets 还在路上：说「正在读取」，⛔ 不许说「后端没返回 facets」', () => {
  const html = P.renderFacetsHtml(null, { loading: true, error: '' }, {});
  assert.match(html, /正在读取/, '加载中要有人在读：' + html);
  assert.doesNotMatch(html, /后端没返回/,
    '「还没回来」被说成「后端没返回」= 假指控后端：' + html);
});

test('facets 读失败：说「读不出来」并带上原因，⛔ 不许说「后端没返回 facets」', () => {
  const html = P.renderFacetsHtml(null, { loading: false, error: '读取论文列表：超时' }, {});
  assert.match(html, /读不出来/, '失败要说失败：' + html);
  assert.match(html, /超时/, '失败要带原因：' + html);
  assert.doesNotMatch(html, /后端没返回/,
    '失败不是「后端没给 facets」：' + html);
});

test('facets 真没有：只有这一种配得上「后端没返回 facets」', () => {
  const html = P.renderFacetsHtml(null, { loading: false, error: '' }, {});
  assert.match(html, /后端没返回 facets/, '真的没有就该这么说：' + html);
  assert.doesNotMatch(html, /正在读取/,
    '不是加载中就别装成加载中：' + html);
});

test('facets 拿到了：八组维度照旧画出来（上面三条不许影响它）', () => {
  const html = P.renderFacetsHtml(facets(), { loading: false, error: '' }, {});
  for (const dim of ['year', 'source', 'task', 'method', 'ptype', 'venue',
                     'body_grade', 'added']) {
    assert.ok(html.includes(`data-dim="${dim}"`), `缺维度 ${dim}：${html.slice(0, 400)}`);
  }
  assert.doesNotMatch(html, /后端没返回/, '拿到了就不许说没拿到：' + html);
  assert.match(html, /读了正文/, '正文档那一维要说人话：' + html);
});

// ═══════════════ ② 统计行：与徽章同源的口径 ═══════════════

test('统计行：正文那一项用与徽章同源的正文档档位数', () => {
  const html = P.renderStatsLineHtml(stats(), '');
  assert.match(html, /15963 篇读了正文/, '没报「读了正文」的篇数：' + html);
  assert.match(html, /2999 篇只有摘要/, '没报「只有摘要」的篇数：' + html);
});

test('统计行：⛔ 不许再写「N 篇有全文 ·」这种与徽章撞口径的措辞', () => {
  const html = P.renderStatsLineHtml(stats(), '');
  assert.doesNotMatch(html, /篇有全文 ·/,
    '「有全文」这四个字留给徽章的档位词，统计行要写清是**文件**：' + html);
  assert.match(html, /篇有全文文件/, '要写清数的是文件：' + html);
});

test('统计行：正文档档位量不到（缺字段 / null）时显示「—」，⛔ 不许显示 0', () => {
  for (const bg of [undefined, null]) {
    const html = P.renderStatsLineHtml(stats({ body_grades: bg }), '');
    assert.match(html, /正文档档位 —/, '量不到要显示 —：' + html);
    assert.doesNotMatch(html, /0 篇读了正文/,
      '「量不到」被说成「0 篇读过正文」：' + html);
  }
});

test('统计行：老后端（没有 body_grades）也不许把缺字段折成 0', () => {
  const s = stats();
  delete s.body_grades;
  const html = P.renderStatsLineHtml(s, '');
  assert.match(html, /正文档档位 —/, '缺字段要显示 —：' + html);
  assert.doesNotMatch(html, /undefined|NaN/,
    '缺字段把内部值漏到界面上了：' + html);
});

test('统计行：真的 0 篇读了正文时照实显示 0（缺失与 0 是两回事）', () => {
  const html = P.renderStatsLineHtml(
    stats({ body_grades: { body: 0, abstract_only: 0, none: 0 } }), '');
  assert.match(html, /0 篇读了正文/, '真的 0 被显示成 —：' + html);
});
