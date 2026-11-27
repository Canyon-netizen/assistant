"""D-009-1-cross-platform-smoke 测试用例。

测试目标：项目里**真正按平台分支**的代码路径
- app/backend/installer.py::memory_model（macOS / arm64 / 非 Darwin 三条分支）
- app/backend/login_items.py::LoginItemsManager._get_app_path（frozen / 非 frozen）
- app/integration/clipboard.py 的降级路径（darwin / win / linux 三条命令）
- 路径与编码不变量

⚠⚠ **本文件绝不调用会写系统的接口**：
`LoginItemsManager.enable()` / `disable()` 会**真写** `~/Library/LaunchAgents/`
并调 `launchctl` ⇒ 在测试里调用等于**污染用户机器**（且沙箱里是 EPERM）。
⇒ 这里只测**只读**的那部分（`_get_app_path` / `get_status`）与**平台判定逻辑**。

⚠ 规格模板里的 `platform.system() in ["Darwin","Linux","Windows"]` 是**恒真断言**
（pytest 本身就跑在这三个平台之一）⇒ 不具备判别力，**不采用**。
"""
from __future__ import annotations

import platform
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


class TestMemoryModelPlatformBranches:
    """memory_model() 的平台分支（这是项目里最要紧的一处平台判定）。"""

    def test_non_darwin_is_discrete(self):
        """非 macOS ⇒ 一定是「分立显存」，不做任何探测。"""
        from app.backend.installer import memory_model

        with patch("platform.system", return_value="Linux"), \
             patch("platform.machine", return_value="x86_64"):
            assert memory_model() == "discrete"

    def test_darwin_arm64_is_unified(self):
        """macOS + arm64 ⇒ Apple Silicon ⇒ 统一内存（不用再跑 sysctl）。"""
        from app.backend.installer import memory_model

        with patch("platform.system", return_value="Darwin"), \
             patch("platform.machine", return_value="arm64"):
            assert memory_model() == "unified"

    def test_darwin_intel_with_apple_brand_is_unified(self):
        """macOS + Intel 但 sysctl 报 Apple 品牌 ⇒ 仍是统一内存。"""
        from app.backend.installer import memory_model

        class _R:
            stdout = "Apple M1 Pro"

        with patch("platform.system", return_value="Darwin"), \
             patch("platform.machine", return_value="x86_64"), \
             patch("subprocess.run", return_value=_R()):
            assert memory_model() == "unified"

    def test_darwin_unknown_brand_is_unknown(self):
        """macOS + Intel + sysctl 读不到 Apple ⇒ **unknown，不猜**。"""
        from app.backend.installer import memory_model

        class _R:
            stdout = "Intel(R) Core(TM) i9"

        with patch("platform.system", return_value="Darwin"), \
             patch("platform.machine", return_value="x86_64"), \
             patch("subprocess.run", return_value=_R()):
            assert memory_model() == "unknown"

    def test_sysctl_failure_is_unknown(self):
        """sysctl 抛异常 ⇒ unknown（不是 discrete）。"""
        from app.backend.installer import memory_model

        with patch("platform.system", return_value="Darwin"), \
             patch("platform.machine", return_value="x86_64"), \
             patch("subprocess.run", side_effect=OSError("no sysctl")):
            assert memory_model() == "unknown"

    def test_returns_one_of_three_known_values(self):
        """返回值只能是那三个之一（界面按这三种渲染）。"""
        from app.backend.installer import memory_model

        assert memory_model() in ("unified", "discrete", "unknown")


