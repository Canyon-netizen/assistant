/* 输出模板中心：左右分栏原生弹窗，零外部依赖，兼容明暗主题。 */
(() => {
  'use strict';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const copy = value => JSON.parse(JSON.stringify(value));
  const names = ['title_template', 'empty_placeholder', 'style_instructions', 'footer_note'];

  let dialog, trigger, busy = false, generation = 0, activeId = '', templates = [], draft = null, preview = '';
  let previewMode = 'rendered', advancedOpen = false, autoPreviewTimer = null;

  const el = id => dialog.querySelector('#ra-fmt-' + id);
  const field = name => Array.from(dialog.querySelectorAll('input,textarea')).find(n => n.name === name);

  function clearAutoPreview() {
    if (autoPreviewTimer !== null) {
      clearTimeout(autoPreviewTimer);
      autoPreviewTimer = null;
    }
  }

  function inlineBold(escaped) {
    return escaped.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  }

  function renderMarkdownSafe(markdown) {
    const raw = String(markdown ?? '').trim();
    if (!raw) return '<p class="ra-fmt-md-empty">暂无预览内容</p>';
    const lines = raw.split(/\r?\n/);
    const out = [];
    let listOpen = false;
    const closeList = () => { if (listOpen) { out.push('</ul>'); listOpen = false; } };

    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) { closeList(); continue; }
      if (line === '---' || line === '***') { closeList(); out.push('<hr>'); continue; }
      const escLine = escapeHtml(line);
      if (line.startsWith('### ')) { closeList(); out.push(`<h4>${inlineBold(escapeHtml(line.slice(4)))}</h4>`); continue; }
      if (line.startsWith('## ')) { closeList(); out.push(`<h3>${inlineBold(escapeHtml(line.slice(3)))}</h3>`); continue; }
      if (line.startsWith('# ')) { closeList(); out.push(`<h2>${inlineBold(escapeHtml(line.slice(2)))}</h2>`); continue; }
      if (/^\*\*[^*]+\*\*$/.test(line)) { closeList(); out.push(`<h3 class="ra-fmt-md-sec">${escapeHtml(line.slice(2, -2))}</h3>`); continue; }
      if (line.startsWith('> ')) { closeList(); out.push(`<blockquote>${inlineBold(escapeHtml(line.slice(2)))}</blockquote>`); continue; }
      if (/^[-*+]\s+/.test(line)) {
        if (!listOpen) { out.push('<ul>'); listOpen = true; }
        out.push(`<li>${inlineBold(escapeHtml(line.replace(/^[-*+]\s+/, '')))}</li>`);
        continue;
      }
      if (/^\d+\.\s+/.test(line)) {
        if (!listOpen) { out.push('<ul>'); listOpen = true; }
        out.push(`<li>${inlineBold(escLine)}</li>`);
        continue;
      }
      closeList();
      if (/^\*[^*]+\*$/.test(line)) out.push(`<p class="ra-fmt-md-note">${escapeHtml(line.slice(1, -1))}</p>`);
      else out.push(`<p>${inlineBold(escLine)}</p>`);
    }
    closeList();
    return out.join('');
  }

  function collect() {
    if (!draft) return;
    names.forEach(name => {
      const node = field(name);
      if (node) draft[name] = node.value;
    });
    const adv = el('advanced');
    if (adv) advancedOpen = Boolean(adv.open);
    dialog.querySelectorAll('[data-fmt-section-idx]').forEach(row => {
      const sec = draft.sections[Number(row.dataset.fmtSectionIdx)];
      if (!sec) return;
      row.querySelectorAll('[data-sec-field]').forEach(input => {
        sec[input.dataset.secField] = input.dataset.secField === 'enabled' ? (sec.required || input.checked) : input.value;
      });
    });
  }

  function body() {
    return Object.fromEntries([...names.map(n => [n, draft[n]]), ['sections', copy(draft.sections)]]);
  }

  async function request(path, method = 'GET', data) {
    const response = await fetch('/api/format-templates' + path, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      ...(data === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)}),
    });
    const result = await response.json();
    if (!response.ok || result.status !== 'ok') {
      throw new Error(typeof result.detail === 'string' ? result.detail : '模板服务暂时不可用，请检查输入后重试。');
    }
    return result;
  }

  function paintPreview() {
    const renderedNode = el('preview-rendered');
    const sourceNode = el('preview');
    if (renderedNode) {
      renderedNode.innerHTML = renderMarkdownSafe(preview);
      renderedNode.hidden = previewMode !== 'rendered';
    }
    if (sourceNode) {
      sourceNode.textContent = preview;
      sourceNode.hidden = previewMode !== 'source';
    }
    dialog.querySelectorAll('[data-fmt-preview-mode]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.fmtPreviewMode === previewMode));
    });
  }

  function render() {
    el('tabs').innerHTML = templates.map(t => (
      `<button type="button" class="ra-fmt-tab" data-fmt-tab="${escapeHtml(t.id)}" aria-pressed="${t.id === activeId}">`
      + `<span>${escapeHtml(t.name)}</span>`
      + `<span class="ra-fmt-tab-tag${t.customized ? ' is-custom' : ''}">${t.customized ? '已自定义' : '默认'}</span>`
      + `</button>`
    )).join('');

    el('editor').innerHTML = draft ? (
      `<section class="ra-fmt-block">`
      + `<div class="ra-fmt-block-head"><div><h3>场景预设</h3><p class="ra-fmt-desc">${escapeHtml(draft.description)}</p></div>`
      + `<button type="button" class="ra-fmt-btn-subtle" data-fmt-action="reset">↺ 恢复默认</button></div>`
      + `<div class="ra-fmt-presets">${(draft.presets || []).map(p => (
        `<button type="button" class="ra-fmt-preset-card" data-fmt-preset="${escapeHtml(p.id)}" aria-pressed="${p.id === draft.preset_id}">`
        + `<span class="ra-fmt-preset-title">${escapeHtml(p.label)}</span>`
        + `<span class="ra-fmt-preset-desc">${escapeHtml(p.description || '')}</span>`
        + `</button>`
      )).join('')}</div></section>`

      + `<section class="ra-fmt-block">`
      + `<div class="ra-fmt-block-head"><div><h3>内容板块</h3><p class="ra-fmt-desc">勾选启停、改名或调整顺序，必选板块受保护</p></div></div>`
      + `<div id="ra-fmt-sections" class="ra-fmt-sections">${draft.sections.map((s, i) => (
        `<div class="ra-fmt-sec-row${s.enabled || s.required ? '' : ' is-disabled'}" data-fmt-section-idx="${i}">`
        + `<div class="ra-fmt-sec-main">`
        + `<input type="checkbox" class="ra-fmt-sec-check" data-sec-field="enabled" aria-label="启用 ${escapeHtml(s.title)}"${s.enabled || s.required ? ' checked' : ''}${s.required ? ' disabled' : ''}>`
        + `<input type="text" class="ra-fmt-sec-title" data-sec-field="title" aria-label="板块标题" placeholder="输入板块标题" value="${escapeHtml(s.title)}">`
        + `${s.required ? '<span class="ra-fmt-badge is-req">必选</span>' : s.custom ? '<span class="ra-fmt-badge is-custom">自定义</span>' : ''}`
        + `<div class="ra-fmt-sec-actions">`
        + `<button type="button" class="ra-fmt-icon-btn" data-fmt-action="move-up" title="上移" aria-label="上移"${i === 0 ? ' disabled' : ''}>↑</button>`
        + `<button type="button" class="ra-fmt-icon-btn" data-fmt-action="move-down" title="下移" aria-label="下移"${i === draft.sections.length - 1 ? ' disabled' : ''}>↓</button>`
        + `${s.custom && !s.required ? '<button type="button" class="ra-fmt-icon-btn is-danger" data-fmt-action="remove-section" title="删除自定义板块" aria-label="删除">删除</button>' : ''}`
        + `</div></div>`
        + `<input type="text" class="ra-fmt-sec-hint" data-sec-field="hint" aria-label="板块提示" placeholder="可选：补充该板块的内容提示…" value="${escapeHtml(s.hint || '')}">`
        + `</div>`
      )).join('')}</div>`
      + `<div class="ra-fmt-add-row">`
      + `<input type="text" name="custom_title" aria-label="新增自定义板块标题" placeholder="新增自定义板块标题…">`
      + `<input type="text" name="custom_hint" aria-label="可选提示" placeholder="可选内容提示…">`
      + `<button type="button" class="ra-fmt-btn-subtle" data-fmt-action="add-section">＋ 新增板块</button>`
      + `</div></section>`

      + `<section class="ra-fmt-block">`
      + `<div class="ra-fmt-block-head"><div><h3>输出风格与要求</h3><p class="ra-fmt-desc">控制整体语气、详略程度或特殊约束</p></div></div>`
      + `<textarea name="style_instructions" rows="2" placeholder="例如：语言简洁直接，每条不超过 30 字；涉及实验结论需标注基线对比…">${escapeHtml(draft.style_instructions || '')}</textarea>`
      + `</section>`

      + `<details id="ra-fmt-advanced" class="ra-fmt-advanced"${advancedOpen ? ' open' : ''}>`
      + `<summary>高级格式设置（标题模板、空内容占位符、末尾附注）</summary>`
      + `<div class="ra-fmt-advanced-grid">`
      + `<label><span>标题模板 <small>支持 {date} / {title} 等自动占位符</small></span><input type="text" name="title_template" value="${escapeHtml(draft.title_template)}"></label>`
      + `<label><span>空内容占位符</span><input type="text" name="empty_placeholder" value="${escapeHtml(draft.empty_placeholder)}"></label>`
      + `<label class="ra-fmt-span-2"><span>末尾附注</span><input type="text" name="footer_note" placeholder="可选：附加在输出末尾的统一说明" value="${escapeHtml(draft.footer_note || '')}"></label>`
      + `</div></details>`
    ) : '<p class="ra-fmt-loading">正在加载模板配置…</p>';

    paintPreview();
  }

  function accept(result) {
    draft = copy(result.template);
    activeId = draft.id;
    const index = templates.findIndex(t => t.id === activeId);
    if (index >= 0) templates[index] = copy(draft);
    preview = result.preview ?? result.markdown ?? '';
    render();
  }

  async function run(operation) {
    if (busy) return;
    clearAutoPreview();
    busy = true;
    const current = generation;
    el('status').dataset.tone = '';
    el('status').textContent = '正在处理…';
    try {
      await operation(current);
    } catch (error) {
      if (current === generation) {
        el('status').textContent = error.message;
        el('status').dataset.tone = 'error';
      }
    } finally {
      if (current === generation) busy = false;
    }
  }

  function scheduleAutoPreview() {
    if (!draft || busy || typeof setTimeout !== 'function') return;
    clearAutoPreview();
    const current = generation;
    const meta = el('preview-meta');
    if (meta) meta.textContent = '同步预览中…';
    autoPreviewTimer = setTimeout(async () => {
      autoPreviewTimer = null;
      if (busy || !draft || current !== generation || !dialog.open) return;
      try {
        collect();
        const result = await request('/' + encodeURIComponent(activeId) + '/preview', 'POST', body());
        if (current !== generation || !dialog.open) return;
        preview = result.markdown;
        paintPreview();
        if (meta) meta.textContent = '已自动更新';
      } catch (_) {
        if (current === generation && meta) meta.textContent = '可点击刷新预览';
      }
    }, 320);
  }

  async function change(id) {
    advancedOpen = false;
    return run(async current => {
      const result = await request('/' + encodeURIComponent(id));
      if (current !== generation) return;
      accept(result);
      el('status').textContent = '';
      const meta = el('preview-meta');
      if (meta) meta.textContent = '实时同步';
    });
  }

  function init() {
    if (dialog) return;
    const style = document.createElement('style');
    style.id = 'ra-fmt-tpl-styles';
    style.textContent = [
      '#ra-fmt-tpl-dialog{padding:0;margin:auto;background:var(--bg);color:var(--fg);border:1px solid var(--border-strong);border-radius:16px;width:min(1120px,94vw);max-width:94vw;height:min(84vh,780px);max-height:90vh;overflow:hidden;box-shadow:0 24px 64px rgba(0,0,0,.36);font-family:inherit;font-size:13px}',
      '#ra-fmt-tpl-dialog[open]{display:flex;flex-direction:column}',
      '#ra-fmt-tpl-dialog::backdrop{background:rgba(0,0,0,.52);backdrop-filter:blur(4px)}',
      '#ra-fmt-tpl-dialog *{box-sizing:border-box}',
      '.ra-fmt-header{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 22px 14px;border-bottom:1px solid var(--border);background:var(--bg);flex-shrink:0}',
      '.ra-fmt-header h2{margin:0;font-size:16px;font-weight:600;color:var(--fg-strong);line-height:1.3}',
      '.ra-fmt-header p{margin:3px 0 0;font-size:12px;color:var(--fg-dim)}',
      '.ra-fmt-close-x{width:30px;height:30px;border-radius:8px;border:1px solid var(--border);background:transparent;color:var(--fg-dim);font-size:16px;line-height:1;cursor:pointer;display:inline-flex;align-items:center;justify-content:center}',
      '.ra-fmt-close-x:hover{background:var(--bg-hover);color:var(--fg-strong)}',
      '.ra-fmt-tabs{display:flex;align-items:center;gap:8px;padding:10px 22px;border-bottom:1px solid var(--border);background:var(--bg-sidebar);overflow-x:auto;flex-shrink:0}',
      '.ra-fmt-tab{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:999px;border:1px solid var(--border);background:transparent;color:var(--fg-dim);font-size:12.5px;cursor:pointer;white-space:nowrap;transition:background .15s,border-color .15s,color .15s}',
      '.ra-fmt-tab:hover{background:var(--bg-hover);color:var(--fg)}',
      '.ra-fmt-tab[aria-pressed=true]{background:var(--bg-elevated);color:var(--fg-strong);border-color:var(--border-strong);font-weight:600}',
      '.ra-fmt-tab-tag{font-size:11px;padding:1px 6px;border-radius:999px;background:var(--bg-hover);color:var(--fg-dim)}',
      '.ra-fmt-tab-tag.is-custom{background:var(--accent-soft);color:var(--fg-strong)}',
      '.ra-fmt-form{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}',
      '.ra-fmt-workspace{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,1.12fr) minmax(0,0.88fr);overflow:hidden}',
      '.ra-fmt-editor-pane{overflow-y:auto;padding:18px 22px 24px;display:flex;flex-direction:column;gap:18px;border-right:1px solid var(--border);min-height:0}',
      '.ra-fmt-block{display:flex;flex-direction:column;gap:10px}',
      '.ra-fmt-block-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}',
      '.ra-fmt-block-head h3{margin:0;font-size:13.5px;font-weight:600;color:var(--fg-strong)}',
      '.ra-fmt-desc{margin:2px 0 0;font-size:12px;color:var(--fg-dim);line-height:1.45}',
      '.ra-fmt-presets{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px}',
      '.ra-fmt-preset-card{display:flex;flex-direction:column;align-items:flex-start;gap:4px;padding:10px 12px;border-radius:10px;border:1px solid var(--border);background:var(--bg-elevated);color:var(--fg);text-align:left;cursor:pointer;transition:border-color .15s,background .15s}',
      '.ra-fmt-preset-card:hover{border-color:var(--border-strong);background:var(--bg-hover)}',
      '.ra-fmt-preset-card[aria-pressed=true]{border-color:var(--accent);background:var(--accent-soft)}',
      '.ra-fmt-preset-title{font-size:13px;font-weight:600;color:var(--fg-strong)}',
      '.ra-fmt-preset-desc{font-size:11.5px;color:var(--fg-dim);line-height:1.4}',
      '.ra-fmt-sections{display:flex;flex-direction:column;gap:8px}',
      '.ra-fmt-sec-row{border:1px solid var(--border);border-radius:10px;background:var(--bg-elevated);padding:8px 10px;display:flex;flex-direction:column;gap:5px}',
      '.ra-fmt-sec-row.is-disabled{opacity:.58}',
      '.ra-fmt-sec-main{display:flex;align-items:center;gap:8px}',
      '.ra-fmt-sec-check{width:15px;height:15px;margin:0;accent-color:var(--accent);flex-shrink:0;cursor:pointer}',
      '.ra-fmt-sec-title{flex:1;min-width:0;background:transparent;color:var(--fg-strong);border:1px solid transparent;border-radius:6px;padding:4px 7px;font-size:13px;font-weight:500}',
      '.ra-fmt-sec-title:hover,.ra-fmt-sec-title:focus{background:var(--bg-input);border-color:var(--border-strong);outline:none}',
      '.ra-fmt-sec-hint{margin-left:23px;background:transparent;color:var(--fg-dim);border:1px solid transparent;border-radius:6px;padding:3px 7px;font-size:12px}',
      '.ra-fmt-sec-hint:hover,.ra-fmt-sec-hint:focus{background:var(--bg-input);border-color:var(--border);color:var(--fg);outline:none}',
      '.ra-fmt-badge{font-size:11px;padding:1px 6px;border-radius:999px;white-space:nowrap;flex-shrink:0}',
      '.ra-fmt-badge.is-req{color:var(--warning);border:1px solid var(--border);background:var(--bg-sidebar)}',
      '.ra-fmt-badge.is-custom{color:var(--info);border:1px solid var(--border);background:var(--bg-sidebar)}',
      '.ra-fmt-sec-actions{display:inline-flex;align-items:center;gap:4px;flex-shrink:0}',
      '.ra-fmt-icon-btn{padding:3px 7px;border-radius:6px;border:1px solid var(--border);background:transparent;color:var(--fg-dim);font-size:12px;cursor:pointer}',
      '.ra-fmt-icon-btn:hover:not(:disabled){background:var(--bg-hover);color:var(--fg-strong)}',
      '.ra-fmt-icon-btn:disabled{opacity:.35;cursor:not-allowed}',
      '.ra-fmt-icon-btn.is-danger:hover{color:var(--error);border-color:var(--error)}',
      '.ra-fmt-add-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;gap:8px;align-items:center}',
      '#ra-fmt-tpl-dialog input[type=text],#ra-fmt-tpl-dialog textarea{font-family:inherit}',
      '.ra-fmt-add-row input,.ra-fmt-block textarea,.ra-fmt-advanced-grid input{width:100%;background:var(--bg-input);color:var(--fg);border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:12.5px}',
      '.ra-fmt-add-row input:focus,.ra-fmt-block textarea:focus,.ra-fmt-advanced-grid input:focus{border-color:var(--border-strong);outline:none}',
      '.ra-fmt-block textarea{resize:vertical;min-height:60px;line-height:1.5}',
      '.ra-fmt-advanced{border:1px solid var(--border);border-radius:10px;background:var(--bg-sidebar);padding:10px 12px}',
      '.ra-fmt-advanced summary{cursor:pointer;font-size:12.5px;font-weight:500;color:var(--fg-dim);user-select:none}',
      '.ra-fmt-advanced[open] summary{color:var(--fg-strong);margin-bottom:10px}',
      '.ra-fmt-advanced-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}',
      '.ra-fmt-advanced-grid label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--fg-dim)}',
      '.ra-fmt-advanced-grid label small{font-weight:400;color:var(--fg-faint)}',
      '.ra-fmt-span-2{grid-column:1 / -1}',
      '.ra-fmt-preview-pane{background:var(--bg-sidebar);display:flex;flex-direction:column;min-height:0;overflow:hidden}',
      '.ra-fmt-preview-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 18px;border-bottom:1px solid var(--border);flex-shrink:0}',
      '.ra-fmt-preview-title{display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:var(--fg-strong)}',
      '.ra-fmt-preview-meta{font-size:11.5px;font-weight:400;color:var(--fg-dim)}',
      '.ra-fmt-preview-tools{display:inline-flex;align-items:center;gap:6px}',
      '.ra-fmt-seg{display:inline-flex;border:1px solid var(--border);border-radius:8px;overflow:hidden;background:var(--bg-elevated)}',
      '.ra-fmt-seg button{border:0;background:transparent;color:var(--fg-dim);padding:4px 9px;font-size:12px;cursor:pointer}',
      '.ra-fmt-seg button[aria-pressed=true]{background:var(--bg-active);color:var(--fg-strong);font-weight:600}',
      '.ra-fmt-preview-scroll{flex:1;overflow-y:auto;padding:16px 18px}',
      '.ra-fmt-doc-card{background:var(--bg-elevated);border:1px solid var(--border);border-radius:12px;padding:18px 20px;min-height:100%}',
      '.ra-fmt-rendered{color:var(--fg);line-height:1.65;font-size:13px}',
      '.ra-fmt-rendered h2{margin:0 0 12px;font-size:17px;color:var(--fg-strong);padding-bottom:8px;border-bottom:1px solid var(--border)}',
      '.ra-fmt-rendered h3{margin:14px 0 6px;font-size:14px;color:var(--fg-strong)}',
      '.ra-fmt-rendered h3.ra-fmt-md-sec{font-size:13.5px;color:var(--fg-strong);margin:14px 0 6px}',
      '.ra-fmt-rendered h4{margin:10px 0 4px;font-size:13px;color:var(--fg-strong)}',
      '.ra-fmt-rendered p{margin:6px 0}',
      '.ra-fmt-rendered ul{margin:4px 0 8px;padding-left:18px}',
      '.ra-fmt-rendered li{margin:4px 0}',
      '.ra-fmt-rendered blockquote{margin:8px 0;padding:6px 10px;border-left:3px solid var(--border-strong);background:var(--bg-sidebar);color:var(--fg-dim);border-radius:0 6px 6px 0}',
      '.ra-fmt-rendered hr{border:0;border-top:1px solid var(--border);margin:14px 0}',
      '.ra-fmt-md-note,.ra-fmt-md-empty{font-size:12px;color:var(--fg-dim)}',
      '.ra-fmt-raw{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;line-height:1.6;color:var(--fg-dim)}',
      '.ra-fmt-footer{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 22px;border-top:1px solid var(--border);background:var(--bg);flex-shrink:0}',
      '#ra-fmt-status{margin:0;font-size:12.5px;color:var(--success);min-height:18px}',
      '#ra-fmt-status[data-tone=error]{color:var(--error)}',
      '.ra-fmt-footer-actions{display:inline-flex;align-items:center;gap:8px}',
      '.ra-fmt-btn-subtle{padding:6px 11px;border-radius:8px;border:1px solid var(--border);background:var(--bg-elevated);color:var(--fg);font-size:12.5px;cursor:pointer;white-space:nowrap}',
      '.ra-fmt-btn-subtle:hover{background:var(--bg-hover);border-color:var(--border-strong)}',
      '.ra-fmt-btn-primary{padding:7px 16px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:var(--on-accent);font-size:13px;font-weight:600;cursor:pointer}',
      '.ra-fmt-btn-primary:hover{background:var(--accent-hover)}',
      '.ra-fmt-loading{color:var(--fg-dim);margin:12px 0}',
      '@media (max-width:860px){.ra-fmt-workspace{grid-template-columns:1fr;overflow-y:auto}.ra-fmt-editor-pane{border-right:0;border-bottom:1px solid var(--border);overflow:visible}.ra-fmt-preview-pane{overflow:visible}.ra-fmt-add-row,.ra-fmt-advanced-grid{grid-template-columns:1fr}}',
    ].join('\n');
    document.head.appendChild(style);

    dialog = document.createElement('dialog');
    dialog.id = 'ra-fmt-tpl-dialog';
    dialog.setAttribute('aria-labelledby', 'ra-fmt-heading');
    dialog.innerHTML = (
      '<header class="ra-fmt-header">'
      + '<div><h2 id="ra-fmt-heading">📄 输出模板中心</h2>'
      + '<p>按日常项目或科研场景调整简报、周报、汇报与文档结构，右侧实时预览排版</p></div>'
      + '<button type="button" class="ra-fmt-close-x" data-fmt-action="close" aria-label="关闭">×</button>'
      + '</header>'
      + '<div id="ra-fmt-tabs" class="ra-fmt-tabs" role="tablist" aria-label="输出模板列表"></div>'
      + '<form id="ra-fmt-form" class="ra-fmt-form">'
      + '<div class="ra-fmt-workspace">'
      + '<div id="ra-fmt-editor" class="ra-fmt-editor-pane"></div>'
      + '<aside class="ra-fmt-preview-pane" aria-label="实时预览">'
      + '<div class="ra-fmt-preview-bar">'
      + '<div class="ra-fmt-preview-title"><span>实时预览</span><span id="ra-fmt-preview-meta" class="ra-fmt-preview-meta">实时同步</span></div>'
      + '<div class="ra-fmt-preview-tools">'
      + '<div class="ra-fmt-seg" role="group" aria-label="预览模式">'
      + '<button type="button" data-fmt-preview-mode="rendered" aria-pressed="true">排版</button>'
      + '<button type="button" data-fmt-preview-mode="source" aria-pressed="false">Markdown</button>'
      + '</div>'
      + '<button type="button" class="ra-fmt-btn-subtle" data-fmt-action="preview">↻ 刷新</button>'
      + '</div></div>'
      + '<div class="ra-fmt-preview-scroll"><div class="ra-fmt-doc-card">'
      + '<div id="ra-fmt-preview-rendered" class="ra-fmt-rendered"></div>'
      + '<pre id="ra-fmt-preview" class="ra-fmt-raw" hidden></pre>'
      + '</div></div></aside></div>'
      + '<footer class="ra-fmt-footer">'
      + '<p id="ra-fmt-status" role="status" aria-live="polite"></p>'
      + '<div class="ra-fmt-footer-actions">'
      + '<button type="button" class="ra-fmt-btn-subtle" data-fmt-action="close">关闭</button>'
      + '<button type="submit" class="ra-fmt-btn-primary">💾 保存模板</button>'
      + '</div></footer></form>'
    );
    document.body.appendChild(dialog);

    dialog.addEventListener('close', () => {
      clearAutoPreview();
      generation++;
      busy = false;
      trigger?.focus();
    });

    dialog.addEventListener('input', event => {
      if (!draft || busy) return;
      if (event.target?.name === 'custom_title' || event.target?.name === 'custom_hint') return;
      scheduleAutoPreview();
    });

    dialog.addEventListener('change', event => {
      if (!draft || busy) return;
      if (event.target?.dataset?.secField === 'enabled') {
        collect();
        const row = event.target.closest('[data-fmt-section-idx]');
        if (row) row.classList?.toggle?.('is-disabled', !event.target.checked);
        scheduleAutoPreview();
      }
    });

    dialog.addEventListener('click', async event => {
      const target = event.target.closest('button');
      if (!target) return;
      if (target.dataset.fmtPreviewMode) {
        previewMode = target.dataset.fmtPreviewMode;
        paintPreview();
        return;
      }
      const action = target.dataset.fmtAction;
      if (action === 'close') return close();
      if (busy) return;
      if (target.dataset.fmtTab) return change(target.dataset.fmtTab);
      if (!draft) return;
      collect();

      if (action === 'add-section') {
        const title = field('custom_title')?.value?.trim() || '';
        if (!title) {
          el('status').dataset.tone = 'error';
          el('status').textContent = '请输入自定义板块标题';
          return;
        }
        let n = 1;
        while (draft.sections.some(s => s.key === 'custom_' + n)) n++;
        draft.sections.push({
          key: 'custom_' + n,
          title,
          hint: field('custom_hint')?.value || '',
          enabled: true,
          required: false,
          custom: true,
        });
        el('status').dataset.tone = '';
        el('status').textContent = '已添加自定义板块，别忘了保存模板';
        render();
        scheduleAutoPreview();
        return;
      }

      const row = target.closest('[data-fmt-section-idx]');
      if (row) {
        const i = Number(row.dataset.fmtSectionIdx);
        const j = action === 'move-up' ? i - 1 : i + 1;
        if (action === 'remove-section' && draft.sections[i].custom && !draft.sections[i].required) {
          draft.sections.splice(i, 1);
        } else if (['move-up', 'move-down'].includes(action) && j >= 0 && j < draft.sections.length) {
          [draft.sections[i], draft.sections[j]] = [draft.sections[j], draft.sections[i]];
        }
        render();
        scheduleAutoPreview();
        return;
      }

      if (action === 'preview' || action === 'reset' || target.dataset.fmtPreset) {
        return run(async current => {
          const suffix = target.dataset.fmtPreset ? 'preset' : action;
          const payload = target.dataset.fmtPreset
            ? {preset_id: target.dataset.fmtPreset}
            : suffix === 'preview' ? body() : undefined;
          const result = await request('/' + encodeURIComponent(activeId) + '/' + suffix, 'POST', payload);
          if (current !== generation) return;
          if (suffix === 'preview') {
            preview = result.markdown;
            paintPreview();
            const meta = el('preview-meta');
            if (meta) meta.textContent = '已刷新';
          } else {
            accept(result);
            const meta = el('preview-meta');
            if (meta) meta.textContent = '实时同步';
          }
          el('status').dataset.tone = '';
          el('status').textContent = suffix === 'preview' ? '预览已更新' : suffix === 'reset' ? '已恢复默认模板' : '已切换预设并保存';
        });
      }
    });

    el('form').addEventListener('submit', event => {
      event.preventDefault();
      if (busy || !draft) return;
      collect();
      return run(async current => {
        const result = await request('/' + encodeURIComponent(activeId), 'PUT', body());
        if (current !== generation) return;
        accept(result);
        el('status').dataset.tone = '';
        el('status').textContent = '模板已保存';
        const meta = el('preview-meta');
        if (meta) meta.textContent = '已保存';
      });
    });
  }

  async function open(options = {}) {
    init();
    if (dialog.open) return;
    trigger = options.trigger || document.activeElement;
    clearAutoPreview();
    generation++;
    busy = false;
    advancedOpen = false;
    previewMode = 'rendered';
    templates = [];
    draft = null;
    preview = '';
    activeId = '';
    render();
    dialog.showModal();
    return run(async current => {
      const result = await request('');
      if (current !== generation) return;
      templates = copy(result.templates);
      const selected = templates.find(t => t.id === options.templateId) || templates[0];
      if (!selected) throw new Error('暂无可用模板');
      const detail = await request('/' + encodeURIComponent(selected.id));
      if (current !== generation) return;
      accept(detail);
      el('status').dataset.tone = '';
      el('status').textContent = '';
    });
  }

  function close() {
    if (dialog?.open) dialog.close();
  }

  window.FormatTemplates = {
    open,
    close,
    getState: () => copy({open: !!dialog?.open, busy, activeId, previewMode, advancedOpen, templates, draft, preview}),
  };
})();
