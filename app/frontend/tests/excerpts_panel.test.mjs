/**
 * app/frontend/tests/excerpts_panel.test.mjs
 *
 * 守卫：**摘录面板不许把「查不到」说成「已删除」**。
 *
 * 背景（2026-10-03）
 * ------------------
 * 论文阅读闭环的最后一环此前三层同时为零：记笔记没有锚点字段、
 * `/api/memory/notes` 只有 POST 没有 GET（只写不读）、前端零调用方。
 * 后端补齐后（`GET /api/memory/notes?paper_id=`），摘录面板是这个闭环
 * 唯一能把「读到哪里—记下什么—下次回到哪里」串起来的界面。
 *
 * ## 这个面板最容易出的错
 *
 * 后端返回的 `paper_exists` 是**三态**：
 *
 *     true   论文在库里
 *     false  论文**不在**库里（被删了 / 从没导入）
 *     null   **查不到**（论文库读取失败、路径不对、没初始化）
 *
 * `null` 是**故障**，不是否定结论。把它渲染成「原论文已删除」，
 * 用户会以为自己的摘录白记了 ⇒ 删掉重记。
 * 「不可逆地误导 + 诱导用户销毁自己的数据」，比报个错糟糕得多。
 * 而把 `null` 写成 `false` 是一个**看起来更整洁**的代码（三态塌两态），
 * 所以判据专门盯它。
 *
 * ## 怎么验
 * `excerptListHtml` 是纯函数（不碰 DOM、不读 _lib），所以本文件用
 * **共享装置 `_load_papers.mjs`**（`node:vm` + 最小 shim **真执行**
 * `papers.js`），直接喂真实输入看真实输出，而不是对源码做正则匹配。
 * 接线部分（状态重置、保存、按钮）仍用源码断言 ——
 * 那些是真的要靠人点，本文件只保证它们**存在且形状对**。
 *
 * ## ⚠ 本文件**不测投递**，别把它的绿读成「摘录能用」（2026-10-03 补）
 *
 * 上面那句「只保证它们存在且形状对」有具体代价，当晚就兑现了：
 * 变异把 `renderDetailHtml` 末尾的 `renderExcerptPanel(o)` 换成
 * `renderExcerptPanel({})`（**投递彻底掐断**）时，本文件 **16/16 全绿**。
 *
 * 更要命的是本文件的 `lib()` **硬编码 `detailId: 'p1'`** ——
 * 它造出了一个生产代码**从来没传过**的状态，于是面板在判据里渲染得好好的。
 * 而生产里 `paintLibrary` 压根没把 `detailId` 传给 `renderExcerptPanel`
 * ⇒ 面板整块返回空串 ⇒ 输入框与保存按钮从不存在
 * ⇒ 点「✍ 记摘录」静默无反应 ⇒ **写入路径 100% 不可达**。
 *
 * ⇒ 投递面由 `excerpt_delivery.test.mjs` 守（真 `openPaper` + 可观察 DOM
 *   + 负控三态 + 变异 12/12）。两份合起来才是完整的守卫。
 *
 * 运行: node app/frontend/tests/excerpts_panel.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const PAPERS_JS = readFileSync(join(FRONT, 'js', 'papers.js'), 'utf8');

const P = loadPapersExports();
assert.ok(P && typeof P.excerptListHtml === 'function',
  'papers.js 必须导出 excerptListHtml（判据要落在可执行代码上）');

/**
 * 取一个**顶层函数**的源码，切到下一个同级函数为止。
 *
 * ## 为什么不能用 `slice(start, start + 3000)`
 *
 * 原来这里有 4 处硬编码字符窗口（3000 / 3000 / 1200 / 1600）。
 * 那不是精度，是**悬崖**：2026-10-04 给 `openPaper` 加了一段
 * 解释「为什么 `ftName` 必须在开头清」的注释（约 500 字符），
 * `loadExcerpts()` 就被推出了 3000 窗口，
 * `打开详情时要把摘录拉回来` 判红。
 *
 * 而那次红**与被测行为无关** —— 摘录照样在拉，`loadExcerpts()` 好好地在那儿。
 * ⇒ 这就是「守卫扣在一个会变的量上」的典型：加注释就断。
 * ⇒ 而且它逼人走两条坏路之一：把注释删短迁就判据（掩盖真问题），
 *   或者把 3000 改成 3500（把悬崖挪个位置，下次照样断）。
 *
 * ## 为什么按「下一个同级函数」切是稳的
 *
 * `papers.js` 的 169 个顶层函数一律 2 空格缩进
 * （实测 `grep -c '^  function '` = 169），而嵌套函数/闭包都比它深。
 * ⇒ `\n  function ` 就是**结构边界**，与注释长短、代码行数无关。
 *
 * 顺带的收益：窗口之外的部分此前**根本不被检查** ——
 * 改完这个切片，`openPaper` 全函数都在守卫范围内了。
 */
