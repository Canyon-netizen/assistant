#!/usr/bin/env python3
"""变更日志生成脚本：从 git log 提取 conventional commits 生成 CHANGELOG.md。"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent


# Conventional commit 类型
COMMIT_TYPES = [
    "feat", "fix", "perf", "refactor", "docs", "test", "ci", "build", "chore", "revert"
]

# 区块标题映射
SECTION_TITLES = {
    "feat": "Features",
    "fix": "Bug Fixes",
    "perf": "Performance Improvements",
    "refactor": "Refactoring",
    "docs": "Documentation",
    "test": "Tests",
    "ci": "CI/CD",
    "build": "Build System",
    "chore": "Chore",
    "revert": "Reverts",
    "other": "Other Changes",
}

# 区块顺序
SECTION_ORDER = ["feat", "fix", "perf", "refactor", "docs", "test", "ci", "build", "chore", "revert", "other"]


def get_git_log(since: str | None = None, until: str | None = None) -> list[dict]:
    """获取 git log 记录。"""
    cmd = ["git", "log", "--pretty=format:%h|%s|%an|%ad|%ae", "--date=short"]

    if since:
        cmd.append(f"{since}..")
    if until:
        cmd.append(f"^{until}")

    try:
        out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as e:
        print(f"Git error: {e.stderr}", file=sys.stderr)
        return []

    commits = []
    for line in out.stdout.strip().splitlines():
        if not line:
            continue
        parts = line.split("|", 4)
        if len(parts) < 2:
            continue
        commits.append({
            "sha": parts[0],
            "message": parts[1],
            "author": parts[2] if len(parts) > 2 else "",
            "date": parts[3] if len(parts) > 3 else "",
            "email": parts[4] if len(parts) > 4 else "",
        })
    return commits


def classify_commit(message: str) -> str:
    """根据 conventional commit 规范分类。"""
    # 匹配: type(scope): message 或 type: message
    pattern = r"^(feat|fix|perf|refactor|docs|test|ci|build|chore|revert)(\(.+\))?:"
    match = re.match(pattern, message)
    if match:
        return match.group(1)
    return "other"


def group_commits(commits: list[dict]) -> dict[str, list[dict]]:
    """按类型分组 commits。"""
    groups: dict[str, list[dict]] = {}
    for commit in commits:
        commit_type = classify_commit(commit["message"])
        groups.setdefault(commit_type, []).append(commit)
    return groups


def format_changelog(
    version: str,
    groups: dict[str, list[dict]],
    since: str | None = None,
    until: str | None = None,
) -> str:
    """生成 CHANGELOG 内容。"""
    lines = []

    # 头部
    date = datetime.now().strftime("%Y-%m-%d")
    lines.append(f"# {version} ({date})")
    lines.append("")

    if since or until:
        range_info = []
        if since:
            range_info.append(f"since: {since}")
        if until:
            range_info.append(f"until: {until}")
        lines.append(f"_Changes from {' '.join(range_info)}_")
        lines.append("")

    # 各区块
    for commit_type in SECTION_ORDER:
        if commit_type not in groups:
            continue

        title = SECTION_TITLES.get(commit_type, commit_type.upper())
        lines.append(f"## {title}")
        lines.append("")

        for commit in groups[commit_type]:
            sha = commit["sha"][:7]
            msg = commit["message"]
            date = commit["date"]
            lines.append(f"- {msg} ({sha}, {date})")

        lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成变更日志")
    parser.add_argument("--version", required=True, help="版本号 (e.g., v1.2.0)")
    parser.add_argument("--since", default=None, help="起始引用 (tag/commit)")
    parser.add_argument("--until", default=None, help="结束引用 (tag/commit)")
    parser.add_argument("--output", default=None, help="输出文件 (默认 CHANGELOG.md)")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写入文件")
    args = parser.parse_args()

    # 获取 commits
    commits = get_git_log(args.since, args.until)
    if not commits:
        print("No commits found in range", file=sys.stderr)
        # 尝试不带范围获取
        commits = get_git_log()
        if not commits:
            return 1

    # 分组
    groups = group_commits(commits)

    # 生成 changelog
    changelog = format_changelog(args.version, groups, args.since, args.until)

    if args.dry_run:
        print(changelog)
        return 0

    # 写入文件
    output_path = Path(args.output) if args.output else ROOT / "CHANGELOG.md"

    # 如果文件已存在，追加到顶部
    if output_path.exists():
        existing = output_path.read_text(encoding="utf-8")
        # 找到第一个 # 标题的位置
        match = re.search(r"^# ", existing, re.MULTILINE)
        if match:
            new_content = changelog + "\n\n---\n\n" + existing[match.start():]
        else:
            new_content = changelog + "\n\n---\n\n" + existing
    else:
        new_content = changelog

    output_path.write_text(new_content, encoding="utf-8")
    print(f"Changelog written: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
