/**
 * app/frontend/tests/fulltext_head_and_trunc_truth.test.mjs
 *
 * 守卫：**全文面板的标题与截断提示不许说错**。
 *
 * ## #1 标题不能恒写「全文」
 * 用户点任意小节 ⇒ `fulltextUrl(id, section)` 带 `?section=` ⇒
 * 后端 `library.py:1801` 的 `_pick_section(full, want, rows)` **把 `full`
 * 换成了那一节** ⇒ `:1808` 的 `chars` 是**节长**、`:1809` 的 `total_chars`
 * 也是节长。界面却写「全文（4000 字符）」。
 *
 * 危害不是「数字错了」，是**用户拿节长当篇幅**：据此判断这篇论文有多长、
 * 要不要读全文。而这一屏**没有任何地方给得出整篇总长**（后端在单节请求下
 * 已经把它换掉了）—— 实测 `全文共` / `整篇共` 在这条路径上根本不出现。
 *
 * ⚠ 所以能做的只是把标签**改准**，不是「顺便把总数也显示出来」。
 *   判据钉的也是这一条：节视图不许自称全文。
 *
 * ## #2 截断提示不许把人指到一个不存在的控件上
 * 原文链接只在 `if (d.url)` 时渲染（`papers.js` renderDetail），
 * 而 chunks 重建路径 `source_path: None`（`library.py:1813`）的论文
 * **可以没有 url**。原来那句无条件渲染「要读完整全文请打开上面的原文链接」
 * —— 一个**假出口**：界面上没有那个链接，用户只能卡住、或者以为 app 坏了。
 *
 * ## #3 摘录锚点不许显示成 `[object Object]`
 * `currentSectionLabel` 原来 `return sec || ''`，而 `sec` 是
 * `splitFulltextSections` 的**元素对象** `{title, level, body}`。
 * 消费方 `esc(String(sec))` ⇒ 锚点显示 `[object Object]`，
 * 并且 `body.section` 把这个字符串**存进库里** ⇒ 摘录锚错节且事后无法定位。
 *
 * ## ⚠ 本文件**不测投递**，别把它的绿读成「提示是对的」（2026-10-03 补）
 *
 * #2 那节的判据直接调 `truncNote(p, true/false)` ——
 * **布尔由测试手传**。它证明的是「措辞在给定答案下是对的」，
 * 完全没验 `hasFulltextLink(o)` 那个 `o.url` 是**怎么来的**。
 *
 * 代价当晚就兑现了：`renderFulltextHtml` 的 opts 里 `url` 来自
 * `String((o.detail && o.detail.url) || '')`，而 `o` 是 opts、
 * **从来没有 `detail` 键**（详情是位置参数 `d`）⇒ `o.detail` 恒 undefined
 * ⇒ `url` 恒 `''` ⇒ 提示恒走「没有原文链接」分支。
 * 同一屏上「打开原文 ↗」**在**，提示却说「…可在论文库里删掉它，改用文本版
 * PDF 重新导入」—— 实测 59 个前端文件里**0 条**能区分「修好」与「写死空串」。
 *
 * ⇒ 投递面由 `fulltext_trunc_link_delivery.test.mjs` 守（真 openPaper +
 *   可观察 DOM + 负控 + 变异 7/7）。两份合起来才是完整的守卫。
 *
 * 运行: node app/frontend/tests/fulltext_head_and_trunc_truth.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');
const P = loadPapersExports();

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start >= 0, '源码里找不到 ' + sig);
  let i = src.indexOf('{', start);
  let depth = 0, end = i;
  for (let j = i; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { end = j + 1; break; } }
  }
  return src.slice(start, end);
}

/** currentSectionLabel 依赖 splitFulltextSections 与 isSectionView，三个必须同一作用域。 */
const currentSectionLabel = new Function(
  cutFn(PAPERS_JS, 'function splitFulltextSections(') + '\n'
  + cutFn(PAPERS_JS, 'function isSectionView(') + '\n'
  + cutFn(PAPERS_JS, 'function currentSectionLabel(') + '\n'
  + 'return currentSectionLabel;')();

// ═════════════ 装置 ═════════════

test('三个被测函数都得导出', () => {
  assert.equal(typeof P.fulltextHeadLabel, 'function', 'fulltextHeadLabel 没导出');
  assert.equal(typeof P.truncNote, 'function', 'truncNote 没导出');
});

// ═════════════ #1 标题 ═════════════

