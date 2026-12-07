// app/frontend/js/settings.js (A-021-1)
// 设置面板逻辑：Tab 切换 + 设置读写

const SETTINGS_FORM_TABS = ['llm', 'web-search'];
const SETTINGS_TAB_FOOTER_NOTES = {
  general: '本页外观与更新偏好修改后即时生效',
  models: '本页设置由页内按钮独立保存或即时生效',
  memory: '本页设置由页内按钮独立保存',
  'im-bot': '本页设置由页内按钮独立保存',
  shortcuts: '本页快捷键修改后即时生效',
  about: '当前为版本与关于信息页',
};

function hasSettingsClass(el, name) {
  if (!el) return false;
  if (el.classList && typeof el.classList.contains === 'function') return el.classList.contains(name);
  return String(el.className || '').split(/\s+/).includes(name);
}

function getActiveSettingsTab() {
  const modal = document.getElementById('settings-modal');
  const root = modal && typeof modal.querySelectorAll === 'function' ? modal : document;
  if (typeof root.querySelectorAll === 'function') {
    const panels = root.querySelectorAll('.tab-panel');
    for (const panel of panels || []) {
      if (hasSettingsClass(panel, 'active') && panel.id) {
        return panel.id.replace(/^tab-/, '');
      }
    }
    const tabs = root.querySelectorAll('.settings-tabs .tab');
    for (const tab of tabs || []) {
      if (hasSettingsClass(tab, 'active') && tab.dataset?.tab) {
        return tab.dataset.tab;
      }
    }
  }
  return '';
}

function setSettingsFeedback(message, state = '') {
  const box = document.getElementById('settings-inline-feedback');
  if (!box) return;
  const text = message ? String(message) : '';
  box.textContent = text;
  box.hidden = !text;
  if (box.dataset) box.dataset.state = text ? state : '';
}

function syncSettingsFooter() {
  const activeTab = getActiveSettingsTab() || 'general';
  const isFormTab = SETTINGS_FORM_TABS.includes(activeTab);
  const saveBtn = document.getElementById('settings-btn-save');
  const cancelBtn = document.getElementById('settings-btn-cancel');
  const closeBtn = document.getElementById('settings-btn-close');
  const noteEl = document.getElementById('settings-footer-note');
  if (saveBtn) saveBtn.hidden = !isFormTab;
  if (cancelBtn) cancelBtn.hidden = !isFormTab;
  if (closeBtn) closeBtn.hidden = isFormTab;
  if (noteEl) {
    noteEl.hidden = isFormTab;
    noteEl.textContent = SETTINGS_TAB_FOOTER_NOTES[activeTab] || '本页设置即时生效或由页内按钮独立保存';
  }
}

if (typeof window !== 'undefined') {
  window.syncSettingsFooter = syncSettingsFooter;
  window.setSettingsFeedback = setSettingsFeedback;
}

function mountLLMQuotaCard() {
  if (getActiveSettingsTab() !== 'llm') return;
  const slot = document.getElementById('settings-llm-quota-slot');
  if (slot && typeof window !== 'undefined' && typeof window.QuotaCommandCenter?.mountSettingsCard === 'function') {
    window.QuotaCommandCenter.mountSettingsCard(slot);
  }
}

/**
 * 打开设置面板
 */
function openSettings(initialTab) {
  const modal = document.getElementById('settings-modal');
  if (!modal) {
    // ⚠ 原来这里是裸 `return` —— 用户点 ⚙ 完全没有反应，
    //   而页面上一个错都不报，console 也是干净的。
    //   index.html 的注释早写过这个失效形态（「模型 pill / ⚙ 齿轮点了完全没反应」），
    //   但「点了没反应」本身不说明**为什么**，排查时只能靠猜。
    //   ⇒ 失败必须自己说出来：组件没挂上，是装配链断在哪一环。
    console.warn('[settings] #settings-modal 不存在 ⇒ 组件 components/settings.html 没挂上；'
      + '这是装配链的问题，不是按钮的问题（看 [assembler] 的日志）');
    if (typeof showToast === 'function') {
      showToast('设置面板没加载出来（页面组件未装配），这不是点击的问题', { type: 'error', duration: 6000 });
    }
    return;
  }
  modal.classList.add('open');
  if (initialTab && typeof modal.querySelectorAll === 'function') {
    const tabs = Array.from(modal.querySelectorAll('.settings-tabs .tab'));
    const selected = tabs.find(tab => tab.dataset?.tab === initialTab);
    if (selected) {
      tabs.forEach(tab => tab.classList.toggle('active', tab === selected));
      modal.querySelectorAll('.tab-panel').forEach(panel => panel.classList.toggle('active', panel.id === `tab-${initialTab}`));
    }
  }
  if (typeof loadAppVersionInfo === 'function') loadAppVersionInfo();
  setSettingsFeedback('');
  syncSettingsFooter();
  syncLLMSettingsSection();
  loadSettingsToUI();
  refreshLLMStatus();
  mountLLMQuotaCard();
}

/**
 * 关闭设置面板
 */
function closeSettings() {
  const modal = document.getElementById('settings-modal');
  if (modal) modal.classList.remove('open');
  setSettingsFeedback('');
  syncLLMSettingsSection();
}

/**
 * 初始化 Tab 切换
 *
 * 用**事件委托**而不是逐个 addEventListener：设置面板是装配期（assembler）
 * 才挂上来的，本文件执行时 `.settings-tabs .tab` 还不存在，
 * 直接绑定会绑到一个空集合 —— tab 点了没反应。
 */
let _settingsTabsBound = false;

function initSettingsTabs() {
  if (_settingsTabsBound) return;
  _settingsTabsBound = true;

  document.addEventListener('click', (e) => {
    const tab = e.target && e.target.closest && e.target.closest('.settings-tabs .tab');
    if (!tab) return;

    const modal = document.getElementById('settings-modal');
    const root = modal && typeof modal.querySelectorAll === 'function' ? modal : document;
    root.querySelectorAll('.settings-tabs .tab').forEach(t => t.classList.remove('active'));
    root.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    tab.classList.add('active');
    if (tab.dataset.tab === 'about' && typeof loadAppVersionInfo === 'function') loadAppVersionInfo();
    const panel = (modal && typeof modal.querySelector === 'function' && modal.querySelector(`#tab-${tab.dataset.tab}`))
      || document.getElementById(`tab-${tab.dataset.tab}`);
    if (panel) panel.classList.add('active');
    setSettingsFeedback('');
    syncSettingsFooter();
    syncLLMSettingsSection();
    mountLLMQuotaCard();
  });
}

/**
 * 加载当前设置到 UI
 */
async function loadSettingsToUI() {
  try {
    const resp = await fetch('/settings');
    const data = await resp.json();
    const s = data.settings || {};
    ['settings-auto-update', 'about-auto-update'].forEach(id => {
      const el = document.getElementById(id);
      if (el) { el.checked = s.auto_check_update !== false; el.setAttribute('aria-checked', String(el.checked)); }
    });

    // 主题
    const theme = window.Appearance?.getState().theme_mode || s.theme || 'system';
    document.querySelectorAll('input[name="settings-theme"]').forEach(r => {
      r.checked = r.value === theme;
    });

    // 主题色
    const accent = s.accent_color || 'blue';
    const accentEl = document.getElementById('settings-accent');
    if (accentEl) {
      accentEl.value = accent;
      if (window.Appearance && !document.getElementById('settings-appearance')) {
        const trigger = document.createElement('button');
        trigger.type = 'button';
        trigger.id = 'settings-appearance';
        trigger.className = 'shell-button';
        trigger.textContent = '配色风格';
        trigger.setAttribute('aria-haspopup', 'dialog');
        trigger.setAttribute('aria-controls', 'appearance-studio');
        trigger.setAttribute('aria-expanded', 'false');
        trigger.addEventListener('click', () => window.Appearance.openStudio(trigger));
        accentEl.hidden = true;
        accentEl.after(trigger);
      }
    }

    // 字体
    const fontSizeEl = document.getElementById('settings-font-size');
    if (fontSizeEl) fontSizeEl.value = s.font_size || 'medium';
    const fontFamilyEl = document.getElementById('settings-font-family');
    if (fontFamilyEl) fontFamilyEl.value = s.font_family || 'system';
    const sendMode = s.chat_send_during_stream === 'steer' ? 'steer' : 'queue';
    document.querySelectorAll('input[name="settings-send-during-stream"]').forEach(r => {
      r.checked = (r.value === sendMode);
    });
    try { localStorage.setItem('ra_send_during_stream_v1', sendMode); } catch (_) {}
    window.Chat?.setSendDuringStreamMode?.(sendMode, { persist: false });

    // 本地服务端口
    const serverPortEl = document.getElementById('settings-server-port');
    if (serverPortEl) serverPortEl.value = String(Number.isInteger(s.server_port) ? s.server_port : 7860);
    const autoFreePortEl = document.getElementById('settings-auto-free-port');
    if (autoFreePortEl) {
      autoFreePortEl.checked = s.auto_find_free_port === true;
      autoFreePortEl.setAttribute('aria-checked', String(autoFreePortEl.checked));
    }
    const currentPortEl = document.getElementById('settings-current-port');
    if (currentPortEl) {
      const livePort = (typeof window !== 'undefined' && window.location && window.location.port) ? window.location.port : '7860';
      currentPortEl.textContent = livePort;
    }
    setServerPortStatus('');

    // LLM
    // provider 决定下面显示哪组字段（本地模型 / 云端 Base URL+Key+模型）
    _llmProvider = normalizeLLMProvider(s.provider);
    _llmSavedProvider = _llmProvider;
    _llmSavedBaseUrl = normalizeLLMBaseUrl(s.llm_base_url);
    // API Key 只记「有没有配过」，绝不回显明文到 input
    _llmKeyConfigured = !!String(s.llm_api_key || '').trim();
    _llmKeyCleared = false;

    const ollamaModelEl = document.getElementById('settings-ollama-model');
    if (ollamaModelEl) ollamaModelEl.value = s.ollama_model || '';
    const llmUrlEl = document.getElementById('settings-llm-url');
    if (llmUrlEl) llmUrlEl.value = s.llm_base_url || '';
    const llmKeyEl = document.getElementById('settings-llm-key');
    if (llmKeyEl) llmKeyEl.value = '';
    _llmTypedKeyScope = '';
    const llmModelEl = document.getElementById('settings-llm-model');
    if (llmModelEl) llmModelEl.value = s.llm_model || '';
    const cliModelEl = document.getElementById('settings-cli-model');
    if (cliModelEl) cliModelEl.value = LLM_CLI_PROVIDERS.indexOf(_llmProvider) >= 0 ? (s.llm_model || '') : '';

    // 上下文窗口（A-038 上下文条的分母）：预设下拉与自定义输入框同步
    setContextWindowValue(s.context_window);

    // 推理档位（标准 / 🧠 思考 / ⚡ Ultra）：三选一按钮组，set value 不管用，
    // 得单独同步 on 态。老配置只有 thinking_enabled 布尔时映射成「思考」，
    // 别让升级把用户已经打开的开关弄丢。
    let _rm = s.reasoning_mode;
    if (!_rm && s.thinking_enabled) _rm = 'think';
    setReasoningSegValue(_rm);
    const _eb = document.getElementById('settings-effort-base');
    if (_eb) _eb.value = String(s.effort_base_max_tokens ?? 2048);
    const paperBudget = document.getElementById('settings-paper-budget');
    if (paperBudget) paperBudget.value = s.paper_reasoning_budget_tokens == null ? '' : String(s.paper_reasoning_budget_tokens);

    // 联网搜索与外部内容/文件记录
    const _wsOn = document.getElementById('settings-web-search-enabled');
    if (_wsOn) _wsOn.checked = s.web_search_enabled !== false;
    const _wsBlogs = document.getElementById('settings-web-search-include-blogs');
    if (_wsBlogs) _wsBlogs.checked = s.web_search_include_blogs !== false;
    const _wsRecExt = document.getElementById('settings-web-search-record-external');
    if (_wsRecExt) _wsRecExt.checked = s.record_external_sources !== false;
    const _wsRecFiles = document.getElementById('settings-web-search-record-files');
    if (_wsRecFiles) _wsRecFiles.checked = s.record_file_context !== false;
    const _wsProv = document.getElementById('settings-web-search-provider');
    if (_wsProv) _wsProv.value = s.web_search_provider || 'auto';
    const _wsSearx = document.getElementById('settings-web-search-searxng-url');
    if (_wsSearx) _wsSearx.value = s.web_search_searxng_url || '';
    const _wsCx = document.getElementById('settings-web-search-cse-cx');
    if (_wsCx) _wsCx.value = s.web_search_cse_cx || '';
    // Key 一律不回显明文（和 LLM 的 API Key 同样处理）
    //
    // ⚠ 2026-10-03 修：这里原来把「已配置/未配置」写进
    //   `<input id="settings-web-search-*-key-state">` 节点，
    //   而那三个节点**全仓不存在**（`settings.html` 只有 input，
    //   `settings-llm-key-state` 才真的存在）⇒ `if (note)` 恒 false
    //   ⇒ 状态永远写不进去。
    //   而 `renderWebSearchConfigNote()` 又去读那个节点
    //   ⇒ `state === null` ⇒ `has = false`
    //   ⇒ **用户明明存过 Key，面板永远斩钉截铁说「还没填」**。
    //
    //   那是把「读不到」说成「没有」—— 用户没有任何办法自证，
    //   只能重新去申请/重填 Key，或者判定该功能已坏。
    //   ⇒ 状态记在 JS 变量里（`_wsKeySaved`），不再依赖 DOM 节点是否存在。
    _wsKeySaved = {
      bocha: !!(s.web_search_bocha_key && String(s.web_search_bocha_key).trim()),
      bing: !!(s.web_search_bing_key && String(s.web_search_bing_key).trim()),
      cse: !!(s.web_search_cse_key && String(s.web_search_cse_key).trim()),
    };
    _wsKeyLoaded = true;          // 拿到过 /api/settings 的回答
    for (const id of ['settings-web-search-bocha-key',
                      'settings-web-search-bing-key',
                      'settings-web-search-cse-key']) {
      const n = document.getElementById(id);
      if (n) n.value = '';
    }

    syncLLMProviderUI();
    renderLLMStatus();
    syncWebSearchProviderUI();
    // 联网搜索状态条也要在加载时就说清「配置齐没齐」——
    // 否则它停在静态文案上，用户看不出哪些 Key 还没填。
    renderWebSearchConfigNote();
    syncSettingsFooter();

  } catch (e) {
    console.warn('[settings] 加载设置失败:', e.message);
  }
}

