"""Tests for agents.advanced_intelligence — C10 高级智能 10 个模块。"""
from __future__ import annotations

import json
import os
import tempfile

import pytest

from agents.advanced_intelligence import (
    ABFramework,
    Action,
    AutoPromptGenerator,
    CrossSessionLearner,
    CausalReasoner,
    DecisionExplainer,
    Experiment,
    MetaLearner,
    PreferenceLearner,
    PromptTemplate,
    SearchResult,
    SearchSource,
    UncertaintyQuantifier,
    UncertaintyReport,
    WebSearchFusion,
    WorkflowRecommendation,
    WorkflowRecommender,
)


# ────────── C-091 WebSearchFusion ──────────


class TestWebSearchFusion:
    def test_add_source(self):
        fusion = WebSearchFusion()
        source = SearchSource(name="google", results=[])
        fusion.add_source(source)
        assert len(fusion._sources) == 1

    def test_add_source_empty_name_raises(self):
        fusion = WebSearchFusion()
        source = SearchSource(name="", results=[])
        with pytest.raises(ValueError):
            fusion.add_source(source)

    def test_dedup_by_url(self):
        fusion = WebSearchFusion()
        fusion.add_source(SearchSource(
            name="google",
            results=[
                SearchResult(title="A", url="http://a.com", score=0.9),
                SearchResult(title="B", url="http://b.com", score=0.8),
            ],
        ))
        fusion.add_source(SearchSource(
            name="bing",
            results=[
                SearchResult(title="A2", url="http://a.com", score=0.7),
            ],
        ))
        deduped = fusion.dedup_by_url()
        assert len(deduped) == 2
        assert deduped[0].score == 0.9  # keep higher score

    def test_dedup_by_title(self):
        fusion = WebSearchFusion()
        fusion.add_source(SearchSource(
            name="google",
            results=[
                SearchResult(title="Same Title", url="http://a.com", score=0.9),
            ],
        ))
        fusion.add_source(SearchSource(
            name="bing",
            results=[
                SearchResult(title="Same Title", url="http://b.com", score=0.7),
            ],
        ))
        deduped = fusion.dedup_by_title()
        assert len(deduped) == 1

    def test_score_fusion(self):
        fusion = WebSearchFusion()
        fusion.add_source(SearchSource(
            name="google",
            results=[
                SearchResult(title="X", url="http://x.com", score=0.9),
            ],
        ))
        fusion.add_source(SearchSource(
            name="bing",
            results=[
                SearchResult(title="X", url="http://x.com", score=0.7),
            ],
        ))
        fused = fusion.score_fusion(weights={"google": 0.6, "bing": 0.4})
        assert len(fused) == 1
        # (0.6*0.9 + 0.4*0.7) / 1.0 = 0.82
        assert fused[0].score == pytest.approx(0.82, abs=0.01)


# ────────── C-092 PreferenceLearner ──────────


class TestPreferenceLearner:
    def test_record_and_get(self):
        learner = PreferenceLearner()
        learner.record_preference("theme", "dark", weight=1.0)
        learner.record_preference("theme", "light", weight=0.5)
        assert learner.get_preference("theme") == "dark"

    def test_empty_key_raises(self):
        learner = PreferenceLearner()
        with pytest.raises(ValueError):
            learner.record_preference("", "value")

    def test_get_nonexistent(self):
        learner = PreferenceLearner()
        assert learner.get_preference("nonexistent") is None

    def test_persist_and_load(self):
        learner = PreferenceLearner()
        learner.record_preference("lang", "zh", weight=2.0)
        learner.record_preference("lang", "en", weight=1.0)

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".json") as f:
            path = f.name

        try:
            learner.persist(path)
            learner2 = PreferenceLearner()
            learner2.load(path)
            assert learner2.get_preference("lang") == "zh"
        finally:
            os.unlink(path)

    def test_weighted_voting(self):
        learner = PreferenceLearner()
        learner.record_preference("opt", "A", weight=1.0)
        learner.record_preference("opt", "A", weight=1.0)
        learner.record_preference("opt", "B", weight=1.0)
        assert learner.get_preference("opt") == "A"


# ────────── C-093 ABFramework ──────────


