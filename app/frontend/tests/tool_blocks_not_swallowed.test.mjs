#!/usr/bin/env node
/**
 * app/frontend/tests/tool_blocks_not_swallowed.test.mjs
 *
 * 被测对象：`app/frontend/js/chat.js` 的 `parseResponse` / `renderToolBlockNotice`
 *           —— 模型输出里出现 ` ```tool:edit ``` / ` ```tool:bash ``` 时，
 *           那段内容去哪了？
 *
 * ## 缺陷（2026-10-04 实测）
 *
 * 原来是 `out = out.replace(m[0], '').trim()` —— 把 tool 块从正文里**删掉**，
 * 塞进 `tools` 数组。而 `parsed.tools` 在 `sendMessage` 里**从无消费点**
 * （只用 `parsed.text`）⇒ 删掉的东西谁也没接走。
 *
 * 真执行本函数实测（改前）：
 *     夹一段 tool:edit            112 字 → 25 字   丢 87 字
 *     夹一段 tool:bash             75 字 → 14 字   丢 61 字
 *     教用户写 tool 块（问用法）     87 字 → 23 字   丢 64 字
 *     JSON 坏了的 tool 块           45 字 → 45 字   丢 0（catch{} 兜住了）
 *
 * 最扎眼的是第三个：用户问「这个 tool 块格式怎么写」，模型给了示例，
 * **示例被静默删掉**，回答变成「格式长这样：」然后什么都没有 ——
 * 一个看起来答完了、实际什么内容都没有的回答。
 *
 * ## 为什么这不是本项目的工具协议（逐处查实，不是推测）
 *
 *   app/backend/ prompts/ agents/ skills/ core/ workflows/  → 全部 0 处
 *   `DEFAULT_SYSTEM_PROMPT`（app/backend/chat.py:42）        → 不教任何 tool 格式
 *
 * ⇒ 命中的都是模型**自发输出**的别的东西，而界面替用户把它收了。
 *
 * ## 为什么不改成「把 renderEditTool / renderBashTool 接上」
 *
 * 那两个函数是完整实现，只因 `m.role` 取不到值而零调用方。
 * 它们画的是「✏️ 修改了文件 X，+3 -5」「▶ Bash · pytest -q」这样的卡片
 * —— 而**文件根本没被改、命令根本没跑**。
 * 那等于把模型的**意图**说成**已发生的事实**。
 * 宁可让用户看到一段他用不上的原文，也不要给他一张假的执行回执。
 *
 * 运行：node app/frontend/tests/tool_blocks_not_swallowed.test.mjs
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'chat.js'), 'utf8');

function cutFn(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start > 0, `找不到 ${sig}`);
  let i = SRC.indexOf('{', start);
  let depth = 0, end = i;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, `${sig} 括号不配平`);
  return SRC.slice(start, end);
}

const PARSE_FN = cutFn('function parseResponse');

/** parseResponse 不引用 chat.js 的任何模块级变量，可以独立真执行。 */
function parse(text) {
  return new Function('return ' + PARSE_FN)()(text);
}

// ═════════════ 正文一个字都不能少 ═════════════

const EDIT_BLOCK = '```tool:edit\n'
  + '{"file":"config.py","diff":[{"op":"+","line":"lr=0.01"}],"old":"","new":"lr=0.01"}\n'
  + '```';
const BASH_BLOCK = '```tool:bash\n'
  + '{"command":"python train.py","output":"epoch 1: loss 2.31"}\n'
  + '```';

test('★ tool:edit 块不许被从正文里删掉', () => {
  const src = `先说明改动点。\n\n${EDIT_BLOCK}\n\n改完了，重新跑训练即可。\n`;
  const r = parse(src);
  assert.equal(r.text.length, src.length,
    `正文被删了 ${src.length - r.text.length} 字。实际拿到：${JSON.stringify(r.text)}`);
  assert.ok(r.text.includes('config.py'),
    '连块里的内容都不见了 —— 用户完全无从知道模型说了什么');
});

test('★ tool:bash 块不许被从正文里删掉', () => {
  const src = `先跑一次训练：\n\n${BASH_BLOCK}\n\n结果如上。\n`;
  const r = parse(src);
  assert.equal(r.text.length, src.length,
    `正文被删了 ${src.length - r.text.length} 字。实际拿到：${JSON.stringify(r.text)}`);
});

