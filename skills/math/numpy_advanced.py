"""numpy_advanced skill — 声明式 NumPy 数组 / 线代运算。"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence

try:
    import numpy as np
    _NUMPY_AVAILABLE = True
except ImportError:
    _NUMPY_AVAILABLE = False

SKILL_NAME = "numpy_advanced"
SKILL_VERSION = "1.0.0"

# 同 matrix_calc：这里存的是 np 的**函数名**而不是函数对象本身。
# 模块顶层写 {"det": np.linalg.det} 的话，numpy 缺失时导入阶段就 NameError，
# skill 静默注册失败，永远走不到下面那句"请装 numpy"的降级。
_BINARY_OPS = {
    "matmul": "matmul",
    "dot": "dot",
    "solve": "linalg.solve",
}
_UNARY_OPS = {
    "transpose": "_transpose",
    "det": "linalg.det",
    "inv": "linalg.inv",
    "rank": "linalg.matrix_rank",
    "norm": "linalg.norm",
}


def _resolve(attr: str):
    """把 "linalg.det" 这类路径解析成真正的 numpy 函数。"""
    obj = np
    try:
        for part in attr.split("."):
            obj = getattr(obj, part)
        return obj
    except AttributeError:
        # 找不到就回落到本模块的同名函数（_transpose 走这条路：
        # numpy 没有 transpose 函数，转置是 ndarray 的 .T 属性）
        return globals()[attr]


def _transpose(m: "np.ndarray"):
    return m.T


def _asarray(data: Sequence, dtype: str = "float64") -> np.ndarray:
    """嵌套 list → ndarray，并给出友好的形状报错。"""
    if not _NUMPY_AVAILABLE:
        raise RuntimeError("需要 numpy：pip install numpy")
    arr = np.asarray(data, dtype=dtype)
    if arr.ndim == 0:
        raise ValueError("input 'a' must be a non-empty array (nested list)")
    return arr


def _describe(arr: np.ndarray) -> Dict[str, float]:
    """一维数组的描述性统计。"""
    flat = arr.ravel().astype("float64")
    return {
        "count": int(flat.size),
        "mean": float(np.mean(flat)),
        "std": float(np.std(flat, ddof=1)) if flat.size > 1 else 0.0,
        "min": float(np.min(flat)),
        "q25": float(np.percentile(flat, 25)),
        "median": float(np.median(flat)),
        "q75": float(np.percentile(flat, 75)),
        "max": float(np.max(flat)),
    }


def _sample(size: int, distribution: str, seed: int, dtype: str = "float64") -> np.ndarray:
    """可复现随机采样（seed 固定 → 结果固定）。"""
    rng = np.random.default_rng(seed)
    if distribution == "normal":
        return rng.normal(0.0, 1.0, size)
    if distribution == "uniform":
        return rng.uniform(0.0, 1.0, size)
    if distribution == "poisson":
        return rng.poisson(3.0, size)
    if distribution == "binomial":
        return rng.binomial(10, 0.5, size)
    raise ValueError(f"unsupported distribution: {distribution}")


def _fft(arr: np.ndarray, sample_rate: float = 1.0) -> Dict[str, Any]:
    """实信号单边频谱 + 主频。"""
    signal = arr.ravel().astype("float64")
    signal = signal - signal.mean()  # 去直流分量
    spectrum = np.fft.rfft(signal)
    freqs = np.fft.rfftfreq(signal.size, d=1.0 / sample_rate)
    amps = np.abs(spectrum) / signal.size
    peak = int(np.argmax(amps[1:]) + 1) if amps.size > 1 else 0
    return {
        "frequencies": freqs.tolist(),
        "amplitudes": amps.tolist(),
        "dominant_freq": float(freqs[peak]),
        "dominant_amplitude": float(amps[peak]),
    }


def run(
    operation: str,
    a: Sequence,
    b: Sequence | None = None,
    subscript: str | None = None,
    shape: List[int] | None = None,
    dtype: str = "float64",
    order: float | None = None,
    distribution: str = "normal",
    seed: int = 0,
    bins: int = 10,
    sample_rate: float = 1.0,
) -> Dict[str, Any]:
    """执行单个声明式数组运算，返回 JSON 可序列化结果。"""
    if not _NUMPY_AVAILABLE:
        return {
            "result": [],
            "shape": [],
            "error": "需要 numpy：pip install numpy",
        }

    arr = _asarray(a, dtype)

    if operation in _BINARY_OPS:
        if b is None:
            raise ValueError(f"operation {operation!r} requires 'b'")
        result = _resolve(_BINARY_OPS[operation])(arr, _asarray(b, dtype))
    elif operation in _UNARY_OPS:
        result = _resolve(_UNARY_OPS[operation])(arr)
    elif operation == "einsum":
        if not subscript:
            raise ValueError("einsum requires 'subscript', e.g. 'ij,jk->ik'")
        operands = [arr] if b is None else [arr, _asarray(b, dtype)]
        result = np.einsum(subscript, *operands)
    elif operation == "reshape":
        result = arr.reshape(tuple(shape or arr.shape))
    elif operation == "describe":
        return {"stats": _describe(arr)}
    elif operation == "percentile":
        if order is None:
            raise ValueError("percentile requires 'order'")
        result_arr = np.percentile(arr.ravel(), order)
        return {"result": [float(result_arr)], "scalar": float(result_arr)}
    elif operation == "correlation":
        if b is None:
            raise ValueError("correlation requires 'b'")
        result_arr = np.corrcoef(arr.ravel(), _asarray(b, dtype).ravel())[0, 1]
        return {"scalar": float(result_arr), "result": []}
    elif operation == "histogram":
        counts, edges = np.histogram(arr.ravel(), bins=bins)
        return {"counts": counts.tolist(), "bins": edges.tolist()}
    elif operation == "fft":
        return {"spectrum": _fft(arr, sample_rate)}
    elif operation == "sample":
        if shape is None or len(shape) == 0:
            raise ValueError("sample requires 'shape'")
        size = shape[0] if len(shape) == 1 else shape
        result = _sample(int(size), distribution, seed, dtype)
        return {"result": result.tolist()}
    else:
        raise ValueError(f"unsupported operation: {operation}")

    result = np.asarray(result)
    payload: Dict[str, Any] = {
        "shape": list(result.shape),
        "dtype": str(result.dtype),
    }
    if result.ndim == 0:
        payload["scalar"] = float(result)
        payload["result"] = [float(result)]
    else:
        payload["result"] = result.tolist()
    return payload


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return numpy_advanced()`
    ⇒ 而**本模块没有 `numpy_advanced` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
