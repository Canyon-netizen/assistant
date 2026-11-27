/**
 * app/frontend/tests/typeof_guard_reachable.test.mjs
 *
 * 通用防线：`typeof X === 'function'` 这类守卫，**只有在 X 真的到得了的时候
 * 才允许存在**。
 *
 * ## 这个判据来自哪一次实测（2026-10-08）
 *
 * `app/frontend/js/assembler.js` 的 `bootAfterMount()` 里有三个同形态的守卫：
 *
 *   | 守卫目标            | 定义在哪              | 宿主文件被加载？ | 守卫真值 |
 *   |---------------------|-----------------------|------------------|----------|
 *   | `checkForUpdate`    | `js/update.js:4`      | ❌ 孤儿          | **恒假** |
 *   | `showHealthBadge`   | `js/health.js:150`    | ✅               | 真       |
 *   | `renderCurrentProfile` | `js/profile.js:97`  | ✅               | 真       |
 *
 * node + vm 里加载各文件后读全局作用域，实测 `typeof checkForUpdate === 'undefined'`。
 *
 * ⚠⚠ 三个看起来一模一样，性质却完全不同：
 *   · `showHealthBadge` / `renderCurrentProfile` 是**容错**——
 *     「万一那个脚本没加载成功，就跳过这一步，不影响页面可用」。
 *   · `checkForUpdate` 是**掩盖**——它的宿主文件 `update.js` **从来不会被加载**
 *     （一份登记在案的孤儿前端文件，见
 *     `tests/repo_hygiene/test_frontend_files_are_loaded.py`），
 *     所以这个守卫从写下那天起就没让任何一行代码跑过，
 *     而读代码的人会以为「新版本检查在跑」。
 *
 * ⇒ 两者的区别只有一条：**守卫目标的定义，是否待在一个会被加载的文件里。**
 *   本判据就只钉这一条。
 *
 * ## 为什么值得单独一个通用判据
 *
 * 「孤儿 js 文件」那类扫描（`test_frontend_files_are_loaded.py`）只钉「谁没被加载」，
 * **看不到「加载着的文件里有没有在等一个永远等不到的东西」**。
 * 本项目已经因此漏掉两处：
 *   · `assembler.js` 的 A-020 更新检查（A-020，2026-10-08 修）
 *   · `chat-search.js` 曾直接读裸 `currentSessionId`，而它在 `chat.js` 里是
 *     IIFE 局部的 `let`（`window` 上计数为 0）⇒ A-033 会话内搜索
 *     **从头到尾没成功过**，每次输入搜索词就抛 ReferenceError（见 `9a9c16e`）
 *
 * 两者同族：一个跨文件符号「看起来存在」而实际不可达。
 *
 * ## 判据口径（每一条都要能回答「它凭什么红」）
 *
 * ① 「已加载」只认 `index.html` 里 `<script src="/static/js/…">` 的**字面清单**
 *    —— 那是页面真会执行的那些。组件里的内联 `<script>` 由 assembler 重建执行
 *    （`assembler.js:148-176`，因为 HTML5 规定 `innerHTML` 插入的 script 不执行），
 *    那类跨文件依赖由 `favorites_wired.test.mjs` 的「内联 onclick 必须有真全局定义」
 *    负责，本文件不重复。
 * ② **先剥注释再扫**。本项目的老坑：判据扫到注释里的文字 ⇒ 判的不是产品行为
 *    （`chat.js:3454`、`favorites_wired` 那条超时判据都栽过）。
 * ③ **本文件内的定义不算跨文件依赖** —— `typeof` 守着一个同文件里的函数是
 *    合理的可选依赖（测试替身、可选模块），不是本判据要抓的东西。
 */
import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');

/** 剥注释。⚠ 判据必须先剥再扫，否则扫到的是注释里的文字。 */
const 剥注释 = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');

