"""app.integration.notifications — 桌面通知（macOS/Windows/Linux 兼容）。

优先级：plyer → macOS osascript → Windows toast → Linux notify-send → 控制台日志。
"""
from __future__ import annotations
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

# plyer 是可选依赖
try:
    from plyer import notification as plyer_notify
    HAS_PLYER = True
except ImportError:
    HAS_PLYER = False

APP_NAME = "Research Assistant"


def notify(
    title: str,
    message: str,
    on_click: Optional[Callable] = None,
    timeout: int = 5,
) -> bool:
    """发送桌面通知。

    Args:
        title: 通知标题
        message: 通知正文
        on_click: 点击通知时的回调
        timeout: 显示时长（秒）

    Returns:
        是否成功发送
    """
    # 截断消息长度
    message = (message or "")[:200]

    # 尝试各平台通知方式
    if _notify_plyer(title, message, timeout):
        return True

    if sys.platform == "darwin":
        if _notify_macos(title, message):
            return True

    if sys.platform.startswith("win"):
        if _notify_windows(title, message):
            return True

    if sys.platform.startswith("linux"):
        if _notify_linux(title, message):
            return True

    # 降级到控制台日志
    print(f"[notify] {title}: {message}")
    return False


def _notify_plyer(title: str, message: str, timeout: int) -> bool:
    """使用 plyer 发送通知。"""
    if not HAS_PLYER:
        return False
    try:
        plyer_notify.notify(
            title=title,
            message=message,
            app_name=APP_NAME,
            timeout=timeout,
        )
        return True
    except Exception as e:
        print(f"[notify] plyer failed: {e}")
        return False


def _notify_macos(title: str, message: str) -> bool:
    """使用 macOS osascript 发送通知。"""
    try:
        # 处理消息中的引号
        safe_message = message.replace('"', '\\"').replace("'", "'")
        safe_title = title.replace('"', '\\"').replace("'", "'")
        script = f'display notification "{safe_message}" with title "{safe_title}"'
        subprocess.run(
            ["osascript", "-e", script],
            check=True,
            capture_output=True,
            timeout=5,
        )
        return True
    except Exception as e:
        print(f"[notify] macOS notification failed: {e}")
        return False


def _notify_windows(title: str, message: str) -> bool:
    """使用 Windows PowerShell 发送通知。"""
    try:
        # 使用 PowerShell 的 [Windows.UI.Notifications]
        script = f'''
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$template = [Windows.UI.Notifications.ToastTemplateType]::Text02
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($template)
$text = $xml.GetElementsByTagName("text")
$text[0].AppendChild($xml.CreateTextNode("{title}")) | Out-Null
$text[1].AppendChild($xml.CreateTextNode("{message}")) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("{APP_NAME}")
$notifier.Show($toast)
'''
        subprocess.run(
            ["powershell", "-Command", script],
            check=True,
            capture_output=True,
            timeout=5,
        )
        return True
    except Exception as e:
        print(f"[notify] Windows notification failed: {e}")
        return False


def _notify_linux(title: str, message: str) -> bool:
    """使用 Linux notify-send 发送通知。"""
    try:
        subprocess.run(
            ["notify-send", title, message, "-t", "5000"],
            check=True,
            capture_output=True,
            timeout=5,
        )
        return True
    except Exception as e:
        print(f"[notify] Linux notification failed: {e}")
        return False


def notify_done(session_id: str, preview: str) -> bool:
    """通知任务完成。"""
    return notify("回答完成", preview)


def notify_error(error_msg: str) -> bool:
    """通知任务失败。"""
    return notify("任务失败", error_msg)


def notify_info(title: str, message: str) -> bool:
    """通知一般信息。"""
    return notify(title, message)


# 全局通知管理器类
class NotificationManager:
    """通知管理器。"""

    def __init__(self) -> None:
        self._enabled = True
        self._on_click_callbacks = []

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = value

    def send(self, title: str, message: str, on_click: Optional[Callable] = None) -> bool:
        """发送通知。"""
        if not self._enabled:
            return False
        return notify(title, message, on_click)

    def send_done(self, session_id: str, preview: str) -> bool:
        """发送任务完成通知。"""
        return self.send("回答完成", preview)

    def send_error(self, error_msg: str) -> bool:
        """发送错误通知。"""
        return self.send("任务失败", error_msg)

    def send_info(self, title: str, message: str) -> bool:
        """发送信息通知。"""
        return self.send(title, message)

    def add_click_callback(self, callback: Callable) -> None:
        """添加点击回调。"""
        self._on_click_callbacks.append(callback)

    def notify_click(self) -> None:
        """通知点击事件。"""
        for cb in self._on_click_callbacks:
            try:
                cb()
            except Exception as e:
                print(f"[notify] click callback failed: {e}")


# 全局实例
_notification_manager: Optional[NotificationManager] = None


def get_notification_manager() -> NotificationManager:
    """获取全局通知管理器。"""
    global _notification_manager
    if _notification_manager is None:
        _notification_manager = NotificationManager()
    return _notification_manager
