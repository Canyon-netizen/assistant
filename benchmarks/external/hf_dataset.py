"""HuggingFace 数据集加载（G-013）。

加载外部基准子集：GSM8K / GPQA-diamond。
"""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).parent / "data"


def load_gsm8k(n: int = 100, seed: int = 42) -> List[Dict[str, Any]]:
    """加载 GSM8K 小学数学推理数据集子集。

    Args:
        n: 题目数量
        seed: 随机种子

    Returns:
        [{"id": "gsm8k-0", "question": "...", "answer": "..."}]
    """
    path = DATA_DIR / "gsm8k-100.jsonl"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    # Mock 实现（无 HuggingFace 时返回）
    rng = random.Random(seed)
    return [
        {
            "id": f"gsm8k-{i}",
            "question": f"Sample math question {i}: 5 + 7 = ?",
            "answer": str(5 + 7),
        }
        for i in range(n)
    ]


def load_gpqa(n: int = 20, seed: int = 42) -> List[Dict[str, Any]]:
    """加载 GPQA-diamond 研究生级科学问答子集。

    Args:
        n: 题目数量
        seed: 随机种子

    Returns:
        [{"id": "gpqa-0", "question": "...", "answer": "..."}]
    """
    path = DATA_DIR / "gpqa-20.jsonl"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    # Mock 实现
    rng = random.Random(seed)
    return [
        {
            "id": f"gpqa-{i}",
            "question": f"Sample science question {i}: What is the speed of light?",
            "answer": "299,792,458 m/s",
        }
        for i in range(n)
    ]


def load_swe_lite() -> List[Dict[str, Any]]:
    """加载 SWE-bench-lite 代码修复子集（5 题）。"""
    path = DATA_DIR / "swe-lite-5.json"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    # Mock 实现
    return [
        {
            "id": "swe-1",
            "repo": "example/repo",
            "issue": "Fix login bug",
            "patch": "def login(): return True",
        },
    ]
