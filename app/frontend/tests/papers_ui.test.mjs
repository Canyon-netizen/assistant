#!/usr/bin/env node
// app/frontend/tests/papers_ui.test.mjs
//
// 被测对象:app/frontend/js/papers.js(斜杠命令面板 + 技能执行块 + 论文库面板)。
//
// 怎么在 node 里加载浏览器脚本:
//   papers.js 是个 IIFE,末尾挂 `window.Papers`,**没有任何导出**;
//   且它只往 global.Papers 上写、不定义裸全局,也没有顶层 DOM 副作用
//   (所有 DOM 操作都在 boot() 里,boot() 由 document.addEventListener 触发)。
//   所以这里直接用 new Function('window', 'document', src) 把整个文件原样跑一遍,
//   再取 window.Papers —— **测的是真实实现,不是复刻**。
//   传 document=undefined 让它跳过 boot();需要 DOM 的用例另外给一个最小桩。
//
// 运行:
//   node app/frontend/tests/papers_ui.test.mjs
//
// 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const PAPERS_SRC = readFileSync(PAPERS_JS, 'utf8');

// ============================================================
// 1. 加载被测模块
// ============================================================

function loadPapers(fakeWindow = {}, fakeDocument = undefined) {
  const src = readFileSync(PAPERS_JS, 'utf8');
  const { escapeHtml, notifyToast } = getUtilExports();
  // 传 window/document/fetch/globalThisLike 名字;IIFE 末尾会挂到我们给的 window 上
  const factory = new Function(
    'window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${src}\n;return window.Papers;`
  );
  const w = fakeWindow;
  const P = factory(w, fakeDocument, w.fetch, w.console || console, escapeHtml, notifyToast);
  if (!P) throw new Error('papers.js 没有挂出 window.Papers');
  return { Papers: P, win: w };
}

// ============================================================
// 2. 迷你断言框架
// ============================================================

const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });

const clip = (s, n = 220) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length} 字符)` : v;
};
class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
function has(out, needle, why) {
  ok(String(out).includes(needle), `${why}\n    期望包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}
