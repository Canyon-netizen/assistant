/**
 * app/frontend/tests/sources_spread_notice.test.mjs
 *
 * 守卫：来源卡必须如实说明这批引用**来自几篇论文**。
 *
 * ## 起因（2026-10-03 只读真库实测）
 *
 * 按论文去重之后，「4 条来源」在单篇问答里经常是**同一篇的 4 个段落**：
 *
 *     作用域模式（paper_id=2305.16291v1）问「它的实验设置是什么」
 *       → 4 段来源，unique_papers = **1**
 *
 * 用户按 [1][2][3][4] 去引用，心里默认是 4 篇不同的工作。
 * 科研场景里这个误解会直接变成「综述里引了 4 次同一篇」。
 *
 * ## ⚠ 为什么前端**自己从 sources 数组算**，而不是读后端的 `unique_papers`
 *
 * ① `local_search_status` 是 **SSE-only、不落盘**（chat.py:2156 只 yield，
 *    从不写进 `extra`）⇒ 走那条路的话，**重开历史会话时这句话就没了**。
 *    而 sources 是随消息落盘的。
 * ② 这里算的是**关于眼前这批卡片的事实**，不是对「当时意图」的推断。
 *    对比：从「来源只有 1 篇」反推「这是不是单篇作用域」是**错的** ——
 *    `AcoustoBots` 这种生僻专名，一次普通全库提问也只命中 1 篇。
 *    同一个可观测量，**描述它**是一回事，**拿它推意图**是另一回事。
 *
 * ## 判据形态
 *
 * 抽 `renderSourcesHtml` 的**产品原文**跑（`stripComments()` + 花括号配平），
 * 喂真实落盘形态的 sources，断言输出的 HTML。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { getUtilExports } from './helpers/load-util.mjs';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = join(HERE, '..', 'js', 'papers.js');
const CSS = join(HERE, '..', 'css', 'papers.css');

const raw = readFileSync(PAPERS, 'utf8');
const css = readFileSync(CSS, 'utf8');

/** 判据必须落在**可执行代码**上，匹配注释里的字面量等于没测。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(raw);

/** 从 `name` 处切出完整的 `{ ... }`（花括号配平）。name 必须带右括号。 */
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

const SRC = fnBody(code, 'function renderSourcesHtml(');
const { escapeHtml } = getUtilExports();
const esc = escapeHtml;

/** 自由变量：esc、Array/String/Number（全局）。 */
const render = new Function('esc', 'return (' + SRC + ');')(esc);

/** 一条落盘的来源（字段名照 `extra["sources"]` 的真实形态）。 */
function src(i, paperId, over = {}) {
  return Object.assign({
    n: i + 1, paper_id: paperId, chunk_id: `${paperId}#${i}`,
    title: `Paper ${paperId}`, title_en: `Paper ${paperId}`,
    section: 'Introduction', snippet: `snippet ${i}`, score: 10 - i,
    match: 'exact', source: 'fts', dropped_refs: 0,
  }, over);
}

const html = (list) => render(list);

// ── 1. 核心：同一篇的多个段落必须说出来 ──────────────────────────

test('单篇问答的 4 段来源必须说明「1 篇论文 · 4 段」', () => {
  const out = html([src(0, 'A'), src(1, 'A'), src(2, 'A'), src(3, 'A')]);
  assert.match(out, /papers-cites-spread/,
    '4 条来源全来自同一篇，界面却零解释 —— 用户会当成 4 篇不同的工作');
  assert.match(out, /1 篇论文 · 4 段/);
});

test('两篇混着时数字要如实（不是"1 篇"也不是"4 篇"）', () => {
  const out = html([src(0, 'A'), src(1, 'A'), src(2, 'B'), src(3, 'B')]);
  assert.match(out, /2 篇论文 · 4 段/);
});

test('每张卡都是不同论文时不加这句（纯噪音）', () => {
  const out = html([src(0, 'A'), src(1, 'B'), src(2, 'C'), src(3, 'D')]);
  assert.doesNotMatch(out, /papers-cites-spread/,
    '4 段本来就在 4 篇不同论文里，再写「4 篇论文 · 4 段」是废话');
});