class TestABFramework:
    def test_create_experiment(self):
        framework = ABFramework()
        exp = Experiment(name="test", variants={"A": 0.5, "B": 0.5})
        framework.create_experiment(exp)
        assert "test" in framework._experiments

    def test_empty_name_raises(self):
        framework = ABFramework()
        exp = Experiment(name="", variants={"A": 1.0})
        with pytest.raises(ValueError):
            framework.create_experiment(exp)

    def test_no_variants_raises(self):
        framework = ABFramework()
        exp = Experiment(name="test", variants={})
        with pytest.raises(ValueError):
            framework.create_experiment(exp)

    def test_assign(self):
        framework = ABFramework()
        framework.create_experiment(Experiment(name="exp", variants={"A": 1.0, "B": 1.0}))
        variant = framework.assign("user-1", "exp")
        assert variant in ("A", "B")

    def test_record_outcome(self):
        framework = ABFramework()
        framework.create_experiment(Experiment(name="exp", variants={"A": 1.0}))
        framework.assign("user-1", "exp")
        framework.record_outcome("A", success=True, experiment_name="exp")
        stats = framework.get_stats("exp")
        assert stats["A"]["samples"] == 1

    def test_get_winner(self):
        framework = ABFramework()
        framework.create_experiment(Experiment(name="exp", variants={"A": 1.0, "B": 1.0}))
        # 记录 30+ 成功
        for _ in range(35):
            framework.record_outcome("A", success=True, experiment_name="exp")
        for _ in range(10):
            framework.record_outcome("B", success=False, experiment_name="exp")
        winner = framework.get_winner("exp", min_samples=30)
        assert winner == "A"


# ────────── C-094 DecisionExplainer ──────────


class TestDecisionExplainer:
    def test_explain_basic(self):
        explainer = DecisionExplainer()
        result = explainer.explain(
            decision="推荐 X",
            factors=["用户喜欢 A", "B 更流行"],
            weights=[0.7, 0.3],
        )
        assert "因" in result
        assert "推荐 X" in result

    def test_empty_decision_raises(self):
        explainer = DecisionExplainer()
        with pytest.raises(ValueError):
            explainer.explain("", ["factor"], [1.0])

    def test_mismatched_lengths_raises(self):
        explainer = DecisionExplainer()
        with pytest.raises(ValueError):
            explainer.explain("Z", ["X"], [0.5, 0.3])

    def test_explain_with_confidence(self):
        explainer = DecisionExplainer()
        result = explainer.explain_with_confidence(
            decision="Z",
            factors=["X", "Y"],
            weights=[0.8, 0.2],
        )
        assert "explanation" in result
        assert result["confidence"] > 0.5


# ────────── C-095 CausalReasoner ──────────


class TestCausalReasoner:
    def test_create_graph(self):
        reasoner = CausalReasoner()
        graph = reasoner.create_graph("test")
        assert "test" in reasoner._graphs

    def test_add_causal_relation(self):
        reasoner = CausalReasoner()
        reasoner.add_causal_relation("X", "Z", weight=0.8)
        assert "X" in reasoner._current_graph.nodes

    def test_identify_confounders(self):
        reasoner = CausalReasoner()
        reasoner.add_causal_relation("C", "X")
        reasoner.add_causal_relation("C", "Y")
        reasoner.add_causal_relation("X", "Z")
        reasoner.add_causal_relation("Y", "Z")
        confounders = reasoner.identify_confounders("X", "Y")
        assert "C" in confounders

    def test_estimate_effect(self):
        reasoner = CausalReasoner()
        data = [
            {"x": 1, "y": 1},
            {"x": 1, "y": 1},
            {"x": 0, "y": 0},
            {"x": 0, "y": 0},
        ]
        effect = reasoner.estimate_effect("x", "y", data)
        # x=1: y=1 比例 1.0, x=0: y=1 比例 0.0, effect = 1.0
        assert effect == pytest.approx(1.0, abs=0.01)

    def test_estimate_effect_empty_data(self):
        reasoner = CausalReasoner()
        effect = reasoner.estimate_effect("x", "y", [])
        assert effect == 0.0


# ────────── C-096 MetaLearner ──────────


