#!/usr/bin/env node
/**
 * app/frontend/tests/model_suggestions_fit.test.mjs
 *
 * 被测对象：`model-manager.js` 的 `mmLoadSuggestions` ——
 *           后端算好的 `fits` / `why` **有没有真的画出来**。
 *
 * ## 为什么必须**执行**，不能只读源码
 *
 * 这一轮已经栽过两次，都是同一个形状：
 *   · 桥接那次：判据只查「`payload.zh_bridge` 在不在 chat.js 里」，
 *     而变异把那一行改成 `if (false && …)` —— 字符串照样在，判据全绿。
 *   · `false &&` 正是「代码在、但永远不执行」的最小复现。
 *
 * ⇒ 这里把函数切出来、造一个可观察的假 DOM、**真调用**，
 *   看 select 的 options 与 hint 的文字到底是什么。
 *
 * ## 这条链路是第几次了
 *
 * 「载荷算对了却没投递」在这个项目上已经第 7 次
 * （前 6 次在聊天那条路：diffuse / scoped_fallback /
 * scoped_section_fallback / scoped_named_section / scope_papers / zh_bridge）。
 * 这一次在后端：`/api/llm/pull/suggestions` 早就返回 `fits` 与 `why`，
 * 而 `mmLoadSuggestions` 只渲染 `label · size` ⇒
 * 「装上去会开始 swap，界面不会自动告诉你」这句话**算了但没人说**。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'model-manager.js'), 'utf8');
const HTML = readFileSync(
  join(HERE, '..', 'components', 'model-manager.html'), 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `model-manager.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start), depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return SRC.slice(start, end);
}

/**
 * ⚠⚠ `cutFn` 会**逐字符数花括号**，所以字符串 / 模板字符串里的
 *   `{` `}` 会把深度算错。桥接那次的 `chat.js` 恰好没踩到，
 *   这里踩到了：模板串 `${...}` 里的括号被算进函数体，
 *   切出来的代码不是合法函数 ⇒ 报
 *   `Cannot read properties of undefined` ——
 *   症状是「所有用例一起红」，那是**装置失配，不是产品坏了**。
 *
 * ⇒ 这里先**语法自证**再往下走：切出来的必须能 `new Function` 成功。
 */
function compile(sig) {
  const body = cutFn(sig);
  try {
    return new Function('document', 'fetch', '_mmEsc',
      'return ' + body);
  } catch (e) {
    throw new Error(
      `切出的 ${sig} 语法不合法（cutFn 被字符串里的花括号带偏了）：${e.message}\n`
      + body.slice(0, 400));
  }
}

// ── 假 DOM + 假 fetch ────────────────────────────────────────────
function mkEl(id) {
  return {
    id, innerHTML: '', textContent: '', style: {}, value: '',
    get disabled() { return /disabled/.test(this.innerHTML); },
  };
}

const _mmEsc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;');

function makeEnv(payload) {
  const els = {
    'mm-model-select': mkEl('mm-model-select'),
    'mm-ram-hint': mkEl('mm-ram-hint'),
  };
  const _document = {
    getElementById: (id) => els[id] || null,
  };
  const _fetch = async (url) => {
    if (url === '/api/llm/pull/suggestions') {
      return { json: async () => payload };
    }
    throw new Error(`测试里没准备这个端点：${url}`);
  };
  return { els, _document, _fetch };
}

const SIG = 'async function mmLoadSuggestions';
compile(SIG);          // ← 语法自证：切不出来就在这里炸，而不是在每个用例里

