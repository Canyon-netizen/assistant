/* 文献架中的组会汇报包入口。 */
(function () {
  'use strict';

  const views = new Map();
  const depthLabels = {body: '正文选段', abstract_only: '仅摘要', metadata_only: '仅元数据'};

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
    setStatus(view, '正在生成组会汇报包…');
    try {
      const response = await fetch('/api/group-meeting/packet', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body),
      });
      const result = await response.json();
      if (!response.ok) {
        throw new Error(typeof result.detail === 'string' ? result.detail : '请求失败（' + response.status + '）');
      }
      if (!result.packet_id || result.project_id !== view.projectId || !Array.isArray(result.papers)) {
        throw new Error('服务未返回当前课题的组会汇报包');
      }
      view.packet = result;
      renderResult(view);
      setStatus(view, '汇报包已保存。');
    } catch (error) {
      setStatus(view, '生成失败 · ' + error.message);
    } finally {
      view.busy = false;
      view.submit.disabled = false;
    }
  }

  function mount(root, projectId, selected) {
    if (!root) return;
    if (!views.has(projectId)) views.set(projectId, {projectId, message: '', busy: false});
    const view = views.get(projectId);
    view.selected = selected;
    if (view.root !== root) {
      const previousSource = view.source?.value;
      const previousModel = view.model?.checked;
      view.root = root;
      view.source = node('select');
      view.source.setAttribute('aria-label', '汇报包的论文来源');
      const chosen = node('option', '当前勾选');
      chosen.value = 'selected';
      const candidates = node('option', '全部组会候选（最多 8 篇）');
      candidates.value = 'feedback';
      view.source.append(chosen, candidates);
      view.source.value = previousSource || (selected.length ? 'selected' : 'feedback');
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
      root.replaceChildren(toolbar, view.status, view.output);
      renderResult(view);
    }
    view.source.options[0].textContent = '当前勾选（' + selected.length + ' 篇）';
    if (!view.sourceChanged) view.source.value = selected.length ? 'selected' : 'feedback';
  }

  window.GroupMeeting = {mount};
})();
