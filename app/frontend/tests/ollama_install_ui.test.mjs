#!/usr/bin/env node
// app/frontend/tests/ollama_install_ui.test.mjs
//
// 被测对象：app/frontend/js/model-manager.js 里的
//          `_mmInstallTerminalText` / `_mmRenderInstallTask` /
//          `_mmSetInstallRowVisible` / `_mmBytes` **真函数**（不是副本）
//
// ## 为什么这块要有判据
//
// 「自动安装 ollama」在 2026-10-06 之前**整个不存在**
// （app/installer/ollama.py 一个安装动作都没做过，只检测 + 给文字）。
// 于是这一屏的难点不在「怎么发请求」，在**别把没发生的事说成发生了**：
//
//   · `already_installed`（一个字节都没下）与 `success`（下了几百 MB）
//     如果都渲染成「安装成功」，就是把没做过的事说成做过。
//   · `unsupported`（这台机器没这条路）/ `error`（试了但失败）/
//     `cancelled`（人主动停的）三者在界面上必须长得不一样 ——
//     归一了就是「故障不能渲染成另一个原因」。
//   · 服务器没给 Content-Length 时后端给 percent=0。**0 在界面上
//     和「卡住了」一模一样**，所以那一档必须改说字节数。
//
// ## 为什么切真函数而不是抄一段逻辑
//
// 「判据只测副本 = 没测投递」是本项目既有教训。所以这里**不**重写一份
// 文案映射，而是把 `model-manager.js` 里那几个函数**原样切出来**
// （按花括号配平）用 `new Function` 跑。投递因此是被验到的，不是被假定的。
//
// ## 自证会红（变异已跑过，见 commit 备注）
//   · 把 `_mmInstallTerminalText` 的 switch 改成「除 success 外全返回
//     『安装成功』」→ 判据红
//   · 把 `_mmRenderInstallTask` 里 `size_known` 分支删掉（永远按 percent 画条）
//     → 判据红
//
// 运行：node app/frontend/tests/ollama_install_ui.test.mjs
// 退出码：0 = 全过；1 = 有用例失败；2 = 加载不了被测文件

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const MM_JS = join(HERE, '..', 'js', 'model-manager.js');
const MM_HTML = join(HERE, '..', 'components', 'model-manager.html');

