"""agents.designer.schema — JSON Schema 输出校验 (C-044-1)。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class ValidationResult:
    valid: bool
    data: Any = None
    errors: List[str] = None
    raw: str = ""

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid,
            "data": self.data,
            "errors": list(self.errors),
            "raw": self.raw,
        }


class SchemaField:
    """字段类型定义。"""

    def __init__(
        self,
        type: str,
        required: bool = True,
        description: str = "",
        enum: Optional[List[Any]] = None,
        min_value: Optional[float] = None,
        max_value: Optional[float] = None,
        items_type: Optional[str] = None,
    ) -> None:
        self.type = type
        self.required = required
        self.description = description
        self.enum = enum
        self.min_value = min_value
        self.max_value = max_value
        self.items_type = items_type


class Schema:
    """结构化输出 schema。"""

    def __init__(self, fields: Dict[str, SchemaField]) -> None:
        self.fields = fields

    def to_json_schema(self) -> Dict[str, Any]:
        """转为标准 JSON Schema 描述(供 LLM prompt 使用)。"""
        properties: Dict[str, Any] = {}
        required = []
        for name, field in self.fields.items():
            prop: Dict[str, Any] = {"type": field.type}
            if field.description:
                prop["description"] = field.description
            if field.enum:
                prop["enum"] = field.enum
            if field.min_value is not None:
                prop["minimum"] = field.min_value
            if field.max_value is not None:
                prop["maximum"] = field.max_value
            if field.type == "array" and field.items_type:
                prop["items"] = {"type": field.items_type}
            properties[name] = prop
            if field.required:
                required.append(name)
        return {
            "type": "object",
            "properties": properties,
            "required": required,
        }

    def to_prompt(self) -> str:
        """转 prompt 文本(直接喂给 LLM)。"""
        lines = ["严格按以下 JSON Schema 输出(其他字段不允许):"]
        lines.append(json.dumps(self.to_json_schema(), ensure_ascii=False, indent=2))
        lines.append("\n要求:")
        lines.append("- 只输出合法 JSON")
        lines.append("- 必填字段不能缺失")
        lines.append("- 字段类型必须匹配")
        return "\n".join(lines)


class SchemaValidator:
    """校验 LLM 输出是否符合 schema。"""

    JSON_BLOCK_PATTERN = re.compile(r"\{.*\}", re.DOTALL)

    def __init__(self, schema: Schema) -> None:
        self.schema = schema

    def extract_json(self, text: str) -> Optional[str]:
        """从文本里提取 JSON(容忍 ```json 围栏)。"""
        text = text.strip()
        if text.startswith("```"):
            # 去掉代码块围栏
            text = re.sub(r"^```(?:json)?\s*\n?", "", text)
            text = re.sub(r"\n?\s*```\s*$", "", text)
        # 尝试直接 parse
        try:
            json.loads(text)
            return text
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        # 找第一个 {...} 块
        m = self.JSON_BLOCK_PATTERN.search(text)
        return m.group(0) if m else None

    def validate(self, raw: str) -> ValidationResult:
        """校验原始文本。"""
        json_str = self.extract_json(raw)
        if not json_str:
            return ValidationResult(
                valid=False, errors=["no valid JSON found"], raw=raw,
            )
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            return ValidationResult(
                valid=False, errors=[f"JSON parse error: {e}"], raw=raw,
            )
        if not isinstance(data, dict):
            return ValidationResult(
                valid=False, errors=["root must be object"], data=data, raw=raw,
            )
        errors: List[str] = []
        for name, field in self.schema.fields.items():
            if name not in data:
                if field.required:
                    errors.append(f"missing required field: {name}")
                continue
            value = data[name]
            if not self._check_type(value, field, name):
                errors.append(f"field '{name}' type mismatch: expected {field.type}")
            if field.enum and value not in field.enum:
                errors.append(f"field '{name}' value {value} not in enum {field.enum}")
            if field.min_value is not None and isinstance(value, (int, float)) and value < field.min_value:
                errors.append(f"field '{name}' below min {field.min_value}")
            if field.max_value is not None and isinstance(value, (int, float)) and value > field.max_value:
                errors.append(f"field '{name}' above max {field.max_value}")
        return ValidationResult(
            valid=not errors,
            data=data if not errors else None,
            errors=errors,
            raw=raw,
        )

    @staticmethod
    def _check_type(value: Any, field: SchemaField, name: str) -> bool:
        if field.type == "string":
            return isinstance(value, str)
        if field.type == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if field.type == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if field.type == "boolean":
            return isinstance(value, bool)
        if field.type == "array":
            if not isinstance(value, list):
                return False
            if field.items_type:
                return all(
                    SchemaValidator._check_type(v, SchemaField(type=field.items_type), name)
                    for v in value
                )
            return True
        if field.type == "object":
            return isinstance(value, dict)
        return True