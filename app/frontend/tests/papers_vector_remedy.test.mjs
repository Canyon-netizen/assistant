/**
 * app/frontend/tests/papers_vector_remedy.test.mjs
 *
 * 守卫：**界面上给出的每一条补救命令都必须真的存在且可跑**。
 *
 * 背景（2026-10-06 实测真库）
 * --------------------------
 *     GET /api/papers/stats →
 *       papers=786  chunks=46881  with_fulltext=785
 *       **embedded=0**  degraded=False
 *
 * 界面那一行原本只给一个 `title` 悬浮提示：「检索走 BM25 全文关键词，
 * 同义改写、概念级检索都不行」。**没有任何可执行的下一步。**
 *
 * ⇒ 用户知道「现在搜不到概念」，却不知道**怎么才能搜到**。
 *   而同屏的 `index_legs` 在缺腿时是给了补救命令的
 *   （`python3 -m scripts.papers.rebuild_meta_fts`）——
 *   同一块面板里一条腿给路径、另一条不给，
 *   用户会以为整个面板都坏了。
 *
 * ## 本文件钉三件事
 * ① `embedded === 0` 时必须给出**可照抄的**补救命令（不给空头支票）
 * ② 那条命令**真的存在**、真的能跑、`--apply` 语义与文案一致
 * ③ 前提条件（本地 ollama + bge-m3）必须说出来 ——
 *    不说，用户跑完会以为是产品坏了
 *
 * ⚠ 判据 ② 是本文件最有价值的一条：它不检查界面文案「看起来对不对」，
 *   而是**真的去执行那条命令**。本项目栽过「把人指到不存在的命令」的跟头。
 *
 * 运行: node app/frontend/tests/papers_vector_remedy.test.mjs
 */