// ── 推理档位（标准 / 🧠 思考 / ⚡ Ultra） ──

const REASONING_MODES = ['default', 'low', 'medium', 'high', 'xhigh', 'max'];

// 旧三档（0.20 的 off/think/ultra）→ 新 6 档。别让升级把用户的选择弄丢。
const LEGACY_REASONING = { off: 'default', think: 'high', ultra: 'max' };

function normalizeReasoningMode(m) {
  const v = String(m == null ? '' : m).trim().toLowerCase();
  if (REASONING_MODES.indexOf(v) !== -1) return v;
  if (LEGACY_REASONING[v]) return LEGACY_REASONING[v];
  return (v === 'on' || v === 'true' || v === '1' || v === 'enabled') ? 'high' : 'default';
}

/** 把值写进下拉（读设置时用）。 */
function setReasoningSegValue(value) {
  const sel = document.getElementById('settings-reasoning');
  if (!sel) return;
  const cur = normalizeReasoningMode(value);
  sel.value = cur;
  sel.dataset.level = cur;
}

/** 读当前选的档（保存时用）。 */
function getReasoningSegValue() {
  return normalizeReasoningMode(document.getElementById('settings-reasoning')?.value);
}

// ── 上下文窗口（A-038） ──

const CONTEXT_WINDOW_MIN = 1024;
const CONTEXT_WINDOW_MAX = 1048576;

/**
 * 把值填进「预设下拉 + 数字输入」这一对控件。
 * 两个控件都留着：下拉命中预设就选它，没命中就显示「自定义」，输入框始终是真实值。
 */
function setContextWindowValue(value) {
  const input = document.getElementById('settings-context-window');
  const preset = document.getElementById('settings-context-preset');
  const num = parseInt(value, 10);
  const safe = Number.isFinite(num) && num > 0 ? num : 32768;

  if (input) input.value = String(safe);
  if (preset) {
    const hit = Array.from(preset.options).some(o => o.value === String(safe));
    preset.value = hit ? String(safe) : '';
  }
}

/**
 * 读当前值。
 * 返回 undefined = 这个控件不在页面上（面板没挂载）→ 不用拦保存；
 * 返回 null      = 控件在，但用户填的东西不合法 → 由调用方给提示。
 */
function getContextWindowValue() {
  const input = document.getElementById('settings-context-window');
  if (!input) return undefined;
  const raw = String(input.value || '').trim();
  if (!raw) return null;
  const num = Number(raw);
  if (!Number.isInteger(num)) return null;
  if (num < CONTEXT_WINDOW_MIN || num > CONTEXT_WINDOW_MAX) return null;
  return num;
}

/** 两边互相跟随：改下拉就写输入框，改输入框就重选下拉（认不出就是「自定义」）。 */
let _contextWindowBound = false;
function bindContextWindowControls() {
  if (_contextWindowBound) return;
  _contextWindowBound = true;

  // 事件委托：设置面板是装配期才挂上来的，本文件执行时这些控件还不存在
  document.addEventListener('change', (e) => {
    const t = e.target;
    if (!t || t.id !== 'settings-context-preset' || !t.value) return;
    const input = document.getElementById('settings-context-window');
    if (input) input.value = t.value;
  });

  document.addEventListener('input', (e) => {
    const t = e.target;
    if (!t || t.id !== 'settings-context-window') return;
    const preset = document.getElementById('settings-context-preset');
    if (!preset) return;
    const hit = Array.from(preset.options).some(o => o.value === t.value);
    preset.value = hit ? t.value : '';
  });
}

/**
 * 保存设置（按当前激活的表单 Tab 隔离校验与保存，不跨 Tab 误伤）
 */
async function saveSettings() {
  const reportFeedback = (msg, state = 'error') => {
    const fb = document.getElementById('settings-inline-feedback');
    if (fb) {
      fb.textContent = msg || '';
      fb.hidden = !msg;
      if (fb.dataset) fb.dataset.state = msg ? state : '';
    }
    if (msg && typeof showToast === 'function') showToast(msg);
    else if (msg && !fb && typeof console !== 'undefined' && console.warn) console.warn('[settings]', msg);
  };

  reportFeedback('', '');

  const activeTab = (function () {
    const modal = document.getElementById('settings-modal');
    const scope = modal && typeof modal.querySelectorAll === 'function' ? modal : document;
    if (scope && typeof scope.querySelectorAll === 'function') {
      const panels = scope.querySelectorAll('.tab-panel');
      for (const panel of panels || []) {
        const isActive = panel && (
          (panel.classList && typeof panel.classList.contains === 'function')
            ? panel.classList.contains('active')
            : String(panel.className || '').split(/\s+/).includes('active')
        );
        if (isActive && panel.id) {
          return panel.id.replace(/^tab-/, '');
        }
      }
    }
    return '';
  })();

  // ── 联网检索 Tab 独立保存：不触发 LLM 必填项校验 ──
  if (activeTab === 'web-search') {
    const wsPayload = {
      web_search_enabled: document.getElementById('settings-web-search-enabled')?.checked !== false,
      web_search_include_blogs: document.getElementById('settings-web-search-include-blogs')?.checked !== false,
      record_external_sources: document.getElementById('settings-web-search-record-external')?.checked !== false,
      record_file_context: document.getElementById('settings-web-search-record-files')?.checked !== false,
      web_search_provider: (document.getElementById('settings-web-search-provider')?.value) || 'auto',
      web_search_searxng_url: (document.getElementById('settings-web-search-searxng-url')?.value || '').trim(),
      web_search_cse_cx: (document.getElementById('settings-web-search-cse-cx')?.value || '').trim(),
    };
    const typedWsKeys = [];
    for (const [id, field, slot] of [
      ['settings-web-search-bocha-key', 'web_search_bocha_key', 'bocha'],
      ['settings-web-search-bing-key', 'web_search_bing_key', 'bing'],
      ['settings-web-search-cse-key', 'web_search_cse_key', 'cse'],
    ]) {
      const v = (document.getElementById(id)?.value || '').trim();
      if (v && v !== '***') {
        wsPayload[field] = v;
        typedWsKeys.push({ id, slot, value: v });
      }
    }

    try {
      const resp = await fetch('/settings', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(wsPayload),
      });
      const data = await resp.json().catch(() => null);
      if (!resp.ok) {
        throw new Error(data?.detail || data?.error || data?.message || ('HTTP ' + resp.status));
      }
      const applied = (data && typeof data.applied === 'number') ? data.applied : null;
      if (applied === 0) {
        throw new Error('后端没有接受任何一项设置（applied=0），配置未生效');
      }

      for (const item of typedWsKeys) {
        if (typeof _wsKeySaved === 'object' && _wsKeySaved) _wsKeySaved[item.slot] = true;
        const input = document.getElementById(item.id);
        if (input && input.value.trim() === item.value) input.value = '';
      }
      if (typeof _wsKeyLoaded !== 'undefined') _wsKeyLoaded = true;
      if (typeof renderWebSearchConfigNote === 'function') renderWebSearchConfigNote();
      if (typeof window !== 'undefined' && window.Chat && typeof window.Chat.syncWebSearchFromSettings === 'function') {
        window.Chat.syncWebSearchFromSettings(wsPayload.web_search_enabled);
      }

      closeSettings();
      if (typeof showToast === 'function') {
        const n = applied == null ? '' : `（已写入 ${applied} 项）`;
        showToast(`联网检索设置已保存${n}`);
      }
    } catch (e) {
      reportFeedback('保存失败，配置**没有**生效：' + e.message + '。面板已保持打开，改完再试一次。', 'error');
    }
    return;
  }

  const theme = document.querySelector('input[name="settings-theme"]:checked')?.value || 'system';
  const accent = document.getElementById('settings-accent')?.value || 'blue';
  const fontSize = document.getElementById('settings-font-size')?.value || 'medium';
  const fontFamily = document.getElementById('settings-font-family')?.value || 'system';
  const sendDuringStream = document.querySelector('input[name="settings-send-during-stream"]:checked')?.value === 'steer' ? 'steer' : 'queue';
  const ollamaModel = document.getElementById('settings-ollama-model')?.value || '';
  const llmUrl = document.getElementById('settings-llm-url')?.value || '';
  const llmKey = readTypedLLMKey();
  const typedKeyScope = llmKey ? _llmTypedKeyScope : '';
  const llmModel = LLM_CLI_PROVIDERS.indexOf(_llmProvider) >= 0
    ? (document.getElementById('settings-cli-model')?.value || '').trim()
    : (document.getElementById('settings-llm-model')?.value || '');

  // 上下文窗口：留空/非法就别存 —— 存一个错的分母会让状态栏的百分比彻底失真
  const contextWindow = getContextWindowValue();
  if (contextWindow === null) {
    const msg = `上下文窗口需要是 ${CONTEXT_WINDOW_MIN} ~ ${CONTEXT_WINDOW_MAX} 之间的整数`
      + '（留空或超出范围都会让「已用 X / Y」的百分比失真）';
    reportFeedback(msg, 'warn');
    return;
  }

  // provider 由界面上的分段按钮决定（后端 build_llm_client 按它选通道）
  const provider = _llmProvider;

  // 必填项没填全就别存：存下去等于把回复通道切成一个必坏的状态
  const missing = llmMissingFields(provider);
  if (missing.length) {
    const msg = `「${LLM_PROVIDER_LABEL[provider]}」还差必填项：${missing.join('；')}`;
    syncLLMProviderUI();
    reportFeedback(msg, 'warn');
    return;
  }

  const budgetElement = document.getElementById('settings-paper-budget');
  const budgetRaw = (budgetElement?.value || '').trim();
  const paperBudget = budgetRaw === '' ? null : Number(budgetRaw);
  if (paperBudget !== null && (!/^\d+$/.test(budgetRaw) || !Number.isInteger(paperBudget) || paperBudget < 0 || paperBudget > 32767)) {
    const msg = '论文思考token上限需为0到32767的整数或留空';
    reportFeedback(msg, 'warn');
    return;
  }

  const payload = {
    theme,
    accent_color: accent,
    font_size: fontSize,
    font_family: fontFamily,
    ollama_model: ollamaModel,
    llm_base_url: llmUrl,
    llm_model: llmModel,
    context_window: contextWindow,
    provider,
    chat_send_during_stream: sendDuringStream,
    // ── 推理档位 ──
    reasoning_mode: getReasoningSegValue(),
    effort_base_max_tokens: (function () {
      const n = parseInt(document.getElementById('settings-effort-base')?.value || '', 10);
      // 下限兜到 1024、上限 65536：给小了长回答必被截断，给大了 ×32 会超出封顶
      if (!Number.isFinite(n)) return 2048;
      return Math.min(Math.max(n, 1024), 32768);
    })(),
  };

  if (budgetElement) payload.paper_reasoning_budget_tokens = paperBudget;

  // 留空只沿用同来源的 Key。切换到支持免密的服务时显式清除旧 Key。
  const reusable = isSavedLLMKeyReusable(provider);
  if (llmKey || _llmKeyCleared) {
    payload.llm_api_key = llmKey;
  } else if (_llmKeyConfigured && !reusable && provider === 'llama_cpp') {
    payload.llm_api_key = '';
  }

  try {
    const resp = await fetch('/settings', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => null);

    if (!resp.ok) {
      throw new Error(data?.detail || data?.error || data?.message || ('HTTP ' + resp.status));
    }
    const applied = (data && typeof data.applied === 'number') ? data.applied : null;
    // 保存包含多个已知设置项，applied=0 表示后端未应用配置。
    if (applied === 0) {
      throw new Error('后端没有接受任何一项设置（applied=0），配置未生效');
    }

    _llmSavedProvider = provider;
    _llmSavedBaseUrl = normalizeLLMBaseUrl(llmUrl);
    _llmKeyConfigured = !!(llmKey || (payload.llm_api_key !== '' && reusable));
    _llmKeyCleared = false;
    const keyInput = document.getElementById('settings-llm-key');
    // 保留等待保存回包时新填的 Key 及其来源。
    if (llmKey && keyInput?.value.trim() === llmKey && _llmTypedKeyScope === typedKeyScope) keyInput.value = '';
    if (!keyInput?.value) _llmTypedKeyScope = '';

    // 立即应用主题到页面
    if (!window.Appearance) {
      applyTheme(theme);
      applyAccent(accent);
    }
    applyFontSettings(fontSize, fontFamily);

    closeSettings();

    // 配置变了，重新探测一次连接（不阻塞关闭）
    refreshLLMStatus();
    const chat = window.Chat;
    if (typeof chat?.invalidateConfigState === 'function') {
      chat.invalidateConfigState(provider === 'ollama' ? ollamaModel : llmModel);
    } else {
      chat?.refreshHealth?.();
    }
    // 只在保存已确认后刷新配置身份；读取失败不把已保存的设置误报成失败。
    if (window.ProfileCurrent) window.ProfileCurrent.render().catch(() => {});

    // 提示保存成功。applied 为 null = 老后端没回这个字段，
    // 那就不提它（不拿一个读不到的数编成功）。
    if (typeof showToast === 'function') {
      const n = applied == null ? '' : `（已写入 ${applied} 项）`;
      showToast(`设置已保存${n}，当前提供方：${LLM_PROVIDER_LABEL[provider]}`);
    }
  } catch (e) {
    // 失败时**不关面板**：用户的输入还在，关掉等于逼他重填一遍
    reportFeedback('保存失败，配置**没有**生效：' + e.message + '。面板已保持打开，改完再试一次。', 'error');
  }
}

