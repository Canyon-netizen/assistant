"""ode_solve skill — 符号求解常微分方程 + 数值求解。"""
from __future__ import annotations

import re
from typing import Any, Dict, Sequence

try:
    import numpy as np
    import sympy as sp
    from scipy.integrate import solve_ivp
    _SCIPY_AVAILABLE = True
except ImportError:
    _SCIPY_AVAILABLE = False

SKILL_NAME = "ode_solve"
SKILL_VERSION = "1.0.0"

_STIFF_METHODS = {"Radau", "BDF", "LSODA"}


def normalize_ode(equation: str, func_name: str = "y", independent: str = "x") -> tuple:
    """把 y' / dy/dx 等写法统一成 y(x) 的 SymPy 表达式（返回待解等式）。"""
    x = sp.Symbol(independent)
    y = sp.Function(func_name)
    text = equation.replace(" ", "")

    for order in (3, 2, 1):
        prime = "'" * order
        if prime:
            text = text.replace(f"{func_name}{prime}", f"__D{order}__")
    text = re.sub(r"d(\^?)(\d*)" + func_name + r"/d" + independent + r"(\^(\d+))?",
                  lambda m: f"__D{m.group(4) or '1'}__", text)

    local = {k: sp.Derivative(y(x), x, int(k[3:-2])) for k in set(re.findall(r"__D\d__", text))}
    local[func_name] = y(x)
    local[independent] = x
    # 占位符最终会变成 D1 / D2 / D3 再交给 sympify。这里必须把改名后的名字也
    # 登记进 local，否则 sympify 找不到 D1 就当成一个自由符号，于是
    # ode_order 恒为 0、dsolve 返回 `y(x) = -D1/2` 这类静默错误的答案。
    for key, deriv in list(local.items()):
        if key.startswith("__D") and key.endswith("__"):
            local[f"D{key[3:-2]}"] = deriv
    text = re.sub(r"__D(\d)__", lambda m: f"D{m.group(1)}", text)

    if "=" in text:
        lhs, rhs = text.split("=", 1)
        return sp.sympify(lhs, locals=local) - sp.sympify(rhs, locals=local), y, x
    return sp.sympify(text, locals=local), y, x


def run(
    equation: str | None = None,
    func_name: str = "y",
    independent: str = "x",
    initial_conditions: Dict[str, float] | None = None,
    mode: str = "symbolic",
    system: Dict[str, str] | None = None,
    t_span: Sequence[float] = (0.0, 10.0),
    y0: Sequence[float] = (1.0,),
    method: str = "RK45",
    dense_output: bool = True,
    events: str | None = None,
    samples: int = 200,
) -> Dict[str, Any]:
    """符号或数值求解 ODE。

    equation 保持可省：mode=numeric 走的是 system，压根用不到 equation，
    之前把它设成必填会让「只给 system」的数值求解直接 TypeError 起不来。
    symbolic 模式缺 equation 时由 solve_symbolic 返回带提示的 error。
    """
    if not _SCIPY_AVAILABLE:
        return {"error": "需要 scipy + sympy：pip install scipy sympy"}

    if mode == "numeric":
        return solve_numeric(system or {}, t_span, y0, method, dense_output, events, samples)

    # Symbolic mode
    return solve_symbolic(equation, func_name, independent, initial_conditions)


def _sym_error(message: str, order: int = 0) -> Dict[str, Any]:
    """符号求解失败时的统一返回形状（与 dsolve 失败分支保持一致）。"""
    return {"solution": None, "latex": None, "order": order,
            "is_linear": False, "is_exact": False, "error": message}


def _is_linear_ode(expr: Any, y: Any) -> bool:
    """判断微分方程（写成 F(y, y', y'', …, x) = 0）对 y 是否线性。

    为什么不能用 ``expr.is_polynomial(y(x))``：那个问的是"把 y(x) 当变量时
    表达式是不是多项式"，而 ``Derivative(y(x), x, 2)`` 并不是 y(x) 的多项式项，
    于是**任何**含导数的方程都会被判成非线性 —— 实测连 ``y' = y`` 这种
    一眼线性的都返回 False（老的 is_linear 恒为 False 就是这么来的）。

    正确做法：把 y 及其各阶导数一律换成独立符号 Y0..Yn，再看结果是不是
    关于这些符号的**一次**多项式。y' = y^2 → Y1 - Y0**2（二次，非线性），
    y*y' = x → Y0*Y1 - x（二次，非线性），y'' + y' + y → Y2 + Y1 + Y0（线性）。
    """
    try:
        subs = {d: sp.Symbol(f"Y{d.derivative_count}")
                for d in expr.atoms(sp.Derivative)}
        subs[y] = sp.Symbol("Y0")
        rep = sp.expand(expr.subs(subs))
        gens = sorted({s for s in rep.free_symbols if s.name.startswith("Y")},
                      key=lambda s: s.name)
        if not gens:
            # 退化：方程与 y 无关
            return True
        return sp.Poly(rep, *gens).total_degree() <= 1
    except Exception:
        # 判不出来就保守当非线性，宁可少报"线性"也不要给错结论
        return False


