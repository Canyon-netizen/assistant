// app/frontend/js/profile.js (A-013-1 / A-027-1)
// Profile 选择与管理逻辑 + 当前激活 Profile 展示
//
// A-027 增量：
//   - fetchCurrentProfileInfo() / fetchCurrentProfile()：取当前激活 Profile
//     优先级 /profile/current → /profile/active → /profile/list 里的 active → default
//   - renderCurrentProfile(elId)：把当前激活 Profile 渲染到指定元素；
//     不传 elId 时渲染所有带 [data-profile-current] 的元素
//   - selectProfile() 切换成功后**先显示**切换结果，再刷新页面加载新配置
//
// 降级：所有网络请求都不抛异常，端点缺失时退回上一个数据源，最终退回 'default'，
//       页面永远不会因为 Profile 接口坏掉而白屏。

// 当前激活 Profile 名（'' = 尚未取到）
let currentProfileName = '';

async function profileFetchJson(url, options) {
  try {
    const resp = await fetch(url, options);
    let data = null;
    try {
      data = await resp.json();
    } catch (e) {
      data = null;
    }
    return { ok: !!data, data: data, httpOk: resp.ok, error: '' };
  } catch (e) {
    return { ok: false, data: null, httpOk: false, error: (e && e.message) ? e.message : String(e) };
  }
}

/**
 * 把各种返回形状整成 {name, model, isDefault}
 * 兼容：纯字符串 / {name} / {active} / {current} / {profile: {...}}
 */
function profileNormalizeCurrent(raw) {
  if (!raw) return null;
  if (typeof raw === 'string') {
    return { name: raw, model: '', provider: '', profileModel: '', modelBasis: 'unavailable', isDefault: raw === 'default' };
  }
  if (typeof raw !== 'object') return null;
  const inner = (raw.profile && typeof raw.profile === 'object') ? raw.profile : {};
  const name = raw.name || raw.active || raw.current || inner.name || '';
  if (!name) return null;
  const llm = (inner.llm && typeof inner.llm === 'object') ? inner.llm : {};
  // 老端点和列表的模型来自档案快照，不能据此声称当前配置或历史生成身份。
  const basis = raw.model_basis || 'profile_snapshot';
  const saved = llm.provider === 'ollama' || !llm.provider ? llm.ollama_model : llm.llm_model;
  return {
    name: String(name),
    model: basis === 'current_settings' ? String(raw.model || '') : '',
    provider: basis === 'current_settings' ? String(raw.provider || '') : '',
    profileModel: String(raw.profile_model || (basis === 'profile_snapshot' ? raw.model || saved || '' : '')),
    modelBasis: basis,
    isDefault: raw.is_default === true || String(name) === 'default'
  };
}

/**
 * 取当前激活 Profile 信息（带三级降级，永不抛异常）
 */
async function fetchCurrentProfileInfo() {
  // 1) A-027 专用端点
  const r1 = await profileFetchJson('/profile/current');
  const info1 = r1.httpOk ? profileNormalizeCurrent(r1.data) : null;
  if (info1) return info1;

  // 2) A-026 端点
  const r2 = await profileFetchJson('/profile/active');
  const info2 = r2.httpOk ? profileNormalizeCurrent(r2.data) : null;
  if (info2) return info2;

  // 3) 从列表里挑 active 的那条
  const r3 = await profileFetchJson('/profile/list');
  let list = r3.httpOk ? r3.data : null;
  if (list && !Array.isArray(list) && Array.isArray(list.profiles)) list = list.profiles;
  if (Array.isArray(list)) {
    const hit = list.find(p => p && (p.active === true || p.name === currentProfileName));
    if (hit && hit.name) {
      return profileNormalizeCurrent(hit);
    }
  }

  // 4) 兜底：不报错，退回 default
  const fallback = currentProfileName || 'default';
  return { name: fallback, model: '', provider: '', profileModel: '', modelBasis: 'unavailable', isDefault: fallback === 'default', degraded: true };
}

/**
 * 只取当前激活 Profile 名（返回字符串，永不抛异常）
 */
