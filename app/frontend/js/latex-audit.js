/* 课题工作台中的草稿引用核查入口。 */
(function () {
  'use strict';

  const labels = {
    verified: ['已核实', 'verified'],
    supported: ['原文支持', 'verified'],
    contradicted: ['冲突', 'critical'],
    unsupported: ['原文选段未提及', 'pending'],
    suspicious: ['可疑', 'pending'],
    not_found: ['本机库查无此文', 'critical'],
    missing_bib_entry: ['缺 Bib 条目', 'critical'],
    cannot_verify: ['无法核对', 'absent'],
    not_checked: ['未核查', 'absent'],
  };
  const priority = {
    contradicted: 0, missing_bib_entry: 1, not_found: 2, suspicious: 3,
    unsupported: 4, cannot_verify: 5, not_checked: 6, verified: 7, supported: 8,
  };
  const instances = new WeakMap();

  function node(tag, text = '', className = '') {
    const element = document.createElement(tag);
    element.textContent = text;
    element.className = className;
    return element;
  }

  function badge(state) {
    const [text, style] = labels[state] || labels.not_checked;
    return node('span', text, 'pm-badge pm-' + style);
  }

  function referenceCard(ref) {
    const card = node('article', '', 'p0-report-card');
    const bib = ref.bib || {};
    card.append(badge(ref.bib_status), node('strong', ref.cite_key));
    if (ref.bib) {
      card.append(node('p', [bib.title, bib.author, bib.year].filter(Boolean).join(' · ')));
    }
    if (ref.paper_id) {
      card.append(node('p', '本机论文 · ' + ref.paper_id + ' · ' + ref.paper_title, 'pm-meta'));
    }
    for (const issue of ref.metadata_issues) card.append(node('p', issue));
    return card;
  }

  function citationCard(item) {
    const card = node('article', '', 'p0-report-card');
    const location = [item.line + ' 行', item.section, item.cite_key].filter(Boolean);
    card.append(badge(item.claim_verdict), node('strong', location.join(' · ')));
    if (item.bib_status !== 'verified') card.append(badge(item.bib_status));
    card.append(node('p', item.sentence), node('p', item.reason));
    if (item.quote || item.chunk_excerpt) {
      const evidence = node('details');
      evidence.open = ['contradicted', 'unsupported'].includes(item.claim_verdict);
      const locator = [item.paper_id, item.chunk_section, item.chunk_id == null ? '' : '块 #' + item.chunk_id].filter(Boolean).join(' · ');
      const label = item.quote_verified ? '已核对摘录' : '原文选段 · 待人工回查';
      evidence.append(node('summary', label + ' · ' + locator),
        node('blockquote', item.quote || item.chunk_excerpt));
      card.append(evidence);
    }
    return card;
  }

  function render(report, output, status) {
    const copy = node('button', '复制 Markdown 审计报告');
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      try {
        await window.PaperMatrix.copyText(report.markdown);
        status.textContent = '已复制 Markdown 审计报告。';
      } catch (error) {
        status.textContent = '复制失败 · ' + error.message;
      }
    });
    const summary = report.summary;
    const counts = Object.entries({...summary.bib_status_counts, ...summary.claim_verdict_counts})
      .filter(([, count]) => count > 0)
      .map(([key, count]) => labels[key][0] + ' ' + count).join(' · ');
    const scope = report.verification_scope;
    output.replaceChildren(
      node('h3', report.title),
      node('p', summary.citations + ' 处引用 · ' + summary.cited_keys + ' 个引用键 · ' + summary.bib_entries + ' 条 BibTeX'),
      node('p', counts),
      node('p', '核实范围 · 本机论文库，每处最多 ' + scope.chunks_per_citation + ' 个正文块。', 'pm-meta'),
      ...[scope.library_note, scope.model_note, ...scope.inputs.gaps].filter(Boolean).map(text => node('p', text)),
      copy,
      node('h4', '参考文献元数据'),
      ...[...report.references].sort((a, b) => priority[a.bib_status] - priority[b.bib_status]).map(referenceCard),
      node('p', '未引用 Bib 条目 · ' + (report.uncited_bib_keys.join('、') || '无')),
      node('h4', '正文引用声明'),
      ...[...report.citations].sort((a, b) => priority[a.claim_verdict] - priority[b.claim_verdict]).map(citationCard),
    );
  }

  function fieldset(name, extension) {
    const group = node('fieldset');
    group.append(node('legend', name));
    const pasteLabel = node('label', '粘贴 ' + extension + ' 文本');
    const text = node('textarea');
    text.rows = 5;
    text.spellcheck = false;
    pasteLabel.append(text);
    const pathLabel = node('label', '或填写本地 ' + extension + ' 路径');
    const path = node('input');
    path.type = 'text';
    path.spellcheck = false;
    pathLabel.append(path);
    group.append(pasteLabel, pathLabel);
    return {group, text, path};
  }

  function mount(root, opts = {}) {
    if (!root) return;
    const getSource = typeof opts?.getSource === 'function' ? opts.getSource : null;
    if (root.dataset.auditMounted) {
      const existing = instances.get(root);
      if (existing && getSource) {
        existing.setGetSource(getSource);
        if (opts?.autoFill !== false && !existing.hasInput()) existing.fillFromSource(true);
      }
      return;
    }
    root.dataset.auditMounted = 'true';
    let sourceGetter = getSource;
    const tex = fieldset('LaTeX 草稿', '.tex');
    const bib = fieldset('参考文献', '.bib');
    const form = node('form', '', 'p0-audit-form');
    const model = node('input');
    model.type = 'checkbox';
    model.checked = true;
    const modelLabel = node('label');
    modelLabel.append(model, document.createTextNode(' 使用当前模型核查正文声明'));
    const submit = node('button', '开始核查');
    submit.type = 'submit';
    const status = node('p', '', 'pro-desc');
    status.setAttribute('role', 'status');
    const output = node('div');
    const fillFromSource = (silent = false) => {
      if (!sourceGetter) return false;
      try {
        const source = sourceGetter() || {};
        const texText = typeof source.tex === 'string' ? source.tex : '';
        const bibText = typeof source.bib === 'string' ? source.bib : '';
        if (!texText.trim() && !bibText.trim()) {
          if (!silent) status.textContent = '当前手稿暂无可填入的 LaTeX 正文或 BibTeX。';
          return false;
        }
        tex.text.value = texText;
        tex.path.value = '';
        bib.text.value = bibText;
        bib.path.value = '';
        if (!silent) status.textContent = '已从当前手稿填入 LaTeX 正文与 BibTeX。';
        return true;
      } catch (error) {
        if (!silent) status.textContent = '读取当前手稿失败 · ' + error.message;
        return false;
      }
    };
    const hasInput = () => Boolean(
      tex.text.value.trim() || tex.path.value.trim() || bib.text.value.trim() || bib.path.value.trim(),
    );
    if (sourceGetter) {
      const fillBtn = node('button', '📥 从当前手稿填入');
      fillBtn.type = 'button';
      fillBtn.dataset.auditAction = 'fill-source';
      fillBtn.addEventListener('click', () => fillFromSource(false));
      const sourceBar = node('div', '', 'pro-actions');
      sourceBar.append(fillBtn);
      form.append(sourceBar);
    }
    form.append(tex.group, bib.group,
      node('p', '使用 .tex 路径时，可以从草稿所在目录自动读取 .bib。', 'pm-meta'),
      modelLabel,
      node('p', '开启时，引用句及相关本机选段会发给当前配置的模型。', 'pm-meta'),
      submit, status);
    root.append(form, output);
    instances.set(root, {
      tex, bib, fillFromSource, hasInput,
      setGetSource: fn => { sourceGetter = fn; },
    });
    if (sourceGetter && opts?.autoFill !== false) fillFromSource(true);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const body = {use_llm: model.checked};
      for (const [prefix, entry] of [['tex', tex], ['bib', bib]]) {
        if (entry.text.value.trim()) body[prefix + '_content'] = entry.text.value;
        if (entry.path.value.trim()) body[prefix + '_path'] = entry.path.value.trim();
        if (body[prefix + '_content'] && body[prefix + '_path']) {
          status.textContent = '每种输入请选择粘贴文本或填写路径。';
          return;
        }
      }
      if (!body.tex_content && !body.tex_path) {
        status.textContent = '请粘贴 LaTeX 草稿或填写本地 .tex 路径。';
        return;
      }
      submit.disabled = true;
      status.textContent = '正在核查草稿引用…';
      try {
        const response = await fetch('/api/latex/citation-audit', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(body),
        });
        const result = await response.json();
        if (!response.ok) {
          throw new Error(typeof result.detail === 'string' ? result.detail : '请求失败（' + response.status + '）');
        }
        render(result, output, status);
        status.textContent = '核查报告已保存。';
      } catch (error) {
        status.textContent = '核查失败 · ' + error.message;
      } finally {
        submit.disabled = false;
      }
    });
  }

  window.LatexAudit = {mount};
  mount(document.getElementById('latex-audit-workbench'));
})();
