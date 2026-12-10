"""app.integration.tray — 系统托盘（图标 + 右键菜单 + 通知）。

支持 macOS/Windows/Linux 三平台，无对应平台 API 时优雅降级。
"""
from __future__ import annotations
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# pystray 是可选依赖
try:
    import pystray
    from PIL import Image
    HAS_TRAY = True
except Exception:
    # pystray 在导入时打开显示连接。托盘失败时仍应能导入其他系统集成。
    HAS_TRAY = False
    logging.getLogger(__name__).debug("系统托盘不可用", exc_info=True)

# 图标路径
ICON_PATH = Path(__file__).resolve().parents[2] / "app" / "assets" / "icon.png"


class TrayIcon:
    """系统托盘图标。"""

    def __init__(self, window: Any = None, port: int = 7860, on_quit: Optional[Callable] = None) -> None:
        self.window = window
        self.port = port
        self.on_quit = on_quit
        self.started_at = time.time()
        self._icon: Optional["pystray.Icon"] = None
        self._thread: Optional[threading.Thread] = None
        self._status_callbacks: List[Callable] = []

    def _build_icon(self) -> "pystray.Icon":
        """构建托盘图标。"""
        # 尝试加载图标
        icon_image = None
        if ICON_PATH.exists():
            try:
                icon_image = Image.open(ICON_PATH)
            except Exception as e:
                print(f"[tray] 加载图标失败: {e}")

        # 如果没有图标，创建一个简单的
        if icon_image is None:
            icon_image = self._create_default_icon()

        # 构建菜单
        menu = self._build_menu()

        return pystray.Icon(
            name="research-assistant",
            icon=icon_image,
            title="Research Assistant",
            menu=menu,
        )

    def _create_default_icon(self) -> Image.Image:
        """创建默认图标。"""
        try:
            from PIL import Image
            # 创建一个 32x32 的简单图标
            img = Image.new('RGB', (32, 32), color='white')
            return img
        except Exception:
            # 返回一个简单的白色图标
            return Image.new('RGB', (32, 32), color='white')

    def _status_text(self) -> str:
        """获取状态文本。"""
        uptime = int(time.time() - self.started_at)
        mins, secs = divmod(uptime, 60)
        return f"运行中 · {mins}m{secs:02d}s · :{self.port}"

    def _build_menu(self) -> "pystray.Menu":
        """构建右键菜单。"""
        return pystray.Menu(
            pystray.MenuItem("显示窗口", self.show_window, default=True),
            pystray.MenuItem(self._status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("新建对话", self.new_session),
            pystray.MenuItem("设置", self.open_settings),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self.quit_app),
        )

    def show_window(self, icon=None, item=None) -> None:
        """显示并聚焦窗口。"""
        if self.window is None:
            return
        try:
            self.window.show()
            self.window.restore()
        except Exception as e:
            print(f"[tray] show_window failed: {e}")

    def new_session(self, icon=None, item=None) -> None:
        """新建对话。"""
        self.show_window()
        if self.window:
            try:
                self.window.evaluate_js("if(window.createNewSession)window.createNewSession()")
            except Exception as e:
                print(f"[tray] new_session failed: {e}")

    def open_settings(self, icon=None, item=None) -> None:
        """打开设置。"""
        self.show_window()
        if self.window:
            try:
                self.window.evaluate_js("if(window.openSettings)window.openSettings()")
            except Exception as e:
                print(f"[tray] open_settings failed: {e}")

    def quit_app(self, icon=None, item=None) -> None:
        """退出应用。"""
        if self.on_quit is not None:
            try:
                self.on_quit()
            except Exception as e:
                print(f"[tray] on_quit failed: {e}")
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception as e:
                print(f"[tray] window.destroy failed: {e}")
        self.stop()

    def start(self) -> bool:
        """启动托盘图标。"""
        if not HAS_TRAY:
            print("[tray] pystray 未安装，跳过托盘图标")
            return False

        try:
            self._icon = self._build_icon()
            # 使用 run_detached 在 macOS 上避免阻塞主线程
            self._icon.run_detached()
            return True
        except Exception as e:
            print(f"[tray] 启动失败: {e}")
            return False

    def stop(self) -> None:
        """停止托盘图标。"""
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception as e:
                print(f"[tray] stop failed: {e}")
            self._icon = None

    def update_status(self) -> None:
        """更新状态（重建菜单）。"""
        if self._icon is not None:
            try:
                self._icon.menu = self._build_menu()
            except Exception as e:
                print(f"[tray] update_status failed: {e}")

    def add_status_callback(self, callback: Callable) -> None:
        """添加状态回调。"""
        self._status_callbacks.append(callback)

    def notify_status(self) -> None:
        """通知状态更新。"""
        for cb in self._status_callbacks:
            try:
                cb()
            except Exception as e:
                print(f"[tray] status callback failed: {e}")


# 全局托盘实例
_tray: Optional[TrayIcon] = None


def get_tray(window: Any = None, port: int = 7860, on_quit: Optional[Callable] = None) -> Optional[TrayIcon]:
    """获取全局托盘实例。"""
    global _tray
    if _tray is None:
        if HAS_TRAY:
            _tray = TrayIcon(window=window, port=port, on_quit=on_quit)
        else:
            return None
    return _tray


def create_tray(window: Any = None, port: int = 7860, on_quit: Optional[Callable] = None) -> Optional[TrayIcon]:
    """创建托盘实例（不自动启动）。"""
    if not HAS_TRAY:
        return None
    return TrayIcon(window=window, port=port, on_quit=on_quit)
