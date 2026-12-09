#!/usr/bin/env node
// app/frontend/tests/citation_chain.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 md() + 引用弹窗，papers.js 的来源卡。
//
// 2026-10-01 修的这一组，四条都是同一个病：**界面上看起来像样，
// 内容是编的**。在科研工具里这是最不能犯的一类错。
//
//   1. 引用弹窗硬编码 `arXiv:24xx.xxxxx`（点真引用弹出假元数据）
//   2. 代码块里的数组下标 refs[0] 被当成引用角标
//   3. 来源卡静默丢条目 + 序号不重排（[1][2][3] → 只剩 [1] [3]）
//   4. 技能块缺 status 时默认成「完成」
//
// 加载方式：与 papers_ui.test.mjs 一致 —— IIFE 整体 new Function 跑一遍，
// 取 window.Papers / window.Chat。测的是真实实现，不是复刻。
//
// 运行：node app/frontend/tests/citation_chain.test.mjs

import { readFileSync, writeFileSync, existsSync, rmSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = join(HERE, '..', 'js', 'papers.js');
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');

// ── 迷你断言框架 ──
const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });
class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
const clip = (s, n = 260) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length} 字符)` : v;
};
function has(out, needle, why) {
  ok(String(out).includes(needle), `${why}\n    期望包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}
function lacks(out, needle, why) {
  ok(!String(out).includes(needle), `${why}\n    不该包含: ${clip(needle)}\n    实际: ${clip(out)}`);
}

// ── 加载 ──
/** 够 renderSources 走完全程的最小元素桩。 */
function fakeEl() {
  return {
    _html: '', _children: [], _parent: null, className: '', style: {},
    // ⚠ 2026-10-03 补：聊天消息里**真的有** `.message-meta`（时间戳节点），
    //   所以 `renderSources` 在真机上走的是 `insertBefore(box, meta)` 那一支。
    //   桩的 querySelector 原来对任何选择器都返回 null ⇒ 装置**只走
    //   appendChild 分支** ⇒ 守 insertBefore 的判据在真机的实际路径上
    //   压根不触发。装置不忠实于**平台结构**时，判据守的是一条不存在的路。
    //   现在 `.message-meta` 返回一个真节点（插在 box 之前 ⇒ 顺序也对）。
    _meta: null,
    classList: { add() {}, remove() {} },
    set innerHTML(v) { this._html = v; this._children = v ? [fakeEl()] : []; if (v) this._children[0]._parent = this; },
    get innerHTML() { return this._html; },
    get firstChild() { return this._children[0] || null; },
    // ⚠ appendChild 必须模拟真 DOM 的「搬」：一个节点不能同时有两个父亲。
    //   原来只 `push` ⇒ `while (box.firstChild) host.appendChild(box.firstChild)`
    //   （真机事故形态）在桩上变成**死循环**，于是它「被现有判据抓住」
    //   抓到的其实是死循环，不是那个真实缺陷 ⇒ 守卫缺失被误判成守卫存在。
    appendChild(c) {
      if (c._parent && c._parent !== this) {
        const i = c._parent._children.indexOf(c);
        if (i >= 0) c._parent._children.splice(i, 1);
      }
      c._parent = this; this._children.push(c); return c;
    },
    insertBefore(c, ref) {
      if (!ref) return this.appendChild(c);
      const i = this._children.indexOf(ref);
      if (i < 0) return this.appendChild(c);
      if (c._parent && c._parent !== this) {
        const j = c._parent._children.indexOf(c);
        if (j >= 0) c._parent._children.splice(j, 1);
      }
      c._parent = this; this._children.splice(i, 0, c); return c;
    },
    // ⚠ `addEventListener` 原来是个**空函数**，于是「box 自带 click 监听」
    //   这条（面板委托只绑在 #papers-list、来源卡活在聊天气泡里）
    //   在判据里根本观察不到 —— 去掉监听照样全绿。现在记录下来。
    _listeners: [],
    addEventListener(t, fn) { this._listeners.push({ t, fn }); },
    removeEventListener() {},
    querySelector(sel) {
      if (sel === '.message-meta') {
        if (!this._meta) { this._meta = fakeEl(); this._meta.className = 'message-meta'; }
        this.appendChild(this._meta);
        return this._meta;
      }
      return null;
    },
    getAttribute() { return null; },
    setAttribute() {},
  };
}