import { existsSync, readFileSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..', '..');
const PAPERS_JS = readFileSync(join(ROOT, 'app/frontend/js/papers.js'), 'utf8');

const P = loadPapersExports();

// ─────────────── 从界面源码里把命令**抠出来**（不写死） ───────────────

/** 抠出「补向量」那一支里出现的所有 `python3 -m …` 命令 */
function remedyCommands() {
  const i = PAPERS_JS.indexOf('stats.embedded === 0');
  assert.ok(i > 0, '找不到 embedded === 0 那一支');
  const seg = PAPERS_JS.slice(i, i + 1400);
  return [...seg.matchAll(/python3 -m [\w.]+/g)].map((m) => m[0]);
}

/** 只取**用户真正看到的那一句**（渲染进 HTML 的那段字面量），
 *  **剥掉解释性注释**。
 *
 *  ⚠ 为什么不能扫裸切片：我那段解释性注释里也提到 ollama / bge-m3 /
 *    dry-run（还提到两次），而它就在同一个 1400 字符窗口里。
 *    ⇒ 变异改掉 UI 那句之后，判据在注释里照样找到那些词 ⇒ 假绿。
 *    变异台第一版就是这么「没变红」的：先怀疑判据缺牙，
 *    打印偏移才发现是**变异无效**（改了用户不看的那部分）。
 *    ⇒ 这里把范围收窄到真正上屏的那一句。 */
function visibleRemedyText() {
  const i = PAPERS_JS.indexOf('stats.embedded === 0');
  assert.ok(i > 0, '找不到 embedded === 0 那一支');
  const seg = PAPERS_JS.slice(i, i + 1400);
  // 逐行剥掉「以 // 开头」的注释行，只留会渲染出去的代码/字面量
  return seg.split('\n')
    .filter((l) => !l.trim().startsWith('//'))
    .join('\n');
}

// ═══════════════ 一、必须给出可照抄的命令 ═══════════════

test('embedded === 0 时界面给出了一条可照抄的命令', () => {
  const cmds = remedyCommands();
  assert.ok(cmds.length > 0,
    'embedded===0 那一支没有任何 python3 -m 命令 ⇒ 用户知道缺向量却不知道怎么补');
});

test('补向量的命令指向 backfill（而不是别的脚本）', () => {
  const cmds = remedyCommands();
  assert.ok(
    cmds.some((c) => c.includes('backfill_embeddings')),
    `没指向 backfill_embeddings，实际是：${cmds.join(' / ')}`);
});

// ═══════════════ 二、命令真的存在且可跑（最有价值的一条） ═══════════════

test('★ 界面上给出的那条命令真的能跑起来', () => {
  const cmds = remedyCommands();
  for (const cmd of cmds) {
    const [py, mod] = cmd.split(' -m ');
    // 真跑一次 --help：能在本机 import 并打印用法，才算「命令存在」
    let out = '';
    try {
      out = execFileSync(py, ['-m', mod, '--help'], {
        cwd: ROOT, encoding: 'utf8', timeout: 10000, stdio: ['ignore', 'pipe', 'pipe'],
      });
    } catch (e) {
      // 有的脚本 --help 走非零退出，只要 stdout/stderr 里有 usage 就算存在
      const blob = String((e && e.stdout) || '') + String((e && e.stderr) || '');
      assert.match(blob, /usage:/i,
        `界面指向的命令跑不起来：${cmd}\n${blob.slice(0, 300)}`);
      return;
    }
    assert.match(out, /usage:/i, `${cmd} 的输出里没有 usage，说明它不是真脚本`);
  }
});

test('★ 那条命令的 --apply 语义与界面文案一致', () => {
  // 界面写「加 --apply 才写库」⇒ 脚本的 --help 里必须真有 --apply 且默认 dry-run。
  // 文案与实现不符 = 用户加了 --apply 以为在写，其实什么也没干（或反之）。
  const shown = visibleRemedyText();
  assert.match(shown, /--apply/,
    '界面没讲清要加 --apply（用户会以为直接跑就写库了）');
  let out = '';
  try {
    out = execFileSync('python3', ['-m', 'scripts.papers.backfill_embeddings', '--help'], {
      cwd: ROOT, encoding: 'utf8', timeout: 10000, stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (e) {
    out = String((e && e.stdout) || '') + String((e && e.stderr) || '');
  }
  assert.match(out, /--apply/, '--apply 不存在，界面却教用户加它');
  assert.match(out, /dry-run|预演|不写/, '没有 dry-run 默认的说明，界面却这么讲');
});

test('★ 界面说的「默认 dry-run」与脚本真行为一致（不是只看 --help 文案）', () => {
  // 2026-10-10：真实库的 hash 同时受其他任务影响，不能用它归因这次命令。
  // 用独立带块夹具走真实 CLI，并证明到达 dry_run 分支，任意异常不算通过。
  const folder = mkdtempSync(join(tmpdir(), 'remedy-dry-run-'));
  const db = join(folder, 'papers.db'), receipt = join(folder, 'receipt.json');
  const venvPython = join(ROOT, '.venv/bin/python');
  const python = existsSync(venvPython) ? venvPython : 'python3';
  try {
    execFileSync(python, ['-c', 'import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);c.executescript("CREATE TABLE chunks(id INTEGER PRIMARY KEY,text TEXT); CREATE TABLE embeddings(chunk_id INTEGER,model TEXT); INSERT INTO chunks VALUES(1,\'fixture body\');");c.commit();c.close()', db], {cwd:ROOT});
    const hash = () => createHash('sha256').update(readFileSync(db)).digest('hex');
    const before = hash();
    // 注入可用探针，走真实 CLI main 的 dry-run 分支，不依赖机器上恰好有模型。
    const entry = 'import sys;import scripts.papers.backfill_embeddings as m;m.probe_ollama=lambda *a:(True,"受控探针",3);m.probe_long_chunk_capacity=lambda *a:[];sys.argv=["backfill_embeddings"]+sys.argv[1:];sys.exit(m.main())';
    const output = execFileSync(python, ['-c', entry, '--db', db,
      '--limit', '1', '--ollama', 'http://127.0.0.1:1', '--timeout', '1', '--receipt', receipt],
      {cwd:ROOT, encoding:'utf8', timeout:10000, stdio:['ignore','pipe','pipe'],
       env:{...process.env, ASSISTANT_DATA_DIR:folder, PAPER_EMBED_URL:'http://127.0.0.1:1'}});
    assert.match(output, /这是 dry-run/);
    assert.strictEqual(JSON.parse(readFileSync(receipt, 'utf8')).state, 'dry_run');
    assert.strictEqual(hash(), before, '不带 --apply 真跑之后夹具论文库变了');
  } finally { rmSync(folder, {recursive:true, force:true}); }
});

// ═══════════════ 三、前提条件必须说出来 ═══════════════

test('说了前提条件（本地 ollama + bge-m3），不是空头支票', () => {
  // ⚠ 只看**上屏的那一句**。解释性注释里也写了 ollama/bge-m3，
  //   扫裸切片的话，变异改掉 UI 那句之后照样能在注释里找到 → 假绿。
  const shown = visibleRemedyText();
  assert.match(shown, /ollama/, '界面没提 ollama —— 用户会以为是产品坏了');
  assert.match(shown, /bge-m3/, '界面没提模型名 bge-m3 —— 用户不知道要准备哪个模型');
});

test('负控：embedded > 0 时不给这条补救（否则是噪音）', () => {
  const i = PAPERS_JS.indexOf('stats.embedded === 0');
  // 找到这一支的结尾（下一个 else）
  const j = PAPERS_JS.indexOf('} else {', i);
  assert.ok(j > i, '结构变了：找不到 embedded>0 的分支');
  const branch = PAPERS_JS.slice(j, j + 1600);
  assert.ok(!/backfill_embeddings/.test(branch),
    '有向量时还给「补向量」提示 = 噪音');
});

// ═══════════════ 四、渲染出来的东西要能看见 ═══════════════

test('统计行在 embedded=0 时确实渲染出那段提示', () => {
  // 真执行 renderStatsHtml（如果导出了）；没导出就退回源码级断言。
  const fn = P && P.renderStatsHtml;
  if (typeof fn === 'function') {
    const html = fn({ papers: 786, chunks: 46881, embedded: 0,
                      with_fulltext: 785, db_size_bytes: 1, sources: {} });
    assert.match(html, /关键词检索/);
    assert.match(html, /backfill_embeddings/, '统计行里没出现那条命令');
    return;
  }
  const i = PAPERS_JS.indexOf('stats.embedded === 0');
  assert.match(PAPERS_JS.slice(i, i + 1400), /papers-stats-hint/,
    '提示有 class 但没进统计行的模板');
});

test('CSS 里真的定义了这个 class（不然是无样式的裸文字）', () => {
  const css = readFileSync(join(ROOT, 'app/frontend/css/papers.css'), 'utf8');
  // ⚠ 同样不能用裸 includes/regex：`.papers-stats-hint-typo` 会被误判为已定义。
  //   `(?![-\w])` 要求 class 名后紧跟选择器分隔符，不允许是更长的名字的一部分。
  assert.match(css, /\.papers-stats-hint(?![-\w])/,
    'papers-stats-hint 没有样式定义');
  // 三套主题都要有值（同文件上段记的坑：靠媒体查询兜底会永远不触发）
  assert.match(css, /\[data-theme="light"\][^{]*\.papers-stats-hint(?![-\w])/,
    '亮色主题没给值');
  assert.match(css, /\[data-theme="system"\][^{]*\.papers-stats-hint(?![-\w])/,
    '跟随系统主题没给值');
});

test('★ CSS 里的 class 与 JS 里用的那个是同一个', () => {
  // ⚠ 只查「CSS 里有这个 class」是**假绿来源**：
  //   CSS 里可能定义着 `papers-stats-hint`，而 JS 写的是
  //   `papers-stats-hint-typo` ⇒ 提示渲染成完全没样式的裸文字，
  //   而上面那条照样绿（它只查 CSS 单边）。
  // ⇒ 必须**两边对账**。
  const css = readFileSync(join(ROOT, 'app/frontend/css/papers.css'), 'utf8');
  const usedInJs = [...PAPERS_JS.matchAll(/papers-stats-[a-z-]+/g)]
    .map((m) => m[0]);
  const used = new Set(usedInJs);
  assert.ok(used.size > 0, 'JS 里没找到任何 papers-stats-* 类名');
  for (const cls of used) {
    // ⚠⚠ 必须**精确**匹配 class 名，不能用 `css.includes('.' + cls)`。
    //   变异台第一版把 CSS 全改成 `.papers-stats-hint-typo`，
    //   而那**包含** `.papers-stats-hint` 作为子串 ⇒ includes 仍为 True
    //   ⇒ 判据照样绿。真实世界里的对应错法：
    //   类名写成 `foo-bar` 而样式定义的是 `foo-bar-extra`。
    //   ⇒ 后面必须跟 CSS 里的**选择器分隔符**：{ , : [ > + ~ . # 或行尾。
    const re = new RegExp('\\.' + cls + '(?![-\\w])');
    assert.ok(re.test(css),
      `JS 用了 ${cls}，但 CSS 里没有 .${cls} 的定义（提示会渲染成裸文字）`);
  }
  assert.ok(used.has('papers-stats-hint'),
    '统计行没用 papers-stats-hint，提示根本没进模板');
});
