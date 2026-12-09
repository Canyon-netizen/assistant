"""scipy_optimize skill — 数值优化（minimize / maximize / fit / root）。"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence

try:
    import numpy as np
    import sympy as sp
    from scipy.optimize import minimize, brentq, curve_fit as scipy_curve_fit, fsolve
    _SCIPY_AVAILABLE = True
except ImportError:
    _SCIPY_AVAILABLE = False

SKILL_NAME = "scipy_optimize"
SKILL_VERSION = "1.0.0"

_MODELS = {
    "linear": (lambda x, a, b: a * x + b, ["a", "b"], [1.0, 0.0]),
    "poly2": (lambda x, a, b, c: a * x**2 + b * x + c, ["a", "b", "c"], [1.0, 0.0, 0.0]),
    "poly3": (lambda x, a, b, c, d: a * x**3 + b * x**2 + c * x + d, ["a", "b", "c", "d"], [1.0, 0.0, 0.0, 0.0]),
    "exp": (lambda x, a, b: a * np.exp(b * x), ["a", "b"], [1.0, 0.1]),
    "power": (lambda x, a, b: a * np.power(x, b), ["a", "b"], [1.0, 1.0]),
    "log": (lambda x, a, b: a * np.log(x) + b, ["a", "b"], [1.0, 0.0]),
}


def _compile(objective: str, variables: List[str]):
    """表达式 → (f(x) -> float, 解析梯度 g(x) -> ndarray)。"""
    if not _SCIPY_AVAILABLE:
        raise RuntimeError("需要 scipy + sympy + numpy：pip install scipy sympy numpy")
    syms = [sp.Symbol(v, real=True) for v in variables]
    # 必须把 variables 绑进 locals：不绑的话 sympify 里的 x 是一个"通用"符号，
    # 和上面 real=True 的那个 x 不是同一个对象，diff 恒等于 0 —— 于是解析梯度
    # 永远是 [0.]，SLSQP 拿着零梯度直接在初值处判定"已收敛"就返回。
    # 实测 objective='x**2+3*x+2' 从 x0=0 出发会返回 x=0（真解是 -1.5）。
    expr = sp.sympify(objective, locals={s.name: s for s in syms})
    f = sp.lambdify(syms, expr, modules="numpy")
    grads = [sp.diff(expr, s) for s in syms]
    g = sp.lambdify(syms, grads, modules="numpy")

    def fun(x: np.ndarray) -> float:
        return float(f(*x))

    def jac(x: np.ndarray) -> np.ndarray:
        return np.asarray(g(*x), dtype=float).ravel()

    return fun, jac


def fit_curve(model: str, x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    """最小二乘拟合 y ≈ model(x; params)，返回参数、标准误与 R²。"""
    if not _SCIPY_AVAILABLE:
        return {"error": "需要 scipy + sympy + numpy：pip install scipy sympy numpy"}

    if model not in _MODELS:
        raise ValueError(f"unsupported model: {model} (choose from {sorted(_MODELS)})")
    func, names, p0 = _MODELS[model]
    xs = np.asarray(x, dtype=float)
    ys = np.asarray(y, dtype=float)
    if xs.size != ys.size or xs.size < len(names):
        raise ValueError(f"need at least {len(names)} paired points, got {xs.size}")

    popt, pcov = scipy_curve_fit(func, xs, ys, p0=p0, maxfev=20000)
    perr = np.sqrt(np.diag(pcov))
    pred = func(xs, *popt)
    ss_res = float(np.sum((ys - pred) ** 2))
    ss_tot = float(np.sum((ys - ys.mean()) ** 2)) or 1e-12
    return {
        "model": model,
        "params": {n: float(p) for n, p in zip(names, popt)},
        "stderr": {n: float(e) for n, e in zip(names, perr)},
        "r_squared": 1.0 - ss_res / ss_tot,
        "residual": float(np.sqrt(ss_res / max(xs.size - len(names), 1))),
    }


def find_root(expression: str, variable: str = "x", bracket: Sequence[float] | None = None,
              guess: float = 0.0) -> Dict[str, Any]:
    """数值求根：给定区间用 brentq（保证收敛），否则用 fsolve 从 guess 出发。"""
    if not _SCIPY_AVAILABLE:
        return {"error": "scipy not available"}

    var = sp.Symbol(variable, real=True)
    expr = sp.sympify(expression)
    f = sp.lambdify(var, expr, modules="numpy")

    if bracket:
        a, b = float(bracket[0]), float(bracket[1])
        fa, fb = float(f(a)), float(f(b))
        if fa * fb > 0:
            return {"roots": [], "is_converged": False,
                    "message": f"f({a})={fa:.6g} and f({b})={fb:.6g} have the same sign"}
        root = brentq(lambda t: float(f(t)), a, b, xtol=1e-12, rtol=1e-12)
        return {"roots": [float(root)], "residual": float(abs(f(root))), "is_converged": True}

    root = float(fsolve(lambda t: float(f(t)), np.array([guess]))[0])
    return {"roots": [root], "residual": float(abs(f(root))),
            "is_converged": abs(float(f(root))) < 1e-6}


def _initial_value(initial, name: str, index: int, total: int) -> float:
    """把 dict / list / None 三种初值写法归一成 float。

    - dict：按变量名取值，缺省 1.0
    - list：按 variables 顺序对齐，长度必须与变量数一致
    - None：全部取 1.0（沿用历史默认）

    yaml 的契约是 object（{"x": 0}），但按 variables 顺序给 list 是同样自然、
    且 LLM 极容易生成的写法。之前只走 .get()，传 list 会炸
    "AttributeError: 'list' object has no attribute 'get'"。
    """
    if initial is None:
        return 1.0
    if isinstance(initial, dict):
        return float(initial.get(name, 1.0))
    if isinstance(initial, (list, tuple)):
        if len(initial) != total:
            raise ValueError(
                f"initial has {len(initial)} entries but {total} variables; "
                f'pass a dict like {{"x": 0, "y": 0}} to name them instead'
            )
        return float(initial[index])
    raise ValueError(
        f"initial must be a dict like {{\"x\": 0}} or a list aligned with "
        f"variables, got {type(initial).__name__}"
    )


def _bound_pair(bounds, variables: List[str], name: str) -> tuple:
    """bounds 支持 dict（按名）/ list（按 variables 顺序）/ None。

    元素可以是 [low, high]（None 表示该侧无界）或单个标量（上界）。
    """
    if not bounds:
        return (None, None)
    if isinstance(bounds, dict):
        value = bounds.get(name)
    elif isinstance(bounds, (list, tuple)):
        # 单变量时 [low, high] 到底是"这一个变量的上下界"还是"两个变量的界"，
        # 语义上有歧义。与其猜，不如两种都支持。
        if len(bounds) == 2 and len(variables) == 1:
            return (float(bounds[0]), float(bounds[1]))
        if len(bounds) != len(variables):
            raise ValueError(
                f"bounds has {len(bounds)} entries but {len(variables)} variables; "
                f'pass a dict like {{"x": [0, 10]}} to name them instead'
            )
        value = bounds[variables.index(name)]
    else:
        raise ValueError(
            f"bounds must be a dict like {{\"x\": [0, 10]}}, got {type(bounds).__name__}"
        )
    if value is None:
        return (None, None)
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise ValueError(f"bounds[{name!r}] must have 2 entries, got {len(value)}")
        low, high = value
        return (None if low is None else float(low), None if high is None else float(high))
    return (None, float(value))


def run(
    objective: str | None = None,
    variables: Sequence[str] | None = None,
    initial: Dict[str, float] | Sequence[float] | None = None,
    bounds: Dict[str, list] | Sequence | None = None,
    method: str = "SLSQP",
    maximize: bool = False,
    tolerance: float = 1e-8,
    mode: str = "minimize",
    model: str | None = None,
    x: Sequence[float] | None = None,
    y: Sequence[float] | None = None,
    bracket: Sequence[float] | None = None,
) -> Dict[str, Any]:
    """在给定初值/边界下求目标函数的最优解。"""
    if not _SCIPY_AVAILABLE:
        return {"error": "需要 scipy + sympy + numpy：pip install scipy sympy numpy", "success": False}

    if mode == "fit":
        if x is None or y is None:
            raise ValueError("fit mode requires x and y")
        return fit_curve(model or "linear", x, y)

    if mode == "root":
        if objective is None:
            raise ValueError("root mode requires objective")
        return find_root(objective, variables[0] if variables else "x", bracket)

    # minimize mode
    if objective is None:
        raise ValueError("minimize mode requires objective")

    variables = list(variables or ["x"])
    fun, jac = _compile(objective, variables)
    sign = -1.0 if maximize else 1.0

    x0 = np.array([_initial_value(initial, v, i, len(variables))
                   for i, v in enumerate(variables)])
    bnds = [_bound_pair(bounds, variables, v) for v in variables]

    res = minimize(
        lambda x: sign * fun(x),
        x0,
        jac=(lambda x: sign * jac(x)) if method in ("SLSQP", "L-BFGS-B") else None,
        method=method,
        bounds=bnds,
        tol=tolerance,
    )

    optimum = {v: float(xi) for v, xi in zip(variables, np.atleast_1d(res.x))}
    report: Dict[str, Any] = {
        "optimum": optimum,
        "value": float(sign * res.fun),
        "success": bool(res.success),
        "iterations": int(getattr(res, "nit", 0)),
        "message": str(res.message),
        "method": method,
        "direction": "maximize" if maximize else "minimize",
    }
    if method in ("SLSQP", "L-BFGS-B") and res.jac is not None:
        report["gradient"] = {
            v: float(gi) for v, gi in zip(variables, np.atleast_1d(sign * res.jac))
        }
    return report


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return scipy_optimize()`
    ⇒ 而**本模块没有 `scipy_optimize` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
