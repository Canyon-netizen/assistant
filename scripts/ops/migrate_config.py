#!/usr/bin/env python3
"""配置迁移 CLI 工具。"""
import argparse
import json
import sys
from pathlib import Path


def get_migrations():
    """获取迁移函数映射。"""
    # 动态导入，避免循环依赖
    try:
        from app.config.migrations import migrate, SCHEMA_VERSION
        return migrate, SCHEMA_VERSION
    except ImportError:
        print("[x] 无法导入 app.config.migrations，请确保在项目根目录运行")
        sys.exit(1)


def check(config_path: Path) -> bool:
    """检查配置是否需要迁移。"""
    migrate_fn, target_version = get_migrations()

    if not config_path.exists():
        print(f"配置文件不存在: {config_path}")
        return False

    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"[x] 配置文件不是合法 JSON: {e}")
        return False

    current_version = int(cfg.get("schema_version", 1))

    if current_version == target_version:
        print(f"配置已是最新版本 (v{current_version})")
        return True

    if current_version > target_version:
        print(f"[x] 配置版本 {current_version} 高于程序支持的 {target_version}")
        return False

    print(f"配置需要迁移: v{current_version} -> v{target_version}")
    return False


def apply(config_path: Path) -> bool:
    """执行配置迁移。"""
    migrate_fn, target_version = get_migrations()

    if not config_path.exists():
        print(f"配置文件不存在: {config_path}")
        return False

    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    current_version = int(cfg.get("schema_version", 1))

    if current_version >= target_version:
        print(f"配置已是最新版本 (v{current_version})")
        return True

    # 备份
    import time
    backup = config_path.with_suffix(f".v{current_version}.{int(time.time())}.bak")
    backup.write_text(config_path.read_text(encoding="utf-8"))
    print(f"已备份原配置到: {backup}")

    try:
        new_cfg, applied = migrate_fn(cfg)
        print(f"迁移日志: {', '.join(applied)}")

        # 写入新配置
        config_path.write_text(
            json.dumps(new_cfg, indent=2, ensure_ascii=False),
            encoding="utf-8"
        )
        print(f"配置已迁移到 v{target_version}")
        return True

    except Exception as e:
        print(f"[x] 迁移失败: {e}")
        print(f"原配置已备份到: {backup}")
        return False


def main():
    parser = argparse.ArgumentParser(description="配置迁移工具")
    parser.add_argument("--check", action="store_true", help="检查是否需要迁移")
    parser.add_argument("--apply", action="store_true", help="执行迁移")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path.home() / ".config" / "assistant" / "config.json",
        help="配置文件路径"
    )

    args = parser.parse_args()

    if args.check:
        success = check(args.config)
        sys.exit(0 if success else 1)
    elif args.apply:
        success = apply(args.config)
        sys.exit(0 if success else 1)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
