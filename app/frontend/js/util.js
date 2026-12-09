// app/frontend/js/util.js
// 全局共用工具 —— 唯一实现，必须最先加载
//
// 为什么需要这个文件：
// A1~A3 期间 error.js / health.js / llm-status.js / onboarding.js / profile.js /
// update.js / components/startup-log.html 各自定义了一份**顶层** escapeHtml，
// 实现还不一致（大多只依赖 textContent 转义，**不转义引号**）。
// 浏览器里同名 function 声明互相覆盖，最终生效的是"最后一个加载的"——
// 于是 profile.js / update.js 把结果拼进 onclick="fn('...')" 时，
// 一旦被不转义引号的那份覆盖，就有注入风险。依赖加载顺序的隐式约定不可靠，
// 所以统一到这里，并从其余文件删除重复定义。
//
// 本文件不依赖 DOM、不依赖任何其它模块。

/**
 * HTML 转义。同时转义 & < > " ' 五个字符，
 * 因此文本上下文与属性上下文（含单引号包裹的 onclick）都安全。
 *
 * 注意：这里不用 createElement('div').innerHTML —— 纯字符串替换不依赖 DOM，
 * 在 DOMContentLoaded 之前调用也安全。
 */
function escapeHtml(text) {
  if (text === null || text === undefined) return '';
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * 轻量提示条。
 *
 * settings.js / profile.js / settings-import.js 都在调 showToast()，
 * 但此前没有任何模块定义它（调用方只好用 typeof 保护，于是提示永远不显示）。
 * 这里补上唯一实现。
 *
 * @param {string} message
 * @param {{type?: 'info'|'success'|'error'|'warn', duration?: number}} [opts]
 */
function showToast(message, opts) {
  const options = typeof opts === 'string' ? { type: opts } : (opts || {});
  const type = options.type || 'info';
  const duration = typeof options.duration === 'number' ? options.duration : 2400;

  let host = document.getElementById('ra-toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'ra-toast-host';
    host.style.cssText = [
      'position: fixed',
      'left: 50%',
      'bottom: 72px',
      'transform: translateX(-50%)',
      'display: flex',
      'flex-direction: column',
      'gap: 8px',
      'align-items: center',
      'z-index: 4000',
      'pointer-events: none',
    ].join(';');
    document.body.appendChild(host);
  }

  const colors = {
    info: 'var(--accent, #4a9eff)',
    success: 'var(--success, #4caf50)',
    error: 'var(--error, #f44336)',
    warn: 'var(--warning, #ff9800)',
  };

  const el = document.createElement('div');
  el.textContent = String(message === null || message === undefined ? '' : message);
  el.style.cssText = [
    'background: var(--bg-elevated, #1a1f26)',
    'color: var(--fg, #e8eaed)',
    `border: 1px solid ${colors[type] || colors.info}`,
    'border-left-width: 3px',
    'border-radius: 6px',
    'padding: 8px 14px',
    'font-size: 13px',
    'max-width: 60vw',
    'box-shadow: 0 4px 16px rgba(0,0,0,0.3)',
    'opacity: 0',
    'transition: opacity 0.2s',
  ].join(';');

  host.appendChild(el);
  requestAnimationFrame(() => { el.style.opacity = '1'; });

  setTimeout(() => {
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 220);
  }, duration);
}

var _builtinShowToast = showToast;

/**
 * 读一个 CSS 变量的当前值（图表/画布类代码可能用到）
 */
function cssVar(name, fallback) {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v && v.trim()) || (fallback || '');
  } catch (e) {
    return fallback || '';
  }
}