/**
 * 一键恢复默认设置（A-028-1）
 *
 * 二次确认后才发请求；成功后清掉本地外观缓存并刷新页面，
 * 让恢复后的默认主题/字体重新从后端拉一次。
 */
async function resetSettings() {
  if (!confirm('确定要重置所有设置吗？此操作不可撤销。\n\n主题、字体、语言、LLM 配置都会恢复默认值，已保存的 API Key 会被清除。')) {
    return;
  }

  setSettingsFeedback('');

  try {
    const resp = await fetch('/api/settings/reset', { method: 'POST' });
    let data = null;
    try {
      data = await resp.json();
    } catch (e) {
      data = null;
    }

    if (!resp.ok || !data || data.status !== 'ok') {
      const msg = (data && (data.message || data.error)) || `HTTP ${resp.status}`;
      const errMsg = '重置失败：' + msg;
      setSettingsFeedback(errMsg, 'error');
      if (typeof showToast === 'function') showToast(errMsg, { type: 'error' });
      return;
    }

    if (window.Appearance) await window.Appearance.reset();
    try {
      if (!window.Appearance) localStorage.removeItem('theme');
      localStorage.removeItem('accent');
      localStorage.removeItem('fontSize');
      localStorage.removeItem('fontFamily');
    } catch (e) {
      /* localStorage 不可用时忽略 */
    }

    const okMsg = '已恢复默认设置，页面即将刷新。';
    setSettingsFeedback(okMsg, 'ok');
    if (typeof showToast === 'function') showToast(okMsg);
    location.reload();
  } catch (e) {
    const errMsg = '重置失败：' + (e && e.message ? e.message : e);
    setSettingsFeedback(errMsg, 'error');
    if (typeof showToast === 'function') showToast(errMsg, { type: 'error' });
  }
}

/**
 * 应用主题（对接 A-001-1）
 */
function applyTheme(theme) {
  if (window.Appearance) return window.Appearance.applyAppearance({ theme_mode: theme });
  const html = document.documentElement;
  if (theme === 'system') {
    html.removeAttribute('data-theme');
  } else {
    html.setAttribute('data-theme', theme);
  }
  localStorage.setItem('theme', theme);
}

/**
 * 应用主题色（对接 A-001-2）
 */
function applyAccent(color, options) {
  if (window.Appearance) return window.Appearance.applyAccent(color, options);
  document.documentElement.setAttribute('data-accent', color);
  localStorage.setItem('accent', color);
}

/**
 * 应用字体设置（对接 A-002-1）
 */
function applyFontSettings(size, family) {
  document.documentElement.setAttribute('data-font-size', size);
  document.documentElement.setAttribute('data-font-family', family);
  localStorage.setItem('fontSize', size);
  localStorage.setItem('fontFamily', family);
}

// 点击背景关闭
document.addEventListener('click', (e) => {
  const modal = document.getElementById('settings-modal');
  if (modal && e.target === modal) {
    closeSettings();
  }
});

// 初始化 Tab 切换
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSettingsTabs);
} else {
  initSettingsTabs();
}

// ────────────────────── 设置项实时生效（A-030-1） ──────────────────────

// 哪些设置项可以"改完立刻看到效果"（用于本地即时应用）
const LIVE_APPLIERS = {
  'general.theme': (v) => applyTheme(v),
  'general.accent_color': (v) => applyAccent(v),
  'general.font_size': (v) => applyFontSettings(v, currentFontFamily()),
  'general.font_family': (v) => applyFontSettings(currentFontSize(), v),
};

function currentFontSize() {
  return document.documentElement.getAttribute('data-font-size') || 'medium';
}

function currentFontFamily() {
  return document.documentElement.getAttribute('data-font-family') || 'system';
}

/**
 * 把单个设置项在本地立刻应用（不等后端）
 * @returns {boolean} 是否有对应的高亮/主题类效果
 */
function applySettingLocally(category, key, value) {
  const fn = LIVE_APPLIERS[`${category}.${key}`];
  if (typeof fn === 'function') {
    try {
      fn(value);
      return true;
    } catch (e) {
      console.warn(`[settings] 本地应用 ${category}.${key} 失败:`, e);
    }
  }
  return false;
}

/**
 * 更新单个设置项并实时生效（A-030-1）
 *
 * 流程：本地先应用（用户立刻看到变化）→ PUT 到后端 → 后端返回规范化后的值再校正一次。
 * 后端失败时回滚为原值并提示。
 *
 * @param {string} category  'general' | 'llm'
 * @param {string} key       字段名
 * @param {*}      value     新值
 * @returns {Promise<{ok: boolean, value?: *, error?: string}>}
 */
async function updateSetting(category, key, value) {
  const previous = readSettingFromUI(category, key);

  applySettingLocally(category, key, value);

  try {
    const resp = await fetch(`/api/settings/${encodeURIComponent(category)}/${encodeURIComponent(key)}`, {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ value }),
    });

    let data = null;
    try {
      data = await resp.json();
    } catch (e) {
      data = null;
    }

    if (!resp.ok || !data || data.status !== 'ok') {
      const msg = (data && (data.error || data.message)) || `HTTP ${resp.status}`;
      // 回滚本地效果
      if (previous !== undefined && previous !== null) {
        applySettingLocally(category, key, previous);
      }
      if (typeof showToast === 'function') {
        showToast(`保存失败：${msg}`);
      } else {
        console.warn(`[settings] ${category}.${key} 保存失败:`, msg);
      }
      return { ok: false, error: msg };
    }

    // 后端可能做过类型纠正（如 "0.7" → 0.7），用返回值再校正一次
    if (data.value !== undefined && data.value !== value) {
      applySettingLocally(category, key, data.value);
    }

    return { ok: true, value: data.value, changed: data.changed !== false };
  } catch (e) {
    if (previous !== undefined && previous !== null) {
      applySettingLocally(category, key, previous);
    }
    const msg = (e && e.message) ? e.message : String(e);
    if (typeof showToast === 'function') {
      showToast(`保存失败：${msg}`);
    }
    return { ok: false, error: msg };
  }
}

/**
 * 从设置面板 UI 里读回某个项当前的值（回滚用）
 */
function readSettingFromUI(category, key) {
  const map = {
    'general.auto_check_update': () => document.getElementById('settings-auto-update')?.checked,
    'general.auto_find_free_port': () => document.getElementById('settings-auto-free-port')?.checked,
    'general.server_port': () => {
      const v = Number(document.getElementById('settings-server-port')?.value);
      return Number.isInteger(v) ? v : undefined;
    },
    'general.theme': () => document.querySelector('input[name="settings-theme"]:checked')?.value,
    'general.accent_color': () => document.getElementById('settings-accent')?.value,
    'general.font_size': () => document.getElementById('settings-font-size')?.value,
    'general.font_family': () => document.getElementById('settings-font-family')?.value,
  };
  const fn = map[`${category}.${key}`];
  try {
    return fn ? fn() : undefined;
  } catch (e) {
    return undefined;
  }
}

/**
 * 把"外观类"设置项绑成改动即生效（A-030-1）
 *
 * 外观项（主题/主题色/字号/字体）不需要用户点"保存"——改完立刻应用并落盘。
 * LLM 等需要整体校验的项仍然走 saveSettings()。
 *
 * 同样用事件委托：这些控件在装配完成前都不存在。
 */
function setServerPortStatus(message, state = '') {
  const box = document.getElementById('settings-server-port-status');
  if (!box) return;
  box.textContent = message || '';
  if (box.dataset) box.dataset.state = message ? state : '';
}

async function saveServerPortSetting() {
  const input = document.getElementById('settings-server-port');
  if (!input) return false;
  const raw = String(input.value || '').trim();
  if (!/^\d+$/.test(raw)) {
    setServerPortStatus('请输入 1–65535 之间的整数端口', 'error');
    return false;
  }
  const port = Number(raw);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    setServerPortStatus('端口必须在 1–65535 之间', 'error');
    return false;
  }
  const res = await updateSetting('general', 'server_port', port);
  if (res && res.ok) {
    input.value = String(res.value ?? port);
    setServerPortStatus(`已保存本地端口 ${res.value ?? port}，重启应用后生效`, 'ok');
    return true;
  }
  setServerPortStatus(`保存失败：${(res && res.error) || '请重试'}`, 'error');
  return false;
}

