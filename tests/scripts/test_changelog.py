#!/usr/bin/env python3
"""变更日志脚本测试。"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

import sys
# ⚠ 2026-10-22（清 F811）：下面原本还有第二份 `from pathlib import Path`
#   （与文件头的第 5 行**完全等价**的重复导入）⇒ 删掉，留头部那份。

SCRIPTS_DIR = Path(__file__).parent.parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import changelog


class TestChangelogCommitParsing:
    """测试 commit 解析。"""

    def test_classify_feat(self):
        """测试 feat 类型分类。"""
        assert changelog.classify_commit("feat: new feature") == "feat"
        assert changelog.classify_commit("feat(auth): login") == "feat"

    def test_classify_fix(self):
        """测试 fix 类型分类。"""
        assert changelog.classify_commit("fix: bug fix") == "fix"
        assert changelog.classify_commit("fix(api): error handling") == "fix"

    def test_classify_perf(self):
        """测试 perf 类型分类。"""
        assert changelog.classify_commit("perf: improve performance") == "perf"

    def test_classify_refactor(self):
        """测试 refactor 类型分类。"""
        assert changelog.classify_commit("refactor: simplify code") == "refactor"

    def test_classify_docs(self):
        """测试 docs 类型分类。"""
        assert changelog.classify_commit("docs: update readme") == "docs"

    def test_classify_other(self):
        """测试其他类型分类。"""
        assert changelog.classify_commit("random commit message") == "other"
        assert changelog.classify_commit("Update file.py") == "other"


class TestChangelogGrouping:
    """测试分组功能。"""

    def test_group_commits(self):
        """测试 commits 分组。"""
        commits = [
            {"sha": "abc123", "message": "feat: new feature", "author": "user", "date": "2024-01-01", "email": "a@b.com"},
            {"sha": "def456", "message": "fix: bug fix", "author": "user", "date": "2024-01-02", "email": "a@b.com"},
            {"sha": "ghi789", "message": "feat: another feature", "author": "user", "date": "2024-01-03", "email": "a@b.com"},
            {"sha": "jkl012", "message": "random commit", "author": "user", "date": "2024-01-04", "email": "a@b.com"},
        ]
        groups = changelog.group_commits(commits)

        assert "feat" in groups
        assert "fix" in groups
        assert "other" in groups
        assert len(groups["feat"]) == 2
        assert len(groups["fix"]) == 1
        assert len(groups["other"]) == 1


class TestChangelogFormatting:
    """测试格式化功能。"""

    def test_format_changelog(self):
        """测试 changelog 格式化。"""
        groups = {
            "feat": [
                {"sha": "abc123", "message": "feat: new feature", "author": "user", "date": "2024-01-01", "email": "a@b.com"},
            ],
            "fix": [
                {"sha": "def456", "message": "fix: bug fix", "author": "user", "date": "2024-01-02", "email": "a@b.com"},
            ],
        }

        result = changelog.format_changelog("v1.0.0", groups)

        assert "v1.0.0" in result
        assert "Features" in result
        assert "Bug Fixes" in result
        assert "feat: new feature" in result

    def test_section_order(self):
        """测试区块顺序。"""
        groups = {
            "fix": [{"sha": "a", "message": "fix: x", "author": "u", "date": "d", "email": "e"}],
            "feat": [{"sha": "b", "message": "feat: y", "author": "u", "date": "d", "email": "e"}],
            "perf": [{"sha": "c", "message": "perf: z", "author": "u", "date": "d", "email": "e"}],
        }

        result = changelog.format_changelog("v1.0.0", groups)

        # Features 应该在 Bug Fixes 之前
        feat_pos = result.find("## Features")
        fix_pos = result.find("## Bug Fixes")
        assert feat_pos < fix_pos


class TestChangelogGitIntegration:
    """测试 Git 集成。"""

    @patch("changelog.subprocess.run")
    def test_get_git_log(self, mock_run):
        """测试获取 git log。"""
        mock_run.return_value = MagicMock(
            stdout="abc123|feat: test|user|2024-01-01|user@example.com\n",
            returncode=0,
        )

        commits = changelog.get_git_log()
        assert len(commits) == 1
        assert commits[0]["sha"] == "abc123"
        assert commits[0]["message"] == "feat: test"

    @patch("changelog.subprocess.run")
    def test_get_git_log_with_since(self, mock_run):
        """测试带 since 参数获取 git log。"""
        mock_run.return_value = MagicMock(stdout="", returncode=0)

        changelog.get_git_log(since="v1.0.0")

        call_args = mock_run.call_args[0][0]
        assert "v1.0.0.." in call_args


class TestChangelogEdgeCases:
    """测试边界情况。"""

    def test_empty_groups(self):
        """测试空分组。"""
        result = changelog.format_changelog("v1.0.0", {})
        assert "v1.0.0" in result

    def test_all_commit_types(self):
        """测试所有 commit 类型。"""
        commits = []
        for commit_type in changelog.COMMIT_TYPES:
            commits.append({
                "sha": f"abc{commit_type[:2]}",
                "message": f"{commit_type}: test",
                "author": "user",
                "date": "2024-01-01",
                "email": "a@b.com",
            })

        groups = changelog.group_commits(commits)

        for commit_type in changelog.COMMIT_TYPES:
            assert commit_type in groups

    def test_with_since_until(self):
        """测试带 since/until 参数。"""
        groups = {"feat": [{"sha": "a", "message": "feat: x", "author": "u", "date": "d", "email": "e"}]}

        result = changelog.format_changelog("v1.0.0", groups, since="v0.9.0", until="v1.0.0")

        assert "since: v0.9.0" in result
        assert "until: v1.0.0" in result
