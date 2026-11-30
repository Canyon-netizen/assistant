/* 从课题文献架生成、查看和导出单元格带原文证据的矩阵。 */
(function () {
  'use strict';

  const API = '/api/papers/compare-matrix';
  const JOBS = API + '/jobs';
  const POLL_MS = 1500;
  const JOB_REQUEST_TIMEOUT_MS = 15000;
  const MAX_POLL_FAILURES = 5;
  const MAX_PAPERS = 10;
  const DEPTH = {
    body: '正文选段',
    abstract_only: '仅摘要',
    metadata_only: '仅元数据',
  };
  const projects = new Map();
  let activeView = null;

  function element(tag, text = '', className = '') {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(text, action) {
    const node = element('button', text);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  }

  function endpoint(id) {
    return API + '/' + encodeURIComponent(id);
  }

  async function request(url, body, signal) {
    const options = body ? {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    } : {};
    if (signal) options.signal = signal;
    const response = await fetch(url, options);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      const failure = new Error(typeof error?.detail === 'string' && error.detail.trim()
        ? error.detail : '请求失败（' + response.status + '）');
      failure.status = response.status;
      failure.detail = error?.detail;
      throw failure;
    }
    return response;
  }

  async function requestJob(url, body, controller = new AbortController()) {
    const timer = setTimeout(() => controller.abort(), JOB_REQUEST_TIMEOUT_MS);
    try {
      return await (await request(url, body, controller.signal)).json();
    } catch (error) {
      if (controller.signal.aborted) throw new Error('矩阵任务请求超时');
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function updateStatus(view, message) {
    view.message = message;
    view.nodes.status.textContent = message;
  }

  function badgeLabel(cell) {
    if (cell.status === 'not_mentioned') return ['未提及', 'absent'];
    if (cell.status === 'preview_unavailable') return ['未定位章节', 'absent'];
    if (cell.status === 'preview') return ['原文预览', 'absent'];
    return cell.evidence_verified ? ['✓ 摘录已核验', 'verified'] : ['⚠ 待人工核对', 'pending'];
  }

  function renderCell(paper, cell) {
    const td = element('td');
    td.append(element('p', cell.summary));
    const [label, style] = badgeLabel(cell);
    const ids = cell.chunk_ids;
    const section = cell.section || (ids.length ? '未标注章节' : '');
    const locator = [section ? '§' + section : '', ...ids.map(id => '#' + id)].filter(Boolean);
    const caption = [label, ...locator].join(' · ');
    if (!cell.verification_note && !cell.quote && !ids.length) {
      td.append(element('span', caption, 'pm-badge pm-' + style));
      return td;
    }
    const details = element('details', '', 'pm-evidence');
    details.append(element('summary', caption, 'pm-badge pm-' + style));
    if (cell.verification_note) details.append(element('p', cell.verification_note));
    if (cell.quote) {
      const quoteLabel = cell.evidence_verified ? '原文摘录' : '模型提交的摘录';
      details.append(element('strong', quoteLabel), element('blockquote', cell.quote));
    }
    if (cell.chunk_excerpt) {
      details.append(element('strong', '块原文开头'), element('blockquote', cell.chunk_excerpt));
    }
    for (const id of ids) {
      const source = paper.source_chunks?.[id];
      if (!source) continue;
      const original = element('details', '', 'pm-source');
      original.append(element('summary', '查看原文块 #' + id));
      original.append(element('blockquote', source.text));
      details.append(original);
    }
    if (section === 'Abstract' && !ids.length && cell.evidence_verified && paper.abstract) {
      const original = element('details', '', 'pm-source');
      original.append(element('summary', '查看摘要原文'), element('blockquote', paper.abstract));
      details.append(original);
    }
    td.append(details);
    return td;
  }

  function renderTable(matrix) {
    const scroll = element('div', '', 'pm-table-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', '论文对比表格');
    const table = element('table', '', 'pm-table');
    const head = element('thead');
    const header = element('tr');
    const dimension = element('th', '对比维度');
    dimension.scope = 'col';
    header.append(dimension);
    for (const paper of matrix.papers) {
      const th = element('th', paper.title);
      th.scope = 'col';
      th.append(element('span', paper.paper_id, 'pm-meta'));
      let scope = DEPTH[paper.reading_depth] || paper.reading_depth;
      if (paper.reading_depth === 'body') {
        scope += ' · ' + paper.coverage.sampled_chunks + '/' + paper.coverage.total_chunks + ' 个块';
      }
      if (paper.coverage.truncated) scope += ' · 输入有删节';
      th.append(element('span', scope, 'pm-meta'));
      header.append(th);
    }
    head.append(header);
    const body = element('tbody');
    for (const key of matrix.dimensions) {
      const row = element('tr');
      const label = matrix.dimension_labels[key] || key;
      const th = element('th', label);
      th.scope = 'row';
      row.append(th);
      for (const paper of matrix.papers) row.append(renderCell(paper, paper.cells[key]));
      body.append(row);
    }
    table.append(head, body);
    scroll.append(table);
    return scroll;
  }

  async function copyText(text) {
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch (_) {
        // 桌面 WebView 可能限制 Clipboard API，继续使用选区复制。
      }
    }
    const previous = document.activeElement;
    const textArea = element('textarea', '', 'pm-copy-buffer');
    textArea.value = text;
    textArea.readOnly = true;
    document.body.append(textArea);
    try {
      textArea.select();
      if (!document.execCommand('copy')) throw new Error('剪贴板不可用');
    } finally {
      textArea.remove();
      previous?.focus();
    }
  }

  async function copy(view, matrix, format) {
    try {
      const content = format === 'md' ? matrix.markdown :
        await (await request(endpoint(matrix.matrix_id) + '/export?format=latex')).text();
      await copyText(content);
      updateStatus(view, format === 'md' ? '已复制 Markdown。' : '已复制 LaTeX。');
    } catch (error) {
      updateStatus(view, '复制失败：' + error.message);
    }
  }

  function renderBridge(view, matrix) {
    const bridge = element('div', '', 'pm-ai-bridge');
    const actions = element('div', '', 'pro-actions');
    actions.append(button('🛡️ 送空白去红队审计', () => {
      if (!window.IdeationWorkbench?.draftFromMatrix) {
        updateStatus(view, '构思工作台暂未就绪，请稍后重试。');
        return;
      }
      window.ResearchShell?.open?.('ideation');
      if (window.IdeationWorkbench.draftFromMatrix(view.id, matrix) === false) {
        updateStatus(view, '构思工作台暂未就绪，请稍后重试。');
      }
    }), button('📋 打开课题行动计划', async () => {
      try {
        if (window.ProjectWorkbench?.openSection) {
          await window.ProjectWorkbench.openSection(view.id, 'plans');
        } else {
          const tab = document.getElementById('rp-tab-plans') || document.querySelector('[data-rp-section-link="plans"]');
          if (!tab) throw new Error('行动计划页签暂未就绪。');
          tab.click();
        }
      } catch (error) {
        updateStatus(view, '未能打开行动计划。' + error.message);
      }
    }), button('💬 带此矩阵追问 AI', async () => {
      const points = matrix.synthesis.slice(0, 3).map((point, index) => `${index + 1}. ${point}`);
      const prompt = [`我想基于「${matrix.title}」继续讨论。`,
        ...(points.length ? ['跨篇横向洞察', ...points] : ['当前矩阵为原文对照，待提炼跨篇洞察。']),
        '请指出最值得追问的研究空白、需要补查的证据，以及一个可验证的下一步。'].join('\n');
      try {
        let project;
        if (window.ProjectChat?.start) {
          const data = await (await request('/api/research-projects/' + encodeURIComponent(view.id))).json();
          if (data.project?.id !== view.id) throw new Error('无法确认课题身份。');
          project = data.project;
        }
        if (project?.status === 'active') {
          await window.ProjectChat.start(project, null, prompt);
        } else {
          if (window.Chat?.isStreaming) throw new Error('请先停止当前生成，再新建普通会话。');
          const sessionId = await window.Chat?.createNewSession?.();
          if (!sessionId || window.Chat.currentSessionId !== sessionId || window.Chat.isStreaming) {
            throw new Error('未能确认已打开新普通会话，请重试。');
          }
        }
        const input = document.getElementById('user-input') || document.getElementById('input');
        if (input && input.value !== prompt) {
          input.value = prompt;
          if (typeof Event === 'function') input.dispatchEvent?.(new Event('input', {bubbles: true}));
          input.focus?.();
        }
        const message = input ? '已带入矩阵追问，可在科研对话中编辑后发送。' : '科研对话的输入框暂未就绪。';
        updateStatus(view, message);
        window.Chat?.toast?.(message);
      } catch (error) {
        updateStatus(view, '未能打开科研对话。' + error.message);
      }
    }));
    bridge.append(element('strong', '✨ AI 后续协作'), actions);
    return bridge;
  }

  function renderMatrix(view) {
    const result = view.nodes.result;
    result.replaceChildren();
    const matrix = view.matrix;
    if (!matrix) return;
    const actions = element('div', '', 'pro-actions');
    const csv = element('a', '下载 CSV');
    csv.href = endpoint(matrix.matrix_id) + '/export?format=csv';
    csv.download = 'paper-matrix-' + matrix.matrix_id + '.csv';
    actions.append(button('复制 Markdown', () => copy(view, matrix, 'md')),
      button('复制 LaTeX', () => copy(view, matrix, 'latex')), csv);
    if (matrix.title !== '论文对比矩阵') result.append(element('h4', matrix.title));
    result.append(actions);
    if (matrix.mode === 'extractive_preview') {
      result.append(element('p', '章节原文预览，未调用模型。', 'pro-desc'));
    } else {
      const stats = matrix.stats;
      result.append(element('p', '摘录已核验 ' + stats.verified_cells + ' 格 · 待人工核对 ' +
        stats.unverified_cells + ' 格 · 未提及 ' + stats.not_mentioned_cells + ' 格', 'pro-desc'));
      result.append(element('p', '摘录核验对照本机索引文本或摘要。未提及的范围以本次输入为准。', 'pro-desc'));
    }
    result.append(renderTable(matrix));
    if (matrix.synthesis.length || matrix.synthesis_note) {
      result.append(element('h4', '跨篇横向洞察'));
      const list = element('ul');
      for (const point of matrix.synthesis) list.append(element('li', point));
      if (matrix.synthesis.length) result.append(list);
      if (matrix.synthesis_note) result.append(element('p', matrix.synthesis_note, 'pro-desc'));
    }
    result.append(renderBridge(view, matrix));
  }

  function matrixOptionStatus(item) {
    if (!item) return '';
    const tags = [item.has_synthesis ? `深度分析(${item.synthesis_count}条洞察)` : '',
      item.mode === 'extractive_preview' ? '仅预览' : ''];
    return tags.filter(Boolean).join(' · ');
  }

  function formatMatrixOptionLabel(item) {
    const chars = [...String(item.title || '论文对比矩阵')];
    const title = chars.length > 26 ? chars.slice(0, 26).join('') + '…' : chars.join('');
    const date = new Date(item.created_at).toLocaleString();
    return [title, date, item.paper_ids.length + ' 篇', matrixOptionStatus(item)].filter(Boolean).join(' · ');
  }

  function updateHistoryStatus(view) {
    const selected = view.history.find(item => item.matrix_id === view.nodes.history.value);
    const badge = view.nodes.historyBadge;
    badge.textContent = matrixOptionStatus(selected);
    badge.hidden = !badge.textContent;
  }

  function renderHistory(view) {
    const select = view.nodes.history;
    const placeholder = view.historyLoading ? '正在读取历史记录…' :
      (view.history.length ? '选择一份历史矩阵' : '暂无历史记录');
    select.replaceChildren(element('option', placeholder));
    select.firstElementChild.value = '';
    for (const item of view.history) {
      const option = element('option', formatMatrixOptionLabel(item));
      option.title = item.title;
      option.value = item.matrix_id;
      select.append(option);
    }
    select.disabled = view.busy || !view.history.length;
    select.value = view.matrix?.matrix_id || '';
    updateHistoryStatus(view);
  }

  async function loadHistory(view) {
    const version = ++view.historyVersion;
    view.historyLoading = true;
    renderHistory(view);
    try {
      const response = await request(API + '?project_id=' + encodeURIComponent(view.id));
      const data = await response.json();
      if (version !== view.historyVersion) return;
      if (!Array.isArray(data.items)) throw new Error('历史记录无法判读');
      view.history = data.items;
      view.nodes.historyNote.textContent = '';
    } catch (error) {
      if (version === view.historyVersion) {
        view.nodes.historyNote.textContent = '历史记录读取失败：' + error.message;
      }
    } finally {
      if (version === view.historyVersion) {
        view.historyLoading = false;
        renderHistory(view);
      }
    }
  }

  function renderSelection(view) {
    const {count, generate, selectAll, preview, choices} = view.nodes;
    const checked = view.selected.size;
    const disabled = !view.ready || view.busy;
    count.textContent = '已选 ' + checked + ' 篇（可选 2–10 篇）';
    generate.disabled = disabled || checked < 2;
    selectAll.disabled = disabled || !view.papers.length;
    preview.disabled = disabled;
    for (const input of choices.querySelectorAll('input')) {
      input.disabled = disabled || (checked === MAX_PAPERS && !input.checked);
    }
  }

  function renderChoices(view) {
    const choices = view.nodes.choices;
    choices.replaceChildren();
    if (!view.papers.length) choices.append(element('p', '课题文献架暂无在架论文。'));
    for (const paper of view.papers) {
      const label = element('label', '', 'pm-choice');
      const input = element('input');
      input.type = 'checkbox';
      input.checked = view.selected.has(paper.paper_id);
      input.addEventListener('change', () => {
        if (input.checked) view.selected.add(paper.paper_id);
        else view.selected.delete(paper.paper_id);
        renderSelection(view);
      });
      const title = paper.title || paper.title_at_add;
      const unavailable = {missing: ' · 论文已不在本机库', unavailable: ' · 论文库不可读'};
      label.append(input, element('span', title + (unavailable[paper.paper_state] || '')));
      choices.append(label);
    }
    renderSelection(view);
  }

  function setBusy(view, busy) {
    view.busy = busy;
    renderSelection(view);
    renderHistory(view);
  }

  function showMatrix(view, matrix, matrixId = '') {
    if (matrix?.project_id !== view.id || (matrixId && matrix.matrix_id !== matrixId)) {
      throw new Error('响应与当前课题或矩阵不一致');
    }
    view.matrix = matrix;
    renderMatrix(view);
    updateStatus(view, matrixId ? '已打开历史矩阵。' : '对比矩阵已生成并保存。');
    if (!matrixId) {
      view.history.unshift({...matrix, has_synthesis: matrix.synthesis.length > 0, synthesis_count: matrix.synthesis.length});
      view.nodes.historyNote.textContent = '';
      void loadHistory(view);
    }
  }

  function renderProgress(view) {
    const {progress, bar, progressLabel, cancel, retry} = view.nodes;
    const job = view.job;
    retry.hidden = !view.retryJob;
    progress.hidden = !job;
    if (!job) return;
    bar.max = job.total;
    bar.value = job.completed;
    const title = job.current_title ? ' · ' + job.current_title : '';
    const phase = job.phase === 'synthesizing' ? '正在生成跨篇横向洞察…' :
      job.phase === 'extracting' ? '正在抽取 ' + job.completed + '/' + job.total + ' 篇' + title :
        '正在准备 ' + job.total + ' 篇论文…';
    progressLabel.textContent = phase + '（已用时 ' + Math.floor(job.elapsed_s) + 's）';
    cancel.disabled = view.cancelling;
  }

  function pauseWatching(view) {
    clearTimeout(view.pollTimer);
    const request = view.watchRequest;
    view.watchRequest = null;
    request?.abort();
  }

  function stopWatching(view) {
    pauseWatching(view);
    view.job = null;
    view.retryJob = null;
    view.cancelling = false;
    view.pollFailures = 0;
    renderProgress(view);
    setBusy(view, false);
  }

  function schedulePoll(view, id) {
    clearTimeout(view.pollTimer);
    if (view === activeView && view.root.isConnected !== false && !view.cancelling) {
      view.pollTimer = setTimeout(() => pollJob(view, id), POLL_MS);
    }
  }

  function acceptJob(view, job, id = job?.job_id) {
    if (!id || job?.job_id !== id || job.project_id !== view.id) {
      throw new Error('矩阵任务与当前课题或请求不一致');
    }
    if (job.status === 'running') {
      view.job = job;
      view.retryJob = null;
      view.pollFailures = 0;
      setBusy(view, true);
      updateStatus(view, '');
      renderProgress(view);
      schedulePoll(view, id);
      return;
    }
    if (job.status === 'done') {
      if (!job.matrix_id || job.matrix?.matrix_id !== job.matrix_id) throw new Error('矩阵任务结果无法判读');
      showMatrix(view, job.matrix);
    } else if (job.status === 'cancelled') updateStatus(view, '已取消矩阵生成。');
    else if (job.status === 'failed') updateStatus(view, '矩阵生成失败：' + job.error);
    else throw new Error('矩阵任务状态无法判读');
    stopWatching(view);
  }

  function jobEndpoint(id) {
    return JOBS + '/' + encodeURIComponent(id);
  }

  async function pollJob(view, id) {
    if (view !== activeView || view.root.isConnected === false || view.watchRequest ||
        (view.job?.job_id ?? view.retryJob) !== id) return;
    const controller = new AbortController();
    view.watchRequest = controller;
    try {
      const job = await requestJob(jobEndpoint(id), undefined, controller);
      if (view.watchRequest === controller) acceptJob(view, job, id);
    } catch (error) {
      if (view.watchRequest !== controller) return;
      const failed = ++view.pollFailures >= MAX_POLL_FAILURES;
      if (error.status === 404) stopWatching(view);
      else if (failed) {
        stopWatching(view);
        view.retryJob = id;
        renderProgress(view);
      } else schedulePoll(view, id);
      updateStatus(view, '矩阵进度读取失败：' + error.message +
        (view.retryJob && failed ? '。已暂停轮询，可手动重试或刷新课题。' : ''));
    } finally {
      if (view.watchRequest === controller) view.watchRequest = null;
    }
  }

  async function cancelJob(view) {
    const id = view.job?.job_id;
    if (!id || view.cancelling) return;
    view.cancelling = true;
    pauseWatching(view);
    renderProgress(view);
    try {
      const job = await requestJob(jobEndpoint(id) + '/cancel', {});
      if (view.job?.job_id === id) acceptJob(view, job, id);
    } catch (error) {
      if (view.job?.job_id === id) updateStatus(view, '取消矩阵生成失败：' + error.message);
    } finally {
      if (view.job?.job_id === id) {
        view.cancelling = false;
        renderProgress(view);
        schedulePoll(view, id);
      }
    }
  }

  function unsupportedJobs(error) {
    const detail = typeof error.detail === 'string' ? error.detail.trim().toLowerCase() : error.detail;
    return error.status === 405 || (error.status === 404 && (detail == null || detail === '' || detail === 'not found'));
  }

  async function resumeJob(view) {
    if (view !== activeView || view.busy || view.watchRequest) return;
    const controller = new AbortController();
    view.watchRequest = controller;
    try {
      const data = await requestJob(JOBS + '?project_id=' + encodeURIComponent(view.id) + '&active_only=true',
        undefined, controller);
      if (view.watchRequest !== controller) return;
      // 旧版的通用论文路由也可能接住此地址。
      view.jobsSupported = Array.isArray(data?.items);
      const active = view.jobsSupported && data.items.find(job => job.project_id === view.id && job.status === 'running');
      if (active) acceptJob(view, active);
    } catch (error) {
      if (view.watchRequest === controller && unsupportedJobs(error)) view.jobsSupported = false;
    } finally {
      if (view.watchRequest === controller) view.watchRequest = null;
    }
  }

  async function show(view, matrixId = '') {
    if (view.busy || (!matrixId && (!view.ready || view.selected.size < 2))) return;
    pauseWatching(view);
    view.retryJob = null;
    view.pollFailures = 0;
    renderProgress(view);
    setBusy(view, true);
    updateStatus(view, matrixId ? '正在读取历史矩阵…' : '正在生成对比矩阵…');
    try {
      if (matrixId) {
        showMatrix(view, await (await request(endpoint(matrixId))).json(), matrixId);
        return;
      }
      const body = {
        paper_ids: view.papers.filter(paper => view.selected.has(paper.paper_id)).map(paper => paper.paper_id),
        project_id: view.id,
        use_llm: !view.preview,
      };
      if (body.use_llm && view.jobsSupported !== false) {
        try {
          const response = await request(JOBS, body);
          acceptJob(view, await response.json());
          return;
        } catch (error) {
          if (!unsupportedJobs(error)) throw error;
          view.jobsSupported = false;
        }
      }
      showMatrix(view, await (await request(API, body)).json());
    } catch (error) {
      updateStatus(view, (matrixId ? '历史矩阵读取失败：' : '矩阵生成失败：') + error.message);
    } finally {
      if (!view.job) setBusy(view, false);
    }
  }

  function attach(view, root) {
    const selection = element('details', '', 'pm-selection');
    const count = element('summary');
    const choices = element('div', '', 'pm-choices');
    const selectAll = button('全选前 10 篇', () => {
      view.selected = new Set(view.papers.slice(0, MAX_PAPERS).map(paper => paper.paper_id));
      renderChoices(view);
    });
    selection.append(count, selectAll, choices);
    const actions = element('div', '', 'pro-actions pm-actions');
    const generate = button('生成对比矩阵', () => show(view));
    const preview = element('input');
    preview.type = 'checkbox';
    preview.checked = view.preview;
    preview.addEventListener('change', () => { view.preview = preview.checked; });
    const previewLabel = element('label', '', 'pm-choice');
    previewLabel.append(preview, element('span', '仅预览原文'));
    const history = element('select');
    history.addEventListener('change', () => {
      updateHistoryStatus(view);
      if (history.value) void show(view, history.value);
    });
    const historyLabel = element('label', '', 'pm-history');
    historyLabel.append(element('span', '历史对比记录'), history);
    const historyBadge = element('span', '', 'pm-badge pm-history-badge');
    actions.append(generate, previewLabel, historyLabel, historyBadge);
    const status = element('p', view.message, 'pro-desc');
    status.setAttribute('role', 'status');
    const progress = element('div', '', 'pm-progress');
    const bar = element('progress');
    bar.setAttribute('aria-label', '论文抽取进度');
    const progressLabel = element('p', '', 'pro-desc');
    progressLabel.setAttribute('role', 'status');
    const cancel = button('取消生成', () => cancelJob(view));
    progress.append(bar, progressLabel, cancel);
    const retry = button('重试读取进度', () => {
      if (view.retryJob && !view.watchRequest) {
        clearTimeout(view.pollTimer);
        view.pollFailures = 0;
        return pollJob(view, view.retryJob);
      }
    });
    const historyNote = element('p', '', 'pro-desc');
    historyNote.setAttribute('role', 'status');
    const result = element('div', '', 'pm-result');
    view.nodes = {choices, count, selectAll, generate, preview, history, historyBadge,
      historyNote, status, progress, bar, progressLabel, cancel, retry, result};
    root.className = 'pm-host';
    root.replaceChildren(element('h4', '论文对比矩阵'), selection, actions, status, retry, progress, historyNote, result);
    renderProgress(view);
    renderHistory(view);
    renderMatrix(view);
  }

  function mount(root, projectId, papers, ready) {
    if (!root) return;
    if (!projects.has(projectId)) {
      projects.set(projectId, {
        id: projectId, root: null, selected: new Set(), matrix: null, preview: false,
        history: [], historyVersion: 0, historyLoading: false, busy: false, message: '',
        job: null, retryJob: null, cancelling: false, pollFailures: 0, watchRequest: null,
      });
    }
    const view = projects.get(projectId);
    const switched = activeView !== view;
    if (switched && activeView) pauseWatching(activeView);
    activeView = view;
    view.papers = papers.filter(paper => paper.state === 'active');
    view.ready = ready;
    if (ready) {
      const current = new Set(view.papers.map(paper => paper.paper_id));
      view.selected = new Set([...view.selected].filter(id => current.has(id)));
    }
    const remounted = view.root !== root || root.dataset.matrixProject !== projectId;
    if (remounted) {
      pauseWatching(view);
      view.root = root;
      root.dataset.matrixProject = projectId;
      attach(view, root);
      void loadHistory(view);
    }
    if (switched || remounted) {
      const jobId = view.job?.job_id ?? view.retryJob;
      view.pollFailures = 0;
      if (jobId) schedulePoll(view, jobId);
      else void resumeJob(view);
    }
    renderChoices(view);
  }

  window.PaperMatrix = {mount, copyText, formatMatrixOptionLabel};
})();
