#!/usr/bin/env node
/**
 * app/frontend/tests/skill_stat_not_a_fake.test.mjs
 *
 * 被测对象：空态统计卡的第四张卡（`stat-skill`）—— 它标的数是不是真的。
 *
 * ## 缺陷（2026-10-04 实测）
 *
 * 聊天入口的空态有四张统计卡，三张是**真统计**出来的
 * （今日对话 / 本周对话 / 已索引文档 = 真实论文篇数 837），
 * 第四张写的是：
 *
 *     ⚡  15   常用 skill
 *
 * 两处都不成立：
 *
 * ① **「常用」暗示频次统计**，而 `KNOWN_SKILLS`（`chat.js:2566`）是
 *    **人工硬编码挑选**的建议 chip 列表。代码注释自己承认过
 *    「没有 telemetry 频次统计，目前只是 skill 总数」——
 *    而那个注释还写着「12 个」，而列表实际是 15 个（注释本身也过期）。
 *
 * ② **数字差 7.7 倍**。同一台机器上实测（`/api/skills/list` 走
 *    `TestClient` 打真实路由，`app/backend/chat.py::_skill_registry()`
 *    走真注册表）：
 *
 *        reg.list_skills() / /api/skills/list 的 count  →  **116**
 *        build_skill_catalog_prompt() 推荐的科研子集      →  24
 *        KNOWN_SKILLS.length（界面上显示的）              →  15
 *
 *    ⇒ 用户看到「15 常用 skill」与「837 已索引文档」并排，会以为
 *      **只能调那 15 个**，而实际有 116 个能用 `/名字` 调。
 *
 * ## 修法
 *
 * 数字改读 `/api/skills/list` 的 `count`（注册表全量），
 * 标签从「常用 skill」改成「**可调用 skill**」。
 *
 * ⚠ 为什么是「可调用」而不是「已注册」：用户能读懂「可调用」；
 *   而「已注册」虽精确，却暗示「注册了就一定能跑通」——
 *   `mysql_query` 没配 MySQL 照样跑不了，**那是一个数字不该暗示的事**。
 *
 * ## 这条判据真正要守的两件事
 *
 *  ① 标签**两份副本**不许分家：`index.html:526`（静态）
 *     与 `chat.js:2789`（运行时生成的空态）—— 两段 HTML 各写一遍，
 *     改一处不改另一处，界面就会在「首次打开」与「清空会话后」表现不同。
 *  ② 读不到时显示 `—`，**不显示 0**（「读不到」不能渲染成「没有」）。
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const CHAT = readFileSync(join(FRONT, 'js', 'chat.js'), 'utf8');
const INDEX = readFileSync(join(FRONT, 'index.html'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start > 0, `找不到 ${sig}`);
  let i = src.indexOf('{', start), depth = 0, end = i;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  return src.slice(start, end);
}

/**
 * 剥掉**整行**注释（行首空白 + 两个斜杠），只留代码行。
 *
 * ⚠ 第一版判据直接 `src.includes('常用 skill')` 与
 *   一个匹配 `_setStat('stat-skill', String(KNOWN_SKILLS.length))` 的正则，
 *   两条都当场判红 —— 而**代码里根本没有这两处**。
 *
 *   原因就是我这个项目记过的那条：**「邻近匹配不等于连线」**。
 *   我在新写的注释里如实记录了「配着 index.html 里的标签「常用 skill」」
 *   与那行旧写法 —— 而判据把**注释里描述的那个坏写法**
 *   当成了「代码里还留着它」。
 *   ⇒ 判红的方向是**虚假的信心**：会让人去「修」一段根本不存在的代码。
 *
 * ⚠ 只删**整行**注释，不删行尾注释：
 *   · 整行注释就是本例的干扰源（单独一行里写着那句旧写法）
 *   · 行尾注释里常跟着真实参数（如 // 15），删掉会让「数字写死了」
 *     这类特征查不出来
 *   · 而那两个斜杠也可能出现在 URL 字符串里，按斜杠无脑截断会把
 *     后面的代码吃掉
 *
 * ⚠⚠ 写这段注释时我**连踩两次**同一个坑：在 JSDoc 里写出正则字面量，
 *   而「星号 + 斜杠」这个序列会**提前闭合块注释** ⇒
 *   `SyntaxError: Invalid regular expression: missing /`，
 *   报错还指向**注释行**、看起来像测试文件本身坏了。
 *   ⇒ 改用 `new RegExp` 的字符串形式，斜杠就不出现在注释里了。
 */
const FULL_LINE_COMMENT = new RegExp('^\\s*//');

function stripFullLineComments(src) {
  return src.split('\n').filter(l => !FULL_LINE_COMMENT.test(l)).join('\n');
}

const CHAT_CODE = stripFullLineComments(CHAT);
const INDEX_CODE = stripFullLineComments(INDEX);

// ═════════════ ① 标签：两份副本必须一致，且不再说「常用」 ═════════════

test('★ 两处空态标签都不许说「常用」', () => {
  for (const [name, code] of [['index.html', INDEX_CODE], ['chat.js', CHAT_CODE]]) {
    assert.ok(!code.includes('常用 skill'),
      `${name} 的**代码**里还有「常用 skill」标签 —— 那是暗示频次统计，而这���是人工挑选的`);
  }
});