test('★ 用户问用法时，模型给的示例不许被删', () => {
  // 最刺眼的一个：问「格式怎么写」，模型给示例，示例被删，
  // 回答变成「格式长这样：」然后什么都没有。
  const src = '格式长这样：\n\n' + EDIT_BLOCK + '\n\n注意 file 字段必填。\n';
  const r = parse(src);
  assert.equal(r.text.length, src.length,
    '用户在**问用法**，模型给的示例被静默删了 —— '
    + '得到一个「看起来答完了、实际什么内容都没有」的回答');
  assert.ok(r.text.includes('file 字段必填'),
    '示例没了，但后面那句「file 字段必填」还在 —— '
    + '指向一个用户根本没看到的示例');
});

test('★ 多个块、正文前后都有内容时也要一字不少', () => {
  const src = `前面。\n\n${EDIT_BLOCK}\n\n中间。\n\n${BASH_BLOCK}\n\n后面。\n`;
  const r = parse(src);
  assert.equal(r.text.length, src.length,
    `两个块时被删了 ${src.length - r.text.length} 字`);
});

// ═════════════ 识别能力不许被一起删掉 ═════════════

test('★ 只识别不剥离：块仍要能被认出来（供「不执行」提示用）', () => {
  const r = parse(`a\n\n${EDIT_BLOCK}\n\nb`);
  assert.equal(r.tools.length, 1, '识别不到 tool 块 ⇒ 界面不会提示「不执行」');
  assert.equal(r.tools[0].type, 'edit');
  assert.equal(r.tools[0].data.file, 'config.py');
});

test('★ 两种块分别识别', () => {
  const r = parse(`${EDIT_BLOCK}\n${BASH_BLOCK}`);
  assert.deepEqual(r.tools.map(t => t.type), ['edit', 'bash']);
});

test('★ 坏 JSON 仍要照常识别、且正文一字不少', () => {
  const src = '前面。\n\n```tool:edit\n{这不是合法 JSON}\n```\n\n后面。\n';
  const r = parse(src);
  assert.equal(r.text.length, src.length, '坏块也必须原样留在正文里');
  assert.equal(r.tools.length, 0, '坏 JSON 认不出来是对的（不是合法协议块）');
});

test('★ 纯正文不该凭空多出 tools', () => {
  const r = parse('这篇论文用了 DPR 架构，分四段。\n\n1. 编码器\n2. 检索器\n');
  assert.equal(r.tools.length, 0);
  assert.equal(r.text, '这篇论文用了 DPR 架构，分四段。\n\n1. 编码器\n2. 检索器\n');
});

test('★ 正文里的普通代码块不该被当成 tool 块', () => {
  const src = '```python\nprint(1)\n```\n```tool:editx\n{}\n```';
  const r = parse(src);
  assert.equal(r.text, src);
  assert.equal(r.tools.length, 0,
    'tool:editx 不该被认成 tool:edit（正则没有分号锚定）');
});

// ═════════════ 「不执行」提示必须真的挂进气泡 ═════════════

function noticeSetup() {
  const noticeFn = cutFn('function renderToolBlockNotice');
  const made = [];
  const documentStub = {
    createElement() {
      const el = { innerHTML: '', className: '', tag: made.length };
      made.push(el);
      return el;
    },
  };
  const escaped = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
  const fn = new Function('escapeHtml', 'document', 'return ' + noticeFn)(escaped, documentStub);
  return { fn, made };
}

test('★ 「本项目不执行工具调用」的提示必须真的建出来', () => {
  const { fn, made } = noticeSetup();
  const node = fn([{ type: 'edit', data: {} }]);
  assert.ok(node, '提示函数没返回节点');
  assert.equal(made.length, 1, '提示节点没有被建出来');
  assert.match(node.innerHTML, /不执行工具调用/,
    `提示文案没说清「不执行」：${node.innerHTML}`);
  assert.match(node.innerHTML, /没有改动任何文件|也没有运行任何命令/,
    '只说「不执行」不够 —— 用户要知道具体什么都没发生');
});

test('★ 提示里不能出现「已修改」「已执行」这类说成事实的字眼', () => {
  // ⚠ 这是反向自证：把 `renderEditTool` / `renderBashTool` 接上来
  //   就会画「✏️ 修改了文件 X，+3 -5」—— 而文件根本没被改。
  const { fn } = noticeSetup();
  const html = fn([{ type: 'edit', data: {} }]).innerHTML;
  for (const bad of ['已修改', '已执行', '修改成功', '执行成功', '已完成']) {
    assert.ok(!html.includes(bad),
      `提示里出现「${bad}」—— 那是把模型的意图说成已发生的事实`);
  }
});

