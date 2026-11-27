"""八个纯函数的成功、失败与跨库交互。"""
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from indexer.search import TOP_K_MAX
from mcp_server import state, tools


def test_search_and_mark_clicked(dbs, library):
    conn, state_conn, retriever = dbs
    result = tools.papers_search(conn, state_conn, retriever, " gamma ", k=2, run_id="run")
    assert len(result["items"]) == 2
    assert result["untrusted_text"] is True
    assert result["next_cursor"] == 2
    assert len({item["paper_id"] for item in result["items"]}) == 2
    item = result["items"][0]
    assert set(item) == {"paper_id", "title", "year", "section", "why", "score", "user_state"}
    assert len(item["why"]) == 200
    assert item["year"] == 2026
    row = conn.execute("SELECT query,result_ids,session_id FROM retrieval_log WHERE id=?", (result["search_id"],)).fetchone()
    assert row[0] == "gamma" and row[2] == "run"
    assert json.loads(row[1]) == [item["paper_id"] for item in result["items"]]
    for _ in range(2):
        marked = tools.papers_mark(conn, state_conn, item["paper_id"], "saved", search_id=result["search_id"])
        assert marked["user_state"]["saved"] is not None
    clicked = conn.execute("SELECT clicked FROM retrieval_log WHERE id=?", (result["search_id"],)).fetchone()[0]
    assert json.loads(clicked) == [item["paper_id"]]
    full = tools.papers_search(conn, state_conn, retriever, "gamma", k=2, detail="full", run_id="full")
    assert len(full["items"][0]["why"]) > 200
    last = tools.papers_search(conn, state_conn, retriever, "gamma", k=2, cursor=2, run_id="next")
    assert len(last["items"]) == 2
    assert not set(row["paper_id"] for row in last["items"]) & set(row["paper_id"] for row in result["items"])
    empty = tools.papers_search(conn, state_conn, retriever, "zzznomatchzzz", run_id="empty")
    assert empty["items"] == [] and empty["next_cursor"] is None


@pytest.mark.parametrize("arguments", [
    {"query": " "}, {"k": 0}, {"k": 51}, {"k": True}, {"cursor": -1},
    {"cursor": 0.5}, {"detail": "other"},
])
def test_search_errors(dbs, arguments):
    conn, state_conn, retriever = dbs
    params = {"query": "gamma", "run_id": "bad", **arguments}
    with pytest.raises(ToolError):
        tools.papers_search(conn, state_conn, retriever, **params)
    assert conn.execute("SELECT COUNT(*) FROM retrieval_log").fetchone()[0] == 0


def test_search_rejects_page_beyond_retriever_limit(dbs):
    conn, state_conn, retriever = dbs
    with pytest.raises(ToolError, match=f"最多只能翻到第 {TOP_K_MAX} 条：请缩小 cursor 或 k"):
        tools.papers_search(conn, state_conn, retriever, "gamma", cursor=TOP_K_MAX, k=1, run_id="bad-page")
    assert conn.execute("SELECT COUNT(*) FROM retrieval_log").fetchone()[0] == 0
    result = tools.papers_search(conn, state_conn, retriever, "gamma", cursor=TOP_K_MAX - 1, k=1,
                                 run_id="last-allowed-page")
    assert result["items"] == [] and result["next_cursor"] is None


def test_get_all_parts(dbs, library):
    conn, state_conn, _ = dbs
    paper_id = library["ids"][0]
    meta = tools.papers_get(conn, state_conn, paper_id)
    assert meta["authors"] == ["First Author", "Second Author"]
    assert meta["version"] == 1
    assert "abstract" not in meta and "meta" not in meta
    assert "doi:10.1000/demo" in meta["aliases"]
    assert meta["user_state"]["saved"] is None
    abstract = tools.papers_get(conn, state_conn, paper_id, part="abstract")
    assert abstract["abstract"].startswith("gamma") and abstract["untrusted_text"] is True
    chunks = tools.papers_get(conn, state_conn, paper_id, part="chunks", k=2)
    assert [row["seq"] for row in chunks["chunks"]] == [0, 1]
    assert chunks["next_cursor"] == 2 and chunks["untrusted_text"] is True
    last = tools.papers_get(conn, state_conn, paper_id, part="chunks", cursor=2, k=2)
    assert [row["seq"] for row in last["chunks"]] == [2] and last["next_cursor"] is None
    assert tools.papers_get(conn, state_conn, paper_id, part="notes")["notes"] == []


