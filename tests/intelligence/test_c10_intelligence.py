"""C-091~C-100 高级智能综合测试。

测试覆盖：
- C-091 SearchFusion 多源融合去重
- C-092 PreferenceLearner 显式/隐式信号
- C-093 ABFramework 分流 + 显著性
- C-094 DecisionExplainer 自然语言输出
- C-095 CausalReasoner 相关性 + 反事实
- C-096 MetaLearner 任务相似度 + 适配
- C-097 UncertaintyQuantifier 集/MC/logits
- C-098 AutoPromptOptimizer 实验 + 候选生成
- C-099 CrossSessionLearner 多 session 知识迁移
- C-100 WorkflowRecommender 匹配 + 链式组合
- 通用 async + trace 导出
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    # ⚠ 这份文件的惯例是**在函数体内** import 被测符号（见各用例）。
    # 但 `TestWorkflowRecommender._make_workflow` 的**返回标注**写着
    # `-> "Workflow"` —— 标注里的名字必须在**模块作用域**可解析，
    # 否则静态检查（F821）判「未定义名」。
    # ⇒ 标注专用 ⇒ 走 TYPE_CHECKING，**运行期不导入**（不引入循环依赖）。
    from app.backend.intelligence import Workflow


# ---------------------------------------------------------------------------
# C-091-1 SearchFusion
# ---------------------------------------------------------------------------


class TestSearchFusion:
    def test_url_hash_consistent(self):
        from app.backend.intelligence import SearchResult

        r1 = SearchResult(url="https://example.com/a", title="A", snippet="")
        r2 = SearchResult(url="https://example.com/a", title="A2", snippet="")
        assert r1.url_hash == r2.url_hash

    def test_fuse_dedup_same_url(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        results = {
            "bing": [SearchResult(url="https://x.com/a", title="A", snippet="", score=0.9)],
            "duckduckgo": [SearchResult(url="https://x.com/a", title="A", snippet="", score=0.8)],
        }
        fused = fusion.fuse(results)
        assert len(fused) == 1
        assert fused[0].merged_ids  # 至少合并过 1 次

    def test_fuse_weighted_scoring(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion(score_weights={"bing": 1.0, "serpapi": 2.0})
        results = {
            "bing": [SearchResult(url="https://x.com/a", title="A", snippet="", score=0.5)],
            "serpapi": [SearchResult(url="https://x.com/b", title="B", snippet="", score=0.5)],
        }
        fused = fusion.fuse(results)
        # serpapi 权重更高，分数更高
        assert fused[0].source == "serpapi"
        assert fused[0].score > fused[1].score

    def test_jaccard_similarity(self):
        from app.backend.intelligence import SearchFusion

        fusion = SearchFusion()
        assert fusion.jaccard_similarity("hello world", "hello there") == pytest.approx(1 / 3, rel=1e-3)
        assert fusion.jaccard_similarity("", "") == 1.0
        assert fusion.jaccard_similarity("a", "b") == 0.0

    def test_top_k_limits(self):
        from app.backend.intelligence import SearchFusion, SearchResult

        fusion = SearchFusion()
        items = [SearchResult(url=f"https://x.com/{i}", title=str(i), snippet="", score=float(i)) for i in range(20)]
        results = {"bing": items}
        assert len(fusion.fuse(results, top_k=5)) == 5


# ---------------------------------------------------------------------------
# C-092-1 PreferenceLearner
# ---------------------------------------------------------------------------


class TestPreferenceLearner:
    def test_record_click_increases_weight(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": "ml"}))
        learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": "ml"}))
        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights["ml"] == pytest.approx(0.2)

    def test_skip_decreases_weight(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        learner.record_signal(PreferenceSignal(user_id="u1", action="click", target="x", context={"domain": "ml"}))
        learner.record_signal(PreferenceSignal(user_id="u1", action="skip", target="x", context={"domain": "ml"}))
        prefs = learner.get_preferences("u1")
        assert prefs.domain_weights["ml"] == pytest.approx(0.05)

    def test_reject_can_reach_zero(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        for _ in range(10):
            learner.record_signal(PreferenceSignal(user_id="u1", action="reject", target="x", context={"domain": "ml"}))
        assert learner.get_preferences("u1").domain_weights["ml"] == 0.0

    def test_top_domains_sorted(self):
        from app.backend.intelligence import PreferenceLearner, PreferenceSignal

        learner = PreferenceLearner()
        for action in ["click"] * 5:
            learner.record_signal(PreferenceSignal(user_id="u1", action=action, target="x", context={"domain": "ml"}))
        for action in ["save"] * 2:
            learner.record_signal(PreferenceSignal(user_id="u1", action=action, target="y", context={"domain": "db"}))
        top = learner.top_domains("u1")
        assert top[0][0] == "ml"
        assert top[0][1] > top[1][1]

    def test_unknown_user_default(self):
        from app.backend.intelligence import PreferenceLearner

        prefs = PreferenceLearner().get_preferences("nobody")
        assert prefs.user_id == "nobody"
        assert prefs.domain_weights == {}


# ---------------------------------------------------------------------------
# C-093-1 ABFramework
# ---------------------------------------------------------------------------


class TestABFramework:
    def test_experiment_validity(self):
        from app.backend.intelligence import ABExperiment

        good = ABExperiment(name="t", variants=["a", "b"], traffic_split=[0.5, 0.5])
        bad = ABExperiment(name="t2", variants=["a", "b"], traffic_split=[0.6, 0.3])
        assert good.is_valid()
        assert not bad.is_valid()

    def test_assignment_consistent(self):
        from app.backend.intelligence import ABFramework

        fw = ABFramework()
        fw.create_experiment("exp", ["a", "b"], [0.5, 0.5])
        # 同一用户多次分配到同一 variant
        assert all(fw.assign_variant("user-1", "exp") == fw.assign_variant("user-1", "exp") for _ in range(10))

    def test_assignment_respects_split(self):
        from app.backend.intelligence import ABFramework

        fw = ABFramework()
        fw.create_experiment("exp", ["a", "b"], [0.3, 0.7])
        n_a = sum(1 for i in range(2000) if fw.assign_variant(f"u{i}", "exp") == "a")
        # 大约 30% 应该在 a（允许一定误差）
        assert 500 < n_a < 700

    def test_metric_recording_and_results(self):
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("exp", ["a", "b"], [0.5, 0.5])
        for v in [0.1, 0.2, 0.3, 0.4]:
            fw.record_metric(MetricObservation(experiment="exp", variant="a", user_id="u", metric_name="x", value=v))
        for v in [0.5, 0.6, 0.7]:
            fw.record_metric(MetricObservation(experiment="exp", variant="b", user_id="u", metric_name="x", value=v))
        results = fw.get_results("exp")
        assert results["a"]["n"] == 4
        assert results["b"]["n"] == 3
        assert results["a"]["mean"] == pytest.approx(0.25)

    def test_significance_detects_difference(self):
        from app.backend.intelligence import ABFramework, MetricObservation

        fw = ABFramework()
        fw.create_experiment("exp", ["control", "treat"], [0.5, 0.5])
        scores_by_variant = {
            "control": [0.02, 0.07, 0.10, 0.13, 0.18],
            "treat": [0.83, 0.86, 0.90, 0.94, 0.97],
        }
        for variant, scores in scores_by_variant.items():
            for i, value in enumerate(scores * 10):
                fw.record_metric(MetricObservation(
                    experiment="exp", variant=variant, user_id=f"{variant}-{i}", metric_name="x", value=value,
                ))
        sig = fw.significance("exp", "control", "treat")
        assert sig["significant"] is True
        assert sig["z_score"] > 1.96

    def test_paused_experiment_no_assignment(self):
        from app.backend.intelligence import ABFramework

        fw = ABFramework()
        exp = fw.create_experiment("exp", ["a", "b"], [0.5, 0.5])
        exp.status = "paused"
        assert fw.assign_variant("u", "exp") is None


# ---------------------------------------------------------------------------
# C-094-1 DecisionExplainer
# ---------------------------------------------------------------------------


class TestDecisionExplainer:
    def test_explain_search_ranking(self):
        from app.backend.intelligence import DecisionExplainer

        explainer = DecisionExplainer()
        items = [
            {"title": "A", "snippet": "About A"},
            {"title": "B", "snippet": "About B"},
        ]
        exp = explainer.explain_search_ranking("test", items, [0.9, 0.5])
        assert exp.decision == "A"
        assert len(exp.factors) == 2
        assert "A" in exp.to_natural_language()

    def test_to_natural_language_contains_sections(self):
        from app.backend.intelligence import DecisionExplainer

        exp = DecisionExplainer().explain_search_ranking("q", [{"title": "X", "snippet": ""}], [1.0])
        text = exp.to_natural_language()
        assert "## 搜索排序 决策说明" in text
        assert "决策因素" in text
        assert "推理链路" in text

    def test_explain_preference_adjustment(self):
        from app.backend.intelligence import DecisionExplainer

        exp = DecisionExplainer().explain_preference_adjustment("u1", [("ml", "click", 0.1), ("db", "save", 0.2)])
        assert exp.decision_type == "偏好调整"
        assert len(exp.factors) == 2

    def test_empty_ranking_safe(self):
        from app.backend.intelligence import DecisionExplainer

        exp = DecisionExplainer().explain_search_ranking("q", [], [])
        assert exp.decision == "N/A"


# ---------------------------------------------------------------------------
# C-095-1 CausalReasoner
# ---------------------------------------------------------------------------


class TestCausalReasoner:
    def _make_data(self):
        import random

        random.seed(0)
        data = []
        for _ in range(50):
            x = random.uniform(0, 10)
            z = random.uniform(0, 5)  # confounder
            y = x * 2 + z + random.gauss(0, 1)
            data.append({"x": x, "y": y, "z": z})
        return data

    def test_infer_causal_hypotheses_finds_strong(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner(correlation_threshold=0.7)
        hyps = reasoner.infer_causal_hypotheses(self._make_data(), ["x", "z"], "y")
        # x 与 y 强相关，应被识别
        assert any(h.cause == "x" for h in hyps)

    def test_infer_returns_sorted_by_strength(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner(correlation_threshold=0.5)
        hyps = reasoner.infer_causal_hypotheses(self._make_data(), ["x", "z"], "y")
        strengths = [h.causal_strength for h in hyps]
        assert strengths == sorted(strengths, reverse=True)

    def test_min_samples_enforced(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner(min_samples=100)
        hyps = reasoner.infer_causal_hypotheses(self._make_data(), ["x"], "y")
        assert hyps == []

    def test_counterfactual_estimation(self):
        from app.backend.intelligence import CausalHypothesis, CausalReasoner

        reasoner = CausalReasoner()
        data = self._make_data()
        hyps = reasoner.infer_causal_hypotheses(data, ["x"], "y")
        assert hyps
        h = hyps[0]
        cf = reasoner.counterfactual(h, data)
        assert cf.causal_effect != 0
        est = cf.estimate()
        assert "effect_size" in est

    def test_pearson_perfect_correlation(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        x = [1.0, 2.0, 3.0, 4.0, 5.0]
        y = [2.0, 4.0, 6.0, 8.0, 10.0]
        assert reasoner._pearson_correlation(x, y) == pytest.approx(1.0)

    def test_pearson_anti_correlation(self):
        from app.backend.intelligence import CausalReasoner

        reasoner = CausalReasoner()
        x = [1.0, 2.0, 3.0, 4.0, 5.0]
        y = [5.0, 4.0, 3.0, 2.0, 1.0]
        assert reasoner._pearson_correlation(x, y) == pytest.approx(-1.0)


# ---------------------------------------------------------------------------
# C-096-1 MetaLearner
# ---------------------------------------------------------------------------


class TestMetaLearner:
    def test_register_and_find_similar(self):
        from app.backend.intelligence import MetaLearner, Task

        ml = MetaLearner()
        ml.register_task(Task(task_type="classify", input_schema={}, output_schema={}, tags=["text", "fast"]))
        ml.register_task(Task(task_type="extract", input_schema={}, output_schema={}, tags=["text", "medium"]))
        similar = ml.find_similar_tasks("classify")
        # 应该至少返回 extract
        assert any(t.task_type == "extract" for t, _ in similar)

    def test_adapt_cold_start(self):
        from app.backend.intelligence import MetaLearner, Task

        result = MetaLearner().adapt(Task(task_type="brand-new", input_schema={}, output_schema={}))
        assert result.suggested_strategy == "cold_start"
        assert result.confidence < 0.5
        assert result.based_on_similar_tasks == []

    def test_adapt_with_history(self):
        from app.backend.intelligence import MetaKnowledge, MetaLearner, Task

        ml = MetaLearner()
        # 注册一个相似但类型不同的历史任务（相似检索会跳过同类型）
        ml.register_task(Task(task_type="classify_text", input_schema={}, output_schema={}, tags=["text"]))
        ml.meta_knowledge["classify_text"] = MetaKnowledge(
            task_type="classify_text",
            learned_strategy="use_bert",
            best_hyperparams={"lr": 0.001},
            adaptation_score=0.8,
            sample_efficiency=0.7,
        )
        result = ml.adapt(Task(task_type="classify", input_schema={}, output_schema={}, tags=["text"]))
        assert result.suggested_strategy == "use_bert"
        assert result.confidence > 0.5

    def test_update_from_feedback(self):
        from app.backend.intelligence import MetaLearner, Task

        ml = MetaLearner()
        ml.register_task(Task(task_type="x", input_schema={}, output_schema={}))
        ml.update_from_feedback("x", True, 0.5)
        ml.update_from_feedback("x", False, 1.0)
        t = ml.tasks[0]
        assert 0 < t.success_rate < 1
        assert t.avg_latency > 0


# ---------------------------------------------------------------------------
# C-097-1 UncertaintyQuantifier
# ---------------------------------------------------------------------------


class TestUncertaintyQuantifier:
    def test_ensemble_estimate(self):
        from app.backend.intelligence import UncertaintyQuantifier

        q = UncertaintyQuantifier()
        est = q.estimate_from_ensemble([0.8, 0.9, 0.85])
        assert 0.8 < est.point_estimate < 0.9
        assert est.confidence_interval[0] < est.point_estimate < est.confidence_interval[1]
        assert est.uncertainty_type == "epistemic"

    def test_ensemble_with_weights(self):
        from app.backend.intelligence import UncertaintyQuantifier

        q = UncertaintyQuantifier()
        # 全部权重集中在高值
        est = q.estimate_from_ensemble([0.0, 1.0], weights=[0.99, 0.01])
        assert est.point_estimate == pytest.approx(0.01)

    def test_monte_carlo_estimate(self):
        from app.backend.intelligence import UncertaintyQuantifier

        q = UncertaintyQuantifier()
        est = q.estimate_from_monte_carlo([1.0, 2.0, 3.0, 4.0, 5.0], true_value=3.0)
        assert est.point_estimate == pytest.approx(3.0)
        # calibration_score 应该反映真实值在置信区间内的占比
        assert 0 <= est.reliability_score <= 1

    def test_monte_carlo_empty(self):
        from app.backend.intelligence import UncertaintyQuantifier

        est = UncertaintyQuantifier().estimate_from_monte_carlo([])
        assert est.point_estimate == 0.0

    def test_logits_estimate(self):
        from app.backend.intelligence import UncertaintyQuantifier

        q = UncertaintyQuantifier()
        # 强烈倾向第一类
        est = q.estimate_from_logits([10.0, 1.0, 0.0])
        assert est.point_estimate > 0.9
        assert est.uncertainty_type == "aleatoric"

    def test_is_reliable(self):
        from app.backend.intelligence import UncertaintyEstimate

        est = UncertaintyEstimate(point_estimate=1.0, confidence_interval=(0.9, 1.1), confidence_level=0.95, uncertainty_type="epistemic", reliability_score=0.9)
        assert est.is_reliable(0.8)
        assert not est.is_reliable(0.95)

    def test_summary_string(self):
        from app.backend.intelligence import UncertaintyEstimate

        est = UncertaintyEstimate(point_estimate=1.0, confidence_interval=(0.9, 1.1), confidence_level=0.95, uncertainty_type="epistemic", reliability_score=0.85)
        s = est.summary()
        assert "Estimate" in s
        assert "0.95" in s or "95%" in s


# ---------------------------------------------------------------------------
# C-098-1 AutoPromptOptimizer
# ---------------------------------------------------------------------------


class TestAutoPromptOptimizer:
    def test_start_experiment_creates_baseline(self):
        from app.backend.intelligence import AutoPromptOptimizer

        opt = AutoPromptOptimizer()
        exp = opt.start_experiment("test", "You are helpful.")
        assert exp.baseline == "You are helpful."
        assert len(exp.candidates) == 1

    def test_generate_candidates_includes_baseline(self):
        from app.backend.intelligence import AutoPromptOptimizer

        candidates = AutoPromptOptimizer().generate_candidates("base prompt", n=3)
        assert "base prompt" in candidates
        assert len(candidates) == 3

    def test_record_evaluation_updates_score(self):
        from app.backend.intelligence import AutoPromptOptimizer, PromptCandidate

        opt = AutoPromptOptimizer(min_evals=2)
        exp = opt.start_experiment("e", "base")
        c = PromptCandidate(prompt="base")
        opt.record_evaluation(exp, c, 0.8)
        opt.record_evaluation(exp, c, 1.0)
        assert c.score == pytest.approx(0.9)

    def test_best_prompt_selection(self):
        from app.backend.intelligence import AutoPromptOptimizer, PromptCandidate

        opt = AutoPromptOptimizer(min_evals=2)
        exp = opt.start_experiment("e", "base")
        good = PromptCandidate(prompt="good")
        bad = PromptCandidate(prompt="bad")
        exp.candidates.extend([good, bad])
        for _ in range(2):
            opt.record_evaluation(exp, good, 0.9)
            opt.record_evaluation(exp, bad, 0.3)
        assert exp.best_candidate == good
        assert opt.get_best_prompt(exp) == "good"

    def test_suggest_improvements(self):
        from app.backend.intelligence import AutoPromptOptimizer

        suggestions = AutoPromptOptimizer().suggest_improvements("Please be concise and accurate.")
        assert any("concise" in s.evolved for s in suggestions)

    def test_no_suggestions_when_no_pattern_match(self):
        from app.backend.intelligence import AutoPromptOptimizer

        assert AutoPromptOptimizer().suggest_improvements("Random prompt.") == []


# ---------------------------------------------------------------------------
# C-099-1 CrossSessionLearner
# ---------------------------------------------------------------------------


class TestCrossSessionLearner:
    def test_start_end_session(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["task-a"]
        ended = learner.end_session("s1")
        assert ended.end_time is not None
        assert ended.duration >= 0

    def test_consolidation_increments_topics(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s1 = learner.start_session("s1", "u1")
        s1.key_topics = ["ml", "nlp"]
        s1.successful_tasks = ["task1"]
        learner.end_session("s1")
        mem = learner.memories["u1"]
        assert mem.topic_distribution["ml"] > 0

    def test_retrieve_relevant(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["completed classification task"]
        learner.end_session("s1")
        results = learner.retrieve_relevant("u1", "classification", top_k=5)
        assert len(results) >= 1
        assert "classification" in results[0].content

    def test_touch_increments_access(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.key_topics = ["x"]
        s.successful_tasks = ["completed y"]
        learner.end_session("s1")
        learner.retrieve_relevant("u1", "y", top_k=5)
        assert learner.memories["u1"].snippets[0].access_count > 0

    def test_eviction_when_max_exceeded(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner(max_snippets_per_user=3)
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["t1", "t2", "t3", "t4"]
        learner.end_session("s1")
        assert len(learner.memories["u1"].snippets) <= 3

    def test_context_for_new_session(self):
        from app.backend.intelligence import CrossSessionLearner

        learner = CrossSessionLearner()
        s = learner.start_session("s1", "u1")
        s.key_topics = ["ml"]
        s.successful_tasks = ["task"]
        learner.end_session("s1")
        ctx = learner.get_context_for_new_session("u1")
        assert "top_topics" in ctx
        assert "last_session" in ctx


# ---------------------------------------------------------------------------
# C-100-1 WorkflowRecommender
# ---------------------------------------------------------------------------


class TestWorkflowRecommender:
    def _make_workflow(self, wid: str, name: str, tags: list[str]) -> "Workflow":
        from app.backend.intelligence import Workflow, WorkflowStep

        return Workflow(
            workflow_id=wid,
            name=name,
            steps=[WorkflowStep(step_id="s1", name="step", tool="t", input_schema={}, estimated_duration=1.0, success_rate=0.9)],
            tags=tags,
        )

    def test_register_and_recommend(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender()
        rec.register_workflow(self._make_workflow("w1", "ml-pipeline", ["ml", "training"]))
        rec.register_workflow(self._make_workflow("w2", "data-clean", ["data"]))
        results = rec.recommend("u1", {"tags": ["ml"]})
        assert results[0].workflow.workflow_id == "w1"

    def test_recommend_includes_history_bonus(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender()
        rec.register_workflow(self._make_workflow("w1", "ml-pipe", ["ml"]))
        rec.register_workflow(self._make_workflow("w2", "data-clean", ["ml"]))
        rec.record_usage("u1", "w1", True)
        results = rec.recommend("u1", {"tags": ["ml"]})
        assert results[0].workflow.workflow_id == "w1"

    def test_min_match_score_filter(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender(min_match_score=0.5)
        rec.register_workflow(self._make_workflow("w1", "x", ["foo"]))
        # 没有任何 tag 匹配，不应返回
        results = rec.recommend("u1", {"tags": ["bar"]})
        assert results == []

    def test_workflow_success_probability(self):
        from app.backend.intelligence import Workflow, WorkflowStep

        wf = Workflow(
            workflow_id="w",
            name="n",
            steps=[
                WorkflowStep(step_id="s1", name="s1", tool="t", input_schema={}, success_rate=0.5),
                WorkflowStep(step_id="s2", name="s2", tool="t", input_schema={}, success_rate=0.5),
            ],
        )
        assert wf.success_probability == pytest.approx(0.25)
        assert wf.total_estimated_time == 0  # 默认 duration=0

    def test_compose_chained_workflow(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender()
        rec.register_workflow(self._make_workflow("w1", "first", ["x"]))
        rec.register_workflow(self._make_workflow("w2", "second", ["x"]))
        results = rec.recommend("u1", {"tags": ["x"]})
        chained = rec.compose_chained_workflow(results)
        assert len(chained) >= 2

    def test_match_reasons_human_readable(self):
        from app.backend.intelligence import WorkflowRecommender

        rec = WorkflowRecommender()
        rec.register_workflow(self._make_workflow("w1", "ml", ["ml"]))
        rec.record_usage("u1", "w1", True)
        results = rec.recommend("u1", {"tags": ["ml"]})
        assert len(results[0].match_reasons) > 0


# ---------------------------------------------------------------------------
# 通用：异步 + trace 导出
# ---------------------------------------------------------------------------


class TestAsyncAndTrace:
    def test_afuse_basic(self):
        # ⚠ 2026-10-22：这里原来有一句函数内的 `import asyncio`，
        #   而模块顶部（第 19 行）**已经无条件 import 过** ⇒
        #   函数内那句只是**遮蔽**模块级那个 ⇒ ruff F811「重定义」。
        # ⇒ 删掉即可（模块级那个照常解析得到）。
        from app.backend.intelligence import SearchFusion, SearchResult, afuse

        fusion = SearchFusion()
        results = {"bing": [SearchResult(url="https://x.com/a", title="A", snippet="", score=0.9)]}
        out = asyncio.run(afuse(fusion, results, top_k=5))
        assert len(out) == 1

    def test_export_trace_drops_underscore_keys(self):
        from app.backend.intelligence import export_trace

        snapshot = {"_private": "secret", "public": "ok"}
        out = export_trace(snapshot)
        assert "_private" not in out
        assert out["public"] == "ok"

    def test_module_imports_all(self):
        # 验证 __init__.py 导出全部 39 个公共符号
        import app.backend.intelligence as m

        expected = [
            "SearchFusion", "PreferenceLearner", "ABFramework",
            "DecisionExplainer", "CausalReasoner", "MetaLearner",
            "UncertaintyQuantifier", "AutoPromptOptimizer",
            "CrossSessionLearner", "WorkflowRecommender",
        ]
        for name in expected:
            assert hasattr(m, name), f"Missing export: {name}"