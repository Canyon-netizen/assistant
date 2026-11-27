#!/usr/bin/env node
// app/frontend/tests/source_match_label.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 SOURCE_MATCH_LABEL + 引用气泡渲染
//
// 为什么钉这个：2026-10-02 后端给 match 加了第三个取值 `diffuse`
// （逐字精确命中，但该词在全库泛用到没有指向性 —— 实测搜 "a" 精确路
// 命中 826/864 块，此前全部标成 "exact"）。
//
// 旧代码是三元表达式：
//     src.match === 'relaxed' ? '宽放命中（只命中部分词）' : src.match
// ⇒ `diffuse` 落进 else 分支，被**原样渲染成英文 "diffuse"**。
// 后端改对了、界面上看不出来 —— 正是「消费者写好了不代表字段通电」。
//
// 顺带钉住一个既有缺陷：旧代码把 `exact` 也原样渲染成英文 "exact"，
// 在中文界面上露内部枚举值。
//
// 运行：node app/frontend/tests/source_match_label.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');
const SRC = readFileSync(CHAT_JS, 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return SRC.slice(start, end);
}

// 从 chat.js 里抽出真实的标签表，而不是在测试里重抄一份 ——
// 重抄的话生产端改了就测不出来，正是本用例要防的。
function loadLabelTable() {
  const m = SRC.match(/const SOURCE_MATCH_LABEL\s*=\s*(\{[\s\S]*?\n\s*\});/);
  assert.ok(m, 'chat.js 里找不到 SOURCE_MATCH_LABEL');
  return new Function('return ' + m[1])();
}

const TABLE = loadLabelTable();

test('三个取值都有中文标签', () => {
  for (const k of ['exact', 'relaxed', 'diffuse']) {
    assert.ok(TABLE[k], '缺少 ' + k + ' 的标签');
    assert.ok(/[一-鿿]/.test(TABLE[k]),
      k + ' 的标签是纯英文：' + TABLE[k] + '（中文界面上不能露枚举值）');
  }
});

test('语义召回不会冒充关键词命中', () => {
  const rendered = renderText({ match: 'semantic', source: 'vector', score: 0.016,
    snippet: 'English source text' });
  assert.match(rendered, /语义召回/);
  assert.doesNotMatch(rendered, /宽放命中|精确命中/);
});

test('子问题选段显示候选关联并隐藏跨问句分数', () => {
  const out = renderMeta({ score_basis: 'question_coverage', question_indices: [1, 3],
    score: 0.97, match: 'semantic', source: 'vector' });
  assert.match(out, /子问题 1、3/);
  assert.match(out, /需核对/);
  assert.doesNotMatch(out, /0\.97|融合排序分|相似度/);
  assert.match(renderMeta({ score_basis: 'question_coverage', question_indices: [2],
    score: null, source: 'vector' }), /子问题 2/);
  assert.match(renderMeta({ score_basis: 'question_coverage', score: 0.017 }), /整句检索补充/);
});

test('不能退回三元表达式', () => {
  // 旧写法：只有 relaxed 特判，其余原样透出
  assert.ok(!/===\s*'relaxed'\s*\?/.test(SRC),
    "还有 src.match === 'relaxed' ? ... : ... 的三元表达式 —— " +
    'diffuse 会落进 else 被原样渲染');
});

test('diffuse 不许被渲染成英文枚举值', () => {
  const bits = [TABLE.diffuse];
  assert.ok(!/^diffuse$/.test(bits[0]));
  assert.ok(/无区分度|过于常见|没有指向性/.test(TABLE.diffuse),
    'diffuse 的标签要让用户看懂发生了什么：' + TABLE.diffuse);
});

// ── 端到端：真函数 + 真 payload ──
const FN = cutFn('function _showCitPopover');

