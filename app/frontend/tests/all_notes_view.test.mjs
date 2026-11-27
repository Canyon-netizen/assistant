#!/usr/bin/env node
// app/frontend/tests/all_notes_view.test.mjs
//
// 被测对象：app/frontend/js/papers.js 的「📝 我的摘录」全局视图
//
// ## 缺陷背景（2026-10-04）
// 摘录**写**与**单篇看**都通了（`excerpts_panel` 16/16、`excerpt_delivery` 32/32
// 都钉着它们），但**全局无任何入口**：
//   · 前端调 `GET /api/memory/notes` 只有 `excerptNotesUrl` 一处，
//     而它**恒带** `paper_id`（papers.js:3970）
//   · `grep -rn "api/memory/search" app/frontend/` 零命中
// ⇒ 后端那条「不传 paper_id → ts 降序的整个项目笔记流」的分支
//   （server.py 的 GET 端点）**零消费方**。
//   「我读过 5 篇、记了 8 条」这件事在产品里没有任何地方能看。
//
// ## 为什么这些用例要「真执行」而不是正则匹配
// 视图的错误几乎全在**分支顺序**上：失败态被后面的空态盖掉、
// 截断说明被条件吃掉、三态旗标退化成两态。读源码看不出这些。
// 装置 `_load_papers_dom.mjs` 在 node:vm 里真跑整个 papers.js。
//
// 运行：node app/frontend/tests/all_notes_view.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadPapersDom, settle, PAPERS_JS } from './_load_papers_dom.mjs';

const NOTES_OK = [
  { text: '奖励函数用的是差分回报，不是策略梯度', section: '3.2 Reward Design',
    paper_id: '2305.16291v1', paper_title: 'Skill Library', paper_exists: true, ts: 3 },
  { text: '消融实验只去掉了一个组件', section: '5.1 Ablation',
    paper_id: '2607.00083v1', paper_title: 'Control Vectors', paper_exists: true, ts: 2 },
];

function harness(notesPayload, extra) {
  return loadPapersDom([
    [/\/api\/memory\/notes/, notesPayload],
    [/\/api\/papers\/stats/, { status: 'ok', papers: 834, chunks: 51955, embedded: 0,
      sources: {}, year_range: [], db_size_bytes: 1, index_legs: {} }],
    [/\/api\/papers(\?|$)/, { status: 'ok', items: [], total: 0, facets: {} }],
    [/\/api\/skills\/list/, { status: 'ok', skills: [] }],
    [/\/api\/skills\/info\//, { status: 'ok' }],
    [/\/api\/memory\/search/, extra || { status: 'ok', results: [], count: 0 }],
  ], { timeScale: 4 });
}

async function openNotesView(h) {
  await h.Papers.renderPapersPanel();
  await settle();
  h.Papers.toggleNotesView();
  await settle();
  return h.html('papers-results');
}

// ── ① 入口与投递 ────────────────────────────────────────────────

test('★ 面板里必须有「我的摘录」入口（否则功能不可达）', () => {
  assert.ok(/data-act="notes-view"/.test(PAPERS_JS),
    '面板里没有切换入口 —— 摘录只能在原来那篇论文里看');
  assert.ok(/我的摘录/.test(PAPERS_JS), '入口没有中文文案，用户认不出来');
});

test('★ 请求里不许带 paper_id（带了就是单篇那条路，等于没做）', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  await openNotesView(h);
  const req = h.calls.filter((u) => /\/api\/memory\/notes/.test(u));
  assert.ok(req.length > 0, '根本没去请求摘录流');
  assert.ok(!/paper_id=/.test(req[0]),
    '请求带了 paper_id ⇒ 拿到的是「这一篇的摘录」，不是全局流：' + req[0]);
});

test('★ 列表真的渲染出来了，且两条都在', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  const html = await openNotesView(h);
  assert.ok(html.includes('差分回报'), '第一条摘录没渲染');
  assert.ok(html.includes('消融实验'), '第二条摘录没渲染');
});

test('★ 全局流里「属于哪一篇」必须显示（单篇面板里它是显然的，这里不是）', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  const html = await openNotesView(h);
  assert.ok(/2305\.16291v1|Skill Library/.test(html),
    '没显示论文身份 —— 一堆摘录分不清是谁的，等于没有归档');
});

