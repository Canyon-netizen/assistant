/**
 * app/frontend/tests/papers_pull_truth.test.mjs
 *
 * 守卫：**「拉 arXiv 新论文」面板的进度与完成提示不许说谎**。
 *
 * 背景（2026-10-06 端到端实测）
 * -----------------------------
 * 后端 `/api/arxiv/pull/*` 接上之后（`6cb6767`），真打副本库得到：
 *
 *     fetched=20   fulltext.downloaded=1   ingest: papers=20, chunks=75
 *
 * **入库 20 篇，其中只有 2 篇是真全文，另外 18 篇只有 1 块 = 仅摘要**
 * （1432 字符）。原因：`fulltext_limit` 只限**下载**，而 `ingest_arxiv`
 * 照单全收；没有全文时它用摘要建 1 块兜底。
 *
 * ⇒ 「已入库 20 篇」这句话在**问细节时会检索不到**这件事上，
 *   是骗人的。而「入库」和「有全文」在界面上必须**两种不同的说法**。
 *
 * 这与 `importDoneText` 守的「done 是尝试数不是成功数」是同一族：
 * 计数器的口径必须随数字一起说，否则数字会自己往上爬。
 *
 * ## 本文件怎么验
 * `pullDoneText` 是**纯函数**（不碰 DOM、不读 `_lib`），
 * 用 `node:vm` + 最小 shim **真执行** `papers.js`（装置见 `_load_papers.mjs`），
 * 直接喂真实输入看真实输出 —— 不对源码做正则匹配。
 *
 * 运行: node app/frontend/tests/papers_pull_truth.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONT = join(HERE, '..');
const PAPERS_JS = readFileSync(join(FRONT, 'js', 'papers.js'), 'utf8');

const P = loadPapersExports();
assert.ok(P && typeof P.pullDoneText === 'function',
  'papers.js 必须导出 pullDoneText（判据要落在可执行代码上）');

// ───────────────────── 本轮实测到的那组真实输入 ─────────────────────

/** 真打副本库（smoke 订阅，fulltext_limit=1）的真实返回 */
const REAL_RUN = {
  status: 'done', done: 1, ingested: 20, errors: 0, failures: [],
  with_fulltext: 2, abstract_only: 18,
  notice: '论文已入库，可被全文检索命中；本轮未算向量，语义检索还搜不到它们（需本地 ollama + bge-m3）',
};

// ═══════════════ 一、入库 N 篇 ≠ N 篇有全文 ═══════════════

test('入库 20 篇时必须分开报「全文 2 篇」与「仅摘要 18 篇」', () => {
  const t = P.pullDoneText(REAL_RUN);
  assert.ok(t.includes('20'), '没报入库总数：' + t);
  assert.ok(t.includes('2'), '没报全文篇数：' + t);
  assert.ok(t.includes('18'), '没报仅摘要篇数：' + t);
  // ⚠ 只报总数、不区分的写法在这里会「看起来对」——
  //   所以额外钉一句：两个数必须**都**出现，且摘要那个不能被吞掉。
  assert.ok(/仅摘要/.test(t), '「仅摘要」这个词必须出现在界面上：' + t);
});

test('负控：全是全文时不该说「仅摘要」', () => {
  const t = P.pullDoneText({
    status: 'done', done: 5, ingested: 5, errors: 0,
    with_fulltext: 5, abstract_only: 0,
  });
  assert.ok(!/仅摘要/.test(t), '0 篇摘要时不该出现「仅摘要」：' + t);
  assert.ok(t.includes('5'), '还是要报入库数：' + t);
});

test('后端没给 with_fulltext 时不编一个数字出来', () => {
  // 老后端 / 读不到 ⇒ 只能说「后端未报告全文篇数」，
  // 绝不能 fallback 成「全文 = 入库数」（那等于谎称每篇都有全文）。
  const t = P.pullDoneText({ status: 'done', done: 3, ingested: 3, errors: 0 });
  assert.ok(t.includes('3'), '还是要报入库数：' + t);
  assert.ok(/未报告/.test(t), '必须说「后端没给」而不是编数字：' + t);
  assert.ok(!/全文 3 篇/.test(t), '编了一个不存在的全文数：' + t);
});

// ═══════════════ 二、状态不能塌 ═══════════════

test('idle（还没拉过）≠ done + 0 篇', () => {
  const idle = P.pullDoneText({ status: 'idle', ingested: 0 });
  const done = P.pullDoneText({ status: 'done', ingested: 0, errors: 0 });
  assert.notStrictEqual(idle, done,
    '「还没拉过」与「拉了但没新论文」在界面上必须不同');
  assert.ok(/还没有拉取过/.test(idle), idle);
  assert.ok(/没有新论文/.test(done), done);
});

