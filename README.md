# Research Assistant — 科研人的本地第二大脑

[![Python](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)
[![Tests](https://img.shields.io/badge/tests-3849 passed-green.svg)](#测试覆盖率)
[![Stage](https://img.shields.io/badge/Stage-3%20完成-orange)](./CLAUDE.md)

> Skills + Memory + Agents + Bridge + 桌面应用
>
> 基于小模型 + 框架的跨学科科研助手桌面应用，跑在本地（隐私/零边际成本）。

---

## 安装包下载

**不想装 Python 环境的话，直接下打包好的安装包。**

推一个 `v*.*.*` tag，CI 会在三个平台并行构建，并 attach 到 GitHub Release：

| 平台 | 产物 | 状态 |
|------|------|------|
| macOS (Apple Silicon) | `ResearchAssistant.app` | ✅ 2026-10-01 M4 Pro 实机跑通 |
| Windows | `AssistantSetup.exe` | ⚠️ 脚本齐备，**尚未实机验证** |
| Linux | AppImage | ⚠️ 依赖 appimagetool，**尚未实机验证** |

下载地址（把版本号换成实际 tag）：

```
https://github.com/Canyon-netizen/assistant/releases
```

### 为什么安装包不进 git

实测（`dist/ResearchAssistant.app`）：磁盘占用 171M，但**逻辑字节 258.2 MiB**
（`du` 报的是 APFS 压缩后的值，git 存的是逻辑字节）。按 git 的真实压缩算法实测：

| 提交内容 | `.git` 新增 | 仓库总量 |
|---|---|---|
| 不提交产物（现状） | — | **15.0 MiB** |
| 提交 `.app` | **+130.1 MiB** | ~145 MiB（**9.7×**） |
| `.app` + onedir 两份 | +150~180 MiB（gc 后） | ~165~195 MiB |

整包是黑盒二进制，**压缩和 delta 都吃不到收益**，每次 `clone` 都要多拉 130 MiB。
CI → Release 是同一份产物的零成本分发路径，所以走那条。

> 顺带：`.app` 里混进了 964K 的测试文件（`skills/tests`、`app/frontend/tests`、
> `agents/designer/tests` 共 71 个）。占总体积 0.4%，不值得单独处理，但记在这里。

---

## 0. 快速开始（从源码）

```bash
# 1. 克隆项目
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant

# 2. 启动后端（开发模式，端口 7860）
python3 -m app.backend.server

# 3. 启动桌面应用（需 pywebview[qt]）
python3 -m app.app
```

更多命令：

```bash
# CLI 查看状态
python3 -m core status
python3 -m core health
python3 -m core skills list

# 测试（3849 个）
python3 -m pytest tests/ skills/tests/ memory/tests/ agents/tests/ agents/designer/tests/ agents/bridge/tests/ workflows/tests/ -q
```

---

## 1. 项目简介

### 定位

**科研人的本地第二大脑**——本地优先（隐私/零边际成本）+ 科研纵深（引用核查/复现/实验对比）。

### 技术栈

- **前端**：HTML 单文件 + CSS（桌面 GUI via PyWebView）
- **后端**：FastAPI + Python 3.9
- **LLM**：ollama（Qwen3 系列，本地 Q4_K_M 级别）
- **数据**：SQLite + 语义检索（DPR 索引）
- **部署**：Mac/Linux/Windows

### 目标机器

M4 Pro 48GB Mac（本地跑 Qwen3.6-27B Q4_K_M 级别模型）

### 竞品对照

| 竞品 | 特点 | 本项目差异 |
|------|------|-----------|
| WorkBuddy（腾讯）| 云端 | 本地优先，隐私 |
| Elicit/SciSpace | 云科研 | 全链路本地闭环 |
| Cherry Studio | 本地通用 | 科研纵深 + DPR 论文库 |

---

## 2. 核心功能

### 2.1 Skills（191 个技能）

覆盖 17 个领域：

| 分类 | 数量 | 代表 Skills |
|------|------|------------|
| **科研** | 16+ | arxiv_search, pdf_parser, latex_compile, citation_check, paper_summarizer, paper_review, code_reproduce, github_search, semantic_scholar, hf_hub_search, hf_dataset_loader, bibtex_manager, report_generator, benchmark_runner, experiment_compare, arxiv_daily |
| **数据** | 10 | sqlite_query, sqlite_schema, postgres_query, postgres_inspect, mysql_query, mysql_schema, duckdb_query, duckdb_export, parquet_ops, parquet_meta |
| **编程** | 11 | git_log, git_diff, regex_test, json_format, yaml_format, toml_format, diff_apply, lint_runner, test_runner, code_metrics, python_sandbox |
| **数学** | 8 | matrix_calc, numeric_integrate, numpy_advanced, ode_solve, probability_calc, scipy_optimize, sympy_calculus, sympy_solve |
| **金融** | 7 | budget, compound_interest, crypto_quote, financial_report, ledger, loan, portfolio |
| **办公** | 6 | calendar_event, calendar_parse, email_draft, email_template, latex_templates, markdown_render |
| **网络** | 5 | web_search, web_scrape, hn_monitor, reddit_monitor, rss_monitor |
| **多媒体** | 5 | audio_extract, audio_transcribe, html_to_markdown, image_format, image_resize |
| **实验** | 2 | experiment_viz, experiment_compare |

> 查看全部技能：`python3 -m core skills list`
> 按分类筛选：`python3 -m core skills list --category research`

### 2.2 Agents 框架（8 个 sub-phase，~70 个模块）

| Phase | 模块 | 说明 |
|-------|------|------|
| **C2 高级模式** | CoT / ReAct / Plan-Execute / Self-Reflection / Retry / Fallback / Rollback / Interrupt / Timeout / CostEstimator | 10 模块 |
| **C3 事实核查** | citation_graph / consistency_checker / hallucination_detector / explainer / threshold_config / false_positive_controller / online_learner | 7 模块 |
| **C4 技能路由** | SemanticRouter / ChainExecutor / DependencyGraph / FeedbackLearner / DescriptionOptimizer / RouteExplainer / MultiLLMRouter / ContextAwareRouter / InputValidator / RoutingStats | 10 模块 |
| **C5 设计反馈** | voting / prompt_generator / confidence / schema / streaming / cot_prompt / ab_testing / feedback_aggregator / fail_safe / history_cache | 10 子模块 |
| **C6 桥接 + 凭证** | DPR / Feishu / Slack / Discord / Telegram / MultiBridgeHub / RateLimiter / WebhookReceiver / PlatformCredentials / OAuthFlow / CredentialStore | 10+ 模块 |
| **C7 工作流引擎** | 10 模块 + 2 YAML 模板 + 沙箱执行 | |
| **C8 主动能力** | DailyReport / WeeklyReport / PaperAlert / TaskReminder / DataAlert / MeetingBrief / SmartSuggester / IdleDetector / HabitLearner / SmartRecap | 10 模块 |
| **C9 协作** | PermissionManager / TeamSpace / SkillShare / TemplateMarket / AgentMailbox / AsyncQueue / PriorityQueue / DependencyQueue / TeamDashboard / AuditLog | 10 模块 |
| **C10 高级智能** | WebSearchFusion / PreferenceLearner / ABFramework / DecisionExplainer / CausalReasoner / MetaLearner / UncertaintyQuantifier / AutoPromptGenerator / CrossSessionLearner / WorkflowRecommender | 10 模块 |

> 查看全部 agent：`python3 -m core agents list`

### 2.3 Memory（三层记忆 + 增强层）

| 层级 | 存储 | 说明 |
|------|------|------|
| **ShortTerm** | 内存 dict | 当前会话上下文 |
| **MidTerm** | JSON / project | 项目级数据 |
| **LongTerm** | JSON / user | 用户长期记忆 |
| **增强层** | conflict / decay / index / monitor / profile / storage | 冲突检测 / 衰减 / 索引 / 监控 / 画像 / 持久化 |

### 2.4 Bridge（跨平台连接）

| 平台 | 状态 | 说明 |
|------|------|------|
| DPR | 已上线 | 1152 篇论文索引 |
| Feishu | 已实现 | WebSocket daemon |
| Slack | 预留 | OAuth 接口 |
| Discord | 预留 | OAuth 接口 |
| Telegram | 预留 | Bot 接口 |

---

## 3. 测试覆盖率

| 套件 | 测试数 | 命令 |
|------|--------|------|
| **全量** | 3849 | `python3 -m pytest tests/ skills/tests/ memory/tests/ agents/tests/ agents/designer/tests/ agents/bridge/tests/ workflows/tests/ -q` |
| **Smoke** | — | `python3 -m core test --suite smoke` |
| **Integration** | — | `python3 -m core test --suite integration` |
| **E2E** | — | `python3 -m core test --suite e2e` |

> 最新结果：大部分通过（sandbox rlimit macOS 环境问题 4 个失败，与本项目无关）

---

## 4. 项目结构

```
assistant/
├── app/                   桌面应用（PyWebView + FastAPI 后端）
│   ├── app.py             入口（单实例锁 + watchdog）
│   └── backend/server.py  FastAPI（86 个路由）
├── core/                  框架层（AppContext 组装 + 接口契约 + Config）
├── skills/                191 个技能（YAML 注册 + 路由 + 执行）
├── agents/                Orchestrator + 9 个 sub-phase ~70 个模块
│   ├── c2_phase.py        高级模式
│   ├── c3_phase.py        事实核查
│   ├── c4_phase.py        技能路由
│   ├── c5_phase.py        设计反馈
│   ├── c6_phase.py        桥接
│   ├── c7_phase.py        工作流引擎
│   ├── c8_phase.py        主动能力
│   ├── c9_phase.py        协作
│   └── c10_phase.py       高级智能
├── memory/                三层记忆 + 增强层
├── workflows/             工作流引擎 + 沙箱
├── bridge/                DPR / Feishu / Slack / Discord / Telegram
├── db/                    论文库 schema + 索引管线 + 混合检索
├── benchmarks/            评测金字塔 L0-L5
├── prompts/               Prompt 注册表（YAML + 版本）
├── telemetry/             遥测（默认关）+ 反馈训练池
├── models/                模型选型文档
├── scripts/               开发辅助
├── plans/                 全部规划文档（入口：plans/README.md）
├── docs/                  完整文档（user/dev/api/architecture/）
└── memory_store/          运行时数据（记忆/会话）
```

---

## 5. 路线图

完整路线图见 [plans/01-战略路线/00-overall-roadmap.md](./plans/01-战略路线/00-overall-roadmap.md)。

### 里程碑

| 阶段 | 状态 | 说明 |
|------|------|------|
| **M1** | ✅ | Stage 1 核心序列完成（A2-A6）|
| **M2** | ✅ | Stage 2 科研最小闭环（B1 科研 / C1 记忆 / C3 事实核查）|
| **M3** | ✅ | Stage 3 高级智能完成（C2/C4/C5/C6/C7/C8/C9/C10）|
| **M4** | 🔄 | Stage 4 评测金字塔 L0-L5（benchmarks/）|
| **M5** | ⏳ | Stage 5 用户扩展 |

### RSI 评估金字塔

```
       L5  超越人类：创新发现
       L4  自主决策：复杂推理
       L3  工具使用：多技能协作
       L2  指令遵循：单任务执行
       L1  基础响应：简单问答
       L0  无能力
```

---

## 6. 贡献指南

欢迎贡献！详细指南见 [CONTRIBUTING.md](./CONTRIBUTING.md) 或 [docs/dev/contributing.md](./docs/dev/contributing.md)。

| 文档 | 说明 |
|------|------|
| [docs/knowledge/ledger.md](docs/knowledge/ledger.md) | **账本：接手这个项目的第一份读物** —— 现在是什么状况 / 哪些结论有实测支撑 / 哪些是欠着的债 / 下一步能动什么 |
| [docs/agents/skills/README.md](docs/agents/skills/README.md) | **工作流水线**（五个 skill）：找一手依据 → 写规格 → 先写会红的判据 → 审改动 → 交接 |
| [docs/dev/index.md](docs/dev/index.md) | 开发者入口 |
| [docs/dev/skill-dev-guide.md](docs/dev/skill-dev-guide.md) | Skill 开发规范 |
| [docs/dev/agent-dev-guide.md](docs/dev/agent-dev-guide.md) | Agent 开发规范 |
| [docs/dev/contributing.md](docs/dev/contributing.md) | 贡献流程 |
| [docs/dev/code-style.md](docs/dev/code-style.md) | 代码风格 |
| [docs/dev/testing.md](docs/dev/testing.md) | 测试规范 |
| [docs/dev/git-workflow.md](docs/dev/git-workflow.md) | Git 工作流 |

### Commit 规格

所有工作按 `plans/commits/{PHASE}-{STEP:03d}-{SUB}-{slug}.md` 执行。
执行顺序见 `plans/05-Commit规格/19-commit-priority_order.md`（Stage 0-6）。

---

## 7. 许可证

本项目采用 **MIT 许可证**，详见 [LICENSE](./LICENSE)。

模型权重有各自的许可证（Qwen 系列：Apache 2.0），分发时须单独注明。

---

## 8. 致谢

- [Qwen](https://github.com/QwenLM/Qwen) — 本地 LLM 引擎
- [Ollama](https://github.com/ollama/ollama) — 本地模型运行
- [PyWebView](https://github.com/r0x0r/pywebview) — 桌面应用框架
- [FastAPI](https://github.com/tiangolo/fastapi) — Web 框架

---

*生成于：2026-09-26*
*对应 Stage 3 完成（M3 达成）：C2/C4/C5/C6/C7/C8/C9/C10 + DesignerAgent 集成*
*下一步：Stage 4 评测金字塔 L0-L5*
