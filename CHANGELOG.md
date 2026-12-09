# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Conventional Commits](https://www.conventionalcommits.org/).

---

## [2.2.0] - 2026-12-09

### 科研与交互

- 在论文抽屉内读取本地全文和 PDF 摘录，保存结构化精读笔记，并核查引句出处。
- 在灵感工作台生成、比较和融合方案，在可展开的脑图里梳理父子节点。
- 科研雷达汇总方向迭代、科研发现和博客记录，发散提案经人工审批后可转为任务。
- 管理本机模型、下载队列、CLI 连通性和科研模块。后端异常退出后按退避策略恢复，界面提供端口冲突提示和手动重启。
- 在应用内检查版本，并在发送问题反馈前预览将提交的脱敏内容。工作台区分加载、失败和空数据，窄屏下的操作可换行。
- 修复方向迭代缓存复用和并发补位，限制轮次并使提案池只保留最终产物。安全门禁使用 Bandit 和 PyPA 依赖审计。

### Research and interaction

- Read saved paper text and PDF excerpts, save structured reading notes, and check quotations against their sources.
- Generate, compare and synthesize options in Ideas, and navigate brainstorms in an expandable tree.
- Review direction iterations, discoveries, and blog recommendations in Research radar. Approve a proposal to create a research task.
- Manage local models, downloads, CLI availability, and optional research features. The desktop app recovers its managed backend with backoff and reports port conflicts.
- Check for updates in the app and review redacted feedback before submitting it. Workbench tabs distinguish loading, errors, and empty results, with controls that wrap on narrow screens.
- Reuse iteration context and replenish available research slots, cap rounds, and retain only final proposals. Python security and dependency checks use Bandit and the PyPA advisory service.

### 打包与发布

- Windows x64 发布原生 Nexus Electron 安装程序，并在上传前离线验证内嵌科研后端。Windows 旧版安装格式作为候选草稿回退。
- Linux AppImage 和 tar 归档启动本机科研 API。可从源码启动浏览器工作台并连接同一数据目录。
- macOS 和 Windows 桌面安装包展示 Nexus 产品版本。三端发布草稿附带 `SHA256SUMS.txt`。

### Packaging and release

- Windows x64 builds a native Nexus Electron installer and checks the embedded research backend offline before upload. The draft can carry legacy Windows fallback packages.
- Linux AppImage and tar assets start the local research API. Run the browser workbench from source against the same data directory.
- macOS and Windows desktop apps report the Nexus product version. The release draft includes `SHA256SUMS.txt` for all uploaded assets.

---

## [2.1.0] - 2026-12-09 (彻底移除 7860 旧界面，原生 Electron 版 Nexus.app 统一工作台与 CI 切换)

### Features
- **彻底移除 7860 旧界面，统一至 Nexus 单一工作台（#111）**：删除 `app/frontend/` 历史静态页面与过时测试；`127.0.0.1:7860` 收敛为纯 API 科研后端（`GET /` 返回 JSON 状态而非旧版 HTML）。
- **原生 Electron 版 `Nexus.app`（`harness/apps/desktop`）**：支持通过 `packaging/macos/build_electron_app.sh` 构建原生 Electron 桌面应用，内嵌无头科研后端（`--backend-only`）与 17 工具 MCP 服务（`--mcp-server`），双击即用完整 Nexus 工作台且零系统 Python 依赖。
- **CI `Frontend Tests` 切换**：`Makefile` `test-frontend` 与 `.github/workflows/pr-gate.yml` 切换至 `harness/` 全套 Nexus Vitest 单测（`nexus-bridge`、`ui-nexus-workbench`、`llm-cli`、`ui-brand-nexus`）与 `typecheck`。

---

## [2.0.0] - 2026-12-08 (DeepSeek Harness + Nexus 单仓一体化融合、Phase 3/4 全量迁移与 7860 后端自动托管)