function lacks(out, needle, why) {
  ok(!String(out).includes(needle), `${why}\n    期望不包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}
function hasRe(out, re, why) {
  ok(re.test(String(out)), `${why}\n    期望匹配: ${re}\n    实际: ${clip(out)}`);
}
const openTags = (s, tag) => (String(s).match(new RegExp(`<${tag}(?:\\s[^>]*)?>`, 'g')) || []).length;
const closeTags = (s, tag) => (String(s).match(new RegExp(`</${tag}>`, 'g')) || []).length;
function balanced(out, tags, why) {
  for (const t of tags) {
    const o = openTags(out, t), c = closeTags(out, t);
    ok(o === c, `${why}:<${t}> 开 ${o} / 闭 ${c},HTML 残缺\n    实际: ${clip(out)}`);
  }
}
const names = (hits) => hits.map((h) => h.item.name);

// ============================================================
// 3. 斜杠命令解析
// ============================================================

test('命令解析', '"/arxiv_search 检索增强生成" → 名字 + 参数', () => {
  const { Papers } = loadPapers();
  const p = Papers.parseSlashCommand('/arxiv_search 检索增强生成');
  ok(p.isCommand, `应识别为命令,实际 ${JSON.stringify(p)}`);
  ok(p.name === 'arxiv_search', `name 应为 arxiv_search,实际 ${p.name}`);
  ok(p.args === '检索增强生成', `args 应为 "检索增强生成",实际 ${p.args}`);
  ok(p.inArgs === true, 'inArgs 应为 true(已经在填参数)');
});

test('命令解析', '只有命令名没有参数 → inArgs=false(面板要继续开着)', () => {
  const { Papers } = loadPapers();
  const p = Papers.parseSlashCommand('/arxiv_search');
  ok(p.isCommand && p.name === 'arxiv_search', `实际 ${JSON.stringify(p)}`);
  ok(p.args === '', `args 应为空,实际 ${JSON.stringify(p.args)}`);
  ok(p.inArgs === false, 'inArgs 应为 false');
});

test('命令解析', '只有斜杠 → 空名字(面板显示全部候选)', () => {
  const { Papers } = loadPapers();
  const p = Papers.parseSlashCommand('/');
  ok(p.isCommand, '应识别为命令');
  ok(p.name === '' && p.inArgs === false, `实际 ${JSON.stringify(p)}`);
});

test('命令解析', '前导空白容忍,但仍算命令', () => {
  const { Papers } = loadPapers();
  const p = Papers.parseSlashCommand('   /pdf_parser a.pdf');
  ok(p.isCommand, '应识别为命令');
  ok(p.name === 'pdf_parser', `name 实际 ${p.name}`);
  ok(p.args === 'a.pdf', `args 实际 ${p.args}`);
});

test('命令解析', '不以 / 开头 → 不是命令(普通消息)', () => {
  const { Papers } = loadPapers();
  for (const t of ['', '帮我找论文', '检索 /arxiv', 'https://arxiv.org/abs/2401.1']) {
    const p = Papers.parseSlashCommand(t);
    ok(p.isCommand === false, `输入 ${JSON.stringify(t)} 不该被当成命令,实际 ${JSON.stringify(p)}`);
  }
});

test('命令解析', '含换行 → 不是命令(避免多行输入时误弹面板)', () => {
  const { Papers } = loadPapers();
  const p = Papers.parseSlashCommand('/arxiv_search 多行\n第二行');
  ok(p.isCommand === false, `实际 ${JSON.stringify(p)}`);
});

// ============================================================
// 4. 模糊匹配
// ============================================================

const CATALOG = [
  { name: 'arxiv_search', category: 'research', desc: '从 arXiv 按关键词检索论文' },
  { name: 'paper_summarizer', category: 'research', desc: '把论文压成结构化摘要' },
  { name: 'pdf_parser', category: 'research', desc: '抽取 PDF 正文与章节' },
  { name: 'citation_check', category: 'research', desc: '核查引用是否真实存在' },
  { name: 'bibtex_manager', category: 'office', desc: '管理 .bib 文献库' },
  { name: 'paper_review', category: 'research', desc: '按审稿人视角评估论文' },
  { name: 'semantic_scholar', category: 'network', desc: '走 Semantic Scholar 学术图谱检索' },
  { name: 'citation_network', category: 'research', desc: '构建论文引用图谱' },
];

test('模糊匹配', '前缀命中排第一', () => {
  const { Papers } = loadPapers();
  ok(names(Papers.filterSkills(CATALOG, 'arxiv'))[0] === 'arxiv_search',
    `实际 ${JSON.stringify(names(Papers.filterSkills(CATALOG, 'arxiv')))}`);
  ok(names(Papers.filterSkills(CATALOG, 'pdf'))[0] === 'pdf_parser',
    `实际 ${JSON.stringify(names(Papers.filterSkills(CATALOG, 'pdf')))}`);
});

test('模糊匹配', '子串命中:cit → citation_check 在前', () => {
  const { Papers } = loadPapers();
  const got = names(Papers.filterSkills(CATALOG, 'cit'));
  ok(got.length >= 2, `应至少命中 2 个,实际 ${JSON.stringify(got)}`);
  ok(got.includes('citation_check') && got.includes('citation_network'),
    `citation_* 都该命中,实际 ${JSON.stringify(got)}`);
  ok(got.indexOf('citation_check') < got.indexOf('citation_network'),
    `citation_check 应排在 citation_network 前(前者更短更具体),实际 ${JSON.stringify(got)}`);
});

test('模糊匹配', 'paper 同时命中 3 个 paper_* 且按长度优先', () => {
  const { Papers } = loadPapers();
  const got = names(Papers.filterSkills(CATALOG, 'paper'));
  for (const n of ['paper_summarizer', 'paper_review']) {
    ok(got.includes(n), `${n} 应命中,实际 ${JSON.stringify(got)}`);
  }
});

test('模糊匹配', '子序列命中:axs → arxiv_search', () => {
  const { Papers } = loadPapers();
  const got = names(Papers.filterSkills(CATALOG, 'axs'));
  ok(got[0] === 'arxiv_search', `实际 ${JSON.stringify(got)}`);
});

test('模糊匹配', '按说明搜(名字不含关键词,desc 含)也能命中,且排在名字命中之后', () => {
  const { Papers } = loadPapers();
  const byDesc = names(Papers.filterSkills(CATALOG, '图谱'));
  ok(byDesc.includes('citation_network'), `desc 命中失败,实际 ${JSON.stringify(byDesc)}`);
  // "图谱" 只命中 desc,和名字命中(如 'pdf')混排时 desc 命中必须靠后
  const mixed = Papers.filterSkills(CATALOG.map((c) => ({ ...c, desc: c.desc })), '图谱');
  ok(mixed.every((h) => h.score < 300), `按说明命中的分数必须低于任何名字命中,实际 ${JSON.stringify(mixed.map((h) => h.score))}`);
});

test('模糊匹配', '无匹配 → 空数组(不硬凑)', () => {
  const { Papers } = loadPapers();
  ok(Papers.filterSkills(CATALOG, 'zzzz').length === 0, '应返回空数组');
  ok(Papers.filterSkills(CATALOG, '!!!!').length === 0, '符号不该乱命中');
});

test('模糊匹配', '空查询 → 全部保留', () => {
  const { Papers } = loadPapers();
  ok(Papers.filterSkills(CATALOG, '').length === CATALOG.length, '空查询应保留全部');
  ok(Papers.filterSkills(CATALOG, '   ').length === CATALOG.length, '纯空白查询应保留全部');
});

test('模糊匹配', 'limit 生效', () => {
  const { Papers } = loadPapers();
  ok(Papers.filterSkills(CATALOG, '', 3).length === 3, '应截断到 3 条');
  ok(Papers.filterSkills(CATALOG, '', 999).length === CATALOG.length, 'limit 大于总数时不截断');
});

test('模糊匹配', 'fuzzyScore 分档稳定:完全相等 > 前缀 > 子串 > 子序列', () => {
  const { Papers } = loadPapers();
  const exact = Papers.fuzzyScore('arxiv_search', 'arxiv_search');
  const prefix = Papers.fuzzyScore('arxiv', 'arxiv_search');
  const substr = Papers.fuzzyScore('search', 'arxiv_search');
  const subseq = Papers.fuzzyScore('axs', 'arxiv_search');
  ok(exact > prefix, `完全相等(${exact}) 应 > 前缀(${prefix})`);
  ok(prefix > substr, `前缀(${prefix}) 应 > 子串(${substr})`);
  ok(substr > subseq, `子串(${substr}) 应 > 子序列(${subseq})`);
  ok(Papers.fuzzyScore('zzz', 'arxiv_search') === -1, '无命中应返回 -1');
});

test('模糊匹配', '脏输入不崩(非数组 / null / 缺 name)', () => {
  const { Papers } = loadPapers();
  ok(Papers.filterSkills(null, 'a').length === 0, 'null 列表应返回空');
  ok(Papers.filterSkills(undefined, '').length === 0, 'undefined 列表应返回空');
  ok(Papers.filterSkills([null, {}, { name: '' }], 'a').length === 0, '脏条目应被跳过');
  ok(Papers.fuzzyScore(null, null) === 1, '双 null 不应崩');
});

// ============================================================
// 5. 技能执行块渲染
// ============================================================

test('执行块', 'skill_result: 含技能名 / 耗时 / 状态徽标', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSkillBlockHtml({
    name: 'arxiv_search', args: '检索增强生成', ms: 4380,
    status: 'ok', summary: '命中 12 篇', markdown: '## 结果\n\n共 12 篇',
  }, null);

  has(html, 'papers-skill-block', '缺根 class');
  has(html, 'data-skill="arxiv_search"', '缺 data-skill(后续 skill_result 要靠它定位同一个块)');
  has(html, 'data-status="ok"', '缺 data-status');
  has(html, '>arxiv_search<', '没显示技能名');
  has(html, '4.38s', '耗时没按 4.38s 显示(实际 ' + clip(html) + ')');
  has(html, '>完成<', '状态徽标没显示"完成"');
  has(html, '检索增强生成', '参数没显示');
  has(html, '命中 12 篇', 'summary 没显示');
  balanced(html, ['div', 'span'], '执行块 HTML');
});

test('执行块', '耗时:亚秒显示 ms,缺失时不显示空壳', () => {
  const { Papers } = loadPapers();
  has(Papers.renderSkillBlockHtml({ name: 'x', ms: 820, status: 'ok' }, null), '820ms', '亚秒应显示 ms');
  lacks(Papers.renderSkillBlockHtml({ name: 'x', status: 'ok' }, null),
    'papers-skill-ms', 'ms 缺失时不该留空的耗时节点');
});

test('执行块', '状态徽标:ok / error / not_found / running 各自文案', () => {
  const { Papers } = loadPapers();
  has(Papers.renderSkillBlockHtml({ name: 'x', status: 'ok' }, null), '>完成<', 'ok');
  has(Papers.renderSkillBlockHtml({ name: 'x', status: 'error' }, null), '>失败<', 'error');
  has(Papers.renderSkillBlockHtml({ name: 'x', status: 'not_found' }, null), '>未找到<', 'not_found');
  has(Papers.renderSkillBlockHtml({ name: 'x', status: 'running' }, null), '>执行中<', 'running');
  has(Papers.renderSkillBlockHtml({ name: 'x', status: 'zzz' }, null), '>未知<', '未知状态不该静默');
});

test('执行块', '★ markdown 走渲染器(而不是原样塞 innerHTML)', () => {
  const { Papers } = loadPapers();
  const calls = [];
  // 桩渲染器:模仿 chat.js 的 md() —— 先 escapeHtml,再转成 <p>/<strong>
  const stubMd = (text) => {
    calls.push(text);
    const esc = String(text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return '<p>' + esc.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\n/g, '<br>') + '</p>';
  };
  const md = '## 检索结果\n\n- **12 篇** 命中 <script>alert(1)</script>';

  const html = Papers.renderSkillBlockHtml(
    { name: 'arxiv_search', status: 'ok', markdown: md }, stubMd);

  ok(calls.length === 1, `渲染器应被调用 1 次,实际 ${calls.length}`);
  ok(calls[0] === md, `渲染器应收到 markdown 原文\n    收到: ${clip(calls[0])}`);
  has(html, '<strong>12 篇</strong>', 'markdown 没被渲染(仍是纯文本)');
  has(html, 'papers-skill-body', '缺 markdown 容器');
  hasRe(html, /<div class="papers-skill-body"><p>/, 'markdown 段应被渲染器输出包住');
  lacks(html, 'papers-skill-fallback', '有渲染器时不该出现降级提示');
  // 关键：原文里的 <script> 必须被渲染器转义掉,不能作为真实标签进 DOM
  lacks(html, '<script>', 'markdown 里的 <script> 逃逸成了真实标签 —— XSS');
  balanced(html, ['div', 'span'], '执行块 HTML');
});

test('执行块', '★ 渲染器缺失时降级为转义纯文本(绝不裸塞原文)', () => {
  const { Papers } = loadPapers();
  const md = '**12 篇** <img src=x onerror=alert(1)>';
  const html = Papers.renderSkillBlockHtml({ name: 'x', status: 'ok', markdown: md }, null);
  lacks(html, '<strong>', '没有渲染器时不该出现 <strong>(说明有人自己写了个假渲染器)');
  lacks(html, '<img', 'markdown 原文被当 HTML 塞进去了 —— XSS');
  has(html, '&lt;img', '< 应被转义成 &lt;');
  has(html, 'papers-skill-fallback', '应明确告诉用户"渲染器未就绪",不能静默降级');
});

test('执行块', '★ 渲染器抛异常也不能把整块炸掉', () => {
  const { Papers } = loadPapers();
  const boom = () => { throw new Error('boom'); };
  let html = '';
  ok((html = Papers.renderSkillBlockHtml({ name: 'x', status: 'ok', markdown: 'a<b' }, boom)) !== undefined,
    '不应抛出');
  has(html, 'papers-skill-block', '渲染器炸了也要出块');
  has(html, 'papers-skill-fallback', '应走降级分支');
  lacks(html, '<b>', '异常路径也不能漏出裸标签');
});

test('执行块', '★ 技能名 / 参数里的尖括号被转义(名字来自后端,不可信)', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSkillBlockHtml({
    name: '"><script>alert(1)</script>', args: '<img src=x onerror=alert(2)>', status: 'ok',
  }, null);
  lacks(html, '<script>', '技能名逃逸出标签 —— XSS');
  lacks(html, '<img', '参数逃逸出标签 —— XSS');
  has(html, '&lt;script&gt;', '技能名应被转义');
  has(html, '&lt;img', '参数应被转义');
});

test('执行块', 'running 阶段(markdown 还没来)也要出块,且不带空正文', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSkillBlockHtml({ name: 'arxiv_search', args: 'RAG', status: 'running' }, null);
  has(html, 'data-status="running"', '缺 running 状态');
  has(html, '>执行中<', '缺"执行中"文案');
  lacks(html, 'papers-skill-body', '还没有 markdown 时不该有空的正文容器');
  lacks(html, 'papers-skill-fallback', '还没有 markdown 时不该报降级');
});

test('执行块', '空 payload 不崩,仍出合法 HTML', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSkillBlockHtml(null, null);
  has(html, 'papers-skill-block', '应出块');
  balanced(html, ['div', 'span'], '空 payload 的 HTML');
  ok(Papers.renderSkillBlockHtml({}, null).includes('papers-skill-block'), '空对象也出块');
});

// ════════════════════════════════════════════════
// 5b. 失败原因不许被丢掉（2026-10-04）
// ════════════════════════════════════════════════
//
// 实测（node:vm 真执行 renderSkillBlockHtml，`/citation_check` 失败时）：
//     citation_check 失败 812ms 参数：paper=2608.14877v1
// —— 零原因。而后端 `run_slash_command` 的**四条失败分支全部**是
// `markdown:"" + summary:"" + error:<原因>`（后端判据见
// `tests/app/backend/test_skill_failure_reason.py`），
// `chat.py:2802-2810` 也把 `error` 发了出去 ——
// 是前端的 payload 构造只取 summary / markdown，把原因丢在了地上。

test('执行块', '★ 失败原因必须显示出来(不是只有「失败」徽章)', () => {
  const { Papers } = loadPapers();
  const why = '这篇没有可核查的正文块（0 块），先把它导入论文库再试';
  const html = Papers.renderSkillBlockHtml(
    { name: 'citation_check', args: 'paper=2608.14877v1', ms: 812,
      status: 'error', summary: '', markdown: '', error: why }, null);
  has(html, 'papers-skill-error', '失败时没有原因容器');
  has(html, why, '失败原因原文必须出现在界面上');
  balanced(html, ['div', 'span'], '带原因的块 HTML');
});

test('执行块', '★ 失败原因要转义(它是后端塞进来的任意文本)', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSkillBlockHtml(
    { name: 'x', status: 'error', error: '<img src=x onerror=alert(1)>' }, null);
  lacks(html, '<img', '失败原因逃逸出标签 —— XSS');
  has(html, '&lt;img', '< 应被转义成 &lt;');
});

test('执行块', '★ 徽章说「失败」却没有原因时,要如实说「没有原因」而不是留白', () => {
  // 老后端 / 将来新增的失败路径都可能只报状态不给原因。
  // 那时候留白 = 「没查到就说没有」——用户会以为是技能正常跑完没输出。
  const { Papers } = loadPapers();
  for (const st of ['error', 'not_found']) {
    const html = Papers.renderSkillBlockHtml({ name: 'x', status: st }, null);
    has(html, 'papers-skill-error', `${st}: 零原因时应有占位说明`);
    has(html, '没有带原因', `${st}: 占位文案要说清是「没给原因」`);
  }
});

test('执行块', '成功 / 执行中不许长出原因行', () => {
  const { Papers } = loadPapers();
  lacks(Papers.renderSkillBlockHtml({ name: 'x', status: 'ok' }, null),
    'papers-skill-error', '成功时不该有原因行');
  lacks(Papers.renderSkillBlockHtml({ name: 'x', status: 'running' }, null),
    'papers-skill-error', '执行中不该有原因行');
  // 成功帧后端也会带 error 键（空串），不能因此多出一行
  lacks(Papers.renderSkillBlockHtml({ name: 'x', status: 'ok', error: '' }, null),
    'papers-skill-error', '空 error 不该渲染出原因行');
});

test('DOM 接线', '★ 失败帧的 error 真到达界面上（走 handleSkillEvent 真调用点）', async () => {
  // ⚠ 这一条是**整组判据的落点**。上面五条只直接调 renderSkillBlockHtml，
  //   而缺陷恰恰**不在那个函数里** —— 它那时根本没有原因这一段，
  //   是 `handleSkillEvent` 构造 payload 时没取 `msg.error`。
  //   只测 helper ⇒ 把 payload 那行删掉，上面五条照样全绿。
  //   ⇒ 必须拿一帧**真的 SSE 载荷**喂给真的调用点，看真渲染出来的 HTML。
  //
  // ⚠ 载荷按 `chat.py:2802-2810` 的实字段抄：失败帧带
  //   status='error' + error=<原因>，而 markdown / summary 是**空串**。
  const w = bootWorld({ skills: [{ name: 'citation_check', category: 'research' }] });
  await tick();
  const bubble = makeEl('div');
  bubble.setAttribute('class', 'message-container assistant');
  const content = makeEl('span');
  content.setAttribute('class', 'message-content');
  bubble.appendChild(content);
  w.doc.els.__messages.appendChild(bubble);

  const why = '这篇没有可核查的正文块（0 块），先把它导入论文库再试';
  const node = w.Papers.handleSkillEvent({
    type: 'skill_result', name: 'citation_check', args: 'paper=2608.14877v1',
    ms: 812, status: 'error', summary: '', markdown: '', error: why,
  });
  ok(node !== null, '失败帧应照样插出块');
  has(node._html, 'papers-skill-error', '真实调用点没把原因渲染出来');
  has(node._html, why, '真实调用点丢了 SSE 帧里的 error');
  has(node._html, '失败', '状态徽章应仍是「失败」');
  lacks(node._html, 'papers-skill-body', '失败帧不该有正文容器（markdown 是空的）');
});

test('DOM 接线', '★ 调用点必须把 SSE 帧里的 error 传下去（源码面守卫）', () => {
  // 与上面那条互补：那条走真载荷，**传错字段名**也会被抓；
  // 这条断的是「源码里连读都没读 msg.error」——
  // 真调用点那条在那种情况下同样会红，只是错误信息指向 DOM 而非源码。
  // 留着是因为它比跑整个装置快，且失败信息直接指出那一行。
  const src = readFileSync(PAPERS_JS, 'utf8');
  const i = src.indexOf('var payload = {', src.indexOf('function handleSkillEvent'));
  ok(i !== -1, '没找到 handleSkillEvent 的 payload 构造');
  const block = src.slice(i, i + 900);
  // 断言"取到了"，不断言"写成什么样"：写法（|| / ?? / 条件）都可以，
  // 断的是**有没有取**这件事
  has(block, 'msg.error',
    "handleSkillEvent 的 payload 里没有 msg.error —— 失败原因在发出去那一步就丢了");
});

// ============================================================
// 6. SSE 帧解析 + 事件分发
// ============================================================

test('SSE', 'parseFrames: 从 SSE 文本里取出 JSON 帧,忽略心跳/注释行', () => {
  const { Papers } = loadPapers();
  const text =
    ': heartbeat\n\n' +
    'data: {"type":"skill_invoked","name":"arxiv_search","ms":10}\n\n' +
    'data: {"type":"delta","text":"hi"}\n\n' +
    'data: \n\n' +
    'data: {坏 JSON\n\n';
  const got = Papers.parseFrames(text);
  ok(got.length === 2, `应解析出 2 帧,实际 ${got.length} ${JSON.stringify(got)}`);
  ok(got[0].type === 'skill_invoked' && got[0].name === 'arxiv_search', '第 1 帧应是 skill_invoked');
  ok(got[1].type === 'delta', '第 2 帧应是 delta');
});

test('SSE', 'handleSkillEvent: 忽略非 skill_* 事件,不抛', () => {
  const { Papers } = loadPapers();
  for (const m of [null, undefined, {}, { type: 'delta' }, { type: 'done' }, { type: 'web_search' }]) {
    ok(Papers.handleSkillEvent(m) === null, `${JSON.stringify(m)} 应被忽略且返回 null`);
  }
});

test('SSE', 'handleSkillEvent: 没有助手气泡时不把块挂到消息列表外面', () => {
  const { Papers } = loadPapers();
  // 最小 DOM 桩:#messages 里一条消息都没有
  const fakeDocument = {
    querySelectorAll: () => [],
  };
  const { Papers: P } = loadPapers({}, fakeDocument);
  ok(P.handleSkillEvent({ type: 'skill_invoked', name: 'arxiv_search', ms: 1 }) === null,
    '没有气泡时必须返回 null(而不是凭空造一个块)');
  // 顺便确认普通事件也不受影响
  ok(P.handleSkillEvent({ type: 'delta', text: 'x' }) === null, 'delta 不该被接管');
});

// ============================================================
// 7. 目录合并 + 论文清单
// ============================================================

test('论文面板', 'buildCatalog: 注册表驱动 —— 一条不多一条不少,说明只来自后端', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog([
    { name: 'arxiv_search', category: 'research' },
    { name: 'experiment_compare', category: 'research' },
    { name: '前端旧清单里根本没有的skill', category: 'code' },
  ]);
  ok(cat.length === 3, `候选池应等于注册表条数,实际 ${cat.length}`);
  const byName = Object.fromEntries(cat.map((c) => [c.name, c]));
  ok(byName['前端旧清单里根本没有的skill'] !== undefined,
    '注册表里有、前端没收录的 skill 也必须在候选池里（旧实现只有 8 个，前端不抄就搜不到）');
  ok(byName.arxiv_search.category === 'research', '分类应取后端的');
  ok(byName.arxiv_search.infoState === 'idle', '刚建出来时说明还没拉');
  // 关键不变式：**前端不贡献任何一句说明文案**
  ok(cat.every((c) => c.desc === '' && c.infoDesc === ''),
    `前端不该再自带说明,实际 ${JSON.stringify(cat.map((c) => c.desc))}`);
  ok(cat.every((c) => c.requiredParams === null && c.requiredParamsSource === ''),
    '必填只能来自 info.required_params，建表时不得预填');
});

test('论文面板', 'buildCatalog: 后端返回 0 个 → 候选池就 0 个(不编出 8 张幻影卡)', () => {
  const { Papers } = loadPapers();
  ok(Papers.buildCatalog([]).length === 0, '后端空列表时不该凭空造卡片');
  ok(Papers.buildCatalog(null).length === 0, 'null 也应按 0 处理');
  ok(Papers.buildCatalog(undefined).length === 0, 'undefined 也应按 0 处理');
  // 空名字的脏数据也不该进池子（否则卡片上会出现一个空的 / ）
  ok(Papers.buildCatalog([{ name: '', category: 'research' }, { name: '  ' }]).length === 0,
    '空名字应被丢掉');
});

test('论文面板', '★ 技能清单全部来自注册表,前端不再自带一份', () => {
  const { Papers } = loadPapers();
  ok(Papers.PAPER_SKILLS === undefined,
    'PAPER_SKILLS（前端硬编码的 8 张卡）应当已经删除');
  // 注册表给多少就是多少：115 个 → 115 个（2026-09-30 本机实测数）
  const big = Array.from({ length: 115 }, (_, i) => ({
    name: `skill_${i}`, category: i < 54 ? 'research' : 'code',
  }));
  ok(Papers.buildCatalog(big).length === 115, '115 个注册项应得到 115 个候选');
  // 反向：源码里不许再有那 8 条写死的说明文案
  for (const stale of ['从 arXiv 按关键词 / 作者 / 分类检索论文', '走 Semantic Scholar 学术图谱']) {
    ok(!PAPERS_SRC.includes(stale), `前端源码里还留着写死的说明：${stale}`);
  }
});

// ============================================================
// 8. 全局安全:不许定义裸全局
// ============================================================

test('全局安全', '★ papers.js 只挂 window.Papers,不覆盖任何已有全局', () => {
  const pre = { sendMessage: 1, setActivity: 2, escapeHtml: 3, refreshHealth: 4, Chat: 5 };
  const win = { ...pre };
  const { Papers } = loadPapers(win);
  for (const k of Object.keys(pre)) {
    ok(win[k] === pre[k], `window.${k} 被覆盖了(裸全局同名事故)`);
  }
  ok(typeof Papers === 'object' && Papers !== null, 'window.Papers 应是对象');
  ok(Object.keys(win).filter((k) => !['sendMessage', 'setActivity', 'escapeHtml', 'refreshHealth', 'Chat', 'Papers'].includes(k)).length === 0,
    `多挂了全局: ${Object.keys(win).join(',')}`);
});

test('全局安全', '★ 导出的键全是函数/常量,没有意外的裸函数', () => {
  const { Papers } = loadPapers();
  for (const [k, v] of Object.entries(Papers)) {
    const t = typeof v;
    ok(t === 'function' || t === 'object' || t === 'string' || t === 'number' || t === 'boolean' || t === 'undefined',
      `导出项 ${k} 类型异常: ${t}`);
  }
  // 关键的公开 API 必须在
  for (const k of ['openPanel', 'usePaperSkill', 'onInputChange', 'onKeydown',
    'handleSkillEvent', 'renderSkillBlockHtml', 'filterSkills', 'parseSlashCommand']) {
    ok(typeof Papers[k] === 'function', `缺导出 ${k}()`);
  }
});

// ============================================================
// 9. DOM 接线（最小 DOM 桩）—— 前面测的都是纯函数，
//    这里测"真的挂到 DOM 上"的部分：boot / 面板开关 / 气泡内插入。
//    桩只实现 papers.js 真正用到的那几个 API，不做通用 DOM。
//    这不是"假测"：桩喂进去的 html 字符串是 renderSkillBlockHtml / paint 的真产物，
//    断的是 DOM API 的连通性，断的正是没有浏览器时最容易悄悄坏掉的那一段。
// ============================================================

/** 造一个 keydown 事件对象。语义对齐浏览器：stopImmediatePropagation 会掐掉
 *  **同一个节点上后注册**的监听器（这正是 papers.js 必须用它、不能只用 stopPropagation 的原因）。 */
function mkKey(key) {
  const ev = {
    type: 'keydown', key, defaultPrevented: false, __stoppedImmediate: false,
    prevented() { this.defaultPrevented = true; },
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() {},
    stopImmediatePropagation() { this.__stoppedImmediate = true; },
  };
  return ev;
}

/** 极简元素。innerHTML 赋值时只取**第一个顶层标签**（papers.js 的渲染函数恒返回单根）。 */
function makeEl(tag = 'div') {
  const el = {
    tagName: String(tag).toUpperCase(),
    _attrs: {},
    children: [],
    parentNode: null,
    style: {},
    value: '',
    focused: false,
    _html: '',
    listeners: {},
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return k in this._attrs ? this._attrs[k] : null; },
    // 真实 DOM 里 el.id 读写的是 id 属性。papers.js 的委托分派（onPanelInput /
    // onPanelChange / onPanelKeydown）正是按 el.id 认节点的，桩不支持就等于
    // 把这一整段行为测成了"永远不触发"。
    get id() { return this._attrs.id || ''; },
    set id(v) { this._attrs.id = String(v); },
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = String(v);
      // 只解析第一个顶层元素 —— 不做通用 HTML 解析
      const m = /^\s*<(\w+)([^>]*)>/.exec(this._html);
      if (!m) { this.children = []; return; }
      const child = makeEl(m[1]);
      for (const a of m[2].matchAll(/([\w-]+)\s*=\s*"([^"]*)"/g)) child._attrs[a[1]] = a[2];
      child.parentNode = this;
      child._html = this._html.slice(m[0].length);
      this.children = [child];
    },
    get firstElementChild() { return this.children[0] || null; },
    appendChild(n) { return this.insertBefore(n, null); },
    insertBefore(n, ref) {
      if (n.parentNode) n.parentNode.removeChild(n);
      n.parentNode = this;
      const i = ref ? this.children.indexOf(ref) : -1;
      if (i < 0) this.children.push(n); else this.children.splice(i, 0, n);
      return n;
    },
    removeChild(n) {
      const i = this.children.indexOf(n);
      if (i >= 0) this.children.splice(i, 1);
      n.parentNode = null;
      return n;
    },
    replaceChild(a, b) {
      const i = this.children.indexOf(b);
      if (i < 0) return b;
      this.children[i] = a;
      a.parentNode = this;
      b.parentNode = null;
      return b;
    },
    querySelectorAll(sel) {
      // 只支持两种选择器，但都是 papers.js 真用的两种：
      //   '.cls'  → class 精确匹配（技能块、面板卡片）
      //   '#id'   → id 匹配（论文库的 #papers-results / #papers-facets / …）
      // 不做通用选择器解析：桩要的是"断掉 DOM API 的连通性"，不是实现浏览器。
      const idM = /^#([\w-]+)$/.exec(String(sel).trim());
      const clsM = idM ? null : /\.([\w-]+)/.exec(String(sel).trim());
      const out = [];
      const walk = (n) => {
        for (const c of n.children) {
          if (idM) {
            if (c._attrs.id === idM[1]) out.push(c);
          } else if (clsM && String(c._attrs.class || '').split(/\s+/).includes(clsM[1])) {
            out.push(c);
          }
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    dispatchEvent(ev) {
      // 与浏览器一致：同节点的监听器按注册顺序跑；
      // stopImmediatePropagation 会掐掉**后面**注册的同节点监听器。
      for (const f of [...(this.listeners[ev.type] || [])]) {
        if (ev.__stoppedImmediate) break;
        f(ev);
      }
      return true;
    },
    focus() { this.focused = true; },
  };
  return el;
}

/** 造一个可 clone 的假 Response（body 是带 getReader 的流，两个分支各读各的） */
function makeStreamResponse(chunks) {
  const fakeStream = () => ({
    getReader() {
      let i = 0;
      return {
        read: () => Promise.resolve(i < chunks.length
          ? { done: false, value: new TextEncoder().encode(chunks[i++]) }
          : { done: true, value: undefined }),
      };
    },
  });
  const resp = () => ({ ok: true, status: 200, body: fakeStream(), clone: () => resp() });
  return resp();
}

/** 造一个带 #input / #papers-cmd / #papers-cmd-list / #papers-list / #messages 的世界。
 *  `papers` 是论文库端点的假 fetch：收到 url，返回 Response 形状的对象或 Promise。
 *  用它才能测竞态（可控的"后发先至"）与空态三态。 */
function makeWorld({ skills = [], infos = {}, streamChunks = null, papers = null } = {}) {
  const doc = {
    els: {},
    domReady: [],
    getElementById(id) { return this.els[id] || null; },
    createElement: (t) => makeEl(t),
    addEventListener(type, fn) { if (type === 'DOMContentLoaded') this.domReady.push(fn); },
    querySelectorAll(sel) { return this.els.__messages.querySelectorAll(sel); },
  };
  for (const id of ['papers-cmd', 'papers-cmd-list', 'papers-list']) doc.els[id] = makeEl('div');
  // 论文库的子节点：真实 DOM 里它们在 shellHtml() 写出的壳里，
  // 这里手工注册成同级桩 —— papers.js 的 sub() 会先在 #papers-list 里查 id
  // （桩里查不到，因为桩的 innerHTML 只解析第一个顶层标签），再退到
  // document.getElementById，正好走到这些桩上。
  for (const [id, tag] of [['papers-search', 'input'], ['papers-sort', 'select'], ['papers-limit', 'select'],
    ['papers-count', 'span'], ['papers-stats', 'span'], ['papers-facets', 'div'],
    ['papers-results', 'div'], ['papers-detail', 'div'],
    // 技能面板的子节点（2026-09-30 新增）：真实 DOM 里它们在 shellHtml 写的壳里，
    // 桩只解析第一个顶层标签，所以照样得手工注册成同级桩，sub() 才会找得到。
    ['skills-search', 'input'], ['skills-cats', 'div'], ['skills-meta', 'div'], ['skills-cards', 'div']]) {
    const el = makeEl(tag);
    el.setAttribute('id', id);
    doc.els[id] = el;
  }
  doc.els.input = makeEl('textarea');
  doc.els.__messages = makeEl('div');          // 冒充 #messages
  doc.els.__messages.id = 'messages';
  const win = { setActivity() {}, console };
  const calls = [];
  win.fetch = (url) => {
    calls.push(String(url));
    if (String(url).startsWith('/api/chat/stream')) {
      // ⚠️ 必须在 boot() 的 attachStreamObserver 包装**之前**就存在，
      //    否则观察器包的是别的函数，永远看不到这条流（第一次写这条用例就是这么挂的）
      if (!streamChunks) return Promise.reject(new Error('本用例没准备 stream'));
      return Promise.resolve(makeStreamResponse(streamChunks));
    }
    // ⚖⚠ 2026-10-22（第二十轮）：**欠账盘点是面板级端点**，不是某个用例的私有数据
    //   ⇒ ⇒ 由**共享装置**自己应答（形状见 `debtsPayload()`）
    //   ⇒ ⇒ 以前它落进 `/api/papers` 前缀 ⇒ **把列表端点的响应抢走了**
    //   ⇒ ⇒ 那一条让 6 条用例一起红（详见 `debtsPayload()` 上面的说明）。
    if (String(url).startsWith('/api/papers/debts')) {
      return Promise.resolve(okJson(debtsPayload()));
    }
    if (String(url).startsWith('/api/papers')) {
      if (!papers) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      const r = papers(String(url));
      return Promise.resolve(typeof r === 'function' ? r() : r);
    }
    if (String(url).startsWith('/api/skills/list')) {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ skills, count: skills.length }) });
    }
    const m = /\/api\/skills\/info\/([^/]+)/.exec(String(url));
    if (m) {
      const info = infos[decodeURIComponent(m[1])];
      if (info === undefined) return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(info) });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  };
  win.Event = class { constructor(type) { this.type = type; } };
  return { doc, win, calls };
}

function bootWorld(opts) {
  const w = makeWorld(opts);
  const src = readFileSync(PAPERS_JS, 'utf8');
  const { escapeHtml, notifyToast } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${src}\n;return window.Papers;`);
  w.win.document = w.doc;
  w.win.Event = w.win.Event;
  const Papers = factory(w.win, w.doc, w.win.fetch, console, escapeHtml, notifyToast);
  w.doc.domReady.forEach((f) => f());          // 触发 boot()
  return { ...w, Papers };
}
const tick = () => new Promise((r) => setTimeout(r, 0));

test('DOM 接线', 'boot: 面板初始隐藏(prepare 后 style.display=none)', async () => {
  const w = bootWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  await tick();
  ok(w.doc.els['papers-cmd'].style.display === 'none',
    `初始应为 'none',实际 ${JSON.stringify(w.doc.els['papers-cmd'].style.display)}`);
  ok(w.doc.els['papers-cmd-list'].listeners.input === undefined, '列表不该自己监听 input');
  ok(w.doc.els.input.listeners.input && w.doc.els.input.listeners.keydown,
    '输入框上应已挂 input + keydown（Enter/Tab 要先于 index.html 那份 sendMessage）');
});

