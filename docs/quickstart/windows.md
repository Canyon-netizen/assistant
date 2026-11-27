# Windows 快速上手（E-042）

## 1. 系统要求

- Windows 10 21H2 或更新（推荐 Windows 11）
- 16 GB 内存（48 GB 跑 Qwen3-27B）
- 20 GB 可用磁盘空间

## 2. 安装

### 方式 A：Winget

```powershell
winget install Ollama.Ollama
winget install Python.Python.3.11
ollama pull qwen3:8b
irm https://research-assistant.app/install.ps1 | iex
```

### 方式 B：手动

1. 从 [ollama.com](https://ollama.com/download) 下载安装 Ollama
2. 安装 Python 3.11（勾选 "Add to PATH"）
3. 打开 PowerShell：

```powershell
ollama pull qwen3:8b
irm https://research-assistant.app/install.ps1 | iex
```

## 3. 启动

桌面双击 Research Assistant 图标，或在开始菜单搜索。

## 4. 防火墙提示

首次启动 Windows 会询问是否允许应用通信。**点击"允许"**，否则后端服务无法在 `localhost:7860` 监听。

## 5. 常见问题

- **WSL 干扰**：如果安装了 WSL，Ollama 可能优先走 WSL 网络。在系统设置禁用即可
- **杀软拦截**：Defender 偶尔误报。添加 `~/.local/share/research-assistant` 到排除列表
- **中文输入法**：默认支持微软拼音和搜狗