/**
 * app/frontend/tests/papers_empty_state_truth.test.mjs
 *
 * 守卫：**论文库列表不许在用户筛选后说「库里没有论文」**。
 *
 * 背景（2026-10-03 父会话读码 + vm 真执行取证）
 * --------------------------------------------
 * `emptyStateKind` 靠 `hasFilters(s)` 区分两件完全不同的事：
 *
 *     有筛选但没命中  → 'no-results'  「没搜到，去掉一两个条件再试」
 *     库本身是空的    → 'empty-library'「论文库里没有论文」+ **导入 DPR 的命令**
 *
 * 而 `hasFilters` 原来**手写了四个**维度（q/year/category/source），
 * 漏了后加的 `task / method / ptype / venue`（`FILTER_KEYS` 里明明有）。
 * vm 实测（筛选后 total=0、库里明明有 837 篇）：
 *
 *     筛 task=…    → kind=empty-library  标题「论文库里没有论文」  补救命令=导入DPR
 *     筛 method=…  → kind=empty-library  标题「论文库里没有论文」  补救命令=导入DPR
 *     筛 ptype=…   → kind=empty-library  标题「论文库里没有论文」  补救命令=导入DPR
 *     筛 venue=…   → kind=empty-library  标题「论文库里没有论文」  补救命令=导入DPR
 *     筛 q=xyzzy   → kind=no-results    标题「没搜到」            （这一条当时是对的）
 *
 * 比「显示错了」更坏的是**补救命令是错的**：它让用户去导入一个
 * 他已经导入过的库。子 agent 的报告里还列了「排序下拉显示≠实际」，
 * 父会话复核发现**那条早已修好**（`shellHtml` 读 `effectiveSort`）——
 * 所以本文件不重复验它，只在末尾留一条钉住现状的用例。
 *
 * 另外钉住翻页那一帧的计数行：`page` 已是新值而 `count` 还是上一页的，
 * 实测（total=35/limit=20/page=1/count=20）会说「第 21–**40** 篇 / 共 35 篇」，
 * 而同屏页码器（有 Math.min）显示 21–35 —— 同一行里两处自相矛盾。
 *
 * 本文件用 `node:vm` + 最小 shim **真执行** `papers.js`（`Papers` 的纯函数导出
 * 有 90+ 个），直接喂真实状态看真实判定，而不是对源码做正则匹配。
 *
 * 运行: node app/frontend/tests/papers_empty_state_truth.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
// 装置（node:vm + DOM shim）已抽到 _load_papers.mjs，四份抄件合一
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

const P = loadPapersExports();

/** 一个「什么都没筛」的干净状态（八个维度全空）。 */
function cleanState(over) {
  return Object.assign({
    q: '', year: '', category: '', source: '',
    task: '', method: '', ptype: '', venue: '', page: 0,
    limit: 20, sort: 'date', sortTouched: false,
  }, over || {});
}

/** 后端在「筛选后 0 命中」时会给的响应（库里 837 篇，但被筛光了）。 */
const NO_HIT = { status: 'ok', degraded: false, db_exists: true, total: 0, papers: [], count: 0 };

// ───────────────── 空态：八个维度都得被认 ─────────────────

test('按 task/method/ptype/venue 筛选后 0 命中 ⇒ 说「没搜到」，不是「库里没有论文」', () => {
  for (const dim of ['task', 'method', 'ptype', 'venue']) {
    const st = cleanState({ [dim]: 'reinforcement learning' });
    const kind = P.emptyStateKind(NO_HIT, st);
    const copy = P.emptyStateCopy(kind, { state: st, data: NO_HIT });
    assert.strictEqual(kind, 'no-results',
      `按 ${dim} 筛选后被判成 ${kind} —— 用户会以为库是空的`);
    assert.ok(!/库里没有论文/.test(copy.title), `${dim}: ${copy.title}`);
    assert.strictEqual(copy.cmd, '',
      `${dim}: 有筛选时不该给「导入 DPR」的命令（会让人去导一个他已有的库）`);
  }
});

test('q/year/category/source 四维也不能退化（回归对照）', () => {
  for (const [dim, val] of [['q', 'xyzzy'], ['year', '2099'], ['category', 'x'], ['source', 'y']]) {
    const st = cleanState({ [dim]: val });
    assert.strictEqual(P.emptyStateKind(NO_HIT, st), 'no-results', dim);
  }
});

test('一个筛选都没设置时，仍然要说「库里没有论文」', () => {
  // 反向守卫：别把 hasFilters 修成永远 true —— 那会把真空库说成「没搜到」
  const st = cleanState();
  assert.strictEqual(P.emptyStateKind(NO_HIT, st), 'empty-library');
});

test('库里真有论文（total>0）时不该进空态', () => {
  const data = Object.assign({}, NO_HIT, { total: 837, papers: [{ id: 'a' }], count: 1 });
  assert.strictEqual(P.emptyStateKind(data, cleanState({ task: 'rl' })), 'ok');
});

