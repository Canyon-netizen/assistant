/**
 * 论文解读前端接线判据（2026-10-17）。
 *
 * 只验「入口存在且真的接上」与「三种诚实口径被渲染」——不启动浏览器：
 * 本仓库的前端判据用源码 + 边界切分，真装置见既有的 *_dom.mjs 一类。
 *
 * 为什么必须单独钉一次：本项目反复吃过「载荷对、投递断」的亏（摘录面板
 * 缺 detailId 整块不渲染、excerptsTotal 从未进过 opts 等）。论文解读
 * 同样有三处会静默断：按钮没接、面板没被 renderDetailHtml 调用、
 * digest 五个字段没进 opts。三者任一断掉，界面都「看起来正常」。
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

test('论文详情有「核验解读」入口', () => {
  const detail = PAPERS.slice(PAPERS.indexOf('function renderDetailHtml'));
  assert.ok(/data-act="digest"/.test(detail), '详情页没有 digest 按钮');
  assert.ok(/核验解读/.test(detail), '按钮没有可见文案');
});

test('按钮点击真的调用 loadDigest（不是只留一个字符串）', () => {
  const code = stripComments(PAPERS);
  assert.ok(/a === 'digest'\s*\)\s*\{\s*loadDigest\(/.test(code),
    "点击分发里没有调用 loadDigest —— 按钮点了不会有反应");
  assert.ok(/a === 'digest-refresh'\s*\)\s*\{\s*loadDigest\(true\)/.test(code),
    '面板里的重新生成没有接到 loadDigest(true)');
  assert.ok(/function loadDigest\(/.test(PAPERS), 'loadDigest 没有定义');
});

test('详情渲染真的调用 renderDigestPanel，且五个状态都投递了', () => {
  assert.ok(PAPERS.includes('renderDigestPanel(o)'),
    'renderDetailHtml 没有调用 renderDigestPanel —— 面板永远不渲染');
  const from = PAPERS.indexOf('renderDetailHtml(_lib.detail, {');
  assert.ok(from > 0, '找不到详情渲染调用');
  // ⚠ 不用固定字符窗口（它不是精度，是悬崖：往 opts 里正常加一行就可能把
  //   新加的字段推出窗口）。切到 opts 的最后一个已知字段 md: resolveMd()。
  const end = PAPERS.indexOf('md: resolveMd()', from);
  assert.ok(end > from, '找不到详情 opts 的收尾字段');
  const call = PAPERS.slice(from, end + 'md: resolveMd()'.length);
  for (const key of ['digest', 'digestLoading', 'digestError', 'digestStale', 'digestStaleReason']) {
    assert.ok(call.includes(key + ': _lib.' + key),
      'opts 缺少 ' + key + ' —— 面板会读到 undefined/上一篇的状态');
  }
});

test('解读 URL 走 paperUrl + /digest，导出是独立端点', () => {
  const fn = cutFn(PAPERS, 'function digestUrl(id)');
  assert.ok(fn.includes("paperUrl(id) + '/digest'"), 'digestUrl 没有走 paperUrl');
  const ex = cutFn(PAPERS, 'function digestExportUrl(id)');
  assert.ok(ex.includes("paperUrl(id) + '/digest/export'"), '导出 URL 不对');
});

test('面板用 esc 渲染模型输出，不把模型文本当 HTML', () => {
  const fn = cutFn(PAPERS, 'function renderDigestPanel(o)');
  for (const field of ['dg.tldr', 'dg.problem', 'dg.method', 'f.quote']) {
    assert.ok(fn.includes('esc(String(' + field + '))'),
      'renderDigestPanel 没有对 ' + field + ' 做 esc —— 模型输出会变成 HTML');
  }
  // claim 外面多一层 (f && ...) 兜空对象，是同一处 esc 的另一写法。
  assert.ok(fn.includes('esc(String((f && f.claim)'),
    'renderDigestPanel 没有对 f.claim 做 esc —— 模型输出会变成 HTML');
});

test('未核验引句在界面上必须标出来，不能只显示成普通引文', () => {
  const fn = cutFn(PAPERS, 'function renderDigestPanel(o)');
  assert.ok(/f\.verified \? '✅' : '⚠️'/.test(fn), '没有按 verified 区分标记');
  assert.ok(fn.includes('verify_reason'), '未核验时没有显示原因');
  assert.ok(fn.includes('不证明论文结论正确'), '缺少「核验不等于论文正确」的边界句');
});

test('阅读范围用后端 coverage，不用模型自述替代', () => {
  const fn = cutFn(PAPERS, 'function renderDigestPanel(o)');
  assert.ok(fn.includes('cov.selected_chars') && fn.includes('cov.corpus_chars'),
    '面板没有显示代码算出的字符比例');
  assert.ok(fn.includes('cov.sections_included') && fn.includes('cov.sections_omitted'),
    '面板没有显示已读/未读小节');
});

test('stale（正文已变）有明确警告，不静默展示旧解读', () => {
  const fn = cutFn(PAPERS, 'function renderDigestPanel(o)');
  assert.ok(fn.includes('o.digestStale'), '面板没有处理 stale');
  assert.ok(/旧正文/.test(fn), 'stale 时没有说明「对应旧正文」');
  assert.ok(PAPERS.includes('_lib.digestStale = !!(data && data.stale)'),
    'loadDigest 没有把后端的 stale 落到状态');
});

test('切篇/关详情必须清掉解读状态，避免 A 的解读画在 B 上', () => {
  const open = cutFn(PAPERS, 'function openPaper(id, section)');
  assert.ok(open.includes('_lib.digest = null'), 'openPaper 没有清 digest');
  assert.ok(open.includes('_digestGate.invalidate()'), 'openPaper 没有作废在途解读请求');
  const close = cutFn(PAPERS, 'function closeDetail()');
  assert.ok(close.includes('_lib.digest = null'), 'closeDetail 没有清 digest');
});

test('模型不可用是显式降级，不渲染成「这篇没有可解读内容」', () => {
  const fn = cutFn(PAPERS, 'function loadDigest(force)');
  assert.ok(fn.includes("data.status === 'unavailable'"), '没有识别 unavailable');
  assert.ok(fn.includes('data.error'), '没有把后端给的原因显示出来');
});
