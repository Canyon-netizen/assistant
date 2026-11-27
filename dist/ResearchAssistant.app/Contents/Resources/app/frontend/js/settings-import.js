// app/frontend/js/settings-import.js (A-025-1)
// 配置导入导出：把设置导出成 JSON 文件 / 从 JSON 文件恢复设置
//
// 用法（三个全局函数，设置面板按钮可直接 onclick 调用）：
//   exportConfig()        导出当前配置 → Blob 下载 config-YYYY-MM-DD.json（API Key 已打码）
//   importConfig(file)    FileReader 读文本 → JSON.parse → POST /api/settings/import → 刷新面板
//   openImportDialog()    弹出隐藏的 <input type="file" accept="application/json">
//
// 依赖后端：GET /api/settings/export、POST /api/settings/import（app/backend/config.py，A-025-1）
// 降级：接口不可用 / 文件非法 / JSON 语法错误，一律给出明确中文提示，绝不静默失败。
// 安全：所有提示文案走 textContent（天然转义），文件内容不进 innerHTML。

(function () {
  'use strict';

  // 防重复引入（组装层可能再次 <script> 引入同一文件）
  if (window.__settingsImportLoaded) return;
  window.__settingsImportLoaded = true;

  // ── 常量 ──
  const EXPORT_URL = '/api/settings/export';
  const IMPORT_URL = '/api/settings/import';
  const INPUT_ID = 'settings-import-file';
  const MAX_BYTES = 2 * 1024 * 1024; // 2MB 上限：配置就几 KB，超大文件直接挡掉，避免卡 UI
  const TOAST_CLASS = 'settings-import-toast';

  // ── 小工具 ──

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  /** 本地日期 YYYY-MM-DD（用本地时区，避免 toISOString 的跨时区差一天） */
  function dateStamp(d) {
    const t = d || new Date();
    if (!t || typeof t.getFullYear !== 'function') return 'unknown-date';
    return t.getFullYear() + '-' + pad2(t.getMonth() + 1) + '-' + pad2(t.getDate());
  }

  function errText(e) {
    if (!e) return '未知错误';
    return e.message || String(e);
  }

  /**
   * 轻量浮层提示（不阻塞）。优先用全局 showToast，没有就自己画一个。
   * 文案用 textContent 写入，天然转义。
   */
  function notify(message, isError) {
    const text = String(message == null ? '' : message);
    if (typeof window.showToast === 'function') {
      try {
        window.showToast(text);
        return;
      } catch (e) {
        /* showToast 坏了就落到下面的兜底 */
      }
    }
    try {
      if (!document.body) {
        if (isError) alert(text);
        return;
      }
      const el = document.createElement('div');
      el.className = TOAST_CLASS;
      el.setAttribute('role', isError ? 'alert' : 'status');
      el.style.cssText = [
        'position: fixed',
        'left: 50%',
        'bottom: 32px',
        'transform: translateX(-50%)',
        'max-width: 80vw',
        'padding: 10px 18px',
        'border-radius: 8px',
        'font-size: 13px',
        'line-height: 1.5',
        'z-index: 400',
        'box-shadow: 0 6px 24px rgba(0,0,0,0.35)',
        'background: var(--bg-elevated, #1a1f26)',
        'color: var(--fg, #e8eaed)',
        'border: 1px solid ' + (isError ? 'var(--danger, #ff5c5c)' : 'var(--border, #2a3038)'),
      ].join(';');
      el.textContent = text;
      document.body.appendChild(el);
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, isError ? 6000 : 3000);
    } catch (e) {
      if (isError) alert(text); // 兜底：错误提示无论如何要让用户看到
      else console.log('[settings-import] ' + text);
    }
  }

  function notifyError(message) {
    const text = String(message == null ? '' : message);
    // 错误不静默：showToast 不可用就直接 alert
    if (typeof window.showToast !== 'function') {
      try {
        alert(text);
        return;
      } catch (e) {
        /* alert 被拦截时退到浮层 */
      }
    }
    notify(text, true);
  }

  /** Blob 下载 JSON 文件 */
  function downloadJson(text, filename) {
    const blob = new Blob([text], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.rel = 'noopener';
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      if (a.parentNode) a.parentNode.removeChild(a);
      try {
        URL.revokeObjectURL(url);
      } catch (e) {
        /* 忽略 */
      }
    }, 0);
  }

  /** 读文件文本：优先 FileReader，退到 file.text() */
  function readFileText(file) {
    return new Promise(function (resolve, reject) {
      if (typeof FileReader === 'function') {
        let reader;
        try {
          reader = new FileReader();
        } catch (e) {
          reject(e);
          return;
        }
        reader.onload = function () {
          const r = reader.result;
          resolve(typeof r === 'string' ? r : String(r == null ? '' : r));
        };
        reader.onerror = function () {
          reject(reader.error || new Error('读取被中断'));
        };
        reader.onabort = function () {
          reject(new Error('读取被中断'));
        };
        try {
          reader.readAsText(file);
        } catch (e) {
          reject(e);
        }
        return;
      }
      if (typeof file.text === 'function') {
        file.text().then(resolve, reject);
        return;
      }
      reject(new Error('当前环境不支持读取文件'));
    });
  }

  // ── 导出 ──

  /**
   * 导出当前配置为 JSON 文件（文件名 config-YYYY-MM-DD.json）。
   * @param {{includeSecrets?: boolean}} [opts] 需要明文 API Key 时传 {includeSecrets: true}
   * @returns {Promise<Object|null>} 成功返回导出数据，失败返回 null
   */
  async function exportConfig(opts) {
    const url = (opts && opts.includeSecrets) ? EXPORT_URL + '?include_secrets=1' : EXPORT_URL;
    try {
      const resp = await fetch(url, { headers: { 'Accept': 'application/json' } });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      if (!data || typeof data !== 'object') throw new Error('返回数据格式异常');

      const filename = 'config-' + dateStamp() + '.json';
      downloadJson(JSON.stringify(data, null, 2), filename);
      notify('配置已导出：' + filename + '（API Key 已打码）');
      return data;
    } catch (e) {
      notifyError('导出失败：' + errText(e) + '（请确认后端已启动）');
      return null;
    }
  }

  // ── 导入 ──

  /**
   * 导入 JSON 配置文件。
   * @param {File|Blob} file 用户选择的文件
   * @returns {Promise<number|null>} 成功返回生效的配置项数量，失败返回 null
   */
  async function importConfig(file) {
    if (!file) {
      notifyError('导入失败：没有选择文件');
      return null;
    }
    if (typeof file.size === 'number' && file.size > MAX_BYTES) {
      notifyError('导入失败：文件过大（上限 2MB），请检查是否选错了文件');
      return null;
    }

    // 1) 读文本
    let text;
    try {
      text = await readFileText(file);
    } catch (e) {
      notifyError('导入失败：文件读取失败（' + errText(e) + '）');
      return null;
    }

    const trimmed = String(text == null ? '' : text).trim();
    if (!trimmed) {
      notifyError('导入失败：文件内容为空');
      return null;
    }

    // 2) 解析 JSON（语法错误要给出行列位置，方便用户改）
    let data;
    try {
      data = JSON.parse(trimmed);
    } catch (e) {
      notifyError('导入失败：JSON 语法错误 —— ' + errText(e));
      return null;
    }

    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      notifyError('导入失败：配置文件顶层必须是 JSON 对象（{ ... }）');
      return null;
    }

    // 3) 提交给后端校验 + 落盘
    let resp;
    try {
      resp = await fetch(IMPORT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
    } catch (e) {
      notifyError('导入失败：无法连接后端（' + errText(e) + '）');
      return null;
    }

    let result = null;
    try {
      result = await resp.json();
    } catch (e) {
      result = null;
    }

    if (!resp.ok) {
      const msg = (result && (result.message || result.detail)) || ('HTTP ' + resp.status);
      notifyError('导入失败：' + (typeof msg === 'string' ? msg : errText(msg)));
      return null;
    }

    const applied = (result && typeof result.applied === 'number') ? result.applied : 0;
    const skipped = (result && Array.isArray(result.skipped)) ? result.skipped : [];

    if (skipped.length) {
      notify('已导入 ' + applied + ' 项设置，跳过 ' + skipped.length + ' 项（详见控制台）');
      console.warn('[settings-import] 跳过的配置项：', skipped);
    } else {
      notify('已导入 ' + applied + ' 项设置');
    }

    // 4) 刷新界面（外观 + 设置面板表单）
    await refreshAfterImport(result && result.config);
    return applied;
  }

  /**
   * 导入后刷新界面：先用后端返回的快照应用外观，再让设置面板重读表单。
   * 全部 typeof 守卫，settings.js / 主题模块缺失也不会报错。
   */
  async function refreshAfterImport(snapshot) {
    const g = (snapshot && snapshot.general) ? snapshot.general : null;
    if (g) {
      try {
        if (g.theme && typeof window.applyTheme === 'function') window.applyTheme(g.theme);
        if (g.accent_color && typeof window.applyAccent === 'function') window.applyAccent(g.accent_color);
        if (typeof window.applyFontSettings === 'function' && g.font_size && g.font_family) {
          window.applyFontSettings(g.font_size, g.font_family);
        }
      } catch (e) {
        console.warn('[settings-import] 应用外观失败（设置已生效）:', errText(e));
      }
    }
    try {
      if (typeof window.loadSettingsToUI === 'function') await window.loadSettingsToUI();
    } catch (e) {
      console.warn('[settings-import] 刷新设置面板失败（设置已生效）:', errText(e));
    }
  }

  // ── 文件选择框 ──

  /** 惰性创建隐藏的 file input（settings.html 不必预先放一个） */
  function ensureFileInput() {
    let input = document.getElementById(INPUT_ID);
    if (input) return input;

    input = document.createElement('input');
    input.type = 'file';
    input.id = INPUT_ID;
    input.accept = 'application/json,.json';
    input.style.display = 'none';
    input.setAttribute('aria-hidden', 'true');
    input.addEventListener('change', function () {
      const file = input.files && input.files[0];
      input.value = ''; // 清空，允许连续选同一个文件
      if (file) importConfig(file);
    });
    if (document.body) document.body.appendChild(input);
    return input;
  }

  /** 打开文件选择框（设置面板按钮 onclick="openImportDialog()"） */
  function openImportDialog() {
    try {
      const input = ensureFileInput();
      if (!input || typeof input.click !== 'function') throw new Error('无法创建文件选择框');
      input.click();
    } catch (e) {
      notifyError('无法打开文件选择框：' + errText(e));
    }
  }

  // ── 事件绑定（委托到 document，按钮后加也能生效） ──

  let bound = false;

  function bindButtons() {
    if (bound) return;
    bound = true;

    document.addEventListener('click', function (e) {
      const t = e.target;
      if (!t || typeof t.closest !== 'function') return;

      const exportBtn = t.closest('#settings-export-btn, #btn-export-config, [data-action="export-config"]');
      if (exportBtn) {
        e.preventDefault();
        exportConfig();
        return;
      }

      const importBtn = t.closest('#settings-import-btn, #btn-import-config, [data-action="import-config"]');
      if (importBtn) {
        e.preventDefault();
        openImportDialog();
      }
    });
  }

  // ── 初始化 ──

  function boot() {
    try {
      ensureFileInput();
      bindButtons();
    } catch (e) {
      console.warn('[settings-import] 初始化失败（导出/导入仍可手动调用）:', errText(e));
    }
  }

  // 对外暴露（全局函数，供设置面板与其它模块调用）
  window.exportConfig = exportConfig;
  window.importConfig = importConfig;
  window.openImportDialog = openImportDialog;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