function loadPapers(fakeDocument = undefined) {
  const src = readFileSync(PAPERS_JS, 'utf8');
  const { escapeHtml, notifyToast } = getUtilExports();
  const w = {};
  const factory = new Function('window', 'document', 'fetch', 'console', 'escapeHtml', 'notifyToast',
    `${src}\n;return window.Papers;`);
  return factory(w, fakeDocument, undefined, console, escapeHtml, notifyToast);
}

function loadChat() {
  const src = readFileSync(CHAT_JS, 'utf8');
  const listeners = {};
  const fakeDocument = {
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => ({ style: {}, classList: { add() {}, remove() {} }, appendChild() {} }),
    body: { appendChild() {}, contains: () => false },
  };
  // chat.js 在顶层就调 window.addEventListener（全局快捷键），
  // 少这个方法整个文件都加载不起来。
  const w = { document: fakeDocument, addEventListener: () => {} };
  const { escapeHtml, formatRelativeTime } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'localStorage', 'escapeHtml', 'formatRelativeTime',
    `${src}\n;return window.Chat;`);
  const Chat = factory(w, fakeDocument, undefined, console, undefined, escapeHtml, formatRelativeTime);
  if (!Chat) throw new Error('chat.js 没有挂出 window.Chat');
  return Chat;
}

/** 解析出一段 HTML 里 papers-cite-n 的编号（[1][2][3]）。 */
function cardNumbers(html) {
  const out = [];
  const re = /papers-cite-n">\[([^\]]*)\]</g;
  let m;
  while ((m = re.exec(String(html))) !== null) out.push(m[1]);
  return out;
}

/** 解析出正文里的角标编号。 */
function bodyCitationNumbers(html) {
  const out = new Set();
  const re = /class="citation"[^>]*>\[(\d+)\]</g;
  let m;
  while ((m = re.exec(String(html))) !== null) out.add(m[1]);
  return out;
}

// ════════════════════════════════════════════════
// 1. 代码块里的数组下标不许变成引用角标
// ════════════════════════════════════════════════
test('md 代码块', '★ refs[0] 这种数组下标不能被渲染成引用角标', () => {
  const { md } = loadChat();
  const html = md('```python\nrefs = load_papers()\nprint(refs[0]["title"], refs[1]["title"])\n```');
  lacks(html, 'class="citation"',
    '代码块里出现了假引用角标 —— 数组下标不是引用');
  lacks(html, 'href="#ref-', '代码块里出现了指向 ref 的死链');
  // 注意比对的是下标本身：代码内容已被 escapeHtml 处理过，
  // 里面的引号是 &quot; 实体，拿未转义的原文去比会永远失败。
  has(html, 'refs[0]', '代码原文必须原样保留');
  has(html, 'refs[1]', '代码原文必须原样保留');
});

test('md 代码块', '★ 代码块内容不许被后续的行内正则打穿', () => {
  const { md } = loadChat();
  // 还原代码块被挪到 md() 的最后一步。加这一条是因为「挪到最后」
  // 本身可能引入新问题：如果占位符提前还原，代码里的 * 会被当斜体。
  const html = md('```text\na * b * c\n**不是粗体**\n```');
  lacks(html, '<em>', '代码里的 * 被当成了斜体');
  lacks(html, '<strong>', '代码里的 ** 被当成了粗体');
  has(html, 'a * b * c', '代码原文必须原样保留');
});

// ════════════════════════════════════════════════
// 1b. **行内**代码里的数组下标同样不许变成引用角标（2026-10-03）
// ════════════════════════════════════════════════
//
// 上面 1 那组只覆盖了**围栏**代码块（它有 \u0000CODEn\u0000 占位符保护）。
// 行内代码原来直接 `h.replace(/`([^`]+)`/g, '<code>$1</code>')`，
// **内容留在 h 里**，于是紧随其后的 citations 正则扫得到：
//
//     取 `refs[0]` 的标题
//   → 取 <code>refs<a class="citation" href="#ref-0">[0]</a></code> 的标题
//
// 实测一段行内代码产出 **3 个假角标**，其中两个指向根本不存在的 `#ref-0`；
// 点开会显示「要么模型自己编了引用」——
// **界面自己造出假引用，反过来当众指控模型伪造。**
//
// `md()` 里那段声称「代码里的数组下标被当成引用角标」已修的注释，
// 当时只覆盖了围栏那一半。

