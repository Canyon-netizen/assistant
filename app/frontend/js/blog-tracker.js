/* 每日发现的科研博客订阅、扫描与入库。 */
(function () {
  'use strict';

  const API = '/api/proactive/';
  const SOURCES = 'blog-sources';
  const PROJECTS = '/api/research-projects';
  const libraryOnly = '仅入论文库（不加入课题）';
  const PREVIEW = 15;
  const categories = {ai_research: 'AI 科研', world_model_3d: '世界模型与 3D', custom: '自定义'};
  const modes = {auto: '自动', rss: 'RSS', html: 'HTML'};
  const modeOptions = {auto: '自动识别', rss: 'RSS / Atom', html: 'HTML 列表页'};
  const vectorNotes = {partial: '向量化未完成', unavailable: '向量服务不可用', skipped: '未生成向量'};

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function httpUrl(value) {
    const text = String(value ?? '').trim();
    if (!/^https?:\/\//i.test(text)) return '';
    try { return new URL(text).href; } catch { return ''; }
  }

  function link(value, label) {
    const url = httpUrl(value);
    return url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : esc(label);
  }

  function dateOf(value) {
    if (!value) return new Date(NaN);
    return new Date(typeof value === 'number' && Math.abs(value) < 1e12 ? value * 1000 : value);
  }

  function displayDate(value, withTime = false) {
    const date = dateOf(value);
    if (!withTime && typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    return Number.isNaN(+date) ? '' : withTime ? date.toLocaleString('zh-CN') : date.toLocaleDateString('zh-CN');
  }

  function options(entries, selected) {
    return Array.from(entries, ([value, label]) =>
      `<option value="${esc(value)}"${value === selected ? ' selected' : ''}>${esc(label)}</option>`).join('');
  }

  async function request(path, method = 'GET', body, timeout = 15000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const init = {method, signal: controller.signal};
      if (body !== undefined) {
        init.headers = {'Content-Type': 'application/json'};
        init.body = JSON.stringify(body);
      }
      const response = await fetch(path.startsWith('/') ? path : API + path, init);
      const data = await response.json().catch(() => null);
      if (!response.ok || data?.status !== 'ok') {
        const detail = data?.detail || data?.error || data?.message;
        const reason = Array.isArray(detail) ? detail.map(item => item?.msg || item).join('；') : detail;
        throw new Error(reason || (response.ok ? '无法识别服务响应' : `HTTP ${response.status}`));
      }
      return data;
    } catch (error) {
      if (controller.signal.aborted) throw new Error('请求超时，请稍后重试');
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function setup(root) {
    const el = id => root.querySelector('#' + id);
    let sources = [], posts = [];
    let loaded = false, sourceBusy = '', scanningId = null, filter = '', expanded = false;
    let manualPending = false;
    const pending = new Set();
    const ingested = new Map();
    const ingestErrors = new Map();
    const projectTitles = new Map();
    const projectSelect = el('blog-project-select');

    async function loadProjects() {
      try {
        const {projects} = await request(PROJECTS);
        if (!Array.isArray(projects)) return;
        for (const project of projects) {
          if (project?.id && project.title && project.status !== 'archived') {
            projectTitles.set(project.id, project.title);
          }
        }
        projectSelect.innerHTML = options([['', libraryOnly], ...projectTitles], projectSelect.value);
      } catch (_) {
        // 课题列表不可用时仍可正常读取和入库博客。
      }
    }

    function renderSources() {
      el('blog-scan-all').disabled = !!sourceBusy || !loaded || !sources.some(source => source.enabled);
      el('blog-scan-all').textContent = sourceBusy === 'scan' && scanningId === null ? '正在扫描…' : '🔄 扫描全部博客';
      el('blog-reset').disabled = !!sourceBusy;
      el('blog-add-submit').disabled = !!sourceBusy;
      el('blog-stats').textContent = loaded
        ? `已启用 ${sources.filter(source => source.enabled).length} / ${sources.length} 个博客源 · 已收录最新文章 ${posts.length} 篇`
        : '博客源与文章数量待确认';
      el('blog-sources').innerHTML = Object.entries(categories).map(([category, label]) => {
        const group = sources.filter(source => (Object.hasOwn(categories, source.category) ? source.category : 'custom') === category);
        if (!group.length) return '';
        return `<h4>${esc(label)}</h4>${group.map(source => {
          const id = esc(source.id);
          const updated = displayDate(source.last_scanned_at, true);
          const scanStatus = source.last_error
            ? `扫描失败：${source.last_error}`
            : ({ok: '扫描成功', failed: '扫描失败', error: '扫描失败'}[source.last_status]
              || (updated ? '已扫描' : '尚未扫描'));
          const disabled = sourceBusy ? ' disabled' : '';
          return `<div class="blog-tracker-row">
            <div class="blog-tracker-copy">
              <strong>${link(source.url, source.name || source.url)}</strong>
              <span class="blog-tracker-badge">${esc(label)}</span>
              <span class="blog-tracker-meta">${esc(modes[source.kind] || modes.auto)} · ${source.enabled ? '已启用' : '已暂停'}</span>
              ${source.is_preset ? '<span class="blog-tracker-meta"> · 预置源</span>' : ''}
              <p class="blog-tracker-meta">${esc([updated, scanStatus].filter(Boolean).join(' · '))}</p>
            </div>
            <div class="blog-tracker-actions">
              <button type="button" data-blog-action="toggle" data-id="${id}"${disabled}>${source.enabled ? '暂停' : '启用'}</button>
              <button type="button" data-blog-action="scan" data-id="${id}"${disabled}>${sourceBusy === 'scan' && scanningId === source.id ? '正在扫描…' : '仅扫此源'}</button>
              <button type="button" data-blog-action="delete" data-id="${id}"${disabled}>删除</button>
            </div>
          </div>`;
        }).join('')}`;
      }).join('') || (loaded ? '<p class="blog-tracker-meta">暂无博客源</p>' : '');
    }

    function renderPosts() {
      const choices = new Map(sources.map(source => [source.id, source.name]));
      for (const post of posts) {
        if (post.source_id && !choices.has(post.source_id)) choices.set(post.source_id, post.source_name);
      }
      if (!choices.has(filter)) filter = '';
      const select = el('blog-filter');
      select.innerHTML = options([['', '全部来源'], ...choices], filter);
      select.value = filter;
      const filtered = posts.filter(post => !filter || post.source_id === filter);
      const visible = expanded ? filtered : filtered.slice(0, PREVIEW);
      el('blog-posts').innerHTML = visible.map(post => {
        const url = httpUrl(post.url);
        const result = ingested.get(url);
        const ingestSummary = result ? [vectorSummary(result), shelfSummary(result)].filter(Boolean).join(' · ') : '';
        const error = ingestErrors.get(url);
        const summary = String(post.summary || '').replace(/\s+/g, ' ').trim();
        const meta = [post.source_name, displayDate(post.published) || '发布日期未记录'];
        return `<article class="blog-tracker-row">
          <div class="blog-tracker-copy">
            <h4>${link(url, post.title || '未命名文章')}</h4>
            <p class="blog-tracker-meta">${esc(meta.filter(Boolean).join(' · '))}</p>
            ${summary ? `<p class="blog-tracker-summary">${esc(summary.length > 260 ? summary.slice(0, 260) + '…' : summary)}</p>` : ''}
            ${error ? `<p class="blog-tracker-meta" role="status">${esc(error)}</p>` : ''}
          </div>
          <div class="blog-tracker-post-action">
            ${post.in_library || result
              ? `<span class="blog-tracker-badge">✅ 已在论文库</span>${ingestSummary ? `<p class="blog-tracker-meta">${esc(ingestSummary)}</p>` : ''}`
              : url ? `<button type="button" data-blog-action="ingest" data-url="${esc(url)}"${pending.has(url) ? ' disabled' : ''}>${pending.has(url) ? '正在抓取并建向量…' : '＋ 抓取全文并建向量'}</button>` : ''}
          </div>
        </article>`;
      }).join('') || (loaded ? '<p class="blog-tracker-meta">暂无博客文章</p>' : '');
      el('blog-expand').hidden = filtered.length <= PREVIEW;
      el('blog-expand').textContent = expanded ? '收起' : `显示全部（${filtered.length} 篇）`;
      el('blog-expand').setAttribute('aria-expanded', String(expanded));
    }

    function updateSnapshot(data) {
      if (!Array.isArray(data.sources) || !Array.isArray(data.posts)) throw new Error('博客列表响应不完整');
      sources = data.sources;
      const time = value => +dateOf(value) || 0;
      posts = [...data.posts].sort((a, b) =>
        time(b.published) - time(a.published) || time(b.fetched_at) - time(a.fetched_at));
      loaded = true;
    }

    function render() {
      renderSources();
      renderPosts();
    }

    async function load() {
      if (sourceBusy) return;
      sourceBusy = 'load';
      renderSources();
      el('blog-retry').hidden = true;
      el('blog-status').textContent = '正在读取博客源与文章…';
      try {
        updateSnapshot(await request(SOURCES));
        el('blog-status').textContent = '';
      } catch (error) {
        el('blog-status').textContent = '读取博客追踪失败：' + error.message;
        el('blog-retry').hidden = false;
      } finally {
        sourceBusy = '';
        render();
      }
    }

    async function manage(action, work) {
      if (sourceBusy) return;
      sourceBusy = action;
      el('blog-status').textContent = action === 'scan' ? '正在扫描博客…' : '正在更新博客源…';
      renderSources();
      try {
        el('blog-status').textContent = await work();
      } catch (error) {
        el('blog-status').textContent = (action === 'scan' ? '扫描失败：' : '更新博客源失败：') + error.message;
      } finally {
        sourceBusy = '';
        scanningId = null;
        render();
      }
    }

    function scan(id = null) {
      if (sourceBusy) return;
      scanningId = id;
      return manage('scan', async () => {
        const data = await request('blog-scans', 'POST', {source_id: id}, 60000);
        updateSnapshot(data);
        const failures = (data.results || []).filter(result => !result.ok)
          .map(result => `${result.name || result.source_id}：${result.error || '扫描失败'}`);
        return [`扫描 ${data.scanned} 个博客源 · 成功 ${data.succeeded} · 失败 ${data.failed} · 新发现 ${data.new_posts} 篇`, ...failures].join('。');
      });
    }

    function upsertSource(source) {
      if (!source?.id) throw new Error('缺少博客源回执');
      sources = [...sources.filter(item => item.id !== source.id), source];
    }

    const addForm = el('blog-add-form');
    function showAdd(open) {
      addForm.hidden = !open;
      el('blog-add').setAttribute('aria-expanded', String(open));
      el(open ? 'blog-source-name' : 'blog-add').focus?.();
    }

    addForm.addEventListener('submit', ev => {
      ev.preventDefault();
      const name = el('blog-source-name').value.trim();
      const url = httpUrl(el('blog-source-url').value);
      if (!name || !url) {
        el('blog-status').textContent = '请输入名称和有效的 HTTP 或 HTTPS 博客源地址';
        return;
      }
      return manage('add', async () => {
        const data = await request(SOURCES, 'POST', {
          name, url, category: el('blog-source-category').value, kind: el('blog-source-kind').value
        });
        upsertSource(data.source);
        el('blog-source-name').value = '';
        el('blog-source-url').value = '';
        showAdd(false);
        return '已添加博客源';
      });
    });

    function vectorSummary(data) {
      const counts = Number.isInteger(data.total_chunks) && Number.isInteger(data.embedded_chunks)
        ? `${data.total_chunks} 块正文 / ${data.embedded_chunks} 条向量` : '';
      return [counts, vectorNotes[data.embed_status]].filter(Boolean).join(' · ');
    }

    function shelfSummary(data) {
      const shelf = data.shelf;
      if (shelf?.status === 'unavailable') return '未能加入课题文献架';
      if (shelf?.status !== 'ok') return '';
      const title = projectTitles.get(shelf.project_id) || shelf.project_id;
      const message = shelf.changed ? '已加入课题文献架' : '已在课题文献架中';
      return title ? message + '《' + title + '》' : message;
    }

    async function ingest(value, post) {
      const status = el('blog-ingest-status');
      const url = httpUrl(value);
      if (!url) {
        status.textContent = '请输入有效的 HTTP 或 HTTPS 文章链接';
        return;
      }
      if (pending.has(url) || (!post && manualPending)) return;
      pending.add(url);
      ingestErrors.delete(url);
      if (!post) {
        manualPending = true;
        el('blog-ingest-btn').disabled = true;
        el('blog-ingest-btn').textContent = '正在抓取并建向量…';
        status.textContent = '';
      }
      renderPosts();
      try {
        const sourceName = post?.source_name || posts.find(item => httpUrl(item.url) === url)?.source_name;
        const body = {url, embed: true};
        if (sourceName) body.source_name = sourceName;
        if (projectSelect.value) body.project_id = projectSelect.value;
        const data = await request('blog-ingest', 'POST', body, 90000);
        if (!['added', 'duplicate'].includes(data.result) || !data.paper_id) throw new Error('无法确认入库结果');
        ingested.set(url, data);
        const canonical = httpUrl(data.url);
        if (canonical) ingested.set(canonical, data);
        if (!post) {
          const summary = data.result === 'duplicate'
            ? ['该文章已在论文库中']
            : [`已入库《${data.title || '未命名文章'}》`, vectorSummary(data)];
          status.textContent = [...summary, shelfSummary(data)].filter(Boolean).join(' · ');
        }
      } catch (error) {
        const message = '入库失败：' + error.message;
        if (post) ingestErrors.set(url, message);
        else status.textContent = message;
      } finally {
        pending.delete(url);
        if (!post) {
          manualPending = false;
          el('blog-ingest-btn').disabled = false;
          el('blog-ingest-btn').textContent = '抓取全文并建向量';
        }
        renderPosts();
      }
    }

    el('blog-ingest-form').addEventListener('submit', ev => {
      ev.preventDefault();
      return ingest(el('blog-ingest-url').value);
    });
    el('blog-ingest-btn').addEventListener('click', () => ingest(el('blog-ingest-url').value));
    el('blog-scan-all').addEventListener('click', () => scan());
    el('blog-add').addEventListener('click', () => showAdd(addForm.hidden));
    el('blog-retry').addEventListener('click', load);
    el('blog-reset').addEventListener('click', () => manage('reset', async () => {
      const data = await request(SOURCES + '/reset-presets', 'POST');
      if (!Array.isArray(data.sources)) throw new Error('缺少预置博客源回执');
      sources = data.sources;
      return `已恢复 ${data.added} 个预置博客源`;
    }));
    el('blog-filter').addEventListener('change', ev => {
      filter = ev.target.value;
      expanded = false;
      renderPosts();
    });
    el('blog-expand').addEventListener('click', () => {
      expanded = !expanded;
      renderPosts();
    });
    root.addEventListener('click', ev => {
      const button = ev.target.closest('[data-blog-action]');
      if (!button) return;
      const {blogAction, id, url} = button.dataset;
      if (blogAction === 'ingest') {
        const post = posts.find(item => httpUrl(item.url) === url);
        if (post && !post.in_library && !ingested.has(url)) return ingest(url, post);
        return;
      }
      const source = sources.find(item => item.id === id);
      if (!source) return;
      const path = SOURCES + '/' + encodeURIComponent(id);
      if (blogAction === 'scan') return scan(id);
      if (blogAction === 'toggle') return manage('toggle', async () => {
        const data = await request(path, 'PUT', {enabled: !source.enabled});
        upsertSource(data.source);
        return data.source.enabled ? '已启用博客源' : '已暂停博客源';
      });
      if (blogAction === 'delete') return manage('delete', async () => {
        const data = await request(path, 'DELETE');
        if (data.deleted === id) {
          sources = sources.filter(item => item.id !== id);
          posts = posts.filter(post => post.source_id !== id);
        } else {
          // 回执字段不一致时，以重读的源与文章快照确认删除。
          updateSnapshot(await request(SOURCES));
          if (sources.some(item => item.id === id)) throw new Error('重新读取后博客源仍存在');
        }
        return '已删除博客源';
      });
    });

    render();
    const loading = load();
    void loadProjects();
    return loading;
  }

  let tracker;
  function mount(container) {
    if (!container) return;
    // 标签切换重建外壳时，移动现有面板，保留草稿、筛选与进行中的请求。
    if (tracker) {
      if (tracker.parentNode !== container) container.appendChild(tracker);
      return;
    }
    container.innerHTML = `<section class="blog-tracker" aria-labelledby="blog-title">
      <header class="blog-tracker-header">
        <div><h3 id="blog-title">📰 科研博客追踪</h3><p id="blog-stats" class="blog-tracker-meta"></p></div>
        <div class="blog-tracker-actions">
          <button type="button" id="blog-scan-all">🔄 扫描全部博客</button>
          <button type="button" id="blog-add" aria-controls="blog-add-form" aria-expanded="false">＋ 添加博客源</button>
          <button type="button" id="blog-reset">恢复预置源</button>
        </div>
      </header>
      <form id="blog-ingest-form" class="blog-tracker-ingest">
        <input id="blog-ingest-url" type="url" aria-label="单篇科研博客链接" placeholder="粘贴单篇科研博客链接（如 https://hazyresearch.stanford.edu/blog/2026-11-25-platos-key）">
        <button type="button" id="blog-ingest-btn">抓取全文并建向量</button>
        <label class="blog-tracker-project-row">入库同步加入课题文献架
          <select id="blog-project-select">${options([['', libraryOnly]], '')}</select>
        </label>
        <p id="blog-ingest-status" class="blog-tracker-status" role="status"></p>
      </form>
      <p id="blog-status" class="blog-tracker-status" role="status"></p>
      <button type="button" id="blog-retry" hidden>重新读取</button>
      <details class="blog-tracker-section" open>
        <summary>已关注博客源</summary>
        <div id="blog-sources"></div>
      </details>
      <form id="blog-add-form" class="blog-tracker-add" hidden>
        <label>名称<input id="blog-source-name" required></label>
        <label>博客或 RSS 地址<input id="blog-source-url" type="url" required></label>
        <label>分类<select id="blog-source-category">${options(Object.entries(categories), 'custom')}</select></label>
        <label>抓取模式<select id="blog-source-kind">${options(Object.entries(modeOptions), 'auto')}</select></label>
        <button type="submit" id="blog-add-submit">保存博客源</button>
      </form>
      <section class="blog-tracker-section" aria-labelledby="blog-feed-title">
        <div class="blog-tracker-header">
          <h4 id="blog-feed-title">最新博客文章</h4>
          <label class="blog-tracker-meta">来源 <select id="blog-filter"></select></label>
        </div>
        <div id="blog-posts"></div>
        <button type="button" id="blog-expand" aria-controls="blog-posts" aria-expanded="false" hidden>显示全部</button>
      </section>
    </section>`;
    tracker = container.querySelector('.blog-tracker');
    return setup(tracker);
  }

  window.BlogTracker = {mount};
})();
