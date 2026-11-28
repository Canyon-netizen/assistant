"""MCP 面板复用只读收集器，并通过运行台账记录访问。"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server import server, state
from mcp_server.server import Service, build_server
from router import panel
from router.config import load_config


async def read_panel(service):
    async with Client(build_server(service)) as client:
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "papers_search", "papers_get", "papers_recommend", "papers_mark",
            "notes_get", "notes_write", "memory_search", "memory_write", "directions_get",
            "papers_add", "papers_compare_matrix", "group_meeting_packet", "latex_citation_audit",
            "meeting_pptx_generate", "meeting_pptx_revise", "seed_paper_expand", "idea_feasibility_validate"}
        resource = await client.read_resource("panel://pending")
        return json.loads(resource.contents[0].text)


def test_panel_resource_matches_collect_and_records_one_call(tmp_path, library, monkeypatch):
    task = tmp_path / "task"
    task.mkdir()
    (task / "STATUS.md").write_text("更新：2026-11-24\n## 4. 下一步\n- 在等我决定：保留服务器吗\n",
                                   encoding="utf-8")
    config_path = tmp_path / "router.json"
    config_path.write_text(json.dumps({"db": str(tmp_path / "missing-router.db"),
                                      "state_dir": str(tmp_path / "router"),
                                      "task_status": {"task_dirs": [str(task)]}}), encoding="utf-8")
    service = Service(library["papers_db"], library["state_db"], False, config_path)
    assert service.router_config == str(config_path.resolve())
    papers_spy = Mock(side_effect=AssertionError("面板不得打开论文库"))
    monkeypatch.setattr(server, "connect", papers_spy)
    result = anyio.run(read_panel, service)
    assert result == panel.collect(load_config(config_path))
    assert len(result["items"]) == 1
    assert not (tmp_path / "missing-router.db").exists()
    papers_spy.assert_not_called()
    with closing(state.open_state(service.state_db)) as conn:
        events = conn.execute("SELECT name,kind,status,actor,latency_ms,error FROM run_events").fetchall()
    assert len(events) == 1
    assert events[0][:4] == ("panel_pending", "tool_call", "ok", "mcp:panel_pending")
    assert events[0][4] >= 0 and events[0][5] is None


@pytest.mark.parametrize("failure,status,pattern", [
    (ValueError("配置错误"), "task_error", "配置错误"),
    (sqlite3.OperationalError("database is locked"), "infra_error", "可以重试"),
])
def test_panel_errors_use_existing_classification_and_ledger(tmp_path, library, monkeypatch,
                                                            failure, status, pattern):
    service = Service(library["papers_db"], library["state_db"], router_config=tmp_path / "router.json")
    monkeypatch.setattr(panel, "collect", Mock(side_effect=failure))
    with pytest.raises(ToolError, match=pattern):
        service.panel_pending()
    with closing(state.open_state(service.state_db)) as conn:
        assert conn.execute("SELECT name,kind,status FROM run_events").fetchall() == [
            ("panel_pending", "tool_call", status)]


def test_router_config_default_is_absolute(tmp_path, library, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    service = Service(library["papers_db"], library["state_db"])
    assert Path(service.router_config) == (tmp_path / "router" / "config.json").resolve()


def test_serve_passes_router_config_without_starting_server(tmp_path, library, monkeypatch):
    import uvicorn

    config_path = tmp_path / "router.json"
    factory = Mock(wraps=Service)
    run = Mock()
    monkeypatch.setenv("RA_MCP_TOKEN", "test-token")
    monkeypatch.setattr(server, "Service", factory)
    monkeypatch.setattr(server, "build_app", Mock(return_value="test-app"))
    monkeypatch.setattr(uvicorn, "run", run)
    server.serve(["--papers-db", str(library["papers_db"]), "--state-db", str(library["state_db"]),
                  "--router-config", str(config_path)])
    assert factory.call_args.args == (str(library["papers_db"]), str(library["state_db"]))
    assert factory.call_args.kwargs == {"use_vector": False, "router_config": str(config_path)}
    run.assert_called_once_with("test-app", host="127.0.0.1", port=8765)
