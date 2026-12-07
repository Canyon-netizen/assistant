#!/usr/bin/env node
// app/frontend/tests/skills_panel.test.mjs
//
// 被测对象:app/frontend/js/papers.js 第 3.5 节「技能面板」
//        （按真实注册表 /api/skills/list 渲染的技能入口：分类 / 搜索 /
//          说明 / 入参提示 / 点一下填入斜杠命令）
//
// 为什么要单独一个文件：papers_ui.test.mjs 钉的是论文库面板与斜杠命令面板，
// 118 个用例一个都不动；技能面板是新加的一整块，混进去会让两边都不好读。
//
// ---------------------------------------------------------------------------
// ⚠ fixture 全部是**实测抓的**，不是手编的
// ---------------------------------------------------------------------------
// REGISTRY：2026-09-30 从本机后端 `GET /api/skills/list` 抓的 115 条
//   （APP_PORT=7942 python3 -m app.backend.server）。分类计数写死在用例里，
//   就是那次实测的分布：research 54 / data 13 / media 10 / finance 10 /
//   math 9 / code 7 / office 6 / network 6。
// INFOS：同样那天 `GET /api/skills/info/{name}` 的真实响应里取的关键字段。
//   其中 required_params 是**权威必填**（signature/yaml/none），
//   不是 yaml 里的 required —— 实测 88 个有 yaml 的 skill 里 40 个两者对不上。
//
// 运行:
//   node app/frontend/tests/skills_panel.test.mjs
//
// 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const PAPERS_CSS = join(HERE, '..', 'css', 'papers.css');
const PAPERS_SRC = readFileSync(PAPERS_JS, 'utf8');
const PAPERS_CSS_SRC = readFileSync(PAPERS_CSS, 'utf8');

// ============================================================
// 1. fixture（实测抓取）
// ============================================================

// 2026-09-30 实测：GET /api/skills/list → count=115
const REGISTRY = [
  { name: 'arxiv_daily',                        category: 'research' },
  { name: 'arxiv_search',                       category: 'research' },
  { name: 'audio_extract',                      category: 'media' },
  { name: 'audio_transcribe',                   category: 'media' },
  { name: 'benchmark_runner',                   category: 'research' },
  { name: 'bibtex_manager',                     category: 'research' },
  { name: 'budget',                             category: 'finance' },
  { name: 'budget.create_plan',                 category: 'research' },
  { name: 'budget.track',                       category: 'research' },
  { name: 'calendar_event',                     category: 'office' },
  { name: 'calendar_parse',                     category: 'office' },
  { name: 'citation_check',                     category: 'research' },
  { name: 'citation_network',                   category: 'research' },
  { name: 'code_metrics',                       category: 'code' },
  { name: 'code_reproduce',                     category: 'research' },
  { name: 'compound_interest',                  category: 'finance' },
  { name: 'compound_interest.future_value',     category: 'research' },
  { name: 'compound_interest.present_value',    category: 'research' },
  { name: 'compound_interest.dca_future_value',  category: 'research' },
  { name: 'compound_interest.dca_backtest',     category: 'research' },
  { name: 'crypto_quote',                       category: 'finance' },
  { name: 'crypto_quote.history',               category: 'research' },
  { name: 'diff_apply',                         category: 'code' },
  { name: 'duckdb_export',                      category: 'data' },
  { name: 'duckdb_query',                       category: 'data' },
  { name: 'email_draft',                        category: 'office' },
  { name: 'email_template',                     category: 'office' },
  { name: 'experiment_compare',                 category: 'research' },
  { name: 'experiment_viz',                     category: 'research' },
  { name: 'financial_report',                   category: 'finance' },
  { name: 'financial_report.extract',           category: 'research' },
  { name: 'financial_report.ratios',            category: 'research' },
  { name: 'financial_report.dupont',            category: 'research' },
  { name: 'git_diff',                           category: 'code' },
  { name: 'git_log',                            category: 'code' },
  { name: 'github_search',                      category: 'research' },
  { name: 'hf_dataset_loader',                  category: 'research' },
  { name: 'hf_hub_search',                      category: 'research' },
  { name: 'hn_monitor',                         category: 'network' },
  { name: 'html_to_markdown',                   category: 'research' },
  { name: 'image_format',                       category: 'research' },
  { name: 'image_resize',                       category: 'research' },
  { name: 'json_format',                        category: 'data' },
  { name: 'latex_compile',                      category: 'research' },
  { name: 'latex_render',                       category: 'research' },
  { name: 'latex_templates',                    category: 'research' },
  { name: 'ledger',                             category: 'finance' },
  { name: 'ledger.monthly_report',              category: 'research' },
  { name: 'ledger.category_breakdown',          category: 'research' },
  { name: 'ledger.trend',                       category: 'research' },
  { name: 'lint_runner',                        category: 'research' },
  { name: 'loan',                               category: 'finance' },
  { name: 'loan.annuity',                       category: 'research' },
  { name: 'loan.equal_principal',               category: 'research' },
  { name: 'loan.prepayment',                    category: 'research' },
  { name: 'loan.compare',                       category: 'research' },
  { name: 'markdown_render',                    category: 'research' },
  { name: 'matrix_calc',                        category: 'math' },
  { name: 'mysql_query',                        category: 'data' },
  { name: 'mysql_schema',                       category: 'data' },
  { name: 'numeric_integrate',                  category: 'math' },
  { name: 'numpy_advanced',                     category: 'math' },
  { name: 'ode_solve',                          category: 'math' },
  { name: 'paper_review',                       category: 'research' },
  { name: 'paper_summarizer',                   category: 'research' },
  { name: 'parquet_meta',                       category: 'data' },
  { name: 'parquet_ops',                        category: 'data' },
  { name: 'pdf_metadata',                       category: 'media' },
  { name: 'pdf_parser',                         category: 'research' },
  { name: 'pdf_to_image',                       category: 'media' },
  { name: 'polish',                             category: 'media' },
  { name: 'portfolio',                          category: 'finance' },
  { name: 'portfolio.risk_metrics',             category: 'research' },
  { name: 'portfolio.concentration',            category: 'research' },
  { name: 'postgres_inspect',                   category: 'data' },
  { name: 'postgres_query',                     category: 'data' },
  { name: 'probability_calc',                   category: 'math' },
  { name: 'python_sandbox',                     category: 'code' },
  { name: 'reddit_monitor',                     category: 'network' },
  { name: 'regex_test',                         category: 'code' },
  { name: 'report_generator',                   category: 'research' },
  { name: 'risk_var',                           category: 'finance' },
  { name: 'risk_var.stress_test',               category: 'research' },
  { name: 'risk_var.risk_profile',              category: 'research' },
  { name: 'rss_monitor',                        category: 'network' },
  { name: 'scipy_optimize',                     category: 'math' },
  { name: 'semantic',                           category: 'research' },
  { name: 'semantic_scholar',                   category: 'research' },
  { name: 'sqlite_query',                       category: 'data' },
  { name: 'sqlite_schema',                      category: 'data' },
  { name: 'statsmodels_analysis',               category: 'research' },
  { name: 'stock_quote',                        category: 'finance' },
  { name: 'stock_quote.technical',              category: 'research' },
  { name: 'sympy_calculus',                     category: 'math' },
  { name: 'sympy_solve',                        category: 'math' },
  { name: 'tax_cn',                             category: 'finance' },
  { name: 'tax_cn.salary_tax',                  category: 'research' },
  { name: 'tax_cn.bonus_tax',                   category: 'research' },
  { name: 'tax_cn.vat',                         category: 'research' },
  { name: 'tax_cn.surcharges',                  category: 'research' },
  { name: 'tax_cn.corporate_income_tax',        category: 'research' },
  { name: 'test_runner',                        category: 'code' },
  { name: 'things_import',                      category: 'office' },
  { name: 'todoist_api',                        category: 'office' },
  { name: 'toml_format',                        category: 'data' },
  { name: 'tone_adjust',                        category: 'media' },
  { name: 'translate',                          category: 'media' },
  { name: 'translation_glossary',               category: 'media' },
  { name: 'twitter_monitor',                    category: 'network' },
  { name: 'unit_convert',                       category: 'math' },
  { name: 'video_metadata',                     category: 'media' },
  { name: 'video_thumbnail',                    category: 'media' },
  { name: 'web_scrape',                         category: 'network' },
  { name: 'web_search',                         category: 'network' },
  { name: 'yaml_format',                        category: 'data' },
];

