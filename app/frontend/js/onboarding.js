// app/frontend/js/onboarding.js (A-016-1)
// 首次使用引导向导逻辑

let obCurrentStep = 1;

// 索引轮询的兜底上限：10 分钟还没结束就放行（索引继续在后台跑）。
//
// ⚠ 2026-10-03 修：这个常量原来声明在 `obFinish()` **内部**，
//   而完成页的警告判定 `obFinishWarning()` 已抽成顶层纯函数 ——
//   函数内声明的 const 在模块作用域**看不见** ⇒ 走到「轮询超时」那一支
//   就 `ReferenceError: POLL_WATCHDOG_MS is not defined`。
//
//   为什么第一版没被发现：新写的判据把 7 分钟当参数注进去求值，
//   **恰好把生产代码缺的那个依赖补上了** —— 判据跑的是另一个程序。
//   ⇒ 纯函数依赖的东西必须**真的**在它自己的作用域里看得见。
const POLL_WATCHDOG_MS = 600000;

async function openOnboarding() {
  const modal = document.getElementById('onboarding-modal');
  if (!modal) return;
  _obCliAgentsEpoch++;
  _obCliProviderChosen = false;
  modal.classList.add('open');
  obCurrentStep = 1;
  obUpdateStepUI();
  _obWatchDraft();
  await _obLoadSavedConfig();
}

/**
 * 关闭引导向导
 */
function closeOnboarding() {
  _obConfigLoadEpoch++;
  _obTestEpoch++;
  _obModelsEpoch++;
  _obCliAgentsEpoch++;
  const modal = document.getElementById('onboarding-modal');
  if (modal) modal.classList.remove('open');
}

/**
 * 下一步
 */
async function obNextStep() {
  // Step 1 → 2: 加载模型列表
  if (obCurrentStep === 1) {
    const source = document.querySelector('input[name="llm-source"]:checked')?.value || 'ollama';
    obToggleConfig(source);

    if (source === 'cli') {
      obCurrentStep = 2;
      obUpdateStepUI();
      await obLoadCliAgents();
      return;
    }
    if (source === 'ollama') {
      await obLoadOllamaModels();
    }
  }

  // Step 2 → 3: 保存配置 + 一致性校验
  if (obCurrentStep === 2) {
    const ok = await obSaveConfig();
    if (!ok) return; // 校验失败则不前进
    // 调后端检查 base_url / provider / model 是否自洽（防 MiniMax-M3+11434 这种配错）
    const proceed = await _obCheckConfigConsistency();
    if (!proceed) return; // 用户选了"返回修改"
  }

  // Step 3 → 4: 若填了文件夹且还没开始索引，自动触发一次扫描+索引
  if (obCurrentStep === 3) {
    const folder = (document.getElementById('ob-papers-folder')?.value || '').trim();
    const job = await _obFetchJob();
    if (folder && (!job || job.status === 'idle')) {
      await obImportAndIndex(folder);
      return;   // 索引完成后再前进（obImportAndIndex 末尾会跳步）
    }
  }

  if (obCurrentStep < 4) {
    obCurrentStep++;
    obUpdateStepUI();
    if (obCurrentStep === 4) _obFillFinishText();
  }
}

/**
 * 上一步
 */
function obPrevStep() {
  if (obCurrentStep > 1) {
    if (obCurrentStep === 2) _obCliAgentsEpoch++;
    obCurrentStep--;
    obUpdateStepUI();
  }
}

/**
 * 更新步骤 UI
 */
function obUpdateStepUI() {
  document.querySelectorAll('.ob-step').forEach(s => s.classList.remove('active'));
  const step = document.querySelector(`.ob-step[data-ob-step="${obCurrentStep}"]`);
  if (step) step.classList.add('active');

  document.querySelectorAll('.ob-step-dot').forEach((d, i) => {
    d.classList.remove('active', 'done');
    if (i + 1 < obCurrentStep) d.classList.add('done');
    if (i + 1 === obCurrentStep) d.classList.add('active');
  });
}

/**
 * 切换配置区域显示
 */
function obToggleConfig(source) {
  const cliConfig = document.getElementById('ob-cli-config');
  const ollamaConfig = document.getElementById('ob-ollama-config');
  const openaiConfig = document.getElementById('ob-openai-config');
  if (cliConfig) cliConfig.style.display = source === 'cli' ? 'block' : 'none';
  if (ollamaConfig) ollamaConfig.style.display = source === 'ollama' ? 'block' : 'none';
  if (openaiConfig) openaiConfig.style.display = source === 'openai' ? 'block' : 'none';
}

function _obCliDraft() {
  return {
    provider: document.getElementById('ob-cli-provider')?.value || 'minimax_code',
    llm_model: (document.getElementById('ob-cli-model')?.value || '').trim(),
  };
}

function _obRenderCliStatus() {
  const hint = document.getElementById('ob-cli-status-hint');
  if (!hint || !_obCliAgents) return;
  const agent = _obCliAgents.get(_obCliDraft().provider);
  if (!agent) { hint.textContent = '未收到该 CLI 的安装状态，可刷新检测。'; return; }
  hint.textContent = [agent.installed ? '已安装' : '未安装', agent.binary, agent.message,
    agent.suggestion || (!agent.installed ? '请先安装并登录此 CLI。' : '')].filter(Boolean).join(' · ');
}

