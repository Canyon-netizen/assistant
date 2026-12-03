// app/frontend/js/onboarding.js (A-016-1)
// 首次使用引导向导逻辑

let obCurrentStep = 1;
let _obStepEpoch = 0;
let _obDirty = false;
let _obSavedInWizard = false;
let _obSavedDuringWizard = false;
let _obFinishing = false;

function _obSetInlineFeedback(message, state = 'error') {
  const box = document.getElementById('ob-inline-feedback');
  const text = message ? String(message) : '';
  if (box) {
    box.textContent = text;
    box.hidden = !text;
    if (box.dataset) box.dataset.state = text ? state : '';
  }
  if (text) {
    if (typeof window !== 'undefined' && window.Chat && typeof window.Chat.toast === 'function') {
      window.Chat.toast(text, state === 'error' ? 'warn' : state);
    } else if (!box && typeof showToast === 'function') {
      showToast(text);
    } else if (!box && typeof console !== 'undefined' && console.warn) {
      console.warn('[onboarding]', text);
    }
  }
}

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
  _obStopFeishu();
  _obCliAgentsEpoch++;
  _obCliProviderChosen = false;
  _obDirty = false;
  _obSavedInWizard = false;
  _obSavedDuringWizard = false;
  _obFinishWarning = '';
  _obSetInlineFeedback('');
  modal.classList.add('open');
  obCurrentStep = 1;
  obUpdateStepUI();
  _obWatchDraft();
  modal.querySelector?.('.ob-close')?.focus?.();
  await _obLoadSavedConfig();
}

/**
 * 关闭引导向导
 */
function closeOnboarding() {
  _obStepEpoch++;
  _obStopFeishu();
  _obConfigLoadEpoch++;
  _obTestEpoch++;
  _obModelsEpoch++;
  _obCliAgentsEpoch++;
  _obSetInlineFeedback('');
  const modal = document.getElementById('onboarding-modal');
  if (modal) modal.classList.remove('open');
}

/**
 * 下一步
 */
async function obNextStep() {
  const epoch = _obStepEpoch;
  // Step 1 → 2: 加载模型列表
  if (obCurrentStep === 1) return obGoToStep(2);

  // Step 2 → 3: 保存配置 + 一致性校验
  if (obCurrentStep === 2) {
    const ok = await obSaveConfig();
    if (!ok || epoch !== _obStepEpoch) return;
    // 调后端检查 base_url / provider / model 是否自洽（防 MiniMax-M3+11434 这种配错）
    const proceed = await _obCheckConfigConsistency();
    if (!proceed || epoch !== _obStepEpoch) return;
  }

  // Step 3 → 4: 若填了文件夹且还没开始索引，自动触发一次扫描+索引
  if (obCurrentStep === 3) {
    const folder = (document.getElementById('ob-papers-folder')?.value || '').trim();
    const job = await _obFetchJob();
    if (epoch !== _obStepEpoch) return;
    if (folder && (!job || job.status === 'idle')) {
      await obImportAndIndex(folder);
      return;   // 索引完成后再前进（obImportAndIndex 末尾会跳步）
    }
  }

  if (obCurrentStep < 4) await obGoToStep(obCurrentStep + 1);
}

/**
 * 上一步
 */
function obPrevStep() {
  if (obCurrentStep > 1) void obGoToStep(obCurrentStep - 1);
}

async function obGoToStep(step) {
  if (!Number.isInteger(step) || step < 1 || step > 4 || step === obCurrentStep) return;
  if (obCurrentStep === 2) {
    _obCliAgentsEpoch++;
    _obModelsEpoch++;
  }
  _obSetInlineFeedback('');
  obCurrentStep = step;
  obUpdateStepUI();
  if (step === 2) await _obPrepareModelStep();
}

async function _obPrepareModelStep() {
  const source = document.querySelector('input[name="llm-source"]:checked')?.value || 'ollama';
  obToggleConfig(source);
  if (source === 'cli') await obLoadCliAgents();
  if (source === 'ollama') await obLoadOllamaModels();
  if (source === 'openai' && document.getElementById('ob-api-presets') && typeof loadAPIPresets === 'function') {
    void loadAPIPresets();
  }
}

