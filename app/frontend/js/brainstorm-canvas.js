/* Nexus v2.0 Phase 2：思维风暴（Brainstorm Studio）双视图交互式思维脑图。
 * - 原生轻量 SVG 贝塞尔连线 + 可拖拽 HTML 卡片节点，零第三方重型库；
 * - 支持「🧠 思维脑图画布 ⇄ 📝 结构化大纲」双视图实时切换（共享同一份状态）；
 * - 节点操作：✨ 继续发散 (Expand)、🛡️ 红队拍砖 (Critique)、💬 就此开对话、＋ 手动子节点、✂️ 剪枝/恢复、🚀 一键立项；
 * - 受可选功能模块开关 `brainstorm_mindmap` 控制。
 */
(function () {
  'use strict';

  const API = '/api/brainstorm';
  const VIEW_MODE_KEY = 'ra_brainstorm_view_mode_v1';

  const KIND_META = {
    root: { icon: '🎯', label: '核心问题' },
    idea: { icon: '💡', label: '想法' },
    subtopic: { icon: '🌿', label: '子方向' },
    evidence: { icon: '📄', label: '论文证据' },
    critique: { icon: '⚠️', label: '红队质疑' },
    kill_test: { icon: '🧪', label: 'Kill-Test' },
  };

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  let viewMode = 'mindmap'; // 'mindmap' | 'outline'
  try {
    const saved = window.localStorage?.getItem(VIEW_MODE_KEY);
    if (saved === 'mindmap' || saved === 'outline') viewMode = saved;
  } catch (_) {}

  const state = {
    scopeProjectId: '',
    scopeProjectTitle: '',
    freeMode: false,
    maps: [],
    activeMap: null,
    selectedNodeId: '',
    showPruned: true,
    busy: false,
    statusText: '',
    createOpen: false,
    addChildOpen: false,
    panX: 24,
    panY: 20,
    zoom: 1.0,
  };

  let dragCtx = null;

  async function api(path, { method = 'GET', body } = {}) {
    const resp = await fetch(API + path, {
      method,
      ...(body !== undefined ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.status === 'error') {
      throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${resp.status}`);
    }
    return data;
  }

  function ensureViewContainer() {
    let sec = document.getElementById('view-brainstorm');
    if (sec) return sec;
    const main = document.getElementById('main');
    if (!main || typeof document.createElement !== 'function') return null;
    sec = document.createElement('section');
    sec.id = 'view-brainstorm';
    sec.className = 'view-panel hidden';
    sec.dataset.viewPanel = 'brainstorm';
    sec.setAttribute('aria-label', '思维风暴与思维脑图');
    const composer = document.getElementById('composer');
    if (composer && typeof main.insertBefore === 'function') {
      main.insertBefore(sec, composer);
    } else {
      main.appendChild(sec);
    }
    bindContainerEvents(sec);
    return sec;
  }

  function showBrainstormPanel() {
    const sec = ensureViewContainer();
    if (!sec) return null;
    if (typeof window.setActivity === 'function') {
      window.setActivity('brainstorm');
      if (document.body?.dataset) document.body.dataset.activeView = 'brainstorm';
      return sec;
    }
    for (const panel of document.querySelectorAll?.('[data-view-panel]') || []) {
      if (panel.id !== 'view-brainstorm') {
        panel.classList?.add?.('hidden');
      }
    }
    const composer = document.getElementById('composer');
    if (composer) composer.classList?.add?.('hidden');
    sec.classList?.remove?.('hidden');
    if (document.body?.dataset) document.body.dataset.activeView = 'brainstorm';
    if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent('activity-changed', { detail: { name: 'brainstorm' } }));
    }
    return sec;
  }

  function hideBrainstormPanel() {
    const sec = document.getElementById('view-brainstorm');
    if (sec) sec.classList?.add?.('hidden');
    const composer = document.getElementById('composer');
    if (composer && document.body?.dataset?.activeView === 'chat') {
      composer.classList?.remove?.('hidden');
    }
  }

  function setViewMode(nextMode) {
    if (nextMode !== 'mindmap' && nextMode !== 'outline') return;
    viewMode = nextMode;
    try { window.localStorage?.setItem(VIEW_MODE_KEY, viewMode); } catch (_) {}
    render();
  }

  function activeNodes() {
    const list = state.activeMap?.nodes || [];
    return state.showPruned ? list : list.filter(n => n.status !== 'pruned');
  }

  function selectedNode() {
    const list = state.activeMap?.nodes || [];
    return list.find(n => n.id === state.selectedNodeId) || list[0] || null;
  }

  function buildHierarchy(nodes) {
    const byId = new Map(nodes.map(n => [n.id, n]));
    const children = new Map();
    const roots = [];
    for (const n of nodes) {
      if (n.parent_id && byId.has(n.parent_id)) {
        if (!children.has(n.parent_id)) children.set(n.parent_id, []);
        children.get(n.parent_id).push(n);
      } else {
        roots.push(n);
      }
    }
    return { byId, children, roots };
  }

  function renderMindMapCanvas(nodes) {
    const byId = new Map(nodes.map(n => [n.id, n]));
    const nodeW = 244;
    const nodeH = 92;
    const edges = [];
    for (const node of nodes) {
      if (!node.parent_id || !byId.has(node.parent_id)) continue;
      const parent = byId.get(node.parent_id);
      const x1 = Number(parent.x || 0) + nodeW;
      const y1 = Number(parent.y || 0) + nodeH / 2;
      const x2 = Number(node.x || 0);
      const y2 = Number(node.y || 0) + nodeH / 2;
      const dx = Math.max(48, Math.abs(x2 - x1) * 0.45);
      const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
      edges.push(`<path class="v2-bs-edge${node.status === 'pruned' ? ' is-pruned' : ''}" d="${d}" />`);
    }

    const cards = nodes.map(node => {
      const meta = KIND_META[node.kind] || KIND_META.idea;
      const selected = node.id === state.selectedNodeId;
      const pruned = node.status === 'pruned';
      const promoted = node.status === 'promoted';
      const papers = Array.isArray(node.paper_ids) ? node.paper_ids : [];
      return `
        <div class="v2-bs-node${selected ? ' is-selected' : ''}${pruned ? ' is-pruned' : ''}"
             data-bs-node="${esc(node.id)}" data-kind="${esc(node.kind)}"
             style="left:${Number(node.x || 0)}px;top:${Number(node.y || 0)}px;">
          <div class="v2-bs-node-head">
            <span>${meta.icon} ${esc(meta.label)}</span>
            <span>${promoted ? '🚀 已立项' : pruned ? '✂️ 已剪枝' : ''}</span>
          </div>
          <div class="v2-bs-node-title">${esc(node.title)}</div>
          ${node.summary ? `<div class="v2-bs-node-summary">${esc(node.summary)}</div>` : ''}
          ${papers.length ? `<div class="v2-bs-node-papers">${papers.slice(0, 3).map(p => `<span class="v2-bs-paper-chip">📄 ${esc(p)}</span>`).join('')}</div>` : ''}
        </div>
      `;
    }).join('');

    return `
      <div class="v2-bs-stage" id="v2-bs-stage">
        <div class="v2-bs-viewport" id="v2-bs-viewport"
             style="transform:translate(${state.panX}px, ${state.panY}px) scale(${state.zoom});">
          <svg class="v2-bs-edges" aria-hidden="true">${edges.join('')}</svg>
          ${cards}
        </div>
      </div>
    `;
  }

  function renderOutlineList(nodes) {
    const { children, roots } = buildHierarchy(nodes);
    const items = [];
    const visited = new Set();

    function walk(node, depth) {
      if (visited.has(node.id)) return;
      visited.add(node.id);
      const meta = KIND_META[node.kind] || KIND_META.idea;
      const selected = node.id === state.selectedNodeId;
      const pruned = node.status === 'pruned';
      const promoted = node.status === 'promoted';
      const papers = Array.isArray(node.paper_ids) ? node.paper_ids : [];
      items.push(`
        <div class="v2-bs-outline-item${selected ? ' is-selected' : ''}${pruned ? ' is-pruned' : ''}"
             data-bs-node="${esc(node.id)}" style="margin-left:${Math.min(depth, 5) * 24}px;">
          <div class="v2-bs-outline-top">
            <div>
              <span>${meta.icon} <strong>${esc(node.title)}</strong></span>
              <span class="v2-module-cat">${esc(meta.label)}</span>
              ${promoted ? '<span class="v2-module-cat">🚀 已立项</span>' : ''}
              ${pruned ? '<span class="v2-module-cat">✂️ 已剪枝</span>' : ''}
            </div>
            <div class="v2-bs-outline-actions">
              <button type="button" class="v2-quick-btn" data-bs-node-act="expand" data-node-id="${esc(node.id)}">✨ 发散</button>
              <button type="button" class="v2-quick-btn" data-bs-node-act="critique" data-node-id="${esc(node.id)}">🛡️ 拍砖</button>
              <button type="button" class="v2-quick-btn" data-bs-node-act="chat" data-node-id="${esc(node.id)}">💬 开对话</button>
              ${node.kind !== 'root' ? `<button type="button" class="v2-quick-btn" data-bs-node-act="prune" data-node-id="${esc(node.id)}">${pruned ? '↶ 恢复' : '✂️ 剪枝'}</button>` : ''}
              <button type="button" class="v2-quick-btn" data-bs-node-act="promote" data-node-id="${esc(node.id)}">🚀 立项</button>
            </div>
          </div>
          ${node.summary ? `<div class="v2-bs-node-summary" style="-webkit-line-clamp:unset;">${esc(node.summary)}</div>` : ''}
          ${papers.length ? `<div class="v2-bs-node-papers">${papers.map(p => `<span class="v2-bs-paper-chip">📄 ${esc(p)}</span>`).join('')}</div>` : ''}
        </div>
      `);
      for (const child of children.get(node.id) || []) walk(child, depth + 1);
    }

    for (const r of roots) walk(r, 0);
    return `<div class="v2-bs-outline" id="v2-bs-outline">${items.join('')}</div>`;
  }

  function renderInspector(node) {
    if (!node) {
      return `<aside class="v2-bs-inspector"><p class="v2-module-desc">选中任意脑图节点后，可在此继续发散、红队拍砖、就该节点开启对话或一键立项。</p></aside>`;
    }
    const meta = KIND_META[node.kind] || KIND_META.idea;
    const pruned = node.status === 'pruned';
    const disabled = state.busy ? ' disabled' : '';
    return `
      <aside class="v2-bs-inspector" aria-label="节点检查与操作">
        <div>
          <span class="v2-module-cat">${meta.icon} ${esc(meta.label)}</span>
          ${node.status === 'promoted' ? '<span class="v2-module-cat">🚀 已立项</span>' : ''}
        </div>
        <h4>节点操作</h4>
        <input type="text" id="v2-bs-angle-input" placeholder="可选：输入发散角度或拍砖焦点…" />
        <div class="v2-bs-action-grid">
          <button type="button" data-bs-node-act="expand" data-node-id="${esc(node.id)}"${disabled}>✨ 继续发散</button>
          <button type="button" data-bs-node-act="critique" data-node-id="${esc(node.id)}"${disabled}>🛡️ 红队拍砖</button>
          <button type="button" data-bs-node-act="chat" data-node-id="${esc(node.id)}"${disabled}>💬 就此开对话</button>
          <button type="button" data-bs-node-act="toggle-add-child" data-node-id="${esc(node.id)}"${disabled}>＋ 手动子节点</button>
          ${node.kind !== 'root' ? `<button type="button" data-bs-node-act="prune" data-node-id="${esc(node.id)}"${disabled}>${pruned ? '↶ 恢复分支' : '✂️ 剪枝'}</button>` : ''}
          <button type="button" data-bs-node-act="promote" data-node-id="${esc(node.id)}"${disabled}>🚀 一键立项</button>
        </div>

        ${state.addChildOpen ? `
          <div class="wo-inspector-card">
            <strong>添加子节点</strong>
            <select id="v2-bs-child-kind">
              <option value="idea">💡 想法</option>
              <option value="subtopic">🌿 子方向</option>
              <option value="evidence">📄 论文证据</option>
              <option value="critique">⚠️ 红队质疑</option>
              <option value="kill_test">🧪 最小 Kill-Test</option>
            </select>
            <input type="text" id="v2-bs-child-title" placeholder="子节点标题…" />
            <textarea id="v2-bs-child-summary" rows="2" placeholder="简要说明或假设…"></textarea>
            <button type="button" class="v2-quick-btn" data-bs-act="submit-child">确认添加</button>
          </div>
        ` : ''}

        <h4>编辑当前节点</h4>
        <input type="text" id="v2-bs-edit-title" value="${esc(node.title)}" aria-label="节点标题" />
        <textarea id="v2-bs-edit-summary" rows="4" aria-label="节点说明" placeholder="补充研究逻辑、证据或验证思路…">${esc(node.summary || '')}</textarea>
        <div class="v2-bs-action-grid">
          <button type="button" data-bs-act="save-node"${disabled}>💾 保存节点</button>
          ${node.kind !== 'root' ? `<button type="button" data-bs-node-act="delete" data-node-id="${esc(node.id)}"${disabled}>🗑️ 删除分支</button>` : '<span></span>'}
        </div>
        ${Array.isArray(node.paper_ids) && node.paper_ids.length ? `
          <div>
            <strong>关联文献证据</strong>
            <div class="v2-bs-node-papers" style="margin-top:6px;">
              ${node.paper_ids.map(pid => `<span class="v2-bs-paper-chip">📄 ${esc(pid)}</span>`).join('')}
            </div>
          </div>
        ` : ''}
      </aside>
    `;
  }

  function render() {
    const sec = document.getElementById('view-brainstorm');
    if (!sec) return;
    const map = state.activeMap;
    const nodes = activeNodes();
    const sel = selectedNode();
    if (sel && sel.id !== state.selectedNodeId) state.selectedNodeId = sel.id;
    const scopeLabel = state.scopeProjectId
      ? `📌 项目风暴：${state.scopeProjectTitle || '当前课题'}`
      : '思维风暴';

    sec.innerHTML = `
      <div class="v2-bs-root">
        <div class="v2-bs-toolbar">
          <div class="v2-bs-toolbar-left">
            <strong style="font-size:13px;">${esc(scopeLabel)}</strong>
            <select class="v2-bs-select" id="v2-bs-map-select" aria-label="切换思维脑图">
              ${state.maps.length ? state.maps.map(m => `
                <option value="${esc(m.id)}" ${map?.id === m.id ? 'selected' : ''}>${esc(m.title)} (${m.node_count || 0})</option>
              `).join('') : '<option value="">（暂无脑图）</option>'}
            </select>
            <button type="button" class="v2-quick-btn" data-bs-act="toggle-create">＋ 新建脑图</button>
            <button type="button" class="v2-quick-btn" data-bs-act="import-minimax" ${state.busy ? 'disabled' : ''}>⚡ 导入 MiniMax 提案</button>
            ${state.scopeProjectId ? `<button type="button" class="v2-quick-btn" data-bs-act="switch-free">切到自由风暴</button>` : ''}
          </div>
          <div class="v2-bs-toolbar-right">
            ${viewMode === 'mindmap' && map ? `
              <button type="button" class="v2-quick-btn" data-bs-act="auto-layout">🪄 自动排版</button>
              <button type="button" class="v2-quick-btn" data-bs-act="zoom-in" title="放大">＋</button>
              <button type="button" class="v2-quick-btn" data-bs-act="zoom-out" title="缩小">−</button>
              <button type="button" class="v2-quick-btn" data-bs-act="zoom-reset" title="重置视图">100%</button>
            ` : ''}
            <button type="button" class="v2-quick-btn" data-bs-act="toggle-pruned">${state.showPruned ? '隐藏已剪枝' : '显示已剪枝'}</button>
            <div class="v2-bs-view-switch" role="tablist" aria-label="思维风暴视图模式">
              <button type="button" role="tab" class="v2-bs-view-btn${viewMode === 'mindmap' ? ' is-active' : ''}" data-bs-view="mindmap" aria-selected="${viewMode === 'mindmap'}">🧠 思维脑图</button>
              <button type="button" role="tab" class="v2-bs-view-btn${viewMode === 'outline' ? ' is-active' : ''}" data-bs-view="outline" aria-selected="${viewMode === 'outline'}">📝 大纲列表</button>
            </div>
          </div>
        </div>

        <div class="v2-bs-create-bar" id="v2-bs-create-bar" ${state.createOpen ? '' : 'hidden'}>
          <input type="text" id="v2-bs-new-title" placeholder="输入头脑风暴核心问题或灵感主题…" />
          <input type="text" id="v2-bs-new-topic" placeholder="补充约束、背景或目标（可选）" />
          <button type="button" class="v2-quick-btn" data-bs-act="submit-create">创建并开始发散</button>
          <button type="button" class="v2-quick-btn" data-bs-act="toggle-create">取消</button>
        </div>

        ${map ? `
          <div class="v2-bs-body">
            ${viewMode === 'mindmap' ? renderMindMapCanvas(nodes) : renderOutlineList(nodes)}
            ${renderInspector(sel)}
          </div>
        ` : `
          <div class="v2-bs-empty">
            <h3>尚未建立思维风暴画布</h3>
            <p>选一个想探索的问题，展开分支、记录证据，再把成熟的方向立为课题。</p>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="v2-quick-btn" data-bs-act="toggle-create">＋ 创建首张思维脑图</button>
              <button type="button" class="v2-quick-btn" data-bs-act="import-minimax">⚡ 从 MiniMax 提案生成脑图</button>
            </div>
          </div>
        `}

        <div class="v2-bs-status-bar">
          <span>${esc(state.statusText || (map ? `当前画布：${map.title} · 共 ${map.nodes?.length || 0} 个节点` : '就绪'))}</span>
          <span>模式：${viewMode === 'mindmap' ? '交互式思维脑图画布（可拖拽节点/平移缩放）' : '结构化大纲列表'} · 只读规划发散</span>
        </div>
      </div>
    `;
  }

  async function refreshMaps({ selectMapId = '' } = {}) {
    try {
      const qs = state.freeMode ? '?project_id=' : state.scopeProjectId ? `?project_id=${encodeURIComponent(state.scopeProjectId)}` : '';
      const data = await api('/maps' + qs);
      state.maps = data.maps || [];
      const targetId = selectMapId || (state.maps.some(m => m.id === state.activeMap?.id) ? state.activeMap.id : state.maps[0]?.id || '');
      if (targetId) {
        const detail = await api(`/maps/${encodeURIComponent(targetId)}`);
        state.activeMap = detail.map;
        if (!state.activeMap.nodes?.some(n => n.id === state.selectedNodeId)) {
          state.selectedNodeId = state.activeMap.nodes?.[0]?.id || '';
        }
      } else {
        state.activeMap = null;
        state.selectedNodeId = '';
      }
    } catch (err) {
      state.statusText = '读取思维脑图失败：' + (err?.message || err);
    }
    render();
  }

  async function open({ projectId = '', projectTitle = '', freeMode = false } = {}) {
    if (window.FeatureModules && !window.FeatureModules.isEnabled('brainstorm_mindmap')) {
      window.ResearchShell?.toast?.('思维风暴模块当前已关闭，可在「设置 → 功能模块」重新启用', 'info');
      return false;
    }
    state.freeMode = Boolean(freeMode);
    state.scopeProjectId = freeMode ? '' : String(projectId || '');
    state.scopeProjectTitle = freeMode ? '' : String(projectTitle || '');
    state.createOpen = false;
    state.addChildOpen = false;
    showBrainstormPanel();
    render();
    await refreshMaps();
    return true;
  }

  async function handleExpand(nodeId) {
    if (!state.activeMap || !nodeId || state.busy) return;
    const angle = String(document.getElementById('v2-bs-angle-input')?.value || '').trim();
    state.busy = true;
    state.statusText = '✨ 正在结合论文库向下发散子分支…';
    render();
    try {
      const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/expand`, {
        method: 'POST',
        body: { node_id: nodeId, angle, count: 4, use_llm: true },
      });
      state.activeMap = data.map;
      const modeTag = data.mode === 'llm' ? '模型发散完成' : '离线结构化发散完成';
      state.statusText = `✨ ${modeTag}：新增 ${(data.created_nodes || []).length} 个子节点`;
      window.ResearchShell?.toast?.(state.statusText, 'success');
    } catch (err) {
      state.statusText = '发散失败：' + (err?.message || err);
      window.ResearchShell?.toast?.(state.statusText, 'warn');
    } finally {
      state.busy = false;
      render();
    }
  }

  async function handleCritique(nodeId) {
    if (!state.activeMap || !nodeId || state.busy) return;
    const focus = String(document.getElementById('v2-bs-angle-input')?.value || '').trim();
    state.busy = true;
    state.statusText = '🛡️ Reviewer #2 正在红队拍砖并设计 Kill-Test…';
    render();
    try {
      const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/critique`, {
        method: 'POST',
        body: { node_id: nodeId, focus, use_llm: true },
      });
      state.activeMap = data.map;
      state.statusText = `🛡️ 红队拍砖完成：挂出 ${(data.created_nodes || []).length} 条质疑与 Kill-Test`;
      window.ResearchShell?.toast?.(state.statusText, 'success');
    } catch (err) {
      state.statusText = '拍砖失败：' + (err?.message || err);
      window.ResearchShell?.toast?.(state.statusText, 'warn');
    } finally {
      state.busy = false;
      render();
    }
  }

  async function handleOpenChatForNode(nodeId) {
    const node = (state.activeMap?.nodes || []).find(n => n.id === nodeId);
    if (!node) return;
    const prompt = `请围绕思维脑图「${state.activeMap.title}」中的节点「${node.title}」继续深入讨论并给出可执行推进方案。\n节点摘要：${node.summary || '（无）'}`;
    const proj = state.scopeProjectId
      ? (window.ProjectContext?.getActiveProjects?.() || []).find(p => p.id === state.scopeProjectId)
      : null;
    if (proj && window.ProjectChat?.prepare) {
      window.ProjectChat.prepare(proj);
    } else if (typeof window.createNewSession === 'function') {
      const sessionId = await window.createNewSession({free: true, title: '思维风暴 · ' + node.title});
      if (!sessionId) return;
    } else {
      window.setActivity?.('chat');
    }
    hideBrainstormPanel();
    const input = document.getElementById('input');
    if (input) {
      input.value = prompt;
      input.dispatchEvent?.(new Event('input', { bubbles: true }));
      input.focus?.();
    }
    window.ResearchShell?.toast?.('已将该脑图节点上下文带入对话输入框', 'success');
  }

  async function handlePrune(nodeId) {
    if (!state.activeMap || !nodeId) return;
    const node = (state.activeMap.nodes || []).find(n => n.id === nodeId);
    if (!node || node.kind === 'root') return;
    const nextStatus = node.status === 'pruned' ? 'active' : 'pruned';
    try {
      const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes/${encodeURIComponent(nodeId)}`, {
        method: 'PATCH',
        body: { status: nextStatus },
      });
      state.activeMap = data.map;
      state.statusText = nextStatus === 'pruned' ? '✂️ 已剪枝该分支' : '↶ 已恢复该分支';
      render();
    } catch (err) {
      window.ResearchShell?.toast?.('更新分支状态失败：' + (err?.message || err), 'warn');
    }
  }

  async function handlePromote(nodeId) {
    if (!state.activeMap || !nodeId || state.busy) return;
    state.busy = true;
    state.statusText = '🚀 正在将该分支立项为新科研项目…';
    render();
    try {
      const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes/${encodeURIComponent(nodeId)}/promote`, {
        method: 'POST',
        body: { stage: 'framing' },
      });
      state.activeMap = data.map;
      await window.ProjectContext?.refresh?.();
      const title = data.project?.title || '新科研课题';
      state.statusText = `🚀 已一键立项为新课题「${title}」`;
      window.ResearchShell?.toast?.(state.statusText, 'success');
    } catch (err) {
      state.statusText = '立项失败：' + (err?.message || err);
      window.ResearchShell?.toast?.(state.statusText, 'warn');
    } finally {
      state.busy = false;
      render();
    }
  }

  async function handleImportMinimax() {
    if (state.busy) return;
    state.busy = true;
    state.statusText = '⚡ 正在从 MiniMax 后台产出生成思维脑图…';
    render();
    try {
      const data = await api('/maps/import-minimax', {
        method: 'POST',
        body: { project_id: state.scopeProjectId, limit: 8 },
      });
      state.activeMap = data.map;
      state.selectedNodeId = data.map?.nodes?.[0]?.id || '';
      state.statusText = `⚡ 已导入 MiniMax 脑图：${data.map.title}`;
      await refreshMaps({ selectMapId: data.map.id });
    } catch (err) {
      state.statusText = '导入失败：' + (err?.message || err);
      window.ResearchShell?.toast?.(state.statusText, 'warn');
    } finally {
      state.busy = false;
      render();
    }
  }

  function bindContainerEvents(sec) {
    sec.addEventListener('change', async event => {
      const sel = event.target?.closest?.('#v2-bs-map-select');
      if (sel && sel.value) {
        await refreshMaps({ selectMapId: sel.value });
      }
    });

    sec.addEventListener('click', async event => {
      const viewBtn = event.target?.closest?.('[data-bs-view]');
      if (viewBtn) {
        setViewMode(viewBtn.dataset.bsView);
        return;
      }

      const nodeActBtn = event.target?.closest?.('[data-bs-node-act]');
      if (nodeActBtn) {
        event.stopPropagation();
        const act = nodeActBtn.dataset.bsNodeAct;
        const nid = nodeActBtn.dataset.nodeId || state.selectedNodeId;
        state.selectedNodeId = nid;
        if (act === 'expand') return handleExpand(nid);
        if (act === 'critique') return handleCritique(nid);
        if (act === 'chat') return handleOpenChatForNode(nid);
        if (act === 'prune') return handlePrune(nid);
        if (act === 'promote') return handlePromote(nid);
        if (act === 'toggle-add-child') { state.addChildOpen = !state.addChildOpen; render(); return; }
        if (act === 'delete' && state.activeMap) {
          try {
            const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes/${encodeURIComponent(nid)}`, { method: 'DELETE' });
            state.activeMap = data.map;
            state.selectedNodeId = state.activeMap.nodes?.[0]?.id || '';
            render();
          } catch (err) {
            window.ResearchShell?.toast?.('删除分支失败：' + (err?.message || err), 'warn');
          }
        }
        return;
      }

      const actBtn = event.target?.closest?.('[data-bs-act]');
      if (actBtn) {
        const act = actBtn.dataset.bsAct;
        if (act === 'toggle-create') { state.createOpen = !state.createOpen; render(); return; }
        if (act === 'import-minimax') return handleImportMinimax();
        if (act === 'switch-free') return open({ projectId: '', freeMode: true });
        if (act === 'toggle-pruned') { state.showPruned = !state.showPruned; render(); return; }
        if (act === 'zoom-in') { state.zoom = Math.min(1.6, +(state.zoom + 0.15).toFixed(2)); render(); return; }
        if (act === 'zoom-out') { state.zoom = Math.max(0.5, +(state.zoom - 0.15).toFixed(2)); render(); return; }
        if (act === 'zoom-reset') { state.zoom = 1.0; state.panX = 24; state.panY = 20; render(); return; }
        if (act === 'auto-layout' && state.activeMap) {
          const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/layout`, { method: 'POST' });
          state.activeMap = data.map;
          render();
          return;
        }
        if (act === 'submit-create') {
          const title = String(document.getElementById('v2-bs-new-title')?.value || '').trim();
          const topic = String(document.getElementById('v2-bs-new-topic')?.value || '').trim();
          if (!title) { window.ResearchShell?.toast?.('请先输入核心问题或灵感标题', 'warn'); return; }
          try {
            const data = await api('/maps', {
              method: 'POST',
              body: { title, topic, project_id: state.scopeProjectId },
            });
            state.createOpen = false;
            state.activeMap = data.map;
            state.selectedNodeId = data.map.nodes?.[0]?.id || '';
            await refreshMaps({ selectMapId: data.map.id });
          } catch (err) {
            window.ResearchShell?.toast?.('创建脑图失败：' + (err?.message || err), 'warn');
          }
          return;
        }
        if (act === 'submit-child' && state.activeMap && state.selectedNodeId) {
          const title = String(document.getElementById('v2-bs-child-title')?.value || '').trim();
          const summary = String(document.getElementById('v2-bs-child-summary')?.value || '').trim();
          const kind = String(document.getElementById('v2-bs-child-kind')?.value || 'idea');
          if (!title) { window.ResearchShell?.toast?.('子节点标题不能为空', 'warn'); return; }
          try {
            const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes`, {
              method: 'POST',
              body: { parent_id: state.selectedNodeId, title, summary, kind },
            });
            state.addChildOpen = false;
            state.activeMap = data.map;
            state.selectedNodeId = data.node.id;
            render();
          } catch (err) {
            window.ResearchShell?.toast?.('添加子节点失败：' + (err?.message || err), 'warn');
          }
          return;
        }
        if (act === 'save-node' && state.activeMap && state.selectedNodeId) {
          const title = String(document.getElementById('v2-bs-edit-title')?.value || '').trim();
          const summary = String(document.getElementById('v2-bs-edit-summary')?.value || '').trim();
          if (!title) { window.ResearchShell?.toast?.('节点标题不能为空', 'warn'); return; }
          try {
            const data = await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes/${encodeURIComponent(state.selectedNodeId)}`, {
              method: 'PATCH',
              body: { title, summary },
            });
            state.activeMap = data.map;
            state.statusText = '💾 节点修改已保存';
            render();
          } catch (err) {
            window.ResearchShell?.toast?.('保存节点失败：' + (err?.message || err), 'warn');
          }
          return;
        }
      }

      const nodeEl = event.target?.closest?.('[data-bs-node]');
      if (nodeEl) {
        state.selectedNodeId = nodeEl.dataset.bsNode;
        state.addChildOpen = false;
        render();
      }
    });

    // 原生拖拽节点与平移画布（无重型依赖）
    sec.addEventListener('pointerdown', event => {
      if (viewMode !== 'mindmap') return;
      const nodeEl = event.target?.closest?.('[data-bs-node]');
      if (nodeEl && state.activeMap) {
        const nid = nodeEl.dataset.bsNode;
        const node = (state.activeMap.nodes || []).find(n => n.id === nid);
        if (!node) return;
        dragCtx = {
          kind: 'node',
          nodeId: nid,
          startClientX: event.clientX,
          startClientY: event.clientY,
          origX: Number(node.x || 0),
          origY: Number(node.y || 0),
          moved: false,
        };
        return;
      }
      if (event.target?.closest?.('#v2-bs-stage')) {
        dragCtx = {
          kind: 'pan',
          startClientX: event.clientX,
          startClientY: event.clientY,
          origPanX: state.panX,
          origPanY: state.panY,
          moved: false,
        };
      }
    });

    window.addEventListener('pointermove', event => {
      if (!dragCtx) return;
      const dx = event.clientX - dragCtx.startClientX;
      const dy = event.clientY - dragCtx.startClientY;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) dragCtx.moved = true;
      if (!dragCtx.moved) return;
      if (dragCtx.kind === 'pan') {
        state.panX = Math.round(dragCtx.origPanX + dx);
        state.panY = Math.round(dragCtx.origPanY + dy);
        const vp = document.getElementById('v2-bs-viewport');
        if (vp) vp.style.transform = `translate(${state.panX}px, ${state.panY}px) scale(${state.zoom})`;
      } else if (dragCtx.kind === 'node' && state.activeMap) {
        const node = (state.activeMap.nodes || []).find(n => n.id === dragCtx.nodeId);
        if (node) {
          node.x = Math.round(dragCtx.origX + dx / state.zoom);
          node.y = Math.round(dragCtx.origY + dy / state.zoom);
          render();
        }
      }
    });

    window.addEventListener('pointerup', async () => {
      if (!dragCtx) return;
      const done = dragCtx;
      dragCtx = null;
      if (done.kind === 'node' && done.moved && state.activeMap) {
        const node = (state.activeMap.nodes || []).find(n => n.id === done.nodeId);
        if (node) {
          try {
            await api(`/maps/${encodeURIComponent(state.activeMap.id)}/nodes/${encodeURIComponent(node.id)}`, {
              method: 'PATCH',
              body: { x: node.x, y: node.y },
            });
          } catch (_) {}
        }
      }
    });
  }

  window.addEventListener('activity-changed', event => {
    if (event.detail?.name && event.detail.name !== 'brainstorm') {
      hideBrainstormPanel();
    }
  });

  window.BrainstormStudio = Object.freeze({
    open,
    close: hideBrainstormPanel,
    refreshMaps,
    setViewMode,
    getViewMode: () => viewMode,
    getState: () => ({ ...state }),
    expandNode: handleExpand,
    critiqueNode: handleCritique,
    promoteNode: handlePromote,
  });
})();
