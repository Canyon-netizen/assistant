/* 执行与跨 CLI 迁移工作室：后端快照是唯一业务真源。 */
(() => {
  'use strict';
  const BASE = '/api/execution';
  const tabs = { tasks: '任务与迁移', adapters: '执行适配器', portable: '便携恢复', architecture: '领域架构' };
  const state = { tab: 'tasks', tasks: [], adapters: [], custom_presets: [], zero_cli_capable: null, architecture: null, errors: {}, updatedAt: null };
  let root, timer, visible = false, revision = 0, refreshing = false, pendingRefresh = null, bundle = null, returnFocus;
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const json = value => JSON.stringify(value, null, 2);
  const icon = name => window.RAIcons?.svg?.(name, { size: 18 }) || '';
  const badge = (text, tone = '') => `<span class="mh-badge ${tone}">${escapeHtml(text)}</span>`;
  const pre = value => `<pre>${escapeHtml(typeof value === 'string' ? value : json(value))}</pre>`;
  const button = (action, label, id = '') => `<button type="button" data-action="${action}" data-id="${escapeHtml(id)}">${escapeHtml(label)}</button>`;
  const input = (name, label, required = false, value = '') => `<label>${escapeHtml(label)}<input name="${name}" value="${escapeHtml(value)}" ${required ? 'required' : ''}></label>`;
  const check = (name, label) => `<label class="mh-check"><input type="checkbox" name="${name}">${escapeHtml(label)}</label>`;
  const select = (name, label, values) => `<label>${escapeHtml(label)}<select name="${name}">${values.map(v => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`).join('')}</select></label>`;
  const executors = exclude => state.adapters.filter(a => a.executor_id !== exclude).map(a => `<option value="${escapeHtml(a.executor_id)}">${escapeHtml(a.label || a.executor_id)} · ${escapeHtml(a.executor_id)}</option>`).join('');
  const executorSelect = exclude => `<label>执行器<select name="${exclude ? 'target_executor' : 'executor_id'}" required><option value="">请选择执行器</option>${executors(exclude)}</select></label>`;
  const statusLabels = { running: '执行中', completed: '已完成', failed: '失败', stopped: '已停止', migrating: '迁移中', interrupted_recoverable: '中断 · 可恢复', pending: '待执行' };
  const tone = s => ['completed', 'ok'].includes(s) ? 'mh-good' : ['failed', 'down'].includes(s) ? 'mh-bad' : ['running', 'migrating', 'degraded', 'interrupted_recoverable'].includes(s) ? 'mh-warn' : '';

  async function api(path, method = 'GET', body) {
    const response = await fetch(path.startsWith('/api/') ? path : BASE + path, { method, credentials: 'same-origin', headers: body === undefined ? {} : { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : json(body) });
    let data;
    try { data = await response.json(); } catch { throw new Error(`HTTP ${response.status}：服务未返回有效 JSON`); }
    if (!response.ok) {
      const label = { 409: '操作阻塞：旧进程未退出或工作区冲突', 422: '校验失败', 403: '访问被拒绝' }[response.status] || '请求失败';
      throw new Error(`${label}（HTTP ${response.status}）\n${typeof data.detail === 'string' ? data.detail : json(data.detail ?? data)}`);
    }
    return data;
  }
  function styles() {
    if (document.getElementById('migration-hub-style')) return;
    const style = document.createElement('style');
    style.id = 'migration-hub-style';
    style.textContent = `@layer components {
      .mh { color:var(--fg); background:var(--bg); font-family:var(--font-ui); font-size:var(--fs-base); padding:var(--space-xl); box-sizing:border-box; width:100%; min-width:0; }
      dialog.mh { width:min(1160px,94vw); max-height:92vh; border:1px solid var(--border-strong); border-radius:var(--radius-md); }
      .mh *, .mh *::before { box-sizing:border-box; } .mh [hidden] { display:none!important; }
      .mh header,.mh .mh-row { display:flex; align-items:center; justify-content:space-between; gap:var(--space-md); flex-wrap:wrap; }
      .mh h2 { font-size:calc(var(--fs-lg)*1.5); margin:var(--space-sm) 0; color:var(--fg-strong); letter-spacing:-.03em; }
      .mh h3 { margin:0 0 var(--space-md); font-size:var(--fs-lg); overflow-wrap:anywhere; } .mh p { line-height:1.7; }
      .mh small,.mh .mh-muted { color:var(--fg-dim); } .mh nav { display:flex; gap:var(--space-sm); margin:var(--space-xl) 0; border-bottom:1px solid var(--border); padding-bottom:var(--space-md); flex-wrap:wrap; }
      .mh button { cursor:pointer; border:1px solid var(--border-strong); border-radius:var(--radius); background:var(--bg-elevated); color:var(--fg); padding:var(--space-sm) var(--space-md); font:inherit; }
      .mh button:hover { background:var(--bg-hover); } .mh button[aria-selected=true],.mh button[type=submit] { background:var(--accent); color:var(--on-accent); border-color:var(--accent); }
      .mh button:disabled { opacity:.5; cursor:wait; } .mh :focus-visible { outline:2px solid var(--focus-ring); outline-offset:3px; }
      .mh .mh-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr)); gap:var(--space-lg); }
      .mh article,.mh .mh-panel { border:1px solid var(--border); border-radius:var(--radius-md); padding:var(--space-xl); background:var(--bg-elevated); margin-bottom:var(--space-lg); }
      .mh form { display:grid; gap:var(--space-md); } .mh label { display:grid; gap:var(--space-sm); color:var(--fg-dim); }
      .mh input:not([type=checkbox]),.mh textarea,.mh select { width:100%; min-width:0; padding:var(--space-md); border:1px solid var(--border-strong); border-radius:var(--radius); background:var(--bg-input); color:var(--fg); font:inherit; }
      .mh textarea { min-height:110px; resize:vertical; } .mh .mh-check { display:flex; align-items:center; } .mh .mh-actions { display:flex; flex-wrap:wrap; gap:var(--space-sm); margin:var(--space-md) 0; }
      .mh .mh-badge { display:inline-block; border:1px solid var(--border); border-radius:var(--radius); padding:var(--space-xs) var(--space-sm); margin:var(--space-xs); color:var(--fg-dim); font-size:var(--fs-sm); }
      .mh .mh-good { color:var(--success); } .mh .mh-bad { color:var(--error); } .mh .mh-warn { color:var(--warning); }
      .mh pre { white-space:pre-wrap; overflow-wrap:anywhere; background:var(--bg-code); padding:var(--space-md); border-radius:var(--radius); max-height:440px; overflow:auto; font-family:var(--font-mono); }
      .mh summary { cursor:pointer; padding:var(--space-sm) 0; } .mh .mh-notice { border-left:3px solid var(--warning); padding:var(--space-md); background:var(--bg-input); white-space:pre-wrap; overflow-wrap:anywhere; }
      .mh .mh-dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:currentColor; margin-right:var(--space-sm); }
      .mh .mh-task:target { border-color:var(--accent); } @media(max-width:640px) { .mh { padding:var(--space-md); } .mh article,.mh .mh-panel { padding:var(--space-lg); } }
    }`;
    document.head.appendChild(style);
  }
  function tasksView() {
    return `<section class="mh-panel"><small>EXECUTION / 新的研究任务</small><h3>一个任务，自由选择执行方式</h3><form data-form="start"><div class="mh-grid">${executorSelect()}${input('workdir', '工作目录（可选）')}${input('model', '模型（可选）')}</div><label>任务目标<textarea name="goal" required maxlength="16000"></textarea></label>${check('allow_write', '允许写入工作区（默认关闭）')}<div><button type="submit">启动任务</button></div></form></section><div data-task-list>${taskCards()}</div>`;
  }
  function taskCards() {
    return state.tasks.map(t => `<article class="mh-task" data-task="${escapeHtml(t.task_id)}" tabindex="-1"><div class="mh-row"><h3>${escapeHtml(t.goal)}</h3><span>${badge(t.current_executor)}${badge(statusLabels[t.status] || t.status, tone(t.status))}</span></div><p class="mh-muted">代次 ${escapeHtml(t.lease_generation)} · 更新 ${escapeHtml(t.updated_at)}<br>工作区 ${escapeHtml(t.workdir)}</p><div class="mh-actions">${button('detail', '结果与检查点', t.task_id)}${button('checkpoint', '保存检查点', t.task_id)}${button('migration', '迁移到 CLI / API', t.task_id)}${['running','migrating'].includes(t.status) ? button('stop', '停止执行器', t.task_id) : ''}${button('export', '导出便携任务包', t.task_id)}${button('asset', '提取为资产', t.task_id)}</div><div data-detail hidden></div><form data-form="migrate" data-id="${escapeHtml(t.task_id)}" hidden><h3>冻结当前执行器并交接</h3>${executorSelect(t.current_executor)}<label>交接补充说明<textarea name="extra_instruction" maxlength="4000"></textarea></label>${input('restore_to_workdir', '目标工作区恢复路径（可选）')}${check('require_isolation','要求工作区隔离')}<div><button type="submit">冻结并迁移</button></div></form></article>`).join('') || '<p class="mh-muted">暂无任务。从上方选择执行器，启动第一个任务。</p>';
  }
  function adaptersView() {
    return `<p>${badge(state.zero_cli_capable === null ? '零 CLI：未知' : state.zero_cli_capable ? '零 CLI 能力已注册' : '零 CLI 能力未注册', state.zero_cli_capable ? 'mh-good' : '')} <small>能力就绪不等于服务可用，请查看动态探测。</small></p><div class="mh-grid">${state.adapters.map(a => {
      const p = a.probe, known = typeof p?.available === 'boolean', iso = a.isolation || {};
      return `<article><h3>${escapeHtml(a.label || a.executor_id)}</h3><small>${escapeHtml(a.executor_id)}</small><p>${escapeHtml(a.description)}</p><h4>静态能力宣言</h4>${badge(({api:'HTTP API',cli:'内置 CLI',custom_cli:'自定义 CLI'})[a.kind] || a.kind)}${badge(`写入：${a.supports_write ? '支持' : '不支持'}`)}${badge(`工具：${a.supports_tools ? '支持' : '不支持'}`)}<p>${['fs_boundary','network_boundary','enforcement','process_boundary'].map(k => badge(`${k}: ${iso[k] ?? '未知'}`)).join('')}</p><details><summary>不可迁移原生状态</summary>${pre(a.non_transferable_state || [])}</details><h4>动态探测</h4><p class="${known ? p.available ? 'mh-good' : 'mh-bad' : 'mh-muted'}"><span class="mh-dot"></span>${known ? p.available ? '可用' : '不可用' : '未探测 / 未知'}</p><p>${escapeHtml(p?.reason || '')}</p><small>探测时间：${escapeHtml(p?.checked_at || '未探测')}<br>路径：${escapeHtml(p?.binary_path || '未提供')}<br>版本：${escapeHtml(p?.version || '未知')}</small>${a.executor_id.startsWith('custom:') ? `<div class="mh-actions">${button('unregister','注销',a.executor_id)}</div>` : ''}</article>`;
    }).join('')}</div><section class="mh-panel"><h3>注册自定义 CLI</h3><div class="mh-actions">${state.custom_presets.map((p,i) => button('preset',p.label,String(i))).join('')}</div><form data-form="custom"><div class="mh-grid">${input('executor_id','执行器 ID（custom:...）',true)}${input('cli_binary','二进制路径 / 名称',true)}${input('label','显示名称')}</div><label>参数列表（JSON 字符串数组；支持 {model} / {prompt} / {workdir}）<textarea name="cli_args">[]</textarea></label><div class="mh-grid">${select('cli_input_mode','输入模式',['stdin','arg'])}${select('cli_output_mode','输出模式',['text','jsonl'])}${select('fs_boundary','文件边界',['none','readonly_tools','workdir_sandbox','container'])}${select('network_boundary','网络边界',['unrestricted','restricted','none'])}${select('enforcement','强制机制',['none','os_sandbox','cli_flags','in_process_tools'])}</div><p class="mh-muted">隔离标签是能力声明，须与 CLI 实际强制机制一致。已存在的 ID 将被替换。</p><div><button type="submit">注册执行器</button></div></form></section>`;
  }
  function portableView() {
    return `<section class="mh-panel"><h3>在新的工作区接续任务</h3><p class="mh-notice">SHA-256 仅校验传输完整性，不代表来源可信。请先核实来源和文件内容，再选择恢复文件或允许覆盖。</p><form data-form="import"><label>上传便携包<input type="file" name="file" accept=".json,.nexus-task.json,application/json"></label><label>便携任务包 JSON<textarea name="bundle" required rows="12"></textarea></label>${input('target_workdir','目标工作区目录',true)}${check('restore_files','同时恢复变更文件与二进制快照')}${check('allow_overwrite','允许覆盖目标已有冲突文件')}<div><button type="submit">校验并导入</button></div></form></section>`;
  }
  function architectureView() {
    const report = state.architecture;
    if (!report) return '<p>尚未获取领域架构快照。</p>';
    return `<p class="mh-muted">直接投影后端领域快照 · 最近读取 ${escapeHtml(state.updatedAt)}</p><div class="mh-grid">${(report.domains || []).map(d => {
      const modules = (report.modules || []).filter(m => m.domain === d.id);
      return `<article><div class="mh-row"><h3>${icon(d.icon_name)} ${escapeHtml(d.label)}</h3>${badge(d.health,tone(d.health))}</div><p>${escapeHtml(d.description)}</p>${badge(`已注册 ${d.registered_count} / ${d.module_count}`)}${badge(`路由 ${modules.reduce((sum,m) => sum + (Number(m.route_count) || 0),0)}`)}<h4>能力清单</h4>${[...new Set(modules.flatMap(m => m.capabilities || []))].map(c => badge(c)).join('') || '<p>无已声明能力</p>'}<details><summary>故障隔离详情 · ${escapeHtml(d.failed_count)}</summary>${pre(report.fault_domains?.[d.id] || [])}</details><details><summary>模块注册记录</summary>${pre(modules)}</details></article>`;
    }).join('')}</div>`;
  }
  function render() {
    if (!root) return;
    root.innerHTML = `<header><div><small>RESEARCH / EXECUTION STUDIO</small><h2>${icon('cpu-exchange')} 跨 CLI 执行与迁移</h2><p class="mh-muted">保留任务上下文，让执行方式随研究而变。</p></div><div class="mh-actions">${button('refresh','刷新快照')}${button('close','关闭')}</div></header><nav role="tablist" aria-label="执行与迁移分区">${Object.entries(tabs).map(([id,label]) => `<button type="button" role="tab" id="mh-tab-${id}" aria-controls="mh-content" aria-selected="${state.tab === id}" tabindex="${state.tab === id ? 0 : -1}" data-tab="${id}">${label}</button>`).join('')}</nav><div data-notice role="status" aria-live="polite"></div><div data-errors>${Object.entries(state.errors).map(([k,v]) => `<p class="mh-notice mh-bad">${escapeHtml(k)}：${escapeHtml(v)}</p>`).join('')}</div><section id="mh-content" role="tabpanel" aria-labelledby="mh-tab-${state.tab}">${({ tasks: tasksView, adapters: adaptersView, portable: portableView, architecture: architectureView })[state.tab]()}</section><section data-export class="mh-panel" hidden></section>`;
  }
  function notice(message, bad = false) {
    const node = root?.querySelector('[data-notice]');
    if (node) node.innerHTML = `<p class="mh-notice ${bad ? 'mh-bad' : ''}">${escapeHtml(message)}</p>`;
  }
  async function refresh() {
    if (refreshing) { await pendingRefresh; return getState(); }
    refreshing = true;
    const rev = revision;
    try {
      pendingRefresh = Promise.allSettled([
        ['tasks','/tasks'], ['adapters','/adapters?probe=true'], ['architecture','/api/architecture/domains']
      ].map(async ([key,path]) => {
        try {
          const data = await api(path);
          if (rev !== revision) return;
          if (key === 'adapters') {
            state.adapters = Array.isArray(data.adapters) ? data.adapters : [];
            state.custom_presets = Array.isArray(data.custom_presets) ? data.custom_presets : [];
            state.zero_cli_capable = typeof data.zero_cli_capable === 'boolean' ? data.zero_cli_capable : null;
          } else {
            state[key] = key === 'tasks' ? (Array.isArray(data.tasks) ? data.tasks : []) : data;
          }
          delete state.errors[key];
        } catch (e) { if (rev === revision) state.errors[key] = e.message; }
      }));
      await pendingRefresh;
      if (rev === revision) {
        state.updatedAt = new Date().toLocaleString();
        // 数据刷新保留用户正在编辑的表单；显式刷新和切换标签才重绘。
        if (root && !root.querySelector('form :focus') && !root.querySelector('form[data-dirty]') && !bundle && !root.querySelector('[data-detail]:not([hidden])')) render();
      }
    } finally { refreshing = false; }
    return getState();
  }
  function locate(id) {
    const card = [...(root?.querySelectorAll('[data-task]') || [])].find(n => n.dataset.task === id);
    card?.scrollIntoView?.({ block:'center', behavior:'smooth' }); card?.focus();
  }
  function showExport(data) {
    bundle = data;
    const env = data.envelope || {}, panel = root.querySelector('[data-export]');
    panel.hidden = false;
    panel.innerHTML = `<h3>便携任务包</h3><p>content_sha256</p>${pre(env.content_sha256)}<p>${escapeHtml(env.integrity_note)}</p><h4>显式不可迁移原生状态披露</h4>${pre(env.non_transferable_disclosure || [])}<div class="mh-actions">${button('copy','复制完整 JSON')}${button('download','下载 .nexus-task.json')}</div>${pre(data)}`;
    panel.scrollIntoView?.({block:'start'});
  }
  async function click(event) {
    const tab = event.target.closest('[data-tab]');
    if (tab) { state.tab = tab.dataset.tab; render(); root.querySelector(`[data-tab="${state.tab}"]`)?.focus(); return; }
    const b = event.target.closest('[data-action]');
    if (!b || b.disabled) return;
    const { action, id } = b.dataset, path = `/tasks/${encodeURIComponent(id)}`;
    try {
      if (action === 'close') return close();
      if (action === 'migration') { const f = b.closest('article').querySelector('form'); f.hidden = !f.hidden; return; }
      if (action === 'asset') { if (!window.AssetStudio?.open) throw new Error('资产工作室尚未加载'); window.AssetStudio.open({ tab:'extract', taskId:id }); return; }
      if (action === 'preset') {
        const p = state.custom_presets[Number(id)], f = root.querySelector('[data-form=custom]');
        for (const [k,v] of Object.entries({ ...p, executor_id:`custom:${p.id}`, cli_args:json(p.cli_args || []) })) if (f.elements.namedItem(k)) f.elements.namedItem(k).value = v;
        f.dataset.dirty = 'true'; return;
      }
      b.disabled = true;
      if (action === 'refresh') { await refresh(); render(); }
      else if (action === 'detail') { const data = await api(path), panel = b.closest('article').querySelector('[data-detail]'); panel.hidden = !panel.hidden; panel.innerHTML = `<h4>任务结果</h4>${pre(data.task)}<h4>检查点历史</h4>${pre(data.envelopes)}`; }
      else if (action === 'export') showExport((await api(path + '/export')).bundle);
      else if (action === 'copy') { await navigator.clipboard.writeText(json(bundle)); notice('完整任务包已复制'); }
      else if (action === 'download') {
        const url = URL.createObjectURL(new Blob([json(bundle)], {type:'application/json'})), a = document.createElement('a');
        a.href = url; a.download = `${String(bundle.envelope?.task_id || 'task').replace(/[^a-zA-Z0-9_-]/g,'_')}.nexus-task.json`; a.click(); setTimeout(() => URL.revokeObjectURL(url),1000);
      } else {
        await api(action === 'unregister' ? `/adapters/custom/${encodeURIComponent(id)}` : path + '/' + action, action === 'unregister' ? 'DELETE' : 'POST', action === 'checkpoint' ? {} : undefined);
        await refresh(); render(); notice(action === 'stop' ? '执行器已停止' : action === 'checkpoint' ? '检查点已保存' : '执行器已注销');
      }
    } catch (e) { notice(e.message,true); } finally { b.disabled = false; }
  }
  async function submit(event) {
    const f = event.target.closest('[data-form]'); if (!f) return;
    event.preventDefault();
    const b = f.querySelector('[type=submit]'); if (b.disabled) return;
    b.disabled = true;
    const values = new FormData(f), value = name => String(values.get(name) || '').trim(), checked = name => values.has(name);
    try {
      let data;
      if (f.dataset.form === 'start') data = await api('/tasks','POST',{executor_id:value('executor_id'),goal:value('goal'),workdir:value('workdir') || null,model:value('model'),allow_write:checked('allow_write')});
      else if (f.dataset.form === 'migrate') data = await api(`/tasks/${encodeURIComponent(f.dataset.id)}/migrate`,'POST',{target_executor:value('target_executor'),extra_instruction:value('extra_instruction'),restore_to_workdir:value('restore_to_workdir') || null,require_isolation:checked('require_isolation')});
      else if (f.dataset.form === 'import') data = await api('/envelopes/import','POST',{bundle:JSON.parse(value('bundle')),target_workdir:value('target_workdir'),restore_files:checked('restore_files'),allow_overwrite:checked('allow_overwrite')});
      else {
        const payload = Object.fromEntries(values); delete payload.file;
        payload.cli_args = JSON.parse(value('cli_args'));
        if (!Array.isArray(payload.cli_args) || payload.cli_args.some(v => typeof v !== 'string')) throw new Error('参数必须为 JSON 字符串数组');
        data = await api('/adapters/custom','POST',payload);
      }
      if (data.task) state.tab = 'tasks';
      await refresh(); render(); notice(data.task ? '任务状态已更新，可在任务卡片查看执行进度' : '自定义执行器已注册');
      if (data.task) locate(data.task.task_id);
    } catch (e) { notice(e.message,true); } finally { b.disabled = false; }
  }
  function pause() { visible = false; clearInterval(timer); }
  function resume() { visible = true; clearInterval(timer); timer = setInterval(() => { if (visible && !document.hidden) refresh(); },15000); refresh(); }
  function open(options = {}) {
    if (options.tab && tabs[options.tab]) { state.tab = options.tab; if (root) render(); }
    if (root?.isConnected) { if (!window.StudioHost?.resume?.('migration-hub')) { root.hidden = false; resume(); } return; }
    styles(); returnFocus = document.activeElement;
    const embedded = window.StudioHost?.canEmbed?.();
    root = document.createElement(embedded ? 'section' : 'dialog'); root.id = 'migration-hub'; root.className = 'mh'; root.setAttribute('aria-label','跨 CLI 执行与迁移');
    root.addEventListener('click',click); root.addEventListener('submit',submit);
    root.addEventListener('input',e => { const f = e.target.closest('form'); if (f) f.dataset.dirty = 'true'; });
    root.addEventListener('change',async e => {
      if (e.target.name !== 'file' || !e.target.files?.[0]) return;
      try { const text = await e.target.files[0].text(); JSON.parse(text); const f = e.target.closest('form'); f.elements.namedItem('bundle').value = text; f.dataset.dirty = 'true'; } catch (err) { notice(`无法读取任务包：${err.message}`,true); }
    });
    root.addEventListener('keydown',e => {
      if (!e.target.matches('[role=tab]')) return;
      const keys = Object.keys(tabs), idx = keys.indexOf(state.tab);
      const next = e.key === 'ArrowRight' ? keys[(idx+1)%keys.length] : e.key === 'ArrowLeft' ? keys[(idx+keys.length-1)%keys.length] : e.key === 'Home' ? keys[0] : e.key === 'End' ? keys[keys.length-1] : null;
      if (next) { e.preventDefault(); state.tab = next; render(); root.querySelector(`[data-tab="${next}"]`).focus(); }
    });
    root.addEventListener('cancel',e => { e.preventDefault(); close(); }); root.addEventListener('close',() => { if (root) close(); });
    render();
    if (embedded) window.StudioHost.mount(root,{id:'migration-hub',title:'跨 CLI 执行与迁移',onClose:close,onSuspend:pause,onResume:resume});
    else { document.body.appendChild(root); root.showModal(); }
    resume();
  }
  function close() {
    pause(); revision++; bundle = null;
    const previous = root; root = null;
    if (previous?.dataset.studioEmbedded === 'true') window.StudioHost?.unmount?.(previous);
    else { previous?.close?.(); previous?.remove(); returnFocus?.focus?.(); }
  }
  function getState() { return JSON.parse(json({ ...state, open:visible })); }
  window.MigrationHub = Object.freeze({ open, close, refresh, getState });
  function register() { window.RAShellRegistry?.registerStudio({id:'migration-hub',title:'跨 CLI 执行与迁移',popoverId:'migration-hub',popoverLabel:'跨 CLI 任务迁移与执行适配器',popoverGroup:'agents',order:25,open}); }
  register();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',register,{once:true});
})();
