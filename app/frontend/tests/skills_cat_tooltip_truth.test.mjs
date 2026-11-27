#!/usr/bin/env node
// app/frontend/tests/skills_cat_tooltip_truth.test.mjs
//
// 被测对象:app/frontend/js/papers.js `renderSkillCatsHtml()` 的 title 属性
//
// 缺陷（2026-10-03，子 agent 报、本轮实测确认）
//   分类切换条上 research 那个 ★ 按钮，tooltip 写死成
//     「科研主战场：注册表里 54/115 个 skill 属这一档」
//   而**本机注册表今天已经不是那个数**（实测 init_router_registry()）：
//     research 55 / data 13 / media 10 / finance 10 / math 9 / code 7 /
//     office 6 / network 6  →  合计 116，research 占 55
//   ⇒ **分子分母两个数都过期了**，而且它是对用户可见的字。
//
//   同一份 54/115 在 papers.js 注释里还各抄了一份（文件头 / 端点契约 /
//   MAX_SUGGESTIONS 旁）。那些是**注释**，过期不影响用户，本文件不去管；
//   本文件只守 title —— 唯一用户看得见的那一份。
//
// 本文件守三条
//   ① tooltip 的「X/Y」必须等于**传进去的** s.count 与 total
//   ② tooltip 里出现的**每一个数字**都必须来自入参（通用化抓硬编码）
//   ③ total 缺失时不得渲染 NaN / undefined
//
// 运行: node app/frontend/tests/skills_cat_tooltip_truth.test.mjs
// 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_SRC = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

class Fail extends Error {}
const cases = [];
const test = (group, name, run) => cases.push({ group, name, run });
function ok(cond, msg) { if (!cond) throw new Fail(msg); }
function has(out, needle, why) {
  if (String(out).indexOf(needle) === -1) throw new Fail(why + `（缺 ${JSON.stringify(needle)}）`);
}
function lacks(out, needle, why) {
  if (String(out).indexOf(needle) !== -1) throw new Fail(why + `（多出 ${JSON.stringify(needle)}）`);
}

// 从渲染结果里把 research 按钮的 title 抠出来。
// 用正则而不是「整串包含」，是因为它能顺带证明 title 落在**那个按钮**上。
function researchTitle(html) {
  const re = /<button[^>]*data-value="research"[^>]*title="([^"]*)"/;
  const m = re.exec(String(html));
  ok(m, '渲染结果里找不到 research 按钮的 title 属性：\n' + String(html).slice(0, 400));
  return m[1];
}

let P;
try {
  P = loadPapersExports();
} catch (e) {
  console.log('加载 papers.js 失败（判据装置失效）：' + e.message);
  process.exit(2);
}

// ============================================================
// ① 分子分母必须来自入参
// ============================================================

test('① tooltip', '「X/Y」等于传进去的 count 与 total', () => {
  const stats = P.skillCategoryStats([{ name: 'a', category: 'research' }]);
  const html = P.renderSkillCatsHtml(stats, '', 9);
  has(researchTitle(html), '1/9', 'research 1 个 / 共 9 个应渲染成 1/9');
});

test('① tooltip', '实测的 55/116 分布能原样渲染出来', () => {
  // 2026-10-03 本机注册表实测分布。**刻意不写死进实现** ——
  // 实现里不该有这些数，它们只是这次调用的入参。
  const list = [];
  const dist = { research: 55, data: 13, media: 10, finance: 10,
                 math: 9, code: 7, office: 6, network: 6 };
  for (const [cat, n] of Object.entries(dist)) {
    for (let i = 0; i < n; i++) list.push({ name: `${cat}_${i}`, category: cat });
  }
  ok(list.length === 116, '夹具自证：116 个，实得 ' + list.length);
  const html = P.renderSkillCatsHtml(P.skillCategoryStats(list), '', list.length);
  has(researchTitle(html), '55/116', '实测分布应渲染成 55/116');
});

// ============================================================
// ② 通用化：tooltip 里不得出现「没传进去过的数字」
//    这条才是真正能抓住硬编码的 —— 换成任何一组数都成立，
//    不依赖「我知道今天是 116」。
// ============================================================

test('② 通用化', 'tooltip 里每个数字都必须来自入参', () => {
  // 3 个 research + 4 个别的 = 共 7 个
  const list = [
    { name: 'r0', category: 'research' }, { name: 'r1', category: 'research' },
    { name: 'r2', category: 'research' },
    { name: 'd0', category: 'data' }, { name: 'd1', category: 'data' },
    { name: 'd2', category: 'data' }, { name: 'd3', category: 'data' },
  ];
  const html = P.renderSkillCatsHtml(P.skillCategoryStats(list), '', 7);
  const title = researchTitle(html);
  const nums = (title.match(/\d+/g) || []);
  ok(nums.length === 2, `tooltip 里应恰有 2 个数字，实得 ${nums.length} 个：${title}`);
  has(title, '3/7', 'research 3 个 / 共 7 个应渲染成 3/7');
  for (const stale of ['54', '115', '116', '55']) {
    lacks(title, stale, `tooltip 混进了没传进去的数 ${stale}`);
  }
});

