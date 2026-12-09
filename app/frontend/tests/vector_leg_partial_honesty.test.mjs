#!/usr/bin/env node
// app/frontend/tests/vector_leg_partial_honesty.test.mjs
//
// 守的是 `legHtml` 对 **`partial`** 这个状态的处理（2026-10-07 新增）。
//
// ## 为什么它值得单独一条判据
//
// `legHtml` 的结构是：`mismatch` / `partial` / `unknown` / `stale` 各有分支，
// 剩下**一切**落进最后的 `else`：
//
//     why = spec.name + '未建';
//     visible = '⚠ ' + spec.name + '未建';
//     …「恢复方式：重新导入论文」
//
// 后端在向量覆盖不足时给出 `partial`（实测 47867 块里 17056 块有向量 = 36%）。
// 一旦落进 `else`，界面说的是：
//
//     ⚠ 向量索引未建   +   恢复方式：重新导入论文
//
// 而真相是索引**建得好好的、只是没建完**，且重新导入论文**治不好**
// （导入仍写同一个模型的向量，还要再花几十分钟）。
// ⇒ 「把状态渲染成另一个原因」，正是同一文件里反复警告的那族。
//
// ⚠ 这条判据用的是「切出来 eval」而不是 node:vm 跑整个 papers.js：
//   `legHtml` 只依赖 `esc` + 传入的 `spec`，装置越小越不会因为缺件而恒绿。

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAPERS_JS = readFileSync(join(HERE, '..', 'js', 'papers.js'), 'utf8');

/** 按大括号配平切出完整函数源码。 */
function cutFn(marker) {
  const start = PAPERS_JS.indexOf(marker);
  assert.ok(start >= 0, 'papers.js 里找不到 ' + marker);
  let i = PAPERS_JS.indexOf('{', start);
  let depth = 0, inStr = null;
  for (let j = i; j < PAPERS_JS.length; j++) {
    const c = PAPERS_JS[j];
    if (inStr) {
      if (c === '\\') { j++; continue; }
      if (c === inStr) inStr = null;
      continue;
    }
    if (c === "'" || c === '"' || c === '`') { inStr = c; continue; }
    if (c === '{') depth++;
    else if (c === '}') { depth--; if (depth === 0) return PAPERS_JS.slice(start, j + 1); }
  }
  throw new Error(marker + ' 的大括号没配平');
}

const legHtmlSrc = cutFn('function legHtml(');
const esc = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');

const legHtml = eval('(' + legHtmlSrc + ')');

// 与 `papers.js` 里 `LEG_VECTOR` 同形；判据自己给一份，免得依赖模块级常量。
const SPEC = {
  key: 'vector',
  name: '向量索引',
  impact: '这条腿让检索能按语义找（换个说法也能命中），关着时只剩 BM25 关键词。',
  fixCmd: '',
  quiet: ['none'],
};

const legsOf = v => ({ body: { state: 'ok', rows: 1 }, meta: { state: 'ok', rows: 1 }, vector: v });

// ── 1. partial 绝不能被渲染成「未建」 ───────────────────────────────

test('partial 不许显示成「向量索引未建」', () => {
  const out = legHtml(
    legsOf({ state: 'partial', rows: 17056, covered: 17056, total: 47867,
             covered_pct: 35.63, remedy: 'python3 -m scripts.papers.backfill_embeddings' }),
    SPEC, 0);
  assert.ok(out, 'partial 必须有输出（这条腿半开着而界面一言不发 = 静默降级）');
  assert.ok(!out.includes('未建'),
    'partial 被渲染成「未建」：索引其实建好了，只是没建完。输出：' + out);
  // ⚠ 精确匹配那个**兜底补救语**，而不是「重新导入论文」这五个字：
  //   partial 的文案里**故意**写着「重新导入论文治不了这个」——
  //   否认它比不提它更有用。第一版断言 `!includes('重新导入论文')`
  //   于是把自己的好文案判成了红（当场判红，8/9）。
  //   ⇒ 「不许拿它当补救」与「不许提到它」是两件事，判据要分得开。
  assert.ok(!out.includes('恢复方式：重新导入论文'),
    'partial 把「重新导入论文」当成了补救：治不好，还白扔几十分钟。输出：' + out);
  assert.ok(/治不了|治不好/.test(out),
    'partial 应当明确说「重新导入论文治不了这个」，否则用户默认它就是出路：' + out);
});

