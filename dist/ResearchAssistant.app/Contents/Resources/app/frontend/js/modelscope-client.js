// app/frontend/js/modelscope-client.js —— ModelScope 小模型市场前端
//
// 职责：
//   - 封装 /api/modelscope/{status,models,install,tasks/*}
//   - 搜索区 + 结果卡（GGUF 优先、能当聊天模型的排前面，其余折叠进「其它类型」）
//   - 点安装 → 卡片就地转进度态，1.5s 轮询任务详情，进终态即停
//   - available:false 时整块显示 hint 原文 + 重试，不留空白
//
// 约定：
//   - IIFE 包裹，只暴露 window.MSClient
//   - fetch 一律不 reject：统一 resolve {ok, data, error, httpStatus}。
//     网络错误 / 超时 / 后端没起 / 后端回 ok:false 都由 UI 显式显示，不静默
//   - 幂等：监听 ra:assembled 初始化；重复调用只会重新绑定到最新根元素并清掉旧轮询，
//     不会产生重复 DOM，也不会在同一个元素上叠事件

(function () {
  'use strict';

  // ── 接口 ──

  const API = {
    status:  '/api/modelscope/status',
    models:  '/api/modelscope/models',
    install: '/api/modelscope/install',
    task:    (id) => `/api/modelscope/tasks/${encodeURIComponent(id)}`,
    cancel:  (id) => `/api/modelscope/tasks/${encodeURIComponent(id)}/cancel`,
  };

  const POLL_MS = 1500;        // 任务轮询间隔
  const TIMEOUT_MS = 20000;    // 单次请求超时
  const LOG_TAIL = 200;        // 每次拉取的日志行数
  const MAX_POLL_FAIL = 3;     // 连续几次轮询失败后放弃并提示
  const FINAL = ['success', 'error', 'cancelled'];   // 终态：进了就不再轮询

  // ── 状态 ──

  let _root = null;        // 当前绑定的根元素（#ms-market）
  let _tasks = {};         // model_id -> 最近一次任务快照
  let _timers = {};        // model_id -> timeout id
  let _pollFails = {};     // model_id -> 连续轮询失败次数
  let _otherOpen = false;  // 「其它类型」是否展开
  let _seq = 0;            // 卡片 id 自增

  // ── 网络层 ──

  /** 失败原因转人话 */
  function _errText(e) {
    const raw = (e && e.message) ? e.message : String(e);
    if (/Failed to fetch|fetch failed|NetworkError|load failed/i.test(raw)) {
      return '连不上后端（服务可能没启动）：' + raw;
    }
    return raw;
  }

  /**
   * 统一请求。永远 resolve，不 reject。
   * @returns {Promise<{ok:boolean, data:object|null, error:string|null, httpStatus:number}>}
   */
  async function _request(url, opts) {
    const o = opts || {};
    const init = { method: o.method || 'GET', headers: {} };
    if (o.body) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(o.body);
    }

    const ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    if (ctl) init.signal = ctl.signal;
    const timer = ctl ? setTimeout(() => ctl.abort(), o.timeout || TIMEOUT_MS) : null;

    try {
      const resp = await fetch(url, init);
      let data = null;
      try {
        data = await resp.json();
      } catch (e) {
        data = null;   // 非 JSON 响应（如网关 502 的 HTML 错误页）
      }
      if (timer) clearTimeout(timer);

      if (!resp.ok) {
        const msg = (data && (data.error || data.detail)) || `HTTP ${resp.status}`;
        return { ok: false, data: data, error: msg, httpStatus: resp.status };
      }
      // 注意：后端把「任务不存在」这类也用 HTTP 200 + {ok:false, error:...} 返回
      if (data && data.ok === false) {
        return { ok: false, data: data, error: data.error || '后端返回失败（没给原因）', httpStatus: resp.status };
      }
      if (!data) {
        return { ok: false, data: null, error: '响应不是合法 JSON', httpStatus: resp.status };
      }
      return { ok: true, data: data, error: null, httpStatus: resp.status };
    } catch (e) {
      if (timer) clearTimeout(timer);
      const aborted = e && e.name === 'AbortError';
      return {
        ok: false,
        data: null,
        httpStatus: 0,
        error: aborted
          ? `请求超时（${Math.round((o.timeout || TIMEOUT_MS) / 1000)} 秒没响应）`
          : _errText(e),
      };
    }
  }

  function status() {
    return _request(API.status, { timeout: 8000 });
  }

  function search(opts) {
    const o = opts || {};
    const q = encodeURIComponent(o.q == null ? '' : String(o.q));
    const limit = Number(o.limit) || 20;
    const maxGb = o.maxGb == null || o.maxGb === '' ? 0 : Number(o.maxGb);
    return _request(`${API.models}?q=${q}&limit=${limit}&max_gb=${maxGb}`);
  }

  function install(modelId, tag) {
    const body = { model_id: modelId };
    if (tag) body.tag = tag;
    return _request(API.install, { method: 'POST', body: body, timeout: 30000 });
  }

  function task(id) {
    return _request(`${API.task(id)}?log_tail=${LOG_TAIL}`);
  }

  function cancel(id) {
    return _request(API.cancel(id), { method: 'POST', timeout: 10000 });
  }

  // ── 初始化（幂等） ──

  function _el(id) {
    return (_root || document).querySelector('#' + id);
  }

  function init() {
    const root = document.getElementById('ms-market');
    if (!root) return;                       // 组件还没挂上

    // 同一个元素已经绑过 → 直接返回，别重复绑事件、也别把搜索再打一遍
    if (_root === root && root.dataset.msBound === '1') return;
    _stopAllPoll();
    if (_root) _root.dataset.msBound = '0';
    _root = root;
    root.dataset.msBound = '1';

    const btn = _el('ms-search-btn');
    if (btn) btn.addEventListener('click', doSearch);

    const q = _el('ms-q');
    if (q) q.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); doSearch(); }
    });

    const sel = _el('ms-max-gb');
    if (sel) sel.addEventListener('change', doSearch);

    const retry = _el('ms-retry-btn');
    if (retry) retry.addEventListener('click', () => bootstrap());

    const toggle = _el('ms-other-toggle');
    if (toggle) toggle.addEventListener('click', toggleOther);

    // 卡片是重渲染出来的，统一在根上委托
    root.addEventListener('click', onRootClick);

    bootstrap();
  }

  document.addEventListener('ra:assembled', init);
  if (document.readyState === 'complete') init();

  // ── 状态检测 ──

  async function bootstrap() {
    const state = _el('ms-search-state');
    if (state) {
      state.hidden = false;
      state.className = 'ms-search-state';
      state.textContent = '正在检测 ModelScope…';
    }

    const r = await status();
    if (!_root) return;                        // 期间被重新挂载，交给新的 init

    if (!r.ok) return showOffline('状态检测失败：' + r.error);
    const d = r.data || {};
    if (!d.available) return showOffline(d.hint || 'ModelScope 暂不可用（后端没给原因）');

    showOnline(d);
    await doSearch();
  }

  function showOffline(hint) {
    const hintEl = _el('ms-offline-hint');
    if (hintEl) hintEl.textContent = hint;     // 原文照贴
    const box = _el('ms-offline');
    if (box) box.hidden = false;
    const body = _el('ms-body');
    if (body) body.hidden = true;
    const mode = _el('ms-mode');
    if (mode) mode.hidden = true;
  }

  function showOnline(d) {
    const box = _el('ms-offline');
    if (box) box.hidden = true;
    const body = _el('ms-body');
    if (body) body.hidden = false;
    const mode = _el('ms-mode');
    if (mode) {
      mode.hidden = false;
      mode.textContent = d.mode === 'sdk' ? 'SDK 模式' : 'HTTP 模式';
      mode.title = d.hint || '';
    }
  }

  // ── 搜索 ──

  async function doSearch() {
    if (!_root) return;
    const qEl = _el('ms-q');
    const selEl = _el('ms-max-gb');
    const state = _el('ms-search-state');
    const btn = _el('ms-search-btn');

    const q = qEl ? String(qEl.value).trim() : '';
    const maxGb = selEl ? Number(selEl.value) : 0;

    if (btn) btn.disabled = true;
    if (state) {
      state.hidden = false;
      state.className = 'ms-search-state';
      state.textContent = '搜索中…';
    }

    const r = await search({ q: q, limit: 20, maxGb: maxGb });

    if (btn) btn.disabled = false;
    if (!_root) return;

    if (!r.ok) {
      render([], '搜索失败，没有结果');
      if (state) {
        state.hidden = false;
        state.className = 'ms-search-state err';
        state.textContent = '搜索失败：' + r.error;
      }
      toast('搜索失败：' + r.error, 'error');
      return;
    }

    const d = r.data || {};
    if (d.available === false) {
      render([], null);
      return showOffline(d.hint || 'ModelScope 暂不可用（后端没给原因）');
    }

    const models = Array.isArray(d.models) ? d.models : [];
    render(models, null, d);

    if (state) {
      const gb = Number(d.filtered_by_gb) || 0;
      const dropped = Number(d.dropped_by_size) || 0;
      const total = Number(d.total_unfiltered) || 0;
      if (gb > 0 && dropped > 0) {
        // 体积上限把结果全滤空时，单纯说"没搜到"会被当成功能坏了。
        // 把真实原因和"怎么放宽"讲清楚。
        state.textContent = models.length
          ? `共 ${models.length} 个结果（已过滤掉 ${dropped} 个大于 ${gb} GB 的）`
          : `搜到 ${total} 个，但都超过 ${gb} GB 被过滤了 —— 把体积上限调大，或换个关键词（如 Qwen3-0.6B / Qwen2.5-1.5B）`;
        if (!models.length) state.classList.add('ms-warn');
        else state.classList.remove('ms-warn');
      } else {
        state.classList.remove('ms-warn');
        state.textContent = `共 ${models.length} 个结果` + (gb > 0 ? `（≤ ${gb} GB）` : '');
      }
    }
  }

  // ── 渲染 ──

  function isChatModel(m) {
    const list = [m.task].concat(Array.isArray(m.tasks) ? m.tasks : []).filter(Boolean).map(String);
    return list.some((t) => t.indexOf('text-generation') !== -1);
  }

  // GGUF 排前面，其次按下载量
  function byPriority(a, b) {
    const ga = a.is_gguf ? 1 : 0;
    const gb = b.is_gguf ? 1 : 0;
    if (ga !== gb) return gb - ga;
    return (Number(b.downloads) || 0) - (Number(a.downloads) || 0);
  }

  function render(models, errText, meta) {
    const host = _el('ms-results');
    const other = _el('ms-other');
    if (!host || !other) return;

    const chat = [];
    const rest = [];
    for (const m of models) (isChatModel(m) ? chat : rest).push(m);
    chat.sort(byPriority);
    rest.sort(byPriority);

    host.innerHTML = '';
    if (chat.length) {
      chat.forEach((m) => host.appendChild(buildCard(m)));
    } else {
      const dropped = Number(meta && meta.dropped_by_size) || 0;
      const gb = Number(meta && meta.filtered_by_gb) || 0;
      const msg = errText
        || (models.length ? '这批结果里没有能当聊天模型用的，都在下面的「其它类型」里'
        : dropped > 0
          ? `搜到的 ${Number(meta.total_unfiltered) || 0} 个模型都超过 ${gb} GB —— 把体积上限调大，或搜更小的（如 Qwen3-0.6B）`
          : '没搜到模型，换个关键词试试');
      host.innerHTML = '<div class="mm-empty">' + esc(msg) + '</div>';
    }

    other.innerHTML = '';
    rest.forEach((m) => other.appendChild(buildCard(m)));

    const toggle = _el('ms-other-toggle');
    const label = _el('ms-other-label');
    if (toggle) toggle.hidden = rest.length === 0;
    if (label) {
      label.textContent = ( _otherOpen ? '▾ ' : '▸ ' ) +
        `其它类型（${rest.length}）—— embedding / 图像 / 语音等，不能直接当聊天模型`;
    }
    if (other) other.hidden = !_otherOpen || rest.length === 0;

    // 重渲染后把已知任务态贴回去（正在跑的/跑完的）
    for (const mid of Object.keys(_tasks)) {
      const card = findCard(mid);
      if (card) applyTask(card, _tasks[mid]);
    }
  }

  function buildCard(m) {
    const card = document.createElement('div');
    card.className = 'ms-card' + (m.is_gguf ? '' : ' need-convert');
    card.dataset.modelId = m.model_id;

    const title = m.name || m.raw_name || m.model_id;
    // task 与 tasks[0] 通常是同一个值（后端两个字段都给），不去重会显示成
    // "text-generation / text-generation"
    const tags = [m.task].concat(Array.isArray(m.tasks) ? m.tasks : [])
      .filter(Boolean)
      .filter((t, i, a) => a.indexOf(t) === i);
    const desc = (m.description && m.description !== title) ? m.description : '';

    card.innerHTML = `
      <div class="ms-card-head">
        <div class="ms-card-titles">
          <span class="ms-name">${esc(title)}</span>
          <span class="ms-raw">${esc(m.model_id)}</span>
        </div>
        <span class="ms-badge ${m.is_gguf ? 'ok' : 'warn'}">${m.is_gguf ? 'GGUF 可直接用' : '需转换，可能失败'}</span>
      </div>
      <div class="ms-card-meta">
        <span>${esc(m.size_text || '体积未知')}</span>
        <span>下载 ${esc(fmtNum(m.downloads))}</span>
        <span class="ms-tag">${esc(tags.join(' / ') || '未标注类型')}</span>
      </div>
      ${desc ? `<div class="ms-desc">${esc(desc)}</div>` : ''}
      <div class="ms-card-foot">
        <button class="mm-btn ${m.is_gguf ? 'primary' : ''}" data-ms-install="${esc(m.model_id)}">安装</button>
      </div>
      <div class="ms-progress" hidden>
        <div class="mm-progress-track"><div class="mm-progress-fill"></div></div>
        <div class="ms-progress-meta"><span class="ms-stage">—</span><span class="ms-pct">—</span></div>
        <div class="ms-extra" hidden></div>
        <div class="ms-log" hidden></div>
        <div class="ms-foot-btns"></div>
      </div>
      <div class="ms-error" hidden></div>
    `;
    return card;
  }

  function toggleOther() {
    _otherOpen = !_otherOpen;
    const other = _el('ms-other');
    const toggle = _el('ms-other-toggle');
    const label = _el('ms-other-label');
    if (other) other.hidden = !_otherOpen;
    if (toggle) {
      const n = other ? other.querySelectorAll('.ms-card').length : 0;
      toggle.hidden = n === 0;
    }
    if (label) {
      const n = other ? other.querySelectorAll('.ms-card').length : 0;
      const name = n ? `其它类型（${n}）—— embedding / 图像 / 语音等，不能直接当聊天模型`
                     : '其它类型（0）';
      label.textContent = (_otherOpen ? '▾ ' : '▸ ') + name;
    }
  }

  // ── 事件委托 ──

  function onRootClick(e) {
    const t = e.target;
    if (!t || !t.closest) return;

    const installBtn = t.closest('[data-ms-install]');
    if (installBtn) {
      doInstall(installBtn.dataset.msInstall, installBtn);
      return;
    }
    const cancelBtn = t.closest('[data-ms-cancel]');
    if (cancelBtn) {
      doCancel(cancelBtn.dataset.msCancel);
      return;
    }
    const logBtn = t.closest('[data-ms-log]');
    if (logBtn) {
      const card = logBtn.closest('.ms-card');
      if (card) toggleLog(card, logBtn);
    }
  }

  function toggleLog(card, btn) {
    const log = card.querySelector('.ms-log');
    if (!log) return;
    const show = log.hidden;
    log.hidden = !show;
    if (show) log.scrollTop = log.scrollHeight;
    if (btn) btn.textContent = show ? '收起日志' : '日志';
  }

  // ── 安装 ──

  function findCard(modelId) {
    if (!_root) return null;
    const cards = _root.querySelectorAll('.ms-card');
    for (let i = 0; i < cards.length; i++) {
      if (cards[i].dataset.modelId === modelId) return cards[i];
    }
    return null;
  }

  async function doInstall(modelId, btn) {
    const card = btn.closest('.ms-card');
    if (!card) return;

    const cur = _tasks[modelId];
    if (cur && FINAL.indexOf(cur.status) === -1) return;   // 已经在跑了

    btn.disabled = true;
    btn.textContent = '提交中…';
    clearError(card);

    const r = await install(modelId);
    if (!_root) return;

    if (!r.ok) {
      btn.disabled = false;
      btn.textContent = '安装';
      showError(card, r.error);
      toast('安装失败：' + r.error, 'error');
      return;
    }

    const d = r.data || {};
    if (!d.task_id) {
      btn.disabled = false;
      btn.textContent = '安装';
      showError(card, '后端没有返回 task_id，无法跟踪进度');
      return;
    }

    _pollFails[modelId] = 0;
    _tasks[modelId] = {
      id: d.task_id,
      model_id: d.model_id || modelId,
      tag: d.tag || '',
      status: d.status || 'queued',
      percent: 0, completed: 0, total: 0,
      stage: 'download', detail: '', error: null, log: [], elapsed_s: 0,
    };
    applyTask(card, _tasks[modelId]);
    toast('已开始安装 ' + (_tasks[modelId].tag || modelId), 'success');
    poll(modelId);
  }

  async function doCancel(taskId) {
    const r = await cancel(taskId);
    if (!_root) return;
    if (!r.ok) {
      toast('取消失败：' + r.error, 'error');
      return;
    }
    toast('已请求取消', 'info');
  }

  // ── 轮询 ──

  function poll(modelId) {
    clearTimer(modelId);
    const snap = _tasks[modelId];
    if (!snap || !snap.id) return;
    if (FINAL.indexOf(snap.status) !== -1) return;   // 终态不轮询

    _timers[modelId] = setTimeout(async () => {
      const s = _tasks[modelId];
      if (!s || !s.id) return;
      const r = await task(s.id);

      if (r.ok && r.data) {
        _pollFails[modelId] = 0;
        _tasks[modelId] = r.data;
        const card = findCard(modelId);
        if (card) applyTask(card, r.data);
      } else {
        // 拉取失败 ≠ 任务失败：计数，超过阈值才停并显示
        _pollFails[modelId] = (_pollFails[modelId] || 0) + 1;
        const card = findCard(modelId);
        if (_pollFails[modelId] >= MAX_POLL_FAIL) {
          if (card) {
            showError(card, `进度查询连续 ${MAX_POLL_FAIL} 次失败：${r.error}\n任务 id ${s.id}（可用 /api/modelscope/tasks/${s.id} 查）`);
            const log = card.querySelector('.ms-log');
            if (log) log.hidden = false;
          }
          return;    // 不再排下一轮
        }
        if (card) {
          const st = card.querySelector('.ms-stage');
          if (st) st.textContent += `（进度查询失败：${r.error}）`;
        }
      }

      const cur = _tasks[modelId];
      if (cur && FINAL.indexOf(cur.status) === -1) poll(modelId);
    }, POLL_MS);
  }

  function clearTimer(modelId) {
    if (_timers[modelId]) {
      clearTimeout(_timers[modelId]);
      delete _timers[modelId];
    }
  }

  function _stopAllPoll() {
    for (const k of Object.keys(_timers)) clearTimer(k);
  }

  // ── 进度态渲染 ──

  function stageText(t) {
    if (t.status === 'success') return '已完成';
    if (t.status === 'cancelled') return '已取消';
    if (t.status === 'error') return '失败';
    const map = {
      download: '下载中',
      convert: '转换中',
      import: '导入 ollama',
      done: '已完成',
    };
    const base = map[t.stage] || (t.status === 'queued' ? '排队中' : '进行中');
    return t.detail ? base + '：' + t.detail : base;
  }

  function applyTask(card, t) {
    const prog = card.querySelector('.ms-progress');
    if (!prog) return;
    prog.hidden = false;

    const failed = t.status === 'error';
    const done = t.status === 'success';
    const pct = Math.max(0, Math.min(100, Number(t.percent) || 0));

    const fill = prog.querySelector('.mm-progress-fill');
    if (fill) {
      fill.style.width = (done ? 100 : pct) + '%';
      fill.className = 'mm-progress-fill' + (done ? ' success' : failed ? ' error' : '');
    }

    const stage = prog.querySelector('.ms-stage');
    if (stage) stage.textContent = stageText(t);

    const pctEl = prog.querySelector('.ms-pct');
    if (pctEl) pctEl.textContent = done ? '100%' : (pct ? pct.toFixed(0) + '%' : '—');

    const extra = prog.querySelector('.ms-extra');
    if (extra) {
      const bits = [t.tag, sizePair(t.completed, t.total), elapsed(t.elapsed_s)].filter(Boolean);
      extra.textContent = bits.join(' · ');
      extra.hidden = bits.length === 0;
    }

    // 日志
    const log = prog.querySelector('.ms-log');
    if (log && Array.isArray(t.log) && t.log.length) {
      log.textContent = t.log.join('\n');
      log.scrollTop = log.scrollHeight;
    }

    // 底部按钮：运行中可取消，日志可折叠（失败时默认展开）
    const foot = prog.querySelector('.ms-foot-btns');
    if (foot) {
      foot.innerHTML = '';
      if (t.id) {
        if (t.status === 'queued' || t.status === 'running') {
          const b = document.createElement('button');
          b.className = 'mm-btn danger';
          b.textContent = '取消';
          b.dataset.msCancel = t.id;
          foot.appendChild(b);
        }
        const hasLog = Array.isArray(t.log) && t.log.length > 0;
        if (hasLog || failed) {
          const b = document.createElement('button');
          b.className = 'mm-btn';
          b.dataset.msLog = '1';
          const open = failed;
          if (log) log.hidden = !open;
          b.textContent = open ? '收起日志' : '日志';
          foot.appendChild(b);
        }
      }
    }

    // 安装按钮态
    const installBtn = card.querySelector('[data-ms-install]');
    if (installBtn) {
      const active = !done && t.status !== 'error' && t.status !== 'cancelled';
      installBtn.disabled = active;
      installBtn.textContent = done ? '已安装' : active ? '安装中…' : '重装';
    }

    if (failed) {
      const msg = (t.error && String(t.error).trim())
        ? String(t.error)                                   // 原文照贴
        : failFromLog(t);
      showError(card, msg);
    } else if (t.status === 'cancelled') {
      showError(card, '已取消（已下载的文件可能仍留在磁盘上，需要时手动清理）');
    } else {
      clearError(card);
    }
  }

  /** error 字段为空时，从日志尾部兜底找原因（明确标出来源） */
  function failFromLog(t) {
    const lines = (Array.isArray(t.log) ? t.log : [])
      .map((l) => String(l).trim())
      .filter((l) => l && !/^\[\d{4}/.test(l) && !/^\d+%/.test(l));
    const tail = lines.slice(-5).join('\n');
    return tail
      ? '失败（后端 error 字段为空，以下是日志末尾）：\n' + tail
      : '失败（后端 error 字段为空，日志里也没有内容）';
  }

  function showError(card, msg) {
    const box = card.querySelector('.ms-error');
    if (!box) return;
    box.textContent = msg;
    box.hidden = false;
    box.dataset.msReal = '1';
  }

  function clearError(card) {
    const box = card.querySelector('.ms-error');
    if (!box) return;
    box.textContent = '';
    box.hidden = true;
    box.dataset.msReal = '';
  }

  // ── 工具 ──

  function toast(msg, type) {
    if (typeof showToast === 'function') showToast(msg, { type: type || 'info' });
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtNum(n) {
    const v = Number(n) || 0;
    if (v >= 100000000) return (v / 100000000).toFixed(1) + ' 亿';
    if (v >= 10000) return (v / 10000).toFixed(1) + ' 万';
    return String(v);
  }

  function fmtSize(bytes) {
    if (!bytes) return '';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    let n = bytes;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return n.toFixed(i >= 2 ? 1 : 0) + ' ' + units[i];
  }

  function sizePair(done, total) {
    if (!total) return '';
    return fmtSize(done) + ' / ' + fmtSize(total);
  }

  function elapsed(sec) {
    const s = Number(sec) || 0;
    if (!s) return '';
    if (s < 60) return s + ' 秒';
    return Math.floor(s / 60) + ' 分 ' + (s % 60) + ' 秒';
  }

  // ── 对外 API ──

  window.MSClient = {
    init: init,
    status: status,
    search: search,
    install: install,
    task: task,
    cancel: cancel,
    searchModels: doSearch,
    API: API,
  };
})();
