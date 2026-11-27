// app/frontend/js/monitor-panel.js —— 运行监控面板（A-051 ~ A-060）
//
// 职责：顶栏「监控」入口 + 面板逻辑（概览/告警/健康/日志/错误/技能/请求）
// 打开时 2s 轮询，关闭即停。

// ── 状态 ──

let _mpOpen = false;
let _mpTimer = null;
let _mpLastLogId = 0;
let _mpTab = 'logs';

// ── 入口 ──

function mpOpen() {
  const bg = document.getElementById('mp-bg');
  if (!bg) return;
  bg.classList.add('open');
  _mpOpen = true;
  _mpLastLogId = 0;
  const logEl = document.getElementById('mp-log');
  if (logEl) logEl.innerHTML = '';
  mpRefresh();
}

function mpClose() {
  const bg = document.getElementById('mp-bg');
  if (bg) bg.classList.remove('open');
  _mpOpen = false;
  clearTimeout(_mpTimer);
}

function mpSwitchTab(name) {
  _mpTab = name;
  document.querySelectorAll('.mp-tab[data-mp]').forEach((t) => {
    t.classList.toggle('active', t.dataset.mp === name);
  });
  ['logs', 'errors', 'skills', 'requests'].forEach((k) => {
    const el = document.getElementById('mp-tab-' + k);
    if (el) el.style.display = k === name ? (k === 'logs' ? 'flex' : 'block') : 'none';
  });
  mpRefresh();
}

// ── 轮询 ──

async function mpRefresh() {
  if (!_mpOpen) return;
  await Promise.allSettled([mpLoadOverview(), mpLoadTab()]);
  clearTimeout(_mpTimer);
  _mpTimer = setTimeout(mpRefresh, 2000);
}

async function mpLoadOverview() {
  try {
    const resp = await fetch('/api/monitor/overview');
    const d = await resp.json();

    setText('mp-uptime', _mpDuration(d.uptime_s));

    const reqErr = d.requests.error_rate;
    const reqEl = setText('mp-req', `${d.requests.total} / ${reqErr}%`);
    if (reqEl) reqEl.className = 'v ' + (reqErr >= 10 ? 'error' : reqErr >= 3 ? 'warn' : '');

    const latEl = setText('mp-lat', `${d.requests.p50_ms} / ${d.requests.p95_ms} ms`);
    if (latEl) latEl.className = 'v ' + (d.requests.p95_ms >= 3000 ? 'warn' : '');

    const llmEl = setText('mp-llm', `${d.llm.calls} / ${d.llm.avg_ms}ms`);
    if (llmEl) llmEl.className = 'v ' + (d.llm.error_rate >= 50 && d.llm.calls >= 3 ? 'error' : '');

    // 告警
    const alertsEl = document.getElementById('mp-alerts');
    if (alertsEl) {
      alertsEl.innerHTML = (d.alerts || [])
        .map(a => `<div class="mp-alert ${a.level}">⚠️ ${_mpEsc(a.text)}</div>`)
        .join('');
    }

    // 健康
    const healthEl = document.getElementById('mp-health');
    if (healthEl && d.health && d.health.checks) {
      healthEl.innerHTML = Object.entries(d.health.checks)
        .map(([k, c]) => `<span class="mp-health-item"><span class="dot ${c.ok ? 'ok' : 'bad'}"></span>${_mpEsc(k)}：${_mpEsc(c.detail || (c.ok ? '正常' : '异常'))}</span>`)
        .join('');
    }
  } catch (e) { /* 静默 */ }
}

function mpLoadTab() {
  if (_mpTab === 'logs') return mpLoadLogs();
  if (_mpTab === 'errors') return mpLoadErrors();
  if (_mpTab === 'skills') return mpLoadSkills();
  if (_mpTab === 'requests') return mpLoadRequests();
  return Promise.resolve();
}

// ── 日志（A-051 / A-057） ──

function _mpSelectedLevels() {
  return Array.from(document.querySelectorAll('.mp-lvl:checked')).map(c => c.value).join(',');
}

async function mpLoadLogs() {
  const host = document.getElementById('mp-log');
  if (!host) return;
  try {
    const levels = _mpSelectedLevels();
    const resp = await fetch(`/api/monitor/logs?level=${encodeURIComponent(levels)}&since_id=${_mpLastLogId}&limit=300`);
    const d = await resp.json();
    const logs = d.logs || [];
    if (!logs.length) return;

    const atBottom = host.scrollHeight - host.scrollTop - host.clientHeight < 60;
    for (const x of logs) {
      const row = document.createElement('div');
      row.className = 'row';
      row.innerHTML = `<span class="ts">${_mpEsc(x.ts)}</span><span class="lvl ${_mpEsc(x.level)}">${_mpEsc(x.level)}</span>${_mpEsc(x.message)}`;
      host.appendChild(row);
      _mpLastLogId = Math.max(_mpLastLogId, x.id);
    }
    // 日志行数上限（防内存涨）
    while (host.children.length > 800) host.removeChild(host.firstChild);
    if (atBottom) host.scrollTop = host.scrollHeight;
  } catch (e) { /* 静默 */ }
}

// 级别勾选变化 → 清屏重拉
document.addEventListener('change', (e) => {
  if (e.target && e.target.classList && e.target.classList.contains('mp-lvl')) {
    _mpLastLogId = 0;
    const host = document.getElementById('mp-log');
    if (host) host.innerHTML = '';
    mpLoadLogs();
  }
});