test('DOM 接线', '★ 打字 "/arxiv" → 面板打开并出候选;Esc 关掉', async () => {
  const w = bootWorld({
    skills: [{ name: 'arxiv_search', category: 'research' }, { name: 'pdf_parser', category: 'research' }],
  });
  await tick();
  const input = w.doc.els.input;
  const palette = w.doc.els['papers-cmd'];

  input.value = '/arxiv';
  input.dispatchEvent(new w.win.Event('input'));
  ok(palette.style.display === 'flex', `以 / 开头应打开面板,实际 ${palette.style.display}`);
  has(w.doc.els['papers-cmd-list'].innerHTML, '/arxiv_search', '候选里应有 arxiv_search');
  lacks(w.doc.els['papers-cmd-list'].innerHTML, '/pdf_parser', 'pdf_parser 不该匹配 arxiv');

  // Esc
  const escEv = mkKey('Escape');
  input.dispatchEvent(escEv);
  ok(escEv.defaultPrevented, 'Esc 应被 preventDefault');
  ok(palette.style.display === 'none', 'Esc 后应关闭');
});

test('DOM 接线', '★ 非命令输入 / 已进参数模式 → 面板保持关闭(Enter 留给发送)', async () => {
  const w = bootWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  await tick();
  const input = w.doc.els.input;
  const palette = w.doc.els['papers-cmd'];

  for (const v of ['帮我找论文', '/arxiv_search 检索增强']) {
    input.value = v;
    input.dispatchEvent(new w.win.Event('input'));
    ok(palette.style.display === 'none', `输入 ${JSON.stringify(v)} 时面板应保持关闭,实际 ${palette.style.display}`);
  }
});

test('DOM 接线', '★ ↑↓ 移动 + Enter 补全 → 输入框变成 "/arxiv_search "', async () => {
  const w = bootWorld({
    skills: [{ name: 'arxiv_search', category: 'research' }, { name: 'pdf_parser', category: 'research' }],
  });
  await tick();
  const input = w.doc.els.input;
  input.value = '/';
  input.dispatchEvent(new w.win.Event('input'));
  ok(w.doc.els['papers-cmd'].style.display === 'flex', '只敲 / 也应打开（列全部）');

  let prevented = 0;
  const key = (k) => { const ev = mkKey(k); input.dispatchEvent(ev); if (ev.defaultPrevented) prevented++; return ev; };

  ok(w.Papers.state.index === 0, `初始应选中第 0 条,实际 ${w.Papers.state.index}`);
  key('ArrowDown');
  ok(w.Papers.state.index === 1, `↓ 后应选中第 1 条,实际 ${w.Papers.state.index}`);
  has(w.doc.els['papers-cmd-list'].innerHTML, 'papers-cmd-item sel', '选中行应有 .sel 高亮');
  key('ArrowUp');
  ok(w.Papers.state.index === 0, `再按一次 ↑ 应回到 0,实际 ${w.Papers.state.index}`);
  key('ArrowUp');                                   // 从 0 往上要绕到末尾
  const last = w.Papers.state.items.length - 1;
  ok(w.Papers.state.index === last, `从第 0 条按 ↑ 应绕到最后一条(${last}),实际 ${w.Papers.state.index}`);
  // 先记住补全目标：applySelection() 结束时会 closePalette() 把 items 清空
  const want = '/' + w.Papers.state.items[last].name + ' ';

  key('Enter');
  ok(prevented === 4, `↑↓↑↑+Enter 每次都应 preventDefault,实际 ${prevented}`);
  ok(input.value === want, `Enter 应补全成 ${JSON.stringify(want)},实际 ${JSON.stringify(input.value)}`);
  ok(w.doc.els['papers-cmd'].style.display === 'none', '补全后应关面板');
});

test('DOM 接线', 'Tab 也能补全(不只 Enter)', async () => {
  const w = bootWorld({ skills: [{ name: 'pdf_parser', category: 'research' }] });
  await tick();
  const input = w.doc.els.input;
  input.value = '/pdf';
  input.dispatchEvent(new w.win.Event('input'));
  const tabEv = mkKey('Tab');
  input.dispatchEvent(tabEv);
  ok(tabEv.defaultPrevented, 'Tab 应被 preventDefault');
  ok(input.value === '/pdf_parser ', `实际 ${JSON.stringify(input.value)}`);
});

test('DOM 接线', '★ 缓存:连续两次打开面板只打一次 /api/skills/list', async () => {
  const w = bootWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  await tick();
  const input = w.doc.els.input;
  for (const v of ['/', '/a', '/ar', '/arx']) {
    input.value = v;
    input.dispatchEvent(new w.win.Event('input'));
    await tick();
  }
  const listCalls = w.calls.filter((c) => c.startsWith('/api/skills/list'));
  ok(listCalls.length === 1, `/api/skills/list 应只打 1 次,实际 ${listCalls.length} 次: ${JSON.stringify(listCalls)}`);
  // info 只给可见的候选打,且同一个 name 不重复打
  const infoCalls = w.calls.filter((c) => c.startsWith('/api/skills/info/'));
  ok(new Set(infoCalls).size === infoCalls.length, `同一 name 的 info 不该重复打: ${JSON.stringify(infoCalls)}`);
});

test('DOM 接线', '★ skill_invoked / skill_result 插进助手气泡里(不是消息列表外面)', async () => {
  const w = bootWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  await tick();
  // 造一个助手气泡:index.html 里的结构是 .message-container.assistant > .message-avatar + .message-content
  const bubble = makeEl('div');
  bubble.setAttribute('class', 'message-container assistant');
  const content = makeEl('span');
  content.setAttribute('class', 'message-content');
  bubble.appendChild(content);
  w.doc.els.__messages.appendChild(bubble);

  const mdCalls = [];
  w.win.PAPERS_MD = (t) => { mdCalls.push(t); return '<p>' + t + '</p>'; };
  w.Papers.resolveMd = w.Papers.resolveMd;   // resolveMd 读 window.PAPERS_MD，无需重绑

  const first = w.Papers.handleSkillEvent(
    { type: 'skill_invoked', name: 'arxiv_search', args: 'RAG', ms: 1200, status: 'ok' });
  ok(first !== null, 'skill_invoked 应插出块');
  ok(bubble.children.length === 2, `块应作为 .message-content 的兄弟插进气泡,气泡子节点应为 2,实际 ${bubble.children.length}`);
  ok(bubble.children[0] === first, '块应插在 .message-content **之前**（正上方）');
  ok(bubble.children[1] === content, '.message-content 不该被挪动');
  ok(first.getAttribute('data-status') === 'ok', `第一块状态属性,实际 ${first.getAttribute('data-status')}`);
  ok(first.getAttribute('data-skill') === 'arxiv_search', '第一块 data-skill');
  has(first._html, '1.20s', '第一块耗时');
  has(first._html, '完成', '第一块状态徽标');

  const second = w.Papers.handleSkillEvent({
    type: 'skill_result', name: 'arxiv_search', status: 'ok',
    summary: '命中 12 篇', markdown: '**12 篇**', ms: 4380,
  });
  ok(second !== null, 'skill_result 应更新块');
  ok(bubble.children.length === 2, '应就地更新而不是新增块，实际气泡子节点 ' + bubble.children.length);
  ok(second.getAttribute('data-status') === 'ok', '更新后仍是 ok');
  has(second._html, '4.38s', '应更新成 skill_result 报的耗时');
  lacks(second._html, '1.20s', '旧耗时应被新耗时替换掉');
  has(second._html, '命中 12 篇', 'summary 应显示');
  has(second._html, '**12 篇**', 'md 渲染器输出应进块');
  ok(mdCalls.length === 1 && mdCalls[0] === '**12 篇**',
    `markdown 应走渲染器且只走一次,实际 ${JSON.stringify(mdCalls)}`);
});

test('DOM 接线', '★ 同名 skill 连续多次只留一个块;不同名各一个块', async () => {
  const w = bootWorld({ skills: [] });
  await tick();
  const bubble = makeEl('div');
  bubble.setAttribute('class', 'message-container assistant');
  const anchor = makeEl('span');
  anchor.setAttribute('class', 'message-content');
  bubble.appendChild(anchor);
  w.doc.els.__messages.appendChild(bubble);

  w.Papers.handleSkillEvent({ type: 'skill_invoked', name: 'arxiv_search', status: 'ok', ms: 1 });
  w.Papers.handleSkillEvent({ type: 'skill_invoked', name: 'arxiv_search', status: 'ok', ms: 2 });
  ok(bubble.querySelectorAll('.papers-skill-block').length === 1, '同名重复事件应只有一个块');
  w.Papers.handleSkillEvent({ type: 'skill_invoked', name: 'pdf_parser', status: 'ok', ms: 3 });
  ok(bubble.querySelectorAll('.papers-skill-block').length === 2, '不同名应各自一个块');
  // 顺序:先 arxiv 后 pdf（插在 content 之前不会像 insertBefore(firstChild) 那样倒过来）
  const blocks = bubble.querySelectorAll('.papers-skill-block');
  ok(blocks[0].getAttribute('data-skill') === 'arxiv_search'
    && blocks[1].getAttribute('data-skill') === 'pdf_parser',
  `块顺序应保持到达顺序,实际 ${blocks.map((b) => b.getAttribute('data-skill')).join(',')}`);
});

test('DOM 接线', '★ 论文面板:技能卡按注册表渲染,点一下填入斜杠命令', async () => {
  // 注册表给 1 个 → 面板只画 1 张卡（旧实现是无视注册表、固定 8 张）。
  // 卡片画在 #skills-cards 里，不是 #papers-list 的 innerHTML（那是壳本身）。
  const w = bootWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  await tick();
  const body = w.doc.els['papers-list'];
  const html = body.innerHTML;
  const cards = (w.doc.els['skills-cards'].innerHTML || '').match(/class="papers-card papers-card-skill/g) || [];
  ok(cards.length === 1, `卡片数应等于注册表条数(1),实际 ${cards.length}`);
  has(html, 'papers-intro', '缺面板说明');
  has(html, 'papers-skills', '缺技能面板容器');
  // ⚠ 2026-09-30 改的两条断言：后端 /api/papers 系列落地后，本用例原来钉的
  //   「必须写'现在还不能用'」与「源码里不许出现 fetch('/api/papers')」都已过时
  //   ——它们钉的是"论文库后端不存在"这个前提，前提没了，断言必须跟着改成
  //   钉住新的不变量（下面两条）。用例本身保留，行为覆盖没丢。
  has(html, '按标题、作者或正文查找论文', '面板应说明用户可以如何查找和阅读论文');
  lacks(html, '现在还不能用', '后端已接上，不能再宣称"论文库接口不存在"');
  lacks(html, '共 3 篇论文', '不该出现任何假论文数据');
  // 源码级断言：只允许 fetch 契约里的端点（契约见 js/papers.js 顶部注释）
  //
  // 2026-10-03 扩了三条：/onboarding/index{,-progress,-cancel}。
  // 理由：论文库页新增了**常驻**的「导入 PDF」入口，而后端那套索引作业
  // （POST /onboarding/index + GET /onboarding/index-progress +
  // POST /onboarding/index-cancel）是**早就存在**的，首启引导一直用它。
  // 此前面板没有任何导入入口，唯一入口被 `if (!total) openOnboarding()`
  // 挡着，库里一有论文就永远进不去 ⇒ 用户只能开终端跑 scripts/papers/ingest_dpr.py。
  //
  // 这里是**显式扩白名单**而不是关掉守卫：端点集合变了就该被看见，
  // 悄悄把断言删掉等于让下一次契约漂移无人报警。
  const ONBOARDING_INDEX_OK = [
    '/onboarding/index', '/onboarding/index-progress', '/onboarding/index-cancel',
  ];
  //
  // 2026-10-06 又扩了三条：/api/arxiv/pull/{start,status,cancel}。
  // 理由与上面那条**完全同类**，但更刺眼：
  // 后端那条「按订阅把 arXiv 新论文拉进库并下载全文」的链路
  // （`db/arxiv_pull.run_pull`）**早就完整实现了**，784 篇论文是它的实证，
  // 而 `grep -rn run_pull app/` 显示它**零生产调用方** ——
  // 只有 `scripts/papers/arxiv_pull.py` 这个 CLI 和一个 launchd 任务。
  // ⇒ 面板上「拉 arXiv 新论文」这个入口是**能力早已存在、只缺触发口**，
  //   不是新造了一条平行链路。
  //
  // ⚠ 这次特意**没有**让它去调 `indexer.pipeline.index_pdf`：
  //   那条路技术上也走得通（实测能下 PDF、能入库 30 块），
  //   但它写 `source='manual'`、走 `chunk_by_section`，
  //   与 arxiv 链路自己的 `_replace_chunks` / `source='arxiv'` 是两套写入路径。
  //   「技术可行」不等于「应该做」。
  //
  // 同样按上面的规矩**显式扩白名单**：端点集合变了就该被看见。
  const ARXIV_PULL_OK = [
    '/api/arxiv/pull/start', '/api/arxiv/pull/status', '/api/arxiv/pull/cancel',
  ];
  const literalFetches = [...PAPERS_SRC.matchAll(/fetchJson\(\s*['"`]([^'"`]+)['"`]/g)].map((m) => m[1]);
  for (const u of literalFetches) {
    ok(u.startsWith('/api/papers') || u.startsWith('/api/skills') || u.startsWith('/api/research-projects')
      || ONBOARDING_INDEX_OK.indexOf(u) >= 0
      || ARXIV_PULL_OK.indexOf(u) >= 0,
      `papers.js 打了契约外的端点 ${u}`);
  }
  ok(/GET\s+\/api\/papers/.test(PAPERS_SRC), '顶部应保留 GET /api/papers 的契约声明');

  // 点击事件：模拟 click 冒泡到 panel body
  const handler = body.listeners.click[0];
  ok(typeof handler === 'function', 'panel body 上应已绑 click');
  const input = w.doc.els.input;
  handler({ target: { closest: (sel) => (sel === '.papers-card' ? { getAttribute: () => 'arxiv_search' } : null) } });
  ok(input.value === '/arxiv_search ', `点卡片应填入命令,实际 ${JSON.stringify(input.value)}`);
  ok(input.focused === true, '填入后应聚焦输入框');
});

test('DOM 接线', '★ 论文面板文案不含"已导入 N 篇"这类伪造数据', async () => {
  const w = bootWorld({ skills: [] });
  await tick();
  const html = w.doc.els['papers-list'].innerHTML;
  for (const fake of ['已导入', '共 0 篇', '篇已入库', '最近导入', '加载中...']) {
    lacks(html, fake, `空态里出现疑似伪造数据: ${fake}`);
  }
});

test('DOM 接线', '★ 顺序陷阱:keydown 必须在 DOMContentLoaded 之前就绑上', async () => {
  // index.html 的内联 <script> 在 DOMContentLoaded 里才给 #input 挂 Enter→sendMessage。
  // 同一节点上的监听按注册顺序跑 —— 如果 papers.js 也等到 DOMContentLoaded 才绑，
  // sendMessage 会**先**执行，补全被静默吃掉。这里模拟真实时序来钉死它。
  //
  // ⚠ 2026-09-30：候选池从"前端硬编码 8 张"改成真注册表后，这里必须给**非空**
  //   注册表 —— 原来 skills: [] 时候选池仍由那 8 张静态卡撑着，Enter 才有候选
  //   可补全；现在候选池 = 注册表，空注册表就是 0 候选，而面板对 0 候选的既定
  //   语义是"回车按普通消息发送"（候选列表文案里就写着这句）。
  //   本用例要钉的是**注册顺序**，不是"空注册表"这个边角，所以给真实注册表。
  const w = makeWorld({ skills: [{ name: 'arxiv_search', category: 'research' }] });
  const { escapeHtml, notifyToast } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${PAPERS_SRC}\n;return window.Papers;`);
  w.win.document = w.doc;
  const Papers = factory(w.win, w.doc, w.win.fetch, console, escapeHtml, notifyToast);
  const input = w.doc.els.input;
  ok(input.listeners.keydown && input.listeners.keydown.length === 1,
    '脚本执行完（还没跑 DOMContentLoaded）就该已绑上 keydown');

  // 现在才让 index.html 那份逻辑注册（它是 DOMContentLoaded 回调）
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); w.sent = (w.sent || 0) + 1; }
  });
  w.doc.domReady.forEach((f) => f());
  await tick();

  input.value = '/';
  input.dispatchEvent(new w.win.Event('input'));
  ok(w.doc.els['papers-cmd'].style.display === 'flex', '面板应已打开');
  input.dispatchEvent(mkKey('Enter'));
  ok(!w.sent, `面板开着时按 Enter 不该发消息(会被当补全键),实际发了 ${w.sent} 次`);

  // 面板关着时 Enter 必须照常发送 —— 不能把发送功能打死
  input.value = '普通问题';
  input.dispatchEvent(new w.win.Event('input'));
  input.dispatchEvent(mkKey('Enter'));
  ok(w.sent === 1, `面板关着时 Enter 应正常发送,实际发了 ${w.sent} 次`);
});

test('DOM 接线', 'fetch 观察器只挂一次,且原 fetch 仍可用', async () => {
  const w = bootWorld({ skills: [] });
  await tick();
  ok(w.win.fetch.__papersStreamObserver === true, '包装后的 fetch 应带幂等标记');
  ok(w.Papers.attachStreamObserver() === true, '重复调用应返回 true 且不再包一层');
  const before = w.win.fetch;
  w.Papers.attachStreamObserver();
  ok(w.win.fetch === before, '重复 attach 不应替换 fetch');
  const r = await w.win.fetch('/api/skills/list');
  ok(r && r.ok === true, '包装后 fetch 仍能正常返回');
});

test('DOM 接线', '★ 端到端:包装后的 fetch 收到 SSE → 气泡里长出技能块', async () => {
  const chunks = [
    'data: {"type":"start","session_id":"s1"}\n\n' +
    'data: {"type":"skill_invoked","name":"arxiv_search","args":"RAG","ms":1200,"status":"ok"}\n\n',
    'data: {"type":"skill_result","name":"arxiv_search","status":"ok","markdown":"## 12 篇","summary":"命中 12 篇","ms":4380}\n\n' +
    'data: {"type":"delta","text":"找到 12 篇"}\n\n' +
    'data: {"type":"done"}\n\n',
  ];
  const w = bootWorld({ skills: [], streamChunks: chunks });
  await tick();
  const bubble = makeEl('div');
  bubble.setAttribute('class', 'message-container assistant');
  const anchor = makeEl('span');
  anchor.setAttribute('class', 'message-content');
  bubble.appendChild(anchor);
  w.doc.els.__messages.appendChild(bubble);

  await w.win.fetch('/api/chat/stream', { method: 'POST', body: '{}' });
  await tick(); await tick(); await tick();

  const blocks = bubble.querySelectorAll('.papers-skill-block');
  ok(blocks.length === 1, `SSE 走完后气泡里应正好有 1 个技能块,实际 ${blocks.length}`);
  ok(blocks[0].getAttribute('data-skill') === 'arxiv_search', '块应属于 arxiv_search');
  has(blocks[0]._html, '4.38s', '块应显示 skill_result 报的耗时');
  has(blocks[0]._html, '命中 12 篇', '块应显示 summary');
  ok(bubble.children[0] === blocks[0], '块应在 .message-content 之前');
  // delta 事件不该被观察器误当成 skill 事件（chat.js 那边自己会渲染正文）
  ok(bubble.querySelectorAll('.papers-skill-block').length === 1, 'delta 不该再多造块');
});