test('整篇视图：照旧写「全文（N 字符）」', () => {
  const p = { chars: 590268, total_chars: 590268, text: 'x'.repeat(200000),
              section: null, matched_sections: [] };
  assert.equal(P.fulltextHeadLabel(p), '全文（590268 字符）');
});

test('单节视图：必须说「本节/该节」，不许自称全文', () => {
  /* 后端在 ?section= 请求下把 chars 换成了节长（library.py:1801→1808），
     所以 4000 是「3 Method 这一节」的长度。 */
  const p = { chars: 4000, total_chars: 4000, section: '3 Method',
              matched_sections: ['3 Method'], text: 'y'.repeat(4000) };
  const label = P.fulltextHeadLabel(p);
  assert.doesNotMatch(label, /^全文/, '节长被标成「全文」了：' + label);
  assert.match(label, /3 Method/, '没说清现在看的是哪一节：' + label);
  assert.match(label, /4000/, '数字要留着（用户仍需要知道屏幕上多少字）：' + label);
});

test('合并了多节：要报合并了几节，不能让长度看着像只有一节', () => {
  const p = { chars: 9000, section: 'Result', matched_sections: ['Result', '3.4 Sub'],
              text: 'z'.repeat(9000) };
  const label = P.fulltextHeadLabel(p);
  assert.match(label, /Result \+ 3\.4 Sub/, label);
  assert.match(label, /9000/);
});

test('「要整篇请回上一步」这句话不许出现在单节标题里', () => {
  const p = { chars: 4000, section: '3 Method', matched_sections: ['3 Method'], text: '' };
  const label = P.fulltextHeadLabel(p);
  assert.doesNotMatch(label, /整篇共|全文共/,
    '这一屏给不出整篇总长（后端已换成节长），标一个假总数比不标更坏：' + label);
});

test('缺字段时不许崩，也不许说「NaN 字符」', () => {
  for (const p of [{}, null, undefined, { section: 'A' }, { text: 'abcd' }]) {
    const label = P.fulltextHeadLabel(p);
    assert.equal(typeof label, 'string', JSON.stringify(p));
    assert.doesNotMatch(label, /NaN|undefined/, label);
  }
});

// ═════════════ #2 截断提示 ═════════════

test('有原文链接：才叫用户去点', () => {
  const p = { chars: 200000, total_chars: 590268, truncated: true };
  const note = P.truncNote(p, true);
  assert.match(note, /前 200000 字符/, note);
  assert.match(note, /全文共 590268 字符/, '总数要如实给：' + note);
  assert.match(note, /原文链接/, note);
});

test('没有原文链接 + 有小节：必须指向**同一屏的小节导航**', () => {
  /* 这是本次修复的核心。chunks 重建的论文可以没有 url，
     而那个链接在 `if (d.url)` 里才渲染 —— 提示却一直叫用户去点。 */
  const p = { chars: 200000, total_chars: 590268, truncated: true,
              sections: ['（前言）', '1 Introduction', '3 Method', 'References'] };
  const note = P.truncNote(p, false);
  assert.doesNotMatch(note, /打开上面的原文链接/,
    '界面上根本没有那个链接，这是假出口：' + note);
  assert.match(note, /没有原文链接/, '得说清为什么读不到：' + note);
  // ⚠⚠ 2026-10-04 重写这条断言。原来是：
  //     assert.match(note, /重新导入|删掉/, '得给能做的事：' + note)
  // 那个「动作白名单」里的**两个选项都是错的**，实测（2026-10-04）：
  //   ① 「删掉它」→ `grep -rn "DELETE" app/frontend/js/` 在论文面板**零命中**，
  //      `papers.js` 头部接口清单明写「**故意不给删除按钮**：无鉴权、不可逆、
  //      没有二次确认」。这是「把人指到不存在的控件」那一族，而且指的是
  //      **不可逆**操作。同族另一处是 `ee232e3` 修的「点『重新探测』」。
  //   ② 「改用文本版 PDF 重新导入」→ 治不了 200k **字符**上限。
  //      用户导入的就是 PDF，截断原因是长度，不是缺文本层。
  // ⇒ 断言要从「枚举动作」改成「**禁止假动作 + 要求指真动作**」。
  assert.doesNotMatch(note, /删掉|重新导入/,
    '★ 提示仍把人指到不存在的删除控件，或给出治不了字符上限的补救：' + note);
  assert.match(note, /小节/,
    '★ 没有链接但有小节时，唯一真实存在的下一步就是小节导航：' + note);
});