test('no-results 文案必须把八个维度的值都列出来', () => {
  // 只列 4 个的话，用户按 task 筛完看到「当前条件：（空）」——
  // 条件没显示出来，等于让用户猜自己刚才筛了什么。
  const st = cleanState({ q: 'diffusion', year: '2024', task: 'generation', venue: 'Nature' });
  const copy = P.emptyStateCopy('no-results', { state: st, data: NO_HIT });
  for (const v of ['diffusion', '2024', 'generation', 'Nature']) {
    assert.ok(copy.body.includes(v), `条件 ${v} 没出现在文案里：${copy.body}`);
  }
  assert.ok(copy.body.includes('任务'), '维度要有中文标签：' + copy.body);
  assert.ok(copy.body.includes('会议/期刊'), 'venue 的标签：' + copy.body);
});

// ───────────────── 筛选维度：单一真相源 ─────────────────

test('列表与导出共用同一份筛选维度清单', () => {
  // bibQuery 曾经**手写**了 8 个维度，listQuery 也手写了一份。
  // 两份各写一遍必然有一处先漂（hasFilters 就是照着漏了那份抄的）。
  const st = cleanState({
    q: 'diffusion', year: '2024', category: 'cv', source: 'arxiv',
    task: 'generation', method: 'denoising', ptype: 'survey', venue: 'Nature',
  });
  const listed = P.listQuery(st);
  const bib = P.bibQuery(st);
  for (const k of ['q', 'year', 'category', 'source', 'task', 'method', 'ptype', 'venue']) {
    assert.ok(listed.includes(k + '='), `列表 query 少了 ${k}：${listed}`);
  }
  // 导出串不含 sort/limit/offset（分页排序对导出无意义）
  assert.ok(!/sort=|limit=|offset=/.test(bib), bib);
  // ⚠ 逐字相等，不只是「包含」：筛选维度必须与列表**完全一致**，
  //   否则用户筛了 Nature 导出出来却是整库 —— 那是最难发现的一种错。
  assert.strictEqual(bib, listed.split('&sort=')[0],
    `导出筛选与列表不一致：\n导出=${bib}\n列表=${listed}`);
});

// ───────────────── 翻页那一帧：计数行不许越界 ─────────────────

test('翻页中那一帧的计数行末页不许越界', () => {
  const lib = { page: 1, limit: 20, count: 20, total: 35, loading: true, q: '' };
  const html = P.renderCountHtml(lib);
  assert.ok(html.includes('第 21–35 篇'), '越界了：' + html);
  assert.ok(!/–40/.test(html), '末页越界：' + html);
  // 且必须说清这一帧还在刷新（否则用户以为已经翻过去了）
  assert.ok(html.includes('刷新中'), '没标刷新中：' + html);
});

test('计数行与页码器在同一状态下不许自相矛盾', () => {
  const lib = { page: 1, limit: 20, count: 20, total: 35, loading: true, q: '' };
  const count = P.renderCountHtml(lib).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
  const pager = P.renderPagerHtml(lib).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  assert.ok(pager.includes('21–35'), pager);
  assert.ok(count.includes('21–35'), count);
  // 两行都必须落在 [1, total] 内
  const num = (s) => Number((s.match(/(\d+)–(\d+)/) || [])[2]);
  assert.ok(num(count) <= 35 && num(pager) <= 35, `count=${count} pager=${pager}`);
});

test('非翻页状态下计数行保持原样（别把正常显示改成「刷新中」）', () => {
  const lib = { page: 0, limit: 20, count: 20, total: 40, loading: false, q: '' };
  const html = P.renderCountHtml(lib);
  assert.ok(html.includes('第 1–20 篇 / 共 40 篇'), html);
  assert.ok(!html.includes('刷新中'), '空闲时不该显示刷新中：' + html);
});

test('空态/统计接口坏掉时的旧分支不动（回归对照）', () => {
  assert.strictEqual(P.emptyStateKind({ degraded: true, db_exists: true }, cleanState()), 'degraded');
  assert.strictEqual(P.emptyStateKind({ db_exists: false }, cleanState()), 'no-db');
  assert.strictEqual(P.emptyStateKind({}, cleanState()), 'unknown');
  assert.strictEqual(P.emptyStateKind(null, cleanState()), 'unknown');
});

// ───────────────── 子 agent 报告里那条已经修好的（钉住现状） ─────────────────

test('排序下拉显示的是实际生效的排序（这条早就修好，别退化）', () => {
  // `shellHtml` 读 `effectiveSort(_lib)` 而不是 `_lib.sort`：
  // 没动过排序 + 打了查询 ⇒ 结果按相关性排，下拉也必须亮「相关性」。
  // 子 agent 把它报成现存 bug，父会话复核发现已修 —— 用例钉住这个现状。
  const src = PAPERS_JS;
  const i = src.indexOf('function shellHtml()');
  assert.ok(i > 0);
  const seg = src.slice(i, i + 900);
  assert.ok(/var shown = effectiveSort\(/.test(seg),
    '排序下拉又改回读 _lib.sort 了：\n' + seg.slice(0, 400));
});
