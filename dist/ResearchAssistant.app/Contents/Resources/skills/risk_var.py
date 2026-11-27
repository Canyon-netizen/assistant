"""risk_var skill — VaR 风险与压力测试。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "risk_var"
SKILL_VERSION = "1.0.0"

try:
    import numpy as np
    from scipy import stats
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False

_MIN_OBSERVATIONS = 60

# 历史情景
_SCENARIOS: Dict[str, Dict[str, float]] = {
    "gfc_2008": {"equity": -0.50, "bond": 0.05, "real_estate": -0.30,
                 "commodity": -0.35, "cash": 0.0, "crypto": -0.60},
    "covid_2020": {"equity": -0.34, "bond": 0.08, "real_estate": -0.10,
                   "commodity": -0.25, "cash": 0.0, "crypto": -0.45},
    "a_share_2015": {"equity": -0.45, "bond": 0.03, "real_estate": -0.05,
                     "commodity": -0.20, "cash": 0.0, "crypto": -0.30},
    "rate_hike_2022": {"equity": -0.25, "bond": -0.15, "real_estate": -0.12,
                       "commodity": 0.10, "cash": 0.01, "crypto": -0.65},
}

# 风险承受力问卷
_QUESTIONNAIRE = {
    "q1_horizon": [1, 2, 3, 4],
    "q2_experience": [1, 2, 3, 4],
    "q3_loss_tolerance": [1, 2, 3, 4],
    "q4_income_stability": [1, 2, 3, 4],
    "q5_goal": [1, 2, 3, 4],
}
_LEVELS = [(8, "保守型", (0.0, 0.2)), (13, "稳健型", (0.2, 0.4)),
           (17, "平衡型", (0.4, 0.6)), (20, "成长型", (0.6, 0.8))]


def _portfolio_returns(returns: Dict[str, Sequence[float]], weights: Optional[Dict[str, float]]) -> List[float]:
    """等长对齐后按权重合成组合日收益序列。"""
    if not _HAS_NUMPY:
        raise ImportError("numpy and scipy are required for risk calculations")

    symbols = list(returns)
    if not symbols:
        raise ValueError(
            "returns 为空：请至少给出一个标的及其日收益率序列，例如 "
            '{"AAPL": [0.012, -0.004, 0.008, ...]}（每条至少 '
            f"{_MIN_OBSERVATIONS} 个观测点）"
        )
    length = min(len(returns[s]) for s in symbols)
    if length < _MIN_OBSERVATIONS:
        shortest = min(symbols, key=lambda s: len(returns[s]))
        raise ValueError(
            f"收益率序列太短：至少需要每条 {_MIN_OBSERVATIONS} 个观测点，"
            f"当前最短的是 {shortest!r}（{length} 个）。"
            "请补充历史日收益数据，或对齐各标的后再传"
        )
    matrix = np.array([list(returns[s])[-length:] for s in symbols], dtype=float)
    if weights:
        total = sum(float(weights.get(s, 0.0)) for s in symbols)
        if total <= 0:
            raise ValueError("weights must sum to a positive number")
        w = np.array([float(weights.get(s, 0.0)) / total for s in symbols])
    else:
        w = np.full(len(symbols), 1.0 / len(symbols))
    return (matrix.T @ w).tolist()


def value_at_risk(
    portfolio_returns: List[float],
    confidence: float = 0.95,
    horizon_days: int = 1,
) -> Dict[str, float]:
    """历史模拟 VaR/CVaR。"""
    if not _HAS_NUMPY:
        raise ImportError("numpy is required")

    scale = math.sqrt(horizon_days)
    alpha = 1 - confidence
    arr = np.array(portfolio_returns)
    quantile = float(np.quantile(arr, alpha)) * scale
    tail = arr[arr <= quantile / scale]
    cvar = float(tail.mean()) * scale if tail.size else quantile

    return {
        "var_pct": round(quantile * 100, 4),
        "cvar_pct": round(cvar * 100, 4),
        "tail_observations": int(tail.size),
    }


def parametric_var(
    portfolio_returns: List[float],
    confidence: float = 0.95,
    horizon_days: int = 1,
) -> Dict[str, float]:
    """参数法（正态假设）。"""
    if not _HAS_NUMPY:
        raise ImportError("numpy is required")

    arr = np.array(portfolio_returns)
    mu = float(np.mean(arr))
    sigma = float(np.std(arr, ddof=1))
    z = stats.norm.ppf(1 - confidence)
    var = (mu + z * sigma) * math.sqrt(horizon_days)
    cvar = (mu - sigma * stats.norm.pdf(z) / (1 - confidence)) * math.sqrt(horizon_days)
    return {
        "var_pct": round(var * 100, 4),
        "cvar_pct": round(cvar * 100, 4),
        "z_score": round(float(z), 6),
        "sigma_daily_pct": round(sigma * 100, 4),
    }


def run(
    returns: Dict[str, Sequence[float]],
    weights: Optional[Dict[str, float]] = None,
    portfolio_value: float = 1_000_000.0,
    confidence: Sequence[float] = (0.95, 0.99),
    horizon_days: int = 1,
    method: str = "both",
    periods_per_year: int = 252,
) -> Dict[str, Any]:
    """计算组合在多个置信水平下的 VaR/CVaR。"""
    if not _HAS_NUMPY:
        return _mock_var(portfolio_value)

    series = _portfolio_returns(returns, weights)
    results: List[Dict[str, Any]] = []

    for level in confidence:
        if method in ("historical", "both"):
            hist = value_at_risk(series, level, horizon_days)
            results.append({
                "method": "historical", "confidence": level, "horizon_days": horizon_days,
                **hist,
                "var_amount": round(portfolio_value * hist["var_pct"] / 100, 2),
                "cvar_amount": round(portfolio_value * hist["cvar_pct"] / 100, 2),
            })
        if method in ("parametric", "both"):
            para = parametric_var(series, level, horizon_days)
            results.append({
                "method": "parametric", "confidence": level, "horizon_days": horizon_days,
                **para,
                "var_amount": round(portfolio_value * para["var_pct"] / 100, 2),
                "cvar_amount": round(portfolio_value * para["cvar_pct"] / 100, 2),
            })

    arr = np.array(series)
    return {
        "results": results,
        "portfolio_value": portfolio_value,
        "portfolio_returns_summary": {
            "mean": round(float(np.mean(arr)), 8),
            "std": round(float(np.std(arr, ddof=1)), 8),
            "skew": round(float(stats.skew(arr)), 4),
            "excess_kurtosis": round(float(stats.kurtosis(arr)), 4),
            "min": round(float(np.min(arr)), 6),
            "max": round(float(np.max(arr)), 6),
            "data_points": int(arr.size),
        },
        "method_notes": {
            "historical": "直接取经验分位，不假设分布",
            "parametric": "正态假设，计算稳定但对厚尾资产低估风险",
            "scaling": f"持有期用 √t 缩放（t={horizon_days}）",
        },
        "disclaimer": "VaR 是统计估计而非最大损失上限，极端行情下实际亏损可能远超 VaR。",
    }


def _mock_var(portfolio_value: float) -> Dict[str, Any]:
    """无 numpy 时的 mock 数据。"""
    return {
        "results": [],
        "portfolio_value": portfolio_value,
        "warning": "numpy/scipy not available - VaR calculation unavailable",
    }


# ── 压力测试 ─────────────────────────────────────────────────────────────


def stress_test(
    exposures: Dict[str, float],
    scenarios: Optional[Sequence[str]] = None,
    custom_shocks: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """把历史/自定义冲击应用到当前敞口。"""
    if not exposures:
        raise ValueError("exposures must not be empty")
    if any(v < 0 for v in exposures.values()):
        raise ValueError("exposures must be non-negative market values")

    selected = list(scenarios or ["gfc_2008", "covid_2020", "rate_hike_2022"])
    total_exposure = sum(float(v) for v in exposures.values())
    results: List[Dict[str, Any]] = []

    for name in selected:
        shocks = custom_shocks if name == "custom" else _SCENARIOS.get(name)
        if shocks is None:
            raise ValueError(f"unknown scenario {name!r}")
        if name == "custom" and not custom_shocks:
            raise ValueError("scenario 'custom' requires custom_shocks")

        by_class: Dict[str, Dict[str, float]] = {}
        total_loss = 0.0
        for asset_class, value in exposures.items():
            shock = float(shocks.get(asset_class, 0.0))
            loss = float(value) * shock
            total_loss += loss
            by_class[asset_class] = {
                "exposure": round(float(value), 2),
                "shock_pct": round(shock * 100, 2),
                "loss": round(loss, 2),
            }
        results.append({
            "scenario": name,
            "total_loss": round(total_loss, 2),
            "loss_pct": round(total_loss / total_exposure * 100, 4) if total_exposure else 0.0,
            "by_class": by_class,
        })

    worst = min(results, key=lambda item: item["loss_pct"])
    return {
        "scenarios": results,
        "total_exposure": round(total_exposure, 2),
        "worst_case": {"scenario": worst["scenario"], "loss_pct": worst["loss_pct"]},
        "note": "情景冲击为历史经验值的简化映射",
        "disclaimer": "压力测试结果不构成投资建议。",
    }


def risk_profile_score(answers: Dict[str, int]) -> Dict[str, Any]:
    """问卷打分并映射风险等级。"""
    missing = [q for q in _QUESTIONNAIRE if q not in answers]
    if missing:
        raise ValueError(f"missing answers for: {', '.join(sorted(missing))}")

    score = 0
    for question, options in _QUESTIONNAIRE.items():
        index = int(answers[question])
        if not 0 <= index < len(options):
            raise ValueError(f"{question} answer must be in 0..{len(options) - 1}")
        score += options[index]

    level, equity_range = "进取型", (0.8, 1.0)
    for threshold, name, bounds in _LEVELS:
        if score <= threshold:
            level, equity_range = name, bounds
            break

    return {
        "profile": {
            "score": score,
            "max_score": sum(max(v) for v in _QUESTIONNAIRE.values()),
            "level": level,
            "suggested_equity_range": [round(equity_range[0], 2), round(equity_range[1], 2)],
            "advice": f"建议权益类资产占比 {equity_range[0] * 100:.0f}%-{equity_range[1] * 100:.0f}%，并保留 3-6 个月生活费的现金储备",
        },
        "questionnaire_version": "rp-v1",
        "disclaimer": "问卷结果仅为一般性参考，不构成适当性评估或投资建议。",
    }


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.stress_test", stress_test)
    router.register(f"{SKILL_NAME}.risk_profile", risk_profile_score)
