"""Papers With Code 基准加载（G-013）。

加载 Papers With Code 评测子集。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

DATA_DIR = Path(__file__).parent / "data"


def load_pwc_benchmark(name: str = "swe-lite") -> List[Dict[str, Any]]:
    """加载 Papers With Code 基准子集。

    Args:
        name: 基准名称（默认 swe-lite）

    Returns:
        [{"id": "...", "task": "...", "question": "...", "answer": "..."}]
    """
    path = DATA_DIR / f"pwc-{name}.jsonl"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    # Mock 实现
    if name == "swe-lite":
        return [
            {
                "id": "pwc-swe-1",
                "task": "code_completion",
                "question": "def add(a, b):\n    return",
                "answer": "a + b",
            },
            {
                "id": "pwc-swe-2",
                "task": "bug_fix",
                "question": "def divide(a, b):\n    return a / b",
                "answer": "a / b if b != 0 else None",
            },
        ]
    return []


def list_available_benchmarks() -> List[str]:
    """列出可用的 Papers With Code 基准。"""
    benchmarks = []
    for f in DATA_DIR.glob("pwc-*.jsonl"):
        benchmarks.append(f.stem.replace("pwc-", ""))
    if not benchmarks:
        benchmarks = ["swe-lite"]
    return benchmarks
