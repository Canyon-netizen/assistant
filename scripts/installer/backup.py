"""备份脚本（E-037）：打包用户数据目录到 zip。"""
from __future__ import annotations

import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

SOURCE_DIR = Path.home() / ".local" / "share" / "research-assistant"
BACKUP_DIR = Path.home() / ".local" / "share" / "research-assistant-backups"


def make_backup(source: Path, dest_dir: Path) -> Path:
    if not source.exists():
        raise FileNotFoundError(source)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / f"backup-{ts}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in source.rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(source))
    return zip_path


def main() -> int:
    zip_path = make_backup(SOURCE_DIR, BACKUP_DIR)
    print(f"backup created: {zip_path}")
    print(f"size: {zip_path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())