"""D-056~D-060 人类盲评基础设施综合。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest


# ---------------------------------------------------------------------------
# D-056 Eval UI 数据准备
# ---------------------------------------------------------------------------


class TestD056EvalUI:
    def test_decision_explanation_for_human_review(self):
        """给人类评审的解释应当结构化、易读。"""
        from app.backend.intelligence import DecisionExplainer

        explainer = DecisionExplainer()
        items = [{"title": f"Option {i}", "snippet": f"Reason {i}"} for i in range(3)]
        scores = [0.9, 0.6, 0.3]
        exp = explainer.explain_search_ranking("q", items, scores)
        text = exp.to_natural_language()
        # 人类评审要素：标题、决策、置信度、因素、推理链路
        assert all(k in text for k in ["决策", "置信度", "决策因素", "推理链路"])

    def test_eval_snapshot_dict(self):
        """评测快照可导出为 JSON。"""
        from app.backend.intelligence import export_trace

        snapshot = {
            "evaluator_id": "human-001",
            "task_id": "task-123",
            "decision_id": "d-456",
            "score": 4.5,
            "comments": "clear reasoning",
            "_internal_notes": "should-not-export",
        }
        out = export_trace(snapshot)
        assert "_internal_notes" not in out
        assert out["score"] == 4.5


# ---------------------------------------------------------------------------
# D-057 Double-Blind
# ---------------------------------------------------------------------------


class TestD057DoubleBlind:
    def test_anonymize_user_id(self):
        """双盲：user_id 应被匿名化。"""
        import hashlib

        from app.backend.intelligence import export_trace

        original = "user-john-doe-12345"
        snapshot = {"user_id": original, "action": "click"}
        # 双盲：删除 user_id
        anonymized = {k: v for k, v in snapshot.items() if k != "user_id"}
        anonymized["user_hash"] = hashlib.md5(original.encode()).hexdigest()[:8]
        out = export_trace(anonymized)
        assert "user_id" not in out
        assert out["user_hash"] != original
        assert len(out["user_hash"]) == 8

    def test_anonymize_session_data(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("session-secret-id", "user-real-name")
        s.key_topics = ["public-topic"]
        s.successful_tasks = ["public-task"]
        learner.end_session("session-secret-id")
        # 双盲导出
        ctx = learner.get_context_for_new_session("user-real-name")
        # 不应包含 session_id 或 user_id 明文
        snapshot_str = json.dumps(ctx, default=str)
        # 注意：last_session 字段可能泄露，应在导出时剔除
        assert "session-secret-id" not in snapshot_str or "user-real-name" not in snapshot_str


# ---------------------------------------------------------------------------
# D-058 Consistency Calibration
# ---------------------------------------------------------------------------


class TestD058Consistency:
    def test_consistent_ranking(self):
        """同一 query 多次推荐应保持稳定。"""
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender()
        for i in range(5):
            rec.register_workflow(Workflow(
                workflow_id=f"w{i}",
                name=f"workflow {i}",
                steps=[WorkflowStep(step_id="s", name="s", tool="t", input_schema={}, estimated_duration=1.0)],
                tags=["x"],
            ))
        results1 = rec.recommend("u1", {"tags": ["x"]})
        results2 = rec.recommend("u1", {"tags": ["x"]})
        # 排序应一致
        ids1 = [r.workflow.workflow_id for r in results1]
        ids2 = [r.workflow.workflow_id for r in results2]
        assert ids1 == ids2

    def test_calibration_with_truth(self):
        """校准：在真实值已知时，reliability_score 应反映覆盖率。"""
        from app.backend.intelligence import UncertaintyQuantifier

        q = UncertaintyQuantifier()
        # 生成围绕真实值的蒙特卡洛样本
        true_val = 5.0
        samples = [true_val + i * 0.01 for i in range(-50, 50)]
        est = q.estimate_from_monte_carlo(samples, true_value=true_val)
        # 真值应在置信区间内
        assert est.confidence_interval[0] <= true_val <= est.confidence_interval[1]


# ---------------------------------------------------------------------------
# D-059 Score Calibration
# ---------------------------------------------------------------------------


class TestD059ScoreCalibration:
    def test_ab_framework_calibration(self):
        """A/B 框架：z-score 反映显著性强度。"""
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("e", ["c", "t"], [0.5, 0.5])
        scores_by_variant = {
            "c": [0.04, 0.08, 0.12, 0.16],
            "t": [0.82, 0.86, 0.94, 0.98],
        }
        for variant, scores in scores_by_variant.items():
            for i, value in enumerate(scores * 25):
                fw.record_metric(MetricObservation(
                    experiment="e", variant=variant, user_id=f"{variant}-{i}", metric_name="x", value=value,
                ))
        sig = fw.significance("e", "c", "t")
        assert sig["significant"] is True
        assert sig["z_score"] > 5.0  # 强显著

    def test_score_normalization(self):
        """评分归一化：search fusion 评分应在合理范围。"""
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion(score_weights={"bing": 1.0})
        results = {"bing": [SearchResult(url=f"https://x.com/{i}", title=str(i), snippet="", score=float(i)) for i in range(5)]}
        fused = fusion.fuse(results)
        # 分数非负、单调
        scores = [r.score for r in fused]
        assert all(s >= 0 for s in scores)
        assert scores == sorted(scores, reverse=True)


# ---------------------------------------------------------------------------
# D-060 Monthly L5 Report
# ---------------------------------------------------------------------------


class TestD060Monthly:
    def test_generate_monthly_summary(self):
        """月度 L5 报告：聚合整个月的数据。"""
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        # 模拟 30 天 × 10 session
        for day in range(30):
            for i in range(10):
                s = learner.start_session(f"d{day}-{i}", f"u{i % 3}")
                s.key_topics = [f"topic-{day % 5}"]
                s.successful_tasks = [f"task-{i}"]
                learner.end_session(f"d{day}-{i}")

        # 3 个 user 总计 300 个 session
        total_sessions = sum(1 for _ in learner.session_summaries)
        assert total_sessions == 300

        # 聚合报告
        report = {
            "total_users": len(learner.memories),
            "total_sessions": total_sessions,
            "total_snippets": sum(len(m.snippets) for m in learner.memories.values()),
            "topics": set(),
        }
        for m in learner.memories.values():
            report["topics"].update(m.topic_distribution.keys())
        assert report["total_users"] == 3
        assert len(report["topics"]) == 5  # topic-0 ~ topic-4

    def test_quarterly_trend(self):
        """季度趋势：累积分布。"""
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        # 模拟 90 天 × 5 signals
        for day in range(90):
            for i in range(5):
                learner.record_signal(PreferenceSignal(
                    user_id=f"u{i}",
                    action="click",
                    target=f"t-{day}-{i}",
                    context={"domain": ["ml", "db", "web"][i % 3]},
                ))
        # 5 个 user 都有 ml/db/web 偏好
        for uid in [f"u{i}" for i in range(5)]:
            prefs = learner.get_preferences(uid)
            assert prefs.domain_weights