### Features
- **单仓一体化结构（#103）**：将 DeepSeek Harness 工作台内核完整并入 `harness/`（`@nexus/dsh-host-nexus-bridge`、`@nexus/dsh-client-ui-nexus-workbench`、`@nexus/dsh-llm-cli`、`@nexus/dsh-client-ui-brand-nexus`），直接定位同仓 Python 科研后端与 17 工具 `mcp_server/server.py`，消除跨目录依赖。
- **Phase 3 执行编排、知识资产与写作增强（#104）**：补齐 SuperAgent 总控与审批、权限策略与审计、多智能体小队、科研工作流、学术提示词库、期刊格式模板、个人长期记忆 CRUD、预算接力与 Token 效率、投稿自检与 Rebuttal、科研配图顾问与渲染、跨源文献去重与 BibTeX/配置导出。
- **7860 后端自动托管与统一启动入口（#105）**：新增 `NexusBackendSupervisor`（优先复用已在线 `127.0.0.1:7860` / `APP_PORT` / `general.server_port`，离线时剥离代理环境变量并以生产数据目录自动拉起，退出仅回收自身子进程）；新增 `app.app --backend-only --port` 无头后端模式与 `scripts/dev/start_nexus.sh` 统一启动脚本；支持本机 CLI 订阅（`codex-cli` / `minimax-cli`）、API Key 与 DeepSeek 官网账号三轨模型接入，并保持 `v1.3.0 -> v2.0.0` 数据平滑兼容。
- **开源致谢**：`harness/` 工作台内核基于 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（MIT License）深度定制演进。

---

## [1.3.0] - 2026-12-06 (Nexus v2 工作区与 7860 改版整合、能力中心生态、双层配额调度与安全清零)

### Features
- **Nexus v2 工作区与 7860 改版整合（#52、#55、#62/#63）**：Project-First 工作区与本机文件夹直连打开（`/api/research-projects/open-folder`）、精简侧栏与对话归档、独立自由思维风暴与双视图交互式脑图画布、任务关联对话与问答主题脑图（`conversation-map.js`）、4 档简明执行权限与可选功能模块开关、对话生成失败统一重试卡与「本轮详情」。
- **能力中心与本机科研技能生态（#62/#63）**：技能 ZIP 预览/导入/导出与配套文件留存、显式 `/skill` 单轮授权调用、5 项可本机运行的 ClawsGO 科研示例（稳健 OLS、合作网络中心性、Louvain/Leiden 对比、社区交互 HTML、立方和推导）、SVG 矢量流程图与 624 项科研工具/数据目录及本机 Ollama 模型清单。
- **双层防撞线配额调度与独立 AutoResearch（#49、#59）**：停用全库兜底池改为聚焦课题与新课题发散、支持每 API 5h + 周双层限额调度、三分区 API 自治档案表单与独立对话式 AutoResearch 会话筛选。

### Security & Reliability
- **批次 3 CodeQL 安全清零（#50、#57）**：前端 XSS/清洗、12 模块路径边界守卫、17 模块正则防回溯、17 路由异常栈脱敏、弱哈希与文件权限收敛，全仓 CodeQL 告警清零（0 Open）。
- **失效回环代理清理与探测证据加固（#60/#61）**：`core/cli_agents.py` 仅针对本机回环地址快速连通探测并清理失效代理与缺失 CA 变量；`server.py` 启动异步清理、`_spawn_detached` 传入清理后环境、`minimax_quota_daemon.py` 记录超时/错误探测证据；加固技能 ZIP 实际解压字节上限、响应头文件名净化与 `/skill` 路由正则/异常边界。

---

## [1.2.0] - 2026-12-05 (内置高缓存配额自治推进引擎、安装包全链路闭环与 P1 安全可靠性全面加固)

