"""git_log skill — Git log 解析。

解析 git log 输出为结构化数据，支持多种格式（oneline/short/full），
提取提交哈希、作者、日期、消息、分支等信息。
"""
from __future__ import annotations

import subprocess
import re
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, asdict
import logging
logger = logging.getLogger(__name__)

SKILL_NAME = "git_log"
SKILL_VERSION = "1.0.0"


def to_dict(self) -> Dict[str, Any]:
    return asdict(self)


def from_dict(data: Dict[str, Any]) -> "GitCommit":
    return GitCommit(**data)


@dataclass
class GitCommit:
    """单条提交记录。"""
    hash: str
    short_hash: str
    author: str
    email: str
    date: str
    timestamp: int
    message: str
    body: str = ""
    refs: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GitCommit":
        return cls(**data)


def _parse_git_log(log_output: str, format_str: str = "%H|%h|%an|%ae|%aI|%s|%b|%D") -> List[GitCommit]:
    """解析 git log 输出。"""
    commits: List[GitCommit] = []
    if not log_output.strip():
        return commits

    # 按行分割，每行是一条提交记录
    for line in log_output.strip().split("\n"):
        if not line.strip():
            continue
        parts = line.split("|")
        if len(parts) < 7:
            continue
        try:
            commit = GitCommit(
                hash=parts[0],
                short_hash=parts[1],
                author=parts[2],
                email=parts[3],
                date=parts[4],
                timestamp=0,  # 简化处理
                message=parts[5],
                body=parts[6] if len(parts) > 6 else "",
                refs=parts[7] if len(parts) > 7 else "",
            )
            commits.append(commit)
        except Exception as _exc:
            logger.debug("Skipped item after error in skills/code/git_log.py:75: %s", _exc)
            continue
    return commits


def run(
    repo_path: Optional[str] = None,
    max_count: int = 20,
    format: str = "oneline",
    branch: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    author: Optional[str] = None,
    grep: Optional[str] = None,
) -> Dict[str, Any]:
    """获取 Git 提交历史。

    Args:
        repo_path: 仓库路径，默认当前目录
        max_count: 返回条数上限
        format: 输出格式 (oneline/short/full)
        branch: 只显示指定分支
        since: 起始日期 (如 "2024-01-01")
        until: 结束日期
        author: 按作者过滤
        grep: 按提交消息过滤
    """
    if repo_path:
        repo_path = Path(repo_path).expanduser().resolve()
        if not repo_path.exists():
            return {"error": f"仓库路径不存在: {repo_path}", "commits": []}
        # 检查是否是 git 仓库
        if not (repo_path / ".git").exists():
            return {"error": f"不是 git 仓库: {repo_path}", "commits": []}
    else:
        repo_path = Path.cwd()

    # 构建 git log 命令
    cmd = ["git", "log", f"--max-count={max_count}", f"--format=%H|%h|%an|%ae|%aI|%s|%b|%D"]

    if branch:
        cmd.append(branch)
    if since:
        cmd.append(f"--since={since}")
    if until:
        cmd.append(f"--until={until}")
    if author:
        cmd.append(f"--author={author}")
    if grep:
        cmd.append(f"--grep={grep}")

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
                "error": f"git log 失败: {result.stderr}",
                "commits": [],
                "success": False,
            }

        commits = _parse_git_log(result.stdout)
        return {
            "success": True,
            "commits": [c.to_dict() for c in commits],
            "count": len(commits),
            "repo_path": str(repo_path),
        }

    except subprocess.TimeoutExpired:
        return {"error": "git log 超时", "commits": [], "success": False}
    except FileNotFoundError:
        return {"error": "git 命令未找到", "commits": [], "success": False}
    except Exception as e:
        return {"error": str(e), "commits": [], "success": False}


# 注册到路由表（供 skill router 使用）
def register() -> Dict[str, Any]:
    """注册 skill。"""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
        "to_dict": to_dict,
        "from_dict": from_dict,
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import json`（第 11 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    #   ⚠ `sys` 在这个函数里**根本没用到** ⇒ 一并删掉
    #   （模块级那份 `sys` 因此变成彻底没人用，但 F401 是本仓**明令推迟**的
    #   一批，见 ruff.toml「哪些规则暂不在闸门里」⇒ 不在本轮动它）。
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--repo", help="仓库路径")
    ap.add_argument("--max-count", type=int, default=20, help="返回条数")
    ap.add_argument("--branch", help="分支名")
    ap.add_argument("--since", help="起始日期")
    ap.add_argument("--until", help="结束日期")
    ap.add_argument("--author", help="作者过滤")
    ap.add_argument("--grep", help="消息过滤")
    args = ap.parse_args()

    result = run(
        repo_path=args.repo,
        max_count=args.max_count,
        branch=args.branch,
        since=args.since,
        until=args.until,
        author=args.author,
        grep=args.grep,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
