/**
 * app/frontend/tests/papers_bib_export.test.mjs
 *
 * 论文库导出 BibTeX 的前端入口。
 *
 * 最要紧的一条是**筛选维度必须与列表端点一致**：筛了 Nature 却导出整库，
 * 是最难发现的一种错（用户要等到写参考文献才发现）。
 *
 * ## ⚠ 2026-10-03 判据重指（不是削弱）
 * 原来比对 `bibQuery` 与 `listQuery` 源码里 `qsAdd(parts, 'x')` 的**参数名集合**。
 * 那天实测到：同一份 8 维清单在仓库里**手写了三遍**（`listQuery` / `bibQuery` /
 * `hasFilters`），`hasFilters` 那遍只抄了 4 个 ⇒ 按 task/method/ptype/venue
 * 筛选后 0 命中，界面写「论文库里没有论文」并让用户去导入 DPR 库。
 * 「抄三遍然后互相比对」这个结构本身就是病灶：比对能挡住**两边不一致**，
 * 挡不住**两边一起错**。
 *
 * 改法：两条 query 构造都改为调用同一个 `addFilterParams(parts, s)`，
 * 维度清单只有 `FILTER_DIMS` 一份。本文件的判据随之从「比对两份手写清单」
 * 换成**更强**的两条：
 *   ① 两条构造**都**必须走 `addFilterParams`（不一致变成结构上不可能，
 *      而不只是「当前恰好相等」）
 *   ② `addFilterParams` 里的 key 必须是 `s[FILTER_DIMS[i]]` 同一个键
 *      （维度张冠李戴在这里不可能发生）
 *   ③ `FILTER_DIMS` 必须真的含满 8 个维度
 * 行为侧的对照（真执行 papers.js 后逐字比对两条 query 串）在
 * `papers_empty_state_truth.test.mjs`，两边都要在。
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(join(HERE, '..', 'js/papers.js'), 'utf8');

function sliceFn(name, nextName) {
  const i = SRC.indexOf(`function ${name}(`);
  assert.ok(i >= 0, `找不到 ${name}`);
  const j0 = SRC.indexOf(`function ${nextName}(`, i);
  assert.ok(j0 > i, `找不到 ${name} 之后的 ${nextName}`);
  // `async function foo(` 里 `function foo(` 从 "async " 之后开始匹配，
  // 直接切会把半个词留在片段尾巴里 → new Function 报 "async is not defined"
  const lineStart = SRC.lastIndexOf('\n', j0) + 1;
  const j = SRC.slice(lineStart, j0).trim() === '' ? j0 : lineStart;
  return SRC.slice(i, j);
}

/**
 * 只取**一个函数**的函数体：到下一个**同级**（两格缩进）声明为止。
 *
 * 为什么不能用 `sliceFn(name, 某个远处的函数)`：
 * 那种切法取的是「两个函数名之间的**全部**内容」。papers.js 里
 * `exportBibtex` 与 `onPanelInput` 之间隔着两千多行，
 * 任何人往中间插一个函数，那几条断言的语义就变了 ——
 * 2026-10-03 加摘录面板时 `saveExcerpt` 正好落在里面，
 * 它的一句 `_lib.excerptSaved = '已保存'` 就把
 * 「浏览器路径不说『已保存』」那条判据顶红了。
 * 判据被别人的无关改动顶红 ⇒ 判据钉的不是它想钉的东西。
 */
function sliceOneFn(name) {
  const i = SRC.indexOf(`function ${name}(`);
  assert.ok(i >= 0, `找不到 ${name}`);
  // 同级声明：行首两个空格 + (async )function
  const re = /\n  (?:async )?function /g;
  re.lastIndex = i + 1;
  const m = re.exec(SRC);
  assert.ok(m, `${name} 后面找不到同级函数声明`);
  return SRC.slice(i, m.index);
}

/** 从源码里取 `var FILTER_DIMS = [...]` 的字面量（判据不许自己抄一份维度）。 */
function filterDims() {
  const m = SRC.match(/var FILTER_DIMS = (\[[^\]]*\]);/);
  assert.ok(m, '找不到 FILTER_DIMS（papers.js 结构变了？）');
  return new Function('return ' + m[1])();
}

/** 剥掉注释（块注释 + 行注释）—— 判据要看**代码**，不看注释里的话。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:'"\\])\/\/[^\n]*/g, '$1');
}

// ── ★ 筛选维度必须与列表一致 ────────────────────────────────────

