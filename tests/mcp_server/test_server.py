"""SDK v2 进程内客户端、HTTP token 和每次调用的运行台账。"""
import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from starlette.testclient import TestClient

from db import connect
from db.fts_shape import fts_insert_chunk
from db.indexer.paper_schema import upsert_paper_meta_fts
from mcp_server import server, state, tools
from mcp_server.server import Service, TokenGate, build_app, build_server, serve


READ_ONLY = {"papers_search", "papers_get", "papers_recommend", "notes_get", "memory_search", "directions_get"}
OPEN_WORLD = {"papers_add", "papers_compare_matrix", "group_meeting_packet", "latex_citation_audit", "seed_paper_expand", "idea_feasibility_validate"}
WRITES = {"papers_mark", "notes_write", "memory_write", "meeting_pptx_generate", "meeting_pptx_revise"} | OPEN_WORLD


def _events(service):
    """用独立连接观察已提交事件。"""
    with closing(state.open_state(service.state_db)) as conn:
        return conn.execute("SELECT name,status,actor,run_id,event_id,ts,latency_ms,error FROM run_events ORDER BY rowid").fetchall()


async def _list_tools(service):
    async with Client(build_server(service)) as client:
        return await client.list_tools()


def test_tools_annotations_and_schema(service):
    result = anyio.run(_list_tools, service)
    assert len(result.tools) == 17
    assert {tool.name for tool in result.tools} == READ_ONLY | WRITES
    for tool in result.tools:
        assert tool.annotations.read_only_hint is (tool.name in READ_ONLY)
        assert tool.annotations.open_world_hint is (tool.name in OPEN_WORLD)
        if tool.name in WRITES:
            assert tool.annotations.destructive_hint is False
        assert tool.output_schema["type"] == "object"
    assert _events(service) == []


