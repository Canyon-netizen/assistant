/**
 * app/frontend/tests/proactive_papers_truth.test.mjs
 *
 * 守卫：「论文订阅」面板不许把五种不同的情况显示成同一句话，
 *       也不许显示一个用户从没订阅过的假订阅。
 *
 * 背景（2026-10-06 实测）
 * ----------------------
 * 用户问「我让你每天自动扫论文分析你做了吗」⇒ 答案**是没做**，
 * 而且界面上有个更糟的东西：
 *
 *   - `loadPapers` 的空态**硬编码**了
 *       `订阅: default(retrieval / rag / Lewis)`
 *       `📭 暂无匹配的新论文(订阅仍生效中)`
 *     那三个关键词是从后端写死的假订阅原样搬过来的
 *     （`proactive_api.py` 的 `pa.subscribe("default", ...)`），
 *     用户从来没有订阅过任何东西。
 *
 *   - 只有**一种**空态文案，却盖着五种完全不同的情况：
 *       从没扫过 / 没订阅 / 扫了但今天没新论文 / 扫失败了 / 分析降级
 *     「今天没新论文」和「压根没扫」在界面上长得一模一样。
 *
 *   - 顺带一个**真崩溃**：`subscriptions[].keywords` 从数组变成了
 *     空格分隔的**字符串**（arxiv_daily 里就是串），旧代码
 *     `(s.keywords || []).join(' / ')` 对字符串调 `.join` ⇒ TypeError
 *     ⇒ 整个面板落到 catch，渲染成「论文订阅加载失败」。
 *     即：真扫到论文那天，面板反而是坏的。
 *
 * 本文件钉的性质：
 *   ① 五种状态给出**五种不同**的文案（含后端给的真实 reason）
 *   ② `keywords` 是字符串时不崩，且原样显示
 *   ③ 列表非空时显示**真**订阅，不显示写死的假订阅
 *   ④ 分析降级在列表非空时也必须显式说出来
 *
 * 运行: node app/frontend/tests/proactive_papers_truth.test.mjs
 * 退出码:0 = 全过;1 = 有用例失败;2 = 加载不了被测文件。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { getUtilExports } from './helpers/load-util.mjs';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');

let PROACTIVE_JS;
try {
  PROACTIVE_JS = readFileSync(join(FRONT, 'js/proactive-client.js'), 'utf8');
} catch (e) {
  console.error('加载不了被测文件:', e.message);
  process.exit(2);
}

// ── 桩：只提供被测代码真正用到的 API ──────────────────────────

function jsonResp(body, { status = 200, ok } = {}) {
  const text = JSON.stringify(body);
  return {
    ok: ok !== undefined ? ok : (status >= 200 && status < 300),
    status, statusText: '',
    json: async () => JSON.parse(text),
    text: async () => text,
  };
}

function makeFetch(routes) {
  const calls = [];
  const f = async (url, opts) => {
    const key = String(url).split('?')[0];
    calls.push({ url: key, opts });
    const r = routes[key];
    if (r === undefined) throw new Error(`测试没给 ${key} 造响应`);
    return typeof r === 'function' ? r(opts) : r;
  };
  f.calls = calls;
  return f;
}

function mkEl() {
  return { innerHTML: '', textContent: '', className: '', title: '', querySelectorAll: () => [] };
}

function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function loadProactive(routes) {
  const listEl = mkEl();
  const itemsEl = mkEl();
  const els = { 'proactive-list': listEl, 'proactive-items': itemsEl };
  const document = {
    getElementById: (id) => els[id] || null,
    addEventListener() {},
  };
  const toasts = [];
  const fetch = makeFetch(routes);
  const { escapeHtml: utilEscapeHtml, notifyToast } = getUtilExports();
  const win = {
    console, document, fetch,
    Chat: { toast: (msg, kind) => toasts.push({ msg: String(msg), kind }) },
    alert: (m) => toasts.push({ msg: String(m), kind: 'alert' }),
  };
  new Function('window', 'escapeHtml', readFileSync(join(FRONT, 'js/paper-card.js'), 'utf8'))(win, utilEscapeHtml);
  new Function('window', 'document', 'fetch', 'alert', 'Chat', 'escapeHtml', 'notifyToast', PROACTIVE_JS)
    (win, document, fetch, win.alert, win.Chat, utilEscapeHtml, (msg, opts) => {
      if (opts?.prefer === 'chat' && win.Chat?.toast) return win.Chat.toast(msg, opts.type);
      return notifyToast(msg, opts);
    });
  return { api: win.ProactiveClient, toasts, els, fetch };
}

const settle = () => new Promise((r) => setImmediate(r));

/** 走真实公开入口切到论文页；返回渲染后的 HTML */
async function renderPapers(payload) {
  const { api, els } = loadProactive({
    '/api/proactive/paper-alerts': jsonResp(payload),
  });
  api.switchTab('papers');
  await settle(); await settle();
  return els['proactive-items'].innerHTML;
}

