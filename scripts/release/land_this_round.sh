#!/usr/bin/env bash
# 落地这一轮：先验（跑没跑过的守卫/刷新器/探针）→ 再暂存（只加本轮那几条路径）→ 再提交。
#
# ⚠⚠ **为什么要有这个脚本**（2026-10-21）
#   那一轮的环境是 **Bash 安全分类器间歇性 503** ⇒
#   **所有执行代码的命令**（`python`/`sqlite3`/`shasum`）与
#   **所有 git 写操作**（`git add`/`git commit`）全被挡住
#   ⇒ 成果只能留在工作区 ⇒ 落地要靠人。
#   ⇒ 把「验 → 暂存 → 复核 → 提交」写成一条命令，**免得落地时漏一步**。
#
# 用法
#   bash scripts/release/land_this_round.sh            # 全套
#   bash scripts/release/land_this_round.sh --check    # 只跑验证，不暂存不提交
#
# ⚠ **它只加本轮那几条路径** —— ⛔ 绝不 `git add -A`：
#   工作区里还有**同事的未提交改动**（app/backend/library.py /
#   app/frontend/js/papers.js / chat.js / CLAUDE.md 等十几个文件），
#   `git add -A` 会把别人的活儿卷进这笔提交。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"

# ⚠ **本轮要提交的全部路径**（新增 8 个 + 修改 2 个）
# ⚠⚠ **这个列表必须包含本脚本自己** —— 否则「落地工具」自己落地不了。
PATHS=(
  "docs/knowledge/ledger.md"
  "docs/agents/skills"
  "scripts/release/update_ledger_snapshot.py"
  "scripts/probes/probe_readable_exposure.py"
  "scripts/release/land_this_round.sh"
  "tests/repo_hygiene/test_ledger_snapshot.py"
  "README.md"
  "docs/dev/index.md"
)

# ⚖ 暂存区的白名单（**必须与 PATHS 一一对应** ⇒ 多了少了都要在这里改）
ALLOW_RE='^(docs/knowledge/ledger\.md|docs/agents/skills/.*|scripts/update_ledger_snapshot\.py|scripts/probe_readable_exposure\.py|scripts/land_this_round\.sh|tests/repo_hygiene/test_ledger_snapshot\.py|README\.md|docs/dev/index\.md)$'

COMMIT_MSG="docs(账本): 把「现在是什么状况 / 哪些结论有实测支撑 / 哪些欠着 / 下一步能动什么」写成一本能接着往下推的账，并给流水线定流程"

step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }

step "0. 确认在这个仓库里"
git rev-parse --git-dir >/dev/null
# ⚠⚠ **别写 `git status --porcelain | head -40`**：
#   `head` 读够就关管道 ⇒ git 收 SIGPIPE（141）⇒ 配合 `set -o pipefail`
#   ⇒ 整条管道返回 141 ⇒ **`set -e` 会把脚本打断**（而且是在最前面就挂）。
#   ⇒ 用 `|| true` 明确放过它。
git status --porcelain | head -40 || true

step "1. 跑本轮新写、还没跑过的东西（**先验再提**）"
# ⚠ ① 刷新器：先只打印（不写库）
if "$PY" scripts/release/update_ledger_snapshot.py --print >/dev/null; then
  echo "  ✓ 刷新器能跑"
else
  echo "  ✗ 刷新器跑不起来 ⇒ 先修它"; exit 1
fi
# ⚠ ② 新守卫（它绿了才继续）
"$PY" -m pytest tests/repo_hygiene/test_ledger_snapshot.py -q
# ⚠ ③ 回归（按目录分进程，一次一个）
"$PY" -m pytest tests/repo_hygiene -q
"$PY" -m pytest tests/app/backend -q
# ⚠ ④ 新探针（慢：单条查询 5~30 s ⇒ 先只跑 1 条，确认它能跑完）
if "$PY" scripts/probes/probe_readable_exposure.py --queries 1; then
  echo "  ✓ 探针能跑"
else
  echo "  ✗ 探针跑不起来 ⇒ 先修它"; exit 1
fi

if [ "${1:-}" = "--check" ]; then
  echo; echo "✅ 只跑了验证（--check）⇒ 没有暂存、没有提交。"
  exit 0
fi

step "2. 暂存（**只加本轮这几条路径**）"
git add -- "${PATHS[@]}"

step "3. 复核暂存区（⛔ 不能有同事的文件混进来）"
git diff --cached --name-only
# ⚠ `grep -Ev`（列出**不**在白名单里的）⇒ 有输出 = 有越界文件
if git diff --cached --name-only | grep -Ev "$ALLOW_RE"; then
  echo "⛔ 暂存区里有本轮之外的文件 ⇒ 停下，先查清楚。"
  exit 1
fi
echo "  ✓ 暂存区只有本轮的文件"

step "4. 提交"
git commit -m "$COMMIT_MSG"
git --no-pager log --oneline -1
echo
echo "✅ 落地完成。⚠ 下一件该做的事：账本 §4 第 1 步（真库 FTS 迁移）"
echo "   —— 它的外部前提本轮已解除（-wal/-shm 边车消失 ⇒ 没人占着真库）。"