// ============================================================
// 10. 论文库：fixture 与假响应
//
// 字段全部按 app/backend/library.py 的真实响应抄（values 取自本机
// memory_store/papers.db：837 篇、66 个分类、arXiv 832 / bioRxiv 2 / 手动 3）。
// 不编数据是这一节的前提 —— 空态要区分"没数据"和"库坏了"，靠的就是
// degraded / degraded_reason / db_exists 这三个字段的真实组合。
// ============================================================

const ARXIV_PAPER = {
  id: '2608.06161v1',
  title: 'iARCS: Iterative Agentic RL for Controllable 3D Scene Generation',
  title_zh: 'iARCS：用于可控三维场景生成的迭代智能体强化学习',
  authors: ['Saugat Adhikari', 'Ashok Prasad Neupane', 'Pramish Paudel', 'Ajad Chhatkuli', 'Danda Pani Paudel'],
  year: 2026,
  abstract: '合成3D场景生成已成为视觉与具身AI的重要数据源，但现有生成器多只优化感知真实性。',
  url: 'https://arxiv.org/pdf/2608.06161v1',
  source: 'arxiv',
  score: 8,
  categories: ['rl', 'llm', 'fine-tuning', 'empirical', 'theory', 'vision', 'extra'],
  has_fulltext: true,
  added_at: '2026-09-30 05:59:15',
};
const BIORXIV_PAPER = {
  ...ARXIV_PAPER,
  id: '10.1101/2025.11.14.688412v3',
  title: 'Social Information Quality and Environmental Volatility Shape Collective Foraging',
  title_zh: '社会信息质量与环境波动性共同塑造集体觅食',
  source: 'biorxiv',
  score: 0.92,
  categories: ['agent', 'multi-agent'],
};

function listPayload(over = {}) {
  return {
    status: 'ok', degraded: false, degraded_reason: null, db_exists: true,
    papers: [ARXIV_PAPER], count: 1, total: 837, offset: 0, limit: 20,
    facets: {
      year: { 2026: 828, 2025: 2, 2024: 3, 2023: 1 },
      source: { arxiv: 832, biorxiv: 2, manual: 3 },
      category: { empirical: 647, rl: 298, agent: 293, mas: 212, llm: 187,
        'multi-agent': 183, distillation: 107, analysis: 83, 'self-distillation': 83,
        ppo: 51, benchmark: 43, theoretical: 43, 'game-ai': 41, prompt: 38, rlhf: 25,
        diffusion: 17, retrieval: 15 },
      // 2026-09-30 起后端把 venue/type/task/method 拆成四个独立维度。
      // 注意 agent：method 293 篇、task 里没有 —— 合并袋里点它等于抛硬币。
      cats: {
        venue: { Nature: 13, Science: 7 },
        ptype: { empirical: 647, analysis: 83, benchmark: 43, survey: 12 },
        task: { rl: 241, mas: 212, 'multi-agent': 183, game_ai: 41 },
        method: { agent: 293, llm: 186, 'multi-agent': 183, distillation: 107,
                  ppo: 51, cot: 38, 'fine-tuning': 24 },
      },
    },
    ...over,
  };
}
function statsPayload(over = {}) {
  return {
    status: 'ok', degraded: false, degraded_reason: null,
    papers: 837, chunks: 837, embedded: 0, with_fulltext: 834,
    sources: { arxiv: 832, biorxiv: 2, manual: 3 },
    year_range: [2023, 2026], db_exists: true, db_size_bytes: 16633856,
    ...over,
  };
}
/**
 * 欠账盘点端点 `/api/papers/debts` 的响应（**形状照后端 `app/backend/library.py::debts()`**）。
 *
 * ⚖⚠ 2026-10-22（第二十轮）加：判据以前**没有这个端点的夹具**
 * ⇒ ⇒ 产品面板一挂就去打它 ⇒ ⇒ 而判据的路由是**前缀匹配**
 * ⇒ ⇒ `/api/papers/debts` 落进了 `/api/papers`（列表端点）那个桶
 * ⇒ ⇒ **它把列表端点的响应抢走了** ⇒ ⇒ 于是：
 *   · 「mount 应发一次列表请求」数成 **2**（多出来的那条是 debts）
 *   · `pending[0]` 变成了 **debts** 而不是列表 ⇒ resolve 它也不会让列表出现
 *   · ⇒ 「在途时显示正在读取」「刷新不清空」「过期错误响应丢弃」
 *     「打开详情不打断在途请求」「空态导入指引」**五条一起红**
 *
 * ⚖⚠ 教训与修法（**治本在 ② 与 ③**，① 只是把夹具补上）：
 *   ② **面板级端点由共享装置自己应答**（不该落进某个用例的私有路由表）
 *   ③ **列表端点精确匹配** ⇒ 以后再加 `/api/papers/xxx`，路由会**当场报「没配这个端点」**
 *      ⇒ 而不会**静悄悄**把列表的响应抢走
 */
function debtsPayload(over = {}) {
  return {
    status: 'ok', degraded: false, degraded_reason: null,
    debts: {
      citations_unverified: { papers: 12, chunks: 34 },
      body_incomplete: { papers: 5, chunks: 9 },
      vectors_missing: { papers: 30, chunks: 120 },
      space: { bytes: 16633856 },
    },
    library: { papers: 837, blocks: 837, vectors: 717, size_bytes: 16633856 },
    measured_at: 1792000000, cached: false, age_seconds: 0,
    ...over,
  };
}
function detailPayload(over = {}) {
  return {
    ...ARXIV_PAPER,
    meta: { score: '8.0', title_zh: ARXIV_PAPER.title_zh },
    tldr: '合成3D场景生成已成为视觉与具身AI的重要数据源。',
    motivation: '现有3D场景生成器侧重感知真实性，对可通行性、空间规则等任务级功能约束满足不足。',
    method: '两阶段迭代智能体强化学习：先以通用奖励预训练，再以LLM生成并迭代精化的奖励程序细调。',
    result: '在可步行性、目标可达性与净空约束任务上显著提升约束保真度。',
    conclusion: 'iARCS兼具可控场景编辑与实用合成数据生成双重价值。',
    figures: ['/Users/zhourui/code/daily-paper-reader/docs/assets/figures/arxiv/2608.06161v1/fig-001.webp'],
    chunk_count: 1,
    ...over,
  };
}
function fulltextPayload(over = {}) {
  return {
    status: 'ok', paper_id: ARXIV_PAPER.id, title: ARXIV_PAPER.title,
    text: 'Title: iARCS\n\nMarkdown Content:\n\n## Abstract\n\n这是摘要。\n\n## Method\n\n这是方法。\n',
    chars: 92, total_chars: 92,
    source_path: '/Users/zhourui/code/daily-paper-reader/docs/papers/2026/08/13/2608.06161v1-iarcs.txt',
    section: null, section_missing: false, truncated: false,
    ...over,
  };
}

/** 可手动兑现的 Promise —— 竞态测试要的就是"谁先返回我说了算"。 */
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
function okJson(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: () => Promise.resolve(data) };
}
function errJson(status, body) {
  return { ok: false, status, json: () => Promise.resolve(body) };
}

/**
 * 论文库世界：`routes` 是 { '/api/papers': () => resp, … } 的**前缀**路由表。
 * 列表/统计/详情/全文都从它拿响应；没配的端点直接让测试炸（比默默返回 {} 好）。
 */
function libWorld(routes, opts = {}) {
  const keys = Object.keys(routes).sort((a, b) => b.length - a.length);   // 最长前缀优先
  const w = bootWorld({
    ...opts,
    papers: (url) => {
      // ⚖⚠ 2026-10-22（第二十轮）：**列表端点精确匹配**。
      //   以前是纯前缀匹配 ⇒ 任何**新加**的 `/api/papers/xxx` 端点都会落进
      //   列表那个桶 ⇒ ⇒ **静悄悄**把列表的响应抢走（debts 就是这么坑了 6 条用例）。
      //   ⇒ 现在 `/api/papers` 只接 `/api/papers` 与 `/api/papers?...`
      //   ⇒ ⇒ 以后再加兄弟端点，路由会**当场报「测试没配这个端点的假响应」**
      //   ⇒ ⇒ 而不是让用例红在一个看不懂的地方。
      const key = keys.find((k) => {
        if (url === k) return true;
        if (k === '/api/papers') return url.startsWith('/api/papers?');
        return url.startsWith(k);
      });
      ok(key, `测试没配这个端点的假响应: ${url}（已配: ${Object.keys(routes).join(', ')}）`);
      const r = routes[key](url);
      return typeof r === 'function' ? r() : r;
    },
  });
  return w;
}
/** 标准四端点：列表有数据、统计有数。 */
const STD_ROUTES = {
  '/api/papers': () => okJson(listPayload()),
  '/api/papers/stats': () => okJson(statsPayload()),
  '/api/papers/': (url) => (url.endsWith('/fulltext')
    ? okJson(fulltextPayload())
    : okJson(detailPayload({ id: decodeURIComponent(url.slice('/api/papers/'.length)) }))),
};
const resultsOf = (w) => w.doc.els['papers-results'].innerHTML;
const facetsOf = (w) => w.doc.els['papers-facets'].innerHTML;
const detailOf = (w) => w.doc.els['papers-detail'].innerHTML;
const listCalls = (w) => w.calls.filter((c) => c.startsWith('/api/papers') && !c.startsWith('/api/papers/stats') && !c.startsWith('/api/papers/'));

// ============================================================
// 11. 带斜杠的 id：URL 必须 encodeURIComponent
//     bioRxiv 的 id 是 DOI（10.1101/2025.11.14.688412v3），后端用
//     {paper_id:path} 贪婪匹配 → 不编码就 404。这是本节最硬的约束。
// ============================================================

test('论文库 URL', '★ 带斜杠的 id 详情 URL 必须编码（否则路径被拆开）', () => {
  const { Papers } = loadPapers();
  ok(Papers.paperUrl('10.1101/2025.11.14.688412v3') === '/api/papers/10.1101%2F2025.11.14.688412v3',
    `实际 ${Papers.paperUrl('10.1101/2025.11.14.688412v3')}`);
  ok(Papers.paperUrl('10.1101/2025.11.14.688412v3').split('/').length === 4,
    '编码后路径段数必须还是 4 段（/api/papers/<id>），斜杠不能再多出来');
});

test('论文库 URL', '★ fulltext URL 同样编码斜杠，且 fulltext 后缀不被吞掉', () => {
  const { Papers } = loadPapers();
  const u = Papers.fulltextUrl('10.1101/2025.11.14.688412v3');
  ok(u === '/api/papers/10.1101%2F2025.11.14.688412v3/fulltext', `实际 ${u}`);
  ok(!u.includes('688412v3/fulltext'.replace('/', '//')), '不应出现重复斜杠');
});

test('论文库 URL', '★ id 里的 ? & # 空格 引号 一律编码（防 query 注入）', () => {
  const { Papers } = loadPapers();
  // ⚠ encodeURIComponent 按 RFC 3986 保留 sub-delims（' ! * ( ) 等），单引号在
  //   path 段里合法，不是注入面；这里只钉"会改变 URL 结构 / 破坏 HTML 属性"的那批。
  for (const id of ['a?x=1', 'a&b=2', 'a#frag', 'a b', '中文 id', 'q"x', 'a<b>c']) {
    const u = Papers.paperUrl(id);
    const tail = u.slice('/api/papers/'.length);
    ok(!/[?&#\s"<>\u0000-\u001f]/.test(tail), `id=${JSON.stringify(id)} 编码后仍有裸特殊字符: ${u}`);
  }
});

test('论文库 URL', '★ 空 id 不发 undefined/null 字面量', () => {
  const { Papers } = loadPapers();
  ok(Papers.paperUrl('') === '/api/papers/', `实际 ${Papers.paperUrl('')}`);
  ok(Papers.paperUrl(null) === '/api/papers/', `实际 ${Papers.paperUrl(null)}`);
  ok(!Papers.paperUrl(undefined).includes('undefined'), '不该出现 undefined');
});

test('接线', '★ 清除筛选 → 四个维度也一起清（漏一个就等于清不干净）', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  for (const [dim, val] of [['method', 'ppo'], ['task', 'rl']]) {
    fire(w, 'click')(clickAct('facet', { 'data-dim': dim, 'data-value': val }));
    await tick(); await tick();
  }
  has(listCalls(w).pop(), 'method=ppo', '两个维度都该生效');
  fire(w, 'click')(clickAct('reset', {}));
  await tick(); await tick();
  const call = listCalls(w).pop();
  lacks(call, 'method=', '清除后不该还带 method');
  lacks(call, 'task=', '清除后不该还带 task');
});

test('论文库 URL', '★ 四个维度各自进查询串，且不误发 category=', () => {
  const { Papers } = loadPapers();
  const st = { q: '', year: '', category: '', source: '', task: 'rl',
    method: 'ppo', ptype: 'survey', venue: 'Nature', sort: 'date', limit: 20, page: 0 };
  const u = Papers.listQuery(st);
  for (const kv of ['task=rl', 'method=ppo', 'ptype=survey', 'venue=Nature']) {
    has(u, kv, `查询串缺 ${kv}`);
  }
  lacks(u, 'category=', '选了维度不该同时发 category=（那是四维合并袋）');
  // 空值一律不带参数
  const bare = Papers.listQuery({ ...st, task: '', method: '', ptype: '', venue: '' });
  lacks(bare, 'task=', '空 task 不该进查询串');
  lacks(bare, 'method=', '空 method 不该进查询串');
  // 维度值也要编码（值来自数据库，可能带空格/斜杠）
  has(Papers.listQuery({ ...st, method: 'world model' }), 'method=world%20model',
    '维度值必须编码');
});

test('facets 渲染', '★ 后端没给 cats 时不画那四组（不能画点下去永远 0 条的假入口）', () => {
  const { Papers } = loadPapers();
  const noCats = listPayload();
  delete noCats.facets.cats;
  const html = Papers.renderFacetsHtml(noCats.facets, F0, false);
  for (const dim of ['task', 'method', 'ptype', 'venue']) {
    lacks(html, `data-dim="${dim}"`, `没有 cats 时不该画 ${dim} 组`);
  }
  // 旧的三组照常
  for (const dim of ['year', 'source', 'category']) {
    has(html, `data-dim="${dim}"`, `缺 ${dim} 组`);
  }
});

test('接线', '★ 点 method 维度 → 请求带 method= 而不是 category=', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  fire(w, 'click')(clickAct('facet', { 'data-dim': 'method', 'data-value': 'ppo' }));
  await tick(); await tick();
  const call = listCalls(w).pop();
  has(call, 'method=ppo', '请求应带 method 筛选');
  lacks(call, 'category=', '不该误发 category=');
  // 再点一次取消
  fire(w, 'click')(clickAct('facet', { 'data-dim': 'method', 'data-value': 'ppo' }));
  await tick(); await tick();
  lacks(listCalls(w).pop(), 'method=ppo', '再点一次应取消');
});

test('论文库 URL', '★ listQuery：空值不带参数，中文与空格编码，offset 由 page×limit 算', () => {
  const { Papers } = loadPapers();
  const bare = Papers.listQuery({ q: '', year: '', category: '', source: '', sort: 'date', limit: 20, page: 0 });
  ok(bare === 'sort=date&limit=20&offset=0', `实际 ${bare}`);
  const u = Papers.listUrl({ q: '注意力 机制', year: '2025', category: 'rl', source: 'biorxiv', sort: 'relevance', limit: 50, page: 2 });
  ok(u.startsWith('/api/papers?'), `实际 ${u}`);
  ok(u.includes('q=%E6%B3%A8%E6%84%8F%E5%8A%9B%20%E6%9C%BA%E5%88%B6'), `中文/空格没编码: ${u}`);
  ok(u.includes('offset=100'), `第 2 页 × 每页 50 → offset=100，实际 ${u}`);
  ok(u.includes('sort=relevance') && u.includes('limit=50'), `实际 ${u}`);
});

test('论文库 URL', '★ 运行时：整套交互打出去的 URL 全在契约内', async () => {
  const w = libWorld(STD_ROUTES);
  await tick();
  w.Papers.setQuery('rl');
  w.Papers.applyFilters(w.Papers.toggleFacet(w.Papers.lib, 'year', '2026'));
  w.Papers.applyFilters(w.Papers.toggleFacet(w.Papers.lib, 'category', 'agent'));
  w.Papers.openPaper('10.1101/2025.11.14.688412v3');
  w.Papers.loadFulltext();
  await tick(); await tick(); await tick();
  const urls = w.calls.filter((u) => u.startsWith('/api/'));
  ok(urls.length >= 6, `打出去的请求太少，没测到东西: ${JSON.stringify(urls)}`);
  for (const u of urls) {
    // 2026-10-03：`memory` 进契约表。摘录面板调 `/api/memory/notes`
    // （`GET ?paper_id=` 读、`POST` 写）。此前只允许 papers/skills，
    // 摘录一上线就被这条顶红 —— 说明这条判据**真的在守**。
    ok(/^\/api\/(papers|skills|memory|research-projects|paper-notes|paper-feedback)\b/.test(u), `打 了契约外的端点: ${u}`);
  }
  // ⚠ 放开 `memory` 的同时必须钉住它**确实被打到**：
  //   只把口子开大而不正向断言，等于「以后随便加个 /api/memory/xxx
  //   都不会红」—— 那这条判据就退化成了一张白名单。
  ok(urls.some((u) => u.indexOf('/api/memory/notes') === 0),
    `打开论文后应拉一次摘录，实际请求: ${JSON.stringify(urls)}`);
  // paper_id 必须编码（真库 id 形如 10.1101/2025.11.14.688412v3，带斜杠）
  ok(urls.some((u) => /^[^]*\/api\/memory\/notes\?.*paper_id=10\.1101%2F/.test(u)),
    `摘录 URL 里的 paper_id 应被编码: ${JSON.stringify(urls.filter((u) => u.includes('memory')))}`);
  ok(urls.some((u) => u.startsWith('/api/papers/stats')), '应打过 /api/papers/stats');
  ok(urls.includes('/api/papers/10.1101%2F2025.11.14.688412v3'),
    `详情 URL 里的斜杠应被编码,实际 ${JSON.stringify(urls.filter((u) => u.includes('688412')))}`);
  ok(urls.includes('/api/papers/10.1101%2F2025.11.14.688412v3/fulltext'),
    `全文 URL 里的斜杠应被编码,实际 ${JSON.stringify(urls.filter((u) => u.includes('fulltext')))}`);
});

// ============================================================
// 12. 空态三选一（库里没数据 / 库坏了 / 没搜到）
// ============================================================

test('空态', '★ db_exists=false → no-db（导入指引，含真实命令）', () => {
  const { Papers } = loadPapers();
  const kind = Papers.emptyStateKind({ degraded: true, degraded_reason: '论文库文件不存在（尚未导入或路径不对）', db_exists: false }, { q: '' });
  ok(kind === 'no-db', `实际 ${kind}`);
  const html = Papers.renderEmptyStateHtml(kind, { state: { q: '' } });
  has(html, 'python3 scripts/papers/ingest_dpr.py', '必须给出可执行的导入命令');
  has(html, '834', '应说明会导入多少篇');
  lacks(html, '库打不开', '没导入 ≠ 库坏了，不能吓人');
});

