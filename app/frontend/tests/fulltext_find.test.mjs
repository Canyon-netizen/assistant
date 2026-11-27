/**
 * app/frontend/tests/fulltext_find.test.mjs
 *
 * 全文内查找。**刻意放在前端做**：全文已经在正文里，
 * 后端一个参数都不用加 —— 少一处后端改动就少一处
 * 「新字段算出来了但没人读」的可能（本项目在这上面栽过多次）。
 *
 * 五个必须诚实的地方，都有判据：
 *  ① 搜的是**真正铺在屏幕上的那段**（`ftFindScope`，渲染时记下），
 *     不是 `p.text`。被 200k 截断或只渲染了前 N 字时，措辞必须带上
 *     「只搜了已显示的 N 字，全文共 M 字」。
 *  ② 0 命中就说 0 命中，不退回「大概没有」。
 *  ③ **不报「定位 N」**。把字符下标映射回 DOM 需要 DOM 遍历，
 *     而这版给的是「命中上下文」—— 位置与转义都能纯字符串地验。
 *     早先那版用 `scrollIntoView({block:'center'})` 冒充定位，
 *     探针实测它只收到这一项，滚的是整块居中，与第 N 个字符无关。
 *  ④ 换查询词时当前序号重置；↑↓ 首尾循环。
 *  ⑤ 中文输入法 composition 期间不报数（那时的 value 是半截拼音）。
 *
 * 判据是**行为判据**：把真函数切出来 new Function 跑。
 * 变异验证见 `.cache/mutate_ftfind.mjs`（15/15 判红）。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');
const CSS = readFileSync(join(HERE, '..', 'css/papers.css'), 'utf8');

function sliceFn(name, nextName) {
  const i = SRC.indexOf(`function ${name}(`);
  assert.ok(i > 0, `找不到 ${name}`);
  const j = SRC.indexOf(`function ${nextName}(`, i);
  assert.ok(j > i, `${name} 没找到结尾（下一个 ${nextName} 之前应结束）`);
  return SRC.slice(i, j);
}

/**
 * 跑真的查找实现。
 *
 * ⚠ `ftFindScope` 是这里的关键：搜索范围**由渲染时记下的 scope 决定**
 *   （`renderFulltextHtml` 在两条分支里各自写 `_lib.ftFindScope`）。
 *   早先那版是从 `p.text` 直接搜，于是本地 markdown 切分路径下
 *   「报的是全篇命中数、显示的是当前一节」—— 数和眼前的东西对不上。
 *   现在数的是**真正铺在屏幕上的那段字符串**，措辞按构造就不可能说谎。
 */

// ⚠ 惰性求值：若在模块顶层切一次，缺任一函数就会在 import 阶段崩，
//   整套用例一起消失 —— 那样「红」就分不清是哪个守卫在管。
let _findSrc = null;
function findSrc() {
  if (_findSrc == null) {
    _findSrc = [
      // ⚠ isSectionView 是 ftScopeLabel / ftFindScope 的**真依赖**（口径判据）。
      //   2026-10-04 漏切它 ⇒ 装置报 `isSectionView is not defined`。
      //   修法是把它**加进装置**，不是把产品里那句调用拿掉 ——
      //   拿掉就等于让截断文案退回「一律说全文」，那正是本轮要修的缺陷。
      sliceFn('isSectionView', 'fulltextHeadLabel'),
      sliceFn('ftEsc', 'ftFindSpans'),
      sliceFn('ftFindSpans', 'ftFindScope'),
      sliceFn('ftFindScope', 'ftFindStats'),      // 含 ftScopeLabel
      sliceFn('ftFindStats', 'ftFindContext'),
      sliceFn('ftFindContext', 'ftFindRender'),
      sliceFn('ftFindRender', 'ftFindStep'),
      sliceFn('ftFindStep', 'renderFulltextHtml'),
    ].join('\n');
  }
  return _findSrc;
}

