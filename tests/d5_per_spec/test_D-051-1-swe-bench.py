"""D-051-1-swe-bench 实现 SWE-bench Test 的测试用例"""
from __future__ import annotations

import pytest
from benchmarks.harness.swe_bench_adapter import (
    SWETask,
    SWEBenchAdapter,
    SWEResult,
    create_mock_task,
)


class TestSWEAdapter:
    """SWE-bench 适配器测试。"""

    def test_swe_task_dataclass_serialization(self):
        """测试 SWETask 数据类序列化与反序列化。"""
        task = SWETask(
            instance_id="test_001",
            repo="example/repo",
            version="v1.0.0",
            problem_statement="Fix null pointer exception in data processor",
            hints_text="Check for None values",
            test_patch="--- a/src/processor.py\n+++ b/src/processor.py",
            repo_directory="/tmp/mock_repo",
        )

        # 测试 to_dict
        d = task.to_dict()
        assert d["instance_id"] == "test_001"
        assert d["repo"] == "example/repo"
        assert d["problem_statement"] == "Fix null pointer exception in data processor"

        # 测试 from_dict
        task2 = SWETask.from_dict(d)
        assert task2.instance_id == task.instance_id
        assert task2.repo == task.repo
        assert task2.problem_statement == task.problem_statement

    def test_swe_adapter_to_dict_from_dict(self):
        """测试 SWEBenchAdapter 的 to_dict/from_dict 功能。"""
        adapter = SWEBenchAdapter(sandbox_exec=True)

        # 直接测试 SWETask 的序列化
        task = create_mock_task()
        d = task.to_dict()
        assert "instance_id" in d
        assert "repo" in d

        # 反序列化
        task_restored = SWETask.from_dict(d)
        assert task_restored.instance_id == task.instance_id

    def test_swe_adapter_mock_run(self):
        """测试 mock 运行生成有效 patch。"""
        adapter = SWEBenchAdapter()
        task = create_mock_task()

        result = adapter.run(task)

        assert isinstance(result, SWEResult)
        assert result.instance_id == task.instance_id
        assert result.model_patch != ""
        assert "---" in result.model_patch
        assert "+++" in result.model_patch
        assert result.test_result.startswith("PASS")

    def test_swe_adapter_invalid_patch_graceful(self):
        """测试无效 patch 的防御性处理。"""
        adapter = SWEBenchAdapter()

        # 测试空 patch 格式
        task = SWETask(
            instance_id="test_invalid",
            repo="test/repo",
            version="v1.0",
            problem_statement="",  # 空问题描述
            hints_text="",
            test_patch="",
            repo_directory="/tmp",
        )

        result = adapter.run(task)

        assert result.resolved is False
        assert "empty" in result.test_result.lower() or "fail" in result.test_result.lower()

    def test_swe_adapter_empty_problem_graceful(self):
        """测试空问题描述的防御性处理。"""
        adapter = SWEBenchAdapter()

        # 完全空的问题
        task = SWETask(
            instance_id="test_empty",
            repo="test/repo",
            version="v1.0",
            problem_statement="   ",  # 空白字符
            hints_text="",
            test_patch="",
            repo_directory="/tmp",
        )

        result = adapter.run(task)

        assert result.model_patch == ""
        assert result.resolved is False
        assert "empty" in result.test_result.lower()

    def test_swe_adapter_dangerous_pattern_detection(self):
        """测试危险模式检测。"""
        adapter = SWEBenchAdapter()

        # 测试危险 patch
        task = SWETask(
            instance_id="test_danger",
            repo="test/repo",
            version="v1.0",
            problem_statement="rm -rf everything",
            hints_text="",
            test_patch="",
            repo_directory="/tmp",
        )

        # 手动调用 patch 生成
        patch = adapter._generate_mock_patch(task.problem_statement)
        result = adapter._validate_patch(patch, "")

        # 验证 patch 不包含危险命令
        assert "rm -rf" not in patch.lower()
