"""E2E 旅程测试 - 编程场景。

测试场景：
- 启动应用
- 用户输入"git log 最近 5 条"
- 验证：git_log skill 被调用
- 用户输入"diff test.py"
- 验证：git_diff skill 被调用

说明：git_log / git_diff 属于 B2-B4 批 skill，入口是模块级
`run(repo_path=..., ...)`（走 subprocess 调真 git），并由 `registry.yaml`
驱动 `SkillRegistry` 加载。它们不是 `register(router)` 风格，因此
**不在** `SkillRouterRegistry` 里；分类用 `SkillRouterRegistry.category_for`。
本文件不再 patch `git_log.get_log` / `git_diff.get_diff`（这两个函数从来不存在），
改为在 tmp 里建一个真 git 仓库跑真 skill。

运行方式：
    pytest tests/e2e_journeys/test_coding_journey.py -v
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

# 与 skills/tests/test_smoke.py 一致：用绝对路径，避免依赖 pytest 的 cwd
SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


@pytest.fixture
def temp_root(tmp_path):
    """创建临时目录用于测试"""
    return tmp_path


def _git(repo, *args, date="2024-01-15T10:00:00+00:00"):
    """在 repo 里跑真 git，固定身份与时间保证结果可复现。"""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "John Doe",
        "GIT_AUTHOR_EMAIL": "john@example.com",
        "GIT_COMMITTER_NAME": "John Doe",
        "GIT_COMMITTER_EMAIL": "john@example.com",
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
    }
    return subprocess.run(
        ["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture
def git_repo(temp_root):
    """真 git 仓库：3 次提交 + 一处未提交改动（供 git diff 观察）"""
    repo = temp_root / "repo"
    repo.mkdir()

    _git(repo, "init", "-b", "main")

    (repo / "test.py").write_text('def hello():\n    print("Hello")\n', encoding="utf-8")
    _git(repo, "add", "test.py")
    _git(repo, "commit", "-m", "Add new feature", date="2024-01-15T10:00:00+00:00")

    (repo / "test.py").write_text(
        'def hello():\n    print("Hello, World!")\n    return True\n', encoding="utf-8"
    )
    _git(repo, "commit", "-am", "Fix bug in parser", date="2024-01-14T10:00:00+00:00")

    (repo / "notes.md").write_text("# notes\n", encoding="utf-8")
    _git(repo, "add", "notes.md")
    _git(repo, "commit", "-m", "Update documentation", date="2024-01-13T10:00:00+00:00")

    # 未提交的改动：工作区 vs HEAD
    (repo / "test.py").write_text(
        'def hello():\n    print("Hello, World!")\n    return True\n\n\ndef bye():\n    return 1\n',
        encoding="utf-8",
    )
    return repo


class TestCodingJourney:
    """编程场景测试"""

    @pytest.mark.e2e_journey
    def test_git_log_skill_invoked(self, temp_root, git_repo):
        """验证 git_log skill 被真实调用"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        assert "git_log" in {s.name for s in registry.list()}

        log = registry.call("git_log", repo_path=str(git_repo), max_count=5)

        assert log["success"] is True, log.get("error")
        assert log["count"] == 3
        assert len(log["commits"]) == 3
        # 默认按时间倒序：最新的是 "Update documentation"
        assert log["commits"][0]["message"] == "Update documentation"
        assert log["commits"][0]["author"] == "John Doe"
        assert log["repo_path"] == str(git_repo.resolve())

    @pytest.mark.e2e_journey
    def test_git_log_respects_max_count(self, temp_root, git_repo):
        """git log 的 max_count 真的生效（用户说"最近 2 条"）"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        log = registry.call("git_log", repo_path=str(git_repo), max_count=2)

        assert log["success"] is True, log.get("error")
        assert log["count"] == 2
        assert [c["message"] for c in log["commits"]] == [
            "Update documentation",
            "Fix bug in parser",
        ]

    @pytest.mark.e2e_journey
    def test_git_diff_skill_invoked(self, temp_root, git_repo):
        """验证 git_diff skill 被真实调用"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        assert "git_diff" in {s.name for s in registry.list()}

        result = registry.call("git_diff", repo_path=str(git_repo), file_filter="test.py")

        assert result["success"] is True, result.get("error")
        diff = result["diff"]
        assert diff is not None
        assert "diff --git" in diff
        assert "test.py" in diff
        assert "def bye():" in diff, "未提交的新函数应出现在 diff 里"

        # stats["files"] 由 diff 正文解析而来，带 file_filter 时依然准确
        stats = result["stats"]
        assert [f["path"] for f in stats["files"]] == ["test.py"]
        assert stats["files"][0]["status"] == "modified"
        assert stats["files"][0]["additions"] > 0

        # 不带 filter 时 files_changed/insertions/deletions 由 `git diff --stat` 填充。
        # （带 filter 时该子命令会退化成 `git diff -- test.py --stat`，把 --stat 当成
        #   pathspec，故那三个字段为 0 —— skill 的既有限制，此处不覆盖该组合。）
        unscoped = registry.call("git_diff", repo_path=str(git_repo))
        assert unscoped["success"] is True, unscoped.get("error")
        assert unscoped["stats"]["files_changed"] == 1
        assert unscoped["stats"]["insertions"] > 0
        assert unscoped["stats"]["deletions"] >= 0

    @pytest.mark.e2e_journey
    def test_coding_journey_full_flow(self, temp_root, git_repo):
        """完整编程旅程：git log → git diff"""
        from skills.registry import SkillRegistry
        from memory.short_term import ShortTermMemory

        session_id = "test_coding_session"
        registry = SkillRegistry.from_dir(SKILLS_DIR)

        memory = ShortTermMemory(root=temp_root, session_id=session_id, persist=False)

        # 1) 用户请求 git log
        log = registry.call("git_log", repo_path=str(git_repo), max_count=5)

        assert log["success"] is True, log.get("error")
        log_entries = log["commits"]
        assert len(log_entries) == 3

        # 2) 存储 log 结果
        memory.set("git_log", log_entries)

        # 3) 用户请求 git diff
        diff_output = registry.call("git_diff", repo_path=str(git_repo), file_filter="test.py")

        assert diff_output["success"] is True, diff_output.get("error")

        # 4) 存储 diff 结果
        memory.set("git_diff", diff_output["diff"])

        # 5) 验证
        saved_log = memory.get("git_log")
        assert len(saved_log) == 3
        assert saved_log[0]["message"] == "Update documentation"

        saved_diff = memory.get("git_diff")
        assert "diff --git" in saved_diff
        assert "test.py" in saved_diff

    @pytest.mark.e2e_journey
    def test_git_skills_category(self, temp_root):
        """验证 git 相关 skills 分类正确"""
        from skills.router_registry import SkillRouterRegistry

        registry = SkillRouterRegistry()
        registry.scan()

        # 验证 git_log 和 git_diff 属于 code 分类
        assert registry.category_for("git_log") == "code"
        assert registry.category_for("git_diff") == "code"

    @pytest.mark.e2e_journey
    def test_coding_skills_registered(self, temp_root):
        """验证所有编程相关 skills 已注册"""
        from skills.registry import SkillRegistry

        registry = SkillRegistry.from_dir(SKILLS_DIR)
        registered = {s.name for s in registry.list()}

        expected_skills = ["git_log", "git_diff", "regex_test", "json_format", "yaml_format"]
        for skill in expected_skills:
            assert skill in registered, f"{skill} should be registered"
