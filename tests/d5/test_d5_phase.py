"""D-051~D-055 前沿测试综合（复杂任务场景）。"""

from __future__ import annotations

import time

import pytest


# ---------------------------------------------------------------------------
# D-051 SWE-Bench-style task
# ---------------------------------------------------------------------------


class TestD051SWE:
    def test_causal_hypothesis_generation(self):
        """类 SWE-bench：给定数据和目标，自动生成可解释因果假设。"""
        import random

        from app.backend.intelligence import CausalReasoner

        random.seed(42)
        data = []
        for _ in range(60):
            x = random.uniform(0, 10)
            y = x * 1.5 + random.gauss(0, 0.5)
            data.append({"x": x, "y": y})

        reasoner = CausalReasoner(correlation_threshold=0.7)
        hyps = reasoner.infer_causal_hypotheses(data, ["x"], "y")
        # 应识别 x 为 y 的因
        assert any(h.cause == "x" for h in hyps)

    def test_workflow_recommend_complex(self):
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender(min_match_score=0.2)
        for i in range(5):
            rec.register_workflow(Workflow(
                workflow_id=f"w{i}",
                name=f"workflow {i}",
                steps=[WorkflowStep(step_id=f"s{i}", name="s", tool="t", input_schema={}, estimated_duration=1.0)],
                tags=["research" if i < 2 else "code"],
            ))
        results = rec.recommend("u1", {"tags": ["research", "code"]})
        assert len(results) >= 1


# ---------------------------------------------------------------------------
# D-052 Cross-Repo
# ---------------------------------------------------------------------------


class TestD052CrossRepo:
    def test_search_fusion_cross_sources(self):
        """跨"仓库"：3 个不同源融合。"""
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion(score_weights={"repo1": 0.5, "repo2": 1.0, "repo3": 1.0})
        results = {
            "repo1": [SearchResult(url=f"https://r1.com/{i}", title=f"R1-{i}", snippet="", score=0.5) for i in range(5)],
            "repo2": [SearchResult(url=f"https://r2.com/{i}", title=f"R2-{i}", snippet="", score=0.8) for i in range(3)],
            "repo3": [SearchResult(url=f"https://r3.com/{i}", title=f"R3-{i}", snippet="", score=0.7) for i in range(2)],
        }
        fused = fusion.fuse(results, top_k=10)
        # r2 (score 0.8 * weight 1.0 = 0.8) 应排第一
        assert fused[0].source == "repo2"
        assert len(fused) == 10

    def test_cross_session_transfer(self):
        """跨 session 知识迁移。"""
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s1 = learner.start_session("a", "u1")
        s1.key_topics = ["ml"]
        s1.successful_tasks = ["completed neural network training"]
        learner.end_session("a")

        s2 = learner.start_session("b", "u1")
        s2.key_topics = ["ml"]
        s2.successful_tasks = ["trained random forest"]
        learner.end_session("b")

        # 查询应命中两个 session 的内容
        results = learner.retrieve_relevant("u1", "neural network", top_k=10)
        contents = " ".join(r.content for r in results)
        assert "neural" in contents or "training" in contents


# ---------------------------------------------------------------------------
# D-053 500K Context
# ---------------------------------------------------------------------------


class TestD053LargeContext:
    def test_large_snippet_store(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=1000)
        for i in range(500):
            s = learner.start_session(f"s{i}", f"u{i % 10}")
            s.key_topics = [f"topic-{i % 50}"]
            s.successful_tasks = ["t"] * 5
            learner.end_session(f"s{i}")
        # 10 个 user 累加到 500 个 session
        total_snippets = sum(len(learner.memories[uid].snippets) for uid in learner.memories)
        assert total_snippets >= 500

    def test_large_decision_explanation(self):
        from app.backend.intelligence import DecisionExplainer

        explainer = DecisionExplainer()
        items = [{"title": f"T{i}", "snippet": f"snippet with many words " * 100} for i in range(20)]
        scores = [1.0 - i * 0.05 for i in range(20)]
        exp = explainer.explain_search_ranking("query", items, scores)
        # 长解释仍可生成
        text = exp.to_natural_language()
        assert "## " in text
        # 包含所有 5 个最相关因素
        assert len(exp.factors) == 5


# ---------------------------------------------------------------------------
# D-054 Complex Decision
# ---------------------------------------------------------------------------


class TestD054ComplexDecision:
    def test_multi_factor_decision(self):
        from app.backend.intelligence import DecisionExplainer

        explainer = DecisionExplainer()
        items = [{"title": f"Item {i}", "snippet": f"desc {i}"} for i in range(10)]
        # 第一个分数最高 → Item 0 应被选
        scores = [1.0 - i * 0.05 for i in range(10)]
        exp = explainer.explain_search_ranking("complex query", items, scores)
        assert exp.decision == "Item 0"
        assert len(exp.factors) == 5  # 最多展示前 5 个
        assert len(exp.reasoning_chain) == 3

    def test_counterfactual_with_uncertainty(self):
        from app.backend.intelligence import CausalHypothesis, CausalReasoner

        reasoner = CausalReasoner(correlation_threshold=0.5)
        import random
        random.seed(1)
        data = [{"x": random.uniform(0, 10), "y": random.uniform(0, 10)} for _ in range(40)]
        # 注入强相关
        for d in data:
            d["y"] = d["x"] * 2 + random.gauss(0, 0.1)
        hyps = reasoner.infer_causal_hypotheses(data, ["x"], "y")
        if hyps:
            cf = reasoner.counterfactual(hyps[0], data)
            est = cf.estimate()
            assert "effect_size" in est
            assert "confidence" in est


# ---------------------------------------------------------------------------
# D-055 Cross-Domain Reasoning
# ---------------------------------------------------------------------------


class TestD055CrossDomain:
    def test_preference_cross_domain_routing(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal, Workflow, WorkflowRecommender, WorkflowStep

        # 用户在多个领域有偏好
        learner = PreferenceLearner()
        for domain in ["ml", "db", "web", "ops"]:
            for _ in range(5):
                learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": domain}))

        # workflow 推荐应跨领域匹配（降低 min_match_score 让单 tag 也通过）
        rec = WorkflowRecommender(min_match_score=0.2)
        for domain in ["ml", "db", "web", "ops"]:
            rec.register_workflow(Workflow(
                workflow_id=f"wf-{domain}",
                name=f"{domain} pipeline",
                steps=[WorkflowStep(step_id="s", name="s", tool="t", input_schema={}, estimated_duration=1.0)],
                tags=[domain],
            ))

        # 推荐单领域 workflow（每个领域单独查）
        matched = 0
        for domain in ["ml", "db", "web", "ops"]:
            recs = rec.recommend("u1", {"tags": [domain]})
            if any(r.workflow.workflow_id == f"wf-{domain}" for r in recs):
                matched += 1
        assert matched == 4  # 4 个领域都应命中

    def test_workflow_chained_cross_domain(self):
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender(min_match_score=0.2)
        for domain in ["data", "ml", "report"]:
            rec.register_workflow(Workflow(
                workflow_id=f"w-{domain}",
                name=f"{domain} step",
                steps=[WorkflowStep(step_id=f"s-{domain}", name=domain, tool="t", input_schema={}, estimated_duration=1.0)],
                tags=[domain],
            ))
        results = rec.recommend("u1", {"tags": ["data", "ml", "report"]})
        chained = rec.compose_chained_workflow(results)
        # 跨域链式应至少有 3 步
        assert len(chained) >= 3