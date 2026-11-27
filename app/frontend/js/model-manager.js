// app/frontend/js/model-manager.js —— 模型安装与管理（A-041 ~ A-049）
//
// 职责：设置面板「模型」Tab 的全部逻辑
//   - ollama 状态 + 安装引导（A-041）
//   - 拉取任务：进度轮询（A-042）/ 日志（A-043）/ 取消+续传（A-044）/ 并行（A-045）
//   - 已装模型管理：列表（A-046）/ 删除（A-047）/ 更新=重拉（A-048）/ 基准（A-049）
// 依赖：util.js 的 showToast

// ── 状态 ──

let _mmPollTimer = null;
let _mmTasksCache = [];     // 最近一次任务列表（判断是否要持续轮询）
let _mmCurrentTab = false;  // 设置面板当前是否停在「模型」Tab
// ⚠ 2026-10-06：安装 ollama 的任务 id（与「拉模型」的任务表是两套）。
//   null = 当前没有在跑的安装。
let _mmInstallTaskId = null;
let _mmInstallTimer = null;

// ── 初始化 ──

function mmInit() {
  mmLoadSuggestions();
  mmRefreshAll();

  // 设置面板切到「模型」Tab 时刷新
  document.addEventListener('click', (e) => {
    const tab = e.target && e.target.closest && e.target.closest('.settings-tabs .tab');
    if (tab && tab.dataset.tab === 'models') {
      _mmCurrentTab = true;
      mmRefreshAll();
      mmSchedulePoll();
    } else if (tab) {
      _mmCurrentTab = false;
    }
  });

  // 设置面板关闭时停轮询
  document.addEventListener('click', (e) => {
    const bg = document.getElementById('settings-modal');
    if (bg && e.target === bg) _mmCurrentTab = false;
  });
}

document.addEventListener('ra:assembled', mmInit);
if (document.readyState === 'complete') mmInit();

// ── 数据加载 ──

async function mmLoadSuggestions() {
  try {
    const resp = await fetch('/api/llm/pull/suggestions');
    const data = await resp.json();
    const sel = document.getElementById('mm-model-select');
    const hint = document.getElementById('mm-ram-hint');
    if (!sel || !data.models) return;
    // ⚠⚠ 2026-10-06：原来这里只渲染 `label · size`，
    //   后端算好的 `fits` / `why` 被**整个丢掉** ——
    //   而后端那条 `why` 写的是「装上去会开始 swap，速度掉到个位数，
    //   而界面不会自动告诉你这件事」。
    //   ⇒ 一条「本机装不下」的提示在**上一笔**就已经算好了，
    //   而用户看到的是一个**和装得下的长得一模一样**的下拉项。
    //   这是本项目第 7 次「载荷算对了却没投递」（前 6 次在聊天那条路）。
    sel.innerHTML = data.models.map(m => {
      const unfit = m.fits === false;
      const unknown = m.fits === null || m.ram_unknown;
      // ⚠ 装不下的**仍然留在下拉里**但标出来 —— 直接不列出来，
      //   用户会以为「这台机器没有这个模型可选」，
      //   而真因是「内存不够」。那正是「『不知道』不能渲染成『没有』」。
      const mark = unfit ? ' ⚠️装不下' : (unknown ? ' ·内存未知' : '');
      const title = m.why ? ` title="${_mmEsc(m.why)}"` : '';
      return `<option value="${_mmEsc(m.tag)}"${title}${unfit ? ' disabled' : ''}>` +
        `${_mmEsc(m.label)} · ${_mmEsc(m.size)}${mark}</option>`;
    }).join('');

    // 内存预算单独一行说 —— 它是**这一屏所有判断的依据**，
    // 藏在某个 option 的 title 里等于没说。
    if (hint) {
      if (data.ram_unknown) {
        hint.textContent = '读不到本机内存，下面的「装得下/装不下」暂不可信';
        hint.style.display = '';
      } else {
        hint.textContent =
          `本机物理内存 ${data.ram_total_gb}GB · 留给模型约 ${data.ram_budget_gb}GB` +
          `（已留 ${data.ram_reserve_gb}GB 给系统与应用）`;
        // ⚠⚠ 2026-10-06：**Apple Silicon 统一内存**那一句必须显示。
        //   实测本机 M4 Pro / 48GB —— GPU 与 CPU 共享同一块物理内存。
        //   ⇒ 「✓ 装得下」在 Mac 上**不是**「独占得到」，它同时意味着
        //     「Chrome/IDE 同时开着会挤它，挤过头开始 swap」，
        //     而 swap 的表现是**变慢**不是**报错** ——
        //     用户只会觉得「这机器怎么这么慢」。
        //   缺字段（老后端）时**不显示**：不知道就别装懂。
        const note = (data.memory_model_note || '').trim();
        if (data.memory_model === 'unified' && note) {
          hint.textContent += '　⚠ ' + note;
        }
        hint.style.display = '';
      }
    }
  } catch (e) { /* 忽略 */ }
}

async function mmRefreshAll() {
  await Promise.allSettled([mmLoadStatus(), mmLoadModels(), mmLoadTasks()]);
}

