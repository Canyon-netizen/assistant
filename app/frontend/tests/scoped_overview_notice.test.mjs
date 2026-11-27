/**
 * app/frontend/tests/scoped_overview_notice.test.mjs
 *
 * 守卫：「你问的就是这一篇整体」必须与「没找到对应段落」**分开说**。
 *
 * ## 起因（2026-10-03 只读真库实测）
 *
 * 单篇问答里检索 0 命中会退回开篇（标题/摘要/引言）。旧实现一律标成降级：
 *
 *     «这篇讲了什么»     4 段  scoped_fallback
 *     «摘要»             4 段  scoped_fallback
 *     «这篇的贡献是什么»  4 段  scoped_fallback
 *
 * 而开篇**恰恰就是这些问题的正确答案**（摘要和贡献本来就写在摘要和引言里）。
 * ⇒ 用户在**正常使用**时被反复告知「系统没找到」。把正确说成故障。
 *
 * 后端现在多打一个 `scoped_overview`（与 `scoped_fallback` 互斥），
 * 这个文件守的是**前端这一支有没有真的分开画**。
 *
 * ## 判据形态
 *
 * 抽 `renderLocalSearchStatus` 的**产品原文**跑（与
 * `search_diffuse_notice.test.mjs` 同一套范式：抄一份等于测抄件）。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');
const CHAT_PY = readFileSync(join(HERE, '..', '..', 'backend', 'chat.py'), 'utf8');

function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(CHAT_JS);
const py = stripComments(CHAT_PY);

function fnBody(src, name) {
  const i = src.indexOf(name);
  if (i < 0) return '';
  const open = src.indexOf('{', i);
  if (open < 0) return '';
  let depth = 0, j = open;
  for (; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  return src.slice(i, j);
}

const STATUS_SRC = fnBody(code, 'function renderLocalSearchStatus(');
const ESC_SRC = fnBody(code, 'function escapeHtml(');

function render(payload) {
  const appended = [];
  const docStub = { createElement: () => ({ className: '', innerHTML: '' }) };
  const escapeHtml = new Function('return (' + ESC_SRC + ');')();
  const fn = new Function(
    'currentAiMsg', 'document', 'escapeHtml',
    'return (' + STATUS_SRC + ');',
  )({ appendChild: (el) => appended.push(el) }, docStub, escapeHtml);
  fn(payload);
  return {
    appended,
    html: appended.map((e) => e.innerHTML).join(''),
    classes: appended.map((e) => e.className),
  };
}

// ── 1. 两个分支必须分开画 ───────────────────────────────────────

test('scoped_overview 画出来，且**不是**降级那一支', () => {
  const r = render({
    state: 'ok', scoped: true, scoped_overview: true,
    reason: '你问的是这一篇整体讲什么，下面给的就是这篇的开篇（标题/摘要/引言）',
  });
  assert.strictEqual(r.appended.length, 1, '必须画一行说明');
  assert.match(r.html, /开篇/);
  assert.doesNotMatch(r.html, /没找到/,
    '整篇型提问说「没找到」= 在正常使用时报故障');
});

test('★ 后端没给 reason 时，兜底文案也不许说「没找到」', () => {
  // ⚠ 第一版每条用例都传了 `reason`，那个 `|| '…'` 兜底**一次都没被求值** ——
  //   变异把兜底文案改成「在一篇里没找到…」时判据全绿（O12 打不红）。
  //   载荷有值时看不出问题，恰恰是兜底路径最容易腐烂的地方。
  const r = render({ state: 'ok', scoped: true, scoped_overview: true });
  assert.strictEqual(r.appended.length, 1);
  assert.doesNotMatch(r.html, /没找到/,
    '兜底文案说了「没找到」—— 老后端/字段缺失时就会在正常使用时报故障');
  assert.match(r.html, /开篇/);
});

test('降级那一支的兜底文案**仍要**说「没找到」（两支不许串台）', () => {
  const r = render({ state: 'ok', scoped: true, scoped_fallback: true });
  assert.match(r.html, /没找到/,
    '降级时没说「没找到」= 把真空级说成了正常');
});

test('scoped_fallback 仍然是降级那一支（不许被这次改动改掉）', () => {  const r = render({
    state: 'ok', scoped: true, scoped_fallback: true,
    reason: '在这一篇里没找到与问题对应的段落，下面给的是该论文的开篇',
  });
  assert.strictEqual(r.appended.length, 1);
  assert.match(r.html, /没找到/);
});

test('两个标记同时出现时两行都画（互斥由后端保证，前端要能接住）', () => {
  const r = render({
    state: 'ok', scoped: true, scoped_overview: true,
    scoped_fallback: true, reason: '…',
  });
  assert.strictEqual(r.appended.length, 2,
    '前端不能因为「反正有一个」就只画一个 —— 漏画的那条用户就看不到');
});

test('整篇型提示**不带**告警色（它是正常说明，不是库坏了）', () => {
  const r = render({ state: 'ok', scoped_overview: true, reason: '给的是开篇' });
  assert.ok(!r.classes[0].includes('local-status-broken'),
    `local-status-broken 是给「库坏了」的，实际 ${r.classes[0]}`);
});

// ── 2. 没有这两个标记时零渲染（不给正常检索加噪音）───────────

test('普通命中什么都不画', () => {
  for (const payload of [
    { state: 'ok' },
    { state: 'ok', scoped: true },
    { state: 'ok', scoped: true, scoped_overview: false },
    { state: 'ok', scoped: true, scoped_fallback: false },
  ]) {
    assert.strictEqual(render(payload).appended.length, 0,
      `不该有任何提示行：${JSON.stringify(payload)}`);
  }
});

// ── 3. ★ 投递：后端那条投递判据里必须有 scoped_overview ────
//    载荷算对了但事件发不出去 = 界面这行是死代码。
//    ⚠ 不能只 grep —— chat.py 的注释里就写着这个词，grep 会**假绿**。
//
// ⚠ 2026-10-03 改锚点（判据意图一个字没动）。原来找的是
//   「同一个 `if (...)` 里同时出现 local_search_status / scoped_fallback」
//   —— 那条 `if` 原本是多行续写的内联表达式。生产代码这一笔把规则抽成了
//   `needs_local_search_notice(rstat)`，流式那一支变成一行
//   `if needs_local_search_notice(rstat):` ⇒ 旧锚点定位不到，报的是
//   「判据本身失效」而不是判据坏了。
//
//   ⇒ 锚点从**多行表达式**换成**函数体**。函数边界比表达式稳定得多：
//     表达式会因为格式化、换行、提取变量而变，函数名不会。
//   并按本意加强：旧版只查 `scoped_overview`，现在同时钉住
//   `scoped_fallback`（注释里记着「scoped_fallback 自己踩过这个坑」），
//   以及「SSE 那一支确实调的是这个共享判据」——
//   否则规则改了名、事件照样发不出去，判据却绿。

function helperBody(name) {
  const start = py.indexOf(`def ${name}(`);
  assert.notStrictEqual(start, -1, `chat.py 里找不到 def ${name}( —— 判据装置失效`);
  const rest = py.slice(start + 1);
  const next = rest.search(/\n(?:def |class |@)/);
  return next === -1 ? rest : rest.slice(0, next);
}

test('后端在 scoped_overview 时会真的发 local_search_status 事件', () => {
  // ① 投递判据只有一个定义，且它必须谈这两个标记
  const body = helperBody('needs_local_search_notice');
  for (const flag of ['scoped_overview', 'scoped_fallback']) {
    assert.ok(body.includes(flag),
      `投递判据里没有 ${flag} ⇒ 载荷算对了但事件发不出去，`
      + `界面这一行从来没执行过（scoped_fallback 自己踩过这个坑）`);
  }
  // ② SSE 那一支必须调的是**这一份**判据，而不是自己再抄一遍条件
  assert.match(py, /if needs_local_search_notice\(rstat\):/,
    '流式那一支没有调共享判据 needs_local_search_notice(rstat) —— '
    + '规则可能已经被复制到第二处，两处迟早会漂移');
  // ③ 事件本身还在，且带着 rstat 上去
  assert.ok(py.includes('"type": "local_search_status"'), 'local_search_status 事件被删了');
  assert.ok(/"local_search_status",\s*\*\*rstat/.test(py),
    '事件没有带上 rstat ⇒ 界面拿不到 state/reason/hint');
});

test('后端 status 里确实会写 scoped_overview，且与 fallback 互斥', () => {
  assert.match(py, /status\["scoped_overview"\]\s*=\s*True/);
  // 互斥：overview 那一支是 `elif`，不能在 fallback 之后无条件再打
  const idxFb = py.indexOf('status["scoped_fallback"] = True');
  const idxOv = py.indexOf('status["scoped_overview"] = True');
  const between = py.slice(idxFb, idxOv);
  assert.match(between, /elif scoped_overview/,
    'scoped_overview 必须在 elif 分支上 —— 与 fallback 同时为真就是两个矛盾的说法');
  // ⚠ 但这一条在**当前**代码上不可观测，已如实标为负控（变异 O3）：
  //   chat.py 794-812 行按构造把 `scoped_fallback` 清成 False，
  //   所以 `elif` 改成 `if` 的 status 产物**逐字段相同**。
  //   它是防御性的 —— 将来若新增一条会置 `scoped_fallback` 的路径，
  //   `elif` 就是唯一拦住「两个矛盾说法同时发出」的东西。
  //   **不为了让它变红去改产品**，也不留一条恒绿判据假装在守。
});

// ── 4. 判据自检 ────────────────────────────────────────────────

test('判据自检：抽到的确实是产品源码', () => {
  assert.ok(STATUS_SRC.length > 500,
    `renderLocalSearchStatus 没抽到源码（判据会恒绿）：${STATUS_SRC.length}`);
  assert.ok(STATUS_SRC.includes('scoped_fallback'), '抽到的不是这个函数');
  assert.ok(ESC_SRC.includes('replace'), 'escapeHtml 没抽到');
});
