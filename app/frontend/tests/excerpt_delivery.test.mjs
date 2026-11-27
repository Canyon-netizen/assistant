#!/usr/bin/env node
// app/frontend/tests/excerpt_delivery.test.mjs
//
// 被测对象：**摘录面板的投递** —— 用户点开一篇论文，摘录**真的**出现在
// 详情页上吗？输入框和保存按钮**真的**在 DOM 里吗？
//
// 为什么已经有 excerpts_panel.test.mjs 还要这个
//   那一份的接线段自己写着「真的形状要靠人点，这里只保证『存在且形状对』」，
//   实现上就是**源码正则**：断 `data-excerpt-input` 这个字符串在文件里出现过。
//   它的 `lib()` 还**硬编码 `detailId: 'p1'`** —— 造出了一个生产代码
//   从来没传过的状态，于是面板渲染得好好的，判据全绿。
//
//   而生产里真实发生的是（2026-10-03 实测）：
//     `paintLibrary` 传给 `renderDetailHtml` 的 opts 有 15 个字段，
//     摘录那 7 个（detailId/excerpts/excerptsLoading/excerptsError/
//     excerptDraft/excerptSaving/excerptSaved）**一个都没传**，
//     而 `renderExcerptPanel` 第一行是 `if (!o || !o.detailId) return '';`
//     ⇒ 整块面板返回空串。
//     状态对、`_lib.excerpts` 有数据、GET 返回 200 ——
//     界面上「✍ 记摘录」按钮照常显示（它在详情模板里，不走 renderExcerptPanel），
//     但输入框、保存按钮、摘录正文**全部不存在**。
//     用户一点「记摘录」就**静默无反应**，写入路径 100% 不可达。
//
//   这是「载荷/请求都对，投递断在最后一米」那族缺陷的**第四处**
//   （前三次：状态栏、论文库统计、引用跳小节），也是最重的一处 ——
//   前三次是显示不对，这一次是**功能整个不可达**。
//
// 装置：`_load_papers_dom.mjs`（node:vm 真执行 papers.js + 可观察的简易 DOM）
//
// 运行：node app/frontend/tests/excerpt_delivery.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersDom, settle } from './_load_papers_dom.mjs';

const PID = '2608.06161v1';
const PID2 = '2608.06257v1';
const NOTE = '注意力机制的本质是加权求和';

/** 详情与全文的载荷 —— 与摘录无关的部分，固定住好让断言只盯摘录 */
function baseRoutes(notesRoute) {
  return [
    [/\/api\/papers\/stats/, { status: 'ok', papers: 2, chunks: 20, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, (u) => {
      const id = decodeURIComponent(u.split('/api/papers/')[1].split('/')[0]);
      const m = /section=([^&]*)/.exec(u);
      return { status: 'ok', paper_id: id, section: m ? decodeURIComponent(m[1]) : '',
               text: '正文内容' };
    }],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, notesRoute],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [], total: 0, facets: null }],
    [/\/api\/papers\/[^/?]+$/, (u) => ({
      status: 'ok', id: decodeURIComponent(u.split('/api/papers/')[1]), title: '一篇论文',
    })],
  ];
}

function harness(notesRoute) {
  return loadPapersDom(baseRoutes(notesRoute), { timeScale: 4 });
}

const ONE_NOTE = {
  status: 'ok',
  notes: [{ id: 1, text: NOTE, section: '3.1 Method', paper_exists: true }],
};

// ══════════════════════════════════════════════════════════════════
// 1. 投递本身：1 条摘录 ⇒ 面板、正文、锚点都进 DOM
// ══════════════════════════════════════════════════════════════════

test('真打开一篇论文，摘录面板真的进 DOM', async () => {
  const h = harness(ONE_NOTE);
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.match(html, /data-excerpt-panel=/,
    '摘录面板容器没进 DOM —— opts 里的 detailId 没传到 renderExcerptPanel');
});

test('摘录正文与小节锚点都渲染出来（不是只渲染一个空壳面板）', async () => {
  const h = harness(ONE_NOTE);
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.ok(html.includes(NOTE), '摘录正文没渲染出来');
  assert.match(html, /excerpt-sec/, '小节锚点没渲染 —— 摘录的全部意义就是「记在哪一节」');
  assert.ok(html.includes('3.1 Method'), '小节名没显示出来');
});

// ══════════════════════════════════════════════════════════════════
// 2. 写入路径必须可达（这才是这个缺陷最重的地方）
// ══════════════════════════════════════════════════════════════════

test('输入框与保存按钮必须和列表在同一屏——否则「记摘录」是个死按钮', async () => {
  const h = harness(ONE_NOTE);
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  // 缺陷当天就是这个形态：按钮在、面板不在。
  // 用户看见「✍ 记摘录」，一点静默无反应（focus 找不到控件）。
  assert.ok(html.includes('记摘录'), '详情页连入口按钮都没有');
  assert.match(html, /data-excerpt-input/,
    '摘录输入框不在 DOM 里 ⇒ 点「记摘录」静默无反应，写入路径不可达');
  assert.match(html, /data-act="excerpt-save"/, '保存按钮不在 DOM 里');
});

test('点「✍ 记摘录」能真的聚焦到输入框（不是静默失败）', async () => {
  const h = harness(ONE_NOTE);
  await h.Papers.openPaper(PID);
  await settle();
  // 装置已按真浏览器语义改：`[data-x]` 找不到时给 `null`（不是空 div）。
  const box = h.win.document.querySelector('[data-excerpt-input]');
  assert.ok(box, '装置在 DOM 里找不到摘录输入框');
  let focused = false;
  box.focus = () => { focused = true; };
  // onPanelClick 走的是 `e.target.closest('[data-act]')` 再
  // `getAttribute('data-act')` —— 两跳都得给对，只塞 `dataset` 是没用的
  // （第一版就是这么写的，结果是判据自己的错，报错指向了产品）。
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'excerpt' : null) };
  h.Papers.onPanelClick({
    target: { closest: (sel) => (sel === '[data-act]' ? fakeAct : null) },
  });
  assert.ok(focused, '点了「记摘录」但输入框没被聚焦 —— 用户看不到任何反应');
});

