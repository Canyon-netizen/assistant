#!/usr/bin/env node
// tests/e1/test_health_badge_mounted.mjs
//
// 被测对象：app/frontend/index.html 的**结构** + app/frontend/css/cursor.css 的**样式**。
//
// 这个文件补的是一个已经确认过的失效：js/health.js 里
//   showHealthBadge(badgeId='health-badge')   → 改徽章文字与 className
//   checkHealth(containerId='health-results') → 往容器灌 .health-item
// 两个函数开头都是 `if (!x) return;`，而 index.html 里**这两个 id 都不存在**
// （改之前 grep 命中 0），assembler.js:188 调 showHealthBadge() 也是空转。
// 也就是说：检查算出来了、判据上一轮也修对了，**界面上什么都没有**。
//
// 为什么放 tests/e1/ 而不是 app/frontend/tests/：
//   app/frontend/tests/ 那 29 个 .test.mjs 测的是 js/*.js 的**行为**（跑真实现）；
//   这里一条 js 都不用跑，验的是「index.html 里那个节点在不在、css 里那几态在不在」——
//   是页面的**静态结构**问题，与 e1 同类（e1 那三个文件也全是读文件比对）。
//
// 为什么同时有 tests/e1/test_health_badge_mounted.py：
//   pytest.ini 里写的是 `python_files = test_*.py D-*.py`，pytest **不收 .mjs**；
//   `make test-frontend` 的循环又只跑 app/frontend/tests/*.test.mjs。
//   ⇒ 只放 .mjs 的话，这个文件在两条强制命令里都不会被执行 = 写了没人跑。
//   那个 .py 是个壳，用 node 跑本文件并把退出码透出来。断言全在这里，不在壳里。
//
// 运行：node tests/e1/test_health_badge_mounted.mjs

import { readFileSync, readdirSync, existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..', '..', 'app', 'frontend');
const INDEX_HTML = join(FRONT, 'index.html');
const THEME_CSS_PATH = join(FRONT, 'theme.css');
const CURSOR_CSS = join(FRONT, 'css', 'cursor.css');
const HEALTH_JS = join(FRONT, 'js', 'health.js');
const COMPONENTS = join(FRONT, 'components');

const HTML = readFileSync(INDEX_HTML, 'utf8');
const THEME_CSS = readFileSync(THEME_CSS_PATH, 'utf8');
const CSS = readFileSync(CURSOR_CSS, 'utf8');
const TOKEN_CSS = `${THEME_CSS}\n${CSS}`;
const HEALTH = readFileSync(HEALTH_JS, 'utf8');

// ── 迷你断言框架（与 app/frontend/tests/*.test.mjs 同一套） ──
const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });
class Fail extends Error {}
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
function eq(actual, expected, why) {
  ok(actual === expected,
    `${why}\n    期望: ${expected}\n    实际: ${actual}`);
}
function has(hay, needle, why) {
  const hit = needle instanceof RegExp
    ? needle.test(String(hay))
    : String(hay).includes(needle);
  ok(hit, `${why}\n    期望包含: ${needle}`);
}
function lacks(hay, needle, why) {
  const hit = needle instanceof RegExp
    ? needle.test(String(hay))
    : String(hay).includes(needle);
  ok(!hit, `${why}\n    不该包含: ${needle}`);
}
const countOf = (s, needle) => s.split(needle).length - 1;
const clip = (s, n = 200) => {
  const v = String(s == null ? '' : s).replace(/\n/g, '\\n');
  return v.length > n ? v.slice(0, n) + '…' : v;
};

