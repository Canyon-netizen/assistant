/* 本机 Token 使用效率面板。 */
(() => {
  'use strict';

  const MODAL_ID = 'token-efficiency-modal';
  const STUDIO_ID = 'token-efficiency';
  const STYLE_ID = 'te-styles';
  const DAYS = [7, 30, 90];
  const DEFAULT_SORT = 'efficiency_score';
  const MODEL_COLUMNS = [
    ['efficiency_score', '效率分'],
    ['effective_token_ratio_pct', '有效 Token 率'],
    ['avg_output_tok_per_sec', '速度 tok/s'],
    ['total_tokens', '总消耗'],
  ];
  const EMPTY_SUMMARY = '暂无调用数据，完成对话或任务后自动生成 Token 使用效率评估。';
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const list = value => Array.isArray(value) ? value : [];
  const number = (value, digits = 2) => value.toLocaleString('zh-CN', {maximumFractionDigits: digits});
  const metric = (value, unit = '', digits = 2) => Number.isFinite(value)
    ? escapeHtml(number(value, digits) + unit) : '—';
  const count = value => metric(value, '', 0);
  const pct = value => metric(value, '%', 1);
  const empty = message => '<p class="te-muted">' + escapeHtml(message) + '</p>';
  let session = null;

  function installStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = `
      #token-efficiency-modal {
        box-sizing:border-box; width:min(1080px,calc(100vw - 32px)); height:min(860px,calc(100dvh - 32px));
        max-width:none; max-height:none; margin:auto; padding:0; overflow:hidden; font:inherit;
        color:var(--fg); background:var(--bg); border:1px solid var(--border-strong);
        border-radius:14px; box-shadow:0 20px 72px #0006;
      }
      #token-efficiency-modal[open] {display:flex; flex-direction:column;}
      #token-efficiency-modal::backdrop {background:#0007;}
      #token-efficiency-modal *, #token-efficiency-modal *::before {box-sizing:border-box;}
      #token-efficiency-modal [hidden] {display:none!important;}
      #token-efficiency-modal :is(h2,h3,p,dl,dd,ul) {margin:0;}
      #token-efficiency-modal h2 {font-size:17px; color:var(--fg-strong);}
      #token-efficiency-modal h3 {font-size:14px; color:var(--fg-strong); margin-bottom:10px;}
      .te-header,.te-controls,.te-legend {display:flex; align-items:center; gap:8px; flex-wrap:wrap;}
      .te-header {justify-content:space-between; padding:12px 20px; background:var(--bg-elevated); border-bottom:1px solid var(--border);}
      .te-windows {display:flex; gap:3px; padding:2px; border-radius:8px; background:var(--bg-input);}
      #token-efficiency-modal button {
        background:var(--bg-elevated); color:var(--fg); border:1px solid var(--border);
        border-radius:6px; padding:5px 9px; min-height:30px; cursor:pointer; font:inherit; font-size:12px;
      }
      #token-efficiency-modal .te-windows button {background:transparent; border-color:transparent;}
      #token-efficiency-modal .te-windows [aria-pressed="true"] {
        background:var(--bg-elevated); border-color:var(--border-strong); color:var(--fg-strong); font-weight:650;
      }
      #token-efficiency-modal button:hover {background:var(--bg-hover);}
      #token-efficiency-modal :focus-visible {outline:2px solid var(--focus-ring); outline-offset:2px;}
      .te-body {flex:1; min-height:0; overflow:auto; padding:18px 20px;}
      .te-content {display:grid; align-content:start; gap:14px;}
      .te-box,.te-kpi,.te-score {
        background:var(--bg-elevated); border:1px solid var(--border); border-radius:10px; min-width:0;
      }
      .te-box {padding:14px;}
      .te-score {display:flex; align-items:center; gap:16px; padding:14px; border-inline-start:3px solid var(--info);}
      .te-score h3 {margin-bottom:4px!important;}
      .te-score-badge {
        display:grid; place-items:center; align-content:center; flex:none; width:86px; min-height:76px; gap:3px;
        border:1px solid var(--border-strong); border-radius:8px; color:var(--fg-strong); background:var(--bg-input);
      }
      .te-score-badge strong {font-size:30px; line-height:1; font-variant-numeric:tabular-nums;}
      .te-grade,.te-muted {color:var(--fg-dim); font-size:12px; overflow-wrap:anywhere;}
      .te-formula {font-size:12px; color:var(--fg-dim); margin-top:6px;}
      .te-formula summary {cursor:pointer; color:var(--fg);}
      .te-formula p {padding-top:4px;}
      .te-kpis {display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px;}
      .te-kpi {padding:11px 12px; overflow-wrap:anywhere;}
      .te-kpi dt {font-size:12px; color:var(--fg-dim);}
      .te-kpi dd {font-size:22px; font-weight:650; color:var(--fg-strong); font-variant-numeric:tabular-nums;}
      .te-kpi .te-muted {display:block; font-weight:400; line-height:1.4;}
      .te-advice {display:grid; gap:8px; padding:0; list-style:none;}
      .te-advice li {padding:9px 10px; border:1px solid var(--border); border-radius:7px; overflow-wrap:anywhere;}
      .te-advice li p {font-size:13px; margin-top:4px!important;}
      .te-advice-heading {display:flex; flex-wrap:wrap; gap:7px; align-items:center;}
      .te-badge {border:1px solid currentColor; border-radius:99px; padding:1px 6px; font-size:11px;}
      .te-high,.te-error {color:var(--error);}
      .te-medium {color:var(--warning);}
      .te-info {color:var(--info);}
      .te-table-wrap {overflow:auto;}
      .te-table {width:100%; border-collapse:collapse; font-size:13px; font-variant-numeric:tabular-nums;}
      .te-table :is(th,td) {text-align:end; padding:7px 8px; border-bottom:1px solid var(--border); white-space:nowrap;}
      .te-table tr > :first-child {text-align:start; white-space:normal; overflow-wrap:anywhere; min-width:110px;}
      .te-table thead th {color:var(--fg-dim); font-size:12px; font-weight:600;}
      .te-table tbody th {font-weight:600; color:var(--fg-strong);}
      .te-table tbody tr:last-child > * {border-bottom:0;}
      #token-efficiency-modal .te-table button {background:transparent; border-color:transparent; padding-inline:4px;}
      #token-efficiency-modal .te-table th[aria-sort] button {color:var(--info); font-weight:650;}
      #token-efficiency-modal .te-table button:hover {background:var(--bg-hover);}
      .te-legend {margin-bottom:8px; font-size:12px; color:var(--fg-dim);}
      .te-legend span::before {content:''; display:inline-block; width:9px; height:9px; border-radius:2px; margin-inline-end:4px;}
      .te-effective,.te-legend .te-key-effective::before {background:var(--success);}
      .te-wasted,.te-legend .te-key-wasted::before {background:var(--warning);}
      .te-days {display:grid; gap:5px; padding:0; list-style:none;}
      .te-day {
        display:grid; grid-template-columns:max-content minmax(0,1fr) 5.4em; gap:9px; align-items:center;
        font-size:12px; font-variant-numeric:tabular-nums;
      }
      .te-day > :last-child {text-align:end;}
      .te-bar {display:flex; height:8px; border-radius:8px; overflow:hidden; background:var(--bg-active);}
      .te-quota-heading {display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between; gap:6px;}
      @media (max-width:690px) {
        .te-header,.te-body {padding:10px;}
        .te-kpis {grid-template-columns:repeat(2,minmax(0,1fr));}
        .te-kpi dd {font-size:18px;}
      }
      @media (max-width:360px) {
        .te-kpis {grid-template-columns:minmax(0,1fr);}
        .te-score {gap:8px; padding:9px;}
      }
      @container studio-canvas (max-width:690px) {
        .te-header,.te-body {padding:10px;}
        .te-kpis {grid-template-columns:repeat(2,minmax(0,1fr));}
        .te-kpi dd {font-size:18px;}
      }
      @container studio-canvas (max-width:360px) {
        .te-kpis {grid-template-columns:minmax(0,1fr);}
        .te-score {gap:8px; padding:9px;}
      }
    `;
    document.head.appendChild(style);
  }

  function kpi(label, value, detail = '') {
    return `<div class="te-kpi"><dt>${escapeHtml(label)}</dt><dd>${value}
      ${detail ? `<span class="te-muted">${detail}</span>` : ''}</dd></div>`;
  }

  function renderAdvice(items) {
    if (!items.length) return empty('暂无可执行的优化建议。');
    const badges = {high: '优先', medium: '建议', info: '信息'};
    return '<ul class="te-advice">' + items.map(row => {
      const severity = Object.hasOwn(badges, row.severity) ? row.severity : 'info';
      const saving = Number.isFinite(row.estimated_saving_pct) ? '预估可省 ' + pct(row.estimated_saving_pct) : '';
      return `<li><div class="te-advice-heading">
        <span class="te-badge te-${escapeHtml(severity)}">${escapeHtml(badges[severity])}</span>
        <strong>${escapeHtml(row.title)}</strong>
        ${saving ? `<span class="te-muted">${saving}</span>` : ''}
      </div><p>${escapeHtml(row.detail)}</p></li>`;
    }).join('') + '</ul>';
  }

  function renderModels(rows, sortKey, descending) {
    if (!rows.length) return empty('暂无模型调用记录。');
    if (!MODEL_COLUMNS.some(([key]) => key === sortKey)) sortKey = DEFAULT_SORT;
    const sorted = [...rows].sort((a, b) => {
      const left = a[sortKey], right = b[sortKey];
      if (!Number.isFinite(left)) return Number.isFinite(right) ? 1 : 0;
      if (!Number.isFinite(right)) return -1;
      return descending ? right - left : left - right;
    });
    const headers = MODEL_COLUMNS.map(([key, label]) => {
      const active = key === sortKey;
      const sort = active ? (descending ? 'descending' : 'ascending') : '';
      const arrow = active ? (descending ? ' ↓' : ' ↑') : '';
      return `<th scope="col"${active ? ` aria-sort="${sort}"` : ''}>
        <button id="te-sort-${key}" type="button" data-te-sort="${key}">${label}<span aria-hidden="true">${arrow}</span></button>
      </th>`;
    }).join('');
    return `<div class="te-table-wrap"><table class="te-table" aria-labelledby="te-models-title">
      <thead><tr><th scope="col">模型</th>${headers}<th scope="col">采纳率</th></tr></thead>
      <tbody>${sorted.map(row => `<tr>
        <th scope="row">${escapeHtml(row.model_name || '未命名模型')}
          <div class="te-muted">${escapeHtml(row.software_label || row.software_runtime || '未知运行环境')}</div></th>
        <td>${count(row.efficiency_score)}</td><td>${pct(row.effective_token_ratio_pct)}</td>
        <td>${metric(row.avg_output_tok_per_sec)}</td><td>${count(row.total_tokens)}</td>
        <td>${pct(row.adoption_rate_pct)}</td>
      </tr>`).join('')}</tbody>
    </table></div>`;
  }

  function renderCallers(rows) {
    if (!rows.length) return empty('暂无功能模块调用记录。');
    return `<div class="te-table-wrap"><table class="te-table" aria-labelledby="te-callers-title">
      <thead><tr><th scope="col">功能模块</th><th scope="col">调用</th><th scope="col">有效 Token</th>
        <th scope="col">浪费 Token</th><th scope="col">有效 Token 率</th><th scope="col">速度 tok/s</th></tr></thead>
      <tbody>${rows.map(row => `<tr>
        <th scope="row">${escapeHtml(row.label || row.caller_agent || '未知模块')}</th>
        <td>${count(row.calls)}</td><td>${count(row.effective_tokens)}</td><td>${count(row.wasted_tokens)}</td>
        <td>${pct(row.effective_token_ratio_pct)}</td><td>${metric(row.avg_output_tok_per_sec)}</td>
      </tr>`).join('')}</tbody>
    </table></div>`;
  }

  function renderTrend(days) {
    if (!days.length) return empty('暂无每日调用记录。');
    const tokens = value => Number.isFinite(value) && value >= 0 ? value : 0;
    const max = Math.max(1, ...days.map(row => tokens(row.effective_tokens) + tokens(row.wasted_tokens)));
    const width = value => escapeHtml((Math.min(1, tokens(value) / max) * 100).toFixed(3));
    return `<div class="te-legend"><span class="te-key-effective">有效 Token</span>
      <span class="te-key-wasted">浪费 Token</span></div>
      <ul class="te-days">${days.map(day => {
        const label = '有效 ' + count(day.effective_tokens) + ' Token，浪费 ' + count(day.wasted_tokens)
          + ' Token，' + count(day.calls) + ' 次调用';
        return `<li class="te-day"><span>${escapeHtml(day.date ?? '—')}</span>
          <div class="te-bar" role="img" aria-label="${label}" title="${label}">
            <span class="te-effective" style="width:${width(day.effective_tokens)}%"></span>
            <span class="te-wasted" style="width:${width(day.wasted_tokens)}%"></span>
          </div><span>${pct(day.effective_token_ratio_pct)}</span></li>`;
      }).join('')}</ul>`;
  }

  function renderQuota(quota) {
    if (quota?.available !== true) return '';
    return `<section class="te-box" aria-labelledby="te-quota-title">
      <div class="te-quota-heading"><h3 id="te-quota-title">配额窗口实时燃烧</h3>
        <span class="te-muted">Window #${escapeHtml(quota.window_id ?? '—')}
          ${quota.phase ? ' · ' + escapeHtml(quota.phase) : ''}</span></div>
      <dl class="te-kpis">
        ${kpi('燃烧速率', metric(quota.burn_rate_tok_per_min, ' tok/min', 1))}
        ${kpi('缓存命中率', pct(quota.cache_hit_rate_pct))}
        ${kpi('单交付物耗费', metric(quota.tokens_per_deliverable, ' Token'))}
        ${kpi('有效调用率', pct(quota.effective_call_rate_pct))}
      </dl>
    </section>`;
  }

  function renderSummary(data = {}, sortKey = DEFAULT_SORT, descending = true) {
    const overview = data.overview ?? {};
    const score = data.efficiency_score ?? {};
    const adoption = data.adoption ?? {};
    const scored = Number.isFinite(score.score);
    const hasCalls = overview.calls_total > 0;
    const adoptionDetail = adoption.status === 'error' ? '暂时无法读取反馈' :
      adoption.total_feedback > 0 ? count(adoption.total_feedback) + ' 条反馈' : '暂无采纳反馈';
    return `<section class="te-score" aria-labelledby="te-score-title">
        <div class="te-score-badge"><strong>${count(score.score)}</strong>
          ${scored ? `<span class="te-grade">${escapeHtml(score.grade)} 级 · 满分 100</span>` : ''}</div>
        <div><h3 id="te-score-title">综合效率评分</h3>
          <p>${escapeHtml(score.summary || EMPTY_SUMMARY)}</p>
          ${scored && score.formula_note ? `<details class="te-formula"><summary>评分依据</summary>
            <p>${escapeHtml(score.formula_note)}</p></details>` : ''}
        </div>
      </section>
      <dl class="te-kpis" aria-label="核心指标">
        ${kpi('有效 Token 率', pct(overview.effective_token_ratio_pct), hasCalls ? count(overview.calls_total) + ' 次调用' : '')}
        ${kpi('浪费 Token', hasCalls ? count(overview.wasted_tokens) : '—')}
        ${kpi('产出比（输出 ÷ 输入）', metric(overview.output_to_input_ratio, '×', 4), '思考占比 ' + pct(overview.thinking_overhead_pct))}
        ${kpi('方案采纳率', pct(adoption.adoption_rate_pct), adoptionDetail)}
      </dl>
      <section class="te-box"><h3>优化建议</h3>${renderAdvice(list(data.recommendations))}</section>
      <section class="te-box" aria-labelledby="te-models-title"><h3 id="te-models-title">模型效率对比</h3>
        <div id="te-models">${renderModels(list(data.by_model), sortKey, descending)}</div></section>
      <section class="te-box"><h3 id="te-callers-title">功能模块效率</h3>${renderCallers(list(data.by_caller))}</section>
      <section class="te-box"><h3>每日效率趋势</h3>${renderTrend(list(data.daily_trend))}</section>
      ${renderQuota(data.quota_window)}`;
  }

  function refresh() {
    return session?.refresh();
  }

  function close() {
    session?.close();
  }

  function open(options = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, options)) return session?.pending;
    if (session) return session.pending;
    const trigger = typeof options?.focus === 'function' ? options : options?.trigger ?? document.activeElement;
    installStyles();
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const modal = document.createElement(embedded ? 'section' : 'dialog');
    modal.id = MODAL_ID;
    if (!embedded) modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'te-title');
    modal.innerHTML = `<header class="te-header">
      <h2 id="te-title">📊 Token 使用效率分析</h2>
      <div class="te-controls">
        <div class="te-windows" role="group" aria-label="统计时间窗">
          ${DAYS.map(day => `<button type="button" data-te-days="${day}" aria-pressed="${day === 30}">${day} 天</button>`).join('')}
        </div>
        <button type="button" data-te-action="open-quota-center">⚡ 4池配额总控</button>
        <button type="button" data-te-action="open-budget-relay">⚡ 预算与接力</button>
        <button type="button" data-te-action="open-analytics">📊 用量与偏好</button>
        <button type="button" data-te-action="refresh">刷新</button>
        <button id="te-close" type="button" data-te-action="close" autofocus>关闭</button>
      </div>
    </header>
    <div class="te-body">
      <p id="te-status" role="status"></p>
      <div id="te-content" class="te-content"></div>
    </div>`;
    const status = modal.querySelector('#te-status');
    const content = modal.querySelector('#te-content');
    const view = session = {refresh: load, close: dismiss};
    let days = 30, sortKey = DEFAULT_SORT, descending = true, data, controller;

    function dismiss(opts = {}) {
      if (session !== view) return;
      session = null;
      controller?.abort();
      if (embedded) window.StudioHost.unmount(modal, {restoreView: !opts?.switching});
      else {
        if (modal.open && typeof modal.close === 'function') modal.close();
        modal.remove();
        if (!opts?.switching && trigger?.isConnected) trigger.focus({preventScroll: true});
      }
    }

    function load() {
      controller?.abort();
      const pending = controller = new AbortController();
      const current = () => session === view && controller === pending && !pending.signal.aborted;
      const windowDays = days;
      status.hidden = false;
      status.className = 'te-muted';
      status.textContent = '正在读取近 ' + windowDays + ' 天的 Token 用量…';
      content.setAttribute('aria-busy', 'true');
      view.pending = (async () => {
        try {
          const result = await fetch('/api/efficiency/summary?days=' + windowDays, {
            method: 'GET', credentials: 'same-origin', cache: 'no-store', signal: pending.signal,
          });
          if (!result.ok) throw new Error('HTTP ' + result.status);
          const payload = await result.json();
          if (!current()) return;
          if (!payload?.overview || !payload.efficiency_score) throw new Error('无效的效率快照');
          content.innerHTML = renderSummary(payload, sortKey, descending);
          data = payload;
          status.hidden = true;
          return payload;
        } catch {
          if (!current()) return;
          status.className = 'te-error';
          status.textContent = '无法读取 Token 使用效率，请刷新重试。';
        } finally {
          if (current()) {
            controller = null;
            content.setAttribute('aria-busy', 'false');
          }
        }
      })();
      return view.pending;
    }

    modal.addEventListener('click', event => {
      if (!embedded && event.target === modal) {
        const rect = modal.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) dismiss();
        return;
      }
      const button = event.target.closest('button');
      if (!button) return;
      if (button.dataset.teAction === 'close') return dismiss();
      if (button.dataset.teAction === 'open-quota-center') return window.QuotaCommandCenter?.open?.({trigger: button});
      if (button.dataset.teAction === 'open-budget-relay') return window.BudgetRelayUI?.openStudio?.();
      if (button.dataset.teAction === 'open-analytics') return window.AgentHub?.openAnalytics?.();
      if (button.dataset.teAction === 'refresh') return load();
      const nextDays = Number(button.dataset.teDays);
      if (DAYS.includes(nextDays) && nextDays !== days) {
        days = nextDays;
        for (const item of modal.querySelectorAll('[data-te-days]')) {
          item.setAttribute('aria-pressed', String(Number(item.dataset.teDays) === days));
        }
        return load();
      }
      const key = button.dataset.teSort;
      if (data && MODEL_COLUMNS.some(([column]) => column === key)) {
        descending = key === sortKey ? !descending : true;
        sortKey = key;
        modal.querySelector('#te-models').innerHTML = renderModels(list(data.by_model), sortKey, descending);
        modal.querySelector('#te-sort-' + sortKey).focus({preventScroll: true});
      }
    });
    if (embedded) window.StudioHost.mount(modal, {
      id: STUDIO_ID, title: 'Token 效率分析', onClose: dismiss,
      onSuspend() {
        if (!controller) return;
        controller.abort();
        content.setAttribute('aria-busy', 'false');
        status.textContent = '已暂停读取用量。';
      },
      onResume() {
        if (controller?.signal.aborted) load();
      },
    });
    else {
      modal.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || event.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        dismiss();
      });
      modal.addEventListener('cancel', event => {
        event.preventDefault();
        dismiss();
      });
      modal.addEventListener('close', dismiss);
      document.body.appendChild(modal);
      if (typeof modal.showModal === 'function') modal.showModal();
      else modal.setAttribute('open', '');
    }
    modal.querySelector('#te-close').focus();
    return load();
  }

  window.TokenEfficiencyPanel = {open, close, refresh, renderSummary};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: 'Token 效率分析',
    navId: '',
    popoverId: 'token-efficiency',
    popoverLabel: '📈 Token 使用效率分析',
    popoverGroup: 'quota',
    commandId: 'token-efficiency',
    commandTitle: '打开 Token 使用效率分析面板',
    order: 70,
    open,
  });
})();
