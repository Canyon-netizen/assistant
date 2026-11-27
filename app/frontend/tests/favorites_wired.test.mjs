/**
 * app/frontend/tests/favorites_wired.test.mjs
 *
 * 守卫：收藏夹（A-035）必须真的接上了。
 *
 * ## 这个缺陷当初为什么躲过了所有检查（2026-10-07 实测）
 *
 * 四样东西**早就在**仓库里：
 *
 *   · 后端三个端点   `app/backend/favorite.py:148/152/174`
 *   · 入口按钮        `components/chat-sidebar.html:215` 的 `onclick="cmOpenFavoritesPanel()"`
 *   · 样式            `theme.css:297-390` 十个 `.cm-fav-*` 类
 *   · 前端判据体系    一整套 .test.mjs
 *
 * 而 `cmOpenFavoritesPanel` **全仓没有定义** ⇒ 用户点那颗 ⭐ 得到一个
 * `ReferenceError`，界面上没有任何解释。
 *
 * ⚠⚠ 它躲过检查的原因很具体：`message-edit` 那次是靠
 * 「这个 js 文件没有 HTML 加载它」被查出来的，而**这一条所在的文件是加载的**
 * （代码折在 chat.js 里）⇒ 「孤儿 js」那类扫描对它完全无效。
 *
 * ⇒ 所以本文件的核心是**跨契约一致性**：
 *   「HTML 里出现的每个内联 `onclick="xxx()"` 都必须真的挂到 window 上」。
 *   这一条一次抓住所有同族，而不只这一个函数。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { readdirSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const REPO = join(FRONT, '..', '..');
const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');

const chat = read('js/chat.js');
const sidebar = read('components/chat-sidebar.html');
const favBackend = readFileSync(join(REPO, 'app/backend/favorite.py'), 'utf8');

/**
 * 从 `函数名(` 起、到下一个顶层 `\n  }` 为止，取出**那段函数体**。
 *
 * ⚠⚠ 变异台抓出来的：前 7 条里有 5 条「实得绿」，全因为断言是对
 *   **整个 chat.js** 做字符串匹配 —— 而那些字符串在文件别处也存在
 *   （`_favFetch('/api/favorites')` 在 toggle 与 open 两处都有、
 *   `cm-fav-empty` 在开面板与空态两处都有……）
 *   ⇒ 把功能主体删掉，断言照样绿。**判据没牙齿。**
 *
 * ⇒ 所有语义断言都必须限定在「这段函数的**内部**」。
 */
function fn(名) {
  const i = chat.indexOf('function ' + 名 + '(');
  if (i < 0) return '';
  // 从 i 起找下一个「行首两空格 + }」作为结束
  const j = chat.indexOf('\n  }', i);
  return j < 0 ? chat.slice(i) : chat.slice(i, j);
}
const 剥注释 = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');

