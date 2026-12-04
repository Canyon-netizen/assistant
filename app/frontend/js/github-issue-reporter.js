/* 本机 GitHub Issue 弹窗，可由桌面任意入口调用。 */
(() => {
  'use strict';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const safeUrl = value => {
    try { const u = new URL(value); return u.protocol === 'https:' && u.hostname === 'github.com' && !u.username && !u.password && !u.port ? u.href : ''; } catch (_) { return ''; }
  };
  let dialog, trigger, extraContext = '', busy = false, generation = 0;
  let state = {mode: '', repo: '', recent_issues: []};
  const link = (url, label) => safeUrl(url) ? `<a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>` : '';
  const el = id => dialog.querySelector(`#ra-gh-${id}`);
  async function request(path, options = {}) {
    const response = await fetch('/api/github-issues' + path, {credentials: 'same-origin', cache: 'no-store', ...options});
    if (!response.ok) throw new Error('本机 Issue 服务暂时不可用，请检查输入后重试。');
    return response.json();
  }
  async function refresh() {
    const current = generation;
    const result = await request('/status');
    if (current !== generation) return;
    state = result;
    el('mode').textContent = `${result.repo} · ${{token:'GitHub Token',gh_cli:'直连 gh CLI',web_fallback:'浏览器预填链接模式'}[result.mode] || '未知模式'}`;
    el('preview').textContent = result.diagnostics_preview || '';
    el('history').innerHTML = (result.recent_issues || []).map(r => `<li>${escapeHtml(r.title)} · ${escapeHtml(r.status)} ${link(r.issue_url || r.fallback_url, r.issue_url ? '查看 Issue' : '打开草稿')}</li>`).join('') || '<li>暂无记录</li>';
  }
  function init() {
    if (dialog) return;
    if (!document.getElementById('ra-gh-issue-styles')) {
      const style = document.createElement('style'); style.id = 'ra-gh-issue-styles';
      style.textContent = `#ra-gh-issue-dialog{background:var(--bg);color:var(--fg);border:1px solid var(--border);border-radius:12px;width:min(640px,90vw);max-height:85vh;padding:24px;overflow:auto}#ra-gh-issue-dialog form{display:grid;gap:12px}#ra-gh-issue-dialog label{display:grid;gap:5px}#ra-gh-issue-dialog input,#ra-gh-issue-dialog textarea,#ra-gh-issue-dialog select{background:var(--bg-input);color:var(--fg);border:1px solid var(--border);padding:8px}#ra-gh-issue-dialog button{background:var(--bg-elevated);color:var(--fg);border:1px solid var(--border);padding:8px;cursor:pointer}#ra-gh-issue-dialog a{color:var(--accent)}#ra-gh-mode,#ra-gh-preview{color:var(--fg-dim)}#ra-gh-preview{white-space:pre-wrap;overflow-wrap:anywhere}#ra-gh-result{background:var(--bg-elevated);padding:10px;overflow-wrap:anywhere}#ra-gh-result[data-tone=created]{border:1px solid var(--success)}#ra-gh-result[data-tone=fallback]{border:1px solid var(--warning)}#ra-gh-result[data-tone=error]{color:var(--error)}`;
      document.head.appendChild(style);
    }
    dialog = document.createElement('dialog'); dialog.id = 'ra-gh-issue-dialog'; dialog.setAttribute('aria-labelledby', 'ra-gh-heading');
    dialog.innerHTML = `<h2 id="ra-gh-heading">向开发者反馈问题</h2><p id="ra-gh-mode"></p><form id="ra-gh-form"><label>问题类型<select name="category"><option value="bug">缺陷报告</option><option value="feature">功能建议</option><option value="ux">体验改进</option><option value="question">使用咨询</option></select></label><label>标题<input name="title" required minlength="2" maxlength="160"></label><label>问题描述<textarea name="description" required minlength="4" maxlength="8000"></textarea></label><label>复现步骤<textarea name="steps_to_reproduce"></textarea></label><label>期望行为<textarea name="expected_behavior"></textarea></label><label><span><input type="checkbox" name="include_diagnostics" checked>附带脱敏后的运行环境诊断信息</span></label><details><summary>诊断预览</summary><pre id="ra-gh-preview"></pre></details><div><button type="submit" id="ra-gh-submit">提交反馈</button> <button type="button" id="ra-gh-close">关闭</button></div></form><div id="ra-gh-result" role="status" aria-live="polite"></div><h3>最近提交 / 草稿记录</h3><ul id="ra-gh-history"></ul>`;
    document.body.appendChild(dialog);
    el('close').onclick = close;
    dialog.addEventListener('close', () => { generation++; trigger?.focus(); });
    dialog.addEventListener('cancel', () => { /* 原生 Escape 关闭后统一恢复焦点。 */ });
    el('form').addEventListener('submit', async event => {
      event.preventDefault(); if (busy) return;
      busy = true; const button = el('submit'); if (button) button.disabled = true;
      try {
        const data = Object.fromEntries(new FormData(el('form')));
        data.include_diagnostics = el('form').elements.include_diagnostics.checked;
        data.extra_context = extraContext;
        const result = await request('', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
        const url = safeUrl(result.status === 'created' ? result.issue_url : result.fallback_url);
        el('result').dataset.tone = result.status;
        el('result').innerHTML = `<p>${escapeHtml(result.detail)}</p>${link(url, result.status === 'created' ? '查看已创建的 GitHub Issue' : '在浏览器打开预填 Issue 页面')}${url ? ' <button type="button" id="ra-gh-copy">复制链接</button>' : ''}`;
        if (url) el('copy').onclick = async () => { try { await navigator.clipboard.writeText(url); el('copy').textContent = '已复制'; } catch (_) { el('copy').textContent = '复制失败，请使用链接'; } };
        if (result.status === 'created') { el('form').reset(); extraContext = ''; }
        try { await refresh(); } catch (_) { el('history').textContent = '记录刷新失败，请重新打开查看。'; }
      } catch (error) { el('result').dataset.tone = 'error'; el('result').textContent = error.message; }
      finally { busy = false; if (button) button.disabled = false; }
    });
  }
  async function open(options = {}) {
    init(); if (busy) return;
    trigger = options.trigger || document.activeElement; extraContext = options.extra_context || '';
    generation++;
    const form = el('form'); form.reset();
    for (const name of ['category','title','description']) if (options[name] !== undefined) form.elements[name].value = options[name];
    el('result').textContent = ''; el('mode').textContent = '正在读取提交模式…';
    if (!dialog.open) dialog.showModal();
    try { await refresh(); } catch (error) { el('mode').textContent = error.message; }
  }
  function close() { if (dialog?.open) dialog.close(); }
  window.GitHubIssueReporter = {open, close, getState: () => JSON.parse(JSON.stringify({...state, busy, open: !!dialog?.open}))};
})();
