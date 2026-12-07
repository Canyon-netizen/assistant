/* 课题工作台内嵌 MiniMax Code 推进看板：文献覆盖、夜间简报与 30 视角档案直览。 */
(function () {
  'use strict';

  const KNOWLEDGE = '/api/quota-knowledge';
  const TRACK_FILTERS = [
    ['', '全部课题产出'],
    ['nightly_ingest', '夜间新论文简报'],
    ['project_mega_dossier', '课题 30 视角档案'],
    ['deep_dive', '论文全文精读'],
    ['project_synthesis', '课题专题综合'],
    ['frontier_sweep', '前沿抢先核查'],
    ['project_advance', '课题自治推进'],
  ];
  const TRACK_LABELS = Object.fromEntries(TRACK_FILTERS.filter(([k]) => k));

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  function fmtMtime(ns) {
    if (!Number.isFinite(ns) || ns <= 0) return '—';
    const d = new Date(ns / 1e6);
    if (Number.isNaN(d.getTime())) return '—';
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function fmtTs(sec) {
    if (!Number.isFinite(sec) || sec <= 0) return '—';
    return fmtMtime(sec * 1e9);
  }

  let host = null;
  let currentProject = null;
  let serial = 0;
  const cache = new Map();

  function getState() {
    return currentProject ? cache.get(currentProject.id) : null;
  }

  function paint() {
    if (!host || document.getElementById('rp-minimax') !== host) return;
    const s = getState();
    if (!s || !currentProject) return;
    const p = s.progress;
    const docs = Array.isArray(s.docs) ? s.docs : [];
    const execBrief = p?.latest_exec_brief;
    const scoopAlert = p?.latest_scoop_alert;

    host.innerHTML = `
      <div class="rp-minimax-panel">
        <div class="rp-minimax-head">
          <div>
            <h3>课题产物与后台推进</h3>
            <p class="pro-desc">直接查看本课题的文献精读覆盖、每日夜间抢先预警与 30 视角深度档案，无需离开当前项目。</p>
          </div>
          <div class="pro-actions">
            <button type="button" data-pm-action="sync"${s.busy ? ' disabled' : ''}>🔄 同步最新索引</button>
            <button type="button" data-pm-action="refresh"${s.busy ? ' disabled' : ''}>重新读取</button>
            ${window.QuotaCommandCenter?.open
              ? '<button type="button" data-pm-action="open-qcc">⚡ 打开配额总控</button>' : ''}
          </div>
        </div>
        <p class="pro-desc" role="status">${esc(s.message)}</p>
        ${p ? `
          <div class="rp-minimax-kpis" style="display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));margin:10px 0;">
            <article class="pro-item"><div class="pro-desc">在架论文</div><div class="pro-title">${esc(p.papers_total)} 篇</div></article>
            <article class="pro-item"><div class="pro-desc">全文精读 / 四段速览</div><div class="pro-title">${esc(p.deep_dive_count)} / ${esc(p.four_part_count)}</div></article>
            <article class="pro-item"><div class="pro-desc">30 视角深度档案</div><div class="pro-title">${esc(p.mega_dossier_count)} 份</div></article>
            <article class="pro-item"><div class="pro-desc">夜间新论文简报</div><div class="pro-title">${esc(p.nightly_brief_count)} 份</div></article>
            <article class="pro-item"><div class="pro-desc">最近产出 / 索引同步</div><div class="pro-desc">${esc(fmtMtime(p.latest_mtime_ns))}<br>同步 ${esc(fmtTs(s.lastSyncTs))}</div></article>
          </div>
        ` : ''}
        ${(execBrief || scoopAlert) ? `
          <div style="display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));margin:10px 0;">
            ${execBrief ? `<article class="pro-item">
              <div class="pro-title">🌙 最新夜间执行简报 · ${esc(fmtMtime(execBrief.mtime_ns))}</div>
              <p class="pro-desc">${esc(execBrief.excerpt || execBrief.title)}</p>
              <div class="pro-actions"><button type="button" class="pro-ack-btn" data-pm-doc="${esc(execBrief.rel_path)}">📄 阅读完整简报</button></div>
            </article>` : ''}
            ${scoopAlert ? `<article class="pro-item">
              <div class="pro-title">⚠️ 最新抢先风险预警 · ${esc(fmtMtime(scoopAlert.mtime_ns))}</div>
              <p class="pro-desc">${esc(scoopAlert.excerpt || scoopAlert.title)}</p>
              <div class="pro-actions"><button type="button" class="pro-ack-btn" data-pm-doc="${esc(scoopAlert.rel_path)}">⚠️ 阅读抢先预警</button></div>
            </article>` : ''}
          </div>
        ` : ''}
        <div class="pro-actions" style="margin:10px 0;align-items:center;">
          <label for="pm-track-filter">按赛道筛选：</label>
          <select id="pm-track-filter" data-pm-filter="track"${s.busy ? ' disabled' : ''}>
            ${TRACK_FILTERS.map(([val, label]) =>
              `<option value="${esc(val)}"${val === s.track ? ' selected' : ''}>${esc(label)}</option>`
            ).join('')}
          </select>
          <span class="pro-desc">共 ${esc(s.totalDocs)} 份匹配产出</span>
        </div>
        <div style="display:grid;gap:12px;grid-template-columns:minmax(260px,1fr) minmax(300px,1.25fr);align-items:start;">
          <div class="rp-minimax-list" style="display:grid;gap:8px;max-height:520px;overflow:auto;">
            ${docs.length ? docs.map(doc => `
              <article class="pro-item${s.docPath === doc.rel_path ? ' is-selected' : ''}">
                <div class="pro-title">${esc(doc.title || doc.rel_path)}</div>
                <p class="pro-desc">${esc(doc.track_label || TRACK_LABELS[doc.track] || doc.track)} · ${esc(fmtMtime(doc.mtime_ns))}</p>
                ${doc.excerpt ? `<p class="pro-desc">${esc(doc.excerpt)}</p>` : ''}
                <div class="pro-actions"><button type="button" class="pro-ack-btn" data-pm-doc="${esc(doc.rel_path)}">查看正文</button></div>
              </article>
            `).join('') : `<p class="pro-desc">${s.known ? '当前筛选下暂无已索引的 MiniMax 产出，可点击上方「同步最新索引」。' : '正在加载本课题产出…'}</p>`}
          </div>
          <section class="pro-item" id="rp-minimax-reader" style="min-height:220px;">
            ${s.doc ? `
              <div class="pro-title">${esc(s.doc.title || s.docPath)}</div>
              <p class="pro-desc">${esc(s.doc.rel_path || s.docPath)}</p>
              ${(typeof window.DshInspector?.exportDocument === 'function' || typeof window.DshInspector?.openPreview === 'function') ? `
                <div class="pro-actions" style="margin:6px 0;">
                  ${typeof window.DshInspector?.openPreview === 'function' ? '<button type="button" class="pro-ack-btn" data-pm-action="side-preview">侧栏预览</button>' : ''}
                  ${typeof window.DshInspector?.exportDocument === 'function' ? `
                    <button type="button" class="pro-ack-btn" data-pm-export="docx">Word</button>
                    <button type="button" class="pro-ack-btn" data-pm-export="tex">LaTeX</button>
                    <button type="button" class="pro-ack-btn" data-pm-export="pptx">PPT</button>
                  ` : ''}
                </div>
              ` : ''}
              ${typeof window.Chat?.md === 'function'
                ? `<div class="rp-minimax-md message-content">${window.Chat.md(s.doc.body)}</div>`
                : `<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:460px;overflow:auto;margin-top:8px;font-size:12.5px;line-height:1.55;">${esc(s.doc.body)}</pre>`}
            ` : `<p class="pro-desc">${s.docLoading ? '正在读取文档正文…' : '点击左侧任意简报或档案即可在此阅读全文。'}</p>`}
          </section>
        </div>
      </div>
    `;
  }

  async function fetchJson(url, options = {}) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 12000);
    try {
      const resp = await fetch(url, {credentials: 'same-origin', cache: 'no-store', ...options, signal: ctl.signal});
      const data = await resp.json();
      if (!resp.ok || data?.status === 'error') {
        throw new Error(typeof data?.detail === 'string' ? data.detail : `HTTP ${resp.status}`);
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  async function loadProjectData(syncFirst = false) {
    const proj = currentProject;
    const s = getState();
    if (!proj || !s || s.busy) return;
    const token = ++serial;
    s.token = token;
    s.busy = true;
    s.message = syncFirst ? '正在同步本地知识索引并刷新本课题进度…' : '正在读取本课题 MiniMax 推进状态…';
    paint();
    try {
      if (syncFirst) {
        await fetchJson(KNOWLEDGE + '/sync', {method: 'POST'});
        if (token !== serial || currentProject?.id !== proj.id) return;
      }
      const recentParams = new URLSearchParams({project_id: proj.id, limit: '30'});
      if (s.track) recentParams.set('track', s.track);
      const [progData, recentData] = await Promise.all([
        fetchJson(KNOWLEDGE + '/project-progress?project_id=' + encodeURIComponent(proj.id)),
        fetchJson(KNOWLEDGE + '/recent?' + recentParams.toString()),
      ]);
      if (token !== serial || currentProject?.id !== proj.id) return;
      s.progress = Array.isArray(progData.projects) ? (progData.projects[0] || null) : null;
      s.lastSyncTs = progData.last_sync_ts ?? null;
      s.docs = Array.isArray(recentData.items) ? recentData.items : [];
      s.totalDocs = Number.isFinite(recentData.total) ? recentData.total : s.docs.length;
      s.known = true;
      s.message = progData.indexed === false
        ? '配额知识索引尚未建立，请点击「同步最新索引」。'
        : `已加载本课题 ${s.totalDocs} 份 MiniMax 产出。`;
    } catch (error) {
      if (token === serial) s.message = '读取 MiniMax 推进失败：' + (error?.message || '服务暂不可用');
    } finally {
      if (s.token === token) s.busy = false;
      if (token === serial) paint();
    }
  }

  async function openDoc(relPath) {
    const proj = currentProject;
    const s = getState();
    if (!proj || !s || !relPath) return;
    const token = ++serial;
    s.docPath = relPath;
    s.doc = null;
    s.docLoading = true;
    paint();
    try {
      const data = await fetchJson(KNOWLEDGE + '/doc?' + new URLSearchParams({path: relPath}).toString());
      if (token !== serial || currentProject?.id !== proj.id) return;
      s.doc = data.document || null;
      if (!s.doc) s.message = '未能读取该文档正文。';
    } catch (error) {
      if (token === serial) s.message = '读取文档失败：' + (error?.message || '服务暂不可用');
    } finally {
      s.docLoading = false;
      if (token === serial) paint();
    }
  }

  function mount(container, proj) {
    if (!container || !proj?.id) return;
    host = container;
    currentProject = {id: proj.id, title: proj.title || '', revision: proj.revision};
    let s = cache.get(proj.id);
    if (!s) {
      s = {
        track: '', progress: null, lastSyncTs: null, docs: [], totalDocs: 0,
        docPath: '', doc: null, docLoading: false, known: false, busy: false, message: '',
      };
      cache.set(proj.id, s);
    }
    if (!container.dataset.minimaxBound) {
      container.dataset.minimaxBound = '1';
      container.addEventListener('click', event => {
        const expBtn = event.target.closest('[data-pm-export]');
        if (expBtn) {
          const st = getState();
          if (st?.doc) {
            window.DshInspector?.exportDocument?.(
              st.doc.title || st.docPath || 'MiniMax产物',
              st.doc.body || '',
              expBtn.dataset.pmExport,
              'MiniMax 课题推进',
            );
          }
          return;
        }
        const docBtn = event.target.closest('[data-pm-doc]');
        if (docBtn) return openDoc(docBtn.dataset.pmDoc);
        const btn = event.target.closest('[data-pm-action]');
        if (!btn) return;
        const act = btn.dataset.pmAction;
        if (act === 'side-preview') {
          const st = getState();
          if (st?.doc) {
            window.DshInspector?.openPreview?.({
              title: st.doc.title || st.docPath || '课题产物',
              relPath: st.doc.rel_path || st.docPath || '',
              trackLabel: st.doc.track_label || '课题产物',
              body: st.doc.body || '',
            });
          }
          return;
        }
        if (act === 'refresh') return loadProjectData(false);
        if (act === 'sync') return loadProjectData(true);
        if (act === 'open-qcc') return window.QuotaCommandCenter?.open?.({initialTab: 'knowledge'});
      });
      container.addEventListener('change', event => {
        if (event.target?.dataset?.pmFilter !== 'track') return;
        const st = getState();
        if (!st) return;
        st.track = event.target.value;
        loadProjectData(false);
      });
    }
    paint();
    if (!s.known && !s.busy) loadProjectData(false);
  }

  window.ProjectMinimax = {mount};
})();
