"""MCP 添加与保守选题；所有数据和调用均为临时、离线。"""
import sqlite3
import time
from contextlib import closing

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from app.backend import paper_add
from mcp_server import state
from mcp_server.server import Service, build_server
from tests.paper_add_fakes import install_lookup, paper


@pytest.fixture
def add_session(service, library, tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    # 默认库故意指向另一份，证明新写连接使用 Service 的显式路径。
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "wrong-default.db"))
    return service, library, install_lookup(monkeypatch)


def ids_in(path):
    with closing(sqlite3.connect(path)) as conn:
        return {row[0] for row in conn.execute("SELECT id FROM papers")}


def test_add_and_duplicate_are_untrusted_and_recorded(add_session, tmp_path):
    service, library, fake = add_session
    result = service.papers_add(arxiv_id="https://arxiv.org/abs/2610.26994v2")
    assert result["status"] == "added" and result["paper_id"] == "2610.26994v2"
    assert result["untrusted_text"] is True
    assert result["next"] == "在应用里打开该论文，确认速览和归类建议"
    duplicate = service.papers_add(arxiv_id="2610.26994v1")
    assert duplicate["status"] == "duplicate" and duplicate["library_version"] == "v2"
    assert duplicate["untrusted_text"] is True and len(service._paper_add_times) == 1
    assert len(ids_in(library["papers_db"])) == 5 and not (tmp_path / "wrong-default.db").exists()
    with closing(state.open_state(service.state_db)) as conn:
        rows = conn.execute("SELECT name,status FROM run_events ORDER BY rowid").fetchall()
    assert rows == [("papers_add", "ok"), ("papers_add", "ok")]


@pytest.mark.parametrize("arguments,reason", [({}, "二选一"),
    ({"arxiv_id": "2610.26994", "title": "Title"}, "二选一"),
    ({"arxiv_id": "not an id"}, "arxiv_id 无效"),
    ({"arxiv_id": "2610.26994 2610.26995"}, "arxiv_id 无效"),
    ({"arxiv_id": 123}, "arxiv_id 无效"), ({"title": " "}, "title"),
    ({"title": "x" * 501}, "500"), ({"arxiv_id": ""}, "arxiv_id 无效")])
def test_validation_does_not_write(add_session, arguments, reason):
    service, library, fake = add_session
    before = ids_in(library["papers_db"])
    with pytest.raises(ToolError, match=reason):
        service.papers_add(**arguments)
    assert ids_in(library["papers_db"]) == before
    assert service._paper_add_times == [] and fake.requests == []
    with closing(state.open_state(service.state_db)) as conn:
        assert conn.execute("SELECT status FROM run_events").fetchone()[0] == "task_error"


@pytest.mark.parametrize("titles", [["A Research Paper Nearby"],
                                    ["A Research Paper", "A Research Paper"], []])
def test_ambiguous_or_no_exact_title_does_not_write(add_session, titles):
    service, library, fake = add_session
    fake.title_papers = [paper(f"2610.{index + 30:05d}v1", title) for index, title in enumerate(titles)]
    before = ids_in(library["papers_db"])
    result = service.papers_add(title="A Research Paper")
    assert result["status"] == "ambiguous" and len(result["candidates"]) <= 8
    assert result["next"] == "请带 arXiv 号再调用一次" and result["untrusted_text"]
    assert ids_in(library["papers_db"]) == before and fake.requests == []
    assert service._paper_add_times == []


def test_ambiguous_candidates_are_limited(add_session):
    service, library, fake = add_session
    fake.title_papers = [paper(f"2610.{index + 30:05d}v1", f"Similar {index}") for index in range(12)]
    result = service.papers_add(title="Unmatched")
    assert result["status"] == "ambiguous" and len(result["candidates"]) == 8
    assert len(ids_in(library["papers_db"])) == 4


def test_unique_exact_arxiv_title_adds_and_refreshes_metadata(add_session):
    service, library, fake = add_session
    fake.title_papers = [paper(), paper("2610.11111v1", "A Research Paper Similar")]
    fake.papers = [dict(paper(), abstract="服务器重新取回的摘要")]
    result = service.papers_add(title=" a research  paper ")
    assert result["status"] == "added" and len(fake.requests) == 1
    with closing(sqlite3.connect(library["papers_db"])) as conn:
        assert conn.execute("SELECT abstract FROM papers WHERE id=?", (result["paper_id"],)).fetchone()[0] == "服务器重新取回的摘要"


