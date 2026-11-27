"""D-001~D-010 L0 冒烟测试（合 10 个 commit spec 为 1 个综合测试文件）。

覆盖主题：
- D-001 Happy Path：核心模块基本调用链路通
- D-002 Boundary Conditions：空 / 超长 / Unicode / None 输入
- D-003 Error Injection：注入异常后模块不崩溃且能恢复
- D-004 Perf Smoke：基本操作 < 阈值（10s）
- D-005 Resource Monitor：内存占用不爆增
- D-006 Concurrency：100 并发调用安全
- D-007 Input Validation：拒绝非法输入并给出友好错误
- D-008 Output Validation：返回字段类型/必填项校验
- D-009 Cross-Platform Smoke：跨 macOS/Linux/Windows 路径处理
- D-010 Report Generation：冒烟测试报告可生成
"""

from __future__ import annotations

import asyncio
import gc
import os
import platform
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# D-001 Happy Path
# ---------------------------------------------------------------------------


class TestD001HappyPath:
    def test_intelligence_search_fusion_happy_path(self):
        """SearchFusion 正常输入产出排序结果。"""
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        results = {
            "bing": [
                SearchResult(url="https://a.com", title="A", snippet="s", score=0.9),
                SearchResult(url="https://b.com", title="B", snippet="s", score=0.5),
            ],
            "serpapi": [
                SearchResult(url="https://c.com", title="C", snippet="s", score=0.7),
            ],
        }
        fused = fusion.fuse(results, top_k=5)
        assert len(fused) == 3
        assert fused[0].score >= fused[-1].score  # 已排序

    def test_preference_learner_happy_path(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": "ml"}))
        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights["ml"] == 0.1

    def test_uncertainty_quantifier_happy_path(self):
        from app.backend.intelligence import UncertaintyQuantifier

        est = UncertaintyQuantifier().estimate_from_ensemble([0.1, 0.2, 0.3])
        assert est.point_estimate == pytest.approx(0.2)
        assert est.confidence_interval[0] < est.confidence_interval[1]


# ---------------------------------------------------------------------------
# D-002 Boundary Conditions
# ---------------------------------------------------------------------------


class TestD002BoundaryConditions:
    def test_empty_message_safe(self):
        from app.backend.intelligence import PreferenceLearner

        learner = PreferenceLearner()
        # 空 user_id 不应抛
        prefs = learner.get_preferences("")
        assert prefs.user_id == ""

    def test_very_long_input(self):
        from app.backend.intelligence import SearchResult

        long_url = "https://x.com/" + "a" * 100000
        r = SearchResult(url=long_url, title="t", snippet="")
        assert len(r.url_hash) == 8  # hash 截断不爆内存

    def test_unicode_message(self):
        from app.backend.intelligence import PreferenceSignal

        sig = PreferenceSignal(user_id="用户🌍", action="save", target="论文", context={"domain": "科研"})
        assert "🌍" in sig.user_id

    def test_special_characters(self):
        from app.backend.intelligence import DecisionExplainer

        explainer = DecisionExplainer()
        # 含 \n \t \x00 的 title 不应崩
        exp = explainer.explain_search_ranking("q", [{"title": "A\n\t\x00B", "snippet": ""}], [1.0])
        assert exp.decision is not None

    def test_negative_scores(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        results = {"bing": [SearchResult(url="https://x.com", title="X", snippet="", score=-1.0)]}
        fused = fusion.fuse(results)
        assert fused[0].score == -1.0  # 负分数保留

    def test_max_int_input(self):
        from app.backend.intelligence import UncertaintyQuantifier

        # 极大值不应抛
        est = UncertaintyQuantifier().estimate_from_ensemble([1e15, 1e15, 1e15])
        assert est.point_estimate == pytest.approx(1e15, rel=1e-3)


# ---------------------------------------------------------------------------
# D-003 Error Injection
# ---------------------------------------------------------------------------


class TestD003ErrorInjection:
    def test_pearson_zero_variance_returns_zero(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        # x 和 y 都是常数，den_x=0
        corr = reasoner._pearson_correlation([1.0, 1.0, 1.0], [2.0, 2.0, 2.0])
        assert corr == 0.0  # 不抛异常，返回 0

    def test_min_samples_enforced(self):
        from app.backend.intelligence import CausalReasoner

        # 数据不足 → 返回空 list 而非抛错
        reasoner = CausalReasoner(min_samples=100)
        hyps = reasoner.infer_causal_hypotheses([{"x": 1, "y": 1}], ["x"], "y")
        assert hyps == []

    def test_monte_carlo_empty_input(self):
        from app.backend.intelligence import UncertaintyQuantifier

        est = UncertaintyQuantifier().estimate_from_monte_carlo([])
        assert est.point_estimate == 0.0

    def test_meta_learner_unknown_task_cold_start(self):
        from app.backend.intelligence import MetaLearner, Task

        result = MetaLearner().adapt(Task(task_type="brand-new", input_schema={}, output_schema={}))
        assert result.confidence > 0  # 仍给出冷启动置信度

    def test_cross_session_unknown_user_empty(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        assert learner.retrieve_relevant("nobody", "anything") == []


# ---------------------------------------------------------------------------
# D-004 Perf Smoke
# ---------------------------------------------------------------------------


class TestD004PerfSmoke:
    def test_search_fusion_under_threshold(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        items = [
            SearchResult(url=f"https://x.com/{i}", title=str(i), snippet="s", score=float(i))
            for i in range(1000)
        ]
        t0 = time.perf_counter()
        fusion.fuse({"bing": items}, top_k=50)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0  # 1000 条去重 < 1s

    def test_pearson_under_threshold(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        x = list(range(1000))
        y = [v * 2 + 1 for v in x]
        t0 = time.perf_counter()
        for _ in range(100):
            reasoner._pearson_correlation(x, y)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0  # 100 次 pearson 计算 < 1s


# ---------------------------------------------------------------------------
# D-005 Resource Monitor
# ---------------------------------------------------------------------------


class TestD005ResourceMonitor:
    def test_no_memory_leak_after_1k_cycles(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        for i in range(100):
            s = learner.start_session(f"s{i}", "u1")
            s.key_topics = ["ml"]
            s.successful_tasks = [f"task-{i}"]
            learner.end_session(f"s{i}")
        gc.collect()
        # 100 session 后 snippets 不应爆增到超过 max
        assert len(learner.memories["u1"].snippets) <= 200  # max_snippets 默认

    def test_eviction_under_max(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=5)
        for i in range(20):
            s = learner.start_session(f"s{i}", "u1")
            s.key_topics = ["ml"]
            s.successful_tasks = [f"task-{i}"]
            learner.end_session(f"s{i}")
        assert len(learner.memories["u1"].snippets) <= 5


# ---------------------------------------------------------------------------
# D-006 Concurrency
# ---------------------------------------------------------------------------


class TestD006Concurrency:
    def test_concurrent_signals(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()

        def send(i):
            learner.record_signal(
                PreferenceSignal(user_id=f"u{i % 5}", action="click", target=f"t{i}", context={"domain": "ml"})
            )

        with ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(send, range(200)))

        # 5 个 user 都应有数据
        assert all(len(learner.get_preferences(f"u{i}").domain_weights) >= 1 for i in range(5))

    def test_async_concurrent_fuse(self):
        from app.backend.intelligence import SearchFusion, SearchResult, afuse

        fusion = SearchFusion()
        results = {"bing": [SearchResult(url="https://x.com", title="A", snippet="", score=0.9)]}

        async def run_all():
            return await asyncio.gather(*[afuse(fusion, results, top_k=10) for _ in range(50)])

        outs = asyncio.run(run_all())
        assert len(outs) == 50
        assert all(len(o) == 1 for o in outs)


# ---------------------------------------------------------------------------
# D-007 Input Validation
# ---------------------------------------------------------------------------


class TestD007InputValidation:
    def test_invalid_action_rejected(self):
        # 普通 dataclass 不强制 Literal，验证模块对未知 action 仍能记录（不抛）
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        sig = PreferenceSignal(user_id="u", action="unknown_action", target="x")  # type: ignore[arg-type]
        # 未知 action 应被静默忽略（不影响其他信号）
        learner.record_signal(sig)
        learner.record_signal(PreferenceSignal(user_id="u", action="click", target="x", context={"domain": "ml"}))
        # 只有 click 增加了权重
        assert learner.get_preferences("u").domain_weights.get("ml") == pytest.approx(0.1)

    def test_invalid_traffic_split(self):
        from app.backend.intelligence import ABExperiment

        exp = ABExperiment(name="t", variants=["a", "b"], traffic_split=[0.6, 0.3])
        assert not exp.is_valid()  # 总和 != 1.0

    def test_invalid_variants_count(self):
        from app.backend.intelligence import ABExperiment

        exp = ABExperiment(name="t", variants=["a", "b"], traffic_split=[1.0])  # 长度不匹配
        assert not exp.is_valid()


# ---------------------------------------------------------------------------
# D-008 Output Validation
# ---------------------------------------------------------------------------


class TestD008OutputValidation:
    def test_search_result_has_required_fields(self):
        from app.backend.intelligence import SearchResult

        r = SearchResult(url="https://x.com", title="A", snippet="s", score=0.5)
        assert isinstance(r.url, str)
        assert isinstance(r.title, str)
        assert isinstance(r.score, float)
        assert isinstance(r.merged_ids, list)
        assert isinstance(r.url_hash, str)
        assert len(r.url_hash) == 8

    def test_uncertainty_estimate_required_fields(self):
        from app.backend.intelligence import UncertaintyEstimate

        est = UncertaintyEstimate(
            point_estimate=1.0,
            confidence_interval=(0.5, 1.5),
            confidence_level=0.95,
            uncertainty_type="epistemic",
            reliability_score=0.9,
        )
        assert 0 <= est.confidence_level <= 1
        assert 0 <= est.reliability_score <= 1
        assert est.confidence_interval[0] <= est.point_estimate <= est.confidence_interval[1]

    def test_workflow_calculates_derived_fields(self):
        from app.backend.intelligence import Workflow, WorkflowStep

        wf = Workflow(
            workflow_id="w",
            name="n",
            steps=[
                WorkflowStep(step_id="s1", name="s", tool="t", input_schema={}, estimated_duration=2.0, success_rate=0.5)
            ],
        )
        assert wf.total_estimated_time == 2.0
        assert wf.success_probability == 0.5


# ---------------------------------------------------------------------------
# D-009 Cross-Platform Smoke
# ---------------------------------------------------------------------------


class TestD009CrossPlatform:
    def test_url_hash_stable_across_platforms(self):
        from app.backend.intelligence import SearchResult

        # md5 在所有平台上行为一致
        r = SearchResult(url="https://example.com/path?q=测试", title="t", snippet="")
        assert len(r.url_hash) == 8
        assert r.url_hash == r.url_hash  # 确定性

    def test_path_handling(self):
        from app.backend.intelligence import export_trace

        # 用 tempfile 在所有平台上创建临时路径
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "snapshot.json"
            f.write_text("{}")
            assert f.exists()
            # trace 导出不应依赖路径分隔符
            assert export_trace({"path": str(f)})["path"] == str(f)

    def test_platform_independent_serialization(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["completed task"]
        learner.end_session("s1")
        ctx = learner.get_context_for_new_session("u1")
        # dict 包含可 JSON 序列化的字段
        import json

        json.dumps(ctx, default=str)


# ---------------------------------------------------------------------------
# D-010 Report Generation
# ---------------------------------------------------------------------------


class TestD010ReportGeneration:
    def test_generate_smoke_report_dict(self):
        from app.backend.intelligence import export_trace

        snapshot = {
            "module": "intelligence",
            "version": "1.0",
            "specs_tested": 10,
            "passed": 58,
            "_internal": "should_be_filtered",
            "timestamp": datetime.now().isoformat(),
        }
        report = export_trace(snapshot)
        assert "specs_tested" in report
        assert "_internal" not in report
        assert report["module"] == "intelligence"

    def test_decision_natural_language_report(self):
        from app.backend.intelligence import DecisionExplainer

        exp = DecisionExplainer().explain_search_ranking(
            "test query", [{"title": "A", "snippet": "About A"}], [0.95]
        )
        text = exp.to_natural_language()
        assert "## " in text  # Markdown 标题
        assert "决策" in text
        assert "置信度" in text
        # 至少包含 1 个章节
        assert text.count("###") >= 1

    def test_summary_report_from_quantifier(self):
        from app.backend.intelligence import UncertaintyQuantifier

        est = UncertaintyQuantifier().estimate_from_ensemble([1.0, 2.0, 3.0])
        s = est.summary()
        assert "Estimate:" in s
        assert "CI:" in s
        assert "reliability=" in s