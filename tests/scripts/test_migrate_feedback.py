"""迁移只用临时旧库；核对来源、备份、幂等、失败回滚和 id 保留。"""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from mcp_server import state
from scripts.ops import migrate_feedback as migration

PID, OTHER = 'a' * 32, 'b' * 32
OLD_SCHEMA = """CREATE TABLE paper_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('saved','read','hidden','rating')),
    on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER)"""


@pytest.fixture
def stores(tmp_path):
    state_db = tmp_path / 'state.db'
    reading_db = tmp_path / 'reading.db'
    projects_db = tmp_path / 'projects.db'
    papers_db = tmp_path / 'papers.db'
    with sqlite3.connect(state_db) as conn:
        conn.execute(OLD_SCHEMA)
        conn.execute("INSERT INTO paper_feedback VALUES (41,'preserved','saved',1,NULL,'old','mcp',7)")
    with sqlite3.connect(reading_db) as conn:
        conn.execute('CREATE TABLE paper_reading (paper_id TEXT PRIMARY KEY, is_read INTEGER, revision INTEGER, marked_at REAL)')
        conn.executemany('INSERT INTO paper_reading VALUES (?,?,?,?)', [
            ('arxiv:both', 1, 1, 1700000000.0), ('only-a', 1, 3, 1700000001.0),
            ('arxiv:only-a', 1, 2, 1700000002.0), ('cancelled', 0, 2, 1700000003.0),
            ('orphan', 1, 1, 1700000004.0)])
    with sqlite3.connect(projects_db) as conn:
        conn.execute('CREATE TABLE project_papers (project_id TEXT, paper_id TEXT, state TEXT, reading_status TEXT, created_at REAL, updated_at REAL, PRIMARY KEY(project_id,paper_id))')
        conn.executemany('INSERT INTO project_papers VALUES (?,?,?,?,?,?)', [
            (PID, 'both', 'active', 'read', 1700000010.0, 1700000020.0),
            (OTHER, 'both', 'active', 'read', 1700000011.0, 1700000021.0),
            (PID, 'only-b', 'active', 'read', 1700000012.0, 1700000022.0),
            (PID, 'unread', 'active', 'unread', 1700000013.0, 1700000023.0),
            (PID, 'removed', 'removed', 'read', 1700000014.0, 1700000024.0)])
    with sqlite3.connect(papers_db) as conn:
        conn.execute('CREATE TABLE papers (id TEXT PRIMARY KEY)')
        conn.executemany('INSERT INTO papers VALUES (?)', [('both',), ('only-a',), ('only-b',), ('unread',)])
    return state_db, reading_db, projects_db, papers_db


def arguments(stores, apply=False):
    state_db, reading_db, projects_db, papers_db = stores
    values = ['--state-db', str(state_db), '--reading-db', str(reading_db),
              '--projects-db', str(projects_db), '--papers-db', str(papers_db)]
    return values + (['--apply'] if apply else [])


def file_snapshot(root):
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in root.iterdir() if path.is_file()}


def test_dry_run_changes_no_file_and_prints_overlap_cancel_removed_and_orphans(stores, capsys):
    root = stores[0].parent
    before = file_snapshot(root)
    assert migration.main(arguments(stores)) == 0
    assert file_snapshot(root) == before
    output = capsys.readouterr().out
    assert '只在 A：2；只在 B：1；两边都有：1' in output
    assert '曾读后取消：1' in output and '已移出：1' in output and '孤立 id：1' in output
    assert '待写 10' in output and '未写入' in output


def test_missing_databases_dry_run_does_not_create_directory_or_database(tmp_path, capsys):
    root = tmp_path / 'nonexistent'
    assert migration.main(['--state-db', str(root / 'state.db'), '--reading-db', str(root / 'reading.db'),
                           '--projects-db', str(root / 'projects.db')]) == 0
    assert not root.exists()
    assert '孤立 id：未检查' in capsys.readouterr().out


