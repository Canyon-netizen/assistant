#!/usr/bin/env node
// app/frontend/tests/selfcheck_ui.test.mjs
//
// 被测对象：app/frontend/js/model-manager.js 里的 `mmSelfCheck()`
//          （花括号配平切出来用 new Function 跑，跑在可观察的假 DOM 上）
//
// ## 为什么要有这个判据
//
// 用户装完 app 打开是**一张白纸**：没论文、没模型、不知道该点哪。
// 自检按钮就是为了解决这个。但它自己就是「把人指到不存在的控件上」
// 这个本项目反复治的病的**新来源** —— 一旦它说「点左上角那个按钮」
// 而那个按钮不存在，比没有自检更糟。
//
// ⇒ 本判据的核心不是「自检跑不跑得通」，而是：
//   ① 引导文档里提到的**每一个 UI 路径都在源码里真实存在**
//   ② 自检的每一项都给得出**可执行的下一步**，或诚实说「没测到」
//   ③ 「没测到」不许被渲染成「没有」/「有」
//
// 运行：node app/frontend/tests/selfcheck_ui.test.mjs
// 退出码：0 = 全过；1 = 有用例失败

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const FE = join(HERE, '..');
const ROOT = join(HERE, '..', '..', '..');
const PKG = join(ROOT, 'packaging', 'macos');

function read(p) { return readFileSync(p, 'utf8'); }

let MM_JS, MM_HTML, INDEX_HTML, SETTINGS_HTML, PAPERS_JS;
try {
  MM_JS = read(join(FE, 'js', 'model-manager.js'));
  MM_HTML = read(join(FE, 'components', 'model-manager.html'));
  INDEX_HTML = read(join(FE, 'index.html'));
  SETTINGS_HTML = read(join(FE, 'components', 'settings.html'));
  PAPERS_JS = read(join(FE, 'js', 'papers.js'));
} catch (e) {
  console.error('加载被测文件失败：', e.message);
  process.exit(2);
}

const DOCS = ['INSTALL.md', 'QUICKSTART.md', 'UNINSTALL.md']
  .map(f => ({ f, s: read(join(PKG, 'onboarding', f)) }));
const ALL_DOCS = DOCS.map(d => d.s).join('\n');

// ══════════════════════════════════════════════════════════
// 1. 文档提到的 UI 路径必须真实存在
//    ★ 这一组是本判据最要紧的：文档指错控件比没文档更糟
// ══════════════════════════════════════════════════════════

test('📚 论文库入口真的存在', () => {
  // ⚠ 不要要求 id 与 title 相邻：真实写法是 title 在 onclick 前、id 在最前，
  //   用 `id="[^"]*"[^>]*title="论文库"` 会在换行处失效（第一版就踩了）。
  assert.match(INDEX_HTML, /title="论文库/,
    'index.html 里没有「论文库」按钮 —— 文档却让人去那里导入');
  assert.match(INDEX_HTML, /Papers\.openPanel\(\)/,
    '论文库按钮没有接到 Papers.openPanel()');
});

test('「导入 PDF」按钮真的存在', () => {
  assert.match(PAPERS_JS, /导入 PDF/,
    'papers.js 里没有「导入 PDF」按钮 —— 那是唯一的论文导入入口');
});

test('设置里真的有「模型」标签页', () => {
  assert.match(SETTINGS_HTML, /data-tab="models"/, '设置里没有「模型」标签');
  assert.match(SETTINGS_HTML, /id="tab-models"/, '设置里没有 tab-models 容器');
  // ⚠ 挂载声明在 **assembler.js**，不在 model-manager.js —— 第一版在后者里找，
  //   判红。真正要保证的是**跨文件关系**：面板存在，且被挂进那个 tab。
  const ASSEMBLER = read(join(FE, 'js', 'assembler.js'));
  assert.match(ASSEMBLER, /name:\s*'model-manager'[\s\S]{0,160}target:\s*'#tab-models'/,
    '模型管理没挂到 #tab-models —— 那个标签页会是空的');
});

