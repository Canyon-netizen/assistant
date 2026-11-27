"""Tests for skills.router_extensions — C4 技能路由 8 个模块。"""
from __future__ import annotations

import pytest
from skills.router_extensions import (
    CircularDependencyError,
    ContextAwareRouter,
    DescriptionOptimizer,
    InputValidator,
    LLMRouterVote,
    MultiLLMRouter,
    RouterStrategy,
    RoutingExplainer,
    RoutingFeedbackLearner,
    RoutingStats,
    SkillDependencyGraph,
    ValidationLevel,
    ValidationResult,
)


# ─── C4-01 SkillDependencyGraph ────────────────────────────────────────────


class TestSkillDependencyGraph:
    def test_add_skill_basic(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b", "c"])
        deps = graph.get_dependencies("a")
        assert set(deps) == {"b", "c"}

    def test_get_dependents(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        graph.add_skill("b", ["c"])
        assert "a" in graph.get_dependents("b")
        assert "b" in graph.get_dependents("c")

    def test_topological_order_simple(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        graph.add_skill("b", ["c"])
        graph.add_skill("c", [])
        order = graph.topological_order()
        # c 应该在 a 前面
        assert order.index("c") < order.index("a")

    def test_topological_order_no_deps(self):
        graph = SkillDependencyGraph()
        graph.add_skill("x", [])
        graph.add_skill("y", [])
        order = graph.topological_order()
        assert set(order) == {"x", "y"}

    def test_circular_dependency_detected(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        graph.add_skill("b", ["a"])
        with pytest.raises(CircularDependencyError):
            graph.topological_order()

    def test_has_cycle(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        graph.add_skill("b", ["a"])
        assert graph.has_cycle() is True

    def test_no_cycle(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        graph.add_skill("b", [])
        assert graph.has_cycle() is False

    def test_validate_missing_dependency(self):
        graph = SkillDependencyGraph()
        graph.add_skill("a", ["b"])
        errors = graph.validate()
        assert len(errors) > 0
        assert "undefined" in errors[0]


# ─── C4-02 RoutingFeedbackLearner ──────────────────────────────────────────


class TestRoutingFeedbackLearner:
    def test_record_basic(self):
        learner = RoutingFeedbackLearner()
        learner.record("query1", "skill1", success=True)
        assert len(learner._records) == 1

    def test_learn_increases_score_on_success(self):
        learner = RoutingFeedbackLearner(learning_rate=0.1)
        learner.record("q", "skill1", success=True, weight=1.0)
        scores = learner.learn()
        assert scores["skill1"] > 0.5

    def test_learn_decreases_score_on_failure(self):
        learner = RoutingFeedbackLearner(learning_rate=0.1)
        learner.record("q", "skill1", success=False, weight=1.0)
        scores = learner.learn()
        assert scores["skill1"] < 0.5

    def test_score_clamped_to_0_1(self):
        learner = RoutingFeedbackLearner(learning_rate=0.5)
        for _ in range(10):
            learner.record("q", "skill1", success=True, weight=1.0)
        scores = learner.learn()
        assert 0 <= scores["skill1"] <= 1.0

    def test_get_scores_returns_dict(self):
        learner = RoutingFeedbackLearner()
        learner.record("q", "s", True)
        learner.learn()
        scores = learner.get_scores()
        assert isinstance(scores, dict)

    def test_get_score_default(self):
        learner = RoutingFeedbackLearner()
        assert learner.get_score("nonexistent") == 0.5


# ─── C4-03 DescriptionOptimizer ────────────────────────────────────────────


class TestDescriptionOptimizer:
    def test_add_failure(self):
        optimizer = DescriptionOptimizer()
        optimizer.add_failure("query", "selected", "expected", "reason")
        failures = optimizer.get_failures("selected")
        assert len(failures) == 1

    def test_suggest_improvements_no_failures(self):
        optimizer = DescriptionOptimizer()
        result = optimizer.suggest_improvements("unknown")
        assert "No failure samples" in result

    def test_suggest_improvements_with_failures(self):
        optimizer = DescriptionOptimizer()
        optimizer.add_failure("query1", "skill1", "skill2", "wrong")
        result = optimizer.suggest_improvements("skill1")
        assert "failure records" in result
        assert "Suggestions" in result

    def test_generate_suggestions_prompt(self):
        optimizer = DescriptionOptimizer()
        optimizer.add_failure("q", "s", "expected", "r")
        prompt = optimizer.generate_suggestions_prompt("s")
        assert "skill description optimizer" in prompt.lower()
        assert "revised description" in prompt.lower()


# ─── C4-04 RoutingExplainer ───────────────────────────────────────────────


class TestRoutingExplainer:
    def test_explain_zh(self):
        explainer = RoutingExplainer(language="zh")
        text = explainer.explain("搜索论文", top_k=3, scores={"arxiv_search": 0.9, "pdf_parser": 0.3})
        assert "路由决策解释" in text
        assert "arxiv_search" in text

    def test_explain_en(self):
        explainer = RoutingExplainer(language="en")
        text = explainer.explain("search paper", top_k=3, scores={"arxiv_search": 0.9})
        assert "Routing Decision Explanation" in text

    def test_explain_empty_scores(self):
        explainer = RoutingExplainer()
        text = explainer.explain("q", top_k=3, scores={})
        assert "没有找到匹配的技能" in text or "No matching" in text

    def test_explain_shows_alternatives(self):
        explainer = RoutingExplainer()
        text = explainer.explain("q", top_k=3, scores={"a": 0.9, "b": 0.5, "c": 0.2})
        assert "b" in text
        assert "c" in text


# ─── C4-05 MultiLLMRouter ─────────────────────────────────────────────────


class TestMultiLLMRouter:
    def test_init_requires_llms(self):
        with pytest.raises(ValueError):
            MultiLLMRouter(llms=[])

    def test_init_with_llms(self):
        router = MultiLLMRouter(llms=["llm1"])
        assert len(router.llms) == 1

    def test_parse_skill_name(self):
        router = MultiLLMRouter(llms=["llm1"])
        candidates = [{"name": "arxiv_search"}, {"name": "pdf_parser"}]
        result = router._parse_skill_name("I think arxiv_search is best", candidates)
        assert result == "arxiv_search"

    def test_parse_skill_name_fallback(self):
        router = MultiLLMRouter(llms=["llm1"])
        candidates = [{"name": "arxiv_search"}]
        result = router._parse_skill_name("something else", candidates)
        # Should return first line which is "something else"
        assert result == "something else"

    def test_majority_vote(self):
        router = MultiLLMRouter(llms=["a", "b", "c"])
        votes = [
            LLMRouterVote("skill1", 0.8, "a"),
            LLMRouterVote("skill1", 0.8, "b"),
            LLMRouterVote("skill2", 0.8, "c"),
        ]
        result = router._majority_vote(votes)
        assert result == "skill1"


# ─── C4-06 ContextAwareRouter ────────────────────────────────────────────


class TestContextAwareRouter:
    def test_record_call(self):
        router = ContextAwareRouter()
        router.record_call("arxiv_search")
        recent = router.get_recent_skills(seconds=60)
        assert "arxiv_search" in recent

    def test_get_boost_no_history(self):
        router = ContextAwareRouter()
        boost = router.get_boost("skill1")
        assert boost == 0.0

    def test_boost_recent(self):
        router = ContextAwareRouter()
        router.record_call("skill1")
        scores = {"skill1": 0.5, "skill2": 0.8}
        boosted = router.boost_recent(scores, boost_factor=0.3)
        assert boosted["skill1"] >= 0.5

    def test_boost_recent_respects_max(self):
        router = ContextAwareRouter()
        router.record_call("skill1")
        scores = {"skill1": 0.9, "skill2": 0.8}
        boosted = router.boost_recent(scores, boost_factor=0.3)
        assert boosted["skill1"] <= 1.0

    def test_clear_history(self):
        router = ContextAwareRouter()
        router.record_call("skill1")
        router.clear_history()
        assert router.get_recent_skills() == []

    def test_max_history_limit(self):
        router = ContextAwareRouter(max_history=5)
        for i in range(10):
            router.record_call(f"skill{i}")
        assert len(router._history) <= 5


# ─── C4-07 InputValidator ─────────────────────────────────────────────────


class TestInputValidator:
    def test_empty_query_fails(self):
        validator = InputValidator()
        result = validator.validate_query("")
        assert result.level == ValidationLevel.FAIL

    def test_too_short_fails(self):
        validator = InputValidator(min_length=3)
        result = validator.validate_query("ab")
        assert result.level == ValidationLevel.FAIL

    def test_too_long_fails(self):
        validator = InputValidator(max_length=10)
        result = validator.validate_query("a" * 100)
        assert result.level == ValidationLevel.FAIL

    def test_valid_query_passes(self):
        validator = InputValidator()
        result = validator.validate_query("搜索论文 longer query here")
        assert result.level == ValidationLevel.PASS

    def test_valid_query_short(self):
        validator = InputValidator()
        result = validator.validate_query("搜索论文")  # 4 chars
        # Short but should pass (or warn)
        assert result.level in (ValidationLevel.PASS, ValidationLevel.WARN)

    def test_script_tag_blocked(self):
        validator = InputValidator()
        result = validator.validate_query("<script>alert(1)</script>")
        assert result.level == ValidationLevel.FAIL

    def test_sanitize_removes_patterns(self):
        validator = InputValidator()
        result = validator.sanitize("<script>alert(1)</script> test")
        assert "<script>" not in result

    def test_warning_for_short_query(self):
        validator = InputValidator()
        result = validator.validate_query("a")  # 1 char, less than min 2
        assert result.level == ValidationLevel.FAIL

    def test_warning_for_whitespace(self):
        validator = InputValidator()
        result = validator.validate_query("  query")
        assert result.level == ValidationLevel.WARN


# ─── C4-08 RoutingStats ───────────────────────────────────────────────────


class TestRoutingStats:
    def test_record_route(self):
        stats = RoutingStats()
        stats.record_route("arxiv_search", latency_ms=100.0, success=True)
        assert stats.get_stats("arxiv_search")["count"] == 1

    def test_avg_latency(self):
        stats = RoutingStats()
        stats.record_route("s", latency_ms=100.0, success=True)
        stats.record_route("s", latency_ms=200.0, success=True)
        data = stats.get_stats("s")
        assert data["avg_latency"] == 150.0

    def test_success_rate(self):
        stats = RoutingStats()
        stats.record_route("s", latency_ms=100.0, success=True)
        stats.record_route("s", latency_ms=100.0, success=False)
        data = stats.get_stats("s")
        assert data["success_rate"] == 0.5

    def test_percentile(self):
        stats = RoutingStats()
        for i in [10, 20, 30, 40, 50]:
            stats.record_route("s", latency_ms=float(i), success=True)
        data = stats.get_stats("s")
        assert data["p50"] > 0
        assert data["p95"] >= data["p50"]

    def test_get_all_stats(self):
        stats = RoutingStats()
        stats.record_route("a", 100, True)
        stats.record_route("b", 200, True)
        data = stats.get_stats()
        assert "a" in data
        assert "b" in data

    def test_reset_skill(self):
        stats = RoutingStats()
        stats.record_route("s", 100, True)
        stats.reset("s")
        assert stats.get_stats("s")["count"] == 0

    def test_total_routes(self):
        stats = RoutingStats()
        stats.record_route("a", 100, True)
        stats.record_route("b", 100, True)
        assert stats.total_routes() == 2
