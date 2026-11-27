/**
 * app/frontend/tests/search_diffuse_notice.test.mjs
 *
 * 守卫：本地检索「过泛」（diffuse）时必须给用户一条显式提示。
 *
 * 背景（2026-10-02 源码复现）
 * -------------------------------------------
 * 后端 `app/backend/chat.py` 的 `retrieve_sources_detailed()` 在检索成功时认真判过
 * 这次检索有没有区分度：
 *
 *     n_diffuse = sum(1 for s in out if s["match"] == "diffuse")
 *     status = {"state": RETR_OK, "count": len(out), "query": query}
 *     if out and n_diffuse == len(out):
 *         status["diffuse"] = True
 *         status["exact_hits"] = out[0].get("exact_hits", 0)
 *         status["reason"] = ("本次查询的词在库里过于常见（精确命中 %d 块），结果没有筛选力" % ...)
 *
 * 这三个字段经 chat.py 的消息流发到前端，然后**被整条丢弃** —— 丢弃点就是
 * `app/frontend/js/chat.js` 的 `renderLocalSearchStatus()`：
 *
 *     if (st === 'ok' || st === 'skipped') return;     // ← 早退
 *
 * ⇒ 搜一个极常见的词，命中几乎全库，后端知道这次检索没有区分度，
 *   界面上却只显示 5 条来源 —— 用户以为这 5 条是筛过的。
 *
 * 用户已拍板的产品原则：**一律显式标注，绝不显示假数据。**
 * 「过泛」就是必须显式标注的那一类 —— 但它**不是失败**，检索是成功的，
 * 绝不能渲染成「没找到」或「检索出错」。
 *
 * ## 这个测试为什么抽真源码来跑
 *
 * 与 `indexed_docs_stat.test.mjs` 同一套范式：抄一份逻辑到测试里等于测抄件。
 * 这里把 chat.js 里 `renderLocalSearchStatus` 的**原文**抽出来，用 `new Function`
 * 注入桩依赖后在受控作用域里真跑。`currentAiMsg` / `document` 是桩，
 * 被测的那段渲染逻辑与 `escapeHtml` 一个字都是产品里的原文。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');

const CHAT_JS = readFileSync(join(FRONT, 'js/chat.js'), 'utf8');
const CHAT_PY = readFileSync(join(FRONT, '..', 'backend', 'chat.py'), 'utf8');

/** 从 `sig` 起到 `endMarker` 为止（chat.js 顶层缩进 2 空格） */
function sliceBetween(src, startMarker, endMarker) {
  const i = src.indexOf(startMarker);
  assert.ok(i > 0, `找不到起点标记：${startMarker}`);
  const j = src.indexOf(endMarker, i);
  assert.ok(j > i, `找不到终点标记：${endMarker}`);
  return src.slice(i, j);
}

// ⚠️ 坑（indexed_docs_stat.test.mjs 踩过，这里同样适用）：
//   结束标记 '\n  }\n' 命中的是函数**自己**的收尾大括号，sliceBetween 停在那里
//   等于把 '}' 排除在外 → new Function 报 "Unexpected token ')'"。必须补回收尾括号。
//
// ⚠ 2026-10-03 锚点放宽：原来写死 `renderLocalSearchStatus(payload) {`。
//   生产代码给这个函数加了第二个参数（`host`）—— 同步路径没有流式宿主
//   `currentAiMsg`，渲染必须能由调用方指定挂载点。
//   写死完整签名 ⇒ 加个可选参数就让这份判据**当场崩在装置上**
//   （报「找不到起点标记」，看起来像产品坏了，其实是锚点写死）。
//   ⇒ 锚点只到**函数名**为止，参数表让它自己变。
const STATUS_SRC =
  sliceBetween(CHAT_JS, '  function renderLocalSearchStatus(', '\n  }\n') + '\n  }';

// escapeHtml 也从产品源码里抽（它上面是空两行 + 收尾 '  }'，同样补回收尾括号）
const ESCAPE_HTML_SRC =
  sliceBetween(CHAT_JS, '  function escapeHtml(s) {', '\n  }\n') + '\n  }';

