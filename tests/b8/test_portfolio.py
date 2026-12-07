"""Tests for portfolio skill."""
import pytest
from skills.finance import portfolio


class TestPortfolio:
    """Test portfolio skill."""

    def test_run_empty_holdings(self):
        """Test with empty holdings."""
        result = portfolio.run([])
        assert result["total_market_value"] == 0

    def test_run_with_holdings(self):
        """Test with holdings."""
        holdings = [
            {"symbol": "AAPL", "quantity": 100, "avg_cost": 150.0, "currency": "USD"},
        ]
        prices = {"AAPL": 180.0}
        fx_rates = {"USD": 7.0}
        result = portfolio.run(holdings, prices, fx_rates, base_currency="CNY")
        assert len(result["positions"]) == 1
        assert result["positions"][0]["pnl"] > 0

    def test_run_with_missing_price(self):
        """Test handling missing price."""
        holdings = [{"symbol": "UNKNOWN", "quantity": 100, "avg_cost": 100.0}]
        result = portfolio.run(holdings, {}, {}, base_currency="CNY")
        assert "UNKNOWN" in result["missing_prices"]

    def test_average_cost(self):
        """Test average cost calculation."""
        trades = [
            {"date": "2024-01-01", "side": "buy", "quantity": 100, "price": 10.0},
            {"date": "2024-02-01", "side": "buy", "quantity": 100, "price": 12.0},
        ]
        result = portfolio.average_cost(trades)
        assert result["avg_cost"] == 11.0
        assert result["quantity"] == 200

    def test_average_cost_with_sell(self):
        """Test average cost with sell."""
        trades = [
            {"date": "2024-01-01", "side": "buy", "quantity": 100, "price": 10.0},
            {"date": "2024-02-01", "side": "buy", "quantity": 100, "price": 12.0},
            {"date": "2024-03-01", "side": "sell", "quantity": 50, "price": 15.0},
        ]
        result = portfolio.average_cost(trades)
        assert result["quantity"] == 150
        assert result["realized_pnl"] > 0


class TestRiskMetrics:
    """Test portfolio risk metrics."""

    def test_risk_metrics(self):
        """Test risk metrics calculation."""
        returns = {
            "AAPL": [0.01, -0.02, 0.03, -0.01, 0.02] * 50,
            "GOOG": [0.02, -0.01, 0.01, -0.02, 0.01] * 50,
        }
        result = portfolio.risk_metrics(returns, {"AAPL": 0.5, "GOOG": 0.5})
        assert "annual_return_pct" in result
        assert "sharpe" in result

    def test_concentration(self):
        """Test concentration calculation."""
        weights = {"AAPL": 0.6, "GOOG": 0.4}
        result = portfolio.concentration(weights)
        assert "hhi" in result
        assert result["concentration"] == "high"


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(portfolio, "register")
        assert callable(portfolio.register)
