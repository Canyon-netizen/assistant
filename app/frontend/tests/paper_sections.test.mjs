#!/usr/bin/env node
// app/frontend/tests/paper_sections.test.mjs
//
// 被测对象:app/frontend/js/papers.js 的「按小节浏览全文」整条链路。
//
// 为什么单独一个文件:这整条链路跨了三个位置,任何一处没接上
// 界面上就「看起来有功能、实际不可用」:
//   ① fulltextUrl() 拼不拼 `?section=`      —— 之前从不拼
//   ② 导航的选项从哪来                       —— 之前只有 markdown 切分
//   ③ section_missing / source=chunks 有没有如实告知用户
//
// ② 是核心:后端已经返回 `sections`(commit fafec6f),而前端的小节导航
// 一直靠 `splitFulltextSections()` —— 那是 markdown `^#{1,6}` 切分,
// **PDF 正文没有 `#`**,于是对导入的论文恒切出 1 个叫「开头（元信息）」
// 的假小节,那排按钮是死的。
//
// renderFulltextHtml / fulltextUrl 都关在 IIFE 里,不在 Papers 导出面上。
// 这里用探针把它们暴露出来 —— **测的是真实实现,不是复刻**。
//
// 运行:node app/frontend/tests/paper_sections.test.mjs
// 退出码:0 = 全过;1 = 有用例失败。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');

class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
const clip = (s, n = 200) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length})` : v;
};
function has(out, needle, why) {
  ok(String(out).includes(needle),
    `${why}\n    期望包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}