async function obLoadCliAgents() {
  const select = document.getElementById('ob-cli-provider');
  if (!select) return;
  const hint = document.getElementById('ob-cli-status-hint');
  const epoch = ++_obCliAgentsEpoch;
  _obCliAgents = null;
  for (const option of select.options || []) option.label = option.textContent;
  if (hint) hint.textContent = '正在检测本机 CLI…';
  try {
    const response = await fetch('/api/cli-agents/status');
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    if (epoch !== _obCliAgentsEpoch) return;
    if (data.status !== 'ok' || !Array.isArray(data.agents)) throw new Error('CLI 检测响应无法判读');
    _obCliAgents = new Map(data.agents.map(agent => [agent.provider, agent]));
    for (const option of select.options || []) {
      const agent = _obCliAgents.get(option.value);
      if (agent) option.label = option.textContent + (agent.installed ? ' · 已安装' : ' · 未安装');
    }
    const draft = _obCliDraft();
    if (!_obCliProviderChosen && !draft.llm_model && !_obCliAgents.get(draft.provider)?.installed) {
      const detected = _obCliProviders.find(provider => _obCliAgents.get(provider)?.installed);
      if (detected) {
        select.value = detected;
        _obInvalidateConnectionTest();
      }
    }
    _obRenderCliStatus();
  } catch (error) {
    if (epoch === _obCliAgentsEpoch && hint) {
      hint.textContent = 'CLI 检测失败：' + error.message + '。可刷新检测或继续保存。';
    }
  }
}

/**
 * 加载 Ollama 可用模型列表
 */
async function obLoadOllamaModels() {
  const select = document.getElementById('ob-ollama-model');
  if (!select) return;
  const epoch = ++_obModelsEpoch;
  const ollamaUrl = document.getElementById('ob-ollama-url')?.value || 'http://localhost:11434';
  const previous = select.value;
  const current = () => epoch === _obModelsEpoch
    && ollamaUrl === (document.getElementById('ob-ollama-url')?.value || 'http://localhost:11434');

  select.innerHTML = '<option value="">加载中...</option>';

  try {
    const resp = await fetch('/onboarding/models?url=' + encodeURIComponent(ollamaUrl));
    if (!resp.ok) { const error = await resp.json(); throw new Error(error.detail || 'HTTP ' + resp.status); }
    const data = await resp.json();
    if (!current()) return;
    if (data.status !== 'ok' || !Array.isArray(data.models)) throw new Error('模型列表响应无法判读');
    const models = data.models;
    const hint = document.getElementById('ob-ollama-config')?.querySelector('.ollama-error-hint');
    if (hint) hint.textContent = '';

    if (models.length === 0) {
      select.innerHTML = '<option value="">未安装模型</option>';
      return;
    }

    select.innerHTML = models.map(m =>
      `<option value="${escapeHtml(m.name)}">${escapeHtml(m.name)} (${m.size == null ? '大小未知' : (m.size / 1e9).toFixed(1) + ' GB'})</option>`
    ).join('');
    const preferred = previous || _obSavedConfig.ollama_model;
    if (models.some(m => m.name === preferred)) select.value = preferred;
  } catch (e) {
    if (!current()) return;
    select.innerHTML = '<option value="">无法连接 Ollama</option>';
    // 显示错误提示
    const ollamaConfig = document.getElementById('ob-ollama-config');
    if (ollamaConfig) {
      let hint = ollamaConfig.querySelector('.ollama-error-hint');
      if (!hint) {
        hint = document.createElement('div');
        hint.className = 'ollama-error-hint';
        hint.style.cssText = 'color: var(--warning, #ff9800); font-size: 12px; margin-top: 8px;';
        ollamaConfig.appendChild(hint);
      }
      hint.textContent = '模型列表读取失败：' + e.message + '。请确认服务地址和 Ollama 已启动，也可跳过稍后配置。';
    }
  }
}

