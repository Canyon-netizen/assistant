/* 添加论文只负责交互；入库、笔记和归类的结果以服务端为准。 */
(function () {
  'use strict';
  const esc = x => String(x ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const path = x => String(x).split('/').map(encodeURIComponent).join('/');
  const list = x => Array.isArray(x) ? x : [];
  const labels = {none:'等待中', running:'进行中', ok:'已完成', failed:'失败', skipped:'已跳过'};
  let active = null;

  function requestId() {
    try {
      const id = window.crypto.randomUUID().replace(/-/g, '');
      if (/^[a-f0-9]{32}$/i.test(id)) return id;
    } catch (_) { /* 旧 WebView 没有 randomUUID，仍需合法的幂等键。 */ }
    const bytes = new Uint8Array(16);
    try { window.crypto.getRandomValues(bytes); }
    catch (_) { for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256); }
    return Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
  }
  function button(action, label, extra = '') {
    return '<button type="button" data-pa-action="' + action + '" ' + extra + '>' + esc(label) + '</button>';
  }
  function link(url) {
    return /^https?:\/\/[^\s]+$/i.test(String(url || ''))
      ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">打开链接 ↗</a>' : '';
  }
  function version(value) {
    return value == null || value === '' ? '' : 'v' + String(value).replace(/^v/i, '');
  }
  function stop(s) {
    clearTimeout(s.timer); s.timer = null; ++s.cycle;
  }
  function close() {
    const s = active;
    if (!s) return;
    active = null; stop(s); s.controller.abort();
    document.removeEventListener('keydown', s.keydown);
    s.overlay.remove();
    if (s.returnFocus?.isConnected !== false) s.returnFocus?.focus();
  }
  async function request(s, url, body) {
    const response = await fetch('/api/paper-add/' + url, {
      signal:s.controller.signal,
      ...(body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.status === 'error') {
      const detail = data.detail ?? data.error;
      throw Error(typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : 'HTTP ' + response.status);
    }
    return data;
  }
  const live = s => active === s;
  function message(s, text) {
    s.content.querySelector('[data-pa-message]').textContent = text;
  }
  function busy(s, on) {
    s.busy = on;
    for (const n of s.content.querySelectorAll('button, input')) n.disabled = on || (n.dataset.paAction === 'confirm' && !s.selected.size);
    s.content.setAttribute('aria-busy', String(on));
  }
  function inputPage(s) {
    s.page = 'input';
    s.content.innerHTML = '<form data-pa-form><label for="pa-input">arXiv 号、arXiv 网址或论文题目</label>'
      + '<div class="pa-input-row"><input id="pa-input" name="input" maxlength="500" required placeholder="arXiv 号、arXiv 网址或论文题目">'
      + '<button type="submit">查找</button></div></form>'
      + button('pdf', '改用 PDF 文件') + '<input data-pa-file type="file" accept="application/pdf" hidden>'
      + '<p data-pa-message role="status"></p><div data-pa-results></div>';
    s.content.querySelector('[data-pa-form]').addEventListener('submit', event => { event.preventDefault(); resolve(s); });
    s.content.querySelector('[data-pa-file]').addEventListener('change', event => {
      const file = event.target.files?.[0]; if (file && !s.busy) upload(s, file);
      event.target.value = '';
    });
    s.content.querySelector('#pa-input').focus();
  }
  function candidateHtml(c, i) {
    const authors = list(c.authors).slice(0, 4).map(a => typeof a === 'string' ? a : a?.name || '').join('、');
    const day = /^(\d{4}-\d{2}-\d{2})(?:$|T|\s)/.exec(String(c.published || ''));
    const source = {library:'库内', arxiv:'arXiv', semantic_scholar:'Semantic Scholar'};
    return '<li class="pa-candidate"><h3>' + esc(c.title || '无标题') + '</h3><p>' + esc(authors || '作者未记录') + '</p><p>'
      + (day ? '首次公开 ' + esc(day[1]) : '日期未记录') + ' · ' + esc(c.in_library ? '库内' : source[c.source] || c.source || '来源未记录')
      + ' · ' + esc(c.arxiv_id || c.paper_id || c.id || '编号未记录') + '</p>'
      + (c.in_library ? '<p>已在库里</p>' + button('open-candidate', '打开这一篇', 'data-pa-index="' + i + '"')
        : c.addable && c.arxiv_id ? button('add', '添加', 'data-pa-index="' + i + '"')
          : '<p>只有链接，请改给 arXiv 号或 PDF</p>' + link(c.url)) + '</li>';
  }
  async function resolve(s) {
    if (!live(s) || s.busy) return;
    const input = s.content.querySelector('#pa-input').value.trim();
    if (!input || Array.from(input).length > 500) { message(s, '请输入 1–500 字'); return; }
    busy(s, true); message(s, '查找中…');
    try {
      const data = await request(s, 'resolve', {input}); if (!live(s)) return;
      s.candidates = list(data.candidates);
      s.content.querySelector('[data-pa-results]').innerHTML = (data.query_used ? '<p>实际检索式：' + esc(data.query_used) + '</p>' : '')
        + list(data.notes).map(n => '<p>' + esc(n) + '</p>').join('')
        + (s.candidates.length ? '<ul class="pa-candidates">' + s.candidates.map(candidateHtml).join('') + '</ul>' : '<p>没有找到</p>');
      message(s, '');
    } catch (e) { if (live(s)) message(s, '查找失败：' + e.message); }
    finally { if (live(s)) busy(s, false); }
  }
  function duplicate(s, data, candidate = {}) {
    stop(s); s.page = 'duplicate'; s.paperId = data.paper_id || data.duplicate?.paper_id || candidate.paper_id;
    const old = version(data.library_version), current = version(candidate.version || /v(\d+)$/i.exec(candidate.arxiv_id || '')?.[1]);
    s.content.innerHTML = '<p>已经在库里</p>' + (old && current && old !== current
      ? '<p>库里是 ' + esc(old) + '，arXiv 上是 ' + esc(current) + '，本次没有更新</p>' : '')
      + (s.paperId ? button('open', '打开这一篇') : '') + '<p data-pa-message role="status"></p>';
    s.content.focus();
  }
  async function commit(s, candidate) {
    if (s.busy) return;
    busy(s, true); message(s, '添加中…');
    // 同一候选重试复用幂等键：响应丢失后不能无意间启动第二次入库。
    candidate.requestId ||= requestId();
    try {
      const data = await request(s, 'commit', {request_id:candidate.requestId, source:'arxiv', arxiv_id:candidate.arxiv_id});
      if (!live(s)) return;
      if (data.result === 'duplicate') duplicate(s, data, candidate);
      else if (data.result === 'added' && data.paper_id) progress(s, data.paper_id, data.fulltext);
      else throw Error('服务没有确认入库结果');
    } catch (e) { if (live(s)) message(s, '添加失败：' + e.message); }
    finally { if (live(s)) busy(s, false); }
  }
  async function upload(s, file) {
    s.paperId = '';
    busy(s, true); message(s, '正在导入 PDF…');
    try {
      if (typeof window.Papers?.uploadOne !== 'function') throw Error('PDF 导入入口不可用');
      const data = await window.Papers.uploadOne(file, false); if (!live(s)) return;
      if (data.status === 'duplicate') { duplicate(s, data); return; }
      if (data.status !== 'ok') throw Error(data.error || '服务没有确认 PDF 导入结果');
      if (!data.paper_id) throw Error('导入结果缺少论文编号');
      s.paperId = data.paper_id;
      await start(s);
    } catch (e) {
      if (live(s)) {
        message(s, 'PDF 导入失败：' + e.message);
        // 已入库却没启动作业时，只重试启动，不能要求重新上传。
        if (s.paperId) s.content.querySelector('[data-pa-results]').innerHTML = button('start', '再试一次');
      }
    } finally { if (live(s)) busy(s, false); }
  }
  async function start(s) {
    await request(s, 'start', {paper_id:s.paperId});
    if (live(s)) progress(s, s.paperId);
  }
  function stageHtml(s, key, label) {
    const stage = s.jobs?.[key] || {status:'none'};
    return '<li><strong>' + label + '</strong>：' + esc(labels[stage.status] || stage.status)
      + (stage.reason ? '<p>' + esc(stage.reason) + '</p>' : '')
      + (stage.status === 'failed' ? button('retry', '重试', 'data-pa-stage="' + key + '"') : '') + '</li>';
  }
  function resultsHtml(results) {
    return list(results).map(r => '<li>' + esc(r.project_title || r.project_id) + '：'
      + esc({added:'已加入', exists:'已存在', failed:'失败'}[r.status] || r.status)
      + (r.reason ? '；' + esc(r.reason) : '') + '</li>').join('');
  }
  function proposalHtml(s) {
    const p = s.proposal;
    if (!p) return s.proposalError ? '<p>' + esc(s.proposalError) + '</p>' + button('proposal', '再试一次') : '';
    const readonly = p.status !== 'proposed' || s.decided;
    return '<section class="pa-proposal"><h3>归类建议</h3><p>这是建议，勾选并确认后才会加入课题文献架</p>'
      + (p.none_reason ? '<p>模型认为不属于任何课题：' + esc(p.none_reason) + '</p>' : '')
      + list(p.assignments).map((a, i) => '<div class="pa-assignment">'
        + (readonly ? '<p>' : '<label><input type="checkbox" data-pa-choice="' + i + '"' + (s.selected.has(i) ? ' checked' : '') + '> ')
        + esc(a.project_title || a.project_id) + '／' + esc(a.direction_tag || '不指定方向') + (readonly ? '</p>' : '</label>')
        + '<p>' + esc(a.reason || '') + '</p></div>').join('')
      + list(p.dropped).map(d => '<p>已移除的建议：' + esc(typeof d === 'string' ? d : d.reason || d.project_title || d.project_id || '') + '</p>').join('')
      + (readonly ? '<p>建议已决定：' + esc(p.status) + '</p>' : button('confirm', '确认勾选的', s.selected.size ? '' : 'disabled') + button('dismiss', '都不归'))
      + '<ul>' + resultsHtml(s.results || p.results) + '</ul></section>';
  }
  function paintProgress(s) {
    // 轮询只替换状态区，保留建议区的复选框与键盘焦点。
    s.content.querySelector('[data-pa-stages]').innerHTML = '<ol class="pa-steps"><li><strong>已入库</strong>：已完成</li>'
      + stageHtml(s, 'notes', '速览') + stageHtml(s, 'classify', '归类建议') + '</ol>'
      + (s.jobs?.notes?.status === 'ok' ? button('open', '打开这一篇') : '')
      + (s.pollError ? '<p role="status">' + esc(s.pollError) + '</p>' : '')
      + (s.failures >= 5 ? button('poll', '再试一次') : '');
    if (s.busy) busy(s, true);
  }
  function paintProposal(s) {
    s.content.querySelector('[data-pa-proposal]').innerHTML = proposalHtml(s);
    if (s.busy) busy(s, true);
  }
  function clearProposal(s) {
    s.proposal = null; s.proposalId = ''; s.proposalError = ''; s.selected.clear(); s.decided = false; s.results = null;
    s.proposalSerial = (s.proposalSerial || 0) + 1; s.confirmSignature = null; s.confirmId = '';
  }
  function progress(s, paperId, fulltext) {
    stop(s); s.page = 'progress'; s.paperId = paperId; s.failures = 0; s.pollError = ''; s.jobs = null;
    clearProposal(s);
    s.content.innerHTML = (fulltext === 'unavailable' ? '<p>没下到全文，只有摘要</p>' : '')
      + '<div data-pa-stages></div><div data-pa-proposal></div><p data-pa-message role="status"></p>';
    s.content.focus(); paintProgress(s); poll(s);
  }
  async function loadProposal(s) {
    const id = s.proposalId;
    const serial = ++s.proposalSerial;
    try {
      const data = await request(s, 'proposals/' + path(id));
      if (!live(s) || s.proposalId !== id || s.proposalSerial !== serial) return;
      s.proposal = data; s.proposalError = ''; paintProposal(s);
    } catch (e) {
      if (!live(s) || s.proposalId !== id || s.proposalSerial !== serial) return;
      s.proposalError = '没读到归类建议：' + e.message; paintProposal(s);
    }
  }
  async function poll(s) {
    const cycle = s.cycle;
    const current = () => live(s) && s.page === 'progress' && s.cycle === cycle;
    try {
      const data = await request(s, 'jobs/' + path(s.paperId)); if (!current()) return;
      if (!data.notes || !data.classify || !Object.hasOwn(labels, data.notes.status) || !Object.hasOwn(labels, data.classify.status)) throw Error('进度响应无法判读');
      s.jobs = data; s.failures = 0; s.pollError = ''; paintProgress(s);
      if (data.classify.status === 'ok' && data.classify.proposal_id && s.proposalId !== data.classify.proposal_id) {
        clearProposal(s); s.proposalId = data.classify.proposal_id; paintProposal(s); loadProposal(s);
      }
      if ([data.notes, data.classify].every(step => !['none', 'running'].includes(step.status))) return;
    } catch (e) {
      if (!current()) return;
      ++s.failures; s.pollError = '没读到进度：' + e.message; paintProgress(s);
      if (s.failures >= 5) return;
    }
    if (current()) s.timer = setTimeout(() => { s.timer = null; poll(s); }, 3000);
  }
  async function retry(s, stage) {
    stop(s);
    await request(s, 'retry', {paper_id:s.paperId, stage});
    if (!live(s)) return;
    s.failures = 0; s.pollError = '';
    // 归类重跑允许服务端返回新建议；旧建议不能继续确认。
    if (stage === 'classify') { clearProposal(s); paintProposal(s); }
    poll(s);
  }
  async function decide(s, dismiss) {
    const assignments = list(s.proposal?.assignments);
    const accept = Array.from(s.selected).map(i => assignments[i]).filter(Boolean).map(a => ({project_id:a.project_id, ...(a.direction_tag ? {direction_tag:a.direction_tag} : {})}));
    if (!dismiss && !accept.length) return;
    // 选择改变后使用新键；同一选择在网络失败后重试保持原键。
    const signature = JSON.stringify(accept);
    if (s.confirmSignature !== signature) { s.confirmSignature = signature; s.confirmId = requestId(); }
    const data = await request(s, 'proposals/' + path(s.proposalId) + (dismiss ? '/dismiss' : '/confirm'), dismiss ? {} : {accept, request_id:s.confirmId});
    if (!live(s)) return;
    if (!dismiss && !Array.isArray(data.results)) throw Error('服务没有返回逐项确认结果');
    s.results = data.results; s.decided = true;
    s.proposal.status = data.status || (dismiss ? 'dismissed' : 'confirmed'); paintProposal(s);
    message(s, dismiss ? '已选择都不归' : '已收到逐项确认结果');
  }
  async function click(s, event) {
    const n = event.target.closest('[data-pa-action]'); if (!n || !live(s)) return;
    const action = n.dataset.paAction;
    if (action === 'close') { close(); return; }
    if (s.busy) return;
    if (action === 'pdf') { s.content.querySelector('[data-pa-file]').click(); return; }
    if (action === 'open' || action === 'open-candidate') {
      const id = action === 'open' ? s.paperId : s.candidates[Number(n.dataset.paIndex)]?.paper_id;
      if (id) { close(); window.Papers?.openPaper(id); } return;
    }
    if (action === 'add') { const c = s.candidates[Number(n.dataset.paIndex)]; if (c?.addable && !c.in_library) await commit(s, c); return; }
    if (action === 'poll') { stop(s); s.failures = 0; poll(s); return; }
    busy(s, true); message(s, '');
    try {
      if (action === 'retry') await retry(s, n.dataset.paStage);
      else if (action === 'proposal') await loadProposal(s);
      else if (action === 'confirm' || action === 'dismiss') await decide(s, action === 'dismiss');
      else if (action === 'start') await start(s);
    } catch (e) {
      if (live(s)) {
        message(s, '操作失败：' + e.message);
        if (action === 'retry') { s.failures = 5; s.pollError = '没读到进度：' + e.message; paintProgress(s); }
      }
    } finally { if (live(s)) busy(s, false); }
  }
  function keydown(s, event) {
    if (event.key === 'Escape') { event.preventDefault(); close(); return; }
    if (event.key !== 'Tab') return;
    const nodes = Array.from(s.overlay.querySelectorAll('button, input, a')).filter(n => !n.disabled && !n.hidden);
    const first = nodes[0], last = nodes[nodes.length - 1];
    if (event.shiftKey && (document.activeElement === first || !nodes.includes(document.activeElement))) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !nodes.includes(document.activeElement))) { event.preventDefault(); first?.focus(); }
  }
  function open(opts) {
    close();
    // opts 预留给首页/课题页调用；目前所有入口都从空白输入页开始。
    const overlay = document.createElement('div'); overlay.className = 'pa-overlay';
    overlay.innerHTML = '<section class="pa-dialog" role="dialog" aria-modal="true" aria-labelledby="pa-title" tabindex="-1">'
      + '<header><h2 id="pa-title">添加论文</h2>' + button('close', '关闭') + '</header><div class="pa-content" tabindex="-1"></div></section>';
    const s = {overlay, content:overlay.querySelector('.pa-content'), returnFocus:document.activeElement, controller:new AbortController(),
      timer:null, cycle:0, busy:false, candidates:[], paperId:'', selected:new Set()};
    active = s; s.keydown = event => keydown(s, event);
    overlay.addEventListener('click', event => { if (event.target === overlay) close(); else return click(s, event); });
    s.content.addEventListener('change', event => {
      if (event.target.dataset.paChoice === undefined || s.busy) return;
      const i = Number(event.target.dataset.paChoice);
      if (event.target.checked) s.selected.add(i); else s.selected.delete(i);
      const confirm = Array.from(s.content.querySelectorAll('button')).find(n => n.dataset.paAction === 'confirm');
      if (confirm) confirm.disabled = !s.selected.size;
    });
    document.addEventListener('keydown', s.keydown); document.body.appendChild(overlay); inputPage(s);
  }
  window.PaperAdd = {open, close};
})();
