/* 科研多方案工作台。 */
(function () {
  'use strict';

  const API = '/api/proposals';
  const STUDIO_ID = 'multi-option';
  const SINGLE = 'single_model_diverse';
  const PARALLEL = 'multi_model_parallel';
  const PRESETS = {general: '通用决策', experiment: '实验设计', writing: '论文写作',
    rebuttal: '审稿回复', architecture: '代码架构'};
  const PROVIDERS = {minimax_code: 'MiniMax Code', claude_code: 'Claude Code', codex_cli: 'Codex CLI', antigravity_cli: 'Antigravity CLI', pi_cli: 'Pi Agent', hermes_cli: 'Hermes Agent', ollama: 'Ollama'};
  const EFFORT = new Map([['low', '低'], ['medium', '中'], ['high', '高']]);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  let studio = null;

  function ensureStyles() {
    if (document.getElementById('mo-styles')) return;
    const style = document.createElement('style');
    style.id = 'mo-styles';
    style.textContent = `
      #multi-option-modal {
        width:min(1450px, 96vw); max-width:none; max-height:92vh; margin:auto; padding:0;
        color:var(--fg,#e5e5e5); background:var(--bg,#121212); border:1px solid var(--border,#444);
        border-radius:14px; font:14px/1.55 system-ui,sans-serif; overflow:hidden;
      }
      #multi-option-modal[open] {display:flex; flex-direction:column;}
      #multi-option-modal::backdrop {background:rgb(0 0 0 / .6);}
      #multi-option-modal * {box-sizing:border-box;}
      #multi-option-modal [hidden] {display:none !important;}
      #multi-option-modal :is(h2,h3,h4,p,ol,ul,fieldset) {margin:0;}
      #multi-option-modal :is(h2,h3,p,li,summary,button,span) {overflow-wrap:anywhere;}
      #multi-option-modal h2 {font-size:19px;}
      #multi-option-modal h3 {font-size:16px; line-height:1.35; color:var(--fg-strong);}
      #multi-option-modal h4 {font-size:13px; font-weight:640;}
      #multi-option-modal :is(button,input,select,textarea) {font:inherit; color:inherit;}
      #multi-option-modal :is(button,select,textarea,input:not([type=checkbox])) {
        border:1px solid var(--border,#444); border-radius:7px; background:var(--bg-input,#1c1c1c);
        padding:6px 10px; min-width:0;
      }
      #multi-option-modal button {cursor:pointer;}
      #multi-option-modal button:hover:not(:disabled) {border-color:var(--fg-dim); background:var(--bg-hover,#252525);}
      #multi-option-modal :disabled {opacity:.55; cursor:default;}
      #multi-option-modal :focus-visible {outline:2px solid var(--focus-ring,var(--accent)); outline-offset:2px;}
      #multi-option-modal .mo-primary:not(:disabled) {color:var(--bg,#121212); background:var(--fg-strong,#fff); font-weight:620;}
      #multi-option-modal .mo-row {display:flex; flex-wrap:wrap; align-items:center; gap:8px 12px;}
      #multi-option-modal .mo-header {
        display:flex; justify-content:space-between; padding:12px 18px; gap:12px;
        border-bottom:1px solid var(--border,#444); background:var(--bg-elevated,#171717);
      }
      #multi-option-modal .mo-body {padding:16px 18px; overflow:auto; min-height:0;}
      #multi-option-modal.ra-studio-embedded .mo-body {flex:1;}
      #multi-option-modal .mo-stack {display:grid; gap:12px; align-content:start;}
      #multi-option-modal .mo-label {display:grid; gap:4px;}
      #multi-option-modal .mo-muted {color:var(--fg-dim,#aaa); font-size:12px;}
      #multi-option-modal #mo-prompt {width:100%; min-height:72px; resize:vertical;}
      #multi-option-modal #mo-providers {border:1px solid var(--border,#444); border-radius:7px; padding:6px 10px;}
      #multi-option-modal .mo-grid {
        display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px;
      }
      #multi-option-modal .mo-grid[data-count='3'] {grid-template-columns:repeat(3,minmax(0,1fr));}
      #multi-option-modal .mo-grid[data-count='4'] {grid-template-columns:repeat(4,minmax(0,1fr));}
      #multi-option-modal :is(.mo-card,.mo-synthesis) {
        display:flex; min-width:0; flex-direction:column; gap:10px; padding:13px;
        background:var(--bg-elevated,#171717); border:1px solid var(--border,#444); border-radius:10px;
      }
      #multi-option-modal .mo-card.is-adopted, #multi-option-modal .mo-synthesis.is-adopted {border-color:var(--diff-add-fg,#55aa73);}
      #multi-option-modal .mo-badge {
        display:inline-block; border:1px solid var(--border,#444); background:var(--bg-input,#1c1c1c);
        padding:1px 7px; border-radius:12px; font-size:12px;
      }
      #multi-option-modal :is(.mo-card,.mo-synthesis) :is(ol,ul) {padding-inline-start:20px;}
      #multi-option-modal .mo-pros li::marker, #multi-option-modal .mo-adopted {color:var(--diff-add-fg,#55aa73);}
      #multi-option-modal .mo-cons li::marker, #multi-option-modal .mo-warning {color:var(--warning,#d99036);}
      #multi-option-modal .mo-meta {margin-top:auto; padding-top:8px; border-top:1px solid var(--border,#444);}
      #multi-option-modal .mo-action {display:flex; gap:6px; flex-wrap:wrap; align-items:center;}
      #multi-option-modal .mo-draft {white-space:pre-wrap; margin-top:4px;}
      #multi-option-modal #mo-instruction {flex:1 1 230px;}
      #multi-option-modal #mo-status {min-height:1.55em;}
      #multi-option-modal #mo-status[data-kind='success'] {color:var(--diff-add-fg,#55aa73);}
      #multi-option-modal #mo-status[data-kind='error'] {color:var(--diff-del-fg,#e68585);}
      #multi-option-modal .mo-history-item {text-align:start;}
      #multi-option-modal .mo-history-item span {display:block;}
      @media (max-width:1000px) {#multi-option-modal .mo-grid[data-count] {grid-template-columns:repeat(2,minmax(0,1fr));}}
      @media (max-width:570px) {#multi-option-modal .mo-grid[data-count] {grid-template-columns:minmax(0,1fr);}}
      @container studio-canvas (max-width:1000px) {#multi-option-modal .mo-grid[data-count] {grid-template-columns:repeat(2,minmax(0,1fr));}}
      @container studio-canvas (max-width:570px) {#multi-option-modal .mo-grid[data-count] {grid-template-columns:minmax(0,1fr);}}
    `;
    document.head.appendChild(style);
  }

  const providerFields = Object.entries(PROVIDERS).map(([provider, label]) =>
    `<label><input type="checkbox" data-mo-provider="${provider}" value="${provider}"> ${label}</label>`).join('');
  const markup = `
    <header class="mo-header">
      <h2 id="mo-title">多方案生成与对比</h2>
      <button id="mo-close" type="button">返回对话</button>
    </header>
    <div class="mo-body mo-stack">
      <nav class="mo-row" aria-label="工作台视图">
        <button id="mo-tab-proposals" type="button" aria-pressed="true">方案对比</button>
        <button id="mo-tab-history" type="button" aria-pressed="false">历史记录</button>
      </nav>
      <p id="mo-status" role="status" aria-live="polite" class="mo-muted"></p>
      <section id="mo-proposals" class="mo-stack" aria-label="方案对比">
        <form id="mo-form" class="mo-stack">
          <label class="mo-label">科研问题 <textarea id="mo-prompt" rows="3" maxlength="12000" required></textarea></label>
          <div class="mo-row">
            <label>预设场景 <select id="mo-preset">${Object.entries(PRESETS)
              .map(([key, label]) => `<option value="${key}">${label}</option>`).join('')}</select></label>
            <label>方案数量 <select id="mo-count"><option value="2">2</option><option value="3" selected>3</option>
              <option value="4">4</option></select></label>
            <label>模式 <select id="mo-mode"><option value="${SINGLE}">单模型多视角</option>
              <option value="${PARALLEL}">多模型并行对比</option></select></label>
            <button id="mo-generate" class="mo-primary" type="submit">✨ 生成多方案</button>
          </div>
          <fieldset id="mo-providers" hidden>
            <legend>模型提供方（选择 2–4 个，每个生成一张卡片）</legend><div class="mo-row">${providerFields}</div>
          </fieldset>
        </form>
        <p id="mo-totals" class="mo-muted"></p>
        <div id="mo-options" class="mo-grid"></div>
        <div id="mo-fusion" class="mo-row" hidden>
          <input id="mo-instruction" aria-label="融合偏好" placeholder="可选：希望优先保留的思路或限制">
          <button id="mo-synthesize" type="button">🧬 融合所选方案</button>
        </div>
        <div id="mo-synthesis"></div>
      </section>
      <section id="mo-history" class="mo-stack" aria-label="历史记录" hidden></section>
    </div>`;

  async function request(path, signal, body) {
    const options = {cache: 'no-store', signal};
    if (body !== undefined) Object.assign(options, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)});
    const response = await fetch(API + path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw new Error(typeof data?.detail === 'string' ? data.detail : `请求失败（HTTP ${response.status}）`);
    }
    return data;
  }

  function listSection(label, items, className, tag = 'ul') {
    if (!items?.length) return '';
    return `<div class="${className}"><h4>${label}</h4><${tag}>${items.map(item => `<li>${escapeHtml(item)}</li>`).join('')}</${tag}></div>`;
  }

  function renderCard(option, adopted, checked) {
    const id = escapeHtml(option.option_id);
    const fail = Boolean(option.error);
    const estimated = option.usage_source === 'estimated' ? '约 ' : '';
    return `<article class="mo-card${adopted ? ' is-adopted' : ''}" data-option-id="${id}">
      <div class="mo-row"><span class="mo-badge">${escapeHtml(option.index)} · ${escapeHtml(option.angle)}</span>
        ${adopted ? '<strong class="mo-adopted">已采纳</strong>' : ''}</div>
      <h3>${escapeHtml(option.title)}</h3>
      ${fail ? `<p class="mo-warning">${escapeHtml(option.error)}</p>` : `
        <p>${escapeHtml(option.summary)}</p>
        ${listSection('执行步骤', option.steps, 'mo-steps', 'ol')}
        ${listSection('优势', option.pros, 'mo-pros')}
        ${listSection('风险与局限', option.cons, 'mo-cons')}
        ${option.best_for ? `<p><strong>适用场景</strong> ${escapeHtml(option.best_for)}</p>` : ''}
        ${option.fallback_parsed ? '<p class="mo-warning">已整理模型原文，采纳前请核对。</p>' : ''}
        ${option.draft_content ? `<details><summary>方案正文</summary><p class="mo-draft">${escapeHtml(option.draft_content)}</p></details>` : ''}`}
      <div class="mo-row mo-meta mo-muted"><span>${escapeHtml(option.model_name || option.provider || '模型未报告')}</span>
        <span>${escapeHtml(option.latency_ms)} ms</span>
        <span class="mo-badge mo-token">${fail ? 'Token 未分配' : `${estimated}${escapeHtml(option.tokens_used)} Token`}</span>
        ${fail ? '' : `<span>难度 ${escapeHtml(EFFORT.get(option.effort_level) || '中')}</span>`}</div>
      ${fail ? '' : `<div class="mo-action">
        <label><input type="checkbox" data-mo-check="${id}"${checked ? ' checked' : ''}> 勾选融合</label>
        <button type="button" data-mo-action="adopt" data-id="${id}">✅ 采纳并填入对话</button>
        <button type="button" data-mo-action="copy" data-id="${id}">📋 复制方案</button>
      </div>`}
    </article>`;
  }

  function optionMarkdown(option) {
    const sections = [`## ${option.title}`, `**视角**：${option.angle}`, option.summary];
    if (option.steps.length) sections.push('### 执行步骤\n' + option.steps.map((step, index) => `${index + 1}. ${step}`).join('\n'));
    if (option.pros.length) sections.push('### 优势\n' + option.pros.map(item => '- ' + item).join('\n'));
    if (option.cons.length) sections.push('### 风险与局限\n' + option.cons.map(item => '- ' + item).join('\n'));
    if (option.best_for) sections.push('**适用场景**：' + option.best_for);
    if (option.draft_content !== option.summary) sections.push(option.draft_content);
    return sections.filter(Boolean).join('\n\n');
  }

  function open(initialPrompt, options = {}) {
    if (initialPrompt && typeof initialPrompt === 'object') {
      options = initialPrompt;
      initialPrompt = undefined;
    }
    initialPrompt ??= options.initialPrompt ?? options.prompt;
    if (window.StudioHost?.resume?.(STUDIO_ID, {...options, initialPrompt})) return;
    if (studio) {
      studio.focus();
      return;
    }
    ensureStyles();
    const trigger = document.activeElement;
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const dialog = document.createElement(embedded ? 'section' : 'dialog');
    dialog.id = 'multi-option-modal';
    if (!embedded) dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'mo-title');
    dialog.innerHTML = markup;
    if (!embedded) document.body.appendChild(dialog);
    const el = id => dialog.querySelector('#mo-' + id);
    if (embedded) el('close').textContent = '关闭';
    const providers = Array.from(dialog.querySelectorAll('[data-mo-provider]'));
    const projectId = options.projectId || '';
    const sessionId = options.sessionId || window.Chat?.currentSession?.() || '';
    const controller = new AbortController();
    let historyRequest;
    let proposal = null;
    let history = [];
    let busy = false;
    let synthesisAdopted = false;
    let lastSingleCount = el('count').value;
    const checked = new Set();
    const owner = {focus: () => el('prompt').focus(), close, generate, selectOption, synthesizeSelected, loadHistory};
    studio = owner;

    function close(opts = {}) {
      if (studio !== owner) return;
      studio = null;
      controller.abort();
      historyRequest?.abort();
      if (embedded) window.StudioHost.unmount(dialog, {restoreView: !opts?.switching});
      else {
        dialog.close();
        dialog.remove();
        if (!opts?.switching && trigger?.isConnected) trigger.focus();
      }
    }

    function status(message, kind = '') {
      el('status').textContent = message;
      el('status').dataset.kind = kind;
    }

    function updateControls() {
      const parallel = el('mode').value === PARALLEL;
      const modelCount = providers.filter(input => input.checked).length;
      el('providers').hidden = !parallel;
      el('count').value = parallel ? (modelCount >= 2 ? String(modelCount) : '') : lastSingleCount;
      el('count').disabled = busy || parallel;
      el('prompt').disabled = el('preset').disabled = el('mode').disabled = el('providers').disabled = busy;
      el('generate').disabled = busy || (parallel && modelCount < 2);
      el('synthesize').disabled = el('instruction').disabled = busy || checked.size < 2;
      el('synthesize').textContent = `🧬 融合所选方案 (${checked.size})`;
      for (const input of dialog.querySelectorAll('[data-mo-check], [data-mo-action]')) input.disabled = busy;
      el('tab-history').disabled = el('tab-proposals').disabled = busy;
    }

    function showPanel(historyActive) {
      el('history').hidden = !historyActive;
      el('proposals').hidden = historyActive;
      el('tab-proposals').setAttribute('aria-pressed', String(!historyActive));
      el('tab-history').setAttribute('aria-pressed', String(historyActive));
    }

    function renderSynthesis() {
      const result = proposal?.synthesized_result;
      el('synthesis').innerHTML = result ? `<article class="mo-synthesis${synthesisAdopted ? ' is-adopted' : ''}">
        <div class="mo-row"><span class="mo-badge">融合终稿</span>
          ${synthesisAdopted ? '<strong class="mo-adopted">已填入对话</strong>' : ''}</div>
        <h3>${escapeHtml(result.title)}</h3><p>${escapeHtml(result.summary)}</p>
        <p class="mo-draft">${escapeHtml(result.merged_content)}</p>
        ${result.rationale ? `<div><h4>融合取舍</h4><p class="mo-draft">${escapeHtml(result.rationale)}</p></div>` : ''}
        <div class="mo-row mo-meta mo-muted"><span>${escapeHtml(result.model_name)}</span>
          <span>${escapeHtml(result.latency_ms)} ms</span><span class="mo-badge">${escapeHtml(result.tokens_used)} Token</span></div>
        <div class="mo-action"><button type="button" data-mo-action="adopt-synthesis">✅ 采纳终稿并填入对话</button></div>
      </article>` : '';
    }

    function renderProposal() {
      const cards = proposal?.options || [];
      el('options').dataset.count = String(cards.length);
      el('options').innerHTML = cards.map(option =>
        renderCard(option, proposal.selected_option_id === option.option_id, checked.has(option.option_id))).join('');
      el('fusion').hidden = cards.filter(option => !option.error).length < 2;
      el('totals').textContent = proposal ? `${cards.length} 个方案 · 共 ${proposal.total_tokens} Token · ${proposal.total_latency_ms} ms` +
        (proposal.mode === SINGLE ? ' · 单次调用的 Token 已平摊' : '') : '';
      renderSynthesis();
      updateControls();
    }

    function showProposal(row) {
      proposal = row;
      checked.clear();
      synthesisAdopted = false;
      el('instruction').value = '';
      el('prompt').value = row.prompt;
      el('preset').value = row.preset;
      el('mode').value = row.mode;
      if (row.mode === SINGLE) lastSingleCount = String(row.options.length);
      else {
        for (const input of providers) input.checked = row.options.some(option => option.provider === input.value);
      }
      showPanel(false);
      renderProposal();
    }

    async function run(message, action, signal) {
      if (busy) return;
      busy = true;
      status(message);
      updateControls();
      try {
        return await action();
      } catch (error) {
        if (studio === owner && !signal?.aborted) status(error.message, 'error');
      } finally {
        if (studio === owner && !signal?.aborted) {
          busy = false;
          updateControls();
        }
      }
    }

    function generate() {
      if (busy) return;
      const prompt = el('prompt').value.trim();
      if (!prompt) {
        status('请输入科研问题。', 'error');
        return;
      }
      const mode = el('mode').value;
      const models = providers.filter(input => input.checked).map(input => ({provider: input.value, model: ''}));
      if (mode === PARALLEL && models.length < 2) {
        status('请选择至少两个模型提供方。', 'error');
        return;
      }
      const body = {prompt, preset: el('preset').value, mode, num_options: Number(el('count').value),
        context: options.context || '', project_id: projectId, session_id: sessionId};
      if (mode === PARALLEL) body.models = models;
      return run('正在生成方案…', async () => {
        const row = await request('/generate', controller.signal, body);
        if (studio !== owner) return;
        showProposal(row);
        const failures = row.options.filter(option => option.error).length;
        status(failures ? `已生成 ${row.options.length - failures} 个方案，${failures} 个视角无可用结果。` : '方案已生成。');
        return row;
      });
    }

    function fillConversation(text, receipt) {
      const input = document.getElementById('input');
      if (input) {
        input.value = text;
        input.dispatchEvent(new Event('input', {bubbles: true}));
      }
      const message = input ? '已采纳并填入对话。' : '已采纳，当前页面没有对话输入框。';
      status(message, 'success');
      window.showToast?.(message, {type: 'success'});
      if (!embedded || window.StudioHost.isMounted(dialog)) el('close').focus();
      if (typeof options.onAdopt === 'function') return options.onAdopt(text, receipt);
    }

    function selectOption(optionId, note = '') {
      if (!proposal?.options.some(option => option.option_id === optionId && !option.error)) return;
      return run('正在记录采纳…', async () => {
        const data = await request('/' + encodeURIComponent(proposal.proposal_id) + '/select', controller.signal,
          {option_id: optionId, note});
        if (studio !== owner) return;
        proposal = data.proposal;
        renderProposal();
        await fillConversation(data.adopted_prompt, data);
        return data;
      });
    }

    function synthesizeSelected() {
      if (!proposal || checked.size < 2) return;
      const body = {option_ids: proposal.options.filter(option => checked.has(option.option_id)).map(option => option.option_id),
        instruction: el('instruction').value.trim()};
      return run('正在融合方案…', async () => {
        const data = await request('/' + encodeURIComponent(proposal.proposal_id) + '/synthesize', controller.signal, body);
        if (studio !== owner) return;
        proposal.synthesized_result = data.synthesis;
        synthesisAdopted = false;
        renderSynthesis();
        status('融合终稿已生成。');
        return data.synthesis;
      });
    }

    function loadHistory() {
      if (busy) return;
      showPanel(true);
      const query = projectId ? '?project_id=' + encodeURIComponent(projectId) : '';
      const pending = historyRequest = new AbortController();
      return run('正在加载历史记录…', async () => {
        const rows = await request('/history' + query, pending.signal);
        if (studio !== owner || pending.signal.aborted) return;
        history = rows;
        el('history').innerHTML = rows.map((row, index) => `<button type="button" class="mo-history-item"
          data-mo-action="history" data-id="${index}"><span>${escapeHtml(row.prompt)}</span>
          <span class="mo-muted">${escapeHtml(row.created_at)} · ${escapeHtml(row.options.length)} 个方案${row.selected_option_id ? ' · 已采纳' : ''}</span>
          </button>`).join('');
        status(rows.length ? '' : '暂无历史记录。');
        return rows;
      }, pending.signal).finally(() => { if (historyRequest === pending) historyRequest = null; });
    }

    el('prompt').value = initialPrompt ?? document.getElementById('input')?.value ?? '';
    el('close').addEventListener('click', close);
    if (!embedded) dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    el('form').addEventListener('submit', event => { event.preventDefault(); return generate(); });
    el('mode').addEventListener('change', updateControls);
    el('count').addEventListener('change', () => { lastSingleCount = el('count').value; });
    el('tab-proposals').addEventListener('click', () => { showPanel(false); status(''); });
    el('tab-history').addEventListener('click', loadHistory);
    el('synthesize').addEventListener('click', synthesizeSelected);
    dialog.addEventListener('change', event => {
      if (busy) return;
      const id = event.target.dataset.moCheck;
      if (id) {
        if (event.target.checked) checked.add(id);
        else checked.delete(id);
      }
      if (id || event.target.dataset.moProvider) updateControls();
    });
    dialog.addEventListener('click', event => {
      const control = event.target.closest('[data-mo-action]');
      if (!control || busy) return;
      const {moAction, id} = control.dataset;
      if (moAction === 'adopt') return selectOption(id);
      if (moAction === 'history' && history[id]) {
        showProposal(history[id]);
        status('');
        el('prompt').focus();
      }
      if (moAction === 'copy') {
        const option = proposal.options.find(item => item.option_id === id);
        if (option) return run('正在复制…', async () => {
          await navigator.clipboard.writeText(optionMarkdown(option));
          if (studio === owner) status('已复制方案。', 'success');
        });
      }
      if (moAction === 'adopt-synthesis' && proposal?.synthesized_result) {
        const synthesis = proposal.synthesized_result;
        return run('', async () => {
          synthesisAdopted = true;
          renderSynthesis();
          await fillConversation(`## ${synthesis.title}\n\n${synthesis.merged_content}`, {synthesis, proposal});
        });
      }
    });
    updateControls();
    if (embedded) window.StudioHost.mount(dialog, {
      id: STUDIO_ID, title: '多方案对比', onClose: close,
      onSuspend() {
        if (!historyRequest) return;
        historyRequest.abort();
        historyRequest = null;
        busy = false;
        status('已暂停读取历史记录。');
        updateControls();
      },
      onResume(options) {
        const prompt = options?.initialPrompt ?? options?.prompt;
        if (typeof prompt === 'string') el('prompt').value = prompt;
      },
    });
    else dialog.showModal();
    el('prompt').focus();
  }

  window.MultiOptionStudio = {
    open, close: () => studio?.close(), generate: () => studio?.generate(),
    selectOption: (...args) => studio?.selectOption(...args), synthesizeSelected: () => studio?.synthesizeSelected(),
    loadHistory: () => studio?.loadHistory(),
  };
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '多方案对比',
    navId: '',
    popoverId: 'multi-option',
    popoverLabel: '🔀 多方案生成与对比选择',
    popoverGroup: 'agents',
    commandId: 'multi-option',
    commandTitle: '打开多方案生成与对比选择工作台',
    order: 50,
    open,
  });
}());
