/* 本地 CLI Agent 派发、运行终端与工作区差异审阅。 */
(function () {
  'use strict';

  const CLI = '/api/cli-agents';
  const STUDIO_ID = 'code';
  const JOBS = CLI + '/jobs';
  const POLL_MS = 2500;
  const STREAM_START_MS = 10000;
  const STREAM_SETTLE_MS = 2500;
  const PROVIDERS = new Map([
    ['minimax_code', 'MiniMax Code'], ['claude_code', 'Claude Code'], ['codex_cli', 'Codex CLI'],
    ['antigravity_cli', 'Antigravity CLI'], ['pi_cli', 'Pi Agent'], ['hermes_cli', 'Hermes Agent'],
  ]);
  const STATUS = new Map([
    ['queued', '排队中'], ['pending', '排队中'], ['running', '运行中'], ['cancelling', '取消中'],
    ['done', '已完成'], ['failed', '失败'], ['cancelled', '已取消'],
  ]);
  const ACTIVE = new Set(['queued', 'pending', 'running', 'cancelling']);
  const TERMINAL = new Set(['done', 'failed', 'cancelled']);
  const rank = status => TERMINAL.has(status) ? 3 : status === 'cancelling' ? 2 : status === 'running' ? 1 : 0;
  const clean = value => typeof value === 'string' ? value.trim() : '';
  const jobUrl = id => JOBS + '/' + encodeURIComponent(id);
  const text = (tag, content, className) => {
    const node = document.createElement(tag);
    node.textContent = content;
    if (className) node.className = className;
    return node;
  };
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[char]));

  function renderUnifiedDiffHtml(diff) {
    if (typeof diff !== 'string' || !diff) return '';
    return diff.split(/\r?\n/).map(line => {
      let type = 'context';
      if (line.startsWith('@@')) type = 'hunk';
      else if (line.startsWith('+') && !line.startsWith('+++')) type = 'add';
      else if (line.startsWith('-') && !line.startsWith('---')) type = 'del';
      return '<span class="cw-diff-' + type + '">' + escapeHtml(line) + '</span>';
    }).join('\n');
  }

  function eventData(event) {
    try { return JSON.parse(typeof event === 'string' ? event : event?.data); }
    catch { return null; }
  }

  function parseSseChunk(event) {
    const chunk = eventData(event);
    if (Number.isSafeInteger(chunk?.seq) && chunk.seq >= 0 &&
        typeof chunk.stream === 'string' && typeof chunk.text === 'string') return chunk;
    return null;
  }

  function ensureStyles() {
    if (document.getElementById('ra-cw-styles')) return;
    const style = document.createElement('style');
    style.id = 'ra-cw-styles';
    style.textContent = `
      #ra-code-workbench {
        box-sizing:border-box; width:min(1360px, 96vw); height:min(860px, 92vh);
        max-width:none; max-height:none; margin:auto; padding:0; overflow:hidden;
        border:1px solid var(--border); border-radius:14px; background:var(--bg);
        color:var(--fg); font:13px/1.5 system-ui,sans-serif;
      }
      #ra-code-workbench[open] {display:flex; flex-direction:column;}
      #ra-code-workbench::backdrop {background:rgb(0 0 0 / .52);}
      #ra-code-workbench * {box-sizing:border-box;}
      #ra-code-workbench [hidden] {display:none;}
      #ra-code-workbench :is(h2,h3,h4,p,pre,ul) {margin:0;}
      #ra-code-workbench :is(h2,h3,h4,strong) {color:var(--fg-strong);}
      #ra-code-workbench h2 {font-size:18px; line-height:1.25; overflow-wrap:anywhere;}
      #ra-code-workbench h3 {font-size:13px;}
      #ra-code-workbench h4 {font-size:12px; font-weight:600; overflow-wrap:anywhere;}
      #ra-code-workbench :is(button,input,select,textarea) {
        font:inherit; color:var(--fg); accent-color:var(--accent);
      }
      #ra-code-workbench :is(button,select,textarea,input:not([type="checkbox"])) {
        background:var(--bg-input); border:1px solid var(--border); border-radius:6px; min-width:0;
      }
      #ra-code-workbench button {cursor:pointer; min-height:30px; padding:4px 8px;}
      #ra-code-workbench button:hover:not(:disabled) {background:var(--bg-hover,var(--bg-input));}
      #ra-code-workbench :is(button,input,select,textarea):disabled {cursor:default; color:var(--fg-dim);}
      #ra-code-workbench :focus-visible {outline:2px solid var(--focus-ring); outline-offset:2px;}
      #ra-code-workbench :is(select,textarea,input:not([type="checkbox"])) {width:100%; padding:5px 7px;}
      #ra-code-workbench textarea {resize:vertical; min-height:56px;}
      #ra-code-workbench .cw-primary {background:var(--fg-strong); color:var(--bg); font-weight:600;}
      #ra-code-workbench .cw-primary:hover:not(:disabled) {background:var(--fg);}
      #ra-code-workbench .cw-primary:disabled {background:var(--bg-input); color:var(--fg-dim);}
      #ra-code-workbench .cw-header {
        flex:none; display:flex; align-items:center; justify-content:space-between; gap:10px;
        padding:12px 16px; border-bottom:1px solid var(--border); background:var(--bg-elevated);
      }
      #ra-code-workbench .cw-grid {
        flex:1; min-height:0; display:grid; grid-template-columns:minmax(244px, 1fr) minmax(0, 1.7fr) minmax(0, 1.75fr);
      }
      #ra-code-workbench .cw-sidebar {
        min-width:0; overflow:auto; background:var(--bg-elevated); border-inline-end:1px solid var(--border);
      }
      #ra-code-workbench .cw-sidebar > * {padding:12px; border-bottom:1px solid var(--border);}
      #ra-code-workbench :is(.cw-console,.cw-review) {
        min-height:0; min-width:0; display:flex; flex-direction:column;
      }
      #ra-code-workbench .cw-console {border-inline-end:1px solid var(--border);}
      #ra-code-workbench .cw-pane-head, #ra-code-workbench .cw-handoff {
        flex:none; padding:9px 12px; background:var(--bg-elevated);
      }
      #ra-code-workbench .cw-pane-head {border-bottom:1px solid var(--border);}
      #ra-code-workbench .cw-handoff {border-top:1px solid var(--border);}
      #ra-code-workbench .cw-stack {display:grid; align-content:start; gap:7px;}
      #ra-code-workbench .cw-row {display:flex; align-items:center; flex-wrap:wrap; gap:6px;}
      #ra-code-workbench .cw-between {justify-content:space-between;}
      #ra-code-workbench .cw-fields {display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px;}
      #ra-code-workbench .cw-field {display:grid; gap:3px; min-width:0;}
      #ra-code-workbench .cw-kicker {color:var(--fg-dim); font-size:12px; overflow-wrap:anywhere;}
      #ra-code-workbench .cw-kicker:empty {display:none;}
      #ra-code-workbench .cw-badge {
        flex:none; color:var(--fg); background:var(--bg-input); border:1px solid var(--border);
        border-radius:12px; padding:1px 6px; font-size:11px; white-space:nowrap;
      }
      #ra-code-workbench .cw-badge[data-status="running"] {border-color:var(--focus-ring);}
      #ra-code-workbench :is(.cw-job-list,.cw-files) {padding:0; list-style:none;}
      #ra-code-workbench .cw-files ul {
        padding-inline-start:12px; list-style:none; border-inline-start:1px solid var(--border); margin-inline-start:4px;
      }
      #ra-code-workbench .cw-files .cw-folder {display:block; padding:3px 0; overflow-wrap:anywhere;}
      #ra-code-workbench :is(.cw-job-list,.cw-files) button {text-align:start; width:100%; background:transparent;}
      #ra-code-workbench :is(.cw-job-list,.cw-files) button[aria-pressed="true"] {
        background:var(--bg-input); border-color:var(--focus-ring);
      }
      #ra-code-workbench .cw-job-list li + li {margin-top:5px;}
      #ra-code-workbench .cw-job-task {display:block; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
      #ra-code-workbench .cw-filename {min-width:0; flex:1; overflow-wrap:anywhere;}
      #ra-code-workbench .cw-count {display:inline-block; padding-inline:3px; border-radius:3px;}
      #ra-code-workbench :is(.cw-diff-add,.cw-count-add) {
        background:var(--diff-add-bg); color:var(--diff-add-fg);
        color:color-mix(in srgb,var(--diff-add-fg) 84%,var(--fg-strong));
      }
      #ra-code-workbench :is(.cw-diff-del,.cw-count-del) {
        background:var(--diff-del-bg); color:var(--diff-del-fg);
        color:color-mix(in srgb,var(--diff-del-fg) 84%,var(--fg-strong));
      }
      #ra-code-workbench #cw-terminal {
        flex:1; min-height:0; overflow:auto; padding:12px; white-space:pre-wrap; overflow-wrap:anywhere;
        font:12px/1.58 ui-monospace,Menlo,Consolas,monospace; color:var(--fg);
      }
      #ra-code-workbench .cw-stderr {color:var(--fg-strong);}
      #ra-code-workbench #cw-diff {flex:1; min-height:0; overflow:auto;}
      #ra-code-workbench #cw-diff > p {padding:12px;}
      #ra-code-workbench .cw-file-review + .cw-file-review {border-top:1px solid var(--border);}
      #ra-code-workbench .cw-file-head {padding:7px 12px; background:var(--bg-input);}
      #ra-code-workbench .cw-patch {
        padding:8px 0; overflow:auto; font:12px/1.58 ui-monospace,Menlo,Consolas,monospace;
      }
      #ra-code-workbench .cw-patch span {display:inline-block; min-width:100%; padding-inline:10px;}
      #ra-code-workbench .cw-diff-hunk {background:var(--bg-input); color:var(--fg-strong);}
      @media (max-width:960px) {
        #ra-code-workbench .cw-grid {display:block; overflow:auto;}
        #ra-code-workbench :is(.cw-sidebar,.cw-console,.cw-review) {border-inline-end:0; border-bottom:1px solid var(--border);}
        #ra-code-workbench #cw-terminal {min-height:200px; max-height:44vh;}
        #ra-code-workbench #cw-diff {min-height:120px; max-height:55vh;}
      }
      @container studio-canvas (max-width:960px) {
        #ra-code-workbench .cw-grid {display:block; overflow:auto;}
        #ra-code-workbench :is(.cw-sidebar,.cw-console,.cw-review) {border-inline-end:0; border-bottom:1px solid var(--border);}
        #ra-code-workbench #cw-terminal {min-height:200px; max-height:44vh;}
        #ra-code-workbench #cw-diff {min-height:120px; max-height:55vh;}
      }
    `;
    document.head.appendChild(style);
  }

  const markup = `
    <header class="cw-header">
      <div><h2 id="cw-title">🖥️ 代码与实验工作台</h2><p id="cw-project" class="cw-kicker"></p></div>
      <div class="cw-row">
        <button id="cw-open-gpu" type="button" data-action="open-gpu">⚡ 打开服务器 GPU</button>
        <button id="cw-close" type="button" autofocus>关闭</button>
      </div>
    </header>
    <div class="cw-grid">
      <div class="cw-sidebar">
        <form id="cw-launch" class="cw-stack">
          <h3>派发任务</h3>
          <div class="cw-fields">
            <label class="cw-field">Agent <select id="cw-agent"></select></label>
            <label class="cw-field">模型 <input id="cw-model" list="cw-models" spellcheck="false"></label>
            <datalist id="cw-models"></datalist>
          </div>
          <label class="cw-field">工作目录 <input id="cw-workdir" placeholder="默认工作目录" spellcheck="false"></label>
          <label class="cw-field">角色
            <select id="cw-role"><option value="orchestrator">协同 Agent</option><option value="sut">SUT（被测模型）</option></select>
          </label>
          <div class="cw-row">
            <label><input id="cw-write" type="checkbox"> 允许写入</label>
            <label><input id="cw-auto-relay" type="checkbox"> 自动接力</label>
          </div>
          <label class="cw-field">任务指令 <textarea id="cw-task" rows="2" required></textarea></label>
          <button id="cw-dispatch" type="submit" class="cw-primary" disabled>派发任务</button>
          <p id="cw-launch-note" class="cw-kicker" role="status"></p>
        </form>
        <section class="cw-stack" aria-labelledby="cw-queue-title">
          <div class="cw-row cw-between"><h3 id="cw-queue-title">任务队列</h3><button id="cw-refresh" type="button">刷新</button></div>
          <p id="cw-queue-note" class="cw-kicker" role="status">正在读取任务…</p>
          <ul id="cw-jobs" class="cw-job-list"></ul>
        </section>
        <section class="cw-stack" aria-labelledby="cw-files-title">
          <h3 id="cw-files-title">变更文件</h3>
          <p id="cw-files-note" class="cw-kicker">请选择任务。</p>
          <ul id="cw-files" class="cw-files"></ul>
        </section>
      </div>
      <section class="cw-console" aria-labelledby="cw-terminal-title">
        <div class="cw-pane-head cw-stack">
          <div class="cw-row cw-between">
            <h3 id="cw-terminal-title">运行终端</h3>
            <div class="cw-row">
              <span id="cw-status" class="cw-badge" role="status" hidden></span>
              <span id="cw-sut" class="cw-badge" hidden>🔒 SUT 锁定</span>
              <span id="cw-usage" class="cw-badge" hidden></span>
            </div>
          </div>
          <div class="cw-row">
            <label><input id="cw-autoscroll" type="checkbox" checked> 自动滚动</label>
            <button id="cw-copy" type="button" disabled>复制输出</button>
            <button id="cw-cancel" type="button" hidden>⏹ 取消任务</button>
          </div>
          <p id="cw-terminal-note" class="cw-kicker" role="status">请选择任务。</p>
          <p id="cw-action-note" class="cw-kicker" role="status"></p>
        </div>
        <pre id="cw-terminal" tabindex="0" aria-label="任务输出"></pre>
        <form class="cw-handoff cw-stack" id="cw-handoff" hidden>
          <div class="cw-fields">
            <label class="cw-field">交接 Agent <select id="cw-target"></select></label>
            <label class="cw-field">补充指令 <input id="cw-instruction" placeholder="可选"></label>
          </div>
          <button id="cw-handoff-submit" type="submit" disabled>🔁 一键交接（Handoff）</button>
        </form>
      </section>
      <section class="cw-review" aria-labelledby="cw-review-title">
        <div class="cw-pane-head cw-stack">
          <div class="cw-row cw-between">
            <h3 id="cw-review-title">差异审阅</h3>
            <div class="cw-row">
              <button id="cw-all-files" type="button" hidden>全部文件</button>
              <button id="cw-refresh-diff" type="button" disabled>刷新差异</button>
            </div>
          </div>
          <p id="cw-receipt" class="cw-kicker" role="status"></p>
          <p id="cw-revert-note" class="cw-kicker" role="status"></p>
        </div>
        <div id="cw-diff" tabindex="0" aria-label="文件差异"><p class="cw-kicker">请选择任务。</p></div>
      </section>
    </div>`;

  async function request(scope, url, body, timeout = 12000) {
    const signal = scope.controller.signal;
    if (signal.aborted) throw new Error('请求已取消');
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    const abort = () => { clearTimeout(timer); controller.abort(); };
    signal.addEventListener('abort', abort, {once: true});
    try {
      const init = {signal: controller.signal};
      if (body !== undefined) {
        init.method = 'POST';
        init.headers = {'Content-Type': 'application/json'};
        init.body = JSON.stringify(body);
      }
      const response = await fetch(url, init);
      const data = await response.json().catch(() => null);
      if (controller.signal.aborted) throw new Error('请求已取消');
      if (response.ok && data && (data.status === undefined || data.status === 'ok')) return data;
      const message = clean(data?.detail) || clean(data?.message) || clean(data?.error);
      throw Object.assign(new Error(message || (response.ok ? '服务未返回有效回执' : 'HTTP ' + response.status)),
        {status: response.status});
    } catch (error) {
      if (controller.signal.aborted && !signal.aborted) throw new Error('请求超时，请刷新确认任务状态。');
      throw error;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', abort);
    }
  }

  function option(value, label, disabled = false) {
    const node = text('option', label);
    node.value = value;
    node.disabled = disabled;
    return node;
  }

  function statusLabel(job) {
    return STATUS.get(job.status) || '状态未知';
  }

  function pathsFromReceipt(job) {
    const files = job.git_receipt?.changed_files;
    return Array.isArray(files) ? files.map(file => typeof file === 'string' ? file : file?.path).filter(clean) : [];
  }

  function fileRows(data) {
    return Array.isArray(data?.files) ? data.files.filter(file => clean(file?.path)) : [];
  }

  function counts(file) {
    const node = text('span', '', 'cw-row');
    if (Number.isFinite(file.additions)) node.appendChild(text('span', '+' + file.additions, 'cw-count cw-count-add'));
    if (Number.isFinite(file.deletions)) node.appendChild(text('span', '-' + file.deletions, 'cw-count cw-count-del'));
    return node;
  }

  let session;
  const isOpen = () => !!session && (session.embedded ? window.StudioHost.isMounted(session.dialog) : Boolean(session.dialog.open));
  function close() { session?.close(); }

  // 全局课题切换：工作台已打开时自动跟随，并复用 applyContext 切换 ra_project_workdir_<pid>。
  window.addEventListener?.('ra:project-changed', event => {
    const nextId = typeof event?.detail?.projectId === 'string' ? event.detail.projectId.trim() : '';
    if (!nextId || !isOpen()) return;
    if (session?.getProjectId?.() === nextId) return;
    const changed = session?.applyContext?.({projectId: nextId, projectTitle: event?.detail?.project?.title || ''});
    if (changed) session?.refresh?.();
  });

  function open(context = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, context)) return session?.initial;
    if (isOpen()) {
      const changed = session?.applyContext?.(context);
      if (changed) session.refresh?.();
      return session?.initial;
    }
    if (!document.body) return;
    close();
    ensureStyles();
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const dialog = document.createElement(embedded ? 'section' : 'dialog');
    dialog.id = 'ra-code-workbench';
    if (!embedded) {
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
    }
    dialog.setAttribute('aria-labelledby', 'cw-title');
    dialog.innerHTML = markup;
    const find = name => dialog.querySelector('#cw-' + name);
    const note = (name, message) => { find(name).textContent = message; };
    const on = (name, type, handler) => find(name).addEventListener(type, handler);
    const trigger = context.trigger || document.activeElement;
    let projectId = clean(context.projectId);
    let projectTitle = context.projectTitle;
    if (context.projectId === undefined) {
      const activeId = window.ProjectContext?.getActiveId?.() || '';
      if (activeId) projectId = clean(activeId);
      if (projectTitle === undefined) projectTitle = window.ProjectContext?.getActiveProject?.()?.title || '';
    }
    let listUrl = JOBS + '?project_id=' + encodeURIComponent(projectId) + '&limit=20';
    const terminal = find('terminal'), launcher = find('agent'), target = find('target');
    const model = find('model'), workdir = find('workdir');
    const jobs = new Map();
    const reverting = new Set();
    const revertRequests = {controller: new AbortController()};
    let scope, selectionToken = 0, agents, activeCount = 0, composing = false, queueSignature = '';
    let suspended = false;

    const view = {dialog, embedded, close(opts = {}) {
      if (session !== view) return;
      session = null;
      retire();
      revertRequests.controller.abort();
      if (embedded) window.StudioHost.unmount(dialog, {restoreView: !opts?.switching});
      else {
        if (dialog.open) dialog.close();
        dialog.remove();
        if (!opts?.switching && trigger?.isConnected) trigger.focus();
      }
    }};
    const selected = sel => session === view && sel?.token === selectionToken;
    const current = sel => selected(sel) && isOpen();
    const reading = (sel, read) => current(sel) && !read.controller.signal.aborted;
    const actionPending = sel => !!sel.action || reverting.has(sel.job?.job_id);
    const revertDisabled = sel => actionPending(sel) || sel.diffLoading || sel.filterLoading;

    function stopMonitoring(sel) {
      const stream = sel.stream;
      sel.stream = null;
      stream?.close();
      clearTimeout(sel.streamTimer);
      clearTimeout(sel.settleTimer);
      clearTimeout(sel.pollTimer);
      sel.settleTimer = undefined;
    }

    function retire() {
      ++selectionToken;
      if (!scope) return;
      stopMonitoring(scope);
      clearTimeout(scope.queueTimer);
      scope.controller.abort();
      scope.read.controller.abort();
    }

    function newScope(job = null) {
      retire();
      scope = {token: selectionToken, controller: new AbortController(), job, seq: 0,
        read: {controller: new AbortController()},
        output: new Map(), jobRevision: 0, reviewRevision: 0, filterRevision: 0, queueRevision: 0};
      return scope;
    }

    function agentLabel(provider) {
      return agents?.get(provider)?.label || PROVIDERS.get(provider) || provider || 'Agent';
    }

    function showModelChoices() {
      const agent = agents?.get(launcher.value);
      const models = find('models');
      models.textContent = '';
      const available = Array.isArray(agent?.models) ? agent.models : agent?.model_names;
      const choices = new Set([agent?.default_model, ...(Array.isArray(available) ? available : [])]);
      for (const name of choices) if (clean(name)) models.appendChild(option(name, name));
      model.placeholder = agent?.default_model || 'Agent 默认模型';
    }

    function paintLauncher(sel) {
      find('dispatch').disabled = !!sel.sending || agents?.get(launcher.value)?.installed !== true;
    }

    async function loadAgents(sel) {
      if (agents || sel.loadingAgents) return;
      const read = sel.read;
      sel.loadingAgents = true;
      note('launch-note', '正在检测本机 Agent…');
      try {
        let data;
        try { data = await request(read, CLI, undefined, 20000); }
        catch (error) {
          if (!reading(sel, read) || ![404, 405].includes(error.status)) throw error;
          data = await request(read, CLI + '/status', undefined, 20000);
        }
        if (!reading(sel, read)) return;
        if (!Array.isArray(data.agents)) throw new Error('安装状态无法判读');
        agents = new Map(data.agents.filter(agent => PROVIDERS.has(agent?.provider)).map(agent => [agent.provider, agent]));
        launcher.textContent = '';
        const installed = [...PROVIDERS.keys()].find(key => agents.get(key)?.installed === true);
        for (const [key] of PROVIDERS) {
          const available = agents.get(key)?.installed === true;
          if (key === 'antigravity_cli' && !agents.has(key)) continue;
          if (['pi_cli', 'hermes_cli'].includes(key) && !available) continue;
          launcher.appendChild(option(key, agentLabel(key) + (available ? '' : '（未安装）'), !available));
        }
        launcher.value = installed || '';
        showModelChoices();
        note('launch-note', installed ? '' : '未检测到已安装的本机 CLI Agent。');
        paintLauncher(sel);
        if (sel.job) paintJob(sel);
        paintQueue(sel);
      } catch (error) {
        if (reading(sel, read)) note('launch-note', '安装状态读取失败 · ' + error.message);
      } finally {
        if (sel.read === read) sel.loadingAgents = false;
      }
    }

    function paintQueue(sel) {
      const ordered = [...jobs.values()];
      const signature = JSON.stringify([sel.job?.job_id, ordered.map(job =>
        [job.job_id, job.status, job.task, job.role, agentLabel(job.agent)])]);
      if (signature !== queueSignature) {
        queueSignature = signature;
        const host = find('jobs');
        const focused = document.activeElement?.dataset.cwJob;
        host.textContent = '';
        for (const job of ordered) {
          const row = text('li', '');
          const button = text('button', '', 'cw-stack');
          button.type = 'button';
          button.dataset.cwJob = job.job_id;
          button.setAttribute('aria-pressed', String(job.job_id === sel.job?.job_id));
          const header = text('span', '', 'cw-row cw-between');
          header.appendChild(text('strong', agentLabel(job.agent)));
          const badge = text('span', statusLabel(job), 'cw-badge');
          badge.dataset.status = job.status;
          header.appendChild(badge);
          button.appendChild(header);
          button.appendChild(text('span', clean(job.task) || job.job_id, 'cw-job-task'));
          row.appendChild(button);
          host.appendChild(row);
          if (focused === job.job_id) button.focus();
        }
      }
    }

    function scheduleQueue(sel) {
      clearTimeout(sel.queueTimer);
      if (current(sel) && (activeCount || [...jobs.values()].some(job => ACTIVE.has(job.status)))) {
        sel.queueTimer = setTimeout(() => refreshQueue(sel), POLL_MS);
      }
    }

    async function refreshQueue(sel) {
      if (!current(sel)) return;
      const read = sel.read;
      clearTimeout(sel.queueTimer);
      const revision = ++sel.queueRevision;
      try {
        const data = await request(read, listUrl);
        if (!reading(sel, read) || revision !== sel.queueRevision) return;
        if (!Array.isArray(data.jobs)) throw new Error('任务列表无法判读');
        activeCount = Number(data.active_count) || 0;
        const previous = new Map(jobs);
        jobs.clear();
        for (const job of data.jobs) {
          if (!clean(job?.job_id)) continue;
          const old = previous.get(job.job_id);
          jobs.set(job.job_id, old && rank(old.status) > rank(job.status) ? old : job);
        }
        if (sel.job) jobs.set(sel.job.job_id, sel.job);
        note('queue-note', jobs.size ? activeCount + ' 个活跃任务 · 最近 ' + jobs.size + ' 条' : '暂无任务。');
        if (!sel.job && !sel.sending && jobs.size) return select(jobs.values().next().value);
        paintQueue(sel);
      } catch (error) {
        if (reading(sel, read) && revision === sel.queueRevision) note('queue-note', '队列读取失败 · ' + error.message);
      } finally {
        if (reading(sel, read) && revision === sel.queueRevision) scheduleQueue(sel);
      }
    }

    function paintJob(sel) {
      const {job} = sel;
      const status = find('status'), cancel = find('cancel'), handoff = find('handoff');
      status.hidden = find('usage').hidden = !job;
      find('sut').hidden = job?.role !== 'sut';
      find('refresh-diff').disabled = !job;
      find('copy').disabled = !terminal.firstChild;
      cancel.hidden = !ACTIVE.has(job?.status);
      cancel.disabled = actionPending(sel) || job?.status === 'cancelling';
      handoff.hidden = !job;
      if (!job) return;
      status.textContent = statusLabel(job);
      status.dataset.status = job.status;
      const tokens = job.usage?.total_tokens;
      note('usage', Number.isFinite(tokens) ? tokens.toLocaleString('zh-CN') + ' Token' +
        (job.usage.source === 'estimated' ? ' · 估算' : '') : '用量待记录');

      const locked = job.role === 'sut';
      const choices = locked ? [job.agent] : [...(agents?.keys() || [])]
        .filter(agent => agent !== job.agent && agents.get(agent).installed === true);
      const signature = JSON.stringify([locked, choices]);
      if (signature !== sel.targetSignature) {
        sel.targetSignature = signature;
        const previous = target.value;
        target.textContent = '';
        if (!locked) target.appendChild(option('', '选择其他 Agent'));
        for (const agent of choices) target.appendChild(option(agent, agentLabel(agent)));
        target.value = locked ? job.agent : choices.includes(previous) ? previous : '';
      }
      const canHandoff = TERMINAL.has(job.status) && (locked || choices.length > 0) && !actionPending(sel);
      target.disabled = locked || !canHandoff;
      find('instruction').disabled = !canHandoff;
      find('handoff-submit').disabled = !canHandoff || !target.value;
      handoff.title = ACTIVE.has(job.status) ? '任务结束后可交接' : '';
    }

    function applyJob(sel, job) {
      if (!selected(sel) || job?.job_id !== sel.job.job_id || !STATUS.has(job.status) ||
          rank(job.status) < rank(sel.job.status)) return false;
      sel.jobRevision++;
      sel.job = {...sel.job, ...job};
      jobs.set(job.job_id, sel.job);
      paintJob(sel);
      paintQueue(sel);
      return true;
    }

    function scrollTerminal() {
      if (find('autoscroll').checked) terminal.scrollTop = terminal.scrollHeight;
    }

    function appendOutput(stream, value) {
      if (!value) return;
      terminal.appendChild(text('span', value, stream === 'stderr' ? 'cw-stderr' : undefined));
      find('copy').disabled = false;
      scrollTerminal();
    }

    function showSnapshot(sel, job) {
      const outputs = [['stdout', job.output], ['stderr', job.stderr]];
      if (!sel.seq) {
        const previous = terminal.textContent;
        const snapshot = outputs.map(([, value]) => value).filter(Boolean).join('\n');
        if (previous !== snapshot) {
          terminal.textContent = snapshot;
          scrollTerminal();
        }
      } else {
        for (const [channel, value] of outputs) {
          const seen = sel.output.get(channel) || '';
          if (typeof value !== 'string' || !value.startsWith(seen) || value.length === seen.length) continue;
          appendOutput(channel, (seen || !terminal.textContent ? '' : '\n') + value.slice(seen.length));
          sel.output.set(channel, value);
        }
      }
      find('copy').disabled = !terminal.firstChild;
    }

    function finish(sel, job) {
      if (sel.finished || !applyJob(sel, job)) return;
      sel.finished = true;
      stopMonitoring(sel);
      showSnapshot(sel, sel.job);
      note('terminal-note', sel.job.error || (terminal.textContent ? '' : '任务没有返回输出。'));
      void refreshReview(sel);
      void refreshQueue(sel);
    }

    async function readJob(sel, monitoring = false) {
      if (!current(sel) || (monitoring && sel.finished)) return;
      const read = sel.read;
      const revision = sel.jobRevision;
      if (!monitoring) sel.needsJob = true;
      try {
        const {job} = await request(read, jobUrl(sel.job.job_id));
        if (!reading(sel, read) || (monitoring && sel.finished)) return;
        if (job?.job_id !== sel.job.job_id || !STATUS.has(job.status)) throw new Error('任务回执无法判读');
        if (monitoring && TERMINAL.has(job.status)) return finish(sel, job);
        if ((revision === sel.jobRevision || rank(job.status) > rank(sel.job.status)) && applyJob(sel, job)) {
          showSnapshot(sel, sel.job);
          note('terminal-note', monitoring ? '实时流不可用，正在轮询任务详情。' :
            sel.job.error || (terminal.textContent ? '' : '任务没有返回输出。'));
          if (!monitoring) paintRepository(sel);
        }
      } catch (error) {
        if (!reading(sel, read) || (monitoring && sel.finished)) return;
        note('terminal-note', '任务详情读取失败 · ' + error.message + (monitoring && error.status !== 404 ? ' · 将自动重试' : ''));
        if (error.status === 404) return;
      } finally {
        if (!monitoring && reading(sel, read)) sel.needsJob = false;
      }
      if (monitoring && reading(sel, read) && ACTIVE.has(sel.job.status)) {
        sel.pollTimer = setTimeout(() => readJob(sel, true), POLL_MS);
      }
    }

    function monitor(sel) {
      const poll = () => {
        if (!current(sel)) return;
        stopMonitoring(sel);
        note('terminal-note', '实时流不可用，正在轮询任务详情。');
        return readJob(sel, true);
      };
      if (typeof window.EventSource !== 'function') return poll();
      let stream;
      try { stream = new window.EventSource(jobUrl(sel.job.job_id) + '/stream?after_seq=' + sel.seq); }
      catch { return poll(); }
      sel.stream = stream;
      const listening = () => current(sel) && sel.stream === stream;
      sel.streamTimer = setTimeout(() => { if (listening()) void poll(); }, STREAM_START_MS);
      note('terminal-note', '正在连接实时终端…');
      stream.addEventListener('open', () => { if (listening()) note('terminal-note', '实时输出'); });
      stream.addEventListener('chunk', event => {
        if (!listening()) return;
        const chunk = parseSseChunk(event);
        if (!chunk || chunk.seq <= sel.seq) return;
        clearTimeout(sel.streamTimer);
        sel.seq = chunk.seq;
        sel.output.set(chunk.stream, (sel.output.get(chunk.stream) || '') + chunk.text);
        appendOutput(chunk.stream, chunk.text);
      });
      stream.addEventListener('status', event => {
        if (!listening()) return;
        const data = eventData(event);
        if (data?.job_id !== sel.job.job_id || !STATUS.has(data.status)) return;
        clearTimeout(sel.streamTimer);
        // 给缓冲输出和 done 留出有限时间，缺少回执时从详情收尾。
        if (TERMINAL.has(data.status)) {
          note('status', statusLabel(data));
          sel.settleTimer ??= setTimeout(() => { if (listening()) void poll(); }, STREAM_SETTLE_MS);
        } else if (sel.settleTimer === undefined) {
          applyJob(sel, data);
        }
      });
      stream.addEventListener('done', event => {
        if (!listening()) return;
        const job = eventData(event);
        if (job?.job_id === sel.job.job_id && TERMINAL.has(job.status)) finish(sel, job);
        else void poll();
      });
      stream.addEventListener('error', () => { if (listening()) void poll(); });
    }

    function changedFiles(sel) {
      const files = new Map(fileRows(sel.diff).map(file => [file.path, file]));
      for (const file of fileRows(sel.inventory)) {
        if (file.changed && !files.has(file.path)) files.set(file.path, file);
      }
      // 旧后端与截断列表仍可显示任务回执中已知的路径。
      if (!sel.diff || sel.diff.truncated) {
        for (const path of pathsFromReceipt(sel.job)) if (!files.has(path)) files.set(path, {path});
      }
      return files;
    }

    function paintFiles(sel, files) {
      const host = find('files');
      const focused = document.activeElement?.dataset.cwFile;
      const signature = JSON.stringify([sel.path, [...files.values()].map(file => [file.path, file.additions, file.deletions])]);
      if (signature === sel.filesSignature) return;
      sel.filesSignature = signature;
      host.textContent = '';
      const folders = new Map([['', host]]);
      for (const file of files.values()) {
        const parts = file.path.split('/');
        const name = parts.pop() || file.path;
        let parent = host;
        let path = '';
        for (const part of parts) {
          path += part + '/';
          if (!folders.has(path)) {
            const row = text('li', '');
            row.appendChild(text('span', part + '/', 'cw-folder cw-kicker'));
            const branch = text('ul', '');
            row.appendChild(branch);
            parent.appendChild(row);
            folders.set(path, branch);
          }
          parent = folders.get(path);
        }
        const row = text('li', '');
        const button = text('button', '', 'cw-row');
        button.type = 'button';
        button.title = file.path;
        button.dataset.cwFile = file.path;
        button.setAttribute('aria-pressed', String(sel.path === file.path));
        button.appendChild(text('span', name, 'cw-filename'));
        button.appendChild(counts(file));
        row.appendChild(button);
        parent.appendChild(row);
        if (focused === file.path) button.focus();
      }
    }

    function paintDiff(sel, files) {
      const host = find('diff');
      host.textContent = '';
      const visible = sel.path
        ? [sel.filtered === undefined ? files.get(sel.path) : sel.filtered].filter(Boolean)
        : fileRows(sel.diff);
      if (!visible.length) {
        host.appendChild(text('p', sel.diffLoading || sel.filterLoading ? '正在读取差异…' : sel.diffError ||
          (sel.diff?.is_git_repo === false ? '工作目录没有 Git 差异。' : '暂无差异。'), 'cw-kicker'));
        return;
      }
      for (const file of visible) {
        const section = text('section', '', 'cw-file-review');
        const header = text('div', '', 'cw-file-head cw-row cw-between');
        header.appendChild(text('h4', file.path));
        header.appendChild(counts(file));
        if (file.revertible === true && TERMINAL.has(sel.job.status)) {
          const button = text('button', '↩ 撤销此文件');
          button.type = 'button';
          button.dataset.cwRevert = file.path;
          button.disabled = revertDisabled(sel);
          button.addEventListener('click', () => revert(sel, file, button));
          header.appendChild(button);
        }
        section.appendChild(header);
        if (file.diff_text) {
          const patch = text('pre', '', 'cw-patch');
          patch.tabIndex = 0;
          patch.setAttribute('aria-label', file.path + ' 的统一差异');
          patch.innerHTML = renderUnifiedDiffHtml(file.diff_text);
          section.appendChild(patch);
        } else {
          section.appendChild(text('p', '此文件暂无文本差异。', 'cw-file-head cw-kicker'));
        }
        if (file.truncated) section.appendChild(text('p', '文件差异已截断。', 'cw-file-head cw-kicker'));
        host.appendChild(section);
      }
    }

    function paintRepository(sel) {
      const files = changedFiles(sel);
      paintFiles(sel, files);
      note('files-note', [
        files.size ? files.size + ' 个变更文件' : sel.diffLoading ? '正在读取文件…' : '暂无变更文件。',
        sel.inventory?.truncated || sel.diff?.truncated ? '列表已截断' : '',
      ].filter(Boolean).join(' · '));
      const git = sel.diff?.is_git_repo ?? sel.job.git_receipt?.is_git_repo;
      note('receipt', [
        git === true ? 'Git · ' + (sel.diff?.branch || sel.job.git_receipt?.branch || '未知分支') :
          git === false ? '工作目录不在 Git 仓库中' : '',
        sel.inventory?.workdir || sel.job.workdir,
        sel.diff?.truncated ? '差异已截断' : '',
        sel.diffError,
        sel.filterNote,
      ].filter(Boolean).join(' · '));
      find('all-files').hidden = !sel.path;
      paintDiff(sel, files);
    }

    async function loadFiltered(sel) {
      const read = sel.read;
      const path = sel.path;
      const revision = ++sel.filterRevision;
      sel.filtered = undefined;
      sel.filterLoading = !!path;
      sel.filterNote = path ? '正在读取文件差异…' : '';
      paintRepository(sel);
      if (!path) return;
      try {
        const data = await request(read, jobUrl(sel.job.job_id) + '/diff?path=' + encodeURIComponent(path));
        if (!reading(sel, read) || revision !== sel.filterRevision) return;
        sel.filtered = fileRows(data).find(file => file.path === path) || null;
        sel.filterNote = sel.filtered ? '' : '该路径暂无差异。';
      } catch (error) {
        if (!reading(sel, read) || revision !== sel.filterRevision) return;
        sel.filterNote = '文件差异读取失败 · ' + error.message;
      }
      sel.filterLoading = false;
      paintRepository(sel);
    }

    async function refreshReview(sel) {
      sel.needsReview = true;
      if (!current(sel)) return;
      const read = sel.read;
      const url = jobUrl(sel.job.job_id);
      const revision = ++sel.reviewRevision;
      ++sel.filterRevision;
      sel.filtered = undefined;
      sel.filterLoading = false;
      sel.filterNote = '';
      sel.diffLoading = true;
      sel.diffError = '';
      paintRepository(sel);
      const diff = request(read, url + '/diff').then(data => {
        if (!reading(sel, read) || revision !== sel.reviewRevision) return;
        sel.diff = data;
      }, error => {
        if (!reading(sel, read) || revision !== sel.reviewRevision) return;
        sel.diff = null;
        sel.diffError = [404, 405].includes(error.status) ? '当前后端未提供差异审阅。' : '差异读取失败 · ' + error.message;
      }).finally(() => {
        if (!reading(sel, read) || revision !== sel.reviewRevision) return;
        sel.diffLoading = false;
        if (sel.path) return loadFiltered(sel);
        paintRepository(sel);
      });
      const files = request(read, url + '/files?limit=120').then(data => {
        if (!reading(sel, read) || revision !== sel.reviewRevision) return;
        sel.inventory = data;
        paintRepository(sel);
      }, () => {});
      await Promise.all([diff, files]);
      if (reading(sel, read) && revision === sel.reviewRevision) sel.needsReview = false;
    }

    function select(job) {
      const sel = newScope(job);
      jobs.set(job.job_id, job);
      terminal.textContent = '';
      target.value = '';
      find('instruction').value = '';
      note('action-note', '');
      note('revert-note', reverting.has(job.job_id) ? '正在撤销文件改动…' : '');
      note('terminal-note', '正在读取任务详情…');
      paintLauncher(sel);
      paintJob(sel);
      paintQueue(sel);
      scheduleQueue(sel);
      if (current(sel)) {
        if (!agents) void loadAgents(sel);
        if (ACTIVE.has(job.status)) monitor(sel);
        else void readJob(sel);
      } else {
        sel.needsJob = !ACTIVE.has(job.status);
      }
      void refreshReview(sel);
      return sel;
    }

    function errorMessage(error) {
      return error.status === 429 ? '并发 Agent 任务已达上限，请等待当前任务结束或取消后再试。' : error.message;
    }

    async function dispatch(event) {
      event.preventDefault();
      const sel = scope;
      if (!current(sel) || find('dispatch').disabled) return;
      const task = clean(find('task').value);
      if (!task) return note('launch-note', '请输入任务指令。');
      const dir = clean(workdir.value);
      const body = {
        agent: launcher.value, task, workdir: dir || null, project_id: projectId,
        allow_write: find('write').checked, model: clean(model.value), timeout: 240,
        auto_relay: find('auto-relay').checked, role: find('role').value,
      };
      if (projectId) {
        try { window.localStorage.setItem('ra_project_workdir_' + projectId, dir); }
        catch { /* 本地存储不可用时仍可派发。 */ }
      }
      sel.sending = true;
      paintLauncher(sel);
      note('launch-note', '正在派发任务…');
      try {
        const {job} = await request(sel, JOBS, body);
        if (!selected(sel)) return;
        if (!clean(job?.job_id)) throw new Error('任务回执无法判读');
        if (clean(find('task').value) === task) find('task').value = '';
        note('launch-note', '任务已派发。');
        void refreshQueue(select(job));
      } catch (error) {
        if (selected(sel)) note('launch-note', '派发失败 · ' + errorMessage(error));
      } finally {
        if (selected(sel)) {
          sel.sending = false;
          paintLauncher(sel);
        }
      }
    }

    function paintActionControls(sel) {
      paintJob(sel);
      for (const button of dialog.querySelectorAll('[data-cw-revert]')) button.disabled = revertDisabled(sel);
    }

    async function runAction(sel, action, body, accept) {
      if (!current(sel) || actionPending(sel)) return;
      sel.action = action;
      paintActionControls(sel);
      note('action-note', '正在处理…');
      try {
        const data = await request(sel, jobUrl(sel.job.job_id) + '/' + action, body);
        if (!selected(sel)) return;
        if (!clean(data.job?.job_id) || (action !== 'handoff' && data.job.job_id !== sel.job.job_id)) {
          throw new Error('任务回执无法判读');
        }
        await accept(data);
      } catch (error) {
        if (selected(sel)) note('action-note', '操作未完成 · ' + errorMessage(error));
      } finally {
        if (selected(sel)) {
          sel.action = null;
          paintActionControls(sel);
        }
      }
    }

    async function revert(sel, file, button) {
      if (!current(sel) || revertDisabled(sel) || button.disabled || !button.isConnected ||
          !TERMINAL.has(sel.job.status) || file.revertible !== true) return;
      if (!window.confirm('撤销此文件的改动？\n' + file.path + '\n此操作会修改工作区，且无法从工作台恢复。')) return;
      if (!current(sel) || revertDisabled(sel)) return;
      const id = sel.job.job_id;
      // 撤销写请求跟随工作台生命周期，切换任务时保持原请求和任务锁。
      reverting.add(id);
      paintActionControls(sel);
      note('revert-note', '正在撤销文件改动…');
      let result, failure;
      try {
        const data = await request(revertRequests, jobUrl(id) + '/revert', {paths: [file.path]});
        if (data.job?.job_id !== id) throw new Error('任务回执无法判读');
        result = data;
      } catch (error) {
        failure = error;
      } finally {
        reverting.delete(id);
      }
      const selAfter = scope;
      if (!selected(selAfter) || selAfter.job?.job_id !== id) return;
      if (result) {
        if (applyJob(selAfter, result.job)) {
          showSnapshot(selAfter, selAfter.job);
          note('terminal-note', selAfter.job.error || (terminal.textContent ? '' : '任务没有返回输出。'));
        }
        selAfter.diff = selAfter.inventory = null;
        if (selAfter.path === file.path) selAfter.path = '';
        const names = Array.isArray(result.reverted) ? result.reverted.filter(path => typeof path === 'string') : [];
        note('revert-note', names.length ? '已撤销 · ' + names.join('、') : '撤销回执已返回。');
      } else {
        note('revert-note', '操作未完成 · ' + errorMessage(failure));
        void readJob(selAfter);
      }
      paintJob(selAfter);
      await refreshReview(selAfter);
    }

    async function copyOutput(sel) {
      const output = terminal.textContent;
      if (!output || !current(sel)) return;
      try {
        if (window.navigator?.clipboard?.writeText) await window.navigator.clipboard.writeText(output);
        else throw new Error('剪贴板不可用');
      } catch {
        if (!current(sel)) return;
        const area = text('textarea', '');
        area.value = output;
        area.style.cssText = 'position:fixed; inset-inline-start:-10000px;';
        dialog.appendChild(area);
        try {
          area.select();
          if (!document.execCommand('copy')) throw new Error('复制失败');
        } catch {
          note('action-note', '复制失败，可在终端中选中文本后复制。');
          return;
        } finally {
          area.remove();
          find('copy').focus();
        }
      }
      if (current(sel)) note('action-note', '已复制输出。');
    }

    function cancelJob() {
      const sel = scope;
      if (!ACTIVE.has(sel.job?.status) || find('cancel').disabled) return;
      return runAction(sel, 'cancel', {}, ({job}) => {
        if (TERMINAL.has(job.status)) finish(sel, job);
        else applyJob(sel, job);
        const message = job.status === 'cancelled' ? '任务已取消。' :
          TERMINAL.has(job.status) ? '任务已结束。' : '已提交取消请求。';
        note('action-note', message);
      });
    }

    function handoffJob(event) {
      event.preventDefault();
      const sel = scope;
      const job = sel.job;
      if (!TERMINAL.has(job?.status) || find('handoff-submit').disabled) return;
      const locked = job.role === 'sut';
      const provider = locked ? job.agent : target.value;
      if (!provider || (!locked && (provider === job.agent || agents?.get(provider)?.installed !== true))) return;
      const body = {target_agent: provider, extra_instruction: clean(find('instruction').value)};
      if (locked && clean(job.model)) body.model = job.model;
      return runAction(sel, 'handoff', body, ({job: next}) => {
        const nextScope = select(next);
        note('action-note', '任务已交接。');
        void refreshQueue(nextScope);
      });
    }

    on('close', 'click', () => view.close());
    on('open-gpu', 'click', () => {
      if (typeof window.GpuClusterPanel?.open !== 'function') {
        note('launch-note', '服务器 GPU 面板暂不可用。');
        return;
      }
      window.GpuClusterPanel.open({
        trigger: find('open-gpu'),
        initialTab: 'auto',
        projectId,
      });
    });
    dialog.addEventListener('compositionstart', () => { composing = true; });
    dialog.addEventListener('compositionend', () => { composing = false; });
    dialog.addEventListener('keydown', event => {
      if (embedded || event.key !== 'Escape') return;
      event.stopPropagation();
      if (composing || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      view.close();
    });
    if (!embedded) dialog.addEventListener('cancel', event => {
      event.preventDefault();
      if (!composing) view.close();
    });
    if (!embedded) dialog.addEventListener('close', () => view.close());

    on('agent', 'change', () => {
      model.value = '';
      showModelChoices();
      paintLauncher(scope);
    });
    on('launch', 'submit', dispatch);
    on('refresh', 'click', () => Promise.all([loadAgents(scope), refreshQueue(scope)]));
    on('jobs', 'click', event => {
      const id = event.target.closest('[data-cw-job]')?.dataset.cwJob;
      if (!jobs.has(id) || id === scope.job?.job_id) return;
      if (scope.sending) note('launch-note', '已切换任务。请刷新队列确认派发结果。');
      select(jobs.get(id));
    });
    on('files', 'click', event => {
      const path = event.target.closest('[data-cw-file]')?.dataset.cwFile;
      if (!path || path === scope.path) return;
      scope.path = path;
      const loading = loadFiltered(scope);
      const narrow = embedded ? dialog.getBoundingClientRect().width <= 960 : window.matchMedia?.('(max-width: 960px)').matches;
      if (narrow) {
        find('diff').focus({preventScroll: true});
        find('review-title').scrollIntoView({block: 'start'});
      }
      return loading;
    });
    on('all-files', 'click', () => {
      scope.path = '';
      const loading = loadFiltered(scope);
      find('diff').focus();
      return loading;
    });
    on('refresh-diff', 'click', () => refreshReview(scope));
    on('autoscroll', 'change', scrollTerminal);
    on('copy', 'click', () => copyOutput(scope));
    on('cancel', 'click', cancelJob);
    on('target', 'change', () => paintJob(scope));
    on('handoff', 'submit', handoffJob);

    function activeWorkspaceDir() {
      const project = window.ProjectContext?.getActiveProject?.();
      return projectId && project?.id === projectId ? clean(project.workspace_dir) : '';
    }

    let workspaceDir = activeWorkspaceDir();

    function projectWorkdir(defaultWorkdir) {
      if (workspaceDir) return workspaceDir;
      if (typeof defaultWorkdir === 'string') return clean(defaultWorkdir);
      if (projectId) {
        try { return window.localStorage.getItem('ra_project_workdir_' + projectId) || ''; }
        catch { /* 本地存储不可用时使用默认目录。 */ }
      }
      return '';
    }

    function applyContext(opts = {}) {
      if (!opts || typeof opts !== 'object') return false;
      let projectChanged = false;
      if (typeof opts.projectId === 'string') {
        const nextProject = clean(opts.projectId);
        if (nextProject !== projectId) {
          projectId = nextProject;
          listUrl = JOBS + '?project_id=' + encodeURIComponent(projectId) + '&limit=20';
          projectChanged = true;
        }
      }
      if (typeof opts.projectTitle === 'string' && clean(opts.projectTitle)) {
        note('project', clean(opts.projectTitle));
      } else if (projectChanged) {
        note('project', projectId);
      }
      const nextWorkspaceDir = activeWorkspaceDir();
      if (projectChanged || nextWorkspaceDir !== workspaceDir || typeof opts.defaultWorkdir === 'string') {
        workspaceDir = nextWorkspaceDir;
        workdir.value = projectWorkdir(opts.defaultWorkdir);
      }
      if (typeof opts.initialPrompt === 'string' && opts.initialPrompt.trim()) {
        find('task').value = opts.initialPrompt;
      }
      return projectChanged;
    }
    view.applyContext = applyContext;
    view.getProjectId = () => projectId;
    view.refresh = () => { if (scope) view.initial = refreshQueue(scope); };

    note('project', clean(projectTitle));
    workdir.value = projectWorkdir(context.defaultWorkdir);
    if (typeof context.initialPrompt === 'string' && context.initialPrompt.trim()) {
      find('task').value = context.initialPrompt;
    }
    session = view;
    const initial = newScope();
    if (embedded) {
      window.StudioHost.mount(dialog, {
        id: STUDIO_ID, title: '代码工作台', navId: 'nav-studio-code', onClose: view.close,
        onSuspend() {
          suspended = true;
          composing = false;
          stopMonitoring(scope);
          clearTimeout(scope.queueTimer);
          scope.read.controller.abort();
          scope.loadingAgents = false;
        },
        onResume(options) {
          const projectChanged = applyContext(options);
          if (!suspended) {
            if (projectChanged && scope) view.initial = refreshQueue(scope);
            return;
          }
          suspended = false;
          const sel = scope;
          sel.read = {controller: new AbortController()};
          const reads = [loadAgents(sel), refreshQueue(sel)];
          if (ACTIVE.has(sel.job?.status)) monitor(sel);
          else if (sel.needsJob) reads.push(readJob(sel));
          if (sel.needsReview) reads.push(refreshReview(sel));
          else if (sel.filterLoading) reads.push(loadFiltered(sel));
          view.initial = Promise.all(reads);
        },
      });
    } else {
      document.body.appendChild(dialog);
      dialog.showModal();
    }
    find('close').focus();
    return view.initial = Promise.all([loadAgents(initial), refreshQueue(initial)]);
  }

  window.CodeWorkbench = {open, close, isOpen, renderUnifiedDiffHtml, parseSseChunk};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '代码工作台',
    navId: 'nav-studio-code',
    popoverId: 'code-workbench',
    popoverLabel: '🖥️ 代码与实验工作台',
    popoverGroup: 'core',
    commandId: 'code-workbench',
    commandTitle: '打开多 Agent 代码与实验工作台',
    order: 40,
    open,
  });
})();
