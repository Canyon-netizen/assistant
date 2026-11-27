/**
 * app/frontend/tests/message_edit_draft_survives.test.mjs
 *   —— 消息编辑（A-036）：保存失败时用户写的内容必须还在
 *
 * ## 这份判据换过被测对象，为什么
 *
 * 原判据 `message_edit_keeps_draft.test.mjs` 测的是 `app/frontend/js/message-edit.js`。
 * 2026-10-07 实测发现：**那个文件没有任何页面加载**（枚举
 * `app/frontend/js` 下全部 26 个文件 × 全部 HTML，加载表只覆盖 20 个），
 * 而且与现在的 `chat.js` **结构性不兼容** ——
 *
 *   1. 它读全局 `messages` / `currentSessionId`，而 `chat.js` 是 IIFE，
 *      闭包里**根本没有 messages 数组**（消息在服务端）。
 *   2. 它调 `renderMessages(false)` 当「重画」用，而
 *      `renderMessages(messages)` 是**纯渲染器**：传 `false` 会走
 *      `if (!messages || messages.length === 0)` 分支 ⇒ **渲染成空态**。
 *   3. 它依赖 `#msg-${index}` / `.message-body` / `.message-actions`，
 *      而 `renderUserMessage` 产出的节点里这三个全都没有。
 *
 * ⇒ 加 `<script>` 标签只会得到「静默不动」甚至「把聊天区清空」。
 * ⇒ 能力已**折进 `chat.js`**，本判据改为测移植后的那份。
 *
 * ## 不变的意图（这几条是老判据用血换来的，不能在移植里丢掉）
 *
 *   1. 保存失败（后端报错 / 网络挂）**绝不能重渲染** ——
 *      重渲染会把 textarea 连同用户刚写的字一起抹掉，而那是**唯一一份**。
 *   2. 失败 toast 必须说清「内容还在」并带**真实原因**。
 *   3. 编辑框若已被别的渲染清掉，也要把内容还回 toast，不许静默吞掉。
 *   4. 「没改动」与「内容为空」两条早退走取消是对的；
 *      但**保存路径**里不许出现取消（那会把用户的编辑丢掉）。
 *
 * ## 新增：移植特有的边界
 *
 *   5. 超时**不等于失败** —— abort 只让前端不再等，后端还在跑、
 *      可能已经落库。文案写「失败」会让用户立刻重试 ⇒ 两次生成叠在一起。
 *   6. 定位编辑目标必须用 `data-msg-index`（整个消息数组的下标），
 *      不能用 `querySelectorAll('.message-container.user')[index]`
 *      —— 那是**用户消息子序列**的下标，中间夹了 `tool_*` 就指错人。
 *
 * 运行: node app/frontend/tests/message_edit_draft_survives.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = fs.readFileSync(path.join(HERE, '..', 'js', 'chat.js'), 'utf8');

/** 剥掉注释，避免扫到注释里的话（判据自己踩过的坑：见本轮 commit）。 */
function stripComments(src) {
  let out = '', inStr = null, esc = false, inLine = false, inBlock = false;
  for (let i = 0; i < src.length; i++) {
    const c = src[i], n = src[i + 1];
    if (inLine) { if (c === '\n') { inLine = false; out += c; } continue; }
    if (inBlock) {
      if (c === '*' && n === '/') { inBlock = false; i++; }
      else if (c === '\n') out += '\n';
      continue;
    }
    if (inStr) {
      out += c;
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === inStr) inStr = null;
      continue;
    }
    if (c === '"' || c === "'" || c === '`') { inStr = c; out += c; continue; }
    if (c === '/' && n === '/') { inLine = true; i++; continue; }
    if (c === '/' && n === '*') { inBlock = true; i++; continue; }
    out += c;
  }
  return out;
}
const BARE = stripComments(SRC);

/**
 * 切出编辑那一整段。
 *
 * ⚠ 锚点必须是**唯一**的实代码标记，不能用注释里的字样 ——
 *   老判据第一条自证就是防这个的。
 */
const START = SRC.indexOf('let _viewMessages = [];');
assert.ok(START > 0, '找不到 _viewMessages 声明 —— 移植的代码不在？');
const END = SRC.indexOf('async function loadSessions(', START);
assert.ok(END > START, '找不到 saveEditMessage 的收尾');
const BLOCK = SRC.slice(START, END);
const BLOCK_BARE = stripComments(BLOCK);

