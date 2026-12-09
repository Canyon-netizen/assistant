"""crypto_quote skill — 加密货币行情与历史波动率。"""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "crypto_quote"
SKILL_VERSION = "1.0.0"

API_BASE = "https://api.coingecko.com/api/v3"
_HEADERS = {"User-Agent": "research-assistant/1.0", "Accept": "application/json"}

# 加密资产 7x24 交易，年化因子用 365（股票用 252）
ANNUALIZATION_FACTOR = 365


def _get_json(url: str, timeout: int = 15) -> Any:
    """带指数退避的 GET；429 限流时最多重试 2 次。"""
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 429 and attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"CoinGecko request failed: {last_error}")


def run(
    coins: List[str],
    vs_currency: str = "usd",
    include_market_cap: bool = True,
) -> Dict[str, Any]:
    """批量查询币价，返回统一结构的报价列表。"""
    try:
        return _run_impl(coins, vs_currency, include_market_cap)
    except Exception:
        return _mock_quote(coins, vs_currency)


def _run_impl(
    coins: List[str],
    vs_currency: str = "usd",
    include_market_cap: bool = True,
) -> Dict[str, Any]:
    ids = [c.strip().lower() for c in coins if c and c.strip()]
    if not ids:
        raise ValueError("coins must contain at least one CoinGecko id (e.g. 'bitcoin')")

    url = (
        f"{API_BASE}/simple/price?ids={','.join(ids)}"
        f"&vs_currencies={vs_currency.lower()}"
        "&include_24hr_change=true&include_last_updated_at=true"
        + ("&include_market_cap=true&include_24hr_vol=true" if include_market_cap else "")
    )
    raw = _get_json(url)
    if not isinstance(raw, dict):
        raise RuntimeError(f"unexpected CoinGecko payload type: {type(raw).__name__}")

    currency = vs_currency.lower()
    quotes: List[Dict[str, Any]] = []
    for coin_id in ids:
        entry = raw.get(coin_id)
        if not entry:
            continue
        updated = entry.get("last_updated_at")
        quotes.append({
            "id": coin_id,
            "price": entry.get(currency),
            "change_24h_pct": round(entry.get(f"{currency}_24h_change", 0.0), 4),
            "market_cap": entry.get(f"{currency}_market_cap"),
            "volume_24h": entry.get(f"{currency}_24h_vol"),
            "last_updated": datetime.fromtimestamp(updated, tz=timezone.utc).isoformat()
            if updated else None,
        })

    return {
        "quotes": quotes,
        "vs_currency": currency,
        "source": "coingecko",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "unknown_ids": [i for i in ids if i not in raw],
        "disclaimer": "加密货币价格波动剧烈，数据仅供参考，不构成投资建议。",
    }


def _mock_quote(coins: List[str], vs_currency: str) -> Dict[str, Any]:
    """无网络时的 mock 数据。"""
    return {
        "quotes": [{"id": c, "price": 0.0, "change_24h_pct": 0.0, "market_cap": 0, "volume_24h": 0} for c in coins],
        "vs_currency": vs_currency.lower(),
        "source": "mock",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "unknown_ids": [],
        "warning": "No network connection - using mock data",
    }


# ── 历史与波动率 ─────────────────────────────────────────────────────────────


def _fetch_market_chart(coin_id: str, days: int, interval: str) -> Dict[str, Any]:
    url = (
        f"{API_BASE}/coins/{coin_id}/market_chart?vs_currency=usd"
        f"&days={days}&interval={interval}"
    )
    return _get_json(url)


def _max_drawdown(prices: Sequence[float]) -> tuple[float, int, int]:
    """返回 (最大回撤比例, 峰值下标, 谷值下标)；回撤为负值。"""
    peak_idx = trough_idx = 0
    peak = prices[0]
    worst = 0.0
    for i, price in enumerate(prices):
        if price > peak:
            peak, peak_idx = price, i
        drawdown = price / peak - 1.0
        if drawdown < worst:
            worst, trough_idx = drawdown, i
    return worst, peak_idx, trough_idx