def test_apply_reconciles_and_preserves_sources_ids_timestamps_and_backup(stores, capsys):
    state_db, reading_db, projects_db, _ = stores
    source_before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in (reading_db, projects_db)]
    assert migration.main(arguments(stores, True)) == 0
    assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in (reading_db, projects_db)] == source_before
    backups = list(state_db.parent.glob('state.db.pre-feedback-v2-*'))
    assert len(backups) == 1
    with closing(migration.readonly(backups[0])) as conn:
        assert state.feedback_schema_version(conn) == 1
        assert conn.execute('SELECT * FROM paper_feedback').fetchall() == [(41, 'preserved', 'saved', 1, None, 'old', 'mcp', 7)]
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='paper_notes'").fetchall() == []
    with closing(migration.readonly(state_db)) as conn:
        assert state.feedback_schema_version(conn) == 2
        assert conn.execute('SELECT * FROM paper_feedback WHERE id=41').fetchone() == (
            41, 'preserved', 'saved', 1, None, 'old', 'mcp', 7, None, None, None)
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 11
        values = state.user_state_of(conn, ['both', 'only-a', 'only-b', 'orphan', 'unread', 'cancelled', 'removed'])
        assert values['both']['projects'] == [PID, OTHER]
        assert values['both']['read'] == datetime.fromtimestamp(1700000021, timezone.utc).isoformat()
        assert values['only-a']['read'] == datetime.fromtimestamp(1700000002, timezone.utc).isoformat()
        assert values['only-b']['read'] and values['orphan']['read']
        assert values['unread']['read'] is None and values['unread']['projects'] == [PID]
        assert values['cancelled'] == values['removed'] == dict.fromkeys(('saved', 'read', 'hidden', 'rating'))
        assert conn.execute('SELECT DISTINCT actor,source FROM paper_feedback WHERE id!=41').fetchall() == [(migration.ACTOR, 'migrate')]
        assert conn.execute("SELECT project_id FROM paper_feedback WHERE paper_id='only-b' AND state='read'").fetchone()[0] == PID
    output = capsys.readouterr().out
    assert 'read 迁移记录不同论文数：实际 4 / 预期 4' in output
    assert 'project 迁移记录不同配对数：实际 4 / 预期 4' in output
    assert '本次新增行数与各项之和：实际 10 / 预期 10' in output
    assert 'A 旧库只读行数：实际 5 / 预期 5' in output
    assert 'B 旧库只读行数：实际 5 / 预期 5' in output


def test_rerun_is_idempotent_and_skips_upgrade(stores, capsys):
    assert migration.main(arguments(stores, True)) == 0
    with closing(migration.readonly(stores[0])) as conn:
        before = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
    capsys.readouterr()
    assert migration.main(arguments(stores, True)) == 0
    with closing(migration.readonly(stores[0])) as conn:
        assert conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall() == before
    output = capsys.readouterr().out
    assert '已是新结构' in output and '已迁跳过 10' in output
    assert '本次新增行数与各项之和：实际 0 / 预期 0' in output
    assert len(list(stores[0].parent.glob('state.db.pre-feedback-v2-*'))) == 2


def test_other_sources_read_project_and_cancellation_records_do_not_fail_migration(stores, capsys):
    with closing(state.connect_state(stores[0])) as conn:
        state.upgrade_feedback_schema(conn)
        state.add_feedback(conn, 'not-in-either-source', 'read', actor='mcp')
        state.add_feedback(conn, 'stranded', 'project', project_id=PID, actor='app', source='app')
        state.add_feedback(conn, 'only-a', 'read', on=False, actor='mcp')
        state.add_feedback(conn, 'unread', 'project', project_id=PID, on=False, actor='app')
        state.add_feedback(conn, 'unrelated-cancelled', 'read', on=False, actor='mcp')
        state.add_feedback(conn, 'unrelated-cancelled', 'project', project_id=PID, on=False, actor='app')
        before = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
    assert migration.main(arguments(stores, True)) == 0
    with closing(migration.readonly(stores[0])) as conn:
        rows = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
        assert rows[:len(before)] == before and len(rows) == len(before) + 10
        values = state.user_state_of(conn, ['only-a', 'unread', 'unrelated-cancelled'])
        assert values['only-a']['read'] and values['unread']['projects'] == [PID]
        assert values['unrelated-cancelled']['read'] is None and values['unrelated-cancelled']['projects'] == []
    output = capsys.readouterr()
    assert 'read 非迁移多出：1；project 非迁移多出：1' in output.out
    assert 'read 迁入后被取消：0；[]' in output.out
    assert 'project 迁入后被取消：0；[]' in output.out
    assert not output.err


