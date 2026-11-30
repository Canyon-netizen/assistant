/**
 * 单篇作用域在「切会话 / 新建会话 / 刷新」之后必须还在或被显式清掉。
 *
 * ## 起因（2026-10-03 实测）
 *
 * `paperScope` 是纯内存变量（`let paperScope = null`），刷新或切会话就清零；
 * 而 `sources` 随消息落盘（`chunk_id` / `paper_id` 都在）。
 * ⇒ 现象是**界面上看起来对的那一篇，下一次提问却不是**：
 *
 *   用户点开一条「正在读 Voyager」的历史会话
 *     → 聊天区里四张引用卡标题都是 Voyager  ✅ 看着没问题
 *     → 输入框上**没有任何作用域提示**
 *     → 下一句「继续」走**全库检索**（chat.py:2110 的 `if scoped_paper`）
 *     → 那 8 段刚显示过的内容**再出现一次**
 *
 * 这比「作用域丢了」更坏：没有提示 ⇒ 用户以为还在单篇问答里。
 *
 * ## 判据形态
 *
 * 这些是**纯函数**的行为，用 `node --test` 跑真实源码。
 * 注意 `stripComments()` —— 判据必须落在**可执行代码**上，
 * 匹配注释里的字面量等于没测。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT = join(HERE, '..', 'js', 'chat.js');
const raw = readFileSync(CHAT, 'utf8');

/** 去掉块注释与行注释 —— 判据不许匹配注释。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}
const code = stripComments(raw);

/**
 * 从函数定义处精确切出函数体（花括号配平）。
 *
 * ⚠⚠ name **必须带右括号**。`indexOf('async function loadSession')`
 *   会前缀匹配到 `loadSessions`（少一个 s），切出来的是**另一个函数**的体
 *   —— 判据恒绿，而且绿得很自信。
 *   （2026-10-03 实测：正是这个前缀匹配害得 F1 打不红。
 *     「第一次怀疑是判据自己」在这条上连中两次。）
 *
 * ⚠ 也不能 `code.slice(code.indexOf('async function loadSession'))` 切到文件末尾：
 *   `restoreScopeFromMessages` 的**定义**就紧跟在 `loadSession` 后面，
 *   定义里也含子串 `restoreScopeFromMessages(`。
 *   ⇒ 删掉「调用那一行」之后 `includes()` 仍为真 —— 还是恒绿。
 *   这就是「锚点太宽命中错分支」。
 */
function fnBody(src, name) {
  //   于是切出来的是**另一个函数**的体，判据恒绿还绿得很自信。
  //   （2026-10-03 实测：正是这个前缀匹配害得 F1 打不红，
  //     第一嫌疑又一次是判据自己。）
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

test('作用域重建函数存在', () => {
  assert.ok(/function\s+restoreScopeFromMessages\s*\(/.test(code),
    'chat.js 里没有 restoreScopeFromMessages —— 作用域无法从落盘消息重建');
});

test('★ loadSession 真的调用了它', () => {
  const body = fnBody(code, 'async function loadSession(');
  assert.ok(body.includes('restoreScopeFromMessages('),
    'loadSession 没有调用 restoreScopeFromMessages —— 切会话后作用域仍是空的');
});

test('★ 单篇会话要恢复作用域（不能只渲染消息）', () => {
  // 这条盯的是「渲染了消息就算完」那种半修：界面上看着对，
  // 但下一句提问走的不是这一篇。
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/setPaperScope\s*\(/.test(body),
    '恢复函数里没有 setPaperScope —— 找到单篇来源后也没把作用域设回去');
  assert.ok(/pids\.length\s*!==\s*1/.test(body),
    '没有「跨篇就不恢复」的判断 —— 跨篇会话会被猜成某一篇');
});

test('★ 跨篇消息不许被猜成某一篇', () => {
  // 守卫这条的**理由**：宁可不恢复，也不能猜。
  // 猜错的后果是「问的是 A 篇、界面上写着在问 B 篇」。
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/return\s+clearPaperScope\s*\(\s*\)/.test(body),
    '跨篇分支没有显式清作用域');
});

test('找不到任何来源时必须清掉作用域', () => {
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/clearPaperScope\s*\(\s*\)\s*;?\s*\}/.test(body),
    '循环走完没有兜底清作用域 —— 空会话里会挂着上一篇的提示');
});

