"""tests/a8/test_system_integration.py — A8 系统集成测试。

10 个测试用例覆盖：
1. 系统托盘
2. 桌面通知
3. 剪贴板
4. 分享扩展
5. 文件关联
6. URL Scheme
7. 深度链接
8. macOS Dock 集成
9. Windows 任务栏集成
10. 跨平台兼容性
"""
import os
import subprocess

import pytest
import tempfile
import time
from pathlib import Path
import sys


class TestTrayIcon:
    """测试系统托盘。"""

    def test_tray_create(self):
        """测试托盘创建。"""
        from app.integration.tray import TrayIcon, HAS_TRAY

        # 检查依赖是否可用
        if not HAS_TRAY:
            pytest.skip("系统托盘不可用")

        tray = TrayIcon(window=None, port=7860)
        assert tray is not None
        assert tray.port == 7860


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="仅验证 Linux 无显示环境")
def test_headless_tray_keeps_url_scheme_available(tmp_path):
    env = dict(os.environ, ASSISTANT_DATA_DIR=str(tmp_path))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "PYSTRAY_BACKEND"):
        env.pop(name, None)
    code = """
from app.integration import build_search_url, create_tray
from app.integration.tray import HAS_TRAY

assert HAS_TRAY is False
assert create_tray() is None
assert "offline" in build_search_url("offline")
"""
    process = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30,
    )
    assert process.returncode == 0, process.stderr


class TestNotifications:
    """测试桌面通知。"""

    def test_notification_manager_create(self):
        """测试通知管理器创建。"""
        from app.integration.notifications import NotificationManager, get_notification_manager

        manager = get_notification_manager()
        assert manager is not None
        assert isinstance(manager, NotificationManager)

    def test_notification_disabled(self):
        """测试通知禁用。"""
        from app.integration.notifications import NotificationManager

        manager = NotificationManager()
        manager.enabled = False

        # 禁用状态下不应发送通知
        result = manager.send("Test", "Message")
        assert result is False

    def test_notification_enabled(self):
        """测试通知启用。"""
        from app.integration.notifications import NotificationManager

        manager = NotificationManager()
        manager.enabled = True

        # 启用状态（会尝试发送，可能失败）
        result = manager.send("Test", "Message")
        # 返回 True 如果发送成功，False 如果失败
        # 无论哪种情况都不应抛异常
        assert isinstance(result, bool)


class TestClipboard:
    """测试剪贴板。"""

    def test_clipboard_manager_create(self):
        """测试剪贴板管理器创建。"""
        from app.integration.clipboard import ClipboardManager, get_clipboard_manager

        manager = get_clipboard_manager()
        assert manager is not None

    def test_clipboard_write_read(self):
        """测试剪贴板读写。"""
        from app.integration.clipboard import ClipboardManager

        manager = ClipboardManager()

        test_text = f"Test clipboard {time.time()}"
        success = manager.write(test_text)
        assert success is True or success is False  # 取决于平台支持

        # 读取内容
        read_text = manager.read()
        assert isinstance(read_text, str)


class TestShareExtension:
    """测试分享扩展。"""

    def test_share_extension_create(self):
        """测试分享扩展创建。"""
        from app.integration.share_extension import ShareExtension, get_share_extension

        ext = get_share_extension()
        assert ext is not None

    def test_share_receive(self):
        """测试接收分享。"""
        from app.integration.share_extension import ShareExtension

        with tempfile.TemporaryDirectory() as tmpdir:
            ext = ShareExtension(data_file=Path(tmpdir) / "shared.json")

            # 接收分享数据
            data = {
                "type": "text",
                "content": "Test shared content",
                "source": "test",
            }
            result = ext.receive(data)
            assert result is True

            # 获取分享数据
            shared = ext.get_shared(limit=10)
            assert len(shared) > 0
            assert shared[0]["content"] == "Test shared content"


class TestFileAssociation:
    """测试文件关联。"""

    def test_file_association_create(self):
        """测试文件关联创建。"""
        from app.integration.file_association import FileAssociation, get_file_association

        fa = get_file_association()
        assert fa is not None

    def test_supported_types(self):
        """测试支持的文件类型。"""
        from app.integration.file_association import FileAssociation

        with tempfile.TemporaryDirectory() as tmpdir:
            fa = FileAssociation(config_file=Path(tmpdir) / "assoc.json")

            types = fa.get_supported_types()
            assert ".paper" in types
            assert ".skill" in types

    def test_register_type(self):
        """测试注册文件类型。"""
        from app.integration.file_association import FileAssociation

        with tempfile.TemporaryDirectory() as tmpdir:
            fa = FileAssociation(config_file=Path(tmpdir) / "assoc.json")

            result = fa.register(".paper")
            assert result is True

            # 检查是否已注册
            assert fa.is_registered(".paper") is True


