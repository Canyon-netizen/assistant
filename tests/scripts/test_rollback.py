#!/usr/bin/env python3
"""回滚脚本测试。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

import sys
# ⚠ 2026-10-22（清 F811）：下面原本还有第二份 `from pathlib import Path`
#   （与文件头的第 7 行**完全等价**的重复导入）⇒ 删掉，留头部那份。

SCRIPTS_DIR = Path(__file__).parent.parent.parent / "scripts" / "release"
sys.path.insert(0, str(SCRIPTS_DIR))

import rollback


class TestRollbackTagParsing:
    """测试 tag 解析。"""

    @patch("subprocess.run")
    def test_get_tags(self, mock_run):
        """测试获取 tags。"""
        mock_run.return_value = MagicMock(
            stdout="v2.0.0\nv1.5.0\nv1.0.0\n",
            returncode=0,
        )

        tags = rollback.get_tags()
        assert tags == ["v2.0.0", "v1.5.0", "v1.0.0"]

    @patch("subprocess.run")
    def test_get_tags_filters_non_v(self, mock_run):
        """测试过滤非 v 开头的 tag。"""
        mock_run.return_value = MagicMock(
            stdout="v2.0.0\nrelease-1.0\nv1.0.0\n",
            returncode=0,
        )

        tags = rollback.get_tags()
        assert tags == ["v2.0.0", "v1.0.0"]


class TestRollbackBackup:
    """测试备份功能。"""

    @patch("rollback.subprocess.run")
    def test_create_backup(self, mock_run, tmp_path, monkeypatch):
        """测试创建备份。"""
        monkeypatch.setattr(rollback, "BACKUP_DIR", tmp_path / "backups")

        # 模拟 git 命令 - 提供足够多的返回值
        mock_run.side_effect = [
            MagicMock(stdout="abc123def456\n", returncode=0),  # get_current_commit
            MagicMock(stdout="feat: test commit\n", returncode=0),  # get_commit_message
            MagicMock(stdout="abc123def456\n", returncode=0),  # get_current_commit
            MagicMock(stdout="feat: test commit\n", returncode=0),  # get_commit_message
        ]

        backup_path = rollback.create_backup()

        assert backup_path.exists()
        metadata = json.loads((backup_path / "metadata.json").read_text())
        assert "timestamp" in metadata
        assert metadata["commit"] == "abc123def456"


class TestRollbackRestore:
    """测试恢复功能。"""

    def test_list_backups_empty(self, tmp_path, monkeypatch, capsys):
        """测试列出空备份目录。"""
        monkeypatch.setattr(rollback, "BACKUP_DIR", tmp_path / "backups")
        rollback.list_backups()
        captured = capsys.readouterr()
        assert "No backups found" in captured.out

    def test_restore_from_backup_dry_run(self, tmp_path, monkeypatch, capsys):
        """测试从备份恢复（干跑）。"""
        backup_dir = tmp_path / "backups"
        backup_dir.mkdir(parents=True)
        backup_name = "backup_20240924_120000"
        backup_path = backup_dir / backup_name
        backup_path.mkdir(parents=True)

        metadata = {
            "timestamp": "20240924_120000",
            "commit": "abc123def456",
            "message": "test commit",
        }
        (backup_path / "metadata.json").write_text(json.dumps(metadata))

        monkeypatch.setattr(rollback, "BACKUP_DIR", backup_dir)

        result = rollback.restore_from_backup(backup_name, dry_run=True)
        assert result == 0
        captured = capsys.readouterr()
        assert "Dry Run Mode" in captured.out


class TestRollbackExecution:
    """测试回滚执行。"""

    @patch("rollback.subprocess.run")
    def test_rollback_to_tag_dry_run(self, mock_run, tmp_path, monkeypatch):
        """测试回滚到 tag（干跑）。"""
        monkeypatch.setattr(rollback, "ROOT", tmp_path)

        # 在 dry_run 模式下，不需要调用 subprocess
        result = rollback.rollback_to_tag("v1.0.0", dry_run=True)
        assert result == 0

    @patch("rollback.subprocess.run")
    def test_rollback_to_tag_real(self, mock_run, tmp_path, monkeypatch):
        """测试回滚到 tag（真实执行）。"""
        monkeypatch.setattr(rollback, "ROOT", tmp_path)

        # 模拟 get_current_commit 和 checkout
        mock_run.side_effect = [
            MagicMock(stdout="abc123\n", returncode=0),  # get_current_commit
            MagicMock(stdout="v1.0.0\n", returncode=0),  # git rev-parse
            MagicMock(stdout="", returncode=0),  # git checkout
        ]

        result = rollback.rollback_to_tag("v1.0.0", dry_run=False)
        assert result == 0

    @patch("rollback.subprocess.run")
    def test_rollback_to_commit(self, mock_run, tmp_path, monkeypatch):
        """测试回滚到 commit。"""
        monkeypatch.setattr(rollback, "ROOT", tmp_path)

        mock_run.side_effect = [
            MagicMock(stdout="abc123\n", returncode=0),  # get_current_commit
            MagicMock(stdout="", returncode=0),  # git checkout
        ]

        result = rollback.rollback_to_commit("abc123", dry_run=False)
        assert result == 0

    @patch("rollback.subprocess.run")
    def test_rollback_to_commit_dry_run(self, mock_run, tmp_path, monkeypatch):
        """测试回滚到 commit（干跑）。"""
        monkeypatch.setattr(rollback, "ROOT", tmp_path)

        mock_run.return_value = MagicMock(
            stdout="abc123\n",
            returncode=0,
        )

        result = rollback.rollback_to_commit("abc123def", dry_run=True)
        assert result == 0


class TestRollbackFailure:
    """测试失败场景。"""

    @patch("rollback.subprocess.run")
    def test_no_tags(self, mock_run, monkeypatch):
        """测试没有 tag 的情况。"""
        monkeypatch.setattr(rollback, "ROOT", Path("/tmp/nonexistent"))
        mock_run.return_value = MagicMock(stdout="", returncode=0)

        # 直接调用 get_tags 会返回空列表，触发错误
        tags = rollback.get_tags()
        assert tags == []

    @patch("rollback.subprocess.run")
    def test_checkout_failure(self, mock_run, tmp_path, monkeypatch):
        """测试 checkout 失败。"""
        monkeypatch.setattr(rollback, "ROOT", tmp_path)

        mock_run.side_effect = [
            MagicMock(stdout="abc123\n", returncode=0),  # get_current_commit
            MagicMock(stdout="v1.0.0\n", returncode=0),  # git rev-parse
            MagicMock(stdout="", returncode=1, stderr="error"),  # git checkout failed
        ]

        result = rollback.rollback_to_tag("v1.0.0", dry_run=False)
        assert result == 1
