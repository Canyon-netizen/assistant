/**
 * 论文整合前端接线判据（2026-10-18）。
 *
 * 只验「入口存在且真的接上」与「证据口径被渲染」——不启动浏览器。
 * 重点防三类静默断线（本项目已吃过五次）：
 *   ① 列表没有多选入口；② 按钮没接到 runSynthesis；
 *   ③ renderResultsHtml 没调用整合面板 / 状态没投递。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

test('论文列表有「选择用于整合」复选框', () => {
  // ⚖⚠ **2026-10-21 第十八轮更正**：这里原来写的是
  //   `cutFn(PAPERS, 'function renderPaperItemHtml(p, i)')` ——
  //   那个**完整签名**在 2026-10-21 变过一次（多了 `lib` 参数）
  //   ⇒ ⇒ 判据的精确字符串截取对不上 ⇒ **尺子过期**（不是产品坏了）。
  // ⚖ 改成只按**函数名**截（`cutFn` 从签名处找第一个 `{` 再配平括号 ⇒ 前缀也成立）
  // ⇒ ⇒ 签名以后再变也不用改判据。
  const fn = cutFn(PAPERS, 'function renderPaperItemHtml(');
  assert.ok(/data-act="select-paper"/.test(fn), '列表行没有 select-paper 复选框');
  // ⚠ 不放 paper id 进 HTML（现有守卫「论文 id 不进 HTML」防注入）；
  //   复选框带的是列表下标 data-i，点击时从 _lib.papers 解析 id。
  assert.ok(/data-i=/.test(fn), '复选框没有带列表下标');
  assert.ok(!/data-pid=/.test(fn), '复选框把 paper id 写进了 HTML（防注入守卫会红）');
  assert.ok(/papers-select/.test(fn), '复选框没有可见样式/位置');
});

test('选择/整合/清空三个动作真的接到函数上', () => {
  const code = stripComments(PAPERS);
  assert.ok(/a === 'select-paper'\s*\)\s*\{[^}]*toggleSelect\(/.test(code),
    '点击分发没有调用 toggleSelect —— 勾选不会有反应');
  assert.ok(/a === 'synth-run'\s*\)\s*\{\s*runSynthesis\(\)/.test(code),
    '「整合选中」没有接到 runSynthesis');
  assert.ok(/a === 'synth-clear'\s*\)\s*\{\s*clearSynthesis\(\)/.test(code),
    '清空没有接到 clearSynthesis');
});

test('结果区真的渲染整合栏与整合面板', () => {
  const fn = cutFn(PAPERS, 'function renderResultsHtml(lib)');
  assert.ok(fn.includes('renderSynthesisBar(lib)'), '结果区没有多选操作栏');
  assert.ok(fn.includes('renderSynthesisPanel(lib)'), '结果区没有整合结果面板');
});

test('runSynthesis 用 POST 调 /api/papers/synthesis 且带 paper_ids', () => {
  const fn = cutFn(PAPERS, 'function runSynthesis()');
  assert.ok(fn.includes("fetchJson('/api/papers/synthesis'"), '没有调用整合端点');
  assert.ok(fn.includes("paper_ids: ids"), '请求体没有 paper_ids');
  assert.ok(/method:\s*'POST'/.test(fn), '不是 POST（列表接口是 GET，混了会静默查不到）');
  // 生成要调模型：必须覆盖默认 8s 超时，否则必然误报失败。
  assert.ok(/timeoutMs:\s*180000/.test(fn), '没有放宽超时');
});

test('整合 URL / 导出 URL 走同一个 record_id', () => {
  const u = cutFn(PAPERS, 'function synthesisUrl(rid)');
  assert.ok(u.includes("'/api/papers/synthesis/'"), 'synthesisUrl 不正确');
  const ex = cutFn(PAPERS, 'function synthesisExportUrl(rid)');
  assert.ok(ex.includes("synthesisUrl(rid) + '/export'"), '导出 URL 不正确');
});

test('面板按论文显示阅读范围与逐条核验标记', () => {
  const fn = cutFn(PAPERS, 'function renderSynthesisPanel(lib)');
  assert.ok(fn.includes('cov.selected_ratio') && fn.includes('cov.selected_chars'),
    '没有显示代码算出的阅读比例');
  assert.ok(fn.includes('cov.sections_omitted'), '没有显示未读小节');
  assert.ok(/entry\.verified \? '✅' : '⚠️'/.test(fn), '没有按核验结果区分标记');
  assert.ok(fn.includes('verify_reason'), '未核验时没有显示原因');
});

test('共识/分歧/缺口/下一步都被渲染', () => {
  const fn = cutFn(PAPERS, 'function renderSynthesisPanel(lib)');
  assert.ok(fn.includes('syn.agreements'), '面板没有渲染 agreements');
  assert.ok(fn.includes('syn.disagreements'), '面板没有渲染 disagreements');
  // gaps / reusable / next_steps 走同一组 [字段, 标题] 循环，字段名是字符串键。
  for (const field of ['gaps', 'reusable', 'next_steps']) {
    assert.ok(fn.includes("'" + field + "'"), '面板没有渲染 ' + field);
  }
});

test('模型输出用 esc 渲染，不把模型文本当 HTML', () => {
  const fn = cutFn(PAPERS, 'function renderSynthesisPanel(lib)');
  for (const field of ['syn.overview', 'entry.quote']) {
    assert.ok(fn.includes('esc(String(' + field + '))'),
      'renderSynthesisPanel 没有对 ' + field + ' 做 esc');
  }
  // claim 外面多一层 || '' 兜空值，是同一处 esc 的另一写法。
  assert.ok(fn.includes('esc(String(item.claim || '),
    'renderSynthesisPanel 没有对 disagreement.claim 做 esc');
  assert.ok(fn.includes('esc(String(entry.claim || '),
    'renderSynthesisPanel 没有对 entry.claim 做 esc');
  assert.ok(fn.includes('不证明论文结论正确'), '缺少「核验不等于论文正确」的边界句');
});

test('选择上限 6 篇在本地也有守卫（不只靠后端 422）', () => {
  const fn = cutFn(PAPERS, 'function toggleSelect(pid, on)');
  assert.ok(fn.includes('SYNTH_MAX'), 'toggleSelect 没有检查上限');
  assert.ok(/synthError/.test(fn), '超限时没有给用户可见的原因');
});

test('清空选择会同时清掉在途请求与旧结果', () => {
  const fn = cutFn(PAPERS, 'function clearSynthesis()');
  assert.ok(fn.includes('_lib.selected = {}'), '没有清空选择');
  assert.ok(fn.includes('_lib.synth = null'), '没有清掉旧整合结果');
  assert.ok(fn.includes('_synthGate.invalidate()'), '没有作废在途请求');
});

test('stale（论文正文变化）有明确警告，不静默展示旧整合', () => {
  const fn = cutFn(PAPERS, 'function renderSynthesisPanel(lib)');
  assert.ok(fn.includes('lib.synthStale'), '面板没有处理 stale');
  assert.ok(/旧正文/.test(fn), 'stale 时没有说明对应旧正文');
});