test('★★ 论文身份必须是**标题**，不能是裸 id', async () => {
  // ⚠⚠ 这条钉的是 2026-10-04 真机跑出来才补的投递：
  //   前端早写好了 `esc(n.paper_title || pid)`，而端点当时**根本不返回**
  //   `paper_title` ⇒ 前端永远退化成裸 id。
  //   真机一跑，界面上是一列 `10.64898/2026.07.13.738284v1` ——
  //   **对研究者等于没说这是哪篇**（他记得的是「那篇讲行为涌现的」）。
  // 真库 834 篇里 814 篇（97.6%）有 `meta_json.title_zh` 可用。
  const h = harness({ status: 'ok', count: 1, total: 1, notes: [
    { text: '一条摘录', section: '3.2 Reward Design', paper_id: '10.64898/2026.07.13.738284v1',
      paper_title: '零预测误差在强化学习中的独特价值', paper_exists: true, ts: 1 }] });
  const html = await openNotesView(h);
  assert.ok(html.includes('零预测误差在强化学习中的独特价值'),
    '★ 没渲染出论文标题 —— 界面上只剩一串 arXiv/DOI 编号');
  // 链接的**导航目标**仍必须是 id（标题只是给人看的）
  assert.ok(/data-pid="10\.64898\/2026\.07\.13\.738284v1"/.test(html),
    '链接的 pid 丢了 —— 点了跳不过去');
});

test('★ 没有标题时退回 id，且**不假装**有标题', async () => {
  // ⚠ 20/834 篇没有中文标题。端点会给 `paper_title_zh=""` 但 `paper_title`
  //   仍有英文；真的两个都空时才退回 id —— 这时**不许**编一句。
  const h = harness({ status: 'ok', count: 1, total: 1, notes: [
    { text: '一条摘录', section: '1 Intro', paper_id: '2305.16291v1',
      paper_title: '', paper_exists: true, ts: 1 }] });
  const html = await openNotesView(h);
  assert.ok(html.includes('2305.16291v1'),
    '标题与 id 都空时必须退回 id，否则这一条不知道自己属于谁');
});

// ── ② 三态：绝不能把「查不到」说成「已删除」 ─────────────────────

test('★ 论文不在库里 ⇒ 旗标说「已不在」且**不给死链**', async () => {
  const h = harness({ status: 'ok', count: 1, total: 1, notes: [
    { text: '孤儿摘录', section: '1 Intro', paper_id: '9999.99999v9',
      paper_exists: false, ts: 1 }] });
  const html = await openNotesView(h);
  assert.ok(/excerpt-gone/.test(html), '没挂「已不在」的旗标类名：' + html);
  assert.ok(!/data-act="note-open"/.test(html),
    '给了可点的链接 —— 点了只会让用户以为自己记错了');
});

test('★ 查不到论文（null）⇒ 说的是「查不到」而不是「已删除」', async () => {
  // ⚠ 这是本项目反复治的那族：把三态渲染成两态。
  //   false 是**否定结论**（重新导入就好），null 是**故障**
  //   （论文库打不开）。混起来会让用户去重新导入一篇他明明导入过的论文，
  //   甚至以为摘录白记了 —— 不可逆。
  //
  // ⚠⚠ 断言必须钉**旗标的类名**，不能只匹配「查不到」这三个字。
  //   第一版写的是 `assert.ok(/查不到/.test(html))`，
  //   而夹具的摘录正文就叫「查不到的摘录」 ⇒ 正则匹配到**正文**、
  //   旗标整段被删掉也照样绿（变异 D2 实测绿，当场抓出来）。
  //   同族：端到端断言「X 出现在最终文本里」之前先问「X 是不是还在别处出现」。
  const h = harness({ status: 'ok', count: 1, total: 1, notes: [
    { text: '一条摘录', section: '1 Intro', paper_id: '2305.16291v1',
      paper_exists: null, ts: 1 }] });
  const html = await openNotesView(h);
  assert.ok(/excerpt-unknown/.test(html),
    '★ null 没被挂上「查不到」的旗标类名：' + html);
  assert.ok(!/excerpt-gone/.test(html),
    '★ 把「查不到」渲染成「已不在库里」了 —— 这是本文件最重要的一条');
  assert.ok(!/data-act="note-open"/.test(html), 'null 不该给可点链接');
});

test('★ 论文在库里 ⇒ 给可点回原文的链接，且带小节锚', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  const html = await openNotesView(h);
  const m = html.match(/data-act="note-open"[^>]*data-pid="([^"]+)"[^>]*data-section="([^"]*)"/);
  assert.ok(m, '没渲染出可点回原文的链接：' + html);
  assert.equal(m[1], '2305.16291v1');
  assert.equal(m[2], '3.2 Reward Design',
    '小节锚点丢了 ⇒ 点回去落在论文开头，而不是记下那句话的地方');
});

// ── ③ 「读不到」与「真的没有」必须分开 ─────────────────────────

