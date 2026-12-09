"""pytest tests for statsmodels_analysis skill (B-124)."""
from __future__ import annotations

import pytest


class TestStatsmodelsOLS:
    """Tests for OLS regression."""

    def test_simple_ols(self):
        """Test simple linear regression."""
        from skills.research import statsmodels_analysis
        if not statsmodels_analysis._STATSMODELS_AVAILABLE:
            pytest.skip("statsmodels not installed")
        result = statsmodels_analysis.run(
            y=[3, 5, 7, 9, 11],
            x=[[1], [2], [3], [4], [5]]
        )
        assert "r_squared" in result
        assert result["r_squared"] > 0.99


class TestStatsmodelsADF:
    """Tests for ADF stationarity test."""

    def test_adf_white_noise(self):
        """White noise should be stationary."""
        from skills.research import statsmodels_analysis
        if not statsmodels_analysis._STATSMODELS_AVAILABLE:
            pytest.skip("statsmodels not installed")
        import numpy as np
        rng = np.random.default_rng(42)
        white = rng.normal(size=100)
        result = statsmodels_analysis.analytic_stationarity(white.tolist())
        assert "is_stationary" in result


class TestStatsmodelsARIMA:
    """Tests for ARIMA forecasting."""

    def test_arima_forecast(self):
        """Test ARIMA forecasting."""
        from skills.research import statsmodels_analysis
        if not statsmodels_analysis._STATSMODELS_AVAILABLE:
            pytest.skip("statsmodels not installed")
        import numpy as np
        rng = np.random.default_rng(42)
        series = np.sin(np.arange(50) / 10) + rng.normal(scale=0.05, size=50)
        result = statsmodels_analysis.arima_forecast(series.tolist(), order=[1, 0, 1], steps=5)
        assert "forecast" in result
        assert len(result["forecast"]) == 5


class TestStatsmodelsGracefulDegradation:
    """Test graceful degradation."""

    def test_no_statsmodels_returns_error(self):
        """When statsmodels is not available, should return error."""
        from skills.research import statsmodels_analysis
        orig = statsmodels_analysis._STATSMODELS_AVAILABLE
        try:
            statsmodels_analysis._STATSMODELS_AVAILABLE = False
            result = statsmodels_analysis.run(y=[1, 2, 3], x=[[1], [2], [3]])
            assert "error" in result
        finally:
            statsmodels_analysis._STATSMODELS_AVAILABLE = orig