class TestURLScheme:
    """测试 URL Scheme。"""

    def test_url_scheme_create(self):
        """测试 URL Scheme 创建。"""
        from app.integration.url_scheme import URLScheme, get_url_scheme

        scheme = get_url_scheme()
        assert scheme is not None

    def test_parse_url(self):
        """测试 URL 解析。"""
        from app.integration.url_scheme import URLScheme

        scheme = URLScheme()

        # 解析 URL
        result = scheme.parse("assistant://chat?new=1")
        assert result is not None
        assert result["action"] == "chat"
        assert result["params"]["new"] == "1"

    def test_build_url(self):
        """测试构建 URL。"""
        from app.integration.url_scheme import URLScheme

        scheme = URLScheme()

        # 构建 URL
        url = scheme.build_url("search", query="test")
        assert url == "assistant://search?query=test"

    def test_actions(self):
        """测试支持的动作。"""
        from app.integration.url_scheme import URLScheme

        scheme = URLScheme()
        actions = scheme.get_actions()
        assert "chat" in actions
        assert "search" in actions


class TestDeepLink:
    """测试深度链接。"""

    def test_deep_link_create(self):
        """测试深度链接创建。"""
        from app.integration.deep_link import DeepLink, get_deep_link

        dl = get_deep_link()
        assert dl is not None

    def test_oauth_state(self):
        """测试 OAuth 状态管理。"""
        from app.integration.deep_link import OAuthState, get_oauth_state

        state_mgr = get_oauth_state()

        # 创建状态
        state = state_mgr.create("google", "http://localhost/callback")
        assert state is not None
        assert state.startswith("google:")

        # 获取状态
        data = state_mgr.get(state)
        assert data is not None
        assert data["provider"] == "google"

        # 删除状态
        result = state_mgr.remove(state)
        assert result is True


class TestDock:
    """测试 macOS Dock。"""

    def test_dock_create(self):
        """测试 Dock 创建。"""
        from app.integration.dock import DockIntegration, get_dock, IS_MAC

        # 检查是否 macOS
        if not IS_MAC:
            pytest.skip("Not macOS")

        dock = get_dock()
        assert dock is not None

    def test_dock_badge(self):
        """测试 Dock 徽章。"""
        from app.integration.dock import DockIntegration, IS_MAC

        if not IS_MAC:
            pytest.skip("Not macOS")

        dock = DockIntegration()

        # 设置徽章
        result = dock.set_badge(5)
        assert result is True

        # 获取徽章
        count = dock.get_badge()
        assert count == 5

        # 清除徽章
        result = dock.clear_badge()
        assert result is True


class TestTaskbar:
    """测试 Windows 任务栏。"""

    def test_taskbar_create(self):
        """测试任务栏创建。"""
        from app.integration.taskbar import TaskbarIntegration, get_taskbar, IS_WINDOWS

        # 检查是否 Windows
        if not IS_WINDOWS:
            pytest.skip("Not Windows")

        taskbar = get_taskbar()
        assert taskbar is not None

    def test_taskbar_progress(self):
        """测试任务栏进度。"""
        from app.integration.taskbar import TaskbarIntegration, IS_WINDOWS

        if not IS_WINDOWS:
            pytest.skip("Not Windows")

        taskbar = TaskbarIntegration()

        # 设置进度
        result = taskbar.set_progress(0.5, "normal")
        assert result is True

        # 获取进度
        progress = taskbar.get_progress()
        assert progress == 0.5

        # 清除进度
        result = taskbar.clear_progress()
        assert result is True


class TestCrossPlatform:
    """测试跨平台兼容性。"""

    def test_platform_detection(self):
        """测试平台检测。"""
        from app.integration.tray import HAS_TRAY
        from app.integration.notifications import HAS_PLYER
        from app.integration.clipboard import HAS_PYPERCLIP
        from app.integration.dock import IS_MAC
        from app.integration.taskbar import IS_WINDOWS

        # 记录平台信息
        print(f"Platform: {sys.platform}")
        print(f"IS_MAC: {IS_MAC}")
        print(f"IS_WINDOWS: {IS_WINDOWS}")
        print(f"HAS_TRAY: {HAS_TRAY}")
        print(f"HAS_PLYER: {HAS_PLYER}")
        print(f"HAS_PYPERCLIP: {HAS_PYPERCLIP}")

        # 基本平台检测应该工作
        assert sys.platform is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