test('一张卡时同样不加（1 篇 1 段，说了等于没说）', () => {
  assert.doesNotMatch(html([src(0, 'A')]), /papers-cites-spread/);
});

// ── 2. 边界：不能因为少一个 paper_id 就把数字说错 ───────────────

test('定位不到的来源不计入论文数（它连论文都不是）', () => {
  // 第 2 条既没 paper_id 也没 title —— 渲染器会画成「来源无法定位」。
  // 那种条目**不该**被算成"又一篇"，否则 2 篇会被报成 3 篇。
  const lost = { n: 2, paper_id: '', chunk_id: null, title: '', title_en: '',
                 section: '', snippet: '', score: null };
  const out = html([src(0, 'A'), lost, src(2, 'A')]);
  assert.match(out, /来源无法定位/, '丢的那条仍要照旧标出来');
  // 3 张卡、1 篇可定位论文、1 条定位不到 ⇒ 说"1 篇论文"但**不加**误导性的段数？
  assert.doesNotMatch(out, /2 篇论文/, '定位不到的条目被算成论文了');
});

test('全部定位不到时不加披露（每张卡已经各自说明了）', () => {
  const out = html([
    { n: 1, paper_id: '', title: '', title_en: '', chunk_id: null,
      section: '', snippet: '', score: null },
  ]);
  assert.doesNotMatch(out, /papers-cites-spread/);
  assert.match(out, /来源无法定位/);
});

test('空数组不崩，且不产出盒子', () => {
  assert.strictEqual(html([]), '');
  assert.strictEqual(html(null), '');
  assert.strictEqual(html(undefined), '');
});

// ── 3. 角标与卡片一个都不能少（这次加东西不许挤掉别的）─────────

test('披露不许挤掉任何一张来源卡或它的角标', () => {
  const list = [src(0, 'A'), src(1, 'A'), src(2, 'B'), src(3, 'B')];
  const out = html(list);
  // 4 张卡一个都不能少（这是本项目最不该含糊的一类含糊，见 papers.js:3008 注释）
  for (const s of list) {
    assert.ok(out.includes(`data-paper-id="${s.paper_id}"`),
      `少了一张 ${s.paper_id} 的卡`);
  }
  // 正文角标 [1]..[4] 必须都还在
  for (let i = 1; i <= 4; i++) {
    assert.ok(out.includes(`>[${i}]<`), `角标 [${i}] 没了`);
  }
});

test('披露里的数字要转义过（paper_id 不进文案，但 title 进）', () => {
  const out = html([src(0, '<img src=x onerror=alert(1)>'), src(1, '<img src=x onerror=alert(1)>')]);
  assert.doesNotMatch(out, /<img src=x/, '标题里的标签必须被转义');
  assert.match(out, /&lt;img/);
});

// ── 4. 样式在（断的不是渲染）────────────────────────────────────

test('papers-cites-spread 的样式存在', () => {
  // ⚠ 必须**锚定到左大括号**。第一版写 `/\.papers-cites-spread/`，
  //   变异把选择器改名成 `.papers-cites-spread-removed` 照样匹配 ⇒ 判据恒绿，
  //   而变异脚本正好在这里打不红（2026-10-03 实测）。
  //   这就是「正则没锚定 = 改名检测不到」的典型。
  assert.match(css, /\.papers-cites-spread\s*\{/,
    'papers.css 里没有 .papers-cites-spread —— 徽标裸奔在默认样式里');
  // 并且确认它不是被改名后的残骸
  assert.doesNotMatch(css, /\.papers-cites-spread-(?!\{)/,
    '选择器被改名了（.papers-cites-spread-xxx 之类）');
});

// ── 5. 判据自检 ────────────────────────────────────────────────

test('判据自检：抽到的确实是产品源码', () => {
  assert.ok(SRC.length > 200, `renderSourcesHtml 没抽到源码（判据会恒绿）：${SRC.length}`);
  assert.ok(SRC.includes('papers-cites'), '抽到的不是 renderSourcesHtml');
  assert.match(SRC, /data-role="sources"/);
});
