// 版本展示与更新偏好；自动检查失败时保持安静，手动检查明确反馈。
const AppUpdater = {
  version: '', build: '', name: 'Nexus', auto_check_update: true,
  release_url: '', latestInfo: null, lastCheckedAt: null,
};
(function () {
  AppUpdater._esc = value => typeof window.escapeHtml === 'function'
    ? window.escapeHtml(String(value ?? ''))
    : String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
})();
function syncUpdateSwitches(enabled) {
  ['settings-auto-update', 'about-auto-update'].forEach(id => {
    const el = document.getElementById(id);
    if (el) { el.checked = !!enabled; el.setAttribute('aria-checked', String(!!enabled)); }
  });
}
function updateStatus(message, state = '') {
  ['settings-update-status', 'about-update-status'].forEach(id => {
    const el = document.getElementById(id);
    if (el) { el.textContent = message; el.dataset.state = state; }
  });
}
function markUpdateAvailable(available) {
  ['shell-app-version', 'status-version'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('has-update', available);
  });
}
async function updateRequest(url, options) {
  const response = await fetch(url, options);
  if (response.ok === false) throw new Error(`请求失败（${response.status}）`);
  const data = await response.json();
  if (data.error) throw new Error(data.error);
  return data;
}
async function loadAppVersionInfo() {
  try {
    const data = await updateRequest('/api/update/version');
    ['version', 'build', 'name', 'auto_check_update', 'release_url'].forEach(key => {
      if (data[key] !== undefined) AppUpdater[key] = data[key];
    });
    ['shell-app-version', 'status-version', 'about-version', 'settings-general-version'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.textContent = `v${data.version}` + (id === 'about-version' && data.build ? ` · Build ${data.build}` : '');
    });
    const link = document.getElementById('about-release-link');
    if (link && data.release_url) link.href = data.release_url;
    syncUpdateSwitches(AppUpdater.auto_check_update !== false);
    markUpdateAvailable(!!AppUpdater.latestInfo?.has_update);
    return data;
  } catch (error) {
    updateStatus(`读取版本失败：${error.message}`, 'error');
    return null;
  }
}
async function setAutoUpdateEnabled(enabled) {
  enabled = !!enabled;
  const previous = AppUpdater.auto_check_update;
  syncUpdateSwitches(enabled);
  const options = body => ({method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  try {
    let data;
    try {
      data = await updateRequest('/api/update/preferences', options({auto_check_update: enabled}));
      if (data.status !== 'ok' && data.ok !== true) throw new Error('偏好保存失败');
    } catch (_) {
      data = await updateRequest('/api/settings/general/auto_check_update', options({value: enabled}));
      if (data.status !== 'ok' && data.ok !== true) throw new Error('偏好保存失败');
    }
    AppUpdater.auto_check_update = enabled;
    syncUpdateSwitches(enabled);
    updateStatus(enabled ? '已开启启动时自动检查更新' : '已关闭自动检查更新，仍可随时手动检查', 'ok');
  } catch (error) {
    syncUpdateSwitches(previous);
    updateStatus(`保存更新偏好失败：${error.message}`, 'error');
  }
}
function appendUpdateActions(el, info) {
  [['前往下载', () => downloadUpdate(info.download_url)], ['跳过此版本', () => dismissUpdate(info.latest)]].forEach(([label, action]) => {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'shell-button'; button.textContent = label;
    button.addEventListener('click', action); el.appendChild(button);
  });
}
async function checkForUpdate(options = {}) {
  const manual = options.manual === true;
  if (!manual) {
    if (AppUpdater.auto_check_update === false) return;
    try { if (sessionStorage.getItem('updateDismissed')) return; } catch (_) {}
  }
  const buttons = ['btn-check-update-general', 'btn-check-update-about'].map(id => document.getElementById(id)).filter(Boolean);
  if (manual) { buttons.forEach(el => { el.disabled = true; }); updateStatus('正在检查更新…'); }
  try {
    const result = await updateRequest('/api/update/check' + (manual ? '?force=1' : ''));
    if (result.auto_check_disabled) return;
    AppUpdater.latestInfo = result;
    AppUpdater.lastCheckedAt = result.checked_at || new Date().toISOString();
    markUpdateAvailable(!!result.has_update);
    if (result.has_update) {
      updateStatus(`发现新版本 v${result.latest}（当前 v${result.current}）`, 'available');
      ['settings-update-status', 'about-update-status'].forEach(id => {
        const el = document.getElementById(id); if (el) appendUpdateActions(el, result);
      });
      showUpdateBanner(result);
    } else if (manual) updateStatus(`当前已是最新版本（v${result.current || AppUpdater.version}）`, 'ok');
    return result;
  } catch (error) {
    if (manual) updateStatus(`检查更新失败：${error.message}`, 'error');
  } finally { if (manual) buttons.forEach(el => { el.disabled = false; }); }
}
function showUpdateBanner(info) {
  document.getElementById('update-banner')?.remove();
  const banner = document.createElement('div');
  banner.id = 'update-banner'; banner.className = 'update-toast';
  banner.setAttribute('role', 'status');
  banner.innerHTML = `<span>Nexus v${AppUpdater._esc(info.latest)} 可用（当前 v${AppUpdater._esc(info.current)}）</span>`;
  [['下载更新', () => downloadUpdate(info.download_url)], ['跳过此版本', () => dismissUpdate(info.latest)], ['稍后', () => dismissUpdate()]].forEach(([label, action]) => {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'shell-button';
    button.textContent = label; button.addEventListener('click', action); banner.appendChild(button);
  });
  document.body.appendChild(banner);
}
function downloadUpdate(url) {
  const target = url || AppUpdater.release_url;
  if (/^https?:\/\//i.test(target || '')) window.open(target, '_blank', 'noopener,noreferrer');
}
async function dismissUpdate(version) {
  if (version) {
    try {
      await updateRequest('/api/update/skip', {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({version})});
      markUpdateAvailable(false);
    } catch (error) { updateStatus(`跳过版本失败：${error.message}`, 'error'); return; }
  }
  document.getElementById('update-banner')?.remove();
  try { sessionStorage.setItem('updateDismissed', '1'); } catch (_) {}
}
async function showCurrentVersion(elementId = 'app-version') {
  const info = await loadAppVersionInfo();
  const el = document.getElementById(elementId);
  if (el && info) el.textContent = `v${info.version}`;
}
async function initVersionAndUpdate() {
  const info = await loadAppVersionInfo();
  if (info && info.auto_check_update !== false) setTimeout(() => checkForUpdate({manual: false}), 1200);
}
window.AppUpdater = AppUpdater;
Object.assign(AppUpdater, {initVersionAndUpdate, loadAppVersionInfo, checkForUpdate, setAutoUpdateEnabled, downloadUpdate, dismissUpdate, showCurrentVersion, showUpdateBanner});
window.initVersionAndUpdate = initVersionAndUpdate;
window.loadAppVersionInfo = loadAppVersionInfo;
window.checkForUpdate = checkForUpdate;
window.setAutoUpdateEnabled = setAutoUpdateEnabled;
window.downloadUpdate = downloadUpdate;
window.dismissUpdate = dismissUpdate;
window.showCurrentVersion = showCurrentVersion;
window.showUpdateBanner = showUpdateBanner;