/** 保存并核对完整回执；HTTP 成功但回执缺失或不一致时仍须显示错误。 */
async function obPostSettings(payload) {
  const resp = await fetch('/onboarding/configure', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  const data = await resp.json().catch(() => null);
  if (!resp.ok) throw new Error((data && data.detail) || `HTTP ${resp.status}`);
  if (data && data.applied === 0) throw new Error('后端没有接受任何一项设置（applied=0）');
  if (!data || data.status !== 'ok' || !Number.isInteger(data.applied) || data.applied < Object.keys(payload).length || !data.settings) {
    throw new Error('未收到完整的配置保存确认');
  }
  for (const [key, value] of Object.entries(payload)) {
    if (key === 'llm_api_key') {
      if (data.settings[key] !== '***') throw new Error('后端没有确认密钥已保存');
    } else if (_obCliProviders.includes(payload.provider)
      ? data.settings[key] !== value
      : String(data.settings[key] || '').replace(/\/$/, '') !== String(value).replace(/\/$/, '')) {
      throw new Error('后端保存的配置与当前填写不一致：' + key);
    }
  }
  _obSavedConfig = data.settings;
  return data;

}

/**
 * 保存配置
 * @returns {Promise<boolean>} 是否保存成功
 */
async function obSaveConfig() {
  const source = document.querySelector('input[name="llm-source"]:checked')?.value || 'ollama';

  try {
    if (source === 'cli') {
      _obCliProviderChosen = true;
      await obPostSettings(_obCliDraft());
    } else if (source === 'ollama') {
      const model = document.getElementById('ob-ollama-model')?.value?.trim() || '';
      const url = (document.getElementById('ob-ollama-url')?.value || 'http://localhost:11434').trim().replace(/\/+$/, '');
      if (!model) { alert('请选择可用模型，或跳过后在设置中配置'); return false; }
      await obPostSettings({
        provider: 'ollama',
        ollama_model: model,
        llm_base_url: url,
        llm_model: model,
      });
    } else {
      const apiKey = document.getElementById('ob-api-key')?.value || '';
      const baseUrl = (document.getElementById('ob-api-url')?.value || '').trim().replace(/\/+$/, '');
      const model = (document.getElementById('ob-api-model')?.value || '').trim();

      if (!apiKey && !_obCanReuseKey('openai', baseUrl)) {
        alert('请输入 API Key');
        return false;
      }

      await obPostSettings({
        provider: 'openai',
        ...(apiKey ? { llm_api_key: apiKey } : {}),
        llm_base_url: baseUrl,
        llm_model: model,
      });
    }
    return true;
  } catch (e) {
    alert('未能确认配置保存生效：' + e.message
      + '\n\n向导已停在这一步，改完再点「下一步」。');
    return false;
  }
}

/**
 * 完成引导
 */
async function obFinish() {
  if (!await _obPersistOutcome('completed')) return;
  closeOnboarding();
  // 刷新页面应用新配置
  window.location.reload();
}

/**
 * 跳过引导
 */
async function obSkip() {
  if (!await _obPersistOutcome('skipped')) return;
  closeOnboarding();
}

// ────────────────────────── G-016：导入 → 索引 → 首问 ──────────────────────────

// 轮询里 `_obFetchJob()` 返回 null 代表「这次没拿到状态」。
// 原来这里只有 `return null`，真实原因（HTTP 500 / 断网 / JSON 解析失败）被整个丢掉，
// 轮询只能 `if (!job) return;` 空转 —— 索引在用户眼里就是「一直转圈」。
// 原因记在这里，由调用方**显示**出来，不是写进 console。
let _obLastFetchError = '';

/**
 * 取一次索引进度。失败仍返回 null（调用方 `obNextStep` 靠 null 判断「还没索引过」），
 * 但失败原因必须留下来给界面用。
 */
async function _obFetchJob() {
  try {
    const resp = await fetch('/onboarding/index-progress');
    if (!resp.ok) {
      _obLastFetchError = `HTTP ${resp.status}`;
      return null;
    }
    const data = await resp.json();
    _obLastFetchError = '';
    return data;
  } catch (e) {
    _obLastFetchError = (e && e.message) || String(e);
    return null;
  }
}

/**
 * 把后端的 elapsed_s 格式化成中文时长。
 * 拿不到就如实说「未知时长」，不许编一个数字出来。
 */
function _obFmtElapsed(s) {
  if (typeof s !== 'number' || !isFinite(s)) return '未知时长';
  const n = Math.max(0, Math.round(s));
  if (n < 60) return n + ' 秒';
  const m = Math.floor(n / 60);
  const r = n % 60;
  return r ? `${m} 分 ${r} 秒` : `${m} 分`;
}

/**
 * 完成页（Step 4）上的提示。
 *
 * 为什么不能只写 Step 3 的 `#ob-index-text`：obImportAndIndex 末尾会自动跳到
 * Step 4，`.ob-step` 的 active 会转移，写在 Step 3 里的字用户就再也看不见了。
 * 凡是「超时 / 轮询停了」这种状态，必须落在用户真正会看到的那一步上。
 */
let _obFinishWarning = '';

/**
 * 完成页要显示的警告文案；**空串 = 不显示**。
 *
 * ## 为什么必须是纯函数
 * 这段判定原先内联在 `obFinish()` 里，而它管的是
 * 「哪些异常必须落在**用户真正会看到的那一步**上」
 * （本文件 `:264-266` 的注释自己就写着这条规矩）——
 * 一旦内联，判据只能去正则匹配源码，改坏了也没人知道。
 *
 * ## 三个分支，每一个都对应一种「用户已经不会再看到它」的情况
 * Step 3 几秒后就过去，流程还会**自动跳到 Step 4**，
 * 所以任何只在 Step 3 出现过的异常，对用户等于没发生。
 *
 * ⚠ 2026-10-03 补上第三个分支：原来只认 `error` / `cancelled`，
 *   而 **`status === 'done'` 且 `errors > 0`** 是最容易漏的一种：
 *   3 个扫描件 PDF 导入 → `done=3, indexed=0, errors=3`
 *   走的是「完成」分支 ⇒ 守卫不成立 ⇒ 完成页只显示
 *   「这就是你的本地第二大脑…点击"完成"开始提问吧」，
 *   而唯一说过失败的 Step 3（`完成：0 篇成功，3 篇失败`）已被自动跳页甩在身后。
 *
 * @param {object|null} lastSeen    最后一次读到的 JOB
 * @param {boolean} pollTimedOut    轮询看门狗是否超时
 * @param {string} [fetchError]     一次都没读到时的原因
 * @returns {string} 警告文案；'' 表示不用显示
 */
function obFinishWarning(lastSeen, pollTimedOut, fetchError) {
  const doneWithFailures = !!(lastSeen && lastSeen.status === 'done' && _obErrs(lastSeen) > 0);
  if (lastSeen && (lastSeen.status === 'error' || lastSeen.status === 'cancelled'
                   || doneWithFailures)) {
    return doneWithFailures
      ? `⚠️ 有 ${_obErrs(lastSeen)} 篇没能索引进去（${_obIndexed(lastSeen)}/${lastSeen.total} 篇可用）。`
        + '没进去的多半是扫描件 PDF（没有文字层）—— 换文本版 PDF，'
        + '或先用 PDF 直转 Markdown 的工具处理后再导入。'
      : `⚠️ 本次索引进度停在 ${lastSeen.status === 'cancelled' ? '「已取消」' : '「失败」'}`
        + `（${lastSeen.done}/${lastSeen.total}，用时 ${_obFmtElapsed(lastSeen.elapsed_s)}）`
        + (lastSeen.error ? `：${lastSeen.error}` : '，后端未提供失败原因')
        + '。可点「上一步」重新试。';
  }
  if (pollTimedOut) {
    return `⏳ 等待超过 ${Math.round(POLL_WATCHDOG_MS / 60000)} 分钟仍没拿到索引结果，已停止等待。`
      + '索引在后台继续，可以先去提问。'
      + (lastSeen
        ? `最后看到：${lastSeen.done}/${lastSeen.total}，用时 ${_obFmtElapsed(lastSeen.elapsed_s)}。`
        : `一次都没读到进度：${fetchError || '未知原因'}。`);
  }
  return '';
}


function _obIndexed(job) {
  if (!job) return 0;
  if (job.indexed != null && isFinite(job.indexed)) return Math.max(0, Number(job.indexed));
  return Math.max(0, (Number(job.done) || 0) - _obErrs(job));   // 老后端才回退
}

function _obErrs(job) {
  return Math.max(0, Number(job && job.errors) || 0);
}
function _obSetFinishWarning(msg) {
  _obFinishWarning = msg || '';
  _obFillFinishText();
}

/**
 * 扫描文件夹 → 确认 → 后台索引（带进度轮询）→ 生成示例问题
 */
async function obImportAndIndex(folder) {
  const scanEl = document.getElementById('ob-import-scan');
  const progEl = document.getElementById('ob-index-progress');
  const fillEl = document.getElementById('ob-index-fill');
  const textEl = document.getElementById('ob-index-text');
  const nextBtn = document.getElementById('ob-import-next');

  // 1) 扫描
  if (scanEl) { scanEl.style.display = 'block'; scanEl.textContent = '正在扫描文件夹…'; }
  let scan;
  try {
    const resp = await fetch('/onboarding/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
    });
    scan = await resp.json();
  } catch (e) {
    if (scanEl) scanEl.textContent = '扫描失败：' + e.message;
    return;
  }

  if (scan.status !== 'ok') {
    if (scanEl) scanEl.textContent = '⚠️ ' + (scan.error || '扫描失败');
    return;
  }
  if (scan.count === 0) {
    if (scanEl) scanEl.textContent = '⚠️ 这个文件夹里没有 PDF。换一个文件夹，或点"暂时跳过"。';
    return;
  }
  if (scanEl) {
    scanEl.textContent = `找到 ${scan.count} 个 PDF${scan.titles.length ? '，例如：《' + scan.titles[0] + '》' : ''}。开始建立索引…`;
  }

  // 2) 启动索引
  if (progEl) progEl.style.display = 'block';
  if (nextBtn) nextBtn.disabled = true;
  try {
    const resp = await fetch('/onboarding/index', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
    });
    const data = await resp.json();
    if (data.status !== 'ok') {
      if (textEl) textEl.textContent = '⚠️ ' + (data.error || '启动失败');
      if (nextBtn) nextBtn.disabled = false;
      return;
    }
  } catch (e) {
    if (textEl) textEl.textContent = '⚠️ 启动失败：' + e.message;
    if (nextBtn) nextBtn.disabled = false;
    return;
  }

  // 3) 轮询进度
  //
  // 三种「停下来」都要看得见：索引结束、抓不到状态、兜底超时。
  // 原来这三种里只有第一种有反馈，后两种界面上毫无痕迹。
  let pollTimedOut = false;
  let missed = 0;          // 连续拿不到状态的次数
  let lastSeen = null;     // 最后一次成功拿到的 job（超时兜底文案用）
  await new Promise((resolve) => {
    const timer = setInterval(async () => {
      const job = await _obFetchJob();
      if (!job) {
        // 静默空转 = 故障被伪装成「还在正常索引」。这里显式显示，且带真实原因。
        missed += 1;
        if (textEl) {
          textEl.textContent = `⚠️ 读不到索引进度（连续 ${missed} 次）：${_obLastFetchError || '未知原因'}`;
        }
        return;
      }
      missed = 0;
      lastSeen = job;
      const pct = job.total ? Math.round(job.done / job.total * 100) : 0;
      if (fillEl) fillEl.style.width = pct + '%';
      if (textEl) {
        // error / cancelled 原来直接显示裸英文 job.status（就一个 "error"），
        // 而后端专门返回的 job.error 和 elapsed_s 没人读 —— 用户既不知道原因，
        // 也不知道已经跑了多久。失败原因必须透出后端给的那句。
        const progress = `（进度 ${job.done}/${job.total}，已用时 ${_obFmtElapsed(job.elapsed_s)}）`;
        const why = job.error ? `：${job.error}` : '（后端未提供失败原因）';
        textEl.textContent = job.status === 'running'
          ? `索引中 ${job.done}/${job.total}（${job.current || ''}）`
          : job.status === 'done'
            ? `完成：${_obIndexed(job)} 篇成功${(_obErrs(job) ? '，' + _obErrs(job) + ' 篇失败' : '')}，用时 ${_obFmtElapsed(job.elapsed_s)}`
            : `⚠️ 索引${job.status === 'cancelled' ? '已取消' : '失败'}${why}${progress}`;
      }
      if (job.status === 'done' || job.status === 'error' || job.status === 'cancelled') {
        clearInterval(timer);
        resolve();
      }
    }, 1000);
    setTimeout(() => { clearInterval(timer); pollTimedOut = true; resolve(); }, POLL_WATCHDOG_MS);
  });

  // ---- 索引进度的两个计数：报后端权威值，不自己减 ------------------------
  //
  // ⚠ 2026-10-03 修。完成页这一步原来写的是 `job.done - job.errors`，
  // 而**后端早就给了权威值** `indexed`（`onboarding.py` 的 JOB 三计数器：
  // done 尝试数 / indexed 真可检索数 / errors 失败数）。
  //
  // 今天两个式子数值相同（`_run_index` 里 `indexed + errors === done` 恒成立），
  // 所以这不是「现在正在撒谎」，而是**第二份判据**：
  //   · `papers.js:1902` 早就正确读 `j.indexed` 并带老后端回退
  //   · 这里既不读 `indexed`，也没有回退 —— `errors` 一旦缺失就渲染出
  //     `NaN 篇成功`
  // 判据一改、两处必然分家 —— 正是本项目反复吃过的那类亏。
  // ⇒ 统一到 `importDoneText` 的口径：**报 indexed，不自己减**。


  // 4) 索引没成好：完成页也要留痕（Step 3 很快就不显示了）
  _obSetFinishWarning(obFinishWarning(lastSeen, pollTimedOut, _obLastFetchError));

  // 5) 示例问题
  await _obShowSuggestions();
  if (nextBtn) nextBtn.disabled = false;

  // 自动进入完成页
  obCurrentStep = 4;
  obUpdateStepUI();
  _obFillFinishText();
}

