# Skill 开发指南（E-053）

## 什么是 Skill

Skill 是可被 LLM 调用的最小执行单元。每个 Skill：

- 一个 YAML 描述文件（schema、提示词、fallback）
- 一个 Python 实现文件（可选）

## 文件结构

```
skills/
├── skill_name.yaml        # 描述（必需）
├── skill_name.py          # 实现（可选）
└── tests/
    └── test_skill_name.py # 测试（推荐）
```

## YAML 模板

```yaml
name: <skill_name>
version: "1.0.0"
description: |
  一句话描述 + 适用场景

input_schema:
  type: object
  properties:
    param1:
      type: string
      description: "参数说明"
  required: [param1]

output_schema:
  type: object
  properties:
    result:
      type: string

failure_handling:
  retry_count: 2
  fallback: "降级行为描述"

external_commands: []
external_packages: []
```

## Python 实现

```python
"""skill_name.py — Skill 实现。"""
from __future__ import annotations
from typing import Any


def run(params: dict[str, Any]) -> dict[str, Any]:
    """Skill 入口点。"""
    param1 = params["param1"]
    # ... 业务逻辑 ...
    return {"result": "..."}


if __name__ == "__main__":
    # CLI 调试
    print(run({"param1": "test"}))
```

## 注册

把 `skill_name.yaml` 放到 `skills/` 目录即可。Router 自动发现。

## 测试

```python
# tests/test_skill_name.py
def test_skill_basic():
    from skills.skill_name import run
    out = run({"param1": "test"})
    assert "result" in out
```

## 提交规范

1. 在 `skills/tests/` 添加测试
2. 更新 `CHANGELOG.md`（通过 `scripts/changelog.py`）
3. PR 标题格式：`feat(skill): add <name>`

## 进阶

- 异步实现：实现 `async def arun(params)`
- 长任务：实现 `def stream(params)` 生成器
- 状态：使用 `core/context.py` 注入上下文