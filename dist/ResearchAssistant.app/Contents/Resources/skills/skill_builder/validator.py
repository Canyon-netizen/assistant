"""
YAML Validator - YAML 格式校验与 Schema 定义

提供基于 JSON Schema 的实时校验功能，支持友好的错误提示。
"""

import yaml
import json
import re
from typing import Dict, Any, List, Tuple, Optional
from dataclasses import dataclass
from enum import Enum


class ValidationLevel(Enum):
    """校验级别"""
    SYNTAX = "syntax"
    SCHEMA = "schema"
    WARNING = "warning"


@dataclass
class ValidationError:
    """校验错误"""
    level: ValidationLevel
    path: str
    message: str
    line: Optional[int] = None
    suggestion: Optional[str] = None


class YAMLValidator:
    """YAML 校验器"""

    # 默认 Schema
    DEFAULT_SCHEMA = {
        "type": "object",
        "required": ["name", "version", "trigger", "response"],
        "properties": {
            "name": {
                "type": "string",
                "pattern": "^[a-z][a-z0-9-]*$",
                "minLength": 1,
                "maxLength": 64
            },
            "version": {
                "type": "string",
                "pattern": "^\\d+\\.\\d+\\.\\d+$"
            },
            "description": {
                "type": "string",
                "maxLength": 500
            },
            "trigger": {
                "type": "object",
                "required": ["type", "pattern"],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["keyword", "prefix", "regex", "event"]
                    },
                    "pattern": {
                        "type": "string",
                        "minLength": 1
                    },
                    "caseSensitive": {
                        "type": "boolean"
                    }
                }
            },
            "response": {
                "type": "object",
                "required": ["type", "template"],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["text", "markdown", "json", "html", "template"]
                    },
                    "template": {
                        "type": "string",
                        "minLength": 1
                    },
                    "fallback": {
                        "type": "string"
                    }
                }
            },
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["type"],
                    "properties": {
                        "type": {
                            "type": "string",
                            "enum": ["http", "python", "transform", "storage", "llm"]
                        },
                        "params": {
                            "type": "object"
                        },
                        "onError": {
                            "type": "string",
                            "enum": ["continue", "stop", "fallback"]
                        }
                    }
                }
            },
            "config": {
                "type": "object",
                "properties": {
                    "timeout": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 300
                    },
                    "retry": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 5
                    },
                    "sandbox": {
                        "type": "boolean"
                    }
                }
            }
        }
    }

    def __init__(self, schema: Optional[Dict[str, Any]] = None):
        self.schema = schema or self.DEFAULT_SCHEMA

    def validate(self, yaml_content: str) -> Tuple[bool, Optional[Dict[str, Any]], List[ValidationError]]:
        """
        校验 YAML 内容

        Returns:
            (is_valid, parsed_data, errors)
        """
        errors = []

        # 1. YAML 语法校验
        try:
            data = yaml.safe_load(yaml_content)
            if data is None:
                return False, None, [ValidationError(
                    level=ValidationLevel.SYNTAX,
                    path="root",
                    message="YAML 内容为空",
                    suggestion="请输入有效的 YAML 内容"
                )]
        except yaml.YAMLError as e:
            error_info = self._parse_yaml_error(str(e))
            return False, None, [error_info]

        # 2. Schema 校验
        schema_errors = self._validate_schema(data)
        if schema_errors:
            return False, data, schema_errors

        return True, data, []

    def _parse_yaml_error(self, error_str: str) -> ValidationError:
        """解析 YAML 语法错误"""
        line_match = re.search(r'line (\d+)', error_str)
        line = int(line_match.group(1)) if line_match else 1

        return ValidationError(
            level=ValidationLevel.SYNTAX,
            path="root",
            message=error_str,
            line=line,
            suggestion=self._get_syntax_suggestion(error_str)
        )

    def _validate_schema(self, data: Dict[str, Any]) -> List[ValidationError]:
        """Schema 校验"""
        errors = []

        # 校验必填字段
        required = self.schema.get("required", [])
        for field in required:
            if field not in data:
                errors.append(ValidationError(
                    level=ValidationLevel.SCHEMA,
                    path=field,
                    message=f"缺少必填字段: {field}",
                    suggestion=self._get_field_suggestion(field)
                ))

        # 校验 name
        if "name" in data:
            name = data["name"]
            if not re.match(r'^[a-z][a-z0-9-]*$', name):
                errors.append(ValidationError(
                    level=ValidationLevel.SCHEMA,
                    path="name",
                    message="名称格式不正确",
                    suggestion="名称只能包含小写字母、数字和连字符，且以字母开头"
                ))

        # 校验 version
        if "version" in data:
            version = data["version"]
            if not re.match(r'^\d+\.\d+\.\d+$', version):
                errors.append(ValidationError(
                    level=ValidationLevel.SCHEMA,
                    path="version",
                    message="版本号格式不正确",
                    suggestion="版本号应为 x.y.z 格式"
                ))

        # 校验 trigger
        if "trigger" in data:
            trigger = data["trigger"]
            if not isinstance(trigger, dict):
                errors.append(ValidationError(
                    level=ValidationLevel.SCHEMA,
                    path="trigger",
                    message="trigger 必须是对象",
                    suggestion="trigger 应为字典格式"
                ))
            else:
                if "type" not in trigger:
                    errors.append(ValidationError(
                        level=ValidationLevel.SCHEMA,
                        path="trigger.type",
                        message="缺少 trigger.type",
                        suggestion="请指定触发类型"
                    ))
                if "pattern" not in trigger:
                    errors.append(ValidationError(
                        level=ValidationLevel.SCHEMA,
                        path="trigger.pattern",
                        message="缺少 trigger.pattern",
                        suggestion="请指定触发模式"
                    ))

        # 校验 response
        if "response" in data:
            response = data["response"]
            if not isinstance(response, dict):
                errors.append(ValidationError(
                    level=ValidationLevel.SCHEMA,
                    path="response",
                    message="response 必须是对象",
                    suggestion="response 应为字典格式"
                ))
            else:
                if "type" not in response:
                    errors.append(ValidationError(
                        level=ValidationLevel.SCHEMA,
                        path="response.type",
                        message="缺少 response.type",
                        suggestion="请指定响应类型"
                    ))
                if "template" not in response:
                    errors.append(ValidationError(
                        level=ValidationLevel.SCHEMA,
                        path="response.template",
                        message="缺少 response.template",
                        suggestion="请指定响应模板"
                    ))

        return errors

    def _get_field_suggestion(self, field: str) -> str:
        """获取字段建议"""
        suggestions = {
            "name": "名称只能包含小写字母、数字和连字符",
            "version": "版本号格式应为 x.y.z",
            "trigger": "trigger 必须包含 type 和 pattern",
            "response": "response 必须包含 type 和 template"
        }
        return suggestions.get(field, "请检查字段格式")

    def _get_syntax_suggestion(self, error_str: str) -> str:
        """根据 YAML 错误提供修复建议"""
        error_lower = error_str.lower()
        if "mapping" in error_lower:
            return "检查缩进是否一致，确保使用空格而非制表符"
        if "found unexpected" in error_lower:
            return "检查是否有未闭合的引号或括号"
        if "could not found" in error_lower:
            return "检查是否有未定义的引用"
        return "检查 YAML 语法是否正确"

    def validate_field(self, field_path: str, value: Any) -> Tuple[bool, Optional[str]]:
        """单个字段的快速校验"""
        # 名称校验
        if field_path == "name":
            if not value:
                return False, "名称不能为空"
            if not re.match(r'^[a-z][a-z0-9-]*$', value):
                return False, "名称只能包含小写字母、数字和连字符"

        # 版本号校验
        if field_path == "version":
            if not value:
                return False, "版本号不能为空"
            if not re.match(r'^\d+\.\d+\.\d+$', value):
                return False, "版本号应为 x.y.z 格式"

        return True, None