async function findFreeServerPort() {
  const input = document.getElementById('settings-server-port');
  const btn = document.getElementById('btn-find-free-port');
  const raw = Number(String(input?.value || '').trim());
  const preferred = Number.isInteger(raw) && raw >= 1 && raw <= 65535 ? raw : 7860;
  if (btn) btn.disabled = true;
  setServerPortStatus('正在探测空闲端口…');
  try {
    const resp = await fetch(`/api/settings/server-port/free?preferred=${encodeURIComponent(String(preferred))}`);
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data || data.status !== 'ok' || !Number.isInteger(data.port)) {
      throw new Error((data && (data.detail || data.error)) || `HTTP ${resp.status}`);
    }
    if (input) input.value = String(data.port);
    const note = data.preferred_available
      ? `端口 ${data.port} 当前空闲，可点击「保存端口」应用`
      : `端口 ${data.preferred} 已被占用，已找到空闲端口 ${data.port}，点击「保存端口」应用`;
    setServerPortStatus(note, 'ok');
    return data.port;
  } catch (e) {
    setServerPortStatus(`探测空闲端口失败：${(e && e.message) || e}`, 'error');
    return null;
  } finally {
    if (btn) btn.disabled = false;
  }
}

let _realtimeBound = false;

function initRealtimeSettings() {
  if (_realtimeBound) return;
  _realtimeBound = true;

  const SELECT_MAP = {
    'settings-accent': 'accent_color',
    'settings-font-size': 'font_size',
    'settings-font-family': 'font_family',
  };

  document.addEventListener('change', (e) => {
    const el = e.target;
    if (!el) return;

    if (el.id === 'settings-auto-update' || el.id === 'about-auto-update') {
      if (typeof setAutoUpdateEnabled === 'function') setAutoUpdateEnabled(el.checked);
      else updateSetting('general', 'auto_check_update', el.checked);
      return;
    }
    if (el.id === 'settings-auto-free-port') {
      const next = !!el.checked;
      el.setAttribute('aria-checked', String(next));
      updateSetting('general', 'auto_find_free_port', next).then((res) => {
        if (!res || !res.ok) {
          el.checked = !next;
          el.setAttribute('aria-checked', String(!next));
          setServerPortStatus(`开关保存失败：${(res && res.error) || '请重试'}`, 'error');
        } else {
          setServerPortStatus(next ? '已开启：端口被占用时启动将自动寻找空闲端口' : '已关闭：启动将固定使用上方设置的端口', 'ok');
        }
      });
      return;
    }
    if (el.name === 'settings-send-during-stream' && el.checked) {
      const next = el.value === 'steer' ? 'steer' : 'queue';
      updateSetting('general', 'chat_send_during_stream', next);
      window.Chat?.setSendDuringStreamMode?.(next, { persist: false });
      return;
    }
    // 主题单选
    if (el.name === 'settings-theme' && el.checked) {
      if (window.Appearance) applyTheme(el.value);
      else updateSetting('general', 'theme', el.value);
      return;
    }

    // 下拉类
    const key = el.id ? SELECT_MAP[el.id] : null;
    if (key === 'accent_color' && window.Appearance) {
      applyAccent(el.value, { explicit: true });
      return;
    }
    if (key) updateSetting('general', key, el.value);
  });

  document.addEventListener('click', (e) => {
    const btn = e.target && e.target.closest && e.target.closest('#btn-save-server-port, #btn-find-free-port');
    if (!btn) return;
    if (btn.id === 'btn-save-server-port') {
      void saveServerPortSetting();
    } else if (btn.id === 'btn-find-free-port') {
      void findFreeServerPort();
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target && e.target.id === 'settings-server-port') {
      e.preventDefault();
      void saveServerPortSetting();
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initRealtimeSettings);
} else {
  initRealtimeSettings();
}

// ────────────────────── LLM 提供方切换 ──────────────────────
//
// 后端（config.LLMSettings.provider + chat.build_llm_client）本来就支持
// ollama / openai / anthropic 三种通道，这里只是把它暴露到设置面板：
//   读：GET /settings 的扁平 settings.provider → 分段按钮 + 字段显隐
//   存：POST /settings 的 payload.provider（与其它设置项同一次保存）
//   生效：保存后聊天通道按 provider 走 _normalize_base_url 分支
//
// 连通性不自己猜，一律读后端 /api/llm/status 的真实探测结果。

const LLM_CLI_PROVIDERS = ['claude_code', 'minimax_code', 'codex_cli', 'antigravity_cli', 'pi_cli', 'hermes_cli'];
const LLM_CLI_DISCOVERY_PROVIDERS = ['antigravity_cli', 'minimax_code', 'pi_cli', 'hermes_cli'];
const LLM_PROVIDERS = [...LLM_CLI_PROVIDERS, 'ollama', 'llama_cpp', 'openai', 'anthropic'];
const LLM_CLOUD_PROVIDERS = ['llama_cpp', 'openai', 'anthropic'];
const LLM_PROVIDER_LABEL = {
  claude_code: 'Claude Code（本机 Agent）',
  minimax_code: 'mcode CLI（MiniMax 本机 Agent）',
  codex_cli: 'Codex CLI（本机 codex）',
  antigravity_cli: 'Antigravity CLI（本机 agy）',
  pi_cli: 'Pi Agent（本机 pi）',
  hermes_cli: 'Hermes Agent（本机 hermes）',
  ollama: '本地 ollama',
  llama_cpp: '服务器 llama.cpp',
  openai: 'OpenAI 兼容 API',
  anthropic: 'Anthropic',
};
const LLM_CLI_PRESET = {
  claude_code: {
    title: 'Claude Code（本机 CLI Agent）',
    note: '调用本机已登录的 claude -p，无需填写 Base URL 或 API Key，直接驱动对话、论文对比、组会 PPT 与课题验证。',
  },
  minimax_code: {
    title: 'mcode CLI（MiniMax 本机 CLI Agent）',
    note: '调用本机已登录的 mcode exec，无需填写 Base URL 或 API Key，直接驱动对话、论文对比、组会 PPT 与课题验证。',
  },
  codex_cli: {
    title: 'Codex CLI（本机 codex）',
    note: '直接复用本机已登录的 codex CLI（Codex App Server），无需填写 Base URL 或 API Key；如本机尚未登录，也可直接在下方完成授权。',
  },
  antigravity_cli: {
    title: 'Antigravity CLI（本机 agy）',
    note: '调用本机已登录的 Antigravity CLI（agy），免 API Key 直接使用 Gemini 4 / Claude 5.5 等账号可用模型。',
  },
  pi_cli: {
    title: 'Pi Agent（本机 pi）',
    note: '调用本机已配置的 Pi Agent（pi），可从 pi --list-models 的结果中选择模型或手动填写。',
  },
  hermes_cli: {
    title: 'Hermes Agent（本机 hermes）',
    note: '调用本机已配置的 Hermes Agent（hermes），可选择检测到的模型或手动填写。',
  },
};
// 云端两组字段（Base URL / API Key / 模型）共用同一份配置，只换标题与示例
const LLM_CLOUD_PRESET = {
  llama_cpp: {title:'服务器 llama.cpp',note:'用于明确部署的 llama.cpp 服务，推理开关按其模板协议发送。API Key 可留空；模型是否支持推理仍需服务端确认。',urlPlaceholder:'http://服务器地址:端口/v1',modelPlaceholder:'服务端模型名',modelHint:'使用服务端 /v1/models 返回的模型名；不在本机启动模型。'},
  openai: {
    title: 'OpenAI 兼容 API（云端）',
    note: '适用于 OpenAI 官方、以及任何兼容 /v1/chat/completions 的第三方服务（DeepSeek、硅基流动、vLLM 自建等）。',
    urlPlaceholder: 'https://api.openai.com/v1',
    modelPlaceholder: 'gpt-4o',
    modelHint: '例如 gpt-4o、deepseek-chat。',
  },
  anthropic: {
    title: 'Anthropic（云端）',
    note: '走 Anthropic 原生协议（POST {Base URL}/v1/messages + x-api-key 认证头），'
      + 'Claude 及提供该协议的网关都适用。Base URL 填到协议前缀这一层即可，'
      + '例如 https://api.anthropic.com 或 https://api.minimaxi.com/anthropic —— '
      + '不要自己加 /v1 或 /v1/messages。若你的网关只提供 OpenAI 兼容端点，请改选上面的「OpenAI 兼容 API」。',
    urlPlaceholder: 'https://api.anthropic.com',
    modelPlaceholder: 'claude-sonnet-4-5',
    modelHint: '例如 claude-sonnet-4-5、claude-opus-4-1。',
  },
};

let _llmProvider = 'ollama';       // 当前选中的 provider（保存时写进 payload）
let _llmKeyConfigured = false;    // 后端是否已存有 llm_api_key（只记有无，不留明文）
let _llmKeyCleared = false;       // 用户是否点了「清除已保存的 Key」
let _llmTypedKeyScope = '';       // 未保存 Key 的提供方与 Base URL
let _llmSavedProvider = '';
let _llmSavedBaseUrl = '';
let _llmStatusReadError = '';
let _llmStatusCache = null;       // /api/llm/status 的原始返回
let _llmStatusPending = false;    // 探测是否在飞（避免重复请求）
let _llmProviderBound = false;    // 事件绑定幂等标记

const API_PRESETS = {
  openai_official: { label: 'OpenAI API', provider: 'openai', base_url: 'https://api.openai.com/v1', model: 'gpt-5.4-mini',
    auth_note: '填写 OpenAI API Key，API 用量独立于 ChatGPT 订阅计费。' },
  deepseek: { label: 'DeepSeek', provider: 'openai', base_url: 'https://api.deepseek.com', model: 'deepseek-flash',
    auth_note: '填写 DeepSeek API Key，直连 DeepSeek 的 OpenAI 兼容端点。' },
  minimax_api: { label: 'MiniMax API', provider: 'openai', base_url: 'https://api.minimax.io/v1', model: 'MiniMax-M3.1-Flash',
    auth_note: '填写 MiniMax API Key，直连 MiniMax 的 OpenAI 兼容端点。' },
  anthropic: { label: 'Anthropic', provider: 'anthropic', base_url: 'https://api.anthropic.com', model: 'claude-sonnet-5-5',
    auth_note: '填写 Anthropic Console API Key，直连 Claude Messages API。' },
  gemini_compat: { label: 'Gemini', provider: 'openai', base_url: 'https://generativelanguage.googleapis.com/v1beta/openai', model: 'gemini-4-hydrogen',
    auth_note: '填写 Google AI Studio 的 Gemini API Key，连接 Google 的 OpenAI 兼容端点。' },
  openrouter: { label: 'OpenRouter', provider: 'openai', base_url: 'https://openrouter.ai/api/v1', model: 'openrouter/auto',
    auth_note: '填写 OpenRouter API Key，由 OpenRouter 将请求路由到模型厂商。' },
};
const OPENAI_AUTH_API = '/api/auth/openai';
const OPENAI_AUTH_POLL_MS = 1500;
let _apiPresetsLoaded = false;
let _llmSettingsSection = '';
let _llmSettingsObservedModal = null;
let _cliModelsVersion = 0;
let _cliModelsProvider = '';
const _cliModelsByProvider = Object.create(null);
let _detectedCliAgents = null; // { [provider]: { installed: boolean, binary: string } } | null
let _cliScanPending = false;
let _openAIAccount = null;
let _openAIStatusVersion = 0;
let _openAIStatusError = '';
let _openAIFeedback = '';
let _openAILogin = null;
let _openAIActionPending = false;
let _openAIPollTimer = null;
let _openAIPollRequest = null;

function httpsSettingsUrl(value) {
  if (typeof value !== 'string' || !/^https:\/\//i.test(value.trim())) return '';
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && url.hostname && !url.username && !url.password ? value.trim() : '';
  } catch (_) { return ''; }
}

function syncAPIPresetUI() {
  const panel = document.getElementById('settings-api-presets');
  if (!panel || !['openai', 'anthropic'].includes(_llmProvider)) return;
  const url = document.getElementById('settings-llm-url')?.value.trim();
  const model = document.getElementById('settings-llm-model')?.value.trim();
  let selected;
  panel.querySelectorAll('[data-api-preset]').forEach(button => {
    const preset = API_PRESETS[button.dataset.apiPreset];
    const active = preset.provider === _llmProvider && preset.base_url === url && preset.model === model;
    button.setAttribute('aria-pressed', String(active));
    if (active) selected = preset;
  });
  const note = document.getElementById('settings-api-preset-note');
  const text = selected ? `已选用 ${selected.label} 预设。${selected.auth_note}` : '选择厂商可填入接口地址和推荐模型。';
  if (note.textContent !== text) note.textContent = text;
}

async function loadAPIPresets() {
  if (_apiPresetsLoaded) return;
  _apiPresetsLoaded = true;
  try {
    const response = await fetch('/api/llm/presets');
    const data = await response.json();
    if (!response.ok || data.status !== 'ok' || !Array.isArray(data.presets)) return;
    for (const [id, fallback] of Object.entries(API_PRESETS)) {
      const preset = data.presets.find(item => item && (item.id === id || item.label === fallback.label));
      const url = httpsSettingsUrl(preset?.base_url);
      if (!url || !['openai', 'anthropic'].includes(preset.provider) || typeof preset.model !== 'string' || !preset.model.trim()) continue;
      API_PRESETS[id] = { ...fallback, provider: preset.provider, base_url: url, model: preset.model.trim(),
        auth_note: typeof preset.auth_note === 'string' && preset.auth_note.trim() ? preset.auth_note : fallback.auth_note };
    }
    syncAPIPresetUI();
  } catch (_) { /* 接口不可用时沿用随应用发布的厂商预设。 */ }
}

function applyAPIPreset(id) {
  if (!Object.hasOwn(API_PRESETS, id)) return;
  const preset = API_PRESETS[id];
  const urlInput = document.getElementById('settings-llm-url');
  if (preset.provider !== _llmProvider || normalizeLLMBaseUrl(preset.base_url) !== normalizeLLMBaseUrl(urlInput.value)) {
    const keyInput = document.getElementById('settings-llm-key');
    if (keyInput) keyInput.value = '';
    _llmTypedKeyScope = '';
  }
  _llmProvider = preset.provider;
  urlInput.value = preset.base_url;
  document.getElementById('settings-llm-model').value = preset.model;
  _llmKeyCleared = false;
  syncLLMProviderUI();
  renderLLMStatus();
}

function renderOpenAIAuth() {
  const card = document.getElementById('settings-openai-auth-card');
  if (!card) return;
  const signedIn = _openAIAccount?.signed_in === true;
  const missing = _openAIAccount?.installed === false;
  const plan = String(_openAIAccount?.plan_type || '').replace(/^./, c => c.toUpperCase());
  const email = _openAIAccount?.email;
  const account = _openAIAccount?.auth_type === 'chatgpt' ? ['ChatGPT', plan].filter(Boolean).join(' ') + ' 账号' : 'OpenAI 账号';
  card.dataset.state = _openAIStatusError ? 'error' : missing ? 'missing' : signedIn ? 'signed-in' : 'idle';
  const status = document.getElementById('settings-openai-auth-status');
  const statusText = _openAIStatusError ||
    (missing ? '未安装 Codex，请安装后刷新状态。'
      : signedIn ? `已通过 ${account}登录${email ? `（${email}）` : ''}`
      : _openAIAccount ? '未登录。请使用 OpenAI 账号授权。' : '正在读取账号状态…');
  if (status.textContent !== statusText) status.textContent = statusText;

  const modelList = document.getElementById('settings-openai-auth-models');
  const models = signedIn && Array.isArray(_openAIAccount.models)
    ? [...new Set(_openAIAccount.models.filter(model => typeof model === 'string' && model.trim()))] : [];
  const modelNames = JSON.stringify(models);
  if (modelNames !== modelList.dataset.models) {
    modelList.dataset.models = modelNames;
    modelList.textContent = '';
    for (const model of models) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'llm-chip';
      button.dataset.openaiModel = model;
      button.textContent = model;
      modelList.appendChild(button);
    }
  }
  modelList.parentElement.hidden = !models.length;

  const login = _openAILogin;
  const instructions = document.getElementById('settings-openai-auth-instructions');
  const link = document.getElementById('settings-openai-auth-link');
  const code = document.getElementById('settings-openai-auth-code');
  instructions.hidden = !login?.url && !login?.code;
  link.hidden = !login?.url;
  if (login?.url) link.setAttribute('href', login.url);
  else link.removeAttribute('href');
  if (link.textContent !== (login?.url || '')) link.textContent = login?.url || '';
  code.hidden = !login?.code;
  const codeValue = code.querySelector('code');
  if (codeValue.textContent !== (login?.code || '')) codeValue.textContent = login?.code || '';
  const feedback = document.getElementById('settings-openai-auth-feedback');
  if (feedback.textContent !== _openAIFeedback) feedback.textContent = _openAIFeedback;
  feedback.hidden = !_openAIFeedback;
  const hidden = { 'login-browser': !!login || signedIn || missing, 'login-device': login?.mode === 'device_code' || signedIn || missing,
    cancel: !login, logout: !signedIn || !!login, refresh: false, copy: !login?.url };
  card.querySelectorAll('[data-openai-auth]').forEach(button => {
    const action = button.dataset.openaiAuth;
    button.hidden = hidden[action];
    button.disabled = _openAIActionPending;
    if (action === 'login-device') {
      const label = login ? '改用设备码登录' : '设备码登录';
      if (button.textContent !== label) button.textContent = label;
    }
  });
}

async function openAIAuthRequest(path, body, signal) {
  const response = await fetch(OPENAI_AUTH_API + path, body === undefined ? { signal } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if ((!response.ok && !(response.status === 404 && data?.status === 'not_found')) || !data) {
    throw new Error(data?.error || data?.message || data?.detail || '无法连接 OpenAI 账号服务');
  }
  return data;
}

async function refreshOpenAIAuth(force = false) {
  const version = ++_openAIStatusVersion;
  _openAIStatusError = '';
  renderOpenAIAuth();
  try {
    const data = await openAIAuthRequest(force ? '/status?refresh=1' : '/status');
    if (version !== _openAIStatusVersion) return;
    if (data.status !== 'ok' && !(data.status === 'unavailable' && data.installed === false)) {
      throw new Error(data.message || data.error || '状态不可用');
    }
    _openAIAccount = data;
  } catch (error) {
    if (version !== _openAIStatusVersion) return;
    _openAIStatusError = `无法读取 OpenAI 账号状态。 ${error.message}`;
  }
  renderOpenAIAuth();
}

function stopOpenAIAuthPolling() {
  if (_openAIPollTimer !== null) clearTimeout(_openAIPollTimer);
  _openAIPollTimer = null;
  _openAIPollRequest?.abort();
  _openAIPollRequest = null;
}

function scheduleOpenAIAuthPoll() {
  if (_llmSettingsSection !== 'auth' || !_openAILogin || _openAIActionPending || _openAIPollRequest || _openAIPollTimer !== null) return;
  _openAIPollTimer = setTimeout(pollOpenAIAuth, OPENAI_AUTH_POLL_MS);
}

async function pollOpenAIAuth() {
  _openAIPollTimer = null;
  const login = _openAILogin;
  if (!login || _llmSettingsSection !== 'auth') return;
  const request = new AbortController();
  _openAIPollRequest = request;
  try {
    const data = await openAIAuthRequest(`/login/poll/${encodeURIComponent(login.id)}`, undefined, request.signal);
    if (request.signal.aborted) return;
    if (data.status === 'pending') _openAIFeedback = login.hint;
    else {
      _openAILogin = null;
      if (data.status === 'completed') {
        _openAIFeedback = '授权完成。';
        await refreshOpenAIAuth(true);
      } else if (data.status === 'cancelled') _openAIFeedback = '登录已取消。';
      else _openAIFeedback = data.error || (data.status === 'not_found' ? '登录请求已失效，请重新发起。' : '登录未完成，请重试。');
    }
  } catch (error) {
    if (request.signal.aborted) return;
    _openAIFeedback = `暂时无法确认登录结果，将继续重试。 ${error.message}`;
  } finally {
    if (_openAIPollRequest === request) {
      _openAIPollRequest = null;
      renderOpenAIAuth();
      scheduleOpenAIAuthPoll();
    }
  }
}

async function handleOpenAIAuthAction(action) {
  if (_llmSettingsSection !== 'auth' || _openAIActionPending) return;
  if (action === 'refresh') return refreshOpenAIAuth(true);
  if (action === 'copy') {
    const login = _openAILogin;
    if (!login?.url) return;
    let text;
    try {
      await navigator.clipboard.writeText(login.url);
      text = '链接已复制。';
    } catch (_) {
      text = '可选中上方链接文字后手动复制。';
    }
    if (_openAILogin === login) {
      _openAIFeedback = text;
      renderOpenAIAuth();
    }
    return;
  }

  _openAIActionPending = true;
  stopOpenAIAuthPolling();
  renderOpenAIAuth();
  try {
    if (_openAILogin && (action === 'cancel' || action === 'login-device')) {
      const data = await openAIAuthRequest('/login/cancel', { login_id: _openAILogin.id });
      if (!['ok', 'cancelled', 'completed', 'not_found', 'failed'].includes(data.status)) {
        throw new Error(data.error || data.message || '无法确认登录已取消');
      }
      _openAILogin = null;
      if (data.status === 'completed') {
        _openAIFeedback = '授权已完成。';
        return await refreshOpenAIAuth(true);
      }
      _openAIFeedback = ['ok', 'cancelled'].includes(data.status) ? '登录已取消。' : '登录请求已结束。';
    }
    if (action === 'login-browser' || action === 'login-device') {
      const mode = action === 'login-device' ? 'device_code' : 'browser';
      const data = await openAIAuthRequest('/login/start', { mode });
      if (data.status !== 'ok' || !data.login_id) throw new Error(data.error || data.message || '无法发起登录');
      const device = data.type === 'chatgptDeviceCode' || mode === 'device_code';
      const url = httpsSettingsUrl(device ? data.verification_url : data.auth_url);
      const hint = !url ? '登录服务未返回有效的 HTTPS 链接。请取消后重试。'
        : device ? '在浏览器中输入设备码，完成后将自动刷新。' : '请在浏览器中完成授权。等待登录结果…';
      _openAILogin = { id: data.login_id, mode: device ? 'device_code' : 'browser', url,
        code: device && typeof data.user_code === 'string' ? data.user_code : '', hint };
      _openAIFeedback = hint;
      if (url && !device && _llmSettingsSection === 'auth') {
        try { window.open(url, '_blank', 'noopener,noreferrer'); } catch (_) { /* 卡片仍提供链接。 */ }
      }
    } else if (action === 'logout') {
      const data = await openAIAuthRequest('/logout', {});
      if (data.status !== 'ok' || data.signed_in !== false) throw new Error(data.error || data.message || '无法确认退出登录');
      ++_openAIStatusVersion;
      _openAIStatusError = '';
      _openAIAccount = { installed: true, signed_in: false };
      _openAIFeedback = '已退出 OpenAI 账号。';
    }
  } catch (error) {
    _openAIFeedback = error.message;
  } finally {
    _openAIActionPending = false;
    renderOpenAIAuth();
    scheduleOpenAIAuthPoll();
  }
}

function renderCliModelPicker() {
  const picker = document.getElementById('settings-cli-model-picker');
  const chips = document.getElementById('settings-cli-model-chips');
  if (!picker || !chips) return;

  const input = document.getElementById('settings-cli-model');
  const selected = input ? input.value.trim() : '';
  const clearBtn = document.getElementById('settings-cli-model-clear');
  if (clearBtn) clearBtn.classList.toggle('llm-hidden', !selected);

  const models = LLM_CLI_DISCOVERY_PROVIDERS.includes(_llmProvider)
    ? _cliModelsByProvider[_llmProvider] || [] : [];
  const names = [...new Set(models.filter(name => typeof name === 'string')
    .map(name => name.trim()).filter(name => name && !name.endsWith('(本地默认)')))];
  picker.hidden = !input || names.length === 0;
  if (picker.hidden) {
    chips.textContent = '';
    return;
  }

  // 编辑或选择模型时复用按钮，保留键盘焦点。
  if (chips.children.length !== names.length ||
      names.some((name, index) => chips.children[index].textContent !== name)) {
    chips.textContent = '';
    for (const name of names) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'llm-chip';
      button.textContent = name;
      button.addEventListener('click', () => {
        input.value = name;
        renderCliModelPicker();
      });
      chips.appendChild(button);
    }
  }
  for (const button of chips.children) {
    button.setAttribute('aria-pressed', String(button.textContent === selected));
  }
}

function applyDetectedCliAgents(agents) {
  if (!Array.isArray(agents)) return;
  const valid = agents.filter(entry => entry && typeof entry.provider === 'string' && typeof entry.installed === 'boolean');
  if (!valid.length) return;
  const next = { ...(_detectedCliAgents || {}) };
  for (const entry of valid) {
    next[entry.provider] = {
      installed: entry.installed,
      binary: typeof entry.binary === 'string' ? entry.binary : '',
    };
  }
  _detectedCliAgents = next;
  syncCliProviderVisibility();
}

function syncCliProviderVisibility() {
  const picker = document.getElementById('settings-provider-picker');
  if (!picker) return;
  const grid = document.getElementById('settings-cli-provider-grid');
  const summaryEl = document.getElementById('settings-cli-scan-summary');
  const emptyEl = document.getElementById('settings-cli-scan-empty');
  const buttons = Array.from(picker.querySelectorAll('.provider-seg[data-provider]'));

  if (!_detectedCliAgents) {
    if (grid) grid.hidden = false;
    for (const btn of buttons) {
      if (LLM_CLI_PROVIDERS.includes(btn.dataset.provider)) btn.hidden = false;
    }
    if (summaryEl) summaryEl.textContent = '';
    if (emptyEl) emptyEl.hidden = true;
    return;
  }

  let installedCount = 0;
  let visibleCount = 0;
  for (const btn of buttons) {
    const provider = btn.dataset.provider;
    if (!LLM_CLI_PROVIDERS.includes(provider)) continue;
    const info = _detectedCliAgents[provider];
    if (!info) continue;
    if (info.installed) installedCount += 1;
    btn.dataset.cliInstalled = info.installed ? 'true' : 'false';
    btn.hidden = !info.installed && provider !== _llmProvider;
    if (!btn.hidden) visibleCount += 1;
    const binLabel = info.binary || provider;
    btn.title = info.installed
      ? `本机已安装（${binLabel}）· 免 API Key`
      : `本机未检测到 ${binLabel}`;
  }

  if (grid) grid.hidden = visibleCount === 0;
  if (summaryEl) {
    summaryEl.textContent = installedCount > 0 ? `已检测到 ${installedCount} 个本机 CLI` : '未检测到本机 CLI';
  }
  if (emptyEl) emptyEl.hidden = installedCount > 0;
}

async function scanLocalCliAgents() {
  if (_cliScanPending || typeof fetch !== 'function') return;
  _cliScanPending = true;
  const btn = document.getElementById('settings-cli-rescan');
  const summaryEl = document.getElementById('settings-cli-scan-summary');
  if (btn) { btn.disabled = true; btn.textContent = '扫描中…'; }
  try {
    const response = await fetch('/api/cli-agents/status');
    if (response.ok === false) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (Array.isArray(data?.agents)) {
      for (const entry of data.agents) {
        if (entry && typeof entry.provider === 'string' && Array.isArray(entry.model_names)) {
          _cliModelsByProvider[entry.provider] = entry.model_names;
        }
      }
      applyDetectedCliAgents(data.agents);
      renderCliModelPicker();
    }
  } catch (_) {
    if (summaryEl) summaryEl.textContent = '扫描失败，请稍后重试';
  } finally {
    _cliScanPending = false;
    if (btn) { btn.disabled = false; btn.textContent = '重新扫描'; }
  }
}

async function loadCliModels(provider) {
  if (typeof fetch !== 'function') return;
  const ver = ++_cliModelsVersion;
  try {
    const response = await fetch('/api/cli-agents/status');
    if (response.ok === false) return;
    const data = await response.json();
    if (ver !== _cliModelsVersion || provider !== _cliModelsProvider || !Array.isArray(data?.agents)) return;
    for (const entry of data.agents) {
      if (entry && typeof entry.provider === 'string' && Array.isArray(entry.model_names)) {
        _cliModelsByProvider[entry.provider] = entry.model_names;
      }
    }
    applyDetectedCliAgents(data.agents);
    renderCliModelPicker();
  } catch (_) { /* 模型清单不可用时仍可手动填写覆写。 */ }
}

function syncLLMSettingsSection() {
  syncSettingsFooter();
  const modal = document.getElementById('settings-modal');
  const panel = document.getElementById('tab-llm');
  if (modal && panel && modal !== _llmSettingsObservedModal && typeof MutationObserver !== 'undefined') {
    _llmSettingsObservedModal = modal;
    const observer = new MutationObserver(syncLLMSettingsSection);
    observer.observe(modal, { attributes: true, attributeFilter: ['class'] });
    // 搜索设置也会切换面板或隐藏所有面板。
    observer.observe(panel, { attributes: true, attributeFilter: ['class', 'style'] });
    const webSearchPanel = document.getElementById('tab-web-search');
    if (webSearchPanel) {
      observer.observe(webSearchPanel, { attributes: true, attributeFilter: ['class', 'style'] });
    }
  }
  const visible = modal?.classList.contains('open') && panel?.classList.contains('active') && panel.style.display !== 'none';
  const section = visible && _llmProvider === 'codex_cli' ? 'auth'
    : visible && ['openai', 'anthropic'].includes(_llmProvider) ? 'presets'
    : visible && LLM_CLI_DISCOVERY_PROVIDERS.includes(_llmProvider) ? 'cli:' + _llmProvider : '';
  if (section === _llmSettingsSection) return;
  _llmSettingsSection = section;
  if (_cliModelsProvider) ++_cliModelsVersion;
  _cliModelsProvider = section.startsWith('cli:') ? _llmProvider : '';
  if (_cliModelsProvider) loadCliModels(_llmProvider);
  if (section === 'auth') {
    refreshOpenAIAuth();
    scheduleOpenAIAuthPoll();
  } else {
    stopOpenAIAuthPolling();
    if (section === 'presets') loadAPIPresets();
  }
}

/** 兜底成合法 provider 值 */
function normalizeLLMProvider(value) {
  const v = String(value || '').trim().toLowerCase();
  return LLM_PROVIDERS.indexOf(v) >= 0 ? v : 'ollama';
}

/** 某个元素属于哪些 provider（读 data-llm-provider，逗号分隔） */
function llmProviderScope(el) {
  return String(el.dataset.llmProvider || '').split(',').map(s => s.trim()).filter(Boolean);
}

/**
 * 把当前 provider 同步到界面：分段按钮高亮 + 字段显隐 + 提示文案
 */
function syncLLMProviderUI() {
  const budgetRow = document.getElementById('settings-paper-budget-row');
  if (budgetRow) budgetRow.style.display = _llmProvider === 'llama_cpp' ? '' : 'none';
  const provider = _llmProvider;

  // 分段按钮
  document.querySelectorAll('.provider-picker .provider-seg').forEach(btn => {
    const on = btn.dataset.provider === provider;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-checked', on ? 'true' : 'false');
  });

  // 字段显隐
  document.querySelectorAll('[data-llm-provider]').forEach(el => {
    const scope = llmProviderScope(el);
    el.classList.toggle('llm-hidden', scope.length > 0 && scope.indexOf(provider) < 0);
  });

  // CLI Agent 组的标题 / 说明随 provider 变
  if (LLM_CLI_PROVIDERS.indexOf(provider) >= 0) {
    const preset = LLM_CLI_PRESET[provider];
    const titleEl = document.getElementById('settings-cli-title');
    if (titleEl && preset) titleEl.textContent = preset.title;
    const noteEl = document.getElementById('settings-cli-note');
    if (noteEl && preset) noteEl.textContent = preset.note;
  }

  // 云端组的标题 / 示例随 provider 变
  if (LLM_CLOUD_PROVIDERS.indexOf(provider) >= 0) {
    const preset = LLM_CLOUD_PRESET[provider];
    const titleEl = document.getElementById('settings-cloud-title');
    if (titleEl) titleEl.textContent = preset.title;
    const noteEl = document.getElementById('settings-cloud-note');
    if (noteEl) noteEl.textContent = `${preset.note}${provider==='llama_cpp'?' Base URL 与模型必填。':' 三项都必填。'}`;
    const urlEl = document.getElementById('settings-llm-url');
    if (urlEl) urlEl.placeholder = preset.urlPlaceholder;
    const modelEl = document.getElementById('settings-llm-model');
    if (modelEl) {
      modelEl.placeholder = preset.modelPlaceholder;
    }
    const modelRow = modelEl ? modelEl.closest('.setting-row') : null;
    const oldHint = modelRow ? modelRow.querySelector('.field-hint.model-hint') : null;
    if (oldHint) oldHint.remove();
    if (modelRow) {
      const hint = document.createElement('div');
      hint.className = 'field-hint model-hint';
      hint.textContent = preset.modelHint;
      modelRow.appendChild(hint);
    }
  }

  syncLLMKeyState();

  // 顶部提示：先讲清"保存才生效 + 必填项"，避免用户点了没反应
  const hintEl = document.getElementById('settings-provider-hint');
  if (hintEl) {
    const missing = llmMissingFields(provider);
    hintEl.classList.toggle('is-warn', missing.length > 0);
    hintEl.textContent = missing.length
      ? `切换后点底部「保存」生效。当前还差：${missing.join('；')}`
      : `当前使用「${LLM_PROVIDER_LABEL[provider]}」，点底部「保存」生效。连接状态探测的是已保存的配置。`;
  }
  syncAPIPresetUI();
  renderCliModelPicker();
  syncCliProviderVisibility();
  syncLLMSettingsSection();
}

function normalizeLLMBaseUrl(url) {
  return String(url || '').trim().replace(/\/+$/, '');
}

function clearUnsavedLLMKeyIfOriginChanged() {
  const keyInput = document.getElementById('settings-llm-key');
  const scope = `${_llmProvider}|${normalizeLLMBaseUrl(document.getElementById('settings-llm-url')?.value)}`;
  if (!keyInput?.value || !_llmTypedKeyScope || _llmTypedKeyScope === scope) return;
  if (_llmTypedKeyScope === `${_llmProvider}|`) {
    // 同一提供方下首次补填 Base URL 时，将新密钥绑定到该地址。
    _llmTypedKeyScope = scope;
    return;
  }
  keyInput.value = '';
  _llmTypedKeyScope = '';
}

function isSavedLLMKeyReusable(provider = _llmProvider) {
  return _llmKeyConfigured && !_llmKeyCleared && provider === _llmSavedProvider
    && normalizeLLMBaseUrl(document.getElementById('settings-llm-url')?.value) === normalizeLLMBaseUrl(_llmSavedBaseUrl);
}

function readTypedLLMKey() {
  const key = (document.getElementById('settings-llm-key')?.value || '').trim();
  return key === '***' || key === '__SAVED__' ? '' : key;
}

/** API Key 输入框旁的「已配置 / 未配置」文字（不回显明文） */
function syncLLMKeyState() {
  const typed = readTypedLLMKey();
  const reusable = isSavedLLMKeyReusable();
  const stateEl = document.getElementById('settings-llm-key-state');
  if (stateEl) {
    if (typed) {
      stateEl.textContent = '已输入新的 API Key，保存后覆盖旧值';
      stateEl.classList.remove('is-warn');
    } else if (_llmKeyCleared) {
      stateEl.textContent = '已保存的 API Key 将在保存后清除';
      stateEl.classList.add('is-warn');
    } else if (reusable) {
      stateEl.textContent = '已配置（不回显明文；留空则保持原 Key 不变）';
      stateEl.classList.remove('is-warn');
    } else if (_llmKeyConfigured) {
      stateEl.textContent = _llmProvider === 'llama_cpp'
        ? '已切换服务来源，原 API Key 不会沿用；留空保存将清除旧密钥'
        : '已切换服务来源，原 API Key 不会沿用；请填写新服务的 API Key';
      stateEl.classList.add('is-warn');
    } else {
      stateEl.textContent = _llmProvider==='llama_cpp' ? '未配置 API Key（服务端未启用认证时可留空）' : '未配置 API Key';
      stateEl.classList.toggle('is-warn',_llmProvider!=='llama_cpp');
    }
  }
  const clearBtn = document.getElementById('settings-llm-key-clear');
  if (clearBtn) {
    const showable = reusable && !typed;
    clearBtn.classList.toggle('llm-hidden', !showable);
  }
}

/** 当前 provider 缺哪些必填项（中文引导文案） */
function llmMissingFields(provider) {
  const val = (id) => (document.getElementById(id)?.value || '').trim();
  const missing = [];

  if (LLM_CLI_PROVIDERS.indexOf(provider) >= 0) {
    return missing;
  }

  if (provider === 'ollama') {
    if (!val('settings-ollama-model')) {
      missing.push('请填写「模型」：本机 ollama 已下载的模型名，例如 qwen3:8b');
    }
    return missing;
  }

  if (!val('settings-llm-url')) {
    missing.push(`请填写 Base URL，例如 ${LLM_CLOUD_PRESET[provider].urlPlaceholder}`);
  }
  const typedKey = readTypedLLMKey();
  if (provider !== 'llama_cpp' && !typedKey && !isSavedLLMKeyReusable(provider)) {
    missing.push(_llmKeyConfigured
      ? '已切换服务来源，请填写新服务的 API Key（不会沿用原密钥）'
      : '请填写 API Key（sk-... / cr_... 等服务商密钥）');
  }
  if (!val('settings-llm-model')) {
    missing.push(`请填写「模型」：${LLM_CLOUD_PRESET[provider].modelHint}`);
  }
  return missing;
}

/** 写一条状态行（文案全部来自后端，前端不加工结论） */
function setLLMStatus(el, state, text, suggestion, note) {
  if (!el) return;
  const wasHidden = el.classList.contains('llm-hidden');
  el.className = 'llm-status ' + state + (wasHidden ? ' llm-hidden' : '');
  el.dataset.state = state;

  const box = el.querySelector('.llm-status-text');
  if (!box) return;
  box.textContent = '';

  const main = document.createElement('span');
  main.textContent = text;
  box.appendChild(main);

  if (suggestion) {
    const s = document.createElement('span');
    s.className = 'llm-suggestion';
    s.textContent = `建议：${suggestion}`;
    box.appendChild(s);
  }
  if (note) {
    const n = document.createElement('span');
    n.className = 'llm-note';
    n.textContent = note;
    box.appendChild(n);
  }
}

/** 已保存配置的生成观测，不借给尚未保存的表单作证。 */
function llmActiveNote() {
  if (!_llmStatusCache) return '';
  const v = window.LLMRuntimeView.view(_llmStatusCache);
  return `已保存配置：${v.title}`;
}

function renderLLMStatus() {
  const d = _llmStatusCache;
  for (const [id, kind] of [
    ['settings-status-cli', 'cli'],
    ['settings-status-ollama', 'ollama'],
    ['settings-status-cloud', 'cloud'],
  ]) {
    const node = document.getElementById(id);
    if (!node) continue;
    if (!d) {
      setLLMStatus(node, _llmStatusReadError ? 'error' : 'pending', _llmStatusReadError || (_llmStatusPending ? '正在读取已保存配置的状态…' : '尚未读取已保存配置的状态'));
      continue;
    }
    const v = window.LLMRuntimeView.view(d);
    const activeKind = LLM_CLI_PROVIDERS.indexOf(v.provider) >= 0
      ? 'cli'
      : (v.provider === 'ollama' ? 'ollama' : 'cloud');
    if (kind !== activeKind) {
      setLLMStatus(node, 'pending', '此通道未用于已保存配置，未探测');
      continue;
    }
    const directory = kind === 'cli'
      ? (d.cli || d.openai || {})
      : (d[kind === 'ollama' ? 'ollama' : 'openai'] || {});
    const mark = v.state === 'ok' ? 'ok' : v.state === 'error' ? 'error' : 'warn';
    const cliInstalled = kind === 'cli' && directory.status === 'ok';
    const detailText = cliInstalled
      ? (v.state === 'ok'
        ? `本机 CLI 已安装（${directory.message || '已检测到可执行文件'}）`
        : v.state === 'error'
          ? `本机 CLI 已安装（${directory.message || '已检测到可执行文件'}），但最近生成失败`
          : v.state === 'unconfigured'
            ? `本机 CLI 已安装（${directory.message || '已检测到可执行文件'}），尚未完成配置`
            : `本机 CLI 已安装（${directory.message || '已检测到可执行文件'}），但生成尚未验证；请点击「测试当前填写」验证回复`)
      : `${kind === 'cli' ? '本机 Agent' : '模型目录'}：${directory.message || '尚未确认'}`;
    setLLMStatus(node, mark, `已保存配置：${v.label}`, detailText, v.title);
  }
}

/** 用**表单里当前填写的值**测连通性（不读已保存的配置，也不需要先保存）。 */
async function testCurrentLLMConfig() {
  const box = document.getElementById('settings-test-result');
  const btn = document.querySelector('[data-llm-action="test-current"]');
  const provider = _llmProvider;
  const isCli = LLM_CLI_PROVIDERS.indexOf(provider) >= 0;
  const isOllama = provider === 'ollama';
  const baseUrl = isCli
    ? `cli://${provider}`
    : ((document.getElementById('settings-llm-url')?.value || '').trim()
      || (isOllama ? 'http://localhost:11434' : ''));
  const modelEl = isCli
    ? document.getElementById('settings-cli-model')
    : (isOllama
      ? document.getElementById('settings-ollama-model')
      : document.getElementById('settings-llm-model'));
  const model = (modelEl?.value || '').trim();

  // 只有来源一致时才请后端沿用已保存的密钥。
  const typedKey = readTypedLLMKey();
  const reusable = !isCli && !isOllama && isSavedLLMKeyReusable(provider);
  const keyToTest = typedKey || (reusable ? '__SAVED__' : '');
  if (!isCli && provider !== 'llama_cpp' && !isOllama && !keyToTest) {
    if (box) {
      box.hidden = false;
      box.className = 'llm-status warn';
      box.textContent = _llmKeyConfigured
        ? '请先填写新服务的 API Key 再测试（不会沿用原密钥）'
        : '请先填写 API Key 再测试';
    }
    return;
  }

  if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
  if (box) {
    box.hidden = false;
    box.className = 'llm-status pending';
    box.textContent = `正在探测 ${baseUrl || '(未填 Base URL)'} …`;
  }
  try {
    const resp = await fetch('/api/llm/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider,
    chat_send_during_stream: sendDuringStream,
        base_url: baseUrl,
        api_key: keyToTest,
        model,
      }),
    });
    const d = await resp.json();
    if (!resp.ok) throw new Error('模型测试请求失败');
    const cp = d.chat_path;
    const directory = isCli
      ? (d.status === 'ok' ? (d.message || `${d.label || provider} 已安装`) : (d.message || '未检测到本地 CLI Agent'))
      : (d.status === 'ok' ? `模型目录可达；${d.models || 0} 个模型` : `模型目录未确认：${d.message || '查询失败'}`);
    if (cp && cp.status === 'ok') {
      showTestResult(
        'ok',
        isCli ? `✅ ${d.label || provider} 连通可用（已收到测试回复）` : '✅ 当前模型返回短测试回复',
        `${directory}。${isCli ? '无需配置 API Key，点底部「保存」即可启用。' : '科研回答的正确性尚未验证。'}`,
        cp.url,
      );
    } else if (cp && cp.status === 'skip') {
      showTestResult('warn', `⚠ ${cp.message}；生成未测试`, directory, d.probed_url);
    } else {
      showTestResult('error', `❌ ${cp ? cp.message : d.message || '生成未测试'}`, directory, (cp && cp.url) || d.probed_url);
    }
    refreshLLMStatus(true);
  } catch (e) {
    showTestResult('error', `❌ 探测请求本身失败：${e && e.message}`, '后端没响应，检查 app 是否在运行', '');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '测试当前填写'; }
  }
}