function fnSource(name) {
  const head = `function ${name}(`;
  const start = PAPERS_JS.indexOf(head);
  assert.ok(start >= 0, `papers.js 里找不到 ${name}`);
  const next = PAPERS_JS.indexOf('\n  function ', start + 1);
  return PAPERS_JS.slice(start, next >= 0 ? next : PAPERS_JS.length);
}

// ══════════════════════════════════════════════════════════════════

test('导出的是纯函数：不碰 DOM、不读 _lib也能算出来', () => {
  const html = P.excerptListHtml([{ text: 'x', section: '2. Method' }]);
  assert.ok(html.includes('x'));
});

test('空列表必须给出「怎么用」的引导，而不是干巴巴一个空', () => {
  const html = P.excerptListHtml([]);
  assert.ok(html.includes('还没有摘录'), html);
  assert.ok(html.includes('记摘录'), '空态要告诉用户从哪下手');
});

// ───────────────── 三态：这是整个文件的核心 ─────────────────

test('论文在库里时不给任何旗标', () => {
  const html = P.excerptListHtml([{ text: '核心贡献', paper_exists: true }]);
  assert.ok(!html.includes('excerpt-flag'), '在库里的论文不该被标成有问题：' + html);
});

test('论文不在库里必须明说，且标出这一条', () => {
  const html = P.excerptListHtml([{ text: 'x', paper_exists: false }]);
  assert.ok(html.includes('原论文已不在库里'), html);
  assert.ok(html.includes('is-gone'), '要能从样式上一眼看出这条不对');
});

test('查不到时必须说「查不到」，绝不能说「已删除」', () => {
  const html = P.excerptListHtml([{ text: 'x', paper_exists: null }]);
  assert.ok(html.includes('暂时查不到'), '故障要按故障说：' + html);
  assert.ok(!html.includes('已不在库里'),
    '把「查不到」渲染成「已删除」—— 用户会以为白记了、删掉重记');
  assert.ok(!html.includes('已删除'), '同上：' + html);
  assert.ok(!html.includes('is-gone'),
    '查不到时不该套上「已失效」的样式：那会让它看起来像结论而不是故障');
});

test('没有锚点的普通笔记不该带论文旗标', () => {
  const html = P.excerptListHtml([{ text: '随手记的' }]);
  assert.ok(!html.includes('excerpt-flag'),
    '没有 paper_id 的笔记没有对应论文，提论文就是无中生有：' + html);
  assert.ok(!html.includes('is-gone'));
});

// ───────────────── 渲染本身的正确性 ─────────────────

test('小节名要显示出来（锚点是这条摘录的全部意义）', () => {
  const html = P.excerptListHtml([{ text: 'x', section: '3. Results' }]);
  assert.ok(html.includes('3. Results'), html);
});

test('正文必须转义', () => {
  const html = P.excerptListHtml([{ text: '<img src=x onerror=alert(1)>' }]);
  assert.ok(!html.includes('<img src=x'), '用户打的内容原样进了 innerHTML：' + html);
  assert.ok(html.includes('&lt;img'), html);
});