def omit_orphan_feedback(conn, paper_id, state_name, **values):
    if paper_id == 'orphan' and state_name == 'read':
        return None
    return state.add_feedback(conn, paper_id, state_name, **values)


def test_missing_migration_row_rolls_back_all_new_rows(stores, capsys, monkeypatch):
    with closing(state.connect_state(stores[0])) as conn:
        # 其他来源已标为 read，终态齐全仍不能掩盖迁移自身少写一条。
        state.add_feedback(conn, 'orphan', 'read', actor='mcp')
        before = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
    monkeypatch.setattr(migration, 'add_feedback', omit_orphan_feedback)
    assert migration.main(arguments(stores, True)) == 2
    with closing(migration.readonly(stores[0])) as conn:
        rows = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
        assert [row[:8] for row in rows] == before
        assert conn.execute('SELECT count(*) FROM paper_feedback WHERE actor=?', (migration.ACTOR,)).fetchone()[0] == 0
    output = capsys.readouterr()
    assert 'read 迁移记录不同论文数：实际 3 / 预期 4' in output.out
    assert '本次新增已回滚' in output.err
    assert len(list(stores[0].parent.glob('state.db.pre-feedback-v2-*'))) == 1


def test_rerun_preserves_and_reports_cancellations_after_migration(stores, capsys):
    assert migration.main(arguments(stores, True)) == 0
    with closing(state.connect_state(stores[0])) as conn:
        state.add_feedback(conn, 'only-a', 'read', on=False, actor='mcp')
        state.add_feedback(conn, 'both', 'project', project_id=PID, on=False, actor='app')
        before = conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall()
    capsys.readouterr()
    assert migration.main(arguments(stores, True)) == 0
    with closing(migration.readonly(stores[0])) as conn:
        assert conn.execute('SELECT * FROM paper_feedback ORDER BY id').fetchall() == before
        values = state.user_state_of(conn, ['only-a', 'both'])
        assert values['only-a']['read'] is None and values['both']['projects'] == [OTHER]
    output = capsys.readouterr()
    assert "read 迁入后被取消：1；['only-a']" in output.out
    assert f"project 迁入后被取消：1；{[(PID, 'both')]}" in output.out
    assert '本次新增行数与各项之和：实际 0 / 预期 0' in output.out
    assert not output.err


def test_insert_count_mismatch_rolls_back_even_when_terminal_counts_match(stores, capsys):
    # 丢弃 both 的 A 来源记录；B 仍使终态对上，新增行数必须独立判红。
    with closing(state.connect_state(stores[0])) as conn:
        state.upgrade_feedback_schema(conn)
        conn.execute("""CREATE TRIGGER skip_one BEFORE INSERT ON paper_feedback
            WHEN NEW.actor='migrate-feedback-v1' AND NEW.paper_id='both' AND NEW.state='read' AND NEW.project_id IS NULL
            BEGIN SELECT RAISE(IGNORE); END""")
        conn.commit()
    assert migration.main(arguments(stores, True)) == 2
    with closing(migration.readonly(stores[0])) as conn:
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 1
    assert '新增行数' in capsys.readouterr().err


def test_project_feedback_without_shelf_is_counted_without_failure(stores, capsys):
    with closing(state.connect_state(stores[0])) as conn:
        state.upgrade_feedback_schema(conn)
        state.add_feedback(conn, 'stranded', 'project', project_id=PID, actor='app', source='app')
    assert migration.main(arguments(stores, True)) == 0
    output = capsys.readouterr()
    assert 'project 非迁移多出：1' in output.out and not output.err
    with closing(migration.readonly(stores[0])) as conn:
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 12


def test_other_errors_return_three_and_keep_legacy_schema(stores, capsys):
    stores[1].write_bytes(b'not sqlite')
    assert migration.main(arguments(stores, True)) == 3
    with closing(migration.readonly(stores[0])) as conn:
        assert state.feedback_schema_version(conn) == 1
    assert '迁移失败' in capsys.readouterr().err


def test_state_path_cannot_alias_readonly_source(stores):
    values = arguments(stores, True)
    values[1] = str(stores[1])
    before = stores[1].read_bytes()
    assert migration.main(values) == 3
    assert stores[1].read_bytes() == before


def test_invalid_command_line_returns_other_error_code():
    assert migration.main(['--unknown-option']) == 3
