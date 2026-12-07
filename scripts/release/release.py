#!/usr/bin/env python3
"""发布脚本：语义版本管理、自动 bump、tag、触发 GitHub Actions。"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def get_tags() -> list[str]:
    """获取所有版本标签。"""
    out = subprocess.run(
        ["git", "tag", "--sort=-v:refname"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return [t for t in out.stdout.strip().splitlines() if t.startswith("v")]


def get_latest_tag() -> str | None:
    """获取最新版本标签。"""
    tags = get_tags()
    return tags[0] if tags else None


def parse_version(tag: str) -> tuple[int, int, int] | None:
    """解析语义化版本号。"""
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", tag)
    if match:
        return (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return None


def bump_version(current: tuple[int, int, int], part: str) -> tuple[int, int, int]:
    """根据类型 bump 版本号。"""
    major, minor, patch = current
    if part == "major":
        return (major + 1, 0, 0)
    elif part == "minor":
        return (major, minor + 1, 0)
    elif part == "patch":
        return (major, minor, patch + 1)
    return current


def format_version(ver: tuple[int, int, int]) -> str:
    """格式化版本号。"""
    return f"v{ver[0]}.{ver[1]}.{ver[2]}"


def create_tag(version: str, message: str = "") -> bool:
    """创建 git tag。"""
    cmd = ["git", "tag", "-a", version, "-m", message or f"Release {version}"]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Failed to create tag: {result.stderr}", file=sys.stderr)
        return False
    print(f"Created tag: {version}")
    return True


def push_tag(version: str) -> bool:
    """推送 tag 到远程。"""
    cmd = ["git", "push", "origin", version]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Failed to push tag: {result.stderr}", file=sys.stderr)
        return False
    print(f"Pushed tag: {version}")
    return True


def trigger_workflow(workflow: str, ref: str = "main") -> bool:
    """触发 GitHub Actions workflow。"""
    cmd = ["gh", "workflow", "run", workflow, "-f", f"ref={ref}"]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Failed to trigger workflow: {result.stderr}", file=sys.stderr)
        return False
    print(f"Triggered workflow: {workflow}")
    return True


def get_current_branch() -> str:
    """获取当前分支。"""
    out = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def release_notes(since: str | None = None) -> str:
    """生成发布说明。"""
    cmd = ["git", "log", "--pretty=format:- %s (%h)", "--date=short"]
    if since:
        cmd.append(f"{since}..")
    else:
        # 默认获取最近 10 条
        cmd.append("-10")

    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description="发布管理")
    parser.add_argument("--bump", choices=["major", "minor", "patch"],
                        help="自动 bump 版本号")
    parser.add_argument("--version", help="指定版本号 (e.g., v1.2.0)")
    parser.add_argument("--tag", action="store_true", help="创建并推送 tag")
    parser.add_argument("--dry-run", action="store_true", help="干跑模式")
    parser.add_argument("--workflow", help="触发 GitHub Actions workflow")
    parser.add_argument("--no-push", action="store_true", help="不推送 tag")
    parser.add_argument("--notes", action="store_true", help="显示发布说明")
    args = parser.parse_args()

    # 确定版本号
    version = args.version

    if args.bump:
        latest = get_latest_tag()
        if latest:
            current_ver = parse_version(latest)
            if current_ver:
                new_ver = bump_version(current_ver, args.bump)
                version = format_version(new_ver)
                print(f"Bumped {args.bump}: {latest} -> {version}")
            else:
                print(f"Cannot parse latest tag: {latest}", file=sys.stderr)
                return 1
        else:
            # 首次发布
            version = "v0.1.0" if args.bump == "patch" else "v1.0.0"
            print(f"First release: {version}")

    if not version:
        print("No version specified. Use --bump or --version", file=sys.stderr)
        return 1

    # 显示发布说明
    if args.notes:
        latest = get_latest_tag()
        notes = release_notes(latest)
        print("\n=== Release Notes ===")
        print(notes)
        return 0

    # 干跑模式
    if args.dry_run:
        print(f"\n=== Dry Run ===")
        print(f"Version: {version}")
        if args.tag:
            print("Would create and push tag")
        if args.workflow:
            print(f"Would trigger workflow: {args.workflow}")
        return 0

    # 创建 tag
    if args.tag:
        # 获取自上一版本的发布说明
        latest = get_latest_tag()
        notes = release_notes(latest)

        if not create_tag(version, notes):
            return 1

        if not args.no_push:
            if not push_tag(version):
                return 1

    # 触发 workflow
    if args.workflow:
        branch = get_current_branch()
        if not trigger_workflow(args.workflow, branch):
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