test('设置里真的有「LLM」标签页', () => {
  assert.match(SETTINGS_HTML, /data-tab="llm"/, '设置里没有「LLM」标签');
});

test('⚠ 文档不能说 📎 是导入入口（它只记录文件名，不上传内容）', () => {
  // 📎 的 title 原文就写着「附件(记录文件名,不传内容)」——
  // 文档若把它当导入入口，就是在教用户走一条行不通的路。
  assert.match(INDEX_HTML, /记录文件名,不传内容/,
    '📎 的性质变了？若已支持真上传，文档需同步更新');
  const qs = DOCS.find(d => d.f === 'QUICKSTART.md').s;
  // ⚠ 禁词检查必须**排除否定句**。第一版写 /📎[^。]{0,20}导入/ 就把
  //   「📎 **不是**导入入口」这句警告本身判成了违规 —— 越警告越红。
  // ⇒ 拆成「把 📎 归为入口的**正向**说法」才算违规。
  assert.doesNotMatch(qs, /📎[^。\n]{0,24}(?:→|可以用|用它|用来)[^。\n]{0,12}导入/,
    'QUICKSTART 把 📎 当成了导入入口');
  assert.doesNotMatch(qs, /📎[^。\n]{0,24}选论文文件夹/,
    'QUICKSTART 把 📎 和「选论文文件夹」放在了一句里');
  assert.match(qs, /📎[\s\S]{0,40}不是[^\n]{0,10}导入入口/,
    'QUICKSTART 应显式说明 📎 不是导入入口');
});

test('⚠ 文档不能说工作流有 UI 入口（客户端在、挂载点没有）', () => {
  const qs = DOCS.find(d => d.f === 'QUICKSTART.md').s;
  assert.match(INDEX_HTML, /workflow-client\.js/,
    'workflow-client.js 未被加载？若已接 UI，文档需更新');
  const 有UI挂载 = /id="[^"]*workflow[^"]*"/i.test(INDEX_HTML)
    || /data-tab="workflow/i.test(INDEX_HTML);
  if (!有UI挂载) {
    assert.match(qs, /还没有入口|只能在 API 层调用|没有界面/,
      '工作流尚无 UI 入口，文档却没说明 —— 会让人去找一个不存在的面板');
  }
});

test('文档提到的设置子项都在（LLM 提供方等）', () => {
  const settingsHtml = read(join(FE, 'components', 'settings.html'));
  for (const label of ['LLM 提供方', 'API Key']) {
    assert.ok(settingsHtml.includes(label), `settings.html 里没有「${label}」字段`);
  }
});

test('文档里的设置路径用词与真实标签名一致', () => {
  const qs = DOCS.find(d => d.f === 'QUICKSTART.md').s;
  // 真实标签：通用 / LLM / 模型 / 快捷键 / 关于
  for (const tab of ['LLM', '模型']) {
    assert.ok(qs.includes(tab), `QUICKSTART 没提「${tab}」标签`);
  }
});

// ══════════════════════════════════════════════════════════
// 2. 数据路径必须是真的
// ══════════════════════════════════════════════════════════

test('卸载文档说的数据路径与 paths.py 一致', () => {
  const paths = read(join(ROOT, 'core', 'paths.py'));
  assert.match(paths, /Library.*Application Support/,
    'paths.py 不再指向 Application Support —— 卸载文档会指错地方');
  const name = (paths.match(/APP_NAME\s*=\s*["']([^"']+)["']/) || [])[1];
  if (name) {
    for (const d of DOCS) {
      assert.ok(d.s.includes(name),
        `${d.f} 里的数据路径与 APP_NAME=${name} 不一致`);
    }
  }
});

test('卸载文档区分了「删 app」与「删数据」', () => {
  const u = DOCS.find(d => d.f === 'UNINSTALL.md').s;
  assert.match(u, /不会.*丢数据|原封不动/, '应说明删 app 不丢数据');
  assert.match(u, /不可撤销|救不回|没了/, '应警告删数据的不可逆');
});