// ══════════════════════════════════════════════════════════════════
// 3. 负控：读取的三种状态必须是三句互不冒充的话
// ══════════════════════════════════════════════════════════════════

test('负控·一条都没有：说「还没有摘录」，不说别的', async () => {
  const h = harness({ status: 'ok', notes: [] });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.ok(/还没有摘录|没有摘录/.test(html), '空态引导没出来');
  assert.ok(!/excerpt-error/.test(html), '空态不该渲染成错误');
});

test('负控·在途：说「正在读取摘录」，绝不渲染成「还没有摘录」', async () => {
  // 服务器回了 200 但 promise 不 settle —— 本项目实测过这个内建浏览器的行为。
  const h = harness('HANG');
  await h.Papers.openPaper(PID);
  await settle(300);
  const html = h.html('papers-detail');
  assert.ok(html.includes('正在读取摘录'),
    '在途没有任何提示 —— 静默的等待和空态在界面上长得一模一样');
  assert.ok(!/还没有摘录/.test(html),
    '★ 在途被渲染成了「还没有摘录」：用户会以为之前的摘录白记了');
});

test('负控·读取失败：说清失败原因，且绝不渲染成「还没有摘录」', async () => {
  // 用后端真实的 `status: 'error'` 契约，不造 rejected promise ——
  // 后者在这个装置里走的分支与生产不同，判据会测错东西。
  const h = harness({ status: 'error', error: '模拟：后端 500' });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.match(html, /excerpt-error/, '读取失败没有错误标记');
  assert.ok(html.includes('读取摘录失败'),
    '没说清是哪一步失败 —— 用户不知道该重试还是该检查网络');
  assert.ok(!/还没有摘录/.test(html),
    '★ 失败被渲染成「还没有摘录」：两个互相矛盾的结论并列，下一步完全不同');
});

test('读取失败时写入路径仍然可达（别把功能一起删掉）', async () => {
  // renderExcerptPanel 里那条提前返回只该挡**列表**，不该挡**写入**：
  // 读列表失败时用户仍然应该能记新摘录。
  const h = harness({ status: 'error', error: '模拟：后端 500' });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.match(html, /data-excerpt-input/, '读失败把写入路径一起删了');
  assert.match(html, /data-act="excerpt-save"/, '读失败把保存按钮一起删了');
});

test('没打开任何论文时，详情区不该有摘录面板', async () => {
  // 守 `if (!o || !o.detailId) return ''` 这道守卫在**生产路径**上的表现 ——
  // 没有论文锚点时渲染出 `data-excerpt-panel="undefined"` 是错的。
  const h = harness(ONE_NOTE);
  await h.Papers.loadLibrary();
  await settle();
  const html = h.html('papers-detail');
  assert.ok(!/data-excerpt-panel/.test(html),
    '没打开论文却渲染出了摘录面板（锚点会变成 undefined）');
});

test('导出接口：不给 detailId 就得返回空串（守卫是导出契约的一部分）', async () => {
  // 上一条在生产路径上够不到这道守卫 —— `openPaper` 第三行就设了 detailId，
  // 而没打开论文时 `paintLibrary` 走的是 `detail.innerHTML = ''` 那条 else 分支，
  // **压根不调 renderDetailHtml**（实测：删掉守卫，生产路径 0 条判据会红）。
  //
  // 但 `renderExcerptPanel` 是**挂在 window.Papers 上的导出函数**，
  // 守卫对它自己的契约仍然有意义：没有锚点时必须返回空串，
  // 而不是渲染出 `data-excerpt-panel="undefined"`。这条守的是导出接口。
  assert.equal(harness(ONE_NOTE).Papers.renderExcerptPanel({}), '',
    '没给 detailId 却渲染出了内容');
  assert.equal(harness(ONE_NOTE).Papers.renderExcerptPanel(null), '',
    '传 null 也必须安静返回空串');
  assert.match(
    harness(ONE_NOTE).Papers.renderExcerptPanel({ detailId: 'p1', excerpts: [] }),
    /data-excerpt-panel="p1"/,
    '给了 detailId 反而不出面板 —— 守卫写反了',
  );
});

// ══════════════════════════════════════════════════════════════════
// 4. 切论文：状态必须清空并换成新论文自己的
// ══════════════════════════════════════════════════════════════════

// ══════════════════════════════════════════════════════════════════
// 6. 草稿：用户正在打的字不能被一次重画吃掉
// ══════════════════════════════════════════════════════════════════

test('用户正在打的字不能因为一次重画而消失', async () => {
  const h = harness(ONE_NOTE);
  await h.Papers.openPaper(PID);
  await settle();
  const box = h.win.document.querySelector('[data-excerpt-input]');
  assert.ok(box, '没有输入框');
  box.value = '我正在打的半句';
  // ⚠ `e.target` 在真浏览器里**就是**那个 textarea（事件从它冒泡上来），
  //   而产品代码读的正是 `t.value` —— 所以 `value` 必须挂在 **target** 上。
  //   第一版挂在了 `closest()` 的返回值上，于是 `t.value` 是 undefined，
  //   `_lib.excerptDraft` 被写成 `''`，判据红，报错却指向产品。
  //   （装置不忠实于平台契约会把好代码判成坏的 —— 今天第四次。）
  h.Papers.onPanelInput({
    target: {
      value: '我正在打的半句',
      closest: (sel) => (sel === '[data-excerpt-input]' ? box : null),
    },
  });
  // 触发一次重画（产品里任何一次 paintLibrary 都可能走到，
  // 最容易踩到的是**保存失败**的 catch 分支）
  h.Papers.loadStats();
  await settle();
  const html = h.html('papers-detail');
  assert.ok(html.includes('我正在打的半句'),
    '★ 一次重画就把用户正在打的字清空了 —— 保存失败时用户得从头再打一遍');
});

