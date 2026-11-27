// app/frontend/js/health.js (A-014-1)
// 环境健康检查前端逻辑
//
// 本文件的失败方向约定：**检查没跑成 ≠ 环境正常**。
//   后端 5xx、或响应体不是约定形状时，一律显式渲染失败并透出后端给的原因，
//   绝不允许落进「checks 取不到 → 空列表 → 渲染成全绿或空白」这条路径。
//
// 后端契约（app/backend/server.py:218 `api_health`，已读码确认）：
//   GET /api/health → {"checks": [...], "summary": {total, ok, warnings,
//                                            errors, healthy, issues}}
//   **没有顶层 status 键**。原实现写的是 `if (data.status === 'ok')`，
//   读的是一个不存在的键 ⇒ 恒为 false ⇒ 健康徽章无论环境如何都显示
//   「⚠ 有问题」。现在改为读后端自己算好的 summary.errors / summary.warnings；
//   老后端没给 summary 时从 checks 逐条推导。

/**
 * 把后端错误响应里的**真实原因**取出来（FastAPI 惯例是 {"detail": ...}）。
 * 不用自己编一套「服务不可用」文案 —— 那样会把后端的具体故障抹平。
 */
async function describeHttpError(resp) {
  let raw = '';
  try { raw = await resp.text(); } catch (e) { /* 响应体读不出来就只报状态码 */ }
  let detail = '';
  if (raw) {
    try {
      const j = JSON.parse(raw);
      const d = j && (j.detail || j.error || j.message);
      detail = typeof d === 'string' ? d : (d ? JSON.stringify(d) : '');
    } catch (e) {
      detail = raw.slice(0, 200);   // 不是 JSON 就截断原文透出
    }
  }
  return `HTTP ${resp.status}${detail ? '：' + detail : ''}`;
}

/** fetch + 非 2xx 即失败。抛出的 message 里带后端给的原因。 */
async function fetchJsonStrict(url) {
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(await describeHttpError(resp));
  return resp.json();
}

async function checkHealth(containerId = 'health-results') {
  const container = document.getElementById(containerId);
  if (!container) return;

  container.innerHTML = '<div class="health-loading">正在检查环境...</div>';

  try {
    // resp.ok 必须查：后端 500 时 data.checks 是 undefined，
    // 旧代码会把它当「0 项检查」继续往下走，界面渲染成空白/全绿。
    const data = await fetchJsonStrict('/api/health');
    if (!data || typeof data !== 'object') {
      throw new Error('/api/health 返回体不是 JSON 对象');
    }

    // 兼容两种返回格式：{checks: [...]} 或直接数组
    let results = Array.isArray(data) ? data : data.checks;
    if (results !== undefined && !Array.isArray(results)) {
      throw new Error('/api/health 的 checks 不是数组（响应体形状变了）');
    }

    if (results && results.length === 0) {
      // 回退到 /setup/full-check 格式。
      // 只在 /api/health **本身成功**时才回退 —— 失败时回退会把故障洗成正常。
      const fbData = await fetchJsonStrict('/setup/full-check');
      if (!fbData || typeof fbData !== 'object' || Array.isArray(fbData)) {
        throw new Error('/setup/full-check 返回的不是检查结果字典');
      }
      results = Object.entries(fbData).map(([key, val]) => ({
        name: key,
        status: (val && val.status) || 'unknown',
        message: (val && val.message) || '',
        suggestion: null,
      }));
    }

    if (!results || results.length === 0) {
      // 两条路都没拿到任何一项。渲染成空白会被读成「一切正常」，所以显式报失败。
      throw new Error('后端没有返回任何检查项（checks 为空，/setup/full-check 也是空）');
    }

    renderHealthResults(container, results);
  } catch (e) {
    container.innerHTML = renderHealthFailure(e.message);
  }
}

/** 统一的失败渲染：说清「检查没跑成」+ 后端给的原因。 */
function renderHealthFailure(message) {
  return `<div class="health-item error">
    <span class="icon">✗</span>
    <span class="name">检查失败</span>
    <span class="message">${escapeHtml(message)}</span>
  </div>`;
}

/**
 * 渲染检查结果
 */