function loadFind(fulltext, outNode, extra) {
  const src = findSrc()
    + '\nreturn { ftFindStats: ftFindStats, ftFindRender: ftFindRender,'
    + ' ftFindStep: ftFindStep, ftFindContext: ftFindContext, ftFindScope: ftFindScope };';
  const _lib = Object.assign({ fulltext }, extra || {});
  const fakeDoc = { querySelector: () => outNode };
  const fn = new Function('_lib', 'document', src);
  return { _lib, api: fn(_lib, fakeDoc) };
}

function outNode() {
  // innerHTML 与 textContent 的关系照抄真 DOM：写 innerHTML 会决定
  // textContent。不照抄的话，「结构对了但读者看到的字不对」这类问题
  // 会在测试里被放过去。
  let html = '', text = null;
  return {
    get textContent() { return text; },
    set textContent(v) { text = v == null ? '' : String(v); html = ''; },
    get innerHTML() { return html; },
    set innerHTML(v) {
      html = v == null ? '' : String(v);
      text = html.replace(/<[^>]*>/g, '');
    },
  };
}

/** scope 的默认形状：整篇都在屏幕上。 */
function scope(text, o) {
  return Object.assign({ text, rendered: text.length, total: text.length, label: '' }, o || {});
}

// ── 计数 ────────────────────────────────────────────────────────

test('数出全部命中（不区分大小写）', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('Transformer and transformer and TRANSFORMER') });
  const s = api.ftFindStats('transformer');
  assert.strictEqual(s.hits, 3, '大小写不同应当算同一批命中');
  assert.strictEqual(s.at, 0, '第一次命中的位置');
});

test('非重叠计数（aaaa 里的 aa 只算 2 处不是 3 处）', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('aaaa') });
  assert.strictEqual(api.ftFindStats('aa').hits, 2,
    '必须是**非重叠**计数；重叠会报出 3，看起来像有 3 处');
});

test('0 命中如实是 0，at 为 -1', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('graph neural network') });
  const s = api.ftFindStats('quantum');
  assert.strictEqual(s.hits, 0);
  assert.strictEqual(s.at, -1);
});

test('空查询不报数也不定位', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('abc') });
  for (const q of ['', '   ', null, undefined]) {
    const s = api.ftFindStats(q);
    assert.strictEqual(s.hits, 0, `${JSON.stringify(q)} 不该报命中`);
    assert.strictEqual(s.at, -1);
  }
});

test('scope 缺失 / text 为 null 时不抛', () => {
  for (const sc of [null, undefined, { text: null }, { text: undefined }]) {
    const { api } = loadFind({}, outNode(), { ftFindScope: sc });
    assert.strictEqual(api.ftFindStats('x').hits, 0, JSON.stringify(sc));
  }
  const { api } = loadFind(null, outNode());
  assert.strictEqual(api.ftFindStats('x').hits, 0, '连 fulltext 都没有也不能抛');
});

// ── ★ 搜索范围必须等于「真正铺在屏幕上的那段文字」 ────────────────

test('★ 本地 markdown 切分路径：报的是当前这一节的命中，不是全篇', () => {
  // 全篇 3 处，当前这一节只含 1 处。
  const full = 'intro mention\n\n# Method\nbody mention\n\n# Result\noutro mention';
  const section = 'body mention';
  const { api } = loadFind({ text: full }, outNode(), {
    ftFindScope: scope(section, { label: '只搜了这一节', total: full.length }),
  });
  assert.strictEqual(api.ftFindStats('mention').hits, 1,
    '屏幕上只有这一节，报 3 处会让人以为在眼前看到了 3 处');
});

test('★ scope 没记时退回 p.text（老载荷 / 异常路径不许崩）', () => {
  const { api } = loadFind({ text: 'a b a' }, outNode());
  assert.strictEqual(api.ftFindScope().text, 'a b a');
});