test('partial 必须报出覆盖数字与百分比', () => {
  const out = legHtml(
    legsOf({ state: 'partial', rows: 17056, covered: 17056, total: 47867,
             covered_pct: 35.63, remedy: 'python3 -m scripts.papers.backfill_embeddings' }),
    SPEC, 0);
  assert.ok(/17056/.test(out), '没报「已覆盖多少块」：' + out);
  assert.ok(/47867/.test(out), '没报「一共多少块」：' + out);
  assert.ok(/35\.63/.test(out), '没报百分比：' + out);
});

test('partial 必须给出可照抄的补救命令', () => {
  const out = legHtml(
    legsOf({ state: 'partial', rows: 17056, covered: 17056, total: 47867,
             covered_pct: 35.63, remedy: 'python3 -m scripts.papers.backfill_embeddings' }),
    SPEC, 0);
  assert.ok(out.includes('backfill_embeddings'),
    'partial 没给补救命令，用户只知道坏了不知道怎么办：' + out);
});

test('partial 缺 covered/total 时不显示 NaN', () => {
  // 降级路径可能只给 rows。断言的是「不许把未知渲染成 NaN」。
  const out = legHtml(
    legsOf({ state: 'partial', rows: 17056 }), SPEC, 0);
  assert.ok(!/NaN/.test(out), '把未知渲染成了 NaN：' + out);
  assert.ok(!/undefined/.test(out), '把未知渲染成了 undefined：' + out);
});

// ── 2. unreachable：后端连不上（与 partial 是两件事） ─────────────

const UNREACHABLE = {
  state: 'unreachable', rows: 27520, models: ['bge-m3'], configured: 'bge-m3',
  covered: 27520, total: 47867, covered_pct: 57.49,
  backend: 'http://localhost:11434', backend_reachable: false,
  remedy: '让嵌入后端可达：`PAPER_EMBED_URL=<后端地址> python3 -m app.backend.server`',
};

test('unreachable 说的是「连不上」不是「覆盖不足」', () => {
  const out = legHtml(legsOf(UNREACHABLE), SPEC, 0);
  assert.ok(out, '后端连不上必须出声');
  assert.ok(!out.includes('未建'), '落进 else ⇒ 被说成「未建」：' + out);
  assert.ok(/连不上|不可达/.test(out),
    'unreachable 没把「连不上后端」说出来：' + out);
});

test('unreachable 不许把人指去补回填', () => {
  const out = legHtml(legsOf(UNREACHABLE), SPEC, 0);
  // 库里已经有向量了，缺的是「连得上」⇒ 补回填一点用没有。
  assert.ok(!out.includes('backfill_embeddings'),
    'unreachable 给了「补回填」当出路：治不好，库里本来就有向量。输出：' + out);
  assert.ok(out.includes('PAPER_EMBED_URL'),
    'unreachable 必须给出指向后端地址的可照抄办法：' + out);
});

test('unreachable 不许落进 partial 的文案', () => {
  const out = legHtml(legsOf(UNREACHABLE), SPEC, 0);
  assert.ok(!out.includes('仅覆盖'),
    'unreachable 被渲染成「仅覆盖 x%」⇒ 把「连不上」说成「不够」：' + out);
  assert.ok(!/补齐/.test(out),
    'unreachable 的文案在讲「补齐覆盖率」：那是 partial 的事。输出：' + out);
});

test('unreachable 的补救里不含会破坏属性的尖括号', () => {
  const out = legHtml(legsOf(Object.assign({}, UNREACHABLE,
    { remedy: 'PAPER_EMBED_URL=<a href="x">' })), SPEC, 0);
  assert.ok(!out.includes('<a href'), 'remedy 里的标签被原样渲染：' + out);
});

// ── 2b. busy：后端活着但慢到查询等不到（2026-10-07 晚实测新增） ──────
//
// 为什么必须与 unreachable 分开：真机上 `/health` 与 `/v1/models`
// 都是 0.0 秒的 200，而 `/v1/embeddings` 要 46~55 秒 —— 后端**活着**，
// 只是检索的 15 秒等不到它。渲染成「连不上」⇒ 处方是去配
// `PAPER_EMBED_URL`，**而那个变量实测已经配好了**。
// ⇒ 处方指向用户没做错的那件事，比诊断说错更坏。

const BUSY = {
  state: 'busy', rows: 28416, covered: 28416, total: 47867,
  covered_pct: 59.36,
  backend: 'http://127.0.0.1:11450',
  backend_state: 'busy',
  backend_detail: 'http://127.0.0.1:11450 连着（llama-server），但 15s 内算不出向量：timed out',
  // ⚠ 与 `library.py::_vector_leg` 的 busy 处方同形：它**不含**
  //   `PAPER_EMBED_URL`（实测那个变量已经配好了），也**不含**
  //   「等回填跑完就解了」—— 空闲的 11451 上单条同样要 59.4 秒，
  //   所以等回填（ETA 约 10 小时）解不了 busy。
  remedy: '给后端开 GPU（OLLAMA_NUM_GPU），或换一个算得更快的嵌入模型。' +
    '⚠ 等回填跑完解不了这个（空闲端口实测同样要 59 秒），它只是让查询能插队',
};

