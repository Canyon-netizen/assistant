# 术语表

本文档提供中英对照术语定义，统一全文档、UI 文案与代码注释中的术语用法。

## 约定

**保留英文**的术语在中文文档中也不翻译（如 Skill、Agent），首次出现时标注中文解释。

---

## A

**Agent（智能体）**
能自主规划并调用工具的执行单元。与 Skill 的区别：Skill 是被动能力，Agent 会自己决定"下一步做什么"。

**API Key**
调用模型服务的凭据。存放位置见 [FAQ](./faq.md#8-我的-api-key-存在哪里安全吗)。
> 注意：不要提交到 Git 仓库或粘贴到公开 issue。

**AppImage**
Linux 上的免安装单文件应用格式，下载后 `chmod +x` 即可运行。

---

## C

**Context（上下文）**
发送给模型的历史消息与资料。上下文越长，回答越连贯，但费用越高。

**Context Window（上下文窗口）**
模型单次请求能接受的最大 token 数（如 200K）。

---

## D

**DMG**
macOS 的磁盘映像格式，用于分发应用安装包。

---

## F

**Flatpak**
Linux 上的沙盒化应用分发格式，权限声明式管理。

---

## M

**Memory（记忆）**
跨会话保留的信息，分用户级与项目级。与"上下文"的区别：上下文本轮有效，记忆长期有效。

**MCP (Model Context Protocol)**
模型与外部工具/数据源交互的开放协议，用于接入第三方能力。

---

## P

**Provider（提供方）**
模型服务的供应商（Anthropic、OpenAI、Ollama 等）。

**Prompt（提示词）**
发送给模型的指令文本。分 System Prompt（角色与规则）与 User Prompt（当次任务）。

---

## R

**RSI (Recursive Self-Improvement，递归自我改进)**
系统根据自身运行结果迭代优化提示词与流程的机制。

---

## S

**Skill（技能）**
可被对话调用的原子能力，例如"搜索 arXiv"、"运行 Python 代码"。一个 Skill 由 manifest + 实现组成。

**Snap**
Ubuntu 主导的 Linux 应用打包与分发格式，自动更新。

**System Prompt（系统提示）**
在每次请求开头注入的角色设定与行为规则，用户通常不直接看到。

---

## T

**Token**
模型处理文本的最小单位。中文约 1 字 ≈ 1-2 token，英文约 4 字符 ≈ 1 token。费用按 token 计。

**Tool Calling（工具调用）**
模型输出结构化指令让程序执行（如读文件、发请求），再把结果回灌给模型。

---

## W

**Workflow（工作流）**
把多个步骤（含 Skill 调用、条件分支）编排成可复用、可定时执行的流程。

---

## 易混淆对照

| 容易混淆 | 区别 |
|----------|------|
| Skill vs Workflow | Skill 是单个能力；Workflow 是多个能力的编排 |
| Agent vs Workflow | Workflow 步骤预定义；Agent 的步骤由模型动态决定 |
| Context vs Memory | Context 是临时的对话历史；Memory 是持久化的知识 |
| Provider vs Model | Provider 是服务商；Model 是具体模型（如 claude-sonnet-4-20250514） |
| 卸载 vs 清除数据 | 卸载只删程序；`--purge` 才删用户数据 |
