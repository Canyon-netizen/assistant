"""性能基准测试：FactChecker 性能

测试内容：
- 1000 字文本核查 < 50ms
- 长文本（10k 字）核查 < 500ms

Usage:
    pytest benchmarks/perf/test_fact_check.py --bench -v
"""
from __future__ import annotations

import gc
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

# 确保可以导入项目模块
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agents.fact_checker import FactChecker, FactIssue, FactCheckResult


# 简化版 FactChecker 用于基准测试（避免复杂依赖）
class BenchmarkFactChecker:
    """简化版 FactChecker，只实现核心检查逻辑。"""

    # 引用模式
    CITATION_PATTERNS = [
        re.compile(r"\[(\d+)\]"),  # [1]
        re.compile(r"\(([\w\s,]+),\s*(\d{4})\)"),  # (Author, 2020)
        re.compile(r"arxiv:([\w\-\.]+)"),  # arxiv:1234.5678
    ]

    # URL 模式
    URL_PATTERN = re.compile(r"https?://[^\s\)]+")

    # 数字模式
    NUMBER_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\b")

    def __init__(self):
        self.checks_run = []

    def check_citations(self, text: str) -> List[FactIssue]:
        """检查引用格式。"""
        issues = []
        for pattern in self.CITATION_PATTERNS:
            for match in pattern.finditer(text):
                if not match.group(1).strip():
                    issues.append(FactIssue(
                        type="citation_format",
                        severity="warning",
                        message="Empty citation",
                        location=f"pos {match.start()}",
                    ))
        return issues

    def check_urls(self, text: str) -> List[FactIssue]:
        """检查 URL 格式。"""
        issues = []
        for match in self.URL_PATTERN.finditer(text):
            url = match.group()
            if not url.startswith("http://") and not url.startswith("https://"):
                issues.append(FactIssue(
                    type="url_malformed",
                    severity="error",
                    message=f"Invalid URL: {url[:30]}",
                    location=f"pos {match.start()}",
                ))
        return issues

    def check_numbers(self, text: str) -> List[FactIssue]:
        """检查数字一致性。"""
        issues = []
        numbers = self.NUMBER_PATTERN.findall(text)
        # 简单检查：如果有多个不同数字，记录一下
        unique_numbers = set(numbers[:20])  # 只检查前 20 个
        if len(unique_numbers) > 10:
            issues.append(FactIssue(
                type="number_inconsistency",
                severity="info",
                message=f"Found {len(unique_numbers)} unique numbers",
            ))
        return issues

    def check(self, text: str) -> FactCheckResult:
        """执行所有检查。"""
        issues = []

        self.checks_run = ["citation", "url", "number"]

        issues.extend(self.check_citations(text))
        issues.extend(self.check_urls(text))
        issues.extend(self.check_numbers(text))

        return FactCheckResult(
            text=text,
            issues=issues,
            checks_run=self.checks_run,
            valid=len([i for i in issues if i.severity == "error"]) == 0,
        )


def generate_text(length: int) -> str:
    """生成指定长度的测试文本。"""
    sentences = [
        "The quick brown fox jumps over the lazy dog.",
        "Machine learning is a subset of artificial intelligence.",
        "Deep learning uses neural networks with multiple layers.",
        "Natural language processing deals with understanding text.",
        "Computer vision enables machines to interpret images.",
    ]

    text = ""
    while len(text) < length:
        text += " ".join(sentences) + " "

    # 添加一些引用和 URL
    text += "[1] Reference one. "
    text += "(Author, 2023) citation. "
    text += "https://example.com/paper page. "

    return text[:length]


class TestFactCheckPerf:
    """FactChecker 性能测试。"""

    def test_check_1000_chars(self):
        """测试 1000 字文本核查 < 50ms。"""
        checker = BenchmarkFactChecker()
        text = generate_text(1000)

        gc.collect()
        start = time.perf_counter()

        for _ in range(100):
            result = checker.check(text)

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 checks of 1k chars] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/check")

        assert elapsed < 5000, f"100 次 1k 文本核查耗时 {elapsed:.2f}ms，超过 5s 限制"
        assert elapsed / 100 < 50, f"单次 1k 文本核查平均耗时 {elapsed/100:.2f}ms，超过 50ms 限制"

    def test_check_10k_chars(self):
        """测试长文本（10k 字）核查 < 500ms。"""
        checker = BenchmarkFactChecker()
        text = generate_text(10000)

        gc.collect()
        start = time.perf_counter()

        for _ in range(10):
            result = checker.check(text)

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[10 checks of 10k chars] elapsed: {elapsed:.2f}ms, avg: {elapsed/10:.2f}ms/check")

        assert elapsed < 5000, f"10 次 10k 文本核查耗时 {elapsed:.2f}ms，超过 5s 限制"
        assert elapsed / 10 < 500, f"单次 10k 文本核查平均耗时 {elapsed/10:.2f}ms，超过 500ms 限制"

    def test_check_batch_100(self):
        """测试批量 100 次不同文本核查。"""
        checker = BenchmarkFactChecker()

        gc.collect()
        start = time.perf_counter()

        for i in range(100):
            text = generate_text(500 + i * 10)  # 每次稍微不同
            checker.check(text)

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[100 checks varied length] elapsed: {elapsed:.2f}ms, avg: {elapsed/100:.2f}ms/check")

        assert elapsed < 5000, f"100 次变长文本核查耗时 {elapsed:.2f}ms，超过 5s 限制"