function mpClearLog() {
  _mpLastLogId = 0;
  const host = document.getElementById('mp-log');
  if (host) host.innerHTML = '';
}

async function mpExportLogs() {
  try {
    const resp = await fetch('/api/monitor/export/logs');
    const d = await resp.json();
    if (d.status !== 'ok') { showToast('导出失败', { type: 'error' }); return; }

    const blob = new Blob([d.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = d.filename || 'assistant-logs.txt';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { a.remove(); URL.revokeObjectURL(url); }, 100);
    showToast('已导出日志', { type: 'success' });
  } catch (e) {
    showToast('导出失败：' + (e && e.message ? e.message : e), { type: 'error' });
  }
}

// ── 错误聚合（A-055） ──

async function mpLoadErrors() {
  const host = document.getElementById('mp-tab-errors');
  if (!host) return;
  try {
    const resp = await fetch('/api/monitor/errors');
    const d = await resp.json();
    const errs = d.errors || [];
    if (!errs.length) {
      host.innerHTML = '<div class="mp-empty">没有捕获到错误 🎉</div>';
      return;
    }
    host.innerHTML = `
      <table class="mp-table">
        <thead><tr><th>类型</th><th>消息</th><th>次数</th><th>最近发生</th></tr></thead>
        <tbody>${errs.map(e => `
          <tr>
            <td class="mono">${_mpEsc(e.type)}</td>
            <td>${_mpEsc(e.message)}</td>
            <td class="${e.count >= 10 ? 'bad' : ''}">${e.count}</td>
            <td class="mono">${_mpEsc(e.last_ts)}</td>
          </tr>`).join('')}
        </tbody>
      </table>`;
  } catch (e) { /* 静默 */ }
}

// ── 技能统计（A-054） ──

async function mpLoadSkills() {
  const host = document.getElementById('mp-tab-skills');
  if (!host) return;
  try {
    const resp = await fetch('/api/monitor/overview');
    const d = await resp.json();
    const skills = d.skills || [];
    if (!skills.length) {
      host.innerHTML = '<div class="mp-empty">还没有 skill 调用记录（B 阶段接入后这里会有数据）</div>';
      return;
    }
    host.innerHTML = `
      <table class="mp-table">
        <thead><tr><th>Skill</th><th>调用</th><th>错误</th><th>平均耗时</th></tr></thead>
        <tbody>${skills.map(s => `
          <tr>
            <td class="mono">${_mpEsc(s.name)}</td>
            <td>${s.calls}</td>
            <td class="${s.errors ? 'bad' : ''}">${s.errors}</td>
            <td class="mono">${s.avg_ms} ms</td>
          </tr>`).join('')}
        </tbody>
      </table>`;
  } catch (e) { /* 静默 */ }
}

// ── 最近请求（A-052） ──

async function mpLoadRequests() {
  const host = document.getElementById('mp-tab-requests');
  if (!host) return;
  try {
    const resp = await fetch('/api/monitor/overview');
    const d = await resp.json();
    const reqs = (d.requests.recent || []).slice().reverse();
    if (!reqs.length) {
      host.innerHTML = '<div class="mp-empty">还没有请求记录</div>';
      return;
    }
    host.innerHTML = `
      <table class="mp-table">
        <thead><tr><th>时间</th><th>请求</th><th>状态</th><th>耗时</th></tr></thead>
        <tbody>${reqs.map(r => `
          <tr>
            <td class="mono">${_mpEsc(String(r.ts).slice(11))}</td>
            <td class="mono">${_mpEsc(r.method)} ${_mpEsc(r.path)}</td>
            <td class="${r.status >= 500 ? 'bad' : ''}">${r.status}</td>
            <td class="mono">${r.ms} ms</td>
          </tr>`).join('')}
        </tbody>
      </table>`;
  } catch (e) { /* 静默 */ }
}

// ── 工具 ──

function setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
  return el;
}

function _mpDuration(sec) {
  if (sec < 60) return sec + ' 秒';
  if (sec < 3600) return Math.floor(sec / 60) + ' 分 ' + (sec % 60) + ' 秒';
  return Math.floor(sec / 3600) + ' 时 ' + Math.floor((sec % 3600) / 60) + ' 分';
}

function _mpEsc(s) {
  return String(s === undefined || s === null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// Esc 关闭
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && _mpOpen) mpClose();
});

// 顶栏注入「监控」按钮
// 注意:本模块只服务于 components/monitor-panel.html 那一代组件(它用 #mp-bg)，
// 当前 index.html 的监控面板是内联的 #monitor-modal，由 chat.js 的 openMonitor() 驱动。
// 因此本文件**不**被 index.html 加载 —— 加载它会和 index.html 已有的 #btn-monitor 撞 id。
// 真要注入时也让开主 id，免得页面上出现两个「📊 监控」。
function mpInjectButton() {
  const actions = document.querySelector('.header-actions');
  if (!actions || document.getElementById('btn-monitor')) return;
  const btn = document.createElement('button');
  btn.id = document.getElementById('btn-monitor-side') ? 'btn-monitor-legacy' : 'btn-monitor';
  btn.title = '运行监控（日志 / 性能 / 错误）';
  btn.textContent = '监控';
  btn.addEventListener('click', mpOpen);
  actions.insertBefore(btn, actions.firstChild);
}

document.addEventListener('ra:assembled', mpInjectButton);
if (document.readyState === 'complete') mpInjectButton();