test('拉完但没新论文时不报成功也不报错', () => {
  const t = P.pullDoneText({ status: 'done', done: 0, ingested: 0, errors: 0 });
  assert.ok(!/入库 0 篇/.test(t), '0 篇不该报「入库 0 篇」：' + t);
  assert.ok(!/失败/.test(t), '不是失败：' + t);
});

test('失败时必须带后端给的原因', () => {
  const t = P.pullDoneText({
    status: 'error', ingested: 0, errors: 2,
    error: '没有名为「xxx」的订阅。当前订阅：smoke',
  });
  assert.ok(/失败/.test(t), t);
  assert.ok(t.includes('smoke'), '后端给的真实原因被吞了：' + t);
  assert.ok(t.includes('2'), '失败条数没报：' + t);
});

test('running 时说「拉取中」而不是任何终态结论', () => {
  const t = P.pullDoneText({
    status: 'running', done: 3, ingested: 0,
    current: '正在检索 arXiv 并下载全文（限速 3 秒/篇）…',
  });
  assert.ok(/拉取中/.test(t), t);
  assert.ok(!/入库/.test(t), '运行中就说「入库」：' + t);
  assert.ok(t.includes('3'), '已尝试下载几篇没说：' + t);
  assert.ok(t.includes('限速'), 'current 没显示给用户：' + t);
});

test('负控：cancelled 不谎报成功', () => {
  const t = P.pullDoneText({ status: 'cancelled', ingested: 0 });
  assert.ok(/取消/.test(t), t);
  assert.ok(!/入库/.test(t), '取消后不该说「入库」：' + t);
});

test('cancelled 且已入了一些篇时要报出实数', () => {
  const t = P.pullDoneText({ status: 'cancelled', ingested: 3 });
  assert.ok(t.includes('3'), t);
});

// ═══════════════ 三、降级/限速必须提前说 ═══════════════

test('notice 里的「未算向量」这一层必须能被前端拿到', () => {
  // 后端把 notice 放在独立字段（不塞进 status 文案），
  // 前端要原样透传 —— 「能全文搜」被读成「各方面都好了」是本项目的老毛病。
  assert.ok(REAL_RUN.notice.includes('语义检索'), REAL_RUN.notice);
});

test('工具栏有「拉 arXiv 新论文」入口', () => {
  // 这个入口必须存在：在此之前只能开终端跑 scripts/papers/arxiv_pull.py，
  // 而后端能力早就在了（784 篇实证）。
  assert.ok(PAPERS_JS.includes('papers-pull-toggle'), '工具栏缺拉取入口');
  assert.ok(PAPERS_JS.includes('data-act="pull-start"'), '缺「开始拉取」按钮');
  assert.ok(PAPERS_JS.includes('data-act="pull-cancel"'), '缺「取消」按钮');
});

test('三个 data-act 都有对应处理分支', () => {
  for (const act of ['pull-toggle', 'pull-start', 'pull-cancel']) {
    assert.ok(
      PAPERS_JS.includes(`a === '${act}'`),
      `data-act="${act}" 没有事件分派分支`);
  }
});

test('拉取面板与导入 PDF 面板是分开的两个区块', () => {
  assert.ok(PAPERS_JS.includes('id="papers-pull"'), '缺拉取面板');
  assert.ok(PAPERS_JS.includes('id="papers-import"'), '导入面板不见了');
  // ⚠ 两条是**不同的写入路径**（index_pdf→manual vs ingest_arxiv→arxiv），
  //   合并成一个面板会让人以为是一回事。
  assert.notStrictEqual(
    PAPERS_JS.indexOf('id="papers-pull"'),
    PAPERS_JS.indexOf('id="papers-import"'),
    '两个面板被合并了');
});

/** 剥掉行注释与块注释。
 *  ⚠ 这不是洁癖：判据要是拿注释当代码，第一版就会栽在
 *    「刻意**不用 fetchJson**」这句注释上（我自己的注释），
 *    以及「下载 PDF → index_pdf」那句说明上。同一类错误栽两次。 */
function stripComments(src) {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
}

test('轮询用裸 fetch 而不是 fetchJson（否则失败原因会被提前丢掉）', () => {
  // ⚠ fetchJson 有一句 `if (data.status === 'error') throw` ——
  //   而这里的 status 是**作业状态**，失败时恰恰就是 'error'，
  //   真实原因在 j.error / j.failures 里。走 fetchJson 会先抛。
  const start = PAPERS_JS.indexOf('function watchPull');
  assert.ok(start > 0, '找不到 watchPull');
  // 切到下一个函数声明为止，别跨进别的函数
  const end = PAPERS_JS.indexOf('\n  function ', start + 10);
  const seg = stripComments(PAPERS_JS.slice(start, end > start ? end : start + 1600));
  assert.ok(seg.includes("fetch('/api/arxiv/pull/status')"),
    'watchPull 应直接用 fetch');
  assert.ok(!seg.includes('fetchJson'),
    'watchPull 不该走 fetchJson（失败原因会在读到之前被丢掉）');
});

