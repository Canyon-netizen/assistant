"""Tests for things_import skill."""
import pytest
import json
import tempfile
from pathlib import Path
from skills.office.things_import import (
    ThingsImportInput,
    ThingsImportOutput,
    parse_markdown,
    to_markdown,
    to_things_url,
    run,
)


class TestParseMarkdown:
    def test_parse_simple(self):
        md = "- [ ] Test task"
        result = parse_markdown(md)
        assert len(result) == 1
        assert result[0]["content"] == "Test task"
        assert result[0]["done"] is False

    def test_parse_completed(self):
        md = "- [x] Completed task"
        result = parse_markdown(md)
        assert result[0]["done"] is True

    def test_parse_with_tags(self):
        md = "- [ ] Task @work @urgent"
        result = parse_markdown(md)
        assert "work" in result[0]["tags"]
        assert "urgent" in result[0]["tags"]

    def test_parse_with_project(self):
        md = "- [ ] Task //ProjectName"
        result = parse_markdown(md)
        assert result[0]["project"] == "ProjectName"

    def test_parse_with_due(self):
        md = "- [ ] Task !2024-09-20"
        result = parse_markdown(md)
        assert result[0]["due"] == "2024-09-20"

    def test_parse_with_due_today(self):
        md = "- [ ] Task !today"
        result = parse_markdown(md)
        assert result[0]["due"] is not None

    def test_parse_multiple(self):
        md = "- [ ] Task 1\n- [x] Task 2"
        result = parse_markdown(md)
        assert len(result) == 2


class TestToMarkdown:
    def test_to_markdown_simple(self):
        tasks = [{"content": "Test task", "done": False}]
        result = to_markdown(tasks)
        assert "- [ ] Test task" in result

    def test_to_markdown_completed(self):
        tasks = [{"content": "Done", "done": True}]
        result = to_markdown(tasks)
        assert "- [x] Done" in result

    def test_to_markdown_with_project(self):
        tasks = [{"content": "Task", "project": "MyProject"}]
        result = to_markdown(tasks)
        assert "//MyProject" in result

    def test_to_markdown_with_tags(self):
        tasks = [{"content": "Task", "tags": ["work", "urgent"]}]
        result = to_markdown(tasks)
        assert "@work" in result
        assert "@urgent" in result


class TestToThingsUrl:
    def test_to_things_url_simple(self):
        task = {"content": "Test task"}
        result = to_things_url(task)
        assert "things:///add" in result
        assert "title=Test" in result

    def test_to_things_url_with_due(self):
        task = {"content": "Task", "due": "2024-09-20"}
        result = to_things_url(task)
        assert "when=2024-09-20" in result


class TestThingsImportRun:
    def test_run_parse_markdown(self):
        inp = ThingsImportInput(action="parse_markdown", markdown="- [ ] Test")
        out = run(inp)
        assert out.result is not None
        assert out.result["task_count"] == 1

    def test_run_to_markdown(self):
        inp = ThingsImportInput(action="to_markdown", tasks=[{"content": "Test", "done": False}])
        out = run(inp)
        assert out.result is not None
        assert "markdown" in out.result

    def test_run_to_things_url(self):
        inp = ThingsImportInput(action="to_things_url", tasks=[{"content": "Test"}])
        out = run(inp)
        assert out.result is not None
        assert "things_url" in out.result

    def test_run_local_list(self, tmp_path):
        inp = ThingsImportInput(action="local_list", store_path=str(tmp_path / "tasks.json"))
        out = run(inp)
        assert out.result is not None
        assert "tasks" in out.result

    def test_run_local_add(self, tmp_path):
        inp = ThingsImportInput(
            action="local_add",
            content="New task",
            store_path=str(tmp_path / "tasks.json"),
        )
        out = run(inp)
        assert out.result is not None

    def test_run_unknown_action(self):
        inp = ThingsImportInput(action="bad")
        out = run(inp)
        assert out.result is None


class TestRoundtrip:
    def test_markdown_roundtrip(self):
        original = "- [ ] Task @work //Project !2024-09-20"
        parsed = parse_markdown(original)
        result = to_markdown(parsed)
        assert "Task" in result
        assert "@work" in result
        assert "//Project" in result