let SRC, HTML;
try {
  SRC = readFileSync(MM_JS, 'utf8');
  HTML = readFileSync(MM_HTML, 'utf8');
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

// ── 切真函数体（按花括号配平）─────────────────────────────
function cut(sig) {
  const start = SRC.indexOf(sig);
  assert.ok(start >= 0, `model-manager.js 里找不到 ${sig}`);
  let i = SRC.indexOf('{', start), depth = 0, end = -1;
  for (; i < SRC.length; i++) {
    if (SRC[i] === '{') depth++;
    else if (SRC[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, `${sig} 的花括号没配平 —— 切取失败`);
  const body = SRC.slice(start, end);
  // ⚠ 守卫自己：切到的必须**够长**，否则多半切到了同名的一行转发。
  assert.ok(body.length > 60, `切到的 ${sig} 只有 ${body.length} 字符，多半切错了`);
  return body;
}

// ── mini DOM ────────────────────────────────────────────────
function makeEl() {
  return {
    textContent: '', innerHTML: '', className: '', value: '', disabled: false,
    style: {}, scrollTop: 0, scrollHeight: 0,
    addEventListener() {},
  };
}

function boot() {
  const els = {};
  for (const id of ['mm-install-row', 'mm-install-btn', 'mm-install-cancel',
                    'mm-install-status', 'mm-install-bar-track', 'mm-install-bar',
                    'mm-install-log']) {
    els[id] = makeEl();
  }
  const doc = { getElementById: (id) => els[id] || null };
  const globals = {
    document: doc,
    _mmInstallTaskId: null,
    _MM_STEP_CN: {
      checking: '检查本机', downloading: '下载中', extracting: '解压中',
      moving: '安装到「应用程序」', verifying: '验证', done: '完成', queued: '排队中',
    },
    // _mmRenderInstallTask 会调这两个；本文件只验渲染，不发请求。
    _mmInstallTerminalText: null,   // 下面填
    _mmBytes: null,
  };

  const names = ['_mmBytes', '_mmInstallTerminalText',
                 '_mmRenderInstallTask', '_mmSetInstallRowVisible'];
  const parts = names.map((n) => cut(`function ${n}(`));
  // ⚠ `_mmInstallTaskId` / `_MM_STEP_CN` 在真文件里是模块级 `let` / `const`，
  //   被切出来的函数把它们当**自由变量**引用。第一版忘了在工厂作用域里声明，
  //   于是 `_mmSetInstallRowVisible` 一调就 ReferenceError ——
  //   那是判据的坑，不是代码的坑。
  const factory = new Function(
    ...names, 'document', '_MM_STEP_CN',
    `let _mmInstallTaskId = null;
     ${parts.join('\n')}
     return { ${names.join(', ')} };`,
  );
  const fns = factory(...names, doc, globals._MM_STEP_CN);

  // 跨函数引用：渲染函数会去调这两个，全塞进同一个作用域
  return {
    els,
    ...fns,
    state: globals,
  };
}

// ══════════════════════════════════════════════════════════
// 1. 五个终态必须说出五句不同的话
// ══════════════════════════════════════════════════════════

test('already_installed 不许渲染成「安装成功」', () => {
  const b = boot();
  const a = b._mmInstallTerminalText({ status: 'already_installed', error: null });
  const s = b._mmInstallTerminalText({ status: 'success', installed_path: '/x/ollama' });
  assert.notEqual(a, s, `两个终态渲染成了同一句：${a}`);
  assert.match(a, /本来就已经装好了|本来就有/,
    `「本来就有、没下载」这件事必须说出来：${a}`);
  assert.doesNotMatch(a, /下载了|刚装好|安装成功/,
    `一个字节都没下，不许说成下载过：${a}`);
});

test('success 那句要告诉用户下一步是双击启动', () => {
  const b = boot();
  const s = b._mmInstallTerminalText({ status: 'success', installed_path: '/x/ollama' });
  assert.match(s, /Ollama\.app|双击/, `装好之后 daemon 还没起，得说清：${s}`);
});

test('unsupported / cancelled / error 三者互不相同', () => {
  const b = boot();
  const u = b._mmInstallTerminalText({ status: 'unsupported', error: 'Linux 没有免权限装法' });
  const c = b._mmInstallTerminalText({ status: 'cancelled' });
  const e = b._mmInstallTerminalText({ status: 'error', error: '搬不到 /Applications：PermissionError' });
  const three = new Set([u, c, e]);
  assert.equal(three.size, 3, `三个终态说成了 ${three.size} 句：${JSON.stringify([...three])}`);
  assert.match(c, /取消/, `取消必须说清是「主动取消」：${c}`);
  assert.doesNotMatch(c, /失败/, `取消不是失败：${c}`);
  assert.match(e, /PermissionError/, `失败必须带后端的真实理由：${e}`);
});

test('error 状态不许被吞成一句空话', () => {
  const b = boot();
  const e = b._mmInstallTerminalText({ status: 'error', error: null });
  assert.match(e, /没装上|后端没给原因/,
    `后端没给原因时要**明说**没给，不能渲染成空白或「安装成功」：${e}`);
});

test('未知状态不许默认渲染成成功', () => {
  const b = boot();
  const x = b._mmInstallTerminalText({ status: 'weird_state' });
  assert.match(x, /weird_state/, `未知状态要原样透出来让人看见：${x}`);
  assert.doesNotMatch(x, /装好|成功/, `未知状态绝不能渲染成成功：${x}`);
});

// ══════════════════════════════════════════════════════════
// 2. 「总大小未知」不许拿 0% 糊弄
// ══════════════════════════════════════════════════════════

test('总大小未知时不画百分比，改说已下多少字节', () => {
  const b = boot();
  const st = b.els['mm-install-status'];
  b._mmRenderInstallTask({
    id: 't1', status: 'running', step: 'downloading', percent: 0,
    completed: 12_345_678, total: null, size_known: false, log: [],
  });
  assert.match(st.textContent, /下载中/, `要说出在干哪一步：${st.textContent}`);
  assert.match(st.textContent, /MB|KB|字节/,
    `总大小未知时必须给字节数 —— 0% 在界面上和「卡住了」一模一样：${st.textContent}`);
  assert.equal(b.els['mm-install-bar'].style.width, '0%',
    '未知大小时进度条宽度只能是 0（后端没给百分比）');
});

test('总大小未知时前端不许自己拿 percent 造一个百分比', () => {
  // ⚠ 变异 N2（删掉 `size_known` 分支）打不红任何已有判据 ——
  //   因为真代码里 size_known=false 时后端给的 percent 恒为 0，
  //   两个写法都得 0% ⇒ 那是个**等价变异**，不是判据的漏洞。
  //   但这条不变量本身要钉死：**size_known=false 时，进度条不许听 percent 的**。
  //   万一后端哪天把未知大小的 percent 也算出来（比如按「已下 50MB 猜一个」），
  //   前端不能跟着画一个假进度。
  const b = boot();
  b._mmRenderInstallTask({
    id: 't1', status: 'running', step: 'downloading', percent: 99,
    completed: 1234, total: null, size_known: false, log: [],
  });
  assert.equal(b.els['mm-install-bar'].style.width, '0%',
    '总大小未知却画出 99% —— 那是一个编出来的进度');
});

test('总大小已知时才画真实百分比', () => {
  const b = boot();
  const st = b.els['mm-install-status'];
  b._mmRenderInstallTask({
    id: 't1', status: 'running', step: 'downloading', percent: 42,
    completed: 420, total: 1000, size_known: true, log: [],
  });
  assert.match(st.textContent, /42/, `已知大小时要报百分比：${st.textContent}`);
  assert.equal(b.els['mm-install-bar'].style.width, '42%');
});

test('终态时按钮重新可点，运行时保持禁用', () => {
  const b = boot();
  const btn = b.els['mm-install-btn'];
  const cancel = b.els['mm-install-cancel'];
  b._mmRenderInstallTask({ id: 't', status: 'running', step: 'downloading',
                           percent: 10, total: 100, size_known: true, log: [] });
  assert.equal(btn.disabled, true, '正在装时按钮必须禁用（否则能连点三次下三份）');
  assert.notEqual(cancel.style.display, 'none', '正在装时要给取消按钮');

  b._mmRenderInstallTask({ id: 't', status: 'error', error: 'x', log: [] });
  assert.equal(btn.disabled, false, '结束之后按钮要能再点');
  assert.equal(cancel.style.display, 'none', '结束之后不该还有取消按钮');
});

// ══════════════════════════════════════════════════════════
// 3. 按钮显隐：不能在后端说「不支持」的时候还显示
// ══════════════════════════════════════════════════════════

test('auto_install_supported 为假时按钮整行隐藏', () => {
  const b = boot();
  b._mmSetInstallRowVisible(false);
  assert.equal(b.els['mm-install-row'].style.display, 'none',
    'Linux/Windows 上没有免权限装法，按钮必须不出现 —— '
    + '给一个点了必然报错的按钮就是「把人指到不存在的控件上」');
  b._mmSetInstallRowVisible(true);
  assert.equal(b.els['mm-install-row'].style.display, 'flex');
});

test('后端说在装时按钮保持禁用（刷新页面后也不会变可点）', () => {
  // ⚠ 这一条对应后端 `install_running`。
  //   只看前端本地那个 `_mmInstallTaskId` 是不够的：刷新一下它就没了，
  //   而服务端的下载线程还在跑几百 MB —— 按钮又能点，点了必报错。
  const b = boot();
  b._mmSetInstallRowVisible(true, false);
  assert.equal(b.els['mm-install-btn'].disabled, false, '没在装时按钮要可点');

  b._mmSetInstallRowVisible(true, true);
  assert.equal(b.els['mm-install-btn'].disabled, true,
    '后端说正在装，按钮却可点 —— 刷新页面就会出现这个状态');
  assert.notEqual(b.els['mm-install-cancel'].style.display, 'none',
    '正在装时必须给取消按钮');
});

// ══════════════════════════════════════════════════════════
// 4. HTML 里按钮确实存在（别只测 JS）
// ══════════════════════════════════════════════════════════

test('组件 HTML 里有安装按钮，且默认不显示', () => {
  assert.match(HTML, /id="mm-install-btn"/, 'model-manager.html 里没有安装按钮');
  assert.match(HTML, /onclick="mmStartInstall\(\)"/, '按钮没接上 mmStartInstall');
  assert.match(HTML, /id="mm-install-cancel"/, '没有取消按钮');
  assert.match(HTML, /id="mm-install-row"[^>]*style="display:none"/,
    '安装按钮行默认必须隐藏（显隐由后端的 auto_install_supported 决定）');
});

test('JS 里状态分支确实按 auto_install_supported 决定按钮显隐', () => {
  // ⚠ 这条是对「投递」的静态确认：判据不许只测渲染函数，
  //   还要确认 mmLoadStatus 真的调了 _mmSetInstallRowVisible。
  const body = cut('async function mmLoadStatus()');
  assert.match(body, /_mmSetInstallRowVisible/,
    'mmLoadStatus 根本没调 _mmSetInstallRowVisible —— 按钮永远不显示');
  assert.match(body, /auto_install_supported/,
    '按钮显隐没有读后端的 auto_install_supported 字段');
  // 且必须是「=== true」这种严格判断：缺字段的老后端要落到不显示
  assert.match(body, /auto_install_supported\s*===\s*true/,
    '必须严格等于 true —— 缺字段时应当**不显示**按钮（不知道就说不知道）');
});

test('装完之后重新拉 status，而不是自己宣布装好了', () => {
  const body = cut('function _mmPollInstall()');
  assert.match(body, /mmLoadStatus\(\)/,
    '终态必须重新拉一次 /api/llm/ollama/status 让探测去判 —— '
    + '「文件搬进去了」与「ollama 能用了」之间隔着 daemon 起没起');
});

// ══════════════════════════════════════════════════════════
// 5. 字节格式化
// ══════════════════════════════════════════════════════════

test('_mmBytes 分档正确', () => {
  const b = boot();
  assert.equal(b._mmBytes(0), '0 B');
  assert.match(b._mmBytes(512), /^512 B$/);
  assert.match(b._mmBytes(2048), /^2 KB$/);
  assert.match(b._mmBytes(5 * 1024 * 1024), /^5\.0 MB$/);
  assert.match(b._mmBytes(3 * 1024 ** 3), /^3\.00 GB$/);
});

console.log('\n若上面任何一条挂了，看的都不是「界面好不好看」，是它有没有在说谎。');