### Features
- **M42 内置高缓存配额自治推进引擎（`core/quota_harvester.py` & `core/harvester_planner.py`）**：新增进程内高缓存自治推进与双模式规划器（项目推进优先 → 自动发散探索 + 探索墓地语义去重），在多池配额总控新增「自治推进」标签页，支持 CLI 会话亲和、Anthropic/OpenAI 前缀预热、用户活跃自动让路、定时调度与真实 Token/缓存命中率遥测汇总（#31）。
- **安装包冻静态全链路闭环（#41）**：macOS/Windows/Linux 打包态点击「启动 MiniMax 守护」自动接管进程内高缓存推进引擎；将 `mcode` 输出解析与夜间论文入库沉入 `core/mcode_result.py` 与 `core/nightly_paper_ingest.py`，打包态点击「立即拉取新论文」改走受控进程内后台线程并彻底消除 `core/paper_scoring.py` 对 `scripts/` 的跨包依赖。
- **科研效率与自动化升级（M34–M40）**：新增每日 AI 工作简报定时任务与今日待办、飞书日历授权联动、格式化模板中心、软件内 GitHub Issue 反馈入口、PR Gate 自动化合入与三端 Draft 候选发版流水线。

### Security & Reliability
- **批次 1 安全与并发加固（#36、#37）**：实现权限真实撤销与协作/设置写接口本机同源校验；修复 arXiv 拉取竞态、HTTP 路径边界、状态写锁与异常脱敏；加固模型名校验、子进程取消回收、异步卸载与跨平台 SSH 进程组清理；修复任务线程表内存泄漏、每日扫描重试锁死与并发扫描互斥。
- **批次 2 安全与可靠性加固（#39、#40）**：修复论文库连接初始化泄漏与删除排他事务 `BEGIN IMMEDIATE` 回滚；加固 Profile 并发原子切换、路径边界与切换日志脱敏；实现监控日志全路径凭据脱敏、原子持久化与阻塞 I/O 异步卸载；补齐 Windows 系统目录拦截、博客 `TLSv1.2` 及 RAG/网页/手稿 `<untrusted_evidence>` 提示注入边界；禁止复用 `partial` 报告、校验矩阵 `paper_ids` 边界，并为 IM 连接器增加永久鉴权错误熔断与抖动退避；全仓 PR CodeQL 零告警清零。

---

## [1.1.3] - 2026-12-03 (配额总控 UI 视觉重塑、M32 夜间新论文入库与 M34 自定义 CLI 扩展)

### Features
- **M32 夜间新论文自动入库与专窗联动**：新增 `scripts/nightly_paper_ingest.py` 与 `/api/quota-center/nightly-ingest` 接口，支持每日夜间专窗（可配置每晚篇数上限）与配额总控卡片内一键「📥 立即拉取新论文」及「📄 查看入库报告」，并在知识库中直接预览入库报告。
- **M34 Pi / Hermes 与自定义 CLI 引擎接入**：新增 `core/custom_cli.py` 并全链路接入设置页、首次配置向导、聊天 Composer、预算接力、代码工作台、多方案工作台、子智能体小队与飞书 IM `/model` 命令，支持在本地自由扩展自定义 CLI 引擎。

### UI Improvements
- **多池配额调度总控 UI 全面精修**：重构 `quota-command-center.js` 四池配额卡片与表单控件——统一 `<input>` / `<select>` 高度为 `34px`，去除 macOS/WebKit 原生数字框双箭头微调器并改用自定义下拉箭头；低频 6 项策略表单默认收纳为一行策略摘要抽屉（点击展开 2 列齐整表单与右对齐保存）；顶部升级为等高内嵌配额仪表盘 + 动态色进度条 + 语义化优先/状态徽章；原始 UTC ISO 重置时间格式化为本地可读时间与友好倒计时；升级分段胶囊页签栏与对齐页脚操作栏。

---

## [1.1.2] - 2026-12-03 (顶栏运行态浮层 UI 精修)