def test_search_exposes_reference_and_citation_filter_counts(dbs, library, service):
    conn, _, _ = dbs
    paper_id = library['ids'][0]
    records = [
        ('References', 'The gamma research bibliography includes supporting publications.'),
        ('Methods', ('gamma alpha augmented generation was studied by Smith, J. and Doe, A. in '
                     'Proceedings of NeurIPS, 2020. Another one by Brown, K. appeared in ICML, '
                     '2021. More refs: Lee, D. ACL 2022.')),
    ]
    with conn:
        for seq, (section, text) in enumerate(records, 3):
            inserted = conn.execute(
                'INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)',
                (paper_id, seq, text, section, len(text) // 4),
            )
            fts_insert_chunk(conn, inserted.lastrowid, text, paper_id)

    async def search():
        async with Client(build_server(service)) as client:
            return await client.call_tool('papers_search', {'query': 'gamma', 'k': 4})

    response = anyio.run(search)
    assert response.is_error is False
    result = response.structured_content

    assert result['filtered_chunks'] == {'dropped_refs': 1, 'dropped_cites': 1}
    assert result['items']
    assert all(item['section'] != 'References' and 'Smith, J.' not in item['why']
               for item in result['items'])


def test_paper_search_only_reports_bridged_fulltext_evidence(service, library):
    body, opening = library["ids"][:2]
    title_only = "bridge-title-only"
    title = "An overview of graph neural networks"
    text = "Detecting data leakage requires a clear split between training and evaluation data. " * 8
    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        row = conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (body, 3, text, "Methods", len(text) // 4),
        )
        fts_insert_chunk(conn, row.lastrowid, text, body)
        conn.execute("INSERT INTO papers(id,title,abstract) VALUES (?,?,?)", (title_only, title, title))
        assert upsert_paper_meta_fts(conn, title_only, title, title)

    async def search():
        cases = [
            {"query": "数据泄漏"},
            {"query": "数据泄漏", "paper_ids": [body, opening]},
            {"query": "数据泄漏", "paper_ids": [body, opening], "cursor": 1},
            {"query": "data leakage"},
            {"query": "图神经网络"},
        ]
        async with Client(build_server(service)) as client:
            return [await client.call_tool("papers_search", args) for args in cases]

    responses = anyio.run(search)
    assert all(not response.is_error for response in responses)
    unscoped, scoped, fallback, english, title_match = [response.structured_content for response in responses]
    assert unscoped["items"][0]["paper_id"] == body
    assert unscoped["zh_bridge"] == scoped["zh_bridge"] == "数据泄漏"
    assert json.loads(responses[1].content[0].text)["zh_bridge"] == "数据泄漏"
    assert scoped["scope"]["papers"] == [
        {"paper_id": body, "status": "matched"},
        {"paper_id": opening, "status": "opening_excerpt"},
    ]
    assert [item["evidence_kind"] for item in fallback["items"]] == ["opening_excerpt"]
    assert "zh_bridge" not in fallback
    assert english["items"][0]["paper_id"] == body
    assert "zh_bridge" not in english
    assert title_match["items"][0]["paper_id"] == title_only
    assert title_match["items"][0]["section"] == "abstract"
    assert "zh_bridge" not in title_match

    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        conn.execute("DROP TABLE chunks_fts")
    unavailable = service.papers_search("数据泄漏", paper_ids=[body])
    assert unavailable["items"][0]["evidence_kind"] == "opening_excerpt"
    assert unavailable["search_status"]["state"] == "no_index"
    assert "zh_bridge" not in unavailable


def test_scoped_paper_search_reports_matches_opening_excerpts_and_missing_ids(service, library):
    matching, opening, no_excerpt, unrelated = library['ids']
    missing = '2610.99999v3'
    query = 'scopedretrievalmarker'
    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        for paper_id in (matching, unrelated):
            text = (query + ' supports the reported benchmark results. ') * 8
            row = conn.execute(
                'INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)',
                (paper_id, 3, text, 'Evaluation', len(text) // 4),
            )
            fts_insert_chunk(conn, row.lastrowid, text, paper_id)
        conn.execute('DELETE FROM chunks WHERE paper_id=?', (no_excerpt,))

    async def search():
        async with Client(build_server(service)) as client:
            args = {'query': query, 'paper_ids': [matching, opening, missing, no_excerpt, matching], 'k': 1}
            return [
                await client.call_tool('papers_search', args),
                await client.call_tool('papers_search', {**args, 'cursor': 1}),
                await client.call_tool('papers_search', {**args, 'paper_ids': [missing]}),
                await client.call_tool('papers_search', {**args, 'paper_ids': []}),
            ]

    first, second, unavailable, invalid = anyio.run(search)
    assert not first.is_error and not second.is_error
    expected = {'papers': [
        {'paper_id': matching, 'status': 'matched'},
        {'paper_id': opening, 'status': 'opening_excerpt'},
        {'paper_id': missing, 'status': 'missing'},
        {'paper_id': no_excerpt, 'status': 'no_excerpt'},
    ]}
    assert first.structured_content['scope'] == second.structured_content['scope'] == expected
    assert json.loads(first.content[0].text)['scope'] == expected
    assert first.structured_content['next_cursor'] == 1
    assert second.structured_content['next_cursor'] is None
    (entry,) = first.structured_content['items']
    assert entry['paper_id'] == matching and entry['evidence_kind'] == 'query_match'
    (fallback,) = second.structured_content['items']
    assert fallback['paper_id'] == opening and fallback['evidence_kind'] == 'opening_excerpt'
    assert query not in fallback['why']
    assert not unavailable.is_error and unavailable.structured_content['items'] == []
    assert unavailable.structured_content['scope']['papers'] == [{'paper_id': missing, 'status': 'missing'}]
    assert invalid.is_error


async def _search_local_papers(service, **arguments):
    async with Client(build_server(service)) as client:
        return await client.call_tool("papers_search", {"query": "bodyonlysentinel", **arguments})


@pytest.mark.parametrize(("table", "kind", "message"), [
    ("chunks_fts", "no_index", "正文索引"),
    ("papers_fts", "metadata_unavailable", "题名和摘要索引"),
])
def test_search_reports_missing_index_without_claiming_no_matches(service, table, kind, message):
    healthy = anyio.run(_search_local_papers, service)
    assert not healthy.is_error
    assert healthy.structured_content["items"] == []
    assert "search_status" not in healthy.structured_content

    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        conn.execute(f"DROP TABLE {table}")

    response = anyio.run(_search_local_papers, service)
    assert not response.is_error
    assert response.structured_content["items"] == []
    status = response.structured_content["search_status"]
    assert status["state"] == kind
    assert message in status["message"]
    assert json.loads(response.content[0].text)["search_status"] == status


def test_scoped_search_reports_missing_index_with_opening_excerpt(service, library):
    paper_id = library["ids"][0]
    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        conn.execute("DROP TABLE chunks_fts")

    async def search():
        return await _search_local_papers(service, paper_ids=[paper_id])

    response = anyio.run(search)
    result = response.structured_content
    assert not response.is_error
    assert result["search_status"]["state"] == "no_index"
    assert result["scope"]["papers"] == [{"paper_id": paper_id, "status": "opening_excerpt"}]
    assert result["items"][0]["evidence_kind"] == "opening_excerpt"


@pytest.mark.parametrize("has_papers", [False, True])
def test_paper_search_reports_an_empty_library_or_unindexed_body(tmp_path, has_papers):
    papers_db = tmp_path / "empty #1.db"
    with closing(connect(str(papers_db))) as conn, conn:
        if has_papers:
            conn.execute("INSERT INTO papers (id,title) VALUES (?,?)", ("metadata-only", "Title"))
    service = Service(papers_db, tmp_path / "state.db")

    response = anyio.run(_search_local_papers, service)
    assert not response.is_error
    assert response.structured_content["items"] == []
    status = response.structured_content["search_status"]
    if has_papers:
        assert status["state"] == "no_index"
        assert "正文索引" in status["message"]
    else:
        assert status["state"] == "empty_library"
        assert "导入论文" in status["message"]


def test_malformed_fts_reports_unavailable(service):
    with closing(connect(service.papers_db, ensure_schema=False)) as conn, conn:
        conn.execute("DROP TABLE chunks_fts")
        conn.execute("CREATE TABLE chunks_fts (text TEXT, chunk_id INTEGER, paper_id TEXT)")
        conn.execute("INSERT INTO chunks_fts VALUES ('bodyonlysentinel', 1, 'test')")

    response = anyio.run(_search_local_papers, service)
    assert not response.is_error
    assert response.structured_content["items"] == []
    status = response.structured_content["search_status"]
    assert status["state"] == "search_unavailable"
    assert status["message"] == "本机论文检索暂不可用。请检查论文库和索引状态后重试。"


def test_search_after_library_disappears_reports_it_without_creating_a_file(service, library):
    papers_db = library["papers_db"]
    papers_db.rename(papers_db.with_name("moved.db"))

    response = anyio.run(_search_local_papers, service)
    assert response.is_error
    assert "论文库文件不存在" in response.content[0].text
    assert not papers_db.exists()
    assert _events(service)[0][:2] == ("papers_search", "task_error")


def test_compare_matrix_preview_through_sdk(service, library):
    """工具可导出离线矩阵，并在同一个状态库留下可读取的快照。"""
    from reading.matrix import get_matrix

    async def call():
        async with Client(build_server(service)) as client:
            return await client.call_tool("papers_compare_matrix", {
                "paper_ids": library["ids"][:2], "use_llm": False, "export_format": "csv",
            })

    response = anyio.run(call)
    assert response.is_error is False
    result = response.structured_content
    assert result["content"].startswith("paper_id,title,year,reading_depth,")
    with closing(state.open_state(service.state_db)) as conn:
        saved = get_matrix(conn, result["matrix_id"])
    assert saved["paper_ids"] == library["ids"][:2]
    assert saved["mode"] == "extractive_preview"
    assert _events(service)[0][:2] == ("papers_compare_matrix", "ok")


def test_meeting_and_latex_audit_through_sdk(service, library):
    """核对两个工具可独立落盘并导出，且始终标注外部文本。"""
    from reading.group_meeting import get_packet
    from reading.latex_citation_audit import get_audit

    async def call():
        async with Client(build_server(service)) as client:
            packet = await client.call_tool("group_meeting_packet", {
                "paper_ids": library["ids"][:1], "use_llm": False, "export_format": "slides",
            })
            audit = await client.call_tool("latex_citation_audit", {
                "tex_content": r"An unsupported citation \cite{missing}.",
                "use_llm": False, "export_format": "md",
            })
            return packet, audit

    packet, audit = anyio.run(call)
    assert packet.is_error is False and audit.is_error is False
    assert packet.structured_content["untrusted_text"] is True
    assert audit.structured_content["untrusted_text"] is True
    assert "讨论与启发" in packet.structured_content["content"]
    assert "缺 Bib 条目" in audit.structured_content["content"]
    with closing(state.open_state(service.state_db)) as conn:
        saved_packet = get_packet(conn, packet.structured_content["packet_id"])
        saved_audit = get_audit(conn, audit.structured_content["audit_id"])
    assert saved_packet["paper_ids"] == library["ids"][:1]
    assert saved_audit["references"][0]["bib_status"] == "missing_bib_entry"
    assert [row[:2] for row in _events(service)] == [
        ("group_meeting_packet", "ok"), ("latex_citation_audit", "ok"),
    ]


def test_meeting_pptx_generate_and_revise_through_sdk(service, library, tmp_path):
    from pptx import Presentation
    from tests.reading.test_meeting_pptx import mock_template

    template = mock_template(tmp_path / "mcp-template.pptx")
    first, second = tmp_path / "mcp-first.pptx", tmp_path / "mcp-second.pptx"

    async def call():
        async with Client(build_server(service)) as client:
            generated = await client.call_tool("meeting_pptx_generate", {
                "template_path": str(template), "paper_ids": library["ids"][:1],
                "use_llm": False, "output_path": str(first),
                "progress": {"results": "实测延迟 23.7 ms"},
            })
            assert not generated.is_error, generated.content
            revised = await client.call_tool("meeting_pptx_revise", {
                "deck_id": generated.structured_content["deck_id"], "instructions": "2.3 实验结果改为：实测延迟 22.4 ms",
                "use_llm": False, "output_path": str(second),
            })
            assert not revised.is_error, revised.content
            return generated.structured_content, revised.structured_content

    original, revised = anyio.run(call)
    assert original["untrusted_text"] and revised["untrusted_text"]
    assert revised["parent_deck_id"] == original["deck_id"]
    assert len(Presentation(first).slides) == len(Presentation(second).slides)
    assert original["deck_plan"]["slides"][-2]["bullets"] == ["实测延迟 23.7 ms"]
    assert revised["deck_plan"]["slides"][-2]["bullets"] == ["实测延迟 22.4 ms"]
    assert [row[:2] for row in _events(service)] == [
        ("meeting_pptx_generate", "ok"), ("meeting_pptx_revise", "ok"),
    ]


async def _exercise_all_tools(service, paper_id):
    """每一次 SDK 调用后立即核对台账增量，防止漏记和重复记账。"""
    async with Client(build_server(service)) as client:
        cases = [
            ("papers_search", {"query": "gamma", "k": 2}),
            ("papers_get", {"paper_id": paper_id, "part": "abstract"}),
            ("papers_recommend", {"topics": ["gamma"]}),
            ("papers_mark", {"paper_id": paper_id, "state": "saved"}),
            ("notes_write", {"paper_id": paper_id, "kind": "summary", "content": "摘要笔记"}),
            ("notes_get", {"paper_id": paper_id}),
            ("memory_write", {"content": "gamma memory", "kind": "fact", "scope": "user"}),
            ("memory_search", {"query": "gamma"}),
        ]
        results = {}
        for index, (name, arguments) in enumerate(cases, 1):
            response = await client.call_tool(name, arguments)
            assert response.is_error is False
            assert isinstance(response.structured_content, dict)
            results[name] = response.structured_content
            events = _events(service)
            assert len(events) == index
            assert events[-1][:3] == (name, "ok", f"mcp:{name}")
            assert events[-1][5] and events[-1][6] >= 0 and events[-1][7] is None
        assert len({event[3] for event in _events(service)}) == 8
        assert len({event[4] for event in _events(service)}) == 8
        assert set(results["papers_search"]) == {"items", "search_id", "next_cursor", "untrusted_text"}
        assert results["papers_get"]["paper_id"] == paper_id
        assert results["papers_get"]["abstract"].startswith("gamma")
        assert results["papers_mark"]["user_state"]["saved"]
        assert results["notes_get"]["notes"][0]["content"] == "摘要笔记"
        assert results["memory_search"]["items"][0]["id"] == results["memory_write"]["id"]
        with closing(connect(service.papers_db, ensure_schema=False)) as conn:
            run_id = conn.execute("SELECT session_id FROM retrieval_log WHERE id=?",
                                  (results["papers_search"]["search_id"],)).fetchone()[0]
        assert run_id == _events(service)[0][3]
        resource = await client.read_resource(f"paper://{paper_id}")
        assert json.loads(resource.contents[0].text)["abstract"].startswith("gamma")
        assert len(_events(service)) == 9
        assert _events(service)[-1][:2] == ("papers_get", "ok")


def test_call_tool_resource_and_ledger(service, library):
    anyio.run(_exercise_all_tools, service, library["ids"][0])


async def _read_prefixed_resource(service, paper_id):
    async with Client(build_server(service)) as client:
        resource = await client.read_resource(f"paper://{paper_id}")
        assert json.loads(resource.contents[0].text)["paper_id"] == paper_id


def test_resource_accepts_colon_in_paper_id(service):
    paper_id = "arxiv:2610.01463v1"
    with closing(connect(service.papers_db, ensure_schema=False)) as conn:
        conn.execute("INSERT INTO papers (id,title,abstract) VALUES (?,?,?)", (paper_id, "标题", "外部摘要"))
        conn.commit()
    anyio.run(_read_prefixed_resource, service, paper_id)
    assert _events(service)[-1][:2] == ("papers_get", "ok")


async def _exercise_errors(service, paper_id):
    async with Client(build_server(service)) as client:
        cases = [
            ("papers_search", {"query": " "}),
            ("papers_get", {"paper_id": "missing"}),
            ("papers_recommend", {"topics": []}),
            ("papers_mark", {"paper_id": paper_id, "state": "bad"}),
            ("notes_get", {"paper_id": "missing"}),
            ("notes_write", {"paper_id": paper_id, "kind": " ", "content": "笔记"}),
            ("memory_search", {"query": " "}),
            ("memory_write", {"content": " ", "kind": "fact", "scope": "user"}),
        ]
        for index, (name, arguments) in enumerate(cases, 1):
            response = await client.call_tool(name, arguments)
            assert response.is_error is True
            assert response.content[0].text
            events = _events(service)
            assert len(events) == index
            assert events[-1][:3] == (name, "task_error", f"mcp:{name}")
            assert events[-1][7]


def test_sdk_errors_are_recorded(service, library):
    anyio.run(_exercise_errors, service, library["ids"][0])


def _raise_value(**arguments):
    raise ValueError("错误字段")


def _raise_operational(**arguments):
    raise sqlite3.OperationalError("database is locked")


def _raise_unexpected(**arguments):
    raise RuntimeError("意外异常")


@pytest.mark.parametrize("operation,status,message", [
    (_raise_value, "task_error", "错误字段"),
    (_raise_operational, "infra_error", "基础设施错误"),
    (_raise_unexpected, "task_error", "意外异常"),
])
def test_service_classifies_errors(service, library, monkeypatch, operation, status, message):
    monkeypatch.setattr(tools, "papers_get", operation)
    with pytest.raises(ToolError, match=message):
        service.papers_get(library["ids"][0])
    events = _events(service)
    assert len(events) == 1 and events[0][1] == status and events[0][7]


def test_locked_database_is_retryable_infra_error(service, library, monkeypatch):
    monkeypatch.setattr(tools, "papers_get", _raise_operational)
    with pytest.raises(ToolError, match="可以重试"):
        service.papers_get(library["ids"][0])
    events = _events(service)
    assert len(events) == 1
    assert events[0][:2] == ("papers_get", "infra_error")
    assert events[0][7] == "database is locked"


def _ledger_failure(conn, event):
    raise sqlite3.OperationalError("台账不可写")


def test_ledger_failure_keeps_success_and_error(service, library, monkeypatch, capsys):
    monkeypatch.setattr(state, "write_event", _ledger_failure)
    assert service.papers_get(library["ids"][0])["paper_id"] == library["ids"][0]
    assert "运行台账写入失败" in capsys.readouterr().err
    with pytest.raises(ToolError, match="找不到 paper_id"):
        service.papers_get("missing")
    assert "运行台账写入失败" in capsys.readouterr().err


def test_missing_papers_tables_are_task_error(tmp_path):
    papers_db = tmp_path / "empty.db"
    papers_db.touch()
    service = Service(papers_db, tmp_path / "state.db")
    with pytest.raises(ToolError, match="数据库结构不对"):
        service.papers_get("missing")
    assert _events(service)[0][:2] == ("papers_get", "task_error")
    with closing(connect(service.papers_db, ensure_schema=False)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []


def test_calls_do_not_recreate_state_tables(service, library):
    with closing(state.open_state(service.state_db)) as conn:
        conn.execute("DROP TABLE paper_feedback")
        conn.commit()
    with pytest.raises(ToolError, match="数据库结构不对"):
        service.papers_get(library["ids"][0])
    with closing(state.open_state(service.state_db)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='paper_feedback'").fetchall() == []
    assert _events(service)[0][:2] == ("papers_get", "task_error")


def test_memory_tools_do_not_open_papers_database(service, monkeypatch):
    papers_spy = Mock(side_effect=AssertionError("记忆工具不应打开论文库"))
    monkeypatch.setattr(server, "connect", papers_spy)
    result = service.memory_write("gamma memory", "fact", "user")
    assert service.memory_search("gamma")["items"][0]["id"] == result["id"]
    papers_spy.assert_not_called()
    assert [event[:2] for event in _events(service)] == [("memory_write", "ok"), ("memory_search", "ok")]


def test_state_tables_never_added_to_papers(service, library):
    service.papers_get(library["ids"][0])
    with closing(connect(service.papers_db, ensure_schema=False)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not tables & {"paper_feedback", "paper_notes", "memory_items", "run_events"}


def test_each_call_closes_connections(service, library, monkeypatch):
    papers_connections, state_connections = [], []
    papers_factory, state_factory = server.connect, state.open_state
    papers_spy = Mock(wraps=papers_factory)
    state_spy = Mock(wraps=state_factory)
    # 利用 Mock 的 side_effect 可迭代值保存真实连接，不增加服务测试专用入口。
    for _ in range(2):
        papers_connections.append(papers_factory(service.papers_db, ensure_schema=False))
        state_connections.extend([state_factory(service.state_db), state_factory(service.state_db)])
    papers_spy.side_effect = papers_connections
    state_spy.side_effect = state_connections
    monkeypatch.setattr(server, "connect", papers_spy)
    monkeypatch.setattr(state, "open_state", state_spy)
    try:
        for _ in range(2):
            service.papers_get(library["ids"][0])
        assert papers_spy.call_count == 2 and state_spy.call_count == 4
        for conn in papers_connections + state_connections:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                conn.execute("SELECT 1")
    finally:
        for conn in papers_connections + state_connections:
            conn.close()


def test_token_gate_with_http_app(service):
    app = build_app(service, "secret", "127.0.0.1", ["127.0.0.1:*", "localhost:*"])
    with TestClient(app, base_url="http://localhost") as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "secret"}):
            response = client.get("/mcp", headers=headers)
            assert response.status_code == 401
            assert response.json() == {"error": "缺少或错误的 token"}
        response = client.post("/mcp", json={"jsonrpc": "2.0", "method": "ping", "id": 1}, headers={
            "Authorization": "Bearer secret", "Accept": "application/json, text/event-stream"})
        assert response.status_code != 401
        protected = client.post("/mcp", json={}, headers={"Authorization": "Bearer secret", "Host": "evil.invalid"})
        assert protected.status_code == 421


class ASGIRecorder:
    """最小 ASGI 假应用，只观察非 HTTP 消息是否原样传递。"""

    def __init__(self):
        self.scopes = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope)


async def _non_http_gate():
    app = ASGIRecorder()
    await TokenGate(app, "secret")({"type": "lifespan"}, None, None)
    assert app.scopes == [{"type": "lifespan"}]


def test_token_gate_forwards_lifespan():
    anyio.run(_non_http_gate)
    with pytest.raises(ValueError, match="token"):
        TokenGate(ASGIRecorder(), " ")


def test_serve_requires_token(monkeypatch, capsys):
    monkeypatch.delenv("RA_MCP_TOKEN", raising=False)
    with pytest.raises(SystemExit) as exc:
        serve([])
    assert exc.value.code == 2
    assert "拒绝启动" in capsys.readouterr().err
    monkeypatch.setenv("OTHER_TOKEN", " ")
    with pytest.raises(SystemExit):
        serve(["--token-env", "OTHER_TOKEN"])
    assert "OTHER_TOKEN" in capsys.readouterr().err


def test_serve_passes_cli_configuration(library, monkeypatch):
    import uvicorn

    monkeypatch.setenv("OTHER_TOKEN", "secret")
    run = Mock()
    monkeypatch.setattr(uvicorn, "run", run)
    serve(["--token-env", "OTHER_TOKEN", "--papers-db", str(library["papers_db"]),
           "--state-db", str(library["state_db"]), "--host", "127.0.0.1", "--port", "9876",
           "--allowed-host", "127.0.0.1:*", "--allowed-host", "localhost:*"])
    assert run.call_count == 1
    assert isinstance(run.call_args.args[0], TokenGate)
    assert run.call_args.kwargs == {"host": "127.0.0.1", "port": 9876}


def test_service_rejects_shared_db_path(tmp_path):
    (tmp_path / "same.db").touch()
    with pytest.raises(ValueError, match="状态库必须独立"):
        Service(tmp_path / "same.db", tmp_path / "same.db")


def test_active_service_does_not_replace_a_moved_database(service, library, monkeypatch):
    from app.backend import paper_add

    path = library["papers_db"]
    moved = path.with_name("relocated.db")
    path.rename(moved)
    monkeypatch.setattr(paper_add, "fetch_by_id", lambda *a, **k: pytest.fail("库失联时不应发起下载"))

    with pytest.raises(ToolError) as missing:
        service.papers_search("gamma")
    assert not path.exists()
    assert "论文库文件不存在" in str(missing.value)
    assert _events(service)[-1][:2] == ("papers_search", "task_error")

    with pytest.raises(ToolError, match="论文库文件不存在"):
        service.papers_get(library["ids"][0])
    assert not path.exists()
    assert _events(service)[-1][:2] == ("papers_get", "task_error")

    with pytest.raises(sqlite3.OperationalError):
        service.retriever._connect()
    assert not path.exists()

    with pytest.raises(ToolError, match="论文库文件不存在"):
        service.papers_add(arxiv_id="2610.12345")
    assert not path.exists()

    moved.rename(path)
    assert service.papers_search("gamma")["items"]
    assert service.papers_get(library["ids"][0])["paper_id"] == library["ids"][0]


def test_connect_require_existing_rejects_special_paths_and_retriever_avoids_empty_db(tmp_path):
    from indexer.search import PaperRetriever

    with pytest.raises(ValueError, match="require_existing"):
        connect(":memory:", require_existing=True)

    missing = tmp_path / "absent.db"
    retriever = PaperRetriever(db_path=str(missing))
    assert retriever.retrieve("gamma", top_k=5) == []
    assert retriever.semantic_status["state"] == "unavailable"
    assert retriever._fts_error
    assert not missing.exists()


def test_service_rejects_missing_papers_database(tmp_path):
    papers_db = tmp_path / "missing.db"
    state_db = tmp_path / "state.db"
    with pytest.raises(ValueError) as exc:
        Service(papers_db, state_db)
    assert str(exc.value) == f"论文库不存在：{papers_db.resolve()}；请用 --papers-db 指向 A 的 papers.db"
    assert not papers_db.exists() and not state_db.exists()


def test_serve_rejects_missing_papers_database(tmp_path, monkeypatch, capsys):
    papers_db = tmp_path / "missing.db"
    state_db = tmp_path / "state.db"
    monkeypatch.setenv("RA_MCP_TOKEN", "secret")
    with pytest.raises(SystemExit) as exc:
        serve(["--papers-db", str(papers_db), "--state-db", str(state_db)])
    assert exc.value.code == 2
    assert f"论文库不存在：{papers_db.resolve()}；请用 --papers-db 指向 A 的 papers.db" in capsys.readouterr().err
    assert not papers_db.exists() and not state_db.exists()


def test_discovery_tools_write_snapshots_and_keep_ledger(service, library, monkeypatch):
    from reading import idea_validator, literature_expand, seed_to_project

    monkeypatch.setattr(literature_expand, "_http_get", lambda _: {"results": []})
    monkeypatch.setattr(literature_expand.arxiv_search, "run", lambda *args, **kwargs: [])

    async def call():
        async with Client(build_server(service)) as client:
            seed = await client.call_tool("seed_paper_expand", {
                "paper_id": library["ids"][0], "use_llm": False,
            })
            idea = await client.call_tool("idea_feasibility_validate", {
                "idea": "Efficient transformer reasoning", "use_llm": False, "online_search": False,
            })
            return seed, idea

    seed, idea = anyio.run(call)
    assert not seed.is_error and not idea.is_error, (seed.content, idea.content)
    expansion, validation = seed.structured_content, idea.structured_content
    assert expansion["untrusted_text"] and validation["untrusted_text"]
    with closing(state.open_state(service.state_db)) as conn:
        assert seed_to_project.HISTORY.get(conn, expansion["expansion_id"])["mode"] == "deterministic"
        assert idea_validator.HISTORY.get(conn, validation["validation_id"])["verdict"] == "pivot"
    assert [event[:2] for event in _events(service)] == [
        ("seed_paper_expand", "ok"), ("idea_feasibility_validate", "ok"),
    ]
