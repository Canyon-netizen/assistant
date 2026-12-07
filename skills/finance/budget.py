"""budget skill — 预算编制与执行跟踪。"""
from __future__ import annotations

import calendar
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "budget"
SKILL_VERSION = "1.0.0"

# 50/30/20 的默认分类映射
_NEEDS = ["住房", "水电燃气", "交通通勤", "基本餐饮", "保险", "医疗", "子女教育"]
_WANTS = ["外出就餐", "娱乐", "旅行", "购物", "订阅服务", "其他非必需"]
_SAVINGS = ["应急金", "投资定投", "长期储蓄"]


def _base_income(income: float, variability: str, monthly_incomes: Optional[Sequence[float]]) -> float:
    """波动收入按最低月收入编列。"""
    if variability == "stable":
        if income <= 0:
            raise ValueError("income must be positive")
        return float(income)
    if not monthly_incomes:
        raise ValueError("monthly_incomes is required when income_variability='variable'")
    values = [float(v) for v in monthly_incomes]
    if len(values) < 3:
        raise ValueError("provide at least 3 months of income for a variable-income plan")
    return min(values)


def _split(total: float, categories: Sequence[str], fixed: Dict[str, float]) -> Dict[str, float]:
    """固定支出先占位，余额在剩余类别间均分。"""
    allocated = {name: round(float(fixed.get(name, 0.0)), 2) for name in categories}
    committed = sum(allocated.values())
    flexible = [name for name in categories if name not in fixed]
    remaining = total - committed
    if flexible and remaining > 0:
        share = remaining / len(flexible)
        for name in flexible:
            allocated[name] = round(share, 2)
    return allocated


def create_plan(
    income: float,
    income_variability: str = "stable",
    monthly_incomes: Optional[Sequence[float]] = None,
    fixed_expenses: Optional[Dict[str, float]] = None,
    rule: str = "fifty_thirty_twenty",
    needs_pct: float = 50.0,
    wants_pct: float = 30.0,
    savings_pct: float = 20.0,
    savings_goal: Optional[float] = None,
    emergency_months: int = 6,
) -> Dict[str, Any]:
    """生成月度预算方案。"""
    base = _base_income(income, income_variability, monthly_incomes)
    fixed = {k: float(v) for k, v in (fixed_expenses or {}).items()}
    fixed_total = sum(fixed.values())
    warnings: List[str] = []

    if rule == "fifty_thirty_twenty":
        needs_pct, wants_pct, savings_pct = 50.0, 30.0, 20.0
    elif rule != "custom":
        raise ValueError(f"unknown rule: {rule!r}")

    if abs(needs_pct + wants_pct + savings_pct - 100) > 0.01:
        raise ValueError(f"needs + wants + savings must equal 100")

    savings_amount = float(savings_goal) if savings_goal is not None else base * savings_pct / 100
    if savings_amount > base:
        raise ValueError("savings target exceeds income")

    needs_amount = base - savings_amount if rule == "fifty_thirty_twenty" else base * needs_pct / 100
    wants_amount = base - savings_amount - needs_amount
    if wants_amount < 0:
        warnings.append("wants 分配为负：固定支出或储蓄目标已超过收入，需下调目标")
        wants_amount = 0.0

    residual = base - savings_amount - needs_amount - wants_amount
    feasible = fixed_total <= needs_amount
    if not feasible:
        warnings.append(
            f"固定支出 {round(fixed_total, 2)} 元超过 needs 预算 {round(needs_amount, 2)} 元，"
            f"缺口 {round(fixed_total - needs_amount, 2)} 元"
        )

    emergency_target = fixed_total * int(emergency_months)
    return {
        "base_income": round(base, 2),
        "income_basis": "近数月最低月收入（保守编列）" if income_variability == "variable" else "月收入",
        "allocation": {
            "needs": {"amount": round(needs_amount, 2), "share_pct": round(needs_amount / base * 100, 2),
                      "categories": _split(needs_amount, _NEEDS, fixed)},
            "wants": {"amount": round(wants_amount, 2), "share_pct": round(wants_amount / base * 100, 2),
                      "categories": {name: round(wants_amount / len(_WANTS), 2) for name in _WANTS}},
            "savings": {"amount": round(savings_amount, 2), "share_pct": round(savings_amount / base * 100, 2),
                        "categories": {name: round(savings_amount / len(_SAVINGS), 2) for name in _SAVINGS}},
        },
        "residual": round(residual, 2),
        "feasible": feasible,
        "emergency_fund_target": round(emergency_target, 2),
        "months_to_emergency_fund": round(emergency_target / savings_amount, 1) if savings_amount > 0 else None,
        "warnings": warnings,
    }


