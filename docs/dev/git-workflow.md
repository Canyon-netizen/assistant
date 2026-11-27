# Git 工作流（E-058）

## 分支策略

简化版 GitHub Flow：

- `main`：生产分支
- `feat/*`：功能分支
- `fix/*`：bug 修复
- `chore/*`：杂项
- `codex/*`：**AI 侧一任务一分支**（本仓库实际在用的，见下节）

## 分支纪律：合并即删（2026-10-21 实测后补）

本仓库的协作是「**一任务一分支**」：AI 侧在 `codex/<任务名>` 上开工 → 开 PR → 合并进 `main`。
⚠ **合并后必须立刻删掉远端分支** —— 这不是洁癖，见下面的实测。

### 为什么（实测数据）

2026-10-21 实测远端 **97 条 ref 里 95 条是主题分支**：

| 类别 | 条数 | 状态 |
|---|---:|---|
| `codex/*` | **84** | **全部已合并**（`git rev-list --count main..<分支>` 实测 = **0**）⇒ 纯噪声 |
| `dependabot/*` | 11 | 各带 1 笔未合并的依赖 bump，基线已落后 1255～2062 笔 |

⇒ 后果不是「列表难看」，是**「这条是不是已经做过了」永远查不清** ——
84 条看着像待办、其实全是两周前的历史。

### 怎么清

```bash
# ① 看一眼（**默认只读**，什么都不删）
.venv/bin/python -m scripts.prune_merged_branches

# ② 真删已合并的远端分支
.venv/bin/python -m scripts.prune_merged_branches --apply
```

⚠ 脚本删前会**逐条现场复核**「独有提交数 = 0」⇒ **删零损失**（删掉的都是已在 `main` 里的内容）。

⚠ **未合并的分支不许顺手删**：要删必须
`--apply-unmerged --allow <分支名>` **逐条点名** ——
目的是让「顺手全删」必须是一次**显式选择**，而不是一个默认动作。

⚠ 脚本**只动远端**，不碰本地工作区 —— 本仓库常有并发会话在同一个工作区里干活，
任何 `git checkout` / `reset --hard` / `clean` / `stash` 都会毁掉别人的在制品。

### 为什么会自己清掉

⚠ 该仓库的 GitHub **「合并后自动删分支」是开着的**
（实测：推 merge commit 后，那 6 条 dependabot 远端分支自己消失了）⇒ 正常流程不必手动删。
⚠ 但**批量导入 / 跨仓库搬来的分支不会触发它** ⇒ 仍要定期跑一次上面的脚本。

## 主分支保护

`main` 受保护：

- 必须通过 CI
- 必须有 1 个 review 批准
- 必须 squash merge

## Commit 规范

Conventional Commits + 中文说明：

```
feat(模块): 简短描述

详细描述（可多段）

Refs: C-XXX-1
```

## Squash Merge

PR 合并不保留中间 commits：

```
Squash: feat(skill): add arxiv_search

- 实现核心逻辑
- 添加 12 个测试
- 更新文档

Refs: C-123-1
```

## Tag 规范

- 格式：`v{major}.{minor}.{patch}`
- 示例：`v1.2.0`
- 创建：`git tag -a v1.2.0 -m "Release 1.2.0"`

## 发布流程

1. 开发者提交 PR → review → merge 到 `main`
3. 维护者确认 main 通过 CI
4. 创建 tag：`git tag v1.2.0`
5. push tag：`git push origin v1.2.0`
6. CI 自动：
   - 构建 wheel + sdist
   - 发布 PyPI
   - 创建 GitHub Release
   - 更新 CHANGELOG

## CHANGELOG

自动生成（`scripts/release.py --tag v1.2.0 --since v1.1.0`）：

```
# v1.2.0
_Released: 2026-09-21_

## Features
- feat(skill): add arxiv_search (a1b2c3d, 2026-09-20)

## Bug Fixes
- fix(rag): handle empty context (e3f4g5h, 2026-09-19)
```

## 回滚

使用 `scripts/rollback.py --to v1.1.0 --dry-run` 检查回滚范围。

确认后：`scripts/rollback.py --to v1.1.0` 自动 revert 之间的 commits。