"""pytest tests for scipy_optimize skill (B-123)."""
from __future__ import annotations

import pytest


class TestScipyOptimize:
    """Tests for scipy_optimize skill - minimization."""

    def test_minimize_simple(self):
        """Test simple minimization."""
        from skills.math.scipy_optimize import run
        result = run(objective="x**2 - 4*x + 1", variables=["x"])
        assert result["success"] is True

    def test_minimize_bounded(self):
        """Test bounded minimization."""
        from skills.math.scipy_optimize import run
        result = run(
            objective="x**2 + y**2",
            variables=["x", "y"],
            bounds={"x": [1, 5], "y": [1, 5]}
        )
        assert result["success"] is True

    def test_maximize(self):
        """Test maximization via sign flip."""
        from skills.math.scipy_optimize import run
        result = run(
            objective="-(x-3)**2 + 10",
            variables=["x"],
            maximize=True
        )
        assert result["direction"] == "maximize"


class TestScipyOptimizeFit:
    """Tests for curve fitting."""

    def test_fit_linear(self):
        """Test linear curve fitting."""
        from skills.math.scipy_optimize import run
        result = run(
            mode="fit",
            model="linear",
            x=[1, 2, 3, 4],
            y=[3, 5, 7, 9]
        )
        assert "params" in result
        assert result["r_squared"] > 0.99


class TestScipyOptimizeRoot:
    """Tests for root finding."""

    def test_root_bracket(self):
        """Test root finding with bracket."""
        from skills.math.scipy_optimize import run
        result = run(
            mode="root",
            objective="x**2 - 2",
            bracket=[1, 2]
        )
        assert result["is_converged"] is True


class TestScipyOptimizeGracefulDegradation:
    """Test graceful degradation."""

    def test_no_scipy_returns_error(self):
        """When scipy is not available, should return error."""
        from skills.math import scipy_optimize
        orig = scipy_optimize._SCIPY_AVAILABLE
        try:
            scipy_optimize._SCIPY_AVAILABLE = False
            result = scipy_optimize.run(objective="x**2")
            assert "error" in result
        finally:
            scipy_optimize._SCIPY_AVAILABLE = orig
