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
      style.textContent = [
        '#ra-gh-issue-dialog{position:fixed;inset:0;margin:auto;box-sizing:border-box;background:var(--bg-elevated,var(--bg));color:var(--fg);border:1px solid var(--border-strong,var(--border));border-radius:14px;width:min(620px,calc(100vw - 32px));max-width:calc(100vw - 32px);max-height:min(86vh,780px);padding:22px 24px;overflow:auto;font-family:inherit;font-size:13px;line-height:1.5;box-shadow:0 24px 64px rgba(0,0,0,.28)}',
        '#ra-gh-issue-dialog::backdrop{background:rgba(15,23,42,.36);backdrop-filter:blur(6px)}',
        '#ra-gh-issue-dialog *{box-sizing:border-box}',
        '#ra-gh-issue-dialog .ra-gh-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:14px;padding-bottom:12px;border-bottom:1px solid var(--border)}',
        '#ra-gh-issue-dialog h2{margin:0;font-size:17px;font-weight:650;color:var(--fg-strong,var(--fg));line-height:1.35}',
        '#ra-gh-mode{margin:4px 0 0;font-size:12px;color:var(--fg-dim)}',
        '#ra-gh-issue-dialog #ra-gh-close-x{width:30px;height:30px;padding:0;border-radius:8px;border:1px solid transparent;background:transparent;color:var(--fg-dim);font-size:18px;line-height:1;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex-shrink:0}',
        '#ra-gh-issue-dialog #ra-gh-close-x:hover{background:var(--bg-hover,var(--bg-input));color:var(--fg-strong,var(--fg));border-color:transparent}',
        '#ra-gh-issue-dialog form{display:grid;gap:12px}',
        '#ra-gh-issue-dialog label{display:grid;gap:6px;font-size:12.5px;font-weight:500;color:var(--fg-strong,var(--fg))}',
        '#ra-gh-issue-dialog label.ra-gh-check{display:flex;align-items:center;gap:8px;font-weight:400;color:var(--fg);cursor:pointer;padding:2px 0}',
        '#ra-gh-issue-dialog label.ra-gh-check input[type=checkbox]{width:15px;height:15px;margin:0;accent-color:var(--accent);cursor:pointer;flex-shrink:0}',
        '#ra-gh-issue-dialog input:not([type=checkbox]),#ra-gh-issue-dialog textarea,#ra-gh-issue-dialog select{width:100%;background:var(--bg-input);color:var(--fg-strong,var(--fg));border:1px solid var(--border);border-radius:8px;padding:8px 11px;font:inherit;font-size:13px;transition:border-color .15s,box-shadow .15s}',
        '#ra-gh-issue-dialog textarea{min-height:72px;resize:vertical;line-height:1.55}',
        '#ra-gh-issue-dialog :is(input,textarea,select,button,summary):focus-visible{outline:2px solid var(--focus-ring,var(--accent));outline-offset:1px;border-color:var(--accent)}',
        '#ra-gh-issue-dialog details{border:1px solid var(--border);border-radius:8px;padding:8px 11px;background:var(--bg-input)}',
        '#ra-gh-issue-dialog summary{cursor:pointer;font-size:12.5px;color:var(--fg-dim);user-select:none}',
        '#ra-gh-preview{margin:8px 0 0;padding-top:8px;border-top:1px solid var(--border);font-size:12px;color:var(--fg-dim);white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}',
        '#ra-gh-issue-dialog .ra-gh-actions{display:flex;justify-content:flex-end;align-items:center;gap:8px;margin-top:4px}',
        '#ra-gh-issue-dialog button{background:var(--bg-input);color:var(--fg);border:1px solid var(--border);border-radius:8px;padding:7px 14px;font:inherit;font-size:13px;font-weight:500;cursor:pointer;transition:background .15s,border-color .15s,opacity .15s}',
        '#ra-gh-issue-dialog button:hover:not(:disabled){background:var(--bg-hover,var(--bg-elevated));border-color:var(--border-strong,var(--border))}',
        '#ra-gh-issue-dialog button:disabled{opacity:.55;cursor:not-allowed}',
        '#ra-gh-issue-dialog #ra-gh-submit{background:var(--accent);color:var(--btn-primary-fg,#fff);border-color:transparent;font-weight:600}',
        '#ra-gh-issue-dialog #ra-gh-submit:hover:not(:disabled){background:var(--accent);opacity:.9;border-color:transparent}',
        '#ra-gh-issue-dialog a{color:var(--accent);text-decoration:none}',
        '#ra-gh-issue-dialog a:hover{text-decoration:underline}',
        '#ra-gh-result:empty{display:none}',
        '#ra-gh-result{margin-top:12px;background:var(--bg-input);border:1px solid var(--border);border-radius:8px;padding:10px 12px;font-size:12.5px;overflow-wrap:anywhere}',
        '#ra-gh-result p{margin:0 0 6px}',
        '#ra-gh-result[data-tone=created]{border-color:var(--success)}',
        '#ra-gh-result[data-tone=fallback]{border-color:var(--warning)}',
        '#ra-gh-result[data-tone=error]{border-color:var(--error);color:var(--error)}',
        '#ra-gh-issue-dialog .ra-gh-history-box{margin-top:16px;padding-top:14px;border-top:1px solid var(--border)}',
        '#ra-gh-issue-dialog h3{margin:0 0 8px;font-size:13px;font-weight:600;color:var(--fg-strong,var(--fg))}',
        '#ra-gh-history{margin:0;padding:0;list-style:none;display:grid;gap:6px;font-size:12.5px;color:var(--fg-dim)}',
        '#ra-gh-history li{padding:6px 10px;border-radius:6px;background:var(--bg-input);border:1px solid var(--border)}',
      ].join('');
      document.head.appendChild(style);
    }
    dialog = document.createElement('dialog'); dialog.id = 'ra-gh-issue-dialog'; dialog.setAttribute('aria-labelledby', 'ra-gh-heading');
    dialog.innerHTML = `<div class="ra-gh-head"><div><h2 id="ra-gh-heading">向开发者反馈问题</h2><p id="ra-gh-mode"></p></div><button type="button" id="ra-gh-close-x" aria-label="关闭" title="关闭">×</button></div><form id="ra-gh-form"><label>问题类型<select name="category"><option value="bug">缺陷报告</option><option value="feature">功能建议</option><option value="ux">体验改进</option><option value="question">使用咨询</option></select></label><label>标题<input name="title" required minlength="2" maxlength="160" placeholder="一句话概括问题或建议"></label><label>问题描述<textarea name="description" required minlength="4" maxlength="8000" placeholder="描述具体现象、报错信息或改进想法"></textarea></label><label>复现步骤<textarea name="steps_to_reproduce" placeholder="可选：1. 点击… 2. 出现…"></textarea></label><label>期望行为<textarea name="expected_behavior" placeholder="可选：期望看到的结果"></textarea></label><label class="ra-gh-check"><input type="checkbox" name="include_diagnostics" checked><span>附带脱敏后的运行环境诊断信息</span></label><details><summary>诊断预览</summary><pre id="ra-gh-preview"></pre></details><div class="ra-gh-actions"><button type="button" id="ra-gh-close">关闭</button><button type="submit" id="ra-gh-submit">提交反馈</button></div></form><div id="ra-gh-result" role="status" aria-live="polite"></div><div class="ra-gh-history-box"><h3>最近提交 / 草稿记录</h3><ul id="ra-gh-history"></ul></div>`;
    document.body.appendChild(dialog);
    el('close').onclick = close;
    const closeX = el('close-x');
    if (closeX) closeX.onclick = close;
    dialog.addEventListener('click', event => { if (event.target === dialog && !busy) close(); });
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