async function run(payload) {
  const { els, _document, _fetch } = makeEnv(payload);
  const fn = compile(SIG)(_document, _fetch, _mmEsc);
  try {
    await fn();
  } catch (e) {
    // ⚠ 被测函数自己有个 `catch (e) { /* 忽略 */ }`（取建议失败就静默），
    //   而我这份夹具在 URL 不匹配时会 throw。
    //   ⇒ 那个 catch 会把**装置**的问题吞成「界面什么都不画」，
    //   症状是「所有用例一起红」却看不出真因。
    //   ⇒ 这里明确把装置异常原样抛出去。
    throw new Error(
      `跑 mmLoadSuggestions 时抛了：${e && e.message}\n`
      + '⚠ 被测函数里有 catch(e){}，装置异常会被它吞掉 —— '
      + '若是 fetch 收到的 URL 不在夹具里，改 makeEnv 的 _fetch。');
  }
  // ⚠⚠ **返回形状必须与用例里的解构一致**。
  //   这一版第一稿 `return els`（返回那张 map 本身），
  //   而用例写的是 `const { els } = await run(...)` ——
  //   于是它在从 `{'mm-model-select': …}` 里**解构键 `els`**，
  //   得到 `undefined`，**不抛异常**。
  //   症状是 `Cannot read properties of undefined (reading 'mm-model-select')`
  //   出现在每一条用例里，看上去像「产品全坏了」，
  //   真因是夹具的返回契约和调用方对不上。
  //
  //   ⇒ 下面这句自证就是为它准备的：形状错了在这里就说形状错了。
  const out = { els };
  if (!out.els || typeof out.els !== 'object'
      || !('mm-model-select' in out.els)) {
    throw new Error(
      '装置故障：run() 的返回形状与用例的 `const { els } = await run()` '
      + `对不上。实际拿到 ${JSON.stringify(Object.keys(out))}，`
      + '而不是 {els:{…}}。');
  }
  return out;
}

const PAYLOAD_48 = {
  ram_total_gb: 48.0, ram_budget_gb: 40.0, ram_reserve_gb: 8.0,
  ram_unknown: false,
  models: [
    { tag: 'qwen3.5:35b-a3b', label: 'Qwen3.5 35B-A3B', size: '~24GB', ram_gb: 28.0, fits: true },
    { tag: 'qwen3.5:4b', label: 'Qwen3.5 4B', size: '~3.4GB', ram_gb: 5.0, fits: true },
  ],
};

const PAYLOAD_8 = {
  ram_total_gb: 8.0, ram_budget_gb: 6.0, ram_reserve_gb: 2.0,
  ram_unknown: false,
  models: [
    { tag: 'qwen3.5:35b-a3b', label: 'Qwen3.5 35B-A3B', size: '~24GB', ram_gb: 28.0,
      fits: false, why: '这台机器能给模型用的约 6GB…装上去会开始 swap' },
    { tag: 'qwen3.5:4b', label: 'Qwen3.5 4B', size: '~3.4GB', ram_gb: 5.0, fits: true },
  ],
};

const PAYLOAD_UNKNOWN = {
  ram_total_gb: null, ram_budget_gb: null, ram_reserve_gb: null,
  ram_unknown: true,
  models: [
    { tag: 'qwen3.5:4b', label: 'Qwen3.5 4B', size: '~3.4GB', ram_gb: 5.0,
      fits: null, ram_unknown: true, why: '读不到本机内存' },
  ],
};

test('装得下的模型正常列出且不标装不下', async () => {
  const { els } = await run(PAYLOAD_48);
  const html = els['mm-model-select'].innerHTML;
  assert.match(html, /qwen3\.5:35b-a3b/);
  assert.match(html, /qwen3\.5:4b/);
  assert.ok(!/装不下/.test(html),
    `48GB 机器上出现了「装不下」标记：${html}`);
  assert.ok(!/disabled/.test(html),
    `装得下的模型被 disabled 了：${html}`);
});

test('装不下的模型必须标出来且不可选', async () => {
  const { els } = await run(PAYLOAD_8);
  const html = els['mm-model-select'].innerHTML;
  assert.match(html, /装不下/,
    `8GB 机器上那条 28GB 的模型没有被标出来：${html}`);
  assert.match(html, /⚠️装不下/,
    `缺少可扫视的标记：${html}`);
  // 而**不能**从下拉里删掉 —— 删掉用户会以为「这台机器没有这个模型」
  assert.match(html, /qwen3\.5:35b-a3b/,
    `装不下的模型被整个丢出下拉了：${html} —— `
    + '用户会读成「没有这个模型」，而真因是「内存不够」');
  // 用例名写着「不可选」，那就必须真的断言不可选。
  // ⚠ 第一稿只断言了「标出来」和「还在列表里」，
  //   没断言 `disabled` ⇒ 变异把 `disabled` 去掉时这条照样绿。
  assert.match(html, /disabled/,
    `装不下的模型仍可被选中：${html} —— `
    + '点下去就开始 swap，而下拉里看不出代价');
  // 而装得下的那条**不能**被一起禁用（那是把「全都别选」渲染成「装不下」）
  const opt4b = html.split('<option').find((s) => s.includes('qwen3.5:4b'));
  assert.ok(opt4b && !/disabled/.test(opt4b),
    `装得下的 4B 被连带禁用了：${opt4b} —— `
    + '「装不下」必须只落在真的装不下的那一条上');
});

