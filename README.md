# Nexus · Research Assistant — 科研人的本地第二大脑

[![Release](https://img.shields.io/badge/release-v2.1.0-163A6B.svg)](https://github.com/Canyon-netizen/assistant/releases)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)
[![Website](https://img.shields.io/badge/website-GitHub%20Pages-0EA5E9.svg)](https://canyon-netizen.github.io/assistant/)

> **本地优先（Local-First）跨学科科研 AI 项目工作台**
>
> 集文献库与夜间 AI 评审团入库、科研 7 阶段全链路工作台、本地大模型与 CLI Agent 编排、多池配额调度、飞书/IM 和实验室 GPU 监控于一体。提供 macOS 和 Windows 桌面客户端、Linux 无头科研后端及本地浏览器工作台。

- 🌐 项目官网：[https://canyon-netizen.github.io/assistant/](https://canyon-netizen.github.io/assistant/)
- 📦 安装包发布页：[GitHub Releases](https://github.com/Canyon-netizen/assistant/releases)
- 📝 版本变更记录：[CHANGELOG.md](./CHANGELOG.md)

---

## 1. 安装包下载

不想手动配置 Python 环境，可直接从 [GitHub Releases](https://github.com/Canyon-netizen/assistant/releases) 下载对应平台安装包：

| 平台 | 发行产物 | 当前状态 |
|------|----------|----------|
| **macOS (Apple Silicon)** | `Nexus-<ver>-mac-arm64.dmg` | 将 `Nexus.app` 拖入「应用程序」后打开。内置 7860 API 后端和科研 MCP。 |
| **Windows (x64)** | `Nexus-<ver>-windows-x64.exe` | 运行 Electron 安装程序。构建流程验证内嵌 `Nexus.exe` 的离线阅读，失败时保留旧版安装格式作为候选草稿回退。 |
| **Linux (x86_64)** | `Nexus-<ver>-linux-x86_64.AppImage` 或同名 `.tar.gz` | 启动本机科研 API。在浏览器中使用从源码启动的 Nexus 工作台。 |

版本号递增合入 `main` 后，CI 自动打 tag 并并行构建三端产物。发布草稿附有 `SHA256SUMS.txt`，三端产物与实机验证确认后再转正为 `Latest`。

Linux 上，给 AppImage 增加执行权限后从终端运行，或解压 tar 归档并运行 `AppDir/AppRun`。后端默认监听 `http://127.0.0.1:7860`。打开 `/api/health` 查看状态。运行下节的源码工作台可使用浏览器界面。通过 `ASSISTANT_DATA_DIR` 可让后端和工作台使用同一数据目录。

---

## 2. 快速开始（从源码运行）

推荐使用 **Python 3.10–3.12**（CI 门禁默认使用 `3.11`）：

```bash
# 1. 克隆仓库
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant

# 2. 创建虚拟环境并安装桌面与后端依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements-app.txt

# 3. 使用对应的 Node.js 和 pnpm 版本构建并启动工作台
(cd harness && pnpm install --frozen-lockfile && pnpm run build:artifacts)
bash scripts/dev/start_nexus.sh

# 仅启动无头科研纯 API 后端（默认固定端口 7860：http://127.0.0.1:7860）
.venv/bin/python -m app.app --backend-only --port 7860
```

### 一体化架构、后端托管与模型三轨接入

- **单仓一体化结构**：`harness/` 目录集成了基于 DeepSeek Harness (MIT) 演进的 Nexus 工作台前端与桥接层（`@nexus/dsh-host-nexus-bridge`、`@nexus/dsh-client-ui-nexus-workbench`、`@nexus/dsh-llm-cli`），与 Python 科研后端（`app/`、`core/`、`mcp_server/`、`reading/`）同仓协同。
- **7860 后端自动托管（`NexusBackendSupervisor`）**：启动 Nexus 工作台时自动探测 `127.0.0.1:7860/api/health`（尊重 `APP_PORT` 与 `general.server_port`）；若后端已运行则直接复用，若离线则自动剥离代理环境变量并以生产数据目录拉起本仓 Python 后端，退出时仅回收自身拉起的子进程。
- **三轨模型接入并存**：① 本机 CLI 订阅（`codex-cli` / `minimax-cli`，免 API Key） · ② API Key / OpenAI 兼容接口（设置 → 模型） · ③ DeepSeek 官网账号登录（设置 → 账号）。
- **从 `v1.3.0` / `v2.0.0` 平滑升级**：`v2.1.0` 已完全移除旧版 7860 网页界面并将桌面端升级为原生 Electron `Nexus.app`（内嵌无头 7860 纯 API 后端与 17 工具 MCP Server）；继续使用 `~/Library/Application Support/ResearchAssistant`（或 `ASSISTANT_DATA_DIR`）既有论文库、课题方向、飞书机器人配置与配额状态，无需迁移数据。

### 本地端口与后台模式

- 本地 Web 服务默认固定监听 **`127.0.0.1:7860`**（不静默漂移端口）；可在「设置 → 通用 → 本地服务」（`general.server_port`）或环境变量 `APP_PORT` 中自定义，也可按需开启「端口被占用时自动寻找空闲端口」（`APP_AUTO_PORT=1`）。
- 仅启动开发后端不弹桌面窗口：`.venv/bin/python -m app.app --dev`。

### 本地打包桌面应用

```bash
# macOS：构建原生 Electron 版 dist/Nexus.app 与 dist/Nexus-<ver>-mac-arm64.dmg（内嵌无头科研后端与 MCP）
./packaging/macos/build_electron_app.sh

# Windows（PowerShell 7）
pnpm --dir harness install --frozen-lockfile
.\packaging\windows\build_electron_app.ps1

# Linux 无头科研后端
bash packaging/linux/build_appimage.sh
```

---

## 3. 核心能力一览（v2.1.0）

### 3.1 科研 7 阶段全链路工作台（`StudioHost`）
围绕研究项目生命周期打通跨工作台上下文联动，10+ 专业工作台可一键切换：
- **每日发现与夜间新论文入库**：基于活跃研究方向自动检索 arXiv，支持多模型 AI 评审团按自定义 Rubric 维度精打分，达标自动下载全文入 `papers.db` 并挂载对应课题书架；支持打包态进程内一键「立即拉取新论文」与入库报告预览。
- **文献精读与事实核查（`ReadingWorkbench` & `LatexAudit`）**：PDF 解析与三态文献切换、4-part 结构化精读笔记、引用声明与来源证据核查（C3 幻觉/一致性校验）。
- **构思、对比与实验设计**：论文对比矩阵（Paper Matrix）、多方案推演工作台（`MultiOption`）、代码与工作流工作台（`CodeWorkbench` / `WorkflowEditor`）。
- **论文精修与组会汇报**：`PaperStudio` 红队审稿与投稿 Rebuttal 推演、组会汇报视图与 PPTX 自动生成导出。

### 3.2 多引擎 LLM、本机 CLI Agent 与智能接力
- **本地模型 + 云端 API**：内置 Ollama 与 ModelScope 小模型市场（搜索/下载/GGUF 转换），同时支持 OpenAI 兼容与 Anthropic 原生协议。
- **免裸 API Key 调用本机 CLI Agent**：原生集成 **Claude Code（`claude`）**、**MiniMax Code（`mcode`）**、**Codex CLI（`codex`）**、**Antigravity CLI（`agy`）**、**Pi / Hermes** 以及自定义 CLI 引擎（`core/custom_cli.py`）。
- **Research Harness 与子智能体圆桌**：自有科研工具循环与实时思考流、`SubagentSquads` 多角色子智能体协作与圆桌推演、`ModelRelayRouter` 跨提供方自动熔断与配额接力。

### 3.3 多池配额调度总控与内置高缓存自治推进引擎
- **4 池统一遥测与 EDF 调度**：实时监控 MiniMax 5h 窗口、Codex 周窗口与 Antigravity 双池，支持范围宪章（Scope Charter）、清仓授权与探索提案人工审批。
- **内置高缓存配额自治推进引擎（`core/quota_harvester.py` & `core/harvester_planner.py`）**：
  - **双模式推进**：有活跃项目/队列任务时优先推进主线项目，空闲时自动切换至发散探索并通过「探索墓地」语义去重；
  - **高缓存复用**：支持 CLI 会话亲和与 Anthropic/OpenAI 前缀预热，用户前台对话时自动让路；
  - **安装包开箱即用**：macOS / Windows / Linux 冻静态桌面包内置高缓存推进引擎与进程内夜间论文入库线程，无需外挂外部脚本即可一键启停。

### 3.4 定时自动化、IM 手机分身与 GPU 集群监控
- **定时任务调度**：支持每日 AI 工作简报与今日待办、飞书日历授权联动、夜间论文拉取、技术博客订阅扫描、配额自治推进与研究提醒。
- **IM 手机分身网关**：支持飞书扫码一键配置与 SDK WebSocket 长连接、Telegram、企业微信与 Webhook，手机端直接发送 `/ask`、`/briefing`、`/todo`、`/gpu`、`/model`、`/template`、`/schedule`、`/issue`、`/stop` 与审批卡片交互。
- **实验室 GPU 集群监控与防封号守卫**：多节点只读 SSH 探测、卡型与显存/利用率实时看板、空占显存/低利用率告警与安全启动预检。

### 3.5 本地优先安全与可靠性保障
- **本机同源防线**：写操作与敏感导出接口统一接入 `require_local_origin` 与 `Cache-Control: no-store`，严格收紧 CORS 本机白名单与文件系统路径边界。
- **凭据脱敏与不可信数据隔离**：全路径日志/监控/错误凭据脱敏、CLI 子进程安全环境变量白名单、RAG/网页/手稿内容统一通过 `<untrusted_evidence>` 数据边界隔离提示注入。
- **数据完整性与并发稳定**：SQLite WAL + `BEGIN IMMEDIATE` 排他事务保护、Profile 并发原子切换、阻塞磁盘/网络 I/O 卸载至 `asyncio.to_thread`、IM 长连接永久鉴权错误立即熔断与指数抖动退避。

---

## 4. 项目结构

当前仓库包含 `89` 个 `core/` 核心模块、`121` 个 `app/backend/` 后端模块、`97` 份 YAML 技能定义（`103` 个技能模块）、`906` 份 Python 测试文件与 `257` 份前端单测文件：

```text
assistant/
├── app/                   FastAPI 科研后端与无头入口
│   ├── app.py             单实例锁、端口守卫、内嵌/子进程后端生命周期
│   ├── backend/           121 个业务路由与服务模块（含安全边界与路由完整性校验）
│   └── frontend/          三栏工作区、StudioHost、10+ 工作台与 257 份前端单测
├── core/                  89 个核心引擎（CLI Agent、配额自治推进、夜间入库、AI 评审团、简报、记忆、接力）
├── skills/                科研/数据/编程/数学/办公/联网等技能实现与 YAML 注册表
├── agents/                多阶段 Agent 编排（C2–C10）、桥接与设计器子模块
├── memory/                三层记忆（Short/Mid/LongTerm）与冲突检测/衰减增强层
├── workflows/             工作流引擎、模板与沙箱执行
├── db/ & indexer/         论文库 SQLite Schema、增量索引管线与 FTS5 + 语义混合检索
├── reading/               结构化精读、4-part 笔记与证据追溯
├── mcp_server/            MCP 服务与状态库
├── packaging/             macOS / Windows / Linux 打包 Spec 与安装脚本
├── website/               GitHub Pages 官方展示站源码
├── scripts/               版本同步、密钥扫描、发版门禁、配额守护与维护脚本
├── tests/                 906 份自动化单元测试与契约守卫
└── docs/                  用户、开发、架构与项目账本（ledger.md）文档
```

---

## 5. 开发、测试与发布流程

### 常用检查与测试命令

```bash
# 静态代码检查与密钥泄露扫描
.venv/bin/ruff check .
.venv/bin/python scripts/ci_secret_scan.py

# 校验全平台 6 处版本号一致性
.venv/bin/python -m scripts.release.bump_version --check

# 运行前端全部单测
make test-frontend

# 运行核心与 CI 回归测试示例
.venv/bin/python -m pytest -q tests/ci/ tests/repo_hygiene/

# 新增或删改测试文件后同步测试目录清单
.venv/bin/python -m scripts.gen_test_dirs
```

### 协作与自动化门禁
- **分支策略**：日常开发与版本递增统一在 `dev` 分支进行，禁止直推受保护分支 `main`；通过 `dev -> main` PR 经 **PR Gate（4 项必检：`Lint & Hygiene`、`Frontend Tests`、`Backend Smoke & Route Guard`、`Secret & Security Guard`）** 与 **CodeQL** 扫描后合并。
- **版本发版**：在 `dev` 执行 `.venv/bin/python -m scripts.release.bump_version <X.Y.Z>` 并更新 [CHANGELOG.md](./CHANGELOG.md)，合入 `main` 后通过 `Auto Release on Version Bump` 自动打 tag 并触发三端 `Release` 构建生成 Draft 候选版，验收完成后通过 `Publish Draft Release` 一键转正为 `Latest`。

---

## 6. 文档导航

| 文档 | 说明 |
|------|------|
| [CHANGELOG.md](./CHANGELOG.md) | 各版本完整变更记录（当前最新 `v1.3.0`） |
| [ROADMAP.md](./ROADMAP.md) | 项目阶段里程碑与长期路线图 |
| [packaging/macos/INSTALL.md](./packaging/macos/INSTALL.md) | macOS 安装包使用与排障说明 |
| [docs/knowledge/ledger.md](./docs/knowledge/ledger.md) | **项目账本**：现状、实测结论、已知技术债与演进记录 |
| [docs/agents/skills/README.md](./docs/agents/skills/README.md) | Agent 研发工作流与规范说明 |
| [docs/dev/index.md](./docs/dev/index.md) | 开发者文档总入口 |
| [docs/dev/skill-dev-guide.md](./docs/dev/skill-dev-guide.md) | Skill 开发规范 |
| [docs/dev/agent-dev-guide.md](./docs/dev/agent-dev-guide.md) | Agent 开发规范 |
| [CONTRIBUTING.md](./CONTRIBUTING.md) / [docs/dev/contributing.md](./docs/dev/contributing.md) | 贡献指南 |
| [docs/dev/code-style.md](./docs/dev/code-style.md) / [docs/dev/testing.md](./docs/dev/testing.md) / [docs/dev/git-workflow.md](./docs/dev/git-workflow.md) | 代码风格、测试规范与 Git 工作流 |

---

## 7. 许可证与致谢

- 本项目采用 **MIT 许可证**，详见 [LICENSE](./LICENSE)。本地运行的开源模型权重各自遵循其对应许可证（如 Qwen 系列遵循 Apache 2.0）。
- **DeepSeek Harness (MIT)**：本仓库 `harness/` 工作台与多智能体运行时基于 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（MIT License）演进与深度定制，特此致谢。
- 感谢 [FastAPI](https://github.com/fastapi/fastapi)、[PyWebView](https://github.com/r0x0r/pywebview)、[Ollama](https://github.com/ollama/ollama)、[Qwen](https://github.com/QwenLM/Qwen) 与 [ModelScope](https://modelscope.cn/) 等开源项目及社区支持。
