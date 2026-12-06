/**
 * app/frontend/tests/web_search_key_state_truth.test.mjs
 *
 * 守卫：**联网搜索 Key 的状态不许由一个不存在的 DOM 节点决定。**
 *
 * ## 背景（2026-10-03，父会话源码核实）
 *
 * `settings.js` 有两处靠 `<input id="settings-web-search-*-key-state">`
 * 这个节点传递「后端存没存这个 Key」：
 *
 *     loadSettingsToUI()   写：note.textContent = has ? '已配置' : '未配置'
 *     renderWebSearchConfigNote()  读：const state = getElementById(keyId + '-state')
 *
 * 而那三个节点**全仓不存在** —— `components/settings.html` 只有 input
 * （573/578/582 行），真正存在的只有 `settings-llm-key-state`（479 行）。
 * `grep -rn "web-search-[a-z]*-key-state" app/ tests/` **零命中**。
 *
 * ⇒ 写入端 `if (note)` 恒 false，状态永远写不进去；
 * ⇒ 读取端 `state === null` ⇒ `has = false`
 * ⇒ **用户明明存过 Key，面板永远斩钉截铁说「还没填」**，并把输入框清空
 *    （`n.value = ''`，placeholder 写着「留空表示未配置」）。
 *
 * 用户没有任何办法自证，只能重新去申请/重填 Key，或者判定该功能已坏。
 * 这是本项目明令消灭的那一族：**把「读不到」说成「没有」**。
 *
 * ## 本文件为什么用源码级判据而不是 VM 真跑
 * `settings.js` 顶层就有 `loadSettings()` 自动执行、还依赖 settings 组件
 * 的大量 DOM 节点；为三段判定搭整套装置不划算，而且 `components/settings.html`
 * 是**组件**（靠 assembler 挂载），判据得同时盯住 JS 侧和 HTML 侧。
 * ⇒ 用「切片 + 真执行」测状态判定，用源码形态守卫钉住「不再依赖那个节点」。
 *
 * 运行: node app/frontend/tests/web_search_key_state_truth.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js', 'settings.js'), 'utf8');
const HTML = readFileSync(join(HERE, '..', 'components', 'settings.html'), 'utf8');

function cutFn(src, sig) {
  const start = src.indexOf(sig);
  assert.ok(start >= 0, '源码里找不到 ' + sig);
  let i = src.indexOf('{', start);
  let depth = 0, end = i;
  for (let j = i; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) { end = j + 1; break; } }
  }
  assert.ok(end > start, sig + ' 括号不配平');
  return src.slice(start, end);
}

/**
 * 切出状态判定并**注入可控的 document / 状态**。
 *
 * ⚠ 三个变量（`_wsKeySaved` / `_wsKeyLoaded` / `document`）都要能控，
 *   否则这套装置会**按构造**提供东西、掩盖判据要抓的缺陷。
 */
function makeJudge({ saved, loaded, inputValue = '', provider = 'bocha' }) {
  const inputs = {
    'settings-web-search-bocha-key': inputValue,
    'settings-web-search-bing-key': inputValue,
    'settings-web-search-cse-key': inputValue,
  };
  // `renderWebSearchConfigNote` 开头是
  //     const el = getElementById('settings-web-search-status'); if (!el) return;
  // ⇒ 状态行元素必须给，否则函数**整个早退**，四条判定全部恒空、
  //   判据会「因为拿不到输出」而红或绿，与产品无关。
  const statusEl = { textContent: '' };
  const doc = {
    getElementById: (id) => {
      if (id === 'settings-web-search-status') return statusEl;
      // ⚠ provider 不给的话 `name` 落成 'auto'，走「不需要 Key」那一支 ——
      //   四条判定就全都在测**另一条分支**，结论看着一样、其实没测到。
      if (id === 'settings-web-search-provider') return { value: provider };
      if (id === 'settings-web-search-enabled') return { checked: true };
      if (id in inputs) return { value: inputs[id] };
      return null;                       // 其它节点没有 —— 与真实页面一致
    },
  };
  /* ⚠ 这套装置今天已经栽过三次「切出来的依赖不在同一作用域」。
   *   `renderWebSearchConfigNote` 依赖：`_WS_KEY_FOR_PROVIDER`（模块级 const）
   *   与 `setLLMStatus`（模块级函数）—— 少一个就是 ReferenceError，
   *   而**只有走不到那一支的用例会「绿」**，把作用域错误伪装成通过。
   *   ⇒ 依赖一次备齐，并且**从源码里切**那个 const，不手抄。
   */
  const wsMap = SRC.slice(SRC.indexOf('const _WS_KEY_FOR_PROVIDER = {'));
  const wsMapEnd = wsMap.indexOf('};') + 2;
  const wsMapSrc = wsMap.slice(0, wsMapEnd);

  // setLLMStatus 的替身：只把「要显示的话」抓出来，不碰 DOM。
  // ⚠ 替身只用来**控制成功路径**；被测的判定逻辑本身是真的。
  const shown = [];
  function setLLMStatus(el, state, text) { shown.push({ state, text }); el.textContent = text; }

  /* ⚠ `new Function` 的函数体在**全局作用域**执行、不在闭包里 ——
   *   所以 `return { judge, shown }` 里的 `shown` 指的是全局的 `shown`
   *   （undefined → 赋值时直接 ReferenceError）。
   *   ⇒ 只从函数体里取 `judge`，`shown` 由外侧挂上去。 */
  const built = new Function('document', '_wsKeySaved', '_wsKeyLoaded', 'setLLMStatus',
    wsMapSrc + '\n' + cutFn(SRC, 'function renderWebSearchConfigNote(')
    + '\nreturn { judge: renderWebSearchConfigNote };')
    (doc, saved, loaded, setLLMStatus);
  built.shown = shown;
  /* ⚠ `renderWebSearchConfigNote()` **不接受参数** —— 它自己
   *   `document.getElementById('settings-web-search-status')` 取 el。
   *   所以断言要看**装置里那个元素**，而不是往 judge 里传一个。
   *   （第一版正是 `judge(el)` 然后断言那个 el.textContent ——
   *     永远是空，4 条全红且红得毫无理由。） */
  built.statusEl = statusEl;
  return built;
}