function renderAll(srcObj) {
  const nodes = {
    '.cp-num': { textContent: '' },
    '.cp-title': { textContent: '' },
    '.cp-source-text': { textContent: '' },
    '.cp-abstract': { textContent: '' },
    '.cp-meta': { textContent: '' },
    '.cp-open': { hidden: true, dataset: {} },
  };
  // _showCitPopover 末尾要做定位（classList / getBoundingClientRect / style），
  // 与本用例要验的文案无关，但桩缺了它函数会抛 —— 那就变成在测桩而不是测产品。
  const pop = {
    querySelector(sel) { return nodes[sel]; },
    classList: { remove() {}, add() {} },
    style: {},
    getBoundingClientRect() { return { top: 0, bottom: 100, left: 0, width: 10, height: 10 }; },
  };
  const anchor = {
    __n: 1,
    getBoundingClientRect() { return { top: 0, bottom: 50, left: 0 }; },
  };
  const escapeHtml = s => String(s == null ? '' : s);
  const document = {
    createElement: () => ({ className: '', innerHTML: '', appendChild() {} }),
  };
  const windowStub = { scrollX: 0, scrollY: 0, innerWidth: 1200, innerHeight: 800 };
  const make = new Function(
    'escapeHtml', 'document', 'window', '_citationSource', '_ensureCitPopover',
    'SOURCE_MATCH_LABEL', 'scoreMeta', 'pdfTablePreview', 'return ' + FN);
  // ⚠ 2026-10-03：`_showCitPopover` 现在会调同级的纯函数 `scoreMeta`
  //   （引用弹窗的分数标签：原来写的是 `'相似度 ' + score`，而 score 其实是
  //   rrf_fuse 的名次分，不是相似度）。这个装置把那个函数**切出来单独
  //   eval**，所以不在参数表里的标识符会直接 ReferenceError。
  //   ⇒ 凡是这段代码新引用的同级纯函数，都要在这里一并提供 ——
  //   否则「装置失配」会伪装成「产品坏了」。
  //   ⚠ `cutFn` 返回的是**源码字符串**，要 new Function 求值成函数再传。
  //      传字符串的话参数表里是个 string，`scoreMeta(src)` 仍会炸 ——
  //      症状与「压根没传」一模一样，极易误判成产品问题。
  const scoreMetaFn = new Function('return ' + cutFn('function scoreMeta('))();
  make(escapeHtml, document, windowStub, () => srcObj, () => pop,
       TABLE, scoreMetaFn, new Function('return '+cutFn('function pdfTablePreview('))())(anchor, 1);
  // ⚠⚠ 2026-10-03：这里返回**两个节点**，不是只返回 `.cp-source-text`。
  //
  //   `_showCitPopover` 写两个地方：
  //     `.cp-source-text` ← bits   （英文原题 / 命中方式 / 小节名）
  //     `.cp-meta`        ← meta   （title_en / **scoreMeta** / dropped_refs）
  //   原来这个装置只返回前者 ⇒ **`scoreMeta` 的渲染从来没被本文件验过**。
  //   症状极像「修好了」：新加的「overview 不得渲染排序分 0」那一条，
  //   因为断言落在一个**装置压根没读**的节点上而恒绿。
  //
  //   ⇒ 这是本项目第 N 次「装置抓错节点 ⇒ 判据全绿而它测的是另一条」。
  //     与「夹具必须先证明自己走在出问题的代码路径上」同族。
  return {
    source: nodes['.cp-source-text'].textContent,   // bits
    meta: nodes['.cp-meta'].textContent,           // meta（含 scoreMeta）
  };
}

/** 只读 match 标签那条链（`.cp-source-text`）—— 既有断言用它。 */
function renderText(srcObj) {
  return renderAll(srcObj).source;
}

/** 读分数/英文原题/剔除统计那条链（`.cp-meta`）。 */
function renderMeta(srcObj) {
  return renderAll(srcObj).meta;
}