# ── 跟踪功能 ─────────────────────────────────────────────────────────────


def track(
    budget: Dict[str, float],
    actual: Dict[str, float],
    as_of_day: Optional[int] = None,
    alert_threshold: float = 0.1,
    year: Optional[int] = None,
    month: Optional[int] = None,
) -> Dict[str, Any]:
    """把实际支出与预算对比。"""
    if not budget:
        raise ValueError("budget must not be empty")

    today = date.today()
    year, month = year or today.year, month or today.month
    day = int(as_of_day or today.day)
    days_in_month = calendar.monthrange(year, month)[1]
    if not 1 <= day <= days_in_month:
        raise ValueError(f"as_of_day must be within 1..{days_in_month}")

    time_progress = day / days_in_month
    items: List[Dict[str, Any]] = []
    alerts: List[str] = []

    for category, cap in budget.items():
        cap = float(cap)
        spent = float(actual.get(category, 0.0))
        used = spent / cap if cap > 0 else 0.0
        pace = used / time_progress if time_progress > 0 else 0.0

        if used > 1.0:
            status = "over_budget"
            alerts.append(f"{category} 已超支 {round(spent - cap, 2)} 元（预算 {cap}）")
        elif pace > 1 + alert_threshold:
            status = "warning"
            alerts.append(
                f"{category} 消耗速度偏快：已用 {round(used * 100, 1)}%，"
                f"而时间进度为 {round(time_progress * 100, 1)}%"
            )
        else:
            status = "on_track"

        items.append({
            "category": category,
            "budget": round(cap, 2),
            "actual": round(spent, 2),
            "remaining": round(cap - spent, 2),
            "used_pct": round(used * 100, 2),
            "pace_ratio": round(pace, 4),
            "status": status,
        })

    total_budget = sum(float(v) for v in budget.values())
    total_actual = sum(float(actual.get(k, 0.0)) for k in budget)
    forecast = total_actual / time_progress if time_progress > 0 else total_actual

    if total_actual > total_budget:
        overall = "over_budget"
    elif any(item["status"] == "warning" for item in items) or forecast > total_budget:
        overall = "warning"
    else:
        overall = "on_track"

    return {
        "mode": "track",
        "period": f"{year:04d}-{month:02d}",
        "as_of_day": day,
        "days_in_month": days_in_month,
        "items": sorted(items, key=lambda i: i["used_pct"], reverse=True),
        "total_budget": round(total_budget, 2),
        "total_actual": round(total_actual, 2),
        "remaining": round(total_budget - total_actual, 2),
        "time_progress_pct": round(time_progress * 100, 2),
        "overall_status": overall,
        "alerts": alerts,
        "month_end_forecast": round(forecast, 2),
        "forecast_over_budget": bool(forecast > total_budget),
        "unbudgeted_categories": sorted(k for k, v in actual.items() if k not in budget and v),
    }


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    mode: str = "plan",
    income: float = 0.0,
    income_variability: str = "stable",
    monthly_incomes: Optional[List[float]] = None,
    fixed_expenses: Optional[Dict[str, float]] = None,
    rule: str = "fifty_thirty_twenty",
    needs_pct: float = 50.0,
    wants_pct: float = 30.0,
    savings_pct: float = 20.0,
    savings_goal: Optional[float] = None,
    emergency_months: int = 6,
    budget: Optional[Dict[str, float]] = None,
    actual: Optional[Dict[str, float]] = None,
    as_of_day: Optional[int] = None,
    alert_threshold: float = 0.1,
    year: Optional[int] = None,
    month: Optional[int] = None,
) -> Dict[str, Any]:
    """统一入口。"""
    if mode == "plan":
        return create_plan(income, income_variability, monthly_incomes, fixed_expenses,
                         rule, needs_pct, wants_pct, savings_pct, savings_goal, emergency_months)
    if mode == "track":
        return track(budget, actual, as_of_day, alert_threshold, year, month)
    raise ValueError(f"unknown mode: {mode}")


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.create_plan", create_plan)
    router.register(f"{SKILL_NAME}.track", track)