test('md 行内代码', '★ 行内代码里的 refs[0] 不能被渲染成引用角标', () => {
  const { md } = loadChat();
  const html = md('取 `refs[0]` 的标题，或看 `batch[0][1]`', { citations: true });
  lacks(html, 'class="citation"',
    '行内代码里出现了假引用角标 —— 数组下标不是引用');
  lacks(html, 'href="#ref-', '出现了指向 ref 的死链（#ref-0 根本不存在）');
  has(html, 'refs[0]', '代码原文必须原样保留');
  has(html, 'batch[0][1]', '代码原文必须原样保留');
  has(html, '<code>', '行内代码的标签要保留');
});

test('md 行内代码', '★ 真引用不受影响（别为了治假角标把真角标也治没了）', () => {
  const { md } = loadChat();
  const html = md('如前所述 [1] 所示，另见 [2]。', { citations: true });
  has(html, 'href="#ref-1"', '真引用 [1] 丢了');
  has(html, 'href="#ref-2"', '真引用 [2] 丢了');
});

test('md 行内代码', '★ 行内代码里的**强调**标记仍原样保留', () => {
  const { md } = loadChat();
  const html = md('算式是 `a * b` 不是 `**粗**`', { citations: true });
  lacks(html, '<em>', '行内代码里的 * 被当成了斜体');
  lacks(html, '<strong>', '行内代码里的 ** 被当成了粗体');
  has(html, 'a * b', '代码原文必须原样保留');
});

test('md 行内代码', '★ 行内代码里的链接不许被抽成可点链接', () => {
  const { md } = loadChat();
  const html = md('见 `getCfg("base_url")` 的实现', { citations: true });
  lacks(html, 'class="md-link"', '代码里的引号被当成链接语法');
  has(html, 'getCfg(&quot;base_url&quot;)', '代码原文必须原样保留');
});

test('md 行内代码', '★ 同一段里行内代码与真引用共存时互不干扰', () => {
  const { md } = loadChat();
  const html = md('索引是 `refs[0]`，出处见 [1]。', { citations: true });
  lacks(html, 'href="#ref-0"', '代码里的下标仍被做成了角标');
  has(html, 'href="#ref-1"', '真引用丢了');
  has(html, 'refs[0]', '代码原文必须原样保留');
});

test('md 代码块', '★ 正常代码块仍然照常渲染', () => {
  const { md } = loadChat();
  const html = md('```python\nprint(1)\n```');
  has(html, 'code-block', '代码块容器要画出来');
  has(html, 'language-python', '语言标签要保留');
  has(html, 'print(1)', '代码内容要保留');
});

test('md 代码块', '★ 正文里的真引用仍要渲染成角标（别把功能改没了）', () => {
  const { md } = loadChat();
  // ⚠ 2026-10-03：`{citations:true}` 是**新契约**。角标改为显式开启，
  //   因为 md() 被通用地挂在 window.md 上，论文全文面板也用它渲染 ——
  //   论文正文里 `As shown in [3]` 是**参考文献标准写法**，
  //   被渲成角标后点开弹「模型自己编了引用」，而模型根本没参与。
  //   聊天那两个渲染点（流式 / 历史）都已显式开启，
  //   **这里模拟的就是聊天路径**，所以守卫的力度一个没减。
  const html = md('如前所述 [1] 所示，结论成立 [2]。', { citations: true });
  const nums = [...bodyCitationNumbers(html)];
  ok(nums.length === 2, `应有 2 个角标，实际 ${nums.length}: ${clip(html)}`);
  has(html, '>[1]</a>', '[1] 要成为角标');
  has(html, '>[2]</a>', '[2] 要成为角标');
});

test('md 代码块', '★ 链接 [文字](url) 仍优先于引用角标', () => {
  const { md } = loadChat();
  const html = md('见 [论文](https://arxiv.org/abs/2401.00001)。');
  has(html, 'class="md-link"', '链接要渲染成 md-link');
  lacks(html, 'class="citation"', '不该被角标正则吃掉');
});

// ════════════════════════════════════════════════
// 2. 来源卡：一条都不许静默丢，且序号不重排
// ════════════════════════════════════════════════
test('来源卡', '★ 脏条目显式标注、序号沿用原值不重排', () => {
  const P = loadPapers();
  const html = P.renderSourcesHtml([
    { n: 1, paper_id: 'a', title: '甲' },
    { n: 2, paper_id: '', title: '' },      // 定位不到
    { n: 3, paper_id: 'c', title: '丙' },
  ]);
  const nums = cardNumbers(html);
  ok(JSON.stringify(nums) === JSON.stringify(['1', '2', '3']),
    `卡片序号必须是 1,2,3（不能重排成 1,3）：实际 ${JSON.stringify(nums)}`);
  has(html, 'papers-cite-lost', '第 2 条要显式画成无法定位');
});

