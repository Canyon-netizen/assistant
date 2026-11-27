/**
 * app/frontend/tests/paper_scope_qa.test.mjs
 *
 * 单篇作用域问答的前端一侧：论文详情「问这一篇」→ chat 只在这一篇里检索。
 *
 * 为什么这条回路值得单独钉（2026-10-03 真库实测）：
 *   「这篇的核心贡献是什么」「它的实验是怎么做的」「作者用了什么方法」
 *     → 全库 0 条来源，界面显示「本地论文库已检索，没有命中」
 *   「它的baseline是什么」→ 4 条来源，**全是别的论文**
 * 最后一行的坏处更隐蔽：用户问的是他眼前这篇，界面自信地给了四篇不相干的。
 *
 * 跨文件的两端（papers.js 按钮 → chat.js 作用域 → 请求体）必须一起验：
 * 少任何一环，界面上按钮照常显示、作用域照常设上，就是不生效 ——
 * 本项目已经吃过 4 次这种"看起来接好了"的失效。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');
const CHAT = readFileSync(join(HERE, '..', 'js/chat.js'), 'utf8');
const HTML = readFileSync(join(HERE, '..', 'index.html'), 'utf8');

/** 从源码里切出某个函数的函数体（按花括号配平，不用正则猜边界）。 */
function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, '找不到 ' + sig);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

/**
 * 剥掉行注释与块注释，只留**可执行代码**。
 *
 * ⚠ 没有它，下面两条判据会命中**注释**而不是代码：
 *   `renderPaperScopeBar` 里我写了「标题走 textContent 而不是 innerHTML」，
 *   于是 `/innerHTML/.test(fn)` 恒真 —— 判据说"用了 innerHTML"，
 *   而它命中的是解释这句话的那行注释。
 *   一条永远为真的判据比没有判据更坏：它让人以为这里被验过了。
 *   （同一条纪律在 Python 侧是"用 AST 代替 grep"。）
 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

/** 取函数体内从 `from` 到 `until` 之间的**代码**（不含注释）。 */
function codeBetween(src, from, until) {
  const seg = src.slice(src.indexOf(from), until > 0 ? until : src.length);
  return stripComments(seg);
}

// ── 1. 论文详情页有「问这一篇」入口 ──────────────────────────────

test('论文详情有「问这一篇」按钮', () => {
  const detail = PAPERS.slice(PAPERS.indexOf('function renderDetailHtml'));
  assert.ok(/data-act="ask-this"/.test(detail),
    '详情页没有 ask-this 按钮 —— 读一篇论文再问它的回路在界面上不存在');
  assert.ok(/问这一篇/.test(detail), '按钮没有可见文案');
});