async function mmLoadStatus() {
  const dot = document.getElementById('mm-status-dot');
  const title = document.getElementById('mm-status-title');
  const sub = document.getElementById('mm-status-sub');
  const hint = document.getElementById('mm-install-hint');
  if (!dot) return;

  try {
    const resp = await fetch('/api/llm/ollama/status');
    const st = await resp.json();

    if (st.installed && st.running) {
      dot.className = 'mm-status-dot ok';
      title.textContent = `Ollama 运行中${st.version ? ' v' + st.version : ''}`;
      sub.textContent = st.models && st.models.length
        ? `已装 ${st.models.length} 个模型`
        : '还没有下载任何模型';
      if (hint) hint.style.display = 'none';
      _mmSetInstallRowVisible(false);   // 已经有 ollama 了，不需要装
    } else if (st.error) {
      // ⚠ 2026-10-03 修：探测**失败**被渲染成「已安装但未运行」。
      //
      // `app/installer/ollama.py::check_status` 的 `installed=True, running=False`
      // 有**两种**成因，字段上分不开，只能靠 `error`：
      //     · daemon 真的没起           → 处方是 `ollama serve`（对的）
      //     · `--version` 超时/二进制坏 → 处方完全不是重启（照做只会越错越乱）
      // 后端早就把 `error` 传出来了（`installer.py:293`），这里**从不读它**。
      //
      // ⇒ 有 error 就说「探测失败」并**原样给出后端的理由**，
      //   绝不翻成一句确定的「未运行」。
      dot.className = 'mm-status-dot error';
      title.textContent = 'Ollama 探测失败';
      sub.textContent = String(st.error) + '（这是探测结果，不是「未运行」）';
      if (hint) hint.style.display = 'none';
      // ⚠ 探测失败**不等于没装**，所以这里不显示安装按钮 ——
      //   在「不知道」的时候给一个会改系统的按钮，是最坏的一种误导。
      _mmSetInstallRowVisible(false);
    } else if (st.installed) {
      dot.className = 'mm-status-dot warn';
      title.textContent = 'Ollama 已安装但未运行';
      sub.textContent = '在终端执行 ollama serve，或重启 Ollama 应用';
      if (hint) hint.style.display = 'none';
      _mmSetInstallRowVisible(false);   // 已装但没跑，不是「没装」
    } else {
      dot.className = 'mm-status-dot error';
      title.textContent = '未检测到 Ollama';
      sub.textContent = '点上面的「自动安装」，或按下方指引手动装';
      // ⚠⚠ 2026-10-06：按钮显隐由**后端**的 `auto_install_supported` 决定。
      //   Linux/Windows 上没有免权限的装法（.exe 要管理员、install.sh 要 sudo），
      //   那两边这个按钮**不出现** —— 给一个点了必然报错的按钮，
      //   就是本项目专门治的「把人指到不存在的控件上」。
      //   判据：`!st.installed && st.auto_install_supported`，
      //   缺字段（老后端）时也**不显示** —— 不知道就说不知道，
      //   不能把「不知道能不能自动装」渲染成「可以」。
      _mmSetInstallRowVisible(st.auto_install_supported === true,
                              st.install_running === true);
      _mmSetSelfCheckRowVisible(true);   // 自检永远可点（它是只读的，没坏处）
      if (hint) {
        hint.style.display = 'block';
        // ⚠⚠ 2026-10-04 改：优先显示**后端下发的** `install_hint`
        //   （`GET /api/llm/ollama/status` 带回来的字段）。
        //
        //   原来这里是一整块**前端硬编码**，从不读后端那个字段 ——
        //   而后端 `app/installer/ollama.py::_install_hint()` 里
        //   才有关键事实（macOS 有 .pkg / brew / **zip** 三种装法，
        //   而 zip 装完二进制落在 `Contents/Resources/ollama`，
        //   很多人装完以为失败了就是因为它不在 `bin/` 也不在 `MacOS/`）。
        //
        //   ⇒ 两处各写一份指引的后果不只是「不同步」：
        //   **后端改得再好，这个界面一个字都不显示**。
        //   这与 `check_status` / `check_ollama_binary` 各写一份
        //   是同一族病（同一个问题、几个地方各说各话）。
        //
        //   后端那份是纯文本（含真实换行），所以转义后用 `white-space:
        //   pre-line` 保留排版；拿不到才退回下面这份兜底文案。
        const backendHint = (st.install_hint || '').trim();
        hint.innerHTML = backendHint
          ? '<b>安装 Ollama：</b><span class="mm-hint-pre">' +
            _mmEsc(backendHint) + '</span>'
          : `
          <b>安装 Ollama：</b><br>
          macOS：从 <a href="https://ollama.com/download" target="_blank" rel="noopener">ollama.com/download</a> 下载安装包<br>
          Linux：<code>curl -fsSL https://ollama.com/install.sh | sh</code><br>
          Windows：下载 <code>OllamaSetup.exe</code> 安装<br><br>
          安装后无需配置——本应用会自动连本机的 <code>127.0.0.1:11434</code>。
        `;
      }
    }
  } catch (e) {
    dot.className = 'mm-status-dot error';
    title.textContent = '状态检测失败';
    sub.textContent = String(e && e.message || e);
  }
}

// ── 自动安装 ollama（2026-10-06 新增） ──────────────────────
//
// 这一段的全部难点不在「怎么发请求」，在**别把没发生的事说成发生了**。
// 安装要下几百 MB、解压、搬进 /Applications，中间任何一步都可能失败；
// 而「跑完了」和「装好了」不是一回事 —— 这个项目反复治的就是这一族
// （扫描版 PDF 报「✅ 索引完成」而库里 0 块；模板每步 on_error: skip）。
//
// 三条不能省的语义：
//  ① 终态**原样显示后端的 status**，一个都不归一。
//     `already_installed`（本来就有，一个字节都没下）与 `success`
//     （下了几百 MB）必须是两句不同的话 —— 归一成一句「安装成功」
//     就是「把没做过的事说成做过」。
//  ② 装完之后**不自己下结论**，而是重新拉一次 `/api/llm/ollama/status`
//     让既有的渲染逻辑去判。真正的「装好了」由探测说了算，不由本函数说。
//  ③ 服务器没给 Content-Length 时 `percent` 恒 0（后端**不编**百分比）。
//     那个 0 在界面上和「卡住了」一模一样 ⇒ 要显示「已下 N 字节」。

const _MM_STEP_CN = {
  checking: '检查本机',
  downloading: '下载中',
  extracting: '解压中',
  moving: '安装到「应用程序」',
  verifying: '验证',
  done: '完成',
  queued: '排队中',
};