// ────────────────────────── 示例首问的跨刷新交接 ──────────────────────────
//
// 为什么需要交接：点示例问题要走 obFinish()，而 obFinish() 会
// `window.location.reload()`（为了应用新配置）。整页刷新会把当前页面上的
// 一切都带走，所以「刷新完再填输入框」这件事在旧页面里根本做不成。
//
// 原来那版是在 obFinish() 之后 setTimeout 600ms 再去填 —— 那个定时器跟刷新
// 赛跑，页面早就被换掉了；而且它找的那个输入框 id（见下面的注释块）在
// index.html 里**根本不存在**，真身是 `<textarea id="input">`。
// 两个 bug 叠在一起 ⇒ 后端辛苦算出的建议问题，用户点下去什么都没发生，
// 只白刷新一次页面，零报错。
//
// 修法：onboarding.js 是 index.html 里的 `defer` 脚本，**每次进主界面都会
// 执行一遍**（包括 reload 之后那次），所以它自己就是天然的接手方 ——
// 点击时把问题写进 sessionStorage，加载时由自己读出来填进 `#input`。
// 交接只用一次，读完即清，免得下次进主界面又被塞一条陈旧的问题。

const OB_PENDING_Q_KEY = 'ob_pending_question';

/** 点击时把待填的问题交给「刷新后的自己」。失败就静默降级成只刷新不填。 */
function _obHandOffQuestion(q) {
  try {
    sessionStorage.setItem(OB_PENDING_Q_KEY, q);
  } catch (e) {
    // 隐私模式 / 配额满 / sessionStorage 不可用。绝不能抛错卡住引导流程。
  }
}

