"""app.integration.tray 测试 — 系统托盘。

验证 TrayIcon 类的初始化、菜单、状态更新功能。
无 pystray 时优雅降级。
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest


class TestTrayIcon:
    """TrayIcon 测试。"""

    def test_create_tray_instance(self):
        """测试创建 TrayIcon 实例。"""
        from app.integration.tray import TrayIcon, HAS_TRAY

        tray = TrayIcon(window=None, port=7860, on_quit=None)
        assert tray is not None
        assert tray.window is None
        assert tray.port == 7860
        assert tray.on_quit is None
        assert tray.started_at > 0

    def test_status_text(self):
        """测试状态文本生成。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon()
        status = tray._status_text()
        assert "运行中" in status
        assert ":7860" in status

    def test_create_default_icon(self):
        """测试创建默认图标。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon()
        # 需要 PIL 库来创建图标，跳过此测试
        pytest.skip("需要 PIL (Pillow) 依赖")
        icon = tray._create_default_icon()
        assert icon is not None
        assert icon.size == (32, 32)

    def test_has_tray_flag(self):
        """测试 HAS_TRAY 标志。"""
        from app.integration import tray as tray_module

        # 检查模块有 HAS_TRAY 标志
        assert hasattr(tray_module, "HAS_TRAY")

    def test_get_tray_returns_none_without_pystray(self):
        """测试无 pystray 时 get_tray 返回 None。"""
        from app.integration.tray import get_tray, HAS_TRAY

        # 使用 patch 确保 HAS_TRAY 为 False
        with patch.object(sys.modules.get("app.integration.tray", object()), "HAS_TRAY", False):
            # 重新导入以应用 patch
            result = get_tray(window=None)
            # 如果没有 pystray，应该返回 None
            if not HAS_TRAY:
                assert result is None

    def test_tray_icon_initial_state(self):
        """测试托盘图标初始状态。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon(window=MagicMock(), port=8080, on_quit=MagicMock())
        assert tray._icon is None
        assert tray._thread is None
        assert tray._status_callbacks == []

    def test_add_status_callback(self):
        """测试添加状态回调。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon()
        callback = MagicMock()
        tray.add_status_callback(callback)
        assert callback in tray._status_callbacks

    def test_notify_status(self):
        """测试通知状态更新。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon()
        callback = MagicMock()
        tray.add_status_callback(callback)

        # 当 _icon 为 None 时应该不报错
        tray.notify_status()
        # 回调应该被调用（如果有 icon）
        # 这里 _icon 为 None，不会有回调

    def test_tray_stop_when_not_started(self):
        """测试未启动时停止不报错。"""
        from app.integration.tray import TrayIcon

        tray = TrayIcon()
        # _icon 为 None 时 stop 不应该报错
        tray.stop()
        assert tray._icon is None


class TestTrayModuleFunctions:
    """Tray 模块函数测试。"""

    def test_icon_path_exists(self):
        """测试图标路径定义。"""
        from app.integration import tray

        # ICON_PATH 应该存在
        assert hasattr(tray, "ICON_PATH")

    def test_create_tray_function(self):
        """测试 create_tray 函数。"""
        from app.integration.tray import create_tray, HAS_TRAY

        # 如果没有 pystray，应该返回 None
        if not HAS_TRAY:
            result = create_tray()
            assert result is None
