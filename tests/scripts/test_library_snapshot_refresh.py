"""Exercise the release snapshot commands against isolated documents and SQLite data."""

import sys

import pytest

from db import connect
from scripts.release import update_debts_snapshot as debts
from scripts.release import update_ledger_snapshot as ledger


@pytest.fixture
def snapshot_docs(tmp_path, monkeypatch):
    authority_path = tmp_path / "CLAUDE.md"
    ledger_path = tmp_path / "ledger.md"
    previous = {key: 0 for key in debts.FIELDS}
    previous.update(measured_at="2026-01-01T00:00:00+00:00", size_bytes=0)
    authority_path.write_text(debts.render(previous) + "\n", encoding="utf-8")
    ledger_path.write_text(ledger.render_ledger(previous) + "\n", encoding="utf-8")
    measurement = {**previous, "papers": 2, "measured_at": "2026-01-02T00:00:00+00:00"}
    monkeypatch.setattr(debts, "CLAUDE", authority_path)
    monkeypatch.setattr(ledger, "CLAUDE", authority_path)
    monkeypatch.setattr(ledger, "LEDGER", ledger_path)
    monkeypatch.setattr(ledger, "ROOT", tmp_path)
    monkeypatch.setattr(debts, "measure", lambda: measurement)
    monkeypatch.setattr(ledger, "measure", lambda: measurement)
    return authority_path, ledger_path


@pytest.mark.parametrize(
    ("args", "changes_authority", "changes_ledger"),
    [([], True, True), (["--claude-only"], True, False), (["--print"], False, False)],
)
def test_ledger_refresh_targets(
    args, changes_authority, changes_ledger, snapshot_docs, monkeypatch, capsys,
):
    authority_path, ledger_path = snapshot_docs
    before = authority_path.read_bytes(), ledger_path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["update_ledger_snapshot.py", *args])

    assert ledger.main() == 0
    after = authority_path.read_bytes(), ledger_path.read_bytes()
    assert (after[0] != before[0], after[1] != before[1]) == (changes_authority, changes_ledger)
    if args == ["--print"]:
        assert "| 论文 | **2** 篇 |" in capsys.readouterr().out
        assert not (authority_path.parent / ".runtime").exists()
    if changes_authority:
        assert '"papers": 2' in authority_path.read_text(encoding="utf-8")
    if changes_ledger:
        assert "| 论文 | **2** 篇 |" in ledger_path.read_text(encoding="utf-8")
    assert ledger.main() == 0
    assert (authority_path.read_bytes(), ledger_path.read_bytes()) == after


def test_claude_only_does_not_require_the_ledger(snapshot_docs, monkeypatch):
    authority_path, ledger_path = snapshot_docs
    ledger_path.rename(ledger_path.with_suffix(".unused"))
    monkeypatch.setattr(sys, "argv", ["update_ledger_snapshot.py", "--claude-only"])
    assert ledger.main() == 0
    assert '"papers": 2' in authority_path.read_text(encoding="utf-8")
    assert not ledger_path.exists()


def test_standalone_debts_refresh_updates_authority_only(snapshot_docs, monkeypatch):
    authority_path, ledger_path = snapshot_docs
    before = ledger_path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["update_debts_snapshot.py"])
    assert debts.main() == 0
    assert '"papers": 2' in authority_path.read_text(encoding="utf-8")
    assert ledger_path.read_bytes() == before


@pytest.mark.parametrize("failure", ["missing_marker", "write_error"])
def test_ledger_failure_preserves_both_documents(failure, snapshot_docs, monkeypatch):
    authority_path, ledger_path = snapshot_docs
    if failure == "missing_marker":
        text = ledger_path.read_text(encoding="utf-8")
        ledger_path.write_text(text.replace(ledger.LEDGER_END, ""), encoding="utf-8")
        error = SystemExit
    else:
        real_write = debts.atomic_text_write

        def fail_ledger_write(path, text, **kwargs):
            if path == ledger_path:
                raise OSError("fixture write error")
            real_write(path, text, **kwargs)

        monkeypatch.setattr(debts, "atomic_text_write", fail_ledger_write)
        error = OSError
    before = authority_path.read_bytes(), ledger_path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["update_ledger_snapshot.py"])
    with pytest.raises(error):
        ledger.main()
    assert (authority_path.read_bytes(), ledger_path.read_bytes()) == before


def test_measure_uses_the_current_interpreter_and_valid_database(tmp_path, monkeypatch):
    database = tmp_path / "library.db"
    connection = connect(str(database))
    try:
        connection.execute("INSERT INTO papers (id, title) VALUES ('p1', 'Fixture paper')")
        connection.commit()
    finally:
        connection.close()
    monkeypatch.setenv("PAPERS_DB", str(database))
    result = debts.measure()
    assert result["papers"] == 1
    assert result["blocks"] == 0


def test_measure_refuses_a_degraded_database(tmp_path, monkeypatch):
    database = tmp_path / "missing.db"
    monkeypatch.setenv("PAPERS_DB", str(database))
    with pytest.raises(SystemExit, match="论文库文件不存在"):
        debts.measure()
