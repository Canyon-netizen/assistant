/* DeepSeek Harness 风格右侧多标签检查器：概览 / 产物预览（并排 Markdown 渲染） / 快捷工作台 */
(() => {
  'use strict';

  const TABS = [
    { id: 'deliverables', label: '产物预览' },
    { id: 'overview', label: '状态与待办' },
    { id: 'workbench', label: '工作台' },
  ];

  const SOURCE_FILTERS = [
    { id: 'all', label: '全部来源' },
    { id: 'minimax', label: 'MiniMax' },
    { id: 'codex', label: 'Codex' },
  ];

  const TRACK_FILTERS = [
    { id: 'all', label: '全部' },
    { id: 'ultra_dossier', label: '专题综述' },
    { id: 'project_mega_dossier', label: '30视角档案' },
    { id: 'codebase_mega_audit', label: '代码审计' },
    { id: 'project_advance', label: '课题推进' },
    { id: 'deep_dive', label: '论文精读' },
    { id: 'library_cluster', label: '文献聚类' },
    { id: 'nightly_ingest', label: '夜间简报' },
    { id: 'divergent_ideation', label: '发散探索' },
  ];

  const WORKBENCH_TILES = [
    {
      id: 'reading',
      title: '文献与精读',
      subtitle: '速览与全文',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 5.5A2.5 2.5 0 0 1 4.5 3H10a2 2 0 0 1 2 2v14a1.5 1.5 0 0 0-1.5-1.5H4.5A2.5 2.5 0 0 1 2 15z"/><path d="M22 5.5A2.5 2.5 0 0 0 19.5 3H14a2 2 0 0 0-2 2v14a1.5 1.5 0 0 1 1.5-1.5h6A2.5 2.5 0 0 0 22 15z"/></svg>',
      run: () => window.ResearchShell?.open?.('reading'),
    },
    {
      id: 'paper',
      title: '构思与论文',
      subtitle: '写作与润色',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
      run: () => window.PaperStudio?.open?.(),
    },
    {
      id: 'code',
      title: '代码与工作流',
      subtitle: '编排与执行',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 17 6-6-6-6"/><path d="M12 19h8"/></svg>',
      run: () => window.CodeWorkbench?.open?.(),
    },
    {
      id: 'discovery',
      title: '每日发现',
      subtitle: '前沿文献',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m16 8-2.5 5.5L8 16l2.5-5.5z"/></svg>',
      run: () => window.ResearchShell?.open?.('discovery'),
    },
    {
      id: 'brainstorm',
      title: '思维风暴',
      subtitle: '灵感画布',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="7" cy="12" r="2"/><circle cx="17" cy="6" r="2"/><circle cx="17" cy="18" r="2"/><path d="m9 11 6-4m-6 6 6 4"/></svg>',
      run: () => window.BrainstormStudio?.open?.(),
    },
    {
      id: 'assets',
      title: '技能与资产',
      subtitle: '模板管理',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M17.5 14v7M14 17.5h7"/></svg>',
      run: () => window.AssetStudio?.open?.(),
    },
    {
      id: 'quota',
      title: '配额与自治',
      subtitle: '后台烧额',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>',
      run: () => window.QuotaCommandCenter?.open?.({ initialTab: 'harvester' }),
    },
    {
      id: 'gpu',
      title: '算力集群 GPU',
      subtitle: '节点监控',
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01M11 7h6M11 17h6"/></svg>',
      run: () => window.GpuClusterPanel?.open?.({ initialTab: 'auto' }),
    },
  ];

  let activeTab = 'deliverables';
  let activeSource = 'all';
  let activeTrack = 'all';
  let searchQuery = '';
  let items = [];
  let totalCount = null;
  let syncingIndex = false;
  let loadingList = false;
  let listError = '';
  let loadedOnce = false;
  let previewDoc = null;
  let loadingDoc = false;
  let docError = '';
  let lastFailedPath = '';
  let searchTimer = null;
  let listRequest = null;
  let docRequest = null;
  let initialized = false;

  const el = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  function formatBytes(bytes) {
    const num = Number(bytes);
    if (!Number.isFinite(num) || num <= 0) return '';
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(1)} MB`;
  }

  function renderInline(escapedText) {
    const icode = [];
    let s = String(escapedText ?? '').replace(/`([^`\n]+)`/g, (_m, code) => {
      icode.push(code);
      return `\u0000DIC${icode.length - 1}\u0000`;
    });
    s = s
      .replace(/\*\*\*([^*\n]+?)\*\*\*/g, '<strong><em>$1</em></strong>')
      .replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')
      .replace(/\*([^*\n]+?)\*/g, '<em>$1</em>')
      .replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
    return s.replace(/\u0000DIC(\d+)\u0000/g, (_m, idx) => `<code class="dsh-doc-inline-code">${icode[Number(idx)]}</code>`);
  }

  function _isDocTableSep(line) {
    const s = String(line || '').trim();
    if (!s.includes('|') || !s.includes('-')) return false;
    const cells = s.replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
    return cells.length > 0 && cells.every(c => /^:?-{1,}:?$/.test(c));
  }

  function _splitDocTableRow(line) {
    return String(line || '').trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  }

  function renderSafeMarkdown(rawText) {
    const text = String(rawText ?? '').replace(/\r\n?/g, '\n');
    if (!text.trim()) return '<p class="dsh-doc-empty">（文档内容为空）</p>';
    const blocks = [];
    const fenceRe = /```([a-zA-Z0-9_+#.-]*)[ \t]*\n([\s\S]*?)(?:```|$)/g;
    let cursor = 0;
    let match;
    while ((match = fenceRe.exec(text)) !== null) {
      if (match.index > cursor) {
        blocks.push({ type: 'md', text: text.slice(cursor, match.index) });
      }
      blocks.push({ type: 'code', lang: match[1] || '', text: match[2] });
      cursor = fenceRe.lastIndex;
    }
    if (cursor < text.length) {
      blocks.push({ type: 'md', text: text.slice(cursor) });
    }

    const htmlParts = [];
    for (const block of blocks) {
      if (block.type === 'code') {
        htmlParts.push(`<pre class="dsh-doc-code"><code>${escapeHtml(block.text.replace(/\n+$/, ''))}</code></pre>`);
        continue;
      }
      const lines = block.text.split('\n');
      let listItems = [];
      let quoteLines = [];
      const flushList = () => {
        if (!listItems.length) return;
        htmlParts.push(`<ul class="dsh-doc-list">${listItems.join('')}</ul>`);
        listItems = [];
      };
      const flushQuote = () => {
        if (!quoteLines.length) return;
        htmlParts.push(`<blockquote class="dsh-doc-quote">${quoteLines.map(q => renderInline(escapeHtml(q))).join('<br>')}</blockquote>`);
        quoteLines = [];
      };
      for (let i = 0; i < lines.length; i++) {
        const trimmed = lines[i].trim();
        if (!trimmed) {
          flushList();
          flushQuote();
          continue;
        }
        if (/^([-*_])(?:\s*\1){2,}\s*$/.test(trimmed)) {
          flushList();
          flushQuote();
          htmlParts.push('<hr class="dsh-doc-hr">');
          continue;
        }
        const heading = trimmed.match(/^(#{1,6})\s+(.+?)(?:\s+#+)?$/);
        if (heading) {
          flushList();
          flushQuote();
          const level = Math.min(6, heading[1].length + 2);
          htmlParts.push(`<h${level} class="dsh-doc-h">${renderInline(escapeHtml(heading[2]))}</h${level}>`);
          continue;
        }
        if (trimmed.includes('|') && i + 1 < lines.length && _isDocTableSep(lines[i + 1])) {
          flushList();
          flushQuote();
          const headers = _splitDocTableRow(trimmed);
          const rows = [];
          let j = i + 2;
          while (j < lines.length && lines[j].trim() && lines[j].includes('|') && !_isDocTableSep(lines[j])) {
            rows.push(_splitDocTableRow(lines[j]));
            j++;
          }
          const ths = headers.map(h => `<th>${renderInline(escapeHtml(h))}</th>`).join('');
          const trs = rows.map(row => `<tr>${headers.map((_, k) => `<td>${renderInline(escapeHtml(row[k] ?? ''))}</td>`).join('')}</tr>`).join('');
          htmlParts.push(`<div class="dsh-doc-table-wrap"><table class="dsh-doc-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`);
          i = j - 1;
          continue;
        }
        if (trimmed.startsWith('>')) {
          flushList();
          quoteLines.push(trimmed.slice(1).trim());
          continue;
        }
        flushQuote();
        const bullet = trimmed.match(/^(?:[-*+]|\d+[.)])\s+(.+)$/);
        if (bullet) {
          const task = bullet[1].match(/^\[([ xX])\]\s+(.*)$/);
          if (task) {
            const checked = task[1].toLowerCase() === 'x';
            listItems.push(`<li class="md-task-item"><span class="md-task-box${checked ? ' is-checked' : ''}" aria-hidden="true">${checked ? '☑' : '☐'}</span>${renderInline(escapeHtml(task[2]))}</li>`);
          } else {
            listItems.push(`<li>${renderInline(escapeHtml(bullet[1]))}</li>`);
          }
          continue;
        }
        flushList();
        htmlParts.push(`<p class="dsh-doc-p">${renderInline(escapeHtml(trimmed))}</p>`);
      }
      flushList();
      flushQuote();
    }
    return htmlParts.join('');
  }

  function renderTabs() {
    const bar = el('dsh-inspector-tabs');
    if (!bar) return;
    const buttons = bar.querySelectorAll?.('[data-dsh-inspector-tab]') || [];
    for (const btn of buttons) {
      const selected = btn.dataset.dshInspectorTab === activeTab;
      btn.setAttribute('aria-selected', selected ? 'true' : 'false');
    }
  }

  function renderDeliverablesPane() {
    const pane = el('dsh-pane-deliverables');
    if (!pane) return;

    if (previewDoc || loadingDoc || docError) {
      const title = previewDoc?.title || previewDoc?.rel_path || '文档预览';
      const sourceLabel = previewDoc?.source_label || previewDoc?.sourceLabel || '';
      const trackLabel = previewDoc?.track_label || previewDoc?.trackLabel || previewDoc?.track || '';
      const relPath = previewDoc?.rel_path || previewDoc?.relPath || '';
      pane.innerHTML = `
        <div class="dsh-doc-preview">
          <div class="dsh-doc-topbar">
            <button type="button" class="dsh-doc-back" data-dsh-doc-act="back">← 返回列表</button>
            <div class="dsh-doc-badges">
              ${sourceLabel ? `<span class="dsh-source-tag" data-source="${escapeHtml((previewDoc?.source || sourceLabel).toLowerCase())}">${escapeHtml(sourceLabel)}</span>` : ''}
              ${trackLabel ? `<span class="dsh-deliv-badge">${escapeHtml(trackLabel)}</span>` : ''}
            </div>
          </div>
          <div class="dsh-doc-header">
            <strong class="dsh-doc-title" title="${escapeHtml(relPath || title)}">${escapeHtml(title)}</strong>
            ${relPath ? `<span class="dsh-doc-path">${escapeHtml(relPath)}</span>` : ''}
          </div>
          <div class="dsh-doc-toolbar">
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="copy">复制</button>
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="quote">引用到对话</button>
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="download">下载 .md</button>
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="export-docx">Word</button>
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="export-tex">LaTeX</button>
            <button type="button" class="v2-quick-btn" data-dsh-doc-act="export-pptx">PPT</button>
          </div>
          <div class="dsh-doc-body">
            ${loadingDoc
              ? '<p class="dsh-doc-empty">正在加载产物内容…</p>'
              : docError
                ? `<div class="dsh-doc-error"><p>${escapeHtml(docError)}</p>${lastFailedPath ? '<button type="button" class="v2-quick-btn" data-dsh-doc-act="retry">重试</button>' : ''}</div>`
                : renderSafeMarkdown(previewDoc?.body || '')}
          </div>
        </div>
      `;
      return;
    }

    const listMarkup = loadingList
      ? '<p class="dsh-deliv-empty">正在加载产物索引…</p>'
      : listError
        ? `<div class="dsh-doc-error"><p>${escapeHtml(listError)}</p><button type="button" class="v2-quick-btn" data-dsh-deliv-retry="true">重试</button></div>`
        : !items.length
          ? '<p class="dsh-deliv-empty">暂无匹配的产物记录</p>'
          : items.map(doc => {
              const rel = doc.rel_path || '';
              const title = doc.title || rel || '未命名产物';
              const sourceLabel = doc.source_label || '';
              const sourceKey = (doc.source || sourceLabel).toLowerCase();
              const badge = doc.track_label || doc.track || '';
              const size = formatBytes(doc.size_bytes);
              const excerpt = String(doc.excerpt || '').replace(/\s+/g, ' ').trim();
              return `
                <button type="button" class="dsh-deliv-row" data-dsh-doc-path="${escapeHtml(rel)}">
                  <div class="dsh-deliv-row-head">
                    <strong title="${escapeHtml(title)}">${escapeHtml(title)}</strong>
                    <span class="dsh-doc-badges">
                      ${sourceLabel ? `<span class="dsh-source-tag" data-source="${escapeHtml(sourceKey)}">${escapeHtml(sourceLabel)}</span>` : ''}
                      ${badge ? `<span class="dsh-deliv-badge">${escapeHtml(badge)}</span>` : ''}
                    </span>
                  </div>
                  ${excerpt ? `<span class="dsh-deliv-excerpt">${escapeHtml(excerpt)}</span>` : ''}
                  ${size ? `<span class="dsh-deliv-meta">${escapeHtml(size)}</span>` : ''}
                </button>
              `;
            }).join('');

    const countText = Number.isFinite(totalCount) ? `共 ${totalCount.toLocaleString()} 篇` : '';
    pane.innerHTML = `
      <div class="dsh-deliv-controls">
        <input type="search" id="dsh-deliv-search" class="dsh-deliv-search" placeholder="搜索 MiniMax / Codex 研究报告、审计或正文…" aria-label="搜索产物" value="${escapeHtml(searchQuery)}">
        <div class="dsh-deliv-bar">
          <div class="dsh-deliv-sources" role="group" aria-label="产物来源">
            ${SOURCE_FILTERS.map(f => `
              <button type="button" class="dsh-deliv-chip${activeSource === f.id ? ' is-active' : ''}" data-dsh-source="${f.id}">${escapeHtml(f.label)}</button>
            `).join('')}
          </div>
          <div class="dsh-deliv-bar-actions">
            ${countText ? `<span class="dsh-deliv-count">${escapeHtml(countText)}</span>` : ''}
            <button type="button" class="v2-quick-btn" data-dsh-deliv-sync="true"${syncingIndex ? ' disabled' : ''}>${syncingIndex ? '同步中…' : '同步'}</button>
            <button type="button" class="v2-quick-btn" data-dsh-deliv-full="true">全屏</button>
          </div>
        </div>
        <div class="dsh-deliv-filters" role="group" aria-label="产物分类">
          ${TRACK_FILTERS.map(f => `
            <button type="button" class="dsh-deliv-chip${activeTrack === f.id ? ' is-active' : ''}" data-dsh-track="${f.id}">${escapeHtml(f.label)}</button>
          `).join('')}
        </div>
      </div>
      <div class="dsh-deliv-list">
        ${listMarkup}
      </div>
    `;
  }

  function renderWorkbenchPane() {
    const pane = el('dsh-pane-workbench');
    if (!pane) return;
    pane.innerHTML = `
      <div class="dsh-wb-grid">
        ${WORKBENCH_TILES.map(t => `
          <button type="button" class="dsh-wb-tile" data-dsh-wb="${t.id}">
            <span class="dsh-wb-icon">${t.icon}</span>
            <span class="dsh-wb-copy">
              <strong>${escapeHtml(t.title)}</strong>
              <span>${escapeHtml(t.subtitle)}</span>
            </span>
          </button>
        `).join('')}
      </div>
    `;
  }

  function syncVisibility() {
    const overview = el('workspace-overview');
    if (overview) overview.dataset.dshInspectorTab = activeTab;
    const deliv = el('dsh-pane-deliverables');
    const wb = el('dsh-pane-workbench');
    if (deliv) deliv.hidden = activeTab !== 'deliverables';
    if (wb) wb.hidden = activeTab !== 'workbench';
    renderTabs();
  }

  async function refreshDeliverables() {
    listRequest?.abort?.();
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    listRequest = controller;
    loadingList = true;
    listError = '';
    if (activeTab === 'deliverables' && !previewDoc) renderDeliverablesPane();

    const q = searchQuery.trim();
    const params = new URLSearchParams();
    params.set('limit', q ? '25' : '30');
    if (activeSource !== 'all') params.set('source', activeSource);
    if (activeTrack !== 'all') params.set('track', activeTrack);
    let url = '/api/quota-knowledge/recent?' + params.toString();
    if (q) {
      params.set('q', q);
      url = '/api/quota-knowledge/search?' + params.toString();
    }

    try {
      const resp = await fetch(url, controller ? { signal: controller.signal } : undefined);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (controller?.signal?.aborted) return;
      const list = Array.isArray(data?.items) ? data.items : (Array.isArray(data?.results) ? data.results : []);
      items = list;
      totalCount = Number.isFinite(data?.total) ? data.total : (q ? list.length : totalCount);
      loadedOnce = true;
    } catch (err) {
      if (err?.name === 'AbortError') return;
      listError = '暂时无法读取产物列表：' + (err?.message || err);
    } finally {
      if (!controller?.signal?.aborted) {
        loadingList = false;
        if (activeTab === 'deliverables' && !previewDoc) renderDeliverablesPane();
      }
    }
  }

  async function openDocument(relPath) {
    if (!relPath) return;
    setTab('deliverables');
    docRequest?.abort?.();
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    docRequest = controller;
    lastFailedPath = relPath;
    loadingDoc = true;
    docError = '';
    previewDoc = { rel_path: relPath, title: relPath.split('/').pop() || relPath, body: '' };
    renderDeliverablesPane();

    try {
      const url = `/api/quota-knowledge/doc?path=${encodeURIComponent(relPath)}`;
      const resp = await fetch(url, controller ? { signal: controller.signal } : undefined);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (controller?.signal?.aborted) return;
      const doc = data?.document || data;
      const matched = items.find(i => i.rel_path === relPath);
      previewDoc = {
        ...doc,
        track_label: doc?.track_label || matched?.track_label || doc?.track || '',
      };
    } catch (err) {
      if (err?.name === 'AbortError') return;
      docError = '加载产物失败：' + (err?.message || err);
    } finally {
      if (!controller?.signal?.aborted) {
        loadingDoc = false;
        renderDeliverablesPane();
      }
    }
  }

  function openPreview(doc) {
    if (!doc) return;
    activeTab = 'deliverables';
    if (doc.body !== undefined) {
      previewDoc = {
        title: doc.title || doc.relPath || doc.rel_path || '文档预览',
        rel_path: doc.relPath || doc.rel_path || '',
        track_label: doc.trackLabel || doc.track_label || '',
        body: String(doc.body || ''),
      };
      loadingDoc = false;
      docError = '';
      window.WorkspaceOverview?.toggle?.(true);
      syncVisibility();
      renderDeliverablesPane();
    } else if (doc.relPath || doc.rel_path) {
      window.WorkspaceOverview?.toggle?.(true);
      openDocument(doc.relPath || doc.rel_path);
    }
  }

  function quoteToChat() {
    if (!previewDoc) return;
    const title = previewDoc.title || previewDoc.rel_path || '产物';
    const body = String(previewDoc.body || '').trim();
    const excerpt = body.length > 1200 ? body.slice(0, 1200) + '\n…' : body;
    const snippet = `[参考产物: ${title}]\n\n${excerpt}`;
    const input = el('input');
    if (input) {
      const cur = String(input.value || '').trim();
      const next = cur ? `${cur}\n\n${snippet}` : snippet;
      if (window.Chat && window.Chat.currentView !== 'chat' && typeof window.setActivity === 'function') {
        window.setActivity('chat');
      }
      input.value = next;
      input.dispatchEvent?.(new Event('input', { bubbles: true }));
      input.focus?.();
    } else {
      window.useSuggestion?.(snippet);
    }
    window.ResearchShell?.toast?.('已引用产物到对话输入框', 'success');
  }

  function _triggerDownloadFromPayload(payload, fallbackName) {
    if (!payload || payload.status !== 'ok' || typeof payload.content !== 'string') {
      window.ResearchShell?.toast?.('导出失败：' + (payload?.error || '接口未返回内容'), 'warn');
      return false;
    }
    const name = String(payload.filename || fallbackName || 'document.md');
    let bytesOrText = payload.content;
    if (payload.encoding === 'base64') {
      const bin = atob(payload.content);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      bytesOrText = arr;
    }
    if (typeof Blob === 'function' && typeof URL?.createObjectURL === 'function') {
      const blob = new Blob([bytesOrText], { type: payload.media_type || 'application/octet-stream' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      document.body?.appendChild?.(a);
      a.click?.();
      a.remove?.();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      window.ResearchShell?.toast?.('已交给浏览器处理（存到哪由浏览器决定）', 'success');
      return true;
    }
    return false;
  }

  async function exportDocument(title, body, fmt = 'docx', meta = '') {
    const allowed = ['md', 'html', 'tex', 'docx', 'pptx'];
    const format = allowed.includes(String(fmt || '').toLowerCase()) ? String(fmt).toLowerCase() : 'docx';
    const cleanTitle = String(title || '研究文档').trim() || '研究文档';
    const content = String(body || '');
    if (!content.trim()) {
      window.ResearchShell?.toast?.('暂无可导出的正文内容', 'warn');
      return false;
    }
    try {
      const resp = await fetch('/api/export/document', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: cleanTitle, content, format, meta: String(meta || '') }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const payload = await resp.json();
      return _triggerDownloadFromPayload(payload, `${cleanTitle}.${format}`);
    } catch (err) {
      window.ResearchShell?.toast?.('导出失败：' + (err?.message || err), 'warn');
      return false;
    }
  }

  async function exportSessionAs(sid, fmt = 'docx') {
    const sessionId = sid || window.Chat?.currentSessionId;
    if (!sessionId) {
      window.ResearchShell?.toast?.('当前没有可导出的对话', 'warn');
      return false;
    }
    const allowed = ['md', 'html', 'tex', 'docx', 'pptx'];
    const format = allowed.includes(String(fmt || '').toLowerCase()) ? String(fmt).toLowerCase() : 'docx';
    try {
      const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}/export?format=${format}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const payload = await resp.json();
      return _triggerDownloadFromPayload(payload, `对话.${format}`);
    } catch (err) {
      window.ResearchShell?.toast?.('导出失败：' + (err?.message || err), 'warn');
      return false;
    }
  }

  function downloadMarkdown() {
    if (!previewDoc) return;
    const title = String(previewDoc.title || 'deliverable').replace(/[^a-zA-Z0-9\u4e00-\u9fff._-]+/g, '_');
    const filename = title.endsWith('.md') ? title : `${title}.md`;
    const body = String(previewDoc.body || '');
    if (typeof Blob === 'function' && typeof URL?.createObjectURL === 'function') {
      const blob = new Blob([body], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body?.appendChild?.(a);
      a.click?.();
      a.remove?.();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  }

  function setTab(tabId) {
    if (!TABS.some(t => t.id === tabId)) return false;
    activeTab = tabId;
    syncVisibility();
    if (tabId === 'deliverables') {
      renderDeliverablesPane();
      if (!loadedOnce && !loadingList && !previewDoc) {
        refreshDeliverables();
      }
    } else if (tabId === 'workbench') {
      renderWorkbenchPane();
    }
    return true;
  }

  function mount() {
    const overview = el('workspace-overview');
    if (!overview || typeof document.createElement !== 'function') return null;

    if (!el('dsh-inspector-tabs')) {
      const tabs = document.createElement('div');
      tabs.id = 'dsh-inspector-tabs';
      tabs.className = 'dsh-inspector-tabs';
      tabs.setAttribute('role', 'tablist');
      tabs.setAttribute('aria-label', '右侧预览视图');
      tabs.innerHTML = TABS.map(t => `
        <button type="button" role="tab" class="dsh-inspector-tab" data-dsh-inspector-tab="${t.id}" aria-selected="${activeTab === t.id ? 'true' : 'false'}">${escapeHtml(t.label)}</button>
      `).join('');
      tabs.addEventListener('click', event => {
        const btn = event.target?.closest?.('[data-dsh-inspector-tab]');
        if (btn) setTab(btn.dataset.dshInspectorTab);
      });
      const header = overview.querySelector?.('.wo-header');
      if (header && header.nextSibling && overview.insertBefore) {
        overview.insertBefore(tabs, header.nextSibling);
      } else {
        overview.appendChild?.(tabs);
      }
    }

    if (!el('dsh-pane-deliverables')) {
      const pane = document.createElement('section');
      pane.id = 'dsh-pane-deliverables';
      pane.className = 'dsh-inspector-pane';
      pane.dataset.dshPane = 'deliverables';
      pane.hidden = true;
      pane.addEventListener('input', event => {
        const search = event.target?.closest?.('#dsh-deliv-search');
        if (!search) return;
        searchQuery = search.value || '';
        clearTimeout(searchTimer);
        searchTimer = setTimeout(refreshDeliverables, 250);
      });
      pane.addEventListener('click', event => {
        const sourceBtn = event.target?.closest?.('[data-dsh-source]');
        if (sourceBtn) {
          activeSource = sourceBtn.dataset.dshSource;
          previewDoc = null;
          refreshDeliverables();
          return;
        }
        const syncBtn = event.target?.closest?.('[data-dsh-deliv-sync]');
        if (syncBtn) {
          syncDeliverablesIndex();
          return;
        }
        const fullBtn = event.target?.closest?.('[data-dsh-deliv-full]');
        if (fullBtn) {
          window.WorkspaceOverview?.toggle?.(false);
          window.QuotaCommandCenter?.open?.({ initialTab: 'knowledge' });
          return;
        }
        const trackBtn = event.target?.closest?.('[data-dsh-track]');
        if (trackBtn) {
          activeTrack = trackBtn.dataset.dshTrack;
          previewDoc = null;
          refreshDeliverables();
          return;
        }
        const retryList = event.target?.closest?.('[data-dsh-deliv-retry]');
        if (retryList) {
          refreshDeliverables();
          return;
        }
        const row = event.target?.closest?.('[data-dsh-doc-path]');
        if (row) {
          openDocument(row.dataset.dshDocPath);
          return;
        }
        const docAct = event.target?.closest?.('[data-dsh-doc-act]');
        if (docAct) {
          const act = docAct.dataset.dshDocAct;
          if (act === 'back') {
            docRequest?.abort?.();
            previewDoc = null;
            loadingDoc = false;
            docError = '';
            renderDeliverablesPane();
          } else if (act === 'retry' && lastFailedPath) {
            openDocument(lastFailedPath);
          } else if (act === 'copy' && previewDoc?.body !== undefined) {
            navigator.clipboard?.writeText?.(String(previewDoc.body || ''))?.then?.(
              () => window.ResearchShell?.toast?.('已复制产物内容', 'success'),
              () => window.ResearchShell?.toast?.('复制失败', 'warn'),
            );
          } else if (act === 'quote') {
            quoteToChat();
          } else if (act === 'download') {
            downloadMarkdown();
          } else if (act === 'export-docx' || act === 'export-tex' || act === 'export-pptx') {
            const fmt = act.replace('export-', '');
            exportDocument(
              previewDoc?.title || previewDoc?.rel_path || '研究产物',
              previewDoc?.body || '',
              fmt,
              previewDoc?.track_label || '',
            );
          }
        }
      });
      overview.appendChild?.(pane);
    }

    if (!el('dsh-pane-workbench')) {
      const pane = document.createElement('section');
      pane.id = 'dsh-pane-workbench';
      pane.className = 'dsh-inspector-pane';
      pane.dataset.dshPane = 'workbench';
      pane.hidden = true;
      pane.addEventListener('click', event => {
        const tile = event.target?.closest?.('[data-dsh-wb]');
        if (!tile) return;
        const found = WORKBENCH_TILES.find(t => t.id === tile.dataset.dshWb);
        found?.run?.();
      });
      overview.appendChild?.(pane);
    }

    syncVisibility();
    return overview;
  }

  async function syncDeliverablesIndex() {
    if (syncingIndex) return;
    syncingIndex = true;
    if (activeTab === 'deliverables' && !previewDoc) renderDeliverablesPane();
    try {
      const resp = await fetch('/api/quota-knowledge/sync', { method: 'POST' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      window.ResearchShell?.toast?.(
        `索引同步完成（新增 ${data?.added ?? 0}，更新 ${data?.updated ?? 0}）`,
        'success',
      );
      await refreshDeliverables();
    } catch (err) {
      window.ResearchShell?.toast?.('同步索引失败：' + (err?.message || err), 'warn');
    } finally {
      syncingIndex = false;
      if (activeTab === 'deliverables' && !previewDoc) renderDeliverablesPane();
    }
  }

  function onDrawerOpen() {
    if (activeTab === 'deliverables') {
      renderDeliverablesPane();
      if (!loadedOnce && !loadingList && !previewDoc) {
        refreshDeliverables();
      }
    } else if (activeTab === 'workbench') {
      renderWorkbenchPane();
    }
  }

  function init() {
    if (initialized) return;
    initialized = true;
    mount();
    if (window.WorkspaceOverview?.getState?.()?.open === true) {
      onDrawerOpen();
    }
    el('workspace-diagnostics')?.addEventListener?.('toggle', event => {
      if (event.target?.open) setTab('overview');
    });
    document.addEventListener?.('ra:assembled', mount);
  }

  window.DshInspector = Object.freeze({
    init,
    mount,
    setTab,
    onDrawerOpen,
    openDocument,
    openPreview,
    exportDocument,
    exportSessionAs,
    refreshDeliverables,
    syncDeliverablesIndex,
    getState: () => ({ activeTab, activeSource, activeTrack, totalCount, searchQuery, items: [...items], previewDoc }),
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