### UI Improvements
- **顶栏运行态浮层视觉重塑**：重构 `#agent-hub-runtime-popover` 视觉层级与布局——顶部运行状态升级为带实时健康状态圆点与等宽模型胶囊的内嵌状态卡；「一键切换本机 Agent 引擎」改为清晰全宽行卡片，当前使用引擎保留 100% 清晰对比度与绿色 `✓ 当前使用` 徽章（不再灰淡像不可用）；浮层拓宽至 `448px` 使 14 项工作台入口全部单行无折行/无截断；分组折叠区替换为轻量平滑旋转箭头、柔和底色瓷砖与奇数末项全宽补齐，消除视觉噪点与孤立半行卡片，昼夜双主题均已实机 Chrome 验收。

---

## [1.1.1] - 2026-12-03 (CSS `@layer` 级联修复与弹窗/工作台排版恢复)

### Bug Fixes
- **CSS `@layer` 级联优先级根治**：将 `css/cursor.css` 顶部的通用重置规则（`* { margin: 0; padding: 0; }`、`button`、`input`）归入 `@layer reset`、基础样式归入 `@layer base`，并将 `papers.css` / `claim-review.css` / `source-verification.css` 归入 `@layer components`、`project-papers.css` / `research-shell.css` 归入 `@layer workbenches`。彻底解决未分层通用重置覆盖 `@layer components` / `@layer workbenches` 导致「用量与偏好分析」弹窗贴死左上角、内边距与按钮边框丢失，以及阅读/工作台等组件间距被清空的问题。
- **弹窗对齐与背景修复**：修复 `agent-hub.js` 中「模型使用排行」与「软件使用排行」双栏未顶部对齐的问题（`.ah-analytics-grid` / `.ah-list` 增加 `align-items: start` / `align-content: start`）；排除 `cursor-overhaul.css` 对全屏容器 `#ra-quick-guide-dialog` 覆盖实体白底，恢复「使用指南与功能地图」半透明遮罩背景。
- **回归守卫**：在 `app/frontend/tests/p1_css_layers_and_zindex.test.mjs` 新增断言，锁定基础样式表必须分层，杜绝未分层重置再次破坏弹窗与工作台样式。

---

## [1.1.0] - 2026-12-03 (架构加固、交互重塑与全功能闭环大版本)

### Security & Reliability
- **本地安全边界加固**：收紧 CORS 为本机白名单正则，新增统一 `app/backend/security.py` 同源防线；补齐全部搜索 API Key 脱敏，修复 4 处明文密钥出口；为 `/api/cli-agents/*`、`/api/skills/run/{name}`、`/app/quit` 加固本机校验与工作目录/危险技能边界；移除 `minimax_acp.py` 与 `skills/web_search.py` 的 `--permission full`；`cli_agents.build_agent_env()` 改为安全环境变量白名单。
- **AI 运行时与并发停机**：修复 `RelayBudgetLLMClient` 静默屏蔽 `research_harness` 工具循环的问题；消除 `search_web` 并发篡改全局 `os.environ` 的竞态；统一 `config.llm` 写锁原子更新；`/app/quit` 改优雅 `SIGTERM` 并关闭常驻进程池防孤儿进程。
- **知识库数据完整性与并发性能**：修复 `indexer/pipeline.py` external-FTS5 重索引幽灵行与 `library.py::_index_legs` 假绿灯；修复 `db/venue_status.py` 正则优先级误判在审稿件为已录用的缺陷；解除 `library.py` 7 路由事件循环阻塞 + 库指纹缓存 + 语义排序流式分块降内存峰；收敛 `indexer/search.py` 23 处裸连接；修复 `core/quota_knowledge.py` 中文 FTS5 分词；`db/indexer/incremental.py` 接入 `core.embed_limits`。
- **后端装配与控制面统一**：修复 `server.py` 4 个实测路由 Bug（`/api/telemetry/skills/overview` 遮蔽、404 元组返回、`/api/locales`、`/search` `top_k`），落地声明式 `ModuleSpec` 与启动路由完整性校验，消除包导入副作用；修复 GPU Watchdog 竞态；打通 QuotaCommandCenter / ModelRelay / SuperAgent 三套控制面。

