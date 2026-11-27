# Agent 开发指南（E-055）

## 什么是 Agent

Agent 是高级推理单元，比 Skill 更复杂：

- 多步决策
- 状态保持
- 工具调用

## Agent 类型

| Agent | 职责 | 文件 |
|-------|------|------|
| Orchestrator | 主入口，调度其他 agent | `agents/orchestrator.py` |
| Designer | 设计反馈 | `agents/designer/` |
| Gate | 评分 / 过滤 | `agents/gate.py` |
| FactChecker | 事实核查 | `agents/fact_checker.py` |
| CoT | 思维链推理 | `agents/cot.py` |
| ReAct | 推理 + 行动循环 | `agents/react.py` |
| Plan-Execute | 计划执行 | `agents/plan_execute.py` |
| Self-Reflection | 自我反思 | `agents/self_reflection.py` |

## 自定义 Agent

```python
"""agents/my_agent.py — 自定义 Agent 示例。"""
from __future__ import annotations
from typing import Any

from core.app import AppContext


class MyAgent:
    name = "my_agent"
    description = "做什么"

    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    async def run(self, task: str, **kwargs: Any) -> dict[str, Any]:
        # 1. 准备
        # 2. 推理（可用 LLM）
        # 3. 行动（调用 Skill）
        # 4. 反思
        return {"result": "..."}
```

## 注册

在 `core/app.py::AppContext` 中组装：

```python
ctx = AppContext()
ctx.register_agent("my_agent", MyAgent(ctx))
```

## 路由

Orchestrator 根据任务自动选择 Agent。也可显式指定：

```python
result = await ctx.agents["my_agent"].run(task="...")
```

## 单元测试

```python
# agents/tests/test_my_agent.py
import pytest
from core.app import AppContext


@pytest.mark.asyncio
async def test_my_agent():
    ctx = AppContext()
    agent = MyAgent(ctx)
    out = await agent.run(task="test")
    assert "result" in out
```

## 提交规范

1. 在 `agents/` 添加实现
2. 在 `agents/tests/` 添加测试（至少 5 个）
3. 更新 `CHANGELOG.md`
4. PR 标题：`feat(agent): add <name>`