/**
 * 带超时的 fetch。**永远 resolve，不 reject。**
 *
 * 返回 `{ok, data, error, timedOut, httpStatus}`。
 *
 * ## 为什么要有它
 *
 * `fetch` 不带超时 ⇒ 后端不回应时这个 Promise **永远挂着**，
 * 界面上的 spinner 也就永远转着 —— 于是「**还在跑**」与「**后端死了**」
 * 在界面上是**同一个形状**。这不是审美问题：用户无法判断该不该等、
 * 该不该重试，而盲目重试会让两次生成叠在一起。
 *
 * 本仓已有三处自己实现了这件事（`modelscope-client.js` / `assembler.js` /
 * `papers.js`），判据口径各不相同。本函数是**第四个也是最完整**的版本：
 * 它把「超时」单独拆成一个标志位，而不是塞进一个字符串里。
 *
 * ## ⚠⚠ 超时**不等于失败** —— 调用方必须区别对待
 *
 * `AbortController.abort()` 只让**前端不再等**；那个 HTTP 请求
 * **照样在服务端跑完、照样可能落库**。所以：
 *
 *   ✗ 「重新生成失败」（用户在 30 秒时会立刻重试 ⇒ 两次生成叠在一起）
 *   ✓ 「等了 N 秒还没回，后端可能仍在处理」
 *
 * 与 `5267bb3` 删掉的那句「⚡ 多 LLM 投票中… (最多 8 秒)」同源：
 * 那个承诺比实测的 39.8 秒短了 5 倍，于是用户在第 10 秒以为卡死。
 *
 * @param {string} url
 * @param {object} [init]      fetch 的第二参
 * @param {number} [ms]        超时毫秒；不传用 opts.timeout，再不传 30000
 * @returns {Promise<{ok:boolean,data:any,error:string|null,timedOut:boolean,httpStatus:number}>}
 */
var DEFAULT_FETCH_TIMEOUT_MS = 30000;

async function fetchWithTimeout(url, init, ms) {
  const o = init || {};
  const budget = ms || o.timeout || DEFAULT_FETCH_TIMEOUT_MS;
  const ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;

  const real = {};
  for (const k of Object.keys(o)) {
    if (k !== 'timeout') real[k] = o[k];   // timeout 不是 fetch 的选项，别传下去
  }
  if (ctl) real.signal = ctl.signal;
  const timer = ctl ? setTimeout(() => ctl.abort(), budget) : null;

  try {
    const resp = await fetch(url, real);
    let data = null;
    let 解析坏 = false;
    try {
      data = await resp.json();
    } catch (e) {
      解析坏 = true;      // 网关 502 返回的 HTML 错误页之类
    }
    if (timer) clearTimeout(timer);

    if (!resp.ok) {
      const msg = (data && (data.error || data.detail)) || `HTTP ${resp.status}`;
      return { ok: false, data, error: msg, timedOut: false, httpStatus: resp.status };
    }
    if (解析坏) {
      return { ok: false, data: null, error: '响应不是合法 JSON', timedOut: false,
               httpStatus: resp.status };
    }
    return { ok: true, data, error: null, timedOut: false, httpStatus: resp.status };
  } catch (e) {
    if (timer) clearTimeout(timer);
    const timedOut = !!(e && e.name === 'AbortError');
    const raw = (e && e.message) ? e.message : String(e);
    return {
      ok: false,
      data: null,
      timedOut,
      httpStatus: 0,
      error: timedOut
        ? `等了 ${Math.round(budget / 1000)} 秒后端还没回`
        : (/Failed to fetch|fetch failed|NetworkError|load failed/i.test(raw)
            ? '连不上后端（服务可能没启动）：' + raw
            : raw),
    };
  }
}

/**
 * 统一轻提示分发器：按页面宿主优先级路由（ResearchShell.toast -> Chat.toast -> window.showToast / 内置 toast）。
 *
 * @param {string} message
 * @param {string|{
 *   type?: string,
 *   tone?: string,
 *   prefer?: 'shell'|'chat',
 *   chatTone?: string,
 *   fallbackAlert?: boolean,
 *   logPrefix?: string,
 *   duration?: number,
 * }} [toneOrOpts]
 */
