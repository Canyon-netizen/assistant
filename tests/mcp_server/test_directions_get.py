"""MCP 方向读取共用 active_rows；不因读取初始化课题库。"""
from contextlib import closing
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.backend.project_directions import DirectionStore
from app.backend.research_projects import ProjectStore
from mcp_server import state, tools


@pytest.fixture(autouse=True)
def isolated_directions(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))


def activate(projects, pid, tag):
    projects.create({"title": tag, "objective": "目标", "request_id": pid})
    store = DirectionStore(projects)
    store.create_draft(pid, {"directions": [{"tag": tag, "description": "研究方向",
        "categories": ["cs.AI"], "lanes": [{"query_en": "research methods"}], "exclude": []}],
        "note": "方向正文"}, source="user", request_id=pid)
    store.confirm(pid, 1, 1)


def test_empty_directions_do_not_create_project_database(service, tmp_path):
    assert service.directions_get() == {"directions": []}
    assert service.directions_get(project_id="a" * 32) == {"directions": []}
    assert not (tmp_path / "research_projects.db").exists()
    with closing(state.open_state(service.state_db)) as conn:
        assert conn.execute("SELECT name,status FROM run_events ORDER BY rowid").fetchall() == [
            ("directions_get", "ok"), ("directions_get", "ok")]


def test_active_all_and_filtered_directions(service, tmp_path):
    path = tmp_path / "research_projects.db"
    projects = ProjectStore(path)
    activate(projects, "a" * 32, "RL")
    activate(projects, "b" * 32, "NLP")
    activate(projects, "c" * 32, "Archived")
    projects.update("c" * 32, {"status": "archived", "revision": 2})
    before = path.read_bytes()
    result = service.directions_get()
    assert [row["project_id"] for row in result["directions"]] == ["a" * 32, "b" * 32]
    row = service.directions_get("a" * 32)["directions"][0]
    assert set(row) == {"project_id", "title", "version", "confirmed_at", "body"}
    assert row["title"] == "RL" and row["version"] == 1 and row["confirmed_at"]
    assert row["body"]["directions"][0]["tag"] == "RL"
    assert service.directions_get("c" * 32) == {"directions": []}
    assert service.directions_get("d" * 32) == {"directions": []}
    assert path.read_bytes() == before


@pytest.mark.parametrize("pid", ["", "abc", "A" * 32, "g" * 32, 42, [], " " + "a" * 32])
def test_invalid_project_id_is_tool_error(service, pid):
    with pytest.raises(ToolError, match="project_id"):
        service.directions_get(pid)


def test_directions_use_shared_path_and_never_open_papers(service, monkeypatch):
    from mcp_server import server
    reader = Mock(return_value=[])
    monkeypatch.setattr(tools.directions, "active_rows", reader)
    connector = Mock(side_effect=AssertionError("方向读取不得打开论文库"))
    monkeypatch.setattr(server, "connect", connector)
    assert service.directions_get() == {"directions": []}
    reader.assert_called_once_with()
    connector.assert_not_called()