/** 加载时（每次进主界面都跑）取一次交接，填进主界面输入框。 */
function _obDrainPendingQuestion() {
  let q = '';
  try {
    q = sessionStorage.getItem(OB_PENDING_Q_KEY) || '';
    // 一次性：读到就清掉，避免陈旧的问题在以后每次启动都被重新填一遍
    if (q) sessionStorage.removeItem(OB_PENDING_Q_KEY);
  } catch (e) {
    return;   // 读不到就当没有交接，不影响引导
  }
  if (!q) return;

  const fill = (el) => { el.value = q; el.focus(); };
  const input = document.getElementById('input');
  if (input) { fill(input); return; }
  // 输入框还没挂上（本文件是 defer 脚本，正常不会发生）：重试一次，失败就静默放弃
  try {
    setTimeout(() => {
      const el = document.getElementById('input');
      if (el) fill(el);
    }, 200);
  } catch (e) { /* 放弃 */ }
}

/**
 * 拉取示例问题（基于库里论文标题）显示为可点按钮
 */
async function _obShowSuggestions() {
  const host = document.getElementById('ob-suggest-questions');
  if (!host) return;
  try {
    const resp = await fetch('/onboarding/suggest-questions');
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const qs = data.questions || [];
    if (!qs.length) return;   // 后端确实没给（库里没论文），这是真的阴性结论
    host.style.display = 'block';
    host.innerHTML = '<div style="font-size:12px;color:var(--fg-dim,#9aa0a6);margin-bottom:6px;">试试这些问题（点了会填进输入框）：</div>';
    qs.forEach((q) => {
      const b = document.createElement('button');
      b.className = 'ob-btn-secondary';
      b.style.cssText = 'display:block;width:100%;text-align:left;margin-bottom:6px;padding:8px 12px;';
      b.textContent = q;
      b.addEventListener('click', async () => {
        // 顺序很重要：先交接（写失败也不阻塞），再走完成引导触发整页刷新。
        // 不能延后再去填 —— 整页刷新会把旧页面连同它的定时器一起丢掉。
        _obHandOffQuestion(q);
        await obFinish();
      });
      host.appendChild(b);
    });
  } catch (e) {
    // 原来是 `catch (e) { /* 忽略 */ }`：拉不到建议时界面上什么都不出现，
    // 用户既不知道是失败还是本来就没事。失败必须可见，且原因来自真实异常。
    host.style.display = 'block';
    host.innerHTML = '';
    const warn = document.createElement('div');
    warn.style.cssText = 'font-size:12px;color:var(--warning,#ff9800);margin-bottom:6px;';
    warn.textContent = '⚠️ 没能取到示例问题：' + ((e && e.message) || e);
    host.appendChild(warn);
  }
}

