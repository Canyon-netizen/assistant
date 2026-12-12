# macOS 快速上手（E-041）

## 1. 系统要求

- Nexus 桌面安装包需要 macOS 15.0 Sequoia 或更高
- 16 GB 内存（推荐 48 GB 以运行 Qwen3-27B Q4_K_M）
- Nexus 桌面安装包需要 Apple Silicon

## 2. 安装

### 方式 A：Homebrew（推荐）

```bash
brew install --cask ollama
brew install python@3.11
ollama pull qwen3:8b
curl -fsSL https://research-assistant.app/install.sh | bash
```

### 方式 B：手动

```bash
# 1. 安装 Ollama（本地 LLM 运行时）
brew install --cask ollama
ollama serve &

# 2. 拉取模型
ollama pull qwen3:8b

# 3. 安装 Research Assistant
curl -fsSL https://research-assistant.app/install.sh | bash
```

## 3. 首次启动

```bash
research-assistant
```

应用窗口会在 Dock 出现，托盘图标显示在右上角菜单栏。

## 4. 第一次配置

启动后会自动打开引导面板（4 步）：
1. 选择模型（推荐 qwen3:8b 起步）
2. 同意遥测（默认关闭）
3. 选择界面语言（zh-CN / en-US）
4. 完成！

## 5. 常见问题

- **应用未启动**：检查 Ollama 是否在 `http://localhost:11434` 运行
- **模型加载慢**：M4 Pro 上 Qwen3-27B 加载约 30-60 秒
- **内存不足**：在设置页切换到更小的模型（qwen3:4b）