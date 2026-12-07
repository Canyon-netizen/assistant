"""pytest tests for probability_calc skill (B-128)."""
from __future__ import annotations

import pytest


class TestProbabilityCalcDistribution:
    """Tests for probability distribution calculations."""

    def test_normal_cdf(self):
        """Test normal CDF."""
        from skills.math.probability_calc import run
        result = run(
            distribution="normal",
            params={"mu": 0, "sigma": 1},
            operation="cdf",
            x=1.96
        )
        assert result["value"] == pytest.approx(0.975, abs=0.001)

    def test_normal_stats(self):
        """Test normal distribution statistics."""
        from skills.math.probability_calc import run
        result = run(
            distribution="normal",
            params={"mu": 0, "sigma": 1},
            operation="stats"
        )
        assert result["mean"] == 0.0
        assert result["variance"] == 1.0

    def test_t_ppf(self):
        """Test t-distribution ppf."""
        from skills.math.probability_calc import run
        result = run(
            distribution="t",
            params={"df": 10},
            operation="ppf",
            q=0.975
        )
        assert result["value"] == pytest.approx(2.2281, abs=0.01)


class TestProbabilityCalcCombinatorics:
    """Tests for combinatorics."""

    def test_factorial(self):
        """Test factorial."""
        from skills.math.probability_calc import run
        result = run(
            mode="combinatorics",
            count_op="factorial",
            n=5
        )
        assert result["value"] == 120

    def test_combination(self):
        """Test combination."""
        from skills.math.probability_calc import run
        result = run(
            mode="combinatorics",
            count_op="combination",
            n=49,
            k=6
        )
        assert result["value"] == 13983816


class TestProbabilityCalcBayes:
    """Tests for Bayes update."""

    def test_bayes_update(self):
        """Test Bayes update."""
        from skills.math.probability_calc import run
        result = run(
            mode="bayes",
            priors={"sick": 0.01, "healthy": 0.99},
            likelihoods={"sick": 0.99, "healthy": 0.05}
        )
        assert result["most_likely"] == "healthy"
        assert result["posterior"]["sick"] == pytest.approx(0.1667, abs=0.01)


class TestProbabilityCalcGracefulDegradation:
    """Test graceful degradation."""

    def test_no_scipy_returns_error(self):
        """When scipy is not available, should return error."""
        from skills.math import probability_calc
        orig = probability_calc._SCIPY_AVAILABLE
        try:
            probability_calc._SCIPY_AVAILABLE = False
            try:
                result = probability_calc.run(
                    distribution="normal",
                    params={"mu": 0, "sigma": 1},
                    operation="cdf",
                    x=0
                )
                assert "error" in result
            except RuntimeError:
                pass  # Raising exception is also acceptable
        finally:
            probability_calc._SCIPY_AVAILABLE = orig
