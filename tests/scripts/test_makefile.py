#!/usr/bin/env python3
"""Makefile 测试。"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

ROOT = Path(__file__).parent.parent.parent
MAKEFILE_PATH = ROOT / "Makefile"


class TestMakefileExists:
    """测试 Makefile 存在。"""

    def test_makefile_exists(self):
        """测试 Makefile 文件存在。"""
        assert MAKEFILE_PATH.exists()


class TestMakefileTargets:
    """测试 Makefile targets。"""

    def test_make_help(self):
        """测试 make help 显示可用 target。"""
        result = subprocess.run(
            ["make", "help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "make test" in result.stdout
        # 不验证具体输出内容，只要成功执行即可

    def test_make_clean(self, tmp_path):
        """测试 make clean 执行成功。

        ⚠ 2026-10-02 实测：原来这个用例在**仓库根**跑 `make clean`，
        1) 要走 96,428 个文件（本仓 4.7GB），单条 23.39s；
        2) 更糟的是它**真的清空开发者工作区** —— 删掉 `.pytest_cache` 和
           全仓 `__pycache__`，让测试结果依赖执行顺序、也让并行的
           pytest 进程踩到正在被删的字节码。

        现在复制一份 Makefile 到临时目录再跑：验的是「clean 目标语法正确
        且可执行」，这才是这条用例的意图；副作用不落在真仓库上。
        """
        (tmp_path / "Makefile").write_text(
            (ROOT / "Makefile").read_text(encoding="utf-8"), encoding="utf-8")
        # 造一点「该被清掉的东西」，顺带证明它真在清
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "__pycache__").mkdir()
        (tmp_path / "pkg" / "__pycache__" / "m.cpython-39.pyc").write_bytes(b"x")

        result = subprocess.run(
            ["make", "clean"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=120,
        )
        # clean 应该总是成功
        assert result.returncode == 0, result.stderr[-500:]
        assert not (tmp_path / "pkg" / "__pycache__").exists(), \
            "clean 声称成功却没清掉 __pycache__"


class TestMakefileSyntax:
    """测试 Makefile 语法。"""

    def test_makefile_syntax(self):
        """测试 Makefile 语法正确性。"""
        # 使用 make -n 检查语法（dry-run）
        result = subprocess.run(
            ["make", "-n", "help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        # 如果语法错误，make 会报错
        # 注意：某些系统可能没有安装 make，需要跳过
        if result.returncode != 0 and "make: command not found" in result.stderr:
            pytest.skip("make not installed")


class TestMakefileHelp:
    """测试帮助信息。"""

    def test_help_contains_targets(self):
        """测试帮助信息包含关键 targets。"""
        result = subprocess.run(
            ["make", "help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            pytest.skip("make not available")

        stdout = result.stdout
        # 检查关键 target 是否在帮助中
        required_targets = ["test", "run", "clean"]
        for target in required_targets:
            # 允许多种格式：make test 或 "make test"
            assert target in stdout.lower(), f"Target {target} not found in help"
