"""numeric_integrate skill — 数值定积分（scipy.quad）+ 采样数据积分 + 二重积分。"""
from __future__ import annotations

from typing import Any, Dict, Sequence

try:
    import numpy as np
    import sympy as sp
    from scipy.integrate import fixed_quad, quad, simpson, trapezoid, dblquad
    _SCIPY_AVAILABLE = True
except ImportError:
    _SCIPY_AVAILABLE = False

SKILL_NAME = "numeric_integrate"
SKILL_VERSION = "1.0.0"


def _parse_bound(text: str | None, default: float) -> float:
    """'inf' / '-inf' / 'oo' → 浮点无穷；普通数字直接解析。"""
    if text is None:
        return default
    key = str(text).strip().lower()
    if key in ("inf", "+inf", "oo", "+oo", "infinity"):
        return float("inf")
    if key in ("-inf", "-oo", "-infinity"):
        return float("-inf")
    return float(key)


class _IntegrandError(Exception):
    """被积函数在某个采样点无法求值（区间内有奇点等）。"""


def run(
    expression: str | None = None,
    variable: str = "x",
    lower: str = "0",
    upper: str = "1",
    points: Sequence[float] | None = None,
    method: str = "quad",
    mode: str = "expression",
    x: Sequence[float] | None = None,
    y: Sequence[float] | None = None,
    rule: str = "trapezoid",
    outer_variable: str = "x",
    outer_bounds: Sequence[str] = ("0", "1"),
    inner_variable: str = "y",
    inner_bounds: Sequence[str] = ("0", "1"),
) -> Dict[str, Any]:
    """数值计算 ∫ f(x) dx。"""
    if not _SCIPY_AVAILABLE:
        return {"error": "需要 scipy + sympy + numpy：pip install scipy sympy numpy"}

    if mode == "samples":
        return integrate_samples(x or [], y or [], rule)
    if mode == "double":
        return integrate_2d(expression or "", outer_variable, outer_bounds, inner_variable, inner_bounds)

    # Expression mode
    if expression is None:
        raise ValueError("expression is required for expression mode")

    var = sp.Symbol(variable, real=True)
    expr = sp.sympify(expression)
    f = sp.lambdify(var, expr, modules=["numpy", {"Abs": np.abs, "sqrt": np.sqrt}])
    a = _parse_bound(lower, 0.0)
    b = _parse_bound(upper, 1.0)
    if a == b:
        return {"value": 0.0, "error": 0.0, "method": method, "converged": True}

    def integrand(t: float) -> float:
        try:
            val = f(t)
        except (ZeroDivisionError, FloatingPointError, OverflowError) as exc:
            # 区间内有奇点（如 1/(x-1) 在 x=1）时 lambdify 的 numpy 实现会抛
            # ZeroDivisionError。直接冒泡等于把库内部异常丢给调用方。
            raise _IntegrandError(
                f"被积函数在 x={t:.6g} 处无法求值（{type(exc).__name__}），"
                f"区间 [{a:.6g}, {b:.6g}] 内可能有奇点；"
                f"可拆分区间并用 points 标出断点，或先做变量替换"
            ) from exc
        return float(np.asarray(val, dtype=float).ravel()[0])

    info: Dict[str, Any] = {"method": method}
    if method == "fixed_quad":
        val, _ = fixed_quad(integrand, a, b, n=100)
        info.update({"value": float(val), "error": None, "evaluations": 100, "converged": True})
    else:
        if method not in ("quad", "quad_vec"):
            # 之前这里 else 一路吞掉未知 method，照样按 quad 算完再把 method
            # 原样回显，等于谎报用了哪种算法。yaml 的 enum 是
            # [quad, quad_vec, fixed_quad]，越界就该点名报错。
            raise ValueError(
                f"unsupported method: {method!r} (choose from "
                f"['quad', 'quad_vec', 'fixed_quad'])"
            )
        try:
            quad_out = quad(
                integrand, a, b,
                points=list(points) if points else None,
                limit=200, epsabs=1e-10, epsrel=1e-10,
                full_output=1,
            )
        except _IntegrandError as exc:
            # 奇点导致的求值失败不是数值噪声，重试也不会好，直接说清原因。
            return {"method": method, "value": None, "error": None,
                    "converged": False, "error_message": str(exc)}
        if len(quad_out) > 2:  # full_output=1 → (val, err, info_dict[, message])
            val, err = quad_out[0], quad_out[1]
            # quad 报告未收敛时会把说明追加成第 4 个元素，成功时没有这一项。
            # 之前只看 err 的绝对阈值，发散积分照样报 converged=True。
            if len(quad_out) > 3:
                info["converged"] = False
                info["warning"] = f"quad 未在容差内收敛: {quad_out[3]}"
        else:
            val, err = quad_out[0], quad_out[1]
        info.update(
            {
                "value": float(val),
                "error": float(err),
                "relative_error": float(err / abs(val)) if val else None,
            }
        )
        # setdefault：quad 自己说了没收敛时不能被误差阈值覆盖回 True
        info.setdefault("converged", bool(err < 1e-6 * max(abs(val), 1e-12)))

    if not np.isfinite(info["value"]):
        info["converged"] = False
        info["warning"] = "integral diverges or is not finite on this interval"
    return info


def integrate_samples(
    x: Sequence[float],
    y: Sequence[float],
    rule: str = "trapezoid",
) -> Dict[str, Any]:
    """对采样数据积分；辛普森要求等步长，否则自动降级为梯形。"""
    xs = np.asarray(x, dtype=float)
    ys = np.asarray(y, dtype=float)
    if xs.size != ys.size or xs.size < 2:
        raise ValueError(f"need >= 2 paired points, got x={xs.size}, y={ys.size}")
    if np.any(np.diff(xs) <= 0):
        raise ValueError("x must be strictly increasing")

    steps = np.diff(xs)
    uniform = bool(np.allclose(steps, steps[0], rtol=1e-9, atol=1e-12))
    used = rule
    if rule == "simpson" and (not uniform or xs.size < 3):
        used = "trapezoid"

    value = float(trapezoid(ys, xs) if used == "trapezoid" else simpson(ys, x=xs))
    return {
        "value": value,
        "rule": used,
        "n_points": int(xs.size),
        "step_uniform": uniform,
    }


def integrate_2d(
    expression: str,
    outer_variable: str = "x",
    outer_bounds: Sequence[str] = ("0", "1"),
    inner_variable: str = "y",
    inner_bounds: Sequence[str] = ("0", "1"),
) -> Dict[str, Any]:
    """二重积分 ∫∫ f(x, y) dy dx；内层上下限可含外层变量。"""
    x = sp.Symbol(outer_variable, real=True)
    y = sp.Symbol(inner_variable, real=True)
    expr = sp.sympify(expression)
    f = sp.lambdify((y, x), expr, modules="numpy")

    y_lo = sp.lambdify(x, sp.sympify(inner_bounds[0]), modules="numpy")
    y_hi = sp.lambdify(x, sp.sympify(inner_bounds[1]), modules="numpy")
    value, abserr = dblquad(
        lambda yy, xx: float(f(yy, xx)),
        float(outer_bounds[0]), float(outer_bounds[1]),
        lambda xx: float(y_lo(xx)), lambda xx: float(y_hi(xx)),
    )
    return {"value": float(value), "abserr": float(abserr), "converged": abserr < 1e-6}


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return numeric_integrate()`
    ⇒ 而**本模块没有 `numeric_integrate` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
