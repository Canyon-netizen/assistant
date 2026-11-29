/**
 * app/frontend/tests/settings_save_verified.test.mjs
 *
 * 守卫：配置保存**必须确认后端真的写进去了**，才允许报「已保存」。
 *
 * 背景（2026-10-03 源码复现 + 真后端实测）
 * -----------------------------------------
 * `app/frontend/js/settings.js` 的 saveSettings 原来写的是：
 *
 *     const data = await resp.json();   // ← 算出来就扔，从头到尾没用过
 *     applyTheme(theme); closeSettings();
 *     showToast('设置已保存，当前提供方：X');
 *
 * `app/frontend/js/onboarding.js` 的 obSaveConfig 更干脆：两个 `await fetch('/settings')`
 * 之后直接 `return true`，连响应体都不读。
 *
 * ⇒ 后端一个键都没认（`save_config()` 压根没跑）时，用户照样看到「已保存」，
 *   首启向导照样放行 ⇒ **新用户带着一份没存上的配置走进主界面，全程零提示**。
 *
 * ## 最关键的一条：只看 `resp.ok` 抓不到失败
 *
 * `POST /settings`（`app/backend/server.py`）**没有错误分支，永远返回 200**。
 * 失败信号在响应体的 `applied` 里 —— 那是 `_apply_flat_settings` 实际写入的键数，
 * 且 `if applied: save_config()`，为 0 时根本不落盘。
 *
 * 真后端实测：
 *     POST {"totally_bogus_key":"x"}  → HTTP 200, applied=0
 *     POST {"llm_api_key":"***"}      → HTTP 200, applied=0（这个 0 是合法的，
 *                                       含义是「保持已存 Key」，不是失败）
 *
 * ⇒ 所以判据必须是 `applied`，而**不能**只查 `resp.ok`；
 *    同时前端**绝不能**把打码值下发出去，否则 applied=0 会有两种含义，
 *    判据就分不清了。settings.js 的 payload 里 Key 只在用户真填了才进
 *    （见 `if (llmKey || _llmKeyCleared)`），这条前提也被钉住。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const FRONT = join(HERE, '..');

const read = (rel) => readFileSync(join(FRONT, rel), 'utf8');
const SETTINGS_JS = read('js/settings.js');
const ONBOARDING_JS = read('js/onboarding.js');
const SERVER_PY = readFileSync(join(ROOT, 'app/backend/server.py'), 'utf8');

/** 取某个 `async function xxx(` 的函数体（到下一个顶层 `\n}` 为止） */
function bodyOf(src, sig) {
  const i = src.indexOf(sig);
  assert.ok(i > 0, `找不到 ${sig}`);
  const end = src.indexOf('\n}\n', i);
  assert.ok(end > i, `${sig} 的函数体没找到结尾`);
  return src.slice(i, end);
}

// ── 1. 设置面板保存 ──────────────────────────────────────────────

test('saveSettings 检查 resp.ok 与 applied', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  assert.match(b, /if \(!resp\.ok\)/, '没检查 resp.ok');
  assert.match(b, /applied === 0/, '没检查 applied —— 只查 resp.ok 抓不到失败');
});

test('applied 缺失时不当成 0（否则老后端会被误报成失败）', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  // 第一版断言写的是字面量 `data.applied === 0`，然后测试红了 ——
  // 但**错的是断言不是代码**：实际写法先把 applied 收敛成
  // 「数字，否则 null」，再判 `applied === 0`。
  // 这样 `applied` 缺失/类型不对时是 null（继续走），
  // 而字面量写法会把 undefined === 0 的误判风险带回来。
  assert.match(b, /typeof data\.applied === 'number'/,
    '没有先确认 applied 是数字');
  assert.match(b, /: null;/, 'applied 非数字时没有退回 null');
});

test('失败时不关面板', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  // closeSettings 必须排在 applied 检查之后，否则失败时用户的输入被冲掉
  const iCheck = b.search(/applied === 0/);
  const iClose = b.indexOf('closeSettings()');
  assert.ok(iCheck > 0, '找不到 applied 检查');
  assert.ok(iClose > iCheck,
    'closeSettings 出现在 applied 检查之前 —— 保存失败会把用户的输入一起关掉');
});

test('saveSettings 的响应体不再被算出来就扔', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  // data 必须**被读**：出现在判断里，而不只是赋值
  const uses = (b.match(/data\./g) || []).length;
  assert.ok(uses >= 2,
    `data 只被赋值没被使用（出现 ${uses} 次）—— 这就是原来的「算出来就扔」`);
});

