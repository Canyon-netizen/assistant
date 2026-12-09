"""Tests for todoist_api skill."""
import pytest
import os
from unittest.mock import MagicMock, patch
from skills.office.todoist_api import (
    TodoistApiInput,
    TodoistApiOutput,
    _token,
    _normalize_task,
    _resolve_project_id,
    run,
)


class TestToken:
    def test_token_missing(self, monkeypatch):
        monkeypatch.delenv("TODOIST_API_TOKEN", raising=False)
        with pytest.raises(RuntimeError):
            _token()

    def test_token_present(self, monkeypatch):
        monkeypatch.setenv("TODOIST_API_TOKEN", "test-token-123")
        token = _token()
        assert token == "test-token-123"


class TestNormalizeTask:
    def test_normalize_basic(self):
        raw = {
            "id": 123,
            "content": "Test task",
            "description": "Description",
            "project_id": 456,
            "due": {"string": "today", "date": "2024-09-20"},
            "priority": 4,
            "labels": ["work", "urgent"],
            "url": "https://todoist.com",
        }
        result = _normalize_task(raw)
        assert result["id"] == 123
        assert result["content"] == "Test task"
        assert result["due"] == "today"
        assert result["priority"] == 4

    def test_normalize_no_due(self):
        raw = {"id": 1, "content": "Task"}
        result = _normalize_task(raw)
        assert result["due"] is None or result["due"] == ""


class TestTodoistApiRun:
    def test_run_list_projects_no_token(self, monkeypatch):
        monkeypatch.delenv("TODOIST_API_TOKEN", raising=False)
        inp = TodoistApiInput(action="list_projects")
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata

    def test_run_unknown_action(self):
        inp = TodoistApiInput(action="bad")
        out = run(inp)
        assert out.result is None

    def test_run_create_project_no_name(self):
        inp = TodoistApiInput(action="create_project")
        out = run(inp)
        assert out.result is None

    def test_run_create_task_no_content(self):
        inp = TodoistApiInput(action="create_task")
        out = run(inp)
        assert out.result is None

    def test_run_update_task_no_id(self):
        inp = TodoistApiInput(action="update_task")
        out = run(inp)
        assert out.result is None


class TestTodoistApiErrorHandling:
    def test_local_fallback_hint(self):
        inp = TodoistApiInput(action="list_projects")
        out = run(inp)
        assert "local_fallback" in out.metadata
