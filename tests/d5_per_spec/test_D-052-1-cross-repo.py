"""D-052-1-cross-repo 实现 Cross-Repo Modification Test 的测试用例"""
from __future__ import annotations

import pytest
from benchmarks.harness.cross_repo import (
    CrossRepoTask,
    CrossRepoBenchmark,
    CrossRepoResult,
    create_mock_task,
)


class TestCrossRepo:
    """跨仓库检索基准测试。"""

    def test_cross_repo_task_creation(self):
        """测试跨仓库任务创建和序列化。"""
        task = CrossRepoTask(
            task_id="cross_001",
            description="Add authentication to all services",
            target_repos=["repo1", "repo2", "repo3"],
            expected_changes={
                "repo1": "add auth decorator",
                "repo2": "add middleware",
            },
        )

        # 测试 to_dict
        d = task.to_dict()
        assert d["task_id"] == "cross_001"
        assert len(d["target_repos"]) == 3

        # 测试 from_dict
        task2 = CrossRepoTask.from_dict(d)
        assert task2.task_id == task.task_id
        assert task2.target_repos == task.target_repos

    def test_cross_repo_benchmark_mock_run(self):
        """测试 mock 运行生成有效的跨仓库修改。"""
        benchmark = CrossRepoBenchmark()
        task = create_mock_task()

        result = benchmark.run(task)

        assert isinstance(result, CrossRepoResult)
        assert result.task_id == task.task_id
        assert len(result.edited_files) >= 2
        assert result.score > 0
        assert result.patch_summary != ""

    def test_cross_repo_multi_repo_coverage(self):
        """测试多仓库覆盖率计算。"""
        benchmark = CrossRepoBenchmark()

        # 3 个仓库
        task = CrossRepoTask(
            task_id="multi_001",
            description="Multi repo test",
            target_repos=["repo1", "repo2", "repo3"],
        )

        result = benchmark.run(task)

        # 验证覆盖了多个仓库
        edited_repos = set(f.split("/")[0] for f in result.edited_files)
        assert len(edited_repos) >= 2

    def test_cross_repo_patch_summary_format(self):
        """测试 patch 摘要格式。"""
        benchmark = CrossRepoBenchmark()
        task = create_mock_task()

        result = benchmark.run(task)

        # 验证摘要格式
        assert "Modified" in result.patch_summary
        assert "files" in result.patch_summary
        assert "repos" in result.patch_summary

    def test_cross_repo_empty_description_graceful(self):
        """测试空描述的防御性处理。"""
        benchmark = CrossRepoBenchmark()

        task = CrossRepoTask(
            task_id="empty_001",
            description="",
            target_repos=["repo1"],
        )

        result = benchmark.run(task)

        assert result.score == 0.0
        assert "empty" in result.patch_summary.lower() or "skip" in result.patch_summary.lower()

    def test_cross_repo_no_target_repos_graceful(self):
        """测试无目标仓库的防御性处理。"""
        benchmark = CrossRepoBenchmark()

        task = CrossRepoTask(
            task_id="no_repo_001",
            description="Test without repos",
            target_repos=[],
        )

        result = benchmark.run(task)

        assert result.score == 0.0
        assert "no target repos" in result.patch_summary.lower() or "fail" in result.patch_summary.lower()