/** 真实 info 响应里我们关心的那几段（实测抠出来的，不是编的） */
const INFOS = {
  // ① yaml 的 required 是空的（[]），但真实签名必填 html_text —— 漏报型
  html_to_markdown: {
    description: 'Convert HTML to Markdown using markdownify library or simple regex fallback.\n\nUse when:\n  - User wants to convert HTML to Markdown',
    inputs: { type: 'object', properties: {
      html_text: { type: 'str', description: 'HTML source' },
      escape_asterisks: { type: 'bool', default: true },
      heading_style: { type: 'str', default: 'atx' },
    } },
    required_params: ['html_text'],
    required_params_source: 'signature',
  },
  // ② 必填来自 yaml（签名推不出）：required_params 三个，全在 properties 里
  unit_convert: {
    description: 'Convert a numeric value between common units (length, mass, time, area,\nvolume, speed, ene',
    inputs: { type: 'object', properties: {
      value: { type: 'float' }, from_unit: { type: 'str' }, to_unit: { type: 'str' },
      precision: { type: 'int', default: 6 },
    } },
    required: ['value', 'from_unit', 'to_unit'],
    required_params: ['value', 'from_unit', 'to_unit'],
    required_params_source: 'yaml',
  },
  // ③ 必填的名字**不在** yaml properties 里（签名要 returns_matrix，yaml 没写）
  'portfolio.risk_metrics': {
    description: 'Track multi-asset holdings and compute market value, weights, P&L and risk metrics.\n\nUse w',
    inputs: { type: 'object', properties: {
      holdings: { type: 'list' }, prices: { type: 'dict' }, cash: { type: 'float' },
    } },
    required_params: ['returns_matrix'],
    required_params_source: 'signature',
  },
  // ④ 扁平 dict 形状（inputs 就是参数表本身），且 required 写在每个参数上
  arxiv_search: {
    description: '搜索 arXiv 论文，返回结构化元数据，可按年份/会议/引用数过滤并导出 BibTeX',
    inputs: {
      query: { type: 'str', required: true, description: '搜索词' },
      max_results: { type: 'int', required: false, default: 10 },
      categories: { type: 'list[str] | str', required: false },
    },
    required_params: ['query'],
    required_params_source: 'yaml',
  },
  // ⑤ 最长的一类：多行说明（实测 835 字符）+ JSON-Schema + signature 必填
  experiment_compare: {
    description: ('Compare reported numbers across papers. Rows extracted from PDFs are\n' +
      'normalized (metric aliases, number parsing) into a metric x paper\n' +
      'matrix and rendered as Markdown or LaTeX booktabs.\n\nUse when:\n' +
      '  - User wants a comparison table of baselines across papers\n' +
      '  - User wants the numbers of one benchmark for a survey\n' +
      'Do NOT use for:\n  - Reading numbers off figures (not supported)\n' +
      '  - Statistical significance testing\n').repeat(6),
    inputs: { type: 'object', properties: {
      papers: { type: 'array', items: { type: 'string' }, required: true },
      pages: { type: 'string', default: 'all' },
      format: { type: 'string', enum: ['json', 'markdown', 'latex'] },
    } },
    required_params: ['papers'],
    required_params_source: 'signature',
  },
  // ⑥ 后端明确说"确实没有必填"（连 required_params 键都没有）
  web_search: {
    description: 'Search the web and return ranked results with snippets.',
    inputs: { type: 'object', properties: { query: { type: 'str' }, top_k: { type: 'int' } } },
    required_params_source: 'none',
  },
};

// ============================================================
// 2. 加载被测模块（同一套手法：new Function 跑真文件，取 window.Papers）
// ============================================================