/**
 * 更新步骤 UI
 */
function obUpdateStepUI() {
  const epoch = ++_obStepEpoch;
  if (obCurrentStep !== 4) _obStopFeishu();
  document.querySelectorAll('.ob-step').forEach(s => s.classList.remove('active'));
  const step = document.querySelector(`.ob-step[data-ob-step="${obCurrentStep}"]`);
  if (step) step.classList.add('active');

  document.querySelectorAll('.ob-step-dot').forEach((d, i) => {
    d.classList.remove('active', 'done');
    if (i + 1 < obCurrentStep) d.classList.add('done');
    if (i + 1 === obCurrentStep) {
      d.classList.add('active');
      d.setAttribute?.('aria-current', 'step');
    } else {
      d.removeAttribute?.('aria-current');
    }
  });
  if (obCurrentStep === 3) void _obLoadLibrarySummary(epoch);
  if (obCurrentStep === 4) {
    _obFillFinishText();
    void _obLoadFeishuStatus();
  }
}

async function _obLoadLibrarySummary(epoch) {
  const summary = document.getElementById('ob-library-summary');
  if (!summary) return;
  summary.hidden = true;
  try {
    const response = await fetch('/api/papers?limit=1');
    if (!response.ok) return;
    const {total} = await response.json();
    if (epoch !== _obStepEpoch || !Number.isSafeInteger(total) || total < 1) return;
    summary.textContent = `当前本地论文库已有 ${total.toLocaleString()} 篇论文，可直接下一步，或继续补充导入新文件夹。`;
    summary.hidden = false;
  } catch { /* 论文库暂不可读时仍可导入。 */ }
}

async function obOpenModelSettings() {
  if (typeof window.openSettings !== 'function' || !document.getElementById('settings-modal')) {
    _obNotify('模型设置暂未就绪，请稍后从主界面打开设置。');
    return;
  }
  closeOnboarding();
  await window.openSettings();
  document.querySelector('.settings-tabs [data-tab="llm"]')?.click();
}

function obApplyApiPreset(id) {
  if (typeof API_PRESETS === 'undefined' || !Object.hasOwn(API_PRESETS, id)) return;
  const preset = API_PRESETS[id];
  const url = document.getElementById('ob-api-url');
  const model = document.getElementById('ob-api-model');
  const key = document.getElementById('ob-api-key');
  if (preset.provider !== 'openai' || !url || !model) return;
  if (key && _obNormalizeApiUrl(url.value) !== _obNormalizeApiUrl(preset.base_url)) key.value = '';
  url.value = preset.base_url;
  model.value = preset.model;
  _obDirty = true;
  _obSetInlineFeedback('');
  _obSyncApiKeyScope();
  _obInvalidateConnectionTest();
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
  _obRenderCliStatus();
}

function _obCliDraft() {
  return {
    provider: document.getElementById('ob-cli-provider')?.value || 'minimax_code',
    llm_model: (document.getElementById('ob-cli-model')?.value || '').trim(),
  };
}

function _obRenderCliStatus() {
  const provider = _obCliDraft().provider;
  document.getElementById('ob-codex-account-hint')?.toggleAttribute?.('hidden', provider !== 'codex_cli');
  const hint = document.getElementById('ob-cli-status-hint');
  if (!hint || !_obCliAgents) return;
  const agent = _obCliAgents.get(provider);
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
        hint.style.cssText = 'color: var(--warning); font-size: 12px; margin-top: 8px;';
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
  _obSetInlineFeedback('');

  try {
    if (source === 'cli') {
      _obCliProviderChosen = true;
      await obPostSettings(_obCliDraft());
    } else if (source === 'ollama') {
      const model = document.getElementById('ob-ollama-model')?.value?.trim() || '';
      const url = (document.getElementById('ob-ollama-url')?.value || 'http://localhost:11434').trim().replace(/\/+$/, '');
      if (!model) { _obSetInlineFeedback('请选择可用模型，或跳过后在设置中配置', 'warn'); return false; }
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
        _obSetInlineFeedback('请输入 API Key', 'warn');
        return false;
      }

      await obPostSettings({
        provider: 'openai',
        ...(apiKey ? { llm_api_key: apiKey } : {}),
        llm_base_url: baseUrl,
        llm_model: model,
      });
    }
    _obDirty = false;
    _obSavedInWizard = true;
    _obSavedDuringWizard = true;
    _obSetInlineFeedback('');
    return true;
  } catch (e) {
    _obSetInlineFeedback('未能确认配置保存生效：' + e.message
      + '\n向导已停在这一步，改完再点「下一步」。', 'error');
    return false;
  }
}