test('端到端_diffuse渲染成中文并带命中面', () => {
  const out = renderText({ paper_id: 'p1', match: 'diffuse', exact_hits: 826 });
  assert.ok(!/diffuse/.test(out), '英文枚举值漏到界面上了：' + out);
  assert.ok(/无区分度|过于常见/.test(out), out);
  assert.ok(/826/.test(out), '必须显示命中面，否则「无区分度」是玄学标签：' + out);
});

test('端到端_exact也渲染成中文', () => {
  const out = renderText({ paper_id: 'p1', match: 'exact' });
  assert.ok(!/exact/.test(out), '英文枚举值漏到界面上了：' + out);
  assert.ok(/精确命中/.test(out), out);
});

test('端到端_relaxed保持原有文案', () => {
  const out = renderText({ paper_id: 'p1', match: 'relaxed' });
  assert.ok(/宽放命中/.test(out), out);
  assert.ok(!/relaxed/.test(out), out);
});

test('未知取值不许把内部字段名露到界面上', () => {
  // ⚠ 2026-10-03 重写：**用例名与断言自相矛盾**。
  //
  //   用例名：「未知取值不崩也不**露内部字段**」
  //   旧断言：「未知值**原样显示是可接受的降级**（信息还在），但不能抛异常」
  //   ⇒ 名字说不露，断言接受露。而 `chat.js` 的注释本来就写着
  //     「会落进 else 分支被原样渲染成 "diffuse"，在中文界面上露出一个
  //       未翻译的英文枚举值」
  //     —— 它**描述了这个问题，然后把它当成了可接受的兜底**。
  //
  // ⇒ 按本意断言并加强：内部字段名不许出现在界面上，
  //   而且必须有兜底文案（不崩 ≠ 有话说）。
  const out = renderText({ paper_id: 'p1', match: 'brand_new_value' });
  assert.ok(typeof out === 'string' && out.length > 0);
  assert.ok(!/brand_new_value/.test(out),
    '内部字段名原样漏到界面上了：' + out);
  assert.ok(/其他命中方式/.test(out), '未知取值没有兜底文案：' + out);
});

// ── 2026-10-03：表里漏掉的两个取值（实测真库 2305.16291v1）─────────
//
// `match` 不是三态，**至少五态**：
//   exact / relaxed / diffuse        —— 关键词腿的命中方式
//   overview                         —— `PaperRetriever.paper_overview()`
//   references_section               —— `retrieve()` 里的参考文献小节腿
// 原来表里只有前三个 ⇒ 后两个落在兜底里，在中文界面上直接露出英文。
// 判据只测了前三个 ⇒ 那两个从未被覆盖。

test('overview 也必须有中文标签（此前落在兜底里露英文）', () => {
  const out = renderText({ paper_id: 'p1', match: 'overview' });
  assert.ok(!/overview/.test(out), '英文枚举值漏到界面上了：' + out);
  // ⚠ 2026-10-03 把锚点从 `/开篇原序/` 换成「命中了表里那一条」本身。
  //   旧锚点锚在**会被改写的措辞**上：文案一改就红，而红的原因
  //   （措辞调整）与这条用例要守的性质（不能落进兜底）无关。
  //   ⇒ 直接判「不是兜底文案」+「有中文标签」，守的是本意。
  assert.ok(!/其他命中方式/.test(out),
    'overview 落进兜底了 —— 表里没有这一项：' + out);
  assert.ok(/[一-龥]/.test(out), '没有中文标签：' + out);
  assert.ok(/开篇/.test(out), out);
});

// ── 2026-10-03：标签不得替系统编一个「用户做过的动作」──────────────
//
// 真库 scoped 精读实测（`retrieve_sources_detailed(..., paper_id=…)`）
// 打的是**同一个** `match=overview`，但分成两路：
//
//   「误差来源」     scoped_fallback  检索 0 命中 → 退回开篇
//   「结论是什么」   scoped_fallback  同上
//   「这篇讲了什么」 scoped_overview  开篇就是答案
//
// 旧标签写的是「按你问的『整篇』给的」⇒ 前两种用户**根本没问整篇**。
// 而同屏横幅（读得到 `scoped_fallback`）说的是：
//   「在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇」
// ⇒ 横幅对、弹窗错，且弹窗把原因推给了用户。
//
// 这条判据**不抄具体文案**，只守性质：标签里不得出现
// 「按你（问/说/要）的X」这种**断言用户行为**的句式。
const FABRICATED_USER_ACT = /按你(?:问|说|要|想)[^）)]*[）)]?/;

