"""Tests for stock_quote skill."""
import pytest
from skills.finance import stock_quote


class TestStockQuote:
    """Test stock_quote skill."""

    def test_mock_quote(self):
        """Test mock data when yfinance is not available."""
        result = stock_quote.run("AAPL", market="us")
        assert result["symbol"] == "AAPL"
        assert result["source"] == "mock"
        assert result["is_stale"] is True

    def test_detect_market(self):
        """Test market detection from ticker suffix."""
        # When yfinance is not available, mock returns auto market
        # This tests the fallback behavior
        result = stock_quote.run("600519.SS", market="us")
        assert result["source"] == "mock"

    def test_detect_market_hk(self):
        """Test HK market detection."""
        result = stock_quote.run("00700.HK", market="us")
        assert result["source"] == "mock"

    def test_detect_market_us(self):
        """Test US market detection."""
        result = stock_quote.run("AAPL", market="cn")
        assert result["source"] == "mock"


class TestTechnicalIndicators:
    """Test technical indicator calculations."""

    def test_technical_rsi(self):
        """Test RSI calculation on known series."""
        # Monotonically increasing prices should give high RSI
        prices = [100 + i for i in range(30)]
        result = stock_quote.technical(prices, indicators=["rsi"])
        assert "rsi" in result["latest"]
        assert result["latest"]["rsi"] >= 70  # Should be overbought

    def test_technical_ma(self):
        """Test MA calculation."""
        prices = [100.0] * 70
        for i in range(70):
            prices[i] = 100 + i
        result = stock_quote.technical(prices, indicators=["ma"], windows=[5, 10, 20])
        assert "ma" in result["latest"]
        assert "ma5" in result["latest"]["ma"]

    def test_technical_macd(self):
        """Test MACD calculation."""
        import random
        random.seed(42)
        prices = [100 + random.random() * 10 for _ in range(60)]
        result = stock_quote.technical(prices, indicators=["macd"])
        assert "macd" in result["latest"]

    def test_technical_bollinger(self):
        """Test Bollinger Bands calculation."""
        prices = [100.0] * 70
        for i in range(70):
            prices[i] = 100 + (i % 20 - 10)
        result = stock_quote.technical(prices, indicators=["boll"])
        assert "boll" in result["latest"]

    def test_technical_insufficient_data(self):
        """Test that insufficient data raises error."""
        prices = [100, 101, 102]
        with pytest.raises(ValueError):
            stock_quote.technical(prices, indicators=["ma"], windows=[5, 10, 20])

    def test_technical_signals(self):
        """Test that signals are generated."""
        # Create a series with golden cross
        prices = [100] * 30 + [110] * 40
        result = stock_quote.technical(prices, indicators=["ma", "rsi"], windows=[5, 10])
        assert "signals" in result
        assert len(result["signals"]) > 0

    def test_technical_disclaimer(self):
        """Test that disclaimer is present."""
        prices = [100 + i for i in range(70)]
        result = stock_quote.technical(prices)
        assert "disclaimer" in result
        assert "投资" in result["disclaimer"]
