import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import {Element, walk} from './helpers/workflow-dom.mjs';

import { ensureUtilInContext } from './helpers/load-util.mjs';
const client = name => readFileSync(new URL(`../js/${name}.js`, import.meta.url), 'utf8');
const source = client('blog-tracker');
const SOURCES = '/api/proactive/blog-sources';
const SCANS = '/api/proactive/blog-scans';
const INGEST = '/api/proactive/blog-ingest';
const PROJECTS = '/api/research-projects';
const URL_A = 'https://example.org/blog/new?x=1&y=2';
const URL_B = 'https://example.org/blog/old';
const ai = {id: 'ai/lab', name: 'AI 实验室', url: 'https://example.org/blog', category: 'ai_research', kind: 'rss', enabled: true, is_preset: true};
const vision = {id: 'vision', name: '视觉日志', url: 'https://example.net', category: 'world_model_3d', kind: 'html', enabled: false, last_error: '连接超时'};
const article = {url: URL_A, source_id: ai.id, source_name: ai.name, title: '推理 & 实验', published: '2026-11-28', summary: '实验摘要'};
const older = {url: URL_B, source_id: vision.id, source_name: vision.name, title: '三维重建', published: '2026-11-27', in_library: true};
const state = (sources = [ai, vision], posts = [older, article]) => ({
  status: 'ok', sources, posts, total_sources: sources.length, enabled_sources: sources.filter(s => s.enabled).length
});
const response = (data, status = 200) => ({ok: status < 400, status, json: async () => structuredClone(data)});
const settle = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}

async function harness(handler = () => undefined, integration = false) {
  const doc = new Element('document');
  doc.innerHTML = integration ? '<div id="proactive-list"></div>' : '<div id="host"></div>';
  const el = id => doc.querySelector('#' + id);
  doc.getElementById = el;
  const calls = [], timeouts = [];
  const fetch = async (path, {method = 'GET', body} = {}) => {
    const call = {path, method, body: body ? JSON.parse(body) : undefined};
    calls.push(call);
    const result = await handler(call);
    if (result) return result;
    if (path === SOURCES && method === 'GET') return response(state());
    throw new Error('测试未提供响应 ' + path);
  };
  const window = {setInterval: () => 1};
  const ctx = ensureUtilInContext(vm.createContext({
    window, document: doc, fetch, URL, AbortController, clearTimeout,
    setTimeout(fn, ms) { timeouts.push(ms); return setTimeout(fn, ms); }
  }));
  vm.runInContext(source, ctx);
  if (integration) {
    vm.runInContext(client('proactive-client'), ctx);
    await doc.emit('DOMContentLoaded');
    await window.ProactiveClient.switchTab('papers');
    await settle();
  } else {
    assert.doesNotThrow(() => window.BlogTracker.mount(null));
    await window.BlogTracker.mount(el('host'));
  }
  const buttons = action => doc.querySelectorAll('[data-blog-action]').filter(n => n.dataset.blogAction === action);
  return {doc, el, calls, timeouts, window, buttons, button: (action, id) => buttons(action).find(n => !id || n.dataset.id === id)};
}

test('分组列表、链接和错误状态可见，文章按日期取最近 15 篇并可筛选和展开', async () => {
  const extras = Array.from({length: 15}, (_, i) => ({
    ...older, url: `https://example.net/post/${i}`, title: `旧文 ${i}`, published: '2026-10-01'
  }));
  const h = await harness(() => response(state([ai, vision], [...extras, older, article])));
  assert.match(h.el('blog-stats').textContent, /已启用 1 \/ 2 个博客源 · 已收录最新文章 17 篇/);
  assert.match(h.el('blog-sources').textContent, /AI 科研.*RSS.*预置源.*世界模型与 3D.*HTML.*扫描失败：连接超时/s);
  assert.equal(h.doc.querySelector('details').open, true);
  assert.equal(h.el('blog-posts').querySelectorAll('article').length, 15);
  const first = h.el('blog-posts').querySelector('article');
  assert.match(first.textContent, /推理 & 实验.*AI 实验室.*2026-11-28.*实验摘要/s);
  assert.equal(first.querySelector('a').href, URL_A);
  assert.equal(first.querySelector('a').target, '_blank');
  assert.equal(first.querySelector('a').rel, 'noopener noreferrer');
  await h.el('blog-expand').emit('click');
  assert.equal(h.el('blog-posts').querySelectorAll('article').length, 17);
  await h.el('blog-expand').emit('click');
  assert.equal(h.el('blog-posts').querySelectorAll('article').length, 15);
  h.el('blog-filter').value = ai.id;
  await h.el('blog-filter').emit('change');
  assert.equal(h.el('blog-posts').querySelectorAll('article').length, 1);
  assert.equal(h.el('blog-expand').hidden, true);
});