test('overview 标签不得断言用户「问了整篇」—— 那是系统自己的降级', () => {
  const out = renderText({ paper_id: 'p1', match: 'overview' });
  assert.ok(!FABRICATED_USER_ACT.test(out),
    '标签在替系统编一个用户没做过的动作：' + out);
  // 负控：这条正则必须真的抓得住旧文案，否则上面那条恒绿。
  // ⚠ 抄的是**性质**（「按你问…」这个句式），不是整句 ——
  //   抄整句的话，后人换个措辞把话绕回来，判据就跟着失效。
  assert.ok(FABRICATED_USER_ACT.test('开篇原序（按你问的「整篇」给的标题/摘要/引言）'),
    'FABRICATED_USER_ACT 抓不住旧文案 ⇒ 上面那条恒绿，装置废了');
});

test('overview 标签必须说清「不按问题定位」（否则与横幅自相矛盾）', () => {
  const out = renderText({ paper_id: 'p1', match: 'overview' });
  assert.ok(/不按问题定位|不按相关度|不按问题/.test(out),
    '没说不按问题定位 ⇒ 只说「开篇」，读者仍会以为这是匹配来的：' + out);
});

test('references_section 也必须有中文标签（此前落在兜底里露英文）', () => {
  const out = renderText({ paper_id: 'p1', match: 'references_section' });
  assert.ok(!/references_section/.test(out),
    '英文枚举值漏到界面上了：' + out);
  assert.ok(/参考文献小节/.test(out), out);
});

// ═════════════ abstract_only（2026-10-06）═════════════
//
// 后端 `_fts_meta()` 的 `meta_only` 通道：命中了 `papers_fts`、
// 但那篇论文**一条正文块都没有**（真库 2145/2931 篇）。
// 载荷是标题+摘要，`match='abstract_only'`。
//
// ⚠⚠ 这条不是「顺手补个翻译」：
//   `abstract_only` 不在标签表里 ⇒ 落到 `|| '其他命中方式'`
//   ⇒ 界面上写「其他命中方式」。
//   **那比不写更坏**：用户会以为这条引用与其它一样有正文支撑，
//   而真相是这篇论文**只到摘要**。而「只到摘要」本该是个
//   值得说的降级，不该被抹平成一句含糊话。

test('abstract_only 也必须有中文标签（此前落在「其他命中方式」里）', () => {
  const out = renderText({ paper_id: 'p1', match: 'abstract_only' });
  assert.ok(!/abstract_only/.test(out),
    '英文枚举值漏到界面上了：' + out);
  assert.ok(!/其他命中方式/.test(out),
    '仍落在兜底里 —— 用户看不出这条引用只到摘要：' + out);
});

test('abstract_only 的标签必须说清「只到摘要」这条边界', () => {
  const out = renderText({ paper_id: 'p1', match: 'abstract_only' });
  // ⚠ 必须出现「摘要」二字，且要说不**只是**普通的命中方式
  assert.ok(/摘要/.test(out), out);
  // ⚠⚠ 不得暗示它有正文支撑
  assert.ok(!/正文(命中|片段|段落)/.test(out),
    '标签暗示这条引用有正文支撑，而它的 chunk_id 就是 None：' + out);
});

test('abstract_only 的标签不得断言用户「点了全文」—— 那是用户没做过的动作', () => {
  // ⚠ 与 `overview` 那条同源：那是**系统自己的降级**，
  //   不能把原因推给用户（CLAUDE.md 反复治的那族）。
  const out = renderText({ paper_id: 'p1', match: 'abstract_only' });
  for (const blame of ['你选了', '你要求', '按你问的', '你打开']) {
    assert.ok(!out.includes(blame),
      `标签把系统降级推给用户了（命中「${blame}」）：${out}`);
  }
});

