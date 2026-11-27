/**
 * app/frontend/tests/cross_file_symbols.test.mjs
 *
 * 守卫：**跨文件引用的符号必须真的可达**（2026-10-07 实测抓到 3 处）
 *
 * ## 这组判据治的病
 *
 * 本项目的前端大量使用 `(() => { ... })()` IIFE（chat.js 就是），
 * 于是**里面声明的一切都是局部的**：别的文件读不到。
 *
 * 实测抓到三处，全是「注释在骗人」：
 *
 * | 位置 | 注释怎么说 | 实际 |
 * |---|---|---|
 * | `chat-search.js:4` | 「依赖：chat.js 的 `currentSessionId`」 | 那是 chat.js 的 **IIFE 局部 `let`**（`window.currentSessionId` 计数 = 0）⇒ **每次搜索都 ReferenceError** |
 * | `chat-search.js:81` | 「跳转到命中消息（复用 chat.js 的 `jumpToMessage`）」 | 该函数**全仓没有定义** ⇒ `typeof` 守卫恒假 ⇒ 点结果永远不跳 |
 * | `chat-search.html:100` | 「跳转高亮（jumpToMessage 用）」 | CSS 在等一个不存在的实现 |
 *
 * ⇒ **A-033 会话内搜索从未成功过**，而它有完整的 UI、有 CSS、有判据。
 * 这与「孤儿 js」「内联 onclick 无定义」同族，但**更隐蔽**：
 * 那两类没有注释误导，这一类的注释**明确声称已经接好了**。
 *
 * ## 为什么不用「文件有没有被加载」那套
 *
 * `chat-search.js` / `app.js` 都是**加载了的**（a3ff65a 那条守卫查不出来）。
 * ⇒ 只能从**符号可达性**这一层查。
 *
 * ## 怎么验「可达」而不是「存在」
 *
 * 存在 ≠ 可达。一个符号即使 `function f(){}` 写在某个 IIFE 里，
 * 别的文件也看不见它。
 *
 * ⇒ 本文件取每个「IIFE 文件」的 `window.*` 导出表，
 *   要求跨文件引用只能命中那张表里的名字。
 */
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');

const chat = read('js/chat.js');
const search = read('js/chat-search.js');
const app = read('js/app.js');