/** 把聊天路径的探测结果转成一句人话 */
function _chatPathNote(cp) {
  if (!cp || cp.status === 'skip') return '';
  if (cp.status === 'ok') return `聊天路径可用：${cp.url}`;
  if (cp.status === 'auth') return `聊天路径可达但鉴权被拒：${cp.url}`;
  // 协议不同、路径就不同（OpenAI 兼容 /chat/completions vs Anthropic 原生 /v1/messages），
  // 所以把实际试过的地址摆出来，别只说"不通"
  return `⚠ 聊天路径不通：${cp.message}`
    + (_llmProvider === 'anthropic'
      ? ' —— Anthropic 原生协议应打 /v1/messages，确认 Base URL 没多写或少写路径段'
      : ' —— 地址能列模型，但发消息可能失败（确认是 OpenAI 兼容端点）');
}

function showTestResult(state, text, suggestion, probedUrl, detail) {  const box = document.getElementById('settings-test-result');
  if (!box) return;
  box.hidden = false;
  box.className = 'llm-status ' + state;
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  box.innerHTML = esc(text) +
    (probedUrl ? `<div class="llm-status-hint">实际探测地址：${esc(probedUrl)}</div>` : '') +
    // 服务端返回的原始正文往往直接点明原因（如 "Please carry the API secret
    // key in the 'X-Api-Key' field"），比我们的二次翻译更有用
    (detail ? `<div class="llm-status-hint">服务端原文：${esc(detail)}</div>` : '') +
    (suggestion ? `<div class="llm-status-hint">${esc(suggestion)}</div>` : '');
}

