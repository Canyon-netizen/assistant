/* 精读工作台：课题文献架、本机资料与按篇阅读。 */
(function () {
  'use strict';

  const PROJECTS = '/api/research-projects';
  const NOTES = '/api/memory/notes';
  const STATUS = {unread: '待阅读', reading: '阅读中', read: '已读'};
  const MODES = {shelf: '课题文献架', library: '论文库与博客'};
  const FILTERS = {
    shelf: {all: '全部', pending: '待读/在读', read: '已读'},
    library: {all: '全部', paper: '论文', blog: '科研博客'}
  };
  const TABS = {overview: '速览与精读', fulltext: '全文精读', notes: '我的摘录与笔记'};
  const QUICK_FIELDS = {
    tldr: '一句话总结', motivation: '动机', method: '方法', result: '结果',
    conclusion: '结论', context: '主题语境', contributions: '贡献', follow_up_questions: '追问'
  };
  const DIGEST_FIELDS = {
    tldr: '一句话总结', problem: '研究问题', method: '方法', findings: '关键发现',
    contributions: '贡献', limitations: '局限', reusable: '可复用点',
    open_questions: '开放问题', reading_note: '阅读提示'
  };
  const NOTES_LABELS = {'four-part': '四段速览', quick: '速览笔记', deep: '精读笔记'};

  let host = null, reader = null, paperToken = 0, queueToken = 0, shelfToken = 0;
  let projects = [], library = [], shelf = null, projectId = '', mode = '', tab = 'overview';
  let queueLoading = false, shelfLoading = false, queueErrors = {}, statusMessage = '';
  let filter = 'all', search = '';
  const metadata = new Map(), drafts = new Map(), writingShelf = new Set();

  const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const list = value => Array.isArray(value) ? value : [];
  const has = (values, key) => Object.hasOwn(values, key);
  const paperPath = id => String(id).split('/').map(encodeURIComponent).join('/');
  const paperURL = id => '/api/papers/' + paperPath(id);
  const shelfURL = id => PROJECTS + '/' + encodeURIComponent(id) + '/papers';
  const node = selector => host.querySelector(selector);
  const current = view => view.token === paperToken;
  const shelfItems = () => list(shelf?.items).filter(item => item?.state === 'active' && item.paper_id);
  const shelfItem = id => shelfItems().find(item => item.paper_id === id);
  const authors = paper => Array.isArray(paper.authors) ? paper.authors.join('、') : paper.authors;
  const title = paper => paper.title_zh || paper.title || paper.id;
  const fulltextBadge = paper => paper.has_fulltext || paper.body_grade === 'body';
  const badge = label => label ? '<span class="rw-badge">' + esc(label) + '</span>' : '';
  const message = text => '<p class="rw-muted">' + esc(text) + '</p>';
  const sourceLabel = paper => paper.source === 'blog' ? '科研博客'
    : String(paper.source || '').toLowerCase() === 'arxiv' ? 'arXiv' : '';

  function safeURL(value) {
    if (typeof value !== 'string' || !/^https?:\/\//i.test(value.trim())) return '';
    try {
      const url = new URL(value.trim());
      return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
    } catch {
      return '';
    }
  }

  async function request(url, method = 'GET', body) {
    const response = await fetch(url, {
      method,
      ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})
    });
    const data = await response.json();
    if (!response.ok || data?.status !== 'ok' || data.degraded || data.db_exists === false) {
      const reason = [data?.detail, data?.error, data?.degraded_reason, data?.reason]
        .find(value => typeof value === 'string' && value);
      const error = Error(reason || '服务未确认请求（HTTP ' + response.status + '）');
      error.status = response.status;
      throw error;
    }
    return data;
  }

  async function readPaper(id) {
    const data = await request(paperURL(id));
    const paper = data.paper ?? data;
    if (paper.id !== id) throw Error('论文详情与所选资料不一致');
    return paper;
  }

  function paperSummary(id, item = shelfItem(id)) {
    const recent = library.find(paper => paper.id === id);
    return {
      title: item?.title || item?.title_at_add,
      ...metadata.get(id), ...recent, ...item?.paper, id
    };
  }

  function focusedPaper(view) {
    return {...paperSummary(view.id), ...view.detail, id: view.id};
  }

  function buttons(values, selected, action) {
    return Object.entries(values).map(([value, label]) =>
      '<button type="button" data-rw-action="' + action + '" data-rw-value="' + esc(value)
      + '" aria-pressed="' + (value === selected) + '">' + esc(label) + '</button>').join('');
  }

  function renderQueue() {
    node('.rw-modes').innerHTML = buttons(MODES, mode, 'mode');
    const select = node('#rw-project-select');
    select.parentElement.hidden = mode !== 'shelf';
    select.innerHTML = projects.map(project => '<option value="' + esc(project.id) + '">'
      + esc(project.title || project.id) + '</option>').join('');
    select.value = projectId;
    select.disabled = !projects.length;
    node('.rw-filters').innerHTML = buttons(FILTERS[mode] || FILTERS.library, filter, 'filter');
    renderQueueItems();
  }

  function renderQueueItems() {
    const entries = mode === 'shelf'
      ? shelfItems().map(item => ({item, paper: paperSummary(item.paper_id, item)}))
      : library.map(paper => ({paper}));
    const needle = search.trim().toLowerCase();
    const visible = entries.filter(({item, paper}) => {
      const matchesFilter = filter === 'all' || (item
        ? (filter === 'read' ? item.reading_status === 'read' : ['unread', 'reading'].includes(item.reading_status))
        : (filter === 'blog' ? paper.source === 'blog' : paper.source !== 'blog'));
      return matchesFilter && [paper.title, paper.title_zh, item?.title_at_add, authors(paper), item?.note]
        .some(value => String(value ?? '').toLowerCase().includes(needle));
    });
    const problems = [queueErrors.projects, queueErrors[mode]].filter(Boolean);
    const loading = queueLoading || (mode === 'shelf' && shelfLoading);
    node('.rw-queue-message').textContent = problems.join('；') || (loading ? '正在读取队列…' : '');
    node('.rw-items').innerHTML = visible.map(({item, paper}) =>
      '<button type="button" class="rw-item" data-rw-action="paper" data-rw-value="' + esc(paper.id) + '"'
      + (paper.id === reader?.id ? ' aria-current="true"' : '') + '>'
      + '<strong>' + esc(title(paper)) + '</strong><span class="rw-meta">'
      + badge(item ? STATUS[item.reading_status] : sourceLabel(paper)) + badge(paper.year)
      + badge(fulltextBadge(paper) ? '有全文' : '') + '</span>'
      + (item?.note ? '<span class="rw-note-preview">' + esc(item.note) + '</span>' : '') + '</button>').join('')
      || (loading || problems.length ? '' : message(entries.length
        ? '没有符合当前筛选的资料。'
        : mode === 'shelf' ? '当前课题文献架为空。' : '论文库暂无近期资料。'));
  }

  function renderHeader() {
    const header = node('.rw-header');
    if (!reader) {
      header.innerHTML = '<h2>精读区</h2>' + message('从阅读队列选择一篇资料。');
      return;
    }
    const paper = focusedPaper(reader), item = shelfItem(paper.id);
    const link = safeURL(paper.url);
    const venue = paper.venue || paper.meta?.venue || paper.meta?.venue_status?.venue;
    const byline = [authors(paper), venue, paper.year].filter(Boolean).join(' · ');
    header.innerHTML = '<h2>' + esc(title(paper)) + '</h2>'
      + (byline ? '<p class="rw-byline">' + esc(byline) + '</p>' : '')
      + '<div class="rw-meta">' + badge(sourceLabel(paper)) + badge(fulltextBadge(paper) ? '有全文' : '')
      + badge((Number(paper.embedded_chunks) > 0 || Number(paper.vector?.vectors) > 0) ? '有向量' : '')
      + (link ? '<a href="' + esc(link) + '" target="_blank" rel="noopener noreferrer">打开原文</a>' : '') + '</div>'
      + (reader.detailError ? message('详情读取失败：' + reader.detailError) : '')
      + '<div class="rw-actions"><button type="button" data-rw-action="chat">💬 带这篇进入科研对话</button>'
      + '<button type="button" data-rw-action="ideate-seed">🌱 以此文拓文</button>'
      + '<button type="button" data-rw-action="library-open">在论文库中打开</button>'
      + (item ? '<label>阅读状态 <select id="rw-status-select"'
        + (writingShelf.has(projectId) || shelf.project_status === 'archived' ? ' disabled' : '') + '>'
        + Object.entries(STATUS).map(([value, label]) => '<option value="' + value + '"'
          + (item.reading_status === value ? ' selected' : '') + '>' + label + '</option>').join('')
        + '</select></label>' : '') + '</div>';
    node('.rw-status').textContent = statusMessage;
  }

  function findingsHTML(findings) {
    return '<ol class="rw-findings">' + findings.map(finding =>
      '<li><p>' + badge(finding.verified === true ? '引句逐字命中' : '引句未核验') + ' '
      + esc(finding.claim) + '</p>'
      + (finding.quote ? '<blockquote>' + esc(finding.quote) + '</blockquote>' : '')
      + (finding.section ? message('小节：' + finding.section) : '')
      + (finding.verified !== true && finding.verify_reason ? message(finding.verify_reason) : '')
      + '</li>').join('') + '</ol>';
  }

  function fieldsHTML(data, fields) {
    return Object.entries(fields).map(([key, label]) => {
      const value = data[key];
      let html = '';
      if (typeof value === 'string' && value.trim()) html = '<p>' + esc(value) + '</p>';
      else if (Array.isArray(value) && value.length) {
        html = key === 'findings' ? findingsHTML(value.filter(item => item && typeof item === 'object'))
          : '<ul>' + value.map(item => '<li>' + esc(item) + '</li>').join('') + '</ul>';
      }
      return html ? '<section class="rw-field"><h4>' + esc(label) + '</h4>' + html + '</section>' : '';
    }).join('');
  }

  function paperNoteHTML(note) {
    const helpers = window.PaperNotes;
    const opts = {olderVersions: note.older_versions};
    let html;
    if (note.kind === 'deep') {
      html = helpers?.deepHtml?.(note.content, note.provenance, opts)
        || '<p class="rw-prose">' + esc(note.content) + '</p>';
    } else {
      let quick;
      try { quick = JSON.parse(note.content); } catch { /* 保留无法解析的旧笔记原文。 */ }
      html = quick && typeof quick === 'object' && !Array.isArray(quick)
        ? (helpers?.quickHtml?.(quick, note.provenance, opts) || fieldsHTML(quick, QUICK_FIELDS))
        : '<p class="rw-prose">' + esc(note.content) + '</p>';
    }
    return '<section class="rw-card rw-paper-note"><h3>' + NOTES_LABELS[note.kind] + '</h3>' + html + '</section>';
  }

  function digestHTML(view) {
    const {digest, digestError, generating, digestMessage} = view;
    const record = digest?.record, coverage = record?.coverage || {};
    let content = '';
    if (record) {
      const source = {abstract: '摘要', fulltext: '本机正文', dpr_txt: '全文文件',
        chunks: '索引正文块'}[coverage.source_kind] || coverage.source_kind;
      content = message([record.model, record.created_at].filter(Boolean).join(' · '))
        + (digest.stale ? '<p class="rw-notice">正文已变化，当前显示已保存的旧解读。</p>' : '')
        + (digest.reason ? message(digest.reason) : '')
        + (record.scope_note ? message(record.scope_note) : '')
        + (source ? message('解读来源：' + source + ' · 选取 ' + coverage.selected_chars
          + ' / ' + coverage.corpus_chars + ' 字符') : '')
        + (list(coverage.sections_included).length ? message('已纳入：' + coverage.sections_included.join('、')) : '')
        + (list(coverage.sections_omitted).length ? message('未纳入：' + coverage.sections_omitted.join('、')) : '')
        + (coverage.fulltext_truncated ? message('生成时使用的正文输入已截断。') : '')
        + (record.reason ? message(record.reason) : '')
        + fieldsHTML(record.digest || {}, DIGEST_FIELDS)
        + '<button type="button" data-rw-action="copy-digest">复制 Markdown</button> ';
    } else if (!digest && !digestError) {
      content = message('正在读取已保存解读…');
    }
    if (digest || digestError) {
      content += '<button type="button" class="rw-primary" data-rw-action="generate"'
        + (generating ? ' disabled' : '') + '>' + (generating ? '正在生成解读…'
          : record ? '重新生成解读' : '✨ 生成 AI 结构化速览解读') + '</button>';
    }
    return '<section class="rw-card"><h3>AI 结构化解读</h3>' + content
      + '<p class="rw-muted" role="status">' + esc(digestMessage || digestError || '') + '</p></section>';
  }

  function overviewHTML(view) {
    const note = shelfItem(view.id)?.note;
    const notes = list(view.paperNotes).filter(item => item && has(NOTES_LABELS, item.kind));
    return (note ? '<aside class="rw-notice"><strong>课题文献架备注</strong><p class="rw-prose">'
      + esc(note) + '</p></aside>' : '')
      + (view.paperNotesError ? message('论文笔记读取失败：' + view.paperNotesError)
        : view.paperNotes === undefined ? message('正在读取论文笔记…')
          : notes.length ? notes.map(paperNoteHTML).join('') : message('这篇资料暂无速览或精读笔记。'))
      + digestHTML(view);
  }

  function fulltextContent(view) {
    const {section, fulltext, fulltextError} = view;
    const paper = focusedPaper(view), abstract = paper.abstract;
    const abstractOnly = ['abstract', 'abstract_only'].includes(fulltext?.source)
      || (fulltext?.source === 'chunks' && paper.body_grade === 'abstract_only');
    const fallback = (fulltextError?.status === 404 || (abstractOnly && !fulltext?.text))
      && !section && abstract;
    return {text: fallback || fulltext?.text || '', abstractOnly, fallback};
  }

  function fulltextHTML(view) {
    const {section, sections, fulltext, fulltextError, find} = view;
    const {text, abstractOnly, fallback} = fulltextContent(view);
    const options = [['', '全部正文'], ...sections.map(name => [name, name])];
    return '<nav class="rw-sections" aria-label="正文章节">' + options.map(([value, label]) =>
      '<button type="button" data-rw-action="section" data-rw-value="' + esc(value)
        + '" aria-pressed="' + (section === value) + '">' + esc(label) + '</button>').join('') + '</nav>'
      + (fulltextError && !fallback ? message('全文读取失败：' + fulltextError.message)
        + '<button type="button" data-rw-action="retry-fulltext">重试</button>' : '')
      + (!fulltext && !fulltextError ? message('正在读取正文…') : '')
      + (fallback ? message('本机正文无法读取，以下显示摘要。')
        : abstractOnly ? message('本机返回的是摘要级内容。') : '')
      + (fulltext?.truncated ? message('正文显示已截断，当前显示 ' + fulltext.chars + ' / '
        + fulltext.total_chars + ' 字符。') : '')
      + (fulltext && !text ? message(fulltext.section_missing ? '未找到所选章节的正文。' : '接口未返回可阅读的文本。') : '')
      + (text ? '<div class="rw-find"><input id="rw-find" type="search" aria-label="在当前正文里查找"'
        + ' placeholder="在当前正文里查找…" value="' + esc(find) + '">'
        + '<button type="button" class="rw-find-next" data-rw-action="find-next" disabled>下一处</button>'
        + '<span class="rw-find-status rw-muted" role="status"></span></div><div class="rw-body"></div>' : '');
  }

  function highlight(reset = false) {
    const body = node('.rw-body');
    if (!body) return;
    const view = reader;
    const {text} = fulltextContent(view);
    const needle = view.find.trim();
    const matches = [];
    body.textContent = '';
    if (needle) {
      const pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
      let start = 0;
      for (const match of text.matchAll(pattern)) {
        body.appendChild(document.createTextNode(text.slice(start, match.index)));
        const mark = document.createElement('mark');
        mark.textContent = match[0];
        body.appendChild(mark);
        matches.push(mark);
        start = match.index + match[0].length;
      }
      body.appendChild(document.createTextNode(text.slice(start)));
    } else {
      body.textContent = text;
    }
    if (reset || view.matchIndex >= matches.length) view.matchIndex = -1;
    view.matches = matches;
    showMatch();
  }

  function showMatch() {
    const {matches, matchIndex, find} = reader;
    node('.rw-find-next').disabled = !matches.length;
    node('.rw-find-status').textContent = !find.trim() ? '' : !matches.length ? '没有匹配'
      : matchIndex < 0 ? matches.length + ' 处匹配' : (matchIndex + 1) + ' / ' + matches.length;
    matches.forEach((mark, index) => mark.classList.toggle('rw-match-current', index === matchIndex));
  }

  function timeHTML(value) {
    if (!value) return '';
    const date = new Date(typeof value === 'number' ? value * 1000 : value);
    if (Number.isNaN(date.getTime())) return badge(value);
    return '<time datetime="' + esc(date.toISOString()) + '">' + esc(date.toLocaleString('zh-CN')) + '</time>';
  }

  function noteContext(view) {
    const project = projectId || 'default';
    if (view.notes?.project === project) return view.notes;
    const key = JSON.stringify([project, view.id]);
    if (!drafts.has(key)) drafts.set(key, {text: '', section: null, message: '', saving: false});
    view.notes = {project, draft: drafts.get(key), items: null, loading: false, error: '', token: 0};
    return view.notes;
  }

  function savedNotesHTML({items, loading, error}) {
    return (error ? message('摘录读取失败：' + error)
      + '<button type="button" data-rw-action="retry-notes">重试</button>' : '')
      + (loading ? message('正在读取摘录…') : items?.length === 0 ? message('当前笔记库中，这篇资料暂无摘录。') : '')
      + list(items).map(note => '<article class="rw-card"><div class="rw-meta">' + badge(note.section)
        + timeHTML(note.ts) + '</div><p class="rw-prose">' + esc(note.text) + '</p></article>').join('');
  }

  function notesHTML(view) {
    const context = noteContext(view), {draft, project} = context;
    const projectTitle = projects.find(item => item.id === project)?.title || '默认笔记库';
    const disabled = draft.saving ? ' disabled' : '';
    return '<form class="rw-card rw-note-form"><h3>写摘录</h3>' + message('保存位置：' + projectTitle)
      + '<label for="rw-note-section">章节（可选）</label><input id="rw-note-section" maxlength="200" value="'
      + esc(draft.section ?? view.section) + '"' + disabled + '>'
      + '<label for="rw-note-text">摘录与笔记</label><textarea id="rw-note-text" rows="5" required'
      + ' placeholder="记录核心洞见、实验对比、可复现细节或质疑…"' + disabled + '>'
      + esc(draft.text) + '</textarea><button type="submit" class="rw-primary"' + disabled + '>'
      + (draft.saving ? '正在保存…' : '保存摘录') + '</button>'
      + '<p class="rw-muted" role="status">' + esc(draft.message) + '</p></form>'
      + '<div class="rw-saved-notes">' + savedNotesHTML(context) + '</div>';
  }

  function renderPanel() {
    const panel = node('.rw-panel');
    panel.hidden = !reader;
    node('.rw-tabs').hidden = !reader;
    if (!reader) return;
    for (const button of node('.rw-tabs').querySelectorAll('[data-rw-tab]')) {
      const selected = button.dataset.rwTab === tab;
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
    }
    panel.setAttribute('aria-labelledby', 'rw-tab-' + tab);
    panel.innerHTML = tab === 'overview' ? overviewHTML(reader)
      : tab === 'fulltext' ? fulltextHTML(reader) : notesHTML(reader);
    if (tab === 'fulltext') highlight();
    if (tab === 'overview') {
      // 共用 Markdown 呈现也可能生成链接；目录锚点只指向本组件内的精读章节。
      for (const anchor of panel.querySelectorAll('a')) {
        const href = anchor.getAttribute('href') || '';
        if (/^#pn-chapter-\d+-\d+$/.test(href)) continue;
        const url = safeURL(href);
        if (url) anchor.setAttribute('href', url);
        else anchor.removeAttribute('href');
      }
    }
  }

  function renderContext() {
    renderHeader();
    if (tab === 'overview') renderPanel();
    else if (tab === 'notes' && reader && reader.notes?.project !== (projectId || 'default')) {
      void loadNotes(reader);
    }
  }

  async function loadPart(view, name, load) {
    try {
      const result = await load();
      if (current(view)) view[name] = result;
    } catch (error) {
      if (current(view)) view[name + 'Error'] = error.message;
    }
    if (!current(view)) return;
    if (name === 'detail') {
      if (view.detail) metadata.set(view.id, view.detail);
      renderHeader();
      renderQueueItems();
      // 详情可能提供摘要回退及正文档信息。
      if (tab === 'fulltext' && (view.fulltextError || view.fulltext)) renderPanel();
    } else if (tab === 'overview') renderPanel();
  }

  async function loadFulltext(view, section = view.section) {
    const token = ++view.fulltextToken;
    view.section = section;
    view.fulltext = null;
    view.fulltextError = null;
    view.matches = [];
    view.matchIndex = -1;
    if (tab === 'fulltext') renderPanel();
    try {
      const data = await request(paperURL(view.id) + '/fulltext'
        + (section ? '?section=' + encodeURIComponent(section) : ''));
      if (!current(view) || token !== view.fulltextToken) return;
      view.fulltext = data;
      if (Array.isArray(data.sections)) view.sections = [...new Set(data.sections.filter(name => typeof name === 'string' && name))];
    } catch (error) {
      if (!current(view) || token !== view.fulltextToken) return;
      view.fulltextError = error;
    }
    if (tab === 'fulltext') renderPanel();
  }

  async function loadNotes(view, force = false) {
    const previous = view.notes;
    const context = noteContext(view);
    if (context.loading && !force) return;
    const token = ++context.token;
    context.loading = true;
    context.error = '';
    const visible = () => current(view) && view.notes === context && tab === 'notes';
    if (visible()) {
      const results = node('.rw-saved-notes');
      if (results && context === previous && !force) results.innerHTML = savedNotesHTML(context);
      else renderPanel();
    }
    try {
      const data = await request(NOTES + '?paper_id=' + encodeURIComponent(view.id)
        + (context.project === 'default' ? '' : '&project=' + encodeURIComponent(context.project)));
      if (token === context.token) context.items = list(data.notes);
    } catch (error) {
      if (token === context.token) context.error = error.message;
    } finally {
      if (token === context.token) {
        context.loading = false;
        if (visible()) node('.rw-saved-notes').innerHTML = savedNotesHTML(context);
      }
    }
  }

  async function selectPaper(id, opts = {}) {
    if (has(TABS, opts.tab)) tab = opts.tab;
    const view = {
      id, token: ++paperToken, section: typeof opts.section === 'string' ? opts.section : '',
      sections: [], fulltextToken: 0, find: '', matches: [], matchIndex: -1
    };
    reader = view;
    statusMessage = '';
    renderQueueItems();
    renderHeader();
    renderPanel();
    await Promise.all([
      loadPart(view, 'detail', () => readPaper(id)),
      loadPart(view, 'paperNotes', async () =>
        (await request('/api/paper-notes/' + paperPath(id))).notes),
      loadPart(view, 'digest', () => request(paperURL(id) + '/digest')),
      tab === 'fulltext' ? loadFulltext(view) : tab === 'notes' ? loadNotes(view) : null
    ]);
  }

  async function activateTab(next) {
    if (!reader || !has(TABS, next)) return;
    tab = next;
    if (tab === 'fulltext' && !reader.fulltextToken) return loadFulltext(reader);
    if (tab === 'notes') {
      const context = noteContext(reader);
      if (!context.items && !context.loading && !context.error) return loadNotes(reader);
    }
    renderPanel();
  }

  async function generateDigest(view) {
    if (view.generating) return;
    view.generating = true;
    view.digestMessage = '';
    renderPanel();
    try {
      const data = await request(paperURL(view.id) + '/digest', 'POST');
      if (!data.record?.digest || data.saved === false) throw Error('服务未返回已保存的解读');
      view.digest = data;
      view.digestError = '';
      view.digestMessage = '已生成并保存解读。';
    } catch (error) {
      view.digestMessage = '解读生成未确认：' + error.message;
    } finally {
      view.generating = false;
      if (current(view) && tab === 'overview') renderPanel();
    }
  }

  async function copyDigest(view) {
    try {
      const markdown = fetch(paperURL(view.id) + '/digest/export').then(response => {
        if (!response.ok) throw Error('解读导出失败（HTTP ' + response.status + '）');
        return response.text();
      });
      if (typeof ClipboardItem === 'function' && navigator.clipboard?.write) {
        // WebKit 要求在点击回调中先发起剪贴板写入。
        const blob = markdown.then(text => new Blob([text], {type: 'text/plain'}));
        await Promise.all([blob, navigator.clipboard.write([new ClipboardItem({'text/plain': blob})])]);
      } else {
        const text = await markdown;
        await navigator.clipboard.writeText(text);
      }
      view.digestMessage = '已复制 Markdown。';
    } catch (error) {
      view.digestMessage = '复制失败：' + error.message;
    }
    if (current(view) && tab === 'overview') renderPanel();
  }

  async function saveNote(view, section, text) {
    const context = noteContext(view), {draft, project} = context;
    if (draft.saving || !text.trim()) return;
    text = text.trim();
    draft.section = section.trim();
    draft.text = text;
    draft.saving = true;
    draft.message = '';
    renderPanel();
    let saved = false;
    try {
      const data = await request(NOTES, 'POST', {
        project, text, paper_id: view.id, section: draft.section, source: 'reading_workbench'
      });
      saved = true;
      if (data.truncated === true) {
        draft.text = Number.isSafeInteger(data.stored_chars) && data.stored_chars >= 0
          ? Array.from(text).slice(data.stored_chars).join('') : text;
        draft.message = '摘录已截断，仅保存 ' + data.stored_chars + ' / ' + data.total_chars
          + ' 字符。剩余内容保留在编辑框。';
      } else {
        draft.text = '';
        draft.section = null;
        draft.message = '摘录已保存。';
      }
    } catch (error) {
      draft.message = '摘录保存未确认：' + error.message;
    } finally {
      draft.saving = false;
      if (reader?.id === view.id && (projectId || 'default') === project) {
        if (saved) await loadNotes(reader, true);
        else if (tab === 'notes') renderPanel();
      }
    }
  }

  async function hydrateShelf(id, token) {
    const unfilled = shelfItems().filter(item => !item.paper && !metadata.has(item.paper_id)
      && !library.some(paper => paper.id === item.paper_id)
      && !['missing', 'unavailable'].includes(item.paper_state) && item.paper_id !== reader?.id);
    // 部分版本的文献架只回标题和备注，分批补齐队列可搜索的作者和年份。
    for (let index = 0; index < unfilled.length && token === shelfToken && id === projectId; index += 4) {
      const batch = unfilled.slice(index, index + 4);
      const results = await Promise.allSettled(batch.map(item => readPaper(item.paper_id)));
      if (token !== shelfToken || id !== projectId) return;
      for (const result of results) {
        if (result.status === 'fulfilled') metadata.set(result.value.id, result.value);
      }
      renderQueueItems();
    }
  }

  async function loadShelf(id) {
    const token = ++shelfToken;
    shelfLoading = Boolean(id);
    queueErrors.shelf = '';
    renderQueueItems();
    if (!id) return;
    try {
      const data = await request(shelfURL(id));
      if (token !== shelfToken) return;
      if (data.shelf?.project_id !== id || !Array.isArray(data.shelf.items)
          || !Number.isSafeInteger(data.shelf.revision) || data.shelf.revision < 1) {
        throw Error('课题文献架的身份或版本无法确认');
      }
      shelf = data.shelf;
    } catch (error) {
      if (token !== shelfToken) return;
      shelf = null;
      queueErrors.shelf = '文献架读取失败：' + error.message;
    } finally {
      if (token === shelfToken) {
        shelfLoading = false;
        renderQueueItems();
        renderContext();
      }
    }
  }

  async function autoSelect() {
    if (reader) return;
    const item = mode === 'shelf' && shelfItems().find(row => ['unread', 'reading'].includes(row.reading_status));
    const id = item?.paper_id || library[0]?.id;
    if (id) await selectPaper(id);
  }

  async function refreshQueue() {
    const token = ++queueToken;
    queueLoading = true;
    queueErrors.projects = '';
    queueErrors.library = '';
    renderQueueItems();
    const [projectResult, libraryResult] = await Promise.allSettled([
      request(PROJECTS), request('/api/papers?limit=40')
    ]);
    if (token !== queueToken) return;
    if (projectResult.status === 'fulfilled') {
      projects = list(projectResult.value.projects).filter(project => project?.status === 'active' && project.id);
      if (!projects.some(project => project.id === projectId)) {
        const active = window.ProjectContext?.getActiveId?.();
        const preferred = !projectId && active && projects.some(project => project.id === active) ? active : '';
        projectId = preferred || projects[0]?.id || '';
        shelf = null;
        statusMessage = '';
      }
    } else {
      queueErrors.projects = '课题读取失败：' + projectResult.reason.message;
    }
    if (libraryResult.status === 'fulfilled') {
      library = list(libraryResult.value.papers).filter(paper => paper?.id);
    } else {
      queueErrors.library = '近期资料读取失败：' + libraryResult.reason.message;
    }
    if (!mode) mode = projects.length ? 'shelf' : 'library';
    queueLoading = false;
    renderQueue();
    await loadShelf(projectId);
    if (token !== queueToken) return;
    const selection = autoSelect();
    await Promise.all([selection, hydrateShelf(projectId, shelfToken)]);
  }

  async function changeProject(id) {
    if (id === projectId || !projects.some(project => project.id === id)) return;
    projectId = id;
    shelf = null;
    statusMessage = '';
    renderQueue();
    renderContext();
    await loadShelf(id);
    if (id !== projectId) return;
    const selection = autoSelect();
    await Promise.all([selection, hydrateShelf(id, shelfToken)]);
  }

  async function writeStatus(view, value) {
    const id = projectId, item = shelfItem(view.id);
    if (!item || !has(STATUS, value) || value === item.reading_status || writingShelf.has(id)) return;
    let feedback;
    writingShelf.add(id);
    statusMessage = '正在保存阅读状态…';
    renderHeader();
    try {
      const body = {
        request_id: crypto.randomUUID().replaceAll('-', ''), revision: shelf.revision,
        action: 'edit', paper_id: view.id, note: item.note ?? '', reading_status: value
      };
      const {receipt} = await request(shelfURL(id) + '/changes', 'POST', body);
      if (receipt?.project_id !== id || receipt.request_id !== body.request_id
          || receipt.paper_id !== view.id || receipt.action !== body.action
          || typeof receipt.changed !== 'boolean'
          || receipt.project_revision !== body.revision + Number(receipt.changed)) {
        throw Error('保存回执与请求不一致');
      }
      feedback = '阅读状态已保存。';
    } catch (error) {
      feedback = error.status === 409 ? '文献架版本已变化，请核对最新状态后再选择。'
        : '阅读状态保存未确认：' + error.message;
    } finally {
      if (projectId === id) await loadShelf(id);
      writingShelf.delete(id);
      if (projectId === id) {
        if (current(view)) statusMessage = feedback + (queueErrors.shelf ? ' ' + queueErrors.shelf : '');
        renderHeader();
      }
    }
  }

  function notify(text) {
    const fn = window.Chat?.toast || window.showToast || window.toast;
    if (fn) fn(text, 'warn');
    else node('.rw-status').textContent = text;
  }

  async function onClick(event) {
    const button = event.target.closest('[data-rw-tab], [data-rw-action]');
    if (!button) return;
    const {rwAction: action, rwValue: value, rwTab} = button.dataset;
    if (rwTab) return activateTab(rwTab);
    if (action === 'switch-view') {
      if (value === 'reading') {
        if (typeof window.ResearchShell?.open === 'function') return window.ResearchShell.open('reading');
        if (typeof window.Chat?.setActivity === 'function') return window.Chat.setActivity('reading');
        if (typeof window.setActivity === 'function') return window.setActivity('reading');
        return;
      }
      if (value === 'papers') {
        if (typeof window.Papers?.openPanel === 'function') return window.Papers.openPanel();
        if (typeof window.Chat?.setActivity === 'function') return window.Chat.setActivity('papers');
        if (typeof window.setActivity === 'function') return window.setActivity('papers');
        return notify('论文库暂不可用。');
      }
      if (value === 'files') {
        if (typeof window.setActivity === 'function') return window.setActivity('files');
        if (typeof window.Chat?.setActivity === 'function') return window.Chat.setActivity('files');
        return notify('索引诊断暂不可用。');
      }
      return;
    }
    if (action === 'mode' && value !== mode) {
      mode = value;
      filter = 'all';
      renderQueue();
      return autoSelect();
    }
    if (action === 'filter') {
      filter = value;
      return renderQueue();
    }
    if (action === 'paper' && value !== reader?.id) return selectPaper(value);
    if (!reader) return;
    const paper = focusedPaper(reader);
    switch (action) {
      case 'section':
        if (value !== reader.section) return loadFulltext(reader, value);
        break;
      case 'retry-fulltext': return loadFulltext(reader);
      case 'find-next':
        if (reader.matches.length) {
          reader.matchIndex = (reader.matchIndex + 1) % reader.matches.length;
          showMatch();
          reader.matches[reader.matchIndex].scrollIntoView({block: 'nearest'});
        }
        break;
      case 'retry-notes': return loadNotes(reader);
      case 'generate': return generateDigest(reader);
      case 'copy-digest': return copyDigest(reader);
      case 'chat':
        if (typeof window.Chat?.setPaperScope !== 'function' || typeof window.Chat?.setActivity !== 'function') {
          return notify('科研对话暂不可用。');
        }
        window.Chat.setPaperScope(paper.id, paper.title || title(paper));
        window.Chat.setActivity('chat');
        break;
      case 'ideate-seed':
        if (typeof window.IdeationWorkbench?.openSeed !== 'function') return notify('构思工作台暂不可用。');
        return window.IdeationWorkbench.openSeed(paper.id, {
          title: paper.title || title(paper),
          projectId: projectId || '',
        });
      case 'library-open':
        if (typeof window.Papers?.openPaper !== 'function') return notify('论文库暂不可用。');
        return window.Papers.openPaper(paper.id);
    }
  }

  function onInput(event) {
    const {id, value} = event.target;
    if (id === 'rw-search') {
      search = value;
      renderQueueItems();
    } else if (id === 'rw-find' && reader) {
      reader.find = value;
      highlight(true);
    } else if (reader && (id === 'rw-note-text' || id === 'rw-note-section')) {
      noteContext(reader).draft[id === 'rw-note-text' ? 'text' : 'section'] = value;
    }
  }

  function onTabKey(event) {
    if (!event.target.dataset.rwTab) return;
    const tabs = Object.keys(TABS), index = tabs.indexOf(tab);
    const next = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    node('#rw-tab-' + tabs[next]).focus();
    return activateTab(tabs[next]);
  }

  function ensureHost(container) {
    if (!container || host === container) return false;
    host = container;
    host.innerHTML = '<nav class="rw-view-switch rw-actions" role="group" aria-label="阅读与文献库视图">'
      + '<button type="button" data-rw-action="switch-view" data-rw-value="reading" aria-pressed="true">精读工作台</button>'
      + '<button type="button" data-rw-action="switch-view" data-rw-value="papers" aria-pressed="false">论文库与导入</button>'
      + '<button type="button" data-rw-action="switch-view" data-rw-value="files" aria-pressed="false">索引诊断</button>'
      + '</nav><div class="rw-layout"><aside class="rw-queue" aria-label="阅读队列"><h2>阅读队列</h2>'
      + '<div class="rw-modes" role="group" aria-label="队列来源"></div>'
      + '<label>课题 <select id="rw-project-select"></select></label>'
      + '<div class="rw-filters" role="group" aria-label="筛选类型或状态"></div>'
      + '<input id="rw-search" type="search" aria-label="筛选阅读队列" placeholder="筛选标题、作者或笔记…"'
      + ' value="' + esc(search) + '"><p class="rw-queue-message rw-muted" role="status"></p>'
      + '<div class="rw-items"></div></aside><section class="rw-reader" aria-label="精读区">'
      + '<div class="rw-header"></div><p class="rw-status rw-muted" role="status"></p>'
      + '<div class="rw-tabs" role="tablist" aria-label="阅读内容">'
      + Object.entries(TABS).map(([value, label]) => '<button type="button" role="tab" id="rw-tab-' + value
        + '" data-rw-tab="' + value + '" aria-controls="rw-tab-panel">' + label + '</button>').join('')
      + '</div><div class="rw-panel" id="rw-tab-panel" role="tabpanel" tabindex="0"></div></section></div>';
    const handle = handler => event => {
      if (host === container) return handler(event);
    };
    host.addEventListener('click', handle(onClick));
    host.addEventListener('input', handle(onInput));
    host.addEventListener('keydown', handle(onTabKey));
    host.addEventListener('change', handle(event => {
      const {id, value} = event.target;
      if (id === 'rw-project-select') {
        const changing = changeProject(value);
        if (value) window.ProjectContext?.setActive?.(value, {phase: 'reading', silent: true});
        return changing;
      }
      if (id === 'rw-status-select' && reader) return writeStatus(reader, value);
    }));
    host.addEventListener('submit', handle(event => {
      if (!reader || !event.target.classList.contains('rw-note-form')) return;
      event.preventDefault();
      return saveNote(reader, node('#rw-note-section').value, node('#rw-note-text').value);
    }));
    renderQueue();
    renderHeader();
    renderPanel();
    return true;
  }

  function mount(container = document.getElementById('reading-workbench')) {
    if (ensureHost(container)) return refreshQueue();
  }

  async function refresh(container = document.getElementById('reading-workbench')) {
    ensureHost(container);
    if (!host) return;
    const selection = reader && selectPaper(reader.id, {section: reader.section});
    await Promise.all([refreshQueue(), selection]);
  }

  async function openPaper(paperId, opts) {
    const mounted = ensureHost(document.getElementById('reading-workbench'));
    const id = String(paperId ?? '').trim();
    if (!host || !id) return;
    const selection = selectPaper(id, opts);
    await Promise.all([selection, mounted && refreshQueue()]);
  }

  async function selectProject(id) {
    const next = String(id ?? '').trim();
    if (!next) return;
    if (projects.some(project => project.id === next)) {
      mode = 'shelf';
      if (next === projectId) { renderQueue(); return; }
      await changeProject(next);
      return;
    }
    // 课题列表尚未加载（或尚未包含该课题）：先记下，由 refreshQueue 完成后判定保留或回退。
    projectId = next;
  }

  window.addEventListener?.('ra:project-changed', event => {
    const pid = event?.detail?.projectId;
    if (pid && host) void selectProject(pid);
  });

  window.ReadingWorkbench = {mount, refresh, openPaper, selectProject};
})();