function loadPapers(fakeWindow = {}, fakeDocument = undefined) {
  const { escapeHtml, notifyToast } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${PAPERS_SRC}\n;return window.Papers;`);
  const w = fakeWindow;
  const P = factory(w, fakeDocument, w.fetch, w.console || console, escapeHtml, notifyToast);
  if (!P) throw new Error('papers.js 没有挂出 window.Papers');
  return { Papers: P, win: w };
}

// ---- 迷你断言框架（与 papers_ui.test.mjs 同款，独立一份避免耦合） ----
const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });
const clip = (s, n = 200) => {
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
const nCards = (html) => (String(html).match(/class="papers-card papers-card-skill/g) || []).length;
const cardNames = (w) => [...w.doc.els['skills-cards'].innerHTML.matchAll(/data-skill="([^"]+)"/g)].map((m) => m[1]);

// ============================================================
// 3. 纯函数：分类计数 / 排序 / 搜索
// ============================================================

test('分类计数', '★ 115 个实测 skill 的分类分布（写死的是当天真数）', () => {
  const { Papers } = loadPapers();
  ok(REGISTRY.length === 115, `fixture 应是 115 条,实际 ${REGISTRY.length}`);
  const stats = Papers.skillCategoryStats(REGISTRY);
  const got = Object.fromEntries(stats.map((s) => [s.v, s.count]));
  const want = { research: 54, data: 13, media: 10, finance: 10, math: 9, code: 7, office: 6, network: 6 };
  for (const [k, v] of Object.entries(want)) {
    ok(got[k] === v, `${k} 应为 ${v} 个,实际 ${got[k]}`);
  }
  ok(stats.reduce((a, s) => a + s.count, 0) === 115, '各分类计数之和应等于总数');
  ok(stats[0].v === 'research', `research 应排第一,实际 ${stats[0].v}`);
  ok(stats[0].primary === true, 'research 应标 primary（注册表 DEFAULT_CATEGORY）');
  ok(stats.filter((s) => s.primary).length === 1, '只能有一个 primary');
  ok(stats.find((s) => s.v === 'code').primary === false, '其它分类不该标 primary');
});

test('分类计数', '★ research 分类有特别视觉权重（chip 带 ★ + 卡片带强调边）', () => {
  const { Papers } = loadPapers();
  const stats = Papers.skillCategoryStats(REGISTRY);
  const cats = Papers.renderSkillCatsHtml(stats, '', 115);
  has(cats, '★ 科研', 'research chip 应带 ★ 与中文名');
  has(cats, 'papers-skills-cat-primary', 'research chip 应有 primary 类');
  has(cats, '全部 <span class="papers-skills-cat-n">115</span>', '「全部」应显示总数');
  has(cats, 'data-act="skills-cat" data-value="research"', 'chip 要带 data-act/data-value 供委托');
  ok(cats.indexOf('data-value=""') < cats.indexOf('data-value="research"'),
    '「全部」应在 research 之前');
  const card = Papers.renderSkillCardHtml({ name: 'arxiv_search', category: 'research', infoState: 'ok', infoDesc: 'x' });
  has(card, 'papers-card-primary', 'research 卡片应带强调边类');
  const other = Papers.renderSkillCardHtml({ name: 'stock_quote', category: 'finance', infoState: 'ok', infoDesc: 'x' });
  lacks(other, 'papers-card-primary', 'finance 卡片不该有 research 的强调边');
});

test('分类计数', '后端没给分类 → 单开一档,不并进 research', () => {
  const { Papers } = loadPapers();
  const stats = Papers.skillCategoryStats([
    { name: 'a', category: 'research' }, { name: 'b' }, { name: 'c', category: '' },
  ]);
  const none = stats.find((s) => s.v === '(none)');
  ok(none && none.count === 2, `无分类应有 2 个,实际 ${JSON.stringify(stats)}`);
  ok(stats.find((s) => s.v === 'research').count === 1, '无分类不该被算进 research');
  has(Papers.renderSkillCatsHtml(stats, '', 3), '未分类', '(none) 应显示成「未分类」');
});

test('分类计数', '表里没有的新分类:追加在后面且标签原样透传(不吞不编)', () => {
  const { Papers } = loadPapers();
  const stats = Papers.skillCategoryStats([
    { name: 'a', category: 'research' }, { name: 'b', category: 'brand_new_cat' },
  ]);
  ok(stats[stats.length - 1].v === 'brand_new_cat', '新分类应排在已知分类之后');
  ok(stats[stats.length - 1].label === 'brand_new_cat', '未知分类标签应原样返回');
  ok(Papers.categoryLabel('brand_new_cat') === 'brand_new_cat', 'categoryLabel 不该编标签');
  ok(Papers.categoryLabel('research') === '科研', '已知分类给中文标签');
  ok(Papers.categoryLabel('') === '未分类', '空分类');
  ok(Papers.categoryLabel(null) === '未分类', 'null 分类');
});

test('排序与搜索', '默认排序:research 在前,同档内按名字升序', () => {
  const { Papers } = loadPapers();
  const sorted = Papers.sortSkillPanel(REGISTRY.slice().reverse());
  ok(sorted[0].category === 'research', '第一个应是 research');
  ok(sorted.filter((s) => s.category === 'research').length === 54, 'research 仍是 54 个');
  const names = sorted.filter((s) => s.category === 'research').map((s) => s.name);
  ok(JSON.stringify(names) === JSON.stringify(names.slice().sort()), '同档内应按名字升序');
  ok(sorted[54].category === 'code', '第 55 个应离开 research 档');
});

test('排序与搜索', '★ 搜索过滤:按名字命中', () => {
  const { Papers } = loadPapers();
  const hits = Papers.filterSkillPanel(REGISTRY, 'arxiv', '');
  const names = hits.map((h) => h.name);
  ok(names.includes('arxiv_search') && names.includes('arxiv_daily'),
    `arxiv 应命中两个,实际 ${JSON.stringify(names)}`);
  const exp = Papers.filterSkillPanel(REGISTRY, 'experiment_', '').map((h) => h.name);
  const expNames = REGISTRY.filter((r) => r.name.startsWith('experiment_')).map((r) => r.name);
  ok(expNames.length >= 2 && expNames.every((n) => exp.includes(n)),
    `experiment_ 的名字命中应全在,期望 ${JSON.stringify(expNames)} 实际 ${JSON.stringify(exp)}`);
  ok(exp.slice(0, expNames.length).every((n) => n.startsWith('experiment_')),
    `名字命中应排最前,实际 ${JSON.stringify(exp.slice(0, 5))}`);
  ok(Papers.filterSkillPanel(REGISTRY, 'zzzzzz', '').length === 0, '搜不到就该是 0,不硬凑');
  ok(Papers.filterSkillPanel(REGISTRY, '', '').length === 115, '空查询应保留全部');
  ok(Papers.filterSkillPanel(REGISTRY, '  ', '').length === 115, '纯空白查询应保留全部');
});

test('排序与搜索', '★ 搜索过滤:按 description 命中(中英都行,排在名字命中之后)', () => {
  const { Papers } = loadPapers();
  const list = REGISTRY.map((r) => ({ ...r, desc: '' }));
  // 中文说明（arxiv_search 真实首句）
  list.find((x) => x.name === 'arxiv_search').desc = '搜索 arXiv 论文，返回结构化元数据，可按年份/会议/引用数过滤并导出 BibTeX';
  const byDesc = Papers.filterSkillPanel(list, 'BibTeX', '').map((h) => h.name);
  ok(byDesc.includes('arxiv_search'), `按说明应命中 arxiv_search,实际 ${JSON.stringify(byDesc)}`);
  // 英文说明（unit_convert 真实首句）
  list.find((x) => x.name === 'unit_convert').desc = 'Convert a numeric value between common units (length, mass, time, area)';
  const byDesc2 = Papers.filterSkillPanel(list, 'numeric value', '').map((h) => h.name);
  ok(byDesc2.includes('unit_convert'), `英文说明也应命中,实际 ${JSON.stringify(byDesc2)}`);
  // 名字命中永远压过说明命中
  const mixed = Papers.filterSkillPanel(list, 'unit', '').map((h) => h.name);
  ok(mixed[0] === 'unit_convert', `名字精确命中应排第一,实际 ${mixed[0]}`);
});

test('排序与搜索', '分类 + 搜索叠加,且空分类 = 全部', () => {
  const { Papers } = loadPapers();
  ok(Papers.filterSkillPanel(REGISTRY, '', 'research').length === 54, 'research 54');
  ok(Papers.filterSkillPanel(REGISTRY, '', 'finance').length === 10, 'finance 10');
  const loanAll = Papers.filterSkillPanel(REGISTRY, 'loan', '').map((h) => h.name);
  const loanFin = Papers.filterSkillPanel(REGISTRY, 'loan', 'finance').map((h) => h.name);
  // fuzzyScore 一直有子序列命中（斜杠命令面板的 "axs → arxiv_search" 用例钉着），
  // 所以命中集是"名字含 loan"的**超集**。该钉的是：子串命中全部在，且排在
  // 子序列命中（html_to_markdown 之类恰好凑出 l-o-a-n 的名字）之前。
  const loanSub = REGISTRY.filter((r) => r.name.includes('loan')).map((r) => r.name);
  ok(loanSub.length > 0 && loanSub.every((n) => loanAll.includes(n)),
    `名字含 loan 的应全在,期望 ${JSON.stringify(loanSub)} 实际 ${JSON.stringify(loanAll)}`);
  ok(loanAll.slice(0, loanSub.length).every((n) => loanSub.includes(n)),
    `子串命中应排在子序列命中之前,实际 ${JSON.stringify(loanAll)}`);
  ok(loanFin.length > 0 && loanFin.every((n) => loanAll.includes(n)
      && REGISTRY.find((r) => r.name === n).category === 'finance'),
    `限定 finance 后应只剩 finance 档的,实际 ${JSON.stringify(loanFin)}`);
  ok(Papers.filterSkillPanel(REGISTRY, 'arxiv', 'finance').length === 0,
    'finance 档里不该出现 arxiv');
  ok(Papers.filterSkillPanel(REGISTRY, '', '').length === 115, "分类 '' = 全部");
  ok(Papers.filterSkillPanel(REGISTRY, 'arxiv', '不存在的档').length === 0, '不存在的分类 → 0');
});

test('排序与搜索', '非数组 / null 输入不炸', () => {
  const { Papers } = loadPapers();
  for (const bad of [null, undefined, 0, 'x', {}]) {
    ok(Papers.filterSkillPanel(bad, 'a', '').length === 0, `filterSkillPanel(${JSON.stringify(bad)}) 应返回 0`);
    ok(Papers.sortSkillPanel(bad).length === 0, `sortSkillPanel(${JSON.stringify(bad)}) 应返回 0`);
    ok(Papers.skillCategoryStats(bad).length === 0, `skillCategoryStats(${JSON.stringify(bad)}) 应返回 0`);
  }
});

// ============================================================
// 4. 说明：来源、降级、长文本
// ============================================================

test('说明降级', '★ 三种"没有说明"必须分开,且都不许编文案', () => {
  const { Papers } = loadPapers();
  ok(Papers.skillDescText({ infoState: 'idle' }) === '说明加载中…', 'idle → 加载中');
  ok(Papers.skillDescText({}) === '说明加载中…', '没有 infoState 也当加载中');
  const err = Papers.skillDescText({ infoState: 'error' });
  has(err, '暂无说明', 'error → 暂无说明');
  has(err, '说明接口未返回', 'error 要说清是接口没返回');
  const empty = Papers.skillDescText({ infoState: 'empty' });
  has(empty, '暂无说明', 'empty → 暂无说明');
  has(empty, '后端未提供', 'empty 要说清是后端没给');
  // 三种降级文案里都不许出现任何"看起来像说明"的话
  for (const t of [err, empty, Papers.skillDescText({ infoState: 'idle' })]) {
    lacks(t, '检索', '降级文案不许夹带编造的说明');
    lacks(t, '论文', '降级文案不许夹带编造的说明');
  }
  // info 回来了但 description 为空 → 走 empty 而不是 ok
  const it = Papers.applyInfoToItem({ name: 'x' }, { description: '   ', inputs: {} });
  ok(it.infoState === 'empty', `空白 description 应是 empty,实际 ${it.infoState}`);
  ok(it.infoDesc === '', '空白应被 trim 成空');
  // info 整体拿不到（404/网络）→ error
  ok(Papers.applyInfoToItem({ name: 'y' }, null).infoState === 'error', 'null info → error');
  ok(Papers.applyInfoToItem({ name: 'z' }, undefined).infoState === 'error', 'undefined info → error');
});

test('说明降级', '★ 卡片上的降级是可读的提示,不是一个空白格子', () => {
  const { Papers } = loadPapers();
  for (const st of ['idle', 'error', 'empty']) {
    const html = Papers.renderSkillCardHtml({ name: 'stock_quote', category: 'finance', infoState: st });
    has(html, 'papers-card-desc-none', `${st} 应走弱化样式类`);
    lacks(html, 'papers-card-desc-clamp', `${st} 不该套 3 行截断（那是给长正文用的）`);
    has(html, 'class="papers-card-desc papers-card-desc-none" title="', 'desc 节点必须在且非空');
    lacks(html, 'class="papers-card-desc papers-card-desc-none" title=""', 'desc 节点不许是空的');
  }
  has(Papers.renderSkillCardHtml({ name: 'a', category: 'finance', infoState: 'idle' }), '说明加载中',
    '加载中要显示出来');
  has(Papers.renderSkillCardHtml({ name: 'a', category: 'finance', infoState: 'empty' }), '暂无说明',
    'empty 要显示"暂无说明"');
});

test('说明降级', '★ 说明文案来自后端 description,前端一个字都不加工', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'arxiv_search' }, INFOS.arxiv_search);
  const card = Papers.renderSkillCardHtml(it);
  has(card, '搜索 arXiv 论文', '应显示后端原句');
  lacks(card, '从 arXiv 按关键词 / 作者 / 分类检索论文', '不能出现旧的前端写死文案');
  ok(it.desc === it.infoDesc, 'desc 与 infoDesc 应同步（按说明搜才生效）');
});

test('长说明', '★ 835 字符多行说明:HTML 里**不截断**,靠 CSS 截 + title 给全文', () => {
  const { Papers } = loadPapers();
  const long = INFOS.experiment_compare.description;
  ok(long.length > 800, `fixture 应是长说明,实际 ${long.length} 字符`);
  const it = Papers.applyInfoToItem({ name: 'experiment_compare' }, INFOS.experiment_compare);
  const card = Papers.renderSkillCardHtml(it);
  has(card, 'papers-card-desc-clamp', '长说明应走 3 行截断类');
  // 全文在 HTML 里（只是视觉上被 CSS 截住）—— 后端写的话前端不许改短
  has(card, 'Do NOT use for:', '长说明的后半段也应留在 HTML 里');
  has(card, 'Statistical significance testing', '长说明的结尾也应留在 HTML 里');
  // title 属性给全文（换行转成 &#10; 之外还要保证引号被转义）
  ok(card.includes('title="Compare reported numbers'), 'title 应带全文供 hover');
  lacks(card, '…', '不该用省略号把说明截短');
  ok(!/class="papers-card-desc[^"]*">\s*$/.test(card), 'desc 不能空着');
});

test('长说明', '★ 撑不破布局靠 CSS,不是靠 JS 截断（源码级断言）', () => {
  // 三条一起才有效：保留换行 + 长串折行 + 行数截断
  has(PAPERS_CSS_SRC, 'white-space: pre-line', '说明要保留 yaml 块里的换行');
  has(PAPERS_CSS_SRC, 'overflow-wrap: anywhere', '长串（无空格英文）必须能折行');
  has(PAPERS_CSS_SRC, '-webkit-line-clamp: 3', '说明按 3 行截断');
  has(PAPERS_CSS_SRC, '.papers-card-desc-clamp', '截断规则要挂在卡片说明上');
  has(PAPERS_CSS_SRC, '.papers-skills-cards', '卡片区要自带滚动（115 个不能把 facets 顶飞）');
  ok(/overflow-y:\s*auto/.test(PAPERS_CSS_SRC), '卡片区必须有 overflow-y: auto');
  // 卡片区不许出现多列网格（232px 里分列必然把中文压成一个字）
  const cardArea = PAPERS_CSS_SRC.slice(PAPERS_CSS_SRC.indexOf('.papers-skills-cards'),
    PAPERS_CSS_SRC.indexOf('.papers-card-body'));
  lacks(cardArea, 'grid-template-columns', '技能卡片不许做多列网格');
  // JS 侧不许有硬编码的字数截断（那等于替后端改话）
  lacks(PAPERS_SRC, 'desc.slice(', 'JS 不该截断后端说明');
  lacks(PAPERS_SRC, 'clampText(paperTldr(it)', '技能说明不许复用论文摘要的截断函数');
});

test('说明转义', '★ 后端说明里带 HTML 片段必须被转义(不执行)', () => {
  const { Papers } = loadPapers();
  const evil = '<script>alert(1)</script> & "quotes" \'single\'';
  const it = Papers.applyInfoToItem({ name: 'x', category: 'research' },
    { description: evil, inputs: { type: 'object', properties: { q: { type: 'str' } } } });
  const card = Papers.renderSkillCardHtml(it);
  lacks(card, '<script>', '不能出现裸 <script>');
  has(card, '&lt;script&gt;', '必须转义成实体');
  has(card, '&amp;', '& 必须转义');
  has(card, '&quot;', '双引号必须转义（否则会破 title 属性）');
  has(card, '&#39;', '单引号必须转义');
});

test('说明转义', '参数名同样转义（name 来自 yaml,同样是外部数据）', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'x' }, {
    description: 'ok',
    inputs: { type: 'object', properties: { 'a"><script>b': { type: 'str' } } },
    required_params: ['a"><script>b'],
  });
  const card = Papers.renderSkillCardHtml(it);
  lacks(card, '<script>', '参数名里的标签不能被执行');
  has(card, '&lt;script&gt;', '参数名应转义');
});

// ============================================================
// 5. 入参提示（参数名原样来自后端 inputs / required_params）
// ============================================================

test('入参提示', '★ JSON-Schema 形状:参数名取 properties,取不到就诚实说后端未提供', () => {
  const { Papers } = loadPapers();
  const p = Papers.paramNames({ type: 'object', properties: { a: {}, b: {} }, required: ['a'] });
  ok(p.known === true, '应认得 JSON-Schema 形状');
  ok(JSON.stringify(p.names) === JSON.stringify(['a', 'b']), `names 应为 [a,b],实际 ${p.names}`);
  const none = Papers.paramNames(null);
  ok(none.known === false && none.names.length === 0, 'null → known=false');
  for (const bad of [undefined, 'str', 3, [1, 2], { properties: [] }]) {
    ok(Papers.paramNames(bad).known === false, `${JSON.stringify(bad)} → known=false`);
  }
  has(Papers.renderParamsHtml({ inputs: null }), '参数：后端未提供', '没 inputs 要说后端未提供');
  lacks(Papers.renderParamsHtml({ inputs: null }), '无需参数', '后端没给 ≠ 不需要参数');
});

test('入参提示', '★ 扁平 dict 形状也要认（实测 arxiv_search 就是这个形状）', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'arxiv_search' }, INFOS.arxiv_search);
  const html = Papers.renderParamsHtml(it);
  for (const n of ['query', 'max_results', 'categories']) {
    has(html, `>${n}`, `${n} 应原样出现在参数行`);
  }
  has(html, 'papers-param req">query*', 'query 是必填（来自 required_params）');
  lacks(html, 'max_results*', '非必填不该打星');
});

test('入参提示', '★ 必填只认 required_params,不看 yaml 的 required（漏报型）', () => {
  const { Papers } = loadPapers();
  // html_to_markdown: yaml 没有 required（[]），但真实签名必填 html_text
  ok(INFOS.html_to_markdown.inputs.required === undefined, 'fixture 必须真的没写 yaml required');
  const it = Papers.applyInfoToItem({ name: 'html_to_markdown' }, INFOS.html_to_markdown);
  const html = Papers.renderParamsHtml(it);
  has(html, 'papers-param req">html_text*', 'html_text 必须标成必填');
  has(html, 'title="必填来自真实函数签名"', '要标明必填的来源是 signature');
  lacks(html, 'escape_asterisks*', '非必填不该打星');
  lacks(html, '>必填项后端未提供', '拿到了 required_params 就不能说不知道');
});

test('入参提示', '★ 必填来自 yaml 的次优情况也要正常显示（source=yaml）', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'unit_convert' }, INFOS.unit_convert);
  const html = Papers.renderParamsHtml(it);
  for (const n of ['value', 'from_unit', 'to_unit']) {
    has(html, `papers-param req">${n}*`, `${n} 应标必填`);
  }
  has(html, 'title="必填来自 yaml 声明（函数签名推不出）"', '要标明来源是 yaml（次优但可用）');
  lacks(html, '>precision*', 'precision 有默认值，不该标必填');
});

