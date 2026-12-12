# 常见问题（FAQ）

本文档涵盖安装、配置、使用、费用、隐私、性能、故障等常见问题。

## 安装与升级

### 1. 支持哪些系统？

macOS 15.0+（Sequoia，Apple Silicon 桌面安装包）、Windows 10 1809+、主流 Linux 发行版（Ubuntu 20.04+、Debian 11+、Fedora 38+、Arch）。

### 2. 安装需要管理员权限吗？

不需要。macOS 拖入 Applications 即可；Windows 默认装到 `%LOCALAPPDATA%\Programs`；Linux 的 AppImage 与用户级安装都不需要 root。

### 3. 怎么升级到新版本？

- macOS（DMG）：下载新版重新拖拽，或开启 Sparkle 自动更新
- Windows：安装器自动检测，或 `winget upgrade AssistantLabs.Assistant`
- Linux：`apt upgrade` / `dnf upgrade` / snap 自动更新
- 通用：设置 → 关于 → 检查更新

### 4. 升级会丢失我的对话记录吗？

不会。用户数据位于独立目录（macOS: `~/Library/Application Support/Assistant`，Windows: `%LOCALAPPDATA%\Assistant`，Linux: `~/.local/share/assistant`），升级只替换程序文件。

### 5. 怎么彻底卸载？

```bash
# macOS / Linux
curl -fsSL https://get.assistant.dev/uninstall | bash

# 连用户数据一起删
curl -fsSL https://get.assistant.dev/uninstall | bash -s -- --purge
```

Windows：设置 → 应用 → 卸载；数据在 `%LOCALAPPDATA%\Assistant`，手动删除即可。

---

## 配置与模型

### 6. 必须联网才能用吗？

配置阶段需要联网。之后如果使用 Ollama 本地模型 + 关闭联网搜索 Skill，可以完全离线运行。

### 7. 支持哪些模型提供方？

Anthropic、OpenAI 及任何 OpenAI 兼容接口（Azure OpenAI、DeepSeek、Moonshot、vLLM、LM Studio、Ollama）。

### 8. 我的 API Key 存在哪里？安全吗？

- macOS：Keychain
- Windows：DPAPI 加密后存用户配置目录
- Linux：Secret Service（GNOME Keyring / KWallet），无桌面环境时降级为权限 600 的本地文件

Key 不会写入日志，也不会随"导出数据"一起导出。

### 9. 怎么切换到本地模型？

```bash
winget install Ollama.Ollama    # Windows
brew install ollama             # macOS
curl -fsSL https://ollama.com/install.sh | sh   # Linux
ollama pull qwen2.5:7b
```

然后在设置 → 模型里选择 `Ollama / qwen2.5:7b`。

### 10. 提示 "401 Unauthorized" 怎么办？

检查：Key 是否复制完整（无空格）、是否已过期、账户是否有余额、Base URL 是否与实际区域匹配。

### 11. 可以用公司统一网关吗？

可以。设置 → 模型 → 自定义 Base URL，并支持在 `~/.config/assistant/service.env` 中配置代理与自定义 CA 证书。

### 12. 配置文件在哪？

`~/.config/assistant/config.json`（Windows: `%APPDATA%\Assistant\config.json`，macOS: `~/Library/Application Support/Assistant/config.json`）。

### 13. 怎么把配置同步到另一台电脑？

设置 → 数据管理 → 导出配置；在新机器上导入。注意导出文件可能含明文 Base URL 与模型偏好，但**不含** API Key。

---

## 使用

### 14. 上下文长度上限是多少？

取决于模型（通常 128K-200K tokens）。应用默认使用"滑动窗口 20 轮"策略，可在设置 → 对话中改成"摘要压缩"以延长有效上下文。

### 15. 怎么让回答更准确？

- 在系统提示里写明角色与输出格式要求
- 提供具体示例（few-shot）
- 需要精确引用时上传原始文档而不是概括描述
- 复杂任务用 Workflow 拆分步骤

### 16. 支持上传图片/PDF 吗？

当前版本支持文本类文件与 PDF 文本抽取。图片理解需要模型本身支持视觉，在支持的模型下可直接拖入图片。

### 17. 对话记录存在哪里？会不会被上传？

全部存在本机 SQLite 数据库。只有你发送给模型的内容会经 API 传输，应用本身不向任何第三方上报对话内容。

### 18. Skill 和 Workflow 有什么区别？

- **Skill**：一个原子能力（如"搜索 arXiv"），对话中可被调用
- **Workflow**：多个步骤的编排（如"检索 → 精读 → 生成综述"），可定时运行

### 19. 可以自己写 Skill 可以。

见 Skill 开发指南。一个最小 Skill 只有一个 manifest 与一个 `run()` 函数。

### 20. Agent 会自己乱执行命令吗？

不会。工具调用默认需要确认；可在设置 → 安全中配置白名单与自动批准范围。沙箱执行限制在指定工作目录内。

### 21. 支持多设备同步吗？

当前版本不做云同步（隐私优先）。可用"导出/导入"或自行同步数据目录。

### 22. 快捷键可以在哪里看？

按 `Ctrl/⌘ + /` 打开快捷键面板，或在设置 → 快捷键中自定义。

---

## 费用与性能

### 23. 用起来大概多少钱？

以 20 轮中等长度对话为例，约 20K 输入 + 5K 输出 tokens。按当前价格，单次对话通常在 $0.05-$0.30 之间。状态栏会实时显示累计消耗。

### 24. 怎么降低费用？

- 切换"滑动窗口"上下文策略
- 简单任务用小模型，复杂任务再切大模型
- 关闭不必要的 Skill 自动调用
- 用本地模型处理高频简单请求

### 25. 启动很慢怎么办？

首次启动需解压运行时（5-10 秒属正常）。后续启动应在 2 秒内。若持续很慢：关闭启动时的自动更新检查、清理过大的历史数据库。

### 26. 内存占用高正常吗？

空闲约 200-400MB；加载本地模型时取决于模型大小（7B 约 5-6GB）。可在设置 → 性能中限制并发 Worker 数量。

---

## 故障与其他

### 27. 界面是英文/乱码怎么办？

设置 → 通用 → 语言。乱码通常是缺字体：Linux 安装 `fonts-noto-cjk`，Windows 安装"中文（简体）补充字体"。

### 28. 应用启动后白屏/黑屏？

优先更新显卡驱动；无 GPU 环境下设置 `ASSISTANT_DISABLE_GPU=1`；仍不行请运行 `assistant doctor` 并附上输出提交 issue。

### 29. 怎么反馈 bug？

到 GitHub Issues 提交，并附上 `assistant doctor --json` 输出与 `assistant log export` 生成的日志包。

### 30. 我的数据会被用于训练吗？

不会。默认不上传任何对话内容，匿名统计（可关闭）只包含版本号、平台、崩溃栈，不含对话文本。
