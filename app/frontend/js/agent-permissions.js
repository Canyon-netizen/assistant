/* Nexus v2.0 Antigravity 风格 3 档权限控制、内联审批卡片与「设置 → 权限与安全」面板。 */
(function () {
  'use strict';

  const POLICY_API = '/api/permissions/policy';
  const APPROVE_API = '/api/permissions/approve';
  const STORAGE_KEY = 'ra_permission_mode_v1';

  const DEFAULT_MODES = [
    {
      id: 'plan',
      icon: '📖',
      label: '只读不改',
      description: '只能看资料、查论文、聊思路，绝不改文件也不跑命令。',
    },
    {
      id: 'ask',
      icon: '✋',
      label: '每次都问我',
      description: '任何改文件或跑终端命令前，都先弹窗等你点头。',
    },
    {
      id: 'smart',
      icon: '🛡️',
      label: '自动处理安全的',
      description: '只读和常规安全检查自动完成；改文件、高风险或项目外操作先问你（推荐）。',
    },
    {
      id: 'auto',
      icon: '⚡',
      label: '工作区内全自动',
      description: '当前项目文件夹内自动改代码和跑测试；危险命令（删库/强推 main）仍会拦住。',
    },
  ];

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  let currentMode = 'smart';
  let policy = {
    default_mode: 'smart',
    enforce_workspace_boundary: true,
    background_readonly: true,
    allow_commands: ['git status', 'git diff', 'pytest', 'ruff check', 'node --test'],
    deny_commands: ['git push', 'rm -rf', 'sudo', 'ssh '],
    always_allowed_tools: [],
  };
  let modes = DEFAULT_MODES.slice();
  let cliMappings = {};
  let hardRedlines = [];
  let recentAudit = [];
  let menuOpen = false;
  let userPickedMode = false;

  function validMode(mode) {
    const clean = String(mode || '').trim().toLowerCase();
    if (clean === 'readonly') return 'plan';
    return ['plan', 'ask', 'smart', 'auto'].includes(clean) ? clean : '';
  }

  function modeSpec(mode) {
    return modes.find(m => m.id === mode) || DEFAULT_MODES.find(m => m.id === mode) || DEFAULT_MODES[2];
  }

  function readCachedMode() {
    try { return validMode(window.localStorage?.getItem(STORAGE_KEY)); } catch (_) { return ''; }
  }

  function writeCachedMode(mode) {
    try { window.localStorage?.setItem(STORAGE_KEY, mode); } catch (_) {}
  }

  function getMode() {
    return currentMode;
  }

  function setMode(mode, { silent = false, remember = true } = {}) {
    const next = validMode(mode);
    if (!next) return currentMode;
    currentMode = next;
    userPickedMode = true;
    if (remember) writeCachedMode(next);
    renderComposerControl();
    if (!silent && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent('ra:permission-mode-changed', {
        detail: { mode: currentMode, spec: modeSpec(currentMode) },
      }));
    }
    return currentMode;
  }

  function activeWorkspaceLabel() {
    const proj = window.ProjectContext?.getActiveProject?.();
    const dir = String(proj?.workspace_dir || '').trim();
    if (!dir) return '';
    const parts = dir.replace(/[/\\]+$/, '').split(/[/\\]/).filter(Boolean);
    return parts[parts.length - 1] || dir;
  }

  function renderComposerControl() {
    const wrap = document.getElementById('v2-perm-wrap');
    if (!wrap) return;
    const spec = modeSpec(currentMode);
    const ws = activeWorkspaceLabel();
    const pill = wrap.querySelector('#v2-perm-pill');
    if (pill) {
      pill.dataset.mode = currentMode;
      pill.setAttribute('aria-expanded', String(menuOpen));
      pill.title = `Agent 权限档位：${spec.label}${ws ? ` · 工作区：${ws}` : ''}`;
      pill.setAttribute('aria-label', pill.title);
      pill.innerHTML = `<span aria-hidden="true">${spec.icon}</span><span>${esc(currentMode === 'smart' ? '权限' : spec.label)}</span><span aria-hidden="true">▾</span>`;
    }
    const menu = wrap.querySelector('#v2-perm-menu');
    if (menu) {
      menu.hidden = !menuOpen;
      menu.innerHTML = `
        ${modes.map(item => `
          <button type="button" class="v2-perm-option${item.id === currentMode ? ' is-active' : ''}" data-perm-select="${esc(item.id)}">
            <strong>${item.icon || ''} ${esc(item.label)}${item.id === currentMode ? ' ✓' : ''}</strong>
            <small>${esc(item.description)}</small>
          </button>
        `).join('')}
        <div class="v2-perm-menu-foot">
          <span>${ws ? `工作区已锁：${esc(ws)}` : '未绑定项目目录'}</span>
          <button type="button" data-perm-open-settings="true">权限与安全 ⚙</button>
        </div>
      `;
    }
  }

  function mountComposerControl() {
    const composer = document.getElementById('composer');
    const footerRight = composer?.querySelector?.('.composer-footer')?.querySelector?.('.right')
      || document.querySelector?.('#composer .composer-footer .right');
    const footerLeft = composer?.querySelector?.('.composer-footer')?.querySelector?.('.left')
      || document.querySelector?.('#composer .composer-footer .left');
    const targetHost = footerRight || footerLeft;
    if (!targetHost || typeof document.createElement !== 'function') return false;
    let wrap = document.getElementById('v2-perm-wrap');
    const attach = node => {
      if (typeof targetHost.insertBefore === 'function') {
        targetHost.insertBefore(node, targetHost.firstChild || null);
      } else {
        targetHost.appendChild(node);
      }
    };
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.id = 'v2-perm-wrap';
      wrap.className = 'v2-perm-wrap';
      wrap.innerHTML = `
        <button type="button" id="v2-perm-pill" class="v2-perm-pill" aria-haspopup="menu" aria-expanded="false"></button>
        <div id="v2-perm-menu" class="v2-perm-menu" role="menu" hidden></div>
      `;
      attach(wrap);

      wrap.addEventListener('click', event => {
        const pill = event.target?.closest?.('#v2-perm-pill');
        if (pill) {
          event.stopPropagation();
          menuOpen = !menuOpen;
          renderComposerControl();
          return;
        }
        const opt = event.target?.closest?.('[data-perm-select]');
        if (opt) {
          event.stopPropagation();
          setMode(opt.dataset.permSelect);
          menuOpen = false;
          renderComposerControl();
          window.ResearchShell?.toast?.(`已切换权限档位：${modeSpec(currentMode).icon} ${modeSpec(currentMode).label}`, 'info');
          return;
        }
        if (event.target?.closest?.('[data-perm-open-settings]')) {
          event.stopPropagation();
          menuOpen = false;
          renderComposerControl();
          openSettingsPanel();
        }
      });

      document.addEventListener('click', event => {
        if (!menuOpen) return;
        if (!wrap.contains?.(event.target)) {
          menuOpen = false;
          renderComposerControl();
        }
      });
    } else if (wrap.parentNode !== targetHost) {
      attach(wrap);
    }
    renderComposerControl();
    return true;
  }

  function decisionLabel(decision) {
    return {
      allow_once: '已允许一次',
      allow_session: '本会话已允许',
      allow_always: '已永久允许',
      deny: '已拒绝',
      timeout: '审批超时（已安全拒绝）',
    }[decision] || decision || '已处理';
  }

  function mountApprovalCard(host, payload) {
    if (!host || !payload || !payload.approval_id || typeof document.createElement !== 'function') return null;
    let card = host.querySelector?.(`[data-approval-id="${payload.approval_id}"]`);
    if (!card) {
      card = document.createElement('div');
      card.className = 'v2-approval-card';
      card.dataset.approvalId = payload.approval_id;
      const content = host.querySelector?.('.message-content');
      if (content && content.parentNode && typeof content.parentNode.insertBefore === 'function') {
        content.parentNode.insertBefore(card, content);
      } else {
        host.appendChild(card);
      }
    }
    card.dataset.status = payload.status || 'pending';
    const riskText = payload.risk_level === 'high' ? '高风险' : payload.risk_level === 'low' ? '低风险' : '中风险';
    const pending = (payload.status || 'pending') === 'pending';
    card.innerHTML = `
      <div class="v2-approval-head">
        <strong>🛡️ 需要你的权限审批：${esc(payload.label || payload.tool)}</strong>
        <span class="v2-approval-risk">${esc(riskText)}</span>
      </div>
      <div>${esc(payload.reason || '当前操作需要确认后继续执行')}</div>
      ${payload.workspace_dir ? `<div class="wo-inspector-meta">工作区：<code>${esc(payload.workspace_dir)}</code></div>` : ''}
      ${payload.arguments_preview ? `<pre class="v2-approval-preview">${esc(payload.arguments_preview)}</pre>` : ''}
      ${pending ? `
        <div class="v2-approval-actions">
          <button type="button" data-decision="allow_once">允许一次</button>
          <button type="button" data-decision="allow_session">本会话允许</button>
          <button type="button" data-decision="allow_always">永久允许</button>
          <button type="button" data-decision="deny">拒绝</button>
        </div>
      ` : `
        <div class="v2-approval-result">${payload.status === 'approved' ? '✅' : '🚫'} ${esc(decisionLabel(payload.decision))}</div>
      `}
    `;

    if (pending && !card._v2Bound) {
      card._v2Bound = true;
      card.addEventListener('click', async event => {
        const btn = event.target?.closest?.('[data-decision]');
        if (!btn) return;
        const decision = btn.dataset.decision;
        const buttons = card.querySelectorAll?.('button') || [];
        for (const b of buttons) b.disabled = true;
        try {
          const resp = await fetch(APPROVE_API, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ approval_id: payload.approval_id, decision }),
          });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok || data.status !== 'ok') {
            throw new Error(data.detail || `HTTP ${resp.status}`);
          }
          updateApprovalCard(data.approval || { ...payload, status: decision === 'deny' ? 'denied' : 'approved', decision });
        } catch (err) {
          for (const b of buttons) b.disabled = false;
          window.ResearchShell?.toast?.('提交审批结果失败：' + (err?.message || err), 'warn');
        }
      });
    }
    return card;
  }

  function updateApprovalCard(payload) {
    if (!payload?.approval_id) return;
    const existing = document.querySelector?.(`[data-approval-id="${payload.approval_id}"]`);
    if (existing && existing.parentNode) {
      mountApprovalCard(existing.closest?.('.message') || existing.parentNode, payload);
    }
  }

  async function loadPolicy() {
    try {
      const resp = await fetch(POLICY_API);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data?.status === 'ok') {
        if (data.policy) policy = { ...policy, ...data.policy };
        if (Array.isArray(data.modes) && data.modes.length) modes = data.modes;
        if (data.cli_mappings && typeof data.cli_mappings === 'object') cliMappings = data.cli_mappings;
        if (Array.isArray(data.hard_redlines)) hardRedlines = data.hard_redlines;
        if (Array.isArray(data.recent_audit)) recentAudit = data.recent_audit;
        if (!userPickedMode && !readCachedMode() && validMode(policy.default_mode)) {
          currentMode = validMode(policy.default_mode);
        }
        renderComposerControl();
        renderSettingsPanel();
      }
    } catch (_) {
      renderComposerControl();
    }
    return policy;
  }

  async function savePolicy(patch) {
    const resp = await fetch(POLICY_API, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.status !== 'ok') {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    policy = { ...policy, ...(data.policy || {}) };
    if (data.cli_mappings) cliMappings = data.cli_mappings;
    renderComposerControl();
    renderSettingsPanel();
    return policy;
  }

  async function resetPolicy() {
    const resp = await fetch(POLICY_API + '/reset', { method: 'POST' });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.status !== 'ok') throw new Error(data.detail || `HTTP ${resp.status}`);
    policy = { ...policy, ...(data.policy || {}) };
    if (data.cli_mappings) cliMappings = data.cli_mappings;
    currentMode = validMode(policy.default_mode) || 'smart';
    writeCachedMode(currentMode);
    renderComposerControl();
    renderSettingsPanel();
    return policy;
  }

  function renderSettingsPanel() {
    const panel = document.getElementById('tab-permissions');
    if (!panel) return;
    const allowText = (policy.allow_commands || []).join('\n');
    const denyText = (policy.deny_commands || []).join('\n');
    const providers = [
      ['minimax_code', 'MiniMax Code (mcode)'],
      ['codex_cli', 'Codex CLI (codex)'],
      ['claude_code', 'Claude Code (claude)'],
      ['antigravity_cli', 'Antigravity CLI (agy)'],
    ];
    panel.innerHTML = `
      <div class="v2-settings-head">
        <div>
          <h3>Agent 权限设置（4 档简化模式）</h3>
          <p>按你的放心程度选择 AI 在当前项目里的操作权限；无论哪一档，删库、强推主分支和读取私密凭证等危险底线都绝不放行。</p>
        </div>
        <div class="v2-settings-head-actions">
          <button type="button" class="shell-button" data-perm-action="save">保存设置</button>
          <button type="button" class="shell-button" data-perm-action="reset">恢复默认</button>
        </div>
      </div>

      <div class="v2-perm-settings-grid">
        <div>
          <div class="setting-section-title">新对话默认权限档位</div>
          <div class="v2-perm-mode-cards">
            ${modes.map(item => `
              <button type="button" class="v2-perm-mode-card${policy.default_mode === item.id ? ' is-active' : ''}" data-perm-default="${esc(item.id)}">
                <strong>${item.icon || ''} ${esc(item.label)}</strong>
                <small>${esc(item.description)}</small>
              </button>
            `).join('')}
          </div>
        </div>

        <div class="setting-row ra-toggle-row">
          <div>
            <strong>只允许在当前项目文件夹内操作</strong>
            <p>访问或修改当前项目 <code>workspace_dir</code> 以外的文件时，一律拦截或先问你</p>
          </div>
          <label class="ra-switch"><input type="checkbox" id="v2-perm-boundary" ${policy.enforce_workspace_boundary ? 'checked' : ''}><span class="ra-switch-track" aria-hidden="true"></span></label>
        </div>

        <div class="setting-row ra-toggle-row">
          <div>
            <strong>后台自动任务只看不改</strong>
            <p>后台自动运行的文献调研与发散任务只输出建议，不改动你的本地实验代码</p>
          </div>
          <label class="ra-switch"><input type="checkbox" id="v2-perm-bg-ro" ${policy.background_readonly ? 'checked' : ''}><span class="ra-switch-track" aria-hidden="true"></span></label>
        </div>

        <div class="setting-row">
          <label for="v2-perm-allow-list">不用问、可直接执行的安全命令（每行一条）</label>
          <textarea id="v2-perm-allow-list" class="v2-perm-textarea" spellcheck="false">${esc(allowText)}</textarea>
        </div>

        <div class="setting-row">
          <label for="v2-perm-deny-list">一律禁止执行的命令（每行一条）</label>
          <textarea id="v2-perm-deny-list" class="v2-perm-textarea" spellcheck="false">${esc(denyText)}</textarea>
        </div>

        <div>
          <div class="setting-section-title">绝不放行的安全底线</div>
          <div class="v2-module-controls">
            ${(hardRedlines.length ? hardRedlines : [
              { reason: '禁止 rm -rf / ~ * 等破坏性删除' },
              { reason: '禁止 sudo / su 提权' },
              { reason: '禁止 git push --force 或直推 main/master' },
              { reason: '禁止读取本机私钥/凭证与远程管道执行' },
            ]).map(r => `<span>🔒 ${esc(r.reason)}</span>`).join('')}
          </div>
        </div>

        <div>
          <div class="setting-section-title">各本地 CLI 实际生效方式</div>
          <table class="v2-cli-map-table">
            <thead>
              <tr><th>CLI 引擎</th><th>📖 只读不改</th><th>✋ 每次都问我</th><th>🛡️ 自动处理安全的</th><th>⚡ 工作区内全自动</th></tr>
            </thead>
            <tbody>
              ${providers.map(([id, label]) => `
                <tr>
                  <td>${esc(label)}</td>
                  <td><code>${esc(cliMappings?.plan?.[id]?.summary || '只读')}</code></td>
                  <td><code>${esc(cliMappings?.ask?.[id]?.summary || '每次确认')}</code></td>
                  <td><code>${esc(cliMappings?.smart?.[id]?.summary || '安全自动+写入确认')}</code></td>
                  <td><code>${esc(cliMappings?.auto?.[id]?.summary || '工作区内自动')}</code></td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>

        ${recentAudit.length ? `
          <div>
            <div class="setting-section-title">最近权限审批审计（${recentAudit.length}）</div>
            <div class="v2-module-grid">
              ${recentAudit.slice(0, 6).map(item => `
                <div class="v2-module-card">
                  <div class="v2-module-main">
                    <strong>${esc(item.tool || 'unknown')} · ${esc(decisionLabel(item.decision))}</strong>
                    <p class="v2-module-desc">${esc(item.reason || '')} · ${esc(item.ts || '')}</p>
                  </div>
                </div>
              `).join('')}
            </div>
          </div>
        ` : ''}
      </div>
    `;
  }

  function findTab(tabsBar, tabId) {
    return Array.from(tabsBar?.querySelectorAll?.('[data-tab]') || []).find(n => n.dataset?.tab === tabId) || null;
  }

  function activateSettingsTab(modal, tabId) {
    if (!modal) return;
    for (const tab of modal.querySelectorAll('.settings-tabs .tab') || []) {
      const on = tab.dataset?.tab === tabId;
      if (on) tab.classList?.add?.('active'); else tab.classList?.remove?.('active');
    }
    for (const panel of modal.querySelectorAll('.tab-panel') || []) {
      const on = panel.id === `tab-${tabId}`;
      if (on) panel.classList?.add?.('active'); else panel.classList?.remove?.('active');
    }
    window.syncSettingsFooter?.();
  }

  function mountSettingsTab() {
    const modal = document.getElementById('settings-modal');
    if (!modal || typeof modal.querySelector !== 'function') return false;
    const tabsBar = modal.querySelector('.settings-tabs');
    const content = modal.querySelector('.settings-content');
    if (!tabsBar || !content) return false;

    if (!findTab(tabsBar, 'permissions')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tab';
      btn.dataset.tab = 'permissions';
      btn.textContent = '权限与安全';
      const aboutTab = findTab(tabsBar, 'about');
      const closeBtn = tabsBar.querySelector('.settings-close-btn');
      if (typeof tabsBar.insertBefore === 'function') {
        tabsBar.insertBefore(btn, aboutTab || closeBtn || null);
      } else {
        tabsBar.appendChild(btn);
      }
      btn.addEventListener('click', () => {
        activateSettingsTab(modal, 'permissions');
        loadPolicy();
      });
    }

    let panel = document.getElementById('tab-permissions');
    if (!panel) {
      panel = document.createElement('div');
      panel.id = 'tab-permissions';
      panel.className = 'tab-panel';
      content.appendChild(panel);
      panel.addEventListener('click', async event => {
        const modeCard = event.target?.closest?.('[data-perm-default]');
        if (modeCard) {
          policy.default_mode = validMode(modeCard.dataset.permDefault) || 'smart';
          renderSettingsPanel();
          return;
        }
        const actionBtn = event.target?.closest?.('[data-perm-action]');
        if (!actionBtn) return;
        const action = actionBtn.dataset.permAction;
        if (action === 'save') {
          const allowLines = String(document.getElementById('v2-perm-allow-list')?.value || '')
            .split('\n').map(s => s.trim()).filter(Boolean);
          const denyLines = String(document.getElementById('v2-perm-deny-list')?.value || '')
            .split('\n').map(s => s.trim()).filter(Boolean);
          const boundary = Boolean(document.getElementById('v2-perm-boundary')?.checked);
          const bgRo = Boolean(document.getElementById('v2-perm-bg-ro')?.checked);
          try {
            await savePolicy({
              default_mode: policy.default_mode,
              enforce_workspace_boundary: boundary,
              background_readonly: bgRo,
              allow_commands: allowLines,
              deny_commands: denyLines,
            });
            setMode(policy.default_mode);
            window.ResearchShell?.toast?.('权限与安全策略已保存', 'success');
          } catch (err) {
            window.ResearchShell?.toast?.('保存权限策略失败：' + (err?.message || err), 'warn');
          }
        } else if (action === 'reset') {
          try {
            await resetPolicy();
            window.ResearchShell?.toast?.('已恢复默认权限策略（智能审批）', 'success');
          } catch (err) {
            window.ResearchShell?.toast?.('恢复默认策略失败：' + (err?.message || err), 'warn');
          }
        }
      });
    }
    renderSettingsPanel();
    return true;
  }

  function openSettingsPanel() {
    mountSettingsTab();
    if (typeof window.openSettings === 'function') {
      window.openSettings('permissions');
    }
    const modal = document.getElementById('settings-modal');
    if (modal) activateSettingsTab(modal, 'permissions');
    loadPolicy();
  }

  function init() {
    const cached = readCachedMode();
    if (cached) currentMode = cached;
    mountComposerControl();
    mountSettingsTab();
    window.addEventListener('ra:project-changed', () => renderComposerControl());
    document.addEventListener('ra:assembled', () => {
      mountComposerControl();
      mountSettingsTab();
    });
    loadPolicy();
  }

  window.AgentPermissions = Object.freeze({
    getMode,
    setMode,
    getPolicy: () => ({ ...policy }),
    loadPolicy,
    savePolicy,
    resetPolicy,
    mountComposerControl,
    mountSettingsTab,
    openSettingsPanel,
    mountApprovalCard,
    updateApprovalCard,
    renderSettingsPanel,
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
