# Nexus 安装指南

macOS、Windows 和 Linux 都可以从源码启动浏览器工作台。macOS Apple Silicon 和 Windows x64 还提供桌面安装包，Linux 发行包提供本机科研 API。 [项目发布页](https://github.com/Canyon-netizen/assistant/releases)

## 安装桌面应用

- **macOS Apple Silicon**。Nexus DMG 需要 macOS 15.0 Sequoia 或更高版本。打开发布页的 DMG，把 `Nexus.app` 拖到「应用程序」。安装来源确认后，按系统提示允许打开。 [Apple 的打开说明](https://support.apple.com/en-us/102445)
- **Windows x64**。运行发布页的 Nexus Windows 安装程序，从开始菜单打开 Nexus。
- **Linux**。为 AppImage 增加执行权限后从终端运行，或解压发行归档并运行 `AppDir/AppRun`。需要界面时按下一节启动浏览器工作台。工作台和科研 API 可通过 `ASSISTANT_DATA_DIR` 指向同一数据目录。

本地构建桌面安装包的命令见 [README](../../README.md#本地打包桌面应用)。

## 从源码启动工作台

准备 Git、Python 3.10–3.12，以及 Harness 所需的 Node.js 和 pnpm。工作台会自动启动或复用本机科研 API。 [Node.js 与 pnpm 版本要求](../../harness/docs/development.zh.md#前置条件)

### macOS 与 Linux

```bash
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-app.txt
pnpm --dir harness install --frozen-lockfile
pnpm --dir harness run build:artifacts
bash scripts/dev/start_nexus.sh
```

### Windows PowerShell

```powershell
git clone https://github.com/Canyon-netizen/assistant.git
cd assistant
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-app.txt
pnpm --dir harness install --frozen-lockfile
pnpm --dir harness run build:artifacts
.\.venv\Scripts\python.exe -m app.app
```

保持启动终端开启。启动器通常会打开默认浏览器。如果浏览器没有打开，请使用终端中显示的工作台地址。更新源码后重新构建工作台产物，再启动应用。

## 仅启动科研 API

没有图形会话的服务器可以运行无头后端。以下命令在已准备虚拟环境的 macOS 或 Linux 源码目录执行。

```bash
.venv/bin/python -m app.app --backend-only --port 7860
```

科研 API 默认监听 `127.0.0.1:7860`，`/api/health` 返回运行状态。远程运维时可用端口转发检查 API 健康。

```bash
ssh -L 7860:127.0.0.1:7860 user@server
```

保持 SSH 会话开启，在本机访问 `http://127.0.0.1:7860/api/health`。模型配置中的 `localhost` 指运行科研 API 的机器。

## 准备模型后端

选一种方式接通模型即可。导入论文和设置向导的操作见 [快速开始](./quickstart.md)。

### 1. 免 API Key 的本地 CLI Agent

按提供方的说明安装并登录 MiniMax Code、Claude Code 或 Codex CLI。使用启动 Nexus 的同一系统账号在终端确认命令可用，再从对话输入区选择对应的本机 CLI。Nexus 复用 CLI 登录会话。

### 2. 本地 Ollama

安装并启动 Ollama。无桌面环境可以在 Ollama 尚未运行时用 `ollama serve` 启动服务。然后下载模型并确认它出现在本机列表中。 [Ollama 下载](https://ollama.com/download)

```bash
ollama pull qwen3:8b
ollama list
```

需要在工作台确认服务时，打开「科研工作台」中的模型与技能页，检查 Ollama 服务和已下载的模型。下载完成后，可在本机运行模型。 [Qwen3 8B 模型页](https://ollama.com/library/qwen3:8b)

### 3. 云端 API

在服务商账户中创建 API Key，并查明账户可用的模型名。

- **OpenAI 兼容 API**。在模型供应商配置中填写提供方要求的 Base URL、模型名和 API Key。 [OpenAI Platform](https://platform.openai.com/)
- **Anthropic**。使用对应供应商的 API URL、模型名和 API Key。 [Anthropic Console](https://console.anthropic.com/)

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