/** 拉一次后端探测结果（后端不通就降级，不影响面板其它功能） */
async function refreshLLMStatus(force) {
  // 面板打开 / 保存后触发的自动探测要防重入；用户手点「重新检测连接」是 force，
  // 即使上一次还在飞也照发（两次请求结果一致，重复渲染无副作用）
  if (_llmStatusPending && !force) return;
  _llmStatusPending = true;
  _llmStatusReadError = '';
  renderLLMStatus();
  try {
    const resp = await fetch(force ? '/api/llm/status?refresh=1' : '/api/llm/status');
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    _llmStatusCache = await resp.json();
    if (Array.isArray(_llmStatusCache?.detected_cli_agents)) {
      applyDetectedCliAgents(_llmStatusCache.detected_cli_agents);
    }
    if (typeof window.applyLLMStatus === 'function') {
      try { window.applyLLMStatus(_llmStatusCache); } catch (_) {}
    }
  } catch (e) {
    _llmStatusCache = null;
    _llmStatusReadError = '状态读取失败，当前生成能力未知';
    console.warn('[settings] LLM 连接探测失败:', e && e.message);
    const target = LLM_CLOUD_PROVIDERS.indexOf(_llmProvider) >= 0
      ? document.getElementById('settings-status-cloud')
      : document.getElementById('settings-status-ollama');
    if (target) setLLMStatus(target, 'error', `连接探测失败：${e && e.message ? e.message : e}`);
  } finally {
    _llmStatusPending = false;
    renderLLMStatus();
  }
}

