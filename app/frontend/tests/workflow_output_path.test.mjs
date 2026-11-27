/**
 * app/frontend/tests/workflow_output_path.test.mjs
 *
 * 守卫：工作流产出的落盘路径必须**真的能被用户拿走**，而不只是显示出来。
 *
 * 背景（2026-10-03 源码复现）
 * -----------------------------------------
 * `app/frontend/js/chat.js` 的 renderWorkflowResult() 原来这么渲染 output_path：
 *
 *     const out = s.output_path
 *       ? `<div class="wf-step-out">📄 <span class="wf-step-out-path">${escapeHtml(s.output_path)}</span></div>`
 *       : '';
 *
 * 紧挨着的注释写的是：
 *
 *     // 聊天框里的是被上下文预算掐过一遍的转述，用户要能自己打开全文。
 *
 * 而 `cursor.css` 里给 `.wf-step-out-path` 的全部样式是：
 *
 *     .wf-step-out-path { font-family: var(--font-mono, ...); }
 *
 * ⇒ 一段死文本。没有指针样式、没有点击绑定、没有 `<a>`、没有 data 属性。
 *   注释承诺的「抓手」什么都不是，产出路径看得见拿不到。零报错。
 *
 * ## 这个测试把真实的处理函数抽出来跑
 *
 * 抄一份逻辑到测试里等于测抄件（改坏了产品测试照样绿）。所以这里把 chat.js 里
 * `_onWorkflowOutputPathClick` 的**源码原文**抽出来，注入桩依赖后真执行，
 * 验证点击后到底发生了什么。
 *
 * ⚠️ 抽真源码的三个坑（本文件都踩过，写在这里免得再犯）：
 *  1) 结束标记 '\n  }\n' 命中的是函数**自己的**收尾括号，slice 停在它前面
 *     ⇒ 抽出来的函数少一个 '}'。必须自己补回去。
 *  2) 不要把源码拼进模板字符串：被测代码的注释里有反引号，模板会提前结束。
 *  3) 解析测试输出时 '# pass 11' 的 split()[-2] 是字面量 'pass'。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const CHAT_JS = readFileSync(join(FRONT, 'js/chat.js'), 'utf8');
const CURSOR_CSS = readFileSync(join(FRONT, 'css/cursor.css'), 'utf8');

/** 从 sig 起到下一个 2 空格缩进的 `\n  }\n` 为止（含补回收尾括号） */
function sliceFunction(src, sig) {
  const i = src.indexOf(sig);
  assert.ok(i > 0, `找不到 ${sig}`);
  const j = src.indexOf('\n  }\n', i);
  assert.ok(j > i, `${sig} 的函数体没找到结尾`);
  // 结束标记命中的是函数自己的收尾 '}'，slice 停在它**之前** ⇒ 手动补回
  return src.slice(i, j) + '\n  }';
}

const HANDLER_SRC = sliceFunction(CHAT_JS, 'function _onWorkflowOutputPathClick(e) {');
const RENDER_BLOCK = (() => {
  const i = CHAT_JS.indexOf('      const out = s.output_path');
  assert.ok(i > 0, '找不到 output_path 的渲染片段');
  const j = CHAT_JS.indexOf("        : '';", i);
  assert.ok(j > i, '渲染片段没找到结尾');
  return CHAT_JS.slice(i, j + 10);
})();

/**
 * 真跑那个点击处理函数。
 * @param opts.btn       传 null = 点到不带该 class 的别处；默认视为带 class
 * @param opts.outPath   data-out-path 属性的值（可以缺失/为空/非字符串）
 * @param opts.copyFails 让 _copyText 失败
 */
function clickHandler(opts) {
  const toasts = [];
  const copied = [];
  const state = { prevented: false };

  // ⚠️ 「元素有没有这个 class」和「属性值是什么」是**两件事**，别混成一件：
  //   元素带着 class 但 data-out-path 缺失时，产品代码仍会命中 closest，
  //   然后走 `String(undefined || '').trim()` → 空 → 提示「没有落盘路径」。
  //   之前把两者合成一个 hasClass，导致 undefined 那条用���根本没走到提示分支。
  const hasClass = opts.btn !== null;
  const e = {
    preventDefault: () => { state.prevented = true; },
    target: {
      closest: (sel) => {
        if (!hasClass) return null;
        if (sel !== '.wf-step-out-path') return null;
        return { dataset: { outPath: opts.outPath } };
      },
    },
  };

  const console_ = { warn() {}, log() {}, error() {} };
  // ⚠️ 必须把被抽出来的函数**返回**出来。
  //   `new Function(..., src)` 的函数体是一句函数**声明**，它只把函数声明进
  //   局部作用域，不会自动返回 —— 直接 fn(e) 会把 e 传给第一个形参 toast，
  //   真正的处理器一次都没被调用（本文件第一版就栽在这里，表现是 copied 恒为空）。
  const make = new Function(
    'toast', '_copyText', 'console',
    HANDLER_SRC + '\nreturn _onWorkflowOutputPathClick;',
  );
  const handler = make(
    (msg, kind) => toasts.push({ msg, kind }),
    (text) => {
      copied.push(text);
      return opts.copyFails
        ? Promise.reject(new Error('execCommand failed'))
        : Promise.resolve();
    },
    console_,
  );
  handler(e);   // ← 必须带 e：函数体第一行就是 e.target，无参会抛

  return { toasts, copied, state };
}