// ── 报数的措辞：不能说「搜了全文」 ───────────────────────────────

test('命中时只说命中数，不谎称搜了全文', () => {
  const out = outNode();
  const { api } = loadFind({}, out, { ftFindScope: scope('alpha beta alpha') });
  const s = api.ftFindRender('alpha');
  assert.strictEqual(s.hits, 2);
  assert.match(out.textContent, /2 处/);
  assert.doesNotMatch(out.textContent, /全文共/,
    '没截断时不提「全文共」，避免读者以为做了全文比对');
});

test('★ 被截断的论文必须说清只搜了已返回的部分', () => {
  const out = outNode();
  const t = 'x'.repeat(200000);
  const { api } = loadFind({}, out, {
    ftFindScope: scope(t, { rendered: 40000, total: 1144589, label: '只搜了已显示的 40000 字，全文共 1144589 字' }),
  });
  const s = api.ftFindRender('x');
  assert.strictEqual(s.hits, 200000);
  assert.match(out.textContent, /已显示的 40000 字/,
    `必须标明搜索范围：${out.textContent}`);
  assert.match(out.textContent, /全文共 1144589 字/,
    '必须说清全文有多大，否则读者会以为这就是全文');
});

test('单节视图要说清「只搜了这一节」', () => {
  const out = outNode();
  const { api } = loadFind({}, out, {
    ftFindScope: scope('method body', { label: '只搜了这一节' }),
  });
  api.ftFindRender('method');
  assert.match(out.textContent, /只搜了这一节/, out.textContent);
});

test('0 命中时显示「没有命中」，不留空', () => {
  const out = outNode();
  const { api } = loadFind({}, out, { ftFindScope: scope('abc') });
  api.ftFindRender('zzz');
  assert.match(out.textContent, /没有命中/, out.textContent);
});

test('清空查询把结果行清掉', () => {
  const out = outNode();
  const { api } = loadFind({}, out, { ftFindScope: scope('abc') });
  api.ftFindRender('a');
  assert.notStrictEqual(out.textContent, '');
  api.ftFindRender('');
  assert.strictEqual(out.textContent, '', '清空后不该留着一句「0 处」');
});

test('★ 截断措辞要真算出来，不能是测试自己喂进来的', () => {
  // 反例：早先那版所有用例都自带 label，于是只断言「label 被回显」——
  //   label 怎么来的完全没人管，把生成逻辑整段删掉照样全绿（变异 M9 抓到）。
  //   这条走**没有 _lib.ftFindScope** 的兜底分支，让措辞必须自己算。
  const t = 'x'.repeat(200000);
  const { api } = loadFind({ text: t, truncated: true, total_chars: 1144589 }, outNode());
  const label = api.ftFindScope().label;
  assert.match(label, /200000/, `兜底措辞必须带返回长度：${label}`);
  assert.match(label, /1144589/, `兜底措辞必须带全文长度：${label}`);
});

test('★ ftScopeLabel：已渲染 < 全文时必须说出来', () => {
  const src = sliceFn('isSectionView', 'fulltextHeadLabel')
    + sliceFn('ftScopeLabel', 'ftFindStats')
    + '\nreturn { ftScopeLabel: ftScopeLabel };';
  const f = new Function(src)().ftScopeLabel;
  assert.match(f('', 40000, 1144589), /只搜了已显示的 40000 字/);
  assert.match(f('', 40000, 1144589), /全文共 1144589 字/);
  assert.match(f('只搜了这一节', 40000, 1144589), /只搜了这一节/,
    '小节与截断同时成立时，两句都要说');
  assert.strictEqual(f('', 100, 100), '',
    '全都在屏幕上时不该多嘴说「只搜了…」');
});