// ── 载荷：五种真实状态 ────────────────────────────────────────

const NEVER_SCANNED = {
  status: 'never_scanned',
  reason: '还没有跑过每日论文扫描。',
  how_to: '发 `/arxiv_daily add` 订阅一个方向后等待每日扫描，或手动触发一次。',
  alerts: [], subscriptions: [], source: null,
};

const NO_SUBSCRIPTION = {
  status: 'degraded',
  reason: '还没有任何论文订阅。界面上「论文提醒」不会凭空给你推荐。',
  how_to: '在对话里发 `/arxiv_daily add`，或调用 arxiv_daily 的 add 动作。',
  alerts: [], subscriptions: [], analysis_status: 'not_run',
  date: '2026-10-06', source: null,
};

const NO_NEW = {
  status: 'ok', reason: '', how_to: '',
  alerts: [],
  subscriptions: [{ name: 'dpr', keywords: 'dense retrieval', categories: ['cs.IR'] }],
  analysis_status: 'not_run', date: '2026-10-06', source: 'arxiv',
};

const SCAN_ERROR = {
  status: 'error', reason: 'arXiv 返回 503 Service Unavailable',
  alerts: [], subscriptions: [], source: 'arxiv',
};

const WITH_PAPERS = {
  status: 'ok', reason: '', alerts: [
    { id: 'arxiv:2510.00001', title: 'A Real Paper', url: 'https://arxiv.org/abs/2510.00001',
      authors: ['Zhou', 'Li'], sub: 'dpr', analysis: { note: '提出一个稠密检索变体。', relevance: '高度相关', why: '命中订阅方向' } },
    { id: 'arxiv:2510.00002', title: 'A Paper Without Analysis', url: 'https://arxiv.org/abs/2510.00002',
      authors: ['Wang'], sub: 'dpr', analysis: null },
  ],
  subscriptions: [{ name: 'dpr', keywords: 'dense retrieval', categories: ['cs.IR'] }],
  analysis_status: 'ok', date: '2026-10-06', source: 'arxiv',
};

// ============================================================
// ① 五种状态 → 五种不同文案
// ============================================================

test('五种扫描状态给出五种不同文案，没有一种混成「暂无匹配的新论文」', async () => {
  const htmls = [];
  for (const p of [NEVER_SCANNED, NO_SUBSCRIPTION, NO_NEW, SCAN_ERROR]) {
    htmls.push(await renderPapers(p));
  }
  // 去掉订阅行后，空态主体必须两两不同
  const heads = htmls.map(h => h.replace(/<div class="pro-meta">[^]*?<\/div>/g, '').trim());
  const uniq = new Set(heads);
  assert.strictEqual(uniq.size, heads.length,
    `四种状态里出现了重复文案：\n${heads.map((h, i) => `--- [${i}] ---\n${h}`).join('\n')}`);
});

test('从没扫过：说「还没跑过扫描」并给出怎么触发', async () => {
  const html = await renderPapers(NEVER_SCANNED);
  assert.match(html, /还没跑过/);
  assert.match(html, /arxiv_daily add/);
  assert.doesNotMatch(html, /暂无匹配的新论文/,
    '「还没扫」被显示成「扫了但没有」——这两种在界面上必须不同');
});