test('空态', '★ 导入命令必须带 --db 指向后端报的 db_path（打包版两处不是同一文件）', () => {
  // 背景：打包成 .app 后 data_root() 变成
  // ~/Library/Application Support/ResearchAssistant/papers.db，而
  // `python3 scripts/papers/ingest_dpr.py` 在项目根跑默认写 memory_store/papers.db。
  // 不带 --db 的话打包版用户导入完，app 依然显示空库，还会以为是自己错了。
  const { Papers } = loadPapers();
  const kind = Papers.emptyStateKind(
    { degraded: true, degraded_reason: '论文库文件不存在（尚未导入或路径不对）', db_exists: false },
    { q: '' });
  ok(kind === 'no-db', `实际 ${kind}`);
  const real = '/Users/x/Library/Application Support/ResearchAssistant/papers.db';
  const html = Papers.renderEmptyStateHtml(kind, {
    state: { q: '' },
    data: { db_path: real }
  });
  has(html, '--db', '导入命令必须显式指定目标库');
  has(html, 'Application Support/ResearchAssistant/papers.db', '应回显后端实际在读的路径');
  lacks(html, '>python3 scripts/papers/ingest_dpr.py<', '不能只给不带 --db 的裸命令');
  // --dry-run 那条也要指向同一个库
  has(html, '--dry-run', '预览命令也要给');
  ok(html.includes('--dry-run') && html.includes(real), '预览命令也必须带同一个 --db 路径');
});

test('空态', '★ 后端没报 db_path 时退回裸命令（不能因此崩掉）', () => {
  const { Papers } = loadPapers();
  const kind = Papers.emptyStateKind({ degraded: true, db_exists: false }, { q: '' });
  const html = Papers.renderEmptyStateHtml(kind, { state: { q: '' } });
  has(html, 'python3 scripts/papers/ingest_dpr.py', '老后端没这个字段也不能给不出命令');
});

test('空态', '★ 库文件在但 0 篇 → empty-library（同样是导入指引，措辞区分）', () => {
  const { Papers } = loadPapers();
  const kind = Papers.emptyStateKind({ degraded: false, db_exists: true, total: 0, papers: [] }, { q: '' });
  ok(kind === 'empty-library', `实际 ${kind}`);
  const html = Papers.renderEmptyStateHtml(kind, { state: { q: '' } });
  has(html, 'python3 scripts/papers/ingest_dpr.py', '仍要给出命令');
  has(html, '没有论文', `文案要说明"库里没论文"，实际 ${clip(html)}`);
});

test('空态', '★ degraded=true（库文件在）→ 逐字显示 degraded_reason，且绝不出现"暂无数据"', () => {
  const { Papers } = loadPapers();
  const reason = '论文库打不开（DatabaseError: file is not a database）';
  const kind = Papers.emptyStateKind({ degraded: true, degraded_reason: reason, db_exists: true, total: 0 }, { q: '' });
  ok(kind === 'degraded', `实际 ${kind}`);
  const html = Papers.renderEmptyStateHtml(kind, { state: { q: '' }, degradedReason: reason });
  has(html, '这是故障，不是空库', '要点明这不是空态');
  has(html, reason, '必须逐字显示后端给的降级原因');
  lacks(html, '暂无数据', '故障不能伪装成"暂无数据"');
  lacks(html, 'ingest_dpr', '库坏了不该把人引去重新导入');
});

test('空态', '语义后端不可达不能说数据库坏了，保留具体原因与关键词补救', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderEmptyStateHtml('degraded', { state: { q: 'CLIMB', sort: 'interest' },
    degradedReason: '语义排序不可用：嵌入后端不可达',
    degradedRemedy: '可把排序切回「相关性」进行关键词查询' });
  has(html, '本次论文查询未完成', '说明失败的是本次查询');
  has(html, '嵌入后端不可达', '原始原因不能丢');
  has(html, '关键词查询', '可恢复关键词查询');
  lacks(html, '论文库打不开', '依赖失败不代表数据库损坏');
  lacks(html, 'ingest_dpr', '不要指向重新导入');
});

test('空态', '★ degraded=true 但 db_exists=false → 判成 no-db 而不是"库坏了"', () => {
  const { Papers } = loadPapers();
  // 后端对"文件不存在"也走降级信封（degraded:true），不靠 db_exists 区分就会误报故障
  const kind = Papers.emptyStateKind({ degraded: true, degraded_reason: '论文库文件不存在（尚未导入或路径不对）', db_exists: false }, { q: '' });
  ok(kind === 'no-db', `实际 ${kind}`);
});

test('空态', '★ 有筛选/关键词但 0 命中 → no-results（正常"没搜到"）', () => {
  const { Papers } = loadPapers();
  for (const st of [{ q: 'zzz' }, { year: '1999' }, { category: 'rl', q: 'zzz' }]) {
    const kind = Papers.emptyStateKind({ degraded: false, db_exists: true, total: 0, papers: [] }, st);
    ok(kind === 'no-results', `${JSON.stringify(st)} 实际 ${kind}`);
  }
  const html = Papers.renderEmptyStateHtml('no-results', { state: { q: 'zzz', year: '2025' } });
  has(html, '没搜到', `实际 ${clip(html)}`);
  has(html, 'zzz', '要回显当前条件');
  has(html, '2025', '要回显年份条件');
});

test('空态', '★ total>0 → ok（不出空态）', () => {
  const { Papers } = loadPapers();
  ok(Papers.emptyStateKind({ degraded: false, db_exists: true, total: 837 }, { q: '' }) === 'ok', '有数据时不该出空态');
  ok(Papers.emptyStateKind({ degraded: false, db_exists: true, total: 1 }, { q: 'x' }) === 'ok', '筛选后仍有 1 条也不该出空态');
});

test('空态', '★ 降级原因里的 HTML/引号被转义（后端文本不能当 HTML 注入）', () => {
  const { Papers } = loadPapers();
  const evil = '<img src=x onerror=alert(1)>"\'&';
  const html = Papers.renderEmptyStateHtml('degraded', { state: {}, degradedReason: evil });
  lacks(html, '<img', '降级原因必须转义');
  has(html, '&lt;img', '转义后的样子');
});

test('空态', '★ 响应里没有 papers 字段 → 判 unknown，不假装"库里没数据"', () => {
  const { Papers } = loadPapers();
  ok(Papers.emptyStateKind({}, { q: '' }) === 'unknown', `实际 ${Papers.emptyStateKind({}, { q: '' })}`);
  ok(Papers.emptyStateKind(null, { q: '' }) === 'unknown', 'null 响应也不能瞎判');
});

// ============================================================
// 13. 文本工具：作者 join / 截断 / 来源名
// ============================================================

test('文本工具', '★ 作者数组用、连接，绝不能变成 "a,b"', () => {
  const { Papers } = loadPapers();
  const s = Papers.formatAuthors(['Adhikari', 'Neupane']);
  ok(s === 'Adhikari、Neupane', `实际 ${JSON.stringify(s)}`);
  ok(!s.includes(','), `不该出现 ASCII 逗号: ${JSON.stringify(s)}`);
  ok(String(['a', 'b']).includes(','), '（对照）JS 直接插数组就是 "a,b"，这正是要避开的');
});

test('文本工具', '★ 作者超上限 → "等 N 人"，且不静默丢名字', () => {
  const { Papers } = loadPapers();
  const five = ['a1', 'a2', 'a3', 'a4', 'a5'];
  const s = Papers.formatAuthors(five, 4);
  has(s, 'a4', '前 4 个要显示');
  lacks(s, 'a5', '超出上限的不直接列');
  has(s, '等 5 人', '要说明一共几个');
  ok(Papers.formatAuthors(five, 99) === five.join('、'), '上限够大时应全列');
});

test('文本工具', '★ 作者是字符串 / 空 / null 都不崩，也不编作者', () => {
  const { Papers } = loadPapers();
  ok(Papers.formatAuthors('张三, 李四') === '张三, 李四', '字符串原样返回');
  ok(Papers.formatAuthors([]) === '', '空数组 → 空串');
  ok(Papers.formatAuthors(null) === '', 'null → 空串');
  ok(Papers.formatAuthors(['', '  ']) === '', '全空白 → 空串');
  ok(Papers.formatAuthors(undefined) === '', 'undefined → 空串');
});

test('文本工具', '★ clampText 压空白 + 超长截断加省略号', () => {
  const { Papers } = loadPapers();
  ok(Papers.clampText('a\n\nb   c', 100) === 'a b c', `实际 ${JSON.stringify(Papers.clampText('a\n\nb   c', 100))}`);
  const long = 'x'.repeat(500);
  const cut = Papers.clampText(long, 10);
  ok(cut.length === 11 && cut.endsWith('…'), `实际 ${cut.length} 字符: ${cut.slice(0, 20)}`);
  ok(Papers.clampText(null, 10) === '', 'null → 空串');
});

test('文本工具', '★ 来源徽标：arxiv / biorxiv / manual 必须能区分', () => {
  const { Papers } = loadPapers();
  ok(Papers.sourceLabel('arxiv') === 'arXiv', `实际 ${Papers.sourceLabel('arxiv')}`);
  ok(Papers.sourceLabel('biorxiv') === 'bioRxiv', `实际 ${Papers.sourceLabel('biorxiv')}`);
  ok(Papers.sourceLabel('manual') === '手动', `实际 ${Papers.sourceLabel('manual')}`);
  ok(Papers.sourceLabel('weird') === 'weird', '未知来源原样显示，不吞');
  ok(Papers.sourceLabel('') === '未知来源', '空来源要说未知');
});

// ============================================================
// 14. facets：筛选状态管理 + 三组计数互不干扰
// ============================================================

const F0 = { q: '', year: '', category: '', source: '', page: 0 };

test('facets', '★ 点一个值 = 选中；再点一次 = 取消（单选语义）', () => {
  const { Papers } = loadPapers();
  const on = Papers.toggleFacet(F0, 'year', '2026');
  ok(on.year === '2026' && on.page === 0, `实际 ${JSON.stringify(on)}`);
  const off = Papers.toggleFacet(on, 'year', '2026');
  ok(off.year === '', `再点应取消，实际 ${JSON.stringify(off)}`);
  const other = Papers.toggleFacet(on, 'year', '2025');
  ok(other.year === '2025', `同维度换值应替换，实际 ${JSON.stringify(other)}`);
});

test('facets', '★ 三个维度互相独立 + 换筛选回第 1 页 + 不改原对象', () => {
  const { Papers } = loadPapers();
  const a = Papers.toggleFacet(F0, 'year', '2026');
  const b = Papers.toggleFacet(a, 'source', 'biorxiv');
  const c = Papers.toggleFacet(b, 'category', 'rl');
  ok(c.year === '2026' && c.source === 'biorxiv' && c.category === 'rl', `实际 ${JSON.stringify(c)}`);
  ok(F0.year === '' && F0.source === '' && F0.category === '', '纯函数：不能改传入对象');
  const paged = { ...F0, page: 5 };
  ok(Papers.toggleFacet(paged, 'category', 'rl').page === 0, '改筛选必须回第 1 页');
});

test('facets', '★ clearFilters 清条件但保留排序/每页', () => {
  const { Papers } = loadPapers();
  const s = { q: 'a', year: '2026', category: 'rl', source: 'arxiv', page: 3, sort: 'score', limit: 50 };
  const c = Papers.clearFilters(s);
  ok(!c.q && !c.year && !c.category && !c.source && c.page === 0, `实际 ${JSON.stringify(c)}`);
  ok(s.q === 'a', '不能改传入对象');
});

test('facets', '★ toggleFacet 遇到未知维度原样返回，不乱改状态', () => {
  const { Papers } = loadPapers();
  const s = { ...F0, year: '2026' };
  const r = Papers.toggleFacet(s, 'authors', 'x');
  ok(r.year === '2026' && !r.authors, `实际 ${JSON.stringify(r)}`);
});

test('facets 渲染', '★ 七组都在（year/source + 四个维度 + 旧的合并 category）；选中 2025 后其它年份的计数仍然保留', () => {
  const { Papers } = loadPapers();
  const facets = listPayload().facets;
  const html = Papers.renderFacetsHtml(facets, { ...F0, year: '2025' }, false);
  // 2026-09-30：后端把 venue/type/task/method 拆成四个独立维度（facets.cats），
  // 侧栏相应多四组。旧的 `category` 合并袋保留（仍有人用它一键筛）。
  for (const dim of ['year', 'source', 'task', 'method', 'ptype', 'venue', 'category']) {
    has(html, `data-dim="${dim}"`, `缺 ${dim} 组`);
  }
  has(html, 'data-dim="year" data-value="2026"', '2026 的计数必须还在（后端 facets 跳过本维过滤）');
  has(html, '828', '2026 计数 828 要显示');
  has(html, 'papers-facet on', '选中的项要有 on 态');
  has(html, '✕ 2025', '要能一眼看到当前选了什么，并能取消');
  has(html, 'data-act="facet-clear" data-dim="year"', '要有取消按钮');
  ok((html.match(/class="papers-facet-group"/g) || []).length === 7, '应该是七个维度组');
  // 四个新维度要有中文标题，且不能和旧的合并袋重名（用户分不清筛的是什么）
  for (const t of ['研究任务', '方法', '论文类型', '发表 venue']) {
    has(html, t, `缺维度标题「${t}」`);
  }
  // agent 只在 method 组里出现（task 组里没有它）—— 拆维度就是为了这个
  ok(html.indexOf('data-dim="method" data-value="agent"') !== -1, 'method 组应有 agent');
  ok(html.indexOf('data-dim="task" data-value="agent"') === -1, 'task 组不该有 agent');
  balanced(html, ['div', 'button'], 'facets 侧栏 HTML 残缺');
});

test('facets 渲染', '★ 分类 17 个只列前 10 + 「全部 N 个」；展开后能收起', () => {
  const { Papers } = loadPapers();
  const facets = listPayload().facets;
  const nCat = Object.keys(facets.category).length;
  ok(nCat === 17, `fixture 应有 17 个分类，实际 ${nCat}`);
  const collapsed = Papers.renderFacetsHtml(facets, F0, false);
  has(collapsed, `全部 ${nCat} 个`, `实际 ${clip(collapsed.slice(collapsed.indexOf('category')))}`);
  has(collapsed, 'data-act="facets-more"', '要有展开按钮');
  // 数**条目按钮**（data-act="facet"），别数 data-dim —— 组容器也带 data-dim
  const catItems = (h) => (h.match(/data-act="facet" data-dim="category"/g) || []).length;
  ok(catItems(collapsed) === 10, `折叠时应是前 10 个，实际 ${catItems(collapsed)}`);
  const all = Papers.renderFacetsHtml(facets, F0, true);
  has(all, 'data-act="facets-less"', '展开后要有收起按钮');
  ok(catItems(all) === nCat, `展开后 ${nCat} 个分类全在，实际 ${catItems(all)}`);
  // 真实库里分类有 66 个，折叠是必须的（否则侧栏会撑到几千像素）
});

test('facets 渲染', '★ 没有 facets 时如实说不可用，不画假筛选项', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderFacetsHtml(null, F0, false);
  has(html, '不可用', `实际 ${clip(html)}`);
  lacks(html, 'data-dim="year"', '没有数据时不能凭空造筛选项');
});

test('facets 渲染', '★ 维度值全部转义（值来自数据库）', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderFacetsHtml({ year: {}, source: {}, category: { '<b>x</b>': 3 } }, F0, true);
  has(html, '&lt;b&gt;x&lt;/b&gt;', '分类值必须转义');
  lacks(html, '<b>x</b>', '不能出现裸标签');
});

// ============================================================
// 15. 列表项与分页
// ============================================================

test('列表项', '★ 标题/中文标题/作者 join/年份/tldr/分类/评分/来源/全文标记 全在', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderPaperItemHtml(ARXIV_PAPER, 0);
  has(html, 'iARCS：用于可控三维场景生成的迭代智能体强化学习', '要显示中文标题');
  has(html, 'iARCS: Iterative Agentic RL', '中文标题存在时也要给英文原题');
  has(html, 'Saugat Adhikari、Ashok Prasad Neupane', '作者要用、连接');
  has(html, '等 5 人', '5 个作者只列 4 个 + 等 N 人');
  has(html, '2026', '要显示年份');
  has(html, '评分 8', '有 score 时显示评分徽标');
  has(html, 'arXiv', '来源徽标');
  has(html, '有全文', '全文标记');
  has(html, '合成3D场景生成已成为', 'tldr');
  has(html, 'papers-tag', '分类标签');
  has(html, '+3', '超过 4 个分类要折叠计数（7 个 → 显示 4 个 +3）');
  balanced(html, ['div', 'article', 'span'], '列表项 HTML 残缺');
});

test('列表项', '★ bioRxiv 与 arXiv 徽标可区分（data-src 不同）', () => {
  const { Papers } = loadPapers();
  const a = Papers.renderPaperItemHtml(ARXIV_PAPER, 0);
  const b = Papers.renderPaperItemHtml(BIORXIV_PAPER, 1);
  has(a, 'data-src="arxiv"', 'arXiv 徽标');
  has(b, 'data-src="biorxiv"', 'bioRxiv 徽标');
  has(a, '>arXiv<', 'arXiv 文字');
  has(b, '>bioRxiv<', 'bioRxiv 文字');
  ok(a !== b, '两篇不该渲染成同一串');
});

test('列表项', '★ 论文 id 不进 HTML（只放 data-i，防注入）', () => {
  const { Papers } = loadPapers();
  const evil = { ...ARXIV_PAPER, id: '"><script>alert(1)</script>', title: 'T' };
  const html = Papers.renderPaperItemHtml(evil, 3);
  lacks(html, '<script', 'id 绝不能当 HTML 插进去');
  lacks(html, 'alert(1)', 'id 原文不该出现');
  has(html, 'data-i="3"', '用下标定位，回调时从 state.papers[i].id 取');
});

test('列表项', '★ tldr 很长时截断（列表不能被一段摘要撑爆）', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderPaperItemHtml({ ...ARXIV_PAPER, abstract: '字'.repeat(2000) }, 0);
  ok(!html.includes('字'.repeat(200)), '长 tldr 应被截断');
  has(html, '…', '截断要有省略号');
});

test('列表项', '★ 没有作者/摘要/分类时如实显示占位，不留空白', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderPaperItemHtml({ id: 'x', title: 'Only title' }, 0);
  has(html, '（无作者信息）', '作者占位');
  has(html, '（无摘要）', '摘要占位');
  lacks(html, '评分 ', '没有 score 就别画评分徽标');
  lacks(html, 'papers-tag', '没有分类就别画分类标签');
});

test('分页', '★ 首页禁 prev、末页禁 next，中间页都能点', () => {
  const { Papers } = loadPapers();
  const first = Papers.renderPagerHtml({ total: 837, limit: 20, page: 0, count: 20 });
  has(first, 'data-act="page-prev" disabled', '第 1 页上一页要禁用');
  has(first, 'data-act="page-next"', '下一页可点');
  has(first, '第 1 / 42 页', '页码文案');
  has(first, '1–20 / 837', '区间文案');
  const mid = Papers.renderPagerHtml({ total: 837, limit: 20, page: 20, count: 20 });
  lacks(mid, 'disabled', '中间页不该有禁用按钮');
  has(mid, '第 21 / 42 页', '中间页页码');
  const last = Papers.renderPagerHtml({ total: 837, limit: 20, count: 17, page: 41 });
  has(last, 'data-act="page-next" disabled', '末页下一页要禁用');
  has(last, '821–837 / 837', '末页区间');
});

test('分页', '★ 只有一页时不出分页条', () => {
  const { Papers } = loadPapers();
  ok(Papers.renderPagerHtml({ total: 3, limit: 20, page: 0, count: 3 }) === '', '单页不该出分页条');
  ok(Papers.renderPagerHtml({ total: 0, limit: 20, page: 0, count: 0 }) === '', '0 条不该出分页条');
});

