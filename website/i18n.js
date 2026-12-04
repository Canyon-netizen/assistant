// Bilingual dictionary and structured content for the Nexus · Research Assistant official website.

export const REPO_CONFIG = {
  owner: "Canyon-netizen",
  repo: "assistant",
  repoUrl: "https://github.com/Canyon-netizen/assistant",
  releasesUrl: "https://github.com/Canyon-netizen/assistant/releases",
  issuesUrl: "https://github.com/Canyon-netizen/assistant/issues",
  fallbackRelease: {
    tag: "v1.1.3",
    version: "1.1.3",
    publishedAt: "2026-12-03",
    releaseUrl: "https://github.com/Canyon-netizen/assistant/releases/tag/v1.1.3",
    assets: {
      macos: {
        name: "ResearchAssistant-1.1.3.dmg",
        sizeBytes: 189062412,
        url: "https://github.com/Canyon-netizen/assistant/releases/download/v1.1.3/ResearchAssistant-1.1.3.dmg",
      },
      windowsMsi: {
        name: "ResearchAssistant-1.1.3-windows-x64.msi",
        sizeBytes: 170242600,
        url: "https://github.com/Canyon-netizen/assistant/releases/download/v1.1.3/ResearchAssistant-1.1.3-windows-x64.msi",
      },
      windowsExe: {
        name: "AssistantSetup.exe",
        sizeBytes: 155562338,
        url: "https://github.com/Canyon-netizen/assistant/releases/download/v1.1.3/AssistantSetup.exe",
      },
      windowsPortable: {
        name: "ResearchAssistant-windows-x64-portable.zip",
        sizeBytes: 206127698,
        url: "https://github.com/Canyon-netizen/assistant/releases/download/v1.1.3/ResearchAssistant-windows-x64-portable.zip",
      },
      linux: {
        name: "assistant-1.1.3-x86_64.tar.gz",
        sizeBytes: 611557661,
        url: "https://github.com/Canyon-netizen/assistant/releases/download/v1.1.3/assistant-1.1.3-x86_64.tar.gz",
      },
    },
  },
};