function renderHealthResults(container, results) {
  const statusIcons = { ok: '✓', warning: '⚠', warn: '⚠', error: '✗', unknown: '?' };
  const statusClass = { ok: 'ok', warning: 'warn', warn: 'warn', error: 'error' };

  container.innerHTML = results.map(r => {
    // ⚠ 原来这里写的是 `r.status || 'ok'` —— status 缺失/拼错时直接画成绿对勾。
    //   认不出来的状态一律当 unknown（? + 无 class），不冒充 ok。
    const status = r.status || 'unknown';
    const icon = statusIcons[status] || '?';
    const cls = statusClass[status] || '';
    return `
      <div class="health-item ${cls}">
        <span class="icon">${icon}</span>
        <span class="name">${escapeHtml(r.name || '')}</span>
        <span class="message">${escapeHtml(r.message || '')}</span>
        ${r.suggestion ? `<span class="suggestion">${escapeHtml(r.suggestion)}</span>` : ''}
      </div>
    `;
  }).join('');
}
/**
 * 从 /api/health 的响应体推导健康结论。
 *
 * 判据按可信度排序：
 *   1. 后端自己算好的 summary.errors / summary.warnings（server.py:222 调的
 *      HealthChecker.summary()，见 app/backend/health.py:190）
 *   2. 老后端没给 summary 时，从 checks 逐条数
 *   3. 两条路都拿不到证据 → known:false。**「不知道」不等于「健康」。**
 */
function healthVerdict(data) {
  const checks = (data && Array.isArray(data.checks)) ? data.checks : null;
  const summary = (data && data.summary && typeof data.summary === 'object') ? data.summary : null;

  let errors = (summary && typeof summary.errors === 'number') ? summary.errors : null;
  let warnings = (summary && typeof summary.warnings === 'number') ? summary.warnings : null;
  if (errors === null && checks) {
    errors = checks.filter(c => c && c.status === 'error').length;
  }
  if (warnings === null && checks) {
    // 渲染层同时认 warning / warn 两种写法，这里也两种都数
    warnings = checks.filter(c => c && (c.status === 'warning' || c.status === 'warn')).length;
  }
  if (errors === null || warnings === null) return { known: false, errors: null, warnings: null };
  const unknown = (summary && typeof summary.unknown === 'number') ? summary.unknown
    : checks ? checks.filter(c => !c || !['ok', 'error', 'warning', 'warn'].includes(c.status)).length : 0;
  return { known: true, errors, warnings, unknown };
}

/**
 * 显示环境状态徽章（紧凑显示）
 */
async function showHealthBadge(badgeId = 'health-badge') {
  const badge = document.getElementById(badgeId);
  if (!badge) return;

  try {
    // 同 checkHealth：resp.ok 必须查，否则 5xx 会被当成「没有 summary」
    // 而落到 known:false，或者更糟 —— 被读成环境正常。
    const data = await fetchJsonStrict('/api/health');
    const v = healthVerdict(data);

    if (!v.known) {
      badge.textContent = '✗ 状态未知';
      badge.title = '/api/health 既没给 summary 也没给 checks，无法判断环境状态';
      badge.className = 'health-badge error';
    } else if (v.errors > 0) {
      badge.textContent = `✗ ${v.errors} 项失败`;
      badge.title = `/api/health summary: ${v.errors} 项失败 / ${v.warnings} 项警告`;
      badge.className = 'health-badge error';
    } else if (v.warnings > 0) {
      badge.textContent = `⚠ ${v.warnings} 项警告`;
      badge.title = `/api/health summary: ${v.errors} 项失败 / ${v.warnings} 项警告`;
      badge.className = 'health-badge warn';
    } else if (v.unknown > 0) {
      badge.textContent = `? ${v.unknown} 项未确认`;
      badge.title = '部分能力尚未确认，可打开环境检查查看原因';
      badge.className = 'health-badge warn';
    } else {
      badge.textContent = '✓ 环境正常';
      badge.title = `/api/health summary: ${v.errors} 项失败 / ${v.warnings} 项警告`;
      badge.className = 'health-badge ok';
    }
  } catch (e) {
    // 检查没跑成就是失败。真实原因放 title —— 徽章太窄放不下整句。
    badge.textContent = '✗ 检查失败';
    badge.title = e.message;
    badge.className = 'health-badge error';
  }
}