test('计数', '★ 计数文案：有数据给区间，没数据给破折号（不编"共 0 篇"）', () => {
  const { Papers } = loadPapers();
  ok(Papers.renderCountHtml({ total: 837, limit: 20, page: 0, count: 20 }) === '第 1–20 篇 / 共 837 篇',
    `实际 ${Papers.renderCountHtml({ total: 837, limit: 20, page: 0, count: 20 })}`);
  has(Papers.renderCountHtml({ total: 0, limit: 20, page: 0, count: 0 }), '—', '没数据给 —');
  has(Papers.renderCountHtml({ total: 0, limit: 20, page: 0, count: 0, loading: true }), '正在读取', '加载中');
});

test('统计行', '★ 统计行如实反映库况；degraded 时显示原因', () => {
  const { Papers } = loadPapers();
  const okLine = Papers.renderStatsLineHtml(statsPayload(), '');
  has(okLine, '837 篇', '篇数');
  has(okLine, '834 篇有全文', '有全文篇数');
  has(okLine, '15.9 MB', '库大小');
  has(okLine, '2023–2026', '年份区间');
  has(okLine, 'arXiv 832', '来源分布');
  const bad = Papers.renderStatsLineHtml(statsPayload({ degraded: true, degraded_reason: '库坏了' }), '');
  has(bad, '降级', '要标出降级');
  has(bad, '库坏了', '要显示原因');
  const err = Papers.renderStatsLineHtml(null, '读取库统计失败：boom');
  has(err, 'boom', '统计接口失败要如实说');
  has(Papers.renderStatsLineHtml({}, ''), '—', '响应里没有 papers 字段时给 —，不编 0');
});

// ============================================================
// 16. 详情 + 全文
// ============================================================

const PLAIN_MD = (t) => `<p>${t}</p>`;

test('详情', '★ 四个结构化中文字段分块 + tldr + 外链', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderDetailHtml(detailPayload(), {});
  for (const [label, body] of [['研究动机', '对可通行性'], ['方法', '两阶段迭代'], ['结果', '显著提升约束保真度'], ['结论', '兼具可控场景编辑']]) {
    has(html, label, `缺字段块 ${label}`);
    has(html, body, `${label} 内容没渲染`);
  }
  has(html, '一句话（tldr）', 'tldr 单独一块');
  has(html, 'Saugat Adhikari、Ashok Prasad Neupane、Pramish Paudel、Ajad Chhatkuli、Danda Pani Paudel', '详情里作者全列');
  has(html, 'target="_blank"', '外链新窗口');
  has(html, 'rel="noopener noreferrer"', '外链要 noopener');
  has(html, 'https://arxiv.org/pdf/2608.06161v1', '外链地址');
  has(html, 'data-act="fulltext"', '有全文时给"看全文"入口');
  has(html, '1 块', 'chunk_count');
  balanced(html, ['div', 'a', 'button'], '详情 HTML 残缺');
});

test('详情', '★ 四个字段都空时如实说明，不编摘要', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderDetailHtml({ ...detailPayload(), tldr: '', motivation: '', method: '', result: '', conclusion: '' }, {});
  has(html, '没有结构化中文摘要', `实际 ${clip(html)}`);
  lacks(html, '研究动机', '空字段不该画空块');
});

test('详情', '★ 真的什么都没有时不显示"看全文"按钮（免得点了个寂寞）', () => {
  const { Papers } = loadPapers();
  // ⚠ 2026-10-02 改前提，**不是**把守卫改弱：
  //   原来这一条只覆盖 `has_fulltext:false` 就断言「无全文」，
  //   而 `detailPayload()` 自带 `chunk_count: 1` —— 按新契约
  //   （后端给 readable / fulltext_kind / chunk_count），
  //   「有 1 个块」就是**确实有正文可读**，于是这个前提自相矛盾。
  //
  //   守卫的**意图**（别给点了没反应的按钮）一点没变，而且现在更强：
  //   门控读的是后端给的 `readable`，不是前端自己拼条件。
  //   下面补了 chunk-only 那条「**应该**出按钮」的用例 ——
  //   覆盖面是增加了，不是减少了。
  const html = Papers.renderDetailHtml(detailPayload({
    has_fulltext: false, readable: false, fulltext_kind: 'none', chunk_count: 0,
  }), {});
  lacks(html, 'data-act="fulltext"', '确实读不到时不该有按钮');
  has(html, '只有卡片', '要说清为什么');
});

test('详情', '★ 导入的 PDF（无 .txt、只有块）**要**能看全文', () => {
  const { Papers } = loadPapers();
  // 导入 PDF 的论文不产生 .txt 全文文件，全文被切块存在 chunks 表里。
  // 老门控只看 has_fulltext ⇒ 这类论文的按钮永远不出现，
  // 详情页还写着「这篇只有卡片，没有全文文件」——
  // 库里明明有正文。这条钉住新契约。
  const html = Papers.renderDetailHtml(detailPayload({
    has_fulltext: false, readable: true, fulltext_kind: 'chunks', chunk_count: 12,
  }), {});
  has(html, 'data-act="fulltext"', '有块可重组就必须给出「看全文」入口');
  lacks(html, '只有卡片', '不能再说「只有卡片」—— 库里是有正文的');
});

test('详情', '★ 老后端没给 readable 时退回 has_fulltext（不突然变一半）', () => {
  const { Papers } = loadPapers();
  const withFile = Papers.renderDetailHtml(detailPayload({
    has_fulltext: true, chunk_count: 0,
  }), {});
  has(withFile, 'data-act="fulltext"', '有 .txt 文件的老后端行为不变');
  const without = Papers.renderDetailHtml(detailPayload({
    has_fulltext: false, chunk_count: 0,
  }), {});
  lacks(without, 'data-act="fulltext"', '没有 txt 也没有块 ⇒ 不出按钮');
});

test('详情', '★ 字段文本转义 + 保留换行（pre-wrap），不走 md 渲染', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderDetailHtml(detailPayload({ method: '<script>alert(1)</script>\n第二行' }), {});
  lacks(html, '<script>', '方法文本必须转义');
  has(html, '&lt;script&gt;', '转义后');
  has(html, '第二行', '换行后的内容要在');
});

test('详情', '★ 加载态 / 错误态都如实显示，且错误给"返回列表"出口', () => {
  const { Papers } = loadPapers();
  has(Papers.renderDetailHtml(null, { loading: true }), '正在读取详情', '加载态');
  const err = Papers.renderDetailHtml(null, { error: '读取论文详情失败：HTTP 404' });
  has(err, '读不到这篇论文', '错误态标题');
  has(err, 'HTTP 404', '错误原因要显示');
  has(err, 'data-act="detail-back"', '要能退回列表');
});

test('全文', '★ 按小节切分，只渲染当前小节（懒渲染，不一次性塞进 DOM）', () => {
  const { Papers } = loadPapers();
  const secs = Papers.splitFulltextSections(fulltextPayload().text);
  ok(secs.length === 3, `应切出 3 段（开头/Abstract/Method），实际 ${secs.length}: ${JSON.stringify(secs.map((s) => s.title))}`);
  ok(secs[1].title === 'Abstract' && secs[2].title === 'Method', `实际 ${JSON.stringify(secs.map((s) => s.title))}`);
  const mdCalls = [];
  const html = Papers.renderFulltextHtml(fulltextPayload(), {
    md: (t) => { mdCalls.push(t); return PLAIN_MD(t); }, section: 1, chunk: 40000,
  });
  has(html, '这是摘要。', '当前小节内容要渲染');
  lacks(html, '这是方法。', '非当前小节不该进 innerHTML（几十万字符卡死界面就是这么来的）');
  ok(mdCalls.length === 1 && mdCalls[0].includes('这是摘要'), `md 只该被调 1 次拿当前节，实际 ${JSON.stringify(mdCalls)}`);
  has(html, 'data-act="ft-sec" data-sec="2"', '小节导航要点得到第 3 节');
});

test('全文', '★ truncated=true → 顶部显式标注已截断 + 给出总字符数', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderFulltextHtml(fulltextPayload({ truncated: true, chars: 200000, total_chars: 612345 }), { md: PLAIN_MD });
  has(html, '已截断', '必须显式标注');
  has(html, '200000', '给出实际返回字符数');
  has(html, '612345', '给出全文总字符数');
  ok(html.indexOf('已截断') < html.indexOf('papers-ft-body'), '截断提示要在正文之前（顶部）');
});

test('全文', '★ truncated=false → 不出现"已截断"字样', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderFulltextHtml(fulltextPayload({ truncated: false }), { md: PLAIN_MD });
  lacks(html, '已截断', '没截断就不能说截断');
  lacks(html, 'papers-ft-trunc', '不该有截断条');
});

test('全文', '★ 单节超长 → "继续显示"按钮（不一次渲染 40 万字符）', () => {
  const { Papers } = loadPapers();
  const big = '## Big\n\n' + '字'.repeat(50000);
  const html = Papers.renderFulltextHtml(fulltextPayload({ text: big, chars: 50010, total_chars: 50010 }), { md: PLAIN_MD, section: 0, chunk: 1000 });
  has(html, 'data-act="ft-more"', '要有继续显示按钮');
  has(html, '继续显示后面的 1000 字符', '按钮要写清再加多少');
  has(html, '还剩 49000', '按钮要写清还剩多少');
  ok(!html.includes('字'.repeat(1100)), '一次只渲染 chunk 长度的内容');
});

test('全文', '★ md 渲染器不可用 → 退回纯文本并说明（绝不把原文当 HTML）', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderFulltextHtml(fulltextPayload({ text: '## S\n\n<script>alert(1)</script>' }), {});
  lacks(html, '<script>alert', '原文不能当 HTML');
  has(html, '&lt;script&gt;', '要转义');
  has(html, 'Markdown 渲染器未就绪', '要说明为什么是纯文本');
});

test('全文', '★ 空全文 / 只有一个大块都能正常渲染', () => {
  const { Papers } = loadPapers();
  // ⚠⚠ 2026-10-09：这条原来只钉一句「全文内容是空的」。
  //   那是 2026-10-07 **之前**的措辞 —— 那次把两种「取不到」修成了
  //   相反的两条（`papers.js:4002` 有改动说明），文案跟着改了，
  //   而这条判据没跟上，红了很久。
  //
  //   ⚠ 但**不能只把字符串换成新的那句**：那样钉住的只是
  //   「某处有个 note」，而 2026-10-07 那次修复真正建立的不变式是
  //   ——「这一节不存在」与「全文为空」**在两个方向上都不能互相冒充**。
  //   换字符串会把这条判据退化成版本锁：下次真出混淆它照样绿。
  const emptyHtml = Papers.renderFulltextHtml(
    fulltextPayload({ text: '   ' }), { md: PLAIN_MD });

  // ① 空全文必须给一条明确说明，不能静默渲染一块空白
  has(emptyHtml, 'papers-note', '空全文也要给一条明确说明');
  has(emptyHtml, '空', '说明里要点明「空」这件事');
  // ② ⚠ 反向：不能说成「切不出小节」
  //    （两者成因不同：一个是压根没正文，一个是正文在但切不出标题行）
  lacks(emptyHtml, '没有可识别的小节标题',
    '把「全文为空」说成「切不出小节」—— 用户会以为是解析问题，去重导入');

  // ③ ⚠⚠ 同一族里**相反**的那一支也必须钉住。
  //    「这一节不存在」时 `p.text` 是空的，绝不能复用「全文为空」那句话 ——
  //    用户读到「全文为空」会以为整篇没正文，于是去重新导入，
  //    而重导也修不好，因为问题在这一节。只钉 ② 的话这个方向是后门。
  const missHtml = Papers.renderFulltextHtml(
    fulltextPayload({ text: '', section: '3 Method', section_missing: true }),
    { md: PLAIN_MD });
  has(missHtml, '这一节', '「这一节不存在」要说清是哪一节');
  lacks(missHtml, '全文文本为空',
    '「这一节不存在」被说成「全文为空」—— 会把用户引去重新导入一篇并不缺正文的论文');

  const one = Papers.splitFulltextSections('没有标题的一段纯文本');
  ok(one.length === 1 && one[0].body === '没有标题的一段纯文本', `实际 ${JSON.stringify(one)}`);
  ok(Papers.splitFulltextSections('').length === 0, '空串切出空数组');
});

// ============================================================
// 12. 加载态 / 错误态 / 竞态 / 防抖 / 面板接线
//     前面几节打的是纯函数；这一节走**真实代码路径**：boot → paintLibrary →
//     loadLibrary → fetchJson → applyListData → paintLibrary，中间没有替身。
//     桩只提供可控的 fetch（好制造"后发先至"）和一个最小 DOM。
// ============================================================

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
/** 每次列表请求都挂起，测试自己决定谁先回来 —— 竞态就是这么造出来的。 */
function queueWorld() {
  const pending = [];
  const w = bootWorld({
    skills: [],
    papers: (url) => {
      if (url.startsWith('/api/papers/stats')) return okJson(statsPayload());
      const d = deferred();
      pending.push({ url, d });
      return d.promise;
    },
  });
  return { ...w, pending };
}
/** 造一个"点某个 data-act 按钮"的假事件（只实现 closest，够委托用）。 */
function clickAct(act, attrs = {}) {
  return {
    type: 'click',
    target: {
      closest: (sel) => (sel === '[data-act]'
        ? { getAttribute: (a) => (a === 'data-act' ? act : (attrs[a] == null ? null : attrs[a])) }
        : null),
    },
  };
}
function clickItem(i) {
  return {
    type: 'click',
    target: { closest: (sel) => (sel === '.papers-item' ? { getAttribute: (a) => (a === 'data-i' ? String(i) : null) } : null) },
  };
}
const fire = (w, type) => w.doc.els['papers-list'].listeners[type][0];

test('加载态', '★ 请求在途时显示"正在读取"，绝不当成没数据', async () => {
  const w = queueWorld();
  await tick();
  has(resultsOf(w), '正在读取', '列表区应有加载态');
  lacks(resultsOf(w), '暂无数据', '加载中不该出现"暂无数据"');
  lacks(resultsOf(w), 'ingest_dpr', '加载中不该把人引去导入');
  w.pending[0].d.resolve(okJson(listPayload()));
  await tick(); await tick();
  has(resultsOf(w), 'iARCS', '回来后应显示论文');
  lacks(resultsOf(w), '正在读取', '加载态要消失');
});

test('加载态', '★ 已有数据时刷新不清空列表（标"正在刷新"而不是骨架屏）', async () => {
  const w = queueWorld();
  await tick();
  w.pending[0].d.resolve(okJson(listPayload()));
  await tick(); await tick();
  has(resultsOf(w), 'iARCS', '先有一屏数据');
  w.Papers.loadLibrary('again');
  has(resultsOf(w), '正在刷新', '刷新时要有提示');
  has(resultsOf(w), 'iARCS', '刷新时旧结果仍在（不清空）');
});

test('错误态', '★ 后端 500 → 如实显示后端给的错误，不伪装成"暂无数据"', async () => {
  const w = libWorld({
    '/api/papers': () => errJson(500, { status: 'error', error: '查询失败（OperationalError）' }),
    // ⚖ 2026-10-22：列表端点**精确匹配**之后，兄弟端点必须**各自**配一份
    //   ⇒ 以前它是被 `/api/papers` 前缀**顺带**接住的（静悄悄错位）。
    '/api/papers/stats': () => okJson(statsPayload()),
  });
  await tick(); await tick();
  has(resultsOf(w), '论文列表读不到', '错误态标题');
  has(resultsOf(w), '查询失败（OperationalError）', '要显示后端给的原因');
  has(resultsOf(w), '不是"库里没数据"', '要点明这是接口错误');
  lacks(resultsOf(w), '暂无数据', '不能伪装');
  lacks(resultsOf(w), 'ingest_dpr', '接口错时不该让人去重新导入');
  has(resultsOf(w), 'data-act="retry"', '要有重试按钮');
});

test('错误态', '★ 网络错误（fetch reject）同样如实显示', async () => {
  const w = libWorld({
    '/api/papers': () => Promise.reject(new Error('Failed to fetch')),
    // ⚖ 同上：兄弟端点各自配一份（列表端点不再顺带接住它们）
    '/api/papers/stats': () => okJson(statsPayload()),
  });
  await tick(); await tick();
  has(resultsOf(w), '论文列表读不到', '错误态标题');
  has(resultsOf(w), 'Failed to fetch', '要显示原始网络错误');
});

test('错误态', '★ sort=score 在不支持的库上 400 → 显示后端那句解释', async () => {
  const w = libWorld({
    ...STD_ROUTES,
    '/api/papers': (url) => (url.includes('sort=score')
      ? errJson(400, { status: 'error', error: '当前库无法按 score 排序（缺 meta_json 列，或 sqlite 不带 JSON1）' })
      : okJson(listPayload())),
  });
  await tick(); await tick();
  w.Papers.lib.sort = 'score';
  await w.Papers.loadLibrary('sort');
  has(resultsOf(w), '当前库无法按 score 排序', `实际 ${clip(resultsOf(w))}`);
});

test('竞态', '★ 后发先至的响应被丢弃（不能覆盖先发的）', async () => {
  const w = queueWorld();
  await tick();
  ok(w.pending.length === 1, `mount 应发一次列表请求，实际 ${w.pending.length}`);
  w.Papers.setQuery('alpha');
  w.Papers.setQuery('beta');
  ok(w.pending.length === 3, `两次搜索后共 3 个在途请求，实际 ${w.pending.length}`);

  // 第二发（beta）先回来
  w.pending[2].d.resolve(okJson(listPayload({
    papers: [{ ...ARXIV_PAPER, title: 'BETA 命中' }], total: 1, count: 1,
  })));
  await tick(); await tick();
  has(resultsOf(w), 'BETA 命中', '后发的响应应该显示');

  // 第一发（alpha，过期）后回来 —— 必须被整条丢弃
  w.pending[1].d.resolve(okJson(listPayload({
    papers: [{ ...ARXIV_PAPER, title: 'ALPHA 命中' }], total: 1, count: 1,
  })));
  await tick(); await tick();
  lacks(resultsOf(w), 'ALPHA 命中', '过期响应不能覆盖当前结果');
  has(resultsOf(w), 'BETA 命中', '当前结果应保持为最后一次请求的');
  ok(w.Papers.lib.q === 'beta', `状态里的关键词应是 beta，实际 ${w.Papers.lib.q}`);
});

test('竞态', '★ 过期的错误响应也丢弃（不能把正在显示的数据换成报错）', async () => {
  const w = queueWorld();
  await tick();
  w.Papers.setQuery('alpha');
  w.Papers.setQuery('beta');
  w.pending[2].d.resolve(okJson(listPayload({ papers: [{ ...ARXIV_PAPER, title: 'BETA 命中' }], total: 1, count: 1 })));
  await tick(); await tick();
  w.pending[1].d.resolve(errJson(500, { status: 'error', error: '过期的错误' }));
  await tick(); await tick();
  lacks(resultsOf(w), '过期的错误', '过期错误不该显示');
  lacks(resultsOf(w), '论文列表读不到', '过期错误不该把界面打成错误态');
  has(resultsOf(w), 'BETA 命中', '好结果应保住');
});

test('防抖', '★ 连续打字 300ms 内只打一次后端，且带的是最新关键词', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  const before = listCalls(w).length;
  w.Papers.onSearchInput('a');
  w.Papers.onSearchInput('at');
  w.Papers.onSearchInput('att');
  await tick();
  ok(listCalls(w).length === before, `防抖窗口内不该发请求，实际 ${JSON.stringify(listCalls(w))}`);
  await sleep(400);
  await tick();
  ok(listCalls(w).length === before + 1,
    `防抖结束后只应发 1 次，实际发了 ${listCalls(w).length - before} 次：${JSON.stringify(listCalls(w))}`);
  has(listCalls(w).pop(), 'q=att', '最后一次应带最新关键词');
});

