"""状态库的追加语义、契约往返与台账汇总。"""
import json
import sqlite3
from contextlib import closing
from dataclasses import fields

import pytest

from core.records import MemoryItem, RunEvent
from mcp_server import state


def test_schema_is_idempotent_and_separate(tmp_path):
    path = tmp_path / "state.db"
    for _ in range(2):
        with closing(state.connect_state(path)) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert names == {"paper_feedback", "paper_notes", "memory_items", "run_events", "sqlite_sequence"}
            memory_columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_items)")}
            assert memory_columns == ({field.name for field in fields(MemoryItem)} - {"provenance"}) | {"provenance_json"}
            event_columns = {row[1] for row in conn.execute("PRAGMA table_info(run_events)")}
            assert event_columns == {field.name for field in fields(RunEvent)}


def test_connect_state_waits_for_reader_when_enabling_wal(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("CREATE TABLE legacy_data (value TEXT)")
        reader.execute("INSERT INTO legacy_data VALUES ('preserved')")
        reader.commit()
        reader.execute("BEGIN")
        assert reader.execute("SELECT value FROM legacy_data").fetchone() == ("preserved",)
        assert reader.execute("PRAGMA journal_mode").fetchone() == ("delete",)

        def release_reader(_delay):
            assert reader.in_transaction
            reader.rollback()

        monkeypatch.setattr(state, "sleep", release_reader)
        with closing(state.connect_state(path)) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert conn.execute("SELECT value FROM legacy_data").fetchone() == ("preserved",)
            assert state.user_state_of(conn, []) == {}
        assert not reader.in_transaction


def test_open_state_reads_and_writes_initialized_database(tmp_path):
    path = tmp_path / "state.db"
    with closing(state.connect_state(path)) as conn:
        state.add_feedback(conn, "p", "saved", ts="initial")
    with closing(state.open_state(path)) as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert state.user_state_of(conn, ["p"])["p"]["saved"] == "initial"
        state.add_feedback(conn, "p", "read", ts="read-time")
    with closing(state.open_state(path)) as conn:
        assert state.user_state_of(conn, ["p"])["p"]["read"] == "read-time"


def test_state_latest_append_wins(tmp_path):
    with closing(state.connect_state(tmp_path / "state.db")) as conn:
        assert state.user_state_of(conn, ["none"])["none"] == dict.fromkeys(("saved", "read", "hidden", "rating"))
        for kind in ("saved", "read", "hidden"):
            state.add_feedback(conn, "p", kind, ts="later", on=True)
            assert state.user_state_of(conn, ["p"])["p"][kind] == "later"
            state.add_feedback(conn, "p", kind, ts="earlier", on=False)
            assert state.user_state_of(conn, ["p"])["p"][kind] is None
        state.add_feedback(conn, "p", "rating", rating=2)
        state.add_feedback(conn, "p", "rating", rating=5)
        assert state.user_state_of(conn, ["p"])["p"]["rating"] == 5
        state.add_feedback(conn, "p", "rating", rating=None)
        assert state.user_state_of(conn, ["p"])["p"]["rating"] is None
        assert conn.execute("SELECT COUNT(*) FROM paper_feedback").fetchone()[0] == 9


def test_notes_latest_per_kind(tmp_path):
    with closing(state.connect_state(tmp_path / "state.db")) as conn:
        assert state.latest_notes(conn, "p") == []
        state.add_note(conn, "p", "summary", "旧", created_at="z")
        state.add_note(conn, "p", "review", "评审")
        note_id = state.add_note(conn, "p", "summary", "新", {"author": "用户"}, created_at="a")
        notes = state.latest_notes(conn, "p")
        assert note_id == 3
        assert [note["kind"] for note in notes] == ["review", "summary"]
        assert notes[1] == {"kind": "summary", "content": "新", "provenance": {"author": "用户"}, "created_at": "a"}
        assert conn.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 3


def test_memory_round_trip_and_literal_and_search(tmp_path):
    with closing(state.connect_state(tmp_path / "state.db")) as conn:
        item = MemoryItem(id="one", scope="user", kind="fact", content="alpha 100% beta",
                          trust="user", created_at="2026-01-01", provenance={"author": "用户"})
        state.write_memory(conn, item)
        external = MemoryItem(id="two", scope="project:test", kind="lesson", content="alpha beta external",
                              trust="external", status="quarantined", created_at="2026-01-02")
        state.write_memory(conn, external)
        state.write_memory(conn, MemoryItem(id="three", scope="user", kind="fact", content="alpha only",
                                           trust="derived", status="retired", created_at="2026-01-03"))
        assert [found.to_dict() for found in state.search_memory(conn, "alpha beta")] == [item.to_dict()]
        assert len(state.search_memory(conn, "alpha beta", include_inactive=True)) == 2
        assert state.search_memory(conn, "alpha", scope="project:test") == []
        assert state.search_memory(conn, "alpha", scope="project:test", include_inactive=True) == [external]
        assert state.search_memory(conn, "alpha missing", include_inactive=True) == []
        assert state.search_memory(conn, "%", include_inactive=True) == [item]
        assert len(state.search_memory(conn, "alpha", include_inactive=True, k=1)) == 1


def test_events_preserve_contract_and_summarize(tmp_path):
    with closing(state.connect_state(tmp_path / "state.db")) as conn:
        event = RunEvent(event_id="a", run_id="run", ts="now", actor="mcp:papers_get", kind="tool_call",
                         name="papers_get", status="ok", latency_ms=12, tokens_in=2,
                         artifacts=["prompt@1"], tags=["科研"])
        state.write_event(conn, event)
        cursor = conn.execute("SELECT * FROM run_events")
        stored = dict(zip([column[0] for column in cursor.description], cursor.fetchone()))
        for name in ("artifacts", "tags"):
            stored[name] = json.loads(stored[name])
        assert RunEvent.from_dict(stored) == event
        state.write_event(conn, RunEvent(event_id="b", run_id="run", ts="now", actor="mcp:papers_get",
                                        kind="tool_call", name="papers_get", status="task_error", latency_ms=3))
        assert state.summarize_events(conn, "tool") == [{"tool": "papers_get", "count": 2, "latency_ms": 15}]
        assert state.summarize_events(conn, "run") == [{"run": "run", "count": 2, "latency_ms": 15}]
        assert {row["status"]: row["count"] for row in state.summarize_events(conn, "status")} == {"ok": 1, "task_error": 1}
        with pytest.raises(ValueError, match="by"):
            state.summarize_events(conn, "unknown")
