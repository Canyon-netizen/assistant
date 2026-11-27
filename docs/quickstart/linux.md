# Linux 快速上手（E-043）

## 1. 系统要求

- Ubuntu 22.04+ / Debian 12+ / Fedora 38+ / Arch Linux
- 16 GB 内存（推荐 48 GB）
- NVIDIA GPU（可选，显著加速推理）

## 2. 安装

### Ubuntu / Debian

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:8b
curl -fsSL https://research-assistant.app/install.sh | bash
```

### Fedora / RHEL

```bash
curl -fsSL https://ollama.com/install.sh | sh
sudo dnf install python3.11
ollama pull qwen3:8b
curl -fsSL https://research-assistant.app/install.sh | bash
```

### Arch

```bash
yay -S ollama python
ollama pull qwen3:8b
curl -fsSL https://research-assistant.app/install.sh | bash
```

## 3. 启动（systemd 用户服务）

```bash
# 启用用户级服务（开机自启）
systemctl --user enable research-assistant
systemctl --user start research-assistant

# 查看状态
systemctl --user status research-assistant
```

## 4. GPU 加速

NVIDIA 用户：

```bash
# 安装 CUDA 依赖
sudo apt install nvidia-cuda-toolkit

# 拉取 GPU 版 ollama（自动）
ollama pull qwen3:8b
```

## 5. 常见问题

- **Wayland 渲染问题**：切换到 X11 会话或设置 `QT_QPA_PLATFORM=xcb`
- **systemd 用户服务无法启动**：检查 `XDG_RUNTIME_DIR` 是否设置
- **Wayland 截图权限**：安装 `wlr-protocols` 或使用 XWayland