### Features & UX Overhaul
- **全局科研项目洞察修复**：升级 `core/research_harness.py::get_research_context`，无论是否绑定单课题（含飞书/IM 机器人）均可直接查询全部活跃/归档科研课题清单、阶段与任务分布。
- **M23–M33 新能力集成**：OpenAI 官方 Auth / Codex App Server、自有 Research Harness、实时思考流、飞书扫码一键配置与手机分身/卡片/补拉/`/model`、多池配额调度总控、子智能体与圆桌小队工作台。
- **科研 7 阶段交互重塑**：组会汇报与 PPTX 迁入「汇报」视图并支持跨课题切换；`LatexAudit` 引用声明核查接入 `PaperStudio`；课题页重复构思降噪；`ReadingWorkbench` 新增 3 态文献切换胶囊；全面打通发现 → 精读 → 构思 → 代码 ⇄ GPU → 论文配图 → 论文精修 ⇄ 投稿 Rebuttal 跨工作台上下文联动。
- **UI 设计系统与设置/引导升级**：`theme.css` 确立唯一 CSS Token 真源并清零 22 处幽灵变量，接通设置页字体/字号实时生效，修复暗色黑白 1:1 按钮对比度与首屏 12 预设防 FOUC；落地 CSS 6 层 `@layer` + 5 档标准断点 + 8 档 `--z-*` + `RAShellRegistry` 声明式壳层与 `StudioHost` 10 工作台快速切换器；设置页拆出独立「联网检索」Tab、跨 Tab 隔离保存按钮、修复搜索盲区并彻底清零原生 `alert()`；7 处前端状态诚实性清零。

### Packaging, CI & Repo Hygiene
- **跨平台打包与 CI 门禁**：修复 M31 `quota_command_center` 在 PyInstaller 打包态与 Windows 下的运行兼容；新增 `packaging/linux/pyinstaller.spec` 并重构 `build_appimage.sh`；对齐 macOS/Windows Spec 并为 Windows Release 增加指纹与离线阅读冒烟门禁；修复 `coverage.yml` 与 `security.yml`；纳管 `tests/e1/test_health_badge_mounted.mjs`；解绑 `dist/ResearchAssistant.app` 停止污染 git 索引。

---

## [0.6.0] - 2026-09-26 (Stage 3 完成)

### Features