async function fetchCurrentProfile() {
  const info = await fetchCurrentProfileInfo();
  currentProfileName = info.name || 'default';
  return currentProfileName;
}

/**
 * 渲染"当前激活 Profile"。
 * @param {string} [elId] 目标元素 id；省略则渲染所有 [data-profile-current]
 * @returns {Promise<boolean>} 是否真的渲染了（页面上没有目标元素时返回 false，不发请求）
 */
async function renderCurrentProfile(elId) {
  const els = [];
  if (elId) {
    const el = document.getElementById(elId);
    if (el) els.push(el);
  }
  document.querySelectorAll('[data-profile-current]').forEach((el) => {
    if (els.indexOf(el) === -1) els.push(el);
  });
  if (els.length === 0) return false;

  const info = await fetchCurrentProfileInfo();
  currentProfileName = info.name || 'default';
  els.forEach((el) => profilePaintCurrent(el, info));
  return true;
}

/**
 * 画一个"当前 Profile"元素。
 * 默认只写 textContent（天然免 XSS）；带 data-profile-rich 的元素才渲染结构，
 * 其中所有动态文本都经过 escapeHtml。
 */
function profilePaintCurrent(el, info) {
  if (!el || !info) return;
  const name = info.name || 'default';
  const model = info.modelBasis === 'current_settings' ? info.model || '' : '';
  const current = model ? `当前配置模型：${info.provider || ''} · ${model}` : '当前配置模型尚未读取';
  const saved = info.profileModel ? `；档案保存模型：${info.profileModel}` : '';
  const tip = `配置档案：${name}；${current}${saved}`;

  if (!el.hasAttribute('data-profile-rich')) {
    el.textContent = name;
  } else {
    el.innerHTML =
      '<span class="profile-current-label">Profile</span>' +
      `<span class="profile-current-name">${escapeHtml(name)}</span>` +
      (model ? `<span class="profile-current-model">${escapeHtml(model)}</span>` : '');
  }
  el.title = tip;
  el.setAttribute('data-profile-name', name);
  el.setAttribute('data-profile-default', info.isDefault ? '1' : '0');
  el.classList.toggle('is-default', !!info.isDefault);
}

/**
 * 打开 Profile 选择模态框
 */
function openProfileModal() {
  const modal = document.getElementById('profile-modal');
  if (!modal) {
    // ⚠ 同 openSettings：原来也是裸 return，点了没反应且无处可查。
    //   说清是「组件没挂上」而不是「点了没用」，排查方向完全不同。
    console.warn('[profile] #profile-modal 不存在 ⇒ 组件 components/profile-select.html 没挂上'
      + '（看 [assembler] 的日志）');
    if (typeof showToast === 'function') {
      showToast('Profile 面板没加载出来（页面组件未装配）', { type: 'error', duration: 6000 });
    }
    return;
  }
  modal.classList.add('open');
  loadProfiles();
}

/**
 * 关闭 Profile 选择模态框
 */
function closeProfileModal() {
  const modal = document.getElementById('profile-modal');
  if (modal) modal.classList.remove('open');
  const form = document.getElementById('new-profile-form');
  if (form) form.classList.remove('show');
}

/**
 * 加载所有 Profile 并渲染列表
 */
