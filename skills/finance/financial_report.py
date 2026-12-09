"""financial_report skill — 财报数据抽取与财务比率分析。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "financial_report"
SKILL_VERSION = "1.0.0"

# 每个科目对应多个别名
_ITEM_PATTERNS = {
    "revenue": ["营业总收入", "营业收入", "revenue", "total revenue", "net sales"],
    "cost_of_revenue": ["营业成本", "营业总成本", "cost of revenue", "cost of goods sold"],
    "gross_profit": ["毛利", "gross profit"],
    "operating_profit": ["营业利润", "operating income", "operating profit"],
    "net_profit": ["归属于母公司股东的净利润", "归母净利润", "净利润", "net income"],
    "total_assets": ["资产总计", "总资产", "total assets"],
    "total_liabilities": ["负债合计", "总负债", "total liabilities"],
    "equity": ["所有者权益合计", "股东权益", "total equity", "shareholders' equity"],
    "current_assets": ["流动资产合计", "current assets"],
    "current_liabilities": ["流动负债合计", "current liabilities"],
    "inventory": ["存货", "inventory"],
    "operating_cash_flow": ["经营活动产生的现金流量净额", "经营现金流", "operating cash flow"],
}

# 单位量级
_SCALE = {"元": 1.0, "千元": 1e3, "万元": 1e4, "亿": 1e8, "亿元": 1e8,
          "million": 1e6, "billion": 1e9, "thousand": 1e3}
_OUT_UNIT = {"yuan": 1.0, "wan": 1e4, "yi": 1e8, "million": 1e6, "billion": 1e9}

_NUM_RE = re.compile(r"([\d,]+(?:\.\d+)?)")
_PERIOD_RE = re.compile(r"(20\d{2})\s*年?\s*(?:年度|年报|A)?|(20\d{2})\s*[Qq]([1-4])")


def _to_float(raw: str) -> float:
    return float(raw.replace(",", ""))


def extract(
    text: str,
    items: Optional[Sequence[str]] = None,
    unit: str = "yuan",
    currency: str = "CNY",
) -> Dict[str, Any]:
    """按科目别名在正文中定位数字，并归一化到目标单位。"""
    if not text or not text.strip():
        raise ValueError("text must not be empty")

    # 检测单位
    scale = 1.0
    scale_name = "元"
    for name, factor in _SCALE.items():
        if f"单位：{name}" in text or f"单位:{name}" in text or re.search(
            rf"\(\s*(?:in\s+)?{name}s?\s*\)", text, re.IGNORECASE
        ):
            scale, scale_name = factor, name
            break

    target_scale = _OUT_UNIT.get(unit, 1.0)
    period = _detect_period(text)
    wanted: List[str] = list(items) if items else list(_ITEM_PATTERNS)

    found: Dict[str, Dict[str, Any]] = {}
    warnings: List[str] = []
    for key in wanted:
        for alias in _ITEM_PATTERNS.get(key, []):
            match = re.search(rf"{re.escape(alias)}[^\d\-\n]{{0,20}}(-?{_NUM_RE.pattern})", text, re.IGNORECASE)
            if not match:
                continue
            raw = match.group(1)
            # 括号数字表示负数
            value = -_to_float(raw) if f"({raw})" in text[max(0, match.start() - 2): match.end() + 2] else _to_float(raw)
            found[key] = {
                "value": round(value * scale / target_scale, 4),
                "unit": unit,
                "currency": currency,
                "period": period,
                "source_snippet": match.group(0)[:80],
                "confidence": 1.0 if alias == _ITEM_PATTERNS[key][0] else 0.7,
            }
            break
        if key not in found:
            warnings.append(f"未匹配到科目 {key}")

    return {
        "items": found,
        "missing_items": [k for k in wanted if k not in found],
        "detected_scale": scale_name,
        "period_detected": period,
        "unit_used": {"output": unit, "output_factor": target_scale},
        "warnings": warnings,
    }


def _detect_period(text: str) -> Optional[str]:
    """识别报告期间。"""
    quarter = re.search(r"(20\d{2})\s*[Qq]([1-4])|(20\d{2})年\s*第?([一二三四])季度", text)
    if quarter:
        year = quarter.group(1) or quarter.group(3)
        quarter_number = quarter.group(2) or "一二三四".index(quarter.group(4)) + 1
        return f"{year}Q{quarter_number}"
    year = re.search(r"(20\d{2})\s*年?\s*(?:年度报告|年报|annual report)", text, re.IGNORECASE)
    return f"{year.group(1)}A" if year else None


def _safe_div(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    """除零 / 缺值一律返回 None。"""
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def ratios(statements: Dict[str, Dict[str, float]],
           benchmark: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """计算四类财务比率。"""
    current = statements.get("current", {})
    prior = statements.get("prior", {})
    missing: List[str] = []

    def get(key: str, source: Optional[Dict[str, float]] = None):
        source = current if source is None else source
        value = source.get(key)
        if value is None:
            missing.append(key)
        return value

    revenue, cost = get("revenue"), get("cost_of_revenue")
    net_profit, assets, equity = get("net_profit"), get("total_assets"), get("equity")
    liabilities = get("total_liabilities", current) or (assets - equity if assets and equity else None)
    current_assets, current_liabilities = get("current_assets"), get("current_liabilities")
    inventory = current.get("inventory")

    gross = (revenue - cost) if revenue is not None and cost is not None else None
    avg_assets = (assets + prior["total_assets"]) / 2 if assets and prior.get("total_assets") else assets
    avg_equity = (equity + prior["equity"]) / 2 if equity and prior.get("equity") else equity

    def pct(value: Optional[float]) -> Optional[float]:
        return round(value * 100, 4) if value is not None else None

    return {
        "profitability": {
            "gross_margin_pct": pct(_safe_div(gross, revenue)),
            "net_margin_pct": pct(_safe_div(net_profit, revenue)),
            "roe_pct": pct(_safe_div(net_profit, avg_equity)),
            "roa_pct": pct(_safe_div(net_profit, avg_assets)),
        },
        "efficiency": {
            "asset_turnover": round(_safe_div(revenue, avg_assets) or 0.0, 4) if revenue and avg_assets else None,
            "inventory_turnover": round(_safe_div(cost, inventory) or 0.0, 4) if cost and inventory else None,
        },
        "solvency": {
            "current_ratio": round(_safe_div(current_assets, current_liabilities) or 0.0, 4)
            if current_assets and current_liabilities else None,
            "quick_ratio": round(_safe_div(
                (current_assets - (inventory or 0)) if current_assets else None, current_liabilities
            ) or 0.0, 4) if current_assets and current_liabilities else None,
            "debt_to_asset_pct": pct(_safe_div(liabilities, assets)),
        },
        "growth": {
            "revenue_yoy_pct": pct(_safe_div(revenue - prior.get("revenue", 0), prior.get("revenue", 1)))
            if revenue is not None and prior.get("revenue") else None,
            "net_profit_yoy_pct": pct(_safe_div(net_profit - prior.get("net_profit", 0), prior.get("net_profit", 1)))
            if net_profit is not None and prior.get("net_profit") else None,
        },
        "benchmark": benchmark or {},
        "missing_inputs": sorted(set(missing)),
        "caveats": [
            "ROE/ROA 在能取得上期数据时使用平均余额口径",
            "行业差异极大，比率需与同业及公司历史对比才有意义",
        ],
    }


def dupont(statements: Dict[str, Dict[str, float]]) -> Dict[str, Any]:
    """杜邦分解：ROE = 净利率 × 总资产周转率 × 权益乘数。"""
    current = statements.get("current", {})
    prior = statements.get("prior", {})
    net_profit = current.get("net_profit")
    revenue = current.get("revenue")
    assets = current.get("total_assets")
    equity = current.get("equity")

    missing = [k for k, v in {"net_profit": net_profit, "revenue": revenue,
                              "total_assets": assets, "equity": equity}.items() if v is None]
    if missing:
        return {"dupont": None, "missing_inputs": missing,
                "caveats": ["杜邦分解需要净利润、营业收入、总资产、股东权益四项"]}

    avg_assets = (assets + prior["total_assets"]) / 2 if prior.get("total_assets") else assets
    avg_equity = (equity + prior["equity"]) / 2 if prior.get("equity") else equity

    net_margin = net_profit / revenue
    asset_turnover = revenue / avg_assets
    equity_multiplier = avg_assets / avg_equity
    roe = net_margin * asset_turnover * equity_multiplier
    roe_direct = net_profit / avg_equity

    return {
        "dupont": {
            "net_margin_pct": round(net_margin * 100, 4),
            "asset_turnover": round(asset_turnover, 4),
            "equity_multiplier": round(equity_multiplier, 4),
            "roe_pct": round(roe * 100, 4),
            "roe_direct_pct": round(roe_direct * 100, 4),
            "check": abs(roe - roe_direct) < 1e-9,
        },
        "drivers": {
            "profitability": "高净利率（产品/成本优势）" if net_margin > 0.15 else "净利率偏低，依赖周转或杠杆",
            "leverage": "杠杆偏高（权益乘数 > 2），放大波动" if equity_multiplier > 2 else "杠杆适中",
            "efficiency": f"总资产周转率 {round(asset_turnover, 2)}",
        },
        "caveats": ["三项乘积与直接计算的 ROE 应完全相等"],
    }


# ── 主入口 ─────────────────────────────────────────────────────────────


def run(
    text: Optional[str] = None,
    items: Optional[Sequence[str]] = None,
    unit: str = "yuan",
    currency: str = "CNY",
    statements: Optional[Dict[str, Dict[str, float]]] = None,
    benchmark: Optional[Dict[str, float]] = None,
    mode: str = "extract",
) -> Dict[str, Any]:
    """统一入口。"""
    if mode == "extract":
        if not text:
            raise ValueError("text is required for extract mode")
        return extract(text, items, unit, currency)
    if mode == "ratios":
        if not statements:
            raise ValueError("statements is required for ratios mode")
        return ratios(statements, benchmark)
    if mode == "dupont":
        if not statements:
            raise ValueError("statements is required for dupont mode")
        return dupont(statements)
    raise ValueError(f"unknown mode: {mode}")


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.extract", extract)
    router.register(f"{SKILL_NAME}.ratios", ratios)
    router.register(f"{SKILL_NAME}.dupont", dupont)