- **Backend**: 接线 skill router + monitor 到 FastAPI ([b5498d0](https://github.com/assistant-labs/assistant/commit/b5498d0))
- **Prompts**: 提示词快照测试 3 个（key / verify / mismatch） ([88f295b](https://github.com/assistant-labs/assistant/commit/88f295b))
- **E2E**: 用户旅程测试 5 条（科研/写作/编程/数据/记忆） ([1ad471c](https://github.com/assistant-labs/assistant/commit/1ad471c))
- **D-Stage**: 性能 benchmarks perf — 5 项 (L0/L1 关键路径) ([ffb6538](https://github.com/assistant-labs/assistant/commit/ffb6538))
- **C1**: 跨会话 state — memory.session + C1 测试套件 (~70 passed) ([6b7e707](https://github.com/assistant-labs/assistant/commit/6b7e707))
- **Telemetry**: skill_monitor — skill 调用监控 ([c9a519d](https://github.com/assistant-labs/assistant/commit/c9a519d))
- **Skills**: router_registry 统一注册中心 — 启动扫描 + dispatch + 持久化 ([22ffee2](https://github.com/assistant-labs/assistant/commit/22ffee2))
- **Registry**: skills registry 重构 — 分类/tags/全量注册 (26→63) ([64c1179](https://github.com/assistant-labs/assistant/commit/64c1179))
- **B8**: 财务金融 skills 10 个 + B8 测试 (99 passed) ([d95c3dd](https://github.com/assistant-labs/assistant/commit/d95c3dd))
- **B5-B7**: 网络 + 多媒体 + 数学 skills 27 个 (197 passed) ([51dd263](https://github.com/assistant-labs/assistant/commit/51dd263))
- **B2-B4**: 办公 + 数据 + 编程 skills 30 个 (263 passed) ([d1795f0](https://github.com/assistant-labs/assistant/commit/d1795f0))
- **A7-A10**: 多窗口/系统集成/无障碍/国际化 (82 passed) ([9a9aa0f](https://github.com/assistant-labs/assistant/commit/9a9aa0f))
- **F4**: 插件生态 SDK (plugin_sdk/) ([74ec836](https://github.com/assistant-labs/assistant/commit/74ec836))
- **F3**: 工作流编辑 (workflow_editor/) ([d284a77](https://github.com/assistant-labs/assistant/commit/d284a77))
- **F1-F2**: Skill 自建 + 市场 ([e3b76bb](https://github.com/assistant-labs/assistant/commit/e3b76bb))
- **E4-E6**: 安装脚本 + 开发者文档 (27 passed) ([519ead5](https://github.com/assistant-labs/assistant/commit/519ead5))
- **E2-E3**: Windows + Linux 打包配置 (19 passed) ([772d508](https://github.com/assistant-labs/assistant/commit/772d508))
- **Scripts**: 灰度发布 + 回滚 + 变更日志 + Makefile (57 passed) ([7544300](https://github.com/assistant-labs/assistant/commit/7544300))
- **G8-G9**: 首次价值流增强 + 框架骨架 (31 passed) ([40d854a](https://github.com/assistant-labs/assistant/commit/40d854a))
- **G4-G7**: 反馈管道 + Prompt 注册表 + 外部基准 + 合规 (38 passed) ([37fc305](https://github.com/assistant-labs/assistant/commit/37fc305))
- **E1-E5**: Mac 打包配置 + 用户文档 (72 passed) ([7bf0807](https://github.com/assistant-labs/assistant/commit/7bf0807))
- **D5-D6**: 评测协议 + 人类盲评框架 (75 passed) ([9c33a18](https://github.com/assistant-labs/assistant/commit/9c33a18))
- **D-Stage**: Stage 4 测试评估体系落地 (D1/D2/D3/D4/D7/D8) ([370c23a](https://github.com/assistant-labs/assistant/commit/370c23a))
- **Agents**: FactChecker 集成 C3 模块 + AutoPromptGenerator 去重 ([8cafca4](https://github.com/assistant-labs/assistant/commit/8cafca4))
- **Workflows**: agent step type + agent runner ([2d3debc](https://github.com/assistant-labs/assistant/commit/2d3debc))
- **Backend**: C8 主动能力 scheduler ([c571d7c](https://github.com/assistant-labs/assistant/commit/c571d7c))
- **Backend**: C9 协作 API 10 个路由 ([2034b78](https://github.com/assistant-labs/assistant/commit/2034b78))
- **C10**: CrossSessionLearner 接 memory 三层存储 ([78ed90c](https://github.com/assistant-labs/assistant/commit/78ed90c))
- **Orchestrator**: 接 MultiBridgeHub 广播 + C3 高级 fact-check ([e06af3f](https://github.com/assistant-labs/assistant/commit/e06af3f))
- **Workflows**: bridge step type + MultiBridgeHub 广播 ([a4bf0c1](https://github.com/assistant-labs/assistant/commit/a4bf0c1))
- **UI**: C8 主动能力面板 — 日报/周报/论文订阅/任务提醒 ([6f87388](https://github.com/assistant-labs/assistant/commit/6f87388))
- **UI**: citation 弹窗 + 空态页快捷统计 ([244d948](https://github.com/assistant-labs/assistant/commit/244d948))
- **Chat**: 流式响应 — 后端 SSE 推送 + 前端逐 token 渲染 ([a16d255](https://github.com/assistant-labs/assistant/commit/a16d255))
- **Onboarding**: base_url 与 provider 一致性校验 ([1e93783](https://github.com/assistant-labs/assistant/commit/1e93783))
- **UI**: C7 工作流面板 — 列表 + 运行 + 进度 ([513e896](https://github.com/assistant-labs/assistant/commit/513e896))
- **UI**: C5 Designer Agent 集成 — chat 工具栏加设计模式 ([49e9d9f](https://github.com/assistant-labs/assistant/commit/49e9d9f))
- **Skills**: C4 技能路由早期模块（语义路由 + 链式执行） ([f090bba](https://github.com/assistant-labs/assistant/commit/f090bba))
- **Agents**: C5 设计反馈 10 个子模块 ([7df3c99](https://github.com/assistant-labs/assistant/commit/7df3c99))
- **Agents**: C3 事实核查 7 个核心模块 ([d387724](https://github.com/assistant-labs/assistant/commit/d387724))

### Bug Fixes

- **Sandbox**: CPU rlimit 在 runtime import 后应用 + 最小阈值 ([67f4dae](https://github.com/assistant-labs/assistant/commit/67f4dae))
- **Sandbox**: rlimit / signal-kill 修复 ([eb3453c](https://github.com/assistant-labs/assistant/commit/eb3453c))
- **Test**: 修复脚本导入路径冲突与 consent 状态污染 ([aaa5990](https://github.com/assistant-labs/assistant/commit/aaa5990))

### Refactor

- **Skills**: O(n²) topological_order + bridge logging ([be026b9](https://github.com/assistant-labs/assistant/commit/be026b9))

### Documentation

- **CLAUDE.md**: update to reflect Stage 3 completion ([281d65b](https://github.com/assistant-labs/assistant/commit/281d65b))

### UI Improvements

- **Frontend**: keyboard shortcuts (⌘1-4 ⌘N ⌘/ ⌘B Esc) + toast feedback ([f8ef860](https://github.com/assistant-labs/assistant/commit/f8ef860))
- **Frontend**: inline display:none on monitor-modal + openMonitor toggles inline ([84d2a81](https://github.com/assistant-labs/assistant/commit/84d2a81))
- **UI**: code-block copy button + theme-aware highlight.js ([f6cad4d](https://github.com/assistant-labs/assistant/commit/f6cad4d))

---

## [0.5.0] - 2026-09-10 (Stage 2 完成)

### Features

- **Memory**: 三层记忆系统（ShortTerm/MidTerm/LongTerm）完整实现
- **C3 事实核查**: citation_graph, consistency_checker, hallucination_detector, explainer, threshold_config, false_positive_controller, online_learner
- **DPR Bridge**: 1152 篇论文索引 + 语义检索
- **科研 Skills**: arxiv_search, pdf_parser, citation_check, paper_summarizer, paper_review, code_reproduce

### Milestones

- **M2 达成**: 科研最小闭环（B1 科研 / C1 记忆 / C3 事实核查）

---

## [0.4.0] - 2026-08-20 (Stage 1 完成)

### Features

- **AppContext**: 框架层完整组装
- **FastAPI**: 86 个路由（/chat /settings /setup/* /memory /monitor /onboarding）
- **Skills**: 84 个技能（YAML 注册 + 路由 + 执行）
- **Orchestrator**: 基础调度

### Milestones

- **M1 达成**: 核心序列完成（A2-A6）

---

## [0.3.0] - 2026-08-01 (Stage 0 完成)

### Features

- **项目骨架**: Git 仓库 + 依赖管理
- **基础框架**: AppContext + Config + 接口契约

---

## Older Releases

Please see [GitHub Releases](https://github.com/assistant-labs/assistant/releases) for earlier versions.

---

*生成于：2026-09-26*