/**
 * 联网搜索状态行：只说**配置层**能确定的事，通不通由「试一下」实测。
 *
 * 为什么要分两层说：
 * 以前这块只有一句写死的「联网搜索状态未检测」，而**没有任何代码去检测它**
 * —— 状态条永远停在这一句。结果是：用户看到的是一个永远不动的指示灯，
 * 分不清「没测过」和「测了但坏了」，只能自己猜。
 * 现在配置层由本函数实时说（哪个源、Key 配没配），连接层由
 * testWebSearchConfig() 真跑一次搜索后写。
 *
 * 刻意**不**在这里判断「能不能用」：能不能用只有真跑一次才知道，
 * 凭配置猜出来的结论是假绿灯。
 */
/**
 * 哪些联网源要 Key、Key 填在哪个输入框。
 *
 * ⚠ 键名必须和 `settings.html` 里 `<option value=…>` **逐字一致**：
 *   这里写错一个字母，状态行就会对着一个不存在的输入框判「已配置」，
 *   于是**主动报错配置状态** —— 比不写还坏。真实取值是
 *   arxiv / auto / openalex / crossref / academic_fusion / minimax_web /
 *   bocha / searxng / duckduckgo / google_cse / bing
 *   （`bing` 自 2025-08-11 退役、option 已 disabled，但输入框还在）。
 */
// 联网搜索 Key 的「后端存没存」—— 见 loadSettingsToUI 里的说明。
// ⚠ 不能靠 DOM 节点传递：那三个 `-key-state` 节点不存在。
let _wsKeySaved = { bocha: false, bing: false, cse: false };
let _wsKeyLoaded = false;         // 有没有成功读到过 /api/settings

const _WS_KEY_FOR_PROVIDER = {
  bocha: 'settings-web-search-bocha-key',
  google_cse: 'settings-web-search-cse-key',
  bing: 'settings-web-search-bing-key',
};

