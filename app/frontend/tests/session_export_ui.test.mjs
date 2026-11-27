/**
 * app/frontend/tests/session_export_ui.test.mjs
 *
 * 导出会话的前端入口。
 *
 * 为什么要有这个：后端 `/api/chat/sessions/{id}/export` 一直可用，
 * 但**全仓没有第二个调用方** —— 承载导出 UI 的 `chat-history.js`
 * 根本没被 `index.html` 加载（不是被白名单过滤，是压根没 <script>），
 * 而唯一的组件挂载白名单 `RA_MOUNT_ONLY` 里也没有 `chat-sidebar`。
 * 也就是说「导出会话」这个功能用户点不到，上一笔刚修好的
 * 「导出带出处」也跟着看不见。
 *
 * 两条落盘路径的**措辞**也被判据盯着：
 *   - 桌面端拿得到绝对路径 → 可以说「已保存到 …」
 *   - 浏览器 `<a download>` **没有回执** → 只能说「已交给浏览器」
 *     绝不能说「已保存」——那是在编。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js/chat.js'), 'utf8');
const INDEX = readFileSync(join(HERE, '..', 'index.html'), 'utf8');
const CSS = readFileSync(join(HERE, '..', 'css/cursor.css'), 'utf8');

function sliceFn(name, nextName) {
  const i = SRC.indexOf(`function ${name}(`);
  assert.ok(i >= 0, `找不到 ${name}`);
  const j0 = SRC.indexOf(`function ${nextName}(`, i);
  assert.ok(j0 > i, `找不到 ${name} 之后的 ${nextName}`);
  // ⚠ `async function foo(` 里 `function foo(` 从 "async " **之后**开始匹配，
  //   直接切会把 `async ` 半个词留在片段尾巴里 → `new Function` 报
  //   "async is not defined"。所以要回退到行首。
  const lineStart = SRC.lastIndexOf('\n', j0) + 1;
  const j = SRC.slice(lineStart, j0).trim() === '' ? j0 : lineStart;
  return SRC.slice(i, j);
}

// ── 入口真的挂上了 ────────────────────────────────────────────

test('★ 会话列表里有导出按钮，且接到真实实现', () => {
  const panel = SRC.slice(SRC.indexOf('async function loadHistoryPanel('));
  const end = panel.indexOf('async function deleteSession(');
  const body = end > 0 ? panel.slice(0, end) : panel;
  assert.ok(/Chat\.exportSession\(/.test(body), '历史面板里要有导出按钮的 onclick');
  assert.ok(/data-act|data-x/.test(body) === false,
    'onclick 里必须是函数名，不能把用户可控的 id 拼成 HTML 属性');
  // 导出按钮要 stopPropagation，否则点它会顺带触发「打开该会话」
  const onclickLines = body.split('\n').filter((l) => /Chat\.exportSession\(/.test(l));
  assert.ok(onclickLines.length >= 2, 'md 与 html 两个入口都要有');
  for (const l of onclickLines) {
    assert.match(l, /event\.stopPropagation\(\)/,
      `点导出会顺带打开会话：${l.trim()}`);
  }
});

test('★ exportSession 已挂到 window.Chat（否则按钮调不到)', () => {
  const exported = SRC.slice(SRC.lastIndexOf('window.Chat = Chat;') - 4000);
  assert.match(exported, /(^|[\s,])exportSession,?/m,
    'Chat 对象上必须导出 exportSession');
});

test('★ 前端真的调了那个后端端点', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /\/api\/chat\/sessions\/\$\{encodeURIComponent\(sid\)\}\/export/,
    '端点路径写错了，点了也是 404');
  assert.match(fn, /format=\$\{format\}/, '格式要进 query');
});

// ── 格式与 id 的处理 ───────────────────────────────────────────

test('格式只认 md / html，其余按 md 走（不把用户输入拼进 query）', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /\(fmt === 'html'\) \? 'html' : 'md'/,
    '必须白名单化；直接用 fmt 会让 ?format=<script> 进去');
});

test('会话 id 经过 encodeURIComponent', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /encodeURIComponent\(sid\)/,
    'id 含引号 / 斜杠时是注入面');
});

test('未知格式也走同一个端点，不另开一条路', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.equal((fn.match(/\/api\/chat\/sessions\//g) || []).length, 1,
    '只该有一处端点调用；出现第二处说明有条走不到判据的旁路');
});

// ── 成功判据：必须真的 ok ─────────────────────────────────────

test('★ 后端没回 ok 就当失败，不当成功', () => {
  const ok = sliceFn('resp_ok', 'deleteSession');
  const probe = new Function(`${ok}\nreturn resp_ok;`)();
  for (const bad of [null, undefined, {}, { status: 'error' }, { status: 'ok' }]) {
    assert.strictEqual(probe(bad), false,
      `${JSON.stringify(bad)} 不该算成功（content 缺失就是没拿到导出内容）`);
  }
  assert.strictEqual(probe({ status: 'ok', content: '' }), true,
    '空内容也是合法的（会话本身没有消息）');
  assert.strictEqual(probe({ status: 'ok', content: 'x' }), true);
});

// ── ★ 措辞：浏览器那条路没有回执，不许说「已保存」 ──────────────

test('★ 浏览器路径只说「交给浏览器」，不说「已保存」', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  const i = fn.indexOf('createObjectURL');
  assert.ok(i > 0, '找不到浏览器下载分支');
  const browserBranch = fn.slice(i);
  assert.doesNotMatch(browserBranch, /已保存/,
    '<a download> 没有任何回执，说「已保存」是编的');
  assert.match(browserBranch, /已交给浏览器/,
    '要如实说"交给浏览器，存到哪由浏览器决定"');
});

test('★ 桌面路径拿到绝对路径才敢说「已保存」', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /r && r\.ok && r\.path/,
    '必须同时有 ok 和 path 才算成功');
  assert.match(fn, /已保存/,
    '桌面端后端复查过文件确实在那儿，可以说「已保存」');
  // 桥接没给路径时不能说成功
  const fail = fn.slice(fn.indexOf('没能保存'));
  assert.ok(fail.length > 0, '必须有失败分支');
});

test('桥接抛异常 / 返回失败都要说清楚，不静默', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /catch[\s\S]{0,200}桌面落盘失败/,
    '桥接异常必须有提示');
  assert.match(fn, /r\.reason/, '桥接给的原因要显示出来');
});

// ── 接线：桥接存在才走桌面路径 ────────────────────────────────

test('只在 pywebview 桥接存在时才走落盘分支', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.match(fn, /window\.pywebview && window\.pywebview\.api/);
  assert.match(fn, /typeof bridge\.save_text_file === 'function'/,
    '必须判方法在不在；旧版 bridge 没有这个方法');
});

test('★ 别用 pywebview 的另存为对话框（macOS 上会跨线程弹面板）', () => {
  const fn = sliceFn('exportSession', 'resp_ok');
  assert.doesNotMatch(fn, /create_file_dialog/,
    'Window.create_file_dialog 把 self.uid 传进 cocoa 后端的 main_thread 形参，'
    + '而 uid 是非空字符串（真值）⇒ NSSavePanel.runModal() 会在 js_api 的'
    + '非主线程上跑。见 app/desktop_bridge.py 的说明。');
});

// ── 旧的死入口不要再被挂上来 ──────────────────────────────────

test('★ chat-history.js 仍不被加载（它带 id="history-list" 会覆盖现行面板）', () => {
  // 本次刻意**没有**复活它：components/ 是 A1~A3 那一代，
  // `chat-sidebar` 带 id="history-list"，挂上去会让新 UI 的历史列表永远空白。
  assert.doesNotMatch(INDEX, /chat-history\.js/,
    '真要挂旧组件，先核对 id 冲突，别把新面板顶掉');
  assert.doesNotMatch(INDEX, /RA_MOUNT_ONLY = \[[^\]]*chat-sidebar/,
    'chat-sidebar 不该进挂载白名单');
});

test('导出按钮有样式，且与删除按钮视觉上分得开', () => {
  // ⚠ 必须锚到**基础规则**，不能只搜 `.history-act`：
  //   `.history-item:hover .history-act` 里也含这个子串，
  //   只搜子串的话把基础规则整个删掉照样绿（变异 M13 实测踩到）。
  assert.match(CSS, /^\.history-act \{/m, '缺 .history-act 的基础规则');
  assert.match(CSS, /^\.history-item:hover \.history-act \{/m, '缺 hover 显形规则');
  const act = CSS.slice(CSS.indexOf('.history-act {'));
  const del = CSS.slice(CSS.indexOf('.history-del {'));
  assert.notEqual(act.split('}')[0], del.split('}')[0],
    '导出和删除不能是同一套外观 —— 两个红按钮挨着会让人以为点错');
  assert.doesNotMatch(act.split('}')[0], /var\(--error\)/,
    '导出按钮不该用删除按钮那套红色');
});
