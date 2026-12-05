/* 子智能体配置、小队协作与运行记录。 */
(() => {
  'use strict';

  const ID = 'subagents';
  const TITLE = '子智能体与小队';
  const TABS = {
    agents: '🤖 我的子智能体', squads: '👥 智能体小队',
    advisor: '🧠 合并与组队建议', runs: '💬 智能体产出与小队互动',
  };
  const VIEWS = {transcript: '🧵 小队交互时间线', 'by-agent': '🧩 各智能体独立产出'};
  const PROVIDERS = {
    active: '继承科研助手当前默认', antigravity_cli: 'Antigravity CLI · agy',
    pi_cli: 'Pi Agent · pi', hermes_cli: 'Hermes Agent · hermes', custom_cli: '自定义 CLI Agent',
    codex_cli: 'Codex CLI · codex', minimax_code: 'MiniMax Code · mcode',
    claude_code: 'Claude Code · claude', ollama: '本地 Ollama', llama_cpp: '服务器 llama.cpp',
    openai: 'OpenAI 兼容 API', anthropic: 'Anthropic API',
  };
  const DEFAULT_CUSTOM_CLI_PRESETS = [
    {id: 'opencode', label: 'OpenCode', cli_binary: 'opencode', cli_args: ['run', '--model', '{model}'], cli_input_mode: 'stdin', cli_output_mode: 'text'},
    {id: 'gemini', label: 'Gemini CLI', cli_binary: 'gemini', cli_args: ['-m', '{model}', '-p', '{prompt}'], cli_input_mode: 'arg', cli_output_mode: 'text'},
    {id: 'aider', label: 'Aider', cli_binary: 'aider', cli_args: ['--model', '{model}', '--message', '{prompt}', '--yes-always', '--no-git'], cli_input_mode: 'arg', cli_output_mode: 'text'},
    {id: 'script', label: '自定义脚本', cli_binary: 'python3', cli_args: ['agent.py', '--model', '{model}'], cli_input_mode: 'stdin', cli_output_mode: 'text'},
  ];
  const CLI_INPUT_MODES = {stdin: '经 stdin 传入提示词（推荐）', arg: '经命令行参数 {prompt} 传入'};
  const CLI_OUTPUT_MODES = {text: '纯文本流', jsonl: 'JSONL 事件流'};
  const MODES = {chat: '纯科研推理', workspace_ro: '只读代码分析', workspace_rw: '沙箱代码修改'};
  const COORDINATION = {
    parallel_synthesize: '并行分工 + 队长汇总', sequential_pipeline: '顺序接力流水线',
    roundtable_debate: '多轮圆桌讨论 + 共识汇总',
  };
  const EFFORT = {'': '继承默认', none: '无', minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最大'};
  const STATUS = {queued: '排队中', pending: '等待中', running: '运行中', completed: '已完成',
    succeeded: '已完成', failed: '失败', canceled: '已取消', cancelled: '已取消'};
  const PHASE = {
    analysis: '独立分析', independent_analysis: '独立分析', independent: '独立分析', parallel: '并行分工',
    peer_review: '互相点评', review: '互相点评', debate: '圆桌讨论', pipeline: '顺序接力',
    synthesis: '最终汇总', synthesize: '最终汇总', final: '最终汇总',
  };
  const list = value => Array.isArray(value) ? value : [];
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[ch]);
  const e = escapeHtml;
  const label = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : (key || '');
  const agentId = agent => String(agent.agent_id ?? agent.id ?? '');
  const squadId = squad => String(squad.squad_id ?? squad.id ?? '');
  const runIdOf = run => String(run?.run_id ?? '');
  const button = (action, text, value = '', primary = false) =>
    `<button type="button" data-ss-action="${e(action)}" data-ss-value="${e(value)}"${primary ? ' class="ss-primary"' : ''}>${e(text)}</button>`;
  const badge = text => text ? `<span class="ss-badge">${e(text)}</span>` : '';
  const statusBadge = status => `<span class="ss-badge" data-ss-status="${e(status)}">${e(label(STATUS, status))}</span>`;
  const option = (value, text, selected) =>
    `<option value="${e(value)}"${String(value) === String(selected) ? ' selected' : ''}>${e(text)}</option>`;
  const options = (labels, selected) => Object.entries(labels).map(([key, text]) => option(key, text, selected)).join('')
    + (selected && !Object.hasOwn(labels, selected) ? option(selected, selected, selected) : '');
  const field = (title, name, value, extra = '') =>
    `<label>${title}<input name="${name}" value="${e(value)}" ${extra}></label>`;
  const select = (title, name, choices) => `<label>${title}<select name="${name}">${choices}</select></label>`;
  const area = (title, name, value, extra = '') =>
    `<label>${title}<textarea name="${name}" ${extra}>${e(value)}</textarea></label>`;
  const empty = text => `<p class="ss-muted">${e(text)}</p>`;
  const prose = value => `<div class="ss-prose">${e(value)}</div>`;
  const submit = text => `<button type="submit" class="ss-primary">${text}</button>`;
  const choices = (items, active, action, title) => `<div class="ss-tabs" role="tablist" aria-label="${title}">
    ${Object.entries(items).map(([key, text]) => `<button type="button" role="tab" aria-selected="${key === active}"
      data-ss-action="${action}" data-ss-value="${key}">${text}</button>`).join('')}</div>`;
  let session;

  function installStyles() {
    if (document.getElementById('ss-styles')) return;
    const style = document.createElement('style');
    style.id = 'ss-styles';
    style.textContent = `
      #shell-subagents-pill { flex:none; border:1px solid var(--border); border-radius:999px;
        background:var(--bg-elevated); color:var(--fg); padding:4px 10px; white-space:nowrap; cursor:pointer; font:inherit; font-size:12px; }
      #shell-subagents-pill:hover { background:var(--bg-hover); color:var(--fg-strong); }
      #shell-subagents-pill:focus-visible, .ss-studio :focus-visible {
        outline:2px solid var(--focus-ring,var(--accent)); outline-offset:2px; }
      #subagent-squad-modal { box-sizing:border-box; margin:auto; width:min(1080px,calc(100vw - 32px)); height:min(840px,90vh);
        max-height:90vh; padding:0; overflow:hidden; border:1px solid var(--border); border-radius:12px;
        background:var(--bg); color:var(--fg); }
      #subagent-squad-modal::backdrop { background:#0007; }
      .ss-studio { display:flex; flex-direction:column; height:100%; min-height:0; color:var(--fg);
        background:var(--bg); font-size:13px; container:ss / inline-size; }
      .ss-studio *, .ss-studio *::before { box-sizing:border-box; }
      .ss-studio [hidden] { display:none !important; }
      .ss-studio :is(h2,h3,h4,p) { margin:0; }
      .ss-studio :is(h2,h3,h4,strong) { color:var(--fg-strong); overflow-wrap:anywhere; }
      .ss-studio h2 { font-size:18px; }
      .ss-studio h3 { font-size:15px; }
      .ss-studio :is(.ss-head,.ss-row,.ss-tabs,.ss-controls) { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
      .ss-studio .ss-head { justify-content:space-between; padding:14px 18px 10px; }
      .ss-studio .ss-nav { padding:0 18px 8px; border-bottom:1px solid var(--border); }
      .ss-studio .ss-main { padding:14px 18px 20px; overflow:auto; flex:1; min-height:0; }
      .ss-studio .ss-feedback { padding:8px 18px 0; color:var(--fg-dim); overflow-wrap:anywhere; }
      .ss-studio .ss-feedback:empty { display:none; }
      .ss-studio .ss-feedback[data-error="true"] { color:var(--danger, var(--warning)); }
      .ss-studio :is(button,input,select,textarea) { min-width:0; border:1px solid var(--border);
        border-radius:6px; color:var(--fg); background:var(--bg-input,var(--bg-elevated)); font:inherit; padding:6px 9px; }
      .ss-studio button { background:var(--bg-elevated); cursor:pointer; }
      .ss-studio button:hover { background:var(--bg-hover); border-color:var(--border-strong); }
      .ss-studio button:disabled { opacity:.55; cursor:default; }
      .ss-studio .ss-primary, .ss-studio [aria-selected="true"], .ss-studio [aria-current="true"] {
        border-color:var(--accent); color:var(--fg-strong); background:var(--bg-hover); }
      .ss-studio label { display:grid; gap:5px; min-width:0; }
      .ss-studio textarea { width:100%; min-height:70px; resize:vertical; }
      .ss-studio :is(.ss-stack,.ss-card,.ss-message) { display:grid; align-content:start; gap:10px; min-width:0; }
      .ss-studio .ss-card { padding:13px; border:1px solid var(--border); border-radius:9px; background:var(--bg-elevated); }
      .ss-studio .ss-form-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
      .ss-studio .ss-columns { display:grid; grid-template-columns:minmax(245px, 2fr) minmax(0, 3fr); gap:14px; align-items:start; }
      .ss-studio .ss-runs { grid-template-columns:minmax(200px, 1fr) minmax(0, 3fr); }
      .ss-studio .ss-run-link { text-align:left; display:grid; gap:5px; overflow-wrap:anywhere; }
      .ss-studio .ss-run-link strong { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
      .ss-studio .ss-badge { display:inline-block; font-size:11px; padding:2px 7px; border-radius:999px;
        border:1px solid var(--border); color:var(--fg-dim); overflow-wrap:anywhere; max-width:100%; }
      .ss-studio [data-ss-status="running"] { color:var(--accent); }
      .ss-studio [data-ss-status="failed"] { color:var(--danger,var(--warning)); }
      .ss-studio .ss-muted { color:var(--fg-dim); overflow-wrap:anywhere; }
      .ss-studio fieldset { border:1px solid var(--border); border-radius:6px; margin:0; min-width:0; }
      .ss-studio .ss-member { display:flex; align-items:center; gap:6px; padding:3px 0; overflow-wrap:anywhere; }
      .ss-studio #ss-models:empty { display:none; }
      .ss-studio #ss-models button { font-size:12px; }
      .ss-studio summary { cursor:pointer; }
      .ss-studio .ss-prose { white-space:pre-wrap; overflow-wrap:anywhere; line-height:1.5; }
      .ss-studio .ss-final { border-inline-start:3px solid var(--accent); }
      .ss-studio .ss-message { padding:10px; border-inline-start:2px solid var(--border-strong,var(--border)); }
      .ss-studio .ss-avatar { display:grid; place-items:center; width:26px; height:26px; flex:none;
        border:1px solid var(--border); border-radius:50%; background:var(--bg); }
      @container ss (max-width:660px) { .ss-studio :is(.ss-columns,.ss-form-grid) { grid-template-columns:minmax(0,1fr); } }
    `;
    document.head.appendChild(style);
  }

  async function request(path, method = 'GET', body, signal) {
    const response = await fetch(path.startsWith('/api/') ? path : '/api/subagents' + path, {
      method, signal, credentials: 'same-origin', cache: 'no-store',
      ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}),
    });
    const data = await response.json();
    if (!response.ok || (data.status && data.status !== 'ok')) {
      const detail = data.detail ?? data.error ?? data.message;
      throw new Error(typeof detail === 'string' ? detail : `请求失败（HTTP ${response.status}）`);
    }
    return data;
  }

  const entityPath = (kind, id) => `/${kind}/${encodeURIComponent(id)}`;
  const runPath = id => entityPath('runs', id);
  const agents = owner => list(owner.overview?.agents);
  const squads = owner => list(owner.overview?.squads);
  const agentName = (owner, id) => agents(owner).find(agent => agentId(agent) === String(id))?.name ?? id;
  const part = (owner, name) => owner.root.querySelector('#ss-' + name);
  const live = owner => session === owner;
  const fieldNode = (form, name) => Array.from(form.querySelectorAll('input,select,textarea')).find(el => el.name === name);
  const value = (form, name) => fieldNode(form, name)?.value.trim() ?? '';
  const memberIds = form => Array.from(form.querySelectorAll('[data-ss-member]')).filter(el => el.checked).map(el => el.value);
  const customCliPresets = owner => owner.overview?.custom_cli_presets ?? DEFAULT_CUSTOM_CLI_PRESETS;
  const validCliBinary = binary => binary && !/\s/.test(binary);
  const cliBinaryError = '请输入命令或路径，且不能包含空白。';

  function parseCliArgs(raw) {
    const args = [];
    let token = '';
    let quote = '';
    let started = false;
    for (let i = 0; i < raw.length; i++) {
      const char = raw[i];
      if (quote) {
        if (char === quote) quote = '';
        else if (quote === '"' && char === '\\' && ['"', '\\'].includes(raw[i + 1])) token += raw[++i];
        else token += char;
      } else if (char === '"' || char === "'") {
        quote = char;
        started = true;
      } else if (/\s/.test(char)) {
        if (started) args.push(token);
        token = '';
        started = false;
      } else {
        token += char;
        started = true;
      }
    }
    if (quote) throw new Error('参数模板中的引号未闭合。');
    if (started) args.push(token);
    return args;
  }

  function formatCliArgs(args) {
    return list(args).map(arg => !arg || /[\s"']/.test(arg)
      ? '"' + arg.replace(/["\\]/g, '\\$&') + '"' : arg).join(' ');
  }

  function feedback(owner, text, error = false) {
    if (!live(owner)) return;
    const node = part(owner, 'feedback');
    node.textContent = text;
    node.dataset.error = String(error);
  }

  function configureAgent(owner, form) {
    const provider = value(form, 'provider');
    const custom = provider === 'custom_cli';
    form.querySelector('#ss-custom-cli').hidden = !custom;
    form.querySelector('#ss-endpoint').hidden = !['openai', 'anthropic', 'llama_cpp'].includes(provider);
    const cli = custom ? undefined : list(owner.cli?.agents).find(item => item.provider === provider);
    const discovered = list(cli?.model_names);
    const accountModels = provider === 'codex_cli' && owner.auth?.signed_in ? list(owner.auth.models) : [];
    const names = new Set([...discovered, cli?.default_model, ...accountModels]
      .map(model => typeof model === 'string' ? model : model?.id ?? model?.name).filter(Boolean));
    form.querySelector('#ss-models').innerHTML = [...names].map(name => button('pick-model', name, name)).join('');
  }

  function configureSquad(owner, form, selected = value(form, 'leader_agent_id')) {
    form.querySelector('#ss-rounds').hidden = value(form, 'coordination_mode') !== 'roundtable_debate';
    const checked = memberIds(form);
    const members = owner.memberOrder = [...new Set([...(owner.memberOrder ?? []), ...checked])].filter(id => checked.includes(id));
    fieldNode(form, 'leader_agent_id').innerHTML = option('', '默认协调模型', selected) + members
      .map(id => option(id, agentName(owner, id), selected)).join('');
  }

  function agentForm(owner) {
    const agent = agents(owner).find(item => agentId(item) === owner.editAgent) ?? {};
    return `<form class="ss-card" data-ss-form="agents" data-ss-value="${e(agentId(agent))}">
      <h3>${owner.editAgent ? '编辑子智能体' : '创建子智能体'}</h3>
      <div class="ss-form-grid">${field('名称', 'name', agent.name, 'required')}${field('角色定位', 'role', agent.role, 'required')}
        ${select('引擎', 'provider', options(PROVIDERS, agent.provider || 'active'))}
        ${field('模型', 'model', agent.model, 'placeholder="留空继承默认模型"')}
      </div>
      <div class="ss-row" id="ss-models" aria-label="可用模型"></div>
      <details id="ss-endpoint" hidden><summary>自定义端点（留空继承全局设置）</summary>
        <div class="ss-form-grid">${field('Base URL', 'base_url', agent.base_url)}
          ${field('API Key', 'api_key', '', 'type="password" autocomplete="off"')}</div>
      </details>
      <fieldset id="ss-custom-cli" class="ss-stack" hidden><legend>自定义 CLI 配置（无 shell 直接执行）</legend>
        <div class="ss-row" id="ss-custom-presets">${list(customCliPresets(owner))
          .map(preset => button('pick-custom-preset', preset.label ?? preset.name ?? preset.id, preset.id)).join('')}</div>
        ${field('命令 / 路径', 'cli_binary', agent.cli_binary, 'placeholder="例如 opencode、gemini 或 /usr/local/bin/my-agent"')}
        <div class="ss-row">${button('probe-custom-cli', '🔍 检测命令')}<div id="ss-custom-probe" class="ss-muted" role="status"></div></div>
        ${field('参数模板', 'cli_args', formatCliArgs(agent.cli_args), 'placeholder="例如 run --model {model}（支持 {prompt} {model} {system} {workdir}）"')}
        <div class="ss-form-grid">
          ${select('输入方式', 'cli_input_mode', options(CLI_INPUT_MODES, agent.cli_input_mode || 'stdin'))}
          ${select('输出解析', 'cli_output_mode', options(CLI_OUTPUT_MODES, agent.cli_output_mode || 'text'))}
        </div>
      </fieldset>
      <div class="ss-form-grid">
        ${select('执行模式', 'execution_mode', options(MODES, agent.execution_mode || 'chat'))}
        ${select('思考强度', 'reasoning_effort', options(EFFORT, agent.reasoning_effort || ''))}
      </div>
      ${field('标签（逗号或空格分隔）', 'tags', list(agent.tags).join(', '))}
      ${area('系统指令', 'system_prompt', agent.system_prompt)}
      <div class="ss-controls">${submit(owner.editAgent ? '保存修改' : '创建子智能体')}
      ${owner.editAgent ? button('edit-agent', '取消编辑') : ''}</div>
    </form>`;
  }

  function squadForm(owner) {
    const squad = squads(owner).find(item => squadId(item) === owner.editSquad) ?? {};
    const members = owner.memberOrder = list(squad.member_agent_ids).map(String);
    return `<form class="ss-card" data-ss-form="squads" data-ss-value="${e(squadId(squad))}">
      <h3>${owner.editSquad ? '编辑小队' : '组建小队'}</h3>
      ${field('队名', 'name', squad.name, 'required')}${area('小队说明', 'description', squad.description)}
      ${select('协作模式', 'coordination_mode', options(COORDINATION, squad.coordination_mode || 'parallel_synthesize'))}
      <div id="ss-rounds" hidden>${select('讨论轮数', 'max_rounds', options({1: '1 轮', 2: '2 轮', 3: '3 轮'}, squad.max_rounds ?? 2))}</div>
      <fieldset><legend>成员</legend>${agents(owner).map(agent => {
        const id = agentId(agent);
        return `<label class="ss-member"><input type="checkbox" data-ss-member value="${e(id)}"
          ${members.includes(id) ? 'checked' : ''}>${e(agent.name)}</label>`;
      }).join('') || empty('请先创建子智能体。')}</fieldset>
      ${select('队长', 'leader_agent_id', option(squad.leader_agent_id || '', '', squad.leader_agent_id || ''))}
      <div class="ss-controls">${submit(owner.editSquad ? '保存修改' : '组建小队')}
      ${owner.editSquad ? button('edit-squad', '取消编辑') : ''}</div></form>`;
  }

  function dispatchForm(kind, id, workspace) {
    const squad = kind === 'squads';
    return `<form class="ss-stack" data-ss-form="dispatch" data-ss-kind="${kind}" data-ss-value="${e(id)}">
      ${area(squad ? '协作目标' : '任务', 'task', '', 'required')}
      ${workspace ? field('工作目录（可选）', 'workdir', '') : ''}
      <div class="ss-controls">${submit(squad ? '▶ 启动小队协作' : '▶ 安排任务')}</div></form>`;
  }

  function membersMarkup(owner, ids, leader) {
    return list(ids).map(id => badge(agentName(owner, id) + (String(id) === String(leader) ? ' · 队长' : ''))).join('');
  }

  function agentCards(owner) {
    return agents(owner).map(agent => {
      const id = agentId(agent);
      return `<article class="ss-card"><h3>${e(agent.name)}</h3>${agent.role ? prose(agent.role) : ''}
        <div class="ss-row">${badge(label(PROVIDERS, agent.provider || 'active'))}${badge(agent.model)}
          ${agent.provider === 'custom_cli' ? badge(agent.cli_binary) : ''}
          ${badge(label(MODES, agent.execution_mode || 'chat'))}${list(agent.tags).map(badge).join('')}</div>
        ${dispatchForm('agents', id, ['workspace_ro', 'workspace_rw'].includes(agent.execution_mode))}
        <div class="ss-controls">${button('edit-agent', '编辑', id)}${button('delete-agent', '删除', id)}</div></article>`;
    }).join('') || empty('还没有子智能体。');
  }

  function squadCards(owner) {
    return squads(owner).map(squad => {
      const id = squadId(squad);
      const members = list(squad.member_agent_ids);
      const workspace = agents(owner).some(agent => members.map(String).includes(agentId(agent))
        && ['workspace_ro', 'workspace_rw'].includes(agent.execution_mode));
      return `<article class="ss-card"><h3>${e(squad.name)}</h3>
        <div class="ss-row">${badge(label(COORDINATION, squad.coordination_mode))}
          ${membersMarkup(owner, members, squad.leader_agent_id)}
          ${squad.leader_agent_id ? '' : badge('队长 · 默认协调模型')}</div>
        ${squad.description ? prose(squad.description) : ''}
        ${dispatchForm('squads', id, workspace)}
        <div class="ss-controls">${button('edit-squad', '编辑', id)}${button('delete-squad', '删除', id)}</div></article>`;
    }).join('') || empty('还没有小队。');
  }

  function proposal(suggestion, key) {
    const data = {...suggestion, ...suggestion[key]};
    if (key === 'agent') {
      data.name ||= data.suggested_name ?? '';
      data.role ||= data.suggested_role ?? '';
      data.system_prompt ||= data.suggested_system_prompt ?? '';
      data.provider ||= data.suggested_provider || 'active';
      data.model ||= data.suggested_model ?? '';
    }
    return data;
  }

  function advisor(owner) {
    const result = owner.recommendation;
    const merges = list(result?.merge_suggestions).map((suggestion, index) => {
      const agent = proposal(suggestion, 'agent');
      return `<article class="ss-card"><h4>${e(agent.name)}</h4>
        <div class="ss-row">${membersMarkup(owner, agent.source_agent_ids)} → ${badge(agent.name)}</div>
        ${prose(agent.role)}<div class="ss-row">${badge(label(PROVIDERS, agent.provider || 'active'))}${badge(agent.model)}</div>
        ${prose(agent.reason ?? agent.rationale)}<div>${button('apply-merge', '✅ 一键合并', index, true)}</div></article>`;
    }).join('');
    const teams = list(result?.squad_suggestions).map((suggestion, index) => {
      const squad = proposal(suggestion, 'squad');
      return `<article class="ss-card"><h4>${e(squad.name)}</h4>
        <div class="ss-row">${badge(label(COORDINATION, squad.coordination_mode))}
          ${membersMarkup(owner, squad.member_agent_ids, squad.leader_agent_id)}
          ${squad.leader_agent_id ? '' : badge('队长 · 默认协调模型')}</div>
        ${prose(squad.reason ?? squad.rationale ?? squad.description)}
        <div>${button('apply-squad', '✅ 一键组建小队', index, true)}</div></article>`;
    }).join('');
    const source = result?.source;
    const sourceLabel = ['model', 'llm', 'ai'].includes(source) ? '模型分析'
      : ['rules', 'rule', 'heuristic', 'fallback', 'rule_based'].includes(source) ? '规则启发式' : source;
    return `<div class="ss-stack"><div>${button('recommend', '✨ 让模型分析现有智能体并推荐合并 / 组队', '', true)}</div>
      ${result ? `<section class="ss-card"><h3>诊断摘要</h3><div>${badge(sourceLabel)}</div>${prose(result.summary)}</section>
      <div class="ss-columns"><section class="ss-stack"><h3>🔀 合并建议</h3>${merges || empty('暂无合并建议。')}</section>
      <section class="ss-stack"><h3>🤝 组队建议</h3>${teams || empty('暂无组队建议。')}</section></div>` : ''}</div>`;
  }

  function messageMarkup(message) {
    const name = message.speaker_name || message.speaker_type || '发言者';
    const tokens = message.usage?.total_tokens ?? message.usage?.total;
    const input = message.usage?.input_tokens ?? message.usage?.prompt_tokens;
    const output = message.usage?.output_tokens ?? message.usage?.completion_tokens;
    const tokenLabel = tokens != null ? `${tokens} Token`
      : input != null || output != null ? `输入 ${input ?? '—'} / 输出 ${output ?? '—'} Token` : '';
    return `<article class="ss-message"><div class="ss-row">
      <span class="ss-avatar" aria-hidden="true">${message.speaker_type === 'user' ? '👤' : '🤖'}</span>
      <strong>${e(name)}</strong>${badge(message.speaker_role)}
      ${message.recipient_name ? badge('→ ' + message.recipient_name) : ''}
    </div><div class="ss-row">${badge(label(PROVIDERS, message.provider))}${badge(message.model)}
      ${badge(message.elapsed_ms == null ? '' : `${message.elapsed_ms} ms`)}${badge(tokenLabel)}</div>
      ${prose(message.content)}
      ${message.thinking ? `<details data-ss-thinking="${e(message.seq)}"><summary>思考过程</summary>${prose(message.thinking)}</details>` : ''}
    </article>`;
  }

  function timeline(messages) {
    const groups = [];
    for (const message of [...messages].sort((a, b) => a.seq - b.seq)) {
      const phase = label(PHASE, message.phase);
      const round = Number(message.round_no);
      const heading = phase === '最终汇总' ? phase
        : [round > 0 ? `第 ${round} 轮` : '', phase].filter(Boolean).join(' · ') || '任务互动';
      if (groups.at(-1)?.heading !== heading) groups.push({heading, messages: []});
      groups.at(-1).messages.push(message);
    }
    return groups.map(group => `<section class="ss-card"><h4>${e(group.heading)}</h4>
      ${group.messages.map(messageMarkup).join('')}</section>`).join('') || empty('正在等待互动记录。');
  }

  function formatTime(value) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return new Date(value * 1000).toLocaleString('zh-CN', {hour12: false});
    }
    return value ?? '';
  }

  function byAgent(groups) {
    return groups.map(group => `<section class="ss-card">
      <div class="ss-row"><h4>${e(group.speaker_name || group.name || group.agent_id)}</h4>
        ${badge(group.speaker_role || group.role)}${badge(label(PROVIDERS, group.provider))}${badge(group.model)}</div>
      ${[...list(group.messages)].sort((a, b) => a.seq - b.seq).map(messageMarkup).join('') || empty('暂无产出。')}
    </section>`).join('') || empty('暂无按智能体归类的产出。');
  }

  function runList(owner) {
    return [...owner.runs.values()].map(run => {
      const id = runIdOf(run);
      return `<button type="button" class="ss-run-link" data-ss-action="view-run" data-ss-value="${e(id)}"
        aria-current="${id === owner.runId}"><strong>${run.kind === 'squad' ? '👥' : '🤖'} ${e(run.task || run.target_name)}</strong>
        <span class="ss-row">${statusBadge(run.status)} <time>${e(formatTime(run.started_at || run.finished_at))}</time></span></button>`;
    }).join('') || empty('还没有运行记录。');
  }

  function runDetail(owner) {
    if (!owner.runId) return empty('选择一条运行记录查看详情。');
    const detail = owner.detail;
    const run = detail?.run ?? owner.runs.get(owner.runId);
    if (!run) return owner.runError
      ? `<div class="ss-stack">${empty('暂时无法加载运行详情。')}${button('refresh-run', '重试')}</div>`
      : empty('正在载入运行详情…');
    return `<section class="ss-card"><div class="ss-row"><h3>${e(run.target_name)}</h3>${statusBadge(run.status)}</div>
      ${prose(run.task)}${run.error ? prose(run.error) : ''}
      <div class="ss-controls">${['running', 'queued', 'pending'].includes(run.status) ? button('cancel-run', '⏹ 停止') : ''}
        ${button('refresh-run', '刷新')}</div></section>
      ${run.final_output ? `<section class="ss-card ss-final"><h3>最终汇总结论</h3>${prose(run.final_output)}</section>` : ''}
      ${choices(VIEWS, owner.view, 'view-mode', '产出呈现视角')}
      <div role="tabpanel" aria-label="${VIEWS[owner.view]}" class="ss-stack">${!detail ? empty('正在载入互动记录…')
        : owner.view === 'transcript' ? timeline(list(detail.messages)) : byAgent(list(detail.by_agent))}</div>`;
  }

  // 轮询时只更新发生变化的区域，并保留已展开的思考过程。
  function paintRuns(owner) {
    if (owner.tab !== 'runs') return;
    for (const [name, markup] of [['run-list', runList(owner)], ['run-detail', runDetail(owner)]]) {
      const node = part(owner, name);
      if (owner.markup[name] === markup) continue;
      const opened = new Set(Array.from(node.querySelectorAll('[data-ss-thinking]'))
        .filter(item => item.open).map(item => item.dataset.ssThinking));
      const active = document.activeElement;
      const action = active?.dataset.ssAction;
      const selected = active?.dataset.ssValue;
      const hadFocus = node.contains?.(active);
      node.innerHTML = markup;
      for (const item of node.querySelectorAll('[data-ss-thinking]')) item.open = opened.has(item.dataset.ssThinking);
      if (hadFocus && action) Array.from(node.querySelectorAll('[data-ss-action]'))
        .find(item => item.dataset.ssAction === action && item.dataset.ssValue === selected)?.focus();
      owner.markup[name] = markup;
    }
  }

  function paint(owner) {
    part(owner, 'nav').innerHTML = choices(TABS, owner.tab, 'tab', '子智能体与小队');
    const main = part(owner, 'main');
    main.setAttribute('aria-label', TABS[owner.tab]);
    if (owner.tab === 'agents' || owner.tab === 'squads') {
      const isAgents = owner.tab === 'agents';
      main.innerHTML = `<div class="ss-columns"><div>${isAgents ? agentForm(owner) : squadForm(owner)}</div>
        <section class="ss-stack"><h3>${isAgents ? '我的子智能体' : '已组建的小队'}</h3>
        ${isAgents ? agentCards(owner) : squadCards(owner)}</section></div>`;
      const form = main.querySelector('form');
      if (isAgents) configureAgent(owner, form);
      else configureSquad(owner, form);
    } else if (owner.tab === 'advisor') {
      main.innerHTML = advisor(owner);
    } else {
      main.innerHTML = '<div class="ss-columns ss-runs"><aside class="ss-stack"><h3>运行记录</h3><div id="ss-run-list" class="ss-stack"></div></aside><section id="ss-run-detail" class="ss-stack"></section></div>';
      owner.markup = {};
      paintRuns(owner);
    }
  }

  function stopPolling(owner) {
    clearTimeout(owner.timer);
    owner.timer = null;
  }

  function schedulePoll(owner) {
    stopPolling(owner);
    if (!live(owner) || owner.suspended || owner.tab !== 'runs' || !owner.runId) return;
    const run = owner.detail?.run ?? owner.runs.get(owner.runId);
    if (['running', 'queued', 'pending'].includes(run?.status)) {
      owner.timer = setTimeout(() => loadRun(owner), 2000);
    }
  }

  async function loadRun(owner) {
    stopPolling(owner);
    if (!live(owner) || owner.suspended || owner.tab !== 'runs' || !owner.runId) return;
    owner.runRequest?.abort();
    const controller = owner.runRequest = new AbortController();
    const current = () => live(owner) && owner.runRequest === controller && !controller.signal.aborted;
    try {
      const detail = await request(runPath(owner.runId), 'GET', undefined, controller.signal);
      if (!current()) return;
      owner.detail = detail;
      if (detail.run) owner.runs.set(runIdOf(detail.run), detail.run);
      if (owner.runError) feedback(owner, '');
      owner.runError = false;
      paintRuns(owner);
    } catch (error) {
      if (!current()) return;
      owner.runError = true;
      feedback(owner, error.message, true);
      paintRuns(owner);
    } finally {
      if (current()) schedulePoll(owner);
    }
  }

  async function loadOverview(owner) {
    owner.overviewRequest?.abort();
    const controller = owner.overviewRequest = new AbortController();
    const data = await request('/overview', 'GET', undefined, controller.signal);
    if (!live(owner) || controller.signal.aborted) return;
    owner.overview = data;
    const selected = owner.detail?.run ?? owner.runs.get(owner.runId);
    owner.runs = new Map(list(data.runs).map(run => [runIdOf(run), run]));
    if (selected && (owner.detail || !owner.runs.has(runIdOf(selected)))) owner.runs.set(runIdOf(selected), selected);
    if (owner.tab === 'runs') paintRuns(owner);
    else paint(owner);
  }

  async function refresh() {
    const owner = session;
    if (!owner) return;
    try {
      const overview = loadOverview(owner);
      await Promise.all([overview, owner.runId ? loadRunIfSelected(owner) : overview.then(() => loadRunIfSelected(owner))]);
    } catch (error) {
      if (error.name !== 'AbortError') feedback(owner, error.message, true);
    }
  }

  function loadRunIfSelected(owner) {
    if (!live(owner) || owner.tab !== 'runs') return;
    if (!owner.runId) {
      owner.runId = owner.runs.keys().next().value ?? '';
      paintRuns(owner);
    }
    return loadRun(owner);
  }

  function setTab(owner, tab, runId = owner.runId) {
    if (owner.tab !== tab || owner.runId !== runId) {
      stopPolling(owner);
      owner.runRequest?.abort();
    }
    if (owner.runId !== runId) {
      owner.detail = null;
      owner.runError = false;
    }
    owner.runId = runId;
    owner.tab = tab;
    paint(owner);
    return loadRunIfSelected(owner);
  }

  const agentSettings = agent => ({
    name: agent.name ?? '', role: agent.role ?? '', system_prompt: agent.system_prompt ?? '',
    provider: agent.provider || 'active', model: agent.model ?? '', reasoning_effort: agent.reasoning_effort ?? '',
    execution_mode: agent.execution_mode || 'chat', tags: list(agent.tags),
  });
  const squadSettings = squad => ({
    name: squad.name ?? '', description: squad.description ?? '',
    coordination_mode: squad.coordination_mode || 'parallel_synthesize',
    member_agent_ids: list(squad.member_agent_ids), leader_agent_id: squad.leader_agent_id ?? '',
    max_rounds: Number(squad.max_rounds ?? 2),
  });

  async function mutate(owner, control, work) {
    if (owner.busy) return;
    owner.busy = true;
    if (control) control.disabled = true;
    feedback(owner, '');
    try {
      await work();
    } catch (error) {
      feedback(owner, error.message, true);
    } finally {
      owner.busy = false;
      if (control) control.disabled = false;
    }
  }

  async function submitForm(owner, form, control) {
    const {ssForm: kind, ssKind, ssValue: id} = form.dataset;
    if (kind === 'dispatch') {
      const task = value(form, 'task');
      if (!task) return feedback(owner, '请输入任务内容。', true);
      return mutate(owner, control, async () => {
        const {run} = await request(entityPath(ssKind, id) + '/run', 'POST', {task, workdir: value(form, 'workdir')});
        if (!live(owner)) return;
        const runId = runIdOf(run);
        if (!runId) throw new Error('未收到运行编号，请刷新后查看运行记录。');
        owner.runs = new Map([[runId, run], ...owner.runs]);
        await setTab(owner, 'runs', runId);
      });
    }
    const name = value(form, 'name');
    if (!name) return feedback(owner, '请输入名称。', true);
    let body;
    if (kind === 'agents') {
      body = agentSettings(Object.fromEntries(['name', 'role', 'system_prompt', 'provider', 'model', 'reasoning_effort', 'execution_mode']
        .map(key => [key, value(form, key)])));
      body.tags = value(form, 'tags').split(/[\s,，]+/).filter(Boolean);
      if (body.provider === 'custom_cli') {
        const binary = value(form, 'cli_binary');
        if (!validCliBinary(binary)) return feedback(owner, cliBinaryError, true);
        try {
          body.cli_args = parseCliArgs(value(form, 'cli_args'));
        } catch (error) {
          return feedback(owner, error.message, true);
        }
        body.cli_binary = binary;
        body.cli_input_mode = value(form, 'cli_input_mode');
        body.cli_output_mode = value(form, 'cli_output_mode');
      }
      if (['openai', 'anthropic', 'llama_cpp'].includes(body.provider)) {
        body.base_url = value(form, 'base_url');
        const key = value(form, 'api_key');
        if (key) body.api_key = key;
      }
    } else {
      body = squadSettings({name, description: value(form, 'description'), coordination_mode: value(form, 'coordination_mode'),
        max_rounds: value(form, 'max_rounds'), member_agent_ids: owner.memberOrder, leader_agent_id: value(form, 'leader_agent_id')});
      if (!body.member_agent_ids.length) return feedback(owner, '请至少选择一名成员。', true);
    }
    return mutate(owner, control, async () => {
      await request(id ? entityPath(kind, id) : '/' + kind, id ? 'PUT' : 'POST', body);
      if (!live(owner)) return;
      if (kind === 'agents') owner.editAgent = '';
      else owner.editSquad = '';
      feedback(owner, '已保存。');
      await loadOverview(owner);
    });
  }

  async function applySuggestion(owner, control, action, index) {
    const merge = action === 'apply-merge';
    const key = merge ? 'merge_suggestions' : 'squad_suggestions';
    const result = owner.recommendation;
    const suggestion = result?.[key]?.[index];
    if (!suggestion) return;
    const data = proposal(suggestion, merge ? 'agent' : 'squad');
    const body = merge ? {...agentSettings(data), source_agent_ids: list(data.source_agent_ids)} : squadSettings(data);
    await mutate(owner, control, async () => {
      await request('/' + action, 'POST', body);
      if (!live(owner)) return;
      result[key].splice(index, 1);
      if (owner.tab === 'advisor') paint(owner);
      feedback(owner, merge ? '已合并子智能体。' : '已组建小队。');
      await loadOverview(owner);
    });
  }

  function pickCustomPreset(owner, form, id) {
    const preset = list(customCliPresets(owner)).find(item => item.id === id);
    if (!preset) return;
    fieldNode(form, 'cli_binary').value = preset.cli_binary;
    fieldNode(form, 'cli_args').value = formatCliArgs(preset.cli_args);
    fieldNode(form, 'cli_input_mode').value = preset.cli_input_mode;
    fieldNode(form, 'cli_output_mode').value = preset.cli_output_mode;
    form.querySelector('#ss-custom-probe').textContent = '';
  }

  async function probeCustomCli(owner, form, control) {
    if (control.disabled) return;
    const binary = value(form, 'cli_binary');
    const output = form.querySelector('#ss-custom-probe');
    if (!validCliBinary(binary)) {
      output.textContent = cliBinaryError;
      return;
    }
    const pending = '正在检测命令…';
    output.textContent = pending;
    control.disabled = true;
    const current = () => live(owner) && part(owner, 'custom-probe') === output
      && output.textContent === pending && value(form, 'cli_binary') === binary;
    try {
      const response = await request('/probe-custom-cli', 'POST', {cli_binary: binary});
      const {found, installed, path, version, message} = response.probe ?? response;
      if (current()) output.textContent = (found ?? installed)
        ? `已找到：${path || binary}${version ? '（' + version + '）' : ''}`
        : `未找到：${message || binary}`;
    } catch (error) {
      if (current()) output.textContent = `检测失败：${error.message}`;
    } finally {
      control.disabled = false;
    }
  }

  function handleClick(owner, event) {
    const control = event.target.closest('[data-ss-action]');
    if (!control) return;
    const {ssAction: action, ssValue: id} = control.dataset;
    switch (action) {
      case 'close': return close();
      case 'refresh': return refresh();
      case 'tab':
        feedback(owner, '');
        return setTab(owner, id);
      case 'view-run':
        feedback(owner, '');
        return setTab(owner, 'runs', id);
      case 'view-mode':
        owner.view = id;
        return paintRuns(owner);
      case 'refresh-run': return loadRun(owner);
      case 'pick-model':
        fieldNode(control.closest('form'), 'model').value = id;
        return;
      case 'pick-custom-preset': return pickCustomPreset(owner, control.closest('form'), id);
      case 'probe-custom-cli': return probeCustomCli(owner, control.closest('form'), control);
      case 'edit-agent':
      case 'edit-squad':
        if (action === 'edit-agent') owner.editAgent = id;
        else owner.editSquad = id;
        return paint(owner);
      case 'delete-agent':
      case 'delete-squad': {
        const isAgent = action === 'delete-agent';
        if (owner.busy || !window.confirm(isAgent ? '删除此子智能体？' : '删除此小队？')) return;
        return mutate(owner, control, async () => {
          await request(entityPath(isAgent ? 'agents' : 'squads', id), 'DELETE');
          if (!live(owner)) return;
          if (isAgent && owner.editAgent === id) owner.editAgent = '';
          if (!isAgent && owner.editSquad === id) owner.editSquad = '';
          feedback(owner, '已删除。');
          await loadOverview(owner);
        });
      }
      case 'recommend':
        return mutate(owner, control, async () => {
          const response = await request('/recommend-organization', 'POST');
          if (!live(owner)) return;
          owner.recommendation = response.recommendation;
          if (owner.tab === 'advisor') paint(owner);
        });
      case 'apply-merge':
      case 'apply-squad':
        return applySuggestion(owner, control, action, Number(id));
      case 'cancel-run': {
        const runId = owner.runId;
        return mutate(owner, control, async () => {
          const {run} = await request(runPath(runId) + '/cancel', 'POST');
          if (!live(owner)) return;
          if (run) owner.runs.set(runId, run);
          if (owner.runId !== runId) return paintRuns(owner);
          if (run) owner.detail = {...owner.detail, run};
          paintRuns(owner);
          return loadRun(owner);
        });
      }
    }
  }

  function renderBody(owner) {
    const root = owner.root = document.createElement('div');
    root.className = 'ss-studio';
    root.innerHTML = `<header class="ss-head"><h2 id="ss-title">${TITLE}</h2><div class="ss-controls">
      ${button('refresh', '刷新')}${button('close', '关闭')}</div></header>
      <nav class="ss-nav" id="ss-nav"></nav><div id="ss-feedback" class="ss-feedback" role="status"></div>
      <div class="ss-main" id="ss-main" role="tabpanel"></div>`;
    root.addEventListener('click', event => handleClick(owner, event));
    root.addEventListener('input', event => {
      if (event.target.name === 'cli_binary') event.target.closest('form').querySelector('#ss-custom-probe').textContent = '';
    });
    root.addEventListener('submit', event => {
      const form = event.target.closest('[data-ss-form]');
      if (!form) return;
      event.preventDefault();
      return submitForm(owner, form, event.submitter ?? form.querySelector('button'));
    });
    root.addEventListener('change', event => {
      const form = event.target.closest('[data-ss-form]');
      if (form?.dataset.ssForm === 'agents' && event.target.name === 'provider') configureAgent(owner, form);
      if (form?.dataset.ssForm === 'squads' && (event.target.name === 'coordination_mode' || 'ssMember' in event.target.dataset)) {
        configureSquad(owner, form);
      }
    });
    paint(owner);
    return root;
  }

  function suspend(owner) {
    owner.suspended = true;
    stopPolling(owner);
    owner.runRequest?.abort();
  }

  function dispose(owner) {
    if (!live(owner)) return;
    session = null;
    suspend(owner);
    owner.overviewRequest?.abort();
    owner.discovery.abort();
    owner.dialog?.remove();
  }

  function close() {
    const owner = session;
    if (!owner) return;
    if (owner.embedded && typeof owner.host.closeStudio === 'function') owner.host.closeStudio(ID);
    else if (owner.embedded && typeof owner.host.close === 'function') owner.host.close(ID);
    else if (owner.dialog?.open) owner.dialog.close();
    dispose(owner);
  }

  async function discover(owner, slot, path) {
    try {
      const data = await request(path, 'GET', undefined, owner.discovery.signal);
      if (!live(owner)) return;
      owner[slot] = data;
      if (owner.tab === 'agents') configureAgent(owner, part(owner, 'main').querySelector('form'));
    } catch {
      // 模型发现失败时仍可手动输入模型名。
    }
  }

  async function open({tab, runId} = {}) {
    const selectedTab = Object.hasOwn(TABS, tab) ? tab : runId ? 'runs' : '';
    const selectedRun = runId == null ? undefined : String(runId);
    if (session) {
      const owner = session;
      if (owner.suspended) owner.host?.resume?.(ID, {tab: selectedTab, runId: selectedRun});
      else if (selectedTab || selectedRun) await setTab(owner, selectedTab || owner.tab, selectedRun ?? owner.runId);
      return owner.initial;
    }
    installStyles();
    const host = window.StudioHost;
    const owner = session = {
      host, tab: selectedTab || 'agents', runId: selectedRun ?? '', view: 'transcript',
      runs: new Map(), markup: {}, discovery: new AbortController(),
    };
    const lifecycle = {
      id: ID, title: TITLE, renderBody: () => owner.root ?? renderBody(owner),
      onClose: () => dispose(owner), onSuspend: () => suspend(owner),
      onResume: (options = {}) => {
        owner.suspended = false;
        if (options.tab || options.runId) return setTab(owner, options.tab || owner.tab, options.runId ?? owner.runId);
        return loadRunIfSelected(owner);
      },
    };
    if (typeof host?.open === 'function') {
      owner.embedded = host.open(lifecycle) !== false;
    } else if (host?.canEmbed?.() && typeof host.mount === 'function') {
      owner.embedded = host.mount(lifecycle.renderBody(), lifecycle);
    }
    if (!owner.embedded) {
      const dialog = owner.dialog = document.createElement('dialog');
      dialog.id = 'subagent-squad-modal';
      dialog.setAttribute('aria-labelledby', 'ss-title');
      dialog.appendChild(lifecycle.renderBody());
      dialog.addEventListener('cancel', event => {
        event.preventDefault();
        if (live(owner)) close();
      });
      dialog.addEventListener('close', lifecycle.onClose);
      document.body.appendChild(dialog);
      dialog.showModal();
    }
    lifecycle.renderBody();
    const overview = loadOverview(owner).catch(error => {
      if (error.name !== 'AbortError') feedback(owner, error.message, true);
    });
    owner.initial = Promise.all([
      overview,
      discover(owner, 'cli', '/api/cli-agents/status'),
      discover(owner, 'auth', '/api/auth/openai/status'),
      owner.runId ? loadRunIfSelected(owner) : overview.then(() => live(owner) && loadRunIfSelected(owner)),
    ]);
    await owner.initial;
  }

  function mountPill() {
    const tabbar = document.getElementById('tabbar');
    // 无顶栏壳层通过总控和工作台切换器进入小队。
    if (!tabbar || document.getElementById('shell-subagents-pill')) return;
    installStyles();
    const pill = document.createElement('button');
    pill.id = 'shell-subagents-pill';
    pill.type = 'button';
    pill.textContent = '👥 智能体小队';
    pill.addEventListener('click', () => open());
    const anchor = tabbar.querySelector('#shell-superagent-pill');
    tabbar.insertBefore(pill, anchor ? anchor.nextSibling : tabbar.querySelector('#act-chat'));
  }

  window.SubagentSquadStudio = {open, close, refresh, getState: () => ({
    open: Boolean(session), tab: session?.tab ?? 'agents', runId: session?.runId ?? '',
    view: session?.view ?? 'transcript', overview: session?.overview, detail: session?.detail,
    recommendation: session?.recommendation,
  })};
  window.RAShellRegistry?.registerStudio?.({
    id: 'subagent-squads',
    studioId: ID,
    title: TITLE,
    navId: '',
    popoverId: 'subagent-squads',
    popoverLabel: '👥 子智能体与小队',
    popoverGroup: 'agents',
    commandId: 'subagent-squads',
    commandTitle: '打开子智能体与小队',
    commandKeywords: 'subagent squad transcript 子智能体 小队 合并 组队 互动',
    order: 62,
    open,
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountPill, {once: true});
  else mountPill();
})();
