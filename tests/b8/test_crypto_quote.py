"""Tests for crypto_quote skill.

**为什么整份文件都显式打桩网络：**

2026-10-02 实测，这 4 个用例原本要 **约 200 秒**（单文件跑满 45 秒墙钟仍未结束）。
拆开是 `skills/finance/crypto_quote.py:22` 的 `_get_json`：
**3 次重试 × 15 秒超时 + 1.5s/3.0s 退避 ≈ 50 秒一次调用**，4 次调用就是 200 秒。

更要紧的不是慢，是**这些用例只有断网时才绿**。它们断言 `result["source"] == "mock"`，
而 `run()` / `history()` 的 mock 分支只在取数失败时才走到。实测（把取数打桩成成功）：

    网络可用时 source = 'coingecko'   →  assert source == 'mock'  **必红**

也就是说：任何有网的机器上这 3 个用例都失败，**GitHub Actions runner 就属于这种机器**。
之前一直绿，只是因为这台开发机没出网。

所以这里把「离线」变成用例自己声明的前置条件（`_离线` fixture 把 `_get_json`
打桩成抛错），而不是指望环境恰好没网。降级路径仍然是**真的异常→真的降级**，
不是把结果硬编码成 mock。

补 `TestCryptoQuoteOnline` 是因为原来**一条联网路径的用例都没有** ——
正是这个缺口让「只有断网才绿」能一直藏着没人发现。
"""
import urllib.error

import pytest

from skills.finance import crypto_quote


# CoinGecko /simple/price 的真实返回形状（只留本仓解析器会读的字段）
_FAKE_PRICE = {
    "bitcoin": {
        "usd": 60000.0, "usd_24hr_change": 1.2,
        "usd_market_cap": 1.2e12, "usd_24h_vol": 3.4e10,
        "last_updated_at": 1700000000,
    },
    "ethereum": {
        "usd": 3000.0, "usd_24hr_change": -0.8,
        "usd_market_cap": 3.6e11, "usd_24h_vol": 1.5e10,
        "last_updated_at": 1700000000,
    },
}

# /coins/{id}/market_chart 的真实返回形状：prices 是 [毫秒时间戳, 价格] 的列表
_FAKE_CHART = {"prices": [[1700000000000 + i * 86400000, 100.0 + i] for i in range(40)]}


@pytest.fixture
def 离线(monkeypatch):
    """把取数打桩成「无网络」：抛 URLError，和本机没出网时的真实失败同型。"""

    def _boom(url, timeout=15):
        raise urllib.error.URLError("Connection refused")

    monkeypatch.setattr(crypto_quote, "_get_json", _boom)
    monkeypatch.setattr(crypto_quote, "_fetch_market_chart", _boom)


@pytest.fixture
def 联网(monkeypatch):
    """把取数打桩成成功，返回真实形状的载荷。"""
    monkeypatch.setattr(crypto_quote, "_get_json", lambda url, timeout=15: dict(_FAKE_PRICE))
    monkeypatch.setattr(
        crypto_quote, "_fetch_market_chart",
        lambda coin_id, days, interval: dict(_FAKE_CHART))


class TestCryptoQuote:
    """断网降级：拿不到数据时必须回落到 mock，而不是抛出去。"""

    def test_mock_quote(self, 离线):
        result = crypto_quote.run(["bitcoin", "ethereum"], vs_currency="usd")
        assert "quotes" in result
        assert len(result["quotes"]) == 2
        assert result["source"] == "mock"

    def test_run_with_unknown_coin(self, 离线):
        result = crypto_quote.run(["bitcoin", "notacoin123"], vs_currency="usd")
        assert result["source"] == "mock"


class TestCryptoHistory:
    """断网降级：历史行情同样要能回落。"""

    def test_mock_history(self, 离线):
        result = crypto_quote.history(["bitcoin"], days=30)
        assert result["mode"] == "history"
        assert result["source"] == "mock"

    def test_max_drawdown(self, 离线):
        # 走 history 的降级分支，钉住即便降级也要给出年化因子
        result = crypto_quote.history(["bitcoin"], days=30)
        assert "annualization_factor" in result
        assert result["annualization_factor"] == 365


class TestCryptoQuoteOnline:
    """联网路径 —— 原来一条都没有，正是这个缺口让「只有断网才绿」藏了这么久。

    和上面那组互为反向：两条都在，两组就都不可能因为环境而失效。
    """

    def test_取数成功时用真实数据而非_mock(self, 联网):
        result = crypto_quote.run(["bitcoin", "ethereum"], vs_currency="usd")
        assert result["source"] == "coingecko"
        assert len(result["quotes"]) == 2

    def test_未知币种不进结果(self, 联网):
        """和断网那组同名用例相反：联网时 mock 才不认 unknown_ids，
        真实路径是压根没返回这个键，所以断网/联网两条断言的是不同契约。"""
        result = crypto_quote.run(["bitcoin", "notacoin123"], vs_currency="usd")
        assert result["source"] == "coingecko"
        assert "notacoin123" not in {q.get("id") for q in result["quotes"]}

    def test_历史取数成功时用真实序列(self, 联网):
        """这条钉的是**算出来的数**，不是键存在。

        载荷是 40 个单调上涨点 100.0→139.0，所以：
          总收益 = (139-100)/100 = 39%
          最大回撤 = 0（单调上涨，途中没有一次低于此前峰值）
        两者都能被一个写错的实现蒙混过去吗？不能 —— 键存在谁都会断言，
        39% 和 0.0 得真按序列算出来。
        """
        result = crypto_quote.history(["bitcoin"], days=30)
        assert result["source"] == "coingecko"
        assert result["annualization_factor"] == 365
        assert result["total_return_pct"] == pytest.approx(39.0, abs=0.1)
        assert result["max_drawdown_pct"] == pytest.approx(0.0, abs=0.01)
        assert result["daily_volatility_pct"] > 0


class TestRegister:
    def test_register(self):
        assert hasattr(crypto_quote, "register")
        assert callable(crypto_quote.register)
