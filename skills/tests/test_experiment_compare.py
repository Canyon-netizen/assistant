"""Test experiment_compare skill — table normalization and rendering."""
import pytest
from skills.research.experiment_compare import (
    _parse_value,
    _canonical_metric,
    _best_value,
    normalize_tables,
    render_markdown,
    render_latex,
    DEFAULT_ALIASES,
    DOWN_IS_BETTER,
)


class TestParseValue:
    def test_basic_numbers(self):
        assert _parse_value("28.4") == 28.4
        assert _parse_value("0.912") == 0.912
        assert _parse_value("-3.14") == -3.14

    def test_thousands_separator(self):
        assert _parse_value("1,234.5") == 1234.5
        assert _parse_value("12,345") == 12345.0

    def test_percent(self):
        assert _parse_value("28.4%") == 28.4
        assert _parse_value("95.2%") == 95.2

    def test_with_unit(self):
        assert _parse_value("123.45ms") == 123.45
        assert _parse_value("28.4 MB/s") == 28.4

    def test_invalid(self):
        assert _parse_value("n/a") is None
        assert _parse_value("") is None
        assert _parse_value(None) is None
        assert _parse_value("--") is None

    def test_first_match_only(self):
        assert _parse_value("28.4 ± 0.3") == 28.4


class TestCanonicalMetric:
    def test_exact_match(self):
        assert _canonical_metric("BLEU") == "bleu"
        assert _canonical_metric("bleu") == "bleu"

    def test_alias_match(self):
        assert _canonical_metric("acc") == "accuracy"
        assert _canonical_metric("F1-Score") == "f1"
        assert _canonical_metric("perplexity") == "perplexity"

    def test_no_match(self):
        assert _canonical_metric("custom_metric") == "custom_metric"
        assert _canonical_metric("something") == "something"

    def test_custom_aliases(self):
        aliases = {"bleu": ["bleu", "my_bleu"]}
        assert _canonical_metric("my_bleu", aliases) == "bleu"


class TestBestValue:
    def test_higher_is_better(self):
        assert _best_value([1.0, 2.0, 3.0], "accuracy", ["accuracy"]) == 3.0

    def test_down_is_better(self):
        assert _best_value([1.0, 2.0, 3.0], "perplexity") == 1.0
        assert _best_value([1.0, 2.0, 3.0], "wer") == 1.0

    def test_empty(self):
        assert _best_value([], "accuracy") is None

    def test_default_higher(self):
        # 不在 DOWN_IS_BETTER 也不在 higher_is_better 时，返回 max 但不是"最优"
        # _best_value 不区分"默认"和"显式"，只返回 max
        assert _best_value([1.0, 2.0, 3.0], "unknown_metric") == 3.0


class TestNormalizeTables:
    def test_basic_merge(self):
        tables = [
            {
                "paper": "/path/to/paper_a.pdf",
                "header": ["Method", "Accuracy", "F1"],
                "rows": [
                    ["Ours", "85.2", "82.1"],
                    ["Baseline", "80.0", "78.5"],
                ],
            },
            {
                "paper": "/path/to/paper_b.pdf",
                "header": ["Method", "Accuracy", "BLEU"],
                "rows": [
                    ["Ours", "87.0", "32.5"],
                    ["Old", "79.0", "28.0"],
                ],
            },
        ]
        matrix = normalize_tables(tables)
        assert "accuracy" in matrix
        assert "f1" in matrix
        assert "bleu" in matrix

        assert matrix["accuracy"]["Ours"]["value"] == 87.0  # paper_b 更高
        assert matrix["accuracy"]["Baseline"]["value"] == 80.0

    def test_same_paper_best_value(self):
        """同一论文多次上报同一 metric 时取最大值"""
        tables = [
            {
                "paper": "/path/to/paper.pdf",
                "header": ["Method", "BLEU"],
                "rows": [
                    ["Ours", "28.4"],
                    ["Ours", "28.6"],  # 更高，应该覆盖
                    ["Baseline", "25.0"],
                ],
            },
        ]
        matrix = normalize_tables(tables)
        assert matrix["bleu"]["Ours"]["value"] == 28.6

    def test_metric_alias_merge(self):
        """BLEU 和 bleu-4 应该归并到同一个 metric"""
        tables = [
            {
                "paper": "/path/to/a.pdf",
                "header": ["Method", "BLEU-4"],
                "rows": [["Model", "28.4"]],
            },
            {
                "paper": "/path/to/b.pdf",
                "header": ["Method", "bleu"],
                "rows": [["Model", "28.5"]],
            },
        ]
        matrix = normalize_tables(tables)
        # 两个别名都归到 bleu
        assert "bleu" in matrix
        # Model 只出现一次，取最大值
        assert matrix["bleu"]["Model"]["value"] == 28.5


class TestRenderMarkdown:
    def test_empty(self):
        out = render_markdown({})
        assert "Metric" in out

    def test_basic_table(self):
        matrix = {
            "accuracy": {
                "Ours": {"raw": "85.2", "value": 85.2, "paper": "a"},
                "Baseline": {"raw": "80.0", "value": 80.0, "paper": "b"},
            }
        }
        out = render_markdown(matrix, precision=2, higher_is_better=["accuracy"])
        assert "**85.20**" in out  # 最优值加粗
        assert "80.00" in out  # 非最优值不加粗

    def test_perplexity_best_marked(self):
        matrix = {
            "perplexity": {
                "Good": {"raw": "12.3", "value": 12.3, "paper": "a"},
                "Bad": {"raw": "45.6", "value": 45.6, "paper": "b"},
            }
        }
        out = render_markdown(matrix, precision=2)
        assert "**12.30**" in out  # perplexity 越小越好
        assert "45.60" in out


class TestRenderLatex:
    def test_empty(self):
        out = render_latex({})
        assert "\\begin{table}" in out
        assert "\\end{table}" in out

    def test_basic_table(self):
        matrix = {
            "BLEU": {
                "Ours": {"raw": "28.4", "value": 28.4, "paper": "a"},
            }
        }
        out = render_latex(matrix, caption="My Results", label="tab:results")
        assert "\\caption{My Results}" in out
        assert "\\label{tab:results}" in out
        assert "\\begin{tabular}{lc}" in out
        assert "\\toprule" in out
        assert "\\bottomrule" in out
        assert "28.40" in out