/** 取某个标签的整个开标签（含属性），没找到返回 null。 */
function openTag(html, tagName, id) {
  const re = new RegExp(`<${tagName}\\b[^>]*\\bid="${id}"[^>]*>`, 'i');
  const m = html.match(re);
  return m ? { text: m[0], index: m.index, end: m.index + m[0].length } : null;
}
const attrsOf = (tag) => Object.fromEntries(
  [...tag.matchAll(/([a-zA-Z-]+)\s*=\s*"([^"]*)"/g)].map(m => [m[1], m[2]]));

/**
 * 只留下**真正会被执行的代码**，把注释全剥掉。
 *
 * 为什么必须剥：写这个测试时踩过一次 —— 断言
 * `has(HTML, "checkHealth('health-results')")` 被**注释里同一行字**满足了
 * （我给那段代码写的说明里就写了这个调用），于是「把真正的调用删掉」这个变异
 * 测出来是全绿 —— 断言测的是我的散文，不是代码。
 *
 * 剥三层：HTML 注释 → 只留 inline <script> 体 → 剥 C 风格块注释与整行双斜杠注释。
 * 只剥**整行**的双斜杠：行尾双斜杠可能是字符串里的内容（如 'http:' 后的两斜杠），
 * 不整行剥才不会误伤。
 */
function codeOnly(html = HTML) {
  const noHtmlComment = html.replace(/<!--[\s\S]*?-->/g, '');
  const bodies = [...noHtmlComment.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)]
    .map(m => m[1]).join('\n');
  return bodies
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .filter(line => !/^\s*\/\//.test(line))
    .join('\n');
}

// ══════════════════ A. 节点在不在 ══════════════════

test('A 挂载', 'id="health-badge" 在 index.html 里存在且唯一', () => {
  const n = countOf(HTML, 'id="health-badge"');
  eq(n, 1, `id="health-badge" 应当恰好出现 1 次（多了会重复渲染，少了徽章根本不存在）。`
    + `\n    命中 ${n} 次`);
});

test('A 挂载', 'id="health-results" 在 index.html 里存在且唯一', () => {
  const n = countOf(HTML, 'id="health-results"');
  eq(n, 1, `id="health-results" 应当恰好出现 1 次（checkHealth() 按 id 取它）。`
    + `\n    命中 ${n} 次`);
});

test('A 挂载', 'id="health-panel" 在 index.html 里存在且唯一', () => {
  const n = countOf(HTML, 'id="health-panel"');
  eq(n, 1, `id="health-panel" 应当恰好出现 1 次。\n    命中 ${n} 次`);
});

// ══════════════════ B. id 不与别人冲突 ══════════════════

test('B 冲突', '三个新 id 都不与 index.html 自身其它元素重复', () => {
  const allIds = [...HTML.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
  for (const id of ['health-badge', 'health-results', 'health-panel']) {
    const n = allIds.filter(x => x === id).length;
    eq(n, 1, `id="${id}" 必须在 index.html 里唯一。\n    实际出现 ${n} 次`);
  }
});

test('B 冲突', '三个新 id 不与任何已挂载的 components/*.html 撞车', () => {
  // 白名单是 index.html 自己声明的（window.RA_MOUNT_ONLY），照它读，
  // 不写死组件名 —— 别人调整挂载清单时这条断言自动跟着走。
  const wl = HTML.match(/RA_MOUNT_ONLY\s*=\s*\[([^\]]*)\]/);
  ok(wl, 'index.html 里应当还能读到 window.RA_MOUNT_ONLY 白名单声明');
  const mounted = [...wl[1].matchAll(/'([^']+)'|"([^"]+)"/g)]
    .map(m => m[1] || m[2]).filter(Boolean);
  ok(mounted.length > 0, 'RA_MOUNT_ONLY 解析出 0 个组件名，正则是不是坏了？');

  const mine = ['health-badge', 'health-results', 'health-panel'];
  for (const comp of mounted) {
    const p = join(COMPONENTS, `${comp}.html`);
    if (!existsSync(p)) { ok(false, `白名单里的 ${comp}.html 不存在`); }
    const txt = readFileSync(p, 'utf8');
    for (const id of [...txt.matchAll(/\bid="([^"]+)"/g)].map(m => m[1])) {
      ok(!mine.includes(id),
        `id="${id}" 与已挂载组件 components/${comp}.html 撞车了`
        + ` ⇒ 组件注入后 getElementById 只会拿到先出现的那个，徽章可能拿不到。`);
    }
  }
});

// ══════════════════ C. 结构：默认收起、点开才展开 ══════════════════
// 先读 health.js 再定的三条硬约束（不是猜的）：
//   1) checkHealth() 整块替换 container.innerHTML ⇒ health-results **不能**在
//      summary 里面，否则第一次拉明细就把徽章自己替换掉了。
//   2) health.js 里没有任何开合逻辑、也没有 open/hidden 的读写 ⇒ 「默认收起」
//      只能由 <details> 不带 open 属性来保证。
//   3) checkHealth() 在整个生产代码里没有调用方（只有测试在调）⇒ 必须有人在
//      点开时调它，否则容器挂上了也永远是空盒子。

test('C 收起', '徽章是 #health-panel 这个 <details> 的 <summary>', () => {
  const panel = openTag(HTML, 'details', 'health-panel');
  ok(panel, '找不到 <details id="health-panel">');
  const sum = openTag(HTML, 'summary', 'health-badge');
  ok(sum, '找不到 <summary id="health-badge">');
  ok(panel.index < sum.index,
    'summary 必须写在 details 内部（现在是它在 details 之外）');
  ok(sum.index >= panel.end,
    'summary 必须排在 details 开标签之后');
  const panelClose = HTML.indexOf('</details>', panel.end);
  ok(panelClose > 0, '找不到 </details>');
  ok(sum.index < panelClose,
    'summary 必须在 </details> 之前 —— 现在它被落在 details 外面了，'
    + '点它不会展开任何东西');
});

test('C 收起', '<details> 不带 open 属性 ⇒ 默认收起', () => {
  const panel = openTag(HTML, 'details', 'health-panel');
  ok(panel, '找不到 <details id="health-panel">');
  // ⚠️ 不能用 attrsOf() 查 open：它是**布尔属性**，没有 ="..."，
  //    而 attrsOf 只收 name="value" ⇒ open 对它隐形，断言恒过。
  //    所以先把属性值抹掉，再按裸 token 找。
  const bare = panel.text.replace(/="[^"]*"/g, '=""');
  ok(!/(^|\s)open(?=[\s=>]|$)/.test(bare),
    `details 上带了 open 属性 ⇒ 明细默认就是展开的。\n    开标签: ${clip(panel.text)}`);
  ok(/class="/.test(panel.text), 'details 应当带 class（.health-panel 是 relative 定位的锚点）');
});

test('C 收起', '#health-results 是 summary 的兄弟节点，不在 summary 内部', () => {
  const sum = openTag(HTML, 'summary', 'health-badge');
  const sumClose = HTML.indexOf('</summary>', sum.end);
  ok(sumClose > 0, '找不到 </summary>');
  const box = openTag(HTML, 'div', 'health-results');
  ok(box, '找不到 <div id="health-results">');
  ok(box.index > sumClose,
    '#health-results 落在了 </summary> 之后才是兄弟；'
    + '若在 summary 内部，checkHealth() 整块替换 innerHTML 会把徽章一起抹掉。');
});

test('C 收起', 'css 里 .health-results 的 display 只在 [open] 时给', () => {
  // 无条件写 display 会盖掉 UA 的 details:not([open]) > *:not(summary){display:none}
  // ⇒ 「默认收起」当场失效，明细会一直挂在状态栏上。
  const rule = CSS.match(/\.health-results\s*\{([^}]*)\}/);
  ok(rule, 'cursor.css 里找不到 .health-results 规则');
  ok(!/\bdisplay\s*:/.test(rule[1]),
    `.health-results 基线规则里出现了无条件的 display —— `
    + `这会盖掉 UA 的 details:not([open]) 隐藏规则，收起状态失效。\n`
    + `    规则体: ${clip(rule[1])}`);
  has(CSS, '.health-panel[open] > .health-results',
    '缺少 [open] 时才显示的规则（默认收起就靠它）');
});

test('C 收起', 'index.html 里有 toggle 监听去调 checkHealth', () => {
  // 只在**剥掉注释后的代码**里找：说明文字里写了同一个调用名，
  // 不剥的话「把真调用删掉」这个变异测出来会是全绿。
  const code = codeOnly();
  has(code, "addEventListener('toggle'",
    '没有监听 toggle —— checkHealth() 在生产代码里没有任何调用方，'
    + '容器挂上了也永远是空盒子');
  has(code, "checkHealth('health-results')",
    'toggle 回调里没有真的调 checkHealth(\'health-results\')'
    + '（注意：只写在注释里不算）');
});

// ══════════════════ D. 四态样式都在 ══════════════════

// health.js 实际会写出来的 class：badge 三态 + 拿不到判据时也是 error；
// 明细三态 + 「认不出来的状态」不带 class（statusIcons 记的是 '?'）。
const BADGE_STATES = [
  ['ok', '正常'],
  ['warn', '警告'],
  ['error', '失败'],
];

for (const [cls, label] of BADGE_STATES) {
  test('D 四态', `徽章有 ${label} 态（.health-badge.${cls}）`, () => {
    has(CSS, `.health-badge.${cls}`, `缺少 .health-badge.${cls} 规则（${label}态没有样式）`);
    // 基线用了 #health-badge（特异度 100），只写 class 的话状态色会被压掉
    has(CSS, `#health-badge.${cls}`,
      `缺少 #health-badge.${cls} —— 基线规则 '#health-badge' 的特异度是 100，`
      + `只靠 '.health-badge.${cls}'(20) 压不过它，${label}态会一直是灰的`);
  });
}

test('D 四态', '徽章有第 4 态：未知（.health-badge.unknown）', () => {
  has(CSS, '.health-badge.unknown', '缺少 .health-badge.unknown 规则');
  has(CSS, '#health-badge.unknown', '缺少 #health-badge.unknown');
});

test('D 四态', '四态用四种不同语义色，且未知态不是绿色', () => {
  const ruleFor = (cls) => {
    const m = CSS.match(new RegExp(`#health-badge\\.${cls},\\s*\\.health-badge\\.${cls}\\s*\\{([^}]*)\\}`));
    ok(m, `找不到 #health-badge.${cls} 的规则体`);
    return m[1];
  };
  const okBody = ruleFor('ok');
  const warnBody = ruleFor('warn');
  const errBody = ruleFor('error');
  const unknownBody = ruleFor('unknown');

  has(okBody, 'var(--success', '正常态应当用 --success');
  has(warnBody, 'var(--warning', '警告态应当用 --warning');
  has(errBody, 'var(--error', '失败态应当用 --error');
  lacks(unknownBody, 'var(--success',
    '未知态用了 --success —— 「不知道」会被读成「一切正常」，'
    + '这正是本项目反复踩的那类错（health.js 把「状态未知」也归到 error 就是为了避开它）');
  lacks(unknownBody, 'var(--error',
    '未知态不该借用失败态的红色，否则两态在界面上分不开');
  has(unknownBody, 'var(--fg-dim', '未知态应当落在中性灰（--fg-dim）上');
});

test('D 四态', '明细项有 ok/warn/error 三态 + 一态中性底', () => {
  for (const cls of ['ok', 'warn', 'error']) {
    has(CSS, `.health-item.${cls}`, `缺少 .health-item.${cls}`);
  }
  has(CSS, '.health-item {', '缺少 .health-item 基线（认不出来的状态要落在它上面）');
  const base = CSS.match(/\.health-item\s*\{([^}]*)\}/);
  ok(base, '找不到 .health-item 基线规则体');
  // 基线不许自带绿色：health.js 对认不出来的状态不挂 class
  lacks(base[1], 'var(--success', '.health-item 基线里用了 --success —— 未识别状态会显示成正常');
  has(CSS, '.health-item .icon', '缺少 .health-item .icon（明细的图标列没样式）');
});