// ── 2026-10-04 新增：节视图下 `total` 是**那一节**的长度 ──────────────
//
// 缺陷：`ftScopeLabel` 无条件写「全文共 N 字」，而 `total` 在生产里
//   是节视图下**那一节**的长度。子 agent 用生产函数实调拿到真值：
//     2608.10812v2 的 `E Full On-Policy Distillation Results` 节（172,439 字）
//     → 界面显示「只搜了已显示的 40000 字，全文共 172439 字」
//     → 而同一屏的 truncNote 早就正确地说「本节共 …」（共用 isSectionView）
//
// ⚠ 上面那条既有用例**照不到这个缺陷**，因为它传的 `total: 1144589`
//   是整篇长度 —— 夹具假设了「total 是全文长」，而生产里节视图下从来不是。
//   ⇒ 新增这一组必须**按生产**喂：节视图 + 节长。

test('★ 节视图下不能说「全文共」—— total 是那一节的长度', () => {
  const src = sliceFn('isSectionView', 'fulltextHeadLabel')
    + sliceFn('ftScopeLabel', 'ftFindStats')
    + '\nreturn { ftScopeLabel: ftScopeLabel, isSectionView: isSectionView };';
  const api = new Function(src)();

  // 真库实测值：2608.10812v2 的一节，172,439 字，屏幕上只铺前 40,000
  const SECT = 172439, SHOWN = 40000;
  const p = { section: 'E Full On-Policy Distillation Results' };
  assert.ok(api.isSectionView(p), '夹具自证：这确实是节视图');

  const out = api.ftScopeLabel('只搜了这一节', SHOWN, SECT, 'section');
  assert.match(out, /只搜了已显示的 40000 字/);
  assert.match(out, /本节共 172439 字/,
    `节视图下应说「本节共」：${out}`);
  assert.doesNotMatch(out, /全文共/,
    `节视图下说「全文共」是把节长说成篇长：${out}`);
});

test('★ matched_sections 命中也算节视图（不是只有 section 字段）', () => {
  // ⚠ isSectionView 认两种：p.section 非空 **或** matched_sections 非空。
  //   只测 p.section 那一支，matched_sections 退化时没人知道。
  const src = sliceFn('isSectionView', 'fulltextHeadLabel')
    + '\nreturn { isSectionView: isSectionView };';
  const isSectionView = new Function(src)().isSectionView;
  assert.strictEqual(isSectionView({ matched_sections: ['Introduction'] }), true);
  assert.strictEqual(isSectionView({ matched_sections: [] }), false);
  assert.strictEqual(isSectionView({}), false);
  assert.strictEqual(isSectionView(null), false);
});

test('★ 全文视图下「全文共」必须保留（别把这条也一起改掉）', () => {
  const src = sliceFn('isSectionView', 'fulltextHeadLabel')
    + sliceFn('ftScopeLabel', 'ftFindStats')
    + '\nreturn { ftScopeLabel: ftScopeLabel };';
  const f = new Function(src)().ftScopeLabel;
  const out = f('', 40000, 1144589, 'full');
  assert.match(out, /全文共 1144589 字/,
    `全文视图下应说「全文共」：${out}`);
});

test('★ 兜底分支也要分节/全文', () => {
  // 兜底分支（没记过 _lib.ftFindScope）原来同样写死「全文共」。
  for (const [p, want] of [
    [{ text: 'abc', truncated: true, total_chars: 99, section: 'Intro' }, /本节共 99 字/],
    [{ text: 'abc', truncated: true, total_chars: 99 }, /全文共 99 字/],
  ]) {
    const { api } = loadFind(p, outNode());
    const label = api.ftFindScope().label;
    assert.match(label, want, `兜底分支口径不对：${label}`);
  }
});

test('★ 兜底分支不说「已显示」——它并不知道屏幕上有多少', () => {
  const { api } = loadFind({ text: 'abc', truncated: true, total_chars: 99 }, outNode());
  const label = api.ftFindScope().label;
  assert.doesNotMatch(label, /已显示/,
    `没记 rendered 时说「已显示」是猜的：${label}`);
  assert.match(label, /本次返回的 3 字/);
});