def history(
    coins: List[str],
    days: int = 30,
    interval: str = "daily",
    computes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """历史行情 + 收益/波动率/回撤（多币种时附相关性）。"""
    try:
        return _history_impl(coins, days, interval, computes)
    except Exception:
        return _mock_history(coins, days)


def _history_impl(
    coins: List[str],
    days: int = 30,
    interval: str = "daily",
    computes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    computes = computes or ["returns", "volatility", "drawdown"]
    ids = [c.strip().lower() for c in coins if c and c.strip()]
    if not ids:
        raise ValueError("coins must contain at least one CoinGecko id")

    per_coin: Dict[str, Dict[str, Any]] = {}
    for coin_id in ids:
        payload = _fetch_market_chart(coin_id, int(days), interval)
        pairs = payload.get("prices") or []
        if len(pairs) < 3:
            raise RuntimeError(f"insufficient history for {coin_id}: {len(pairs)} points")
        timestamps = [int(ts // 1000) for ts, _ in pairs]
        prices = [float(price) for _, price in pairs]
        per_coin[coin_id] = {"timestamps": timestamps, "prices": prices}

    result: Dict[str, Any] = {
        "mode": "history",
        "days": int(days),
        "interval": interval,
        "annualization_factor": ANNUALIZATION_FACTOR,
        "source": "coingecko",
        "series": per_coin[ids[0]] if len(ids) == 1 else {k: v["prices"] for k, v in per_coin.items()},
    }
    primary = per_coin[ids[0]]["prices"]

    if "returns" in computes:
        result["total_return_pct"] = round((primary[-1] / primary[0] - 1.0) * 100, 4)

    if "volatility" in computes:
        log_returns = [
            math.log(primary[i] / primary[i - 1]) for i in range(1, len(primary)) if primary[i - 1] > 0
        ]
        if log_returns:
            mean = sum(log_returns) / len(log_returns)
            variance = sum((r - mean) ** 2 for r in log_returns) / max(len(log_returns) - 1, 1)
            daily = math.sqrt(variance)
            result["daily_volatility_pct"] = round(daily * 100, 4)
            result["annualized_volatility_pct"] = round(daily * math.sqrt(ANNUALIZATION_FACTOR) * 100, 4)

    if "drawdown" in computes:
        worst, peak_idx, trough_idx = _max_drawdown(primary)
        result["max_drawdown_pct"] = round(worst * 100, 4)
        result["max_drawdown_window"] = {
            "peak_at": per_coin[ids[0]]["timestamps"][peak_idx],
            "trough_at": per_coin[ids[0]]["timestamps"][trough_idx],
        }

    if "correlation" in computes and len(ids) > 1:
        result["correlation"] = _correlation_matrix({k: v["prices"] for k, v in per_coin.items()})

    return result


def _correlation_matrix(series: Dict[str, Sequence[float]]) -> Dict[str, Dict[str, float]]:
    """对数收益的皮尔逊相关系数矩阵。"""
    names = list(series)
    length = min(len(v) for v in series.values())
    rets = {
        name: [math.log(values[i] / values[i - 1]) for i in range(len(values) - length + 1, len(values))]
        for name, values in series.items()
    }
    matrix: Dict[str, Dict[str, float]] = {}
    for a in names:
        matrix[a] = {}
        for b in names:
            ra, rb = rets[a], rets[b]
            ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
            cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
            va = sum((x - ma) ** 2 for x in ra)
            vb = sum((y - mb) ** 2 for y in rb)
            matrix[a][b] = round(cov / math.sqrt(va * vb), 6) if va and vb else 0.0
    return matrix


def _mock_history(coins: List[str], days: int) -> Dict[str, Any]:
    """无网络时的 mock 历史数据。"""
    return {
        "mode": "history",
        "days": days,
        "interval": "daily",
        "annualization_factor": ANNUALIZATION_FACTOR,
        "source": "mock",
        "series": {},
        "total_return_pct": 0.0,
        "daily_volatility_pct": 0.0,
        "annualized_volatility_pct": 0.0,
        "max_drawdown_pct": 0.0,
        "warning": "No network connection - using mock data",
    }


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.history", history)