test('★ 导出与列表必须走同一份筛选维度清单（结构上不可能不一致）', () => {
  // 原来这里是「比对两份手写清单的参数名集合」。两份一起错时照样通过 ——
  // hasFilters 漏 4 个维度那次就是**两边同时存在、互相一致**的。
  // 现在改成：两条构造都必须调用 addFilterParams，不一致就没有发生路径。
  const list = sliceFn('listQuery', 'listUrl');
  const bib = sliceFn('bibQuery', 'exportBibtex');
  assert.match(list, /addFilterParams\(parts,\s*s\)/,
    'listQuery 又开始自己手写筛选维度了：\n' + list.slice(0, 300));
  assert.match(bib, /addFilterParams\(parts,\s*s\)/,
    'bibQuery 又开始自己手写筛选维度了（少一个就会导出错的一批）：\n' + bib.slice(0, 300));
  for (const fn of ['listQuery', 'bibQuery']) {
    const body = sliceFn(fn, fn === 'listQuery' ? 'listUrl' : 'exportBibtex');
    assert.doesNotMatch(body, /qsAdd\(parts,\s*'(q|year|category|source|task|method|ptype|venue)'/,
      `${fn} 里出现了手写的筛选维度 —— 清单只能有 FILTER_DIMS 一份`);
  }
});

test('★ FILTER_DIMS 必须含住那八个维度（不许被换掉）', () => {
  // ⚖⚠ **2026-10-21 第十八轮更正**：这一条原来写的是「必须含满**八个**维度」
  //   （硬编码一份 8 个名字的清单）⇒ ⇒ 产品每加一维它就红一次：
  //   2026-10-20 加了 `body_grade`（正文档），又加了 `added`（按天筛）
  //   ⇒ 清单现在**十个** ⇒ 判据红的是**尺子过期**，不是产品坏了。
  //
  // ⚖ 改成「**必须含住**那八个」⇒ 守住的是原来那条性质（**不许被换掉**），
  //   而**允许新增**（新增一维是产品该做的事，不该逼着判据一起改）。
  //   ⚠ 依然**不**在这里手写一份完整清单 —— 那是「两份手写清单」那一族坑
  //   （两边一起错时照样通过）；「每个维度都用同名键」由下面那条判据守。
  const dims = filterDims();
  const required = ['category', 'method', 'ptype', 'q', 'source', 'task', 'venue', 'year'];
  const missing = required.filter((d) => !dims.includes(d));
  assert.deepStrictEqual(missing, [],
    `维度清单少了：${JSON.stringify(missing)}（现有：${JSON.stringify(dims)}）`);
});

test('★ 导出绝不把分页参数带过去（否则只导了当前这一页）', () => {
  // 判据跟着形态走：分页参数现在只可能从 addFilterParams 漏进来，
  // 所以量的是那个共享出口 —— 两条构造都走它，量它一个就够两个。
  const af = sliceFn('addFilterParams', 'effectiveSort');   // 下一个具名函数，别切宽
  for (const bad of ['limit', 'offset', 'sort']) {
    assert.doesNotMatch(af, new RegExp(`'${bad}'`),
      `共享的筛选出口里出现了 ${bad} —— 列表与导出都会带上分页/排序参数`);
  }
  const bib = sliceFn('bibQuery', 'exportBibtex');
  for (const bad of ['limit', 'offset', 'sort']) {
    assert.doesNotMatch(bib, new RegExp(`qsAdd\\(parts,\\s*'${bad}'`),
      `导出带了 ${bad} —— 用户导出的是整个筛选结果，不是当前页`);
  }
});

test('★ 每个维度都真的用了 state 上的同名键（维度张冠李戴）', () => {
  // 原来对 bibQuery 逐个查 `qsAdd(parts, 'x', s.x)`。现在那条路被
  // `qsAdd(parts, FILTER_DIMS[i], s[FILTER_DIMS[i]])` 取代 ——
  // 同一个键用了两次，张冠李戴在结构上不再可能。
  const af = sliceFn('addFilterParams', 'effectiveSort');
  // ⚖⚠ **2026-10-21 第十八轮更正**：这一段要**剥掉注释**再看 ——
  //   `sliceFn` 切出来的那一截连着下一个函数的 docstring，
  //   而 docstring 里有一句「原来 `sortTouched` 一旦为真就原样返回 `s.sort`」
  //   ⇒ ⇒ `/s\.[a-z]/` 匹配到的是**注释里的话**，不是代码 ⇒ ⇒ 假红。
  //   ⇒ 判据要看**代码**（注释里写什么跟「有没有手写清单」无关）。
  const afCode = stripComments(af);
  assert.match(afCode, /qsAdd\(parts,\s*FILTER_DIMS\[i\],\s*s\[FILTER_DIMS\[i\]\]\)/,
    '共享出口里不是「同一个键写两次」：\n' + afCode.slice(0, 300));
  assert.doesNotMatch(afCode, /s\.[a-z]/,
    '共享出口里又出现了写死的 s.xxx —— 那就是手写清单的开始：\n' + afCode.slice(0, 300));
});

// ── 端点与措辞 ──────────────────────────────────────────────────

test('端点路径与查询拼接正确', () => {
  const fn = sliceOneFn('exportBibtex');
  assert.match(fn, /'\/api\/papers\/export\.bib'/,
    '端点路径写错 ⇒ 点了 404');
  assert.match(fn, /var q = bibQuery\(_lib\)/,
    '必须用 bibQuery(_lib)，不是自己现拼 —— 那是分叉的起点');
});

test('★ 端点没回 ok 就当失败', () => {
  const fn = sliceOneFn('exportBibtex');
  assert.match(fn, /payload\.status !== 'ok' \|\| typeof payload\.content !== 'string'/,
    '必须同时看 status 和 content；只有 status 时空内容会被当成成功');
  assert.match(fn, /导出失败：/, '失败要有提示');
});

test('★ 截断时必须说清「只导了 N/M 篇」', () => {
  // ⚠ 2026-10-03：这段措辞从 `exportBibtex` 内联**搬到了 `exportHeadText(payload)`**。
  //   搬的理由不是"让测试变绿"：`exportBibtex` 依赖 fetch / toast / pywebview，
  //   没法单测，而这段恰恰是义务最重的地方。抽成纯函数后
  //   `papers_zh_bridge.test.mjs` 能**真跑**它并比对输出串。
  //
  //   ⚠ 搬的时候**不许把义务改弱**，所以这里四条断言一条没减，
  //     还加了一条"exportBibtex 真的在调它"（否则抽出来就成摆设）。
  //     任何时候有人把 head 又变回内联拼，这里先红。
  const fn = sliceOneFn('exportBibtex');
  assert.match(fn, /exportHeadText\(\s*payload\s*\)/,
    'exportBibtex 没有把措辞交给 exportHeadText —— 抽出来的纯函数成了摆设，' +
    '或者有人把内联拼法又搬回来了');
  const head = sliceFn('exportHeadText', 'exportBibtex');
  assert.match(head, /p\.truncated|truncated/);
  assert.match(head, /超出上限只导了这些/,
    '不说的后果：用户拿着一份不完整的 .bib 去写论文，写完才发现少了几篇');
  assert.match(head, /p\.total|total/);
});

test('★ 截断措辞真跑出来是「只导了 N/M 篇」（行为，不是源码形状）', () => {
  // 上一条是源码形状断言，它挡不住"改了个变量名还对得上"。
  // 这条把 exportHeadText 的产品源码抽出来真跑一遍，比对输出。
  const src = sliceFn('exportHeadText', 'exportBibtex')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
  const call = new Function('payload', `return (${src})(payload);`);
  const out = call({ count: 5, total: 38, truncated: true });
  assert.match(out, /5 篇/);
  assert.match(out, /共 38 篇/);
  assert.match(out, /超出上限只导了这些/);
  // 不截断时**不许**出现截断措辞（判据写两半）
  assert.doesNotMatch(call({ count: 5, total: 5, truncated: false }),
    /超出上限/, '没截断却说截断了 = 谎报');
});

test('★ 0 篇时明说，不产出空文件', () => {
  const fn = sliceOneFn('exportBibtex');
  assert.match(fn, /if \(!payload\.count\)/);
  assert.match(fn, /0 篇，没有可导出的/);
});

test('★ 浏览器路径不说「已保存」', () => {
  const fn = sliceOneFn('exportBibtex');
  const i = fn.indexOf('createObjectURL');
  assert.ok(i > 0, '找不到浏览器下载分支');
  const tail = fn.slice(i);
  assert.doesNotMatch(tail, /已保存/, '<a download> 没有回执，说「已保存」是编的');
  assert.match(tail, /已交给浏览器/);
});

test('桌面路径要 ok + path 才敢说「已保存」', () => {
  const fn = sliceOneFn('exportBibtex');
  assert.match(fn, /r && r\.ok && r\.path/);
  assert.match(fn, /没能保存：/, '失败分支必须存在');
  assert.match(fn, /typeof bridge\.save_text_file === 'function'/,
    '旧版 bridge 没这个方法，不能直接调');
});

// ── 入口真的在界面上 ────────────────────────────────────────────

test('★ 工具条上有导出按钮，且委托接到了实现', () => {
  assert.match(SRC, /data-act="bib-export"/, '工具条上没有 bib-export 按钮');
  const click = SRC.slice(SRC.indexOf("if (a === 'import-toggle')"));
  assert.match(click, /if \(a === 'bib-export'\) \{ exportBibtex\(\); return; \}/,
    '委托里没接 —— 按钮点不动');
});

test('★ exportBibtex 不是死代码（切片能取到、且被委托引用）', () => {
  const n = (SRC.match(/function exportBibtex\(/g) || []).length;
  assert.strictEqual(n, 1, `exportBibtex 定义了 ${n} 次（同名后定义会覆盖先定义）`);
  assert.ok(SRC.includes('exportBibtex();'), '没人调用它 —— 死代码');
});