test('busy 说的是「后端在但慢」不是「连不上」', () => {
  const out = legHtml(legsOf(BUSY), SPEC, 0);
  assert.ok(out, 'busy 必须出声：库里几万条向量用不上而界面一言不发 = 静默降级');
  assert.ok(!out.includes('未建'), '落进 else ⇒ 被说成「未建」：' + out);
  assert.ok(/慢|等不到/.test(out),
    'busy 没把「慢到等不到」说出来 —— 用户会以为是后端挂了：' + out);
  assert.ok(!/连不上|不可达/.test(out),
    'busy 被说成「连不上」⇒ 后端其实活着（/health 0.0s 的 200）：' + out);
});

test('busy 不许把人指去配 PAPER_EMBED_URL', () => {
  const out = legHtml(legsOf(BUSY), SPEC, 0);
  // ⚠ 这条是本组里最要紧的：实测那个环境变量**已经配对了**，
  //   照着改不会有任何变化，于是「向量检索怎么不通」永远找不到原因。
  assert.ok(!out.includes('PAPER_EMBED_URL'),
    'busy 给了「配 PAPER_EMBED_URL」当出路，而实测那个变量已经配好了：' + out);
});

test('busy 不许落进 partial 的文案', () => {
  const out = legHtml(legsOf(BUSY), SPEC, 0);
  assert.ok(!out.includes('仅覆盖'),
    'busy 被渲染成「仅覆盖 x%」⇒ 把「等不到」说成「不够」：' + out);
  assert.ok(!out.includes('补齐'),
    'busy 的文案在讲「补齐覆盖率」：那是 partial 的事。输出：' + out);
});

test('busy 的补救必须转义（别让尖括号破属性）', () => {
  const out = legHtml(legsOf(Object.assign({}, BUSY,
    { remedy: '开 GPU，或把 <code>--parallel</code> 调大' })), SPEC, 0);
  assert.ok(!out.includes('<code>'),
    'busy 的 remedy 里的标签被原样渲染：' + out);
});

test('busy 与 unreachable 必须给出**不同**的文案', () => {
  const a = legHtml(legsOf(BUSY), SPEC, 0);
  const b = legHtml(legsOf(UNREACHABLE), SPEC, 0);
  assert.notStrictEqual(a, b,
    '两个状态渲染出同一段话 ⇒ 拆这个状态没有意义，界面分不出该做什么');
});

// ── 3. 反向锚点：既有语义不许被我改坏 ───────────────────────────────

test('ok 仍然什么都不渲染', () => {
  assert.strictEqual(
    legHtml(legsOf({ state: 'ok', rows: 47867, covered: 47867, total: 47867 }), SPEC, 0),
    '', '满覆盖时挂指示器是把正常状态渲染成故障');
});

test('none 仍然静默（它不是故障）', () => {
  assert.strictEqual(legHtml(legsOf({ state: 'none', rows: 0 }), SPEC, 0), '',
    '当前模型一条向量都没有不是故障，统计行已经如实写着「🔍 关键词检索」');
});

test('missing 仍然显示「未建」—— partial 分支不许抢它的活', () => {
  const out = legHtml(legsOf({ state: 'missing', rows: 0 }), SPEC, 0);
  assert.ok(out.includes('未建'),
    'missing（表都没有）被 partial 分支截胡了：' + out);
});

test('mismatch 仍然走它自己的分支', () => {
  const out = legHtml(
    legsOf({ state: 'mismatch', rows: 0, models: ['qwen3'], configured: 'bge-m3' }),
    SPEC, 0);
  assert.ok(out.includes('对不上'), 'mismatch 的专用文案被抢了：' + out);
  assert.ok(!out.includes('未建'), 'mismatch 不该说成未建：' + out);
});

test('输出经过转义', () => {
  const out = legHtml(
    legsOf({ state: 'partial', rows: 1, covered: 1, total: 2,
             covered_pct: 50, remedy: '<img src=x onerror=alert(1)>' }),
    SPEC, 0);
  assert.ok(!out.includes('<img'), 'remedy 里的标签被原样渲染进 HTML：' + out);
  assert.ok(out.includes('&lt;img'), '没有转义成实体：' + out);
});