function notifyToast(message, toneOrOpts) {
  const root = typeof window !== 'undefined' ? window : globalThis;
  const isObj = !!toneOrOpts && typeof toneOrOpts === 'object';
  const opts = isObj ? toneOrOpts : {};
  const explicitTone = typeof toneOrOpts === 'string'
    ? toneOrOpts
    : (opts.tone !== undefined ? opts.tone : opts.type);
  const prefer = opts.prefer || 'shell';

  const callShell = () => {
    if (typeof root.ResearchShell?.toast !== 'function') return false;
    if (explicitTone === undefined) root.ResearchShell.toast(message);
    else root.ResearchShell.toast(message, explicitTone);
    return true;
  };

  const callChat = () => {
    if (typeof root.Chat?.toast !== 'function') return false;
    const chatKind = opts.chatTone !== undefined
      ? opts.chatTone
      : (explicitTone === 'error' && prefer !== 'chat' ? 'warn' : explicitTone);
    if (opts.logPrefix) {
      try {
        if (chatKind !== undefined) root.Chat.toast(message, chatKind);
        else root.Chat.toast(message);
        return true;
      } catch (e) {
        return false;
      }
    }
    if (chatKind !== undefined) root.Chat.toast(message, chatKind);
    else root.Chat.toast(message);
    return true;
  };

  if (prefer === 'chat') {
    if (callChat()) return;
    if (callShell()) return;
  } else {
    if (callShell()) return;
    if (callChat()) return;
  }

  if (opts.fallbackAlert && typeof root.alert === 'function') {
    root.alert(message);
    return;
  }
  if (opts.logPrefix) {
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn(opts.logPrefix, message);
    }
    return;
  }
  const showArgs = isObj ? opts : (explicitTone ? { type: explicitTone } : undefined);
  if (typeof root.showToast === 'function' && root.showToast !== _builtinShowToast) {
    if (showArgs !== undefined) root.showToast(message, showArgs);
    else root.showToast(message);
    return;
  }
  if (typeof document !== 'undefined' && document.body && typeof document.createElement === 'function') {
    showToast(message, showArgs);
  }
}

/**
 * 相对时间格式化（用于会话列表等）。
 */
function formatRelativeTime(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  const diff = (new Date() - d) / 1000;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`;
  return d.toLocaleDateString();
}

/**
 * 统一时间戳格式化（支持秒级 epoch 与日期字符串）。
 *
 * @param {number|string|Date|null|undefined} value
 * @param {{
 *   fallback?: string,
 *   locale?: string,
 *   format?: 'locale'|'ymdhm',
 *   hour12?: boolean,
 *   passthroughString?: boolean,
 *   requirePositive?: boolean,
 * }} [opts]
 */
function formatTimestamp(value, opts) {
  const options = opts || {};
  const fallback = options.fallback !== undefined ? options.fallback : '';
  if (options.passthroughString && typeof value === 'string') return value;

  let date = null;
  if (typeof value === 'number') {
    if (Number.isFinite(value) && (!options.requirePositive || value > 0)) {
      date = new Date(value * 1000);
    }
  } else if (value != null && !options.passthroughString) {
    date = new Date(value);
  }

  if (!date || !Number.isFinite(date.getTime())) {
    return options.passthroughString ? (value ?? fallback) : fallback;
  }
  if (options.format === 'ymdhm') {
    const pad = n => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }
  if (options.locale || options.hour12 !== undefined) {
    return date.toLocaleString(
      options.locale,
      options.hour12 === undefined ? undefined : { hour12: options.hour12 },
    );
  }
  return date.toLocaleString();
}

if (typeof window !== 'undefined') {
  window.escapeHtml = escapeHtml;
  window.showToast = showToast;
  window.notifyToast = notifyToast;
  window.cssVar = cssVar;
  window.fetchWithTimeout = fetchWithTimeout;
  window.formatRelativeTime = formatRelativeTime;
  window.formatTimestamp = formatTimestamp;
  window.RAUtil = {
    escapeHtml,
    showToast,
    notifyToast,
    cssVar,
    fetchWithTimeout,
    formatRelativeTime,
    formatTimestamp,
  };
}
