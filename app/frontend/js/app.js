// app/frontend/js/app.js (A-017-1)
// 启动性能优化：并行加载关键资源，延迟加载非关键资源

/**
 * 应用初始化主函数
 * 并行加载关键资源，串行加载非关键资源
 */
async function initApp() {
  const start = performance.now();

  // ── 关键资源：并行加载 ──
  const results = await Promise.allSettled([
    loadSettings(),
    fetchHealthSnapshot(),
    loadLLMStatus(),
  ]);

  // 记录失败的加载项（不阻塞启动）
  results.forEach((r, i) => {
    if (r.status === 'rejected') {
      const names = ['settings', 'health', 'llm-status'];
      console.warn(`[startup] ${names[i]} 加载失败:`, r.reason);
    }
  });

  // ── 非关键资源：延迟加载 ──
  loadNonCritical().then(() => {
    const elapsed = (performance.now() - start).toFixed(0);
    console.log(`[startup] 应用初始化完成: ${elapsed}ms`);
    // 保存启动耗时供展示
    window.__APP_INIT_MS__ = performance.now() - start;
  });
}

/**
 * 并行加载设置
 */
async function loadSettings() {
  try {
    const resp = await fetch('/settings');
    const data = await resp.json();
    return data.settings || {};
  } catch (e) {
    return {};
  }
}

/**
 * 并行检查健康状态
 */
async function fetchHealthSnapshot() {
  try {
    const resp = await fetch('/health');
    return await resp.json();
  } catch (e) {
    return { status: 'error' };
  }
}

/**
 * 并行检查 LLM 状态
 */
async function loadLLMStatus() {
  try {
    const resp = await fetch('/api/llm/status');
    return await resp.json();
  } catch (e) {
    return null;
  }
}

/**
 * 延迟加载非关键资源（不阻塞启动）
 */
async function loadNonCritical() {
  // 历史会话、统计数据等延迟加载
  const tasks = [];

  // ⚠⚠ 2026-10-07 修：原来这里守的 `loadSessionList` **全仓没有定义**
  //   ⇒ 这个 `if` 恒为 false ⇒ `tasks` **永远是空数组** ⇒
  //   下面那句 `await Promise.allSettled(tasks)` 等的是空集，
  //   「延迟加载非关键资源」整个函数是个空壳。
  // ⇒ 会话列表的加载函数真名是 `Chat.loadSessions()`（chat.js 里，挂在 window 上）。
  if (window.Chat && typeof Chat.loadSessions === 'function') {
    tasks.push(Chat.loadSessions().catch(() => {}));
  }

  await Promise.allSettled(tasks);
}

/**
 * 测量并报告启动性能
 */
function reportStartupPerformance() {
  if (window.performance && performance.timing) {
    const t = performance.timing;
    const domReady = t.domContentLoadedEventEnd - t.navigationStart;
    const loadComplete = t.loadEventEnd - t.navigationStart;
    return {
      dom_ready_ms: domReady,
      load_complete_ms: loadComplete,
      app_init_ms: window.__APP_INIT_MS__ || null,
    };
  }
  return null;
}

// DOM 就绪后启动初始化
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initApp);
} else {
  initApp();
}
