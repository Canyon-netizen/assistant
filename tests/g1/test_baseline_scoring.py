"""G1 基线评分 + 报告 + 数据集测试。"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest


# ────────── scorer ──────────


class TestScorerAccuracy:
    def test_compute_accuracy_empty(self):
        """空集的均值是**无定义**，不是 0.0。

        ⚠ 这条原来断言 `== 0.0`，把「一题都没测过」钉成了「准确率 0%」。
        同包里两个姊妹函数早就表达了相反的约定：
          · compute_by_type([]) 返回 {}（用「不存在」表示「没测」）
          · runner.summarize([])  返回「无可计分结果」
        唯独 compute_accuracy 返回 0.0，CLI 于是对一份 50/50 全 dry-run
        的产物打印「准确率: 0.0%」（2026-10-01 实测）。
        「全错」和「没测」对读者是两条相反的行动指令，必须能区分。
        """
        from benchmarks.baselines.scorer import compute_accuracy
        assert compute_accuracy([]) is None

    def test_compute_accuracy_全未评测也是None(self):
        """有题、但一道都没被评测过 —— 同样是无定义。"""
        from benchmarks.baselines.scorer import compute_accuracy
        data = [{"qid": "paper-001", "score": None, "error": "judge_unavailable"},
                {"qid": "paper-002", "score": None, "error": "dry_run"}]
        assert compute_accuracy(data) is None

    def test_compute_accuracy_实测0分仍然是0(self):
        """反向自证：真正答错的题必须还能算出 0.0，不能被当成「没测」跑掉。"""
        from benchmarks.baselines.scorer import compute_accuracy
        data = [{"qid": "code-001", "score": 0.0, "error": ""},
                {"qid": "code-002", "score": 1.0, "error": ""}]
        assert abs(compute_accuracy(data) - 0.5) < 1e-9

    def test_compute_accuracy_single(self):
        from benchmarks.baselines.scorer import compute_accuracy
        assert compute_accuracy([{"score": 0.8}]) == 0.8

    def test_compute_accuracy_average(self):
        from benchmarks.baselines.scorer import compute_accuracy
        results = [{"score": 1.0}, {"score": 0.5}, {"score": 0.0}]
        assert abs(compute_accuracy(results) - 0.5) < 1e-9

    def test_compute_accuracy_skip_none(self):
        from benchmarks.baselines.scorer import compute_accuracy
        results = [{"score": 0.8}, {"score": None}, {"score": 0.2}]
        # None values are skipped in scorer
        assert abs(compute_accuracy(results) - 0.5) < 1e-9

    def test_load_results_jsonl(self, tmp_path):
        from benchmarks.baselines.scorer import load_results
        p = tmp_path / "results.jsonl"
        p.write_text('{"score": 0.5}\n{"score": 0.9}\n', encoding="utf-8")
        results = load_results(str(p))
        assert len(results) == 2
        assert results[0]["score"] == 0.5


class TestScorerByType:
    def test_compute_by_type(self):
        from benchmarks.baselines.scorer import compute_by_type
        # compute_by_type 使用 qid 前缀分组（paper-*/code-*/math-*）
        results = [
            {"qid": "paper-001", "score": 1.0},
            {"qid": "paper-002", "score": 0.5},
            {"qid": "code-001", "score": 0.0},
        ]
        by_type = compute_by_type(results)
        assert "paper" in by_type
        assert "code" in by_type
        assert abs(by_type["paper"] - 0.75) < 1e-9
        assert by_type["code"] == 0.0

    def test_compute_by_type_empty(self):
        from benchmarks.baselines.scorer import compute_by_type
        assert compute_by_type([]) == {}


class TestScorerGain:
    def test_compute_gain(self):
        from benchmarks.baselines.scorer import compute_gain
        gain, desc = compute_gain(0.4, 0.7)
        # (0.7-0.4)/0.4 * 100 = 75.0
        assert abs(gain - 75.0) < 1e-9
        assert "+" in desc

    def test_compute_gain_zero_baseline(self):
        """基线实测 0% 时相对增益**无定义**（(x-0)/0）。

        ⚠ 这条原来断言 `gain == 0.0`，而同一行的 `desc == "N/A"`
        恰恰说明实现自己承认无定义 —— 一个函数在两个槽位上
        同时说「无定义」和「增益是 0」，自相矛盾。
        而「增益 0%」会被读成「加了框架之后成绩没变」，
        真相是「分母是 0，什么都算不出来」。
        """
        from benchmarks.baselines.scorer import compute_gain
        gain, desc = compute_gain(0.0, 0.5)
        assert gain is None
        assert desc == "N/A"

    def test_compute_gain_未评测的两侧都不算(self):
        """None（没测过）和 0.0（测了但是 0 分）必须都归到「无定义」，
        但**不能**都归到 0.0 —— 后者会被读成「加了框架没变化」。"""
        from benchmarks.baselines.scorer import compute_gain
        assert compute_gain(None, 0.5) == (None, "N/A")
        assert compute_gain(0.5, None) == (None, "N/A")
        assert compute_gain(0.0, None) == (None, "N/A")


# ────────── report ──────────


class TestReportGeneration:
    def test_compute_stats_empty(self):
        """空输入的 accuracy 是 None（且必须带齐覆盖率字段）。

        ⚠ 这条原来断言 `== 0.0`，下游 format_table 用 `%.1f%%` 格式化它，
        于是报告里出现「| 裸模型 | 0/50 | 0.0% |」——「0/50 被评测」
        和「平均分 0.0%」在同一行互相打脸（2026-10-01 实测）。
        另外旧实现连 total/evaluated 都不返回，调用方无法区分
        「没有数据」和「有数据但全未评测」。
        """
        from benchmarks.baselines.report import compute_stats
        stats = compute_stats([])
        assert stats["accuracy"] is None
        for k in ("total", "evaluated", "unevaluated", "coverage",
                  "unevaluated_reasons"):
            assert k in stats, "compute_stats([]) 缺字段 %s" % k
        assert stats["total"] == 0 and stats["evaluated"] == 0

    def test_compute_stats_basic(self):
        from benchmarks.baselines.report import compute_stats
        results = [
            {"id": "p1", "type": "paper", "score": 0.8, "latency_ms": 1000},
            {"id": "c1", "type": "code", "score": 0.4, "latency_ms": 500},
        ]
        stats = compute_stats(results)
        assert abs(stats["accuracy"] - 0.6) < 1e-9

    def test_generate_markdown(self):
        from benchmarks.baselines.report import generate_markdown
        bare = {"accuracy": 0.5, "latency_ms": 1000, "by_type": {}}
        md = generate_markdown(bare=bare)
        assert isinstance(md, str)
        assert "0.5" in md or "50" in md or "baseline" in md.lower()

    def test_generate_json(self):
        from benchmarks.baselines.report import generate_json
        bare = {"accuracy": 0.5, "latency_ms": 1000, "by_type": {}}
        data = generate_json(bare=bare)
        assert isinstance(data, dict)
        assert "bare" in data
        assert abs(data["bare"]["accuracy"] - 0.5) < 1e-9


# ────────── dataset_prep ──────────


class TestDatasetPrep:
    def test_load_baseline_questions(self):
        from benchmarks.baselines.dataset_prep import load_baseline_questions
        questions = load_baseline_questions()
        assert len(questions) >= 10
        for q in questions:
            assert "id" in q
            assert "type" in q
            assert "question" in q

    def test_filter_by_type(self):
        from benchmarks.baselines.dataset_prep import (
            load_baseline_questions, filter_by_type,
        )
        all_q = load_baseline_questions()
        papers = filter_by_type(all_q, "paper")
        assert all(q["type"] == "paper" for q in papers)
        assert len(papers) >= 1

    def test_question_distribution(self):
        from benchmarks.baselines.dataset_prep import (
            load_baseline_questions, get_question_stats,
        )
        all_q = load_baseline_questions()
        dist = get_question_stats(all_q)
        # get_question_stats 返回 {'code': 20, 'math': 10, 'paper': 20, 'total': 50}
        # 排除 total 键后求和应等于题目数
        type_counts = {k: v for k, v in dist.items() if k != "total"}
        assert sum(type_counts.values()) == len(all_q)
        assert all(v >= 1 for v in type_counts.values())


# ────────── runner ──────────


class TestBaselineRunner:
    def test_dry_run_returns_dry_run_marker(self):
        from benchmarks.baselines.runner import run_one, load_questions

        class _DryLLM:
            model = "dry-run"

            def chat(self, prompt, **_):
                return "DRY RUN"

        questions = load_questions()
        assert len(questions) > 0
        r = run_one(questions[0], mode="bare", llm=_DryLLM(), dry_run=True)
        assert r.answer == "DRY RUN"
        assert r.mode == "bare"
        assert r.model == "dry-run"

    def test_dry_run_skips_scoring(self):
        from benchmarks.baselines.runner import run_one, load_questions

        class _DryLLM:
            model = "dry-run"

            def chat(self, prompt, **_):
                return "DRY RUN"

        questions = load_questions()
        r = run_one(questions[0], mode="bare", llm=_DryLLM(), dry_run=True)
        # ⚠ 这里原本断言 0.0，但同一行的注释写的就是「dry-run 不计分」。
        # 「没打分」和「打了 0 分」是两件事：前者是 None，
        # 后者会被算进覆盖率和平均分。0.0 只能表示「测了、答错」。
        assert r.score is None
        assert r.error == "dry_run"

    def test_real_mode_calls_llm(self):
        """真实模式下 LLM 应被调用，并返回非空答案。"""
        from benchmarks.baselines.runner import run_one, load_questions

        class _MockLLM:
            model = "mock-model"

            def chat(self, system, user):
                return f"answer for: {user[:50]}"

        questions = load_questions()
        r = run_one(questions[0], mode="bare", llm=_MockLLM(), dry_run=False)
        assert r.answer != ""
        assert "answer for:" in r.answer

    def test_llm_exception_graceful(self):
        """LLM 抛异常时 run_one 返回 error 而不抛。"""
        from benchmarks.baselines.runner import run_one, load_questions

        class _BrokenLLM:
            model = "broken"

            def chat(self, *args, **kwargs):
                raise RuntimeError("LLM unavailable")

        questions = load_questions()
        r = run_one(questions[0], mode="bare", llm=_BrokenLLM(), dry_run=False)
        assert r.error != ""
        assert r.answer == ""


# ────────── runner mode switching ──────────


class TestBuildPrompt:
    """⚠ 2026-10-02 三条断言都按新契约改了，逐条理由：

    1. `test_bare_mode_just_question`：契约从「返回 str」变成
       「返回 (prompt, retrieval)」。**意图不变** —— bare 模式下
       prompt 仍然就是原问题，retrieval 是 ""（与检索无关）。
    2. `test_rag_mode_returns_string`：原来断言 `isinstance(prompt, str)`。
       **这条是在钉缺陷** —— 它的 docstring 自己写着
       「rag 模式可能注入 context（无索引时降级为 bare）」，
       也就是知道有降级；而「只返回一个 str」正是让降级**无法上报**的
       那道约束：调用方拿不到第二个值，就只能假设条件生效了。
       保留原意图（rag 的 prompt 一定含原问题），但把"必须是 str"
       换成"必须如实报告检索情况"。
    3. `test_unknown_mode_raises`：不受影响。
    """

    def test_bare_mode_just_question(self):
        from benchmarks.baselines.runner import _build_prompt
        question = {"question": "test question"}
        prompt, retrieval = _build_prompt(question, "bare")
        assert prompt == "test question"
        assert retrieval == "", "bare 模式与检索无关，不该声称检索结果"

    def test_rag_mode_包含原问题并如实报告检索情况(self):
        from benchmarks.baselines.runner import _build_prompt
        question = {"question": "test question"}
        prompt, retrieval = _build_prompt(question, "rag")
        # 包含原始问题（可能被 context 包裹）—— 这是这条用例真正的意图
        assert "test question" in prompt
        assert retrieval in ("ok", "empty"), (
            "检索情况必须是三态之一，不能凭空多出第四种：%r" % retrieval)

    def test_rag_没拿到上下文时绝不能报ok(self):
        """这是本轮修的缺陷本体：静默退化成 bare 却不记账。

        桩掉 indexer.search.retrieve 返回空串（= 检索一条都没召回），
        断言 retrieval == "empty" 而不是 "ok"。
        """
        from benchmarks.baselines import runner
        import indexer.search as S

        orig = S.retrieve
        S.retrieve = lambda q, top_k=5: ""
        try:
            prompt, retrieval = runner._build_prompt(
                {"question": "test question"}, "rag")
        finally:
            S.retrieve = orig
        assert retrieval == "empty", (
            "检索无结果却报 ok —— 表格上的 RAG 数字会其实是裸模型的")
        assert prompt == "test question", "降级时 prompt 应该就是原问题"

    def test_rag_有上下文时报告ok(self):
        from benchmarks.baselines import runner
        import indexer.search as S

        orig = S.retrieve
        S.retrieve = lambda q, top_k=5: "[1] 《某论文》\n正文片段"
        try:
            prompt, retrieval = runner._build_prompt(
                {"question": "test question"}, "rag")
        finally:
            S.retrieve = orig
        assert retrieval == "ok"
        assert "某论文" in prompt

    def test_unknown_mode_raises(self):
        from benchmarks.baselines.runner import _build_prompt
        with pytest.raises(ValueError):
            _build_prompt({"question": "x"}, "unknown")