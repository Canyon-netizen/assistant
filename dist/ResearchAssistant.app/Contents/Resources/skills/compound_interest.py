"""compound_interest skill — 复利计算与定投。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "compound_interest"
SKILL_VERSION = "1.0.0"

# 计息频率
_FREQUENCY = {
    "annual": 1, "semiannual": 2, "quarterly": 4,
    "monthly": 12, "daily": 365,
}


def _periods_per_year(compound: str) -> int:
    if compound not in _FREQUENCY:
        raise ValueError(f"unknown compound frequency: {compound!r}")
    return _FREQUENCY[compound]


# ── 复利核心 ─────────────────────────────────────────────────────────────


def future_value(present: float, annual_rate: float, years: float, compound: str = "annual") -> Dict[str, Any]:
    """复利终值。"""
    if years < 0:
        raise ValueError("years must be non-negative")
    rate = annual_rate / 100.0

    if compound == "continuous":
        factor = math.exp(rate * years)
        formula = f"FV = {present} × e^({rate}×{years})"
    else:
        n = _periods_per_year(compound)
        factor = (1 + rate / n) ** (n * years)
        formula = f"FV = {present} × (1 + {rate}/{n})^({n}×{years})"

    fv = present * factor
    ear = (math.exp(rate) - 1) if compound == "continuous" else (1 + rate / _periods_per_year(compound)) ** _periods_per_year(compound) - 1
    return {
        "value": round(fv, 2),
        "total_interest": round(fv - present, 2),
        "growth_multiple": round(factor, 6),
        "effective_annual_rate_pct": round(ear * 100, 4),
        "doubling_years": round(math.log(2) / math.log(1 + ear), 2) if ear > 0 else None,
        "steps": [formula, f"增长倍数 {factor:.6f}", f"实际年化（EAR）{ear * 100:.4f}%"],
    }


def present_value(future: float, annual_rate: float, years: float, compound: str = "annual") -> Dict[str, Any]:
    """现值。"""
    if years < 0:
        raise ValueError("years must be non-negative")
    rate = annual_rate / 100.0
    if compound == "continuous":
        factor = math.exp(-rate * years)
    else:
        n = _periods_per_year(compound)
        if rate / n <= -1:
            raise ValueError("rate too negative for the chosen frequency")
        factor = (1 + rate / n) ** (-n * years)
    return {
        "value": round(future * factor, 2),
        "discount_factor": round(factor, 6),
        "steps": [f"PV = {future} × 贴现因子 {factor:.6f}"],
    }


def effective_annual_rate(annual_rate: float, compound: str = "annual") -> Dict[str, Any]:
    """名义年利率 → 实际年化收益率（EAR）。"""
    rate = annual_rate / 100.0
    if compound == "continuous":
        ear = math.exp(rate) - 1
    else:
        n = _periods_per_year(compound)
        ear = (1 + rate / n) ** n - 1
    return {
        "effective_annual_rate_pct": round(ear * 100, 4),
        "nominal_rate_pct": annual_rate,
        "compound": compound,
        "spread_pct": round((ear - rate) * 100, 4),
    }


def real_return(nominal_rate: float, inflation_rate: float) -> Dict[str, Any]:
    """费雪方程：实际收益率。"""
    r, i = nominal_rate / 100.0, inflation_rate / 100.0
    if 1 + i <= 0:
        raise ValueError("inflation_rate must be greater than -100%")
    real = (1 + r) / (1 + i) - 1
    return {
        "value": round(real * 100, 4),
        "real_return_pct": round(real * 100, 4),
        "approximation_pct": round((nominal_rate - inflation_rate), 4),
    }


# ── 定投功能 ─────────────────────────────────────────────────────────────


def dca_future_value(
    contribution: float,
    periods: int,
    period_rate: float,
    timing: str = "end",
) -> Dict[str, Any]:
    """等额定投终值（固定收益率假设）。"""
    if periods <= 0:
        raise ValueError("periods must be positive")
    if contribution <= 0:
        raise ValueError("contribution must be positive")
    i = period_rate / 100.0

    if i == 0:
        fv = contribution * periods
        factor = float(periods)
    elif timing == "end":
        factor = ((1 + i) ** periods - 1) / i
        fv = contribution * factor
    elif timing == "begin":
        factor = ((1 + i) ** periods - 1) / i * (1 + i)
        fv = contribution * factor
    else:
        raise ValueError(f"timing must be 'end' or 'begin', got {timing!r}")

    contributed = contribution * periods
    return {
        "future_value": round(fv, 2),
        "total_contributed": round(contributed, 2),
        "total_gain": round(fv - contributed, 2),
        "annuity_factor": round(factor, 6),
        "timing": timing,
    }


def dca_backtest(
    prices: Sequence[float],
    contribution: float,
    final_price: Optional[float] = None,
) -> Dict[str, Any]:
    """按真实价格序列定投。"""
    if len(prices) < 2:
        raise ValueError("need at least 2 price points")
    if any(p <= 0 for p in prices):
        raise ValueError("prices must be positive")

    total_shares = 0.0
    total_contributed = 0.0
    for price in prices:
        total_shares += contribution / float(price)
        total_contributed += contribution

    end_price = float(final_price if final_price is not None else prices[-1])
    final_value = total_shares * end_price
    average_cost = total_contributed / total_shares
    years = (len(prices) - 1) / 12.0
    annualized = (final_value / total_contributed) ** (1 / years) - 1 if years > 0 else None

    lump_shares = total_contributed / float(prices[0])
    lump_value = lump_shares * end_price

    return {
        "shares": round(total_shares, 6),
        "total_contributed": round(total_contributed, 2),
        "final_value": round(final_value, 2),
        "total_gain": round(final_value - total_contributed, 2),
        "return_pct": round((final_value / total_contributed - 1) * 100, 4),
        "average_cost": round(average_cost, 6),
        "final_price": round(end_price, 6),
        "annualized_return_pct": round(annualized * 100, 4) if annualized is not None else None,
        "xirr_pct": round(xirr([-contribution] * len(prices), final_value, periods_per_year=12) * 100, 4),
        "vs_lump_sum": {
            "lump_sum_value": round(lump_value, 2),
            "dca_value": round(final_value, 2),
            "winner": "lump_sum" if lump_value > final_value else "dca",
        },
    }


def xirr(cash_flows: Sequence[float], terminal_value: float, periods_per_year: int = 12) -> float:
    """二分法求 IRR。"""
    flows = list(cash_flows) + [terminal_value]

    def npv(rate: float) -> float:
        return sum(cf / (1 + rate) ** t for t, cf in enumerate(flows))

    low, high = -0.9999, 10.0
    if npv(low) * npv(high) > 0:
        return 0.0
    for _ in range(200):
        mid = (low + high) / 2
        if npv(low) * npv(mid) <= 0:
            high = mid
        else:
            low = mid
    return (low + high) / 2


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    operation: str,
    present_value: Optional[float] = None,
    future_value: Optional[float] = None,
    annual_rate: float = 0.0,
    years: float = 1,
    compound: str = "annual",
    inflation_rate: float = 0.0,
    contribution: Optional[float] = None,
    periods: Optional[int] = None,
    period_rate: float = 0.0,
    timing: str = "end",
    prices: Optional[List[float]] = None,
    final_price: Optional[float] = None,
) -> Dict[str, Any]:
    """统一入口。"""
    if operation == "future_value":
        return future_value(present_value, annual_rate, years, compound)
    if operation == "present_value":
        return present_value(future_value, annual_rate, years, compound)
    if operation == "ear":
        return effective_annual_rate(annual_rate, compound)
    if operation == "real_return":
        return real_return(annual_rate, inflation_rate)
    if operation == "dca_future_value":
        return dca_future_value(contribution, periods, period_rate, timing)
    if operation == "dca_backtest":
        return dca_backtest(prices, contribution, final_price)
    raise ValueError(f"unsupported operation: {operation}")


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.future_value", lambda **kw: future_value(kw["present_value"], kw["annual_rate"], kw["years"], kw.get("compound", "annual")))
    router.register(f"{SKILL_NAME}.present_value", lambda **kw: present_value(kw["future_value"], kw["annual_rate"], kw["years"], kw.get("compound", "annual")))
    router.register(f"{SKILL_NAME}.dca_future_value", dca_future_value)
    router.register(f"{SKILL_NAME}.dca_backtest", dca_backtest)
