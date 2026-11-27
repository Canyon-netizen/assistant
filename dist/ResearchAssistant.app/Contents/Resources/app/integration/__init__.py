"""app.integration — 系统集成模块。

包含：
- tray: 系统托盘
- notifications: 桌面通知
- clipboard: 剪贴板
- share_extension: 分享扩展
- file_association: 文件关联
- url_scheme: URL Scheme
- deep_link: 深度链接
- dock: macOS Dock
- taskbar: Windows 任务栏
"""
from app.integration.tray import TrayIcon, get_tray, create_tray
from app.integration.notifications import (
    NotificationManager,
    get_notification_manager,
    notify,
    notify_done,
    notify_error,
    notify_info,
)
from app.integration.clipboard import ClipboardManager, get_clipboard_manager
from app.integration.share_extension import ShareExtension, get_share_extension
from app.integration.file_association import FileAssociation, get_file_association
from app.integration.url_scheme import (
    URLScheme,
    get_url_scheme,
    build_chat_url,
    build_search_url,
    build_session_url,
    build_settings_url,
    build_skill_url,
)
from app.integration.deep_link import DeepLink, OAuthState, get_deep_link, get_oauth_state
from app.integration.dock import DockIntegration, get_dock
from app.integration.taskbar import TaskbarIntegration, get_taskbar

__all__ = [
    # Tray
    "TrayIcon",
    "get_tray",
    "create_tray",
    # Notifications
    "NotificationManager",
    "get_notification_manager",
    "notify",
    "notify_done",
    "notify_error",
    "notify_info",
    # Clipboard
    "ClipboardManager",
    "get_clipboard_manager",
    # Share Extension
    "ShareExtension",
    "get_share_extension",
    # File Association
    "FileAssociation",
    "get_file_association",
    # URL Scheme
    "URLScheme",
    "get_url_scheme",
    "build_chat_url",
    "build_search_url",
    "build_session_url",
    "build_settings_url",
    "build_skill_url",
    # Deep Link
    "DeepLink",
    "OAuthState",
    "get_deep_link",
    "get_oauth_state",
    # Dock
    "DockIntegration",
    "get_dock",
    # Taskbar
    "TaskbarIntegration",
    "get_taskbar",
]