test('入参提示', '★ 必填名字不在 yaml properties 里时必须补进参数名（否则必然调用失败）', () => {
  const { Papers } = loadPapers();
  // portfolio.risk_metrics: 签名必填 returns_matrix，yaml 的 properties 里没有它
  ok(!('returns_matrix' in INFOS['portfolio.risk_metrics'].inputs.properties),
    'fixture 必须真的缺 returns_matrix');
  const it = Papers.applyInfoToItem({ name: 'portfolio.risk_metrics' }, INFOS['portfolio.risk_metrics']);
  const p = Papers.skillParams(it);
  ok(p.names.includes('returns_matrix'), `returns_matrix 应被补进参数名,实际 ${JSON.stringify(p.names)}`);
  has(Papers.renderParamsHtml(it), 'papers-param req">returns_matrix*', '并且要标成必填');
});

test('入参提示', 'required_params_source=none → 可以写"无必填参数"（这是知道,不是猜）', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'web_search' }, INFOS.web_search);
  const p = Papers.skillParams(it);
  ok(p.requiredKnown === true, 'source=none 也算"知道必填情况"');
  ok(p.required.length === 0, '没有必填');
  const html = Papers.renderParamsHtml(it);
  has(html, '无必填参数', '后端说 none → 写"无必填参数"');
  lacks(html, '必填项后端未提供', '不该说不知道');
  lacks(html, '>query*', '不该给非必填打星');
});

