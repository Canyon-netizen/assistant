/* 统一 24x24 几何 SVG 图标系统（取代零散原始 emoji 与不一致内联画布）。 */
(() => {
  'use strict';

  if (typeof window.RAIcons !== 'undefined') return;

  const PATHS = Object.freeze({
    // 导航与工作区
    'today': '<rect x="3" y="3" width="7.5" height="7.5" rx="1.8"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="1.8"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="1.8"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.8"/>',
    'clock': '<circle cx="12" cy="12" r="9"/><path d="M12 7.5V12l3.2 2"/>',
    'library': '<path d="M4 19.5V5.5A2.5 2.5 0 0 1 6.5 3H19v16H6.5a2.5 2.5 0 0 0-2.5 2.5Z"/><path d="M8 7h7M8 11h5"/>',
    'blocks': '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M17.5 14v7M14 17.5h7"/>',
    'chat': '<path d="M21 14.5a2.5 2.5 0 0 1-2.5 2.5H8l-4.5 4V5.5A2.5 2.5 0 0 1 6 3h12.5A2.5 2.5 0 0 1 21 5.5Z"/>',
    'messages-square': '<path d="M14 9a2 2 0 0 1-2 2H6l-3 3V5a2 2 0 0 1 2-2h7a2 2 0 0 1 2 2Z"/><path d="M18 9h1a2 2 0 0 1 2 2v10l-3-3h-6a2 2 0 0 1-2-2v-1"/>',
    'folder': '<path d="M3 7a2 2 0 0 1 2-2h4.2l2 2.2H19a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    'folder-classify': '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="M9 12.5h6M12 10v5"/>',
    'compass': '<circle cx="12" cy="12" r="9"/><polygon points="15.8 8.2 13.7 13.7 8.2 15.8 10.3 10.3 15.8 8.2"/>',
    'book-open': '<path d="M2.5 5.5A2.5 2.5 0 0 1 5 3h5a2 2 0 0 1 2 2v14.5a1.8 1.8 0 0 0-1.8-1.5H5a2.5 2.5 0 0 1-2.5-2.5Z"/><path d="M21.5 5.5A2.5 2.5 0 0 0 19 3h-5a2 2 0 0 0-2 2v14.5a1.8 1.8 0 0 1 1.8-1.5H19a2.5 2.5 0 0 0 2.5-2.5Z"/>',
    'pen-tool': '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    'terminal': '<path d="m4.5 17 5.5-5-5.5-5"/><path d="M12 18h7.5"/>',
    'server': '<rect x="3" y="4" width="18" height="6" rx="1.8"/><rect x="3" y="14" width="18" height="6" rx="1.8"/><path d="M7 7h.01M7 17h.01M11 7h6M11 17h6"/>',
    'bot': '<rect x="4.5" y="7" width="15" height="12" rx="3"/><path d="M12 7V4M9.5 12h.01M14.5 12h.01M9.5 15.5h5M4.5 12H2.5m19 0h-2"/>',
    'activity': '<path d="M3 12h4l2.5-6.5L14 18.5 16.5 12H21"/>',
    'flag': '<path d="M5 15s1-1 4-1 5 2 8 2 3-1 3-1V4s-1 1-3 1-5-2-8-2-4 1-4 1Z"/><path d="M5 21v-6"/>',
    'panel-left': '<rect x="3" y="4" width="18" height="16" rx="2.2"/><path d="M9 4v16"/>',
    'panel-right': '<rect x="3" y="4" width="18" height="16" rx="2.2"/><path d="M15 4v16"/>',
    'settings': '<circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v2.4M12 18.8v2.4M2.8 12h2.4M18.8 12h2.4M5.5 5.5l1.7 1.7M16.8 16.8l1.7 1.7M5.5 18.5l1.7-1.7M16.8 7.2l1.7-1.7"/>',
    'moon': '<path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a8.5 8.5 0 1 0 11 11Z"/>',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2.5 12h2M19.5 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',

    // 执行、迁移、Harness 与资产
    'cpu-exchange': '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2.5v3.5M15 2.5v3.5M9 18v3.5M15 18v3.5M2.5 9h3.5M2.5 15h3.5M18 9h3.5M18 15h3.5"/><path d="M9.5 12h5m-2-2 2 2-2 2"/>',
    'sliders': '<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="10" cy="18" r="2"/>',
    'layout-edit': '<rect x="3" y="3" width="18" height="18" rx="2.5"/><path d="M3 9h18M9 9v12"/><path d="m14 14 4 4M17.5 13.5l-4 4"/>',
    'workflow': '<rect x="3" y="4" width="6" height="5" rx="1.4"/><rect x="15" y="4" width="6" height="5" rx="1.4"/><rect x="9" y="15" width="6" height="5" rx="1.4"/><path d="M6 9v2.5A1.5 1.5 0 0 0 7.5 13h9a1.5 1.5 0 0 0 1.5-1.5V9M12 13v2"/>',
    'package': '<path d="M12 2.8 20 7.2v9.6l-8 4.4-8-4.4V7.2Z"/><path d="M12 11.6 20 7.2M12 11.6 4 7.2M12 11.6v9.6"/>',
    'shield-check': '<path d="M12 3 4.5 6.2v5.3c0 4.6 3.2 8.2 7.5 9.5 4.3-1.3 7.5-4.9 7.5-9.5V6.2Z"/><path d="m8.8 12.2 2.2 2.2 4.4-4.4"/>',
    'lock': '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7.5a4 4 0 0 1 8 0V11"/>',
    'unlock': '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7.5a4 4 0 0 1 7.6-1.6"/>',
    'download': '<path d="M12 3.5v11.5M7.5 10.5 12 15l4.5-4.5"/><path d="M4 18.5h16"/>',
    'upload': '<path d="M12 15V3.5M7.5 8 12 3.5 16.5 8"/><path d="M4 18.5h16"/>',
    'extract': '<path d="M14 3h7v7"/><path d="M10 14 21 3"/><path d="M19 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h5"/>',
    'layers': '<path d="m12 3 9 4.8-9 4.8-9-4.8Z"/><path d="m3 12.5 9 4.8 9-4.8"/><path d="m3 17 9 4.5 9-4.5"/>',

    // 工具栏、统计卡与高频操作
    'plus': '<path d="M12 5v14M5 12h14"/>',
    'search': '<circle cx="11" cy="11" r="6.8"/><path d="m20 20-3.8-3.8"/>',
    'refresh': '<path d="M20 6v5h-5"/><path d="M4 18v-5h5"/><path d="M19.2 11A7.5 7.5 0 0 0 6.5 6.8L4 9.2M4.8 13a7.5 7.5 0 0 0 12.7 4.2l2.5-2.4"/>',
    'paperclip': '<path d="m16.5 7.5-7.6 7.6a2.3 2.3 0 0 0 3.3 3.3l8-8a4.2 4.2 0 0 0-6-6l-8.2 8.2a6 6 0 0 0 8.5 8.5l6.5-6.5"/>',
    'at-sign': '<circle cx="12" cy="12" r="3.6"/><path d="M15.6 8.4v4.4a2.2 2.2 0 0 0 4.4 0V12a8 8 0 1 0-3.1 6.3"/>',
    'sparkles': '<path d="M12 3l1.7 5.3L19 10l-5.3 1.7L12 17l-1.7-5.3L5 10l5.3-1.7Z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8Z"/>',
    'git-branch': '<circle cx="6.5" cy="6" r="2.2"/><circle cx="17.5" cy="8" r="2.2"/><circle cx="6.5" cy="18" r="2.2"/><path d="M6.5 8.2v7.6M17.5 10.2c0 3.2-2.2 5.3-8.8 5.6"/>',
    'globe': '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a13 13 0 0 1 0 18M12 3a13 13 0 0 0 0 18"/>',
    'award': '<circle cx="12" cy="8.8" r="5.3"/><path d="M8.7 13.2 7.5 21l4.5-2.3 4.5 2.3-1.2-7.8"/>',
    'zap': '<path d="M13.2 2.8 4.8 13.2h6.3L10 21.2l9.2-11h-6.4Z"/>',
    'calendar': '<rect x="3.5" y="4.5" width="17" height="16" rx="2"/><path d="M8 2.8v3.4M16 2.8v3.4M3.5 9.5h17"/>',
    'file-text': '<path d="M6 3h8.5L19 7.5V20a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 20V4.5A1.5 1.5 0 0 1 6 3Z"/><path d="M14 3v5h5M8.5 12h7M8.5 16h5"/>',
    'code': '<path d="m8 8-4.5 4L8 16M16 8l4.5 4L16 16M14 5l-4 14"/>',
    'broom': '<path d="M14.5 4 20 9.5M4 20c2.2-1.5 3.6-4.2 5.2-6.5l5.3-5.3 1.3 1.3-5.3 5.3c-1.8 1.8-3.8 4-6.5 5.2Z"/><path d="M9.5 13.5 15 19"/>',
    'pin': '<path d="m14.5 4.5 5 5-2 2-1.5-.5-3.8 3.8.5 2.7-1.5 1.5-3.7-3.7-3.5 3.7 3.7-3.5-3.7-3.7 1.5-1.5 2.7.5 3.8-3.8-.5-1.5Z"/>',
    'send': '<path d="M20.5 3.5 10.5 13.5"/><path d="m20.5 3.5-6.2 17-3.8-7-7-3.8Z"/>',
    'copy': '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1.5 1.5 0 0 1-1.5-1.5v-9A1.5 1.5 0 0 1 4 3h9A1.5 1.5 0 0 1 14.5 4.5V5"/>',
    'check': '<path d="m4.5 12.5 5 5L19.5 7.5"/>',
    'check-circle': '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.2 2.4 2.4 4.8-4.8"/>',
    'alert': '<path d="M12 3.8 21 19.5H3Z"/><path d="M12 10v4.2M12 17h.01"/>',
    'x': '<path d="M6 6l12 12M18 6 6 18"/>',
    'trash': '<path d="M4 6h16M9 6V4h6v2M7 6l.8 13.2a1.8 1.8 0 0 0 1.8 1.8h4.8a1.8 1.8 0 0 0 1.8-1.8L17 6"/>',
    'edit': '<path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8.5 17.5 4 19l1.5-4.5Z"/>',
    'eye': '<path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.8"/>',
    'undo': '<path d="M4.5 9.5h10a5 5 0 0 1 0 10h-3"/><path d="M8.5 5.5 4.5 9.5l4 4"/>',
    'history': '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5"/><path d="M3.5 3.8v4.7h4.7M12 7.5V12l3 2"/>',
    'arrow-up': '<path d="M12 19V5M6 11l6-6 6 6"/>',
    'arrow-down': '<path d="M12 5v14M6 13l6 6 6-6"/>',
    'arrow-right': '<path d="M5 12h14M13 6l6 6-6 6"/>',
    'arrow-up-right': '<path d="M7 17 17 7M8 7h9v9"/>',
    'wand': '<path d="m14.5 4.5 5 5L8 21l-5-5Z"/><path d="M5 3v3M3.5 4.5h3M18 15v3M16.5 16.5h3"/>',
    'help-circle': '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.2a2.6 2.6 0 0 1 5 .8c0 1.8-2.5 2.2-2.5 3.8M12 17.2h.01"/>',
    'minus-circle': '<circle cx="12" cy="12" r="9"/><path d="M8.5 12h7"/>',
  });

  function escapeAttr(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[char]);
  }

  function svg(name, options = {}) {
    const key = String(name || '').trim();
    const inner = Object.hasOwn(PATHS, key) ? PATHS[key] : '<rect x="5" y="5" width="14" height="14" rx="2.5"/>';
    const size = Number.isFinite(Number(options.size)) && Number(options.size) > 0 ? Number(options.size) : 16;
    const strokeWidth = Number.isFinite(Number(options.strokeWidth)) ? Number(options.strokeWidth) : 1.75;
    const cls = ['ra-icon', options.className ? String(options.className).trim() : ''].filter(Boolean).join(' ');
    const aria = options.label
      ? `role="img" aria-label="${escapeAttr(options.label)}"`
      : 'aria-hidden="true"';
    return `<svg class="${escapeAttr(cls)}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${strokeWidth}" stroke-linecap="round" stroke-linejoin="round" ${aria}>${inner}</svg>`;
  }

  function mount(root = document) {
    if (!root || typeof root.querySelectorAll !== 'function') return 0;
    let count = 0;
    for (const host of root.querySelectorAll('[data-ra-icon]')) {
      const name = host.dataset?.raIcon || host.getAttribute?.('data-ra-icon') || '';
      if (!name) continue;
      const size = Number(host.dataset?.raIconSize || host.getAttribute?.('data-ra-icon-size')) || 16;
      const label = host.dataset?.raIconLabel || host.getAttribute?.('data-ra-icon-label') || '';
      host.innerHTML = svg(name, { size, label });
      count += 1;
    }
    return count;
  }

  window.RAIcons = Object.freeze({
    svg,
    mount,
    has(name) {
      return Object.hasOwn(PATHS, String(name || '').trim());
    },
    names() {
      return Object.keys(PATHS);
    },
  });

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => mount(document), { once: true });
    } else {
      mount(document);
    }
  }
})();
