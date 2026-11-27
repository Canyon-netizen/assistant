/**
 * app/frontend/tests/papers_zh_unbridged.test.mjs
 *
 * 守卫：**「这句没被检索」不许被渲染成「没搜到」**。
 *
 * 背景（2026-10-06 父会话实测，打的是产品真路径 `/api/papers`）
 * ------------------------------------------------------
 * 31 句真实的科研中文问句（`.cache/probe/measure_zh_unbridged.py`）：
 *
 *     桥接为空                 22 / 31 (71%)
 *     0 命中                   20 / 31 (65%)
 *     桥接为空 **且** 0 命中     20 / 31 (65%)
 *
 * 也就是**近三分之二的中文提问根本没能被检索**，而界面上它们与
 * 「库里真的没有这篇论文」长得一模一样（`emptyStateKind` 判成
 * `no-results`，标题「没搜到」）。
 *
 * 机制（`indexer/search.py` 的 docstring 有完整推导）：
 * `chunks_fts` 的 tokenizer 是 `unicode61`，**写入侧不分词**；
 * 分字发生在**查询侧** —— `_fts_query` 把每个汉字用空格隔开再整体加引号：
 *
 *     怎么复现这个结果  →  "怎 么 复 现 这 个 结 果"
 *
 * 含义是「这 8 个字必须**连续**出现在同一块里」。库里是英文论文。
 *
 * ⚠ 「中文按字分段」这个说法**本身是对的**（实测 `"超 参 数"` 命中 5 块、
 *   单字 `超` 命中 164 块，而不插空格的 `"超参数"` 命中 0 块）——
 *   漏掉的是**后果**：配套建议「换个说法再试」对纯中文**必然无效**，
 *   因为怎么改都还是同一个逐字短语。本文件同时钉住机制描述与那句建议。
 *
 * 运行: node app/frontend/tests/papers_zh_unbridged.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports } from './_load_papers.mjs';

const P = loadPapersExports();

function cleanState(over) {
  return Object.assign({
    q: '', year: '', category: '', source: '',
    task: '', method: '', ptype: '', venue: '', page: 0,
    limit: 20, sort: 'date', sortTouched: false,
  }, over || {});
}

/** 后端在「中文查询零桥接 + 0 命中」时给的响应。 */
const UNBRIDGED = {
  status: 'ok', degraded: false, degraded_reason: null, db_exists: true,
  total: 0, papers: [], count: 0, match: 'exact',
  zh_bridge: null, zh_unbridged: true,
};

// ───────────────── 判别：五种形态不许互相吞掉 ─────────────────

test('中文零桥接 + 0 命中 ⇒ zh-unbridged，不是 no-results', () => {
  const st = cleanState({ q: '怎么复现这个结果' });
  assert.strictEqual(P.emptyStateKind(UNBRIDGED, st), 'zh-unbridged');
});

test('同一份响应里 total>0 ⇒ 仍然是 ok（有结果就不该进空态）', () => {
  // 实测反例：`超参数是怎么搜的` 桥接也空，但 total=5。
  // 那 5 篇实测是随机 RL 论文 —— 说它「没被检索」是**反方向**的谎报。
  const data = Object.assign({}, UNBRIDGED, { total: 5, count: 5, papers: [{ id: 'a' }] });
  assert.strictEqual(P.emptyStateKind(data, cleanState({ q: '超参数是怎么搜的' })), 'ok');
});

test('英文查询（后端给 zh_unbridged=false）⇒ 仍是 no-results', () => {
  const data = Object.assign({}, UNBRIDGED, { zh_unbridged: false });
  assert.strictEqual(
    P.emptyStateKind(data, cleanState({ q: 'attention mechanism' })), 'no-results');
});

test('后端没这个字段（老后端）⇒ 退回 no-results，不得崩', () => {
  const data = { status: 'ok', degraded: false, db_exists: true, total: 0, papers: [], count: 0 };
  assert.strictEqual(P.emptyStateKind(data, cleanState({ q: '怎么复现' })), 'no-results');
});

test('「true\" 字符串不算 true（代理可能给字符串，不能把英文查询说成没被检索）', () => {
  const data = Object.assign({}, UNBRIDGED, { zh_unbridged: 'true' });
  assert.strictEqual(
    P.emptyStateKind(data, cleanState({ q: 'attention' })), 'no-results');
});

test('没有筛选条件时不得判成 zh-unbridged（那是真空库）', () => {
  assert.strictEqual(P.emptyStateKind(UNBRIDGED, cleanState()), 'empty-library');
});