/**
 * 完成引导
 */
async function obFinish() {
  if (_obFinishing) return;
  _obStopFeishu();
  _obFinishing = true;
  try {
    if (!await _obPersistOutcome('completed')) return;
    closeOnboarding();
    // 刷新页面应用新配置
    window.location.reload();
  } finally {
    _obFinishing = false;
  }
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
  const stepEpoch = _obStepEpoch;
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
  if (stepEpoch === _obStepEpoch) await obGoToStep(4);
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
    host.innerHTML = '<div class="ob-hint">试试这些问题（点了会填进输入框）：</div>';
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
    warn.style.cssText = 'font-size:12px;color:var(--warning);margin-bottom:6px;';
    warn.textContent = '⚠️ 没能取到示例问题：' + ((e && e.message) || e);
    host.appendChild(warn);
  }
}

function _obFillFinishText() {
  const icon = document.getElementById('ob-finish-icon');
  const title = document.getElementById('ob-finish-title');
  const el = document.getElementById('ob-finish-text');
  const warnBox = document.getElementById('ob-finish-warning');
  const warnText = document.getElementById('ob-finish-warning-text');
  const warnActions = document.getElementById('ob-finish-warning-actions');
  const backBtn = document.getElementById('ob-finish-back-step2');

  const saved = _obSavedConfig || {};
  const hasSavedModel = !!(saved.llm_model || _obCliProviders.includes(saved.provider));
  const hasIndexWarning = !!_obFinishWarning;
  const unsavedDirty = !!_obDirty;
  const neverConfigured = !unsavedDirty && !_obSavedInWizard && !hasSavedModel;

  const warnings = [];
  if (unsavedDirty) {
    warnings.push('⚠️ 你的模型配置修改尚未保存，可返回第 2 步保存');
  } else if (neverConfigured) {
    warnings.push('⚠️ 当前尚未在第 2 步保存模型配置，可返回第 2 步完成配置');
  }
  if (hasIndexWarning) {
    warnings.push(_obFinishWarning);
  }

  const showWarningBox = warnings.length > 0;
  const needBackStep2 = unsavedDirty || neverConfigured;

  if (icon) {
    icon.textContent = showWarningBox ? '⚠️' : (_obSavedInWizard ? '🎉' : '✅');
  }
  if (title) {
    if (unsavedDirty) {
      title.textContent = '配置修改尚未保存';
    } else if (hasIndexWarning) {
      title.textContent = _obSavedInWizard ? '配置已保存（索引存在异常）' : '完成设置（索引存在异常）';
    } else if (_obSavedInWizard) {
      title.textContent = '配置已保存';
    } else if (hasSavedModel) {
      title.textContent = '沿用已有配置';
    } else {
      title.textContent = '尚未保存模型配置';
    }
  }

  if (warnBox) {
    warnBox.hidden = !showWarningBox;
    if (warnBox.dataset) {
      warnBox.dataset.state = !showWarningBox
        ? ''
        : (hasIndexWarning && _obFinishWarning.includes('失败') ? 'error' : 'warn');
    }
    const target = warnText || warnBox;
    target.textContent = warnings.join('\n');
    if (warnActions) warnActions.hidden = !needBackStep2;
    if (backBtn) backBtn.hidden = !needBackStep2;
  }

  if (!el) return;
  const baseText = '设置与论文保存在本机。选择云端模型后，请求会发送到你配置的服务。点击「完成」开始提问；模型可用性请以连接测试为准。';
  // _obFinishWarning 存的是「索引失败 / 等待超时」这类必须让用户看到的异常状态：
  // 有独立高对比警告框 #ob-finish-warning 时突出渲染到警告框，不再默默塞进普通正文末尾；
  // 若运行在缺少 #ob-finish-warning 的极简旧 DOM 中，仍降级附在正文里确保不被吞掉。
  el.textContent = (!warnBox && _obFinishWarning) ? `${baseText} ${_obFinishWarning}` : baseText;
}

