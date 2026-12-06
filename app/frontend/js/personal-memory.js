// C-005-2：真实响应后才更新状态；正文一律 textContent，存储失败保留待保存输入。
(function () {
  'use strict';
  let snapshot = null, busy = false, editing = false;
  const el = id => document.getElementById('personal-memory-' + id);
  function notice(text, failed) {
    el('notice').textContent = text;
    el('notice').className = failed ? 'personal-memory-error' : '';
  }
  function controls() {
    for (const id of ['enabled', 'key', 'value', 'save', 'cancel']) el(id).disabled = busy || !snapshot;
    const autoEl = el('auto-record');
    if (autoEl) autoEl.disabled = busy || !snapshot || snapshot.enabled !== true;
    el('key').disabled = busy || !snapshot || editing;
    el('refresh').disabled = busy;
    el('list').querySelectorAll('button').forEach(button => { button.disabled = busy; });
  }
  function clearForm() {
    editing = false; el('key').value = ''; el('value').value = '';
  }
  function render(data) {
    snapshot = data; el('enabled').checked = data.enabled === true;
    const autoEl = el('auto-record');
    if (autoEl) autoEl.checked = data.auto_record !== false;
    const list = el('list'); list.replaceChildren();
    for (const item of data.items) {
      const row = document.createElement('div'); row.className = 'personal-memory-item';
      const name = document.createElement('strong'); name.textContent = item.key;
      const value = document.createElement('pre'); value.textContent = item.value;
      const actions = document.createElement('div'); actions.className = 'personal-memory-actions';
      const edit = document.createElement('button'); edit.type = 'button'; edit.textContent = '修改';
      edit.setAttribute('aria-label', '修改记忆：' + item.key);
      edit.addEventListener('click', () => {
        editing = true; el('key').value = item.key; el('value').value = item.value;
        controls(); el('value').focus();
      });
      const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '删除';
      remove.setAttribute('aria-label', '删除记忆：' + item.key);
      remove.addEventListener('click', () => request('/facts', 'DELETE', { key: item.key }, () => {
        if (el('key').value === item.key) clearForm();
      }));
      actions.append(edit, remove); row.append(name, value, actions); list.append(row);
    }
    const autoPart = autoEl ? ' · 自动记录' + (data.auto_record !== false ? '已开启' : '已关闭') : '';
    notice((data.enabled ? '已启用' : '未启用') + autoPart + ' · 已保存 ' + data.count + ' 条个人记忆', false);
  }
  async function request(path = '', method = 'GET', body, afterSuccess) {
    if (busy) return;
    busy = true; controls();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch('/api/personal-memory' + path, {
        method, signal: controller.signal, cache: 'no-store',
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '个人记忆操作失败，请重新读取。');
      if (data.status !== 'ok' || !Array.isArray(data.items) || typeof data.enabled !== 'boolean') {
        throw new Error('个人记忆响应不完整，请重新读取。');
      }
      if (afterSuccess) afterSuccess();
      render(data);
    } catch (error) {
      el('enabled').checked = !!(snapshot && snapshot.enabled);
      const autoEl = el('auto-record');
      if (autoEl) autoEl.checked = !!(snapshot && snapshot.auto_record !== false);
      notice(error.name === 'AbortError' ? '个人记忆请求超时；保存情况未确认，请重新读取。' : error.message, true);
    } finally {
      clearTimeout(timer); busy = false; controls();
    }
  }
  function mountStatus(host, payload) {
    if (!host || !payload) return;
    const count = Number.isInteger(payload.used_count) && payload.used_count >= 0 ? payload.used_count : 0;
    const omitted = Number.isInteger(payload.omitted_count) && payload.omitted_count > 0 ? payload.omitted_count : 0;
    const texts = {
      disabled: '个人记忆未启用', empty: '个人记忆已启用 · 尚无记录',
      unavailable: '个人记忆读取失败 · 本轮未使用', omitted: '个人记忆超过本轮容量 · 本轮未使用',
      used: '本轮已带入 ' + count + ' 条个人记忆' + (omitted ? ' · ' + omitted + ' 条超出容量' : ''),
    };
    if (!texts[payload.state]) return;
    let node = host.querySelector('.personal-memory-status');
    if (!node) { node = document.createElement('div'); node.className = 'personal-memory-status'; host.appendChild(node); }
    node.dataset.state = payload.state; node.textContent = texts[payload.state];
  }
  window.PersonalMemory = { load: request, mountStatus };
  if (!el('card')) return;
  el('enabled').addEventListener('change', () => request('/settings', 'PUT', { enabled: el('enabled').checked }));
  if (el('auto-record')) {
    el('auto-record').addEventListener('change', () => request('/settings', 'PUT', { auto_record: el('auto-record').checked }));
  }
  el('save').addEventListener('click', () => request('/facts', 'PUT', { key: el('key').value, value: el('value').value }, clearForm));
  el('cancel').addEventListener('click', () => { clearForm(); controls(); });
  el('refresh').addEventListener('click', () => request());
  document.addEventListener('click', event => {
    if (event.target && event.target.closest('.settings-tabs [data-tab="memory"]')) request();
  });
  request();
})();
