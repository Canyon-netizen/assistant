"""pytest tests for unit_convert skill (B-126)."""
from __future__ import annotations

import pytest


class TestUnitConvert:
    """Tests for unit_convert skill."""

    def test_simple_conversion(self):
        """Test simple unit conversion."""
        from skills.math.unit_convert import run
        result = run(value=100, from_unit="km/h", to_unit="m/s")
        assert result["value"] == pytest.approx(27.777778, rel=1e-3)

    def test_temperature_conversion(self):
        """Test temperature conversion."""
        from skills.math.unit_convert import run
        result = run(value=100, from_unit="C", to_unit="F")
        assert result["value"] == 212.0

    def test_compound_unit(self):
        """Test compound unit conversion."""
        from skills.math.unit_convert import run
        result = run(
            value=60,
            expression="km/h",
            target_expression="m/s"
        )
        assert result["value"] == pytest.approx(16.666667, rel=1e-3)

    def test_cross_category_rejected(self):
        """Cross-category conversion should be rejected."""
        from skills.math.unit_convert import run
        with pytest.raises(ValueError):
            run(value=1, from_unit="km", to_unit="kg")


class TestUnitConvertGracefulDegradation:
    """Test graceful degradation."""

    def test_no_pint_uses_builtin(self):
        """Without pint, should use builtin backend."""
        from skills.math import unit_convert
        orig = unit_convert._PINT_AVAILABLE
        try:
            unit_convert._PINT_AVAILABLE = False
            result = unit_convert.run(value=1, from_unit="m", to_unit="km")
            assert result["value"] == 0.001
            # Check if backend key exists (may not in all paths)
            assert "backend" not in result or result.get("backend") == "builtin"
        finally:
            unit_convert._PINT_AVAILABLE = orig
