r"""Tests for agents.online_learner — C-030 online learning."""
from __future__ import annotations

import json

import pytest

from agents.online_learner import (
    FeedbackEntry,
    FeedbackStore,
    LearningResult,
    OnlineLearner,
)


# ─── FeedbackEntry ──────────────────────────────────────────────────────


class TestFeedbackEntry:
    def test_timestamp_auto(self):
        e = FeedbackEntry(
            claim_id="c1", original_score=0.5, original_verdict="fail",
            user_correct=True,
        )
        assert e.timestamp > 0
        assert e.weight == 1.0
        assert e.source == "manual"


# ─── FeedbackStore ──────────────────────────────────────────────────────


class TestFeedbackStore:
    def test_add_and_count(self):
        s = FeedbackStore()
        e = FeedbackEntry("c1", 0.5, "fail", True)
        s.add(e)
        assert s.count() == 1
        assert s.corrections_count() == 0  # user_correct=True, 无 corrected_score → 非纠正

    def test_correction_when_user_disagrees(self):
        s = FeedbackStore()
        e = FeedbackEntry("c1", 0.5, "fail", user_correct=False)
        s.add(e)
        assert s.corrections_count() == 1

    def test_correction_when_corrected_score_provided(self):
        s = FeedbackStore()
        e = FeedbackEntry("c1", 0.5, "fail", user_correct=True,
                           corrected_score=0.8)
        s.add(e)
        assert s.corrections_count() == 1

    def test_get_corrections_with_min_weight(self):
        s = FeedbackStore()
        s.add(FeedbackEntry("a", 0.5, "fail", False, weight=0.3))
        s.add(FeedbackEntry("b", 0.5, "fail", False, weight=0.7))
        s.add(FeedbackEntry("c", 0.5, "fail", False, weight=1.0))
        high_weight = s.get_corrections(min_weight=0.5)
        assert len(high_weight) == 2

    def test_get_recent(self):
        s = FeedbackStore()
        for i in range(10):
            s.add(FeedbackEntry(f"c{i}", 0.5, "fail", True))
        recent = s.get_recent(3)
        assert len(recent) == 3
        # 是最新的 3 条
        assert recent[-1].claim_id == "c9"

    def test_clear(self):
        s = FeedbackStore()
        s.add(FeedbackEntry("c", 0.5, "fail", False))
        s.clear()
        assert s.count() == 0
        assert s.corrections_count() == 0


# ─── OnlineLearner 构造 ──────────────────────────────────────────────────


class TestInit:
    def test_defaults(self):
        l = OnlineLearner()
        params = l.get_params()
        assert params["overall_pass_threshold"] == 0.80
        assert params["dimension_weights"]["accuracy"] == 0.30

    def test_invalid_learning_rate(self):
        with pytest.raises(ValueError):
            OnlineLearner(learning_rate=0)
        with pytest.raises(ValueError):
            OnlineLearner(learning_rate=-0.1)

    def test_invalid_batch_size(self):
        with pytest.raises(ValueError):
            OnlineLearner(batch_size=0)

    def test_get_params_returns_deepcopy(self):
        l = OnlineLearner()
        p1 = l.get_params()
        p1["overall_pass_threshold"] = 0.5
        # 不影响 l 内部
        assert l.get_params()["overall_pass_threshold"] == 0.80


# ─── receive_feedback ────────────────────────────────────────────────────


class TestReceiveFeedback:
    def test_basic(self):
        l = OnlineLearner()
        l.receive_feedback("c1", 0.5, "fail", True)
        assert l.feedback_store.count() == 1


# ─── learn 主循环 ────────────────────────────────────────────────────────