test('★ 两处空态标签必须都叫「可调用 skill」', () => {
  // ⚠ 两份副本：index.html 的静态空态 + chat.js 运行时生成的那份。
  //   只改一处 ⇒ 「首次打开」与「清空会话后」界面不一致。
  assert.equal((INDEX_CODE.match(/stat-label">可调用 skill</g) || []).length, 1,
    'index.html 里的空态标签不是「可调用 skill」');
  assert.equal((CHAT_CODE.match(/stat-label">可调用 skill</g) || []).length, 1,
    'chat.js 生成的空态标签不是「可调用 skill」');
});

test('★ 统计卡不再用 KNOWN_SKILLS.length 当总数', () => {
  // KNOWN_SKILLS 本身**保留**（它仍是建议 chip 的数据源），
  // 但统计卡不许再用它的长度当「可调用 skill」的数。
  assert.ok(!/_setStat\(\s*'stat-skill'\s*,\s*String\(KNOWN_SKILLS\.length\)\s*\)/.test(CHAT_CODE),
    "stat-skill 又变回 KNOWN_SKILLS.length 了 —— 那是人工挑选的建议列表，"
    + '不是注册表数量');
});


// ═════════════ ② 数字来自注册表，不是常量 ═════════════

const STATS_FN = cutFn(CHAT, 'async function loadEmptyStats');

/** 真跑 loadEmptyStats，喂假的 fetch；返回 stat-skill 最后被设成什么。 */
async function runStats(responses) {
  const calls = [];
  const fetchStub = async (url) => {
    calls.push(url);
    const r = responses[Object.keys(responses).find(k => url.includes(k))];
    if (r === undefined) throw new Error('装置失配：没给 ' + url);
    if (r.throwOnFetch) throw new Error('network down');
    return { ok: r.ok !== false, status: r.status || 200, json: async () => r.body };
  };
  const els = {};
  const elStub = id => (els[id] = els[id] || { textContent: '' });
  const setStat = (id, val) => { els[id] = els[id] || { textContent: '' }; els[id].textContent = val; };
  const quietConsole = { warn() {}, log() {}, error() {} };
  const DateStub = Date;
  // 注入自由变量：loadEmptyStats 引用了模块级 el / _setStat / _fmtCount /
  // fetch / console / Date。不注入就是 ReferenceError，表现为「所有用例一起红」。
  const fn = new Function('fetch', 'el', '_setStat', '_fmtCount', 'console', 'Date',
    'return ' + STATS_FN)(fetchStub, elStub, setStat, cutFn(CHAT, 'function _fmtCount').includes('return')
      ? new Function('return ' + cutFn(CHAT, 'function _fmtCount'))() : null, quietConsole, DateStub);
  await fn();
  return { value: els['stat-skill'] && els['stat-skill'].textContent, calls };
}

const OK_STATS = {
  '/api/chat/sessions': { body: { sessions: [] } },
  '/api/papers/stats': { body: { status: 'ok', papers: 837, degraded: false, db_exists: true } },
  '/api/skills/list': { body: { count: 116, skills: Array.from({ length: 116 }, (_, i) => ({ name: 's' + i })) } },
};

test('★ 数字必须来自 /api/skills/list 而不是常量', async () => {
  const { value, calls } = await runStats(OK_STATS);
  assert.ok(calls.some(u => u.includes('/api/skills/list')),
    `没请求 /api/skills/list —— 这个数还是本地常量：${JSON.stringify(calls)}`);
  assert.equal(value, '116', `stat-skill=${value}，注册表是 116`);
});

test('★ 注册表给 200 个就显示 200（不是写死的 15）', async () => {
  const r = await runStats({
    ...OK_STATS,
    '/api/skills/list': { body: { count: 200, skills: Array.from({ length: 200 }, () => ({ name: 'x' })) } },
  });
  assert.equal(r.value, '200', `stat-skill=${r.value} —— 数字没有跟着注册表走`);
});

// ═════════════ ③ 读不到时显示「—」，不显示 0 ═════════════

test('★ 端点挂了要显示 — 而不是 0 或 15', async () => {
  const r = await runStats({
    ...OK_STATS,
    '/api/skills/list': { status: 500, ok: false },
  });
  assert.equal(r.value, '—',
    `端点 500 时 stat-skill=${r.value} —— 「读不到」不能渲染成「没有」`);
});

test('★ count 字段缺失要显示 —', async () => {
  const r = await runStats({ ...OK_STATS, '/api/skills/list': { body: { skills: [] } } });
  assert.equal(r.value, '—', `count 缺失时 stat-skill=${r.value}`);
});

test('★ count 与实际条数不一致要显示 — （不显示一个对不上的数）', async () => {
  const r = await runStats({
    ...OK_STATS,
    '/api/skills/list': { body: { count: 116, skills: [{ name: 'a' }] } },
  });
  assert.equal(r.value, '—',
    `count=116 但只有 1 条 —— 后端在骗我们，而界面上那个数没人能核对`);
});

test('★ 其它三张卡挂了不影响第四张', async () => {
  // 三张真统计与第四张各自独立 —— 不能因为 papers 挂了就把 skill 也吞掉。
  const r = await runStats({
    ...OK_STATS,
    '/api/papers/stats': { status: 500, ok: false },
  });
  assert.equal(r.value, '116',
    `论文库读不出来就把 skill 数也吞了：${r.value}`);
});
