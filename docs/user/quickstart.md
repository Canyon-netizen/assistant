# Assistant 快速开始

欢迎使用 Assistant！本指南将帮助你在 3 分钟内完成首次配置并发出第一条消息。

## 系统要求

- macOS 12 (Monterey) 或更高版本
- Apple Silicon (M 系列) 或 Intel 处理器
- 500MB 以上可用磁盘空间
- 首次配置需要网络（后续可离线使用本地模型）

## 第 1 步：安装（1 分钟）

### 方式 A：下载 DMG（推荐）

1. 打开 https://assistant.dev/download ，选择 **macOS (Apple Silicon)** 或 **(Intel)**
2. 双击下载好的 `Assistant-1.0.0.dmg`
3. 在弹出的窗口里，把 **Assistant** 图标拖到 **Applications** 文件夹
4. 关闭窗口，弹出磁盘映像

### 方式 B：Homebrew

```bash
brew install --cask assistant
```

### 方式 C：一行命令

```bash
curl -fsSL https://get.assistant.dev | bash
```

## 第 2 步：首次打开（30 秒）

首次打开时 macOS 会提示"Assistant 是来自互联网的 App"：

1. 在**应用程序**文件夹中**右键**点击 Assistant
2. 选择 **打开**
3. 在确认对话框里再次点击 **打开**

> 只需要做一次。之后可以直接双击启动。

如果你看到"无法打开，因为 Apple 无法检查其是否包含恶意软件"，
说明系统版本较旧：打开 **系统设置 → 隐私与安全性**，在下方点击
**仍要打开**。

## 第 3 步：配置模型（1 分钟）

1. 应用启动后会进入欢迎页，点击 **开始配置**
2. 选择提供方：
   - **Anthropic**：填入 `sk-ant-...` 开头的 API Key
   - **OpenAI 兼容**：填入 Base URL 与 Key
   - **本地模型（Ollama）**：先把地址填成 `http://localhost:11434`
3. 点击 **测试连接**，看到绿色对勾即成功
4. 选择默认模型（推荐 `claude-sonnet-4-20250514`）

> 不知道从哪里拿 API Key？
> - [Anthropic Console](https://console.anthropic.com/)
> - [OpenAI Platform](https://platform.openai.com/)

## 第 4 步：发出第一条消息（30 秒）

在输入框里试试：

```
用一句话解释什么是知识蒸馏
```

按 `Cmd + Enter` 发送。首次响应通常 2-5 秒。

## 第 5 步：装个 Skill 试试（1 分钟）

1. 左侧边栏点击 **Skills**
2. 搜索 `arxiv-search`，点击 **安装**
3. 回到对话，输入 `/arxiv 大模型的记忆机制`，回车

## 常见问题

| 现象 | 解决 |
|------|------|
| 双击没有反应 | 确认应用在 Applications 目录，且未在"已阻止"列表中 |
| 提示 API Key 无效 | 检查是否复制了多余空格；Key 是否已过期 |
| 菜单栏没有图标 | 设置 → 通用 → 勾选"显示菜单栏图标" |
| 想彻底卸载 | `curl -fsSL https://get.assistant.dev/uninstall \| bash` |

## 下一步

- [详细安装指南](./installation.md)
- [故障排除](./troubleshooting.md)
- [用户手册](./concepts.md)
