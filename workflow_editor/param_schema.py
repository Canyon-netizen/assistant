"""工作流参数 Schema 定义。

定义工作流参数的 JSON Schema。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ParamSchema(BaseModel):
    """参数 Schema。"""
    name: str
    type: str = "string"  # string, number, boolean, array, object
    title: str = ""
    description: str = ""
    default: Any = None
    required: bool = False
    options: List[Any] = Field(default_factory=list)  # 枚举选项
    min_value: Optional[float] = None  # 数字类型最小值
    max_value: Optional[float] = None  # 数字类型最大值
    pattern: Optional[str] = None  # 字符串类型正则
    items: Optional[Dict[str, Any]] = None  # 数组类型元素定义
    properties: Optional[Dict[str, "ParamSchema"]] = None  # 对象类型属性


class NodeParamSchema(BaseModel):
    """节点参数 Schema。"""
    node_id: str
    params: Dict[str, ParamSchema] = Field(default_factory=dict)


class WorkflowParamSchema(BaseModel):
    """工作流参数 Schema。"""
    workflow_id: str
    inputs: Dict[str, ParamSchema] = Field(default_factory=dict)
    outputs: Dict[str, ParamSchema] = Field(default_factory=dict)


def get_default_schema_for_type(node_type: str) -> Dict[str, ParamSchema]:
    """获取节点类型的默认参数 Schema。"""
    schemas = {
        "trigger": {
            "cron": ParamSchema(
                name="cron",
                type="string",
                title="Cron 表达式",
                description="定时触发的时间表达式，如 0 8 * * *",
                default="0 8 * * *"
            ),
        },
        "skill": {
            "skill_name": ParamSchema(
                name="skill_name",
                type="string",
                title="Skill 名称",
                description="要调用的 Skill 名称",
                required=True
            ),
            "max_results": ParamSchema(
                name="max_results",
                type="number",
                title="最大结果数",
                default=10,
                min_value=1,
                max_value=100
            ),
        },
        "http": {
            "url": ParamSchema(
                name="url",
                type="string",
                title="请求 URL",
                description="HTTP 请求的 URL",
                required=True
            ),
            "method": ParamSchema(
                name="method",
                type="string",
                title="请求方法",
                description="HTTP 方法",
                default="GET",
                options=["GET", "POST", "PUT", "DELETE"]
            ),
            "headers": ParamSchema(
                name="headers",
                type="object",
                title="请求头",
                description="HTTP 请求头"
            ),
        },
        "condition": {
            "expression": ParamSchema(
                name="expression",
                type="string",
                title="条件表达式",
                description="用于判断的条件表达式",
                required=True
            ),
        },
        "parallel": {
            "max_parallel": ParamSchema(
                name="max_parallel",
                type="number",
                title="最大并行数",
                description="同时执行的最大分支数",
                default=4,
                min_value=1,
                max_value=10
            ),
        },
        "end": {
            "result": ParamSchema(
                name="result",
                type="object",
                title="结果",
                description="工作流输出的结果"
            ),
        },
    }
    return schemas.get(node_type, {})


def validate_params(params: Dict[str, Any], schema: Dict[str, ParamSchema]) -> List[str]:
    """验证参数是否符合 Schema。"""
    errors = []

    for name, param_schema in schema.items():
        value = params.get(name)

        # 检查必填
        if param_schema.required and value is None:
            errors.append(f"参数 {name} 是必填的")
            continue

        if value is None:
            continue

        # 类型检查
        if param_schema.type == "number":
            if not isinstance(value, (int, float)):
                errors.append(f"参数 {name} 应该是数字类型")
                continue
            if param_schema.min_value is not None and value < param_schema.min_value:
                errors.append(f"参数 {name} 不能小于 {param_schema.min_value}")
            if param_schema.max_value is not None and value > param_schema.max_value:
                errors.append(f"参数 {name} 不能大于 {param_schema.max_value}")

        elif param_schema.type == "string":
            if not isinstance(value, str):
                errors.append(f"参数 {name} 应该是字符串类型")
            elif param_schema.pattern:
                import re
                if not re.match(param_schema.pattern, value):
                    errors.append(f"参数 {name} 不符合格式要求")

        elif param_schema.type == "boolean":
            if not isinstance(value, bool):
                errors.append(f"参数 {name} 应该是布尔类型")

        elif param_schema.type == "array":
            if not isinstance(value, list):
                errors.append(f"参数 {name} 应该是数组类型")

        elif param_schema.type == "object":
            if not isinstance(value, dict):
                errors.append(f"参数 {name} 应该是对象类型")

        # 枚举检查
        if param_schema.options and value not in param_schema.options:
            errors.append(f"参数 {name} 必须是以下值之一: {param_schema.options}")

    return errors
