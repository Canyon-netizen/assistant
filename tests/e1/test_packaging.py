"""
E1 Mac Packaging Tests
验证打包配置文件的正确性
"""

import ast
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent.parent
PACKAGING_DIR = PROJECT_ROOT / "packaging" / "macos"


def _assert_valid_python(path: Path) -> None:
    """用 ast.parse 校验语法 —— 不落盘。

    之前这里用 `python -m py_compile`，而 py_compile 必须把 .pyc 写进
    ~/.cache/py_compile（或系统缓存目录）。受限环境 / 沙箱下那个目录不可写，
    于是抛出 PermissionError，测试报成 "Invalid Python syntax" ——
    实际语法完全正确，纯属误伤。
    检查语法根本不需要写文件，ast.parse 就够。
    """
    src = path.read_text(encoding="utf-8")
    try:
        ast.parse(src, filename=str(path))
    except SyntaxError as e:
        pytest.fail(f"{path} 语法错误 (line {e.lineno}): {e.msg}")


class TestPyInstallerSpec:
    """测试 PyInstaller 配置文件"""

    def test_spec_file_exists(self):
        """验证 spec 文件存在"""
        spec_path = PACKAGING_DIR / "pyinstaller.spec"
        assert spec_path.exists(), f"Spec file not found: {spec_path}"

    def test_spec_file_valid_python(self):
        """验证 spec 文件是合法的 Python 语法"""
        _assert_valid_python(PACKAGING_DIR / "pyinstaller.spec")

    def test_spec_uvicorn_hidden_imports_aligned(self):
        """验证 macOS spec 包含与 Windows/Linux 对齐的 uvicorn 协议隐藏导入"""
        src = (PACKAGING_DIR / "pyinstaller.spec").read_text(encoding="utf-8")
        for mod in (
            "uvicorn.protocols.http.auto",
            "uvicorn.protocols.http.h11_impl",
            "uvicorn.protocols.http.httptools_impl",
            "uvicorn.protocols.websockets.auto",
            "uvicorn.protocols.websockets.websockets_impl",
            "uvicorn.protocols.websockets.websockets_sansio_impl",
        ):
            assert f'"{mod}"' in src, f"macOS spec 缺少 uvicorn 隐藏导入: {mod}"


class TestInfoPlist:
    """测试 Info.plist 配置"""

    def test_infoplist_exists(self):
        """验证 Info.plist 存在"""
        plist_path = PACKAGING_DIR / "Info.plist"
        assert plist_path.exists(), f"Info.plist not found: {plist_path}"

    def test_infoplist_valid(self):
        """验证 Info.plist 是合法的 plist 格式"""
        plist_path = PACKAGING_DIR / "Info.plist"
        with open(plist_path, 'rb') as f:
            data = plistlib.load(f)
        assert isinstance(data, dict), "Info.plist should be a dictionary"
        assert "CFBundleIdentifier" in data, "Missing CFBundleIdentifier"
        assert "CFBundleName" in data, "Missing CFBundleName"
        assert "CFBundleVersion" in data, "Missing CFBundleVersion"