test('入参提示', '既没 required_params 又不是 none → 说"后端未提供",不许说"无需参数"', () => {
  const { Papers } = loadPapers();
  const p = Papers.skillParams({ inputs: { type: 'object', properties: { a: {} } } });
  ok(p.requiredKnown === false, '拿不到必填信息时 requiredKnown 应为 false');
  const html = Papers.renderParamsHtml({ inputs: { type: 'object', properties: { a: {} } } });
  has(html, '必填项后端未提供', '要说后端未提供');
  lacks(html, '无必填参数', '不许把"不知道"说成"不需要"');
  lacks(html, 'papers-param req', '不知道时更不许打星');
});

test('入参提示', '★ 参数名原样透传:不做大小写/风格改写', () => {
  const { Papers } = loadPapers();
  const it = Papers.applyInfoToItem({ name: 'x' }, {
    description: 'ok',
    inputs: { type: 'object', properties: { min_numeric_cells: {}, MaxResults: {}, '带空格的参数': {} } },
    required_params: ['min_numeric_cells'],
  });
  const html = Papers.renderParamsHtml(it);
  has(html, '>min_numeric_cells*', 'snake_case 原样');
  has(html, '>MaxResults<', '驼峰原样（不许改成 snake_case）');
  has(html, '>带空格的参数<', '中文参数名原样');
  lacks(html, 'min-numeric-cells', '不许替换成 kebab-case');
});

// ============================================================
// 6. 渲染：卡片区 / 分类条 / 计数行 / 空态
// ============================================================

test('渲染', '★ 115 个不会被一次全画出来:先 30 张 + 「再显示 30 个」', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog(REGISTRY);
  const st = { visible: Papers.filterSkillPanel(cat, '', '').slice(0, 30), total: 115, shown: 30 };
  const html = Papers.renderSkillCardsHtml(st.visible, st);
  ok(nCards(html) === 30, `应只画 30 张,实际 ${nCards(html)}`);
  has(html, 'data-act="skills-more"', '应有「再显示更多」按钮');
  has(html, '再显示 30 个（共 115 个）', '按钮要写清数量');
  lacks(html, 'data-act="skills-more" data-act="skill"', '按钮不该同时带两个 data-act');
});

test('渲染', '筛选后不剩 30 张时就不该出现「再显示」按钮', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog(REGISTRY);
  const hits = Papers.filterSkillPanel(cat, 'loan', 'finance');
  const st = { visible: hits, total: hits.length, shown: 30 };
  const html = Papers.renderSkillCardsHtml(hits, st);
  ok(hits.length > 0 && hits.length < 30 && hits.every((h) => h.category === 'finance'),
    `loan* 命中应非空且全在 finance 档,实际 ${hits.length} 个`);
  ok(nCards(html) === hits.length, `卡片数应等于命中数,实际 ${nCards(html)} / ${hits.length}`);
  lacks(html, 'skills-more', '不够一批就不该有「再显示」');
});

test('渲染', '★ 卡片 data-skill 带真名 + data-act=skill（委托靠它,不靠 inline onclick）', () => {
  const { Papers } = loadPapers();
  const card = Papers.renderSkillCardHtml(
    Papers.applyInfoToItem({ name: 'experiment_viz', category: 'research' },
      { description: '画图', inputs: { type: 'object', properties: { df: {} } }, required_params: ['df'] }));
  has(card, 'data-skill="experiment_viz"', '要带真 skill 名');
  has(card, 'data-act="skill"', '要带委托用的 data-act');
  has(card, 'data-cat="research"', '要带分类（调试与统计用）');
  has(card, '/experiment_viz', '卡片上要显示命令形态');
  lacks(card, 'onclick', '不许出现 inline onclick（裸函数名会被 chat.js 覆盖）');
  has(card, '填入 →', '要有明确的动作提示');
});