test('添加 RSS、启用源、删除及恢复预置源按契约发送请求', async () => {
  const custom = {id: 'new', name: '我的博客', url: 'https://example.net/feed.xml', category: 'custom', kind: 'rss', enabled: true};
  const h = await harness(({path, method}) => {
    if (method === 'POST' && path === SOURCES) return response({status: 'ok', source: custom});
    if (method === 'PUT') return response({status: 'ok', source: {...ai, enabled: false}});
    if (method === 'DELETE') return response({status: 'ok', deleted: custom.id});
    if (path.endsWith('/reset-presets')) return response({status: 'ok', added: 1, sources: [ai, vision]});
  });
  await h.el('blog-add').emit('click');
  assert.equal(h.el('blog-add-form').hidden, false);
  h.el('blog-source-name').value = ' 我的博客 ';
  h.el('blog-source-url').value = custom.url;
  h.el('blog-source-category').value = 'custom';
  h.el('blog-source-kind').value = 'rss';
  await h.el('blog-add-form').emit('submit');
  assert.deepEqual(h.calls.at(-1), {path: SOURCES, method: 'POST', body: {
    name: custom.name, url: custom.url, category: 'custom', kind: 'rss'
  }});
  assert.equal(h.el('blog-add-form').hidden, true);
  assert.match(h.el('blog-sources').textContent, /自定义.*我的博客/s);
  await h.button('toggle', ai.id).emit('click');
  assert.deepEqual(h.calls.at(-1), {path: SOURCES + '/ai%2Flab', method: 'PUT', body: {enabled: false}});
  assert.equal(h.button('toggle', ai.id).textContent, '启用');
  await h.button('delete', custom.id).emit('click');
  assert.equal(h.calls.at(-1).method, 'DELETE');
  assert.equal(h.button('delete', custom.id), undefined);
  await h.el('blog-reset').emit('click');
  assert.deepEqual(h.calls.at(-1), {path: SOURCES + '/reset-presets', method: 'POST', body: undefined});
  assert.match(h.el('blog-status').textContent, /已恢复 1 个预置博客源/);
  assert.equal(h.button('toggle', ai.id).textContent, '暂停');
});

test('全部及单源扫描应用服务端快照并显示失败原因', async () => {
  const gate = deferred();
  const newPost = {...article, title: '扫描发现的新文章'};
  const h = await harness(({path}) => path === SCANS ? gate.promise : undefined);
  const all = h.el('blog-scan-all').emit('click');
  assert.equal(h.el('blog-scan-all').textContent, '正在扫描…');
  assert.equal(h.el('blog-scan-all').disabled, true);
  await h.el('blog-scan-all').emit('click');
  assert.equal(h.calls.filter(c => c.path === SCANS).length, 1);
  assert.deepEqual(h.calls.at(-1), {path: SCANS, method: 'POST', body: {source_id: null}});
  gate.resolve(response({
    ...state([ai, vision], [newPost]), scanned: 2, succeeded: 1, failed: 1, new_posts: 1,
    results: [{source_id: vision.id, name: vision.name, ok: false, count: 0, error: 'RSS 不可用'}]
  }));
  await all;
  assert.match(h.el('blog-status').textContent, /成功 1 · 失败 1 · 新发现 1 篇.*视觉日志：RSS 不可用/);
  assert.match(h.el('blog-posts').textContent, /扫描发现的新文章/);
  await h.button('scan', vision.id).emit('click');
  assert.deepEqual(h.calls.at(-1).body, {source_id: vision.id});
  assert.equal(h.timeouts.filter(ms => ms === 60000).length, 2);
});

test('删除回执字段有差异时重读列表，确认博客源和对应文章移除', async () => {
  let deleted = false;
  const h = await harness(({path, method}) => {
    if (method === 'DELETE') {
      deleted = true;
      return response({status: 'ok', source_id: ai.id});
    }
    if (path === SOURCES && deleted) return response(state([vision], [older]));
  });
  await h.button('delete', ai.id).emit('click');
  assert.equal(h.calls.at(-1).path, SOURCES);
  assert.equal(h.button('delete', ai.id), undefined);
  assert.doesNotMatch(h.el('blog-posts').textContent, /推理 & 实验/);
  assert.match(h.el('blog-status').textContent, /已删除博客源/);
});

