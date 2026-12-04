/* SuperAgent 指挥中心与审批收件箱。 */
(() => {
  'use strict';

  const API = '/api/superagent';
  const STUDIO_ID = 'superagent';
  const MODAL_ID = 'superagent-modal';
  const STYLE_ID = 'sa-styles';
  const TABS = [
    ['router', '🎯 Router 派单与任务池'], ['approvals', '📥 待我拍板收件箱'],
    ['thread', '🧵 线程订阅与追问'], ['watchdog', '🛡️ Watchdog 看门狗'],
  ];
  const FILTERS = [
    ['', '全部'], ['running', '运行中'], ['waiting_approval', '待拍板'],
    ['completed', '已完成'], ['attention', '异常'],
  ];
  const EXAMPLES = [
    ['论文调研 + 代码审计 + Rebuttal', '请并行调研近期推理加速论文、审计本项目的实验代码，并起草 Rebuttal 大纲。'],
    ['复现实验 + 基线对比', '请并行整理复现实验所需的环境和数据，并列出基线模型和比较指标。'],
    ['核查引用 + 设计消融', '请核查稿件中的关键引用，并为主要假设设计消融实验。'],
  ];
  const STATUSES = new Map([
    ['queued', ['排队中', 'neutral']], ['running', ['运行中', 'info']],
    ['waiting_approval', ['待拍板', 'warning']], ['completed', ['已完成', 'success']],
    ['failed', ['失败', 'error']], ['needs_attention', ['需要处理', 'error']],
    ['cancelled', ['已取消', 'neutral']], ['pending', ['待审批', 'warning']],
    ['approved', ['已批准', 'success']], ['rejected', ['已拒绝', 'neutral']],
    ['revision_requested', ['已打回', 'info']],
  ]);
  const RISKS = new Map([['high', ['高风险', 'error']], ['medium', ['中风险', 'warning']], ['low', ['低风险', 'success']]]);
  const ROLES = new Map([
    ['user', ['我', 'info']], ['worker', ['Worker', 'success']],
    ['watchdog', ['Watchdog', 'warning']], ['approval', ['审批', 'neutral']], ['router', ['Router', 'neutral']],
  ]);
  const WATCHDOG_ACTIONS = new Map([
    ['stall_detected', '心跳停滞'], ['timeout_detected', '执行超时'], ['auto_recovered', '自动恢复'],
    ['escalated', '转人工处理'], ['crash_recovered', '重启后恢复'],
  ]);
  const DECISIONS = new Map([
    ['approve', ['✅ 批准落地', '已记录批准决定。']],
    ['request_revision', ['🔁 打回修改', '修改意见已送回原 Worker。']],
    ['reject', ['✕ 拒绝并回收', '已拒绝并请求回收工作区。']],
  ]);
  const CANCELLABLE = new Set(['queued', 'running', 'waiting_approval', 'needs_attention']);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const string = value => typeof value === 'string' ? value : '';
  const list = value => Array.isArray(value) ? value : [];
  const count = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
  const timestamp = value => Number.isFinite(value) ? value * 1000 : Date.parse(string(value));
  const timeText = value => Number.isFinite(value)
    ? new Date(timestamp(value)).toLocaleString('zh-CN', {hour12: false}) : string(value) || '—';
  const rows = (value, key) => list(value).filter(row => string(row?.[key]));
  const statusText = value => value === true ? '运行中' : value === false ? '已停止' : '状态未知';
  const muted = text => `<p class="sa-muted">${escapeHtml(text)}</p>`;
  const badge = ([label, tone]) => `<span class="sa-badge sa-${tone}">${escapeHtml(label)}</span>`;
  const statusBadge = status => badge(STATUSES.get(status) || [status || '未知状态', 'neutral']);
  const taskPath = id => '/tasks/' + encodeURIComponent(id);
  const taskKey = id => 'task:' + id;
  const threadKey = id => 'thread:' + id;
  const feedback = id => `<p id="sa-${id}" class="sa-feedback" role="status"></p>`;
  const field = (label, text) => text ? `<p><strong>${label}</strong> ${escapeHtml(text)}</p>` : '';
  const preview = (label, text, key) => text ? `<details data-sa-preserve="${escapeHtml(key)}">
    <summary>${label}</summary><pre>${escapeHtml(text)}</pre></details>` : '';
  const button = (action, label, value = '', attrs = '') =>
    `<button type="button" data-sa-action="${action}" data-sa-value="${escapeHtml(value)}"${attrs}>${escapeHtml(label)}</button>`;
  const mutationAttrs = key => ` data-sa-mutation="${escapeHtml(key)}"`;
  const preserve = key => ` data-sa-preserve="${escapeHtml(key)}"`;
  let session = null;
  let epoch = 0;
  let topbarPill, topbarRequest, topbarTimer = null;
  let overviewRevision = 0, badgeRevision = 0;

  const CSS = `
    #shell-superagent-pill {
      display:inline-flex; align-items:center; gap:5px; flex:none; min-height:26px;
      padding:2px 7px; border:1px solid var(--cursor-hairline,var(--border)); border-radius:6px;
      background:var(--bg-elevated); color:var(--fg); font:inherit; font-size:12px;
      white-space:nowrap; cursor:pointer;
    }
    #shell-superagent-pill:hover {background:var(--bg-hover); color:var(--fg-strong);}
    #shell-superagent-pill:focus-visible {outline:2px solid var(--focus-ring,var(--accent)); outline-offset:2px;}
    #shell-sa-badge {
      padding:0 5px; border-radius:4px; line-height:18px;
      color:var(--accent); background:color-mix(in srgb,var(--accent) 13%,transparent);
      font-size:11px; font-variant-numeric:tabular-nums;
    }
    #shell-sa-badge[data-alert="true"] {
      color:var(--warning,#b45309); background:color-mix(in srgb,var(--warning,#b45309) 16%,transparent);
      font-weight:600;
    }
    #shell-sa-badge[hidden] {display:none!important;}
    #superagent-modal {
      box-sizing:border-box; width:min(1120px,calc(100vw - 28px)); height:min(860px,calc(100vh - 28px));
      height:min(860px,calc(100dvh - 28px)); max-width:none; max-height:none; margin:auto; padding:0;
      overflow:hidden; border:1px solid var(--border-strong); border-radius:14px;
      color:var(--fg); background:var(--bg); box-shadow:0 20px 72px #0006; font:14px/1.5 var(--font-ui,system-ui);
    }
    #superagent-modal[open] {display:flex; flex-direction:column;}
    #superagent-modal::backdrop {background:#0007;}
    #superagent-modal *, #superagent-modal *::before {box-sizing:border-box;}
    #superagent-modal [hidden] {display:none!important;}
    #superagent-modal :is(h2,h3,h4,p,pre,dl,dd,ol) {margin:0;}
    #superagent-modal h2 {font-size:18px; color:var(--fg-strong);}
    #superagent-modal :is(h3,h4) {font-size:14px; color:var(--fg-strong);}
    #superagent-modal button, #superagent-modal textarea, #superagent-modal select {
      font:inherit; color:var(--fg); background:var(--bg-input); border:1px solid var(--border);
      border-radius:7px; padding:6px 9px; max-width:100%;
    }
    #superagent-modal button {font-size:12px; min-height:32px; cursor:pointer;}
    #superagent-modal button:hover:not(:disabled) {background:var(--bg-hover); border-color:var(--border-strong);}
    #superagent-modal button:disabled {opacity:.55; cursor:default;}
    #superagent-modal button.sa-primary {background:var(--fg-strong); color:var(--bg); font-weight:650;}
    #superagent-modal button.sa-primary:hover:not(:disabled) {background:var(--fg);}
    #superagent-modal :focus-visible {outline:2px solid var(--focus-ring,var(--accent)); outline-offset:2px;}
    #superagent-modal textarea {width:100%; min-height:52px; resize:vertical;}
    #superagent-modal input[type=checkbox], #superagent-modal progress {accent-color:var(--accent);}
    #superagent-modal details summary {color:var(--fg-strong); cursor:pointer;}
    #superagent-modal pre {max-height:280px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere;
      padding:8px 10px; border-radius:7px; background:var(--bg-code,var(--bg-input)); font:12px/1.6 var(--font-mono,monospace);}
    #superagent-modal details pre {margin-block-start:6px;}
    .sa-row {display:flex; align-items:center; flex-wrap:wrap; gap:6px 10px; min-width:0;}
    .sa-stack {display:grid; align-content:start; gap:10px; min-width:0;}
    .sa-heading {justify-content:space-between;}
    .sa-header {padding:12px 18px; background:var(--bg-elevated); border-bottom:1px solid var(--border);}
    .sa-summary {font-size:12px; color:var(--fg-dim);}
    .sa-tabs {padding:6px 18px; border-bottom:1px solid var(--border); gap:4px;}
    #superagent-modal .sa-tabs button {background:transparent; border-color:transparent;}
    #superagent-modal :is(.sa-tabs,.sa-filters) :is([aria-selected=true],[aria-pressed=true]) {
      background:var(--bg-active); border-color:var(--border-strong); font-weight:650;
    }
    .sa-body {flex:1; min-height:0; overflow:auto; padding:14px 18px 18px;}
    .sa-card {padding:12px; border:1px solid var(--border); border-radius:10px; background:var(--bg-elevated);
      overflow-wrap:anywhere;}
    .sa-card-grid {display:grid; grid-template-columns:repeat(auto-fit,minmax(min(340px,100%),1fr)); gap:10px;}
    .sa-field {display:grid; gap:4px;}
    .sa-muted, .sa-feedback {font-size:12px; color:var(--fg-dim); overflow-wrap:anywhere;}
    .sa-feedback {white-space:pre-wrap;}
    .sa-feedback:empty {display:none;}
    .sa-feedback[data-kind=error], .sa-error {color:var(--error);}
    .sa-warning {color:var(--warning);}
    .sa-success {color:var(--success);}
    .sa-info {color:var(--info);}
    .sa-badge {border:1px solid currentColor; border-radius:99px; padding:1px 7px; font-size:11px;}
    #sa-pending-approvals {margin-inline-start:3px; font-weight:650; color:var(--warning);}
    .sa-task-progress {height:6px; width:min(170px,100%);}
    .sa-messages {list-style:none; padding:0;}
    .sa-message {border-inline-start:3px solid currentColor;}
    .sa-message p {white-space:pre-wrap; color:var(--fg);}
    .sa-table-wrap {overflow:auto;}
    .sa-table {width:100%; border-collapse:collapse; font-size:12px; overflow-wrap:anywhere;}
    .sa-table :is(th,td) {text-align:start; vertical-align:top; border-bottom:1px solid var(--border); padding:7px 9px;}
    .sa-table th {color:var(--fg-strong);}
    .sa-table td:last-child {white-space:pre-wrap;}
    .sa-metrics {display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px;}
    .sa-metrics dt {font-size:12px; color:var(--fg-dim);}
    .sa-metrics dd {font-size:16px; font-weight:650; color:var(--fg-strong);}
    @media (max-width:600px) {
      .sa-header,.sa-tabs,.sa-body {padding-inline:10px;}
      .sa-metrics {grid-template-columns:repeat(2,minmax(0,1fr));}
    }
    @container studio-canvas (max-width:600px) {
      .sa-header,.sa-tabs,.sa-body {padding-inline:10px;}
      .sa-metrics {grid-template-columns:repeat(2,minmax(0,1fr));}
    }
  `;

  const markup = `
    <header class="sa-header sa-stack">
      <div class="sa-row sa-heading"><h2 id="sa-title">SuperAgent 指挥中心</h2>
        <div class="sa-row">
          ${button('open-agent-hub', '🤖 多 Agent 协同')}
          ${button('open-subagent-squads', '👥 子智能体与小队')}
          ${button('open-multi-option', '🔀 多方案对比')}
          ${button('sweep', '🛡️ 立即巡检', '', ' id="sa-sweep-header"' + mutationAttrs('sweep'))}
          ${button('refresh', '刷新', '', ' id="sa-refresh"')}
          ${button('close', '关闭', '', ' id="sa-close" autofocus')}
        </div>
      </div>
      <div class="sa-row sa-summary" aria-label="系统状态">
        <span>Router <strong id="sa-router-status">连接中</strong></span>
        <span>运行中 Worker <strong id="sa-running-count">—</strong></span>
        <button id="sa-inbox" type="button" data-sa-action="inbox">🔔 待我拍板 <span id="sa-pending-approvals">—</span></button>
        <span>Watchdog <strong id="sa-watchdog-state">状态未知</strong></span>
      </div>
      ${feedback('sweep-feedback')}
    </header>
    <nav class="sa-row sa-tabs" role="tablist" aria-label="指挥中心功能">
      ${TABS.map(([tab, label]) => button('tab', label, tab, ` id="sa-tab-${tab}" role="tab"
        aria-controls="sa-panel-${tab}" aria-selected="false" tabindex="-1"`)).join('')}
    </nav>
    <div class="sa-body sa-stack">
      ${feedback('load-feedback')}
      <section id="sa-panel-router" role="tabpanel" aria-labelledby="sa-tab-router" class="sa-stack" hidden>
        <form id="sa-dispatch-form" class="sa-stack sa-card">
          <label class="sa-field" for="sa-dispatch-input"><strong>科研目标</strong>
            <textarea id="sa-dispatch-input" rows="3" placeholder="描述需要并行处理的科研任务"></textarea></label>
          <div class="sa-row" aria-label="示例任务">
            ${EXAMPLES.map(([label], index) => button('example', label, index)).join('')}
          </div>
          <div class="sa-row sa-heading">
            <label><input id="sa-auto-split" type="checkbox" checked> 自动拆分为多 Worker 并行</label>
            <button id="sa-dispatch-submit" type="submit" class="sa-primary" data-sa-mutation="dispatch">🚀 派发给 Router</button>
          </div>
          ${feedback('dispatch-feedback')}
        </form>
        <div class="sa-row sa-heading"><h3>Worker 任务池</h3>
          <div class="sa-row sa-filters" role="group" aria-label="任务状态">
            ${FILTERS.map(([value, label]) => button('task-filter', label, value, ` aria-pressed="${value === ''}"`)).join('')}
          </div>
        </div>
        ${feedback('task-feedback')}
        <div id="sa-task-list" class="sa-card-grid">${muted('正在读取任务…')}</div>
      </section>
      <section id="sa-panel-approvals" role="tabpanel" aria-labelledby="sa-tab-approvals" class="sa-stack" hidden>
        <div class="sa-row sa-filters" role="group" aria-label="审批范围">
          ${button('approval-filter', '待审批', 'pending', ' aria-pressed="true"')}
          ${button('approval-filter', '全部历史', '', ' aria-pressed="false"')}
        </div>
        ${feedback('approval-feedback')}
        <div id="sa-approval-list" class="sa-stack">${muted('正在读取审批…')}</div>
      </section>
      <section id="sa-panel-thread" role="tabpanel" aria-labelledby="sa-tab-thread" class="sa-stack" hidden>
        <label class="sa-field" for="sa-thread-select">Worker 线程
          <select id="sa-thread-select" disabled><option value="">暂无可用线程</option></select></label>
        <div id="sa-thread-detail" class="sa-stack">${muted('请选择一个 Worker 线程。')}</div>
        <form id="sa-thread-form" class="sa-stack sa-card">
          <label class="sa-field" for="sa-thread-input">追问原 Worker
            <textarea id="sa-thread-input" rows="2" disabled></textarea></label>
          <div class="sa-row">
            <button id="sa-thread-send" type="submit" class="sa-primary" disabled>发送给原 Worker</button>
          </div>
          <div id="sa-thread-approval" class="sa-row" hidden>
            ${muted('该 Worker 有待审批事项。请在收件箱提交修改意见。')}
            ${button('inbox', '打开待审批收件箱')}
          </div>
          ${feedback('thread-feedback')}
        </form>
      </section>
      <section id="sa-panel-watchdog" role="tabpanel" aria-labelledby="sa-tab-watchdog" class="sa-stack" hidden>
        <div class="sa-row">${button('sweep', '立即执行一次巡检', '', ' id="sa-sweep"' + mutationAttrs('sweep'))}</div>
        <div id="sa-watchdog-status" class="sa-stack">${muted('正在读取 Watchdog 状态…')}</div>
      </section>
    </div>`;

  function setFeedback(owner, id, text, kind = '') {
    const el = owner.el(id);
    if (el.textContent !== text) el.textContent = text;
    el.dataset.kind = kind;
  }

  function installStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  function paintTopbarBadge(overview, revision) {
    if (!topbarPill?.isConnected || !overview || revision < badgeRevision) return;
    const sidebar = topbarPill.id === 'nav-studio-control';
    const badge = topbarPill.querySelector(sidebar ? '#nav-sa-badge' : '#shell-sa-badge');
    if (!badge) return;
    const pending = overview.pending_approval_count ?? overview.pending_approvals ?? 0;
    const running = overview.running_count ?? overview.counts?.running ?? 0;
    badgeRevision = revision;
    topbarPill.dataset.pending = pending > 0 ? String(pending) : '0';
    badge.dataset.alert = String(pending > 0);
    const label = pending > 0 ? (sidebar ? '待审 ' : '待拍板 ') + pending
      : !sidebar && running > 0 ? '运行中 ' + running : '';
    if (badge.textContent !== label) badge.textContent = label;
    badge.hidden = !label;
  }

  async function refreshTopbarBadge() {
    const pill = topbarPill;
    if (!pill?.isConnected) return;
    topbarRequest?.abort();
    const pending = topbarRequest = new AbortController();
    const revision = ++overviewRevision;
    try {
      const response = await fetch(API + '/overview', {
        method: 'GET', credentials: 'same-origin', cache: 'no-store', signal: pending.signal,
      });
      if (!response.ok) return;
      const overview = await response.json();
      if (topbarPill === pill && !pending.signal.aborted) paintTopbarBadge(overview, revision);
    } catch {
      // 保留上次成功读取的计数。
    } finally {
      if (topbarRequest === pending) topbarRequest = null;
    }
  }

  function syncTopbarPolling() {
    if (!topbarPill?.isConnected || document.visibilityState === 'hidden') {
      clearInterval(topbarTimer);
      topbarTimer = null;
      topbarRequest?.abort();
      if (!topbarPill?.isConnected) {
        document.removeEventListener('visibilitychange', syncTopbarPolling);
        topbarPill = null;
      }
      return;
    }
    if (topbarTimer !== null) return;
    void refreshTopbarBadge();
    topbarTimer = setInterval(() => {
      if (topbarPill?.isConnected && document.visibilityState !== 'hidden') void refreshTopbarBadge();
      else syncTopbarPolling();
    }, 30000);
  }

  function mountTopbar() {
    const tabbar = document.getElementById('tabbar');
    const nav = tabbar ? null : document.getElementById('nav-studio-control');
    if (!tabbar && !nav?.querySelector('#nav-sa-badge')) return null;
    if (topbarPill?.isConnected) return topbarPill;
    if (topbarPill) syncTopbarPolling();
    installStyles();
    const pill = nav || document.createElement('button');
    pill.dataset.pending = '0';
    if (!window.StudioHost?.canEmbed?.()) pill.setAttribute('aria-haspopup', 'dialog');
    const openFromPill = () => open({trigger: pill, initialTab: Number(pill.dataset.pending) > 0 ? 'approvals' : 'router'});
    if (nav) {
      nav.addEventListener('click', event => {
        if (Number(nav.dataset.pending) === 0 && typeof nav.onclick === 'function') return;
        event.stopImmediatePropagation();
        return openFromPill();
      }, true);
    } else {
      pill.id = 'shell-superagent-pill';
      pill.type = 'button';
      pill.title = '打开 SuperAgent 总控';
      pill.innerHTML = '<span>SuperAgent</span><span id="shell-sa-badge" data-alert="false" hidden></span>';
      pill.addEventListener('click', openFromPill);
      const gpu = tabbar.querySelector('#shell-gpu-pill');
      const anchor = gpu || tabbar.querySelector('.tabbar-spacer');
      tabbar.insertBefore(pill, anchor ? anchor.nextSibling : tabbar.querySelector('#act-chat'));
    }
    topbarPill = pill;
    if (session) paintTopbarBadge(session.overview, session.overviewRevision);
    document.addEventListener('visibilitychange', syncTopbarPolling);
    syncTopbarPolling();
    return pill;
  }

  // 内容未变时保留节点。变动时恢复预览和键盘焦点，批注草稿由收件箱单独保存。
  function updateMarkup(owner, id, html) {
    if (owner.markup.get(id) === html) return;
    owner.markup.set(id, html);
    const host = owner.el(id);
    const previous = host.querySelectorAll('[data-sa-preserve]');
    const active = document.activeElement;
    const focus = Array.from(previous).find(el => el === active || el === active?.parentElement);
    const open = new Set(Array.from(previous).filter(el => el.open).map(el => el.dataset.saPreserve));
    host.innerHTML = html;
    for (const el of host.querySelectorAll('[data-sa-preserve]')) {
      if (open.has(el.dataset.saPreserve)) el.open = true;
      if ('saNote' in el.dataset) el.value = owner.notes.get(el.dataset.saNote) || '';
      if (focus && el.dataset.saPreserve === focus.dataset.saPreserve && !el.disabled) {
        (el.querySelector('summary') || el).focus({preventScroll: true});
        if (focus.selectionStart != null) el.setSelectionRange(focus.selectionStart, focus.selectionEnd);
      }
    }
  }

  function renderOverview(owner) {
    const overview = owner.overview;
    owner.el('router-status').textContent = owner.errors.has('overview')
      ? '连接失败'
      : !overview
        ? '连接中'
        : overview.router_configured === true
          ? '在线'
          : overview.router_configured === false
            ? '未配置路由器（仅本地任务）'
            : '总控服务可达 · 路由配置未声明';
    owner.el('running-count').textContent = count(overview?.counts?.running ?? overview?.running_count);
    owner.el('pending-approvals').textContent = count(overview?.pending_approvals ?? overview?.pending_approval_count);
    owner.el('watchdog-state').textContent = statusText((overview?.watchdog || owner.watchdog)?.running);
    paintTopbarBadge(overview, owner.overviewRevision);
  }

  function taskCard(task) {
    const id = task.task_id;
    const model = [task.provider, task.model_name].filter(Boolean).join(' / ');
    const progress = Number.isFinite(task.progress_pct) ? Math.max(0, Math.min(100, task.progress_pct)) : null;
    return `<article class="sa-card sa-stack" data-sa-task="${escapeHtml(id)}">
      <div class="sa-row">${statusBadge(task.status)}<span class="sa-muted">${escapeHtml(task.kind || '未知任务类型')}</span></div>
      <h4>${escapeHtml(task.title || id)}</h4>
      <p class="sa-muted">${escapeHtml(task.workspace_mode || '隔离模式未知')}${task.workspace_reclaimed ? ' · 已回收' : ''}
        · ${escapeHtml(model || '模型未指定')} · ${count(task.tokens_used)} Token</p>
      <div class="sa-row"><span>${escapeHtml(task.current_step || '暂无当前步骤')}</span>
        ${progress === null ? '' : `<progress class="sa-task-progress" aria-label="任务进度" max="100" value="${progress}"></progress>
          <span class="sa-muted">${count(progress)}%</span>`}</div>
      ${task.error_message ? muted(task.error_message) : ''}
      <div class="sa-row">
        ${task.thread_id ? button('enter-thread', '🧵 进入线程追问', id, preserve('enter:' + id)) : ''}
        ${CANCELLABLE.has(task.status) ? button('cancel-task', '⏹ 取消', id, preserve('cancel:' + id) + mutationAttrs(taskKey(id))) : ''}
      </div>
    </article>`;
  }

  function taskFilters(filter) {
    return filter === 'attention' ? ['failed', 'needs_attention'] : [filter];
  }

  function renderTasks(owner) {
    const filters = taskFilters(owner.taskFilter);
    const tasks = filters.flatMap(filter => owner.tasks.get(filter) || []);
    if (filters.length > 1) tasks.sort((a, b) => timestamp(b.created_at) - timestamp(a.created_at));
    const ready = filters.every(filter => owner.tasks.has(filter));
    const failed = filters.some(filter => owner.errors.has('tasks:' + filter));
    updateMarkup(owner, 'task-list', tasks.slice(0, 50).map(taskCard).join('') || muted(ready ? '此筛选下暂无任务。' :
      failed ? '暂时无法读取任务。' : '正在读取任务…'));
    renderThreadPicker(owner);
    syncControls(owner);
  }

  function approvalCard(approval) {
    const id = approval.approval_id;
    const mutation = approval.task_id ? taskKey(approval.task_id) : 'approval:' + id;
    const artifacts = list(approval.artifacts).map(item => typeof item === 'string' ? item : JSON.stringify(item, null, 2)).join('\n');
    return `<article class="sa-card sa-stack" data-sa-approval="${escapeHtml(id)}">
      <div class="sa-row">${badge(RISKS.get(approval.risk_level) || [approval.risk_level || '风险未知', 'neutral'])}
        ${statusBadge(approval.status)}<span class="sa-muted">${count(approval.tokens_used)} Token</span></div>
      <h3>${escapeHtml(approval.title || approval.task_id || id)}</h3>
      ${field('审批原因', approval.reason)}${field('摘要', approval.summary)}
      ${preview('代码 Diff', approval.diff_preview, 'approval-diff:' + id)}
      ${preview('产物预览', artifacts, 'artifacts:' + id)}
      ${approval.status === 'pending' ? `<label class="sa-field">批注
        <textarea rows="2" data-sa-note="${escapeHtml(id)}"${preserve('note:' + id)}></textarea></label>
        <div class="sa-row">${Array.from(DECISIONS, ([decision, [label]]) => button('decide', label, id,
          ` data-sa-decision="${decision}"${preserve(decision + ':' + id)}${mutationAttrs(mutation)}` +
          (decision === 'approve' ? ' class="sa-primary"' : ''))).join('')}</div>` : field('审批批注', approval.decision_note)}
    </article>`;
  }

  function renderApprovals(owner) {
    const approvals = owner.approvals.get(owner.approvalFilter);
    updateMarkup(owner, 'approval-list', approvals?.map(approvalCard).join('') ||
      muted(approvals ? (owner.approvalFilter ? '暂无待审批事项。' : '暂无审批记录。') :
        owner.errors.has('approvals') ? '暂时无法读取审批。' : '正在读取审批…'));
    syncControls(owner);
  }

  function threadTasks(owner) {
    const tasks = new Map((owner.tasks.get('') || []).filter(task => task.thread_id).map(task => [task.task_id, task]));
    for (const [filter, group] of owner.tasks) {
      if (!filter) continue;
      for (const task of group) if (task.thread_id && !tasks.has(task.task_id)) tasks.set(task.task_id, task);
    }
    if (owner.selection && !tasks.has(owner.selection.task_id)) tasks.set(owner.selection.task_id, owner.selection);
    return tasks;
  }

  function renderThreadPicker(owner) {
    const tasks = threadTasks(owner);
    const select = owner.el('thread-select');
    updateMarkup(owner, 'thread-select', Array.from(tasks.values(), task =>
      `<option value="${escapeHtml(task.thread_id)}">${escapeHtml(task.title || task.task_id)} · ${escapeHtml(task.thread_id)}</option>`
    ).join('') || '<option value="">暂无可用线程</option>');
    select.value = owner.selection?.thread_id || '';
    select.disabled = tasks.size === 0;
    if (!owner.selection && owner.tab === 'thread' && tasks.size) return selectThread(owner, tasks.values().next().value);
  }

  function renderThread(owner) {
    const detail = owner.detail;
    if (!detail) {
      updateMarkup(owner, 'thread-detail', muted(owner.selection ?
        (owner.errors.has('detail') ? '暂时无法读取线程。' : '正在读取线程…') : '请选择一个 Worker 线程。'));
      syncControls(owner);
      return;
    }
    const task = detail.task;
    const messages = list(detail.messages).filter(Boolean).map(msg => {
      const [role, tone] = ROLES.get(msg.role) || [msg.role || '消息', 'neutral'];
      return `<li class="sa-card sa-stack sa-message sa-${tone}">
        <div class="sa-row"><strong>${escapeHtml(role)}</strong><time class="sa-muted">${escapeHtml(timeText(msg.ts))}</time></div>
        <p>${escapeHtml(msg.content)}</p></li>`;
    }).join('');
    updateMarkup(owner, 'thread-detail', `<article class="sa-card sa-stack">
      <div class="sa-row"><h3>${escapeHtml(task.title || task.task_id)}</h3>${statusBadge(task.status)}</div>
      ${field('摘要', task.result_summary || task.brief)}${field('工作区', task.workspace_path)}
      ${preview('产物正文', task.result_markdown, 'result:' + task.task_id)}
      ${preview('代码 Diff', task.diff_text, 'thread-diff:' + task.task_id)}
    </article><h3>线程消息</h3>${messages ? `<ol class="sa-stack sa-messages">${messages}</ol>` : muted('暂无线程消息。')}`);
    syncControls(owner);
  }

  function logTable(logs) {
    if (!logs.length) return muted('暂无巡检记录。');
    return `<div class="sa-table-wrap"><table class="sa-table">
      <thead><tr><th scope="col">时间</th><th scope="col">动作</th><th scope="col">详情</th></tr></thead>
      <tbody>${logs.filter(Boolean).map(log => {
        if (typeof log === 'string') return `<tr><td>—</td><td>—</td><td>${escapeHtml(log)}</td></tr>`;
        const time = timeText(log.ts ?? log.created_at ?? log.timestamp);
        const action = log.action || log.event || log.kind;
        const from = [log.from_provider, log.from_model].filter(Boolean).join(' / ');
        const to = [log.to_provider, log.to_model].filter(Boolean).join(' / ');
        const transition = [from, to].filter(Boolean).join(' → ');
        const description = [log.task_id, transition, log.detail || log.message, WATCHDOG_ACTIONS.get(log.detection) || log.detection]
          .filter(Boolean).join(' · ');
        return `<tr><td>${escapeHtml(time)}</td><td>${escapeHtml(WATCHDOG_ACTIONS.get(action) || action || '—')}</td>
          <td>${escapeHtml(description || JSON.stringify(log))}</td></tr>`;
      }).join('')}</tbody></table></div>`;
  }

  function renderWatchdog(owner) {
    const watchdog = owner.watchdog || owner.overview?.watchdog;
    const history = logTable(list(watchdog?.logs ?? watchdog?.recent_actions ?? watchdog?.recent_log));
    const actions = list(owner.sweep?.actions);
    updateMarkup(owner, 'watchdog-status', `<dl class="sa-card sa-metrics">
      <div><dt>运行状态</dt><dd>${statusText(watchdog?.running)}</dd></div>
      <div><dt>累计巡检</dt><dd>${count(watchdog?.sweeps)}</dd></div>
      <div><dt>上次巡检</dt><dd>${escapeHtml(timeText(watchdog?.last_sweep_at ?? watchdog?.last_sweep_ts))}</dd></div>
    </dl>${actions.length ? `<section class="sa-card sa-stack"><h3>本次巡检动作</h3>${logTable(actions)}</section>` : ''}
    <section class="sa-card sa-stack"><h3>历史告警与恢复日志</h3>${history}</section>`);
    renderOverview(owner);
  }

  function syncControls(owner) {
    for (const control of owner.modal.querySelectorAll('[data-sa-mutation]')) {
      control.disabled = owner.mutations.has(control.dataset.saMutation);
    }
    const threadId = owner.selection?.thread_id;
    const pendingApproval = hasPendingApproval(owner, threadId);
    owner.el('thread-input').disabled = !threadId;
    owner.el('thread-send').disabled = !threadId || pendingApproval || owner.mutations.has(threadKey(threadId));
    owner.el('thread-approval').hidden = !pendingApproval;
  }

  function hasPendingApproval(owner, threadId) {
    if (!threadId) return false;
    const detail = owner.detail?.task.thread_id === threadId ? owner.detail : null;
    const current = detail?.task ?? Array.from(threadTasks(owner).values()).find(task => task.thread_id === threadId);
    if (current?.status === 'waiting_approval') return true;
    const approvals = detail?.approvals ?? owner.approvals.get(owner.approvalFilter) ?? owner.approvals.get('pending');
    return list(approvals).some(row => row?.thread_id === threadId && row.status === 'pending');
  }

  function invalidate(owner, channel) {
    const pending = owner.requests.get(channel);
    owner.requests.delete(channel);
    pending?.controller.abort();
  }

  function request(owner, channel, path, body, apply, fail) {
    invalidate(owner, channel);
    const pending = {epoch: ++epoch, controller: new AbortController()};
    owner.requests.set(channel, pending);
    const {signal} = pending.controller;
    const current = () => session === owner && owner.requests.get(channel)?.epoch === pending.epoch;
    pending.promise = (async () => {
      try {
        const options = {method: 'GET', credentials: 'same-origin', cache: 'no-store', signal};
        if (body !== undefined) Object.assign(options, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
        });
        const response = await fetch(API + path, options);
        const data = await response.json().catch(() => null);
        if (!current()) return;
        if (!response.ok || data?.status !== 'ok') {
          throw new Error(string(data?.detail) || string(data?.detail?.[0]?.msg) || string(data?.message) ||
            `请求失败（HTTP ${response.status}）`);
        }
        apply(data);
        return data;
      } catch (error) {
        if (current()) fail(error);
      } finally {
        if (current()) owner.requests.delete(channel);
      }
    })();
    return pending.promise;
  }

  function renderLoadErrors(owner) {
    const channels = ['overview', ...taskFilters(owner.taskFilter).map(filter => 'tasks:' + filter), 'approvals'];
    if (owner.tab === 'thread') channels.push('detail');
    if (owner.tab === 'watchdog') channels.push('watchdog');
    const failures = [...new Set(channels.map(channel => owner.errors.get(channel)).filter(Boolean))];
    setFeedback(owner, 'load-feedback', failures.join('\n'), failures.length ? 'error' : '');
  }

  function read(owner, channel, path, label, apply, onFailure, poll) {
    if (owner.suspended) return;
    const pending = owner.requests.get(channel);
    if (poll && pending) return pending.promise;
    return request(owner, channel, path, undefined, data => {
      owner.errors.delete(channel);
      apply(data);
      renderLoadErrors(owner);
    }, error => {
      owner.errors.set(channel, `无法读取${label}。${error.message}`);
      onFailure?.(owner);
      renderLoadErrors(owner);
    });
  }

  function loadTasks(owner, filter, poll) {
    return read(owner, 'tasks:' + filter, `/tasks?status=${filter}&limit=50`, '任务', data => {
      owner.tasks.set(filter, rows(data.tasks, 'task_id'));
      renderTasks(owner);
    }, renderTasks, poll);
  }

  function loadApprovals(owner, poll) {
    const filter = owner.approvalFilter;
    return read(owner, 'approvals', '/approvals?status=' + filter, '审批收件箱', data => {
      owner.approvals.set(filter, rows(data.approvals, 'approval_id'));
      renderApprovals(owner);
    }, renderApprovals, poll);
  }

  function loadDetail(owner, poll) {
    const id = owner.selection?.task_id;
    if (!id) return;
    return read(owner, 'detail', taskPath(id), '线程详情', data => {
      if (data.task?.task_id !== id) throw new Error('服务返回了其他任务的详情。');
      owner.detail = data;
      renderThread(owner);
    }, renderThread, poll);
  }

  function loadWatchdog(owner, poll) {
    return read(owner, 'watchdog', '/watchdog/status', 'Watchdog 状态', data => {
      owner.watchdog = data;
      renderWatchdog(owner);
    }, null, poll);
  }

  function refreshSession(owner, poll = false, includeWatchdog = owner.tab === 'watchdog') {
    if (owner.suspended) return;
    const revision = ++overviewRevision;
    const overview = read(owner, 'overview', '/overview', '运行概览', data => {
      owner.overview = data;
      owner.overviewRevision = revision;
      renderWatchdog(owner);
    }, renderOverview, poll);
    const loads = [
      overview,
      ...Array.from(new Set(['', ...taskFilters(owner.taskFilter)]), filter => loadTasks(owner, filter, poll)),
      loadApprovals(owner, poll),
    ];
    if (owner.tab === 'thread') loads.push(loadDetail(owner, poll));
    if (includeWatchdog) loads.push(loadWatchdog(owner, poll));
    else loads.push(overview.then(data => {
      // Track 1 仅返回任务计数时，从状态接口补读 Watchdog 摘要。
      if (session === owner && data && !data.watchdog) return loadWatchdog(owner, true);
    }));
    return Promise.all(loads);
  }

  function refresh() {
    if (session) return refreshSession(session);
  }

  function selectThread(owner, task) {
    if (owner.selection?.task_id === task.task_id) return loadDetail(owner, true);
    const input = owner.el('thread-input');
    if (owner.selection) owner.drafts.set(owner.selection.task_id, input.value);
    invalidate(owner, 'detail');
    owner.errors.delete('detail');
    owner.selection = task;
    owner.detail = null;
    input.value = owner.drafts.get(task.task_id) || '';
    setFeedback(owner, 'thread-feedback', '');
    renderThreadPicker(owner);
    renderThread(owner);
    renderLoadErrors(owner);
    return loadDetail(owner);
  }

  function selectTab(owner, tab, focus = false, load = true) {
    owner.tab = tab;
    for (const [name] of TABS) {
      const selected = name === tab;
      const control = owner.el('tab-' + name);
      owner.el('panel-' + name).hidden = !selected;
      control.setAttribute('aria-selected', String(selected));
      control.tabIndex = selected ? 0 : -1;
      if (selected && focus) control.focus();
    }
    renderLoadErrors(owner);
    if (!load) return;
    if (tab === 'thread') return owner.selection ? loadDetail(owner, true) : renderThreadPicker(owner);
    if (tab === 'watchdog') return loadWatchdog(owner, true);
  }

  function chooseFilter(owner, type, value) {
    const approval = type === 'approval';
    owner[type + 'Filter'] = value;
    for (const control of owner.modal.querySelectorAll('[data-sa-action]')) {
      if (control.dataset.saAction === type + '-filter') {
        control.setAttribute('aria-pressed', String(control.dataset.saValue === value));
      }
    }
    if (approval) {
      owner.errors.delete('approvals');
      renderApprovals(owner);
      renderLoadErrors(owner);
      return loadApprovals(owner);
    }
    renderTasks(owner);
    renderLoadErrors(owner);
    return Promise.all(taskFilters(value).map(filter => loadTasks(owner, filter)));
  }

  function patchTasks(owner, updates) {
    if (!updates.length) return;
    const byId = new Map(updates.map(task => [task.task_id, task]));
    if (!owner.tasks.has('')) owner.tasks.set('', []);
    for (const [filter, tasks] of owner.tasks) {
      const known = new Set(tasks.map(task => task.task_id));
      const matches = task => !filter || task.status === filter;
      const additions = updates.filter(task => matches(task) && !known.has(task.task_id));
      owner.tasks.set(filter, [...additions, ...tasks.map(task => byId.get(task.task_id) || task).filter(matches)].slice(0, 50));
    }
    if (owner.detail && byId.has(owner.detail.task.task_id)) {
      owner.detail = {...owner.detail, task: byId.get(owner.detail.task.task_id)};
      renderThread(owner);
    }
    renderTasks(owner);
  }

  async function mutate(owner, key, path, body, feedbackId, pendingText, apply, {
    visible = () => true, watchdog = false,
  } = {}) {
    if (owner.mutations.has(key)) return;
    owner.mutations.add(key);
    syncControls(owner);
    if (visible()) setFeedback(owner, feedbackId, pendingText);
    const data = await request(owner, 'post:' + key, path, body, result => {
      // 写入之前启动的读取可能仍带着旧状态，先作废再更新当前视图。
      badgeRevision = ++overviewRevision;
      for (const channel of owner.requests.keys()) {
        if (!channel.startsWith('post:')) invalidate(owner, channel);
      }
      const message = apply(result);
      if (visible()) setFeedback(owner, feedbackId, message);
    }, error => {
      if (visible()) setFeedback(owner, feedbackId, `操作未完成。${error.message}`, 'error');
    });
    if (session !== owner) return;
    owner.mutations.delete(key);
    syncControls(owner);
    if (data) {
      if (owner.suspended) await refreshTopbarBadge();
      else await refreshSession(owner, false, watchdog || owner.tab === 'watchdog');
    }
    return data;
  }

  // 接线可传项目和入口线程上下文，也可直接用当前面板的输入控件。
  function dispatchGoal(text, options = {}) {
    const owner = session;
    if (!owner) return;
    const input = owner.el('dispatch-input');
    const submitted = input.value;
    const goal = string(text ?? submitted).trim();
    if (!goal) return setFeedback(owner, 'dispatch-feedback', '请输入要派发的科研目标。', 'error');
    const body = {
      text: goal, channel: 'web_ui',
      thread_id: string(options.thread_id ?? options.threadId ?? owner.context.threadId),
      project_id: string(options.project_id ?? options.projectId ?? owner.context.projectId),
      auto_split: options.auto_split ?? options.autoSplit ?? owner.el('auto-split').checked,
    };
    if (hasPendingApproval(owner, body.thread_id)) {
      return setFeedback(owner, 'dispatch-feedback', '该线程有待审批事项。请在收件箱提交修改意见。', 'error');
    }
    return mutate(owner, 'dispatch', '/dispatch', body, 'dispatch-feedback', 'Router 正在处理目标…', data => {
      const tasks = rows(data.tasks, 'task_id');
      patchTasks(owner, tasks);
      if (input.value === submitted && submitted.trim() === goal) input.value = '';
      const labels = new Map([
        ['dispatched', `已派发 ${count(tasks.length)} 个并行 Worker`],
        ['direct_reply', 'Router 直答'], ['thread_routed', '已发送到现有 Worker 线程'],
        ['ignored_noise', 'Router 已忽略这条消息'],
      ]);
      return [labels.get(data.decision) || 'Router 已处理目标', string(data.reply_text)].filter(Boolean).join('\n');
    });
  }

  function decideApproval(id, decision, note = '') {
    const owner = session;
    if (!owner || !string(id) || !DECISIONS.has(decision)) return;
    const comment = string(note).trim();
    if (decision === 'request_revision' && !comment) {
      return setFeedback(owner, 'approval-feedback', '请填写修改意见，再打回原 Worker。', 'error');
    }
    const approval = Array.from(owner.approvals.values()).flat().find(row => row.approval_id === id);
    if (approval && approval.status !== 'pending') return;
    const key = approval?.task_id ? taskKey(approval.task_id) : 'approval:' + id;
    const path = '/approvals/' + encodeURIComponent(id) + '/decide';
    return mutate(owner, key, path, {decision, note: comment}, 'approval-feedback', '正在提交审批决定…', data => {
      owner.notes.delete(id);
      for (const [filter, approvals] of owner.approvals) {
        owner.approvals.set(filter, approvals.flatMap(row => {
          if (row.approval_id !== id) return [row];
          return !filter && data.approval ? [data.approval] : [];
        }));
      }
      patchTasks(owner, rows([data.task], 'task_id'));
      renderApprovals(owner);
      return [DECISIONS.get(decision)[1], string(data.approval?.notice)].filter(Boolean).join('\n');
    });
  }

  function sendThreadFollowUp(threadId, text) {
    const owner = session;
    if (!owner) return;
    const input = owner.el('thread-input');
    const id = string(threadId ?? owner.selection?.thread_id);
    const submitted = input.value;
    const message = string(text ?? submitted).trim();
    if (!id || !message) return setFeedback(owner, 'thread-feedback', '请选择线程并输入追问内容。', 'error');
    // 待审批状态下，后端会把追问视为打回修改。由收件箱提交这个决定。
    if (hasPendingApproval(owner, id)) {
      return setFeedback(owner, 'thread-feedback', '请在收件箱提交修改意见。', 'error');
    }
    const visible = () => owner.selection?.thread_id === id && session === owner;
    const taskId = visible() ? owner.selection.task_id : null;
    return mutate(owner, threadKey(id), '/threads/' + encodeURIComponent(id) + '/message', {text: message},
      'thread-feedback', '正在发送追问…', data => {
        if (taskId && submitted.trim() === message) {
          if (visible() && input.value === submitted) input.value = '';
          if (owner.drafts.get(taskId) === submitted) owner.drafts.delete(taskId);
        }
        if (visible() && owner.detail && data.message) {
          const messages = list(owner.detail.messages);
          if (!messages.some(row => row?.msg_id === data.message.msg_id)) {
            owner.detail = {...owner.detail, messages: [...messages, data.message]};
            renderThread(owner);
          }
        }
        return '追问已发送给原 Worker。';
      }, {visible});
  }

  function cancelTask(owner, id) {
    const task = taskFilters(owner.taskFilter).flatMap(filter => owner.tasks.get(filter) || [])
      .find(row => row.task_id === id);
    if (!CANCELLABLE.has(task?.status)) return;
    return mutate(owner, taskKey(id), taskPath(id) + '/cancel', {}, 'task-feedback', '正在取消任务…', data => {
      patchTasks(owner, rows([data.task], 'task_id'));
      return '任务已取消。';
    });
  }

  function runWatchdogSweep() {
    const owner = session;
    if (!owner) return;
    return mutate(owner, 'sweep', '/watchdog/sweep', {}, 'sweep-feedback', 'Watchdog 正在巡检…', data => {
      owner.sweep = data;
      renderWatchdog(owner);
      return `巡检完成 · 检查 ${count(data.swept ?? data.checked)} 项 · 执行 ${count(list(data.actions).length)} 个动作`;
    }, {watchdog: true});
  }

  function handleClick(owner, event) {
    if (!owner.embedded && event.target === owner.modal) {
      const rect = owner.modal.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
      return;
    }
    const control = event.target.closest('[data-sa-action]');
    if (!control || control.disabled) return;
    const {saAction: action, saValue: value, saDecision: decision} = control.dataset;
    switch (action) {
      case 'close': return close();
      case 'refresh': return refresh();
      case 'sweep': return runWatchdogSweep();
      case 'open-agent-hub': return window.AgentHub?.openStudio?.();
      case 'open-subagent-squads': return window.SubagentSquadStudio?.open?.();
      case 'open-multi-option': return window.MultiOptionStudio?.open?.();
      case 'tab': return selectTab(owner, value, true);
      case 'inbox':
        selectTab(owner, 'approvals', true);
        if (!owner.approvalFilter) return chooseFilter(owner, 'approval', 'pending');
        return loadApprovals(owner, true);
      case 'example':
        owner.el('dispatch-input').value = EXAMPLES[value][1];
        owner.el('dispatch-input').focus();
        return;
      case 'task-filter': return chooseFilter(owner, 'task', value);
      case 'approval-filter': return chooseFilter(owner, 'approval', value);
      case 'enter-thread': {
        const task = threadTasks(owner).get(value);
        if (!task) return;
        const opening = selectThread(owner, task);
        selectTab(owner, 'thread', true);
        return opening;
      }
      case 'cancel-task': return cancelTask(owner, value);
      case 'decide': {
        const note = control.closest('[data-sa-approval]').querySelector('[data-sa-note]');
        if (decision === 'request_revision' && !note.value.trim()) note.focus();
        return decideApproval(value, decision, note.value);
      }
    }
  }

  function handleKey(owner, event) {
    if (event.isComposing) return;
    if (!owner.embedded && event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      return close();
    }
    if (event.target.getAttribute('role') !== 'tab') return;
    const index = TABS.findIndex(([name]) => name === owner.tab);
    const last = TABS.length - 1;
    const keys = new Map([['ArrowLeft', (index + last) % TABS.length], ['ArrowRight', (index + 1) % TABS.length],
      ['Home', 0], ['End', last]]);
    if (!keys.has(event.key)) return;
    event.preventDefault();
    return selectTab(owner, TABS[keys.get(event.key)][0], true);
  }

  function stopPolling(owner) {
    clearInterval(owner.timer);
    owner.timer = null;
  }

  function startPolling(owner) {
    if (owner.timer !== null) return;
    owner.timer = setInterval(() => { if (session === owner) void refreshSession(owner, true); }, 5000);
  }

  function close(opts = {}) {
    const owner = session;
    if (!owner) return;
    session = null;
    stopPolling(owner);
    for (const channel of owner.requests.keys()) invalidate(owner, channel);
    if (owner.embedded) window.StudioHost.unmount(owner.modal, {restoreView: !opts?.switching});
    else {
      if (owner.modal.open && typeof owner.modal.close === 'function') owner.modal.close();
      owner.modal.remove();
      if (!opts?.switching && owner.trigger?.isConnected) owner.trigger.focus({preventScroll: true});
    }
  }

  function open(options = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, options)) return session?.initial;
    const initialTab = TABS.some(([name]) => name === options.initialTab) ? options.initialTab : '';
    if (session) {
      if (initialTab && session.tab !== initialTab) selectTab(session, initialTab, true);
      return session.initial;
    }
    installStyles();
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const modal = document.createElement(embedded ? 'section' : 'dialog');
    modal.id = MODAL_ID;
    if (!embedded) modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'sa-title');
    modal.innerHTML = markup;
    const owner = session = {
      modal, embedded, trigger: options.trigger ?? (options.focus ? options : document.activeElement),
      context: {threadId: options.thread_id ?? options.threadId, projectId: options.project_id ?? options.projectId},
      el: id => modal.querySelector('#sa-' + id), tab: 'router', taskFilter: '', approvalFilter: 'pending',
      tasks: new Map(), approvals: new Map(), requests: new Map(), errors: new Map(), mutations: new Set(),
      markup: new Map(), notes: new Map(), drafts: new Map(), selection: null, detail: null,
      overview: null, overviewRevision: 0, watchdog: null, sweep: null, suspended: false, timer: null,
    };
    modal.addEventListener('click', event => handleClick(owner, event));
    modal.addEventListener('keydown', event => handleKey(owner, event));
    if (!embedded) {
      modal.addEventListener('cancel', event => { event.preventDefault(); if (session === owner) close(); });
      modal.addEventListener('close', () => { if (session === owner) close(); });
    }
    owner.el('dispatch-form').addEventListener('submit', event => {
      event.preventDefault();
      return dispatchGoal();
    });
    owner.el('thread-form').addEventListener('submit', event => {
      event.preventDefault();
      return sendThreadFollowUp();
    });
    owner.el('thread-select').addEventListener('change', event => {
      const task = Array.from(threadTasks(owner).values()).find(row => row.thread_id === event.target.value);
      if (task) return selectThread(owner, task);
    });
    owner.el('approval-list').addEventListener('input', event => {
      if ('saNote' in event.target.dataset) owner.notes.set(event.target.dataset.saNote, event.target.value);
    });
    if (!embedded) document.body.appendChild(modal);
    selectTab(owner, initialTab || 'router', false, false);
    if (embedded) window.StudioHost.mount(modal, {
      id: STUDIO_ID, title: 'SuperAgent 总控', onClose: close,
      onSuspend() {
        owner.suspended = true;
        stopPolling(owner);
        for (const channel of owner.requests.keys()) {
          if (!channel.startsWith('post:')) invalidate(owner, channel);
        }
      },
      onResume(opts) {
        owner.suspended = false;
        if (TABS.some(([name]) => name === opts?.initialTab)) selectTab(owner, opts.initialTab, Boolean(opts.trigger), false);
        startPolling(owner);
        owner.initial = refreshSession(owner, true);
      },
    });
    else if (typeof modal.showModal === 'function') modal.showModal();
    else modal.setAttribute('open', '');
    owner.el('close').focus();
    owner.initial = refreshSession(owner);
    startPolling(owner);
    return owner.initial;
  }

  function getState() {
    const owner = session;
    if (!owner) return {open: false};
    const state = {
      open: !owner.embedded || window.StudioHost.isMounted(owner.modal),
      tab: owner.tab, taskFilter: owner.taskFilter, approvalFilter: owner.approvalFilter,
      overview: owner.overview, tasks: owner.tasks.get('') || [], approvals: owner.approvals.get(owner.approvalFilter) || [],
      taskId: owner.selection?.task_id ?? null, threadId: owner.selection?.thread_id ?? null,
      detail: owner.detail, watchdog: owner.watchdog || owner.overview?.watchdog || null,
    };
    return JSON.parse(JSON.stringify(state));
  }

  window.SuperAgentConsole = {open, close, refresh, dispatchGoal, decideApproval, sendThreadFollowUp, runWatchdogSweep,
    getState, mountTopbar, refreshTopbarBadge};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: 'SuperAgent 总控',
    navId: 'nav-studio-control',
    popoverId: 'superagent',
    popoverLabel: '🛰️ SuperAgent 总控与审批收件箱',
    popoverGroup: 'agents',
    commandId: 'superagent',
    commandTitle: '打开 SuperAgent 总控与审批收件箱',
    order: 60,
    open,
  });
  window.RAShellRegistry?.registerTopbarItem?.({
    id: 'superagent-pill',
    elementId: 'shell-superagent-pill',
    title: 'SuperAgent',
    slot: 'status',
    order: 45,
    mount: mountTopbar,
    refresh: refreshTopbarBadge,
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountTopbar, {once: true});
  else mountTopbar();
})();