test('没有原文链接 + 一个小节都没有：如实说读不到，不许编动作', () => {
  // ⚠ 这一条是上一条的**另一半**，少了它就等于逼产品编一个动作出来。
  //   真库实测：3 篇论文没有 url（5d6b62a7 / 2f24f7fc / b38f3c06），
  //   它们现在都不到 200k ⇒ 这个组合当前**不可达**，
  //   但「截断 + 无链接 + 无小节」是一个合法的载荷形状（本地大 PDF 导入）。
  //   这个状态下**确实没有**可做的动作 —— 那就该这么说。
  const p = { chars: 200000, total_chars: 590268, truncated: true, sections: [] };
  const note = P.truncNote(p, false);
  assert.match(note, /没有原文链接/, note);
  assert.match(note, /读不到/, '真的一个出口都没有时要如实说：' + note);
  assert.doesNotMatch(note, /小节逐节读/,
    '没有小节却叫用户去点小节 —— 又是一个假出口：' + note);
  assert.doesNotMatch(note, /删掉|重新导入/,
    '★ 不许编一个不存在的动作来填补这句话：' + note);
});

test('截断时标题必须报**真长度**并标出已截断（不许把 200k 上限当篇幅）', () => {
  // ⚠⚠ 2026-10-04 修的**活**缺陷（真库 16/16 篇超长论文全部命中）。
  //   后端 `library.py:1872` 是 `chars: min(len(full), MAX_FULLTEXT_CHARS)`，
  //   `MAX_FULLTEXT_CHARS = 200_000` ⇒ 截断时 `chars` 是**上限**不是长度。
  //   原来标题无条件用它 ⇒ 同屏上：
  //     标题：全文（200000 字符）
  //     提示：⚠ 已截断：…全文共 590268 字符。
  //   用户先读标题 ⇒ 把 20 万当论文篇幅。2608.00133v1 真值 1,164,449 字，
  //   差 5.8 倍。
  const p = { chars: 200000, total_chars: 590268, truncated: true,
              text: 'x'.repeat(200000) };
  const label = P.fulltextHeadLabel(p);
  assert.doesNotMatch(label, /200000/,
    '★ 标题把 200k 上限当成了论文篇幅：' + label);
  assert.match(label, /590268/, '该报真长度：' + label);
  assert.match(label, /已截断/, '必须标出这是截断后的：' + label);
});

test('截断时若拿不到真长度：宁可不报数，也不把上限当长度', () => {
  // 「不知道」不能渲染成「200000」—— 那是一个**看起来精确的错数**。
  const label = P.fulltextHeadLabel({ chars: 200000, truncated: true });
  assert.doesNotMatch(label, /200000/, label);
  // ⚠ 原来第二条是 `assert.match(label, /长度未知|已截断/)`，
  //   变异「把 null 当长度报」（`String(null) + ' 字符'`）全绿 ——
  //   因为 truncated=true 时「已截断」本来就在，**或**里另一支满足就够了。
  //   ⇒ 拆成两条独立断言：真长度那条单独断，且**顺带禁掉 null/undefined**
  //   （`String(null)` 是 "null" 不是 "undefined"，只查后者会漏）。
  assert.match(label, /长度未知/, '拿不到真长度时要说「长度未知」：' + label);
  assert.doesNotMatch(label, /null|undefined|NaN/,
    '★ 把 null/NaN 当长度报出去了：' + label);
  assert.match(label, /已截断/, '仍然要标出这是截断后的：' + label);
});

test('没截断时标题照旧用 chars（不得被上面那条过度修正）', () => {
  // 反向对照：防「一律用 total_chars」把正常路径改坏。
  const p = { chars: 4000, total_chars: 4000, section: '3 Method',
              matched_sections: ['3 Method'], text: 'y'.repeat(4000) };
  const label = P.fulltextHeadLabel(p);
  assert.match(label, /4000 字符/, label);
  assert.doesNotMatch(label, /已截断/, '没截断却标了已截断：' + label);
});

test('截断数字不许丢（无论有没有链接，「只显示了一半」这件事必须说）', () => {
  for (const hasLink of [true, false]) {
    const note = P.truncNote({ chars: 200000, total_chars: 590268 }, hasLink);
    assert.match(note, /200000/, hasLink + ' → ' + note);
    assert.match(note, /590268/, hasLink + ' → ' + note);
  }
});

test('total_chars 缺失时退回 chars，不许渲染出 undefined', () => {
  const note = P.truncNote({ chars: 200000 }, true);
  assert.doesNotMatch(note, /undefined|NaN/, note);
  assert.match(note, /200000/);
});

// ═════════════ #3 摘录锚点 ═════════════

