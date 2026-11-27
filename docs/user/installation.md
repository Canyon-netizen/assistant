# Assistant 安装指南

本文档详细介绍在 macOS、Windows 和 Linux 上的安装步骤。

## macOS 安装

### 系统要求

- macOS 12 (Monterey) 或更高版本
- Apple Silicon (M 系列) 或 Intel 处理器
- 500MB 以上可用磁盘空间

### 安装方式

#### 方式一：DMG 安装包（推荐）

1. 从 https://assistant.dev/download 下载对应芯片版本的 DMG
2. 双击打开 DMG
3. 将 Assistant 图标拖入 Applications 文件夹
4. 首次启动需要右键点击选择"打开"

#### 方式二：Homebrew

```bash
brew install --cask assistant
```

#### 方式三：命令行安装

```bash
curl -fsSL https://get.assistant.dev | bash
```

### 首次启动配置

1. 启动应用后点击"开始配置"
2. 选择模型提供方并填入 API Key
3. 点击"测试连接"
4. 选择默认模型

详细步骤见 [快速开始](./quickstart.md)。

---

## Windows 安装

### 系统要求

- Windows 10 1809 (17763) 或更高
- Windows 11 均可
- x64 或 ARM64 处理器
- 500MB 以上可用磁盘空间

### 安装方式

#### 方式一：安装程序（推荐）

1. 从 https://assistant.dev/download 下载 `Assistant-Setup-1.0.0.exe`
2. 双击运行
3. 若出现 Windows 保护提示，点击"更多信息" → "仍要运行"
4. 按向导完成安装

> 安装目录在用户目录下，**不需要管理员权限**。

#### 方式二：Winget

```powershell
winget install AssistantLabs.Assistant
```

#### 方式三：Chocolatey

```powershell
choco install assistant
```

#### 方式四：PowerShell 一行命令

```powershell
irm https://get.assistant.dev/win | iex
```

### 首次启动配置

1. 从开始菜单搜索并启动 Assistant
2. 欢迎页点击"开始配置"
3. 填入 API Key 或配置本地模型
4. 点击"测试连接"

---

## Linux 安装

### 系统要求

- 主流 Linux 发行版（Ubuntu 20.04+、Debian 11+、Fedora 38+、Arch）
- x86_64 或 ARM64 架构
- 500MB 以上可用磁盘空间

### 安装方式选择

| 场景 | 推荐方式 |
|------|----------|
| 任意桌面发行版 | AppImage |
| Debian / Ubuntu | .deb |
| Fedora / RHEL | .rpm |
| Ubuntu + snap | snap |
| Flatpak 生态 | flatpak |

#### 方式一：AppImage（推荐）

```bash
# 下载
curl -fLO https://github.com/assistant-labs/assistant/releases/latest/download/Assistant-1.0.0-x86_64.AppImage
chmod +x Assistant-1.0.0-x86_64.AppImage

# 运行
./Assistant-1.0.0-x86_64.AppImage
```

> 无 FUSE 环境（如 Docker、部分 WSL）使用：
> ```bash
> ./Assistant-1.0.0-x86_64.AppImage --appimage-extract-and-run
> ```

#### 方式二：Debian / Ubuntu

```bash
curl -fsSL https://repo.assistant.dev/apt/gpg | sudo gpg --dearmor -o /usr/share/keyrings/assistant.gpg
echo "deb [signed-by=/usr/share/keyrings/assistant.gpg] https://repo.assistant.dev/apt stable main" \
  | sudo tee /etc/apt/sources.list.d/assistant.list
sudo apt update
sudo apt install assistant
```

#### 方式三：Fedora / RHEL

```bash
sudo dnf config-manager --add-repo https://repo.assistant.dev/yum/assistant.repo
sudo dnf install assistant
```

#### 方式四：Snap

```bash
sudo snap install assistant
sudo snap connect assistant:home
```

#### 方式五：Flatpak

```bash
flatpak install flathub org.assistant.Assistant
flatpak run org.assistant.Assistant
```

### 依赖说明

桌面模式需要系统提供 Tk 运行库：

| 发行版 | 命令 |
|--------|------|
| Debian/Ubuntu | `sudo apt install python3-tk libx11-6` |
| Fedora | `sudo dnf install python3-tkinter` |
| Arch | `sudo pacman -S tk` |
| openSUSE | `sudo zypper install python3-tk` |

运行 `assistant doctor` 可自动检查并给出修复命令。

### 服务器/无桌面用法

```bash
# 启动本地服务
assistant --serve --host 127.0.0.1 --port 8765

# 作为用户级服务常驻
systemctl --user enable --now assistant
```

---

## 获取 API Key

### Anthropic (Claude)

1. 访问 https://console.anthropic.com/
2. 注册/登录账号
3. 进入 API Keys 页面
4. 创建新 API Key

### OpenAI

1. 访问 https://platform.openai.com/
2. 注册/登录账号
3. 进入 API Keys 页面
4. 创建新 API Key

### Ollama (本地模型)

```bash
# 安装 Ollama
brew install ollama        # macOS
curl -fsSL https://ollama.com/install.sh | sh   # Linux

# 拉取模型
ollama pull qwen2.5:7b

# 确认运行
ollama list
```

在 Assistant 中配置 Ollama：
- 地址：`http://localhost:11434`
- 模型：`qwen2.5:7b`

---

## 验证安装

安装完成后，运行以下命令验证：

```bash
assistant --version
assistant doctor
```

如遇到问题，见 [故障排除](./troubleshooting.md)。

---

## 下一步

- [快速开始](./quickstart.md)
- [核心概念](./concepts.md)
- [常见问题](./faq.md)