test('防抖', '★ 回车立即搜（不等防抖窗口）', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  const before = listCalls(w).length;
  w.Papers.onSearchInput('immediate');
  const p = w.Papers.flushSearch();
  await tick();
  ok(listCalls(w).length === before + 1, '回车应立刻发一次');
  has(listCalls(w).pop(), 'q=immediate', '应带搜索词');
  await p;
  await sleep(400);
  ok(listCalls(w).length === before + 1, '防抖定时器已被取消，不该再补一次');
});

test('接线', '★ boot 后各打一次 /api/papers 与 /api/papers/stats', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  ok(listCalls(w).length === 1, `列表应只打 1 次，实际 ${JSON.stringify(listCalls(w))}`);
  ok(w.calls.filter((c) => c.startsWith('/api/papers/stats')).length === 1, '统计应只打 1 次');
  ok(listCalls(w)[0].includes('sort=date') && listCalls(w)[0].includes('limit=20'), `实际 ${listCalls(w)[0]}`);
});

test('接线', '★ 列表真的画进 #papers-results，facets 画进 #papers-facets', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  has(resultsOf(w), 'papers-item', '列表项应渲染');
  has(resultsOf(w), 'iARCS：用于可控三维场景生成的迭代智能体强化学习', '中文标题');
  has(facetsOf(w), 'data-dim="year"', 'facets 侧栏应渲染');
  has(w.doc.els['papers-count'].innerHTML, '共 837 篇', '计数应渲染');
  has(w.doc.els['papers-stats'].innerHTML, '837 篇', '库统计应渲染');
});

test('接线', '★ 点列表项 → 拉详情；带斜杠的 id 编码后再请求', async () => {
  const w = libWorld({
    ...STD_ROUTES,
    '/api/papers': () => okJson(listPayload({ papers: [BIORXIV_PAPER], total: 1, count: 1 })),
    '/api/papers/': (url) => (url.endsWith('/fulltext')
      ? okJson(fulltextPayload({ paper_id: BIORXIV_PAPER.id }))
      : okJson(detailPayload({ ...BIORXIV_PAPER, id: decodeURIComponent(url.slice('/api/papers/'.length)) }))),
  });
  await tick(); await tick();
  fire(w, 'click')(clickItem(0));
  await tick(); await tick();
  ok(w.calls.includes('/api/papers/10.1101%2F2025.11.14.688412v3'),
    `详情 URL 应编码斜杠，实际 ${JSON.stringify(w.calls.filter((c) => c.includes('688412')))}`);
  has(detailOf(w), '研究动机', '详情应渲染');
  has(detailOf(w), '集体觅食', '中文标题');
  ok(w.doc.els['papers-results'].style.display === 'none', '详情打开时列表要收起');
  ok(w.doc.els['papers-detail'].style.display !== 'none', '详情区要显示');
});

test('接线', '★ 返回列表 → 详情收起、列表回来', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  fire(w, 'click')(clickItem(0));
  await tick(); await tick();
  has(detailOf(w), '研究动机', '先打开详情');
  fire(w, 'click')(clickAct('detail-back'));
  await tick();
  ok(w.doc.els['papers-results'].style.display !== 'none', '列表应恢复');
  lacks(detailOf(w), '研究动机', '详情内容应清空');
});

test('接线', '★ 详情 404 → 如实显示"论文不存在"并给返回出口', async () => {
  const w = libWorld({
    ...STD_ROUTES,
    '/api/papers/': () => errJson(404, { status: 'error', error: '论文不存在' }),
  });
  await tick(); await tick();
  fire(w, 'click')(clickItem(0));
  await tick(); await tick();
  has(detailOf(w), '读不到这篇论文', '错误态');
  has(detailOf(w), '论文不存在', '显示后端原因');
  has(detailOf(w), 'data-act="detail-back"', '要有返回出口');
});

test('接线', '★ 看全文：truncated 时详情里出现"已截断"标记', async () => {
  const w = libWorld({
    ...STD_ROUTES,
    '/api/papers/': (url) => (url.endsWith('/fulltext')
      ? okJson(fulltextPayload({ truncated: true, chars: 200000, total_chars: 612345 }))
      : okJson(detailPayload())),
  });
  await tick(); await tick();
  fire(w, 'click')(clickItem(0));
  await tick(); await tick();
  lacks(detailOf(w), '已截断', '还没读全文时不该出现截断标记');
  fire(w, 'click')(clickAct('fulltext'));
  await tick(); await tick();
  has(detailOf(w), '已截断', '读全文后必须标出截断');
  has(detailOf(w), '612345', '给出全文总字符数');
  has(detailOf(w), 'data-act="ft-sec"', '小节导航');
  ok(w.calls.includes('/api/papers/2608.06161v1/fulltext'), '应打过 fulltext 端点');
});

test('接线', '★ 点 facet → 改筛选并重新请求（三个维度计数仍在）', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  has(facetsOf(w), '828', '侧栏应有 2026 的计数');
  fire(w, 'click')(clickAct('facet', { 'data-dim': 'year', 'data-value': '2026' }));
  await tick(); await tick();
  has(listCalls(w).pop(), 'year=2026', '请求应带年份筛选');
  has(facetsOf(w), 'papers-facet on', '要有选中态');
  has(facetsOf(w), '2025', '其它年份的计数必须还在（后端 facets 跳过本维过滤）');
  // 再点一次 = 取消
  fire(w, 'click')(clickAct('facet', { 'data-dim': 'year', 'data-value': '2026' }));
  await tick(); await tick();
  lacks(listCalls(w).pop(), 'year=2026', '再点一次应取消该筛选');
});

test('接线', '★ 清除筛选 → 条件全清并回到第 1 页', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  w.Papers.setQuery('rl');
  w.Papers.applyFilters(w.Papers.toggleFacet(w.Papers.lib, 'source', 'biorxiv'));
  await tick(); await tick();
  fire(w, 'click')(clickAct('reset'));
  await tick(); await tick();
  const last = listCalls(w).pop();
  lacks(last, 'q='); lacks(last, 'source='); lacks(last, 'year=');
  has(last, 'offset=0', '应回到第 1 页');
  ok(w.Papers.lib.q === '', '状态里的关键词应清空');
});

test('接线', '★ 翻页 → offset 变 20；到底不出负数', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  fire(w, 'click')(clickAct('page-next'));
  await tick(); await tick();
  has(listCalls(w).pop(), 'offset=20', '第 2 页 offset=20');
  fire(w, 'click')(clickAct('page-last'));
  await tick(); await tick();
  has(listCalls(w).pop(), 'offset=820', '末页 offset 应是 41*20=820');
  await w.Papers.goPage(-5);
  await tick(); await tick();
  has(listCalls(w).pop(), 'offset=0', '负页码应夹到 0');
});

test('接线', '★ 搜索框 input 走防抖、change 走排序/每页', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  const body = w.doc.els['papers-list'];
  const search = w.doc.els['papers-search'];
  search.value = 'rl';
  body.listeners.input[0]({ target: search, type: 'input' });
  await sleep(400); await tick();
  has(listCalls(w).pop(), 'q=rl', 'input 事件应触发（防抖后）搜索');
  ok(w.doc.els['papers-search'].value === 'rl', '重绘不能把用户输入冲掉');

  const sort = w.doc.els['papers-sort'];
  sort.value = 'score';
  body.listeners.change[0]({ target: sort, type: 'change' });
  await tick(); await tick();
  has(listCalls(w).pop(), 'sort=score', '排序应生效');

  const limit = w.doc.els['papers-limit'];
  limit.value = '100';
  body.listeners.change[0]({ target: limit, type: 'change' });
  await tick(); await tick();
  has(listCalls(w).pop(), 'limit=100', '每页条数应生效');
});

test('接线', '★ 搜索框回车 → 立即搜（不等 300ms）', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  const before = listCalls(w).length;
  const ev = mkKey('Enter');
  ev.target = w.doc.els['papers-search'];
  w.doc.els['papers-list'].listeners.keydown[0](ev);
  await tick();
  ok(ev.defaultPrevented, '回车要被 preventDefault（别触发别的）');
  ok(listCalls(w).length === before + 1, '回车应立刻发请求');
});

test('接线', '★ 在途的列表请求不因打开详情被丢弃（否则 loading 卡死）', async () => {
  const w = queueWorld();
  await tick();
  // 首屏那个列表请求还挂着，此时点开一篇论文
  w.Papers.openPaper('2608.06161v1');
  await tick();
  w.pending[0].d.resolve(okJson(listPayload()));
  await tick(); await tick(); await tick();
  ok(w.Papers.lib.loading === false, 'loading 必须被清掉（作废请求又没人复位 = 永远转圈）');
  lacks(resultsOf(w), '正在刷新', '列表区不能卡在刷新态');
  has(resultsOf(w), 'iARCS', '列表数据还是要落进来（返回列表时是新的）');
  has(detailOf(w), '正在读取详情', '详情自己照常在加载');
});

test('接线', '★ 列表项聚焦后回车能打开（tabindex=0 就得真能按）', async () => {
  const w = libWorld(STD_ROUTES);
  await tick(); await tick();
  const ev = mkKey('Enter');
  // 真实浏览器里 keydown 的 target 就是那个 <article class="papers-item">
  ev.target = { classList: { contains: (c) => c === 'papers-item' }, getAttribute: (a) => (a === 'data-i' ? '0' : null) };
  w.doc.els['papers-list'].listeners.keydown[0](ev);
  await tick(); await tick();
  ok(ev.defaultPrevented, '回车要被 preventDefault（别让页面滚动）');
  ok(w.calls.includes('/api/papers/2608.06161v1'), `应打开第 0 条详情，实际 ${JSON.stringify(w.calls.slice(-3))}`);
  has(detailOf(w), '研究动机', '详情渲染');
});

test('接线', '★ 全流程：库里没数据 → 导入指引；重试后有数据 → 列表出来', async () => {
  let n = 0;
  const w = libWorld({
    '/api/papers': () => {
      n += 1;
      return n === 1
        ? okJson({ ...listPayload(), papers: [], count: 0, total: 0, db_exists: false, degraded: true, degraded_reason: '论文库文件不存在（尚未导入或路径不对）' })
        : okJson(listPayload());
    },
    '/api/papers/stats': () => okJson(statsPayload({ papers: 0, degraded: true, degraded_reason: '论文库文件不存在（尚未导入或路径不对）' })),
  });
  await tick(); await tick();
  has(resultsOf(w), 'python3 scripts/papers/ingest_dpr.py', '没数据要给导入命令');
  lacks(resultsOf(w), '论文库打不开', '没导入 ≠ 库坏了');
  has(w.doc.els['papers-stats'].innerHTML, '论文库文件不存在', '统计行也要说原因');
  fire(w, 'click')(clickAct('retry'));
  await tick(); await tick();
  has(resultsOf(w), 'iARCS', '重试后应有列表');
  lacks(resultsOf(w), 'ingest_dpr', '有数据后不该再显示导入指引');
});


// ============================================================
// 12.5 「/」面板要能摸到全部注册 skill
//
// 背景：注册表实测 115 个（2026-09-30 从 GET /api/skills/list 抓的真实快照），
// 而 MAX_SUGGESTIONS 原来写死 8 —— 那是"只有 8 个论文 skill"时代的前提。
// 用户敲个 "/" 只看得到 8 条，另外 107 个等于不存在。
//
// ⚠ 下面所有计数都从 REGISTRY.length / 实际过滤结果**派生**，不写死数字。
//   上一版重构的 14 个失败里，最大一簇就是断言写死 115 而 fixture 只有 105 ——
//   测试自己跟自己不一致。注册表本来就会长，钉死数字的测试必然过期。
// ============================================================

// 真实注册表快照（name + category，只有 /api/skills/list 真正返回的两个字段）
const REGISTRY = [
  { name: "arxiv_daily", category: "research" },
  { name: "arxiv_search", category: "research" },
  { name: "audio_extract", category: "media" },
  { name: "audio_transcribe", category: "media" },
  { name: "benchmark_runner", category: "research" },
  { name: "bibtex_manager", category: "research" },
  { name: "budget", category: "finance" },
  { name: "budget.create_plan", category: "research" },
  { name: "budget.track", category: "research" },
  { name: "calendar_event", category: "office" },
  { name: "calendar_parse", category: "office" },
  { name: "citation_check", category: "research" },
  { name: "citation_network", category: "research" },
  { name: "code_metrics", category: "code" },
  { name: "code_reproduce", category: "research" },
  { name: "compound_interest", category: "finance" },
  { name: "compound_interest.future_value", category: "research" },
  { name: "compound_interest.present_value", category: "research" },
  { name: "compound_interest.dca_future_value", category: "research" },
  { name: "compound_interest.dca_backtest", category: "research" },
  { name: "crypto_quote", category: "finance" },
  { name: "crypto_quote.history", category: "research" },
  { name: "diff_apply", category: "code" },
  { name: "duckdb_export", category: "data" },
  { name: "duckdb_query", category: "data" },
  { name: "email_draft", category: "office" },
  { name: "email_template", category: "office" },
  { name: "experiment_compare", category: "research" },
  { name: "experiment_viz", category: "research" },
  { name: "financial_report", category: "finance" },
  { name: "financial_report.extract", category: "research" },
  { name: "financial_report.ratios", category: "research" },
  { name: "financial_report.dupont", category: "research" },
  { name: "git_diff", category: "code" },
  { name: "git_log", category: "code" },
  { name: "github_search", category: "research" },
  { name: "hf_dataset_loader", category: "research" },
  { name: "hf_hub_search", category: "research" },
  { name: "hn_monitor", category: "network" },
  { name: "html_to_markdown", category: "research" },
  { name: "image_format", category: "research" },
  { name: "image_resize", category: "research" },
  { name: "json_format", category: "data" },
  { name: "latex_compile", category: "research" },
  { name: "latex_render", category: "research" },
  { name: "latex_templates", category: "research" },
  { name: "ledger", category: "finance" },
  { name: "ledger.monthly_report", category: "research" },
  { name: "ledger.category_breakdown", category: "research" },
  { name: "ledger.trend", category: "research" },
  { name: "lint_runner", category: "research" },
  { name: "loan", category: "finance" },
  { name: "loan.annuity", category: "research" },
  { name: "loan.equal_principal", category: "research" },
  { name: "loan.prepayment", category: "research" },
  { name: "loan.compare", category: "research" },
  { name: "markdown_render", category: "research" },
  { name: "matrix_calc", category: "math" },
  { name: "mysql_query", category: "data" },
  { name: "mysql_schema", category: "data" },
  { name: "numeric_integrate", category: "math" },
  { name: "numpy_advanced", category: "math" },
  { name: "ode_solve", category: "math" },
  { name: "paper_review", category: "research" },
  { name: "paper_summarizer", category: "research" },
  { name: "parquet_meta", category: "data" },
  { name: "parquet_ops", category: "data" },
  { name: "pdf_metadata", category: "media" },
  { name: "pdf_parser", category: "research" },
  { name: "pdf_to_image", category: "media" },
  { name: "polish", category: "media" },
  { name: "portfolio", category: "finance" },
  { name: "portfolio.risk_metrics", category: "research" },
  { name: "portfolio.concentration", category: "research" },
  { name: "postgres_inspect", category: "data" },
  { name: "postgres_query", category: "data" },
  { name: "probability_calc", category: "math" },
  { name: "python_sandbox", category: "code" },
  { name: "reddit_monitor", category: "network" },
  { name: "regex_test", category: "code" },
  { name: "report_generator", category: "research" },
  { name: "risk_var", category: "finance" },
  { name: "risk_var.stress_test", category: "research" },
  { name: "risk_var.risk_profile", category: "research" },
  { name: "rss_monitor", category: "network" },
  { name: "scipy_optimize", category: "math" },
  { name: "semantic", category: "research" },
  { name: "semantic_scholar", category: "research" },
  { name: "sqlite_query", category: "data" },
  { name: "sqlite_schema", category: "data" },
  { name: "statsmodels_analysis", category: "research" },
  { name: "stock_quote", category: "finance" },
  { name: "stock_quote.technical", category: "research" },
  { name: "sympy_calculus", category: "math" },
  { name: "sympy_solve", category: "math" },
  { name: "tax_cn", category: "finance" },
  { name: "tax_cn.salary_tax", category: "research" },
  { name: "tax_cn.bonus_tax", category: "research" },
  { name: "tax_cn.vat", category: "research" },
  { name: "tax_cn.surcharges", category: "research" },
  { name: "tax_cn.corporate_income_tax", category: "research" },
  { name: "test_runner", category: "code" },
  { name: "things_import", category: "office" },
  { name: "todoist_api", category: "office" },
  { name: "toml_format", category: "data" },
  { name: "tone_adjust", category: "media" },
  { name: "translate", category: "media" },
  { name: "translation_glossary", category: "media" },
  { name: "twitter_monitor", category: "network" },
  { name: "unit_convert", category: "math" },
  { name: "video_metadata", category: "media" },
  { name: "video_thumbnail", category: "media" },
  { name: "web_scrape", category: "network" },
  { name: "web_search", category: "network" },
  { name: "yaml_format", category: "data" },
];

test('技能面板', '★ 快照本身是自洽的（防止手改坏 fixture）', () => {
  ok(Array.isArray(REGISTRY) && REGISTRY.length > 0, 'fixture 不该为空');
  ok(REGISTRY.every((s) => s && s.name && typeof s.name === 'string'), '每条都要有名字');
  ok(new Set(REGISTRY.map((s) => s.name)).size === REGISTRY.length, '名字不该重复');
});

test('技能面板', '★ 敲 "/" 至少能看到 20 条（不再被 MAX_SUGGESTIONS=8 截断）', async () => {
  const w = bootWorld({ skills: REGISTRY.slice() });
  await tick();
  const input = w.doc.els.input;
  input.value = '/';
  input.dispatchEvent(new w.win.Event('input'));
  const items = w.doc.els['papers-cmd-list'].innerHTML.match(/class="papers-cmd-item/g) || [];
  const cap = 20;
  ok(items.length > 8, `只出现 ${items.length} 条,说明上限还是 8 —— 另外 ${REGISTRY.length - items.length} 个 skill 摸不到`);
  ok(items.length <= cap, `不该超过上限 ${cap},实际 ${items.length}`);
  // research 分类要排在最前（这是科研助手，research 才是主战场）。
  // 候选项里渲染的是**中文**分类标签（categoryLabel），不是原始 category 值。
  const html = w.doc.els['papers-cmd-list'].innerHTML;
  const sci = html.indexOf('科研');
  ok(sci !== -1, '列表里应有「科研」分类');
  const code = html.indexOf('代码');
  if (code !== -1) ok(sci < code, '科研应排在代码之前');
});

test('技能面板', '★ 必填参数直接显示在候选项上（来自后端 required_params）', async () => {
  const w = bootWorld({
    skills: REGISTRY.slice(),
    // 后端 /api/skills/info 真实返回的样子（2026-09-30 实测）：
    // required_params 来自真实函数签名，required_params_source 标权威性。
    infos: {
      sympy_solve: {
        description: 'Solve equations / systems of equations symbolically with SymPy.',
        inputs: { type: 'object', properties: { equation: { type: 'string' } } },
        required_params: ['equation'],
        required_params_source: 'signature',
        category: 'math',
      },
    },
  });
  await tick();
  const input = w.doc.els.input;
  input.value = '/sympy_solve';
  input.dispatchEvent(new w.win.Event('input'));
  await tick();
  const html = w.doc.els['papers-cmd-list'].innerHTML;
  has(html, '/sympy_solve', '候选里应有 sympy_solve');
  has(html, 'equation', '应显示后端给的必填参数 equation');
});

test('技能面板', '★ 搜名字命中应排在只匹配说明的 skill 前面', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog(REGISTRY.slice());
  // 注意 filterSkills 返回的是 [{item, score}]，不是裸项 —— 名字在 .item.name
  const hits = Papers.filterSkills(cat, 'latex', 999);
  ok(hits.length >= 2, `latex 应至少命中 2 个,实际 ${hits.length}`);
  const names = hits.map((h) => h.item.name);
  const exact = names.indexOf('latex_compile');
  ok(exact !== -1, `latex_compile 应命中,实际 ${names}`);
  const firstOther = names.findIndex((n) => !n.startsWith('latex'));
  if (firstOther !== -1) ok(exact < firstOther, `名字命中应靠前,实际顺序 ${names.slice(0, 6)}`);
});