test('★ 两种块都在时提示要说得清数量', () => {
  const { fn } = noticeSetup();
  const html = fn([{ type: 'edit', data: {} }, { type: 'bash', data: {} }]).innerHTML;
  assert.match(html, /2/, '没说有几处');
  assert.match(html, /edit/, '没点明是哪种协议块');
  assert.match(html, /bash/);
});

/**
 * 从 `at` 位置开始切出第一个完整语法块（括号配平），不按固定字符数。
 *
 * ⚠ 参数是**位置**不是字符串。原来的签名收 `from: string` 再 `indexOf` 一次，
 *   而 `if (currentAiMsg` 与 `if (currentView` 都以 `if (c` 开头
 *   ⇒ 重新定位找到了函数开头那个，块内容完全对不上，报出来的错像是产品坏了。
 *   **已经算好的位置不要丢给第二次字符串搜索** —— 那次搜索没有别的信息可用。
 */
function cutBlockAt(src, at) {
  const i = typeof at === 'number' ? at : src.indexOf(at);
  assert.ok(i > 0, `切不出块：位置 ${at} 不在范围内`);
  const b = src.indexOf('{', i);
  assert.ok(b > 0, `位置 ${i} 后面没有 {`);
  let depth = 0, end = b;
  for (let k = b; k < src.length; k++) {
    if (src[k] === '{') depth++;
    else if (src[k] === '}') { depth--; if (depth === 0) { end = k + 1; break; } }
  }
  assert.ok(end > b, `位置 ${i} 的括号不配平`);
  return src.slice(i, end);
}


// ═════════════ tools 必须有消费点（否则又退回「删了没人管」） ═════════════

test('★ parsed.tools 必须有消费点', () => {
  // ⚠ 切片粒度试过两版，两版都不对，过程记在这里以免第三次走回头路：
  //
  //   ① `SRC.slice(i, i + 900)`（固定字符窗口）
  //      —— 是根没人知道的悬崖：加段注释就断。
  //      `test_窗口清单与实测一致` 当场抓到（2026-10-04）。
  //   ② 切出整个 `sendMessage` 函数（结构切片，稳）
  //      —— **判据反而变弱了**：变异台 C/E 两条当场不红了。
  //      因为 sendMessage 里**别处**也有 `appendChild`
  //      （建气泡、插 contentEl），而残留的 `parsed.tools` 还在
  //      ⇒ 两条断言都被无关代码顶住，守卫形同虚设。
  //
  //   ⇒ 正确粒度是**调用点所在的那一个语法块**：
  //     切 `parsed.tools` 前面最近的 `if (`，按括号配平切出整个块。
  //     加注释不会切碎块（边界由括号定，不由字符数定），
  //     而把块内容换掉（变异 C/E）块里就没有 appendChild 了。
  const send = cutFn('async function sendMessage');
  const i = send.indexOf('const parsed = parseResponse(');
  assert.ok(i > 0, '切出的 sendMessage 里找不到 parseResponse 调用点');

  // 调用点之后第一个含 parsed.tools 的 if 块
  const guardAt = send.indexOf('parsed.tools.length');
  assert.ok(guardAt > 0,
    'parseResponse 旁边**没有 parsed.tools 的任何使用** —— '
    + '识别出来的块没人管，等于回到「要么删掉、要么装看不见」两选一');
  const ifAt = send.lastIndexOf('if (', guardAt);
  assert.ok(ifAt > 0 && guardAt - ifAt < 200,
    `找不到包住 parsed.tools 的 if 块（if 在 ${ifAt}，用它在 ${guardAt}）`);
  const block = cutBlockAt(send, ifAt);

  assert.ok(/appendChild|insertBefore|insertAdjacent|\.before\s*\(/.test(block),
    '包住 parsed.tools 的那个块里**没有挂进 DOM 的动作** —— '
    + `块内容：${JSON.stringify(block)}`);

  // ⚠ 切片自证：块被切空/切歪时，上面的 includes 会静默全 false 而判红
  //   （方向是安全的）；但如果哪天判据被放宽成「找不到就算过」就会假绿。
  //   这里钉住下限：真正的消费点块至少要含调用与赋值。
  assert.ok(block.length > 40,
    `切出的块只有 ${block.length} 字，疑似没切全 —— 本用例结论不可信`);
});