// 飞书扫码会话只在完成页可见时保留。
const _obFeishuApi = '/api/im-bot';
const _obFeishuQrApi = _obFeishuApi + '/feishu/qr-setup';
const _obFeishuHosts = new Set([
  'open.feishu.cn', 'accounts.feishu.cn', 'open.larksuite.com',
  'accounts.larksuite.com', 'open.larkoffice.com',
]);
const _obFeishuStartLabel = '📱 扫码一键配置飞书机器人';
const _obFeishuWaiting = '等待手机飞书扫码并确认创建机器人…';
const _obFeishuConnectorLabels = {
  running: '运行中', stopped: '已停止', sdk_missing: '缺少飞书 SDK', error: '连接异常',
};
const _obFeishuErrors = {
  denied: '手机端拒绝了授权，请重新扫码。',
  expired: '二维码已过期，请重新扫码。',
  cancelled: '扫码已取消，请重新发起。',
  not_found: '扫码会话已失效，请重新发起。',
};
let _obFeishuStatusRequest;
let _obFeishuQr;

function _obFeishuVisible() {
  return obCurrentStep === 4 && !document.hidden && document.getElementById('onboarding-modal')?.classList.contains('open');
}

async function _obFeishuRequest(url, signal, body) {
  const response = await fetch(url, body ? {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body), signal,
  } : {signal});
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

function _obFeishuText(id, text) {
  const node = document.getElementById(id);
  if (node) node.textContent = text;
}

function _obSetFeishuStatus(text, state = '') {
  document.getElementById('ob-feishu-status')?.setAttribute?.('data-state', state);
  _obFeishuText('ob-feishu-status', text);
}

function _obSetFeishuStartLabel(replacing) {
  const button = document.getElementById('ob-feishu-qr-start');
  if (!button) return;
  button.textContent = replacing ? '重新扫码更换' : _obFeishuStartLabel;
  button.classList.toggle('ob-btn-secondary', replacing);
  button.classList.toggle('ob-btn-primary', !replacing);
}

function _obAbortFeishuStatus() {
  const request = _obFeishuStatusRequest;
  if (!request) return;
  _obFeishuStatusRequest = undefined;
  clearTimeout(request.timer);
  request.controller.abort();
}

async function _obLoadFeishuStatus() {
  if (!document.getElementById('ob-feishu-card') || !_obFeishuVisible() || _obFeishuQr || _obFinishing) return;
  _obAbortFeishuStatus();
  const request = {controller: new AbortController()};
  _obFeishuStatusRequest = request;
  request.timer = setTimeout(_obAbortFeishuStatus, 8000);
  const {signal} = request.controller;
  _obSetFeishuStartLabel(false);
  _obSetFeishuStatus('');
  try {
    const [config, status] = await Promise.all([
      _obFeishuRequest(_obFeishuApi + '/config', signal).catch(() => null),
      _obFeishuRequest(_obFeishuApi + '/connectors/status', signal).catch(() => null),
    ]);
    if (signal.aborted || !_obFeishuVisible()) return;
    const appId = config?.channels?.feishu?.app_id;
    const connector = status?.connectors?.feishu;
    if (appId) {
      _obSetFeishuStartLabel(true);
      if (connector?.state === 'running' && !connector.connecting && !connector.stopping) {
        _obSetFeishuStatus(`✅ 已连接飞书机器人（App ID: ${appId}）`, 'success');
      } else {
        _obSetFeishuStatus(`已配置飞书机器人（App ID: ${appId}） · 长连接：${_obFeishuConnectorText(connector)}`);
      }
    }
  } finally {
    if (_obFeishuStatusRequest === request) _obAbortFeishuStatus();
  }
}

