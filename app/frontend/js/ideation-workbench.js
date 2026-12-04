/* 构思工作台：从课题文献空白进入红队审计、拓文和方案生成。 */
(function () {
  'use strict';

  const DISCOVERY = '/api/discovery';
  const IDEA_JOBS = DISCOVERY + '/idea-validate/jobs';
  const MATRIX = '/api/papers/compare-matrix';
  const POLL_MS = 1500;
  const JOB_TIMEOUT_MS = 15000;
  const MAX_POLL_FAILURES = 5;
  const jobSteps = ['① 拆解与检索式', '② 检索先验文献', '③ 三层红队审查'];
  const stageStep = {queued: 0, decompose: 0, search: 1, red_team: 2, saving: 3};
  const views = new WeakMap();
  const verdicts = new Map([
    ['go', '🟢 可以立项'], ['pivot', '🟡 先验证或调整'], ['stop', '🔴 建议止损'],
  ]);
  const overlap = new Map([['high', '高'], ['medium', '中'], ['low', '低']]);
  const relations = new Map([
    ['reference', '种子引用'], ['cited_by', '直接引用种子'], ['related', '语义邻近'], ['keyword', '关键词命中'],
  ]);
  const auditFields = {
    novelty: '新颖性', technical_soundness: '技术可靠性',
    data_and_baselines: '数据与基线', compute_and_engineering: '算力与工程',
  };
  const killFields = {
    goal: '验证目标', dataset_subset: '数据子集', baseline: '对照基线',
    duration_estimate: '预计用时', pass_criterion: '通过条件', kill_criterion: '终止条件',
  };

  const esc = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  const ideaLimit = 8000;
  const rows = value => Array.isArray(value) ? value : [];
  const detailPath = (path, id) => path + '/' + encodeURIComponent(id);
  const value = (view, id) => view.field(id).value.trim();
  const checked = (view, id) => view.field(id).checked;
  const note = text => `<p class="iw-note">${esc(text)}</p>`;
  const button = (label, action, primary = false) =>
    `<button type="button" data-iw-action="${esc(action)}"${primary ? ' class="iw-primary"' : ''}>${esc(label)}</button>`;
  const choice = (id, label, selected = false) =>
    `<label class="iw-choice"><input id="iw-${id}" type="checkbox"${selected ? ' checked' : ''}> ${esc(label)}</label>`;

  async function request(path, body, signal) {
    const options = body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    };
    if (signal) options.signal = signal;
    const response = await fetch(path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = Array.isArray(data?.detail) ? data.detail.map(item => item?.msg).join('；') : data?.detail;
      throw Object.assign(new Error(typeof detail === 'string' && detail ? detail : `请求失败（HTTP ${response.status}）`),
        {status: response.status, detail: data?.detail});
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('响应内容无法判读。');
    return data;
  }

  function requireRows(data, key) {
    if (!Array.isArray(data[key])) throw new Error('列表内容无法判读。');
    return data[key];
  }

  function paperLink(paper) {
    const title = esc(paper.title);
    const address = paper.source_url || paper.url;
    if (typeof address !== 'string' || !/^https?:\/\/[^/\\?#]/i.test(address.trim())) return title;
    try {
      const url = new URL(address);
      if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
        return `<a href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">${title}</a>`;
      }
    } catch {
      // 地址缺失或格式无效时仍展示论文标题。
    }
    return title;
  }

  function citations(evidence) {
    const links = rows(evidence).map(paperLink);
    return links.length ? `<p class="iw-note"><strong>依据</strong> · ${links.join('；')}</p>` : '';
  }

  function warnings(report) {
    const notes = [report.degradation_note, ...rows(report.source_warnings)].filter(Boolean);
    return notes.length ? `<ul class="iw-warnings">${notes.map(item => `<li>${esc(item)}</li>`).join('')}</ul>` : '';
  }

  function description(items) {
    return `<dl class="iw-fields">${items.map(([label, text]) => `<div><dt>${esc(label)}</dt><dd>${esc(text || '未提供')}</dd></div>`).join('')}</dl>`;
  }

  function section(label, content) {
    return `<section class="iw-card"><h3>${esc(label)}</h3>${content}</section>`;
  }

  function verdictPill(verdict) {
    return `<span class="iw-verdict" data-verdict="${esc(verdict)}">${esc(verdicts.get(verdict) || '结论未提供')}</span>`;
  }

  function bindButtons(host, action, handler) {
    const buttons = [...host.querySelectorAll('[data-iw-action]')].filter(node => node.dataset.iwAction === action);
    buttons.forEach((node, index) => node.addEventListener('click', () => handler(index, node)));
  }

  function showTab(view, selected) {
    for (const tab of view.tabs) {
      const active = tab.dataset.iwTab === selected;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      view.field('panel-' + tab.dataset.iwTab).hidden = !active;
    }
    if (view.activeTab === selected) return;
    view.activeTab = selected;
    if (selected === 'redteam') {
      if (view.job) scheduleJobPoll(view);
      else void resumeJob(view);
    }
    else pauseJobWatch(view);
  }

  function draftIdea(view, draft) {
    const input = view.field('idea-input');
    view.matrixDraft = null;
    view.field('idea-draft-status').textContent = '';
    showTab(view, 'redteam');
    input.value = draft.slice(0, ideaLimit);
    input.focus?.();
    input.setSelectionRange?.(input.value.length, input.value.length);
  }

  function gapDraft(gap, context) {
    return `根据「${context}」发现的待核对空白：${gap}\n\n我想检验的假设：\n拟议方法与基线：\n最小可验证实验：`;
  }

  function selectedProject(view) {
    return view.projects.find(project => project.id === view.projectId);
  }

  function objective(project) {
    const text = project.objective?.trim();
    if (!text) return note('课题尚未填写研究目标。');
    const chars = Array.from(text);
    if (chars.length <= 220) return `<p class="iw-objective"><strong>研究目标</strong> · ${esc(text)}</p>`;
    return `<details class="iw-objective"><summary><strong>研究目标</strong> · 展开全文<span class="iw-objective-preview"> · ${esc(chars.slice(0, 220).join(''))}…</span></summary><p>${esc(text)}</p></details>`;
  }

  function launchDesigner(project) {
    if (!window.Designer?.setMode) throw new Error('方案生成模块暂不可用。');
    if (project) {
      window.Designer.setMode(true, {
        projectId: project.id, projectTitle: project.title,
        literature: window.ProjectPlans?.currentLiterature?.(project.id),
      });
    } else {
      window.Designer.setMode(true);
    }
    // Designer 自带聊天导航；保留 Chat 的入口供单独挂载时使用。
    if (!window.setActivity) window.Chat?.setActivity?.('chat');
  }

  function renderProject(view) {
    const project = selectedProject(view);
    view.field('objective').innerHTML = project ? objective(project) : '';
    const host = view.field('designer-context');
    host.innerHTML = project
      ? `<h3>${esc(project.title)}</h3>${objective(project)}${button('新建课题会话讨论方案', 'project-chat')}`
      : note('当前未绑定课题。');
    bindButtons(host, 'project-chat', async (_, control) => {
      if (view.startingChat) return;
      view.startingChat = true;
      control.disabled = true;
      try {
        if (!window.ProjectChat?.start) throw new Error('课题会话模块暂不可用。');
        view.field('designer-status').textContent = '正在新建课题会话…';
        await window.ProjectChat.start(project);
        window.Designer?.setMode?.(false);
        view.field('designer-status').textContent = '课题会话已打开。';
      } catch (error) {
        view.field('designer-status').textContent = '课题会话未打开。' + error.message;
      } finally {
        view.startingChat = false;
        control.disabled = false;
      }
    });
  }

  function matrixLibraryAction(view, host, projectId) {
    bindButtons(host, 'matrix-library', async () => {
      try {
        if (!window.ProjectWorkbench?.open) throw new Error('课题工作台暂不可用。');
        await window.ProjectWorkbench.open(projectId);
      } catch (error) {
        view.field('project-status').textContent = error.message;
      }
    });
  }

  async function loadMatrix(view) {
    const version = ++view.matrixVersion;
    const project = selectedProject(view);
    const host = view.field('matrix');
    view.matrix = null;
    if (!project) {
      host.textContent = '';
      return;
    }
    host.innerHTML = note('正在读取最新对比矩阵…');
    const library = button('打开课题文献架生成对比矩阵', 'matrix-library');
    try {
      // 服务端的历史按时间从新到旧返回。
      const list = await request(MATRIX + '?project_id=' + encodeURIComponent(project.id));
      if (version !== view.matrixVersion) return;
      const items = requireRows(list, 'items');
      const latest = items.find(item => item.has_synthesis === true) || items[0];
      if (!latest) {
        host.innerHTML = note('该课题还没有对比矩阵。可在文献架选取论文，生成矩阵后回到这里起草想法。') + library;
        matrixLibraryAction(view, host, project.id);
        return;
      }
      const matrix = await request(detailPath(MATRIX, latest.matrix_id));
      if (version !== view.matrixVersion) return;
      const synthesis = requireRows(matrix, 'synthesis');
      view.matrix = matrix;
      host.innerHTML = `<h3>${esc(matrix.title || latest.title)}</h3>
        ${latest !== items[0] ? note('已优先载入最近一份深度对比矩阵（跳过较新的纯预览矩阵）') : ''}
        ${synthesis.length ? `<h4>综合判断与研究空白</h4><ul class="iw-insights">${synthesis.map(point =>
          `<li><p>${esc(point)}</p>${button('基于此空白起草 Idea →', 'matrix-draft')}</li>`).join('')}</ul>`
          : note(matrix.synthesis_status === 'disabled' ? '该矩阵未启用综合判断。' : '该矩阵暂无综合判断。') + library}
        ${matrix.synthesis_note ? note(matrix.synthesis_note) : ''}`;
      bindButtons(host, 'matrix-draft', index => {
        view.ideaProjectId = project.id;
        draftIdea(view, gapDraft(synthesis[index], matrix.title || latest.title));
      });
      matrixLibraryAction(view, host, project.id);
    } catch (error) {
      if (version === view.matrixVersion) host.innerHTML = note('对比矩阵读取失败。' + error.message);
    }
  }

  function autofillIdea(view) {
    const project = selectedProject(view);
    const status = view.field('idea-draft-status');
    if (!project) {
      status.textContent = '请先选择一个活跃课题。';
      return;
    }
    const gap = rows(view.matrix?.synthesis)[0];
    view.ideaProjectId = project.id;
    draftIdea(view, [
      `课题「${project.title}」的研究目标：${project.objective?.trim() || '待补充研究目标'}`,
      gapDraft(gap || '待补充一条有文献依据的研究空白。', view.matrix?.title || project.title),
    ].join('\n\n'));
    status.textContent = gap ? '已带入课题目标与第一条研究空白，可编辑后提交验证。' : '已带入课题目标，请补充研究空白后提交验证。';
  }

  async function loadProjects(view) {
    const version = ++view.projectsVersion;
    const status = view.field('project-status');
    status.textContent = '正在读取活跃课题…';
    try {
      const data = await request('/api/research-projects');
      if (version !== view.projectsVersion) return;
      if (data.status !== 'ok') throw new Error('课题响应未确认。');
      view.projects = requireRows(data, 'projects').filter(project => project.status === 'active');
      view.projectsLoaded = true;
      if (view.matrixDraft) {
        applyMatrixDraftProject(view);
      } else if (view.projectId == null || (view.projectId && !selectedProject(view))) {
        const active = window.ProjectContext?.getActiveId?.();
        const preferred = view.projectId == null && active && view.projects.some(project => project.id === active) ? active : '';
        view.projectId = (preferred || view.projects[0]?.id) ?? null;
      }
      const select = view.field('project-select');
      select.innerHTML = '<option value="">不绑定课题</option>' +
        view.projects.map(project => `<option value="${esc(project.id)}">${esc(project.title)}</option>`).join('');
      select.value = view.projectId ?? '';
      status.textContent = view.projects.length ? '' : '当前没有活跃课题，可直接使用红队审计或拓文。';
      renderProject(view);
      await loadMatrix(view);
    } catch (error) {
      if (version === view.projectsVersion) status.textContent = '活跃课题读取失败。' + error.message;
    }
  }

  function actions(report, builds = '') {
    return `<div class="iw-actions">${report.markdown ? button('复制 Markdown 报告', 'copy') : ''}
      ${report.validation_id ? button('💬 带本报告与 AI 深度讨论', 'discuss-report') : ''}${builds}</div>
      <div class="iw-note" data-iw-report-status="" role="status"></div>`;
  }

  async function discussReport(view, host, report, control) {
    if (control.disabled) return;
    const status = host.querySelector('[data-iw-report-status]');
    const project = view.projects.find(item => item.id === report.project_id);
    const assumptions = rows(report.hidden_assumptions).slice(0, 3).map(item =>
      [item.assumption, item.red_team_challenge].filter(Boolean).join(' — '));
    const killTest = Object.entries(killFields).filter(([key]) => report.kill_test?.[key])
      .map(([key, label]) => `- ${label}：${report.kill_test[key]}`);
    const steps = rows(report.kill_test?.minimal_steps);
    const prompt = [`请协助复核 Idea「${report.title || report.idea || '未命名'}」的红队报告。`,
      `红队判定：${verdicts.get(report.verdict) || '未提供'}。${report.verdict_summary || ''}`,
      '核心假设', ...(assumptions.length ? assumptions.map(text => '- ' + text) : ['- 待明确']),
      'Kill-Test', ...killTest, ...steps.map((step, index) => `${index + 1}. ${step}`),
      '请优先挑出最脆弱的假设，给出一个成本最低的证伪对照，并指出需要补齐的证据。'].join('\n');
    const start = project && window.ProjectChat?.start;
    control.disabled = true;
    try {
      if (start) await window.ProjectChat.start(project, null, prompt);
      else {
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
      const message = input ? '已带入红队报告，可在科研对话中编辑后发送。' : '科研对话的输入框暂未就绪。';
      status.textContent = message;
      window.Chat?.toast?.(message);
    } catch (error) {
      status.textContent = '未能打开科研对话。' + error.message;
    } finally {
      control.disabled = false;
    }
  }

  function bindCopy(host, markdown) {
    bindButtons(host, 'copy', async () => {
      const status = host.querySelector('[data-iw-report-status]');
      try {
        if (window.PaperMatrix?.copyText) await window.PaperMatrix.copyText(markdown);
        else await navigator.clipboard.writeText(markdown);
        status.textContent = 'Markdown 报告已复制。';
      } catch (error) {
        status.textContent = '复制失败。' + error.message;
      }
    });
  }

  function bindBuild(view, host, path, payload) {
    const attempts = new Map();
    bindButtons(host, 'build', async (index, control) => {
      if (control.disabled) return;
      control.disabled = true;
      const group = control.closest('[data-iw-build-group]') || host;
      const status = group.querySelector('[data-iw-build-status]');
      status.textContent = '正在保存课题、文献架和方向…';
      let result;
      try {
        if (!attempts.has(index)) attempts.set(index, payload(index));
        result = await request(path, attempts.get(index));
        if (!result.project?.id) throw new Error('课题回执无法判读。');
      } catch (error) {
        if (error.status >= 400 && error.status < 500) attempts.delete(index);
        status.textContent = (attempts.has(index) ? '建课题未确认，可按原选择重试。' : '建课题失败。') + error.message;
        control.disabled = false;
        return;
      }
      const skipped = rows(result.skipped_papers).map(paper => `${paper.title} · ${paper.reason}`);
      const direction = result.direction_status === 'active' ? '方向已激活' :
        result.direction_status === 'draft' ? '方向已保存为草稿' : '';
      status.innerHTML = `<p>已建立课题「${esc(result.project.title)}」 · 已挂架 ${rows(result.added_papers).length} 篇${direction ? ' · ' + direction : ''}</p>
        ${[...skipped, ...rows(result.warnings)].map(note).join('')}${window.ProjectWorkbench?.open ? button('打开课题', 'open-built') : ''}`;
      bindButtons(status, 'open-built', async () => {
        try {
          await window.ProjectWorkbench.open(result.project.id);
        } catch (error) {
          status.textContent = '课题已保存，打开失败。' + error.message;
        }
      });
      await loadProjects(view);
    });
  }

  function priorArt(papers) {
    if (!papers.length) return note('本轮没有可列出的候选论文。');
    return `<div class="iw-table-wrap" tabindex="0" role="region" aria-label="先行工作对比表"><table class="iw-table">
      <thead><tr><th scope="col">论文</th><th scope="col">重叠度</th><th scope="col">已有工作</th><th scope="col">与 Idea 的差异</th></tr></thead>
      <tbody>${papers.map(paper => `<tr><td>${paperLink(paper)}</td>
        <td>${esc(overlap.get(paper.overlap_level) || paper.overlap_level)}${paper.overlap_basis ? note(paper.overlap_basis) : ''}</td>
        <td>${esc(paper.what_already_done)}${paper.evidence_quote ? `<blockquote>${esc(paper.evidence_quote)}</blockquote>` : ''}</td>
        <td>${esc(paper.delta_from_idea)}</td></tr>`).join('')}</tbody></table></div>`;
  }

  function buildKillTestPrompt(report) {
    const kt = report.kill_test || {};
    const lines = [
      `执行 Idea「${report.title || report.idea || '未命名'}」的最小证伪实验（Kill-Test）：`,
      ...Object.entries(killFields)
        .filter(([key]) => typeof kt[key] === 'string' && kt[key].trim())
        .map(([key, label]) => `- ${label}：${kt[key].trim()}`),
    ];
    const steps = rows(kt.minimal_steps).filter(Boolean);
    if (steps.length) {
      lines.push('最小步骤：', ...steps.map((step, index) => `${index + 1}. ${step}`));
    }
    return lines.join('\n');
  }

  function renderIdea(view, panel, report) {
    const host = panel.result;
    const assumptions = rows(report.hidden_assumptions);
    const pivots = rows(report.pivot_variants);
    const steps = rows(report.kill_test?.minimal_steps);
    const queries = rows(report.queries);
    host.innerHTML = `<article class="iw-card iw-banner" data-verdict="${esc(report.verdict)}">
        ${verdictPill(report.verdict)}${report.title ? `<h3>${esc(report.title)}</h3>` : ''}
        <p>${esc(report.verdict_summary)}</p>${citations(report.verdict_evidence)}${warnings(report)}
        ${queries.length ? description([['检索短语', queries.join(' / ')]]) : ''}
      </article>
      ${section('第一层 · 最接近的先行工作', priorArt(rows(report.closest_prior_art)))}
      ${section('第二层 · 隐含假设与可行性审计', `
        ${assumptions.length ? `<ul class="iw-findings">${assumptions.map(item => `<li><strong>${esc(item.assumption)}</strong>
          <p>${esc(item.red_team_challenge)}</p>${item.evidence_clue ? note('核查线索 · ' + item.evidence_clue) : ''}
          ${citations(item.evidence)}</li>`).join('')}</ul>` : note('本轮暂无可列出的隐含假设。')}
        <div class="iw-audits">${Object.entries(auditFields).map(([key, title]) => {
          const audit = report.feasibility_audit?.[key];
          return `<div><h4>${title}</h4>${audit ? `<p><strong>${esc(audit.score)}/5</strong> · ${esc(audit.score_type)}</p>
            <p>${esc(audit.reason)}</p>${citations(audit.evidence)}` : note('本轮未提供评分。')}</div>`;
        }).join('')}</div>`)}
      ${section('第三层 · 最小证伪实验（Kill-Test）', description(Object.entries(killFields)
        .map(([key, title]) => [title, report.kill_test?.[key]])) +
        `<h4>最小步骤</h4>${steps.length ? `<ol>${steps.map(step => `<li>${esc(step)}</li>`).join('')}</ol>` : note('本轮未提供实验步骤。')}` +
        `<div class="iw-actions">${button('🖥️ 转代码工作台执行最小验证', 'kill-test-code')}</div>`)}
      ${pivots.length ? section('可试的调整方案', `<ul class="iw-findings">${pivots.map(item => `<li>
        <strong>${esc(item.title)}</strong><p>${esc(item.description)}</p>${item.benefit ? note(item.benefit) : ''}
        ${button('拿此调整方案再验一轮', 'pivot')}</li>`).join('')}</ul>`) : ''}
      ${report.verdict === 'go' ? choice('idea-ingest-missing', '建课题时尝试入库先行 arXiv 论文', true) : ''}
      ${actions(report, report.verdict === 'go' ? button('一键转为课题', 'build', true) : '')}
      <div class="iw-note" data-iw-build-status="" role="status"></div>`;
    bindButtons(host, 'pivot', index => {
      const pivot = pivots[index];
      draftIdea(view, [pivot.title, pivot.description].filter(Boolean).join('\n\n'));
    });
    bindCopy(host, report.markdown);
    bindButtons(host, 'discuss-report', (_, control) => discussReport(view, host, report, control));
    bindButtons(host, 'kill-test-code', (_, control) => {
      const status = host.querySelector('[data-iw-report-status]');
      if (typeof window.CodeWorkbench?.open !== 'function') {
        if (status) status.textContent = '代码工作台暂不可用。';
        return;
      }
      const targetProjectId = report.project_id || view.projectId || '';
      const targetProject = view.projects.find(item => item.id === targetProjectId);
      window.CodeWorkbench.open({
        trigger: control,
        projectId: targetProjectId,
        projectTitle: targetProject?.title || '',
        initialPrompt: buildKillTestPrompt(report),
      });
    });
    if (report.verdict === 'go') {
      bindBuild(view, host, detailPath(panel.path, report.validation_id) + '/build-project',
        () => ({auto_ingest_missing: checked(view, 'idea-ingest-missing')}));
    }
  }

  function renderSeed(view, panel, report) {
    const host = panel.result;
    const related = rows(report.related_papers);
    const gaps = rows(report.research_gaps);
    const directions = rows(report.candidate_directions);
    host.innerHTML = `<article class="iw-card"><h3>${esc(report.title)}</h3><p>${esc(report.landscape_summary)}</p>
      ${citations(report.landscape_evidence)}${warnings(report)}
      ${rows(report.ingestion?.skipped).map(paper =>
        note(`${paper.title || paper.arxiv_id || '入库'} · ${paper.reason}`)).join('')}</article>
      ${section('相关论文', related.length ? `<p class="iw-note">勾选建课题时要加入文献架的论文。</p><ul class="iw-findings">${related.map(paper => {
        const kinds = rows(paper.relations).length ? paper.relations : [paper.relation];
        const tags = kinds.filter(Boolean).map(kind => relations.get(kind) || kind);
        if (paper.relevance_score != null) tags.push(paper.relevance_score + '/100');
        if (paper.in_library) tags.push('本机库');
        return `<li><div class="iw-paper"><input type="checkbox" data-iw-paper="" checked
          aria-label="加入课题文献架 · ${esc(paper.title)}">${paperLink(paper)}</div>
          ${tags.length ? note(tags.join(' · ')) : ''}
          ${rows(paper.relevance_reasons).length ? note(paper.relevance_reasons.join('；')) : ''}</li>`;
      }).join('')}</ul>` : note('本轮未检出相关论文。'))}
      ${section('待核对的研究空白', gaps.length ? `<ul class="iw-findings">${gaps.map(gap => `<li>
        <strong>${esc(gap.gap)}</strong><p>${esc(gap.rationale)}</p>${citations(gap.evidence)}
        ${button('把此空白送去红队验证 →', 'seed-draft')}</li>`).join('')}</ul>` : note('本轮暂无可列出的研究空白。'))}
      ${section('候选研究方向', directions.length ? `
        ${choice('seed-ingest-missing', '建课题时尝试入库所选 arXiv 论文')}
        ${choice('seed-activate', '立即激活方向并接入每日论文推送')}
        <div class="iw-directions">${directions.map(direction => `<article data-iw-build-group=""><h4>${esc(direction.title)}</h4><p>${esc(direction.description)}</p>
          ${description([['为什么现在做', direction.why_now], ['待验证假设', direction.entry_hypothesis],
            ['基线', rows(direction.key_baselines).map(paper => paper.title).join('；')],
            ['数据集', rows(direction.suggested_datasets).join('；')]])}
          ${rows(direction.lanes).length ? `<ul>${direction.lanes.map(lane =>
            `<li>${esc(lane.query_en)} · ${esc(lane.requirement)}</li>`).join('')}</ul>` : ''}
          <div class="iw-actions">${button('一键建课题', 'build', true)}</div>
          <div class="iw-note" data-iw-build-status="" role="status"></div></article>`).join('')}</div>`
        : note('本轮暂无候选方向。'))}
      ${actions(report)}`;
    bindButtons(host, 'seed-draft', index => draftIdea(view, gapDraft(gaps[index].gap, report.title)));
    bindCopy(host, report.markdown);
    const boxes = [...host.querySelectorAll('[data-iw-paper]')];
    bindBuild(view, host, detailPath(panel.path, report.expansion_id) + '/build-project', index => ({
      direction_index: index,
      paper_ids: related.filter((paper, i) => boxes[i].checked).map(paper => paper.evidence_id),
      auto_ingest_missing: checked(view, 'seed-ingest-missing'),
      activate_direction: checked(view, 'seed-activate'),
    }));
  }

  function markHistory(panel) {
    [...panel.history.querySelectorAll('[data-iw-action]')].forEach((control, index) => {
      const selected = panel.items[index][panel.idKey] === panel.reportId;
      control.setAttribute('aria-current', String(selected));
    });
  }

  function showReport(view, panel, report, expectedId) {
    const id = report[panel.idKey];
    if (typeof id !== 'string' || !id || (expectedId && id !== expectedId)) {
      throw new Error('报告回执无法判读。');
    }
    panel.render(view, panel, report);
    panel.reportId = id;
    markHistory(panel);
  }

  async function openReport(view, panel, id) {
    const version = ++panel.reportVersion;
    panel.status.textContent = '正在读取已保存报告…';
    try {
      const report = await request(detailPath(panel.path, id));
      if (version !== panel.reportVersion) return;
      showReport(view, panel, report, id);
      panel.status.textContent = '已打开保存的报告。';
    } catch (error) {
      if (version === panel.reportVersion) panel.status.textContent = '保存的报告读取失败。' + error.message;
    }
  }

  async function loadHistory(view, panel) {
    const version = ++panel.historyVersion;
    panel.historyStatus.textContent = '正在读取历史记录…';
    try {
      const data = await request(panel.path + '?limit=20');
      if (version !== panel.historyVersion) return;
      panel.items = requireRows(data, 'items');
      panel.history.innerHTML = panel.items.map(item => {
        const date = item.created_at ? new Date(item.created_at) : null;
        const displayDate = date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString() : '';
        const count = item[panel.countKey];
        const title = Array.from(item.title || '未命名报告');
        const preview = title.length > 64 ? title.slice(0, 64).join('') + '…' : title.join('');
        return `<button type="button" class="iw-history-item" data-iw-action="history" title="${esc(item.title)}">
          <strong>${esc(preview)}</strong>
          ${panel.idKey === 'validation_id' ? verdictPill(item.verdict) : ''}
          <span class="iw-note">${count == null ? '' : esc(count) + ' 篇' + panel.countLabel}
            ${displayDate ? ' · ' + esc(displayDate) : ''}</span></button>`;
      }).join('');
      markHistory(panel);
      bindButtons(panel.history, 'history', index => openReport(view, panel, panel.items[index][panel.idKey]));
      panel.historyStatus.textContent = panel.items.length ? '' : '还没有保存的记录。';
      if (!panel.reportVersion && panel.items.length) {
        await openReport(view, panel, panel.items[0][panel.idKey]);
      }
    } catch (error) {
      if (version === panel.historyVersion) panel.historyStatus.textContent = '历史记录读取失败。' + error.message;
    }
  }

  function setFormBusy(panel, busy) {
    panel.submit.disabled = busy;
    if (busy) panel.form.setAttribute('aria-busy', 'true');
    else panel.form.removeAttribute('aria-busy');
  }

  function renderJob(view) {
    const job = view.job;
    view.field('idea-progress').hidden = !job;
    if (!job) return;
    const current = stageStep[job.stage] ?? 0;
    jobSteps.forEach((label, index) => {
      const step = view.field('idea-step-' + index);
      step.dataset.state = index < current ? 'done' : index === current ? 'current' : 'pending';
      step.setAttribute('aria-current', index === current ? 'step' : 'false');
      step.textContent = index < current ? '✓ ' + label.slice(2) : label;
    });
    view.field('idea-progress-bar').value = job.progress;
    view.field('idea-progress-label').textContent = `${job.stage_label} ${job.progress}% · 已用时 ${Math.floor(job.elapsed_s)} 秒`;
    view.field('idea-cancel').disabled = view.cancelling;
    view.field('idea-retry').hidden = view.pollFailures < MAX_POLL_FAILURES;
  }

  function canWatchJob(view) {
    return !view.disposed && view.visible && view.activeTab === 'redteam' && view.container.isConnected !== false;
  }

  function pauseJobWatch(view) {
    clearTimeout(view.pollTimer);
    const request = view.jobRequest;
    view.jobRequest = null;
    if (request) {
      clearTimeout(request.timer);
      request.controller.abort();
    }
  }

  function startJobRequest() {
    const controller = new AbortController();
    return {controller, timer: setTimeout(() => controller.abort(), JOB_TIMEOUT_MS)};
  }

  async function requestJob(path, body, {controller, timer} = startJobRequest()) {
    try {
      const result = await request(path, body, controller.signal);
      if (controller.signal.aborted) throw new Error('请求超时，请重试。');
      return result;
    } catch (error) {
      if (controller.signal.aborted) throw new Error('请求超时，请重试。');
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  async function watchJobRequest(view, path, body) {
    const pending = startJobRequest();
    view.jobRequest = pending;
    try {
      const result = await requestJob(path, body, pending);
      return view.jobRequest === pending ? result : null;
    } catch (error) {
      if (view.jobRequest !== pending) return null;
      throw error;
    } finally {
      if (view.jobRequest === pending) view.jobRequest = null;
    }
  }

  function scheduleJobPoll(view) {
    clearTimeout(view.pollTimer);
    if (view.job && canWatchJob(view) && !view.cancelling && view.pollFailures < MAX_POLL_FAILURES) {
      view.pollTimer = setTimeout(() => pollJob(view), POLL_MS);
    }
  }

  function finishWatchingJob(view) {
    pauseJobWatch(view);
    view.job = null;
    view.pollFailures = 0;
    renderJob(view);
    setFormBusy(view.idea, false);
  }

  function completeReport(view, panel, report, expectedId) {
    try {
      showReport(view, panel, report, expectedId);
      panel.status.textContent = '分析完成，报告已保存。';
    } catch (error) {
      panel.status.textContent = '报告未能打开，请从历史记录重试。' + error.message;
    }
    return loadHistory(view, panel);
  }

  function acceptJob(view, job, id = job?.job_id) {
    if (!id || job?.job_id !== id) throw new Error('红队任务回执无法判读。');
    const panel = view.idea;
    if (job.status === 'running') {
      view.job = job;
      view.pollFailures = 0;
      setFormBusy(panel, true);
      panel.status.textContent = '';
      renderJob(view);
      scheduleJobPoll(view);
      return;
    }
    if (!['done', 'cancelled', 'failed'].includes(job.status)) throw new Error('红队任务状态无法判读。');
    finishWatchingJob(view);
    if (job.status === 'done') {
      if (view.jobReportVersion != null && view.jobReportVersion !== panel.reportVersion) {
        return loadHistory(view, panel);
      }
      ++panel.reportVersion;
      return completeReport(view, panel, job.report, job.validation_id);
    }
    panel.status.textContent = job.status === 'cancelled' ? '已取消红队验证。' : '分析失败。' + (job.error || '红队审计执行失败。');
  }

  async function pollJob(view) {
    const id = view.job?.job_id;
    if (!id || !canWatchJob(view) || view.cancelling || view.jobRequest) return;
    try {
      const job = await watchJobRequest(view, detailPath(IDEA_JOBS, id));
      if (job && canWatchJob(view) && !view.cancelling && view.job?.job_id === id) await acceptJob(view, job, id);
    } catch (error) {
      const status = view.idea.status;
      if (error.status === 404) {
        finishWatchingJob(view);
        status.textContent = '红队任务已不可用，可从历史记录查看报告或重新提交。';
        return;
      }
      view.pollFailures += 1;
      status.textContent = '红队进度读取失败。' + error.message +
        (view.pollFailures >= MAX_POLL_FAILURES ? ' 已暂停轮询，可重试读取进度。' : '');
      renderJob(view);
      scheduleJobPoll(view);
    }
  }

  async function cancelJob(view) {
    const id = view.job?.job_id;
    if (!id || view.cancelling) return;
    pauseJobWatch(view);
    view.cancelling = true;
    renderJob(view);
    try {
      const job = await watchJobRequest(view, detailPath(IDEA_JOBS, id) + '/cancel', {});
      if (job && !view.disposed && view.job?.job_id === id) await acceptJob(view, job, id);
    } catch (error) {
      view.idea.status.textContent = '未能确认取消红队验证。' + error.message;
    } finally {
      view.cancelling = false;
      if (!view.disposed) {
        renderJob(view);
        scheduleJobPoll(view);
      }
    }
  }

  async function resumeJob(view) {
    if (!canWatchJob(view) || view.idea.submit.disabled || view.jobRequest) return;
    try {
      const data = await watchJobRequest(view, IDEA_JOBS + '?active_only=true');
      const job = rows(data?.items).find(item => item.status === 'running');
      if (job && canWatchJob(view) && !view.idea.submit.disabled) {
        view.jobReportVersion = null;
        acceptJob(view, job);
      }
    } catch {
      // 旧版服务或暂时离线时，仍可正常进入工作台。
    }
  }

  function unsupportedJobs(error) {
    const detail = typeof error.detail === 'string' ? error.detail.trim() : error.detail;
    return error.status === 405 || (error.status === 404 && (detail == null || detail === '' || detail === 'Not Found'));
  }

  async function createIdeaJob(view, body) {
    try {
      return await requestJob(IDEA_JOBS, body);
    } catch (error) {
      if (unsupportedJobs(error)) return null;
      if (error.status == null && !view.disposed) {
        try {
          const data = await requestJob(IDEA_JOBS + '?active_only=true');
          const job = rows(data.items).find(item => item?.status === 'running' && item.job_id &&
            (item.project_id ?? null) === (body.project_id ?? null));
          if (job) return job;
        } catch {
          // 接管查询失败时保留原创建请求的错误。
        }
      }
      throw error;
    }
  }

  function bindForm(view, panel) {
    panel.form.addEventListener('submit', async event => {
      event.preventDefault();
      if (panel.submit.disabled) return;
      const body = panel.payload(view);
      if (!body) {
        panel.status.textContent = '请填写必填项。';
        return;
      }
      const version = ++panel.reportVersion;
      setFormBusy(panel, true);
      panel.status.textContent = '正在检索并分析，请稍候…';
      try {
        if (panel === view.idea) {
          pauseJobWatch(view);
          const job = await createIdeaJob(view, body);
          if (view.disposed) return;
          if (job) {
            view.jobReportVersion = version;
            await acceptJob(view, job);
            return;
          }
        }
        const report = await request(DISCOVERY + panel.submitPath, body);
        if (view.disposed) return;
        if (version === panel.reportVersion) return completeReport(view, panel, report);
        return loadHistory(view, panel);
      } catch (error) {
        if (version === panel.reportVersion) panel.status.textContent = '分析失败。' + error.message;
      } finally {
        if (panel !== view.idea || !view.job) setFormBusy(panel, false);
      }
    });
  }

  function panel(view, name, options) {
    const get = suffix => view.field(name + '-' + suffix);
    const form = get('form');
    return {
      ...options, form, submit: get('submit') || form.querySelector('button'), status: get('status'), result: get('result'),
      history: get('history'), historyStatus: get('history-status'), historyVersion: 0,
      items: [], reportVersion: 0, reportId: '',
    };
  }

  function ideaPayload(view) {
    const idea = value(view, 'idea-input');
    if (!idea) return null;
    return {
      idea, target_venue: value(view, 'idea-venue'), compute_budget: value(view, 'idea-compute'),
      constraints: value(view, 'idea-constraints'), online_search: checked(view, 'idea-online'),
      use_llm: checked(view, 'idea-llm'),
      ...(view.ideaProjectId === view.projectId && selectedProject(view) ? {project_id: view.projectId} : {}),
    };
  }

  function seedPayload(view) {
    const kind = value(view, 'seed-kind');
    const seed = value(view, 'seed-input');
    if (!seed || !['arxiv_id', 'paper_id', 'title'].includes(kind)) return null;
    const autoIngest = checked(view, 'seed-ingest');
    return {
      [kind]: seed, auto_ingest: autoIngest,
      fetch_fulltext: autoIngest && checked(view, 'seed-fulltext'), use_llm: checked(view, 'seed-llm'),
    };
  }

  function historySidebar(name, label) {
    return `<aside class="iw-card iw-history" aria-labelledby="iw-${name}-history-title">
      <h3 id="iw-${name}-history-title">${label}</h3>
      <p id="iw-${name}-history-status" class="iw-note" role="status"></p>
      <div id="iw-${name}-history" class="iw-history-list"></div>
    </aside>`;
  }

  function mount(container = document.getElementById('ideation-workbench')) {
    if (!container || views.has(container)) return;
    container.innerHTML = `
      <section class="iw-context">
        <div class="iw-context-head"><h2>从已有文献空白出发构思与证伪</h2>
          <label for="iw-project-select">活跃课题 <select id="iw-project-select"><option value="">不绑定课题</option></select></label>
        </div>
        <p id="iw-project-status" class="iw-note" role="status"></p>
        <div id="iw-objective"></div>
        <div id="iw-matrix" role="region" aria-label="论文对比矩阵"></div>
      </section>

      <div class="iw-tabs" role="tablist" aria-label="构思工作台">
        <button type="button" role="tab" id="iw-tab-redteam" aria-controls="iw-panel-redteam" data-iw-tab="redteam">🛡️ Idea 三层红队审计</button>
        <button type="button" role="tab" id="iw-tab-seed" aria-controls="iw-panel-seed" data-iw-tab="seed">🌱 以文拓文 · 找关联与空白</button>
        <button type="button" role="tab" id="iw-tab-designer" aria-controls="iw-panel-designer" data-iw-tab="designer">⚡ 多视角方案推演（Designer）</button>
      </div>

      <section id="iw-panel-redteam" role="tabpanel" aria-labelledby="iw-tab-redteam">
        <div class="iw-split">
          <form id="iw-idea-form" class="iw-card iw-form">
            <div class="iw-draft">
              <div class="iw-draft-label"><label for="iw-idea-input">想法描述</label>
                ${button('✨ 从当前课题与矩阵一键生成 Idea 草案', 'autofill-idea')}
              </div>
              <textarea id="iw-idea-input" rows="6" maxlength="${ideaLimit}" required placeholder="写下研究假设、拟议方法和可验证的预期结果"></textarea>
              <p id="iw-idea-draft-status" class="iw-note" role="status"></p>
            </div>
            <div class="iw-form-pair">
              <label class="iw-field" for="iw-idea-venue">目标会议
                <input id="iw-idea-venue" type="text" maxlength="200" placeholder="如 CVPR 2027 / NeurIPS 2027">
              </label>
              <label class="iw-field" for="iw-idea-compute">算力预算
                <input id="iw-idea-compute" type="text" maxlength="400" placeholder="如单卡 4090 / 8xA100">
              </label>
            </div>
            <label class="iw-field" for="iw-idea-constraints">数据或工程约束
              <textarea id="iw-idea-constraints" rows="2" maxlength="2000"></textarea>
            </label>
            <div class="iw-form-options">
              ${choice('idea-online', '向 OpenAlex 与 arXiv 检索先行工作', true)}
              ${choice('idea-llm', '使用已配置模型深度审计', true)}
            </div>
            <button type="submit" id="iw-idea-submit" class="iw-primary">开始三层红队验证</button>
            <p id="iw-idea-status" class="iw-note" role="status"></p>
          </form>
          ${historySidebar('idea', '历史红队审计记录')}
        </div>
        <section id="iw-idea-progress" class="iw-card iw-stepper" aria-label="红队审计进度" hidden>
          <ol role="list">${jobSteps.map((label, index) => `<li id="iw-idea-step-${index}">${esc(label)}</li>`).join('')}</ol>
          <progress id="iw-idea-progress-bar" max="100" value="5" aria-label="红队审计完成度"></progress>
          <div class="iw-progress-footer">
            <p id="iw-idea-progress-label" class="iw-note" role="status"></p>
            <div class="iw-actions">
              <button type="button" id="iw-idea-retry" hidden>重试读取进度</button>
              <button type="button" id="iw-idea-cancel">取消验证</button>
            </div>
          </div>
        </section>
        <div id="iw-idea-result" class="iw-result"></div>
      </section>

      <section id="iw-panel-seed" role="tabpanel" aria-labelledby="iw-tab-seed" hidden>
        <div class="iw-split">
          <form id="iw-seed-form" class="iw-card iw-form">
            <label class="iw-field" for="iw-seed-kind">种子类型
              <select id="iw-seed-kind"><option value="arxiv_id">arXiv ID</option>
                <option value="paper_id">本机论文 ID</option><option value="title">论文标题</option>
              </select>
            </label>
            <label class="iw-field" for="iw-seed-input">种子论文
              <input id="iw-seed-input" type="text" required maxlength="1000" autocomplete="off">
            </label>
            <div class="iw-form-options">
              ${choice('seed-ingest', '分析时尝试入库种子及最多 6 篇相关 arXiv 论文')}
              <label class="iw-choice"><input id="iw-seed-fulltext" type="checkbox" disabled> 入库时尝试获取正文</label>
              ${choice('seed-llm', '使用已配置模型分析研究方向', true)}
            </div>
            <button type="submit" class="iw-primary">拉取相关论文并分析方向</button>
            <p id="iw-seed-status" class="iw-note" role="status"></p>
          </form>
          ${historySidebar('seed', '历史拓文记录')}
        </div>
        <div id="iw-seed-result" class="iw-result"></div>
      </section>

      <section id="iw-panel-designer" role="tabpanel" aria-labelledby="iw-tab-designer" hidden>
        <article class="iw-card iw-designer">
          <h3>从多个角度推演研究方案</h3>
          <p>Designer 使用当前配置的模型生成结构化候选方案。提问时可指定从架构、实验计划和消融设计等视角推演，请模型说明设计理由、权衡与验证方法。</p>
          <p>生成后可逐项比较候选并提交个人评分，由你选定要继续验证的方案。</p>
          <div id="iw-designer-context"></div>
          ${button('启动多视角方案生成（Designer）', 'designer', true)}
          <p id="iw-designer-status" class="iw-note" role="status"></p>
        </article>
      </section>`;
    const field = id => container.querySelector('#iw-' + id);
    const view = {
      container, field, tabs: [...container.querySelectorAll('[data-iw-tab]')], projects: [],
      projectId: null, projectsVersion: 0, matrixVersion: 0, visible: true, pollFailures: 0,
    };
    view.idea = panel(view, 'idea', {
      idKey: 'validation_id', countKey: 'prior_art_count', countLabel: '先行工作',
      path: DISCOVERY + '/idea-validations', submitPath: '/idea-validate', payload: ideaPayload, render: renderIdea,
    });
    view.seed = panel(view, 'seed', {
      idKey: 'expansion_id', countKey: 'related_count', countLabel: '相关论文',
      path: DISCOVERY + '/seed-expansions', submitPath: '/seed-expand', payload: seedPayload, render: renderSeed,
    });
    views.set(container, view);
    view.tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => showTab(view, tab.dataset.iwTab));
      tab.addEventListener('keydown', event => {
        const last = view.tabs.length - 1;
        const indices = {ArrowLeft: index ? index - 1 : last, ArrowRight: index === last ? 0 : index + 1, Home: 0, End: last};
        if (!Object.hasOwn(indices, event.key)) return;
        event.preventDefault();
        const next = view.tabs[indices[event.key]];
        showTab(view, next.dataset.iwTab);
        next.focus();
      });
    });
    bindForm(view, view.idea);
    bindForm(view, view.seed);
    bindButtons(view.idea.form, 'autofill-idea', () => autofillIdea(view));
    field('idea-cancel').addEventListener('click', () => cancelJob(view));
    field('idea-retry').addEventListener('click', () => {
      view.pollFailures = 0;
      renderJob(view);
      return pollJob(view);
    });
    field('project-select').addEventListener('change', () => {
      if (view.matrixDraft) {
        view.matrixDraft = null;
        field('idea-draft-status').textContent = '';
      }
      view.projectId = field('project-select').value;
      view.ideaProjectId = view.projectId;
      window.ProjectContext?.setActive?.(view.projectId, {phase: 'ideas', silent: true});
      renderProject(view);
      return loadMatrix(view);
    });
    field('seed-ingest').addEventListener('change', () => {
      field('seed-fulltext').disabled = !checked(view, 'seed-ingest');
    });
    bindButtons(field('panel-designer'), 'designer', () => {
      try {
        launchDesigner(selectedProject(view));
      } catch (error) {
        field('designer-status').textContent = error.message;
      }
    });
    view.changeActivity = event => {
      const visible = ['ideas', 'ideation'].includes(event.detail?.name);
      if (visible === view.visible) return;
      view.visible = visible;
      if (!visible) pauseJobWatch(view);
      else if (view.job) scheduleJobPoll(view);
      else void resumeJob(view);
    };
    view.pagehide = () => pauseJobWatch(view);
    window.addEventListener?.('activity-changed', view.changeActivity);
    window.addEventListener?.('pagehide', view.pagehide);
    if (typeof MutationObserver === 'function' && document.documentElement) {
      view.observer = new MutationObserver(() => {
        if (!container.isConnected) unmount(container);
      });
      view.observer.observe(document.documentElement, {childList: true, subtree: true});
    }
    showTab(view, 'redteam');
    renderProject(view);
  }

  function unmount(container = document.getElementById('ideation-workbench')) {
    const view = views.get(container);
    if (!view) return;
    view.disposed = true;
    pauseJobWatch(view);
    view.observer?.disconnect();
    window.removeEventListener?.('activity-changed', view.changeActivity);
    window.removeEventListener?.('pagehide', view.pagehide);
    ++view.projectsVersion;
    ++view.matrixVersion;
    for (const panel of [view.idea, view.seed]) {
      ++panel.historyVersion;
      ++panel.reportVersion;
    }
    views.delete(container);
  }

  function applyMatrixDraftProject(view) {
    const {projectId, hasInsights} = view.matrixDraft;
    const active = view.projects.some(project => project.id === projectId);
    view.projectId = view.ideaProjectId = active ? projectId : '';
    const status = view.field('idea-draft-status');
    if (!active) {
      status.textContent = view.projectsLoaded
        ? '来源课题已归档，当前草案将以非绑定课题模式起草' : '已带入矩阵，正在核对来源课题…';
      return;
    }
    status.textContent = hasInsights
      ? '已带入矩阵洞察并关联课题，可编辑后提交红队验证。' : '已关联矩阵与课题，请补充研究空白后提交验证。';
  }

  function draftFromMatrix(projectId, matrix) {
    const container = document.getElementById('ideation-workbench');
    if (!container || !projectId || !matrix || (matrix.project_id && matrix.project_id !== projectId)) return false;
    mount(container);
    const view = views.get(container);
    const page = document.getElementById('view-ideas');
    if (page?.classList.contains?.('hidden') || !['ideas', 'ideation'].includes(document.body?.dataset.activeView)) {
      window.Chat?.setActivity?.('ideas');
    }
    const insights = rows(matrix.synthesis);
    const context = matrix.title || '论文对比矩阵';
    const gaps = insights.length ? insights.map(point => '- ' + point).join('\n') : '待从原文对照中提炼一条研究空白。';
    draftIdea(view, gapDraft('\n' + gaps, context));
    const previous = view.projectId;
    view.matrixDraft = {projectId, hasInsights: insights.length > 0};
    applyMatrixDraftProject(view);
    view.field('project-select').value = view.projectId;
    if (previous !== view.projectId) {
      renderProject(view);
      void loadMatrix(view);
    }
    if (!view.projectsVersion) void loadProjects(view);
    return true;
  }

  function openSeed(paperId, opts = {}) {
    const id = String(paperId ?? '').trim();
    const container = document.getElementById('ideation-workbench');
    if (!container || !id) return false;
    mount(container);
    const view = views.get(container);
    const page = document.getElementById('view-ideas');
    if (page?.classList?.contains?.('hidden') || !['ideas', 'ideation'].includes(document.body?.dataset.activeView)) {
      if (window.ResearchShell?.open) window.ResearchShell.open('ideas');
      else window.Chat?.setActivity?.('ideas');
    }
    showTab(view, 'seed');
    const kindSelect = view.field('seed-kind');
    const input = view.field('seed-input');
    const explicitKind = typeof opts?.kind === 'string' && ['arxiv_id', 'paper_id', 'title'].includes(opts.kind) ? opts.kind : '';
    kindSelect.value = explicitKind || 'paper_id';
    input.value = id;
    view.field('seed-status').textContent = opts?.title
      ? `已预填种子论文「${opts.title}」（${id}），可直接点击开始以文拓文。`
      : `已预填种子论文 ${id}，可直接点击开始以文拓文。`;
    input.focus?.();
    if (typeof opts?.projectId === 'string' && opts.projectId && view.projects.some(p => p.id === opts.projectId)) {
      view.projectId = opts.projectId;
      view.field('project-select').value = opts.projectId;
      renderProject(view);
    }
    if (!view.projectsVersion) void loadProjects(view);
    return true;
  }

  async function refresh(container = document.getElementById('ideation-workbench')) {
    mount(container);
    const view = views.get(container);
    if (!view) return;
    await Promise.all([loadProjects(view), loadHistory(view, view.idea), loadHistory(view, view.seed)]);
  }

  function selectProject(id) {
    const container = document.getElementById('ideation-workbench');
    const view = container && views.get(container);
    if (!view || !id) return false;
    if (view.projects.some(project => project.id === id)) {
      view.projectId = id;
      view.field('project-select').value = id;
      renderProject(view);
    } else {
      // 课题列表尚未加载：先记下，loadProjects 完成后若存在则保留，否则回退。
      view.projectId = id;
    }
    return true;
  }

  window.addEventListener?.('ra:project-changed', event => {
    const pid = event?.detail?.projectId;
    if (pid) selectProject(pid);
  });

  window.IdeationWorkbench = {mount, unmount, refresh, draftFromMatrix, openSeed, selectProject};
  window.ResearchDiscovery?.syncCompactMode?.();
})();
