"""Test experiment_viz skill — data loading and chart rendering."""
import json
import pytest
from pathlib import Path

# 检查 matplotlib 是否可用
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    HAS_MATPLOTLIB = True
except Exception:
    HAS_MATPLOTLIB = False

from skills.research.experiment_viz import load_rows, build_series, render_chart


class TestLoadRows:
    def test_csv(self, tmp_path):
        f = tmp_path / "data.csv"
        f.write_text("step,loss,acc\n1,2.5,0.8\n2,2.0,0.85\n")
        rows = load_rows(str(f))
        assert len(rows) == 2
        assert rows[0]["step"] == "1"
        assert rows[0]["loss"] == "2.5"

    def test_json(self, tmp_path):
        f = tmp_path / "data.json"
        f.write_text('[{"step": 1, "loss": 2.5}, {"step": 2, "loss": 2.0}]')
        rows = load_rows(str(f))
        assert len(rows) == 2
        assert rows[0]["loss"] == 2.5

    def test_jsonl(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text('{"step": 1, "loss": 2.5}\n{"step": 2, "loss": 2.0}\n')
        rows = load_rows(str(f))
        assert len(rows) == 2
        assert rows[0]["loss"] == 2.5

    def test_not_found(self):
        with pytest.raises(FileNotFoundError):
            load_rows("/nonexistent/file.csv")


class TestBuildSeries:
    def test_single_series(self):
        rows = [{"step": 1, "loss": 2.5}, {"step": 2, "loss": 2.0}]
        series = build_series(rows, "step", "loss")
        assert len(series) == 1
        assert series[0]["label"] == "series"
        assert series[0]["x"] == [1, 2]
        assert series[0]["y"] == [2.5, 2.0]

    def test_grouped(self):
        rows = [
            {"model": "A", "loss": 2.5},
            {"model": "A", "loss": 2.0},
            {"model": "B", "loss": 3.0},
        ]
        series = build_series(rows, "model", "loss", group_by="model")
        assert len(series) == 2
        labels = {s["label"] for s in series}
        assert labels == {"A", "B"}

    def test_non_numeric_y(self):
        rows = [{"step": 1, "loss": "bad"}, {"step": 2, "loss": 2.0}]
        with pytest.raises(ValueError, match="非数值"):
            build_series(rows, "step", "loss")


class TestRenderChart:
    @pytest.mark.skipif(not HAS_MATPLOTLIB, reason="matplotlib not installed")
    def test_line_chart(self, tmp_path):
        series = [{"label": "train", "x": [1, 2, 3], "y": [0.9, 0.5, 0.2]}]
        out = tmp_path / "chart.png"
        result = render_chart(series, output=str(out), dpi=72)
        assert out.exists()
        assert result["format"] == "png"
        assert result["series_count"] == 1
        assert result["points"] == 3

    @pytest.mark.skipif(not HAS_MATPLOTLIB, reason="matplotlib not installed")
    def test_bar_chart(self, tmp_path):
        series = [{"label": "acc", "x": ["A", "B"], "y": [0.85, 0.92]}]
        out = tmp_path / "chart.pdf"
        result = render_chart(series, kind="bar", output=str(out))
        assert out.exists()
        assert result["format"] == "pdf"
        assert result["kind"] == "bar"

    def test_no_matplotlib_returns_error(self, tmp_path, monkeypatch):
        """当 matplotlib 与 Pillow 均不可用时，应返回 error 而不是抛异常"""
        import sys
        series = [{"label": "test", "x": [1], "y": [1.0]}]
        out = tmp_path / "chart.png"
        monkeypatch.setitem(sys.modules, "matplotlib", None)
        monkeypatch.setitem(sys.modules, "matplotlib.pyplot", None)
        monkeypatch.setitem(sys.modules, "PIL", None)
        monkeypatch.setitem(sys.modules, "PIL.Image", None)
        monkeypatch.setitem(sys.modules, "PIL.ImageDraw", None)
        monkeypatch.setitem(sys.modules, "PIL.ImageFont", None)
        result = render_chart(series, output=str(out))
        assert "error" in result
