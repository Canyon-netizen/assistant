#!/usr/bin/env node
// app/frontend/tests/sync_search_status_delivery.test.mjs
//
// 被测对象：app/frontend/js/chat.js 的 `appendMessage` + `renderLocalSearchStatus`。
//
// ## 这个判据在钉什么
//
// 2026-10-03 之前，检索状态只有一条投递路：SSE 的 `local_search_status`
// 事件，而 `renderLocalSearchStatus` **硬绑流式宿主 `currentAiMsg`**。
// 同步路径（✏️「保存并重新生成」、历史会话回放）没有 `currentAiMsg` ——
// 那条路上的消息是从落盘数据重新渲染的。于是后端就算把状态存下来，
// 界面也**没有任何地方能显示它**。
//
// 这是本项目反复吃的同一个形状：载荷算对了，但消费端够不到。
// 所以判据必须打**真实的 appendMessage**，而不是只测
// `renderLocalSearchStatus` 能不能画出一个盒子 ——
// 后者绿了、前端仍然不读字段，整轮修复等于没做。
//
// ## 装置边界（别把它当集成测试）
//
// 桩 DOM 的 `appendChild` 把子节点收进 `children`，**不拼进 innerHTML**。
// ⇒ 找文本必须遍历整棵树。只看 innerHTML 会得出「没接上」的**错结论**
//   （我第一版探针就栽在这里，误以为修复没生效）。
//
// 运行：node app/frontend/tests/sync_search_status_delivery.test.mjs
//
// ⚠ 装置必须是 `node:test` + `node:assert/strict`（项目约定）。
//   我第一版自造了迷你框架：单跑 `node <file>` 是 8/8 绿的，
//   经 `make test-frontend` 却判红 —— 因为那个 target 是按
//   `node --test` 的 TAP 输出读退出状态的。
//   ⇒ **判据自己不合规时，症状是「我这儿绿、CI 红」**，
//     而不是「我这儿也红」。别把这种红当成产品缺陷去查。

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { getUtilExports } from './helpers/load-util.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const CHAT_JS = join(HERE, '..', 'js', 'chat.js');

const clip = (s, n = 240) => {
  const v = String(s == null ? '' : s).replace(/\s+/g, ' ');
  return v.length > n ? v.slice(0, n) + `…(共 ${v.length} 字符)` : v;
};
function has(hay, needle, why) {
  assert.ok(String(hay).includes(needle),
    `${why}\n    期望包含: ${needle}\n    实际: ${clip(hay)}`);
}
function lacks(hay, needle, why) {
  assert.ok(!String(hay).includes(needle),
    `${why}\n    不该包含: ${needle}\n    实际: ${clip(hay)}`);
}

// ── 装置：桩 DOM + new Function 跑真实 chat.js ──
function mkEl(tag) {
  const el = {
    tag, className: '', innerHTML: '', textContent: '', children: [],
    style: {}, dataset: {}, hidden: false, value: '',
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    appendChild(c) { el.children.push(c); return c; },
    removeChild() {}, addEventListener() {}, removeEventListener() {},
    setAttribute() {}, getAttribute: () => null, remove() {},
    closest: () => null, querySelector: () => null, querySelectorAll: () => [],
    focus() {}, scrollIntoView() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0, right: 0, bottom: 0 }),
  };
  return el;
}

/** 遍历整棵树取文本（桩的 appendChild 不拼 innerHTML，只能这么找）。 */
function allText(n) {
  let s = String(n.innerHTML || '') + String(n.textContent || '');
  for (const c of (n.children || [])) s += allText(c);
  return s;
}