function _obFillFinishText() {
  const el = document.getElementById('ob-finish-text');
  if (!el) return;
  // _obFinishWarning 存的是「索引失败 / 等待超时」这类必须让用户看到的异常状态。
  // 它跟着完成页一起渲染，所以从 Step 3 跳过来时不会丢。
  el.textContent = '设置与论文保存在本机。选择云端模型后，请求会发送到你配置的服务。点击「完成」开始提问；模型可用性请以连接测试为准。'
    + (_obFinishWarning ? ' ' + _obFinishWarning : '');
}

// ────────────────────────── 配置一致性校验 ──────────────────────────
//
// 防 ollama localhost + 云端 model 这种"前端以为成功但 LLM 永远连不上"的配错。
// 调用后端 /onboarding/validate-config，发现 high 级 issue 时弹警告让用户确认。
// 用户选"返回修改"则不前进；选"仍然继续"则放行到下一步。

async function _obCheckConfigConsistency() {
  let issues = [];
  try {
    const resp = await fetch('/onboarding/validate-config');
    if (!resp.ok) return true; // 后端挂了别挡流程
    const data = await resp.json();
    issues = (data && data.issues) || [];
  } catch (e) {
    // 网络/解析失败都放行，别在 onboarding 卡住人
    return true;
  }

  if (!issues.length) return true;

  return await _obShowConfigWarning(issues);
}

function _obShowConfigWarning(issues) {
  return new Promise((resolve) => {
    const overlay = _obEnsureWarningOverlay();
    if (!overlay) { resolve(true); return; } // 兜底

    const list = overlay.querySelector('#ob-warn-issues');
    if (list) {
      list.innerHTML = issues.map(it => {
        const sev = (it.severity || 'warn').toLowerCase();
        const sevLabel = sev === 'high' ? '高' : sev === 'medium' ? '中' : '低';
        const safeMsg = escapeHtml(it.msg || '');
        return `<div class="ob-warn-item ob-warn-${escapeHtml(sev)}">
          <span class="ob-warn-badge">${escapeHtml(sevLabel)}</span>
          <span class="ob-warn-msg">${safeMsg}</span>
        </div>`;
      }).join('');
    }

    overlay.classList.add('open');

    const onProceed = () => {
      overlay.classList.remove('open');
      cleanup();
      resolve(true);
    };
    const onBack = () => {
      overlay.classList.remove('open');
      cleanup();
      resolve(false);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') onBack();
    };
    function cleanup() {
      const btnOk = overlay.querySelector('#ob-warn-proceed');
      const btnBack = overlay.querySelector('#ob-warn-back');
      const btnClose = overlay.querySelector('#ob-warn-close');
      if (btnOk) btnOk.removeEventListener('click', onProceed);
      if (btnBack) btnBack.removeEventListener('click', onBack);
      if (btnClose) btnClose.removeEventListener('click', onBack);
      document.removeEventListener('keydown', onKey);
    }

    const btnOk = overlay.querySelector('#ob-warn-proceed');
    const btnBack = overlay.querySelector('#ob-warn-back');
    const btnClose = overlay.querySelector('#ob-warn-close');
    if (btnOk) btnOk.addEventListener('click', onProceed);
    if (btnBack) btnBack.addEventListener('click', onBack);
    if (btnClose) btnClose.addEventListener('click', onBack);
    document.addEventListener('keydown', onKey);
  });
}

