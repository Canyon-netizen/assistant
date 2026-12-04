# Research Assistant · 安装指引

> 版本 1.0.0 · macOS（Apple Silicon）
> 读完这一页你就知道：怎么装、为什么会被拦、第一次打开该看到什么。

---

## 一分钟安装

1. 双击 `ResearchAssistant-1.0.0.dmg`
2. 把 `ResearchAssistant.app` 拖进 **Applications** 文件夹
3. 第一次打开：**右键点 app →「打开」→ 再点「打开」**（原因见下一节）
4. 左侧栏 →「模型」→ 按向导配一个 LLM

---

## ⚠️ 为什么必须右键打开

这个包是 **ad-hoc 签名（临时签名）**，没有 Apple 开发者证书。

双击会弹出「无法打开，因为无法验证开发者」，这不是文件坏了，是 macOS 的
Gatekeeper 在问「这个 app 谁签的」。它答不上来，因为签名里只有这台机器的信息
（`TeamIdentifier: not set`）。

**macOS 15 及以上**，它可能直接说「**应用已损坏，无法打开**」。这句话最误导人——
它不是真的损坏，只是拿不到签名信息时的通用话术。文件是好的。

### 正确打开方式

| 步骤 | 操作 |
|---|---|
| 1 | 在 Finder 里 **右键** 点 `ResearchAssistant.app` |
| 2 | 选「**打开**」（不是「打开方式」） |
| 3 | 弹窗里再点一次「**打开**」 |

系统会记住这台机器的这次放行，**以后双击就能直接开**。

### 如果右键也没有「打开」

先左键选中也放行了，只是不显示：

```bash
xattr -dr com.apple.quarantine /Applications/ResearchAssistant.app
```

然后双击。

---

## 第一次打开，你会看到什么

### 不会看到的东西（重要）

**你的论文库不在这个包里。** 这是本地优先的设计：

| | 数据在哪 |
|---|---|
| 开发态（跑源码） | `<项目根>/memory_store/` |
| **打包版（.app）** | `~/Library/Application Support/ResearchAssistant/` |

所以新装的 app **第一次打开是空库**——0 篇论文、0 个向量。这是正常状态，
不是装坏了。

想让打包版看到你已有的 18142 篇论文，把开发态的数据目录指过去：

```bash
ln -s ~/code/assistant/memory_store \
  ~/Library/Application\ Support/ResearchAssistant/memory_store
```

⚠️ 装之前先关掉正在跑的 app，让它别往默认目录里写。

---

## 首次配置（3 分钟）

### 1. 选一个 LLM 来源

启动向导第一步会让你选：

- **Ollama（本地）** —— 完全离线，数据不出本机。需要在系统里另外装 ollama
- **OpenAI 兼容 API** —— 云端，效果更好，要 API Key

### 2. 如果选 Ollama

模型管理器里有一键安装按钮。装完后还要**拉模型**（几 GB）：

```bash
ollama pull qwen3:4b      # 约 2.5GB，能跑起来的最小配置
ollama pull bge-m3        # 向量模型，语义检索要用
```

48GB 内存的机器可以拉更大的（`qwen3:14b` 约 9GB、`qwen3:32b` 约 20GB）。

### 3. 如果选云端 API

设置 → LLM 里填 Base URL 和 API Key。

---

## 数据存在哪

```
~/Library/Application Support/ResearchAssistant/
├── config.json          配置（模型名、API Key 等）
├── current_profile      当前档案
├── profiles/            多档案
├── sessions/            会话历史
├── logs/                运行日志
├── long_term/           长期记忆
├── mid_term/            中期记忆
└── monitor.json         监控状态
```

导入的论文库会出现在这里（`papers/`、`papers.db`）。
**升级 app 不会丢数据**——数据不在 .app 里面。

---

## 遇到问题

| 现象 | 原因与处理 |
|---|---|
| 「应用已损坏」 | 右键打开。真的损坏才会需要重新下载 |
| ⚙ 设置点了没反应，或弹出「设置面板没加载出来（页面组件未装配）」 | 页面组件 `settings.html` 没装配上 —— 是装配链的问题，**不是点击的问题**。先刷新一次页面；仍不行就看启动日志里 `[assembler]` 那几行 |
| 别的程序占着端口 | 本地 Web 服务默认固定使用 7860 端口，可在「设置 → 通用 → 本地服务」自定义端口、点击「查找空闲端口」或开启「端口被占用时自动寻找空闲端口」；也可检查占用：`lsof -nP -iTCP:7860 -sTCP:LISTEN`（或显式通过 `APP_PORT` / `APP_AUTO_PORT=1` 指定） |
| ollama 连不上 | app 本身不带 ollama。装好后在**自己的终端**跑 `ollama serve`，或在模型管理器点「自动安装 Ollama」 |
| 语义检索搜不到 | 向量表是空的。在模型管理器点「测试嵌入后端」，确认后跑回填 |
| 想知道机器能跑多大 | 模型管理器 →「下载模型」，每个候选都会标内存占用与统一内存提醒 |

看日志：`~/Library/Application Support/ResearchAssistant/logs/`

---

## 附：这个包里有什么

包内的引导内容（也就是你正在读的这一套）：

| 文件 | 讲什么 |
|---|---|
| `INSTALL.md` | 本文件。安装、签名、数据位置 |
| `QUICKSTART.md` | 5 分钟走通一遍：导入 → 提问 → 带引用回答 |
| `UNINSTALL.md` | 数据在哪、怎么彻底删干净 |

应用内还有一套引导：第一次启动会弹出配置向导（选 LLM 来源），
以及左侧栏的「设置 → 首次使用」。

---

## 关于签名

要让别人**不点右键就能装**，需要 Apple Developer Program 会员（$99/年）。
拿到证书后跑 `packaging/macos/notarize.sh` 做公证，装起来就零摩擦了。

当前包在**你自己的机器上**直接可用。