test('来源卡', '★ 正文角标集合必须与卡片序号集合对得上（核心对账）', () => {
  const P = loadPapers();
  // 3 条来源，第 2 条定位不到；正文里模型引用了 [1][2][3]
  const sources = [
    { n: 1, paper_id: 'a', title: '甲', snippet: '片段一' },
    { n: 2, paper_id: '', title: '' },
    { n: 3, paper_id: 'c', title: '丙', snippet: '片段三' },
  ];
  const body = '结论见 [1]，反驳见 [2]，补充见 [3]。';
  const Chat = loadChat();
  const bodyHtml = Chat.md(body, { citations: true });   // 同上：模拟聊天渲染点
  const bodyNums = bodyCitationNumbers(bodyHtml);
  const cardNums = cardNumbers(P.renderSourcesHtml(sources));

  ok(bodyNums.size === 3, `正文应有 3 个角标，实际 ${bodyNums.size}`);
  ok(cardNums.length === 3, `应有 3 张来源卡，实际 ${cardNums.length}`);
  const missing = [...bodyNums].filter((n) => !cardNums.includes(n));
  ok(missing.length === 0,
    `正文的 [${missing.join('][')}] 在来源卡里查不到 —— ` +
    `这正是「模型编的引用」和「来源渲染丢了」被混为一谈的现场`);
});

test('来源卡', '★ 定位不到的卡不能伪装成可点的来源', () => {
  const P = loadPapers();
  const html = P.renderSourcesHtml([{ n: 1, title: '有标题无 id' }]);
  // 有 title 没 paper_id：仍算可定位（openCite 会用 paper_id，缺了点了没反应）
  has(html, 'data-act="cite"', '有标题的条目应仍是来源卡');
  const bad = P.renderSourcesHtml([{ n: 1, section: '只有章节名' }]);
  lacks(bad, 'data-act="cite"', '既无 id 无标题的条目不能挂 data-act');
  has(bad, 'papers-cite-lost', '要画成无法定位');
});

test('来源卡', '★ n 缺失时用下标兜底而不是空号', () => {
  const P = loadPapers();
  const html = P.renderSourcesHtml([
    { paper_id: 'a', title: '甲' },
    { paper_id: 'b', title: '乙' },
  ]);
  const nums = cardNumbers(html);
  ok(JSON.stringify(nums) === JSON.stringify(['1', '2']),
    `n 缺失应兜底成 1,2，实际 ${JSON.stringify(nums)}`);
  lacks(html, '>[]<', '不该渲染出空的 []');
});

test('来源卡', '★ 真的没有来源条目时仍然返回空串', () => {
  const P = loadPapers();
  ok(P.renderSourcesHtml([]) === '', '空数组');
  ok(P.renderSourcesHtml(null) === '', 'null');
  ok(P.renderSourcesHtml(undefined) === '', 'undefined');
});

// ════════════════════════════════════════════════
// 3. 引用弹窗必须读真数据
// ════════════════════════════════════════════════

test('引用弹窗', '★ chat.js 不许再把假元数据写进弹窗', () => {
  // 用**精确代码片段**而不是「全文不许出现某串」，理由有两条：
  //   - 全文匹配会被解释性注释干扰（注释里本就该说明「这段被删了」），
  //     那种断言天生失真；
  //   - 而自己写个注释剥离器更糟 —— 它是个靠不住的词法近似。实测它
  //     在 chat.js:2866 一个中文注释里的引号处就进错了状态，
  //     后面的真代码全被当成字符串原样保留，于是「不许出现」恒绿 ——
  //     **假通过**是最坏的失败模式，比没有断言更糟。
  // 精确片段匹配不会有这个问题：代码一旦被改写，片段就匹配不上、用例转红，
  // 提示人更新断言（这正是想要的失败方向）。
  // 「换个变量名把假数据重新塞回来」这类回退由文件末尾的变异自测兜底。
  const src = readFileSync(CHAT_JS, 'utf8');
  lacks(src, "p.querySelector('.cp-source-text').textContent = `arXiv:",
    '弹窗又写死了假 arXiv 号 —— 点真引用会弹出虚构的编号');
  lacks(src, '<div class="cp-meta">占位 · 后端接入 RAG 后填真实元数据</div>',
    '弹窗底部的占位说明还在 —— 后端 RAG 早就接通了（G-016）');
});

