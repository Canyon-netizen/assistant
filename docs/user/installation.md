# Assistant 安装指南

Research Assistant 支持在 macOS、Windows 和 Linux 上从源码运行。请准备 Git 和 Python 3.10+，推荐 Python 3.11 或 3.12。以下源码安装步骤均使用仓库内的 `requirements-app.txt`。 [项目仓库](https://github.com/Canyon-netizen/assistant)

## macOS 安装

### 从源码运行（推荐）

Apple Silicon 和 Intel Mac 都可用源码方式。使用与本机架构匹配的 Python，在终端创建虚拟环境并安装依赖。

```bash
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-app.txt
```

安装后可以在浏览器或桌面窗口使用应用。

- **Web 模式**在当前终端运行 `python3 -m app.backend.server`，在浏览器打开 `http://127.0.0.1:7860`。
- **桌面模式**运行 `python3 -m app.app`，由 PyWebView 打开应用窗口并自动启动后端。

打开新的终端后，先回到仓库目录并运行 `source .venv/bin/activate`，再启动应用。

### 安装 Apple Silicon 桌面包

1. 在对应版本的 Assets 中查找 macOS DMG 或包含 `ResearchAssistant.app` 的归档，具体文件以该版本列出的资产为准。Intel Mac 请使用源码方式。 [GitHub Releases](https://github.com/Canyon-netizen/assistant/releases)
2. 打开 DMG 或解压归档，再将 `ResearchAssistant.app` 拖到「应用程序」（Applications）。
3. 确认安装包来源后，在 Finder 右键点击应用，选择「打开」。如果 Gatekeeper 仍拦截，先尝试打开一次，再到「系统设置 → 隐私与安全性」点击「仍要打开」，按系统提示确认。 [Apple 的打开说明](https://support.apple.com/en-us/102445)

如果该版本没有合适的下载资产，可以先按源码步骤安装依赖，再在仓库根目录用以下脚本构建。

```bash
bash packaging/macos/build_app.sh
bash packaging/macos/dmg_build.sh
```

第一条生成 `dist/ResearchAssistant.app`，第二条在 macOS 上用 `hdiutil` 生成 DMG。若 DMG 构建未成功，可以直接把已生成的应用拖入「应用程序」。

## Windows 安装

### 从源码运行（推荐）

安装 Git 和 Python 3.10+，确认在 PowerShell 中可以运行 `git --version` 和 `python --version`。接着创建虚拟环境并安装依赖。

```powershell
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-app.txt
```

- **Web 模式**运行 `python -m app.backend.server`，然后在浏览器打开 `http://127.0.0.1:7860`。
- **桌面模式**运行 `python -m app.app`。

如果 PowerShell 策略阻止激活脚本，可以直接用虚拟环境的解释器安装和启动。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-app.txt
.\.venv\Scripts\python.exe -m app.backend.server
```

### Windows 安装包状态

仓库具备 Windows 打包脚本和 `AssistantSetup.exe` 的构建配置。项目 README 标注尚未实机验证，各版本附件以 Releases 页面为准，首次安装建议优先用源码模式。 [GitHub Releases](https://github.com/Canyon-netizen/assistant/releases)

## Linux 安装

### 从源码运行

安装 Git、Python 3.10+ 及对应的 `venv` 支持。接着在终端创建虚拟环境并安装依赖。

```bash
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-app.txt
```

运行 `python3 -m app.backend.server`，在浏览器打开 `http://127.0.0.1:7860`。有图形会话和 Qt 运行库时，也可以用 `python3 -m app.app` 启动桌面端。若 Qt 启动时报系统库缺失，可以先使用 Web 模式。项目的 AppImage 打包需要 appimagetool，README 标注尚未实机验证。

### 无桌面服务器

在服务器上进入仓库目录，激活虚拟环境并启动 Web 后端。

```bash
python3 -m app.backend.server
```

后端默认监听服务器的 `127.0.0.1:7860`。在你自己的电脑上打开另一个终端，运行下面的命令，把 `user@server` 换成实际的 SSH 登录地址。

```bash
ssh -L 7860:127.0.0.1:7860 user@server
```

保持 SSH 会话开启，在自己电脑的浏览器访问 `http://127.0.0.1:7860`。导入论文时填写服务器上可读的 PDF 目录，模型配置中的 `localhost` 也指服务器。

## 准备模型后端

选一种方式接通模型即可。导入论文和设置向导的操作见 [快速开始](./quickstart.md)。

### 1. 免 API Key 的本地 CLI Agent

按各提供方的安装流程准备 MiniMax Code（`mcode`）、Claude Code（`claude`）或 Codex CLI（`codex`）。在运行 Research Assistant 的机器上，用同一系统账号在终端确认对应命令可用并完成登录。首次运行时，在「开始设置」向导步骤 1 选择「本地 CLI Agent（免 API Key，推荐）」。进入步骤 2 后，向导会自动检测本机的 CLI Agent。选择已登录的 Agent，点击「测试当前填写」验证连接，再点「下一步」保存。应用复用 CLI 登录会话，无需填写 Base URL 或 API Key。以后也可在「设置 → 模型」切换。

### 2. 本地 Ollama

安装并启动 Ollama。无桌面环境可以在 Ollama 尚未运行时用 `ollama serve` 启动服务。然后下载模型并确认它出现在本机列表中。 [Ollama 下载](https://ollama.com/download)

```bash
ollama pull qwen3:8b
ollama list
```

在「开始设置」中选「Ollama（本地）」，服务地址填 `http://localhost:11434`。点「刷新模型」，选择 `qwen3:8b`，再点「测试当前填写」。下载完成后，本地模型可以离线推理。 [Qwen3 8B 模型页](https://ollama.com/library/qwen3:8b)

### 3. 云端 API

在服务商账户中创建 API Key，并查明账户可用的模型名。

- **OpenAI 兼容 API**可在向导或「设置 → 模型」配置。填入服务商提供的 Base URL（OpenAI 官方为 `https://api.openai.com/v1`）、模型名和 API Key。 [OpenAI Platform](https://platform.openai.com/)
- **Anthropic**在「设置 → 模型」配置。官方 Base URL 填 `https://api.anthropic.com`，然后填写模型名和 API Key。应用会为原生协议拼接 `/v1/messages`。 [Anthropic Console](https://console.anthropic.com/)

## 验证安装与健康检查

源码安装后，在仓库根目录激活虚拟环境，再运行下列命令。Windows 将 `python3` 换成 `python`。

```bash
python3 -m core status
python3 -m core health
```

这两条命令分别查看应用组件状态和运行健康检查。首次使用时，如果还未配置模型或初始化论文库，健康检查可能显示 `degraded`，可按输出中的组件说明继续配置。

README 中的 `python3 -m core skills list` 在当前版本会返回「未知命令」。要查看已注册的技能，启动后端后打开「技能工具」，也可以在浏览器访问 `http://127.0.0.1:7860/api/skills/list`。

桌面包用户可直接打开应用，在「设置 → 模型」检查连接状态，然后发送一条对话验证模型能返回回复。遇到问题见 [故障排除](./troubleshooting.md)。

## 下一步

- [快速开始](./quickstart.md)
- [核心概念](./concepts.md)
- [常见问题](./faq.md)