test('换论文后第二篇读取失败：不得残留第一篇的摘录', async () => {
  // 这条守的是 openPaper 开头那行清状态。第一篇读成功、第二篇读失败时，
  // 如果没清，`_lib.excerpts` 还是第一篇的 —— 用户在第二篇页面上
  // 看到的是**上一篇论文的摘录**，而且还标着第一篇的小节。
  const route = (u) => {
    const m = /paper_id=([^&]*)/.exec(u);
    if (!m) return { status: 'ok', notes: [] };
    const pid = decodeURIComponent(m[1]);
    if (pid === PID) {
      return { status: 'ok', notes: [{ id: 1, text: NOTE, section: '3.1 Method',
                                       paper_exists: true }] };
    }
    return { status: 'error', error: '模拟：第二篇读取失败' };
  };
  const h = harness(route);
  await h.Papers.openPaper(PID);
  await settle();
  assert.ok(h.html('papers-detail').includes(NOTE), '第一篇的摘录没出来');

  await h.Papers.openPaper(PID2);
  await settle();
  const html = h.html('papers-detail');
  assert.ok(!html.includes(NOTE),
    '★ 第一篇的摘录残留在第二篇页面上 —— 张冠李戴且标着别的小节');
  // 读失败时列表被 `if (o.excerptsLoading || o.excerptsError) return` 挡住了，
  // 所以「上一条的正文」这条路观察不到 —— 残留真正显形的地方是**头部计数**：
  // 第二篇明明一条都没读到，头却写着上一轮的条数。
  //
  // ⚠ 2026-10-04 改了断言的**形状**（`— 条` → `—`）：头部那段现在由纯函数
  //   `excerptCountText` 整体产出，「 条」后缀挪进了函数里。
  //   这**不是**削弱 —— 意图（不得出现上一轮的数字）原样保留，
  //   而且下面补了一条更直接的「不许含数字」断言。
  assert.match(html, /excerpt-count">—/,
    '★ 第二篇一条摘录都没读到，头部却显示上一轮的条数 —— 界面在报一个不存在的数');
  // ⚠ 2026-10-04 加：上一条只查「是 —」，而「上一轮**恰好**是 200 条」
  //   时头部会渲染成 `共 200 条` —— 那形态**不含破折号**，只查 — 会漏。
  //   ⇒ 断的是「不含任何数字」这个更本质的不变量。
  const head2 = /excerpt-count[^>]*>([^<]*)</.exec(html);
  assert.doesNotMatch(head2[1], /\d/,
    `★ 头部报了一个不存在的数字：${head2[1]}`);
  assert.match(html, /excerpt-error/, '第二篇读取失败必须说出来，而不是留一片空白');
});

test('换一篇论文：上一轮的摘录不能残留，请求要打到新论文上', async () => {
  const perPid = (u) => {
    const pid = decodeURIComponent(/paper_id=([^&]*)/.exec(u)[1]);
    return { status: 'ok', notes: [{
      id: pid === PID ? 1 : 2,
      text: pid === PID ? NOTE : '第二篇的摘录标记',
      section: pid === PID ? '3.1 Method' : '1.0 Intro',
      paper_exists: true,
    }] };
  };
  const h = harness(perPid);
  await h.Papers.openPaper(PID);
  await settle();
  assert.ok(h.html('papers-detail').includes(NOTE), '第一篇的摘录没出来');

  await h.Papers.openPaper(PID2);
  await settle();
  const html = h.html('papers-detail');
  assert.ok(html.includes('第二篇的摘录标记'), '第二篇的摘录没出来');
  assert.ok(!html.includes(NOTE), '★ 第一篇的摘录残留在第二篇页面上 —— 张冠李戴');
  const lastNote = h.calls.filter((u) => u.includes('/api/memory/notes')).pop();
  assert.ok(lastNote.includes(encodeURIComponent(PID2)),
    '摘录请求没有按新论文的 paper_id 走');
});

// ══════════════════════════════════════════════════════════════════
// 5. 保存侧：点「保存摘录」要真的发出去，并且给得出确认
// ══════════════════════════════════════════════════════════════════

/** GET 走 ?paper_id=… 的那条 URL；POST 打的是裸 `/api/memory/notes`，据此分家 */
function notesRouteBothWays(getNotes) {
  return (u) => (/paper_id=/.test(u)
    ? getNotes(u)
    : { status: 'ok', notes: [{ id: 9, text: '刚存进去的', section: '3.1 Method',
                                paper_exists: true }] });
}

async function saveViaPanel(h, text) {
  // onPanelClick 的 excerpt-save 分支要两跳都对：
  //   closest('[data-act]')  → 拿得到 data-act
  //   closest('[data-excerpt-panel]') → 非空，才从输入框取字
  const box = h.win.document.querySelector('[data-excerpt-input]');
  assert.ok(box, '没有输入框，保存无从谈起');
  box.value = text;
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'excerpt-save' : null) };
  h.Papers.onPanelClick({
    target: { closest: (sel) => (sel === '[data-act]' ? fakeAct
                                  : sel === '[data-excerpt-panel]' ? {} : null) },
  });
  await settle();
}

