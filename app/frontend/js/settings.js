// app/frontend/js/settings.js (A-021-1)
// 设置面板逻辑：Tab 切换 + 设置读写

/**
 * 打开设置面板
 */
function openSettings() {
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
  loadSettingsToUI();
  refreshLLMStatus();
}

/**
 * 关闭设置面板
 */
function closeSettings() {
  const modal = document.getElementById('settings-modal');
  if (modal) modal.classList.remove('open');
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

    document.querySelectorAll('.settings-tabs .tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    tab.classList.add('active');
    const panel = document.getElementById(`tab-${tab.dataset.tab}`);
    if (panel) panel.classList.add('active');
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

    // LLM
    // provider 决定下面显示哪组字段（本地模型 / 云端 Base URL+Key+模型）
    _llmProvider = normalizeLLMProvider(s.provider);
    // API Key 只记「有没有配过」，绝不回显明文到 input
    _llmKeyConfigured = !!String(s.llm_api_key || '').trim();
    _llmKeyCleared = false;

    const ollamaModelEl = document.getElementById('settings-ollama-model');
    if (ollamaModelEl) ollamaModelEl.value = s.ollama_model || '';
    const llmUrlEl = document.getElementById('settings-llm-url');
    if (llmUrlEl) llmUrlEl.value = s.llm_base_url || '';
    const llmKeyEl = document.getElementById('settings-llm-key');
    if (llmKeyEl) llmKeyEl.value = '';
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

    // 联网搜索
    const _wsOn = document.getElementById('settings-web-search-enabled');
    if (_wsOn) _wsOn.checked = !!s.web_search_enabled;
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
    // 联网搜索状态条也要在加载时就说清「配置齐没齐」——
    // 否则它停在静态文案上，用户看不出哪些 Key 还没填。
    renderWebSearchConfigNote();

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
 * 保存设置
 */
async function saveSettings() {
  const theme = document.querySelector('input[name="settings-theme"]:checked')?.value || 'system';
  const accent = document.getElementById('settings-accent')?.value || 'blue';
  const fontSize = document.getElementById('settings-font-size')?.value || 'medium';
  const fontFamily = document.getElementById('settings-font-family')?.value || 'system';
  const ollamaModel = document.getElementById('settings-ollama-model')?.value || '';
  const llmUrl = document.getElementById('settings-llm-url')?.value || '';
  const llmKey = (document.getElementById('settings-llm-key')?.value || '').trim();
  const llmModel = LLM_CLI_PROVIDERS.indexOf(_llmProvider) >= 0
    ? (document.getElementById('settings-cli-model')?.value || '').trim()
    : (document.getElementById('settings-llm-model')?.value || '');

  // 上下文窗口：留空/非法就别存 —— 存一个错的分母会让状态栏的百分比彻底失真
  const contextWindow = getContextWindowValue();
  if (contextWindow === null) {
    const msg = `上下文窗口需要是 ${CONTEXT_WINDOW_MIN} ~ ${CONTEXT_WINDOW_MAX} 之间的整数`
      + '（留空或超出范围都会让「已用 X / Y」的百分比失真）';
    if (typeof showToast === 'function') showToast(msg);
    else alert(msg);
    return;
  }

  // provider 由界面上的分段按钮决定（后端 build_llm_client 按它选通道）
  const provider = _llmProvider;

  // 必填项没填全就别存：存下去等于把回复通道切成一个必坏的状态
  const missing = llmMissingFields(provider);
  if (missing.length) {
    const msg = `「${LLM_PROVIDER_LABEL[provider]}」还差必填项：\n· ${missing.join('\n· ')}`;
    syncLLMProviderUI();
    if (typeof showToast === 'function') {
      showToast(msg.replace(/\n· /g, '；'));
    } else {
      alert(msg);
    }
    return;
  }

  const budgetElement = document.getElementById('settings-paper-budget');
  const budgetRaw = (budgetElement?.value || '').trim();
  const paperBudget = budgetRaw === '' ? null : Number(budgetRaw);
  if (paperBudget !== null && (!/^\d+$/.test(budgetRaw) || !Number.isInteger(paperBudget) || paperBudget < 0 || paperBudget > 32767)) {
    const msg = '论文思考token上限需为0到32767的整数或留空';
    if (typeof showToast === 'function') showToast(msg); else alert(msg);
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
    // ── 推理档位 ──
    reasoning_mode: getReasoningSegValue(),
    effort_base_max_tokens: (function () {
      const n = parseInt(document.getElementById('settings-effort-base')?.value || '', 10);
      // 下限兜到 1024、上限 65536：给小了长回答必被截断，给大了 ×32 会超出封顶
      if (!Number.isFinite(n)) return 2048;
      return Math.min(Math.max(n, 1024), 32768);
    })(),
    // ── 联网搜索 ──
    web_search_enabled: (document.getElementById('settings-web-search-enabled')?.checked) || false,
    web_search_provider: (document.getElementById('settings-web-search-provider')?.value) || 'auto',
    web_search_searxng_url: (document.getElementById('settings-web-search-searxng-url')?.value || '').trim(),
    web_search_cse_cx: (document.getElementById('settings-web-search-cse-cx')?.value || '').trim(),
  };

  if (budgetElement) payload.paper_reasoning_budget_tokens = paperBudget;

  // API Key 不回显，所以空值有两种含义，要分开处理：
  //   有输入   → 覆盖后端存的 Key
  //   点了清除 → 明确清空
  //   空且没点 → 保持后端已存的 Key 不动
  if (llmKey || _llmKeyCleared) {
    payload.llm_api_key = _llmKeyCleared ? '' : llmKey;
  }

  // 联网搜索的 Key 同理：空值表示「保持后端已存的」，不覆盖。
  // 否则用户只想改个搜索源、没碰 Key 框，就会把已存的 Key 洗掉。
  for (const id of ['settings-web-search-bocha-key',
                    'settings-web-search-bing-key',
                    'settings-web-search-cse-key']) {
    const v = (document.getElementById(id)?.value || '').trim();
    if (v) {
      if (id.includes('bocha')) payload.web_search_bocha_key = v;
      else if (id.includes('bing')) payload.web_search_bing_key = v;
      else payload.web_search_cse_key = v;
    }
  }

  try {
    const resp = await fetch('/settings', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => null);

    // ⚠ 这里原来写了 `const data = await resp.json()` 然后**从头到尾没用过**
    //   （典型「算出来就扔」），于是失败完全静默：
    //   · HTTP 400/500 → resp.ok 是 false，但没人看
    //   · 后端一个键都不认 → applied=0，`save_config()` 压根没跑，
    //     却照样弹「设置已保存」
    //   用户配完模型看到「已保存」，下次聊天才发现连不上，
    //   而且**没有任何地方告诉他配置没存上**。
    //
    // ⚠ 判据用 `applied` 而不是只看 `resp.ok`：实测这个端点**永远返回 200**
    //   （`server.py:566` 没有错误分支），`resp.ok` 在这里恒为 true，
    //   只查它是抓不到任何失败的。
    //   `applied` 是后端实际写入的键数（`server.py:75 _apply_flat_settings`）。
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    const applied = (data && typeof data.applied === 'number') ? data.applied : null;
    // payload 恒含十几个已知键（theme/accent/provider/…），且前端从不下发
    // 打码值（`llm_api_key` 只在用户真填了才进 payload），
    // 所以 applied=0 在这里只有一个含义：**后端一个键都没认**。
    if (applied === 0) {
      throw new Error('后端没有接受任何一项设置（applied=0），配置未生效');
    }

    // 立即应用主题到页面
    if (!window.Appearance) {
      applyTheme(theme);
      applyAccent(accent);
    }
    applyFontSettings(fontSize, fontFamily);

    closeSettings();

    // 配置变了，重新探测一次连接（不阻塞关闭）
    refreshLLMStatus();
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
    alert('保存失败，配置**没有**生效：' + e.message
      + '\n\n面板已保持打开，改完再试一次。');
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
      alert('重置失败：' + msg);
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

    alert('已恢复默认设置，页面即将刷新。');
    location.reload();
  } catch (e) {
    alert('重置失败：' + (e && e.message ? e.message : e));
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

const LLM_CLI_PROVIDERS = ['claude_code', 'minimax_code', 'codex_cli'];
const LLM_PROVIDERS = ['claude_code', 'minimax_code', 'codex_cli', 'ollama', 'llama_cpp', 'openai', 'anthropic'];
const LLM_CLOUD_PROVIDERS = ['llama_cpp', 'openai', 'anthropic'];
const LLM_PROVIDER_LABEL = {
  claude_code: 'Claude Code（本机 Agent）',
  minimax_code: 'MiniMax Code（本机 Agent）',
  codex_cli: 'Codex CLI（本机 Agent）',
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
    title: 'MiniMax Code（本机 CLI Agent）',
    note: '调用本机已登录的 mcode exec，无需填写 Base URL 或 API Key，直接驱动对话、论文对比、组会 PPT 与课题验证。',
  },
  codex_cli: {
    title: 'Codex CLI（本机 CLI Agent）',
    note: '调用本机已登录的 codex exec，无需填写 Base URL 或 API Key，直接驱动对话、论文对比、组会 PPT 与课题验证。',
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
let _llmStatusReadError = '';
let _llmStatusCache = null;       // /api/llm/status 的原始返回
let _llmStatusPending = false;    // 探测是否在飞（避免重复请求）
let _llmProviderBound = false;    // 事件绑定幂等标记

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
}

/** API Key 输入框旁的「已配置 / 未配置」文字（不回显明文） */
function syncLLMKeyState() {
  const typed = (document.getElementById('settings-llm-key')?.value || '').trim();
  const stateEl = document.getElementById('settings-llm-key-state');
  if (stateEl) {
    if (typed) {
      stateEl.textContent = '已输入新的 API Key，保存后覆盖旧值';
      stateEl.classList.remove('is-warn');
    } else if (_llmKeyCleared) {
      stateEl.textContent = '已保存的 API Key 将在保存后清除';
      stateEl.classList.add('is-warn');
    } else if (_llmKeyConfigured) {
      stateEl.textContent = '已配置（不回显明文；留空则保持原 Key 不变）';
      stateEl.classList.remove('is-warn');
    } else {
      stateEl.textContent = _llmProvider==='llama_cpp' ? '未配置 API Key（服务端未启用认证时可留空）' : '未配置 API Key';
      stateEl.classList.toggle('is-warn',_llmProvider!=='llama_cpp');
    }
  }
  const clearBtn = document.getElementById('settings-llm-key-clear');
  if (clearBtn) {
    const showable = _llmKeyConfigured && !_llmKeyCleared && !typed;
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
  const typedKey = val('settings-llm-key');
  if (provider !== 'llama_cpp' && !typedKey && !_llmKeyConfigured) {
    missing.push('请填写 API Key（sk-... / cr_... 等服务商密钥）');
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
    s.textContent = `　建议：${suggestion}`;
    box.appendChild(s);
  }
  if (note) {
    const n = document.createElement('span');
    n.className = 'llm-note';
    n.textContent = `　${note}`;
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
    const mark = v.state === 'ok' ? 'ok' : v.state === 'error' ? 'error' : (directory.status === 'ok' && kind === 'cli' ? 'ok' : 'warn');
    setLLMStatus(node, mark, `已保存配置：${v.label}`, `${kind === 'cli' ? '本机 Agent' : '模型目录'}：${directory.message || '尚未确认'}`, v.title);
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

  // Key 框留空 = 沿用已保存的（后端存着，浏览器拿不到明文）。
  // 所以这种情况**不能**拿空 Key 去测，否则一定 401，看起来像"配错了"。
  const typedKey = (document.getElementById('settings-llm-key')?.value || '').trim();
  const keyToTest = typedKey || (isCli || isOllama || (provider==='llama_cpp'&&!_llmKeyConfigured) ? '' : '__SAVED__');
  if (!isCli && provider !== 'llama_cpp' && !isOllama && !typedKey && !_llmKeyConfigured) {
    if (box) {
      box.hidden = false;
      box.className = 'llm-status warn';
      box.innerHTML = '请先填 API Key 再测（留空表示沿用已保存的 Key，但本机还没保存过）';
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
      syncLLMProviderUI();
      renderLLMStatus();
      return;
    }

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
    } else if (kind === 'clear-key') {
      const keyEl = document.getElementById('settings-llm-key');
      if (keyEl) keyEl.value = '';
      _llmKeyCleared = true;
      _llmKeyConfigured = false;
      syncLLMKeyState();
      syncLLMProviderUI();
    }
  });

  // 输入即时更新必填项提示（改完立刻知道自己还差什么）
  document.addEventListener('input', (e) => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'settings-llm-key' || t.id === 'settings-llm-url' ||
        t.id === 'settings-llm-model' || t.id === 'settings-ollama-model') {
      // 手动填了 Key 就不再是"待清除"状态
      if (t.id === 'settings-llm-key' && t.value.trim()) _llmKeyCleared = false;
      syncLLMKeyState();
      syncLLMProviderUI();
      renderLLMStatus();
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initLLMProvider);
} else {
  initLLMProvider();
}
