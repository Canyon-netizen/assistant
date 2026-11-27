#!/usr/bin/env python3
"""配置与记忆库备份恢复工具。"""
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, List

log = logging.getLogger(__name__)

# 参与备份的目录/文件
INCLUDE = ["config.json", "conversations.db", "memory", "skills/custom", "agents/custom"]
EXCLUDE_SUFFIX = {".log", ".tmp", ".lock", ".pyc"}
EXCLUDE_DIRS = {"logs", "cache", "tmp", "__pycache__"}
MANIFEST = "backup-manifest.json"


def get_data_dir() -> Path:
    """获取数据目录。"""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "assistant"


def _sha256(path: Path) -> str:
    """计算文件 sha256。"""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_sqlite(src: Path, dst: Path) -> None:
    """用 SQLite 在线备份 API。"""
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as src_conn, \
         sqlite3.connect(dst) as dst_conn:
        src_conn.backup(dst_conn)


@dataclass
class BackupResult:
    path: Path
    files: int
    bytes_total: int
    created_at: float = None

    def __post_init__(self):
        if self.created_at is None:
            self.created_at = time.time()


def create(dest_dir: Optional[Path] = None, base: Optional[Path] = None) -> BackupResult:
    """创建备份。"""
    base = base or get_data_dir()
    dest_dir = dest_dir or (base / "backups")
    dest_dir.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    archive = dest_dir / f"assistant-backup-{stamp}.tar.gz"
    manifest: dict = {"created_at": stamp, "files": {}}

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "assistant"
        stage.mkdir()
        for rel in INCLUDE:
            src = base / rel
            if not src.exists():
                continue
            if src.is_dir():
                shutil.copytree(src, stage / rel,
                                ignore=shutil.ignore_patterns(*EXCLUDE_DIRS, "*.log"))
            elif src.suffix == ".db":
                _snapshot_sqlite(src, stage / rel)
            else:
                shutil.copy2(src, stage / rel)

        # 清单
        for path in sorted(stage.rglob("*")):
            if path.is_file() and path.suffix not in EXCLUDE_SUFFIX:
                rel = str(path.relative_to(stage))
                manifest["files"][rel] = {"sha256": _sha256(path),
                                          "size": path.stat().st_size}
        (stage / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        with tarfile.open(archive, "w:gz", compresslevel=6) as tar:
            tar.add(stage, arcname="assistant")

    result = BackupResult(archive, len(manifest["files"]),
                          archive.stat().st_size)
    log.info("backup created: %s (%d files, %.1f MB)",
             archive, result.files, result.bytes_total / 1024 / 1024)
    return result


def verify(archive: Path) -> bool:
    """验证备份完整性。"""
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        root = Path(tmp) / "assistant"
        manifest = json.loads((root / MANIFEST).read_text())
        for rel, meta in manifest["files"].items():
            path = root / rel
            if not path.exists() or _sha256(path) != meta["sha256"]:
                log.error("backup corrupted: %s", rel)
                return False
    return True


def restore(archive: Path, base: Optional[Path] = None, force: bool = False) -> None:
    """恢复备份。"""
    base = base or get_data_dir()
    if not verify(archive):
        raise RuntimeError(f"备份文件校验失败: {archive}")

    safety = base / f"restore-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    base.mkdir(parents=True, exist_ok=True)

    # 移动现有数据
    for rel in INCLUDE:
        src = base / rel
        if src.exists():
            safety.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(safety / rel))

    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        root = Path(tmp) / "assistant"
        for path in sorted(root.rglob("*")):
            if path.name == MANIFEST or not path.is_file():
                continue
            rel = path.relative_to(root)
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)

    log.info("restore complete, previous data moved to %s", safety)


def prune(keep: int = 5, dest_dir: Optional[Path] = None) -> List[Path]:
    """清理旧备份。"""
    dest_dir = dest_dir or (get_data_dir() / "backups")
    backups = sorted(dest_dir.glob("assistant-backup-*.tar.gz"))
    removed = []
    for old in backups[:-keep] if keep > 0 else backups:
        old.unlink()
        removed.append(old)
    return removed


def list_backups(dest_dir: Optional[Path] = None) -> List[dict]:
    """列出所有备份。"""
    dest_dir = dest_dir or (get_data_dir() / "backups")
    if not dest_dir.exists():
        return []
    backups = []
    for f in sorted(dest_dir.glob("assistant-backup-*.tar.gz"), reverse=True):
        stat = f.stat()
        backups.append({
            "name": f.name,
            "size": stat.st_size,
            "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))
        })
    return backups


def main():
    parser = argparse.ArgumentParser(description="数据备份与恢复工具")
    parser.add_argument("action", choices=["create", "list", "verify", "restore", "prune"],
                        help="操作类型")
    parser.add_argument("--dest-dir", type=Path, help="备份目录")
    parser.add_argument("--keep", type=int, default=5, help="保留备份数量")
    parser.add_argument("--archive", type=Path, help="备份文件路径")
    parser.add_argument("--force", action="store_true", help="强制覆盖")

    args = parser.parse_args()

    if args.action == "create":
        result = create(args.dest_dir)
        print(f"备份已创建: {result.path}")
        print(f"文件数: {result.files}, 大小: {result.bytes_total / 1024 / 1024:.1f} MB")
    elif args.action == "list":
        backups = list_backups(args.dest_dir)
        if not backups:
            print("无备份")
        else:
            for b in backups:
                print(f"{b['created']}  {b['name']}  {b['size'] / 1024:.1f} KB")
    elif args.action == "verify":
        if not args.archive:
            print("--archive 参数必填")
            sys.exit(1)
        if verify(args.archive):
            print("备份验证通过")
        else:
            print("备份验证失败")
            sys.exit(1)
    elif args.action == "restore":
        if not args.archive:
            print("--archive 参数必填")
            sys.exit(1)
        restore(args.archive, force=args.force)
        print("恢复完成")
    elif args.action == "prune":
        removed = prune(args.keep, args.dest_dir)
        print(f"已删除 {len(removed)} 个旧备份")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
