"""运行参数的类型契约：元数据、HTTP 和引擎共用，科研标识不按内容猜类型。"""
from __future__ import annotations

import copy
import json
import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List

_ALIASES = {"list": "array", "int": "integer", "float": "number",
            "bool": "boolean", "str": "string"}
_TYPES = {"string", "integer", "number", "boolean", "array", "object"}
_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_MAX_SAFE_INTEGER = 2**53 - 1


class ParameterError(ValueError):
    """字段错误只返回原因，不回显可能含凭证或私有路径的输入值。"""
    def __init__(self, errors: Dict[str, str]):
        self.errors = errors
        super().__init__("工作流参数无效：" + "；".join(f"{k}: {v}" for k, v in errors.items()))


def parameter_metadata(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    """声明的 type 优先；旧模板按默认值推断，布尔不能被当成整数。"""
    out = []
    for name, declaration in (raw or {}).items():
        meta = declaration if isinstance(declaration, dict) else {"default": declaration}
        default = meta.get("default")
        kind = meta.get("type")
        if kind is None:
            kind = ("boolean" if isinstance(default, bool) else
                    "integer" if isinstance(default, int) else
                    "number" if isinstance(default, float) else
                    "array" if isinstance(default, list) else
                    "object" if isinstance(default, dict) else "string")
        kind = _ALIASES.get(kind, kind) if isinstance(kind, str) else kind
        if not isinstance(kind, str) or kind not in _TYPES:
            raise ParameterError({name: "模板声明了不支持的参数类型"})
        out.append({"name": name, "type": kind, "default": copy.deepcopy(default),
                    "description": meta.get("description", "")})
    return out


def _coerce(kind: str, value: Any) -> Any:
    if kind == "string":
        if not isinstance(value, str):
            raise ValueError("需要文本；数字化的标识无法恢复前导零，请重新提供原文")
        return value
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            text = value.strip().lower()
            if text in ("true", "1", "yes", "是"):
                return True
            if text in ("false", "0", "no", "否"):
                return False
        raise ValueError("需要 true 或 false")
    if kind in ("integer", "number"):
        if isinstance(value, bool):
            raise ValueError("需要整数" if kind == "integer" else "需要有限数值")
        if isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
            text = value.strip()
            if kind == "integer":
                try:
                    value = Decimal(text)
                except InvalidOperation as exc:
                    raise ValueError("需要有效整数") from exc
                if value.copy_abs() > _MAX_SAFE_INTEGER or value != value.to_integral_value():
                    raise ValueError("需要可精确表示的整数（绝对值不超过 2^53-1）")
                return int(value)
            value = int(text) if re.fullmatch(r"[+-]?\d+", text) else float(text)
        if not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError("需要整数" if kind == "integer" else "需要有限数值")
        if kind == "integer":
            if isinstance(value, float) and not value.is_integer():
                raise ValueError("需要整数，不能截断小数")
            if abs(value) > _MAX_SAFE_INTEGER:
                raise ValueError("需要可精确表示的整数（绝对值不超过 2^53-1）")
            return int(value)
        return value
    expected = list if kind == "array" else dict
    label = "JSON 数组" if kind == "array" else "JSON 对象"
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"需要{label}") from exc
    if not isinstance(value, expected):
        raise ValueError(f"需要{label}")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"需要有效的{label}，数值必须有限") from exc
    return copy.deepcopy(value)


def resolve_parameters(raw: Dict[str, Any], supplied: Any = None, *, require_values: bool = True) -> Dict[str, Any]:
    """合并默认值，只对已声明字段按其类型解析；保留既有扩展参数。

    字符串不强制转换或 trim；列表不按逗号切分，避免路径里的逗号变成两条。
    未提供且无默认值的可选字段保留 None。每次返回独立容器，避免运行间串值。
    定义保存只检查声明与默认值类型；执行时再要求必填字段有实际内容。
    """
    if supplied is None:
        supplied = {}
    if not isinstance(supplied, dict):
        raise ParameterError({"params": "需要参数对象"})
    out, errors = copy.deepcopy(supplied), {}
    for meta in parameter_metadata(raw):
        name, kind, default = meta["name"], meta["type"], meta["default"]
        value = supplied.get(name, default)
        declaration = raw[name]
        if require_values and isinstance(declaration, dict) and declaration.get('required') is True:
            empty = value is None or (isinstance(value, str) and not value.strip()) or (isinstance(value, (list, dict)) and not value)
            if empty:
                errors[name] = '必填参数没有实际内容，请明确提供'
                continue
        # 旧模板仅声明名字（{}）时没有类型证据，保留运行时原生值；
        # 显式 string 或有字符串默认值的科研标识仍必须是原文。
        if isinstance(declaration, dict) and declaration.get("type") is None and default is None:
            out[name] = copy.deepcopy(value)
            continue
        if value is None and default is None:
            out[name] = None
            continue
        try:
            out[name] = _coerce(kind, value)
        except (ValueError, OverflowError) as exc:
            errors[name] = str(exc)
    if errors:
        raise ParameterError(errors)
    return out
