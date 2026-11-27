"""Pytest 配置：性能基准测试默认跳过

Usage:
    # 默认跳过（常规测试）
    pytest benchmarks/perf/

    # 手动运行基准测试
    pytest benchmarks/perf/ --bench -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 确保可以导入项目模块
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def pytest_addoption(parser):
    """添加 --bench 命令行选项。"""
    parser.addoption(
        "--bench",
        action="store_true",
        default=False,
        help="Run performance benchmarks (skipped by default)",
    )


def pytest_collection_modifyitems(config, items):
    """修改测试收集：默认跳过性能测试。"""
    if config.getoption("--bench"):
        # 运行时，取消跳过
        return

    skip_bench = pytest.mark.skip(reason="需要 --bench 选项才运行性能基准测试")
    for item in items:
        if "benchmarks/perf" in str(item.fspath):
            item.add_marker(skip_bench)
