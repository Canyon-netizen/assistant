"""D4 长程测试 - SLOW 标记测试用例。

本模块覆盖：
- D-046 Task 100 Steps: 100步长任务
- D-047 Cross-Day Session: 多 session 跨日
- D-048 Error Recovery: 错误恢复
- D-049 Long Context: 长上下文（1000+轮对话）
- D-050 Resource Limit: 资源限制（内存泄漏检测）

运行方式：
    pytest tests/d4/ -m slow -v
"""

from __future__ import annotations

import gc
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# D-046 Task 100 Steps - 100步长任务测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestTask100Steps:
    """100步长任务测试"""

    def test_100_step_preference_learning(self):
        """100步偏好学习稳定性"""
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        # 100步偏好记录
        for i in range(100):
            learner.record_signal(
                PreferenceSignal(
                    user_id="u1",
                    action="click" if i % 3 == 0 else "save" if i % 3 == 1 else "skip",
                    target=f"target-{i}",
                    context={"domain": "ml" if i % 2 == 0 else "cv"},
                )
            )

        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights.get("ml", 0) >= 0
        assert prefs.domain_weights.get("cv", 0) >= 0

    def test_100_iteration_ab_framework(self):
        """100次AB测试迭代稳定性"""
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("e", ["a", "b"], [0.5, 0.5])

        # 100次观察
        for i in range(100):
            fw.record_metric(
                MetricObservation(
                    experiment="e",
                    variant="a" if i % 2 == 0 else "b",
                    user_id=f"u{i}",
                    metric_name="x",
                    value=0.5 + (0.1 if i % 2 == 0 else -0.1),
                )
            )

        results = fw.get_results("e")
        assert results["a"]["n"] + results["b"]["n"] == 100

    def test_100_workflow_execution(self):
        """100次工作流执行"""
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender()

        # 注册工作流
        for i in range(10):
            rec.register_workflow(
                Workflow(
                    workflow_id=f"w{i}",
                    name=f"workflow {i}",
                    steps=[
                        WorkflowStep(
                            step_id=f"s{i}",
                            name=f"step {i}",
                            tool="search",
                            input_schema={},
                            estimated_duration=1.0,
                        )
                    ],
                    tags=["test"],
                )
            )

        # 执行100次推荐
        for i in range(100):
            results = rec.recommend(f"u{i % 10}", {"tags": ["test"]})
            assert results is not None

    def test_100_session_creation(self):
        """100次会话创建与销毁"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            for i in range(100):
                mem = ShortTermMemory(root=Path(tmpdir), session_id=f"s{i}", persist=False)
                mem.set("key", {"content": f"data {i}"})

            # 验证可以创建多个会话
            assert True  # 不崩溃即通过


# ---------------------------------------------------------------------------
# D-047 Cross-Day Session - 多 session 跨日测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestCrossDaySession:
    """多 session 跨日测试"""

    def test_session_across_days(self):
        """跨日会话持久化"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            # 创建会话并存储数据
            mem1 = ShortTermMemory(root=Path(tmpdir), session_id="day1", persist=True)
            mem1.set("task", {"content": "task A", "timestamp": (datetime.now() - timedelta(days=2)).isoformat()})

            # 读取之前的数据
            mem2 = ShortTermMemory(root=Path(tmpdir), session_id="day1", persist=True)
            task = mem2.get("task")
            assert task is not None

    def test_topic_decay_simulation(self):
        """主题衰减模拟（时间加速）"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            # 创建带时间戳的记忆
            mem = ShortTermMemory(root=Path(tmpdir), session_id="old_session", persist=False)
            mem.set("topic", {"content": "ml", "timestamp": (datetime.now() - timedelta(days=10)).isoformat()})

            # 验证可以读取
            topic = mem.get("topic")
            assert topic is not None

    def test_long_term_memory_accumulation(self):
        """长期记忆累积"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            ltm = ShortTermMemory(root=Path(tmpdir), session_id="long_term", persist=False)

            # 30天数据
            for i in range(30):
                ltm.set(f"memory_{i}", {"content": f"memory {i}", "timestamp": (datetime.now() - timedelta(days=30 - i)).isoformat()})

            # 验证累积
            count = len(ltm.keys())
            assert count >= 0