test('why进了title所以悬停能看见后果', async () => {
  const { els } = await run(PAYLOAD_8);
  const html = els['mm-model-select'].innerHTML;
  assert.match(html, /title="[^"]*swap/,
    `why 没有进 title，用户悬停看不到后果：${html}`);
});

test('内存预算单独一行说出来', async () => {
  const { els } = await run(PAYLOAD_48);
  const hint = els['mm-ram-hint'];
  assert.notEqual(hint.textContent, '',
    '内存预算那一行是空的 —— 它是这一屏所有「装得下」判断的依据');
  assert.match(hint.textContent, /48/,
    `预算行没说出物理内存：${hint.textContent}`);
  assert.match(hint.textContent, /40/,
    `预算行没说出能给模型多少：${hint.textContent}`);
});

test('读不到内存时说得和「内存不够」不一样', async () => {
  const { els } = await run(PAYLOAD_UNKNOWN);
  const hint = els['mm-ram-hint'].textContent;
  assert.match(hint, /读不到|未知/,
    `读不到内存时说的是「${hint}」—— 必须与「内存不够」可区分`);
  assert.ok(!/^\s*\d/.test(hint),
    `读不到内存却报了一个数：${hint} —— 那是把「不知道」渲染成了「知道」`);
});

test('三种情形在下拉里也不相同', async () => {
  const a = (await run(PAYLOAD_48)).els['mm-model-select'].innerHTML;
  const b = (await run(PAYLOAD_8)).els['mm-model-select'].innerHTML;
  const c = (await run(PAYLOAD_UNKNOWN)).els['mm-model-select'].innerHTML;
  assert.ok(!/装不下/.test(a), '48GB 上出现了「装不下」');
  assert.match(b, /装不下/, '8GB 上没出现「装不下」');
  assert.ok(!/装不下/.test(c),
    `读不到内存时出现了「装不下」：${c} —— `
    + '那是「不知道」被渲染成了「没空间」');
});

test('读不到内存时那条选项自己也说「内存未知」', async () => {
  // ⚠ 这一条是**变异台发现的漏洞**，不是先想起来的：
  //   把 `unknown ? ' ·内存未知' : ''` 改成 `''`，
  //   当时那 7 条判据**一条都不会红** ——
  //   预算行（hint）仍写着「读不到本机内存」，
  //   而下拉里那一条**长得和装得下的完全一样**。
  //   ⇒ 判据只问了「有没有说」，没问「在**哪里**说」。
  //   而「哪一行说的」正是用户读到的第一眼。
  const { els } = await run(PAYLOAD_UNKNOWN);
  const html = els['mm-model-select'].innerHTML;
  assert.match(html, /内存未知/,
    `读不到内存时，下拉里那条没有任何标记：${html} —— `
    + '预算行在下面一屏，扫视下拉时看不到它');
  assert.ok(!/装不下/.test(html),
    `读不到内存却标成「装不下」：${html}`);
});

test('48GB 机器上不出现「内存未知」', async () => {
  const { els } = await run(PAYLOAD_48);
  const html = els['mm-model-select'].innerHTML;
  assert.ok(!/内存未知/.test(html),
    `内存明明读到了 48GB 却标「内存未知」：${html} —— `
    + '那是把「知道」渲染成了「不知道」');
});

test('HTML里有这个hint元素', () => {
  assert.match(HTML, /id="mm-ram-hint"/,
    'model-manager.html 里没有 #mm-ram-hint ⇒ 前端那句 textContent= '
    + '会落到 null 上，预算行永远画不出来');
});