test('引用弹窗', '★ 弹窗数据源必须挂在宿主元素上，而不是 currentAiMsg', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  has(src, 'anchor.closest(\'.message-container\')',
    '必须从角标自己往上找所属消息');
  has(src, 'host._sources', '必须读宿主元素上存的 sources');
  // currentAiMsg 只在流式那一轮有效：点历史消息里的角标时它是 null，
  // 同一屏多条消息时它也分不清是哪个 [1]。
  lacks(src.slice(src.indexOf('function _showCitPopover')),
        'currentAiMsg._sources',
        '弹窗不许读 currentAiMsg（点历史消息时它是 null）');
});

test('引用弹窗', '★ renderSources 必须把 sources 留在宿主元素上', () => {
  const P = loadPapers({ createElement: () => fakeEl() });
  const fake = fakeEl();
  const sources = [{ n: 1, paper_id: 'a', title: '甲', snippet: '片段' }];
  const okRender = P.renderSources(fake, sources);
  ok(okRender !== false, 'renderSources 应该成功');
  ok(Array.isArray(fake._sources) && fake._sources.length === 1,
    `宿主元素上必须留下 sources 给弹窗读，实际 ${JSON.stringify(fake._sources)}`);
  ok(fake._sources[0] && fake._sources[0].title === '甲', '留下的必须是原样的真数据');
});

// ══════════════════════════════════════════════════════════════════
// 4b. 来源卡的**投递**（2026-10-03 补）
//
// 上一条只验 `host._sources` 写上去了，**不验卡片有没有真的进 DOM**。
// 而 renderSources 自己的注释记着一次真机事故：
//
//   ⚠ 插的是 box **自己**。早先写成
//     `while (box.firstChild) host.appendChild(box.firstChild)`
//     只搬子节点，box 从未进 DOM —— 挂在它身上的 click 监听成了游离节点上的
//     监听，卡片画得出来、点了永远没反应。**这个是真在浏览器里点出来的。**
//
// 那个形态能不能被现有判据抓住？实测**不能**（26/26 全绿）——
// 唯一的障碍是装置：`fakeEl.appendChild` 原来只 `push` 不「搬」，
// 忠实地模拟真 DOM（一个节点不能同时有两个父亲）之后，那个形态变成
// 无害的，而判据**仍然全绿**。⇒ 守卫确实缺失，不是「已经有守卫了」。
//
// 「装置不忠实」这次是**反向**的：不忠实让守卫**显得**有牙齿。
// 已修：appendChild 会把节点从原父节点摘下来再挂上去（真 DOM 语义）。
// ══════════════════════════════════════════════════════════════════

/** 从宿主里找出渲染出来的来源卡 box（直接子节点） */
function citesBox(host) {
  return (host._children || []).find((c) => c.className === 'papers-cites-box') || null;
}

const SOURCES = [{ n: 1, paper_id: 'a', title: '甲', snippet: '片段' },
                 { n: 2, paper_id: 'b', title: '乙', snippet: '片段2' }];

test('引用弹窗', '★ 来源卡必须作为 box 自己进 DOM（不是只搬它的子节点）', () => {
  const P = loadPapers({ createElement: () => fakeEl() });
  const host = fakeEl();
  ok(P.renderSources(host, SOURCES) !== false, 'renderSources 应该成功');
  const box = citesBox(host);
  ok(!!box,
    '宿主里没有 papers-cites-box —— 卡片只搬了子节点、box 自己从未进 DOM。' +
    '那个形态是**真机上点出来的历史事故**：卡片画得出来，点了永远没反应');
  ok(box && box._parent === host, 'box 必须挂在宿主上（游离节点上的监听收不到点击）');
});

test('引用弹窗', '★ 走的是 insertBefore 那条路（真机上聊天消息有时间戳节点）', () => {
  // renderSources 里是 `meta && msgEl.insertBefore ? insertBefore(box, meta)
  // : appendChild(box)`。真机的聊天气泡**有** `.message-meta`
  // ⇒ 走 insertBefore。判据必须守真机走的那条路 ——
  // 装置若让 querySelector 恒返回 null，守卫就守在一条不存在的路上。
  const P = loadPapers({ createElement: () => fakeEl() });
  const host = fakeEl();
  P.renderSources(host, SOURCES);
  const box = citesBox(host);
  const meta = (host._children || []).find((c) => c.className === 'message-meta');
  ok(!!meta, '装置没造出 .message-meta —— 判据走的不是真机那条路');
  ok(box && meta && host._children.indexOf(box) < host._children.indexOf(meta),
    '卡片必须在时间戳**之前**（渲染器的意图就是插在时间戳前面）');
});

