---
trigger: always_on
description: 本工作区 GitHub Issue → dev 分支开发 → 单功能单次 commit → PR 审核合并与回写 Issue 的标准研发流程规则。
---

# 工作区研发与提交流程规则（Issue → dev → Commit → PR）

在 `research` 工作区及 `Canyon-netizen/assistant` 仓库中开展问题修复或功能开发时，必须严格遵守以下流程：

## 1. 发现新问题 / 新需求：先建 GitHub Issue
- 当用户反馈或发现新 Bug、体验问题或新需求时，**第一步先向 `Canyon-netizen/assistant` 提交 GitHub Issue**（可通过 `gh issue create` 或项目内 `core/github_issues.py`），拿到真实 Issue 编号 `#<N>`。
- 若用户已经给出 Issue 编号（或正在处理已有 Issue），直接复用该编号，不重复建单。
- Issue 内容必须经过敏感信息脱敏，严禁泄露 Token、API Key、密钥或本地私密路径。

## 2. 在 `dev` 分支开发，严禁直推 `main`
- 任何代码改动都在 `dev` 分支上进行（确保先切换到 `dev` 并与 `origin/dev` 同步）；绝不直接向受保护主分支 `main` 推送提交。
- 修改完成后，按改动范围运行本地验证：
  - 代码静态检查：`ruff check .`
  - 对应后端 / Core 单元测试（新增/删除 `tests/test_*.py` 或测试目录时，同步执行 `python -m scripts.gen_test_dirs`）
  - 涉及前端改动时运行对应前端 `node --test` / `make test-frontend`
  - 密钥泄露自检：`python scripts/ci_secret_scan.py`

## 3. 每开发完一个功能 / 修复：必须立即 `commit` 一次
- **每完成一个独立功能或一个独立问题的修复并验证通过后，立即执行一次独立的原子 `git commit`**，避免把多个功能长期堆在未提交工作区。
- 提交信息使用 Conventional Commits 格式，修复 Issue 时注明关联编号，例如：
  - `fix(im): 修复飞书定时简报推送异常 (refs #12)`
  - `feat(ui): 新增桌面端反馈入口`
- 提交前必须检查 `git status` 与 `git diff --cached`，严禁把本地临时/过程文档（如 `docs/antigravity_other_work/`、`docs/minimax_m4_longrun/`）、缓存或凭证文件误提交进仓库。

## 4. 推送 `dev`、发起/更新 PR 并报告 Issue 已解决
- 提交后推送到远端开发分支：`git push origin dev`。
- 向 `main` 发起或更新 Pull Request：
  - 若当前没有打开的 `dev -> main` PR，立即创建新 PR，并在 PR 正文中写入 `Closes #<N>`（或 `Fixes #<N>`）关联对应 Issue。
  - 若已有打开中的 `dev -> main` PR，推送后同步更新 PR 正文，补充本轮改动摘要与 `Closes #<N>`。
- **在 Issue 下回复解决报告**：使用 `gh issue comment <N>` 在对应 Issue 下简要汇报根因、修复方案、提交 SHA、关联 PR 链接与本地验证结果（待 PR 通过 CI 审核合并到 `main` 后自动关闭 Issue）。
- **PR 完成后必须向用户交付「审核清单 + 验收步骤」**：回复用户时除列出 **Issue 链接、Commit SHA、PR 链接、已实测通过项与未验证项** 外，必须明确附上两份可直接照着操作的清单：
  1. **你需要审核什么（PR Review 重点清单）**：按改动风险与关注点拆出需要人工把关的核心内容（如核心逻辑/状态变更、破坏性操作保护、界面交互与视觉体验、权限/安全边界、远端 CI 必过检查状态），并指明重点文件。
  2. **你应该如何验证修改成功（实操验收步骤）**：给出可直接打开的预览入口或验证命令（例如本地展示端口 `http://127.0.0.1:7861` / `7860` 或构建的测试安装包）、一步步可点击/可观察的操作路径与对应的预期结果（同时涵盖正常路径与关键边界/防误操作检查）。

## 5. 本地网站端口约定
- 本地 Web 服务默认固定使用 **`7860`**（`http://127.0.0.1:7860`），不未经用户同意静默飘逸到随机高位端口。
- 同时支持用户通过「设置 → 通用 → 本地服务」（`general.server_port`）或 `APP_PORT` / `--port` 自定义端口，以及通过「查找空闲端口」或开启「端口被占用时自动寻找空闲端口」（`general.auto_find_free_port` / `APP_AUTO_PORT=1` / `--auto-port`）按需选用空闲端口。