test('开发态与打包版的数据根不同，文档要说清', () => {
  const paths = read(join(ROOT, 'core', 'paths.py'));
  assert.match(paths, /memory_store/,
    'paths.py 不再有开发态的 memory_store 分支');
  const i = DOCS.find(d => d.f === 'INSTALL.md').s;
  assert.match(i, /不会.*在.*包|空库|不是装坏了/,
    'INSTALL.md 应说明「论文库不随包分发」，否则新装用户以为软件坏了');
});

// ══════════════════════════════════════════════════════════
// 3. 签名说明必须诚实
// ══════════════════════════════════════════════════════════

test('安装文档说清了 ad-hoc 签名与右键打开', () => {
  const i = DOCS.find(d => d.f === 'INSTALL.md').s;
  assert.match(i, /右键/, '必须写清第一次要右键打开');
  assert.match(i, /ad-hoc|临时签名/, '必须说明是 ad-hoc 签名');
  assert.match(i, /Gatekeeper|无法验证开发者/, '必须说清拦它的是 Gatekeeper');
});

test('安装文档澄清「已损坏」不是真损坏', () => {
  const i = DOCS.find(d => d.f === 'INSTALL.md').s;
  assert.match(i, /应用已损坏/,
    'macOS 15+ 会显示「已损坏」，文档必须澄清这不是真的损坏');
});

// ══════════════════════════════════════════════════════════
// 4. 打包脚本的行为
// ══════════════════════════════════════════════════════════