class TestMetaLearner:
    def test_learn_and_recommend(self):
        meta = MetaLearner()
        meta.learn_from_task("task1", "cot", success=True)
        meta.learn_from_task("task1", "react", success=False)
        meta.learn_from_task("task1", "cot", success=True)
        strategy = meta.recommend_strategy("task1")
        assert strategy == "cot"

    def test_recommend_no_history(self):
        meta = MetaLearner()
        strategy = meta.recommend_strategy("nonexistent")
        assert strategy is None

    def test_get_strategy_stats(self):
        meta = MetaLearner()
        meta.learn_from_task("task1", "cot", success=True)
        meta.learn_from_task("task1", "cot", success=False)
        stats = meta.get_strategy_stats("task1")
        assert "cot" in stats
        assert stats["cot"]["attempts"] == 2


# ────────── C-097 UncertaintyQuantifier ──────────


class TestUncertaintyQuantifier:
    def test_compute_basic(self):
        quantifier = UncertaintyQuantifier()
        report = quantifier.compute([0.9, 0.8, 0.7, 0.85, 0.75])
        assert report.confidence_mean > 0.7
        assert report.variance > 0

    def test_compute_empty(self):
        quantifier = UncertaintyQuantifier()
        report = quantifier.compute([])
        assert report.variance == 0.0
        assert report.entropy == 0.0

    def test_compute_invalid_values(self):
        quantifier = UncertaintyQuantifier()
        report = quantifier.compute([1.5, -0.1, 0.8])  # 过滤无效
        assert report.confidence_mean == pytest.approx(0.8, abs=0.01)

    def test_is_uncertain(self):
        quantifier = UncertaintyQuantifier()
        report = UncertaintyReport(variance=0.5, entropy=3.0, calibration_error=0.5, confidence_mean=0.5, confidence_std=0.5)
        assert quantifier.is_uncertain(report, threshold=0.3) is True
        report2 = UncertaintyReport(variance=0.1, entropy=1.0, calibration_error=0.1, confidence_mean=0.8, confidence_std=0.1)
        assert quantifier.is_uncertain(report2, threshold=0.3) is False


# ────────── C-098 AutoPromptGenerator ──────────


