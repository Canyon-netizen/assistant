(function () {
  'use strict';

  const API = '/api/im-bot';
  const CHANNELS = [
    { id: 'feishu', label: '飞书', transport: 'WebSocket 长连接', fields: [
      ['app_id', 'App ID'], ['app_secret', 'App Secret', true],
      ['verification_token', '桥接 Verification Token', true],
    ] },
    { id: 'telegram', label: 'Telegram', transport: 'Telegram 长轮询', fields: [
      ['bot_username', 'Bot 用户名'], ['bot_token', 'Bot Token', true],
      ['webhook_secret', 'Webhook Secret', true],
    ] },
    { id: 'wecom', label: '企业微信', transport: '官方微信互通桥接', fields: [
      ['bridge_token', 'Bridge Token', true],
    ] },
  ];
  const COMMANDS = ['/status', '/help', '/gpu', '/ask 总结当前研究进度', '/approve demo_run'];
  const STATES = new Map(Object.entries({
    stopped: '已停止', running: '运行中', error: '连接异常',
    sdk_missing: '缺少 SDK', webhook_only: 'Webhook 桥接',
  }));
  const DIRECTIONS = new Map([['inbound', '接收'], ['outbound', '回复'], ['delivery', '发送'], ['push', '主动推送']]);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);

  let root;
  let loaded = false;
  let dirty = false;
  let busy = false;
  let connectors = {};
  let pendingLoad;
  let loadSequence = 0;
  let pendingTestPush;
  let testPushSequence = 0;
  let liveTimer;

  const find = selector => root.querySelector(selector);
  const channelNode = id => find(`[data-channel="${id}"]`);
  const field = (card, name) => card.querySelector(`[name="${name}"]`);

  function cardMarkup({ id, label, transport, fields }) {
    return `
      <section class="im-card setting-row" data-channel="${escapeHtml(id)}" data-keywords="IM 机器人">
        <div class="im-card-head">
          <div><h3>${escapeHtml(label)}</h3><p class="im-meta">${escapeHtml(transport)}</p></div>
          <span class="im-badge" data-im-state>读取中</span>
        </div>
        <fieldset data-im-config disabled>
          <div class="im-toggles">
            <label><input type="checkbox" name="enabled"> 启用频道</label>
            <label><input type="checkbox" name="push_human_gates"> 推送人工拍板</label>
            <label><input type="checkbox" name="push_gpu_alerts" checked> 推送 GPU 持续空转告警</label>
          </div>
          <div class="im-fields">
            <label>白名单发送者 ID
              <textarea name="allowed_senders" rows="2" placeholder="每行一个发送者 ID" autocomplete="off" spellcheck="false"></textarea>
            </label>
            ${fields.map(([key, name, secret]) => `<label>${escapeHtml(name)}
              <input type="${secret ? 'password' : 'text'}" name="${escapeHtml(key)}"
                autocomplete="${secret ? 'new-password' : 'off'}" spellcheck="false">
            </label>`).join('')}
            ${id === 'wecom' ? '' : `<label>推送目标会话 ID（可选，留空发给白名单）
              <input name="alert_chat_id" maxlength="256" autocomplete="off" spellcheck="false"
                placeholder="${id === 'feishu' ? 'ou_xxx 或 oc_xxx（留空直发白名单）' : 'Telegram chat_id'}">
            </label>`}
          </div>
        </fieldset>
        ${id === 'wecom' ? '' : `
          <div class="im-toggles">
            <button type="button" class="shell-button" data-im-action="start" disabled>▶ 启动长连接</button>
            <button type="button" class="shell-button" data-im-action="stop" disabled>⏹ 停止连接</button>
            <button type="button" class="shell-button" data-im-action="test-push" disabled>📤 发送测试推送</button>
          </div>
          <p class="im-meta" data-im-count></p>`}
        <p class="im-hint" data-im-hint></p>
        ${id === 'feishu' ? `<p class="im-meta">自建应用 → 开启机器人 → 长连接订阅 <code>im.message.receive_v1</code>
          → 开通 <code>im:message:send_as_bot</code> → 填写 App ID、App Secret 和你的 <code>ou_...</code> Open ID。</p>` : ''}
      </section>`;
  }

  function mount() {
    const host = document.getElementById('im-bot-settings-root');
    if (!host || host === root) return host;
    stopWaitingForTestPush();
    cancelLoad();
    clearTimeout(liveTimer);
    root = host;
    loaded = dirty = busy = false;
    connectors = {};
    root.innerHTML = `
      <p class="im-notice setting-row" data-keywords="IM 机器人 安全 长连接 长轮询">
        支持飞书免公网 IP 长连接、Telegram 长轮询和企业微信官方微信互通桥接。为保护账号，禁止个人微信逆向 Hook。
      </p>
      <div class="im-controls">
        <div class="im-toolbar">
          <p class="im-hint">保存配置后可启动本机连接器。只有白名单内的发送者能执行真实指令。</p>
          <div class="im-toggles">
            <button type="button" class="shell-button" data-im-action="save" disabled>💾 保存 IM 配置</button>
            <button type="button" class="shell-button" data-im-action="refresh">↻ 刷新状态</button>
          </div>
        </div>
        <p class="im-hint" data-im-feedback role="status"></p>
        <p class="im-hint" data-im-refresh-feedback role="status"></p>
      </div>
      ${CHANNELS.map(cardMarkup).join('')}
      <form class="im-card setting-row" data-im-simulator data-keywords="IM 机器人">
        <h3>🧪 离线指令模拟器</h3>
        <fieldset data-im-sim-inputs>
          <div class="im-fields">
            <label>频道<select name="channel">${CHANNELS.map(({ id, label }) =>
              `<option value="${escapeHtml(id)}">${escapeHtml(label)}</option>`).join('')}</select></label>
            <label>发送者 ID<input type="text" name="sender_id" value="local-preview" maxlength="256" required></label>
          </div>
          <label class="im-controls">指令
            <textarea name="text" rows="2" maxlength="8000" required>/status</textarea>
          </label>
          <div class="im-chips">${COMMANDS.map(command => `
            <button type="button" class="shell-button" data-im-action="preset"
              data-command="${escapeHtml(command)}">${escapeHtml(command)}</button>`).join('')}
          </div>
          <div><button type="submit" class="shell-button" data-im-send>发送模拟指令</button></div>
        </fieldset>
        <p class="im-hint" data-im-sim-feedback role="status"></p>
        <div data-im-result aria-live="polite" hidden>
          <p class="im-meta">模拟指令 <code data-im-reply-label style="white-space: pre-wrap"></code></p>
          <pre data-im-reply></pre>
        </div>
      </form>
      <section class="im-card setting-row" data-keywords="IM 机器人 事件审计">
        <h3>📜 最近 IM 事件审计流</h3>
        <div class="im-events" data-im-events><p class="im-hint">正在读取事件…</p></div>
      </section>`;
    root.addEventListener('click', onClick);
    root.addEventListener('submit', onSubmit);
    root.addEventListener('input', event => {
      if (event.target.closest('[data-im-config]')) dirty = true;
    });
    scheduleRefresh(host);
    return root;
  }

  function writeConfig(config) {
    for (const { id, fields } of CHANNELS) {
      const saved = config.channels?.[id] || {};
      const card = channelNode(id);
      field(card, 'enabled').checked = saved.enabled === true;
      field(card, 'push_human_gates').checked = saved.push_human_gates === true;
      const pushGpu = field(card, 'push_gpu_alerts');
      const target = field(card, 'alert_chat_id');
      if (pushGpu) pushGpu.checked = saved.push_gpu_alerts !== false;
      if (target) target.value = saved.alert_chat_id ?? '';
      field(card, 'allowed_senders').value = Array.isArray(saved.allowed_senders) ? saved.allowed_senders.join('\n') : '';
      for (const [key, , secret] of fields) {
        const input = field(card, key);
        input.value = secret ? '' : (saved[key] ?? '');
        if (secret) input.placeholder = saved[key] === '***' ? '已配置（留空保持不变）' : '';
      }
    }
    loaded = true;
  }

  function readConfig() {
    const channels = {};
    for (const { id, fields } of CHANNELS) {
      const card = channelNode(id);
      const settings = {
        enabled: field(card, 'enabled').checked,
        push_human_gates: field(card, 'push_human_gates').checked,
        allowed_senders: field(card, 'allowed_senders').value.split(/\r?\n/).map(id => id.trim()).filter(Boolean),
      };
      const pushGpu = field(card, 'push_gpu_alerts');
      const target = field(card, 'alert_chat_id');
      if (pushGpu) settings.push_gpu_alerts = pushGpu.checked;
      if (target) settings.alert_chat_id = target.value.trim();
      for (const [key, , secret] of fields) {
        const value = field(card, key).value.trim();
        if (!secret || (value && value !== '***')) settings[key] = value;
      }
      channels[id] = settings;
    }
    return { channels };
  }

  function formatTime(value) {
    const date = new Date(typeof value === 'number' ? value * 1000 : value);
    return value != null && Number.isFinite(date.getTime()) ? date.toLocaleString() : '—';
  }

  function writeConnectors() {
    for (const { id } of CHANNELS) {
      const card = channelNode(id);
      const state = connectors[id] || {};
      const badge = card.querySelector('[data-im-state]');
      badge.dataset.state = state.stopping || state.connecting ? '' : (STATES.has(state.state) ? state.state : '');
      badge.textContent = state.stopping ? '正在停止…' : state.connecting ? '正在连接…'
        : (STATES.get(state.state) || '状态未读取');
      const hint = card.querySelector('[data-im-hint]');
      hint.textContent = state.last_error || state.guidance || '';
      hint.hidden = !hint.textContent;
      const count = card.querySelector('[data-im-count]');
      if (count) {
        count.textContent = state.last_poll_at == null ? '' :
          `处理 ${state.messages_handled ?? 0} 条 · 最近活动 ${formatTime(state.last_poll_at)}`;
      }
    }
  }

  function writeEvents(events) {
    const host = find('[data-im-events]');
    // 自动刷新时避免反复重建相同列表，保留滚动位置。
    const rows = [...events].reverse().map(event => `<tr>
      <td>${escapeHtml(formatTime(event.timestamp))}</td>
      <td>${escapeHtml(CHANNELS.find(channel => channel.id === event.channel)?.label || event.channel)}</td>
      <td>${escapeHtml(DIRECTIONS.get(event.direction) || event.direction)}${event.simulated ? ' · 模拟' : ''}</td>
      <td>${escapeHtml(event.status)}</td>
    </tr>`).join('');
    const markup = rows ? `<table aria-label="最近 IM 事件">
      <thead><tr><th>时间</th><th>频道</th><th>动作</th><th>状态</th></tr></thead>
      <tbody>${rows}</tbody></table>` : '<p class="im-hint">暂无 IM 事件。</p>';
    if (host.imMarkup !== markup) {
      host.innerHTML = markup;
      host.imMarkup = markup;
    }
  }

  function notice(selector, message) {
    const node = find(selector);
    if (node.textContent !== message) node.textContent = message;
    node.hidden = !message;
  }

  function controls() {
    find('[data-im-action="save"]').disabled = busy || !loaded;
    find('[data-im-action="refresh"]').disabled = busy || !!pendingLoad;
    find('[data-im-sim-inputs]').disabled = busy;
    for (const { id } of CHANNELS) {
      const card = channelNode(id);
      card.querySelector('[data-im-config]').disabled = busy || !loaded;
      const testPush = card.querySelector('[data-im-action="test-push"]');
      if (testPush) testPush.disabled = busy || !loaded;
      if (id === 'wecom') continue;
      const state = connectors[id];
      const active = state?.active ?? state?.state === 'running';
      card.querySelector('[data-im-action="start"]').disabled = busy || !loaded || !state || active;
      card.querySelector('[data-im-action="stop"]').disabled = busy || !active || !!state?.stopping;
    }
  }

  function render({ config, connectors: status, events } = {}) {
    if (!mount()) return;
    if (config && !dirty) writeConfig(config);
    if (status) {
      connectors = status;
      writeConnectors();
    }
    if (Array.isArray(events)) writeEvents(events);
    controls();
  }

  async function request(path, { method = 'GET', body, signal } = {}) {
    const response = await fetch(API + path, {
      method, cache: 'no-store', signal,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'IM 机器人请求失败');
    return data;
  }

  function cancelLoad() {
    loadSequence++;
    pendingLoad?.abort();
    pendingLoad = undefined;
  }

  async function load({ live = false } = {}) {
    const host = mount();
    if (!host || busy || (live && pendingLoad)) return;
    cancelLoad();
    const sequence = loadSequence;
    const controller = pendingLoad = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    controls();
    try {
      const sources = [
        ['connectors', '/connectors/status', data => data.connectors],
        ['events', '/events', data => data.events],
      ];
      if (!live) sources.unshift(['config', '/config', data => data]);
      const results = await Promise.allSettled(sources.map(([, path]) => request(path, { signal: controller.signal })));
      if (sequence !== loadSequence || root !== host || !host.isConnected) return;
      const data = {};
      const failures = [];
      results.forEach((result, index) => {
        const [key, , extract] = sources[index];
        if (result.status === 'fulfilled') data[key] = extract(result.value);
        else failures.push({ config: '配置', connectors: '连接状态', events: '审计事件' }[key]);
      });
      render(data);
      const problem = failures.length ? `${failures.join('、')}读取失败，请刷新重试。` : '';
      notice('[data-im-refresh-feedback]', problem);
      if (failures.includes('events') && !find('[data-im-events]').imMarkup) {
        find('[data-im-events]').textContent = '暂时无法读取审计事件。';
      }
    } finally {
      clearTimeout(timer);
      if (sequence === loadSequence) {
        pendingLoad = undefined;
        controls();
      }
    }
  }

  function scheduleRefresh(host) {
    liveTimer = setTimeout(async () => {
      if (root !== host || !host.isConnected) return;
      const panel = host.closest('.tab-panel.active');
      if (panel?.closest('#settings-modal.open') && !document.hidden) await load({ live: true });
      if (root === host && host.isConnected) scheduleRefresh(host);
    }, 4000);
  }

  function stopWaitingForTestPush() {
    if (!pendingTestPush) return;
    const { controller, timer, observer } = pendingTestPush;
    pendingTestPush = undefined;
    testPushSequence++;
    clearTimeout(timer);
    observer?.disconnect();
    controller.abort();
    busy = false;
    if (root?.isConnected) {
      controls();
      notice('[data-im-feedback]', '已停止等待测试推送回执（如请求已发出无法撤回，请以手机实收为准）');
    }
  }

  function watchTestPushVisibility(host) {
    const modal = document.getElementById('settings-modal');
    const panel = document.getElementById('tab-im-bot');
    if (!modal || !panel || typeof MutationObserver !== 'function') return undefined;
    const observer = new MutationObserver(() => {
      if (!host.isConnected || !modal.classList.contains('open') || modal.hidden
          || modal.style?.display === 'none' || !panel.classList.contains('active') || panel.hidden
          || panel.style?.display === 'none') stopWaitingForTestPush();
    });
    const options = { attributes: true, attributeFilter: ['class', 'hidden', 'style'] };
    observer.observe(modal, { ...options, childList: true, subtree: true });
    if (modal.parentNode) observer.observe(modal.parentNode, { childList: true });
    return observer;
  }

  async function runAction(action, feedback, update, { timeout = 10000, testPush = false } = {}) {
    if (busy) return;
    const host = root;
    cancelLoad();
    busy = true;
    controls();
    notice(feedback, '处理中…');
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    const sequence = testPush ? ++testPushSequence : null;
    if (testPush) pendingTestPush = { controller, timer, observer: watchTestPushVisibility(host) };
    const current = () => root === host && (!testPush || sequence === testPushSequence);
    try {
      const result = await action(controller.signal);
      if (current() && host.isConnected) notice(feedback, update(result));
    } catch (error) {
      if (current() && host.isConnected) notice(feedback, error.name === 'AbortError'
        ? '请求超时，请刷新状态后重试。' : (error.message || 'IM 机器人操作失败。'));
    } finally {
      clearTimeout(timer);
      if (current()) {
        if (testPush) {
          pendingTestPush?.observer?.disconnect();
          pendingTestPush = undefined;
        }
        busy = false;
        controls();
        void load({ live: loaded });
      }
    }
  }

  function onClick(event) {
    const button = event.target.closest('[data-im-action]');
    if (!button || button.disabled || busy) return;
    const { imAction: action, command } = button.dataset;
    if (action === 'refresh') {
      void load();
    } else if (action === 'preset') {
      const text = find('[data-im-simulator] [name="text"]');
      text.value = command;
      text.focus();
    } else if (action === 'save') {
      const body = readConfig();
      void runAction(signal => request('/config', { method: 'PUT', body, signal }), '[data-im-feedback]', config => {
        dirty = false;
        render({ config });
        return 'IM 配置已保存。';
      });
    } else if (action === 'test-push') {
      if (dirty) {
        notice('[data-im-feedback]', '请先保存当前 IM 配置，再发送测试推送。');
        return;
      }
      const channel = button.closest('[data-channel]').dataset.channel;
      void runAction(signal => request('/push-test', { method: 'POST', body: { channel }, signal }),
        '[data-im-feedback]', ({ status, sent, failed, detail }) => status === 'ok' && sent > 0
          ? `测试推送已送达 ${sent} 个接收人。${failed ? `另有 ${failed} 个发送失败。${detail || ''}` : ''}`
          : detail || '测试推送失败，请检查频道配置。', { timeout: 20000, testPush: true });
    } else if (action === 'start' || action === 'stop') {
      const channel = button.closest('[data-channel]').dataset.channel;
      void runAction(signal => request(`/connectors/${encodeURIComponent(channel)}/${action}`, {
        method: 'POST', signal,
      }), '[data-im-feedback]', ({ connector }) => {
        render({ connectors: { ...connectors, [channel]: connector } });
        return '';
      });
    }
  }

  function onSubmit(event) {
    const form = event.target.closest('[data-im-simulator]');
    if (!form) return;
    event.preventDefault();
    if (busy) return;
    const body = Object.fromEntries(['channel', 'sender_id', 'text'].map(name => [name, field(form, name).value.trim()]));
    if (!body.sender_id || !body.text) {
      notice('[data-im-sim-feedback]', '请填写发送者 ID 和指令。');
      return;
    }
    find('[data-im-result]').hidden = true;
    void runAction(signal => request('/test-command', { method: 'POST', body, signal }), '[data-im-sim-feedback]', reply => {
      const output = find('[data-im-reply]');
      const text = reply.text || '机器人没有返回可显示的回复。';
      output.textContent = reply.footer && !text.endsWith(reply.footer) ? `${text}\n\n${reply.footer}` : text;
      find('[data-im-reply-label]').textContent = `${body.channel} · ${body.text}`;
      find('[data-im-result]').hidden = false;
      return '';
    });
  }

  window.IMBotSettings = { load, mount, render };
  document.addEventListener('click', event => {
    const target = event.target;
    if (target.closest?.('.settings-tabs [data-tab="im-bot"]')) {
      void load();
    } else if (target.closest?.('.settings-tabs [data-tab]')) {
      stopWaitingForTestPush();
    } else if (pendingTestPush && (target === document.getElementById('settings-modal')
        || target.closest?.('#settings-modal [onclick*="closeSettings("]'))) {
      stopWaitingForTestPush();
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.isComposing && !event.defaultPrevented) stopWaitingForTestPush();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopWaitingForTestPush();
  });
  document.addEventListener('input', event => {
    if (event.target.id !== 'settings-search') return;
    // 等设置搜索激活命中的面板后，再决定是否发起首次读取。
    queueMicrotask(() => {
      if (!root?.isConnected && document.getElementById('tab-im-bot')?.classList.contains('active')) void load();
    });
  });
})();