/** 触发后让 microtask 跑完（.then/.catch 是微任务） */
const flush = () => new Promise((r) => setTimeout(r, 0));

// ── 1. 渲染形态：不能再是死 <span> ─────────────────────────────

test('output_path 渲染成带 data-out-path 的 <button>，不是纯 <span>', () => {
  assert.ok(/<button[^>]*class="wf-step-out-path"/.test(RENDER_BLOCK),
    '产出路径必须渲染成可点的 <button>');
  assert.ok(/data-out-path=/.test(RENDER_BLOCK),
    '必须把路径放进 data-out-path，否则点击时无从取值');
  assert.ok(!/<span class="wf-step-out-path"/.test(RENDER_BLOCK),
    '不能再渲染成没有交互能力的 <span>');
});

test('路径同时走 escapeHtml，不能裸拼进 HTML', () => {
  assert.ok(/escapeHtml\(s\.output_path\)/.test(RENDER_BLOCK),
    '路径必须经 escapeHtml 转义后再进 HTML');
  // data-out-path 落在双引号属性值里，那里也必须转义
  // （路径里出现一个 " 就能把属性提前闭合）
  assert.ok(
    /data-out-path="\$\{escapeHtml\(s\.output_path\)\}"/.test(RENDER_BLOCK),
    'data-out-path 属性值必须用 escapeHtml 转义',
  );
});

test('处理函数已注册到 document（不是只定义了没人挂）', () => {
  assert.ok(
    /document\.addEventListener\('click',\s*_onWorkflowOutputPathClick\)/.test(CHAT_JS),
    '_onWorkflowOutputPathClick 没有挂到 document 上 ⇒ 定义了但永不触发',
  );
});

// ── 2. 点击行为：真跑那个函数 ──────────────────────────────────

test('点产出路径 → 复制该路径 + 成功提示', async () => {
  const { copied, toasts } = clickHandler({ outPath: '/tmp/out/review.md' });
  await flush();
  assert.deepStrictEqual(copied, ['/tmp/out/review.md'], '应把路径原样复制出去');
  assert.ok(toasts.some((t) => t.kind === 'success' && t.msg.includes('/tmp/out/review.md')),
    `应提示复制成功，实际 toasts=${JSON.stringify(toasts)}`);
});

test('复制失败 → 必须说失败且把路径摆出来，不能报成功', async () => {
  const { toasts, copied } = clickHandler({ outPath: '/tmp/out/review.md', copyFails: true });
  await flush();
  assert.deepStrictEqual(copied, ['/tmp/out/review.md'], '失败前也该尝试过复制');
  assert.ok(!toasts.some((t) => t.kind === 'success'), '复制失败时不得出现成功提示');
  assert.ok(toasts.some((t) => t.msg.includes('/tmp/out/review.md')),
    '失败提示里要带上路径，用户还能手动复制');
});

test('路径为空 → 明确说没有路径，且不复制', async () => {
  for (const p of ['', '   ', undefined]) {
    const { toasts, copied } = clickHandler({ outPath: p });
    await flush();
    assert.deepStrictEqual(copied, [], `outPath=${JSON.stringify(p)} 时不该复制`);
    assert.ok(toasts.length > 0, '必须给出提示，不能点了没反应');
    assert.ok(!toasts.some((t) => t.kind === 'success'), '空路径不得报成功');
  }
});

test('点到别处（元素上没有这个 class）→ 什么都不发生', async () => {
  const { toasts, copied, state } = clickHandler({ btn: null });
  await flush();
  assert.deepStrictEqual(toasts, [], '非目标元素不该弹提示');
  assert.deepStrictEqual(copied, []);
  assert.strictEqual(state.prevented, false, '非目标元素不该被 preventDefault');
});

// ── 3. 视觉线索：看起来得像个能点的 ────────────────────────────

test('.wf-step-out-path 有 cursor:pointer 等可点线索', () => {
  const i = CURSOR_CSS.indexOf('.wf-step-out-path {');
  assert.ok(i > 0, 'cursor.css 里找不到 .wf-step-out-path 规则');
  const rule = CURSOR_CSS.slice(i, CURSOR_CSS.indexOf('}', i));
  assert.ok(/cursor:\s*pointer/.test(rule), '缺少 cursor:pointer，用户看不出能点');
  assert.ok(/appearance:\s*none/.test(rule),
    '它现在是 <button>，不重置 appearance 会带上浏览器默认边框/背景');
  assert.ok(/text-decoration/.test(rule), '缺少下划线类线索');
});
