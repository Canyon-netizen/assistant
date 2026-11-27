"""loan skill — 贷款等额本息/等额本金/提前还款计算。"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

SKILL_NAME = "loan"
SKILL_VERSION = "1.0.0"


def annuity_payment(principal: float, monthly_rate: float, periods: int) -> float:
    """等额本息月供 M = P·i·(1+i)^n / ((1+i)^n - 1)；i=0 时退化为 P/n。"""
    if periods <= 0:
        raise ValueError("periods must be positive")
    if monthly_rate <= 0:
        return principal / periods
    factor = (1 + monthly_rate) ** periods
    return principal * monthly_rate * factor / (factor - 1)


def _months(years: float, months: Optional[int]) -> int:
    count = int(months) if months else int(round(float(years) * 12))
    if count <= 0:
        raise ValueError("loan term must be at least 1 month")
    if count > 600:
        raise ValueError(f"term too long: {count} months (max 600 = 50 years)")
    return count


def annuity_schedule(principal: float, annual_rate: float, periods: int) -> Dict[str, Any]:
    """逐期计划表；最后一期用尾差修正，保证本金恰好还清。"""
    monthly_rate = annual_rate / 100.0 / 12.0
    payment = annuity_payment(principal, monthly_rate, periods)
    balance = float(principal)
    schedule: List[Dict[str, Any]] = []
    total_interest = 0.0

    for period in range(1, periods + 1):
        interest = balance * monthly_rate
        principal_part = payment - interest
        if period == periods:
            principal_part = balance
            payment_this = principal_part + interest
        else:
            payment_this = payment
        balance = max(balance - principal_part, 0.0)
        total_interest += interest
        schedule.append({
            "period": period,
            "payment": round(payment_this, 2),
            "principal_part": round(principal_part, 2),
            "interest_part": round(interest, 2),
            "remaining": round(balance, 2),
        })

    return {
        "method": "annuity",
        "monthly_payment": round(payment, 2),
        "first_payment": schedule[0]["payment"],
        "last_payment": schedule[-1]["payment"],
        "total_payment": round(principal + total_interest, 2),
        "total_interest": round(total_interest, 2),
        "total_interest_ratio_pct": round(total_interest / principal * 100, 4) if principal else 0.0,
        "schedule": schedule,
    }


def equal_principal_schedule(principal: float, annual_rate: float, periods: int) -> Dict[str, Any]:
    """等额本金：每月本金固定，利息随剩余本金递减。"""
    monthly_rate = annual_rate / 100.0 / 12.0
    principal_part = principal / periods
    balance = float(principal)
    schedule: List[Dict[str, Any]] = []
    total_interest = 0.0

    for period in range(1, periods + 1):
        interest = balance * monthly_rate
        payment = principal_part + interest
        balance = max(balance - principal_part, 0.0)
        total_interest += interest
        schedule.append({
            "period": period,
            "payment": round(payment, 2),
            "principal_part": round(principal_part, 2),
            "interest_part": round(interest, 2),
            "remaining": round(balance, 2),
        })

    return {
        "method": "equal_principal",
        "first_payment": schedule[0]["payment"],
        "last_payment": schedule[-1]["payment"],
        "payment_decline": round(schedule[0]["payment"] - schedule[-1]["payment"], 2),
        "total_payment": round(principal + total_interest, 2),
        "total_interest": round(total_interest, 2),
        "total_interest_ratio_pct": round(total_interest / principal * 100, 4) if principal else 0.0,
        "schedule": schedule,
    }


def prepayment(
    principal: float,
    annual_rate: float,
    periods: int,
    prepay_amount: float,
    prepay_period: int,
    prepay_mode: str = "shorten_term",
    method: str = "annuity",
) -> Dict[str, Any]:
    """提前还款测算：缩期（月供不变）或减额（期限不变）。"""
    if prepay_period < 1 or prepay_period > periods:
        raise ValueError(f"prepay_period must be within 1..{periods}")
    if prepay_amount <= 0:
        raise ValueError("prepay_amount must be positive")

    base = (annuity_schedule if method == "annuity" else equal_principal_schedule)(
        principal, annual_rate, periods
    )
    monthly_rate = annual_rate / 100.0 / 12.0
    balance = base["schedule"][prepay_period - 1]["remaining"]
    if prepay_amount >= balance:
        return {
            "prepay_mode": prepay_mode,
            "interest_saved": round(base["total_interest"] - sum(
                row["interest_part"] for row in base["schedule"][:prepay_period]
            ), 2),
            "new_remaining_periods": 0,
            "new_payment": 0.0,
            "note": "提前还款额已覆盖全部剩余本金，贷款结清",
        }

    new_balance = balance - prepay_amount
    remaining = periods - prepay_period
    paid_interest = sum(row["interest_part"] for row in base["schedule"][:prepay_period])

    if prepay_mode == "shorten_term":
        payment = base["monthly_payment"] if method == "annuity" else base["schedule"][prepay_period - 1]["payment"]
        if monthly_rate > 0:
            try:
                ratio = payment / (payment - new_balance * monthly_rate)
                if ratio > 0:
                    new_periods = int(math.log(ratio) / math.log(1 + monthly_rate))
                else:
                    new_periods = remaining
            except (ValueError, ZeroDivisionError):
                new_periods = remaining
        else:
            new_periods = int(new_balance / payment) if payment > 0 else remaining
        new_payment = round(payment, 2)
    elif prepay_mode == "reduce_payment":
        new_periods = remaining
        if method == "annuity":
            new_payment = round(annuity_payment(new_balance, monthly_rate, remaining), 2)
        else:
            new_payment = round(new_balance / remaining + new_balance * monthly_rate, 2)
    else:
        raise ValueError(f"unknown prepay_mode: {prepay_mode!r}")

    if method == "annuity":
        future_interest = new_payment * new_periods - new_balance
    else:
        future_interest = sum(
            (new_balance - k * new_balance / new_periods) * monthly_rate for k in range(new_periods)
        )
    baseline_future = base["total_interest"] - paid_interest

    return {
        "prepay_mode": prepay_mode,
        "method": method,
        "prepay_amount": prepay_amount,
        "prepay_period": prepay_period,
        "remaining_after_prepay": round(new_balance, 2),
        "interest_saved": round(baseline_future - future_interest, 2),
        "new_remaining_periods": int(new_periods),
        "new_payment": new_payment,
        "note": "缩期省息更多但月供压力不变；减额降低月供但省息较少",
    }


def compare_methods(principal: float, annual_rate: float, periods: int) -> Dict[str, Any]:
    """等额本息 vs 等额本金：总利息差与首月压力差。"""
    a = annuity_schedule(principal, annual_rate, periods)
    b = equal_principal_schedule(principal, annual_rate, periods)
    return {
        "comparison": {
            "annuity": {"monthly_payment": a["monthly_payment"], "total_interest": a["total_interest"]},
            "equal_principal": {
                "first_payment": b["first_payment"],
                "last_payment": b["last_payment"],
                "total_interest": b["total_interest"],
            },
            "interest_saving": round(a["total_interest"] - b["total_interest"], 2),
            "first_payment_diff": round(b["first_payment"] - a["monthly_payment"], 2),
        },
        "note": "等额本金总利息更少，但前期月供更高；选择取决于现金流而非单纯省息",
    }


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    principal: float,
    annual_rate: float,
    years: float = 30,
    months: Optional[int] = None,
    method: str = "annuity",
    include_schedule: bool = True,
    prepay_amount: float = 0.0,
    prepay_period: int = 0,
    prepay_mode: str = "shorten_term",
) -> Dict[str, Any]:
    """计算还款计划。"""
    if principal <= 0:
        raise ValueError("principal must be positive")
    if annual_rate < 0:
        raise ValueError("annual_rate must be non-negative (%)")

    periods = _months(years, months)

    if prepay_amount > 0:
        return prepayment(principal, annual_rate, periods, prepay_amount, prepay_period, prepay_mode, method)

    if method == "annuity":
        result = annuity_schedule(principal, annual_rate, periods)
    elif method == "equal_principal":
        result = equal_principal_schedule(principal, annual_rate, periods)
    else:
        raise ValueError(f"unknown method: {method}")

    principal_sum = round(sum(row["principal_part"] for row in result["schedule"]), 2)
    result["checks"] = {
        "principal_sum": principal_sum,
        "interest_sum": round(sum(row["interest_part"] for row in result["schedule"]), 2),
        "is_consistent": abs(principal_sum - principal) < 0.05,
    }
    if not include_schedule:
        result.pop("schedule", None)
    return result


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.annuity", lambda **kw: annuity_schedule(kw["principal"], kw["annual_rate"], kw["periods"]))
    router.register(f"{SKILL_NAME}.equal_principal", lambda **kw: equal_principal_schedule(kw["principal"], kw["annual_rate"], kw["periods"]))
    router.register(f"{SKILL_NAME}.prepayment", prepayment)
    router.register(f"{SKILL_NAME}.compare", compare_methods)