test('失败提示说清「没生效」而不是「保存失败」', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  assert.match(b, /配置\*\*没有\*\*生效|没有\*\*生效/,
    '失败提示没有说明配置实际未生效');
});

// ── 2. 首启向导保存 ──────────────────────────────────────────────

test('obSaveConfig 确认后端写进去了才 return true', () => {
  const b = bodyOf(ONBOARDING_JS, 'async function obSaveConfig(');
  // 两个分支都必须走校验过的那个封装
  const raw = (b.match(/await fetch\('\/settings'/g) || []).length;
  assert.equal(raw, 0, 'obSaveConfig 里还有裸的 fetch(\'/settings\')');
  assert.match(b, /await obPostSettings\(/, '没有走 obPostSettings');
  assert.match(b, /return true;[\s\S]*?catch[\s\S]*?return false;/,
    '失败分支没有 return false');
});

test('obPostSettings 同时查 resp.ok 和 applied', () => {
  const b = bodyOf(ONBOARDING_JS, 'async function obPostSettings(');
  assert.match(b, /if \(!resp\.ok\)/, 'obPostSettings 没检查 resp.ok');
  assert.match(b, /data\.applied === 0/, 'obPostSettings 没检查 applied');
});

test('首启保存回执不明确时说清「未能确认」，保留填写', () => {
  const b = bodyOf(ONBOARDING_JS, 'async function obSaveConfig(');
  assert.match(b, /未能确认配置保存生效/, '响应丢失不能断言后端没有保存');
});

// ── 3. 跨端点：前端判据依赖的后端契约 ─────────────────────────────
//
// 这一段是整组用例的**前提**。如果后端哪天改成会返回 4xx/5xx，
// 前端多出来的 `resp.ok` 检查不会错，但「applied 是唯一失败信号」这句话
// 就不再成立 —— 守卫要在这里说一声，而不是让人以为多了一道保险。

test('后端 /settings 确实返回 applied', () => {
  assert.match(SERVER_PY,
    /return \{"settings": _settings_for_response\(\), "applied": applied\}/,
    '后端 /settings 的返回形状变了 —— 前端判据要重新评估');
});

// 2026-10-09 A-016-2：后端已能报告写盘失败；真正的回滚行为由 test_first_use.py 验证。
test('设置写盘失败有明确 HTTP 503，不再伪报接受', () => {
  const i = SERVER_PY.indexOf('@app.post("/settings")');
  const body = SERVER_PY.slice(i, SERVER_PY.indexOf('\n    @app.', i + 10));
  assert.match(body, /HTTPException\(503/);
});

test('设置走先保存候选值再生效的共同入口', () => {
  assert.match(SERVER_PY, /cfg_mod\.apply_flat_updates\(payload\)/);
});

// applied=0 有两种含义（「键名全错」= 失败 / 「只有打码值」= 保持原样）。
// 前端只要还可能下发 "***"，判据就分不清这两种。
// 这条钉住前提：Key 只在用户真填了才进 payload。

test('settings.js 不下发打码值', () => {
  const b = bodyOf(SETTINGS_JS, 'async function saveSettings(');
  assert.ok(!/llm_api_key:\s*['"]\*{3}/.test(b),
    'payload 里出现了硬编码的打码值，applied=0 会有两种含义');
  assert.match(b, /if \(llmKey \|\| _llmKeyCleared\)/,
    'llm_api_key 的下发条件变了 —— 请重新评估 applied 判据');
});


test('服务器llama.cpp配置可加载保存，空认证不被当缺必填项',()=>{
 const a=SETTINGS_JS.indexOf('const LLM_CLI_PROVIDERS'),b=SETTINGS_JS.indexOf('/** 写一条状态行',a);
 const fields={'settings-llm-url':{value:'http://fixture:8888'},'settings-llm-model':{value:'qwen-server'},'settings-llm-key':{value:''}};
 const ctx=vm.createContext({document:{getElementById:id=>fields[id]||null}});vm.runInContext(SETTINGS_JS.slice(a,b),ctx);
 assert.equal(vm.runInContext("normalizeLLMProvider('llama_cpp')",ctx),'llama_cpp');
 assert.deepEqual(Array.from(vm.runInContext("llmMissingFields('llama_cpp')",ctx)),[]);
 assert.match(read('components/settings.html'),/data-provider="llama_cpp"/);
 assert.match(SETTINGS_JS,/provider !== 'llama_cpp' && !isOllama/);
 assert.match(read('components/settings-llm.html'),/provider === 'llama_cpp' \? ''/);
});