def test_unique_library_title_is_duplicate_even_offline(add_session):
    service, library, fake = add_session
    fake.network_error = True
    result = service.papers_add(title=" GAMMA research 0 ")
    assert result["status"] == "duplicate" and result["paper_id"] == library["ids"][0]
    assert result["via"] == "arxiv_id" and service._paper_add_times == []


def test_same_library_and_arxiv_id_is_one_title_match(add_session):
    service, library, fake = add_session
    fake.title_papers = [paper(library["ids"][0], "gamma research 0")]
    result = service.papers_add(title="gamma research 0")
    assert result["status"] == "duplicate" and fake.requests == []


def test_twenty_successes_then_limit_duplicates_allowed_and_expiry(add_session):
    service, library, fake = add_session
    for index in range(20):
        item = paper(f"2611.{index:05d}v1", f"Paper {index}")
        fake.papers = [item]
        assert service.papers_add(arxiv_id=item["arxiv_id"])["status"] == "added"
    assert len(service._paper_add_times) == 20
    fake.papers = [paper("2611.00020v1", "Paper 20")]
    with pytest.raises(ToolError, match="本会话每小时最多添加 20 篇，请稍后再试"):
        service.papers_add(arxiv_id="2611.00020v1")
    assert "2611.00020v1" not in ids_in(library["papers_db"])
    assert service.papers_add(arxiv_id="2611.00000v2")["status"] == "duplicate"
    assert len(service._paper_add_times) == 20
    service._paper_add_times[0] = time.monotonic() - 3601
    assert service.papers_add(arxiv_id="2611.00020v1")["status"] == "added"
    assert len(service._paper_add_times) == 20


def test_failure_and_other_service_do_not_consume_quota(add_session):
    service, library, fake = add_session
    fake.network_error = True
    with pytest.raises(ToolError, match="没连上 arXiv"):
        service.papers_add(arxiv_id="2610.26994")
    assert service._paper_add_times == []
    fake.network_error = False
    other = Service(library["papers_db"], library["state_db"])
    service._paper_add_times[:] = [time.monotonic()] * 20
    assert other.papers_add(arxiv_id="2610.26994")["status"] == "added"
    assert len(other._paper_add_times) == 1 and len(service._paper_add_times) == 20


class TrackConnect:
    def __init__(self, connect):
        self.connect = connect
        self.calls = []
        self.connections = []

    def __call__(self, *args, **kwargs):
        conn = self.connect(*args, **kwargs)
        self.calls.append((args, kwargs))
        self.connections.append(conn)
        return conn


def test_add_opens_and_closes_its_own_schema_enabled_write_connection(add_session, monkeypatch):
    service, library, fake = add_session
    tracker = TrackConnect(paper_add.db.connect)
    monkeypatch.setattr(paper_add.db, "connect", tracker)
    assert service.papers_add(arxiv_id="2610.26994")["status"] == "added"
    assert tracker.calls == [((str(library["papers_db"].resolve()),),
                              {"ensure_schema": True, "require_existing": True})]
    for conn in tracker.connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")


async def listed_tools(service):
    async with Client(build_server(service)) as client:
        return await client.list_tools()


def test_seventeen_tools_with_new_annotations(add_session):
    service, _, _ = add_session
    result = anyio.run(listed_tools, service)
    registered = {tool.name: tool for tool in result.tools}
    assert len(registered) == 17
    assert registered["directions_get"].annotations.read_only_hint is True
    for name in ("papers_add", "papers_compare_matrix", "group_meeting_packet", "latex_citation_audit",
                 "seed_paper_expand", "idea_feasibility_validate"):
        annotations = registered[name].annotations
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is False
        assert annotations.open_world_hint is True

    for name in ("meeting_pptx_generate", "meeting_pptx_revise"):
        annotations = registered[name].annotations
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is False
        assert annotations.open_world_hint is False
