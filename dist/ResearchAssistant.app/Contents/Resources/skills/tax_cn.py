"""tax_cn skill — 中国个人所得税 + 增值税 + 企业所得税。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

SKILL_NAME = "tax_cn"
SKILL_VERSION = "1.0.0"

POLICY_VERSION = "cn-iit-2019-2027"

BASIC_DEDUCTION = 5000.0

# 累计预扣预缴税率表：(累计应纳税所得额上限, 税率, 速算扣除数)
_CUMULATIVE_BRACKETS = [
    (36_000.0, 0.03, 0.0),
    (144_000.0, 0.10, 2_520.0),
    (300_000.0, 0.20, 16_920.0),
    (420_000.0, 0.25, 31_920.0),
    (660_000.0, 0.30, 52_920.0),
    (960_000.0, 0.35, 85_920.0),
    (float("inf"), 0.45, 181_920.0),
]

# 年终奖单独计税：按月换算后的综合所得税率表
_MONTHLY_BRACKETS = [
    (3_000.0, 0.03, 0.0),
    (12_000.0, 0.10, 210.0),
    (25_000.0, 0.20, 1_410.0),
    (35_000.0, 0.25, 2_660.0),
    (55_000.0, 0.30, 4_410.0),
    (80_000.0, 0.35, 7_160.0),
    (float("inf"), 0.45, 15_160.0),
]

# 企业所得税
_CIT_RATE = 0.25
_SMALL_MICRO_RATE = 0.05
_SMALL_MICRO_CAP = 3_000_000.0


def _rate(table, taxable: float) -> tuple[float, float]:
    """返回 (税率, 速算扣除数)。"""
    for upper, rate, quick in table:
        if taxable <= upper:
            return rate, quick
    return table[-1][1], table[-1][2]


# ── 个人所得税 ─────────────────────────────────────────────────────────────


def salary_tax(
    monthly_salary: float,
    months: int = 12,
    social_insurance: float = 0.0,
    special_deductions: float = 0.0,
) -> Dict[str, Any]:
    """按累计预扣预缴法逐月计算工资薪金个税。"""
    if monthly_salary < 0 or social_insurance < 0 or special_deductions < 0:
        raise ValueError("salary and deductions must be non-negative")

    schedule: List[Dict[str, Any]] = []
    cumulative_income = cumulative_tax = 0.0
    for month in range(1, int(months) + 1):
        cumulative_income += monthly_salary
        taxable = max(
            cumulative_income
            - BASIC_DEDUCTION * month
            - social_insurance * month
            - special_deductions * month,
            0.0,
        )
        rate, quick = _rate(_CUMULATIVE_BRACKETS, taxable)
        due = max(taxable * rate - quick, 0.0)
        month_tax = round(due - cumulative_tax, 2)
        cumulative_tax = due
        schedule.append({
            "month": month,
            "cumulative_taxable": round(taxable, 2),
            "rate_pct": round(rate * 100, 2),
            "cumulative_tax": round(due, 2),
            "month_tax": month_tax,
            "net_salary": round(monthly_salary - social_insurance - month_tax, 2),
        })

    annual_tax = round(cumulative_tax, 2)
    annual_gross = monthly_salary * int(months)
    return {
        "mode": "salary",
        "tax": annual_tax,
        "net_income": round(annual_gross - social_insurance * int(months) - annual_tax, 2),
        "effective_rate_pct": round(annual_tax / annual_gross * 100, 4) if annual_gross else 0.0,
        "marginal_rate_pct": schedule[-1]["rate_pct"] if schedule else 0.0,
        "monthly_schedule": schedule,
        "steps": [
            f"年收入合计 {round(annual_gross, 2)} 元",
            f"减除费用 {BASIC_DEDUCTION} × {months} 元",
            f"专项扣除（社保公积金）{round(social_insurance * months, 2)} 元",
            f"专项附加扣除 {round(special_deductions * months, 2)} 元",
            f"全年应纳税额 {annual_tax} 元",
        ],
        "policy_version": POLICY_VERSION,
    }


def bonus_tax(bonus: float, mode: str = "separate") -> Dict[str, Any]:
    """年终奖个税。"""
    if bonus < 0:
        raise ValueError("bonus must be non-negative")
    if mode == "separate":
        monthly_equivalent = bonus / 12.0
        rate, quick = _rate(_MONTHLY_BRACKETS, monthly_equivalent)
        tax = max(bonus * rate - quick, 0.0)
        steps = [
            f"年终奖 {bonus} 元 ÷ 12 = {round(monthly_equivalent, 2)} 元（用于查表）",
            f"适用税率 {rate * 100:.0f}%，速算扣除数 {quick}",
            f"应纳税额 = {bonus} × {rate} - {quick} = {round(tax, 2)} 元",
        ]
    elif mode == "combined":
        rate, quick = _rate(_CUMULATIVE_BRACKETS, bonus)
        tax = max(bonus * rate - quick, 0.0)
        steps = [f"并入综合所得后按年度税率表：{rate * 100:.0f}%，速算扣除数 {quick}"]
    else:
        raise ValueError(f"unknown mode: {mode!r}")

    return {
        "mode": f"bonus-{mode}",
        "tax": round(tax, 2),
        "net_bonus": round(bonus - tax, 2),
        "effective_rate_pct": round(tax / bonus * 100, 4) if bonus else 0.0,
        "steps": steps,
        "policy_version": POLICY_VERSION,
    }


# ── 增值税与企业税 ─────────────────────────────────────────────────────────────


def vat(
    revenue: float,
    taxpayer: str = "small_scale",
    input_vat: float = 0.0,
    vat_rate: float = 0.13,
    levy_rate: float = 0.03,
    price_includes_vat: bool = False,
) -> Dict[str, Any]:
    """计算增值税。"""
    if revenue < 0 or input_vat < 0:
        raise ValueError("revenue and input_vat must be non-negative")

    net_revenue = revenue / (1 + (vat_rate if taxpayer == "general" else levy_rate)) \
        if price_includes_vat else revenue

    if taxpayer == "general":
        output_vat = net_revenue * vat_rate
        payable = output_vat - input_vat
        carried = -payable if payable < 0 else 0.0
        payable = max(payable, 0.0)
        steps = [
            f"不含税收入 {round(net_revenue, 2)} 元",
            f"销项税额 = 收入 × {vat_rate} = {round(output_vat, 2)} 元",
            f"可抵扣进项税额 {input_vat} 元",
            f"应纳税额 = 销项 - 进项 = {round(payable, 2)} 元"
            + (f"（进项留抵 {round(carried, 2)} 元结转下期）" if carried else ""),
        ]
    elif taxpayer == "small_scale":
        output_vat = net_revenue * levy_rate
        payable = output_vat
        carried = 0.0
        steps = [
            f"不含税收入 {round(net_revenue, 2)} 元",
            f"征收率 {levy_rate * 100:.1f}% → 应纳税额 {round(payable, 2)} 元",
            "小规模纳税人不得抵扣进项税",
        ]
    else:
        raise ValueError(f"unknown taxpayer: {taxpayer!r}")

    return {
        "mode": "vat",
        "vat_payable": round(payable, 2),
        "output_vat": round(output_vat, 2),
        "input_vat": round(input_vat, 2) if taxpayer == "general" else 0.0,
        "credit_carried_forward": round(carried, 2),
        "net_revenue": round(net_revenue, 2),
        "effective_rate_pct": round(payable / net_revenue * 100, 4) if net_revenue else 0.0,
        "steps": steps,
        "policy_version": POLICY_VERSION,
    }


def surcharges(
    vat_amount: float,
    city_rate: float = 0.07,
    education_rate: float = 0.03,
    local_education_rate: float = 0.02,
) -> Dict[str, Any]:
    """附加税费。"""
    if vat_amount < 0:
        raise ValueError("vat_amount must be non-negative")
    city = vat_amount * city_rate
    education = vat_amount * education_rate
    local_education = vat_amount * local_education_rate
    total = city + education + local_education
    return {
        "surcharges": {
            "city": round(city, 2),
            "education": round(education, 2),
            "local_education": round(local_education, 2),
            "total": round(total, 2),
        },
        "effective_rate_pct": round(total / vat_amount * 100, 4) if vat_amount else 0.0,
        "steps": [
            f"城建税 = {vat_amount} × {city_rate} = {round(city, 2)} 元",
            f"教育费附加 = {vat_amount} × {education_rate} = {round(education, 2)} 元",
            f"地方教育附加 = {vat_amount} × {local_education_rate} = {round(local_education, 2)} 元",
            f"附加税费合计 {round(total, 2)} 元",
        ],
        "policy_version": POLICY_VERSION,
    }


def corporate_income_tax(taxable_profit: float, small_micro: bool = True) -> Dict[str, Any]:
    """企业所得税。"""
    if taxable_profit <= 0:
        return {"cit": 0.0, "effective_rate_pct": 0.0, "note": "亏损或应纳税所得额 <= 0，不缴纳企业所得税"}

    if small_micro and taxable_profit <= _SMALL_MICRO_CAP:
        rate, note = _SMALL_MICRO_RATE, "符合小型微利企业条件（应纳税所得额 <= 300 万）"
    else:
        rate, note = _CIT_RATE, "不适用小微优惠，按法定税率 25% 计算"
    return {
        "cit": round(taxable_profit * rate, 2),
        "effective_rate_pct": round(rate * 100, 4),
        "marginal_rate_pct": round(rate * 100, 4),
        "note": note + "；请以最新政策文件与税务师意见为准",
        "policy_version": POLICY_VERSION,
    }


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    mode: str = "salary",
    monthly_salary: float = 0.0,
    months: int = 12,
    social_insurance: float = 0.0,
    special_deductions: float = 0.0,
    bonus: float = 0.0,
    bonus_mode: str = "separate",
    revenue: float = 0.0,
    taxpayer: str = "small_scale",
    input_vat: float = 0.0,
    vat_rate: float = 0.13,
    levy_rate: float = 0.03,
    price_includes_vat: bool = False,
    vat_amount: float = 0.0,
    city_rate: float = 0.07,
    education_rate: float = 0.03,
    local_education_rate: float = 0.02,
    taxable_profit: float = 0.0,
    small_micro: bool = True,
) -> Dict[str, Any]:
    """统一入口。"""
    if mode == "salary":
        return salary_tax(monthly_salary, months, social_insurance, special_deductions)
    if mode == "bonus":
        return bonus_tax(bonus, bonus_mode)
    if mode == "vat":
        return vat(revenue, taxpayer, input_vat, vat_rate, levy_rate, price_includes_vat)
    if mode == "surcharge":
        return surcharges(vat_amount, city_rate, education_rate, local_education_rate)
    if mode == "cit":
        return corporate_income_tax(taxable_profit, small_micro)
    raise ValueError(f"unknown mode: {mode}")


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.salary_tax", salary_tax)
    router.register(f"{SKILL_NAME}.bonus_tax", bonus_tax)
    router.register(f"{SKILL_NAME}.vat", vat)
    router.register(f"{SKILL_NAME}.surcharges", surcharges)
    router.register(f"{SKILL_NAME}.corporate_income_tax", corporate_income_tax)
