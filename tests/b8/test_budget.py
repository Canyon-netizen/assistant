"""Tests for budget skill."""
import pytest
from skills.finance import budget


class TestCreatePlan:
    """Test budget plan creation."""

    def test_fifty_thirty_twenty(self):
        """Test 50/30/20 rule - savings first approach."""
        result = budget.create_plan(income=15000)
        assert result["base_income"] == 15000
        # Savings-first: savings = 20% of income, needs gets remaining
        assert result["allocation"]["savings"]["amount"] == 3000
        # needs = income - savings = 15000 - 3000 = 12000
        assert result["allocation"]["needs"]["amount"] == 12000

    def test_custom_rule(self):
        """Test custom rule."""
        result = budget.create_plan(income=10000, rule="custom", needs_pct=60, wants_pct=20, savings_pct=20)
        assert result["allocation"]["needs"]["amount"] == 6000

    def test_variable_income(self):
        """Test variable income uses lowest month."""
        result = budget.create_plan(
            income=10000,
            income_variability="variable",
            monthly_incomes=[8000, 12000, 9000],
        )
        assert result["base_income"] == 8000  # Uses lowest

    def test_feasibility_check(self):
        """Test feasibility check."""
        # With savings-first, fixed expenses exceeding needs triggers infeasible
        result = budget.create_plan(income=10000, fixed_expenses={"房租": 9000})
        assert result["feasible"] is False

    def test_emergency_fund(self):
        """Test emergency fund calculation."""
        result = budget.create_plan(income=10000, fixed_expenses={"房租": 5000}, emergency_months=6)
        assert result["emergency_fund_target"] == 30000


class TestTrack:
    """Test budget tracking."""

    def test_track_on_track(self):
        """Test tracking when on track."""
        # Use day 10 in 30-day month so time progress is 33.3%
        # Spending 50% budget means pace = 1.5 which is > 1.1 threshold
        # Let's use lower spending: 30% at day 10/30 = 33.3% time -> pace = 0.9
        budget_dict = {"餐饮": 2000, "交通": 500}
        actual_dict = {"餐饮": 600, "交通": 150}  # 30% of budget
        result = budget.track(budget_dict, actual_dict, as_of_day=10, year=2024, month=1)
        assert result["overall_status"] == "on_track"

    def test_track_over_budget(self):
        """Test tracking when over budget."""
        budget_dict = {"餐饮": 2000}
        actual_dict = {"餐饮": 2500}
        result = budget.track(budget_dict, actual_dict, as_of_day=15, year=2024, month=1)
        assert result["overall_status"] == "over_budget"

    def test_track_warning(self):
        """Test tracking when pace is too fast."""
        budget_dict = {"餐饮": 2000}
        actual_dict = {"餐饮": 1350}  # 67.5% used at 50% time
        result = budget.track(budget_dict, actual_dict, as_of_day=15, year=2024, month=1)
        assert result["overall_status"] == "warning"

    def test_unbudgeted_categories(self):
        """Test unbudgeted categories are tracked."""
        budget_dict = {"餐饮": 2000}
        actual_dict = {"餐饮": 1000, "购物": 500}  # 购物 is unbudgeted
        result = budget.track(budget_dict, actual_dict, as_of_day=15, year=2024, month=1)
        assert "购物" in result["unbudgeted_categories"]

    def test_forecast(self):
        """Test month-end forecast."""
        budget_dict = {"餐饮": 2000, "交通": 500}
        actual_dict = {"餐饮": 1000, "交通": 250}
        result = budget.track(budget_dict, actual_dict, as_of_day=15, year=2024, month=1)
        assert "month_end_forecast" in result


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(budget, "register")
        assert callable(budget.register)
