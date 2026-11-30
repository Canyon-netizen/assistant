(() => {
  'use strict';

  const API = '/api/gpu-cluster';
  const MODAL = 'ra-gpu-cluster-modal';
  const STYLES = 'ra-gpu-styles';
  const ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const UUID = /^GPU-[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$/;
  const emptyNode = () => ({
    alias: '', label: '', banned: false, ban_reason: '', notes: '', default_log_path: '', role_hint: '',
  });
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const formatMetric = value => Number.isFinite(value) ? String(Number(value.toPrecision(5))) : '—';
  let session = null;

  function evaluateLocalAlerts(gpus = [], apps = []) {
    const pids = new Map();
    for (const app of apps) {
      if (!Number.isInteger(app.pid) || app.pid < 1 || typeof app.gpu_uuid !== 'string') continue;
      const key = app.gpu_uuid.toLowerCase();
      if (!pids.has(key)) pids.set(key, new Set());
      pids.get(key).add(app.pid);
    }
    return gpus.filter(gpu => Number.isFinite(gpu.memory_used_mib) && gpu.memory_used_mib > 4096
      && Number.isFinite(gpu.utilization_gpu) && gpu.utilization_gpu < 10).map(gpu => {
      const gpuPids = [...(pids.get(String(gpu.uuid).toLowerCase()) ?? [])].sort((a, b) => a - b);
      const remediation = '检查这些进程是否仍在训练。暂停或释放自己的空转任务，并联系其他进程的所有者。';
      return {
        code: 'ZERO_UTIL_BAN_RISK', severity: 'critical', gpu_uuid: gpu.uuid, pids: gpuPids, remediation,
        message: `${gpu.uuid} 占用 ${gpu.memory_used_mib} MiB 但利用率仅 ${gpu.utilization_gpu}%。`
          + ` GPU 进程 PID ${gpuPids.join(', ') || '未知'}。${remediation}`,
      };
    });
  }

  function renderSparklineSvg(series) {
    const points = (series?.points ?? []).filter(point => Number.isFinite(point?.step) && Number.isFinite(point?.value));
    if (!points.length) return '';
    let min = Infinity, max = -Infinity, first = Infinity, last = -Infinity;
    for (const {step, value} of points) {
      min = Math.min(min, value);
      max = Math.max(max, value);
      first = Math.min(first, step);
      last = Math.max(last, step);
    }
    const fraction = (value, low, high) => {
      if (low === high) return 0.5;
      const span = high - low;
      return Number.isFinite(span) ? (value - low) / span : (value / 2 - low / 2) / (high / 2 - low / 2);
    };
    const coords = points.map(({step, value}) => [
      (6 + 228 * fraction(step, first, last)).toFixed(2), (52 - 46 * fraction(value, min, max)).toFixed(2),
    ]);
    const [cx, cy] = coords.at(-1);
    const title = escapeHtml(`${series.name ?? ''} 指标曲线，${points.length} 个数据点`);
    return `<svg viewBox="0 0 240 58" role="img" aria-label="${title}">
      <title>${title}</title>
      <path d="M6 29H234 M6 52H234" class="gpu-gridlines" fill="none"></path>
      <polyline points="${coords.map(point => point.join(',')).join(' ')}" fill="none"
        stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" vector-effect="non-scaling-stroke"></polyline>
      <circle cx="${cx}" cy="${cy}" r="2.6" fill="currentColor"></circle>
    </svg>`;
  }

  function installStyles() {
    if (document.getElementById(STYLES)) return;
    const style = document.createElement('style');
    style.id = STYLES;
    style.textContent = `
      #ra-gpu-cluster-modal {width:min(1000px,calc(100vw - 32px)); height:min(760px,calc(100dvh - 32px)); max-width:none;
        max-height:none; margin:auto; padding:0; color:var(--fg); background:var(--bg);
        border:1px solid var(--border-strong); border-radius:12px; box-shadow:0 18px 68px #0005;
        font:inherit; overflow:hidden;}
      #ra-gpu-cluster-modal[open] {display:flex; flex-direction:column;}
      #ra-gpu-cluster-modal::backdrop {background:#0006;}
      #ra-gpu-cluster-modal *, #ra-gpu-cluster-modal {box-sizing:border-box;}
      #ra-gpu-cluster-modal [hidden] {display:none!important;}
      #ra-gpu-cluster-modal :is(h2,h3,p,ul,pre) {margin:0;}
      #ra-gpu-cluster-modal h2 {font-size:17px; color:var(--fg-strong);}
      #ra-gpu-cluster-modal h3 {font-size:14px; color:var(--fg-strong);}
      #ra-gpu-cluster-modal .gpu-header {padding:12px 18px; background:var(--bg-elevated);
        border-bottom:1px solid var(--border);}
      #ra-gpu-cluster-modal .gpu-row {display:flex; align-items:center; gap:8px; flex-wrap:wrap;}
      #ra-gpu-cluster-modal .gpu-between {justify-content:space-between;}
      #ra-gpu-cluster-modal .gpu-tabs {display:flex; gap:5px; padding:7px 14px; flex:none; overflow:auto;
        border-bottom:1px solid var(--border); background:var(--bg-elevated);}
      #ra-gpu-cluster-modal .gpu-tabs button {background:transparent; border-color:transparent; white-space:nowrap;}
      #ra-gpu-cluster-modal .gpu-tabs [aria-selected="true"] {background:var(--bg-active); color:var(--fg-strong);
        border-color:var(--border-strong);}
      #ra-gpu-cluster-modal .gpu-panel {flex:1; min-height:0; overflow:auto; padding:16px 18px;}
      #ra-gpu-cluster-modal .gpu-stack {display:grid; align-content:start; gap:12px; min-width:0;}
      #ra-gpu-cluster-modal .gpu-node-layout {display:grid; grid-template-columns:minmax(160px, 0.55fr) minmax(0, 2fr);
        align-items:start; gap:16px;}
      #ra-gpu-cluster-modal :is(.gpu-sidebar,.gpu-box,.gpu-card) {background:var(--bg-elevated);
        border:1px solid var(--border); border-radius:9px; padding:12px;}
      #ra-gpu-cluster-modal .gpu-sidebar {gap:8px;}
      #ra-gpu-cluster-modal .gpu-node-list {display:grid; gap:4px;}
      #ra-gpu-cluster-modal .gpu-node-list button {width:100%; text-align:start; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-node-list button[aria-pressed="true"] {border-color:var(--focus-ring);}
      #ra-gpu-cluster-modal .gpu-fields {display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px;}
      #ra-gpu-cluster-modal .gpu-field {display:grid; gap:4px; align-content:start; min-width:0; font-size:13px;}
      #ra-gpu-cluster-modal .gpu-span {grid-column:1/-1;}
      #ra-gpu-cluster-modal :is(button,input,select,textarea) {font:inherit; color:var(--fg); accent-color:var(--accent);}
      #ra-gpu-cluster-modal :is(button,input:not([type="checkbox"]),select,textarea) {
        background:var(--bg-input); border:1px solid var(--border); border-radius:6px; min-width:0; padding:5px 8px;}
      #ra-gpu-cluster-modal :is(input:not([type="checkbox"]),select,textarea) {width:100%;}
      #ra-gpu-cluster-modal textarea {resize:vertical;}
      #ra-gpu-cluster-modal button {cursor:pointer; min-height:30px; font-size:13px;}
      #ra-gpu-cluster-modal button:hover:not(:disabled) {background:var(--bg-hover);}
      #ra-gpu-cluster-modal button:disabled {cursor:default; color:var(--fg-dim); opacity:.65;}
      #ra-gpu-cluster-modal .gpu-primary {background:var(--fg-strong); color:var(--bg); font-weight:600;}
      #ra-gpu-cluster-modal .gpu-primary:hover:not(:disabled) {background:var(--fg); color:var(--bg);}
      #ra-gpu-cluster-modal .gpu-primary:disabled {background:var(--bg-input);}
      #ra-gpu-cluster-modal :focus-visible {outline:2px solid var(--focus-ring); outline-offset:2px;}
      #ra-gpu-cluster-modal .gpu-muted {color:var(--fg-dim); font-size:12px; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-note:empty {display:none;}
      #ra-gpu-cluster-modal .gpu-grid {display:grid; gap:9px; grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr));}
      #ra-gpu-cluster-modal .gpu-card {gap:8px;}
      #ra-gpu-cluster-modal .gpu-pill {display:inline-block; padding:1px 6px; border:1px solid var(--border-strong);
        border-radius:20px; font-size:11px; white-space:nowrap;}
      #ra-gpu-cluster-modal .gpu-card progress {width:100%; height:7px; accent-color:var(--info);}
      #ra-gpu-cluster-modal :is(code,pre) {font:12px/1.5 ui-monospace,Menlo,Consolas,monospace; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal pre {white-space:pre-wrap; overflow:auto; max-height:220px; padding:9px;
        border:1px solid var(--border); border-radius:6px; background:var(--bg-code);}
      #ra-gpu-cluster-modal .gpu-banners {display:grid; gap:7px;}
      #ra-gpu-cluster-modal .gpu-banner {border:1px solid currentColor; border-radius:6px; padding:8px 10px;
        overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-danger, #ra-gpu-cluster-modal [data-error="true"] {color:var(--error);}
      #ra-gpu-cluster-modal .gpu-pass {color:var(--success);}
      #ra-gpu-cluster-modal .gpu-warn {color:var(--warning);}
      #ra-gpu-cluster-modal .gpu-chart {color:var(--info);}
      #ra-gpu-cluster-modal .gpu-chart svg {display:block; width:100%; max-height:102px;}
      #ra-gpu-cluster-modal .gpu-gridlines {stroke:var(--border-strong); stroke-dasharray:3 3;}
      #ra-gpu-cluster-modal details summary {cursor:pointer;}
      @media (max-width:670px) {
        #ra-gpu-cluster-modal .gpu-node-layout, #ra-gpu-cluster-modal .gpu-fields {grid-template-columns:minmax(0,1fr);}
        #ra-gpu-cluster-modal .gpu-panel {padding:12px;}
      }`;
    document.head.appendChild(style);
  }

  const markup = `
    <header class="gpu-header gpu-row gpu-between">
      <h2 id="gpu-title">实验室 GPU 集群</h2>
      <button id="gpu-close" data-action="close" type="button" autofocus>关闭</button>
    </header>
    <div class="gpu-tabs" role="tablist" aria-label="GPU 集群功能">
      <button type="button" id="gpu-tab-nodes" role="tab" aria-selected="true" aria-controls="gpu-panel-nodes" data-tab="nodes">🖥️ 节点与实时卡态</button>
      <button type="button" id="gpu-tab-preflight" role="tab" aria-selected="false" aria-controls="gpu-panel-preflight" tabindex="-1" data-tab="preflight">🛡️ 防封号体检</button>
      <button type="button" id="gpu-tab-logs" role="tab" aria-selected="false" aria-controls="gpu-panel-logs" tabindex="-1" data-tab="logs">📈 训练日志与曲线</button>
    </div>
    <section id="gpu-panel-nodes" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-nodes" tabindex="0">
      <div class="gpu-node-layout">
        <aside class="gpu-sidebar gpu-stack" aria-label="SSH 节点列表">
          <button id="gpu-add" type="button" data-action="add">+ 添加节点</button>
          <div id="gpu-node-list" class="gpu-node-list"></div>
          <button id="gpu-save-empty" type="button" data-action="save-empty" hidden>保存节点列表</button>
          <button id="gpu-reload" type="button" data-action="reload" hidden>重新读取节点</button>
          <p id="gpu-node-note" class="gpu-muted gpu-note" role="status"></p>
        </aside>
        <div class="gpu-stack">
          <p id="gpu-empty" class="gpu-muted">添加本机 SSH 配置中的节点别名后，即可现查 GPU 状态。</p>
          <form id="gpu-node-form" class="gpu-box gpu-stack" hidden>
            <div class="gpu-row gpu-between"><h3>节点设置</h3><span id="gpu-lockout" class="gpu-pill gpu-danger" hidden>🔒 封禁隔离</span></div>
            <div class="gpu-fields">
              <label class="gpu-field">SSH 别名<input id="gpu-alias" maxlength="64" placeholder="zju-46" spellcheck="false"></label>
              <label class="gpu-field">显示名称<input id="gpu-label" maxlength="256"></label>
              <label class="gpu-field">用途<input id="gpu-role_hint" maxlength="256" placeholder="训练 / 评测"></label>
              <label class="gpu-field">默认远端日志<input id="gpu-default_log_path" maxlength="1024" placeholder="/home/zhourui/run.log" spellcheck="false"></label>
              <label class="gpu-row gpu-span"><input id="gpu-banned" type="checkbox">封禁隔离</label>
              <label id="gpu-reason-field" class="gpu-field gpu-span" hidden>封禁原因<input id="gpu-ban_reason" maxlength="2048"></label>
              <label class="gpu-field gpu-span">备注<textarea id="gpu-notes" rows="2" maxlength="4096"></textarea></label>
            </div>
            <div class="gpu-row">
              <button id="gpu-save" type="submit" class="gpu-primary">保存节点</button>
              <button type="button" data-action="remove">移除节点</button>
              <button id="gpu-probe" type="button" data-action="probe">📡 现查 nvidia-smi</button>
            </div>
          </form>
          <div id="gpu-probe-output" class="gpu-stack" aria-live="polite"></div>
        </div>
      </div>
    </section>
    <section id="gpu-panel-preflight" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-preflight" tabindex="0" hidden>
      <div class="gpu-stack">
        <form id="gpu-preflight-form" class="gpu-box gpu-stack">
          <h3>启动前防封号体检与合规命令</h3>
          <p id="gpu-selection" class="gpu-muted"></p>
          <div class="gpu-fields">
            <label class="gpu-field">任务类型<select id="gpu-task"><option value="train">训练 train</option><option value="eval">评测 eval</option></select></label>
            <label class="gpu-field">其他节点已占用的 Fast GPU<input id="gpu-fast-count" type="number" min="0" step="1" value="0" required></label>
            <label class="gpu-field">任务所需显存（MiB，可选）<input id="gpu-vram" type="number" min="0" step="1"></label>
            <label class="gpu-field">自己在本节点上的 PID（可选，逗号分隔）<input id="gpu-own-pids" placeholder="1234, 5678" inputmode="numeric"></label>
            <label class="gpu-row gpu-span"><input id="gpu-coshare" type="checkbox">允许共用已占用 GPU（须保留 5 GiB 空闲显存）</label>
            <label class="gpu-field gpu-span">启动命令<input id="gpu-command" placeholder="python train.py --config experiment.json" maxlength="8192" required spellcheck="false"></label>
            <label class="gpu-field gpu-span">持久日志路径<input id="gpu-launch-path" placeholder="/home/zhourui/train.log" maxlength="1024" required spellcheck="false"></label>
          </div>
          <div><button id="gpu-check" type="submit" class="gpu-primary">运行防封号体检</button></div>
        </form>
        <div id="gpu-verdict" class="gpu-stack" aria-live="polite"></div>
      </div>
    </section>
    <section id="gpu-panel-logs" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-logs" tabindex="0" hidden>
      <div class="gpu-stack">
        <form id="gpu-log-form" class="gpu-box gpu-stack">
          <div class="gpu-fields">
            <label class="gpu-field">日志来源<select id="gpu-log-source"><option value="paste">粘贴日志</option><option value="remote">SSH 远端日志</option></select></label>
          </div>
          <label id="gpu-paste-fields" class="gpu-field">日志内容<textarea id="gpu-log-text" rows="6" placeholder="step=100 loss=0.421 val_loss=0.45" spellcheck="false"></textarea></label>
          <div id="gpu-remote-fields" class="gpu-fields" hidden>
            <label class="gpu-field">远端节点<select id="gpu-log-node"></select></label>
            <label class="gpu-field">读取尾部行数<input id="gpu-tail-lines" type="number" min="1" max="5000" step="1" value="300"></label>
            <label class="gpu-field gpu-span">远端日志路径<input id="gpu-remote-path" maxlength="1024" placeholder="/home/zhourui/train.log" spellcheck="false"></label>
            <label class="gpu-row gpu-span"><input id="gpu-log-live" type="checkbox">每 10 秒刷新远端曲线</label>
          </div>
          <div><button id="gpu-parse" type="submit" class="gpu-primary">解析日志</button></div>
        </form>
        <div id="gpu-log-output" class="gpu-stack" aria-live="polite"></div>
      </div>
    </section>`;

  const open = (trigger = document.activeElement) => {
    if (session) return session.ready;
    installStyles();
    const modal = document.createElement('dialog');
    modal.id = MODAL;
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'gpu-title');
    modal.innerHTML = markup;
    const find = id => modal.querySelector('#gpu-' + id);
    const on = (id, type, handler) => find(id).addEventListener(type, handler);
    const value = id => find(id).value;
    const checked = id => find(id).checked;
    const view = session = {};
    const requests = new Map();
    const tabs = ['nodes', 'preflight', 'logs'];
    const draftFields = ['alias', 'label', 'banned', 'ban_reason', 'notes', 'default_log_path', 'role_hint'];
    let nodes = [], saved = new Map(), activeNode = -1, loaded = false, dirty = false;
    let tab = 'nodes', composing = false, probe = null, selection = new Set(), liveTimer;
    let remoteLogLoaded = false;
    let launchCommand = '', copyVersion = 0;
    const current = () => nodes[activeNode];
    const writable = () => loaded && !requests.has('save');
    const savedNode = alias => saved.get(alias.toLowerCase());
    const blocked = node => Boolean(node?.banned || (node && savedNode(node.alias)?.banned));
    const canProbe = node => Boolean(writable() && node && savedNode(node.alias) && !blocked(node));
    const note = (id, text, error = false) => {
      find(id).textContent = text;
      find(id).dataset.error = String(error);
    };

    function cancel(key) {
      const pending = requests.get(key);
      requests.delete(key);
      pending?.abort();
    }

    function request(key, path, {method = 'GET', body, error, success, done}) {
      cancel(key);
      const controller = new AbortController();
      requests.set(key, controller);
      const fresh = () => session === view && requests.get(key) === controller && !controller.signal.aborted;
      return (async () => {
        try {
          const response = await fetch(API + path, {
            method, signal: controller.signal, credentials: 'same-origin', cache: 'no-store',
            ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}),
          });
          const payload = await response.json();
          if (!fresh()) return;
          if (!response.ok) {
            const detail = Array.isArray(payload.detail) ? payload.detail[0]?.msg : payload.detail;
            error(typeof detail === 'string' ? detail : `请求失败（${response.status}）`);
            return;
          }
          success(payload);
        } catch {
          if (fresh()) error('无法读取 GPU 集群接口，请稍后重试。');
        } finally {
          if (fresh()) {
            requests.delete(key);
            done?.();
          }
        }
      })();
    }

    function clearVerdict() {
      cancel('preflight');
      launchCommand = '';
      note('verdict', '');
    }

    function syncSelection() {
      find('check').disabled = !canProbe(current()) || !selection.size;
      note('selection', selection.size
        ? `${current().alias} · 已选 ${selection.size} 张：${[...selection].join('，')}`
        : '在「节点与实时卡态」现查并选择 GPU。');
    }

    function clearProbe() {
      cancel('probe');
      probe = null;
      selection = new Set();
      note('probe-output', '');
      clearVerdict();
      syncSelection();
    }

    function stopLive() {
      clearTimeout(liveTimer);
      liveTimer = undefined;
    }

    function clearLogs() {
      stopLive();
      cancel('logs');
      remoteLogLoaded = false;
      note('log-output', '');
    }

    function selectTab(next, focus = false) {
      tab = next;
      for (const name of tabs) {
        const button = find('tab-' + name);
        button.tabIndex = name === next ? 0 : -1;
        button.setAttribute('aria-selected', String(name === next));
        find('panel-' + name).hidden = name !== next;
      }
      if (focus) find('tab-' + next).focus();
      if (next !== 'logs') stopLive();
      else scheduleLive();
    }

    function renderNodeList() {
      find('node-list').innerHTML = nodes.map((node, index) => `
        <button type="button" data-action="select-node" data-index="${index}" aria-pressed="${index === activeNode}">
          ${escapeHtml(node.label || node.alias || '新节点')}
          ${blocked(node) ? '<span class="gpu-danger">· 封禁</span>' : ''}
        </button>`).join('');
    }

    function syncLogs() {
      const remote = value('log-source') === 'remote';
      find('remote-fields').hidden = !remote;
      find('paste-fields').hidden = remote;
      find('parse').textContent = remote ? '读取远端日志' : '解析日志';
      find('parse').disabled = remote && !find('log-node').value;
    }

    function renderLogNodes() {
      const select = find('log-node');
      const previous = select.value;
      const options = nodes.filter(node => savedNode(node.alias));
      select.innerHTML = '<option value="">选择节点</option>' + options.map(node => `
        <option value="${escapeHtml(node.alias)}"${blocked(node) ? ' disabled' : ''}>
          ${escapeHtml(node.label ? `${node.label} · ${node.alias}` : node.alias)}${blocked(node) ? ' · 封禁' : ''}
        </option>`).join('');
      select.value = options.some(node => node.alias === previous && !blocked(node)) ? previous : '';
      if (previous && !select.value && value('log-source') === 'remote') clearLogs();
      syncLogs();
    }

    function syncNodeEditor() {
      const node = current();
      find('add').disabled = !writable();
      find('node-form').hidden = !node;
      find('empty').hidden = Boolean(node) || !loaded;
      find('lockout').hidden = !blocked(node);
      find('reason-field').hidden = !node?.banned;
      find('probe').disabled = !canProbe(node);
      find('probe').title = blocked(node) ? '封禁期间禁止 SSH 探测' : canProbe(node) ? '' : '请先保存节点';
      find('save').disabled = !writable() || !dirty;
      find('save-empty').hidden = Boolean(node) || !dirty;
      find('save-empty').disabled = !writable();
      for (const field of draftFields) find(field).disabled = !writable();
      syncSelection();
    }

    function showNode(index, focus = false) {
      activeNode = index;
      clearProbe();
      const node = current();
      for (const field of draftFields) {
        if (field === 'banned') find(field).checked = node?.banned ?? false;
        else find(field).value = node?.[field] ?? '';
      }
      find('launch-path').value = node?.default_log_path ?? '';
      find('own-pids').value = '';
      renderNodeList();
      syncNodeEditor();
      if (focus) find('node-list').querySelectorAll('button')[index]?.focus();
    }

    function adoptNodes(next, alias) {
      nodes = next;
      saved = new Map(nodes.map(node => [node.alias.toLowerCase(), {...node}]));
      loaded = true;
      dirty = false;
      const index = nodes.findIndex(node => node.alias === alias);
      showNode(index < 0 && nodes.length ? 0 : index);
      renderLogNodes();
    }

    function loadNodes() {
      find('reload').hidden = true;
      note('node-note', '正在读取节点…');
      syncNodeEditor();
      return request('load', '/nodes', {
        success(payload) {
          adoptNodes(payload.nodes);
          note('node-note', '');
        },
        error(message) {
          find('reload').hidden = false;
          note('node-note', message, true);
        },
      });
    }

    function saveNodes(event) {
      event?.preventDefault();
      if (!writable() || !dirty) return;
      const aliases = nodes.map(node => node.alias.toLowerCase());
      if (nodes.some(node => !ALIAS.test(node.alias)) || new Set(aliases).size !== aliases.length) {
        note('node-note', '请填写有效且不重复的 SSH 别名。', true);
        find('alias').focus();
        return;
      }
      const alias = current()?.alias;
      note('node-note', '正在保存节点…');
      const pending = request('save', '/nodes', {
        method: 'PUT', body: {nodes},
        success(payload) {
          adoptNodes(payload.nodes, alias);
          note('node-note', '节点已保存。');
        },
        error: message => note('node-note', message, true),
        done: syncNodeEditor,
      });
      syncNodeEditor();
      return pending;
    }

    function editNode(field) {
      if (!current() || !writable()) return;
      current()[field] = field === 'banned' ? checked(field) : value(field);
      dirty = true;
      note('node-note', '有未保存的节点更改。');
      if (field === 'alias' || field === 'banned') clearProbe();
      if (field === 'alias' || field === 'label' || field === 'banned') renderNodeList();
      if (field === 'alias' || field === 'label' || field === 'banned') renderLogNodes();
      syncNodeEditor();
    }

    function renderProbe(data) {
      const {gpus, apps, half_quota_limit: limit, free_gpus: free} = data;
      const alerts = data.zero_util_alerts ?? evaluateLocalAlerts(gpus, apps);
      const cards = gpus.map((gpu, index) => {
        const total = gpu.memory_total_mib, used = gpu.memory_used_mib;
        const vram = Number.isFinite(used) && Number.isFinite(total) && total > 0
          ? `<progress value="${Math.min(total, Math.max(0, used))}" max="${total}" aria-label="显存占用"></progress>` : '';
        return `<article class="gpu-card gpu-stack">
          <div class="gpu-row gpu-between"><h3>${escapeHtml(gpu.name)}</h3><span class="gpu-pill">${gpu.is_fast ? 'Fast' : 'Slow'}</span></div>
          ${vram}
          <p class="gpu-muted">${escapeHtml(used ?? '—')} / ${escapeHtml(total ?? '—')} MiB · 利用率 ${escapeHtml(gpu.utilization_gpu ?? '—')}% · ${escapeHtml(gpu.temperature_gpu ?? '—')} °C</p>
          <code>${escapeHtml(gpu.uuid)}</code>
          <div class="gpu-row gpu-between">
            <label class="gpu-row"><input type="checkbox" data-gpu-index="${index}"${UUID.test(gpu.uuid) ? '' : ' disabled'}>选择 GPU ${escapeHtml(gpu.index ?? index)}</label>
            <button type="button" data-action="copy-uuid" data-index="${index}">复制 UUID</button>
          </div>
        </article>`;
      }).join('');
      find('probe-output').innerHTML = `
        ${alerts.length ? `<div class="gpu-banner gpu-danger" role="alert"><strong>🚨 占显存 0% 利用率封号告警</strong>
          ${alerts.map(alert => `<p>${escapeHtml(alert.message)}</p>`).join('')}</div>` : ''}
        <p class="gpu-muted">${gpus.length} 张 GPU · ${free.length} 张空闲 · 本节点占用上限 ${escapeHtml(limit)} 张</p>
        <div class="gpu-grid">${cards}</div>`;
      find('probe-output').dataset.error = 'false';
    }

    function fetchProbe() {
      const node = current();
      if (!canProbe(node)) return;
      clearProbe();
      note('probe-output', '正在读取 nvidia-smi…');
      return request('probe', '/nodes/' + encodeURIComponent(node.alias) + '/probe', {
        method: 'POST',
        success(data) {
          probe = data;
          renderProbe(data);
        },
        error: message => note('probe-output', message, true),
      });
    }

    function renderVerdict(data) {
      launchCommand = data.allowed && typeof data.launch_command === 'string' ? data.launch_command : '';
      const alerts = data.zero_util_alerts ?? [];
      find('verdict').innerHTML = `<div class="gpu-box gpu-stack">
        <strong class="${data.allowed ? 'gpu-pass' : 'gpu-danger'}">${data.allowed ? 'PASS · 通过' : 'BLOCK · 已阻止'}</strong>
        ${data.violations.map(item => `<p class="gpu-banner ${item.severity === 'warn' ? 'gpu-warn' : 'gpu-danger'}">
          ${escapeHtml(item.code)} · ${escapeHtml(item.message)}</p>`).join('')}
        ${alerts.length ? `<div class="gpu-banner gpu-danger" role="alert"><strong>🚨 节点空转告警</strong>
          ${alerts.map(alert => `<p>${escapeHtml(alert.message)}</p>`).join('')}</div>` : ''}
        ${launchCommand ? `<pre>${escapeHtml(launchCommand)}</pre><div>
          <button type="button" data-action="copy-launch">复制启动命令</button></div>` : ''}
      </div>`;
      find('verdict').dataset.error = 'false';
    }

    function preflight(event) {
      event.preventDefault();
      if (!probe || !selection.size || !canProbe(current())) return;
      clearVerdict();
      const own = value('own-pids').trim();
      const pids = own ? own.split(/[,，\s]+/).map(Number) : [];
      if (pids.some(pid => !Number.isSafeInteger(pid) || pid < 1)) {
        note('verdict', 'PID 须为正整数，请用逗号分隔。', true);
        return;
      }
      note('verdict', '正在运行防封号体检…');
      return request('preflight', '/preflight', {
        method: 'POST',
        body: {
          node_alias: current().alias, gpus: probe.gpus, apps: probe.apps, selected_uuids: [...selection],
          task_type: value('task'), cluster_active_fast_gpus: Number(value('fast-count')), my_pids: pids,
          allow_coshare: checked('coshare'), requested_vram_mib: value('vram') === '' ? null : Number(value('vram')),
          command: value('command'), log_path: value('launch-path'), banned: blocked(current()),
        },
        success: renderVerdict,
        error: message => note('verdict', message, true),
      });
    }

    function renderLogs(data) {
      const charts = data.series.map(metric => `<article class="gpu-card gpu-stack">
        <h3>${escapeHtml(metric.name)}</h3><div class="gpu-chart">${renderSparklineSvg(metric)}</div>
        <div class="gpu-row gpu-muted">
          <span class="gpu-pill">最小 ${formatMetric(metric.min)}</span>
          <span class="gpu-pill">最大 ${formatMetric(metric.max)}</span>
          <span class="gpu-pill">最新 ${formatMetric(metric.latest)}</span>
        </div></article>`).join('');
      find('log-output').innerHTML = `
        ${data.alerts.length ? `<div class="gpu-banners" role="alert">
          ${data.alerts.map(alert => `<div class="gpu-banner gpu-danger">${escapeHtml(alert)}</div>`).join('')}</div>` : ''}
        <p class="gpu-muted">${escapeHtml(data.line_count)} 行 · ${data.series.length ? `${data.series.length} 项指标` : '未找到可绘制的指标'}
          ${data.truncated ? ' · 已截取日志末尾' : ''}</p>
        <div class="gpu-grid">${charts}</div>
        ${data.tail_excerpt ? `<details><summary>日志片段</summary><pre>${escapeHtml(data.tail_excerpt)}</pre></details>` : ''}`;
      find('log-output').dataset.error = 'false';
    }

    function scheduleLive() {
      if (liveTimer !== undefined || requests.has('logs')) return;
      if (remoteLogLoaded && tab === 'logs' && value('log-source') === 'remote'
          && checked('log-live') && value('log-node')) {
        liveTimer = setTimeout(() => {
          liveTimer = undefined;
          return parseLogs(null, true);
        }, 10000);
      }
    }

    function parseLogs(event, live = false) {
      event?.preventDefault();
      if (live && requests.has('logs')) return;
      stopLive();
      const remote = value('log-source') === 'remote';
      const alias = value('log-node');
      if (remote && (!alias || blocked(nodes.find(node => node.alias === alias)))) return;
      const formBody = remote
        ? {node_alias: alias, remote_path: value('remote-path'), tail_lines: Number(value('tail-lines'))}
        : {log_text: value('log-text')};
      if (!live) note('log-output', remote ? '正在读取远端日志…' : '正在解析日志…');
      return request('logs', '/logs/parse', {
        method: 'POST', body: formBody,
        success(data) {
          renderLogs(data);
          remoteLogLoaded = remote;
        },
        error(message) {
          remoteLogLoaded = false;
          note('log-output', message, true);
        },
        done: scheduleLive,
      });
    }

    async function copy(text, button) {
      if (!text) return;
      const token = ++copyVersion;
      let copied = false;
      try {
        await window.navigator.clipboard.writeText(text);
        copied = true;
      } catch {
        if (session !== view || token !== copyVersion || !button.isConnected) return;
        const input = document.createElement('textarea');
        input.value = text;
        input.style.position = 'fixed';
        input.style.opacity = '0';
        modal.appendChild(input);
        try {
          input.select();
          copied = Boolean(document.execCommand?.('copy'));
        } catch {
          copied = false;
        } finally {
          input.remove();
          button.focus();
        }
      }
      if (session === view && token === copyVersion && button.isConnected) {
        button.textContent = copied ? '已复制' : '复制失败，请手动选择文本';
      }
    }

    function close() {
      if (session !== view) return;
      session = null;
      stopLive();
      for (const key of requests.keys()) cancel(key);
      if (modal.open && typeof modal.close === 'function') modal.close();
      modal.remove();
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
    }

    view.close = close;
    modal.addEventListener('compositionstart', () => { composing = true; });
    modal.addEventListener('compositionend', () => { composing = false; });
    modal.addEventListener('cancel', event => {
      event.preventDefault();
      if (!composing) close();
    });
    modal.addEventListener('close', close);
    modal.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault();
        if (!composing && !event.isComposing && event.keyCode !== 229) close();
        return;
      }
      const index = tabs.indexOf(event.target.dataset.tab);
      if (index < 0) return;
      const adjacent = {ArrowLeft: (index + 2) % 3, ArrowRight: (index + 1) % 3, Home: 0, End: 2};
      if (!Object.hasOwn(adjacent, event.key)) return;
      event.preventDefault();
      selectTab(tabs[adjacent[event.key]], true);
    });
    modal.addEventListener('click', event => {
      const tabButton = event.target.closest('[data-tab]');
      if (tabButton) return selectTab(tabButton.dataset.tab, true);
      const button = event.target.closest('[data-action]');
      if (!button) return;
      const index = Number(button.dataset.index);
      switch (button.dataset.action) {
        case 'close': return close();
        case 'reload': return loadNodes();
        case 'save-empty': return saveNodes();
        case 'select-node': if (index !== activeNode) showNode(index, true); break;
        case 'add':
          if (!writable()) return;
          nodes.push(emptyNode());
          dirty = true;
          showNode(nodes.length - 1);
          note('node-note', '有未保存的节点更改。');
          find('alias').focus();
          break;
        case 'remove':
          if (!writable() || !current()) return;
          nodes.splice(activeNode, 1);
          dirty = true;
          showNode(Math.min(activeNode, nodes.length - 1));
          renderLogNodes();
          note('node-note', '节点将在保存后移除。');
          break;
        case 'probe': return fetchProbe();
        case 'copy-uuid': return copy(probe?.gpus[index]?.uuid, button);
        case 'copy-launch': return copy(launchCommand, button);
      }
    });
    for (const field of draftFields) on(field, field === 'banned' ? 'change' : 'input', () => editNode(field));
    on('node-form', 'submit', saveNodes);
    on('probe-output', 'change', event => {
      const idx = event.target.dataset.gpuIndex;
      const uuid = idx === undefined ? '' : probe?.gpus[Number(idx)]?.uuid;
      if (!uuid || !UUID.test(uuid)) return;
      if (event.target.checked) selection.add(uuid);
      else selection.delete(uuid);
      clearVerdict();
      syncSelection();
    });
    on('preflight-form', 'input', clearVerdict);
    on('preflight-form', 'change', clearVerdict);
    on('preflight-form', 'submit', preflight);
    on('log-form', 'submit', parseLogs);
    on('log-source', 'change', () => { clearLogs(); syncLogs(); });
    on('log-node', 'change', () => {
      clearLogs();
      const node = nodes.find(entry => entry.alias === value('log-node'));
      find('remote-path').value = node?.default_log_path ?? '';
      syncLogs();
    });
    for (const input of ['log-text', 'remote-path', 'tail-lines']) on(input, 'input', clearLogs);
    on('log-live', 'change', () => {
      if (!checked('log-live')) stopLive();
      else scheduleLive();
    });

    document.body.appendChild(modal);
    if (typeof modal.showModal === 'function') modal.showModal();
    else modal.setAttribute('open', '');
    find('close').focus();
    renderLogNodes();
    view.ready = loadNodes();
    return view.ready;
  };

  window.GpuClusterPanel = {
    open, close: () => session?.close(), isOpen: () => session !== null, renderSparklineSvg, evaluateLocalAlerts,
  };
})();
