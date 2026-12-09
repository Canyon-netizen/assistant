/**
 * app/frontend/tests/papers_index_legs.test.mjs
 *
 * 守卫：**标题/摘要那条检索腿关着时，界面必须说出来**。
 *
 * 背景（2026-10-03 父会话 grep 取证）
 * -----------------------------------
 * `PaperRetriever.index_status()` 从 2026-10-02 起就会报 `meta_fts`，
 * `/health`（`server.py:736`）与聊天那条路（`chat.py:796`）都读得到 ——
 * 但 `grep -rn "index_status\|meta_fts" app/frontend/` 的结果是**零行**。
 * 论文库面板读的是 `GET /api/papers/stats`，而那个端点以前**一个腿的状态都不给**。
 *
 * 后果不是「界面不好看」，是**用户拿到错的那篇论文且不知道为什么**：
 * 真库 837 篇 / 51958 块，同一查询「attention mechanism」
 *     只有正文那条腿 ⇒ top1 = RING（正文里顺带提了一次 attention mechanism）
 *     加上标题那条腿 ⇒ top1 = **Attention Is All You Need**
 * 这条腿决定用户最先看到哪篇。它关着时，界面看起来一切正常
 * （库在、能搜、有结果），所以「不披露」等于把能力缺失说成库里没有。
 *
 * 这也是本项目第 12 次「载荷正确 ≠ 投递发生」：后端算出来了，
 * 消费端没人建 ⇒ 端点/状态在那儿躺着，用户永远不知道该跑哪条命令。
 *
 * 本文件用 `node:vm` 真执行 `papers.js`，喂真实 stats 形状看真实输出；
 * 后端那一侧（`/api/papers/stats` 真的算出 `index_legs`）由
 * `tests/app/backend/test_library_api.py` 钉住。
 *
 * 运行: node app/frontend/tests/papers_index_legs.test.mjs
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import test from 'node:test';
import assert from 'node:assert';
// 装置（node:vm + DOM shim）已抽到 _load_papers.mjs，四份抄件合一
import { loadPapersExports } from './_load_papers.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

const P = loadPapersExports();

/** 一份形状真实的 /api/papers/stats 响应（真库画像：837 篇 / 51958 块 / 0 向量）。 */
function stats(over) {
  return Object.assign({
    status: 'ok', degraded: false, degraded_reason: null,
    papers: 837, chunks: 51958, embedded: 0, with_fulltext: 0,
    sources: { arxiv: 834, manual: 3 }, year_range: [2016, 2026],
    db_exists: true, db_size_bytes: 210055168,
    db_path: '/Users/x/Library/Application Support/ResearchAssistant/papers.db',
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      // ⚠ 2026-10-04 加第三条腿。默认取 `none`（当前模型一条向量都没有）
      // —— 这是**真库现状**（embeddings 表 0 行），且按前端 spec 它
      // **静默**：统计行那侧已经如实写着「🔍 关键词检索」，
      // 再挂一个「⚠ 向量索引未建」就是把正常状态渲染成故障。
      vector: { state: 'none', rows: 0, models: [], configured: 'bge-m3' },
    },
  }, over || {});
}

// ── 缺腿：必须说 + 必须给命令 ──────────────────────────────────

test('标题腿 missing ⇒ 必须显示警示与可照抄的重建命令', () => {
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'ok', rows: 51958 }, meta: { state: 'missing', rows: 0 } },
  }));
  assert.ok(/标题\/摘要索引未建/.test(html), '没显示缺失警示：' + html);
  assert.ok(html.includes('python3 -m scripts.papers.rebuild_meta_fts'),
    '没给补救命令 —— 用户不知道该做什么：' + html);
  assert.ok(html.includes('papers-index-leg-fix'), '命令没有可照抄的样式类：' + html);
});

