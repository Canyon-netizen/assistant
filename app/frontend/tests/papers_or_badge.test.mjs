/**
 * app/frontend/tests/papers_or_badge.test.mjs
 *
 * 守卫：后端把结果标成 `match='or'`（词级 OR 口径）时，论文库列表
 *      与 BibTeX 导出**必须**显式说出来。
 *
 * ## 起因（2026-10-04 实测，真实库 837 篇 / 51958 块，只读副本）
 *
 * 用户在论文库搜索框打英文，走的是 `library._query_papers`：
 *
 *     查询                  实际表达式                        命中     旧档位
 *     graph neural network  "graph" OR "neural" OR "network"   796     exact
 *     attention mechanism   "attention" OR "mechanism"        689     exact
 *     dense retrieval       "dense" OR "retrieval"            464     exact
 *     large language model  "large" OR "language" OR "model"  836     exact
 *
 * 689 是「**含 attention 这个词**的论文」，不是「讲注意力机制的论文」。
 * 而同一个概念打中文走的是**短语**（`indexer/search.py`
 * `_fts_query_bridged` 的 docstring 里 689 vs 38 那组数就是为它准备的）：
 *
 *     注意力机制   ("注 意 力 机 制") OR ("attention mechanism")    38
 *
 * ⇒ 同一个概念因为**打字语言不同**给出 18 倍的结果集，
 *   而界面在两种情况下**都一个字都不显示**，`match` 字段原样传下去没人读。
 *
 * 这与既有的 `zh_bridge` / `relaxed` 两条提示是**同一族**：
 * 「我们悄悄替你做了一件事」必须说出来（项目规则第 2 条：改写必须可追溯）。
 *
 * ## 为什么「or」不能复用 relaxed 的文案
 *
 *     relaxed = 换了一条**更宽的检索路**（切块 + 前缀通配）
 *     or      = 同一条精确路，只是这批里**没有一篇同时含你打的全部词**
 *
 * 实测 `graph neural network` 796 篇里只有 33 篇真写了整串，
 * 差的那 763 篇只是各含一个词。混用文案会把两件不同的事说成一件，
 * 用户对标记的信任就没了 —— **标记一旦撒谎就没有价值**。
 *
 * ## 本文件能抓到什么
 *
 * 抄一份逻辑到测试里等于测抄件。这里把 `applyListData` /
 * `renderCountHtml` / `exportHeadText` 的**产品原文**抽出来
 * （`stripComments()` + 花括号配平），用真后端形态的 payload 跑端到端：
 *
 *     applyListData(payload) → renderCountHtml(_lib) → HTML
 *
 * 投递断在哪一步，HTML 上立刻看得见。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = join(HERE, '..', 'js', 'papers.js');
const CSS = join(HERE, '..', 'css', 'papers.css');
const LIBRARY_PY = join(HERE, '..', '..', 'backend', 'library.py');

const raw = readFileSync(PAPERS, 'utf8');
const libPy = readFileSync(LIBRARY_PY, 'utf8');
const css = readFileSync(CSS, 'utf8');

/** 去掉块注释与行注释 —— 判据必须落在**可执行代码**上，匹配注释等于没测。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(raw);

/** 从 `name` 处切出完整的 `{ ... }`（花括号配平），含定义头。 */
function fnBody(src, name) {
  const i = src.indexOf(name);
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  if (open < 0) return '';
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(i, j);
}

/** 抽产品里那个 `_lib` 状态字面量（只返回对象字面量本身，不带 `var _lib =`）。 */
function extractLibLiteral(src) {
  const i = src.indexOf('var _lib = {');
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(open, j);
}

const APPLY_SRC = fnBody(code, 'function applyListData(');
const RENDER_SRC = fnBody(code, 'function renderCountHtml(');
const LIB_LITERAL = extractLibLiteral(code);

const { escapeHtml } = getUtilExports();
const esc = escapeHtml;

function freshLib() {
  const num = (name) => {
    const m = code.match(new RegExp('var\\s+' + name + '\\s*=\\s*([^;]+);'));
    assert.ok(m, `产品源码里找不到 ${name}`);
    return Number(m[1].trim());
  };
  return new Function('FT_CHUNK_CHARS', 'FACET_TOP_N',
    'return (' + LIB_LITERAL + ');')(num('FT_CHUNK_CHARS'), num('FACET_TOP_N'));
}

const makeApply = (libRef) =>
  new Function('_lib', 'return (' + APPLY_SRC + ');')(libRef);
const renderCountHtml = new Function('esc', 'return (' + RENDER_SRC + ');')(esc);