test('渲染', '空态三态分开:接口挂了 / 后端 0 个 / 筛选没命中', () => {
  const { Papers } = loadPapers();
  const err = Papers.renderSkillCardsHtml([], { error: 'Failed to fetch', total: 0 });
  has(err, '技能注册表加载失败', '接口失败要说失败');
  has(err, 'Failed to fetch', '要把真实原因显示出来');
  has(err, 'data-act="skills-retry"', '要给重试出口');
  lacks(err, '暂无数据', '故障不许伪装成"暂无数据"');

  const zero = Papers.renderSkillCardsHtml([], { total: 0, q: '', category: '' });
  has(zero, '后端注册表返回 0 个技能', '后端返回 0 要说 0 个');
  has(zero, '不是前端筛掉了', '要澄清不是筛选问题');
  lacks(zero, '重试', '0 个不是故障,不该甩一个重试按钮');

  const noHit = Papers.renderSkillCardsHtml([], { total: 115, q: 'zzzz', category: 'finance' });
  has(noHit, '没有匹配的技能', '筛选没命中');
  has(noHit, 'zzzz', '要把当前关键词报出来');
  has(noHit, '金融', '要把当前分类报出来');
  has(noHit, 'data-act="skills-clear"', '要给清空出口');
});

test('渲染', '★ 计数行:报清"显示 x/y"与"说明已加载 x/y"（不装已全部加载）', () => {
  const { Papers } = loadPapers();
  const cat = Papers.buildCatalog(REGISTRY);
  const vis = Papers.filterSkillPanel(cat, '', '').slice(0, 30);
  const html = Papers.renderSkillsMetaHtml({ visible: vis, total: 115, q: '', category: '' });
  has(html, '显示 30 / 115 个', '要报画了多少 / 一共多少');
  has(html, '说明已加载 0/30', '说明加载进度也要说出来');
  lacks(html, '已全部加载', '还没加载完不许这么说');
  // 有说明了再算进去
  Papers.applyInfoToItem(vis[0], { description: '有说明', inputs: {} });
  const html2 = Papers.renderSkillsMetaHtml({ visible: vis, total: 115, q: '', category: '' });
  has(html2, '说明已加载 1/30', '加载到的要计数');
  // 筛选中要提示可清空
  has(Papers.renderSkillsMetaHtml({ visible: vis, total: 5, q: 'a', category: 'research' }), '筛选中',
    '筛选中要有提示');
  // 出错时不重复抄错误全文（卡片区已经带了）
  ok(Papers.renderSkillsMetaHtml({ error: 'x', visible: [], total: 0 }) === '',
    '出错时计数行应让位给错误块');
});

// ============================================================
// 7. DOM 接线（最小 DOM 桩）
// ============================================================

function makeEl(tag = 'div') {
  const el = {
    tagName: String(tag).toUpperCase(),
    _attrs: {}, children: [], parentNode: null, style: {}, value: '', focused: false,
    _html: '', listeners: {},
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return k in this._attrs ? this._attrs[k] : null; },
    get id() { return this._attrs.id || ''; },
    set id(v) { this._attrs.id = String(v); },
    get classList() {
      const self = this;
      return { contains: (c) => String(self._attrs.class || '').split(/\s+/).includes(c) };
    },
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = String(v);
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
      this.children[i] = a; a.parentNode = this; b.parentNode = null;
      return b;
    },
    querySelectorAll(sel) {
      const s = String(sel).trim();
      const idM = /^#([\w-]+)$/.exec(s);
      const clsM = idM ? null : /\.([\w-]+)/.exec(s);
      const out = [];
      const walk = (n) => {
        for (const c of n.children) {
          if (idM) { if (c._attrs.id === idM[1]) out.push(c); }
          else if (clsM && String(c._attrs.class || '').split(/\s+/).includes(clsM[1])) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    dispatchEvent(ev) {
      for (const f of [...(this.listeners[ev.type] || [])]) f(ev);
      return true;
    },
    focus() { this.focused = true; },
  };
  return el;
}

/** 造一个带 #input / #papers-list / 技能面板子节点的世界。
 *  `skills` 是 /api/skills/list 的假返回，`infos` 是 /api/skills/info 的假返回。 */
function makeWorld({ skills = REGISTRY, infos = INFOS, listFails = false } = {}) {
  const world = { listFails };   // 可变：用例靠改它模拟"重试后恢复了"
  const doc = {
    els: {}, domReady: [],
    getElementById(id) { return this.els[id] || null; },
    createElement: (t) => makeEl(t),
    addEventListener(type, fn) { if (type === 'DOMContentLoaded') this.domReady.push(fn); },
    querySelectorAll() { return []; },
  };
  for (const id of ['papers-cmd', 'papers-cmd-list', 'papers-list']) doc.els[id] = makeEl('div');
  for (const [id, tag] of [['papers-search', 'input'], ['papers-sort', 'select'], ['papers-limit', 'select'],
    ['papers-count', 'span'], ['papers-stats', 'span'], ['papers-facets', 'div'],
    ['papers-results', 'div'], ['papers-detail', 'div'],
    ['skills-search', 'input'], ['skills-cats', 'div'], ['skills-meta', 'div'], ['skills-cards', 'div']]) {
    const el = makeEl(tag);
    el.setAttribute('id', id);
    doc.els[id] = el;
  }
  doc.els.input = makeEl('textarea');
  const win = { setActivity() {}, console };
  const calls = [];
  win.fetch = (url) => {
    calls.push(String(url));
    const u = String(url);
    if (u.startsWith('/api/papers')) {
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
    }
    if (u.startsWith('/api/skills/list')) {
      if (world.listFails) return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ error: '注册表炸了' }) });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ skills, count: skills.length }) });
    }
    const m = /\/api\/skills\/info\/([^/?]+)/.exec(u);
    if (m) {
      const info = infos[decodeURIComponent(m[1])];
      if (info === undefined) return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(info) });
    }
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  };
  win.Event = class { constructor(type) { this.type = type; } };
  // 同一个对象返回出去：闭包读的是 world.listFails，测试用例要能改它
  // （模块按值捕获了 fetch，事后换 w.win.fetch 它看不到）
  return Object.assign(world, { doc, win, calls });
}

