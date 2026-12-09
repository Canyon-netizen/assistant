"""pytest tests for matrix_calc skill (B-127)."""
from __future__ import annotations

import pytest


class TestMatrixCalc:
    """Tests for matrix_calc skill."""

    def test_det(self):
        """Test determinant calculation."""
        from skills.math.matrix_calc import run
        result = run(operation="det", a=[[1, 2], [3, 4]])
        assert result["scalar"] == -2.0
        assert result["is_invertible"] is True

    def test_singular_matrix(self):
        """Test singular matrix detection."""
        from skills.math.matrix_calc import run
        result = run(operation="det", a=[[1, 2], [2, 4]])
        assert result["is_invertible"] is False

    def test_inv(self):
        """Test matrix inverse."""
        from skills.math.matrix_calc import run
        result = run(operation="inverse", a=[[4, 7], [2, 6]])
        assert result["is_invertible"] is True
        assert result["result"] is not None

    def test_transpose(self):
        """Test transpose."""
        from skills.math.matrix_calc import run
        result = run(operation="transpose", a=[[1, 2], [3, 4]])
        assert result["result"] == [[1, 3], [2, 4]]

    def test_rank(self):
        """Test rank calculation."""
        from skills.math.matrix_calc import run
        result = run(operation="rank", a=[[1, 2], [2, 4]])
        assert result["scalar"] == 1


class TestMatrixCalcDecompose:
    """Tests for matrix decomposition."""

    def test_lu_decomposition(self):
        """Test LU decomposition."""
        from skills.math.matrix_calc import run
        result = run(operation="lu", a=[[4, 3], [6, 3]])
        assert "factors" in result

    def test_qr_decomposition(self):
        """Test QR decomposition."""
        from skills.math.matrix_calc import run
        result = run(operation="qr", a=[[4, 3], [6, 3]])
        assert "factors" in result

    def test_svd_decomposition(self):
        """Test SVD decomposition."""
        from skills.math.matrix_calc import run
        result = run(operation="svd", a=[[4, 3], [6, 3]])
        assert "factors" in result


class TestMatrixCalcSolve:
    """Tests for linear system solving."""

    def test_unique_solution(self):
        """Test solving system with unique solution."""
        from skills.math.matrix_calc import run
        result = run(operation="solve", a=[[2, 1], [1, -1]], rhs=[5, 1])
        assert result["solvability"] == "unique"

    def test_inconsistent_system(self):
        """Test inconsistent system."""
        from skills.math.matrix_calc import run
        result = run(operation="solve", a=[[1, 1], [2, 2]], rhs=[1, 3])
        assert result["solvability"] == "none"


class TestMatrixCalcGracefulDegradation:
    """Test graceful degradation."""

    def test_no_numpy_returns_error(self):
        """When numpy is not available, should return error."""
        from skills.math import matrix_calc
        orig = matrix_calc._NUMPY_AVAILABLE
        try:
            matrix_calc._NUMPY_AVAILABLE = False
            result = matrix_calc.run(operation="det", a=[[1, 2], [3, 4]])
            assert "error" in result
        finally:
            matrix_calc._NUMPY_AVAILABLE = orig