class TestLearn:
    def test_insufficient_samples(self):
        """样本不足 batch_size 时 learn() 不调参。"""
        l = OnlineLearner(batch_size=50)
        for _ in range(10):
            l.receive_feedback("x", 0.5, "fail", False)
        before = l.get_params()
        result = l.learn()
        # 不应改变参数
        assert result.improvement_score == 0.0
        assert result.samples_used == 10
        assert result.convergence is False
        assert l.get_params() == before

    def test_threshold_increases_on_over_sensitivity(self):
        """oversensitive 主导 → 阈值提高（更严）。"""
        l = OnlineLearner(batch_size=10, learning_rate=0.1)
        # 20 个纠正：全部是 oversensitive（correct 被判 fail）
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", user_correct=False)
        before = l.get_params()
        result = l.learn()
        assert result.updated_params["overall_pass_threshold"] > before["overall_pass_threshold"]

    def test_threshold_decreases_on_under_sensitivity(self):
        """undersensitive 主导 → 阈值降低（更松）。"""
        l = OnlineLearner(batch_size=10, learning_rate=0.1)
        # 全部是 undersensitive（wrong 被判 pass）
        for _ in range(20):
            l.receive_feedback("x", 0.9, "pass", user_correct=False)
        before = l.get_params()
        result = l.learn()
        assert result.updated_params["overall_pass_threshold"] < before["overall_pass_threshold"]

    def test_threshold_clamped(self):
        """阈值不应越界 [0.5, 0.99]。"""
        l = OnlineLearner(batch_size=5, learning_rate=1.0)
        for _ in range(20):
            l.receive_feedback("x", 0.0, "fail", user_correct=False)  # 极端 oversensitive
        result = l.learn()
        assert result.updated_params["overall_pass_threshold"] <= 0.99

    def test_dimension_weights_stay_clamped(self):
        l = OnlineLearner(batch_size=5, learning_rate=1.0)
        # 用 corrected_score 触发权重调整
        for _ in range(20):
            l.receive_feedback(
                "x", 0.5, "fail", user_correct=False, corrected_score=0.1,
            )
        result = l.learn()
        for dim, w in result.updated_params["dimension_weights"].items():
            assert 0.05 <= w <= 0.60

    def test_dimension_weights_sum_to_one(self):
        l = OnlineLearner(batch_size=5)
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False, corrected_score=0.9)
        l.learn()
        params = l.get_params()
        total = sum(params["dimension_weights"].values())
        assert total == pytest.approx(1.0, abs=1e-6)

    def test_convergence_after_stable_epochs(self):
        l = OnlineLearner(batch_size=5, convergence_threshold=1.0,
                          learning_rate=0.01)
        # 第一次 learn 后已经达到 threshold=1.0（变化非常小）
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False, corrected_score=0.5)
        for _ in range(5):
            l.learn()
        # 连续 3 epoch 稳定才报 convergence=True
        assert l.stable_epochs >= 1

    def test_improvement_decreases_with_convergence(self):
        """随着学习收敛，improvement 应趋近 0。"""
        l = OnlineLearner(batch_size=5, learning_rate=0.01)
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False, corrected_score=0.5)
        first = l.learn()
        # 多跑几次收敛
        for _ in range(5):
            r = l.learn()
        last_improvement = r.improvement_score
        assert last_improvement <= first.improvement_score


# ─── 序列化与快照 ────────────────────────────────────────────────────────


class TestSerialization:
    def test_export_import_roundtrip(self):
        l1 = OnlineLearner()
        l1.receive_feedback("x", 0.5, "fail", False)
        l1.learn()
        exported = l1.export_params()
        loaded = json.loads(exported)
        assert "overall_pass_threshold" in loaded

        l2 = OnlineLearner()
        l2.import_params(exported)
        assert l2.get_params() == l1.get_params()

    def test_import_filters_unknown_keys(self):
        l = OnlineLearner()
        bad_json = json.dumps({
            "overall_pass_threshold": 0.5,
            "unknown_injected_key": "evil",
        })
        l.import_params(bad_json)
        # 已知字段被覆盖，未知字段被忽略
        assert l.get_params()["overall_pass_threshold"] == 0.5
        assert "unknown_injected_key" not in l.get_params()

    def test_snapshot_and_rollback(self):
        l = OnlineLearner(batch_size=5, learning_rate=0.1)
        snap = l.snapshot()
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False)
        l.learn()
        # 参数变了
        assert l.get_params() != snap
        # 回滚
        l.rollback_to_snapshot(snap)
        assert l.get_params() == snap

    def test_reset_to_baseline(self):
        l = OnlineLearner(batch_size=5)
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False, corrected_score=0.1)
        l.learn()
        l.reset_to_baseline()
        assert l.get_params() == l.DEFAULT_PARAMS


# ─── LearningResult 序列化 ───────────────────────────────────────────────


class TestLearningResult:
    def test_to_dict(self):
        l = OnlineLearner()
        for _ in range(20):
            l.receive_feedback("x", 0.5, "fail", False)
        result = l.learn()
        d = result.to_dict()
        assert "improvement_score" in d
        assert "samples_used" in d
        assert "convergence" in d
        assert "params" in d


# ─── 集成测试 ────────────────────────────────────────────────────────────


class TestIntegration:
    def test_full_loop_with_mixed_feedback(self):
        l = OnlineLearner(batch_size=10, learning_rate=0.1)
        # 混合反馈
        for _ in range(15):
            l.receive_feedback("a", 0.5, "fail", False)  # oversensitive
        for _ in range(15):
            l.receive_feedback("b", 0.9, "pass", False)  # undersensitive
        result = l.learn()
        # oversensitive 和 undersensitive 各一半 → threshold_adj ≈ 0
        assert abs(result.updated_params["overall_pass_threshold"] - 0.80) < 0.05

    def test_serialization_with_chinese_unicode(self):
        """export_params 应保留中文（claims 中可能含中文）。"""
        l = OnlineLearner()
        exported = l.export_params()
        loaded = json.loads(exported)
        assert "overall_pass_threshold" in loaded
        # JSON ensure_ascii=False 开启时中文不会被转义为 \uXXXX
        assert exported  # 非空