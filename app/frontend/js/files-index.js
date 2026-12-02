(() => {
  'use strict';

  const PAGE_SIZE = 50;
  const FILTERS = [
    ['all', '全部'], ['full', '有全文'], ['missing', '缺全文'],
    ['arxiv', 'arXiv 论文'], ['blog', '科研博客'],
  ];
  const VECTOR_STATES = {
    unknown: '状态未知', missing: '向量表缺失', none: '尚无向量',
    mismatch: '嵌入模型不匹配', partial: '部分覆盖', busy: '嵌入服务繁忙',
    unreachable: '嵌入服务不可达',
  };
  const ENTITIES = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ENTITIES[ch]);
  const number = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
  const button = (action, label) =>
    `<button type="button" class="shell-button" data-fi-action="${action}">${label}</button>`;
  const localPath = item => item.local_txt || item.dpr_txt || item.pdf_path || item.path
    || item.meta?.local_txt || item.meta?.dpr_txt || item.meta?.pdf_path || '';
  const basename = path => String(path).split(/[\\/]/).pop();
  let panel;

  async function getJson(url, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
    const data = await response.json();
    if (data.degraded) throw new Error(data.degraded_reason || '本地索引暂不可用');
    if (data.status !== 'ok') throw new Error(data.error || '本地索引响应无效');
    return data;
  }

  function fulltextKind(item) {
    if (item.has_fulltext || item.fulltext_kind === 'txt') return 'txt';
    // 列表可用 chunks 重建摘要，正文档才表示库里有正文。
    if (item.fulltext_kind === 'chunks' && (!item.body_grade || item.body_grade === 'body'
        || item.source === 'blog')) return 'chunks';
    return '';
  }

  function sourceLabel(item) {
    if (item.source === 'arxiv') return 'arXiv';
    if (item.source === 'blog') return '科研博客';
    if (['manual', 'local', 'local_pdf', 'pdf'].includes(item.source)) return '本地 PDF';
    return item.venue || (item.source === 'official_proceedings' ? '正式出版' : item.source) || '来源未记录';
  }

  function renderRow(item, index, knownPath) {
    const kind = fulltextKind(item);
    const vec = item.vector && typeof item.vector === 'object' ? item.vector : null;
    const vecState = vec?.state;
    const chunks = vec?.chunks ?? item.total_chunks ?? item.chunk_count;
    const vectors = vec?.vectors ?? item.embedded_chunks;
    const fillable = Number.isFinite(vec?.fillable_missing) ? vec.fillable_missing : null;
    const unfillable = Number.isFinite(vec?.unfillable_missing) ? vec.unfillable_missing : null;
    const semanticOk = vec?.semantic_ok === true || item.semantic_ok === true;
    const unmeasured = vecState === 'missing';
    const emptyBody = vecState === 'empty';
    const complete = !unmeasured && !emptyBody && (
      semanticOk
      || (fillable !== null ? (fillable === 0 && vectors > 0) : (chunks > 0 && vectors >= chunks))
    );
    const policySkippedOnly = !unmeasured && !emptyBody && !complete && fillable === 0 && unfillable > 0;
    const vectorLabel = unmeasured ? '向量状态未知'
      : emptyBody ? '无正文块'
      : complete ? '有向量'
      : policySkippedOnly ? '参考文献按策略跳过（非欠账）'
      : fillable > 0 ? (vectors > 0 ? `部分向量 · 正文缺 ${number(fillable)} 块待补` : `无向量 · 正文缺 ${number(fillable)} 块待补`)
      : vectors > 0 ? '部分向量'
      : vectors === 0 ? '无向量' : '向量状态未知';
    const gapParts = [];
    if (!unmeasured && !emptyBody) {
      if (complete && unfillable > 0) {
        gapParts.push(`正文已齐，${number(unfillable)} 块参考文献按策略跳过（非欠账）`);
      } else if (policySkippedOnly) {
        gapParts.push(`${number(unfillable)} 块参考文献按策略跳过（无需回填）`);
      } else {
        if (fillable > 0) gapParts.push(`正文待补 ${number(fillable)} 块`);
        if (unfillable > 0) gapParts.push(`${number(unfillable)} 块参考文献按策略跳过（非欠账）`);
      }
    }
    const gapNote = gapParts.length ? ` · ${gapParts.join(' · ')}` : '';
    const vectorTitle = vec?.what ? ` title="${escapeHtml(vec.what)}"` : '';
    const path = localPath(item) || knownPath;
    const authors = Array.isArray(item.authors) ? item.authors.join('、') : item.authors;
    const pathLine = path ? `<span class="fi-path">${escapeHtml(basename(path))}</span>`
      : kind === 'txt' && item.id && knownPath === undefined ? button('path', '查看文件名') : '';
    return `<article class="fi-row" data-fi-row="${index}">
      <div class="fi-row-main">
        <h4>${escapeHtml(item.title || item.id || '未命名条目')}</h4>
        ${item.title_zh && item.title_zh !== item.title ? `<p class="fi-translation">${escapeHtml(item.title_zh)}</p>` : ''}
        <div class="fi-meta">
          <span class="fi-badge">${escapeHtml(sourceLabel(item))}</span>
          ${item.year ? `<span>${escapeHtml(item.year)}</span>` : ''}
          ${authors ? `<span>${escapeHtml(authors)}</span>` : ''}
        </div>
        <div class="fi-meta">
          <span class="fi-badge${kind ? ' fi-badge-accent' : ''}">${kind ? '有全文 · ' + kind : '仅摘要'}</span>
          <span class="fi-badge${complete ? ' fi-badge-accent' : ''}"${vectorTitle}>${escapeHtml(vectorLabel)}</span>
          <span>${number(chunks)} 块 / ${number(vectors)} 向量${escapeHtml(gapNote)}</span>
          ${pathLine}
        </div>
      </div>
      ${item.id ? `<div class="fi-actions">${button('reading', '精读')}${button('papers', '论文库')}</div>` : ''}
    </article>`;
  }

  async function loadStats(state) {
    const signal = state.statsRequest.signal;
    state.stats.textContent = '正在读取索引统计…';
    try {
      const data = await getJson('/api/papers/stats', signal);
      if (signal.aborted) return;
      const vector = data.index_legs?.vector;
      const measured = vector && vector.state !== 'unknown';
      const coverage = measured && Number.isFinite(vector.covered_pct) ? `覆盖 ${number(vector.covered_pct)}%` : '';
      const fillable = measured && Number.isFinite(vector?.fillable_missing) ? vector.fillable_missing : null;
      const unfillable = measured && Number.isFinite(vector?.unfillable_missing) ? vector.unfillable_missing : null;
      let gapDetail = '';
      if (fillable !== null || unfillable !== null) {
        const parts = [];
        if (vector?.semantic_ok === true && !(fillable > 0) && unfillable > 0) {
          parts.push(`正文已全覆盖，${number(unfillable)} 块参考文献按策略跳过（非欠账）`);
        } else {
          if (fillable > 0) parts.push(`正文待补 ${number(fillable)} 块`);
          if (unfillable > 0) parts.push(`${number(unfillable)} 块参考文献按策略跳过（非欠账）`);
        }
        gapDetail = parts.join(' · ');
      } else if (measured && vector?.state === 'partial') {
        gapDetail = '参考文献段按策略跳过（非欠账）';
      }
      const metric = (label, value, note = '') => `<div class="fi-metric">
        <dt>${label}</dt><dd>${number(value)}</dd>${note ? `<dd class="fi-metric-note">${escapeHtml(note)}</dd>` : ''}
      </div>`;
      state.stats.innerHTML = `<dl class="fi-metrics">
        ${metric('已索引条目总数', data.papers)}
        ${metric('本地全文数', data.with_fulltext)}
        ${metric('正文切块总数', data.chunks)}
        ${metric('当前模型向量数', measured ? vector.rows : null,
          [vector?.configured, coverage, vector ? VECTOR_STATES[vector.state] : '状态未知', gapDetail].filter(Boolean).join(' · '))}
      </dl>`;
    } catch (error) {
      if (!signal.aborted) state.stats.textContent = `索引统计暂不可用 · ${error.message}`;
    }
  }

  async function fetchPage(state, offset, limit, signal, query = state.query) {
    const params = new URLSearchParams({limit, offset});
    if (query) params.set('q', query);
    if (state.filter === 'arxiv' || state.filter === 'blog') params.set('source', state.filter);
    const data = await getJson('/api/papers?' + params, signal);
    if (!Array.isArray(data.papers) || !Number.isSafeInteger(data.total) || data.total < 0) {
      throw new Error('文件列表响应无效');
    }
    return data;
  }

  function renderResults(state, rows, page, total, loading = false, notice = '') {
    if (rows.length !== state.rows.length || rows.some((item, index) => item !== state.rows[index])) {
      state.rows = rows;
      state.list.innerHTML = rows.map((item, index) => renderRow(item, index, state.paths.get(item.id))).join('');
    }
    state.status.textContent = notice || (loading ? '正在筛选更多条目…'
      : rows.length ? '' : '没有找到符合条件的已索引条目。');
    const pages = total === null ? null : Math.ceil(total / PAGE_SIZE);
    if ((pages === null && !rows.length) || (pages !== null && pages <= 1)) {
      state.pager.innerHTML = '';
      return;
    }
    state.pager.innerHTML = `
      <button type="button" class="shell-button" data-fi-action="prev"${loading || page === 0 ? ' disabled' : ''}>上一页</button>
      <span>第 ${page + 1} / ${pages ?? '…'} 页</span>
      <button type="button" class="shell-button" data-fi-action="next"${loading || (pages !== null && page + 1 >= pages) ? ' disabled' : ''}>下一页</button>`;
  }

  function matchMetadata(state, item) {
    const fields = [item.title, item.title_zh, item.id, item.authors,
      localPath(item) || state.paths.get(item.id)].map(value => String(value ?? '').toLowerCase());
    return state.query.toLowerCase().split(/\s+/).every(term => fields.some(field => field.includes(term)));
  }

  // API 的 q 查正文，目录遍历补齐元数据命中及全文筛选。按需多读一条来判定能否翻页。
  async function scanPage(state, page, signal) {
    const scan = state.scan;
    const start = page * PAGE_SIZE;
    const visible = () => scan.matches.slice(start, start + PAGE_SIZE);
    const wantsFulltext = state.filter === 'full';
    const filterFulltext = wantsFulltext || state.filter === 'missing';
    while (scan.stage !== 'done' && scan.matches.length <= start + PAGE_SIZE) {
      const searching = scan.stage === 'fts';
      let data;
      try {
        data = await fetchPage(state, scan.offset, searching ? PAGE_SIZE : 100, signal,
          searching ? state.query : '');
      } catch (error) {
        if (signal.aborted) return;
        if (!searching) throw error;
        scan.notice = `全文搜索暂不可用 · ${error.message}`;
        scan.stage = 'metadata';
        scan.offset = 0;
        continue;
      }
      if (signal.aborted) return;
      for (const item of data.papers) {
        if (filterFulltext && Boolean(fulltextKind(item)) !== wantsFulltext) continue;
        if (!searching && state.query && !matchMetadata(state, item)) continue;
        if (scan.seen.has(item.id)) continue;
        scan.seen.add(item.id);
        scan.matches.push(item);
      }
      scan.offset += data.papers.length;
      if (!data.papers.length || scan.offset >= data.total) {
        scan.stage = searching ? 'metadata' : 'done';
        scan.offset = 0;
      }
      if (scan.stage !== 'done' && scan.matches.length <= start + PAGE_SIZE) {
        renderResults(state, visible(), page, null, true);
      }
    }
    renderResults(state, visible(), page, scan.stage === 'done' ? scan.matches.length : null,
      false, scan.notice);
  }

  async function loadPage(state, page, reset = false) {
    state.listRequest?.abort();
    state.listRequest = new AbortController();
    const signal = state.listRequest.signal;
    if (reset) {
      state.scan = {stage: state.query ? 'fts' : 'metadata', offset: 0,
        matches: [], seen: new Set(), notice: ''};
    }
    state.page = page;
    renderResults(state, [], page, null, true, '正在读取文件索引…');
    try {
      if (state.query || state.filter === 'full' || state.filter === 'missing') {
        await scanPage(state, page, signal);
      } else {
        const data = await fetchPage(state, page * PAGE_SIZE, PAGE_SIZE, signal);
        if (signal.aborted) return;
        const last = Math.max(0, Math.ceil(data.total / PAGE_SIZE) - 1);
        if (page > last) return loadPage(state, last);
        renderResults(state, data.papers, page, data.total);
      }
    } catch (error) {
      if (!signal.aborted) renderResults(state, [], page, null, false, `文件索引暂不可用 · ${error.message}`);
    }
  }

  async function showPath(state, item, control) {
    const signal = state.listRequest.signal;
    control.disabled = true;
    control.textContent = '读取文件名…';
    try {
      const detail = await getJson('/api/papers/' + encodeURIComponent(item.id), signal);
      if (signal.aborted) return;
      const path = localPath(detail);
      state.paths.set(item.id, path);
      const label = document.createElement('span');
      label.className = 'fi-path';
      label.textContent = path ? basename(path) : '未记录文件名';
      control.replaceWith(label);
    } catch (error) {
      if (signal.aborted) return;
      control.disabled = false;
      control.textContent = '重试读取文件名';
      state.status.textContent = `文件名暂不可用 · ${error.message}`;
    }
  }

  async function handleClick(state, event) {
    const control = event.target.closest('[data-fi-filter], [data-fi-action]');
    if (!control || control.disabled) return;
    if (control.dataset.fiFilter) {
      state.filter = control.dataset.fiFilter;
      for (const filter of state.container.querySelectorAll('[data-fi-filter]')) {
        filter.setAttribute('aria-pressed', String(filter.dataset.fiFilter === state.filter));
      }
      return loadPage(state, 0, true);
    }
    const action = control.dataset.fiAction;
    try {
      if (action === 'refresh') return refresh(state.container);
      if (action === 'prev' || action === 'next') {
        return loadPage(state, state.page + (action === 'next' ? 1 : -1));
      }
      if (action === 'import') {
        if (typeof window.openOnboarding === 'function' && document.getElementById('onboarding-modal')) {
          return await window.openOnboarding();
        }
        window.Chat?.setActivity?.('papers');
        return window.PaperAdd?.open?.();
      }
      const item = state.rows[Number(control.closest('[data-fi-row]')?.dataset.fiRow)];
      if (!item?.id) return;
      if (action === 'path') return showPath(state, item, control);
      if (action === 'reading') {
        window.Chat?.setActivity?.('reading');
        await window.ReadingWorkbench?.openPaper?.(item.id);
      }
      if (action === 'papers') {
        window.Chat?.setActivity?.('papers');
        await window.Papers?.openPaper?.(item.id);
      }
    } catch (error) {
      window.Chat?.toast?.(`操作未完成 · ${error.message}`, 'warn');
    }
  }

  function mount(container = document.getElementById('files-list')) {
    if (!container || panel?.container === container) return;
    panel?.listRequest?.abort();
    panel?.statsRequest?.abort();
    container.innerHTML = `
      <section class="fi-stats" aria-label="索引统计" aria-live="polite"></section>
      <div class="fi-toolbar">
        <form class="fi-search" role="search">
          <input type="search" id="fi-search" aria-label="搜索已索引文件"
            title="可按已加载的本地路径筛选"
            placeholder="按标题、作者、ID 或路径筛选已索引文件…">
          <button type="submit" class="shell-button">搜索</button>
        </form>
        <div class="fi-actions">
          ${button('refresh', '🔄 刷新索引')}${button('import', '＋ 导入本地 PDF')}
        </div>
        <div class="fi-filters" role="group" aria-label="筛选已索引文件">
          ${FILTERS.map(([id, label]) => `<button type="button" class="shell-button"
            data-fi-filter="${id}" aria-pressed="${id === 'all'}">${label}</button>`).join('')}
        </div>
      </div>
      <p class="fi-status" role="status"></p>
      <div class="fi-list" aria-label="已索引文件"></div>
      <nav class="fi-pager" aria-label="文件分页"></nav>`;
    const state = {
      container, filter: 'all', query: '', paths: new Map(), rows: [],
      stats: container.querySelector('.fi-stats'), list: container.querySelector('.fi-list'),
      status: container.querySelector('.fi-status'), pager: container.querySelector('.fi-pager'),
    };
    panel = state;
    // 监听器挂在本次挂载生成的节点上，重新挂载时随节点替换。
    for (const region of ['.fi-toolbar', '.fi-list', '.fi-pager']) {
      container.querySelector(region).addEventListener('click', event => handleClick(state, event));
    }
    container.querySelector('.fi-search').addEventListener('submit', event => {
      event.preventDefault();
      state.query = container.querySelector('#fi-search').value.trim();
      return loadPage(state, 0, true);
    });
    return refresh(container);
  }

  function refresh(container = document.getElementById('files-list')) {
    if (!container) return;
    if (panel?.container !== container) return mount(container);
    panel.statsRequest?.abort();
    panel.statsRequest = new AbortController();
    return Promise.all([loadStats(panel), loadPage(panel, 0, true)]);
  }

  window.addEventListener?.('activity-changed', event => {
    if (event.detail.name !== 'files') {
      panel?.listRequest?.abort();
      panel?.statsRequest?.abort();
    }
  });
  window.FilesIndex = {refresh, mount};
})();