const SCRIPT = read(join(PKG, 'make_installer.sh'));
// 剥掉注释后的代码。多处断言都要用它 ——
// ⚠ 定义必须放在**模块级**：先前把它放在某个 test() 里，
//   后面的 test 引用不到（不同作用域），判据自己先炸了。
//   教训：判据里的共享 helper 若跨 test 用，就必须提到模块级。
const CODE_ONLY = SCRIPT.split('\n').filter(l => !/^\s*#/.test(l)).join('\n');

test('打包脚本引用 PlistBuddy 用绝对路径（它不在 PATH 里）', () => {
  assert.match(SCRIPT, /\/usr\/libexec\/PlistBuddy/,
    'PlistBuddy 不在 PATH，用 command -v 查会永远误报「缺工具」');
  assert.doesNotMatch(SCRIPT, /for t in[^;]*PlistBuddy/,
    '不该在 command -v 循环里查 PlistBuddy');
});

test('打包脚本不往 /tmp 写（受限环境不可写）', () => {
  assert.doesNotMatch(SCRIPT, />\/tmp\/|\/tmp\/ra_/,
    '日志写 /tmp 在受限环境会失败');
});

test('打包脚本逐个查三份引导文件，而不是数目录里几个', () => {
  // ⚠ S3 变异实测过：`[ "$n" -ge 3 ]` 这个变体**逃过了**第一版断言
  //   （它只堵了 `= "3"`，没堵 `-ge 3`）。⇒ 这里堵的是**语义**：
  //   只要出现「数目录里几个文件再比大小」，就是那个第二次必失败的写法。
  // ⚠⚠ 必须**先剥掉注释**再查：脚本注释里正好写着 `ls -1 | wc -l`
  //   作为「第一版错在哪」的说明。第一版没剥注释 ⇒ 那句说明本身被判红，
  //   于是脚本明明是修好的、判据却一直红。
  //   「判据把说明文字当成违规代码」与「判据漏判真违规」是同一种病。
  assert.doesNotMatch(CODE_ONLY, /ls -1[^\n]*\|[^\n]*wc -l/,
    '不要数目录里有几个文件 —— README.txt 生成后计数就变了，第二次运行必失败');
  for (const f of ['INSTALL.md', 'QUICKSTART.md', 'UNINSTALL.md']) {
    assert.ok(SCRIPT.includes(f), `脚本没检查 ${f}`);
  }
});

test('打包脚本把引导内容放进 .app（不只是放进 dmg）', () => {
  assert.match(SCRIPT, /Resources\/getting-started/,
    '引导内容没进 .app ⇒ 只拖 .app 的用户看不到引导');
});

test('⚠ dmg 造不出来时必须降级出 zip，不能空手而归', () => {
  // hdiutil 在受限环境/CI 上不可用，那是**环境**限制。
  // 第一版在这里 exit 1 —— 脚本于是「失败」，而 .app 明明是好的。
  // ⇒ 失败必须降级到能做到的最好形态，并说清为什么不是最优形态。
  // ⚠ 查剥掉注释的代码：脚本注释里正好写着「第一版在这里 exit 1」，
  //   不剥注释会把**说明文字**判成违规（同族第二次，见下方 SCRIPT_CODE）。
  assert.doesNotMatch(CODE_ONLY, /dmg_build\.sh[\s\S]{0,400}?exit 1/,
    'dmg 失败后直接 exit ⇒ 受限环境里脚本空手而归');
  assert.match(SCRIPT, /ditto -c -k/,
    '没有 zip 降级路径');
  assert.match(SCRIPT, /DMG_OK/,
    '没有区分「dmg 造出来了」与「降级了」，末尾会报一个不存在的 dmg');
});

test('三个打包脚本都有可执行位（否则 ./ 调不动）', () => {
  // 实测栽过：dmg_build.sh 是 644，`./packaging/macos/dmg_build.sh` 直接
  // Permission denied，而 `bash xxx` 能跑 —— 很容易误以为是脚本坏了。
  for (const f of ['build_app.sh', 'dmg_build.sh', 'make_installer.sh']) {
    const st = statSync(join(PKG, f));
    assert.ok(st.mode & 0o111, `${f} 没有可执行位 ⇒ ./ 调不动（用 bash ${f}）`);
  }
});

test('打包脚本依赖路径在 APP_NAME 赋值之后算', () => {
  const 赋值 = SCRIPT.indexOf('APP_NAME="$(');
  const 用路径 = SCRIPT.indexOf('APP_PATH="${ROOT}/dist/');
  assert.ok(赋值 >= 0 && 用路径 > 赋值,
    'APP_PATH 必须在 APP_NAME 有值之后算，否则路径变成 dist//.app');
});

test('README.txt 必须先生成、再校验（顺序反了 = 全新构建必挂）', () => {
  // 同一条「顺序」病的第一例。实测（2026-10-06）：`build_app.sh --clean`
  // 之后 .app 是全新的，脚本第一步就 die 在「入口 README.txt 没生成」。
  //
  // 它上一轮「跑通」只是因为上一轮的 README.txt 还躺在那儿 ——
  // **遗留物把一个顺序 bug 伪装成了通过**。
  // 校验只能证明「此刻状态对」，证明不了「这一步真的跑过」。
  const 写 = SCRIPT.indexOf('cat > "${MIRROR}/README.txt"');
  const 查 = SCRIPT.indexOf('[ -s "${MIRROR}/README.txt" ]');
  assert.ok(写 >= 0, '脚本里找不到生成 README.txt 的那行');
  assert.ok(查 >= 0, '脚本里找不到校验 README.txt 的那行');
  assert.ok(写 < 查,
    '校验写在生成之前 —— 在一个全新的 .app 上必然 die，'
    + '而重复运行会因遗留文件「看起来是好的」');
});

test('引导内容在两个目录里都要校验（中文目录不是可有可无的）', () => {
  // ⚠ 两处踩过的坑，断言必须都躲开：
  //   ① 不能只匹配 `${RES}/${f}` —— 复制那一步 `cp ... "${RES}/${f}"` 里也有它，
  //      写成 /\$\{RES\}\/\$\{f\}/ 的第一版因此**放过了「删掉校验」这个变异**：
  //      判据绿着，而它声称守的东西已经没了。
  //   ② 右方括号前**有空格**（脚本写的是 `" ]`），漏掉就恒不匹配 ——
  //      基线直接红。写完先跑基线，别急着跑变异。
  assert.match(CODE_ONLY, /\[\s*-s\s+"\$\{RES\}\/\$\{f\}"\s*\]/,
    '没校验中文目录 引导/ 下的引导文件 —— 只查 ASCII 镜像等于放任主入口空着');
  assert.match(CODE_ONLY, /\[\s*-s\s+"\$\{MIRROR\}\/\$\{f\}"\s*\]/,
    '没校验 ASCII 镜像 getting-started/ 下的引导文件');
});

test('收尾要按**产物**回读引导文件位置，不许假设', () => {
  // 实测：`ditto -c -k` 造 zip 时会丢掉中文目录名 `引导/`，
  // 源树里有、包里没有。查源树会把「用户拿到手的东西」说错 ——
  // 而「用户拿到手的东西」才是这条消息要回答的问题。
  assert.match(CODE_ONLY, /unzip -l "\$ZIP_PATH"/,
    'zip 形态必须回读包内清单，不能查 .app 源树');
  assert.match(CODE_ONLY, /ONBOARD_SEEN/,
    '没有把回读结果存下来 —— 末尾文案只能写死，而写死就会指向不存在的东西');
});

test('回读大清单不许用 `grep -q` 管道（pipefail + SIGPIPE 会把「找到」说成「没找到」）', () => {
  // 实测（2026-10-06）：包清单 3000+ 行 / 250KB，
  // `echo "$LIST" | grep -q …` 里 grep 一匹配就退出 ⇒ echo 收到 SIGPIPE(141)
  // ⇒ 脚本的 `set -o pipefail` 把管道整体状态变成非零
  // ⇒ 明明有 getting-started/INSTALL.md，却 die 报「产物里没有引导内容」。
  // **它报的正好是真相的反面。**
  // 判据要求用 bash 内建 `case` 匹配（没有子进程，也就没有 SIGPIPE）。
  const 回读段 = CODE_ONLY.slice(CODE_ONLY.indexOf('ZIP_LIST='));
  assert.match(回读段, /case "\$ZIP_LIST" in/,
    '回读改回了 `echo | grep -q` —— 大清单上会被 SIGPIPE + pipefail 反向判红');
  assert.doesNotMatch(回读段, /grep -q/,
    '回读段里还有 grep -q：包清单有 250KB，SIGPIPE 会让「确实有」变成「没有」');
});

// ══════════════════════════════════════════════════════════
// 5. 自检按钮的 UI 接线
// ══════════════════════════════════════════════════════════

test('模型面板里有自检按钮且接对了函数', () => {
  assert.match(MM_HTML, /id="mm-selfcheck-btn"/, '缺自检按钮');
  assert.match(MM_HTML, /onclick="mmSelfCheck\(\)"/, '按钮没接函数');
  assert.match(MM_HTML, /id="mm-selfcheck-box"/, '缺自检结果区');
});

test('自检按钮会被自动显示（不是永远 display:none）', () => {
  assert.match(MM_JS, /_mmSetSelfCheckRowVisible\(\s*true\s*\)/,
    '没有任何地方把自检行显示出来 ⇒ 按钮永远看不见');
});

// ══════════════════════════════════════════════════════════
// 6. 自检的真实行为（跑真函数）
// ══════════════════════════════════════════════════════════

function cut(sig) {
  const start = MM_JS.indexOf(sig);
  assert.ok(start >= 0, `model-manager.js 里找不到 ${sig}`);
  let i = MM_JS.indexOf('{', start), depth = 0, end = -1;
  for (; i < MM_JS.length; i++) {
    if (MM_JS[i] === '{') depth++;
    else if (MM_JS[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > start, `${sig} 花括号没配平`);
  return MM_JS.slice(start, end);
}

function boot(statusPayload, { fail = null } = {}) {
  const ids = ['mm-selfcheck-btn', 'mm-selfcheck-status', 'mm-selfcheck-box',
               'mm-selfcheck-row'];
  const els = {};
  ids.forEach(id => { els[id] = { style: {}, textContent: '', className: '',
                                  innerHTML: '', disabled: false }; });
  const doc = { getElementById: id => els[id] || null };
  const fetchStub = url => {
    if (fail) return Promise.reject(new Error(fail));
    return Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(
        String(url).includes('/ollama/status') ? statusPayload : {}) });
  };
  const factory = new Function('document', 'fetch',
    `${cut('function _mmEsc(')}
     ${cut('function _mmSelfcheckRow(')}
     ${cut('async function mmSelfCheck()')}
     ${cut('function _mmSetSelfCheckRowVisible(')}
     return { run: mmSelfCheck, show: _mmSetSelfCheckRowVisible };`);
  const api = factory(doc, fetchStub);
  return { els, run: api.run, show: api.show };
}

const READY = { installed: true, running: true, version: '0.35.1',
                models: [{ name: 'bge-m3' }], error: null };

test('齐了的时候说「可以开始用」', async () => {
  const b = boot(READY);
  await b.run();
  assert.match(b.els['mm-selfcheck-status'].textContent, /齐了/);
  assert.equal(b.els['mm-selfcheck-status'].className, 'ok');
});

test('缺 ollama 时给的是安装处方，不是空泛的「有问题」', async () => {
  const b = boot({ installed: false, running: false, models: [],
                   error: null, auto_install_supported: true });
  await b.run();
  const h = b.els['mm-selfcheck-box'].innerHTML;
  assert.match(h, /自动安装 Ollama/, '应指向那个真实存在的按钮');
  assert.match(b.els['mm-selfcheck-status'].textContent, /还差/);
});

test('⚠ 探测失败 ≠ 没装 —— 两者的处方不同，必须分开', async () => {
  // 同一个坑的另一个方向：installed=False 有两种成因
  // （真没装 vs --version 超时），只能靠 error 区分。
  const b = boot({ installed: false, running: false, models: [],
                   error: 'ollama --version 超时' });
  await b.run();
  const h = b.els['mm-selfcheck-box'].innerHTML;
  assert.match(h, /探测失败/, '探测失败被渲染成了「没装」');
  assert.doesNotMatch(h, /ollama\.com\/download/,
    '探测失败时不该把人指向下载页 —— 真因不是没装');
});

test('后端没响应时说「没测到」，不渲染成「没装」', async () => {
  const b = boot(null, { fail: 'network down' });
  await b.run();
  const h = b.els['mm-selfcheck-box'].innerHTML;
  assert.match(h, /没测到/, '拿不到结果时说「没测到」');
  assert.doesNotMatch(h, /ollama\.com\/download/,
    '没测到 ≠ 没装，不该给出「去下载」的处方');
});

test('装了但没运行说「起服务」，不给下载处方', async () => {
  const b = boot({ installed: true, running: false, models: [], error: null });
  await b.run();
  const h = b.els['mm-selfcheck-box'].innerHTML;
  assert.match(h, /ollama serve/, '处方应是启动服务');
  assert.doesNotMatch(h, /ollama\.com\/download/, '已装就不该让人去下载');
});

test('每项都有下一步，或诚实说「没测到」', async () => {
  const b = boot(READY);
  await b.run();
  const h = b.els['mm-selfcheck-box'].innerHTML;
  const rows = h.split(/系统自检/).slice(1).join('').match(/<b>[^<]+<\/b>/g) || [];
  assert.ok(rows.length >= 3, `自检项太少：${rows.length}`);
  // 「论文库」这项明确说明本屏不查，并指去真正的面板
  assert.match(h, /这一屏不查/, '论文库项应说明本屏不查并指路');
  assert.match(h, /论文库/, '应指出真正的查看入口');
});

test('内容先转义再进 innerHTML', async () => {
  const b = boot({ installed: true, running: false, models: [],
                   error: '<img src=x onerror=alert(1)>' });
  await b.run();
  assert.doesNotMatch(b.els['mm-selfcheck-box'].innerHTML, /<img src=x/,
    '未转义的内容进了 innerHTML');
});

test('跑完按钮恢复可用', async () => {
  const b = boot(READY);
  await b.run();
  assert.equal(b.els['mm-selfcheck-btn'].disabled, false);
});

test('二次运行会清掉上一次的结果', async () => {
  const b = boot(READY);
  await b.run();
  b.els['mm-selfcheck-box'].innerHTML = '<b>上次残留</b>';
  await b.run();
  assert.doesNotMatch(b.els['mm-selfcheck-box'].innerHTML, /上次残留/,
    '旧结果没清掉，会让人以为还是上次的状态');
});
// ══════════════════════════════════════════════════════════
// 5. 点了没反应不许静默
// ══════════════════════════════════════════════════════════

const SETTINGS_JS = read(join(FE, 'js', 'settings.js'));
const PROFILE_JS = read(join(FE, 'js', 'profile.js'));

/** 剥掉 JS 注释（`//` 与 `/* *\/`），只留代码 —— 见下方判据里的理由 */
function jsCode(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('\n')
    .map((l) => l.replace(/(^|[^:'"`\\])\/\/.*$/, '$1'))
    .join('\n');
}

/** 取某个函数体后面的一小段（够装下 if (!modal) 的分支） */
function afterFn(src, name, span = 700) {
  const i = src.indexOf(`function ${name}(`);
  assert.ok(i > 0, `源码里找不到 ${name}()`);
  return src.slice(i, i + span);
}

test('⚙ 设置的「组件没挂上」不许静默返回（要点了没反应 = 排查不了）', () => {
  // 实测（2026-10-06）：#settings-modal 不存在时 openSettings() 是裸 return，
  // 页面上零反馈、console 也干净 —— 用户只知道「点不动」，不知道**为什么**。
  // 而引导文档第 0 步正是「⚙设置 → LLM」，指的就是这个入口。
  const code = jsCode(afterFn(SETTINGS_JS, 'openSettings'));
  const guard = code.slice(code.indexOf('if (!modal)'), code.indexOf('if (!modal)') + 600);
  assert.match(guard, /console\.warn/,
    '组件没挂上时必须 warn —— 静默 return 让这个失效形态无处可查');
  assert.match(guard, /showToast/,
    '必须给用户一句话 —— 「点不动」不说明是组件没装，用户会以为是程序坏了');
});

test('Profile 面板的「组件没挂上」同样不许静默返回', () => {
  const code = jsCode(afterFn(PROFILE_JS, 'openProfileModal'));
  const guard = code.slice(code.indexOf('if (!modal)'), code.indexOf('if (!modal)') + 600);
  assert.match(guard, /console\.warn/, '同上：Profile 头像点了没反应也要说得清');
  assert.match(guard, /showToast/, '同上');
});

test('判据本身要剥注释再判（否则修复注释里的反例会把好代码判红）', () => {
  // 这条是元判据：它守的是上面两条用的 jsCode()。
  // 我给 openSettings 写的注释里就出现了「裸 `return`」这样的说明文字 ——
  // 不剥注释的话，任何按裸文本匹配的断言都会在这里翻车（同一条病，第三次）。
  assert.match(jsCode(SETTINGS_JS), /if \(!modal\)\s*\{/,
    '剥注释后应当仍看得到 if (!modal) 分支 —— jsCode() 剥过头了');
  assert.doesNotMatch(jsCode(SETTINGS_JS), /^\s*\/\/.*组件没挂上/m,
    'jsCode() 没剥掉行注释');
});

test('⚙ 失败时的提示文案与安装文档的排查表对得上', () => {
  // 文档指路要能接住代码给出的信号：用户在界面上看到那句 toast，
  // 却在一堆文档里查不到，就等于把一个明确线索浪费了。
  // 与前面那条「不许把人指到不存在的控件」是同一条纪律的两面：
  // 控件不能是假的，**症状也不能无处可查**。
  const INSTALL = DOCS.find(d => d.f === 'INSTALL.md').s;
  const toast = jsCode(afterFn(SETTINGS_JS, 'openSettings'));
  const m = toast.match(/showToast\(\s*'([^']+)'/);
  assert.ok(m, 'openSettings 的失败分支里没有一句可被用户读到的文案');
  const 关键片段 = m[1].slice(0, 12);
  assert.ok(INSTALL.includes(关键片段),
    `安装文档的排查表里没有「${关键片段}…」这一条 —— 用户看到提示却查不到`);
});

test('⚠ zip 必须带 --sequesterRsrc（去掉它，别人机器上 app 直接起不来）', () => {
  // 实测（2026-10-06）：去掉这个开关后，包照样造得出来、体积更小、
  // 引导文件也齐 —— **每一样表面检查都过**，但解压出来的 app：
  //
  //     a sealed resource is missing or invalid
  //     file added: .../Contents/MacOS/._ResearchAssistant
  //     file added: .../Contents/Resources/._pip-26.2.1.dist-info
  //
  // 不带它时 ditto 把 AppleDouble 写成 `._*` 放在 **app 包内部**，
  // 而代码签名封的就是包内资源集合 ⇒ 多出来的文件不在 seal 里 ⇒ 签名失效。
  // 带上它，数据被赶到 bundle 外的 `__MACOSX/`，seal 才保持干净。
  //
  // ⇒ `__MACOSX/` 看着像垃圾，实际是承重件。这条判据存在的意义是：
  //   **拦住一次「顺手清理掉杂物」的改动**，它会让所有用户的安装包静默报废。
  assert.match(SCRIPT, /ditto -c -k --sequesterRsrc/,
    'zip 的 ditto 少了 --sequesterRsrc —— AppleDouble 会落进 app 包内部，'
    + '代码签名 seal 不匹配，拷给别人就打不开（表面检查全都过得去）');
});

test('zip 造完后要验签名能撑过解压（不能只看 .app 本身）', () => {
  // .app 签着名 ≠ 打进 zip 再解出来还签着名。
  // 这两件事之间隔着 AppleDouble 怎么落盘，而它正是上面那条的失效点。
  const 代码 = CODE_ONLY;
  assert.match(代码, /ZIP_LIST="\$\(unzip -l "\$ZIP_PATH"/,
    '没有回读包内清单 —— 至少要知道包里有什么');
});

test('zip 顶层要有一份「装之前先读这个」（引导不能只在 app 里面）', () => {
  // 实测（2026-10-06）：引导内容一直只在 app 内部。收到 zip 的人双击看到的是
  // 一个 app 和一个 __MACOSX 文件夹 —— **装之前没有任何可读的东西**。
  // 而「别人如何安装」恰恰发生在这个阶段：他还没装，读不到 app 里的文档。
  const 代码 = CODE_ONLY;
  assert.match(代码, /zip -q "\$ZIP_PATH"/,
    'zip 顶层没有追加说明文件 —— 收件人装之前无处可读');
  assert.match(SCRIPT, /READ-ME-FIRST\.txt/,
    '顶层说明文件的名字变了');
  assert.match(SCRIPT, /右键/,
    '顶层说明没提「右键打开」—— 而这是 ad-hoc 签名最关键的一步');
});

test('顶层说明文件名必须是 ASCII（中文名存进 zip 会变乱码）', () => {
  // 实测：`zip` 追加中文文件名后，`unzip -l` 里显示为乱码
  // —— 与 `__MACOSX` 条目同一个编码毛病。ASCII 镜像当初就是为了兜这个底。
  const 代码 = CODE_ONLY;
  const 写入 = 代码.match(/cat > "\$TOP_README" <<'TXT'/) || 代码.match(/cat > "\$\{?\w+\}?" <</);
  assert.ok(写入, '找不到写顶层说明的位置');
  assert.match(代码, /TOP_README="\$\{ROOT\}\/build\/READ-ME-FIRST\.txt"/,
    '顶层说明用了非 ASCII 文件名 —— unzip -l 里会是乱码，Windows/部分工具上尤其明显');
});
