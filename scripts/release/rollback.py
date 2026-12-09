#!/usr/bin/env python3
"""回滚脚本：基于 git tag 回滚到上一个稳定版本，支持干跑模式和备份。"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKUP_DIR = Path.home() / ".assistant" / "backups"


def get_tags() -> list[str]:
    """获取所有版本标签（按版本号排序）。"""
    out = subprocess.run(
        ["git", "tag", "--sort=-v:refname"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return [t for t in out.stdout.strip().splitlines() if t.startswith("v")]


def get_current_commit() -> str:
    """获取当前 commit SHA。"""
    out = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def get_commit_message(sha: str) -> str:
    """获取 commit 消息。"""
    out = subprocess.run(
        ["git", "log", "-1", "--pretty=format:%s", sha],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def create_backup() -> Path:
    """创建当前状态备份。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BACKUP_DIR / f"backup_{timestamp}"
    backup_path.mkdir(parents=True, exist_ok=True)

    # 备份关键文件
    files_to_backup = [
        ROOT / "app",
        ROOT / "core",
        ROOT / "agents",
        ROOT / "skills",
        ROOT / "memory",
        ROOT / "workflows",
    ]

    for src in files_to_backup:
        if src.exists():
            dst = backup_path / src.name
            shutil.copytree(src, dst)

    # 备份元数据
    metadata = {
        "timestamp": timestamp,
        "commit": get_current_commit(),
        "message": get_commit_message(get_current_commit()),
    }
    (backup_path / "metadata.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    print(f"Backup created: {backup_path}")
    return backup_path


def rollback_to_tag(target_tag: str, dry_run: bool = False) -> int:
    """回滚到指定 tag。"""
    current_commit = get_current_commit()
    print(f"Current commit: {current_commit[:7]}")
    print(f"Target tag: {target_tag}")

    # 获取目标 commit
    target_commit = subprocess.run(
        ["git", "rev-parse", target_tag],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    print(f"Target commit: {target_commit[:7]}")

    if dry_run:
        print("\n=== Dry Run Mode ===")
        print(f"Would execute:")
        print(f"  git checkout {target_tag}")
        print(f"\nThis will detach HEAD at {target_tag}")
        return 0

    # 实际执行回滚（checkout 到 tag）
    result = subprocess.run(
        ["git", "checkout", target_tag],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        print(f"Rollback failed: {result.stderr}", file=sys.stderr)
        return 1

    print(f"Rolled back to {target_tag}")
    return 0


def rollback_to_commit(target_commit: str, dry_run: bool = False) -> int:
    """回滚到指定 commit。"""
    current_commit = get_current_commit()
    print(f"Current commit: {current_commit[:7]}")
    print(f"Target commit: {target_commit[:7]}")

    if dry_run:
        print("\n=== Dry Run Mode ===")
        print(f"Would execute:")
        print(f"  git checkout {target_commit}")
        return 0

    result = subprocess.run(
        ["git", "checkout", target_commit],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        print(f"Rollback failed: {result.stderr}", file=sys.stderr)
        return 1

    print(f"Rolled back to {target_commit[:7]}")
    return 0


def list_backups() -> None:
    """列出所有备份。"""
    if not BACKUP_DIR.exists():
        print("No backups found")
        return

    for backup in sorted(BACKUP_DIR.iterdir(), reverse=True):
        metadata_file = backup / "metadata.json"
        if metadata_file.exists():
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
            print(f"{backup.name}: {metadata.get('commit', 'unknown')[:7]} - {metadata.get('message', '')}")
        else:
            print(f"{backup.name}: (no metadata)")


def restore_from_backup(backup_name: str, dry_run: bool = False) -> int:
    """从备份恢复。"""
    backup_path = BACKUP_DIR / backup_name
    if not backup_path.exists():
        print(f"Backup not found: {backup_name}", file=sys.stderr)
        return 1

    metadata_file = backup_path / "metadata.json"
    if metadata_file.exists():
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        target_commit = metadata.get("commit")
        print(f"Will restore to commit: {target_commit[:7]}")
    else:
        print("Warning: No metadata found in backup", file=sys.stderr)
        return 1

    if dry_run:
        print("\n=== Dry Run Mode ===")
        print(f"Would restore files from: {backup_path}")
        print(f"Would checkout to: {target_commit}")
        return 0

    # 恢复文件
    for item in backup_path.iterdir():
        if item.name == "metadata.json":
            continue
        dst = ROOT / item.name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(item, dst)

    # checkout 到对应 commit
    result = subprocess.run(
        ["git", "checkout", target_commit],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        print(f"Restore failed: {result.stderr}", file=sys.stderr)
        return 1

    print(f"Restored from backup: {backup_name}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="回滚管理")
    parser.add_argument("--to", help="目标 tag 或 commit（默认上一个 tag）")
    parser.add_argument("--commit", help="目标 commit SHA")
    parser.add_argument("--dry-run", action="store_true", help="干跑模式")
    parser.add_argument("--backup", action="store_true", help="回滚前创建备份")
    parser.add_argument("--list-backups", action="store_true", help="列出所有备份")
    parser.add_argument("--restore", metavar="NAME", help="从备份恢复")
    args = parser.parse_args()

    # 列出备份
    if args.list_backups:
        list_backups()
        return 0

    # 从备份恢复
    if args.restore:
        return restore_from_backup(args.restore, args.dry_run)

    # 获取可用 tags
    tags = get_tags()
    if not tags:
        print("No tags found", file=sys.stderr)
        return 1

    # 确定目标
    target = args.to or args.commit
    if not target:
        # 默认回滚到上一个 tag
        target = tags[1] if len(tags) > 1 else None
        if not target:
            print("No previous tag to rollback to", file=sys.stderr)
            return 1
        print(f"Using default target: {target}")

    # 回滚前备份
    if args.backup and not args.dry_run:
        create_backup()

    # 执行回滚
    if args.commit or (target and target.startswith(tuple("0123456789abcdef"))):
        # 看起来像 commit SHA
        return rollback_to_commit(target, args.dry_run)
    else:
        return rollback_to_tag(target, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