@pytest.mark.parametrize("arguments", [
    {"paper_id": "missing"}, {"part": "bad"}, {"cursor": -1}, {"k": 0}, {"k": 51},
])
def test_get_errors(dbs, library, arguments):
    conn, state_conn, _ = dbs
    with pytest.raises(ToolError):
        tools.papers_get(conn, state_conn, **{"paper_id": library["ids"][0], **arguments})


def test_recommend_filters_and_merges(dbs, library):
    conn, state_conn, retriever = dbs
    state.add_feedback(state_conn, library["ids"][1], "hidden")
    result = tools.papers_recommend(conn, state_conn, retriever, ["gamma", "alpha"], k=10)
    ids = {item["paper_id"] for item in result["items"]}
    assert ids == {library["ids"][0], library["ids"][3]}
    assert all(item["topics"] == ["gamma", "alpha"] for item in result["items"])
    scores = [item["score"] for item in result["items"]]
    assert scores == sorted(scores, reverse=True)
    unlimited = tools.papers_recommend(conn, state_conn, retriever, ["gamma"], since_days=None)
    assert library["ids"][2] in {item["paper_id"] for item in unlimited["items"]}
    assert conn.execute("SELECT COUNT(*) FROM retrieval_log").fetchone()[0] == 0


class TopicRetriever:
    """固定跨主题分数，用来验证最大分数和日期次排序。"""

    def __init__(self, ids):
        self.ids = ids
        self.calls = []

    def retrieve(self, query, **kwargs):
        self.calls.append((query, kwargs))
        scores = [0.2, 0.7, 0.5, 0.5] if query == "alpha" else [0.8, 0.6, 0.5, 0.5]
        return [{"paper_id": paper_id, "title": "外部标题", "section": "Method", "text": "正文",
                 "score": score} for paper_id, score in zip(self.ids, scores)]


def test_recommend_uses_max_score_then_added_date(dbs, library):
    conn, state_conn, _ = dbs
    retriever = TopicRetriever(library["ids"])
    result = tools.papers_recommend(conn, state_conn, retriever, ["alpha", "beta"], since_days=None)
    assert [row["paper_id"] for row in result["items"]] == [library["ids"][i] for i in (0, 1, 3, 2)]
    assert result["items"][0]["score"] == 0.8
    assert all(options == {"top_k": 10, "use_vector": False, "max_per_paper": 1}
               for _, options in retriever.calls)


@pytest.mark.parametrize("arguments", [
    {"topics": []}, {"topics": [""]}, {"topics": ["gamma", " "]}, {"topics": [1]},
    {"k": 0}, {"k": 51}, {"since_days": -1}, {"since_days": True},
])
def test_recommend_errors(dbs, arguments):
    conn, state_conn, retriever = dbs
    with pytest.raises(ToolError):
        tools.papers_recommend(conn, state_conn, retriever, **{"topics": ["gamma"], **arguments})


def test_mark_toggle_and_rating(dbs, library):
    conn, state_conn, _ = dbs
    paper_id = library["ids"][0]
    for flag in ("saved", "read", "hidden"):
        assert tools.papers_mark(conn, state_conn, paper_id, flag)["user_state"][flag] is not None
        assert tools.papers_mark(conn, state_conn, paper_id, flag, on=False)["user_state"][flag] is None
    assert tools.papers_mark(conn, state_conn, paper_id, "rating", rating=5)["user_state"]["rating"] == 5
    assert tools.papers_mark(conn, state_conn, paper_id, "rating", rating=None)["user_state"]["rating"] is None


