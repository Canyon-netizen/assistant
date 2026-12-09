r"""Tests for report_generator skill — outline rendering."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skills.research.report_generator import _table_markdown, load_outline, render_report


# ─── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def sample_outline(tmp_path) -> dict:
    """Create a sample outline with CSV and JSON files."""
    csv_path = tmp_path / "results.csv"
    csv_path.write_text("model,accuracy,f1\nqwen,0.85,0.82\ngpt4,0.92,0.90\n", encoding="utf-8")

    json_path = tmp_path / "config.json"
    json_path.write_text(json.dumps({"lr": 0.001, "epochs": 10}), encoding="utf-8")

    outline = {
        "title": "实验报告",
        "sections": [
            {
                "title": "结果汇总",
                "sources": [{"path": "results.csv"}],
            },
            {
                "title": "配置",
                "sources": [{"path": "config.json"}],
            },
        ]
    }
    outline_file = tmp_path / "outline.yaml"
    import yaml
    outline_file.write_text(yaml.dump(outline), encoding="utf-8")

    return {"outline": outline, "outline_file": outline_file, "root": tmp_path}


# ─── Load Outline ──────────────────────────────────────────────────────────────


class TestLoadOutline:
    def test_load_valid_yaml(self, sample_outline):
        result = load_outline(str(sample_outline["outline_file"]))
        assert "sections" in result
        assert result["title"] == "实验报告"

    def test_missing_file_raises(self):
        with pytest.raises(FileNotFoundError):
            load_outline("/nonexistent/outline.yaml")

    def test_invalid_yaml_structure(self, tmp_path):
        bad_file = tmp_path / "bad.yaml"
        bad_file.write_text("just a string", encoding="utf-8")
        with pytest.raises(ValueError, match="mapping"):
            load_outline(str(bad_file))

    def test_missing_sections_key(self, tmp_path):
        bad_file = tmp_path / "no_sections.yaml"
        bad_file.write_text("title: Test\n", encoding="utf-8")
        with pytest.raises(ValueError, match="sections"):
            load_outline(str(bad_file))


# ─── Table Markdown ────────────────────────────────────────────────────────────


class TestTableMarkdown:
    def test_basic_csv(self, tmp_path):
        csv = tmp_path / "test.csv"
        csv.write_text("a,b,c\n1,2,3\n4,5,6\n", encoding="utf-8")
        result = _table_markdown(csv)
        assert "| a | b | c |" in result
        assert "| 1 | 2 | 3 |" in result

    def test_empty_csv(self, tmp_path):
        csv = tmp_path / "empty.csv"
        csv.write_text("", encoding="utf-8")
        result = _table_markdown(csv)
        assert "空表" in result

    def test_max_rows_truncation(self, tmp_path):
        csv = tmp_path / "big.csv"
        rows = ["a,b"] + [f"{i},{i}" for i in range(100)]
        csv.write_text("\n".join(rows), encoding="utf-8")
        result = _table_markdown(csv, max_rows=10)
        assert "截断" in result
        assert "100" in result


# ─── Render Report ─────────────────────────────────────────────────────────────


class TestRenderReport:
    def test_renders_csv_as_table(self, sample_outline):
        output = sample_outline["root"] / "report.md"
        result = render_report(
            sample_outline["outline"],
            root=str(sample_outline["root"]),
            output=str(output),
        )

        assert result["sections_rendered"] == 2
        assert result["placeholders"] == 0
        assert output.exists()

        content = output.read_text(encoding="utf-8")
        assert "# 实验报告" in content
        assert "| model | accuracy | f1 |" in content

    def test_renders_json_as_fenced_block(self, sample_outline):
        output = sample_outline["root"] / "report.md"
        render_report(
            sample_outline["outline"],
            root=str(sample_outline["root"]),
            output=str(output),
        )
        content = output.read_text(encoding="utf-8")
        assert "```json" in content
        assert '"lr"' in content

    def test_missing_source_adds_warning(self, sample_outline):
        # Add a section pointing to a non-existent file
        outline = sample_outline["outline"]
        outline["sections"].append({
            "title": "Missing",
            "sources": [{"path": "does_not_exist.csv"}]
        })

        output = sample_outline["root"] / "report.md"
        result = render_report(
            outline,
            root=str(sample_outline["root"]),
            output=str(output),
        )

        assert any("does_not_exist" in w for w in result.get("warnings", []))

    def test_figure_embedded_as_relative_path(self, tmp_path):
        # Create a PNG file
        img = tmp_path / "chart.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")

        outline = {
            "title": "Test",
            "sections": [
                {"title": "Chart", "sources": [{"path": "chart.png"}]}
            ]
        }

        output = tmp_path / "report.md"
        render_report(outline, root=str(tmp_path), output=str(output))

        content = output.read_text(encoding="utf-8")
        # path.stem gives "chart" (lowercase)
        assert "![chart](chart.png)" in content

    def test_placeholder_for_empty_section(self, tmp_path):
        outline = {
            "title": "Test",
            "sections": [{"title": "Empty", "sources": []}]
        }
        output = tmp_path / "report.md"
        result = render_report(outline, root=str(tmp_path), output=str(output))

        assert result["placeholders"] == 1
        content = output.read_text(encoding="utf-8")
        assert "TODO" in content
