"""D-068-1-user-analytics 测试用例。

测试目标：
- app/backend/monitoring/monitoring.py 中的 UserAnalytics（用户行为事件聚合）
- telemetry/skill_monitor.py 中的 SkillMonitor（skill 调用统计）

⚠ **两个实现都测**：UserAnalytics 记的是**用户行为事件**（user_id + event_type），
SkillMonitor 记的是**skill 调用**（名称 + 延迟 + 成败）。
⚠ SkillMonitor 纯内存；telemetry/collector.py 与 telemetry/feedback.py 依赖文件系统，
不在本文件范围内。

依赖：模块不存在时整体跳过。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitoring.monitoring import UserAnalytics, UserEvent
from telemetry.skill_monitor import SkillMonitor, get_skill_monitor

_HAS_USER_ANALYTICS = True  # 保留标记：各用例里的 skip 分支读起来统一
_HAS_SKILL_MONITOR = True


class TestUserAnalytics:
    """UserAnalytics（用户行为事件聚合）测试套件。"""

    @pytest.fixture
    def analytics(self):
        if not _HAS_USER_ANALYTICS:
            pytest.skip("app.backend.monitoring.monitoring not available")
        return UserAnalytics()

    def test_track_records_event(self, analytics):
        """track() 记录一个事件，总数 +1。"""
        analytics.track("u1", "search", query="rag")

        assert analytics.total_events() == 1
        assert analytics.unique_users() == 1

    def test_track_stores_properties(self, analytics):
        """track() 的 kwargs 存进 UserEvent.properties。"""
        analytics.track("u1", "search", query="rag", results=5)

        history = analytics.user_history("u1")
        assert len(history) == 1
        ev = history[0]
        assert ev.user_id == "u1"
        assert ev.event_type == "search"
        assert ev.properties["query"] == "rag"
        assert ev.properties["results"] == 5

    def test_events_grouped_by_user(self, analytics):
        """事件按 user_id 分组。"""
        analytics.track("u1", "search")
        analytics.track("u2", "search")
        analytics.track("u1", "click")

        assert len(analytics.user_history("u1")) == 2
        assert len(analytics.user_history("u2")) == 1
        assert analytics.unique_users() == 2
        assert analytics.total_events() == 3

    def test_user_history_respects_limit(self, analytics):
        """user_history() 的 limit 生效（取最近 N 条）。"""
        for i in range(10):
            analytics.track("u1", "search", i=i)

        history = analytics.user_history("u1", limit=3)
        assert len(history) == 3
        # 取的是**最近**的
        assert [e.properties["i"] for e in history] == [7, 8, 9]

    def test_user_history_unknown_user(self, analytics):
        """未知 user_id 返回空列表。"""
        assert analytics.user_history("nobody") == []

    def test_top_events_by_frequency(self, analytics):
        """top_events() 按频次降序。"""
        analytics.track("u1", "search")
        analytics.track("u2", "search")
        analytics.track("u3", "click")

        top = analytics.top_events(2)
        assert top[0] == ("search", 2)
        assert top[1] == ("click", 1)

    def test_top_events_respects_n(self, analytics):
        """top_events() 的 n 生效。"""
        for t in ("a", "b", "c", "d"):
            analytics.track("u1", t)

        assert len(analytics.top_events(2)) == 2

    def test_empty_state(self, analytics):
        """空状态：总数 0、唯一用户 0、top_events 空。"""
        assert analytics.total_events() == 0
        assert analytics.unique_users() == 0
        assert analytics.top_events(5) == []


class TestSkillMonitor:
    """SkillMonitor（skill 调用统计）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_SKILL_MONITOR:
            pytest.skip("telemetry.skill_monitor not available")
        return SkillMonitor()

    def test_user_analytics_summary_returns_dict(self, monitor):
        """验证 SkillMonitor 提供统计摘要。"""
        monitor.record("arxiv_search", 1000, True)
        monitor.record("pdf_parser", 2000, False, "file not found")
        monitor.record("arxiv_search", 800, True)

        stats = monitor.get_stats("arxiv_search")

        assert isinstance(stats, dict), "get_stats should return a dict"
        assert "calls" in stats, "Stats should have 'calls'"
        assert "avg_ms" in stats, "Stats should have 'avg_ms'"
        assert "success_rate" in stats, "Stats should have 'success_rate'"

        assert stats["calls"] == 2, "arxiv_search should have 2 calls"
        assert stats["success_rate"] == 1.0, "arxiv_search should have 100% success rate"

    def test_user_analytics_top_skills(self, monitor):
        """验证获取最常用的 skills。"""
        for _ in range(5):
            monitor.record("arxiv_search", 1000, True)
        for _ in range(3):
            monitor.record("pdf_parser", 2000, True)
        for _ in range(2):
            monitor.record("github_search", 1500, True)

        top = monitor.get_top_skills(3)

        assert len(top) == 3
        assert top[0]["name"] == "arxiv_search"
        assert top[0]["calls"] == 5
        assert top[1]["name"] == "pdf_parser"
        assert top[2]["name"] == "github_search"

    def test_user_analytics_latency_distribution(self, monitor):
        """验证响应时间分布统计。"""
        monitor.record("test_skill", 100, True)
        monitor.record("test_skill", 200, True)
        monitor.record("test_skill", 300, True)

        stats = monitor.get_stats("test_skill")

        assert stats["avg_ms"] == 200.0, f"Expected avg_ms=200, got {stats['avg_ms']}"

    def test_user_analytics_failure_rate(self, monitor):
        """验证失败率统计。"""
        for i in range(10):
            success = i >= 3
            monitor.record("test_skill", 1000, success)

        assert monitor.get_failure_rate() == 0.3, "Failure rate should be 30%"

    def test_user_analytics_overview(self, monitor):
        """验证整体概览。"""
        monitor.record("skill_a", 100, True)
        monitor.record("skill_b", 200, False, "error")

        overview = monitor.get_overview()

        assert "total_calls" in overview
        assert "unique_skills" in overview
        assert "failure_rate" in overview
        assert "avg_latency_ms" in overview

        assert overview["total_calls"] == 2
        assert overview["unique_skills"] == 2

    def test_user_analytics_empty_state(self, monitor):
        """验证空状态时的行为。"""
        stats = monitor.get_stats("nonexistent")
        assert stats["calls"] == 0
        assert stats["avg_ms"] == 0.0
        assert stats["success_rate"] == 0.0

        top = monitor.get_top_skills(5)
        assert top == []
