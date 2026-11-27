// app/frontend/js/chat-search.js —— 会话内搜索（A-033）
//
// 职责：在当前会话的消息里搜索 → 结果下拉 → 点击跳转并高亮
// 依赖（⚠ 全部只能走 window —— chat.js 是 IIFE，里面的 let 是局部变量）：
//   Chat.currentSession()  取当前会话 id
//   jumpToMessage()        跳到命中消息（window 上的裸函数）
//   escapeHtml()           util.js 挂的全局
//
// ⚠⚠ 2026-10-07 实测：原先这里直接读裸 `currentSessionId`，
//   而它在 chat.js 里是 IIFE 内的 `let`（window.currentSessionId 计数 = 0）
//   ⇒ **每次搜索都 `ReferenceError`** ⇒ A-033 会话内搜索从未成功过。
//   而本文件第 4 行的注释写着「依赖：chat.js 的 currentSessionId」，
//   读起来像是接好了 —— 这是本项目最阴的一种：注释在骗人。

// ── 状态 ──

let _cmSearchTimeout = null;
let _cmSearchResults = [];

// ── 主流程 ──

/**
 * 在会话内搜索（防抖 250ms 后由输入事件调用）
 * @param {string} query
 */
async function cmSearchInChat(query) {
  const resultsEl = document.getElementById('cm-search-results');
  const countEl = document.getElementById('cm-search-count');
  if (!resultsEl) return;

  const q = (query || '').trim();

  // ⚠ 必须走 Chat.currentSession()：裸 currentSessionId 是 chat.js 的 IIFE 局部变量
  const _sid = (window.Chat && Chat.currentSession) ? Chat.currentSession() : null;
  if (!q || !_sid) {
    resultsEl.classList.remove('show');
    resultsEl.innerHTML = '';
    if (countEl) countEl.textContent = '';
    return;
  }

  try {
    const resp = await fetch(
      `/api/chat/sessions/${encodeURIComponent(_sid)}/search?q=${encodeURIComponent(q)}`
    );
    const data = await resp.json().catch(() => null);
    _cmSearchResults = (data && data.results) || [];
  } catch (e) {
    _cmSearchResults = [];
  }

  cmRenderSearchResults(q);
}

/**
 * 渲染结果下拉
 */
function cmRenderSearchResults(query) {
  const resultsEl = document.getElementById('cm-search-results');
  const countEl = document.getElementById('cm-search-count');
  if (!resultsEl) return;

  if (countEl) {
    countEl.textContent = _cmSearchResults.length
      ? `${_cmSearchResults.length} 条`
      : (query ? '无结果' : '');
  }

  if (_cmSearchResults.length === 0) {
    resultsEl.innerHTML = `<div class="result-empty">没有匹配的消息</div>`;
    resultsEl.classList.add('show');
    return;
  }

  resultsEl.innerHTML = '';
  _cmSearchResults.forEach((r) => {
    const item = document.createElement('div');
    item.className = 'result-item';
    item.innerHTML = `
      <span class="result-role ${r.role === 'user' ? 'user' : ''}">${r.role === 'user' ? '你' : '助手'}</span>
      <span class="result-snippet">${_cmHighlight(r.snippet || '', query)}</span>
    `;
    item.addEventListener('click', () => {
      cmJumpToResult(r.index);
    });
    resultsEl.appendChild(item);
  });
  resultsEl.classList.add('show');
}

/**
 * 跳转到命中消息。
 *
 * ⚠⚠ `jumpToMessage` 曾**只有调用方没有定义方** —— 那句守卫恒假，
 *   所以点搜索结果永远不跳转。已由 `7e66212` 之后的补丁补上实现。
 */
function cmJumpToResult(index) {
  // 若跳转目标还没渲染（例如会话刚切换），先尝试渲染整列表
  const ok = window.jumpToMessage ? window.jumpToMessage(index) : false;
  if (ok) {
    // 收起下拉，保留搜索词
    const resultsEl = document.getElementById('cm-search-results');
    if (resultsEl) resultsEl.classList.remove('show');
  }
}

/**
 * 清空搜索
 */
function cmClearSearch() {
  const input = document.getElementById('cm-search-input');
  const resultsEl = document.getElementById('cm-search-results');
  const countEl = document.getElementById('cm-search-count');
  if (input) input.value = '';
  if (resultsEl) { resultsEl.classList.remove('show'); resultsEl.innerHTML = ''; }
  if (countEl) countEl.textContent = '';
  _cmSearchResults = [];
}

/**
 * 把命中片段包上 <mark>（先转义再插标记，防注入）
 */
function _cmHighlight(snippet, query) {
  const esc = (s) => String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const s = esc(snippet);
  if (!query) return s;
  const q = esc(query);
  // 不区分大小写替换（escape 后 query 里可能含转义实体，直接找原文更稳）
  const idx = s.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return s;
  return s.slice(0, idx) + '<mark>' + s.slice(idx, idx + q.length) + '</mark>' + s.slice(idx + q.length);
}

// ── 事件绑定 ──

function cmInitSearch() {
  const input = document.getElementById('cm-search-input');
  if (!input || input.dataset.bound === '1') return;
  input.dataset.bound = '1';

  input.addEventListener('input', () => {
    clearTimeout(_cmSearchTimeout);
    _cmSearchTimeout = setTimeout(() => cmSearchInChat(input.value), 250);
  });

  // Esc 清空并收起
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      cmClearSearch();
      input.blur();
    }
  });

  // 点击别处收起结果
  document.addEventListener('click', (e) => {
    const bar = document.getElementById('cm-searchbar');
    const resultsEl = document.getElementById('cm-search-results');
    if (bar && resultsEl && !bar.contains(e.target)) {
      resultsEl.classList.remove('show');
    }
  });

  // Cmd/Ctrl + F 聚焦搜索框
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'f') {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
}

document.addEventListener('ra:assembled', cmInitSearch);
if (document.readyState === 'complete') cmInitSearch();
