r"""Tests for code_reproduce skill — clone + env detection."""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from skills.research.code_reproduce import detect_env, clone_repo, run


# ─── Env Detection ──────────────────────────────────────────────────────────────


class TestDetectEnv:
    def test_conda_environment_yml(self, tmp_path):
        (tmp_path / "environment.yml").write_text("name: myenv\ndependencies:\n  - python>=3.8", encoding="utf-8")
        result = detect_env(tmp_path)
        assert result["kind"] == "conda"
        assert result["file"] == "environment.yml"
        assert "conda" in result["install_cmd"]

    def test_pip_requirements_txt(self, tmp_path):
        (tmp_path / "requirements.txt").write_text("torch>=2.0\nnumpy", encoding="utf-8")
        result = detect_env(tmp_path)
        assert result["kind"] == "pip"
        assert result["file"] == "requirements.txt"

    def test_pyproject_toml(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nrequires-python = ">=3.8"\n', encoding="utf-8"
        )
        result = detect_env(tmp_path)
        assert result["kind"] == "pip"
        assert result["file"] == "pyproject.toml"
        assert result["python_version"] == ">=3.8"  # quotes stripped

    def test_setup_py(self, tmp_path):
        (tmp_path / "setup.py").write_text("# minimal setup.py", encoding="utf-8")
        result = detect_env(tmp_path)
        assert result["kind"] == "pip"
        assert result["file"] == "setup.py"

    def test_priority_condensed_over_pip(self, tmp_path):
        """environment.yml should take precedence over requirements.txt."""
        (tmp_path / "environment.yml").write_text("name: env", encoding="utf-8")
        (tmp_path / "requirements.txt").write_text("torch", encoding="utf-8")
        result = detect_env(tmp_path)
        assert result["kind"] == "conda"

    def test_no_deps_returns_unknown(self, tmp_path):
        result = detect_env(tmp_path)
        assert result["kind"] == "unknown"
        assert "warning" in result


# ─── Clone Repo ────────────────────────────────────────────────────────────────


class TestCloneRepo:
    def test_missing_git_returns_error(self):
        with patch("skills.research.code_reproduce.shutil.which", return_value=False):
            result = clone_repo("https://github.com/test/repo", "./dest")
            assert "error" in result
            assert "git" in result["error"].lower()

    def test_existing_non_git_dir_is_not_used_as_requested_repo(self, tmp_path):
        target = tmp_path / "existing"
        target.mkdir()
        (target / "file.txt").write_text("content", encoding="utf-8")

        result = clone_repo("https://github.com/test/repo", str(target))
        assert result["cloned"] is False
        assert "error" in result and result["commit"] is None
        assert (target / "file.txt").read_text() == "content"

    def test_clone_url_passed_to_subprocess(self, tmp_path, monkeypatch):
        """Verify the git command is built correctly."""
        target = tmp_path / "dest"
        called_args = []

        def mock_run(cmd, **kwargs):
            called_args.extend(cmd)
            # Simulate success with minimal output
            proc = subprocess.CompletedProcess(cmd, 0, stdout="hash123\n", stderr="")
            return proc

        monkeypatch.setattr("skills.research.code_reproduce.subprocess.run", mock_run)
        result = clone_repo("https://github.com/test/repo", str(target))
        assert "clone" in called_args
        assert "https://github.com/test/repo" in called_args

    def test_timeout_returns_error(self, tmp_path, monkeypatch):
        def mock_run(*args, **kwargs):
            raise subprocess.TimeoutExpired("git", 300)

        monkeypatch.setattr("skills.research.code_reproduce.subprocess.run", mock_run)
        result = clone_repo("https://github.com/test/repo", str(tmp_path / "dest"))
        assert "error" in result
        assert "超时" in result["error"]


# ─── Run ──────────────────────────────────────────────────────────────────────


class TestRun:
    def test_prepare_requires_repo_url(self):
        result = run(action="prepare")
        assert "error" in result

    def test_unknown_action_returns_error(self):
        result = run(action="run")  # Only "prepare" is supported in v1.0.0
        assert "error" in result
        assert "action" in result["error"].lower()
