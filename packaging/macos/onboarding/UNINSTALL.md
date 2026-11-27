# 卸载与数据位置

> 卸载前请先读第一节。**删错地方会丢论文库。**

---

## 一、你的东西在哪（先看这个）

软件本体和你的数据是**分开的**：

| | 路径 | 卸载时 |
|---|---|---|
| **软件本体** | `/Applications/ResearchAssistant.app` | 删掉就没了，重新装即可 |
| **你的数据** | `~/Library/Application Support/ResearchAssistant/` | **删了就没了，救不回来** |

⚠️ 删 `.app` **不会**丢数据。删数据目录**会**。

---

## 二、只想卸载软件，保留数据（推荐）

把 app 拖进废纸篓，或：

```bash
rm -rf /Applications/ResearchAssistant.app
```

数据原封不动留在 `~/Library/Application Support/ResearchAssistant/`，
下次重装后还能接着用。

---

## 三、彻底卸载（连数据一起清）

### 3.1 先备份（强烈建议）

论文库是你最值钱的东西，删之前先看一眼：

```bash
ls -lh ~/Library/Application\ Support/ResearchAssistant/
du -sh ~/Library/Application\ Support/ResearchAssistant/
```

要留备份就整个拷走：

```bash
cp -R ~/Library/Application\ Support/ResearchAssistant ~/Desktop/ra-backup
```

### 3.2 删掉数据目录

```bash
rm -rf ~/Library/Application\ Support/ResearchAssistant
```

⚠️ 这一步**不可撤销**。里面可能有：
- 导入的论文库（`.db`，动辄几百 MB 到几 GB）
- 所有会话历史（`sessions/`）
- 长期/中期记忆（`long_term/`、`mid_term/`）
- 配置与档案（`config.json`、`profiles/`）

### 3.3 清理 Gatekeeper 记录（可选）

反复装过、报过「已损坏」的话：

```bash
sudo rm -f /var/db/receipts/dev.assistant.research.plist
```

### 3.4 确认删干净了

```bash
ls ~/Library/Application\ Support/ | grep -i research
```

没输出就是删干净了。

---

## 四、模型文件不由本软件管理

如果你用的是 ollama，它有权重（GB 级）在**它自己的目录**里，删掉 app 不会带走：

```bash
# ollama 默认位置
ls -lh ~/.ollama/models

# 彻底删模型
ollama list          # 先看有哪些
ollama rm qwen3:4b   # 逐个删，或
rm -rf ~/.ollama
```

> 本项目开发态下用的是仓库里的 `.cache/ollama-models/`，
> 那个目录跟打包版无关。

---

## 五、常见误删

| 误删对象 | 后果 |
|---|---|
| `~/Library/Application Support/ResearchAssistant/` | **论文库、会话、记忆全丢** |
| `/Applications/ResearchAssistant.app` | 只丢软件，数据安全 |
| `~/.ollama` | 模型要重新下载（网络下载几个 GB） |
| `<项目根>/memory_store/` | **开发态的论文库**，293MB+ —— 别删 |

---

## 六、确认数据是否真的在用

不确定数据在哪，看日志或问 app 本身：

```bash
# app 启动时会打印数据根
grep -i "data\|数据" ~/Library/Application\ Support/ResearchAssistant/logs/*.log | tail -5
```

或者在 app 里：⚙ 设置 → 关于，看它报的路径。