/**
 * 统一思考与执行调用链折叠树（Antigravity 风格）。
 * 把思考过程、本地检索、联网检索、技能/工作流与工具调用收拢为一棵极简嵌套树。
 */
(() => {
  'use strict';

  const _states = new WeakMap();

  const _escape = (value) => {
    if (window.RAUtil && typeof window.RAUtil.escapeHtml === 'function') {
      return window.RAUtil.escapeHtml(value);
    }
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  const _KIND_ICON = {
    retrieval: '⌕',
    web_search: '🌐',
    skill: '⚡',
    workflow: '⚙',
    tool: '›',
    cli_stage: '◈',
    command: '$',
    file_change: '✎',
    mcp: '🔌',
    plan: '☰',
    subagent: '↳',
  };

  function _formatDuration(ms) {
    const n = Number(ms);
    if (!Number.isFinite(n) || n < 0) return '';
    if (n < 1000) return `${Math.round(n)}ms`;
    if (n < 60000) return `${(n / 1000).toFixed(1)}s`;
    const mins = Math.floor(n / 60000);
    const secs = Math.round((n % 60000) / 1000);
    return secs > 0 ? `${mins}m ${secs}s` : `${mins}m`;
  }

  function _ensureState(host) {
    if (!host) return null;
    let state = _states.get(host);
    if (state) return state;

    const wrap = document.createElement('div');
    wrap.className = 'chat-trace';

    const root = document.createElement('details');
    root.className = 'chat-trace-root';
    root.open = true;

    const summary = document.createElement('summary');
    summary.className = 'chat-trace-summary';
    const summaryText = document.createElement('span');
    summaryText.className = 'chat-trace-summary-text';
    summary.appendChild(summaryText);

    const body = document.createElement('div');
    body.className = 'chat-trace-body';

    root.appendChild(summary);
    root.appendChild(body);
    wrap.appendChild(root);

    const content = host.querySelector ? host.querySelector('.message-content') : null;
    if (content && content.parentNode === host) {
      host.insertBefore(wrap, content);
    } else if (typeof host.insertBefore === 'function' && host.firstChild) {
      host.insertBefore(wrap, host.firstChild);
    } else {
      host.appendChild(wrap);
    }

    state = {
      wrap,
      root,
      summaryText,
      body,
      startedAt: typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now(),
      durationMs: null,
      settled: false,
      userToggledRoot: false,
      userToggledThinking: false,
      thinkingText: '',
      thinkingLive: false,
      thinkingGroup: null,
      thinkingLabel: null,
      thinkingPreview: null,
      thinkingPre: null,
      stepsGroup: null,
      stepsSummary: null,
      stepsList: null,
      steps: new Map(),
      order: [],
    };

    if (typeof root.addEventListener === 'function') {
      root.addEventListener('toggle', () => {
        if (!state._autoSetting) state.userToggledRoot = true;
      });
    }

    _states.set(host, state);
    return state;
  }

  function _ensureThinkingGroup(state) {
    if (state.thinkingGroup) return;
    const grp = document.createElement('details');
    grp.className = 'chat-trace-group';
    grp.dataset.kind = 'thinking';
    grp.open = true;

    const sum = document.createElement('summary');
    sum.className = 'chat-trace-group-summary';
    const lbl = document.createElement('span');
    lbl.className = 'chat-trace-group-label';
    const prev = document.createElement('span');
    prev.className = 'chat-trace-thinking-preview';
    sum.appendChild(lbl);
    sum.appendChild(prev);

    const pre = document.createElement('pre');
    pre.className = 'chat-trace-thinking';

    grp.appendChild(sum);
    grp.appendChild(pre);

    if (typeof grp.addEventListener === 'function') {
      grp.addEventListener('toggle', () => {
        if (!state._autoSetting) state.userToggledThinking = true;
      });
    }

    if (state.stepsGroup && state.stepsGroup.parentNode === state.body) {
      state.body.insertBefore(grp, state.stepsGroup);
    } else {
      state.body.appendChild(grp);
    }

    state.thinkingGroup = grp;
    state.thinkingLabel = lbl;
    state.thinkingPreview = prev;
    state.thinkingPre = pre;
  }

  function _ensureStepsGroup(state) {
    if (state.stepsGroup) return;
    const grp = document.createElement('details');
    grp.className = 'chat-trace-group';
    grp.dataset.kind = 'steps';
    grp.open = true;

    const sum = document.createElement('summary');
    sum.className = 'chat-trace-group-summary';
    const lbl = document.createElement('span');
    lbl.className = 'chat-trace-group-label';
    sum.appendChild(lbl);

    const list = document.createElement('div');
    list.className = 'chat-trace-steps';

    grp.appendChild(sum);
    grp.appendChild(list);
    state.body.appendChild(grp);

    state.stepsGroup = grp;
    state.stepsSummary = lbl;
    state.stepsList = list;
  }

  function _renderStepNode(step) {
    const row = step.row;
    const st = step.status || 'ok';
    row.dataset.kind = step.kind || 'step';
    row.dataset.state = st;

    const icon = _KIND_ICON[step.kind] || '›';
    const metaParts = [];
    if (st === 'running') metaParts.push('进行中');
    else if (st === 'error') metaParts.push('失败');
    else if (st === 'empty') metaParts.push('未命中');
    const dur = _formatDuration(step.duration_ms);
    if (dur) metaParts.push(dur);

    const headText = step.detail ? `${step.label} · ${step.detail}` : step.label;
    step.headIcon.textContent = icon;
    step.headTitle.textContent = headText;
    step.headMeta.textContent = metaParts.join(' · ');

    step.detailBox.textContent = '';
    if (step.detail) {
      const p = document.createElement('p');
      p.textContent = `输入 · ${step.detail}`;
      step.detailBox.appendChild(p);
    }
    if (step.summary) {
      const isPre = String(step.summary).includes('\n');
      const node = document.createElement(isPre ? 'pre' : 'p');
      if (isPre) node.className = 'chat-trace-output';
      node.textContent = step.summary;
      step.detailBox.appendChild(node);
    }
    if (step.hint) {
      const p = document.createElement('p');
      p.className = 'chat-trace-hint';
      p.textContent = `建议 · ${step.hint}`;
      step.detailBox.appendChild(p);
    }
    if (st === 'error' && !step.userToggled) {
      row.open = true;
    }
  }

  function _refreshHeader(state) {
    const steps = state.order.map(id => state.steps.get(id)).filter(Boolean);
    const hasSteps = steps.length > 0;
    const hasThinking = Boolean(state.thinkingText.trim());
    const runningStep = steps.find(s => s.status === 'running');
    const isRunning = !state.settled && (state.thinkingLive || Boolean(runningStep));

    state.wrap.dataset.state = isRunning ? 'running' : 'settled';

    if (hasSteps && state.stepsSummary) {
      const runningLabel = runningStep ? ` · 正在${runningStep.label}` : '';
      state.stepsSummary.textContent = `探索与调用（${steps.length} 步）${runningLabel}`;
    }

    if (isRunning) {
      if (runningStep) {
        state.summaryText.textContent = `正在执行 · ${runningStep.label}…`;
      } else {
        state.summaryText.textContent = '正在思考…';
      }
      return;
    }

    const dur = _formatDuration(state.durationMs);
    const durSuffix = dur ? ` · ${dur}` : '';
    if (hasThinking && hasSteps) {
      state.summaryText.textContent = `已完成思考与 ${steps.length} 项调用${durSuffix}`;
    } else if (hasSteps) {
      state.summaryText.textContent = `已完成 ${steps.length} 项调用${durSuffix}`;
    } else if (hasThinking) {
      state.summaryText.textContent = `已思考${durSuffix}`;
    } else {
      state.summaryText.textContent = '执行记录';
    }
  }

  function upsertStep(host, rawStep) {
    if (!host || !rawStep || typeof rawStep !== 'object') return;
    const id = String(rawStep.id || rawStep.call_id || rawStep.tool || rawStep.label || '').trim();
    if (!id) return;

    const state = _ensureState(host);
    _ensureStepsGroup(state);

    let step = state.steps.get(id);
    if (!step) {
      const row = document.createElement('details');
      row.className = 'chat-trace-step';

      const sum = document.createElement('summary');
      sum.className = 'chat-trace-step-summary';
      const headIcon = document.createElement('span');
      headIcon.className = 'chat-trace-step-icon';
      const headTitle = document.createElement('span');
      headTitle.className = 'chat-trace-step-title';
      const headMeta = document.createElement('span');
      headMeta.className = 'chat-trace-step-meta';
      sum.appendChild(headIcon);
      sum.appendChild(headTitle);
      sum.appendChild(headMeta);

      const detailBox = document.createElement('div');
      detailBox.className = 'chat-trace-detail';

      row.appendChild(sum);
      row.appendChild(detailBox);
      state.stepsList.appendChild(row);

      step = {
        id,
        row,
        headIcon,
        headTitle,
        headMeta,
        detailBox,
        kind: 'step',
        label: id,
        detail: '',
        summary: '',
        hint: '',
        status: 'ok',
        duration_ms: null,
        userToggled: false,
      };
      if (typeof row.addEventListener === 'function') {
        row.addEventListener('toggle', () => {
          step.userToggled = true;
        });
      }
      state.steps.set(id, step);
      state.order.push(id);
    }

    if (rawStep.kind) step.kind = String(rawStep.kind);
    if (rawStep.label) step.label = String(rawStep.label);
    if (rawStep.detail !== undefined && rawStep.detail !== null) step.detail = String(rawStep.detail);
    if (rawStep.summary !== undefined && rawStep.summary !== null) step.summary = String(rawStep.summary);
    if (rawStep.hint !== undefined && rawStep.hint !== null) step.hint = String(rawStep.hint);
    if (rawStep.status) step.status = String(rawStep.status);
    if (rawStep.duration_ms !== undefined && rawStep.duration_ms !== null) {
      step.duration_ms = rawStep.duration_ms;
    }

    _renderStepNode(step);
    _refreshHeader(state);
  }

  function updateThinking(host, text, opts = {}) {
    if (!host) return false;
    const raw = String(text ?? '');
    if (!raw.trim()) return false;

    const state = _ensureState(host);
    _ensureThinkingGroup(state);

    state.thinkingText = raw;
    state.thinkingLive = Boolean(opts.live);

    const trimmed = raw.trim();
    const firstLine = (trimmed.split(/\r?\n/)[0] || '').slice(0, 72);
    state.thinkingLabel.textContent = state.thinkingLive ? '思考中…' : `思考过程 · ${trimmed.length} 字`;
    state.thinkingPreview.textContent = firstLine;
    state.thinkingPre.textContent = raw;

    if (!state.thinkingLive && !state.userToggledThinking) {
      state._autoSetting = true;
      state.thinkingGroup.open = false;
      state._autoSetting = false;
    }

    _refreshHeader(state);
    return true;
  }

  function settle(host, opts = {}) {
    const state = _states.get(host);
    if (!state) return;

    state.settled = true;
    state.thinkingLive = false;
    if (Number.isFinite(opts.durationMs) && opts.durationMs >= 0) {
      state.durationMs = opts.durationMs;
    } else if (state.durationMs === null) {
      const now = typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now();
      state.durationMs = Math.max(0, Math.round(now - state.startedAt));
    }

    for (const id of state.order) {
      const step = state.steps.get(id);
      if (step && step.status === 'running') {
        step.status = opts.interrupted ? 'error' : 'ok';
        if (opts.interrupted && !step.summary) {
          step.summary = '对话已结束，未收到执行结果。';
        }
        _renderStepNode(step);
      }
    }

    if (state.thinkingGroup) {
      const trimmed = state.thinkingText.trim();
      state.thinkingLabel.textContent = `思考过程 · ${trimmed.length} 字`;
      if (!state.userToggledThinking) {
        state._autoSetting = true;
        state.thinkingGroup.open = false;
        state._autoSetting = false;
      }
    }

    if (!state.userToggledRoot) {
      state._autoSetting = true;
      state.root.open = false;
      state._autoSetting = false;
    }

    _refreshHeader(state);
  }

  function restore(host, message) {
    if (!host || !message || typeof message !== 'object') return;
    const thinking = String(message.thinking || '');
    const execSteps = Array.isArray(message.execution_trace) ? message.execution_trace : [];
    const toolSteps = Array.isArray(message.tool_trace) ? message.tool_trace : [];
    const web = message.web_search;
    const hasWeb = web && Array.isArray(web.results) && web.results.length > 0 && !execSteps.some(s => s && s.id === 'web_search');

    if (!thinking.trim() && !execSteps.length && !toolSteps.length && !hasWeb) return;

    if (thinking.trim()) {
      updateThinking(host, thinking, { live: false });
    }
    for (const step of execSteps) {
      if (step && typeof step === 'object') upsertStep(host, step);
    }
    if (hasWeb) {
      upsertStep(host, {
        id: 'web_search',
        kind: 'web_search',
        label: '联网检索',
        detail: String(web.query || ''),
        summary: `命中 ${web.results.length} 条结果` + (web.provider ? ` · ${web.provider}` : ''),
        status: 'ok',
      });
    }
    for (const tool of toolSteps) {
      if (!tool || typeof tool !== 'object') continue;
      upsertStep(host, {
        id: tool.call_id || tool.tool || tool.label,
        kind: 'tool',
        label: tool.label || tool.tool || '科研工具',
        detail: tool.arguments_preview || '',
        summary: tool.summary || '',
        duration_ms: tool.duration_ms,
        status: tool.ok === true ? 'ok' : (tool.ok === false ? 'error' : 'empty'),
      });
    }
    settle(host, { durationMs: message.duration_ms });
  }

  window.ChatTrace = {
    upsertStep,
    updateThinking,
    settle,
    restore,
    _escape,
  };
})();
