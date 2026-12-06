// app/frontend/js/chat-history.js —— 左侧历史列表逻辑（A-031）
//
// 职责：加载/渲染/搜索/切换/删除会话
// 依赖：chat.js 的 currentSessionId / messages / loadSession / createNewChat / renderMessages

// ── 状态 ──

let _historySearchTimeout = null;   // 防抖计时器

// ── 加载并渲染 ──

/**
 * 从后端加载会话列表，渲染到侧边栏
 * @param {string} search - 搜索关键词（空=全部）
 */
async function cmLoadHistory(search = '') {
  const list = document.getElementById('history-list');
  if (!list) return;

  list.innerHTML = '<div class="sidebar-loading">加载中</div>';

  try {
    const url = search
      ? `/api/chat/sessions?search=${encodeURIComponent(search)}`
      : '/api/chat/sessions';
    const resp = await fetch(url);
    const data = await resp.json().catch(() => null);

    if (!data || !Array.isArray(data.sessions)) {
      list.innerHTML = '<div class="sidebar-empty"><div class="icon">⚠️</div><div>加载失败</div></div>';
      return;
    }

    const sessions = data.sessions;
    if (sessions.length === 0) {
      list.innerHTML = `<div class="sidebar-empty">
        <div class="icon">📭</div>
        <div>${search ? '没有匹配的对话' : '暂无对话记录'}</div>
      </div>`;
      return;
    }

    list.innerHTML = '';
    const frag = document.createDocumentFragment();
    sessions.forEach(s => frag.appendChild(_buildHistoryItem(s)));
    list.appendChild(frag);

    _markActive();
  } catch (e) {
    list.innerHTML = '<div class="sidebar-empty"><div class="icon">⚠️</div><div>网络错误</div></div>';
  }
}

/**
 * 构造单条历史项的 DOM
 */
function _buildHistoryItem(session) {
  const el = document.createElement('div');
  el.className = 'history-item';
  el.dataset.id = session.id;

  // 格式化时间
  const time = session.updated_at
    ? _formatRelativeTime(session.updated_at)
    : '';

  // 消息数量
  const count = session.message_count || 0;

  el.innerHTML = `
    <div class="history-item-title">${session.origin === 'autoresearch' || session.autoresearch ? '<span class="history-autoresearch-badge">AutoResearch</span>' : ''}${_escapeHtml(session.title || '新对话')}</div>
    <div class="history-item-meta">
      <span>${time}</span>
      <span>${count} 条</span>
    </div>
    ${session.preview ? `<div class="history-item-preview">${_escapeHtml(session.preview)}</div>` : ''}
    <div class="history-item-actions">
      <button onclick="event.stopPropagation(); cmExportSession('${session.id}', this)" title="导出">📤</button>
      <button onclick="event.stopPropagation(); cmRenameSession('${session.id}')" title="重命名">✏️</button>
      <button onclick="event.stopPropagation(); cmDeleteSession('${session.id}')" title="删除">🗑️</button>
    </div>
  `;

  el.addEventListener('click', () => cmSwitchToSession(session.id));
  return el;
}

/**
 * 标记当前会话为 active
 */
function _markActive() {
  document.querySelectorAll('.history-item').forEach(el => {
    el.classList.toggle('active', el.dataset.id === currentSessionId);
  });
}

/**
 * 刷新侧边栏（供 chat.js sendMessage 成功后调用）
 */
function cmRefreshSidebar() {
  const searchInput = document.getElementById('history-search');
  cmLoadHistory(searchInput ? searchInput.value : '');
}

// ── 搜索 ──

/**
 * 绑定搜索输入框（防抖 300ms）
 */
function cmInitHistorySearch() {
  const input = document.getElementById('history-search');
  if (!input || input.dataset.bound) return;
  input.dataset.bound = '1';

  input.addEventListener('input', () => {
    clearTimeout(_historySearchTimeout);
    _historySearchTimeout = setTimeout(() => {
      cmLoadHistory(input.value.trim());
    }, 300);
  });
}

// ── 会话操作 ──

/**
 * 切换到指定会话
 */
async function cmSwitchToSession(sessionId) {
  if (sessionId === currentSessionId) return;
  await loadSession(sessionId);
  _markActive();
}

/**
 * 新建对话（同步侧边栏）
 * @returns {Promise<string|null>} 新会话 id
 */
async function cmNewChat() {
  const id = await createNewChat();
  await cmLoadHistory();
  if (id) {
    currentSessionId = id;
    _markActive();
  }
  return id;
}

/**
 * 删除会话
 */
