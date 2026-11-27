# agent_skills：给外部 agent 用的技能

这里的技能按 Agent Skills 标准（SKILL.md，agentskills.io）写，Claude Code、Codex 这类 agent 都能直接加载。技能只写"怎么做"的流程知识；数据和动作都走科研助手的 MCP 服务（`mcp_server/`，8 个工具）。A 自己的 `skills/*.yaml` 是应用内部的技能注册表，和这里是两套，不混用。

技能给用户看的论文内容，都照同目录的 `PRESENTATION.md`（论文呈现标准 v1）来：分卡片、速览、精读三层；证据分【作者】【判断】【建议】三类；写明版本、日期和读得多深。技能是一个目录一个目录单独装的，所以每个技能的 SKILL.md 里另摘了本层用到的规则。

| 技能 | 做什么 | 用到的 MCP 工具 |
| --- | --- | --- |
| `paper-notes` | 一篇论文的中文四段笔记，存回论文库 | papers_search、papers_get、notes_get、notes_write |
| `literature-search` | 在论文库里找论文，给带理由的清单，记下用户的选择 | papers_search、papers_get、papers_mark |
| `citation-verify` | 逐条核对引用的真假和说法 | papers_search、papers_get；库外文献要联网 |
| `group-meeting-picks` | 每周组会挑 1–3 篇 | papers_recommend、papers_get、papers_mark、memory_search |
| `research-memory` | 读写长期记忆，外来内容先隔离 | memory_search、memory_write |
| `daily-paper-picks` | 每天联网筛新论文，挑 3–5 篇写成带证据的中文推荐；关注方向由用户在 `paper-interests.md` 里勾选 | 主要靠联网；可选 memory_search、papers_search、papers_mark |

`daily-paper-picks` 是唯一主要靠联网、不依赖 MCP 的技能：默认关注方向在它目录下的 `default-interests.md`，用户复制到工作区根目录、改名为 `paper-interests.md` 后自己勾选和增删；每次核实到哪、推过哪些论文记在工作区的 `paper-picks/ledger.jsonl`，下次接着查。放进 Codex 的定时任务时，提示词写 `$daily-paper-picks` 即可。

## 安装

现在是手动复制，整个技能目录复制过去，目录名就是技能名：

- Claude Code：个人目录 `~/.claude/skills/技能名/`，或某个项目里的 `.claude/skills/技能名/`（2026-11-22 实测 Claude Code 2.1.321 能从项目目录找到）。
- Codex：个人目录 `~/.codex/skills/技能名/`，或某个仓库里的 `.agents/skills/技能名/`（2026-11-22 实测 Codex 0.169 会读仓库目录里的；21 条触发测试全部挑对）。

agent 还要连上科研助手的 MCP 服务（`python -m mcp_server`，必须设 token）。没连上时，技能会让 agent 直说，不编结果。

## 约定

- 每个技能一个目录，目录名和 frontmatter 的 `name` 相同：小写字母、数字、连字符，不超过 64 个字符。
- frontmatter 只用 `name`、`description`、`metadata` 三个键（Codex 的校验只认 `name`、`description`、`license`、`allowed-tools`、`metadata`）。
- `description` 写清做什么、什么时候用、和相邻技能的分界；不超过 1024 个字符，不含尖括号。
- 正文里的工具名只写 MCP 服务里的本名，参数和 `mcp_server/tools.py` 保持一致。
- 改了技能就改 `metadata.version`。
- 改了 `PRESENTATION.md`，要同步各技能 SKILL.md 里摘的那部分规则。