test('引用弹窗', '★ 卡片内容必须就是 renderSourcesHtml 的产出（不是空壳）', () => {
  const P = loadPapers({ createElement: () => fakeEl() });
  const host = fakeEl();
  P.renderSources(host, SOURCES);
  const box = citesBox(host);
  const want = P.renderSourcesHtml(SOURCES);
  ok(box && want && box.innerHTML === want,
    '卡片里的内容与 renderSourcesHtml 的产出不一致 —— 渲染的和投递的不是同一份');
  ok(box && box.innerHTML.includes('甲'),
    '卡片里没有第一条来源的标题');
});

test('引用弹窗', '★ 卡片必须自带 click 监听（面板委托够不到聊天气泡）', () => {
  // renderSources 注释原文：「点击**必须自带监听**：面板的 onPanelClick
  // 只绑在 #papers-list 上，而来源卡活在聊天气泡里 —— 指望那个委托
  // 是拿不到点击的。」
  const P = loadPapers({ createElement: () => fakeEl() });
  const host = fakeEl();
  P.renderSources(host, SOURCES);
  const box = citesBox(host);
  ok(box && Array.isArray(box._listeners) &&
     box._listeners.some((l) => l.t === 'click' && typeof l.fn === 'function'),
    '卡片没有自带 click 监听 —— 点「打开论文全文」不会被处理，' +
    '来源卡在 #papers-list 之外，面板委托拿不到它');
});

test('引用弹窗', '负控·没有可用来源时不许挂一张空卡片', () => {
  // 负控：防止把上面几条修成「反正先挂上去再说」——
  // 空卡片和「明确说找不到来源」在界面上是完全不同的两件事。
  const P = loadPapers({ createElement: () => fakeEl() });
  const host = fakeEl();
  const r = P.renderSources(host, []);
  ok(r === false, '空来源必须如实返回 false');
  ok(!citesBox(host), '空来源却挂了一张卡片 —— 用户看到一张什么都没有的框');
  ok(Array.isArray(host._sources) && host._sources.length === 0,
    '宿主上应当留下空数组（弹窗据此说「找不到来源」），而不是留下旧的');
});

// ════════════════════════════════════════════════
// 4. 技能块缺 status 不许变「完成」
// ════════════════════════════════════════════════
test('技能块', '★ 缺 status 时不得渲染成「完成」', () => {
  const P = loadPapers();
  // 纯函数层：渲染器对 status=undefined 给的是「执行中」，这是诚实的档位
  const html = P.renderSkillBlockHtml({ name: 'x', status: undefined, md: (s) => s }, () => '');
  lacks(html, '完成', '缺 status 不得画成「完成」');
});

test('技能块', '★ 调用点不许把缺失的 status 默认成 ok', () => {
  const src = readFileSync(PAPERS_JS, 'utf8');
  const i = src.indexOf('var payload = {', src.indexOf('function handleSkillEvent'));
  ok(i !== -1, '没找到 handleSkillEvent 的 payload 构造');
  const block = src.slice(i, i + 900);
  lacks(block, "(msg.status || 'ok')",
    "调用点仍把缺失的 status 补成 'ok' —— 那会把「后端没发状态」画成「完成」");
});

// ════════════════════════════════════════════════
// 5. 变异自测：证明上面这些用例会因为实现被改回去而变红
// ════════════════════════════════════════════════
//
// ⚠ 崩溃保护：本节**原地改仓库源码**。进程被 kill 时 finally 不执行，
//   仓库就停在变异态，而且症状极阴（别的测试全红，像代码坏了，
//   实际只是自测没还原）。所以先落 .bak，任何一次进入本文件都先自愈。

const MUT_FILES = {
  chat: { path: CHAT_JS, bak: CHAT_JS + '.mutationbak' },
  papers: { path: PAPERS_JS, bak: PAPERS_JS + '.mutationbak' },
};