export const I18N = {
  zh: {
    meta: {
      title: "Nexus · Research Assistant — 科研人的本地第二大脑",
      description:
        "开源本地优先跨学科科研 AI 工作台：191+ 内置技能、科研 7 阶段全链路工作流、C3 引用与事实核查、多池配额调度与跨平台桌面客户端。",
    },
    nav: {
      skip: "跳到主要内容",
      brandSub: "RESEARCH ASSISTANT",
      pipeline: "科研管线",
      capabilities: "核心能力",
      architecture: "系统架构",
      download: "下载安装",
      changelog: "更新日志",
      github: "GitHub",
      ctaDownload: "立即下载",
      langToggleAria: "切换到英文",
      themeToggleAria: "切换明暗主题",
      menuAria: "打开导航菜单",
      themeLight: "浅色",
      themeDark: "深色",
    },
    hero: {
      eyebrowBadge: "开源 · 本地优先 · MIT 协议",
      titleLine1: "科研人的本地",
      titleAccent: "第二大脑",
      subtitle:
        "专为跨学科研究者打造的开源桌面 AI 工作台。将文献发现、深度精读、代码与 GPU 算力协同、论文配图、引用事实核查与投稿 Rebuttal 收敛为私密、零边际成本的本地闭环。",
      primaryCtaFallback: "下载桌面端",
      primaryCtaMac: "下载 macOS 版 (.dmg)",
      primaryCtaWin: "下载 Windows 版 (.msi)",
      primaryCtaLinux: "下载 Linux 版 (.tar.gz)",
      secondaryCta: "查看源码与文档",
      releaseMetaPrefix: "最新版本",
      allPlatformsLink: "查看全部平台与源码运行 →",
      stats: [
        { value: "191+", label: "内置专业技能", sub: "覆盖 17 个学科与工程领域" },
        { value: "7 阶段", label: "科研全链路闭环", sub: "发现 → 精读 → 实验 → 写作 → 投稿" },
        { value: "100%", label: "本地优先与隐私", sub: "支持 Ollama 本地模型 · 遥测默认关闭" },
        { value: "3 平台", label: "开箱即用桌面端", sub: "macOS · Windows · Linux 原生打包" },
      ],
      previewWindowTitle: "Nexus — AI Project Workspace",
      previewStatus: "本地运行 · 127.0.0.1:7860",
      previewTabs: [
        {
          id: "reading",
          label: "精读与引用核查",
          badge: "C3 Audit",
          sidebarTitle: "当前课题 · Speculative Decoding",
          sidebarItems: [
            { title: "今日研究简报", meta: "3 篇新论文入库", active: false },
            { title: "精读工作台 · 3 态切换", meta: "DPR 语义索引", active: true },
            { title: "Paper Studio · LaTeX 审计", meta: "14 条声明已核验", active: false },
            { title: "GPU 实验对比表", meta: "M4 Pro + 集群", active: false },
          ],
          panelHeader: "Paper Studio · 引用声明实时核查",
          panelTag: "C3 Fact-Checking",
          excerptLabel: "草稿段落 · Section 3.2 (methodology.tex)",
          excerptText:
            "“在长上下文推理场景下，基于草稿树的投机采样可将吞吐提升 2.4× 且保持输出分布无损 [Leviathan et al., 2023; Miao et al., 2024]。”",
          checks: [
            {
              status: "verified",
              badge: "已实证核验",
              source: "Leviathan et al., ICML 2023 · §4.1",
              detail: "原文表 2 证实无损接受采样与 2.0×–3.4× 加速区间吻合。",
            },
            {
              status: "verified",
              badge: "引文匹配",
              source: "Miao et al., ASPLOS 2024 (SpecInfer)",
              detail: "BibTeX 键、作者列表与树注意力验证机制完全一致。",
            },
            {
              status: "caution",
              badge: "建议补注条件",
              source: "上下文边界检查",
              detail: "建议显式标注 batch size = 1 与目标模型精度（BF16/Q4_K_M）。",
            },
          ],
        },
        {
          id: "pipeline",
          label: "代码 ⇄ GPU 协同",
          badge: "7-Stage",
          sidebarTitle: "跨工作台上下文联动",
          sidebarItems: [
            { title: "① 文献发现 · arXiv Daily", meta: "1,152 篇索引", active: false },
            { title: "④ 代码与实验工作台", meta: "Python 沙箱", active: true },
            { title: "⑤ 科研配图 · Vector SVG", meta: "色盲安全配色", active: false },
            { title: "⑦ 投稿与 Rebuttal 矩阵", meta: "审稿意见追踪", active: false },
          ],
          panelHeader: "实验追踪 · 代码 ⇄ GPU 集群联动",
          panelTag: "Reproducible Runs",
          excerptLabel: "最新对比批次 · exp_2026_12_03_ablation",
          excerptText:
            "基线与消融配置已自动归档至 SQLite 知识库，图表脚本与论文正文指标引用双向同步。",
          metrics: [
            { name: "Baseline (FP16)", score: "74.2", latency: "42.6 ms", delta: "ref", tone: "neutral" },
            { name: "Ours + Tree Verify", score: "74.3", latency: "18.1 ms", delta: "2.35× 提速", tone: "good" },
            { name: "Ours + Adaptive K", score: "74.5", latency: "16.4 ms", delta: "2.60× 提速", tone: "good" },
          ],
        },
        {
          id: "quota",
          label: "多池配额总控",
          badge: "M34 CLI",
          sidebarTitle: "引擎与算力池状态",
          sidebarItems: [
            { title: "Ollama · Qwen3-27B", meta: "本机零费用", active: true },
            { title: "Codex App Server", meta: "代码与审查池", active: false },
            { title: "Claude / Gemini 接力", meta: "深度写作池", active: false },
            { title: "M34 自定义 CLI 引擎", meta: "Pi / Hermes", active: false },
          ],
          panelHeader: "Quota Command Center · 多池接力调度",
          panelTag: "Relay & Budget",
          excerptLabel: "自动优先级路由 · 本地隐私优先，配额触顶自动平滑接力",
          excerptText:
            "按任务复杂度与隐私级别自动分流至本地 Qwen3、云端主力模型或自定义 CLI，并支持夜间专窗自动拉取新论文。",
          pools: [
            { name: "Local Ollama (Qwen3-27B Q4_K_M)", meta: "隐私本地 · ¥0", pct: 28, state: "主引擎" },
            { name: "Codex / OpenAI Relay Pool", meta: "代码与重构", pct: 54, state: "就绪" },
            { name: "Nightly Paper Ingest Window", meta: "每日 02:30 自动入库", pct: 82, state: "已开启" },
          ],
        },
        {
          id: "bridge",
          label: "飞书分身与简报",
          badge: "Bridge",
          sidebarTitle: "跨端触达与主动能力",
          sidebarItems: [
            { title: "飞书扫码一键配置", meta: "WebSocket 常驻", active: true },
            { title: "每日 AI 科研简报", meta: "定时推送卡片", active: false },
            { title: "今日待办与日程同步", meta: "课题进度洞察", active: false },
            { title: "手机端 /model 切换", meta: "远程下发任务", active: false },
          ],
          panelHeader: "Feishu Research Twin · 移动科研分身",
          panelTag: "Proactive C8",
          excerptLabel: "每日 08:30 定时简报卡片（跨全部活跃课题自动汇总）",
          excerptText:
            "“昨夜自动入库 6 篇 arXiv 高相关论文（最高相似度 0.91）；课题 A 消融实验已完成，今日待办含 2 项 Rebuttal 核对——回复 /brief 或 /model 即可远程接续。”",
          checks: [
            {
              status: "verified",
              badge: "全局课题洞察",
              source: "Research Harness",
              detail: "未绑定单课题时亦可直接跨项目汇总活跃课题、阶段与任务分布。",
            },
            {
              status: "verified",
              badge: "安全本机边界",
              source: "Local Origin Guard",
              detail: "所有凭证本地脱敏存储，支持环境变量白名单与危险操作边界守卫。",
            },
          ],
        },
      ],
    },
    pipeline: {
      eyebrow: "7-STAGE RESEARCH PIPELINE",
      title: "覆盖科研全生命周期的 7 阶段联动工作台",
      subtitle:
        "告别在浏览器、PDF 阅读器、终端、画图脚本与 LaTeX 编辑器之间反复割裂切换。Nexus 让每个阶段共享同一份项目记忆与文献上下文。",
      skillsLabel: "代表技能",
      commandLabel: "典型指令",
      stages: [
        {
          step: "01",
          short: "文献发现",
          title: "文献发现与夜间自动入库",
          summary:
            "聚合 arXiv、Semantic Scholar、HuggingFace 与本地 DPR 语义检索；内置 M32 夜间新论文专窗，每晚自动拉取、摘要并生成可预览的入库报告。",
          highlights: [
            "SQLite FTS5 + 语义向量混合检索，支持中文与英文学术查询",
            "夜间定时自动入库，支持自定义每晚篇数上限与一键补拉",
            "arXiv Daily 与主题追踪直接沉淀至本地知识库",
          ],
          skills: ["arxiv_search", "semantic_scholar", "hf_hub_search", "arxiv_daily"],
          command: "python3 -m core skills run arxiv_daily --topic \"speculative decoding\"",
        },
        {
          step: "02",
          short: "深度精读",
          title: "三态精读工作台与跨论文对照",
          summary:
            "Reading Workbench 提供三态文献切换胶囊，结构化解析 PDF 正文、公式、表格与引用图谱，将阅读批注自动沉淀为项目级中期记忆。",
          highlights: [
            "PDF 结构化解析与 Markdown / BibTeX 规范化归档",
            "一键多篇方法对比、假设前提拆解与局限性提炼",
            "批注与引用线索直通后续构思与论文写作阶段",
          ],
          skills: ["pdf_parser", "paper_summarizer", "bibtex_manager", "paper_review"],
          command: "/read --compare method,ablation,limitations @paperA @paperB",
        },
        {
          step: "03",
          short: "课题构思",
          title: "课题构思与多智能体圆桌小队",
          summary:
            "基于已有文献空白与项目记忆，组织子智能体圆桌小队从方法论、评测基线、反方质疑等视角协同推演，快速收敛可验证的研究假设。",
          highlights: [
            "子智能体与圆桌小队工作台，支持多模型交叉审视",
            "自动去重构思记录，避免课题页噪声堆积",
            "直接产出实验设计矩阵与最小可证伪判据",
          ],
          skills: ["ideation_workbench", "agent_roundtable", "causal_reasoner", "workflow_recommender"],
          command: "/squad --roles \"Method Architect, Skeptical Reviewer\" \"评估新方案可证伪性\"",
        },
        {
          step: "04",
          short: "代码 ⇄ GPU",
          title: "代码工作台与 GPU 算力协同",
          summary:
            "在受控本地沙箱与远端实验室 GPU 集群之间无缝衔接：编写复现代码、查看 Git Diff、监控显存与利用率，并自动对比多轮实验指标。",
          highlights: [
            "内置 Python 沙箱、Lint、单测与代码复现技能链",
            "对接 Codex App Server 与 M34 自定义 CLI 编程引擎",
            "实验结果自动回写课题上下文，供配图与论文引用",
          ],
          skills: ["code_reproduce", "python_sandbox", "git_diff", "benchmark_runner"],
          command: "/exp compare --baseline run_01 --candidate run_04 --metrics acc,latency",
        },
        {
          step: "05",
          short: "科研配图",
          title: "出版级科研配图与实验可视化",
          summary:
            "面向 NeurIPS / ICML / CVPR / Nature 等期刊会议排版规范，结合实验数据自动生成高对比度、色盲安全配色的矢量图表与对比表格。",
          highlights: [
            "从实验日志直接出图，消除手工抄数误差",
            "支持消融对比图、误差带曲线与多面板排布",
            "图表与正文引用编号联动，一键导出论文素材",
          ],
          skills: ["experiment_viz", "experiment_compare", "image_format", "report_generator"],
          command: "/figure --style academic --palette colorblind-safe --data runs/ablation.csv",
        },
        {
          step: "06",
          short: "论文精修",
          title: "Paper Studio 与 LaTeX 引用声明核查",
          summary:
            "在 Paper Studio 中起草与精修 LaTeX 文稿，内置 C3 事实核查与 LaTeX Audit 引擎，逐条比对引文原文，拦截幻觉引用与数字漂移。",
          highlights: [
            "Citation Graph + 一致性检查 + 幻觉检测 7 模块协同",
            "LaTeX 编译校验与 BibTeX 条目完整性检查",
            "保留逐段修订对比与可审计核查记录",
          ],
          skills: ["latex_compile", "citation_check", "latex_templates", "hallucination_detector"],
          command: "/audit-latex paper/main.tex --verify-citations --check-numbers",
        },
        {
          step: "07",
          short: "投稿与汇报",
          title: "投稿 Rebuttal 与组会 PPTX 汇报",
          summary:
            "面向投稿周期与日常组会，提供审稿意见逐条拆解、Rebuttal 证据矩阵与跨课题组会 PPTX 汇报生成，完成从研究到表达的最后一公里。",
          highlights: [
            "Submission & Rebuttal 专属工作台，追踪审稿人关注点",
            "组会汇报与 PPTX 视图支持跨课题一键切换整理",
            "与论文正文及实验表格保持证据同源",
          ],
          skills: ["submission_rebuttal", "meeting_brief", "weekly_report", "markdown_render"],
          command: "/rebuttal --reviews reviews.md --link-experiments runs/latest",
        },
      ],
    },
    capabilities: {
      eyebrow: "CORE CAPABILITIES",
      title: "为真实科研强度而设计的底层架构",
      subtitle: "不是套壳聊天框，而是由技能注册中心、多阶段智能体编排、三层记忆与安全边界构成的完整系统。",
      bento: [
        {
          tag: "C3 FACT-CHECKING",
          title: "引用图谱与事实核查引擎",
          desc: "7 个专用核查模块协同工作：citation_graph、consistency_checker、hallucination_detector 与假阳性控制，让每一条学术声明都有一手出处可溯。",
          pills: ["引用图谱", "幻觉拦截", "LaTeX 审计", "可解释证据"],
        },
        {
          tag: "MULTI-ENGINE & QUOTA",
          title: "本地小模型 + 多池配额调度总控",
          desc: "原生适配本机 Ollama（Qwen3 等本地模型，针对 M4 Pro 48GB 深度调优），同时统一调度 OpenAI / Codex、Claude、Gemini、MiniMax 与 M34 自定义 CLI 引擎。",
          pills: ["Ollama 本地", "Codex / Claude", "自定义 CLI", "自动预算接力"],
        },
        {
          tag: "3-TIER MEMORY & DPR",
          title: "三层记忆体系与混合语义知识库",
          desc: "短期会话上下文 + 项目级中期记忆 + 用户长期偏好记忆，叠加冲突检测、衰减机制与 SQLite FTS5 + DPR 论文混合检索引擎。",
          pills: ["Short / Mid / Long", "冲突检测", "FTS5 中文分词", "DPR 语义索引"],
        },
        {
          tag: "PROACTIVE & BRIDGE",
          title: "跨平台科研桥接与主动定时简报",
          desc: "内置飞书扫码一键配置与 WebSocket 常驻分身，支持手机端卡片、/model 切换、每日定时科研简报与待办同步；架构预留 Slack / Discord / Telegram。",
          pills: ["飞书扫码即连", "每日定时简报", "夜间论文入库", "多端桥接"],
        },
        {
          tag: "SECURITY & PRIVACY",
          title: "本机同源安全边界与隐私默认",
          desc: "CORS 严格限定本机回环白名单，搜索与模型 API Key 全量脱敏，CLI 环境变量走安全白名单，遥测默认关闭，所有研究数据留在你自己的磁盘上。",
          pills: ["本机回环校验", "凭证全脱敏", "环境变量白名单", "MIT 开源"],
        },
        {
          tag: "ORCHESTRATOR C2–C10",
          title: "9 个智能体子阶段与工作流沙箱",
          desc: "涵盖 CoT / ReAct / Plan-Execute / Self-Reflection、语义技能路由、YAML 声明式工作流沙箱、主动提醒与跨会话元学习，累计 ~70 个工程模块。",
          pills: ["~70 Agent 模块", "YAML 工作流", "语义路由", "3,800+ 自动化测试"],
        },
      ],
      skillsTitle: "191+ 内置技能浏览器（17 个领域）",
      skillsSubtitle: "按研究与工程分类筛选真实内置技能，也支持通过 YAML 与 Plugin SDK 扩展自定义技能。",
      allDomainsLabel: "全部精选",
      domains: [
        {
          id: "research",
          label: "科研核心 (16+)",
          items: [
            "arxiv_search", "pdf_parser", "latex_compile", "citation_check",
            "paper_summarizer", "paper_review", "code_reproduce", "github_search",
            "semantic_scholar", "hf_hub_search", "hf_dataset_loader", "bibtex_manager",
            "report_generator", "benchmark_runner", "experiment_compare", "arxiv_daily",
          ],
        },
        {
          id: "data",
          label: "数据与库 (10)",
          items: [
            "sqlite_query", "sqlite_schema", "postgres_query", "postgres_inspect",
            "mysql_query", "mysql_schema", "duckdb_query", "duckdb_export",
            "parquet_ops", "parquet_meta",
          ],
        },
        {
          id: "coding",
          label: "编程与工程 (11)",
          items: [
            "git_log", "git_diff", "regex_test", "json_format",
            "yaml_format", "toml_format", "diff_apply", "lint_runner",
            "test_runner", "code_metrics", "python_sandbox",
          ],
        },
        {
          id: "math",
          label: "数学与优化 (8)",
          items: [
            "matrix_calc", "numeric_integrate", "numpy_advanced", "ode_solve",
            "probability_calc", "scipy_optimize", "sympy_calculus", "sympy_solve",
          ],
        },
        {
          id: "web",
          label: "网络与情报 (5)",
          items: ["web_search", "web_scrape", "hn_monitor", "reddit_monitor", "rss_monitor"],
        },
        {
          id: "office",
          label: "写作与办公 (6)",
          items: [
            "latex_templates", "markdown_render", "calendar_event",
            "calendar_parse", "email_draft", "email_template",
          ],
        },
        {
          id: "media",
          label: "多媒体处理 (5)",
          items: ["audio_extract", "audio_transcribe", "html_to_markdown", "image_format", "image_resize"],
        },
        {
          id: "experiment",
          label: "实验可视化 (2+)",
          items: ["experiment_viz", "experiment_compare"],
        },
        {
          id: "finance",
          label: "金融量化 (7)",
          items: ["budget", "compound_interest", "crypto_quote", "financial_report", "ledger", "loan", "portfolio"],
        },
      ],
    },
    architecture: {
      eyebrow: "SYSTEM ARCHITECTURE & COMPARISON",
      title: "清晰分层的本地科研操作系统",
      subtitle: "PyWebView 桌面壳 + FastAPI 控制面 + Orchestrator 智能体编排 + SQLite/DPR 持久化存储，无黑盒云端绑定。",
      diagramLabels: {
        layer1Title: "交互与触达层",
        layer1Sub: "PyWebView 桌面应用 (CSS @layer 昼夜双主题) · CLI · 飞书 WebSocket 分身",
        layer2Title: "后端装配与智能体编排层",
        layer2Sub: "FastAPI (86+ 路由 · 本机同源防线) · Orchestrator (C2–C10 ~70 模块) · Quota Command Center",
        layer3Title: "能力与执行层",
        layer3Sub: "191+ Skills 注册中心 · YAML 工作流引擎 · Python 沙箱 · Plugin SDK",
        layer4Title: "模型与本地数据层",
        layer4Sub: "Ollama 本地模型 / 多云接力 / M34 自定义 CLI · 三层记忆 · SQLite FTS5 + DPR 论文索引",
      },
      compareTitle: "与同类工具的定位对照",
      compareHeaders: ["产品 / 方案", "运行方式", "科研纵深", "核心差异"],
      compareRows: [
        {
          name: "Nexus (Research Assistant)",
          mode: "本地优先 + 可选多池接力",
          depth: "7 阶段闭环 + C3 核查 + DPR",
          diff: "私密、零边际成本、全链路开源可控",
          highlight: true,
        },
        {
          name: "云端通用办公助手 (如 WorkBuddy)",
          mode: "纯云端托管",
          depth: "通用办公为主",
          diff: "数据出域，缺少论文库与实验复现链路",
          highlight: false,
        },
        {
          name: "云端科研工具 (Elicit / SciSpace)",
          mode: "SaaS 订阅制",
          depth: "偏文献检索与阅读",
          diff: "难以打通本地代码、GPU 集群与 LaTeX 审校",
          highlight: false,
        },
        {
          name: "通用本地对话客户端 (Cherry Studio)",
          mode: "本地聚合 API",
          depth: "通用多模型聊天",
          diff: "无科研 7 阶段工作台、引用审计与三层记忆",
          highlight: false,
        },
      ],
    },
    download: {
      eyebrow: "DOWNLOAD & QUICK START",
      title: "获取跨平台桌面端，或直接从源码启动",
      subtitle: "由 GitHub Actions 自动构建并分发至 GitHub Releases；页面自动同步最新发行版本。",
      recommendedBadge: "推荐用于当前系统",
      releaseLoading: "正在同步 GitHub Releases 最新版本…",
      releaseLivePrefix: "已同步 GitHub 最新正式版",
      releaseFallbackPrefix: "当前展示内置发行版元数据",
      allReleasesBtn: "查看全部历史版本与校验信息",
      macTitle: "macOS",
      macSpec: "Apple Silicon (M1–M4) · macOS 12.0+",
      macDesc: "内置完整 Python 运行时与离线阅读支持，无需额外配置环境。推荐 M4 Pro / Apple Silicon 搭配 Ollama 本地模型运行。",
      macBtn: "下载 .dmg 安装包",
      macNoteTitle: "首次打开提示（自签名版本解除隔离）",
      macNoteBody: "将 Nexus.app 拖入「应用程序」文件夹后，若 Gatekeeper 提示无法验证开发者，执行以下命令后再次双击即可：",
      winTitle: "Windows",
      winSpec: "Windows 10 / 11 (x64)",
      winDesc: "提供标准 WiX MSI 企业级安装程序、EXE 安装向导与免安装便携压缩包三种形态。",
      winBtn: "下载 .msi 安装包",
      winAltExe: "EXE 安装版",
      winAltZip: "便携版 (.zip)",
      linuxTitle: "Linux",
      linuxSpec: "x86_64 发行版",
      linuxDesc: "提供完整离线运行归档包，适合工作站与实验室 Linux 桌面及无头后端服务部署。",
      linuxBtn: "下载 .tar.gz 归档",
      linuxAltGuide: "源码运行指南",
      quickstartTitle: "从源码快速启动",
      quickstartSubtitle: "需要 Python 3.10+（开发/测试推荐使用 3.11 虚拟环境）。",
      copyBtn: "复制",
      copiedBtn: "已复制",
      tabs: [
        {
          id: "source",
          label: "克隆并启动",
          code: `# 1. 克隆仓库
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant

# 2. 安装运行依赖
pip install -r requirements-app.txt

# 3. 启动本地 FastAPI 后端（端口 7860）
python3 -m app.backend.server

# 4. 启动 PyWebView 桌面应用
python3 -m app.app`,
        },
        {
          id: "cli",
          label: "常用 CLI 命令",
          code: `# 查看运行状态与健康检查
python3 -m core status
python3 -m core health

# 浏览 191+ 内置技能与 Agent 列表
python3 -m core skills list
python3 -m core skills list --category research
python3 -m core agents list`,
        },
        {
          id: "test",
          label: "运行质量门禁与测试",
          code: `# 代码静态检查（Ruff 缺陷闸门）
ruff check .

# 按目录进程隔离运行全量后端测试（3,800+ 用例）
make test

# 运行前端单元测试（Node test runner）
make test-frontend`,
        },
      ],
    },
    changelog: {
      eyebrow: "RECENT RELEASES & ROADMAP",
      title: "持续演进的工程里程碑",
      subtitle: "公开透明的变更记录与 RSI L0–L5 评测金字塔，每一项能力都有实测与自动化测试护航。",
      fullChangelog: "阅读完整 CHANGELOG.md →",
      roadmapLink: "查看项目路线图 →",
      releases: [
        {
          version: "v1.1.3",
          date: "2026-12-03",
          title: "多池配额总控视觉重塑、M32 夜间新论文入库与 M34 自定义 CLI",
          items: [
            "新增夜间新论文自动入库与专窗联动，一键拉取并直接在知识库预览入库报告",
            "新增 M34 自定义 CLI 引擎（Pi / Hermes 等），全链路接入对话、工作台、小队与飞书 /model",
            "精修多池配额总控卡片仪表盘、策略抽屉与本地友好倒计时显示",
          ],
        },
        {
          version: "v1.1.2",
          date: "2026-12-03",
          title: "顶栏运行态浮层与引擎切换视觉精修",
          items: [
            "重构顶栏运行态浮层，新增实时健康指示灯、模型胶囊与清晰全宽引擎切换卡",
            "14 项工作台入口单行排布零截断，昼夜双主题实机验收通过",
          ],
        },
        {
          version: "v1.1.0",
          date: "2026-12-03",
          title: "架构安全加固、科研 7 阶段交互重塑与全功能闭环大版本",
          items: [
            "收紧本机 CORS 同源边界、补齐密钥脱敏与安全环境变量白名单",
            "落地 CSS 6 层 @layer 设计系统、LaTeX Audit 接入 Paper Studio 与三态精读工作台",
            "集成 OpenAI / Codex App Server、飞书扫码分身、多池调度总控与子智能体圆桌小队",
          ],
        },
      ],
      pyramidTitle: "RSI 科研智能评估金字塔（Stage 4 推进中）",
      pyramidLevels: [
        { level: "L5", title: "超越人类", desc: "跨学科创新发现与范式突破", active: false },
        { level: "L4", title: "自主决策", desc: "复杂推理、端到端实验规划与自反思", active: true },
        { level: "L3", title: "工具使用", desc: "多技能链式编排、外部检索与沙箱协作", active: true },
        { level: "L2", title: "指令遵循", desc: "结构化单任务精准执行与格式守约", active: true },
        { level: "L1", title: "基础响应", desc: "低延迟本地问答与上下文记忆召回", active: true },
      ],
    },
    footer: {
      tagline: "科研人的本地第二大脑 · 开源跨学科 AI 科研工作台",
      license: "基于 MIT 许可证开源。本地模型权重遵循各自原始许可协议（如 Qwen 系列采用 Apache 2.0）。",
      colProject: "项目资源",
      colDocs: "文档与社区",
      colCredits: "核心致谢",
      links: {
        repo: "GitHub 仓库",
        releases: "版本与安装包",
        issues: "提交 Issue / 反馈",
        changelog: "更新日志",
        readme: "项目自述 (README)",
        installMac: "macOS 安装说明",
        contributing: "贡献指南",
        licenseFile: "MIT 许可证",
      },
      bottomLeft: "Nexus · Research Assistant — Local-First Open Source Research Workspace",
      bottomRight: "通过 GitHub Pages 自动构建与部署",
    },
    notFound: {
      title: "页面未找到 · 404",
      desc: "你访问的页面可能已移动，或该路径在站点中不存在。",
      cta: "返回 Nexus 官网首页",
    },
  },

  en: {
    meta: {
      title: "Nexus · Research Assistant — Local-First Second Brain for Researchers",
      description:
        "An open-source, local-first AI research workspace with 191+ built-in skills, a 7-stage research pipeline, C3 citation auditing, multi-engine quota orchestration, and cross-platform desktop apps.",
    },
    nav: {
      skip: "Skip to main content",
      brandSub: "RESEARCH ASSISTANT",
      pipeline: "Pipeline",
      capabilities: "Capabilities",
      architecture: "Architecture",
      download: "Download",
      changelog: "Releases",
      github: "GitHub",
      ctaDownload: "Download",
      langToggleAria: "Switch language to Chinese",
      themeToggleAria: "Toggle light or dark theme",
      menuAria: "Open navigation menu",
      themeLight: "Light",
      themeDark: "Dark",
    },
    hero: {
      eyebrowBadge: "Open Source · Local-First · MIT License",
      titleLine1: "Your Local-First",
      titleAccent: "Research Brain",
      subtitle:
        "An open-source AI desktop workspace built for interdisciplinary researchers. Unify literature discovery, deep reading, code & GPU orchestration, publication figures, citation auditing, and rebuttal workflows—privately on your own machine.",
      primaryCtaFallback: "Download Desktop App",
      primaryCtaMac: "Download for macOS (.dmg)",
      primaryCtaWin: "Download for Windows (.msi)",
      primaryCtaLinux: "Download for Linux (.tar.gz)",
      secondaryCta: "Source & Documentation",
      releaseMetaPrefix: "Latest release",
      allPlatformsLink: "All platforms & run from source →",
      stats: [
        { value: "191+", label: "Built-in Skills", sub: "Across 17 scientific & engineering domains" },
        { value: "7 Stages", label: "End-to-End Pipeline", sub: "Discover → Read → Code/GPU → Write → Submit" },
        { value: "100%", label: "Local-First Privacy", sub: "Ollama local LLMs · Telemetry off by default" },
        { value: "3 OS", label: "Desktop Installers", sub: "Native builds for macOS, Windows & Linux" },
      ],
      previewWindowTitle: "Nexus — AI Project Workspace",
      previewStatus: "Localhost · 127.0.0.1:7860",
      previewTabs: [
        {
          id: "reading",
          label: "Reading & Audit",
          badge: "C3 Audit",
          sidebarTitle: "Active Project · Speculative Decoding",
          sidebarItems: [
            { title: "Today's Research Briefing", meta: "3 papers ingested", active: false },
            { title: "Reading Workbench · 3-State", meta: "DPR semantic index", active: true },
            { title: "Paper Studio · LaTeX Audit", meta: "14 claims verified", active: false },
            { title: "GPU Ablation Matrix", meta: "M4 Pro + cluster", active: false },
          ],
          panelHeader: "Paper Studio · Live Claim & Citation Audit",
          panelTag: "C3 Fact-Checking",
          excerptLabel: "Manuscript Draft · Section 3.2 (methodology.tex)",
          excerptText:
            "\"Under long-context decoding, tree-based speculative verification achieves up to 2.4× throughput speedup while preserving the exact target distribution [Leviathan et al., 2023; Miao et al., 2024].\"",
          checks: [
            {
              status: "verified",
              badge: "Verified",
              source: "Leviathan et al., ICML 2023 · §4.1",
              detail: "Table 2 confirms exact distribution preservation and 2.0×–3.4× speedup range.",
            },
            {
              status: "verified",
              badge: "Citation Match",
              source: "Miao et al., ASPLOS 2024 (SpecInfer)",
              detail: "BibTeX key, author list, and tree-attention verification claim align accurately.",
            },
            {
              status: "caution",
              badge: "Scope Note",
              source: "Condition Guard",
              detail: "Consider explicitly stating batch size = 1 and precision (BF16 / Q4_K_M).",
            },
          ],
        },
        {
          id: "pipeline",
          label: "Code ⇄ GPU",
          badge: "7-Stage",
          sidebarTitle: "Cross-Workbench Context",
          sidebarItems: [
            { title: "01 Discover · arXiv Daily", meta: "1,152 indexed papers", active: false },
            { title: "04 Code & Experiment Studio", meta: "Python sandbox", active: true },
            { title: "05 Scientific Figures", meta: "Colorblind-safe SVG", active: false },
            { title: "07 Submission & Rebuttal", meta: "Reviewer matrix", active: false },
          ],
          panelHeader: "Experiment Tracker · Code ⇄ GPU Sync",
          panelTag: "Reproducible Runs",
          excerptLabel: "Latest Ablation Batch · exp_2026_12_03_ablation",
          excerptText:
            "Baseline and ablation runs are logged to local SQLite with figure scripts and manuscript metric references kept in sync.",
          metrics: [
            { name: "Baseline (FP16)", score: "74.2", latency: "42.6 ms", delta: "ref", tone: "neutral" },
            { name: "Ours + Tree Verify", score: "74.3", latency: "18.1 ms", delta: "2.35× faster", tone: "good" },
            { name: "Ours + Adaptive K", score: "74.5", latency: "16.4 ms", delta: "2.60× faster", tone: "good" },
          ],
        },
        {
          id: "quota",
          label: "Quota & Engines",
          badge: "M34 CLI",
          sidebarTitle: "Model & Engine Pools",
          sidebarItems: [
            { title: "Ollama · Qwen3-27B", meta: "Local · $0 cost", active: true },
            { title: "Codex App Server", meta: "Code & review pool", active: false },
            { title: "Claude / Gemini Relay", meta: "Writing & reasoning", active: false },
            { title: "M34 Custom CLI Engines", meta: "Pi / Hermes", active: false },
          ],
          panelHeader: "Quota Command Center · Multi-Pool Relay",
          panelTag: "Relay & Budget",
          excerptLabel: "Priority routing · Local-first privacy with automatic quota failover",
          excerptText:
            "Dispatch tasks across local Qwen3 models, cloud pools, or custom CLI runners, paired with a scheduled nightly paper ingestion window.",
          pools: [
            { name: "Local Ollama (Qwen3-27B Q4_K_M)", meta: "Private · $0/token", pct: 28, state: "Primary" },
            { name: "Codex / OpenAI Relay Pool", meta: "Code & refactoring", pct: 54, state: "Ready" },
            { name: "Nightly Paper Ingest Window", meta: "Auto-ingest at 02:30", pct: 82, state: "Active" },
          ],
        },
        {
          id: "bridge",
          label: "Feishu Bridge",
          badge: "Bridge",
          sidebarTitle: "Mobile Twin & Automations",
          sidebarItems: [
            { title: "Feishu QR One-Click Setup", meta: "WebSocket daemon", active: true },
            { title: "Daily AI Research Briefing", meta: "Interactive cards", active: false },
            { title: "Daily Todos & Calendar", meta: "All-project insight", active: false },
            { title: "Mobile /model Switching", meta: "Remote dispatch", active: false },
          ],
          panelHeader: "Feishu Research Twin · Mobile Briefing",
          panelTag: "Proactive C8",
          excerptLabel: "08:30 Daily Briefing Card (auto-synthesized across active projects)",
          excerptText:
            "\"6 high-relevance arXiv papers ingested overnight (top score 0.91); Project A ablation completed; 2 rebuttal checks due today—reply /brief or /model to continue.\"",
          checks: [
            {
              status: "verified",
              badge: "Global Project Insight",
              source: "Research Harness",
              detail: "Queries active and archived projects, stages, and todos even without binding a single project.",
            },
            {
              status: "verified",
              badge: "Local Security Boundary",
              source: "Local Origin Guard",
              detail: "Masked API credentials, safe env whitelisting, and localhost-only guardrails.",
            },
          ],
        },
      ],
    },
    pipeline: {
      eyebrow: "7-STAGE RESEARCH PIPELINE",
      title: "One Connected Workspace Across All 7 Research Stages",
      subtitle:
        "Stop fragmenting context across browsers, PDF readers, terminals, plotting scripts, and LaTeX editors. Every stage shares one project memory and citation graph.",
      skillsLabel: "Representative Skills",
      commandLabel: "Example Command",
      stages: [
        {
          step: "01",
          short: "Discover",
          title: "Literature Discovery & Nightly Auto-Ingest",
          summary:
            "Search arXiv, Semantic Scholar, HuggingFace, and your local DPR semantic library. The M32 nightly ingest window fetches new papers automatically and builds previewable ingestion reports.",
          highlights: [
            "Hybrid SQLite FTS5 + dense semantic search supporting bilingual queries",
            "Configurable nightly paper cap with one-click manual pull & report preview",
            "Daily arXiv monitors directly archived into your local knowledge base",
          ],
          skills: ["arxiv_search", "semantic_scholar", "hf_hub_search", "arxiv_daily"],
          command: "python3 -m core skills run arxiv_daily --topic \"speculative decoding\"",
        },
        {
          step: "02",
          short: "Read",
          title: "3-State Reading Workbench & Synthesis",
          summary:
            "Switch seamlessly across paper views in Reading Workbench—parse PDF structure, tables, equations, and references while capturing notes directly into project memory.",
          highlights: [
            "Structured PDF parsing with clean BibTeX and Markdown normalization",
            "Side-by-side methodology, assumption, and limitation comparisons",
            "Annotations stay linked to downstream ideation and Paper Studio drafts",
          ],
          skills: ["pdf_parser", "paper_summarizer", "bibtex_manager", "paper_review"],
          command: "/read --compare method,ablation,limitations @paperA @paperB",
        },
        {
          step: "03",
          short: "Ideate",
          title: "Structured Ideation & Agent Roundtable",
          summary:
            "Convene specialized subagent roundtables over your literature notes to stress-test hypotheses, surface counter-arguments, and formulate falsifiable experiment plans.",
          highlights: [
            "Multi-agent roundtable workbench with cross-model critique",
            "De-duplicated ideation log to keep project workspaces signal-rich",
            "Direct handoff from hypothesis tree to reproducible code tasks",
          ],
          skills: ["ideation_workbench", "agent_roundtable", "causal_reasoner", "workflow_recommender"],
          command: "/squad --roles \"Method Architect, Skeptical Reviewer\" \"Stress-test hypothesis\"",
        },
        {
          step: "04",
          short: "Code ⇄ GPU",
          title: "Code Workbench & GPU Cluster Sync",
          summary:
            "Move smoothly between local sandboxes and remote lab GPU clusters—reproduce baselines, inspect Git diffs, track experiment runs, and feed verified numbers downstream.",
          highlights: [
            "Built-in Python sandbox, lint, test runner, and code reproduction flows",
            "Integrates Codex App Server and M34 custom CLI coding engines",
            "Experiment metrics sync back into project context for figures & prose",
          ],
          skills: ["code_reproduce", "python_sandbox", "git_diff", "benchmark_runner"],
          command: "/exp compare --baseline run_01 --candidate run_04 --metrics acc,latency",
        },
        {
          step: "05",
          short: "Visualize",
          title: "Publication-Ready Scientific Figures",
          summary:
            "Generate venue-ready figures directly from tracked experiment runs with colorblind-safe palettes, legible typography, and consistent multi-panel layouts.",
          highlights: [
            "Data-driven plotting eliminates manual transcription mistakes",
            "Supports ablation comparisons, confidence bands, and vector exports",
            "Figure captions stay grounded in verified run metadata",
          ],
          skills: ["experiment_viz", "experiment_compare", "image_format", "report_generator"],
          command: "/figure --style academic --palette colorblind-safe --data runs/ablation.csv",
        },
        {
          step: "06",
          short: "Write & Audit",
          title: "Paper Studio & LaTeX Citation Auditing",
          summary:
            "Draft and refine LaTeX manuscripts inside Paper Studio with integrated C3 Fact-Checking and LaTeX Audit—verifying every claim against cited primary sources.",
          highlights: [
            "7-module C3 engine: citation graph, consistency check, hallucination guard",
            "Automated LaTeX compilation and BibTeX integrity verification",
            "Auditable claim-by-claim evidence trail before submission",
          ],
          skills: ["latex_compile", "citation_check", "latex_templates", "hallucination_detector"],
          command: "/audit-latex paper/main.tex --verify-citations --check-numbers",
        },
        {
          step: "07",
          short: "Submit",
          title: "Submission Rebuttal & Group Talks",
          summary:
            "Navigate peer review and lab meetings with a dedicated Submission & Rebuttal workspace plus cross-project slide/PPTX briefing views.",
          highlights: [
            "Structured reviewer-comment tracker mapped to evidence and revisions",
            "Presentation & PPTX workbench with cross-project switching",
            "Single source of truth across manuscript, experiments, and slides",
          ],
          skills: ["submission_rebuttal", "meeting_brief", "weekly_report", "markdown_render"],
          command: "/rebuttal --reviews reviews.md --link-experiments runs/latest",
        },
      ],
    },
    capabilities: {
      eyebrow: "CORE CAPABILITIES",
      title: "Engineered for Serious Research Workflows",
      subtitle:
        "More than a chat wrapper—a modular local research OS uniting a skill registry, multi-phase agent orchestrator, 3-tier memory, and hardened security boundaries.",
      bento: [
        {
          tag: "C3 FACT-CHECKING",
          title: "Citation Graph & Fact-Checking Engine",
          desc: "Seven specialized modules—citation_graph, consistency_checker, hallucination_detector, and false-positive control—ground every claim in verifiable primary sources.",
          pills: ["Citation Graph", "Hallucination Guard", "LaTeX Audit", "Evidence Trail"],
        },
        {
          tag: "MULTI-ENGINE & QUOTA",
          title: "Local LLMs + Multi-Pool Quota Hub",
          desc: "Tuned for local Ollama models (e.g. Qwen3 on Apple Silicon 48GB) while orchestrating OpenAI / Codex, Claude, Gemini, MiniMax, and M34 custom CLI runners with automatic failover.",
          pills: ["Local Ollama", "Codex / Claude", "Custom CLI", "Budget Relay"],
        },
        {
          tag: "3-TIER MEMORY & DPR",
          title: "3-Tier Memory & Hybrid Paper Index",
          desc: "ShortTerm session state, MidTerm project memory, and LongTerm user profile augmented with conflict detection, decay, SQLite FTS5, and DPR semantic paper retrieval.",
          pills: ["Short / Mid / Long", "Conflict Guard", "SQLite FTS5", "DPR Semantic"],
        },
        {
          tag: "PROACTIVE & BRIDGE",
          title: "Cross-Platform Bridge & Briefings",
          desc: "One-click Feishu QR setup with a persistent WebSocket mobile twin—interactive briefing cards, daily todos, /model switching—plus extensible Slack, Discord & Telegram hooks.",
          pills: ["Feishu QR Twin", "Daily Briefings", "Nightly Ingest", "Multi-Bridge"],
        },
        {
          tag: "SECURITY & PRIVACY",
          title: "Localhost Security Boundary by Default",
          desc: "Strict localhost CORS whitelist, full secret masking across search and model APIs, whitelisted CLI environments, telemetry disabled by default, and full MIT open-source transparency.",
          pills: ["Local Origin Guard", "Secret Masking", "Env Whitelist", "MIT License"],
        },
        {
          tag: "ORCHESTRATOR C2–C10",
          title: "9 Agent Sub-Phases & Workflow Sandbox",
          desc: "~70 modular agent components covering CoT / ReAct / Plan-Execute, semantic skill routing, YAML workflow sandboxes, proactive monitors, and cross-session learning.",
          pills: ["~70 Agent Modules", "YAML Workflows", "Semantic Router", "3,800+ Tests"],
        },
      ],
      skillsTitle: "191+ Built-in Skills Explorer (17 Domains)",
      skillsSubtitle:
        "Browse real built-in skills by discipline, or author your own via declarative YAML specs and the Plugin SDK.",
      allDomainsLabel: "Featured All",
      domains: [
        {
          id: "research",
          label: "Research (16+)",
          items: [
            "arxiv_search", "pdf_parser", "latex_compile", "citation_check",
            "paper_summarizer", "paper_review", "code_reproduce", "github_search",
            "semantic_scholar", "hf_hub_search", "hf_dataset_loader", "bibtex_manager",
            "report_generator", "benchmark_runner", "experiment_compare", "arxiv_daily",
          ],
        },
        {
          id: "data",
          label: "Data & SQL (10)",
          items: [
            "sqlite_query", "sqlite_schema", "postgres_query", "postgres_inspect",
            "mysql_query", "mysql_schema", "duckdb_query", "duckdb_export",
            "parquet_ops", "parquet_meta",
          ],
        },
        {
          id: "coding",
          label: "Coding (11)",
          items: [
            "git_log", "git_diff", "regex_test", "json_format",
            "yaml_format", "toml_format", "diff_apply", "lint_runner",
            "test_runner", "code_metrics", "python_sandbox",
          ],
        },
        {
          id: "math",
          label: "Math & SciPy (8)",
          items: [
            "matrix_calc", "numeric_integrate", "numpy_advanced", "ode_solve",
            "probability_calc", "scipy_optimize", "sympy_calculus", "sympy_solve",
          ],
        },
        {
          id: "web",
          label: "Web & Feeds (5)",
          items: ["web_search", "web_scrape", "hn_monitor", "reddit_monitor", "rss_monitor"],
        },
        {
          id: "office",
          label: "Writing & Office (6)",
          items: [
            "latex_templates", "markdown_render", "calendar_event",
            "calendar_parse", "email_draft", "email_template",
          ],
        },
        {
          id: "media",
          label: "Multimedia (5)",
          items: ["audio_extract", "audio_transcribe", "html_to_markdown", "image_format", "image_resize"],
        },
        {
          id: "experiment",
          label: "Experiments (2+)",
          items: ["experiment_viz", "experiment_compare"],
        },
        {
          id: "finance",
          label: "Finance (7)",
          items: ["budget", "compound_interest", "crypto_quote", "financial_report", "ledger", "loan", "portfolio"],
        },
      ],
    },
    architecture: {
      eyebrow: "SYSTEM ARCHITECTURE & COMPARISON",
      title: "A Cleanly Layered Local Research OS",
      subtitle:
        "PyWebView desktop shell + FastAPI control plane + C2–C10 agent orchestrator + SQLite/DPR local storage with zero mandatory cloud lock-in.",
      diagramLabels: {
        layer1Title: "Interface & Bridge Layer",
        layer1Sub: "PyWebView Desktop App (CSS @layer Light/Dark) · CLI · Feishu WebSocket Twin",
        layer2Title: "Control Plane & Orchestrator",
        layer2Sub: "FastAPI (86+ Routes · Local Origin Guard) · C2–C10 Agents (~70 Modules) · Quota Command Center",
        layer3Title: "Skills & Execution Layer",
        layer3Sub: "191+ Skills Registry · YAML Workflow Engine · Python Sandbox · Plugin SDK",
        layer4Title: "Models & Local Knowledge Layer",
        layer4Sub: "Ollama Local LLMs / Multi-Cloud Relay / Custom CLI · 3-Tier Memory · SQLite FTS5 + DPR Index",
      },
      compareTitle: "How Nexus Compares",
      compareHeaders: ["Solution", "Runtime", "Research Depth", "Key Difference"],
      compareRows: [
        {
          name: "Nexus (Research Assistant)",
          mode: "Local-first + optional multi-pool relay",
          depth: "7-stage pipeline + C3 audit + DPR",
          diff: "Private, zero marginal local cost, open-source end-to-end",
          highlight: true,
        },
        {
          name: "Cloud Office Assistants (e.g. WorkBuddy)",
          mode: "Cloud-only SaaS",
          depth: "General productivity",
          diff: "Data leaves device; lacks paper index & experiment loops",
          highlight: false,
        },
        {
          name: "Cloud Research Tools (Elicit / SciSpace)",
          mode: "Cloud subscription",
          depth: "Search & reading focus",
          diff: "Disconnected from local code, GPU clusters & LaTeX editing",
          highlight: false,
        },
        {
          name: "Local Chat Clients (Cherry Studio)",
          mode: "Local API aggregator",
          depth: "General multi-model chat",
          diff: "No 7-stage research workbench, citation audit, or 3-tier memory",
          highlight: false,
        },
      ],
    },
    download: {
      eyebrow: "DOWNLOAD & QUICK START",
      title: "Install the Desktop App or Run from Source",
      subtitle:
        "Cross-platform artifacts are built by GitHub Actions and published to GitHub Releases; this page automatically hydrates the latest release.",
      recommendedBadge: "Recommended for your OS",
      releaseLoading: "Syncing latest release from GitHub…",
      releaseLivePrefix: "Synced live with GitHub Release",
      releaseFallbackPrefix: "Showing bundled release metadata",
      allReleasesBtn: "View all releases & SHA-256 digests",
      macTitle: "macOS",
      macSpec: "Apple Silicon (M1–M4) · macOS 12.0+",
      macDesc:
        "Self-contained bundle with Python runtime and offline reading support—no separate environment setup required. Ideal with local Ollama on Apple Silicon.",
      macBtn: "Download .dmg Installer",
      macNoteTitle: "First-launch note (ad-hoc signed build)",
      macNoteBody:
        "Drag Nexus.app into /Applications first. If macOS Gatekeeper blocks an unsigned build, clear the quarantine attribute once and re-open:",
      winTitle: "Windows",
      winSpec: "Windows 10 / 11 (x64)",
      winDesc:
        "Available as a standard WiX MSI installer, setup wizard EXE, or zero-install portable archive.",
      winBtn: "Download .msi Installer",
      winAltExe: "EXE Setup",
      winAltZip: "Portable (.zip)",
      linuxTitle: "Linux",
      linuxSpec: "x86_64 Distributions",
      linuxDesc:
        "Self-contained archive suited for Linux research workstations and headless lab servers.",
      linuxBtn: "Download .tar.gz Archive",
      linuxAltGuide: "Run from source",
      quickstartTitle: "Quick Start from Source",
      quickstartSubtitle: "Requires Python 3.10+ (Python 3.11 virtual environment recommended).",
      copyBtn: "Copy",
      copiedBtn: "Copied",
      tabs: [
        {
          id: "source",
          label: "Clone & Launch",
          code: `# 1. Clone the repository
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant

# 2. Install runtime dependencies
pip install -r requirements-app.txt

# 3. Start the local FastAPI backend (port 7860)
python3 -m app.backend.server

# 4. Launch the PyWebView desktop application
python3 -m app.app`,
        },
        {
          id: "cli",
          label: "CLI Commands",
          code: `# Inspect system status and health
python3 -m core status
python3 -m core health

# Explore 191+ built-in skills and agents
python3 -m core skills list
python3 -m core skills list --category research
python3 -m core agents list`,
        },
        {
          id: "test",
          label: "Run Gates & Tests",
          code: `# Static defect gate (Ruff)
ruff check .

# Process-isolated backend test suite (3,800+ tests)
make test

# Frontend unit & layout test suite (Node)
make test-frontend`,
        },
      ],
    },
    changelog: {
      eyebrow: "RECENT RELEASES & ROADMAP",
      title: "Transparent Engineering Milestones",
      subtitle:
        "Every release is backed by automated CI gates, regression reporting, and the Stage 4 RSI Evaluation Pyramid (L0–L5).",
      fullChangelog: "Read full CHANGELOG.md →",
      roadmapLink: "Explore Roadmap →",
      releases: [
        {
          version: "v1.1.3",
          date: "2026-12-03",
          title: "Quota Command Center Redesign, Nightly Paper Ingest & M34 Custom CLI",
          items: [
            "Added M32 nightly paper auto-ingestion with one-click pull and inline knowledge-base report previews",
            "Added M34 custom CLI engine integration (Pi / Hermes) across chat, workbenches, squads, and Feishu /model",
            "Redesigned the 4-pool Quota Command Center with live meters, collapsible policy drawer, and local countdowns",
          ],
        },
        {
          version: "v1.1.2",
          date: "2026-12-03",
          title: "Runtime Popover & Engine Switcher Visual Polish",
          items: [
            "Refined the top-bar runtime popover with live health indicators, monospace model pills, and full-width engine cards",
            "All 14 workbench entries render cleanly on single lines across both light and dark themes",
          ],
        },
        {
          version: "v1.1.0",
          date: "2026-12-03",
          title: "Security Hardening, 7-Stage Research UX Overhaul & Full-Loop Release",
          items: [
            "Hardened localhost CORS origin checks, API key masking, and whitelisted CLI environments",
            "Shipped 6-layer CSS @layer design system, LaTeX Audit in Paper Studio, and 3-state Reading Workbench",
            "Integrated OpenAI / Codex App Server, Feishu QR mobile twin, multi-pool scheduler, and agent roundtables",
          ],
        },
      ],
      pyramidTitle: "RSI Evaluation Pyramid (Stage 4 In Progress)",
      pyramidLevels: [
        { level: "L5", title: "Beyond Human", desc: "Novel cross-disciplinary scientific discovery", active: false },
        { level: "L4", title: "Autonomous Decisions", desc: "Complex reasoning, planning & self-reflection", active: true },
        { level: "L3", title: "Tool Orchestration", desc: "Multi-skill chaining, retrieval & sandbox execution", active: true },
        { level: "L2", title: "Instruction Following", desc: "Structured single-task execution & schema fidelity", active: true },
        { level: "L1", title: "Core Response", desc: "Low-latency local Q&A and memory recall", active: true },
      ],
    },
    footer: {
      tagline: "Local-First Second Brain for Researchers · Open-Source AI Project Workspace",
      license:
        "Released under the MIT License. Local LLM weights follow their respective licenses (e.g. Apache 2.0 for Qwen).",
      colProject: "Project",
      colDocs: "Docs & Community",
      colCredits: "Built With",
      links: {
        repo: "GitHub Repository",
        releases: "Releases & Installers",
        issues: "Report Issue / Feedback",
        changelog: "Changelog",
        readme: "Project README",
        installMac: "macOS Install Guide",
        contributing: "Contributing Guide",
        licenseFile: "MIT License",
      },
      bottomLeft: "Nexus · Research Assistant — Local-First Open Source Research Workspace",
      bottomRight: "Automatically built & deployed via GitHub Pages",
    },
    notFound: {
      title: "Page Not Found · 404",
      desc: "The page you are looking for may have moved or does not exist on this site.",
      cta: "Back to Nexus Homepage",
    },
  },
};
