#!/usr/bin/env node
/**
 * app/frontend/tests/bridge_delivery_renders_ok.test.mjs
 *
 * 被测对象：`workflow-client.js` 的 `stepLineBlock` / `runSummaryText`
 *           —— `accept: "by_delivery"`（bridge 步）在界面上是什么。
 *
 * ## 为什么这条要单独守（2026-10-04）
 *
 * 引擎侧给 bridge 步发 `accept: "by_delivery"`（投递即验收），
 * 前提是**前端看到这个值时不会把它当成「没验过」**。
 *
 * ⚠ 那是个**跨层约定**：引擎加一个枚举值，前端五处 `===` 精确比较
 *   （`workflow-client.js:93 / :111 / :193 / :218`）全都**不匹配**它
 *   ⇒ 自动落到「绿色 + 不加后缀」。这个「自动」不是设计出来的，
 *   是**巧合** —— 任何一处把判断从 `=== 'not_declared'` 放宽成
 *   「不是 passed 就是未声明」，bridge 立刻变黄。
 *
 *   `runSummaryText:104` 的注释里已经写过一次这个禁令：
 *   「⚠ 但**不能**放宽成『不是 passed/failed 就都算未声明』」——
 *   当时是为 failed/skipped 写的，本条把同一个坑对 `by_delivery` 再钉一次。
 *
 * ## 反向自证才是这条判据的主要价值
 *
 * 绿的那几条（by_delivery → cls=ok）几乎恒真。
 * 真正会红的是把 `by_delivery` **混进「没验过」**或**混进「有警告」**的变异。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'workflow-client.js'), 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `找不到 ${sig}`);
  let i = SRC.indexOf('{', start), depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return SRC.slice(start, end);
}

// ⚠ 这两个函数都引用模块级 `_statusIcon`，不作形参注入就 ReferenceError
//   —— 表现为「所有用例一起红」，是装置失配不是产品坏了。
const _statusIcon = new Function('return ' + cutFn('function _statusIcon'))();
const stepLineBlock = new Function(
  '_statusIcon', 'return ' + cutFn('function stepLineBlock'))(_statusIcon);
const runSummaryText = new Function(
  '_statusIcon', 'return ' + cutFn('function runSummaryText'))(_statusIcon);

const BY_DELIVERY = {
  id: 'notify_done', status: 'ok', accept: 'by_delivery',
  accept_detail: '投递即验收：每个目标平台都投递成功',
  accept_declared: false, error: null, warning: null,
};
const NOT_DECLARED = {
  id: 'find_repo', status: 'ok', accept: 'not_declared',
  accept_declared: false, error: null, warning: null,
};
const FAILED = {
  id: 'viz', status: 'ok', accept: 'failed', accept_detail: '产物只有 12 字节',
  accept_declared: true, error: null, warning: '验收未通过（步骤跑完了，但没达标）',
};
const SKIPPED = {
  id: 'bench', status: 'skipped', accept: null, accept_declared: false,
  error: 'bench 步未产出', warning: null,
};
const PASSED = {
  id: 'search', status: 'ok', accept: 'passed', accept_declared: true,
  error: null, warning: null,
};

// ═════════════ 主判据：by_delivery 落在绿色那一档 ═════════════

test('★ bridge 投递成功渲染成绿色，不带「未声明验收」', () => {
  const r = stepLineBlock(BY_DELIVERY);
  assert.equal(r.cls, 'ok',
    `by_delivery 被画成 cls=${r.cls} —— 真的投递成功被渲染成可疑：${r.text}`);
  assert.ok(!r.text.includes('未声明验收'),
    `还挂着「未声明验收」：${r.text}`);
  assert.ok(!r.accNone, 'accNone 为真 —— 汇总层与步骤行会各说各的');
  assert.equal(r.accFailed, false);
});

test('★ by_delivery 的验收说明要透出来', () => {
  const r = stepLineBlock(BY_DELIVERY);
  assert.ok(r.text.includes('投递即验收'),
    `验收说明没显示：${r.text}`);
});

// ═════════════ 反向自证：这四条是本判据的主要价值 ═════════════

test('★ skill 步没写 accept 仍必须被标出（别被 by_delivery 牵连）', () => {
  const r = stepLineBlock(NOT_DECLARED);
  assert.equal(r.cls, 'warn', `not_declared 不再是黄色：${r.text}`);
  assert.ok(r.accNone, '「没验过」看起来像「验过没问题」—— 正是本项目治了几轮的那个');
  assert.ok(r.text.includes('未声明验收'), r.text);
});

test('★ 验收未通过仍必须是黄色', () => {
  // ⚠ **这条没有判别力，如实标注**：变异台 C 把 `accNone` 放宽成
  //   `st.accept !== 'passed'` 之后，本用例**仍然绿** ——
  //   因为那时 `accFailed` 与 `accNone` **同时**为真，
  //   `cls = warned || accFailed || accNone` 仍是 `warn`。
  //   ⇒ 它守的是不变式「验收未通过不得变绿」，
  //     **不是**用来抓「accNone 被放宽」那类变异的（那是上面那条）。
  //   留着是因为这个不变式本身值得钉：一旦有人删掉 `accFailed` 那一支，
  //   本条会红，而「by_delivery 变黄」那条不会。
  const r = stepLineBlock(FAILED);
  assert.equal(r.cls, 'warn', r.text);
  assert.equal(r.accFailed, true,
    'accFailed 为假 —— 验收未通过却没被单独标出来');
  assert.ok(r.text.includes('未通过验收'), r.text);
});

test('★ 跳过的步仍是 skipped 档，不被算成 by_delivery 的兄弟', () => {
  const r = stepLineBlock(SKIPPED);
  assert.equal(r.cls, 'warn', r.text);
  assert.equal(r.accNone, false,
    'accept=null 的 skipped 步被算成「未声明验收」—— '
    + '它属于「没轮到处验」，数字会虚高');
});

test('★ 验收通过仍是绿色', () => {
  const r = stepLineBlock(PASSED);
  assert.equal(r.cls, 'ok', r.text);
  assert.equal(r.accNone, false);
});

// ═════════════ 汇总层：与步骤行必须同一口径 ═════════════

test('★ 汇总层不得把 by_delivery 算进「未声明验收」', () => {
  // ⚠ 第一版这里喂了 [BY_DELIVERY, NOT_DECLARED, PASSED] 然后断言
  //   `!summary.includes('未声明验收')` —— 与同一用例里
  //   `accNoneCount === 1` **自相矛盾**：那 1 步未声明正是 NOT_DECLARED，
  //   汇总会说它是应该的。我把「skill 步该被报」和「bridge 步不该被报」
  //   混成了一条断言。⇒ 拆开：只喂 bridge 步，再断言文字不出现。
  const only = runSummaryText([BY_DELIVERY], { status: 'ok', elapsed_ms: 1 });
  assert.equal(only.accNoneCount, 0,
    `只有 bridge 步时 accNoneCount 却是 ${only.accNoneCount}：${only.summary}`);
  assert.ok(!only.summary.includes('未声明验收'),
    `汇总里还挂着「未声明验收」：${only.summary}`);
  assert.ok(!only.logMsg.includes('没有声明验收'),
    `日志里还挂着「没有声明验收」：${only.logMsg}`);

  // 混着来时，数字要**只算 skill 那一项**
  const mixed = runSummaryText([BY_DELIVERY, NOT_DECLARED, PASSED],
    { status: 'ok', elapsed_ms: 1000 });
  assert.equal(mixed.accNoneCount, 1,
    `accNoneCount=${mixed.accNoneCount}，只该有 skill 那一项：${mixed.summary}`);
});


test('★ 汇总层与步骤行对同一步的判定必须一致', () => {
  // ⚠ 这一条钉的是 CLAUDE.md 里记的那条：
  //   「汇总披露了但步骤行不说 = 上下两层自相矛盾」。
  const steps = [BY_DELIVERY, NOT_DECLARED, FAILED];
  const s = runSummaryText(steps, { status: 'ok', elapsed_ms: 1000 });
  const stepAccNone = steps.filter(x => stepLineBlock(x).accNone).length;
  assert.equal(s.accNoneCount, stepAccNone,
    `汇总说 ${s.accNoneCount} 步未声明，步骤行标了 ${stepAccNone} 步 —— `
    + '两层口径必须一致');
});

test('★ 投递部分成功仍要算警告', () => {
  // ⚠ `by_delivery` 不得取代 warning。
  //   `warnCount = list.filter(s => s.warning && s.accept !== 'failed')`
  //   —— 若哪天有人把 by_delivery 也算作 failed，这里会跟着变。
  const partial = {
    id: 'notify', status: 'ok', accept: 'by_delivery',
    warning: '通知部分投递成功：成功 slack；失败 feishu',
  };
  const s = runSummaryText([BY_DELIVERY, partial], { status: 'ok', elapsed_ms: 1 });
  assert.equal(s.warnCount, 1, `warnCount=${s.warnCount}，投递部分失败的警告被吞了：${s.summary}`);
  assert.equal(stepLineBlock(partial).cls, 'warn',
    '投递部分成功不该是纯绿');
});

test('★ 验收未通过的步不算进 warnCount（已被 accFailCount 覆盖）', () => {
  // 两层口径：`accFailCount` 与 `warnCount` 不许重复计同一步。
  const s = runSummaryText([FAILED, BY_DELIVERY], { status: 'ok', elapsed_ms: 1 });
  assert.equal(s.accFailCount, 1, s.summary);
  assert.equal(s.warnCount, 0, s.summary);
});
