"""pytest tests for numeric_integrate skill (B-129)."""
from __future__ import annotations

import pytest


class TestNumericIntegrate:
    """Tests for numeric_integrate skill."""

    def test_integrate_gaussian(self):
        """Test integrating Gaussian from 0 to inf."""
        from skills.math.numeric_integrate import run
        result = run(
            expression="exp(-x**2)",
            lower="0",
            upper="inf"
        )
        assert result["converged"] is True
        assert result["value"] == pytest.approx(0.886227, abs=0.01)

    def test_integrate_sinc(self):
        """Test integrating sin(x)/x from 0 to 1."""
        from skills.math.numeric_integrate import run
        result = run(
            expression="sin(x)/x",
            lower="0",
            upper="1"
        )
        assert result["converged"] is True


class TestNumericIntegrateSamples:
    """Tests for sample-based integration."""

    def test_trapezoid(self):
        """Test trapezoid integration on samples."""
        from skills.math.numeric_integrate import run
        result = run(
            mode="samples",
            x=[0, 1, 2, 3],
            y=[0, 1, 4, 9],
            rule="trapezoid"
        )
        assert result["value"] == pytest.approx(9.5, abs=0.1)


class TestNumericIntegrateDouble:
    """Tests for double integration."""

    def test_double_integral(self):
        """Test double integral over unit square."""
        from skills.math.numeric_integrate import run
        result = run(
            mode="double",
            expression="x*y",
            outer_bounds=["0", "1"],
            inner_bounds=["0", "1"]
        )
        assert result["value"] == pytest.approx(0.25, abs=0.01)


class TestNumericIntegrateGracefulDegradation:
    """Test graceful degradation."""

    def test_no_scipy_returns_error(self):
        """When scipy is not available, should return error."""
        from skills.math import numeric_integrate
        orig = numeric_integrate._SCIPY_AVAILABLE
        try:
            numeric_integrate._SCIPY_AVAILABLE = False
            result = numeric_integrate.run(expression="x**2")
            assert "error" in result
        finally:
            numeric_integrate._SCIPY_AVAILABLE = orig
