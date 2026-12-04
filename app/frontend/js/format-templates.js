/* 格式化模板中心：原生弹窗，无外部依赖。 */
(() => {
  'use strict';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const copy = value => JSON.parse(JSON.stringify(value));
  let dialog, trigger, busy = false, generation = 0, activeId = '', templates = [], draft = null, preview = '';
  const el = id => dialog.querySelector('#ra-fmt-' + id);
  const field = name => Array.from(dialog.querySelectorAll('input,textarea')).find(n => n.name === name);
  const names = ['title_template','empty_placeholder','style_instructions','footer_note'];
  function collect() {
    if (!draft) return;
    names.forEach(name => { draft[name] = field(name).value; });
    dialog.querySelectorAll('[data-fmt-section-idx]').forEach(row => {
      const sec = draft.sections[Number(row.dataset.fmtSectionIdx)];
      row.querySelectorAll('[data-sec-field]').forEach(input => { sec[input.dataset.secField] = input.dataset.secField === 'enabled' ? (sec.required || input.checked) : input.value; });
    });
  }
  function body() { return Object.fromEntries([...names.map(n => [n,draft[n]]), ['sections',copy(draft.sections)]]); }
  async function request(path, method = 'GET', data) {
    const response = await fetch('/api/format-templates' + path, {method,credentials:'same-origin',cache:'no-store',...(data === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})});
    const result = await response.json();
    if (!response.ok || result.status !== 'ok') throw new Error(typeof result.detail === 'string' ? result.detail : '模板服务暂时不可用，请检查输入后重试。');
    return result;
  }
  function render() {
    el('tabs').innerHTML = templates.map(t => `<button type="button" data-fmt-tab="${escapeHtml(t.id)}" aria-pressed="${t.id === activeId}">${escapeHtml(t.name)} · ${t.customized ? '已自定义' : '默认'}</button>`).join('');
    el('editor').innerHTML = draft ? `<p>${escapeHtml(draft.description)}</p><div class="ra-fmt-presets">${(draft.presets || []).map(p => `<button type="button" data-fmt-preset="${escapeHtml(p.id)}" aria-pressed="${p.id === draft.preset_id}">${escapeHtml(p.label)}</button>`).join('')}<button type="button" data-fmt-action="reset">↺ 恢复默认</button></div><label>标题模板<input name="title_template" value="${escapeHtml(draft.title_template)}"></label><label>空内容占位符<input name="empty_placeholder" value="${escapeHtml(draft.empty_placeholder)}"></label><div id="ra-fmt-sections">${draft.sections.map((s,i) => `<div data-fmt-section-idx="${i}"><label><input type="checkbox" data-sec-field="enabled"${s.enabled || s.required ? ' checked' : ''}${s.required ? ' disabled' : ''}>启用 ${s.required ? '<span>必选</span>' : ''}</label><label>章节标题<input data-sec-field="title" value="${escapeHtml(s.title)}"></label><label>章节提示<input data-sec-field="hint" value="${escapeHtml(s.hint)}"></label><button type="button" data-fmt-action="move-up"${i === 0 ? ' disabled' : ''}>↑</button><button type="button" data-fmt-action="move-down"${i === draft.sections.length-1 ? ' disabled' : ''}>↓</button>${s.custom && !s.required ? '<button type="button" data-fmt-action="remove-section">删除</button>' : ''}</div>`).join('')}</div><label>自定义章节标题<input name="custom_title"></label><label>可选提示<input name="custom_hint"></label><button type="button" data-fmt-action="add-section">＋ 新增自定义章节</button><label>输出风格 / 补充要求<textarea name="style_instructions">${escapeHtml(draft.style_instructions)}</textarea></label><label>末尾附注<input name="footer_note" value="${escapeHtml(draft.footer_note)}"></label><button type="button" data-fmt-action="preview">👁 实时预览</button><button type="submit">💾 保存模板</button>` : '';
    el('preview').textContent = preview;
  }
  function accept(result) {
    draft = copy(result.template); activeId = draft.id;
    const index = templates.findIndex(t => t.id === activeId);
    if (index >= 0) templates[index] = copy(draft);
    preview = result.preview ?? result.markdown ?? ''; render();
  }
  async function run(operation) {
    if (busy) return;
    busy = true; const current = generation; el('status').textContent = '正在处理…';
    try { await operation(current); }
    catch (error) { if (current === generation) { el('status').textContent = error.message; el('status').dataset.tone = 'error'; } }
    finally { if (current === generation) busy = false; }
  }
  async function change(id) {
    return run(async current => { const result = await request('/' + encodeURIComponent(id)); if (current !== generation) return; accept(result); el('status').textContent = ''; });
  }
  function init() {
    if (dialog) return;
    const style = document.createElement('style'); style.id = 'ra-fmt-tpl-styles';
    style.textContent = `#ra-fmt-tpl-dialog{background:var(--bg);color:var(--fg);border:1px solid var(--border);border-radius:12px;width:min(960px,92vw);max-height:88vh;overflow:auto;padding:24px}#ra-fmt-tpl-dialog label{display:grid;gap:5px;margin:10px 0}#ra-fmt-tpl-dialog input,#ra-fmt-tpl-dialog textarea{background:var(--bg-input);color:var(--fg);border:1px solid var(--border);padding:8px}#ra-fmt-tpl-dialog button{background:var(--bg-elevated);color:var(--fg);border:1px solid var(--border);padding:8px;cursor:pointer}#ra-fmt-tpl-dialog button[aria-pressed=true]{border-color:var(--accent)}#ra-fmt-sections>div{border:1px solid var(--border);padding:10px;margin:8px 0}#ra-fmt-preview{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--bg-elevated);padding:12px;color:var(--fg-dim)}#ra-fmt-status{color:var(--success)}#ra-fmt-status[data-tone=error]{color:var(--error)}#ra-fmt-sections span{color:var(--warning)}`;
    document.head.appendChild(style);
    dialog = document.createElement('dialog'); dialog.id = 'ra-fmt-tpl-dialog'; dialog.setAttribute('aria-labelledby','ra-fmt-heading');
    dialog.innerHTML = '<h2 id="ra-fmt-heading">📄 格式化模板中心</h2><div id="ra-fmt-tabs" class="ra-fmt-tabs"></div><form id="ra-fmt-form"><div id="ra-fmt-editor"></div></form><button type="button" data-fmt-action="close">关闭</button><p id="ra-fmt-status" role="status" aria-live="polite"></p><pre id="ra-fmt-preview"></pre>';
    document.body.appendChild(dialog);
    dialog.addEventListener('close', () => { generation++; busy = false; trigger?.focus(); });
    dialog.addEventListener('click', async event => {
      const target = event.target.closest('button'); if (!target) return;
      const action = target.dataset.fmtAction;
      if (action === 'close') return close();
      if (busy) return;
      if (target.dataset.fmtTab) return change(target.dataset.fmtTab);
      if (!draft) return;
      collect();
      if (action === 'add-section') {
        const title = field('custom_title').value.trim(); if (!title) { el('status').textContent = '请输入章节标题'; return; }
        let n = 1; while (draft.sections.some(s => s.key === 'custom_' + n)) n++;
        draft.sections.push({key:'custom_' + n,title,hint:field('custom_hint').value,enabled:true,required:false,custom:true}); render(); return;
      }
      const row = target.closest('[data-fmt-section-idx]');
      if (row) {
        const i = Number(row.dataset.fmtSectionIdx), j = action === 'move-up' ? i-1 : i+1;
        if (action === 'remove-section' && draft.sections[i].custom && !draft.sections[i].required) draft.sections.splice(i,1);
        else if (['move-up','move-down'].includes(action) && j >= 0 && j < draft.sections.length) [draft.sections[i],draft.sections[j]] = [draft.sections[j],draft.sections[i]];
        render(); return;
      }
      if (action === 'preview' || action === 'reset' || target.dataset.fmtPreset) return run(async current => {
        const suffix = target.dataset.fmtPreset ? 'preset' : action;
        const result = await request('/' + encodeURIComponent(activeId) + '/' + suffix,'POST',suffix === 'preset' ? {preset_id:target.dataset.fmtPreset} : suffix === 'preview' ? body() : undefined);
        if (current !== generation) return;
        if (suffix === 'preview') { preview = result.markdown; el('preview').textContent = preview; } else accept(result);
        el('status').dataset.tone = ''; el('status').textContent = suffix === 'preview' ? '预览已更新' : '模板已更新';
      });
    });
    el('form').addEventListener('submit', event => {
      event.preventDefault(); if (busy || !draft) return; collect();
      return run(async current => { const result = await request('/' + encodeURIComponent(activeId),'PUT',body()); if (current !== generation) return; accept(result); el('status').dataset.tone = ''; el('status').textContent = '模板已保存'; });
    });
  }
  async function open(options = {}) {
    init(); if (dialog.open) return;
    trigger = options.trigger || document.activeElement; generation++; busy = false; templates = []; draft = null; preview = ''; activeId = ''; render(); dialog.showModal();
    return run(async current => {
      const result = await request(''); if (current !== generation) return;
      templates = copy(result.templates); const selected = templates.find(t => t.id === options.templateId) || templates[0];
      if (!selected) throw new Error('暂无可用模板');
      const detail = await request('/' + encodeURIComponent(selected.id)); if (current !== generation) return;
      accept(detail); el('status').dataset.tone = ''; el('status').textContent = '';
    });
  }
  function close() { if (dialog?.open) dialog.close(); }
  window.FormatTemplates = {open,close,getState:() => copy({open:!!dialog?.open,busy,activeId,templates,draft,preview})};
})();
