"""portfolio skill — 投资组合持仓与指标。"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "portfolio"
SKILL_VERSION = "1.0.0"


def average_cost(trades: Sequence[Dict[str, Any]]) -> Dict[str, float]:
    """移动加权平均成本（含手续费）；卖出不改变均价，仅减少持仓数量。"""
    quantity = 0.0
    cost_total = 0.0
    realized = 0.0

    for trade in sorted(trades, key=lambda t: t["date"]):
        qty = float(trade["quantity"])
        fee = float(trade.get("fee", 0.0))
        if trade["side"] == "buy":
            cost_total += qty * float(trade["price"]) + fee
            quantity += qty
        elif trade["side"] == "sell":
            if qty > quantity + 1e-9:
                raise ValueError(f"selling {qty} but only {quantity} held on {trade['date']}")
            unit_cost = cost_total / quantity if quantity else 0.0
            realized += qty * float(trade["price"]) - fee - qty * unit_cost
            cost_total -= qty * unit_cost
            quantity -= qty
        else:
            raise ValueError(f"unknown side: {trade['side']!r}")

    return {
        "quantity": round(quantity, 8),
        "avg_cost": round(cost_total / quantity, 8) if quantity else 0.0,
        "remaining_cost": round(cost_total, 4),
        "realized_pnl": round(realized, 4),
    }


def run(
    holdings: List[Dict[str, Any]],
    prices: Optional[Dict[str, float]] = None,
    fx_rates: Optional[Dict[str, float]] = None,
    base_currency: str = "CNY",
    cash: float = 0.0,
) -> Dict[str, Any]:
    """按最新价重估组合，返回每只标的的市值/权重/盈亏。"""
    prices = {k.upper(): float(v) for k, v in (prices or {}).items()}
    fx_rates = {k.upper(): float(v) for k, v in (fx_rates or {}).items()}
    base_currency = base_currency.upper()

    positions: List[Dict[str, Any]] = []
    missing: List[str] = []
    for item in holdings:
        symbol = str(item["symbol"]).upper()
        quantity = float(item["quantity"])
        avg_cost = float(item["avg_cost"])
        currency = str(item.get("currency", base_currency)).upper()
        if quantity <= 0:
            continue

        price = prices.get(symbol)
        if price is None:
            price = 0.0
            missing.append(symbol)
        rate = 1.0 if currency == base_currency else fx_rates.get(currency)
        if rate is None:
            rate = 1.0

        market_value = quantity * price * rate
        cost_value = quantity * avg_cost * rate
        positions.append({
            "symbol": symbol,
            "asset_class": item.get("asset_class", "equity"),
            "quantity": quantity,
            "avg_cost": avg_cost,
            "price": price,
            "currency": currency,
            "market_value": round(market_value, 2),
            "cost_value": round(cost_value, 2),
            "pnl": round(market_value - cost_value, 2),
            "pnl_pct": round((market_value / cost_value - 1) * 100, 4) if cost_value else None,
        })

    total_mv = sum(p["market_value"] for p in positions) + float(cash)
    for position in positions:
        position["weight_pct"] = round(position["market_value"] / total_mv * 100, 4) if total_mv else 0.0

    total_cost = sum(p["cost_value"] for p in positions)
    return {
        "positions": sorted(positions, key=lambda p: p["market_value"], reverse=True),
        "total_market_value": round(total_mv, 2),
        "total_cost": round(total_cost, 2),
        "total_pnl": round(sum(p["pnl"] for p in positions), 2),
        "total_pnl_pct": round((total_cost and (sum(p["pnl"] for p in positions) / total_cost * 100)), 4) if total_cost else None,
        "cash": float(cash),
        "base_currency": base_currency,
        "missing_prices": sorted(set(missing)),
        "as_of": datetime.now().isoformat(timespec="seconds"),
    }


# ── 风险指标 ─────────────────────────────────────────────────────────────


def risk_metrics(
    returns_matrix: Dict[str, Sequence[float]],
    weights: Optional[Dict[str, float]] = None,
    risk_free_rate: float = 0.02,
    periods_per_year: int = 252,
) -> Dict[str, Any]:
    """按固定权重的日收益加权，计算组合风险指标。"""
    if not returns_matrix:
        raise ValueError("returns_matrix must not be empty")
    length = min(len(v) for v in returns_matrix.values())
    if length < 2:
        raise ValueError(f"need at least 2 return observations, got {length}")

    symbols = list(returns_matrix)
    raw = {s: [float(x) for x in returns_matrix[s][-length:]] for s in symbols}
    if weights:
        total = sum(float(weights.get(s, 0.0)) for s in symbols)
        if total <= 0:
            raise ValueError("weights must sum to a positive number")
        w = {s: float(weights.get(s, 0.0)) / total for s in symbols}
    else:
        w = {s: 1.0 / len(symbols) for s in symbols}

    portfolio = [sum(w[s] * raw[s][i] for s in symbols) for i in range(length)]

    mean_daily = sum(portfolio) / length
    var_daily = sum((r - mean_daily) ** 2 for r in portfolio) / max(length - 1, 1)
    std_daily = math.sqrt(var_daily)
    annual_return = mean_daily * periods_per_year
    annual_vol = std_daily * math.sqrt(periods_per_year)

    downside = [r for r in portfolio if r < 0]
    downside_std = math.sqrt(sum(r ** 2 for r in downside) / max(len(downside) - 1, 1)) if downside else 0.0
    downside_annual = downside_std * math.sqrt(periods_per_year)

    equity, peak, max_dd = 1.0, 1.0, 0.0
    for r in portfolio:
        equity *= 1 + r
        peak = max(peak, equity)
        max_dd = min(max_dd, equity / peak - 1)
    cagr = equity ** (periods_per_year / length) - 1

    return {
        "annual_return_pct": round(annual_return * 100, 4),
        "cagr_pct": round(cagr * 100, 4),
        "annual_volatility_pct": round(annual_vol * 100, 4),
        "sharpe": round((annual_return - risk_free_rate) / annual_vol, 4) if annual_vol else None,
        "sortino": round((annual_return - risk_free_rate) / downside_annual, 4) if downside_annual else None,
        "max_drawdown_pct": round(max_dd * 100, 4),
        "calmar": round(cagr / abs(max_dd), 4) if max_dd else None,
        "weights": {s: round(v, 6) for s, v in w.items()},
        "observations": length,
        "rebalance": "fixed-weight (daily)",
    }


def concentration(weights: Dict[str, float]) -> Dict[str, Any]:
    """赫芬达尔指数（HHI）与有效持仓数衡量集中度。"""
    if not weights:
        raise ValueError("weights must not be empty")
    total = sum(float(v) for v in weights.values())
    norm = {k: float(v) / total for k, v in weights.items()}
    hhi = sum(v ** 2 for v in norm.values())
    if hhi < 0.15:
        level = "low"
    elif hhi < 0.25:
        level = "moderate"
    else:
        level = "high"
    return {
        "hhi": round(hhi, 6),
        "effective_positions": round(1 / hhi, 2) if hhi else None,
        "concentration": level,
        "largest_weight_pct": round(max(norm.values()) * 100, 4),
    }


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.risk_metrics", risk_metrics)
    router.register(f"{SKILL_NAME}.concentration", concentration)