/** 真库实测过的响应形态。`match` 换成 'or' 就是这次要治的那种。 */
function backendPayload(over = {}) {
  return Object.assign({
    status: 'ok',
    count: 5, limit: 20, offset: 0, total: 822,
    match: 'or',
    zh_bridge: null,
    degraded: false, degraded_reason: '',
    facets: { cats: {} },
    papers: Array.from({ length: 5 }, (_, i) => ({
      id: 'p' + i, title: 'Paper ' + i, year: 2024,
    })),
  }, over);
}

function runList(payload) {
  const lib = freshLib();
  makeApply(lib)(payload);
  return { lib, html: renderCountHtml(lib) };
}

function exportHeadText(payload) {
  const src = fnBody(code, 'function exportHeadText(');
  assert.ok(src, 'papers.js 里没有 exportHeadText');
  return new Function('payload', 'return (' + src + ')(payload);')(payload || {});
}

// ── 1. 断点本体：投递 ───────────────────────────────────────────

test('applyListData 必须把后端下发的 match 投递进状态（不是静默吞掉）', () => {
  const { lib } = runList(backendPayload());
  assert.strictEqual(lib.match, 'or',
    'applyListData 没有把 match 投递给状态 ⇒ 渲染器永远读到 undefined');
});

test('端到端：词级 OR 回退后计数行必须出现「≈ OR 匹配」', () => {
  const { html } = runList(backendPayload());
  assert.match(html, /papers-match-or/,
    '这 822 篇里没有一篇同时含用户打的全部词，界面却零解释 —— ' +
    '用户会以为这就是「讲 diffusion model controllability 的论文」');
  assert.match(html, /OR 匹配/);
});

test('OR 徽章必须把命中数说出来（N 篇），不是只挂一个符号', () => {
  const { html } = runList(backendPayload({ total: 796 }));
  // ⚠⚠ 必须断言数字出现在**徽章内部**。
  //   第一版写的是 `assert.match(html, /796/)` —— 计数行本来就有「共 796 篇」，
  //   于是把徽章里的 `+ total +` 整段删掉照样绿（变异 M13 实测逃掉）。
  //   同一个坑的家族：端到端断言「X 出现在最终文本里」之前，
  //   必须先问「X 是不是还在别处出现」。
  const badge = (html.match(/<span class="papers-match-or"[^>]*>([\s\S]*?)<\/span>/) || [])[1];
  assert.ok(badge, `没抽出徽章内容（HTML：${html}）`);
  assert.match(badge, /796/,
    `徽章里没有命中数：${badge} —— 用户不知道 796 里面只有 33 篇真写了整串`);
});

test('OR 徽章必须挂在 help 提示上（用户能点得到它什么意思）', () => {
  const { html } = runList(backendPayload());
  assert.match(html, /papers-match-or[^>]*title=/,
    '没有 title 就没人知道这批结果是「每个词分别命中」');
  // ⚠ 断言的是**语义要点**，不是逐字措辞：title 必须说清
  //   「这几个词没有被连在一起写」+「结果是分别命中的」。
  //   第一版把措辞钉成「没有…连在一起」，而产品文案写的是「没找到…连在一起」
  //   —— 断言猜措辞就变成赌运气，判据红红绿绿说明它量的不是语义。
  const title = (html.match(/class="papers-match-or" title="([^"]*)"/) || [])[1] || '';
  assert.match(title, /连在一起|写全/,
    `title 没有说清「这批论文没有把你这几个词连在一起写」。实际：${title}`);
  assert.match(title, /分别命中|每个词/,
    `title 没有说清「结果是每个词分别命中的」。实际：${title}`);
});