for (const f of Object.values(MUT_FILES)) {
  if (existsSync(f.bak)) {
    writeFileSync(f.path, readFileSync(f.bak, 'utf8'));
    rmSync(f.bak);
  }
}

const MUTATIONS = [
  {
    name: '弹窗又写回假 arXiv 号',
    file: 'chat',
    find: "      p.querySelector('.cp-source-text').textContent = bits.join(' · ') || '—';",
    repl: "      p.querySelector('.cp-source-text').textContent = `arXiv:24xx.xxxxx · chunk ${n}`;",
  },
  {
    name: '代码块还原挪回引用正则之前',
    file: 'chat',
    find: "    h = h.replace(/\\u0000CODE(\\d+)\\u0000/g, (_, i) => _code[Number(i)]);",
    repl: "    h = h.replace(/\\u0000CODE(\\d+)\\u0000/g, (_, i) => _code[Number(i)]);\n    h = h.replace(/\\[(\\d+)\\]/g, '<a class=\"citation\" href=\"#ref-$1\">[$1]</a>');",
  },
  {
    name: '来源卡退回静默丢弃脏条目',
    file: 'papers',
    find: "    var list = Array.isArray(sources) ? sources : [];",
    repl: "    var list = (Array.isArray(sources) ? sources : []).filter(function (s) {\n      return s && (s.paper_id || s.title);\n    });",
  },
  {
    name: 'n 缺失不再兜底成下标',
    file: 'papers',
    find: "      var nRaw = (s && s.n != null) ? s.n : (i + 1);",
    repl: "      var nRaw = (s && s.n != null) ? s.n : '';",
  },
  {
    name: '技能块缺 status 又默认成 ok',
    file: 'papers',
    find: "      status: msg.type === 'skill_invoked' ? (msg.status || 'running') : msg.status,",
    repl: "      status: msg.type === 'skill_invoked' ? (msg.status || 'running') : (msg.status || 'ok'),",
  },
];

/** 只跑纯函数/源码断言那几条（变异验证不该依赖子进程）。 */
function runCases(casesToRun) {
  let bad = 0;
  for (const c of casesToRun) {
    try { c.run(); } catch { bad++; }
  }
  return bad;
}

const MUTATION_CASES = cases.filter((c) => c.group.indexOf('变异') !== 0);

for (const m of MUTATIONS) {
  const f = MUT_FILES[m.file];
  const original = readFileSync(f.path, 'utf8');
  const mutated = original.replace(m.find, m.repl);
  if (mutated === original) {
    console.log(`  ✗ 变异自测「${m.name}」：锚点已失效，源码结构变了`);
    process.exitCode = 1;
    continue;
  }
  try {
    writeFileSync(f.bak, original);
    writeFileSync(f.path, mutated);
    // 被测模块在加载时读文件，所以每次变异后必须重新加载
    const bad = runCases(MUTATION_CASES);
    if (bad === 0) {
      console.log(`  ✗ 变异自测「${m.name}」：改回旧实现后依然全绿 —— 断言没在守这个行为`);
      process.exitCode = 1;
    } else {
      console.log(`  ✓ 变异自测「${m.name}」→ ${bad} 条用例变红`);
    }
  } finally {
    writeFileSync(f.path, original);
    if (existsSync(f.bak)) rmSync(f.bak);
  }
}

test('变异', '自测跑完仓库必须回到原样', () => {
  for (const f of Object.values(MUT_FILES)) {
    ok(!existsSync(f.bak), `遗留了 ${f.bak}，说明上次自测没跑完`);
  }
});

// ═══════════════════════════════════════════════════════════════════
// 2026-10-01 新增：引用必须能点回原文
// ═══════════════════════════════════════════════════════════════════
//
// 之前 paper_id 只是一串纯文本，用户看得见却点不动。
// 而「出处」在科研工具里的意义是**能回到原文核对**——
// 不能核对的引用，���质上只是装饰。
//
// 后端两个端点早就存在（papers.js 的 openPaper 一直在用）：
//   GET /api/papers/{id}          → 详情
//   GET /api/papers/{id}/fulltext  → 全文
// window.Papers.openPaper 也早就导出了。缺的只是弹窗里这一下接线。

