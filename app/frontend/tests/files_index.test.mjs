import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import './helpers/mini-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const script = readFileSync(new URL('../js/files-index.js', import.meta.url), 'utf8');
const statsResponse = {
  status: 'ok', papers: 137, with_fulltext: 42, chunks: 420, embedded: 395,
  index_legs: {vector: {state: 'partial', rows: 315, configured: 'bge-m3', covered_pct: 75}},
};
const arxiv = {
  id: 'arxiv:2605.12345', title: 'Retrieval Methods', title_zh: '检索方法', authors: ['Lin Chen'],
  source: 'arxiv', year: 2026, has_fulltext: true, fulltext_kind: 'txt',
  local_txt: '/private/papers/retrieval.txt',
  vector: {chunks: 10, vectors: 8, semantic_ok: true},
};
const blog = {
  id: 'blog:ranking', title: 'Ranking notes', source: 'blog', fulltext_kind: 'chunks',
  body_grade: 'body', vector: {chunks: 6, vectors: 2},
};
const abstract = {
  id: 'manual:2', title: 'Abstract only', source: 'manual', fulltext_kind: 'chunks',
  body_grade: 'abstract_only', chunk_count: 1, embedded_chunks: 0,
};
const ok = data => ({ok: true, json: async () => data});

function harness({papers = [arxiv, blog, abstract], fetchList, fetchStats, fetchDetail, onboarding = true} = {}) {
  const {mkEl, makeDocument} = globalThis.MiniDom;
  const root = mkEl({id: 'files-list'});
  // MiniDom 不解析 innerHTML，预置事件挂载所需的稳定节点。
  const regions = Object.fromEntries(['stats', 'toolbar', 'search', 'status', 'list', 'pager']
    .map(name => [name, mkEl({cls: 'fi-' + name})]));
  const input = mkEl({id: 'fi-search'});
  Object.values(regions).forEach(node => root.appendChild(node));
  regions.search.appendChild(input);
  const filters = Object.fromEntries(['all', 'full', 'missing', 'arxiv', 'blog'].map(name => [
    name, mkEl({attrs: {'data-fi-filter': name}, dataset: {fiFilter: name}}),
  ]));
  Object.values(filters).forEach(node => regions.toolbar.appendChild(node));
  const modal = mkEl({id: 'onboarding-modal'});
  const {document} = makeDocument(onboarding ? [root, modal] : [root]);
  document.createElement = () => mkEl();

  const calls = [];
  const actions = [];
  const ctx = ensureUtilInContext(vm.createContext({
    document, URLSearchParams, AbortController,
    fetch: async (url, {signal} = {}) => {
      const parsed = new URL(url, 'http://localhost');
      calls.push({url: parsed, signal});
      if (parsed.pathname === '/api/papers/stats') return fetchStats ? fetchStats() : ok(statsResponse);
      if (parsed.pathname !== '/api/papers') {
        assert.ok(fetchDetail, 'Unexpected detail request: ' + parsed.pathname);
        return fetchDetail(parsed.pathname);
      }
      const params = parsed.searchParams;
      if (fetchList) return fetchList(params, signal);
      if (params.has('q')) return ok({status: 'ok', total: 0, papers: []});
      const source = params.get('source');
      const rows = papers.filter(item => !source || item.source === source);
      const offset = Number(params.get('offset'));
      const limit = Number(params.get('limit'));
      return ok({status: 'ok', total: rows.length, papers: rows.slice(offset, offset + limit)});
    },
    openOnboarding: onboarding ? () => actions.push(['onboarding']) : undefined,
    PaperAdd: {open: () => actions.push(['add'])},
    Chat: {setActivity: view => actions.push(['view', view])},
    ReadingWorkbench: {openPaper: id => actions.push(['reading', id])},
    Papers: {openPaper: id => actions.push(['papers', id])},
  }));
  ctx.window = ctx;
  vm.runInContext(script, ctx);

  function click(region, action, rowIndex) {
    const control = filters[action] || mkEl({dataset: {fiAction: action}});
    control.closest = selector => selector === '[data-fi-row]' && rowIndex !== undefined
      ? {dataset: {fiRow: String(rowIndex)}} : null;
    control.replaceWith = node => { control.replacement = node; };
    const event = {target: {closest: () => control}};
    return Promise.resolve(regions[region]._evts.click[0](event)).then(() => control);
  }
  return {
    root, calls, actions, regions, filters, files: ctx.FilesIndex, click,
    search(query) {
      input.value = query;
      let prevented = false;
      const result = regions.search._evts.submit[0]({preventDefault() { prevented = true; }});
      assert.equal(prevented, true);
      return result;
    },
  };
}