async function cmDeleteSession(sessionId) {
  if (!confirm('确定删除这条对话？')) return;

  try {
    const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, {
      method: 'DELETE',
    });
    const data = await resp.json().catch(() => null);

    if (data && data.status === 'ok') {
      // 删的是当前会话 → 切到最新
      if (sessionId === currentSessionId) {
        await cmNewChat();
      }
      cmLoadHistory(document.getElementById('history-search')?.value || '');
    } else {
      showToast('删除失败', { type: 'error' });
    }
  } catch (e) {
    showToast('删除失败：' + (e && e.message ? e.message : e), { type: 'error' });
  }
}

/**
 * 重命名会话
 */
async function cmRenameSession(sessionId) {
  const session = await _loadSession(sessionId);
  if (!session) return;

  const newTitle = prompt('输入新标题：', session.title || '');
  if (newTitle === null) return;  // 用户取消

  const trimmed = newTitle.trim();
  if (!trimmed) return;

  try {
    const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: trimmed }),
    });
    const data = await resp.json().catch(() => null);

    if (data && data.status === 'ok') {
      cmLoadHistory(document.getElementById('history-search')?.value || '');
      // 如果是当前会话，同步更新标题
      if (sessionId === currentSessionId) {
        session.title = trimmed;
      }
    } else {
      showToast('重命名失败', { type: 'error' });
    }
  } catch (e) {
    showToast('重命名失败：' + (e && e.message ? e.message : e), { type: 'error' });
  }
}

// ── 导出（A-034） ──

let _exportMenuEl = null;

/**
 * 导出会话：弹小菜单选格式 → 下载
 * @param {string} sessionId
 * @param {HTMLElement} [anchorEl] 定位参考（导出按钮）
 */
function cmExportSession(sessionId, anchorEl) {
  _closeExportMenu();

  const menu = document.createElement('div');
  menu.className = 'cm-export-menu';
  menu.innerHTML = `
    <div class="export-option" data-fmt="md">📄 Markdown (.md)</div>
    <div class="export-option" data-fmt="html">🌐 HTML (.html)</div>
  `;

  // 定位到按钮附近
  const rect = anchorEl && anchorEl.getBoundingClientRect
    ? anchorEl.getBoundingClientRect()
    : { left: 200, bottom: 200, right: 220 };
  menu.style.left = Math.min(rect.left, window.innerWidth - 180) + 'px';
  menu.style.top = Math.min(rect.bottom + 4, window.innerHeight - 100) + 'px';

  menu.querySelectorAll('.export-option').forEach((opt) => {
    opt.addEventListener('click', async (e) => {
      e.stopPropagation();
      const fmt = opt.dataset.fmt;
      _closeExportMenu();
      await cmDownloadSession(sessionId, fmt);
    });
  });

  document.body.appendChild(menu);
  _exportMenuEl = menu;

  // 点别处关闭
  setTimeout(() => {
    document.addEventListener('click', _closeExportMenu, { once: true });
  }, 0);
}

function _closeExportMenu() {
  if (_exportMenuEl) {
    _exportMenuEl.remove();
    _exportMenuEl = null;
  }
}

/**
 * 拉取导出内容并触发下载
 */
async function cmDownloadSession(sessionId, format) {
  try {
    const resp = await fetch(
      `/api/chat/sessions/${encodeURIComponent(sessionId)}/export?format=${encodeURIComponent(format)}`
    );
    const data = await resp.json().catch(() => null);

    if (!data || data.status !== 'ok') {
      showToast('导出失败：' + ((data && data.error) || `HTTP ${resp.status}`), { type: 'error' });
      return;
    }

    const blob = new Blob([data.content], { type: data.media_type || 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = data.filename || `对话.${format}`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      a.remove();
      URL.revokeObjectURL(url);
    }, 100);
    showToast('已导出 ' + a.download, { type: 'success' });
  } catch (e) {
    showToast('导出失败：' + (e && e.message ? e.message : e), { type: 'error' });
  }
}

// ── 工具 ──

async function _loadSession(sessionId) {
  try {
    const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}`);
    const data = await resp.json();
    return (data && data.status === 'ok') ? data.session : null;
  } catch { return null; }
}

function _escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function _formatRelativeTime(iso) {
  if (!iso) return '';
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days = Math.floor(diff / 86400000);

  if (mins < 1) return '刚刚';
  if (mins < 60) return `${mins} 分钟前`;
  if (hours < 24) return `${hours} 小时前`;
  if (days < 7) return `${days} 天前`;
  return new Date(iso).toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' });
}

// ── 装配 ──

// 侧边栏加载完成后初始化搜索
document.addEventListener('ra:assembled', () => {
  cmInitHistorySearch();
  cmLoadHistory();
});

// 如果装配已完成，直接初始化
if (document.readyState === 'complete') {
  cmInitHistorySearch();
  cmLoadHistory();
}