test('标题腿 stale（行数对不上）⇒ 必须与 missing 说得**不一样**', () => {
  // ⚠ 2026-10-03 重写。判据**意图一个字没动**（用例名就是意图：
  //   「stale ⇒ 说清是新导入的还没进这条腿」），但旧断言是：
  //
  //     assert.ok(/标题\/摘要索引未建/.test(html), html);
  //
  //   ⇒ 名字说「要说清 stale」，断言查的是 **missing 的文案**。
  //   **守卫在一个假结论上亮了绿灯**：`stale`（索引建着、只是对不上）
  //   被渲染成「未建」，用户会去建一个已经存在的索引，
  //   而真正的问题（行数对不上）从来没被说过。
  //
  //   这条 bug 有真实可达路径：`delete_paper` 漏删 `papers_fts`
  //   ⇒ 删一篇留一行孤儿 ⇒ `stale`。
  //
  //   ⇒ 重写后按**本意**断言，并加强成「两者必须不同」——
  //     只查「说了对的话」不够，还要钉住「没把 stale 说成 missing」。
  const stale = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'ok', rows: 51958 }, meta: { state: 'stale', rows: 800 } },
  }));
  const missing = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'ok', rows: 51958 }, meta: { state: 'missing', rows: 0 } },
  }));
  assert.ok(!/标题\/摘要索引未建/.test(stale),
    'stale 被说成「未建」= 假结论：' + stale);
  assert.ok(/标题\/摘要索引与库对不上/.test(stale), 'stale 没有自己的说法：' + stale);
  assert.ok(stale.includes('800'), '要说清索引了多少行：' + stale);
  assert.ok(stale.includes('rebuild_meta_fts'),
    'stale 也该给重建命令（重建同样能把它修好）：' + stale);
  // 加强：两种状态必须渲染成**不同的**东西
  assert.notStrictEqual(stale, missing,
    'stale 与 missing 渲染成了同一句话 ⇒ 用户无法区分'
    + '「索引没建」与「索引对不上」，而这两种的成因完全不同');
});

test('★ 正文腿（body）坏掉时统计行必须说话', () => {
  // 后端 `_index_legs` 从 2026-10-02 起就算 `body` 了，而这一段
  // 原来只读 `legs.meta` ⇒ 正文腿的状态**一个字符都渲染不出来**。
  //
  // 实测（把 `chunks_fts` 表整个 DROP 掉，真执行生产纯函数）：
  //   旧行为 → 「库：837 篇 · 51958 块 · 🔍 关键词检索」，
  //             面板看起来**完全健康**，而每一次搜索都 degraded
  //             （degraded_reason=「库里有论文但没有 chunks_fts
  //             全文索引表，无法检索」、count=0）。
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'missing', rows: 0 }, meta: { state: 'ok', rows: 837 } },
  }));
  assert.ok(/全文索引/.test(html),
    '正文腿整个坏掉时统计行一个字都不说 ⇒ 用户拿不到任何预警：' + html);
});

test('正文腿不得指向一条不存在的重建命令', () => {
  // ⚠ 本项目**没有**重建 `chunks_fts` 的命令：
  //   `scripts/papers/rebuild_meta_fts.py` 只重建 `papers_fts`
  //   （`db/indexer/paper_schema.py` 里也只有 `rebuild_papers_fts`，
  //   没有 chunks_fts 的对应物）。
  // ⇒ 把 `rebuild_meta_fts` 挂在正文腿上，就是把用户指到一个
  //   **修不了它**的命令上。本项目已有判据治这一族
  //   （「截断提示不许把人指到一个不存在的控件上」）。
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'missing', rows: 0 }, meta: { state: 'ok', rows: 837 } },
  }));
  // 它可以**提到**那条命令（说明它只管另一条腿），
  // 但不能让它看起来像正文腿的修复办法 ⇒ 必须把「只管标题/摘要」说清楚
  assert.ok(/只管标题\/摘要|重新导入论文/.test(html),
    '正文腿既没给真实恢复路径，也没说清 rebuild_meta_fts 管的是哪条腿：' + html);
});