test('点「保存摘录」要真的 POST 出去，带上论文与小节', async () => {
  const h = harness(notesRouteBothWays(() => ({ status: 'ok', notes: [] })));
  await h.Papers.openPaper(PID);
  await settle();
  await saveViaPanel(h, '我记下的这句话');

  const posts = h.optLog.filter((o) => o.method === 'POST');
  assert.equal(posts.length, 1, `保存摘录没有发出 POST（实际 ${posts.length} 次）`);
  const body = JSON.parse(posts[0].body);
  assert.equal(body.paper_id, PID, '写入没有锚定到当前论文');
  assert.equal(body.text, '我记下的这句话',
    '★ 输入框里打的字没进去 —— 用户明明打了字、点保存却存了个空串');
});

test('保存成功后界面上有确认（不是静默）', async () => {
  const h = harness(notesRouteBothWays(() => ({ status: 'ok', notes: [] })));
  await h.Papers.openPaper(PID);
  await settle();
  await saveViaPanel(h, '一句话');
  const html = h.html('papers-detail');
  assert.ok(/excerpt-saved/.test(html),
    '保存后界面上没有任何确认 —— 用户不知道到底存没存进去');
});

// ══════════════════════════════════════════════════════════════════
// 3. 截断可见性必须真的投递到界面上（2026-10-04）
// ══════════════════════════════════════════════════════════════════
//
// ⚠⚠ 这一节整节都是新加的，因为**上一版的整套判据都在绕过投递**。
//
// `excerpt_loss_visible.test.mjs` 里每一条都是
//     P.excerptListHtml(rows, { total: 201 })
// —— **自己把该验的那个值喂了进去**。于是它断的是渲染函数，
// 而缺陷恰恰在投递上：
//     `_lib.excerptsTotal`  在 loadExcerpts（:3791）里正确填了
//     `o.excerptsTotal`     被 renderExcerptPanel 读了（:2794 那行 opts.total）
//     而构造 opts 的地方     **没有这个键** ⇒ 恒 undefined
// ⇒ 底部那句「只显示最早的 200 条，这篇共有 201 条」**从没出现过**。
//   后端 2026-10-03 加的 `total` 键，连同那段三态纪律，全在死路上。
//
// ⇒ 下面每条都**走真装置**：真 openPaper、真 fetch、真 paintLibrary。
//   这正是本文件头记的「载荷/请求都对，投递断在最后一米」那一族。

const SHOWN = 200;
const MANY = Array.from({ length: SHOWN }, (_, i) => ({
  id: i + 1, text: `第 ${i + 1} 条摘录`, section: '3.1 Method', paper_exists: true,
}));

test('★ 截断了就必须在界面上说（后端给了 total，投递没断）', async () => {
  const h = harness({ status: 'ok', notes: MANY, count: SHOWN, total: 201 });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.match(html, /只显示最早的/,
    '★ 底部那句「只显示最早的 N 条，这篇共有 M 条」没渲染出来 —— '
    + '要么 total 没读到，要么 opts 投递断了');
  assert.ok(html.includes('201'),
    '★ 没说共有多少条。实测形态：铺 200 条 → 记第 201 条 → POST 回 ok、'
    + '界面弹「✓ 已保存」→ 而列表里没有刚记的那条（被 limit 砍掉的是**最新**那批）');
});

test('★ 头部计数必须是**总数**不是本页返回条数', async () => {
  const h = harness({ status: 'ok', notes: MANY, count: SHOWN, total: 201 });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  const head = /excerpt-count[^>]*>([^<]*)</.exec(html);
  assert.ok(head, '摘录面板头部没有计数徽标');
  assert.match(head[1], /201/,
    `头部显示「${head[1]}」—— 那不是这篇的摘录总数`
    + '（头部是扫视时唯一会读到的那个数字，底部解释了拆分，头部却在说返回条数）');
  assert.doesNotMatch(head[1], /已显示/,
    'total 已经拿到了却还在说「已显示」—— 那一档是给**读不到** total 用的');
});

test('★ 后端没给 total 时不许说成「一共 0 条」（读不到不是没有）', async () => {
  for (const t of [{}, { total: null }]) {
    const payload = Object.assign({ status: 'ok', notes: MANY, count: SHOWN }, t);
    const h = harness(payload);
    await h.Papers.openPaper(PID);
    await settle();
    const html = h.html('papers-detail');
    const head = /excerpt-count[^>]*>([^<]*)</.exec(html);
    assert.ok(head, '摘录面板头部没有计数徽标');
    assert.doesNotMatch(head[1], /共 0 条/,
      `total=${JSON.stringify(t.total)} 时头部说「${head[1]}」`);
    assert.match(head[1], /已显示/,
      `total 读不到时该说「已显示 N 条」（确知有 N 条在屏幕上，`
      + `不声称那就是全部）：「${head[1]}」`);
  }
});

test('负控·total 等于返回条数时不得报截断', async () => {
  const h = harness({ status: 'ok', notes: MANY, count: SHOWN, total: SHOWN });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.doesNotMatch(html, /只显示最早的/,
    '没有截断却报了截断 —— 那是无中生有的噪音');
  const head = /excerpt-count[^>]*>([^<]*)</.exec(html);
  assert.match(head[1], /共 200 条/, '头部该给总数 200：' + head[1]);
});

