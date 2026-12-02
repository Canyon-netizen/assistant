/* 当前配置模型的设计入口；历史与个人评分持久保存，不代表批准或实验验收。 */
(function () {
  'use strict';
  const Designer = {
    active: false, busy: false, proposals: [], lastPrompt: '',
    // 课题背景（可选）：{projectId, projectTitle, literature?}。
    // 只在本次面板会话内有效；不写入 localStorage。
    context: null,
    toggle() { this.setMode(!this.active, this.context); return this.active; },
    setMode(on, context) {
      this.active = !!on;
      this.context = this.active ? (context || null) : null;
      this._applyMode();
    },
    _applyMode() {
      const input = document.getElementById('input');
      const btn = document.getElementById('btn-mode-designer');
      const banner = document.getElementById('designer-banner');
      const composer = document.querySelector('.composer-wrap');
      if (input) {
        input.placeholder = this.active ? '描述科研问题、约束和所需方案…' : '问点什么, Shift+Enter 换行...';
        if (this.active) input.dataset.mode = 'design'; else delete input.dataset.mode;
      }
      for (const [el, cls] of [[btn, 'mode-active'], [composer, 'designer-mode']]) {
        if (el) el.classList[this.active ? 'add' : 'remove'](cls);
      }
      if (banner) banner.classList[this.active ? 'remove' : 'add']('hidden');
      if (banner) {
        const hint = banner.querySelector('.db-hint');
        if (hint) {
          hint.textContent = this.active && this.context && this.context.projectTitle
            ? ('课题背景：' + this.context.projectTitle
               + (this.context.literature ? ' · 含文献材料快照（标题/摘要/备注）' : ' · 仅课题目标'))
            : '单模型候选 · 本机历史 · 个人评分';
        }
      }
      if (this.active) this._showMessages();
      const send = document.getElementById('btn-send');
      if (send && this.active && !this._sendHooked) {
        this._savedSend = send.onclick; this._sendHooked = true;
        send.onclick = this.handleSendClick(this._savedSend || (() => window.sendMessage()));
      } else if (send && !this.active && this._sendHooked) {
        send.onclick = this._savedSend; this._sendHooked = false;
      }
    },
    handleSendClick(originalSend) {
      return async () => {
        const input = document.getElementById('input');
        const text = (input && input.value || '').trim();
        if (!text) return;
        if (this.active && input.dataset.mode === 'design') {
          if (this.busy) { this._toast('方案仍在生成，请等待结果或查看历史。', 'warn'); return; }
          input.value = ''; input.style.height = 'auto';
          return this.run(text);
        }
        return originalSend();
      };
    },
    async run(prompt) {
      if (this.busy) { this._toast('方案仍在生成，请等待结果或查看历史。', 'warn'); return; }
      this.busy = true; this.lastPrompt = prompt; this.proposals = [];
      const empty = document.getElementById('empty-state'); if (empty) empty.style.display = 'none';
      this._appendUserBubble(prompt);
      const loading = this._appendLoading(); this._scrollToBottom();
      try {
        const body = { prompt, n: 3 };
        const ctx = this.context;
        if (ctx && typeof ctx.projectId === 'string' && ctx.projectId) {
          body.project_id = ctx.projectId;
          if (ctx.literature) {
            try { body.literature = window.ProjectPapers.proof(ctx.literature, ctx.projectId); }
            catch (_) { /* 材料快照损坏：不发送它，也不拿别的东西顶替。 */ }
          }
        }
        const r = await fetchWithTimeout('/api/design/vote', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }, 180000);
        if (r.timedOut) {
          this._appendError('等待 3 分钟后仍未确认结果。这次请求没有被取消，后端可能仍在生成；请打开设计历史核对状态。');
          return;
        }
        if (!r.ok || !r.data) { this._appendError(`未确认生成结果：${r.error || '服务未返回有效响应'}。请查看设计历史。`); return; }
        if (r.data.status !== 'ok') {
          this._appendError(r.data.error || '本次未生成候选方案；请查看设计历史。'); return;
        }
        this.proposals = r.data.proposals || [];
        this._renderProposals(r.data);
      } catch (error) {
        this._appendError(`未确认生成结果：${error.message}。请查看设计历史。`);
      } finally {
        loading.remove(); this.busy = false;
      }
    },
    _renderProposals(data) {
      this._showMessages();
      const messages = document.getElementById('messages'); if (!messages) return;
      const wrap = document.createElement('div'); wrap.className = 'designer-results';
      const summary = document.createElement('div'); summary.className = 'designer-summary';
      const saved = data.persistence && data.persistence.saved === true;
      const calls = data.generation && data.generation.model_calls_attempted;
      const model = data.generation && data.generation.model;
      summary.innerHTML = `<span class="ds-title">⚡ ${(data.proposals || []).length} 个候选方案 · 模型生成</span>
        <span class="ds-stats">${saved ? '历史已保存' : '未确认保存'}${typeof calls === 'number' ? ` · ${calls} 次模型调用尝试` : ''}</span>
        ${typeof model === 'string' && model ? `<span>生成时模型：${this._escape(model)}</span>` : ''}
        <span class="ds-request">${this._escape(data.prompt || '')}</span>
        ${data.background && data.background.project ? `<span class="ds-background">课题背景：${this._escape(data.background.project.title || '')} · 版本 ${this._escape(String(data.background.project.revision))}${data.background.literature ? ` · 文献材料快照 ${this._escape(String(data.background.literature.sha256 || '').slice(0, 12))}` : ''}${(data.background.papers || []).length ? ` · 本地论文 ${(data.background.papers || []).length} 篇` : ''}</span>` : ''}
        ${data.stale ? `<span class="ds-warn">⚠ 背景已变化：${this._escape(data.stale_reason || '')}。请重新生成后再转计划。</span>` : ''}
        <span class="ds-scope">${this._escape(data.note || '模型产出尚未经文献核查或实验验证。')}</span>
        ${(data.warnings || []).length ? `<span class="ds-warn">⚠ ${this._escape(data.warnings.join('；'))}</span>` : ''}`;
      wrap.appendChild(summary);
      for (const p of data.proposals || []) wrap.appendChild(this._renderCard(p, data));
      messages.appendChild(wrap); this._scrollToBottom();
    },
    _renderCard(p, data) {
      const card = document.createElement('div'); card.className = 'design-card'; card.dataset.proposalId = p.id;
      const saved = data.persistence && data.persistence.saved === true && !!data.run_id;
      const recorded = data.ratings && data.ratings[p.id];
      let confirmedRating = recorded ? recorded.rating : 0;
      // 只有「已保存 + 有课题背景 + 背景未变化」的候选才能转计划草稿；
      // 否则会把一份依据已过期的方案挂到课题上。
      const planProject = data.background && data.background.project && data.background.project.id;
      const canPlan = saved && planProject && !data.stale;
      card.innerHTML = `<div class="dc-head"><span class="dc-id">${this._escape(p.id)}</span><span class="spacer"></span>
        <label>个人评分 <select class="dc-rating" aria-label="${this._escape(p.title)}的个人评分" ${saved ? '' : 'disabled'}>
        <option value="0">未评分</option>${[1,2,3,4,5].map(n=>`<option value="${n}">${n}★</option>`).join('')}</select></label>
        <span class="dc-rating-status">${confirmedRating ? '已保存' : saved ? '尚未评分' : '须先保存记录'}</span></div>
        <div class="dc-title">${this._escape(p.title)}</div><div class="dc-content">${this._escape(p.content)}</div>
        ${canPlan ? `<div class="dc-actions"><button type="button" class="mp-btn dc-plan">存为计划草稿</button><span class="dc-plan-status"></span></div>` : ''}`;
      const select = card.querySelector('.dc-rating'), status = card.querySelector('.dc-rating-status');
      select.value = String(confirmedRating);
      select.addEventListener('change', async () => {
        const rating = Number(select.value);
        if (!saved || select.disabled || !Number.isInteger(rating) || rating < 1 || rating > 5) { select.value = String(confirmedRating); return; }
        select.disabled = true; status.textContent = '保存中…';
        try {
          const r = await fetchWithTimeout('/api/design/feedback', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ run_id: data.run_id, proposal_id: p.id, rating, comment: recorded && recorded.comment || '' }),
          }, 20000);
          if (!r.ok || r.timedOut || !r.data || r.data.status !== 'ok' || !r.data.persistence || r.data.persistence.saved !== true
              || r.data.run_id !== data.run_id || r.data.proposal_id !== p.id || r.data.rating !== rating) {
            status.textContent = '未确认保存'; select.value = String(confirmedRating);
            this._toast('评分未确认保存；请重新打开该历史记录核对。', 'warn'); return;
          }
          confirmedRating = rating; status.textContent = '已保存';
          this._toast('个人评分已保存；未批准或执行方案。');
        } catch (_) {
          status.textContent = '未确认保存'; select.value = String(confirmedRating);
        } finally { select.disabled = false; }
      });
      const planBtn = card.querySelector('.dc-plan');
      if (planBtn) planBtn.addEventListener('click', async () => {
        const planStatus = card.querySelector('.dc-plan-status');
        planBtn.disabled = true; if (planStatus) planStatus.textContent = '保存中…';
        try {
          const r = await fetchWithTimeout(`/api/design/runs/${encodeURIComponent(data.run_id)}/to-plan`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_id: planProject, proposal_id: p.id }),
          }, 20000);
          if (!r.ok || r.timedOut || !r.data || r.data.status !== 'ok' || !r.data.plan || !r.data.plan.id) {
            if (planStatus) planStatus.textContent = '未确认保存';
            this._toast((r.data && r.data.error) || '计划草稿未确认保存；请重试。', 'warn'); return;
          }
          if (planStatus) planStatus.textContent = '已保存为计划草稿 · 未执行';
          this._toast('已存为待核对计划草稿；未执行、未创建任务。');
          if (window.ProjectWorkbench && typeof window.ProjectWorkbench.open === 'function') {
            try { await window.ProjectWorkbench.open(planProject); } catch (_) {}
          }
        } catch (error) {
          if (planStatus) planStatus.textContent = '未确认保存';
          this._toast('计划草稿未确认保存：' + error.message, 'warn');
        } finally { planBtn.disabled = false; }
      });
      return card;
    },
    async loadHistory(before=null, append=false) {
      this._showMessages();
      const messages = document.getElementById('messages'); if (!messages) return;
      const serial = this._historySerial = (this._historySerial || 0) + 1;
      let panel = this._historyPanel;
      if (!append || !panel || !panel.parentNode) {
        if (panel) panel.remove(); panel = document.createElement('div'); panel.className = 'designer-results';
        messages.appendChild(panel); this._historyPanel = panel;
      }
      const loading = document.createElement('div'); loading.textContent = '读取设计历史…'; panel.appendChild(loading);
      try {
        const r = await fetchWithTimeout('/api/design/history' + (before ? `?before=${encodeURIComponent(before)}` : ''), {}, 20000);
        if (serial !== this._historySerial) return;
        loading.remove();
        if (!r.ok || !r.data || r.data.status !== 'ok') { panel.textContent = '设计历史未确认读取，请稍后重试。'; return; }
        if (!append) { const title = document.createElement('div'); title.textContent = '设计历史 · 查看不会重新生成'; panel.appendChild(title); }
        if (!r.data.runs.length && !append) { const empty = document.createElement('div'); empty.textContent = '暂无已保存的设计记录'; panel.appendChild(empty); }
        const states = {completed:'已生成', failed:'生成失败', degraded:'模型不可用', running:'生成中', interrupted:'已中断'};
        for (const item of r.data.runs) {
          const btn = document.createElement('button'); btn.className = 'mp-btn designer-history-item';
          btn.textContent = `${states[item.state] || '状态未知'} · ${new Date(item.created_at * 1000).toLocaleString()} · ${item.prompt}`;
          btn.addEventListener('click', () => this.openRun(item.run_id)); panel.appendChild(btn);
        }
        if (r.data.next_cursor) {
          const more = document.createElement('button'); more.className = 'mp-btn'; more.textContent = '更早记录';
          more.addEventListener('click', () => { more.remove(); this.loadHistory(r.data.next_cursor, true); }); panel.appendChild(more);
        }
        this._scrollToBottom();
      } catch (_) { if (serial === this._historySerial) panel.textContent = '设计历史未确认读取，请稍后重试。'; }
    },
    async openRun(runId) {
      const r = await fetchWithTimeout(`/api/design/runs/${encodeURIComponent(runId)}`, {}, 20000);
      if (!r.ok || !r.data) { this._appendError('设计记录未确认读取，请稍后重试。'); return; }
      if (r.data.status === 'ok') this._renderProposals(r.data);
      else this._appendError(r.data.error || (r.data.state === 'running' ? '该请求仍在生成中；稍后重新打开历史核对。' : '设计记录未生成可用候选。'));
    },
    _appendUserBubble(text) {
      const node = document.createElement('div'); node.className = 'message user';
      node.innerHTML = `<div class="message-content">${this._escape(text)}</div>`;
      document.getElementById('messages').appendChild(node);
    },
    _appendLoading() {
      const node = document.createElement('div'); node.className = 'message assistant thinking designer-loading';
      node.textContent = '⚡ 正在生成设计方案…'; document.getElementById('messages').appendChild(node); return node;
    },
    _appendError(text) {
      const node = document.createElement('div'); node.className = 'message assistant';
      node.innerHTML = `<div class="message-content"><span style="color:var(--error)">⚠ ${this._escape(text)}</span></div>`;
      document.getElementById('messages').appendChild(node);
    },
    _scrollToBottom() { const m = document.getElementById('messages'); if (m) m.scrollTop = m.scrollHeight; },
    _showMessages() {
      if (typeof window.setActivity === 'function') window.setActivity('chat');
      const empty = document.getElementById('empty-state'); if (empty) empty.style.display = 'none';
    },
    _toast(msg, kind='info') { if (window.Chat && window.Chat.toast) window.Chat.toast(msg, kind); else if (window.toast) window.toast(msg); },
    _escape(s) { return String(s == null ? '' : s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); },
  };
  window.Designer = Designer;
  window.toggleDesignerMode = () => Designer.toggle();
  document.addEventListener('DOMContentLoaded', () => {
    // Enter/快捷键走全局函数；发送按钮由 Chat 启动后绑定的 onclick 另行接线。
    if (typeof window.sendMessage === 'function') {
      const original = window.sendMessage;
      window.sendMessage = Designer.handleSendClick(original);
    }
    const btn = document.getElementById('btn-mode-designer'); if (btn) btn.title = '设计模式：当前配置模型生成方案，个人评分保存到本机 (⌘⇧D)';
    const banner = document.getElementById('designer-banner');
    if (banner) {
      const hint = banner.querySelector('.db-hint'); if (hint) hint.textContent = '单模型候选 · 本机历史 · 个人评分';
      const history = document.createElement('button'); history.className = 'mp-btn db-history'; history.textContent = '设计历史';
      history.addEventListener('click', () => Designer.loadHistory()); banner.appendChild(history);
    }
    try { if (new URLSearchParams(location.search).get('design') === '1') Designer.setMode(true); } catch (_) {}
  });
})();
