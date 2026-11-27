"""G6 外部基准测试（8 用例）。"""
import pytest


class TestHFDataset:
    """HuggingFace 数据集加载测试。"""

    def test_load_gsm8k(self):
        """加载 GSM8K 子集。"""
        from benchmarks.external import load_gsm8k
        data = load_gsm8k(n=10)
        assert len(data) == 10
        assert all("id" in d and "question" in d for d in data)

    def test_load_gpqa(self):
        """加载 GPQA 子集。"""
        from benchmarks.external import load_gpqa
        data = load_gpqa(n=5)
        assert len(data) == 5
        assert all("id" in d and "question" in d for d in data)

    def test_load_swe_lite(self):
        """加载 SWE-lite 子集。"""
        from benchmarks.external import load_swe_lite
        data = load_swe_lite()
        assert len(data) > 0


class TestPapersWithCode:
    """Papers With Code 基准测试。"""

    def test_load_pwc_benchmark(self):
        """加载 PWC 基准。"""
        from benchmarks.external import load_pwc_benchmark
        data = load_pwc_benchmark("swe-lite")
        assert isinstance(data, list)

    def test_list_available_benchmarks(self):
        """列出可用基准。"""
        from benchmarks.external import list_available_benchmarks
        benchmarks = list_available_benchmarks()
        assert isinstance(benchmarks, list)


class TestRunner:
    """基准运行器测试。"""

    def test_runner_init(self):
        """运行器初始化。"""
        from benchmarks.external import ExternalBenchmarkRunner
        runner = ExternalBenchmarkRunner()
        assert runner is not None

    def test_summarize(self):
        """结果汇总。"""
        from benchmarks.external import ExternalBenchmarkRunner, BenchmarkResult
        runner = ExternalBenchmarkRunner()
        results = [
            BenchmarkResult("q1", 1.0, 100, "bare"),
            BenchmarkResult("q2", 0.0, 200, "bare"),
            BenchmarkResult("q3", 1.0, 150, "bare"),
        ]
        summary = runner.summarize(results)
        assert summary["accuracy"] == pytest.approx(2/3)
        assert summary["count"] == 3

    def test_default_scorer(self):
        """默认评分函数。"""
        from benchmarks.external import ExternalBenchmarkRunner
        runner = ExternalBenchmarkRunner()
        assert runner._default_scorer("42", "42") == 1.0
        assert runner._default_scorer("42", "43") == 0.0