test('负控_普通命中方式不许被改成摘要文案（别把修复写过头）', () => {
  const out = renderText({ paper_id: 'p1', match: 'exact' });
  assert.ok(!/仅标题\/摘要/.test(out),
    '正文块结果被误标成「仅摘要」：' + out);
  assert.ok(/精确命中/.test(out), out);
});

test('overview 的 score=0 不得渲染成「排序分 0」', () => {
  // ⚠ 实测真库 2305.16291v1（`retrieve_sources_detailed('这篇讲了什么',
  //   paper_id='2305.16291v1')`）：
  //     来源: score=0.0  match='overview'  source='chunks'
  //     旧标签：'排序分 0.0（关键词检索；这是名次不是相似度）'
  //
  // **两处都是假的**：
  //   ① `paper_overview` 硬编码 `"score": 0.0` —— 那是「这条路径不排序」
  //     的占位值，写成「排序分 0」是把「没有这个量」说成「这个量是 0」；
  //   ② `source='chunks'` 说明它**根本没走关键词检索**（按小节直接取的），
  //     标签却写「关键词检索」。
  //
  // 走 `.cp-meta` 那条链（`scoreMeta` 渲染在**这里**，不在 `.cp-source-text`）。
  const out = renderMeta({ paper_id: 'p1', match: 'overview', score: 0.0,
                           source: 'chunks' });
  assert.ok(!/排序分\s*0/.test(out),
    '把「没有名次」说成「名次是 0」：' + out);
  assert.ok(!/关键词检索/.test(out),
    'overview 根本没走关键词检索，标签却这么说：' + out);
  // 夹具前提：这条必须真的渲染出了 scoreMeta 那句话，
  // 否则上面两条否定式会在「什么都没渲染」上恒绿。
  assert.ok(/不是按相关度/.test(out),
    'scoreMeta 压根没渲染 —— 装置抓错节点了，断言会恒绿：' + out);
});

test('负控_真名次路径照常渲染排序分（别把兜底写成一律不给分）', () => {
  // `references_section` 的 score 是 `1/(60+i)` 那套**有效名次**
  // （实测 0.016667 = 1/60），照常渲染就是诚实的 —— 不许被一起改掉。
  const out = renderMeta({ paper_id: 'p1', match: 'references_section',
                           score: 0.016667, source: 'fts+ref' });
  assert.ok(/0\.016667/.test(out),
    '有效名次被当成「没有名次」抹掉了：' + out);
});

test('exact_hits 只在 diffuse 时出现', () => {
  const d = renderText({ paper_id: 'p1', match: 'diffuse', exact_hits: 5 });
  const e = renderText({ paper_id: 'p1', match: 'exact', exact_hits: 5 });
  assert.ok(/5/.test(d), 'diffuse 必须显示命中面');
  assert.ok(!/5 块/.test(e), 'exact 不该显示命中面（它本来就是精确的）：' + e);
});

// ── 2026-10-03：命中面的**作用域**必须说清楚 ─────────────────────
//
// `exact_hits` 在 indexer/search.py 里是**查询级**的：
//     exact_hits, exact_limit = self._exact_match_facts(query)   # 算一次
//     for r in top:
//         r["exact_hits"] = exact_hits                            # 每行同一份
//
// 而这一行文案是挂在**单条来源**下面的（一条来源 = 一个块）。
// 旧文案「精确命中 38641 块」（实测搜 "a" 的真值）读起来像
// "这一篇命中了 38641 块"。数字不是假的，**说的是谁没说清** ——
// 这和本项目已修的 4 个「端点能通 ≠ 有人在看」是同一族：
// 载荷正确，投递位置让它说了假话。

