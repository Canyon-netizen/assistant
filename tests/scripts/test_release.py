#!/usr/bin/env python3
"""发布脚本测试。"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

import sys
# ⚠ 2026-10-22（清 F811）：下面原本还有第二份 `from pathlib import Path`
#   （与文件头的第 5 行**完全等价**的重复导入）⇒ 删掉，留头部那份。

SCRIPTS_DIR = Path(__file__).parent.parent.parent / "scripts" / "release"
sys.path.insert(0, str(SCRIPTS_DIR))

import release


class TestSemanticVersion:
    """测试语义化版本。"""

    def test_parse_version(self):
        """测试版本解析。"""
        assert release.parse_version("v1.2.3") == (1, 2, 3)
        assert release.parse_version("1.2.3") == (1, 2, 3)
        assert release.parse_version("v0.0.1") == (0, 0, 1)
        assert release.parse_version("invalid") is None

    def test_format_version(self):
        """测试版本格式化。"""
        assert release.format_version((1, 2, 3)) == "v1.2.3"
        assert release.format_version((0, 0, 1)) == "v0.0.1"

    def test_bump_major(self):
        """测试 major 版本 bump。"""
        assert release.bump_version((1, 2, 3), "major") == (2, 0, 0)

    def test_bump_minor(self):
        """测试 minor 版本 bump。"""
        assert release.bump_version((1, 2, 3), "minor") == (1, 3, 0)

    def test_bump_patch(self):
        """测试 patch 版本 bump。"""
        assert release.bump_version((1, 2, 3), "patch") == (1, 2, 4)


class TestReleaseTag:
    """测试 tag 管理。"""

    @patch("release.subprocess.run")
    def test_get_tags(self, mock_run):
        """测试获取 tags。"""
        mock_run.return_value = MagicMock(
            stdout="v2.0.0\nv1.5.0\nv1.0.0\n",
            returncode=0,
        )

        tags = release.get_tags()
        assert tags == ["v2.0.0", "v1.5.0", "v1.0.0"]

    @patch("release.subprocess.run")
    def test_get_latest_tag(self, mock_run):
        """测试获取最新 tag。"""
        mock_run.return_value = MagicMock(
            stdout="v2.0.0\nv1.5.0\n",
            returncode=0,
        )

        latest = release.get_latest_tag()
        assert latest == "v2.0.0"

    @patch("release.subprocess.run")
    def test_get_latest_tag_empty(self, mock_run):
        """测试无 tag 情况。"""
        mock_run.return_value = MagicMock(stdout="", returncode=0)

        latest = release.get_latest_tag()
        assert latest is None


class TestReleaseTagCreation:
    """测试 tag 创建。"""

    @patch("release.subprocess.run")
    def test_create_tag_success(self, mock_run, tmp_path, monkeypatch):
        """测试成功创建 tag。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(returncode=0)

        result = release.create_tag("v1.0.0")
        assert result is True

    @patch("release.subprocess.run")
    def test_create_tag_failure(self, mock_run, tmp_path, monkeypatch):
        """测试创建 tag 失败。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(returncode=1, stderr="error")

        result = release.create_tag("v1.0.0")
        assert result is False


class TestReleaseBump:
    """测试版本 bump。"""

    @patch("release.subprocess.run")
    def test_bump_from_existing_tag(self, mock_run, tmp_path, monkeypatch, capsys):
        """测试从现有 tag bump。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        # 模拟 get_tags 返回现有 tag
        mock_run.return_value = MagicMock(stdout="v1.2.3\n", returncode=0)

        # 模拟 main 函数
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--bump", choices=["major", "minor", "patch"])
        parser.add_argument("--version")
        parser.add_argument("--tag")
        parser.add_argument("--dry-run")
        parser.add_argument("--workflow")
        parser.add_argument("--no-push")
        parser.add_argument("--notes")

        # 重新设置 args
        with patch("sys.argv", ["release.py", "--bump", "minor", "--dry-run"]):
            # 需要重新 import 以获取正确的 main
            import importlib
            importlib.reload(release)
            result = release.main()

        assert result == 0


class TestReleaseWorkflow:
    """测试 workflow 触发。"""

    @patch("release.subprocess.run")
    def test_trigger_workflow_success(self, mock_run, tmp_path, monkeypatch):
        """测试成功触发 workflow。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(returncode=0)

        result = release.trigger_workflow("release.yml")
        assert result is True

    @patch("release.subprocess.run")
    def test_trigger_workflow_failure(self, mock_run, tmp_path, monkeypatch):
        """测试触发 workflow 失败。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(returncode=1, stderr="error")

        result = release.trigger_workflow("release.yml")
        assert result is False


class TestReleaseNotes:
    """测试发布说明。"""

    @patch("release.subprocess.run")
    def test_release_notes_since(self, mock_run, tmp_path, monkeypatch):
        """测试生成发布说明。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(
            stdout="- feat: new feature (abc123)\n- fix: bug fix (def456)\n",
            returncode=0,
        )

        notes = release.release_notes("v1.0.0")
        assert "feat: new feature" in notes
        assert "abc123" in notes

    @patch("release.subprocess.run")
    def test_release_notes_default(self, mock_run, tmp_path, monkeypatch):
        """测试默认发布说明（最近10条）。"""
        monkeypatch.setattr(release, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(stdout="- commit 1\n- commit 2\n", returncode=0)

        notes = release.release_notes()
        assert "commit 1" in notes
