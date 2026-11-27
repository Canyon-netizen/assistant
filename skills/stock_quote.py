"""stock_quote skill — 股票行情与基本面 + 技术面指标。"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

SKILL_NAME = "stock_quote"
SKILL_VERSION = "1.0.0"

_SOURCE = "yfinance"
_CURRENCY = {"us": "USD", "cn": "CNY", "hk": "HKD"}
_QUOTE_TTL = timedelta(minutes=15)

# 技术指标常量
_RSI_PERIOD, _BOLL_PERIOD, _BOLL_K = 14, 20, 2.0
_DISCLAIMER = "技术指标仅为历史价格的机械计算结果，不构成投资建议。"


def _detect_market(symbol: str) -> str:
    """按代码后缀猜市场：.SS/.SZ → cn，.HK → hk，纯字母 → us。"""
    upper = symbol.upper()
    if upper.endswith((".SS", ".SZ")):
        return "cn"
    if upper.endswith(".HK"):
        return "hk"
    return "us"


def _pick(info: Dict[str, Any], *keys: str) -> Any:
    """按优先级取第一个非空字段；数据源字段名变动时只改这里。"""
    for key in keys:
        value = info.get(key)
        if value is not None:
            return value
    return None


def run(
    symbol: str,
    market: str = "auto",
    fields: Optional[List[str]] = None,
    period: str = "ttm",
    cache_ttl_minutes: int = 15,
) -> Dict[str, Any]:
    """抓取行情与基本面；所有结果都标注 source 与 as_of。"""
    try:
        import yfinance as yf
    except ImportError:
        return _mock_quote(symbol, market)

    fields = fields or ["quote", "valuation", "profitability"]
    market = _detect_market(symbol) if market == "auto" else market
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info or {}
    except Exception:
        return _mock_quote(symbol, market)

    if not info.get("regularMarketPrice") and not info.get("currentPrice"):
        return _mock_quote(symbol, market)

    price = _pick(info, "currentPrice", "regularMarketPrice")
    prev_close = _pick(info, "previousClose", "regularMarketPreviousClose")
    change_pct = round((price - prev_close) / prev_close * 100, 4) if price and prev_close else None

    payload: Dict[str, Any] = {
        "symbol": symbol.upper(),
        "market": market,
        "source": _SOURCE,
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "currency": _pick(info, "currency") or _CURRENCY.get(market, "USD"),
    }
    if "quote" in fields:
        payload["quote"] = {
            "price": price,
            "change_pct": change_pct,
            "volume": _pick(info, "volume", "regularMarketVolume"),
            "day_high": _pick(info, "dayHigh"),
            "day_low": _pick(info, "dayLow"),
        }
    if "valuation" in fields:
        payload["valuation"] = {
            "market_cap": _pick(info, "marketCap"),
            "pe": _pick(info, "trailingPE", "forwardPE"),
            "pb": _pick(info, "priceToBook"),
            "ps": _pick(info, "priceToSalesTrailing12Months"),
            "dividend_yield": _pick(info, "dividendYield"),
        }
    if "profitability" in fields:
        payload["profitability"] = {
            "roe": _pick(info, "returnOnEquity"),
            "gross_margin": _pick(info, "grossMargins"),
            "net_margin": _pick(info, "profitMargins"),
        }
    payload["is_stale"] = False
    payload["missing_fields"] = [
        key for group, values in payload.items()
        if isinstance(values, dict) for key, value in values.items() if value is None
    ]
    return payload


def _mock_quote(symbol: str, market: str) -> Dict[str, Any]:
    """无网络时的 mock 数据。"""
    return {
        "symbol": symbol.upper(),
        "market": market,
        "source": "mock",
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "currency": _CURRENCY.get(market, "USD"),
        "quote": {"price": 0.0, "change_pct": 0.0, "volume": 0, "day_high": 0.0, "day_low": 0.0},
        "valuation": {"market_cap": None, "pe": None, "pb": None, "ps": None, "dividend_yield": None},
        "profitability": {"roe": None, "gross_margin": None, "net_margin": None},
        "is_stale": True,
        "warning": "No network connection - using mock data",
    }


# ── 技术面指标 ─────────────────────────────────────────────────────────────


def _rsi(close: List[float], period: int = _RSI_PERIOD) -> List[float]:
    """Wilder 平滑 RSI。"""
    if len(close) < period + 1:
        return [100.0] * len(close)

    gains = []
    losses = []
    for i in range(1, len(close)):
        diff = close[i] - close[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    if avg_loss == 0:
        return [100.0] * len(close)

    rsi_values = []
    for i in range(len(close) - 1):
        if i == 0:
            rsi_values.append(100.0 - 100.0 / (1 + avg_gain / avg_loss))
        else:
            avg_gain = (avg_gain * (period - 1) + gains[period + i - 1]) / period
            avg_loss = (avg_loss * (period - 1) + losses[period + i - 1]) / period
            if avg_loss == 0:
                rsi_values.append(100.0)
            else:
                rs = avg_gain / avg_loss
                rsi_values.append(100.0 - 100.0 / (1 + rs))

    return [100.0] * period + rsi_values


def _macd(close: List[float], fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, List[float]]:
    """MACD：DIF=EMA12-EMA26，DEA=EMA9(DIF)，柱=2×(DIF-DEA)。"""
    def ema(data: List[float], span: int) -> List[float]:
        k = 2 / (span + 1)
        ema_vals = [data[0]]
        for i in range(1, len(data)):
            ema_vals.append(data[i] * k + ema_vals[-1] * (1 - k))
        return ema_vals

    if len(close) < slow:
        return {"dif": [], "dea": [], "hist": []}

    ema_fast = ema(close, fast)
    ema_slow = ema(close, slow)
    dif = [ema_fast[i] - ema_slow[i] for i in range(len(close))]
    dea = ema(dif, signal)
    hist = [2 * (dif[i] - dea[i]) for i in range(len(close))]

    return {"dif": dif, "dea": dea, "hist": hist}


def technical(
    prices: List[float],
    highs: Optional[List[float]] = None,
    lows: Optional[List[float]] = None,
    indicators: Optional[List[str]] = None,
    windows: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """计算技术指标与机械信号。"""
    indicators = indicators or ["ma", "macd", "rsi", "boll"]
    windows = windows or [5, 10, 20, 60]

    if len(prices) < max(windows[0], _BOLL_PERIOD) + 1:
        raise ValueError(f"need at least {max(windows[0], _BOLL_PERIOD) + 1} price points, got {len(prices)}")

    latest: Dict[str, Any] = {}
    series: Dict[str, Any] = {}
    signals: List[Dict[str, str]] = []

    close = prices

    # MA / EMA
    if "ma" in indicators or "ema" in indicators:
        for window in windows:
            if "ma" in indicators:
                ma_vals = []
                for i in range(len(close)):
                    if i < window - 1:
                        ma_vals.append(None)
                    else:
                        ma_vals.append(sum(close[i - window + 1:i + 1]) / window)
                latest.setdefault("ma", {})[f"ma{window}"] = round(ma_vals[-1], 4) if ma_vals[-1] else None
                series["ma"] = ma_vals

            if "ema" in indicators:
                k = 2 / (window + 1)
                ema_vals = [close[0]]
                for i in range(1, len(close)):
                    ema_vals.append(close[i] * k + ema_vals[-1] * (1 - k))
                latest.setdefault("ema", {})[f"ema{window}"] = round(ema_vals[-1], 4)

        ma_dict = latest.get("ma", {})
        ma_short = ma_dict.get(f"ma{windows[0]}")
        ma_long = ma_dict.get(f"ma{windows[-1]}")
        if ma_short and ma_long:
            signals.append({
                "name": f"ma{windows[0]}/ma{windows[-1]}",
                "direction": "bullish" if ma_short > ma_long else "bearish",
                "reason": f"短期均线{'高于' if ma_short > ma_long else '低于'}长期均线",
            })

    # MACD
    if "macd" in indicators:
        macd = _macd(close)
        series["macd"] = {k: [round(float(v), 6) for v in macd[k]] for k in macd}
        latest["macd"] = {k: round(float(macd[k][-1]), 6) for k in macd}
        if len(macd["dif"]) >= 2:
            crossed_up = macd["dif"][-2] < macd["dea"][-2] and macd["dif"][-1] >= macd["dea"][-1]
            signals.append({
                "name": "macd",
                "direction": "bullish" if crossed_up else ("bearish" if macd["dif"][-1] < macd["dea"][-1] else "bullish"),
                "reason": "DIF 上穿 DEA（金叉）" if crossed_up else "DIF 位于 DEA 之下" if macd["dif"][-1] < macd["dea"][-1] else "DIF 位于 DEA 之上",
            })

    # RSI
    if "rsi" in indicators:
        rsi = _rsi(close)
        series["rsi"] = [round(float(v), 4) for v in rsi]
        latest["rsi"] = round(float(rsi[-1]), 4)
        if latest["rsi"] >= 70:
            signals.append({"name": "rsi", "direction": "bearish", "reason": "RSI >= 70，进入超买区"})
        elif latest["rsi"] <= 30:
            signals.append({"name": "rsi", "direction": "bullish", "reason": "RSI <= 30，进入超卖区"})

    # Bollinger Bands
    if "boll" in indicators:
        mid = []
        upper = []
        lower = []
        for i in range(len(close)):
            if i < _BOLL_PERIOD - 1:
                mid.append(None)
                upper.append(None)
                lower.append(None)
            else:
                window_data = close[i - _BOLL_PERIOD + 1:i + 1]
                m = sum(window_data) / _BOLL_PERIOD
                variance = sum((x - m) ** 2 for x in window_data) / _BOLL_PERIOD
                std = math.sqrt(variance)
                mid.append(m)
                upper.append(m + _BOLL_K * std)
                lower.append(m - _BOLL_K * std)

        series["boll"] = {
            "middle": [round(float(v), 4) if v else None for v in mid],
            "upper": [round(float(v), 4) if v else None for v in upper],
            "lower": [round(float(v), 4) if v else None for v in lower],
        }
        if mid[-1]:
            latest["boll"] = {
                "middle": round(float(mid[-1]), 4),
                "upper": round(float(upper[-1]), 4),
                "lower": round(float(lower[-1]), 4),
                "bandwidth": round((upper[-1] - lower[-1]) / mid[-1], 6),
            }

    # ATR
    if "atr" in indicators and highs and lows:
        if len(highs) == len(close) and len(lows) == len(close):
            tr = []
            prev_close = close[0]
            for i in range(len(close)):
                h, l = highs[i], lows[i]
                tr.append(max(h - l, abs(h - prev_close), abs(l - prev_close)))
                prev_close = close[i]

            k = 2 / (_RSI_PERIOD + 1)
            atr = [tr[0]]
            for i in range(1, len(tr)):
                atr.append(tr[i] * k + atr[-1] * (1 - k))
            latest["atr"] = round(atr[-1], 4)

    return {
        "latest": latest,
        "series": series,
        "signals": signals,
        "params": {"rsi_period": _RSI_PERIOD, "boll": [_BOLL_PERIOD, _BOLL_K], "macd": [12, 26, 9]},
        "disclaimer": _DISCLAIMER,
    }


# ── 注册函数 ─────────────────────────────────────────────────────────────


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, run)
    router.register(f"{SKILL_NAME}.technical", technical)