class TestInfoPlistReachesArtifact:
    """守住「项目的 Info.plist 真的进了产物」。

    背景：spec 曾把 **路径字符串** 传给 BUNDLE 的 `info_plist=`，而
    PyInstaller 6.22.3 的 BUNDLE.assemble() 是

        if isinstance(self.info_plist, dict) and self.info_plist:
            info_plist_dict.update(self.info_plist)

    isinstance 判假 ⇒ 整段 merge 静默跳过 ⇒ 产物退回 PyInstaller 的默认 9 键
    模板，项目 plist 的 11 个键全丢（含 NSPrincipalClass /
    NSAppTransportSecurity.NSAllowsLocalNetworking / LSMinimumSystemVersion），
    版本号退回 0.0.0。**构建全程零报错**，症状只有事后看产物才发现。

    所以这里断言的不是「文件在不在」（那条早就有了），而是**传进去的形态对不对**。
    """

    SPEC = PACKAGING_DIR / "pyinstaller.spec"

    @staticmethod
    def _resolve(tree, node, depth=0):
        """顺着模块级赋值把变量名解析回它的定义表达式。

        直接看实参的**节点类型**是问错了对象：`info_plist=INFO_PLIST_DATA`
        是个 Name，但它指向的是 dict，正是正确写法；真正要分清的是
        「这个变量被赋成了 os.path.join 出来的路径」还是「被赋成了解析好的 dict」。
        """
        if depth > 5:
            return node
        if not isinstance(node, ast.Name):
            return node
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == node.id for t in stmt.targets
            ):
                return TestInfoPlistReachesArtifact._resolve(tree, stmt.value, depth + 1)
        return node

    @staticmethod
    def _is_path_expr(node) -> bool:
        """这个表达式是不是「拼路径」或「路径三元兜底」。"""
        if isinstance(node, ast.IfExp):  # `X if os.path.exists(X) else None`
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "join":  # os.path.join(...)
                return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return True
        return False

    def test_spec_passes_dict_not_path(self):
        """info_plist= 必须收到已解析的 dict，而不是路径。"""
        src = self.SPEC.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(self.SPEC))

        # 找 BUNDLE(...) 调用，读出 info_plist= 的实参并解析回定义
        info_plist_arg = None
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "BUNDLE"
            ):
                for kw in node.keywords:
                    if kw.arg == "info_plist":
                        info_plist_arg = self._resolve(tree, kw.value)

        assert info_plist_arg is not None, (
            "BUNDLE() 调用里没有 info_plist= —— 项目的 Info.plist 不会进产物"
        )

        assert not self._is_path_expr(info_plist_arg), (
            "info_plist= 收到的是**路径**，不是 dict。"
            "PyInstaller 的 BUNDLE 只认 dict（isinstance(self.info_plist, dict)），"
            "传路径会被静默丢弃，产物退回默认 9 键模板、版本号变 0.0.0。"
            f" 实参解析后节点类型：{type(info_plist_arg).__name__}"
        )

    def test_spec_loads_plistlib(self):
        """spec 必须真的用 plistlib 解析，而不是只把路径留着。"""
        src = self.SPEC.read_text(encoding="utf-8")
        assert "import plistlib" in src, "spec 没 import plistlib"
        assert "plistlib.load" in src, (
            "spec 没有 plistlib.load —— 说明只是把路径传下去，没解析成 dict"
        )

    def test_spec_has_no_silent_infoplist_fallback(self):
        """Info.plist 缺失/损坏必须炸，不能静默跳过后产出一个坏壳。"""
        src = self.SPEC.read_text(encoding="utf-8")
        assert "info_plist=INFO_PLIST if os.path.exists" not in src, (
            "把 info_plist 的兜底写回「文件不存在就传 None」："
            "症状是构建成功但产物是 0.0.0 的空壳，没有任何报错指向真因"
        )
        assert "raise FileNotFoundError" in src, (
            "Info.plist 缺失时应当 raise，而不是继续构建"
        )


class TestEntitlements:
    """测试 entitlements 配置"""

    def test_entitlements_exists(self):
        """验证 entitlements.plist 存在"""
        ent_path = PACKAGING_DIR / "entitlements.plist"
        assert ent_path.exists(), f"Entitlements file not found: {ent_path}"

    def test_entitlements_valid(self):
        """验证 entitlements.plist 是合法的 plist 格式"""
        ent_path = PACKAGING_DIR / "entitlements.plist"
        with open(ent_path, 'rb') as f:
            data = plistlib.load(f)
        assert isinstance(data, dict), "Entitlements should be a dictionary"


