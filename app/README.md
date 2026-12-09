# Research Assistant — 桌面版

> 桌面 GUI 应用，把 Skills / Memory / Agents / DPR Bridge 整合到一个窗口里。

---

## 1. 快速开始

### 1.1 Mac

```bash
# 1. 装 ollama
brew install ollama  # 或从 https://ollama.com/download 下载

# 2. 启 ollama（后台运行）
ollama serve &

# 3. 拉模型（推荐 qwen3:8b）
ollama pull qwen3:8b

# 4. 跑 app
./scripts/dev_run.sh
```

> 首次运行会自动检查并安装 `pywebview`、`fastapi`、`uvicorn` 等依赖。

---

### 1.2 Windows

```cmd
REM 1. 装 ollama（从 https://ollama.com/download 下载 Windows 版）

REM 2. 启 ollama（后台运行）
start /b ollama serve

REM 3. 拉模型
ollama pull qwen3:8b

REM 4. 跑 app
scripts\dev_run.bat
```

> Windows 上建议使用 **管理员 PowerShell** 或 **cmd**。

---

### 1.3 Linux

```bash
# 1. 装 ollama
curl -fsSL https://ollama.com/install.sh | sh

# 2. 启 ollama（后台运行）
ollama serve &

# 3. 拉模型
ollama pull qwen3:8b

# 4. 装依赖 + 跑 app
pip install pywebview[qt] fastapi uvicorn
python -m app.app
```

---

## 2. 安装路径

### A. 开发模式（推荐）

```bash
# 1. clone 项目
git clone <your-repo-url>
cd assistant

# 2. 建虚拟环境（可选）
python -m venv venv
source venv/bin/activate  # Mac/Linux
# venv\Scripts\activate  # Windows

# 3. 装依赖
pip install -r requirements-app.txt

# 4. 跑 app
python -m app.app
```

> **提示**：开发模式可以用 `python -m app.app --dev` 启动 CLI 模式（不弹窗）。

---

### B. 打包模式（用户直接用）

| 平台 | 产出物 | 下载方式 |
|---|---|---|
| macOS | `ResearchAssistant.app` | 开发者打包后分发 |
| Windows | `ResearchAssistant.exe` | 开发者打包后分发 |
| Linux | `ResearchAssistant` | 开发者打包后分发 |

用户下载后双击即可运行（需要本地已安装 ollama）。

---

## 3. 界面说明

### 界面布局

```
┌──────────────────────────────────────────────────────────────┐
│ 🤖 Research Assistant              [状态] [设置] [清空]    │
├─────────────┬────────────────────────────────────────────────┤
│ Skills      │                                                │
│ ─────────── │                                                │
│ arxiv_search│         聊 天 区 域                            │
│ pdf_parser  │                                                │
│ python_...  │                                                │
│ latex_...   │                                                │
│ semanti...  │                                                │
│ hf_hub_...  │                                                │
│ citation... │                                                │
│ paper_su... │                                                │
├─────────────┴────────────────────────────────────────────────┤
│ 输入框: Enter 发送, Shift+Enter 换行          routing: -    │
└──────────────────────────────────────────────────────────────┘
```

### 各区域说明

| 区域 | 说明 |
|---|---|
| **顶栏** | 标题 + 状态按钮（查看运行状态） + 设置按钮（配置 LLM） + 清空按钮 |
| **侧栏** | Skills 列表（8 个 skill），点击自动填示例 query |
| **主区** | 聊天窗口，显示对话历史 |
| **输入框** | Enter 发送消息，Shift+Enter 换行 |
| **状态栏** | 显示 routing source：`rule fallback` 或 `LLM (model)` |
| **引导横幅** | 未配 LLM 时顶部显示警告，点击可跳转设置 |

### 截图位置

> 本地路径：`app/frontend/index.html`（前端代码）

---

## 4. 设置说明

点击 **[设置]** 按钮打开设置面板：

| 字段 | 说明 | 默认值 |
|---|---|---|
| **LLM Base URL** | LLM API 地址（本地 ollama 填 `http://localhost:11434/v1`） | `http://localhost:11434/v1` |
| **LLM API Key** | 本地 ollama 填 `ollama`，其他 LLM 填实际 key | `ollama` |
| **LLM Model** | ollama tag，如 `qwen3:8b`、`qwen3:14b` | `qwen3:8b` |
| **Ollama Model** | 启动时自动拉的模型名（可选） | `qwen3:8b` |
| **User ID** | 隔离不同用户的数据（用于 Memory） | `default` |

### 配置示例