test('★ 新建会话的后端-失败分支也必须清作用域', () => {
  // 这一支**绕过 loadSession**，所以不会被上面那条覆盖。
  // 漏了它：新会话里却还挂着上一篇的「正在问：XXX」，
  // 下一句提问就打到上一篇上去。
  const body = fnBody(code, 'async function createNewSession(');
  const elseBranch = body.slice(body.indexOf('} else {'));
  assert.ok(elseBranch.includes('clearPaperScope('),
    'createNewSession 的 else 分支没清作用域（后端没回 id 时）');
});

test('新建会话只在成功加载后返回可用于预填的会话 ID', async () => {
  const body = fnBody(code, 'async function createNewSession(');
  for (const [created, loaded, expected] of [
    [true, true, 'new-session'], [true, false, undefined], [false, false, undefined],
  ]) {
    const loads = [];
    const result = await vm.runInNewContext(body + '\ncreateNewSession()', {
      currentSessionId: 'previous-project',
      fetch: async () => ({ok: created, status: created ? 200 : 503,
        json: async () => ({session: {id: 'new-session'}})}),
      loadSession: async id => { loads.push(id); return loaded; },
      loadSessions() {},
      toast() {},
      console: {error() {}},
    });
    assert.deepEqual(loads, created ? ['new-session'] : []);
    assert.equal(result, expected);
  }
});

test('★ 重建要用 sources 里的 paper_id', () => {
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/sources/.test(body), '没读 sources');
  assert.ok(/paper_id/.test(body), '没按 paper_id 判定「是不是同一篇」');
});

test('★ 标题必须传进 setPaperScope（实参，不是有个 title 变量就够）', () => {
  // ⚠ 判据落在**实参**上：早先只查 `body` 里有没有 `title` 字样，
  //   而 `const title = ...` 那行本来就在，把实参换成 `pids[0]`
  //   判据照样绿。显示成 arXiv 编号 ⇒ 用户没法确认自己问对了没有。
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  const call = body.match(/setPaperScope\(([^)]*)\)/);
  assert.ok(call, '没有 setPaperScope 调用');
  assert.ok(/title/.test(call[1]),
    `setPaperScope 的实参里没有 title（实参：${call[1].trim()}）`
    + ' —— 输入框上会显示一串 arXiv 编号');
});

test('★ 重建要用落盘的 scoped 标记，不能从「来源只有 1 篇」反推', () => {
  // ⚠⚠ 这条是被实测打脸之后加的。
  //   第一版写的是 `pids.length === 1 → 恢复作用域`，看起来成立。
  //   但**全库检索去重后也常常只剩 1 篇** —— 实测 `AcoustoBots`
  //   这种生僻专名做一次普通全库提问只命中 1 篇。
  //   ⇒ 反推把那次提问误判成「在问这一篇」，之后每句都被 paper_id 锁死。
  //   正确做法是信后端落盘的 `extra["scoped"]`。
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/m\.scoped\s*!==\s*true/.test(body),
    '没有「看落盘标记」这一步 —— 退回了从 sources 反推的错误做法');
  assert.ok(!/pids\.length\s*===\s*1\s*\)\s*\{\s*setPaperScope/.test(body),
    '仍然用「只有 1 篇」当恢复条件');
});

test('★ 标记缺失的老会话不许猜（宁可回到全库）', () => {
  // 「不知道」既不是「是」也不是「不是」—— 两种猜法都会错。
  const body = fnBody(code, 'function restoreScopeFromMessages(');
  assert.ok(/if\s*\(\s*m\.scoped\s*!==\s*true\s*\)\s*continue/.test(body),
    '老会话（没有 scoped 标记）会被当成作用域恢复');
});

test('作用域仍由 Chat 对象导出（papers.js 靠它接线）', () => {
  assert.ok(/setPaperScope,/.test(code) && /clearPaperScope,/.test(code),
    '作用域接口没挂在 Chat 上 —— papers.js 的「问这一篇」按钮会 ReferenceError');
  assert.ok(/getPaperScope/.test(code), '缺 getPaperScope —— 外部无法读当前作用域');
  // ⚠ 这一条盯的是「函数写了但没导出」：外部读历史会话后想知道
  //   「界面认为在问哪篇」时只能去抠 DOM，而抠 DOM 抠不出未渲染的状态。
  assert.ok(/restoreScopeFromMessages,/.test(code),
    'restoreScopeFromMessages 没挂在 Chat 上 —— 外部无从验证作用域恢复');
});