function _mmSetInstallRowVisible(v, running) {
  const row = document.getElementById('mm-install-row');
  if (!row) return;
  row.style.display = v ? 'flex' : 'none';
  const cancel = document.getElementById('mm-install-cancel');
  const btn = document.getElementById('mm-install-btn');
  if (!v) {
    if (cancel) cancel.style.display = 'none';
    // ⚠ 只有**没有任务在跑**时才把按钮放回可用。
    //   正在装的时候按钮必须保持禁用，否则用户能连点三次下三份。
    if (btn && !_mmInstallTaskId) btn.disabled = false;
    return;
  }
  // ⚠⚠ `running` 来自**后端**（`install_running`），不是本地那个
  //   `_mmInstallTaskId` —— 后者一刷新页面就没了，而服务端的下载线程
  //   还在跑。只看本地变量的话，刷新一下按钮就能再点一次，
  //   而点下去必然吃到「已经有一个安装在跑了」。
  const busy = running === true || !!_mmInstallTaskId;
  if (btn) btn.disabled = busy;
  if (cancel) cancel.style.display = busy ? 'inline-block' : 'none';
}

async function mmStartInstall() {
  if (_mmInstallTaskId) {
    showToast('已经有一个安装在跑了', { type: 'info' });
    return;
  }
  const btn = document.getElementById('mm-install-btn');
  if (btn) btn.disabled = true;
  const st = document.getElementById('mm-install-status');
  if (st) { st.className = 'mm-install-status'; st.textContent = '正在启动…'; }

  try {
    const resp = await fetch('/api/llm/ollama/install', { method: 'POST' });
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data || data.status !== 'ok') {
      throw new Error(_mmFailReason(data, resp));
    }
    _mmInstallTaskId = data.task.id;
    const cancel = document.getElementById('mm-install-cancel');
    if (cancel) cancel.style.display = 'inline-block';
    _mmRenderInstallTask(data.task);
    _mmPollInstall();
  } catch (e) {
    _mmSetInstallRowVisible(true);   // 失败要让用户能再点一次
    if (btn) btn.disabled = false;
    if (st) st.textContent = '';
    showToast('启动安装失败：' + String(e && e.message || e), { type: 'error' });
  }
}

async function mmCancelInstall() {
  if (!_mmInstallTaskId) return;
  try {
    const resp = await fetch(`/api/llm/ollama/install/${_mmInstallTaskId}/cancel`,
                            { method: 'POST' });
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data || data.status !== 'ok') {
      throw new Error(_mmFailReason(data, resp));
    }
    const st = document.getElementById('mm-install-status');
    if (st) st.textContent = '正在取消…';
  } catch (e) {
    showToast('取消失败：' + String(e && e.message || e), { type: 'error' });
  }
}

function _mmRenderInstallTask(t) {
  if (!t) return;
  const st = document.getElementById('mm-install-status');
  const track = document.getElementById('mm-install-bar-track');
  const bar = document.getElementById('mm-install-bar');
  const log = document.getElementById('mm-install-log');
  const btn = document.getElementById('mm-install-btn');
  const cancel = document.getElementById('mm-install-cancel');
  const stepCn = _MM_STEP_CN[t.step] || t.step || '';

  if (log && t.log && t.log.length) {
    log.style.display = 'block';
    log.textContent = t.log.join('\n');
    log.scrollTop = log.scrollHeight;
  }

  const running = (t.status === 'queued' || t.status === 'running');
  if (track) track.style.display = running || t.percent > 0 ? 'block' : 'none';
  if (bar) {
    // ⚠ `t.size_known=false` 时后端给 percent=0，**不许**在这里
    //   拿 completed/completed 自己算一个百分比出来 —— 那是把
    //   「不知道多大」渲染成「知道」。这一档改说字节数。
    const pct = t.size_known ? Math.max(0, Math.min(100, t.percent || 0)) : 0;
    bar.style.width = pct + '%';
    bar.className = 'mm-progress-fill'
      + (t.status === 'success' ? ' success' : '')
      + (t.status === 'error' ? ' error' : '');
  }

  if (st) {
    st.className = 'mm-install-status'
      + (t.size_known ? '' : ' unknown');
    if (running) {
      st.textContent = t.size_known
        ? `${stepCn} ${(t.percent || 0).toFixed(0)}%`
        : `${stepCn} · 已下 ${_mmBytes(t.completed)}`;
    } else {
      st.textContent = _mmInstallTerminalText(t);
    }
  }
  if (btn) btn.disabled = running;   // 运行时禁用，结束后放开（两个方向都要写）
  if (cancel) cancel.style.display = running ? 'inline-block' : 'none';
}

/**
 * 终态文案。**一个状态都不在这里归一。**
 * ⚠ 这段话写长一点是有意的：它是本项目反复踩的那族的正面写法 ——
 *   「跑完了」与「装好了」分开、「取消了」与「失败了」分开、
 *   「本来就有」与「刚装好」分开。三组在界面上长得一模一样的话，
 *   就是在骗人。
 */
function _mmInstallTerminalText(t) {
  switch (t.status) {
    case 'success':
      return '已装好。双击「应用程序」里的 Ollama.app 让它跑起来，然后点「刷新」。';
    case 'already_installed':
      // ⚠ 关键：这句话**必须**与 success 不同 —— 它一个字节都没下载。
      return '本来就已经装好了，没下载任何东西。';
    case 'unsupported':
      return '这个系统没有免权限的自动装法，请按上面的指引手动装。';
    case 'cancelled':
      return '已取消，没有改动任何东西。';
    case 'error':
      // 后端的 error 已经写清是哪一道失败（下载/解压/搬运/验证），
      // 原样显示，别在这里再翻一遍。
      return '没装上：' + String(t.error || '（后端没给原因）');
    default:
      return '状态：' + String(t.status);
  }
}

function _mmBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + ' KB';
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
  return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

/**
 * 「测试嵌入后端」—— 语义检索为什么搜不到，此刻**第一次能自己回答**。
 *
 * ⚠ 这一段全部的难点还是同一件事：**四种状态的处方互相矛盾**，
 *   界面上长得一样就等于没分。
 *     ok            → 可用（但要补一句「向量还是空的」，否则被读成已修好）
 *     unavailable   → 去起服务
 *     unknown_model → 去 pull
 *     load_failed   → ⚠ **不是模型太大**（真机实测：那一句 "out of memory"
 *                     是 GPU 拿不到时的伪装，换小模型/调上下文全都没用）
 *
 * ⚠ 颜色也跟状态走：后端已经给了 `fix`（该做什么）与 `error`（真实原话），
 *   这里**原样显示**，绝不自己再翻译一遍 ——
 *   翻一遍就会把「GPU 崩了」又变回「模型太大」。
 */
