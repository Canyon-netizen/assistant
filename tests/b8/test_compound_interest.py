"""Tests for compound_interest skill."""
import pytest
from skills.finance import compound_interest


class TestCompoundInterest:
    """Test compound interest calculations."""

    def test_future_value(self):
        """Test future value calculation."""
        # 5万、8%、10年、年复利
        result = compound_interest.future_value(50000, 8, 10, "annual")
        assert result["value"] > 50000
        assert "total_interest" in result

    def test_future_value_monthly(self):
        """Test monthly compounding."""
        result = compound_interest.future_value(50000, 8, 10, "monthly")
        # Monthly should be higher than annual
        result_annual = compound_interest.future_value(50000, 8, 10, "annual")
        assert result["value"] > result_annual["value"]

    def test_future_value_continuous(self):
        """Test continuous compounding."""
        result = compound_interest.future_value(50000, 8, 10, "continuous")
        assert result["value"] > 0

    def test_present_value(self):
        """Test present value calculation."""
        result = compound_interest.present_value(100000, 8, 10, "annual")
        assert result["value"] < 100000

    def test_ear(self):
        """Test effective annual rate."""
        result = compound_interest.effective_annual_rate(8, "monthly")
        assert result["effective_annual_rate_pct"] > 8

    def test_real_return(self):
        """Test real return calculation."""
        result = compound_interest.real_return(8, 3)
        assert result["real_return_pct"] > 0
        assert result["real_return_pct"] < 5  # Less than nominal - inflation


class TestDCA:
    """Test DCA (Dollar Cost Averaging) calculations."""

    def test_dca_future_value(self):
        """Test DCA future value."""
        result = compound_interest.dca_future_value(2000, 12, 0.5, "end")
        assert result["future_value"] > 24000  # More than contribution
        assert result["total_contributed"] == 24000

    def test_dca_zero_rate(self):
        """Test DCA with zero rate."""
        result = compound_interest.dca_future_value(2000, 12, 0, "end")
        assert result["total_gain"] == 0

    def test_dca_backtest(self):
        """Test DCA backtest."""
        prices = [10, 8, 5, 8, 10, 12, 15]
        result = compound_interest.dca_backtest(prices, 1000)
        assert result["total_contributed"] == 7000
        assert "average_cost" in result

    def test_dca_vs_lump_sum(self):
        """Test DCA vs lump sum comparison."""
        prices = [10, 8, 5, 8, 10, 12, 15]
        result = compound_interest.dca_backtest(prices, 1000)
        assert "vs_lump_sum" in result


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(compound_interest, "register")
        assert callable(compound_interest.register)