// ══════════════════════════════════════════════════════════════════
// 4. 锚点不能跨篇残留 —— 这一族里**最重**的一处：它写错库
// ══════════════════════════════════════════════════════════════════
//
// 缺陷（2026-10-04 实测复现）：
//   `_lib.ftName` 全文件只有一个赋值点（`loadFulltext`，papers.js:4380），
//   而 `openPaper`（:4186）与 `closeDetail`（:4276）的重置块**都没有它**。
//   `saveExcerpt`（:3870）用
//       section: String(_lib.ftName || currentSectionLabel(_lib) || '')
//   而 `openPaper` 已把 `fulltext` 置 null ⇒ `currentSectionLabel` 恒返回 ''
//   ⇒ 那个陈旧值是**唯一**可取值 ⇒ B 的摘录落库时带着 A 的小节名。
//   后端 `server.py:902` 原样 `section=str(body.get("section") or "")` 存进去。
//
// 为什么这一族里最重：前面几处（detailId / excerptsTotal）都是**显示不对**，
//   这一处是**写错库**，而且界面上显示「✓ 已保存」—— 静默的、可回不去的。
//
// ⚠ 复现踩过的两个坑都记在这里，因为它们长得和「没复现」一模一样：
//   ① 装置的 `document.querySelector('[data-x]')` 返回的是**含该字符串的容器
//      元素**，它的 `closest()` 恒为 `null` ⇒ 用 `onPanelInput` 喂不进草稿。
//   ② 装置把 **url 记在 `calls`、请求体记在 `optLog`**，两个数组在 fetch 里
//      同序 push；而 papers.js 的 `fetch(url, {method,body})` 不把 url 塞进
//      opts ⇒ 只看 optLog 会以为「POST 次数 = 0」。

const PID_B = '2608.06257v1';
const SEC_A = '2.1 Related Work';

/** 全文路由带 sections，让小节按钮真的能渲染出来并被点到 */
function anchoredRoutes() {
  return [
    [/\/api\/papers\/stats/, { status: 'ok', papers: 2, chunks: 20, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, (u) => {
      const id = decodeURIComponent(u.split('/api/papers/')[1].split('/')[0]);
      const m = /section=([^&]*)/.exec(u);
      const sec = m ? decodeURIComponent(m[1]) : '';
      return {
        status: 'ok', paper_id: id, section: sec, section_missing: false,
        text: sec ? `${sec} 的正文` : '整篇正文',
        chars: 100, total_chars: 100, truncated: false,
        source: 'chunks', chunks: 5, overlap_trimmed: false,
        sections: [SEC_A, '3 Method'], matched_sections: sec ? [sec] : [],
      };
    }],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, { status: 'ok', notes: [] }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [{ id: PID }, { id: PID_B }],
                          total: 2, facets: null }],
    [/\/api\/papers\/[^/?]+$/, (u) => ({
      status: 'ok', id: decodeURIComponent(u.split('/api/papers/')[1]), title: '一篇论文' })],
  ];
}

/** 抓真的那一次 POST /api/memory/notes 的 body */
function notePosts(h) {
  const out = [];
  for (let i = 0; i < h.optLog.length; i++) {
    const o = h.optLog[i] || {};
    if (o.method !== 'POST') continue;
    if (!/\/api\/memory\/notes/.test(String(h.calls[i] || ''))) continue;
    try { out.push(JSON.parse(o.body)); } catch (_) { out.push({ __raw: String(o.body) }); }
  }
  return out;
}

/** 走真委托：打一段字（onPanelInput）再点保存（onPanelClick） */
async function typeAndSave(h, text) {
  const box = h.win.document.querySelector('[data-excerpt-input]');
  assert.ok(box, '装置在 DOM 里找不到摘录输入框 —— 判据自己的错，不是产品的');
  box.value = text;
  h.Papers.onPanelInput({ target: box });
  await settle();
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'excerpt-save' : null) };
  h.Papers.onPanelClick({
    target: {
      closest: (sel) => (sel === '[data-excerpt-panel]' ? {}
        : sel === '[data-act]' ? fakeAct : null),
    },
  });
  await settle();
}

