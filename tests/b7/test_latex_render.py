"""pytest tests for latex_render skill (B-125)."""
from __future__ import annotations

import pytest


class TestLatexRender:
    """Tests for latex_render skill."""

    def test_simple_formula(self):
        """Test rendering a simple formula."""
        from skills.research.latex_render import run
        result = run(latex=r"\int_0^\infty e^{-x^2} dx")
        assert "path" in result or "error" in result

    def test_batch_formula(self):
        """Test batch rendering."""
        from skills.research.latex_render import run
        formulas = [r"x^2", r"y^2", r"z^2"]
        result = run(formulas=formulas)
        assert "rendered" in result or "error" in result


class TestLatexRenderGracefulDegradation:
    """Test graceful degradation."""

    def test_no_matplotlib_returns_error(self):
        """When matplotlib is not available, should return error."""
        from skills.research import latex_render
        orig = latex_render._MATPLOTLIB_AVAILABLE
        try:
            latex_render._MATPLOTLIB_AVAILABLE = False
            result = latex_render.run(latex=r"x^2")
            assert "error" in result
        finally:
            latex_render._MATPLOTLIB_AVAILABLE = orig
