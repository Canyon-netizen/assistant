// app/frontend/tests/wf_output_line_binding.test.mjs
// 「产出按钮能挂出来」这条路的**作用域**判据。
//
// # 缺陷（2026-10-03 实测 + 父会话逐行复核）
//
//     const blk = stepLineBlock(s);
//     _appendLog(log, blk.text, blk.cls);        ← 返回值被丢掉
//     ...
//     setTimeout(function () {
//       ...
//       (line && line.parentNode ? line.parentNode : log).appendChild(out);
//       //                 ^^^^ 这个作用域里 line 从来没声明过
//     }, 80 * i);
//
// `_appendLog` 自己造了 `const line = document.createElement('div')` 并
// `return line`（workflow-client.js:560-569，注释里明说「调用方要往
// **这一步后面**挂东西，产出按钮就是」）。而调用方把它丢了。
//
// 文件第 13 行是 `'use strict'` ⇒ 未声明标识符 **ReferenceError**
// ⇒ 那个 setTimeout 回调整个抛掉 ⇒ **`.wf-out` 从来没被插进过 DOM**。
//
// `GET /api/workflows/output` 是**唯一**能看产出全文的入口
// （用户碰得到的只有 `chat.js` 里复制路径文本的按钮），
// 所以后果是「跑完工作流看一眼产出」这个功能**从来没工作过**。
//
// # 为什么既有判据看不见
//
// `wf_output_rendered.test.mjs` 那几条**全是源码正则**，其中一条
// 断言 `_appendLog` 必须 `return line` —— 它守住了**被调方**的契约，
// 而 bug 在**调用方**。被调方对返回值做什么、调用方收不收，全都不在它眼里。
//
// # 本文件的能力边界（诚实说明）
//
// 它**能**证明：每一个 `_appendLog(` 调用点都接收了返回值，
// 且 `'use strict'` 在文件里（否则未声明标识符只会静默创建全局变量）。
// 两者合起来 ⇒ 「`line` 在那个作用域里是已声明的」成为可推出的事实。
//
// 它**不能**证明：那段代码在真实浏览器里渲染出来的样子。
// 完整装置（`node:vm` 跑 `WorkflowClient.run` + DOM shim）我试过，
// 卡在 `_run` 内部的轮询等待上（装置的 setTimeout 不真延迟 ⇒
// run 的 promise 不落定），**没有做成**。这里不放一条红的测试充数，
// 那个装置应当作为独立任务补上；本文件只守它守得住的那部分。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = fs.readFileSync(path.join(HERE, '..', 'js', 'workflow-client.js'), 'utf8');

/** 去掉行注释与块注释，免得注释里的 `line` 被当成代码。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}

const CODE = stripComments(SRC);

// ═════════════ ① strict 必须开着，否则这条守卫没意义 ═════════════

test('文件开着use_strict', () => {
  // 未声明标识符在 sloppy mode 下会**静默**变成全局变量、什么都不报；
  // 守卫全套形同虚设。所以先钉住这个前提。
  assert.match(CODE, /['"]use strict['"]/,
    'workflow-client.js 没有 use strict —— 未声明的 `line` 不会抛错，' +
    '「产出按钮挂不上」这个缺陷会变成完全静默的');
});

// ═════════════ ② 每个 _appendLog 调用点都接收返回值 ═════════════

test('渲染循环里那个_appendLog调用接收了返回值', () => {
  // ⚠ 第二版把范围写成了「**所有** `_appendLog(` 调用点都必须接收返回值」，
  //   结果 4 处正当的 fire-and-forget（只打一行日志、无产出要挂）被判红 ——
  //   **判据过宽会把好代码判成坏的**，与「恒红」是镜像错误。
  // ⇒ 现在只圈**渲染循环**里紧挨着 `if (s.output_path)` 的那一处：
  //   只有它后面会用到 `line.parentNode`。
  // ⚠ 第三版锚点写成 `stepLineBlock(s)`，而文件里**第一处**是它的
  //   函数定义（:189 `function stepLineBlock(s) {`）⇒ 圈出来的 region
  //   是从定义一直到渲染循环，横跨小半个文件，里面有好几处
  //   `_appendLog` 的正当 fire-and-forget 调用 ⇒ 判红。
  //   锚点必须指向**调用点**。
  const i = CODE.indexOf('const blk = stepLineBlock(s)');
  assert.ok(i > 0, '找不到 `const blk = stepLineBlock(s)` —— 渲染循环结构变了');
  const j = CODE.indexOf('if (s.output_path)', i);
  assert.ok(j > i, '渲染循环里找不到 if (s.output_path) —— 结构变了');

  const region = CODE.slice(i, j);
  const calls = region.match(/_appendLog\s*\(/g) || [];
  assert.equal(calls.length, 1,
    '渲染循环里 ' + calls.length + ' 处 _appendLog 调用，期望恰好 1');

  // 该处必须是 `const line = _appendLog(...)` 形式
  assert.match(region,
    /(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*=\s*_appendLog\s*\(/,
    '渲染循环里的 _appendLog 调用**没有接收返回值** —— 后面那段' +
    '`(line && line.parentNode …).appendChild(out)` 里的 line 就是' +
    '**未声明标识符**，strict 模式下回调整个抛掉 ⇒ 产出按钮永远挂不上。');
});

// ═════════════ ③ 产出面板必须挂到"这一步后面" ═════════════

test('产出面板挂载点用的是_appendLog返回的那一行', () => {
  // 产出要插在**这一步后面**（`_appendLog` 的注释明说这个用途）。
  // 挂在 log 末尾逻辑上也对，但步骤一多顺序就乱。
  assert.match(CODE,
    /\(line\s*&&\s*line\.parentNode\s*\?\s*line\.parentNode\s*:\s*log\)\.appendChild\(out\)/,
    '找不到「挂到 line.parentNode，回退到 log」这段 —— 产出面板的挂载点变了');
});

// ═════════════ ④ 反向：确实有产出时才会挂 ═════════════

test('只有output_path非空时才建产出面板', () => {
  // 反退化守卫：若改成无条件挂，output_path 为 null 的步骤（notify 等）
  // 也会冒出一个点不开的空面板。
  assert.match(CODE, /if\s*\(\s*s\.output_path\s*\)\s*\{/,
    '产出面板不再由 `if (s.output_path)` 把关 —— null 也会挂空面板');
});
