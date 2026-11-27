"""台账命令输出包含准确分组计数，并尊重 limit。"""
from contextlib import closing

import pytest

from core.records import RunEvent
from mcp_server.ledger import main
from mcp_server.state import connect_state, write_event


@pytest.fixture
def ledger_path(tmp_path):
    path = tmp_path / "state.db"
    with closing(connect_state(path)) as conn:
        for index, (name, status, run_id) in enumerate([
            ("papers_search", "ok", "first"), ("papers_search", "ok", "first"),
            ("papers_get", "task_error", "second"),
        ]):
            write_event(conn, RunEvent(event_id=str(index), run_id=run_id, ts="now", actor=f"mcp:{name}",
                                       kind="tool_call", name=name, status=status, latency_ms=10))
    return path


@pytest.mark.parametrize("by,expected", [
    ("tool", {"papers_search": 2, "papers_get": 1}),
    ("status", {"ok": 2, "task_error": 1}),
    ("run", {"first": 2, "second": 1}),
])
def test_group_counts(ledger_path, capsys, by, expected):
    main(["--state-db", str(ledger_path), "--by", by])
    lines = capsys.readouterr().out.splitlines()
    assert "count" in lines[0] and "latency_ms" in lines[0]
    rows = [line.split() for line in lines[1:]]
    assert {row[0]: int(row[1]) for row in rows} == expected
    assert sum(int(row[2]) for row in rows) == 30


def test_limit(ledger_path, capsys):
    main(["--state-db", str(ledger_path), "--limit", "1"])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[1].split()[:2] == ["papers_search", "2"]


def test_empty_ledger(tmp_path, capsys):
    main(["--state-db", str(tmp_path / "empty.db")])
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_invalid_limit(ledger_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--state-db", str(ledger_path), "--limit", "0"])
    assert exc.value.code == 2 and "limit 必须是正整数" in capsys.readouterr().err
