// app/frontend/js/llm-status.js (A-015-1)
// LLM 连接状态前端显示

async function checkLLMStatus(elementId = 'llm-status') {
  const el = document.getElementById(elementId);
  if (!el) return;

  el.innerHTML = '<span class="badge loading">检测中...</span>';

  try {
    const resp = await fetch('/api/llm/status');
    if (!resp.ok) throw new Error('状态读取失败');
    const status = await resp.json();
    renderLLMStatus(el, status);
  } catch (e) {
    el.innerHTML = `<span class="badge error">检测失败: ${escapeHtml(e.message)}</span>`;
  }
}

/**
 * 渲染 LLM 状态到元素
 */
function renderLLMStatus(el, status) {
  const v = window.LLMRuntimeView.view(status);
  const badge = document.createElement('span');
  badge.className = 'badge ' + (v.state === 'ok' ? 'success' : v.state === 'error' ? 'error' : 'loading');
  badge.textContent = v.label;
  badge.title = v.title;
  el.replaceChildren(badge);
}

/**
 * 获取 LLM 详细状态（用于设置面板）
 */
async function getLLMStatusDetail() {
  try {
    const resp = await fetch('/api/llm/status');
    return await resp.json();
  } catch (e) {
    return null;
  }
}

/**
 * 显示 LLM 详细状态卡片
 * @param {string} containerId - 容器 ID
 */
async function showLLMStatusDetail(containerId = 'llm-status-detail') {
  const container = document.getElementById(containerId);
  if (!container) return;

  container.innerHTML = '<div class="llm-loading">检测中...</div>';

  try {
    const resp = await fetch('/api/llm/status');
    const status = await resp.json();

    if (!resp.ok) throw new Error('状态读取失败');
    const v = window.LLMRuntimeView.view(status);
    const directory = status[v.provider === 'ollama' ? 'ollama' : 'openai'] || {};
    container.innerHTML = `<div class="llm-card ${v.state === 'ok' ? 'ok' : ''}">
      <div class="llm-card-header">${escapeHtml(v.provider)} · ${escapeHtml(v.model || '未配置模型')}</div>
      <div class="llm-message">${escapeHtml(v.label)}：${escapeHtml(v.title)}</div>
      <div class="llm-message">模型目录：${escapeHtml(directory.message || '尚未确认')}</div>
    </div>`;
  } catch (e) {
    container.innerHTML = `<div class="llm-error">检测失败: ${escapeHtml(e.message)}</div>`;
  }
}
