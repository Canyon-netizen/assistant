"""Tests for risk_var skill."""
import pytest
from skills.finance import risk_var


class TestVaR:
    """Test VaR calculations."""

    def test_mock_var(self):
        """Test mock VaR when numpy unavailable."""
        result = risk_var.run({"AAPL": [0.01] * 70}, portfolio_value=1000000)
        # Should return data
        assert "results" in result

    def test_run_with_returns(self):
        """Test with returns data."""
        # Generate some mock returns
        import random
        random.seed(42)
        returns = {
            "AAPL": [random.gauss(0.001, 0.02) for _ in range(100)],
        }
        result = risk_var.run(returns, portfolio_value=1000000)
        assert "results" in result


class TestStressTest:
    """Test stress testing."""

    def test_stress_test(self):
        """Test stress test calculation."""
        exposures = {"equity": 600000, "bond": 300000, "cash": 100000}
        result = risk_var.stress_test(exposures, scenarios=["gfc_2008"])
        assert "scenarios" in result
        assert len(result["scenarios"]) > 0

    def test_custom_shock(self):
        """Test custom shock."""
        exposures = {"equity": 100000}
        result = risk_var.stress_test(exposures, scenarios=["custom"], custom_shocks={"equity": -0.2})
        assert result["scenarios"][0]["total_loss"] < 0


class TestRiskProfile:
    """Test risk profile questionnaire."""

    def test_risk_profile_valid(self):
        """Test valid risk profile."""
        answers = {
            "q1_horizon": 3,
            "q2_experience": 2,
            "q3_loss_tolerance": 2,
            "q4_income_stability": 3,
            "q5_goal": 2,
        }
        result = risk_var.risk_profile_score(answers)
        assert "profile" in result
        assert "level" in result["profile"]

    def test_risk_profile_missing(self):
        """Test missing answers."""
        answers = {"q1_horizon": 3}
        with pytest.raises(ValueError):
            risk_var.risk_profile_score(answers)

    def test_risk_profile_bounds(self):
        """Test score boundaries."""
        # Minimum score
        answers_min = {k: 0 for k in ["q1_horizon", "q2_experience", "q3_loss_tolerance", "q4_income_stability", "q5_goal"]}
        result_min = risk_var.risk_profile_score(answers_min)
        assert result_min["profile"]["level"] == "保守型"

        # Maximum score (20 points = 成长型 per the level thresholds)
        answers_max = {k: 3 for k in ["q1_horizon", "q2_experience", "q3_loss_tolerance", "q4_income_stability", "q5_goal"]}
        result_max = risk_var.risk_profile_score(answers_max)
        assert result_max["profile"]["level"] == "成长型"


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(risk_var, "register")
        assert callable(risk_var.register)
