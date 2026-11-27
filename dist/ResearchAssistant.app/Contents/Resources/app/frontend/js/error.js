// app/frontend/js/error.js (A-018-1)
// 启动失败友好错误处理

function showStartupError(error, containerId = null) {
  const container = containerId
    ? document.getElementById(containerId)
    : (document.getElementById('root') || document.getElementById('messages') || document.body);

  if (!container) return;

  const html = `
    <div class="error-panel">
      <div class="error-icon">⚠️</div>
      <h2>启动失败</h2>
      <p class="error-message">${escapeHtml(error.message || '未知错误')}</p>
      <p class="suggestion">${escapeHtml(error.suggestion || '请重试')}</p>
      ${error.trace_id ? `
        <details>
          <summary>详细信息（排查用）</summary>
          <pre class="trace-id">${escapeHtml(error.trace_id)}</pre>
        </details>
      ` : ''}
      <div class="error-actions">
        <button class="btn-retry" onclick="location.reload()">重试</button>
        <button class="btn-copy" onclick="copyErrorInfo(${JSON.stringify(error).replace(/"/g, '&quot;')})">复制错误信息</button>
      </div>
    </div>
  `;

  container.innerHTML = html;
}

/**
 * 从 fetch 响应中提取错误并显示
 * @param {Response} response - fetch 响应
 */
async function handleApiError(response) {
  let error = { message: `HTTP ${response.status}` };

  try {
    const data = await response.json();
    error = {
      message: data.error || data.detail || `HTTP ${response.status}`,
      suggestion: data.suggestion,
      trace_id: data.trace_id,
    };
  } catch (e) {
    // 响应不是 JSON
  }

  showStartupError(error);
  return error;
}

/**
 * 复制错误信息到剪贴板
 */
async function copyErrorInfo(error) {
  const text = [
    `错误: ${error.message || '未知'}`,
    `建议: ${error.suggestion || '无'}`,
    `追踪 ID: ${error.trace_id || '无'}`,
    `时间: ${new Date().toISOString()}`,
  ].join('\n');

  try {
    await navigator.clipboard.writeText(text);
    showErrorToast('错误信息已复制');
  } catch (e) {
    // 降级
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    showErrorToast('错误信息已复制');
  }
}

/**
 * 显示 Toast 提示
 */
function showErrorToast(msg) {
  let t = document.getElementById('error-toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'error-toast';
    t.style.cssText = [
      'position: fixed',
      'bottom: 80px',
      'left: 50%',
      'transform: translateX(-50%)',
      'background: rgba(0,0,0,0.8)',
      'color: white',
      'padding: 8px 16px',
      'border-radius: 4px',
      'font-size: 13px',
      'z-index: 1000',
      'opacity: 0',
      'transition: opacity 0.3s',
    ].join(';');
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.style.opacity = '1';
  setTimeout(() => { t.style.opacity = '0'; }, 2000);
}

/**
 * 检查启动时的后端连通性
 * @param {number} maxWaitMs - 最长等待时间
 * @returns {Promise<boolean>}
 */
async function waitForBackend(maxWaitMs = 10000) {
  const start = Date.now();
  while (Date.now() - start < maxWaitMs) {
    try {
      const resp = await fetch('/health', { method: 'GET' });
      if (resp.ok) return true;
    } catch (e) {
      // 继续等待
    }
    await new Promise(r => setTimeout(r, 500));
  }

  showStartupError({
    message: '后端服务无响应',
    suggestion: '后端可能崩溃或端口被占用。请检查终端日志，或重启应用。',
    trace_id: `timeout-${Date.now()}`,
  });
  return false;
}
