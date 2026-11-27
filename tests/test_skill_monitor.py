"""Skill Monitor 测试用例。"""
import threading
import time
import pytest
from telemetry.skill_monitor import SkillMonitor, SkillCallRecord, get_skill_monitor


class TestSkillCallRecord:
    """SkillCallRecord 数据类测试。"""

    def test_record_creation(self):
        """测试记录创建。"""
        record = SkillCallRecord(
            skill_name="test_skill",
            timestamp=time.time(),
            latency_ms=100.0,
            success=True,
        )
        assert record.skill_name == "test_skill"
        assert record.latency_ms == 100.0
        assert record.success is True
        assert record.error is None


class TestSkillMonitor:
    """SkillMonitor 核心功能测试。"""

    def setup_method(self):
        """每个测试前创建新实例。"""
        self.monitor = SkillMonitor()

    def test_record_and_get_stats(self):
        """测试记录和获取统计。"""
        self.monitor.record("arxiv_search", 150.0, True)
        self.monitor.record("arxiv_search", 200.0, True)
        self.monitor.record("pdf_parser", 3000.0, False, "File not found")

        stats = self.monitor.get_stats("arxiv_search")
        assert stats["calls"] == 2
        assert stats["avg_ms"] == 175.0
        assert stats["success_rate"] == 1.0

        stats_parser = self.monitor.get_stats("pdf_parser")
        assert stats_parser["calls"] == 1
        assert stats_parser["success_rate"] == 0.0
        assert stats_parser["last_error"] == "File not found"

    def test_get_stats_nonexistent(self):
        """测试获取不存在的 skill 统计。"""
        stats = self.monitor.get_stats("nonexistent")
        assert stats["calls"] == 0
        assert stats["avg_ms"] == 0.0
        assert stats["success_rate"] == 0.0

    def test_get_top_skills(self):
        """测试获取最常调用的 skills。"""
        self.monitor.record("a", 100, True)
        self.monitor.record("a", 100, True)
        self.monitor.record("a", 100, True)
        self.monitor.record("b", 200, True)
        self.monitor.record("b", 200, True)
        self.monitor.record("c", 300, True)

        top = self.monitor.get_top_skills(2)
        assert len(top) == 2
        assert top[0]["name"] == "a"
        assert top[0]["calls"] == 3
        assert top[1]["name"] == "b"
        assert top[1]["calls"] == 2

    def test_get_slowest_skills(self):
        """测试获取最慢的 skills。"""
        self.monitor.record("fast", 10, True)
        self.monitor.record("medium", 100, True)
        self.monitor.record("slow", 1000, True)
        self.monitor.record("slowest", 2000, True)

        slowest = self.monitor.get_slowest_skills(2)
        assert len(slowest) == 2
        assert slowest[0]["name"] == "slowest"
        assert slowest[1]["name"] == "slow"

    def test_get_failure_rate(self):
        """测试失败率计算。"""
        self.monitor.record("a", 100, True)
        self.monitor.record("a", 100, True)
        self.monitor.record("b", 100, False, "error")

        failure_rate = self.monitor.get_failure_rate()
        assert failure_rate == pytest.approx(1/3, rel=0.01)  # 1/3 失败

    def test_get_failure_rate_empty(self):
        """测试空记录的失败率。"""
        failure_rate = self.monitor.get_failure_rate()
        assert failure_rate == 0.0

    def test_get_overview(self):
        """测试整体概览。"""
        self.monitor.record("a", 100, True)
        self.monitor.record("a", 200, True)
        self.monitor.record("b", 300, False, "error")

        overview = self.monitor.get_overview()
        assert overview["total_calls"] == 3
        assert overview["unique_skills"] == 2
        assert overview["failure_rate"] == pytest.approx(1/3, rel=0.01)
        assert overview["avg_latency_ms"] == 200.0

    def test_clear(self):
        """测试清空记录。"""
        self.monitor.record("a", 100, True)
        self.monitor.clear()

        stats = self.monitor.get_stats("a")
        assert stats["calls"] == 0


class TestSkillMonitorThreadSafety:
    """线程安全测试。"""

    def test_concurrent_record(self):
        """测试并发记录。"""
        monitor = SkillMonitor()
        errors = []

        def worker(skill_name: str, count: int):
            try:
                for i in range(count):
                    monitor.record(skill_name, 10.0, True)
                    time.sleep(0.001)
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=worker, args=(f"skill_{i}", 50))
            for i in range(5)
        ]

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        assert monitor.get_stats("skill_0")["calls"] == 50


class TestSkillMonitorIntegration:
    """集成测试（全局单例）。"""

    def test_global_singleton(self):
        """测试全局单例。"""
        m1 = get_skill_monitor()
        m2 = get_skill_monitor()
        assert m1 is m2

    def test_error_truncation(self):
        """测试错误信息截断。"""
        monitor = SkillMonitor()
        long_error = "x" * 500
        monitor.record("test", 100, False, long_error)

        stats = monitor.get_stats("test")
        assert stats["last_error"] is not None
        assert len(stats["last_error"]) <= 200