```
LLM Base URL: http://localhost:11434/v1
LLM API Key:  ollama
LLM Model:    qwen3:8b
User ID:      my_user
```

---

## 5. 故障排查

### Q1: 启动报 "ollama 未装"

**现象**：
```
⚠️  ollama 未安装
```

**解决**：
- Mac: `brew install ollama`
- Windows: 从 https://ollama.com/download 下载
- Linux: `curl -fsSL https://ollama.com/install.sh | sh`

安装后重新启动 app。

---

### Q2: 启动后窗口空白

**现象**：窗口打开但显示白屏。

**解决**：
1. 检查后端端口（默认 7860）是否被占用：
   ```bash
   lsof -i :7860  # Mac/Linux
   netstat -ano | findstr 7860  # Windows
   ```
2. 手动启动后端看日志：
   ```bash
   python -m uvicorn app.backend.server:app --port 7860 --reload
   ```

---

### Q3: 发消息没回复

**解决**：
1. 点 **[设置]** 检查 LLM 配置
2. 确认 `LLM Base URL` 填对（本地 ollama 应该是 `http://localhost:11434/v1`）
3. 确认 ollama 正在运行：`ollama list`

---

### Q4: 中文乱码

**现象**：显示乱码，如 `????` 或 `ä¸­æ–‡`。

**解决**：
- 检查终端编码：`export LANG=en_US.UTF-8`（Mac/Linux）
- Windows 上确保 cmd/PowerShell 使用 UTF-8：`chcp 65001`

---

### Q5: 路由总走 rule fallback

**现象**：状态栏显示 `routing: rule fallback`，不是 LLM。

**原因**：没配 LLM 或 LLM 未生效。

**解决**：
1. 点 **[设置]**
2. 填 `LLM Base URL` = `http://localhost:11434/v1`
3. 填 `LLM API Key` = `ollama`
4. 填 `LLM Model` = `qwen3:8b`
5. 点 **保存**

---

### Q6: python_sandbox 跑代码失败

**现象**：执行 `跑 print(1+2)` 报错误。

**原因**：沙箱功能无隔离，仅供本地可信环境使用。

**警告**：不要在不可信环境下运行不熟悉的代码。

---

## 6. 已知限制

- ⚠️ **python_sandbox 无沙箱**：仅本地可信环境可用
- ⚠️ **飞书 / 模型训练功能不在 app 里**：保留在 `bridge/Feishu Bridge`
- ⚠️ **单实例**：不支持多窗口
- ⚠️ **暂不支持图片 / 文件消息**：仅文本

---

## 7. 高级用法

### 自定义 Skill

1. 在 `skills/` 目录下添加 `.py` + `.yaml` 文件
2. 重启 app，新 skill 会自动出现在侧栏

参考示例：`skills/research/arxiv_search.py` + `skills/research/arxiv_search.yaml`

---

### 自定义角色 Profile

```bash
python -m memory.profile_defaults
```

---

### 看 Dashboard

```bash
python -m monitor.dashboard
```

---

### CLI 模式（不弹窗）

```bash
python -m app.app --dev
```

然后访问 http://127.0.0.1:7860

---

## 8. 打包（给开发者）

### 8.1 PyInstaller 命令

参考 `scripts/build_desktop_app.py`：

```bash
# 生成 spec 文件
python scripts/build_desktop_app.py

# 打包 macOS
python scripts/build_desktop_app.py --platform macos --onefile

# 打包 Windows
python scripts/build_desktop_app.py --platform windows --onefile

# 打包 Linux
python scripts/build_desktop_app.py --platform linux --onefile
```

---

### 8.2 macOS .icns 生成

```bash
cd app/assets
./build_icons.sh
```

需要工具：`rsvg-convert`、`iconutil`（macOS 自带）

```bash
brew install librsvg  # rsvg-convert
```

---

### 8.3 Windows .ico 生成

同 `app/assets/build_icons.sh`，会用 Pillow 生成多尺寸 .ico。

需要工具：`Python` + `Pillow`

```bash
pip install pillow
```

---

### 8.4 跨平台测试矩阵

| 平台 | 产出 | 测试要点 |
|---|---|---|
| macOS | .app | 窗口显示、菜单、关闭按钮 |
| Windows | .exe | 窗口显示、中文输入 |
| Linux | 二进制 | 桌面环境兼容性 |

---

*生成于：2026-09-19*
*对应代码：[app/app.py](./app.py) + [app/backend/server.py](./backend/server.py) + [app/frontend/index.html](./frontend/index.html)*