function _obFeishuConnectorText(connector) {
  if (connector?.stopping) return '正在停止';
  if (connector?.connecting) return '正在连接';
  const state = connector?.state;
  return Object.hasOwn(_obFeishuConnectorLabels, state) ? _obFeishuConnectorLabels[state] : '状态待确认';
}

function _obOfficialFeishuUrl(value) {
  if (typeof value !== 'string' || !/^https:\/\/[^/]/i.test(value) || /[\s\\]/.test(value)) return '';
  try {
    const url = new URL(value);
    return _obFeishuHosts.has(url.hostname) && !url.username && !url.password && !url.port ? url.href : '';
  } catch { return ''; }
}

function _obRenderFeishuQr(data, url) {
  const image = document.getElementById('ob-feishu-qr-img');
  const link = document.getElementById('ob-feishu-qr-link');
  if (url) {
    image?.setAttribute?.('src', data.qr_svg_data_uri);
    link?.setAttribute?.('href', url);
  } else {
    image?.removeAttribute?.('src');
    link?.removeAttribute?.('href');
  }
  _obFeishuText('ob-feishu-qr-code', data?.user_code || '');
  _obFeishuLinkFeedback('');
  document.getElementById('ob-feishu-qr-panel')?.toggleAttribute?.('hidden', !url);
  document.getElementById('ob-feishu-qr-start')?.setAttribute?.('aria-expanded', String(!!url));
}

function _obStopFeishu(message = '', state = '') {
  _obAbortFeishuStatus();
  const qr = _obFeishuQr;
  if (!qr) return;
  _obFeishuQr = undefined;
  clearTimeout(qr.timer);
  qr.controller.abort();
  _obRenderFeishuQr();
  document.getElementById('ob-feishu-qr-start')?.removeAttribute?.('disabled');
  _obSetFeishuStatus(message, state);
}

async function _obRequestFeishuQr(qr, path, body) {
  const timer = qr.timer = setTimeout(() => {
    if (_obFeishuQr === qr) _obStopFeishu('飞书扫码请求超时，请重试。', 'error');
  }, 15000);
  try {
    return await _obFeishuRequest(_obFeishuQrApi + path, qr.controller.signal, body);
  } finally {
    clearTimeout(timer);
  }
}

function _obScheduleFeishuPoll(qr, data) {
  _obSetFeishuStatus(data.message || _obFeishuWaiting);
  if (Number.isFinite(data.interval) && data.interval > 0) qr.interval = data.interval;
  qr.timer = setTimeout(() => _obPollFeishuQr(qr), qr.interval * 1000);
}

function _obFeishuFailure(data) {
  const status = data?.status;
  return data?.message || (Object.hasOwn(_obFeishuErrors, status) ? _obFeishuErrors[status] : '飞书扫码配置失败，请重试。');
}

async function obStartFeishuQr() {
  const start = document.getElementById('ob-feishu-qr-start');
  if (!start || _obFeishuQr || _obFinishing || !_obFeishuVisible()) return;
  _obAbortFeishuStatus();
  const qr = _obFeishuQr = {controller: new AbortController(), interval: 5};
  start.setAttribute('disabled', '');
  _obSetFeishuStatus('正在获取飞书授权二维码…');
  try {
    const data = await _obRequestFeishuQr(qr, '/start', {brand: 'feishu', auto_start: true});
    if (_obFeishuQr !== qr || !_obFeishuVisible()) return;
    if (data?.status !== 'pending') return _obStopFeishu(_obFeishuFailure(data), 'error');
    const url = _obOfficialFeishuUrl(data.verification_uri_complete);
    if (!url || typeof data.session_id !== 'string' || !data.session_id.trim()
        || typeof data.qr_svg_data_uri !== 'string' || !data.qr_svg_data_uri.startsWith('data:image/svg+xml;base64,')) {
      return _obStopFeishu('飞书返回的授权链接或二维码无效，请重试。', 'error');
    }
    qr.sessionId = data.session_id;
    qr.url = url;
    _obRenderFeishuQr(data, url);
    _obScheduleFeishuPoll(qr, data);
  } catch {
    if (_obFeishuQr === qr) _obStopFeishu('无法获取飞书授权二维码，请稍后重试或前往设置。', 'error');
  }
}