test('② 通用化', '换一组数据后 tooltip 跟着变，旧值不得残留', () => {
  const mk = (n) => Array.from({ length: n }, (_, i) => ({ name: 'r' + i, category: 'research' }));
  const a = researchTitle(P.renderSkillCatsHtml(P.skillCategoryStats(mk(3)), '', 3));
  const b = researchTitle(P.renderSkillCatsHtml(P.skillCategoryStats(mk(11)), '', 40));
  ok(a !== b, '两组不同数据渲染出了同一句 tooltip');
  has(a, '3/3', '第一组应是 3/3');
  has(b, '11/40', '第二组应是 11/40');
  lacks(b, '3/3', '第二组残留了第一组的数');
});

test('② 通用化', '可执行语句里不得再写死那一对数', () => {
  // ⚠ 只扫**可执行语句**。papers.js 的注释里保留「54/115」是**故意的** ——
  //   那是本缺陷的现场记录，删掉它下一个会话就不知道这段为什么要现算。
  //   把注释也算进来会让这条判据逼人抹掉现场，那比过期注释更糟。
  //
  // ⚠ 下面三步剥离各自挑掉不同形态的注释，写成一链是为了**顺序**：先切大块，再逐行。
  //   「哪一步在挑东西」是**实测**出来的（把每步单独打坏看 rc），不是推断的：
  //     ① 块注释 /* … */  挑掉 4 处（76 / 428 / 430 / 1078，都在块里）
  //     ② JSDoc 续行 ` * ` 这 4 处**也是** ` * ` 开头 ⇒ ① 坏掉时 ② 会顶上（实测 rc=0）
  //     ③ 行注释 // …     挑掉剩下 1 处（993）；它是**唯一**挑得到东西的一步
  //   ⇒ ①② **互相重叠**，单独打坏任何一条都必然 rc=0（变异无效，不是守卫失效）。
  //     所以变异台只给 ③ 配「打坏剥离」的那条，外加一条**同时打坏 ①②**的 ——
  //     给「块注释/JSDoc 这条路确实被覆盖着」留证据，而不是靠 0/0 自我安慰。
  const code = PAPERS_SRC
    .replace(/\/\*[\s\S]*?\*\//g, '')      // ① 块注释（与 ② 重叠）
    .split('\n')
    .map((ln) => ln.replace(/^\s*\*.*$/, ''))   // ② JSDoc 续行（与 ① 重叠）
    .map((ln) => ln.replace(/\/\/.*$/, ''))     // ③ 行注释（唯一挑得到东西的一步）
    .join('\n');
  lacks(code, '54/115', '可执行语句里还有写死的「54/115」');
  lacks(code, '115 个 skill', '可执行语句里还有写死的注册表规模');
});

// ============================================================
// ③ total 缺失 / 非 primary
// ============================================================

test('③ 缺 total', 'total 为 null 不得渲染 NaN 或 undefined', () => {
  const stats = P.skillCategoryStats([{ name: 'a', category: 'research' }]);
  for (const bad of [null, undefined]) {
    const title = researchTitle(P.renderSkillCatsHtml(stats, '', bad));
    lacks(title, 'NaN', 'total=' + String(bad) + ' 渲染出 NaN：' + title);
    lacks(title, 'undefined', 'total=' + String(bad) + ' 渲染出 undefined：' + title);
    has(title, '/0', 'total 缺失应按 0 渲染，不是 NaN：' + title);
  }
});

test('③ 非 primary', '非 research 分类的 title 仍是空', () => {
  const stats = P.skillCategoryStats([{ name: 'a', category: 'finance' }]);
  const html = P.renderSkillCatsHtml(stats, '', 1);
  const re = /<button[^>]*data-value="finance"[^>]*title="([^"]*)"/;
  ok(re.test(html), '找不到 finance 按钮');
  ok(re.exec(html)[1] === '', '非 primary 分类不该有 tooltip');
});

// ============================================================
// runner
// ============================================================
let passed = 0, failed = 0;
let lastGroup = '';
let queue = Promise.resolve();
for (const c of cases) {
  queue = queue.then(async () => {
    if (c.group !== lastGroup) { console.log(`\n── ${c.group} ──`); lastGroup = c.group; }
    try {
      await c.run();
      passed++;
      console.log(`  ✓ ${c.name}`);
    } catch (e) {
      failed++;
      console.log(`  ✗ ${c.name}`);
      console.log(`      ${String(e.message).split('\n').join('\n      ')}`);
      if (!(e instanceof Fail)) console.log(e.stack);
    }
  });
}
queue.then(() => {
  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
});
