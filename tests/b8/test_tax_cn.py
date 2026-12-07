"""Tests for tax_cn skill."""
import pytest
from skills.finance import tax_cn


class TestSalaryTax:
    """Test salary tax calculation."""

    def test_salary_tax_basic(self):
        """Test basic salary tax."""
        result = tax_cn.salary_tax(monthly_salary=10000, months=12)
        assert result["tax"] > 0
        assert "monthly_schedule" in result

    def test_salary_tax_zero_income(self):
        """Test zero income."""
        result = tax_cn.salary_tax(monthly_salary=0, months=12)
        assert result["tax"] == 0

    def test_salary_tax_with_deductions(self):
        """Test with social insurance and deductions."""
        result = tax_cn.salary_tax(monthly_salary=30000, months=12, social_insurance=2000, special_deductions=1000)
        assert result["tax"] > 0

    def test_policy_version(self):
        """Test policy version is included."""
        result = tax_cn.salary_tax(monthly_salary=10000)
        assert "policy_version" in result


class TestBonusTax:
    """Test bonus tax calculation."""

    def test_bonus_tax_separate(self):
        """Test separate bonus tax."""
        result = tax_cn.bonus_tax(bonus=100000, mode="separate")
        assert result["tax"] > 0

    def test_bonus_tax_combined(self):
        """Test combined bonus tax."""
        result = tax_cn.bonus_tax(bonus=100000, mode="combined")
        assert result["tax"] > 0

    def test_bonus_tax_zero(self):
        """Test zero bonus."""
        result = tax_cn.bonus_tax(bonus=0)
        assert result["tax"] == 0


class TestVAT:
    """Test VAT calculation."""

    def test_vat_general(self):
        """Test general taxpayer VAT."""
        result = tax_cn.vat(revenue=100000, taxpayer="general", input_vat=8000, vat_rate=0.13)
        assert result["vat_payable"] == 5000

    def test_vat_small_scale(self):
        """Test small-scale taxpayer VAT."""
        result = tax_cn.vat(revenue=100000, taxpayer="small_scale", levy_rate=0.03)
        assert result["vat_payable"] > 0

    def test_vat_with_credit(self):
        """Test VAT with input credit."""
        result = tax_cn.vat(revenue=100000, taxpayer="general", input_vat=20000, vat_rate=0.13)
        assert result["credit_carried_forward"] > 0


class TestSurcharges:
    """Test surcharge calculation."""

    def test_surcharges(self):
        """Test surcharge calculation."""
        result = tax_cn.surcharges(vat_amount=5000, city_rate=0.07)
        assert result["surcharges"]["total"] > 0


class TestCorporateIncomeTax:
    """Test corporate income tax."""

    def test_cit_small_micro(self):
        """Test small micro enterprise CIT."""
        result = tax_cn.corporate_income_tax(taxable_profit=1000000, small_micro=True)
        assert result["cit"] > 0

    def test_cit_loss(self):
        """Test loss scenario."""
        result = tax_cn.corporate_income_tax(taxable_profit=-100000)
        assert result["cit"] == 0

    def test_cit_above_threshold(self):
        """Test above small micro threshold."""
        result = tax_cn.corporate_income_tax(taxable_profit=5000000, small_micro=True)
        assert result["effective_rate_pct"] > 5


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(tax_cn, "register")
        assert callable(tax_cn.register)
