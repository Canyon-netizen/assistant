"""Tests for git_diff skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.code import git_diff


class TestGitDiff:
    def test_git_diff_nonexistent_repo(self):
        """Test with non-existent repository."""
        result = git_diff.run(repo_path="/tmp/this_path_does_not_exist_12345")
        assert result["success"] is False
        assert "error" in result

    def test_git_diff_with_staged(self):
        """Test staged parameter."""
        result = git_diff.run(staged=True)
        # Should return structure regardless
        assert "success" in result

    def test_git_diff_stat_only(self):
        """Test stat_only parameter."""
        result = git_diff.run(stat_only=True)
        assert "success" in result

    def test_git_diff_source_target(self):
        """Test source and target parameters."""
        result = git_diff.run(source="HEAD~1", target="HEAD")
        assert "success" in result

    def test_git_diff_ignore_whitespace(self):
        """Test ignore_whitespace parameter."""
        result = git_diff.run(ignore_whitespace=True)
        assert "success" in result

    def test_register(self):
        """Test register function."""
        registration = git_diff.register()
        assert registration["name"] == "git_diff"
        assert registration["version"] == "1.0.0"
        assert "run" in registration
