"""pytest tests for ode_solve skill (B-130)."""
from __future__ import annotations

import pytest


class TestOdeSolveSymbolic:
    """Tests for symbolic ODE solving."""

    def test_simple_ode(self):
        """Test solving simple ODE."""
        from skills.math.ode_solve import solve_symbolic
        result = solve_symbolic(equation="y' = y", func_name="y", independent="x")
        assert "solution" in result

    def test_ode_order(self):
        """Test ODE order detection."""
        from skills.math.ode_solve import solve_symbolic
        # Test with a first-order ODE that we know the order of
        result = solve_symbolic(equation="y' = x + y", func_name="y", independent="x")
        assert "order" in result


class TestOdeSolveNumeric:
    """Tests for numeric ODE solving."""

    def test_exponential_decay(self):
        """Test exponential decay ODE."""
        from skills.math.ode_solve import solve_numeric
        result = solve_numeric(
            system={"y": "-y"},
            t_span=(0, 5),
            y0=[1.0],
            method="RK45"
        )
        assert result["success"] is True

    def test_oscillator(self):
        """Test harmonic oscillator."""
        from skills.math.ode_solve import solve_numeric
        # y'' = -y => y0' = y1, y1' = -y0
        result = solve_numeric(
            system={"y0": "y1", "y1": "-y0"},
            t_span=(0, 10),
            y0=[1.0, 0.0],
            method="RK45"
        )
        assert result["success"] is True
        assert "phase_data" in result


class TestOdeSolveGracefulDegradation:
    """Test graceful degradation."""

    def test_no_scipy_returns_error(self):
        """When scipy is not available, should return error."""
        from skills.math import ode_solve
        orig = ode_solve._SCIPY_AVAILABLE
        try:
            ode_solve._SCIPY_AVAILABLE = False
            result = ode_solve.run(equation="y' = y")
            assert "error" in result
        finally:
            ode_solve._SCIPY_AVAILABLE = orig