test('顺序原样保留_前端不许重排', () => {
  // 后端给的是**阅读顺序**（ts 升序）。前端一排就把它毁了。
  const html = P.excerptListHtml([
    { text: '第一处', section: '1' },
    { text: '第二处', section: '2' },
    { text: '第三处', section: '3' },
  ]);
  const i1 = html.indexOf('第一处');
  const i2 = html.indexOf('第二处');
  const i3 = html.indexOf('第三处');
  assert.ok(i1 < i2 && i2 < i3, '顺序被打乱了：%d %d %d' % (i1, i2, i3));
});

test('传进来的不是数组时不能崩', () => {
  assert.ok(P.excerptListHtml(null).includes('还没有摘录'));
  assert.ok(P.excerptListHtml(undefined).includes('还没有摘录'));
});

// ══════════════════════════════════════════════════════════════════
// 接线部分：真的形状要靠人点，这里只保证「存在且形状对」
// ══════════════════════════════════════════════════════════════════

test('详情页有「✍ 记摘录」入口', () => {
  assert.match(PAPERS_JS, /data-act="excerpt"/,
    '没有摘录入口 —— 后端做完了但界面上没人能用到');
  assert.match(PAPERS_JS, /记摘录/);
});

test('切论文时必须清空摘录状态', () => {
  // 不清就是**在 B 的详情页里显示 A 的摘录**，而摘录带小节锚点、
  // 看上去「引自某一节」—— 比图挂错的错更不容易被察觉。
  const open = fnSource('openPaper');
  assert.match(open, /_lib\.excerpts\s*=\s*null/,
    'openPaper 没清 excerpts —— 上一篇的摘录会挂到下一篇上');
  assert.match(open, /_lib\.excerptDraft\s*=\s*''/,
    'openPaper 没清草稿');
});

test('打开详情时要把摘录拉回来', () => {
  // 不拉的话面板停在「还没有摘录」的空态，而那**看起来就是真的没有**。
  const open = fnSource('openPaper');
  assert.match(open, /loadExcerpts\(\)/,
    'openPaper 没调 loadExcerpts —— 空态会被渲染成「没有摘录」');
});

test('保存前必须从输入框把字取回来', () => {
  // 否则用户明明打了字、点保存却存了个空串 —— 而界面上毫无异常。
  assert.match(PAPERS_JS, /excerptDraft\s*=\s*box\.value/,
    '保存路径没读输入框的内容');
});

test('读取摘录失败必须显示出来_不许渲染成空列表', () => {
  assert.match(PAPERS_JS, /读取摘录/,
    '失败文案缺失 —— 读取失败会被显示成「还没有摘录」');
  const fn = fnSource('loadExcerpts');
  assert.match(fn, /\.catch\(/, 'loadExcerpts 没有失败分支');
  // ⚠ 必须锚在 **catch 块**上，不能只断「函数里出现过 excerptsError」——
  //   函数开头就有一句 `excerptsError = ''` 的重置，
  //   失败分支被整个掏空后那条断言照样成立（变异 V9 实测未判红）。
  const i = fn.indexOf('.catch(function (e) {');
  assert.ok(i >= 0, '找不到 catch 块');
  // ⚠ 原来这里是 `fn.slice(i, i + 420)` —— 同一族的字符窗口悬崖。
  //   实测那个 catch 块只有 228 字符、**就在函数末尾**，所以 420 窗口
  //   今天是「过宽」而不是「过窄」：它多罩了 192 字符的函数结尾。
  //   ⇒ 改成切到函数末尾，今天覆盖范围**一模一样**（两条断言都实测不变），
  //     但不再有「catch 里多写三行注释就断」这根悬崖。
  const block = fn.slice(i);
  assert.match(block, /excerptsError\s*=/,
    '失败分支里没有写 excerptsError —— 失败会渲染成「还没有摘录」：\n' + block);
  assert.ok(!/excerpts\s*=\s*\[\]/.test(block),
    '失败被渲染成空列表 —— 用户会以为之前记的都白记了：\n' + block);
});

test('保存摘录失败也必须显示出来', () => {
  const fn = fnSource('saveExcerpt');
  assert.match(fn, /\.catch\(/, 'saveExcerpt 没有失败分支 —— 静默失败最坏');
  assert.match(fn, /保存摘录/);
});