// ── 1. 那个函数现在必须真的存在，且挂到了 window ─────────────
test('cmOpenFavoritesPanel 有实现', () => {
  assert.match(chat, /function\s+cmOpenFavoritesPanel\s*\(/);
});

test('⚠ 挂到了 window（内联 onclick 走全局作用域查找）', () => {
  // ⚠ 这正是缺陷当初的样子：函数只存在于 IIFE 里，按钮点下去照样 ReferenceError
  assert.match(chat, /window\.cmOpenFavoritesPanel\s*=\s*cmOpenFavoritesPanel/,
    '函数没挂到 window ⇒ chat-sidebar.html:215 的内联 onclick 找不到它');
});

test('通用防线：每个内联 onclick 的函数都必须真的有全局定义', () => {
  const 组件 = readdirSync(join(FRONT, 'components'))
    .filter(f => f.endsWith('.html'))
    .map(f => join('components', f));
  const 文件 = ['index.html'].concat(组件);

  // ⚠⚠ 定义的来源**不止 chat.js** —— 第一版我只扫 chat.js，
  //   于是 `cycleTheme`（`index.html:1000` 内联脚本）与
  //   `openSettings`（`settings.js`）被误报成「缺失」。
  //   ⇒ 这是一条**误报的判据**，比没判据更坏：它会让人去「修」根本没坏的东西。
  const 源 = [chat].concat(
    readdirSync(join(FRONT, 'js'))
      .filter(f => f.endsWith('.js'))
      .map(f => read(join('js', f))),
    // index.html 里的内联 <script> 也定义全局函数
    read('index.html'),
    组件.map(f => read(f))
  ).join('\n');

  const 出现 = [];
  for (const rel of 文件) {
    const src = read(rel);
    const re = /onclick="([A-Za-z_$][\w$]*)\s*\(/g;
    let m;
    while ((m = re.exec(src)) !== null) 出现.push({ 来自: rel, 名: m[1] });
  }

  // 三种合法的全局定义形式
  const 已定义 = (n) => {
    const esc = n.replace(/\$/g, '\\$');
    return new RegExp(
      'window\\.' + esc + '\\s*=' +            // window.x = …
      '|function\\s+' + esc + '\\s*\\(' +          // function x(…
      '|(const|let|var)\\s+' + esc + '\\s*='      // const x = …
    ).test(源);
  };

  // `Chat.*` 是对象方法，不走全局作用域查找
  //
  // ⚠ 已查实但**待你拍板**的一处：见下方 KNOWN_GAPS。
  // ✅ 2026-10-07：`cmAdjustContext` **已处置**（删掉上一代残留的 `cm-context` 块）。
  //   实测真相：新实现在 `index.html` 的 composer 与状态栏两处都有 `cu-ctx-*`，
  //   由 `chat.js` 的 `CTX_IDS = ['token-counter','status-tokens']` 统一渲染
  //   （含百分比、80% 预警、状态色、可点开的浮层）⇒ 功能不缺，缺的那块是死的。
  //   ⇒ 留 KNOWN_GAPS 空字典：处置完就该清掉，别让它变成「永远豁免」。
  const KNOWN_GAPS = {};
  const 未处置 = [...new Set(出现.map(x => x.名))]
    .filter(n => n !== 'Chat' && !已定义(n) && !(n in KNOWN_GAPS));
  const 已登记 = [...new Set(出现.map(x => x.名))]
    .filter(n => n in KNOWN_GAPS);

  assert.deepEqual(未处置, [],
    '这些内联 onclick 调用的函数**全局无定义** ⇒ 点一下就 ReferenceError\n'
    + '  ⚠ 修法分两种：接上功能（写实现）或删掉死 UI（那也是对的），'
    + '不能留着 ReferenceError。');
  console.log('    已登记待拍板：' + (已登记.join(', ') || '（无）'));
});

// ── 2. 端点要对得上后端，不能自造路径 ──────────────────────
test('前端调的端点在后端真的存在', () => {
  assert.match(favBackend, /@app\.get\("\/api\/favorites"\)/);
  assert.match(favBackend, /@app\.post\("\/api\/favorites"\)/);
  assert.match(favBackend, /@app\.delete\("\/api\/favorites\/\{session_id\}\/\{index\}"\)/);
  // ⚠⚠ 必须匹配**独立的 GET 调用**。第一版只写 `\/api\/favorites`
  //   （无引号要求），而 DELETE 那行是 `'/api/favorites/' + encode...`
  //   —— 它同样包含这个子串 ⇒ 把 GET 换成自造路径后断言照样绿
  //   （变异台 A3 实测「实得绿」）。
  assert.match(fn('cmOpenFavoritesPanel'), /_favFetch\('\/api\/favorites'\)/,
    '面板本体里没有 GET /api/favorites ⇒ 打开就是空面板');
  assert.match(fn('cmOpenFavoritesPanel'), /\/api\/favorites\//,
    '没有 DELETE 路径 ⇒ 删不掉收藏');
});

test('后端读了 session_id / index / content / role 四个字段，前端四个都传', () => {
  for (const k of ['session_id', 'index', 'content', 'role']) {
    assert.match(chat, new RegExp(k + ':'), '前端没传 ' + k);
  }
});

// ── 3. 超时 ≠ 失败（本项目的固定教训）───────────────────────
// ⚠⚠ 这两条原先是**一条**判据，用 `chat.slice(FAV_TIMEOUT_MS, +4000)`
//   一个窗口同时扫两件事。独立复核把它拆开了，因为那个窗口**在说谎**：
//
//   · `FAV_TIMEOUT_MS` 在 `_favFetch`（chat.js:4655）里；
//   · 而「后端可能已生效」的文案在**另外两个函数**的 catch 里
//     （`toggleFavorite:4697`、`cmOpenFavoritesPanel:4763`）
//     —— 离 `_favFetch` 隔着 200~800 行，全靠 4000 字符窗口扫过去。
//   ⇒ 那条判据一直在**测窗外的东西**：`_favFetch` 里根本没有任何
//     用户可见文案，所以「不许写失败」其实是恒绿的，而「要有后端」
//     满足的是另一个函数的字符串。
//   ⇒ 拆成两条，各自按名取全 body（`fn()`），窗口这个悬崖一并消失。

test('fetch 封装有独立超时上限（AbortController + 毫秒数）', () => {
  const 段 = fn('_favFetch');
  assert.match(段, /FAV_TIMEOUT_MS/,
    'fetch 封装里没有超时上限 ⇒ 后端不回就永远转圈');
  assert.match(段, /AbortController/,
    '有超时数字但没有 AbortController ⇒ 那个数字什么也没取消');
});

test('⚠ 超时文案不写「失败」，且必须说清后端可能已生效', () => {
  // abort 只让前端不再等，后端那个 toggle / DELETE 照样生效
  // ⇒ 写「失败」会让用户重试两次，而收藏已经被 toggle 掉了。
  for (const 名 of ['toggleFavorite', 'cmOpenFavoritesPanel']) {
    // ⚠⚠ 必须先剥注释 —— 这两个函数的 catch 上面**就写着**
    //   「⚠ 超时 ≠ 失败：…⇒ 文案不写「失败」」这句注释本身。
    //   不剥的话，下面那条 doesNotMatch 匹配到的是注释，不是产品文案。
    //   （本项目的老坑：判据扫到注释里的文字 ⇒ 判的不是产品行为。）
    const 段 = 剥注释(fn(名));
    assert.match(段, /catch[\s\S]{0,300}超时/,
      `${名}()：catch 里没有超时文案 ⇒ 超时和普通报错长得一样`);
    assert.doesNotMatch(段, /超时[\s\S]{0,40}失败/,
      `${名}()：超时文案不许写「失败」—— 后端那次请求还在跑、可能已生效：\n${段}`);
    assert.match(段, /超时[^'"`]*后端/,
      `${名}()：超时文案必须说清「后端可能已生效」，否则用户会盲目重试：\n${段}`);
  }
});

// ── 4. 不许静默，也不许编 ──────────────────────────────────
test('空列表有明确文案', () => {
  assert.match(fn('cmOpenFavoritesPanel'), /cm-fav-empty/);
  // ⚠ 必须落在 items.length 判断之后，否则「读不出来」那段里的
  //   同一句文案就能把它满足掉（变异台 A8 实测过这个形态）。
  assert.match(fn('cmOpenFavoritesPanel'),
    /if\s*\(\s*!items\.length\s*\)[\s\S]{0,200}还没有收藏/,
    '空列表什么都不说 ⇒ 用户以为是 bug');
});

test('读不出来要说读不出来', () => {
  assert.match(fn('cmOpenFavoritesPanel'), /catch[\s\S]{0,300}读不出来/,
    '读失败必须说「读不出来」，不能显示成「没有收藏」');
});

test('⚠ 不编造 session_title', () => {
  // chat.js 里**没有**会话标题的现成来源；为了一个展示字段去新增状态
  // 会引入与并发会话改动的耦合。宁可少说，不要编 ——
  // 编一个「当前会话标题」会一直显示错的东西。
  assert.match(chat, /session_title:\s*''/);
});

// ── 5. 安全性：收藏内容是聊天正文，拼 innerHTML 必须转义 ────
test('渲染转义（收藏内容来自用户输入）', () => {
  const 段 = chat.slice(chat.indexOf('function cmOpenFavoritesPanel'));
  assert.match(段, /escapeHtml\(String\(f\.content/,
    '收藏内容是聊天正文，原样拼进 innerHTML 就是 XSS');
  assert.match(段, /escapeHtml\(String\(f\.session_title/);
});

// ── 6. 别为了修这个把入口删了 ──────────────────────────────
test('侧边栏 ⭐ 按钮仍在，且调的是真存在的那个函数', () => {
  assert.match(sidebar, /id="btn-favorites"/,
    '入口被删了 —— 那不是修法，是把功能藏起来');
  // 按钮上的 onclick 必须指向真实存在的入口，不能指向另一个不存在的名字
  const 行 = sidebar.split('\n').find(l => l.includes('id="btn-favorites"'));
  assert.ok(行, '找不到那颗按钮');
  const m = 行.match(/onclick="([A-Za-z_$][\w$]*)\(/);
  assert.ok(m, '按钮没有 onclick');
  assert.equal(m[1], 'cmOpenFavoritesPanel',
    '按钮调的是 ' + m[1] + '，不是收藏面板');
});