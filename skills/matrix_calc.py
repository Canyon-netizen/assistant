"""matrix_calc skill — 小规模矩阵的确定性运算 + 分解与求解。"""
from __future__ import annotations

from typing import Any, Dict, Sequence

try:
    import numpy as np
    _NUMPY_AVAILABLE = True
except ImportError:
    _NUMPY_AVAILABLE = False

SKILL_NAME = "matrix_calc"
SKILL_VERSION = "1.0.0"

# 矩阵乘法只有一个语义：np.matmul（AB）。"multiply" 是别名而非另一个运算——
# 标量乘矩阵由独立的 scalar_mul 覆盖，两者不冲突。
# 注意：这层映射是**惰性**的（存函数名字符串，调用时再取 np.*）。
# 之前在模块顶层直接写 {"add": np.add, ...}，numpy 缺失时 np 根本没绑定，
# 导入阶段就 NameError，整个 skill 静默注册不上——连"请装 numpy"的降级
# 都来不及执行。
_BINARY = {"add": "add", "subtract": "subtract", "matmul": "matmul", "multiply": "matmul"}


def _matrix(data: Sequence, name: str = "a") -> np.ndarray:
    arr = np.asarray(data, dtype=float)
    if arr.ndim != 2 or arr.size == 0:
        raise ValueError(f"{name} must be a non-empty 2D array (nested list)")
    return arr


def _round(payload, decimals: int):
    if isinstance(payload, np.ndarray):
        return np.round(payload, decimals).tolist()
    if isinstance(payload, (float, np.floating)):
        return float(round(float(payload), decimals))
    return payload


def run(
    operation: str,
    a: Sequence,
    b: Sequence | None = None,
    scalar: float | None = None,
    rhs: Sequence[float] | None = None,
    decimals: int = 8,
    rank_tolerance: float = 1e-10,
) -> Dict[str, Any]:
    """执行矩阵运算；奇异矩阵不抛异常，而是回传结论。"""
    if not _NUMPY_AVAILABLE:
        return {"error": "需要 numpy：pip install numpy"}

    # Decomposition operations
    if operation in ("lu", "qr", "svd", "eig"):
        return decompose(operation, _matrix(a), decimals)

    # Solve linear system
    if operation == "solve":
        if rhs is None:
            raise ValueError("solve requires 'rhs'")
        return solve_linear_system(_matrix(a), rhs, decimals, rank_tolerance)

    # Basic operations
    mat = _matrix(a)
    out: Dict[str, Any] = {"shape": list(mat.shape), "is_square": mat.shape[0] == mat.shape[1]}

    if operation in _BINARY:
        if b is None:
            raise ValueError(f"operation {operation!r} requires matrix 'b'")
        other = _matrix(b, "b")
        out["result"] = _round(getattr(np, _BINARY[operation])(mat, other), decimals)
    elif operation == "scalar_mul":
        if scalar is None:
            raise ValueError("scalar_mul requires 'scalar'")
        out["result"] = _round(mat * float(scalar), decimals)
    elif operation == "transpose":
        out["result"] = _round(mat.T, decimals)
    elif operation == "trace":
        out["scalar"] = _round(float(np.trace(mat)), decimals)
    elif operation == "rank":
        out["scalar"] = int(np.linalg.matrix_rank(mat))
    elif operation in ("det", "inverse", "adjugate"):
        if not out["is_square"]:
            raise ValueError(f"{operation} requires a square matrix, got {mat.shape}")
        det = float(np.linalg.det(mat))
        out["scalar"] = _round(det, decimals)
        out["condition_number"] = _round(float(np.linalg.cond(mat)), decimals)
        scale = float(np.linalg.norm(mat)) ** mat.shape[0]
        out["is_invertible"] = bool(abs(det) > 1e-10 * max(scale, 1.0))
        if operation == "det":
            pass
        elif not out["is_invertible"]:
            out["result"] = None
            out["warning"] = "matrix is singular: inverse / adjugate do not exist"
        else:
            inv = np.linalg.inv(mat)
            out["result"] = _round(inv if operation == "inverse" else inv.T * det, decimals)
    else:
        raise ValueError(f"unsupported operation: {operation}")
    return out


def decompose(operation: str, mat: np.ndarray, decimals: int = 8) -> Dict[str, Any]:
    """LU / QR / SVD / 特征值分解，返回因子矩阵。"""
    if operation == "lu":
        import scipy.linalg
        p, l, u = scipy.linalg.lu(mat)
        factors = {"p": _round(p, decimals), "l": _round(l, decimals), "u": _round(u, decimals)}
    elif operation == "qr":
        q, r = np.linalg.qr(mat)
        factors = {"q": _round(q, decimals), "r": _round(r, decimals)}
    elif operation == "svd":
        u, s, vt = np.linalg.svd(mat, full_matrices=False)
        factors = {"u": _round(u, decimals), "s": _round(s, decimals), "vt": _round(vt, decimals)}
    elif operation == "eig":
        if mat.shape[0] != mat.shape[1]:
            raise ValueError("eig requires a square matrix")
        values, vectors = np.linalg.eig(mat)
        factors = {"values": [str(v) for v in values], "vectors": _round(vectors, decimals)}
    else:
        raise ValueError(f"unsupported decomposition: {operation}")
    return {"factors": factors}


def solve_linear_system(
    mat: np.ndarray, rhs: Sequence[float], decimals: int = 8, tolerance: float = 1e-10
) -> Dict[str, Any]:
    """解 Ax=b，按秩判定唯一解 / 无穷多解 / 无解，必要时回退最小二乘。"""
    b = np.asarray(rhs, dtype=float).reshape(-1)
    if b.size != mat.shape[0]:
        raise ValueError(f"rhs length {b.size} != matrix rows {mat.shape[0]}")

    rank_a = int(np.linalg.matrix_rank(mat, tol=tolerance))
    augmented = np.column_stack([mat, b])
    rank_aug = int(np.linalg.matrix_rank(augmented, tol=tolerance))
    n_cols = mat.shape[1]

    if rank_a < rank_aug:
        kind, solution = "none", None
    elif rank_a == n_cols:
        kind, solution = "unique", np.linalg.solve(mat, b) if mat.shape[0] == n_cols \
            else np.linalg.lstsq(mat, b, rcond=None)[0]
    else:
        kind, solution = "infinite", np.linalg.lstsq(mat, b, rcond=None)[0]

    residual = None if solution is None else float(np.linalg.norm(mat @ solution - b))
    return {
        "solvability": kind,
        "solution": None if solution is None else _round(np.asarray(solution), decimals),
        "rank_a": rank_a,
        "rank_augmented": rank_aug,
        "residual_norm": residual,
        "free_variables": max(n_cols - rank_a, 0),
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return matrix_calc()`
    ⇒ 而**本模块没有 `matrix_calc` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