async function _obPollFeishuQr(qr) {
  if (_obFeishuQr !== qr || !_obFeishuVisible()) return;
  try {
    const data = await _obRequestFeishuQr(qr, '/poll/' + encodeURIComponent(qr.sessionId));
    if (_obFeishuQr !== qr || !_obFeishuVisible()) return;
    if (data?.status === 'pending' || data?.status === 'slow_down') {
      _obScheduleFeishuPoll(qr, data);
    } else if (data?.status === 'completed') {
      const summary = [
        '✅ 飞书机器人已配置',
        data.app_id && `App ID: ${data.app_id}`,
        data.open_id && `Open ID: ${data.open_id}${data.whitelist_added ? '（已加入白名单）' : ''}`,
        `长连接：${_obFeishuConnectorText(data.connector)}`,
      ].filter(Boolean).join(' · ');
      _obStopFeishu(summary, 'success');
      _obSetFeishuStartLabel(true);
    } else {
      _obStopFeishu(_obFeishuFailure(data), 'error');
    }
  } catch {
    if (_obFeishuQr === qr) _obStopFeishu('无法读取飞书扫码结果，请重试。', 'error');
  }
}

function obCancelFeishuQr() {
  const sessionId = _obFeishuQr?.sessionId;
  if (!sessionId) return;
  _obStopFeishu('已停止扫码。');
  void _obFeishuRequest(_obFeishuQrApi + '/cancel', undefined, {session_id: sessionId}).catch(() => {});
}

function _obFeishuLinkFeedback(message) {
  _obFeishuText('ob-feishu-link-feedback', message);
  document.getElementById('ob-feishu-link-feedback')?.toggleAttribute?.('hidden', !message);
}

async function obCopyFeishuQrLink() {
  const qr = _obFeishuQr;
  if (!qr?.url) return;
  let message = '已复制授权链接。';
  try {
    await navigator.clipboard.writeText(qr.url);
  } catch {
    message = '无法复制授权链接，请直接在浏览器打开授权页。';
  }
  if (_obFeishuQr === qr) _obFeishuLinkFeedback(message);
}