test('降级 / 库不存在 / total>0 三条都排在 zh-unbridged 之前', () => {
  // 顺序错的话，降级响应会被说成「你这句没被检索」，故障被说成用法问题。
  const deg = Object.assign({}, UNBRIDGED, { degraded: true, db_exists: true });
  assert.strictEqual(P.emptyStateKind(deg, cleanState({ q: '怎么复现' })), 'degraded');
  const nodb = Object.assign({}, UNBRIDGED, { db_exists: false });
  assert.strictEqual(P.emptyStateKind(nodb, cleanState({ q: '怎么复现' })), 'no-db');
});

// ───────────────── 文案：机制要对，建议不能是假的 ─────────────────

test('zh-unbridged 文案必须说清「很可能不是库里没有」', () => {
  const st = cleanState({ q: '怎么复现这个结果' });
  const copy = P.emptyStateCopy('zh-unbridged', { state: st, data: UNBRIDGED });
  assert.match(copy.title, /不是库里没有/,
    `标题得说清这不是阴性结论：${copy.title}`);
  assert.ok(copy.body.includes('怎么复现这个结果'),
    '必须回显用户自己的查询：' + copy.body);
});

test('zh-unbridged 不得承诺「换个说法就能搜到」', () => {
  // 判据是「不许无条件说换个说法」，不是「不许出现这几个字」——
  // 那句带条件的说法是**诚实**的（实验 E 已证伪：随手补词无效，
  // 只有能换出术语的改写才有用），删掉它反而把用户推回无效建议。
  const st = cleanState({ q: '怎么复现这个结果' });
  const body = P.emptyStateCopy('zh-unbridged', { state: st, data: UNBRIDGED }).body;
  const idx = body.indexOf('换个说法');
  if (idx >= 0) {
    const tail = body.slice(idx, idx + 40);
    assert.match(tail, /只有在能换出术语时才有用/,
      '提到「换个说法」就必须同时给出它成立的条件：' + tail);
  }
  assert.match(body, /英文关键词/,
    '必须给一个真能用的下一步：' + body);
});

test('zh-unbridged 不得给「导入 DPR」的命令（库里明明有 786 篇）', () => {
  const st = cleanState({ q: '怎么复现这个结果' });
  const copy = P.emptyStateCopy('zh-unbridged', { state: st, data: UNBRIDGED });
  assert.strictEqual(copy.cmd, '',
    '这条命令会把用户引去导一个他已经有的库');
  assert.ok(!/ingest_dpr/.test(copy.body), copy.body);
});

test('no-results 保留原措辞（英文/桥接成功的查询仍适用）', () => {
  const st = cleanState({ q: 'attention mechanism' });
  const copy = P.emptyStateCopy('no-results', { state: st, data: UNBRIDGED });
  assert.strictEqual(copy.title, '没搜到');
  assert.match(copy.body, /BM25/);
  // 机制描述补上了「要求连续出现」这一句后果，别退回半真的话
  assert.match(copy.body, /连续出现/,
    '「中文按字分段」漏掉的后果就是「要求字字连续」，不写等于误导：' + copy.body);
});

// ───────────────── filterBits 抽取不许漂 ─────────────────

test('filterBits 列出全部八个维度（两个空态分支共用一份，漂了就会漏维度）', () => {
  const st = cleanState({
    q: 'diffusion', year: '2024', category: 'c', source: 's',
    task: 'gen', method: 'ddpm', ptype: 'p', venue: 'Nature',
  });
  const bits = P.filterBits(st).join(' + ');
  for (const v of ['diffusion', '2024', 'c', 's', 'gen', 'ddpm', 'p', 'Nature']) {
    assert.ok(bits.includes(v), `维度值 ${v} 不在条件清单里：${bits}`);
  }
  for (const label of ['关键词', '年份', '分类', '来源', '任务', '方法', '类型', '会议/期刊']) {
    assert.ok(bits.includes(label), `维度标签 ${label} 缺失：${bits}`);
  }
});

test('没有条件时 filterBits 返回空数组（不返回「（空）」文本）', () => {
  // ⚠ 不用 deepStrictEqual：数组是 `node:vm` 里造的，**另一个 realm** 的
  //   Array.prototype 与本 realm 不同，deepStrictEqual 会因原型不同而红，
  //   值其实一样。踩过：判据自己把自己判红了。
  const bits = P.filterBits(cleanState());
  assert.strictEqual(bits.length, 0);
  assert.strictEqual(bits.join(' + '), '');
});
