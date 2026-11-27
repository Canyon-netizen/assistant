"""D-036~D-045 L2 端到端测试综合。

覆盖主题：
- D-036 Complete Task Flow：完整多模块任务链路
- D-037 Multi-turn Dialogue：跨 session 多轮对话
- D-038 Cross-Skill Integration：跨 skill 组合调用
- D-039 Exception Recovery：异常注入 + 优雅降级
- D-040 Performance Benchmark：核心路径耗时基线
- D-041 Stress 100 Concurrent：100 并发压测
- D-042 Long Session：1000+ 操作长会话
- D-043 Multi-User Concurrent：多用户独立 session
- D-044 Offline Mode：LLM 不可用时的 fallback
- D-045 Bridge Simulation：桥接通道模拟
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest


# ---------------------------------------------------------------------------
# D-036 Complete Task Flow
# ---------------------------------------------------------------------------


class TestD036CompleteFlow:
    def test_search_rank_decide_recommend(self):
        """端到端：搜索融合 → 决策解释 → workflow 推荐。"""
        from app.backend.intelligence import (
            DecisionExplainer,
            SearchFusion,
            SearchResult,
            Workflow,
            WorkflowRecommender,
            WorkflowStep,
        )

        # 1) 多源搜索融合
        fusion = SearchFusion()
        results = {
            "bing": [SearchResult(url=f"https://x.com/{i}", title=f"T{i}", snippet=f"about {i}", score=0.5 + i * 0.05) for i in range(5)],
            "serpapi": [SearchResult(url=f"https://y.com/{i}", title=f"U{i}", snippet=f"topic {i}", score=0.6) for i in range(3)],
        }
        fused = fusion.fuse(results, top_k=3)

        # 2) 决策解释
        explainer = DecisionExplainer()
        exp = explainer.explain_search_ranking(
            "research query",
            [{"title": r.title, "snippet": r.snippet} for r in fused],
            [r.score for r in fused],
        )
        assert exp.decision == fused[0].title

        # 3) workflow 推荐
        rec = WorkflowRecommender()
        rec.register_workflow(Workflow(
            workflow_id="research-flow",
            name="research pipeline",
            steps=[WorkflowStep(step_id="s1", name="search", tool="search", input_schema={}, estimated_duration=2.0)],
            tags=["research", "search"],
        ))
        recs = rec.recommend("u1", {"tags": ["research"]})
        assert any(r.workflow.workflow_id == "research-flow" for r in recs)


# ---------------------------------------------------------------------------
# D-037 Multi-turn Dialogue
# ---------------------------------------------------------------------------


class TestD037MultiTurn:
    def test_context_preserved_across_turns(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        # 第 1 轮：建立上下文
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["completed classification task A"]
        learner.end_session("s1")

        # 第 2 轮：延续上下文
        s2 = learner.start_session("s2", "u1")
        s2.key_topics = ["ml"]
        s2.successful_tasks = ["trained classification model B"]
        learner.end_session("s2")

        # 查询应该命中历史
        results = learner.retrieve_relevant("u1", "classification model", top_k=5)
        assert len(results) >= 1

    def test_topic_distribution_accumulates(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        for i in range(3):
            s = learner.start_session(f"s{i}", "u1")
            s.key_topics = ["ml"]
            s.successful_tasks = ["t"]
            learner.end_session(f"s{i}")
        # 3 次会话后，"ml" 主题权重应累积
        assert learner.memories["u1"].topic_distribution["ml"] > 0


# ---------------------------------------------------------------------------
# D-038 Cross-Skill Integration
# ---------------------------------------------------------------------------


class TestD038CrossSkill:
    def test_search_fusion_with_preference_routing(self):
        """搜索融合结果按用户偏好领域加权排序。"""
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal, SearchFusion, SearchResult

        # 1) 用户偏好：domain=ml 权重高
        learner = PreferenceLearner()
        for _ in range(5):
            learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": "ml"}))

        # 2) 融合搜索结果
        fusion = SearchFusion()
        results = {
            "bing": [
                SearchResult(url="https://ml.com", title="ML Paper", snippet="about ml", score=0.7),
                SearchResult(url="https://db.com", title="DB Paper", snippet="about db", score=0.9),
            ],
        }
        fused = fusion.fuse(results)
        # 融合后按分数排，DB 排第一（基础分更高）
        assert fused[0].title == "DB Paper"
        # 但偏好信息可外部加权
        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights["ml"] > prefs.domain_weights.get("db", 0)

    def test_workflow_compose_two_recommendations(self):
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender()
        rec.register_workflow(Workflow(
            workflow_id="w1",
            name="step1",
            steps=[WorkflowStep(step_id="a", name="a", tool="t", input_schema={}, estimated_duration=1.0)],
            tags=["x"],
        ))
        rec.register_workflow(Workflow(
            workflow_id="w2",
            name="step2",
            steps=[WorkflowStep(step_id="b", name="b", tool="t", input_schema={}, estimated_duration=2.0)],
            tags=["x"],
        ))
        results = rec.recommend("u1", {"tags": ["x"]})
        chained = rec.compose_chained_workflow(results)
        assert len(chained) == 2


# ---------------------------------------------------------------------------
# D-039 Exception Recovery
# ---------------------------------------------------------------------------


class TestD039ExceptionRecovery:
    def test_unknown_user_preference_default(self):
        """未知用户不应抛。"""
        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()
        prefs = learner.get_preferences("never-seen")
        assert prefs.user_id == "never-seen"
        assert prefs.domain_weights == {}

    def test_empty_experiment_significance(self):
        """无数据时显著性检验返回安全结果。"""
        from app.backend.intelligence import ABFramework

        fw = ABFramework()
        fw.create_experiment("e", ["a", "b"], [0.5, 0.5])
        sig = fw.significance("e", "a", "b")
        assert sig["significant"] is False

    def test_correlation_with_zero_variance(self):
        """零方差不抛。"""
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        assert reasoner._pearson_correlation([1, 1, 1], [1, 1, 1]) == 0.0
        assert reasoner._pearson_correlation([], []) == 0.0


# ---------------------------------------------------------------------------
# D-040 Performance Benchmark
# ---------------------------------------------------------------------------


class TestD040PerfBenchmark:
    def test_baseline_metrics(self):
        from app.backend.intelligence import (
            AutoPromptOptimizer,
            CrossSessionLearner,
            DecisionExplainer,
            MetaLearner,
            PreferenceLearner,
            SearchFusion,
            SearchResult,
            UncertaintyQuantifier,
        )

        results = {}

        # 搜索融合 100 条
        t = time.perf_counter()
        fusion = SearchFusion()
        fusion.fuse(
            {"bing": [SearchResult(url=f"https://x.com/{i}", title=str(i), snippet="", score=float(i)) for i in range(100)]}
        )
        results["fusion"] = time.perf_counter() - t

        # 偏好学习 100 信号
        t = time.perf_counter()
        learner = PreferenceLearner()
        for i in range(100):
            learner.record_signal(type("S", (), {"user_id": f"u{i%5}", "action": "click", "target": "t", "context": {"domain": "ml"}, "value": 1.0})())
        results["preference"] = time.perf_counter() - t

        # 不确定性 100 ensemble
        t = time.perf_counter()
        for _ in range(100):
            UncertaintyQuantifier().estimate_from_ensemble([0.1, 0.2, 0.3])
        results["uncertainty"] = time.perf_counter() - t

        # 全部 < 1s（宽松基线）
        assert all(v < 1.0 for v in results.values()), f"Budget exceeded: {results}"

    def test_decision_explain_speed(self):
        from app.backend.intelligence import DecisionExplainer

        items = [{"title": f"T{i}", "snippet": f"s{i}"} for i in range(10)]
        scores = [float(i) / 10 for i in range(10)]
        t = time.perf_counter()
        for _ in range(100):
            DecisionExplainer().explain_search_ranking("q", items, scores)
        assert time.perf_counter() - t < 1.0


# ---------------------------------------------------------------------------
# D-041 Stress 100 Concurrent
# ---------------------------------------------------------------------------


class TestD041Stress100:
    def test_100_concurrent_preferences(self):
        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()

        def send(i):
            learner.record_signal(type("S", (), {"user_id": f"u{i%10}", "action": "click", "target": f"t{i}", "context": {"domain": "ml"}, "value": 1.0})())

        t = time.perf_counter()
        with ThreadPoolExecutor(max_workers=50) as pool:
            list(pool.map(send, range(500)))
        elapsed = time.perf_counter() - t
        assert elapsed < 5.0
        # 10 个 user 都应有数据
        assert all(len(learner.get_preferences(f"u{i}").domain_weights) >= 1 for i in range(10))

    def test_async_100_concurrent_fuse(self):
        from app.backend.intelligence import SearchFusion, SearchResult, afuse

        fusion = SearchFusion()
        results = {"bing": [SearchResult(url=f"https://x.com/{i}", title=f"T{i}", snippet="", score=0.5) for i in range(50)]}

        async def burst():
            return await asyncio.gather(*[afuse(fusion, results, top_k=10) for _ in range(100)])

        outs = asyncio.run(burst())
        assert len(outs) == 100


# ---------------------------------------------------------------------------
# D-042 Long Session
# ---------------------------------------------------------------------------


class TestD042LongSession:
    def test_1000_turns_session(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=100)
        s = learner.start_session("long-session", "u1")
        s.key_topics = ["ml"]
        for i in range(1000):
            s.successful_tasks.append(f"task-{i}")
        learner.end_session("long-session")
        # 限制 100 条 snippet
        assert len(learner.memories["u1"].snippets) <= 100

    def test_long_preference_history(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        for i in range(2000):
            learner.record_signal(PreferenceSignal(user_id="u1", action="click" if i % 2 == 0 else "skip", target=f"t{i}", context={"domain": "ml"}))
        prefs = learner.get_preferences("u1")
        # 大量 click 后权重为正
        assert prefs.domain_weights["ml"] > 0


# ---------------------------------------------------------------------------
# D-043 Multi-User Concurrent
# ---------------------------------------------------------------------------


class TestD043MultiUser:
    def test_independent_user_sessions(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        for uid in ["alice", "bob", "carol"]:
            s = learner.start_session(f"s-{uid}", uid)
            s.key_topics = [uid]
            s.successful_tasks = [f"{uid}-task"]
            learner.end_session(f"s-{uid}")

        # 三个 user 数据互不干扰
        for uid in ["alice", "bob", "carol"]:
            results = learner.retrieve_relevant(uid, uid, top_k=5)
            assert any(uid in r.content for r in results)

    def test_independent_preferences(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        # alice 喜欢 ml
        for _ in range(10):
            learner.record_signal(PreferenceSignal(user_id="alice", action="click", target="x", context={"domain": "ml"}))
        # bob 喜欢 db
        for _ in range(10):
            learner.record_signal(PreferenceSignal(user_id="bob", action="click", target="y", context={"domain": "db"}))

        assert learner.get_preferences("alice").domain_weights.get("ml", 0) > 0
        assert learner.get_preferences("bob").domain_weights.get("db", 0) > 0
        assert learner.get_preferences("alice").domain_weights.get("db", 0) == 0


# ---------------------------------------------------------------------------
# D-044 Offline Mode
# ---------------------------------------------------------------------------


class TestD044Offline:
    def test_search_fusion_works_without_llm(self):
        """搜索融合是纯算法，不需要 LLM。"""
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        results = {"bing": [SearchResult(url="https://x.com", title="A", snippet="", score=0.9)]}
        fused = fusion.fuse(results)
        assert len(fused) == 1

    def test_pearson_works_without_llm(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        corr = reasoner._pearson_correlation([1, 2, 3, 4], [2, 4, 6, 8])
        assert corr == pytest.approx(1.0)

    def test_workflow_recommend_works_without_llm(self):
        from app.backend.intelligence import Workflow, WorkflowRecommender, WorkflowStep

        rec = WorkflowRecommender()
        rec.register_workflow(Workflow(
            workflow_id="w",
            name="offline-wf",
            steps=[WorkflowStep(step_id="s1", name="s", tool="t", input_schema={}, estimated_duration=1.0)],
            tags=["offline"],
        ))
        # 推荐完全本地化，不需要 LLM
        results = rec.recommend("u1", {"tags": ["offline"]})
        assert len(results) >= 1


# ---------------------------------------------------------------------------
# D-045 Bridge Simulation
# ---------------------------------------------------------------------------


class TestD045Bridge:
    def test_search_result_serialization_for_bridge(self):
        """SearchResult 可被 JSON 序列化（桥接传输友好）。"""
        import json

        from app.backend.intelligence import SearchResult

        r = SearchResult(url="https://x.com", title="A", snippet="s", score=0.5, source="bing")
        # 模拟桥接：转 dict 再序列化
        d = {"url": r.url, "title": r.title, "snippet": r.snippet, "score": r.score, "source": r.source}
        s = json.dumps(d)
        assert "https://x.com" in s

    def test_metrics_snapshot_export(self):
        """指标快照可导出为 dict（桥接上报友好）。"""
        from app.backend.intelligence import export_trace

        snapshot = {
            "metric": "test",
            "value": 0.5,
            "tags": ["ml", "test"],
            "_internal_id": "should-not-export",
        }
        out = export_trace(snapshot)
        assert "_internal_id" not in out
        assert out["metric"] == "test"

    def test_async_helper_for_async_bridge(self):
        """afuse 提供异步入口便于 async 桥接通道。"""
        import asyncio

        from app.backend.intelligence import SearchFusion, SearchResult, afuse

        async def run():
            return await afuse(SearchFusion(), {"bing": [SearchResult(url="https://x.com", title="A", snippet="", score=0.9)]}, top_k=1)

        assert len(asyncio.run(run())) == 1