const _WS_SINGLE_CREDENTIAL_PROVIDERS = ['bocha', 'google_cse', 'searxng', 'bing'];

/**
 * 按当前所选搜索源动态显隐第三方 Key / URL 表单项：
 * - 免 Key 源（academic_fusion/arxiv/openalex/crossref/minimax_web/duckduckgo）：隐藏全部 Key 表单；
 * - 单一凭据源（bocha/google_cse/searxng/bing）：展开且仅显示当前源对应项；
 * - auto：折叠展示「可选第三方源 Key」（博查 / Google CSE / SearXNG）。
 */
function syncWebSearchProviderUI() {
  const provEl = document.getElementById('settings-web-search-provider');
  const provider = (provEl && provEl.value) || 'auto';
  const optDetails = document.getElementById('settings-web-search-optional-keys');
  const rows = typeof document.querySelectorAll === 'function'
    ? Array.from(document.querySelectorAll('[data-ws-provider]'))
    : [];

  const isSingle = _WS_SINGLE_CREDENTIAL_PROVIDERS.includes(provider);
  const isAuto = provider === 'auto';

  if (optDetails) {
    if (isAuto) {
      optDetails.hidden = false;
      if (optDetails.dataset && optDetails.dataset.mode !== 'auto') {
        optDetails.open = false;
      }
      if (optDetails.dataset) optDetails.dataset.mode = 'auto';
    } else if (isSingle) {
      optDetails.hidden = false;
      if (optDetails.dataset) optDetails.dataset.mode = 'single';
      optDetails.open = true;
    } else {
      optDetails.hidden = true;
      if (optDetails.dataset) optDetails.dataset.mode = 'none';
      optDetails.open = false;
    }
  }

  for (const row of rows) {
    const target = row && row.dataset ? row.dataset.wsProvider : '';
    if (!target) continue;
    if (isAuto) {
      row.hidden = target === 'bing';
    } else if (isSingle) {
      row.hidden = target !== provider;
    } else {
      row.hidden = true;
    }
  }
}

function renderWebSearchConfigNote() {
  const el = document.getElementById('settings-web-search-status');
  if (!el) return;
  const on = document.getElementById('settings-web-search-enabled');
  if (on && !on.checked) {
    setLLMStatus(el, 'pending', '联网搜索未启用（对话里不会自动联网）');
    return;
  }
  const prov = document.getElementById('settings-web-search-provider');
  const name = (prov && prov.value) || 'auto';
  const label = { auto: '自动挑选', arxiv: 'arXiv', openalex: 'OpenAlex', crossref: 'Crossref',
    academic_fusion: '学术融合检索', minimax_web: 'MiniMax Code 联网搜索', bocha: '博查',
    bing: 'Bing（已退役）', google_cse: 'Google 自定义搜索',
    searxng: 'SearXNG', duckduckgo: 'DuckDuckGo' }[name] || name;

  const notes = [];
  const keyId = _WS_KEY_FOR_PROVIDER[name];
  if (keyId) {
    // 三态，缺一不可：
    //   已配置      —— 后端确实存了
    //   已填未保存  —— 输入框里有内容，但还没点保存
    //   还没填      —— 两处都是空
    // ⚠ 第四种「**读不到**」不许渲染成「还没填」：那就还是把
    //   「不知道」说成「没有」，用户会白白重填一遍 Key。
    if (!_wsKeyLoaded) {
      notes.push(`${label} 的 Key 状态读不到（没能问后端）`);
    } else {
      const slot = { bocha: 'bocha', google_cse: 'cse', bing: 'bing' }[name] || name;
      const saved = !!(slot in _wsKeySaved ? _wsKeySaved[slot] : false);
      const typed = !!(document.getElementById(keyId) || {}).value;
      notes.push(saved ? `${label} 的 Key 已配置`
        : (typed ? `${label} 的 Key 已填入但还没保存`
                 : `${label} 需要 API Key（还没填）`));
    }
  } else if (name === 'searxng') {
    const u = document.getElementById('settings-web-search-searxng-url');
    notes.push(u && u.value.trim() ? 'SearXNG 地址已填' : 'SearXNG 需要地址（还没填）');
  } else if (name === 'academic_fusion' || name === 'minimax_web') {
    notes.push(`${label} 免 API Key，MiniMax 网页检索使用本机已登录的 mcode`);
  } else {
    notes.push(`${label} 不需要 Key`);
  }
  setLLMStatus(el, 'pending', `${notes.join('，')}；点「试一下」实测连接`,
    '', '配置看着齐不代表连得上，最终以实测为准');
}

/** 联网搜索实测：真的跑一次搜索，把结果/失败原因如实显示出来。 */
async function testWebSearchConfig() {
  const btn = document.getElementById('settings-web-search-test');
  const qEl = document.getElementById('settings-web-search-test-q');
  const provider = document.getElementById('settings-web-search-provider')?.value || 'auto';
  const statusEl = document.getElementById('settings-web-search-status');
  const box = document.getElementById('settings-web-search-result');
  // 关键词留空就用一个「几乎一定能搜到」的词：实测要的是连通性，
  // 用一个冷僻词测，搜不到也分不清是源坏了还是词太怪。
  const q = (qEl && qEl.value || '').trim() || 'attention is all you need';

  if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
  setLLMStatus(statusEl, 'pending', `正在实测联网搜索（关键词：${q}）…`);

  try {
    const resp = await fetch('/api/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: q, max_results: 3, provider }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const d = await resp.json().catch(() => null);
    if (!d || typeof d !== 'object') throw new Error('后端返回的不是 JSON');

    // ⚠ 「没有搜到结果」和「搜索源全挂了」在后端是两个不同分支，
    //   但**不是靠错误文案区分的**（文案是 skills/web_search 生成的自由文本）。
    //   能确定的只有一件事：status=ok 且带 results ⇒ 这次真的搜到了。
    //   所以这里只把后端原文透出去，不做二次翻译 ——
    //   `showTestResult` 那边的注释也写着同一个道理：
    //   服务端原文往往直接点明原因，比我们转述更有用。
    if (d.status === 'ok' && (d.results || []).length) {
      const n = d.results.length;
      setLLMStatus(statusEl, 'ok',
        `联网搜索可用：命中 ${n} 条（来源 ${d.provider || '未知'}，${d.total_ms || 0}ms）`);
      if (box) {
        box.hidden = false;
        box.className = 'llm-status ok';
        box.textContent = '';
        const list = document.createElement('div');
        d.results.forEach((r) => {
          const line = document.createElement('div');
          const url = String(r.url || '');
          // 只放行 http/https：搜索源返回什么就渲染什么的话，
          // 一个 javascript: 链接就能在设置面板里执行代码。
          if (/^https?:\/\//i.test(url)) {
            const a = document.createElement('a');
            a.href = url;
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            a.textContent = r.title || url;
            line.appendChild(a);
          } else {
            line.textContent = r.title || url;
          }
          if (r.source) {
            const s = document.createElement('span');
            s.className = 'llm-note';
            s.textContent = `　${r.source}`;
            line.appendChild(s);
          }
          list.appendChild(line);
        });
        box.appendChild(list);
      }
    } else {
      const why = d.error || '（后端没给原因）';
      setLLMStatus(statusEl, 'error', `联网搜索不可用：${why}`, d.hint || '');
      if (box) {
        box.hidden = false;
        box.className = 'llm-status error';
        box.textContent = '';
        const a = document.createElement('div');
        a.textContent = why;
        box.appendChild(a);
        if (d.hint) {
          const b = document.createElement('div');
          b.className = 'llm-status-hint';
          b.textContent = d.hint;
          box.appendChild(b);
        }
      }
    }
  } catch (e) {
    // 请求都发不出去（后端没起 / 路径不对）：这和「搜不到」是两回事，
    // 分开报，否则用户会去调 API Key，而问题根本不在那儿。
    const why = (e && e.message) ? e.message : String(e);
    setLLMStatus(statusEl, 'error', `联网搜索测试请求失败：${why}`);
    if (box) {
      box.hidden = false;
      box.className = 'llm-status error';
      box.textContent = `无法连接后端：${why}`;
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '试一下'; }
  }
}

/**
 * 绑定提供方切换的交互
 *
 * 同样用事件委托：设置面板是装配期才挂上来的，本文件执行时按钮还不存在。
 * 幂等：_llmProviderBound 保证重复调用只绑一次（切换一次不会触发两遍）。
 */
function initLLMProvider() {
  if (_llmProviderBound) return;
  _llmProviderBound = true;

  bindContextWindowControls();

  document.addEventListener('click', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;

    // 分段按钮：切 provider
    const seg = t.closest('.provider-picker .provider-seg');
    if (seg) {
      e.preventDefault();
      const next = normalizeLLMProvider(seg.dataset.provider);
      if (next === _llmProvider) return;
      _llmProvider = next;
      clearUnsavedLLMKeyIfOriginChanged();
      syncLLMProviderUI();
      renderLLMStatus();
      return;
    }

    const auth = t.closest('[data-openai-auth]');
    if (auth) return handleOpenAIAuthAction(auth.dataset.openaiAuth);
    const model = t.closest('[data-openai-model]');
    if (model) {
      document.getElementById('settings-cli-model').value = model.dataset.openaiModel;
      renderCliModelPicker();
      return;
    }
    const preset = t.closest('[data-api-preset]');
    if (preset) return applyAPIPreset(preset.dataset.apiPreset);

    // 状态行里的动作按钮
    const action = t.closest('[data-llm-action]');
    if (!action) return;
    e.preventDefault();
    const kind = action.dataset.llmAction;

    if (kind === 'refresh-status') {
      _llmStatusCache = null;   // 强制重探，不吃缓存
      refreshLLMStatus(true);
    } else if (kind === 'test-current') {
      testCurrentLLMConfig();
    } else if (kind === 'test-web-search') {
      testWebSearchConfig();
    } else if (kind === 'scan-cli-agents') {
      scanLocalCliAgents();
    } else if (kind === 'copy-pi-install') {
      const cmd = document.getElementById('settings-pi-install-cmd')?.textContent?.trim();
      const copyBtn = document.getElementById('settings-pi-install-copy');
      if (cmd && typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(cmd).catch(() => {});
      }
      if (copyBtn) {
        copyBtn.textContent = '已复制';
        setTimeout(() => { copyBtn.textContent = '复制命令'; }, 1500);
      }
    } else if (kind === 'clear-cli-model') {
      const cliModelEl = document.getElementById('settings-cli-model');
      if (cliModelEl) cliModelEl.value = '';
      renderCliModelPicker();
    } else if (kind === 'clear-key') {
      const keyEl = document.getElementById('settings-llm-key');
      if (keyEl) keyEl.value = '';
      _llmTypedKeyScope = '';
      _llmKeyCleared = true;
      syncLLMProviderUI();
    }
  });

  // 输入即时更新必填项提示（改完立刻知道自己还差什么）
  document.addEventListener('input', (e) => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'settings-cli-model') renderCliModelPicker();
    if (t.id === 'settings-llm-key' || t.id === 'settings-llm-url' ||
        t.id === 'settings-llm-model' || t.id === 'settings-ollama-model') {
      if (t.id === 'settings-llm-key') {
        _llmTypedKeyScope = t.value
          ? `${_llmProvider}|${normalizeLLMBaseUrl(document.getElementById('settings-llm-url')?.value)}`
          : '';
        if (readTypedLLMKey()) _llmKeyCleared = false;
      } else if (t.id === 'settings-llm-url') {
        clearUnsavedLLMKeyIfOriginChanged();
      }
      syncLLMProviderUI();
      renderLLMStatus();
    }
    if (t.id === 'settings-web-search-bocha-key' || t.id === 'settings-web-search-bing-key' ||
        t.id === 'settings-web-search-cse-key' || t.id === 'settings-web-search-cse-cx' ||
        t.id === 'settings-web-search-searxng-url') {
      renderWebSearchConfigNote();
    }
  });

  // 联网搜索源 / 开关变更时动态显隐 Key 表单并刷新状态行
  document.addEventListener('change', (e) => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'settings-web-search-provider' || t.id === 'settings-web-search-enabled') {
      syncWebSearchProviderUI();
      renderWebSearchConfigNote();
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initLLMProvider);
} else {
  initLLMProvider();
}
