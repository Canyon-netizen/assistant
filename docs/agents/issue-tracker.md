# Issue tracker

本项目的 issue 走 **GitHub Issues**，技能用 `gh` CLI 读写。

- 仓库：`Canyon-netizen/assistant`（remote `origin`，SSH）
- 创建：`gh issue create --title "..." --body "..."`
- 读取：`gh issue list` / `gh issue view <n>`
- 更新：`gh issue edit <n> --add-label ...` / `--add-assignee ...`

## ⚠ 前置条件：gh CLI 尚未安装（2026-10-06 实测）

```
$ gh auth status
/bin/bash: gh: command not found
```

⇒ **在装好之前，任何依赖 issue tracker 的技能（`to-tickets` / `triage` /
`to-spec`）都无法真正写入 issue。** 它们仍可用于生成内容，但落盘那步会失败。

安装（需用户执行，本会话无 brew 权限）：

```bash
brew install gh
gh auth login          # 或 gh auth login --with-token < token
```

装好后回来把本文件顶部的「前置条件」段删掉。

## 说明

- 本仓库 `plans/` 目录被 `.gitignore` 排除（用户 2026-09 的决定），**规划文档不进 git**。
  ⇒ 需要随代码走的规格说明放 issue 或代码注释，不要依赖 `plans/commits/`。
- commit 规格驱动：`plans/commits/{PHASE}-{STEP:03d}-{SUB}-{slug}.md` 是本地工作流，
  不是 issue tracker 的替代品。两套并存：`plans/` 管执行顺序，issue 管跨会话的待办。
- 外部 PR 不进 triage 队列（`use_prs_as_request_surface: false`）。