// ── 2026-10-03：锚点的**索引**必须对得上后端的小节表 ──────────────
//
// ⚠ 下面这三条之前**一条都没有**：既有的两条只喂 markdown
//   （`{fulltext: {markdown: md}}`），也就是让 `currentSectionLabel`
//   走前端 `splitFulltextSections` 那条**退回路径** ——
//   而真实库里后端**是**给 `fulltext.sections` 的，于是索引根本对不上。
//
// 真库 2305.16291v1 实测（5/5 全错）：
//   后端 sections（20 个）：（前言）/ 2 Method / 3 Experiments / …
//   前端 split（ 2 个）：开头（元信息）/ References
//     ftSection=0  真（前言）        锚点显示 开头（元信息）  ❌
//     ftSection=1  真 2 Method      锚点显示 References      ❌ 最恶劣
//     ftSection=2  真 3 Experiments 锚点显示（越界 ⇒ 空串）  ❌
//
// 后果不是「名字不好看」：摘录的 `body.section` 把它**存进库** ⇒
// 用户在「2 Method」记摘录，锚点写成 References，**永久归错节**。

test('锚点必须按后端 sections 取（索引与导航一致）', () => {
  // 真库形状：sections 是**字符串数组**，与 `ftSection` 一一对应
  // ⚠ 2026-10-07 补 `section` 字段，见下面那段总说明。
  const ft = {
    section: '2 Method',
    sections: ['（前言）', '2 Method', '3 Experiments', '5 Related work'],
    text: '水印行 1\n水印行 2\n\n# 目录\n- 2 Method\n- 3 Experiments\n',
  };
  assert.equal(currentSectionLabel({ fulltext: ft, ftSection: 1 }), '2 Method');
  assert.equal(currentSectionLabel({ fulltext: ft, ftSection: 2 }), '3 Experiments');
  assert.equal(currentSectionLabel({ fulltext: ft, ftSection: 0 }), '（前言）');
});

// ⚠⚠⚠ 2026-10-07：本文件下面**所有** `currentSectionLabel` 载荷都补了
// `section` 字段，原因为何（改既有判据，原地写明）：
//
// `currentSectionLabel` 现在先用 `isSectionView(o.fulltext)` 判定
// 「当前是不是节视图」，不是就返回空串 —— 因为**整篇视图下根本没有小节**，
// 而 `ftSection` 在整篇视图里是初值 `0`
// ⇒ 用户在整篇里从「3. Experiments」那段记摘录，锚点会被写成
//   **第 0 个小节的名字并落进 `notes.section`**，永久归错节。
//
// 而这些用例的**场景本来就是节视图**（它们自己的注释写着
// 「用户在「2 Method」记摘录」），只是载荷没写 `section` ——
// 后端在 `?section=` 请求下是会返回 `p.section` 的
// （`papers.js:4048` 的 `renderServerSections` 就在读它）。
// ⇒ 补上的是**本来就该有的字段**，不是给判据放水。
//
// ⚠ 顺带：第 19 条「越界必须返回空串」原来是因为**越界**而空，
//   补上 `section` 之后它才真的在测越界那条路。

test('整篇视图下锚点必须是空串（没有小节就不许编一个）', () => {
  // ⚠ 本条的**负控对偶**在 fulltext_fallback_truth.test.mjs 里；
  //   这里放一条是为了让本文件自己就能造出「节视图 / 整篇视图」两种状态
  //   —— 本文件末尾那条装置自检本来就要求它造得出来。
  const ft = {
    sections: ['（前言）', '2 Method', '3 Experiments'],
    text: '正文',
    // ⚠ **故意不给** `section` / `matched_sections` ⇒ 整篇视图
  };
  assert.strictEqual(currentSectionLabel({ fulltext: ft, ftSection: 0 }), '',
    '整篇视图下没有小节，锚点必须留空 —— 写成第 0 节的名字会落进 notes.section');
});

test('不得把造出来的「开头（元信息）」当成小节名露出去', () => {
  // 那个名字是 `splitFulltextSections` 给「标题之前那段」造的，原文里没有。
  // 真库实测那段内容是抓取水印（`Title: …` / `URL Source: …`）或
  // PDF 转出来的目录（`- 1 Introduction - 2 Method …`）。
  // 露出去等于宣称论文里有这么一节。
  const ft = {
    section: '1 Introduction',
    sections: ['（前言）', '2 Method'],
    text: 'Title: 某论文\nURL Source: https://example.org/x.full.pdf\n\n'
        + '# 1 Introduction\n\n正文。\n',
  };
  const label = currentSectionLabel({ fulltext: ft, ftSection: 0 });
  assert.doesNotMatch(String(label), /开头（元信息）/,
    '把造出来的占位名当小节名，且会存进摘录的 section：' + label);
});

