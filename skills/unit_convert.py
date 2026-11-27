"""unit_convert skill — 常用单位换算（纯查表，零依赖）+ 复合单位表达式。"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict
import logging
logger = logging.getLogger(__name__)

try:
    import pint
    _UREG = pint.UnitRegistry()
    _PINT_AVAILABLE = True
except ImportError:
    _PINT_AVAILABLE = False

SKILL_NAME = "unit_convert"
SKILL_VERSION = "1.0.0"

# 每个单位映射到「基准单位的倍数」；温度因含偏移单独处理
_UNITS: Dict[str, Dict[str, float]] = {
    "length": {"m": 1.0, "km": 1000.0, "cm": 0.01, "mm": 0.001, "um": 1e-6,
               "nm": 1e-9, "mi": 1609.344, "yd": 0.9144, "ft": 0.3048, "in": 0.0254,
               "nmi": 1852.0, "ly": 9.4607304725808e15},
    "mass": {"kg": 1.0, "g": 0.001, "mg": 1e-6, "t": 1000.0, "lb": 0.45359237,
             "oz": 0.028349523125, "ct": 0.0002},
    "time": {"s": 1.0, "ms": 0.001, "us": 1e-6, "min": 60.0, "h": 3600.0,
             "day": 86400.0, "week": 604800.0, "year": 31557600.0},
    "area": {"m2": 1.0, "km2": 1e6, "cm2": 1e-4, "ha": 10000.0, "acre": 4046.8564224,
             "ft2": 0.09290304, "mi2": 2589988.110336},
    "volume": {"l": 1.0, "ml": 0.001, "m3": 1000.0, "cm3": 0.001, "gal_us": 3.785411784,
               "qt_us": 0.946352946, "floz_us": 0.0295735295625},
    "speed": {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "knot": 0.514444,
              "ft/s": 0.3048, "c": 299792458.0},
    "energy": {"j": 1.0, "kj": 1000.0, "cal": 4.184, "kcal": 4184.0, "wh": 3600.0,
               "kwh": 3.6e6, "ev": 1.602176634e-19, "btu": 1055.05585262},
    "power": {"w": 1.0, "kw": 1000.0, "mw": 1e6, "hp": 745.6998715823},
    "pressure": {"pa": 1.0, "kpa": 1000.0, "bar": 100000.0, "atm": 101325.0,
                 "mmhg": 133.322387415, "psi": 6894.757293168},
    "data": {"b": 1.0, "kb": 1000.0, "mb": 1e6, "gb": 1e9, "tb": 1e12,
             "kib": 1024.0, "mib": 1048576.0, "gib": 1073741824.0, "tib": 1099511627776.0},
}

_TEMPERATURE = {"c", "f", "k", "r"}

_POWER_RE = re.compile(r"^([a-zA-Z°]+)\s*\^?\s*(-?\d+)?$")


def _find(unit: str) -> tuple[str, str]:
    """返回 (category, canonical_unit)；找不到则抛错。"""
    key = unit.strip().lower().replace("°", "")
    if key in _TEMPERATURE:
        return "temperature", key
    for category, table in _UNITS.items():
        if key in table:
            return category, key
    raise ValueError(f"unknown unit: {unit!r}")


def _to_kelvin(value: float, unit: str) -> float:
    """温度统一先转 Kelvin，避免偏移量在换算式里被误当成比例。"""
    if unit == "c":
        return value + 273.15
    if unit == "f":
        return (value - 32.0) * 5.0 / 9.0 + 273.15
    if unit == "r":
        return value * 5.0 / 9.0
    return value


def _from_kelvin(value: float, unit: str) -> float:
    if unit == "c":
        return value - 273.15
    if unit == "f":
        return (value - 273.15) * 9.0 / 5.0 + 32.0
    if unit == "r":
        return value * 9.0 / 5.0
    return value


def _split_terms(expr: str) -> tuple[Counter, Counter]:
    """把 'kg*m/s^2' 拆成 (分子 Counter, 分母 Counter)。"""
    if "/" in expr:
        num_part, den_part = expr.split("/", 1)
    else:
        num_part, den_part = expr, ""
    num, den = Counter(), Counter()
    for part in num_part.split("*"):
        if part.strip():
            unit, power = _parse_power(part)
            num[unit] += power
    for part in den_part.split("*"):
        if part.strip():
            unit, power = _parse_power(part)
            den[unit] += power
    return num, den


def _parse_power(part: str) -> tuple[str, int]:
    """'s^2' → ('s', 2)；'m' → ('m', 1)。"""
    match = _POWER_RE.match(part.strip())
    if not match:
        raise ValueError(f"cannot parse unit term: {part!r}")
    unit, power = match.group(1), match.group(2)
    return unit.lower(), int(power) if power else 1


def _builtin_factor(expr: str) -> tuple[float, str]:
    """用内置表计算复合单位相对基准的倍数与量纲签名。"""
    num, den = _split_terms(expr)
    factor, dims = 1.0, Counter()
    for unit, power in num.items():
        category, key = _find(unit)
        factor *= _UNITS[category][key] ** power
        dims[category] += power
    for unit, power in den.items():
        category, key = _find(unit)
        factor /= _UNITS[category][key] ** power
        dims[category] -= power
    signature = "*".join(f"{cat}^{p}" for cat, p in sorted(dims.items()) if p)
    return factor, signature or "dimensionless"


def convert_expression(
    value: float,
    expression: str,
    target_expression: str,
    precision: int = 6,
    allow_approx: bool = True,
) -> Dict[str, Any]:
    """复合单位换算：优先 pint，缺失时用内置量纲代数。"""
    if _PINT_AVAILABLE:
        try:
            quantity = _UREG.Quantity(float(value), expression)
            converted = quantity.to(target_expression)
            return {
                "value": round(float(converted.magnitude), precision),
                "unit": target_expression,
                "dimension": f"{converted.dimensionality}",
                "backend": "pint",
                "dimension_match": True,
            }
        except Exception as _exc:
            logger.debug("Ignored error in skills/unit_convert.py:141: %s", _exc)

    if not allow_approx:
        raise RuntimeError("pint is not installed and allow_approx=False")

    src_factor, src_dim = _builtin_factor(expression)
    dst_factor, dst_dim = _builtin_factor(target_expression)
    if src_dim != dst_dim:
        raise ValueError(f"dimension mismatch: {src_dim} vs {dst_dim}")
    return {
        "value": round(float(value) * src_factor / dst_factor, precision),
        "unit": target_expression,
        "dimension": src_dim,
        "backend": "builtin",
        "dimension_match": True,
    }


def run(
    value: float | None = None,
    from_unit: str | None = None,
    to_unit: str | None = None,
    precision: int = 6,
    expression: str | None = None,
    target_expression: str | None = None,
    allow_approx: bool = True,
) -> Dict[str, Any]:
    """在同类单位间换算；跨类别直接报错。"""
    # Compound unit mode
    if expression is not None and target_expression is not None:
        if value is None:
            raise ValueError("value is required for compound unit conversion")
        return convert_expression(value, expression, target_expression, precision, allow_approx)

    if value is None or from_unit is None or to_unit is None:
        raise ValueError("value, from_unit, to_unit are required")

    from_cat, from_key = _find(from_unit)
    to_cat, to_key = _find(to_unit)
    if from_cat != to_cat:
        raise ValueError(f"incompatible categories: {from_cat} ({from_key}) vs {to_cat} ({to_key})")

    if from_cat == "temperature":
        result = _from_kelvin(_to_kelvin(float(value), from_key), to_key)
        formula = f"({value}°{from_key.upper()} → K → °{to_key.upper()})"
    else:
        table = _UNITS[from_cat]
        result = float(value) * table[from_key] / table[to_key]
        formula = f"{value} × {table[from_key]:g} / {table[to_key]:g}"

    return {
        "value": round(result, precision),
        "unit": to_key,
        "category": from_cat,
        "formula": formula,
        "dimensionless": False,
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return unit_convert()`
    ⇒ 而**本模块没有 `unit_convert` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