test('两条腿同时坏时两条都要说（不许只报一条）', () => {
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'missing', rows: 0 }, meta: { state: 'stale', rows: 800 } },
  }));
  assert.ok(/全文索引/.test(html), 'body 腿被吞了：' + html);
  assert.ok(/标题\/摘要索引/.test(html), 'meta 腿被吞了：' + html);
});

test('unknown（后端降级、读不到）不得渲染成「未建」', () => {
  // 「不知道」渲染成「缺」= 把故障说成结论。这是本项目的硬规矩。
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'unknown', rows: 0 }, meta: { state: 'unknown', rows: 0 } },
  }));
  assert.ok(/状态未知/.test(html), 'unknown 没被如实说出来：' + html);
  assert.ok(!/标题\/摘要索引未建/.test(html), '把「不知道」说成「未建」：' + html);
});

// ── 正常：不该有任何噪声 ──────────────────────────────────────

test('两条腿都 ok ⇒ 一个字的警示都不许出现', () => {
  const html = P.renderStatsLineHtml(stats());
  assert.ok(!/标题\/摘要索引未建/.test(html), html);
  assert.ok(!/rebuild_meta_fts/.test(html), '腿好好的却让用户去重建：' + html);
  assert.ok(!/状态未知/.test(html), html);
  // 既有的披露不许被这次改动挤掉
  assert.ok(html.includes('关键词检索'), html);
  assert.ok(html.includes('837'), html);
});

test('老后端没有 index_legs 字段 ⇒ 不许崩、不许瞎报', () => {
  const s = stats();
  delete s.index_legs;
  const html = P.renderStatsLineHtml(s);
  assert.ok(typeof html === 'string' && html.length > 0, '渲染结果不是字符串');
  assert.ok(!/标题\/摘要索引未建/.test(html),
    '老后端没这个字段却报「未建」—— 那是凭空造一个故障：' + html);
  assert.ok(html.includes('关键词检索'), '其它披露被挤掉了：' + html);
});

// ── 统计端点坏掉时的旧分支不许退化 ───────────────────────────

test('统计接口失败/降级的老分支不动', () => {
  assert.ok(/统计接口失败/.test(P.renderStatsLineHtml(null, 'boom')));
  // 夹具用**真实形状**：`_degraded_envelope` 保证带 papers=0
  assert.ok(/论文库降级/.test(P.renderStatsLineHtml(
    { papers: 0, degraded: true, degraded_reason: 'x' })));
  assert.ok(/库统计：—/.test(P.renderStatsLineHtml({})), '没给 papers 时不许编 0');
});

test('警示里的行数必须**恰好**转义一次（转义两次会把实体显示成字面量）', () => {
  const html = P.renderStatsLineHtml(stats({
    index_legs: { body: { state: 'ok', rows: 1 }, meta: { state: 'stale', rows: '<img src=x>' } },
  }));
  assert.ok(!html.includes('<img src=x>'), '后端值没转义就进了 HTML：' + html);
  assert.ok(html.includes('&lt;img'), html);
  // 双转义 = 用户在 tooltip 里看到字面的 `&lt;img`（第一版就是这样）
  assert.ok(!html.includes('&amp;lt;'), '转义了两次：' + html);
});

test('形状不完整的降级响应仍要说「降级」而不是「库统计：—」', () => {
  // 故障被渲染成「没有数据」= 把故障说成阴性结论。
  const html = P.renderStatsLineHtml({ degraded: true, degraded_reason: '库文件打不开' });
  assert.ok(/论文库降级/.test(html), html);
  assert.ok(html.includes('库文件打不开'), html);
});