// ── ★ ↑↓ 必须真的在命中之间跳 ───────────────────────────────────
//
// 这组守卫是补 2026-10-02 那个真 bug 的：早先一版 `ftFindStep` 写的是
// `_lib.ftFindAt = s.at`，而 `s.at` **恒等于第一处**，`dir` 只写进一个
// 从没人读的字段。于是 ↑ 和 ↓ 是同一个按钮，两次都停在 0 ——
// 探针实测：↓ 第 1 次 =0、↓ 第 2 次 =0、↑ 回退 =0。

function stepHarness(text, q, sc) {
  const out = outNode();
  const { _lib, api } = loadFind({}, out, { ftFindScope: sc || scope(text) });
  const inp = { value: q };
  const doc = {
    querySelector: (sel) =>
      sel === '[data-ftfind]' ? inp
        : sel === '[data-ftfind-out]' ? out
          : sel === '.papers-ft-body' ? { textContent: text, classList: { add() {}, remove() {} } }
            : null,
  };
  const fn = new Function('_lib', 'document', findSrc()
    + '\nreturn { ftFindStep: ftFindStep };');
  const step = fn(_lib, doc).ftFindStep;
  return { _lib, api, out, step };
}

test('★ ↓ 连续按会真的换到下一处', () => {
  const { _lib, step } = stepHarness('aaaa bbbb aaaa bbbb aaaa', 'aaaa');
  const seen = [];
  for (let i = 0; i < 3; i++) { step(1); seen.push(_lib.ftFindCur); }
  assert.deepStrictEqual(seen, [0, 1, 2],
    `三次 ↓ 应依次落在第 1/2/3 处，实际 ${JSON.stringify(seen)}`);
});

test('★ ↓ 到最后一处后回到第一处（循环，不卡死）', () => {
  const { _lib, step } = stepHarness('a a a', 'a');
  for (let i = 0; i < 4; i++) step(1);
  assert.strictEqual(_lib.ftFindCur, 0, '第 4 次 ↓ 应绕回第 1 处');
});

test('★ ↑ 能真的回退', () => {
  const { _lib, step } = stepHarness('a a a', 'a');
  step(1); step(1);
  assert.strictEqual(_lib.ftFindCur, 1);
  step(-1);
  assert.strictEqual(_lib.ftFindCur, 0, '↑ 应回到上一处');
});

test('★ 换查询词后当前序号重置，不沿用上一词的序号', () => {
  const text = 'a a a b b';
  const out = outNode();
  const { _lib, api } = loadFind({}, out, { ftFindScope: scope(text) });
  const inp = { value: 'a' };
  const doc = {
    querySelector: (sel) =>
      sel === '[data-ftfind]' ? inp
        : sel === '[data-ftfind-out]' ? out : null,
  };
  const fn = new Function('_lib', 'document', findSrc()
    + '\nreturn { ftFindStep: ftFindStep };');
  const step = fn(_lib, doc).ftFindStep;

  step(1); step(1);                       // 'a' 的第 2 处 → cur=1
  assert.strictEqual(_lib.ftFindCur, 1);
  inp.value = 'b';                        // 用户改了词
  step(1);                                // 第一次按 ↓ 应当落在 'b' 的第 1 处
  assert.strictEqual(_lib.ftFindCur, 0,
    `换词后应从第 1 处重新开始，实际 ${_lib.ftFindCur}`);
  assert.strictEqual(_lib.ftFindQ, 'b');
});

test('↑↓ 只在输入框有词时才动，空词不越界', () => {
  const { _lib, step } = stepHarness('abc', '');
  step(1);
  assert.ok(_lib.ftFindCur == null || _lib.ftFindCur === -1,
    `空查询不该留下当前序号，实际 ${_lib.ftFindCur}`);
});

