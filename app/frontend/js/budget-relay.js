/* Token 预算、模型接力与提供方额度控制台。 */
(function () {
  'use strict';

  const API = '/api/runtime';
  const DIALOG_ID = 'budget-relay-studio';
  const DEFAULT_POLICY = Object.freeze({
    mode: 'standard', max_tokens_total: null, max_quota_ratio: null, deadline_iso: null,
    landing_reserve_ratio: 0.1, max_stagnant_rounds: 2, role: 'orchestrator',
  });
  // 模板只填入已知的 CLI 默认模型。额度需要用户按账单填写。
  const STARTER_CHAIN = [
    {provider: 'minimax_code', model: 'minimax-code (本地默认)'},
    {provider: 'claude_code', model: 'claude-code (本地默认)'},
    {provider: 'codex_cli', model: 'codex-cli (本地默认)'},
  ];
  const CLI_DEFAULT_MODELS = {
    minimax_code: 'minimax-code (本地默认)',
    claude_code: 'claude-code (本地默认)',
    codex_cli: 'codex-cli (本地默认)',
    antigravity_cli: 'antigravity-cli (本地默认)',
    pi_cli: 'pi (本地默认)',
    hermes_cli: 'hermes (本地默认)',
  };
  const PROVIDER_NAMES = {minimax_code: 'MiniMax', claude_code: 'Claude', codex_cli: 'Codex', antigravity_cli: 'Antigravity', pi_cli: 'Pi', hermes_cli: 'Hermes'};
  const STAGES = [
    ['NORMAL', '正常 / 探索'], ['CONSERVE', '节流'], ['LANDING', '收尾'], ['HARD_STOP', '停止'],
  ];
  const FAULTS = {
    quota: {status_code: 402, error_text: 'quota_exhausted'},
    rate: {status_code: 429, error_text: 'rate limit'},
    context: {status_code: null, error_text: '上下文超长'},
    sut: {status_code: 402, error_text: 'quota_exhausted'},
  };
  const REASONS = {
    quota_exhausted: '额度耗尽', rate_limited: '限流', context_overflow: '上下文超长',
    transient: '暂时不可用', no_provider: '没有可用提供方',
  };
  const clean = value => typeof value === 'string' ? value.trim() : '';
  const list = value => Array.isArray(value) ? value : [];
  const lookup = (map, key) => map && Object.hasOwn(map, key) ? map[key] : undefined;
  const providerKey = value => clean(value).toLowerCase();
  const byId = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const tokenCount = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
  const clock = value => value.toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit', hour12: false});

  function readNumber(value, label, {min = 0, max = Infinity, integer = true, optional = false} = {}) {
    if (value == null || (typeof value === 'string' && !value.trim())) {
      if (optional) return null;
      throw new Error('请填写' + label);
    }
    const number = typeof value === 'number' || typeof value === 'string' ? Number(value) : NaN;
    if (!Number.isFinite(number) || (integer && !Number.isSafeInteger(number)) || number < min || number > max) {
      throw new Error(label + '须为' + min + (Number.isFinite(max) ? ' 到 ' + max : ' 或以上的') +
        (integer ? '整数' : '数值'));
    }
    return number;
  }

  function parseDateTime(value, assumeUtc = false) {
    const normalized = clean(value).replace(
      /^(\d{4})(\d{2})(\d{2})[Tt ](\d{2})(\d{2})(\d{2})?/,
      (_, year, month, day, hour, minute, second) =>
        year + '-' + month + '-' + day + 'T' + hour + ':' + minute + (second ? ':' + second : ''),
    );
    const match = /^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2})(:\d{2}(?:\.\d+)?)?([Zz]|[+-]\d{2}:?\d{2})?$/.exec(normalized);
    if (!match) return null;
    const [, day, time, seconds = ':00', zone] = match;
    const local = day + 'T' + time + seconds;
    const wall = new Date(local + 'Z');
    if (!Number.isFinite(+wall) || wall.toISOString().slice(0, 16) !== local.slice(0, 16)) return null;
    const date = new Date(local + (zone || (assumeUtc ? 'Z' : '')));
    if (!Number.isFinite(+date)) return null;
    if (!zone && !assumeUtc && localInput(date).slice(0, 16) !== local.slice(0, 16)) return null;
    return date;
  }

  function localInput(date) {
    const pad = value => String(value).padStart(2, '0');
    return String(date.getFullYear()).padStart(4, '0') + '-' + pad(date.getMonth() + 1) +
      '-' + pad(date.getDate()) + 'T' + pad(date.getHours()) + ':' + pad(date.getMinutes()) +
      (date.getSeconds() ? ':' + pad(date.getSeconds()) : '');
  }

  function isoDateTime(value, label, localOffset = false) {
    const date = parseDateTime(value);
    if (!date) throw new Error('请填写有效的' + label + '（日期和时间）');
    if (!localOffset) return date.toISOString();
    const offset = -date.getTimezoneOffset();
    const minutes = Math.abs(offset);
    const pad = number => String(number).padStart(2, '0');
    const wall = localInput(date);
    return (wall.length === 16 ? wall + ':00' : wall) + (offset < 0 ? '-' : '+') +
      pad(Math.floor(minutes / 60)) + ':' + pad(minutes % 60);
  }

  // 让数值解析一次完成十进制移位，避免先转成浮点数再缩放。
  function shiftDecimal(value, places) {
    const [digits, exponent = '0'] = String(value).toLowerCase().split('e');
    return Number(digits + 'e' + (Number(exponent) + places));
  }

  function setDateInput(input, value) {
    const date = parseDateTime(value, true);
    input.value = date ? localInput(date) : '';
    input.dataset.iso = date ? date.toISOString() : '';
    input.dataset.local = input.value;
  }

  function dateInputValue(input) {
    return input.value === input.dataset.local ? input.dataset.iso : input.value;
  }

  function deadlinePreset(preset, now = new Date()) {
    if (preset === '2h' || preset === '6h') {
      return new Date(+now + Number(preset[0]) * 3600000).toISOString();
    }
    const date = new Date(+now);
    if (preset === 'tonight') date.setHours(23, 0, 0, 0);
    if (preset === 'tomorrow') {
      date.setDate(date.getDate() + 1);
      date.setHours(8, 0, 0, 0);
    }
    return date.toISOString();
  }

  function buildPolicyPayload(formState = {}) {
    const {mode, role} = {...DEFAULT_POLICY, ...formState};
    if (!['standard', 'capped', 'deadline_explore'].includes(mode)) throw new Error('请选择预算模式');
    if (!['orchestrator', 'sut'].includes(role)) throw new Error('请选择科研角色');
    let max_tokens_total = null, max_quota_ratio = null, deadline_iso = null;
    if (mode === 'capped') {
      max_tokens_total = readNumber(formState.max_tokens_total, 'Token 上限', {min: 1, optional: true});
      max_quota_ratio = readNumber(formState.max_quota_ratio, '额度比例', {min: 0.01, max: 1, integer: false, optional: true});
      if (max_tokens_total === null && max_quota_ratio === null) throw new Error('请填写 Token 上限或额度比例');
    }
    const timed = mode === 'deadline_explore';
    if (timed) deadline_iso = isoDateTime(formState.deadline_iso, '探索截止时间');
    return {
      mode, role, max_tokens_total, max_quota_ratio, deadline_iso,
      landing_reserve_ratio: timed ? readNumber(formState.landing_reserve_ratio ?? DEFAULT_POLICY.landing_reserve_ratio,
        '收尾预留比例', {max: 1, integer: false}) : DEFAULT_POLICY.landing_reserve_ratio,
      max_stagnant_rounds: timed ? readNumber(formState.max_stagnant_rounds ?? DEFAULT_POLICY.max_stagnant_rounds,
        '最大停滞轮数', {min: 1}) : DEFAULT_POLICY.max_stagnant_rounds,
    };
  }

  function formatBudgetBadge(status) {
    const policy = status?.active_budget_policy ?? DEFAULT_POLICY;
    if (policy.role === 'sut') return '🔒 SUT 锁定';
    if (policy.mode === 'capped') {
      const tokens = Number.isFinite(policy.max_tokens_total) ? window.AgentHub?.formatTokenCount?.(policy.max_tokens_total)
        ?? new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1}).format(policy.max_tokens_total).replace('K', 'k') : '';
      const ratio = Number.isFinite(policy.max_quota_ratio)
        ? new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 2}).format(policy.max_quota_ratio) : '';
      return ['🎯 限额', [tokens, ratio].filter(Boolean).join(' / ')].join(' ').trim();
    }
    if (policy.mode === 'deadline_explore') {
      const date = parseDateTime(policy.deadline_iso, true);
      return date ? '🚀 探索至 ' + clock(date) : '🚀 截止探索';
    }
    return '⚡ 预算·接力';
  }

  function buildChain(rows) {
    const providers = new Set();
    return rows.map((row, index) => {
      const provider = providerKey(row.provider);
      if (!provider) throw new Error('请填写第 ' + (index + 1) + ' 个候选的提供方');
      if (providers.has(provider)) throw new Error('接力链的提供方须唯一（' + provider + '）');
      providers.add(provider);
      const model = clean(row.model) || lookup(CLI_DEFAULT_MODELS, provider)
        || STARTER_CHAIN.find(candidate => candidate.provider === provider)?.model;
      if (!model) throw new Error('请填写 ' + provider + ' 的模型');
      return {provider, model};
    });
  }

  function buildRelayPayload(chain, quotas) {
    const providers = new Set();
    return {
      provider_chain: buildChain(chain),
      provider_quotas: quotas.map((row, index) => {
        const provider = providerKey(row.provider);
        if (!provider) throw new Error('请填写第 ' + (index + 1) + ' 条额度的提供方');
        if (providers.has(provider)) throw new Error('额度池的提供方须唯一（' + provider + '）');
        providers.add(provider);
        const quota = {
          provider, label: clean(row.label),
          cycle_total_tokens: readNumber(row.cycle_total_tokens, provider + ' 周期总额'),
          used_tokens: readNumber(row.used_tokens, provider + ' 已用 Token'),
          reset_at_iso: row.reset_at_dirty
            ? (clean(row.reset_at_local) ? isoDateTime(row.reset_at_local, provider + ' 重置时间', true) : null)
            : row.reset_at_iso ?? null,
        };
        // 保留额度池中已有的计价字段。
        const pricing = row.original ?? row;
        for (const key of ['cost_per_1m_input', 'cost_per_1m_output']) {
          if (providerKey(pricing.provider) === provider && pricing[key] != null) quota[key] = pricing[key];
        }
        return quota;
      }),
    };
  }

  function quotaDraft(original) {
    const reset = parseDateTime(original.reset_at_iso, true);
    return {...original, original, dirty: false, reset_at_dirty: false, reset_at_local: reset ? localInput(reset) : ''};
  }

  function sameQuota(first, second) {
    if (!first || !second) return !first && !second;
    return ['provider', 'label', 'cycle_total_tokens', 'used_tokens', 'reset_at_iso',
      'cost_per_1m_input', 'cost_per_1m_output'].every(key => (first[key] ?? null) === (second[key] ?? null));
  }

  function sameChain(first, second) {
    return first.length === second.length && first.every((row, index) =>
      row.provider === second[index].provider && row.model === second[index].model);
  }

  function providerHealth(status, provider, now = Date.now()) {
    const health = lookup(status?.health, provider);
    const circuit = lookup(status?.circuit_states, provider);
    const end = parseDateTime(circuit?.tripped_until_iso, true);
    if (health?.circuit_open === true || (end && +end > now)) {
      return {text: '熔断冷却中', tone: 'warning', detail: end ? '冷却至 ' + end.toLocaleString('zh-CN') : ''};
    }
    const quota = list(status?.provider_quotas).find(row => row.provider === provider);
    const remaining = quota?.remaining_tokens;
    const reset = parseDateTime(quota?.reset_at_iso, true);
    if (quota?.reset_due || (reset && +reset <= now)) {
      return {text: '未知', tone: '', detail: '已到重置时间，待更新额度'};
    }
    const detail = Number.isFinite(remaining) ? '剩余 ' + tokenCount(remaining) + ' Token' : '';
    if (health?.quota_state === 'exhausted' || (!health && remaining === 0)) {
      return {text: '额度耗尽', tone: 'error', detail};
    }
    if (health?.quota_state === 'available' || (!health && remaining > 0)) {
      return {text: '可用', tone: 'success', detail};
    }
    return {text: '未知', tone: '', detail: ''};
  }

  function normalizeEvaluation(data) {
    const stage = data.stage === 'EXPLORE' ? 'NORMAL' : data.stage;
    if (!STAGES.some(([key]) => key === stage)) throw new Error('服务未返回有效的预算阶段');
    return {
      stage, exploring: data.stage === 'EXPLORE', thinking: data.thinking ?? data.controls?.thinking,
      maxTokens: data.max_tokens ?? data.controls?.max_tokens,
      effectiveBudget: Object.hasOwn(data, 'effective_budget') ? data.effective_budget : data.effective_cap,
      reason: clean(data.reason),
    };
  }

  function buildSimulationPayload(fault, role, rows, handoff_context) {
    const provider_chain = buildChain(rows);
    if (!provider_chain.length) throw new Error('请先添加接力候选');
    return {
      role: fault === 'sut' ? 'sut' : role, provider_chain, fail_provider: provider_chain[0].provider,
      ...lookup(FAULTS, fault), handoff_context,
    };
  }

  // 接力包只使用标题、粗体节名与项目符号。所有内容先转义。
  function renderPacket(markdown) {
    return escapeHtml(markdown).split('\n').map(line => {
      if (line.startsWith('# ')) return '<h4>' + line.slice(2) + '</h4>';
      if (line.startsWith('**') && line.endsWith('**')) return '<strong>' + line.slice(2, -2) + '</strong>';
      return line;
    }).join('\n');
  }

  function renderEvents(events) {
    if (!events.length) return '<p class="br-muted">暂无接力记录。</p>';
    return '<ol class="br-trail">' + events.map(event => {
      const reason = clean(event.reason) || clean(event.error_kind);
      const date = Number.isFinite(event.ts) ? new Date(event.ts * 1000) : null;
      return '<li>' + escapeHtml(event.from_provider) + ' → ' + escapeHtml(event.to_provider) +
        ' <span class="br-muted">' + escapeHtml(lookup(REASONS, reason) || reason) +
        (date && Number.isFinite(+date) ? ' · ' + escapeHtml(date.toLocaleString('zh-CN')) : '') + '</span></li>';
    }).join('') + '</ol>';
  }

  function renderSimulation(result) {
    const paused = result.paused_for_sut === true || result.paused_for_sut_integrity === true;
    const attempts = list(result.attempts);
    const headline = paused ? 'SUT 已暂停，模型保持锁定' : result.ok ? '演练完成' : '演练结束，未找到接手模型';
    const active = [clean(result.active_provider), clean(result.active_model)].filter(Boolean).join(' / ');
    return `<p><strong>${headline}</strong>${active ? ' · ' + escapeHtml(active) : ''}</p>
      <h4>尝试轨迹</h4>
      ${attempts.length ? '<ol class="br-trail">' + attempts.map(attempt =>
        '<li>' + escapeHtml(attempt.provider) + ' / ' + escapeHtml(attempt.model) +
        (attempt.handoff_packet?.markdown ? '<div class="br-packet"><span class="br-muted">接力包 · Markdown</span>' +
          '<div class="br-markdown">' + renderPacket(attempt.handoff_packet.markdown) + '</div></div>' : '') + '</li>'
      ).join('') + '</ol>' : '<p class="br-muted">没有模型尝试。</p>'}
      ${list(result.handoff_events).length ? '<h4>模型交接</h4>' + renderEvents(result.handoff_events) : ''}`;
  }

  async function request(path, {method = 'GET', body, signal} = {}) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    signal?.addEventListener('abort', abort, {once: true});
    const timeout = setTimeout(abort, 10000);
    try {
      const init = {method, signal: controller.signal};
      if (body !== undefined) {
        init.headers = {'Content-Type': 'application/json'};
        init.body = JSON.stringify(body);
      }
      const response = await fetch(API + path, init);
      const data = await response.json().catch(() => null);
      if (response.ok && data && typeof data === 'object') return data;
      const detail = Array.isArray(data?.detail) ? data.detail.map(item =>
        [list(item?.loc).slice(1).join('.'), clean(item?.msg)].filter(Boolean).join(' · ')
      ).filter(Boolean).join('；') : clean(data?.detail);
      const error = new Error(response.ok ? '服务未返回有效回执' :
        'HTTP ' + response.status + ' · ' + (detail || (response.status === 422 ? '请检查输入' :
          response.status === 503 ? '服务暂时不可用，请重试' : '请求未完成')));
      error.status = response.status;
      throw error;
    } catch (error) {
      if (signal?.aborted) throw error;
      if (controller.signal.aborted) throw new Error('请求超时，请重试');
      if (error?.name === 'TypeError') throw new Error('无法连接本地服务，请重试');
      throw error;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener('abort', abort);
    }
  }

  let latestStatus, statusRead, pendingWrite, studio;

  function paintTopbar() {
    const pill = byId('shell-budget-pill');
    const summary = formatBudgetBadge(latestStatus);
    const count = list(latestStatus?.provider_chain).length;
    if (!pill) {
      const badge = byId('nav-quota-badge');
      if (!badge) return;
      const providers = new Set([
        ...Object.keys(latestStatus?.health || {}),
        ...Object.keys(latestStatus?.circuit_states || {}),
        ...list(latestStatus?.provider_quotas).map(quota => quota.provider),
      ]);
      const health = Array.from(providers, provider => providerHealth(latestStatus, provider));
      const cooling = health.some(state => state.tone === 'warning');
      const exhausted = health.some(state => state.tone === 'error');
      const relaying = count > 1 && latestStatus?.active_budget_policy?.role !== 'sut';
      const label = cooling ? '熔断' : exhausted ? '额度耗尽' : relaying ? '接力' : '';
      badge.textContent = label;
      badge.hidden = !label;
      badge.dataset.alert = String(cooling || exhausted);
      badge.title = label;
      return;
    }
    pill.textContent = summary;
    pill.title = summary + (latestStatus ? ' · ' + count + ' 个接力候选' : '') + ' · 打开控制台';
    pill.setAttribute('aria-label', pill.title);
  }

  async function refreshStatus({signal} = {}) {
    if (pendingWrite) await pendingWrite.catch(() => {});
    if (signal?.aborted) return null;
    statusRead?.abort();
    const controller = new AbortController();
    statusRead = controller;
    const abort = () => controller.abort();
    signal?.addEventListener('abort', abort, {once: true});
    try {
      const status = await request('/budget/status', {signal: controller.signal});
      let policy = status.active_budget_policy, budgetPolicyUnavailable = false;
      if (!policy && !controller.signal.aborted) {
        try {
          const saved = await request('/budget/policy', {signal: controller.signal});
          policy = saved.active_budget_policy ?? saved;
        } catch (error) {
          if (![404, 405].includes(error.status)) throw error;
          budgetPolicyUnavailable = true;
        }
      }
      if (controller.signal.aborted) return null;
      latestStatus = {...status, active_budget_policy: {...DEFAULT_POLICY, ...policy}, budgetPolicyUnavailable};
      paintTopbar();
      return latestStatus;
    } catch (error) {
      if (!controller.signal.aborted) throw error;
      return null;
    } finally {
      if (statusRead === controller) statusRead = null;
      signal?.removeEventListener('abort', abort);
    }
  }

  function persist(path, body) {
    statusRead?.abort();
    // 关闭窗口时继续等待 PUT 回执。重新打开时先等写入完成，再读取快照。
    pendingWrite = request(path, {method: 'PUT', body}).then(saved => {
      latestStatus = path === '/budget/policy'
        ? {...latestStatus, active_budget_policy: {...body, ...(saved.active_budget_policy ?? saved)}}
        : {...latestStatus, ...saved};
      paintTopbar();
      return saved;
    }).finally(() => { pendingWrite = null; });
    return pendingWrite;
  }

  function mountTopbar() {
    const tabbar = byId('tabbar');
    if (!tabbar) {
      const badge = byId('nav-quota-badge');
      if (badge) paintTopbar();
      return badge;
    }
    const runtime = byId('shell-runtime-pill') || window.AgentHub?.mountTopbar?.();
    if (!runtime?.parentNode) return null;
    const existing = byId('shell-budget-pill');
    if (existing) return existing;
    const pill = document.createElement('button');
    pill.type = 'button';
    pill.id = 'shell-budget-pill';
    pill.className = 'br-button br-topbar-pill';
    pill.setAttribute('aria-haspopup', 'dialog');
    pill.setAttribute('aria-controls', DIALOG_ID);
    pill.addEventListener('click', () => openStudio(pill));
    tabbar.insertBefore(pill, runtime.parentNode === tabbar ? runtime.nextSibling : tabbar.querySelector('.tabbar-spacer'));
    paintTopbar();
    return pill;
  }

  const editor = `
    <header class="br-header">
      <h2 id="br-title">⚡ Token 预算与模型接力控制台</h2>
      <div class="br-actions">
        <button class="br-button" type="button" data-br-action="refresh">刷新状态</button>
        <button class="br-button" type="button" data-br-action="close" autofocus>关闭</button>
      </div>
    </header>
    <div class="br-body">
      <aside class="br-quota-callout" aria-label="4 池配额调度总控入口">
        <div>
          <strong>⚡ 4 池配额调度与清仓总控</strong>
          <p class="br-muted">集中查看 MiniMax 5h / Codex 7d / Antigravity 配额余量、清仓调度与探索提案。</p>
        </div>
        <div class="br-actions">
          <button class="br-button br-primary" type="button" data-br-action="open-quota-center">⚡ 进入 4 池配额调度总控</button>
          <button class="br-button" type="button" data-br-action="open-token-efficiency">📊 Token 效率分析</button>
        </div>
      </aside>
      <p class="br-notice" data-br-status role="status"></p>
      <div class="br-grid" data-br-content hidden>
        <section class="br-panel" aria-labelledby="br-policy-title">
          <h3 id="br-policy-title">Token 预算</h3>
          <p class="br-notice" data-br-policy-notice role="status"></p>
          <form id="br-policy" novalidate>
            <fieldset class="br-fields">
              <label>预算模式
                <select name="mode">
                  <option value="standard">标准 · 不限额</option>
                  <option value="capped">限额 · 按量或比例</option>
                  <option value="deadline_explore">限时探索 · 截止配速</option>
                </select>
              </label>
              <label>科研角色
                <select name="role">
                  <option value="orchestrator">编排模型 · 自动接力</option>
                  <option value="sut">SUT · 锁定被测模型</option>
                </select>
              </label>
              <div class="br-mode-fields br-wide" data-br-mode="capped" hidden>
                <div class="br-fields">
                  <label>Token 上限 <input name="max_tokens_total" type="number" min="1" step="1" placeholder="可留空"></label>
                  <label>剩余额度比例（%） <input name="quota_percent" type="number" min="1" max="100" step="any" placeholder="可留空"></label>
                </div>
                <p class="br-muted">同时填写时取较低的上限。</p>
                <div class="br-actions" aria-label="限额预设">
                  <button class="br-button" type="button" data-br-cap="50000">5 万 Token</button>
                  <button class="br-button" type="button" data-br-cap="200000">20 万 Token</button>
                  <button class="br-button" type="button" data-br-percent="25">仅用 25% 额度</button>
                  <button class="br-button" type="button" data-br-percent="50">仅用 50% 额度</button>
                </div>
              </div>
              <div class="br-mode-fields br-wide" data-br-mode="deadline_explore" hidden>
                <label>探索截止时间（本地时间） <input name="deadline_iso" type="datetime-local" step="1"></label>
                <div class="br-actions" aria-label="截止时间预设">
                  <button class="br-button" type="button" data-br-deadline="2h">+2 小时</button>
                  <button class="br-button" type="button" data-br-deadline="6h">+6 小时</button>
                  <button class="br-button" type="button" data-br-deadline="tonight">今晚 23:00</button>
                  <button class="br-button" type="button" data-br-deadline="tomorrow">明早 08:00</button>
                </div>
                <div class="br-fields">
                  <label>收尾预留比例（%） <input name="reserve_percent" type="number" min="0" max="100" step="any"></label>
                  <label>最大停滞轮数 <input name="max_stagnant_rounds" type="number" min="1" step="1"></label>
                </div>
              </div>
              <div class="br-actions br-wide">
                <button class="br-button br-primary" type="submit">保存预算</button>
                <p class="br-notice" role="status" data-br-save="policy"></p>
              </div>
            </fieldset>
          </form>
        </section>
        <section class="br-panel" aria-labelledby="br-preview-title">
          <h3 id="br-preview-title">预算评估</h3>
          <form id="br-preview" class="br-fields" novalidate>
            <label>评估提供方 <input name="provider_kind" list="br-provider-options" placeholder="默认使用首个候选"></label>
            <datalist id="br-provider-options"></datalist>
            <label>会话起始剩余额度 <input name="provider_remaining_tokens" type="number" min="0" step="1" placeholder="留空使用已保存额度"></label>
            <label>会话已用 Token <input name="spent_tokens" type="number" min="0" step="1" value="0"></label>
            <label data-br-preview-deadline hidden>已探索秒数 <input name="elapsed_s" type="number" min="0" step="any" value="0"></label>
            <label data-br-preview-deadline hidden>连续停滞轮数 <input name="stagnant_rounds" type="number" min="0" step="1" value="0"></label>
            <div class="br-actions"><button class="br-button" type="submit">立即评估</button></div>
          </form>
          <ol class="br-stages" aria-label="预算阶段">
            ${STAGES.map(([key, text]) => `<li data-br-stage="${key}"><span>${key}</span><small>${text}</small></li>`).join('')}
          </ol>
          <div class="br-evaluation" data-br-evaluation role="status"></div>
        </section>
        <section class="br-panel br-wide" aria-labelledby="br-relay-title">
          <h3 id="br-relay-title">模型接力链与额度池</h3>
          <form id="br-relay" novalidate>
            <fieldset>
              <div class="br-grid">
                <section class="br-subpanel">
                  <div class="br-row-heading">
                    <h4>接力候选</h4>
                    <button class="br-button" type="button" data-br-action="add-chain">＋ 添加候补</button>
                  </div>
                  <div data-br-rows="chain"></div>
                </section>
                <section class="br-subpanel">
                  <div class="br-row-heading">
                    <h4>提供方额度池</h4>
                    <button class="br-button" type="button" data-br-action="add-quota">＋ 添加额度</button>
                  </div>
                  <div data-br-rows="quota"></div>
                </section>
              </div>
              <div class="br-actions br-save-relay">
                <button class="br-button br-primary" type="submit">保存接力与额度</button>
                <p class="br-notice" role="status" data-br-save="relay"></p>
              </div>
              <p class="br-notice" role="status" data-br-relay-conflict></p>
            </fieldset>
          </form>
        </section>
        <section class="br-panel" aria-labelledby="br-simulate-title">
          <h3 id="br-simulate-title">故障接力演练</h3>
          <p class="br-muted">模拟首个候选失败，使用表单中的接力顺序和科研角色，不消耗 Token。</p>
          <form id="br-simulate" class="br-fields" novalidate>
            <label class="br-wide">模拟故障
              <select name="fault">
                <option value="quota">402 额度耗尽</option>
                <option value="rate">429 限流</option>
                <option value="context">上下文超长</option>
                <option value="sut">SUT 禁切验证</option>
              </select>
            </label>
            <label>接力目标 <input name="goal" placeholder="可选"></label>
            <label>下一步操作 <input name="exact_next_action" placeholder="可选"></label>
            <div class="br-actions br-wide">
              <button class="br-button" type="submit">⚡ 故障接力演练</button>
              <p class="br-notice" data-br-simulate-note role="status"></p>
            </div>
          </form>
          <div class="br-result" data-br-result hidden></div>
        </section>
        <section class="br-panel" aria-labelledby="br-audit-title">
          <h3 id="br-audit-title">最近接力记录</h3>
          <div data-br-audit></div>
        </section>
      </div>
    </div>`;

  function rowInput(name, label, value, type = 'text') {
    const attributes = type === 'number' ? ' min="0" step="1" placeholder="按账单填写"' :
      type === 'datetime-local' ? ' step="1"' : '';
    return `<label>${label}<input name="${name}" type="${type}" value="${escapeHtml(value)}"${attributes}></label>`;
  }

  function renderRows(kind, rows) {
    if (!rows.length) {
      return kind === 'chain' ? `<div class="br-empty">
        <p>接力链为空。按顺序添加提供方和模型。</p>
        <button class="br-button" type="button" data-br-action="starter-chain">填入推荐接力链：MiniMax → Claude → Codex</button>
      </div>` : `<div class="br-empty">
        <p>额度池为空。填写周期总额与已用量后即可查看剩余额度。</p>
        <button class="br-button" type="button" data-br-action="starter-quota">按候选提供方建立额度条目</button>
      </div>`;
    }
    return `<ol class="br-rows">${rows.map((row, index) => `
      <li class="br-item" data-br-row="${index}">
        <div class="br-row-heading">
          <div class="br-actions">
            ${kind === 'chain' ? `<span class="br-order" aria-label="接力顺序 ${index + 1}">${index + 1}</span>` : ''}
            <span class="br-health" data-br-health>未知</span>
            <span class="br-muted br-health-detail" data-br-health-detail></span>
          </div>
          <div class="br-actions">
            ${kind === 'chain' ? `
              <button class="br-button" type="button" data-br-row-action="up" aria-label="上移第 ${index + 1} 个候选"${index === 0 ? ' disabled' : ''}>↑ 上移</button>
              <button class="br-button" type="button" data-br-row-action="down" aria-label="下移第 ${index + 1} 个候选"${index === rows.length - 1 ? ' disabled' : ''}>↓ 下移</button>
            ` : ''}
            <button class="br-button" type="button" data-br-row-action="remove" aria-label="移除第 ${index + 1} 条${kind === 'chain' ? '候选' : '额度'}">× 移除</button>
          </div>
        </div>
        <div class="br-fields">
          ${rowInput('provider', '提供方', row.provider)}
          ${kind === 'chain' ? rowInput('model', '模型', row.model) : `
            ${rowInput('label', '显示名称', row.label)}
            ${rowInput('cycle_total_tokens', '周期总额（Token）', row.cycle_total_tokens, 'number')}
            ${rowInput('used_tokens', '已用 Token', row.used_tokens, 'number')}
            ${rowInput('reset_at_local', '重置时间（本地时间）', row.reset_at_local, 'datetime-local')}
          `}
        </div>
      </li>`).join('')}</ol>`;
  }

  function openStudio(trigger = document.activeElement) {
    if (studio) return studio.ready;
    const previousFocus = trigger === document.body ? null : trigger;
    const node = document.createElement('dialog');
    node.id = DIALOG_ID;
    node.className = 'br-dialog';
    node.setAttribute('role', 'dialog');
    node.setAttribute('aria-modal', 'true');
    node.setAttribute('aria-labelledby', 'br-title');
    node.innerHTML = editor;
    const find = selector => node.querySelector(selector);
    const all = selector => [...node.querySelectorAll(selector)];
    const policyForm = find('#br-policy');
    const previewForm = find('#br-preview');
    const relayForm = find('#br-relay');
    const simulateForm = find('#br-simulate');
    const evaluateButton = previewForm.querySelector('button[type="submit"]');
    const saveButtons = [policyForm, relayForm].map(form => form.querySelector('button[type="submit"]'));
    const evalOutput = find('[data-br-evaluation]');
    const simOutput = find('[data-br-result]');
    const simNote = find('[data-br-simulate-note]');
    const refreshButton = find('[data-br-action="refresh"]');
    const content = find('[data-br-content]');
    const statusNote = find('[data-br-status]');
    const field = (form, name) => form.querySelector('[name="' + name + '"]');
    const value = (form, name) => field(form, name).value;
    const rowBox = kind => find('[data-br-rows="' + kind + '"]');
    const session = new AbortController();
    const view = studio = {};
    let status, statusVersion = 0, loading = false, saving = false, evaluateRead, simulateRead, previewTimer;
    let evaluationMarkup = '';
    let quotaMetadata = [], chainBaseline = [], chainDirty = false;
    const removedQuotas = new Map();
    const open = () => studio === view && !session.signal.aborted;
    const message = (element, text, error = false) => {
      element.textContent = text;
      element.dataset.error = String(error);
    };

    function close() {
      if (!open()) return;
      studio = null;
      session.abort();
      evaluateRead?.abort();
      simulateRead?.abort();
      clearTimeout(previewTimer);
      clearInterval(poll);
      if (node.open) node.close();
      node.remove();
      (previousFocus?.isConnected ? previousFocus : byId('shell-budget-pill'))?.focus();
    }

    function updateMode() {
      const mode = value(policyForm, 'mode');
      all('[data-br-mode]').forEach(section => { section.hidden = section.dataset.brMode !== mode; });
      all('[data-br-preview-deadline]').forEach(label => { label.hidden = mode !== 'deadline_explore'; });
    }

    function fillPolicy(policy) {
      for (const name of ['mode', 'role', 'max_tokens_total', 'max_stagnant_rounds']) {
        field(policyForm, name).value = policy[name] ?? '';
      }
      field(policyForm, 'quota_percent').value = policy.max_quota_ratio == null ? '' : String(shiftDecimal(policy.max_quota_ratio, 2));
      field(policyForm, 'reserve_percent').value = String(shiftDecimal(policy.landing_reserve_ratio, 2));
      setDateInput(field(policyForm, 'deadline_iso'), policy.deadline_iso);
      updateMode();
    }

    function currentPolicy() {
      const quota = field(policyForm, 'quota_percent');
      const cap = field(policyForm, 'max_tokens_total');
      const mode = value(policyForm, 'mode');
      const timed = mode === 'deadline_explore';
      if (mode === 'capped' && (quota.validity?.badInput || cap.validity?.badInput)) {
        throw new Error('请检查 Token 上限和额度比例');
      }
      if (timed && field(policyForm, 'deadline_iso').validity?.badInput) {
        throw new Error('请填写完整的探索截止时间');
      }
      return buildPolicyPayload({
        mode, role: value(policyForm, 'role'), max_tokens_total: cap.value,
        max_quota_ratio: quota.value === '' ? null : shiftDecimal(quota.value, -2),
        deadline_iso: dateInputValue(field(policyForm, 'deadline_iso')),
        landing_reserve_ratio: timed ? shiftDecimal(value(policyForm, 'reserve_percent'), -2) : undefined,
        max_stagnant_rounds: value(policyForm, 'max_stagnant_rounds'),
      });
    }

    function refreshRowStatus() {
      const providers = new Set();
      for (const row of all('[data-br-row]')) {
        const provider = providerKey(value(row, 'provider'));
        if (provider) providers.add(provider);
        const {text, tone, detail} = providerHealth(status, provider);
        const badge = row.querySelector('[data-br-health]');
        badge.textContent = text;
        badge.dataset.tone = tone;
        row.querySelector('[data-br-health-detail]').textContent = detail;
      }
      const options = [...providers].map(provider => `<option value="${escapeHtml(provider)}"></option>`).join('');
      const datalist = find('#br-provider-options');
      if (datalist.innerHTML !== options) datalist.innerHTML = options;
    }

    function paintRows(kind, rows) {
      rowBox(kind).innerHTML = renderRows(kind, rows);
      if (kind === 'quota') quotaMetadata = rows;
      refreshRowStatus();
    }

    function currentRows(kind, validate = false) {
      return [...rowBox(kind).querySelectorAll('[data-br-row]')].map((row, index) => {
        const provider = value(row, 'provider');
        if (kind === 'chain') return {provider, model: value(row, 'model')};
        const existing = quotaMetadata[index];
        if (validate && existing.resetInvalid) throw new Error('请填写完整的额度重置时间');
        return {
          ...existing, provider, label: value(row, 'label'),
          cycle_total_tokens: value(row, 'cycle_total_tokens'), used_tokens: value(row, 'used_tokens'),
          reset_at_local: value(row, 'reset_at_local'),
        };
      });
    }

    function replaceRelay(chain, quotas) {
      chainBaseline = chain;
      chainDirty = false;
      removedQuotas.clear();
      paintRows('chain', chain);
      paintRows('quota', quotas.map(quotaDraft));
      message(find('[data-br-relay-conflict]'), '');
    }

    function syncRelay(chain, quotas) {
      const conflicts = [];
      if (!sameChain(chainBaseline, chain)) {
        if (chainDirty) conflicts.push('接力顺序');
        else {
          chainBaseline = chain;
          paintRows('chain', chain);
          invalidateSimulation();
        }
      }
      const serverQuotas = new Map(quotas.map(row => [providerKey(row.provider), row]));
      const incoming = new Map(serverQuotas);
      const merged = [];
      let changed = false;
      for (const [key, original] of removedQuotas) {
        if (incoming.has(key) && !sameQuota(original, incoming.get(key))) conflicts.push(key);
        incoming.delete(key);
      }
      for (const draft of currentRows('quota')) {
        const key = providerKey(draft.original?.provider);
        const localKey = providerKey(draft.provider);
        const remote = serverQuotas.get(key);
        if (draft.dirty) {
          if (!sameQuota(draft.original, remote) || (localKey !== key && serverQuotas.has(localKey))) {
            conflicts.push(localKey || key);
          }
          merged.push(draft);
        } else if (sameQuota(draft.original, remote)) {
          merged.push(draft);
        } else {
          changed = true;
          if (remote) merged.push(quotaDraft(remote));
        }
        incoming.delete(key);
      }
      const localProviders = new Set(merged.map(row => providerKey(row.provider)));
      const added = [...incoming].filter(([key]) => !localProviders.has(key)).map(([, row]) => quotaDraft(row));
      if (changed || added.length) paintRows('quota', [...merged, ...added]);
      message(find('[data-br-relay-conflict]'), conflicts.length
        ? '服务端配置已变更（' + [...new Set(conflicts)].join('、') + '）。已保留本地草稿，请核对后再保存。' : '',
        conflicts.length > 0);
    }

    function refreshStage(result) {
      for (const stage of all('[data-br-stage]')) {
        if (stage.dataset.brStage === result?.stage) stage.setAttribute('aria-current', 'step');
        else stage.removeAttribute('aria-current');
      }
    }

    function evaluateSoon() {
      evaluateRead?.abort();
      evaluateButton.disabled = false;
      clearTimeout(previewTimer);
      refreshStage();
      evaluationMarkup = '';
      message(evalOutput, '等待评估…');
      previewTimer = setTimeout(evaluate, 260);
    }

    async function evaluate(quiet = false) {
      clearTimeout(previewTimer);
      previewTimer = null;
      evaluateRead?.abort();
      if (!quiet) {
        refreshStage();
        evaluationMarkup = '';
      }
      if (!open() || !status) return;
      const controller = evaluateRead = new AbortController();
      const provider = providerKey(value(previewForm, 'provider_kind')) ||
        providerKey(currentRows('chain')[0]?.provider) || providerKey(currentRows('quota')[0]?.provider);
      try {
        const policy = currentPolicy();
        if (!provider) {
          refreshStage();
          message(evalOutput, '填写评估提供方或添加首个接力候选。');
          return;
        }
        const previewNumber = (name, label, options) => {
          const input = field(previewForm, name);
          if (input.validity?.badInput) throw new Error('请检查' + label);
          return readNumber(input.value, label, {optional: true, ...options});
        };
        const timed = policy.mode === 'deadline_explore';
        const body = {
          policy, provider_kind: provider,
          spent_tokens: previewNumber('spent_tokens', '会话已用 Token') ?? 0,
          provider_remaining_tokens: previewNumber('provider_remaining_tokens', '会话起始剩余额度'),
          elapsed_s: timed ? previewNumber('elapsed_s', '已探索秒数', {integer: false}) ?? 0 : 0,
          stagnant_rounds: timed ? previewNumber('stagnant_rounds', '连续停滞轮数') ?? 0 : 0,
        };
        evaluateButton.disabled = true;
        if (!quiet) message(evalOutput, '正在评估 ' + provider + '…');
        const result = normalizeEvaluation(await request('/budget/evaluate', {method: 'POST', body, signal: controller.signal}));
        if (!open() || controller.signal.aborted) return;
        refreshStage(result);
        const thinking = result.thinking === true ? '开启' : result.thinking === false ? '强制关闭' : '未知';
        const budget = result.effectiveBudget === null ? '无有效上限' : tokenCount(result.effectiveBudget);
        const markup = `<dl class="br-metrics">
          <div><dt>当前阶段</dt><dd>${escapeHtml(result.exploring ? 'NORMAL · 探索中' : result.stage)}</dd></div>
          <div><dt>思考</dt><dd>${thinking}</dd></div>
          <div><dt>max_tokens</dt><dd>${escapeHtml(tokenCount(result.maxTokens))}</dd></div>
          <div><dt>有效预算</dt><dd>${escapeHtml(budget)}</dd></div>
        </dl>${result.reason ? '<p class="br-muted">' + escapeHtml(result.reason) + '</p>' : ''}`;
        if (markup !== evaluationMarkup) {
          evalOutput.dataset.error = 'false';
          evalOutput.innerHTML = evaluationMarkup = markup;
        }
      } catch (error) {
        if (open() && !controller.signal.aborted) {
          refreshStage();
          evaluationMarkup = '';
          message(evalOutput, error.message, true);
        }
      } finally {
        if (open() && !controller.signal.aborted) evaluateButton.disabled = false;
      }
    }

    function invalidateSimulation() {
      simulateRead?.abort();
      simOutput.hidden = true;
      simOutput.textContent = '';
      simulateForm.querySelector('button[type="submit"]').disabled = false;
      message(simNote, '');
    }

    async function simulate(event) {
      event.preventDefault();
      const button = simulateForm.querySelector('button[type="submit"]');
      if (button.disabled || !status) return;
      const controller = simulateRead = new AbortController();
      simOutput.hidden = true;
      simOutput.textContent = '';
      button.disabled = true;
      try {
        const body = buildSimulationPayload(value(simulateForm, 'fault'), value(policyForm, 'role'), currentRows('chain'), {
          goal: clean(value(simulateForm, 'goal')),
          exact_next_action: clean(value(simulateForm, 'exact_next_action')),
        });
        message(simNote, '正在演练…');
        const result = await request('/relay/simulate', {method: 'POST', body, signal: controller.signal});
        if (!open() || controller.signal.aborted) return;
        simOutput.innerHTML = renderSimulation(result);
        simOutput.hidden = false;
        const paused = result.paused_for_sut === true || result.paused_for_sut_integrity === true;
        message(simNote, paused ? 'SUT 已暂停。' : '演练结果已更新。');
      } catch (error) {
        if (open() && !controller.signal.aborted) message(simNote, '演练未完成 · ' + error.message, true);
      } finally {
        if (open() && !controller.signal.aborted) button.disabled = false;
      }
    }

    async function loadStatus(manual = false) {
      if ((loading && !manual) || !open()) return;
      const serial = ++statusVersion;
      const current = () => open() && serial === statusVersion;
      loading = true;
      refreshButton.disabled = true;
      if (!status || manual) message(statusNote, '正在读取预算和提供方状态…');
      try {
        const snapshot = await refreshStatus({signal: session.signal});
        if (!current() || !snapshot) return;
        const initial = !status;
        status = snapshot;
        if (initial) {
          fillPolicy(status.active_budget_policy);
          replaceRelay(list(status.provider_chain), list(status.provider_quotas));
          content.hidden = false;
        } else {
          if (manual) syncRelay(list(status.provider_chain), list(status.provider_quotas));
          refreshRowStatus();
        }
        find('[data-br-audit]').innerHTML = Array.isArray(status.relay_audit)
          ? renderEvents(status.relay_audit.slice(-10).reverse())
          : '<p class="br-muted">当前后端未提供接力审计记录</p>';
        message(find('[data-br-policy-notice]'), status.budgetPolicyUnavailable
          ? '当前后端未提供预算策略读取接口，已使用默认预算。' : '');
        message(statusNote, '提供方状态更新于 ' + clock(new Date()));
        if (initial) evaluateSoon();
        else if (manual || value(policyForm, 'mode') === 'deadline_explore' ||
            value(previewForm, 'provider_remaining_tokens') === '') {
          // 守住用户输入触发的下一次评估，轮询只更新空闲的预览。
          if (!evaluateButton.disabled && previewTimer == null) void evaluate(true);
        }
      } catch (error) {
        if (current()) message(statusNote, (status ? '状态刷新失败，当前为上次读取的状态 · ' :
          '无法读取预算与接力状态 · ') + error.message, true);
      } finally {
        if (current()) {
          loading = false;
          refreshButton.disabled = false;
        }
      }
    }

    async function save(event, kind) {
      event.preventDefault();
      if (saving || pendingWrite || !status) return;
      const notice = find('[data-br-save="' + kind + '"]');
      const fields = (kind === 'policy' ? policyForm : relayForm).querySelector('fieldset');
      try {
        const body = kind === 'policy' ? currentPolicy() :
          buildRelayPayload(currentRows('chain'), currentRows('quota', true));
        saving = true;
        fields.disabled = true;
        saveButtons.forEach(button => { button.disabled = true; });
        message(notice, '正在保存…');
        const saved = await persist(kind === 'policy' ? '/budget/policy' : '/relay-policy', body);
        if (!open()) return;
        if (kind === 'relay') {
          status = latestStatus;
          replaceRelay(saved.provider_chain ?? body.provider_chain, saved.provider_quotas ?? body.provider_quotas);
          void evaluate();
        }
        message(notice, '已保存。');
        await loadStatus(true);
      } catch (error) {
        if (!open()) return;
        const detail = kind === 'policy' && [404, 405].includes(error.status)
          ? '当前后端尚未提供预算保存接口' : error.message;
        message(notice, '保存失败 · ' + detail, true);
      } finally {
        if (open()) {
          saving = false;
          fields.disabled = false;
          saveButtons.forEach(button => { button.disabled = false; });
        }
      }
    }

    function changeRows(kind, action, index) {
      let rows = currentRows(kind);
      let target = index;
      if (action === 'add') {
        target = rows.push(kind === 'quota' ? {dirty: true, reset_at_dirty: false} : {}) - 1;
      } else if (action === 'starter') {
        const chain = currentRows('chain').filter(row => providerKey(row.provider));
        rows = kind === 'chain' ? STARTER_CHAIN : [...new Set((chain.length ? chain : STARTER_CHAIN)
          .map(row => providerKey(row.provider)))].map(provider => ({
          provider, label: lookup(PROVIDER_NAMES, provider) || provider, dirty: true, reset_at_dirty: false,
        }));
        target = 0;
      } else if (action === 'remove') {
        const original = rows[index].original;
        if (kind === 'quota' && original) removedQuotas.set(providerKey(original.provider), original);
        rows.splice(index, 1);
        target = Math.min(index, rows.length - 1);
      } else {
        target = index + (action === 'up' ? -1 : 1);
        if (target < 0 || target >= rows.length) return;
        [rows[target], rows[index]] = [rows[index], rows[target]];
      }
      paintRows(kind, rows);
      const row = rowBox(kind).querySelector('[data-br-row="' + target + '"]');
      const moved = row?.querySelector('[data-br-row-action="' + action + '"]');
      (moved && !moved.disabled ? moved :
        row?.querySelector('[name="provider"]') || find('[data-br-action="add-' + kind + '"]'))?.focus();
      message(find('[data-br-save="relay"]'), '');
      if (kind === 'chain') {
        chainDirty = true;
        invalidateSimulation();
      }
      evaluateSoon();
    }

    node.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      const {brAction, brCap, brPercent, brDeadline, brRowAction} = button.dataset;
      if (brAction === 'close') return close();
      if (brAction === 'open-quota-center') {
        const anchor = previousFocus?.isConnected ? previousFocus : byId('shell-budget-pill') || button;
        close();
        return window.QuotaCommandCenter?.open?.({trigger: anchor});
      }
      if (brAction === 'open-token-efficiency') {
        const anchor = previousFocus?.isConnected ? previousFocus : byId('shell-budget-pill') || button;
        close();
        return window.TokenEfficiencyPanel?.open?.({trigger: anchor});
      }
      if (brAction === 'refresh') return loadStatus(true);
      if (brRowAction) {
        const row = button.closest('[data-br-row]');
        return changeRows(row.closest('[data-br-rows]').dataset.brRows, brRowAction, Number(row.dataset.brRow));
      }
      if (brAction) {
        const [action, kind] = brAction.split('-');
        return changeRows(kind, action);
      }
      if (brCap || brPercent) {
        field(policyForm, 'max_tokens_total').value = brCap || '';
        field(policyForm, 'quota_percent').value = brPercent || '';
      } else if (brDeadline) {
        setDateInput(field(policyForm, 'deadline_iso'), deadlinePreset(brDeadline));
      } else return;
      message(find('[data-br-save="policy"]'), '');
      evaluateSoon();
    });
    node.addEventListener('input', event => {
      if (policyForm.contains(event.target)) {
        updateMode();
        message(find('[data-br-save="policy"]'), '');
        if (event.target.name === 'role') invalidateSimulation();
        evaluateSoon();
      } else if (previewForm.contains(event.target)) {
        evaluateSoon();
      } else if (relayForm.contains(event.target)) {
        message(find('[data-br-save="relay"]'), '');
        if (rowBox('chain').contains(event.target)) {
          chainDirty = true;
          invalidateSimulation();
        } else {
          const row = event.target.closest('[data-br-row]');
          const draft = quotaMetadata[Number(row.dataset.brRow)];
          draft.dirty = true;
          if (event.target.name === 'reset_at_local') {
            draft.reset_at_dirty = true;
            draft.resetInvalid = event.target.validity?.badInput === true;
          }
        }
        if (event.target.name === 'provider') {
          refreshRowStatus();
          evaluateSoon();
        }
      } else if (simulateForm.contains(event.target)) {
        invalidateSimulation();
      }
    });
    policyForm.addEventListener('submit', event => save(event, 'policy'));
    relayForm.addEventListener('submit', event => save(event, 'relay'));
    previewForm.addEventListener('submit', event => {
      event.preventDefault();
      if (!evaluateButton.disabled) void evaluate();
    });
    simulateForm.addEventListener('submit', simulate);
    node.addEventListener('cancel', event => { event.preventDefault(); close(); });
    node.addEventListener('close', close);
    const poll = setInterval(() => { if (!saving) void loadStatus(); }, 15000);
    document.body.appendChild(node);
    node.showModal();
    find('[data-br-action="close"]').focus();
    view.ready = loadStatus();
    return view.ready;
  }

  window.BudgetRelayUI = {
    formatBudgetBadge, buildPolicyPayload, openStudio, refreshStatus, mountTopbar,
    deadlinePreset, buildRelayPayload, providerHealth, normalizeEvaluation, buildSimulationPayload, renderSimulation,
  };
  window.RAShellRegistry?.registerTopbarItem?.({
    id: 'budget-pill',
    elementId: 'shell-budget-pill',
    title: '预算与接力',
    slot: 'status',
    order: 60,
    mount: mountTopbar,
    refresh: refreshStatus,
  });
  function boot() {
    if (mountTopbar()) void refreshStatus().catch(() => {});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, {once: true});
  else boot();
})();