// ── 向量腿（2026-10-04 加）：第三条腿，口径与前两条不同 ──────────
//
// 为什么它是独立的：`has_embeddings()` 与 `_vector_search` 都是
// `WHERE model=?` 过滤（`indexer/search.py`）。库里存的是别的模型时，
// 聊天那条路**静默退化成纯 FTS**，而 `stats.embedded` 数的是全部行
// （`library.py` 的 `n_emb`，不问 model）⇒ 面板那行照样显示「库内向量 N 条」。
// **库存有、当前配置一条都用不上，而界面上看不出这件事。**
//
// ⇒ 前两条腿的状态集是 {missing, stale, ok, unknown}，都是「索引本身坏了」；
//   向量腿多一个 `mismatch`（索引好着，配置对不上），补法**完全相反**。

test('★ 向量腿 mismatch（库里是别的模型）⇒ 必须说出来，且不能落进「未建」', () => {
  // ⚠ 通用分支对非 stale 一律说「未建」+「重新导入论文」。
  //   对 `mismatch` 那是**假结论**：索引建得好好的，问题只是模型名对不上。
  //   把用户指去重新导入论文——既治不好（导入仍写同一个模型），
  //   又白扔一次几十分钟，而真正该做的只是改一个配置项。
  const html = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'mismatch', rows: 0, models: ['nomic-embed-text'],
                configured: 'bge-m3' },
    },
  }));
  assert.ok(/向量索引/.test(html), '向量腿的状态一个字都没渲染：' + html);
  assert.ok(/对不上/.test(html), 'mismatch 没说「对不上」：' + html);
  // 加强：不得被说成「未建」（那是通用分支的假结论）
  assert.ok(!/向量索引未建/.test(html),
    'mismatch 被渲染成「未建」= 假结论：' + html);
  // ⚠ 收窄到**警示元素**才断言（2026-10-04 第一版栽在这）：
  //   整页里出现「重新导入论文」**本身不是错** —— 我的修复文案里
  //   就写着「改完直接生效，不必重新导入论文」，那正是在劝用户别去。
  //   ⇒ 禁的必须是「把它当祈使动作给出」，也就是**否定前缀之外**的出现。
  //     `不必重新导入论文` 命中 `须|请|去重新导入`，`重新导入论文` 不命中。
  const fixBox = /<span class="papers-note papers-index-leg-fix">([\s\S]*?)<\/span>/
    .exec(html);
  assert.ok(fixBox, 'mismatch 没给补救说明：' + html);
  assert.ok(!/须|请|去重新导入/.test(fixBox[1]),
    '把「重新导入论文」当成要执行的动作（它治不好模型对不上）：' + fixBox[1]);
  assert.ok(/嵌入模型/.test(fixBox[1]),
    '没告诉用户该改哪个配置：' + fixBox[1]);
});

/** 从统计行里抽出**警示指示器**的文本（不带 tooltip）。
 *
 * 为什么需要它：整页里出现「向量索引」三个字**不构成故障** ——
 * 既有那行「🔍 关键词检索」的 tooltip 里就写着「库里没有任何向量索引」，
 * 那是一条**正确且必要**的披露。第一版断言直接
 * `!/向量索引/.test(html)`，于是被那句既有文案判红：
 * 判据红在一个**不是它该抓的**东西上 ⇒ 是判据自己写宽了。
 *
 * 指示器的可判别形状是 `papers-stats-mode warn` + `⚠` 前缀，
 * 与「正常的检索模式说明」（也带 `papers-stats-mode`，但无 `warn`/无 `⚠`）分开。
 */
function warnBadges(html) {
  const out = [];
  const re = /<span class="papers-stats-mode warn"[^>]*>([\s\S]*?)<\/span>/g;
  let m;
  while ((m = re.exec(html)) !== null) out.push(m[1]);
  return out;
}

test('★ 向量腿 mismatch ⇒ 必须说清「库里是哪个、当前配的是哪个」', () => {
  // 不知道该配成什么，用户就只能猜或去翻数据库文件。
  // 后端给的 `models` / `configured` 就是为这件事存在的。
  const html = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'mismatch', rows: 0, models: ['nomic-embed-text'],
                configured: 'bge-m3' },
    },
  }));
  assert.ok(html.includes('nomic-embed-text'), '没报出库里实际存的模型名：' + html);
  assert.ok(html.includes('bge-m3'), '没报出当前配置用的模型名：' + html);
  assert.ok(/静默退化|静默/.test(html),
    '没说出后果（静默退化成纯关键词）：' + html);
});