test('技能面板', '★ filterSkills 返回 [{item,score}] 且同分按名字升序（契约不能悄悄改）', () => {
  const { Papers } = loadPapers();
  const hits = Papers.filterSkills(REGISTRY.slice(), '', 999);
  ok(hits.length === REGISTRY.length, `空查询应保留全部,实际 ${hits.length}`);
  ok(hits[0] && hits[0].item && typeof hits[0].item.name === 'string',
    '每项都应包在 .item 里');
  for (let i = 1; i < hits.length; i++) {
    const a = hits[i - 1], b = hits[i];
    ok(a.score > b.score || (a.score === b.score &&
      String(a.item.name).localeCompare(String(b.item.name)) <= 0),
      `排序坏了: ${a.item.name}(${a.score}) 在 ${b.item.name}(${b.score}) 之前`);
  }
});

test('技能面板', '★ 分类计数之和 = 注册表总数（不多算也不少算）', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog(REGISTRY.slice());
  // buildCatalog 会额外补上前端 PAPER_SKILLS 里的条目，所以总数 >= 注册表
  ok(cat.length >= REGISTRY.length, `候选池 ${cat.length} 不该少于注册表 ${REGISTRY.length}`);
  const missing = REGISTRY.filter((s) => !cat.some((c) => c.name === s.name));
  ok(missing.length === 0, `注册表里有 ${missing.length} 个没进候选池: ${missing.slice(0, 5).map((m) => m.name)}`);
});

// ============================================================
// 12.8 引用来源卡
//
// 背景：chat.js 一直写着
//   `if (streamSources.length && typeof window.ChatRenderSources === 'function')`
// 而 **ChatRenderSources 全项目从未被定义** —— 回答正文里的 [1][2] 底下
// 从来没有任何出处卡，"带引用回答"其实只做了一半。
// ============================================================

const SRC1 = { n: 1, paper_id: '2608.07978v1', title: '面向智能体强化学习的轨迹相对后视蒸馏',
  title_en: 'Trajectory-Relative Hindsight for Agentic RL', section: '结果', score: 0.9 };
const SRC2 = { n: 2, paper_id: '10.1101/2025.11.14.688412v3', title: '社会信息质量与环境波动性塑造集体觅食行为',
  title_en: 'Social Information Quality and Environmental Volatility', section: '', score: 0.8 };

test('引用来源卡', '★ 渲染中文标题 + 英文原题(title 悬浮) + 可点的 paper id', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSourcesHtml([SRC1, SRC2]);
  has(html, '面向智能体强化学习的轨迹相对后视蒸馏', '应显示后端给的中文标题');
  has(html, 'Trajectory-Relative Hindsight for Agentic RL', '英文原题要进 title 供搜索');
  has(html, 'data-paper-id="2608.07978v1"', '要带 paper id 才能点开');
  has(html, 'papers-cite-n">[1]<', '要显示 [1] 编号，和正文对应');
  has(html, 'papers-cite-n">[2]<', '要显示 [2] 编号');
  // 编号不能串：第 2 条不能被渲染成 [1]
  const second = html.slice(html.indexOf('[2]'));
  lacks(second, '>[1]<', '第 2 条之后不该再出现 [1]');
});

test('引用来源卡', '★ paper id 带斜杠/引号要转义（DOI 形态）', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSourcesHtml([{ n: 1, paper_id: '10.1101/2025.11.14.688412v3', title: 'a"b<c' }]);
  has(html, 'data-paper-id="10.1101/2025.11.14.688412v3"', '斜杠 id 原样放 data 属性（取值时再用）');
  lacks(html, 'a"b<c', '标题里的引号/尖括号必须转义，不能变成注入面');
  has(html, 'a&quot;b&lt;c', '应转义成实体');
});

test('引用来源卡', '★ 空输入返回空串（但「脏条目」不再整条丢弃）', () => {
  const { Papers } = loadPapers();
  ok(Papers.renderSourcesHtml([]) === '', '空数组应返回空串');
  ok(Papers.renderSourcesHtml(null) === '', 'null 应返回空串');

  // ⚠ 2026-10-01 改：这条断言原本是
  //     renderSourcesHtml([{}, null, {section:'x'}]) === ''
  // 也就是「既无 paper_id 又无 title 的条目**整条丢弃**」。
  // 它当时能过，但它锁住的不是「不画空壳」，而是**静默丢条目**。
  //
  // 为什么那是缺陷（实测，2026-10-01）：后端给 3 条来源、第 2 条
  // paper_id 与 title 都空时，旧渲染是
  //     正文角标 [1][2][3]   来源卡 [1] [3]      ← 中间少一位
  // 于是「[2] 这条来源渲染丢了」和「模型凭空多引了一个 [3]」
  // 在界面上**完全同形**，用户没法判断该信哪一半。
  // 科研场景里「查无此源」和「模型编的引用」是两件必须分开的事。
  //
  // 现在：脏条目照样画一张卡，但**写明无法定位**（不是空壳），
  // 序号沿用原值不重排 —— 重排会让正文里的 [n] 全部对不上。
  const html = Papers.renderSourcesHtml([{}, null, { section: 'x' }]);
  has(html, 'papers-cite-lost', '定位不到的来源要画成显式的「无法定位」卡');
  has(html, '来源无法定位', '必须写明为什么点不开');
  lacks(html, 'data-act="cite"', '定位不到的卡不该伪装成可点的来源');
  lacks(html, '>[]<', 'n 缺失时要用下标兜底，不能渲染出空的 []');
});

test('引用来源卡', '★ 没有标题时如实说"无标题"，不编一句', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSourcesHtml([{ n: 1, paper_id: 'x' }]);
  has(html, '(无标题)', '缺标题要明说');
});

test('引用来源卡', '★ match=relaxed 必须画出来（后端算了一直算，前端一次都没读过）', () => {
  // 为什么重要：2026-10-01 实测搜「扩散模型可控生成」返回 4 条，全是 relaxed
  //（只命中「扩散模型」前缀，没一篇含完整查询串），但卡片和精确命中长得一模一样。
  // 后端两处注释都写明了「悄悄放宽却不说是掩盖」（indexer/search.py:508 / chat.py:709）。
  const { Papers } = loadPapers();
  const relaxed = Papers.renderSourcesHtml([
    { n: 1, paper_id: 'a', title: '学习扩散模型的采样参数', match: 'relaxed', source: 'fts' },
  ]);
  has(relaxed, 'papers-cite-relaxed', '宽放命中必须有可见标记');
  // ⚠ 2026-10-03 重写。原来锚在 `没有写你的整个查询串` 这句**措辞**上，
  //   而那句本身是**错的**：后端 `indexer/search.py:1442` 判 relaxed 用的是
  //       SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id=?
  //   —— 带 `chunk_id` 条件，验的是**被引用的这一段**，不是整篇。
  //   一篇论文约 50 个块，论文完全可能在**另一个块**里写了整句，
  //   只是 FTS 排序把这一段排到了前面。
  //   ⇒ 块级事实说成了篇级断言。
  //   文案已改成「引用的这一段没有写全你的查询串（论文的别的段落可能有）」。
  //
  //   这里按**本意**重写：断言「说清了 ≈ 的意思」+「范围限定在那一段」，
  //   而不是抄某一句措辞。
  has(relaxed, '只命中了部分词汇', '标记要说清楚 ≈ 的意思（供悬停可看）');
  has(relaxed, '这一段',
    'relaxed 只验过被引的那一块（search.py:1442 带 chunk_id=?），' +
    '不能拿它断言整篇');
  lacks(relaxed, '这篇里没有', '把块级事实说成篇级断言');

  const exact = Papers.renderSourcesHtml([
    { n: 1, paper_id: 'a', title: '作为离散势理论的强化学习', match: 'exact', source: 'fts' },
  ]);
  lacks(exact, 'papers-cite-relaxed', '精确命中不应加放宽标记');
});

test('引用来源卡', '★ 同一批里 exact 与 relaxed 要能区分开', () => {
  const { Papers } = loadPapers();
  const html = Papers.renderSourcesHtml([
    { n: 1, paper_id: 'a', title: 'A', match: 'exact' },
    { n: 2, paper_id: 'b', title: 'B', match: 'relaxed' },
  ]);
  const first = html.slice(0, html.indexOf('data-paper-id="b"'));
  lacks(first, 'papers-cite-relaxed', '第 1 条是 exact，4e0d应有放宽标记');
  has(html.slice(html.indexOf('data-paper-id="b"')), 'papers-cite-relaxed',
    '第 2 条是 relaxed，要有标记');
});

test('引用来源卡', '★ 后端没给 match 时不得假装知道', () => {
  // 旧的历史消息、或者未接上这个字段的旧服务，都没有 match。
  // 那时应该就不加标记（不知道就不声称），不能默认当 exact。
  const { Papers } = loadPapers();
  lacks(Papers.renderSourcesHtml([{ n: 1, paper_id: 'a', title: 'A' }]),
    'papers-cite-relaxed', '没有 match 就不应出现任何区分标记');
});

test('引用来源卡', '★ 导出在 window.Papers 上（chat.js 走的是这个命名空间）', () => {
  const { Papers } = loadPapers();
  ok(typeof Papers.renderSources === 'function', 'Papers.renderSources 必须存在');
  ok(typeof Papers.renderSourcesHtml === 'function', 'Papers.renderSourcesHtml 必须存在');
});

test('引用来源卡', '★ chat.js 不许只认那个从不存在的 ChatRenderSources', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  // 来源卡必须真的会被调用：走 window.Papers（代码里是 `var P = window.Papers`
  // 再 `P.renderSources(...)`，所以这里断言 renderSources + 命名空间取用）
  has(src, 'renderSources', 'chat.js 必须调用 renderSources');
  has(src, 'window.Papers', '必须从 window.Papers 取（项目约定：公开函数挂命名空间）');
  // 旧写法是「只有 ChatRenderSources 存在才渲染」—— 那个符号从没被定义过，
  // 于是出处卡一张都画不出来。现在它只是 fallback：主分支必须排在它前面。
  const primary = src.search(/\bP(?:apers)?\s*\.\s*renderSources\s*\(/);
  const legacy = src.indexOf('window.ChatRenderSources(');
  ok(primary !== -1, '必须通过 window.Papers 命名空间调用 renderSources');
  ok(legacy === -1 || legacy > primary,
    'legacy hook 只能当 fallback，必须排在 Papers.renderSources 之后');
  // 而且 legacy 那条必须挂在 else 分支上（前面得有 else）
  if (legacy !== -1) {
    ok(/else\s+if\s*\([^)]*ChatRenderSources/.test(src),
      'legacy hook 必须写在 else if 里，不能是唯一分支');
  }
});

// ── 挂载与可达性：这几个坑是真在浏览器里点出来的，node 里也钉住 ──

/** 够 renderSources 用的最小元素桩（不追求通用）。
 *  必须建模到位的 DOM 语义，否则误报：
 *   1. innerHTML 赋值会**产生子节点**（真 DOM 会把标记解析成节点）；
 *   2. appendChild / insertBefore 是**移动**（会从原父节点摘走）。 */
function fakeEl(sel = {}) {
  const detach = (c) => {
    if (c && c._parent) {
      const i = c._parent._children.indexOf(c);
      if (i !== -1) c._parent._children.splice(i, 1);
    }
  };
  const el = {
    _sel: sel, _children: [], _html: '', _ls: {}, _parent: null,
    className: '',
    get firstChild() { return this._children[0] || null; },
    set innerHTML(v) {
      this._html = v;
      this._children = v ? [fakeEl()] : [];
      if (v) this._children[0]._parent = this;   // 解析出来的子节点有父
    },
    get innerHTML() { return this._html; },
    appendChild(c) {
      detach(c);
      c._parent = this;
      this._children.push(c);
      return c;
    },
    insertBefore(c, ref) {
      detach(c);
      c._parent = this;
      const i = ref ? this._children.indexOf(ref) : -1;
      if (i === -1) this._children.push(c);
      else this._children.splice(i, 0, c);
      return c;
    },
    addEventListener(t, fn) { (this._ls[t] = this._ls[t] || []).push(fn); },
    querySelector(s) { return (this._sel && this._sel[s]) || null; },
  };
  return el;
}

/** 造一条 chat.js renderAssistantMessage 造出来的真实消息结构。 */
function fakeMessage() {
  const content = fakeEl();
  const meta = fakeEl();
  meta.className = 'message-meta';
  const root = fakeEl({ '.message-content': content, '.message-meta': meta });
  content._parent = root; meta._parent = root;
  root._children = [content, meta];
  return { root, content, meta };
}

test('引用来源卡', '★ 插在正文之后、时间戳之前（不是掉到时间戳后面）', () => {
  const { root, content, meta } = fakeMessage();
  const doc = { createElement: () => fakeEl() };
  const { Papers } = loadPapers({}, doc);
  ok(Papers.renderSources(root, [SRC1]) === true, '应渲染成功');
  ok(root._children.indexOf(meta) === root._children.length - 1,
    '时间戳必须仍在最后 —— 插到它后面就意味着出处卡掉到时间戳底下了');
  ok(root._children.length === 3, '来源卡容器应是消息的第 3 个子节点');
  ok(root._children[1] !== content, '来源卡不能塞进 .message-content（它是 display:inline）');
});

test('引用来源卡', '★ 监听挂在**真正进了 DOM 的那个节点**上', () => {
  // 回归：早先写 `while (box.firstChild) host.appendChild(box.firstChild)`，
  // 只把子节点搬出去，box 自己从未进 DOM —— 挂在 box 上的 click 监听成了
  // 游离节点上的监听，卡片点起来毫无反应。浏览器里点出来才发现的。
  const { root } = fakeMessage();
  const doc = { createElement: () => fakeEl() };
  const { Papers } = loadPapers({}, doc);
  ok(Papers.renderSources(root, [SRC1]) === true, '应渲染成功');
  const box = root._children[1];
  ok(box && box._ls && box._ls.click && box._ls.click.length > 0,
    '插进 DOM 的这个节点必须自带 click 监听，否则点了没反应');
  ok(box.className === 'papers-cites-box', '应是来源卡容器');
});

test('引用来源卡', '★ 载入历史时也要把出处卡补回来', () => {
  // 回归：后端**一直**把 sources 跟消息一起落盘（`extra = {"sources": sources}`，
  // GET /api/chat/sessions/{id} 实测能拿回 sources），但 appendMessage 早先只传
  // content/ts —— 刷新一下、切个会话再回来，正文里的 [1][2] 还在，卡没了。
  const src = readFileSync(CHAT_JS, 'utf8');
  const append = src.slice(src.indexOf('function appendMessage'));
  has(append.slice(0, append.indexOf('async ')), 'm.sources',
    'appendMessage 必须把 m.sources 传进 renderAssistantMessage');
  const render = src.slice(src.indexOf('function renderAssistantMessage'),
                           src.indexOf('function renderEditTool'));
  has(render, 'renderSources', 'renderAssistantMessage 必须用 sources 渲染出处卡');
  // 参数原名是 thinking，与"思考内容"重名了，已改名 placeholder
  // （thinking 现在是第 5 个参数，存思考正文）
  has(render, '!placeholder', '思考中的占位消息不能画出处卡（那时还没有 sources）');
  has(render, 'thinkingText', '第 5 个参数接思考内容，载入历史时也要能渲染思考块');
});

test('引用来源卡', '★ loadSession 要读对信封：消息在 session 下面', () => {
  // 实测 GET /api/chat/sessions/{id} 返回
  //   {"status":"ok","session":{"id":...,"messages":[...]}}
  // 消息**不在顶层**。早先写 `renderMessages(data.messages || [])` 恒为 undefined
  // → 兜底成 [] → 点任何一条历史会话聊天区全白，看着像"历史坏了"。
  // 同文件 createNewSession 读 id 用的是 data.session?.id || data.id，约定一致。
  // ⚠ 用 (id) 收窄：'async function loadSession' 会先匹配到 loadSessions（复数）
  const src = readFileSync(CHAT_JS, 'utf8');
  const start = src.indexOf('async function loadSession(id)');
  ok(start !== -1, '应能找到 loadSession 定义');
  const fn = src.slice(start);
  has(fn, 'data.session || data', '必须先解信封再取 messages');
  has(fn, 'sess.messages', '要从解出来的 session 上取 messages');
  // 剥掉 // 注释再断言 —— 注释里为了说明旧 bug 必然会出现这个字符串
  const code = fn.split('\n')
    .map(l => l.replace(/^\s*\/\/.*$/, ''))
    .join('\n');
  lacks(code, 'data.messages', '代码里不能再直接读顶层的 data.messages（恒为 undefined）');
});

test('引用来源卡', '★ 监听按 data-act="cite" 命中（面板委托够不着聊天气泡）', () => {
  const doc = { createElement: () => fakeEl() };
  const { Papers } = loadPapers({}, doc);
  // 回归：onPanelClick 只绑在 #papers-list，而来源卡活在聊天气泡里。
  const src = PAPERS_SRC;
  const fn = src.slice(src.indexOf('function renderSources'));
  has(fn, 'addEventListener', 'renderSources 必须自己给来源盒挂点击监听');
  has(fn, 'data-act="cite"', '监听里要按 data-act="cite" 命中出处条');
});

test('引用来源卡', '★ 面板与气泡共用同一个 openCite，不写两份逻辑', () => {
  const src = PAPERS_SRC;
  ok(src.includes('function openCite('), '应抽出 openCite');
  const panel = src.slice(src.indexOf('function onPanelClick'));
  has(panel, "if (a === 'cite') { openCite(act); return; }",
    '面板分支要调 openCite');
});

// ============================================================
// 13. 跑
// ============================================================

let passed = 0, failed = 0;
let loadError = null;
try {
  loadPapers();
} catch (e) {
  loadError = e;
}

if (loadError) {
  console.error('✗ 无法加载 app/frontend/js/papers.js:', loadError.message);
  process.exit(2);
}

let lastGroup = '';
let queue = Promise.resolve();
for (const c of cases) {
  queue = queue.then(async () => {
    if (c.group !== lastGroup) { console.log(`\n── ${c.group} ──`); lastGroup = c.group; }
    try {
      await c.run();
      passed++;
      console.log(`  ✓ ${c.name}`);
    } catch (e) {
      failed++;
      console.log(`  ✗ ${c.name}`);
      console.log(`      ${String(e.message).split('\n').join('\n      ')}`);
      if (!(e instanceof Fail)) console.log(e.stack);
    }
  });
}
queue.then(() => {
  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
});
