"""Tests for loan skill."""
import pytest
from skills.finance import loan


class TestLoanAnnuity:
    """Test loan annuity calculation."""

    def test_annuity_payment(self):
        """Test annuity payment calculation."""
        # 100万、30年、4.2%
        result = loan.run(principal=1000000, annual_rate=4.2, years=30)
        assert result["monthly_payment"] > 0
        assert "schedule" in result

    def test_zero_rate(self):
        """Test zero interest rate."""
        result = loan.run(principal=100000, annual_rate=0, years=10)
        assert result["monthly_payment"] == 833.33  # 100000 / 120 months

    def test_one_period(self):
        """Test single period loan."""
        result = loan.run(principal=120000, annual_rate=12, years=1/12)  # 1 month
        assert result["monthly_payment"] > 0

    def test_consistency_check(self):
        """Test consistency check."""
        result = loan.run(principal=1000000, annual_rate=4.2, years=30)
        assert result["checks"]["is_consistent"] is True


class TestLoanEqualPrincipal:
    """Test equal principal calculation."""

    def test_equal_principal(self):
        """Test equal principal method."""
        result = loan.equal_principal_schedule(1000000, 4.2, 360)
        assert result["method"] == "equal_principal"
        assert result["first_payment"] > result["last_payment"]

    def test_total_interest_less_than_annuity(self):
        """Test that equal principal has less total interest."""
        ann = loan.annuity_schedule(1000000, 4.2, 360)
        eqp = loan.equal_principal_schedule(1000000, 4.2, 360)
        assert eqp["total_interest"] < ann["total_interest"]


class TestPrepayment:
    """Test prepayment calculation."""

    def test_prepayment_shorten_term(self):
        """Test shorten term prepayment."""
        result = loan.prepayment(1000000, 4.2, 360, 100000, 60, prepay_mode="shorten_term")
        assert "interest_saved" in result

    def test_prepayment_reduce_payment(self):
        """Test reduce payment prepayment."""
        result = loan.prepayment(1000000, 4.2, 360, 100000, 60, prepay_mode="reduce_payment")
        assert "new_payment" in result

    def test_prepayment_full(self):
        """Test full prepayment."""
        result = loan.prepayment(1000000, 4.2, 360, 2000000, 60)  # More than remaining
        assert result["new_remaining_periods"] == 0


class TestCompare:
    """Test method comparison."""

    def test_compare_methods(self):
        """Test comparing annuity vs equal principal."""
        result = loan.compare_methods(1000000, 4.2, 360)
        assert "comparison" in result
        assert result["comparison"]["interest_saving"] > 0


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(loan, "register")
        assert callable(loan.register)
