#!/usr/bin/env python3
"""跨平台卸载脚本。"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
import logging
logger = logging.getLogger(__name__)


def get_install_dir() -> Path:
    """获取安装目录。"""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Programs" / "Assistant"
    else:
        return Path(os.environ.get("ASSISTANT_INSTALL_DIR", Path.home() / ".local" / "share" / "assistant"))


def get_bin_dir() -> Path:
    """获取 bin 目录。"""
    if os.name == "nt":
        return get_install_dir()
    else:
        return Path(os.environ.get("ASSISTANT_BIN_DIR", Path.home() / ".local" / "bin"))


def get_config_dir() -> Path:
    """获取配置目录。"""
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Assistant"
    else:
        return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "assistant"


def get_data_dir() -> Path:
    """获取数据目录。"""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Assistant"
    else:
        return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "assistant"


def get_cache_dir() -> Path:
    """获取缓存目录。"""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Assistant" / "Cache"
    else:
        return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "assistant"


def stop_services():
    """停止服务。"""
    if os.name == "nt":
        # 停止 Windows 服务
        try:
            subprocess.run(["sc", "stop", "AssistantService"], capture_output=True)
        except Exception as _exc:
            logger.debug("Ignored error in scripts/uninstall.py:57: %s", _exc)
    else:
        # 停止 systemd 服务
        try:
            subprocess.run(["systemctl", "--user", "stop", "assistant.service"], capture_output=True)
            subprocess.run(["systemctl", "--user", "disable", "assistant.service"], capture_output=True)
        except Exception as _exc:
            logger.debug("Ignored error in scripts/uninstall.py:64: %s", _exc)


def kill_processes():
    """终止进程。"""
    import signal
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/IM", "Assistant.exe"], capture_output=True)
        except Exception as _exc:
            logger.debug("Ignored error in scripts/uninstall.py:74: %s", _exc)
    else:
        try:
            # 使用 pkill
            subprocess.run(["pkill", "-f", "assistant"], capture_output=True)
        except Exception as _exc:
            logger.debug("Ignored error in scripts/uninstall.py:80: %s", _exc)


def uninstall(purge: bool = False, dry_run: bool = False, yes: bool = False):
    """执行卸载。"""
    install_dir = get_install_dir()
    bin_dir = get_bin_dir()
    config_dir = get_config_dir()
    data_dir = get_data_dir()
    cache_dir = get_cache_dir()

    targets = [
        ("安装目录", install_dir),
        ("快捷方式", Path.home() / "Desktop" / "Assistant.lnk" if os.name == "nt" else None),
        ("启动项", Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Assistant.lnk" if os.name == "nt" else None),
    ]

    if purge:
        targets.extend([
            ("配置目录", config_dir),
            ("数据目录", data_dir),
            ("缓存目录", cache_dir),
        ])

    # 过滤掉 None
    targets = [(n, p) for n, p in targets if p is not None]

    # 收集要删除的路径
    to_delete = []
    for name, path in targets:
        if path.exists() or path.is_symlink():
            to_delete.append((name, path))

    if not to_delete:
        print("未找到要删除的内容")
        return

    # 显示将删除的内容
    print("将删除以下内容：")
    for name, path in to_delete:
        print(f"  {name}: {path}")

    if purge:
        print("  (含用户数据！)")

    # 确认
    if not yes:
        response = input("\n确认卸载？[y/N] ")
        if response.lower() != "y":
            print("已取消")
            return

    if dry_run:
        print("[dry-run] 模拟删除完成")
        return

    # 执行删除
    print("\n正在卸载...")
    stop_services()
    kill_processes()

    for name, path in to_delete:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            print(f"  已删除: {name}")
        except Exception as e:
            print(f"  删除失败 {name}: {e}")

    print("\n卸载完成。用户数据已保留。" if not purge else "\n完全卸载完成。")


def main():
    parser = argparse.ArgumentParser(description="卸载 Assistant")
    parser.add_argument("--purge", action="store_true", help="同时删除用户数据")
    parser.add_argument("--dry-run", action="store_true", help="仅显示要删除的内容")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认")

    args = parser.parse_args()
    uninstall(purge=args.purge, dry_run=args.dry_run, yes=args.yes)


if __name__ == "__main__":
    main()
