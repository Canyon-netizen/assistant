/* C-022-3：官方来源核验与模型建议独立显示，官方文本使用 textContent。 */
(function () {
  'use strict';
  const labels = { matched: '标识与题名一致', needs_review: '需人工复核', unknown: '核验未知',
    title_differs: '题名不同', record_only: '仅找到记录，缺少保存题名', not_found: '公开记录未找到' };
  const fieldLabels = { same: '一致', differs: '不同，需复核', partial: '字段被截断，仅列出', not_checked: '缺字段，未比较' };
  function text(tag, value, parent) {
    const node = document.createElement(tag); node.textContent = String(value ?? '');
    parent.appendChild(node); return node;
  }
  async function request(action, body) {
    const response = await fetch('/api/chat/source-verification/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '来源核验请求失败，请重新打开会话');
    }
    return response;
  }
  function recordLink(parent, value) {
    // 只链接返回的受支持官方地址；旧报告中的任意 URL 不成为可执行链接。
    try {
      const url = new URL(value);
      if (url.protocol !== 'https:' || url.username || url.password || url.port
          || !['api.crossref.org', 'api.datacite.org', 'export.arxiv.org', 'proceedings.mlr.press',
            'aclanthology.org', 'openaccess.thecvf.com'].includes(url.hostname)) return;
      const link = text('a', '查看官方记录', parent); link.href = url.href;
      link.target = '_blank'; link.rel = 'noopener noreferrer';
    } catch (_) { /* 旧载荷缺少可用 URL，保留文本证据。 */ }
  }
  function mount(host, target) {
    if (!host || !target?.sessionId || !Number.isInteger(target.index) || target.message?.role !== 'assistant'
        || host.querySelector('.source-verification')) return;
    const message = target.message;
    const body = JSON.parse(JSON.stringify({ session_id: target.sessionId, index: target.index,
      expected: { content: message.content, ts: message.ts, sources: message.sources || [], message_id: message.message_id || null } }));
    const panel = document.createElement('details'); panel.className = 'source-verification';
    text('summary', message.source_verification ? '核验官方来源（已有报告）' : '核验官方来源', panel);
    text('p', '手动查询 DOI、arXiv 或 PMLR/ACL/CVF 官方论文页。仅发送公开标识或网址；不发送问题、回复或原文片段，不调用模型。', panel);
    const button = text('button', '开始核验官方来源', panel); button.type = 'button';
    const download = text('button', '下载来源核验报告', panel); download.type = 'button'; download.hidden = true;
    const state = text('p', '尚未核验。展开只读取已保存报告。', panel); state.setAttribute('aria-live', 'polite');
    const results = document.createElement('div'); panel.appendChild(results); host.appendChild(panel);
    let sequence = 0, report = null, saved = false, loaded = false;
    function show(value, persisted) {
      results.replaceChildren(); report = value; saved = persisted;
      download.hidden = !saved || !report;
      if (!report || !Array.isArray(report.entries) || !report.coverage) {
        state.textContent = '报告无法判读，核验未知'; download.hidden = true; return;
      }
      button.textContent = '重新核验官方来源';
      state.textContent = (saved ? '报告已保存。' : '报告未保存。') + (report.reason || '请查看每条来源的比较范围。');
      text('p', report.scope, results);
      const c = report.coverage;
      text('p', `本次处理 ${c.included} 个被引用编号：一致 ${report.matched}、需复核 ${report.needs_review}、未知 ${report.unknown}。未处理 ${c.omitted_numbers} 个编号、${c.omitted_characters} 个尾部字符；无效角标 ${c.invalid_markers || 0}；另有 ${c.uncited_sources} 条来源未被引用。`, results);
      text('p', `时间：${report.created_at || ''}。每轮最多 ${c.max_sources} 个编号；请求等待和运行预算限制可能留下未知项。`, results);
      for (const entry of report.entries) {
        const item = document.createElement('details'); item.className = 'source-verification-entry'; item.open = entry.status !== 'matched';
        text('summary', `[${entry.n}] ${labels[entry.status] || labels.unknown}`, item);
        const src = entry.saved_source || {};
        text('p', `保存来源：${src.title_en || src.bibliography?.title || src.title || '题名缺失'} · ${src.paper_id || src.url || src.bibliography?.url || '标识缺失'}`, item);
        text('p', entry.reason, item);
        for (const check of entry.checks || []) {
          const record = check.record || {};
          text('p', `${record.provider || check.kind} · ${check.identifier}：${labels[check.status] || labels.unknown}`, item);
          text('p', check.reason, item);
          if (check.record) {
            text('p', `官方题名：${record.title}`, item);
            const year = check.year_comparison || {}, authors = check.authors_comparison || {};
            text('p', `年份：${fieldLabels[year.status] || '未比较'}（保存 ${year.expected ?? '缺失'} / 官方 ${year.reported ?? '缺失'}）`, item);
            text('p', `作者：${fieldLabels[authors.status] || '未比较'}。保存：${(authors.expected || []).join('；') || '缺失'}；官方：${(authors.reported || []).join('；') || '缺失'}`, item);
            recordLink(item, record.record_url);
          }
        }
        results.appendChild(item);
      }
    }
    button.addEventListener('click', async () => {
      const current = ++sequence; button.disabled = true; download.hidden = true; panel.open = true;
      state.textContent = '正在读取官方元数据…';
      try {
        const data = await (await request('run', body)).json();
        if (current !== sequence) return;
        if (data.status === 'ok') show(data.report, true);
        else if (data.status === 'storage_error' && data.report) { show(data.report, false); state.textContent = data.error; }
        else { results.replaceChildren(); report = null; saved = false; state.textContent = data.error || '核验未知'; }
      } catch (error) {
        if (current === sequence) { results.replaceChildren(); report = null; saved = false; state.textContent = error.message; }
      } finally { if (current === sequence) button.disabled = false; }
    });
    download.addEventListener('click', async () => {
      if (!report || !saved) return;
      download.disabled = true;
      try {
        const response = await request('export', { ...body, report_id: report.report_id });
        const url = URL.createObjectURL(await response.blob());
        const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'source-verification.md';
        document.body.appendChild(anchor); anchor.click(); anchor.remove(); URL.revokeObjectURL(url);
      } catch (error) { state.textContent = error.message; }
      finally { download.disabled = false; }
    });
    panel.addEventListener('toggle', () => {
      if (!panel.open || loaded || sequence !== 0) return;
      loaded = true;
      request('status', body).then(response => response.json()).then(data => {
        if (sequence === 0 && data.report) show(data.report, true);
      }).catch(error => { if (sequence === 0) state.textContent = error.message; });
    });
    return panel;
  }
  window.SourceVerification = { mount };
})();