function lacks(out, needle, why) {
  ok(!String(out).includes(needle),
    `${why}\n    不该包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}

let cached = null;
function probe() {
  if (cached) return cached;
  const src = readFileSync(PAPERS_JS, 'utf8');
  // 在「4.8 渲染汇总」之前注入导出。那是 renderFulltextHtml
  // 与 fulltextUrl 都已经定义、而 boot() 还没跑的位置。
  const marker = /\n\s*\/\/ ---- 4\.8 渲染汇总/;
  ok(marker.test(src), '探针注入点没找到（papers.js 结构变了？）—— 请更新本测试的注入点');
  const patched = src.replace(marker,
    '\n  globalThis.__probe = { render: renderFulltextHtml, url: fulltextUrl };$&');
  const { escapeHtml, notifyToast } = getUtilExports();
  new Function('window', 'document', 'fetch', 'console', 'globalThis', 'escapeHtml', 'notifyToast', patched)(
    {}, undefined, undefined, console, globalThis, escapeHtml, notifyToast);
  cached = globalThis.__probe;
  ok(cached && typeof cached.render === 'function' && typeof cached.url === 'function',
    '探针没拿到 render/url —— papers.js 可能改了函数名');
  return cached;
}

// 后端真 PDF 端到端返回的 payload 形状（见 fafec6f 的验证输出）
const SECTIONS = ['（前言）', 'Abstract', '1 Introduction', '2 Related Work',
  '3 Method', '4 Experiments', '5 Results', '6 Conclusion'];

function fullPayload(over = {}) {
  return Object.assign({
    status: 'ok',
    paper_id: 'p1',
    text: 'Introduction 整节的正文内容。',
    chars: 3018, total_chars: 3018,
    source: 'chunks', source_path: null, chunks: 11,
    overlap_trimmed: true,
    section: '1 Introduction', section_missing: false, truncated: false,
    sections: SECTIONS,
  }, over);
}

const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });

// ── ① fulltextUrl 真的拼 ?section= ────────────────────────────────────
const URL_TESTS = [
  ['不带 section → 不带 query', 'p1', undefined, '/api/papers/p1/fulltext'],
  ['空串 → 整篇', 'p1', '', '/api/papers/p1/fulltext'],
  ['纯空白 → 整篇', 'p1', '   ', '/api/papers/p1/fulltext'],
  ['小节名 → 拼 query 并 encode 空格', 'p1', '3 Method', '/api/papers/p1/fulltext?section=3%20Method'],
  ['中文小节名要 encode', 'p1', '摘要', '/api/papers/p1/fulltext?section=%E6%91%98%E8%A6%81'],
  ['全角括号要 encode', 'p1', '（前言）',
   '/api/papers/p1/fulltext?section=%EF%BC%88%E5%89%8D%E8%A8%80%EF%BC%89'],
  ['带斜杠的 id 仍要 encode', '10.1101/2025.1', '2 Method',
   '/api/papers/10.1101%2F2025.1/fulltext?section=2%20Method'],
];
for (const [name, id, sec, want] of URL_TESTS) {
  test('URL', name, () => {
    const got = probe().url(id, sec);
    ok(got === want, `\n    期望: ${want}\n    实际: ${got}`);
  });
}

// ── ② 服务端小节优先 ────────────────────────────────────────────────
test('渲染', '服务端有 sections 时用真小节，不用 markdown 假小节', () => {
  const html = probe().render(fullPayload(), { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, '1 Introduction', '导航里应有真小节名');
  has(html, '5 Results', '8 个小节都要列出来');
  has(html, '3 Method', '8 个小节都要列出来');
  lacks(html, '开头（元信息）', '不能退回 markdown 假小节（PDF 正文没有 #）');
});

test('渲染', '服务端有 sections 时提供「整篇」回到全文', () => {
  const html = probe().render(fullPayload(), { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, '整篇', '选中某节时要能回到整篇');
  has(html, 'data-act="ft-all"', '「整篇」要绑到能重新请求的动作上');
});

test('渲染', '当前小节带 on 高亮', () => {
  const html = probe().render(fullPayload(), { md: false, chunk: 1e6, name: '3 Method' });
  const onBtn = (html.match(/class="papers-ft-sec on"[^>]*data-sec-name="([^"]+)"/) || [])[1]
    || (html.match(/data-sec-name="([^"]+)"[^>]*class="papers-ft-sec on"/) || [])[1];
  ok(onBtn === '3 Method', `高亮的应该是当前小节 3 Method，实际: ${onBtn || '(没找到 on 按钮)'}`);
});

test('渲染', '小节按钮带 data-sec-name（点击要重新请求）', () => {
  const html = probe().render(fullPayload(), { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, 'data-sec-name="5 Results"', '每个小节都要能带上自己的名字');
  has(html, 'data-act="ft-sec"', '沿用既有的点击动作');
});

test('渲染', 'markdown 路径仍然走前端切分（不回归 DPR）', () => {
  const md = '## 1 Method\n\n方法正文。\n\n## 2 Results\n\n结果正文。';
  const html = probe().render(
    { status: 'ok', text: md, sections: [], truncated: false },
    { md: false, chunk: 1e6 });
  has(html, '1 Method', 'markdown 标题应被前端切成小节');
  has(html, '2 Results', 'markdown 标题应被前端切成小节');
  lacks(html, 'data-act="ft-all"', 'markdown 路径不该出现服务端小节导航的「整篇」');
});

test('渲染', 'sections 为空串/null 时也走 markdown 兜底', () => {
  const md = '## A\n\n正文。';
  for (const v of [null, undefined, ['', '  ', null]]) {
    const html = probe().render(
      { status: 'ok', text: md, sections: v, truncated: false },
      { md: false, chunk: 1e6 });
    has(html, 'A', `sections=${JSON.stringify(v)} 时应回退前端切分`);
  }
});

// ── ③ 诚实标注 ─────────────────────────────────────────────────────
test('诚实', 'section_missing 必须明说，不能显示空白', () => {
  const html = probe().render(
    fullPayload({ section: '9 不存在', section_missing: true, text: '' }),
    { md: false, chunk: 1e6, name: '9 不存在' });
  has(html, '没有', '必须明说这一节不存在');
  has(html, '9 不存在', '要点名是哪一节');
});

test('诚实', 'source=chunks 要说明全文是重建的', () => {
  const html = probe().render(fullPayload(), { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, '重建', 'source=chunks 时要说明全文是重建的');
  has(html, '11', '要说明用了几块重建');
});

test('诚实', 'overlap_trimmed 要说明重叠已消解', () => {
  const html = probe().render(fullPayload({ overlap_trimmed: true }),
    { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, '重叠', 'overlap_trimmed=true 要说出来');
});

test('诚实', 'DPR .txt 路径不谎称重建', () => {
  const html = probe().render(
    { status: 'ok', text: '整篇正文。', sections: ['1 Method'], source: 'dpr_txt',
      chunks: 0, overlap_trimmed: false, truncated: false },
    { md: false, chunk: 1e6, name: '' });
  lacks(html, '重建', 'source=dpr_txt 不是重建的，不能这么说');
});

test('诚实', 'truncated 仍然如实标注', () => {
  const html = probe().render(
    fullPayload({ truncated: true, chars: 100, total_chars: 99999 }),
    { md: false, chunk: 1e6, name: '1 Introduction' });
  has(html, '截断', '截断必须显式说明（静默显示半篇 = 让用户以为论文就这么长）');
});

// ── 运行 ────────────────────────────────────────────────────────────
let failed = 0, group = '';
for (const c of cases) {
  if (c.group !== group) { group = c.group; console.log(`\n── ${group} ──`); }
  try {
    c.run();
    console.log(`  ✓ ${c.name}`);
  } catch (e) {
    failed++;
    console.log(`  ✗ ${c.name}`);
    console.log(`    ${e instanceof Fail ? e.message : ((e && e.stack) || e)}`);
  }
}
console.log(`\n${cases.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
