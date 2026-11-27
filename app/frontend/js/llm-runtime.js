/* G-008-3：状态栏与详情共用观测口径；模型目录不认证生成能力。 */
(function (global) {
  'use strict';
  function view(data) {
    const r = data && data.runtime;
    const states = ['ok', 'error', 'unknown', 'unconfigured'];
    const valid = r && states.includes(r.status) && typeof r.configured === 'boolean';
    const provider = valid && typeof r.provider === 'string' ? r.provider : (data && data.configured_provider) || '-';
    const model = valid && typeof r.model === 'string' ? r.model : (data && data.model) || '';
    let state = valid ? r.status : 'unknown';
    const fresh = valid && r.evidence === 'generation' && Number.isFinite(r.age_seconds)
      && r.age_seconds >= 0 && Number.isFinite(r.ttl_seconds) && r.age_seconds < r.ttl_seconds
      && Number.isFinite(r.checked_at);
    if ((state === 'ok' || state === 'error') && !fresh) state = 'unknown';
    const label = { ok: '最近回复成功', error: '最近回复失败', unknown: '生成未验证', unconfigured: '未完成配置' }[state];
    const reason = valid && typeof r.reason === 'string' ? r.reason : '尚未取得当前模型的生成观测';
    const age = fresh ? ` · ${Math.floor(r.age_seconds)} 秒前 · 观测有效 ${r.ttl_seconds} 秒` : '';
    return { state, provider, model, label, title: `${provider} · ${model || '未配置模型'}：${reason}${age}` };
  }
  global.LLMRuntimeView = { view };
})(window);
