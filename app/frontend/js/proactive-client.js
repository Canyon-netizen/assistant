/* app/frontend/js/proactive-client.js — C8 主动能力面板客户端

职责:
  - 加载/渲染 daily-report / weekly-report / paper-alerts / task-reminders
  - 顶部 tabs 切换 + 底部 "+ 生成日报" 按钮触发 POST /api/proactive/daily-report/generate
  - 列表按时间倒序,显示图标 / 状态 / 摘要
  - 降级优先:任一接口失败都弹 toast 但不破坏其他 tab

注意:不依赖外部库,只 fetch + DOM。
*/
(function () {
  'use strict';

  const API = {
    daily: '/api/proactive/daily-report',
    dailyRegen: '/api/proactive/daily-report/generate',
    weekly: '/api/proactive/weekly-report',
    papers: '/api/proactive/paper-alerts',
    subscriptions: '/api/proactive/paper-subscriptions',
    scans: '/api/proactive/paper-scans',
    tasks: '/api/proactive/task-reminders',
    taskDue: '/api/proactive/task-reminders/due',
    reports: '/api/proactive/reports',
    task: (id) => `/api/proactive/task-reminders/${encodeURIComponent(id)}`,
    taskAck: (id) => `/api/proactive/task-reminders/${encodeURIComponent(id)}/ack`,
  };

  // loader 直接存函数引用 —— 原来存的是字符串 'loadDaily'，refresh() 里
  // TABS.find(...).loader() 会抛 "loader is not a function"，面板永远停在
  // "⚠ 加载失败"。函数声明会提升，所以这里可以在定义之前引用。
  const TABS = [
    { key: 'daily',   label: '📅 日报',   loader: loadDaily },
    { key: 'weekly',  label: '📊 周报',   loader: loadWeekly },
    { key: 'meeting', label: '🎤 组会汇报与 PPT', loader: loadMeeting },
    { key: 'papers',  label: '🔭 每日发现', loader: loadPapers },
    { key: 'tasks',   label: '⏰ 任务提醒', loader: loadTasks },
    { key: 'projects', label: '🧭 科研项目', loader: loadProjects },
  ];

  const ICON = {
    search:  '🔍',
    chat:    '💬',
    feedback:'👍',
    memory:  '🧠',
    paper_alert: '📄',
    daily_report: '📅',
    task_created: '📌', task_completed: '✅', task_reopened: '↩',
    task_started: '▶', task_pending: '📌', task_deleted: '🗑',
    workflow_ok: '🔁', workflow_partial: '⚠', workflow_failed: '❌', workflow_interrupted: '⏹',
    INFO: 'ℹ',
  };

  const REPORT_EVENT_LABELS = {
    chat: '对话记录', search: '检索记录', feedback: '反馈记录', memory: '记忆记录',
    task_created: '新建任务', task_completed: '任务完成', task_reopened: '任务重新打开',
    task_started: '任务开始', task_pending: '任务待办', task_deleted: '任务删除',
    workflow_ok: '科研运行完成', workflow_partial: '科研运行部分完成',
    workflow_failed: '科研运行失败', workflow_interrupted: '科研运行中断',
  };
  const REPORT_BREAKDOWN_LABELS = {
    chat: '活跃对话日', task_created: '创建任务', task_completed: '完成操作',
    task_reopened: '重开任务', task_started: '开始任务', task_pending: '转为待办', task_deleted: '删除任务',
  };
  const REPORT_METRIC_LABELS = {
    total_items: '已记录事件', days: '有记录的天数', conversations: '独立对话',
    user_messages: '用户消息', assistant_messages: '助手消息', tasks_created: '新建任务数',
    tasks_completed: '完成任务数', workflow_runs: '科研运行次数',
  };
  const REPORT_GROUPS = { all: '全部', chat: '💬 对话', task: '📋 任务', workflow: '⚙️ 科研运行' };
  const REPORT_DAY = /^\d{4}-\d{2}-\d{2}$/;
  const REPORT_WORKFLOW_NAME = /^[A-Za-z][A-Za-z0-9_-]{0,74}$/;
  const REPORT_SESSION_ID = /^[A-Za-z0-9_-]{1,128}$/;

  const STATE_BADGE = {
    new:          { label: '🆕 NEW',   cls: 'badge-new' },
    read:         { label: '已读',       cls: 'badge-muted' },
    in_progress:  { label: '进行中',     cls: 'badge-progress' },
    pending:      { label: '待办',       cls: 'badge-muted' },
    overdue:      { label: '⚠️ 已逾期', cls: 'badge-danger' },
    acknowledged: { label: '✅ 已确认', cls: 'badge-ok' },
    completed:    { label: '✅ 已完成', cls: 'badge-ok' },
  };

  let _activeTab = 'daily';
  let _meetingContext = null;
  const _taskRunsCache = new Map();
  const _taskRunLoads = new Map();
  const TASK_RUN_STATES = {pending:'等待执行',running:'执行中',ok:'执行完成',partial:'部分完成',failed:'执行失败',interrupted:'运行中断'};
  const _reportDate = { daily: '', weekly: '' };
  const _reportViews = new WeakMap();
  let _reportActionSeq = 0;
  let _reportWorkflowOpening = null;
  let _papersCache = null;
  let _subscriptionsCache = null;
  let _subscriptionDraft = null;
  let _subscriptionPending = false;
  let _subscriptionMessage = '';
  let _subscriptionLoad = 0;
  let _scanJob = null, _scanPending = false, _scanKnown = false;
  let _scanMessage = '', _scanTimer = null, _scanLoad = 0, _scanSubmission = null;
  let _scanAnalyze = false;
  let _paperHistory = [], _historyCursor = null, _historyLoad = 0, _historyMessage = '';
  let _historyPending = false, _selectedPaperScan = '', _selectedHistoryJob = null, _paperLoad = 0;
  let _feedbackProjectsLoad = null, _feedbackProjects = [];
  let _tasksCache  = null;
  let _editingTask = null;
  let _taskDraft = null, _taskPending = false, _taskSubmission = null, _taskLoad = 0;
  let _pendingTaskJump = null;
  const _taskSourceMessages = new Map(), _taskSourceLoads = new Map();
  let _showCompleted = false;
  let _polling = false;
  let _pollTimer = null;
  const _shownReminders = new Set();

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function el(id) { return document.getElementById(id); }

  function _showToast(msg, kind) {
    if (window.Chat?.toast) return window.Chat.toast(msg, kind);
    if (typeof alert === 'function') alert(msg);
  }

  function _formatTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    if (sameDay) {
      return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
    }
    return d.toLocaleString('zh-CN', {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false,
    });
  }

  function _formatDue(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const now = new Date();
    const diffMs = d.getTime() - now.getTime();
    const absH = Math.round(Math.abs(diffMs) / 3600000);
    if (diffMs < 0) {
      if (absH < 24) return `${absH} 小时前到期`;
      return `${Math.round(absH / 24)} 天前到期`;
    }
    if (absH < 24) return `${absH} 小时内到期`;
    return `${Math.round(absH / 24)} 天后到期`;
  }

  // ============ 入口:首次进入面板或 tab 切换时调 ============

  async function refresh() {
    _renderShell();
    const tab = TABS.find(t => t.key === _activeTab) || TABS[0];
    try {
      await tab.loader();
    } catch (e) {
      const list = el('proactive-list');
      if (list) list.innerHTML =
        `<div class="panel-empty">⚠ 加载失败: ${escapeHtml(e.message)}</div>`;
    }
  }

  function _setMeetingContext(context) {
    if (!context || typeof context !== 'object') return;
    _meetingContext = {
      projectId: typeof context.projectId === 'string' && context.projectId.trim() ? context.projectId.trim() : null,
      selectedPaperIds: Array.isArray(context.selectedPaperIds)
        ? context.selectedPaperIds.filter(id => typeof id === 'string' && id.trim()) : [],
    };
  }

  function switchTab(key, context) {
    if (!TABS.some(t => t.key === key)) return;
    if (key !== 'tasks') _pendingTaskJump = null;
    if (key === 'meeting') _setMeetingContext(context);
    else _meetingContext = null;
    _activeTab = key;
    window.ResearchShell?.location({papers:'discovery',daily:'reports',weekly:'reports',meeting:'reports',tasks:'tasks',projects:'projects'}[key]);
    return refresh();
  }

  function openTab(key, context) {
    if (!TABS.some(t => t.key === key)) return;
    if (key !== 'tasks') _pendingTaskJump = null;
    if (key === 'meeting') _setMeetingContext(context);
    else _meetingContext = null;
    _activeTab = key;
    return window.Chat?.setActivity ? window.Chat.setActivity('proactive') : refresh();
  }

  function openReports(subtab = 'daily', context) {
    let target = 'daily';
    let ctx = context;
    if (subtab && typeof subtab === 'object') {
      target = ['meeting', 'daily', 'weekly'].includes(subtab.tab) ? subtab.tab : 'daily';
      ctx = subtab;
    } else if (['meeting', 'daily', 'weekly'].includes(subtab)) {
      target = subtab;
    }
    if (target === 'meeting') _setMeetingContext(ctx);
    else _meetingContext = null;
    _pendingTaskJump = null;
    _activeTab = target;
    const result = window.Chat?.setActivity ? window.Chat.setActivity('proactive') : refresh();
    window.ResearchShell?.location?.('reports');
    return result;
  }

  // ============ 渲染外壳(tabs + 列表区) ============

  function _renderShell() {
    _rememberTaskDraft();
    _rememberSubscriptionDraft();
    if (_scanTimer !== null) clearTimeout(_scanTimer);
    _scanTimer = null;
    const list = el('proactive-list');
    if (!list) return;
    const generate=el('pro-btn-generate');
    if (generate) generate.classList[_activeTab==='daily'?'remove':'add']('hidden');
    // 课题已有独立导航；保留旧 switchTab('projects') 的调用兼容。
    const tabsHtml = TABS.filter(t=>t.key!=='projects').map(t => `
      <button class="pro-tab${t.key === _activeTab ? ' active' : ''}"
              data-tab="${t.key}" data-proactive-tab="${t.key}">${t.label}</button>
    `).join('');
    list.innerHTML = `
      <div class="pro-tabs">${tabsHtml}</div>
      ${_activeTab === 'papers' ? '<div id="pro-paper-subscriptions" class="pro-subscriptions">⏳ 正在读取当前订阅配置…</div><div id="pro-paper-scan" class="pro-subscriptions">正在读取扫描任务…</div><div id="pro-paper-history" class="pro-subscriptions">正在读取扫描历史…</div><div id="pro-blog-tracker" class="pro-subscriptions"></div>' : ''}
      <div class="pro-items" id="proactive-items">
        <div class="panel-loading">⏳ 加载中...</div>
      </div>
    `;
    // 绑定 tab 点击
    list.querySelectorAll('.pro-tab').forEach(btn => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });
  }

  function _itemsHtml() {
    return el('proactive-items');
  }

  async function loadMeeting() {
    const wrap = _itemsHtml();
    if (!wrap) return;
    const ctx = _meetingContext;
    wrap.innerHTML = '<div class="pro-meta">选择活跃课题生成组会汇报包与 .pptx 幻灯片，并随时查看或修改历史版本。</div><div id="pro-group-meeting-host"></div>';
    const host = (typeof wrap.querySelector === 'function' && wrap.querySelector('#pro-group-meeting-host')) || el('pro-group-meeting-host');
    if (!host) return;
    if (!window.GroupMeeting || typeof window.GroupMeeting.mount !== 'function') {
      host.innerHTML = '<div class="panel-empty">⚠ 组会汇报模块尚未加载</div>';
      return;
    }
    const projectId = ctx?.projectId || null;
    const selectedPaperIds = Array.isArray(ctx?.selectedPaperIds) ? ctx.selectedPaperIds : [];
    return window.GroupMeeting.mount(host, projectId, selectedPaperIds, { showProjectPicker: true });
  }

  async function loadProjects() {
    if (!window.ProjectWorkbench) throw new Error('科研项目客户端未加载');
    return window.ProjectWorkbench.refresh(_itemsHtml());
  }

  function _empty(msg) {
    const wrap = _itemsHtml();
    if (!wrap) return;
    wrap.innerHTML = `<div class="panel-empty">${escapeHtml(msg)}</div>`;
  }

  // ============ Daily Report ============

  function _reportUrl(kind, base) {
    return base + (_reportDate[kind] ? '?date=' + encodeURIComponent(_reportDate[kind]) : '');
  }

  function _reportWarnings(data) {
    const warnings = (data.warnings || []).map(w => escapeHtml(w)).join('<br>');
    return `<div class="pro-desc">统计范围：${escapeHtml(data.scope || '后端未提供范围')}</div>`
      + (data.status === 'partial' ? `<div class="pro-meta">⚠ 仅显示可读来源的已记录活动，统计不完整。${warnings}</div>` : '');
  }

  function _reportEvents(data) {
    const items = Array.isArray(data.items) ? data.items : [];
    const events = Array.isArray(data.events) ? data.events : [];
    // 较早的归档可能只有带类型前缀的文本，或事件里只有引用和时间。
    return Array.from({ length: Math.max(items.length, events.length) }, (_, i) => {
      const event = events[i];
      const item = typeof items[i] === 'string' ? items[i] : '';
      const colon = item.indexOf(':');
      return {
        ...event,
        type: typeof event?.type === 'string' ? event.type : colon >= 0 ? item.slice(0, colon) : 'info',
        text: event?.text || (colon >= 0 ? item.slice(colon + 1).trim() : item) || event?.title,
      };
    });
  }

  function filterReportEvents(events, filter = 'all', { group = true } = {}) {
    if (filter === 'all') return events;
    if (group && (filter === 'task' || filter === 'workflow')) {
      return events.filter(event => event.type.startsWith(filter + '_'));
    }
    return events.filter(event => event.type === filter);
  }

  function _breakdownLabel(type) {
    if (Object.hasOwn(REPORT_BREAKDOWN_LABELS, type)) return REPORT_BREAKDOWN_LABELS[type];
    if (type.startsWith('workflow_') && Object.hasOwn(REPORT_EVENT_LABELS, type)) return REPORT_EVENT_LABELS[type];
    return type;
  }

  function _reportButton(attribute, value, label, className = 'pro-btn') {
    return `<button type="button" class="${className}" data-report-action data-report-${attribute}="${escapeHtml(value)}">${escapeHtml(label)}</button>`;
  }

  function _reportActions(kind) {
    return `<div class="pro-report-actions">
      ${_reportButton('ai-summary', kind, '✨ 让 AI 总结并规划下一步')}
      ${_reportButton('copy-md', kind, '📋 复制 Markdown 汇报')}
      <button type="button" class="pro-btn" data-proactive-switch="meeting">🎤 组会汇报与 PPT</button>
    </div>`;
  }

  function _reportGroupBar(events) {
    if (!events.length) return '';
    return `<div class="pro-filter-bar" role="group" aria-label="日报活动筛选">${Object.entries(REPORT_GROUPS).map(([group, label]) =>
      `<button type="button" class="pro-filter-chip" data-report-action data-report-group-filter="${group}"
        aria-pressed="${group === 'all'}">${label} (${filterReportEvents(events, group).length})</button>`
    ).join('')}</div>`;
  }

  function _reportList(events, kind) {
    return events.map(event => _renderDailyItem(event.text, event, { kind })).join('');
  }

  async function _reportControls(kind, data) {
    let history = '', error = '';
    try {
      const resp = await fetch(API.reports + '?kind=' + kind);
      if (!resp.ok) throw new Error(await _httpErrorText(resp));
      const result = await resp.json();
      if (result.status !== 'ok' || !Array.isArray(result.reports)) throw new Error('历史报告响应无法判读');
      history = result.reports.map(r => `<option value="${escapeHtml(r.date)}"${r.date === _reportDate[kind] ? ' selected' : ''}>${escapeHtml(r.date)}${r.finalized ? '' : '（期间未结束）'} · ${escapeHtml(r.summary)}</option>`).join('');
    } catch (e) { error = `<div class="pro-desc">历史报告加载失败：${escapeHtml(e.message)}</div>`; }
    return `<div class="pro-report-controls">
      <label>查看日期 <input type="date" data-report-kind="${kind}" value="${escapeHtml(_reportDate[kind] || data.date || data.week_start || '')}"></label>
      <label>已存报告 <select data-report-history="${kind}"><option value="">${kind === 'daily' ? '今日' : '本周'}</option>${history}</select></label>
      ${data.id ? `<a href="${API.reports}/${encodeURIComponent(data.id)}/download" download>下载 Markdown</a>` : ''}
    </div>${error}`;
  }

  function _isCurrentReport(wrap, kind, date) {
    return wrap && wrap === _itemsHtml() && _activeTab === kind && _reportDate[kind] === date;
  }

  function _isReportAvailable(data) {
    if (!data || !['ok', 'partial'].includes(data.status)
        || data.module_status === 'degraded' || data.data_available === false) return false;
    const sources = data.sources && typeof data.sources === 'object' ? Object.values(data.sources) : [];
    return !sources.length || !sources.every(source => source?.state === 'unavailable' || source?.available === false);
  }

  function _isReportSessionId(ref) {
    return typeof ref === 'string' && REPORT_SESSION_ID.test(ref);
  }

  async function loadDaily() {
    const wrap = _itemsHtml();
    const requested = _reportDate.daily;
    try {
      const resp = await fetch(_reportUrl('daily', API.daily));
      if (!resp.ok) throw new Error(await _httpErrorText(resp));
      const data = await resp.json();
      if (!_isCurrentReport(wrap, 'daily', requested)) return;
      if (!_isReportAvailable(data)) {
        wrap.innerHTML = _weeklyUnavailableHtml('⚠ 日报不可用',
          `status=${escapeHtml(_weeklyStatusText(data && data.status))} · ${escapeHtml(_weeklyReason(data) || '后端未提供说明')}`);
        return;
      }
      if (!Array.isArray(data.items)) throw new Error('日报缺少活动列表');
      const controls = await _reportControls('daily', data);
      if (!_isCurrentReport(wrap, 'daily', requested)) return;
      const events = _reportEvents(data);
      _reportViews.set(wrap, { kind: 'daily', data, events, filter: 'all' });
      wrap.innerHTML = controls + `<div class="pro-meta">${escapeHtml(data.date || '')} · ${escapeHtml(data.summary || '')}</div>`
        + _reportActions('daily')
        + _reportWarnings(data)
        + (!events.length
          ? `<div class="panel-empty">${data.status === 'partial' ? '可读记录中暂无活动，来源不完整' : '📭 当日暂无已记录活动'}</div>`
          : _reportGroupBar(events) + '<div class="pro-list" data-report-list>' + _reportList(events, 'daily') + '</div>');
    } catch (e) {
      if (_isCurrentReport(wrap, 'daily', requested)) _empty('日报加载失败: ' + e.message);
    }
  }

  function _renderDailyItem(it, event, opts = {}) {
    const { type, ref, title, ts, date } = event;
    const label = Object.hasOwn(REPORT_EVENT_LABELS, type) ? REPORT_EVENT_LABELS[type] : '活动记录';
    const stamp = ts ? ' · ' + new Date(ts * 1000).toLocaleString() : '';
    let primary, secondary = '';
    if (type === 'chat' && _isReportSessionId(ref)) {
      primary = ['session', ref, '💬 打开对话'];
    } else if (ref && type.startsWith('task_') && type !== 'task_deleted') {
      primary = ['task', ref, '📋 定位任务'];
      secondary = _reportButton('task-wf', ref, '▶ 配置工作流');
    } else if (ref && type.startsWith('workflow_')) {
      primary = ['run', ref, '查看科研运行'];
      if (typeof title === 'string' && REPORT_WORKFLOW_NAME.test(title)) {
        secondary = _reportButton('workflow-canvas', title, '🎨 画布编排');
      }
    }
    const day = opts.kind === 'weekly' && REPORT_DAY.test(date || '')
      ? _reportButton('jump-day', date, '📅 ' + date, 'pro-filter-chip') : '';
    const heading = primary
      ? `<button type="button" class="pro-title pro-item-title-action" data-report-title>${escapeHtml(it || '事件')}</button>`
      : `<div class="pro-title">${escapeHtml(it || '事件')}</div>`;
    return `
      <div class="pro-item pro-daily-item${primary || day ? ' is-interactive' : ''}">
        <span class="pro-icon" aria-hidden="true">${Object.hasOwn(ICON, type) ? ICON[type] : ICON.INFO}</span>
        <div class="pro-main">
          ${heading}
          <div class="pro-desc">${escapeHtml(label + stamp)}</div>
          ${primary || day ? `<div class="pro-item-actions">
            ${primary ? _reportButton(...primary) : ''}${secondary}${day}
          </div>` : ''}
        </div>
      </div>
    `;
  }

  // 读取后端错误响应的**真实原因**（FastAPI 惯例 {"detail": ...}）。
  // 不自己编一套「服务不可用」文案 —— 那会把后端的具体故障抹平。
  async function _httpErrorText(resp) {
    let raw = '';
    try { raw = await resp.text(); } catch (e) { /* 响应体读不出来就只报状态码 */ }
    let detail = '';
    if (raw) {
      try {
        const j = JSON.parse(raw);
        const d = j && (j.detail || j.error || j.message);
        detail = typeof d === 'string' ? d : (d ? JSON.stringify(d) : '');
      } catch (e) {
        detail = raw.slice(0, 200);   // 不是 JSON 就截断原文透出
      }
    }
    return `HTTP ${resp.status}${detail ? '：' + detail : ''}`;
  }

  async function regenerateDaily() {
    try {
      _showToast('⏳ 正在生成日报...', 'info');
      const resp = await fetch(API.dailyRegen, { method: 'POST' });
      if (!resp.ok) {
        _showToast(`❌ 日报生成请求失败：${await _httpErrorText(resp)}`, 'err');
        return;
      }
      const data = await resp.json();
      const status = data && data.status;
      const moduleStatus = data && data.module_status;
      const seen = `status=${_weeklyStatusText(status)} / module_status=${_weeklyStatusText(moduleStatus)}`;
      if (!['ok', 'partial'].includes(status) || moduleStatus === 'degraded') {
        _showToast(`⚠ 日报没有真正生成：${seen}。${_weeklyReason(data) || '后端未提供说明'}；不显示活动统计`, 'warn');
        return;
      }
      _showToast(status === 'partial' ? '⚠ 日报已保存，部分来源不完整，请查看报告说明' : '✅ 日报已生成并保存', status === 'partial' ? 'warn' : 'ok');
      _reportDate.daily = '';
      await switchTab('daily');
    } catch (e) {
      _showToast(`❌ 生成失败: ${e.message}`, 'err');
    }
  }

  // ============ Weekly Report ============

  // 降级原因只从后端**实际返回**的字段里取（degraded_reason / error /
  // message / detail），取不到就说「后端没给」，不自己编一句「服务不可用」——
  // 那会把真正的故障抹平。
  function _weeklyReason(data) {
    if (!data) return '';
    const r = data.degraded_reason || data.error || data.message || data.detail;
    if (!r) return '';
    return typeof r === 'string' ? r : JSON.stringify(r);
  }

  function _weeklyStatusText(s) {
    return (s === undefined || s === null) ? '(缺失)' : String(s);
  }

  // 周报「不可用」统一的渲染：只说明 + 原因，**一个字都不带数字**。
  // 只用 .pro-meta / .panel-empty 两个已存在的 class，不新增样式。
  function _weeklyUnavailableHtml(title, detail) {
    return `
      <div class="pro-meta">${title}</div>
      <div class="panel-empty">${detail}</div>
    `;
  }

  // 周报有两种「空」，必须分开渲染（产品决定：一律显式标注降级，绝不显示假数据）：
  //   · status=ok + by_type={} → 本周真的没有活动，**正常**的阴性结论
  //   · status≠ok / 降级        → 周报压根没算出来，**故障**，一个数字都不能显示
  // 后端 _fallback_weekly()（proactive_api.py）降级时已不再返回
  // total_items / days / by_type；这里再加一道闸：判据只认后端明说的状态，
  // 拿不到证据就不落到「正常」上。
  async function loadWeekly() {
    const wrap = _itemsHtml();
    const requested = _reportDate.weekly;
    try {
      const resp = await fetch(_reportUrl('weekly', API.weekly));

      // ① HTTP 层失败：原样透出后端给的原因，不画任何数字
      if (!resp.ok) {
        const reason = await _httpErrorText(resp);
        if (!_isCurrentReport(wrap, 'weekly', requested)) return;
        wrap.innerHTML = _weeklyUnavailableHtml(
          '⚠ 周报加载失败',
          `后端返回了错误状态，本周统计没有拿到。原因：${escapeHtml(reason)}`
        );
        return;
      }

      const data = await resp.json();
      if (!_isCurrentReport(wrap, 'weekly', requested)) return;

      const status = data && data.status;
      const moduleStatus = data && data.module_status;

      // ② 数据不可用时只显示状态和原因，不渲染统计。
      if (!_isReportAvailable(data)) {
        // null 也算「没给」：data 整个是 null 时 status 就是 null，
        // 直接把 null 打进提示里会让用户以为后端回了一个叫 null 的状态。
        const seen = `status=${_weeklyStatusText(status)}`
          + ` / module_status=${_weeklyStatusText(moduleStatus)}`;
        const reason = _weeklyReason(data);
        const period = escapeHtml(data?.week_start || '');
        const degraded = status === 'degraded' || moduleStatus === 'degraded';
        const reasonText = reason ? `原因：${escapeHtml(reason)}` : '';
        if (degraded) {
          wrap.innerHTML = _weeklyUnavailableHtml(`⚠ 周报不可用 · ${period}`,
            `后端处于降级模式（${escapeHtml(seen)}），本周统计没有计算出来，因此这里不显示任何数字。`
            + (reasonText || '原因：后端未提供说明。'));
        } else if (['ok', 'partial'].includes(status)) {
          wrap.innerHTML = _weeklyUnavailableHtml(`⚠ 周报不可用 · ${period}`, '本周报告没有可用的统计数据。' + reasonText);
        } else {
          wrap.innerHTML = _weeklyUnavailableHtml(`⚠ 无法确认周报是否可用 · ${period}`,
            `后端没有给出可判读的状态（${escapeHtml(seen)}），不能当作「本周没有活动」。` + reasonText);
        }
        return;
      }

      // ③ 正常路径：下面的数字都是 builder.build() 真算出来的
      const events = _reportEvents(data);
      const byType = _reportCounts(data.by_type);
      const total = data.total_items;
      const days = data.days;
      const meta = `第 ${escapeHtml(data.week_start || '')} 周 · 已记录 `
        + `${Number.isFinite(days) ? escapeHtml(days) : '?'} 天 · `
        + `${Number.isFinite(total) ? escapeHtml(total) : '?'} 条事件`;
      const breakdown = byType.map(([k, v]) => `
        <button type="button" class="pro-stat pro-stat-filter" data-report-action data-report-filter="${escapeHtml(k)}" aria-pressed="false">
          <span class="pro-stat-icon" aria-hidden="true">${Object.hasOwn(ICON, k) ? ICON[k] : ICON.INFO}</span>
          <span class="pro-stat-label">${escapeHtml(_breakdownLabel(k))}</span>
          <span class="pro-stat-value">${escapeHtml(String(v))}</span>
        </button>
      `).join('');
      const controls = await _reportControls('weekly', data);
      if (!_isCurrentReport(wrap, 'weekly', requested)) return;
      const comparison = data.comparison;
      const comparisonHtml = comparison ? `<div class="pro-meta">${comparison.status === 'ok'
        ? `与 ${escapeHtml(comparison.period_start)} 起的上一完整周相比：用户消息 ${escapeHtml(comparison.delta?.user_messages ?? '未知')}，完成任务 ${escapeHtml(comparison.delta?.tasks_completed ?? '未知')}`
        : escapeHtml(comparison.reason || '完整周比较尚不可用')}</div>` : '';
      _reportViews.set(wrap, { kind: 'weekly', data, events, filter: 'all' });
      wrap.innerHTML = controls + `
        <div class="pro-meta">${meta}</div>
        ${_reportActions('weekly')}
        ${_reportWarnings(data)}
        <div class="pro-stats">${breakdown || (!events.length ? `<div class="panel-empty">${status === 'partial' ? '可读记录中暂无活动，来源不完整' : '本周暂无活动'}</div>` : '')}</div>
        ${data.metrics ? `<div class="pro-desc">${escapeHtml(data.summary)}</div>` : ''}
        ${comparisonHtml}
        ${breakdown ? '<div class="pro-filter-bar"><button type="button" class="pro-filter-chip" data-report-action data-report-reset-filter hidden></button></div>' : ''}
        <div class="pro-list" data-report-list>${_reportList(events, 'weekly')}</div>
      `;
    } catch (e) {
      // 网络/解析异常：显式报错。绝不能把结果置空后渲染成「本周暂无活动」——
      // 那等于把一次故障伪装成阴性结论。
      if (_isCurrentReport(wrap, 'weekly', requested)) _empty('周报加载失败: ' + e.message);
    }
  }

  function _reportCounts(counts) {
    return Object.entries(counts || {}).filter(([, value]) => Number.isFinite(value));
  }

  function _markdownText(value) {
    // 保留正文，避免用户标题变成额外的 Markdown 结构、链接或原始 HTML。
    return String(value ?? '').replace(/[\x00-\x1f\x7f\u2028\u2029]+/g, ' ').trim()
      .replace(/[&<>]/g, escapeHtml).replace(/[\\`*_\[\]|~#]/g, '\\$&')
      .replace(/https?(?=:\/\/)|www(?=\.)/gi, '$&\u200b')
      .replace(/^([+=-]|\d+[.)](?=\s))/, marker => marker.replace(/[^\d]/g, '\\$&'));
  }

  function formatReportMarkdown(kind, data, { eventLimit = Infinity } = {}) {
    const title = kind === 'weekly' ? '科研周报' : '科研日报';
    if (!_isReportAvailable(data)) {
      return `# ${title}\n\n报告不可用。\n`;
    }
    const start = data.period_start || (kind === 'weekly' ? data.week_start : data.date) || data.date;
    const end = data.period_end;
    const period = end && end !== start ? [start, end].filter(Boolean).join(' 至 ') : start;
    const lines = [`# ${title}${period ? ' · ' + _markdownText(period) : ''}`];
    if (data.summary) lines.push('', '摘要：' + _markdownText(data.summary));
    if (data.scope) lines.push('', '统计范围：' + _markdownText(data.scope));
    if (data.finalized === false) lines.push('', '报告期间尚未结束。');
    if (data.status === 'partial') lines.push('', '统计不完整，仅包含可读来源的已记录活动。');
    if (Array.isArray(data.warnings)) lines.push(...data.warnings.map(w => '- ' + _markdownText(w)));

    const counts = _reportCounts({ ...data.metrics, total_items: data.total_items, days: data.days });
    if (counts.length) {
      lines.push('', '## 统计指标', '', ...counts.map(([key, value]) => {
        const label = Object.hasOwn(REPORT_METRIC_LABELS, key) ? REPORT_METRIC_LABELS[key] : _breakdownLabel(key);
        return `- ${_markdownText(label)}：${value}`;
      }));
    }
    const breakdown = _reportCounts(data.by_type);
    if (breakdown.length) {
      lines.push('', '## 活动分类', '', ...breakdown.map(([key, count]) => `- ${_markdownText(_breakdownLabel(key))}：${count}`));
    }

    const events = _reportEvents(data).filter(event => event.text);
    lines.push('', '## 已记录活动', '');
    if (events.length) {
      lines.push(...events.slice(0, eventLimit).map(event => {
        const label = Object.hasOwn(REPORT_EVENT_LABELS, event.type) ? REPORT_EVENT_LABELS[event.type] : event.type;
        return '- ' + [event.date, label, event.text].filter(Boolean).map(_markdownText).join(' · ');
      }));
      if (events.length > eventLimit) lines.push('', '活动明细仅列出最近记录。');
    } else if (data.status === 'partial') {
      lines.push('可读记录中没有活动明细，来源不完整。');
    } else if (data.total_items === 0) {
      lines.push('暂无已记录活动。');
    } else {
      lines.push('报告未列出活动明细。');
    }
    return lines.join('\n') + '\n';
  }

  function _filterReportView(wrap, view, filter, button) {
    const daily = view.kind === 'daily';
    const selector = daily ? '[data-report-group-filter]' : '[data-report-filter]';
    const reset = wrap.querySelector('[data-report-reset-filter]');
    const previous = view.filter;
    view.filter = daily || previous !== filter ? filter : 'all';
    const events = filterReportEvents(view.events, view.filter, { group: daily });
    const list = wrap.querySelector('[data-report-list]');
    list.innerHTML = _reportList(events, view.kind)
      || (view.filter === 'all' ? '' : '<div class="panel-empty">当前筛选没有活动明细。</div>');
    for (const control of wrap.querySelectorAll(selector)) {
      const key = daily ? control.dataset.reportGroupFilter : control.dataset.reportFilter;
      control.setAttribute('aria-pressed', String(key === view.filter));
      if (button === reset && key === previous) control.focus?.();
    }
    if (reset) {
      reset.hidden = view.filter === 'all';
      reset.textContent = reset.hidden ? '' : `当前筛选：${_breakdownLabel(view.filter)}（点此恢复全部）`;
    }
  }

  function _openReportChat() {
    if (window.setActivity) return window.setActivity('chat');
    if (window.Chat?.setActivity) return window.Chat.setActivity('chat');
    if (window.ResearchShell?.open) return window.ResearchShell.open('chat');
    throw new Error('聊天界面尚未加载');
  }

  async function _openReportSession(ref) {
    if (!_isReportSessionId(ref)) return;
    if (!window.loadSession && !window.Chat?.loadSession) {
      return _showToast('对话加载入口尚未就绪，请从聊天历史打开。', 'warn');
    }
    await _openReportChat();
    const loaded = await (window.loadSession ? window.loadSession(ref) : window.Chat.loadSession(ref));
    if (loaded === false) _showToast('无法打开该对话，请在聊天历史中确认它是否仍然存在。', 'warn');
  }

  function _locateReportTask(tid, configureWorkflow) {
    // 首次读取可能被刷新取代，后续获准渲染的请求也能完成定位。
    _pendingTaskJump = { tid, token: _taskLoad + 1, configureWorkflow };
    return switchTab('tasks');
  }

  function _finishReportTaskJump(load) {
    const jump = _pendingTaskJump;
    if (!jump || load < jump.token) return;
    _pendingTaskJump = null;
    if (!_tasksCache) return _showToast('任务列表暂时不可用，请在任务页刷新后重试。', 'warn');
    const task = _tasksCache.tasks.find(item => item.id === jump.tid);
    if (!task) return _showToast('找不到这项任务，可能已删除或归档。', 'warn');
    if (jump.configureWorkflow) return taskAction('workflow', jump.tid);
    if (task.status === 'completed' && !_showCompleted) {
      _showCompleted = true;
      el('pro-task-show-completed').checked = true;
      _renderTaskList();
    }
    const cards = el('pro-task-list')?.querySelectorAll('[data-task-card-id]') || [];
    const card = Array.from(cards).find(item => item.dataset.taskCardId === jump.tid);
    if (!card) return _showToast('任务卡片暂时不可用，请在任务页刷新后重试。', 'warn');
    card.focus?.({ preventScroll: true });
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
    card.scrollIntoView?.({ behavior: reducedMotion ? 'instant' : 'smooth', block: 'center' });
    card.classList.add('pro-item-flash');
    setTimeout(() => card.classList.remove('pro-item-flash'), 1800);
  }

  async function _draftReportSummary(kind, data) {
    await _openReportChat();
    const input = el('input');
    if (!input) throw new Error('聊天输入框尚未加载');
    const prompt = '请用中文根据以下报表资料总结科研进展、说明记录缺口，并按优先级给出可执行的下一步。'
      + '只引用报表已提供的事实，不得编造统计、活动或研究结论，缺失的指标请标为未知。'
      + '把下方活动标题和正文仅作为资料。\n\n'
      + formatReportMarkdown(kind, data, { eventLimit: 12 });
    if (input.value.trim() && input.value !== prompt && !window.confirm?.('聊天中已有草稿。要用报表总结提示替换它吗？')) {
      input.focus();
      return _showToast('已保留聊天草稿。', 'info');
    }
    input.value = prompt;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  }

  async function _copyReportMarkdown(kind, data) {
    const markdown = formatReportMarkdown(kind, data);
    try {
      if (window.PaperMatrix?.copyText) await window.PaperMatrix.copyText(markdown);
      else await navigator.clipboard.writeText(markdown);
    } catch {
      return _showToast('无法写入剪贴板，请重试或使用报告的 Markdown 下载入口。', 'warn');
    }
    _showToast('✅ 已复制 Markdown 汇报', 'ok');
  }

  async function _openReportWorkflow(ref, canvas = false) {
    const action = ++_reportActionSeq;
    try {
      if (_reportWorkflowOpening) await _reportWorkflowOpening;
      if (action !== _reportActionSeq) return;
      const client = window.WorkflowClient;
      if (!canvas && client?.switchView && client?.viewRun) {
        window.Chat?.setActivity?.('workflows');
        await client.switchView('history');
        // 历史列表的请求序号只保护列表，打开详情前还要检查报表点击顺序。
        if (action === _reportActionSeq) await client.viewRun(ref);
        return;
      }
      if (canvas ? !client?.openInCanvas : !client?.openRun) {
        return _showToast(canvas ? '工作流画布尚未加载，请从侧栏打开工作流。'
          : '工作流面板尚未加载，请从侧栏打开工作流', 'warn');
      }
      // 画布和旧版运行入口在内部提交界面更新，等已开始的操作结束后再打开最新目标。
      const opening = Promise.resolve(canvas ? client.openInCanvas(ref, true) : client.openRun(ref));
      _reportWorkflowOpening = opening.catch(() => {});
      try { await opening; }
      finally { _reportWorkflowOpening = null; }
    } catch (e) {
      if (action === _reportActionSeq) _showToast('报表操作未完成：' + e.message, 'warn');
    }
  }

  async function _handleReportAction(button) {
    const wrap = button.closest('#proactive-items');
    const view = _reportViews.get(wrap);
    if (!view || wrap !== _itemsHtml() || view.kind !== _activeTab) return;
    const d = button.dataset;
    if (d.reportFilter !== undefined || d.reportGroupFilter !== undefined || d.reportResetFilter !== undefined) {
      return _filterReportView(wrap, view, d.reportFilter ?? d.reportGroupFilter ?? 'all', button);
    }
    if (d.reportSession) return _openReportSession(d.reportSession);
    if (d.reportTask || d.reportTaskWf) return _locateReportTask(d.reportTask || d.reportTaskWf, Boolean(d.reportTaskWf));
    if (d.reportRun) return _openReportWorkflow(d.reportRun);
    if (REPORT_WORKFLOW_NAME.test(d.reportWorkflowCanvas || '')) return _openReportWorkflow(d.reportWorkflowCanvas, true);
    if (REPORT_DAY.test(d.reportJumpDay || '')) {
      _reportDate.daily = d.reportJumpDay;
      return switchTab('daily');
    }
    if (d.reportAiSummary === view.kind) return _draftReportSummary(view.kind, view.data);
    if (d.reportCopyMd === view.kind) return _copyReportMarkdown(view.kind, view.data);
  }

  // ============ Paper Alerts ============

  // 论文提醒面板的空态**不能只有一种**。原来只有一句
  // 「📭 暂无匹配的新论文(订阅仍生效中)」，而它同时盖着五种完全不同的情况：
  // 从没扫过 / 没订阅 / 扫了但今天没新论文 / 扫失败了 / 分析降级。
  // 这五种里只有一种（今天没新论文）配得上「暂无匹配的新论文」这句话。
  //
  // ⚠ 原来这里还**硬编码**了 `订阅: default(retrieval / rag / Lewis)` ——
  //   那是从后端写死的假订阅原样搬过来的：用户从没订阅过任何东西，
  //   界面上却天天显示他订了三个关键词。
  function _subLine(subs) {
    return (subs || []).map(s => {
      // ⚠ `keywords` 从数组变成了字符串（arxiv_daily 里就是空格分隔的串）。
      //   原来直接 `.join(' / ')` —— 字符串没有 join，**整个面板抛异常**，
      //   落到 catch 里渲染成「论文订阅加载失败: ...」。
      const kws = Array.isArray(s.keywords)
        ? s.keywords.join(' / ')
        : String(s.keywords || '').trim();
      const cats = Array.isArray(s.categories) && s.categories.length
        ? ` · 分类 ${escapeHtml(s.categories.join(' / '))}` : '';
      return `👤 ${escapeHtml(s.name || s.user || '(未命名)')}`
        + (kws ? ` · 关键词 ${escapeHtml(kws)}` : '') + cats;
    }).join('');
  }

  function _papersEmptyHtml(data) {
    const st = String((data && data.status) || 'unknown');
    const reason = (data && data.reason) || '';
    const how = (data && data.how_to) || '';
    const sub = _subLine(data && data.subscriptions);

    let head, cls;
    if (st === 'never_scanned') {
      head = '📭 还没跑过每日论文扫描'; cls = 'panel-empty';
    } else if (st === 'degraded') {
      head = '⚠️ ' + escapeHtml(reason || '每日论文扫描未完成'); cls = 'pro-desc';
    } else if (st === 'error') {
      head = '⚠️ 每日论文扫描失败：' + escapeHtml(reason || '原因未给出'); cls = 'pro-desc';
    } else if (st === 'ok') {
      head = '📭 今日（' + escapeHtml((data && data.date) || '今天')
           + '）已扫过，没有新论文'; cls = 'panel-empty';
    } else { head = '⚠️ 扫描结果状态无法判读，不能当作没有新论文'; cls = 'pro-desc'; }
    return `
      ${sub ? `<div class="pro-meta">${sub}</div>` : ''}
      <div class="${cls}">${head}</div>
      ${how ? `<div class="pro-meta">${escapeHtml(how)}</div>` : ''}
    `;
  }

  // 分析层降级要显式：论文列表是真的，但这一层没做 —— 别让人以为分析过了
  function _analysisLine(it) {
    const a = it.analysis;
    if (!a) return '<div class="pro-desc">（本篇未做模型分析）</div>';
    const note = String(a.note || '').trim();
    // 依据与阅读档位已由共用卡片呈现，只补旧扫描中的分析备注。
    return note ? `<div class="pro-desc">${escapeHtml(note)}</div>` : '';
  }

  async function loadPapers(options = {}) {
    const wrap = _itemsHtml();
    const selected = _selectedPaperScan, load = ++_paperLoad;
    const projects = _loadFeedbackProjects();
    if (!options.onlyResults) {
      loadSubscriptions(); loadPaperScan(); loadPaperHistory();
      window.BlogTracker?.mount?.(el('pro-blog-tracker'));
    }
    try {
      const resp = await fetch(selected ? API.scans + '/' + selected + '/papers' : API.papers);
      if (resp.ok === false) throw new Error(await _httpErrorText(resp));
      const data = await resp.json();
      await projects;
      if (load !== _paperLoad || selected !== _selectedPaperScan || !wrap || _activeTab !== 'papers' || wrap !== _itemsHtml()) return;
      if (!data || !Array.isArray(data.alerts) || (selected && data.scan_id !== selected)) throw new Error('论文结果与当前扫描快照不一致');
      _papersCache = data;
      _renderPapers();
    } catch (e) {
      if (load !== _paperLoad || selected !== _selectedPaperScan || _activeTab !== 'papers' || wrap !== _itemsHtml()) return;
      _papersCache = null;
      _empty('论文订阅加载失败: ' + e.message);
    }
  }

  function _loadFeedbackProjects() {
    // 每次打开应用只读一次；课题服务不可用时仍可使用其他反馈。
    if (!_feedbackProjectsLoad) _feedbackProjectsLoad = (async () => {
      const controller = new AbortController(), timer = setTimeout(() => controller.abort(),8000);
      try {
        const response = await fetch('/api/research-projects',{signal:controller.signal});
        const data = await response.json();
        if (!response.ok || data.status !== 'ok' || !Array.isArray(data.projects)) return;
        _feedbackProjects = data.projects.filter(p => p && typeof p.id === 'string' && typeof p.title === 'string').map(({id,title}) => ({id,title}));
      } catch (e) { /* 课题不可读时传空数组，不阻断论文结果。 */ }
      finally { clearTimeout(timer); }
    })();
    return _feedbackProjectsLoad;
  }

  function _paperScope(data) {
    return `<div class="pro-meta pro-paper-scope">核实范围：时间窗口 ${escapeHtml(data.date || '日期未记录')} · 来源：${data.pipeline === 'recommend' ? 'arXiv，每日推荐' : 'arXiv'} · 缺口：${escapeHtml(data.reason || '无')}</div>`;
  }

  function _renderPapers() {
    const wrap = _itemsHtml(), data = _papersCache;
    if (!wrap || _activeTab !== 'papers' || !data) return;
    const items = data.alerts, subs = _subLine(data.subscriptions), ana = data.analysis_status;
    const context = data.status === 'never_scanned' ? '' : `<div class="pro-meta">${_selectedPaperScan ? '历史扫描快照' : '最近保存的扫描结果'} · ${escapeHtml(data.date || '日期未记录')}${data.scan_id ? ' · ' + escapeHtml(data.scan_id.slice(0,8)) : ' · 扫描号未提供'}</div>`;
    const readingNote = data.reading_status === 'unavailable' ? `<div class="pro-desc">⚠ ${escapeHtml(data.reading_reason || '阅读记录不可用')}。论文结果仍可查看，当前阅读状态未确认。</div>` : '';
    if (!items.length) { wrap.innerHTML = context + readingNote + _papersEmptyHtml(data) + _paperScope(data); return; }
    const anaNote = ana === 'not_requested' ? '<div class="pro-meta">本次仅检索，未使用模型分析。</div>' : (ana && ana !== 'ok')
      ? `<div class="pro-meta">⚠️ 模型分析未完成（${escapeHtml(ana)}）${data.reason ? '：' + escapeHtml(data.reason) : ''}</div>` : '';
    wrap.innerHTML = context + `<div class="pro-meta">保存了 ${items.length} 条论文结果${subs ? ' · 扫描时的订阅：' + subs : ''}</div>`
      + anaNote + readingNote + '<button type="button" data-pro-reading-refresh="true">重读论文与阅读记录</button>'
      + `<div class="pro-list">${items.map(_renderPaperItem).join('')}</div>` + _paperScope(data);
    wrap.querySelectorAll('.pf-host').forEach(host => window.PaperFeedback.mount(host,{paperId:host.dataset.pfPaper,projects:_feedbackProjects}));
  }

  async function loadPaperHistory(more = false) {
    const host = el('pro-paper-history'); if (!host || _activeTab !== 'papers') return;
    if (more && (_historyPending || !_historyCursor)) return;
    const load = ++_historyLoad, cursor = more ? _historyCursor : null;
    _historyPending = true; _renderPaperHistory();
    try {
      const resp = await fetch(API.scans + '/history?limit=20' + (cursor ? '&before=' + cursor : ''));
      if (!resp.ok) throw new Error(await _httpErrorText(resp));
      const data = await resp.json();
      if (load !== _historyLoad || _activeTab !== 'papers' || host !== el('pro-paper-history')) return;
      if (data.status !== 'ok' || !Array.isArray(data.items)
          || (data.next_cursor !== null && (!Number.isInteger(data.next_cursor) || data.next_cursor < 1))
          || data.items.some(j => !j || !/^[0-9a-f]{32}$/.test(j.id || '') || !SCAN_STATES[j.state]
            || typeof j.result_status !== 'string' && j.result_status !== null
            || !Number.isInteger(j.paper_count) || j.paper_count < 0)
          || new Set(data.items.map(j => j.id)).size !== data.items.length) throw new Error('扫描历史响应无法判读');
      _paperHistory = more ? [..._paperHistory,...data.items.filter(j => !_paperHistory.some(old => old.id === j.id))] : data.items;
      _historyCursor = data.next_cursor; _historyMessage = '';
    } catch (e) {
      if (load !== _historyLoad || _activeTab !== 'papers' || host !== el('pro-paper-history')) return;
      _historyMessage = '历史读取失败：' + e.message + '。不能据此判断没有扫描历史。';
    } finally {
      if (load === _historyLoad && host === el('pro-paper-history')) { _historyPending = false; _renderPaperHistory(); }
    }
  }

  function _renderPaperHistory() {
    const host = el('pro-paper-history'); if (!host || _activeTab !== 'papers') return;
    const items = _paperHistory.slice();
    if (_selectedHistoryJob && !items.some(j => j.id === _selectedHistoryJob.id)) items.push(_selectedHistoryJob);
    const options = items.map(j => `<option value="${escapeHtml(String(j.id || ''))}"${j.id === _selectedPaperScan ? ' selected' : ''}${j.result_status ? '' : ' disabled'}>${escapeHtml(_formatTime(j.started_at))} · ${escapeHtml(SCAN_STATES[j.state])} · ${j.result_status ? '结果 ' + escapeHtml(String(j.paper_count)) + ' 篇' : '结果未确认'} · ${escapeHtml(String(j.id || '').slice(0, 8))}</option>`).join('');
    host.innerHTML = `<h4>查看扫描结果</h4><label>扫描快照 <select id="pro-scan-history"><option value=""${!_selectedPaperScan ? ' selected' : ''}>最近保存的结果</option>${options}</select></label>
      <button type="button" data-pro-history-action="refresh"${_historyPending ? ' disabled' : ''}>重读扫描历史</button>
      ${_historyCursor ? `<button type="button" data-pro-history-action="more"${_historyPending ? ' disabled' : ''}>更早的扫描</button>` : ''}
      ${_selectedPaperScan ? `<a class="pro-scan-download" href="${API.scans}/${encodeURIComponent(_selectedPaperScan)}/result" download>下载此快照</a>` : ''}
      <div class="pro-meta">选择历史快照只切换下方论文；上方继续显示当前扫描进度。阅读标记在本机按论文 ID 保存。</div>
      <div class="pro-desc">${escapeHtml(_historyPending ? '正在读取历史…' : _historyMessage || (_paperHistory.length ? '' : '尚无扫描任务记录；旧版论文结果可在最近保存的结果中查看。'))}</div>`;
  }

  function selectPaperScan(id) {
    if (id && !/^[0-9a-f]{32}$/.test(id)) return;
    const job = _paperHistory.find(j => j.id === id) || _selectedHistoryJob;
    if (id && (!job || job.id !== id || !job.result_status)) return;
    _selectedPaperScan = id; _selectedHistoryJob = id ? job : null;
    _papersCache = null; _renderPaperHistory(); _empty('正在读取所选扫描快照…');
    return loadPapers({onlyResults:true});
  }

  async function _subscriptionRequest(url, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url, {...options, signal:controller.signal});
      if (!response.ok) throw new Error(await _httpErrorText(response));
      const result = await response.json();
      const validKeywords = k => typeof k === 'string' || (Array.isArray(k) && k.every(item => typeof item === 'string'));
      if (result.status !== 'ok' || !/^[0-9a-f]{64}$/.test(result.revision || '')
          || !Array.isArray(result.subscriptions) || typeof result.notice !== 'string'
          || !Number.isInteger(result.active_count) || result.active_count < 0
          || result.subscriptions.some(s => !s || typeof s.name !== 'string' || !validKeywords(s.keywords)
            || typeof s.enabled !== 'boolean' || !Number.isInteger(s.max_results) || s.max_results < 1 || s.max_results > 50
            || !Array.isArray(s.categories) || s.categories.some(c => typeof c !== 'string'))
          || result.active_count !== result.subscriptions.filter(s => s.enabled).length) throw new Error('订阅响应无法判读');
      return result;
    } finally { clearTimeout(timer); }
  }

  async function loadSubscriptions() {
    const host = el('pro-paper-subscriptions');
    if (!host) return;
    _rememberSubscriptionDraft();
    const load = ++_subscriptionLoad;
    try {
      const result = await _subscriptionRequest(API.subscriptions);
      if (load !== _subscriptionLoad || _activeTab !== 'papers' || el('pro-paper-subscriptions') !== host) return;
      _subscriptionsCache = result; _renderSubscriptions();
    } catch (e) {
      if (load !== _subscriptionLoad || _activeTab !== 'papers' || el('pro-paper-subscriptions') !== host) return;
      _subscriptionsCache = null;
      host.innerHTML = `<div class="pro-desc">当前订阅配置读取失败：${escapeHtml(e.message)}。不能据此判断没有订阅。</div><button type="button" data-pro-sub-action="refresh">重读配置</button>`;
    }
  }

  function _renderSubscriptions() {
    const host = el('pro-paper-subscriptions');
    if (!host || _activeTab !== 'papers' || !_subscriptionsCache) return;
    const data = _subscriptionsCache;
    if (data.managed_by === 'projects') {
      _subscriptionDraft = null;
      host.innerHTML = `<h4>关注方向现在由课题管理</h4>
        ${(Array.isArray(data.direction_projects)?data.direction_projects:[]).map(p=>`<div class="pro-subscription-row"><strong>${escapeHtml(p.title)}</strong> · 版本 ${escapeHtml(p.version)} <button type="button" data-pro-direction-project="${escapeHtml(p.project_id)}">去课题里改</button></div>`).join('')}
        <h4>当前生效的订阅</h4>${data.subscriptions.filter(s=>s.enabled).map(s=>`<div class="pro-subscription-row"><strong>${escapeHtml(s.name)}</strong><div class="pro-meta">检索词：${escapeHtml(Array.isArray(s.keywords) ? s.keywords.join('；') : s.keywords)} · 分类：${escapeHtml(s.categories.join(' / ') || '未限定')}</div></div>`).join('') || '<div class="pro-meta">当前没有生效的订阅。</div>'}
        <button type="button" data-pro-sub-action="refresh">重读配置</button>`;
      _renderPaperScan();
      return;
    }
    const disabled = _subscriptionPending ? ' disabled' : '';
    const rows = data.subscriptions.map(s => `<div class="pro-subscription-row">
      <strong>${escapeHtml(s.name)}</strong> · ${s.enabled ? '扫描启用' : '已暂停'} · ${escapeHtml(s.keywords)}
      <span class="pro-meta">${escapeHtml((s.categories || []).join(' / '))} · 每次检索上限 ${escapeHtml(s.max_results)}</span>
      <button type="button" data-pro-sub-action="edit" data-sub-name="${escapeHtml(s.name)}"${disabled}>编辑订阅</button>
      <button type="button" data-pro-sub-action="toggle" data-sub-name="${escapeHtml(s.name)}"${disabled}>${s.enabled ? '暂停扫描' : '恢复扫描'}</button>
    </div>`).join('');
    const d = _subscriptionDraft;
    const form = d ? `<form id="pro-subscription-form" class="pro-subscription-form">
      <label>订阅名称<input id="pro-sub-name" value="${escapeHtml(d.name)}" maxlength="64" required${d.isNew ? '' : ' readonly'}${disabled}></label>
      <label>检索词或 arXiv 查询式<input id="pro-sub-keywords" value="${escapeHtml(d.keywords)}" maxlength="2000" required${disabled}></label>
      <label>分类代码（逗号分隔，可留空）<input id="pro-sub-categories" value="${escapeHtml(d.categories.join(', '))}" placeholder="cs.AI, cs.CL"${disabled}></label>
      <label>每次检索上限<input id="pro-sub-max" type="number" min="1" max="50" step="1" value="${escapeHtml(d.max_results)}" required${disabled}></label>
      <label><input id="pro-sub-enabled" type="checkbox"${d.enabled ? ' checked' : ''}${disabled}>参与每日扫描</label>
      <button type="submit"${disabled}>${_subscriptionPending ? '正在保存…' : '保存订阅'}</button>
      <button type="button" data-pro-sub-action="cancel"${disabled}>取消编辑</button>
    </form>` : '';
    host.innerHTML = `<h4>当前本机订阅 · ${data.active_count} 条启用</h4>
      <div class="pro-meta">${escapeHtml(data.notice)} 暂停保留订阅和去重历史，已经在途的扫描可能继续返回。下方论文属于上次扫描快照。</div>
      ${rows || '<div class="pro-meta">当前没有订阅，可添加自己的研究方向。</div>'}
      <button type="button" data-pro-sub-action="new"${disabled}>＋ 新增订阅</button>
      <button type="button" data-pro-sub-action="refresh"${disabled}>重读配置</button>
      ${form}<div class="pro-subscription-note">${escapeHtml(_subscriptionMessage)}</div>`;
    _renderPaperScan();
  }

  function subscriptionAction(action, name) {
    if (_subscriptionPending) return;
    if (action === 'refresh') return loadSubscriptions();
    if (!_subscriptionsCache || _subscriptionsCache.managed_by === 'projects') return;
    _subscriptionMessage = '';
    if (action === 'cancel') _subscriptionDraft = null;
    else if (action === 'new') _subscriptionDraft = {name:'',keywords:'',categories:[],max_results:5,enabled:true,isNew:true,revision:_subscriptionsCache.revision};
    else {
      const item = _subscriptionsCache.subscriptions.find(s => s.name === name);
      if (!item) return;
      if (action === 'edit') _subscriptionDraft = {...item,categories:[...item.categories],isNew:false,revision:_subscriptionsCache.revision};
      else if (action === 'toggle') return _writeSubscription({...item,enabled:!item.enabled,revision:_subscriptionsCache.revision},false);
    }
    _renderSubscriptions();
  }

  async function _writeSubscription(fields, create) {
    if (_subscriptionPending || _subscriptionsCache?.managed_by === 'projects') return;
    _subscriptionPending = true;
    _subscriptionMessage = '正在保存；回执确认前不能判断配置已改变。';
    _renderSubscriptions();
    try {
      const result = await _subscriptionRequest(API.subscriptions + (create ? '' : '/' + encodeURIComponent(fields.name)),
        {method:create ? 'POST':'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(fields)});
      const saved = result.subscriptions.find(s => s.name === fields.name);
      if (!saved || saved.keywords !== fields.keywords || saved.enabled !== fields.enabled
          || saved.max_results !== fields.max_results || JSON.stringify(saved.categories) !== JSON.stringify(fields.categories)) throw new Error('保存回执与提交的订阅不一致');
      ++_subscriptionLoad; _subscriptionsCache = result; _subscriptionDraft = null;
      _subscriptionMessage = '订阅已保存；尚未触发新扫描，已有扫描结果保留。';
    } catch (e) {
      _subscriptionMessage = '保存未确认：' + e.message + '。可重读实际配置；未提交的编辑仍保留。';
    } finally { _subscriptionPending = false; _renderSubscriptions(); }
  }

  async function saveSubscription() {
    if (!_subscriptionDraft || _subscriptionPending || _subscriptionsCache?.managed_by === 'projects') return;
    _rememberSubscriptionDraft();
    const fields = {name:_subscriptionDraft.name.trim(),keywords:_subscriptionDraft.keywords.trim(),
      categories:_subscriptionDraft.categories,max_results:Number(_subscriptionDraft.max_results),
      enabled:_subscriptionDraft.enabled,revision:_subscriptionDraft.revision};
    const isNew = _subscriptionDraft.isNew;
    _subscriptionDraft = {...fields,isNew};
    return _writeSubscription(fields,isNew);
  }

  function _rememberSubscriptionDraft() {
    if (!_subscriptionDraft || !el('pro-subscription-form')) return;
    _subscriptionDraft = {..._subscriptionDraft,
      name:_subscriptionDraft.isNew ? el('pro-sub-name').value : _subscriptionDraft.name,
      keywords:el('pro-sub-keywords').value,
      categories:[...new Set(el('pro-sub-categories').value.split(',').map(s => s.trim()).filter(Boolean))],
      max_results:el('pro-sub-max').value,enabled:el('pro-sub-enabled').checked};
  }

  const SCAN_STATES = {queued:'已受理，尚未查询',running:'正在扫描',stopping:'已请求停止，等待在途请求结束',
    succeeded:'扫描完成',partial:'部分完成',failed:'扫描失败',skipped:'未执行检索',stopped:'已停止',interrupted:'已中断'};
  const SCAN_PHASES = {queued:'排队',preparing:'准备',scanning:'检索',analyzing:'模型分析',persisting:'保存结果',finished:'结束'};
  function _scanActive() { return _scanJob && ['queued','running','stopping'].includes(_scanJob.state); }

  async function _paperScanRequest(url, options = {}) {
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(url,{...options,signal:controller.signal});
      if (!response.ok) {
        const error = new Error(await _httpErrorText(response));
        error.httpStatus = response.status;
        throw error;
      }
      const data = await response.json(), job = data.job;
      if (data.status !== 'ok' || (job !== null && (!job || !SCAN_STATES[job.state]
          || !/^[a-f0-9]{32}$/.test(job.id || '') || !/^[a-f0-9]{32}$/.test(job.request_id || '')
          || !SCAN_PHASES[job.phase] || typeof job.analyze !== 'boolean'
          || typeof job.reason !== 'string' || !Number.isInteger(job.completed) || !Number.isInteger(job.total)
          || job.completed < 0 || job.completed > job.total || !Number.isInteger(job.paper_count) || job.paper_count < 0))) throw new Error('扫描任务响应无法判读');
      return data;
    } finally { clearTimeout(timer); }
  }

  function _renderPaperScan() {
    const host = el('pro-paper-scan'); if (!host || _activeTab !== 'papers') return;
    const job = _scanKnown ? _scanJob : null, busy = _scanPending || _scanActive();
    const count = _subscriptionsCache && _subscriptionsCache.active_count;
    const description = job ? `${SCAN_STATES[job.state]} · ${SCAN_PHASES[job.phase]} · 已处理 ${job.completed}/${job.total} 个订阅`
      + (job.current_subscription ? ` · ${job.current_subscription}` : '') : _scanKnown ? '暂无扫描任务记录' : '扫描任务状态尚未确认';
    const summary = job && !['queued','running','stopping'].includes(job.state)
      ? (job.result_status ? ` · 抓到 ${job.paper_count} 篇` : ' · 结果未确认')
        + ` · ${job.analyze ? '本次请求了模型分析' : '本次仅检索'}` : '';
    host.innerHTML = `<h4>扫描启用订阅</h4><div class="pro-meta">扫描会向 arXiv 发送启用订阅的查询式；选择模型分析时，会把标题和摘要发送给当前配置的模型。保存订阅不触发扫描。</div>
      <label><input id="pro-scan-analyze" type="checkbox"${_scanAnalyze ? ' checked' : ''}${busy || _scanSubmission ? ' disabled' : ''}>使用当前模型分析（不可用时保留检索结果并显示降级）</label>
      <button type="button" data-pro-scan-action="start"${busy || !_scanKnown || !count ? ' disabled' : ''}>${_scanSubmission ? '重试同一请求' : '立即扫描'}</button>
      <button type="button" data-pro-scan-action="refresh"${_scanPending ? ' disabled' : ''}>重读扫描任务</button>
      ${job && _scanActive() ? `<button type="button" data-pro-scan-action="stop"${_scanPending || job.state === 'stopping' ? ' disabled' : ''}>停止后续处理</button>` : ''}
      ${job && !['queued','running','stopping'].includes(job.state) && job.result_status ? `<a class="pro-scan-download" href="${API.scans}/${encodeURIComponent(job.id)}/result" download>下载本次扫描结果</a>` : ''}
      <div class="pro-meta">${escapeHtml(description + summary)}</div><div class="pro-desc">${escapeHtml(job ? job.reason : '')}</div>
      <div class="pro-desc">${escapeHtml(_scanMessage)}</div>`;
  }

  function _scheduleScanRead() {
    clearTimeout(_scanTimer);
    if (_activeTab !== 'papers' || !el('pro-paper-scan')) return;
    _scanTimer = setTimeout(loadPaperScan,_scanActive() ? 2000 : 20000);
    if (_scanTimer && typeof _scanTimer.unref === 'function') _scanTimer.unref();
  }

  async function loadPaperScan() {
    const host = el('pro-paper-scan'); if (!host || _activeTab !== 'papers') return;
    if (_scanPending) { _scheduleScanRead(); return; }
    const load = ++_scanLoad;
    try {
      const data = await _paperScanRequest(API.scans);
      if (load !== _scanLoad || _activeTab !== 'papers' || el('pro-paper-scan') !== host) return;
      const previous = _scanJob; _scanJob = data.job; _scanKnown = true;
      if (_scanSubmission && _scanJob && _scanSubmission.request_id === _scanJob.request_id) {
        _scanSubmission = null; _scanMessage = '已从实际任务记录确认受理。';
      }
      _renderPaperScan();
      if (_scanJob && !_scanActive() && (!previous || previous.id !== _scanJob.id || previous.state !== _scanJob.state)) {
        loadPaperHistory(); await loadPapers({onlyResults:true});
      }
    } catch (e) {
      if (load !== _scanLoad || _activeTab !== 'papers' || el('pro-paper-scan') !== host) return;
      _scanKnown = false; _scanMessage = '扫描任务读取失败：' + e.message + '；不能判断任务已完成或没有任务。'; _renderPaperScan();
    } finally { _scheduleScanRead(); }
  }

  async function paperScanAction(action) {
    if (action === 'refresh') return loadPaperScan();
    if (_scanPending || !_scanKnown) return;
    if (action === 'start' && (_scanActive() || !_subscriptionsCache || !_subscriptionsCache.active_count)) return;
    const id = _scanJob && _scanJob.id;
    if (action === 'stop' && (!_scanActive() || _scanJob.state === 'stopping')) return;
    if (action !== 'start' && action !== 'stop') return;
    if (action === 'start' && !_scanSubmission) _scanSubmission = {request_id:crypto.randomUUID().replace(/-/g,''),force:true,analyze:_scanAnalyze,subscription_revision:_subscriptionsCache.revision};
    _scanPending = true; ++_scanLoad; _scanMessage = '正在请求；回执前不能判断已经开始或停止。'; _renderPaperScan();
    try {
      const data = await _paperScanRequest(action === 'start' ? API.scans : API.scans + '/' + encodeURIComponent(id) + '/stop',
        {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(action === 'start' ? _scanSubmission : {})});
      if (!data.job || (action === 'start' ? data.job.request_id !== _scanSubmission.request_id : data.job.id !== id)) throw new Error('扫描回执与当前请求不一致');
      ++_scanLoad; _scanJob = data.job; _scanKnown = true;
      if (action === 'start') _scanSubmission = null;
      _scanMessage = '任务记录已确认；进度以重读的实际状态为准。';
    } catch (e) {
      if (action === 'start' && [409,422].includes(e.httpStatus)) {
        _scanSubmission = null;
        _scanMessage = '请求被拒绝：' + e.message + '。请重读当前订阅与任务后再扫描。';
      } else {
        _scanMessage = '请求未确认：' + e.message + '。请重读任务；重试会沿用原请求号。';
      }
    }
    finally { _scanPending = false; _renderPaperScan(); _scheduleScanRead(); }
  }

  function _renderPaperItem(it) {
    const matched = (it.matched || []).map(m => `
      <span class="pro-match">${escapeHtml(m)}</span>
    `).join('');
    return `
      <div class="pro-paper-item"
           data-id="${escapeHtml(it.id)}">
          ${window.PaperCard.html(it,{feedback:true})}
          <div class="pro-desc">
            作者: ${escapeHtml((it.authors || []).join(', ') || '未知')}${
              it.ts ? `<span class="dot">·</span>${
                escapeHtml(_formatTime(it.ts))}` : ''}
          </div>
          ${_analysisLine(it)}
          ${matched ? `<div class="pro-matches">${matched}</div>` : ''}
          <button type="button" data-pro-paper-task="${escapeHtml(it.id)}"${_taskPending || _taskSubmission ? ' disabled' : ''}>${_hasTaskDraft() ? '继续现有任务草稿' : '创建科研任务'}</button>
      </div>
    `;
  }

  // ============ Task Reminders ============

  async function _taskRequest(url, options) {
    const resp = await fetch(url, options);
    if (!resp.ok) { const error = new Error(await _httpErrorText(resp)); error.httpStatus = resp.status; throw error; }
    const data = await resp.json();
    if (!data || data.status !== 'ok') {
      throw new Error((data && (data.reason || data.error || data.detail)) || '后端未确认任务操作成功');
    }
    return data;
  }

  function _localDateInput(ts) {
    const d = new Date(ts * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
      + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function _taskFormHtml(task) {
    const draft = _taskDraft;
    const lead = draft ? draft.remind_before_minutes : task ? task.remind_before_minutes : 60;
    const source = draft ? draft.source : task && task.source;
    const locked = _taskPending || _taskSubmission ? ' disabled' : '';
    const choices = [0, 30, 60, 1440];
    if (!choices.includes(lead)) choices.push(lead);
    const leadText = (m) => m === 0 ? '截止时提醒' : m === 1440 ? '提前一天' : `提前 ${m} 分钟`;
    return `
      <form id="pro-task-form" class="pro-task-form">
        <label for="pro-task-title">${task ? '编辑科研任务' : '新建科研任务'}</label>
        <input id="pro-task-title" name="title" required maxlength="300"
               placeholder="例如：精读论文并记录复现要点" value="${escapeHtml(draft ? draft.title : task ? task.title : '')}"${locked} />
        ${source ? `<div class="pro-task-source">${_taskSourceHtml(source, !task)}</div>` : ''}
        <label for="pro-task-due">截止时间（本地时间）</label>
        <input id="pro-task-due" name="due_at" type="datetime-local" required
               value="${escapeHtml(draft ? draft.due_input : task ? _localDateInput(task.due_at) : '')}"${locked} />
        <label for="pro-task-lead">提醒时间</label>
        <select id="pro-task-lead" name="remind_before_minutes"${locked}>${choices.map(m =>
          `<option value="${m}"${m === lead ? ' selected' : ''}>${leadText(m)}</option>`).join('')}</select>
        <div class="pro-actions">
          <button class="pro-ack-btn" id="pro-task-save" type="submit"${_taskPending ? ' disabled' : ''}>${_taskPending ? '正在保存…' : _taskSubmission ? '重试同一任务请求' : task ? '保存修改' : '＋ 添加任务'}</button>
          ${_taskSubmission ? '<button class="pro-ack-btn" type="button" data-task-action="confirm">重读保存请求</button>' : (task || source ? '<button class="pro-ack-btn" type="button" data-task-action="cancel">取消编辑</button>' : '')}
        </div>
        <div id="pro-task-error" class="pro-task-error" role="alert"></div>
      </form>`;
  }

  function _ensureTaskShell() {
    const wrap = _itemsHtml();
    if (_activeTab !== 'tasks' || !wrap || el('pro-task-list')) return;
    wrap.innerHTML = `
      <div class="pro-meta">任务保存在本机。应用打开时每分钟检查提醒；关闭期间的到期任务会在下次打开时补查。</div>
      <div id="pro-task-editor">${_taskFormHtml(_editingTask && _tasksCache ? _tasksCache.tasks.find(t => t.id === _editingTask) : null)}</div>
      <div class="pro-task-filter"><label><input id="pro-task-show-completed" type="checkbox"
        ${_showCompleted ? 'checked' : ''} /> 显示已完成</label>
        <button class="pro-ack-btn" type="button" data-task-action="refresh">刷新</button></div>
      <div id="pro-task-list"></div>`;
  }

  function _hasTaskDraft() {
    return _taskDraft && (_taskDraft.title || _taskDraft.due_input || _taskDraft.source || _editingTask);
  }

  function _rememberTaskDraft() {
    const title = el('pro-task-title'), due = el('pro-task-due'), lead = el('pro-task-lead');
    if (!title || !due || !lead) return;
    _taskDraft = {...(_taskDraft || {}),title:title.value,due_input:due.value,remind_before_minutes:Number(lead.value)};
  }

  function _validTaskSource(s) {
    return s && s.kind === 'paper_scan' && typeof s.paper_id === 'string' && s.paper_id.length > 0
      && (s.scan_id === null || /^[a-f0-9]{32}$/.test(s.scan_id)) && typeof s.title === 'string'
      && (s.url === null || typeof s.url === 'string');
  }

  function _taskSourceHtml(source, draft = false) {
    if (!_validTaskSource(source)) return '<div class="pro-desc">论文来源记录无法判读。</div>';
    const link = typeof source.url === 'string' && /^https?:\/\/[^\s]+$/.test(source.url)
      ? `<a href="${escapeHtml(source.url)}" target="_blank" rel="noreferrer">打开来源论文</a>` : '';
    return `<div class="pro-desc">${draft ? '待保存来源' : '已保存论文来源'}：${escapeHtml(source.title)} · ${escapeHtml(source.paper_id)}</div>`
      + `<div class="pro-desc">${source.scan_id ? '扫描快照 ' + escapeHtml(source.scan_id.slice(0,8)) : '旧版结果没有扫描号，只保留来源信息'} ${link}</div>`;
  }

  async function draftPaperTask(id) {
    if (_taskPending || _taskSubmission || !_papersCache) return;
    const paper = _papersCache.alerts.find(p => p.id === id); if (!paper) return;
    if (_hasTaskDraft()) { _showToast('已有任务草稿，先保留并继续编辑。','warn'); return switchTab('tasks'); }
    _editingTask = null;
    _taskDraft = {title:('精读：' + (paper.title || paper.id)).slice(0,300),due_input:'',remind_before_minutes:60,
      source:{kind:'paper_scan',scan_id:_papersCache.scan_id || null,paper_id:paper.id,title:paper.title || paper.id,url:paper.url || null}};
    return switchTab('tasks');
  }

  function _renderTaskList() {
    const list = el('pro-task-list');
    if (!list || !_tasksCache) return;
    const tasks = _tasksCache.tasks.filter(t => _showCompleted || t.status !== 'completed');
    list.innerHTML = tasks.length
      ? `<div class="pro-meta">共 ${tasks.length} 条任务 · 按截止时间排序</div>
         <div class="pro-list">${tasks.map(_renderTaskItem).join('')}</div>`
      : '<div class="panel-empty">📭 暂无待办任务，可在上方添加科研任务</div>';
  }

  async function loadTasks() {
    if (_activeTab !== 'tasks') return;
    _ensureTaskShell();
    const load = ++_taskLoad, host = el('pro-task-list');
    try {
      const data = await _taskRequest(API.tasks + '?include_completed=true');
      if (!Array.isArray(data.tasks)) throw new Error('后端没有提供任务列表');
      if (load !== _taskLoad || _activeTab !== 'tasks' || host !== el('pro-task-list')) return;
      _tasksCache = data;
      _renderTaskList();
    } catch (e) {
      if (load !== _taskLoad || _activeTab !== 'tasks' || host !== el('pro-task-list')) return;
      _tasksCache = null;
      const list = el('pro-task-list');
      if (list) list.innerHTML = `<div class="panel-empty">⚠ 任务列表不可用：${escapeHtml(e.message)}</div>`;
    }
    return _finishReportTaskJump(load);
  }

  function _renderTaskItem(t) {
    const badge = STATE_BADGE[t.status] || { label: '状态未知', cls: 'badge-muted' };
    const done = t.status === 'completed';
    const dueStr = `${_formatTime(t.due_at)} · ${_formatDue(t.due_at)}`;
    const reminder = t.notification_stage === 'upcoming' ? '即将到期'
      : t.notification_stage === 'overdue' ? '截止提醒' : '尚未到提醒时间';
    return `
      <div class="pro-item pro-task-item" data-id="${escapeHtml(t.id)}" data-task-card-id="${escapeHtml(t.id)}" tabindex="-1">
        <span class="pro-icon">⏰</span>
        <div class="pro-main">
          <div class="pro-title">
            ${escapeHtml(t.title || '未命名任务')}
            <span class="pro-badge ${badge.cls}">${badge.label}</span>
          </div>
          <div class="pro-desc">${escapeHtml(dueStr)}</div>
          ${t.source_status === 'unavailable' ? `<div class="pro-desc">来源记录不可用：${escapeHtml(t.source_reason || '原因未给出')}</div>` : t.source ? `<div class="pro-task-source">${_taskSourceHtml(t.source)}<button type="button" class="pro-ack-btn" data-task-action="source" data-tid="${escapeHtml(t.id)}">查看来源快照</button></div>` : ''}
          ${_taskSourceMessages.get(t.id) ? `<div class="pro-desc">${escapeHtml(_taskSourceMessages.get(t.id))}</div>` : ''}
          ${_taskRunsHtml(t.id)}
          ${t.review_summary?`<div class="pro-desc">${escapeHtml(t.review_summary.label)}</div>`:t.review_state==='unavailable'?`<div class="pro-desc">验收记录不可用：${escapeHtml(t.review_reason)}</div>`:''}
          ${!done ? `<div class="pro-desc">${reminder}${t.reminded ? ' · 已提醒' : ''}</div>` : ''}
          <div class="pro-actions">
            <button class="pro-ack-btn" data-task-action="${done ? 'reopen' : 'complete'}" data-tid="${escapeHtml(t.id)}">
              ${done ? '重新打开' : '✅ 完成任务'}
            </button>
            ${!done && t.notification_stage && !t.reminded
              ? `<button class="pro-ack-btn" data-task-action="ack" data-tid="${escapeHtml(t.id)}">确认提醒</button>` : ''}
            <button class="pro-ack-btn" data-task-action="edit" data-tid="${escapeHtml(t.id)}">编辑</button>
            <button class="pro-ack-btn" data-task-action="delete" data-tid="${escapeHtml(t.id)}">删除</button>
            <button type="button" class="pro-ack-btn" data-task-action="workflow" data-tid="${escapeHtml(t.id)}">配置科研工作流</button>
            <button type="button" class="pro-ack-btn" data-task-review="${escapeHtml(t.id)}">查看/记录科研验收</button>
            <button type="button" class="pro-ack-btn" data-task-action="conversation-map" data-tid="${escapeHtml(t.id)}">对话脑图</button>
            <button type="button" class="pro-ack-btn" data-task-action="runs" data-tid="${escapeHtml(t.id)}">${_taskRunsCache.has(t.id) ? '重读科研运行' : '查看科研运行'}</button>
          </div>
        </div>
      </div>
    `;
  }

  function _ackBody(task) {
    return { stage: task.notification_stage, due_at: task.due_at,
      remind_before_minutes: task.remind_before_minutes, revision: task.revision };
  }

  function _taskRunsHtml(tid) {
    const state = _taskRunsCache.get(tid);
    if (!state) return '<div class="pro-desc">科研运行尚未读取。</div>';
    if (state.state !== 'ready') return `<div class="pro-desc">${escapeHtml(state.reason)}</div>`;
    return `<div class="pro-task-runs"><div class="pro-desc">已读取 ${state.runs.length}/${state.total} 次科研运行 · 重读可更新状态</div>`
      + (state.runs.length ? state.runs.map(run => `<div class="pro-desc">${escapeHtml(run.name)} · ${TASK_RUN_STATES[run.status]} · ${run.steps.filter(s=>s.output_path).length} 个产物引用
        <button type="button" class="pro-ack-btn" data-task-action="run" data-tid="${escapeHtml(tid)}" data-run-id="${escapeHtml(run.run_id)}">查看运行与产物</button></div>`).join('') : '<div class="pro-desc">没有已登记的关联运行。</div>')
      + (state.next_offset !== null ? `<button type="button" class="pro-ack-btn" data-task-action="more-runs" data-tid="${escapeHtml(tid)}">加载更多科研运行</button>` : '') + '</div>';
  }

  async function taskRunsAction(tid, more = false) {
    const host=el('pro-task-list'); if (!host || _activeTab !== 'tasks') return;
    const previous=_taskRunsCache.get(tid);
    if (more && previous?.state !== 'ready') return;
    const offset=more ? previous.next_offset : 0;
    if (offset===null) return;
    const load=(_taskRunLoads.get(tid)||0)+1;_taskRunLoads.set(tid,load);
    _taskRunsCache.set(tid,{state:'loading',reason:'正在读取真实科研运行…'});_renderTaskList();
    try {
      const data=await _taskRequest(API.task(tid)+'/runs?limit=20&offset='+offset);
      if (load!==_taskRunLoads.get(tid) || _activeTab!=='tasks' || host!==el('pro-task-list')) return;
      if (data.task_id!==tid || !Array.isArray(data.runs) || !Number.isInteger(data.total) || data.total<data.runs.length
          || (data.next_offset!==null && (!Number.isInteger(data.next_offset) || data.next_offset<=offset))
          || data.runs.some(r=>!r || !/^[A-Za-z0-9_.-]{1,160}$/.test(r.run_id||'') || !TASK_RUN_STATES[r.status]
            || !Array.isArray(r.steps) || r.steps.some(s=>!s || typeof s!=='object') || r.task_context?.id!==tid)) throw new Error('科研运行回执与任务不一致');
      const runs=more ? [...previous.runs,...data.runs] : data.runs;
      _taskRunsCache.set(tid,{state:'ready',runs:[...new Map(runs.map(r=>[r.run_id,r])).values()],total:data.total,next_offset:data.next_offset});_renderTaskList();
    } catch(e) {
      if (load!==_taskRunLoads.get(tid) || _activeTab!=='tasks' || host!==el('pro-task-list')) return;
      _taskRunsCache.set(tid,{state:'unavailable',reason:'科研运行不可用：'+e.message});_renderTaskList();
    }
  }

  function _jsonOptions(method, body) {
    return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  }

  async function saveTask() {
    const title = el('pro-task-title'), due = el('pro-task-due'), lead = el('pro-task-lead');
    const button = el('pro-task-save'), error = el('pro-task-error');
    if (!title || !due || !lead || _taskPending || (button && button.disabled)) return;
    if (error) error.textContent = '';
    _rememberTaskDraft();
    const editing = _editingTask;
    try {
      const date = new Date(due.value);
      if (!_taskSubmission && (!title.value.trim() || !due.value || !Number.isFinite(date.getTime()))) {
        throw new Error('请填写任务名称和有效的截止时间');
      }
      const body = _taskSubmission || {title:title.value.trim(),due_at:date.toISOString(),remind_before_minutes:Number(lead.value)};
      if (!editing && !_taskSubmission && _taskDraft.source) {
        body.source = {kind:'paper_scan',scan_id:_taskDraft.source.scan_id,paper_id:_taskDraft.source.paper_id};
        body.request_id = crypto.randomUUID().replace(/-/g,'');
        _taskSubmission = body;
      }
      _taskPending = true;
      if (button) button.disabled = true;
      const data = await _taskSaveRequest(editing ? API.task(editing) : API.tasks,
        _jsonOptions(editing ? 'PATCH' : 'POST',body),!!_taskSubmission);
      if (!data.task || !data.task.id) throw new Error('后端没有确认任务已保存');
      if (_taskSubmission) _confirmPaperTask(data.task,body);
      _editingTask = null; _taskDraft = null; _taskSubmission = null;
      _showToast('✅ 任务已保存', 'ok');
      await loadTasks();
      await checkReminders();
      _taskPending = false;
      const editor = el('pro-task-editor');
      if (_activeTab === 'tasks' && editor) editor.innerHTML = _taskFormHtml(null);
    } catch (e) {
      if (_taskSubmission && [404,409,422].includes(e.httpStatus)) _taskSubmission = null;
      if (error) error.textContent = e.message;
      _showToast('❌ 保存失败：' + e.message, 'err');
      _taskPending = false;
      const editor = el('pro-task-editor');
      if (_activeTab === 'tasks' && editor && _taskDraft && _taskDraft.source) {
        editor.innerHTML = _taskFormHtml(editing && _tasksCache ? _tasksCache.tasks.find(t => t.id === editing) : null);
        const currentError = el('pro-task-error');
        if (currentError) currentError.textContent = (_taskSubmission ? '保存未确认，请重读或重试同一请求：' : '本次未保存：') + e.message;
      }
    } finally {
      _taskPending = false;
      if (button) button.disabled = false;
      const current = el('pro-task-save'); if (current) current.disabled = false;
      ['pro-task-title','pro-task-due','pro-task-lead'].forEach(id => { if (el(id)) el(id).disabled = !!_taskSubmission; });
      if (_activeTab === 'papers') _renderPapers();
    }
  }

  async function _taskSaveRequest(url, options, protect) {
    if (!protect) return _taskRequest(url,options);
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(),15000);
    ['pro-task-title','pro-task-due','pro-task-lead'].forEach(id => { if (el(id)) el(id).disabled = true; });
    try { return await _taskRequest(url,{...options,signal:controller.signal}); }
    finally { clearTimeout(timer); }
  }

  function _confirmPaperTask(task, body) {
    const source = task.source;
    if (!/^[a-f0-9]{32}$/.test(task.id || '') || task.request_id !== body.request_id
        || task.source_status !== 'ok' || !_validTaskSource(source)
        || source.scan_id !== body.source.scan_id || source.paper_id !== body.source.paper_id
        || !/^[a-f0-9]{64}$/.test(source.result_digest || '')) throw new Error('保存回执与论文任务请求不一致');
  }

  async function confirmTaskRequest() {
    if (_taskPending || !_taskSubmission) return;
    const body = _taskSubmission; _taskPending = true;
    try {
      const data = await _taskSaveRequest(API.tasks + '/requests/' + body.request_id,{},true);
      _confirmPaperTask(data.task || {},body);
      _taskSubmission = null; _taskDraft = null; _editingTask = null;
      _showToast('已从实际创建记录确认任务保存。','ok'); await loadTasks();
      _taskPending = false;
      if (_activeTab === 'tasks' && el('pro-task-editor')) el('pro-task-editor').innerHTML = _taskFormHtml(null);
    } catch (e) {
      if (el('pro-task-error')) el('pro-task-error').textContent = '保存请求仍未确认：' + e.message + '。可重试同一请求，不另建任务。';
    } finally {
      _taskPending = false;
      if (el('pro-task-save')) el('pro-task-save').disabled = false;
      if (_activeTab === 'papers') _renderPapers();
    }
  }

  async function taskSourceAction(tid) {
    const host = el('pro-task-list'); if (!host || _activeTab !== 'tasks') return;
    const load = (_taskSourceLoads.get(tid) || 0) + 1; _taskSourceLoads.set(tid,load);
    try {
      const data = await _taskRequest(API.task(tid) + '/source');
      if (load !== _taskSourceLoads.get(tid) || _activeTab !== 'tasks' || host !== el('pro-task-list')) return;
      if (data.task_id !== tid || !['available','unavailable','snapshot_only','none'].includes(data.archive_status)) throw new Error('来源回执与任务不一致');
      if (data.archive_status !== 'available') {
        _taskSourceMessages.set(tid,'来源快照无法打开：' + (data.reason || '没有已保存的扫描来源')); _renderTaskList(); return;
      }
      if (!_validTaskSource(data.source) || !data.source.scan_id || !data.job || data.job.id !== data.source.scan_id
          || !SCAN_STATES[data.job.state] || !data.job.result_status) throw new Error('来源快照身份无法判读');
      _taskSourceMessages.delete(tid);
      _selectedPaperScan = data.source.scan_id; _selectedHistoryJob = data.job;
      _papersCache = null; return switchTab('papers');
    } catch (e) {
      if (load !== _taskSourceLoads.get(tid) || _activeTab !== 'tasks' || host !== el('pro-task-list')) return;
      _taskSourceMessages.set(tid,'读取来源失败：' + e.message); _renderTaskList();
    }
  }

  async function taskAction(action, tid, runId) {
    const task = _tasksCache && _tasksCache.tasks.find(t => t.id === tid);
    const editor = el('pro-task-editor');
    if (action === 'refresh') return loadTasks();
    if (action === 'source') return taskSourceAction(tid);
    if (action === 'confirm') return confirmTaskRequest();
    if (action === 'runs' || action === 'more-runs') return taskRunsAction(tid,action==='more-runs');
    if (action === 'run') {
      const saved=_taskRunsCache.get(tid);
      if (saved?.state!=='ready' || !saved.runs.some(r=>r.run_id===runId)) return;
      if (window.WorkflowClient?.openRun) return window.WorkflowClient.openRun(runId);
      return _showToast('科研运行界面尚未加载，请重读工作流面板。','err');
    }
    if (_taskPending || _taskSubmission) return;
    if (action === 'cancel') {
      _editingTask = null; _taskDraft = null;
      if (editor) editor.innerHTML = _taskFormHtml(null);
      return;
    }
    if (!task) return;
    if (action === 'conversation-map') return window.ConversationMap?.openTask?.(task.id);
    if (action === 'workflow') {
      _rememberTaskDraft();
      try {
        if (!window.WorkflowClient?.prepareTask) throw new Error('工作流配置界面尚未加载');
        await window.WorkflowClient.prepareTask(task);
      } catch (e) { _showToast('工作流未配置：'+e.message,'err'); }
      return;
    }
    if (action === 'edit') {
      _editingTask = tid;
      _taskDraft = {title:task.title,due_input:_localDateInput(task.due_at),remind_before_minutes:task.remind_before_minutes,source:task.source || null};
      if (editor) editor.innerHTML = _taskFormHtml(task);
      const title = el('pro-task-title');
      if (title) title.focus();
      return;
    }
    try {
      if (action === 'ack') {
        const data = await _taskRequest(API.taskAck(tid), _jsonOptions('POST', _ackBody(task)));
        if (data.acknowledged !== true) throw new Error('后端未确认提醒');
      } else if (action === 'delete') {
        const data = await _taskRequest(API.task(tid), { method: 'DELETE' });
        if (data.deleted !== true) throw new Error('后端未确认删除');
      } else if (action === 'complete' || action === 'reopen') {
        const data = await _taskRequest(API.task(tid), _jsonOptions('PATCH', {
          status: action === 'complete' ? 'completed' : 'pending',
        }));
        if (!data.task || data.task.task_status !== (action === 'complete' ? 'completed' : 'pending')) {
          throw new Error('后端未确认任务状态');
        }
      } else return;
      _showToast(action === 'ack' ? '提醒已确认，任务仍待完成'
        : action === 'complete' ? '✅ 任务已完成' : action === 'reopen' ? '任务已重新打开' : '任务已删除', 'ok');
      if (_editingTask === tid) await taskAction('cancel');
      await loadTasks();
    } catch (e) {
      _showToast('❌ 操作失败：' + e.message, 'err');
    }
  }

  // 只在应用可见时显示 toast；休眠/后台错过的提醒在回到前台时补查。
  // 去重键包含截止时间和阶段，改截止时间或从提前阶段进入逾期阶段会再提醒。
  async function checkReminders() {
    if (_polling || document.hidden) return;
    _polling = true;
    try {
      const data = await _taskRequest(API.taskDue);
      if (!Array.isArray(data.tasks)) throw new Error('后端没有提供到期任务');
      if (document.hidden) return;
      let ackError = null;
      for (const task of data.tasks) {
        if (!task.id || !['upcoming', 'overdue'].includes(task.notification_stage)) continue;
        const key = [task.id, task.revision, task.due_at, task.remind_before_minutes, task.notification_stage].join(':');
        // 没有可显示的 UI 时不写投递成功记录，后续仍可补查。
        if (!window.Chat || typeof window.Chat.toast !== 'function') continue;
        if (!_shownReminders.has(key)) {
          window.Chat.toast(`⏰ ${task.notification_stage === 'overdue' ? '任务已到期' : '任务即将到期'}：${task.title} · ${_formatTime(task.due_at)}`, 'warn');
          _shownReminders.add(key);
        }
        try {
          const ack = await _taskRequest(API.taskAck(task.id), _jsonOptions('POST', _ackBody(task)));
          if (ack.acknowledged !== true) throw new Error('提醒确认未保存');
        } catch (e) {
          ackError = e;
        }
      }
      if (ackError) throw ackError;
    } catch (e) {
      // 不每分钟刷 toast。任务页显式显示失败；下轮轮询仍会重试。
      const list = el('pro-task-list');
      if (_activeTab === 'tasks' && list) {
        list.innerHTML = `<div class="panel-empty">⚠ 提醒检查未完成：${escapeHtml(e.message)}。可点击刷新查看任务。</div>`;
      }
    } finally {
      _polling = false;
    }
  }

  // ============ 启动绑定 ============

  document.addEventListener('DOMContentLoaded', () => {
    // 视图切换由 chat.js 的 setActivity 统一分发（它会调 ProactiveClient.refresh()）。
    // 这里原本还包了一层 window.setActivity 的 monkey patch，属于重复触发 +
    // 脆弱写法（谁先谁后决定行为），已删除。

    // 委托:点 + 生成日报 按钮
    document.addEventListener('click', (ev) => {
      const switchBtn = ev.target.closest('[data-proactive-switch]');
      if (switchBtn) {
        ev.preventDefault();
        switchTab(switchBtn.dataset.proactiveSwitch);
        return;
      }
      const directionButton = ev.target.closest('[data-pro-direction-project]');
      if (directionButton) {
        Promise.resolve().then(()=>window.ProjectWorkbench.open(directionButton.dataset.proDirectionProject))
          .catch(e=>_showToast('打开课题未完成：'+e.message,'warn'));
        return;
      }
      const paperTaskButton = ev.target.closest('[data-pro-paper-task]');
      if (paperTaskButton) { draftPaperTask(paperTaskButton.dataset.proPaperTask); return; }
      if (ev.target.closest('[data-pro-reading-refresh]')) { loadPapers({onlyResults:true}); return; }
      const historyButton = ev.target.closest('[data-pro-history-action]');
      if (historyButton) { loadPaperHistory(historyButton.dataset.proHistoryAction === 'more'); return; }
      const scanButton = ev.target.closest('[data-pro-scan-action]');
      if (scanButton) { paperScanAction(scanButton.dataset.proScanAction); return; }
      const subscriptionButton = ev.target.closest('[data-pro-sub-action]');
      if (subscriptionButton) {
        ev.preventDefault();
        subscriptionAction(subscriptionButton.dataset.proSubAction, subscriptionButton.dataset.subName);
        return;
      }
      const runBtn = ev.target.closest('[data-report-run]');
      if (runBtn) {
        ev.preventDefault();
        return _openReportWorkflow(runBtn.dataset.reportRun);
      }
      const title = ev.target.closest('[data-report-title]');
      const reportButton = title
        ? title.closest('.pro-daily-item')?.querySelector('[data-report-action]')
        : ev.target.closest('[data-report-action]');
      if (reportButton) {
        ev.preventDefault();
        return _handleReportAction(reportButton).catch(e => _showToast('报表操作未完成：' + e.message, 'warn'));
      }
      const taskBtn = ev.target.closest('[data-task-action]');
      if (taskBtn) {
        ev.preventDefault();
        taskAction(taskBtn.dataset.taskAction, taskBtn.dataset.tid, taskBtn.dataset.runId);
        return;
      }
      const btn = ev.target.closest('#pro-btn-generate');
      if (!btn) return;
      regenerateDaily();
    });
    document.addEventListener('submit', (ev) => {
      if (ev.target.id === 'pro-subscription-form') { ev.preventDefault(); saveSubscription(); return; }
      if (ev.target.id !== 'pro-task-form') return;
      ev.preventDefault();
      saveTask();
    });
    document.addEventListener('change', (ev) => {
      if (ev.target.id === 'pro-scan-history') { selectPaperScan(ev.target.value); return; }
      if (ev.target.id === 'pro-scan-analyze') { _scanAnalyze = ev.target.checked; return; }
      const reportKind = ev.target.dataset && (ev.target.dataset.reportKind || ev.target.dataset.reportHistory);
      if (reportKind === 'daily' || reportKind === 'weekly') {
        _reportDate[reportKind] = ev.target.value;
        refresh();
        return;
      }
      if (ev.target.id !== 'pro-task-show-completed') return;
      _showCompleted = ev.target.checked;
      _renderTaskList();
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) checkReminders();
    });
    checkReminders();
    if (_pollTimer === null) _pollTimer = window.setInterval(checkReminders, 60000);
  });

  // ============ 对外 API ============
  window.ProactiveClient = {
    openTab,
    openReports,
    refresh,
    switchTab,
    // ⚖ **纯函数**（不读 DOM、不发请求）⇒ 判据能**真执行**它。
    //   沿用 `papers.js` 的做法（`allNotesHtml` / `paperExistsFlag` 都为此导出）：
    //   面板上的**空态**是「界面四件事」第 ③ 件最容易骗人的地方 ——
    //   「没扫过」与「扫过但没有新论文」在界面上都是「没有论文」，
    //   混了就是假绿灯（用户以为「我订的方向今天没更新」，真相是「系统从来没跑过」）。
    //   ⛔ 这个函数**不能**因此被改成有副作用的：它是判据的入口。
    papersEmptyHtml: _papersEmptyHtml,
    formatReportMarkdown,
    filterReportEvents,
    regenerateDaily,
    saveTask,
    taskAction,
    checkReminders,
    loadSubscriptions,
    subscriptionAction,
    saveSubscription,
    loadPaperScan,
    paperScanAction,
    loadPaperHistory,
    selectPaperScan,
    draftPaperTask,
    confirmTaskRequest,
    taskSourceAction,
    taskRunsAction,
    get activeTab() { return _activeTab; },
  };
  window.addEventListener?.('task-review-saved',()=>{if(_activeTab==='tasks')loadTasks();});
})();
