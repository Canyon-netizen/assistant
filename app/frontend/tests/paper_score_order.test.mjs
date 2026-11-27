// 真执行完整论文模块的渲染；分制与覆盖率在页面显示，旧后端保持未知。
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';
const P = loadPapersExports();
const state = changes => ({ sort: 'score', sortTouched: true, papers: [], count: 0, total: 0,
  loading: false, listData: { score_order: 'scale_groups_v1', score_coverage: { total: 5, scored: 4 } }, ...changes });
const paper = (id, score, score_scale) => ({ id, title: 'Paper ' + id, score, score_scale });

test('全库覆盖率与分档政策明确显示，不说全库排名', () => {
  const html = P.renderScoreInfoHtml(state());
  assert.match(html, /4 \/ 5 篇（80\.0%）/);
  assert.match(html, /0–1 在前，十分制在后/);
  assert.match(html, /分制不明只列出，不参与排名/);
});
for (const coverage of [null, undefined, { total: '5', scored: 4 }, { total: 4, scored: 5 }, { total: -1, scored: 0 }]) {
  test('缺失或无效覆盖率不编成零 ' + JSON.stringify(coverage), () => {
    assert.match(P.renderScoreInfoHtml(state({ listData: { score_coverage: coverage } })), /覆盖率未知/);
  });
}
test('老后端不宣称已按分档排序', () => {
  const html = P.renderScoreInfoHtml(state({ listData: {} }));
  assert.match(html, /排序规则未确认/);
  assert.doesNotMatch(html, /0–1 在前/);
});
test('尚无评分和空库是测量结果；不因除零而编百分比', () => {
  assert.match(P.renderScoreInfoHtml(state({ listData: { score_coverage: { total: 5, scored: 0 } } })), /0 \/ 5 篇（0\.0%）/);
  assert.match(P.renderScoreInfoHtml(state({ listData: { score_coverage: { total: 0, scored: 0 } } })), /0 \/ 0 篇/);
  assert.doesNotMatch(P.renderScoreInfoHtml(state({ listData: { score_coverage: { total: 0, scored: 0 } } })), /NaN|Infinity/);
});
test('每页从当前分制开始标组；边界值不编分母', () => {
  const papers = [paper('r', .8, 'ratio'), paper('t', 10, 'ten'), paper('u', 1, 'unknown'), paper('n', null, 'unknown')];
  const html = P.renderResultsHtml(state({ papers, count: 4, total: 4 }));
  assert.match(html, /0–1 分制 · 档内降序/);
  assert.match(html, /十分制 · 档内降序/);
  assert.match(html, /分制不明 · 不参与排名/);
  assert.match(html, /无可读评分/);
  assert.ok(html.indexOf('0–1 分制') < html.indexOf('十分制'));
  const page = P.renderResultsHtml(state({ papers: [papers[1]], count: 1, total: 4, page: 1 }));
  assert.match(page, /papers-score-group.*十分制/);
});
test('未确认规则或其他排序不生成分档标题', () => {
  const papers = [paper('r', .8, 'ratio')];
  assert.doesNotMatch(P.renderResultsHtml(state({ papers, count: 1, total: 1, listData: {} })), /papers-score-group/);
  assert.equal(P.renderScoreInfoHtml(state({ sort: 'date' })), '');
});
test('零查询命中仍显示全库覆盖率，加载时不复用上一页统计', () => {
  assert.match(P.renderScoreInfoHtml(state()), /4 \/ 5 篇/);
  assert.match(P.renderScoreInfoHtml(state({ loading: true })), /正在读取评分统计/);
  assert.doesNotMatch(P.renderScoreInfoHtml(state({ loading: true })), /4 \/ 5/);
});
