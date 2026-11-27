"""Tests for agents.routing_extras — C4 补充模块 (C-032~C-040 剩余 9 个 spec)。"""
from __future__ import annotations

import pytest

from agents.routing_extras import (
    ContextAwareRouter,
    ContextSignal,
    ComposeResult,
    DependencyNode,
    DescriptionOptimizer,
    ExplainableRouter,
    FeedbackLearner,
    InputValidator,
    LLMRoutingDecision,
    MultiLLMRouter,
    MultiSkillComposer,
    RoutingExplanation,
    RoutingFeedback,
    RoutingStats,
    SkillCall,
    SkillDependencyGraph,
)


# ────────── C-032 Multi-Skill Compose ──────────


class TestMultiSkillComposer:
    def test_compose_serial(self):
        composer = MultiSkillComposer(registry=lambda name: lambda **kw: f"{name}-{kw['x']}")
        result = composer.compose_serial([
            SkillCall(skill="a", params={"x": 1}),
            SkillCall(skill="b", params={"x": 2}),
        ])
        assert result.results == {"a": "a-1", "b": "b-2"}

    def test_compose_serial_passes_context(self):
        composer = MultiSkillComposer(registry=lambda name: lambda **kw: kw.get("context"))
        result = composer.compose_serial([
            SkillCall(skill="a", params={}),
            SkillCall(skill="b", params={}),
        ])
        # b 应能看到 a 的输出
        assert result.results.get("b") is not None

    def test_compose_parallel(self):
        composer = MultiSkillComposer(registry=lambda name: lambda **kw: f"{name}-ok")
        result = composer.compose_parallel([
            SkillCall(skill="a"),
            SkillCall(skill="b"),
        ])
        assert result.results == {"a": "a-ok", "b": "b-ok"}

    def test_unknown_skill_recorded_as_failed(self):
        composer = MultiSkillComposer(registry=lambda name: None)
        result = composer.compose_serial([SkillCall(skill="unknown")])
        assert "unknown" in result.failed


# ────────── C-033 Dependency Graph ──────────


class TestSkillDependencyGraph:
    def test_no_cycle_simple(self):
        g = SkillDependencyGraph()
        g.add("a")
        g.add("b", depends_on=["a"])
        assert g.has_cycle() is False

    def test_detect_direct_cycle(self):
        g = SkillDependencyGraph()
        g.add("a", depends_on=["b"])
        g.add("b", depends_on=["a"])
        assert g.has_cycle() is True

    def test_detect_indirect_cycle(self):
        g = SkillDependencyGraph()
        g.add("a", depends_on=["b"])
        g.add("b", depends_on=["c"])
        g.add("c", depends_on=["a"])
        assert g.has_cycle() is True

    def test_topological_order(self):
        g = SkillDependencyGraph()
        g.add("a")
        g.add("b", depends_on=["a"])
        g.add("c", depends_on=["a", "b"])
        order = g.topological_order()
        assert order.index("a") < order.index("b") < order.index("c")

    def test_topological_order_with_cycle_raises(self):
        g = SkillDependencyGraph()
        g.add("a", depends_on=["b"])
        g.add("b", depends_on=["a"])
        with pytest.raises(ValueError):
            g.topological_order()


# ────────── C-034 Feedback Learning ──────────


class TestFeedbackLearner:
    def test_record_and_query(self):
        learner = FeedbackLearner()
        learner.record(RoutingFeedback(query="arxiv paper", chosen_skill="arxiv_search", success=True))
        learner.record(RoutingFeedback(query="github code", chosen_skill="github_search", success=True))
        assert learner.get_success_rate("paper", "arxiv_search") == 1.0

    def test_query_category(self):
        assert FeedbackLearner.query_category("arxiv paper") == "paper"
        assert FeedbackLearner.query_category("github code") == "code"
        assert FeedbackLearner.query_category("unknown") == "general"

    def test_best_skill_picks_highest_success_rate(self):
        learner = FeedbackLearner()
        # arxiv_search 5次成功
        for _ in range(5):
            learner.record(RoutingFeedback(query="arxiv x", chosen_skill="arxiv_search", success=True))
        # google_search 1次成功 1次失败
        learner.record(RoutingFeedback(query="arxiv y", chosen_skill="google_search", success=True))
        learner.record(RoutingFeedback(query="arxiv z", chosen_skill="google_search", success=False))
        assert learner.best_skill("arxiv q") == "arxiv_search"

    def test_best_skill_no_data(self):
        learner = FeedbackLearner()
        assert learner.best_skill("arxiv x") is None


# ────────── C-035 Description Optimizer ──────────


class TestDescriptionOptimizer:
    def test_extract_keywords(self):
        opt = DescriptionOptimizer()
        descs = {
            "arxiv": "search academic arxiv paper retrieval",
            "github": "search github repository code",
        }
        keywords = opt.extract_keywords(descs, top_k=3)
        assert "arxiv" in keywords["arxiv"]
        assert "github" in keywords["github"]


# ────────── C-036 Routing Explanation ──────────


