"""sympy_calculus skill — 符号求导 / 积分 / 极限 / 级数展开。"""
from __future__ import annotations

from typing import Any, Dict, Sequence

try:
    import sympy as sp
    from skills.math.sympy_solve import parse_expr_surface as _parse_expr
    _SYMPY_AVAILABLE = True
except ImportError:
    _SYMPY_AVAILABLE = False

SKILL_NAME = "sympy_calculus"
SKILL_VERSION = "1.0.0"


def run(
    expression: str,
    variable: str = "x",
    operation: str = "diff",
    order: int = 1,
    at: str | None = None,
    bounds: Sequence[str] | None = None,
) -> Dict[str, Any]:
    """对单变量表达式做符号运算。"""
    if not _SYMPY_AVAILABLE:
        return {
            "result": "(sympy not installed)",
            "latex": "",
            "operation": operation,
            "error": "需要 sympy 包：pip install sympy（未安装时无法做符号运算）",
        }

    var = sp.Symbol(variable, real=True)
    expr = _parse_expr(expression, {variable: var})

    if operation == "diff":
        result = sp.diff(expr, var, int(order))
    elif operation == "integrate":
        if bounds:
            lower, upper = (sp.sympify(b) for b in bounds)
            result = sp.integrate(expr, (var, lower, upper))
        else:
            result = sp.integrate(expr, var)
    elif operation == "limit":
        point = sp.sympify(at if at is not None else "0")
        result = sp.limit(expr, var, point)
    elif operation == "series":
        result = sp.series(expr, var, 0, int(order) + 1).removeO()
    elif operation == "simplify":
        result = sp.simplify(expr)
    else:
        raise ValueError(f"unsupported operation: {operation}")

    result = sp.simplify(result)
    is_exact = not result.has(sp.Integral, sp.Limit)
    return {
        "result": sp.sstr(result),
        "latex": sp.latex(result),
        "operation": operation,
        "is_exact": is_exact,
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return sympy_calculus()`
    ⇒ 而**本模块没有 `sympy_calculus` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
