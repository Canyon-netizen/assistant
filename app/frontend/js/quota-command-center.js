/* 多模型配额调度与探索总控。 */
(() => {
  'use strict';

  const CENTER = '/api/quota-center';
  const KNOWLEDGE = '/api/quota-knowledge';
  const SCHEDULES = '/api/scheduled-tasks';
  const STUDIO = 'quota-command';
  const TABS = [
    ['pools', '配额池总览'], ['tasks', '任务与边界宪章'],
    ['proposals', '探索提案'], ['knowledge', '知识库与审计'],
    ['harvester', '自治推进'], ['schedules', '定时任务'],
  ];
  const POOLS = [
    ['minimax_5h', 'MiniMax 5h'], ['codex_weekly', 'Codex 7d'],
    ['antigravity_gemini', 'Antigravity Gemini'], ['antigravity_other', 'Antigravity Non-Gemini'],
  ];
  const TIERS = [['main', 'Tier-1 主线'], ['explore', 'Tier-2 边界探索']];
  const MODES = [['reserve', '留余保护'], ['granted', '定量授权'], ['flush', '全额清仓']];
  const PRIORITIES = ['P0', 'P1', 'P2'];
  const SEVERITIES = [...PRIORITIES, 'P3'];
  const TRACK_LABELS = {
    project_mega_dossier: '课题 30 视角档案',
    nightly_ingest: '夜间新论文简报',
    divergent_ideation: '新课题发散推荐',
    project_advance: '课题自治推进',
    project_synthesis: '课题专题综合',
    frontier_sweep: '前沿抢先核查',
    deep_dive: '论文全文精读',
    four_part_backfill: '论文四段速览',
    codebase_mega_audit: '代码库深度审计',
    code_audit: '代码审计（旧版）',
    ultra_dossier: '全库兜底综述（#4）',
    library_cluster: '文献聚类综述',
  };
  const trackLabel = (key, data) => data?.knowledge_summary?.track_labels?.[key] || TRACK_LABELS[key] || key;
  const list = value => Array.isArray(value) ? value : [];
  const metric = (value, suffix = '') => Number.isFinite(value)
    ? escapeHtml(value.toLocaleString('zh-CN', {maximumFractionDigits: 1})) + suffix : '—';
  const empty = message => `<p class="qcc-muted">${escapeHtml(message)}</p>`;
  const badge = (value, tone = '') =>
    `<span class="qcc-badge"${tone ? ` data-tone="${escapeHtml(tone)}"` : ''}>${escapeHtml(value)}</span>`;
  const modeLabel = mode => MODES.find(([id]) => id === mode)?.[1] || mode || '留余保护';
  function formatResetAt(iso) {
    if (!iso) return '—';
    const raw = String(iso).trim();
    const offset = raw.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?([+-]\d{2}:\d{2})$/);
    if (offset && offset[3] !== '+00:00' && offset[3] !== '-00:00') return `${offset[1]} ${offset[2]}`;
    const ms = Date.parse(raw);
    if (!Number.isFinite(ms)) return raw;
    const d = new Date(ms);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  const options = (items, selected) => items.map(([id, label]) =>
    `<option value="${escapeHtml(id)}"${id === selected ? ' selected' : ''}>${escapeHtml(label)}</option>`).join('');
  const select = (label, name, items, selected) =>
    `<label>${label}<select name="${name}">${options(items, selected)}</select></label>`;
  const field = (label, name, value = '', attrs = '') =>
    `<label>${label}<input name="${name}" value="${escapeHtml(value)}" ${attrs}></label>`;
  const percent = (label, name, value, required = false) =>
    field(label, name, value, 'type="number" min="0" max="100" step="any"' + (required ? ' required' : ''));
  const tokens = value => field('Token 上限（可选）', 'budget_tokens', value, 'type="number" min="1" step="1"');
  const checkbox = (label, name, checked, value = '') =>
    `<label class="qcc-check"><input type="checkbox" name="${name}" value="${escapeHtml(value)}"${checked ? ' checked' : ''}>${escapeHtml(label)}</label>`;
  const button = (label, action, attrs = '') =>
    `<button type="button" data-qcc-action="${action}" ${attrs}>${label}</button>`;
  const submit = (label, action, attrs = '') =>
    `<button type="submit" data-qcc-action="${action}" ${attrs}>${label}</button>`;
  const dataAttr = (key, value) => `data-qcc-${key}="${escapeHtml(value)}"`;
  const poolName = (data, id) => list(data?.pools).find(pool => pool.id === id)?.name
    || POOLS.find(([key]) => key === id)?.[1] || (id === 'auto' ? '自动路由' : id) || '未分配';
  const poolOptions = data => POOLS.map(([id]) => [id, poolName(data, id)]);
  const projectOptions = data => [['', '未指定项目'], ...list(data.projects).map(p => [p.id, p.title])];

  let session = null;

  function installStyles() {
    if (document.getElementById('qcc-styles')) return;
    const style = document.createElement('style');
    style.id = 'qcc-styles';
    style.textContent = `
      #quota-command-modal {
        box-sizing: border-box; container: qcc / inline-size;
        width: min(1240px, calc(100vw - 32px)); height: min(920px, calc(100dvh - 32px));
        max-width: none; max-height: none; margin: auto; padding: 0; overflow: hidden;
        color: var(--fg); background: var(--bg); border: 1px solid var(--border-strong);
        border-radius: 14px; font: inherit; font-size: 13px;
      }
      #quota-command-modal[open] { display: flex; flex-direction: column; }
      #quota-command-modal::backdrop { background: #0007; }
      #quota-command-modal * { box-sizing: border-box; }
      #quota-command-modal [hidden] { display: none; }
      #quota-command-modal :is(h2,h3,h4,p,dl,dd,pre,fieldset) { margin: 0; }
      #quota-command-modal :is(h2,h3,h4,strong) { color: var(--fg-strong); }
      #quota-command-modal h2 { font-size: 19px; letter-spacing: -0.015em; }
      #quota-command-modal h3 { font-size: 15px; letter-spacing: -0.01em; }
      #quota-command-modal :is(button,input,select,textarea) {
        font: inherit; color: var(--fg); border: 1px solid var(--border);
        border-radius: 8px; background: var(--bg); padding: 6px 10px; min-width: 0;
        transition: border-color 120ms ease, background 120ms ease, box-shadow 120ms ease;
      }
      #quota-command-modal :is(input:not([type="checkbox"]):not([type="radio"]), select) {
        width: 100%; height: 34px; line-height: 1.25; font-size: 12.5px;
      }
      #quota-command-modal input[type="number"] { font-variant-numeric: tabular-nums; -moz-appearance: textfield; }
      #quota-command-modal input[type="number"]::-webkit-inner-spin-button,
      #quota-command-modal input[type="number"]::-webkit-outer-spin-button { -webkit-appearance: none; margin: 0; }
      #quota-command-modal select {
        appearance: none; -webkit-appearance: none; padding-right: 28px; cursor: pointer;
        background-image: linear-gradient(45deg, transparent 50%, var(--fg-dim) 50%),
          linear-gradient(135deg, var(--fg-dim) 50%, transparent 50%);
        background-position: calc(100% - 14px) 50%, calc(100% - 9px) 50%;
        background-size: 5px 5px, 5px 5px;
        background-repeat: no-repeat;
      }
      #quota-command-modal :is(input,select,textarea):hover { border-color: var(--border-strong); }
      #quota-command-modal :is(input,select,textarea):focus {
        outline: none; border-color: var(--accent);
        box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 16%, transparent);
      }
      #quota-command-modal button {
        display: inline-flex; align-items: center; justify-content: center; gap: 5px;
        min-height: 32px; background: var(--bg-elevated); cursor: pointer; font-size: 12.5px; font-weight: 500;
      }
      #quota-command-modal button:hover { background: var(--bg-hover); border-color: var(--border-strong); }
      #quota-command-modal button:disabled { opacity: .55; cursor: default; }
      #quota-command-modal :focus-visible { outline: 2px solid var(--focus-ring, var(--accent)); outline-offset: 2px; }
      #quota-command-modal label {
        display: grid; align-content: start; gap: 5px; min-width: 0;
        font-size: 11.5px; font-weight: 500; color: var(--fg-dim);
      }
      #quota-command-modal label.qcc-check {
        display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--fg);
      }
      #quota-command-modal input[type="checkbox"] { width: 15px; height: 15px; padding: 0; accent-color: var(--accent); }
      #quota-command-modal textarea { resize: vertical; min-height: 68px; width: 100%; line-height: 1.5; }
      #quota-command-modal fieldset { border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
      #quota-command-modal fieldset legend { padding: 0 6px; font-size: 12px; color: var(--fg-dim); }
      #quota-command-modal progress {
        width: 100%; height: 7px; accent-color: var(--accent); appearance: none; -webkit-appearance: none;
        border: 0; border-radius: 999px; background: color-mix(in srgb, var(--fg) 10%, transparent); overflow: hidden;
      }
      #quota-command-modal progress::-webkit-progress-bar {
        background: color-mix(in srgb, var(--fg) 10%, transparent); border-radius: 999px;
      }
      #quota-command-modal progress::-webkit-progress-value { background: var(--accent); border-radius: 999px; transition: width 220ms ease; }
      #quota-command-modal progress[data-tone="warn"]::-webkit-progress-value { background: var(--warning); }
      #quota-command-modal progress[data-tone="high"]::-webkit-progress-value { background: var(--error); }
      #quota-command-modal pre {
        padding: 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--bg-input);
        white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; font-size: 12px;
      }
      .qcc-header { background: var(--bg-elevated); border-bottom: 1px solid var(--border); padding: 16px 20px 12px; }
      .qcc-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
      .qcc-between { justify-content: space-between; }
      .qcc-suite-bar {
        display: flex; gap: 6px; flex-wrap: wrap; align-items: center;
        margin-top: 10px; padding: 6px 10px; border: 1px solid var(--border);
        border-radius: 10px; background: var(--bg-input);
      }
      .qcc-suite-label { font-size: 11px; color: var(--fg-dim); margin-inline-end: 2px; }
      .qcc-suite-current {
        padding: 4px 10px; border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border));
        border-radius: 7px; background: var(--bg-elevated); color: var(--accent); font-size: 12px; font-weight: 600;
      }
      #quota-command-modal .qcc-suite-bar button { min-height: 28px; padding: 4px 10px; font-size: 12px; }
      .qcc-tabs {
        display: inline-flex; gap: 3px; flex-wrap: wrap; align-items: center;
        margin-top: 12px; padding: 3px; border-radius: 10px; background: var(--bg-input);
        border: 1px solid var(--border);
      }
      #quota-command-modal .qcc-tabs button {
        min-height: 30px; padding: 5px 12px; border: 1px solid transparent; border-radius: 7px;
        background: transparent; color: var(--fg-dim); font-size: 12.5px;
      }
      #quota-command-modal .qcc-tabs button:hover { color: var(--fg-strong); background: color-mix(in srgb, var(--fg) 5%, transparent); }
      #quota-command-modal .qcc-tabs [aria-selected="true"] {
        background: var(--bg-elevated); color: var(--fg-strong); border-color: var(--border);
        font-weight: 600; box-shadow: 0 1px 3px light-dark(rgba(15, 23, 42, 0.08), rgba(0, 0, 0, 0.35));
      }
      #quota-command-modal .qcc-primary {
        background: var(--accent); color: var(--on-accent, #fff); border-color: var(--accent); font-weight: 600;
      }
      #quota-command-modal .qcc-primary:hover { filter: brightness(1.06); background: var(--accent); border-color: var(--accent); }
      #quota-command-modal .qcc-flush {
        color: var(--warning); border-color: color-mix(in srgb, var(--warning) 45%, var(--border));
        background: color-mix(in srgb, var(--warning) 9%, var(--bg-elevated)); font-weight: 600;
      }
      #quota-command-modal .qcc-flush:hover {
        background: color-mix(in srgb, var(--warning) 16%, var(--bg-elevated)); border-color: var(--warning);
      }
      #quota-command-modal .qcc-restore {
        color: var(--success); border-color: color-mix(in srgb, var(--success) 45%, var(--border));
        background: color-mix(in srgb, var(--success) 10%, var(--bg-elevated)); font-weight: 600;
      }
      #qcc-status { padding: 8px 20px; border-bottom: 1px solid var(--border); color: var(--fg-dim); font-size: 12.5px; }
      #qcc-status[data-level="error"] { color: var(--error); }
      #qcc-status[data-level="success"] { color: var(--success); }
      .qcc-body { flex: 1; min-height: 0; overflow: auto; padding: 18px 20px 24px; }
      .qcc-stack { display: grid; gap: 14px; align-content: start; min-width: 0; }
      .qcc-grid { display: grid; gap: 14px; grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: start; }
      .qcc-kpis { display: grid; gap: 12px; grid-template-columns: repeat(4, minmax(0, 1fr)); }
      .qcc-card {
        display: flex; flex-direction: column; gap: 11px; min-width: 0; overflow-wrap: anywhere;
        padding: 16px 18px; background: var(--bg-elevated); border: 1px solid var(--border);
        border-radius: 12px; box-shadow: 0 1px 2px light-dark(rgba(15, 23, 42, 0.04), rgba(0, 0, 0, 0.2));
      }
      .qcc-kpis .qcc-card { padding: 13px 15px; gap: 6px; }
      .qcc-kpis .qcc-muted { font-size: 11.5px; }
      .qcc-kpis strong { font-size: 20px; font-weight: 700; font-variant-numeric: tabular-nums; letter-spacing: -0.02em; }
      .qcc-urgent { border-inline-start: 3px solid var(--warning); }
      .qcc-dispatch { border-inline-start: 3px solid var(--accent); }
      .qcc-muted { color: var(--fg-dim); }
      .qcc-desc { font-size: 12px; line-height: 1.5; color: var(--fg-dim); min-height: 36px; }
      .qcc-pool-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
      .qcc-pool-title-wrap { display: grid; gap: 4px; min-width: 0; }
      .qcc-pool-meta { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 11.5px; color: var(--fg-dim); }
      .qcc-badge {
        display: inline-flex; align-items: center; gap: 4px;
        border: 1px solid var(--border); border-radius: 999px;
        background: var(--bg-input); color: var(--fg-dim);
        padding: 2px 8px; font-size: 11px; font-weight: 500; white-space: nowrap;
      }
      .qcc-badge[data-tone="priority"] {
        border-color: color-mix(in srgb, var(--accent) 35%, var(--border));
        background: color-mix(in srgb, var(--accent) 10%, var(--bg-input));
        color: var(--accent); font-weight: 600;
      }
      .qcc-badge[data-tone="safe"] {
        border-color: color-mix(in srgb, var(--success) 35%, var(--border));
        background: color-mix(in srgb, var(--success) 11%, var(--bg-input));
        color: var(--success); font-weight: 600;
      }
      .qcc-badge[data-tone="granted"] {
        border-color: color-mix(in srgb, var(--accent) 35%, var(--border));
        background: color-mix(in srgb, var(--accent) 11%, var(--bg-input));
        color: var(--accent); font-weight: 600;
      }
      .qcc-badge[data-tone="warn"] {
        border-color: color-mix(in srgb, var(--warning) 45%, var(--border));
        background: color-mix(in srgb, var(--warning) 13%, var(--bg-input));
        color: var(--warning); font-weight: 600;
      }
      .qcc-meter {
        display: grid; align-content: space-between; gap: 8px; min-height: 108px;
        padding: 12px 14px; border-radius: 10px;
        background: var(--bg-input); border: 1px solid color-mix(in srgb, var(--border) 80%, transparent);
      }
      .qcc-meter-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; }
      .qcc-meter-main { font-size: 16px; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--fg-strong); }
      .qcc-meter-sub { font-size: 12px; font-variant-numeric: tabular-nums; color: var(--fg-dim); }
      .qcc-meter-foot {
        display: grid; gap: 3px; padding-top: 8px;
        border-top: 1px solid color-mix(in srgb, var(--border) 65%, transparent);
        font-size: 11.5px; font-variant-numeric: tabular-nums; color: var(--fg-dim);
      }
      .qcc-meter-live { color: var(--fg); font-weight: 500; }
      .qcc-policy-fold {
        border: 1px solid var(--border); border-radius: 10px; background: var(--bg);
        overflow: hidden;
      }
      .qcc-policy-fold > summary {
        display: flex; align-items: center; justify-content: space-between; gap: 8px;
        list-style: none; padding: 8px 12px; cursor: pointer;
        font-size: 12px; color: var(--fg); user-select: none;
        transition: background 120ms ease;
      }
      .qcc-policy-fold > summary::-webkit-details-marker { display: none; }
      .qcc-policy-fold > summary:hover { background: var(--bg-hover); }
      .qcc-policy-summary { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
      .qcc-policy-chip {
        padding: 1px 7px; border-radius: 6px; background: var(--bg-input);
        color: var(--fg-dim); font-size: 11px; font-variant-numeric: tabular-nums;
      }
      .qcc-policy-toggle {
        flex: none; font-size: 11.5px; color: var(--fg-dim); display: inline-flex; align-items: center; gap: 4px;
      }
      .qcc-policy-toggle::after { content: "›"; font-size: 14px; line-height: 1; transition: transform 140ms ease; }
      .qcc-policy-fold[open] > summary { border-bottom: 1px solid var(--border); background: var(--bg-input); }
      .qcc-policy-fold[open] .qcc-policy-toggle::after { transform: rotate(90deg); }
      .qcc-policy-fold > form { padding: 12px; }
      .qcc-card-footer {
        display: flex; gap: 8px; flex-wrap: wrap; align-items: center;
        margin-top: auto; padding-top: 10px; border-top: 1px solid var(--border);
      }
      .qcc-fields {
        display: grid; gap: 10px 12px; align-items: end;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 155px), 1fr));
      }
      .qcc-fields-wide {
        display: grid; gap: 12px 16px; align-items: end;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
      }
      .qcc-form-section {
        border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px;
        background: var(--bg); display: grid; gap: 12px; margin: 0; min-width: 0;
      }
      .qcc-form-section-head {
        display: flex; align-items: baseline; justify-content: space-between; gap: 8px; flex-wrap: wrap;
      }
      .qcc-form-section-title { font-size: 13px; font-weight: 600; color: var(--fg-strong); margin: 0; }
      .qcc-form-section-hint { font-size: 11.5px; color: var(--fg-dim); }
      .qcc-checks-bar {
        display: flex; flex-wrap: wrap; gap: 10px 20px; align-items: center;
        padding: 10px 12px; border-radius: 8px; background: var(--bg-input);
      }
      .qcc-policy-fold .qcc-fields { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .qcc-form-actions {
        grid-column: 1 / -1; display: flex; justify-content: flex-end; gap: 8px;
        padding-top: 4px;
      }
      .qcc-span { grid-column: 1 / -1; }
      .qcc-table { overflow: auto; }
      .qcc-table table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
      .qcc-table :is(th,td) { padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: start; }
      .qcc-table th { color: var(--fg-dim); font-weight: 600; font-size: 11.5px; }
      .qcc-results { list-style: none; margin: 0; padding: 0; display: grid; gap: 7px; }
      #quota-command-modal .qcc-results button { display: block; width: 100%; text-align: start; overflow-wrap: anywhere; }
      .qcc-reader pre, .qcc-dispatch pre { max-height: 360px; overflow: auto; }
      .qcc-md { max-height: 440px; overflow: auto; font-size: 12.5px; line-height: 1.6; padding: 10px 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--bg-input); }
      .qcc-md table { width: max-content; min-width: 100%; border-collapse: collapse; }
      #quota-command-modal summary { cursor: pointer; color: var(--fg-strong); }
      #quota-command-modal details:not(.qcc-policy-fold)[open] summary { margin-bottom: 10px; }
      @container qcc (max-width: 760px) {
        .qcc-grid { grid-template-columns: minmax(0, 1fr); }
        .qcc-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      }
    `;
    document.head.appendChild(style);
  }

  function poolCard(pool) {
    const live = pool.live || {};
    const known = Number.isFinite(pool.effective_used_pct);
    const isMiniMax = pool.id === 'minimax_5h';
    const nightlyEnabled = live.nightly_ingest_enabled !== false;
    const nightlyWindow = live.nightly_ingest_window || (nightlyEnabled ? '19:00–23:59' : '已关闭');
    const nightlyMax = live.nightly_ingest_max_papers ?? 24;
    const nightly = live.nightly_ingest || null;
    const reportPath = typeof nightly?.report_path === 'string' ? nightly.report_path.trim() : '';
    const isAntigravity = pool.id.startsWith('antigravity_');
    const rawStatus = pool.mode === 'flush' ? 'FLUSH 清仓中' : live.phase
      || (pool.mode === 'granted' ? '定量态' : '保护态');
    const status = rawStatus === 'WAITING_OFF_PEAK' ? '🌙 闲时待机' : rawStatus;
    const statusTone = (pool.mode === 'flush' || /WAIT|LIMIT|EXHAUST/i.test(String(rawStatus))) ? (rawStatus === 'WAITING_OFF_PEAK' ? 'granted' : 'warn')
      : pool.mode === 'granted' ? 'granted' : 'safe';
    const offPeakOnly = live.minimax_off_peak_only !== false;
    const activeWindowLabel = live.minimax_active_hours || (offPeakOnly ? '23:00–20:00' : '全天不限（含 20:00–23:00 高峰 1×）');
    const showOffPeakLine = isMiniMax && (live.minimax_active_hours !== undefined || live.minimax_off_peak_only !== undefined);
    const offPeakNote = !offPeakOnly
      ? '⚡ 运行时段：全天不限（含 20:00–23:00 高峰 1×）'
      : live.phase === 'WAITING_OFF_PEAK'
        ? `🌙 错峰窗口：${activeWindowLabel}（当前蓄力避峰 · 零探测待机${live.next_active_at ? ` · 下次恢复 ${formatResetAt(live.next_active_at)}` : ''}）`
        : live.minimax_in_off_peak
          ? `🌙 错峰窗口：${activeWindowLabel}（当前 23:00–09:00 闲时 2× 生效中）`
          : `🌙 错峰窗口：${activeWindowLabel}（当前白天 1× 运行 · 20:00–23:00 自动留给 23:00 2×）`;
    const priorityTone = pool.priority_label === 'P0' ? 'priority' : '';
    const barTone = known ? (pool.effective_used_pct >= 85 ? 'high' : pool.effective_used_pct >= 65 ? 'warn' : '') : '';
    const reset = live.next_reset_at || pool.next_reset_at || pool.manual_reset_at;
    return `<article class="qcc-card${pool.urgent_expiring ? ' qcc-urgent' : ''}" ${dataAttr('pool', pool.id)}>
      <div class="qcc-pool-head">
        <div class="qcc-pool-title-wrap">
          <h3>${escapeHtml(pool.name)}</h3>
          <div class="qcc-pool-meta"><span>${escapeHtml(pool.cycle_label)}</span>${badge(pool.role_label)}${pool.urgent_expiring ? badge('临近重置', 'warn') : ''}</div>
        </div>
        <div class="qcc-row">${badge(pool.priority_label, priorityTone)}${badge(status, statusTone)}</div>
      </div>
      <p class="qcc-desc" title="${escapeHtml(pool.model_hint)}">${escapeHtml(pool.role_description)}</p>
      <div class="qcc-meter">
        ${known ? `<div class="qcc-meter-top"><strong class="qcc-meter-main">已用 ${metric(pool.effective_used_pct, '%')}</strong>
          <span class="qcc-meter-sub">剩余 ${metric(pool.effective_remaining_pct, '%')} · 后台可用 ${metric(pool.background_allowed_pct, '%')}</span></div>
          <progress aria-label="已用配额" max="100" value="${escapeHtml(pool.effective_used_pct)}"${barTone ? ` data-tone="${barTone}"` : ''}></progress>`
          : `<div class="qcc-meter-top"><strong class="qcc-meter-main">待校准</strong>
          <span class="qcc-meter-sub">展开下方策略可手动校准</span></div>`}
        <div class="qcc-meter-foot">
          <p title="${escapeHtml(reset || '')}">重置 ${escapeHtml(formatResetAt(reset))} <span data-qcc-reset></span></p>
          ${isMiniMax ? `<p class="qcc-meter-live">本窗口 ${metric(live.window_total_tokens)} Token · 缓存命中 ${metric(live.cache_hit_rate_pct, '%')}</p>
            ${showOffPeakLine ? `<p class="qcc-meter-live">${escapeHtml(offPeakNote)}</p>` : ''}
            <p class="qcc-meter-live">🌙 夜间新论文专窗：${escapeHtml(nightlyWindow)}${nightlyEnabled ? `（每晚最多 ${metric(nightlyMax)} 篇）` : ''}${live.nightly_ingest_running ? ' · 拉取中' : ''}${live.paper_scoring_enabled === true && Number.isFinite(live.paper_scoring_min_score)
              ? ` · AI 门槛 ≥ ${metric(live.paper_scoring_min_score)} 分${live.paper_scoring_judges_count > 1
                ? `（${metric(live.paper_scoring_judges_count)} 模型评审团）` : ''}` : ''}</p>
            ${nightly?.last_ingest_date ? `<p class="qcc-meter-live">最近入库 ${escapeHtml(nightly.last_ingest_date)} · 新增 ${metric(nightly.ingested_count)} 篇（全文 ${metric(nightly.fulltext_count)} 篇）${nightly.rejected_count > 0
              ? ` · 拦截低分 ${metric(nightly.rejected_count)} 篇` : ''}</p>` : ''}` : ''}
          ${isAntigravity ? `<p class="qcc-meter-live">近 7 天 ${metric(live.calls_7d)} 次调用 · ${metric(live.tokens_7d)} Token</p>` : ''}
        </div>
      </div>
      <details class="qcc-policy-fold">
        <summary>
          <span class="qcc-policy-summary">
            <span>策略</span>
            <span class="qcc-policy-chip">${escapeHtml(modeLabel(pool.mode))}</span>
            <span class="qcc-policy-chip">保留 ${metric(pool.user_reserve_pct, '%')}</span>
            <span class="qcc-policy-chip">授权 ${metric(pool.grant_budget_pct, '%')}</span>
          </span>
          <span class="qcc-policy-toggle">调整</span>
        </summary>
        <form class="qcc-fields" ${dataAttr('form', 'pool')} ${dataAttr('id', pool.id)}>
          ${select('策略模式', 'mode', MODES, pool.mode)}
          ${percent('个人保留 %', 'user_reserve_pct', pool.user_reserve_pct, true)}
          ${percent('定量授权 %', 'grant_budget_pct', pool.grant_budget_pct, true)}
          ${field('授权 Token（可选）', 'grant_tokens', pool.grant_tokens, 'type="number" min="1" step="1" placeholder="不限"')}
          ${field('重置前提醒（分钟）', 'auto_flush_before_reset_min', pool.auto_flush_before_reset_min, 'type="number" min="0" max="1440" step="1" required')}
          ${isAntigravity ? percent('手动校准已用 %', 'manual_used_pct', pool.manual_used_pct)
            + field('手动重置时间（ISO 8601）', 'manual_reset_at', pool.manual_reset_at, 'placeholder="2026-12-03T00:00:00+08:00"') : ''}
          ${field('备注', 'notes', pool.notes, 'placeholder="添加备注…"')}
          <div class="qcc-form-actions">${submit('保存策略', 'save-pool', `class="qcc-primary" ${dataAttr('save-pool', pool.id)}`)}</div>
        </form>
      </details>
      <div class="qcc-card-footer">
        ${pool.mode === 'flush' ? button('🛡️ 恢复保护态', 'restore', `class="qcc-restore" ${dataAttr('restore', pool.id)}`)
          : button('🔥 剩余全清仓', 'flush', `class="qcc-flush" ${dataAttr('flush', pool.id)}`)}
        ${isMiniMax ? (live.running
          ? button('⏹ 停止守护', 'minimax', dataAttr('minimax', 'stop'))
          : button('▶ 启动 12路 max_yield', 'minimax', dataAttr('minimax', 'start'))) : ''}
        ${isMiniMax ? button(live.nightly_ingest_running ? '⏳ 新论文拉取中' : '📥 立即拉取新论文',
          'nightly-ingest', live.nightly_ingest_running ? 'disabled' : '') : ''}
        ${isMiniMax && reportPath ? button('📄 查看入库报告', 'open-doc', dataAttr('path', reportPath)) : ''}
      </div>
    </article>`;
  }

  function projectProgressSection(data) {
    const progress = data?.project_progress;
    const items = list(progress?.projects);
    const divergent = progress?.divergent || null;
    if (!items.length && !divergent?.total_docs) return '';
    return `<section class="qcc-card" id="qcc-project-progress">
      <div class="qcc-row qcc-between">
        <div>
          <h3>🎯 活跃课题 MiniMax 推进与新课题发散</h3>
          <p class="qcc-muted">主线优先推进活跃课题深度档案与夜间抢先预警；主线清空后自动进入新课题发散推荐（#4 全库兜底默认关闭）。</p>
        </div>
        <div class="qcc-row">
          ${button('💡 查看新课题发散 (' + metric(divergent?.total_docs ?? 0) + ')', 'browse-track', dataAttr('track', 'divergent_ideation'))}
          ${button('📂 浏览全部产出', 'browse-track', dataAttr('track', ''))}
        </div>
      </div>
      ${items.length ? `<div class="qcc-grid">${items.map(item => `
        <article class="qcc-card" ${dataAttr('progress-project', item.project_id)}>
          <div class="qcc-row qcc-between">
            <h4>${escapeHtml(item.title)}</h4>
            ${item.stage ? badge(item.stage) : ''}
          </div>
          <p class="qcc-muted">论文 ${metric(item.papers_total)} 篇（精读 ${metric(item.deep_dive_count)} · 四段 ${metric(item.four_part_count)}） · 30 视角档案 ${metric(item.mega_dossier_count)} 份 · 夜间简报 ${metric(item.nightly_brief_count)} 份</p>
          ${item.latest_exec_brief?.excerpt ? `<p class="qcc-desc"><strong>最新简报：</strong>${escapeHtml(item.latest_exec_brief.excerpt)}</p>` : ''}
          <div class="qcc-row">
            ${item.latest_exec_brief?.rel_path ? button('📄 最新执行简报', 'open-doc', dataAttr('path', item.latest_exec_brief.rel_path)) : ''}
            ${item.latest_scoop_alert?.rel_path ? button('⚠️ 抢先预警', 'open-doc', dataAttr('path', item.latest_scoop_alert.rel_path)) : ''}
            ${button('📂 浏览本课题产出', 'browse-project', dataAttr('project', item.project_id))}
          </div>
        </article>`).join('')}</div>` : ''}
      ${list(divergent?.recent).length ? `<div class="qcc-stack">
        <h4>💡 最新发散新课题产出</h4>
        <ul class="qcc-results">${list(divergent.recent).slice(0, 4).map(doc => `
          <li><button type="button" data-qcc-action="open-doc" ${dataAttr('path', doc.rel_path)}>
            <strong>${escapeHtml(doc.title || doc.rel_path)}</strong>
            ${doc.excerpt ? `<br><span class="qcc-muted">${escapeHtml(doc.excerpt)}</span>` : ''}
          </button></li>`).join('')}</ul>
      </div>` : ''}
    </section>`;
  }

  function poolsView(data) {
    const pools = list(data.pools);
    const mini = pools.find(pool => pool.id === 'minimax_5h')?.live || {};
    const kpis = [
      ['活跃池', metric(pools.filter(pool => pool.live?.running || pool.live?.available).length)],
      ['紧迫清仓提醒', metric(pools.filter(pool => pool.urgent_expiring).length)],
      ['MiniMax 累计真实 Token · 缓存命中', `${metric(mini.lifetime_total_tokens)} · ${metric(mini.cache_hit_rate_pct, '%')}`],
      ['知识库已索引文档', metric(data.knowledge_summary?.total_docs)],
    ];
    const plan = list(data.allocation_plan);
    return `<div class="qcc-kpis">${kpis.map(([label, value]) =>
      `<div class="qcc-card"><span class="qcc-muted">${label}</span><strong>${value}</strong></div>`).join('')}</div>
      <section id="qcc-dispatch" class="qcc-card qcc-dispatch" hidden aria-label="清仓调度方案"></section>
      ${projectProgressSection(data)}
      <div class="qcc-grid">${pools.map(poolCard).join('') || empty('暂无配额池。')}</div>
      <section class="qcc-card qcc-table"><h3>EDF 调度建议</h3>
        ${plan.length ? `<table><thead><tr><th>池</th><th>后台可用</th><th>排队</th><th>建议</th><th>原因</th></tr></thead>
        <tbody>${plan.map(row => `<tr><th scope="row">${escapeHtml(row.name || poolName(data, row.pool_id))}</th>
          <td>${metric(row.available_bg_pct, '%')}</td><td>${metric(row.queued_tasks_count)}</td>
          <td>${escapeHtml(row.action)}</td><td>${escapeHtml(row.reason)}</td></tr>`).join('')}</tbody></table>` : empty('暂无调度建议。')}
      </section>`;
  }

  function rubricSection(state) {
    const rubric = state.rubric;
    const judges = list(rubric?.judges);
    const numberField = (label, name, value, min, max, step) =>
      field(label, name, value, `type="number" min="${min}" max="${max}" step="${step}" required`);
    return `<h3>新论文 AI 精打分模版（维度权重 + 提示词模版）</h3>
      <p class="qcc-muted">每晚 5h 专窗先做关键词初筛，再用此模版由多模型评审团（默认 MiniMax-M3.1-Flash）批量打分，达标才下载全文写入 papers.db。</p>
      ${rubric ? `
        ${state.rubricPresets.length ? `<div class="qcc-row">${state.rubricPresets.map(preset =>
          button(escapeHtml(preset.label), 'rubric-preset', `${dataAttr('preset', preset.id)} ${preset.id === rubric.preset_id ? 'class="qcc-primary"' : ''}`)).join('')}</div>` : ''}
        <form class="qcc-stack" data-qcc-form="rubric">
          <div class="qcc-row">
            ${checkbox('开启 LLM 语义精打分', 'enabled', rubric.enabled)}
            ${checkbox('LLM 不可用时降级关键词初筛', 'fallback_on_llm_error', rubric.fallback_on_llm_error)}
          </div>
          <div class="qcc-fields">
            ${numberField('入库最低分门槛（0-10）', 'min_ingest_score', rubric.min_ingest_score, 0, 10, 0.5)}
            ${numberField('每批打分篇数（1-20）', 'batch_size', rubric.batch_size, 1, 20, 1)}
            ${numberField('S 必读线', 'grade_s', rubric.grade_thresholds?.S, 1, 10, 0.5)}
            ${numberField('A 推荐线', 'grade_a', rubric.grade_thresholds?.A, 0.5, 9.5, 0.5)}
            ${numberField('B 备查线', 'grade_b', rubric.grade_thresholds?.B, 0.5, 9, 0.5)}
          </div>
          ${judges.length ? `<fieldset class="qcc-stack"><legend>多模型评审团（消除单模型偏见，并行打分）</legend>
            <div class="qcc-fields">
              ${select('聚合算法', 'aggregation', [
                ['weighted_mean', '加权平均'], ['median', '中位数（抗极值）'],
                ['trimmed_mean', '去极值均值（≥3 模型）'], ['conservative_min', '保守取低分'],
              ], rubric.aggregation || 'weighted_mean')}
              ${numberField('最少有效评委数（法定人数）', 'min_judges_quorum', rubric.min_judges_quorum ?? 1, 1, 6, 1)}
              ${numberField('分歧告警阈值（分差 ≥）', 'disagreement_threshold', rubric.disagreement_threshold ?? 2.0, 0.5, 10, 0.5)}
            </div>
            ${judges.map(judge => {
              const avail = state.availableProviders?.[judge.provider];
              const id = escapeHtml(judge.id);
              return `<div ${dataAttr('judge-row', judge.id)}>
                <div class="qcc-row">
                  ${checkbox(judge.label, 'judge_enabled_' + id, Boolean(judge.enabled))}
                  ${badge(judge.provider)}
                  ${avail === true ? badge('已就绪', 'safe') : avail === false ? badge('未安装') : ''}
                </div>
                <div class="qcc-fields">
                  ${field('模型标识（空则用默认）', 'judge_model_' + id, judge.model || '', 'placeholder="CLI 默认模型"')}
                  ${numberField('评委权重', 'judge_weight_' + id, judge.weight ?? 1.0, 0.1, 10, 0.1)}
                </div>
              </div>`;
            }).join('')}
          </fieldset>` : ''}
          <fieldset><legend>评分维度与权重（保存时自动按比例归一化）</legend>
            ${list(rubric.dimensions).map(dim => `<div class="qcc-fields" ${dataAttr('dim-row', dim.key)}>
              ${field('维度名称', 'dim_label_' + dim.key, dim.label)}
              ${numberField('权重', 'dim_weight_' + dim.key, dim.weight, 0.05, 10, 0.05)}
              <label class="qcc-span">评判标准<textarea name="dim_criteria_${escapeHtml(dim.key)}">${escapeHtml(dim.criteria)}</textarea></label>
            </div>`).join('')}
          </fieldset>
          <details><summary>自定义提示词模版与偏好补充（支持占位符）</summary>
            <div class="qcc-stack">
              <label>补充打分偏好（可选）<textarea name="custom_instructions">${escapeHtml(rubric.custom_instructions)}</textarea></label>
              <label>提示词模版（须保留 {{papers_json}}，可用 {{dimensions_spec}} {{grade_rules}} {{custom_instructions}} {{project_context}}）<textarea name="prompt_template" rows="8">${escapeHtml(rubric.prompt_template)}</textarea></label>
            </div>
          </details>
          <div class="qcc-row">
            ${submit('保存打分模版', 'save-rubric', 'class="qcc-primary"')}
            ${button('👁 预览渲染后的 Prompt', 'preview-rubric')}
          </div>
          <pre id="qcc-rubric-preview" ${state.rubricPreview ? '' : 'hidden'}>${escapeHtml(state.rubricPreview)}</pre>
        </form>` : empty(state.rubricLoading ? '正在读取论文打分模版…' : '论文打分模版暂不可用，可刷新重试。')}`;
  }

  const CHARTER_FLAGS = [
    ['allow_codebase_audit', '代码库审计'], ['allow_four_part_backfill', '四件套回填'],
    ['allow_frontier_exploration', '新课题发散推荐（主线完成后自动发散）'], ['allow_ultra_dossiers', '全库兜底综述（#4 兜底池，默认关闭）'],
    ['allow_iterative_research', '方向多轮迭代深思（含跨域借鉴与热点迁移）'], ['allow_trending_web_radar', '定时联网抓取前沿热点概念'],
    ['nightly_ingest_enabled', '每日夜间 5h 专窗自动拉取并精读新论文'],
    ['minimax_off_peak_only', 'MiniMax 启用错峰时段门控（默认 23-19 避开 20:00–23:00 留给 23:00 2×；仅跑闲时可填 23-8）'],
  ];

  function tasksView(data, state) {
    const charter = data.charter || {};
    const allowed = list(charter.allowed_project_ids);
    const projects = list(data.projects).filter(project => project.status === 'active');
    return `<section class="qcc-card"><h3>边界宪章</h3>
      <form class="qcc-stack" data-qcc-form="charter">
        <fieldset><legend>允许的活跃研究项目</legend><div class="qcc-row">
          ${projects.map(project => checkbox(project.title, 'allowed_project_ids', allowed.includes(project.id), project.id)).join('')
            || empty('暂无活跃项目。')}
        </div></fieldset>
        <div class="qcc-row">${CHARTER_FLAGS.map(([key, label]) => checkbox(label, key, charter[key] ?? (key === 'nightly_ingest_enabled' || key === 'minimax_off_peak_only' || key === 'allow_iterative_research' || key === 'allow_trending_web_radar'))).join('')}</div>
        <div class="qcc-fields">
          ${field('MiniMax 运行小时（24h，23-19=避开20-23点，23-8=仅闲时）', 'minimax_active_hours', charter.minimax_active_hours ?? '23-19', 'pattern="([01]?[0-9]|2[0-3])-([01]?[0-9]|2[0-3])" placeholder="23-19" required')}
          ${field('夜间专窗时段（24h，如 19-23）', 'nightly_ingest_window', charter.nightly_ingest_window ?? '19-23', 'pattern="([01]?[0-9]|2[0-3])-([01]?[0-9]|2[0-3])" placeholder="19-23" required')}
          ${field('每晚最多拉取篇数', 'nightly_ingest_max_papers', charter.nightly_ingest_max_papers ?? 24, 'type="number" min="1" max="60" step="1" required')}
          ${percent('探索额度 %', 'exploration_ratio_pct', charter.exploration_ratio_pct, true)}
          ${field('当前研究重点', 'custom_focus', charter.custom_focus)}
          <label class="qcc-span">红线（每行一条）<textarea name="redlines">${escapeHtml(list(charter.redlines).join('\n'))}</textarea></label>
        </div>
        <div>${submit('保存边界宪章', 'save-charter', 'class="qcc-primary"')}</div>
      </form></section>
      <section class="qcc-card" id="qcc-rubric-slot">${rubricSection(state)}</section>
      <section class="qcc-card"><h3>新任务</h3>
        <form class="qcc-stack" data-qcc-form="task"><div class="qcc-fields">
          ${field('标题', 'title', '', 'maxlength="200" required')}
          ${select('层级', 'tier', TIERS, 'main')}
          ${select('项目', 'project_id', projectOptions(data), '')}
          ${select('配额池', 'assigned_pool', [['auto', '自动路由'], ...poolOptions(data)], 'auto')}
          ${select('优先级', 'priority', PRIORITIES.map(p => [p, p]), 'P1')}
          ${tokens()}
          ${field('任务说明（可选）', 'description')}
        </div><div class="qcc-row">${submit('+ 添加任务', 'add-task', 'class="qcc-primary"')}
          ${button('从审计导入 Top P0/P1', 'import-audit')}</div></form>
      </section>
      <div class="qcc-grid">${TIERS.map(([tier, label]) => `<section class="qcc-stack">
        <h3>${label}</h3><p class="qcc-muted">${tier === 'main' ? '优先执行' : '主线清空后自动消耗剩余额度'}</p>
        ${list(data.tasks).filter(task => task.tier === tier).map(task => taskCard(data, task)).join('') || empty('暂无任务。')}
      </section>`).join('')}</div>`;
  }

  function taskCard(data, task) {
    const status = {queued: '排队中', running: '进行中', review: '待审阅', done: '已完成', rejected: '已驳回'};
    return `<article class="qcc-card" ${dataAttr('task', task.id)}>
      <h4>${escapeHtml(task.title)}</h4>
      <div class="qcc-row">${badge(status[task.status] || task.status)}${badge(poolName(data, task.resolved_pool || task.assigned_pool))}
        ${badge(task.priority)}</div>
      ${task.description ? `<p>${escapeHtml(task.description)}</p>` : ''}
      ${task.result_summary ? `<p>${escapeHtml(task.result_summary)}</p>` : ''}
      ${task.deliverable_path ? empty(task.deliverable_path) : ''}
      <div class="qcc-row">
        ${task.status === 'queued' ? button('开始', 'task-status', dataAttr('task-status', 'running')) : ''}
        ${['queued', 'running', 'review'].includes(task.status) ? button('完成', 'task-status', dataAttr('task-status', 'done')) : ''}
        ${button('删除', 'delete-task')}
      </div>
    </article>`;
  }

  function proposalsView(data, state) {
    const states = {pending: '待决策', accepted: '已采纳', deferred: '已延后', rejected: '已驳回'};
    const filter = state?.proposalFilter || 'all';
    const allProposals = list(data.proposals);
    const projectMap = new Map(list(data.projects).map(p => [p.id, p.title]));
    const filtered = allProposals.filter(item => {
      if (filter === 'new_topic') return !item.project_id;
      if (filter === 'project') return Boolean(item.project_id);
      return true;
    });
    const newTopicCount = allProposals.filter(item => !item.project_id).length;
    const projectPropCount = allProposals.length - newTopicCount;
    return `<details class="qcc-card"><summary>+ 记录探索提案</summary>
      <form class="qcc-fields" data-qcc-form="proposal">
        ${field('标题', 'title', '', 'maxlength="200" required')}
        ${select('来源池', 'source_pool', poolOptions(data), '')}
        ${select('项目', 'project_id', projectOptions(data), '')}
        ${field('最小验证成本', 'min_verification_cost')}
        ${field('预期收益', 'expected_gain')}
        <label class="qcc-span">摘要<textarea name="summary"></textarea></label>
        ${submit('保存提案', 'add-proposal', 'class="qcc-primary"')}
      </form></details>
      <div class="qcc-row">
        ${[['all', `全部 (${allProposals.length})`], ['new_topic', `💡 新课题发散推荐 (${newTopicCount})`], ['project', `🎯 在研课题提案 (${projectPropCount})`]].map(([key, label]) =>
          button(label, 'proposal-filter', `${dataAttr('proposal-filter', key)}${filter === key ? ' class="qcc-primary"' : ''}`)).join('')}
      </div>
      ${filtered.map(proposal => `<article class="qcc-card" ${dataAttr('proposal', proposal.id)}>
        <div class="qcc-row qcc-between"><h3>${escapeHtml(proposal.title)}</h3>${badge(states[proposal.status] || proposal.status)}</div>
        <div class="qcc-row">${badge(poolName(data, proposal.source_pool))}${proposal.project_id
          ? badge('🎯 ' + (projectMap.get(proposal.project_id) || proposal.project_id))
          : badge('💡 新课题发散推荐', 'priority')}</div>
        <p>${escapeHtml(proposal.summary)}</p>
        <p>最小验证成本 ${escapeHtml(proposal.min_verification_cost || '—')} · 预期收益 ${escapeHtml(proposal.expected_gain || '—')}</p>
        ${list(proposal.evidence_paths).length ? `<ul class="qcc-results qcc-muted">${proposal.evidence_paths.map(path =>
          `<li><button type="button" data-qcc-action="open-doc" ${dataAttr('path', path)}>📄 ${escapeHtml(path)}</button></li>`).join('')}</ul>` : ''}
        ${proposal.decision_note ? empty(proposal.decision_note) : ''}
        ${proposal.promoted_task_id ? empty('主线任务 ' + proposal.promoted_task_id) : ''}
        ${['pending', 'deferred'].includes(proposal.status) ? `
          ${field('决策备注（可选）', 'decision_note', proposal.decision_note)}
          <div class="qcc-row">
            ${button('✅ 采纳并转主线任务', 'decide', 'class="qcc-primary" ' + dataAttr('decision', 'accepted'))}
            ${!proposal.project_id ? button('✨ 一键立项为新课题', 'create-project') : ''}
            ${proposal.status === 'pending' ? button('⏸ 延后', 'decide', dataAttr('decision', 'deferred')) : ''}
            ${button('✕ 驳回', 'decide', dataAttr('decision', 'rejected'))}
          </div>` : ''}
      </article>`).join('') || empty('当前筛选下暂无探索提案。')}`;
  }

  function knowledgeView(state) {
    return `<section class="qcc-card"><h3>知识索引与课题产出直览</h3>
      <form class="qcc-fields" data-qcc-form="search">
        ${field('全文关键词（留空直接浏览最新产出）', 'q', state.query.q, 'type="search" placeholder="留空浏览最新，或输入关键词全文检索…"')}
        <label>按课题筛选<select name="project_id" id="qcc-project-filter">${options([['', '全部课题'], ...(state.query.project_id ? [[state.query.project_id, state.query.project_id]] : [])], state.query.project_id)}</select></label>
        <label>资料类别<select name="track" id="qcc-track">${options([['', '全部'], ...(state.query.track ? [[state.query.track, trackLabel(state.query.track, state.overview)]] : [])], state.query.track)}</select></label>
        <div class="qcc-row">${submit('🔍 搜索 / 浏览', 'search', 'class="qcc-primary"')}
          ${button('🔄 增量同步索引', 'sync')}</div>
      </form></section>
      <div class="qcc-grid">
        <section class="qcc-card"><h3 id="qcc-results-title">最新产出 / 检索结果</h3><div id="qcc-results"></div></section>
        <section class="qcc-card qcc-reader"><h3>文档预览</h3><div id="qcc-reader"></div></section>
      </div>
      <section class="qcc-card">
        <div class="qcc-row qcc-between"><h3>代码审计榜</h3>
          ${select('严重级别', 'severity', [['', '全部'], ...SEVERITIES.map(p => [p, p])], state.severity)}</div>
        <p id="qcc-audit-summary" class="qcc-muted"></p>
        <div id="qcc-audit"></div>
      </section>`;
  }

  function renderKnowledgeSummary(state) {
    const track = find(state, '#qcc-track');
    if (!track) return;
    const selected = state.query.track || track.value;
    const summary = state.overview?.knowledge_summary;
    const byTrack = summary?.by_track || {};
    const tracks = Object.keys(byTrack);
    if (selected && !tracks.includes(selected)) tracks.push(selected);
    track.innerHTML = options([
      ['', '全部'],
      ...tracks.map(key => [key, `${trackLabel(key, state.overview)}${Number.isFinite(byTrack[key]) ? ` (${byTrack[key]})` : ''}`]),
    ], selected);
    track.value = selected;
    const projectFilter = find(state, '#qcc-project-filter');
    if (projectFilter) {
      const selectedProj = state.query.project_id || projectFilter.value;
      const projOpts = [['', '全部课题'], ...list(state.overview?.projects).map(p => [p.id, p.title])];
      if (selectedProj && !projOpts.some(([id]) => id === selectedProj)) projOpts.push([selectedProj, selectedProj]);
      projectFilter.innerHTML = options(projOpts, selectedProj);
      projectFilter.value = selectedProj;
    }
    find(state, '#qcc-audit-summary').textContent = summary?.indexed === false ? '本地索引尚未建立。'
      : summary ? ['去重问题 ' + metric(summary.deduplicated_audit_findings),
        ...SEVERITIES.map(p => p + ' ' + metric(summary.by_severity?.[p]))].join(' · ')
      : '';
  }

  function renderKnowledge(state) {
    renderSearchResults(state);
    renderReader(state);
    renderAudit(state);
  }

  function renderSearchResults(state) {
    const results = find(state, '#qcc-results');
    if (!results) return;
    const heading = find(state, '#qcc-results-title');
    if (heading) {
      heading.textContent = state.query.q
        ? `检索结果（${metric(state.results?.length ?? 0)} 条）`
        : `最新产出（共 ${metric(state.recentTotal ?? state.results?.length ?? 0)} 份）`;
    }
    results.innerHTML = state.results?.length ? `<ul class="qcc-results">${state.results.map(doc => `
      <li><button type="button" data-qcc-action="preview" ${dataAttr('path', doc.rel_path)}>
        <strong>${escapeHtml(doc.title || doc.rel_path)}</strong><br>
        <span class="qcc-muted">${escapeHtml(doc.track_label || trackLabel(doc.track, state.overview))} · ${escapeHtml(doc.rel_path)}</span>
        ${(doc.snippet || doc.excerpt) ? `<br><span>${escapeHtml(doc.snippet || doc.excerpt)}</span>` : ''}
      </button></li>`).join('')}</ul>`
      : empty(state.searchIndexed === false ? '本地索引尚未建立，请先同步。'
        : state.results ? '当前筛选下没有匹配文档。' : '正在读取最新本地产出…');
  }

  function renderReader(state) {
    const reader = find(state, '#qcc-reader');
    if (!reader) return;
    const doc = state.doc;
    reader.innerHTML = doc ? `<div class="qcc-stack">
      <strong>${escapeHtml(doc.title || state.docPath)}</strong>
      ${empty(doc.rel_path || state.docPath)}
      ${typeof window.Chat?.md === 'function'
        ? `<div class="qcc-md message-content">${window.Chat.md(doc.body || '')}</div>`
        : `<pre tabindex="0">${escapeHtml(doc.body)}</pre>`}
      </div>` : empty('选择检索结果打开文档。');
  }

  function renderAudit(state) {
    const audit = find(state, '#qcc-audit');
    if (!audit) return;
    audit.innerHTML = state.findings?.length ? `<ol class="qcc-results">${state.findings.map((finding, index) => `
      <li class="qcc-card"><div class="qcc-row">${badge(finding.severity)}
        <strong>${escapeHtml(finding.issue)}</strong></div>
        ${finding.impact ? `<p>${escapeHtml(finding.impact)}</p>` : ''}
        ${empty(finding.file_path)}
        <div>${button('→ 转 Codex 修复任务', 'audit-task', dataAttr('finding', index))}</div>
      </li>`).join('')}</ol>` : empty(state.auditIndexed === false ? '本地索引尚未建立，请先同步。'
        : state.findings ? '此范围暂无审计发现。' : '等待读取审计榜。');
  }

  const find = (state, selector) => state.modal.querySelector(selector);
  const active = state => session === state && !state.suspended;
  function dispatchText(plan) {
    const prompt = plan?.antigravity_prompt;
    const goal = prompt && !/^\/goal(?:\s|$)/.test(prompt) ? '/goal ' + prompt : prompt;
    return [plan?.dispatch_command, goal].filter(Boolean).join('\n\n');
  }

  function renderDispatch(state) {
    const drawer = find(state, '#qcc-dispatch');
    if (!drawer) return;
    const plan = state.lastDispatch;
    drawer.hidden = !plan && !state.flushing;
    drawer.innerHTML = '';
    if (state.flushing) {
      drawer.innerHTML = `<h3>清仓调度方案</h3>${empty('正在生成 ' + poolName(state.overview, state.flushing) + ' 的调度方案…')}`;
    } else if (plan) {
      const ordered = [...list(plan.selected_tasks)].sort((a, b) => Number(a?.tier === 'explore') - Number(b?.tier === 'explore'));
      const command = dispatchText(plan);
      drawer.innerHTML = `<h3>清仓调度方案 · ${escapeHtml(poolName(state.overview, plan.pool_id))}</h3>
        <p>Tier-1 ${metric(plan.tier1_count)} 项 · Tier-2 ${metric(plan.tier2_count)} 项</p>
        ${ordered.length ? `<ol>${ordered.map(task => `<li>${task?.tier ? badge(task.tier === 'main' ? 'Tier-1' : 'Tier-2') : ''}
          ${escapeHtml(task?.title ?? task?.id ?? task)}</li>`).join('')}</ol>` : empty('本次没有选中任务。')}
        ${command ? `<pre tabindex="0">${escapeHtml(command)}</pre>
          <div>${button('📋 复制调度指令', 'copy-dispatch')}</div>` : empty('本次没有返回调度指令。')}`;
    }
  }

  function updateCountdowns(state) {
    const elapsed = (Date.now() - state.loadedAt) / 1000;
    const pools = list(state.overview?.pools);
    for (const card of state.modal.querySelectorAll('[data-qcc-pool]')) {
      const pool = pools.find(item => item.id === card.dataset.qccPool);
      const live = pool?.live;
      const reset = Date.parse(live?.next_reset_at || pool?.next_reset_at || pool?.manual_reset_at);
      const secondsToReset = live?.seconds_to_reset ?? pool?.seconds_to_reset;
      const remaining = Number.isFinite(reset) ? (reset - Date.now()) / 1000
        : Number.isFinite(secondsToReset) ? secondsToReset - elapsed : null;
      const output = card.querySelector('[data-qcc-reset]');
      if (remaining == null) output.textContent = '';
      else if (remaining <= 0) output.textContent = '· 已到重置时间';
      else {
        const seconds = Math.ceil(remaining);
        const days = Math.floor(seconds / 86400);
        const hours = Math.floor((seconds % 86400) / 3600);
        const mins = Math.floor((seconds % 3600) / 60);
        if (days > 0) output.textContent = `· 约 ${days} 天 ${hours} 小时`;
        else if (hours > 0) output.textContent = `· ${hours} 小时 ${mins} 分`;
        else output.textContent = `· ${mins} 分 ${seconds % 60} 秒`;
      }
    }
  }

  const HARVEST_MODES = [['new_problem_first', '新问题实验方案优先→现有任务'], ['auto', '项目优先→自动发散'], ['project_only', '仅推进项目'], ['explore_only', '仅发散探索']];
  const HARVEST_TRANSPORTS = [['cli_session', 'CLI 会话亲和'], ['http_anthropic', 'Anthropic 双断点预热'], ['http_openai', 'OpenAI 前缀预热']];
  const HARVEST_PACING = [['rolling_harvest', '5h 滚动抢跑'], ['pre_reset_flush', '重置前清仓'], ['budget_capped_idle', '闲时预算帽'], ['dual_window_flush', '双层限额·周清仓不触5h']];
  const HARVEST_SESSION_MODES = [['new_thread', '新建独立推进对话（默认）'], ['reuse_project_thread', '复用课题推进对话'], ['append_session', '沿用指定已有对话（空闲时）']];
  const HARVEST_EFFORTS = [['', '沿用默认'], ['low', 'low（低）'], ['medium', 'medium（中）'], ['high', 'high（高）']];
  const HARVEST_POOLS = [['', '自动匹配'], ['minimax_5h', 'MiniMax 5h 池'], ['codex_weekly', 'Codex 周池'], ['antigravity_gemini', 'Antigravity Gemini'], ['antigravity_other', 'Antigravity Other'], ['custom', '自定义']];
  const HARVEST_PACING_REASONS = {
    weekly_flush_safe_single_window: '周临期单窗清仓（不触5h）',
    weekly_flush_multi_window: '周临期跨窗清仓（严守5h安全线）',
    weekly_pacing_wait: '等待周清仓窗口',
    five_hour_safety_cap: '已达5h安全帽·暂缓',
    weekly_budget_cap: '周额度已用尽',
    outside_active_hours: '非活跃时段·等待闲时 2× 窗口',
  };
  const harvestSessionButton = (run, label) => run.session_id
    ? button(label, 'harvester-open-session', dataAttr('session-id', run.session_id)) : '—';

  function harvestPacing(profile, preview) {
    if (profile.weekly_max_tokens == null && profile.max_tokens_per_window == null && !preview) return '';
    const parts = [
      '5h 上限 ' + (profile.max_tokens_per_window ?? '不限'),
      '周上限 ' + (profile.weekly_max_tokens ?? '不限'),
    ];
    if (preview) parts.push(
      '5h 安全余量 ' + (preview.five_hour_safe_remaining ?? '未知'),
      '周剩余 ' + (preview.weekly_remaining ?? '未知'),
      '预计所需 5h 窗数 ' + (preview.weekly_windows_needed ?? '未知'),
      '本轮 Tokens 上限 ' + (preview.run_token_cap ?? '不限'),
      preview.should_run ? '可运行' : '暂缓运行',
      HARVEST_PACING_REASONS[preview.reason] || preview.reason || '预测原因未知',
      preview.safe_from_5h_trip === true ? '不触 5h 限额' : '5h 安全状态未确认',
    );
    return '<p>' + parts.map(escapeHtml).join(' · ') + '</p>';
  }
  const harvestLabel = (items, id) => items.find(([key]) => key === id)?.[1] || id;

  function toDateTimeLocal(iso) {
    if (!iso || typeof iso !== 'string') return '';
    const m = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})/.exec(iso.trim());
    return m ? m[1] : '';
  }

  function normalizeIsoDateTime(raw) {
    const text = String(raw || '').trim();
    if (!text) return '';
    if (/(?:[Zz]|[+-]\d{2}:?\d{2})$/.test(text)) return text;
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(text)) {
      const offsetMin = -new Date().getTimezoneOffset();
      const sign = offsetMin >= 0 ? '+' : '-';
      const abs = Math.abs(offsetMin);
      const hh = String(Math.floor(abs / 60)).padStart(2, '0');
      const mm = String(abs % 60).padStart(2, '0');
      return (text.length === 16 ? text + ':00' : text) + sign + hh + ':' + mm;
    }
    return text;
  }

  function updateHarvesterGroups(form) {
    if (!form) return;
    const transport = value(form, 'transport') || 'cli_session';
    const pacing = value(form, 'pacing_mode') || 'rolling_harvest';
    const sessionMode = value(form, 'session_mode') || 'new_thread';
    const hasWeekly = value(form, 'weekly_max_tokens').trim() !== '' || value(form, 'weekly_reset_at').trim() !== '';
    const visible = {
      cli: transport === 'cli_session',
      http: transport !== 'cli_session',
      weekly: pacing === 'dual_window_flush' || hasWeekly,
      target_session: sessionMode === 'append_session',
    };
    for (const group of form.querySelectorAll('[data-qcc-harv-group]')) {
      group.hidden = !visible[group.dataset.qccHarvGroup];
    }
  }

  function fillHarvesterForm(form, profileId, profile) {
    if (!form) return;
    const defaults = {
      profile_id: '', name: '', transport: 'cli_session', cli_provider: 'minimax_code',
      base_url: '', api_key_source: 'none', api_key_env: '', model: '', effort: '', pool_id: '',
      pacing_mode: 'rolling_harvest', work_mode: 'auto', active_hours: '00-23',
      user_reserve_pct: 10, pre_reset_flush_minutes: 45, max_tokens_per_window: '',
      weekly_max_tokens: '', weekly_reset_at: '', weekly_flush_buffer_minutes: 60,
      session_mode: 'new_thread', target_session_id: '', allow_web_paper_search: true,
      workers: 4, cache_ttl_seconds: 270, max_units_per_run: 24,
      enabled: false, yield_on_user_activity: true,
    };
    const merged = profile ? {...defaults, ...profile, profile_id: profileId} : defaults;
    for (const key of ['profile_id', 'name', 'transport', 'cli_provider', 'base_url', 'api_key_source', 'api_key_env',
      'model', 'effort', 'pool_id', 'pacing_mode', 'work_mode', 'active_hours', 'user_reserve_pct', 'pre_reset_flush_minutes',
      'max_tokens_per_window', 'weekly_max_tokens', 'weekly_flush_buffer_minutes', 'session_mode',
      'target_session_id', 'workers', 'cache_ttl_seconds', 'max_units_per_run']) {
      const node = input(form, key);
      if (node) node.value = merged[key] == null ? '' : String(merged[key]);
    }
    const resetNode = input(form, 'weekly_reset_at');
    if (resetNode) resetNode.value = toDateTimeLocal(merged.weekly_reset_at);
    for (const key of ['allow_web_paper_search', 'enabled', 'yield_on_user_activity']) {
      const node = input(form, key);
      if (node) node.checked = Boolean(merged[key]);
    }
    updateHarvesterGroups(form);
  }

  function harvesterView(state) {
    const data = state.harvester || {};
    const stats = data.stats || {};
    const plan = state.harvesterPreview;
    const profiles = data.profiles || {};
    const editOptions = [['', '＋ 新建档案'], ...Object.entries(profiles).map(([id, p]) => [id, `${id} · ${p.name || id}`])];
    const cards = [
      ['运行中档案', list(data.running).length], ['累计缓存命中率', metric(stats.cache_hit_rate_pct, '%')],
      ['累计消耗 Tokens', metric(stats.total_tokens)], ['累计交付物 / 生成提案', `${metric(stats.deliverables_written)} / ${metric(stats.proposals_created)}`],
      ['探索墓地去重条数', metric(data.graveyard_count)], ['交互让路', data.user_active ? '前台活跃·自动让路' : '空闲可调度'],
    ];
    return `<div class="qcc-stack"><div class="qcc-kpis">${cards.map(([label, text]) =>
      `<article class="qcc-card"><span>${label}</span><strong>${text}</strong></article>`).join('')}</div>
      <section class="qcc-grid">${Object.entries(profiles).map(([id, profile]) => {
        const current = data.states?.[id] || {};
        const running = list(data.running).some(item => (typeof item === 'string' ? item : item?.profile_id) === id);
        return `<article class="qcc-card" ${dataAttr('harvester-profile', id)}><h3>${escapeHtml(profile.name)}</h3>
          <div class="qcc-row">${badge(running ? '运行中' : current.phase || 'IDLE')}${badge(harvestLabel(HARVEST_TRANSPORTS, profile.transport))}
          ${badge(harvestLabel(HARVEST_PACING, profile.pacing_mode))}${badge(harvestLabel(HARVEST_MODES, profile.work_mode))}${profile.model ? badge(profile.model) : ''}${profile.effort ? badge('effort: ' + profile.effort) : ''}${profile.active_hours && profile.active_hours !== '00-23' ? badge('🌙 时段 ' + profile.active_hours) : ''}</div>
          <p>当前窗口 ${metric(current.stats?.cache_hit_rate_pct, '%')} · ${metric(current.stats?.total_tokens)} Tokens</p>
          ${harvestPacing(profile, data.pacing_preview?.[id])}
          ${current.last_error ? `<p>${escapeHtml(current.last_error)}</p>` : ''}
          <div class="qcc-row">${[['预览计划', 'preview'], ['单轮试跑', 'run-once'], ['开启常驻', 'start'], ['停止', 'stop'],
            [profile.enabled ? '暂停定时' : '启用定时', 'toggle'], ...(id === 'minimax_code' ? [] : [['删除', 'delete']])]
            .map(([label, action]) => button(label, 'harvester-' + action)).join('')}</div></article>`;
      }).join('') || empty('暂无 API 提供商档案。')}</section>
      <section class="qcc-card" id="qcc-harvester-preview"><h3>自治计划预览</h3>${plan ? `
        <p>命中层级 ${escapeHtml(plan.effective_tier)} · ${escapeHtml(plan.reason)}</p>
        <p>缓存包 ${list(plan.packs).length} · 字符规模 ${escapeHtml(JSON.stringify(plan.pack_sizes || []))} · 预计缓存复用单元 ${metric(plan.expected_cache_reuse_units)}</p>
        <pre>${escapeHtml(JSON.stringify({packs: plan.packs, units: plan.units}, null, 2))}</pre>` : empty('选择档案预览计划。')}</section>
      <section class="qcc-card">
        <div class="qcc-row qcc-between">
          <h3>添加 / 更新 API 提供商档案</h3>
          <label class="qcc-row" style="font-size:12px;color:var(--fg-dim);"><span>载入已有档案编辑</span>
            <select data-qcc-harvester-edit-picker style="width:auto;min-width:180px;">${editOptions.map(([val, text]) =>
              `<option value="${escapeHtml(val)}">${escapeHtml(text)}</option>`).join('')}</select>
          </label>
        </div>
        <form class="qcc-stack" id="qcc-harvester-form" data-qcc-form="harvester-profile">
          <div class="qcc-form-section">
            <div class="qcc-form-section-head">
              <h4 class="qcc-form-section-title">1. 基础与连接</h4>
              <span class="qcc-form-section-hint">编辑内置 MiniMax 请在上方选择 minimax_code，避免新建重复档案</span>
            </div>
            <div class="qcc-fields-wide">
              ${field('档案 ID', 'profile_id', '', 'required placeholder="如 minimax_code / claude_work"')}
              ${field('名称', 'name', '', 'required placeholder="如 MiniMax 5h / Claude Max"')}
              ${select('传输协议', 'transport', HARVEST_TRANSPORTS, 'cli_session')}
              ${field('模型', 'model', '', 'placeholder="如 minimax/MiniMax-M3.1-Flash"')}
            </div>
            <div class="qcc-fields-wide" data-qcc-harv-group="cli">
              ${field('CLI 提供商', 'cli_provider', 'minimax_code')}
              ${select('思考强度', 'effort', HARVEST_EFFORTS, '')}
              ${select('关联配额池', 'pool_id', HARVEST_POOLS, '')}
            </div>
            <div class="qcc-fields-wide" data-qcc-harv-group="http" hidden>
              ${field('API 地址', 'base_url', '', 'placeholder="https://api.example.com/v1"')}
              ${select('凭证来源', 'api_key_source', [['none', '无'], ['app_config', '应用配置'], ['env', '环境变量']], 'none')}
              ${field('密钥环境变量名', 'api_key_env', '', 'placeholder="如 ANTHROPIC_API_KEY"')}
            </div>
          </div>
          <div class="qcc-form-section">
            <div class="qcc-form-section-head">
              <h4 class="qcc-form-section-title">2. 5h 与周双层限额策略</h4>
              <span class="qcc-form-section-hint">选「双层限额·周清仓不触5h」将在周重置前按 5h 安全容量自动提前分窗清仓</span>
            </div>
            <div class="qcc-fields-wide">
              ${select('节奏策略', 'pacing_mode', HARVEST_PACING, 'rolling_harvest')}
              ${field('5h 窗口上限 Tokens（留空不限）', 'max_tokens_per_window', '', 'type="number" min="1" placeholder="留空不限，如 100000"')}
              ${field('5h 前台预留 %', 'user_reserve_pct', 10, 'type="number" min="0" max="100"')}
              ${field('重置前清仓提前分钟', 'pre_reset_flush_minutes', 45, 'type="number" min="0" max="1440"')}
            </div>
            <div class="qcc-fields-wide" data-qcc-harv-group="weekly" hidden>
              ${field('周限额上限 Tokens（留空不限）', 'weekly_max_tokens', '', 'type="number" min="1" placeholder="留空不限，如 500000"')}
              ${field('周重置时间（可选）', 'weekly_reset_at', '', 'type="datetime-local"')}
              ${field('周清仓安全缓冲分钟', 'weekly_flush_buffer_minutes', 60, 'type="number" min="0" max="1440"')}
            </div>
          </div>
          <div class="qcc-form-section">
            <div class="qcc-form-section-head">
              <h4 class="qcc-form-section-title">3. AutoResearch 任务与对话窗口</h4>
              <span class="qcc-form-section-hint">默认新建独立推进对话并输出三要素总结，不打扰你当前主对话</span>
            </div>
            <div class="qcc-fields-wide">
              ${select('工作策略', 'work_mode', HARVEST_MODES, 'auto')}
              ${select('推进对话策略', 'session_mode', HARVEST_SESSION_MODES, 'new_thread')}
              <div data-qcc-harv-group="target_session" hidden>
                ${field('沿用已有对话 ID', 'target_session_id', '', 'placeholder="填写已有对话 ID"')}
              </div>
            </div>
            <div class="qcc-checks-bar">
              ${checkbox('允许联网搜索新论文', 'allow_web_paper_search', true)}
              ${checkbox('用户活跃时让路', 'yield_on_user_activity', true)}
              ${checkbox('启用定时', 'enabled', false)}
            </div>
          </div>
          <details class="qcc-policy-fold">
            <summary><span class="qcc-policy-summary"><strong>高级执行参数</strong><span class="qcc-policy-chip">活跃时段 · 并发 · 缓存 TTL · 单元上限</span></span><span class="qcc-policy-toggle">展开</span></summary>
            <div class="qcc-fields-wide" style="padding:12px 16px;">
              ${field('活跃时段（含端点，23-19=避开20-23点，23-8=仅闲时 2×）', 'active_hours', '00-23')}
              ${[['并发数', 'workers', 4], ['缓存 TTL 秒', 'cache_ttl_seconds', 270], ['单轮单元上限', 'max_units_per_run', 24]].map(([label, name, initial]) => field(label, name, initial, 'type="number" min="1" required')).join('')}
            </div>
          </details>
          <div class="qcc-form-actions">${submit('保存档案', 'harvester-save', 'class="qcc-primary"')}</div>
        </form>
      </section>
      <section class="qcc-card"><h3>最近 AutoResearch 推进总结</h3>
        ${list(data.runs).filter(run => run.autoresearch_summary).slice(0, 5).map(run => {
          const summary = run.autoresearch_summary;
          return `<article><h4>${escapeHtml(run.session_title || run.profile_id)}</h4>
            <p>${escapeHtml(formatResetAt(run.started_at))} ${harvestSessionButton(run, '打开推进对话')}</p>
            <p>推进的任务 / 问题：${escapeHtml(summary.what)}</p>
            <p>如何推进：${escapeHtml(summary.how)}</p>
            <p>推进结果：${escapeHtml(summary.result)}</p></article>`;
        }).join('') || empty('尚无 AutoResearch 推进总结记录。')}</section>
      <section class="qcc-card"><h3>最近自治运行记录</h3><div class="qcc-table"><table><thead><tr>
        ${['时间', '档案', '阶段', 'Tokens', '缓存命中率', '交付数', '提案数', '停止原因', '推进对话'].map(text => `<th>${text}</th>`).join('')}</tr></thead><tbody>
        ${list(data.runs).slice(0, 20).map(run => `<tr>${[formatResetAt(run.started_at), run.profile_id, run.phase, run.tokens,
          run.cache_hit_rate_pct == null ? '—' : run.cache_hit_rate_pct + '%', list(run.deliverables).length, run.proposals_created, run.stopped_reason]
          .map(text => `<td>${escapeHtml(text)}</td>`).join('')}<td>${harvestSessionButton(run, '查看对话')}</td></tr>`).join('')}</tbody></table></div></section>
      <section class="qcc-card"><h3>探索墓地</h3>${list(state.graveyard?.entries).slice(0, 20).map(entry =>
        `<article><strong>${escapeHtml(entry.title)}</strong> ${badge(entry.verdict)}<p>${escapeHtml(entry.reason)}</p>
        <p class="qcc-muted">${escapeHtml(entry.operator_id)} · ${escapeHtml(entry.updated_at)}</p></article>`).join('') || empty('暂无去重条目。')}
        <div>${button('清空墓地', 'harvester-clear-graveyard')}</div></section></div>`;
  }

  async function loadHarvester(state) {
    const results = await Promise.all([
      request(state, 'harvester', CENTER + '/harvester/status', {label: '读取自治状态', receive(data) {
        state.harvester = data;
        if (state.tab === 'harvester') render(state);
      }}),
      request(state, 'graveyard', CENTER + '/harvester/graveyard', {label: '读取探索墓地', receive(data) {
        state.graveyard = data;
        if (state.tab === 'harvester') render(state);
      }}),
    ]);
    return results.every(Boolean);
  }

  function submitHarvester(state, form, control) {
    const id = value(form, 'profile_id').trim();
    if (!id) return status(state, '请输入档案 ID。', 'error');
    const body = fields(form, ['name', 'transport', 'model', 'pacing_mode', 'work_mode', 'active_hours']);
    if (value(form, 'effort').trim() !== '') body.effort = value(form, 'effort').trim();
    if (value(form, 'pool_id').trim() !== '') body.pool_id = value(form, 'pool_id').trim();
    if (body.transport === 'cli_session') body.cli_provider = value(form, 'cli_provider').trim();
    else Object.assign(body, fields(form, ['base_url', 'api_key_source', 'api_key_env']));
    for (const name of ['workers', 'cache_ttl_seconds', 'max_units_per_run']) body[name] = digit(form, name);
    body.session_mode = value(form, 'session_mode') || 'new_thread';
    body.allow_web_paper_search = input(form, 'allow_web_paper_search').checked;
    for (const name of ['user_reserve_pct', 'pre_reset_flush_minutes', 'weekly_flush_buffer_minutes', 'max_tokens_per_window', 'weekly_max_tokens']) {
      if (value(form, name).trim() !== '') body[name] = digit(form, name);
    }
    const resetRaw = value(form, 'weekly_reset_at').trim();
    if (resetRaw) body.weekly_reset_at = normalizeIsoDateTime(resetRaw);
    const targetSid = value(form, 'target_session_id').trim();
    if (targetSid && body.session_mode === 'append_session') body.target_session_id = targetSid;
    for (const name of ['enabled', 'yield_on_user_activity']) body[name] = input(form, name).checked;
    return mutate(state, CENTER + '/harvester/profiles/' + encodeURIComponent(id), 'PUT', body, '保存档案', control, {after: () => loadHarvester(state)});
  }

  function harvestAction(state, control) {
    const action = control.dataset.qccAction.slice('harvester-'.length);
    if (action === 'open-session') {
      const sid = control.dataset.qccSessionId;
      if (!sid) return;
      close();
      window.ProjectChat?.clearPending?.();
      window.setActivity?.('chat');
      if (window.Chat?.loadSession) return window.Chat.loadSession(sid);
      return window.loadSession?.(sid);
    }
    const id = control.closest('[data-qcc-harvester-profile]')?.dataset.qccHarvesterProfile;
    const after = () => loadHarvester(state);
    if (action === 'clear-graveyard') return mutate(state, CENTER + '/harvester/graveyard/clear', 'POST', {}, '清空墓地', control, {after});
    if (!id) return;
    const profile = state.harvester?.profiles?.[id];
    const url = CENTER + '/harvester/profiles/' + encodeURIComponent(id);
    if (action === 'toggle') return mutate(state, url, 'PUT', {enabled: !profile?.enabled}, '切换定时', control, {after});
    if (action === 'delete') return mutate(state, url, 'DELETE', undefined, '删除档案', control, {after});
    const body = {action: action === 'preview' ? 'preview_plan' : action === 'run-once' ? 'run_once' : action,
      profile_id: id, work_mode: profile?.work_mode || null, max_units: profile?.max_units_per_run ?? null, allow_explore: true};
    return mutate(state, CENTER + '/harvester/control', 'POST', body, '自治操作', control, {
      receive(data) {
        if (data.plan) state.harvesterPreview = data.plan;
        if (state.tab === 'harvester') render(state);
      }, after,
    });
  }

  const SCHEDULE_KINDS = [
    ['daily', '每天定点'], ['weekly', '每周定点'], ['interval', '固定间隔'], ['minimax_window', 'MiniMax 5h 窗口'],
  ];
  const SCHEDULE_ACTIONS = [
    ['daily_work_briefing', 'AI 每日工作简报与今日待办'],
    ['nightly_paper_ingest', '拉取新论文入库'], ['sync_knowledge_and_audit', '同步知识库并聚合代码审计'],
    ['generate_report', '生成科研日报 / 周报'], ['enqueue_quota_task', '自动入队配额任务'],
    ['harvest_provider_quota', '高缓存配额自治推进'], ['scan_blogs', '刷新订阅技术博客'], ['broadcast_reminder', '发送定时研究提醒'],
  ];
  const schedulePools = overview => [['auto', '自动路由'], ...poolOptions(overview)];

  function schedulesView(state) {
    const {schedules, overview} = state;
    const presets = list(schedules?.presets);
    const number = (label, name, initial, min, max) =>
      field(label, name, initial, `type="number" min="${min}" max="${max}" step="1"`);
    const actionGroup = (kind, content) =>
      `<div class="qcc-fields" data-qcc-act-group="${kind}"${kind === 'nightly_paper_ingest' ? '' : ' hidden'}>${content}</div>`;
    return `${presets.length ? `<section class="qcc-card"><h3>常用科研定时模板（一键添加）</h3>
      <div class="qcc-row">${presets.map(preset =>
        button(escapeHtml(preset.label), 'preset-schedule', dataAttr('preset', preset.id))).join('')}</div></section>` : ''}
      <section class="qcc-card"><h3>创建自定义定时任务</h3>
        <form class="qcc-stack" data-qcc-form="schedule">
          <div class="qcc-fields">
            ${field('任务名称', 'name', '', 'maxlength="120" required')}
            ${select('触发周期', 'schedule_kind', SCHEDULE_KINDS, 'daily')}
            <div data-qcc-sched-group="clock">${field('执行时间', 'time_of_day', '20:00', 'type="time"')}</div>
            <div data-qcc-sched-group="interval" hidden>${number('间隔分钟', 'interval_minutes', 300, 15, 10080)}</div>
            <div data-qcc-sched-group="window" hidden>${field('窗口时段（24h）', 'window_hours', '19-23')}</div>
            ${select('执行动作', 'action_kind', SCHEDULE_ACTIONS, 'nightly_paper_ingest')}
          </div>
          <fieldset data-qcc-sched-group="weekdays" hidden><legend>每周执行日</legend><div class="qcc-row">
            ${[...'一二三四五六日'].map((day, i) => checkbox('周' + day, 'weekdays', i === 4, i)).join('')}
          </div></fieldset>
          ${actionGroup('daily_work_briefing', [
            field('关注重点（可选）', 'briefing_focus_prompt', '', 'maxlength="500"'),
            number('今日重点任务数', 'briefing_max_tasks', 3, 1, 5),
            checkbox('生成后自动推送至飞书 / IM', 'briefing_push_im', true),
          ].join(''))}
          ${actionGroup('nightly_paper_ingest', number('最多拉取篇数', 'max_new_papers', 24, 1, 60)
            + checkbox('允许当日强制重拉', 'force', true))}
          ${actionGroup('sync_knowledge_and_audit', number('报告最多列出条数', 'audit_top', 100, 1, 500))}
          ${actionGroup('generate_report', select('报告类型', 'report_kind', [['daily', '日报'], ['weekly', '周报']], 'daily'))}
          ${actionGroup('enqueue_quota_task', [
            field('入队任务标题', 'task_title'),
            select('层级', 'task_tier', TIERS, 'main'),
            select('配额池', 'task_pool', schedulePools(overview), 'auto'),
            select('项目', 'task_project_id', projectOptions(overview || {}), ''),
            select('优先级', 'task_priority', PRIORITIES.map(p => [p, p]), 'P1'),
            field('任务说明', 'task_description'),
            checkbox('存在同名未完成任务时跳过', 'skip_if_open_duplicate', true),
          ].join(''))}
          ${actionGroup('harvest_provider_quota', field('自治档案', 'harvest_profile_id', 'minimax_code') + select('工作策略', 'harvest_work_mode', HARVEST_MODES, 'auto') + number('单元上限', 'harvest_max_units', 16, 1, 200) + checkbox('允许探索', 'harvest_allow_explore', true))}
          ${actionGroup('scan_blogs', number('最小刷新间隔（小时）', 'min_interval_hours', 6, 1, 168))}
          ${actionGroup('broadcast_reminder', field('提醒内容', 'reminder_message'))}
          ${field('备注（可选）', 'notes')}
          <div>${submit('+ 添加定时任务', 'add-schedule', 'class="qcc-primary"')}</div>
        </form>
      </section>
      <section class="qcc-stack"><h3>已保存的定时任务</h3>
        ${list(schedules?.jobs).map(job => `<article class="qcc-card" ${dataAttr('schedule', job.id)}>
          <div class="qcc-row"><h4>${escapeHtml(job.name)}</h4>
            ${job.enabled ? badge('已启用', 'safe') : badge('已暂停')}
            ${badge(job.schedule_summary)}${badge(job.action_label)}</div>
          <p class="qcc-muted">下次运行 ${escapeHtml(formatResetAt(job.next_run_at))} · 已运行 ${metric(job.run_count)} 次</p>
          ${job.last_run_at ? `<p class="qcc-muted">上次 ${escapeHtml(formatResetAt(job.last_run_at))}
            · ${escapeHtml(job.last_status)} · ${escapeHtml(job.last_summary)}</p>` : ''}
          <div class="qcc-row">${button('▶ 立即运行', 'run-schedule')}
            ${button(job.enabled ? '⏸ 暂停' : '▶ 启用', 'toggle-schedule', dataAttr('enabled', String(!job.enabled)))}
            ${button('删除', 'delete-schedule')}</div></article>`).join('')
            || empty(schedules ? '暂无定时任务。' : '尚未读取定时任务。')}
      </section>
      <section class="qcc-card"><h3>最近执行记录</h3>
        ${list(schedules?.runs).length ? `<div class="qcc-table"><table>
          <thead><tr><th>时间</th><th>任务</th><th>触发</th><th>状态</th><th>耗时</th><th>摘要</th></tr></thead>
          <tbody>${schedules.runs.slice(0, 20).map(run => `<tr>
            <td>${escapeHtml(formatResetAt(run.started_at))}</td><td>${escapeHtml(run.job_name)}</td>
            <td>${run.trigger === 'manual' ? '手动' : '定时'}</td><td>${escapeHtml(run.status)}</td>
            <td>${metric(run.duration_ms, ' ms')}</td><td>${escapeHtml(run.summary)}</td></tr>`).join('')}</tbody>
        </table></div>` : empty('暂无执行记录。')}
      </section>`;
  }

  function updateScheduleGroups(form) {
    const kind = value(form, 'schedule_kind');
    const action = value(form, 'action_kind');
    const visible = {clock: kind === 'daily' || kind === 'weekly', weekdays: kind === 'weekly',
      interval: kind === 'interval', window: kind === 'minimax_window'};
    for (const group of form.querySelectorAll('[data-qcc-sched-group], [data-qcc-act-group]')) {
      group.hidden = group.dataset.qccSchedGroup
        ? !visible[group.dataset.qccSchedGroup] : group.dataset.qccActGroup !== action;
      for (const control of group.querySelectorAll('input,select,textarea')) control.disabled = group.hidden;
    }
  }

  function renderSchedules(state) {
    const panel = find(state, '#qcc-panel');
    panel.innerHTML = schedulesView(state);
    updateScheduleGroups(panel.querySelector('form'));
  }

  function render(state) {
    for (const tab of state.modal.querySelectorAll('[data-qcc-tab]')) {
      const selected = tab.dataset.qccTab === state.tab;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
    }
    const pending = list(state.overview?.proposals).filter(item => item.status === 'pending').length;
    const count = find(state, '#qcc-pending');
    count.hidden = pending === 0;
    count.textContent = String(pending);
    const panel = find(state, '#qcc-panel');
    panel.setAttribute('aria-labelledby', 'qcc-tab-' + state.tab);
    if (state.tab === 'knowledge') {
      if (!find(state, '#qcc-results')) {
        panel.innerHTML = knowledgeView(state);
        renderKnowledge(state);
      }
      renderKnowledgeSummary(state);
    } else if (state.tab === 'harvester') {
      panel.innerHTML = harvesterView(state);
      updateHarvesterGroups(find(state, '#qcc-harvester-form'));
    } else if (state.tab === 'schedules') {
      renderSchedules(state);
    } else if (state.overview) {
      const views = {pools: poolsView, tasks: tasksView, proposals: proposalsView};
      panel.innerHTML = views[state.tab](state.overview, state);
      renderDispatch(state);
      updateCountdowns(state);
    } else {
      panel.innerHTML = empty('配额总览暂不可用。');
    }
  }

  function status(state, message = '', level = '') {
    if (!active(state)) return;
    const banner = find(state, '#qcc-status');
    banner.textContent = message;
    banner.dataset.level = level;
    banner.hidden = !message;
  }

  async function request(state, key, url, {method = 'GET', body, label, receive, acceptUnavailable = false, quiet = false}) {
    if (!active(state)) return false;
    state.requests.get(key)?.abort();
    const controller = new AbortController();
    state.requests.set(key, controller);
    const current = () => active(state) && !controller.signal.aborted && state.requests.get(key) === controller;
    try {
      const init = {method, credentials: 'same-origin', cache: 'no-store', signal: controller.signal};
      if (body !== undefined) {
        init.headers = {'Content-Type': 'application/json'};
        init.body = JSON.stringify(body);
      }
      const response = await fetch(url, init);
      if (!current()) return false;
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const payload = response.status === 204 ? {} : await response.json();
      if (!current()) return false;
      if (payload?.status === 'error' || (!acceptUnavailable && payload?.status === 'unavailable') || payload?.ok === false) {
        throw new Error(payload.message || payload.detail || payload.error || '服务返回错误');
      }
      receive(payload);
      return true;
    } catch (error) {
      if (current() && !quiet) status(state, label + '失败。' + (error.message || '服务不可用。'), 'error');
      return false;
    } finally {
      if (state.requests.get(key) === controller) state.requests.delete(key);
    }
  }

  function loadOverview(state, {preserveTasks = false} = {}) {
    return request(state, 'overview', CENTER + '/overview', {label: '读取配额总览', receive(data) {
      if (!Array.isArray(data?.pools)) throw new Error('配额总览格式无效');
      state.overview = data;
      state.loadedAt = Date.now();
      if (state.tab === 'schedules') {
        const form = find(state, '#qcc-panel').querySelector('form');
        const pool = input(form, 'task_pool');
        const project = input(form, 'task_project_id');
        pool.innerHTML = options(schedulePools(data), pool.value);
        project.innerHTML = options(projectOptions(data), project.value);
      } else if (!(preserveTasks && state.tab === 'tasks' && find(state, '#qcc-rubric-slot'))) render(state);
    }});
  }

  const query = params => '?' + new URLSearchParams(params);
  const input = (root, name) => [...root.querySelectorAll('input,select,textarea')].find(node => node.name === name);
  const value = (root, name) => input(root, name)?.value ?? '';
  const digit = (root, name) => value(root, name) === '' ? null : Number(value(root, name));
  const fields = (root, names) => Object.fromEntries(names.map(name => [name, value(root, name).trim()]));

  function renderRubric(state) {
    const slot = find(state, '#qcc-rubric-slot');
    if (slot) slot.innerHTML = rubricSection(state);
  }

  function receiveRubric(state, data) {
    if (!data.rubric) throw new Error('响应缺少论文打分模版');
    state.rubric = data.rubric;
    state.availableProviders = data?.available_providers || state.availableProviders || {};
    state.rubricPresets = list(data.presets);
    state.rubricPreview = data.rendered_preview || '';
    renderRubric(state);
  }

  async function loadRubric(state) {
    state.rubricLoading = true;
    if (!state.rubric) renderRubric(state);
    const ok = await request(state, 'rubric', CENTER + '/paper-rubric', {
      label: '读取论文打分模版', quiet: true,
      receive(data) { receiveRubric(state, data); },
    });
    if (!active(state) || state.requests.has('rubric')) return;
    state.rubricLoading = false;
    if (!ok && !state.rubric) renderRubric(state);
    return true;
  }

  function readRubricForm(form, rubric, state) {
    const body = {
      enabled: input(form, 'enabled').checked,
      preset_id: rubric.preset_id || 'custom',
      min_ingest_score: digit(form, 'min_ingest_score'),
      fallback_on_llm_error: input(form, 'fallback_on_llm_error').checked,
      batch_size: digit(form, 'batch_size'),
      model: rubric.model || 'minimax/MiniMax-M3.1-Flash',
      grade_thresholds: {S: digit(form, 'grade_s'), A: digit(form, 'grade_a'), B: digit(form, 'grade_b')},
      dimensions: list(rubric.dimensions).map(dim => ({
        key: dim.key,
        label: value(form, 'dim_label_' + dim.key).trim(),
        weight: digit(form, 'dim_weight_' + dim.key),
        criteria: value(form, 'dim_criteria_' + dim.key).trim(),
      })),
      prompt_template: value(form, 'prompt_template'),
      custom_instructions: value(form, 'custom_instructions').trim(),
    };
    if (Array.isArray(rubric.judges)) {
      body.judges = rubric.judges.map(judge => ({
        id: judge.id,
        label: judge.label,
        provider: judge.provider,
        model: value(form, 'judge_model_' + judge.id).trim(),
        weight: digit(form, 'judge_weight_' + judge.id),
        enabled: input(form, 'judge_enabled_' + judge.id).checked,
      }));
      if (body.enabled && !body.judges.some(judge => judge.enabled)) {
        status(state, '启用评分时至少需要勾选 1 个评委模型。', 'error');
        return;
      }
      if (body.judges.length) {
        body.aggregation = value(form, 'aggregation') || rubric.aggregation || 'weighted_mean';
        body.min_judges_quorum = digit(form, 'min_judges_quorum');
        body.disagreement_threshold = digit(form, 'disagreement_threshold');
      }
    }
    return body;
  }

  function saveRubric(state, suffix, method, body, label, control) {
    return mutate(state, CENTER + '/paper-rubric' + suffix, method, body, label, control, {
      receive(data) {
        state.requests.get('rubric')?.abort();
        receiveRubric(state, data);
      },
      after: () => loadOverview(state, {preserveTasks: true}),
    });
  }

  function loadSchedules(state) {
    return request(state, 'schedules', SCHEDULES, {label: '读取定时任务', receive(data) {
      if (!Array.isArray(data?.jobs)) throw new Error('响应缺少定时任务列表');
      state.schedules = data;
      const count = data.jobs.filter(job => job.enabled).length;
      const marker = find(state, '#qcc-schedules-badge');
      marker.hidden = count === 0;
      marker.textContent = String(count);
      if (state.tab === 'schedules') renderSchedules(state);
    }});
  }

  function loadAudit(state) {
    const params = state.severity ? {severity: state.severity, limit: 50} : {limit: 50};
    return request(state, 'audit', KNOWLEDGE + '/audit-findings' + query(params), {
      label: '读取审计榜',
      receive(data) {
        if (!Array.isArray(data?.findings)) throw new Error('响应缺少审计列表');
        state.findings = data.findings;
        state.auditIndexed = data.indexed;
        renderAudit(state);
      },
    });
  }

  function loadRecentDocs(state) {
    const {track, project_id: projectId} = state.query;
    const params = {limit: 30};
    if (track) params.track = track;
    if (projectId) params.project_id = projectId;
    return request(state, 'search', KNOWLEDGE + '/recent' + query(params), {
      label: '读取最新产出',
      quiet: true,
      receive(data) {
        if (!Array.isArray(data?.items)) return;
        state.results = data.items;
        state.recentTotal = Number.isFinite(data.total) ? data.total : data.items.length;
        state.searchIndexed = data.indexed;
        renderSearchResults(state);
      },
    });
  }

  function search(state) {
    const {q, track, project_id: projectId} = state.query;
    if (!q) return loadRecentDocs(state);
    const params = {q};
    if (track) params.track = track;
    if (projectId) params.project_hint = projectId;
    params.limit = 20;
    return request(state, 'search', KNOWLEDGE + '/search' + query(params), {
      label: '检索知识索引',
      receive(data) {
        if (!Array.isArray(data?.results)) throw new Error('响应缺少搜索结果');
        state.results = data.results;
        state.recentTotal = data.results.length;
        state.searchIndexed = data.indexed;
        renderSearchResults(state);
      },
    });
  }

  function preview(state) {
    return request(state, 'doc', KNOWLEDGE + '/doc' + query({path: state.docPath}), {
      label: '读取文档',
      receive(data) {
        if (data?.indexed === false) throw new Error('本地索引尚未建立');
        if (typeof data?.document?.body !== 'string') throw new Error('响应缺少文档正文');
        state.doc = data.document;
        renderReader(state);
      },
    });
  }

  async function refresh() {
    const state = session;
    if (!state || !active(state)) return;
    status(state, '正在刷新本地数据…');
    const jobs = [loadOverview(state)];
    if (state.tab === 'tasks') jobs.push(loadRubric(state));
    if (state.tab === 'knowledge') {
      jobs.push(loadAudit(state));
      jobs.push(state.query.q ? search(state) : loadRecentDocs(state));
    }
    if (state.tab === 'harvester') jobs.push(loadHarvester(state));
    if (state.tab === 'schedules') jobs.push(loadSchedules(state));
    if (state.tab !== 'knowledge' && state.query.q) jobs.push(search(state));
    if (state.docPath) jobs.push(preview(state));
    const results = await Promise.all(jobs);
    if (results.every(Boolean) && find(state, '#qcc-status').textContent === '正在刷新本地数据…') status(state);
  }

  async function mutate(state, url, method, body, label, control, {flush, after, scheduledRun, receive} = {}) {
    if (!active(state) || state.mutation) return;
    const operation = {control};
    state.mutation = operation;
    if (control) control.disabled = true;
    if (flush) {
      state.flushing = flush;
      renderDispatch(state);
      find(state, '#qcc-dispatch')?.scrollIntoView?.({block: 'nearest'});
    }
    status(state, label + '中…');
    let message = '';
    let level = 'success';
    try {
      const nightlyIngest = url === CENTER + '/nightly-ingest/run';
      const ok = await request(state, 'mutation', url, {method, body, label, acceptUnavailable: nightlyIngest, receive(data) {
        receive?.(data);
        if (url === CENTER + '/harvester/control' && data.reason) {
          message = data.reason;
          if (data.started === false) level = 'error';
        }
        if (scheduledRun) {
          if (!data?.run) throw new Error('响应缺少执行记录');
          message = data.run.summary;
          if (['error', 'unavailable'].includes(data.run.status)) level = 'error';
        }
        if (flush) {
          state.flushing = null;
          if (!data?.dispatch_plan) throw new Error('服务未返回调度方案，请刷新确认配额池状态');
          state.lastDispatch = data.dispatch_plan;
          renderDispatch(state);
          const daemon = data.minimax_action;
          if (['blocked', 'error'].includes(daemon?.status)) {
            level = 'error';
            message = '清仓已授权。' + (daemon.message || 'MiniMax 守护进程未能启动。');
          }
        }
        if (data?.requested_cache_mode) message = 'MiniMax 已启动，实际缓存模式为 ' + data.cache_mode + '。';
        else if (url === CENTER + '/minimax/control' && data?.message) message = data.message;
        if (nightlyIngest) {
          if (data?.status === 'unavailable') {
            level = 'error';
            message = data.message || '当前环境不支持该操作。';
          } else if (data?.already_running && data.max_new_papers !== undefined) {
            message = data.message || '新论文拉取已在后台运行中。';
          } else if (data?.message) {
            message = data.message;
          } else if (data?.action === 'start' && data.log_path) {
            message = '已启动新论文拉取（PID ' + data.pid + '，上限 ' + data.max_new_papers + ' 篇）。';
          }
        }
      }});
      if (!ok || !active(state) || state.mutation !== operation) return;
      status(state, message || label + '成功。', level);
      await (after ? after() : loadOverview(state));
    } finally {
      if (state.mutation === operation) {
        if (control) control.disabled = false;
        state.mutation = null;
        state.flushing = null;
        renderDispatch(state);
      }
    }
  }

  function submitSchedule(state, form, control) {
    const {name, schedule_kind, action_kind, notes} = fields(form, ['name', 'schedule_kind', 'action_kind', 'notes']);
    if (!name) return status(state, '请输入任务名称。', 'error');
    const body = {name, enabled: true, schedule_kind, action_kind, notes};
    if (['daily', 'weekly'].includes(schedule_kind)) body.time_of_day = value(form, 'time_of_day');
    if (schedule_kind === 'weekly') {
      body.weekdays = [...form.querySelectorAll('input')].filter(node => node.name === 'weekdays' && node.checked)
        .map(node => Number(node.value));
      if (!body.weekdays.length) return status(state, '请选择每周执行日。', 'error');
    }
    if (schedule_kind === 'interval') body.interval_minutes = digit(form, 'interval_minutes');
    if (schedule_kind === 'minimax_window') body.window_hours = value(form, 'window_hours').trim();
    switch (action_kind) {
      case 'daily_work_briefing':
        body.action_params = {
          focus_prompt: value(form, 'briefing_focus_prompt').trim(),
          max_tasks: digit(form, 'briefing_max_tasks'),
          push_im: input(form, 'briefing_push_im').checked,
          channels: [],
        };
        break;
      case 'nightly_paper_ingest':
        body.action_params = {max_new_papers: digit(form, 'max_new_papers'), force: input(form, 'force').checked};
        break;
      case 'sync_knowledge_and_audit':
        body.action_params = {top: digit(form, 'audit_top')};
        break;
      case 'generate_report':
        body.action_params = fields(form, ['report_kind']);
        break;
      case 'enqueue_quota_task': {
        const {task_title, task_tier, task_pool, task_project_id, task_priority, task_description} =
          fields(form, ['task_title', 'task_tier', 'task_pool', 'task_project_id', 'task_priority', 'task_description']);
        if (!task_title) return status(state, '请输入入队任务标题。', 'error');
        body.action_params = {task_title, tier: task_tier, assigned_pool: task_pool, project_id: task_project_id,
          priority: task_priority, task_description,
          skip_if_open_duplicate: input(form, 'skip_if_open_duplicate').checked};
        break;
      }
      case 'harvest_provider_quota':
        body.action_params = {profile_id: value(form, 'harvest_profile_id').trim(), work_mode: value(form, 'harvest_work_mode'), max_units: digit(form, 'harvest_max_units'), allow_explore: input(form, 'harvest_allow_explore').checked};
        break;
      case 'scan_blogs':
        body.action_params = {min_interval_hours: digit(form, 'min_interval_hours')};
        break;
      case 'broadcast_reminder': {
        const message = value(form, 'reminder_message').trim();
        if (!message) return status(state, '请输入提醒内容。', 'error');
        body.action_params = {message};
        break;
      }
      default: return status(state, '请选择执行动作。', 'error');
    }
    return mutate(state, SCHEDULES, 'POST', body, '添加定时任务', control, {after: () => loadSchedules(state)});
  }

  function submitForm(state, event) {
    const form = event.target;
    const type = form.dataset.qccForm;
    if (!type) return;
    event.preventDefault();
    const control = event.submitter || form.querySelector('[data-qcc-action]');
    if (type === 'harvester-profile') return submitHarvester(state, form, control);
    if (type === 'schedule') return submitSchedule(state, form, control);
    if (type === 'search') {
      const q = value(form, 'q').trim();
      state.query = {q, track: value(form, 'track'), project_id: value(form, 'project_id')};
      status(state);
      return search(state);
    }
    if (type === 'pool') {
      const pool = list(state.overview?.pools).find(item => item.id === form.dataset.qccId);
      if (!pool) return;
      const calibrated = pool.id.startsWith('antigravity_');
      return mutate(state, CENTER + '/pools/' + encodeURIComponent(pool.id), 'PUT', {
        ...fields(form, ['mode', 'notes']),
        user_reserve_pct: digit(form, 'user_reserve_pct'),
        grant_budget_pct: digit(form, 'grant_budget_pct'),
        grant_tokens: digit(form, 'grant_tokens'),
        auto_flush_before_reset_min: digit(form, 'auto_flush_before_reset_min'),
        manual_used_pct: calibrated ? digit(form, 'manual_used_pct') : pool.manual_used_pct ?? null,
        manual_reset_at: calibrated ? value(form, 'manual_reset_at').trim() || null : pool.manual_reset_at ?? null,
      }, '保存配额策略', control);
    }
    if (type === 'rubric') {
      const body = readRubricForm(form, state.rubric, state);
      if (body) return saveRubric(state, '', 'PUT', body, '保存打分模版', control);
      return;
    }
    if (type === 'charter') {
      const activeIds = new Set(list(state.overview?.projects).filter(p => p.status === 'active').map(p => p.id));
      const retainedIds = list(state.overview?.charter?.allowed_project_ids).filter(id => !activeIds.has(id));
      const allowed = [...form.querySelectorAll('input')].filter(node => node.name === 'allowed_project_ids' && node.checked);
      return mutate(state, CENTER + '/charter', 'PUT', {
        allowed_project_ids: [...retainedIds, ...allowed.map(node => node.value)],
        ...Object.fromEntries(CHARTER_FLAGS.map(([key]) => [key, input(form, key).checked])),
        minimax_active_hours: value(form, 'minimax_active_hours').trim(),
        nightly_ingest_window: value(form, 'nightly_ingest_window').trim(),
        nightly_ingest_max_papers: digit(form, 'nightly_ingest_max_papers'),
        exploration_ratio_pct: digit(form, 'exploration_ratio_pct'),
        redlines: value(form, 'redlines').split('\n').map(line => line.trim()).filter(Boolean),
        custom_focus: value(form, 'custom_focus').trim(),
      }, '保存边界宪章', control);
    }
    const title = value(form, 'title').trim();
    if (!title) return status(state, '请输入标题。', 'error');
    if (type === 'task') return mutate(state, CENTER + '/tasks', 'POST', {
      ...fields(form, ['tier', 'title', 'description', 'project_id', 'assigned_pool', 'priority']),
      budget_tokens: digit(form, 'budget_tokens'),
    }, '添加任务', control);
    if (type === 'proposal') return mutate(state, CENTER + '/proposals', 'POST',
      fields(form, ['title', 'source_pool', 'project_id', 'summary', 'min_verification_cost', 'expected_gain']), '保存提案', control);
  }

  function selectTab(state, tab) {
    if (!TABS.some(([key]) => key === tab) || tab === state.tab) return;
    state.tab = tab;
    render(state);
    find(state, '.qcc-body').scrollTop = 0;
    if (tab === 'tasks') return loadRubric(state);
    if (tab === 'knowledge') return Promise.all([loadAudit(state), state.query.q ? search(state) : loadRecentDocs(state)]);
    if (tab === 'harvester') return loadHarvester(state);
    if (tab === 'schedules') return loadSchedules(state);
  }

  async function copyDispatch(state) {
    try {
      await window.navigator.clipboard.writeText(dispatchText(state.lastDispatch));
      status(state, '调度指令已复制。', 'success');
    } catch {
      const pre = find(state, '#qcc-dispatch')?.querySelector('pre');
      pre?.focus?.();
      const selection = window.getSelection?.();
      if (pre && selection && document.createRange) {
        const range = document.createRange();
        range.selectNodeContents(pre);
        selection.removeAllRanges();
        selection.addRange(range);
        if (document.execCommand?.('copy')) return status(state, '调度指令已复制。', 'success');
      }
      status(state, '无法访问剪贴板，请从调度方案手动复制。', 'error');
    }
  }

  function click(state, event) {
    const control = event.target.closest('button');
    if (!control) return;
    const data = control.dataset;
    if (data.qccTab) return selectTab(state, data.qccTab);
    if (data.qccAction?.startsWith('harvester-')) return harvestAction(state, control);
    switch (data.qccAction) {
      case 'rubric-preset':
        return saveRubric(state, '/preset', 'POST', {preset_id: data.qccPreset}, '应用打分预设', control);
      case 'preview-rubric': {
        const form = control.closest('form');
        if (form.reportValidity?.() === false) return;
        const body = readRubricForm(form, state.rubric, state);
        if (!body) return;
        return mutate(state, CENTER + '/paper-rubric/preview', 'POST', body, '预览打分模版', control, {
          receive(payload) {
            state.rubricPreview = payload.rendered_preview || '';
            const pre = find(state, '#qcc-rubric-preview');
            if (pre) {
              pre.textContent = state.rubricPreview;
              pre.hidden = !state.rubricPreview;
            }
          },
          after: () => {},
        });
      }
      case 'preset-schedule': {
        const preset = list(state.schedules?.presets).find(item => item.id === data.qccPreset);
        if (!preset) return;
        const {id, label, ...body} = preset;
        return mutate(state, SCHEDULES, 'POST', {...body, enabled: true}, '添加定时模板', control,
          {after: () => loadSchedules(state)});
      }
      case 'run-schedule':
      case 'toggle-schedule':
      case 'delete-schedule': {
        const id = control.closest('[data-qcc-schedule]').dataset.qccSchedule;
        const url = SCHEDULES + '/' + encodeURIComponent(id);
        const after = () => loadSchedules(state);
        if (data.qccAction === 'delete-schedule') {
          return mutate(state, url, 'DELETE', undefined, '删除定时任务', control, {after});
        }
        if (data.qccAction === 'toggle-schedule') {
          return mutate(state, url, 'PATCH', {enabled: data.qccEnabled === 'true'}, '更新定时任务', control, {after});
        }
        const job = state.schedules.jobs.find(item => item.id === id);
        const refreshOverview = ['enqueue_quota_task', 'nightly_paper_ingest'].includes(job?.action_kind);
        return mutate(state, url + '/run', 'POST', undefined, '运行定时任务', control, {
          scheduledRun: true,
          after: () => refreshOverview ? Promise.all([after(), loadOverview(state)]) : after(),
        });
      }
      case 'close': return close();
      case 'refresh': return refresh();
      case 'efficiency': return window.TokenEfficiencyPanel?.open?.();
      case 'relay': return window.BudgetRelayUI?.openStudio?.();
      case 'copy-dispatch': return copyDispatch(state);
      case 'flush': return mutate(state, CENTER + '/pools/' + encodeURIComponent(data.qccFlush) + '/flush',
        'POST', {note: '', auto_start_minimax: data.qccFlush === 'minimax_5h'}, '授权清仓', control, {flush: data.qccFlush});
      case 'restore': return mutate(state, CENTER + '/pools/' + encodeURIComponent(data.qccRestore) + '/restore',
        'POST', undefined, '恢复保护态', control);
      case 'minimax': return mutate(state, CENTER + '/minimax/control', 'POST', {
        action: data.qccMinimax, cache_mode: 'max_yield', workers: 12, effort: 'low',
      }, data.qccMinimax === 'start' ? '启动 MiniMax 守护' : '停止 MiniMax 守护', control);
      case 'import-audit': return mutate(state, CENTER + '/tasks/import-audit-top', 'POST',
        {limit: 5, severities: ['P0', 'P1']}, '导入审计任务', control);
      case 'task-status':
      case 'delete-task': {
        const id = control.closest('[data-qcc-task]').dataset.qccTask;
        const url = CENTER + '/tasks/' + encodeURIComponent(id);
        return data.qccAction === 'delete-task'
          ? mutate(state, url, 'DELETE', undefined, '删除任务', control)
          : mutate(state, url, 'PATCH', {status: data.qccTaskStatus}, '更新任务', control);
      }
      case 'decide': {
        const card = control.closest('[data-qcc-proposal]');
        return mutate(state, CENTER + '/proposals/' + encodeURIComponent(card.dataset.qccProposal), 'PATCH', {
          status: data.qccDecision,
          decision_note: value(card, 'decision_note').trim(),
          promote_to_task: data.qccDecision === 'accepted',
        }, '保存提案决策', control);
      }
      case 'proposal-filter':
        state.proposalFilter = data.qccProposalFilter || 'all';
        render(state);
        return;
      case 'create-project': {
        const card = control.closest('[data-qcc-proposal]');
        const prop = list(state.overview?.proposals).find(item => item.id === card?.dataset.qccProposal);
        if (!prop) return;
        const reqId = (window.crypto?.randomUUID?.() || (Date.now().toString(16) + Math.random().toString(16).slice(2))).replaceAll('-', '').padEnd(32, '0').slice(0, 32);
        return mutate(state, '/api/research-projects', 'POST', {
          request_id: reqId,
          title: String(prop.title || '').slice(0, 120),
          objective: String(prop.summary || prop.title || '').slice(0, 3000),
          stage: 'idea',
        }, '立项为新课题', control, {
          after: async () => {
            await loadOverview(state);
            window.ProjectContext?.refresh?.();
            window.ProjectWorkbench?.refreshList?.();
          },
        });
      }
      case 'browse-project':
      case 'browse-track': {
        state.query = {
          q: '',
          track: data.qccAction === 'browse-track' ? (data.qccTrack || '') : '',
          project_id: data.qccAction === 'browse-project' ? (data.qccProject || '') : '',
        };
        if (state.tab !== 'knowledge') {
          state.tab = 'knowledge';
          render(state);
          find(state, '.qcc-body').scrollTop = 0;
        } else {
          renderKnowledgeSummary(state);
        }
        status(state);
        return Promise.all([loadAudit(state), loadRecentDocs(state)]);
      }
      case 'nightly-ingest': return mutate(state, CENTER + '/nightly-ingest/run', 'POST',
        {force: true}, '启动新论文拉取', control);
      case 'open-doc': {
        if (!data.qccPath) return;
        state.docPath = data.qccPath;
        state.doc = null;
        if (state.tab !== 'knowledge') {
          state.tab = 'knowledge';
          render(state);
          find(state, '.qcc-body').scrollTop = 0;
        }
        status(state);
        return Promise.all([loadAudit(state), loadRecentDocs(state), preview(state)]);
      }
      case 'preview':
        state.docPath = data.qccPath;
        status(state);
        return preview(state);
      case 'sync': return mutate(state, KNOWLEDGE + '/sync', 'POST', undefined, '同步知识索引', control, {
        after: () => Promise.all([loadOverview(state), loadAudit(state), state.query.q ? search(state) : loadRecentDocs(state)]),
      });
      case 'audit-task': {
        const finding = state.findings?.[Number(data.qccFinding)];
        if (!finding) return;
        return mutate(state, CENTER + '/tasks', 'POST', {
          tier: 'main',
          title: ('修复审计发现 · ' + (finding.issue || finding.file_path || '代码审计')).slice(0, 200),
          description: [finding.file_path, finding.issue, finding.impact, finding.fix, finding.regression_test]
            .filter(Boolean).join('\n').slice(0, 4000),
          project_id: finding.project_id || '',
          assigned_pool: 'codex_weekly',
          priority: PRIORITIES.includes(finding.severity) ? finding.severity : 'P2',
          budget_tokens: null,
        }, '添加 Codex 修复任务', control);
      }
    }
  }

  function stop(state) {
    for (const controller of state.requests.values()) controller.abort();
    state.requests.clear();
    if (state.mutation?.control) state.mutation.control.disabled = false;
    state.mutation = null;
    state.flushing = null;
    window.clearInterval?.(state.clock);
    state.clock = null;
  }

  function startClock(state) {
    if (state.clock == null) state.clock = window.setInterval?.(() => updateCountdowns(state), 1000);
  }

  function dismiss(state) {
    if (session !== state) return;
    session = null;
    stop(state);
    if (!state.embedded && state.modal.open) state.modal.close?.();
    state.modal.remove();
    if (!state.embedded && state.trigger?.isConnected) state.trigger.focus?.();
  }

  function close() {
    if (!session) return;
    const state = session;
    if (state.embedded && state.host.closeStudio) state.host.closeStudio(STUDIO);
    else if (state.embedded) state.host.unmount?.(state.modal);
    dismiss(state);
  }

  function open(options) {
    return openView(options, window.StudioHost);
  }

  function openView({trigger = document.activeElement, initialTab} = {}, host) {
    const tab = TABS.some(([key]) => initialTab === key) ? initialTab : null;
    if (session) {
      if (tab && session.suspended) session.tab = tab;
      if (session.suspended) return session.host.resume?.(STUDIO);
      if (tab) return selectTab(session, tab);
      return;
    }
    installStyles();
    const embedded = Boolean(host?.canEmbed?.());
    const modal = document.createElement(embedded ? 'section' : 'dialog');
    modal.id = 'quota-command-modal';
    modal.setAttribute('aria-labelledby', 'qcc-title');
    modal.innerHTML = `<header class="qcc-header">
      <div class="qcc-row qcc-between"><h2 id="qcc-title">⚡ 多模型配额调度与探索总控</h2>
        <div class="qcc-row">${button('刷新', 'refresh')}${button('关闭', 'close', 'id="qcc-close"')}</div></div>
      <nav class="qcc-suite-bar" aria-label="配额与预算工具切换">
        <span class="qcc-suite-label">算力与预算套件</span>
        <span class="qcc-suite-current" aria-current="page">⚡ 4 池配额调度总控</span>
        ${button('📊 Token 效率分析', 'efficiency')}
        ${button('🔁 接力与预算策略', 'relay')}
      </nav>
      <nav class="qcc-tabs" role="tablist" aria-label="配额总控视图">${TABS.map(([key, label]) =>
        `<button type="button" role="tab" id="qcc-tab-${key}" aria-controls="qcc-panel" ${dataAttr('tab', key)}>${label}
          ${key === 'proposals' ? '<span id="qcc-pending" class="qcc-badge" hidden></span>' : ''}
          ${key === 'schedules' ? '<span id="qcc-schedules-badge" class="qcc-badge" hidden></span>' : ''}</button>`).join('')}</nav>
      </header>
      <div id="qcc-status" role="status" hidden></div>
      <div class="qcc-body"><div id="qcc-panel" role="tabpanel" class="qcc-stack"></div></div>`;
    const state = {
      modal, host, trigger, embedded, tab: tab || 'pools', overview: null, schedules: null, harvester: null, harvesterPreview: null, graveyard: null, lastDispatch: null, requests: new Map(),
      rubric: null, rubricPresets: [], rubricPreview: '', availableProviders: {},
      query: {q: '', track: '', project_id: ''}, proposalFilter: 'all', severity: '',
    };
    session = state;
    modal.addEventListener('click', event => click(state, event));
    modal.addEventListener('submit', event => submitForm(state, event));
    modal.addEventListener('change', event => {
      if (event.target.dataset?.qccHarvesterEditPicker !== undefined) {
        const pid = event.target.value;
        const form = find(state, '#qcc-harvester-form');
        fillHarvesterForm(form, pid, pid ? state.harvester?.profiles?.[pid] : null);
        return;
      }
      if (['transport', 'pacing_mode', 'session_mode'].includes(event.target.name)) {
        const form = event.target.closest('form');
        if (form?.dataset.qccForm === 'harvester-profile') {
          updateHarvesterGroups(form);
          return;
        }
      }
      if (['schedule_kind', 'action_kind'].includes(event.target.name)) {
        const form = event.target.closest('form');
        if (form?.dataset.qccForm === 'schedule') updateScheduleGroups(form);
        return;
      }
      if (['track', 'project_id'].includes(event.target.name) && event.target.closest('[data-qcc-form="search"]')) {
        const form = event.target.closest('form');
        state.query = {q: value(form, 'q').trim(), track: value(form, 'track'), project_id: value(form, 'project_id')};
        status(state);
        return search(state);
      }
      if (event.target.name !== 'severity') return;
      state.severity = event.target.value;
      state.findings = null;
      renderAudit(state);
      status(state);
      return loadAudit(state);
    });
    modal.addEventListener('keydown', event => {
      const key = event.target.dataset.qccTab;
      if (!key) return;
      const index = TABS.findIndex(([id]) => id === key);
      const offsets = {ArrowLeft: (index + TABS.length - 1) % TABS.length, ArrowRight: (index + 1) % TABS.length,
        Home: 0, End: TABS.length - 1};
      if (!Object.hasOwn(offsets, event.key)) return;
      event.preventDefault();
      const next = TABS[offsets[event.key]][0];
      find(state, '#qcc-tab-' + next).focus?.();
      return selectTab(state, next);
    });

    if (embedded) {
      const mounted = host.mount(modal, {
        id: STUDIO, title: '配额调度总控',
        onClose: () => dismiss(state),
        onSuspend() {
          if (session !== state) return;
          state.suspended = true;
          stop(state);
          renderDispatch(state);
        },
        onResume() {
          if (session !== state || !state.suspended) return;
          state.suspended = false;
          render(state);
          startClock(state);
          return refresh();
        },
      });
      if (mounted === false) {
        dismiss(state);
        return openView({trigger, initialTab}, null);
      }
    } else {
      modal.addEventListener('cancel', event => {
        event.preventDefault();
        close();
      });
      modal.addEventListener('close', () => dismiss(state));
      document.body.appendChild(modal);
      if (typeof modal.showModal === 'function') modal.showModal();
      else modal.setAttribute('open', '');
    }
    render(state);
    startClock(state);
    find(state, '#qcc-tab-' + state.tab).focus?.();
    return refresh();
  }

  function getState() {
    return {open: Boolean(session), tab: session?.tab ?? 'pools', overview: session?.overview ?? null,
      lastDispatch: session?.lastDispatch ?? null};
  }

  function renderSettingsQuotaCard(container, overview, {feedback = '', feedbackState = ''} = {}) {
    const pools = list(overview?.pools);
    const miniPool = pools.find(p => p.id === 'minimax_5h') || {};
    const codexPool = pools.find(p => p.id === 'codex_weekly') || {};
    const miniLive = miniPool.live || {};
    const codexLive = codexPool.live || {};
    const charter = overview?.charter || {};
    const offPeakOnly = miniLive.minimax_off_peak_only ?? charter.minimax_off_peak_only ?? true;
    const activeRaw = miniLive.minimax_active_hours_raw || charter.minimax_active_hours || '23-19';
    const activeLabel = miniLive.minimax_active_hours || (offPeakOnly ? '23:00–20:00' : '全天不限（含 20:00–23:00 高峰 1×）');
    const nightlyRaw = miniLive.nightly_ingest_window_raw || charter.nightly_ingest_window || '0-4';
    const miniStatus = miniPool.mode === 'flush' ? 'FLUSH 清仓中'
      : miniLive.phase === 'WAITING_OFF_PEAK' ? '🌙 闲时待机'
        : miniLive.phase || '未运行';
    const miniTone = miniLive.phase === 'WAITING_OFF_PEAK' ? 'granted'
      : /WAIT|LIMIT|EXHAUST/i.test(String(miniStatus)) ? 'warn'
        : miniLive.running ? 'safe' : '';
    const miniDesc = !offPeakOnly
      ? '⚡ 全天不限（含 20:00–23:00 高峰 1×）'
      : miniLive.phase === 'WAITING_OFF_PEAK'
        ? `🌙 蓄力避峰 · 零探测待机${miniLive.next_active_at ? `（下次恢复 ${formatResetAt(miniLive.next_active_at)}）` : ''}`
        : miniLive.minimax_in_off_peak
          ? '🌙 当前 23:00–09:00 闲时 2× 生效中'
          : '🌙 白天 1× 运行 · 20:00–23:00 自动留给 23:00 2×';
    const codexRem = Number.isFinite(codexPool.effective_remaining_pct) ? `${metric(codexPool.effective_remaining_pct, '%')}` : '待校准';
    const codexReset = formatResetAt(codexLive.next_reset_at || codexPool.next_reset_at);

    container.innerHTML = `
      <div class="settings-quota-pools">
        <div class="settings-quota-tile" data-qcc-settings-pool="minimax_5h">
          <div class="settings-quota-tile-head">
            <strong>MiniMax Code</strong>
            <span class="settings-quota-badge"${miniTone ? ` data-tone="${miniTone}"` : ''}>${escapeHtml(miniStatus)}</span>
          </div>
          <div class="settings-quota-meta">${escapeHtml(miniDesc)}</div>
          <div class="settings-quota-meta">窗口 ${escapeHtml(activeLabel)} · 本窗 ${metric(miniLive.window_total_tokens)} Token · 重置 ${escapeHtml(formatResetAt(miniLive.next_reset_at || miniPool.next_reset_at))}</div>
          <div class="llm-chip-row">
            <button type="button" class="llm-chip" data-qcc-settings-action="minimax-toggle" data-qcc-daemon-action="${miniLive.running ? 'stop' : 'start'}">${miniLive.running ? '⏹ 停止守护进程' : '▶ 启动守护进程'}</button>
            <button type="button" class="llm-chip" data-qcc-settings-action="refresh">刷新状态</button>
          </div>
        </div>
        <div class="settings-quota-tile" data-qcc-settings-pool="codex_weekly">
          <div class="settings-quota-tile-head">
            <strong>Codex CLI</strong>
            <span class="settings-quota-badge"${Number.isFinite(codexPool.effective_remaining_pct) ? ' data-tone="safe"' : ''}>剩余 ${escapeHtml(codexRem)}</span>
          </div>
          <div class="settings-quota-meta">7 天周窗口 · 优先用于白天主线编码与验证</div>
          <div class="settings-quota-meta">下次重置 ${escapeHtml(codexReset)}</div>
        </div>
      </div>
      <div class="settings-quota-inline-form" data-qcc-settings-form>
        <label class="settings-quota-check">
          <input type="checkbox" name="minimax_off_peak_only"${offPeakOnly ? ' checked' : ''}>
          <span>启用 MiniMax 错峰门控（避免 20:00–23:00 提前消耗，留给 23:00 2×）</span>
        </label>
        <div class="llm-chip-row">
          <button type="button" class="llm-chip" data-qcc-preset-hours="23-19">23-19（全天 8× 推荐）</button>
          <button type="button" class="llm-chip" data-qcc-preset-hours="23-8">23-8（仅闲时 2×）</button>
          <button type="button" class="llm-chip" data-qcc-preset-hours="00-23">全天不限</button>
        </div>
        <div class="settings-quota-inline-fields">
          <label>MiniMax 运行小时（24h）
            <input type="text" name="minimax_active_hours" value="${escapeHtml(activeRaw)}" placeholder="23-19">
          </label>
          <label>夜间新论文专窗（24h）
            <input type="text" name="nightly_ingest_window" value="${escapeHtml(nightlyRaw)}" placeholder="0-4">
          </label>
          <div class="llm-chip-row">
            <button type="button" class="llm-chip openai-auth-primary" data-qcc-settings-action="save-schedule">保存错峰策略</button>
          </div>
        </div>
        <span class="settings-quota-feedback" role="status"${feedbackState ? ` data-state="${escapeHtml(feedbackState)}"` : ''}${feedback ? '' : ' hidden'}>${escapeHtml(feedback)}</span>
      </div>
    `;
  }

  async function mountSettingsCard(container) {
    if (!container) return;
    if (!container.dataset.qccSettingsBound) {
      container.dataset.qccSettingsBound = '1';
      container._qccOverview = null;
      container.addEventListener('click', async event => {
        const presetBtn = event.target?.closest?.('[data-qcc-preset-hours]');
        if (presetBtn) {
          const preset = presetBtn.dataset.qccPresetHours;
          const toggle = input(container, 'minimax_off_peak_only');
          const hoursInput = input(container, 'minimax_active_hours');
          const nightlyInput = input(container, 'nightly_ingest_window');
          if (preset === '00-23') {
            if (toggle) toggle.checked = false;
            if (hoursInput) hoursInput.value = '00-23';
          } else {
            if (toggle) toggle.checked = true;
            if (hoursInput) hoursInput.value = preset;
            if (nightlyInput) nightlyInput.value = preset === '23-19' ? '0-4' : '23-8';
          }
          return;
        }
        const actionBtn = event.target?.closest?.('[data-qcc-settings-action]');
        if (!actionBtn) return;
        const action = actionBtn.dataset.qccSettingsAction;
        if (action === 'refresh') {
          return mountSettingsCard(container);
        }
        if (action === 'minimax-toggle') {
          const daemonAction = actionBtn.dataset.qccDaemonAction || 'start';
          actionBtn.disabled = true;
          try {
            const resp = await fetch(CENTER + '/minimax/control', {
              method: 'POST', credentials: 'same-origin', cache: 'no-store',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({action: daemonAction}),
            });
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            await mountSettingsCard(container);
          } catch (err) {
            const fb = container.querySelector('.settings-quota-feedback');
            if (fb) {
              fb.textContent = '守护进程操作失败：' + (err.message || '服务不可用');
              fb.dataset.state = 'error';
              fb.hidden = false;
            }
          } finally {
            actionBtn.disabled = false;
          }
          return;
        }
        if (action === 'save-schedule') {
          const base = container._qccOverview?.charter || {};
          const toggle = input(container, 'minimax_off_peak_only');
          const hoursInput = input(container, 'minimax_active_hours');
          const nightlyInput = input(container, 'nightly_ingest_window');
          const payload = {
            allowed_project_ids: list(base.allowed_project_ids),
            allow_codebase_audit: base.allow_codebase_audit ?? true,
            allow_four_part_backfill: base.allow_four_part_backfill ?? true,
            allow_frontier_exploration: base.allow_frontier_exploration ?? true, allow_ultra_dossiers: base.allow_ultra_dossiers ?? false,
            allow_iterative_research: base.allow_iterative_research ?? true, allow_trending_web_radar: base.allow_trending_web_radar ?? true,
            exploration_ratio_pct: base.exploration_ratio_pct ?? 30,
            redlines: list(base.redlines),
            custom_focus: base.custom_focus ?? '',
            nightly_ingest_enabled: base.nightly_ingest_enabled ?? true,
            nightly_ingest_window: (nightlyInput?.value || base.nightly_ingest_window || '0-4').trim(),
            nightly_ingest_max_papers: base.nightly_ingest_max_papers ?? 24,
            minimax_off_peak_only: Boolean(toggle?.checked),
            minimax_active_hours: (hoursInput?.value || base.minimax_active_hours || '23-19').trim(),
          };
          actionBtn.disabled = true;
          try {
            const resp = await fetch(CENTER + '/charter', {
              method: 'PUT', credentials: 'same-origin', cache: 'no-store',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify(payload),
            });
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            const refreshed = await fetch(CENTER + '/overview', {credentials: 'same-origin', cache: 'no-store'});
            if (refreshed.ok) {
              const data = await refreshed.json();
              container._qccOverview = data;
              renderSettingsQuotaCard(container, data, {
                feedback: '✓ 错峰策略已保存，守护进程将在 60 秒内热生效',
                feedbackState: 'ok',
              });
            }
          } catch (err) {
            const fb = container.querySelector('.settings-quota-feedback');
            if (fb) {
              fb.textContent = '保存失败：' + (err.message || '请检查小时格式（如 23-19）');
              fb.dataset.state = 'error';
              fb.hidden = false;
            }
          } finally {
            actionBtn.disabled = false;
          }
        }
      });
    }
    try {
      const resp = await fetch(CENTER + '/overview', {credentials: 'same-origin', cache: 'no-store'});
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      container._qccOverview = data;
      renderSettingsQuotaCard(container, data);
    } catch {
      container.innerHTML = '<p class="field-hint">暂未读取到实时额度，可直接点击下方按钮打开完整额度管理中心。</p>';
    }
  }

  window.QuotaCommandCenter = {open, close, refresh, getState, mountSettingsCard};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO,
    title: '配额调度总控',
    navId: '',
    popoverId: 'quota-command',
    popoverLabel: '⚡ 配额调度总控',
    popoverGroup: 'quota',
    commandId: 'quota-command',
    commandTitle: '打开多模型配额调度与探索总控',
    commandKeywords: 'quota drain flush pool minimax codex gemini antigravity 配额 调度 清仓 探索 算力 pq qc',
    order: 65,
    open,
  });
})();