@pytest.mark.parametrize("arguments", [
    {"paper_id": "missing"}, {"state": "bad"}, {"state": "rating", "rating": 0},
    {"state": "rating", "rating": 6}, {"state": "rating", "rating": True},
    {"on": 1}, {"search_id": 999}, {"search_id": "1"},
])
def test_mark_errors_leave_no_feedback(dbs, library, arguments):
    conn, state_conn, _ = dbs
    with pytest.raises(ToolError):
        tools.papers_mark(conn, state_conn, **{"paper_id": library["ids"][0], "state": "saved", **arguments})
    assert state_conn.execute("SELECT COUNT(*) FROM paper_feedback").fetchone()[0] == 0


def test_notes_round_trip(dbs, library):
    conn, state_conn, _ = dbs
    paper_id = library["ids"][0]
    assert tools.notes_get(conn, state_conn, paper_id)["notes"] == []
    result = tools.notes_write(conn, state_conn, paper_id, "summary", "旧笔记")
    assert result == {"note_id": 1, "paper_id": paper_id, "kind": "summary"}
    provenance = {"author": "用户", "paper_id": paper_id, "run_id": "r", "note": "来源说明"}
    tools.notes_write(conn, state_conn, paper_id, "summary", "新笔记", provenance)
    notes = tools.notes_get(conn, state_conn, paper_id)["notes"]
    assert len(notes) == 1 and notes[0]["content"] == "新笔记" and notes[0]["provenance"] == provenance
    assert tools.papers_get(conn, state_conn, paper_id, part="notes")["notes"] == notes
    with pytest.raises(ToolError, match="先用 papers_search"):
        tools.notes_get(conn, state_conn, "missing")


@pytest.mark.parametrize("arguments", [
    {"paper_id": "missing"}, {"kind": " "}, {"kind": "字" * 41}, {"content": " "},
    {"provenance": {"unknown": "x"}}, {"provenance": {"author": 3}}, {"provenance": []},
])
def test_notes_write_errors(dbs, library, arguments):
    conn, state_conn, _ = dbs
    with pytest.raises(ToolError):
        tools.notes_write(conn, state_conn, **{"paper_id": library["ids"][0], "kind": "summary",
                                              "content": "笔记", **arguments})
    assert state_conn.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 0


def test_memory_quarantine_and_search(dbs):
    _, state_conn, _ = dbs
    active = tools.memory_write(state_conn, "alpha beta", "fact", "user", trust="user")
    external = tools.memory_write(state_conn, "alpha beta external", "lesson", "project:p", trust="external")
    assert active["status"] == "active" and len(active["id"]) == 32
    assert external["status"] == "quarantined"
    assert external["message"] == "外部来源的记忆先隔离，等用户确认后才生效"
    assert [item["id"] for item in tools.memory_search(state_conn, "alpha beta")["items"]] == [active["id"]]
    assert len(tools.memory_search(state_conn, "alpha beta", include_inactive=True)["items"]) == 2
    assert tools.memory_search(state_conn, "alpha missing")["items"] == []
    assert tools.memory_search(state_conn, "alpha", scope="project:p")["items"] == []
    confirmed = tools.memory_write(state_conn, "alpha confirmed", "fact", "user", trust="user",
                                   supersedes=external["id"], provenance={"author": "用户"})
    stored = tools.memory_search(state_conn, "confirmed")["items"][0]
    assert stored["id"] == confirmed["id"] and stored["supersedes"] == external["id"]


@pytest.mark.parametrize("arguments", [
    {"query": " "}, {"k": 0}, {"k": 51}, {"scope": "project:"}, {"scope": "bad"},
    {"include_inactive": "yes"},
])
def test_memory_search_errors(dbs, arguments):
    _, state_conn, _ = dbs
    with pytest.raises(ToolError):
        tools.memory_search(state_conn, **{"query": "alpha", **arguments})


@pytest.mark.parametrize("arguments", [
    {"content": " "}, {"kind": "bad"}, {"scope": "bad"}, {"scope": "session:"}, {"trust": "bad"},
    {"provenance": {"bad": "x"}}, {"provenance": {"author": 3}}, {"provenance": []}, {"supersedes": 4},
])
def test_memory_write_errors(dbs, arguments):
    _, state_conn, _ = dbs
    with pytest.raises(ToolError):
        tools.memory_write(state_conn, **{"content": "记忆", "kind": "fact", "scope": "user", **arguments})
    assert state_conn.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0] == 0
