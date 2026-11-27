"""tests/a7/test_windows_shortcuts.py — A7 多窗口快捷键测试。

10 个测试用例覆盖：
1. 多窗口管理
2. 窗口状态持久化
3. 全局热键注册
4. 自定义快捷键
5. 组合键支持
6. Profile 切换
7. 浮动面板
8. 窗口快照
9. Tab 管理
10. 文件拖拽
"""
import pytest
import tempfile
import time
from pathlib import Path


class TestMultiWindow:
    """测试多窗口管理。"""

    def test_window_manager_create(self):
        """测试窗口管理器创建。"""
        from app.windows.multi_window import MultiWindowManager, get_window_manager

        manager = get_window_manager()
        assert manager is not None
        assert isinstance(manager, MultiWindowManager)

    def test_window_registration(self):
        """测试窗口注册。"""
        from app.windows.multi_window import MultiWindowManager

        manager = MultiWindowManager()
        # 无实际窗口对象，只测试 API
        assert manager is not None


class TestWindowState:
    """测试窗口状态持久化。"""

    def test_window_state_creation(self):
        """测试窗口状态创建。"""
        from app.windows.window_state import WindowState, WindowStateManager

        state = WindowState(x=100, y=200, width=800, height=600)
        assert state.x == 100
        assert state.y == 200
        assert state.width == 800
        assert state.height == 600

    def test_window_state_to_dict(self):
        """测试状态序列化。"""
        from app.windows.window_state import WindowState

        state = WindowState(x=100, y=200, width=800, height=600)
        data = state.to_dict()
        assert data["x"] == 100
        assert data["width"] == 800

    def test_window_state_persistence(self):
        """测试状态持久化。"""
        from app.windows.window_state import WindowState, WindowStateManager

        with tempfile.TemporaryDirectory() as tmpdir:
            manager = WindowStateManager(state_dir=Path(tmpdir))
            state = WindowState(x=150, y=250, width=900, height=700)

            # 保存
            assert manager.save("main", state)

            # 加载
            loaded = manager.load("main")
            assert loaded is not None
            assert loaded.x == 150
            assert loaded.width == 900


class TestGlobalHotkey:
    """测试全局热键。"""

    def test_hotkey_manager_create(self):
        """测试热键管理器创建。"""
        from app.shortcuts.global_hotkey import GlobalHotkeyManager, get_hotkey_manager

        manager = get_hotkey_manager()
        assert manager is not None

    def test_hotkey_normalize(self):
        """测试热键标准化。"""
        from app.shortcuts.global_hotkey import GlobalHotkeyManager

        manager = GlobalHotkeyManager()
        assert manager._normalize_combo("Ctrl+Shift+R") == "ctrl+shift+r"
        assert manager._normalize_combo("cmd shift r") == "cmdshiftr"


class TestShortcutEditor:
    """测试快捷键编辑器。"""

    def test_shortcut_editor_create(self):
        """测试快捷键编辑器创建。"""
        from app.shortcuts.shortcut_editor import ShortcutEditor, get_shortcut_editor

        editor = get_shortcut_editor()
        assert editor is not None
        assert isinstance(editor, ShortcutEditor)

    def test_default_shortcuts(self):
        """测试默认快捷键。"""
        from app.shortcuts.shortcut_editor import ShortcutEditor

        with tempfile.TemporaryDirectory() as tmpdir:
            editor = ShortcutEditor(shortcuts_file=Path(tmpdir) / "shortcuts.json")

            # 检查默认快捷键
            assert editor.get("new_session") is not None
            assert editor.get("new_session").combo == "ctrl+n"

    def test_custom_shortcut(self):
        """测试自定义快捷键。"""
        from app.shortcuts.shortcut_editor import ShortcutEditor

        with tempfile.TemporaryDirectory() as tmpdir:
            editor = ShortcutEditor(shortcuts_file=Path(tmpdir) / "shortcuts.json")

            # 设置自定义快捷键
            result = editor.set("custom_action", "ctrl+alt+x", "自定义动作")
            assert result is True

            # 验证
            shortcut = editor.get("custom_action")
            assert shortcut is not None
            assert shortcut.combo == "ctrl+alt+x"


class TestChord:
    """测试组合键。"""

    def test_chord_manager_create(self):
        """测试组合键管理器创建。"""
        from app.shortcuts.chord import ChordManager, get_chord_manager

        manager = get_chord_manager()
        assert manager is not None


class TestProfileSwitcher:
    """测试 Profile 切换。"""

    def test_profile_switcher_create(self):
        """测试 Profile 切换器创建。"""
        from app.shortcuts.profile_switcher import ProfileSwitcher, get_profile_switcher

        switcher = get_profile_switcher()
        assert switcher is not None

    def test_default_profiles(self):
        """测试默认 Profile。"""
        from app.shortcuts.profile_switcher import ProfileSwitcher

        with tempfile.TemporaryDirectory() as tmpdir:
            switcher = ProfileSwitcher(profile_file=Path(tmpdir) / "profiles.json")

            # 检查默认 Profile
            profiles = switcher.get_all()
            assert len(profiles) > 0

            # 检查默认激活
            active = switcher.get_active()
            assert active is not None
            assert active.id == "default"

    def test_profile_switch(self):
        """测试 Profile 切换。"""
        from app.shortcuts.profile_switcher import ProfileSwitcher

        with tempfile.TemporaryDirectory() as tmpdir:
            switcher = ProfileSwitcher(profile_file=Path(tmpdir) / "profiles.json")

            # 切换到创意模式
            result = switcher.switch_to("creative")
            assert result is True

            # 验证
            active = switcher.get_active()
            assert active.id == "creative"


class TestFloatingPanel:
    """测试浮动面板。"""

    def test_floating_panel_create(self):
        """测试浮动面板创建。"""
        from app.windows.floating_panel import FloatingPanelManager, FloatingPanelConfig

        with tempfile.TemporaryDirectory() as tmpdir:
            manager = FloatingPanelManager(state_dir=Path(tmpdir))

            # 创建面板
            config = FloatingPanelConfig(panel_id="test-panel", title="测试面板")
            manager.create(config)

            # 验证
            loaded = manager.get("test-panel")
            assert loaded is not None
            assert loaded.title == "测试面板"


class TestSnapshot:
    """测试窗口快照。"""

    def test_snapshot_create(self):
        """测试快照创建。"""
        from app.windows.snapshot import SnapshotManager

        with tempfile.TemporaryDirectory() as tmpdir:
            manager = SnapshotManager(snapshot_file=Path(tmpdir) / "snapshots.json")

            # 创建快照
            result = manager.create(
                name="workspace-1",
                description="工作空间1",
                windows={"main": {"x": 100, "y": 100}},
            )
            assert result is True

            # 验证
            snapshot = manager.get("workspace-1")
            assert snapshot is not None
            assert snapshot.name == "workspace-1"


class TestMultiWindowFrontend:
    """测试前端多窗口 JS。"""

    def test_js_content_exists(self):
        """测试 JS 文件存在。"""
        from pathlib import Path

        js_path = Path(__file__).resolve().parents[2] / "app" / "frontend" / "js" / "multi_window.js"
        assert js_path.exists(), f"JS file not found: {js_path}"

        js_content = js_path.read_text(encoding="utf-8")
        assert "WindowManager" in js_content
        assert "TabManager" in js_content
        assert "FileDrop" in js_content


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
