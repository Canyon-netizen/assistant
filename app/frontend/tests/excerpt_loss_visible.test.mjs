/**
 * app/frontend/tests/excerpt_loss_visible.test.mjs
 *
 * 守卫：摘录面板不许把「丢了东西」渲染成「已保存」。
 *
 * ## 这个判据在钉什么
 *
 * 2026-10-03 之前，摘录链上有两处静默丢数据（后端侧判据见
 * `tests/app/backend/test_excerpt_loss_is_visible.py`，那里有完整实测数据）：
 *
 *   ① 正文有 4000 字上限，而 POST 响应体只有 `['error','status']` ——
 *      后端把「被截断」整个吞掉 ⇒ 6000 字的摘录回 ok ⇒ 界面「✓ 已保存」、
 *      草稿被清空，而磁盘上只剩 4000 字。**2000 字永久丢失，零提示。**
 *   ② `notes_for_paper` 按阅读顺序升序排再 `[:limit]`，limit 用尽时丢掉的是
 *      **最新**那批 ⇒ 记完第 201 条，面板 count 仍是 200、刚记的那条不显示，
 *      而落盘有 201 条。**「保存成功但读不回来」。**
 *
 * 两处都是「故障渲染成肯定结论」，而且用户**无法自行分辨**。
 *
 * ## 判据形态
 *
 * 打 `papers.js` **导出的纯函数**（`node:vm` 真执行，不是对源码做正则）：
 *   · `excerptSavedText(d)` → `{text, clearDraft}`
 *   · `excerptListHtml(notes, {total})`
 *
 * ⚠ 这两个函数是 2026-10-03 **为了能被真执行而抽出来的**。原先判断埋在
 *   `saveExcerpt` 的 `.then` 与 `renderExcerptPanel` 里 —— 都不导出、也不纯，
 *   判据够不到。**判据够不到的判据等于没有判据**：那种情况下唯一能写的
 *   是「对源码做正则」，而正则分不清「调用」与「提到」。
 *
 * 运行：node app/frontend/tests/excerpt_loss_visible.test.mjs
 */

import { loadPapersExports } from './_load_papers.mjs';
import test from 'node:test';

const P = loadPapersExports();

function assert(cond, msg) { if (!cond) throw new Error(msg); }
function has(hay, needle, why) {
  assert(String(hay).includes(needle),
    `${why}\n    期望包含: ${needle}\n    实际: ${String(hay).slice(0, 240)}`);
}
function lacks(hay, needle, why) {
  assert(!String(hay).includes(needle),
    `${why}\n    不该包含: ${needle}\n    实际: ${String(hay).slice(0, 240)}`);
}

test('装置 · papers.js 必须导出这两个纯函数（判据要落在可执行代码上）', () => {
  assert(P && typeof P.excerptSavedText === 'function',
    'papers.js 没有导出 excerptSavedText —— 判据装置失效');
  assert(typeof P.excerptListHtml === 'function',
    'papers.js 没有导出 excerptListHtml —— 判据装置失效');
});

// ── ① 截断不许说「已保存」 ───────────────────────────────────────

test('截断 · ★ 截断时绝不能说「已保存」', () => {
  const r = P.excerptSavedText({
    status: 'ok', truncated: true,
    stored_chars: 4000, total_chars: 6000, limit: 4000,
  });
  lacks(r.text, '已保存', '被截断了还说「已保存」= 谎报');
  has(r.text, '4000', '必须说清存了多少');
  has(r.text, '2000', '必须说清丢了多少');
  has(r.text, '上限', '必须说清上限是多少');
});

test('截断 · ★ 截断时草稿不许被清空（否则丢掉的部分用户连复制都做不到）', () => {
  const r = P.excerptSavedText({
    status: 'ok', truncated: true,
    stored_chars: 4000, total_chars: 6000, limit: 4000,
  });
  assert(r.clearDraft === false,
    '截断时 clearDraft 必须是 false —— 清掉草稿等于让丢掉的内容从用户眼前消失');
});

test('截断 · 没截断时照常「已保存」+ 清空草稿（不许修一个缺陷制造新别扭）', () => {
  const r = P.excerptSavedText({ status: 'ok', truncated: false });
  assert(r.text === '已保存', '没截断就该是「已保存」，实际=%j', r.text);
  assert(r.clearDraft === true, '没截断就该清空草稿');
});

test('截断 · ⚠ 后端没给 truncated 字段时按「没截断」处理，不许凭空吓用户', () => {
  // 老后端 / 降级响应没有这个键。此时对用户说「丢东西了」=
  // 把「不知道」渲染成「故障」—— 与 total 那条同一个形状的反面。
  const r = P.excerptSavedText({ status: 'ok', error: null });
  assert(r.clearDraft === true, '缺字段时不该保留草稿（那会让用户以为存了部分）');
});