/**
 * 真跑 renderLocalSearchStatus 的产品源码。
 *
 * @param {object} payload  后端那条 local_search_status 消息
 * @param {object} [opts]
 * @param {*} [opts.host] 覆盖 currentAiMsg。不传 = 正常消息节点（带 appendChild 桩）；
 *                        显式传 null = 模拟「消息节点还没建好」那条早退分支。
 * @returns {{appended: object[], html: string, className: string}}
 *          appended = 实际挂到消息节点上的元素（未早退时长度 1，否则 0）
 */
const USE_STUB_HOST = Symbol('use-stub-host');

function runStatus(payload, { host = USE_STUB_HOST } = {}) {
  const appended = [];
  // 桩 DOM：只需要 createElement 出的节点能存 className / innerHTML
  const docStub = {
    createElement: () => ({ className: '', innerHTML: '' }),
  };
  const hostStub = host === USE_STUB_HOST
    ? { appendChild: (el) => appended.push(el) }
    : host;

  // ⚠️ 坑（indexed_docs_stat.test.mjs 踩过同类，这里是它的变体）：
  //   ① **不要把源码拼进模板字符串**。被测的 renderLocalSearchStatus 正文里有
  //      `box.innerHTML = \`…\`` 这样的反引号模板串，一旦拼进反引号模板，
  //      字符串会**提前结束**，后面全被当成无效代码。
  //      症状极隐蔽：`new Function` 不报错，返回的 `fn` 是个**残缺函数**，
  //      测试全跑但一条都渲染不出来（第一版就这么栽了：11 条里 6 条红，
  //      全部是「appended.length === 0」）。
  //      正确写法：字符串拼接（'return (' + SRC + ');'），源码只当普通数据传。
  //   ② `new Function` 的函数体是**声明**不是返回值。要写成
  //      `return (…);` 把函数取回来，否则函数声明被当语句丢掉，拿到 undefined。
  const escapeHtml = new Function('return (' + ESCAPE_HTML_SRC + ');')();
  // ④ 坑（第一版栽在这里，症状最阴）：`new Function(...)` 返回的是**工厂**。
  //    形参列表里**只放外部依赖**（currentAiMsg / document / escapeHtml），
  //    被测函数的 `payload` 是它自己的形参，**不能**当第 4 个参数传给工厂 ——
  //    传了等于把 payload 顶掉，工厂返回的函数没人调用，
  //    `appended` 恒为 0，而且**一行都不报错**。
  //    正确写法：先 `return (…)` 把被测函数取出来，再拿它调 payload。
  const render = new Function(
    'currentAiMsg', 'document', 'escapeHtml',
    'return (' + STATUS_SRC + ');',
  )(hostStub, docStub, escapeHtml);

  render(payload);

  return {
    appended,
    html: appended.length ? appended[0].innerHTML : '',
    className: appended.length ? appended[0].className : '',
  };
}

// ── 1. 过泛必须显示 ─────────────────────────────────────────────

test('diffuse 为真时，即使 state 是 ok 也要渲染出提示行（不早退）', () => {
  // 后端真实形态：reason 里带精确命中块数
  const r = runStatus({
    state: 'ok',
    diffuse: true,
    exact_hits: 826,
    reason: '本次查询的词在库里过于常见（精确命中 826 块），结果没有筛选力',
  });
  assert.strictEqual(r.appended.length, 1, 'diffuse 为真时必须渲染提示行');
  assert.match(r.html, /没有筛选力/, '要告诉用户这次结果不具区分度');
});

test('提示行要带后端给的 reason（含精确命中数），不在前端编数字', () => {
  const r = runStatus({
    state: 'ok',
    diffuse: true,
    exact_hits: 826,
    reason: '本次查询的词在库里过于常见（精确命中 826 块），结果没有筛选力',
  });
  assert.match(r.html, /精确命中 826 块/, 'reason 原文必须透传给用户');
  assert.match(r.html, /换更具体的关键词/, '还要告诉用户能怎么办');
});

test('后端没给 reason 时用兜底文案，兜底里不含任何数字', () => {
  // 不许编造：没有精确命中数就压根不提数字
  const r = runStatus({ state: 'ok', diffuse: true });
  assert.strictEqual(r.appended.length, 1, 'diffuse 为真即使没有 reason 也要提示');
  assert.match(r.html, /没有筛选力/, '兜底文案同样要说清性质');
  assert.doesNotMatch(r.html, /\d/, '后端没给数字时，前端不能自己造一个');
});