class TestLoginItemsPath:
    """LoginItemsManager 的**只读**部分（绝不调 enable/disable）。

    ⚠⚠ **`__init__` 有副作用**：它会 `mkdir -p
    ~/Library/Application Support/Assistant/` ⇒ 直接 new 就会**在用户家目录里建目录**。
    ⚗ 所以这里把两个**模块级常量**（`LOGIN_ITEMS_PLIST` / `LAUNCHAGENT_PLIST`）
    打到 tmp_path ⇒ 测试全程不碰用户家目录。
    """

    @pytest.fixture
    def patched_paths(self, tmp_path, monkeypatch):
        """把 login_items 的两个路径常量指到 tmp_path。"""
        import app.backend.login_items as li
        monkeypatch.setattr(li, "LOGIN_ITEMS_PLIST", tmp_path / "launch.json")
        monkeypatch.setattr(li, "LAUNCHAGENT_PLIST", tmp_path / "com.assistant.app.plist")
        return tmp_path

    def test_dev_app_path_points_at_repo(self, patched_paths):
        """非 frozen 时 app_path 指向仓库根（app/backend/../..）。"""
        from app.backend.login_items import LoginItemsManager

        with patch.object(sys, "frozen", False, create=True):
            mgr = LoginItemsManager()
        # ⚠⚠ 2026-10-23 更正：原来写的是 `parents[3]` ⇒ **错了一层**。
        #   本文件在 `<root>/tests/d1_per_spec/` ⇒ parents[0]=d1_per_spec ·
        #   parents[1]=tests · parents[2]=**仓库根** · parents[3]=仓库根的**上一级**。
        #   ⇒ 原来算出来的 expected 是 `/Users/zhourui/code`（仓库的父目录），
        #     而 `mgr.app_path` 是对的（仓库根）⇒ ⇒ 这条判据**长期红着**，
        #     而且红的理由是「产品把 app 装到了仓库外面」——**它指错了地方**。
        #   ⇒ 现在钉住 `parents[2]`，并用下面那条「能从本文件定位到仓库根」互相印证。
        expected = str(Path(__file__).resolve().parents[2])
        assert mgr.app_path == expected, (
            f"dev app_path should be repo root, got {mgr.app_path}"
        )

    def test_frozen_darwin_path_strips_three_levels(self, patched_paths):
        """frozen + macOS ⇒ executable 往上三层（.app 内部结构）。"""
        from app.backend.login_items import LoginItemsManager

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "platform", "darwin"), \
             patch.object(sys, "executable", "/Applications/A.app/Contents/MacOS/A"):
            mgr = LoginItemsManager()
        assert mgr.app_path == "/Applications/A.app", f"got {mgr.app_path}"

    def test_frozen_non_darwin_path_strips_one_level(self, patched_paths):
        """frozen + 非 macOS ⇒ 只剥一层（exe 与 app 同目录）。"""
        from app.backend.login_items import LoginItemsManager

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "platform", "win32"), \
             patch.object(sys, "executable", "/opt/assistant/assistant.exe"):
            mgr = LoginItemsManager()
        assert mgr.app_path == "/opt/assistant", f"got {mgr.app_path}"

    def test_get_status_shape(self, patched_paths):
        """get_status() 的键齐全（界面按这三个读）。"""
        from app.backend.login_items import LoginItemsManager

        mgr = LoginItemsManager()
        st = mgr.get_status()
        for key in ("enabled", "app_path", "launchagent_path"):
            assert key in st, f"get_status() should have '{key}', got {list(st)}"
        assert isinstance(st["enabled"], bool)

    def test_init_does_not_touch_home_dir(self, patched_paths):
        """⚠ 负控：__init__ **不**在真实家目录下建目录。

        ⚗ 这条钉的是「常量被 patch 住了」—— 若哪天有人把路径改成
        `Path.home() / ...` 内联（不再是模块级常量），patch 就失效，
        测试会**开始往用户家目录里建目录** ⇒ 本条当场红。
        """
        home_dir = Path.home() / "Library" / "Application Support" / "Assistant"
        existed_before = home_dir.exists()
        try:
            from app.backend.login_items import LoginItemsManager
            LoginItemsManager()
            assert home_dir.exists() == existed_before, (
                "LoginItemsManager.__init__ created a dir under the real home dir"
            )
        finally:
            if not existed_before and home_dir.exists():
                # 清理掉本测试意外建出来的目录（只删空的）
                try:
                    home_dir.rmdir()
                except OSError:
                    pass


class TestClipboardFallbackCommands:
    """剪贴板降级路径：三条平台各用不同命令。"""

    def _read_fallback(self, plat: str) -> str:
        """跑一次降级读，返回**实际调用的命令**（第一个 argv 元素）。"""
        from app.integration.clipboard import ClipboardManager
        mgr = ClipboardManager()   # __init__ 只设字段，无系统副作用
        with patch.object(sys, "platform", plat), \
             patch("subprocess.run") as run:
            run.return_value = type("R", (), {"stdout": "copied"})()
            mgr._read_fallback()
        return run.call_args[0][0][0] if run.call_args else ""

    def test_darwin_uses_pbpaste(self):
        """macOS ⇒ pbpaste。"""
        assert self._read_fallback("darwin") == "pbpaste"

    def test_windows_uses_powershell(self):
        """Windows ⇒ powershell Get-Clipboard。"""
        cmd = self._read_fallback("win32")
        assert "powershell" in cmd.lower(), f"got {cmd}"

    def test_linux_uses_xclip(self):
        """其它平台 ⇒ xclip。"""
        assert self._read_fallback("linux") == "xclip"


class TestPathAndEncodingInvariants:
    """跨平台的路径 / 编码不变量。"""

    def test_home_expansion_works(self):
        """Path.home() 在任何平台都能展开（不依赖平台专属 API）。"""
        home = Path.home()
        assert home.is_absolute(), f"home should be absolute, got {home}"
        assert home.name, "home should have a final path component"

    def test_utf8_roundtrip_with_cjk_and_emoji(self):
        """中英 + emoji 的 UTF-8 往返一致。"""
        s = "Hello 世界 🎉 مرحبا"
        assert s.encode("utf-8").decode("utf-8") == s

    def test_path_with_cjk_is_constructible(self):
        """含中文的路径可构造（Windows 下也不该在这里崩）。"""
        p = Path("/tmp/测试目录/文件.txt")
        assert p.name == "文件.txt"
        assert p.suffix == ".txt"

    def test_repo_root_resolvable_from_test_file(self):
        """从本测试文件能定位到仓库根（路径假设在所有平台一致）。

        ⚠⚠ 2026-10-23 更正：原来写的是 `parents[3]` ⇒ **错了一层**（同上）。
          本文件在 `<root>/tests/d1_per_spec/` ⇒ 仓库根是 `parents[2]`。
          ⇒ 原来这条判据永远指向仓库的**上一级**，而那里**没有** `app/backend`
            ⇒ ⇒ 这条判据**在任何机器上都不可能绿**，却一直挂在回归里当"已知红"。
          ⇒ 一条**恒红**的判据比没有判据更坏：它让人以为"这一层测过了"。
        """
        root = Path(__file__).resolve().parents[2]
        assert (root / "app" / "backend").is_dir(), f"repo root mislocated: {root}"

    def test_platform_system_is_known(self):
        """⚠ **这条是弱断言**（pytest 只跑在三个平台之一 ⇒ 恒真）。

        ⚠ 刻意保留**一条**而不是删掉：它给「上面那些分支测试在哪个平台上跑」
        一个可读的锚点 —— 但**判别力为零**，别把它算进覆盖率。
        ⚗ 真正有判别力的是上面那几条（把 platform 换成三种值分别验行为）。
        """
        assert platform.system() in ("Darwin", "Linux", "Windows")