// ── ★ 撤掉假的「定位 N + 整块居中」 ─────────────────────────────
//
// 早先一版报「定位 <字符下标>」并 `box.scrollIntoView({block:'center'})` ——
// 那滚的是**整个全文块**的居中，跟第 N 个字符没有任何关系：
// 探针实测 scrollIntoView 只收到 `{block:'center'}`，没有位置参数。
// 数字看着精确，滚动是随机的，比不滚更糟。

test('★ 不得再用「整块居中」冒充定位到第 N 个字符', () => {
  const step = sliceFn('ftFindStep', 'renderFulltextHtml');
  assert.doesNotMatch(step, /scrollIntoView/,
    'scrollIntoView 只能滚整块，滚不到「第 N 个字符」——这是假定位');
  assert.doesNotMatch(step, /定位/,
    '没有真定位就不许报「定位 N」：那个数字和实际滚动位置无关');
});

test('★ 给出真实可读的命中上下文（命中处被标出）', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('x'.repeat(300) + 'NEEDLE' + 'y'.repeat(300)) });
  const ctx = api.ftFindContext('needle', 300, 40);
  assert.match(ctx, /<mark[^>]*>NEEDLE<\/mark>/i,
    `命中处必须标出来，否则「3 处」对读的人毫无用处：${ctx}`);
  assert.ok(ctx.length < 300, `上下文要截断（实际 ${ctx.length} 字）`);
});

test('★ 上下文必须转义，不能把原文里的标签当 HTML 注进去', () => {
  const { api } = loadFind({}, outNode(), { ftFindScope: scope('<img src=x onerror=alert(1)> hit') });
  const ctx = api.ftFindContext('hit', 28, 60);
  assert.doesNotMatch(ctx, /<img/, `原文标签必须被转义：${ctx}`);
  assert.match(ctx, /&lt;img/);
});

test('★ 命中在还没显示的部分时，如实说「点继续显示」', () => {
  const t = 'y'.repeat(50000) + 'NEEDLE';           // 在 40000 之外
  const { out, step } = stepHarness(t, 'NEEDLE', scope(t, {
    rendered: 40000, total: t.length,
    label: '只搜了已显示的 40000 字，全文共 ' + t.length + ' 字',
  }));
  step(1);
  assert.match(out.textContent, /继续显示/, `应提示在未显示部分：${out.textContent}`);
});

test('★ 命中在已显示部分内时，不说「点继续显示」', () => {
  const t = 'NEEDLE' + 'y'.repeat(50000);
  const { out, step } = stepHarness(t, 'NEEDLE', scope(t, { rendered: 40000, total: t.length }));
  step(1);
  assert.doesNotMatch(out.textContent, /继续显示/,
    `命中就在眼前，不该让人去点「继续显示」：${out.textContent}`);
});

test('★ 当前序号与总数同时报出（第 k/N 处）', () => {
  const { _lib, step, out } = stepHarness('a a a', 'a');
  step(1);
  assert.match(out.textContent, /第 1\/3 处/, out.textContent);
  step(1);
  assert.match(out.textContent, /第 2\/3 处/, out.textContent);
});

// ── 接线 ────────────────────────────────────────────────────────

test('查找框与 ↑↓ 按钮真的渲染在全文头部', () => {
  const body = sliceFn('renderFulltextHtml', 'renderServerSections');
  assert.ok(/data-ftfind="1"/.test(body), '全文头部要有查找输入框');
  assert.ok(/data-act="ft-find-next"/.test(body) &&
            /data-act="ft-find-prev"/.test(body), '要有 ↑ / ↓ 按钮');
});