// ── 2. 绝不渲染成「失败 / 没找到」 ──────────────────────────────

test('过泛不带 local-status-broken 告警色（不能看起来像检索失败）', () => {
  const r = runStatus({ state: 'ok', diffuse: true, reason: '结果没有筛选力' });
  assert.strictEqual(r.className, 'web-search-skip',
    'local-status-broken 是给「库坏了」的；过泛是成功但没区分度，不能混成告警色');
  assert.doesNotMatch(r.html, /检索出错|没有命中|库不存在|库是空的/,
    '过泛不是失败，不能出现任何失败措辞');
});

// ── 3. diffuse 为假 / skipped：行为必须完全不变 ─────────────────

test('diffuse 为假时零渲染（不给正常检索加噪音）', () => {
  for (const payload of [
    { state: 'ok' },
    { state: 'ok', diffuse: false, exact_hits: 3, reason: '' },
    { state: 'ok', diffuse: null },
  ]) {
    const r = runStatus(payload);
    assert.strictEqual(r.appended.length, 0,
      `diffuse=${String(payload.diffuse)} 时不应有任何提示行`);
  }
});

test('skipped 仍然早退（跳过检索 ≠ 过泛，两者语义不同）', () => {
  const r = runStatus({ state: 'skipped', reason: '已关闭联网' });
  assert.strictEqual(r.appended.length, 0, 'skipped 不该渲染 local_search_status 行');
});

test('skipped 即使带着 diffuse 字段也不渲染（后端不该这么发，但不能因此早退被绕过）', () => {
  const r = runStatus({ state: 'skipped', diffuse: true, reason: '结果没有筛选力' });
  assert.strictEqual(r.appended.length, 0, 'state 判定优先于 diffuse 字段');
});

// ── 4. 故障分支不能被这次改动碰坏 ───────────────────────────────

test('真正的故障仍照旧渲染，并带 local-status-broken', () => {
  for (const [st, label] of [
    ['no_db', '本地论文库不存在'],
    ['no_index', '本地论文库是空的'],
    ['error', '本地论文库检索出错'],
    ['empty', '本地论文库已检索，没有命中'],
  ]) {
    const r = runStatus({ state: st });
    assert.strictEqual(r.appended.length, 1, `state=${st} 应渲染提示行`);
    assert.match(r.html, new RegExp(label), `state=${st} 的文案不应被改动`);
    const wantBroken = st !== 'empty';
    assert.strictEqual(
      r.className.includes('local-status-broken'), wantBroken,
      `state=${st} 的告警色归属不对`,
    );
  }
});

test('故障分支的 reason / hint 透传未被破坏', () => {
  const r = runStatus({ state: 'error', reason: '数据库文件损坏', hint: '检查索引目录权限' });
  assert.match(r.html, /数据库文件损坏/);
  assert.match(r.html, /检查索引目录权限/);
});

test('无 host 或无 payload 时静默返回（不抛异常）', () => {
  // currentAiMsg 为 null（消息节点还没建好）—— diffuse 分支也必须守得住这条早退，
  // 否则会对着 null 调 appendChild
  const nullHost = runStatus({ state: 'ok', diffuse: true, reason: 'r' }, { host: null });
  assert.strictEqual(nullHost.appended.length, 0, 'host 为 null 时不该渲染');
  assert.doesNotThrow(() => runStatus(null, { host: null }));
  assert.doesNotThrow(() => runStatus(undefined, { host: null }));
});

// ── 5. 后端契约没漂移 ───────────────────────────────────────────

test('后端仍在 state=ok 时下发 diffuse / exact_hits / reason', () => {
  // 前端接的是这三个字段；后端哪天删了，这里先红，提醒同步改前端
  assert.match(CHAT_PY, /status\["diffuse"\]\s*=\s*True/,
    '后端不再下发 diffuse，前端这段提示会永远不触发');
  assert.match(CHAT_PY, /status\["exact_hits"\]/,
    '后端不再下发 exact_hits');
  assert.match(CHAT_PY, /status\["reason"\]/,
    '后端不再下发 diffuse 的 reason 文案');
});