// ───────────────────── 最小 DOM ─────────────────────

function 造编辑器(初值) {
  const 属性 = {};
  return {
    value: 初值,
    isConnected: true,
    rows: 2,
    focus() { 属性.__focus = true; },
    removeAttribute(k) { delete 属性[k]; 属性.__removed = k; },
    setAttribute(k, v) { 属性[k] = v; },
    addEventListener() {},
    __属性: 属性,
  };
}

/**
 * 把编辑那一段放进 vm 真跑。
 *
 * @param {Function} fetchImpl  要替换掉的 fetch
 * @param {object|null} 编辑框 页面上的编辑框（null = 已不在 DOM）
 */
async function 跑保存(fetchImpl, 编辑框 = 造编辑器('用户刚写的内容')) {
  const 记 = { toast: [], 重渲染: 0 };
  const 容器 = {
    innerHTML: '',
    // 只认 data-msg-index 那一条：顺带证明定位**不是**靠子序列下标。
    querySelector: (sel) => (sel.includes('data-msg-index')
      ? { querySelector: (s) => (s === '.cm-edit-textarea' ? 编辑框 : null) }
      : null),
    appendChild() {},
  };
  const ctx = {
    el: (id) => (id === 'messages' ? 容器 : null),
    toast: (msg, type) => 记.toast.push({ msg, type }),
    isStreaming: false,
    sessionScopeReady: true,
    currentSessionId: 'sess-1',
    renderMessages: () => { 记.重渲染++; },
    restoreScopeFromMessages() {},
    scheduleContextUsage() {},
    fetch: fetchImpl,
    AbortController: globalThis.AbortController,
    setTimeout, clearTimeout, console,
    document: { createElement: () => 造编辑器('') },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  // 把视图消息喂进去：模拟已渲染出两条、用户正在改第 0 条
  vm.runInContext(
    BLOCK.replace('let _viewMessages = [];',
      'let _viewMessages = [{role:"user",content:"旧内容"},'
      + '{role:"assistant",content:"旧回复"}];')
    + '\n;globalThis.__probe = { saveEditMessage, getEditingIndex: () => _editingIndex };', ctx);
  await ctx.__probe.saveEditMessage(0);
  return { 记, 编辑框, ctx };
}

// ───────────────────── 静态形状 ─────────────────────

test('编辑那段必须真的落在 chat.js 里（不是凭空断言）', () => {
  assert.ok(BLOCK.includes('function startEditMessage'));
  assert.ok(BLOCK.includes('async function saveEditMessage'));
  assert.ok(BLOCK.includes('function keepEditAfterFailure'));
  assert.ok(/node\.dataset\.msgIndex\s*=/.test(BLOCK_BARE),
    'injectEditAction 没有把下标钉在节点上 ⇒ 定位会指错人');
});

test('⚠ 定位编辑目标不许用子序列下标', () => {
  assert.ok(!/querySelectorAll\(['"]\.message-container\.user['"]\)\s*\[\s*index\s*\]/
    .test(BLOCK_BARE),
    '用了 querySelectorAll(...)[index] —— 那是**用户消息子序列**的下标，'
    + '中间夹了 tool_* 就会定位到别人的提问上');
  assert.match(BLOCK_BARE, /data-msg-index/,
    '没有用 data-msg-index 反查');
});

test('渲染器必须记住当前显示的消息数组', () => {
  // 没有它，index → 原文 的映射根本不存在，编辑框回填不了原文。
  assert.match(BARE, /_viewMessages\s*=\s*Array\.isArray\(messages\)/,
    'renderMessages 没把消息数组留下来 ⇒ 编辑态拿不到原文');
});

test('保存路径里不许出现取消（那会把用户的编辑丢掉）', () => {
  const i = BLOCK_BARE.indexOf('async function saveEditMessage');
  // ⚠ 切到 BLOCK 末尾，不能再往后找 `loadSessions` —— BLOCK **就是**在它之前断的，
  //   找它会拿到 -1，slice 出 9 个字符，然后这条判据因为「切片太短」而恒红。
  const 体 = BLOCK_BARE.slice(i);
  assert.ok(体.length > 800, `切片异常，saveEditMessage 体只有 ${体.length} 字符`);

  // ⚠⚠ 只查**发请求之后**那一段。
  //   第一版查整个函数体，于是「没改动」那条早退里的
  //   `cancelEditMessage()` 也被判成违规 —— 而那正是老判据明确认可的合法用法
  //   （用户没改东西，点保存就该原样退出）。
  //   ⇒ 真正的禁令是：**失败路径**不许调取消。
  //     在失败分支里调它 = 重渲染 = 把用户刚写的字抹掉。
  const 失败段起点 = 体.indexOf('try {');
  assert.ok(失败段起点 > 0, '找不到 try 段 —— saveEditMessage 的形状变了');
  const 失败段 = 体.slice(失败段起点);
  assert.ok(!/cancelEditMessage\(\)/.test(失败段),
    'saveEditMessage 的失败路径里调了 cancelEditMessage —— '
    + '重渲染会把用户刚写的编辑连同 textarea 一起抹掉，而那是唯一一份');
  assert.ok(
    !/renderMessages\(\s*\)/.test(失败段.slice(0, 失败段.indexOf('catch'))),
    '非成功的分支里调了 renderMessages —— 同样会抹掉编辑框');
});

test('没改动 / 内容为空 两条早退仍走取消', () => {
  assert.match(BLOCK_BARE, /newText\s*===\s*String\(m\.content[\s\S]{0,120}cancelEditMessage\(\)/,
    '「没改动」这条早退不走了 —— 那会让用户点保存却什么都没发生');
  assert.match(BLOCK_BARE, /if\s*\(!newText\)\s*\{[\s\S]{0,80}toast\(/,
    '「内容为空」不再提示');
});

// ───────────────────── 行为：失败时内容必须在 ─────────────────────

test('【后端报错】失败时编辑内容必须在、且没有重渲染', async () => {
  const { 记, 编辑框 } = await 跑保存(async () => ({
    json: async () => ({ status: 'error', error: 'LLM 不可用' }),
    status: 200,
  }));
  assert.equal(编辑框.value, '用户刚写的内容', '编辑内容被吞了 —— 那是用户唯一的一份');
  assert.equal(记.重渲染, 0, '失败路径调了 renderMessages ⇒ textarea 连同文字一起被抹掉');
});

test('【网络失败】失败时编辑内容必须在、且没有重渲染', async () => {
  const { 记, 编辑框 } = await 跑保存(async () => { throw new Error('Failed to fetch'); });
  assert.equal(编辑框.value, '用户刚写的内容', '网络失败时编辑内容被吞了');
  assert.equal(记.重渲染, 0, '网络失败路径调了 renderMessages');
});

test('失败 toast 必须说清「内容还在」并带真实原因', async () => {
  const { 记 } = await 跑保存(async () => ({
    json: async () => ({ status: 'error', error: 'LLM 不可用' }),
    status: 200,
  }));
  const 文案 = 记.toast.map((t) => t.msg).join('\n');
  assert.match(文案, /保留/, 'toast 没说内容还在 —— 用户会以为白写了');
  assert.match(文案, /LLM 不可用/, '真实原因被吞了，用户没法判断要不要重试');
});

test('保存途中编辑框被清掉时也不能静默丢掉内容', async () => {
  // ⚠ 场景必须是**可达**的那个：点保存时编辑框还在（所以 newText 拿得到），
  //   请求途中被别的渲染移除 ⇒ 失败时 `editor.isConnected` 为 false，
  //   走 `keepEditAfterFailure` 的兜底分支。
  //
  //   第一版这里传的是「编辑框一开始就不存在」，那种情形下 newText 为空、
  //   代码会先走「内容不能为空」返回，**根本到不了兜底分支** ——
  //   判据于是把不可达路径当成被测行为。已改为在 fetch 里把 isConnected 置 false。
  const 编辑框 = 造编辑器('用户刚写的内容');
  const { 记 } = await 跑保存(async () => {
    编辑框.isConnected = false;          // 模拟请求途中被清掉
    throw new Error('Failed to fetch');
  }, 编辑框);
  const 文案 = 记.toast.map((t) => t.msg).join('\n');
  assert.match(文案, /用户刚写的内容/,
    '编辑框中途被清掉时把内容也一起丢了 —— 用户写的东西一个字都没剩下');
});

test('编辑框一开始就不在时要说实话，不能说「内容不能为空」', async () => {
  const 编辑框 = 造编辑器('');
  const 容器 = {
    innerHTML: '',
    querySelector: (sel) => (sel.includes('data-msg-index')
      ? { querySelector: () => null }        // 一开始就没有编辑框
      : null),
    appendChild() {},
  };
  const 记 = { toast: [], 重渲染: 0 };
  let 打过fetch = false;
  const ctx = {
    el: (id) => (id === 'messages' ? 容器 : null),
    toast: (msg) => 记.toast.push(msg),
    isStreaming: false, sessionScopeReady: true, currentSessionId: 's',
    renderMessages: () => { 记.重渲染++; },
    restoreScopeFromMessages() {}, scheduleContextUsage() {},
    fetch: async () => { 打过fetch = true; return { json: async () => ({ status: 'ok' }) }; },
    AbortController: globalThis.AbortController,
    setTimeout, clearTimeout, console,
    document: { createElement: () => 造编辑器('') },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(BLOCK.replace('let _viewMessages = [];',
    'let _viewMessages = [{role:"user",content:"旧"}];')
    + '\n;globalThis.__probe = { saveEditMessage, getEditingIndex: () => _editingIndex };', ctx);
  await ctx.__probe.saveEditMessage(0);
  assert.match(记.toast.join('\n'), /编辑框已经不在页面上/,
    '编辑框不存在时说「内容不能为空」是误导 —— 用户明明写了字，'
    + '是编辑框被别的渲染弄没了');
  assert.equal(打过fetch, false, '编辑框不存在时不该白跑一趟请求');
});

test('失败后必须把「正在编辑」恢复回来', async () => {
  // ⚠ `saveEditMessage` 在发请求**之前**就把 `_editingIndex` 置成 null
  //   （那是对的：请求期间不该再编辑同一条）。
  //   失败后不恢复的话，状态说「没人正在编辑」，
  //   而页面上还挂着一个**能继续改**的 textarea —— 两边说法不一致，
  //   下一次点 ✏️ 走的是另一条分支，用户会以为自己的改动丢了。
  const { ctx } = await 跑保存(async () => ({
    json: async () => ({ status: 'error', error: 'LLM 不可用' }),
    status: 200,
  }));
  assert.equal(ctx.__probe.getEditingIndex(), 0,
    '失败后 _editingIndex 没恢复 —— 状态与页面上那个还开着的编辑框说法不一致');
});

test('成功后 _editingIndex 必须归零（不能留在编辑态）', async () => {
  const { ctx } = await 跑保存(async () => ({
    json: async () => ({
      status: 'ok',
      session: { messages: [{ role: 'user', content: '新内容' }] },
    }),
    status: 200,
  }));
  assert.equal(ctx.__probe.getEditingIndex(), null,
    '成功后还留在编辑态');
});

// ───────────────────── 超时：不能写成「失败」 ─────────────────────

test('⚠ 超时文案不许说「失败」—— 后端那个请求还在跑', async () => {
  const { 记 } = await 跑保存(async () => {
    const e = new Error('The operation was aborted');
    e.name = 'AbortError';
    throw e;
  });
  const 文案 = 记.toast.map((t) => t.msg).join('\n');
  assert.match(文案, /后端可能仍在生成/,
    '超时没说「后端可能仍在生成」—— 用户会以为白改了并立刻重试，'
    + '而旧请求还在跑 ⇒ 两次生成叠在一起');
  assert.ok(!/^重新生成失败/.test(文案.trim()),
    '超时被写成「重新生成失败」：abort 只让前端不再等，后端照样在跑、'
    + '可能已经落库。说成失败就是新的谎报');
  assert.match(文案, /保留/, '超时时编辑内容也要保留');
});

// ───────────────────── 成功路径 ─────────────────────

test('成功后必须用**后端返回的**消息数组重画', async () => {
  const { 记 } = await 跑保存(async () => ({
    json: async () => ({
      status: 'ok',
      session: { messages: [{ role: 'user', content: '新内容' }, { role: 'assistant', content: '新回复' }] },
    }),
    status: 200,
  }));
  assert.equal(记.重渲染, 1, '成功后没有重画');
});


test('截断回复按后端消息重绘，说明未完成，不误报模型不可用或生成成功', async () => {
  const {记} = await 跑保存(async () => ({status:200,json:async()=>({status:'ok',error:'回答达到输出上限',
    session:{messages:[{role:'user',content:'新问题'},{role:'assistant',content:'保留的部分回答',generation_status:'truncated'}]}})}));
  assert.equal(记.重渲染,1);
  assert.ok(记.toast.some(t=>t.type==='error' && /回复未完成.*输出上限/.test(t.msg)));
  assert.ok(记.toast.every(t=>t.type!=='success' && !/模型不可用/.test(t.msg)));
});
