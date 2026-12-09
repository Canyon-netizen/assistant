"""pytest tests for PDF table extraction (B-004-1)."""
from __future__ import annotations

import pytest
from skills.research.pdf_parser import _table_to_markdown


class TestTableToMarkdown:
    def test_empty_rows(self):
        assert _table_to_markdown([]) == ""

    def test_basic_table(self):
        rows = [
            ["Model", "Accuracy", "F1"],
            ["BERT", "92.1", "91.5"],
            ["RoBERTa", "93.2", "92.8"],
        ]
        md = _table_to_markdown(rows)
        assert md.startswith("| Model |")
        assert "| --- |" in md
        assert "| BERT |" in md
        assert "| RoBERTa |" in md
        assert "92.1" in md

    def test_pipe_escaped(self):
        rows = [
            ["Name", "Formula"],
            ["Water", "H2O | H2O"],
        ]
        md = _table_to_markdown(rows)
        assert r"\|" in md

    def test_newline_in_cell_collapsed(self):
        rows = [
            ["Name", "Description"],
            ["Foo", "Line one\nLine two"],
        ]
        md = _table_to_markdown(rows)
        assert "Line one Line two" in md
        assert "\nLine one\n" not in md

    def test_uneven_rows_padded(self):
        rows = [
            ["A", "B", "C"],
            ["X", "Y"],
        ]
        md = _table_to_markdown(rows)
        assert md.count("|") >= 4

    def test_empty_cells(self):
        rows = [["A", "B"], ["", ""]]
        md = _table_to_markdown(rows)
        assert "| A |" in md
        assert "| B |" in md

    def test_numeric_values(self):
        rows = [["Col1", "Col2"], [123, 45.6]]
        md = _table_to_markdown(rows)
        assert "123" in md
        assert "45.6" in md

    def test_none_cell(self):
        rows = [["A", None, "C"]]
        md = _table_to_markdown(rows)
        assert "A" in md
        assert "C" in md


class TestExtractTablesInputs:
    """Test _extract_tables inputs without needing a real PDF."""

    def test_invalid_table_format_raises(self):
        from unittest.mock import MagicMock
        from skills.research.pdf_parser import _extract_tables
        mock_doc = MagicMock()
        with pytest.raises(ValueError, match="unknown table_format"):
            _extract_tables(mock_doc, [0], "latex")

    def test_extract_tables_calls_page_find_tables(self):
        """Verify that _extract_tables calls page.find_tables().tables."""
        from unittest.mock import MagicMock, call
        from skills.research.pdf_parser import _extract_tables

        mock_table = MagicMock()
        mock_table.extract.return_value = [["A", "B"], ["C", "D"]]
        mock_table.bbox = [0, 0, 100, 50]
        mock_finder = MagicMock()
        mock_finder.tables = [mock_table]
        mock_page = MagicMock()
        mock_page.find_tables.return_value = mock_finder
        mock_doc = MagicMock()
        mock_doc.__getitem__.return_value = mock_page

        result = _extract_tables(mock_doc, [0], "markdown")

        mock_page.find_tables.assert_called_once()
        assert len(result) == 1
        assert result[0]["page"] == 1
        assert result[0]["n_rows"] == 2
        assert result[0]["n_cols"] == 2
        assert "markdown" in result[0]

    def test_csv_format(self):
        from unittest.mock import MagicMock
        from skills.research.pdf_parser import _extract_tables

        mock_table = MagicMock()
        mock_table.extract.return_value = [["A", "B"], ["C", "D"]]
        mock_table.bbox = [0, 0, 100, 50]
        mock_finder = MagicMock()
        mock_finder.tables = [mock_table]
        mock_page = MagicMock()
        mock_page.find_tables.return_value = mock_finder
        mock_doc = MagicMock()
        mock_doc.__getitem__.return_value = mock_page

        result = _extract_tables(mock_doc, [0], "csv")

        assert "csv" in result[0]
        assert "A" in result[0]["csv"]
        assert "B" in result[0]["csv"]