// ── ② 总数与返回条数不等时必须说出来 ─────────────────────────────

test('总数提示 · ★ 共 201 条、只显示 200 条时必须说出来', () => {
  const rows = Array.from({ length: 200 }, (_, i) => ({ text: 'x' + i }));
  const html = P.excerptListHtml(rows, { total: 201 });
  has(html, '只显示最早的 200 条', '没说出「只显示了多少」');
  has(html, '这篇共有 201 条', '没说出「一共有多少」');
  has(html, '其余 1 条', '没说出「差多少」');
});

test('总数提示 · 总数与显示条数相等时**一个字都不许多显示**', () => {
  const rows = [{ text: 'x' }];
  lacks(P.excerptListHtml(rows, { total: 1 }), '只显示最早的', '没截断却报了截断');
  lacks(P.excerptListHtml(rows, { total: 0 }), '只显示最早的', 'total=0 却报了截断');
});

test('总数提示 · ⚠ 读不到 total 时不许渲染成「一共 0 条」', () => {
  const rows = [{ text: 'x' }];
  for (const opts of [{}, { total: null }, { total: undefined }]) {
    lacks(P.excerptListHtml(rows, opts), '只显示最早的',
      `total=${JSON.stringify(opts.total)} 时不该显示截断提示`);
  }
});

test('总数提示 · 空列表 + 有总数：两句话都要在（截断提示 + 空态）', () => {
  const html = P.excerptListHtml([], { total: 201 });
  has(html, '只显示最早的 0 条', '空列表时截断提示被吞了');
  has(html, '还没有摘录', '空态被吞了 —— 两个事实并存，不该只留一个');
});

// ── ③ 面板头部那个计数（2026-10-04）────────────────────────────────
//
// ⚠⚠ 这一节整节都是新加的，因为**上一版把该验的值自己喂进去了**。
//
// 本文件此前每一条都写成 `P.excerptListHtml(rows, { total: 201 })` ——
// `total` 是**手传的**，于是它断的是渲染函数，不是投递。
// 而真实缺陷在投递上：`_lib.excerptsTotal` 正确填了、`o.excerptsTotal`
// 也在被读，但**构造 opts 的地方没有这个键** ⇒ 恒 `undefined` ⇒
// 底部那句提示在产品里**从来没出现过**。
// ⇒ 投递侧判据在 `excerpt_delivery.test.mjs`（真装置）；
//   这里补的是**纯函数自身的三态**。

test('头部计数 · ★ 有总数时报总数（不是本页返回条数）', () => {
  const rows = Array.from({ length: 200 }, (_, i) => ({ text: 'x' + i }));
  const t = P.excerptCountText(rows, 201);
  has(t, '201', '头部报了返回条数而不是总数 —— 头部是扫视时唯一会读到的数字');
  lacks(t, '已显示', '总数拿到了却还在说「已显示」');
});

test('头部计数 · ★ 读不到总数时不能说成「一共 0 条」', () => {
  const rows = [{ text: 'x' }];
  for (const total of [null, undefined, '', '不是数字', NaN]) {
    const t = P.excerptCountText(rows, total);
    lacks(t, '共 0 条', `total=${JSON.stringify(total)} 时头部说「${t}」`);
    lacks(t, '共 1 条', `total=${JSON.stringify(total)} 时头部说「${t}」`);
    has(t, '已显示 1 条',
      `total 读不到时该说「已显示 1 条」（确知有 1 条在屏幕上，`
      + `不声称那就是全部）：「${t}」`);
  }
});

test('头部计数 · 读不到/读失败时是破折号（沿用既有约定）', () => {
  for (const notes of [null, undefined, '不是数组', 42]) {
    has(P.excerptCountText(notes, 201), '—',
      `notes=${JSON.stringify(notes)} 时头部该是「—」`);
  }
});

test('头部计数 · ★ 0 就是 0（不是「读不到」）', () => {
  // 0 是**真值**：这篇真的没有摘录。把它渲染成「已显示 0 条」
  // 会让人以为读失败了 —— 那是把事实说成故障。
  has(P.excerptCountText([], 0), '共 0 条', '空列表 + total=0 该说「共 0 条」');
});

test('头部计数 · 返回的每一档都要自带「条」，不许拼出「201」这种裸数', () => {
  const rows = [{ text: 'x' }];
  for (const [notes, total] of [[[{ text: 'x' }], 201], [rows, null], [[], 0]]) {
    const t = P.excerptCountText(notes, total);
    has(t, '条', `「${t}」没有单位 —— 头部是个裸数字，读起来像 id`);
  }
});