/** 剥掉注释与字符串字面量 —— 否则会扫到注释里的名字（本项目的老坑）。 */
function 代码(源码) {
  return 源码
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    // ⚠⚠ 这一条**不能少**：少了它，注释里写的 `jumpToMessage()`
    //   会被当成真调用点 ⇒ 判据自己制造出一个假缺陷（实测过）。
    .replace(/^\s*\/\/.*$/gm, ' ')
    .replace(/^\s*\/\/.*$/gm, ' ')
    .replace(/`(?:[^`\\]|\\.)*`/g, '``')     // 模板字符串
    .replace(/'(?:[^'\\]|\\.)*'/g, "''")     // 单引号
    .replace(/"(?:[^"\\]|\\.)*"/g, '""');    // 双引号
}

/** 一个文件里 window.<名> = … 的全部名字。 */
function windowExports(源码) {
  const out = new Set();
  for (const m of 代码(源码).matchAll(/window\.([A-Za-z_$][\w$]*)\s*=/g)) out.add(m[1]);
  return out;
}

// ── 1. chat.js 必须真的导出了跨文件要用的两个 ─────────────────
test('⚠ chat.js 导出了 Chat.currentSession（会话内搜索靠它取会话 id）', () => {
  assert.match(chat, /currentSession:\s*\(\)\s*=>\s*currentSessionId/,
    'Chat 对象上没有会话 id 的读法 ⇒ 别的文件只能读 IIFE 内的局部变量 ⇒ ReferenceError');
});

test('⚠ chat.js 导出了 window.jumpToMessage（chat-search 调的是裸函数名）', () => {
  assert.match(chat, /window\.jumpToMessage\s*=\s*jumpToMessage/,
    'chat-search.js 调 `jumpToMessage(index)` 是**裸调用** ⇒ 必须挂 window');
  assert.match(chat, /function\s+jumpToMessage\s*\(/, 'jumpToMessage 只有调用方没有定义方');
});

// ── 2. chat-search.js 不得再裸读 chat.js 的 IIFE 内部变量 ─────
test('⚠ chat-search.js 不再裸读 currentSessionId', () => {
  const src = 代码(search);
  // 允许出现在 `Chat.currentSession()` 里；不许作为**裸标识符**出现
  const 裸 = src.match(/(?<![.\w$])currentSessionId(?!\s*:)/g) || [];
  assert.deepEqual(裸, [],
    'currentSessionId 是 chat.js 的 IIFE 局部变量 ⇒ 跨文件读它必然 ReferenceError');
  assert.match(src, /Chat\.currentSession\(\)/,
    '必须改走 Chat.currentSession()');
});

test('⚠ chat-search.js 不再裸调 jumpToMessage（它曾只有调用方）', () => {
  const src = 代码(search);
  // 守卫里的 typeof 不是调用；真调用点必须写成 window.jumpToMessage(...)
  const 裸调点 = src.match(/(?<![.\w$])jumpToMessage\s*\(\s*index\s*\)/g) || [];
  const 显式调 = src.match(/window\.jumpToMessage\s*\(\s*index\s*\)/g) || [];
  // ⚠⚠ 我第一版写的是 `assert.equal(裸.length, 显.length)` ——
  //   而**显式调用本来就该是 1 个**，裸的才是 0 个 ⇒
  //   0 == 1 必然失败，而正确代码也会红。
  //   ⇒ 这是一条**恒红**的判据（比恒绿更隐蔽：它让我以为「修不好」）。
  assert.equal(裸调点.length, 0,
    '调用 jumpToMessage 必须显式走 window. —— 裸调用在 IIFE 文件里取不到东西');
  assert.ok(显式调.length >= 1,
    '压根没有显式调用点 ⇒ 搜索结果点了还是不会跳');
});

// ── 3. app.js 的延迟加载不再是空壳 ───────────────────────────
test('⚠ app.js 的 loadNonCritical 不再是永远空转的 tasks 数组', () => {
  const src = 代码(app);
  assert.doesNotMatch(src, /typeof\s+loadSessionList/,
    'loadSessionList 全仓没有定义 ⇒ 那个 if 恒为 false ⇒ tasks 永远是空数组');
  assert.match(src, /Chat\.loadSessions\s*\(/,
    '会话列表的真名是 Chat.loadSessions()');
});

// ── 4. 通用防线：跨文件引用的裸标识符必须在对方 window 导出表里 ──
test('通用防线：每个裸跨文件调用都要有 window 兜底', () => {
  // 已知的、有 window 导出的全局（util.js 等非 IIFE 文件挂的）
  const 全局 = new Set(windowExports(read('js/util.js')));
  for (const f of readdirSync(join(FRONT, 'js'))) {
    if (f.endsWith('.js')) for (const n of windowExports(read(join('js', f)))) 全局.add(n);
  }
  // 浏览器与语言内建
  for (const n of ['fetch', 'setTimeout', 'clearTimeout', 'console', 'document',
                   'window', 'JSON', 'Object', 'Array', 'String', 'Number',
                   'Math', 'Promise', 'encodeURIComponent', 'decodeURIComponent',
                   'URLSearchParams', 'AbortController', 'setInterval',
                   'clearInterval', 'requestAnimationFrame', 'TextEncoder',
                   'TextDecoder', 'structuredClone', 'crypto', 'performance'])
    全局.add(n);

  const 导出 = windowExports(chat);
  for (const n of 导出) 全局.add(n);

  // ⚠ 只查「在本文件里没有定义、却当函数调用」的裸名字。
  //   这类名字要么来自别的文件（必须挂 window），要么是拼错的。
  const 本地定义 = new Set();
  for (const m of 代码(search).matchAll(/(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)/g))
    本地定义.add(m[1]);
  for (const m of 代码(app).matchAll(/(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)/g))
    本地定义.add(m[1]);

  const 拼错的 = [];
  for (const [名, src] of [['chat-search.js', 代码(search)], ['app.js', 代码(app)]]) {
    for (const m of src.matchAll(/(?<![.\w$'"`])([A-Za-z_$][\w$]*)\s*\(/g)) {
      const n = m[1];
      if (本地定义.has(n) || 全局.has(n)) continue;
      if (n === 'if' || n === 'for' || n === 'while' || n === 'switch' ||
          n === 'catch' || n === 'return' || n === 'function' || n === 'await' ||
          n === 'typeof' || n === 'new' || n === 'do' || n === 'else') continue;
      拼错的.push(名 + ': ' + n + '()');
    }
  }
  assert.deepEqual([...new Set(拼错的)], [],
    '这些函数在本文件没定义、也不在任何 window 导出表里 ⇒ 调用时必然 ReferenceError');
});

// ── 5. 注释不许继续骗人 ──────────────────────────────────────
test('⚠ 那两句骗人的注释不许留在原地', () => {
  // 这类注释的杀伤力在于「读起来像是接好了」——
  // 下一个人会因此相信它是好的，压根不去查。
  //
  // ⚠⚠ 第一版这条**误伤了我自己**：我在解释缺陷时写了
  //   「而本文件第 4 行的注释写着「依赖：chat.js 的 currentSessionId」」
  // —— 那是**讨论缺陷**，不是**声称依赖存在**，却被 doesNotMatch 抓到。
  // ⇒ 判据必须只看「以依赖/复用开头声明」的那几行。
  const 声称 = search.split('\n')
    .filter(l => /^\s*\/\/\s*(依赖|.*复用)/.test(l));
  const 还在 = 声称.filter(l =>
    /依赖：chat\.js 的 currentSessionId/.test(l) ||
    /复用 chat\.js 的 jumpToMessage/.test(l));
  assert.deepEqual(还在, [],
    '这两句声称已经接好了，而它们恰恰是缺陷本身 —— 下一个人会因此信了它、压根不去查');
});
