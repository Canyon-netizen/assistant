// app/frontend/js/shortcuts.js (A-024-1)
// 快捷键核心逻辑：默认表 / 自定义存储 / 组合键捕获与校验 / 全局绑定
//
// 设计要点：
// - 组合键统一用 "Mod+Shift+T" 这样的字符串表示，其中 Mod = macOS 的 Cmd、其它平台的 Ctrl。
// - 自定义内容存 localStorage（键名 ra.shortcuts），结构：
//     { v: 1, overrides: { [id]: combo }, customs: [ { id, label, combo } ] }
// - applyShortcuts() 把生效后的快捷键绑定到 document 上，幂等、可被其它模块调用。
// - 全程不依赖任何第三方库；localStorage 不可用时自动降级为内存存储。

(function (global) {
  'use strict';

  // ────────────────────────── 常量 ──────────────────────────

  const STORAGE_KEY = 'ra.shortcuts';
  const STORAGE_VERSION = 1;

  /** 修饰键（含平台无关别名 Mod） */
  const MODIFIERS = ['Mod', 'Ctrl', 'Meta', 'Alt', 'Shift'];

  /** 修饰键排序权重（主键权重为 99，永远排最后） */
  const MODIFIER_ORDER = { Mod: 0, Ctrl: 1, Meta: 2, Alt: 3, Shift: 4 };

  /** 纯修饰键：单独按下时不算一个完整组合 */
  const PURE_MODIFIER_KEYS = [
    'Control', 'Shift', 'Alt', 'Meta', 'CapsLock', 'Fn', 'AltGraph', 'OS', 'Dead',
  ];

  /** 允许单独使用（无需修饰键）的特殊键：避免吞掉正常输入 */
  const STANDALONE_KEYS = [
    'Esc', 'Enter', 'Tab', 'Space', 'Backspace', 'Delete', 'Insert',
    'Home', 'End', 'PageUp', 'PageDown', 'Up', 'Down', 'Left', 'Right',
    'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12',
  ];

  /** 事件 key → 规范键名 */
  const KEY_ALIAS = {
    'Escape': 'Esc',
    'ArrowUp': 'Up',
    'ArrowDown': 'Down',
    'ArrowLeft': 'Left',
    'ArrowRight': 'Right',
    ' ': 'Space',
  };

  /** 显示名映射（macOS 用符号，其它平台用文字） */
  const MAC_SYMBOL = { Mod: '⌘', Shift: '⇧', Alt: '⌥', Ctrl: 'Ctrl', Meta: 'Meta' };
  const PC_LABEL = { Mod: 'Ctrl', Shift: 'Shift', Alt: 'Alt', Ctrl: 'Ctrl', Meta: 'Meta' };

  /** 默认快捷键表（本表是唯一事实来源，UI 与绑定都读它）
   *
   * 约束：表里每一项都必须能落到一个**真实存在**的全局函数（见 ACTIONS）。
   * 历史上这里挂着 'search' / 'toggle-sidebar' 两项，本应用既没有会话搜索条
   * 也没有可收起的侧栏，按下去只会静默派发一个没人听的 CustomEvent，已移除。
   * ⌘K 交回系统（macOS 上是聚焦搜索），聚焦输入框统一用 ⌘/ 。 */
  const DEFAULT_SHORTCUTS = [
    { id: 'send-message',   label: '发送消息',   combo: 'Mod+Enter',       allowInInput: true },
    { id: 'newline',        label: '换行',       combo: 'Shift+Enter',     allowInInput: true, native: true },
    { id: 'new-session',    label: '新建会话',   combo: 'Mod+N' },
    { id: 'open-settings',  label: '打开设置',   combo: 'Mod+,' },
    { id: 'toggle-theme',   label: '切换主题',   combo: 'Mod+Shift+T' },
    { id: 'toggle-monitor', label: '运行时监控', combo: 'Mod+B' },
    { id: 'focus-input',    label: '聚焦输入框', combo: 'Mod+/' },
    { id: 'close-modal',    label: '关闭弹窗',   combo: 'Esc',             allowInInput: true, native: true },
    { id: 'show-shortcuts', label: '快捷键帮助', combo: 'Mod+Shift+/' },
  ];

  /**
   * 动作表：把快捷键 id 落到已有全局函数上；找不到就派发 CustomEvent，绝不抛错。
   * 注意每个候选名都是本应用真实存在的全局（chat.js / index.html inline）。
   */
  const ACTIONS = {
    'send-message':   function () { return callFirst(['sendMessage', 'sendChatMessage']); },
    'new-session':    function () { return callFirst(['createNewSession', 'newSession', 'newChat', 'createSession']); },
    'open-settings':  function () { return callFirst(['openSettings']); },
    'toggle-theme':   function () { return callFirst(['cycleTheme', 'toggleTheme', 'switchTheme']); },
    'toggle-monitor': function () { return callFirst(['openMonitor']); },
    'focus-input':    function () { return callFirst(['focusInput']) || focusBySelector('#input, #message-input, textarea'); },
    'close-modal':    function () { return callFirst(['closeSettings', 'closeMonitor', 'closeModal', 'closeDialog']); },
    'show-shortcuts': function () { return callFirst(['showShortcutsHelp', 'openShortcutsHelp']) || hint(shortcutSummary()); },
  };

  /**
   * 可见兜底：没有对应能力的快捷键也必须给出提示，不允许按下去毫无反应。
   * 优先用 util.js 的 showToast（带 3.2s 时长），否则退到 console。
   */
  function hint(text) {
    if (typeof global.showToast === 'function') {
      try {
        global.showToast(text, { type: 'warn', duration: 3200 });
        return true;
      } catch (e) { /* 落到 console */ }
    }
    console.warn('[shortcuts]', text);
    return true;
  }

  /** 生效表拼成一行人类可读的快捷键清单（给「快捷键帮助」用） */
  function shortcutSummary() {
    return getEffectiveShortcuts()
      .map(function (i) { return formatShortcutText(i.combo) + ' ' + i.label; })
      .join(' · ');
  }

  // ────────────────────────── 工具函数 ──────────────────────────

  /** 是否 macOS（Cmd 平台） */
  function isMac() {
    try {
      const p = (global.navigator && (global.navigator.platform || global.navigator.userAgent)) || '';
      return /mac|iphone|ipad|ipod/i.test(p);
    } catch (e) {
      return false;
    }
  }

  /** 当前平台标识 */
  function getPlatform() {
    return isMac() ? 'mac' : 'other';
  }

  /** HTML 转义（所有插入 innerHTML 的用户数据都必须过这里） */
  function escapeHtml(str) {
    return String(str === undefined || str === null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /** 元素是否为可输入区域（在里面应放行打字） */
  function isEditable(el) {
    if (!el || !el.tagName) return false;
    const tag = el.tagName.toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (el.isContentEditable) return true;
    return false;
  }

  /** 按选择器聚焦第一个可见元素 */
  function focusBySelector(selector) {
    try {
      const el = global.document.querySelector(selector);
      if (el && typeof el.focus === 'function') { el.focus(); return true; }
    } catch (e) { /* 忽略 */ }
    return false;
  }

  /** 依次尝试调用全局函数，返回是否调用成功 */
  function callFirst(names) {
    for (let i = 0; i < names.length; i++) {
      const fn = global[names[i]];
      if (typeof fn === 'function') {
        try { fn(); return true; } catch (e) {
          console.warn('[shortcuts] 执行 ' + names[i] + ' 失败:', e.message);
        }
      }
    }
    return false;
  }

  /** 修饰键排序比较函数 */
  function compareToken(a, b) {
    const wa = MODIFIER_ORDER[a] === undefined ? 99 : MODIFIER_ORDER[a];
    const wb = MODIFIER_ORDER[b] === undefined ? 99 : MODIFIER_ORDER[b];
    return wa - wb;
  }

  /** KeyboardEvent.key → 规范键名；纯修饰键返回 null */
  function normalizeKeyName(key) {
    if (key === undefined || key === null || key === '') return null;
    if (PURE_MODIFIER_KEYS.indexOf(key) !== -1) return null;
    if (KEY_ALIAS[key]) return KEY_ALIAS[key];
    if (key.length === 1) return key.toUpperCase();
    return key;
  }

  // ────────────────────────── 组合键解析 / 校验 ──────────────────────────

  /** 键盘事件 → 规范组合键字符串（如 "Mod+Shift+T"）；纯修饰键按下返回 null */
  function eventToShortcut(e) {
    if (!e) return null;
    const mainKey = normalizeKeyName(e.key);
    if (!mainKey) return null;

    const mac = isMac();
    const parts = [];
    if (mac ? e.metaKey : e.ctrlKey) {
      parts.push('Mod');
    } else if (!mac && e.metaKey) {
      parts.push('Meta');
    }
    if (mac && e.ctrlKey) parts.push('Ctrl'); // macOS 上显式按 Ctrl
    if (e.altKey) parts.push('Alt');
    if (e.shiftKey) parts.push('Shift');
    parts.push(mainKey);

    return parts.sort(compareToken).join('+');
  }

  /** 组合键 → { mods, key } */
  function parseShortcut(combo) {
    const parts = String(combo || '').split('+').filter(function (p) { return p !== ''; });
    const key = parts.length ? parts[parts.length - 1] : null;
    const mods = parts.length ? parts.slice(0, -1) : [];
    return { mods: mods, key: key, parts: parts };
  }

  /**
   * 校验组合键是否合法。
   * 规则：至少一个主键；主键不能是修饰键；可打印单字符必须配 Mod/Ctrl/Meta/Alt（Shift 不算）。
   * @returns {{valid: boolean, reason?: string}}
   */
  function validateShortcut(combo) {
    if (typeof combo !== 'string' || combo.trim() === '') {
      return { valid: false, reason: '请先按下快捷键组合' };
    }
    const parsed = parseShortcut(combo);
    if (!parsed.key) {
      return { valid: false, reason: '不能只有修饰键，请再按一个主键' };
    }
    if (MODIFIERS.indexOf(parsed.key) !== -1) {
      return { valid: false, reason: '不能只有修饰键，请再按一个主键' };
    }
    const badMod = parsed.mods.filter(function (m) { return MODIFIERS.indexOf(m) === -1; });
    if (badMod.length) {
      return { valid: false, reason: '无法识别的组合键：' + escapeHtml(badMod.join('+')) };
    }
    const hasStrongMod = parsed.mods.some(function (m) {
      return m === 'Mod' || m === 'Ctrl' || m === 'Meta' || m === 'Alt';
    });
    const isSingleChar = parsed.key.length === 1;
    if (isSingleChar && !hasStrongMod) {
      return { valid: false, reason: '单个字符需搭配 Cmd/Ctrl 或 Alt，否则会挡住正常输入' };
    }
    if (!isSingleChar && !hasStrongMod && STANDALONE_KEYS.indexOf(parsed.key) === -1) {
      return { valid: false, reason: '该按键需要搭配修饰键（Cmd/Ctrl/Alt/Shift）' };
    }
    return { valid: true };
  }

  /** 校验的布尔封装 */
  function isValidShortcut(combo) {
    return validateShortcut(combo).valid;
  }

  /** 组合键 → kbd 显示片段数组（平台相关） */
  function formatShortcut(combo) {
    const mac = isMac();
    const table = mac ? MAC_SYMBOL : PC_LABEL;
    return parseShortcut(combo).parts.map(function (token) {
      if (token.length === 1) return token;
      if (table[token]) return table[token];
      return token;
    });
  }

  /** 组合键 → HTML（`<kbd>` 片段），输入已做转义 */
  function formatShortcutHtml(combo) {
    return formatShortcut(combo).map(function (t) {
      return '<kbd class="sc-kbd">' + escapeHtml(t) + '</kbd>';
    }).join('<span class="sc-plus">+</span>');
  }

  /** 组合键 → 纯文本（写进输入框/提示语）；与表格 kbd 显示保持同一套记号 */
  function formatShortcutText(combo) {
    return formatShortcut(combo).join('+');
  }

  // ────────────────────────── 存储 ──────────────────────────

  /** localStorage 是否可用 */
  let storageOK = true;
  function safeGet(key) {
    try { return global.localStorage.getItem(key); } catch (e) { storageOK = false; return null; }
  }
  function safeSet(key, value) {
    try { global.localStorage.setItem(key, value); } catch (e) { storageOK = false; }
  }

  /** 内存降级存储（localStorage 不可用时） */
  let memoryStore = null;

  function emptyStore() {
    return { v: STORAGE_VERSION, overrides: {}, customs: [] };
  }

  /** 读取自定义存储（含旧数据/脏数据兜底） */
  function loadShortcutStore() {
    const raw = safeGet(STORAGE_KEY);
    if (!raw) return memoryStore || emptyStore();
    try {
      const data = JSON.parse(raw);
      const store = emptyStore();
      if (data && typeof data === 'object') {
        if (data.overrides && typeof data.overrides === 'object') {
          Object.keys(data.overrides).forEach(function (k) {
            const v = data.overrides[k];
            if (typeof v === 'string' && isValidShortcut(v)) store.overrides[k] = v;
          });
        }
        if (Array.isArray(data.customs)) {
          data.customs.forEach(function (c) {
            if (c && typeof c === 'object' && typeof c.combo === 'string' && isValidShortcut(c.combo)) {
              store.customs.push({
                id: String(c.id || ('custom_' + Math.random().toString(36).slice(2, 8))),
                label: String(c.label || '自定义操作'),
                combo: c.combo,
              });
            }
          });
        }
      }
      memoryStore = store;
      return store;
    } catch (e) {
      console.warn('[shortcuts] 自定义快捷键数据损坏，已回退默认:', e.message);
      return emptyStore();
    }
  }

  /** 写入自定义存储 */
  function saveShortcutStore(store) {
    memoryStore = store;
    safeSet(STORAGE_KEY, JSON.stringify(store));
    return true;
  }

  // ────────────────────────── 生效表 / 增删改 ──────────────────────────

  /** 默认表（副本，防止外部改坏常量） */
  function getDefaultShortcuts() {
    return DEFAULT_SHORTCUTS.map(function (d) { return Object.assign({}, d); });
  }

  function findDefault(id) {
    for (let i = 0; i < DEFAULT_SHORTCUTS.length; i++) {
      if (DEFAULT_SHORTCUTS[i].id === id) return DEFAULT_SHORTCUTS[i];
    }
    return null;
  }

  /**
   * 生效快捷键表：默认表 + overrides + customs。
   * 每项含 kind: 'default' | 'overridden' | 'custom'
   */
  function getEffectiveShortcuts() {
    const store = loadShortcutStore();
    const list = DEFAULT_SHORTCUTS.map(function (d) {
      const overridden = !!store.overrides[d.id];
      return Object.assign({}, d, {
        combo: overridden ? store.overrides[d.id] : d.combo,
        kind: overridden ? 'overridden' : 'default',
      });
    });
    store.customs.forEach(function (c) {
      list.push({ id: c.id, label: c.label, combo: c.combo, kind: 'custom' });
    });
    return list;
  }

  /** 冲突检测：返回已占用该组合键的项（排除 excludeId） */
  function findConflict(combo, excludeId) {
    const list = getEffectiveShortcuts();
    for (let i = 0; i < list.length; i++) {
      if (list[i].id === excludeId) continue;
      if (list[i].combo === combo) return list[i];
    }
    return null;
  }

  /**
   * 新增/覆盖一条快捷键。
   * 若 id 命中默认条目则写 overrides（覆盖），否则写 customs（新增）。
   */
  function setShortcut(id, combo, label) {
    const check = validateShortcut(combo);
    if (!check.valid) return { ok: false, reason: check.reason };

    const conflict = findConflict(combo, id);
    if (conflict) {
      return { ok: false, reason: '与「' + conflict.label + '」重复：' + formatShortcutText(combo) };
    }

    const store = loadShortcutStore();
    if (findDefault(id)) {
      store.overrides[id] = combo;
    } else {
      const exist = store.customs.filter(function (c) { return c.id === id; })[0];
      if (exist) {
        exist.combo = combo;
        if (label) exist.label = label;
      } else {
        store.customs.push({
          id: id || ('custom_' + Math.random().toString(36).slice(2, 8)),
          label: label || '自定义操作',
          combo: combo,
        });
      }
    }
    saveShortcutStore(store);
    return { ok: true };
  }

  /** 新增一条自定义快捷键 */
  function addCustomShortcut(label, combo) {
    const text = String(label || '').trim();
    if (!text) return { ok: false, reason: '请填写操作名称' };
    const id = 'custom_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    return setShortcut(id, combo, text);
  }

  /** 删除一条自定义快捷键（或撤销一条覆盖） */
  function removeShortcut(id) {
    const store = loadShortcutStore();
    if (store.overrides[id]) delete store.overrides[id];
    store.customs = store.customs.filter(function (c) { return c.id !== id; });
    saveShortcutStore(store);
    return true;
  }

  /** 恢复默认：清空全部自定义 */
  function resetShortcuts() {
    saveShortcutStore(emptyStore());
    return true;
  }

  // ────────────────────────── 全局绑定 ──────────────────────────

  /** 已绑定的处理器引用（保证 applyShortcuts 幂等） */
  let boundHandler = null;

  /**
   * 把生效后的快捷键绑定到 document 上。幂等：重复调用只保留一份。
   * @returns {function} 解绑函数
   */
  function applyShortcuts() {
    if (typeof global.document === 'undefined') return function () {};

    // 先解绑旧的，避免重复触发
    if (boundHandler) {
      global.document.removeEventListener('keydown', boundHandler, true);
      boundHandler = null;
    }

    const list = getEffectiveShortcuts();
    const comboMap = {};
    list.forEach(function (item) {
      if (item.native) return; // Enter / Esc 等交给原生与业务逻辑，不全局拦截
      comboMap[item.combo] = item;
    });

    boundHandler = function (e) {
      // 只认单键，忽略输入法组合态
      if (e.isComposing || e.keyCode === 229) return;

      const combo = eventToShortcut(e);
      if (!combo) return;

      const item = comboMap[combo];
      if (!item) return;

      // 在输入框里打字时，只放行明确声明的 allowInInput 动作
      if (isEditable(e.target) && !item.allowInInput) return;

      e.preventDefault();
      e.stopPropagation();
      runShortcutAction(item);
    };

    global.document.addEventListener('keydown', boundHandler, true);
    return function () {
      if (boundHandler) {
        global.document.removeEventListener('keydown', boundHandler, true);
        boundHandler = null;
      }
    };
  }

  /** 执行某个快捷键对应的动作（找不到就派发事件，绝不崩） */
  function runShortcutAction(item) {
    const handler = ACTIONS[item.id];
    let handled = false;
    if (typeof handler === 'function') {
      handled = !!handler();
    }
    if (!handled) {
      try {
        global.document.dispatchEvent(new CustomEvent('ra:shortcut', {
          detail: { id: item.id, label: item.label, combo: item.combo },
        }));
      } catch (e) { /* 老浏览器无 CustomEvent，忽略 */ }
    }
    return handled;
  }

  // ────────────────────────── 捕获输入 ──────────────────────────

  /** 当前捕获中的修饰键（仅按修饰键时给出实时提示） */
  let capturingMods = [];

  /**
   * 绑定捕获输入框：真实捕获组合键、阻止默认行为、过滤纯修饰键。
   * @param {HTMLInputElement} input
   */
  function initShortcutCapture(input) {
    if (!input || input.__raCaptureBound) return;
    input.__raCaptureBound = true;

    input.addEventListener('keydown', function (e) {
      e.preventDefault();
      e.stopPropagation();

      // Esc 取消捕获，而不是把 Esc 当成快捷键
      if (e.key === 'Escape') {
        capturingMods = [];
        input.value = '';
        input.dataset.combo = '';
        input.dataset.pending = '';
        input.blur();
        return;
      }
      // 退格清空
      if (e.key === 'Backspace') {
        capturingMods = [];
        input.value = '';
        input.dataset.combo = '';
        input.dataset.pending = '';
        return;
      }

      const mac = isMac();
      const mods = [];
      if (mac ? e.metaKey : e.ctrlKey) mods.push('Mod');
      if (e.altKey) mods.push('Alt');
      if (e.shiftKey) mods.push('Shift');

      const mainKey = normalizeKeyName(e.key);
      if (!mainKey) {
        // 纯修饰键：只给实时提示（形如 "Cmd+Shift+"），不算一个完整组合
        capturingMods = mods;
        input.dataset.pending = mods.join('+');
        input.value = mods.length ? (formatShortcutText(mods.join('+')) + '+') : '';
        return;
      }

      // 完整组合：定稿
      const combo = eventToShortcut(e) || '';
      capturingMods = [];
      input.dataset.pending = '';
      input.dataset.combo = combo;
      input.value = formatShortcutText(combo);
    });

    // 失焦时收尾：清掉半截组合的残留状态
    input.addEventListener('blur', function () {
      capturingMods = [];
      input.dataset.pending = '';
    });
  }

  // ────────────────────────── 初始化 ──────────────────────────

  /** 默认自动绑定（如需自行控制可设 window.RA_SHORTCUTS_MANUAL = true） */
  function autoInit() {
    applyShortcuts();
    if (!storageOK) {
      console.warn('[shortcuts] localStorage 不可用，自定义快捷键仅在本次会话内有效');
    }
  }

  if (typeof global.document !== 'undefined' && !global.RA_SHORTCUTS_MANUAL) {
    if (global.document.readyState === 'loading') {
      global.document.addEventListener('DOMContentLoaded', autoInit);
    } else {
      autoInit();
    }
  }

  // ────────────────────────── 导出 ──────────────────────────

  global.RAShortcuts = {
    STORAGE_KEY: STORAGE_KEY,
    defaults: DEFAULT_SHORTCUTS,
    isMac: isMac,
    getPlatform: getPlatform,
    escapeHtml: escapeHtml,
    isEditable: isEditable,
    normalizeKeyName: normalizeKeyName,
    eventToShortcut: eventToShortcut,
    parseShortcut: parseShortcut,
    validateShortcut: validateShortcut,
    isValidShortcut: isValidShortcut,
    formatShortcut: formatShortcut,
    formatShortcutHtml: formatShortcutHtml,
    formatShortcutText: formatShortcutText,
    getDefaultShortcuts: getDefaultShortcuts,
    getEffectiveShortcuts: getEffectiveShortcuts,
    shortcutSummary: shortcutSummary,
    loadShortcutStore: loadShortcutStore,
    findConflict: findConflict,
    setShortcut: setShortcut,
    addCustomShortcut: addCustomShortcut,
    removeShortcut: removeShortcut,
    resetShortcuts: resetShortcuts,
    applyShortcuts: applyShortcuts,
    runShortcutAction: runShortcutAction,
    initShortcutCapture: initShortcutCapture,
  };

  // 扁平导出，方便其它模块直接调用（applyShortcuts 等）
  global.applyShortcuts = applyShortcuts;
  global.getEffectiveShortcuts = getEffectiveShortcuts;
  global.isValidShortcut = isValidShortcut;
  global.eventToShortcut = eventToShortcut;
  global.formatShortcutText = formatShortcutText;
  global.initShortcutCapture = initShortcutCapture;
})(typeof window !== 'undefined' ? window : this);
