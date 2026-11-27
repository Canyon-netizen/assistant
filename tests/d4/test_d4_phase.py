"""D-046~D-050 长程测试综合。"""

from __future__ import annotations

import gc
import time

import pytest


# ---------------------------------------------------------------------------
# D-046 Task 100 Steps
# ---------------------------------------------------------------------------


class TestD046LongTask:
    def test_100_step_preference_learning(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        for i in range(100):
            learner.record_signal(PreferenceSignal(
                user_id="u1",
                action="click" if i % 3 == 0 else "save" if i % 3 == 1 else "skip",
                target=f"target-{i}",
                context={"domain": "ml"},
            ))
        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights["ml"] > 0

    def test_100_iteration_stability(self):
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("e", ["a", "b"], [0.5, 0.5])
        # 100 次观察稳定
        for i in range(100):
            fw.record_metric(MetricObservation(experiment="e", variant="a" if i % 2 == 0 else "b", user_id=f"u{i}", metric_name="x", value=0.5))
        results = fw.get_results("e")
        assert results["a"]["n"] + results["b"]["n"] == 100


# ---------------------------------------------------------------------------
# D-047 Cross-Day Session
# ---------------------------------------------------------------------------


class TestD047CrossDay:
    def test_session_across_days(self):
        from datetime import datetime, timedelta

        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        # 第 1 天 session
        s1 = learner.start_session("day1", "u1")
        s1.start_time = datetime.now() - timedelta(days=2)
        s1.key_topics = ["ml"]
        s1.successful_tasks = ["task A"]
        s1.end_time = s1.start_time + timedelta(hours=1)
        learner._consolidate_to_memory(s1)

        # 第 3 天 session
        s2 = learner.start_session("day3", "u1")
        s2.key_topics = ["ml"]
        s2.successful_tasks = ["task B"]
        learner.end_session("day3")

        memory = learner.memories["u1"]
        # 跨日数据应保留
        assert len(memory.snippets) >= 1
        assert "task A" in [s.content for s in memory.snippets][0] or any("task A" in s.content for s in memory.snippets)

    def test_topic_decay_persists(self):
        from datetime import datetime, timedelta

        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.start_time = datetime.now() - timedelta(days=10)
        s.key_topics = ["ml"]
        s.successful_tasks = ["x"]
        s.end_time = datetime.now()
        learner._consolidate_to_memory(s)
        # 主题权重应该非零（即使跨日也保留）
        assert learner.memories["u1"].topic_distribution.get("ml", 0) > 0


# ---------------------------------------------------------------------------
# D-048 Error Recovery
# ---------------------------------------------------------------------------


class TestD048Recovery:
    def test_recover_from_invalid_signal(self):
        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()
        # 无效信号不应污染状态
        learner.record_signal(type("S", (), {"user_id": "u1", "action": "click", "target": "x", "context": {"domain": "ml"}, "value": 1.0})())
        prefs = learner.get_preferences("u1")
        assert prefs.user_id == "u1"
        # 后续正常信号应继续累加
        learner.record_signal(type("S", (), {"user_id": "u1", "action": "click", "target": "y", "context": {"domain": "ml"}, "value": 1.0})())
        assert prefs.domain_weights["ml"] >= 0.1

    def test_recover_from_overflow(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=10)
        for i in range(50):
            s = learner.start_session(f"s{i}", "u1")
            s.key_topics = ["ml"]
            s.successful_tasks = [f"task-{i}"]
            learner.end_session(f"s{i}")
        # 上限保护生效
        assert len(learner.memories["u1"].snippets) <= 10

    def test_recover_from_corrupted_state(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender()
        # 不存在的 workflow 不应抛
        rec.record_usage("u1", "non-existent", True)
        assert rec.workflows == {}


# ---------------------------------------------------------------------------
# D-049 Long Context
# ---------------------------------------------------------------------------


class TestD049LongContext:
    def test_long_url_handling(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        items = [SearchResult(url="https://x.com/" + "a" * 5000, title="A", snippet="s" * 1000, score=0.5)]
        fused = fusion.fuse({"bing": items})
        assert len(fused) == 1

    def test_long_message_signal(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        learner.record_signal(PreferenceSignal(
            user_id="u1", action="click", target="x",
            context={"domain": "ml", "response_length": 5000},
        ))
        prefs = learner.get_preferences("u1")
        # 长消息应被平均化
        assert 200 <= prefs.avg_response_length <= 1000


# ---------------------------------------------------------------------------
# D-050 Resource Limit
# ---------------------------------------------------------------------------


class TestD050ResourceLimit:
    def test_memory_bounded_after_many_sessions(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=20)
        for i in range(200):
            s = learner.start_session(f"s{i}", f"u{i % 5}")
            s.key_topics = ["ml"]
            s.successful_tasks = [f"task-{i}"]
            learner.end_session(f"s{i}")
        gc.collect()
        # 5 个 user，每个 snippets <= 20
        for uid in [f"u{i}" for i in range(5)]:
            assert len(learner.memories[uid].snippets) <= 20

    def test_metrics_snapshot_size(self):
        from app.backend.monitoring import PrometheusExporter

        exp = PrometheusExporter(namespace="test")
        for i in range(50):
            exp.counter_inc("requests_total", endpoint=f"/api/{i % 10}")
        out = exp.render()
        # 输出应远小于 100KB（防止爆内存）
        assert len(out) < 100_000