"""benchmarks.external — 外部基准锚定（G-013）。

子模块：
- hf_dataset: HuggingFace 数据集加载（GSM8K / GPQA）
- papers_with_code: Papers With Code 基准加载
- runner: 基准运行器
"""
from benchmarks.external.hf_dataset import (  # noqa: F401
    load_gsm8k,
    load_gpqa,
    load_swe_lite,
)
from benchmarks.external.papers_with_code import (  # noqa: F401
    load_pwc_benchmark,
    list_available_benchmarks,
)
from benchmarks.external.runner import (  # noqa: F401
    BenchmarkResult,
    ExternalBenchmarkRunner,
    run_external_suite,
)

__all__ = [
    "load_gsm8k",
    "load_gpqa",
    "load_swe_lite",
    "load_pwc_benchmark",
    "list_available_benchmarks",
    "BenchmarkResult",
    "ExternalBenchmarkRunner",
    "run_external_suite",
]
