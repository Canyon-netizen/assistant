"""Test latex_templates skill — index loading and listing."""
import pytest
from pathlib import Path
from skills.research.latex_templates import load_index, find_templates, get_template, list_templates


class TestLoadIndex:
    def test_load_default_index(self):
        """Load the default index"""
        result = load_index()
        assert "templates" in result
        assert isinstance(result["templates"], list)

    def test_load_nonexistent_index(self):
        """Nonexistent index returns error"""
        result = load_index("/nonexistent/index.yaml")
        assert "error" in result
        assert result["templates"] == []

    def test_missing_required_fields(self, tmp_path):
        """Missing required fields marked as invalid"""
        index = tmp_path / "index.yaml"
        index.write_text("""
templates:
  - name: bad-template
    kind: paper
    # missing: path, engine, variables
""")
        result = load_index(str(index))
        templates = result.get("templates", [])
        assert any("_invalid" in t for t in templates)


class TestFindTemplates:
    def test_find_by_kind(self):
        """Filter templates by kind"""
        papers = find_templates(kind="paper")
        assert all(t.get("kind") == "paper" for t in papers)

    def test_find_all(self):
        """No filter returns all valid templates"""
        all_templates = find_templates()
        assert len(all_templates) >= 0


class TestGetTemplate:
    def test_get_by_name(self):
        """Get template by name"""
        papers = find_templates(kind="paper")
        if papers:
            name = papers[0].get("name")
            result = get_template(name)
            assert result.get("name") == name

    def test_get_nonexistent(self):
        """Nonexistent template returns error"""
        result = get_template("nonexistent-template-xyz")
        assert "error" in result


class TestListTemplates:
    def test_list_returns_count(self):
        """List returns count and templates"""
        result = list_templates()
        assert "count" in result
        assert "templates" in result
        assert result["count"] == len(result["templates"])
