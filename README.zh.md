# Nexus · Research Assistant（v2.2.0）

[![Release](https://img.shields.io/badge/release-v2.2.0-163A6B.svg)](https://github.com/Canyon-netizen/assistant/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](./LICENSE)

> **本地优先（Local-First）跨学科科研 AI 项目工作台** — 单仓一体化融合 DeepSeek Harness (MIT) 工作台与 Python 科研后端。

## 安装与运行

| 平台 | GitHub Release 产物 | 使用方式 |
| --- | --- | --- |
| macOS Apple Silicon | `Nexus-<ver>-mac-arm64.dmg` | 拖入「应用程序」后打开 `Nexus.app`。 |
| Windows x64 | `Nexus-<ver>-windows-x64.exe` | 运行安装程序，打开 Nexus。 |
| Linux x86_64 | `Nexus-<ver>-linux-x86_64.AppImage` 或 `.tar.gz` | 给 AppImage 增加执行权限后运行，或解压后运行 `AppDir/AppRun`。 |

macOS 和 Windows 桌面应用内置 7860 科研 API 和 MCP。Linux 产物启动无头科研 API，默认监听 `http://127.0.0.1:7860`。访问 `/api/health` 可查看状态，需要图形界面时可按下节启动浏览器工作台。用 `ASSISTANT_DATA_DIR` 指定同一目录可复用同一份数据。

下载后可通过 Release 附件 `SHA256SUMS.txt` 校验安装包。

## 快速开始

```bash
# 1. 创建 Python 虚拟环境并安装后端与桌面依赖
python3 -m venv .venv
.venv/bin/pip install -r requirements-app.txt

# 2. 启动 Nexus 一体化工作台（自动托管 7860 后端与 17 个 MCP 科研工具）
(cd harness && pnpm install --frozen-lockfile && pnpm run build:artifacts)
bash scripts/dev/start_nexus.sh

# 或仅启动无头科研纯 API 后端 / MCP 服务
.venv/bin/python -m app.app --backend-only --port 7860
.venv/bin/python -m app.app --mcp-server --port 18765
```

## 核心特性（v2.2.0）

- **全量科研工作台**：今日待办与定时任务、课题与研究方向、430+ 篇文献库与中文摘要缓存、灵感脑图与多篇对比矩阵、Paper Studio 7 章节编辑/体检/红队/导出、组会汇报包与 PPTX 导出、LaTeX 引文审计、飞书扫码与 IM 机器人、GPU 集群防封号监控、配额指挥中心。
- **Phase 3 执行编排与知识资产**：SuperAgent 总控与审批、权限策略与审计、子智能体与小队、科研工作流、学术提示词库、期刊格式模板、个人长期记忆、预算接力与 Token 效率、投稿自检与 Rebuttal、科研配图顾问与渲染、跨源文献去重与 BibTeX/配置导出。
- **7860 后端自动托管（`NexusBackendSupervisor`）**：启动时自动探测并复用已在线的 `127.0.0.1:7860` 后端；若离线则自动剥离代理环境变量并以 `~/Library/Application Support/ResearchAssistant` 数据目录拉起，退出时仅回收自身拉起的子进程。
- **原生 Electron `Nexus.app`（`v2.1.0`）**：完全移除旧版 7860 `app/frontend/` 网页界面，`7860` 收敛为纯 API 后端；macOS 桌面安装包直接打包原生 Electron 版 `Nexus.app`（内嵌无头 `7860` 纯 API 后端与 17 工具 MCP Server），双击即开新版工作台。
- **三轨模型接入**：本机 CLI 订阅（`codex-cli` / `minimax-cli`，免 API Key） + API Key / OpenAI 兼容接口 + DeepSeek 官网账号登录。
- **数据平滑升级**：从 `v1.3.0` / `v2.0.0` 升级至 `v2.1.0` 完全兼容既有 `~/Library/Application Support/ResearchAssistant`（或 `ASSISTANT_DATA_DIR`）数据目录，无需任何手动迁移。

## 开源致谢与许可证

- 本项目采用 **MIT License**（详见 [LICENSE](./LICENSE)）。
- **DeepSeek Harness (MIT)**：`harness/` 工作台内核与插件架构基于 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（MIT License）深度定制演进，特此致谢。
