(() => {
  'use strict';

  const TRIGGER_ID = 'shell-cmdk-trigger';
  const DIALOG_ID = 'ra-cmdk-dialog';
  const LIST_ID = 'ra-cmdk-results';
  const STYLES_ID = 'ra-cmdk-styles';
  const MODALS = 'dialog[open], .mp-bg.open, .settings-bg.open, .onboarding-bg.open, .profile-modal-bg.open, #appearance-studio, [aria-modal="true"]';
  const userAgent = window.navigator.userAgent;
  const isMac = /Macintosh|Mac OS X/.test(userAgent) && !/iPhone|iPad|iPod/.test(userAgent);
  const shortcut = key => isMac ? '⌘' + key : 'Ctrl ' + key;
  const el = id => document.getElementById(id);
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const searchIcon = '<svg class="ra-cmdk-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.2"/>' +
    '<path d="m15.4 15.4 4.2 4.2"/></svg>';

  const activate = name => window.setActivity?.(name);
  const research = name => window.ResearchShell?.open?.(name);
  const openAppearance = () => {
    if (window.Appearance?.openStudio) return window.Appearance.openStudio();
    el('btn-appearance')?.click();
  };
  function afterClosingSettings(openTarget) {
    if (document.querySelector('.settings-bg.open')) window.closeSettings?.();
    return openTarget();
  }

  const GROUPS = {
    navigation: '导航', actions: '快捷操作', scenarios: '科研与办公场景', projectSwitch: '项目快速切换', projects: '课题', papers: '论文库',
  };
  const PROJECT_PHASES = [
    {id: 'overview', label: '概览与计划'}, {id: 'reading', label: '资料与精读'},
    {id: 'ideas', label: '构思与推演'}, {id: 'experiments', label: '代码与执行'},
    {id: 'writing', label: '创作与交付'}, {id: 'reports', label: '汇报与演示'},
  ];
  const COMMANDS = [
    ['navigation', 'home', '今天', 'home today dashboard 首页 jintian jt', () => activate('home')],
    ['navigation', 'projects', '课题与关注方向', 'projects topics directions 项目 keti guanzhufangxiang kt', () => activate('projects')],
    ['navigation', 'discovery', '每日发现', 'daily discovery explore 发现 meirifaxian mrfx', () => research('discovery')],
    ['navigation', 'reading', '阅读工作台', 'read reading workbench yuedu yuedugongzuotai yd', () => research('reading')],
    ['navigation', 'papers', '论文库与笔记', 'papers library notes 文献 lunwenku biji lwk', () => window.Papers?.openPanel?.()],
    ['navigation', 'files', '文件索引', 'files index local documents wenjiansuoyin wjsy', () => activate('files')],
    ['navigation', 'ideas', '构思工作台', 'ideas ideation brainstorm gousi gs', () => research('ideas')],
    ['navigation', 'workflows', '研究执行 · 工作流画布', 'workflows canvas execution experiments yanjiuzhixing gongzuoliu gzl', () => activate('workflows')],
    ['navigation', 'reports', '汇报 · 日报与周报', 'reports daily weekly huibao ribao zhoubao hb', () => research('reports')],
    ['navigation', 'tasks', '代办与面板', 'tasks todo reminders 待办 daiban mianban db', () => research('tasks')],
    ['navigation', 'chat', '科研对话', 'chat conversation research keyanduihua kydh', () => activate('chat')],
    ['navigation', 'history', '对话历史', 'history sessions duihualishi lishi dhls', () => activate('history')],
    ['navigation', 'skills', '技能工具', 'skills tools jinenggongju jn', () => activate('skills')],
    ['actions', 'local-chat-skills', '在对话中使用本机技能', 'local skills 本机技能 对话 slash',
      () => afterClosingSettings(() => window.AssetStudio?.open?.({tab:'catalog', filter:'enabled'})),
      undefined, () => typeof window.AssetStudio?.open === 'function'],
    ['actions', 'run-clawsgo-skill', '运行 ClawsGO 技能', 'clawsgo 本地运行 技能回归',
      () => afterClosingSettings(() => window.AssetStudio?.open?.({tab:'clawsgo'})),
      undefined, () => Boolean(window.ClawsgoSkills && window.AssetStudio?.open)],
    ['navigation', 'monitor', '运行监控', 'monitor runtime health yunxingjiankong yxjk', () => window.openMonitor?.()],
    ['navigation', 'settings', '系统设置', 'settings preferences configuration xitongshezhi shezhi sz', () => window.openSettings?.()],
    ['actions', 'new-session', '新建科研对话', 'new chat session 新建会话 xinjianhuihua xinjianduihua xjdh', () => window.createNewSession?.(), 'N'],
    ['actions', 'free-exploration', '自由探索', 'exploration research free 独立探索', () => window.Chat?.openExploration?.(),
      undefined, () => typeof window.Chat?.openExploration === 'function'],
    ['actions', 'brainstorm', '思维风暴', 'brainstorm mind map 自由风暴', () => window.BrainstormStudio?.open?.(),
      undefined, () => typeof window.BrainstormStudio?.open === 'function' && window.FeatureModules?.isEnabled?.('brainstorm_mindmap') !== false],
    ['actions', 'open-local-workspace', '打开文件夹', 'open folder workspace cwd 本地目录 工作区 wenjianjia',
      () => afterClosingSettings(() => window.ProjectContext?.openNewProject?.({mode: 'open'})), undefined,
      () => typeof window.ProjectContext?.openNewProject === 'function'],
    ['actions', 'copilot', '打开 / 收起右侧 AI 副驾驶', 'copilot drawer assistant toggle fujiashi fjs', () => window.CopilotDrawer?.toggle?.(), 'L'],
    ['actions', 'agent-studio', '打开多智能体协同工坊', 'agent hub studio collaboration 多Agent 协作 duozhinengti xietong gf', () => window.AgentHub?.openStudio?.()],
    ['actions', 'analytics', '查看用量与模型偏好分析', 'usage analytics model preferences yongliang fenxi yl', () => window.AgentHub?.openAnalytics?.()],
    ['actions', 'budget-relay', '打开 Token 预算与模型接力控制台', 'token budget model relay yusuan jieli ys', () => window.BudgetRelayUI?.openStudio?.()],
    ['actions', 'appearance', '打开配色与按钮风格工作室', 'appearance colors style palette peise waiguan ps', openAppearance],
    ['actions', 'theme', '切换白天 / 黑夜主题', 'theme day night light dark qiehuanzhuti zhuti zt', () => window.cycleTheme?.()],
    ['actions', 'cursor', '一键切换 Cursor 温和默认配色', 'cursor default preset color 默认主题 cursor_default morenpeise mrps', () => {
      if (window.Appearance?.applyAppearance) {
        return window.Appearance.applyAppearance({color_style: 'cursor_default'});
      }
      return openAppearance();
    }],
    ['actions', 'code-workbench', '打开多 Agent 代码与实验工作台', 'code workbench diff terminal cli agent 代码 实验 工作台 dm', () => window.CodeWorkbench?.open?.()],
    ['actions', 'gpu-cluster', '打开实验室 GPU 算力与防封号面板', 'gpu cluster antiban ssh vram training logs 算力 显卡 防封号 xk', () => window.GpuClusterPanel?.open?.()],
    ['actions', 'paper-studio', '打开论文精修与审稿红队工作台', 'paper studio latex overleaf redteam rebuttal writing 论文 精修 审稿 写作 lw', () => window.PaperStudio?.open?.()],
    ['actions', 'paper-figure', '打开论文配图顾问与出版级出图', 'paper figure chart plot svg pdf matplotlib latex 配图 图表 可视化 出图 pt', () => window.PaperFigureStudio?.open?.()],
    ['actions', 'token-efficiency', '打开 Token 使用效率分析面板', 'token efficiency waste adoption cache rate 效率 浪费 采纳 xl', () => window.TokenEfficiencyPanel?.open?.()],
    ['actions', 'multi-option', '打开多方案生成与对比选择工作台', 'multi option proposal compare synthesize choice 多方案 方案 对比 选择 融合 df', () => window.MultiOptionStudio?.open?.()],
    ['actions', 'workspace-harness', '打开领域自进化与界面重构工作室', 'workspace harness domain evolution adaptive ui self evolve redlines 领域 自进化 界面 重构 红线 jh', () => window.WorkspaceHarness?.openStudio?.()],
    ['actions', 'superagent', '打开 SuperAgent 总控与审批收件箱', 'superagent router worker watchdog approval inbox 总控 审批 收件箱 sa', () => window.SuperAgentConsole?.open?.()],
    ['actions', 'subagent-squads', '打开子智能体与小队', 'subagent squad transcript 子智能体 小队 合并 组队 互动',
      () => afterClosingSettings(() => window.SubagentSquadStudio?.open?.()), undefined, () => typeof window.SubagentSquadStudio?.open === 'function'],
    ['actions', 'quota-command', '打开额度管理中心（多模型配额调度总控）', 'quota drain flush pool minimax codex gemini antigravity 额度 额度管理中心 配额 调度 清仓 探索 算力 pq qc',
      () => afterClosingSettings(() => window.QuotaCommandCenter?.open?.()), undefined, () => typeof window.QuotaCommandCenter?.open === 'function'],
    ['actions', 'quota-schedules', '打开自定义定时任务管理', 'schedule cron timer recurring 定时 定时任务 周期 计划任务 ds',
      () => afterClosingSettings(() => window.QuotaCommandCenter?.open?.({initialTab: 'schedules'})), undefined, () => typeof window.QuotaCommandCenter?.open === 'function'],
    ['actions', 'quick-guide', '打开使用指南与功能地图', 'guide help quickstart 指南 帮助 新手 上手 教程 zn bz',
      () => afterClosingSettings(() => window.QuickGuide?.open?.()), undefined, () => typeof window.QuickGuide?.open === 'function'],
    ['actions', 'report-github-issue', '向开发者反馈问题 / 提交 GitHub Issue', 'github issue bug feedback feature 反馈 报错 建议 开发者 提issue fk',
      () => afterClosingSettings(() => window.GitHubIssueReporter?.open?.()), undefined, () => typeof window.GitHubIssueReporter?.open === 'function'],
    ['actions', 'format-templates', '📄 输出模板中心（简报 / 周报 / 汇报 / 解读 / Issue）', 'format templates 输出 格式化 模板 简报 日报 周报 汇报 文档 论文 issue', () => afterClosingSettings(() => window.FormatTemplates?.open?.()), undefined, () => typeof window.FormatTemplates?.open === 'function'],
    ['actions', 'rerun-onboarding', '重新运行首次配置向导（模型与导入论文）', 'onboarding setup wizard import pdf 配置 导入 首次 向导 pz dr',
      () => afterClosingSettings(() => window.openOnboarding?.()), undefined,
      () => typeof window.openOnboarding === 'function' && Boolean(el('onboarding-modal'))],
    ['actions', 'toggle-workspace-overview', '打开 / 收起右侧预览栏', 'workspace overview right inspector sidebar preview 右侧 预览 工作区 面板 概览',
      () => afterClosingSettings(() => window.WorkspaceOverview?.toggle?.()), '.',
      () => typeof window.WorkspaceOverview?.toggle === 'function'],
    ['actions', 'open-inspector-deliverables', '打开右侧产物与文档预览', 'deliverables preview markdown report audit 产物 预览 报告 审计 文档',
      () => afterClosingSettings(() => {
        window.WorkspaceOverview?.toggle?.(true);
        window.DshInspector?.setTab?.('deliverables');
      }), undefined,
      () => typeof window.DshInspector?.setTab === 'function'],
    ['actions', 'open-inspector-workbench', '打开右侧科研与办公工作台', 'workbench studios tools 工作台 快捷 科研 办公',
      () => afterClosingSettings(() => {
        window.WorkspaceOverview?.toggle?.(true);
        window.DshInspector?.setTab?.('workbench');
      }), undefined,
      () => typeof window.DshInspector?.setTab === 'function'],
    ['actions', 'export-session-docx', '导出当前对话为 Word 文档 (.docx)', 'export word docx office report 导出 文档 方案 报告',
      () => afterClosingSettings(() => window.DshInspector?.exportSessionAs?.(window.Chat?.currentSessionId, 'docx')), undefined,
      () => typeof window.DshInspector?.exportSessionAs === 'function' && Boolean(window.Chat?.currentSessionId)],
    ['actions', 'export-session-latex', '导出当前对话为 LaTeX 论文稿 (.tex)', 'export latex tex paper academic 导出 论文 学术',
      () => afterClosingSettings(() => window.DshInspector?.exportSessionAs?.(window.Chat?.currentSessionId, 'tex')), undefined,
      () => typeof window.DshInspector?.exportSessionAs === 'function' && Boolean(window.Chat?.currentSessionId)],
    ['actions', 'export-session-pptx', '导出当前对话为学术汇报 PPT (.pptx)', 'export ppt pptx slides deck presentation 导出 汇报 组会 答辩 演示',
      () => afterClosingSettings(() => window.DshInspector?.exportSessionAs?.(window.Chat?.currentSessionId, 'pptx')), undefined,
      () => typeof window.DshInspector?.exportSessionAs === 'function' && Boolean(window.Chat?.currentSessionId)],
  ].map(([group, id, title, keywords, run, key, available]) => ({group, id, title, keywords, run, key, available}));

  function availableCommands() {
    const merged = COMMANDS.filter(command => !command.available || command.available());
    if (typeof window.DshScenarios?.getScenarios === 'function' &&
        typeof window.DshScenarios?.applyScenario === 'function') {
      for (const s of window.DshScenarios.getScenarios('all') || []) {
        if (!s?.id || !s?.title) continue;
        merged.push({
          group: 'scenarios',
          id: 'dsh-scenario-' + s.id,
          title: '场景 · ' + s.title,
          hint: s.category === 'research' ? '科研' : '办公',
          keywords: [s.id, s.category, s.title, s.subtitle, s.category === 'research' ? 'research 科研 学术' : 'office 办公 文档 报告'].join(' '),
          run: () => afterClosingSettings(() => window.DshScenarios.applyScenario(s.id)),
        });
      }
    }
    const context = window.ProjectContext;
    if (typeof context?.getActiveProjects === 'function' && typeof context.openPhase === 'function') {
      const projects = context.getActiveProjects();
      for (const project of Array.isArray(projects) ? projects : []) {
        if (project?.id == null) continue;
        merged.push({
          group: 'projectSwitch', id: 'switch-project-' + project.id,
          title: '切换到项目：' + (project.title || project.id), keywords: '项目 切换 project switch',
          run: () => afterClosingSettings(() => context.openPhase(project.id, 'overview')),
        });
      }
      const active = context.getActiveProject?.();
      if (active?.id != null) {
        for (const {id: phase, label} of context.PHASES || PROJECT_PHASES) {
          merged.push({
            group: 'projectSwitch', id: 'project-phase-' + phase,
            title: '当前项目 · ' + label, keywords: '项目 ' + phase,
            run: () => afterClosingSettings(() => context.openPhase(active.id, phase)),
          });
        }
      }
    }
    const registry = window.RAShellRegistry;
    if (!registry) return merged;
    const seen = new Set(merged.map(command => command.id));
    if (typeof registry.listCommands === 'function') {
      for (const cmd of registry.listCommands()) {
        if (!cmd?.id || seen.has(cmd.id)) continue;
        if (typeof cmd.available === 'function' && !cmd.available()) continue;
        seen.add(cmd.id);
        merged.push({
          group: Object.hasOwn(GROUPS, cmd.group) ? cmd.group : 'actions',
          id: cmd.id,
          title: cmd.title || cmd.id,
          keywords: cmd.keywords || cmd.id,
          run: () => afterClosingSettings(() => cmd.run?.()),
          key: cmd.key,
          available: cmd.available,
        });
      }
    }
    if (typeof registry.listStudios === 'function') {
      for (const studio of registry.listStudios()) {
        const id = studio?.commandId || studio?.popoverId || studio?.id;
        if (!id || seen.has(id) || seen.has(studio.id) || typeof studio.open !== 'function') continue;
        if (typeof studio.available === 'function' && !studio.available()) continue;
        seen.add(id);
        seen.add(studio.id);
        merged.push({
          group: Object.hasOwn(GROUPS, studio.commandGroup) ? studio.commandGroup : 'actions',
          id,
          title: studio.commandTitle || ('打开' + (studio.title || studio.id)),
          keywords: studio.commandKeywords || (studio.id + ' ' + (studio.title || '')),
          run: () => afterClosingSettings(() => studio.open?.()),
          key: studio.key,
          available: studio.available,
        });
      }
    }
    return merged;
  }

  let registryBound = false;
  function bindRegistry() {
    if (registryBound || typeof window.RAShellRegistry?.onChange !== 'function') return;
    registryBound = true;
    window.RAShellRegistry.onChange(event => {
      if ((event?.kind === 'command' || event?.kind === 'studio') && isOpen()) {
        renderQuery();
      }
    });
  }

  let dialog, input, list, status, previousFocus, sections;
  let results = [], rows = [], selectedIndex = -1;
  const pending = new Set();
  const unavailable = new Set();
  const remoteUpdates = new Map();
  let heldPointer, releaseTimer;
  let debounceTimer, searchController, searchSequence = 0, projectCache;
  let query = '';

  const normalize = value => String(value ?? '').normalize('NFKC').toLowerCase().trim();

  function matchScore(term, field) {
    if (field === term) return 0;
    if (field.startsWith(term)) return 1;
    if (field.includes(term)) return 2;
    let offset = 0;
    for (const char of term) {
      const index = field.indexOf(char, offset);
      if (index === -1) return Infinity;
      offset = index + char.length;
    }
    return 3;
  }

  function filterCommands(value) {
    const search = normalize(value);
    const commands = availableCommands().filter(command =>
      command.id !== 'copilot' || typeof window.CopilotDrawer?.toggle === 'function');
    if (!search) return commands;
    const terms = search.split(/\s+/);
    return commands.map(command => {
      const fields = [normalize(command.title), ...normalize(command.keywords).split(/\s+/)];
      const score = terms.reduce((sum, term) => sum + Math.min(...fields.map(field => matchScore(term, field))), 0);
      return {command, score};
    }).filter(({score}) => Number.isFinite(score))
      .sort((a, b) => a.score - b.score).map(({command}) => command);
  }

  function ensureStyles() {
    if (el(STYLES_ID)) return;
    const style = document.createElement('style');
    style.id = STYLES_ID;
    style.textContent = `
      @layer components {
      #shell-cmdk-trigger {
        display: inline-flex;
        align-items: center;
        gap: 7px;
        min-width: 0;
        height: 28px;
        padding: 0 7px;
        border: 1px solid transparent;
        border-radius: 7px;
        background: none;
        color: var(--fg-dim);
        font: inherit;
        font-size: 12px;
        white-space: nowrap;
        cursor: pointer;
      }
      #shell-cmdk-trigger:hover, #shell-cmdk-trigger[aria-expanded="true"] {
        background: var(--bg-hover);
        border-color: var(--border);
        color: var(--fg);
      }
      #shell-cmdk-trigger:focus-visible { outline: 2px solid var(--focus-ring, var(--accent)); outline-offset: 1px; }
      #shell-cmdk-trigger .ra-cmdk-trigger-label { overflow: hidden; text-overflow: ellipsis; }
      #shell-cmdk-trigger .ra-cmdk-icon, #ra-cmdk-dialog .ra-cmdk-icon {
        width: 15px;
        height: 15px;
        flex: none;
      }
      #shell-cmdk-trigger kbd, #ra-cmdk-dialog kbd {
        flex: none;
        padding: 1px 4px;
        border: 1px solid var(--border);
        border-radius: 4px;
        background: var(--bg-input);
        color: var(--fg-dim);
        font: inherit;
        font-size: 10px;
        white-space: nowrap;
      }
      #ra-cmdk-dialog {
        box-sizing: border-box;
        position: fixed;
        inset: 0;
        margin: auto;
        width: min(600px, 92vw);
        height: fit-content;
        max-width: none;
        max-height: none;
        padding: 0;
        overflow: hidden;
        border: 1px solid var(--border);
        border-radius: 14px;
        background: var(--bg-elevated);
        color: var(--fg);
        box-shadow: 0 16px 52px #0004, 0 2px 9px #0002;
      }
      #ra-cmdk-dialog::backdrop {
        background: #11182736;
        -webkit-backdrop-filter: blur(4px);
        backdrop-filter: blur(4px);
      }
      #ra-cmdk-dialog .ra-cmdk-card {
        display: flex;
        flex-direction: column;
        max-height: min(540px, 82vh);
      }
      #ra-cmdk-dialog .ra-cmdk-search {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 0 16px;
        border-bottom: 1px solid var(--border);
        background: var(--bg-input);
        color: var(--fg-dim);
      }
      #ra-cmdk-dialog .ra-cmdk-search:focus-within { box-shadow: inset 0 -2px var(--focus-ring, var(--accent)); }
      #ra-cmdk-dialog .ra-cmdk-input {
        width: 100%;
        min-width: 0;
        height: 48px;
        padding: 0;
        border: 0;
        outline: 0;
        box-shadow: none;
        background: transparent;
        color: var(--fg-strong);
        font: inherit;
        font-size: 15px;
      }
      #ra-cmdk-dialog .ra-cmdk-input::placeholder { color: var(--fg-dim); }
      #ra-cmdk-results { min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 4px 6px; }
      #ra-cmdk-dialog .ra-cmdk-group-title {
        padding: 7px 10px 3px;
        color: var(--fg-dim);
        font-size: 11px;
      }
      #ra-cmdk-dialog .ra-cmdk-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        height: 36px;
        padding: 0 10px;
        border-radius: 6px;
        font-size: 13px;
        cursor: pointer;
      }
      #ra-cmdk-dialog .ra-cmdk-row:hover { background: var(--bg-hover); }
      #ra-cmdk-dialog .ra-cmdk-row[aria-selected="true"] {
        background: var(--bg-active);
        background: color-mix(in srgb, var(--bg-active) 65%, var(--accent-soft));
        box-shadow: inset 3px 0 0 var(--focus-ring, var(--accent));
        outline: 1px solid var(--border-strong);
        outline-offset: -1px;
        color: var(--fg-strong);
      }
      #ra-cmdk-dialog .ra-cmdk-title, #ra-cmdk-dialog .ra-cmdk-hint {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      #ra-cmdk-dialog .ra-cmdk-hint {
        flex: 0 1 auto;
        max-width: 42%;
        padding: 1px 5px;
        border-radius: 4px;
        background: var(--bg-input);
        color: var(--fg-dim);
        font-size: 11px;
      }
      #ra-cmdk-dialog footer {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 4px 12px;
        border-top: 1px solid var(--border);
        padding: 8px 16px;
        color: var(--fg-dim);
        font-size: 11px;
      }
      @media (max-width: 768px) {
        #shell-cmdk-trigger .ra-cmdk-trigger-label { display: none; }
      }
      }
    `;
    document.head.appendChild(style);
  }

  function mountTrigger() {
    const slot = el('sidebar-search-slot');
    const target = slot || el('tabbar');
    if (!target) return null;
    const existing = el(TRIGGER_ID);
    if (existing) return existing;

    ensureStyles();
    const trigger = document.createElement('button');
    trigger.id = TRIGGER_ID;
    trigger.type = 'button';
    trigger.title = '搜索或命令…';
    trigger.setAttribute('aria-label', '搜索或命令');
    trigger.setAttribute('aria-keyshortcuts', isMac ? 'Meta+K' : 'Control+K');
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', DIALOG_ID);
    trigger.setAttribute('aria-expanded', String(isOpen()));
    trigger.innerHTML = searchIcon + '<span class="ra-cmdk-trigger-label">搜索或命令…</span>' +
      '<kbd>' + escapeHtml(shortcut('K')) + '</kbd>';
    if (slot) {
      trigger.style.width = '100%';
      trigger.style.justifyContent = 'space-between';
      slot.appendChild(trigger);
    } else {
      const breadcrumb = target.querySelector('.shell-breadcrumb');
      target.insertBefore(trigger, breadcrumb ? breadcrumb.nextSibling : target.querySelector('.tabbar-spacer'));
    }
    trigger.addEventListener('click', toggle);
    return trigger;
  }

  function isOpen() {
    return Boolean(dialog?.open);
  }

  function hasVisibleModal() {
    return Array.from(document.querySelectorAll(MODALS)).some(modal => {
      if (modal === dialog) return false;
      const {visibility} = window.getComputedStyle(modal);
      if (visibility === 'hidden' || visibility === 'collapse') return false;
      for (let node = modal; node; node = node.parentElement) {
        if (node.hidden || node.matches('.hidden')) return false;
        const {display, opacity} = window.getComputedStyle(node);
        if (display === 'none' || opacity === '0') return false;
      }
      return true;
    });
  }

  function open() {
    if (isOpen() || !document.body || hasVisibleModal()) return;
    bindRegistry();
    ensureStyles();
    previousFocus = document.activeElement;
    dialog = document.createElement('dialog');
    dialog.id = DIALOG_ID;
    dialog.setAttribute('aria-label', '全局命令面板');
    dialog.setAttribute('aria-modal', 'true');
    dialog.innerHTML = `
      <div class="ra-cmdk-card">
        <div class="ra-cmdk-search">
          ${searchIcon}
          <input class="ra-cmdk-input" type="text" role="combobox" aria-label="搜索或命令"
            aria-expanded="true" aria-autocomplete="list" aria-controls="${LIST_ID}"
            autocomplete="off" spellcheck="false" placeholder="搜索或命令…">
        </div>
        <div id="${LIST_ID}" role="listbox" aria-label="搜索结果"></div>
        <footer>
          <span>↑↓ 移动 · Enter 确认 · Esc 关闭</span>
          <span class="ra-cmdk-status" role="status"></span>
        </footer>
      </div>`;
    input = dialog.querySelector('.ra-cmdk-input');
    list = dialog.querySelector('#' + LIST_ID);
    status = dialog.querySelector('.ra-cmdk-status');
    sections = Object.fromEntries(Object.keys(GROUPS).map(group => {
      const node = document.createElement('div');
      node.setAttribute('role', 'group');
      node.setAttribute('aria-labelledby', 'ra-cmdk-heading-' + group);
      list.appendChild(node);
      return [group, {node, items: []}];
    }));
    input.addEventListener('input', event => {
      if (!event.isComposing) updateQuery();
    });
    input.addEventListener('compositionend', updateQuery);
    list.addEventListener('pointerdown', event => {
      if (!event.isPrimary || event.button !== 0 || !event.target.closest('.ra-cmdk-row')) return;
      clearTimeout(releaseTimer);
      heldPointer = event.pointerId;
    });
    list.addEventListener('mousedown', event => {
      if (event.target.closest('.ra-cmdk-row')) event.preventDefault();
    });
    list.addEventListener('click', event => {
      const row = event.target.closest('.ra-cmdk-row');
      if (row) execute(results[rows.indexOf(row)]);
    });
    dialog.addEventListener('click', event => {
      if (event.target === dialog) close();
    });
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      close();
    });

    query = '';
    renderQuery();
    document.body.appendChild(dialog);
    dialog.showModal();
    el(TRIGGER_ID)?.setAttribute('aria-expanded', 'true');
    input.focus();
  }

  function close() {
    if (!dialog) return;
    resetSearch();
    clearTimeout(releaseTimer);
    heldPointer = undefined;
    projectCache = undefined;
    results = [];
    rows = [];
    selectedIndex = -1;
    dialog.close();
    dialog.remove();
    dialog = input = list = status = sections = null;
    el(TRIGGER_ID)?.setAttribute('aria-expanded', 'false');
    if (previousFocus?.isConnected) previousFocus.focus({preventScroll: true});
    previousFocus = null;
  }

  function toggle() {
    if (isOpen()) close();
    else open();
  }

  async function execute(item) {
    if (!item) return;
    close();
    try {
      await item.run();
    } catch (error) {
      window.ResearchShell?.toast?.(error?.message || '命令执行失败', 'warn');
    }
  }

  function select(index, scroll = false) {
    rows[selectedIndex]?.setAttribute('aria-selected', 'false');
    selectedIndex = index;
    const row = rows[index];
    if (!row) {
      input.removeAttribute('aria-activedescendant');
      return;
    }
    row.setAttribute('aria-selected', 'true');
    input.setAttribute('aria-activedescendant', row.id);
    if (scroll) row.scrollIntoView({block: 'nearest'});
  }

  function renderGroup(group, items) {
    const section = sections[group];
    section.items = items;
    section.node.hidden = !items.length;
    const markup = items.map((item, index) => {
      const hint = item.key ? '<kbd>' + escapeHtml(shortcut(item.key)) + '</kbd>' :
        item.hint ? '<span class="ra-cmdk-hint">' + escapeHtml(item.hint) + '</span>' : '';
      return `<div class="ra-cmdk-row" id="ra-cmdk-option-${group}-${index}" role="option" aria-selected="false">
        <span class="ra-cmdk-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</span>${hint}
      </div>`;
    }).join('');
    section.node.innerHTML = items.length ?
      `<div id="ra-cmdk-heading-${group}" class="ra-cmdk-group-title" aria-hidden="true">${escapeHtml(GROUPS[group])}</div>${markup}` : '';
  }

  function syncResults(previous) {
    results = Object.values(sections).flatMap(section => section.items);
    rows = Array.from(list.querySelectorAll('.ra-cmdk-row'));
    selectedIndex = -1;
    const previousIndex = rows.indexOf(previous);
    select(rows.length ? Math.max(0, previousIndex) : -1, previousIndex >= 0);
    const sources = [...unavailable].map(group => GROUPS[group]).join('、');
    status.textContent = sources ? sources + '搜索暂不可用' : pending.size ? '正在搜索…' : results.length ? '' : '未找到匹配结果';
  }

  function renderQuery() {
    const commands = filterCommands(query);
    for (const group of Object.keys(GROUPS)) {
      renderGroup(group, commands.filter(command => command.group === group));
    }
    list.scrollTop = 0;
    syncResults();
  }

  function flushRemote() {
    if (heldPointer !== undefined || !remoteUpdates.size) return;
    const previous = rows[selectedIndex];
    for (const [group, items] of remoteUpdates) {
      if (items) renderGroup(group, items);
      else unavailable.add(group);
      pending.delete(group);
    }
    remoteUpdates.clear();
    syncResults(previous);
  }

  function releasePointer(event) {
    if (heldPointer === undefined || (event.type !== 'blur' && event.pointerId !== heldPointer)) return;
    clearTimeout(releaseTimer);
    // 等 pointerup 之后的 click 先完成，避免面板改高时把结果移出指针。
    releaseTimer = setTimeout(() => {
      heldPointer = undefined;
      flushRemote();
    }, 0);
  }

  function resetSearch() {
    ++searchSequence;
    clearTimeout(debounceTimer);
    searchController?.abort();
    searchController = null;
    pending.clear();
    unavailable.clear();
    remoteUpdates.clear();
  }

  function updateQuery() {
    const next = input.value.trim();
    if (next === query) return;
    resetSearch();
    query = next;
    if (query) {
      pending.add('projects');
      pending.add('papers');
      const token = searchSequence;
      debounceTimer = setTimeout(() => searchLocal(next, token), 160);
    }
    renderQuery();
  }

  async function requestList(url, key, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) throw new Error('搜索请求失败');
    const data = await response.json();
    if (!Array.isArray(data?.[key]) || data.degraded || (data.status && data.status !== 'ok')) {
      throw new Error('搜索结果不可用');
    }
    return data[key];
  }

  function projectItems(projects, value) {
    const term = normalize(value);
    const titles = [], objectives = [];
    for (const project of projects) {
      if (!project?.id || typeof project.title !== 'string') continue;
      const item = {
        title: project.title,
        hint: project.objective,
        run: () => window.ProjectWorkbench?.open ? window.ProjectWorkbench.open(project.id) : activate('projects'),
      };
      if (normalize(project.title).includes(term)) titles.push(item);
      else if (normalize(project.objective).includes(term)) objectives.push(item);
    }
    return titles.concat(objectives).slice(0, 4);
  }

  function paperItems(papers) {
    return papers.filter(paper => (paper?.id || paper?.paper_id) && typeof paper.title === 'string')
      .slice(0, 5).map(paper => ({
        title: paper.title || paper.title_zh || '未命名论文',
        hint: [paper.year, paper.venue].filter(Boolean).join(' · '),
        run: () => {
          activate('papers');
          // 摘录视图开启时，论文库会隐藏详情区。
          if (el('papers-notes-toggle')?.getAttribute('aria-pressed') === 'true') {
            window.Papers?.toggleNotesView?.();
          }
          return window.Papers?.openPaper?.(paper.id || paper.paper_id);
        },
      }));
  }

  async function searchLocal(value, token) {
    if (token !== searchSequence) return;
    const controller = new AbortController();
    searchController = controller;
    const {signal} = controller;
    const timer = setTimeout(() => controller.abort(), 4000);
    // 取消也结束响应体仍未读完的请求，避免阻塞另外一路的结果。
    const aborted = new Promise((_, reject) => {
      signal.addEventListener('abort', () => {
        clearTimeout(timer);
        reject(new Error('搜索已取消'));
      }, {once: true});
    });

    async function load(group, request, makeItems) {
      try {
        const data = await Promise.race([request(), aborted]);
        if (token !== searchSequence) return;
        remoteUpdates.set(group, makeItems(data));
      } catch {
        if (token !== searchSequence) return;
        remoteUpdates.set(group, null);
      }
      flushRemote();
    }

    const cached = projectCache && Date.now() < projectCache.expiresAt ? projectCache.projects : null;
    try {
      await Promise.all([
        load('projects', () => cached || requestList('/api/research-projects', 'projects', signal), projects => {
          if (!cached) projectCache = {projects, expiresAt: Date.now() + 30000};
          return projectItems(projects, value);
        }),
        load('papers', () => requestList('/api/papers?q=' + encodeURIComponent(value) + '&limit=5', 'papers', signal), paperItems),
      ]);
    } finally {
      clearTimeout(timer);
      if (searchController === controller) searchController = null;
    }
  }

  function onKeyDown(event) {
    if (event.isComposing || event.keyCode === 229) return;
    if (isOpen() && event.key === 'Escape') {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
      return;
    }
    if (event.key.toLowerCase() === 'k' && !event.altKey && !event.shiftKey &&
        (isMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!event.repeat) toggle();
      return;
    }
    if (!isOpen()) return;
    if (event.metaKey || event.ctrlKey) {
      // 保留复制、粘贴和光标移动等输入框原生行为，拦截应用级快捷键。
      if (/^[1-9nlfb,/?]$|^Enter$/i.test(event.key) ||
          (event.shiftKey && /^[dt]$/i.test(event.key))) event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }

    const last = results.length - 1;
    switch (event.key) {
      case 'Tab': break; // 搜索框是对话框内唯一的 Tab 停靠点。
      case 'Enter': if (!event.repeat) execute(results[selectedIndex]); break;
      case 'ArrowDown': if (last >= 0) select(selectedIndex === last ? 0 : selectedIndex + 1, true); break;
      case 'ArrowUp': if (last >= 0) select(selectedIndex <= 0 ? last : selectedIndex - 1, true); break;
      case 'Home': if (last >= 0) select(0, true); break;
      case 'End': if (last >= 0) select(last, true); break;
      default: return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  window.CommandPalette = {
    open, close, toggle, isOpen, mountTrigger, filterCommands,
    get COMMANDS() { return availableCommands(); },
  };
  bindRegistry();
  // 在 document 上的应用快捷键之前处理，包括聊天页旧的 ⌘K 聚焦输入框。
  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('pointerup', releasePointer, true);
  window.addEventListener('pointercancel', releasePointer, true);
  window.addEventListener('blur', releasePointer);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountTrigger, {once: true});
  else mountTrigger();
})();