test('命中面必须标注是本次查询的范围而不是这一条来源', () => {
  const out = renderText({ paper_id: 'p1', match: 'diffuse', exact_hits: 38641 });
  assert.ok(/38641/.test(out), '数字本身必须留着（它是「该换词了」的量化依据）：' + out);
  assert.ok(/全库|本次查询|本次检索/.test(out),
    '命中面挂在单条来源下面，不说范围会被读成「这一篇命中 N 块」：' + out);
  // 反向：不能只留一个孤零零的「精确命中 N 块」——那正是旧文案
  assert.ok(!/^[\s\S]*?·\s*精确命中\s*\d+\s*块/.test(out),
    '「精确命中 N 块」单独出现即失去作用域：' + out);
});

// ── 2026-10-03：`source` 也要中文，而且 `chunks` 不是一次检索 ─────
//
// 原来这一行是 `bits.push('检索：' + String(src.source));`：
//   ① **6 个英文枚举直接露到中文界面**。而**紧接的下一段**给 `match`
//      建了 SOURCE_MATCH_LABEL 中文表 —— 同一个函数里一半翻译一半不译，
//      这几条是当年补 `match` 时漏掉的。
//   ② `chunks` **不是一条检索腿**：`indexer/search.py:2202`
//      `paper_overview()` 硬编码 `"source": "chunks"`，而那个函数是
//      `SELECT … FROM chunks WHERE paper_id = ? ORDER BY seq`
//      —— **全程没有 query 参数**。写「检索：chunks」等于宣称发生过
//      一次叫 chunks 的检索（与 search.py:2001-2006 同病）。
//   `srcs` 是 `"+".join(srcs)`（search.py:2038），所以要按 `+` 拆开逐条译。
//
// ⚠ 下面这 4 条**刻意并进本文件**而不是另开一个：
//   `_showCitPopover` 的 eval 装置（popover 桩、classList、定位回退）
//   本文件已经有一份能跑通的；另开文件重造一份更薄的桩只会得到
//   `Cannot set properties of undefined` 这种**与产品无关**的假红。
// ── ① source：英文枚举 + 把 chunks 说成检索 ───────────────────

test('source 的六个取值都不得露英文枚举', () => {
  for (const leg of ['vector', 'fts', 'meta', 'ref', 'no_leg', 'chunks']) {
    const out = renderText({ paper_id: 'p1', match: 'exact', source: leg });
    assert.ok(!new RegExp('\\b' + leg + '\\b').test(out),
      `检索腿「${leg}」原样漏到中文界面上了：${out}`);
    assert.ok(/[一-龥]/.test(out), `腿「${leg}」没有中文标签：${out}`);
  }
});

test('chunks 不得被说成一次检索（paper_overview 全程没有 query）', () => {
  const out = renderText({ paper_id: 'p1', match: 'overview', source: 'chunks' });
  assert.ok(!/检索腿?[:：]/.test(out),
    '把 paper_overview 说成了一次检索：' + out);
  // ⚠⚠ 这一条第一版写的是 `/开篇/` —— 而本用例传的是 `match:'overview'`，
  //   `SOURCE_MATCH_LABEL.overview` 本身就含「开篇」⇒ 变异把 **source 标签**
  //   整个换掉，这条仍然绿。**断言落到了另一个字段的文本上。**
  //   ⇒ 必须锚到 source 标签**特有**的措辞（「按小节取的」）。
  assert.ok(/按小节取/.test(out),
    'source 标签没说清它是按小节直接取的：' + out);
});

test('真实检索腿仍必须声明自己是检索腿（不得把 ① 修过头）', () => {
  for (const leg of ['vector', 'fts', 'meta', 'ref']) {
    const out = renderText({ paper_id: 'p1', match: 'exact', source: leg });
    assert.ok(/检索/.test(out), `腿「${leg}」没被说成检索腿：${out}`);
  }
});