test('向量腿 none（没建向量）是**正常状态** ⇒ 不许渲染成故障', () => {
  // ⚠ 与前两条腿的关键差别：全文/标题索引「没建」确实是坏；
  //   向量腿「没建」只是**还没启用向量**，统计行那侧已经如实写着
  //   「🔍 关键词检索」。再挂一个「⚠ 向量索引未建」就是把
  //   正常状态渲染成故障——本项目反复治的那族。
  const html = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'none', rows: 0, models: [], configured: 'bge-m3' },
    },
  }));
  assert.ok(!warnBadges(html).some(t => /向量索引/.test(t)),
    '没建向量被渲染成故障警示：' + html);
  assert.ok(!/状态未知/.test(html), html);
  // 既有的诚实披露必须还在：库确实是关键词检索
  assert.ok(html.includes('关键词检索'), '既有的检索模式披露被挤掉了：' + html);
});

test('向量腿 ok（当前模型有向量）⇒ 一个字的警示都不许出现', () => {
  const html = P.renderStatsLineHtml(stats({
    embedded: 51955,
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'ok', rows: 51955, models: ['bge-m3'],
                configured: 'bge-m3' },
    },
  }));
  assert.deepStrictEqual(warnBadges(html), [],
    '腿好好的却报警：' + html);
});

test('向量腿 unknown（后端读不到）⇒ 说「状态未知」而不是「未建」', () => {
  const html = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'unknown', rows: 0, models: [],
                configured: 'bge-m3' },
    },
  }));
  assert.ok(/状态未知/.test(html), 'unknown 没被如实说出来：' + html);
  assert.ok(!/向量索引未建/.test(html), '把「不知道」说成「未建」：' + html);
});

test('★ mismatch 文案里的模型名必须转义（后端值直出 = XSS 面）', () => {
  // `models` / `configured` 是**原样**从库里读出来的字符串。
  // 本文件上方那条既有判据（「恰好转义一次」）用的也是这个手法：
  // `<img src=x>` 那种载荷必须变成实体。
  const html = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'mismatch', rows: 0, models: ['<img src=x>'],
                configured: '<b>cur</b>' },
    },
  }));
  assert.ok(!html.includes('<img src=x>'), '后端值没转义就进了 HTML：' + html);
  assert.ok(html.includes('&lt;img'), html);
  assert.ok(!html.includes('<b>cur</b>'), 'configured 没转义：' + html);
  assert.ok(!html.includes('&amp;lt;'), '转义了两次：' + html);
});

test('老后端只给两条腿（无 vector 字段）⇒ 不许崩、不许凭空报向量故障', () => {
  // 向量腿是**新增**字段。配旧后端时 `legs.vector` 是 undefined，
  // `legHtml` 的 `if (!m || …) return ''` 必须接住。
  const s = stats();
  delete s.index_legs.vector;
  const html = P.renderStatsLineHtml(s);
  assert.ok(typeof html === 'string' && html.length > 0, '渲染结果不是字符串');
  assert.ok(!warnBadges(html).some(t => /向量索引/.test(t)),
    '老后端没这个字段却凭空报向量故障：' + html);
  assert.ok(html.includes('关键词检索'), '其它披露被挤掉了：' + html);
});

test('★ mismatch 与 missing 必须渲染成**不同的**东西', () => {
  // 同族判据（见上方 stale 那条）：只查「说了对的话」不够，
  // 还要钉住「没把两种成因不同的问题说成同一句」。
  // 两者补救方向**相反**——missing 要重建，mismatch 只要改配置。
  const mismatch = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'mismatch', rows: 0, models: ['nomic-embed-text'],
                configured: 'bge-m3' },
    },
  }));
  const missing = P.renderStatsLineHtml(stats({
    index_legs: {
      body: { state: 'ok', rows: 51958 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'missing', rows: 0, models: [],
                configured: 'bge-m3' },
    },
  }));
  assert.notStrictEqual(mismatch, missing,
    'mismatch 与 missing 渲染成同一句 ⇒ 用户无法区分'
    + '「索引没建」与「配置对不上」，而这两种的补救方向完全相反');
});

