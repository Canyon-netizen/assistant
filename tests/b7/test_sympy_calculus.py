"""pytest tests for sympy_calculus skill (B-121-2)."""
from __future__ import annotations

import pytest


class TestSympyCalculus:
    """Tests for sympy_calculus skill."""

    def test_derivative(self):
        """Test derivative operation."""
        from skills.math.sympy_calculus import run
        result = run(expression="x**2", variable="x", operation="diff")
        assert "result" in result

    def test_integrate_indefinite(self):
        """Test indefinite integral."""
        from skills.math.sympy_calculus import run
        result = run(expression="x**2", variable="x", operation="integrate")
        assert "result" in result

    def test_limit(self):
        """Test limit operation."""
        from skills.math.sympy_calculus import run
        result = run(expression="sin(x)/x", variable="x", operation="limit", at="0")
        assert "result" in result

    def test_series(self):
        """Test Taylor series expansion."""
        from skills.math.sympy_calculus import run
        result = run(expression="exp(x)", variable="x", operation="series", order=3)
        assert "result" in result

    def test_simplify(self):
        """Test simplify operation."""
        from skills.math.sympy_calculus import run
        result = run(expression="x + x", variable="x", operation="simplify")
        assert "result" in result