// ── 已加载清单：只认 index.html 的字面 <script src> ──────────────
const indexHtml = 剥注释(read('index.html'));
const 已加载 = [...indexHtml.matchAll(/<script[^>]+src=["'][^"']*\/static\/js\/([^"'?]+)/g)]
  .map((m) => m[1])
  .filter((f) => existsSync(join(FRONT, 'js', f)));
assert.ok(已加载.length >= 15,
  `只认出 ${已加载.length} 个已加载 js —— 清单本身失效，本文件会整片恒绿。\n${已加载}`);

const 全部Js = readdirSync(join(FRONT, 'js')).filter((f) => f.endsWith('.js'));
const 未加载 = 全部Js.filter((f) => !已加载.includes(f));

/** 顶层声明才会进全局（经典 <script> 里的 `function` / `async function`）。 */
const 顶层定义 = (src, 名) => {
  const s = 剥注释(src);
  return new RegExp('^(?:async\\s+)?function\\s+' + 名 + '\\s*\\(', 'm').test(s)
    || new RegExp('^\\s*window\\.' + 名 + '\\s*=', 'm').test(s);
};

/**
 * ⚠ 任何缩进的函数声明 —— **含块内的**。
 *
 * 存在的理由是一个实测出来的真缺口（变异台 A4）：
 *   把 `health.js` 的顶层 `async function showHealthBadge` 缩进两格
 *   （等价于被 IIFE 或块作用域包住）⇒ 它**不再进全局** ⇒ assembler.js
 *   那个 `typeof showHealthBadge` 守卫静默变假。
 *   ⚠⚠ 实测 `cross_file_symbols.test.mjs` 在这个变异下**也没有红**
 *   ⇒ 「守卫守着一个被包住的函数」当时谁都没覆盖。
 *
 *   为什么放宽到「任意缩进」不会把内建/局部变量那批误报带进来：
 *   `typeof fn` / `typeof handler` / `typeof name` 这几个是局部变量，
 *   它们**连一行 function 声明都没有** ⇒ 两条判定都为空 ⇒ 照旧跳过。
 *   放宽只影响「真的有同名函数、但它被包住了」这一种 —— 那正是要抓的。
 */
const 任意函数声明 = (src, 名) => {
  const s = 剥注释(src);
  return new RegExp('^\\s*(?:async\\s+)?function\\s+' + 名 + '\\s*\\(', 'm').test(s)
    || new RegExp('^\\s*window\\.' + 名 + '\\s*=', 'm').test(s);
};

const srcOf = (f) => read('js/' + f);

/** 找出一个守卫目标的定义在哪些文件里（不管加载与否、顶层与否）。 */
function 定义在哪(名) {
  const 命中 = [];
  for (const f of 全部Js) {
    if (任意函数声明(srcOf(f), 名)) {
      命中.push({ 文件: f, 已加载: 已加载.includes(f), 顶层: 顶层定义(srcOf(f), 名) });
    }
  }
  return 命中;
}

