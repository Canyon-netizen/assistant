/* 能力中心和本地技能与工作流资产管理。 */
(() => {
  'use strict';
  if (window.AssetStudio) return;
  const state = { tab: 'catalog', kind: 'auto', assets: [], skills: [], assetsError: '', skillsError: '', loading: false, preselectTaskId: '', preselectSessionId: '' };
  const catalogFilters = {type:'all', category:'all', query:''};
  const diagramDraft = {text:'', direction:'TD'};
  const expandedAssets = new Set();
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
      .ra-asset-studio { color:var(--fg); background:var(--bg); padding:18px 20px; min-width:0; max-width:1080px; margin:0 auto; }
      .ra-asset-studio * { box-sizing:border-box; }
      .ra-asset-studio .as-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:8px 0; }
      .ra-asset-studio .as-nav { display:inline-flex; flex-wrap:wrap; align-items:center; gap:3px; padding:3px; margin:0 0 12px; border-radius:10px; background:var(--bg-input); border:1px solid var(--border); }
      .ra-asset-studio .as-nav button { border:0; border-radius:7px; background:transparent; padding:6px 12px; font-size:12.5px; color:var(--fg-dim); }
      .ra-asset-studio .as-nav button:hover { color:var(--fg-strong); background:var(--bg-hover); }
      .ra-asset-studio .as-nav button[aria-selected="true"] { background:var(--bg-elevated); color:var(--fg-strong); font-weight:600; box-shadow:0 1px 2px rgba(0,0,0,0.08); }
      .ra-asset-studio .as-hero { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; padding:10px 14px; margin:0 0 12px; border-radius:10px; background:var(--bg-elevated); border:1px solid var(--border); font-size:12.5px; color:var(--fg-dim); }
      .ra-asset-studio .as-hero strong { color:var(--fg-strong); }
      .ra-asset-studio .as-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:0 0 14px; }
      .ra-asset-studio .as-toolbar input[type="search"] { flex:1 1 240px; min-width:180px; border-radius:8px; height:34px; }
      .ra-asset-studio .as-toolbar select { border-radius:8px; height:34px; }
      .ra-asset-studio .as-box { padding:14px 16px; border:1px solid var(--border); border-radius:12px; margin:10px 0; background:var(--bg-elevated); overflow-wrap:anywhere; }
      .ra-asset-studio .as-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr)); gap:12px; margin:12px 0; }
      .ra-asset-studio .as-grid > .as-box { margin:0; }
      .ra-asset-studio .as-skill-group { margin-block:10px; padding:0; border:1px solid var(--border); border-radius:12px; background:var(--bg-elevated); overflow:hidden; }
      .ra-asset-studio .as-skill-group > summary { display:flex; align-items:center; gap:8px; padding:11px 14px; list-style:none; cursor:pointer; color:var(--fg-strong); font-weight:600; font-size:13px; }
      .ra-asset-studio .as-skill-group > summary::-webkit-details-marker { display:none; }
      .ra-asset-studio .as-skill-group > summary:hover { background:var(--bg-hover); }
      .ra-asset-studio .as-group-icon { display:inline-grid; place-items:center; width:22px; height:22px; border-radius:6px; background:var(--bg-input); border:1px solid var(--border); color:var(--fg-dim); flex:none; }
      .ra-asset-studio .as-group-icon svg { width:13px; height:13px; fill:none; stroke:currentColor; stroke-width:1.75; stroke-linecap:round; stroke-linejoin:round; }
      .ra-asset-studio .as-group-count { margin-inline-start:auto; padding:1px 8px; border-radius:999px; background:var(--bg-input); border:1px solid var(--border); font-size:11px; font-weight:500; color:var(--fg-dim); }
      .ra-asset-studio .as-skill-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,290px),1fr)); gap:10px; padding:12px; border-top:1px solid var(--border); }
      .ra-asset-studio .as-skill { display:flex; flex-direction:column; gap:6px; padding:11px 12px; border:1px solid var(--border); border-radius:10px; background:var(--bg-input); transition:border-color 0.14s ease, background 0.14s ease; }
      .ra-asset-studio .as-skill:hover { border-color:var(--border-strong); background:var(--bg-hover); }
      .ra-asset-studio .as-skill .as-row { margin:0; justify-content:space-between; }
      .ra-asset-studio .as-skill code { font-size:12.5px; font-weight:600; color:var(--fg-strong); }
      .ra-asset-studio .as-skill p { margin:0; font-size:12px; line-height:1.5; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
      .ra-asset-studio .as-empty-banner { padding:10px 14px; border-radius:10px; border:1px dashed var(--border); color:var(--fg-dim); font-size:12px; margin:6px 0 12px; }
      .ra-asset-studio details > summary { cursor:pointer; color:var(--fg-strong); font-weight:550; }
      .ra-asset-studio .as-filters { padding:4px 0; }
      .ra-asset-studio .as-manage { margin-block-start:10px; }
      .ra-asset-studio .as-tool-list { list-style:none; padding:0; margin:0; }
      .ra-asset-studio .as-tool-list li { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; border-block-end:1px solid var(--border); padding:7px 0; }
      .ra-asset-studio .as-tool-list li > div { display:flex; flex-wrap:wrap; gap:8px; align-items:center; min-width:0; }
      .ra-asset-studio .as-tool-list .as-row { margin:0; }
      .ra-asset-studio .as-box :is(input[type="file"], select, textarea) { min-width:0; }
      .ra-asset-studio .as-notice:empty { display:none; }
      .ra-asset-studio .as-diagram { display:block; max-width:100%; max-height:480px; margin:12px auto; background:white; border:1px solid var(--border); border-radius:6px; }
      .ra-asset-studio :is(button, .as-link) { display:inline-flex; align-items:center; gap:6px; padding:7px 11px; border:1px solid var(--border-strong); border-radius:6px; background:var(--bg-input); color:var(--fg); cursor:pointer; text-decoration:none; }
      .ra-asset-studio :is(button, .as-link):hover { background:var(--bg-hover); }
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
      #view-skills details.panel-body[hidden] { display:none; }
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
    const results = await Promise.allSettled([api('/api/assets/list'), api('/api/skills/list?details=true')]);
    if (seq !== refreshSequence) return;
    ['assets', 'skills'].forEach((key, i) => {
      const result = results[i];
      state[key + 'Error'] = result.status === 'rejected' ? result.reason.message : '';
      state[key] = result.status === 'fulfilled' && Array.isArray(result.value[key]) ? result.value[key] : [];
    });
    state.loading = false;
    if (state.tab === 'catalog') render();
  }
  function useSkill(a) {
    const composer = document.getElementById('input');
    if (!composer) throw new Error('对话输入框未就绪');
    const draft = composer.value.trim().replace(/^\/skill\s+[a-zA-Z][\w-]*(?:\s+|$)/, '');
    if (panel) close();
    openExisting(window, 'useSuggestion', '/skill ' + a.asset_id + (draft ? ' ' + draft : ''));
    if (!draft) {
      composer.value += ' ';
      composer.setSelectionRange(composer.value.length, composer.value.length);
    }
  }
  function assetCard(a) {
    const card = box(node('h3', a.name), node('p', a.description || ''));
    const lifecycle = {draft:'草稿', validated:'已校验', published:'已发布'};
    const receipt = a.validation_receipt || {};
    const dryRunBadge = receipt.dry_run_executed === true
      ? (receipt.dry_run_ok === true ? '沙箱试跑通过' : '沙箱试跑未通过')
      : (receipt.static_valid === true ? '仅静态校验·待试跑' : '待校验试跑');
    const ready = a.kind === 'skill' && a.lifecycle_state === 'published' && a.enabled === true && a.authorized === true;
    append(card, row(node('span', lifecycle[a.lifecycle_state] || '生命周期未知', {class:'as-muted'}),
      ready ? button('在对话中使用', () => useSkill(a)) : null));
    const details = node('div'), key = a.kind + '/' + a.asset_id;
    const manage = append(node('details', null, {class:'as-manage'}), node('summary', '详情与管理'));
    manage.open = expandedAssets.has(key);
    manage.addEventListener('toggle', () => manage.open ? expandedAssets.add(key) : expandedAssets.delete(key));
    const files = Object.keys(a.files || {});
    append(manage, node('p', [a.asset_id, a.kind, 'v' + a.version, a.source_format].join(' · '), {class:'as-muted'}),
      row(...[dryRunBadge, a.enabled === true ? '已启用' : '未启用', a.authorized === true ? '已授权' : '未授权']
        .map(text => node('span', text, {class:'as-badge'}))));
    if (receipt.dry_run_receipt) append(manage, append(node('details'), node('summary','试跑回执'), dump(receipt.dry_run_receipt)));
    if (a.kind === 'skill') {
      const contents = append(node('details'), node('summary', '技能正文与配套文件'), dump(a.body || ''));
      if (files.length) append(contents, append(node('ul'), ...files.map(path => node('li', path))));
      append(manage, contents);
    }
    async function mutate(suffix, body, method = 'POST') {
      const result = await api(assetPath(a) + suffix, method, body);
      await refresh();
      notice(result.deleted ? '资产已删除。' : '已保存资产「' + a.name + '」。');
      return result;
    }
    const validate = button('校验试跑', async () => {
      const paramKeys = Object.keys(a.params || {});
      if (!paramKeys.length) {
        await mutate('/validate', {});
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
          await mutate('/validate', {sample_params: parsed});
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
        if (typeof file.content_base64 === 'string') {
          append(details, box(node('h4', file.relpath), node('a', '下载文件', {
            class:'as-link', href:'data:application/octet-stream;base64,' + file.content_base64,
            download:file.relpath.split('/').pop(),
          })));
          return;
        }
        const text = input(file.content || '', true); text.readOnly = true;
        append(details, box(node('h4', file.relpath), text, button('复制内容', async () => {
          if (!navigator.clipboard?.writeText) { text.focus(); text.select(); notice('请复制已选中的内容'); return; }
          await navigator.clipboard.writeText(file.content || ''); notice('已复制');
        })));
      });
    });
    const archive = a.kind === 'skill'
      ? node('a', '下载技能 ZIP', {class:'as-link', href:assetPath(a) + '/archive', download:a.asset_id + '.zip'}) : null;
    append(manage, row(validate, publish, enable, authorize, edit, field('目标格式', target), exporting, archive, button('删除', () => {
      details.replaceChildren(box(node('p', '确认删除资产「' + a.name + '」？此操作无法撤销。'), button('确认删除', () => mutate('', undefined, 'DELETE')), button('取消', () => details.replaceChildren())));
    })), details);
    append(card, manage);
    return card;
  }
  const categoryLabels = {
    research:'科研', code:'编程', data:'数据', math:'数学', office:'办公',
    media:'媒体与文档', network:'联网检索', finance:'金融',
  };
  const categoryIcons = {
    research: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/></svg>',
    code: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 9-4 3 4 3M16 9l4 3-4 3M13 6l-2 12"/></svg>',
    data: '<svg viewBox="0 0 24 24" aria-hidden="true"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg>',
    math: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12h4l3 7 4-14h5"/></svg>',
    office: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>',
    media: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="m21 15-5-5L5 20"/></svg>',
    network: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/></svg>',
    finance: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17l6-6 4 4 8-8M17 7h4v4"/></svg>',
  };
  const categoryName = key => categoryLabels[key] || key;
  function catalog(area) {
    const filter = select([['all','全部'], ['builtin','内置技能'], ['skill','导入的技能'], ['workflow','工作流'], ['enabled','已启用资产']], catalogFilters.type);
    const categories = [...new Set([...state.assets, ...state.skills].map(item => item.category).filter(Boolean))].sort();
    const category = select([['all','全部领域'], ...categories.map(key => [key, categoryName(key)])],
      categories.includes(catalogFilters.category) ? catalogFilters.category : 'all');
    const search = input(catalogFilters.query);
    search.type = 'search';
    search.placeholder = '搜索名称、说明或命令';
    const list = node('div');
    function draw() {
      list.replaceChildren();
      Object.assign(catalogFilters, {type:filter.value, category:category.value, query:search.value});
      const query = search.value.trim().toLowerCase();
      const matches = item => {
        if (category.value !== 'all' && item.category !== category.value) return false;
        return [item.name, item.description, item.asset_id, item.category, categoryName(item.category)]
          .join(' ').toLowerCase().includes(query);
      };
      const hero = node('div', null, {class: 'as-hero'});
      hero.appendChild(node('span', '全部内置技能与已授权资产均可在对话中通过输入 / 直接调用'));
      hero.appendChild(node('strong', `内置技能 ${state.skills.length} 个 · 本地资产 ${state.assets.length} 项`));
      list.appendChild(hero);
      if (filter.value !== 'builtin') {
        append(list, node('h3', '本地资产'));
        if (state.assetsError) append(list, node('p', '资产读取失败：' + state.assetsError, {class:'as-error'}));
        const assets = state.assets.filter(a => {
          const typeMatches = filter.value === 'enabled' ? a.enabled === true : filter.value === 'all' || a.kind === filter.value;
          return typeMatches && matches(a);
        });
        assets.forEach(a => list.appendChild(assetCard(a)));
        if (!assets.length && !state.assetsError) {
          append(list, node('p', state.loading ? '读取中…' : '暂无匹配资产（可在上方「导入」接入外部技能包，发布授权后用 /skill 名称 调用）', {class:'as-empty-banner'}));
        }
      }
      if (['all', 'builtin'].includes(filter.value)) {
        append(list, node('h3', '内置技能'));
        if (state.skillsError) append(list, node('p', '状态未知 · 读取失败：' + state.skillsError, {class:'as-warning'}));
        const groups = new Map();
        state.skills.filter(matches).forEach(skill => {
          const key = skill.category || '未分类';
          if (!groups.has(key)) groups.set(key, []);
          groups.get(key).push(skill);
        });
        groups.forEach((skills, key) => {
          const group = node('details', null, {class:'as-skill-group'});
          group.open = Boolean(query) || category.value !== 'all';
          const summary = node('summary');
          const iconSpan = node('span', null, {class:'as-group-icon', 'aria-hidden':'true'});
          iconSpan.innerHTML = categoryIcons[key] || categoryIcons.research;
          summary.appendChild(iconSpan);
          summary.appendChild(node('span', categoryName(key)));
          summary.appendChild(node('span', String(skills.length), {class:'as-group-count'}));
          group.appendChild(summary);
          const grid = node('div', null, {class:'as-skill-grid'});
          skills.forEach(s => {
            const use = button('填入对话', () => window.useSuggestion?.('/' + s.name + ' '));
            use.disabled = s.available === false;
            append(grid, append(node('div', null, {class:'as-skill'}),
              row(node('code', '/' + s.name), s.available === false ? node('span', '不可用', {class:'as-warning'}) : use),
              s.description ? node('p', s.description, {class:'as-muted'}) : null));
          });
          group.appendChild(grid);
          list.appendChild(group);
        });
        if (!groups.size && !state.skillsError) append(list, node('p', state.loading ? '读取中…' : '暂无匹配技能'));
      }
    }
    filter.addEventListener('change', draw);
    category.addEventListener('change', draw);
    search.addEventListener('input', draw);
    const filters = append(node('details', null, {class:'as-filters'}), node('summary','筛选与刷新'),
      row(field('类型', filter), field('领域', category), button('刷新', refresh, 'refresh')));
    filters.open = filter.value !== 'all' || category.value !== 'all';
    append(area, row(
      field('搜索', search),
      window.ClawsgoSkills ? button('运行 ClawsGO 技能', () => selectTab('clawsgo')) : null,
      button('导入', () => selectTab('import')),
      button('从对话与任务提取', () => selectTab('extract')),
    ), filters, list);
    draw();
  }
  function openExisting(target, key, ...args) {
    if (typeof target?.[key] !== 'function') throw new Error('入口暂未加载。');
    return target[key](...args);
  }
  function linkCard(title, description, action, open) {
    return box(node('h3', title), node('p', description), button(action, open));
  }
  function researchTools() {
    const search = input(), type = select([['all','全部'], ['software','软件'], ['data','数据'], ['local','本机已检测']], 'all');
    search.type = 'search';
    search.placeholder = '搜索软件或数据名称';
    const status = node('p', '', {role:'status', class:'as-muted'}), list = node('ul', null, {class:'as-tool-list'});
    const body = node('div'), directory = append(node('details', null, {class:'as-box'}), node('summary','科研工具与数据目录'), body);
    const entrances = {
      code: ['打开代码工作台', el => openExisting(window.CodeWorkbench, 'open', {trigger:el})],
      figure: ['打开科研绘图', el => openExisting(window.PaperFigureStudio, 'open', {trigger:el})],
    };
    let items, requested = false, limit = 24;
    const more = button('加载更多', () => { limit += 24; draw(); });
    function draw() {
      if (!items) return;
      const query = search.value.trim().toLowerCase();
      const matches = items.filter(item => item.id.toLowerCase().includes(query) &&
        (type.value === 'all' || type.value === item.kind || (type.value === 'local' && item.detected)));
      status.textContent = matches.length ? '找到 ' + matches.length + ' 项' : '没有匹配条目';
      list.replaceChildren(...matches.slice(0, limit).map(item => {
        const entry = entrances[item.entry];
        const meaning = item.kind === 'data' ? '数据参考' : item.detected ? '本机已检测' : '软件参考';
        return append(node('li'), append(node('div'), node('strong', item.id), node('span', meaning, {class:'as-muted'})),
          entry ? button(...entry) : null);
      }));
      more.hidden = matches.length <= limit;
      more.style.display = more.hidden ? 'none' : '';
    }
    function filter() { limit = 24; draw(); }
    search.addEventListener('input', filter);
    type.addEventListener('change', filter);
    const load = async () => {
      if (requested || items) return;
      requested = true;
      status.textContent = '正在读取本机目录…';
      try {
        const result = await api('/api/assets/research-tools');
        if (!Array.isArray(result.items)) throw new Error('目录格式无效');
        items = result.items;
        body.replaceChildren(row(field('搜索', search), field('范围', type)), status, list, more);
        draw();
      } catch (error) {
        status.textContent = '目录读取失败。' + error.message;
        body.replaceChildren(status, button('重试', load));
      } finally { requested = false; }
    };
    append(body, status);
    directory.addEventListener('toggle', () => { if (directory.open) void load(); });
    return directory;
  }
  function toolsTab(area) {
    const steps = input(diagramDraft.text, true);
    steps.maxLength = 4000;
    steps.placeholder = '收集数据 → 清洗 → 分析\n清洗 → 质量复核';
    steps.setAttribute('aria-describedby', 'as-vector-help');
    const direction = select([['TD','从上到下'], ['LR','从左到右']], diagramDraft.direction);
    const feedback = node('p', '', {role:'status', 'aria-live':'polite'});
    const output = node('div');
    function invalidate() {
      Object.assign(diagramDraft, {text:steps.value, direction:direction.value});
      feedback.textContent = '';
      output.replaceChildren();
    }
    steps.addEventListener('input', invalidate);
    direction.addEventListener('change', invalidate);
    const generate = button('生成流程图', () => {
      invalidate();
      try {
        const svg = openExisting(window.VectorDiagram, 'render', steps.value, direction.value);
        const url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
        append(output,
          node('img', null, {class:'as-diagram', src:url, alt:'流程图预览'}),
          node('a', '下载 SVG', {class:'as-link', href:url, download:'nexus-flowchart.svg'}));
        feedback.textContent = '已生成流程图。';
      } catch (error) {
        feedback.textContent = error.message;
      }
    });
    append(area,
      researchTools(),
      append(node('details', null, {class:'as-box'}), node('summary', '矢量流程图'),
        node('p', '每行填写一个步骤。使用 → 描述分支或指定无循环的连线。', {id:'as-vector-help'}),
        field('流程步骤', steps), row(field('布局', direction), generate), feedback, output),
      append(node('div', null, {class:'as-grid'}),
        linkCard('科研绘图', '从表格数据生成论文图，导出 SVG、PDF 和绘图脚本。', '打开绘图', el => openExisting(window.PaperFigureStudio, 'open', {trigger:el})),
        linkCard('代码与工作流', '编辑研究代码和工作流。', '打开工作台', el => openExisting(window.CodeWorkbench, 'open', {trigger:el})),
        linkCard('智能体与配额', '查看智能体、任务和可用配额。', '打开控制台', el => openExisting(window.SuperAgentConsole, 'open', {trigger:el})),
        linkCard('运行监控', '查看 Nexus 进程和运行指标。', '打开监控', () => openExisting(window, 'openMonitor'))));
  }
  function dataTab(area) {
    append(area, append(node('div', null, {class:'as-grid'}),
      linkCard('本地文献库', '查找已入库的论文、全文和精读笔记。', '打开文献库', () => openExisting(window.Papers, 'openPanel')),
      linkCard('本地文件索引', '检索已收录的本机文档。', '打开文件索引', () => openExisting(window.Chat, 'setActivity', 'files')),
      linkCard('项目资料', '按研究项目查看资料和结果。', '打开项目', () => openExisting(window.Chat, 'setActivity', 'projects'))));
  }
  function modelsTab(area) {
    const search = input();
    search.type = 'search';
    search.placeholder = '按模型名筛选';
    const status = node('p', '', {role:'status', 'aria-live':'polite'});
    const list = node('ul');
    let models = [];
    let request = 0;
    function draw() {
      const query = search.value.trim().toLowerCase();
      const visible = models.filter(name => name.toLowerCase().includes(query));
      list.replaceChildren(...visible.map(name => node('li', name)));
      status.textContent = visible.length ? visible.length + ' 个模型' : models.length ? '暂无匹配模型' : '本机未发现 Ollama 模型登记。';
    }
    async function load() {
      const ticket = ++request;
      search.disabled = true;
      status.textContent = '正在读取本机模型清单…';
      try {
        const data = await api('/api/llm/models/local');
        if (ticket !== request) return;
        models = data.models;
        draw();
        search.disabled = false;
      } catch (error) {
        if (ticket !== request) return;
        list.replaceChildren();
        status.textContent = '模型清单读取失败：' + error.message;
      }
    }
    search.addEventListener('input', draw);
    append(area, box(node('h3', '本机 Ollama 模型'),
      row(field('搜索', search), button('刷新', load, 'refresh'), button('管理模型', () => openExisting(window, 'openSettings', 'models'))),
      status, list));
    load();
  }
  function archiveImport(policy) {
    const upload = node('input', null, {type:'file', accept:'.zip,application/zip'});
    const result = node('div'), status = node('p', '', {role:'status', class:'as-muted'});
    let revision = 0;
    upload.addEventListener('change', () => {
      revision++;
      result.replaceChildren();
      status.textContent = '';
    });
    async function readArchive(file, params = new URLSearchParams()) {
      const response = await fetch('/api/assets/import/skill-archive?' + params, {
        method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/zip'}, body:file,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '技能包读取失败');
      return data;
    }
    const preview = button('预览技能包', async () => {
      const file = upload.files?.[0], ticket = revision;
      if (!file || !/\.zip$/i.test(file.name) || file.size > 262144) throw new Error('请选择不超过 256 KiB 的技能 ZIP');
      status.textContent = '正在读取技能包…';
      try {
        const data = await readArchive(file);
        if (ticket !== revision) return;
        result.replaceChildren();
        for (const item of data.items) {
          const view = append(node('details', null, {class:'as-skill-group'}), node('summary', item.name),
            node('p', item.description || item.asset_id, {class:'as-muted'}));
          if (item.body) append(view, dump(item.body));
          if (item.files.length) append(view, node('p', '配套文件 · ' + item.files.join('、'), {class:'as-muted'}));
          for (const warning of [...item.warnings, ...item.secret_findings]) append(view, node('p', warning, {class:'as-warning'}));
          const install = button('导入此技能', async el => {
            const params = new URLSearchParams({selection:item.selection, expected_hash:item.hash, conflict_policy:policy.value});
            const saved = await readArchive(file, params);
            await refresh();
            if (ticket === revision) {
              install.disabled = true;
              el.querySelector('span:last-child').textContent = saved.status === 'skipped' ? '已存在' : '已导入';
            }
          });
          install.disabled = item.can_commit !== true;
          append(view, install);
          view.open = data.items.length === 1;
          append(result, view);
        }
        status.textContent = '找到 ' + data.items.length + ' 个技能';
      } catch (error) {
        if (ticket === revision) status.textContent = error.message;
      }
    });
    return append(node('details', null, {class:'as-box'}), node('summary','导入技能 ZIP'),
      node('p','选择含有 SKILL.md 与配套文件的 ZIP，逐项预览和导入。', {class:'as-muted'}),
      row(field('技能压缩包', upload), preview), status, result);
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
    append(area, archiveImport(policy));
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
  const tabs = [
    ['catalog','技能与工作流',catalog], ['tools','工具',toolsTab], ['data','本地数据',dataTab],
    ['models','模型',modelsTab], ['import','导入',importTab], ['extract','从对话与任务提取',extractTab],
    ['clawsgo','运行 ClawsGO 技能', area => window.ClawsgoSkills?.mount(area, {
      onImport: () => selectTab('import'),
      onUse: text => {
        if (panel) close();
        window.useSuggestion?.(text);
      },
    })],
  ];
  const mainTabs = tabs.slice(0, 4);
  function focusCurrent() {
    (root.querySelector('[aria-selected="true"]') || root.querySelector('.as-back'))?.focus();
  }
  function selectTab(id) {
    state.tab = id;
    render();
    focusCurrent();
  }
  function render() {
    if (!root) return;
    const commonSkills = document.getElementById('skills-list')?.closest?.('details');
    if (commonSkills) commonSkills.hidden = Boolean(panel) || state.tab !== 'catalog';
    root.replaceChildren();
    if (panel) append(root, row(node('h2', '能力中心'), button('关闭', close, 'x')));
    const current = tabs.find(([id]) => id === state.tab);
    const isMain = mainTabs.includes(current);
    const nav = node('div', null, {class:'as-row as-nav', role:'tablist', 'aria-label':'能力中心'});
    mainTabs.forEach(([id, label], i) => {
      const tab = button(label, () => selectTab(id));
      tab.setAttribute('role', 'tab'); tab.setAttribute('aria-selected', String(state.tab === id)); tab.tabIndex = state.tab === id ? 0 : -1;
      tab.id = 'as-tab-' + id; tab.setAttribute('aria-controls', 'as-tabpanel');
      tab.addEventListener('keydown', event => {
        let index;
        if (event.key === 'ArrowRight') index = (i + 1) % mainTabs.length;
        else if (event.key === 'ArrowLeft') index = (i + mainTabs.length - 1) % mainTabs.length;
        else if (event.key === 'Home') index = 0;
        else if (event.key === 'End') index = mainTabs.length - 1;
        else return;
        event.preventDefault();
        selectTab(mainTabs[index][0]);
      });
      nav.appendChild(tab);
    });
    const area = node('div', null, {id:'as-tabpanel'});
    if (isMain) {
      area.setAttribute('role','tabpanel');
      area.setAttribute('aria-labelledby','as-tab-' + state.tab);
      append(root, nav);
    } else {
      const back = button('返回技能与工作流', () => selectTab('catalog'));
      back.classList.add('as-back');
      append(root, row(back, node('h3', current[1])));
    }
    append(root, node('p', '', {class:'as-notice', role:'status', 'aria-live':'polite'}), area);
    current[2](area);
  }
  function mountInline() {
    styles();
    const skills = document.querySelector('#view-skills #skills-list');
    if (skills && !inline) {
      inline = node('section', null, {id:'ra-asset-studio-host', class:'ra-asset-studio', 'aria-label':'能力中心'});
      const slot = document.getElementById('capabilities-slot');
      if (slot) slot.appendChild(inline);
      else skills.parentNode.insertBefore(inline, skills);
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
    if (tabs.some(([id]) => id === options.tab)) state.tab = options.tab;
    if (['auto','skill','workflow'].includes(options.kind)) state.kind = options.kind;
    if (options.filter === 'enabled') Object.assign(catalogFilters, {type:'enabled', category:'all', query:''});
    if (options.taskId) state.preselectTaskId = String(options.taskId);
    if (options.sessionId) state.preselectSessionId = String(options.sessionId);
    if (!panel) panel = node('section', null, {class:'ra-asset-studio', 'aria-label':'能力中心'});
    if (inline) inline.hidden = true;
    root = panel;
    panel.classList.remove('as-floating');
    const embedded = window.StudioHost?.canEmbed?.() && window.StudioHost.mount(panel, {id:'asset-studio', title:'能力中心', onClose:close});
    if (!embedded) {
      panel.classList.add('as-floating'); panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); document.body.appendChild(panel);
    }
    panel.onkeydown = event => { if (event.key === 'Escape') { event.preventDefault(); close(); } };
    render(); refresh();
    focusCurrent();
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
    window.RAShellRegistry.registerStudio({id:'asset-studio', title:'能力中心', popoverId:'asset-studio', popoverLabel:'能力中心', popoverGroup:'core', order:28, open});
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