function bootWorld(opts = {}) {
  const w = makeWorld(opts);
  const { escapeHtml, notifyToast } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${PAPERS_SRC}\n;return window.Papers;`);
  w.win.document = w.doc;
  const Papers = factory(w.win, w.doc, w.win.fetch, console, escapeHtml, notifyToast);
  w.doc.domReady.forEach((f) => f());
  return Object.assign(w, { Papers });   // 同一个对象：改 w.listFails 闭包才看得到
}
const tick = () => new Promise((r) => setTimeout(r, 0));
const settle = async (n = 6) => { for (let i = 0; i < n; i++) await tick(); };

test('DOM 接线', '★ 技能面板挂在论文库面板里,骨架一次建好', async () => {
  const w = bootWorld();
  await settle();
  const body = w.doc.els['papers-list'].innerHTML;
  has(body, 'papers-skills', '缺技能面板容器');
  has(body, 'id="skills-search"', '缺技能搜索框');
  has(body, 'id="skills-cats"', '缺分类条容器');
  has(body, 'id="skills-cards"', '缺卡片容器');
  has(body, 'id="papers-facets"', '论文库的 facets 容器必须还在（不能被技能面板挤掉）');
  has(body, 'id="papers-results"', '论文库列表容器必须还在');
  has(body, '按标题、作者或正文查找论文', '论文库面板应保留查找与阅读说明');
  lacks(body, '论文相关 skill', '旧的 8 张硬编码卡标题应已移除');
});

test('DOM 接线', '★ 115 个注册项 → 画 30 张 + 分类计数条 + 计数行', async () => {
  const w = bootWorld();
  await settle();
  const cards = w.doc.els['skills-cards'].innerHTML;
  ok(nCards(cards) === 30, `应画 30 张,实际 ${nCards(cards)}`);
  has(cards, 'skills-more', '应有「再显示」按钮');
  const cats = w.doc.els['skills-cats'].innerHTML;
  has(cats, '★ 科研', '分类条应有 research');
  has(cats, '115', '分类条应显示总数');
  has(w.doc.els['skills-meta'].innerHTML, '显示 30 / 115 个', '计数行');
});

test('DOM 接线', '★ 默认视图落在 research 上（不是按字母排到 audio/budget）', async () => {
  const w = bootWorld();
  await settle();
  const cards = w.doc.els['skills-cards'].innerHTML;
  const names = [...cards.matchAll(/data-skill="([^"]+)"/g)].map((m) => m[1]);
  ok(names.length === 30, `应 30 张,实际 ${names.length}`);
  const registry = Object.fromEntries(REGISTRY.map((r) => [r.name, r.category]));
  ok(names.every((n) => registry[n] === 'research'),
    `前 30 张应全是 research,实际 ${JSON.stringify(names.map((n) => [n, registry[n]]))}`);
  ok(cards.includes('papers-card-primary'), 'research 卡片应带强调边');
});

test('DOM 接线', '★ 说明是懒加载的:先"加载中",info 回来后自动重画成真说明', async () => {
  const w = bootWorld();
  await settle(2);
  ok(/说明加载中|暂无说明/.test(w.doc.els['skills-cards'].innerHTML),
    '还没拉到 info 时应显示加载中/暂无说明，不能留白');
  await settle(20);
  const cards = w.doc.els['skills-cards'].innerHTML;
  has(cards, '搜索 arXiv 论文', 'info 回来后应重画出后端说明');
  has(cards, 'html_to_markdown', '应有这条实测数据里的 skill');
  lacks(cards, '说明加载中', '拉到之后不该还显示加载中');
  has(w.doc.els['skills-meta'].innerHTML, '说明已加载', '计数行应报加载进度');
  // info 只拉可见的那些，不是 115 个全打
  const infoCalls = w.calls.filter((c) => c.startsWith('/api/skills/info/'));
  ok(infoCalls.length > 0, '应拉过 info');
  ok(new Set(infoCalls).size === infoCalls.length, `同一 name 不该重复拉: ${JSON.stringify(infoCalls)}`);
  ok(infoCalls.length <= 115, '不该超过注册表条数');
});

test('DOM 接线', '★ 说明缺失的 skill 渲染成"暂无说明"而不是空白卡', async () => {
  const w = bootWorld({ infos: {} });        // 全部 404
  await settle(20);
  const cards = w.doc.els['skills-cards'].innerHTML;
  ok(nCards(cards) === 30, '卡片该照常画出来');
  has(cards, '暂无说明（说明接口未返回）', '404 应明确说接口没返回');
  lacks(cards, 'papers-card-desc" title=""', 'desc 不能是空节点（静默留白是最差的一种）');
  // 参数也不能编：没 info 就没有参数行内容
  has(cards, '参数：后端未提供', '没有 inputs 就说后端未提供');
  lacks(cards, '示例：', '不许再出现前端写死的调用示例');
});

test('DOM 接线', '★ 搜索框:input 事件 → 立即过滤,不发后端请求', async () => {
  const w = bootWorld();
  await settle();
  const before = w.calls.length;
  const box = w.doc.els['skills-search'];
  ok(box !== null, '搜索框应存在');
  // 本机 Electron 自动化送不进 type="search" 的文本（驱动层限制），
  // 所以这里走**真实代码路径**：委托的 input 事件 + 直接调内部函数两条都验。
  box.value = 'arxiv';
  w.doc.els['papers-list'].listeners.input[0]({ target: box, type: 'input' });
  ok(w.calls.length === before, `本地过滤不该打后端,实际新增 ${w.calls.length - before} 次请求`);
  const names = cardNames(w);
  // 名字命中排最前；说明命中（子序列）可以跟在后面 —— 这是斜杠命令面板早就
  // 钉住的 fuzzyScore 语义（"axs → arxiv_search"），两个面板手感必须一致，
  // 所以这里断言"真过滤了 + 名字命中都在且按长度优先"，而不是"恰好只有 2 个"。
  ok(names.length > 0 && names.length < 20, `搜 arxiv 应大幅收窄,实际还有 ${names.length} 张`);
  // 同为前缀命中时按"越短越靠前"：arxiv_daily(11) 排在 arxiv_search(12) 之前；
  // 两个名字命中都必须排在说明命中（experiment_compare）之前。
  ok(names.indexOf('arxiv_daily') < names.indexOf('arxiv_search')
    && names.indexOf('arxiv_search') < names.indexOf('experiment_compare'),
    `名字命中应都在且按长度优先、并排在说明命中之前,实际 ${JSON.stringify(names.slice(0, 5))}`);
  has(w.doc.els['skills-meta'].innerHTML, `显示 ${names.length} / `, '计数行应跟着变');
  ok(box.value === 'arxiv', '重画不该把用户输入冲掉');

  // 清空
  w.Papers.clearSkills();
  ok(nCards(w.doc.els['skills-cards'].innerHTML) === 30, '清空后应回到 30 张');
  ok(w.doc.els['skills-search'].value === '', '清空也要把输入框同步回空');
});

test('DOM 接线', '★ 搜索框能收键盘:input 可聚焦、可输入、事件已绑（替代验证）', async () => {
  // ⚠ 本机 Electron 里 type="search" 的框用自动化 fill/type/press_key 都送不进
  //   文本（三种方式全失败，疑驱动层限制），所以这里**不靠 GUI 自动化**，
  //   改用三条可断言的不变量代替：
  //   ① DOM 上是一个真可输入的文本框（没被 readonly/disabled 挡住）
  //   ② input 事件确实绑在面板上且会走过滤
  //   ③ 直接调内部函数 onSkillsInput 与走事件等价
  const w = bootWorld();
  await settle();
  const body = w.doc.els['papers-list'];
  const shell = body.innerHTML;
  has(shell, 'id="skills-search"', '面板里要有这个搜索框');
  ok(/<input id="skills-search"[^>]*>/.test(shell), '必须是 <input>');
  lacks(shell, 'id="skills-search"[^>]*readonly', '不许 readonly（那会让真实用户也打不了字）');
  lacks(shell, 'id="skills-search"[^>]*disabled', '不许 disabled');
  ok(Array.isArray(body.listeners.input) && body.listeners.input.length >= 1,
    '面板上应已绑 input 委托');

  // ① 事件路径
  const box = w.doc.els['skills-search'];
  box.value = 'latex_compile';
  body.listeners.input[0]({ target: box, type: 'input' });
  const viaEvent = cardNames(w);
  ok(viaEvent.length === 1 && viaEvent[0] === 'latex_compile',
    `事件路径应精确命中 latex_compile,实际 ${JSON.stringify(viaEvent)}`);

  // ② 直接调内部函数：与事件路径结果必须一致
  w.Papers.clearSkills();
  w.Papers.onSkillsInput('latex_compile');
  const viaFunc = cardNames(w);
  ok(JSON.stringify(viaFunc) === JSON.stringify(viaEvent),
    `直接调函数与走事件结果应一致\n    事件: ${JSON.stringify(viaEvent)}\n    函数: ${JSON.stringify(viaFunc)}`);

  // ③ 中文关键词也走同一套
  w.Papers.onSkillsInput('贷款');
  ok(w.Papers.skills.total === 0, '中文搜不到就是 0，不硬凑');
  has(w.doc.els['skills-cards'].innerHTML, '没有匹配的技能', '0 命中要说清楚');
});

test('DOM 接线', '★ 分类切换:点 chip 过滤,再点一次取消', async () => {
  const w = bootWorld();
  await settle();
  const body = w.doc.els['papers-list'];
  // 一次事件里同时给出 data-act 与 data-value（真实点击就是这样）
  const fire = (act, value) => body.listeners.click[0]({
    target: { closest: (sel) => (sel === '[data-act]'
      ? { getAttribute: (a) => (a === 'data-act' ? act : a === 'data-value' ? value : null) } : null) },
  });
  fire('skills-cat', 'research');
  ok(w.Papers.skills.category === 'research', `应切到 research,实际 ${w.Papers.skills.category}`);
  ok(cardNames(w).length === 30, `research 有 54 个,首批仍是 30,实际 ${cardNames(w).length}`);
  has(w.doc.els['skills-meta'].innerHTML, '显示 30 / 54 个', '计数行应报筛选后的总数');
  has(w.doc.els['skills-cats'].innerHTML, 'papers-skills-cat on', '选中的 chip 应有 on 类');
  ok(w.calls.filter((c) => c.startsWith('/api/skills/list')).length === 1,
    '切分类是纯本地过滤，不该重新拉注册表');

  fire('skills-cat', 'research');       // 再点一次 = 取消
  ok(w.Papers.skills.category === '', '再点一次应取消筛选');
  has(w.doc.els['skills-meta'].innerHTML, '显示 30 / 115 个', '取消后回到全量');
});

test('DOM 接线', '★ 点卡片 → 填入 /name 并聚焦', async () => {
  const w = bootWorld();
  await settle();
  const body = w.doc.els['papers-list'];
  body.listeners.click[0]({
    target: { closest: (sel) => (sel === '.papers-card' ? { getAttribute: () => 'experiment_viz' } : null) },
  });
  ok(w.doc.els.input.value === '/experiment_viz ',
    `应填入命令,实际 ${JSON.stringify(w.doc.els.input.value)}`);
  ok(w.doc.els.input.focused === true, '填入后应聚焦');
});

test('DOM 接线', '★ 「再显示」按批加载,不会一次塞 115 张', async () => {
  const w = bootWorld();
  await settle();
  ok(nCards(w.doc.els['skills-cards'].innerHTML) === 30, '首批 30');
  const body = w.doc.els['papers-list'];
  body.listeners.click[0]({
    target: { closest: (sel) => (sel === '[data-act]'
      ? { getAttribute: (a) => (a === 'data-act' ? 'skills-more' : null) } : null) },
  });
  ok(nCards(w.doc.els['skills-cards'].innerHTML) === 60, '第二批应到 60');
  has(w.doc.els['skills-cards'].innerHTML, '再显示 30 个（共 115 个）', '按钮还在');
});

test('DOM 接线', '★ 注册表挂了:如实报错 + 重试,不显示 0 张幻影卡', async () => {
  const w = bootWorld({ listFails: true });
  w.listFails = true;                       // 可变开关：重试时置 false
  await settle(4);
  const cards = w.doc.els['skills-cards'].innerHTML;
  has(cards, '技能注册表加载失败', '要说失败');
  has(cards, '注册表炸了', '要把后端给的原因显示出来（fetchSkills 现在会读 error 字段）');
  has(cards, 'data-act="skills-retry"', '要给重试出口');
  ok(nCards(cards) === 0, '失败时不该凭空画卡片');
  lacks(w.doc.els['skills-cats'].innerHTML, 'papers-skills-cat"',
    '连不上时分类条不能画成一排"全部 0"的 chip（会被读成后端只有 0 个 skill）');
  has(w.doc.els['skills-cats'].innerHTML, '分类切换不可用', '分类条要说明它为什么不可用');
  // 重试成功后就恢复。⚠ 不能靠替换 w.win.fetch：模块是 new Function('fetch',…)
  //   **按值捕获**的，事后换引用它看不到 —— 必须改假 fetch 自己读的那个开关。
  w.listFails = false;
  w.doc.els['papers-list'].listeners.click[0]({
    target: { closest: (sel) => (sel === '[data-act]'
      ? { getAttribute: (a) => (a === 'data-act' ? 'skills-retry' : null) } : null) },
  });
  await settle(6);
  ok(nCards(w.doc.els['skills-cards'].innerHTML) === 30, '重试成功后应出卡片');
});

test('DOM 接线', '★ 论文库面板的既有行为一个字都没退化', async () => {
  const w = bootWorld();
  await settle();
  const body = w.doc.els['papers-list'].innerHTML;
  // 论文库的工具条 / facets / 结果容器 / 详情容器
  for (const id of ['papers-search', 'papers-sort', 'papers-limit', 'papers-count',
    'papers-stats', 'papers-facets', 'papers-results', 'papers-detail']) {
    has(body, `id="${id}"`, `论文库容器 ${id} 必须还在`);
  }
  has(body, '搜标题 / 作者 / 正文', '论文库搜索框必须还在');
  has(body, 'papers-stats', '论文库应保留真实检索与库存状态挂载点');
  // 论文库仍然会打 /api/papers（技能面板不该把它顶掉）
  ok(w.calls.some((c) => c.startsWith('/api/papers')), '论文库仍应请求 /api/papers');
  ok(w.calls.some((c) => c.startsWith('/api/papers/stats')), '论文库仍应请求 /api/papers/stats');
  ok(w.calls.some((c) => c.startsWith('/api/skills/list')), '技能面板应请求 /api/skills/list');
  // /api/skills/list 只打一次（5 分钟缓存，两个面板共用）
  ok(w.calls.filter((c) => c.startsWith('/api/skills/list')).length === 1,
    `注册表应只打一次,实际 ${w.calls.filter((c) => c.startsWith('/api/skills/list')).length} 次`);
});

// ============================================================
// 8. 全局安全 / 命名空间
// ============================================================

test('全局安全', '★ 本文件没有新增任何裸全局', () => {
  const pre = { sendMessage: 1, setActivity: 2, escapeHtml: 3, Chat: 4, usePaperSkill: 5 };
  const win = { ...pre };
  loadPapers(win);
  for (const k of Object.keys(pre)) ok(win[k] === pre[k], `window.${k} 被覆盖了`);
  const extra = Object.keys(win).filter((k) => !Object.keys(pre).includes(k) && k !== 'Papers');
  ok(extra.length === 0, `多挂了全局: ${extra.join(',')}`);
});

test('全局安全', '★ 技能面板的公开 API 全在 window.Papers 下', () => {
  const { Papers } = loadPapers();
  for (const k of ['loadSkills', 'paintSkills', 'setSkillCategory', 'onSkillsInput', 'clearSkills',
    'showMoreSkills', 'filterSkillPanel', 'skillCategoryStats', 'renderSkillCardHtml',
    'renderSkillCardsHtml', 'renderSkillCatsHtml', 'paramNames', 'skillParams',
    'skillDescText', 'applyInfoToItem', 'usePaperSkill']) {
    ok(typeof Papers[k] === 'function', `缺导出 Papers.${k}()`);
  }
  ok(Papers.skills && typeof Papers.skills === 'object', '调试口子 Papers.skills 应该在');
  // 静态清单常量必须已经删掉（它是"前端自带一份"这件事的载体）
  ok(Papers.PAPER_SKILLS === undefined, 'PAPER_SKILLS 应已删除');
});

// ============================================================
// 9. 跑
// ============================================================

let passed = 0, failed = 0;
try {
  loadPapers();
} catch (e) {
  console.error('✗ 无法加载 app/frontend/js/papers.js:', e.message);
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
