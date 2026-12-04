/* 文献架中的组会汇报包入口。 */
(function () {
  'use strict';

  const views = new Map();
  const mountedViews = new WeakMap();
  const pickerHosts = new WeakMap();
  let lastPickerHost = null;

  // 全局课题切换：最近挂载的 picker 仍在 DOM 中时自动跟随。
  window.addEventListener?.('ra:project-changed', event => {
    const root = lastPickerHost;
    if (!root || !root.isConnected) return;
    const state = pickerHosts.get(root);
    if (!state) return;
    const nextId = typeof event?.detail?.projectId === 'string' ? event.detail.projectId.trim() : '';
    if (!nextId || nextId === state.currentProjectId) return;
    state.currentProjectId = nextId;
    if (Array.from(state.select?.options || []).some(option => option.value === nextId)) state.select.value = nextId;
    const nextSelected = nextId === state.handoffProjectId ? state.handoffSelected : [];
    mountProjectView(state.body, nextId, nextSelected);
  });
  const depthLabels = {body: '正文选段', abstract_only: '仅摘要', metadata_only: '仅元数据'};
  const packetsEndpoint = '/api/group-meeting/packets';
  const pptxEndpoint = '/api/group-meeting/pptx';

  function node(tag, text = '', className = '') {
    const element = document.createElement(tag);
    element.textContent = text;
    element.className = className;
    return element;
  }

  function button(text, handler) {
    const element = node('button', text);
    element.type = 'button';
    element.addEventListener('click', handler);
    return element;
  }

  async function api(path, init) {
    const response = await fetch(path, init);
    const result = await response.json();
    if (!response.ok) {
      throw new Error(typeof result?.detail === 'string' ? result.detail : '请求失败（' + response.status + '）');
    }
    return result;
  }

  function historyOption(text, value = '') {
    const option = node('option', text);
    option.value = value;
    return option;
  }

  function activeHistoryId(view, kind) {
    return (kind === 'pptx' ? view.pptx.deck?.deck_id : view.packet?.packet_id) || '';
  }

  function updateHistorySelect(view, kind) {
    const history = view.history[kind];
    history.select.value = history.detail?.id || activeHistoryId(view, kind);
    if (!history.select.value) history.select.value = '';
    history.select.disabled = (kind === 'pptx' ? view.pptx.busy : view.busy) ||
      history.select.options.length < 2;
  }

  function startHistoryWrite(view, kind) {
    const history = view.history[kind];
    // 已开始生成或修改时，较晚返回的历史详情不能覆盖当前版本。
    history.detail = null;
    history.status.textContent = '';
    updateHistorySelect(view, kind);
  }

  async function refreshHistory(view, kind) {
    const history = view.history[kind];
    const request = history.listRequest = Symbol();
    const query = '?project_id=' + encodeURIComponent(view.projectId) + '&limit=20';
    try {
      const {items} = await api(history.endpoint + query);
      if (history.listRequest !== request) return;
      const entries = items.map(item => {
        const date = new Date(item.created_at);
        const time = Number.isNaN(+date) ? '' : date.toLocaleString('zh-CN');
        const details = kind === 'pptx'
          ? ['v' + item.revision, item.title, item.slide_count + ' 页', time]
          : [time, item.paper_ids.length + ' 篇', item.title];
        return historyOption(details.filter(Boolean).join(' · '), item[history.idKey]);
      });
      history.select.replaceChildren(historyOption(entries.length ? '选择' + history.label : '暂无' + history.label),
        ...entries);
    } catch (_) {
      if (history.listRequest !== request) return;
      history.select.replaceChildren(historyOption(history.label + '暂不可用'));
    }
    updateHistorySelect(view, kind);
  }

  async function loadHistoryItem(view, kind) {
    const history = view.history[kind];
    const id = history.select.value;
    if (!id) {
      history.detail = null;
      history.status.textContent = '';
      updateHistorySelect(view, kind);
      return;
    }
    const detail = history.detail = {id};
    history.status.textContent = '正在读取…';
    try {
      const item = await api(history.endpoint + '/' + encodeURIComponent(id));
      if (history.detail !== detail) return;
      if (item?.[history.idKey] !== id || item.project_id !== view.projectId) {
        throw new Error('服务未返回当前课题的记录');
      }
      if (kind === 'pptx') {
        const pptx = view.pptx;
        if (pptx.deck?.deck_id !== id) pptx.changes.value = '';
        pptx.deck = item;
        renderDeck(pptx);
        pptx.root.open = true;
        pptx.status.textContent = '';
      } else {
        view.packet = item;
        renderResult(view);
        setStatus(view, '');
      }
      history.status.textContent = '已载入。';
    } catch (error) {
      if (history.detail !== detail) return;
      history.status.textContent = '读取失败 · ' + error.message;
    }
    history.detail = null;
    updateHistorySelect(view, kind);
  }

  function createHistoryBar(view) {
    const bar = node('div', '', 'gm-history-bar');
    view.history = {};
    for (const [kind, label, endpoint, idKey] of [
      ['packets', '历史汇报包', packetsEndpoint, 'packet_id'],
      ['pptx', '历史组会 PPT', pptxEndpoint, 'deck_id'],
    ]) {
      const select = node('select');
      select.dataset.gmHistory = kind;
      select.append(historyOption('正在读取' + label + '…'));
      select.disabled = true;
      select.addEventListener('change', () => loadHistoryItem(view, kind));
      const wrapper = node('label');
      wrapper.append(node('span', label), select);
      const status = node('p', '', 'gm-history-status');
      status.setAttribute('role', 'status');
      const row = node('div', '', 'gm-history-row');
      row.append(wrapper, status);
      bar.append(row);
      view.history[kind] = {select, status, label, endpoint, idKey};
    }
    return bar;
  }

  function list(items) {
    const element = node('ul');
    for (const item of items) element.append(node('li', item));
    return element;
  }

  function timeLine(plan) {
    return Object.entries(plan).map(([phase, minutes]) => phase + ' ' + minutes + ' 分钟').join(' · ');
  }

  function evidenceList(items, fallback) {
    return list(items.length ? items.map(item => {
      const locator = [item.section || '未标注章节', item.chunk_id == null ? '' : '块 #' + item.chunk_id];
      return [item.text, ...locator.filter(Boolean), item.preview && '原文预览'].filter(Boolean).join(' · ');
    }) : [fallback]);
  }

  function paperCard(paper) {
    const card = node('article', '', 'p0-report-card');
    const metadata = [paper.arxiv_id || paper.paper_id, paper.venue, paper.year,
      depthLabels[paper.reading_depth], paper.published && '首次公开 ' + paper.published,
      paper.updated && '修订 ' + paper.updated, paper.accepted && '录用 ' + paper.accepted,
      paper.arxiv_id && paper.version == null && '索引版本未标明',
      paper.latest_arxiv_version && paper.latest_arxiv_version !== paper.version
        && '库内元数据观测到 v' + paper.latest_arxiv_version,
      paper.coverage.truncated && '输入含选段或删节'];
    card.append(
      node('h4', paper.title),
      node('p', metadata.filter(Boolean).join(' · '), 'pm-meta'),
      node('p', paper.why_present),
      node('p', '本场分配 · ' + timeLine(paper.packet_time_plan)),
      node('p', '单篇展开 · ' + timeLine(paper.time_plan), 'pm-meta'),
      node('h5', '问题与方法'),
      evidenceList(paper.problem_and_method, '当前材料未定位到可引用要点。'),
      node('h5', '核心结果'),
      evidenceList(paper.key_results, '本次未核实关键结果或具体数字。'),
      node('h5', '讨论与课题启发'),
      node('p', paper.project_relevance),
      list(paper.discussion_questions),
    );
    try {
      const url = new URL(paper.url);
      if (url.protocol === 'https:' || url.protocol === 'http:') {
        const source = node('a', '打开原文');
        source.href = url.href;
        source.target = '_blank';
        source.rel = 'noopener noreferrer';
        card.append(source);
      }
    } catch (_) {
      // 源地址缺失或无法作为网页打开。
    }
    for (const note of paper.notes) {
      const details = node('details');
      const source = [note.kind, note.paper_id, note.created_at,
        note.version_unconfirmed && '版本对应关系未确认', note.truncated && '摘录有删节'];
      details.append(node('summary', '复用笔记 · ' + source.filter(Boolean).join(' · ')),
        node('blockquote', note.excerpt));
      card.append(details);
    }
    return card;
  }

  function setStatus(view, text) {
    view.message = text;
    view.status.textContent = text;
  }

  function renderResult(view) {
    const packet = view.packet;
    view.output.replaceChildren();
    if (!packet) return;
    const actions = node('div', '', 'pro-actions');
    for (const [text, key] of [['复制 Markdown 讲稿', 'markdown'], ['复制幻灯片大纲', 'slides']]) {
      actions.append(button(text, async () => {
        try {
          await window.PaperMatrix.copyText(packet[key]);
          setStatus(view, '已复制' + (key === 'slides' ? '幻灯片大纲' : ' Markdown 讲稿'));
        } catch (error) {
          setStatus(view, '复制失败 · ' + error.message);
        }
      }));
    }
    const scope = packet.verification_scope;
    view.output.append(
      node('h4', packet.title),
      node('p', packet.time_plan.total_minutes + ' 分钟 · ' + scope.paper_count + ' 篇 · 含开场和总结'),
      actions,
      ...packet.papers.map(paperCard),
      node('p', '核实范围 · ' + scope.window + ' · ' + scope.sources.join('、')),
    );
    if (scope.gaps.length) view.output.append(list(scope.gaps));
  }

  async function generate(view) {
    if (view.busy) return;
    if (!view.projectId) {
      setStatus(view, '请先选择一个课题。');
      return;
    }
    if (view.selected.length > 8 && view.source.value === 'selected') {
      setStatus(view, '请将当前勾选缩减至 8 篇以内。');
      return;
    }
    const body = {project_id: view.projectId, use_llm: view.model.checked};
    if (view.source.value === 'selected') {
      if (!view.selected.length) {
        setStatus(view, '请先勾选论文，或改用全部组会候选。');
        return;
      }
      body.paper_ids = view.selected;
    } else {
      body.limit = 8;
    }
    view.busy = true;
    view.submit.disabled = true;
    startHistoryWrite(view, 'packets');
    setStatus(view, '正在生成组会汇报包…');
    try {
      const result = await api('/api/group-meeting/packet', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body),
      });
      if (!result.packet_id || result.project_id !== view.projectId || !Array.isArray(result.papers)) {
        throw new Error('服务未返回当前课题的组会汇报包');
      }
      view.packet = result;
      renderResult(view);
      setStatus(view, '汇报包已保存。');
      void refreshHistory(view, 'packets');
    } catch (error) {
      setStatus(view, '生成失败 · ' + error.message);
    } finally {
      view.busy = false;
      view.submit.disabled = false;
      updateHistorySelect(view, 'packets');
    }
  }

  function field(label, tag, placeholder) {
    const wrapper = node('label', '', 'pro-desc');
    const input = node(tag);
    input.setAttribute('aria-label', label);
    input.placeholder = placeholder;
    wrapper.append(node('span', label + ' '), input);
    return {wrapper, input};
  }

  function renderDeck(pptx) {
    const deck = pptx.deck;
    if (!deck) return;
    const qa = deck.qa_report;
    const issues = [
      ['重叠', qa.overlaps], ['越界', qa.out_of_bounds],
      ['密度', qa.dense_slides], ['占位文案', qa.leftover_placeholders],
    ].filter(([, entries]) => entries.length).map(([name, entries]) =>
      name + '（第 ' + [...new Set(entries.map(entry => entry.slide))].join('、') + ' 页）');
    const download = node('a', '下载 .pptx');
    download.href = pptxEndpoint + '/' + encodeURIComponent(deck.deck_id) + '/download';
    download.setAttribute('download', '');
    const outline = node('div');
    const sectionLabels = {agenda: '汇报提纲', papers: '一、论文阅读', progress: '二、进展汇报'};
    let previous;
    let pages;
    for (const slide of deck.slides_summary) {
      if (!pages || slide.section !== previous) {
        previous = slide.section;
        if (sectionLabels[previous]) outline.append(node('h5', sectionLabels[previous]));
        pages = node('ul');
        outline.append(pages);
      }
      pages.append(node('li', '第 ' + slide.page + ' 页 · ' + slide.title));
    }
    pptx.output.replaceChildren(
      node('h4', deck.title),
      node('p', '第 ' + deck.revision + ' 版 · ' + deck.slide_count + ' 页 · 排版质检' +
        (qa.passed ? '通过' : '告警 · ' + issues.join('、')), 'pro-desc'),
      outline,
      download,
      button('复制本机路径', async () => {
        try {
          await window.PaperMatrix.copyText(deck.output_path);
          pptx.status.textContent = '本机路径已复制。';
        } catch (error) {
          pptx.status.textContent = '复制失败 · ' + error.message;
        }
      }),
      node('p', '本机文件 · ' + deck.output_path, 'pro-desc'),
    );
    for (const note of [deck.deck_plan.model_note, deck.deck_plan.instruction_note].filter(Boolean)) {
      pptx.output.append(node('p', note, 'pro-desc'));
    }
    pptx.revision.hidden = false;
  }

  async function submitDeck(view, revise) {
    const pptx = view.pptx;
    if (pptx.busy) return;
    const body = {use_llm: view.model.checked};
    let endpoint = pptxEndpoint + '/generate';
    if (revise) {
      if (!pptx.deck) return;
      body.instructions = pptx.changes.value.trim();
      if (!body.instructions) {
        pptx.status.textContent = '请先输入修改要求。';
        return;
      }
      endpoint = pptxEndpoint + '/' + encodeURIComponent(pptx.deck.deck_id) + '/revise';
    } else {
      if (!view.projectId) {
        pptx.status.textContent = '请先选择一个课题。';
        return;
      }
      body.template_path = pptx.template.value.trim();
      if (!body.template_path) {
        pptx.status.textContent = '请填写本机 .pptx 模板路径。';
        return;
      }
      body.project_id = view.projectId;
      body.presenter = pptx.presenter.value.trim();
      body.instructions = pptx.instructions.value.trim();
      const progress = pptx.progress.value.trim();
      const progressPath = pptx.progressPath.value.trim();
      if (progress && progressPath) {
        pptx.status.textContent = '实验进展内容与本机文件路径请选择一种。';
        return;
      }
      if (progress) body.progress = progress;
      if (progressPath) body.progress_path = progressPath;
      if (view.source.value === 'selected') {
        if (!view.selected.length || view.selected.length > 8) {
          pptx.status.textContent = '请选择 1–8 篇论文，或改用全部组会候选。';
          return;
        }
        body.paper_ids = view.selected;
      } else {
        body.limit = 8;
      }
    }
    pptx.busy = pptx.generate.disabled = pptx.revise.disabled = true;
    startHistoryWrite(view, 'pptx');
    pptx.status.textContent = revise ? '正在修改这版 PPT…' : '正在生成 PPT…';
    try {
      const result = await api(endpoint, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
      });
      const deck = result.deck;
      if (!deck?.deck_id || deck.project_id !== view.projectId || !deck.qa_report ||
          (revise && deck.parent_deck_id !== pptx.deck.deck_id)) {
        throw new Error('服务未返回当前课题的 PPT 版本');
      }
      pptx.deck = deck;
      if (revise) pptx.changes.value = '';
      renderDeck(pptx);
      pptx.status.textContent = revise ? '修改后的版本已保存。' : 'PPT 已保存。';
      void refreshHistory(view, 'pptx');
    } catch (error) {
      pptx.status.textContent = (revise ? '修改失败 · ' : '生成失败 · ') + error.message;
    } finally {
      pptx.busy = pptx.generate.disabled = pptx.revise.disabled = false;
      updateHistorySelect(view, 'pptx');
    }
  }

  function createDeckPanel(view) {
    const root = node('details', '', 'p0-report-card p0-pptx');
    const template = field('本机 PPTX 模板路径', 'input', '/Users/…/template.pptx');
    const presenter = field('汇报人姓名', 'input', '姓名');
    const instructions = field('PPT 定制要求', 'textarea', '每篇拆 2 页，核心数字用表格');
    const progress = field('二、实验进展内容（选填，动机/框架/实验结果/TODO）', 'textarea',
      '动机：…\n框架：…\n实验结果：…\nTODO：…');
    const progressPath = field('或本地进展文件路径（.md/.txt，可用 .json）', 'input', '/Users/…/progress.md');
    const changes = field('按要求修改这版 PPT', 'textarea', '2.3 实验结果改为：填入本次实测结果');
    const generate = button('按模板生成 PPT', () => submitDeck(view, false));
    const revise = button('生成修改版', () => submitDeck(view, true));
    const status = node('p', '', 'pro-desc');
    status.setAttribute('role', 'status');
    const output = node('div');
    const revision = node('div');
    revision.hidden = true;
    revision.append(changes.wrapper, revise);
    root.append(node('summary', '套用 PPT 模板生成 / 修改'),
      template.wrapper, presenter.wrapper, instructions.wrapper, progress.wrapper, progressPath.wrapper,
      generate, status, output, revision);
    return {root, template: template.input, presenter: presenter.input, instructions: instructions.input,
      progress: progress.input, progressPath: progressPath.input,
      changes: changes.input, generate, revise, status, output, revision, busy: false};
  }

  function mountProjectView(root, projectId, selected = []) {
    if (!root || !projectId) return;
    const selectedList = Array.isArray(selected) ? selected : [];
    if (!views.has(projectId)) views.set(projectId, {projectId, message: '', busy: false});
    const view = views.get(projectId);
    view.selected = selectedList;
    if (view.root !== root || mountedViews.get(root) !== view) {
      const previousSource = view.source?.value;
      const previousModel = view.model?.checked;
      view.root = root;
      mountedViews.set(root, view);
      view.source = node('select');
      view.source.setAttribute('aria-label', '汇报包的论文来源');
      const chosen = node('option', '当前勾选');
      chosen.value = 'selected';
      const candidates = node('option', '全部组会候选（最多 8 篇）');
      candidates.value = 'feedback';
      view.source.append(chosen, candidates);
      view.source.value = previousSource || (selectedList.length ? 'selected' : 'feedback');
      view.source.addEventListener('change', () => { view.sourceChanged = true; });
      view.model = node('input');
      view.model.type = 'checkbox';
      view.model.checked = previousModel ?? true;
      const modelLabel = node('label');
      modelLabel.append(view.model, document.createTextNode(' 使用当前模型'));
      view.submit = button('生成组会汇报包', () => generate(view));
      view.submit.disabled = view.busy;
      view.status = node('p', view.message, 'pro-desc');
      view.status.setAttribute('role', 'status');
      view.output = node('div');
      const toolbar = node('div', '', 'pro-actions');
      toolbar.append(view.source, modelLabel, view.submit);
      root.classList.add('p0-meeting');
      view.pptx ??= createDeckPanel(view);
      view.historyBar ??= createHistoryBar(view);
      root.replaceChildren(toolbar, view.historyBar, view.status, view.pptx.root, view.output);
      renderResult(view);
      void refreshHistory(view, 'packets');
      void refreshHistory(view, 'pptx');
    }
    view.source.options[0].textContent = '当前勾选（' + selectedList.length + ' 篇）';
    if (!view.sourceChanged) view.source.value = selectedList.length ? 'selected' : 'feedback';
  }

  function mountWithPicker(root, initialProjectId, selectedList) {
    lastPickerHost = root;
    let state = pickerHosts.get(root);
    if (!state) {
      const pickerBar = node('div', '', 'gm-project-picker pro-actions');
      const select = node('select');
      select.dataset.gmProjectPicker = 'true';
      select.setAttribute('aria-label', '选择组会汇报课题');
      const label = node('label');
      label.append(node('span', '汇报课题 '), select);
      const status = node('p', '', 'pro-desc gm-picker-status');
      status.setAttribute('role', 'status');
      const body = node('div', '', 'gm-picker-body');
      pickerBar.append(label, status);
      root.classList.add('p0-meeting');
      root.replaceChildren(pickerBar, body);
      state = {select, status, body, loadToken: 0, handoffProjectId: '', handoffSelected: [], currentProjectId: ''};
      pickerHosts.set(root, state);
      select.addEventListener('change', () => {
        const nextId = select.value;
        state.currentProjectId = nextId;
        if (nextId) window.ProjectContext?.setActive?.(nextId, {phase: 'reports', silent: true});
        if (!nextId) {
          mountedViews.delete(state.body);
          state.body.replaceChildren();
          return;
        }
        const nextSelected = nextId === state.handoffProjectId ? state.handoffSelected : [];
        mountProjectView(state.body, nextId, nextSelected);
      });
    }
    const requestedId = typeof initialProjectId === 'string' ? initialProjectId.trim() : '';
    if (requestedId) {
      state.handoffProjectId = requestedId;
      state.handoffSelected = selectedList;
      state.currentProjectId = requestedId;
      mountProjectView(state.body, requestedId, selectedList);
    } else if (selectedList.length) {
      state.handoffSelected = selectedList;
    }
    const token = ++state.loadToken;
    state.select.disabled = true;
    if (!state.select.options.length) state.select.replaceChildren(historyOption('正在读取活跃课题…'));
    state.status.textContent = '';
    return api('/api/research-projects').then(data => {
      if (state.loadToken !== token) return;
      const all = Array.isArray(data?.projects) ? data.projects : [];
      const active = all.filter(project => project && typeof project.id === 'string' && project.id && project.status !== 'archived');
      const options = active.map(project => historyOption(project.title || project.id, project.id));
      let contextId = '';
      if (!requestedId && !state.currentProjectId) {
        const fromContext = window.ProjectContext?.getActiveId?.();
        contextId = typeof fromContext === 'string' ? fromContext.trim() : '';
      }
      const desiredId = requestedId || state.currentProjectId ||
        (active.some(project => project.id === contextId) ? contextId : '');
      let chosenId = active.some(project => project.id === desiredId) ? desiredId : (active[0]?.id || '');
      if (desiredId && !active.some(project => project.id === desiredId)) {
        const matched = all.find(project => project && project.id === desiredId);
        options.unshift(historyOption(matched?.title || desiredId, desiredId));
        chosenId = desiredId;
      }
      if (options.length) {
        state.select.replaceChildren(...options);
        state.select.disabled = false;
        state.select.value = chosenId;
        state.currentProjectId = chosenId;
        state.status.textContent = '';
        const chosenSelected = chosenId === state.handoffProjectId ? state.handoffSelected : [];
        mountProjectView(state.body, chosenId, chosenSelected);
      } else {
        state.select.replaceChildren(historyOption('暂无活跃课题'));
        state.select.disabled = true;
        state.currentProjectId = '';
        mountedViews.delete(state.body);
        state.body.replaceChildren();
        state.status.textContent = '当前没有活跃课题，请先在「课题与关注方向」创建课题。';
      }
    }).catch(error => {
      if (state.loadToken !== token) return;
      state.select.replaceChildren(historyOption(requestedId || '课题列表暂不可用', requestedId || ''));
      state.select.disabled = !requestedId;
      if (requestedId) state.select.value = requestedId;
      state.status.textContent = '课题列表读取失败 · ' + error.message;
    });
  }

  function mount(root, projectId, selected = [], opts = {}) {
    if (!root) return;
    const selectedList = Array.isArray(selected) ? selected : [];
    const pid = typeof projectId === 'string' ? projectId.trim() : '';
    if (opts?.showProjectPicker || !pid) {
      return mountWithPicker(root, pid, selectedList);
    }
    return mountProjectView(root, pid, selectedList);
  }

  window.GroupMeeting = {mount};
})();