/** 造一个能记录 addEventListener 的元素桩。 */
function recEl() {
  const el = {
    _html: '', dataset: {}, hidden: false, className: '',
    style: {}, classList: { add() {}, remove() {} },
    _handlers: {},
    children: [], _parent: null,
    set innerHTML(v) { this._html = v; },
    get innerHTML() { return this._html; },
    get firstChild() { return this.children[0] || null; },
    appendChild(c) { c._parent = this; this.children.push(c); return c; },
    insertBefore(c) { c._parent = this; this.children.push(c); return c; },
    addEventListener(t, fn) { (this._handlers[t] = this._handlers[t] || []).push(fn); },
    dispatch(t, ev) { (this._handlers[t] || []).forEach((fn) => fn({ stopPropagation() {}, ...ev, currentTarget: this })); },
    querySelector() { return null; },
    getAttribute() { return null; },
    setAttribute() {},
    set textContent(v) { this._text = v; },
    get textContent() { return this._text; },
  };
  return el;
}

test('引用', '弹窗模板里必须有「打开论文全文」按钮', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  has(src, 'cp-open', 'chat.js 的引用弹窗没有 cp-open 按钮 —— 出处点不回原文');
  has(src, '打开论文全文', '按钮没有可访问的文案');
});

test('引用', '按钮点下去必须调 window.Papers.openPaper(paper_id)', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  // 正则而不是字面量：`e11ccdd` 之后这里是 `openPaper(pid, section)`
  // （引用自带的小节要一起传过去，否则点击又落到论文开头）。守卫的意图
  // 是「转交 Papers.openPaper，而不是在 chat.js 里自己实现一套」——
  // 意图不变，所以放宽的只是参数个数，不是这条守卫本身。
  // `\b` 挡的是 `openPaper(pidx)` 这类。
  ok(/papers\.openPaper\(pid\b/.test(src),
    '点击处理没有转交 window.Papers.openPaper —— 又是一段点了没反应的按钮');
  lacks(src, "window.Chat.toast('论文库面板尚未就绪",
    '仍然走 window.Chat.toast：toast 是本文件的函数声明、没挂在 window.Chat 上，' +
    '这个守卫恒为 false，于是失败提示静默消失');
});

test('引用', '★ 弹窗点「打开论文全文」必须切到论文库视图（否则像点了没反应）', () => {
  /* ⚠ 2026-10-03 补的守卫。
   *
   * `papers.js::openCite` 里**早就**有 `global.setActivity('papers')`，
   * 而且它的注释原文就写着「详情开了但用户还停在聊天页，看起来就是
   * 『点了没反应』」—— 这个失效模式当时**只在 `openCite` 那条入口**
   * 补上了，而**这个弹窗按钮才是用户最常点的出处入口**。
   *
   * 症状：弹窗关闭、聊天页毫无变化，用户以为全文取不到
   * （其实已经取到并落在正确的小节了）。出处是科研工具里唯一能
   * 「回到原文核对」的入口，点不动等于这条引用无法核验。
   */
  const src = readFileSync(CHAT_JS, 'utf8');
  // 取弹窗点击处理那一段，别把别处的 setActivity 也算进来
  const seg = src.slice(src.indexOf("cp-open"), src.indexOf("cp-open") + 1600);
  ok(/setActivity\(\s*['"]papers['"]\s*\)/.test(seg),
    '弹窗的点击处理没有切视图 —— 详情开了但用户还停在聊天页，'
    + '看起来就是「点了没反应」（papers.js 的 openCite 里已经这么修过一次）');
});

test('引用', '拿不到来源时不显示死按钮', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  // 「来源对不上」那条分支必须把按钮藏掉：不给一个点不动的入口
  has(src, "deadBtn.hidden = true",
    '来源对不上时没有隐藏 cp-open —— 界面上留着一个点了没反应的按钮');
});

test('引用', 'paper_id 为空时按钮隐藏，有值时才显示', () => {
  const src = readFileSync(CHAT_JS, 'utf8');
  has(src, 'openBtn.hidden = !pid',
    '按钮显隐没有跟着 paper_id 走');
  has(src, "openBtn.dataset.paperId = pid",
    '按钮没有把 paper_id 挂到 dataset 上，点了不知道打开哪篇');
});

// ── runner ──
let pass = 0, fail = 0;
let group = '';
for (const c of cases) {
  if (c.group !== group) { group = c.group; console.log(`\n【${group}】`); }
  try { c.run(); console.log(`  ✓ ${c.name}`); pass++; }
  catch (e) { console.log(`  ✗ ${c.name}\n      ${e.message}`); fail++; }
}
console.log(`\n${pass} 通过 / ${fail} 失败`);
process.exit(fail ? 1 : 0);
