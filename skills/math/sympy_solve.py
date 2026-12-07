"""sympy_solve skill — 符号求解方程与方程组。"""
from __future__ import annotations

from typing import Any, Dict, List

try:
    import sympy as sp
    from sympy.parsing.sympy_parser import (
        implicit_multiplication_application,
        parse_expr,
        standard_transformations,
    )
    # `^` → `**` 的 transformation。写 `x^2` 是人（和 LLM）表示乘方的默认习惯，
    # 而 `^` 在 Python/sympy 里是异或，直接解析会抛
    # "unsupported operand type(s) for ^"。yaml 文档里的 `x**2*sin(x)` 只是
    # 标准写法，不该是唯一入口。
    # 注意：sympy 1.14 起 `parse_expr` 不再接受 `convert_xor=` 关键字参数，
    # 只能作为 transformation 传入；这里用 getattr 兜底以兼容更老的版本。
    _convert_xor = getattr(sp.parsing.sympy_parser, "convert_xor", None)
    _SYMPY_AVAILABLE = True
except ImportError:
    _SYMPY_AVAILABLE = False

SKILL_NAME = "sympy_solve"
SKILL_VERSION = "1.0.0"

# 必须在 _SYMPY_AVAILABLE 判定之后再拼：sympy 缺失时上面那三个名字根本没绑定，
# 无条件引用会在导入阶段 NameError，skill 直接注册失败（而不是走降级返回）。
TRANSFORMS: tuple = ()
if _SYMPY_AVAILABLE:
    TRANSFORMS = standard_transformations + (implicit_multiplication_application,)
    if _convert_xor is not None:
        TRANSFORMS = TRANSFORMS + (_convert_xor,)


def _parse(expr: str, syms: Dict[str, sp.Symbol]) -> sp.Expr:
    """支持 'x^2 - 4'、'x**2 - 4' 与 'x**2 - 4 = 0' 几种写法。"""
    if "=" in expr:
        lhs, rhs = expr.split("=", 1)
        return parse_expr(lhs, local_dict=syms, transformations=TRANSFORMS) - parse_expr(
            rhs, local_dict=syms, transformations=TRANSFORMS
        )
    return parse_expr(expr, local_dict=syms, transformations=TRANSFORMS)


def parse_expr_surface(text: str, symbols: dict[str, sp.Symbol]) -> sp.Expr:
    """把用户输入的表达式串解析为 SymPy 表达式（支持 '=' 与隐式乘法）。"""
    if "=" in text:
        lhs, rhs = text.split("=", 1)
        return _parse(lhs, symbols) - _parse(rhs, symbols)
    return _parse(text, symbols)


def _to_numeric(raw: Any, digits: int) -> Any:
    """把 solve() 的返回值整体转成浮点，保留原来的解结构。

    不能直接 `sp.N(raw)`：单变量时 solve 返回 list[tuple]、多变量时返回
    list[dict]，而 sp.N 只会 evalf SymPy 对象，套在 tuple/dict 上会抛
    "AttributeError: 'Tuple'/'Dict' object has no attribute 'evalf'"。
    所以按层拆开逐个求值，结构与精确解保持一致。
    """
    if isinstance(raw, list):
        return [_to_numeric(item, digits) for item in raw]
    if isinstance(raw, dict):
        return {k: sp.N(v, digits) for k, v in raw.items()}
    if isinstance(raw, tuple):
        return tuple(sp.N(v, digits) for v in raw)
    return sp.N(raw, digits)


def run(
    equation: str,
    variables: List[str] | None = None,
    numeric: bool = False,
) -> Dict[str, Any]:
    """求解方程或方程组，返回精确解及其 LaTeX 形式。"""
    if not _SYMPY_AVAILABLE:
        return {
            "solutions": ["(sympy not installed)"],
            "latex": [],
            "count": 0,
            "is_solved": False,
            # 保留 "not available" 片段：tests/b7 按这个子串断言降级路径，
            # 同时补上"装什么"的指引，两者不冲突。
            "error": "sympy not available — 需要 sympy 包：pip install sympy",
        }

    variables = variables or ["x"]
    syms = {name: sp.Symbol(name, real=True) for name in variables}
    eqs = [_parse(part.strip(), syms) for part in equation.split(",") if part.strip()]
    unknown = syms[variables[0]] if len(variables) == 1 else sp.Tuple(*[syms[v] for v in variables])

    try:
        raw = sp.solve(eqs, unknown, dict=len(variables) > 1)
    except NotImplementedError as exc:  # 无法符号求解
        return {"solutions": [], "latex": [], "count": 0, "is_solved": False, "error": str(exc)}

    if numeric:
        raw = _to_numeric(raw, 8)

    solutions, latex = [], []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                solutions.append({str(k): sp.sstr(v) for k, v in item.items()})
                latex.append({sp.latex(k): sp.latex(v) for k, v in item.items()})
            else:
                if len(variables) == 1 and isinstance(item, tuple) and len(item) == 1:
                    item = item[0]
                solutions.append(sp.sstr(item))
                latex.append(sp.latex(item))
    else:  # 非 list：单解
        solutions, latex = [sp.sstr(raw)], [sp.latex(raw)]

    return {
        "solutions": solutions,
        "latex": latex,
        "count": len(solutions),
        "is_solved": bool(solutions),
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return sympy_solve()`
    ⇒ 而**本模块没有 `sympy_solve` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
