"""Tests for financial_report skill."""
import pytest
from skills.finance import financial_report


class TestExtract:
    """Test financial report extraction."""

    def test_extract_basic(self):
        """Test basic extraction."""
        text = "营业收入 1234567 元"
        result = financial_report.extract(text, items=["revenue"])
        assert "revenue" in result["items"]

    def test_extract_with_unit(self):
        """Test extraction with unit detection."""
        text = "单位：万元\n营业收入 1234.5"
        result = financial_report.extract(text, items=["revenue"])
        # Should detect wan unit and convert
        assert "revenue" in result["items"]

    def test_extract_missing_item(self):
        """Test missing item handling."""
        text = "营业成本 100"
        result = financial_report.extract(text, items=["revenue", "net_profit"])
        assert "missing_items" in result

    def test_period_detection(self):
        """Test period detection."""
        text = "2024年第三季度营业收入"
        result = financial_report.extract(text, items=["revenue"])
        assert result["period_detected"] == "2024Q3"


class TestRatios:
    """Test financial ratios."""

    def test_ratios_basic(self):
        """Test basic ratio calculation."""
        statements = {
            "current": {
                "revenue": 1000000,
                "cost_of_revenue": 600000,
                "net_profit": 200000,
                "total_assets": 2000000,
                "total_liabilities": 1000000,
                "equity": 1000000,
                "current_assets": 800000,
                "current_liabilities": 400000,
            },
            "prior": {
                "revenue": 800000,
                "total_assets": 1800000,
                "equity": 900000,
            }
        }
        result = financial_report.ratios(statements)
        assert "profitability" in result
        assert "solvency" in result

    def test_ratios_safe_division(self):
        """Test safe division handles zeros."""
        statements = {
            "current": {"revenue": 1000000},
        }
        result = financial_report.ratios(statements)
        # Should not raise, should return None for missing
        assert "profitability" in result


class TestDupont:
    """Test DuPont analysis."""

    def test_dupont(self):
        """Test DuPont decomposition."""
        statements = {
            "current": {
                "revenue": 1000000,
                "net_profit": 100000,
                "total_assets": 2000000,
                "equity": 800000,
            },
            "prior": {
                "total_assets": 1800000,
                "equity": 700000,
            }
        }
        result = financial_report.dupont(statements)
        assert "dupont" in result
        assert result["dupont"]["check"] is True

    def test_dupont_missing(self):
        """Test DuPont with missing data."""
        statements = {
            "current": {"revenue": 1000000},
        }
        result = financial_report.dupont(statements)
        assert "missing_inputs" in result


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(financial_report, "register")
        assert callable(financial_report.register)
