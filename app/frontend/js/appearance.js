/* 工作台外观、对比度计算及本机偏好同步。 */
(() => {
  'use strict';

  const STORAGE_KEY = 'ra_appearance_v1';
  const PENDING_KEY = 'ra_appearance_v1_pending';
  const ENDPOINT = '/api/ui/appearance';
  const MODES = { light: '☀️ 白天', dark: '🌙 黑夜', system: '🖥️ 跟随系统' };
  const BUTTON_STYLES = {
    soft_tactile: '柔和微立体', airy_tint: '浅底轻盈', outline_clean: '极简线框', solid_bold: '经典实色',
  };
  const PRESET_GROUPS = { classic: '经典与色系', software: '主流软件默认风格' };
  const PRESETS = {
    monochrome: { label: '经典黑白', group: 'classic', light: ['#ffffff', '#f7f7f7', '#111111'], dark: ['#000000', '#121212', '#ffffff'] },
    editorial_paper: { label: '暖纸学者', group: 'classic', light: ['#faf9f5', '#fffdf8', '#2c2520'], dark: ['#11100e', '#211e19', '#e8dfd5'] },
    slate_indigo: { label: '极客靛蓝', group: 'classic', light: ['#ffffff', '#f7f7f7', '#3b5bdb'], dark: ['#000000', '#121212', '#748ffc'] },
    emerald_lab: { label: '松绿实验', group: 'classic', light: ['#ffffff', '#f7f7f7', '#0f766e'], dark: ['#000000', '#121212', '#34d399'] },
    rose_crimson: { label: '朱砂学术', group: 'classic', light: ['#ffffff', '#f7f7f7', '#be123c'], dark: ['#000000', '#121212', '#fb7185'] },
    custom: { label: '自由配色', group: 'classic', light: ['#ffffff', '#f7f7f7', '#111111'], dark: ['#000000', '#121212', '#ffffff'] },
    claude_default: { label: 'Claude 默认', group: 'software', light: ['#faf9f5', '#f3f1ea', '#a64a2e'], dark: ['#1a1916', '#141311', '#e07b5a'] },
    cursor_default: { label: 'Cursor 默认', group: 'software', light: ['#fafafa', '#f2f2f3', '#245ee4'], dark: ['#181818', '#141414', '#60a5fa'] },
    chatgpt_default: { label: 'ChatGPT 默认', group: 'software', light: ['#ffffff', '#f9f9f9', '#0b765b'], dark: ['#212121', '#171717', '#19c37d'] },
    vscode_default: { label: 'VS Code 默认', group: 'software', light: ['#ffffff', '#f3f3f3', '#0066b8'], dark: ['#1f1f1f', '#181818', '#4daafc'] },
    notion_default: { label: 'Notion 默认', group: 'software', light: ['#ffffff', '#f7f6f3', '#1b68bb'], dark: ['#191919', '#202020', '#5ba4e5'] },
    linear_default: { label: 'Linear 默认', group: 'software', light: ['#fcfcfd', '#f4f5f8', '#525ec9'], dark: ['#0e0f12', '#131418', '#8b95f6'] },
  };
  const COLOR_FIELDS = { accent: '主色调', bg: '画布背景', surface: '表面底色', text: '文字色' };
  const LEGACY_ACCENTS = {
    blue: '#4a9eff', green: '#22c55e', purple: '#a855f7', orange: '#f97316',
    red: '#ef4444', pink: '#ec4899', teal: '#14b8a6', yellow: '#eab308',
  };
  const DEFAULTS = {
    theme_mode: 'light',
    color_style: 'monochrome',
    button_style: 'soft_tactile',
    custom_colors: { accent: '#111111', bg: '#ffffff', surface: '#f7f7f7', text: '#111111' },
  };
  const NIGHT_COLORS = { accent: '#ffffff', bg: '#000000', surface: '#121212', text: '#f5f5f5' };
  const media = window.matchMedia?.('(prefers-color-scheme: dark)');
  const root = document.documentElement;
  const customTokens = new Set(['--bg', '--bg-sidebar', '--fg', '--accent']);
  let state = DEFAULTS;
  let dirtyFields = {};
  let remoteReady = false;
  let saveTimer;
  let pending = null;
  let saving = null;
  let syncMessage = '';
  let studio;
  let studioAnchor;

  function normalizeHex(value, fallback) {
    return typeof value === 'string' && value.length === 7 && /^#[0-9a-f]{6}$/i.test(value)
      ? value.toLowerCase() : fallback;
  }

  function rgb(hex) {
    return hex.slice(1).match(/../g).map(channel => parseInt(channel, 16));
  }

  function relativeLuminance(hex) {
    const [r, g, b] = rgb(normalizeHex(hex, '#000000')).map(channel => {
      const srgb = channel / 255;
      return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }

  function contrastRatio(first, second) {
    const a = relativeLuminance(first);
    const b = relativeLuminance(second);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  }

  function pickContrastColor(bgHex) {
    return contrastRatio(bgHex, '#ffffff') >= contrastRatio(bgHex, '#111111')
      ? '#ffffff' : '#111111';
  }

  function readableInk(bgHex) {
    const ink = pickContrastColor(bgHex);
    // 中间亮度有一小段区间，白色和 #111111 都达不到 4.5:1。
    return contrastRatio(bgHex, ink) >= 4.5 ? ink : '#000000';
  }

  function mix(color, toward, fraction) {
    const target = rgb(toward);
    const channels = rgb(color).map((channel, i) =>
      Math.round(channel + (target[i] - channel) * fraction).toString(16).padStart(2, '0'));
    return '#' + channels.join('');
  }

  function fitContrast(color, fallback, backgrounds) {
    for (let step = 0; step < 20; step++) {
      const candidate = step === 0 ? color : mix(color, fallback, step / 20);
      if (backgrounds.every(bg => contrastRatio(bg, candidate) >= 4.5)) return candidate;
    }
    return fallback;
  }

  function normalizeColors(colors, defaults) {
    return Object.fromEntries(Object.keys(COLOR_FIELDS).map(key =>
      [key, normalizeHex(colors?.[key], defaults[key])]));
  }

  function effectiveMode(mode) {
    if (mode === 'system') return media?.matches ? 'dark' : 'light';
    return mode === 'dark' ? 'dark' : 'light';
  }

  function deriveCustomTokens(customColors, themeMode) {
    const isDark = effectiveMode(themeMode) === 'dark';
    const { accent, bg, surface: chosenSurface, text } =
      normalizeColors(customColors, isDark ? NIGHT_COLORS : DEFAULTS.custom_colors);
    const ink = [text, '#111111', '#ffffff', '#000000'].find(color =>
      contrastRatio(color, bg) >= 4.5 && contrastRatio(color, chosenSurface) >= 4.5)
      || readableInk(bg);
    const surface = fitContrast(chosenSurface, bg, [ink]);
    const shade = (color, amount) => fitContrast(mix(surface, color, amount), surface, [ink]);
    const input = shade(ink, 0.05);
    const hover = shade(ink, 0.09);
    const active = shade(ink, 0.13);
    const accentSoft = shade(accent, 0.1);
    const backgrounds = [bg, surface, input, hover, active, accentSoft];
    const dim = fitContrast(mix(ink, surface, 0.28), ink, backgrounds);
    const onAccent = readableInk(accent);
    const accentInk = fitContrast(accent, ink, backgrounds);
    const warning = fitContrast(isDark ? '#fbbf24' : '#b45309', ink, backgrounds);
    const success = fitContrast(isDark ? '#4ade80' : '#15803d', ink, backgrounds);
    const error = fitContrast(isDark ? '#f87171' : '#b91c1c', ink, backgrounds);
    const info = fitContrast(isDark ? '#93c5fd' : '#1d4ed8', ink, backgrounds);
    return {
      '--accent': accent,
      '--on-accent': onAccent,
      '--accent-soft': accentSoft,
      '--accent-hover': fitContrast(mix(accent, onAccent, 0.13), accent, [onAccent]),
      '--accent-ink': accentInk,
      '--focus-ring': accentInk,
      '--accent-dim': dim,
      '--bg': bg,
      '--bg-sidebar': surface,
      '--bg-elevated': surface,
      '--bg-input': input,
      '--bg-hover': hover,
      '--bg-active': active,
      '--bg-code': input,
      '--bg-code-edit': surface,
      '--bg-message': bg,
      '--fg': ink,
      '--fg-strong': ink,
      '--fg-dim': dim,
      '--fg-faint': dim,
      '--fg-disabled': dim,
      '--border': mix(surface, ink, 0.15),
      '--border-strong': mix(surface, ink, 0.35),
      '--user-bubble': input,
      '--user-avatar': accent,
      '--assistant-avatar': accent,
      '--warning': warning,
      '--success': success,
      '--error': error,
      '--error-hover': error,
      '--on-error': readableInk(error),
      '--info': info,
      '--violet': fitContrast(isDark ? '#c4b5fd' : '#6d28d9', ink, backgrounds),
      '--diff-add-bg': input,
      '--diff-add-fg': success,
      '--diff-del-bg': input,
      '--diff-del-fg': error,
    };
  }

  function getState() {
    return { ...state, custom_colors: { ...state.custom_colors } };
  }

  function appearancePatch(next) {
    const patch = {};
    if (Object.hasOwn(MODES, next?.theme_mode)) patch.theme_mode = next.theme_mode;
    if (Object.hasOwn(PRESETS, next?.color_style)) patch.color_style = next.color_style;
    if (Object.hasOwn(BUTTON_STYLES, next?.button_style)) patch.button_style = next.button_style;
    for (const key of Object.keys(COLOR_FIELDS)) {
      const color = normalizeHex(next?.custom_colors?.[key]);
      if (color) (patch.custom_colors ??= {})[key] = color;
    }
    return patch;
  }

  function mergeAppearance(base, patch) {
    const merged = { ...base, ...patch };
    if (patch.custom_colors) merged.custom_colors = { ...base.custom_colors, ...patch.custom_colors };
    return merged;
  }

  function readLocal(key) {
    try { return window.localStorage.getItem(key); } catch { return null; }
  }

  function saveLocal() {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      window.localStorage.setItem('theme', state.theme_mode);
    } catch { /* 外观仍在当前窗口生效。 */ }
  }

  function savePending() {
    try {
      if (Object.keys(dirtyFields).length) window.localStorage.setItem(PENDING_KEY, JSON.stringify(dirtyFields));
      else window.localStorage.removeItem(PENDING_KEY);
    } catch { /* 本次运行仍可同步到后端。 */ }
  }

  function setSyncMessage(message) {
    syncMessage = message;
    if (studio) studio.querySelector('.appearance-sync').textContent = message;
  }

  function flushRemote() {
    clearTimeout(saveTimer);
    if (saving) return saving.then(() => flushRemote());
    if (!pending || !remoteReady) return Promise.resolve(false);
    const snapshot = pending;
    pending = null;
    saving = (async () => {
      try {
        const response = await window.fetch(ENDPOINT, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(snapshot),
          keepalive: true,
        });
        if (!response.ok) throw new Error('外观同步失败');
        if (!pending) {
          dirtyFields = {};
          savePending();
          setSyncMessage('');
        }
        return true;
      } catch {
        setSyncMessage('外观暂未同步，下次打开时会重试。');
        return false;
      } finally {
        saving = null;
      }
    })();
    return saving;
  }

  function queueRemote() {
    savePending();
    if (!remoteReady) return;
    pending = getState();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(flushRemote, 250);
  }

  function renderAppearance() {
    const mode = effectiveMode(state.theme_mode);
    root.dataset.theme = state.theme_mode;
    root.dataset.colorStyle = state.color_style;
    root.setAttribute('data-button-style', state.button_style);
    root.removeAttribute('data-accent');
    const tokens = state.color_style === 'custom' ? deriveCustomTokens(state.custom_colors, mode) : {};
    for (const token of customTokens) {
      if (!Object.hasOwn(tokens, token)) root.style.removeProperty(token);
    }
    customTokens.clear();
    for (const [token, value] of Object.entries(tokens)) {
      root.style.setProperty(token, value);
      customTokens.add(token);
    }

    const toggle = document.getElementById('btn-theme');
    if (toggle) {
      toggle.title = mode === 'dark' ? '切换到白天模式' : '切换到黑夜模式';
      toggle.setAttribute('aria-label', toggle.title);
      toggle.querySelector('path')?.setAttribute('d', mode === 'dark'
        ? 'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5'
        : 'M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11z');
    }
    const status = document.getElementById('status-theme');
    if (status) status.textContent = `theme: ${state.theme_mode}`;
    document.querySelectorAll('input[name="settings-theme"]').forEach(radio => {
      radio.checked = radio.value === state.theme_mode;
    });
    updateStudio(tokens);
  }

  function applyAppearance(next = {}, { persistLocal = true, persistRemote = true } = {}) {
    const patch = appearancePatch(next);
    state = mergeAppearance(state, patch);
    renderAppearance();
    if (persistLocal) saveLocal();
    if (persistRemote && Object.keys(patch).length) {
      dirtyFields = mergeAppearance(dirtyFields, patch);
      queueRemote();
    }
    return getState();
  }

  function toggleDayNight() {
    return applyAppearance({ theme_mode: effectiveMode(state.theme_mode) === 'dark' ? 'light' : 'dark' });
  }

  function applyAccent(value, { explicit = false } = {}) {
    // 旧版设置导入会回放 accent_color，即使用户只导入了其他设置。
    if (!explicit || !value) return;
    const accent = normalizeHex(value, Object.hasOwn(LEGACY_ACCENTS, value) ? LEGACY_ACCENTS[value] : null);
    const preset = Object.entries(PRESETS).find(([id, colors]) => id !== 'custom' &&
      (id === value || colors.light[2] === accent || colors.dark[2] === accent));
    if (preset) {
      if (preset[0] !== state.color_style) return applyAppearance({ color_style: preset[0] });
      return;
    }
    const colors = editingColors();
    if (accent && accent !== colors.accent) {
      // 编辑旧版色值时，自定义配色沿用其余颜色，预设则用当前配色初始化。
      return applyAppearance({ color_style: 'custom', custom_colors: state.color_style === 'custom'
        ? { accent } : { ...colors, accent } });
    }
  }

  function reset() {
    applyAppearance(DEFAULTS);
    return remoteReady ? flushRemote() : startup.then(flushRemote);
  }

  async function hydrateRemote(legacyMode) {
    if (!window.fetch) return;
    try {
      const response = await window.fetch(ENDPOINT);
      if (!response.ok) throw new Error('外观读取失败');
      const data = await response.json();
      const remote = appearancePatch(data?.appearance);
      if (!remote.theme_mode || !remote.color_style) throw new Error('外观设置无效');

      // 默认后端记录与旧版主题同时存在时，迁移用户已经选过的主题。
      if (legacyMode && !dirtyFields.theme_mode && remote.theme_mode === 'light' && remote.color_style === 'monochrome') {
        dirtyFields.theme_mode = legacyMode;
      }
      // PUT 会替换整份偏好。先接收远端，再叠加尚未同步的字段。
      applyAppearance(mergeAppearance(remote, dirtyFields), { persistRemote: false });
      remoteReady = true;
      if (Object.keys(dirtyFields).length) queueRemote();
    } catch {
      setSyncMessage('无法读取已保存的外观。当前窗口仍可使用本机配色。');
    }
  }

  function editingColors() {
    const mode = effectiveMode(state.theme_mode);
    if (state.color_style === 'custom' || Object.keys(COLOR_FIELDS).some(key =>
      state.custom_colors[key] !== DEFAULTS.custom_colors[key])) return state.custom_colors;
    const [bg, surface, accent] = PRESETS[state.color_style][mode];
    return { bg, surface, accent, text: pickContrastColor(bg) };
  }

  function updateStudio(tokens) {
    if (!studio) return;
    const mode = effectiveMode(state.theme_mode);
    studio.querySelectorAll('[data-mode]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.mode === state.theme_mode));
    });
    studio.querySelectorAll('[data-button-style]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.buttonStyle === state.button_style));
    });
    studio.querySelectorAll('[data-preset]').forEach(button => {
      const id = button.dataset.preset;
      const swatches = id === 'custom' ? [state.custom_colors.bg, state.custom_colors.surface, state.custom_colors.accent]
        : PRESETS[id][mode];
      button.setAttribute('aria-pressed', String(id === state.color_style));
      button.querySelectorAll('.appearance-swatch').forEach((swatch, index) => {
        swatch.style.backgroundColor = swatches[index];
      });
    });
    const custom = state.color_style === 'custom';
    studio.querySelector('.appearance-colors').hidden = !custom;
    studio.querySelectorAll('input[type="color"]').forEach(input => {
      const value = state.custom_colors[input.name];
      if (input.value !== value) input.value = value;
    });
    studio.querySelector('.appearance-contrast').hidden = !custom ||
      (tokens['--fg'] === state.custom_colors.text && tokens['--bg-elevated'] === state.custom_colors.surface);
    if (!studio.hidden) positionStudio();
  }

  function positionStudio() {
    const margin = 12;
    const rect = studioAnchor?.getBoundingClientRect();
    const width = studio.offsetWidth;
    const height = studio.offsetHeight;
    const side = rect && rect.right + width + margin * 2 <= window.innerWidth;
    const x = side ? rect.right + 8 : rect ? rect.left : (window.innerWidth - width) / 2;
    const y = rect ? (side ? rect.top : rect.bottom + 8) : (window.innerHeight - height) / 2;
    studio.style.left = Math.max(margin, Math.min(x, window.innerWidth - width - margin)) + 'px';
    studio.style.top = Math.max(margin, Math.min(y, window.innerHeight - height - margin)) + 'px';
  }

  function closeStudio(restoreFocus = true) {
    if (!studio || studio.hidden) return;
    studio.hidden = true;
    studioAnchor?.setAttribute('aria-expanded', 'false');
    if (restoreFocus) studioAnchor?.focus();
  }

  function createStudio() {
    const panel = document.createElement('section');
    panel.id = 'appearance-studio';
    panel.className = 'appearance-popover';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-labelledby', 'appearance-title');
    panel.hidden = true;
    panel.innerHTML = `
      <header class="appearance-header">
        <h2 id="appearance-title">🎨 外观与配色风格</h2>
        <button type="button" data-close aria-label="关闭配色面板">×</button>
      </header>
      <div class="appearance-modes" role="group" aria-label="主题模式">
        ${Object.entries(MODES).map(([id, label]) => `<button type="button" data-mode="${id}">${label}</button>`).join('')}
      </div>
      <section class="appearance-button-styles" aria-labelledby="appearance-button-title">
        <h3 id="appearance-button-title">按钮风格</h3>
        <div class="appearance-button-options">
          ${Object.entries(BUTTON_STYLES).map(([id, label]) => `<button type="button" data-button-style="${id}">${label}</button>`).join('')}
        </div>
      </section>
      ${Object.entries(PRESET_GROUPS).map(([group, title]) => `
        <section class="appearance-preset-group" aria-labelledby="appearance-${group}-title">
          <h3 id="appearance-${group}-title">${title}</h3>
          <div class="appearance-presets">
            ${Object.entries(PRESETS).filter(([, preset]) => preset.group === group).map(([id, { label }]) => `
              <button type="button" data-preset="${id}">
                <span class="appearance-swatches" aria-hidden="true">
                  <i class="appearance-swatch"></i><i class="appearance-swatch"></i><i class="appearance-swatch"></i>
                </span>
                <span>${label}</span>
              </button>`).join('')}
          </div>
        </section>`).join('')}
      <div class="appearance-colors" role="group" aria-label="自定义颜色">
        ${Object.entries(COLOR_FIELDS).map(([name, label]) => `
          <label>${label}<input type="color" name="${name}"></label>`).join('')}
      </div>
      <p class="appearance-contrast" hidden>已微调显示颜色，使画布和卡片的文字达到 4.5:1 对比度。</p>
      <footer class="appearance-footer">
        <button type="button" data-reset>恢复默认黑白</button>
        <span class="appearance-sync" role="status"></span>
      </footer>`;
    panel.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.hasAttribute('data-close')) closeStudio();
      if (button.hasAttribute('data-reset')) reset();
      if (button.dataset.mode) applyAppearance({ theme_mode: button.dataset.mode });
      if (button.dataset.buttonStyle) applyAppearance({ button_style: button.dataset.buttonStyle });
      if (button.dataset.preset) {
        const color_style = button.dataset.preset;
        applyAppearance({ color_style, ...(color_style === 'custom' && { custom_colors: editingColors() }) });
      }
    });
    panel.addEventListener('input', event => {
      const input = event.target;
      if (!Object.hasOwn(COLOR_FIELDS, input.name)) return;
      applyAppearance({ color_style: 'custom', custom_colors: { [input.name]: input.value } });
    });
    document.body.append(panel);
    return panel;
  }

  function openStudio(anchorEl) {
    if (!anchorEl) {
      const trigger = document.getElementById('btn-appearance');
      anchorEl = trigger?.getClientRects().length ? trigger : document.getElementById('shell-runtime-pill');
    }
    if (studio && !studio.hidden && anchorEl === studioAnchor) {
      closeStudio();
      return;
    }
    if (studio && !studio.hidden) closeStudio(false);
    studio ??= createStudio();
    studioAnchor = anchorEl;
    studioAnchor?.setAttribute('aria-expanded', 'true');
    renderAppearance();
    setSyncMessage(syncMessage);
    studio.hidden = false;
    positionStudio();
    studio.querySelector('[data-mode][aria-pressed="true"]').focus();
  }

  function mountTrigger() {
    const theme = document.getElementById('btn-theme');
    if (!theme) return;
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.id = 'btn-appearance';
    trigger.className = 'activity-btn shell-utility appearance-trigger-btn';
    trigger.title = '外观与配色风格';
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', 'appearance-studio');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 0 0 0 18h1.4a1.6 1.6 0 0 0 1.2-2.7 1.6 1.6 0 0 1 1.2-2.7H18a3 3 0 0 0 3-3A9 9 0 0 0 12 3Z"/><path d="M7.5 11h.01M10 7.5h.01M14 7.5h.01M17 10.5h.01" stroke-width="2.5"/></svg><span>配色风格</span>';
    trigger.addEventListener('click', () => openStudio(trigger));
    theme.after(trigger);
  }

  window.Appearance = {
    PRESETS, BUTTON_STYLES, normalizeHex, relativeLuminance, pickContrastColor, deriveCustomTokens,
    applyAppearance, toggleDayNight, openStudio, getState, applyAccent, reset,
  };
  window.cycleTheme = toggleDayNight;

  let cached;
  try { cached = JSON.parse(readLocal(STORAGE_KEY)); } catch { /* 使用旧版主题或默认值。 */ }
  const legacy = readLocal('theme');
  const legacyMode = !cached && Object.hasOwn(MODES, legacy) ? legacy : null;
  applyAppearance(cached || { theme_mode: legacyMode || 'light' }, { persistLocal: false, persistRemote: false });
  try {
    const unsynced = readLocal(PENDING_KEY);
    // 兼容原先用单个标记记录整份未同步偏好的缓存。
    dirtyFields = unsynced === '1' && cached ? appearancePatch(cached) : appearancePatch(JSON.parse(unsynced));
    if (Object.keys(dirtyFields).length) {
      applyAppearance(dirtyFields, { persistLocal: false, persistRemote: false });
    }
  } catch { /* 无有效的待同步设置。 */ }
  mountTrigger();
  const startup = hydrateRemote(legacyMode);

  media?.addEventListener('change', () => {
    if (state.theme_mode === 'system') renderAppearance();
  });
  document.addEventListener('click', event => {
    if (studio && !studio.hidden && !studio.contains(event.target) && !studioAnchor?.contains(event.target)) {
      closeStudio(false);
    }
  }, true);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && studio && !studio.hidden) {
      event.preventDefault();
      event.stopImmediatePropagation();
      closeStudio();
    }
  }, true);
  window.addEventListener('resize', () => {
    if (studio && !studio.hidden) positionStudio();
  });
  window.addEventListener('pagehide', () => {
    if (pending) flushRemote();
  });
})();