test('★ 请求失败 ⇒ 说清是读不到，且**不许**说「还没有摘录」', async () => {
  // ⚠ `_lib.allNotes` 保持 null（= 读不到）而不是 []。
  //   写成 [] 的话下面那句空态会出现 ⇒ 用户看着自己记过的摘录
  //   全部消失，会以为系统丢了数据。
  const h = harness('FAIL');
  const html = await openNotesView(h);
  assert.ok(/读不到/.test(html), '失败没有说出来：' + html);
  assert.ok(!/还没有摘录/.test(html),
    '★ 把「读不到」渲染成「还没有摘录」了 —— 故障被说成了「没有」');
});

test('★ 真的没有 ⇒ 空态要说清怎么用', async () => {
  const h = harness({ status: 'ok', notes: [], count: 0, total: 0 });
  const html = await openNotesView(h);
  assert.ok(/还没有记过摘录/.test(html), '空态文案不对：' + html);
  assert.ok(/记摘录/.test(html), '空态没告诉用户怎么用');
});

// ── ④ 截断必须说出来 ───────────────────────────────────────────

test('★ 显示不全必须说「一共多少条」', async () => {
  // 后端 2026-10-04 才给全局流补 total（原先只给带 paper_id 的那条），
  // 补之前 count === len(notes) 恒等 ⇒ 界面看不出「还有更多」。
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 57 });
  const html = await openNotesView(h);
  assert.ok(/57/.test(html),
    '57 条只显示 2 条却不说 —— 「显示不全」被渲染成「就这些」：' + html);
  assert.ok(/没显示出来|没显示/.test(html), '没有把截断说清楚：' + html);
});

test('★ total 读不到时不得说成「一共 0 条」', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: null });
  const html = await openNotesView(h);
  assert.ok(!/一共 0 条/.test(html),
    '把「读不到总数」渲染成「一共 0 条」了 —— 故障说成了结论');
});

// ── ⑤ 视图切换不得留下上一篇的详情 ─────────────────────────────

test('★ 切到摘录视图后详情面板必须关掉', async () => {
  // ⚠ 打开过某一篇之后 `_lib.detail` 非空、详情面板**永远显示**。
  //   不显式关掉的话，「所有论文的摘录」会挤在一篇论文的详情下面 ——
  //   看着像**那篇**论文的摘录，而它其实是所有论文的。
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  await h.Papers.renderPapersPanel();
  await settle();
  await h.Papers.openPaper('2305.16291v1', '');
  await settle();
  h.Papers.toggleNotesView();
  await settle();
  // ⚠⚠ 断言必须限定在 **notesView 那一支**里。
  //   第一版是全文搜 `detail.style.display = 'none'`，而 papers.js 里
  //   **有两处**（另一处是既有的 `closeDetail` 路径）
  //   ⇒ 把 notesView 分支里那处删掉，断言照样绿（变异 D7 实测绿，当场抓出来）。
  //   装置不暴露「详情面板当前显不显示」，所以这段退回结构断言 ——
  //   但**必须先把那一支切出来**再搜，不能全文搜。
  const i = PAPERS_JS.indexOf('if (_lib.notesView) {');
  assert.ok(i > 0, '找不到 notesView 分支，判据的锚点失效了');
  const branch = PAPERS_JS.slice(i, PAPERS_JS.indexOf('renderResultsHtml(_lib)', i));
  assert.ok(branch.includes("detail.style.display = 'none'"),
    '★ 摘录视图里没有关掉详情面板的代码 —— 全局摘录会挤在某篇论文详情下面');
  assert.ok(branch.includes('return;'),
    'notesView 分支必须早退，否则下面会把论文列表又画一遍');
});

test('★ 切换按钮的文案必须跟着状态变（壳不重建，文字不会自己变）', async () => {
  const h = harness({ status: 'ok', notes: [], count: 0, total: 0 });
  await h.Papers.renderPapersPanel();
  await settle();
  assert.ok(/我的摘录/.test(h.text('papers-notes-toggle') || ''),
    '初始文案不对');
  h.Papers.toggleNotesView();
  await settle();
  assert.ok(/回到论文列表/.test(h.text('papers-notes-toggle') || ''),
    '★ 切到摘录视图后按钮文字没变 —— 用户不知道怎么切回去');
  h.Papers.toggleNotesView();
  await settle();
  assert.ok(/我的摘录/.test(h.text('papers-notes-toggle') || ''),
    '切回列表后按钮文字没恢复');
});

test('★ 切视图不能把论文列表打坏（切回来还是列表）', async () => {
  const h = harness({ status: 'ok', notes: NOTES_OK, count: 2, total: 2 });
  await h.Papers.renderPapersPanel();
  await settle();
  h.Papers.toggleNotesView();
  await settle();
  h.Papers.toggleNotesView();
  await settle();
  assert.ok(!/差分回报/.test(h.html('papers-results') || ''),
    '切回列表后摘录还留在屏幕上');
});