function loadChat() {
  const src = readFileSync(CHAT_JS, 'utf8');
  const messages = mkEl('div');
  const fakeDocument = {
    readyState: 'complete',
    addEventListener() {},
    getElementById: (id) => (id === 'messages' ? messages : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => mkEl(tag),
    createTextNode: () => ({}),
    body: mkEl('body'),
    documentElement: mkEl('html'),
  };
  const w = { document: fakeDocument, addEventListener() {}, location: { hash: '', href: 'http://x/', search: '' } };
  const { escapeHtml, formatRelativeTime } = getUtilExports();
  const factory = new Function('window', 'document', 'fetch', 'console', 'localStorage', 'escapeHtml', 'formatRelativeTime',
    `${src}\n;return window.Chat;`);
  const Chat = factory(w, fakeDocument, undefined, console, undefined, escapeHtml, formatRelativeTime);
  if (!Chat) throw new Error('chat.js 没有挂出 window.Chat —— 判据装置失效');
  return { Chat, messages, allText };
}

/** 走真实的 appendMessage（回放路径），返回渲染出的整树文本。 */
function replayAssistant(Chat, messages, msg) {
  messages.children.length = 0;
  Chat.appendMessage(Object.assign(
    { role: 'assistant', content: '回答正文。', ts: new Date(), sources: [] }, msg));
  return messages.children.map(allText).join('\n');
}

// ════════════════════════════════════════════════
// 1. 落盘的检索状态必须真的被渲染（这是原缺陷的另一半）
// ════════════════════════════════════════════════
test('★ 落盘的 local_search 必须渲染出来（不是只存在数据里）', () => {
  const { Chat, messages, allText: _ } = loadChat();
  const out = replayAssistant(Chat, messages, {
    local_search: {
      state: 'no_index',
      reason: '库是空的（0 个 chunk）',
      hint: '重建索引：python3 scripts/papers/ingest_dpr.py',
    },
  });
  has(out, '库是空的（0 个 chunk）',
    '后端给的 reason 没有出现在界面上 ⇒ 状态存了但没人读，等于没修');
  has(out, '重建索引', 'hint 也没显示出来');
});

// ════════════════════════════════════════════════
// 2. 「库坏了」与「库里没有」必须渲染成不同的话
//    —— 这正是后端 rstat 存在的全部理由
// ════════════════════════════════════════════════
test('库故障与没命中必须渲染成不同的话', () => {
  const { Chat, messages } = loadChat();
  const broken = replayAssistant(Chat, messages, {
    local_search: { state: 'no_index', reason: '库是空的（0 个 chunk）' },
  });
  const empty = replayAssistant(Chat, messages, {
    local_search: { state: 'empty', reason: '本地论文库已检索，没有命中' },
  });
  assert.ok(broken !== empty,
    '两种状态渲染出了同一句话 ⇒ 用户无法区分「系统坏了」与「库里确实没有」，'
    + '而这两者的应对动作完全相反');
  has(broken, '本地论文库是空的', 'no_index 的标签');
  has(empty, '没有命中', 'empty 的标签');
});

// ════════════════════════════════════════════════
// 3. 后端说「不用投递」时前端不得自己加戏
// ════════════════════════════════════════════════
test('state=ok 时不许凭空渲染任何告警', () => {
  const { Chat, messages } = loadChat();
  const out = replayAssistant(Chat, messages, { local_search: { state: 'ok', count: 4 } });
  lacks(out, '检索未成功', '检索正常却渲染了「检索未成功」——「不知道」渲染成了「故障」');
  lacks(out, '本地论文库', '检索正常时不该出现任何论文库状态行');
});

test('没有 local_search 字段时什么都不许渲染', () => {
  const { Chat, messages } = loadChat();
  const out = replayAssistant(Chat, messages, {});
  lacks(out, '检索未成功', '老会话没有这个字段，却渲染出了故障提示');
  lacks(out, '本地论文库', '老会话没有这个字段，却渲染出了论文库状态行');
});

// ════════════════════════════════════════════════
// 4. ok 态里也必须说话的情况（diffuse / 作用域降级）
// ════════════════════════════════════════════════
test('state=ok 但 diffuse 时必须出提示', () => {
  const { Chat, messages } = loadChat();
  const out = replayAssistant(Chat, messages, {
    local_search: { state: 'ok', diffuse: true, exact_hits: 42138, reason: '该词过于常见' },
  });
  has(out, '没有筛选力', 'diffuse 的提示没渲染 —— 用户以为这 5 条来源是筛过的');
});

test('state=ok 但作用域降级时必须出提示', () => {
  const { Chat, messages } = loadChat();
  const out = replayAssistant(Chat, messages, {
    local_search: { state: 'ok', scoped_fallback: true, reason: '退回该论文的开篇' },
  });
  has(out, '退回该论文的开篇', '作用域降级的提示没渲染 —— 用户以为那 4 段回答了他的问题');
});

// ════════════════════════════════════════════════
// 5. host 必须可由调用方给（这是同步路径能显示的前提）
// ════════════════════════════════════════════════
test('★ 必须支持外部传入 host（同步路径没有 currentAiMsg）', () => {
  const { Chat } = loadChat();
  const host = mkEl('div');
  Chat.renderLocalSearchStatus(
    { state: 'no_db', reason: '库不存在' }, host);
  has(allText(host), '库不存在',
    '传了 host 却没渲染进去 ⇒ 同步路径仍然无法显示检索状态');
  assert.ok(host.children.length > 0,
    'host 下没有任何子节点 —— 状态被算出来又丢了');
});

test('没有 host 时静默返回，不许凭空造宿主', () => {
  const { Chat } = loadChat();
  // 不传 host：流式宿主此时是 null，应当安静返回
  let err = null;
  try { Chat.renderLocalSearchStatus({ state: 'no_db', reason: '库不存在' }); }
  catch (e) { err = e; }
  assert.ok(!err, `没有 host 时抛错了：${err && err.message}`);
});