test('从统计接口显示四项真实指标、当前模型和覆盖率，刷新时复用面板', async () => {
  const h = harness();
  await h.files.mount();
  assert.match(h.regions.stats.innerHTML, /已索引条目总数<\/dt><dd>137/);
  assert.match(h.regions.stats.innerHTML, /本地全文数<\/dt><dd>42/);
  assert.match(h.regions.stats.innerHTML, /正文切块总数<\/dt><dd>420/);
  assert.match(h.regions.stats.innerHTML, /当前模型向量数<\/dt><dd>315/);
  assert.match(h.regions.stats.innerHTML, /bge-m3 · 覆盖 75% · 部分覆盖/);
  await h.click('toolbar', 'refresh');
  assert.equal(h.calls.filter(call => call.url.pathname === '/api/papers/stats').length, 2);
  assert.equal(h.regions.toolbar._evts.click.length, 1);
});

test('统计失败与降级时显示原因，列表仍独立工作，未知向量不显示占位零', async () => {
  for (const failure of [
    () => { throw new Error('连接中断'); },
    () => ({ok: false, status: 503}),
    () => ok({status: 'ok', degraded: true, degraded_reason: '库暂不可读', papers: 0, chunks: 0}),
  ]) {
    const h = harness({fetchStats: failure});
    await h.files.refresh(h.root);
    assert.match(h.regions.stats.textContent, /索引统计暂不可用 · (连接中断|请求失败（HTTP 503）|库暂不可读)/);
    assert.doesNotMatch(h.regions.stats.textContent, /\b0\b/);
    assert.equal(h.regions.stats.innerHTML, '');
    assert.match(h.regions.list.innerHTML, /检索方法/);
  }
  const h = harness({fetchStats: () => ok({
    ...statsResponse, index_legs: {vector: {state: 'unknown', rows: 0}},
  })});
  await h.files.mount();
  assert.match(h.regions.stats.innerHTML, /当前模型向量数<\/dt><dd>—<\/dd>/);
  assert.match(h.regions.stats.innerHTML, /状态未知/);
});

test('按实际响应显示来源、全文档和向量覆盖，全文与来源筛选一致', async () => {
  const h = harness();
  await h.files.mount();
  let html = h.regions.list.innerHTML;
  for (const value of ['Retrieval Methods', '检索方法', 'arXiv', '2026', '科研博客', '本地 PDF',
    '有全文 · txt', '有全文 · chunks', '仅摘要', '有向量', '部分向量', '无向量',
    '10 块 / 8 向量', 'retrieval.txt']) assert.ok(html.includes(value), value);
  assert.doesNotMatch(html, /\/private\/papers/);

  await h.click('toolbar', 'full');
  html = h.regions.list.innerHTML;
  assert.match(html, /Retrieval Methods/);
  assert.match(html, /Ranking notes/);
  assert.doesNotMatch(html, /Abstract only/);
  assert.equal(h.filters.full.getAttribute('aria-pressed'), 'true');

  await h.click('toolbar', 'missing');
  assert.match(h.regions.list.innerHTML, /Abstract only/);
  assert.doesNotMatch(h.regions.list.innerHTML, /Retrieval Methods|Ranking notes/);
  assert.equal(h.filters.full.getAttribute('aria-pressed'), 'false');

  await h.click('toolbar', 'blog');
  assert.equal(h.calls.at(-1).url.searchParams.get('source'), 'blog');
  assert.match(h.regions.list.innerHTML, /Ranking notes/);
  assert.doesNotMatch(h.regions.list.innerHTML, /Retrieval Methods|Abstract only/);
});

test('提交搜索传入编码后的 q 并从目录补全标题、作者、ID 和路径命中', async () => {
  const h = harness({fetchList: params => ok({
    status: 'ok', total: params.has('q') ? 0 : 2, papers: params.has('q') ? [] : [arxiv, blog],
  })});
  await h.files.mount();
  for (const query of ['检索方法', 'Lin Chen', 'arxiv:2605.12345', '/private/papers/retrieval.txt']) {
    await h.search('  ' + query + '  ');
    assert.equal(h.calls.at(-2).url.searchParams.get('q'), query);
    assert.equal(h.calls.at(-2).url.searchParams.get('offset'), '0');
    assert.match(h.regions.list.innerHTML, /Retrieval Methods/);
    assert.doesNotMatch(h.regions.list.innerHTML, /Ranking notes/);
  }

  const hits = harness({fetchList: params => {
    const papers = params.has('q') ? [arxiv, blog] : [arxiv, blog, abstract];
    return ok({status: 'ok', total: papers.length, papers});
  }});
  await hits.files.mount();
  await hits.search('Retrieval Methods');
  assert.equal(hits.regions.list.innerHTML.match(/Retrieval Methods/g).length, 1);
  assert.match(hits.regions.list.innerHTML, /Ranking notes/);
});

