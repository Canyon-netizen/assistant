/**
 * 跨源重复检测前端判据（2026-10-18）。
 * 只验入口、只读请求、提示语义与「id 不进 HTML」；不启动浏览器。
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

test('工具栏有「查重复」入口，面板默认隐藏', () => {
  assert.ok(/id="papers-dupes-toggle"/.test(PAPERS), '没有查重复按钮');
  assert.ok(/data-act="dupes"/.test(PAPERS), '按钮没有 data-act=dupes');
  const m = PAPERS.match(/<div id="papers-dupes"[^>]*>/);
  assert.ok(m && /hidden/.test(m[0]), '重复面板应默认隐藏');
  assert.ok(/data-act="dupe-refresh"/.test(PAPERS), '没有重新检测入口');
});

test('点开才请求，且请求只读 GET 端点', () => {
  assert.ok(/a === 'dupes'/.test(PAPERS) && /loadDuplicates\(\)/.test(PAPERS),
    '按钮没有接到 loadDuplicates');
  const fn = cutFn(PAPERS, 'async function loadDuplicates()');
  assert.ok(fn.includes("'/api/papers/duplicates?limit=200'"), '没有调用检测端点');
  assert.ok(/method:\s*'POST'/.test(fn) === false, '检测不该用 POST');
  assert.ok(fn.includes('data.status !== \'ok\''), '没有校验 status');
});

test('界面明确说只提示、不自动删除', () => {
  assert.ok(/仅提示，不自动删除/.test(PAPERS), '缺少「不自动删除」的说明');
  assert.ok(/合并或删除需人工确认/.test(PAPERS), '缺少人工确认提示');
});

test('分组同时支持同基 arXiv 号与跨源同题', () => {
  const fn = cutFn(PAPERS, 'function paintDupes()');
  assert.ok(fn.includes("same_arxiv_base"), '没有同基 arXiv 号分支');
  assert.ok(fn.includes("cross_source_title") || /跨来源同题/.test(fn), '没有跨源同题文案');
  assert.ok(fn.includes('total_groups'), '没有显示总组数');
  assert.ok(fn.includes('truncated'), '截断时没有说明');
});

test('论文 id 不进 HTML，只用下标，点开时再从数据取', () => {
  const fn = cutFn(PAPERS, 'function paintDupes()');
  assert.ok(fn.includes('data-dupe-open="' + "' + gi + '" + '"'), '没有组下标');
  assert.ok(fn.includes('data-dupe-paper="' + "' + pi + '" + '"'), '没有篇下标');
  assert.ok(!/data-pid/.test(fn), '重复列表把 paper id 写进了 HTML');
  const open = cutFn(PAPERS, "var dupe = t.closest('[data-dupe-open]')");
  assert.ok(open.includes('paper.paper_id') && open.includes('openPaper('),
    '点开时没有从数据里取真实 id');
});