def _mentions_undefined(expr: Any, applied: Any) -> bool:
    """expr 里是否出现了未解函数 y(x)。

    非法输入 sympify 出来的东西未必是 SymPy 表达式（实测 "test" 会变成 sympy
    内部的 LazyFunction，对它调 .has 会抛 AttributeError），因此这里对非 Basic
    对象和不可用属性一律按「没找到」处理，而不是把内部异常抛给调用方。
    """
    if not isinstance(expr, sp.Basic):
        return False
    try:
        return bool(expr.has(applied))
    except AttributeError:
        return False


def solve_symbolic(
    equation: str | None,
    func_name: str = "y",
    independent: str = "x",
    initial_conditions: Dict[str, float] | None = None,
) -> Dict[str, Any]:
    """符号求解 ODE。"""
    example = f'例如 "{func_name}\' = {func_name}" 或 "{func_name}\'\' - {func_name} = 0"'
    if not equation or not equation.strip():
        return _sym_error(f"equation 为空：{example}")

    try:
        expr, y, x = normalize_ode(equation, func_name, independent)
    except Exception as e:  # noqa: BLE001 - 外部输入边界，兜住库内部异常
        return _sym_error(f"无法解析方程 {equation!r}：{e}；{example}")

    if not _mentions_undefined(expr, y(x)):
        return _sym_error(
            f"方程 {equation!r} 里找不到未解函数 {func_name}({independent})，"
            f"无法当作常微分方程求解；{example}"
        )

    try:
        order = int(sp.ode_order(expr, y(x)))
        is_linear = _is_linear_ode(expr, y(x))
    except Exception as e:  # noqa: BLE001 - 同上
        return _sym_error(f"无法判定 {equation!r} 的微分阶数：{e}；{example}")

    ics = {}
    try:
        for key, value in (initial_conditions or {}).items():
            point = sp.sympify(key.split("(")[1].rstrip(")").replace("'", ""))
            deriv_count = key.split("(")[0].count("'")
            ics[sp.Derivative(y(x), x, deriv_count).subs(x, point)] = sp.sympify(value)
    except Exception as e:  # noqa: BLE001 - 同样兜住索引/解析类内部异常
        return _sym_error(
            f"initial_conditions 格式无法解析：{e}；"
            f'应为 {{"{func_name}(0)": 1.0, "{func_name}\'(0)": 0.0}} 这样的映射',
            order,
        )

    try:
        solution = sp.dsolve(expr, y(x), ics=ics or None)
    except NotImplementedError as exc:
        return {"solution": None, "is_exact": False, "order": order,
                "error": f"dsolve failed: {exc}; try mode='numeric'"}
    except (ValueError, TypeError) as exc:
        # 初值代入不上（如 "Couldn't solve for initial conditions"）同样是 sympy
        # 内部说法，换成调用方能据此调整的提示。
        return {"solution": None, "is_exact": False, "order": order,
                "error": f"sympy 解不出该方程（含初值）：{exc}；请检查初值写法，或改用 mode='numeric'"}

    # 存在常数解时 dsolve 返回解的列表（如 y' = y**2 + 1 → [0, atan(t)+C]），
    # 直接对列表取 .rhs 会抛 AttributeError。这里取首个解并记录解的个数。
    solutions = solution if isinstance(solution, list) else [solution]
    solution = solutions[0]
    rhs = solution.rhs
    constants = sorted(str(s) for s in rhs.free_symbols if str(s).startswith("C"))
    residual = sp.simplify(expr.subs(y(x), rhs))
    # 单次 simplify 对高阶方程常常化不干净（如 y''=-y 残留 C1*sin(x)+C2*cos(x)
    # 与其负值相消的式子），`== 0` 会误判成没验过。equals(0) 做的是数值+符号
    # 双重判定，再兜一次 simplify 保守收口。
    try:
        verified = bool(residual == 0 or residual.equals(0)
                        or sp.simplify(sp.simplify(residual)) == 0)
    except (AttributeError, TypeError, ValueError):
        verified = residual == 0
    return {
        "solution": f"{func_name}({independent}) = {sp.sstr(rhs)}",
        "latex": sp.latex(solution),
        "order": order,
        "is_linear": is_linear,
        "is_exact": True,
        "classification": f"order {order}, {'linear' if is_linear else 'nonlinear'}",
        "constants": [c for c in constants if c not in (initial_conditions or {})],
        "solution_count": len(solutions),
        "verified": verified,
    }