async function obOpenFeishuQrLink(event) {
  const qr = _obFeishuQr;
  const bridge = window.pywebview?.api;
  if (!qr?.url || typeof bridge?.open_external !== 'function') return;
  event.preventDefault();
  try {
    if ((await bridge.open_external(qr.url))?.ok) return;
  } catch { /* 桌面桥接不可用时仍可复制授权链接。 */ }
  if (_obFeishuQr === qr) _obFeishuLinkFeedback('无法打开系统浏览器，请复制授权链接。');
}

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || event.isComposing || !document.getElementById('onboarding-modal')?.classList.contains('open')) return;
  if (document.getElementById('ob-config-warning')?.classList.contains('open')) return;
  closeOnboarding();
  event.preventDefault?.();
}, true);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) _obStopFeishu('扫码已暂停，请重新发起。');
});
window.addEventListener?.('pagehide', () => _obStopFeishu());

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
  color: var(--fg-strong, var(--fg));
}
.ob-warn-icon { font-size: 22px; }
.ob-warn-close {
  background: transparent; border: none; color: var(--fg-muted, var(--fg-dim));
  font-size: 22px; cursor: pointer; padding: 0 6px; line-height: 1;
}
.ob-warn-close:hover { color: var(--fg-strong, var(--fg)); }
.ob-warn-intro {
  font-size: 13px; color: var(--fg-muted, var(--fg-dim));
  margin: 0 0 14px 0; line-height: 1.55;
}
.ob-warn-intro code, .ob-warn-hint code {
  background: var(--bg-subtle, var(--bg));
  padding: 1px 5px; border-radius: 3px;
  font-size: 12px; color: var(--warning);
}
.ob-warn-list {
  display: flex; flex-direction: column; gap: 8px;
  margin-bottom: 14px;
}
.ob-warn-item {
  display: flex; gap: 10px; align-items: flex-start;
  background: color-mix(in srgb, var(--warning) 8%, transparent);
  border: 1px solid color-mix(in srgb, var(--warning) 30%, transparent);
  border-left-width: 3px;
  border-radius: 6px;
  padding: 10px 12px;
  font-size: 13px; line-height: 1.5;
  color: var(--fg-strong, var(--fg));
}
.ob-warn-item.ob-warn-high {
  border-left-color: var(--error);
  background: color-mix(in srgb, var(--error) 8%, transparent);
  border-color: color-mix(in srgb, var(--error) 40%, transparent);
  border-left-width: 3px;
}
.ob-warn-item.ob-warn-medium {
  border-left-color: var(--warning);
}
.ob-warn-item.ob-warn-low {
  border-left-color: var(--accent);
}
.ob-warn-badge {
  flex-shrink: 0;
  background: color-mix(in srgb, var(--error) 15%, transparent);
  color: var(--error);
  font-size: 11px; font-weight: 600;
  padding: 2px 8px; border-radius: 10px;
  align-self: flex-start;
  white-space: nowrap;
}
.ob-warn-item.ob-warn-medium .ob-warn-badge {
  background: color-mix(in srgb, var(--warning) 15%, transparent);
  color: var(--warning);
}
.ob-warn-item.ob-warn-low .ob-warn-badge {
  background: var(--accent-soft);
  color: var(--accent-ink, var(--accent));
}
.ob-warn-msg { flex: 1; word-break: break-word; }
.ob-warn-hint {
  font-size: 12px;
  color: var(--fg-muted, var(--fg-dim));
  background: var(--bg-subtle, var(--bg));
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
      _obDirty = true;
      _obSetInlineFeedback('');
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
let _obTypedApiKeyScope = '';
const _obCliProviders = ['minimax_code', 'claude_code', 'codex_cli', 'antigravity_cli', 'pi_cli', 'hermes_cli'];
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

function _obNormalizeApiUrl(value) {
  return String(value || '').trim().replace(/\/+$/, '');
}

function _obSyncApiKeyScope(field) {
  const key = document.getElementById('ob-api-key');
  if (!key) return;
  const url = document.getElementById('ob-api-url')?.value || '';
  const scope = _obNormalizeApiUrl(url);
  if (!key.value || field === key || !_obTypedApiKeyScope) {
    _obTypedApiKeyScope = key.value ? scope : '';
  } else if (_obTypedApiKeyScope !== scope) {
    key.value = '';
    _obTypedApiKeyScope = '';
  }
  key.placeholder = _obCanReuseKey('openai', url) ? '已保存；同一服务留空沿用' : '填写 API Key';
}

function _obWatchDraft() {
  const fields = [...document.querySelectorAll('input[name="llm-source"]'), ..._obDraftIds.map(id => document.getElementById(id))];
  for (const field of fields) {
    if (!field || _obWatchedDraft.has(field)) continue;
    _obWatchedDraft.add(field);
    const changed = () => {
      _obDirty = true;
      _obSetInlineFeedback('');
      _obInvalidateConnectionTest();
      if (field.name === 'llm-source' && field.checked) {
        document.querySelectorAll('.llm-source-option').forEach(option => {
          option.classList.toggle('selected', option.querySelector('input') === field);
        });
      }
      if (field === document.getElementById('ob-api-url') || field === document.getElementById('ob-api-key')) {
        _obSyncApiKeyScope(field);
      }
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
  const modal = document.getElementById('onboarding-modal');
  if (modal && modal.classList && modal.classList.contains('open')) {
    _obSetInlineFeedback(message, 'warn');
    return;
  }
  if (typeof window !== 'undefined' && window.Chat && typeof window.Chat.toast === 'function') {
    window.Chat.toast(message, 'warn');
  } else if (typeof showToast === 'function') {
    showToast(message);
  } else if (typeof console !== 'undefined' && console.warn) {
    console.warn('[onboarding]', message);
  }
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
    if (key) {
      key.value = '';
      _obTypedApiKeyScope = '';
      _obSyncApiKeyScope();
    }
    obToggleConfig(source);
    if (obCurrentStep === 2) void _obPrepareModelStep();
    if (obCurrentStep === 4) _obFillFinishText();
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
