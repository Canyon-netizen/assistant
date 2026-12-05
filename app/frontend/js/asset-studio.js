/* 技能与工作流资产工作室；所有后端文本均通过文本节点呈现。 */
(() => {
  'use strict';
  if (window.AssetStudio) return;
  const state = { tab: 'catalog', kind: 'auto', assets: [], skills: [], assetsError: '', skillsError: '', loading: false, preselectTaskId: '', preselectSessionId: '' };
  let root, panel, inline, registered = false, refreshSequence = 0;
  // 动态文本统一写入 textContent；输入框使用 value，图标仅来自可信提供器。
  function node(tag, text, attrs = {}) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) {
      el.textContent = String(text);
    }
    Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, String(value)));
    return el;
  }
  const append = (el, ...children) => { children.filter(Boolean).forEach(child => el.appendChild(child)); return el; };
  const box = (...children) => append(node('div', null, {class: 'as-box'}), ...children);
  const row = (...children) => append(node('div', null, {class: 'as-row'}), ...children);
  const dump = value => node('pre', typeof value === 'string' ? value : JSON.stringify(value, null, 2));
  function button(label, action, icon = '') {
    const el = node('button', null, {type: 'button', title: label, 'aria-label': label});
    if (icon && window.RAIcons?.svg) {
      const glyph = node('span', null, {'aria-hidden': 'true'});
      glyph.innerHTML = window.RAIcons.svg(icon, {size: 16});
      el.appendChild(glyph);
    }
    el.appendChild(node('span', label));
    let busy = false;
    el.addEventListener('click', async () => {
      if (el.disabled || busy) return;
      busy = true;
      el.setAttribute('aria-busy', 'true');
      try { await action(el); } catch (error) { notice(error.message, true); }
      finally { busy = false; el.removeAttribute('aria-busy'); }
    });
    return el;
  }
  function select(options, value) {
    const el = node('select');
    options.forEach(item => { const [id, label] = Array.isArray(item) ? item : [item, item]; el.appendChild(node('option', label, {value: id})); });
    el.value = value;
    return el;
  }
  function input(value = '', multi = false) {
    const el = node(multi ? 'textarea' : 'input');
    el.value = value;
    if (!multi) el.type = 'text';
    return el;
  }
  const field = (label, control) => append(node('label', label), control);
  const kinds = [['skill', 'Skill'], ['workflow', 'Workflow']];
  const policies = ['reject', 'rename', 'overwrite', 'skip'];
  function notice(message, error = false) {
    if (!root) return;
    const area = root.querySelector('.as-notice');
    area.textContent = String(message);
    area.classList.toggle('as-error', error);
  }
  async function api(path, method = 'GET', body) {
    const response = await fetch(path, {method, credentials: 'same-origin', headers: body === undefined ? {} : {'Content-Type': 'application/json'}, ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    let result;
    try { result = await response.json(); } catch (_) { throw new Error('服务返回非 JSON 响应（' + response.status + '）'); }
    if (!response.ok || result.status === 'error') throw new Error(typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail || result.error || '请求失败'));
    return result;
  }
  const assetPath = a => '/api/assets/' + encodeURIComponent(a.kind) + '/' + encodeURIComponent(a.asset_id);
  function styles() {
    if (document.getElementById('ra-asset-studio-styles')) return;
    const style = node('style', `@layer components {
      .ra-asset-studio { color:var(--fg); background:var(--bg); padding:16px; min-width:0; }
      .ra-asset-studio * { box-sizing:border-box; }
      .ra-asset-studio .as-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:8px 0; }
      .ra-asset-studio .as-box { padding:14px; border:1px solid var(--border); border-radius:10px; margin:12px 0; background:var(--bg-elevated); overflow-wrap:anywhere; }
      .ra-asset-studio button { display:inline-flex; align-items:center; gap:6px; padding:7px 11px; border:1px solid var(--border-strong); border-radius:6px; background:var(--bg-input); color:var(--fg); cursor:pointer; }
      .ra-asset-studio button:hover { background:var(--bg-hover); }
      .ra-asset-studio button:disabled { opacity:.5; cursor:default; }
      .ra-asset-studio button[aria-selected="true"] { background:var(--accent-soft); color:var(--accent-ink); border-color:var(--accent); }
      .ra-asset-studio :focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
      .ra-asset-studio input:not([type="checkbox"]), .ra-asset-studio textarea, .ra-asset-studio select { padding:8px; max-width:100%; background:var(--bg-input); color:var(--fg); border:1px solid var(--border); border-radius:5px; }
      .ra-asset-studio label { display:flex; flex-direction:column; gap:5px; margin:8px 0; }
      .ra-asset-studio textarea { width:100%; min-height:160px; }
      .ra-asset-studio pre { white-space:pre-wrap; overflow-wrap:anywhere; max-height:420px; overflow:auto; background:var(--bg-input); padding:12px; }
      .ra-asset-studio h2, .ra-asset-studio h3 { color:var(--fg-strong); }
      .ra-asset-studio .as-muted { color:var(--fg-dim); }
      .ra-asset-studio .as-error { color:var(--error); }
      .ra-asset-studio .as-badge { padding:3px 8px; border:1px solid var(--border); border-radius:12px; }
      .ra-asset-studio .as-success { color:var(--success); }
      .ra-asset-studio .as-warning { color:var(--warning); }
      .as-floating { position:fixed; inset:4vh 4vw; z-index:1000; overflow:auto; border:1px solid var(--border-strong); box-shadow:0 0 0 100vmax var(--bg); }
      @media (max-width:768px) { .ra-asset-studio {padding:8px;} .ra-asset-studio .as-row {align-items:stretch;} .ra-asset-studio .as-row > label {width:100%;} .as-floating {inset:0;} }
    }`, {id: 'ra-asset-studio-styles'});
    document.head.appendChild(style);
  }
  function previewView(preview) {
    const wrap = box(node('h3', '预览：' + (preview.detected_format || '未知格式')));
    wrap.appendChild(node('p', preview.can_commit === true ? '可提交' : '不可提交', {class: preview.can_commit === true ? 'as-success' : 'as-warning'}));
    ['secret_findings', 'unsupported_nodes', 'loss_disclosure', 'warnings'].forEach(key => {
      append(wrap, node('h4', ({secret_findings:'密钥扫描发现项', unsupported_nodes:'不支持节点', loss_disclosure:'转换损失披露', warnings:'提示'})[key]), dump(preview[key] || []));
    });
    append(wrap, node('h4', '资产摘要与可复用正文 / 步骤'), dump(preview.asset || {}));
    return wrap;
  }
  async function refresh() {
    const seq = ++refreshSequence;
    state.loading = true;
    const results = await Promise.allSettled([api('/api/assets/list'), api('/api/skills/list')]);
    if (seq !== refreshSequence) return;
    ['assets', 'skills'].forEach((key, i) => {
      const result = results[i];
      state[key + 'Error'] = result.status === 'rejected' ? result.reason.message : '';
      state[key] = result.status === 'fulfilled' && Array.isArray(result.value[key]) ? result.value[key] : [];
    });
    state.loading = false;
    if (state.tab === 'catalog') render();
  }
  function assetCard(a) {
    const card = box(node('h3', a.name), node('p', a.description || ''));
    append(card, node('p', [a.asset_id, a.kind, 'v' + a.version, a.source_format, String(a.content_sha256 || '').slice(0, 10)].join(' · ')));
    const lifecycle = {draft:'草稿', validated:'已校验', published:'已发布'};
    const receipt = a.validation_receipt || {};
    const dryRunBadge = receipt.dry_run_executed === true
      ? (receipt.dry_run_ok === true ? '沙箱试跑通过' : '沙箱试跑未通过')
      : (receipt.static_valid === true ? '仅静态校验·待试跑' : '待校验试跑');
    append(card, row(...[lifecycle[a.lifecycle_state] || '生命周期未知', dryRunBadge, a.enabled === true ? '已启用' : '未启用', a.authorized === true ? '已授权' : '未授权'].map(text => node('span', text, {class:'as-badge'}))));
    const details = node('div');
    async function mutate(suffix, body, method = 'POST') {
      const result = await api(assetPath(a) + suffix, method, body);
      await refresh();
      notice(JSON.stringify(result));
      return result;
    }
    const validate = button('校验试跑', async () => {
      const paramKeys = Object.keys(a.params || {});
      if (!paramKeys.length) {
        const res = await mutate('/validate', {});
        if (res?.asset?.validation_receipt?.dry_run_receipt) details.replaceChildren(box(node('h4', '沙箱试跑回执'), dump(res.asset.validation_receipt.dry_run_receipt)));
        return;
      }
      const defaults = {};
      paramKeys.forEach(k => { defaults[k] = a.params[k]?.default ?? ''; });
      const paramsInput = input(JSON.stringify(defaults, null, 2), true);
      details.replaceChildren(box(
        node('p', '请提供试跑示例参数（JSON 对象），沙箱将逐步骤执行并核验断言与产物。'),
        field('试跑参数 JSON', paramsInput),
        button('执行沙箱试跑', async () => {
          const parsed = JSON.parse(paramsInput.value || '{}');
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('试跑参数必须是 JSON 对象');
          const res = await mutate('/validate', {sample_params: parsed});
          if (res?.asset?.validation_receipt?.dry_run_receipt) details.replaceChildren(box(node('h4', '沙箱试跑回执'), dump(res.asset.validation_receipt.dry_run_receipt)));
        })
      ));
    });
    const publish = button('发布', () => mutate('/publish', {}));
    publish.disabled = !(a.lifecycle_state === 'validated' && receipt.dry_run_executed === true && receipt.dry_run_ok === true);
    const enable = button(a.enabled ? '停用' : '启用', () => mutate('/activation', {enabled: !a.enabled}));
    const authorize = button(a.authorized ? '撤销授权' : '授权', async () => {
      if (a.authorized) return mutate('/activation', {authorized:false});
      details.replaceChildren();
      const check = node('input', null, {type:'checkbox'});
      const confirm = button('确认授权', () => mutate('/activation', {authorized:true, confirm_authorization:true}));
      confirm.disabled = true;
      check.addEventListener('change', () => { confirm.disabled = !check.checked; });
      append(details, box(node('p', '授权后资产可能使用下列网络、写入及工具权限。请审阅正文和权限，仅为可信资产授权。'), dump(a.permissions || {}), field('我已理解并同意授予上述权限', check), confirm));
    });
    const edit = button('编辑正文', async () => {
      const result = await api(assetPath(a));
      const current = result.asset;
      const name = input(current.name), description = input(current.description), body = input(current.body, true);
      details.replaceChildren(box(node('p', '修改内容会自动撤回授权并退回草稿。'), field('名称', name), field('摘要', description), field('正文', body), button('保存修改', () => mutate('', {patch:{name:name.value, description:description.value, body:body.value}}, 'PATCH'))));
    });
    const target = select(a.kind === 'skill' ? ['skill_md', 'claude_cli', 'codex_cli', 'agents_cli', 'gemini_cli', 'nexus_json'] : ['nexus_yaml', 'nexus_json', 'markdown_runbook', 'cli_prompt_script'], a.kind === 'skill' ? 'skill_md' : 'nexus_yaml');
    const exporting = button('跨 CLI 导出', async () => {
      const result = await api(assetPath(a) + '/export', 'POST', {target:target.value});
      const bundle = result.export;
      details.replaceChildren(node('h4', '转换损失披露'), dump(bundle.loss_disclosure || []));
      (bundle.files || [{relpath:bundle.filename, content:bundle.content}]).forEach(file => {
        const text = input(file.content || '', true); text.readOnly = true;
        append(details, box(node('h4', file.relpath), text, button('复制内容', async () => {
          if (!navigator.clipboard?.writeText) { text.focus(); text.select(); notice('请复制已选中的内容'); return; }
          await navigator.clipboard.writeText(file.content || ''); notice('已复制');
        })));
      });
    });
    append(card, row(validate, publish, enable, authorize, edit, field('目标格式', target), exporting, button('删除', () => {
      details.replaceChildren(box(node('p', '确认删除资产「' + a.name + '」？此操作无法撤销。'), button('确认删除', () => mutate('', undefined, 'DELETE')), button('取消', () => details.replaceChildren())));
    })), details);
    return card;
  }
  function catalog(area) {
    const filter = select([['all','全部'], ...kinds, ['builtin','内置运行时技能']], 'all');
    const search = input(); search.placeholder = '搜索名称、摘要或 ID';
    const list = node('div');
    function draw() {
      list.replaceChildren();
      const query = search.value.trim().toLowerCase();
      const matches = a => [a.name, a.description, a.asset_id, a.category].join(' ').toLowerCase().includes(query);
      if (filter.value !== 'builtin') {
        append(list, node('h3', '已导入 / 提取资产'));
        if (state.assetsError) append(list, node('p', '资产读取失败：' + state.assetsError, {class:'as-error'}));
        const assets = state.assets.filter(a => (filter.value === 'all' || a.kind === filter.value) && matches(a));
        assets.forEach(a => list.appendChild(assetCard(a)));
        if (!assets.length) append(list, node('p', state.loading ? '读取中…' : '暂无匹配资产'));
      }
      if (['all', 'builtin'].includes(filter.value)) {
        append(list, node('h3', '内置运行技能 · 全量注册目录'));
        if (state.skillsError) append(list, node('p', '状态未知 · 读取失败：' + state.skillsError, {class:'as-warning'}));
        const groups = new Map();
        state.skills.filter(matches).forEach(s => { const category = s.category || '未分类'; if (!groups.has(category)) groups.set(category, []); groups.get(category).push(s); });
        groups.forEach((skills, category) => {
          const group = box(node('h4', category));
          skills.forEach(s => {
            const availLabel = s.available === false ? '不可用' : '已注册 · 可用';
            const availCls = s.available === false ? 'as-warning' : 'as-success';
            append(group, row(node('strong', s.name), node('span', availLabel, {class:availCls}), button('填入对话', () => window.useSuggestion?.('/' + s.name + ' '))));
          });
          list.appendChild(group);
        });
        if (!groups.size && !state.skillsError) append(list, node('p', state.loading ? '读取中…' : '暂无注册技能'));
      }
    }
    filter.addEventListener('change', draw); search.addEventListener('input', draw);
    append(area, row(field('类型', filter), field('搜索', search), button('刷新', refresh, 'refresh')), list); draw();
  }
  function importTab(area) {
    const content = input('', true), kind = select([['auto','自动识别'], ...kinds], state.kind), policy = select(policies, 'reject');
    const lossy = node('input', null, {type:'checkbox'}), upload = node('input', null, {type:'file', accept:'.md,.yaml,.yml,.json'});
    let filename = '', approved = null, revision = 0;
    const output = node('div');
    const payload = () => ({content:content.value, kind:kind.value, filename, source_origin:filename ? 'upload' : 'paste', allow_lossy_conversion:lossy.checked, conflict_policy:policy.value});
    const save = button('确认导入入库', async () => {
      if (!approved) return;
      const result = await api('/api/assets/import/commit', 'POST', approved);
      approved = null; save.disabled = true; await refresh(); notice('导入完成：' + JSON.stringify(result));
    }); save.disabled = true;
    const invalidate = () => { revision++; approved = null; save.disabled = true; output.replaceChildren(node('p', '输入已更改，请重新预览。')); };
    [content, kind, policy, lossy].forEach(el => el.addEventListener('input', invalidate));
    upload.addEventListener('change', () => {
      invalidate(); const file = upload.files?.[0]; if (!file) return;
      if (!/\.(md|ya?ml|json)$/i.test(file.name) || file.size > 524288) { notice('请选择不超过 512 KiB 的 Markdown、YAML 或 JSON 文件', true); return; }
      const ticket = revision; const reader = new FileReader();
      reader.onload = () => { if (ticket !== revision) return; filename = file.name; content.value = String(reader.result || ''); invalidate(); };
      reader.onerror = () => notice('文件读取失败', true); reader.readAsText(file);
    });
    append(area, box(node('h3', '粘贴 / 上传文件导入'), field('本地文件', upload), field('内容', content), row(field('资产类型', kind), field('冲突策略', policy)), field('允许有损转换（Dify / n8n 外部节点图）', lossy), row(button('预览校验', async () => {
      const snapshot = payload(), ticket = revision;
      approved = null; save.disabled = true;
      const result = await api('/api/assets/import/preview', 'POST', snapshot);
      if (ticket !== revision) return;
      output.replaceChildren(previewView(result.preview));
      if (result.preview.can_commit === true) { approved = snapshot; save.disabled = false; }
    }), save), output));
    const scanned = node('div');
    append(area, box(node('h3', '本机 CLI 技能目录'), node('p', '扫描后端允许的 Claude、Codex、Gemini、.agents/skills 与 agent_skills 目录。'), button('扫描本机 CLI 技能', async () => {
      const result = await api('/api/assets/discover/local-cli');
      scanned.replaceChildren(node('p', '发现 ' + result.count + ' 项'), dump(result.roots || []));
      (result.items || []).forEach(item => {
        const detail = node('div');
        const local = commit => ({file_path:item.path, kind:kind.value, allow_lossy_conversion:lossy.checked, conflict_policy:policy.value, commit});
        append(scanned, box(node('h4', item.name), node('p', item.source_cli + ' · ' + item.size_bytes + ' bytes'), node('p', item.description), node('p', item.path), row(button('预览', async () => { const r = await api('/api/assets/import/local-file', 'POST', local(false)); detail.replaceChildren(previewView(r.preview)); }), button('一键导入', async () => {
          const snapshot = local(false);
          const preview = await api('/api/assets/import/local-file', 'POST', snapshot);
          detail.replaceChildren(previewView(preview.preview));
          if (preview.preview.can_commit !== true) return;
          await api('/api/assets/import/local-file', 'POST', {...snapshot, commit:true}); await refresh(); notice('本机技能已导入');
        })), detail));
      });
    }), scanned));
  }
  function extractTab(area) {
    ['session', 'task'].forEach(source => {
      const title = source === 'session' ? '对话会话' : '跨 CLI 执行任务';
      const picker = select([['', '请读取并选择' + title]], '');
      const kind = select(kinds, state.kind === 'workflow' ? 'workflow' : 'skill'), name = input();
      let approved = null, revision = 0;
      const output = node('div');
      const save = button('保存到资产库', async () => {
        if (!approved) return;
        await api('/api/assets/extract/' + source, 'POST', {...approved, commit:true});
        approved = null; save.disabled = true; await refresh(); notice('已保存到资产库');
      }); save.disabled = true;
      const invalidate = () => { revision++; approved = null; save.disabled = true; output.replaceChildren(); };
      [picker, kind, name].forEach(el => el.addEventListener('input', invalidate));
      const load = async () => {
        invalidate(); picker.replaceChildren(node('option', '请选择' + title, {value:''}));
        try {
          const result = await api(source === 'session' ? '/api/chat/sessions?limit=50' : '/api/execution/tasks?limit=50');
          (result[source === 'session' ? 'sessions' : 'tasks'] || []).forEach(item => {
            const id = source === 'session' ? (item.id || item.session_id) : item.task_id;
            if (id) picker.appendChild(node('option', item.title || item.goal || id, {value:id}));
          });
          const preselect = source === 'task' ? state.preselectTaskId : state.preselectSessionId;
          if (preselect && [...picker.options].some(opt => opt.value === preselect)) {
            picker.value = preselect;
            if (source === 'task') state.preselectTaskId = '';
            else state.preselectSessionId = '';
          }
          if (picker.options.length === 1) output.replaceChildren(node('p', '暂无可提取记录'));
        } catch (error) { output.replaceChildren(node('p', '读取失败：' + error.message, {class:'as-error'})); }
      };
      append(area, box(node('h3', '从' + title + '提取'), row(field(title, picker), button('刷新列表', load)), row(field('目标资产类型', kind), field('自定义名称', name)), row(button('提取预览', async () => {
        if (!picker.value) throw new Error('请先选择' + title);
        const snapshot = {[source + '_id']:picker.value, kind:kind.value, name:name.value, commit:false, conflict_policy:'rename'};
        invalidate(); const ticket = revision;
        const result = await api('/api/assets/extract/' + source, 'POST', snapshot);
        if (ticket !== revision) return;
        output.replaceChildren(previewView(result.preview));
        if (result.preview.can_commit === true) { approved = snapshot; save.disabled = false; }
      }), save), output));
      load();
    });
  }
  function render() {
    if (!root) return;
    root.replaceChildren();
    const tabs = [['catalog','资产与技能目录'], ['import','导入与本机 CLI 扫描'], ['extract','从对话与任务提取']];
    append(root, row(node('h2', '技能与工作流资产'), panel ? button('关闭', close, 'x') : null));
    const nav = node('div', null, {class:'as-row', role:'tablist', 'aria-label':'资产工作室'});
    tabs.forEach(([id, label], i) => {
      const tab = button(label, () => { state.tab = id; render(); root.querySelector('[aria-selected="true"]')?.focus(); });
      tab.setAttribute('role', 'tab'); tab.setAttribute('aria-selected', String(state.tab === id)); tab.tabIndex = state.tab === id ? 0 : -1;
      tab.id = 'as-tab-' + id; tab.setAttribute('aria-controls', 'as-tabpanel');
      tab.addEventListener('keydown', event => {
        let index;
        if (event.key === 'ArrowRight') index = (i + 1) % tabs.length;
        else if (event.key === 'ArrowLeft') index = (i + tabs.length - 1) % tabs.length;
        else if (event.key === 'Home') index = 0;
        else if (event.key === 'End') index = tabs.length - 1;
        else return;
        event.preventDefault(); state.tab = tabs[index][0]; render(); root.querySelector('[aria-selected="true"]')?.focus();
      });
      nav.appendChild(tab);
    });
    const area = node('div', null, {id:'as-tabpanel', role:'tabpanel', 'aria-labelledby':'as-tab-' + state.tab});
    append(root, nav, node('p', '', {class:'as-notice', role:'status', 'aria-live':'polite'}), area);
    ({catalog, import:importTab, extract:extractTab})[state.tab](area);
  }
  function mountInline() {
    styles();
    const skills = document.querySelector('#view-skills #skills-list');
    if (skills && !inline) {
      inline = node('section', null, {id:'ra-asset-studio-host', class:'ra-asset-studio', 'aria-label':'技能与工作流资产'});
      skills.parentNode.insertBefore(inline, skills);
      if (!panel) { root = inline; render(); refresh(); }
    }
    const toolbar = document.querySelector('#view-workflows .wf-toolbar');
    if (toolbar && !document.getElementById('wf-asset-import-btn')) {
      const btn = button('导入 / 提取', () => open({tab:'import', kind:'workflow'}));
      btn.id = 'wf-asset-import-btn'; toolbar.appendChild(btn);
    }
    register();
    return inline;
  }
  function open(options = {}) {
    styles();
    if (['catalog','import','extract'].includes(options.tab)) state.tab = options.tab;
    if (['auto','skill','workflow'].includes(options.kind)) state.kind = options.kind;
    if (options.taskId) state.preselectTaskId = String(options.taskId);
    if (options.sessionId) state.preselectSessionId = String(options.sessionId);
    if (!panel) panel = node('section', null, {class:'ra-asset-studio', 'aria-label':'技能与工作流资产'});
    if (inline) inline.hidden = true;
    root = panel;
    panel.classList.remove('as-floating');
    const embedded = window.StudioHost?.canEmbed?.() && window.StudioHost.mount(panel, {id:'asset-studio', title:'技能与工作流资产', onClose:close});
    if (!embedded) {
      panel.classList.add('as-floating'); panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); document.body.appendChild(panel);
    }
    panel.onkeydown = event => { if (event.key === 'Escape') { event.preventDefault(); close(); } };
    render(); refresh();
    panel.querySelector('[aria-selected="true"]')?.focus();
    return panel;
  }
  function close() {
    const previous = panel; panel = null;
    if (previous) { window.StudioHost?.unmount?.(previous); previous.remove(); }
    root = inline;
    if (inline) { inline.hidden = false; render(); }
  }
  function register() {
    if (registered || !window.RAShellRegistry?.registerStudio) return;
    window.RAShellRegistry.registerStudio({id:'asset-studio', title:'技能与工作流资产', popoverId:'asset-studio', popoverLabel:'技能与工作流导入/提取', popoverGroup:'core', order:28, open});
    registered = true;
  }
  const getState = () => JSON.parse(JSON.stringify({...state, open:Boolean(panel)}));
  window.AssetStudio = Object.freeze({open, close, refresh, mountInline, getState});
  function ready() {
    mountInline();
    const observer = new MutationObserver(() => {
      if ((!inline && document.querySelector('#view-skills #skills-list')) || (!registered && window.RAShellRegistry) || (!document.getElementById('wf-asset-import-btn') && document.querySelector('#view-workflows .wf-toolbar'))) mountInline();
    });
    observer.observe(document.body, {childList:true, subtree:true});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready, {once:true});
  else ready();
})();
