"""benchmarks.baselines - 基线评测模块（G1）。

包含：
- runner: 三组对比运行器
- scorer: 基线评分
- report: 报告生成
- dataset_prep: 数据集准备
"""
from benchmarks.baselines.runner import BaselineResult, load_questions, run_one, run_all
from benchmarks.baselines.scorer import compute_accuracy, compute_latency, compute_by_type, compute_gain
from benchmarks.baselines.report import generate_markdown, generate_json, compute_stats
from benchmarks.baselines.dataset_prep import load_baseline_questions, get_question_stats, validate_questions

__all__ = [
    "BaselineResult",
    "load_questions",
    "run_one",
    "run_all",
    "compute_accuracy",
    "compute_latency",
    "compute_by_type",
    "compute_gain",
    "generate_markdown",
    "generate_json",
    "compute_stats",
    "load_baseline_questions",
    "get_question_stats",
    "validate_questions",
]
