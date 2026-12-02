/* 课题工作台的拓文、Idea 红队验证和建课题入口。 */
(function () {
  'use strict';
  const API = '/api/discovery';
  const RELATIONS = {reference: '种子引用', cited_by: '直接引用种子', related: '语义邻近', keyword: '关键词命中'};
  const OVERLAP = {high: '高', medium: '中', low: '低'};
  const VERDICTS = {
    go: ['绿灯 · 可以立项', 'pm-verified'], pivot: ['黄灯 · 先验证或调整', 'pm-pending'],
    stop: ['红灯 · 建议止损', 'pm-critical'],
  };
  const AUDIT = {
    novelty: '新颖性', technical_soundness: '技术可靠性',
    data_and_baselines: '数据与基线', compute_and_engineering: '算力与工程',
  };
  const KILL = {
    goal: '验证目标', dataset_subset: '数据子集', baseline: '对照基线', duration_estimate: '预计用时',
    pass_criterion: '通过条件', kill_criterion: '终止条件',
  };
  const mounted = new WeakSet();
  const compactHosts = new WeakSet();

  function add(parent, tag, text, className) {
    const node = parent.appendChild(document.createElement(tag));
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function titleLink(parent, paper) {
    const url = paper.source_url || paper.url;
    try {
      const parsed = new URL(url);
      if (['https:', 'http:'].includes(parsed.protocol) && !parsed.username && !parsed.password) {
        const link = add(parent, 'a', paper.title);
        link.href = parsed.href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        return;
      }
    } catch {
      return add(parent, 'span', paper.title);
    }
    add(parent, 'span', paper.title);
  }

  function list(parent, values, paint) {
    if (!values?.length) return;
    const items = add(parent, 'ul');
    for (const value of values) paint(add(items, 'li'), value);
  }

  function labeled(parent, label, value) {
    if (!value) return;
    const row = add(parent, 'p');
    add(row, 'strong', label + ' · ');
    add(row, 'span', value);
  }

  function citations(parent, evidence) {
    if (!evidence?.length) return;
    const line = add(parent, 'p', '依据 · ', 'pm-meta');
    evidence.forEach((paper, index) => {
      if (index) add(line, 'span', '；');
      titleLink(line, paper);
    });
  }

  async function request(path, body) {
    const response = await fetch(API + path, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('；') : data.detail;
      throw Object.assign(new Error(detail || `请求失败（HTTP ${response.status}）`), {status: response.status});
    }
    return data;
  }

  function button(parent, text, action, name) {
    const control = add(parent, 'button', text, 'shell-button');
    control.type = 'button';
    if (name) control.dataset.discoveryAction = name;
    control.addEventListener('click', action);
    return control;
  }

  function copy(parent, report, status) {
    button(parent, '复制 Markdown 报告', async () => {
      try {
        if (window.PaperMatrix?.copyText) await window.PaperMatrix.copyText(report.markdown);
        else await navigator.clipboard.writeText(report.markdown);
        status.textContent = 'Markdown 报告已复制。';
      } catch (error) {
        status.textContent = '复制失败。' + error.message;
      }
    }, 'copy');
  }

  function build(parent, path, getBody, label) {
    const line = add(parent, 'div', null, 'pf-controls pm-actions');
    const status = add(parent, 'p', '', 'pf-message');
    status.setAttribute('role', 'status');
    let submitted;
    const control = button(line, label, async () => {
      control.disabled = true;
      status.textContent = '正在保存课题、文献架和方向…';
      try {
        submitted ??= getBody();
        const result = await request(path, submitted);
        const skipped = result.skipped_papers || [];
        const direction = {active: '方向已激活', draft: '方向已保存为草稿', superseded: '方向已被替换',
          cancelled: '方向已取消'}[result.direction_status] || result.direction_status;
        status.textContent = `已建立课题「${result.project.title}」 · ${direction} · 已挂架 ${result.added_papers.length} 篇`;
        list(parent, skipped, (item, paper) => { item.textContent = `${paper.title} · ${paper.reason}`; });
        list(parent, result.warnings, (item, warning) => { item.textContent = warning; });
        if (window.ProjectWorkbench?.open) {
          button(line, '打开课题', async () => {
            try {
              await window.ProjectWorkbench.open(result.project.id);
            } catch (error) {
              status.textContent = error.message;
            }
          });
        }
      } catch (error) {
        if (error.status >= 400 && error.status < 500) submitted = null;
        status.textContent = submitted ? '保存结果未确认，可按原选择重试。' + error.message
          : '建课题失败。' + error.message;
        control.disabled = false;
        return;
      }
      try {
        await window.ProjectWorkbench?.refreshList?.();
      } catch (error) {
        status.textContent += '。课题列表刷新失败：' + error.message;
      }
    }, 'build');
  }

  function checkbox(parent, text, id, checked = false) {
    const label = add(parent, 'label', null, 'pm-choice');
    const input = add(label, 'input');
    input.type = 'checkbox';
    input.id = id;
    input.checked = checked;
    add(label, 'span', text);
    return input;
  }

  function warnings(host, report) {
    const notes = [report.degradation_note, ...(report.source_warnings || [])].filter(Boolean);
    list(host, notes, (row, note) => { row.textContent = note; });
  }

  function renderSeed(host, report, status) {
    add(host, 'h4', report.title);
    add(host, 'p', report.landscape_summary);
    citations(host, report.landscape_evidence);
    warnings(host, report);
    list(host, report.ingestion?.skipped, (row, paper) => {
      row.textContent = `${paper.title || paper.arxiv_id || '入库'} · ${paper.reason}`;
    });

    add(host, 'h4', '相关论文');
    const selected = [];
    if (!report.related_papers.length) add(host, 'p', '本轮未检出相关论文。', 'pm-meta');
    list(host, report.related_papers, (row, paper) => {
      const label = add(row, 'label', null, 'pm-choice');
      const box = add(label, 'input');
      box.type = 'checkbox';
      box.checked = true;
      box.setAttribute('aria-label', `加入课题文献架 · ${paper.title}`);
      selected.push([paper.evidence_id, box]);
      titleLink(row, paper);
      const relations = (paper.relations?.length ? paper.relations : [paper.relation]).map(r => RELATIONS[r] || r);
      add(row, 'span', ` · ${relations.join(' / ')} · ${paper.relevance_score}/100` +
        (paper.in_library ? ' · 本机库' : ''), 'pm-badge');
      add(row, 'span', paper.relevance_reasons.join('；'), 'pm-meta');
    });

    add(host, 'h4', '待核对的研究空白');
    list(host, report.research_gaps, (row, gap) => {
      add(row, 'strong', gap.gap);
      add(row, 'p', gap.rationale);
      citations(row, gap.evidence);
    });
    add(host, 'h4', '候选研究方向');
    const ingest = checkbox(host, '建课题时尝试入库所选的 arXiv 文献', 'discovery-seed-ingest-missing');
    const activate = checkbox(host, '立即激活方向，接入每日论文推送', 'discovery-seed-activate');
    report.candidate_directions.forEach((direction, index) => {
      const card = add(host, 'article', null, 'pc-card pc-compact');
      add(card, 'h4', direction.title);
      add(card, 'p', direction.description);
      labeled(card, '为什么现在做', direction.why_now);
      labeled(card, '待验证假设', direction.entry_hypothesis);
      labeled(card, '基线', direction.key_baselines?.map(item => item.title).join('；'));
      labeled(card, '数据集', direction.suggested_datasets?.join('；'));
      list(card, direction.lanes, (row, lane) => { row.textContent = lane.query_en + ' · ' + lane.requirement; });
      build(card, `/seed-expansions/${encodeURIComponent(report.expansion_id)}/build-project`,
        () => ({
          direction_index: index, paper_ids: selected.filter(([, box]) => box.checked).map(([id]) => id),
          auto_ingest_missing: ingest.checked, activate_direction: activate.checked,
        }), '一键建课题');
    });
    copy(host, report, status);
  }

  function renderIdea(host, report, status) {
    const [verdict, style] = VERDICTS[report.verdict];
    const card = add(host, 'article', null, 'pc-card pc-compact');
    add(card, 'h4', verdict, style);
    add(card, 'p', report.verdict_summary);
    citations(card, report.verdict_evidence);
    warnings(host, report);
    labeled(host, '检索短语', report.queries.join(' / '));

    add(host, 'h4', '第一层 · 最接近的论文');
    if (report.closest_prior_art.length) {
      const table = add(add(host, 'div', null, 'pm-table-scroll'), 'table', null, 'pm-table');
      const columns = add(add(table, 'thead'), 'tr');
      for (const name of ['论文', '重叠度', '已有工作', '与 Idea 的差异']) {
        add(columns, 'th', name).scope = 'col';
      }
      const body = add(table, 'tbody');
      for (const paper of report.closest_prior_art) {
        const row = add(body, 'tr');
        titleLink(add(row, 'td'), paper);
        const overlap = add(row, 'td', OVERLAP[paper.overlap_level]);
        add(overlap, 'span', paper.overlap_basis, 'pm-meta');
        const prior = add(row, 'td', paper.what_already_done);
        if (paper.evidence_quote) add(prior, 'blockquote', paper.evidence_quote);
        add(row, 'td', paper.delta_from_idea);
      }
    } else add(host, 'p', '本轮没有可列出的候选论文。', 'pm-meta');

    add(host, 'h4', '第二层 · 假设与可行性');
    list(host, report.hidden_assumptions, (row, item) => {
      add(row, 'strong', item.assumption);
      add(row, 'p', item.red_team_challenge);
      labeled(row, '核查线索', item.evidence_clue);
      citations(row, item.evidence);
    });
    for (const [key, title] of Object.entries(AUDIT)) {
      const audit = report.feasibility_audit[key];
      labeled(host, title, `${audit.score_type} ${audit.score}/5 · ${audit.reason}`);
    }
    add(host, 'h4', '第三层 · 最小证伪实验（Kill-Test）');
    for (const [key, title] of Object.entries(KILL)) labeled(host, title, report.kill_test[key]);
    const steps = add(host, 'ol');
    for (const step of report.kill_test.minimal_steps) add(steps, 'li', step);

    if (report.pivot_variants.length) {
      add(host, 'h4', '可试的调整方案');
      list(host, report.pivot_variants, (row, item) => {
        add(row, 'strong', item.title);
        add(row, 'p', item.description);
        add(row, 'p', item.benefit);
      });
    }
    if (report.verdict === 'go') {
      const ingest = checkbox(host, '建课题时尝试入库先行 arXiv 论文', 'discovery-idea-ingest', true);
      build(host, `/idea-validations/${encodeURIComponent(report.validation_id)}/build-project`,
        () => ({auto_ingest_missing: ingest.checked}), '一键转为课题');
    }
    copy(host, report, status);
  }

  function bind(host, id, path, payload, paint) {
    const form = host.querySelector('#discovery-' + id + '-form');
    const result = host.querySelector('#discovery-' + id + '-result');
    const status = host.querySelector('#discovery-' + id + '-status');
    const submit = form.querySelector('button');
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const body = payload(form);
      if (!Object.values(body).some(value => typeof value === 'string' && value.trim()) ||
          (id === 'idea' && !body.idea)) {
        status.textContent = '请先填写必填项。';
        return;
      }
      submit.disabled = true;
      status.textContent = '正在检索并分析…';
      result.textContent = '';
      try {
        const report = await request(path, body);
        paint(result, report, status);
        status.textContent = '分析完成，报告已保存。';
      } catch (error) {
        status.textContent = '分析失败。' + error.message;
      } finally {
        submit.disabled = false;
      }
    });
  }

  function applyCompactMode(host) {
    if (!host || !window.IdeationWorkbench || compactHosts.has(host)) return false;
    compactHosts.add(host);
    const existing = [...host.children];
    const banner = document.createElement('div');
    banner.className = 'pm-discovery-banner pm-ai-bridge';
    banner.dataset.discoveryBanner = 'true';
    add(banner, 'span', '💡 以文拓文与 Idea 红队验证已升级至独立构思工作台');
    button(banner, '前往构思 →', () => {
      if (window.ResearchShell?.open) window.ResearchShell.open('ideas');
      else if (window.Chat?.setActivity) window.Chat.setActivity('ideas');
      else window.IdeationWorkbench?.refresh?.();
    }, 'open-ideation');
    const legacy = document.createElement('details');
    legacy.className = 'pm-discovery-legacy';
    legacy.dataset.discoveryLegacy = 'true';
    legacy.open = false;
    add(legacy, 'summary', '展开旧版快捷入口（兼容模式）');
    for (const child of existing) legacy.appendChild(child);
    host.appendChild(banner);
    host.appendChild(legacy);
    return true;
  }

  function syncCompactMode(host = document.getElementById('research-discovery-workbench')) {
    if (!host || !mounted.has(host)) return false;
    return applyCompactMode(host);
  }

  function mount(host) {
    if (!host) return;
    if (mounted.has(host)) {
      applyCompactMode(host);
      return;
    }
    mounted.add(host);
    host.innerHTML = `
      <details class="pm-host pm-discovery"><summary>以文拓文 → 建课题</summary>
        <form id="discovery-seed-form" class="pm-discovery-form">
          <label for="discovery-seed-kind">种子类型</label>
          <select id="discovery-seed-kind"><option value="arxiv_id">arXiv ID</option>
            <option value="paper_id">本机论文 ID</option><option value="title">论文标题</option></select>
          <label for="discovery-seed-input">种子论文</label>
          <input id="discovery-seed-input" type="text" required maxlength="1000" autocomplete="off">
          <label class="pm-choice"><input id="discovery-seed-ingest" type="checkbox">分析时尝试入库种子及最多 6 篇相关 arXiv 论文</label>
          <label class="pm-choice"><input id="discovery-seed-fulltext" type="checkbox">入库时尝试获取正文</label>
          <label class="pm-choice"><input id="discovery-seed-llm" type="checkbox" checked>使用已配置的模型</label>
          <button class="shell-button" type="submit">拉取相关论文并分析方向</button>
        </form>
        <p id="discovery-seed-status" class="pf-message" role="status"></p>
        <div id="discovery-seed-result" class="pm-result"></div>
      </details>
      <details class="pm-host pm-discovery"><summary>Idea 可行性红队验证</summary>
        <form id="discovery-idea-form" class="pm-discovery-form">
          <label for="discovery-idea-input">想法描述</label>
          <textarea id="discovery-idea-input" rows="5" maxlength="8000" required></textarea>
          <label for="discovery-idea-venue">目标会议（可选）</label>
          <input id="discovery-idea-venue" type="text" maxlength="200">
          <label for="discovery-idea-compute">算力预算（可选）</label>
          <input id="discovery-idea-compute" type="text" maxlength="400" placeholder="例如单卡 4090">
          <label for="discovery-idea-constraints">数据或工程约束（可选）</label>
          <input id="discovery-idea-constraints" type="text" maxlength="2000">
          <label class="pm-choice"><input id="discovery-idea-online" type="checkbox" checked>向 OpenAlex 和 arXiv 发送英文检索词</label>
          <label class="pm-choice"><input id="discovery-idea-llm" type="checkbox" checked>将想法和证据交给已配置的模型</label>
          <button class="shell-button" type="submit">开始三层验证</button>
        </form>
        <p id="discovery-idea-status" class="pf-message" role="status"></p>
        <div id="discovery-idea-result" class="pm-result"></div>
      </details>`;
    const field = id => host.querySelector('#discovery-' + id);
    bind(host, 'seed', '/seed-expand', () => ({
      [field('seed-kind').value]: field('seed-input').value.trim(),
      auto_ingest: field('seed-ingest').checked,
      fetch_fulltext: field('seed-ingest').checked && field('seed-fulltext').checked,
      use_llm: field('seed-llm').checked,
    }), renderSeed);
    bind(host, 'idea', '/idea-validate', () => ({
      idea: field('idea-input').value.trim(), target_venue: field('idea-venue').value.trim(),
      compute_budget: field('idea-compute').value.trim(), constraints: field('idea-constraints').value.trim(),
      online_search: field('idea-online').checked, use_llm: field('idea-llm').checked,
    }), renderIdea);
    if (window.IdeationWorkbench) applyCompactMode(host);
  }

  window.ResearchDiscovery = {mount, syncCompactMode};
  mount(document.getElementById('research-discovery-workbench'));
  if (typeof document.addEventListener === 'function') {
    document.addEventListener('DOMContentLoaded', () => syncCompactMode());
  }
})();