class TestBuildScripts:
    """测试构建脚本"""

    def test_build_script_exists(self):
        """验证 build_app.sh 存在"""
        script_path = PACKAGING_DIR / "build_app.sh"
        assert script_path.exists(), f"Build script not found: {script_path}"

    def test_build_script_executable(self):
        """验证 build_app.sh 可执行或有有效语法"""
        script_path = PACKAGING_DIR / "build_app.sh"
        # 检查文件存在且语法正确（可执行权限可在构建时设置）
        assert script_path.exists(), "Build script should exist"
        # 用 bash -n 检查语法
        result = subprocess.run(["bash", "-n", str(script_path)], capture_output=True)
        assert result.returncode == 0, f"Build script has syntax error: {result.stderr.decode()}"

    def test_dmg_script_exists(self):
        """验证 dmg_build.sh 存在"""
        script_path = PACKAGING_DIR / "dmg_build.sh"
        assert script_path.exists(), f"DMG script not found: {script_path}"

    def test_dmg_script_executable(self):
        """验证 dmg_build.sh 可执行或有有效语法"""
        script_path = PACKAGING_DIR / "dmg_build.sh"
        assert script_path.exists(), "DMG script should exist"
        result = subprocess.run(["bash", "-n", str(script_path)], capture_output=True)
        assert result.returncode == 0, f"DMG script has syntax error: {result.stderr.decode()}"

    def test_notarize_script_exists(self):
        """验证 notarize.sh 存在"""
        script_path = PACKAGING_DIR / "notarize.sh"
        assert script_path.exists(), f"Notarize script not found: {script_path}"

    def test_notarize_script_syntax(self):
        """验证 bash 脚本语法"""
        script_path = PACKAGING_DIR / "notarize.sh"
        result = subprocess.run(
            ["bash", "-n", str(script_path)],
            capture_output=True,
            text=True
        )
        assert result.returncode == 0, f"Invalid bash syntax: {result.stderr}"


class TestMakefile:
    """测试 Makefile"""

    def test_makefile_exists(self):
        """验证 Makefile 存在"""
        makefile_path = PACKAGING_DIR / "Makefile"
        assert makefile_path.exists(), f"Makefile not found: {makefile_path}"

    def test_makefile_valid_syntax(self):
        """验证 Makefile 语法"""
        makefile_path = PACKAGING_DIR / "Makefile"
        result = subprocess.run(
            ["make", "-f", str(makefile_path), "-n"],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT)
        )
        # make -n 只检查语法，不实际执行
        # 可能会有一些变量未定义的警告，但不应该有严重错误
        assert "make: ***" not in result.stderr or "No targets" in result.stderr, \
            f"Makefile syntax error: {result.stderr}"


class TestAppcast:
    """测试 Sparkle appcast"""

    def test_appcast_exists(self):
        """验证 sparkle_appcast.xml 存在"""
        appcast_path = PACKAGING_DIR / "sparkle_appcast.xml"
        assert appcast_path.exists(), f"Appcast not found: {appcast_path}"

    def test_appcast_valid_xml(self):
        """验证 appcast 是合法的 XML"""
        appcast_path = PACKAGING_DIR / "sparkle_appcast.xml"
        with open(appcast_path, 'r', encoding='utf-8') as f:
            content = f.read()
        # 简单检查 XML 结构
        assert '<?xml version="1.0"' in content, "Missing XML declaration"
        assert "<rss" in content, "Missing RSS element"
        assert "<channel>" in content, "Missing channel element"


class TestLoginItems:
    """测试 Login Items 实现"""

    def test_login_items_module_exists(self):
        """验证 login_items.py 存在"""
        module_path = PROJECT_ROOT / "app" / "backend" / "login_items.py"
        assert module_path.exists(), f"Login items module not found: {module_path}"

    def test_login_items_valid_python(self):
        """验证 login_items.py 是合法的 Python"""
        _assert_valid_python(PROJECT_ROOT / "app" / "backend" / "login_items.py")


if __name__ == "__main__":
    # 运行测试
    sys.exit(pytest.main([__file__, "-v"]))