async function loadProfiles() {
  const container = document.getElementById('profile-list');
  if (!container) {
    // 没有列表容器，也顺手刷新一下"当前 Profile"显示
    renderCurrentProfile();
    return;
  }

  container.innerHTML = '<div style="color: var(--fg-dim, #9aa0a6); padding: 12px;">加载中...</div>';

  try {
    const resp = await fetch('/profile/list');
    const profiles = await resp.json();

    if (!profiles || profiles.length === 0) {
      container.innerHTML = '<div style="color: var(--fg-dim, #9aa0a6); padding: 12px;">暂无 Profile</div>';
      return;
    }

    container.innerHTML = profiles.map(p => `
      <div class="profile-card ${p.active ? 'active' : ''}" onclick="selectProfile('${escapeHtml(p.name)}')">
        <div class="profile-info-wrap">
          <div class="profile-name">${escapeHtml(p.name)}</div>
          <div class="profile-info">${p.active ? '当前使用中' : '点击切换'}</div>
        </div>
        <div class="profile-actions">
          ${p.active ? '<span class="badge-active">当前</span>' : ''}
          ${p.name !== 'default' ? `<button class="delete" onclick="event.stopPropagation(); deleteProfile('${escapeHtml(p.name)}')">删除</button>` : ''}
        </div>
      </div>
    `).join('');

    // 列表里带 active 标记 → 同步"当前激活 Profile"显示（A-027）
    const activeOne = profiles.find(p => p && p.active);
    if (activeOne && activeOne.name) currentProfileName = String(activeOne.name);
    renderCurrentProfile();
  } catch (e) {
    container.innerHTML = `<div style="color: var(--error, #f44336); padding: 12px;">加载失败: ${escapeHtml(e.message)}</div>`;
  }
}

/**
 * 选择/切换到指定 Profile
 * 切换成功后先把"当前激活 Profile"显示出来，再刷新页面加载新配置（A-027）
 */
async function selectProfile(name) {
  const result = await profileFetchJson('/profile/switch', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ name })
  });
  const data = result.data || {};

  if (!(result.ok && (data.status === 'ok' || data.ok === true))) {
    alert('切换失败: ' + (data.error || result.error || '未知错误'));
    return;
  }

  const active = String(data.active || data.name || name);
  currentProfileName = active;
  closeProfileModal();

  // 1) 先显示切换结果（用户能立刻看到切到了哪个 Profile）
  const shown = await renderCurrentProfile();

  // 2) 再刷新页面，让新 Profile 的整套配置（模型 / 主题 / 参数）生效
  if (typeof showToast === 'function') {
    showToast(`已切换到「${active}」`);
  }
  window.setTimeout(() => window.location.reload(), shown ? 600 : 0);
}

/**
 * 删除指定 Profile
 */
async function deleteProfile(name) {
  if (!confirm(`确定删除 Profile "${name}"？此操作不可恢复。`)) return;

  const result = await profileFetchJson('/profile/delete', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ name })
  });
  const data = result.data || {};

  if (result.ok && (data.status === 'ok' || data.ok === true)) {
    if (data.active) currentProfileName = String(data.active);
    loadProfiles();
    renderCurrentProfile();
  } else {
    alert('删除失败: ' + (data.error || result.error || '未知错误'));
  }
}

/**
 * 显示新建 Profile 输入框
 */
function showCreateProfileForm() {
  const form = document.getElementById('new-profile-form');
  if (form) {
    form.classList.add('show');
    const input = document.getElementById('new-profile-name');
    if (input) input.focus();
  }
}

/**
 * 确认创建新 Profile
 */
async function confirmCreateProfile() {
  const input = document.getElementById('new-profile-name');
  const name = input ? input.value.trim() : '';

  if (!name) {
    alert('请输入 Profile 名称');
    return;
  }

  const result = await profileFetchJson('/profile/create', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ name })
  });
  const data = result.data || {};

  if (result.ok && (data.status === 'ok' || data.ok === true)) {
    if (input) input.value = '';
    loadProfiles();
  } else {
    alert('创建失败: ' + (data.error || result.error || '未知错误'));
  }
}

/**
 * HTML 转义（防止 XSS）
 */

// ── 初始化：页面加载后就把"当前激活 Profile"显示出来 ──
function initCurrentProfileDisplay() {
  renderCurrentProfile();
}

// 供其他模块使用的最小接口（可选依赖，用不到也不影响）
if (typeof window !== 'undefined') {
  window.ProfileCurrent = {
    render: renderCurrentProfile,
    fetch: fetchCurrentProfile,
    info: fetchCurrentProfileInfo,
    get: () => currentProfileName
  };
}

// 点击背景关闭模态框
document.addEventListener('click', (e) => {
  const modal = document.getElementById('profile-modal');
  if (modal && e.target === modal) {
    closeProfileModal();
  }
});

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initCurrentProfileDisplay);
} else {
  initCurrentProfileDisplay();
}
