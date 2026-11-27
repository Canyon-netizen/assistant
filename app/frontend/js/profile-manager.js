// app/frontend/js/profile-manager.js (A-026-1)
// Profile 管理面板逻辑：列表 / 新建 / 重命名 / 删除 / 切换
//
// 与 A-013 profile.js 的关系：
//   - 端点契约完全一致（GET /profile/list、POST /profile/{create,switch,delete}）
//   - 本文件提供更完整的校验 + 重命名，并同时渲染 #profile-manager-list
//     和 A-013 的 #profile-list（两个容器都存在时都刷新），互不破坏。

// 正在重命名的 Profile 名（'' = 无）
let pmRenamingName = '';

/**
 * 打开 Profile 管理面板
 */
function openProfileManager() {
  const modal = document.getElementById('profile-manager-modal');
  if (!modal) return;
  modal.classList.add('open');
  hideCreateProfile();
  pmRenamingName = '';
  pmLoadProfiles();
}

/**
 * 关闭 Profile 管理面板
 */
function closeProfileManager() {
  const modal = document.getElementById('profile-manager-modal');
  if (modal) modal.classList.remove('open');
  hideCreateProfile();
  pmRenamingName = '';
}

/**
 * 显示"新建"内联输入框
 */
function showCreateProfile() {
  const form = document.getElementById('profile-manager-new-form');
  if (!form) return;
  form.classList.add('show');
  const input = document.getElementById('profile-manager-new-name');
  if (input) {
    input.value = '';
    input.focus();
  }
  pmSetMessage('');
}

/**
 * 隐藏"新建"内联输入框
 */
function hideCreateProfile() {
  const form = document.getElementById('profile-manager-new-form');
  if (form) form.classList.remove('show');
}

/**
 * 取所有需要渲染的容器（本组件 + A-013 的 profile-list）
 */
function pmContainers() {
  const ids = ['profile-manager-list', 'profile-list'];
  const found = [];
  ids.forEach(id => {
    const el = document.getElementById(id);
    if (el && found.indexOf(el) === -1) found.push(el);
  });
  return found;
}

/**
 * HTML 转义（防 XSS）。本文件独立实现，不覆盖 A-013 的 escapeHtml。
 */
function pmEscape(text) {
  if (text === null || text === undefined) return '';
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * 面板内提示信息（不弹 alert，降级友好）
 */
function pmSetMessage(text, isOk) {
  const el = document.getElementById('profile-manager-msg');
  if (!el) return;
  el.textContent = text || '';
  el.classList.toggle('ok', !!isOk);
}

/**
 * 统一请求封装：网络异常 / 非 JSON 响应都不会让页面崩
 */
async function pmRequest(url, options) {
  try {
    const resp = await fetch(url, options);
    let data = null;
    try {
      data = await resp.json();
    } catch (e) {
      data = null;
    }
    if (!data) {
      return { ok: false, error: `服务无响应（HTTP ${resp.status}）` };
    }
    if (data.status === 'ok' || data.ok === true) {
      return { ok: true, data };
    }
    return { ok: false, error: data.error || `操作失败（HTTP ${resp.status}）` };
  } catch (e) {
    return { ok: false, error: '网络错误: ' + (e && e.message ? e.message : e) };
  }
}

/**
 * 加载所有 Profile 并渲染列表
 */
async function pmLoadProfiles() {
  const containers = pmContainers();
  if (containers.length === 0) return;

  const loading = '<div class="pm-empty">加载中...</div>';
  containers.forEach(c => { c.innerHTML = loading; });

  const result = await pmRequest('/profile/list', { method: 'GET' });

  if (!result.ok) {
    containers.forEach(c => {
      c.innerHTML = `<div class="pm-empty">加载失败: ${pmEscape(result.error)}</div>`;
    });
    return;
  }

  // 兼容裸数组 / {profiles: [...]} 两种返回
  let profiles = result.data;
  if (profiles && !Array.isArray(profiles) && Array.isArray(profiles.profiles)) {
    profiles = profiles.profiles;
  }
  if (!Array.isArray(profiles)) profiles = [];

  if (profiles.length === 0) {
    containers.forEach(c => {
      c.innerHTML = '<div class="pm-empty">暂无 Profile</div>';
    });
    return;
  }

  containers.forEach(c => { c.innerHTML = profiles.map(pmCardHtml).join(''); });
}

/**
 * 单张 Profile 卡片
 */
function pmCardHtml(p) {
  const name = p.name || '';
  const safe = pmEscape(name);
  const isDefault = name === 'default' || p.is_default === true;
  const info = p.active
    ? (p.model ? `当前使用中 · ${pmEscape(p.model)}` : '当前使用中')
    : (p.model ? `点击切换 · ${pmEscape(p.model)}` : '点击切换');

  // 改名态：卡片换成输入框
  if (pmRenamingName && pmRenamingName === name) {
    return `
      <div class="profile-card active">
        <div class="pm-rename-row">
          <input type="text" id="pm-rename-input" maxlength="32" value="${safe}"
                 onkeydown="if(event.key==='Enter'){event.preventDefault();confirmRename();}
                             else if(event.key==='Escape'){event.preventDefault();cancelRename();}">
          <button class="pm-primary" onclick="confirmRename()">确定</button>
          <button class="pm-ghost" onclick="cancelRename()">取消</button>
        </div>
      </div>`;
  }

  return `
    <div class="profile-card ${p.active ? 'active' : ''}"
         onclick="switchProfile('${safe}')">
      <div class="profile-info-wrap">
        <div class="profile-name">${safe}</div>
        <div class="profile-info">${info}</div>
      </div>
      <div class="profile-actions">
        ${p.active ? '<span class="badge-active">当前</span>' : ''}
        <button class="pm-ghost" onclick="event.stopPropagation(); renameProfile('${safe}')">重命名</button>
        ${isDefault ? '' : `<button class="delete" onclick="event.stopPropagation(); pmDeleteProfile('${safe}')">删除</button>`}
      </div>
    </div>`;
}

/**
 * 新建 Profile（初始内容 = 当前设置快照）
 */
async function createProfile() {
  const input =
    document.getElementById('profile-manager-new-name') ||
    document.getElementById('new-profile-name');
  const name = input ? input.value.trim() : '';

  // 前端先校验一遍，给出即时反馈（后端仍会再校验）
  const check = pmValidateName(name);
  if (!check.ok) {
    pmSetMessage(check.error);
    return;
  }

  const result = await pmRequest('/profile/create', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });

  if (!result.ok) {
    pmSetMessage(result.error);
    return;
  }
  if (input) input.value = '';
  hideCreateProfile();
  pmSetMessage(`已创建 Profile「${name}」`, true);
  await pmLoadProfiles();
}

