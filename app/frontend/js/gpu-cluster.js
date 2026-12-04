(() => {
  'use strict';

  const API = '/api/gpu-cluster';
  const STUDIO_ID = 'gpu';
  const MODAL = 'ra-gpu-cluster-modal';
  const STYLES = 'ra-gpu-styles';
  const ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const MAX_NODES = 256;
  const MAX_OVERVIEW_NODES = 32;
  const UUID = /^GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
  const emptyNode = () => ({
    alias: '', label: '', banned: false, ban_reason: '', notes: '', default_log_path: '', role_hint: '',
  });
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const formatMetric = value => Number.isFinite(value) ? String(Number(value.toPrecision(5))) : '—';
  const formatGiBValue = gib => Number.isFinite(gib) ? gib.toFixed(1) : '—';
  const formatGiB = mib => Number.isFinite(mib) ? formatGiBValue(mib / 1024) : '—';
  const formatPercent = value => Number.isFinite(value) ? `${formatMetric(value)}%` : '—';
  const isOtherIdleAlert = alert => alert.involves_own === false && alert.owner_unknown === false;
  const countsTowardIdleBadge = alert => alert.involves_own !== false || alert.owner_unknown === true;
  let session = null;
  let registeredNodes = null;
  let nodeListRevision = 0;
  let pendingNodeSave = null;
  let topbarNodesRequested = false;
  const idleNodes = new Set();
  const freeCardsByNode = new Map();

  function paintShellBadges() {
    const topbar = document.getElementById('shell-gpu-pill');
    const sidebar = document.getElementById('nav-studio-gpu');
    const warning = idleNodes.size > 0;
    const count = registeredNodes?.size;
    const freeCards = Array.from(freeCardsByNode.values()).reduce((total, cards) => total + cards, 0);
    const status = count === undefined ? '' : `已登记 ${count} 个节点`;
    const label = ['服务器 GPU', status, warning ? '有空转封号告警' : ''].filter(Boolean).join('，');
    for (const [button, badge] of [[topbar, topbar?.querySelector('.shell-gpu-badge')],
      [sidebar, document.getElementById('nav-gpu-badge')]]) {
      if (!button || !badge) continue;
      const showFreeCards = !topbar && freeCardsByNode.size > 0;
      const badgeLabel = showFreeCards ? label + '，已探查节点空闲 ' + freeCards + ' 张卡' : label;
      button.setAttribute('aria-label', badgeLabel);
      badge.hidden = count === undefined && !warning;
      badge.dataset.alert = String(warning);
      badge.textContent = warning ? '' : showFreeCards ? freeCards + ' 空闲' : String(count ?? '');
      badge.title = badgeLabel;
    }
  }

  function syncRegisteredNodes(nodes) {
    if (!Array.isArray(nodes)) return;
    ++nodeListRevision;
    registeredNodes = new Map(nodes.map(node => [node.alias.toLowerCase(), Boolean(node.banned)]));
    for (const key of idleNodes) {
      if (registeredNodes.get(key) !== false) idleNodes.delete(key);
    }
    for (const key of freeCardsByNode.keys()) {
      if (registeredNodes.get(key) !== false) freeCardsByNode.delete(key);
    }
    paintShellBadges();
  }

  async function refreshShellNodes() {
    const revision = ++nodeListRevision;
    try {
      const response = await fetch(API + '/nodes', {method: 'GET', credentials: 'same-origin', cache: 'no-store'});
      if (!response.ok) return;
      const {nodes} = await response.json();
      // 期间如收到面板登记或更新的读取请求，以更新的状态为准。
      if (revision === nodeListRevision) syncRegisteredNodes(nodes);
    } catch {
      // 保留现有徽标，面板仍可重新读取本地登记。
    }
  }

  function mountTopbar() {
    const tabbar = document.getElementById('tabbar');
    if (!tabbar) {
      const nav = document.getElementById('nav-studio-gpu');
      if (!nav || !document.getElementById('nav-gpu-badge')) return null;
      initializeShellBadges();
      return nav;
    }
    const mounted = document.getElementById('shell-gpu-pill');
    if (mounted) return mounted;
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'shell-gpu-pill';
    button.className = 'shell-gpu-pill';
    button.title = '打开实验室 GPU 集群与防封号面板';
    if (!window.StudioHost?.canEmbed?.()) button.setAttribute('aria-haspopup', 'dialog');
    button.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="6" rx="2"/>
      <rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01M11 7h6M11 17h6"/></svg>
      <span>GPU</span><span class="shell-gpu-badge" aria-hidden="true" hidden></span>`;
    button.addEventListener('click', () => open({trigger: button, initialTab: 'auto'}));
    const spacer = tabbar.querySelector('.tabbar-spacer');
    tabbar.insertBefore(button, spacer?.nextSibling ?? tabbar.querySelector('#act-chat'));
    initializeShellBadges();
    return button;
  }

  function initializeShellBadges() {
    paintShellBadges();
    if (!topbarNodesRequested && registeredNodes === null) {
      topbarNodesRequested = true;
      // 首屏只读本地登记。任何远端探查均由面板内的操作触发。
      void refreshShellNodes();
    }
  }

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

  function renderOtherIdleAlerts(alerts, renderAlert) {
    if (!alerts.length) return '';
    return `<details class="gpu-banner gpu-warn">
      <summary>他人任务空转参考（${alerts.length} 条，点击展开）</summary>
      ${alerts.map(renderAlert).join('')}
    </details>`;
  }

  function csvCell(value) {
    const text = String(value ?? '');
    return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
  }

  function seriesToCsv(series = []) {
    const lines = ['step,metric,value'];
    for (const metric of Array.isArray(series) ? series : []) {
      const name = String(metric?.name ?? '').trim() || 'metric';
      for (const point of Array.isArray(metric?.points) ? metric.points : []) {
        if (!Number.isFinite(point?.step) || !Number.isFinite(point?.value)) continue;
        lines.push(`${point.step},${csvCell(name)},${point.value}`);
      }
    }
    return lines.length > 1 ? lines.join('\n') : '';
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

  function renderProgress(value, max, label, high = false) {
    if (!Number.isFinite(value) || !Number.isFinite(max) || max <= 0) return '';
    return `<progress value="${Math.min(max, Math.max(0, value))}" max="${max}" aria-label="${escapeHtml(label)}"${high ? ' class="gpu-progress-high"' : ''}></progress>`;
  }

  function renderHostMetrics(hostMetrics, compact) {
    const {memory, cpu, disks = [], disks_unavailable: disksUnavailable} = hostMetrics ?? {};
    if (!memory && !cpu && !disks.length && !disksUnavailable) return '';
    const memoryKnown = memory?.used_mib != null;
    const memoryHigh = memoryKnown && memory.high_usage;
    const heading = label => compact ? `<strong>${label}</strong>` : `<h3>${label}</h3>`;
    const resourceClass = (warning = false) => `${compact ? 'gpu-host-item' : 'gpu-card gpu-stack gpu-host-item'}${warning ? ' gpu-danger' : ''}`;
    return `<section class="${compact ? 'gpu-host-strip' : 'gpu-grid'}" aria-label="主机资源">
      ${memory ? `<div class="${resourceClass(memoryHigh)}">
        ${heading('🧠 内存')}
        <span>${memoryKnown ? formatGiB(memory.used_mib) : '未知'} / ${formatGiB(memory.total_mib)} GiB${memoryKnown ? ` (${formatPercent(memory.used_percent)})` : ''}${memoryHigh ? ' · 高占用' : ''}</span>
        ${compact ? '' : renderProgress(memory.used_mib, memory.total_mib, '内存占用', memoryHigh)}
        ${!compact && memory.swap_used_mib > 0 ? `<span class="gpu-muted">Swap ${formatGiB(memory.swap_used_mib)} / ${formatGiB(memory.swap_total_mib)} GiB</span>` : ''}
      </div>` : ''}
      ${cpu ? `<div class="${resourceClass(cpu.high_load)}">
        ${heading('⚙️ CPU 负载')}
        <span>${formatMetric(cpu.load_1m)} / ${formatMetric(cpu.cores)} 核${cpu.high_load ? ' · 高负载' : ''}</span>
        ${compact ? '' : `<span class="gpu-muted">1m ${formatMetric(cpu.load_1m)} · 5m ${formatMetric(cpu.load_5m)} · 15m ${formatMetric(cpu.load_15m)}</span>`}
      </div>` : ''}
      ${disks.length || disksUnavailable ? `<div class="${resourceClass()}">
        ${heading('💾 硬盘')}
        ${disksUnavailable && !disks.length ? '<span class="gpu-muted">探测超时（已保留 GPU / 内存 / CPU）</span>' : ''}
        ${disks.map(disk => `<div class="${compact ? 'gpu-host-item' : 'gpu-gauges'}${disk.high_usage ? ' gpu-danger' : ''}">
          <span><code>${escapeHtml(disk.mount)}</code>${compact
            ? ` ${formatPercent(disk.used_percent)} (剩 ${formatGiBValue(disk.avail_gib)} GiB)`
            : ` · ${formatGiBValue(disk.used_gib)} / ${formatGiBValue(disk.total_gib)} GiB (剩余 ${formatGiBValue(disk.avail_gib)} GiB · ${formatPercent(disk.used_percent)})`}${disk.high_usage ? ' · 高占用' : ''}</span>
          ${compact ? '' : renderProgress(disk.used_percent, 100, `${disk.mount} 硬盘占用`, disk.high_usage)}
        </div>`).join('')}
      </div>` : ''}
    </section>`;
  }

  function renderGpuCards(data, compact, alerts = data.zero_util_alerts ?? evaluateLocalAlerts(data.gpus, data.apps)) {
    const ownPids = new Set(data.own_pids);
    const unknownPids = new Set(data.unknown_owner_pids);
    const ownUuids = new Set(data.own_gpu_uuids?.map(uuid => uuid.toLowerCase()));
    const freeUuids = new Set(data.free_gpus.map(gpu => gpu.uuid.toLowerCase()));
    const alertsByGpu = new Map(alerts.map(alert => [alert.gpu_uuid.toLowerCase(), alert]));
    const appsByGpu = new Map();
    for (const app of data.apps ?? []) {
      const key = app.gpu_uuid.toLowerCase();
      if (!appsByGpu.has(key)) appsByGpu.set(key, []);
      appsByGpu.get(key).push({...app, isOwn: app.is_own ?? ownPids.has(app.pid), ownerUnknown: unknownPids.has(app.pid)});
    }
    const cards = data.gpus.map((gpu, index) => {
      const key = gpu.uuid.toLowerCase();
      const apps = appsByGpu.get(key) ?? [];
      const alert = alertsByGpu.get(key);
      const total = gpu.memory_total_mib, used = gpu.memory_used_mib;
      const vramPercent = Number.isFinite(used) && Number.isFinite(total) && total > 0
        ? Math.min(100, Math.max(0, Math.round(100 * used / total))) : null;
      let status = '卡态未知', tone = '';
      if (alert) {
        [status, tone] = isOtherIdleAlert(alert) ? ['他人任务空转', 'gpu-warn'] : ['🚨 空转告警', 'gpu-danger'];
      } else if (ownUuids.has(key) || apps.some(app => app.isOwn)) {
        status = '我的任务'; tone = 'gpu-pass';
      } else if (apps.some(app => !app.ownerUnknown)) {
        status = '他人占用'; tone = 'gpu-warn';
      } else if (apps.length || (Number.isFinite(used) && !freeUuids.has(key))) {
        status = '占用归属未知'; tone = 'gpu-warn';
      } else if (freeUuids.has(key)) {
        status = '空闲'; tone = 'gpu-pass';
      }
      const identity = `<div class="gpu-row">
        <strong>GPU ${escapeHtml(gpu.index ?? index)} · ${escapeHtml(gpu.name)}</strong>
        <span class="gpu-pill">${gpu.is_fast ? 'Fast' : 'Slow'}</span>
        <span class="gpu-pill ${tone}">${status}</span>
      </div>`;
      const gauges = `<div class="gpu-gauges">
        <span>显存 ${formatGiB(used)} / ${formatGiB(total)} GiB (${formatPercent(vramPercent)})</span>
        ${renderProgress(used, total, '显存占用')}
      </div>
      <div class="gpu-gauges">
        <span>利用率 ${formatPercent(gpu.utilization_gpu)}</span>
        ${renderProgress(gpu.utilization_gpu, 100, 'GPU 利用率')}
      </div>
      <span>温度 ${formatMetric(gpu.temperature_gpu)} °C</span>`;
      const processes = apps.length ? `<ul class="gpu-processes" aria-label="计算进程">${apps.map(app => {
        const username = app.owner_user ? `(${escapeHtml(app.owner_user)})` : '';
        const owner = app.isOwn ? '[我]' : `${app.ownerUnknown ? '归属未知' : '他人'}${username}`;
        const processName = (app.process_name ?? '').split(/[/\\]/).map(part => part.trim()).filter(Boolean).at(-1);
        return `<li><strong>${owner}</strong> · PID ${escapeHtml(app.pid)} · ${escapeHtml(processName || '—')}
          · ${formatMetric(app.used_memory_mib)} MiB</li>`;
      }).join('')}</ul>` : '<p class="gpu-muted">当前无计算进程</p>';
      if (compact) return `<li class="gpu-overview-gpu">${identity}${gauges}${processes}</li>`;
      return `<article class="gpu-card gpu-stack">
        ${identity}${gauges}${processes}
        <code>${escapeHtml(gpu.uuid)}</code>
        <div class="gpu-row gpu-between">
          <label class="gpu-row"><input type="checkbox" data-gpu-index="${index}"${UUID.test(gpu.uuid) ? '' : ' disabled'}>选择 GPU ${escapeHtml(gpu.index ?? index)}</label>
          <button type="button" data-action="copy-uuid" data-index="${index}">复制 UUID</button>
        </div>
      </article>`;
    }).join('');
    if (!cards) return '<p class="gpu-muted">未发现 GPU</p>';
    return compact ? `<ul class="gpu-overview-gpus" aria-label="逐卡明细">${cards}</ul>` : `<div class="gpu-grid">${cards}</div>`;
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
      #ra-gpu-cluster-modal .gpu-ssh-import {margin-bottom:16px;}
      #ra-gpu-cluster-modal .gpu-ssh-list {display:grid; max-height:260px; overflow:auto;
        border:1px solid var(--border); border-radius:7px;}
      #ra-gpu-cluster-modal .gpu-ssh-list:empty {display:none;}
      #ra-gpu-cluster-modal .gpu-ssh-candidate {padding:8px 10px; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-ssh-candidate + .gpu-ssh-candidate {border-top:1px solid var(--border);}
      #ra-gpu-cluster-modal .gpu-ssh-candidate p {margin-top:4px;}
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
      #ra-gpu-cluster-modal .gpu-overview-choices {max-height:210px; overflow:auto; padding:4px;}
      #ra-gpu-cluster-modal .gpu-overview-choice {min-height:28px; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-overview-alert {background:var(--bg-elevated);
        background:color-mix(in srgb, var(--error) 9%, var(--bg-elevated));}
      #ra-gpu-cluster-modal .gpu-pill {display:inline-block; padding:1px 6px; border:1px solid var(--border-strong);
        border-radius:20px; font-size:11px; white-space:nowrap;}
      #ra-gpu-cluster-modal .gpu-card progress {width:100%; height:7px; margin:0; accent-color:var(--info);}
      #ra-gpu-cluster-modal .gpu-card .gpu-progress-high {accent-color:var(--error);}
      #ra-gpu-cluster-modal .gpu-host-item, #ra-gpu-cluster-modal .gpu-overview-gpu {overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-host-strip {display:flex; flex-wrap:wrap; gap:5px 16px; font-size:12px;
        padding:8px; border:1px solid var(--border); border-radius:6px;}
      #ra-gpu-cluster-modal .gpu-host-strip .gpu-host-item {display:inline-flex; flex-wrap:wrap; gap:4px 8px;}
      #ra-gpu-cluster-modal .gpu-gauges {display:grid; gap:4px; align-content:start;}
      #ra-gpu-cluster-modal :is(.gpu-processes,.gpu-overview-gpus) {padding:0; list-style:none;}
      #ra-gpu-cluster-modal .gpu-processes {display:grid; gap:4px; font-size:12px; overflow-wrap:anywhere;}
      #ra-gpu-cluster-modal .gpu-overview-gpu {display:grid; align-items:center; gap:6px 12px; padding:8px 0;
        grid-template-columns:minmax(160px,1.6fr) minmax(125px,1fr) minmax(75px,.65fr) auto minmax(145px,1.3fr);
        border-top:1px solid var(--border); font-size:12px;}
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
      #ra-gpu-cluster-modal #gpu-watchdog-form {margin-top:10px;}
      #ra-gpu-cluster-modal #gpu-watchdog-fields {min-width:0; border:0; margin:0; padding:0;}
      @media (max-width:670px) {
        #ra-gpu-cluster-modal .gpu-node-layout, #ra-gpu-cluster-modal .gpu-fields {grid-template-columns:minmax(0,1fr);}
        #ra-gpu-cluster-modal .gpu-panel {padding:12px;}
      }
      @container studio-canvas (max-width:670px) {
        #ra-gpu-cluster-modal .gpu-node-layout, #ra-gpu-cluster-modal .gpu-fields {grid-template-columns:minmax(0,1fr);}
        #ra-gpu-cluster-modal .gpu-panel {padding:12px;}
      }
      @media (max-width:780px) {
        #ra-gpu-cluster-modal .gpu-overview-gpu {grid-template-columns:repeat(2,minmax(0,1fr));}
        #ra-gpu-cluster-modal .gpu-overview-gpu > :first-child, #ra-gpu-cluster-modal .gpu-overview-gpu > :last-child {grid-column:1/-1;}
      }
      @container studio-canvas (max-width:780px) {
        #ra-gpu-cluster-modal .gpu-overview-gpu {grid-template-columns:repeat(2,minmax(0,1fr));}
        #ra-gpu-cluster-modal .gpu-overview-gpu > :first-child, #ra-gpu-cluster-modal .gpu-overview-gpu > :last-child {grid-column:1/-1;}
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
      <button type="button" id="gpu-tab-overview" role="tab" aria-selected="false" aria-controls="gpu-panel-overview" tabindex="-1" data-tab="overview">📊 多节点总览</button>
    </div>
    <section id="gpu-panel-nodes" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-nodes" tabindex="0">
      <section id="gpu-ssh-import-panel" class="gpu-box gpu-stack gpu-ssh-import" aria-labelledby="gpu-ssh-title" hidden>
        <h3 id="gpu-ssh-title">从本机 SSH 配置导入</h3>
        <div id="gpu-ssh-consent" class="gpu-stack">
          <ul class="gpu-muted">
            <li>只读解析 <code>~/.ssh/config</code> 及同目录内的 <code>Include</code> 文件，展示 Host 别名、主机、端口、用户名和跳板机。</li>
            <li>不读取私钥，不发起任何 SSH 网络连接。</li>
            <li>默认过滤通配符与 Git 托管域名，保留已有节点的备注与封禁状态。</li>
          </ul>
          <div class="gpu-row">
            <button id="gpu-ssh-authorize" type="button" class="gpu-primary" data-action="ssh-authorize">授权并读取本机 SSH 配置</button>
            <button type="button" data-action="ssh-cancel">取消</button>
          </div>
        </div>
        <div id="gpu-ssh-review" class="gpu-stack" hidden>
          <p id="gpu-ssh-summary" class="gpu-muted" aria-live="polite"></p>
          <label class="gpu-field">筛选节点<input id="gpu-ssh-filter" type="search" placeholder="别名、主机或用户名" spellcheck="false"></label>
          <div class="gpu-row gpu-between">
            <label class="gpu-row"><input id="gpu-ssh-git" type="checkbox">显示已过滤的 Git 域名</label>
            <div class="gpu-row">
              <button id="gpu-ssh-select-all" type="button" data-action="ssh-select-all">全选新节点</button>
              <button id="gpu-ssh-clear" type="button" data-action="ssh-clear">清空选择</button>
            </div>
          </div>
          <div id="gpu-ssh-candidates" class="gpu-ssh-list"></div>
          <p id="gpu-ssh-no-matches" class="gpu-muted" hidden>没有与筛选条件匹配的节点。</p>
          <div class="gpu-row">
            <button id="gpu-ssh-save" type="button" class="gpu-primary" data-action="ssh-save">导入所选（0 台）并保存</button>
            <button id="gpu-ssh-reread" type="button" data-action="ssh-reread">重新读取</button>
            <button id="gpu-ssh-collapse" type="button" data-action="ssh-cancel">收起</button>
          </div>
        </div>
        <p id="gpu-ssh-note" class="gpu-muted gpu-note" role="status"></p>
      </section>
      <div class="gpu-node-layout">
        <aside class="gpu-sidebar gpu-stack" aria-label="SSH 节点列表">
          <button id="gpu-add" type="button" data-action="add">+ 添加节点</button>
          <button id="gpu-ssh-import" type="button" data-action="ssh-import" aria-controls="gpu-ssh-import-panel" aria-expanded="false" disabled>📥 从本机 SSH 导入</button>
          <div id="gpu-node-list" class="gpu-node-list"></div>
          <button id="gpu-save-empty" type="button" data-action="save-empty" hidden>保存节点列表</button>
          <button id="gpu-reload" type="button" data-action="reload" hidden>重新读取节点</button>
          <p id="gpu-node-note" class="gpu-muted gpu-note" role="status"></p>
          <details id="gpu-node-draft" hidden>
            <summary>查看待手工合并的草稿</summary>
            <pre id="gpu-node-draft-text"></pre>
          </details>
        </aside>
        <div class="gpu-stack">
          <p id="gpu-empty" class="gpu-muted">可手动添加 SSH 节点别名，或授权从本机 <code>~/.ssh/config</code> 导入，再现查 GPU 状态。</p>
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
              <button id="gpu-probe" type="button" data-action="probe">📡 现查主机与 GPU</button>
            </div>
          </form>
          <p id="gpu-probe-note" class="gpu-muted gpu-note" role="status"></p>
          <div id="gpu-probe-output" class="gpu-stack" aria-live="polite"></div>
        </div>
      </div>
    </section>
    <section id="gpu-panel-preflight" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-preflight" tabindex="0" hidden>
      <div class="gpu-stack">
        <form id="gpu-preflight-form" class="gpu-box gpu-stack">
          <h3>启动前防封号体检与合规命令</h3>
          <p id="gpu-selection" class="gpu-muted"></p>
          <p id="gpu-preflight-overview-note" class="gpu-banner gpu-warn gpu-note" role="status"></p>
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
    </section>
    <section id="gpu-panel-overview" class="gpu-panel" role="tabpanel" aria-labelledby="gpu-tab-overview" tabindex="0" hidden>
      <div class="gpu-stack">
        <section class="gpu-box gpu-stack" aria-labelledby="gpu-overview-title">
          <div class="gpu-row gpu-between">
            <h3 id="gpu-overview-title">选择已登记节点</h3>
            <div class="gpu-row">
              <button id="gpu-overview-select-all" type="button" data-action="overview-select-all" disabled>全选可用节点</button>
              <button id="gpu-overview-clear" type="button" data-action="overview-clear" disabled>清空选择</button>
            </div>
          </div>
          <div id="gpu-overview-choices" class="gpu-grid gpu-overview-choices" role="group" aria-labelledby="gpu-overview-title"></div>
          <p id="gpu-overview-selection" class="gpu-muted" role="status"></p>
          <div class="gpu-row">
            <button id="gpu-overview-probe" type="button" class="gpu-primary" data-action="overview-probe" disabled>📡 批量现查所选节点</button>
            <button id="gpu-overview-cancel" type="button" data-action="overview-cancel" disabled>取消批量探查</button>
          </div>
          <p id="gpu-overview-note" class="gpu-muted gpu-note" role="status"></p>
          <details id="gpu-watchdog-box" class="gpu-box">
            <summary>🔔 手机防封号守护（飞书 / IM 持续空转自动推送）</summary>
            <form id="gpu-watchdog-form" class="gpu-stack">
              <fieldset id="gpu-watchdog-fields" class="gpu-fields" disabled>
                <label class="gpu-row gpu-span"><input id="gpu-watchdog-enabled" type="checkbox">启用后台巡检</label>
                <label class="gpu-field">巡检间隔（秒）
                  <input id="gpu-watchdog-interval" type="number" min="30" max="3600" step="1" required>
                </label>
                <label class="gpu-field">连续命中次数
                  <input id="gpu-watchdog-checks" type="number" min="1" max="10" step="1" required>
                </label>
                <label class="gpu-field">冷却时间（分钟）
                  <input id="gpu-watchdog-cooldown" type="number" min="1" max="1440" step="any" required>
                </label>
                <label class="gpu-row gpu-span"><input id="gpu-watchdog-recovery" type="checkbox">恢复时发送通知</label>
              </fieldset>
              <p id="gpu-watchdog-status" class="gpu-muted" aria-live="polite"></p>
              <div class="gpu-row">
                <button id="gpu-watchdog-refresh" type="button" data-action="watchdog-refresh">刷新守护状态</button>
                <button id="gpu-watchdog-save" type="submit" class="gpu-primary" disabled>保存守护设置</button>
                <button id="gpu-watchdog-check" type="button" data-action="watchdog-check" disabled>立即巡检一次</button>
                <button type="button" data-action="watchdog-im-settings">去配置飞书机器人 →</button>
              </div>
              <p id="gpu-watchdog-note" class="gpu-muted gpu-note" role="status"></p>
            </form>
          </details>
        </section>
        <div id="gpu-overview-alerts" class="gpu-banners" role="alert" hidden></div>
        <div id="gpu-overview-output" class="gpu-stack"></div>
      </div>
    </section>`;

  const open = (arg = document.activeElement) => {
    const options = arg == null || typeof arg.focus === 'function'
      ? {trigger: arg} : arg;
    if (window.StudioHost?.resume?.(STUDIO_ID, options)) return session?.ready;
    const {trigger = document.activeElement, initialTab} = options;
    const embedded = window.StudioHost?.canEmbed?.() === true;
    if (session) {
      if (embedded) session.setInitialTab(initialTab);
      return session.ready;
    }
    installStyles();
    const modal = document.createElement(embedded ? 'section' : 'dialog');
    modal.id = MODAL;
    if (!embedded) {
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
    }
    modal.setAttribute('aria-labelledby', 'gpu-title');
    modal.innerHTML = markup;
    const find = id => modal.querySelector('#gpu-' + id);
    const on = (id, type, handler) => find(id).addEventListener(type, handler);
    const value = id => find(id).value;
    const checked = id => find(id).checked;
    const view = session = {modal, embedded};
    const requests = new Map();
    const tabs = ['nodes', 'preflight', 'logs', 'overview'];
    const draftFields = ['alias', 'label', 'banned', 'ban_reason', 'notes', 'default_log_path', 'role_hint'];
    let nodes = [], saved = new Map(), activeNode = -1, loaded = false, dirty = false;
    let nodesETag, needsReload = false, sshImport = null;
    let tab = 'nodes', autoTab = initialTab === 'auto';
    let suspended = false, reloadOnResume = false, loadRevision = 0;
    let composing = false, probe = null, selection = new Set(), liveTimer;
    let remoteLogLoaded = false, lastLogSeries = [];
    let launchCommand = '', copyVersion = 0;
    let overview = null, replacedFastCount = null, filledOwnPids = false, probeSequence = 0;
    let watchdogConfig, watchdogETag, watchdogDirty = false, watchdogConflict = false, watchdogSequence = 0;
    const overviewSelected = new Set(), overviewBanned = new Set();
    const singleProbes = new Map();
    const appliedAlertSequences = new Map();
    const current = () => nodes[activeNode];
    const writable = () => loaded && !requests.has('save');
    const canSave = () => writable() && !needsReload && Boolean(nodesETag);
    const canImport = () => canSave() && !dirty;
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

    function request(key, path, {method = 'GET', body, headers, error, success, committed, done}) {
      cancel(key);
      const controller = new AbortController();
      requests.set(key, controller);
      const currentRequest = () => requests.get(key) === controller && !controller.signal.aborted;
      const fresh = () => session === view && currentRequest();
      return (async () => {
        try {
          const response = await fetch(API + path, {
            method, signal: controller.signal, credentials: 'same-origin', cache: 'no-store',
            ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json', ...headers}, body: JSON.stringify(body)}),
          });
          const payload = await response.json();
          if (!currentRequest()) return;
          if (!response.ok) {
            if (!fresh()) return;
            const detail = Array.isArray(payload.detail) ? payload.detail[0]?.msg : payload.detail;
            await error(typeof detail === 'string' ? detail : `请求失败（${response.status}）`, response.status);
            return;
          }
          committed?.(payload);
          if (fresh()) success(payload, response);
        } catch {
          if (fresh()) error('无法读取 GPU 集群接口，请稍后重试。');
        } finally {
          if (currentRequest()) {
            requests.delete(key);
            if (session === view) done?.();
          }
        }
      })();
    }

    function applyProbeBadge(key, sequence, alerted, freeCards) {
      if (sequence < (appliedAlertSequences.get(key) ?? 0)) return;
      appliedAlertSequences.set(key, sequence);
      if (alerted && registeredNodes?.get(key) === false) idleNodes.add(key);
      else idleNodes.delete(key);
      if (registeredNodes?.get(key) === false && Number.isInteger(freeCards)) freeCardsByNode.set(key, freeCards);
      else freeCardsByNode.delete(key);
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
      if (filledOwnPids) find('own-pids').value = '';
      filledOwnPids = false;
      note('probe-note', '');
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
      lastLogSeries = [];
      note('log-output', '');
    }

    function selectTab(next, focus = false) {
      autoTab = false;
      if (next !== 'nodes') closeSshImport();
      if (tab === 'overview' && next !== 'overview') {
        cancelOverview();
        cancelWatchdogRequests();
        find('watchdog-box').open = false;
      }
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
      if (next === 'overview') renderOverviewChoices();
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
      find('ssh-import').disabled = !canImport();
      find('ssh-import').title = requests.has('save') ? '正在保存节点，请保存完成后再从 SSH 导入'
        : needsReload ? '请先重新读取节点配置' : dirty ? '请先保存当前节点更改后再从 SSH 导入' : '';
      find('node-form').hidden = !node;
      find('empty').hidden = Boolean(node) || !loaded;
      find('lockout').hidden = !blocked(node);
      find('reason-field').hidden = !node?.banned;
      find('probe').disabled = !canProbe(node);
      find('probe').title = blocked(node) ? '封禁期间禁止 SSH 探测' : canProbe(node) ? '' : '请先保存节点';
      find('save').disabled = !canSave() || !dirty;
      find('save-empty').hidden = Boolean(node) || !dirty;
      find('save-empty').disabled = !canSave();
      for (const field of draftFields) find(field).disabled = !writable();
      syncSelection();
    }

    function clearFilledFastCount() {
      if (replacedFastCount !== null) find('fast-count').value = replacedFastCount;
      replacedFastCount = null;
    }

    function showNode(index, focus = false) {
      activeNode = index;
      clearProbe();
      clearFilledFastCount();
      note('preflight-overview-note', '');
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

    function adoptNodes(next, alias, response, focus = false) {
      nodes = next;
      nodesETag = response.headers?.get('ETag');
      saved = new Map(nodes.map(node => [node.alias.toLowerCase(), {...node}]));
      needsReload = !nodesETag;
      loaded = true;
      dirty = false;
      const index = nodes.findIndex(node => node.alias === alias);
      showNode(index < 0 && nodes.length ? 0 : index, focus);
      renderLogNodes();
      singleProbes.clear();
      overviewBanned.clear();
      clearOverview();
      if (tab === 'overview') renderOverviewChoices();
    }

    const sameNode = (left, right) => draftFields.every(field => left[field] === right[field]);

    function rebaseNodeDraft(latest) {
      const byAlias = list => new Map(list.map(node => [node.alias.toLowerCase(), node]));
      const draft = byAlias(nodes);
      const merged = byAlias(latest.map(node => ({...node})));
      const sameIsolation = (left, right) => left.banned === right.banned && left.ban_reason === right.ban_reason;
      if (draft.size !== nodes.length) return null;
      for (const [key, original] of saved) {
        const local = draft.get(key);
        const remote = merged.get(key);
        if (!local) {
          if (remote && !sameNode(original, remote)) return null;
          merged.delete(key);
        } else if (!sameNode(original, local)) {
          if (!remote) return null;
          if (!sameIsolation(local, original) && !sameIsolation(remote, original) && !sameIsolation(local, remote)) {
            return null;
          }
          for (const field of draftFields) {
            if (local[field] === original[field]) continue;
            if (remote[field] !== original[field] && remote[field] !== local[field]) return null;
            remote[field] = local[field];
          }
        }
      }
      for (const [key, local] of draft) {
        if (saved.has(key)) continue;
        const remote = merged.get(key);
        if (remote && !sameNode(remote, local)) return null;
        merged.set(key, local);
      }
      return merged.size <= MAX_NODES ? [...merged.values()] : null;
    }

    async function loadNodes() {
      const revision = ++loadRevision;
      const alias = current()?.alias;
      const wasDirty = dirty;
      loaded = false;
      find('reload').hidden = true;
      note('node-note', '正在读取节点…');
      syncNodeEditor();
      if (tab === 'overview') renderOverviewChoices();
      // 重新打开时先等上一个面板已提交的写入落盘。
      if (pendingNodeSave) await pendingNodeSave;
      if (session !== view || suspended || revision !== loadRevision) return;
      return request('load', '/nodes', {
        success(payload, response) {
          syncRegisteredNodes(payload.nodes);
          const merged = wasDirty ? rebaseNodeDraft(payload.nodes) : null;
          if (wasDirty && !merged) {
            const draftKeys = new Set(nodes.map(node => node.alias.toLowerCase()));
            const removed = [...saved.keys()].filter(key => !draftKeys.has(key));
            find('node-draft-text').textContent = JSON.stringify({nodes, removed}, null, 2);
            find('node-draft').hidden = false;
          }
          adoptNodes(payload.nodes, alias, response);
          if (merged && (merged.length !== payload.nodes.length
              || merged.some((node, index) => !sameNode(node, payload.nodes[index])))) {
            nodes = merged;
            dirty = true;
            const index = nodes.findIndex(node => node.alias === alias);
            showNode(index < 0 && nodes.length ? 0 : index);
            renderLogNodes();
          }
          if (needsReload) {
            find('reload').hidden = false;
            note('node-note', '无法获取节点配置版本，请重新读取。', true);
          } else if (wasDirty) {
            note('node-note', merged ? '节点已重新读取，请核对合并后的草稿再保存。'
              : '节点已重新读取。存在冲突，请参考保留的草稿手工合并。', !merged);
          } else {
            note('node-note', sshImport?.needsDiscovery ? '节点已重新读取，请重新读取 SSH 候选后再导入。' : '');
          }
          syncSshImport();
          const showOverview = autoTab && payload.nodes.some(node => !node.banned);
          autoTab = false;
          if (showOverview) {
            const active = document.activeElement;
            const focusTab = active === find('tab-nodes') || Boolean(find('panel-nodes').contains?.(active));
            selectTab('overview', focusTab);
          } else if (tab === 'overview') renderOverviewChoices();
        },
        error(message) {
          find('reload').hidden = false;
          note('node-note', message, true);
        },
      });
    }

    function saveNodes(event) {
      event?.preventDefault();
      if (!canSave() || !dirty) return;
      const aliases = nodes.map(node => node.alias.toLowerCase());
      if (nodes.some(node => !ALIAS.test(node.alias)) || new Set(aliases).size !== aliases.length) {
        note('node-note', '请填写有效且不重复的 SSH 别名。', true);
        find('alias').focus();
        return;
      }
      return persistNodes(nodes, current()?.alias);
    }

    function persistNodes(next, alias, importing = false) {
      const output = importing ? 'ssh-note' : 'node-note';
      note(output, '正在保存节点…');
      const pending = request('save', '/nodes', {
        method: 'PUT', body: {nodes: next},
        headers: {'If-Match': nodesETag},
        committed: payload => syncRegisteredNodes(payload.nodes),
        success(payload, response) {
          if (importing) closeSshImport();
          adoptNodes(payload.nodes, alias, response, importing && tab === 'nodes' && !suspended);
          note('node-note', importing ? '所选 SSH 节点已导入并保存。' : '节点已保存。');
        },
        error(message, status) {
          if (status === 412) {
            needsReload = true;
            const conflict = '节点配置已在其他窗口更新，请重新读取后再合并保存。';
            find('reload').hidden = false;
            note('node-note', conflict, true);
            if (importing && sshImport) {
              sshImport.needsDiscovery = true;
              note('ssh-note', conflict, true);
            }
            return;
          }
          note(sshImport ? output : 'node-note', message, true);
        },
        done() {
          syncNodeEditor();
          syncSshImport();
          if (tab === 'overview') renderOverviewChoices();
        },
      }).finally(() => {
        if (pendingNodeSave === pending) pendingNodeSave = null;
      });
      pendingNodeSave = pending;
      syncNodeEditor();
      syncSshImport();
      return pending;
    }

    function editNode(field) {
      if (!current() || !writable()) return;
      closeSshImport();
      current()[field] = field === 'banned' ? checked(field) : value(field);
      dirty = true;
      note('node-note', '有未保存的节点更改。');
      if (field === 'alias' || field === 'banned') {
        clearProbe();
        clearFilledFastCount();
        note('preflight-overview-note', '');
        singleProbes.clear();
        clearOverview();
      }
      if (field === 'alias' || field === 'label' || field === 'banned') renderNodeList();
      if (field === 'alias' || field === 'label' || field === 'banned') renderLogNodes();
      syncNodeEditor();
    }

    function openSshImport() {
      if (!canImport()) return;
      if (!sshImport) {
        sshImport = {result: null, selected: new Set(), isolated: new Set(), includeGit: false};
        find('ssh-import-panel').hidden = false;
        find('ssh-import').setAttribute('aria-expanded', 'true');
        syncSshImport();
      }
      (sshImport.result ? find('ssh-filter') : find('ssh-authorize')).focus();
    }

    function closeSshImport(focus = false) {
      if (!sshImport) return;
      cancel('ssh-discover');
      sshImport = null;
      find('ssh-import-panel').hidden = true;
      find('ssh-import').setAttribute('aria-expanded', 'false');
      find('ssh-filter').value = '';
      find('ssh-git').checked = false;
      find('ssh-candidates').textContent = '';
      note('ssh-summary', '');
      note('ssh-note', '');
      if (focus) find('ssh-import').focus();
    }

    const sshEntryKey = entry => entry.alias.toLowerCase();
    const isNewSshEntry = entry => !entry.already_saved && !savedNode(entry.alias);
    const forcedIsolation = entry => entry.matches_banned_target && !entry.target_uncertain;

    function visibleSshEntries() {
      const filter = value('ssh-filter').trim().toLowerCase();
      return (sshImport?.result?.candidates ?? []).filter(entry =>
        (sshImport.includeGit || !entry.is_git_host)
        && [entry.alias, entry.hostname, entry.user].some(text => text?.toLowerCase().includes(filter)));
    }

    function selectedSshEntries() {
      return visibleSshEntries().filter(entry =>
        isNewSshEntry(entry) && ALIAS.test(entry.alias) && sshImport.selected.has(sshEntryKey(entry)));
    }

    function syncSshImport() {
      if (!sshImport) return;
      const {result, selected} = sshImport;
      const saving = requests.has('save');
      const busy = saving || requests.has('ssh-discover');
      const editing = !busy && canImport() && !sshImport.needsDiscovery;
      find('ssh-consent').hidden = Boolean(result);
      find('ssh-review').hidden = !result;
      find('ssh-authorize').disabled = busy || !canImport();
      for (const id of ['ssh-filter', 'ssh-git', 'ssh-reread']) find(id).disabled = busy || !canImport();
      find('ssh-select-all').disabled = !editing || !visibleSshEntries().some(isNewSshEntry);
      find('ssh-clear').disabled = !editing || !selected.size;
      find('ssh-collapse').disabled = saving;
      const save = find('ssh-save');
      const selectedCount = selectedSshEntries().length;
      save.textContent = `导入所选（${selectedCount} 台）并保存`;
      const overLimit = nodes.length + selectedCount > MAX_NODES;
      save.disabled = !editing || !selectedCount || overLimit;
      save.title = overLimit ? `最多保存 ${MAX_NODES} 台节点，请减少选择。` : '';
      for (const input of find('ssh-candidates').querySelectorAll('input')) {
        const entry = result?.candidates[Number(input.dataset.index)];
        if (!entry) continue;
        const key = sshEntryKey(entry);
        const isolation = input.dataset.sshChoice === 'isolation';
        input.checked = isolation
          ? Boolean(entry.saved_banned || forcedIsolation(entry) || sshImport.isolated.has(key))
          : selected.has(key);
        input.disabled = !editing || !isNewSshEntry(entry) || (isolation && forcedIsolation(entry));
      }
    }

    function renderSshCandidates() {
      const {result} = sshImport;
      const visible = new Set(visibleSshEntries());
      find('ssh-candidates').innerHTML = (result?.candidates ?? []).map((entry, index) => {
        if (!visible.has(entry)) return '';
        const hostname = entry.hostname || entry.alias;
        const address = `${entry.user ? entry.user + '@' : ''}${hostname.includes(':') ? '[' + hostname + ']' : hostname}:${entry.port || 22}`;
        return `<div class="gpu-ssh-candidate">
          <div class="gpu-row gpu-between">
            <label class="gpu-row"><input type="checkbox" data-ssh-choice="import" data-index="${index}">
              <strong>${escapeHtml(entry.alias)}</strong></label>
            ${isNewSshEntry(entry) ? '' : '<span class="gpu-pill">已登记</span>'}
            <label class="gpu-row"><input type="checkbox" data-ssh-choice="isolation" data-index="${index}">封禁隔离</label>
          </div>
          <p class="gpu-muted"><code>${escapeHtml(address)}</code>
            ${entry.proxy_jump ? ` · 跳板机 <code>${escapeHtml(entry.proxy_jump)}</code>` : ''}</p>
          ${forcedIsolation(entry) && !entry.saved_banned ? `<p class="gpu-danger">
            ⚠️ 与已封禁节点 ${escapeHtml(entry.banned_match_alias)} 同主机，导入即锁死</p>` : ''}
          ${entry.target_uncertain ? '<p class="gpu-warn">SSH 目标或封禁关系无法离线确认，请手动核对封禁状态。</p>' : ''}
        </div>`;
      }).join('');
      find('ssh-no-matches').hidden = !result?.candidates.length || visible.size > 0;
      syncSshImport();
    }

    function discoverSsh(triggerId) {
      if (!sshImport || !canImport() || requests.has('ssh-discover')) return;
      let focusId = triggerId;
      note('ssh-note', '正在只读解析本机 SSH 配置…');
      const pending = request('ssh-discover', '/ssh-config/discover', {
        method: 'POST', body: {consent: true, include_git_hosts: sshImport.includeGit},
        success(result) {
          if (!sshImport.result) focusId = 'ssh-filter';
          sshImport.result = result;
          sshImport.needsDiscovery = false;
          const summary = result.config_exists
            ? `发现 ${result.candidates.length} 个候选节点 · 已自动过滤 ${result.filtered_git_count} 个 Git 域名`
            : '本机没有 ~/.ssh/config。';
          const notices = [summary];
          if (result.truncated) notices.push('配置项较多，已按上限截断部分候选。');
          if (result.partial) notices.push('存在无法按 UTF-8 解码的配置片段，已跳过。');
          note('ssh-summary', notices.join(' '));
          renderSshCandidates();
          note('ssh-note', '');
        },
        error(message) {
          sshImport.needsDiscovery = true;
          note('ssh-note', message, true);
        },
        done() {
          syncSshImport();
          const control = find(focusId);
          if (control?.isConnected && !control.disabled) control.focus();
        },
      });
      syncSshImport();
      return pending;
    }

    function saveSshImport() {
      if (!sshImport?.result || sshImport.needsDiscovery || !canImport() || requests.has('ssh-discover')) return;
      const additions = selectedSshEntries().map(entry => {
        const forced = forcedIsolation(entry);
        const banned = forced || sshImport.isolated.has(sshEntryKey(entry));
        const ban_reason = forced ? `与已封禁节点 ${entry.banned_match_alias} 同主机`
          : banned ? '导入时由用户预标封禁隔离' : '';
        return {...emptyNode(), alias: entry.alias, banned: Boolean(banned), ban_reason};
      });
      if (!additions.length || nodes.length + additions.length > MAX_NODES) return;
      return persistNodes([...nodes, ...additions], additions[0].alias, true);
    }

    const overviewNodes = () => nodes.filter(node => savedNode(node.alias));
    const overviewBlocked = node => blocked(node) || overviewBanned.has(node.alias.toLowerCase());

    function watchdogBusy() {
      return ['watchdog-load', 'watchdog-check', 'watchdog-save'].some(key => requests.has(key));
    }

    function syncWatchdogControls(busy = watchdogBusy()) {
      find('watchdog-refresh').disabled = busy;
      for (const id of ['watchdog-fields', 'watchdog-save', 'watchdog-check']) {
        find(id).disabled = busy || !watchdogConfig;
      }
      if (!watchdogETag) find('watchdog-save').disabled = true;
    }

    function cancelWatchdogRequests() {
      watchdogSequence++;
      for (const key of ['watchdog-load', 'watchdog-check']) cancel(key);
      syncWatchdogControls();
    }

    function showWatchdogRuntime(runtime) {
      const names = {feishu: '飞书', telegram: 'Telegram'};
      const channels = (runtime.im_push_ready_channels || []).map(channel => names[channel]).filter(Boolean);
      const lastCheck = runtime.last_check_at == null ? '' :
        ` · 最近巡检 ${new Date(runtime.last_check_at * 1000).toLocaleString()}`;
      const state = runtime.running ? '运行中' : '已停止';
      const tracked = runtime.tracked_idle_count ?? 0;
      find('watchdog-status').textContent = `守护${state} · 就绪推送渠道 ${channels.join('、') || '暂无'}`
        + ` · 跟踪中 ${tracked} 张${lastCheck}${runtime.last_error ? ` · ${runtime.last_error}` : ''}`
        + (runtime.telemetry_degraded ? ' · 部分 GPU 遥测或归属暂不可确认' : '');
    }

    function runWatchdog(action) {
      if (tab !== 'overview' || !find('watchdog-box').open || watchdogBusy()) return;
      const save = action === 'save', check = action === 'check';
      if (((save || check) && !watchdogConfig) || (save && !watchdogETag)) return;
      const key = save ? 'watchdog-save' : check ? 'watchdog-check' : 'watchdog-load';
      const sequence = save ? null : ++watchdogSequence;
      const fresh = () => save || sequence === watchdogSequence;
      let refreshAfterConflict = false;
      const body = save ? {
        ...watchdogConfig,
        enabled: checked('watchdog-enabled'),
        interval_seconds: Number(value('watchdog-interval')),
        consecutive_checks: Number(value('watchdog-checks')),
        cooldown_seconds: Math.round(Number(value('watchdog-cooldown')) * 60),
        notify_recovery: checked('watchdog-recovery'),
      } : check ? {dry_run: false} : undefined;
      syncWatchdogControls(true);
      note('watchdog-note', check ? '正在巡检…' : save ? '正在保存…' : '正在读取…');
      return request(key, check ? '/watchdog/check-now' : '/watchdog', {
        method: save ? 'PUT' : check ? 'POST' : 'GET',
        body,
        headers: save ? {'If-Match': watchdogETag} : undefined,
        success: (data, response) => {
          if (!fresh()) return;
          if (data.runtime) showWatchdogRuntime(data.runtime);
          if (data.status !== 'ok') {
            note('watchdog-note', data.detail || '巡检已取消，请按最新设置重试。', true);
            return;
          }
          const refreshedConflict = Boolean(data.config && watchdogConflict);
          if (data.config && (save || refreshedConflict || !watchdogDirty)) {
            watchdogConfig = data.config;
            watchdogETag = response.headers.get('ETag');
            watchdogDirty = false;
            watchdogConflict = false;
            find('watchdog-enabled').checked = data.config.enabled;
            find('watchdog-interval').value = data.config.interval_seconds;
            find('watchdog-checks').value = data.config.consecutive_checks;
            find('watchdog-cooldown').value = data.config.cooldown_seconds / 60;
            find('watchdog-recovery').checked = data.config.notify_recovery;
          }
          if (check) {
            const sent = (data.notifications || []).reduce((total, item) => total + (item.result?.sent ?? 0), 0);
            const failed = (data.notifications || []).filter(item => item.result?.status === 'failed' || item.result?.failed > 0).length;
            note('watchdog-note', `巡检完成 · 已探查 ${data.summary?.probed_nodes ?? 0} 台 · `
              + `发现 ${data.events?.length ?? 0} 条需推送事件 · 已送达 ${sent} 条`
              + (failed ? ` · ${failed} 条事件发送失败` : ''), failed > 0);
          } else {
            note('watchdog-note', refreshedConflict ? '守护配置已在其他窗口更新，已刷新最新状态，请核对后再保存。'
              : save ? '守护设置已保存。' : '');
          }
        },
        error: (message, status) => {
          if (!fresh()) return;
          if (save && status === 412) {
            watchdogETag = null;
            watchdogConflict = refreshAfterConflict = true;
          }
          note('watchdog-note', message, true);
        },
        done: () => {
          syncWatchdogControls();
          if (refreshAfterConflict) void runWatchdog('refresh');
        },
      });
    }

    function syncOverview() {
      const candidates = overviewNodes();
      const available = candidates.filter(node => !overviewBlocked(node));
      const pending = requests.has('overview');
      const count = overviewSelected.size;
      const limit = Math.min(MAX_OVERVIEW_NODES, available.length);
      for (const input of find('overview-choices').querySelectorAll('[data-overview-index]')) {
        const node = candidates[Number(input.dataset.overviewIndex)];
        input.checked = overviewSelected.has(node.alias);
        input.disabled = !writable() || overviewBlocked(node) || (!input.checked && count >= MAX_OVERVIEW_NODES);
      }
      find('overview-select-all').disabled = !writable() || count >= limit;
      find('overview-clear').disabled = !writable() || !count;
      find('overview-probe').disabled = !writable() || !count || pending;
      find('overview-cancel').disabled = !pending;
      note('overview-selection', !loaded ? '请先读取节点配置。' : candidates.length
        ? `已选 ${count} 台 · ${available.length} 台可用${available.length > MAX_OVERVIEW_NODES ? ` · 每次最多 ${MAX_OVERVIEW_NODES} 台` : ''}`
        : '请先在「节点与实时卡态」登记节点。');
    }

    function renderOverviewChoices() {
      const candidates = overviewNodes();
      const available = new Set(candidates.filter(node => !overviewBlocked(node)).map(node => node.alias));
      for (const alias of overviewSelected) if (!available.has(alias)) overviewSelected.delete(alias);
      find('overview-choices').innerHTML = candidates.map((node, index) => `
        <label class="gpu-row gpu-overview-choice${overviewBlocked(node) ? ' gpu-muted' : ''}">
          <input type="checkbox" data-overview-index="${index}">
          <span>${escapeHtml(node.label ? `${node.label} · ${node.alias}` : node.alias)}</span>
          ${overviewBlocked(node) ? '<span class="gpu-pill">🔒 封禁隔离</span>' : ''}
        </label>`).join('');
      syncOverview();
    }

    function clearOverview() {
      cancel('overview');
      overview = null;
      note('overview-note', '');
      find('overview-alerts').textContent = '';
      find('overview-alerts').hidden = true;
      find('overview-output').textContent = '';
    }

    function cancelOverview(focus = false) {
      if (!requests.has('overview')) return;
      cancel('overview');
      note('overview-note', '已取消批量探查。');
      syncOverview();
      if (focus) find('overview-probe').focus();
    }

    const ownershipUnknown = item => item.owner_complete !== true || item.owner_unknown === true
      || Boolean(item.unknown_owner_pids?.length);

    function newerSingleProbe(item) {
      const latest = singleProbes.get(item.node_alias.toLowerCase());
      return item.status === 'ok' && latest?.sequence > overview.sequence ? latest.data : null;
    }

    function overviewCoverage() {
      const {nodes: results, summary} = overview;
      const assessed = new Set(results.filter(item => item.status === 'ok' || item.status === 'banned')
        .map(item => item.node_alias.toLowerCase()));
      const missingNodes = summary.all_registered_nodes_probed !== true || summary.failed_nodes > 0
        || overview.truncated === true || summary.truncated === true
        || results.some(item => item.status !== 'ok' && item.status !== 'banned')
        || [...saved.values()].some(node => !node.banned && !assessed.has(node.alias.toLowerCase()));
      const missingOwners = summary.owner_complete !== true
        || results.some(item => item.status === 'ok' && ownershipUnknown(item));
      const stale = results.some(newerSingleProbe);
      return {missingNodes, missingOwners, stale};
    }

    function noteOverviewForPreflight(alias) {
      const {missingNodes, missingOwners, stale} = overviewCoverage();
      const lowerBound = overview.summary.other_nodes_fast_count_by_alias[alias];
      if (stale || missingNodes || missingOwners) {
        const messages = [];
        if (missingNodes || missingOwners) {
          messages.push(`总览仅覆盖部分节点或存在未知进程归属，本次总览中其他节点的 Fast GPU 占用下界为 ${lowerBound} 张。`);
        }
        if (stale) messages.push('总览后已有更新的单节点现查，请重新探查以刷新跨节点汇总。');
        messages.push('已保留手填值，请核对后提交。');
        note('preflight-overview-note', messages.join(''));
        return false;
      }
      note('preflight-overview-note', '');
      return true;
    }

    function renderOverview({nodes: results, summary}) {
      const alerts = find('overview-alerts');
      alerts.hidden = !summary.zero_util_alerts.length;
      const urgentAlerts = summary.zero_util_alerts.filter(alert => !isOtherIdleAlert(alert));
      const otherAlerts = summary.zero_util_alerts.filter(isOtherIdleAlert);
      const alertContent = alert => `<strong>${escapeHtml(alert.node_alias)}</strong> · ${escapeHtml(alert.message)}`;
      alerts.innerHTML = summary.zero_util_alerts.length ? `
        <h3>🚨 跨节点空转封号告警</h3>
        ${urgentAlerts.map(alert => `<p class="gpu-banner gpu-danger gpu-overview-alert">${alertContent(alert)}</p>`).join('')}
        ${renderOtherIdleAlerts(otherAlerts, alert => `<p>${alertContent(alert)}</p>`)}` : '';
      const stateLabels = {banned: '🔒 封禁隔离', unregistered: '未登记', unverified: '目标未核实', failed: '探查失败'};
      const cards = results.map((item, index) => `
        <article class="gpu-card gpu-stack">
          <div class="gpu-row gpu-between"><h3><code>${escapeHtml(item.node_alias)}</code></h3>
            <span class="gpu-pill">${item.status === 'ok' ? '已探查' : escapeHtml(stateLabels[item.status])}</span></div>
          ${item.status === 'ok' ? `
            <p>空闲 / 总卡 ${escapeHtml(item.free_gpus.length)} / ${escapeHtml(item.gpus.length)} 张
              · 半数上限 ${escapeHtml(item.half_quota_limit)} 张</p>
            <p>我的占卡 ${escapeHtml(item.own_gpu_uuids.length)} 张 · 我的 PID ${escapeHtml(item.own_pids.join(', ') || '—')}</p>
            ${ownershipUnknown(item) ? `<p class="gpu-warn">进程归属未知${item.unknown_owner_pids?.length
              ? ` · PID ${escapeHtml(item.unknown_owner_pids.join(', '))}` : ''}</p>` : ''}
            ${newerSingleProbe(item) ? '<p class="gpu-muted">已有更新的单节点现查</p>' : ''}
            <div class="gpu-row gpu-between">
              <p class="${item.zero_util_alerts.some(alert => !isOtherIdleAlert(alert)) ? 'gpu-danger'
                : item.zero_util_alerts.length ? 'gpu-warn' : 'gpu-muted'}">空转告警 ${escapeHtml(item.zero_util_alerts.length)} 条</p>
              <button type="button" data-action="overview-open-node" data-index="${index}">进入此节点体检 →</button>
            </div>
            ${renderHostMetrics(item.host_metrics, true)}
            ${renderGpuCards(item, true)}`
            : `<p class="gpu-muted">${escapeHtml(item.error)}</p>`}
        </article>`).join('');
      find('overview-output').innerHTML = `
        <div class="gpu-grid" aria-label="集群汇总">
          <div class="gpu-card gpu-stack"><h3>节点探查</h3>
            <p>已探查 ${escapeHtml(summary.probed_nodes)} 台 · 失败 ${escapeHtml(summary.failed_nodes)} 台</p>
            <p class="gpu-muted">封禁隔离 ${escapeHtml(summary.banned_nodes)} 台</p></div>
          <div class="gpu-card gpu-stack"><h3>集群空闲卡 / 总卡</h3>
            <strong>${escapeHtml(summary.free_gpus)} / ${escapeHtml(summary.total_gpus)}</strong>
            <p class="gpu-muted">Fast GPU ${escapeHtml(summary.free_fast_gpus)} / ${escapeHtml(summary.total_fast_gpus)}</p></div>
          <div class="gpu-card gpu-stack${summary.own_fast_over_cap ? ' gpu-banner gpu-danger gpu-overview-alert' : ''}">
            <h3>我已占 Fast GPU</h3>
            <strong>${escapeHtml(summary.own_fast_gpus_total)} / ${escapeHtml(summary.cluster_fast_cap)}</strong>
            <p>剩余 ${escapeHtml(summary.own_fast_remaining)} 张${summary.own_fast_over_cap ? ' · 已超上限' : ''}</p></div>
        </div>
        <div class="gpu-stack">${cards}</div>`;
      const {missingNodes, missingOwners, stale} = overviewCoverage();
      const hasFailures = summary.failed_nodes > 0
        || results.some(item => item.status !== 'ok' && item.status !== 'banned');
      const coverageNote = hasFailures ? '有节点未完成探查，统计仅涵盖成功探查的节点。'
        : missingNodes ? '仅探查了所选节点，其余已登记节点未纳入全集群汇总。' : '';
      note('overview-note', '批量探查完成。'
        + coverageNote
        + (missingOwners ? '部分进程归属未知，我的占用统计为下界。' : '')
        + (stale ? '已有更新的单节点现查，请重查总览以更新跨节点汇总。' : ''));
    }

    function fetchOverview() {
      if (tab !== 'overview' || !writable() || !overviewSelected.size || requests.has('overview')) return;
      const aliases = overviewNodes().filter(node => !overviewBlocked(node) && overviewSelected.has(node.alias))
        .map(node => node.alias);
      if (!aliases.length) return;
      clearOverview();
      const sequence = ++probeSequence;
      note('overview-note', '正在并发探查所选节点…');
      const pending = request('overview', '/cluster-overview', {
        method: 'POST', body: {aliases},
        success(data) {
          overview = {...data, sequence};
          const alerted = new Set(data.summary.zero_util_alerts.filter(countsTowardIdleBadge)
            .map(alert => alert.node_alias.toLowerCase()));
          let hasUnregistered = false;
          for (const result of data.nodes) {
            const key = result.node_alias.toLowerCase();
            if (result.status === 'banned') overviewBanned.add(key);
            if (result.status === 'unregistered') hasUnregistered = true;
            if (result.status === 'ok' || result.status === 'banned' || result.status === 'unregistered') {
              applyProbeBadge(key, sequence, result.status === 'ok' && alerted.has(key),
                result.status === 'ok' ? result.free_gpus?.length : undefined);
            }
          }
          paintShellBadges();
          if (hasUnregistered) void refreshShellNodes();
          renderOverview(overview);
          if (data.summary.banned_nodes) renderOverviewChoices();
        },
        error: message => note('overview-note', message, true),
        done: syncOverview,
      });
      syncOverview();
      return pending;
    }

    function enterOverviewNode(index) {
      const result = overview?.nodes[index];
      if (result?.status !== 'ok') return;
      const nodeIndex = nodes.findIndex(node => node.alias === result.node_alias);
      if (!canProbe(nodes[nodeIndex])) return;
      const latest = newerSingleProbe(result);
      if (!(latest && nodeIndex === activeNode && probe === latest)) {
        showNode(nodeIndex);
        probe = latest ?? result;
        renderProbe(probe);
        const ownPids = probe.own_pids?.join(', ') ?? '';
        find('own-pids').value = ownPids;
        filledOwnPids = Boolean(ownPids);
      }
      if (noteOverviewForPreflight(result.node_alias)) {
        const otherFast = overview.summary.other_nodes_fast_count_by_alias[result.node_alias];
        replacedFastCount = value('fast-count');
        find('fast-count').value = String(otherFast);
        note('probe-note', `已自动填入其他节点 Fast GPU 占用：${otherFast} 张，本节点我的 PID：${value('own-pids') || '—'}。`);
      } else {
        clearFilledFastCount();
        note('probe-note', latest ? '已保留更新的单节点现查卡态，请重查总览以更新跨节点汇总。'
          : '已载入本节点卡态，其他节点 Fast GPU 占用请在体检表单内核对。');
      }
      selectTab('nodes', true);
    }

    function renderProbe(data, alerts = data.zero_util_alerts ?? evaluateLocalAlerts(data.gpus, data.apps)) {
      const {gpus, half_quota_limit: limit, free_gpus: free} = data;
      const urgentAlerts = alerts.filter(alert => !isOtherIdleAlert(alert));
      const otherAlerts = alerts.filter(isOtherIdleAlert);
      const alertMessage = alert => `<p>${escapeHtml(alert.message)}</p>`;
      find('probe-output').innerHTML = `
        ${urgentAlerts.length ? `<div class="gpu-banner gpu-danger" role="alert"><strong>🚨 占显存 0% 利用率封号告警</strong>
          ${urgentAlerts.map(alertMessage).join('')}</div>` : ''}
        ${renderOtherIdleAlerts(otherAlerts, alertMessage)}
        ${data.unknown_owner_pids?.length ? `<p class="gpu-warn">进程归属未知 · PID ${escapeHtml(data.unknown_owner_pids.join(', '))}</p>` : ''}
        <p class="gpu-muted">${gpus.length} 张 GPU · ${free.length} 张空闲 · 本节点占用上限 ${escapeHtml(limit)} 张</p>
        ${renderHostMetrics(data.host_metrics, false)}
        ${renderGpuCards(data, false, alerts)}`;
      find('probe-output').dataset.error = 'false';
    }

    function fetchProbe() {
      const node = current();
      if (!canProbe(node)) return;
      clearProbe();
      const sequence = ++probeSequence;
      note('probe-output', '正在探查主机资源与 GPU…');
      return request('probe', '/nodes/' + encodeURIComponent(node.alias) + '/probe', {
        method: 'POST',
        success(data) {
          const key = node.alias.toLowerCase();
          const alerts = data.zero_util_alerts ?? evaluateLocalAlerts(data.gpus, data.apps);
          applyProbeBadge(key, sequence, alerts.some(countsTowardIdleBadge), data.free_gpus?.length);
          paintShellBadges();
          singleProbes.set(key, {sequence, data});
          probe = data;
          renderProbe(data, alerts);
          if (overview) {
            renderOverview(overview);
            const result = overview.nodes.find(item => item.node_alias.toLowerCase() === node.alias.toLowerCase());
            if (result && newerSingleProbe(result)) {
              clearFilledFastCount();
              noteOverviewForPreflight(result.node_alias);
            }
          }
          if (data.own_pids?.length && !value('own-pids').trim()) {
            const ownPids = data.own_pids.join(', ');
            find('own-pids').value = ownPids;
            filledOwnPids = true;
            note('probe-note', `已自动填入本节点我的 PID：${ownPids}。`);
          }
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
      const apps = probe.apps.map(({gpu_uuid, pid, process_name, used_memory_mib}) => ({
        gpu_uuid, pid, process_name, used_memory_mib,
      }));
      note('verdict', '正在运行防封号体检…');
      return request('preflight', '/preflight', {
        method: 'POST',
        body: {
          node_alias: current().alias, gpus: probe.gpus, apps, selected_uuids: [...selection],
          task_type: value('task'), cluster_active_fast_gpus: Number(value('fast-count')), my_pids: pids,
          allow_coshare: checked('coshare'), requested_vram_mib: value('vram') === '' ? null : Number(value('vram')),
          command: value('command'), log_path: value('launch-path'), banned: blocked(current()),
        },
        success: renderVerdict,
        error: message => note('verdict', message, true),
      });
    }

    function renderLogs(data) {
      lastLogSeries = Array.isArray(data?.series) ? data.series : [];
      const canExportFigure = Boolean(seriesToCsv(lastLogSeries));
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
        <div class="gpu-row gpu-between">
          <p class="gpu-muted">${escapeHtml(data.line_count)} 行 · ${data.series.length ? `${data.series.length} 项指标` : '未找到可绘制的指标'}
            ${data.truncated ? ' · 已截取日志末尾' : ''}</p>
          ${canExportFigure ? '<button type="button" id="gpu-export-figure" data-action="export-figure">📊 导出指标到论文配图</button>' : ''}
        </div>
        <div class="gpu-grid">${charts}</div>
        ${data.tail_excerpt ? `<details><summary>日志片段</summary><pre>${escapeHtml(data.tail_excerpt)}</pre></details>` : ''}`;
      find('log-output').dataset.error = 'false';
    }

    function scheduleLive() {
      if (suspended || liveTimer !== undefined || requests.has('logs')) return;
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
          lastLogSeries = [];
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

    function close(opts = {}) {
      if (session !== view) return;
      session = null;
      stopLive();
      closeSshImport();
      cancelWatchdogRequests();
      // 已提交的保存继续等待回执。
      for (const key of requests.keys()) if (key !== 'save' && key !== 'watchdog-save') cancel(key);
      if (embedded) window.StudioHost.unmount(modal, {restoreView: !opts?.switching});
      else {
        if (modal.open && typeof modal.close === 'function') modal.close();
        modal.remove();
        if (!opts?.switching && trigger?.isConnected) trigger.focus({preventScroll: true});
      }
    }

    view.close = close;
    view.setInitialTab = next => {
      if (tabs.includes(next)) selectTab(next);
      else if (next === 'auto') {
        if (loaded) selectTab(nodes.some(node => !node.banned) ? 'overview' : 'nodes');
        else autoTab = true;
      }
    };

    function onSuspend() {
      suspended = true;
      ++loadRevision;
      composing = false;
      stopLive();
      reloadOnResume = !loaded && !needsReload && find('reload').hidden;
      cancelOverview();
      cancelWatchdogRequests();
      if (requests.has('ssh-discover')) note('ssh-note', '已暂停读取 SSH 配置。');
      if (requests.has('probe')) note('probe-output', '已暂停探查，请重新探查。');
      if (requests.has('preflight')) note('verdict', '已暂停体检，请重新检查。');
      if (requests.has('logs') && !remoteLogLoaded) note('log-output', '已暂停读取日志。');
      for (const key of requests.keys()) if (key !== 'save' && key !== 'watchdog-save') cancel(key);
      syncSshImport();
    }

    function onResume(options) {
      suspended = false;
      view.setInitialTab(options?.initialTab);
      if (reloadOnResume) {
        reloadOnResume = false;
        view.ready = loadNodes();
      }
      scheduleLive();
    }
    modal.addEventListener('compositionstart', () => { composing = true; });
    modal.addEventListener('compositionend', () => { composing = false; });
    if (!embedded) modal.addEventListener('cancel', event => {
      event.preventDefault();
      if (!composing) close();
    });
    if (!embedded) modal.addEventListener('close', close);
    modal.addEventListener('keydown', event => {
      if (!embedded && event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault();
        if (!composing && !event.isComposing && event.keyCode !== 229) close();
        return;
      }
      const index = tabs.indexOf(event.target.dataset.tab);
      if (index < 0) return;
      const adjacent = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1};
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
        case 'ssh-import': return openSshImport();
        case 'ssh-authorize': return discoverSsh('ssh-authorize');
        case 'ssh-reread': if (sshImport?.result) return discoverSsh('ssh-reread'); break;
        case 'ssh-cancel': if (!requests.has('save')) closeSshImport(true); break;
        case 'ssh-select-all':
        case 'ssh-clear':
          if (!sshImport?.result || sshImport.needsDiscovery || !canImport() || requests.has('ssh-discover')) return;
          if (button.dataset.action === 'ssh-clear') sshImport.selected.clear();
          else for (const entry of visibleSshEntries().filter(isNewSshEntry)) sshImport.selected.add(sshEntryKey(entry));
          syncSshImport();
          break;
        case 'ssh-save': return saveSshImport();
        case 'overview-probe': return fetchOverview();
        case 'watchdog-refresh': return runWatchdog('refresh');
        case 'watchdog-check': return runWatchdog('check');
        case 'watchdog-im-settings':
          close();
          window.openSettings?.();
          document.querySelector('.settings-tabs [data-tab="im-bot"]')?.click();
          return;
        case 'overview-cancel': return cancelOverview(true);
        case 'overview-open-node': return enterOverviewNode(index);
        case 'overview-select-all':
        case 'overview-clear':
          if (tab !== 'overview' || button.disabled) return;
          if (button.dataset.action === 'overview-clear') overviewSelected.clear();
          else for (const node of overviewNodes()) {
            if (overviewSelected.size >= MAX_OVERVIEW_NODES) break;
            if (!overviewBlocked(node)) overviewSelected.add(node.alias);
          }
          clearOverview();
          syncOverview();
          break;
        case 'select-node': if (index !== activeNode) showNode(index, true); break;
        case 'add':
          if (!writable()) return;
          closeSshImport();
          nodes.push(emptyNode());
          dirty = true;
          showNode(nodes.length - 1);
          note('node-note', '有未保存的节点更改。');
          find('alias').focus();
          break;
        case 'remove':
          if (!writable() || !current()) return;
          closeSshImport();
          nodes.splice(activeNode, 1);
          dirty = true;
          clearOverview();
          showNode(Math.min(activeNode, nodes.length - 1));
          renderLogNodes();
          note('node-note', '节点将在保存后移除。');
          break;
        case 'probe': return fetchProbe();
        case 'copy-uuid': return copy(probe?.gpus[index]?.uuid, button);
        case 'copy-launch': return copy(launchCommand, button);
        case 'export-figure': {
          const dataText = seriesToCsv(lastLogSeries);
          if (!dataText) return;
          if (typeof window.PaperFigureStudio?.open !== 'function') {
            note('log-output', '论文配图工作台暂不可用。', true);
            return;
          }
          window.PaperFigureStudio.open({trigger: button, dataText, goal: 'trend_over_steps'});
          return;
        }
      }
    });
    for (const field of draftFields) on(field, field === 'banned' ? 'change' : 'input', () => editNode(field));
    on('node-form', 'submit', saveNodes);
    on('ssh-filter', 'input', () => { if (sshImport?.result) renderSshCandidates(); });
    on('ssh-git', 'change', () => {
      if (!sshImport?.result || !canImport() || requests.has('ssh-discover')) return;
      sshImport.includeGit = checked('ssh-git');
      renderSshCandidates();
      return discoverSsh('ssh-git');
    });
    on('ssh-candidates', 'change', event => {
      if (!sshImport?.result || sshImport.needsDiscovery || !canImport() || requests.has('ssh-discover')) return;
      const entry = sshImport.result.candidates[Number(event.target.dataset.index)];
      if (!entry || !isNewSshEntry(entry)) return;
      const isolation = event.target.dataset.sshChoice === 'isolation';
      if (isolation && forcedIsolation(entry)) {
        syncSshImport();
        return;
      }
      const choices = isolation ? sshImport.isolated : sshImport.selected;
      const key = sshEntryKey(entry);
      if (event.target.checked) choices.add(key);
      else choices.delete(key);
      syncSshImport();
    });
    on('overview-choices', 'change', event => {
      const input = event.target;
      const node = overviewNodes()[Number(input.dataset.overviewIndex)];
      if (tab !== 'overview' || !node || !writable() || overviewBlocked(node) || input.disabled) return;
      if (input.checked && overviewSelected.size < MAX_OVERVIEW_NODES) overviewSelected.add(node.alias);
      else if (!input.checked) overviewSelected.delete(node.alias);
      clearOverview();
      syncOverview();
    });
    on('watchdog-box', 'toggle', () => {
      if (find('watchdog-box').open) void runWatchdog('refresh');
      else cancelWatchdogRequests();
    });
    on('watchdog-form', 'input', () => { watchdogDirty = true; });
    on('watchdog-form', 'submit', event => {
      event.preventDefault();
      void runWatchdog('save');
    });
    on('probe-output', 'change', event => {
      const idx = event.target.dataset.gpuIndex;
      const uuid = idx === undefined ? '' : probe?.gpus[Number(idx)]?.uuid;
      if (!uuid || !UUID.test(uuid)) return;
      if (event.target.checked) selection.add(uuid);
      else selection.delete(uuid);
      clearVerdict();
      syncSelection();
    });
    for (const event of ['input', 'change']) {
      on('fast-count', event, () => { replacedFastCount = null; });
      on('own-pids', event, () => { filledOwnPids = false; });
    }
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

    if (embedded) window.StudioHost.mount(modal, {
      id: STUDIO_ID, title: '服务器 GPU', navId: 'nav-studio-gpu', onClose: close, onSuspend, onResume,
    });
    else {
      document.body.appendChild(modal);
      if (typeof modal.showModal === 'function') modal.showModal();
      else modal.setAttribute('open', '');
    }
    find('close').focus();
    if (initialTab !== 'nodes' && tabs.includes(initialTab)) selectTab(initialTab);
    renderLogNodes();
    view.ready = loadNodes();
    return view.ready;
  };

  window.GpuClusterPanel = {
    open, mountTopbar, close: () => session?.close(),
    isOpen: () => session !== null && (!session.embedded || window.StudioHost.isMounted(session.modal)),
    renderSparklineSvg, evaluateLocalAlerts, seriesToCsv,
  };
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '服务器 GPU',
    navId: 'nav-studio-gpu',
    popoverId: 'gpu-cluster',
    popoverLabel: '🧪 实验室 GPU 与防封号',
    popoverGroup: 'core',
    commandId: 'gpu-cluster',
    commandTitle: '打开实验室 GPU 算力与防封号面板',
    order: 10,
    open,
  });
  window.RAShellRegistry?.registerTopbarItem?.({
    id: 'gpu-pill',
    elementId: 'shell-gpu-pill',
    title: '服务器 GPU',
    slot: 'status',
    order: 40,
    mount: mountTopbar,
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountTopbar, {once: true});
  else mountTopbar();
})();
