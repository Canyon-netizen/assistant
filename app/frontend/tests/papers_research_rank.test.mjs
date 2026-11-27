#!/usr/bin/env node
// app/frontend/tests/papers_research_rank.test.mjs
//
// 被测对象：**「研究相关名次」这一档在界面上是不是把话说清楚了**。
//
// ## 这个功能解决什么
// 论文库原来四档排序（时间 / 相关性 / 语义相关性 / 评分 / 标题）里，
// 没有任何一档在回答科研人真正关心的问题：
//   「在我这个研究方向上，这篇排第几？为什么？」
//
// 新增的 `sort=research` 排的就是那个，口径（用户 2026-10-19 拍板「A 相关优先」）：
//   total = 0.60×标签匹配 + 0.25×venue 证据 + 0.15×证据档
//
// ## 钉住的六条
// 1. 下拉框里有这一档，且**无查询词时也不许 disabled**
//    （它排的不是「与查询的相关」，不需要 q —— 与「相关性」「语义相关性」相反）。
// 2. 请求里确实发出 `sort=research`。
// 3. 名次徽标要**带同分组大小**（真库最大同分组 6,137 篇 ⇒ 只写名次号是误导）。
// 4. 「名次来源」要**逐项**说清三轴：标签 n/m + 命中项、venue 档 + 权重、证据档 + 权重。
// 5. 没有名次的论文（缺标签信号）要**说清为什么没有**，
//    且⛔不许摆出 venue / 证据档的权重（那会让人以为它参与过排名）。
// 6. 卡片上没挂 `research` 时（别的排序档）⇒ 徽标与来源行**一个都不许有**。
//
// ⚠ 与后端判据配套：`tests/app/backend/test_papers_research_sort.py`
//   （前端这道门会被直连 API 绕过去 ⇒ 两边都要有）
//
// 运行：node app/frontend/tests/papers_research_rank.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';

const P = loadPapersExports();

/** 一篇**有名次**的论文（后端 `_research_ranks` 给的那份结构）。 */
const RANKED = {
  rank: 3388, tied: 6137, total: 0.4,
  tag_score: 0.0, matched_tags: [],
  venue_level: 'official', venue_weight: 1.0,
  basis: 'fulltext', basis_weight: 1.0,
  focus_size: 13,
  reasons: ['标签一条没中（测过了，不匹配）'],
};

/** 一篇**没有名次**的论文（缺 task/method 标签 ⇒ 缺相关性信号）。 */
const UNRANKED = {
  rank: null, tied: 0, total: null,
  tag_score: null, matched_tags: [],
  venue_level: 'official', venue_weight: 1.0,
  basis: 'fulltext', basis_weight: 1.0,
  focus_size: 13,
  reasons: ['无标签，未测'],
};

/** 一篇标签命中最多的。 */
const TOP = {
  rank: 1, tied: 1, total: 0.6308,
  tag_score: 0.3846, matched_tags: ['llm_reasoning', 'rl_agents'],
  venue_level: 'official', venue_weight: 1.0,
  basis: 'fulltext', basis_weight: 1.0,
  focus_size: 13,
  reasons: [],
};

function st(o) {
  return Object.assign({
    q: '', year: '', category: '', source: '',
    sort: 'date', sortTouched: false, limit: 20, page: 0,
  }, o || {});
}

// ─────────────────── ① 下拉框这一档在，且不需要 q ──────────────

const LIST_OK = {
  status: 'ok', degraded: false, degraded_reason: null,
  papers: [], count: 0, total: 0, offset: 0, limit: 20,
  facets: { year: {}, category: {}, source: {} },
};

test('★ 下拉框里有「研究相关名次」这一档', async () => {
  const h = loadPapersDom([[/\/api\/papers/, LIST_OK]], { timeScale: 1 });
  await h.Papers.renderPapersPanel();
  await settle();
  const all = Object.keys({}).length ? '' : '';
  const sel = h.html('papers-sort');
  assert.ok(sel, '排序下拉框没渲染出来');
  const m = sel.match(/<option value="research"[^>]*>/);
  assert.ok(m, '下拉框里没有「研究相关名次」这一档：' + sel);
  assert.ok(/研究相关名次/.test(sel), sel);
});

test('★ 无查询词时这一档**不许** disabled（它不需要查询词）', async () => {
  const h = loadPapersDom([[/\/api\/papers/, LIST_OK]], { timeScale: 1 });
  await h.Papers.renderPapersPanel();
  await settle();
  const sel = h.html('papers-sort');
  const m = sel.match(/<option value="research"[^>]*>/);
  assert.ok(m, sel);
  assert.ok(!/\bdisabled\b/.test(m[0]),
    '「研究相关名次」在无查询时就被 disabled 了 —— 这一档本来就不看查询词：' + m[0]);
});

test('★ 请求里确实发出 sort=research', () => {
  const q = P.listQuery(st({ sort: 'research', sortTouched: true }));
  assert.ok(/sort=research/.test(q), q);
});