test('手动入库立即更新文章，重复回执明确，部分向量化如实显示', async () => {
  const gate = deferred();
  const h = await harness(({path, body}) => {
    if (path === INGEST && body.url === URL_A) return gate.promise;
    if (path === INGEST) return response({status: 'ok', result: 'duplicate', paper_id: 'existing', total_chunks: 9, embedded_chunks: 9, embed_status: 'ok'});
  });
  h.el('blog-ingest-url').value = URL_A;
  const manual = h.el('blog-ingest-btn').emit('click');
  assert.equal(h.el('blog-ingest-btn').disabled, true);
  assert.equal(h.button('ingest').disabled, true);
  assert.deepEqual(h.calls.at(-1), {path: INGEST, method: 'POST', body: {url: URL_A, source_name: ai.name, embed: true}});
  gate.resolve(response({
    status: 'ok', result: 'added', paper_id: 'new', title: 'Plato’s Key', url: URL_A,
    total_chunks: 18, embedded_chunks: 14, embed_status: 'partial'
  }));
  await manual;
  assert.match(h.el('blog-ingest-status').textContent, /已入库《Plato’s Key》 · 18 块正文 \/ 14 条向量 · 向量化未完成/);
  assert.match(h.el('blog-posts').querySelector('article').textContent, /✅ 已在论文库.*18 块正文 \/ 14 条向量/s);
  assert.equal(h.button('ingest'), undefined);
  h.el('blog-ingest-url').value = 'https://unlisted.example/post';
  await h.el('blog-ingest-form').emit('submit');
  assert.deepEqual(h.calls.at(-1).body, {url: 'https://unlisted.example/post', embed: true});
  assert.equal(h.el('blog-ingest-status').textContent, '该文章已在论文库中');
  assert.equal(h.timeouts.filter(ms => ms === 90000).length, 2);
});

test('文章单条入库失败可重试，成功徽章不会被较早发出的扫描覆盖', async () => {
  const gate = deferred();
  let attempts = 0;
  const h = await harness(({path}) => {
    if (path === SCANS) return gate.promise;
    if (path === INGEST && ++attempts === 1) return response({detail: '源站返回 403 <img src=x>'}, 502);
    if (path === INGEST) return response({
      status: 'ok', result: 'added', paper_id: 'new', total_chunks: 18, embedded_chunks: 17, embed_status: 'ok'
    });
  });
  const scanning = h.el('blog-scan-all').emit('click');
  await h.button('ingest').emit('click');
  assert.match(h.el('blog-posts').textContent, /入库失败：源站返回 403 <img src=x>/);
  assert.equal(h.doc.querySelector('img'), null);
  assert.equal(h.button('ingest').disabled, false);
  await h.button('ingest').emit('click');
  gate.resolve(response({...state(), scanned: 1, succeeded: 1, failed: 0, new_posts: 0, results: []}));
  await scanning;
  assert.match(h.el('blog-posts').querySelector('article').textContent, /✅ 已在论文库.*18 块正文 \/ 17 条向量/s);
  assert.doesNotMatch(h.el('blog-posts').textContent, /向量化未完成/);
  assert.equal(h.button('ingest'), undefined);
});

test('活跃课题供两种入库方式选择，状态和文章卡片显示文献架回执', async () => {
  const project = {id: 'active', title: '推理 & 视觉', status: 'active'};
  const archived = {id: 'archived', title: '已结束课题', status: 'archived'};
  const manualUrl = 'https://example.org/manual';
  const h = await harness(({path, body}) => {
    if (path === PROJECTS) return response({status: 'ok', projects: [project, archived], stages: []});
    if (path === INGEST) {
      const changed = body.url !== manualUrl;
      return response({
        status: 'ok', result: changed ? 'added' : 'duplicate', paper_id: 'saved',
        shelf: {status: 'ok', project_id: project.id, action: 'add', changed}
      });
    }
  });
  await settle();
  const select = h.el('blog-project-select');
  assert.equal(select.value, '');
  assert.deepEqual(select.querySelectorAll('option').map(o => [o.value, o.textContent]), [
    ['', '仅入论文库（不加入课题）'], [project.id, project.title]
  ]);
  select.value = project.id;
  h.el('blog-ingest-url').value = manualUrl;
  await h.el('blog-ingest-form').emit('submit');
  assert.deepEqual(h.calls.at(-1).body, {url: manualUrl, embed: true, project_id: project.id});
  assert.match(h.el('blog-ingest-status').textContent, /该文章已在论文库中 · 已在课题文献架中《推理 & 视觉》/);
  await h.button('ingest').emit('click');
  assert.deepEqual(h.calls.at(-1).body, {url: URL_A, embed: true, source_name: ai.name, project_id: project.id});
  assert.match(h.el('blog-posts').querySelector('article').textContent, /已在论文库.*已加入课题文献架《推理 & 视觉》/s);
});