test('↑↓ 接到真实实现，且不重发 ?section=', () => {
  const click = SRC.slice(SRC.indexOf("if (a === 'skills-cat')"));
  assert.ok(/if \(a === 'ft-find-next'\)/.test(click), '委托里要接 ft-find-next');
  assert.ok(/if \(a === 'ft-find-prev'\)/.test(click), '委托里要接 ft-find-prev');
  const step = sliceFn('ftFindStep', 'renderFulltextHtml');
  assert.doesNotMatch(step, /loadFulltext\(/,
    '查找跳转不得重发 ?section=（那会把当前小节冲掉）');
});

test('★ 全文件只能有一个 onPanelInput（同名函数后者覆盖前者）', () => {
  // 2026-10-02 实测踩到的：加查找分支时新建了一个 `function onPanelInput`，
  // 而文件里本来就有一个。**后声明的覆盖先声明的**，于是新分支是死代码 ——
  // 而判据切的是第一个 onPanelInput，验的正是一具尸体，全绿。
  const n = (SRC.match(/^  function onPanelInput\(/gm) || []).length;
  assert.strictEqual(n, 1, `文件里有 ${n} 个 onPanelInput，后一个会盖掉前一个`);
});

test('输入事件真的接上活的那个 onPanelInput', () => {
  assert.ok(/addEventListener\('input', onPanelInput\)/.test(SRC),
    '必须监听 input —— click 委托不管打字');
  // 上一条已保证全文件只有一个 onPanelInput，所以这里切到的**就是**活的那个。
  // （正文里它的声明在注册语句之前，所以不能从 addEventListener 那行往后切。）
  const body = sliceFn('onPanelInput', 'onPanelChange');
  assert.ok(/data-ftfind/.test(body) && /ftFindRender/.test(body),
    '活的那个 onPanelInput 必须把查找框的输入送进 ftFindRender');
  assert.ok(/isComposing/.test(body),
    '中文输入法 composition 期间的 input 会带半截拼音，判据里必须挡掉');
});

test('★ input 监听器只注册一次', () => {
  // 2026-10-02 实测：面板初始化里连着写了两遍
  // `d.panelBody.addEventListener('input', onPanelInput);`，
  // 每次打字 ftFindRender 跑两遍。
  const n = (SRC.match(/addEventListener\('input', onPanelInput\)/g) || []).length;
  assert.strictEqual(n, 1, `input 监听器注册了 ${n} 次，应为 1 次`);
});

test('★ 两条渲染分支都记下 scope（否则措辞会说谎）', () => {
  const html = sliceFn('renderFulltextHtml', 'renderServerSections');
  const sec = sliceFn('renderServerSections', 'renderResultsHtml');
  for (const [name, body] of [['renderFulltextHtml', html], ['renderServerSections', sec]]) {
    assert.ok(/ftFindScope\s*=/.test(body),
      `${name} 必须写 _lib.ftFindScope，否则计数不知道搜的是哪一段`);
    assert.ok(/ftScopeLabel\(/.test(body),
      `${name} 的措辞要走 ftScopeLabel，别各写各的`);
  }
});

test('CSS 有查找框与命中上下文样式', () => {
  assert.ok(/\.papers-ft-find-input/.test(CSS), '缺查找框样式');
  assert.ok(/\.papers-ft-hit-ctx/.test(CSS), '缺命中上下文的 <mark> 样式');
});

test('★ 不留半截死样式', () => {
  // 假滚动那版给 `.papers-ft-body` 加了描边高亮；滚动撤掉后没人再
  // 加这个 class，留着就是一条会误导下一个人的注释。
  assert.doesNotMatch(CSS, /\.papers-ft-body\.papers-ft-hit\b/,
    '`.papers-ft-body.papers-ft-hit` 已经没有调用方了，应删干净');
  // ⚠ `(?!\w)` 不够：`-` 不是 \w，`papers-ft-hit-ctx` 会被误判成
  //   `papers-ft-hit`。连字符一并排除。
  assert.doesNotMatch(SRC, /papers-ft-hit(?![\w-])/,
    'JS 里也不该再引用已无调用方的 papers-ft-hit');
  assert.match(SRC, /papers-ft-hit-ctx/, '新的上下文高亮 class 要真在用');
});
