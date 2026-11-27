// app/frontend/tests/papers_panel_real_corpus.probe.mjs
//
// ⚠⚠ **这不是 `*.test.mjs`** —— 故意的：它**需要一个真库**才能跑，
//   而 `app/frontend/tests/*.test.mjs` 那一批是**每次回归都跑**的
//   （同事的壳 `tests/app/test_frontend_criteria.py` 收的就是 `*.test.mjs`）。
//   ⇒ ⇒ 如果把它塞进那一批，它在 CI 上**没有库** ⇒ 只能「跳过」⇒
//   ⇒ **一个永远绿的占位**（本项目治得最狠的那族病：假绿灯）。
//   ⇒ ⇒ 所以：**跑它的只有一个** —— `tests/app/test_papers_panel_real_corpus.py`
//   （它负责起后端、喂真语料，并在「没跳过」时才算数）。
//
// ## 它回答什么
//
// 用户要的四件事，**面板上到底说了什么** —— 不是「看起来对」，是**逐字取出来**：
//
//   ① 库里有什么：侧栏九组维度 + 统计行（且统计行与侧栏**同源**）
//   ② 搜到了什么：命中判决（「不能直接引用」**只在后端说不可引用时**出现）
//   ③ 今天新来了什么：拉取记录**说的是不是当前这个库**
//   ④ 库里还有什么问题：四笔欠账（且不许说「没有欠账」）
//
// ## 跑法
//
//   PANELS_BASE_URL=http://127.0.0.1:7871 node app/frontend/tests/papers_panel_real_corpus.probe.mjs
//
//   ⚠ 没有可达的后端 ⇒ 打印「⏭ 跳过」并 **exit 0**（但**由 pytest 那侧**判定
//     「这次到底跑没跑」—— 见 `tests/app/test_papers_panel_real_corpus.py`）。
import { loadPapersExports } from './_load_papers.mjs';

const BASE = process.env.PANELS_BASE_URL || 'http://127.0.0.1:7860';
const QUERY = process.env.PANELS_QUERY || 'reinforcement learning';

let failures = [];
const check = (ok, what, detail) => {
  if (ok) console.log('  ✔ ' + what);
  else { console.log('  ✘ ' + what + (detail ? ' —— ' + detail : '')); failures.push(what); }
};

async function get(path) {
  const r = await fetch(BASE + path);
  if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + path);
  return r.json();
}

// ── 连不上 ⇒ 跳过（由 pytest 那侧判定「跑没跑」） ───────────────────
let list, stats, debts, status, listQ;
try {
  [list, stats, debts, status, listQ] = await Promise.all([
    get('/api/papers?sort=date&limit=20&offset=0'),
    get('/api/papers/stats'),
    get('/api/papers/debts'),
    get('/api/arxiv/pull/status'),
    get('/api/papers?q=' + encodeURIComponent(QUERY) + '&limit=20&offset=0'),
  ]);
} catch (e) {
  console.log('⏭ 跳过（没有可达的后端：' + (e && e.message ? e.message : String(e)) + '）');
  console.log('   ⇒ 这次**什么都没验** ⇒ 不许当成「验过了」。');
  process.exit(0);
}

const P = loadPapersExports();
// ⚖ 口径写在脸上：这份语料是**真库**还是**副本**（由调用方告知 ⇒ 它知道真相）
const KIND = process.env.PANELS_CORPUS_KIND || '（未标注 ⇒ 读的人不知道这是不是真库）';
console.log('语料：' + KIND + ' · ' + (stats.db_path || '?') +
  ' · ' + (stats.papers || 0) + ' 篇 / ' + (stats.chunks || 0) + ' 块\n');

// ══════════════ ① 库里有什么 ══════════════
const facets = list.facets || {};

// ══════════════ ⚖ 数据变异（自证「这些判据有牙齿」） ══════════════
//
// ⚠ **判据全绿说明不了任何问题** —— 除非能证明它还会红。
//   这里不动任何代码，只把**载荷弄成矛盾的** ⇒ 判据必须当场红。
// ⚖ 变异清单（由 `PANELS_MUTATE` 指定）：
//   body-grades ⇒ 让统计行与侧栏的「读了正文」篇数**对不上**
//   facet-dim   ⇒ 让侧栏的 venue 维**换名**（渲染出来就没有这一维了）
//   debt        ⇒ 删掉一笔欠账（向量缺口）
const MUT = process.env.PANELS_MUTATE || '';
if (MUT === 'body-grades') {
  stats.body_grades = Object.assign({}, stats.body_grades, { body: (stats.body_grades.body || 0) + 1 });
  console.log('⚠ 已注入数据变异「body-grades」：统计行的「读了正文」篇数被改成 ' +
    stats.body_grades.body + '（与侧栏不一致）⇒ 这次**应该**判红\n');
} else if (MUT === 'facet-dim') {
  // ⚖ 不删键（删了渲染器会抛错 ⇒ 那是「崩」不是「判红」）⇒ 改成**换名**
  // ⚖⚠ venue 那一维的桶在 **`facets.cats.venue`**（不在顶层）⇒ 改错地方就变异不到
  if (facets.cats && facets.cats.venue !== undefined) {
    facets.cats.venues = facets.cats.venue;
    delete facets.cats.venue;
  }
  if (facets.venue !== undefined) {
    facets.venues = facets.venue;
    delete facets.venue;
  }
  console.log('⚠ 已注入数据变异「facet-dim」：侧栏的 venue 维被换名 ⇒ 这次**应该**判红\n');
} else if (MUT === 'debt') {
  if (debts.debts) delete debts.debts['vector_gap'];
  console.log('⚠ 已注入数据变异「debt」：欠账里的「向量缺口」被删掉 ⇒ 这次**应该**判红\n');
}