test('渲染器与样式两侧都还在（断的是投递，不是这两端）', () => {
  assert.match(code, /lib\.match\s*===\s*'or'/,
    'renderCountHtml 不再读 lib.match === \'or\'');
  // ⚠⚠ 必须按**选择器**匹配，不能用 `in` 子串。
  //   第一版写的是 `assert.match(css, /\.papers-match-or/)`，
  //   变异实测把类名改成 `.papers-match-or-DISABLED` 照样绿 ——
  //   子串还在，徽章已经彻底没有样式了。
  //   本仓库 `tests/repo_hygiene/test_search_match_wiring.py` 的 M7
  //   早就记过同一个坑（那里是 `.papers-match-relaxed-DISABLED`）。
  const sel = /^\.papers-match-or\s*\{/m;
  assert.ok(sel.test(css), 'papers.css 里没有 `.papers-match-or {` 选择器 —— 徽章画出来没样式');
  const block = css.slice(sel.exec(css).index).split('}', 1)[0];
  assert.match(block, /cursor:\s*help/,
    '没有 help 光标，title 提示就无从发现');
});

// ── 2. 精确口径**不该**出现这条提示（冤判的代价）──────────────
//    判据要写两半：只写「该显示的显示了」，「不该显示的也显示」照样绿。

test("match='exact'（短语命中）时不出现 OR 徽章", () => {
  const { html } = runList(backendPayload({ match: 'exact', total: 33 }));
  assert.doesNotMatch(html, /papers-match-or/,
    '这 33 篇真写了整串，标成 OR 是冤判 —— 标记一旦撒谎就没有价值');
});

test("match='relaxed' 不出现 OR 徽章（两条义务不能互相吞掉）", () => {
  const { html } = runList(backendPayload({ match: 'relaxed' }));
  assert.doesNotMatch(html, /papers-match-or/,
    'relaxed 是「换了一条更宽的检索路」，与 OR 口径是两件不同的事');
  assert.match(html, /papers-match-relaxed/, '放宽徽章被这次改动吞掉了');
});

test("match='or' 时 relaxed 徽章不出现（反向：不能两条一起挂）", () => {
  const { html } = runList(backendPayload({ match: 'or' }));
  assert.doesNotMatch(html, /papers-match-relaxed/,
    '这次没有换检索路，挂「已放宽」是谎报');
});

test('无查询（total=0）时计数行是「—」，不硬塞徽章', () => {
  const { html } = runList(backendPayload({ total: 0, count: 0, papers: [], match: null }));
  assert.strictEqual(html, '—');
});

test('老后端不认这一档时不炸（match 为空串 / 缺字段）', () => {
  for (const over of [{ match: '' }, { match: undefined }]) {
    const p = backendPayload(over);
    if (!('match' in over)) delete p.match;
    const { html } = runList(p);
    assert.doesNotMatch(html, /papers-match-or/,
      `match=${JSON.stringify(over.match)} 时不该显示 OR 徽章`);
  }
});

// ── 3. 三条提示互相独立（桥接 + OR 同时发生时两条都在）──────────

test('既桥接又 OR 时两条提示都在（都是「我们悄悄替你做了一件事」）', () => {
  const { html } = runList(backendPayload({ match: 'or', zh_bridge: '扩散模型' }));
  assert.match(html, /papers-match-or/, 'OR 徽章被桥接提示吞掉了');
  assert.match(html, /papers-zh-bridge/, '桥接徽章被 OR 徽章吞掉了');
});

// ── 4. BibTeX 导出同源义务 ──────────────────────────────────────
//    导出的 .bib 是要直接写进论文的，比界面上那行更要紧：
//    一份 822 篇的 .bib 看上去和一份 33 篇的毫无区别。

test('BibTeX 导出必须带上 OR 口径说明', () => {
  const head = exportHeadText({ count: 5, total: 822, match: 'or' });
  assert.match(head, /5 篇/);
  assert.match(head, /每个词分别命中/,
    '导出的是「每个词分别命中」的 5 篇，.bib 里不该毫无痕迹');
});

test('导出纯精确结果时不多说一个字', () => {
  const head = exportHeadText({ count: 5, total: 33, match: 'exact' });
  assert.match(head, /^5 篇$/, `不该带任何 OR/放宽措辞，实际：${head}`);
});

test('导出路径真的在调 exportHeadText（抽出来了却没接上 = 白抽）', () => {
  assert.match(code, /function\s+exportHeadText\s*\(/,
    'exportHeadText 没了 —— 导出那段的措辞义务又变回不可测');
  const fn = fnBody(code, 'async function exportBibtex(');
  assert.match(fn, /exportHeadText\(\s*payload\s*\)/,
    'exportBibtex 没有调 exportHeadText');
});

// ── 5. 后端契约没漂移 ───────────────────────────────────────────

test('后端仍会下发这一档（前端这条提示有源头）', () => {
  const fn = libPy.slice(libPy.indexOf('def list_papers'));
  assert.match(fn, /["']match["']\s*:\s*match/,
    '后端不再下发 match，前端这条提示会永远不触发');
});

test('后端确实产得出 "or" 这一档（不是前端凭空加的枚举）', () => {
  assert.match(libPy, /mode\s*=\s*"or"/,
    'library.py 里没有 mode = "or" —— 前端徽章永远不触发');
  assert.match(libPy, /is_word_level_or/,
    '后端没有用 is_word_level_or 判定口径 —— 又变成「有 OR 就算」');
});

// ── 判据自检：确保抽到的确实是产品源码，不是空壳 ───────────────

test('判据自检：被测函数都抽到了非空源码', () => {
  for (const [name, src] of
    [['applyListData', APPLY_SRC], ['renderCountHtml', RENDER_SRC]]) {
    assert.ok(src.length > 20 && src.includes('{'), `${name} 没抽到源码（判据会恒绿）`);
  }
  assert.equal(typeof esc, 'function', 'esc 未从 util.js 拿到');
  assert.ok(LIB_LITERAL.includes('match'), '_lib 字面量没抽到');
  assert.ok(fnBody(code, 'function exportHeadText('), 'exportHeadText 没抽到');
});