// ── 2026-10-06：重建命令治不了哪些论文 ─────────────────────────
//
// ⚠⚠ 这一组治的是**「指了一条治不好病的路」**。
//
// `index_legs` 报的是「索引表坏没坏」，那只说**表**。
// 真库上有一类论文它**救不了**：既没有正文块、也没有摘要。
// 2026-10-06 实测（并发会话导入 `official_proceedings` 之后）：
//
//     official_proceedings 15207 篇 · 有标题 15206 · **有摘要 0**
//
// ⇒ 界面那句「⚠ 标题/摘要索引未建，重建：python3 -m scripts.papers.rebuild_meta_fts」
//   对那 15207 篇是**假的**：重建完它们照样搜不到。
//   用户跑完发现没用 ⇒ 「故障不能渲染成另一个原因」的镜像形态：
//   **补救命令不能假装自己包治百病**。
//
// `LEG_BODY` 的注释已经立过同一条规矩（「没有能修它的命令就不给命令」），
// 这里是它的镜像：**给了命令，就得说清它治不了什么**。

function statsWithUnsearchable(n) {
  return stats({
    papers: 18138, chunks: 46902, with_fulltext: 785,
    unsearchable: n,
    sources: { arxiv: 2929, biorxiv: 2, official_proceedings: 15207 },
    index_legs: {
      body: { state: 'ok', rows: 46902 },
      meta: { state: 'stale', rows: 786 },
      vector: { state: 'none', rows: 0, models: [], configured: 'bge-m3' },
    },
  });
}

test('stale + 有搜不到的论文 ⇒ 必须说清重建命令治不了它们', () => {
  const html = P.renderStatsLineHtml(statsWithUnsearchable(15207));
  assert.ok(/15207/.test(html),
    '没写出搜不到的篇数 —— 用户以为重建完就好了：' + html);
  // ⚠ 关键：必须说「依然搜不到」，而不只是给个数
  assert.ok(/依然搜不到|仍然搜不到/.test(html),
    '没有说重建后这批依然搜不到：' + html);
});

test('搜不到的论文为 0 时不得显示那句提醒（别把正常库也说得像坏了）', () => {
  const html = P.renderStatsLineHtml(statsWithUnsearchable(0));
  assert.ok(!/依然搜不到/.test(html),
    '0 篇却渲染成「重建后依然搜不到」：' + html);
});

test('unsearchable 未知（null）时不得说「0 篇」（不知道≠没有）', () => {
  // ⚠ 后端降级时给的是 null（读不到），不是 0。
  //   渲染成「0 篇搜不到」= 把故障说成结论。
  const html = P.renderStatsLineHtml(statsWithUnsearchable(null));
  assert.ok(!/依然搜不到/.test(html),
    '读不到却渲染成了「依然搜不到」：' + html);
  assert.ok(!/\b0 篇\b/.test(html),
    '读不到却渲染成了「0 篇」：' + html);
});

test('负控：其它腿的 stale 不许套用标题腿那句话', () => {
  // `unsearchable` 讲的是「没有载荷」，那是**标题腿**的事。
  // 正文腿 stale（与库对不上）时套用它是**张冠李戴**。
  const html = P.renderStatsLineHtml(stats({
    unsearchable: 15207,
    index_legs: {
      body: { state: 'stale', rows: 100 },
      meta: { state: 'ok', rows: 837 },
      vector: { state: 'none', rows: 0, models: [], configured: 'bge-m3' },
    },
  }));
  assert.ok(!/依然搜不到/.test(html),
    '正文腿 stale 也套了标题腿那套说辞：' + html);
});