async function mmCheckEmbedBackend() {
  const btn = document.getElementById('mm-embed-check');
  const out = document.getElementById('mm-embed-result');
  if (btn) btn.disabled = true;
  if (out) { out.className = 'mm-install-status'; out.textContent = '正在试打一条（会加载模型，要一会儿）…'; }

  try {
    const resp = await fetch('/api/llm/embed/health');
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data) {
      throw new Error('后端没返回内容（HTTP ' + resp.status + '）');
    }
    if (!out) return;

    if (data.state === 'ok') {
      out.className = 'ok';
      out.textContent = '✅ 后端可用'
        + (data.backend ? '（' + data.backend + '）' : '')
        + (data.dim ? ' · 维度 ' + data.dim : '')
        + (data.note ? '　' + data.note : '');
      return;
    }
    // ⚠ 失败：把后端的**原话**与**处方**都摆出来，不做概括。
    out.className = data.gpu_failure ? 'bad' : 'warn';
    let s = '⚠ ' + (data.state || '未知状态');
    if (data.backend) s += '（后端 ' + data.backend + '）';
    if (data.error) s += '：' + String(data.error).replace(/\s+/g, ' ').slice(0, 300);
    if (data.fix) s += '　→ ' + data.fix;
    out.textContent = s;
  } catch (e) {
    if (out) {
      out.className = 'bad';
      out.textContent = '⚠ 探针请求失败：' + String(e && e.message || e);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

/**
 * 生成吞吐体检（2026-10-06）。
 *
 * ⚠ 这一段的两条纪律：
 *  ① **不把「读不到」渲染成有值。** 后端 `unknown` 里的项（KV cache 量化、
 *     Flash Attention、默认上下文、并行槽位）全在 serve 启动时由环境变量定，
 *     API 一个都不返回。显示默认值（OLLAMA_KV_CACHE_TYPE 默认 f16）
 *     会让界面上写着「KV cache=f16」而用户从没设过 —— 假绿灯，
 *     且用户会照着去调一个根本没开的开关。所以那一块**只说读不到**。
 *  ② **有值不等于可信。** `insufficient_sample` 态下 decode_tps 是个真数，
 *     但样本太少（首 token 含额外调度开销）⇒ 必须显式标注不可信，
 *     不能当成「慢」来给处方。
 */
/**
 * 系统自检（2026-10-06）。
 *
 * 为什么有它：装完 app 打开是一张白纸 —— 没论文、没模型、不知道点哪。
 * 这三件事此前没有任何一屏汇总，且「没配置」与「配错了」长得一模一样。
 *
 * ⚠ 三条纪律：
 *  ① **只读**。它只回答「缺什么、去哪补」，不代替「自动安装」与「导入 PDF」。
 *     自检顺手把事情做了 ⇒ 用户不知道自己的数据被动了。
 *  ② **「读不到」不许渲染成「有」或「没有」**。三处探测各自的失败口径不同
 *     （ollama 是本地进程、嵌入后端要加载 1.1GB 模型），
 *     拿不到时写「没测到」，不写「没有」。
 *  ③ 每项都必须给**可执行的下一步**，说不出下一步的项说明它没测出什么，
 *     那就不该列出来。
 */
function _mmSelfcheckRow(okState, label, detail, action) {
  const mark = okState === null ? '⚪' : (okState ? '✅' : '⚠️');
  let html = '<div style="margin-bottom:7px">' + mark + ' <b>' + _mmEsc(label) + '</b>'
    + '<span style="opacity:.85">　' + _mmEsc(detail) + '</span>';
  if (action) {
    html += '<br><span style="opacity:.75;padding-left:1.2em">→ ' + _mmEsc(action) + '</span>';
  }
  return html + '</div>';
}

function _mmEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

async function mmSelfCheck() {
  const btn = document.getElementById('mm-selfcheck-btn');
  const st = document.getElementById('mm-selfcheck-status');
  const box = document.getElementById('mm-selfcheck-box');
  if (btn) btn.disabled = true;
  if (st) { st.className = 'mm-install-status'; st.textContent = '检查中…'; }
  if (box) box.style.display = 'none';

  const rows = [];
  let 缺项 = 0;

  // ── ① Ollama：本地进程探测
  let stt = null, ollamaErr = null;
  try {
    const r = await fetch('/api/llm/ollama/status');
    stt = await r.json();
  } catch (e) {
    ollamaErr = String(e && e.message || e);
  }
  if (!stt) {
    rows.push(_mmSelfcheckRow(null, 'Ollama',
      '这次没测到（' + (ollamaErr || '后端没响应') + '）', '看 logs/ 目录里的启动日志'));
  } else if (stt.error) {
    // ⚠ 探测失败 ≠ 未安装。前者是「问不到」，后者是「问到了，没有」。
    //   这两个曾被渲染成同一句「未运行」，处方完全不同。
    rows.push(_mmSelfcheckRow(null, 'Ollama',
      '探测失败：' + stt.error, '这是探测本身失败，不是「没装」——照上面的原因排查'));
  } else if (!stt.installed) {
    缺项++;
    rows.push(_mmSelfcheckRow(false, 'Ollama', '没装',
      '点上方「自动安装 Ollama」，或自己装：https://ollama.com/download'));
  } else if (!stt.running) {
    缺项++;
    rows.push(_mmSelfcheckRow(false, 'Ollama', '装了但没运行',
      '在终端跑 `ollama serve`'));
  } else {
    rows.push(_mmSelfcheckRow(true, 'Ollama',
      '运行中' + (stt.version ? ' v' + stt.version : ''), null));
  }

  // ── ② 有没有可用的生成模型
  const 模型 = (stt && stt.models) || [];
  if (!stt || ollamaErr) {
    rows.push(_mmSelfcheckRow(null, '生成模型', '没测到（ollama 那一步就没成）', null));
  } else if (!模型.length) {
    缺项++;
    rows.push(_mmSelfcheckRow(false, '生成模型', '一个都没有',
      '下面「下载模型」区里拉一个；4B 起步约 2.5GB'));
  } else {
    rows.push(_mmSelfcheckRow(true, '生成模型', '有 ' + 模型.length + ' 个', null));
  }

  // ── ③ 论文库（这屏不查，交给 📚 面板；这里只提示别让人干等）
  rows.push(_mmSelfcheckRow(null, '论文库',
    '这一屏不查', '点左侧 📚 论文库，能看到全文索引与向量索引**分别**的状态'));

  if (box) {
    box.innerHTML = '<div class="mm-note" style="margin-top:6px">系统自检</div>'
      + '<div style="font-size:12px">' + rows.join('') + '</div>';
    box.style.display = 'block';
  }
  if (st) {
    st.className = 缺项 ? 'warn' : 'ok';
    st.textContent = 缺项 ? ('还差 ' + 缺项 + ' 项') : '齐了，可以开始用';
  }
  if (btn) btn.disabled = false;
}

/** 自检按钮的显隐：ollama 状态一加载就决定（与安装按钮同一套口径）。 */
function _mmSetSelfCheckRowVisible(v) {
  const row = document.getElementById('mm-selfcheck-row');
  if (row) row.style.display = v ? '' : 'none';
}

function _mmFmtNum(v, digits) {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  return Number(v).toFixed(digits === undefined ? 2 : digits);
}

function _mmRenderThroughput(data) {
  const box = document.getElementById('mm-throughput-box');
  if (!box) return;
  const m = data.measured || {};
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  const rows = [];
  if (m.decode_tps !== null && m.decode_tps !== undefined) {
    rows.push(['生成速度（decode）', _mmFmtNum(m.decode_tps) + ' tok/s', true]);
  } else {
    rows.push(['生成速度（decode）', '—（这次没测到）', false]);
  }
  // ⚠⚠ prefill 缺失时**这一行也要渲染**，只是值是「—」。
  //   原来写成 `if (prefill_tps != null) rows.push(...)` ——
  //   于是「没测到」与「压根没这一项」在界面上长得一模一样：
  //   那一行整个消失。用户看不出 prefill 是没测到还是没这回事。
  //   「缺失不解析成默认值」的界面形态：缺的那项必须**在，但明说缺**。
  rows.push(m.prefill_tps !== null && m.prefill_tps !== undefined
    ? ['读入速度（prefill）', _mmFmtNum(m.prefill_tps) + ' tok/s', true]
    : ['读入速度（prefill）', '—（这次没测到）', false]);
  rows.push(['量化格式', m.quantization_level || '—（读不到）', !!m.quantization_level]);
  rows.push(['参数量', m.parameter_size || '—（读不到）', !!m.parameter_size]);
  // ⚠ 以下三行**永远渲染**，缺的是值不是行 —— 见上面 prefill 那条的同类理由
  rows.push(m.model_file_size_gb !== null && m.model_file_size_gb !== undefined
    ? ['权重占用', _mmFmtNum(m.model_file_size_gb) + ' GB', true]
    : ['权重占用', '—（读不到）', false]);
  rows.push(m.declared_context_length
    ? ['模型声明上下文', m.declared_context_length.toLocaleString() + ' token', true]
    : ['模型声明上下文', '—（读不到）', false]);
  if (m.eval_count !== null && m.eval_count !== undefined) {
    rows.push(['本次样本', m.eval_count + ' token', true]);
  } else {
    rows.push(['本次样本', '—（没测到）', false]);
  }
  // ⚠ 预热与 /api/show 的失败**也要说**，不能静默丢掉。
  //   实测（2026-10-06 真打 bge-m3）：warm=false + warm_error=HTTP 400，
  //   而这**正是**「不支持 chat」的先兆 —— 预热就已经被拒了。
  //   只报「量不了生成吞吐」而不说预热就失败，用户会以为是随机故障。
  if (m.warm === false) {
    rows.push(['预热', '失败' + (m.warm_error ? '（' + m.warm_error + '）' : ''), false]);
  }
  if (m.show_error) {
    rows.push(['模型信息', '读不到（' + m.show_error + '）', false]);
  }
  const sp = m.time_split_pct || {};
  // ⚠ 同理：decode 占比缺失时整行消失 ⇒ 改成永远显示，缺的是**值**不是**行**
  rows.push(['时间去向',
    (sp.decode === null || sp.decode === undefined) ? '—（没拿到分段耗时）'
      : ('生成 ' + sp.decode + '%　读入 ' + _pct(sp.prefill)
         + '　加载 ' + _pct(sp.load) + '　其它 ' + _pct(sp.overhead)),
    sp.decode !== null && sp.decode !== undefined]);

  let h = '<div class="mm-note" style="margin-top:8px">'
    + '<b>实测</b>（这次真跑出来的）</div>';
  h += '<div style="display:grid;grid-template-columns:auto 1fr;gap:3px 12px;'
    + 'font-size:12px;margin-bottom:8px">';
  rows.forEach(([k, v]) => {
    h += '<div style="opacity:.7">' + esc(k) + '</div><div>' + esc(v) + '</div>';
  });
  h += '</div>';

  // ⚠ 读不到的那一块：**不给值**，只给「为什么读不到 + 怎么查」。
  const unk = data.unknown || [];
  if (unk.length) {
    h += '<div class="mm-note">⚠ API 读不到（不是「没有」，是查不到）</div>';
    h += '<div style="font-size:12px;opacity:.85;margin-bottom:8px">';
    unk.forEach(u => {
      h += '<div style="margin-bottom:3px">· <b>' + esc(u.label) + '</b>'
        + '：只能在 <code>' + esc(u.env) + '</code> 启动时定 —— '
        + esc(u.why) + '</div>';
    });
    h += '</div>';
  }

  const adv = m.advice || [];
  if (adv.length) {
    h += '<div class="mm-note">建议</div><div style="font-size:12px">';
    adv.forEach(a => {
      h += '<div style="margin-bottom:5px">· <b>' + esc(a.title) + '</b>'
        + '<br><span style="opacity:.8">　' + esc(a.why) + '</span>'
        + (a.how ? '<br><span style="opacity:.8">　怎么做：' + esc(a.how) + '</span>' : '')
        + '</div>';
    });
    h += '</div>';
  }

  box.innerHTML = h;
  box.style.display = 'block';
}

function _pct(v) {
  if (v === null || v === undefined) return '—';
  return v + '%';
}

async function mmCheckThroughput() {
  const btn = document.getElementById('mm-throughput-check');
  const out = document.getElementById('mm-throughput-result');
  const input = document.getElementById('mm-throughput-model');
  const model = (input && input.value || '').trim();
  const box = document.getElementById('mm-throughput-box');

  if (!model) {
    if (out) { out.className = 'warn'; out.textContent = '先填一个已安装的生成模型名'; }
    return;
  }
  if (btn) btn.disabled = true;
  if (box) box.style.display = 'none';
  if (out) {
    out.className = 'mm-install-status';
    out.textContent = '正在生成（要加载模型，几十秒到几分钟）…';
  }

  try {
    const resp = await fetch('/api/llm/throughput?model=' + encodeURIComponent(model));
    const data = await resp.json().catch(() => null);
    if (!data) throw new Error('后端没返回内容（HTTP ' + resp.status + '）');

    _mmRenderThroughput(data);

    if (data.state === 'ok') {
      if (out) {
        out.className = 'ok';
        out.textContent = '✅ ' + model + '：'
          + (data.measured.decode_tps != null
            ? data.measured.decode_tps + ' tok/s' : '速度未测到');
      }
      return;
    }
    // ⚠ 有值但不可信 —— 与「没有值」必须渲染成不一样的东西
    if (data.state === 'insufficient_sample') {
      if (out) {
        out.className = 'warn';
        out.textContent = '⚠ 样本太少（' + (data.measured.eval_count || 0)
          + ' token）：' + (data.fix || '换个更大的 num_predict 重测');
      }
      return;
    }
    if (out) {
      out.className = 'bad';
      let s = '⚠ ' + (data.state || '未知状态');
      if (data.error) s += '：' + String(data.error).replace(/\s+/g, ' ').slice(0, 240);
      if (data.fix) s += '　→ ' + data.fix;
      out.textContent = s;
    }
  } catch (e) {
    if (out) {
      out.className = 'bad';
      out.textContent = '⚠ 体检请求失败：' + String(e && e.message || e);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function _mmPollInstall() {
  clearTimeout(_mmInstallTimer);
  if (!_mmInstallTaskId) return;
  _mmInstallTimer = setTimeout(async () => {
    if (!_mmInstallTaskId) return;
    try {
      const resp = await fetch(`/api/llm/ollama/install/${_mmInstallTaskId}`);
      const data = await resp.json().catch(() => null);
      if (!resp.ok || !data || data.status !== 'ok') return;
      const t = data.task;
      _mmRenderInstallTask(t);

      if (t.status === 'queued' || t.status === 'running') {
        _mmPollInstall();
        return;
      }
      // 终态：停轮询，把任务 id 交出去。
      _mmInstallTaskId = null;
      // ⚠⚠ **不自己宣布装好了**：重新拉一次 status，
      //   让上面那段（真正在探测 ollama 的那段）去判。
      //   「文件搬进去了」与「ollama 能用了」之间隔着 daemon 起没起、
      //   二进制能不能跑 —— 只有重新探测说了算。
      await mmLoadStatus();
    } catch (e) {
      // 轮询本身失败**不等于**安装失败 —— 停下来但不下结论。
      _mmInstallTaskId = null;
      const st = document.getElementById('mm-install-status');
      if (st) st.textContent = '进度查询失败：' + String(e && e.message || e)
        + '（这不代表安装失败，刷新看结果）';
    }
  }, 1200);
}

async function mmLoadModels() {
  const host = document.getElementById('mm-models');
  if (!host) return;
  try {
    const resp = await fetch('/api/llm/models');
    const data = await resp.json();
    const models = data.models || [];

    if (!models.length) {
      host.innerHTML = '<div class="mm-empty">还没有模型。用下方「下载模型」拉一个（推荐 qwen3:8b）。</div>';
      return;
    }

    host.innerHTML = '';
    models.forEach((m) => {
      const item = document.createElement('div');
      item.className = 'mm-model-item';
      item.dataset.name = m.name;
      item.innerHTML = `
        <span class="mm-model-name">${_mmEsc(m.name)}</span>
        <span class="mm-model-size">${_mmEsc(m.size || '')}</span>
        <span class="mm-model-actions">
          <button class="mm-btn" onclick="mmBenchmark('${_mmEsc(m.name)}', this)">测速</button>
          <button class="mm-btn" onclick="mmUpdateModel('${_mmEsc(m.name)}')" title="重新拉取以获取最新版本">更新</button>
          <button class="mm-btn danger" onclick="mmDeleteModel('${_mmEsc(m.name)}')">删除</button>
        </span>
      `;
      host.appendChild(item);
    });
  } catch (e) {
    host.innerHTML = '<div class="mm-empty">模型列表加载失败</div>';
  }
}

async function mmLoadTasks() {
  const host = document.getElementById('mm-tasks');
  if (!host) return;
  try {
    const resp = await fetch('/api/llm/pulls');
    const data = await resp.json();
    _mmTasksCache = data.tasks || [];

    if (!_mmTasksCache.length) {
      host.innerHTML = '<div class="mm-empty">暂无下载任务</div>';
      return;
    }

    // 按开始时间倒序（新任务在上）
    const tasks = [..._mmTasksCache].sort((a, b) => b.started_at - a.started_at);
    host.innerHTML = '';
    for (const t of tasks) {
      host.appendChild(await mmBuildTaskCard(t));
    }

    // 有活跃任务 → 保持轮询
    if (_mmTasksCache.some(t => t.status === 'running' || t.status === 'queued')) {
      mmSchedulePoll();
    }
  } catch (e) {
    host.innerHTML = '<div class="mm-empty">任务列表加载失败</div>';
  }
}

/**
 * 构造单任务卡（日志需要单独拉）
 */
async function mmBuildTaskCard(t) {
  const card = document.createElement('div');
  card.className = 'mm-task';
  card.dataset.taskId = t.id;

  const statusText = {
    queued: '排队中', running: t.detail || '下载中',
    success: '完成', error: '失败', cancelled: '已取消',
  }[t.status] || t.status;

  const done = t.completed && t.total
    ? `${_mmSize(t.completed)} / ${_mmSize(t.total)}`
    : (t.status === 'running' ? '连接中…' : '');
  const elapsed = t.elapsed_s >= 60 ? `${Math.floor(t.elapsed_s / 60)} 分 ${t.elapsed_s % 60} 秒` : `${t.elapsed_s} 秒`;

  card.innerHTML = `
    <div class="mm-task-head">
      <span class="mm-task-model">${_mmEsc(t.model)}</span>
      <span class="mm-task-status ${t.status}">${_mmEsc(statusText)}</span>
    </div>
    <div class="mm-progress-track">
      <div class="mm-progress-fill ${t.status === 'success' ? 'success' : t.status === 'error' ? 'error' : ''}"
           style="width:${t.percent || 0}%"></div>
    </div>
    <div class="mm-task-meta">
      <span>${done}　${t.percent ? t.percent.toFixed(1) + '%' : ''}</span>
      <span>${elapsed}</span>
    </div>
    <div class="mm-task-log" id="mm-log-${t.id}"></div>
    <div class="mm-task-foot"></div>
  `;

  const foot = card.querySelector('.mm-task-foot');

  const logBtn = document.createElement('button');
  logBtn.className = 'mm-btn';
  logBtn.textContent = '日志';
  const logEl = card.querySelector('.mm-task-log');

  // 失败/进行中的任务预载日志
  if (t.status === 'running' || t.status === 'error') {
    logEl.classList.add('show');
    logBtn.textContent = '收起日志';
  }
  await mmLoadTaskLog(t.id, logEl);

  logBtn.addEventListener('click', async () => {
    logEl.classList.toggle('show');
    logBtn.textContent = logEl.classList.contains('show') ? '收起日志' : '日志';
    if (logEl.classList.contains('show')) await mmLoadTaskLog(t.id, logEl);
  });
  foot.appendChild(logBtn);

  if (t.status === 'running' || t.status === 'queued') {
    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'mm-btn danger';
    cancelBtn.textContent = '取消';
    cancelBtn.addEventListener('click', async () => {
      // ⚠ 原来是无条件报「已取消」。但后端在没有在跑的任务时返回
      //   `{"status":"error","error":"任务已结束，无法取消"}`（HTTP 仍是 200），
      //   并发点两次就现形：第二次弹「已取消」却什么都没取消。
      try {
        await mmPostPullAction(`/api/llm/pulls/${t.id}/cancel`, '已取消下载');
      } catch (e) {
        showToast('取消失败：' + (e && e.message ? e.message : e), { type: 'error', duration: 5000 });
      }
    });
    foot.appendChild(cancelBtn);
  }

  if (t.status === 'cancelled' || t.status === 'error') {
    const resumeBtn = document.createElement('button');
    resumeBtn.className = 'mm-btn primary';
    resumeBtn.textContent = '续传';
    resumeBtn.title = 'ollama 会从已下载的部分继续，不会重头开始';
    resumeBtn.addEventListener('click', async () => {
      // ⚠ 同取消：原来不看响应就报「已重新开始」。后端对不存在的任务返回
      //   `{"status":"error","error":"任务不存在"}`，那次点击其实什么也没启动。
      try {
        await mmPostPullAction(`/api/llm/pulls/${t.id}/resume`, '已重新开始（自动续传已下载部分）');
      } catch (e) {
        showToast('续传失败：' + (e && e.message ? e.message : e), { type: 'error', duration: 5000 });
      }
    });
    foot.appendChild(resumeBtn);
  }

  if (t.status === 'success') {
    const doneBtn = document.createElement('button');
    doneBtn.className = 'mm-btn';
    doneBtn.textContent = '用它对话';
    doneBtn.addEventListener('click', async () => {
      // 把该模型写入 LLM 设置，确认真写进去了才报成功、才关面板
      try {
        const applied = await mmActivateModel(t.model);
        // applied 为 null = 老后端没回这个字段，那就别提它（不拿读不到的数编成功）
        const n = applied == null ? '' : `（已写入 ${applied} 项）`;
        showToast(`已切换到 ${t.model}${n}`, { type: 'success' });
        const modal = document.getElementById('settings-modal');
        if (modal) modal.classList.remove('open', 'show');
        if (typeof closeSettings === 'function') closeSettings();
      } catch (e) {
        // 失败时**不关面板**：用户刚选好的模型还挂在面板上，
        // 关掉等于逼他重选一遍，而配置其实压根没生效
        showToast('切换失败，配置没有生效：' + (e && e.message ? e.message : e),
          { type: 'error', duration: 6000 });
      }
    });
    foot.appendChild(doneBtn);
  }

  return card;
}

async function mmLoadTaskLog(taskId, logEl) {
  if (!logEl) return;
  try {
    const resp = await fetch(`/api/llm/pulls/${taskId}?log_tail=120`);
    const data = await resp.json();
    if (data.task && data.task.log) {
      logEl.textContent = data.task.log.join('\n');
      logEl.scrollTop = logEl.scrollHeight;
    }
  } catch (e) { /* 忽略 */ }
}

// ── 轮询 ──

function mmSchedulePoll() {
  clearTimeout(_mmPollTimer);
  _mmPollTimer = setTimeout(async () => {
    if (!_mmCurrentTab) return;   // 不在模型 Tab 就不轮询
    await mmLoadTasks();
    await mmLoadStatus();
  }, 2000);
}

// ── 操作 ──

/**
 * 成功原因取后端真话（installer.py 的每个错误分支都带准确的 error/message）。
 * 三个来源都拿不到时才退回 HTTP 状态码，别拿一个读到的 200 去当失败原因。
 */
function _mmFailReason(data, resp) {
  if (data && (data.error || data.message)) return String(data.error || data.message);
  if (!resp.ok) return `HTTP ${resp.status}`;
  return '后端未返回失败原因';
}

/**
 * 取消 / 续传这类「动作端点」的下发。
 *
 * ⚠ 判据用响应体的 status 而不是只看 resp.ok：这些端点失败时**同样返回 200**
 *   （cancel_pull / resume_pull 见 app/backend/installer.py:322-338），
 *   `{"status":"error","error":"任务不存在"}` 才是失败信号。
 *
 * 成功才弹 okText 并刷新列表；失败一律 throw，由调用方弹 error。
 */
async function mmPostPullAction(url, okText) {
  const resp = await fetch(url, { method: 'POST' });
  const data = await resp.json().catch(() => null);
  if (!resp.ok || !data || data.status !== 'ok') {
    throw new Error(_mmFailReason(data, resp));
  }
  showToast(okText, { type: 'info' });
  await mmLoadTasks();
}

/**
 * 把刚下载好的模型写成当前 LLM 模型。
 *
 * ⚠ provider 绝不硬编码。模型管理器下的全是 ollama 模型，写成
 *   `provider:'openai'` 会让后续 /api/llm/status 报「无可用通道」——
 *   用户点完「用它对话」看到绿色 toast，聊天必失败。
 *   取 settings.js 的模块级 `let _llmProvider`（当前选中的 provider）：
 *   index.html 里两者都是 defer 经典脚本（没有 type="module"），
 *   而这里的读取发生在点击回调里，早已过了求值期，不存在 TDZ 问题；
 *   typeof 兜住 settings.js 压根没加载的情况（直接写裸标识符会 ReferenceError）。
 *
 * ⚠ 判据用 applied 而不是只看 resp.ok：POST /settings **永远返回 200**
 *   （app/backend/server.py 无错误分支），失败信号是响应体的 applied
 *   ——实际写入的键数，为 0 时 save_config() 压根不跑。
 *   payload 恒含已知键且前端从不下发打码值，所以 applied=0 只有一个含义：
 *   后端一个键都没认。
 *
 * @returns {Promise<number|null>} 实际写入的键数；后端没回该字段时为 null
 * @throws  失败时 throw，message 即给用户看的原因
 */
async function mmActivateModel(model) {
  const provider = (typeof _llmProvider !== 'undefined' && _llmProvider) ? _llmProvider : 'ollama';
  const resp = await fetch('/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider, llm_model: model }),
  });
  const data = await resp.json().catch(() => null);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  // applied 缺失/非数字时收敛成 null（继续往下走）。
  // 不要写 `data.applied === 0` —— 那会把 undefined 当成 0，
  // 把没回这个字段的老后端误报成失败。
  const applied = (data && typeof data.applied === 'number') ? data.applied : null;
  if (applied === 0) {
    throw new Error('后端没有接受任何一项设置（applied=0），配置未生效');
  }
  return applied;
}

async function mmStartPull() {
  const sel = document.getElementById('mm-model-select');
  const custom = document.getElementById('mm-model-custom');
  const model = ((custom && custom.value.trim()) || (sel && sel.value) || '').trim();
  if (!model) {
    showToast('先选一个模型或填一个 tag', { type: 'info' });
    return;
  }

  const btn = document.getElementById('mm-pull-btn');
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch('/api/llm/pull', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model }),
    });
    const data = await resp.json();
    if (data.status === 'ok') {
      showToast(`开始下载 ${model}`, { type: 'success' });
      if (custom) custom.value = '';
      _mmCurrentTab = true;
      await mmLoadTasks();
      mmSchedulePoll();
    } else {
      showToast('下载启动失败：' + (data.error || '未知错误'), { type: 'error' });
    }
  } catch (e) {
    showToast('下载启动失败：' + (e && e.message ? e.message : e), { type: 'error' });
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function mmDeleteModel(name) {
  if (!confirm(`删除模型 ${name}？磁盘上的文件会一并删除。`)) return;
  try {
    const resp = await fetch(`/api/llm/models/${encodeURIComponent(name)}`, { method: 'DELETE' });
    const data = await resp.json();
    if (data.status === 'ok') {
      showToast(`已删除 ${name}`, { type: 'success' });
      mmLoadModels();
      mmLoadStatus();
    } else {
      showToast('删除失败：' + (data.error || ''), { type: 'error' });
    }
  } catch (e) {
    showToast('删除失败：' + (e && e.message ? e.message : e), { type: 'error' });
  }
}

async function mmUpdateModel(name) {
  // 更新 = 重新 pull（ollama 有新版会拉增量；已最新则秒完成）
  showToast(`检查 ${name} 更新（重新拉取）…`, { type: 'info' });
  const resp = await fetch('/api/llm/pull', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: name }),
  });
  const data = await resp.json();
  if (data.status === 'ok') {
    _mmCurrentTab = true;
    await mmLoadTasks();
    mmSchedulePoll();
  } else {
    showToast('更新失败：' + (data.error || ''), { type: 'error' });
  }
}

async function mmBenchmark(name, btn) {
  if (btn) { btn.disabled = true; btn.textContent = '测速中…'; }
  try {
    const resp = await fetch('/api/llm/benchmark', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: name }),
    });
    const data = await resp.json();
    if (data.status === 'ok') {
      showToast(`${name}：${data.tokens_per_s} tok/s（${data.elapsed_s}s）`, { type: 'success', duration: 4000 });
    } else {
      showToast('测速失败：' + (data.error || ''), { type: 'error' });
    }
  } catch (e) {
    showToast('测速失败：' + (e && e.message ? e.message : e), { type: 'error' });
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '测速'; }
  }
}

// ── 工具 ──

function _mmEsc(s) {
  return String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function _mmSize(bytes) {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0, n = bytes;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return n.toFixed(i >= 2 ? 1 : 0) + ' ' + units[i];
}