class TestExplainableRouter:
    def test_basic_route(self):
        router = ExplainableRouter()
        exp = router.route([("arxiv_search", 0.8), ("github_search", 0.5)])
        assert exp.chosen == "arxiv_search"
        assert exp.confidence == 0.8

    def test_no_candidates(self):
        router = ExplainableRouter()
        exp = router.route([])
        assert exp.chosen == ""
        assert exp.reasoning

    def test_to_dict(self):
        router = ExplainableRouter()
        exp = router.route([("a", 0.5)])
        d = exp.to_dict()
        assert "chosen" in d
        assert "candidates" in d


# ────────── C-037 Multi-LLM Routing ──────────


class TestMultiLLMRouter:
    def test_default_routes_to_local(self):
        router = MultiLLMRouter()
        decision = router.route(task_type="general")
        assert decision.chosen_llm == "qwen-local"

    def test_creative_task_routes_to_remote(self):
        router = MultiLLMRouter()
        decision = router.route(task_type="creative")
        assert decision.chosen_llm == "gpt-4-turbo"

    def test_unknown_task_low_confidence(self):
        router = MultiLLMRouter()
        decision = router.route(task_type="unknown_task")
        assert decision.confidence < 0.5

    def test_custom_rules(self):
        router = MultiLLMRouter(rules={"my_task": "claude-3-opus"})
        decision = router.route(task_type="my_task")
        assert decision.chosen_llm == "claude-3-opus"


# ────────── C-038 Context-Aware ──────────


class TestContextAwareRouter:
    def test_preference_boost(self):
        router = ContextAwareRouter()
        signal = ContextSignal(preferences={"preferred_skill": "arxiv"})
        boosted = router.boost_score(0.5, signal, "arxiv")
        assert boosted == 0.7

    def test_history_boost(self):
        router = ContextAwareRouter()
        signal = ContextSignal(user_history=["arxiv", "arxiv", "arxiv"])
        boosted = router.boost_score(0.5, signal, "arxiv")
        assert boosted >= 0.65

    def test_no_boost_when_no_match(self):
        router = ContextAwareRouter()
        signal = ContextSignal()
        assert router.boost_score(0.5, signal, "arxiv") == 0.5

    def test_capped_at_1(self):
        router = ContextAwareRouter()
        signal = ContextSignal(
            preferences={"preferred_skill": "arxiv"},
            user_history=["arxiv"] * 10,
        )
        assert router.boost_score(0.9, signal, "arxiv") == 1.0


# ────────── C-039 Input Validation ──────────


class TestInputValidator:
    def test_valid_query(self):
        v = InputValidator()
        ok, reason = v.validate("什么是 RAG?")
        assert ok is True
        assert reason == "ok"

    def test_empty_query_rejected(self):
        v = InputValidator()
        ok, reason = v.validate("")
        assert ok is False
        assert reason == "empty"

    def test_too_long_rejected(self):
        v = InputValidator()
        ok, _ = v.validate("a" * 10001)
        assert ok is False

    def test_dangerous_pattern_rejected(self):
        v = InputValidator()
        ok, reason = v.validate("hello <script>")
        assert ok is False
        assert "dangerous" in reason

    def test_sanitize_removes_dangerous(self):
        v = InputValidator()
        clean = v.sanitize("hello <script>alert()</script> world")
        assert "<script>" not in clean

    def test_sanitize_normalizes_whitespace(self):
        v = InputValidator()
        clean = v.sanitize("hello    world   foo")
        assert clean == "hello world foo"


# ────────── C-040 Performance Stats ──────────


class TestRoutingStats:
    def test_record(self):
        s = RoutingStats()
        s.record("arxiv", 100)
        s.record("arxiv", 200)
        assert s.total_routes == 2
        assert s.avg_latency() == 150

    def test_per_skill_stats(self):
        s = RoutingStats()
        s.record("a", 100)
        s.record("a", 200)
        s.record("b", 50)
        per = s.per_skill_avg()
        assert per["a"] == 150
        assert per["b"] == 50

    def test_empty_stats(self):
        s = RoutingStats()
        assert s.avg_latency() == 0.0
        assert s.per_skill_avg() == {}


class TestIntegrationSmoke:
    def test_full_routing_pipeline(self):
        """C-032 + C-034 + C-036 + C-040 完整流程。"""
        # 1. 输入验证
        v = InputValidator()
        ok, _ = v.validate("arxiv paper search")
        assert ok

        # 2. 上下文感知路由
        router = ContextAwareRouter()
        signal = ContextSignal(preferences={"preferred_skill": "arxiv_search"})
        score = router.boost_score(0.7, signal, "arxiv_search")
        # boost: 0.7 + 0.2(pref) = 0.9,但浮点 → 0.8999...
        assert score >= 0.89

        # 3. 反馈学习
        learner = FeedbackLearner()
        for _ in range(3):
            learner.record(RoutingFeedback(query="arxiv x", chosen_skill="arxiv_search", success=True))
        assert learner.best_skill("arxiv q") == "arxiv_search"

        # 4. 性能统计
        stats = RoutingStats()
        stats.record("arxiv_search", 100)
        assert stats.avg_latency() == 100