test('负控_后端没给 sections 时仍走前端切分（老后端不能崩）', () => {
  // 退回路径不能被这一笔堵死：老后端只有 markdown。
  const md = '# 论文\n\n## 2 Method\n\n这是方法。\n\n## 3 Results\n\n这是结果。\n';
  const label = currentSectionLabel({ fulltext: { markdown: md, section: '3 Results' },
                                      ftSection: 1 });
  assert.match(String(label), /3 Results/, '老后端路径被这一笔堵死了：' + label);
});

test('后端 sections 为空数组时也走退回路径', () => {
  const md = '## 2 Method\n\n这是方法。\n';
  const label = currentSectionLabel({ fulltext: { markdown: md, sections: [],
                                                  section: '2 Method' },
                                      ftSection: 0 });
  assert.match(String(label), /2 Method/, label);
});

test('后端 sections 路径下越界必须返回空串，不许渲染出 undefined', () => {
  // ⚠ 这条是补一个**真实缺口**：变异「把 `String(backend[i] == null ? '' : backend[i])`
  //   简化成 `String(backend[i])`」时 rc=0 —— 不是守卫太松，是**根本没有断言
  //   覆盖后端路径的越界**（既有的越界那条测的是前端切分路径）。
  //   而 `String(undefined)` === 'undefined'，它会真的进界面、进 `body.section`。
  const ft = { section: '2 Method', sections: ['（前言）', '2 Method'], text: 'x' };
  const label = currentSectionLabel({ fulltext: ft, ftSection: 9 });
  assert.strictEqual(String(label), '',
    '越界时该是空串（没有锚点），实测：' + JSON.stringify(label));
  assert.doesNotMatch(String(label), /undefined|null/,
    '把「越界」渲染成了 undefined/null：' + label);
});

test('currentSectionLabel 返回小节**名**，不是小节对象', () => {
  const md = '# 论文\n\n## 2 Method\n\n这是方法。\n\n## 3 Results\n\n这是结果。\n';
  const label = currentSectionLabel({ fulltext: { markdown: md, section: '3 Results' },
                                      ftSection: 1 });
  assert.equal(typeof label, 'string', '返回的不是字符串：' + typeof label);
  assert.doesNotMatch(String(label), /\[object Object\]/,
    '锚点会显示成 [object Object]，且 body.section 会把它存进库：' + label);
  assert.match(String(label), /3 Results/);
});

test('小节名带 Markdown 标记时要剥干净（存进库的是给人看的名字）', () => {
  const md = '## 2.1 Attention Mechanism\n\n正文。\n';
  const label = currentSectionLabel({
    fulltext: { markdown: md, section: '2.1 Attention Mechanism' }, ftSection: 0 });
  assert.doesNotMatch(String(label), /\[object Object\]|^#/, String(label));
  assert.match(String(label), /Attention/);
});

test('没有全文 / 越界时返回空串，不许返回 undefined', () => {
  for (const o of [null, undefined, {}, { fulltext: null },
                   { fulltext: { markdown: '## A\n\nx' }, ftSection: 99 }]) {
    const label = currentSectionLabel(o);
    assert.equal(label, '', JSON.stringify(o) + ' → ' + String(label));
  }
});

// ═════════════ 装置自检 ═════════════

test('判据真能造出「节视图 / 整篇视图 / 有链接 / 无链接」四种状态', () => {
  /* 这四种正是三个缺陷各自的触发条件。造不出来的话，
     上面每一条都可能是恒红或恒绿，而结论看起来一样。 */
  assert.match(P.fulltextHeadLabel({ chars: 10, section: 'A', matched_sections: ['A'] }), /A/);
  assert.match(P.fulltextHeadLabel({ chars: 10, section: null, matched_sections: [] }),
    /^全文（10 字符）$/);
  assert.match(P.truncNote({ chars: 1, total_chars: 2 }, true), /原文链接/);
  /* ⚠ 否定句里也有「原文链接」四个字（「这篇**没有原文链接**」）——
     所以要查的是「有没有**叫用户去点**那个不存在的控件」，
     不是「有没有出现这四个字」。同一个坑本轮已经踩过两处了。 */
  assert.doesNotMatch(P.truncNote({ chars: 1, total_chars: 2 }, false), /打开上面的原文链接/);
  assert.match(currentSectionLabel({ fulltext: { markdown: '## A\n\nx', section: 'A' },
                                      ftSection: 0 }), /^A$/);
});