test('负控：别的档位照旧', () => {
  assert.ok(/sort=date/.test(P.listQuery(st({}))), '没选过排序 ⇒ 时间');
  assert.ok(/sort=relevance/.test(P.listQuery(st({ q: '多智能体' }))), '有查询 ⇒ 相关性');
});

// ─────────────────── ② 名次徽标：并列规模必须可见 ──────────────

test('★ 徽标要带同分组大小', () => {
  const t = P.researchRankBadgeText(RANKED);
  assert.ok(/第 3,388 名/.test(t) || /第 3388 名/.test(t), t);
  assert.ok(/同分 6,137 篇/.test(t),
    '徽标必须写出同分组大小（真库最大同分组 6,137 篇）：' + t);
});

test('负控：独苗不写「同分」', () => {
  const t = P.researchRankBadgeText(TOP);
  assert.ok(/第 1 名/.test(t), t);
  assert.ok(!/同分/.test(t), '独苗不该写同分：' + t);
});

test('负控：没有名次时写「未参与排名」', () => {
  const t = P.researchRankBadgeText(UNRANKED);
  assert.ok(/未参与排名/.test(t), t);
});

test('负控：压根没有 research 字段时返回空串（别的排序档不留残迹）', () => {
  assert.strictEqual(P.researchRankBadgeText(null), '');
  assert.strictEqual(P.researchRankBadgeText(undefined), '');
});

// ─────────────────── ③ 名次来源要逐项 ──────────────────────────

test('★ 名次来源逐项说清三轴', () => {
  const t = P.researchRankSourceText(TOP);
  assert.ok(/标签 2\/13/.test(t), t);
  assert.ok(/llm_reasoning/.test(t) && /rl_agents/.test(t), t);
  assert.ok(/venue/.test(t), t);
  assert.ok(/官方收录/.test(t), t);
  assert.ok(/正文/.test(t), t);
  assert.ok(/1\.00/.test(t), t);
});

test('★ 没有名次的说清为什么，且不许摆出权重', () => {
  const t = P.researchRankSourceText(UNRANKED);
  assert.ok(/未参与排名/.test(t), t);
  assert.ok(/标签/.test(t), t);
  assert.ok(!/venue/.test(t),
    '没名次的论文不许摆 venue 权重 —— 那会让人以为它参与过排名：' + t);
  assert.ok(!/1\.00/.test(t), t);
});

test('负控：没有 research 字段时返回空串', () => {
  assert.strictEqual(P.researchRankSourceText(null), '');
});

// ─────────────────── ④ 卡片上要有，且只在有的时候有 ──────────────

function paper(extra) {
  return Object.assign({
    id: 'p1', title: '一篇论文', title_zh: '', authors: ['A'],
    year: 2026, abstract: '摘要', url: 'u', source: 'arxiv',
    score: null, score_scale: 'unknown', categories: [],
    has_fulltext: true, readable: true, chunk_count: 10,
  }, extra || {});
}

test('★ 卡片上有名次徽标与来源行', () => {
  const html = P.renderPaperItemHtml(paper({ research: TOP }), 0);
  assert.ok(/第 1 名/.test(html), html.slice(0, 400));
  assert.ok(/名次来源/.test(html), html.slice(0, 400));
  assert.ok(/标签 2\/13/.test(html), html.slice(0, 400));
});

test('★ 没有 research 字段时徽标与来源行一个都不许有', () => {
  const html = P.renderPaperItemHtml(paper(), 0);
  assert.ok(!/名次来源/.test(html), '别的排序档不该冒出名次来源行');
  assert.ok(!/未参与排名/.test(html), '别的排序档不该冒出名次徽标');
});

test('负控：论文 id 不进 HTML（防注入，既有规矩不许破）', () => {
  const html = P.renderPaperItemHtml(paper({ research: TOP }), 0);
  assert.ok(!/data-id=/.test(html), html.slice(0, 200));
});

// ─────────────────── ⑤ 总览行：名次号很粗这件事要说 ──────────────

test('★ 总览行说出口径、覆盖率与同分组规模', () => {
  const lib = {
    listData: {
      research_rank: {
        candidates: 18886, ranked: 15236, unranked: 3650,
        distinct_scores: 32, largest_tie: 6137,
      },
      research_focus: ['rl_agents', 'llm_reasoning'],
    },
    sort: 'research', sortTouched: true, q: '',
  };
  const html = P.renderResearchInfoHtml(lib);
  assert.ok(html, '总览行是空的');
  assert.ok(/0\.60/.test(html) && /0\.25/.test(html) && /0\.15/.test(html), html);
  assert.ok(/15,?236|15236/.test(html), html);
  assert.ok(/3,?650|3650/.test(html), html);
  assert.ok(/6,?137|6137/.test(html), '同分组规模必须写出来：' + html);
  assert.ok(/rl_agents/.test(html), '关注方向要写出来：' + html);
});

test('负控：不是那一档时总览行为空', () => {
  const lib = {
    listData: { research_rank: { candidates: 1, ranked: 1, unranked: 0 } },
    sort: 'date', sortTouched: false, q: '',
  };
  assert.strictEqual(P.renderResearchInfoHtml(lib), '');
});
