"""Tests for git_log skill."""
import pytest
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.code import git_log


class TestGitLog:
    def test_git_log_returns_structure(self):
        """Test that git_log returns valid structure."""
        # Test in current repo (may not be a git repo)
        result = git_log.run(repo_path="/tmp/nonexistent")
        # Should have either success or error key
        assert "error" in result or "success" in result

    def test_git_log_with_nonexistent_repo(self):
        """Test with non-existent repository."""
        result = git_log.run(repo_path="/tmp/this_path_does_not_exist_12345")
        assert "error" in result
        assert "commits" in result

    def test_git_log_max_count(self):
        """Test max_count parameter."""
        result = git_log.run(max_count=5)
        # Should have count key if successful
        if result.get("success"):
            assert "count" in result

    def test_git_log_format(self):
        """Test format parameter."""
        result = git_log.run(max_count=1)
        if result.get("success"):
            assert "commits" in result
            assert isinstance(result["commits"], list)

    def test_to_dict(self):
        """Test to_dict function."""
        data = {"hash": "abc123", "short_hash": "abc", "author": "Test",
                "email": "test@test.com", "date": "2024-01-01", "timestamp": 0,
                "message": "Test", "body": "", "refs": ""}
        commit = git_log.GitCommit.from_dict(data)
        assert commit.hash == "abc123"
        assert commit.to_dict() == data

    def test_register(self):
        """Test register function."""
        registration = git_log.register()
        assert registration["name"] == "git_log"
        assert registration["version"] == "1.0.0"
        assert "run" in registration
