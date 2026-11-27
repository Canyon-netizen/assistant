/**
 * app/frontend/tests/web_search_test_button.test.mjs
 *
 * 守卫：设置里的联网搜索「试一下」按钮必须有处理器。
 *
 * 背景（2026-10-03 静态审计 + 源码复现）
 * --------------------------------------
 * `components/settings.html` 里这一块是**画好的**：状态条、关键词输入框、
 * 「试一下」按钮、结果盒，连 `.llm-status` 的样式类都齐了。但：
 *
 *   · `#settings-web-search-test` 全前端**没有任何处理器** ⇒ 用户点了没反应
 *   · `#settings-web-search-status` 写死「联网搜索状态未检测」，
 *     而**没有任何代码去写它** ⇒ 永远停在这一句
 *   · `#settings-web-search-result` 恒 `hidden` ⇒ 永远不显示
 *
 * 联网搜索是可选能力，配错了 Key 用户完全看不出来（后端的约定是
 * 「所有失败只体现在 error 字段」）—— 没人看 = 等于没有。
 *
 * 而后端**早就有现成的** `POST /api/search`（`app/backend/chat.py`），
 * 跑真实搜索、失败时返回 error + hint 且不抛异常。它自己 docstring 写着
 * 「供 UI 的『搜索』入口直接调用」，而那个入口同样不存在。
 * ⇒ 本次把按钮接到这个已有端点上，不新增后端接口。
 *
 * 实测（真实后端，无 Key 走 auto）：
 *     status=ok  provider=arxiv  results=3  total_ms=5264
 *     空关键词 → status=error「搜索关键词不能为空」，**且没有 hint 键**
 *     provider=bing → error「搜索源出错 → bing: BING_SEARCH_KEY 未配置」
 * （最后一条说明前端不能假设 `hint` 一定存在）
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');
const SETTINGS_JS = read('js/settings.js');
const SETTINGS_HTML = read('components/settings.html');
const CHAT_PY = readFileSync(join(ROOT, 'app/backend/chat.py'), 'utf8');

// ── 1. 按钮必须接上（钉的就是这次的缺陷本身）────────────────────

test('试一下按钮带 data-llm-action', () => {
  const btn = SETTINGS_HTML.match(
    /<button[^>]*id="settings-web-search-test"[^>]*>/);
  assert.ok(btn, '找不到 #settings-web-search-test 按钮');
  assert.match(btn[0], /data-llm-action="test-web-search"/,
    '按钮没有 data-llm-action，事件委托认不出来 —— 这正是原缺陷');
});

test('处理器存在且被事件委托调用', () => {
  assert.match(SETTINGS_JS, /async function testWebSearchConfig\(\)/,
    'testWebSearchConfig 没定义');
  assert.match(SETTINGS_JS, /kind === 'test-web-search'/,
    '事件委托里没有 test-web-search 分支');
  // 分支必须真的调它，不能只是有个空壳
  const branch = SETTINGS_JS.split("kind === 'test-web-search'")[1] || '';
  assert.match(branch.slice(0, 120), /testWebSearchConfig\(\)/,
    '分支里没有调用 testWebSearchConfig');
});

test('实测走的是已有的 /api/search，而不是新造端点', () => {
  assert.match(SETTINGS_JS, /fetch\('\/api\/search'/,
    '没有调用 POST /api/search');
  // 跨端点：后端确实注册了它
  assert.match(CHAT_PY, /@app\.post\("\/api\/search"\)/,
    '后端没有 /api/search 路由，前端会 404');
});

// ── 2. 状态条和结果盒都要真被写 ──────────────────────────────────

test('状态条与结果盒在加载和实测后都会被写', () => {
  assert.match(SETTINGS_JS, /renderWebSearchConfigNote/,
    'renderWebSearchConfigNote 没被定义/调用 —— 状态条会停在静态文案上');
  assert.match(SETTINGS_JS,
    /getElementById\('settings-web-search-result'\)/,
    '结果盒从未被引用');
  assert.match(SETTINGS_JS, /getElementById\('settings-web-search-status'\)/,
    '状态条从未被引用');
  // 结果盒必须被解除 hidden，否则「算了但看不见」
  assert.match(SETTINGS_JS, /box\.hidden = false/,
    '结果盒永远 hidden');
});

test('loadSettingsToUI 里会刷新状态行', () => {
  const idx = SETTINGS_JS.indexOf('async function loadSettingsToUI');
  assert.ok(idx > 0, '找不到 loadSettingsToUI');
  const body = SETTINGS_JS.slice(idx, idx + 6000);
  assert.match(body, /renderWebSearchConfigNote\(\)/,
    '打开面板时不刷新联网搜索状态行');
});

// ── 3. provider 名必须与真实 <option value> 逐字一致 ──────────────
//
// ⚠ 这一条是本次最容易踩的坑，我在实现时**真的踩了**：把 Google 自定义搜索
//   写成 `cse`，而 settings.html 里的真实值是 `google_cse`。
//   写错的后果不是「少一句提示」，而是**对着一个不存在的输入框判「已配置」**，
//   于是状态行主动报错配置状态 —— 比不写还坏。

test('_WS_KEY_FOR_PROVIDER 的键都是真实存在的 option 值', () => {
  const map = SETTINGS_JS.match(
    /const _WS_KEY_FOR_PROVIDER = \{([\s\S]*?)\};/);
  assert.ok(map, '找不到 _WS_KEY_FOR_PROVIDER');
  const keys = [...map[1].matchAll(/^\s*(\w+):/gm)].map((m) => m[1]);
  assert.ok(keys.length > 0, '_WS_KEY_FOR_PROVIDER 是空的');

  const values = [...SETTINGS_HTML.matchAll(
    /<option value="([a-z0-9_]+)"/g)].map((m) => m[1]);
  for (const k of keys) {
    assert.ok(values.includes(k),
      `provider "${k}" 不在 settings.html 的 option 值里`
      + `（真实值：${values.join(', ')}）`);
  }
});

test('_WS_KEY_FOR_PROVIDER 指向的输入框真实存在', () => {
  const map = SETTINGS_JS.match(
    /const _WS_KEY_FOR_PROVIDER = \{([\s\S]*?)\};/)[1];
  const ids = [...map.matchAll(/:\s*'([^']+)'/g)].map((m) => m[1]);
  assert.ok(ids.length > 0);
  for (const id of ids) {
    assert.ok(SETTINGS_HTML.includes(`id="${id}"`),
      `映射指向了不存在的输入框 #${id} —— 状态行会误判「已配置」`);
  }
});

// ── 4. 诚实性：不能把「搜不到」说成「源坏了」，也不能反过来 ─────────

test('失败原因透传后端原文而不是自己编', () => {
  // 后端两条错误分支的原文必须被用上
  assert.match(SETTINGS_JS, /d\.error/, '没有使用后端返回的 error');
  // hint 不能假设一定存在（实测空关键词那条就没有这个键）
  assert.match(SETTINGS_JS, /d\.hint \|\| ''/,
    'hint 被当成一定有 —— 实测「关键词不能为空」那条响应里没有该键');
});

test('渲染搜索结果时只放行 http/https', () => {
  // 搜索源返回什么就渲染什么的话，一个 javascript: 链接就能在设置面板里执行代码
  assert.match(SETTINGS_JS, /\/\^https\?:\\\/\\\/\/i\.test\(url\)/,
    '结果链接没有做协议白名单');
  assert.match(SETTINGS_JS, /noopener noreferrer/,
    '外链没有 rel=noopener noreferrer');
});