test('按钮的点击真的接到了处理函数上', () => {
  // ⚠ 不能只搜 `a === 'ask-this'`：把分支改成 `if (a === 'ask-this') { return; }`
  //   那个字符串照样在，判据恒绿 —— 而按钮点了已经没反应了。
  //   必须验它**调用了** askThisPaper。
  assert.ok(/a === 'ask-this'\s*\)\s*\{\s*askThisPaper\(\)/.test(PAPERS),
    "点击分发里没有调用 askThisPaper —— 按钮点了不会有任何反应");
  assert.ok(/function askThisPaper\(/.test(PAPERS), 'askThisPaper 没有定义');
});

test('askThisPaper 设作用域并切到聊天，且用中文标题', () => {
  const fn = cutFn(PAPERS, 'function askThisPaper(');
  assert.ok(/setPaperScope/.test(fn), '没有设置作用域');
  assert.ok(/setActivity\(\s*'chat'\s*\)/.test(fn),
    '设完作用域没切到聊天视图 —— 用户看不到自己已经切换了范围');
  // 只存 id 的话，输入框上显示的是一串 arXiv 编号，用户无法确认问对了没
  assert.ok(/title_zh/.test(fn), '没有用界面上显示的那个标题');
});

// ── 2. chat 把作用域带进请求 ────────────────────────────────────

test('★ 有作用域时请求体带 paper_id（这是整个功能生效的唯一通路）', () => {
  const send = cutFn(CHAT, 'function sendMessage(');
  assert.ok(/body\.paper_id\s*=/.test(send),
    '请求体里没有 paper_id —— 后端收到空作用域，一律按全库检索，' +
    '界面上的按钮等于没有');
  // 必须是有条件地下发：无条件发空串虽然后端等价，但"到底有没有作用域"
  // 在日志里就看不出来了
  assert.ok(/if\s*\(\s*paperScope/.test(send), 'paper_id 无条件下发，无法区分有无作用域');
});

test('作用域与清除都挂到了 window.Chat 上', () => {
  // papers.js 与 chat.js 是两个 IIFE，跨文件只能走 window
  assert.ok(/window\.Chat\s*=\s*Chat/.test(CHAT), 'Chat 没挂到 window');
  // ⚠⚠ 2026-10-04：原来这里是
  //     CHAT.slice(CHAT.indexOf('window.Chat = Chat') - 3000)
  //   —— 一个**回看固定字符数**的窗口。给它加一段解释性注释
  //   （这次是「联网搜索失败提示从不投递」那段，约 150 字符）
  //   就把 `setPaperScope` 推出了窗口：
  //     最后一个 setPaperScope 距 window.Chat = Chat 3150 字符 > 3000
  //   ⇒ **与被测行为无关**：`setPaperScope` 好好地导出了，
  //     papers.js 照常能调 `window.Chat.setPaperScope(id, title)`。
  //
  //   两条坏路都不走：不能把注释删短，也不能把 3000 改成 3500
  //   （那只是把悬崖挪个位置）。改成**按结构切**：
  //   从 `return {`（Chat IIFE 的导出面起点）切到 `window.Chat = Chat`。
  const ri = CHAT.indexOf('\n  return {');
  const wi = CHAT.indexOf('window.Chat = Chat');
  assert.ok(ri > 0 && wi > ri, '找不到 Chat 的导出面或 window 赋值');
  const exportFace = CHAT.slice(ri, wi);
  assert.ok(/setPaperScope/.test(exportFace), 'setPaperScope 没导出到 Chat 对象');
  assert.ok(/clearPaperScope/.test(exportFace),
    'clearPaperScope 没导出 —— 作用域设上了却清不掉');
});

// ── 3. 输入框上要看得见，且能取消 ────────────────────────────────

test('作用域条在 DOM 里，且有取消按钮', () => {
  assert.ok(/id="paper-scope-bar"/.test(HTML), 'DOM 里没有 #paper-scope-bar');
  assert.ok(/clearPaperScope\(\)/.test(HTML),
    '没有取消入口 —— 用户被锁在单篇模式里，只能重启应用');
});

test('★ 取消按钮不会被清空作用域时一起抹掉', () => {
  // 这条守一个我写错过的实现：`bar.textContent = ...` 会连按钮一起清掉，
  // 于是作用域还在、入口没了 —— 用户看得见自己出不去。
  const fn = stripComments(cutFn(CHAT, 'function renderPaperScopeBar('));
  assert.ok(!/bar\.textContent\s*=/.test(fn),
    '直接写 bar.textContent 会把「✕ 取消」按钮一起抹掉');
  assert.ok(/paper-scope-text/.test(fn), '应当只写内层 span');
});

test('论文标题不能拼进 innerHTML（外部内容 = XSS 入口）', () => {
  const fn = stripComments(cutFn(CHAT, 'function renderPaperScopeBar('));
  assert.ok(!/innerHTML/.test(fn),
    '论文标题来自 arXiv/bioRxiv，拼进 innerHTML 就是存储型 XSS 入口');
  assert.ok(/textContent\s*=/.test(fn), '应当用 textContent 写标题');
});

// ── 4. 降级提示必须渲染，且不能被 ok 分支吞掉 ────────────────────

test('★ scoped_fallback 在 state==="ok" 分支里被渲染', () => {
  const fn = cutFn(CHAT, 'function renderLocalSearchStatus(');
  // state 仍是 ok，而早退 `if (st === 'ok' || ...) return;` 在前面
  // —— 放错位置就是永远执行不到的死代码
  const okAt = fn.indexOf("st === 'ok'");
  const fbAt = fn.indexOf('scoped_fallback');
  assert.ok(fbAt > 0, '前端根本没读 scoped_fallback —— 用户看不到降级提示');
  assert.ok(fbAt > okAt,
    'scoped_fallback 的处理在 ok 分支**之后** —— 那一支 return 掉了，永远执行不到');
});

test('降级提示说清「这是开篇不是按问题定位的段落」', () => {
  const fn = cutFn(CHAT, 'function renderLocalSearchStatus(');
  // ⚠ 只取 scoped_fallback 到下一个分支（payload.diffuse）之间的**代码**。
  //   窗口开太宽会越界到 diffuse 那支，而那支**故意**不加告警色 ——
  //   于是判据在验一段不属于它的代码。（锚点太宽比太窄更危险：
  //   命中错的地方时，如果期望值恰好一样就永远查不出来。）
  const at = fn.indexOf('scoped_fallback');
  const seg = stripComments(fn.slice(at, fn.indexOf('payload.diffuse')));
  assert.ok(/没找到|开篇/.test(seg),
    '提示没有说清这是降级后的开篇 —— 用户会以为那几段是按问题定位的');
  // 不得渲染成"检索出错"那套告警：库没坏，只是没定位到
  assert.ok(!/local-status-broken/.test(seg),
    '降级被渲染成告警色，用户会以为论文库坏了');
});

// ── 6. 多轮追问：读完要说实话，且不能被 ok 分支吞掉 ──────────────

test('★ scoped_exhausted 也被渲染（在 ok 分支内、return 之前）', () => {
  // ⚠ 必须**先剥注释**再定位。这个函数里有一段注释写着
  //     if (st === 'ok' || st === 'skipped') return;
  //   那正是「早退长什么样」的说明。不剥的话 okAt 会落在注释里，
  //   而 `indexOf('return;', okAt)` 又命中同一句注释里的 return ——
  //   判据于是比较的是两段注释，恒为 false。（我第一版就写成这样，
  //   红的理由是判据自己，不是产品。）
  const fn = stripComments(cutFn(CHAT, 'function renderLocalSearchStatus('));
  const okAt = fn.indexOf("st === 'ok'");
  const at = fn.indexOf('scoped_exhausted');
  const retAt = fn.indexOf('return;', okAt);
  assert.ok(okAt > 0, '没找到 ok 分支');
  assert.ok(at > 0, '前端根本没读 scoped_exhausted —— 读完时用户看不到任何提示');
  assert.ok(at > okAt && at < retAt,
    'scoped_exhausted 的处理落在 ok 分支的 return 之后 —— 永远执行不到');
});

test('读完的提示给出下一步（换个问题 / 取消作用域）', () => {
  const fn = cutFn(CHAT, 'function renderLocalSearchStatus(');
  const at = fn.indexOf('scoped_exhausted');
  const seg = stripComments(fn.slice(at, at + 700));
  assert.ok(/payload\.hint/.test(seg),
    '没有把后端给的 hint 透出去 —— 用户读完不知道还能做什么');
});

// ── 5. 后端事件名对得上（跨语言契约）────────────────────────────

test('★ 前后端对同一个事件名达成一致', () => {
  // 后端 yield 的是 "local_search_status"；这里前端认的也必须是它。
  // 两边各写各的字面量时，改一边就静默失联 —— 本项目已经这么坏过一次。
  assert.ok(/local_search_status/.test(CHAT), '前端不认这个事件名');
});