test('D 四态', 'health.js 会写出来的 class 名，css 里一个都不缺', () => {
  // 两侧对不上就是「health.js 改了、css 没跟」——徽章又会退化成无样式
  for (const cls of ['ok', 'warn', 'error']) {
    has(HEALTH, `'${cls}'`, `health.js 里找不到状态类 '${cls}'（本测试的预期需要同步更新）`);
  }
  has(HEALTH, "'health-badge", 'health.js 里的徽章 class 前缀变了？');
  has(HEALTH, 'health-results', 'health.js 里的容器 id 变了？');
});

// ══════════════════ E. 颜色变量必须是项目已有的 ══════════════════

test('E 变量', 'theme.css / css/cursor.css 里真的定义了用到的语义变量', () => {
  for (const v of ['--success', '--warning', '--error', '--info']) {
    has(TOKEN_CSS, `${v}:`, `theme.css 与 cursor.css 中都没有定义 ${v}`);
  }
});

test('E 变量', '只用了项目已有的变量，没有凭空发明的变量名', () => {
  const known = new Set([...TOKEN_CSS.matchAll(/(--[a-z0-9-]+)\s*:/g)].map(m => m[1]));
  ok(known.has('--success') && known.has('--warning') && known.has('--error'),
    '本测试自身的前提不成立：语义变量没找到');
  // 取出健康徽章那一段里用到的所有 var(--x)
  const start = CSS.indexOf('.health-panel {');
  ok(start > 0, 'cursor.css 里找不到 .health-panel 段');
  const end = CSS.indexOf('/* ============== 实用类', start);
  ok(end > start, '找不到健康徽章那一段的结束位置');
  const section = CSS.slice(start, end);
  const used = [...section.matchAll(/var\((--[a-z0-9-]+)/g)].map(m => m[1]);
  ok(used.length > 0, '健康徽章这一段里一个 var() 都没有，样式是不是没写进去？');
  for (const v of used) {
    ok(known.has(v), `健康徽章这段用了未定义的变量 ${v} —— 会掉成继承色（=看起来像正常）`);
  }
});

test('E 变量', '--warning / --info 带了兜底值', () => {
  // :root[data-theme="system"] + prefers-color-scheme:light 那一段只定义了
  // --success/--error，没有 --warning/--info ⇒ 不带兜底时系统浅色主题下
  // 警告会掉成继承色，和正常态长得一样。
  const start = CSS.indexOf('.health-panel {');
  const end = CSS.indexOf('/* ============== 实用类', start);
  const section = CSS.slice(start, end);
  for (const v of ['--warning', '--info']) {
    const uses = [...section.matchAll(new RegExp(`var\\(${v}([^)]*)\\)`, 'g'))];
    ok(uses.length > 0, `这一段没用过 ${v}`);
    for (const u of uses) {
      ok(u[1].trim().startsWith(','),
        `var(${v}) 没带兜底值 —— 系统浅色主题下该变量未定义（cursor.css 的 `
        + `[data-theme="system"] 段只有 --success/--error）`);
    }
  }
});

// ══════════════════ F. 徽章内容不许写死 ══════════════════

test('F 真实', '初始 markup 不宣称任何环境状态（不是绿色、不是「正常」）', () => {
  const sum = openTag(HTML, 'summary', 'health-badge');
  ok(sum, '找不到 <summary id="health-badge">');
  const close = HTML.indexOf('</summary>', sum.end);
  const inner = HTML.slice(sum.end, close);
  const a = attrsOf(sum.text);
  const cls = (a['class'] || '').split(/\s+/);
  ok(cls.includes('health-badge'), `summary 的 class 应当含 health-badge，实际是 "${a['class']}"`);
  ok(!cls.includes('ok'),
    'summary 初始就带 .ok —— showHealthBadge() 还没跑就显示成「环境正常」了');
  ok(cls.includes('unknown'),
    'summary 初始应当落在 unknown 态（中性灰），现在没有这个 class');
  for (const word of ['正常', '✓', 'ok', 'OK']) {
    lacks(inner, word,
      `summary 初始文案里含「${word}」—— 后端还没返回就在宣称状态，`
      + `这与 chat.js:855 拿记忆条数当论文篇数是同一类错。\n    文案: ${clip(inner)}`);
  }
});

test('F 真实', '初始文案与 title 都不是后端给的（由 showHealthBadge 覆盖）', () => {
  // showHealthBadge() 每个分支都会写 badge.textContent 与 badge.title，
  // 所以静态 markup 里不该出现任何具体数字（几项失败/几项警告）
  const sum = openTag(HTML, 'summary', 'health-badge');
  const close = HTML.indexOf('</summary>', sum.end);
  const inner = HTML.slice(sum.end, close);
  lacks(inner, /项失败|项警告/, '初始文案里出现了具体项数');
  const a = attrsOf(sum.text);
  ok(!/api\/health/.test(a['title'] || ''),
    '初始 title 里不该出现 /api/health 的判据描述（那是 showHealthBadge 的活）');
});

// ── 跑 ──
let failed = 0;
let lastGroup = '';
for (const c of cases) {
  if (c.group !== lastGroup) { console.log(`\n=== ${c.group} ===`); lastGroup = c.group; }
  try {
    c.run();
    console.log(`  ✓ ${c.name}`);
  } catch (e) {
    failed++;
    console.log(`  ✗ ${c.name}`);
    console.log(`      ${e instanceof Fail ? e.message : e.stack}`);
  }
}
console.log(`\n${cases.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