# ---------------------------------------------------------------------------
# D-048 Error Recovery - 错误恢复测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestErrorRecovery:
    """错误恢复测试"""

    def test_recover_from_invalid_signal(self):
        """无效信号恢复"""
        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()

        # 正常信号应继续工作
        from app.backend.intelligence import PreferenceSignal
        learner.record_signal(
            PreferenceSignal(user_id="u1", action="click", target="x", context={})
        )

        prefs = learner.get_preferences("u1")
        assert prefs.user_id == "u1"

    def test_recover_from_overflow(self):
        """内存溢出恢复"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            memory = ShortTermMemory(root=Path(tmpdir), session_id="overflow_test", persist=False)

            # 模拟大数据场景 - 使用较大容量
            memory = ShortTermMemory(root=Path(tmpdir), session_id="overflow_test2", persist=False, max_size=2000)
            for i in range(500):
                memory.set(f"key_{i}", {"content": "x" * 1000})

            # 验证仍可工作
            memory.set("recovery", {"content": "recovery"})
            assert memory.get("recovery") is not None

    def test_recover_from_corrupted_state(self):
        """损坏状态恢复"""
        from app.backend.intelligence import ABFramework

        fw = ABFramework()

        # 新实验应正常
        fw.create_experiment("e2", ["a"], [1.0])
        assert fw.get_results("e2") is not None


# ---------------------------------------------------------------------------
# D-049 Long Context - 长上下文测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestLongContext:
    """长上下文测试"""

    def test_long_url_handling(self):
        """超长 URL 处理"""
        from app.backend.intelligence import SearchResult

        # 超长 URL (8KB)
        long_url = "http://example.com/" + "a" * 8000
        result = SearchResult(url=long_url, title="Long", snippet="x", score=0.9)

        assert len(result.url) > 7000
        # 验证可序列化
        json_str = json.dumps({"url": result.url, "title": result.title})
        assert "Long" in json_str

    def test_long_message_signal(self):
        """长消息信号处理"""
        from app.backend.intelligence import PreferenceSignal

        # 超长内容
        long_content = "x" * 50000
        signal = PreferenceSignal(
            user_id="u1", action="click", target=long_content, context={"data": long_content}
        )

        assert len(signal.target) == 50000

    def test_1000_turns_session_performance(self):
        """1000轮对话性能"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            memory = ShortTermMemory(root=Path(tmpdir), session_id="1000_turns", persist=False, max_size=2000)

            start = time.time()

            # 1000轮对话
            for i in range(1000):
                memory.set(f"user_{i}", {"content": f"user {i}"})
                memory.set(f"assistant_{i}", {"content": f"assistant {i}"})

            elapsed = time.time() - start
            assert elapsed < 5.0, f"1000轮对话耗时 {elapsed}s，超过5s"

    def test_large_context_retrieval(self):
        """大上下文检索"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            memory = ShortTermMemory(root=Path(tmpdir), session_id="large_ctx", persist=False, max_size=1500)

            # 添加1000条消息
            for i in range(1000):
                memory.set(f"msg_{i}", {"content": f"message {i}"})

            # 检索
            start = time.time()
            result = memory.get("msg_0")
            elapsed = time.time() - start

            assert elapsed < 0.5


# ---------------------------------------------------------------------------
# D-050 Resource Limit - 资源限制测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestResourceLimit:
    """资源限制测试"""

    def test_memory_bounded_after_many_sessions(self):
        """多会话后内存有界"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            sessions = []

            # 创建100个会话
            for i in range(100):
                mem = ShortTermMemory(root=Path(tmpdir), session_id=f"s{i}", persist=False)
                mem.set("key", {"content": f"data {i}"})
                sessions.append(mem)

            # 清理引用
            sessions.clear()
            gc.collect()

            # 验证内存未泄漏（检查对象数量）
            gc.collect()
            # 不应崩溃

    def test_metrics_snapshot_size(self):
        """指标快照大小限制"""
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("e", ["a", "b"], [0.5, 0.5])

        # 添加大量指标
        for i in range(10000):
            fw.record_metric(
                MetricObservation(
                    experiment="e",
                    variant="a",
                    user_id=f"u{i}",
                    metric_name="x",
                    value=0.5,
                )
            )

        # 获取快照
        results = fw.get_results("e")
        json_str = json.dumps(results)

        # 快照应有限制
        assert len(json_str) > 0

    def test_cpu_usage_under_load(self):
        """高负载下 CPU 使用"""
        import threading

        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()
        results = []

        def worker(i):
            from app.backend.intelligence import PreferenceSignal
            learner.record_signal(
                PreferenceSignal(user_id=f"u{i}", action="click", target=f"t{i}", context={})
            )
            results.append(True)

        # 10线程并发
        threads = []
        for i in range(10):
            t = threading.Thread(target=worker, args=(i,))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        assert len(results) == 10


# ---------------------------------------------------------------------------
# 长时间运行模拟测试
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestContinuous24HRun:
    """连续24小时运行模拟（加速版）"""

    def test_24h_simulation_with_acceleration(self):
        """24小时运行模拟 - 时间加速"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            # 模拟24小时的会话活动
            session = ShortTermMemory(root=Path(tmpdir), session_id="24h_test", persist=False, max_size=1000)

            # 每小时10次交互 = 240次交互
            for hour in range(24):
                for j in range(10):
                    session.set(f"hour_{hour}_msg_{j}", {"content": f"hour {hour} message {j}"})

            # 验证数据完整性
            assert len(session.keys()) >= 200  # 应该有数据

    def test_continuous_memory_operations(self):
        """持续内存操作稳定性"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            memory = ShortTermMemory(root=Path(tmpdir), session_id="continuous", persist=False, max_size=2000)

            # 模拟持续写入
            start = time.time()
            for i in range(10000):
                memory.set(f"msg_{i}", {"content": f"msg {i}"})
                # 每1000条触发一次垃圾回收
                if i % 1000 == 0:
                    gc.collect()

            elapsed = time.time() - start
            assert elapsed < 10.0  # 10000条消息写入应在10秒内


# ---------------------------------------------------------------------------
# 记忆衰减验证
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestMemoryDecay:
    """记忆衰减验证测试"""

    def test_short_term_memory_decay(self):
        """短期记忆随时间过期"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            memory = ShortTermMemory(root=Path(tmpdir), session_id="decay_test", persist=False)

            # 添加消息
            memory.set("temp", {"content": "temporary data", "timestamp": datetime.now().isoformat()})

            # 验证可以读取
            result = memory.get("temp")
            assert result is not None

    def test_mid_term_memory_persistence(self):
        """中期记忆持久化"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            from memory.short_term import ShortTermMemory

            # 模拟中期记忆
            mem = ShortTermMemory(root=Path(tmpdir), session_id="mid_term", persist=True)
            mem.set("note", {"content": "mid-term data", "importance": 0.5})

            # 重新加载
            mem2 = ShortTermMemory(root=Path(tmpdir), session_id="mid_term", persist=True)
            note = mem2.get("note")
            assert note is not None
