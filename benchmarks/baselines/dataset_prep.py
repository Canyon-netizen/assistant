"""基线数据集准备（G1）：50 题基线题目集生成/加载。

50 题分布：
- 20 题论文理解（paper）
- 20 题代码（code）
- 10 题数学（math）

每题包含：
- id, type, question, reference/answer, scoring 方式
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

_HERE = Path(__file__).resolve().parent
DEFAULT_PATH = _HERE.parent / "harness" / "questions.jsonl"


def load_baseline_questions(path: str = None) -> List[Dict[str, Any]]:
    """加载基线题目集。"""
    p = Path(path) if path else DEFAULT_PATH
    with open(p, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def filter_by_type(questions: List[Dict[str, Any]],
                   qtype: str) -> List[Dict[str, Any]]:
    """按题目类型筛选。"""
    return [q for q in questions if q.get("id", "").startswith(qtype)]


def get_question_stats(questions: List[Dict[str, Any]]) -> Dict[str, int]:
    """统计各类型题目数量。"""
    stats = {"paper": 0, "code": 0, "math": 0, "total": len(questions)}
    for q in questions:
        qid = q.get("id", "")
        for t in ["paper", "code", "math"]:
            if qid.startswith(t):
                stats[t] += 1
                break
    return stats


def validate_questions(questions: List[Dict[str, Any]]) -> List[str]:
    """验证题目格式，返回错误列表。"""
    errors = []
    required_fields = ["id", "type", "question", "scoring"]

    for i, q in enumerate(questions):
        for field in required_fields:
            if field not in q:
                errors.append(f"题目 {i}: 缺少字段 {field}")

        # scoring=exec 需要 test 字段
        if q.get("scoring") == "exec" and "test" not in q:
            errors.append(f"题目 {q.get('id')}: exec 模式需要 test 字段")

        # scoring=exact 需要 answer 字段
        if q.get("scoring") == "exact" and "answer" not in q:
            errors.append(f"题目 {q.get('id')}: exact 模式需要 answer 字段")

        # scoring=rubric 需要 reference 字段
        if q.get("scoring") == "rubric" and "reference" not in q:
            errors.append(f"题目 {q.get('id')}: rubric 模式需要 reference 字段")

    return errors


def create_sample_questions() -> List[Dict[str, Any]]:
    """创建示例题目（用于测试/验证）。"""
    return [
        # Paper 类型 (rubric)
        {"id": "paper-001", "type": "paper",
         "question": "解释 Attention 的计算复杂度及其优化方法",
         "reference": "O(n^2·d)，优化：FlashAttention/稀疏注意力/线性注意力",
         "scoring": "rubric"},
        {"id": "paper-002", "type": "paper",
         "question": "什么是 LLM 的上下文窗口扩展方法",
         "reference": "位置编码外推、RoPE、ALiBi、YaRN",
         "scoring": "rubric"},
        # Code 类型 (exec)
        {"id": "code-001", "type": "code",
         "question": "实现一个从 PDF 提取所有表格并输出 markdown 的函数",
         "test": "assert '|' in extract_tables('sample.pdf')",
         "scoring": "exec"},
        {"id": "code-002", "type": "code",
         "question": "实现一个计算两个向量的余弦相似度的函数",
         "test": "assert abs(cosine_similarity([1,0],[0,1]) - 0.0) < 1e-6",
         "scoring": "exec"},
        # Math 类型 (exact)
        {"id": "math-001", "type": "math",
         "question": "求解 x^3 - 6x^2 + 11x - 6 = 0",
         "answer": "1, 2, 3",
         "scoring": "exact"},
        {"id": "math-002", "type": "math",
         "question": "求导：d/dx (x^3 + 2x^2 - 5x + 1)",
         "answer": "3x^2 + 4x - 5",
         "scoring": "exact"},
    ]


if __name__ == "__main__":
    questions = load_baseline_questions()
    print(f"加载了 {len(questions)} 道题目")

    stats = get_question_stats(questions)
    print(f"统计: {stats}")

    errors = validate_questions(questions)
    if errors:
        print("验证错误:")
        for e in errors:
            print(f"  - {e}")
    else:
        print("验证通过 ✓")