for (const projectResponse of [undefined, response({detail: '课题服务不可用'}, 503)]) {
  test(`课题列表${projectResponse ? '返回错误' : '缺少接口'}时仍能读取博客并仅入论文库`, async () => {
    const h = await harness(({path}) => {
      if (path === PROJECTS) return projectResponse;
      if (path === INGEST) return response({status: 'ok', result: 'added', paper_id: 'saved'});
    });
    await settle();
    assert.match(h.el('blog-sources').textContent, /AI 实验室/);
    assert.match(h.el('blog-posts').textContent, /推理 & 实验/);
    assert.equal(h.el('blog-status').textContent, '');
    assert.deepEqual(h.el('blog-project-select').querySelectorAll('option').map(o => o.value), ['']);
    await h.button('ingest').emit('click');
    assert.deepEqual(h.calls.at(-1).body, {url: URL_A, embed: true, source_name: ai.name});
  });
}

test('危险来源和文章 URL 不产生外链或入库动作，动态文本保持原样', async () => {
  const bad = 'javascript:alert(1)';
  const payload = '<img src=x onerror=alert(1)> "实验"';
  const h = await harness(() => response(state(
    [{...ai, url: bad, name: payload}],
    [{...article, url: bad, title: payload, summary: payload, source_name: payload}]
  )));
  assert.equal(h.doc.querySelectorAll('a').length, 0);
  assert.equal(walk(h.doc).filter(node => node.tag === 'img').length, 0);
  assert.ok(h.el('blog-posts').textContent.includes(payload));
  assert.ok(h.el('blog-sources').textContent.includes(payload));
  assert.equal(h.button('ingest'), undefined);
  h.el('blog-ingest-url').value = bad;
  await h.el('blog-ingest-btn').emit('click');
  assert.match(h.el('blog-ingest-status').textContent, /请输入有效/);
  assert.deepEqual(h.calls.map(call => call.path), [SOURCES, PROJECTS]);
});

test('加载失败给出可重试提示，手动入库入口仍然可用', async () => {
  let reads = 0;
  const h = await harness(({path}) => path === SOURCES && ++reads === 1
    ? response({detail: '数据暂不可用'}, 503) : undefined);
  assert.match(h.el('blog-status').textContent, /读取博客追踪失败：数据暂不可用/);
  assert.equal(h.el('blog-scan-all').disabled, true);
  assert.equal(h.el('blog-ingest-btn').disabled, false);
  await h.el('blog-retry').emit('click');
  assert.match(h.el('blog-stats').textContent, /已启用 1 \/ 2/);
  assert.equal(h.el('blog-retry').hidden, true);
});

test('每日发现挂载在扫描历史之后，切换论文快照保留同一博客面板和输入', async () => {
  const scanId = 'a'.repeat(32);
  const h = await harness(({path}) => {
    if (path === '/api/proactive/paper-scans/history?limit=20') return response({
      status: 'ok', items: [{id: scanId, state: 'succeeded', paper_count: 0, result_status: 'ok'}], next_cursor: null
    });
    if (path === '/api/proactive/paper-alerts') return response({alerts: [], subscriptions: []});
    if (path === `/api/proactive/paper-scans/${scanId}/papers`) return response({alerts: [], subscriptions: [], scan_id: scanId});
  }, true);
  const children = h.el('proactive-list').children;
  assert.equal(children[children.indexOf(h.el('pro-paper-history')) + 1], h.el('pro-blog-tracker'));
  const input = h.el('blog-ingest-url');
  input.value = URL_A;
  h.el('pro-scan-history').value = scanId;
  await h.el('pro-scan-history').emit('change');
  await settle();
  assert.ok(h.calls.some(c => c.path.endsWith(`/${scanId}/papers`)));
  assert.equal(h.el('blog-ingest-url'), input);
  assert.equal(input.value, URL_A);
  await h.window.ProactiveClient.switchTab('daily');
  await h.window.ProactiveClient.switchTab('papers');
  assert.equal(h.el('blog-ingest-url'), input);
  assert.equal(h.calls.filter(c => c.path === SOURCES).length, 1);
});
