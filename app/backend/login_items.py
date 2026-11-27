"""
Login Items Manager for macOS auto-start
使用 launchctl 实现开机自启动
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

# 配置路径
LOGIN_ITEMS_PLIST = Path.home() / "Library/Application Support/Assistant/launch.json"
LAUNCHAGENT_PLIST = Path.home() / "Library/LaunchAgents/com.assistant.app.plist"


class LoginItemsManager:
    """管理 macOS Login Items（通过 LaunchAgent 实现）"""

    def __init__(self):
        self.app_name = "Assistant"
        self.app_path = self._get_app_path()
        self._ensure_config_dir()

    def _ensure_config_dir(self):
        """确保配置目录存在"""
        LOGIN_ITEMS_PLIST.parent.mkdir(parents=True, exist_ok=True)

    def _get_app_path(self) -> str:
        """获取应用路径"""
        if getattr(sys, 'frozen', False):
            # 打包后的路径
            if sys.platform == 'darwin':
                return os.path.dirname(os.path.dirname(os.path.dirname(sys.executable)))
            return os.path.dirname(sys.executable)
        # 开发环境
        return str(Path(__file__).parent.parent.parent)

    def is_enabled(self) -> bool:
        """检查是否已启用 Login Item"""
        if not LOGIN_ITEMS_PLIST.exists():
            return False
        try:
            with open(LOGIN_ITEMS_PLIST, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data.get("enabled", False)
        except (json.JSONDecodeError, IOError):
            return False

    def enable(self) -> bool:
        """启用 Login Item（通过 LaunchAgent）"""
        try:
            # 创建 LaunchAgent plist
            plist_content = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.assistant.app</string>
    <key>ProgramArguments</key>
    <array>
        <string>{self.app_path}/Contents/MacOS/Assistant</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <false/>
    <key>StandardOutPath</key>
    <string>{Path.home()}/Library/Logs/Assistant/assistant.log</string>
    <key>StandardErrorPath</key>
    <string>{Path.home()}/Library/Logs/Assistant/assistant.err</string>
</dict>
</plist>'''

            # 确保目录存在
            LAUNCHAGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)

            # 写入 plist
            LAUNCHAGENT_PLIST.write_text(plist_content, encoding='utf-8')

            # 加载 launchctl
            subprocess.run(
                ["launchctl", "load", str(LAUNCHAGENT_PLIST)],
                capture_output=True,
                text=True
            )

            # 更新配置
            LOGIN_ITEMS_PLIST.write_text(
                json.dumps({"enabled": True}, ensure_ascii=False),
                encoding='utf-8'
            )

            return True
        except Exception as e:
            print(f"Failed to enable Login Item: {e}")
            return False

    def disable(self) -> bool:
        """禁用 Login Item"""
        try:
            # 卸载 launchctl
            subprocess.run(
                ["launchctl", "unload", str(LAUNCHAGENT_PLIST)],
                capture_output=True,
                text=True
            )

            # 删除 plist
            if LAUNCHAGENT_PLIST.exists():
                LAUNCHAGENT_PLIST.unlink()

            # 更新配置
            if LOGIN_ITEMS_PLIST.exists():
                LOGIN_ITEMS_PLIST.write_text(
                    json.dumps({"enabled": False}, ensure_ascii=False),
                    encoding='utf-8'
                )

            return True
        except Exception as e:
            print(f"Failed to disable Login Item: {e}")
            return False

    def get_status(self) -> dict:
        """获取当前状态"""
        return {
            "enabled": self.is_enabled(),
            "app_path": self.app_path,
            "launchagent_path": str(LAUNCHAGENT_PLIST),
        }


def main():
    """命令行接口"""
    import argparse

    parser = argparse.ArgumentParser(description="Assistant Login Items Manager")
    parser.add_argument("action", choices=["enable", "disable", "status", "check"],
                        help="Action to perform")
    args = parser.parse_args()

    manager = LoginItemsManager()

    if args.action == "enable":
        if manager.enable():
            print("Login Item enabled successfully")
        else:
            print("Failed to enable Login Item")
            sys.exit(1)
    elif args.action == "disable":
        if manager.disable():
            print("Login Item disabled successfully")
        else:
            print("Failed to disable Login Item")
            sys.exit(1)
    elif args.action == "status" or args.action == "check":
        status = manager.get_status()
        print(json.dumps(status, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
