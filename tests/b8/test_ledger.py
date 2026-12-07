"""Tests for ledger skill."""
import pytest
import tempfile
import os
from skills.finance import ledger


class TestLedger:
    """Test ledger skill."""

    def setup_method(self):
        """Create temp db for each test."""
        self.db_path = tempfile.mktemp(suffix=".db")

    def teardown_method(self):
        """Clean up temp db."""
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_add_entry(self):
        """Test adding a single entry."""
        result = ledger.add(self.db_path, {
            "date": "2024-01-15",
            "amount": 35.50,
            "category": "餐饮",
            "direction": "expense",
        })
        assert result["entry_id"] == 1
        assert result["amount_yuan"] == 35.50

    def test_add_batch(self):
        """Test batch import."""
        entries = [
            {"date": "2024-01-01", "amount": 5000, "category": "工资", "direction": "income"},
            {"date": "2024-01-05", "amount": 2000, "category": "餐饮", "direction": "expense"},
        ]
        result = ledger.add_batch(self.db_path, entries)
        assert result["inserted"] == 2

    def test_query(self):
        """Test querying entries."""
        ledger.add(self.db_path, {"date": "2024-01-15", "amount": 100, "category": "餐饮", "direction": "expense"})
        result = ledger.query(self.db_path)
        assert len(result["entries"]) == 1

    def test_update(self):
        """Test updating an entry."""
        add_result = ledger.add(self.db_path, {"date": "2024-01-15", "amount": 100, "category": "餐饮", "direction": "expense"})
        result = ledger.update(self.db_path, add_result["entry_id"], {"amount": 150})
        assert result["updated"] == 1

    def test_delete(self):
        """Test soft delete."""
        add_result = ledger.add(self.db_path, {"date": "2024-01-15", "amount": 100, "category": "餐饮", "direction": "expense"})
        result = ledger.delete(self.db_path, add_result["entry_id"])
        assert result["deleted"] == 1

    def test_invalid_category(self):
        """Test that invalid category is rejected."""
        with pytest.raises(ValueError):
            ledger.add(self.db_path, {"date": "2024-01-15", "amount": 100, "category": "无效分类", "direction": "expense"})

    def test_monthly_report(self):
        """Test monthly report."""
        ledger.add(self.db_path, {"date": "2024-01-10", "amount": 5000, "category": "工资", "direction": "income"})
        ledger.add(self.db_path, {"date": "2024-01-15", "amount": 2000, "category": "餐饮", "direction": "expense"})
        result = ledger.monthly_report(self.db_path, "2024-01")
        assert result["income"] == 5000
        assert result["expense"] == 2000


class TestLedgerReport:
    """Test ledger reporting features."""

    def setup_method(self):
        """Create temp db."""
        self.db_path = tempfile.mktemp(suffix=".db")

    def teardown_method(self):
        """Clean up."""
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_category_breakdown(self):
        """Test category breakdown."""
        ledger.add(self.db_path, {"date": "2024-01-10", "amount": 5000, "category": "工资", "direction": "income"})
        ledger.add(self.db_path, {"date": "2024-01-15", "amount": 2000, "category": "餐饮", "direction": "expense"})
        result = ledger.category_breakdown(self.db_path, "2024-01")
        assert "categories" in result

    def test_trend(self):
        """Test trend over months."""
        ledger.add(self.db_path, {"date": "2024-01-10", "amount": 5000, "category": "工资", "direction": "income"})
        result = ledger.trend(self.db_path, months=3)
        assert "months" in result


class TestRegister:
    """Test registration."""

    def test_register(self):
        """Test register function exists."""
        assert hasattr(ledger, "register")
        assert callable(ledger.register)