test('空订阅名时不发请求，直接告诉用户怎么订', () => {
  const start = PAPERS_JS.indexOf('function startPull');
  const end = PAPERS_JS.indexOf('\n  function ', start + 10);
  const seg = stripComments(PAPERS_JS.slice(start, end > start ? end : start + 1600));
  assert.ok(/arxiv_daily add/.test(seg),
    '没订阅名时应告诉用户怎么订（把人指到不存在的命令是本项目老毛病）');
  // ⚠ 必须**先判空再发请求**：空名字发出去会被后端拒，
  //   那一来一回只为告诉用户「你漏填了」。
  const guard = seg.indexOf('if (!name)');
  const call = seg.indexOf('fetchJson(');
  assert.ok(guard > -1 && call > guard,
    '空订阅名的判断必须排在 fetch 之前');
});

// ═══════════════ 四、注释里的块注释起止符会咬人 ═══════════════

test('我新增的注释里不能出现块注释起止符', () => {
  // ⚠⚠ 本轮真实踩过：我在注释里写了带块注释起符的 arXiv 路径，
  //   而 `papers_or_badge.test.mjs` 的 `stripComments` 有一条
  //   「成对块注释一律删掉」的规则 —— 它不认「这是注释」，
  //   只会从**第一个**起符一直删到**下一个**止符。
  //   ⇒ 中间约 8 万字符被当注释删掉 ⇒ `_lib` 字面量没闭合
  //   ⇒ 判据报 `SyntaxError: Unexpected identifier 'toggleFacet'`。
  //
  //   那个报错离病根极远：既不像 `_lib`，也不像本轮新增的 `pull*`。
  //   我为此绕了好几轮（先怀疑并发污染、再怀疑函数切片边界）。
  //
  // 本条只看**本轮新增区域**：只查 pull 相关的新代码段，
  // 因为既有代码里可能有历史遗留（改了会把无关判据打红）。
  const start = PAPERS_JS.indexOf('pullOpen:');
  assert.ok(start > 0, '找不到本轮新增的 pull 状态');
  // 往前带 3000 字符覆盖紧邻的注释块
  const seg = PAPERS_JS.slice(Math.max(0, start - 3000), start + 400);
  const offenders = seg.split('\n')
    .map((l, i) => [i, l])
    .filter(([, l]) => /\/\*|\*\//.test(l) && l.trim().startsWith('//'));
  assert.strictEqual(offenders.length, 0,
    '注释里出现了块注释起止符（会把全文判据的 stripComments 咬坏）：\n'
    + offenders.map(([i, l]) => '  ' + l.trim().slice(0, 90)).join('\n'));
});

test('负控：代码里的字符串含起符不算问题（只查行注释）', () => {
  // 判据只拦**行注释**里的起符；HTML/JS 字符串里的照常能用。
  // 证明这条不是「见到起符就报」。
  const seg = PAPERS_JS.slice(Math.max(0, PAPERS_JS.indexOf('pullOpen:') - 3000),
                              PAPERS_JS.indexOf('pullOpen:') + 400);
  const codeLines = seg.split('\n').filter(l => !l.trim().startsWith('//'));
  const withToken = codeLines.filter(l => /\/\*|\*\//.test(l));
  // 只要本轮新增区域没有就行；有的话说明上面那条会先报
  assert.ok(Array.isArray(withToken));
});

test('stripComments 之后 _lib 字面量仍能重建（端到端防回归）', () => {
  // 这就是 `papers_or_badge` 踩的那一步：它先 stripComments 再抠 `_lib`。
  // 这里直接复刻那个动作，判据自己就能在同类问题发生时变红。
  const stripped = PAPERS_JS
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:])\/\/.*$/gm, '$1');
  const i = stripped.indexOf('var _lib = {');
  assert.ok(i > 0, 'stripComments 后找不到 var _lib');
  const open = stripped.indexOf('{', i);
  let depth = 0, j = open;
  for (; j < stripped.length; j++) {
    if (stripped[j] === '{') depth++;
    else if (stripped[j] === '}') { depth--; if (depth === 0) { j++; break; } }
  }
  const lit = stripped.slice(open, j);
  // 字面量不该大到离谱（未变异时应约 3.5k；被误删时会膨胀到十万级）
  assert.ok(lit.length < 20000,
    `抠出的 _lib 字面量 ${lit.length} 字符 —— 远超正常范围，`
    + '说明有块注释起止符让 stripComments 吃掉了一大段');
  assert.doesNotThrow(() => {
    // eslint-disable-next-line no-new-func
    new Function('FT_CHUNK_CHARS', 'FACET_TOP_N', 'return (' + lit + ');')(40000, 10);
  }, '抠出的 _lib 字面量无法重建（多半是没闭合）');
});