/** A 篇点进一个小节 → 回列表 → 打开 B 篇（B 还没看全文） */
async function openAThenB() {
  const h = loadPapersDom(anchoredRoutes(), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  await h.Papers.loadFulltext(SEC_A);
  await settle();
  h.Papers.closeDetail();
  await settle();
  await h.Papers.openPaper(PID_B);
  await settle();
  return h;
}

test('★ 换论文后保存摘录，锚点不许用上一篇的小节名（会写错库）', async () => {
  const h = await openAThenB();
  await typeAndSave(h, 'B 的摘录内容');
  const posts = notePosts(h);
  assert.equal(posts.length, 1, `应恰好发出 1 次保存，实际 ${posts.length} 次`);
  assert.equal(posts[0].paper_id, PID_B, '保存的 paper_id 不是当前这篇');
  assert.notEqual(posts[0].section, SEC_A,
    `B 的摘录被锚到 A 的小节「${SEC_A}」—— 这条记录会永久写进库，`
    + '界面上却显示「✓ 已保存」');
  // B 还没看全文 ⇒ 它**没有**任何小节锚点，正确答案是空字符串
  assert.equal(posts[0].section, '',
    'B 的详情页没加载任何小节，锚点应当是空串，实际「' + posts[0].section + '」');
});

test('负控·本篇的小节名仍要正常落库（别把锚点一起修没了）', async () => {
  const h = loadPapersDom(anchoredRoutes(), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  await h.Papers.loadFulltext(SEC_A);
  await settle();
  await typeAndSave(h, 'A 的摘录内容');
  const posts = notePosts(h);
  assert.equal(posts.length, 1, `应恰好发出 1 次保存，实际 ${posts.length} 次`);
  assert.equal(posts[0].section, SEC_A,
    `A 自己那一节的锚点没落库：「${posts[0].section}」`);
});

test('负控·closeDetail 之后 ftName 必须清（返回列表再进来是常规路径）', async () => {
  const h = loadPapersDom(anchoredRoutes(), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  await h.Papers.loadFulltext(SEC_A);
  await settle();
  assert.equal(h.Papers.lib.ftName, SEC_A, '装置没走到 loadFulltext，判据自己的错');
  h.Papers.closeDetail();
  await settle();
  assert.equal(h.Papers.lib.ftName, '',
    'closeDetail 之后还留着「' + h.Papers.lib.ftName + '」—— '
    + '下次打开任意一篇都会用它当锚点');
});

test('负控·openPaper 开头就必须清（在途状态，不是等 closeDetail）', async () => {
  const h = loadPapersDom(anchoredRoutes(), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  await h.Papers.loadFulltext(SEC_A);
  await settle();
  // ⚠ 不经 closeDetail，直接开下一篇 —— 引用跳转（chat.js 的 openCite）
  //   走的就是这条路，那条路上根本没有 closeDetail
  await h.Papers.openPaper(PID_B);
  assert.equal(h.Papers.lib.ftName, '',
    'openPaper 之后还留着「' + h.Papers.lib.ftName + '」');
});

// ══════════════════════════════════════════════════════════════════
// 5. 「保存失败」不许被渲染成「读取失败」—— 那会把用户已有的摘录整块藏掉
// ══════════════════════════════════════════════════════════════════
//
// 缺陷（2026-10-04 真装置实测复现）：
//   `renderExcerptPanel` 的提前返回（papers.js:2839）
//       if (o.excerptsLoading || o.excerptsError) return h + '</div>';
//   它是为「**读**失败 vs 你一条还没有」设计的 —— 那两个结论对用户意味着
//   完全不同的下一步（重试 vs 去记一条），并列显示等于没提示。这条设计是对的。
//
//   但 `excerptsError` 是**读/写共用**的字段：
//     · `loadExcerpts` 的 catch 写它（:3853）  —— 读失败
//     · `saveExcerpt` 的 catch 也写它（:3892）  —— **写**失败
//     · `saveExcerpt` 的空文本分支也写它（:3865）—— 写失败
//   ⇒ **保存失败被当成读取失败渲染** ⇒ 列表整块不渲染。
//
//   实测（真装置，同一份 5 条摘录）：
//     保存成功：列表 5 → 5，`_lib.excerpts` 5 条，错误区空
//     保存失败：列表 5 → 0，**`_lib.excerpts` 仍 5 条**，错误区有值
//               界面上**看不到任何一条旧摘录的文字**
//   ⇒ 数据一条不少，界面说「没有」。用户刚给自己记的东西视野里没了。
//
// ⚠ **两条触发路径**，且更常见的那个是「点空输入框直接点保存」：
//   `onPanelClick:4541` 会先把 `box.value` 取回 `_lib.excerptDraft`，
//   空框 ⇒ 空串 ⇒ 命中 :3863 的空文本分支 ⇒ 同样走 `excerptsError`。

const FIVE_NOTES = {
  status: 'ok',
  total: 5,
  notes: [
    { id: 1, text: '摘录一：双塔编码器做稠密检索', section: '1 Intro', paper_exists: true },
    { id: 2, text: '摘录二：分块策略影响召回', section: '2 Method', paper_exists: true },
    { id: 3, text: '摘录三：对比学习需要负样本', section: '2 Method', paper_exists: true },
    { id: 4, text: '摘录四：消融实验的结论', section: '4 Exp', paper_exists: true },
    { id: 5, text: '摘录五：局限与未来工作', section: '5 Conclusion', paper_exists: true },
  ],
};

/**
 * 同一个 `/api/memory/notes` 路由服务 GET 与 POST，而装置的路由函数
 * **只收 url**（`_load_papers_dom.mjs:156`）⇒ 只能按**调用次序**分：
 * 第 1 次 = 打开时的读取，第 2 次 = 保存，第 3 次起 = 保存成功后的 reload。
 */
function splitErrRoutes(saveOutcome) {
  let n = 0;
  return [
    [/\/api\/papers\/stats/, { status: 'ok', papers: 2, chunks: 20, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, { status: 'ok', paper_id: PID, text: '正文' }],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, () => {
      n += 1;
      if (n === 2) {
        return saveOutcome === 'error'
          ? { status: 'error', error: '写入失败：数据库被锁' }
          : { status: 'ok', truncated: false, stored_chars: 10, total_chars: 10 };
      }
      return FIVE_NOTES;
    }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [{ id: PID }], total: 1, facets: null }],
    [/\/api\/papers\/[^/?]+$/, { status: 'ok', id: PID, title: '一篇论文' }],
  ];
}

function itemCount(html) {
  return (html.match(/class="excerpt-item"/g) || []).length;
}

/** 真打字（可为 null = 不打，走空框保存）+ 真点保存 */
async function saveWith(h, text) {
  const box = h.win.document.querySelector('[data-excerpt-input]');
  assert.ok(box, '装置在 DOM 里找不到摘录输入框 —— 判据自己的错');
  if (text !== null) {
    box.value = text;
    h.Papers.onPanelInput({ target: box });
    await settle();
  }
  const fakeAct = { getAttribute: (k) => (k === 'data-act' ? 'excerpt-save' : null) };
  h.Papers.onPanelClick({
    target: {
      closest: (sel) => (sel === '[data-excerpt-panel]' ? {}
        : sel === '[data-act]' ? fakeAct : null),
    },
  });
  await settle();
  return h.html('papers-detail');
}

test('★ 保存失败时用户已有的摘录必须还在（数据没丢，界面不许说「没有」）', async () => {
  const h = loadPapersDom(splitErrRoutes('error'), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  assert.equal(itemCount(h.html('papers-detail')), 5, '前置：应有 5 条摘录');

  const after = await saveWith(h, '新记的一条摘录');

  assert.ok(Array.isArray(h.Papers.lib.excerpts) && h.Papers.lib.excerpts.length === 5,
    '状态里的摘录被清空了 —— 那就不只是显示问题');
  assert.equal(itemCount(after), 5,
    `保存失败后列表只剩 ${itemCount(after)} 条：用户刚给自己记的东西`
    + '从视野里消失了，而数据一条不少');
  assert.match(after, /摘录一|摘录五/,
    '界面上看不到任何一条旧摘录的文字 —— 看起来像「我的摘录被清空了」');
  assert.match(after, /excerpt-error/,
    '保存失败的原因必须说出来（这条是同一次改动要保住的行为）');
});

test('★ 点空输入框保存也不能把列表藏掉（更容易触发的同一条路径）', async () => {
  const h = loadPapersDom(splitErrRoutes('ok'), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  assert.equal(itemCount(h.html('papers-detail')), 5, '前置：应有 5 条摘录');

  // ⚠ 不打字，直接点保存 —— `onPanelClick:4541` 会取回空串
  const after = await saveWith(h, null);

  assert.equal(itemCount(after), 5,
    '空内容保存后列表只剩 ' + itemCount(after) + ' 条 —— '
    + '而 `_lib.excerpts` 里 5 条一条不少');
  assert.match(after, /不能为空/,
    '空内容保存必须说清为什么（这是写入路径的正常反馈，不是故障）');
});

test('负控·读取失败时列表**应该**不渲染（那不是缺陷，是那次的正确行为）', async () => {
  // 读失败 ⇒ `_lib.excerpts` 一直是 null ⇒ 列表确实不可用
  // ⇒ 渲染「⚠ 读取摘录：<原因>」而不给一个空列表，是对的设计
  const h = harness({ status: 'error', error: '炸了' });
  await h.Papers.openPaper(PID);
  await settle();
  const html = h.html('papers-detail');
  assert.equal(h.Papers.lib.excerpts, null, '前置：读失败时 excerpts 应为 null');
  assert.doesNotMatch(html, /摘录正文|excerpt-item/,
    '读失败时渲染了一个列表 —— 那是「把读不到说成没有」');
  assert.match(html, /excerpt-error/, '读失败的原因必须说出来');
});

test('负控·保存失败的原因必须与读取失败的原因措辞不同（用户要能分清）', async () => {
  const h = loadPapersDom(splitErrRoutes('error'), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  const after = await saveWith(h, '新记的一条摘录');
  const errTxt = /class="excerpt-error[^"]*"[^>]*>([^<]*)</.exec(after);
  assert.ok(errTxt, '保存失败没有错误区\n' + after.slice(0, 600));
  assert.match(errTxt[1], /保存/,
    `保存失败的原因写成了「${errTxt[1]}」—— 用户分不清是哪一步坏了`);
  assert.doesNotMatch(errTxt[1], /读取摘录/,
    `保存失败被写成了读取失败：「${errTxt[1]}」`);
});

test('★ 第二次保存成功必须清掉上一次的失败提示（不许两个结论同屏）', async () => {
  // ⚠ 这条是变异 6 打出来的：我原本以为「写之前不清旧错误」会被措辞那条抓住，
  //   实测 rc=0 —— 因为我**从来没验过连续两次保存**。
  //   缺陷形态与本族同源：「✓ 已保存」和「⚠ 保存摘录失败」同屏出现，
  //   两个互相矛盾的结论，而用户要的下一件事（重试 vs 继续）是相反的。
  //
  // ⚠ 路由必须**自己按次序**分（第 1 次读 / 第 2 次保存失败 / 第 3 次保存成功 /
  //   第 4 次起 = 保存后的 reload）。装置的路由函数只收 url，拿不到 method。
  let n = 0;
  const routes = [
    [/\/api\/papers\/stats/, { status: 'ok', papers: 2, chunks: 20, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers\/[^/?]+\/fulltext/, { status: 'ok', paper_id: PID, text: '正文' }],
    [/\/api\/papers\/[^/?]+\/figures/, { status: 'ok', figures: [] }],
    [/\/api\/memory\/notes/, () => {
      n += 1;
      if (n === 2) return { status: 'error', error: '写入失败：数据库被锁' };
      if (n === 3) return { status: 'ok', truncated: false, stored_chars: 8, total_chars: 8 };
      return FIVE_NOTES;
    }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/papers\?/, { status: 'ok', papers: [{ id: PID }], total: 1, facets: null }],
    [/\/api\/papers\/[^/?]+$/, { status: 'ok', id: PID, title: '一篇论文' }],
  ];
  const h = loadPapersDom(routes, { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();

  const bad1 = await saveWith(h, '第一条');
  assert.match(bad1, /excerpt-save-error/, '前置：第一次保存失败应有提示');
  assert.doesNotMatch(bad1, /✓ 已保存/, '前置：第一次保存不该显示「已保存」');
  assert.ok(h.Papers.lib.excerptSaveError, '前置：状态里应有写入错误');

  const ok2 = await saveWith(h, '第二条');
  assert.equal(h.Papers.lib.excerptSaveError, '',
    '保存成功之后写入错误位应当被清空，实际仍是「' + h.Papers.lib.excerptSaveError + '」');
  assert.doesNotMatch(ok2, /excerpt-save-error/,
    '第二次保存成功了，第一次的失败提示还挂着 —— 同屏两个互相矛盾的结论');
  assert.match(ok2, /✓ 已保存/, '第二次保存成功必须有确认');
  assert.equal(itemCount(ok2), 5, '保存成功后列表照旧在（5 条）');
});

// ══════════════════════════════════════════════════════════════════
// 6. 全文查找的三个状态必须随切篇清掉（绊线：今天不可达，但不许留雷）
// ══════════════════════════════════════════════════════════════════
//
// `ftFindScope` / `ftFindQ` / `ftFindCur` 写在全文内查找这条路上，
// 而 `openPaper` / `closeDetail` 的重置块原先**都没有它们**。
//
// ⚠ 已实测：今天**结构上不可达**。`ftFindScope()` 确实优先用记下的值
//   （`sc.text != null` 就直接返回 ⇒ 换论文后给的是**上一篇的全文**），
//   但它的全部消费点（`[data-ftfind]` 委托 + ↑/↓ 两个按钮）连同查找框
//   **全在 `renderFulltextHtml` 的输出里**，而 `fulltext === null` 时
//   该面板不渲染 ⇒ 换到 B 篇后那几个节点一个都不在。
//   （证据：`.cache/probe/mvs_probe_ftfind_stale.mjs`，走真装置比 innerHTML。
//   ⚠ 那份探针第一版用 `querySelector('[data-act="ft-find-next"]')` 判断，
//   而装置对带 `="..."` 的写法一律返回空 div ⇒ 恒真，报了假阳性；
//   改用 innerHTML 才是事实。）
//
// ⇒ 所以这三条是**绊线**，不是缺陷守卫：它们的作用是
//   「哪天有人把查找框提到全文面板之外（一个很自然的重构），
//   这里立刻变红」，而不是证明今天有个能点的坏路径。

const FIND_KEYS = ['ftFindScope', 'ftFindQ', 'ftFindCur'];

async function searchThenSwitchPaper() {
  const h = loadPapersDom(splitErrRoutes('ok'), { timeScale: 4 });
  await h.Papers.openPaper(PID);
  await settle();
  await h.Papers.loadFulltext('');
  await settle();
  const box = h.win.document.querySelector('[data-ftfind]');
  assert.ok(box, '前置：全文加载后查找框应存在');

  // ① 打字：走真 input 委托。⚠ 必须同时给**真元素**赋值 ——
  //    `ftFindStep`（:3267）是从 `document.querySelector('[data-ftfind]').value`
  //    读的，不是从事件对象读的。第一版只喂了假事件 ⇒ `q` 取到空串 ⇒
  //    结果区是「没有命中」。
  box.value = '正文';
  h.Papers.onPanelInput({
    target: { value: '正文', closest: (s) => (s === '[data-ftfind]' ? {} : null) },
  });
  await settle();

  // ② 点 ↓ 一次，让 `ftFindCur` 真的前进 ——
  //    :3251 打查询只把它重置成 -1，光打字它恒为 -1。
  h.Papers.onPanelClick({
    target: {
      closest: (s) => (s === '[data-act]'
        ? { getAttribute: (k) => (k === 'data-act' ? 'ft-find-next' : null) }
        : null),
    },
  });
  await settle();

  // ⚠ 前置查在**切篇之前**。第一版查在切篇之后，于是断言「应当有残留值」
  //   而实测已是 null ⇒ 三条绊线全红，看起来像「修复没生效」，
  //   实际是我把断言写反了。
  //
  // ⚠ 只查**状态值**，不查结果区的 DOM 文本：装置的
  //   `querySelector('[data-ftfind-out]')` 在这个场景下取不到节点，
  //   而状态值是真装置跑出来的、可信的（探针实测：ftFindCur=0、ftFindQ="正文"）。
  const seen = {
    ftFindScope: h.Papers.lib.ftFindScope,
    ftFindQ: h.Papers.lib.ftFindQ,
    ftFindCur: h.Papers.lib.ftFindCur,
  };
  assert.ok(seen.ftFindScope && seen.ftFindScope.text != null,
    `前置：ftFindScope 应当已记下，实际 ${JSON.stringify(seen.ftFindScope)}`);
  assert.equal(seen.ftFindQ, '正文',
    `前置：查询词应当已记下，实际 ${JSON.stringify(seen.ftFindQ)}`);
  assert.equal(seen.ftFindCur, 0,
    `前置：点过 ↓ 之后当前命中应当是第 0 处，实际 ${seen.ftFindCur}`);

  h.Papers.closeDetail();
  await settle();
  await h.Papers.openPaper(PID_B);
  await settle();
  return h;
}

test('负控·查找框在换论文后确实不在 DOM 里（所以这三条是绊线不是缺陷）', async () => {
  const h = await searchThenSwitchPaper();
  const det = h.html('papers-detail');
  assert.doesNotMatch(det, /data-ftfind=/,
    '查找框仍然在 DOM 里 —— 那就不是「结构上不可达」，这条用例的前提变了');
  assert.doesNotMatch(det, /ft-find-prev|ft-find-next/,
    '↑/↓ 按钮仍然在 DOM 里 —— 同上');
});

for (const k of FIND_KEYS) {
  test(`负控·切篇后 ${k} 必须被清（绊线：防止将来重构把它变成可触达）`, async () => {
    const h = await searchThenSwitchPaper();   // 里面已断言「查找前三个值都在」
    const after = h.Papers.lib[k];
    const cleared = (k === 'ftFindScope') ? (after === null || after === undefined)
      : (k === 'ftFindQ') ? (after === '')
        : (after === -1);
    assert.ok(cleared,
      `切篇后 ${k} 仍是 ${JSON.stringify(after)} —— `
      + '今天不可达（消费点都在全文面板里），但这是一颗雷：'
      + '哪天查找框被提到面板外，「在 B 篇里搜出 A 篇的命中数」就回来了');
  });
}