function _obEnsureWarningOverlay() {
  let overlay = document.getElementById('ob-config-warning');
  if (overlay) return overlay;

  // 注入警告专用 CSS（不在 components/onboarding.html 改，避免越界）
  _obEnsureWarningCSS();

  overlay = document.createElement('div');
  overlay.id = 'ob-config-warning';
  overlay.className = 'onboarding-bg ob-warn-overlay';
  overlay.innerHTML = `
    <div class="onboarding-modal ob-warn-modal">
      <div class="ob-warn-header">
        <span class="ob-warn-icon">⚠️</span>
        <h2>配置可能有问题</h2>
        <button id="ob-warn-close" class="ob-warn-close" aria-label="关闭">×</button>
      </div>
      <p class="ob-warn-intro">
        检测到 LLM 的 <code>base_url</code>、<code>provider</code> 和 <code>model</code> 组合看起来不对劲。
        这种情况会导致聊天"假成功"——后端返回降级文本、前端误以为是正常回复。
      </p>
      <div id="ob-warn-issues" class="ob-warn-list"></div>
      <p class="ob-warn-hint">
        <strong>常见错误示例：</strong><br>
        • <code>provider: ollama</code> + <code>base_url: http://localhost:11434</code> + <code>model: MiniMax-M3</code>
        ——这是连不上的，因为 MiniMax-M3 是云端模型，而 Ollama 本地没有这个模型。
      </p>
      <div class="ob-warn-actions">
        <button id="ob-warn-back" class="ob-btn-secondary">
          ❌ 返回修改
        </button>
        <button id="ob-warn-proceed" class="ob-btn-primary">
          ✓ 仍然继续
        </button>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  return overlay;
}

function _obEnsureWarningCSS() {
  if (document.getElementById('ob-warn-style')) return;
  const style = document.createElement('style');
  style.id = 'ob-warn-style';
  style.textContent = `
.ob-warn-overlay.open { display: flex; z-index: 400; }
.ob-warn-modal { width: 560px; max-width: 92vw; }
.ob-warn-header {
  display: flex; align-items: center; gap: 10px;
  margin-bottom: 14px;
}
.ob-warn-header h2 {
  flex: 1; margin: 0; font-size: 18px;
  color: var(--fg, #e8eaed);
}
.ob-warn-icon { font-size: 22px; }
.ob-warn-close {
  background: transparent; border: none; color: var(--fg-dim, #9aa0a6);
  font-size: 22px; cursor: pointer; padding: 0 6px; line-height: 1;
}
.ob-warn-close:hover { color: var(--fg, #e8eaed); }
.ob-warn-intro {
  font-size: 13px; color: var(--fg-dim, #9aa0a6);
  margin: 0 0 14px 0; line-height: 1.55;
}
.ob-warn-intro code, .ob-warn-hint code {
  background: var(--bg, #0f1419);
  padding: 1px 5px; border-radius: 3px;
  font-size: 12px; color: #ffb86c;
}
.ob-warn-list {
  display: flex; flex-direction: column; gap: 8px;
  margin-bottom: 14px;
}
.ob-warn-item {
  display: flex; gap: 10px; align-items: flex-start;
  background: rgba(255, 152, 0, 0.08);
  border: 1px solid rgba(255, 152, 0, 0.3);
  border-left-width: 3px;
  border-radius: 6px;
  padding: 10px 12px;
  font-size: 13px; line-height: 1.5;
  color: var(--fg, #e8eaed);
}
.ob-warn-item.ob-warn-high {
  border-left-color: #f44336;
  background: rgba(244, 67, 54, 0.08);
  border-color: rgba(244, 67, 54, 0.4);
  border-left-width: 3px;
}
.ob-warn-item.ob-warn-medium {
  border-left-color: #ff9800;
}
.ob-warn-item.ob-warn-low {
  border-left-color: #2196f3;
}
.ob-warn-badge {
  flex-shrink: 0;
  background: rgba(244, 67, 54, 0.25);
  color: #ff8a80;
  font-size: 11px; font-weight: 600;
  padding: 2px 8px; border-radius: 10px;
  align-self: flex-start;
  white-space: nowrap;
}
.ob-warn-item.ob-warn-medium .ob-warn-badge {
  background: rgba(255, 152, 0, 0.25);
  color: #ffd180;
}
.ob-warn-item.ob-warn-low .ob-warn-badge {
  background: rgba(33, 150, 243, 0.25);
  color: #82b1ff;
}
.ob-warn-msg { flex: 1; word-break: break-word; }
.ob-warn-hint {
  font-size: 12px;
  color: var(--fg-dim, #9aa0a6);
  background: var(--bg, #0f1419);
  border-radius: 6px;
  padding: 10px 12px;
  margin-bottom: 16px;
  line-height: 1.6;
}
.ob-warn-actions {
  display: flex; justify-content: flex-end; gap: 10px;
}
.ob-warn-actions button {
  padding: 9px 18px;
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition: all 0.2s;
}
`;
  document.head.appendChild(style);
}

// 来源选择交互
document.addEventListener('click', (e) => {
  const option = e.target.closest('.llm-source-option');
  if (option) {
    document.querySelectorAll('.llm-source-option').forEach(o => o.classList.remove('selected'));
    option.classList.add('selected');
    const radio = option.querySelector('input');
    if (radio && !radio.checked) {
      const previous = document.querySelector('input[name="llm-source"]:checked')?.value;
      radio.checked = true;
      if (radio.value === 'cli' || previous === 'cli') _obInvalidateConnectionTest();
    }
  }
});

// 接手「示例首问」的跨刷新交接。本文件是 index.html 里的 defer 脚本，
// **每次进主界面都会执行一遍**（包括 obFinish() 刷新之后那一次），
// 所以这里就是刷新后的自己。
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', _obDrainPendingQuestion);
} else {
  _obDrainPendingQuestion();
}

// 首次配置是产品状态，保存于本机；论文导入与向导完成互不代替。
let _obSavedConfig = {};
let _obConfigLoadEpoch = 0;
let _obTestEpoch = 0;
let _obModelsEpoch = 0;
let _obCliAgentsEpoch = 0;
let _obCliAgents = null;
let _obCliProviderChosen = false;
const _obCliProviders = ['minimax_code', 'claude_code', 'codex_cli'];
const _obWatchedDraft = new WeakSet();
const _obDraftIds = ['ob-ollama-url', 'ob-ollama-model', 'ob-api-url', 'ob-api-model', 'ob-api-key',
  'ob-cli-provider', 'ob-cli-model'];

function _obDraftSnapshot() {
  return JSON.stringify([document.querySelector('input[name="llm-source"]:checked')?.value,
    ..._obDraftIds.map(id => document.getElementById(id)?.value || '')]);
}

function _obInvalidateConnectionTest() {
  _obTestEpoch++;
  const label = document.getElementById('ob-connection-result');
  if (label && label.textContent) label.textContent = '填写已改变，请重新测试';
}

function _obWatchDraft() {
  const fields = [...document.querySelectorAll('input[name="llm-source"]'), ..._obDraftIds.map(id => document.getElementById(id))];
  for (const field of fields) {
    if (!field || _obWatchedDraft.has(field)) continue;
    _obWatchedDraft.add(field);
    const changed = () => {
      _obInvalidateConnectionTest();
      if (field === document.getElementById('ob-cli-provider')) {
        _obCliProviderChosen = true;
        _obRenderCliStatus();
      }
    };
    field.addEventListener('input', changed);
    field.addEventListener('change', changed);
  }
}

function _obNotify(message) {
  if (window.Chat && window.Chat.toast) window.Chat.toast(message, 'warn');
  else if (typeof alert === 'function') alert(message);
}

async function maybeOpenOnboarding() {
  try {
    const response = await fetch('/onboarding/status');
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    if (!data.setup || typeof data.setup.should_open !== 'boolean') throw new Error('引导状态响应无法判读');
    if (data.setup.status === 'unavailable') { _obNotify(data.setup.reason + '；可从设置重新打开引导'); return; }
    if (data.setup.should_open) await openOnboarding();
  } catch (error) { _obNotify('首次配置状态读取失败：' + error.message + '；可从设置重新打开引导'); }
}

async function _obLoadSavedConfig() {
  const epoch = ++_obConfigLoadEpoch, snapshot = _obDraftSnapshot();
  try {
    const response = await fetch('/settings');
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    const saved = data.settings;
    if (!saved || typeof saved !== 'object') throw new Error('配置响应无法判读');
    if (epoch !== _obConfigLoadEpoch) return;
    _obSavedConfig = saved;
    if (snapshot !== _obDraftSnapshot()) return; // 慢响应不能覆盖用户正在填写的值。
    const isCli = _obCliProviders.includes(saved.provider);
    const source = isCli ? 'cli' : saved.provider === 'openai' ? 'openai' : 'ollama';
    document.querySelectorAll('input[name="llm-source"]').forEach(input => { input.checked = input.value === source; });
    document.querySelectorAll('.llm-source-option').forEach(option => {
      option.classList.toggle('selected', option.querySelector('input')?.value === source);
    });
    const values = { 'ob-ollama-url': source === 'ollama' && saved.llm_base_url ? saved.llm_base_url : 'http://localhost:11434',
      'ob-api-url': source === 'openai' && saved.llm_base_url ? saved.llm_base_url : 'https://api.openai.com/v1',
      'ob-api-model': source === 'openai' && saved.llm_model ? saved.llm_model : '',
      'ob-cli-provider': isCli ? saved.provider : 'minimax_code',
      'ob-cli-model': isCli ? saved.llm_model || '' : '' };
    for (const [id, value] of Object.entries(values)) { const field = document.getElementById(id); if (field) field.value = value; }
    _obCliProviderChosen = isCli;
    const key = document.getElementById('ob-api-key');
    if (key) { key.value = ''; key.placeholder = saved.llm_api_key === '***' ? '已保存；同一服务留空沿用' : '填写 API Key'; }
    obToggleConfig(source);
  } catch (error) {
    if (epoch !== _obConfigLoadEpoch) return;
    _obSavedConfig = {};
    _obNotify('已存配置读取失败：' + error.message + '；当前填写尚未保存');
  }
}

function _obCanReuseKey(provider, url) {
  return provider === _obSavedConfig.provider && _obSavedConfig.llm_api_key === '***'
    && String(url).trim().replace(/\/$/, '') === String(_obSavedConfig.llm_base_url || '').replace(/\/$/, '');
}

async function _obPersistOutcome(outcome) {
  try {
    const response = await fetch('/onboarding/complete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ outcome }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'HTTP ' + response.status);
    if (data.status !== 'ok' || data.setup_status !== outcome) throw new Error('没有收到引导状态保存确认');
    return true;
  } catch (error) { _obNotify('引导状态未保存：' + error.message + '；当前页面和填写仍保留'); return false; }
}

async function obTestConnection() {
  const label = document.getElementById('ob-connection-result');
  const epoch = ++_obTestEpoch;
  const draft = () => {
    const provider = document.querySelector('input[name="llm-source"]:checked')?.value || 'ollama';
    if (provider === 'cli') {
      const cli = _obCliDraft();
      return { provider: cli.provider, base_url: '', model: cli.llm_model, api_key: '' };
    }
    return { provider,
    base_url: document.getElementById(provider === 'ollama' ? 'ob-ollama-url' : 'ob-api-url')?.value || '',
    model: document.getElementById(provider === 'ollama' ? 'ob-ollama-model' : 'ob-api-model')?.value || '',
    api_key: document.getElementById('ob-api-key')?.value || '' };
  };
  const body = draft(), signature = JSON.stringify(body);
  const provider = body.provider;
  if (!body.model && !_obCliProviders.includes(provider)) { if (label) label.textContent = '请先选择或填写模型'; return; }
  if (provider === 'openai' && !body.api_key) {
    if (!_obCanReuseKey(provider, body.base_url)) { if (label) label.textContent = '新服务地址需要填写 API Key'; return; }
    body.api_key = '__SAVED__';
  }
  if (label) label.textContent = '正在测试当前填写，尚未保存…';
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 35000);
  try {
    const response = await fetch('/api/llm/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: controller.signal });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'HTTP ' + response.status);
    if (epoch !== _obTestEpoch) return;
    if (JSON.stringify(draft()) !== signature) { if (label) label.textContent = '填写已改变，请重新测试'; return; }
    if (label) label.textContent = data.chat_path
      ? (data.chat_path.status === 'ok' ? '已收到短测试回复；科研回答正确性尚未验证，点击下一步保存配置' : '聊天请求未通过：' + (data.chat_path.message || data.chat_path.status))
      : (data.status === 'ok' ? '模型服务可达；聊天推理尚未验证，点击下一步保存配置' : '当前连接未通过：' + (data.message || data.status || '状态未知'));
  } catch (error) {
    if (epoch === _obTestEpoch && label) label.textContent = '当前连接状态未知：' + (error.name === 'AbortError' ? '请求超时，请重试' : error.message);
  } finally { clearTimeout(timer); }
}
