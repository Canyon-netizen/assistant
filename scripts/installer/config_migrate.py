"""配置迁移脚本（E-036）。"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path


def backup_config(config_path: Path) -> Path:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = config_path.with_suffix(f".{ts}.bak")
    shutil.copy2(config_path, backup)
    return backup


def migrate_v1_to_v2(config: dict) -> dict:
    """v1 → v2：将 `enable_x` 布尔字段合并到 `features` dict。"""
    flags = {k: config.pop(k) for k in list(config.keys()) if k.startswith("enable_")}
    if flags:
        config.setdefault("features", {}).update({k.removeprefix("enable_"): v for k, v in flags.items()})
    config["_schema_version"] = 2
    return config


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: config_migrate.py <config.json>")
        return 1
    config_path = Path(sys.argv[1])
    if not config_path.exists():
        print(f"config not found: {config_path}")
        return 1
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    schema_version = raw.get("_schema_version", 1)
    if schema_version < 2:
        backup = backup_config(config_path)
        print(f"backed up to {backup}")
        migrated = migrate_v1_to_v2(raw)
        config_path.write_text(json.dumps(migrated, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"migrated v{schema_version} → v2")
    else:
        print(f"already at latest schema version {schema_version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())