console.log('—— ① 库里有什么 ——');
const facetHtml = P.renderFacetsHtml(facets, { q: '', year: '', category: '', source: '', page: 0 }, {});
for (const dim of ['year', 'source', 'category', 'task', 'method', 'ptype', 'venue',
                   'body_grade', 'added']) {
  check(facetHtml.includes('data-dim="' + dim + '"'),
    '侧栏有「' + dim + '」这一维可点', facetHtml.slice(0, 120));
}
check(!facetHtml.includes('后端没返回'), '侧栏没有在指控后端（首帧那句假话不在了）');

const statsHtml = P.renderStatsLineHtml(stats, '');
const bg = stats.body_grades || null;
check(!!bg, '统计行那一项有正文档档位数（body_grades 在载荷里）');
if (bg) {
  const fb = (facets.body_grade || {});
  check(bg.body === fb.body && bg.abstract_only === fb.abstract_only,
    '统计行与侧栏的「读了正文 / 只有摘要」逐位相同（同源 ⇒ 不会打架）',
    JSON.stringify(bg) + ' vs ' + JSON.stringify(fb));
  check(statsHtml.includes(String(bg.body) + ' 篇读了正文'),
    '统计行写出「N 篇读了正文」', statsHtml.slice(0, 160));
}
check(!/篇有全文 ·/.test(statsHtml),
  '统计行不再写与徽章撞口径的「N 篇有全文 ·」', statsHtml.slice(0, 160));
check(!/undefined|NaN/.test(statsHtml), '统计行没有漏出 undefined / NaN', statsHtml.slice(0, 160));

// ══════════════ ② 搜到了什么 ══════════════
console.log('\n—— ② 搜到了什么 ——');
const papersQ = listQ.papers || [];
const hits = papersQ.map((p) => (p && p.hit) || null).filter(Boolean);
const unquotable = hits.filter((h) => h.quotable === false);
const quotable = hits.filter((h) => h.quotable === true);
const resultHtml = P.renderResultsHtml(listQ);
check(hits.length > 0, '这次查询真的命中了块（命中 ' + hits.length + ' 条）');
console.log('    判决：可引用 ' + quotable.length + ' 条 · 不可引用 ' + unquotable.length +
  ' 条 · 老形状（无 quotable 字段）' + (hits.length - quotable.length - unquotable.length) + ' 条');
check(unquotable.length === 0
    ? !resultHtml.includes('不能直接引用')
    : resultHtml.includes('不能直接引用'),
  '「不能直接引用」只出现在后端判不可引用的那些命中上',
  '不可引用 ' + unquotable.length + ' 条');

// ══════════════ ③ 今天新来了什么 ══════════════
console.log('\n—— ③ 今天新来了什么 ——');
const pullHtml = P.pullDoneText(status);
const lr = (status && status.last_run) || null;
const verdict = (lr && lr.db_binding && lr.db_binding.verdict) || '';
console.log('    拉取记录指向的库：' + ((lr && lr.db) || '（没记）') +
  ' · 判决：' + (verdict || '（没有判决）') +
  ' · 库里篇数：' + (stats.papers || 0));
if (verdict && verdict !== 'ok') {
  check(pullHtml.includes('⚠'), '记录与当前这个库对不上时，界面**出声警告**', pullHtml.slice(0, 160));
  check(/另一个库|不在这个库|没有返回|读不出来|对不上/.test(pullHtml),
    '警告里说了**哪一个库对不上**', pullHtml.slice(0, 200));
} else {
  console.log('    （本次记录的判决是 ok ⇒ 这一条没有可判的 ⚠）');
}
const cc = (lr && lr.content_check) || null;
if (cc && cc.verdict === 'contradiction') {
  check(pullHtml.includes('⚠'), '内容核对说矛盾时，界面出声警告', pullHtml.slice(0, 160));
}
check(!/还没有拉取过。/.test(pullHtml) || !lr,
  '有拉取记录时，界面不许说「还没有拉取过」', pullHtml.slice(0, 160));

// ══════════════ ④ 库里还有什么问题 ══════════════
console.log('\n—— ④ 库里还有什么问题 ——');
const debtHtml = P.renderDebtsHtml({ debts: debts, debtsError: '' });
for (const label of ['引用未核实', '正文残缺', '向量缺口', '空间占用']) {
  check(debtHtml.includes(label), '欠账里有「' + label + '」这一笔', debtHtml.slice(0, 160));
}
check(!/没有欠账|一切正常/.test(debtHtml),
  '有欠账时界面不许说「没有欠账 / 一切正常」', debtHtml.slice(0, 160));
check(!/正在盘点/.test(debtHtml),
  '欠账已算完时界面不许还停在「正在盘点…」', debtHtml.slice(0, 160));

// ══════════════ 结论 ══════════════
console.log('\n—— 结论 ——');
if (failures.length) {
  console.log('✘ ' + failures.length + ' 条不通过：\n  - ' + failures.join('\n  - '));
  process.exit(1);
}
console.log('✔ 四件事在真语料上都说得对（上面逐条打印的就是界面上的字）');
process.exit(0);
