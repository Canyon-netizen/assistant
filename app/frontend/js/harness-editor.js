/* Unified Harness：状态预览、隔离发布与一次性权限审批。 */
(() => {
  'use strict';
  const BASE = '/api/unified-harness';
  const FALLBACK_NAV = ['act-home', 'act-discovery', 'act-papers', 'act-chat', 'act-projects', 'nav-studio-gpu', 'nav-studio-control', 'btn-monitor-side', 'act-skills'];
  const FALLBACK_TOOLS = ['btn-attach', 'btn-mention', 'btn-mode-designer', 'btn-multi-option', 'web-search-toggle', 'ccf-only-toggle', 'btn-ultra'];
  const getNavIds = () => (typeof window.RAModuleCatalog?.getNavIds === 'function' ? window.RAModuleCatalog.getNavIds() : FALLBACK_NAV);
  const getToolIds = () => (typeof window.RAModuleCatalog?.getToolbarIds === 'function' ? window.RAModuleCatalog.getToolbarIds() : FALLBACK_TOOLS);
  const TYPES = ['idea_blueprints', 'domain_redlines', 'benchmark_matrix', 'checklist_board', 'quick_launch_dock', 'workflow_stage_bar', 'prompt_shortcuts', 'cli_task_board', 'asset_quick_dock', 'custom_markdown'];
  const clone = v => JSON.parse(JSON.stringify(v));
  const el = id => document.getElementById(id);
  const state = {active: null, workspace: null, execution: null, meta: {}, live: false, preview: false, busy: false, tab: 'workspace'};
  let studio, dock, snapshot, loading, registered = false, widgetEpoch = 0, poll;
  const originals = new Map();
  const vars = ['--cursor-sidebar-width', '--font-scale', '--accent', '--accent-ink'];
  const attrs = ['data-uh-density', 'data-uh-radius', 'data-uh-overview', 'data-uh-font-scaled'];
  function showDialog(dlg) {
    if (typeof dlg?.showModal === 'function') dlg.showModal();
    else dlg?.setAttribute('open', '');
  }
  function closeDialog(dlg) {
    if (typeof dlg?.close === 'function' && dlg.open) dlg.close();
    else dlg?.removeAttribute('open');
  }
  function node(tag, text, parent, cls) {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    parent?.appendChild(n);
    return n;
  }
  function report(message) {
    for (const n of document.querySelectorAll('.uh-status')) n.textContent = message;
  }
  function button(parent, label, action) {
    const b = node('button', label, parent); b.type = 'button';
    b.addEventListener('click', async () => {
      b.disabled = true;
      try { await action(); } catch (e) { report(e.message); }
      finally { b.disabled = false; }
    });
    return b;
  }
  async function request(path, body, raw = false) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const r = await fetch(raw ? path : BASE + path, {method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', signal: controller.signal,
        headers: body === undefined ? {} : {'Content-Type': 'application/json'}, ...(body === undefined ? {} : {body: JSON.stringify(body)})});
      const data = await r.json();
      if (!r.ok) { const e = new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data)); e.status = r.status; e.data = data; throw e; }
      return data;
    } finally { clearTimeout(timer); }
  }
  function styles() {
    if (el('ra-harness-editor-styles')) return;
    const s = node('style', null, document.head); s.id = 'ra-harness-editor-styles';
    s.textContent = `@layer components {
      .uh-panel {color:var(--fg);background:var(--bg-elevated);border:1px solid var(--border-strong);border-radius:12px;padding:18px;font:inherit;}
      dialog.uh-panel {width:min(980px,94vw);max-height:90vh;overflow:auto;box-shadow:0 18px 48px rgba(0,0,0,0.28);}
      .uh-dock {position:fixed;right:18px;bottom:18px;width:min(390px,90vw);max-height:78vh;overflow:auto;z-index:1200;box-shadow:0 12px 36px rgba(0,0,0,0.24);}
      .uh-panel button,.uh-panel input,.uh-panel select,.uh-panel textarea {font:inherit;color:var(--fg);background:var(--bg-input);border:1px solid var(--border-strong);border-radius:6px;padding:7px;}
      .uh-panel button {cursor:pointer;} .uh-panel button:disabled {opacity:.5;cursor:wait;}
      .uh-panel :focus-visible,#uh-live-entry:focus-visible,#uh-studio-entry:focus-visible {outline:2px solid var(--accent);outline-offset:3px;}
      .uh-panel [hidden],#uh-custom-widgets-mount [hidden] {display:none!important;}
      .uh-row {display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-block:8px;}
      .uh-field {display:flex;flex-direction:column;gap:5px;margin-block:10px;min-width:0;}
      .uh-field textarea {min-height:90px;resize:vertical;} .uh-card {border:1px solid var(--border);border-radius:8px;padding:12px;margin-block:10px;min-width:0;}
      .uh-panel pre {white-space:pre-wrap;overflow-wrap:anywhere;} .uh-status {color:var(--fg-dim);white-space:pre-wrap;}
      .uh-tabs [aria-selected=true] {border-color:var(--accent);background:var(--accent-soft);color:var(--accent-ink);}
      #uh-custom-widgets-mount {display:grid;grid-template-columns:repeat(var(--uh-columns,2),minmax(0,1fr));gap:12px;margin-bottom:14px;}
      #uh-custom-widgets-mount .uh-card {background:var(--bg-elevated);color:var(--fg);white-space:pre-wrap;overflow-wrap:anywhere;}
      :root[data-uh-density=compact] #activity button {padding-block:4px;}
      :root[data-uh-density=spacious] #activity button {padding-block:11px;}
      :root[data-uh-density] #activity button[hidden],:root[data-uh-density] #composer [hidden] {display:none!important;}
      :root[data-uh-font-scaled="1"] :is(#messages,#research-home,#composer) {font-size:calc(1rem * var(--font-scale,1));}
      @media(max-width:650px) {#uh-custom-widgets-mount {grid-template-columns:1fr;} #uh-custom-widgets-mount .uh-card {grid-column:1!important;}}
      @media(forced-colors:active) {.uh-panel,.uh-card {border:1px solid CanvasText;}}
    }`;
  }
  function remember(n, nav) {
    if (originals.has(n)) return;
    const span = nav ? n.querySelector('span') : null;
    originals.set(n, {hidden:n.hidden, order:n.style.getPropertyValue('order'), priority:n.style.getPropertyPriority('order'), span, text:span?.textContent});
  }
  function restoreOverrides() {
    for (const [n, o] of originals) {
      n.hidden = o.hidden;
      if (o.order) n.style.setProperty('order', o.order, o.priority); else n.style.removeProperty('order');
      if (o.span) o.span.textContent = o.text;
    }
  }
  function capture() {
    const root = document.documentElement;
    return {workspace:clone(state.active?.workspace || {}), attrs:attrs.map(k => [k, root.getAttribute(k)]), vars:vars.map(k => [k, root.style.getPropertyValue(k), root.style.getPropertyPriority(k)])};
  }
  function applyWorkspaceToDOM(workspace, {isPreview = false} = {}) {
    const w = workspace || {}, v = w.visual || {}, root = document.documentElement;
    root.dataset.uhDensity = ['compact','comfortable','spacious'].includes(v.density) ? v.density : 'comfortable';
    root.dataset.uhRadius = ['sharp','default','rounded'].includes(w.radius_scale) ? w.radius_scale : 'default';
    root.dataset.uhOverview = ['right','left','hidden'].includes(w.overview_position) ? w.overview_position : 'right';
    const sbWidth = Number(v.sidebar_width_px);
    if (Number.isFinite(sbWidth) && sbWidth >= 180 && sbWidth <= 320) {
      root.style.setProperty('--cursor-sidebar-width', `${sbWidth}px`);
    } else {
      root.style.removeProperty('--cursor-sidebar-width');
    }
    const fontScale = Math.max(.85, Math.min(1.3, Number(w.font_scale) || 1));
    root.style.setProperty('--font-scale', String(fontScale));
    if (Math.abs(fontScale - 1) > 0.005) root.dataset.uhFontScaled = '1';
    else root.removeAttribute('data-uh-font-scaled');
    if (/^#[0-9a-f]{6}$/i.test(v.accent_color || '')) {
      root.style.setProperty('--accent', v.accent_color);
      root.style.setProperty('--accent-ink', v.accent_color);
    } else { root.style.removeProperty('--accent'); root.style.removeProperty('--accent-ink'); }
    restoreOverrides();
    for (const [items, ids, nav] of [[w.nav_overrides,getNavIds(),true],[w.toolbar_items,getToolIds(),false]]) {
      for (const item of items || []) {
        if (!ids.includes(item.id)) continue;
        const n = el(item.id); if (!n) continue;
        remember(n, nav);
        if (typeof item.hidden === 'boolean') n.hidden = item.hidden;
        if (Number.isFinite(item.order)) n.style.order = String(item.order);
        if (nav && item.label) { const span = n.querySelector('span'); if (span) span.textContent = item.label; }
      }
    }
    renderWidgets(w);
    if (isPreview) state.preview = true;
  }
  function previewWorkspace(workspace = state.workspace) {
    if (!workspace) return;
    if (!snapshot) snapshot = capture();
    state.workspace = clone(workspace);
    applyWorkspaceToDOM(state.workspace, {isPreview:true});
  }
  function cancelPreview() {
    if (!snapshot) return;
    const saved = snapshot; snapshot = null;
    applyWorkspaceToDOM(saved.workspace);
    const root = document.documentElement;
    for (const [k,v] of saved.attrs) { if (v === null) root.removeAttribute(k); else root.setAttribute(k,v); }
    for (const [k,v,p] of saved.vars) { if (v) root.style.setProperty(k,v,p); else root.style.removeProperty(k); }
    state.preview = false; state.workspace = clone(saved.workspace);
  }
  function renderWidgets(w) {
    clearTimeout(poll); const epoch = ++widgetEpoch;
    let mount = el('uh-custom-widgets-mount');
    const widgets = w.widgets || [];
    if (!widgets.length) { mount?.remove(); return; }
    const home = el('research-home'); if (!home) return;
    if (!mount) { mount = node('section'); mount.id = 'uh-custom-widgets-mount'; home.prepend(mount); }
    mount.replaceChildren(); mount.style.setProperty('--uh-columns', String(w.visual?.grid_columns || 2));
    const updates = [];
    for (const widget of widgets) {
      const card = node('article', null, mount, 'uh-card'); card.style.gridColumn = `span ${Math.max(1, Math.min(w.visual?.grid_columns || 2, widget.span || 1))}`;
      node('h3', widget.title || widget.type, card);
      if (state.live) button(card, '编辑此卡片', () => { [...(dock?.querySelectorAll('[data-widget-id]') || [])].find(n => n.dataset.widgetId === widget.id)?.scrollIntoView({block:'center'}); });
      const content = node('div', null, card);
      if (widget.type === 'custom_markdown') content.textContent = widget.config?.markdown || widget.config?.text || '';
      else if (['cli_task_board','asset_quick_dock'].includes(widget.type)) {
        const tasks = widget.type === 'cli_task_board';
        const update = async () => {
          try {
            const data = await request(tasks ? '/api/execution/tasks' : '/api/assets/list', undefined, true);
            if (epoch !== widgetEpoch || !content.isConnected) return;
            content.replaceChildren();
            const rows = Array.isArray(data) ? data : (data.tasks || data.assets || data.items || []);
            if (!Array.isArray(rows)) throw new Error('无法识别返回列表');
            if (!rows.length) node('p', tasks ? '暂无执行任务' : '暂无资产', content);
            for (const row of rows.slice(0,50)) {
              const line = node('div', `${row.title || row.name || row.task_id || row.id || '条目'}${tasks ? ' · ' + (row.status || '未知状态') : ''}`, content);
              if (tasks) button(line, '打开迁移中心', () => window.MigrationHub?.open?.({tab: 'tasks'}));
              else button(line, '打开资产库', () => window.AssetStudio?.open?.({tab: 'catalog'}));
            }
          } catch (e) { if (epoch === widgetEpoch) content.textContent = '暂不可用：' + e.message; }
        }; updates.push(update); void update();
      } else {
        // 学科卡片只在独立托管层展示配置，既有 wh-cockpit 保持原位。
        const cfg = widget.config || {};
        for (const [key,value] of Object.entries(cfg)) node('p', `${key}: ${typeof value === 'string' ? value : JSON.stringify(value)}`, content);
        button(content, '打开学科工作台', () => window.WorkspaceHarness?.openStudio?.());
      }
    }
    if (updates.length) {
      const refresh = async () => { if (epoch !== widgetEpoch) return; await Promise.allSettled(updates.map(f => f())); if (epoch === widgetEpoch) poll = setTimeout(refresh,10000); };
      poll = setTimeout(refresh,10000);
    }
  }
  async function loadActive() {
    const data = await request('/active');
    if (!data.active?.workspace || !data.active?.execution) throw new Error('Harness 配置格式无效');
    state.active = data.active; state.meta = data.schema_meta || {};
    state.workspace = clone(data.active.workspace); state.execution = clone(data.active.execution);
    snapshot = null; state.preview = false; applyWorkspaceToDOM(state.workspace);
  }
  function approval(challenge) {
    return new Promise(resolve => {
      const dialog = node('dialog', null, document.body, 'uh-panel');
      node('h2','权限扩大审批确认',dialog);
      node('p','请逐条审阅以下权限变化；批准仅适用于这一次提交。',dialog);
      for (const item of challenge.escalations || []) {
        const card = node('article',null,dialog,'uh-card');
        node('strong', `${item.field} · ${item.severity}`,card);
        node('pre', `${JSON.stringify(item.before,null,2)} → ${JSON.stringify(item.after,null,2)}`,card);
      }
      node('p', '令牌过期时间：' + challenge.expires_at, dialog);
      const finish = value => { closeDialog(dialog); dialog.remove(); resolve(value); };
      button(dialog,'取消',() => finish(false));
      button(dialog,'确认批准权限扩大',() => finish(true));
      dialog.addEventListener('cancel',e => { e.preventDefault(); finish(false); });
      showDialog(dialog);
    });
  }
  async function mutate(path, body) {
    if (state.busy) throw new Error('正在提交，请稍候');
    state.busy = true;
    const payload = clone(body);
    try {
      let result;
      try { result = await request(path,payload); }
      catch (e) {
        if (e.status !== 409 || e.data?.status !== 'approval_required' || !e.data.challenge?.approval_token) throw e;
        const c = e.data.challenge;
        if (!await approval(c)) { report('已取消提交'); return; }
        result = await request(path,{...payload,approval_token:c.approval_token});
      }
      if (result.version) {
        state.active = result.version; state.workspace = clone(result.version.workspace); state.execution = clone(result.version.execution);
        snapshot = null; state.preview = false; applyWorkspaceToDOM(state.workspace);
        if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
          window.dispatchEvent(new CustomEvent('ra:harness-updated', {
            detail: {source: 'harness_editor', versionId: result.version.version_id || ''},
          }));
        }
      }
      report('已保存发布');
    } finally { state.busy = false; }
  }
  async function applyWorkspaceDraft(workspace = state.workspace) {
    await mutate('/workspace/patch',{workspace_patch:workspace});
  }
  function field(parent,label,value,onChange,opts = {}) {
    const wrap = node('label',null,parent,'uh-field'); node('span',label,wrap);
    let input;
    if (opts.choices) {
      input = node('select',null,wrap);
      for (const choice of opts.choices) { const [v,t] = Array.isArray(choice) ? choice : [choice,choice]; const o = node('option',t,input); o.value = v; }
    } else input = node(opts.multiline ? 'textarea' : 'input',null,wrap);
    if (!opts.choices && !opts.multiline) input.type = typeof value === 'boolean' ? 'checkbox' : (opts.type || (typeof value === 'number' ? 'number' : 'text'));
    if (input.type === 'checkbox') input.checked = value; else input.value = value ?? '';
    for (const key of ['min','max','step','placeholder']) if (opts[key] !== undefined) input.setAttribute(key,opts[key]);
    input.addEventListener(opts.type === 'range' ? 'input' : 'change', () => {
      try {
        const v = input.type === 'checkbox' ? input.checked : typeof value === 'number' ? Number(input.value) : input.value;
        if (typeof v === 'number' && (!Number.isFinite(v) || (opts.min != null && v < opts.min) || (opts.max != null && v > opts.max))) throw new Error(label + '超出范围');
        onChange(v); input.setCustomValidity('');
      } catch(e) { input.setCustomValidity(e.message); input.reportValidity(); report(e.message); }
    });
    return input;
  }
  function jsonField(parent,label,value,change) {
    return field(parent,label,JSON.stringify(value,null,2),s => { const v = JSON.parse(s); if (!v || typeof v !== 'object' || Array.isArray(v)) throw new Error('配置必须是 JSON 对象'); change(v); },{multiline:true});
  }
  function reorder(parent, list, index, redraw) {
    const move = delta => { const next = index + delta; if (next < 0 || next >= list.length) return; [list[index],list[next]] = [list[next],list[index]]; list.forEach((v,i) => { if ('order' in v) v.order = i; }); redraw(next); };
    button(parent,'上移',() => move(-1)); button(parent,'下移',() => move(1));
    parent.addEventListener('keydown',e => { if (e.altKey && ['ArrowUp','ArrowDown'].includes(e.key)) { e.preventDefault(); move(e.key === 'ArrowUp' ? -1 : 1); } });
  }
  function workspaceForm(parent) {
    const w = state.workspace; w.visual ||= {};
    const change = () => previewWorkspace(w);
    field(parent,'侧栏宽度',w.visual.sidebar_width_px || 224,v => { w.visual.sidebar_width_px = v; change(); },{type:'range',min:180,max:320,step:1});
    for (const [label,obj,key,choices] of [
      ['概览栏停靠',w,'overview_position',[['right','右侧'],['left','左侧'],['hidden','隐藏']]],
      ['界面密度',w.visual,'density',[['compact','紧凑'],['comfortable','舒适'],['spacious','宽松']]],
      ['圆角风格',w,'radius_scale',[['sharp','利落'],['default','标准'],['rounded','圆润']]]]) field(parent,label,obj[key],v => {obj[key]=v;change();},{choices});
    field(parent,'字号缩放',w.font_scale || 1,v => {w.font_scale=v;change();},{type:'range',min:.85,max:1.3,step:.01});
    const accentInput = field(parent,'强调色（留空跟随主题）',w.visual.accent_color || '',v => { if (v && !/^#[0-9a-f]{6}$/i.test(v)) throw new Error('请输入六位十六进制色'); w.visual.accent_color=v;change(); });
    const palette = node('div',null,parent,'uh-row');
    for (const color of ['#5264d9','#087d86','#16765a','#9a522c','#6d48a0']) button(palette,color,() => {w.visual.accent_color=color;accentInput.value=color;accentInput.setCustomValidity('');change();});
    field(parent,'组件列数',w.visual.grid_columns || 2,v => {w.visual.grid_columns=v;change();},{min:1,max:3,step:1});
    node('h3','导航与工具（Alt + 方向键重排）',parent);
    w.nav_overrides ||= [];
    for (const id of getNavIds()) if (!w.nav_overrides.some(x => x.id === id)) w.nav_overrides.push({id,label:el(id)?.querySelector('span')?.textContent || '',hidden:el(id)?.hidden || false,order:w.nav_overrides.length});
    w.nav_overrides.sort((a,b) => (a.order || 0)-(b.order || 0));
    const nav = node('div',null,parent);
    function drawNav(focus) {
      nav.replaceChildren();
      w.nav_overrides.forEach((item,i) => {
        const row = node('div',null,nav,'uh-card');
        field(row,item.id,item.label,v => {item.label=v;change();});
        field(row,'隐藏',!!item.hidden,v => {item.hidden=v;change();});
        reorder(row,w.nav_overrides,i,n => {change();drawNav(n);});
      });
      if (focus != null) nav.children[focus]?.querySelector('input')?.focus();
    } drawNav();
    node('h3','Composer 工具栏',parent); w.toolbar_items ||= [];
    getToolIds().forEach(id => {
      let item = w.toolbar_items.find(x => x.id === id);
      if (!item) { item={id,hidden:el(id)?.hidden || false,order:w.toolbar_items.length}; w.toolbar_items.push(item); }
      field(parent,id + ' 显示',!item.hidden,v => {item.hidden=!v;change();});
    });
    node('h3','Widget 卡片',parent); w.widgets ||= [];
    const widgets = node('div',null,parent);
    function drawWidgets(focus) {
      widgets.replaceChildren();
      w.widgets.forEach((item,i) => {
        const card = node('div',null,widgets,'uh-card'); card.dataset.widgetId=item.id;
        field(card,'类型',item.type,v => {item.type=v;change();},{choices:state.meta.widget_types || TYPES});
        field(card,'标题',item.title || '',v => {item.title=v;change();});
        field(card,'列宽',item.span || 1,v => {item.span=v;change();},{min:1,max:3,step:1});
        jsonField(card,'组件配置 JSON',item.config || {},v => {item.config=v;change();});
        reorder(card,w.widgets,i,n => {change();drawWidgets(n);});
        button(card,'删除卡片',() => {w.widgets.splice(i,1);change();drawWidgets();});
      });
      if (focus != null) widgets.children[focus]?.querySelector('select')?.focus();
    } drawWidgets();
    button(parent,'新增卡片',() => {w.widgets.push({id:'uh-'+Date.now()+'-'+Math.random().toString(36).slice(2,8),type:'custom_markdown',title:'自定义笔记',span:1,config:{text:''}});change();drawWidgets();});
    const actions = node('div',null,parent,'uh-row');
    button(actions,'实时试穿预览',change);
    button(actions,'取消预览',() => {cancelPreview(); refreshWorkspaceForms();});
    button(actions,'保存发布',() => applyWorkspaceDraft(w));
  }
  function refreshWorkspaceForms() {
    if (dock) { dock.querySelector('.uh-form')?.remove(); workspaceForm(node('div',null,dock,'uh-form')); }
    if (studio && state.tab === 'workspace') renderTab();
  }
  function executionForm(parent) {
    const e = state.execution;
    for (const [key,value] of Object.entries(e)) {
      if (['tool_policies','hooks'].includes(key)) continue;
      if (Array.isArray(value)) field(parent,key+'（每行一项，按顺序）',value.join('\n'),v => { e[key]=v.split('\n').map(x => x.trim()).filter(Boolean); },{multiline:true});
      else field(parent,key,value,v => {e[key]=v;}, key === 'require_isolation_level' ? {choices:state.meta.isolation_levels || ['none','cli_flags','in_process_tools','os_sandbox']} : typeof value === 'string' && key !== 'preferred_executor' ? {multiline:true} : {});
    }
    node('h3','逐工具策略矩阵',parent);
    const matrix = node('div',null,parent);
    function policies() {
      matrix.replaceChildren();
      for (const [name,policy] of Object.entries(e.tool_policies)) {
        const card=node('div',null,matrix,'uh-card'); node('h4',name,card);
        for (const [k,v] of Object.entries(policy)) field(card,k,v,x => {policy[k]=x;});
        button(card,'删除工具',() => {delete e.tool_policies[name];policies();});
      }
    } policies();
    const name=field(parent,'新增工具名称（如 web_search / python_sandbox / read_file）','',() => {});
    button(parent,'添加工具',() => {const key=name.value.trim();if (!key || ['__proto__','constructor','prototype'].includes(key)) throw new Error('工具名无效');if (!Object.hasOwn(e.tool_policies,key)) e.tool_policies[key]={enabled:false,allow_write:false,require_approval:true,max_output_chars:4000,timeout_s:60};policies();});
    node('h3','隔离 Hooks 编排',parent);
    const hooks=node('div',null,parent);
    function drawHooks() {
      hooks.replaceChildren();
      e.hooks.forEach((h,i) => {
        const card=node('div',null,hooks,'uh-card');
        field(card,'id',h.id,v => {h.id=v;});
        field(card,'阶段',h.stage,v => {h.stage=v;},{choices:['pre_prompt','post_tool','pre_migration']});
        field(card,'白名单动作',h.action,v => {h.action=v;},{choices:state.meta.allowed_hook_actions || ['append_reminder','redact_patterns','tag_metadata','checkpoint_reminder']});
        field(card,'启用',h.enabled,v => {h.enabled=v;});
        field(card,'超时 ms',h.timeout_ms,v => {h.timeout_ms=v;},{min:50,max:5000,step:1});
        jsonField(card,'配置 JSON',h.config,v => {h.config=v;});
        button(card,'删除 Hook',() => {e.hooks.splice(i,1);drawHooks();});
      });
    } drawHooks();
    button(parent,'新增 Hook',() => {e.hooks.push({id:'hook-'+Date.now(),stage:'pre_prompt',action:'append_reminder',enabled:false,timeout_ms:1000,config:{text:''}});drawHooks();});
    const output=node('pre',null,parent);
    button(parent,'差异预览',async () => {output.textContent=JSON.stringify((await request('/preview',{execution:e})).preview,null,2);});
    button(parent,'发布执行规则',() => mutate('/publish',{execution:e}));
  }
  async function versions(parent) {
    const list=node('div','正在加载版本…',parent);
    button(parent,'导出 JSON Bundle',async () => {
      const data=await request('/export'); const blob=new Blob([JSON.stringify(data.bundle,null,2)],{type:'application/json'});
      const url=URL.createObjectURL(blob); const a=node('a',null,parent); a.href=url;a.download='unified-harness.json';a.click();a.remove();setTimeout(() => URL.revokeObjectURL(url),1000);
    });
    const input=field(parent,'粘贴 JSON Bundle','',() => {},{multiline:true});
    button(parent,'导入 Bundle',() => mutate('/import',{bundle:JSON.parse(input.value)}));
    button(parent,'安全恢复出厂默认',() => mutate('/reset',{}));
    try {
      const data=await request('/versions'); if (!list.isConnected) return;list.replaceChildren();
      for (const v of data.versions || []) {
        const card=node('article',null,list,'uh-card');node('h3',`v${v.version_num} · ${v.title || ''}`,card);
        node('p',`${v.version_hash} · ${v.source}`,card);
        const details=node('details',null,card);node('summary','差异明细',details);node('pre',JSON.stringify(v.diff_summary,null,2),details);
        button(card,'原子回滚',() => mutate('/rollback',{version_id:v.version_id}));
      }
    } catch(e) {list.textContent=e.message;button(list,'重试',() => {parent.replaceChildren();return versions(parent);});}
  }
  function renderTab() {
    if (!studio) return;
    const content=studio.querySelector('.uh-content');content.replaceChildren();
    for (const b of studio.querySelectorAll('[role=tab]')) {const selected=b.dataset.tab === state.tab;b.setAttribute('aria-selected',String(selected));b.tabIndex=selected ? 0 : -1;}
    if (state.tab === 'workspace') {button(content,'进入页面所见即所得编辑',() => {closeStudio();return enterLiveEdit();});workspaceForm(content);}
    if (state.tab === 'execution') executionForm(content);
    if (state.tab === 'evolve') {
      node('h3', 'DSH 一键布局预设（实时试穿预览）', content);
      const presets = node('div', null, content, 'uh-row');
      const applyPreset = patch => {
        const next = clone(state.workspace || {});
        next.visual = {...(next.visual || {}), ...(patch.visual || {})};
        Object.assign(next, patch.root || {});
        if (patch.widgets) next.widgets = clone(patch.widgets);
        previewWorkspace(next);
        report('已套用预设实时预览；可切换到「界面与布局」保存发布或取消预览');
      };
      button(presets, '极简专注（隐藏右栏 + 紧凑）', () => applyPreset({root:{overview_position:'hidden',radius_scale:'sharp'}, visual:{density:'compact',sidebar_width_px:208}}));
      button(presets, '左置概览（双侧导航）', () => applyPreset({root:{overview_position:'left',radius_scale:'default'}, visual:{density:'comfortable',sidebar_width_px:228}}));
      button(presets, '科研驾驶舱（任务 + 资产看板）', () => applyPreset({
        root:{overview_position:'right',radius_scale:'rounded'},
        visual:{density:'comfortable',grid_columns:2,sidebar_width_px:244},
        widgets:[
          {id:'uh-preset-tasks',type:'cli_task_board',title:'跨 CLI 任务看板',span:1,config:{}},
          {id:'uh-preset-assets',type:'asset_quick_dock',title:'技能与工作流速览',span:1,config:{}},
        ],
      }));
      button(presets, '取消试穿预览', () => { cancelPreview(); report('已取消试穿预览'); });
      button(presets, '保存当前布局', () => applyWorkspaceDraft(state.workspace));
      node('h3', '学科模板与自然语言自进化', content);
      node('p','继续使用原有学科模板、自然语言界面生成与论文库自进化。',content);
      button(content,'打开领域自进化工作台',() => {closeStudio();window.WorkspaceHarness?.openStudio?.();});
    }
    if (state.tab === 'versions') void versions(content);
  }
  async function ensure() { if (!state.active) { if (!loading) loading=loadActive().finally(() => {loading=null;});await loading; } }
  async function openStudio(initialTab = 'workspace') {
    styles();
    try {await ensure();} catch(e) { report(e.message); throw e; }
    state.tab=['workspace','execution','evolve','versions'].includes(initialTab) ? initialTab : 'workspace';
    if (studio) {renderTab();studio.focus();return;}
    studio=node('dialog',null,document.body,'uh-panel');studio.id='harness-editor';studio.setAttribute('aria-label','Unified Harness');
    node('h2','Unified Harness',studio);button(studio,'关闭',closeStudio);
    const tabs=node('div',null,studio,'uh-row uh-tabs');tabs.setAttribute('role','tablist');
    const entries=[['workspace','界面与布局'],['execution','执行策略'],['evolve','学科自进化'],['versions','版本与导入导出']];
    entries.forEach(([id,label]) => {const b=button(tabs,label,() => {state.tab=id;renderTab();});b.dataset.tab=id;b.setAttribute('role','tab');b.addEventListener('keydown',e => {if (!['ArrowLeft','ArrowRight','Home','End'].includes(e.key)) return;e.preventDefault();const i=entries.findIndex(x => x[0]===state.tab);const j=e.key==='Home'?0:e.key==='End'?3:(i+(e.key==='ArrowRight'?1:3))%4;state.tab=entries[j][0];renderTab();tabs.children[j].focus();});});
    node('div',null,studio,'uh-content');const status=node('p',null,studio,'uh-status');status.setAttribute('role','status');
    studio.addEventListener('cancel',e => {e.preventDefault();closeStudio();});renderTab();showDialog(studio);
  }
  function closeStudio() {
    if (studio) { closeDialog(studio); studio.remove(); studio=null; }
    const trigger=el('workspace-harness-btn') || el('uh-studio-entry');
    (trigger?.closest?.('#workspace-more:not([open])') ? el('workspace-more-toggle') : trigger)?.focus();
  }
  function syncLiveButton() {
    document.body?.classList?.toggle('uh-live-edit-active', state.live);
    const btn = el('workspace-live-edit-btn') || el('uh-live-entry');
    if (btn) { btn.setAttribute('aria-pressed', String(state.live)); btn.classList.toggle('is-active', state.live); }
  }
  async function enterLiveEdit() {
    await ensure();if (state.live) return;closeStudio();state.live=true;syncLiveButton();
    previewWorkspace(state.workspace);
    dock=node('aside',null,document.body,'uh-panel uh-dock');dock.id='uh-dock-inspector';dock.setAttribute('aria-label','实时界面编辑 Dock Inspector');
    node('h2','Dock Inspector · 实时定制',dock);
    const bar = node('div', null, dock, 'uh-row');
    button(bar,'退出并取消预览',() => exitLiveEdit());
    button(bar,'保存发布并退出',async () => {await applyWorkspaceDraft();exitLiveEdit({cancel:false});});
    const status=node('p',null,dock,'uh-status');status.setAttribute('role','status');workspaceForm(node('div',null,dock,'uh-form'));
    document.addEventListener('dblclick',inlineRename,true);document.addEventListener('keydown',inlineMove,true);
    dock.querySelector('button')?.focus();
  }
  function inlineRename(event) {
    const target=event.target.closest('button');if (!target || !getNavIds().includes(target.id)) return;
    const span=target.querySelector('span');if (!span) return;event.preventDefault();event.stopPropagation();
    const item=state.workspace.nav_overrides.find(x => x.id===target.id);if (!item) return;
    const input=node('input');input.value=span.textContent;input.setAttribute('aria-label','重命名 '+target.id);
    const box=target.getBoundingClientRect();input.style.cssText=`position:fixed;z-index:1300;left:${box.left}px;top:${box.top}px;width:${box.width}px`;
    document.body.appendChild(input);input.focus();input.select();
    let done=false;const finish=save => {if(done)return;done=true;if(save){item.label=input.value;previewWorkspace(state.workspace);}input.remove();refreshWorkspaceForms();};
    input.addEventListener('blur',() => finish(true));input.addEventListener('keydown',e => {if(e.key==='Enter')finish(true);if(e.key==='Escape')finish(false);});
  }
  function inlineMove(event) {
    if (!event.altKey || !['ArrowUp','ArrowDown'].includes(event.key)) return;
    const target=event.target.closest('button');if (!target || !getNavIds().includes(target.id)) return;
    const list=state.workspace.nav_overrides;const i=list.findIndex(x => x.id===target.id),j=i+(event.key==='ArrowUp'?-1:1);
    if(i<0 || j<0 || j>=list.length)return;event.preventDefault();[list[i],list[j]]=[list[j],list[i]];list.forEach((x,k) => {x.order=k;});previewWorkspace(state.workspace);refreshWorkspaceForms();
  }
  function exitLiveEdit({cancel = true} = {}) {
    if (cancel) cancelPreview();state.live=false;syncLiveButton();dock?.remove();dock=null;
    document.removeEventListener('dblclick',inlineRename,true);document.removeEventListener('keydown',inlineMove,true);
    if(state.workspace)renderWidgets(state.workspace);
  }
  function toggleLiveEdit() {return state.live ? exitLiveEdit() : enterLiveEdit();}
  async function boot() {
    styles();
    if (!registered && window.RAShellRegistry?.registerStudio) {
      window.RAShellRegistry.registerStudio({id:'harness-editor',title:'Unified Harness',popoverId:'harness-editor',popoverLabel:'Harness 控制面与界面定制',popoverGroup:'core',order:20,open:openStudio});
      window.RAShellRegistry.registerCommand?.({id:'live-ui-edit',group:'actions',title:'进入 / 退出所见即所得界面定制 (DSH)',keywords:'dsh live edit ui layout customize harness 定制 界面 编辑 布局',run:toggleLiveEdit});
      registered=true;
    }
    const header=el('workspace-header');
    const actions=header?.querySelector('.workspace-header-actions') || header;
    if (actions && !el('workspace-live-edit-btn') && !el('uh-live-entry')) {
      const live=button(actions,'定制界面',toggleLiveEdit);live.id='uh-live-entry';live.className='shell-header-pill';
      const control=button(actions,'Harness',() => openStudio());control.id='uh-studio-entry';control.className='shell-header-pill';
    }
    syncLiveButton();
    if (typeof window.addEventListener === 'function' && !window.__raHarnessSyncBound) {
      window.__raHarnessSyncBound = true;
      window.addEventListener('ra:harness-updated', evt => {
        if (evt?.detail?.source === 'harness_editor') return;
        void loadActive().then(() => refreshWorkspaceForms()).catch(() => {});
      });
    }
    try {await ensure();} catch { /* 启动静默降级，入口可重试。 */ }
  }
  function getState() {return clone({...state,studioOpen:!!studio});}
  window.HarnessEditor=Object.freeze({boot,openStudio,closeStudio,toggleLiveEdit,enterLiveEdit,exitLiveEdit,previewWorkspace,cancelPreview,applyWorkspaceDraft,getState});
  if (document.readyState==='loading') document.addEventListener('DOMContentLoaded',() => void boot(),{once:true});else void boot();
})();
