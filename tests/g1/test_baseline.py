"""G1 基线数字测试：runner/scorer/report/dataset_prep 验证。

6 个测试用例：
1. runner 模块可导入
2. scorer 统计函数正常
3. report 生成 Markdown/JSON
4. dataset_prep 加载/验证题目
5. dry-run 模式跑通
6. 三模式结果格式一致
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent.parent


class TestG1Runner:
    def test_runner_importable(self):
        from benchmarks.baselines import runner
        assert runner is not None

    def test_baseline_result_dataclass(self):
        from benchmarks.baselines.runner import BaselineResult
        r = BaselineResult(
            qid="test-001", mode="bare", model="test",
            answer="test answer", latency_ms=100, score=0.8
        )
        assert r.qid == "test-001"
        assert r.score == 0.8


class TestG1Scorer:
    def test_scorer_importable(self):
        from benchmarks.baselines import scorer
        assert scorer is not None

    def test_compute_accuracy(self):
        from benchmarks.baselines.scorer import compute_accuracy
        results = [
            {"score": 0.8}, {"score": 0.9}, {"score": 0.7}
        ]
        assert compute_accuracy(results) == pytest.approx(0.8, rel=0.01)

    def test_compute_latency(self):
        from benchmarks.baselines.scorer import compute_latency
        results = [
            {"latency_ms": 100}, {"latency_ms": 200}, {"latency_ms": 300}
        ]
        assert compute_latency(results) == 200

    def test_compute_by_type(self):
        from benchmarks.baselines.scorer import compute_by_type
        results = [
            {"qid": "paper-001", "score": 0.8},
            {"qid": "code-001", "score": 0.9},
            {"qid": "math-001", "score": 0.7},
        ]
        stats = compute_by_type(results)
        assert stats["paper"] == pytest.approx(0.8, rel=0.01)
        assert stats["code"] == pytest.approx(0.9, rel=0.01)
        assert stats["math"] == pytest.approx(0.7, rel=0.01)

    def test_compute_gain(self):
        from benchmarks.baselines.scorer import compute_gain
        gain, desc = compute_gain(0.5, 0.6)
        assert gain == pytest.approx(20.0, rel=0.1)
        assert desc == "+20.0%"


class TestG1Report:
    def test_report_importable(self):
        from benchmarks.baselines import report
        assert report is not None

    def test_generate_markdown(self):
        from benchmarks.baselines.report import generate_markdown
        bare = {"accuracy": 0.5, "latency_ms": 200,
                "by_type": {"paper": 0.5, "code": 0.5, "math": 0.5}}
        md = generate_markdown(bare)
        assert "基线报告" in md
        assert "裸模型" in md

    def test_generate_json(self):
        from benchmarks.baselines.report import generate_json
        bare = {"accuracy": 0.5, "latency_ms": 200,
                "by_type": {}}
        js = generate_json(bare)
        assert "bare" in js
        assert js["bare"]["accuracy"] == 0.5


class TestG1Dataset:
    def test_dataset_prep_importable(self):
        from benchmarks.baselines import dataset_prep
        assert dataset_prep is not None

    def test_load_questions(self):
        from benchmarks.baselines.dataset_prep import load_baseline_questions
        questions = load_baseline_questions()
        assert len(questions) > 0

    def test_get_question_stats(self):
        from benchmarks.baselines.dataset_prep import get_question_stats
        questions = [
            {"id": "paper-001", "type": "paper"},
            {"id": "code-001", "type": "code"},
            {"id": "math-001", "type": "math"},
        ]
        stats = get_question_stats(questions)
        assert stats["paper"] == 1
        assert stats["code"] == 1
        assert stats["math"] == 1

    def test_validate_questions(self):
        from benchmarks.baselines.dataset_prep import validate_questions
        # 正确题目
        questions = [
            {"id": "test-001", "type": "paper", "question": "test?",
             "scoring": "rubric", "reference": "answer"}
        ]
        errors = validate_questions(questions)
        assert len(errors) == 0


class TestG1DryRun:
    def test_dry_run_mode(self):
        from benchmarks.baselines.runner import run_one, load_questions
        from dataclasses import asdict

        class MockLLM:
            model = "mock"

            def chat(self, prompt):
                return "mock response"

        questions = load_questions()
        if questions:
            q = questions[0]
            result = run_one(q, "bare", MockLLM(), dry_run=True)
            assert result.answer == "DRY RUN"
            # ⚠ 这里原本断言 0.0。dry-run 是「验证管线能跑通」，本来就不打分，
            # 记 0.0 会让汇总报出「覆盖 1/1（100%）· 平均分 0.0%」——
            # 一道没打分的题贡献了满分覆盖率和零分，自相矛盾。
            # score=None + error="dry_run" 才是「没测」。
            assert result.score is None
            assert result.error == "dry_run"


class TestG1Modes:
    def test_three_modes_consistent(self):
        from dataclasses import asdict
        from benchmarks.baselines.runner import BaselineResult
        # 验证三种模式返回结果格式一致
        for mode in ["bare", "rag", "tools"]:
            r = BaselineResult(
                qid="test-001", mode=mode, model="test",
                answer="test", latency_ms=100, score=0.5
            )
            assert r.mode == mode
            assert "qid" in asdict(r)
