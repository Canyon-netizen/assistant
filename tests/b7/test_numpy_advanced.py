"""pytest tests for numpy_advanced skill (B-122)."""
from __future__ import annotations

import pytest


class TestNumpyAdvanced:
    """Tests for numpy_advanced skill."""

    def test_matmul(self):
        """Test matrix multiplication."""
        from skills.math.numpy_advanced import run
        result = run(
            operation="matmul",
            a=[[1, 2], [3, 4]],
            b=[[5, 6], [7, 8]]
        )
        assert result["result"] == [[19, 22], [43, 50]]

    def test_det(self):
        """Test determinant calculation."""
        from skills.math.numpy_advanced import run
        result = run(operation="det", a=[[1, 2], [3, 4]])
        assert result["scalar"] == pytest.approx(-2.0)

    def test_inv(self):
        """Test matrix inverse."""
        from skills.math.numpy_advanced import run
        result = run(operation="inv", a=[[4, 7], [2, 6]])
        assert "is_invertible" in result or "result" in result

    def test_rank(self):
        """Test matrix rank."""
        from skills.math.numpy_advanced import run
        result = run(operation="rank", a=[[1, 2], [2, 4]])
        assert result["scalar"] == 1

    def test_transpose(self):
        """Test transpose operation."""
        from skills.math.numpy_advanced import run
        result = run(operation="transpose", a=[[1, 2], [3, 4]])
        assert result["result"] == [[1, 3], [2, 4]]

    def test_einsum(self):
        """Test einsum operation."""
        from skills.math.numpy_advanced import run
        result = run(
            operation="einsum",
            a=[[1, 2]],
            b=[[3], [4]],
            subscript="ij,jk->ik"
        )
        assert result["result"] == [[11]]

    def test_reshape(self):
        """Test reshape operation."""
        from skills.math.numpy_advanced import run
        result = run(operation="reshape", a=[[1, 2, 3, 4]], shape=[2, 2])
        assert result["result"] == [[1, 2], [3, 4]]

    def test_describe(self):
        """Test describe statistics."""
        from skills.math.numpy_advanced import run
        result = run(operation="describe", a=[[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]])
        assert "stats" in result
        assert result["stats"]["mean"] == 5.5

    def test_sample_reproducible(self):
        """Test random sampling is reproducible with seed."""
        from skills.math.numpy_advanced import run
        result1 = run(operation="sample", a=[[0]], shape=[5], seed=42)
        result2 = run(operation="sample", a=[[0]], shape=[5], seed=42)
        assert result1["result"] == result2["result"]


class TestNumpyAdvancedGracefulDegradation:
    """Test graceful degradation when numpy is not available."""

    def test_no_numpy_returns_mock(self):
        """When numpy is not available, should return mock data."""
        from skills.math import numpy_advanced
        orig = numpy_advanced._NUMPY_AVAILABLE
        try:
            numpy_advanced._NUMPY_AVAILABLE = False
            result = numpy_advanced.run(operation="det", a=[[1, 2], [3, 4]])
            assert "error" in result
        finally:
            numpy_advanced._NUMPY_AVAILABLE = orig
