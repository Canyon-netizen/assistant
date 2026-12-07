r"""Test experiment_viz LaTeX export functionality."""
import pytest
from skills.research.experiment_viz import escape_latex, to_booktabs, to_pgfplots, _is_number


class TestEscapeLatex:
    def test_returns_string(self):
        """验证返回字符串，不崩溃"""
        result = escape_latex("test string")
        assert isinstance(result, str)

    def test_underscore_escaped(self):
        """下划线应该被转义"""
        assert r"\_" in escape_latex("model_name")

    def test_empty_string(self):
        assert escape_latex("") == ""
        assert escape_latex(None) == ""


class TestIsNumber:
    def test_valid_numbers(self):
        assert _is_number("123")
        assert _is_number("45.67")
        assert _is_number("-0.5")
        assert _is_number(42)

    def test_invalid(self):
        assert not _is_number("n/a")
        assert not _is_number("abc")
        assert not _is_number(None)


class TestToBooktabs:
    def test_basic(self):
        rows = [
            {"model": "BERT", "acc": 0.85, "f1": 0.82},
            {"model": "RoBERTa", "acc": 0.88, "f1": 0.85},
        ]
        cols = ["model", "acc", "f1"]
        out = to_booktabs(rows, cols)
        assert "\\begin{table}" in out
        assert "\\toprule" in out
        assert "\\bottomrule" in out
        assert "\\midrule" in out
        assert "BERT" in out
        assert "RoBERTa" in out

    def test_caption_label(self):
        rows = [{"a": "x", "b": 1}]
        out = to_booktabs(rows, ["a", "b"], caption="My Results", label="tab:main")
        assert "\\caption{My Results}" in out
        assert "\\label{tab:main}" in out

    def test_highlight_best(self):
        rows = [
            {"model": "A", "acc": 0.85},
            {"model": "B", "acc": 0.92},
        ]
        out = to_booktabs(rows, ["model", "acc"], highlight_best=True)
        assert r"\textbf{0.92}" in out
        assert r"\textbf{0.85}" not in out

    def test_special_chars_escaped(self):
        rows = [{"model": "model_name", "acc": 0.85}]
        out = to_booktabs(rows, ["model", "acc"])
        assert r"model\_name" in out

    def test_empty_rows(self):
        out = to_booktabs([], ["a", "b"])
        assert "\\begin{table}" in out


class TestToPgfplots:
    def test_basic(self):
        series = [{"label": "train", "x": [1, 2, 3], "y": [0.9, 0.5, 0.2]}]
        out = to_pgfplots(series, xlabel="Step", ylabel="Loss")
        assert "\\begin{tikzpicture}" in out
        assert "\\begin{axis}" in out
        assert "\\end{axis}" in out
        assert "\\end{tikzpicture}" in out

    def test_coords(self):
        series = [{"label": "train", "x": [1, 2], "y": [0.9, 0.5]}]
        out = to_pgfplots(series)
        assert "(1,0.9)" in out
        assert "(2,0.5)" in out

    def test_multiple_series(self):
        series = [
            {"label": "train", "x": [1, 2], "y": [0.9, 0.5]},
            {"label": "val", "x": [1, 2], "y": [0.8, 0.6]},
        ]
        out = to_pgfplots(series)
        assert "\\legend{train,val}" in out
        assert out.count("\\addplot") == 2