// `typeof X === 'function'` / `typeof X !== 'undefined'` / `typeof window.X === ...`
const 守卫式 = /typeof\s+(?:window\s*\.\s*)?([A-Za-z_$][\w$]*)\s*[!=]==?\s*['"](?:function|undefined)['"]/g;

/**
 * 收集所有「跨文件、且实现存在」的 typeof 守卫。
 *
 * ⚠⚠⚠ 射程收窄是被实测逼出来的，第一版把 16 处全报成红：
 *   · `AbortController` / `window` / `alert` / `hljs` —— **浏览器内建**，
 *     由环境提供，全仓当然没有定义；
 *   · `fn` / `handler` / `name` —— **函数参数与局部变量**，`typeof` 守
 *     一个局部变量是完全合法的可选依赖。
 * ⇒ 本判据只管一件事：**实现存在（某个 js 有顶层定义）但到不了
 *   （那个文件不会被加载）**。这正是「掩盖功能缺失的幌子」那一种。
 *
 * ⇒ 「全仓根本没有定义」不在本判据射程内（那是另一族：内建、笔误、
 *   局部变量混在一起，分不开就不该报）。那一族由
 *   `favorites_wired.test.mjs` 的「内联 onclick 必须有真全局定义」负责。
 */
function 跨文件守卫() {
  const 出 = [];
  for (const f of 已加载) {
    const s = 剥注释(srcOf(f));
    for (const m of s.matchAll(守卫式)) {
      const 名 = m[1];
      // ⚠⚠ 跳过条件是「**本文件里有任何定义**」，不是「本文件顶层有定义」。
      //   实测踩到的：`papers.js` 里 `typeof loadLibrary` 的守卫与
      //   `loadLibrary` 的定义**在同一个文件**，而那个定义被 IIFE 包着
      //   （所以进不了全局，但它**就在本地可达**）⇒ 守卫是合法的可选依赖。
      //   写成「顶层定义」会把它误报成恒假。
      if (任意函数声明(s, 名)) continue;
      const 处 = 定义在哪(名);
      if (!处.length) continue;                // 内建 / 笔误 / 局部 ⇒ 不在射程
      出.push({ 文件: f, 名, 处 });
    }
  }
  return 出;
}

// ── ① 主防线 ────────────────────────────────────────────────────
test('跨文件 typeof 守卫的目标，必须真的到得了全局作用域', () => {
  const 坏 = [];
  for (const { 文件, 名, 处 } of 跨文件守卫()) {
    if (处.some((x) => x.已加载 && x.顶层)) continue;   // 已加载 + 顶层 ⇒ 可达
    坏.push({
      文件, 名,
      处: 处.map((x) => (x.已加载 ? '' : '未加载的 ') + x.文件 + (x.顶层 ? '' : '（声明被包住，进不了全局）')),
    });
  }
  assert.deepEqual(坏, [],
    `这些 typeof 守卫永远为假 —— 它们守着一个到不了的东西：\n` +
    坏.map((b) => `  · ${b.文件}: typeof ${b.名} —— ${b.名} 定义在 ${b.处.join('、')}` +
      ` ⇒ 该守卫从写下起就没跑过`).join('\n') +
    `\n\ntypeof 守卫的含义是「依赖可有可无」。` +
    `若那个依赖其实是「根本没有」（未加载）或「进不了全局」（被 IIFE/块包住），` +
    `守卫就把功能缺失说成了容错。`);
});

// ── ② 负控：本文件必须真的扫得到东西 ────────────────────────────
test('⚠ 判据本身扫得到守卫（否则上一条恒绿）', () => {
  const 全部 = 跨文件守卫();
  assert.ok(全部.length >= 1,
    '一个跨文件 typeof 守卫都没扫到 ⇒ 上一条判据恒绿。' +
    '可能的原因：正则失效、剥注释把代码吃掉了、或全部守卫都改成了本文件内的。');
});

// ── ③ 已加载清单必须是真的（防止清单本身腐烂）──────────────────
test('已加载清单与 index.html 的字面 script src 一致', () => {
  const 声明 = [...indexHtml.matchAll(/<script[^>]+src=["'][^"']*\/static\/js\/([^"'?]+)/g)]
    .map((m) => m[1]);
  const 存在 = 声明.filter((f) => existsSync(join(FRONT, 'js', f)));
  assert.deepEqual([...已加载].sort(), [...存在].sort(),
    '已加载清单与 index.html 对不上 ⇒ 判据在扫一份想象的清单');
});

test('未加载清单里确实有孤儿文件（否则「孤儿」这个概念没被验证）', () => {
  // 不钉具体名单（那会随页面演进变红），只钉「确实存在未加载的 js」
  assert.ok(未加载.length >= 1,
    `一份未加载的 js 都没有了？${全部Js.length} 个文件全被加载。` +
    '若属实请把本判据改成显式名单并更新注释。');
});
