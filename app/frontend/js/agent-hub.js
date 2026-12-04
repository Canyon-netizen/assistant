/* 多 Agent 协同台、当前运行通道与本地用量账本。 */
(function () {
  'use strict';

  const CLI = '/api/cli-agents';
  const JOBS = CLI + '/jobs';
  const USAGE = '/api/analytics/usage';
  const POLL_MS = 2500;
  const CLI_STATUS_TIMEOUT_MS = 20000;
  const HANDOFF_WAIT = '请等待任务结束或先取消后再发起接力';
  const JOB_CAPACITY = '并发 Agent 任务已达上限（最多同时运行 2 个），请等待当前任务完成或取消后再试';
  const SOFTWARE = {
    minimax_code: 'MiniMax Code (mcode CLI)', claude_code: 'Claude Code (claude CLI)',
    codex_cli: 'Codex CLI', antigravity_cli: 'Antigravity CLI (agy)',
    pi_cli: 'Pi Agent (pi)', hermes_cli: 'Hermes Agent (hermes)', ollama: '本机 Ollama', llama_cpp: '本机 llama.cpp',
    anthropic: 'Anthropic API', openai: 'OpenAI 兼容 API',
  };
  const AGENTS = {codex_cli: 'Codex CLI', claude_code: 'Claude Code', minimax_code: 'MiniMax Code', antigravity_cli: 'Antigravity CLI', pi_cli: 'Pi Agent', hermes_cli: 'Hermes Agent'};
  const JOB_STATUS = {
    queued: '排队中', pending: '排队中', running: '运行中', cancelling: '取消中',
    done: '已完成', completed: '已完成', succeeded: '已完成', ok: '已完成',
    failed: '失败', error: '失败', timed_out: '已超时', timeout: '已超时',
    cancelled: '已取消', canceled: '已取消',
  };
  const JOB_RANK = {
    queued: 0, pending: 0, running: 1, cancelling: 2,
    done: 3, completed: 3, succeeded: 3, ok: 3,
    error: 3, cancelled: 3, canceled: 3, failed: 3, timed_out: 3, timeout: 3,
  };
  const JOB_TIMESTAMPS = ['updated_at', 'finished_at', 'created_at'];
  const templates = [
    ['🔍 独立代码审查（只读）', '独立审查当前代码与变更，按严重程度报告问题、文件位置和验证方法。保持只读。', false],
    ['🧪 编写/修复单元测试', '检查目标代码和现有用例，补充或修复针对性的单元测试，运行相关用例并汇报结果。', true],
    ['📊 解析实验日志生成汇总脚本', '检查实验日志的格式与指标，编写可复用的汇总脚本，并说明如何运行和验证。', true],
  ];
  const clean = value => typeof value === 'string' ? value.trim() : '';
  const label = (map, key) => Object.hasOwn(map, key) ? map[key] : key;
  const el = id => document.getElementById(id);
  const jobUrl = jobId => JOBS + '/' + encodeURIComponent(jobId);
  const jobRank = job => Object.hasOwn(JOB_RANK, job.status) ? JOB_RANK[job.status] : -1;
  const ongoing = job => jobRank(job) >= 0 && jobRank(job) < 3;
  const agentName = provider => label(AGENTS, provider);
  const softwareName = provider => label(SOFTWARE, provider);

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[char]));
  }

  function formatRuntimeBadge(llmStatus, cliStatus, observationExpired = false) {
    const runtime = llmStatus?.runtime ?? llmStatus;
    const observed = clean(runtime?.provider) || clean(llmStatus?.configured_provider) ||
      clean(llmStatus?.provider) || clean(llmStatus?.active_provider) || clean(llmStatus?.active);
    const active = clean(cliStatus?.active_provider);
    const agents = Array.isArray(cliStatus?.agents) ? cliStatus.agents : [];
    const provider = cliStatus?.using_cli_agent === true && active ? active : observed || active;
    const agent = agents.find(item => item?.provider === provider);
    const matches = !observed || observed === provider;
    const configuredModel = matches ? clean(runtime?.model) || clean(llmStatus?.model) : '';
    const software = softwareName(provider) || '未配置引擎';
    const toolbarSoftware = provider === 'openai' ? 'OpenAI' : provider === 'minimax_code' ? AGENTS.minimax_code : software;
    const model = configuredModel || clean(agent?.default_model) || '模型未确认';
    const shortLabel = software + ' · ' + model;
    const hasTiming = Boolean(runtime && (runtime.ttl_seconds !== undefined || runtime.age_seconds !== undefined || runtime.checked_at !== undefined));
    const timingInvalid = hasTiming && !(Number.isFinite(runtime.age_seconds) && runtime.age_seconds >= 0 &&
      Number.isFinite(runtime.ttl_seconds) && runtime.ttl_seconds > 0 &&
      (runtime.checked_at === undefined || (Number.isFinite(runtime.checked_at) && runtime.checked_at > 0)));
    const expired = observationExpired || (Number.isFinite(runtime?.ttl_seconds) && runtime.ttl_seconds > 0 &&
      Number.isFinite(runtime?.age_seconds) && runtime.age_seconds >= runtime.ttl_seconds);
    const unavailable = matches && (runtime?.configured === false || runtime?.status === 'unconfigured' ||
      (!expired && (runtime?.reachable === false || ['error', 'degraded', 'unavailable'].includes(runtime?.status))) ||
      (runtime?.reachable === undefined && llmStatus?.available === false));
    const degraded = !provider || model === '模型未确认' || agent?.installed === false || unavailable;
    const generationVerified = runtime?.evidence === 'generation' && !timingInvalid;
    const healthy = !degraded && matches && !expired && generationVerified &&
      (runtime?.reachable === true ||
        (runtime?.reachable === undefined && (runtime?.available === true || runtime?.status === 'ok')));
    const reason = agent?.installed === false ? clean(agent.message) || '本机未安装'
      : expired ? '上次生成观测已过期'
      : (matches && clean(runtime?.reason)) || (healthy ? '最近生成成功' : '运行状态未确认');
    return {software, toolbarSoftware, model, shortLabel, tooltip: shortLabel + ' · ' + reason, healthy, degraded};
  }

  function formatTokenCount(value) {
    if (!Number.isFinite(value) || value <= 0) return '0';
    if (value < 1000) return String(Math.round(value));
    if (value < 999950) return Number((value / 1000).toFixed(1)) + 'k';
    return Number((value / 1000000).toFixed(2)) + 'M';
  }

  function buildHandoffPayload(job, targetAgent, extraInstruction, {allowSameAgent = false} = {}) {
    const target = clean(targetAgent).toLowerCase();
    if (!target) throw new Error('请选择接力 Agent');
    if (target === clean(job?.agent).toLowerCase() && !allowSameAgent) throw new Error('请选择不同的接力 Agent');
    const body = {target_agent: target};
    const instruction = clean(extraInstruction);
    if (instruction) body.extra_instruction = instruction;
    return body;
  }

  function _ensureStyles() {
    if (!document.head || el('agent-hub-styles')) return;
    const style = document.createElement('style');
    style.id = 'agent-hub-styles';
    style.textContent = `
      @layer components {
      #shell-runtime-pill {
        box-sizing:border-box; border:1px solid var(--border); border-radius:7px;
        background:var(--bg); color:var(--fg); font:inherit; cursor:pointer;
      }
      #tabbar #shell-runtime-pill {
        display:inline-flex; align-items:center; gap:7px; min-width:0; max-width:340px;
        margin-inline-start:10px; padding:5px 9px; border-radius:20px; font-size:12px; white-space:nowrap;
      }
      #sidebar-runtime-slot #shell-runtime-pill {
        display:flex; align-items:center; gap:7px; width:100%; min-width:0;
        padding:5px 9px; font-size:12px; white-space:nowrap;
      }
      #sidebar-runtime-slot .ah-runtime-label { flex:1; }
      .ah-runtime-label { display:flex; min-width:0; }
      .ah-runtime-software, .ah-runtime-model { min-width:0; overflow:hidden; text-overflow:ellipsis; }
      .ah-runtime-separator { flex:none; white-space:pre; }
      .ah-dot { flex:none; width:7px; height:7px; border-radius:50%; background:var(--fg-dim); }
      #shell-runtime-pill[data-health="healthy"] .ah-dot { background:var(--success); }
      #shell-runtime-pill[data-health="degraded"] .ah-dot { background:var(--warning); }
      #shell-runtime-pill:hover { border-color:var(--accent); }
      .ah-button:focus-visible, .ah-field :is(input, textarea, select):focus-visible,
      .ah-job select:focus-visible, #shell-runtime-pill:focus-visible, .ah-job summary:focus-visible {
        outline:2px solid var(--accent); outline-offset:2px;
      }
      .ah-button { padding:7px 10px; min-height:34px; font:inherit; line-height:1.25; }
      .ah-danger, .ah-error { color:var(--error); }
      .ah-muted, .ah-meta { color:var(--fg-dim); }
      .ah-popover, .ah-dialog {
        box-sizing:border-box; background:var(--bg); color:var(--fg);
        border:1px solid var(--border); border-radius:12px;
        line-height:1.45; font-size:13px; overflow-wrap:anywhere;
      }
      .ah-popover *, .ah-dialog * { box-sizing:border-box; }
      .ah-popover {
        position:fixed; z-index:var(--z-popover); width:min(448px, calc(100vw - 24px)); max-height:calc(100vh - 68px);
        overflow:auto; padding:14px; background:var(--bg-elevated);
      }
      .ah-popover[hidden] { display:none; }
      .ah-popover p, .ah-dialog p { margin:0; }
      .ah-popover h2, .ah-dialog h2, .ah-dialog h3 { color:var(--fg-strong); margin:0; }
      .ah-popover h2, .ah-dialog h3 { font-size:14px; }
      .ah-popover .ah-list + .ah-list { border-top:1px solid var(--border); padding-top:9px; margin-top:9px; }
      .ah-dialog {
        width:min(1040px, calc(100vw - 28px)); max-width:none; max-height:calc(100vh - 28px);
        margin:auto; padding:0; overflow:auto; accent-color:var(--accent);
      }
      .ah-dialog::backdrop { background:var(--fg); opacity:.28; }
      .ah-header {
        display:flex; justify-content:space-between; align-items:flex-start; gap:14px;
        padding:15px 20px; border-bottom:1px solid var(--border); background:var(--bg);
      }
      .ah-header h2 { font-size:20px; }
      .ah-header .ah-actions { justify-content:flex-end; }
      .ah-content { padding:18px 20px; }
      .ah-studio-grid { display:grid; grid-template-columns:minmax(0, 2fr) minmax(0, 3fr); gap:22px; }
      .ah-list { display:grid; gap:8px; align-content:start; min-width:0; }
      .ah-stack { display:grid; gap:13px; align-content:start; min-width:0; }
      .ah-actions { display:flex; align-items:center; flex-wrap:wrap; gap:7px; }
      .ah-field { display:grid; gap:5px; min-width:0; }
      .ah-field > label, .ah-field legend, .ah-kpi strong { color:var(--fg-strong); font-weight:600; }
      .ah-field :is(input:not([type="radio"]):not([type="checkbox"]), textarea, select), .ah-job select {
        min-width:0; width:100%; padding:7px 9px; border-radius:7px; border:1px solid var(--border);
        background:var(--bg-input); color:var(--fg); font:inherit;
      }
      .ah-field textarea { resize:vertical; }
      fieldset.ah-field { margin:0; padding:0; border:0; }
      .ah-agent-choice { display:flex; flex-wrap:wrap; gap:6px; }
      .ah-agent-choice .ah-button { display:grid; text-align:start; gap:3px; }
      .ah-agent-choice small { font-size:11px; }
      .ah-meta { font-size:12px; }
      .ah-job, .ah-kpi, .ah-insight { padding:10px 12px; border:1px solid var(--border); border-radius:9px; background:var(--bg-elevated); }
      .ah-job { display:grid; gap:8px; }
      .ah-dialog [role="status"]:empty { position:absolute; }
      .ah-row { display:flex; align-items:baseline; justify-content:space-between; gap:8px; flex-wrap:wrap; }
      .ah-job-title { color:var(--fg-strong); font-weight:600; }
      .ah-state { padding:2px 7px; border:1px solid var(--border); border-radius:12px; font-size:11px; }
      .ah-state[data-tone="active"] { color:var(--warning); }
      .ah-state[data-tone="done"] { color:var(--success); }
      .ah-state[data-tone="failed"] { color:var(--error); }
      .ah-job summary { cursor:pointer; }
      .ah-job pre {
        max-height:260px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere;
        padding:9px; margin:4px 0 0; border-radius:6px; background:var(--bg-input); color:var(--fg);
      }
      .ah-files { margin:4px 0; padding-inline-start:18px; }
      .ah-handoff { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:6px; }
      .ah-handoff .ah-field { grid-column:1 / -1; }
      .ah-kpis { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; }
      .ah-kpi span { display:block; color:var(--fg-dim); font-size:12px; }
      .ah-kpi strong { display:block; margin-top:5px; font-size:17px; font-variant-numeric:tabular-nums; }
      .ah-insight { border-inline-start:3px solid var(--accent); }
      .ah-progress { height:6px; overflow:hidden; background:var(--bg-input); border-radius:4px; }
      .ah-progress span { display:block; height:100%; background:var(--accent); }
      .ah-table-wrap { overflow:auto; }
      .ah-table { width:100%; border-collapse:collapse; text-align:start; }
      .ah-table :is(th,td) { padding:6px 8px; text-align:start; border-bottom:1px solid var(--border); }
      .ah-table :is(th,td):nth-child(n+2) { white-space:nowrap; font-variant-numeric:tabular-nums; }
      .ah-analytics-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; align-items:start; }
      @media (max-width:768px) {
        #tabbar { flex-wrap:wrap; min-height:58px; height:auto; }
        #tabbar #shell-runtime-pill { max-width:min(260px, 46vw); margin-inline-start:0; }
        .ah-studio-grid, .ah-analytics-grid { grid-template-columns:minmax(0,1fr); }
        .ah-kpis { grid-template-columns:repeat(2,minmax(0,1fr)); }
        .ah-content, .ah-header { padding:12px; }
      }
      }
    `;
    document.head.appendChild(style);
  }

  async function request(url, {body, signal, timeout = 8000} = {}) {
    if (signal?.aborted) throw new Error('请求已取消');
    // 关闭面板仅取消读取，写请求由服务端继续处理。
    const read = body === undefined ? new AbortController() : null;
    const abort = () => read?.abort();
    signal?.addEventListener('abort', abort, {once: true});
    const timer = read && setTimeout(abort, timeout);
    try {
      const response = await fetch(url, read ? {signal: read.signal} : {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
      });
      const data = await response.json().catch(() => null);
      if (response.ok && data && (data.status === undefined || data.status === 'ok')) return data;
      const detail = clean(data?.detail) || clean(data?.message) || clean(data?.error);
      const error = new Error(detail || (response.ok ? '服务未返回有效回执' : '请求未完成（HTTP ' + response.status + '）'));
      error.status = response.status;
      throw error;
    } catch (error) {
      if (read?.signal.aborted && !signal?.aborted) throw new Error('读取超时，请重试');
      throw error;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
    }
  }

  let cliStatus, cliError = '', badge = formatRuntimeBadge(), runtimePopover, topbarSerial = 0, activating = false;
  const installedAgents = status => (Array.isArray(status?.agents) ? status.agents : [])
    .filter(agent => agent?.installed === true && Object.hasOwn(AGENTS, agent.provider));
  const toast = (message, tone) => {
    if (window.ResearchShell?.toast) window.ResearchShell.toast(message, tone);
    else window.Chat?.toast?.(message, tone === 'error' ? 'warn' : tone);
  };

  function positionPopover() {
    const button = el('shell-runtime-pill');
    if (!button || !runtimePopover || runtimePopover.hidden) return;
    const rect = button.getBoundingClientRect();
    const width = window.innerWidth || document.documentElement.clientWidth;
    const height = window.innerHeight || document.documentElement.clientHeight;
    const above = button.dataset.shellSlot === 'sidebar-runtime' || rect.top > height * 0.5;
    const availableHeight = above ? rect.top - 20 : height - rect.bottom - 20;
    if (height > 0) runtimePopover.style.maxHeight = Math.max(0, availableHeight) + 'px';
    runtimePopover.style.left = Math.max(12, Math.min(rect.left, width - runtimePopover.offsetWidth - 12)) + 'px';
    runtimePopover.style.top = (above ? Math.max(12, rect.top - runtimePopover.offsetHeight - 8) : rect.bottom + 8) + 'px';
  }

  function closePopover(restoreFocus = false) {
    if (!runtimePopover || runtimePopover.hidden) return;
    runtimePopover.hidden = true;
    const button = el('shell-runtime-pill');
    button?.setAttribute('aria-expanded', 'false');
    if (restoreFocus) button?.focus();
  }

  let registryBound = false;
  function syncRegistryPopover() {
    if (!runtimePopover || typeof window.RAShellRegistry?.listStudios !== 'function') return;
    const studios = window.RAShellRegistry.listStudios();
    if (!studios.length) return;
    const existing = Array.from(runtimePopover.querySelectorAll('[data-ah-open]'));
    const byAction = new Map(existing.map(node => [node.dataset.ahOpen, node]));
    const groups = Array.from(runtimePopover.querySelectorAll('[data-ah-group]'));
    const gridFor = key => {
      const target = ['core', 'agents', 'quota'].includes(key) ? key : 'agents';
      const group = groups.find(node => node.dataset.ahGroup === target) || groups.find(node => node.dataset.ahGroup === 'agents');
      return group?.querySelector('.ah-group-grid') || null;
    };
    for (const studio of studios) {
      const actionId = studio.popoverId || studio.id;
      if (!actionId) continue;
      if (typeof studio.available === 'function' && !studio.available()) continue;
      const current = byAction.get(actionId);
      if (current) {
        if (current.dataset.ahRegistryStudio) {
          current.textContent = studio.popoverLabel || studio.title || actionId;
        }
        continue;
      }
      const grid = gridFor(studio.popoverGroup);
      if (!grid) continue;
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'ah-button';
      item.setAttribute('data-ah-open', actionId);
      item.setAttribute('data-ah-registry-studio', studio.id);
      if (studio.hasDialog !== false) item.setAttribute('aria-haspopup', 'dialog');
      item.textContent = studio.popoverLabel || studio.title || actionId;
      grid.appendChild(item);
      byAction.set(actionId, item);
    }
  }

  function bindRegistry() {
    if (registryBound || typeof window.RAShellRegistry?.onChange !== 'function') return;
    registryBound = true;
    window.RAShellRegistry.onChange(event => {
      if (event?.kind === 'studio') syncRegistryPopover();
    });
  }

  function paintTopbar() {
    const button = el('shell-runtime-pill');
    if (!button) return;
    button.title = badge.tooltip;
    button.setAttribute('aria-label', `模型运行状态，${badge.shortLabel}`);
    button.dataset.health = badge.healthy ? 'healthy' : badge.degraded ? 'degraded' : 'unknown';
    button.querySelector('.ah-runtime-software').textContent = badge.toolbarSoftware;
    button.querySelector('.ah-runtime-model').textContent = badge.model;
    if (!runtimePopover || runtimePopover.hidden) return;
    syncRegistryPopover();
    runtimePopover.dataset.health = button.dataset.health;
    runtimePopover.querySelector('#ah-popover-software').textContent = badge.software;
    runtimePopover.querySelector('#ah-popover-model').textContent = badge.model;
    runtimePopover.querySelector('#ah-popover-meta').textContent = badge.tooltip.slice(badge.shortLabel.length + 3);
    const focus = document.activeElement?.dataset.ahActivate;
    const agents = installedAgents(cliStatus);
    const engines = runtimePopover.querySelector('#ah-popover-engines');
    engines.innerHTML = agents.map(agent => {
      const active = agent.active === true || cliStatus.active_provider === agent.provider;
      return `<button type="button" class="ah-button ah-engine-item" data-ah-activate="${escapeHtml(agent.provider)}" data-active="${active ? 'true' : 'false'}"${active || activating ? ' disabled' : ''}>
        <span class="ah-engine-name">${escapeHtml(agentName(agent.provider))}</span>
        <span class="ah-engine-badge">${active ? '✓ 当前使用' : '点击激活'}</span>
      </button>`;
    }).join('') || `<p class="ah-meta" role="status">${escapeHtml(cliError || (cliStatus ? '未检测到已安装的本机 Agent。' : '正在读取安装状态…'))}</p>`;
    if (focus) {
      const controls = engines.querySelectorAll('[data-ah-activate]');
      (Array.from(controls).find(control => !control.disabled && control.dataset.ahActivate === focus) ||
        runtimePopover.querySelector('[data-ah-open]'))?.focus();
    }
    positionPopover();
  }

  function mountTopbar() {
    const slot = el('sidebar-runtime-slot');
    const target = slot || el('tabbar');
    if (!target || !document.body) return null;
    const mounted = el('shell-runtime-pill');
    if (mounted) return mounted;
    _ensureStyles();
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'shell-runtime-pill';
    button.setAttribute('aria-expanded', 'false');
    button.setAttribute('aria-controls', 'agent-hub-runtime-popover');
    button.innerHTML = '<span class="ah-dot" aria-hidden="true"></span>' +
      '<span class="ah-runtime-label"><span class="ah-runtime-software"></span>' +
      '<span class="ah-runtime-separator"> · </span><span class="ah-runtime-model"></span></span>' +
      '<span aria-hidden="true">' + (slot ? '▴' : '▾') + '</span>';
    if (slot) {
      button.dataset.shellSlot = 'sidebar-runtime';
      slot.appendChild(button);
    } else {
      const anchor = target.querySelector('.tabbar-spacer') || target.querySelector('.shell-breadcrumb');
      target.insertBefore(button, anchor ? anchor.nextSibling : target.firstChild);
    }

    runtimePopover = document.createElement('div');
    runtimePopover.id = 'agent-hub-runtime-popover';
    runtimePopover.className = 'ah-popover';
    runtimePopover.innerHTML = `
      <div class="ah-list ah-runtime-details">
        <h2 id="ah-popover-software"></h2><p id="ah-popover-model"></p><p class="ah-meta" id="ah-popover-meta"></p>
      </div>
      <section class="ah-list" aria-labelledby="ah-popover-engine-label">
        <h2 id="ah-popover-engine-label">一键切换本机 Agent 引擎</h2>
        <div class="ah-group-grid" id="ah-popover-engines"></div>
      </section>
      <section class="ah-group" data-ah-group="core" aria-labelledby="ah-core-workbenches">
        <h2 id="ah-core-workbenches">核心工作台</h2>
        <div class="ah-group-grid">
          <button type="button" class="ah-button" data-ah-open="gpu-cluster" aria-haspopup="dialog">🧪 实验室 GPU 与防封号</button>
          <button type="button" class="ah-button" data-ah-open="paper-studio" aria-haspopup="dialog">📝 论文精修与红队工作台</button>
          <button type="button" class="ah-button" data-ah-open="paper-figure" aria-haspopup="dialog">📊 论文配图顾问</button>
          <button type="button" class="ah-button" data-ah-open="code-workbench" aria-haspopup="dialog">🖥️ 代码与实验工作台</button>
        </div>
      </section>
      <details class="ah-group" data-ah-group="agents" open>
        <summary>智能体与多方案</summary>
        <div class="ah-group-grid">
          <button type="button" class="ah-button" data-ah-open="studio">🤖 打开多 Agent 协同台</button>
          <button type="button" class="ah-button" data-ah-open="multi-option" aria-haspopup="dialog">🔀 多方案生成与对比选择</button>
          <button type="button" class="ah-button" data-ah-open="workspace-harness" aria-haspopup="dialog">🧬 领域自进化与界面 Harness</button>
          <button type="button" class="ah-button" data-ah-open="superagent" aria-haspopup="dialog">🛰️ SuperAgent 总控与审批收件箱</button>
        </div>
      </details>
      <details class="ah-group" data-ah-group="quota">
        <summary>配额与外观</summary>
        <div class="ah-group-grid">
          <button type="button" class="ah-button" data-ah-open="budget-relay" aria-haspopup="dialog">⚡ 预算与自动接力</button>
          <button type="button" class="ah-button" data-ah-open="token-efficiency" aria-haspopup="dialog">📈 Token 使用效率分析</button>
          <button type="button" class="ah-button" data-ah-open="analytics">📊 查看 Token 用量与偏好</button>
          <button type="button" class="ah-button" data-ah-open="appearance">🎨 黑白主题与配色风格</button>
        </div>
      </details>`;
    runtimePopover.hidden = true;
    document.body.appendChild(runtimePopover);
    bindRegistry();
    syncRegistryPopover();
    button.addEventListener('click', () => {
      if (!runtimePopover.hidden) return closePopover();
      runtimePopover.hidden = false;
      button.setAttribute('aria-expanded', 'true');
      paintTopbar();
      runtimePopover.querySelector('[data-ah-open]')?.focus();
      return refreshTopbar();
    });
    runtimePopover.addEventListener('click', handlePopoverClick);
    document.addEventListener('click', event => {
      const path = event.composedPath?.();
      const inside = path ? path.includes(button) || path.includes(runtimePopover)
        : button.contains(event.target) || runtimePopover.contains(event.target);
      if (!inside) closePopover();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !runtimePopover.hidden) {
        event.preventDefault();
        closePopover(true);
      }
    });
    window.addEventListener('resize', positionPopover);
    if (typeof MutationObserver === 'function') {
      const observeSettings = () => {
        const settings = el('settings-modal');
        if (!settings) return false;
        let wasOpen = settings.classList.contains('open');
        new MutationObserver(() => {
          const isOpen = settings.classList.contains('open');
          if (wasOpen && !isOpen) void refreshTopbar();
          wasOpen = isOpen;
        }).observe(settings, {attributes: true, attributeFilter: ['class']});
        return true;
      };
      if (!observeSettings()) document.addEventListener('ra:assembled', observeSettings, {once: true});
    }
    paintTopbar();
    return button;
  }

  async function readAgents(signal) {
    const data = await request(CLI + '/status', {signal, timeout: CLI_STATUS_TIMEOUT_MS});
    if (!Array.isArray(data.agents)) throw new Error('无法读取本机 Agent 安装状态');
    return data;
  }

  async function refreshTopbar(shellState) {
    if (!mountTopbar()) return;
    const model = shellState?.model;
    if (model?.expired) {
      badge = formatRuntimeBadge(model.data, cliStatus, true);
      paintTopbar();
    }
    if (activating) return;
    const serial = ++topbarSerial;
    const [llm, cli] = await Promise.allSettled([
      model?.data ?? request('/api/chat/status'),
      readAgents(),
    ]);
    if (serial !== topbarSerial) return;
    cliStatus = cli.status === 'fulfilled' ? cli.value : null;
    cliError = cli.status === 'rejected' ? '安装状态读取失败：' + cli.reason.message : '';
    badge = formatRuntimeBadge(llm.status === 'fulfilled' ? llm.value : null, cliStatus, model?.expired);
    paintTopbar();
  }

  async function handlePopoverClick(event) {
    const action = event.target.closest('[data-ah-open]')?.dataset.ahOpen;
    if (action) {
      closePopover(true);
      if (action === 'studio') return openStudio();
      if (action === 'code-workbench') return window.CodeWorkbench?.open({trigger: el('shell-runtime-pill')});
      if (action === 'gpu-cluster') return window.GpuClusterPanel?.open?.({trigger: el('shell-runtime-pill')});
      if (action === 'paper-studio') return window.PaperStudio?.open?.({trigger: el('shell-runtime-pill')});
      if (action === 'paper-figure') return window.PaperFigureStudio?.open?.({trigger: el('shell-runtime-pill')});
      if (action === 'multi-option') return window.MultiOptionStudio?.open?.();
      if (action === 'workspace-harness') return window.WorkspaceHarness?.openStudio?.();
      if (action === 'superagent') return window.SuperAgentConsole?.open?.({trigger: el('shell-runtime-pill')});
      if (action === 'token-efficiency') return window.TokenEfficiencyPanel?.open?.();
      if (action === 'analytics') return openAnalytics();
      if (action === 'budget-relay') return window.BudgetRelayUI?.openStudio();
      if (action === 'appearance') return window.Appearance?.openStudio?.();
      const registered = window.RAShellRegistry?.listStudios?.().find(
        studio => (studio.popoverId || studio.id) === action || studio.id === action
      );
      if (typeof registered?.open === 'function') {
        return registered.open({trigger: el('shell-runtime-pill')});
      }
    }
    const provider = event.target.closest('[data-ah-activate]')?.dataset.ahActivate;
    if (activating || !installedAgents(cliStatus).some(agent => agent.provider === provider)) return;
    activating = true;
    ++topbarSerial;
    paintTopbar();
    try {
      const result = await request(CLI + '/activate', {body: {provider}});
      badge = formatRuntimeBadge({provider, model: result.model});
      cliStatus = {...cliStatus, active_provider: provider,
        agents: cliStatus.agents.map(agent => ({...agent, active: agent.provider === provider}))};
      toast('已切换至 ' + agentName(provider), 'success');
    } catch (error) {
      toast('切换未完成：' + error.message, 'error');
    } finally {
      activating = false;
      paintTopbar();
      await refreshTopbar();
    }
  }

  let modal, studioSessionId = 0;
  function openDialog(kind, title, context, content, headerActions = '') {
    const previousFocus = modal?.previousFocus ?? document.activeElement;
    modal?.close(false);
    closePopover();
    _ensureStyles();
    const node = document.createElement('dialog');
    node.id = 'agent-hub-' + kind;
    node.className = 'ah-dialog';
    node.setAttribute('aria-labelledby', node.id + '-title');
    node.innerHTML = `<header class="ah-header">
      <div><h2 id="${node.id}-title">${title}</h2>
      ${context.projectTitle ? `<p class="ah-meta">${escapeHtml(context.projectTitle)}</p>` : ''}</div>
      <div class="ah-actions">${headerActions}<button type="button" class="ah-button" data-ah-close autofocus>关闭</button></div>
      </header><div class="ah-content">${content}</div>`;
    const controller = new AbortController();
    const {signal} = controller;
    const sessionId = ++studioSessionId;
    const isOpen = () => sessionId === studioSessionId && !signal.aborted && node.open;
    const view = {node, previousFocus, signal, isOpen, close(restoreFocus = true) {
      if (controller.signal.aborted) return;
      controller.abort();
      if (modal === view) modal = null;
      node.close();
      node.remove();
      if (restoreFocus && previousFocus?.isConnected) previousFocus.focus();
    }};
    modal = view;
    node.querySelector('[data-ah-close]').addEventListener('click', () => view.close());
    node.addEventListener('cancel', event => { event.preventDefault(); view.close(); });
    node.addEventListener('close', () => view.close());
    document.body.appendChild(node);
    node.showModal();
    return view;
  }

  function savedWorkdir(projectId) {
    if (!projectId) return null;
    try { return window.localStorage.getItem('ra_project_workdir_' + projectId); }
    catch { return null; }
  }

  function saveWorkdir(projectId, value) {
    if (!projectId) return;
    try { window.localStorage.setItem('ra_project_workdir_' + projectId, value); }
    catch { /* 本地存储不可用时仍可派发任务。 */ }
  }

  function showMessage(node, message, error = false) {
    node.textContent = message;
    node.classList.toggle('ah-error', error);
  }

  function tokenOrDash(value) {
    return Number.isFinite(value) && value >= 0 ? formatTokenCount(value) : '—';
  }

  function jobUsage(usage) {
    if (!usage || !Number.isFinite(usage.total_tokens)) return '用量未记录';
    const sources = {exact: '精确计量', exact_api: '精确计量', exact_cli_json: '精确计量', estimated: '估算'};
    const source = Object.hasOwn(sources, usage.source) ? sources[usage.source] : '计量来源未知';
    return formatTokenCount(usage.total_tokens) + ' Token · ' + source;
  }

  function gitResult(job) {
    const receipt = job.git_receipt;
    const files = Array.isArray(receipt?.changed_files) ? receipt.changed_files : [];
    return `
      <div class="ah-meta">${receipt?.is_git_repo
        ? `Git 分支 ${escapeHtml(receipt.branch || '未知')} · ${files.length} 个变更文件`
        : receipt?.is_git_repo === false ? '工作目录无 Git 回执' : 'Git 回执待返回'}${job.workdir
        ? ` · ${escapeHtml(job.workdir)}` : ''}</div>
      ${files.length ? `<ul class="ah-files">${files.map(file =>
        `<li><code>${escapeHtml(typeof file === 'string' ? file : file?.path || file?.file)}</code></li>`).join('')}</ul>` : ''}`;
  }

  function jobResult(job) {
    return [
      ['输出', job.output], ['思考', job.thinking], ['标准错误', job.stderr], ['任务错误', job.error],
      ['Git 变更统计', job.git_receipt?.diff_stat],
    ].filter(([, value]) => value).map(([name, value]) =>
      `<div><strong>${name}</strong><pre tabindex="0">${escapeHtml(value)}</pre></div>`).join('') ||
      '<p class="ah-muted">暂无输出。</p>';
  }

  const jobTimestamp = value => typeof value === 'number' ? value : Date.parse(value);

  function jobVersionOrder(previous, next) {
    if (Number.isSafeInteger(previous.seq) && Number.isSafeInteger(next.seq) && previous.seq !== next.seq) {
      return next.seq - previous.seq;
    }
    for (const key of JOB_TIMESTAMPS) {
      const before = jobTimestamp(previous[key]), after = jobTimestamp(next[key]);
      if (Number.isFinite(before) && Number.isFinite(after)) return after - before;
    }
    return 0;
  }

  function mergeJobSnapshot(previous, next, summary) {
    const keepResult = (old, value) => value == null || value.length === 0 ||
      (summary && old?.length > value.length) ? old : value;
    const job = {...previous, ...next};
    if (!Number.isSafeInteger(next.seq)) job.seq = previous.seq;
    for (const key of JOB_TIMESTAMPS) {
      if (!Number.isFinite(jobTimestamp(next[key]))) job[key] = previous[key];
    }
    for (const key of ['output', 'stderr', 'thinking']) job[key] = keepResult(previous[key], next[key]);
    if (previous.git_receipt) {
      const receipt = Object.fromEntries(Object.entries(next.git_receipt ?? {}).map(([key, value]) =>
        [key, keepResult(previous.git_receipt[key], value)]));
      job.git_receipt = {...previous.git_receipt, ...receipt};
    }
    return job;
  }

  function openStudio(context = {}) {
    if (!document.body) return;
    const {projectId, defaultWorkdir} = context;
    const view = openDialog('studio', '🤖 多 Agent 协同台', context, `
      <div class="ah-studio-grid">
        <form class="ah-stack" id="ah-dispatch">
          <h3>派发任务</h3>
          <fieldset class="ah-field"><legend>选择 Agent</legend><div class="ah-agent-choice" id="ah-agent-options"></div></fieldset>
          <div class="ah-field"><label for="ah-workdir">本地仓库目录（可选）</label>
            <input id="ah-workdir" type="text" spellcheck="false" placeholder="/path/to/repository"></div>
          <fieldset class="ah-field"><legend>文件权限</legend>
            <label><input type="radio" name="ah-permission" id="ah-readonly" checked> 只读分析/审查（安全）</label>
            <label><input type="radio" name="ah-permission" id="ah-write"> 允许修改工作区文件</label>
          </fieldset>
          <div class="ah-field"><label for="ah-task">任务描述</label><textarea id="ah-task" rows="6" required></textarea></div>
          <div class="ah-actions" aria-label="任务模板">${templates.map(([name], index) =>
            `<button type="button" class="ah-button" data-ah-template="${index}">${name}</button>`).join('')}</div>
          <div class="ah-actions"><button class="ah-button ah-primary" id="ah-submit" type="submit" disabled>派发任务</button></div>
          <p class="ah-meta" id="ah-dispatch-status" role="status"></p>
        </form>
        <section class="ah-stack" aria-labelledby="ah-job-title">
          <div class="ah-row"><h3 id="ah-job-title">实时任务与接力</h3>
            <button type="button" class="ah-button" id="ah-refresh-jobs">重新读取</button></div>
          <p class="ah-meta" id="ah-job-list-status" role="status">正在读取任务…</p>
          <div class="ah-list" id="ah-jobs"></div>
        </section>
      </div>`, '<button type="button" class="ah-button" id="ah-open-usage">📊 用量与偏好</button>' +
      '<button type="button" class="ah-button" id="ah-open-code-workbench" aria-haspopup="dialog">🖥️ 代码与实验工作台</button>');
    const {node, signal, isOpen} = view;
    const find = selector => node.querySelector(selector);
    const form = find('#ah-dispatch');
    const workdir = find('#ah-workdir');
    const task = find('#ah-task');
    const submit = find('#ah-submit');
    const dispatchStatus = find('#ah-dispatch-status');
    const jobStatus = find('#ah-job-list-status');
    const jobsHost = find('#ah-jobs');
    const cards = new Map();
    let agents = [], selectedAgent = '', agentError = '', agentLoading = true;
    let sending = false, reloading = false, poller, jobRevision = 0, requestSeq = 0;
    const studioReads = {signal};
    const isCurrentCard = card => isOpen() && cards.get(card.job.job_id) === card;
    const canHandoff = card => jobRank(card.job) === 3 && !card.handoffConflictSeq;
    const listUrl = JOBS + '?limit=20' + (projectId ? '&project_id=' + encodeURIComponent(projectId) : '');
    workdir.value = savedWorkdir(projectId) ?? clean(defaultWorkdir);
    workdir.addEventListener('input', () => {
      if (isOpen()) saveWorkdir(projectId, workdir.value.trim());
    });
    find('#ah-open-usage').addEventListener('click', () => {
      if (isOpen()) return openAnalytics(context);
    });
    const workbenchEntry = find('#ah-open-code-workbench');
    workbenchEntry.addEventListener('click', () => {
      if (isOpen()) return window.CodeWorkbench?.open({...context, defaultWorkdir: workdir.value, trigger: workbenchEntry});
    });

    function paintAgents() {
      find('#ah-agent-options').innerHTML = Object.entries(AGENTS).map(([provider, name]) => {
        const installed = agents.some(agent => agent.provider === provider);
        const status = installed ? '已安装' : agentLoading ? '检测中' : agentError ? '状态未知' : '未安装';
        return `<button type="button" class="ah-button" data-ah-agent="${provider}" aria-pressed="${selectedAgent === provider}"${installed ? '' : ' disabled'}>
          <strong>${name}</strong><small>${status}</small></button>`;
      }).join('');
      submit.disabled = sending || !selectedAgent;
    }

    async function loadAgents() {
      if (!isOpen()) return;
      agentLoading = true;
      paintAgents();
      try {
        const status = await readAgents(signal);
        if (!isOpen()) return;
        agents = installedAgents(status);
        agentError = '';
        if (!agents.some(agent => agent.provider === selectedAgent)) {
          selectedAgent = (agents.find(agent => agent.active) || agents[0])?.provider || '';
        }
      } catch (error) {
        if (isOpen()) {
          agentError = error.message;
          showMessage(dispatchStatus, '安装状态读取失败：' + agentError, true);
        }
      } finally {
        if (isOpen()) {
          agentLoading = false;
          paintAgents();
          for (const card of cards.values()) updateCard(card, card.job);
        }
      }
    }

    function stopPolling() {
      if (poller !== undefined) clearInterval(poller);
      poller = undefined;
    }
    function startPolling() {
      if (poller === undefined) poller = setInterval(loadJobs, POLL_MS);
    }
    signal.addEventListener('abort', stopPolling, {once: true});

    async function readDetail(card, force = false) {
      const cached = !card.jobIsActive && card.hasDetail && !card.handoffConflictSeq;
      if (!isCurrentCard(card) || (!force && (card.detailSeq || cached))) return;
      const seq = ++requestSeq;
      card.detailSeq = seq;
      const snapshot = card.job;
      let reread = false;
      try {
        const {job} = await request(jobUrl(snapshot.job_id), studioReads);
        if (!isCurrentCard(card)) return;
        if (job?.job_id !== snapshot.job_id) throw new Error('任务回执无法判读');
        if (applyJob(card, job, seq)) {
          card.hasDetail = true;
          if (card.handoffConflictSeq && seq >= card.handoffConflictSeq && jobRank(job) === 3) {
            card.handoffConflictSeq = 0;
            updateCard(card, card.job);
          }
          if (card.detailSeq === seq) showMessage(card.node.querySelector('.ah-detail-status'), '');
        } else {
          // 列表或操作回执在等待期间有更新时，补读一次详情。
          reread = card.job !== snapshot;
        }
      } catch (error) {
        if (isCurrentCard(card) && card.detailSeq === seq) {
          showMessage(card.node.querySelector('.ah-detail-status'), '详情读取失败：' + error.message, true);
        }
      } finally {
        if (isCurrentCard(card) && card.detailSeq === seq) {
          card.detailSeq = 0;
          if (reread && card.details.open) void readDetail(card);
        }
      }
    }

    function updateCard(card, job) {
      if (card.jobIsActive && !ongoing(job)) card.hasDetail = false;
      card.job = job;
      card.jobIsActive = ongoing(job);
      const findInCard = selector => card.node.querySelector(selector);
      findInCard('.ah-job-title').textContent = (job.agent_label || agentName(job.agent) || 'Agent') + ' · ' + (job.model || '模型未确认');
      const state = findInCard('.ah-state');
      state.textContent = label(JOB_STATUS, job.status) || '状态未知';
      state.dataset.tone = card.jobIsActive ? 'active' : ['done', 'completed', 'succeeded', 'ok'].includes(job.status) ? 'done'
        : ['failed', 'error', 'timed_out', 'timeout'].includes(job.status) ? 'failed' : '';
      const elapsed = job.elapsed_s ?? (card.jobIsActive ? Math.max(0, (Date.now() - Date.parse(job.created_at)) / 1000) : null);
      findInCard('.ah-job-meta').textContent = [
        Number.isFinite(elapsed) ? elapsed.toFixed(1) + ' 秒' : '',
        jobUsage(job.usage), job.handoff_from_job_id ? '来源任务 ' + job.handoff_from_job_id : '',
      ].filter(Boolean).join(' · ');
      findInCard('.ah-job-task').textContent = job.task || '';
      const gitHtml = gitResult(job);
      if (gitHtml !== card.gitHtml) {
        findInCard('.ah-job-git').innerHTML = gitHtml;
        card.gitHtml = gitHtml;
      }
      const detailsHtml = jobResult(job);
      if (detailsHtml !== card.detailsHtml) {
        findInCard('.ah-job-result').innerHTML = detailsHtml;
        card.detailsHtml = detailsHtml;
      }
      const cancel = findInCard('[data-ah-cancel]');
      cancel.hidden = !card.jobIsActive;
      cancel.disabled = !!card.action || job.status === 'cancelling';
      const options = agents.filter(agent => agent.provider !== job.agent);
      const handoff = findInCard('select');
      const optionsHtml = '<option value="">选择其他 Agent</option>' + options.map(agent =>
        `<option value="${escapeHtml(agent.provider)}">${escapeHtml(agentName(agent.provider))}</option>`).join('');
      if (card.optionsHtml !== optionsHtml) {
        const value = handoff.value;
        handoff.innerHTML = optionsHtml;
        handoff.value = options.some(agent => agent.provider === value) ? value : '';
        card.optionsHtml = optionsHtml;
      }
      const handoffButton = findInCard('[data-ah-handoff]');
      const disabled = !canHandoff(card) || !options.length || !!card.action;
      handoff.disabled = disabled;
      handoffButton.disabled = disabled || !handoff.value;
      findInCard('[data-ah-instruction]').disabled = disabled;
      findInCard('[data-ah-write]').disabled = disabled;
      const handoffTip = card.jobIsActive || card.handoffConflictSeq ? HANDOFF_WAIT : '';
      findInCard('.ah-handoff').title = handoffTip;
      handoffButton.title = handoffTip;
    }

    function createCard(job) {
      const row = document.createElement('article');
      row.className = 'ah-job';
      row.innerHTML = `
        <div class="ah-row"><strong class="ah-job-title"></strong><span class="ah-state"></span></div>
        <p class="ah-job-meta ah-meta"></p><p class="ah-job-task"></p>
        <div class="ah-job-git"></div>
        <details><summary>输出、错误与变更统计</summary>
          <p class="ah-detail-status ah-meta" role="status"></p><div class="ah-job-result ah-list"></div>
        </details>
        <button class="ah-button" type="button" data-ah-cancel>取消</button>
        <div class="ah-handoff"><select aria-label="接力 Agent"></select>
          <button class="ah-button" type="button" data-ah-handoff>🔁 换其他 Agent 接力</button>
          <label class="ah-field"><input type="text" data-ah-instruction aria-label="补充接力指令" placeholder="补充接力指令（可选）"></label>
          <label class="ah-field"><span><input type="checkbox" data-ah-write> 允许接力 Agent 修改文件</span></label>
        </div>
        <p class="ah-card-status ah-meta" role="status"></p>`;
      const card = {node: row, details: row.querySelector('details')};
      card.details.addEventListener('toggle', () => {
        if (card.details.open && !card.detailSeq) return readDetail(card, true);
      });
      row.querySelector('select').addEventListener('change', () => {
        if (isCurrentCard(card)) updateCard(card, card.job);
      });
      row.querySelector('[data-ah-cancel]').addEventListener('click', () => jobAction(card, 'cancel'));
      row.querySelector('[data-ah-handoff]').addEventListener('click', () => jobAction(card, 'handoff'));
      cards.set(job.job_id, card);
      jobsHost.appendChild(row);
      return card;
    }

    function applyJob(card, job, seq, summary = false) {
      const previous = card.job;
      if (previous) {
        const rank = jobRank(job) - jobRank(previous);
        const version = jobVersionOrder(previous, job);
        // 生命周期不可倒退。同阶段且版本相同时，按请求发出顺序合并。
        if (rank < 0 || version < 0 || (!rank && !version && seq < card.jobSeq)) return false;
        job = mergeJobSnapshot(previous, job, summary);
      }
      card.jobSeq = Math.max(card.jobSeq ?? 0, seq);
      updateCard(card, job);
      return true;
    }

    function recordJob(job, seq, summary = false) {
      if (!clean(job?.job_id)) throw new Error('任务回执无法判读');
      const card = cards.get(job.job_id) || createCard(job);
      applyJob(card, job, seq, summary);
      return card;
    }

    async function loadJobs() {
      if (reloading || !isOpen()) return;
      reloading = true;
      const seq = ++requestSeq;
      const revision = jobRevision;
      try {
        const {jobs, active_count} = await request(listUrl, studioReads);
        if (!isOpen() || revision !== jobRevision) return;
        if (!Array.isArray(jobs) || jobs.some(job => !clean(job?.job_id))) throw new Error('任务列表无法判读');
        const ids = new Set(jobs.map(job => job.job_id));
        for (const [id, card] of cards) {
          if (!ids.has(id) && !card.action) {
            card.node.remove();
            cards.delete(id);
          }
        }
        // 已存在的卡片保留交互状态。新任务按服务端列表顺序插入。
        let next = jobsHost.firstChild;
        let visibleActive = 0;
        let needsHandoffRefresh = false;
        for (const job of jobs) {
          const card = recordJob(job, seq, true);
          if (next !== card.node) jobsHost.insertBefore(card.node, next);
          next = card.node.nextSibling;
          if (card.jobIsActive) visibleActive++;
          if (card.handoffConflictSeq) needsHandoffRefresh = true;
          if (card.details.open || card.handoffConflictSeq) void readDetail(card);
        }
        const outsideList = projectId ? 0 : Math.max(0, (Number(active_count) || 0) - jobs.filter(ongoing).length);
        const activeCount = visibleActive + outsideList;
        showMessage(jobStatus, jobs.length ? activeCount + ' 个活跃任务 · 最近 ' + jobs.length + ' 条' : '暂无任务。');
        if (activeCount || needsHandoffRefresh) startPolling();
        else stopPolling();
      } catch (error) {
        if (isOpen() && revision === jobRevision) showMessage(jobStatus, '任务列表读取失败：' + error.message, true);
      } finally {
        if (isOpen()) {
          reloading = false;
          if (revision !== jobRevision) void loadJobs();
        }
      }
    }

    async function jobAction(card, action) {
      if (!isCurrentCard(card) || card.action || (action === 'handoff' && !canHandoff(card))) return;
      const statusNode = card.node.querySelector('.ah-card-status');
      try {
        let body = {};
        if (action === 'handoff') {
          body = buildHandoffPayload(card.job, card.node.querySelector('select').value,
            card.node.querySelector('[data-ah-instruction]').value);
          body.allow_write = card.node.querySelector('[data-ah-write]').checked;
        }
        card.action = action;
        updateCard(card, card.job);
        showMessage(statusNode, action === 'handoff' ? '正在派发接力…' : '正在取消…');
        const seq = ++requestSeq;
        const result = await request(jobUrl(card.job.job_id) + '/' + action, {body, signal});
        if (!isCurrentCard(card)) return;
        jobRevision++;
        if (action === 'handoff') {
          if (recordJob(result.job, seq).jobIsActive) startPolling();
        } else if (result.job?.job_id === card.job.job_id) applyJob(card, result.job, seq);
        showMessage(statusNode, action === 'handoff' ? '已派发接力任务。' : '已提交取消请求。');
        void loadJobs();
      } catch (error) {
        if (!isCurrentCard(card)) return;
        showMessage(statusNode, error.status === 429 ? JOB_CAPACITY : error.message, true);
        if (action === 'handoff' && error.status === 409) {
          // 保留已确认的终态与回执，等冲突后的详情确认源任务已结束再开放接力。
          card.handoffConflictSeq = requestSeq + 1;
          await readDetail(card, true);
          if (isCurrentCard(card) && card.handoffConflictSeq) startPolling();
        }
      } finally {
        if (isCurrentCard(card)) {
          card.action = null;
          updateCard(card, card.job);
        }
      }
    }

    form.addEventListener('click', event => {
      if (!isOpen()) return;
      const provider = event.target.closest('[data-ah-agent]')?.dataset.ahAgent;
      if (provider && agents.some(agent => agent.provider === provider)) {
        selectedAgent = provider;
        paintAgents();
        form.querySelector('[aria-pressed="true"]')?.focus();
      }
      const template = templates[event.target.closest('[data-ah-template]')?.dataset.ahTemplate];
      if (!template) return;
      const [, text, mayWrite] = template;
      task.value = text;
      // 写权限由用户直接选择。只读模板会撤回先前授予的写权限。
      if (!mayWrite) find('#ah-readonly').checked = true;
      task.focus();
    });

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!isOpen() || sending || !selectedAgent) return;
      const prompt = task.value.trim();
      if (!prompt) return showMessage(dispatchStatus, '请输入任务描述。', true);
      const dir = workdir.value.trim();
      const body = {agent: selectedAgent, task: prompt, allow_write: find('#ah-write').checked};
      if (projectId) body.project_id = projectId;
      if (dir) body.workdir = dir;
      saveWorkdir(projectId, dir);
      sending = true;
      submit.disabled = true;
      submit.textContent = '正在派发…';
      showMessage(dispatchStatus, '');
      try {
        const seq = ++requestSeq;
        const {job} = await request(JOBS, {body, signal});
        if (!isOpen()) return;
        jobRevision++;
        if (recordJob(job, seq).jobIsActive) startPolling();
        if (task.value.trim() === prompt) task.value = '';
        showMessage(dispatchStatus, '任务已派发。');
        void loadJobs();
      } catch (error) {
        if (isOpen()) showMessage(dispatchStatus, error.status === 429 ? JOB_CAPACITY : error.message, true);
      } finally {
        if (isOpen()) {
          sending = false;
          submit.disabled = !selectedAgent;
          submit.textContent = '派发任务';
        }
      }
    });
    find('#ah-refresh-jobs').addEventListener('click', () => {
      void loadJobs();
      if (!agentLoading) void loadAgents();
    });
    return Promise.all([loadAgents(), loadJobs()]);
  }

  const rows = value => Array.isArray(value) ? value.filter(row => row && typeof row === 'object') : [];
  const calls = row => row.calls;
  const share = (part, total) => Number.isFinite(part) && total > 0 ? Math.min(100, Math.max(0, 100 * part / total)) : 0;
  const percent = number => number.toLocaleString('zh-CN', {maximumFractionDigits: 1}) + '%';

  function rankUsage(models, key) {
    const groups = new Map();
    for (const row of models) {
      const name = key(row);
      const group = groups.get(name) || {name, calls: 0, total_tokens: 0};
      group.calls += Number.isFinite(row.calls) ? row.calls : 0;
      group.total_tokens += Number.isFinite(row.total_tokens) ? row.total_tokens : 0;
      groups.set(name, group);
    }
    return [...groups.values()].sort((a, b) => b.calls - a.calls || b.total_tokens - a.total_tokens);
  }

  function usageTable(rows, headings, empty) {
    if (!rows.length) return `<p class="ah-muted">${empty}</p>`;
    return `<div class="ah-table-wrap"><table class="ah-table">
      <thead><tr>${headings.map(heading => `<th scope="col">${heading}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(([name, ...cells]) => `<tr><th scope="row">${escapeHtml(name)}</th>${cells.map(cell =>
        `<td>${escapeHtml(cell)}</td>`).join('')}</tr>`).join('')}</tbody>
      </table></div>`;
  }

  function renderAnalyticsHtml(data = {}, context = {}) {
    const totals = data?.totals ?? {};
    const prefs = data?.preferences ?? {};
    const agents = rows(data?.by_agent);
    const models = rows(data?.by_model);
    const projects = rows(data?.by_project);
    const metrics = [
      ['总调用次数', tokenOrDash(calls(totals))],
      ['总 Token', tokenOrDash(totals.total_tokens)],
      ['精确计量 / 估算（调用）', tokenOrDash(totals.exact_calls) + ' / ' + tokenOrDash(totals.estimated_calls)],
      ['最常用模型与软件', [clean(prefs.top_model), softwareName(clean(prefs.top_software))].filter(Boolean).join(' · ') || '—'],
    ];
    const preferenceRows = key => rankUsage(models, key).map(row => [
      row.name, tokenOrDash(row.calls), calls(totals) > 0 ? percent(share(row.calls, calls(totals))) : '—', tokenOrDash(row.total_tokens),
    ]);
    const rankColumns = ['名称', '调用', '调用占比', 'Token'];
    const projectRows = projects.map(row => [
      row.project_title || context.projectTitles?.get(row.project_id) ||
        (row.project_id === context.projectId && context.projectTitle) || row.project_id || '未绑定课题',
      tokenOrDash(calls(row)), tokenOrDash(row.total_tokens),
    ]);
    return `
      <div class="ah-stack">
        <div class="ah-kpis">${metrics.map(([name, value]) =>
          `<div class="ah-kpi"><span>${name}</span><strong>${escapeHtml(value)}</strong></div>`).join('')}</div>
        <section class="ah-insight" aria-label="偏好洞察"><p>${escapeHtml(prefs.summary || '暂无偏好总结。')}</p></section>
        <section class="ah-list" aria-labelledby="ah-usage-agent-title">
          <h3 id="ah-usage-agent-title">各 Agent Token 消耗</h3>
          ${agents.map(row => {
            const name = row.label || agentName(row.caller_agent || row.agent) || '未命名 Agent';
            const portion = share(row.total_tokens, totals.total_tokens);
            return `<div class="ah-job">
              <div class="ah-row"><strong>${escapeHtml(name)}</strong><span>${tokenOrDash(row.total_tokens)} Token · ${percent(portion)}</span></div>
              <div class="ah-progress" aria-hidden="true"><span style="width:${portion}%"></span></div>
              <p class="ah-meta">Input ${tokenOrDash(row.input_tokens)} · Output ${tokenOrDash(row.output_tokens)} · Thinking ${tokenOrDash(row.thinking_tokens)}</p>
            </div>`;
          }).join('') || '<p class="ah-muted">当前范围内暂无 Agent 用量记录。</p>'}
        </section>
        <div class="ah-analytics-grid">
          <section class="ah-list"><h3>模型使用排行</h3>${usageTable(
            preferenceRows(row => row.model_name || row.model || '未命名模型'), rankColumns, '暂无模型使用记录。')}</section>
          <section class="ah-list"><h3>软件使用排行</h3>${usageTable(
            preferenceRows(row => row.software_label || softwareName(row.software_runtime || row.software) || '软件未记录'),
            rankColumns, '暂无软件使用记录。')}</section>
        </div>
        <section class="ah-list"><h3>各课题累计消耗</h3>${usageTable(
          projectRows, ['课题', '调用', 'Token'], '当前范围内暂无课题用量记录。')}</section>
      </div>`;
  }

  function openAnalytics(context = {}) {
    if (!document.body) return;
    const view = openDialog('analytics', '📊 用量与偏好分析', context, `
      <div class="ah-stack">
        <div class="ah-row">
          <div class="ah-actions" role="group" aria-label="统计范围">
            ${[7, 30, 90].map(days => `<button type="button" class="ah-button" data-ah-days="${days}" aria-pressed="${days === 30}">${days}天</button>`).join('')}
            ${context.projectId ? '<label><input type="checkbox" id="ah-project-filter" checked> 仅当前课题</label>' : ''}
          </div>
          <button type="button" class="ah-button ah-danger" id="ah-clear-usage">清空本地记录</button>
        </div>
        <p class="ah-meta" id="ah-usage-status" role="status"></p>
        <div id="ah-usage-content"></div>
      </div>`);
    const {node, signal, isOpen} = view;
    const contents = node.querySelector('#ah-usage-content');
    const notice = node.querySelector('#ah-usage-status');
    const clearButton = node.querySelector('#ah-clear-usage');
    const projectFilter = node.querySelector('#ah-project-filter');
    const daysButtons = node.querySelectorAll('[data-ah-days]');
    let days = 30, serial = 0, clearing = false, projectTitles;

    async function loadUsage(success = '') {
      if (!isOpen()) return;
      const revision = ++serial;
      const project = projectFilter?.checked ? '&project_id=' + encodeURIComponent(context.projectId) : '';
      contents.textContent = '';
      showMessage(notice, '正在读取用量…');
      try {
        const data = await request(USAGE + '?days=' + days + project, {signal});
        if (!isOpen() || revision !== serial) return;
        if (!data.totals || !['by_agent', 'by_model', 'by_project'].every(key => Array.isArray(data[key]))) {
          throw new Error('用量回执无法判读');
        }
        const paint = () => {
          contents.innerHTML = renderAnalyticsHtml(data, {...context, projectTitles});
          showMessage(notice, success);
        };
        paint();
        if (!projectTitles && data.by_project.some(row => row?.project_id && row.project_id !== context.projectId && !row.project_title)) {
          try {
            const result = await request('/api/research-projects?include_archived=true', {signal});
            if (!isOpen() || revision !== serial) return;
            projectTitles = new Map(rows(result.projects).map(row => [row.id, row.title]));
            paint();
          } catch { /* 课题目录不可读时仍显示课题 ID 与用量。 */ }
        }
      } catch (error) {
        if (isOpen() && revision === serial) showMessage(notice, '用量读取失败：' + error.message, true);
      }
    }

    for (const button of daysButtons) {
      button.addEventListener('click', () => {
        if (!isOpen()) return;
        days = Number(button.dataset.ahDays);
        for (const item of daysButtons) item.setAttribute('aria-pressed', String(item === button));
        return loadUsage();
      });
    }
    projectFilter?.addEventListener('change', () => loadUsage());
    clearButton.addEventListener('click', async () => {
      if (!isOpen() || clearing || !window.confirm('清空本机所有日期和所有课题的 Token 用量记录？此操作无法撤销。')) return;
      clearing = true;
      ++serial;
      for (const control of [...daysButtons, clearButton, projectFilter]) if (control) control.disabled = true;
      showMessage(notice, '正在清空本地用量记录…');
      try {
        await request(USAGE + '/clear', {body: {}, signal});
        if (isOpen()) await loadUsage('本地用量记录已清空。');
      } catch (error) {
        if (isOpen()) showMessage(notice, '清空未完成：' + error.message, true);
      } finally {
        if (isOpen()) {
          clearing = false;
          for (const control of [...daysButtons, clearButton, projectFilter]) if (control) control.disabled = false;
        }
      }
    });
    return loadUsage();
  }

  window.AgentHub = {
    escapeHtml, formatRuntimeBadge, formatTokenCount, buildHandoffPayload, renderAnalyticsHtml,
    mountTopbar, refreshTopbar, openStudio, openAnalytics,
  };
  bindRegistry();
  window.RAShellRegistry?.registerTopbarItem?.({
    id: 'runtime-pill',
    elementId: 'shell-runtime-pill',
    title: '运行状态',
    slot: 'runtime',
    order: 50,
    mount: mountTopbar,
    refresh: refreshTopbar,
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => void refreshTopbar(), {once: true});
  else void refreshTopbar();
})();
