"""statsmodels_analysis skill — OLS 回归与统计诊断、时间序列分析。"""
from __future__ import annotations

from itertools import product
from typing import Any, Dict, List, Sequence
import logging
logger = logging.getLogger(__name__)

try:
    import numpy as np
    import pandas as pd
    import statsmodels.api as sm
    from statsmodels.tsa.arima.model import ARIMA
    from statsmodels.tsa.stattools import acf, adfuller, pacf
    from statsmodels.stats.stattools import durbin_watson
    _STATSMODELS_AVAILABLE = True
except ImportError:
    _STATSMODELS_AVAILABLE = False

SKILL_NAME = "statsmodels_analysis"
SKILL_VERSION = "1.0.0"

_ALPHA = 0.05


def _design(x: Sequence, columns: List[str] | None) -> pd.DataFrame:
    """x 支持二维数组或 {列名: 值} 两种形态。"""
    if isinstance(x, dict):
        return pd.DataFrame({k: np.asarray(v, dtype=float) for k, v in x.items()})
    arr = np.asarray(x, dtype=float)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    names = columns or [f"x{i}" for i in range(arr.shape[1])]
    if len(names) != arr.shape[1]:
        raise ValueError(f"expected {arr.shape[1]} column names, got {len(names)}")
    return pd.DataFrame(arr, columns=names)


def run(
    y: Sequence[float] | None = None,
    x: Sequence | Dict[str, Sequence[float]] | None = None,
    columns: List[str] | None = None,
    add_constant: bool = True,
    robust: str = "none",
    mode: str = "ols",
    series: Sequence[float] | None = None,
    order: Sequence[int] | None = None,
    auto_select: bool = False,
    steps: int = 5,
) -> Dict[str, Any]:
    """执行 OLS 回归或时间序列分析。"""
    if not _STATSMODELS_AVAILABLE:
        return {"error": "需要 statsmodels + pandas：pip install statsmodels pandas"}

    if mode == "adf":
        return analytic_stationarity(series or [])

    if mode == "arima":
        return arima_forecast(series or [], order, auto_select, steps)

    # OLS mode
    if y is None or x is None:
        raise ValueError("ols mode requires y and x")

    yv = np.asarray(y, dtype=float)
    X = _design(x, columns)
    if X.shape[0] != yv.size:
        raise ValueError(f"row mismatch: len(y)={yv.size}, x rows={X.shape[0]}")
    if add_constant:
        X = sm.add_constant(X, has_constant="add")

    model = sm.OLS(yv, X)
    fitted = model.fit(cov_type=robust) if robust != "none" else model.fit()

    conf = fitted.conf_int(alpha=0.05)
    names = list(X.columns)
    resid = np.asarray(fitted.resid, dtype=float)
    return {
        "coefficients": {n: float(v) for n, v in zip(names, fitted.params)},
        "std_errors": {n: float(v) for n, v in zip(names, fitted.bse)},
        "p_values": {n: float(v) for n, v in zip(names, fitted.pvalues)},
        "conf_int": {n: [float(conf[i][0]), float(conf[i][1])] for i, n in enumerate(names)},
        "r_squared": float(fitted.rsquared),
        "adj_r_squared": float(fitted.rsquared_adj),
        "f_statistic": float(fitted.fvalue),
        "f_pvalue": float(fitted.f_pvalue),
        "n_obs": int(fitted.nobs),
        "cov_type": robust,
        "residual_summary": {
            "mean": float(resid.mean()),
            "std": float(resid.std(ddof=1)),
            "min": float(resid.min()),
            "max": float(resid.max()),
            "durbin_watson": float(durbin_watson(resid)),
        },
    }


def analytic_stationarity(series: Sequence[float], max_lag: int = 20) -> Dict[str, Any]:
    """ADF 平稳性检验 + ACF/PACF。"""
    if not _STATSMODELS_AVAILABLE:
        return {"error": "statsmodels not available"}

    values = np.asarray(series, dtype=float)
    if values.size < 8:
        raise ValueError("ADF needs at least 8 observations")
    stat, pvalue, used_lag, nobs, crit, _ = adfuller(values, autolag="AIC")
    nlags = min(max_lag, max(1, values.size // 4))
    return {
        "adf_stat": float(stat),
        "adf_pvalue": float(pvalue),
        "used_lag": int(used_lag),
        "n_obs": int(nobs),
        "is_stationary": bool(pvalue < _ALPHA),
        "critical_values": {k: float(v) for k, v in crit.items()},
        "acf": [float(v) for v in acf(values, nlags=nlags, fft=True)],
        "pacf": [float(v) for v in pacf(values, nlags=nlags, method="ywm")],
    }


def _select_order(values: np.ndarray, max_pdq: int = 2) -> Dict[str, Any]:
    """按 AIC 网格搜索 (p, d, q)，d 由 ADF 结果决定。"""
    try:
        stationarity = analytic_stationarity(values.tolist())
    except ValueError:
        stationarity = {"is_stationary": True}
    d = 0 if stationarity.get("is_stationary", True) else 1
    best = {"aic": float("inf"), "order": (1, d, 0)}
    for p, q in product(range(max_pdq + 1), repeat=2):
        if p == 0 and q == 0:
            continue
        try:
            fit = ARIMA(values, order=(p, d, q)).fit()
        except Exception as _exc:
            logger.debug("Skipped item after error in skills/research/statsmodels_analysis.py:132: %s", _exc)
            continue
        if fit.aic < best["aic"]:
            best = {"aic": float(fit.aic), "order": (p, d, q)}
    return best


def arima_forecast(
    series: Sequence[float],
    order: Sequence[int] | None = None,
    auto_select: bool = False,
    steps: int = 5,
) -> Dict[str, Any]:
    """拟合 ARIMA 并预测未来 steps 期（含 95% 置信区间）。"""
    if not _STATSMODELS_AVAILABLE:
        return {"error": "statsmodels not available"}

    values = np.asarray(series, dtype=float)
    chosen = _select_order(values) if auto_select else None
    pqd = tuple(order) if order else (chosen or {}).get("order", (1, 0, 0))
    fit = ARIMA(values, order=tuple(int(x) for x in pqd)).fit()

    result = fit.get_forecast(steps=int(steps))
    mean = np.asarray(result.predicted_mean, dtype=float)
    ci = np.asarray(result.conf_int(alpha=_ALPHA), dtype=float)
    return {
        "order": [int(x) for x in pqd],
        "aic": float(fit.aic),
        "forecast": mean.tolist(),
        "forecast_ci": {"lower": ci[:, 0].tolist(), "upper": ci[:, 1].tolist()},
        "aic_selected": chosen,
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return statsmodels_analysis()`
    ⇒ 而**本模块没有 `statsmodels_analysis` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
