"""外部基准运行器（G-013）。

运行外部基准评测并输出结果。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from benchmarks.external import hf_dataset, papers_with_code


@dataclass
class BenchmarkResult:
    """单题评测结果。"""
    qid: str
    score: float
    latency_ms: int
    mode: str
    prediction: str = ""


class ExternalBenchmarkRunner:
    """外部基准运行器。"""

    def __init__(
        self,
        scorer: Optional[Callable[[str, str], float]] = None,
    ):
        """初始化运行器。

        Args:
            scorer: 评分函数 (prediction, ground_truth) -> score
        """
        self.scorer = scorer or self._default_scorer

    @staticmethod
    def _default_scorer(prediction: str, ground_truth: str) -> float:
        """默认评分函数：精确匹配。"""
        pred = prediction.strip().lower()
        truth = ground_truth.strip().lower()
        return 1.0 if pred == truth else 0.0

    def run_gsm8k(
        self,
        n: int = 100,
        mode: str = "bare",
        predict_fn: Optional[Callable[[str], str]] = None,
    ) -> List[BenchmarkResult]:
        """运行 GSM8K 基准。

        Args:
            n: 题目数量
            mode: 运行模式（bare/rag/tools）
            predict_fn: 预测函数 (question) -> prediction
        """
        questions = hf_dataset.load_gsm8k(n)
        return self._run_suite(questions, mode, predict_fn)

    def run_gpqa(
        self,
        n: int = 20,
        mode: str = "bare",
        predict_fn: Optional[Callable[[str], str]] = None,
    ) -> List[BenchmarkResult]:
        """运行 GPQA 基准。"""
        questions = hf_dataset.load_gpqa(n)
        return self._run_suite(questions, mode, predict_fn)

    def run_swe_lite(
        self,
        mode: str = "bare",
        predict_fn: Optional[Callable[[str], str]] = None,
    ) -> List[BenchmarkResult]:
        """运行 SWE-bench-lite 基准。"""
        questions = hf_dataset.load_swe_lite()
        # 转换格式以适配通用运行
        for q in questions:
            q["question"] = q.get("issue", q.get("question", ""))
            q["answer"] = q.get("patch", "")
        return self._run_suite(questions, mode, predict_fn)

    def run_pwc(
        self,
        name: str = "swe-lite",
        mode: str = "bare",
        predict_fn: Optional[Callable[[str], str]] = None,
    ) -> List[BenchmarkResult]:
        """运行 Papers With Code 基准。"""
        questions = papers_with_code.load_pwc_benchmark(name)
        return self._run_suite(questions, mode, predict_fn)

    def _run_suite(
        self,
        questions: List[Dict[str, Any]],
        mode: str,
        predict_fn: Optional[Callable[[str], str]],
    ) -> List[BenchmarkResult]:
        """运行一组题目。"""
        results = []

        for q in questions:
            qid = q.get("id", "unknown")
            question = q.get("question", "")
            ground_truth = q.get("answer", "")

            start = time.time()
            try:
                if predict_fn:
                    prediction = predict_fn(question)
                else:
                    prediction = ""  # mock
            except Exception as e:
                prediction = f"ERROR: {e}"

            latency_ms = int((time.time() - start) * 1000)
            score = self.scorer(prediction, ground_truth)

            results.append(BenchmarkResult(
                qid=qid,
                score=score,
                latency_ms=latency_ms,
                mode=mode,
                prediction=prediction[:200],
            ))

        return results

    def summarize(self, results: List[BenchmarkResult]) -> Dict[str, Any]:
        """汇总结果。"""
        if not results:
            return {"accuracy": 0.0, "count": 0, "avg_latency_ms": 0}

        total = len(results)
        correct = sum(1 for r in results if r.score >= 1.0)
        avg_latency = sum(r.latency_ms for r in results) / total

        return {
            "accuracy": correct / total,
            "correct": correct,
            "count": total,
            "avg_latency_ms": avg_latency,
        }


def run_external_suite(
    suite: str,
    mode: str = "bare",
    out: str = "",
) -> Dict[str, Any]:
    """便捷函数：运行外部基准套件。"""
    runner = ExternalBenchmarkRunner()

    if suite == "gsm8k":
        results = runner.run_gsm8k(n=100, mode=mode)
    elif suite == "gpqa":
        results = runner.run_gpqa(n=20, mode=mode)
    elif suite == "swe-lite":
        results = runner.run_swe_lite(mode=mode)
    else:
        results = runner.run_pwc(suite, mode=mode)

    summary = runner.summarize(results)

    if out:
        Path(out).write_text(
            json.dumps([{"qid": r.qid, "score": r.score, "latency_ms": r.latency_ms}
                       for r in results], ensure_ascii=False),
            encoding="utf-8",
        )

    return summary