test('多腿（vector+fts）必须逐条翻译，不得整串漏出', () => {
  const out = renderText({ paper_id: 'p1', match: 'exact', source: 'vector+fts' });
  assert.ok(!/vector/.test(out) && !/fts/.test(out), '整串英文漏出去了：' + out);
  assert.ok(/、/.test(out), '两条腿之间没有分隔：' + out);
});



test('参数引用显示原文候选与适用条件而不显示分数', () => {
  const src = { paper_id:'p1', match:'parameter', source:'parameter',
    parameter_keys:['N','K'], score_basis:'question_coverage', score:0.99 };
  assert.match(renderText(src), /参数原文/);
  assert.doesNotMatch(renderText(src), /未登记|相似度/);
  assert.match(renderMeta(src), /N、K/);
  assert.match(renderMeta(src), /默认值及适用条件/);
  assert.doesNotMatch(renderMeta(src), /0\.99|正确率/);
});

test('摘要笔记来源不冒充核实正文', () => {
  assert.match(renderMeta({evidence_origin:'summary_or_note', score_basis:'question_coverage',
    question_indices:[1]}), /不能代替已核实正文/);
});


test('自然语言参数显示明确阶段和附录恢复边界', () => {
  const meta=renderMeta({parameter_keys:['batch_size','learning_rate'],
    parameter_conditions:[{key:'batch_size',stage:'pretraining'},{key:'learning_rate',stage:'fine_tuning'}],
    parameter_section_boundary:{reason:'explicit_appendix_after_reference_label'},score:0.99});
  assert.match(meta,/原文候选/);
  assert.match(meta,/batch_size\/预训练/);
  assert.match(meta,/learning_rate\/微调/);
  assert.match(meta,/原块标为参考文献/);
  assert.doesNotMatch(meta,/0.99|正确率|默认参数已确认/);
});


test('概述局限候选的真实弹窗不冒充开篇', () => {
  const rendered = renderText({ source: 'chunks', match: 'structure', score: null,
    score_basis: 'overview_allocation', overview_role: 'limitations', snippet: 'Original limitations.' });
  assert.match(rendered, /来源：论文结构选段/);
  assert.match(rendered, /论文结构原文候选/);
  assert.doesNotMatch(rendered, /开篇（按小节取的/);
});


test('模拟参数引用弹窗使用科研名称并保留未知符号',()=>{
  const meta=renderMeta({parameter_keys:['agent_count','task_steps','arena_dimensions',
    'maximum_speed','tracking_probability','N','__proto__'],score:0.99});
  assert.match(meta,/智能体数量、任务步数、场地尺寸、最大速度、追踪概率、N、__proto__/);
  assert.match(meta,/原文候选|适用条件/);
  assert.doesNotMatch(meta,/agent_count|task_steps|0.99|正确率/);
});


test('验证范围引用的真实标签说明完成状态并保留陈旧相关工作边界',()=>{
 const src={score_basis:'validation_scope',study_role:'validation_scope',score:null,match:'structure',source:'chunks',study_section_boundary:{reason:'literal_study_after_stale_related_label'},snippet:'Original pending-policy and interface-test wording.'};
 const meta=renderMeta(src);assert.match(meta,/验证对象与完成状态原文候选/);
 assert.match(meta,/占位或计划仍需核对/);assert.match(meta,/原块标为相关工作/);
 assert.doesNotMatch(meta,/参考文献|已完成验证|正确率/);
 const popup=renderAll(src);assert.match(popup.meta,/验证对象与完成状态/);
 assert.match(popup.source,/验证范围正文选段/);assert.doesNotMatch(popup.source,/开篇|概述选段/);
});


test('外部范围补证引用有独立计划完成标签',()=>{
 const all=renderAll({score_basis:'validation_scope',study_role:'external_validation_scope',score:null,source:'chunks',match:'structure',snippet:'Planned external evaluation.'});
 assert.match(all.meta,/外部验证范围原文候选/);
 assert.match(all.meta,/计划\/完成仍需核对/);
 assert.match(all.source,/验证范围正文选段/);assert.doesNotMatch(all.source,/开篇/);
});
