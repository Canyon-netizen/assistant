# Agents Framework

> **多智能体编排组件**——参考 dpr `astro-src/lib/agents/` 设计，Python 重新实现。

## 模块

| 模块 | 职责 | LLM 依赖 |
|---|---|---|
| [gate.py](gate.py) | 阈值分桶（promote/candidate/skip/reject） | ❌ 纯规则 |
| [fact_checker.py](fact_checker.py) | 引用 / 数字 / URL / 元数据一致性校验 | ❌ 纯规则 |
| `designer.py` | 生成 3-8 proposals | 🔜 需要 LLM |
| `feedback.py` | 多 persona 评分 | 🔜 需要 LLM |
| `modifier.py` | 写 deliverables | 🔜 需要 LLM |
| `orchestrator.py` | 串联 4 个 agent | 🔜 需要 LLM |

## Gate

```python
from agents.gate import Gate, GatePolicy

gate = Gate(policy=GatePolicy(
    promote_threshold=9.0,
    candidate_threshold=7.0,
    skip_threshold=5.0,
))
candidates = [
    {"id": "p1", "title": "...", "score": 9.5, "confidence": 0.9},
    {"id": "p2", "title": "...", "score": 7.2, "confidence": 0.6},
    {"id": "p3", "title": "...", "score": 3.0, "confidence": 0.3},
]
result = gate.decide(candidates)
result.promoted()  # [p1]
result.buckets["candidate"]  # [p2]
result.buckets["reject"]  # [p3]
```

CLI:
```bash
echo '{"candidates":[{"id":"p1","score":9.5}]}' | python3 -m agents.gate
```

## Fact-Checker

```python
from agents.fact_checker import FactChecker

fc = FactChecker()
result = fc.check(
    text="Recent paper (Smith et al., 2024) shows...",
    context={
        "paper_authors": ["Jane Doe", "John Smith"],
        "paper_date": "2024-03-15",
        "abstract_numbers": {"100", "92.5"},
    },
)
result.valid  # True / False
result.errors()  # [FactIssue(type=..., severity='error')]
```

CLI:
```bash
echo '{"text":"See arxiv:2403.12345 and https://example.com/paper","context":{}}' | \
  python3 -m agents.fact_checker
```

## 与 dpr 关系

dpr 已有的对应模块（TS 实现，迭代 60+）：
- `gate.ts` / `gate-policy.ts` → 本项目 `gate.py`（功能对齐 + 简化）
- (无对应) → 本项目 `fact_checker.py`（**新增**，dpr 没有）

---

*生成于：2026-09-19*