def solve_numeric(
    system: Dict[str, str],
    t_span: Sequence[float] = (0.0, 10.0),
    y0: Sequence[float] = (1.0,),
    method: str = "RK45",
    dense_output: bool = True,
    events: str | None = None,
    samples: int = 200,
) -> Dict[str, Any]:
    """求解 y' = f(t, y) 形式的初值问题。"""
    if not _SCIPY_AVAILABLE:
        return {"error": "需要 scipy + sympy：pip install scipy sympy"}

    t = sp.Symbol("t", real=True)
    names = list(system.keys())
    # Create function objects for proper substitution
    state_funcs = {name: sp.Function(name)(t) for name in names}
    z = sp.symbols(f"z0:{len(names)}", real=True)
    state_syms = {name: z[i] for i, name in enumerate(names)}

    if len(y0) != len(names):
        raise ValueError(f"y0 has {len(y0)} entries but system has {len(names)} equations")

    # Build RHS by substituting function calls and ALL bare symbols
    # 与 solve_symbolic 同理：外部输入的 sympify / lambdify 失败不该泄漏库内部异常
    stage = "system"
    try:
        rhs = []
        for name in names:
            expr = sp.sympify(system[name])
            # Substitute function call y(t) -> z0
            expr = expr.subs(state_funcs[name], state_syms[name])
            # Replace ALL symbols in the expression with their z equivalents
            for sym in expr.atoms(sp.Symbol):
                if sym.name in state_syms:
                    expr = expr.subs(sym, state_syms[sym.name])
            rhs.append(expr)

        func = sp.lambdify((t, z), rhs, modules="numpy")

        event_fn = None
        if events:
            stage = "events"
            e_expr = sp.sympify(events)
            for name in names:
                e_expr = e_expr.subs(state_funcs[name], state_syms[name])
                for sym in e_expr.atoms(sp.Symbol):
                    if sym.name in state_syms:
                        e_expr = e_expr.subs(sym, state_syms[sym.name])
            e_fn = sp.lambdify((t, z), e_expr, modules="numpy")
            event_fn = lambda tt, zz: float(np.asarray(e_fn(tt, zz)).ravel()[0])
            event_fn.terminal = True
            event_fn.direction = -1
    except Exception as e:  # noqa: BLE001 - 外部输入边界，兜住库内部异常
        what = f"system {system!r}" if stage == "system" else f"events 表达式 {events!r}"
        return {
            "success": False,
            "variables": names,
            "error": f"无法解析 {what}：{e}。每个方程应形如 \"y0' = y1\"、\"y1' = -y0\"",
        }

    def f(tt: float, zz: np.ndarray) -> np.ndarray:
        return np.asarray(func(tt, zz), dtype=float).ravel()

    t_eval = np.linspace(t_span[0], t_span[1], int(samples))
    sol = solve_ivp(
        f, tuple(t_span), np.asarray(y0, dtype=float), method=method,
        t_eval=t_eval, dense_output=dense_output, events=event_fn,
        rtol=1e-8, atol=1e-10,
    )

    payload: Dict[str, Any] = {
        "t": sol.t.tolist(),
        "y": sol.y.tolist(),
        "success": bool(sol.success),
        "message": str(sol.message),
        "nfev": int(sol.nfev),
        "stiff": method in _STIFF_METHODS,
        "variables": names,
    }
    if sol.t_events and sol.t_events[0] is not None and len(sol.t_events[0]):
        payload["events"] = {
            "t": sol.t_events[0].tolist(),
            "y": [sol.y_events[0][i].tolist() for i in range(len(sol.t_events[0]))],
        }
    if len(names) == 2:
        payload["phase_data"] = {"y0": sol.y[0].tolist(), "y1": sol.y[1].tolist()}
    return payload


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return ode_solve()`
    ⇒ 而**本模块没有 `ode_solve` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
