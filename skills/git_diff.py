"""git_diff skill — Git diff 生成与分析。

生成 git diff 输出，分析变更统计（增删行数、文件数），
支持比较不同分支、提交、标签。
"""
from __future__ import annotations

import subprocess
import re
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, asdict

SKILL_NAME = "git_diff"
SKILL_VERSION = "1.0.0"


@dataclass
class DiffFile:
    """单个文件的 diff 信息。"""
    path: str
    old_path: Optional[str] = None
    status: str = "modified"  # added, deleted, modified, renamed
    additions: int = 0
    deletions: int = 0
    binary: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DiffStats:
    """Diff 统计信息。"""
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0
    files: List[Dict[str, Any]] = None

    def __post_init__(self):
        if self.files is None:
            self.files = []


def _parse_diff_stats(diff_output: str) -> DiffStats:
    """解析 git diff --stat 输出。"""
    stats = DiffStats()
    if not diff_output.strip():
        return stats

    # 解析统计行: "file.py | 5 ++---"
    file_pattern = re.compile(r"(.+?)\s+\|\s+(\d+)\s*\+*-*")
    lines = diff_output.strip().split("\n")

    for line in lines:
        match = file_pattern.match(line)
        if match:
            path = match.group(1).strip()
            changes = int(match.group(2))
            # 简单处理：假设一半增一半删
            stats.files.append({
                "path": path,
                "changes": changes,
            })
            stats.files_changed += 1
        elif "insertions" in line.lower() or "deletions" in line.lower():
            # 解析总行数
            ins_match = re.search(r"(\d+)\s+insertion", line)
            del_match = re.search(r"(\d+)\s+deletion", line)
            if ins_match:
                stats.insertions = int(ins_match.group(1))
            if del_match:
                stats.deletions = int(del_match.group(1))

    return stats


def _parse_diff_files(diff_output: str) -> List[DiffFile]:
    """解析 diff 输出中的文件列表。"""
    files = []
    # 匹配 diff --git a/path b/path 这样的行
    git_file_pattern = re.compile(r"diff --git a/(.+?) b/(.+)")
    current_file = None

    for line in diff_output.split("\n"):
        match = git_file_pattern.match(line)
        if match:
            old_path = match.group(1)
            new_path = match.group(2)
            status = "modified"
            if "new file" in line:
                status = "added"
            elif "deleted file" in line:
                status = "deleted"
            elif "rename" in line:
                status = "renamed"
            current_file = DiffFile(path=new_path, old_path=old_path, status=status)
            files.append(current_file)
        elif current_file and line.startswith("+"):
            current_file.additions += 1
        elif current_file and line.startswith("-"):
            current_file.deletions += 1

    return files


def run(
    repo_path: Optional[str] = None,
    source: str = "HEAD",
    target: Optional[str] = None,
    staged: bool = False,
    cached: bool = False,
    stat_only: bool = False,
    ignore_whitespace: bool = False,
    file_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """生成 git diff。

    Args:
        repo_path: 仓库路径
        source: 源提交/分支（默认 HEAD）
        target: 目标提交/分支
        staged: 只显示暂存区差异
        cached: 同 staged（别名）
        stat_only: 只显示统计信息
        ignore_whitespace: 忽略空白差异
        file_filter: 只显示匹配的文件
    """
    # 确定仓库路径
    if repo_path:
        repo_path = Path(repo_path).expanduser().resolve()
        if not repo_path.exists():
            return {"error": f"仓库路径不存在: {repo_path}", "success": False}
    else:
        repo_path = Path.cwd()

    # 构建命令
    cmd = ["git", "diff"]

    if staged or cached:
        cmd.append("--cached")
    if stat_only:
        cmd.append("--stat")
    if ignore_whitespace:
        cmd.append("-w")
    if file_filter:
        cmd.append("--")
        cmd.append(file_filter)

    # 添加比较对象
    if target:
        cmd.append(f"{source}...{target}")
    elif source and source != "HEAD":
        cmd.append(source)

    try:
        result = subprocess.run(
            cmd,
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=30,
        )

        if result.returncode != 0:
            return {
                "error": f"git diff 失败: {result.stderr}",
                "success": False,
                "diff": "",
            }

        diff_text = result.stdout

        # 解析统计信息
        stat_result = subprocess.run(
            cmd + ["--stat"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=30,
        )
        stats = _parse_diff_stats(stat_result.stdout) if stat_result.returncode == 0 else DiffStats()
        files = _parse_diff_files(diff_text)

        return {
            "success": True,
            "diff": diff_text[:100000],  # 限制长度
            "stats": {
                "files_changed": stats.files_changed,
                "insertions": stats.insertions,
                "deletions": stats.deletions,
                "files": [f.to_dict() for f in files],
            },
            "repo_path": str(repo_path),
            "source": source,
            "target": target,
        }

    except subprocess.TimeoutExpired:
        return {"error": "git diff 超时", "success": False}
    except FileNotFoundError:
        return {"error": "git 命令未找到", "success": False}
    except Exception as e:
        return {"error": str(e), "success": False}


def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--repo", help="仓库路径")
    ap.add_argument("--source", default="HEAD", help="源提交")
    ap.add_argument("--target", help="目标提交")
    ap.add_argument("--staged", action="store_true", help="显示暂存区差异")
    ap.add_argument("--stat-only", action="store_true", help="只显示统计")
    ap.add_argument("--ignore-whitespace", action="store_true", help="忽略空白")
    ap.add_argument("--file", help="文件过滤器")
    args = ap.parse_args()

    result = run(
        repo_path=args.repo,
        source=args.source,
        target=args.target,
        staged=args.staged,
        stat_only=args.stat_only,
        ignore_whitespace=args.ignore_whitespace,
        file_filter=args.file,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