// ═════════════ ① 那个节点必须真的不存在（否则缺陷前提就变了）═════

test('前提核对：settings.html 里确实没有 web-search-*-key-state 节点', () => {
  /* 这条不是凑数 —— 它钉住「本缺陷的前提」。
     哪天有人真把节点加进 HTML 了，这条会红，提醒回来改判据和产品。 */
  assert.doesNotMatch(HTML, /settings-web-search-(bocha|bing|cse)-key-state/,
    '这三个节点居然存在了 —— 判据的前提变了，进来把产品改回来');
  assert.match(HTML, /settings-llm-key-state/,
    '（对照：settings-llm-key-state 是真实存在的，说明只有联网搜索那几个漏了）');
});

// ═════════════ ② 已存 / 未存 / 已填未保存 / 读不到 四态 ═════════════

const BOCHA_SAVED = { bocha: true, bing: false, cse: false };
const BOCHA_EMPTY = { bocha: false, bing: false, cse: false };

test('后端存了：必须说「已配置」', () => {
  const h = makeJudge({ saved: BOCHA_SAVED, loaded: true });
  h.judge();
  assert.match(h.statusEl.textContent, /博查/, h.statusEl.textContent);
  assert.doesNotMatch(h.statusEl.textContent, /还没填/, '存了还说没填：' + h.statusEl.textContent);
});

test('后端确实没存：才说「还没填」', () => {
  const h = makeJudge({ saved: BOCHA_EMPTY, loaded: true });
  h.judge();
  assert.match(h.statusEl.textContent, /还没填/, h.statusEl.textContent);
});

test('输入框里有内容但没保存：要说「已填入但还没保存」', () => {
  /* 第四态。不说的话，用户会以为刚才输的 Key 丢了，
     于是再输一遍 —— 而面板把「还没保存」说成「还没填」。 */
  const h = makeJudge({ saved: BOCHA_EMPTY, loaded: true, inputValue: 'sk-abc' });
  h.judge();
  assert.match(h.statusEl.textContent, /已填入但还没保存/, h.statusEl.textContent);
  assert.doesNotMatch(h.statusEl.textContent, /还没填/, h.statusEl.textContent);
});

test('**读不到后端**时，不许渲染成「还没填」', () => {
  /* 本条就是缺陷本身。判据装置给了 `_wsKeyLoaded=false`，
     旧写法在这个状态下和「确实没存」渲染出同一句话。 */
  const h = makeJudge({ saved: BOCHA_EMPTY, loaded: false });
  h.judge();
  assert.doesNotMatch(h.statusEl.textContent, /还没填/,
    '读不到被说成「没有」：' + h.statusEl.textContent);
  assert.match(h.statusEl.textContent, /读不到/, h.statusEl.textContent);
});

// ═════════════ ③ 不许再靠那个不存在的节点 ═════════════

test('判定逻辑不许再读 `*-key-state` 节点', () => {
  const body = cutFn(SRC, 'function renderWebSearchConfigNote(');
  assert.doesNotMatch(body, /-state/,
    '又回去读那个不存在的节点了 —— 恒为 null，状态永远读不到');
  assert.doesNotMatch(body, /getElementById\(keyId\s*\+\s*['"]-state['"]\)/,
    '正是原来的那句：state 恒为 null ⇒ has 恒 false');
});

test('状态必须记在 JS 变量里（而不是 DOM）', () => {
  assert.match(SRC, /_wsKeySaved/, '没有记录「后端存没存」的变量');
  assert.match(SRC, /_wsKeyLoaded/,
    '没有「读到过没有」的标志 —— 分不开「没存」与「读不到」');
});

test('加载时仍不许回显 Key 明文', () => {
  /* 这次改动只换了状态**怎么记**，没换「明文不落 DOM」这条底线。 */
  const seg = SRC.slice(SRC.indexOf('async function loadSettingsToUI'),
    SRC.indexOf('async function loadSettingsToUI') + 8000);
  assert.match(seg, /n\.value\s*=\s*''/, 'Key 输入框不再被清空了');
  assert.doesNotMatch(seg, /\.value\s*=\s*s\.web_search_(bocha|bing|cse)_key/,
    'Key 明文被回显进 input 了');
});
