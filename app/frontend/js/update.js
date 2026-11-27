// app/frontend/js/update.js (A-020-1)
// 自动更新检查前端逻辑

async function checkForUpdate() {
  // 用户已在会话中忽略过则跳过
  if (sessionStorage.getItem('updateDismissed')) return;

  try {
    const resp = await fetch('/api/update/check');
    const result = await resp.json();

    if (result.has_update) {
      showUpdateBanner(result);
    }
  } catch (e) {
    // 更新检查失败不打扰用户
    console.warn('[update] 检查更新失败:', e.message);
  }
}

/**
 * 显示更新提示横幅
 * @param {Object} info - {current, latest, changelog, download_url}
 */
function showUpdateBanner(info) {
  // 避免重复显示
  if (document.getElementById('update-banner')) return;

  const banner = document.createElement('div');
  banner.id = 'update-banner';
  banner.className = 'update-banner';
  banner.style.cssText = [
    'position: fixed',
    'top: 0',
    'left: 0',
    'right: 0',
    'background: var(--accent, #4a9eff)',
    'color: white',
    'padding: 10px 16px',
    'display: flex',
    'align-items: center',
    'justify-content: center',
    'gap: 12px',
    'font-size: 13px',
    'z-index: 500',
    'box-shadow: 0 2px 8px rgba(0,0,0,0.3)',
  ].join(';');

  banner.innerHTML = `
    <span>🎉 新版本 ${escapeHtml(info.latest)} 可用（当前 ${escapeHtml(info.current)}）</span>
    <button onclick="downloadUpdate('${escapeHtml(info.download_url || '')}')" style="
      background: rgba(255,255,255,0.2); border: 1px solid rgba(255,255,255,0.4);
      color: white; padding: 4px 14px; border-radius: 4px; cursor: pointer; font-size: 12px;
    ">查看更新</button>
    <button onclick="dismissUpdate('${escapeHtml(info.latest)}')" style="
      background: transparent; border: 1px solid rgba(255,255,255,0.4);
      color: white; padding: 4px 14px; border-radius: 4px; cursor: pointer; font-size: 12px;
    ">忽略</button>
  `;

  document.body.insertBefore(banner, document.body.firstChild);
}

/**
 * 打开更新下载页
 */
function downloadUpdate(url) {
  if (url) {
    window.open(url, '_blank');
  } else {
    alert('请访问项目主页下载最新版本');
  }
}

/**
 * 忽略更新提示
 * @param {string} version - 要忽略的版本
 */
async function dismissUpdate(version) {
  const banner = document.getElementById('update-banner');
  if (banner) banner.remove();

  // 本次会话不再提示
  sessionStorage.setItem('updateDismissed', '1');

  // 持久化"跳过此版本"
  try {
    await fetch('/api/update/skip', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ version }),
    });
  } catch (e) {
    // 忽略失败
  }
}

/**
 * 显示当前版本（关于页面用）
 */
async function showCurrentVersion(elementId = 'app-version') {
  const el = document.getElementById(elementId);
  if (!el) return;

  try {
    const resp = await fetch('/api/update/version');
    const data = await resp.json();
    el.textContent = `v${data.version}`;
  } catch (e) {
    el.textContent = '';
  }
}