/**
 * 删除 Profile（default 由前后端双重拒绝）
 */
async function pmDeleteProfile(name) {
  if (!name) return;
  if (name === 'default') {
    pmSetMessage('默认 Profile 不能删除');
    return;
  }
  if (!confirm(`确定删除 Profile "${name}"？此操作不可恢复。`)) return;

  const result = await pmRequest('/profile/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });

  if (!result.ok) {
    pmSetMessage(result.error);
    return;
  }
  pmSetMessage(`已删除 Profile「${name}」`, true);
  await pmLoadProfiles();
}

/**
 * 重命名 Profile。
 *   renameProfile('old')                 → 卡片切成输入框，等用户确认
 *   renameProfile('old', 'new')          → 直接改
 */
async function renameProfile(name, newName) {
  if (!name) return;

  if (newName === undefined) {
    pmRenamingName = name;
    pmSetMessage('');
    await pmLoadProfiles();
    const input = document.getElementById('pm-rename-input');
    if (input) {
      input.focus();
      try { input.setSelectionRange(0, input.value.length); } catch (e) {}
    }
    return;
  }

  const check = pmValidateName(newName);
  if (!check.ok) {
    pmSetMessage(check.error);
    return;
  }

  const result = await pmRequest('/profile/rename', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, new_name: newName.trim() }),
  });

  if (!result.ok) {
    pmSetMessage(result.error);
    return;
  }
  pmRenamingName = '';
  pmSetMessage(`已重命名为「${newName.trim()}」`, true);
  await pmLoadProfiles();
}

/**
 * 确认改名（读取卡片里的输入框）
 */
function confirmRename() {
  const input = document.getElementById('pm-rename-input');
  const newName = input ? input.value.trim() : '';
  if (!newName) {
    pmSetMessage('Profile 名称不能为空');
    return;
  }
  if (!pmRenamingName) return;
  renameProfile(pmRenamingName, newName);
}

/**
 * 取消改名
 */
function cancelRename() {
  pmRenamingName = '';
  pmSetMessage('');
  pmLoadProfiles();
}

/**
 * 切换到指定 Profile（切换后刷新页面让配置真正生效）
 */
async function switchProfile(name) {
  if (!name || pmRenamingName) return;

  const result = await pmRequest('/profile/switch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });

  if (!result.ok) {
    pmSetMessage(result.error);
    return;
  }

  pmSetMessage(`已切换到「${name}」，正在刷新...`, true);
  closeProfileManager();
  // 刷新页面以应用新 profile 的设置
  window.location.reload();
}

/**
 * Profile 名校验（与后端 validate_profile_name 保持一致）
 */
function pmValidateName(name) {
  if (!name) return { ok: false, error: 'Profile 名称不能为空' };
  if (name.length > 32) return { ok: false, error: 'Profile 名称不能超过 32 个字符' };
  if (!/^[A-Za-z0-9_-]+$/.test(name)) {
    return { ok: false, error: 'Profile 名称只能包含字母、数字、下划线、连字符' };
  }
  return { ok: true, error: '' };
}

// ── 交互绑定：点遮罩关闭 / Esc 关闭 ──
document.addEventListener('click', (e) => {
  const modal = document.getElementById('profile-manager-modal');
  if (modal && e.target === modal) closeProfileManager();
});

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  const modal = document.getElementById('profile-manager-modal');
  if (modal && modal.classList.contains('open')) closeProfileManager();
});