class TestAutoPromptGenerator:
    def test_generate_qa(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("回答这个问题")
        assert "问答" in prompt or "回答" in prompt

    def test_generate_summary(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("总结这段文字")
        assert "总结" in prompt or "摘要" in prompt

    def test_generate_with_examples(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("summary", examples=[("input1", "output1")])
        assert "示例" in prompt

    def test_register_template(self):
        gen = AutoPromptGenerator()
        gen.register_template("custom", "Task: {task}", "custom task")
        prompt = gen.generate_with_placeholder("custom", {"task": "do something"})
        assert "do something" in prompt


# ────────── C-099 CrossSessionLearner ──────────


class TestCrossSessionLearner:
    def test_record(self):
        learner = CrossSessionLearner()
        learner.record("session-1", "search", "success")
        actions = learner.get_session_actions("session-1")
        assert len(actions) == 1
        assert actions[0].action_type == "search"

    def test_get_session_similar_actions(self):
        learner = CrossSessionLearner()
        learner.record("session-1", "search", "success")
        learner.record("session-1", "download", "success")
        learner.record("session-2", "search", "success")
        learner.record("session-2", "read", "success")
        similar = learner.get_session_similar_actions("session-1", k=2)
        assert len(similar) <= 2

    def test_get_action_frequency(self):
        learner = CrossSessionLearner()
        learner.record("s1", "a", "ok")
        learner.record("s2", "a", "ok")
        learner.record("s3", "b", "ok")
        freq = learner.get_action_frequency()
        assert freq["a"] == 2
        assert freq["b"] == 1

    def test_clear_session(self):
        learner = CrossSessionLearner()
        learner.record("s1", "x", "ok")
        learner.clear_session("s1")
        assert learner.get_session_actions("s1") == []

    def test_without_memory_store_unchanged(self):
        """无 memory_store 时行为不变。"""
        learner = CrossSessionLearner()
        assert learner._memory_store is None
        learner.record("s1", "search", "success")
        actions = learner.get_session_actions("s1")
        assert len(actions) == 1

    def test_with_memory_store_calls_add_short_term(self):
        """有 memory_store 时调 add_short_term 或 short.set。"""
        # 模拟 memory_store
        class MockMemoryStore:
            def __init__(self):
                self.add_short_term_called = False
                self.short_set_called = False
                self.data = None

            def add_short_term(self, data, tags=None):
                self.add_short_term_called = True
                self.data = data

            def short(self):
                class MockShort:
                    def set(self, key, value):
                        MockMemoryStore.short_set_called = True
                return MockShort()

        mock_store = MockMemoryStore()
        learner = CrossSessionLearner(memory_store=mock_store)
        learner.record("session-1", "search", "success")

        # 验证 add_short_term 被调用
        assert mock_store.add_short_term_called is True
        assert mock_store.data["action_type"] == "search"
        assert mock_store.data["session_id"] == "session-1"

    def test_get_session_similar_actions_uses_memory_search(self):
        """memory_store.search 返回时优先用其结果。"""
        # 模拟带 search 的 memory_store
        class MockMemoryStore:
            def search(self, query, top_k=5):
                # 返回模拟的搜索结果
                return [{
                    "layer": "short_term",
                    "key": "action:test:123",
                    "content": {
                        "session_id": "session-2",
                        "action_type": "search",
                        "outcome": "success",
                        "timestamp": 1234567890.0,
                        "metadata": {},
                    },
                    "updated_at": 1234567890.0,
                }]

        mock_store = MockMemoryStore()
        learner = CrossSessionLearner(memory_store=mock_store)
        # 当 memory store 有搜索结果时，应返回 Action 对象
        similar = learner.get_session_similar_actions("session-1", k=3)
        assert len(similar) == 1
        assert similar[0].action_type == "search"
        assert similar[0].session_id == "session-2"


# ────────── C-100 WorkflowRecommender ──────────


class TestWorkflowRecommender:
    def test_register_keyword(self):
        rec = WorkflowRecommender()
        rec.register_keyword("论文", "arxiv_search")
        rec.register_keyword("论文", "paper_review")
        assert "arxiv_search" in rec._keyword_workflow["论文"]

    def test_record_usage(self):
        rec = WorkflowRecommender()
        rec.record_usage("查找论文", "arxiv_search")
        assert rec._workflow_usage["arxiv_search"] == 1

    def test_recommend(self):
        rec = WorkflowRecommender()
        rec.register_keyword("论文", "arxiv_search")
        rec.record_usage("查找论文", "arxiv_search")
        recs = rec.recommend("查找最新论文", ["arxiv_search", "citation_network"])
        assert len(recs) >= 1
        assert recs[0].workflow_name == "arxiv_search"

    def test_recommend_empty_inputs(self):
        rec = WorkflowRecommender()
        recs = rec.recommend("", ["wf1"])
        assert recs == []

    def test_get_popular_workflows(self):
        rec = WorkflowRecommender()
        rec.record_usage("task1", "wf1")
        rec.record_usage("task2", "wf1")
        rec.record_usage("task3", "wf2")
        popular = rec.get_popular_workflows(2)
        assert popular[0][0] == "wf1"
        assert popular[0][1] == 2


class TestIntegrationSmoke:
    def test_full_workflow(self):
        """C-091~C-100 联合烟雾测试。"""
        # 1. WebSearchFusion
        fusion = WebSearchFusion()
        fusion.add_source(SearchSource(name="google", results=[
            SearchResult(title="AI", url="http://ai.com", score=0.9),
        ]))
        fused = fusion.score_fusion()
        assert len(fused) > 0

        # 2. PreferenceLearner
        learner = PreferenceLearner()
        learner.record_preference("mode", "fast")
        assert learner.get_preference("mode") == "fast"

        # 3. ABFramework
        ab = ABFramework()
        ab.create_experiment(Experiment(name="exp", variants={"A": 1.0}))
        variant = ab.assign("u1", "exp")
        assert variant == "A"

        # 4. DecisionExplainer
        explainer = DecisionExplainer()
        exp = explainer.explain("Z", ["X"], [1.0])
        assert "Z" in exp

        # 5. CausalReasoner
        reasoner = CausalReasoner()
        reasoner.add_causal_relation("A", "B")

        # 6. MetaLearner
        meta = MetaLearner()
        meta.learn_from_task("t", "s", True)

        # 7. UncertaintyQuantifier
        uq = UncertaintyQuantifier()
        report = uq.compute([0.8, 0.9])

        # 8. AutoPromptGenerator
        gen = AutoPromptGenerator()
        prompt = gen.generate("总结")

        # 9. CrossSessionLearner
        csl = CrossSessionLearner()
        csl.record("s1", "act", "ok")

        # 10. WorkflowRecommender
        wr = WorkflowRecommender()
        wr.register_keyword("test", "wf")
        recs = wr.recommend("test task", ["wf"])
        assert len(recs) >= 0
