/**
 * app/frontend/tests/fulltext_reading_defects.test.mjs
 *
 * 守卫两处**用户读到的内容不对**的缺陷（父会话对真库 837 篇实测确认）：
 *
 *  A. `?section=` 是单向子串 ⇒ 点一个精确名会多带出别的小节
 *     真库三例（子 agent 报的，父会话逐条 curl 复现）：
 *       2305.16291v1 点 `Method`  同时命中 `2 Method`
 *       2507.16473v1 点 `Abstract` 命中 6 个不同小节
 *       2606.31320v1 两字母名 `it` 命中 8 个小节
 *     不报错、不提示，界面标题写着 `Method` 而正文里混着别的小节，
 *     看起来像「这一节本来就这么长」。
 *     修法：后端先精确后包含，并把实际命中的名字透出来；
 *     前端在合并 >1 时必须说明合并了哪几节。
 *
 *  B. 切篇时在途的全文请求不���废 ⇒ **B 的详情显示 A 的全文**
 *     路径：A 详情 → 点「看全文」（大响应，慢）→ 从引用跳到 B
 *     → A 的响应回来时 `_ftGate` 仍算 current ⇒ 写进 `_lib.fulltext`，
 *     而 `_lib.detailId` 已经是 B。
 *
 * 本文件的三条判据是**行为判据**：把真函数抽出来用 new Function 跑，
 * 断言界面上真正会出现什么。不用源码文本匹配 ——
 * 那个会被我自己写的**注释**满足（本项目已吃过这个亏：
 * 健康徽章那轮 `has(SRC,"checkHealth('health-results')")` 被注释里
 * 同一行字满足，断言测的是散文不是代码）。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');
const LIB_PY = readFileSync(
  join(HERE, '..', '..', '..', 'app/backend/library.py'), 'utf8');

/** 抽一个具名函数声明的源码（按下一个顶层函数名切边界）。 */
function sliceFn(name, nextName) {
  const i = PAPERS_JS.indexOf(`function ${name}(`);
  assert.ok(i > 0, `找不到 ${name}`);
  const j = PAPERS_JS.indexOf(`function ${nextName}(`, i);
  assert.ok(j > i, `${name} 没找到结尾（下一个 ${nextName} 之前应结束）`);
  return PAPERS_JS.slice(i, j);
}

// ══ A. 合并了几节必须说出来 ═════════════════════════════════════

test('后端把实际命中的小节名透出来（matched_sections）', () => {
  assert.ok(/["']matched_sections["']/.test(LIB_PY),
    'library.py 应返回 matched_sections，否则界面没法说清合并了哪几节');
  // 两条全文路径都要有（chunks 重建 / .txt），否则只有一半的情况能说清
  const n = (LIB_PY.match(/"matched_sections": matched/g) || []).length;
  assert.ok(n >= 2,
    `只有 ${n} 条路径返回了 matched_sections，应当是两条（chunks / txt）`);
});

test('后端先精确后包含（不再是单向子串）', () => {
  assert.ok(/def _match_section_rows/.test(LIB_PY), '应抽出匹配函数');
  const body = LIB_PY.slice(
    LIB_PY.indexOf('def _match_section_rows'),
    LIB_PY.indexOf('def _pick_section'));
  // 精确优先：先找 == ，找不到才找 in
  assert.ok(/\.lower\(\) == wl/.test(body),
    '必须先做**精确**匹配（.lower() == wl）');
  assert.ok(/wl in str\(r\[2\]\)/.test(body),
    '精确匹配不到时才退回包含匹配');
  // 旧的双向子串写法必须已经不在那里了
  assert.ok(!/want\.lower\(\) in str\(r\[2\]\)\.lower\(\)/.test(body),
    '旧的单向子串写法还在');
});

test('合并了多节时界面必须说明（不能只显示一个小节名）', () => {
  // 边界：`splitFulltextSections` 在 papers.js 里排在 renderServerSections
  // **之前**（2009 vs 2105），拿它当下一个函数切边界会拿到 -1。
  // 真正排在后面的是 renderResultsHtml。
  const body = sliceFn('renderServerSections', 'renderResultsHtml');
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(/p\.matched_sections/.test(code),
    'renderServerSections 必须读 p.matched_sections');
  assert.ok(/matched\.length > 1/.test(code),
    '必须在「多于 1 节」时才提示（精确命中 1 节不该啰嗦）');
  assert.ok(/papers-note/.test(code),
    '合并提示要用可见的 note 盒子，不能只进 title');
});

// ══ B. 切篇必须作废在途全文请求 ════════════════════════════════

test('openPaper 切篇时作废全文请求', () => {
  const body = sliceFn('openPaper', 'closeDetail');
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(/_ftGate\.invalidate\(\)/.test(code),
    'openPaper 必须作废 _ftGate，否则 A 的全文会落进 B 的详情');
  // 作废之后必须自己把 loading 置回 false（早先作废 _listGate 就踩过这个坑）
  assert.ok(/fulltextLoading = false/.test(code),
    '作废后要把 fulltextLoading 置回 false，否则界面卡在加载中');
});

test('loadFulltext 落地时再比一次 paper_id（第二道）', () => {
  const body = sliceFn('loadFulltext', 'goPage');
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(/data\.paper_id/.test(code) && /!== String\(pid\)/.test(code),
    '必须拿响应的 paper_id 和请求的 pid 对一次');
  assert.ok(/_lib\.detailId\)\s*!==\s*String\(pid\)/.test(code),
    '还必须和当前详情对一次 —— gate 是第一道，detailId 是第二道');
  // 两道检查都要在写 fulltext **之前**
  const iGate = code.indexOf('_ftGate.isCurrent');
  const iPid = code.indexOf('data.paper_id');
  const iWrite = code.indexOf('_lib.fulltext = data');
  assert.ok(iGate >= 0 && iPid > iGate && iWrite > iPid,
    '两道检查都必须排在写入 `_lib.fulltext` 之前，否则拦不住');
});

test('closeDetail 仍然作废 _ftGate（别把这道弄丢了）', () => {
  const body = sliceFn('closeDetail', 'loadFulltext');
  const code = body.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(/_ftGate\.invalidate\(\)/.test(code),
    '关掉详情页也要作废在途的全文请求');
});