test('精读与论文库把原始 ID 传给现有工作台，导入走可用入口', async () => {
  const h = harness();
  await h.files.mount();
  assert.match(h.regions.list.innerHTML, />精读<\/button>/);
  assert.match(h.regions.list.innerHTML, />论文库<\/button>/);
  await h.click('list', 'reading', 0);
  await h.click('list', 'papers', 1);
  await h.click('toolbar', 'import');
  assert.deepEqual(h.actions, [
    ['view', 'reading'], ['reading', arxiv.id], ['view', 'papers'], ['papers', blog.id], ['onboarding'],
  ]);
  const fallback = harness({onboarding: false});
  await fallback.files.mount();
  await fallback.click('toolbar', 'import');
  assert.deepEqual(fallback.actions, [['view', 'papers'], ['add']]);
});

test('分页按 50 条推进 offset，全文筛选覆盖后续目录页', async () => {
  const papers = Array.from({length: 117}, (_, i) => ({
    ...abstract, id: 'abstract:' + i, title: 'Item ' + i,
  }));
  papers.push(arxiv);
  const h = harness({papers});
  await h.files.mount();
  assert.match(h.regions.pager.innerHTML, /第 1 \/ 3 页/);
  await h.click('pager', 'next');
  assert.equal(h.calls.at(-1).url.searchParams.get('offset'), '50');
  assert.match(h.regions.pager.innerHTML, /第 2 \/ 3 页/);
  assert.match(h.regions.list.innerHTML, /Item 50/);
  await h.click('pager', 'prev');
  assert.equal(h.calls.at(-1).url.searchParams.get('offset'), '0');

  await h.click('toolbar', 'full');
  assert.equal(h.calls.at(-1).url.searchParams.get('offset'), '100');
  assert.match(h.regions.list.innerHTML, /Retrieval Methods/);
  assert.doesNotMatch(h.regions.list.innerHTML, /Item \d/);
  assert.equal(h.regions.pager.innerHTML, '');
});

test('迟到的请求即使忽略取消信号也不能覆盖最新筛选结果', async () => {
  let finishOld;
  const h = harness({fetchList: params => params.has('source')
    ? ok({status: 'ok', total: 1, papers: [blog]})
    : new Promise(resolve => { finishOld = resolve; })});
  const first = h.files.mount();
  await h.click('toolbar', 'blog');
  assert.equal(h.calls[1].signal.aborted, true);
  finishOld(ok({status: 'ok', total: 1, papers: [arxiv]}));
  await first;
  assert.match(h.regions.list.innerHTML, /Ranking notes/);
  assert.doesNotMatch(h.regions.list.innerHTML, /Retrieval Methods/);
});

test('动态标题和路径转义，详情文件名作为纯文本插入', async () => {
  const malicious = {...arxiv, title: '<img src=x onerror="boom">', local_txt: 'C:\\local\\<bad>&.txt'};
  const detailOnly = {...arxiv, id: 'doi:10/123', local_txt: undefined};
  const h = harness({
    papers: [malicious, detailOnly],
    fetchDetail: path => {
      assert.equal(path, '/api/papers/doi%3A10%2F123');
      return ok({status: 'ok', meta: {dpr_txt: '/local/<detail>&.txt'}});
    },
  });
  await h.files.mount();
  assert.match(h.regions.list.innerHTML, /&lt;img src=x onerror=&quot;boom&quot;&gt;/);
  assert.match(h.regions.list.innerHTML, /&lt;bad&gt;&amp;\.txt/);
  assert.doesNotMatch(h.regions.list.innerHTML, /<img|<bad>|C:\\local/);
  const path = await h.click('list', 'path', 1);
  assert.equal(path.replacement.textContent, '<detail>&.txt');
  assert.equal(path.replacement.innerHTML, '');
  await h.search('<detail>&.txt');
  assert.match(h.regions.list.innerHTML, /&lt;detail&gt;&amp;\.txt/);
});