test('没有订阅：显示后端给的真实原因，不显示任何假订阅', async () => {
  const html = await renderPapers(NO_SUBSCRIPTION);
  assert.match(html, /还没有任何论文订阅/);
  assert.match(html, /arxiv_daily add/);
  assert.doesNotMatch(html, /Lewis|default\(retrieval/,
    '那个写死的假订阅还在界面上');
});

test('今天没新论文：唯一配得上「暂无匹配的新论文」文案的一种', async () => {
  const html = await renderPapers(NO_NEW);
  assert.match(html, /没有新论文/);
  assert.match(html, /2026-10-06/);
});

test('扫描失败：把后端给的真实原因显示出来', async () => {
  const html = await renderPapers(SCAN_ERROR);
  assert.match(html, /扫描失败/);
  assert.match(html, /503/,
    '后端给的具体原因被吞了 —— 用户不知道该重试还是该换方向');
});

// ============================================================
// ② keywords 是字符串时不崩（真 bug：TypeError → 面板整体失败）
// ============================================================

test('keywords 是空格分隔字符串时不崩溃，且原样显示', async () => {
  const html = await renderPapers(NO_NEW);
  assert.doesNotMatch(html, /论文订阅加载失败/,
    '字符串 .join 崩溃 → 整个面板落到 catch');
  assert.match(html, /dense retrieval/);
});

test('列表非空且 keywords 是字符串时，整页都渲染得出来', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.doesNotMatch(html, /论文订阅加载失败/);
  assert.match(html, /A Real Paper/);
});

test('负控：keywords 是数组时也正常（旧形状不能被改坏）', async () => {
  const html = await renderPapers({
    ...WITH_PAPERS,
    subscriptions: [{ name: 'dpr', keywords: ['dense', 'retrieval'], categories: [] }],
  });
  assert.match(html, /dense \/ retrieval/);
});

// ============================================================
// ③ 列表非空时显示真订阅
// ============================================================

test('列表非空：显示真订阅名，不显示写死的 default/Lewis', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.match(html, /dpr/);
  assert.doesNotMatch(html, /default\(retrieval/);
});

test('负控：数组形状的旧订阅也能显示（不被新形状改坏）', async () => {
  const html = await renderPapers({
    ...WITH_PAPERS,
    subscriptions: [{ user: 'legacy', keywords: ['rag'] }],
  });
  assert.match(html, /legacy/);
  assert.match(html, /rag/);
});

// ============================================================
// ④ 分析层：论文真的 ≠ 分析做了
// ============================================================

test('有分析的论文显示结论（相关度 + 一句话 + 理由）', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.match(html, /高度相关/);
  assert.match(html, /提出一个稠密检索变体/);
});

test('单篇 analysis 为 null 时显式说「未做模型分析」，不装作分析过', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.match(html, /未做模型分析/);
});

test('整体 analysis_status 降级时，列表顶部有显式提示', async () => {
  const html = await renderPapers({ ...WITH_PAPERS, analysis_status: 'degraded' });
  assert.match(html, /模型分析未完成/);
  assert.match(html, /degraded/);
});

test('analysis_status 为 ok 时不显示任何降级提示', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.doesNotMatch(html, /模型分析未完成/);
});

test('负控：analysis_status 为 not_run 且列表为空时不该出现列表降级提示', async () => {
  const html = await renderPapers(NO_NEW);
  assert.doesNotMatch(html, /模型分析未完成/);
});

// ============================================================
// ⑤ 论文链接可点（原实现把标题渲染成纯文本，url 字段白白浪费）
// ============================================================

test('论文标题渲染成指向 arXiv 的链接', async () => {
  const html = await renderPapers(WITH_PAPERS);
  assert.match(html, /href="https:\/\/arxiv\.org\/abs\/2510\.00001"/);
});

test('负控：没有 url 的论文不渲染出空 href 链接', async () => {
  const html = await renderPapers({
    ...WITH_PAPERS,
    alerts: [{ id: 'x', title: 'No URL', authors: [], analysis: null }],
  });
  assert.doesNotMatch(html, /href=""/);
});